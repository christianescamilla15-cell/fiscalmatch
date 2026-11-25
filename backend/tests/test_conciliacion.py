"""Pruebas del motor PURO de conciliación: sin base de datos, sin FastAPI.

Todos los importes están en CENTAVOS enteros.
"""
from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest

# Permite `pytest tests/...` desde cualquier directorio: la raíz importable es `backend/`.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.domain.models import ReglaConciliacion, ResultadoMatch  # noqa: E402
from app.services.conciliacion import (  # noqa: E402
    CandidatoReporte,
    conciliar,
    pesos,
)

TOL_CENTAVOS = 100        # ±$1.00 MXN
TOL_PORCENTAJE = 0.005    # ±0.5 %
PERIODO = "2026-08-P1"
RFC = "AVT950101QX3"


def _candidato(
    id_: int,
    comision_centavos: int,
    *,
    periodo: str = PERIODO,
    rfc: str = RFC,
    boletos: int = 12,
) -> CandidatoReporte:
    return CandidatoReporte(
        id=id_,
        periodo=periodo,
        rfc_agencia=rfc,
        comision_centavos=comision_centavos,
        boletos=boletos,
    )


def _conciliar(total_centavos: int, candidatos: list[CandidatoReporte], *, periodo: str = PERIODO):
    return conciliar(
        total_centavos,
        periodo,
        RFC,
        candidatos,
        tolerancia_centavos=TOL_CENTAVOS,
        tolerancia_porcentaje=TOL_PORCENTAJE,
    )


def test_match_exacto():
    """Mismo importe al centavo: MATCH sin diferencia."""
    veredicto = _conciliar(500_000, [_candidato(7, 500_000)])

    assert veredicto.resultado is ResultadoMatch.MATCH
    assert veredicto.reporte_id == 7
    assert veredicto.diferencia_centavos == 0
    assert "exacta" in veredicto.motivo


def test_dentro_de_tolerancia_absoluta():
    """Comisión chica: manda la tolerancia absoluta ($1.00), no la porcentual ($0.50)."""
    comision = 10_000            # $100.00 → 0.5 % = 50 centavos
    veredicto = _conciliar(comision + 80, [_candidato(1, comision)])

    assert veredicto.resultado is ResultadoMatch.MATCH
    assert veredicto.diferencia_centavos == 80
    assert "tolerancia" in veredicto.motivo
    assert pesos(TOL_CENTAVOS) in veredicto.motivo   # el umbral aplicado fue el absoluto


def test_dentro_de_tolerancia_porcentual_importe_grande():
    """Comisión grande: 0.5 % ($500.00) supera con creces la tolerancia absoluta."""
    comision = 10_000_000        # $100,000.00 → 0.5 % = 50,000 centavos
    veredicto = _conciliar(comision + 30_000, [_candidato(3, comision)])

    assert veredicto.resultado is ResultadoMatch.MATCH
    assert veredicto.diferencia_centavos == 30_000
    assert pesos(50_000) in veredicto.motivo         # el umbral aplicado fue el porcentual


def test_fuera_de_tolerancia_es_parcial():
    """$120.00 de más contra un umbral de $25.00: cae en excepción como PARCIAL."""
    comision = 500_000           # $5,000.00 → 0.5 % = 2,500 centavos
    veredicto = _conciliar(512_000, [_candidato(9, comision)])

    assert veredicto.resultado is ResultadoMatch.PARCIAL
    assert veredicto.reporte_id == 9
    assert veredicto.diferencia_centavos == 12_000
    assert "$120.00 MXN" in veredicto.motivo
    assert "$25.00 MXN" in veredicto.motivo


def test_sin_candidatos_es_no_match():
    """No hay reporte de venta de esa agencia: no hay contra qué conciliar."""
    veredicto = _conciliar(500_000, [])

    assert veredicto.resultado is ResultadoMatch.NO_MATCH
    assert veredicto.reporte_id is None
    assert veredicto.diferencia_centavos == 0
    assert RFC in veredicto.motivo
    assert PERIODO in veredicto.motivo


def test_periodo_distinto_no_matchea():
    """El importe cuadra, pero es de otro periodo: NO_MATCH, no MATCH."""
    veredicto = _conciliar(500_000, [_candidato(4, 500_000, periodo="2026-07-P2")])

    assert veredicto.resultado is ResultadoMatch.NO_MATCH
    assert veredicto.reporte_id is None


def test_rfc_distinto_no_matchea():
    """El importe y el periodo cuadran, pero el reporte es de otra agencia."""
    veredicto = _conciliar(500_000, [_candidato(5, 500_000, rfc="OTR880202LM7")])

    assert veredicto.resultado is ResultadoMatch.NO_MATCH
    assert veredicto.reporte_id is None


def test_varios_candidatos_toma_el_mas_cercano():
    """Una agencia puede tener varias líneas en el periodo: se elige la de menor diferencia absoluta."""
    candidatos = [_candidato(11, 500_000), _candidato(12, 505_000)]
    veredicto = _conciliar(504_000, candidatos)

    assert veredicto.reporte_id == 12                # |−1,000| < |4,000|
    assert veredicto.diferencia_centavos == -1_000
    assert veredicto.resultado is ResultadoMatch.MATCH   # umbral = 0.5 % de 505,000 = 2,525
    assert "línea 12" in veredicto.motivo


