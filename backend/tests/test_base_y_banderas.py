"""Base de comparación (ADR 0006) y reglas detrás de bandera, una prueba por rama.

Decisión de negocio (revisión de conciliación, 25-nov-2026): por omisión se concilia BASE contra BASE
—SubTotal − Descuento del CFDI contra la comisión del reporte— y el IVA trasladado se verifica APARTE
contra el esperado (base × tasa). El Total neto (con retenciones) es del lado del pago o de tesorería. La
otra opción, NETO (Total contra comisión neta), queda detrás de `FM_BASE_CONCILIACION`.

Bandera APAGADA por omisión: `FM_REGLA_VETO_METODO_PAGO` veta la relación si el comprobante no es PUE con
forma de pago definida (catCFDI.xsd: c_MetodoPago = PUE, PPD; c_FormaPago incluye 99).
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.core.config import Settings, revisar_configuracion
from app.domain.models import Agencia, EstadoCfdi
from app.services.conciliacion import (
    CandidatoReporte,
    CfdiEnCorrida,
    ReglasConciliacion,
    iva_esperado_centavos,
    planear_corrida,
)
from app.services.reportes import LineaReporte, ReporteDeclarado, cargar_reporte

from apoyo import RetencionXml, cargar, conciliar_periodo_api, xml_variante

E = EstadoCfdi
P = "2026-09-P1"
RFC_FISICA = "FICT800101AB1"
TOL = {"tolerancia_centavos": 100, "tolerancia_porcentaje": Decimal("0.005")}


def _cfdi(*, base: int = 1_000_000, iva: int | None = None, retenido: int = 0, tipo: str = "I",
          metodo_pago: str = "PUE", forma_pago: str = "03", conceptos: int = 1) -> CfdiEnCorrida:
    iva = base * 16 // 100 if iva is None else iva
    return CfdiEnCorrida(1, "U", P, RFC_FISICA, base + iva - retenido, E.VALIDADO, tipo=tipo,
                         base_centavos=base,
                         impuestos_centavos=iva, conceptos=conceptos, metodo_pago=metodo_pago,
                         forma_pago=forma_pago)


def _veredicto(cfdi: CfdiEnCorrida, comision: int, **reglas):
    plan = planear_corrida([cfdi], [CandidatoReporte(7, P, RFC_FISICA, comision)],
                           ReglasConciliacion(**{**TOL, **reglas}))
    return plan.decisiones[0][1]


# --------------------------------------------------------------------------- #
# BASE contra BASE (por omisión) y NETO (bandera)
# --------------------------------------------------------------------------- #


def test_por_omision_se_concilia_base_contra_base() -> None:
    v = _veredicto(_cfdi(), 1_000_000)
    assert (v.regla.value, v.monto_comparado_centavos, v.diferencia_centavos, v.base) == (
        "EXACTA", 1_000_000, 0, "BASE")


def test_una_persona_fisica_con_retencion_ya_no_cae_en_falso_descuadre() -> None:
    """ISR 10 % y IVA retenido: el Total (953,333) es NETO. Contra la comisión de 1,000,000 el Total daba
    una diferencia de −$466.67 (PARCIAL, falso descuadre); base contra base cuadra exacto."""
    persona_fisica = _cfdi(retenido=100_000 + 106_667)

    con_base = _veredicto(persona_fisica, 1_000_000)
    con_neto = _veredicto(persona_fisica, 1_000_000, base="NETO")

    assert con_base.regla.value == "EXACTA"
    assert (con_neto.regla.value, con_neto.diferencia_centavos) == ("FUERA_DE_TOLERANCIA", -46_667)


def test_con_neto_se_compara_el_total_contra_la_comision_neta() -> None:
    v = _veredicto(_cfdi(retenido=206_667), 953_333, base="NETO")
    assert (v.regla.value, v.monto_comparado_centavos, v.base) == ("EXACTA", 953_333, "NETO")


def test_una_persona_fisica_con_retencion_concilia_por_la_api(cliente, bd, escenario) -> None:
    bd.add(Agencia(rfc=RFC_FISICA, razon_social="PERSONA FISICA DE PRUEBA"))
    cargar_reporte(bd, ReporteDeclarado(periodo=P, total_declarado_centavos=1_000_000, lineas_declaradas=1,
                                        lineas=(LineaReporte(RFC_FISICA, 1_000_000),)), actor="analista")
    bd.commit()
    xml = xml_variante(rfc_emisor=RFC_FISICA, subtotal_centavos=1_000_000, total_centavos=953_333,
                       retenciones=(RetencionXml("001", "0.100000", 100_000),
                                    RetencionXml("002", "0.106667", 106_667)))

    respuesta = cargar(cliente, escenario.como("analista"), xml)
    corrida = conciliar_periodo_api(cliente, escenario.como("analista"))

    assert respuesta.status_code == 201, respuesta.text
    assert (corrida["conciliados"], corrida["cuadra"]) == (1, True), corrida["descuadres"]
    assert corrida["importe_conciliado_cfdi_centavos"] == corrida["importe_conciliado_reporte_centavos"]


# --------------------------------------------------------------------------- #
# El IVA se verifica APARTE (sólo con base BASE)
# --------------------------------------------------------------------------- #


def test_un_iva_distinto_del_esperado_va_a_excepcion_aunque_la_base_cuadre() -> None:
    v = _veredicto(_cfdi(iva=80_000), 1_000_000)                 # 8 % en vez de 16 %
    assert (v.regla.value, v.reporte_id) == ("IVA_DISTINTO", None)
    assert "$800.00" in v.motivo and "$1,600.00" in v.motivo


@pytest.mark.parametrize(("conceptos", "desvio", "regla"),
                         [(1, 1, "EXACTA"), (1, 2, "IVA_DISTINTO"), (3, 3, "EXACTA"), (3, 4, "IVA_DISTINTO")])
def test_el_iva_tolera_un_centavo_de_redondeo_por_concepto(conceptos: int, desvio: int, regla: str) -> None:
    """Cada concepto redondea su IVA por separado: hasta un centavo por concepto es redondeo, no error."""
    v = _veredicto(_cfdi(iva=160_000 + desvio, conceptos=conceptos), 1_000_000)
    assert v.regla.value == regla


def test_el_iva_esperado_usa_la_tasa_configurada_y_redondea_la_mitad_hacia_arriba() -> None:
    assert iva_esperado_centavos(12_931, Decimal("0.16")) == 2_069      # 2,068.96
    assert iva_esperado_centavos(15_625, Decimal("0.16")) == 2_500
    assert iva_esperado_centavos(1_000_000, Decimal("0.08")) == 80_000


def test_con_neto_no_se_verifica_el_iva() -> None:
    v = _veredicto(_cfdi(iva=80_000), 1_080_000, base="NETO")
    assert v.regla.value == "EXACTA"


# --------------------------------------------------------------------------- #
# Veto por método y forma de pago: bandera APAGADA por omisión, una prueba por rama
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("metodo", "forma", "encendida", "regla"),
    [
        ("PPD", "99", False, "EXACTA"),          # apagada: no veta nada
        ("PUE", "03", True, "EXACTA"),           # encendida, PUE con forma definida: concilia
        ("PPD", "99", True, "METODO_PAGO"),      # encendida, PPD: se liquida con complemento de pago
        ("PUE", "99", True, "METODO_PAGO"),      # encendida, PUE con forma «por definir»: incoherente
        ("PPD", "03", True, "METODO_PAGO"),      # encendida, PPD con forma definida: también se veta
    ],
    ids=["apagada", "pue-03", "ppd-99", "pue-99", "ppd-03"],
)
def test_la_regla_de_metodo_de_pago_veta_la_relacion_solo_si_esta_encendida(metodo, forma, encendida,
                                                                            regla) -> None:
    v = _veredicto(_cfdi(metodo_pago=metodo, forma_pago=forma), 1_000_000, veto_metodo_pago=encendida)
    assert v.regla.value == regla
    if regla == "METODO_PAGO":
        assert v.reporte_id is None and metodo in v.motivo


def test_las_banderas_se_leen_de_la_configuracion_y_se_validan() -> None:
    config = Settings(base_conciliacion="NETO", tasa_iva="0.08", regla_veto_metodo_pago=True)
    reglas = ReglasConciliacion.desde(config)
    assert (reglas.base, reglas.tasa_iva, reglas.veto_metodo_pago) == ("NETO", Decimal("0.08"), True)
    assert ReglasConciliacion.desde(Settings()).base == "BASE"
    assert ReglasConciliacion.desde(Settings()).veto_metodo_pago is False
    problemas = revisar_configuracion(Settings(base_conciliacion="TOTAL", tasa_iva="dieciséis"))
    assert any("BASE ni NETO" in p for p in problemas) and any("FM_TASA_IVA" in p for p in problemas)
