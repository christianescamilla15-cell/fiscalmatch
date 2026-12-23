"""Motor de conciliación CFDI ↔ líneas del reporte de venta.

Capas:

* PURO (sin base de datos, sin reloj): `ReglasConciliacion`, `elegibilidad`, `conciliar` (un CFDI contra
  sus líneas candidatas) y `planear_corrida` (el periodo completo). Reciben vistas planas y devuelven
  veredictos; son las que se prueban a fondo, incluida la independencia del orden.
* Sobre una `Session` (sin commit; la transacción la cierra quien llama): `aplicar_veredicto`,
  `resolver_manual`, `dar_de_baja` y `cancelar_cfdi`. La corrida del periodo vive en `corridas.py`.

REGLA TRANSVERSAL: todo importe viaja en CENTAVOS enteros. Nunca float. La tolerancia porcentual se
convierte a `Decimal` por su representación decimal ("0.005") y el producto se TRUNCA (ROUND_DOWN).

Base de comparación (ADR 0006): por omisión BASE = SubTotal − Descuento del CFDI contra |comisión| de la
línea, y el IVA trasladado se verifica APARTE contra el esperado (base × tasa). NETO compara el Total.

Signo: un CFDI I (ingreso) ampara líneas POSITIVAS (comisiones); un E (nota de crédito) ampara líneas
NEGATIVAS (devoluciones o ajustes) comparando su monto contra |comisión|. Nunca se cruzan. Una línea en
cero no la ampara nada.

Decisión por CONJUNTOS (independiente del orden de carga y de los ids): en rondas, se conciliá cada par
(CFDI, línea) que es la mejor opción ÚNICA del uno para el otro dentro de la tolerancia. Lo que queda con
candidatos dentro de tolerancia es un EMPATE (2+ líneas iguales, o 2+ CFDIs por la misma línea) y va a
revisión manual: el motor nunca toma «la primera».

Pares vigentes: un CFDI CONCILIADO conserva su línea mientras PUEDA ampararla (sigue vigente, misma agencia,
periodo y signo, y no lo veta una regla de elegibilidad encendida); un cambio de tolerancia no lo baja. Si
una regla nueva hace que ya no pueda ampararla, el plan lo reporta como `perdidos` y la corrida se detiene.
Las reducciones LEGÍTIMAS (cancelación ante el SAT, baja decidida por una persona con nombre y motivo) son
operaciones aparte y no detienen nada.

Máquina de estados (docs/reglas.md, sección 6):

    carga ──▶ VALIDADO (I/E) | NO_CONCILIABLE (P/T) | RECHAZADO
    VALIDADO / EN_EXCEPCION ──corrida──▶ CONCILIADO (MATCH) | EN_EXCEPCION
    EN_EXCEPCION ──resolver(aceptar)──▶ CONCILIADO · ──resolver(no aceptar)──▶ EN_EXCEPCION
    CONCILIADO ──baja (persona, motivo)──▶ EN_EXCEPCION
    VALIDADO / CONCILIADO / EN_EXCEPCION / NO_CONCILIABLE / RECIBIDO ──cancelar──▶ CANCELADO (terminal)
"""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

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

E = EstadoCfdi
R = ReglaConciliacion

# El campo `motivo` de la tabla admite 300 caracteres.
LARGO_MAX_MOTIVO = 300

#: Estados desde los que cada operación puede partir. Lo que no está aquí es una transición inválida.
ORIGENES_PERMITIDOS: dict[str, frozenset[EstadoCfdi]] = {
    # El motor concilia lo validado y re-evalúa lo dictaminado (llegó el reporte, cambiaron las reglas).
    "conciliar": frozenset({E.VALIDADO, E.CONCILIADO, E.EN_EXCEPCION}),
    # El analista sólo resuelve excepciones abiertas.
    "resolver": frozenset({E.EN_EXCEPCION}),
    # Una persona puede dar de BAJA una conciliación vigente, con su nombre y un motivo.
    "baja": frozenset({E.CONCILIADO}),
    # La cancelación ante el SAT alcanza a cualquier comprobante que no se haya rechazado.
    "cancelar": frozenset({E.RECIBIDO, E.VALIDADO, E.CONCILIADO, E.EN_EXCEPCION, E.NO_CONCILIABLE}),
}


