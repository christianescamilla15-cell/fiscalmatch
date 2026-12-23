"""Corrida de conciliación por periodo, sus CIFRAS DE CONTROL y la restauración desde una corrida anterior.

La conciliación ocurre aquí, por periodo, y no al cargar cada CFDI: así el resultado no depende del orden en
que llegan los comprobantes ni las líneas (`conciliacion.repartir` decide por conjuntos).

* `cifras_de_control()` — PURA: conteos, importes y la lista de descuadres. Se prueba rompiéndola a propósito.
* `conciliar_periodo()` — sobre una `Session` (sin commit): planea; si una REGLA sacaría de CONCILIADO a un
  comprobante que todavía puede amparar su línea, se DETIENE sin aplicar nada; si no, aplica, clasifica las
  reducciones LEGÍTIMAS contra la corrida anterior (cancelación ante el SAT, baja de una persona con nombre y
  motivo), guarda la foto de pares y registra la corrida.
* `restaurar_corrida()` — vuelve a los pares de una corrida anterior (por id o por fecha), salvo lo cancelado.

Cuadres (docs/reglas.md, sección 12). Lado CFDI, con «recibidos» contado desde una fuente INDEPENDIENTE del
estado (sus resultados de validación: aprobó todo, es I o E, no está cancelado ni es un previo):
    K0  cargados = rechazados + no conciliables + cancelados + previos sin XML + recibidos
    K1  conciliados + excepciones + pendientes = recibidos
    K2  todo CFDI dictaminado (CONCILIADO / EN_EXCEPCION) tiene su conciliación
Ambos lados, en la MISMA base (lo comparado de cada CFDI) y con signo (E y sus líneas negativas restan):
    K3  CFDI por CFDI: monto comparado − diferencia = |comisión VIGENTE| de su línea
    K4  una línea la ampara a lo más un CFDI
    K5  la línea es de la agencia y el periodo del CFDI, y de su signo (I ↔ positiva, E ↔ negativa)
Lado reporte:
    K6  líneas = conciliadas + sin factura + en cero (una línea en cero «amparada» lo rompe)
    K7  Σ líneas del periodo = Σ totales declarados por sus cargas
    K8  cada CFDI recibido cuadra por dentro (conceptos = SubTotal; desglose = Total)
"""
from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.domain.models import (
    CargaReporteVenta,
    Cfdi,
    Conciliacion,
    CorridaConciliacion,
    EstadoCfdi,
    MetodoMatch,
    ParCorrida,
    ReglaConciliacion,
    ReporteVenta,
    ResultadoMatch,
    utcnow,
)
from app.services.conciliacion import (
    CandidatoReporte,
    CfdiEnCorrida,
    ReduceLoConciliado,
    ReglasConciliacion,
    aplicar_veredicto,
    planear_corrida,
)
from app.services.validacion import ErrorParseoCfdi, descuadres_del_cfdi, parsear_cfdi

APLICADA = "APLICADA"
DETENIDA = "DETENIDA"
RESTAURADA = "RESTAURADA"
E = EstadoCfdi
EN_CICLO = (E.VALIDADO, E.CONCILIADO, E.EN_EXCEPCION)


class SinCorridaAnterior(LookupError):
    """No hay una corrida aplicada del periodo a la cual volver."""


@dataclass(frozen=True)
class FilaCifras:
    """Un CFDI del periodo, ya aplanado (sin ORM)."""

    uuid: str
    periodo: str
    rfc_emisor: str
    estado: EstadoCfdi
    total_centavos: int
    tiene_conciliacion: bool = False
    reporte_id: int | None = None
    diferencia_centavos: int = 0
    descuadres_internos: tuple[str, ...] = ()
    tipo: str = "I"
    #: Lo que se comparó (base o Total); None ⇒ el Total (filas viejas de las pruebas).
    monto_comparado_centavos: int | None = None
    #: ¿Aprobó TODAS sus reglas fiscales? Sale de sus validaciones, no de su estado.
    aprobado_fiscal: bool = True

    @property
    def signo(self) -> int:
        return -1 if self.tipo == "E" else 1

    @property
    def monto(self) -> int:
        return self.total_centavos if self.monto_comparado_centavos is None else self.monto_comparado_centavos


@dataclass(frozen=True)
class ReporteCifras:
    id: int
    periodo: str
    rfc_agencia: str
    comision_centavos: int


