"""Operación del analista: excepciones, resolución manual, tablero, exportación
y bitácora.

Todo este router está reservado a los roles ANALISTA y ADMIN: una agencia ve
sus propios comprobantes, pero nunca la cola de excepciones ni la bitácora.
"""
from __future__ import annotations

import csv
import io
from collections.abc import Iterator, Sequence
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import selectinload

from app.api.deps import SesionBD, UsuarioActual, registrar_auditoria, requiere_rol
from app.api.schemas import (
    PATRON_PERIODO,
    BajaIn,
    CancelacionIn,
    CargaReporteOut,
    CfdiDetalleOut,
    CfdiOut,
    ConciliacionOut,
    CorridaOut,
    EventoAuditoriaOut,
    PrevioIn,
    ReporteVentaIn,
    ResolverIn,
    RestaurarIn,
    ResumenOut,
    formatear_centavos,
    respuestas_error,
)
from app.core.config import get_settings
from app.domain.models import (
    Agencia,
    Cfdi,
    Conciliacion,
    CorridaConciliacion,
    EstadoCfdi,
    EventoAuditoria,
    ReporteVenta,
    ResultadoMatch,
    Rol,
)
from app.services.conciliacion import (
    LineaNoDisponible,
    ReglasConciliacion,
    TransicionInvalida,
    cancelar_por_id,
    dar_de_baja,
    periodo_de,
    resolver_manual,
)
from app.services.corridas import DETENIDA, SinCorridaAnterior, conciliar_periodo, restaurar_corrida
from app.services.reportes import (
    LineaReporte,
    ReporteDeclarado,
    ReporteDescuadrado,
    ReporteEnConflicto,
    cargar_reporte,
)
from app.services.validacion import REGLAS

#: La operación es territorio del analista; el administrador entra por herencia.
solo_operacion = requiere_rol(Rol.ANALISTA, Rol.ADMIN)

#: El candado se declara UNA vez, a nivel de router: ninguna ruta puede
#: quedarse sin él por olvido al agregarla.
router = APIRouter(
    prefix="/api",
    tags=["operación"],
    dependencies=[Depends(solo_operacion)],
    responses=respuestas_error(401, 403),
)

ENCABEZADOS_CSV = ["uuid", "rfc_emisor", "periodo", "total", "resultado", "diferencia", "estado", "regla"]


def motivo_de(cfdi: Cfdi, conciliacion: Conciliacion | None) -> str:
    """Por qué quedó así: la regla que decidió, TIPO_NO_CONCILIABLE (P/T), CANCELADO_SAT, o las reglas
    fiscales reprobadas (unidas por +)."""
    if cfdi.estado is EstadoCfdi.CANCELADO:
        return "CANCELADO_SAT"
    if cfdi.estado is EstadoCfdi.NO_CONCILIABLE:
        return "TIPO_NO_CONCILIABLE"
    if conciliacion is not None:
        return conciliacion.regla
    reprobadas = {v.regla for v in cfdi.validaciones if not v.aprobada}
    return "+".join(regla for regla in REGLAS if regla in reprobadas)


# --------------------------------------------------------------------------- #
# Cola de excepciones
# --------------------------------------------------------------------------- #