class TransicionInvalida(ValueError):
    """El CFDI no está en un estado desde el que se permita la operación pedida."""


class ReduceLoConciliado(ValueError):
    """Una REGLA sacaría de CONCILIADO a un comprobante que aún puede amparar su línea: no se cambia nada."""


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
    """Periodo quincenal de una fecha de emisión ("2026-08-P1"): días 1–15 → P1; del 16 al fin → P2.

    La fecha es la parte de fecha del atributo Fecha (hora LOCAL del lugar de expedición, sin zona):
    `validacion._a_fecha` no la reinterpreta con ninguna zona horaria.
    """
    return f"{fecha.year:04d}-{fecha.month:02d}-P{1 if fecha.day <= 15 else 2}"


# --------------------------------------------------------------------------- #
# Reglas y vistas planas
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ReglasConciliacion:
    """Todo lo que decide un veredicto, además de los datos. Se registra con cada corrida."""

    tolerancia_centavos: int = 100
    tolerancia_porcentaje: Decimal = Decimal("0.005")
    #: BASE (SubTotal − Descuento contra la comisión) o NETO (Total contra la comisión neta). ADR 0006.
    base: str = "BASE"
    #: Tasa del IVA esperado sobre la base (sólo se verifica con base BASE).
    tasa_iva: Decimal = Decimal("0.16")
    #: Bandera APAGADA por omisión: veta la relación si no es PUE con forma de pago definida.
    veto_metodo_pago: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "tolerancia_porcentaje", Decimal(str(self.tolerancia_porcentaje)))
        object.__setattr__(self, "tasa_iva", Decimal(str(self.tasa_iva)))
        if self.base not in ("BASE", "NETO"):
            raise ValueError(f"base de conciliación desconocida: {self.base}")

    @classmethod
    def desde(cls, config) -> ReglasConciliacion:  # noqa: ANN001 - Settings, sin importarlo aquí
        return cls(tolerancia_centavos=config.tolerancia_centavos,
                   tolerancia_porcentaje=Decimal(str(config.tolerancia_porcentaje)),
                   base=config.base_conciliacion, tasa_iva=Decimal(config.tasa_iva),
                   veto_metodo_pago=config.regla_veto_metodo_pago)

    def como_texto(self) -> str:
        return json.dumps({"tolerancia_centavos": self.tolerancia_centavos,
                           "tolerancia_porcentaje": str(self.tolerancia_porcentaje), "base": self.base,
                           "tasa_iva": str(self.tasa_iva), "veto_metodo_pago": self.veto_metodo_pago},
                          sort_keys=True)


@dataclass(frozen=True)
class CandidatoReporte:
    """Una línea del reporte de venta (vista plana, sin ORM).

    `conciliado_con` es el UUID de OTRO comprobante que ya la ampara (par vigente).
    """

    id: int
    periodo: str
    rfc_agencia: str
    comision_centavos: int
    boletos: int = 0
    conciliado_con: str | None = None
    clave: str = ""


@dataclass(frozen=True)
class CfdiEnCorrida:
    """Lo que el motor necesita de un CFDI (vista plana, sin ORM)."""

    id: int
    uuid: str
    periodo: str
    rfc_emisor: str
    total_centavos: int
    estado: EstadoCfdi
    metodo: MetodoMatch | None = None
    reporte_id: int | None = None
    tipo: str = "I"
    base_centavos: int | None = None          # None ⇒ igual al Total (vistas viejas de las pruebas)
    impuestos_centavos: int = 0
    conceptos: int = 1
    metodo_pago: str = "PUE"
    forma_pago: str = "03"
    regla: str = ""

    @property
    def signo(self) -> int:
        return -1 if self.tipo == "E" else 1

    def monto(self, reglas: ReglasConciliacion) -> int:
        """Lo que se compara contra |comisión|: la base (BASE) o el Total (NETO)."""
        base = self.total_centavos if self.base_centavos is None else self.base_centavos
        return base if reglas.base == "BASE" else self.total_centavos