@dataclass(frozen=True)
class CifrasControl:
    cargados: int
    rechazados: int
    no_conciliables: int
    cancelados: int
    previos_sin_xml: int
    recibidos: int
    conciliados: int
    excepciones: int
    pendientes: int
    lineas: int
    lineas_conciliadas: int
    lineas_sin_factura: int
    lineas_en_cero: int
    importe_conciliado_cfdi_centavos: int
    importe_conciliado_reporte_centavos: int
    diferencia_conciliada_centavos: int
    conciliado_sin_reporte_centavos: int
    importe_sin_factura_centavos: int
    total_reportado_centavos: int
    total_declarado_centavos: int | None
    descuadres: tuple[str, ...]

    @property
    def cuadra(self) -> bool:
        return not self.descuadres


def cifras_de_control(
    filas: Sequence[FilaCifras],
    reportes: Sequence[ReporteCifras],
    totales_declarados: Sequence[int] | None,
    *,
    reportes_ajenos: Sequence[ReporteCifras] = (),
) -> CifrasControl:
    """Cifras de control de un periodo (puras).

    `reportes`: las líneas DEL periodo; `reportes_ajenos`: las de otro periodo contra las que haya algo
    conciliado (sólo para señalarlo en K5). `totales_declarados` = None si ninguna carga respalda al periodo.
    """
    descuadres: list[str] = []
    por_estado = Counter(f.estado for f in filas)
    cargados = len(filas)
    rechazados, no_conciliables = por_estado[E.RECHAZADO], por_estado[E.NO_CONCILIABLE]
    cancelados, previos = por_estado[E.CANCELADO], por_estado[E.RECIBIDO]
    recibidos = sum(1 for f in filas if f.aprobado_fiscal and f.tipo in ("I", "E")
                    and f.estado not in (E.CANCELADO, E.RECIBIDO))
    conciliados, excepciones = por_estado[E.CONCILIADO], por_estado[E.EN_EXCEPCION]
    pendientes = por_estado[E.VALIDADO]

    # K0 · lo cargado, en exactamente un cajón (un CFDI en el ciclo que reprobó su validación lo rompe).
    if rechazados + no_conciliables + cancelados + previos + recibidos != cargados:
        descuadres.append(
            f"K0: rechazados {rechazados} + no conciliables {no_conciliables} + cancelados {cancelados} + "
            f"previos {previos} + recibidos {recibidos} ≠ cargados {cargados}."
        )
    # K1 · todo lo recibido está en exactamente un cajón del ciclo.
    if conciliados + excepciones + pendientes != recibidos:
        descuadres.append(
            f"K1: conciliados {conciliados} + excepciones {excepciones} + pendientes {pendientes} = "
            f"{conciliados + excepciones + pendientes}, pero se recibieron {recibidos}."
        )
    # K2 · dictaminado sin conciliación.
    huerfanos = sorted(f.uuid for f in filas if f.estado in (E.CONCILIADO, E.EN_EXCEPCION)
                       and not f.tiene_conciliacion)
    if huerfanos:
        descuadres.append(f"K2: dictaminado(s) sin conciliación registrada: {', '.join(huerfanos)}.")

    por_id = {r.id: r for r in (*reportes_ajenos, *reportes)}
    conciliados_f = [f for f in filas if f.estado is E.CONCILIADO]
    con_linea = [f for f in conciliados_f if f.reporte_id is not None]
    importe_cfdi = sum(f.signo * f.monto for f in conciliados_f)
    sin_reporte = sum(f.signo * f.monto for f in conciliados_f if f.reporte_id is None)
    diferencia = sum(f.signo * f.diferencia_centavos for f in con_linea)

    for f in con_linea:
        linea = por_id.get(f.reporte_id)  # type: ignore[arg-type]
        if (linea is None or linea.periodo != f.periodo or linea.rfc_agencia != f.rfc_emisor
                or linea.comision_centavos == 0 or (linea.comision_centavos > 0) != (f.signo > 0)):
            descuadres.append(f"K5: el CFDI {f.uuid} ({f.tipo}, {f.rfc_emisor}, {f.periodo}) está conciliado "
                              f"contra la línea {f.reporte_id}, que no es de su agencia, periodo o signo.")
        elif f.monto - f.diferencia_centavos != abs(linea.comision_centavos):
            descuadres.append(
                f"K3: el CFDI {f.uuid} registra una diferencia de {f.diferencia_centavos} contra la línea "
                f"{linea.id}, pero con la comisión vigente da {f.monto - abs(linea.comision_centavos)}: "
                "la conciliación quedó vieja."
            )
    usados = Counter(f.reporte_id for f in con_linea)
    for reporte_id, veces in sorted(usados.items()):
        if veces > 1:
            uuids = sorted(f.uuid for f in con_linea if f.reporte_id == reporte_id)
            descuadres.append(f"K4: la línea {reporte_id} la amparan {veces} comprobantes: "
                              f"{', '.join(uuids)}.")
    importe_reporte = sum(por_id[rid].comision_centavos for rid in usados if rid in por_id)

    # K6 · lado reporte: cada línea del periodo en exactamente un cajón.
    del_periodo = {r.id: r for r in reportes}
    conciliadas = {rid for rid in usados if rid in del_periodo}
    en_cero = {r.id for r in reportes if r.comision_centavos == 0}
    sin_factura = {r.id for r in reportes if r.comision_centavos != 0 and r.id not in conciliadas}
    if len(conciliadas) + len(sin_factura) + len(en_cero) != len(reportes):
        descuadres.append(
            f"K6: líneas conciliadas {len(conciliadas)} + sin factura {len(sin_factura)} + en cero "
            f"{len(en_cero)} = {len(conciliadas) + len(sin_factura) + len(en_cero)}, pero el periodo tiene "
            f"{len(reportes)} "
            "(una línea en cero no la ampara nada)."
        )

    # K7 · el reporte del periodo contra lo que declararon sus cargas.
    total_reportado = sum(r.comision_centavos for r in reportes)
    total_declarado = None if totales_declarados is None else sum(totales_declarados)
    if total_declarado is None and reportes:
        descuadres.append(f"K7: las {len(reportes)} línea(s) del reporte del periodo no vienen de una carga "
                          "registrada: no hay total declarado contra qué cuadrarlas.")
    elif total_declarado is not None and total_declarado != total_reportado:
        descuadres.append(f"K7: las líneas del periodo suman {total_reportado} y sus cargas declararon "
                          f"{total_declarado}.")

    # K8 · cuadre interno de cada comprobante que entró a la conciliación.
    for f in filas:
        if f.estado in EN_CICLO and f.descuadres_internos:
            descuadres.append(f"K8: el CFDI {f.uuid} está {f.estado.value} y no cuadra por dentro: "
                              + " ".join(f.descuadres_internos))

    return CifrasControl(
        cargados=cargados, rechazados=rechazados, no_conciliables=no_conciliables, cancelados=cancelados,
        previos_sin_xml=previos, recibidos=recibidos, conciliados=conciliados, excepciones=excepciones,
        pendientes=pendientes, lineas=len(reportes), lineas_conciliadas=len(conciliadas),
        lineas_sin_factura=len(sin_factura), lineas_en_cero=len(en_cero),
        importe_conciliado_cfdi_centavos=importe_cfdi, importe_conciliado_reporte_centavos=importe_reporte,
        diferencia_conciliada_centavos=diferencia, conciliado_sin_reporte_centavos=sin_reporte,
        importe_sin_factura_centavos=sum(del_periodo[i].comision_centavos for i in sin_factura),
        total_reportado_centavos=total_reportado, total_declarado_centavos=total_declarado,
        descuadres=tuple(descuadres),
    )


