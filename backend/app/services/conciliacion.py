"""Motor de conciliación CFDI ↔ reporte de venta.

Dos capas bien separadas:

* `conciliar()` — función PURA: sin base de datos, sin FastAPI, sin reloj.
  Recibe números y devuelve un veredicto. Es la que se prueba a fondo.
* `conciliar_cfdi()` / `resolver_manual()` — orquestación sobre una `Session`.
  Consultan, persisten y mueven el estado del CFDI, pero NO hacen commit:
  la transacción la cierra quien llama.

REGLA TRANSVERSAL: todo importe viaja en CENTAVOS enteros. Nunca float.
La tolerancia porcentual llega de la configuración como número, pero se
convierte a `Decimal` por su representación decimal ("0.005") antes de
multiplicar, y el producto se TRUNCA a centavos (ROUND_DOWN): el umbral
nunca es más generoso que el porcentaje exacto.

Máquina de estados del CFDI (ver docs/reglas.md, sección «Estados»):

    carga ──▶ VALIDADO ──conciliar──▶ CONCILIADO (MATCH)
         └──▶ RECHAZADO               EN_EXCEPCION (PARCIAL / NO_MATCH)
    EN_EXCEPCION ──resolver(aceptar)──▶ CONCILIADO
    EN_EXCEPCION ──resolver(no aceptar)──▶ EN_EXCEPCION
    VALIDADO / CONCILIADO / EN_EXCEPCION ──conciliar──▶ (re-conciliación del motor)

RECHAZADO es terminal (la evidencia se archiva, no se concilia) y sólo una
excepción abierta se resuelve a mano: cualquier otra combinación lanza
`TransicionInvalida`.

Dos invariantes que valen ENTRE corridas (docs/reglas.md, «Invariantes»):

* Re-conciliar nunca reduce lo conciliado: un CFDI CONCILIADO no vuelve a la cola
  (`ReduceLoConciliado`) y una aceptación manual no la sobrescribe el motor.
* Un reporte de venta concilia a lo más UN comprobante en automático: el segundo
  que cuadraría con él va a excepción con la regla REPORTE_YA_CONCILIADO.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.models import (
    Cfdi,
    Conciliacion,
    EstadoCfdi,
    MetodoMatch,
    ReglaConciliacion,
    ReporteVenta,
    ResultadoMatch,
    utcnow,
)

# El campo `motivo` de la tabla admite 300 caracteres.
LARGO_MAX_MOTIVO = 300

#: Estados desde los que cada operación puede partir. Lo que no está aquí es
#: una transición inválida.
ORIGENES_PERMITIDOS: dict[str, frozenset[EstadoCfdi]] = {
    # El motor concilia lo validado y puede re-conciliar lo ya dictaminado
    # (p. ej. cuando llega tarde el reporte de venta del periodo).
    "conciliar": frozenset({EstadoCfdi.VALIDADO, EstadoCfdi.CONCILIADO, EstadoCfdi.EN_EXCEPCION}),
    # El analista sólo resuelve excepciones abiertas: un CFDI conciliado no se
    # «des-concilia» a mano ni se resuelve lo que nunca pasó la validación.
    "resolver": frozenset({EstadoCfdi.EN_EXCEPCION}),
}


class TransicionInvalida(ValueError):
    """El CFDI no está en un estado desde el que se permita la operación pedida."""


class ReduceLoConciliado(ValueError):
    """Re-conciliar sacaría de CONCILIADO a un comprobante: la operación se detiene sin cambiar nada."""


def exigir_estado(cfdi: Cfdi, operacion: str) -> None:
    """Lanza `TransicionInvalida` si `operacion` no puede partir del estado actual del CFDI."""
    permitidos = ORIGENES_PERMITIDOS[operacion]
    if cfdi.estado not in permitidos:
        esperados = ", ".join(sorted(estado.value for estado in permitidos))
        raise TransicionInvalida(
            f"No se puede {operacion} el CFDI {cfdi.uuid or cfdi.id}: está en "
            f"{cfdi.estado.value} y la operación sólo parte de {esperados}."
        )


def periodo_de(fecha: date) -> str:
    """Periodo quincenal al que pertenece una fecha de emisión ("2026-08-P1").

    Días 1–15 → P1; del 16 al último día del mes → P2. La fecha ya viene en hora
    de México (ver `validacion._a_fecha`), así que el corte de quincena es el
    del calendario fiscal local, no el de UTC.
    """
    return f"{fecha.year:04d}-{fecha.month:02d}-P{1 if fecha.day <= 15 else 2}"


@dataclass(frozen=True)
class CandidatoReporte:
    """Reporte de venta que podría corresponder a un CFDI (vista plana, sin ORM).

    `conciliado_con` es el UUID de OTRO comprobante que ya está CONCILIADO contra este reporte.
    """

    id: int
    periodo: str
    rfc_agencia: str
    comision_centavos: int
    boletos: int = 0
    conciliado_con: str | None = None


@dataclass(frozen=True)
class VeredictoConciliacion:
    """Resultado del motor. `diferencia_centavos` conserva el SIGNO.

    Positiva  → el CFDI factura de MÁS que la comisión devengada.
    Negativa  → el CFDI factura de MENOS que la comisión devengada.
    """

    resultado: ResultadoMatch
    reporte_id: int | None
    diferencia_centavos: int
    motivo: str
    regla: ReglaConciliacion = ReglaConciliacion.SIN_REPORTE


def pesos(centavos: int) -> str:
    """Formatea centavos enteros como '$1,234.56 MXN' (el signo va al frente)."""
    signo = "-" if centavos < 0 else ""
    unidades, fraccion = divmod(abs(centavos), 100)
    return f"{signo}${unidades:,}.{fraccion:02d} MXN"


def umbral_centavos(
    comision_centavos: int, tolerancia_centavos: int, tolerancia_porcentaje: float | Decimal
) -> int:
    """Umbral aplicable: el mayor entre la tolerancia absoluta y la porcentual.

    La porcentual se calcula en `Decimal` y se TRUNCA a centavos enteros. Con
    float, `21000 * 0.009` da 188.99999999999997 y el truncado deja un umbral
    de 188 cuando el exacto es 189: un centavo que cambia MATCH por PARCIAL.
    """
    porcentaje = Decimal(str(tolerancia_porcentaje))
    porcentual = int((Decimal(abs(comision_centavos)) * porcentaje).to_integral_value(ROUND_DOWN))
    return max(tolerancia_centavos, porcentual)


def conciliar(
    cfdi_total_centavos: int,
    periodo: str,
    rfc_emisor: str,
    candidatos: list[CandidatoReporte],
    *,
    tolerancia_centavos: int,
    tolerancia_porcentaje: float | Decimal,
) -> VeredictoConciliacion:
    """Compara el total del CFDI contra la comisión devengada del periodo.

    Sólo consideran los candidatos cuyo periodo Y RFC coinciden exactamente
    (se normalizan espacios y mayúsculas, nada más). Se prefieren los reportes
    libres; si el único que cuadra ya concilia otro comprobante, el veredicto es
    PARCIAL con la regla REPORTE_YA_CONCILIADO: lo decide el analista, nunca el
    motor (dos facturas contra una comisión es un pago doble).
    """
    periodo_norm = periodo.strip()
    rfc_norm = rfc_emisor.strip().upper()

    elegibles = [
        c
        for c in candidatos
        if c.periodo.strip() == periodo_norm and c.rfc_agencia.strip().upper() == rfc_norm
    ]

    if not elegibles:
        return VeredictoConciliacion(
            resultado=ResultadoMatch.NO_MATCH,
            reporte_id=None,
            diferencia_centavos=0,
            motivo=(
                f"No existe reporte de venta para la agencia {rfc_norm} "
                f"en el periodo {periodo_norm}: no hay contra qué conciliar."
            ),
            regla=ReglaConciliacion.SIN_REPORTE,
        )

    # Defensivo: la tabla tiene un UNIQUE(periodo, rfc_agencia), así que esto no
    # debería pasar. Si pasa, se toma el reporte de menor diferencia absoluta y
    # se deja constancia en el motivo para que el analista lo revise.
    libres = [c for c in elegibles if not c.conciliado_con]
    elegido = min(libres or elegibles, key=lambda c: abs(cfdi_total_centavos - c.comision_centavos))
    diferencia = cfdi_total_centavos - elegido.comision_centavos
    umbral = umbral_centavos(elegido.comision_centavos, tolerancia_centavos, tolerancia_porcentaje)

    prefijo = ""
    if len(elegibles) > 1:
        prefijo = (
            f"Se hallaron {len(elegibles)} reportes para {rfc_norm} en {periodo_norm}; "
            f"se tomó el más cercano (reporte {elegido.id}). "
        )

    if abs(diferencia) <= umbral and elegido.conciliado_con:
        detalle = (
            f"El reporte {elegido.id} ({pesos(elegido.comision_centavos)}) ya concilia el CFDI "
            f"{elegido.conciliado_con}: un reporte de venta no concilia dos comprobantes en automático "
            f"(diferencia de {pesos(diferencia)}). Lo decide el analista."
        )
        resultado, regla = ResultadoMatch.PARCIAL, ReglaConciliacion.REPORTE_YA_CONCILIADO
    elif abs(diferencia) <= umbral:
        if diferencia == 0:
            detalle = (
                f"Coincidencia exacta contra el reporte {elegido.id} "
                f"por {pesos(elegido.comision_centavos)}."
            )
            regla = ReglaConciliacion.EXACTA
        else:
            detalle = (
                f"Diferencia de {pesos(diferencia)} contra el reporte {elegido.id} "
                f"({pesos(elegido.comision_centavos)}), dentro de la tolerancia de {pesos(umbral)}."
            )
            regla = ReglaConciliacion.EN_TOLERANCIA
        resultado = ResultadoMatch.MATCH
    else:
        detalle = (
            f"Diferencia de {pesos(diferencia)} contra el reporte {elegido.id} "
            f"({pesos(elegido.comision_centavos)}); excede la tolerancia de {pesos(umbral)}."
        )
        resultado, regla = ResultadoMatch.PARCIAL, ReglaConciliacion.FUERA_DE_TOLERANCIA

    return VeredictoConciliacion(
        resultado=resultado,
        reporte_id=elegido.id,
        diferencia_centavos=diferencia,
        motivo=(prefijo + detalle)[:LARGO_MAX_MOTIVO],
        regla=regla,
    )


# --------------------------------------------------------------------------- #
# Plan de una corrida (puro): en qué orden se re-concilia y qué se perdería
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class CfdiEnCorrida:
    """Lo que el plan necesita de un CFDI del periodo (vista plana, sin ORM)."""

    id: int
    uuid: str
    periodo: str
    rfc_emisor: str
    total_centavos: int
    estado: EstadoCfdi
    metodo: MetodoMatch | None = None
    reporte_id: int | None = None


@dataclass(frozen=True)
class PlanCorrida:
    #: (CFDI, veredicto nuevo) que se aplican, en orden.
    decisiones: list[tuple[CfdiEnCorrida, VeredictoConciliacion]] = field(default_factory=list)
    #: Aceptaciones manuales: el motor no las toca.
    conservados: list[CfdiEnCorrida] = field(default_factory=list)
    #: CONCILIADOS que con las reglas nuevas dejarían de estarlo: si hay, la corrida se detiene.
    perdidos: list[tuple[CfdiEnCorrida, VeredictoConciliacion]] = field(default_factory=list)


def planear_corrida(
    cfdis: Sequence[CfdiEnCorrida],
    reportes: Sequence[CandidatoReporte],
    *,
    tolerancia_centavos: int,
    tolerancia_porcentaje: float | Decimal,
) -> PlanCorrida:
    """Decide, SIN tocar la base, el veredicto de cada CFDI conciliable del periodo.

    Orden (lo que ya está conciliado conserva su reporte): primero las aceptaciones manuales (se
    conservan), luego los CONCILIADOS por el motor, luego excepciones y validados, cada grupo por id.
    Un reporte que ya concilia un comprobante se marca como consumido para los siguientes.
    """
    plan = PlanCorrida()
    consumidor: dict[int, str] = {}
    for c in cfdis:
        if c.estado is EstadoCfdi.CONCILIADO and c.metodo is MetodoMatch.MANUAL:
            plan.conservados.append(c)
            if c.reporte_id is not None:
                consumidor.setdefault(c.reporte_id, c.uuid)

    def _turno(c: CfdiEnCorrida) -> tuple[int, int]:
        return (0 if c.estado is EstadoCfdi.CONCILIADO else 1, c.id)

    conciliables = [
        c for c in cfdis
        if c.estado in ORIGENES_PERMITIDOS["conciliar"] and c not in plan.conservados
    ]
    for c in sorted(conciliables, key=_turno):
        candidatos = [
            replace(r, conciliado_con=consumidor[r.id]) if consumidor.get(r.id, c.uuid) != c.uuid else r
            for r in reportes
        ]
        veredicto = conciliar(c.total_centavos, c.periodo, c.rfc_emisor, candidatos,
                              tolerancia_centavos=tolerancia_centavos,
                              tolerancia_porcentaje=tolerancia_porcentaje)
        if c.estado is EstadoCfdi.CONCILIADO and veredicto.resultado is not ResultadoMatch.MATCH:
            plan.perdidos.append((c, veredicto))
            if c.reporte_id is not None:
                consumidor.setdefault(c.reporte_id, c.uuid)     # sigue conciliado mientras no se aplique
            continue
        if veredicto.resultado is ResultadoMatch.MATCH and veredicto.reporte_id is not None:
            consumidor[veredicto.reporte_id] = c.uuid
        plan.decisiones.append((c, veredicto))
    return plan


def conciliar_cfdi(
    db: Session,
    cfdi: Cfdi,
    *,
    tolerancia_centavos: int,
    tolerancia_porcentaje: float | Decimal,
) -> Conciliacion:
    """Concilia un CFDI ya validado y deja el veredicto persistido (sin commit).

    Crea la conciliación o REEMPLAZA la existente: al re-conciliar de forma
    automática se limpia la resolución manual previa, porque el veredicto
    vuelve a ser del motor.

    Lanza `TransicionInvalida` si el CFDI no pasó la validación fiscal
    (RECHAZADO) o aún no se dictamina (RECIBIDO): sin esto, un comprobante
    rechazado podía terminar CONCILIADO.

    Invariantes entre corridas: una aceptación MANUAL no la sobrescribe el motor
    (se devuelve tal cual) y un CFDI CONCILIADO que con estas reglas dejaría de
    estarlo lanza `ReduceLoConciliado` sin cambiar nada.

    En PostgreSQL los reportes candidatos se leen con `FOR UPDATE`: dos cargas
    simultáneas que cuadran con el mismo reporte se serializan y la segunda ve
    que el reporte ya concilia a la primera.
    """
    exigir_estado(cfdi, "conciliar")
    conciliacion = _conciliacion_de(db, cfdi)
    if (
        cfdi.estado is EstadoCfdi.CONCILIADO
        and conciliacion is not None
        and conciliacion.metodo is MetodoMatch.MANUAL
    ):
        return conciliacion

    reportes = (
        db.execute(
            select(ReporteVenta)
            .where(
                ReporteVenta.periodo == cfdi.periodo,
                ReporteVenta.rfc_agencia == cfdi.rfc_emisor,
            )
            .order_by(ReporteVenta.id)
            .with_for_update()
        )
        .scalars()
        .all()
    )
    consumidos = consumidores_de(db, [r.id for r in reportes], excepto_cfdi_id=cfdi.id)
    candidatos = [
        CandidatoReporte(
            id=r.id,
            periodo=r.periodo,
            rfc_agencia=r.rfc_agencia,
            comision_centavos=r.comision_centavos,
            boletos=r.boletos,
            conciliado_con=consumidos.get(r.id),
        )
        for r in reportes
    ]

    veredicto = conciliar(
        cfdi.total_centavos,
        cfdi.periodo,
        cfdi.rfc_emisor,
        candidatos,
        tolerancia_centavos=tolerancia_centavos,
        tolerancia_porcentaje=tolerancia_porcentaje,
    )
    if cfdi.estado is EstadoCfdi.CONCILIADO and veredicto.resultado is not ResultadoMatch.MATCH:
        raise ReduceLoConciliado(
            f"Re-conciliar el CFDI {cfdi.uuid} lo sacaría de CONCILIADO ({veredicto.regla.value}: "
            f"{veredicto.motivo}). No se cambió nada."
        )
    return aplicar_veredicto(db, cfdi, veredicto, conciliacion)


def _conciliacion_de(db: Session, cfdi: Cfdi) -> Conciliacion | None:
    if cfdi.conciliacion is not None or cfdi.id is None:
        return cfdi.conciliacion
    return db.execute(select(Conciliacion).where(Conciliacion.cfdi_id == cfdi.id)).scalar_one_or_none()


def consumidores_de(
    db: Session, reporte_ids: Sequence[int], *, excepto_cfdi_id: int | None = None
) -> dict[int, str]:
    """{reporte_id: UUID del CFDI CONCILIADO contra él}, sin contar a `excepto_cfdi_id`.

    Con la lista vacía no consulta: `IN ()` lo traduce cada motor a su manera y no hace falta preguntar.
    """
    if not reporte_ids:
        return {}
    consulta = (
        select(Conciliacion.reporte_id, Cfdi.uuid)
        .join(Cfdi, Cfdi.id == Conciliacion.cfdi_id)
        .where(Conciliacion.reporte_id.in_(list(reporte_ids)), Cfdi.estado == EstadoCfdi.CONCILIADO)
        .order_by(Cfdi.id)
    )
    if excepto_cfdi_id is not None:
        consulta = consulta.where(Cfdi.id != excepto_cfdi_id)
    consumidos: dict[int, str] = {}
    for reporte_id, uuid in db.execute(consulta):
        consumidos.setdefault(reporte_id, uuid)
    return consumidos


def aplicar_veredicto(
    db: Session,
    cfdi: Cfdi,
    veredicto: VeredictoConciliacion,
    conciliacion: Conciliacion | None = None,
) -> Conciliacion:
    """Persiste el veredicto del motor y mueve el estado del CFDI (sin commit)."""
    if conciliacion is None:
        conciliacion = _conciliacion_de(db, cfdi)
    if conciliacion is None:
        # Se enlaza por relación (no por id) para que funcione aun si el CFDI
        # todavía no tiene PK asignada.
        conciliacion = Conciliacion(cfdi=cfdi)

    conciliacion.resultado = veredicto.resultado
    conciliacion.reporte_id = veredicto.reporte_id
    conciliacion.diferencia_centavos = veredicto.diferencia_centavos
    conciliacion.motivo = veredicto.motivo
    conciliacion.regla = veredicto.regla.value
    conciliacion.metodo = MetodoMatch.AUTOMATICO
    conciliacion.resuelta_por_id = None
    conciliacion.nota_resolucion = None
    conciliacion.conciliada_en = utcnow()

    cfdi.estado = (
        EstadoCfdi.CONCILIADO
        if veredicto.resultado is ResultadoMatch.MATCH
        else EstadoCfdi.EN_EXCEPCION
    )

    db.add(conciliacion)
    db.flush()
    return conciliacion


def resolver_manual(
    db: Session,
    conciliacion: Conciliacion,
    *,
    usuario_id: int,
    nota: str,
    aceptar: bool,
) -> Conciliacion:
    """Cierra una excepción con criterio humano (sin commit).

    `aceptar=True`  → se da por conciliado: resultado MATCH y CFDI CONCILIADO.
    `aceptar=False` → se RESPETA el veredicto del motor y el CFDI se queda en
    excepción; la nota explica por qué no procede.

    En ambos casos queda registrado quién resolvió y con qué nota: es lo que
    después se cruza contra la bitácora de auditoría.

    Lanza `TransicionInvalida` si el CFDI no está EN_EXCEPCION: resolver «no
    aceptar» sobre un CFDI ya conciliado lo regresaba a la cola con resultado
    MATCH, un estado incoherente.
    """
    exigir_estado(conciliacion.cfdi, "resolver")
    conciliacion.metodo = MetodoMatch.MANUAL
    conciliacion.resuelta_por_id = usuario_id
    conciliacion.nota_resolucion = nota
    conciliacion.conciliada_en = utcnow()

    if aceptar:
        conciliacion.resultado = ResultadoMatch.MATCH
        conciliacion.cfdi.estado = EstadoCfdi.CONCILIADO
    else:
        conciliacion.cfdi.estado = EstadoCfdi.EN_EXCEPCION

    db.add(conciliacion)
    db.flush()
    return conciliacion