@dataclass(frozen=True)
class VeredictoConciliacion:
    """Resultado del motor. `diferencia_centavos` = monto comparado − |comisión| (conserva el signo).

    Positiva → el CFDI ampara de MÁS que la línea; negativa → de MENOS.
    """

    resultado: ResultadoMatch
    reporte_id: int | None
    diferencia_centavos: int
    motivo: str
    regla: ReglaConciliacion = R.SIN_REPORTE
    monto_comparado_centavos: int = 0
    base: str = "BASE"


@dataclass
class PlanCorrida:
    #: (CFDI, veredicto nuevo) que se aplican.
    decisiones: list[tuple[CfdiEnCorrida, VeredictoConciliacion]] = field(default_factory=list)
    #: Pares vigentes que se conservan tal cual (aceptaciones manuales y pares que aún pueden amparar).
    conservados: list[CfdiEnCorrida] = field(default_factory=list)
    #: CONCILIADOS que, por una REGLA, ya no pueden amparar su línea: si hay, la corrida se detiene.
    perdidos: list[tuple[CfdiEnCorrida, str]] = field(default_factory=list)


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


# --------------------------------------------------------------------------- #
# Piezas puras
# --------------------------------------------------------------------------- #


def iva_esperado_centavos(base_centavos: int, tasa: Decimal) -> int:
    """IVA que corresponde a la base con la tasa configurada, redondeado a la mitad hacia arriba."""
    return int((Decimal(base_centavos) * tasa).to_integral_value(ROUND_HALF_UP))


def elegibilidad(c: CfdiEnCorrida, reglas: ReglasConciliacion) -> tuple[ReglaConciliacion, str] | None:
    """Por qué el CFDI NO puede amparar ninguna línea con estas reglas (o None si puede).

    Depende sólo del comprobante: por eso se decide antes de repartir líneas.
    """
    if reglas.veto_metodo_pago and not (c.metodo_pago == "PUE" and c.forma_pago not in ("", "99")):
        return R.METODO_PAGO, (
            f"MetodoPago {c.metodo_pago or '(ausente)'} con FormaPago {c.forma_pago or '(ausente)'}: con la "
            "regla de método de pago encendida sólo se concilia un PUE con forma de pago definida "
            "(un PPD o la forma 99 se liquidan con su complemento de pago)."
        )
    if reglas.base == "BASE":
        base = c.total_centavos if c.base_centavos is None else c.base_centavos
        esperado = iva_esperado_centavos(base, reglas.tasa_iva)
        # Cada concepto redondea su IVA por separado: hasta un centavo por concepto es redondeo, no error.
        if abs(c.impuestos_centavos - esperado) > max(1, c.conceptos):
            return R.IVA_DISTINTO, (
                f"IVA trasladado {pesos(c.impuestos_centavos)} y el esperado es {pesos(esperado)} "
                f"({reglas.tasa_iva} sobre la base {pesos(base)}): no se concilia hasta aclararlo."
            )
    return None


def _compatible(c: CfdiEnCorrida, linea: CandidatoReporte) -> bool:
    """Misma agencia y periodo, y signo de la línea acorde al tipo (I ↔ positiva, E ↔ negativa)."""
    return (
        linea.periodo.strip() == c.periodo.strip()
        and linea.rfc_agencia.strip().upper() == c.rfc_emisor.strip().upper()
        and linea.comision_centavos != 0
        and (linea.comision_centavos > 0) == (c.signo > 0)
    )


def _diferencia(c: CfdiEnCorrida, linea: CandidatoReporte, reglas: ReglasConciliacion) -> int:
    return c.monto(reglas) - abs(linea.comision_centavos)