# --------------------------------------------------------------------------- #
# Lectura del periodo desde la base
# --------------------------------------------------------------------------- #


def _descuadres_internos(cfdi: Cfdi) -> tuple[str, ...]:
    try:
        return tuple(descuadres_del_cfdi(parsear_cfdi(cfdi.xml_original)))
    except ErrorParseoCfdi as exc:
        return (f"su XML no se pudo leer: {exc}",)


def _cfdis_del_periodo(db: Session, periodo: str, *, para_actualizar: bool = False) -> list[Cfdi]:
    consulta = (select(Cfdi).options(selectinload(Cfdi.conciliacion), selectinload(Cfdi.validaciones))
                .where(Cfdi.periodo == periodo).order_by(Cfdi.id))
    return list(db.scalars(consulta.with_for_update() if para_actualizar else consulta))


def cifras_del_periodo(db: Session, periodo: str) -> CifrasControl:
    """Cifras de control del periodo tal como está en la base (no escribe nada)."""
    filas = [
        FilaCifras(
            uuid=c.uuid, periodo=c.periodo, rfc_emisor=c.rfc_emisor, estado=c.estado,
            total_centavos=c.total_centavos, tiene_conciliacion=c.conciliacion is not None,
            reporte_id=c.conciliacion.reporte_id if c.conciliacion else None,
            diferencia_centavos=c.conciliacion.diferencia_centavos if c.conciliacion else 0,
            descuadres_internos=_descuadres_internos(c) if c.estado in EN_CICLO else (),
            tipo=c.tipo_comprobante,
            aprobado_fiscal=bool(c.validaciones) and all(v.aprobada for v in c.validaciones),
            monto_comparado_centavos=(c.conciliacion.monto_comparado_centavos
                                      if c.conciliacion and c.conciliacion.base_comparacion else None),
        )
        for c in _cfdis_del_periodo(db, periodo)
    ]
    del_periodo = db.scalars(select(ReporteVenta).where(ReporteVenta.periodo == periodo)).all()
    ajenos_ids = {f.reporte_id for f in filas if f.reporte_id is not None} - {r.id for r in del_periodo}
    ajenos = []
    if ajenos_ids:  # sin la guarda, `IN ()` vacío: cada motor lo traduce a su manera
        ajenos = list(db.scalars(select(ReporteVenta).where(ReporteVenta.id.in_(ajenos_ids))))
    declarados = [int(t) for t in db.scalars(
        select(CargaReporteVenta.total_declarado_centavos).where(CargaReporteVenta.periodo == periodo)
    )]

    def _plana(r: ReporteVenta) -> ReporteCifras:
        return ReporteCifras(r.id, r.periodo, r.rfc_agencia, r.comision_centavos)

    return cifras_de_control(filas, [_plana(r) for r in del_periodo], declarados or None,
                             reportes_ajenos=[_plana(r) for r in ajenos])