def test_diferencia_negativa_conserva_el_signo():
    """CFDI por debajo del reporte: la diferencia se reporta NEGATIVA."""
    veredicto = _conciliar(490_000, [_candidato(20, 500_000)])

    assert veredicto.resultado is ResultadoMatch.PARCIAL
    assert veredicto.diferencia_centavos == -10_000
    assert "-$100.00 MXN" in veredicto.motivo


def test_pesos_formatea_con_separador_de_miles_y_signo():
    assert pesos(0) == "$0.00 MXN"
    assert pesos(5) == "$0.05 MXN"
    assert pesos(123_456) == "$1,234.56 MXN"
    assert pesos(-123_456) == "-$1,234.56 MXN"


# --------------------------------------------------------------------------- #
# C9: un reporte de venta concilia a lo más un comprobante en automático
# --------------------------------------------------------------------------- #


def test_un_reporte_que_ya_concilia_otro_cfdi_manda_el_segundo_a_excepcion():
    """Defecto: dos CFDIs del mismo importe (otro UUID, sin cancelar el primero) se conciliaban ambos."""
    ocupado = replace(_candidato(7, 1_160_000), conciliado_con="UUID-PRIMERO")

    veredicto = _conciliar(1_160_000, [ocupado])

    assert veredicto.resultado is ResultadoMatch.PARCIAL
    assert veredicto.regla is ReglaConciliacion.REPORTE_YA_CONCILIADO
    assert (veredicto.reporte_id, veredicto.diferencia_centavos) == (7, 0)
    assert "UUID-PRIMERO" in veredicto.motivo


def test_entre_varios_reportes_se_prefiere_el_libre():
    ocupado = replace(_candidato(7, 1_160_000), conciliado_con="UUID-PRIMERO")
    libre = _candidato(8, 1_160_050)

    veredicto = _conciliar(1_160_000, [ocupado, libre])

    assert (veredicto.resultado, veredicto.reporte_id) == (ResultadoMatch.MATCH, 8)


@pytest.mark.parametrize(
    ("total", "comision", "regla"),
    [
        (1_160_000, 1_160_000, ReglaConciliacion.EXACTA),
        (1_160_000, 1_159_950, ReglaConciliacion.EN_TOLERANCIA),
        (1_160_000, 1_100_000, ReglaConciliacion.FUERA_DE_TOLERANCIA),
        (1_160_000, None, ReglaConciliacion.SIN_REPORTE),
    ],
)
def test_cada_veredicto_declara_la_regla_que_lo_decidio(total, comision, regla):
    candidatos = [] if comision is None else [_candidato(1, comision)]
    assert _conciliar(total, candidatos).regla is regla


# --------------------------------------------------------------------------- #
# C11: empate → revisión manual · signo: I con líneas positivas, E con negativas
# --------------------------------------------------------------------------- #


def test_un_cfdi_que_cuadra_igual_con_dos_lineas_va_a_revision_y_no_toma_la_primera():
    """Revisión del 25-nov: con 2+ líneas a la misma distancia el motor no elige: EMPATE, sin línea."""
    candidatos = [_candidato(21, 1_160_000), _candidato(22, 1_160_000)]

    veredicto = _conciliar(1_160_000, candidatos)

    assert (veredicto.resultado, veredicto.regla) == (ResultadoMatch.PARCIAL, ReglaConciliacion.EMPATE)
    assert veredicto.reporte_id is None
    assert "21" in veredicto.motivo and "22" in veredicto.motivo


def test_el_empate_fuera_de_tolerancia_tampoco_elige_linea():
    veredicto = _conciliar(1_000_000, [_candidato(31, 1_100_000), _candidato(32, 900_000)])
    assert (veredicto.regla, veredicto.reporte_id) == (ReglaConciliacion.FUERA_DE_TOLERANCIA, None)
    assert "misma distancia" in veredicto.motivo


@pytest.mark.parametrize(
    ("tipo", "comision", "regla"),
    [
        ("I", 1_160_000, ReglaConciliacion.EXACTA),        # ingreso ↔ comisión (positiva)
        ("I", -1_160_000, ReglaConciliacion.SIN_REPORTE),  # un I nunca ampara una devolución
        ("E", -1_160_000, ReglaConciliacion.EXACTA),       # nota de crédito ↔ devolución o ajuste (negativa)
        ("E", 1_160_000, ReglaConciliacion.SIN_REPORTE),   # una E nunca ampara una comisión
        ("I", 0, ReglaConciliacion.SIN_REPORTE),           # una línea en cero no la ampara nada
    ],
)
def test_el_tipo_decide_el_signo_de_la_linea_que_ampara(tipo, comision, regla):
    """Revisión del 25-nov: I ampara ventas; E ampara las líneas NEGATIVAS; nunca se cruzan."""
    veredicto = conciliar(1_160_000, PERIODO, RFC, [_candidato(41, comision)],
                          tolerancia_centavos=TOL_CENTAVOS,
                          tolerancia_porcentaje=TOL_PORCENTAJE, tipo=tipo)
    assert veredicto.regla is regla
