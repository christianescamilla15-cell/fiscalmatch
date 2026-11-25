"""Bordes de fechas: corte de quincena, fin de mes y de año, y la Fecha como hora LOCAL ingenua.

Criterio (docs/reglas.md, sección 5; ADR 0004 revisado el 25-nov-2026): cfdv40.xsd define Fecha como la
«fecha y hora de expedición [...] en la forma AAAA-MM-DDThh:mm:ss» que «debe corresponder con la hora local
donde se expide el comprobante», y su patrón (tdCFDI.xsd, t_FechaH) no admite zona. Es una fecha local
INGENUA: decide la parte de fecha, sin convertir a UTC ni reinterpretar con la zona del centro del país (el
comprobante puede expedirse en Quintana Roo o en Baja California, con otra hora local).
"""
from __future__ import annotations

from datetime import date

import pytest

from app.services.conciliacion import periodo_de
from app.services.validacion import parsear_cfdi

from apoyo import RFC_ALFA, cargar, conciliar_periodo_api, linea, xml_cfdi


@pytest.mark.parametrize(
    ("fecha", "dia", "periodo"),
    [
        ("2026-08-15T23:59:59", date(2026, 8, 15), "2026-08-P1"),   # último segundo de P1
        ("2026-08-16T00:00:00", date(2026, 8, 16), "2026-08-P2"),   # primer segundo de P2
        ("2026-08-31T23:59:59", date(2026, 8, 31), "2026-08-P2"),
        ("2028-02-29T12:00:00", date(2028, 2, 29), "2028-02-P2"),   # bisiesto
        ("2026-12-31T23:59:59", date(2026, 12, 31), "2026-12-P2"),  # fin de año
        # Expedido en Cancún a las 23:30 del 15 (en el centro ya sería el 15 a las 22:30): es el 15.
        ("2026-09-15T23:30:00", date(2026, 9, 15), "2026-09-P1"),
        # Expedido en Tijuana a las 00:10 del 16 (en el centro serían las 01:10 o las 02:10): es el 16.
        ("2026-09-16T00:10:00", date(2026, 9, 16), "2026-09-P2"),
    ],
)
def test_la_fecha_es_hora_local_y_decide_la_parte_de_fecha(fecha: str, dia: date, periodo: str) -> None:
    parseado = parsear_cfdi(xml_cfdi(fecha=fecha))
    assert parseado.fecha_emision == dia
    assert periodo_de(parseado.fecha_emision) == periodo


@pytest.mark.parametrize(
    "fecha",
    ["2026-08-16T05:59:59Z", "2026-08-16T00:30:00-05:00", "2026-08-16T23:00:00+08:00"],
)
def test_un_sufijo_de_zona_no_mueve_el_dia(fecha: str) -> None:
    """Defecto: antes un sufijo de zona convertía a la hora del centro (16-ago 05:59Z → 15-ago, P1). El
    patrón del SAT no admite zona; si un documento la trae, igual decide la parte de fecha."""
    parseado = parsear_cfdi(xml_cfdi(fecha=fecha))
    assert parseado.fecha_emision == date(2026, 8, 16)
    assert periodo_de(parseado.fecha_emision) == "2026-08-P2"


@pytest.mark.parametrize(
    ("dia", "periodo"),
    [(date(2026, 9, 1), "2026-09-P1"), (date(2026, 9, 15), "2026-09-P1"),
     (date(2026, 9, 16), "2026-09-P2"), (date(2026, 9, 30), "2026-09-P2"),
     (date(2026, 2, 28), "2026-02-P2"), (date(2026, 12, 31), "2026-12-P2")],
)
def test_periodo_quincenal(dia: date, periodo: str) -> None:
    assert periodo_de(dia) == periodo


def test_un_cfdi_expedido_al_final_del_15_concilia_en_p1(cliente, bd, escenario) -> None:
    """Expedido el 15 a las 23:30 hora local: concilia contra la línea de P1, no contra la de P2."""
    subtotal = 1_000_000
    linea(bd, subtotal, periodo="2026-09-P1")
    linea(bd, 1, periodo="2026-09-P2")
    bd.commit()

    respuesta = cargar(cliente, escenario.como("alfa"),
                       xml_cfdi(subtotal_centavos=subtotal, fecha="2026-09-15T23:30:00"))
    conciliar_periodo_api(cliente, escenario.como("analista"), "2026-09-P1")

    assert respuesta.status_code == 201, respuesta.text
    cuerpo = cliente.get(f"/api/cfdis/{respuesta.json()['id']}", headers=escenario.como("alfa")).json()
    assert (cuerpo["fecha_emision"], cuerpo["periodo"], cuerpo["resultado"]) == ("2026-09-15", "2026-09-P1",
                                                                                 "MATCH")
    assert RFC_ALFA == cuerpo["rfc_emisor"]