# --------------------------------------------------------------------------- #
# Corrida, foto de pares y reducciones legítimas
# --------------------------------------------------------------------------- #


def vista(c: Cfdi) -> CfdiEnCorrida:
    conc = c.conciliacion
    try:
        conceptos = max(1, parsear_cfdi(c.xml_original).conceptos) if c.xml_original else 1
    except ErrorParseoCfdi:
        conceptos = 1
    return CfdiEnCorrida(
        id=c.id, uuid=c.uuid, periodo=c.periodo, rfc_emisor=c.rfc_emisor, total_centavos=c.total_centavos,
        estado=c.estado, metodo=conc.metodo if conc else None, reporte_id=conc.reporte_id if conc else None,
        tipo=c.tipo_comprobante, base_centavos=c.base_centavos, impuestos_centavos=c.impuestos_centavos,
        conceptos=conceptos, metodo_pago=c.metodo_pago, forma_pago=c.forma_pago,
        regla=conc.regla if conc else "",
    )


def _ultima_foto(db: Session, periodo: str, *, hasta: datetime | None = None) -> CorridaConciliacion | None:
    consulta = (select(CorridaConciliacion)
                .where(CorridaConciliacion.periodo == periodo,
                       CorridaConciliacion.estado.in_([APLICADA, RESTAURADA]))
                .order_by(CorridaConciliacion.id.desc()))
    if hasta is not None:
        consulta = consulta.where(CorridaConciliacion.ejecutada_en <= hasta)
    return db.scalars(consulta.limit(1)).first()


def _reducciones_legitimas(
    db: Session, anterior: CorridaConciliacion | None, cfdis: Sequence[Cfdi]
) -> list[str]:
    """Pares CONCILIADOS en la corrida anterior que ya no lo están, cada uno con su causa legítima.

    Si alguno no tiene causa legítima (ni cancelación ni baja de una persona), es un defecto del motor: se
    lanza `ReduceLoConciliado` antes de registrar nada.
    """
    if anterior is None:
        return []
    fotos = select(ParCorrida).where(ParCorrida.corrida_id == anterior.id,
                                     ParCorrida.estado == E.CONCILIADO.value)
    antes = {p.cfdi_id for p in db.scalars(fotos)}
    por_id = {c.id: c for c in cfdis}
    legitimas, sin_causa = [], []
    for cfdi_id in sorted(antes):
        c = por_id.get(cfdi_id)
        if c is None or c.estado is E.CONCILIADO:
            continue
        if c.estado is E.CANCELADO:
            legitimas.append(f"{c.uuid}: {c.motivo_estado}")
        elif c.conciliacion is not None and c.conciliacion.regla == ReglaConciliacion.BAJA_MANUAL.value:
            legitimas.append(f"{c.uuid}: baja de la persona {c.conciliacion.resuelta_por_id} — "
                             f"{c.conciliacion.nota_resolucion}")
        else:
            sin_causa.append(c.uuid)
    if sin_causa:
        raise ReduceLoConciliado(f"Dejaron de estar CONCILIADOS sin causa legítima: {', '.join(sin_causa)}.")
    return legitimas


