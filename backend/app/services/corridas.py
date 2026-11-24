"""Corrida de conciliación por periodo y sus CIFRAS DE CONTROL.

Una corrida vuelve a pasar por el motor los comprobantes conciliables de un periodo (p. ej. cuando llega tarde
el reporte de venta o cambian las tolerancias) y deja registradas sus cifras de control. Dos capas:

* `cifras_de_control()` — PURA: recibe filas planas y devuelve conteos, importes y la lista de descuadres
  (cuadres internos que no se cumplen). Es la que se prueba rompiéndola a propósito.
* `conciliar_periodo()` — orquestación sobre una `Session` (sin commit): planea, se DETIENE si las reglas
  vigentes sacarían de CONCILIADO a algún comprobante, aplica, verifica el invariante y registra la corrida.

Cuadres (docs/reglas.md, sección 12):

    K1  conciliados + excepciones + pendientes = recibidos      (recibidos = cargados − rechazados)
    K2  todo CFDI dictaminado (CONCILIADO / EN_EXCEPCION) tiene su conciliación
    K3  lado reporte: total − diferencia registrada = comisión VIGENTE del reporte, CFDI por CFDI
    K4  un reporte concilia a lo más un CFDI (Σ comisión por CFDI = Σ comisión de reportes distintos)
    K5  el reporte conciliado es del mismo periodo y de la misma agencia que el CFDI
    K7  Σ líneas del reporte del periodo = Σ totales declarados por sus cargas
    K8  cada CFDI recibido cuadra por dentro (conceptos = SubTotal; desglose = Total)

Con K3 y K4 el importe conciliado cuadra contra ambos lados:
    importe conciliado CFDI − conciliado sin reporte − Σ diferencias = importe conciliado del lado reporte.
"""
from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.domain.models import (
    CargaReporteVenta,
    Cfdi,
    CorridaConciliacion,
    EstadoCfdi,
    ReporteVenta,
)
from app.services.conciliacion import (
    CandidatoReporte,
    CfdiEnCorrida,
    ReduceLoConciliado,
    aplicar_veredicto,
    planear_corrida,
)
from app.services.validacion import ErrorParseoCfdi, descuadres_del_cfdi, parsear_cfdi

APLICADA = "APLICADA"
DETENIDA = "DETENIDA"

