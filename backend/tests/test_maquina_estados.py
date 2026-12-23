"""Máquina de estados del CFDI: transiciones válidas e INVÁLIDAS (docs/reglas.md, sección 6).

    carga ──▶ VALIDADO (I/E) | NO_CONCILIABLE (P/T) | RECHAZADO (terminal)
    VALIDADO / EN_EXCEPCION ──corrida──▶ CONCILIADO (MATCH) | EN_EXCEPCION (PARCIAL, NO_MATCH)
    EN_EXCEPCION ──resolver(aceptar)──▶ CONCILIADO · ──resolver(no aceptar)──▶ EN_EXCEPCION
    CONCILIADO ──baja (persona con motivo)──▶ EN_EXCEPCION
    RECIBIDO / VALIDADO / CONCILIADO / EN_EXCEPCION / NO_CONCILIABLE ──cancelar──▶ CANCELADO (terminal)

Lo inválido se prueba en el servicio (lanza `TransicionInvalida` sin tocar nada) y en el endpoint (409, sin
cambios y sin evento de auditoría). La conciliación la hace la corrida del periodo, no la carga.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import func, select

from app.domain.models import (
    Cfdi,
    Conciliacion,
    EstadoCfdi,
    EventoAuditoria,
    MetodoMatch,
    ResultadoMatch,
)
from app.services.conciliacion import (
    ORIGENES_PERMITIDOS,
    TransicionInvalida,
    cancelar_cfdi,
    dar_de_baja,
    exigir_estado,
    resolver_manual,
)
from app.services.corridas import conciliar_periodo

from apoyo import RFC_ALFA, cargar, conciliar_periodo_api, linea, nuevo_uuid, xml_cfdi

E = EstadoCfdi
TOL = {"tolerancia_centavos": 100, "tolerancia_porcentaje": 0.005}
PERIODO = "2026-09-P1"
BASE = 1_000_000                    # SubTotal del CFDI de prueba: lo que se compara (base contra base)


# --------------------------------------------------------------------------- #
# Tabla de transiciones (sin base de datos)
# --------------------------------------------------------------------------- #


def test_cada_operacion_declara_estados_de_origen_existentes() -> None:
    assert set(ORIGENES_PERMITIDOS) == {"conciliar", "resolver", "baja", "cancelar"}
    for origenes in ORIGENES_PERMITIDOS.values():
        assert origenes and origenes <= set(EstadoCfdi)


@pytest.mark.parametrize(
    ("operacion", "estado", "permitida"),
    [
        ("conciliar", E.VALIDADO, True),
        ("conciliar", E.CONCILIADO, True),     # re-evaluación del par vigente
        ("conciliar", E.EN_EXCEPCION, True),   # p. ej. llegó tarde el reporte de venta
        ("conciliar", E.RECHAZADO, False),     # terminal: no pasó la validación fiscal
        ("conciliar", E.RECIBIDO, False),      # registro previo: aún sin XML
        ("conciliar", E.NO_CONCILIABLE, False),
        ("conciliar", E.CANCELADO, False),
        ("resolver", E.EN_EXCEPCION, True),
        ("resolver", E.CONCILIADO, False),     # no se «des-concilia» resolviendo: para eso está la baja
        ("resolver", E.VALIDADO, False),
        ("resolver", E.RECHAZADO, False),
        ("resolver", E.CANCELADO, False),
        ("baja", E.CONCILIADO, True),
        ("baja", E.EN_EXCEPCION, False),
        ("baja", E.CANCELADO, False),
        ("cancelar", E.CONCILIADO, True),
        ("cancelar", E.RECIBIDO, True),        # el SAT puede cancelar un previo aún sin XML
        ("cancelar", E.NO_CONCILIABLE, True),
        ("cancelar", E.RECHAZADO, False),      # nunca amparó nada
        ("cancelar", E.CANCELADO, False),      # terminal
    ],
)
def test_transiciones_por_operacion(operacion: str, estado: EstadoCfdi, permitida: bool) -> None:
    cfdi = Cfdi(uuid="X", estado=estado)
    if permitida:
        exigir_estado(cfdi, operacion)
    else:
        with pytest.raises(TransicionInvalida, match=estado.value):
            exigir_estado(cfdi, operacion)


# --------------------------------------------------------------------------- #
# Servicio sobre la base de datos
# --------------------------------------------------------------------------- #


def _cfdi(bd, escenario, *, estado: EstadoCfdi, subtotal: int = BASE) -> Cfdi:
    cfdi = Cfdi(
        uuid=nuevo_uuid(), rfc_emisor=RFC_ALFA, rfc_receptor="FMA240101AB1", fecha_emision=date(2026, 9, 3),
        periodo=PERIODO, subtotal_centavos=subtotal, impuestos_centavos=subtotal * 16 // 100,
        total_centavos=subtotal * 116 // 100, xml_original="<cfdi/>", nombre_archivo="x.xml", estado=estado,
        agencia_id=escenario.agencia_alfa.id,
    )
    bd.add(cfdi)
    bd.flush()
    return cfdi


def _correr(bd, **reglas):
    return conciliar_periodo(bd, PERIODO, actor="analista", **{**TOL, **reglas})


@pytest.mark.parametrize("estado", [E.RECHAZADO, E.RECIBIDO, E.NO_CONCILIABLE, E.CANCELADO])
def test_la_corrida_no_toca_lo_que_no_puede_conciliar(bd, escenario, estado) -> None:
    """Antes, un CFDI RECHAZADO con reporte que cuadraba terminaba CONCILIADO."""
    cfdi = _cfdi(bd, escenario, estado=estado)
    linea(bd, BASE)

    _correr(bd)

    assert cfdi.estado is estado
    assert bd.scalar(select(func.count()).select_from(Conciliacion)) == 0


@pytest.mark.parametrize(
    ("comision", "estado_final", "resultado"),
    [
        (BASE, E.CONCILIADO, ResultadoMatch.MATCH),
        (BASE - 100_000, E.EN_EXCEPCION, ResultadoMatch.PARCIAL),
        (None, E.EN_EXCEPCION, ResultadoMatch.NO_MATCH),
    ],
)
def test_validado_se_dictamina_segun_el_veredicto(bd, escenario, comision, estado_final, resultado) -> None:
    cfdi = _cfdi(bd, escenario, estado=E.VALIDADO)
    if comision is not None:
        linea(bd, comision)

    _correr(bd)

    assert cfdi.conciliacion.resultado is resultado
    assert cfdi.estado is estado_final
    assert cfdi.conciliacion.metodo is MetodoMatch.AUTOMATICO


def test_reconciliar_cuando_llega_el_reporte_limpia_la_resolucion_manual(bd, escenario) -> None:
    """EN_EXCEPCION (mantenida a mano) → CONCILIADO por el motor cuando llega su línea."""
    cfdi = _cfdi(bd, escenario, estado=E.VALIDADO)
    _correr(bd)                                                   # sin línea: NO_MATCH
    conciliacion = cfdi.conciliacion
    analista = escenario.usuarios["analista"].id
    resolver_manual(bd, conciliacion, usuario_id=analista, nota="espera reporte", aceptar=False)
    assert cfdi.estado is E.EN_EXCEPCION and conciliacion.metodo is MetodoMatch.MANUAL

    linea(bd, BASE)
    _correr(bd)

    assert cfdi.conciliacion.id == conciliacion.id                # reemplaza, no duplica
    assert cfdi.conciliacion.resultado is ResultadoMatch.MATCH
    assert cfdi.conciliacion.metodo is MetodoMatch.AUTOMATICO
    assert cfdi.conciliacion.resuelta_por_id is None and cfdi.conciliacion.nota_resolucion is None
    assert cfdi.estado is E.CONCILIADO


def test_resolver_un_cfdi_conciliado_es_transicion_invalida(bd, escenario) -> None:
    """Antes, «no aceptar» sobre un MATCH lo regresaba a la cola con resultado MATCH."""
    cfdi = _cfdi(bd, escenario, estado=E.VALIDADO)
    linea(bd, BASE)
    _correr(bd)

    with pytest.raises(TransicionInvalida):
        resolver_manual(bd, cfdi.conciliacion, usuario_id=escenario.usuarios["analista"].id,
                        nota="no", aceptar=False)

    assert cfdi.estado is E.CONCILIADO
    assert cfdi.conciliacion.metodo is MetodoMatch.AUTOMATICO
    assert cfdi.conciliacion.resuelta_por_id is None


def test_la_baja_de_una_persona_libera_la_linea_y_el_motor_no_la_deshace(bd, escenario) -> None:
    """Revisión del 25-nov: una persona con nombre y motivo puede dar de baja un par vigente (reducción
    legítima). La siguiente corrida no lo vuelve a conciliar solo: lo decide una persona."""
    cfdi = _cfdi(bd, escenario, estado=E.VALIDADO)
    fila = linea(bd, BASE)
    _correr(bd)
    analista = escenario.usuarios["analista"].id

    dar_de_baja(bd, cfdi.conciliacion, usuario_id=analista, motivo="el contrato de este mes cambió")
    corrida = _correr(bd)

    assert cfdi.estado is E.EN_EXCEPCION
    assert (cfdi.conciliacion.regla, cfdi.conciliacion.resuelta_por_id) == ("BAJA_MANUAL", analista)
    assert corrida.estado == "APLICADA" and corrida.lineas_sin_factura == 1
    assert fila.id == cfdi.conciliacion.reporte_id                # el rastro de qué línea amparaba


@pytest.mark.parametrize("motivo", ["", "   ", "no"])
def test_la_baja_exige_un_motivo(bd, escenario, motivo: str) -> None:
    cfdi = _cfdi(bd, escenario, estado=E.VALIDADO)
    linea(bd, BASE)
    _correr(bd)

    with pytest.raises(ValueError, match="motivo"):
        dar_de_baja(bd, cfdi.conciliacion, usuario_id=escenario.usuarios["analista"].id, motivo=motivo)

    assert cfdi.estado is E.CONCILIADO


def test_un_cfdi_cancelado_no_se_vuelve_a_cancelar_ni_se_resuelve(bd, escenario) -> None:
    cfdi = _cfdi(bd, escenario, estado=E.VALIDADO)
    linea(bd, BASE - 100_000)
    _correr(bd)
    cancelar_cfdi(bd, cfdi, motivo="acuse de cancelación")

    with pytest.raises(TransicionInvalida):
        cancelar_cfdi(bd, cfdi, motivo="otra vez")
    with pytest.raises(TransicionInvalida):
        resolver_manual(bd, cfdi.conciliacion, usuario_id=escenario.usuarios["analista"].id, nota="x",
                        aceptar=True)
    assert cfdi.estado is E.CANCELADO


# --------------------------------------------------------------------------- #
# Endpoints del analista
# --------------------------------------------------------------------------- #


def _cargar_con_reporte(cliente, bd, escenario, *, desviacion: int) -> dict:
    """Carga un CFDI de Alfa cuya línea difiere `desviacion` centavos de su base, y corre el periodo."""
    linea(bd, BASE - desviacion)
    bd.commit()
    respuesta = cargar(cliente, escenario.como("alfa"), xml_cfdi(subtotal_centavos=BASE))
    assert respuesta.status_code == 201, respuesta.text
    conciliar_periodo_api(cliente, escenario.como("analista"))
    return cliente.get(f"/api/cfdis/{respuesta.json()['id']}", headers=escenario.como("analista")).json()


def _resolver(cliente, escenario, conciliacion_id: int, aceptar: bool, quien: str = "analista"):
    return cliente.post(
        f"/api/conciliaciones/{conciliacion_id}/resolver",
        json={"aceptar": aceptar, "nota": "revisado contra contrato"},
        headers=escenario.como(quien),
    )


def _eventos(bd, accion: str) -> int:
    bd.expire_all()
    consulta = select(func.count()).select_from(EventoAuditoria).where(EventoAuditoria.accion == accion)
    return bd.scalar(consulta)


def test_resolver_aceptando_cierra_la_excepcion(cliente, bd, escenario) -> None:
    cfdi = _cargar_con_reporte(cliente, bd, escenario, desviacion=50_000)
    assert cfdi["estado"] == "EN_EXCEPCION" and cfdi["resultado"] == "PARCIAL"

    respuesta = _resolver(cliente, escenario, cfdi["conciliacion"]["id"], aceptar=True)

    assert respuesta.status_code == 200, respuesta.text
    cuerpo = respuesta.json()
    assert cuerpo["resultado"] == "MATCH" and cuerpo["metodo"] == "MANUAL"
    assert cuerpo["resuelta_por_id"] == escenario.usuarios["analista"].id
    detalle = cliente.get(f"/api/cfdis/{cfdi['id']}", headers=escenario.como("analista")).json()
    assert detalle["estado"] == "CONCILIADO"
    assert _eventos(bd, "RESOLUCION_MANUAL") == 1


def test_resolver_sin_aceptar_deja_el_cfdi_en_la_cola(cliente, bd, escenario) -> None:
    cfdi = _cargar_con_reporte(cliente, bd, escenario, desviacion=50_000)

    respuesta = _resolver(cliente, escenario, cfdi["conciliacion"]["id"], aceptar=False)

    assert respuesta.status_code == 200
    assert respuesta.json()["resultado"] == "PARCIAL"                  # respeta al motor
    assert respuesta.json()["metodo"] == "MANUAL"
    cola = cliente.get("/api/excepciones", headers=escenario.como("analista")).json()
    assert [c["id"] for c in cola] == [cfdi["id"]]


def test_resolver_un_cfdi_conciliado_responde_409_sin_cambios_ni_auditoria(cliente, bd, escenario) -> None:
    cfdi = _cargar_con_reporte(cliente, bd, escenario, desviacion=0)
    assert cfdi["estado"] == "CONCILIADO"

    respuesta = _resolver(cliente, escenario, cfdi["conciliacion"]["id"], aceptar=False)

    assert respuesta.status_code == 409
    assert "CONCILIADO" in respuesta.json()["detail"]
    detalle = cliente.get(f"/api/cfdis/{cfdi['id']}", headers=escenario.como("analista")).json()
    assert detalle["estado"] == "CONCILIADO"
    assert detalle["conciliacion"]["metodo"] == "AUTOMATICO"
    assert _eventos(bd, "RESOLUCION_MANUAL") == 0


def test_una_excepcion_ya_aceptada_no_se_reabre(cliente, bd, escenario) -> None:
    cfdi = _cargar_con_reporte(cliente, bd, escenario, desviacion=50_000)
    conciliacion_id = cfdi["conciliacion"]["id"]
    assert _resolver(cliente, escenario, conciliacion_id, aceptar=True).status_code == 200

    segunda = _resolver(cliente, escenario, conciliacion_id, aceptar=False)

    assert segunda.status_code == 409
    assert _eventos(bd, "RESOLUCION_MANUAL") == 1


def test_resolver_una_conciliacion_inexistente_responde_404(cliente, escenario) -> None:
    assert _resolver(cliente, escenario, 999_999, aceptar=True).status_code == 404


def test_baja_por_la_api_queda_con_nombre_motivo_y_bitacora(cliente, bd, escenario) -> None:
    cfdi = _cargar_con_reporte(cliente, bd, escenario, desviacion=0)
    ruta = f"/api/conciliaciones/{cfdi['conciliacion']['id']}/baja"

    sin_motivo = cliente.post(ruta, json={"motivo": "no"}, headers=escenario.como("analista"))
    agencia = cliente.post(ruta, json={"motivo": "la agencia no puede"}, headers=escenario.como("alfa"))
    baja = cliente.post(ruta, json={"motivo": "acuerdo comercial revisado"},
                        headers=escenario.como("analista"))
    otra_vez = cliente.post(ruta, json={"motivo": "acuerdo comercial revisado"},
                            headers=escenario.como("analista"))

    assert (sin_motivo.status_code, agencia.status_code, baja.status_code, otra_vez.status_code) == (
        422, 403, 200, 409)
    assert baja.json()["regla"] == "BAJA_MANUAL"
    assert baja.json()["resuelta_por_id"] == escenario.usuarios["analista"].id
    assert _eventos(bd, "BAJA_CONCILIACION") == 1