def _foto(db: Session, corrida: CorridaConciliacion, cfdis: Sequence[Cfdi]) -> None:
    for c in cfdis:
        conc = c.conciliacion
        db.add(ParCorrida(
            corrida_id=corrida.id, cfdi_id=c.id, uuid=c.uuid, estado=c.estado.value,
            tiene_conciliacion=conc is not None,
            reporte_id=conc.reporte_id if conc else None, resultado=conc.resultado.value if conc else "",
            regla=conc.regla if conc else "", diferencia_centavos=conc.diferencia_centavos if conc else 0,
            monto_comparado_centavos=conc.monto_comparado_centavos if conc else 0,
            base_comparacion=conc.base_comparacion if conc else "", motivo=conc.motivo if conc else "",
            metodo=conc.metodo.value if conc else "", resuelta_por_id=conc.resuelta_por_id if conc else None,
            nota_resolucion=conc.nota_resolucion if conc else None,
        ))
    db.flush()


def _registrar(db: Session, periodo: str, estado: str, cifras: CifrasControl, *, actor: str,
               reglas: ReglasConciliacion, detalle: str = "", legitimas: Sequence[str] = (),
               restaurada_desde_id: int | None = None) -> CorridaConciliacion:
    corrida = CorridaConciliacion(
        periodo=periodo, estado=estado, ejecutada_por=actor, reglas=reglas.como_texto(),
        restaurada_desde_id=restaurada_desde_id,
        **{campo: getattr(cifras, campo) for campo in (
            "cargados", "rechazados", "no_conciliables", "cancelados", "previos_sin_xml", "recibidos",
            "conciliados", "excepciones", "pendientes", "lineas", "lineas_conciliadas", "lineas_sin_factura",
            "lineas_en_cero", "importe_conciliado_cfdi_centavos", "importe_conciliado_reporte_centavos",
            "diferencia_conciliada_centavos", "conciliado_sin_reporte_centavos",
            "importe_sin_factura_centavos", "total_reportado_centavos", "total_declarado_centavos")},
        cuadra=cifras.cuadra, descuadres=json.dumps(list(cifras.descuadres), ensure_ascii=False),
        reducciones_legitimas=json.dumps(list(legitimas), ensure_ascii=False), detalle=detalle,
    )
    db.add(corrida)
    db.flush()
    return corrida


def _lineas(db: Session, periodo: str) -> list[ReporteVenta]:
    return list(db.scalars(select(ReporteVenta).where(ReporteVenta.periodo == periodo)
                           .order_by(ReporteVenta.id).with_for_update()))


def conciliar_periodo(
    db: Session,
    periodo: str,
    *,
    reglas: ReglasConciliacion | None = None,
    actor: str,
    **tolerancias,
) -> CorridaConciliacion:
    """Concilia el periodo con las reglas dadas y registra la corrida con sus cifras (sin commit).

    Si una REGLA sacaría de CONCILIADO a un comprobante (que ya no puede amparar su línea con las reglas
    vigentes), NO se aplica nada: la corrida queda DETENIDA con la lista. Las reducciones legítimas contra
    la corrida anterior (cancelaciones, bajas con nombre y motivo) se registran y no detienen nada. En
    PostgreSQL los CFDIs y las líneas del periodo se leen con FOR UPDATE: dos corridas se serializan.
    """
    reglas = reglas or ReglasConciliacion(**tolerancias)
    cfdis = _cfdis_del_periodo(db, periodo, para_actualizar=True)
    lineas = _lineas(db, periodo)
    plan = planear_corrida(
        [vista(c) for c in cfdis],
        [CandidatoReporte(id=r.id, periodo=r.periodo, rfc_agencia=r.rfc_agencia,
                          comision_centavos=r.comision_centavos, boletos=r.boletos, clave=r.clave)
         for r in lineas],
        reglas,
    )
    if plan.perdidos:
        detalle = ("Se detuvo sin aplicar nada: una regla sacaría de CONCILIADO a comprobantes que siguen "
                   "vigentes; " + "; ".join(f"{c.uuid} ({motivo})" for c, motivo in plan.perdidos))
        return _registrar(db, periodo, DETENIDA, cifras_del_periodo(db, periodo), actor=actor, reglas=reglas,
                          detalle=detalle)

    antes = {c.id for c in cfdis if c.estado is E.CONCILIADO}
    por_id = {c.id: c for c in cfdis}
    for c, veredicto in plan.decisiones:
        aplicar_veredicto(db, por_id[c.id], veredicto)
    db.flush()
    if not antes <= {c.id for c in cfdis if c.estado is E.CONCILIADO}:   # el plan lo impide
        raise ReduceLoConciliado(f"La corrida de {periodo} sacaría de CONCILIADO a un comprobante.")

    legitimas = _reducciones_legitimas(db, _ultima_foto(db, periodo), cfdis)
    corrida = _registrar(db, periodo, APLICADA, cifras_del_periodo(db, periodo), actor=actor, reglas=reglas,
                         legitimas=legitimas)
    _foto(db, corrida, cfdis)
    return corrida