@router.get("/excepciones", response_model=list[CfdiOut], summary="Cola de excepciones")
def listar_excepciones(
    db: SesionBD,
    periodo: str | None = Query(default=None, max_length=10, description='Ej. "2026-08-P1"'),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[Cfdi]:
    """CFDIs que el motor no pudo cerrar solo, con su conciliación adjunta."""
    consulta = (
        select(Cfdi)
        .options(selectinload(Cfdi.conciliacion))
        .where(Cfdi.estado == EstadoCfdi.EN_EXCEPCION)
    )
    if periodo:
        consulta = consulta.where(Cfdi.periodo == periodo)
    consulta = consulta.order_by(Cfdi.periodo, Cfdi.id).limit(limit).offset(offset)
    return list(db.scalars(consulta).all())


@router.post(
    "/conciliaciones/{conciliacion_id}/resolver",
    response_model=ConciliacionOut,
    summary="Resolver manualmente una excepción",
    responses=respuestas_error(404, 409),
)
def resolver_excepcion(
    conciliacion_id: int,
    datos: ResolverIn,
    db: SesionBD,
    usuario: UsuarioActual,
) -> Conciliacion:
    """Cierra una excepción con criterio humano y lo deja asentado en bitácora.

    Aceptar da el CFDI por conciliado; no aceptar respeta el veredicto del motor
    y lo deja en la cola. En ambos casos queda quién resolvió y con qué nota.
    Si el CFDI no está EN_EXCEPCION responde 409 y no cambia nada.
    """
    conciliacion = db.get(Conciliacion, conciliacion_id)
    if conciliacion is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No existe la conciliación {conciliacion_id}",
        )

    linea = None
    if datos.reporte_id is not None:
        linea = db.get(ReporteVenta, datos.reporte_id)
        if linea is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                                detail=f"No existe la línea {datos.reporte_id}")
    try:
        resolver_manual(
            db,
            conciliacion,
            usuario_id=usuario.id,
            nota=datos.nota,
            aceptar=datos.aceptar,
            linea=linea,
        )
    except (TransicionInvalida, LineaNoDisponible) as exc:
        # Sólo se resuelve una excepción abierta (y con una línea libre); nada cambió, así que no hay
        # nada que auditar ni que confirmar.
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    registrar_auditoria(
        db,
        usuario,
        "RESOLUCION_MANUAL",
        "Conciliacion",
        conciliacion.id,
        detalle=(
            f"CFDI {conciliacion.cfdi_id} · "
            f"{'aceptada' if datos.aceptar else 'no aceptada'} · "
            f"diferencia {formatear_centavos(conciliacion.diferencia_centavos)} · "
            f"{datos.nota}"
        ),
    )
    db.commit()
    return conciliacion


# --------------------------------------------------------------------------- #
# Tablero
# --------------------------------------------------------------------------- #


@router.get("/resumen", response_model=ResumenOut, summary="Resumen agregado")
def resumen(
    db: SesionBD,
    periodo: str | None = Query(default=None, max_length=10, description='Ej. "2026-08-P1"'),
) -> ResumenOut:
    """Conteos por estado y por veredicto, más los totales del periodo.

    Los conteos siempre traen TODAS las llaves posibles, aunque valgan cero: un
    tablero al que le faltan renglones se lee como si el dato no existiera.
    """
    del_periodo: list[ColumnElement[bool]] = [Cfdi.periodo == periodo] if periodo else []

    por_estado = {estado.value: 0 for estado in EstadoCfdi}
    for estado, cantidad in db.execute(
        select(Cfdi.estado, func.count(Cfdi.id)).where(*del_periodo).group_by(Cfdi.estado)
    ):
        por_estado[EstadoCfdi(estado).value] = cantidad

    por_resultado = {resultado.value: 0 for resultado in ResultadoMatch}
    for resultado, cantidad in db.execute(
        select(Conciliacion.resultado, func.count(Conciliacion.id))
        .join(Cfdi, Cfdi.id == Conciliacion.cfdi_id)
        .where(*del_periodo)
        .group_by(Conciliacion.resultado)
    ):
        por_resultado[ResultadoMatch(resultado).value] = cantidad

    def _suma(columna: Any, *condiciones: ColumnElement[bool]) -> int:
        total = db.scalar(
            select(func.coalesce(func.sum(columna), 0)).where(*del_periodo, *condiciones)
        )
        return int(total or 0)

    diferencia_total = db.scalar(
        select(func.coalesce(func.sum(func.abs(Conciliacion.diferencia_centavos)), 0))
        .select_from(Conciliacion)
        .join(Cfdi, Cfdi.id == Conciliacion.cfdi_id)
        .where(*del_periodo)
    )

    reportado = select(func.coalesce(func.sum(ReporteVenta.comision_centavos), 0))
    if periodo:
        reportado = reportado.where(ReporteVenta.periodo == periodo)

    return ResumenOut(
        periodo=periodo,
        total_cfdis=sum(por_estado.values()),
        por_estado=por_estado,
        por_resultado=por_resultado,
        total_facturado_centavos=_suma(Cfdi.total_centavos),
        total_conciliado_centavos=_suma(Cfdi.total_centavos, Cfdi.estado == EstadoCfdi.CONCILIADO),
        total_reportado_centavos=int(db.scalar(reportado) or 0),
        diferencia_total_centavos=int(diferencia_total or 0),
    )


# --------------------------------------------------------------------------- #
# Exportación
# --------------------------------------------------------------------------- #