def _umbral(linea: CandidatoReporte, reglas: ReglasConciliacion) -> int:
    return umbral_centavos(linea.comision_centavos, reglas.tolerancia_centavos, reglas.tolerancia_porcentaje)


def _dentro(c: CfdiEnCorrida, linea: CandidatoReporte, reglas: ReglasConciliacion) -> bool:
    return abs(_diferencia(c, linea, reglas)) <= _umbral(linea, reglas)


def _mas_cercanas(c: CfdiEnCorrida, lineas: Sequence[CandidatoReporte],
                  reglas: ReglasConciliacion) -> list[CandidatoReporte]:
    if not lineas:
        return []
    minimo = min(abs(_diferencia(c, linea, reglas)) for linea in lineas)
    return [linea for linea in lineas if abs(_diferencia(c, linea, reglas)) == minimo]


def _veredicto(resultado: ResultadoMatch, regla: ReglaConciliacion, motivo: str, c: CfdiEnCorrida,
               reglas: ReglasConciliacion, linea: CandidatoReporte | None = None) -> VeredictoConciliacion:
    return VeredictoConciliacion(
        resultado=resultado, reporte_id=linea.id if linea else None,
        diferencia_centavos=_diferencia(c, linea, reglas) if linea else 0, motivo=motivo[:LARGO_MAX_MOTIVO],
        regla=regla, monto_comparado_centavos=c.monto(reglas), base=reglas.base,
    )


def _nombre(linea: CandidatoReporte) -> str:
    return linea.clave or str(linea.id)


def _sin_pareja(
    c: CfdiEnCorrida,
    compatibles: Sequence[CandidatoReporte],
    libres_dentro: Sequence[CandidatoReporte],
    rivales: Sequence[str],
    amparadas: dict[int, str],
    reglas: ReglasConciliacion,
) -> VeredictoConciliacion:
    """Veredicto de un CFDI que, terminadas las rondas, no se quedó con ninguna línea."""
    monto = pesos(c.monto(reglas))
    if libres_dentro:
        lineas = ", ".join(sorted(_nombre(linea) for linea in libres_dentro))
        con = f" y compite con {', '.join(sorted(rivales))}" if rivales else ""
        return _veredicto(ResultadoMatch.PARCIAL, R.EMPATE,
                          f"Empate: {monto} cuadra igual de bien con la(s) línea(s) {lineas}{con}. "
                          "El motor no elige la primera: lo decide el analista.", c, reglas)
    ocupadas = [linea for linea in compatibles if linea.id in amparadas and _dentro(c, linea, reglas)]
    if ocupadas:
        linea = ocupadas[0] if len(ocupadas) == 1 else None
        quien = ", ".join(sorted(amparadas[x.id] for x in ocupadas))
        cual = ("La línea que le corresponde ya la ampara el CFDI" if linea
                else "Las líneas que le corresponden ya las amparan")
        return _veredicto(ResultadoMatch.PARCIAL, R.REPORTE_YA_CONCILIADO,
                          f"{cual} {quien}: una línea no se concilia dos veces en automático. "
                          "Lo decide el analista.", c, reglas, linea)
    if compatibles:
        cercanas = _mas_cercanas(c, compatibles, reglas)
        linea = cercanas[0] if len(cercanas) == 1 else None
        if linea is None:
            return _veredicto(ResultadoMatch.PARCIAL, R.FUERA_DE_TOLERANCIA,
                              f"{monto} no cuadra con ninguna línea y queda a la misma distancia de "
                              f"{', '.join(sorted(_nombre(x) for x in cercanas))}.", c, reglas)
        return _veredicto(ResultadoMatch.PARCIAL, R.FUERA_DE_TOLERANCIA,
                          f"Diferencia de {pesos(_diferencia(c, linea, reglas))} contra la línea "
                          f"{_nombre(linea)} ({pesos(linea.comision_centavos)}); excede la tolerancia de "
                          f"{pesos(_umbral(linea, reglas))}.", c, reglas, linea)
    tipo = "devolución o ajuste (línea negativa)" if c.signo < 0 else "comisión (línea positiva)"
    return _veredicto(ResultadoMatch.NO_MATCH, R.SIN_REPORTE,
                      f"No existe {tipo} para la agencia {c.rfc_emisor.upper()} en el periodo {c.periodo}: "
                      "no hay contra qué conciliar.", c, reglas)