E = EstadoCfdi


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
    recibidos: int
    conciliados: int
    excepciones: int
    pendientes: int
    importe_recibido_centavos: int
    importe_conciliado_cfdi_centavos: int
    importe_conciliado_reporte_centavos: int
    diferencia_conciliada_centavos: int
    conciliado_sin_reporte_centavos: int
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
    """Cifras de control de un periodo.

    `reportes` son las líneas del reporte de venta DEL periodo; `reportes_ajenos`, las de otro periodo contra
    las que haya algo conciliado (sólo para señalarlo en K5). `totales_declarados` = None si ninguna carga
    respalda al periodo.
    """
    descuadres: list[str] = []
    por_estado = Counter(f.estado for f in filas)
    cargados, rechazados = len(filas), por_estado[E.RECHAZADO]
    recibidos = cargados - rechazados
    conciliados, excepciones = por_estado[E.CONCILIADO], por_estado[E.EN_EXCEPCION]
    pendientes = por_estado[E.VALIDADO]

    # K1 · todo lo recibido está en exactamente un cajón.
    en_cajones = conciliados + excepciones + pendientes
    if en_cajones != recibidos:
        raros = sorted({f.estado.value for f in filas} - {e.value for e in (E.CONCILIADO, E.EN_EXCEPCION,
                                                                              E.VALIDADO, E.RECHAZADO)})
        descuadres.append(
            f"K1: conciliados {conciliados} + excepciones {excepciones} + pendientes {pendientes} = "
            f"{en_cajones}, pero se recibieron {recibidos} (estados fuera del ciclo: {', '.join(raros)})."
        )

    # K2 · dictaminado sin conciliación.
    huerfanos = sorted(f.uuid for f in filas if f.estado in (E.CONCILIADO, E.EN_EXCEPCION)
                       and not f.tiene_conciliacion)
    if huerfanos:
        descuadres.append(f"K2: dictaminado(s) sin conciliación registrada: {', '.join(huerfanos)}.")

    # Lado CFDI y lado reporte del importe conciliado.
    por_id = {r.id: r for r in (*reportes_ajenos, *reportes)}
    conciliados_f = [f for f in filas if f.estado is E.CONCILIADO]
    con_reporte = [f for f in conciliados_f if f.reporte_id is not None]
    importe_cfdi = sum(f.total_centavos for f in conciliados_f)
    sin_reporte = sum(f.total_centavos for f in conciliados_f if f.reporte_id is None)
    diferencia = sum(f.diferencia_centavos for f in con_reporte)

    for f in con_reporte:
        reporte = por_id.get(f.reporte_id)  # type: ignore[arg-type]
        if reporte is None or reporte.periodo != f.periodo or reporte.rfc_agencia != f.rfc_emisor:
            descuadres.append(f"K5: el CFDI {f.uuid} ({f.rfc_emisor}, {f.periodo}) está conciliado contra el "
                              f"reporte {f.reporte_id}, que no es de su agencia y periodo.")
        elif f.total_centavos - f.diferencia_centavos != reporte.comision_centavos:
            descuadres.append(
                f"K3: el CFDI {f.uuid} registra una diferencia de {f.diferencia_centavos} contra el reporte "
                f"{reporte.id}, pero la comisión vigente da {f.total_centavos - reporte.comision_centavos}: "
                "la conciliación quedó vieja."
            )
    usados = Counter(f.reporte_id for f in con_reporte)
    for reporte_id, veces in sorted(usados.items()):
        if veces > 1:
            uuids = sorted(f.uuid for f in con_reporte if f.reporte_id == reporte_id)
            descuadres.append(f"K4: el reporte {reporte_id} concilia {veces} comprobantes: "
                              f"{', '.join(uuids)}.")
    importe_reporte = sum(por_id[rid].comision_centavos for rid in usados if rid in por_id)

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
        if f.estado is not E.RECHAZADO and f.descuadres_internos:
            descuadres.append(f"K8: el CFDI {f.uuid} está {f.estado.value} y no cuadra por dentro: "
                              + " ".join(f.descuadres_internos))

    return CifrasControl(
        cargados=cargados, rechazados=rechazados, recibidos=recibidos, conciliados=conciliados,
        excepciones=excepciones, pendientes=pendientes,
        importe_recibido_centavos=sum(f.total_centavos for f in filas if f.estado is not E.RECHAZADO),
        importe_conciliado_cfdi_centavos=importe_cfdi,
        importe_conciliado_reporte_centavos=importe_reporte,
        diferencia_conciliada_centavos=diferencia,
        conciliado_sin_reporte_centavos=sin_reporte,
        total_reportado_centavos=total_reportado,
        total_declarado_centavos=total_declarado,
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


def cifras_del_periodo(db: Session, periodo: str) -> CifrasControl:
    """Cifras de control del periodo tal como está en la base (no escribe nada)."""
    cfdis = db.scalars(
        select(Cfdi).options(selectinload(Cfdi.conciliacion))
        .where(Cfdi.periodo == periodo).order_by(Cfdi.id)
    ).all()
    filas = [
        FilaCifras(
            uuid=c.uuid, periodo=c.periodo, rfc_emisor=c.rfc_emisor, estado=c.estado,
            total_centavos=c.total_centavos, tiene_conciliacion=c.conciliacion is not None,
            reporte_id=c.conciliacion.reporte_id if c.conciliacion else None,
            diferencia_centavos=c.conciliacion.diferencia_centavos if c.conciliacion else 0,
            descuadres_internos=_descuadres_internos(c) if c.estado is not E.RECHAZADO else (),
        )
        for c in cfdis
    ]
    del_periodo = db.scalars(select(ReporteVenta).where(ReporteVenta.periodo == periodo)).all()
    # Un reporte de OTRO periodo contra el que haya algo conciliado se trae aparte, para que K5 lo señale.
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
# La corrida
# --------------------------------------------------------------------------- #


def _registrar(db: Session, periodo: str, estado: str, cifras: CifrasControl, *, actor: str,
               tolerancia_centavos: int, tolerancia_porcentaje: float | Decimal,
               detalle: str = "") -> CorridaConciliacion:
    corrida = CorridaConciliacion(
        periodo=periodo, estado=estado, ejecutada_por=actor,
        tolerancia_centavos=tolerancia_centavos,
        tolerancia_porcentaje=str(Decimal(str(tolerancia_porcentaje))),
        cargados=cifras.cargados, rechazados=cifras.rechazados, recibidos=cifras.recibidos,
        conciliados=cifras.conciliados, excepciones=cifras.excepciones, pendientes=cifras.pendientes,
        importe_recibido_centavos=cifras.importe_recibido_centavos,
        importe_conciliado_cfdi_centavos=cifras.importe_conciliado_cfdi_centavos,
        importe_conciliado_reporte_centavos=cifras.importe_conciliado_reporte_centavos,
        diferencia_conciliada_centavos=cifras.diferencia_conciliada_centavos,
        conciliado_sin_reporte_centavos=cifras.conciliado_sin_reporte_centavos,
        total_reportado_centavos=cifras.total_reportado_centavos,
        total_declarado_centavos=cifras.total_declarado_centavos,
        cuadra=cifras.cuadra,
        descuadres=json.dumps(list(cifras.descuadres), ensure_ascii=False),
        detalle=detalle,
    )
    db.add(corrida)
    db.flush()
    return corrida


def conciliar_periodo(
    db: Session,
    periodo: str,
    *,
    tolerancia_centavos: int,
    tolerancia_porcentaje: float | Decimal,
    actor: str,
) -> CorridaConciliacion:
    """Re-concilia el periodo con las reglas dadas y registra la corrida con sus cifras (sin commit).

    Si las reglas vigentes sacarían de CONCILIADO a algún comprobante, NO se aplica nada: la corrida queda
    DETENIDA con la lista de lo que se perdería (y las cifras del periodo tal como estaba). En PostgreSQL los
    CFDIs y los reportes del periodo se leen con FOR UPDATE: dos corridas simultáneas se serializan.
    """
    cfdis = db.scalars(
        select(Cfdi).where(Cfdi.periodo == periodo).order_by(Cfdi.id).with_for_update()
    ).all()
    reportes = db.scalars(
        select(ReporteVenta).where(ReporteVenta.periodo == periodo)
        .order_by(ReporteVenta.id).with_for_update()
    ).all()
    vistas = [
        CfdiEnCorrida(id=c.id, uuid=c.uuid, periodo=c.periodo, rfc_emisor=c.rfc_emisor,
                      total_centavos=c.total_centavos, estado=c.estado,
                      metodo=c.conciliacion.metodo if c.conciliacion else None,
                      reporte_id=c.conciliacion.reporte_id if c.conciliacion else None)
        for c in cfdis
    ]
    plan = planear_corrida(
        vistas,
        [CandidatoReporte(id=r.id, periodo=r.periodo, rfc_agencia=r.rfc_agencia,
                          comision_centavos=r.comision_centavos, boletos=r.boletos) for r in reportes],
        tolerancia_centavos=tolerancia_centavos, tolerancia_porcentaje=tolerancia_porcentaje,
    )
    tolerancias = {"tolerancia_centavos": tolerancia_centavos,
                   "tolerancia_porcentaje": tolerancia_porcentaje}

    if plan.perdidos:
        detalle = "Se detuvo sin aplicar nada: con estas reglas dejarían de estar CONCILIADOS " + "; ".join(
            f"{c.uuid} ({v.regla.value}: {v.motivo})" for c, v in plan.perdidos
        )
        return _registrar(db, periodo, DETENIDA, cifras_del_periodo(db, periodo), actor=actor,
                          detalle=detalle, **tolerancias)

    antes = {c.id for c in cfdis if c.estado is E.CONCILIADO}
    por_id = {c.id: c for c in cfdis}
    for vista, veredicto in plan.decisiones:
        aplicar_veredicto(db, por_id[vista.id], veredicto)
    db.flush()

    despues = {c.id for c in cfdis if c.estado is E.CONCILIADO}
    if not antes <= despues:  # el plan lo impide; si pasara, mejor detener que soltar resultados
        perdidos = sorted(por_id[i].uuid for i in antes - despues)
        raise ReduceLoConciliado(f"La corrida de {periodo} sacaría de CONCILIADO a {', '.join(perdidos)}.")
    return _registrar(db, periodo, APLICADA, cifras_del_periodo(db, periodo), actor=actor, **tolerancias)