def _generar_csv(filas: Sequence[tuple[Cfdi, Conciliacion | None]]) -> Iterator[str]:
    """Emite el CSV por partes a partir de filas YA materializadas.

    Se materializan antes a propósito: el generador corre cuando la sesión de
    base de datos ya pudo haberse cerrado.
    """
    memoria = io.StringIO()
    escritor = csv.writer(memoria, lineterminator="\n")

    def _vaciar() -> str:
        contenido = memoria.getvalue()
        memoria.seek(0)
        memoria.truncate(0)
        return contenido

    yield "\ufeff"  # BOM, para que Excel respete los acentos
    escritor.writerow(ENCABEZADOS_CSV)
    yield _vaciar()

    for cfdi, conciliacion in filas:
        escritor.writerow(
            [
                cfdi.uuid,
                cfdi.rfc_emisor,
                cfdi.periodo,
                formatear_centavos(cfdi.total_centavos),
                conciliacion.resultado.value if conciliacion else "",
                formatear_centavos(conciliacion.diferencia_centavos) if conciliacion else "",
                cfdi.estado.value,
                motivo_de(cfdi, conciliacion),
            ]
        )
        yield _vaciar()


@router.get(
    "/exportar.csv",
    summary="Exportar CFDIs a CSV",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "CSV UTF-8 con BOM (uuid, rfc_emisor, periodo, total, resultado, diferencia, "
                           "estado, regla: la del motor o las reglas fiscales reprobadas)",
            "content": {"text/csv": {"schema": {"type": "string"}}},
        }
    },
)
def exportar_csv(
    db: SesionBD,
    usuario: UsuarioActual,
    periodo: str | None = Query(default=None, max_length=10, description='Ej. "2026-08-P1"'),
    estado: EstadoCfdi | None = Query(default=None, description="Filtra por estado"),
) -> StreamingResponse:
    """Descarga el corte de CFDIs con su veredicto de conciliación."""
    consulta = (
        select(Cfdi, Conciliacion)
        .outerjoin(Conciliacion, Conciliacion.cfdi_id == Cfdi.id)
        .options(selectinload(Cfdi.validaciones))
    )
    if periodo:
        consulta = consulta.where(Cfdi.periodo == periodo)
    if estado is not None:
        consulta = consulta.where(Cfdi.estado == estado)
    filas = db.execute(consulta.order_by(Cfdi.periodo, Cfdi.uuid)).all()

    nombre = f"fiscalmatch_{periodo or 'todos'}.csv"
    registrar_auditoria(
        db,
        usuario,
        "EXPORTA_CSV",
        "Cfdi",
        "*",
        detalle=f"{len(filas)} registro(s) · periodo {periodo or 'todos'}",
    )
    db.commit()

    return StreamingResponse(
        _generar_csv(filas),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{nombre}"'},
    )


# --------------------------------------------------------------------------- #
# Bitácora
# --------------------------------------------------------------------------- #


@router.get("/auditoria", response_model=list[EventoAuditoriaOut], summary="Bitácora reciente")
def auditoria(
    db: SesionBD,
    limit: int = Query(default=100, ge=1, le=100, description="Máximo 100 eventos"),
) -> list[EventoAuditoria]:
    """Últimos movimientos registrados, del más reciente al más antiguo.

    El orden lo marca el id, no la marca de tiempo: la bitácora es una tabla de
    sólo-anexar, así que el id es estrictamente monótono, mientras que el reloj
    del host puede corregirse hacia atrás y desordenar el expediente.
    """
    consulta = select(EventoAuditoria).order_by(EventoAuditoria.id.desc()).limit(limit)
    return list(db.scalars(consulta).all())


# --------------------------------------------------------------------------- #
# Reporte de venta y corridas por periodo
# --------------------------------------------------------------------------- #