def _par(c: CfdiEnCorrida, linea: CandidatoReporte, reglas: ReglasConciliacion) -> VeredictoConciliacion:
    diferencia = _diferencia(c, linea, reglas)
    if diferencia == 0:
        return _veredicto(ResultadoMatch.MATCH, R.EXACTA,
                          f"Coincidencia exacta contra la línea {_nombre(linea)} por "
                          f"{pesos(linea.comision_centavos)}.", c, reglas, linea)
    return _veredicto(ResultadoMatch.MATCH, R.EN_TOLERANCIA,
                      f"Diferencia de {pesos(diferencia)} contra la línea {_nombre(linea)} "
                      f"({pesos(linea.comision_centavos)}), dentro de la tolerancia de "
                      f"{pesos(_umbral(linea, reglas))}.", c, reglas, linea)


def repartir(pendientes: Sequence[CfdiEnCorrida], lineas: Sequence[CandidatoReporte],
             reglas: ReglasConciliacion) -> dict[str, VeredictoConciliacion]:
    """{uuid: veredicto} de los CFDIs elegibles pendientes contra las líneas (puro, sin orden).

    Rondas de «mejor pareja mutua»: un par (CFDI, línea) se concilia si la línea es la ÚNICA más cercana
    del CFDI dentro de la tolerancia y el CFDI es el ÚNICO más cercano de la línea. Todo se calcula sobre
    conjuntos: permutar la entrada o sus ids no cambia el resultado.
    """
    libres = {linea.id: linea for linea in lineas if not linea.conciliado_con}
    #: Quién ampara cada línea ocupada: los pares vigentes y los que se forman en este mismo reparto.
    amparadas = {linea.id: linea.conciliado_con for linea in lineas if linea.conciliado_con}
    por_asignar = {c.uuid: c for c in pendientes}
    resultado: dict[str, VeredictoConciliacion] = {}
    while True:
        mejor_linea = {
            u: _mas_cercanas(c, [x for x in libres.values() if _compatible(c, x) and _dentro(c, x, reglas)],
                             reglas)
            for u, c in por_asignar.items()
        }
        pares = []
        for u, cercanas in mejor_linea.items():
            if len(cercanas) != 1:
                continue
            linea = cercanas[0]
            rivales = [c for c in por_asignar.values() if _compatible(c, linea) and _dentro(c, linea, reglas)]
            mejores = _mas_cercanas_cfdi(linea, rivales, reglas)
            if [c.uuid for c in mejores] == [u]:
                pares.append((por_asignar[u], linea))
        if not pares:
            break
        for c, linea in pares:
            resultado[c.uuid] = _par(c, linea, reglas)
            amparadas[linea.id] = c.uuid
            del por_asignar[c.uuid]
            del libres[linea.id]
    for u, c in por_asignar.items():
        compatibles = [x for x in lineas if _compatible(c, x)]
        libres_dentro = [x for x in libres.values() if _compatible(c, x) and _dentro(c, x, reglas)]
        rivales = sorted({
            otro.uuid for otro in por_asignar.values() if otro.uuid != u
            and any(_compatible(otro, x) and _dentro(otro, x, reglas) for x in libres_dentro)
        })
        resultado[u] = _sin_pareja(c, compatibles, libres_dentro, rivales, amparadas, reglas)
    return resultado


def _mas_cercanas_cfdi(linea: CandidatoReporte, cfdis: Sequence[CfdiEnCorrida],
                       reglas: ReglasConciliacion) -> list[CfdiEnCorrida]:
    if not cfdis:
        return []
    minimo = min(abs(_diferencia(c, linea, reglas)) for c in cfdis)
    return [c for c in cfdis if abs(_diferencia(c, linea, reglas)) == minimo]