def restaurar_corrida(
    db: Session,
    periodo: str,
    *,
    actor: str,
    motivo: str,
    corrida_id: int | None = None,
    hasta: datetime | None = None,
) -> CorridaConciliacion:
    """Vuelve los pares del periodo a los de una corrida anterior (por id, o la última hasta una fecha).

    Sólo toca CFDIs que estaban y siguen en el ciclo (VALIDADO, CONCILIADO, EN_EXCEPCION): lo cancelado ante
    el SAT no se «des-cancela» y se informa; lo que llegó después de esa corrida vuelve a pendiente.
    Registra una corrida RESTAURADA (con su propia foto, así también se puede volver a ella).
    """
    if (corrida_id is None) == (hasta is None):
        raise ValueError("Indica la corrida (id) o la fecha, una de las dos.")
    if corrida_id is not None:
        origen = db.get(CorridaConciliacion, corrida_id)
        if origen is None or origen.periodo != periodo or origen.estado not in (APLICADA, RESTAURADA):
            raise SinCorridaAnterior(f"La corrida {corrida_id} no es una corrida aplicada de {periodo}.")
    else:
        origen = _ultima_foto(db, periodo, hasta=hasta)
        if origen is None:
            raise SinCorridaAnterior(f"No hay corridas aplicadas de {periodo} hasta {hasta}.")
    fotos = {p.cfdi_id: p for p in db.scalars(select(ParCorrida).where(ParCorrida.corrida_id == origen.id))}
    cfdis = _cfdis_del_periodo(db, periodo, para_actualizar=True)
    omitidos = []
    for c in cfdis:
        foto = fotos.get(c.id)
        if c.estado is E.CANCELADO and foto is not None and foto.estado != E.CANCELADO.value:
            omitidos.append(f"{c.uuid} (cancelado después: no se restaura)")
            continue
        if c.estado not in EN_CICLO:
            continue
        if foto is None or EstadoCfdi(foto.estado) not in EN_CICLO:
            if c.conciliacion is not None:
                db.delete(c.conciliacion)
                c.conciliacion = None
            c.estado = E.VALIDADO
            continue
        c.estado = EstadoCfdi(foto.estado)
        if not foto.tiene_conciliacion:
            if c.conciliacion is not None:
                db.delete(c.conciliacion)
                c.conciliacion = None
            continue
        conc = c.conciliacion or Conciliacion(cfdi=c)
        conc.reporte_id, conc.resultado = foto.reporte_id, ResultadoMatch(foto.resultado)
        conc.regla, conc.diferencia_centavos = foto.regla, foto.diferencia_centavos
        conc.monto_comparado_centavos = foto.monto_comparado_centavos
        conc.base_comparacion = foto.base_comparacion
        conc.motivo, conc.metodo = foto.motivo, MetodoMatch(foto.metodo)
        conc.resuelta_por_id, conc.nota_resolucion = foto.resuelta_por_id, foto.nota_resolucion
        conc.conciliada_en = utcnow()
        db.add(conc)
    db.flush()
    reglas = ReglasConciliacion(**json.loads(origen.reglas or "{}"))
    detalle = (f"Restaurada desde la corrida {origen.id} ({origen.ejecutada_en:%Y-%m-%d %H:%M}): "
               f"{motivo.strip()}")
    if omitidos:
        detalle += ". No se restauraron: " + "; ".join(omitidos)
    corrida = _registrar(db, periodo, RESTAURADA, cifras_del_periodo(db, periodo), actor=actor, reglas=reglas,
                         detalle=detalle, restaurada_desde_id=origen.id)
    _foto(db, corrida, cfdis)
    return corrida