@router.post(
    "/reportes-venta",
    response_model=CargaReporteOut,
    status_code=status.HTTP_201_CREATED,
    summary="Cargar el reporte de venta de un periodo",
    responses={200: {"model": CargaReporteOut, "description": "El mismo reporte ya estaba cargado: no se "
                     "tocó nada"}, **respuestas_error(409, 422)},
)
def cargar_reporte_venta(
    datos: ReporteVentaIn, db: SesionBD, usuario: UsuarioActual, respuesta: Response
) -> CargaReporteOut:
    """Guarda el reporte si sus líneas cuadran con el encabezado y no contradicen lo ya cargado.

    Recargar el mismo contenido responde 200 con la carga original y no duplica nada. Después de cargar,
    `POST /api/periodos/{periodo}/conciliar` re-concilia lo que estaba esperando su reporte.
    """
    reporte = ReporteDeclarado(
        periodo=datos.periodo, referencia=datos.referencia,
        total_declarado_centavos=datos.total_declarado_centavos, lineas_declaradas=datos.lineas_declaradas,
        lineas=tuple(LineaReporte(rfc_agencia=linea.rfc_agencia, comision_centavos=linea.comision_centavos,
                                  boletos=linea.boletos, clave=linea.clave) for linea in datos.lineas),
    )
    try:
        resultado = cargar_reporte(db, reporte, actor=usuario.email)
    except ReporteDescuadrado as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"mensaje": "El reporte no cuadra con su encabezado: no se cargó nada",
                    "descuadres": exc.descuadres},
        ) from exc
    except ReporteEnConflicto as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"mensaje": "El reporte contradice comisiones ya cargadas: no se cargó nada",
                    "conflictos": exc.conflictos},
        ) from exc
    if resultado.nueva:
        registrar_auditoria(
            db, usuario, "CARGA_REPORTE_VENTA", "CargaReporteVenta", resultado.carga.id,
            detalle=(f"{datos.periodo} · {datos.lineas_declaradas} línea(s) · total declarado "
                     f"{formatear_centavos(datos.total_declarado_centavos)} · {datos.referencia}"),
        )
    else:
        respuesta.status_code = status.HTTP_200_OK
    db.commit()
    salida = CargaReporteOut.model_validate(resultado.carga)
    salida.nueva = resultado.nueva
    return salida


@router.post(
    "/periodos/{periodo}/conciliar",
    response_model=CorridaOut,
    summary="Re-conciliar un periodo y registrar sus cifras de control",
    responses=respuestas_error(409, 422),
)
def conciliar_un_periodo(
    db: SesionBD,
    usuario: UsuarioActual,
    periodo: str = Path(pattern=PATRON_PERIODO, description='Ej. "2026-09-P1"'),
) -> CorridaConciliacion:
    """Concilia el periodo con las reglas vigentes (tolerancias, base de comparación, banderas).

    Los pares vigentes se conservan si el CFDI todavía puede amparar su línea. Si una REGLA sacaría de
    CONCILIADO a alguno que sigue vigente, no aplica nada y responde 409 con la corrida DETENIDA (registrada
    con la lista). Las cancelaciones y las bajas hechas por personas no la detienen: se informan.
    """
    corrida = conciliar_periodo(db, periodo, reglas=ReglasConciliacion.desde(get_settings()),
                                actor=usuario.email)
    registrar_auditoria(
        db, usuario, "CORRIDA_CONCILIACION", "CorridaConciliacion", corrida.id,
        detalle=(f"{periodo} · {corrida.estado} · {corrida.conciliados} conciliado(s) de "
                 f"{corrida.recibidos} · {'cuadra' if corrida.cuadra else 'NO cuadra'}"),
    )
    db.commit()
    if corrida.estado == DETENIDA:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"mensaje": "La corrida se detuvo: reduciría lo ya conciliado",
                    "corrida": CorridaOut.model_validate(corrida).model_dump(mode="json")},
        )
    return corrida


@router.get("/corridas", response_model=list[CorridaOut], summary="Corridas registradas")
def listar_corridas(
    db: SesionBD,
    periodo: str | None = Query(default=None, pattern=PATRON_PERIODO, description='Ej. "2026-09-P1"'),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[CorridaConciliacion]:
    """Corridas del motor, de la más reciente a la más antigua, con sus cifras de control."""
    consulta = select(CorridaConciliacion).order_by(CorridaConciliacion.id.desc()).limit(limit)
    if periodo:
        consulta = consulta.where(CorridaConciliacion.periodo == periodo)
    return list(db.scalars(consulta).all())


@router.post(
    "/periodos/{periodo}/restaurar",
    response_model=CorridaOut,
    summary="Restaurar los pares del periodo desde una corrida anterior",
    responses=respuestas_error(404, 422),
)
def restaurar_un_periodo(
    datos: RestaurarIn,
    db: SesionBD,
    usuario: UsuarioActual,
    periodo: str = Path(pattern=PATRON_PERIODO, description='Ej. "2026-09-P1"'),
) -> CorridaConciliacion:
    """Vuelve a los pares de una corrida aplicada (por `corrida_id`, o la última hasta `hasta`).

    Lo cancelado ante el SAT después no se restaura (se informa en `detalle`); lo que llegó después queda
    pendiente. Registra una corrida RESTAURADA con sus cifras.
    """
    try:
        corrida = restaurar_corrida(db, periodo, actor=usuario.email, motivo=datos.motivo,
                                    corrida_id=datos.corrida_id, hasta=datos.hasta)
    except SinCorridaAnterior as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    registrar_auditoria(db, usuario, "RESTAURA_CORRIDA", "CorridaConciliacion", corrida.id,
                        detalle=f"{periodo} · desde la corrida {corrida.restaurada_desde_id} · "
                                f"{datos.motivo}")
    db.commit()
    return corrida


@router.post(
    "/conciliaciones/{conciliacion_id}/baja",
    response_model=ConciliacionOut,
    summary="Dar de baja una conciliación vigente (persona con nombre y motivo)",
    responses=respuestas_error(404, 409),
)
def dar_de_baja_conciliacion(
    conciliacion_id: int, datos: BajaIn, db: SesionBD, usuario: UsuarioActual
) -> Conciliacion:
    """Saca de CONCILIADO un par vigente; su línea queda libre y el CFDI vuelve a la cola (BAJA_MANUAL).

    Es una reducción LEGÍTIMA: la siguiente corrida la informa y no se detiene por ella.
    """
    conciliacion = db.get(Conciliacion, conciliacion_id)
    if conciliacion is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"No existe la conciliación {conciliacion_id}")
    try:
        dar_de_baja(db, conciliacion, usuario_id=usuario.id, motivo=datos.motivo)
    except TransicionInvalida as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    registrar_auditoria(db, usuario, "BAJA_CONCILIACION", "Conciliacion", conciliacion.id,
                        detalle=f"CFDI {conciliacion.cfdi_id} · línea {conciliacion.reporte_id} · "
                                f"{datos.motivo}")
    db.commit()
    return conciliacion