def conciliar(
    monto_centavos: int,
    periodo: str,
    rfc_emisor: str,
    candidatos: list[CandidatoReporte],
    *,
    tolerancia_centavos: int,
    tolerancia_porcentaje: float | Decimal,
    tipo: str = "I",
) -> VeredictoConciliacion:
    """UN comprobante (su monto a comparar) contra sus líneas candidatas. Mismo criterio que la corrida.

    Sólo son candidatas las líneas del mismo periodo y RFC (se normalizan espacios y mayúsculas) y del
    signo que ampara su tipo. Si dos o más cuadran igual de bien, es un EMPATE: no se toma la primera.
    """
    c = CfdiEnCorrida(id=0, uuid="(este)", periodo=periodo, rfc_emisor=rfc_emisor,
                      total_centavos=monto_centavos, estado=E.VALIDADO, tipo=tipo)
    reglas = ReglasConciliacion(tolerancia_centavos=tolerancia_centavos,
                                tolerancia_porcentaje=Decimal(str(tolerancia_porcentaje)), base="NETO")
    return repartir([c], candidatos, reglas)["(este)"]


def puede_amparar(c: CfdiEnCorrida, linea: CandidatoReporte | None,
                  reglas: ReglasConciliacion) -> str | None:
    """Por qué un par vigente (CFDI CONCILIADO por el motor ↔ su línea) ya no se sostiene, o None.

    La tolerancia NO entra: un par vigente se conserva aunque las tolerancias cambien. Sí entran la línea
    (que exista y sea de su agencia, periodo y signo) y las reglas de elegibilidad encendidas.
    """
    if linea is None:
        return "su línea del reporte ya no existe"
    if not _compatible(c, linea):
        return f"la línea {_nombre(linea)} ya no es de su agencia, periodo o signo"
    motivo = elegibilidad(c, reglas)
    return None if motivo is None else motivo[1]


def planear_corrida(
    cfdis: Sequence[CfdiEnCorrida],
    reportes: Sequence[CandidatoReporte],
    reglas: ReglasConciliacion | None = None,
    **tolerancias,
) -> PlanCorrida:
    """Decide, SIN tocar la base, el veredicto de cada CFDI conciliable del periodo.

    1. Pares vigentes: las aceptaciones MANUALES se conservan; los del motor se conservan si el CFDI aún
       puede amparar su línea; si una regla lo impide, van a `perdidos` (la corrida se detendrá).
    2. Excepciones dadas de BAJA por una persona no las re-concilia el motor: las decide una persona.
    3. Los demás pendientes: primero su elegibilidad (veto por método de pago, IVA); después el reparto
       por conjuntos contra las líneas libres.
    """
    reglas = reglas or ReglasConciliacion(**tolerancias)
    plan = PlanCorrida()
    por_id = {linea.id: linea for linea in reportes}
    ocupadas: dict[int, str] = {}
    for c in cfdis:
        if c.estado is not E.CONCILIADO:
            continue
        linea = por_id.get(c.reporte_id) if c.reporte_id is not None else None
        if c.metodo is MetodoMatch.MANUAL:
            plan.conservados.append(c)
        elif (motivo := puede_amparar(c, linea, reglas)) is None:
            plan.conservados.append(c)
        else:
            plan.perdidos.append((c, motivo))
        if c.reporte_id is not None:
            ocupadas.setdefault(c.reporte_id, c.uuid)

    pendientes = [c for c in cfdis if c.estado in (E.VALIDADO, E.EN_EXCEPCION) and c.regla != R.BAJA_MANUAL]
    elegibles = []
    for c in pendientes:
        motivo = elegibilidad(c, reglas)
        if motivo is None:
            elegibles.append(c)
        else:
            plan.decisiones.append((c, _veredicto(ResultadoMatch.PARCIAL, motivo[0], motivo[1], c, reglas)))
    lineas = [
        CandidatoReporte(id=x.id, periodo=x.periodo, rfc_agencia=x.rfc_agencia,
                         comision_centavos=x.comision_centavos, boletos=x.boletos,
                         conciliado_con=ocupadas.get(x.id), clave=x.clave)
        for x in reportes
    ]
    veredictos = repartir(elegibles, lineas, reglas)
    plan.decisiones += [(c, veredictos[c.uuid]) for c in elegibles]
    return plan