@router.post(
    "/cfdis/{cfdi_id}/cancelar",
    response_model=CfdiDetalleOut,
    summary="Registrar la cancelación de un CFDI ante el SAT",
    responses=respuestas_error(404, 409),
)
def cancelar_un_cfdi(cfdi_id: int, datos: CancelacionIn, db: SesionBD, usuario: UsuarioActual) -> Cfdi:
    """El CFDI deja de amparar y su línea vuelve a pendiente; queda el motivo y el rastro en la bitácora.

    La fila del CFDI se lee con FOR UPDATE: si una corrida del periodo está en curso, la cancelación espera
    a que termine y ve su conciliación (si no, la corrida podía dejar CONCILIADO un CFDI ya cancelado).
    """
    try:
        cfdi = cancelar_por_id(db, cfdi_id, motivo=datos.motivo)
    except TransicionInvalida as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if cfdi is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No existe el CFDI {cfdi_id}")
    linea = cfdi.conciliacion.reporte_id if cfdi.conciliacion else None
    registrar_auditoria(db, usuario, "CANCELACION_SAT", "Cfdi", cfdi.id,
                        detalle=f"UUID {cfdi.uuid} · línea {linea} · {datos.motivo}")
    db.commit()
    return cfdi


@router.post(
    "/cfdis/previos",
    response_model=CfdiDetalleOut,
    status_code=status.HTTP_201_CREATED,
    summary="Registro previo de un CFDI desde sus metadatos (aún sin XML)",
    responses=respuestas_error(409, 422),
)
def registrar_previo(datos: PrevioIn, db: SesionBD, usuario: UsuarioActual) -> Cfdi:
    """Crea el registro del UUID (estado RECIBIDO, origen METADATOS). Cuando llega el XML original por
    `POST /api/cfdis`, lo SUSTITUYE en el mismo registro y conserva sus relaciones."""
    uuid = datos.uuid.upper()
    if db.scalar(select(Cfdi.id).where(Cfdi.uuid == uuid)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"El UUID {uuid} ya está registrado")
    agencia = db.scalar(select(Agencia).where(func.upper(Agencia.rfc) == datos.rfc_emisor.upper()))
    if agencia is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                            detail=f"El RFC {datos.rfc_emisor} no corresponde a ninguna agencia")
    cfdi = Cfdi(uuid=uuid, rfc_emisor=agencia.rfc.upper(), rfc_receptor="",
                fecha_emision=datos.fecha_emision, periodo=periodo_de(datos.fecha_emision),
                subtotal_centavos=datos.total_centavos, total_centavos=datos.total_centavos,
                tipo_comprobante=datos.tipo_comprobante, origen="METADATOS", xml_original="",
                nombre_archivo="(metadatos)", estado=EstadoCfdi.RECIBIDO, agencia_id=agencia.id,
                cargado_por_id=usuario.id)
    db.add(cfdi)
    db.flush()
    registrar_auditoria(db, usuario, "REGISTRO_PREVIO", "Cfdi", cfdi.id, detalle=f"UUID {uuid} · metadatos")
    db.commit()
    return cfdi