# --------------------------------------------------------------------------- #
# Sobre la base (sin commit)
# --------------------------------------------------------------------------- #


def aplicar_veredicto(db: Session, cfdi: Cfdi, veredicto: VeredictoConciliacion) -> Conciliacion:
    """Persiste el veredicto del motor y mueve el estado del CFDI (sin commit)."""
    conciliacion = cfdi.conciliacion or Conciliacion(cfdi=cfdi)
    conciliacion.resultado = veredicto.resultado
    conciliacion.reporte_id = veredicto.reporte_id
    conciliacion.diferencia_centavos = veredicto.diferencia_centavos
    conciliacion.motivo = veredicto.motivo
    conciliacion.regla = veredicto.regla.value
    conciliacion.monto_comparado_centavos = veredicto.monto_comparado_centavos
    conciliacion.base_comparacion = veredicto.base
    conciliacion.metodo = MetodoMatch.AUTOMATICO
    conciliacion.resuelta_por_id = None
    conciliacion.nota_resolucion = None
    conciliacion.conciliada_en = utcnow()
    cfdi.estado = E.CONCILIADO if veredicto.resultado is ResultadoMatch.MATCH else E.EN_EXCEPCION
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
    linea: ReporteVenta | None = None,
) -> Conciliacion:
    """Cierra una excepción con criterio humano (sin commit).

    `aceptar=True`  → se da por conciliado: resultado MATCH y CFDI CONCILIADO. Con `linea` (p. ej. al
    resolver un EMPATE) el analista dice CUÁL línea ampara: debe ser de su agencia, periodo y signo, y estar
    libre; la diferencia se recalcula contra ella.
    `aceptar=False` → se RESPETA el veredicto del motor y el CFDI se queda en excepción.
    En ambos casos queda quién resolvió y con qué nota. Lanza `TransicionInvalida` si no está EN_EXCEPCION.
    """
    exigir_estado(conciliacion.cfdi, "resolver")
    if linea is not None and not aceptar:
        raise ValueError("Sólo al aceptar se elige la línea que ampara.")
    if aceptar and (linea or conciliacion.reporte) is not None:
        # Aceptar contra una línea que ya ampara otro CFDI sería el pago doble que K4 señala.
        _exigir_linea_libre(db, conciliacion, linea or conciliacion.reporte)
    if linea is not None:
        monto = conciliacion.monto_comparado_centavos or conciliacion.cfdi.base_centavos
        conciliacion.reporte_id = linea.id
        conciliacion.diferencia_centavos = monto - abs(linea.comision_centavos)
    conciliacion.metodo = MetodoMatch.MANUAL
    conciliacion.resuelta_por_id = usuario_id
    conciliacion.nota_resolucion = nota
    conciliacion.conciliada_en = utcnow()
    if aceptar:
        conciliacion.resultado = ResultadoMatch.MATCH
        conciliacion.cfdi.estado = E.CONCILIADO
    else:
        conciliacion.cfdi.estado = E.EN_EXCEPCION
    db.add(conciliacion)
    db.flush()
    return conciliacion


class LineaNoDisponible(ValueError):
    """La línea elegida a mano no es de la agencia, periodo o signo del CFDI, o ya la ampara otro."""


def _exigir_linea_libre(db: Session, conciliacion: Conciliacion, linea: ReporteVenta) -> None:
    cfdi = conciliacion.cfdi
    vista = CfdiEnCorrida(id=cfdi.id, uuid=cfdi.uuid, periodo=cfdi.periodo, rfc_emisor=cfdi.rfc_emisor,
                          total_centavos=cfdi.total_centavos, estado=cfdi.estado, tipo=cfdi.tipo_comprobante)
    candidata = CandidatoReporte(id=linea.id, periodo=linea.periodo, rfc_agencia=linea.rfc_agencia,
                                 comision_centavos=linea.comision_centavos)
    if not _compatible(vista, candidata):
        raise LineaNoDisponible(f"La línea {linea.clave} no es de la agencia, el periodo o el signo del "
                                "CFDI.")
    ocupada = db.scalar(select(Cfdi.uuid).join(Conciliacion, Conciliacion.cfdi_id == Cfdi.id).where(
        Conciliacion.reporte_id == linea.id, Cfdi.estado == E.CONCILIADO, Cfdi.id != cfdi.id))
    if ocupada:
        raise LineaNoDisponible(f"La línea {linea.clave} ya la ampara el CFDI {ocupada}.")


def dar_de_baja(db: Session, conciliacion: Conciliacion, *, usuario_id: int, motivo: str) -> Conciliacion:
    """Una persona, con su nombre y un motivo, saca de CONCILIADO un par vigente (reducción LEGÍTIMA).

    El CFDI vuelve a EN_EXCEPCION con la regla BAJA_MANUAL y su línea queda libre; el motor no lo vuelve a
    conciliar solo (lo decide una persona con `resolver_manual`).
    """
    exigir_estado(conciliacion.cfdi, "baja")
    if len(motivo.strip()) < 5:
        raise ValueError("La baja exige un motivo (mínimo 5 caracteres).")
    conciliacion.resultado = ResultadoMatch.PARCIAL
    conciliacion.regla = R.BAJA_MANUAL.value
    conciliacion.metodo = MetodoMatch.MANUAL
    conciliacion.resuelta_por_id = usuario_id
    conciliacion.nota_resolucion = motivo.strip()[:500]
    conciliacion.conciliada_en = utcnow()
    conciliacion.cfdi.estado = E.EN_EXCEPCION
    db.add(conciliacion)
    db.flush()
    return conciliacion


def cancelar_cfdi(db: Session, cfdi: Cfdi, *, motivo: str) -> Cfdi:
    """Cancelación ante el SAT: el CFDI deja de amparar y su línea vuelve a pendiente (reducción LEGÍTIMA).

    La conciliación se conserva como rastro (regla CANCELADO_SAT, con la línea que amparaba) pero ya no
    cuenta: sólo un CFDI CONCILIADO ocupa una línea. Lanza `TransicionInvalida` desde RECHAZADO o CANCELADO.
    """
    exigir_estado(cfdi, "cancelar")
    cfdi.estado = E.CANCELADO
    cfdi.motivo_estado = f"Cancelado ante el SAT: {motivo.strip()}"[:300]
    if cfdi.conciliacion is not None:
        c = cfdi.conciliacion
        linea = f"; la línea {c.reporte_id} vuelve a pendiente" if c.reporte_id is not None else ""
        c.resultado = ResultadoMatch.NO_MATCH
        c.regla = R.CANCELADO_SAT.value
        c.motivo = f"Cancelado ante el SAT: {motivo.strip()}{linea}."[:LARGO_MAX_MOTIVO]
        c.conciliada_en = utcnow()
        db.add(c)
    db.add(cfdi)
    db.flush()
    return cfdi


def cancelar_por_id(db: Session, cfdi_id: int, *, motivo: str) -> Cfdi | None:
    """Cancela leyendo la fila del CFDI con FOR UPDATE (y fresca): si una corrida del periodo está en curso,
    espera a que termine y ve su conciliación. Sin el candado, la cancelación pisaba el estado pero dejaba
    la conciliación recién creada por la corrida como MATCH. Devuelve None si el CFDI no existe."""
    cfdi = db.get(Cfdi, cfdi_id, with_for_update=True, populate_existing=True)
    if cfdi is None:
        return None
    db.refresh(cfdi, attribute_names=["conciliacion"])
    return cancelar_cfdi(db, cfdi, motivo=motivo)
