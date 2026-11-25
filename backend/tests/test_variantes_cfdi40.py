"""Variantes REALES del CFDI 4.0, tomadas del estándar público del SAT: parser y validación con cada una.

Cada caso parametrizado sale de una definición del esquema oficial, citada en su comentario:

* cfdv40.xsd   — http://www.sat.gob.mx/sitio_internet/cfd/4/cfdv40.xsd (Comprobante y sus atributos)
* implocal.xsd — http://www.sat.gob.mx/sitio_internet/cfd/implocal/implocal.xsd (impuestos locales)
* catCFDI.xsd  — http://www.sat.gob.mx/sitio_internet/cfd/catalogos/catCFDI.xsd (c_TipoDeComprobante,
  c_Moneda)

La definición de Total en cfdv40.xsd es la fórmula que se valida: «la suma del subtotal, menos los descuentos
aplicables, más las contribuciones recibidas (impuestos trasladados - federales y/o locales, ...) menos los
impuestos retenidos federales y/o locales». Los importes son sintéticos (RFC de prueba, sellos de relleno);
ningún dato es de un contribuyente real. Las tasas de retención son ilustrativas: lo que se prueba es la
aritmética del comprobante, no la tasa que corresponde a cada régimen.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from app.services.validacion import aprobado, parsear_cfdi, validar

from apoyo import (
    RFC_ALFA,
    RFC_RECEPTOR,
    ConceptoXml,
    RetencionXml,
    cargar,
    conciliar_periodo_api,
    linea,
    xml_variante,
)

#: Persona física (RFC de 4 letras): emite comisiones con retención; está en el padrón de la prueba.
RFC_FISICA = "FICT800101AB1"
PADRON = {RFC_ALFA, RFC_FISICA}

# Importes de base: $10,000.00 de comisión con IVA trasladado del 16 % ($1,600.00).
SUB, IVA = 1_000_000, 160_000


@dataclass(frozen=True)
class Variante:
    clave: str
    fuente: str
    subtotal: int
    total: int
    impuestos: int = IVA
    variante: dict = field(default_factory=dict)
    rfc_emisor: str = RFC_ALFA
    moneda: str = "MXN"

    def xml(self) -> str:
        return xml_variante(subtotal_centavos=self.subtotal, total_centavos=self.total,
                            impuestos_centavos=self.impuestos, rfc_emisor=self.rfc_emisor,
                            moneda=self.moneda, **self.variante)


def _reglas(xml: str) -> dict[str, bool]:
    resultados = validar(parsear_cfdi(xml), xml_texto=xml, rfc_receptor_esperado=RFC_RECEPTOR,
                         rfcs_agencias_registradas=PADRON, uuids_existentes=set())
    return {r.regla: r.aprobada for r in resultados}


def _reprobadas(xml: str) -> list[str]:
    return sorted(regla for regla, aprobada in _reglas(xml).items() if not aprobada)


# --------------------------------------------------------------------------- #
# Comprobantes BIEN hechos que la validación debe aceptar
# --------------------------------------------------------------------------- #

VALIDAS = [
    # cfdv40.xsd, Impuestos/@TotalImpuestosRetenidos: «el total de los impuestos retenidos que se desprenden
    # de los conceptos»; y Total: «... menos los impuestos retenidos federales y/o locales».
    # Persona física: ISR 10 % ($1,000.00) e IVA retenido ($1,066.67) ⇒ 10,000 + 1,600 − 2,066.67.
    Variante("retenciones-isr-iva", "cfdv40.xsd Total / Impuestos@TotalImpuestosRetenidos",
             SUB, SUB + IVA - 100_000 - 106_667, rfc_emisor=RFC_FISICA,
             variante={"retenciones": (RetencionXml("001", "0.100000", 100_000),
                                       RetencionXml("002", "0.106667", 106_667))}),
    # cfdv40.xsd, Descuento: «el importe total de los descuentos aplicables antes de impuestos [...] Se debe
    # registrar cuando existan conceptos con descuento». IVA sobre 9,500 ⇒ 10,000 − 500 + 1,520.
    Variante("descuento", "cfdv40.xsd Comprobante@Descuento y Concepto@Descuento",
             SUB, SUB - 50_000 + 152_000, impuestos=152_000, variante={"descuento_centavos": 50_000}),
    # implocal.xsd, TotaldeTraslados: «la suma total de traslados aplicables»; cfdv40.xsd Total suma los
    # trasladados «federales y/o locales». Traslado local de $200.00 ⇒ 10,000 + 1,600 + 200.
    Variante("traslado-local", "implocal.xsd TotaldeTraslados + cfdv40.xsd Total",
             SUB, SUB + IVA + 20_000, variante={"impuestos_locales": (20_000, 0)}),
    # implocal.xsd, TotaldeRetenciones: «la suma total de Retenciones aplicables»; el Total las resta.
    Variante("retencion-local", "implocal.xsd TotaldeRetenciones + cfdv40.xsd Total",
             SUB, SUB + IVA - 10_000, variante={"impuestos_locales": (0, 10_000)}),
    # tdCFDI t_Importe: «importes numéricos con fracción hasta seis decimales»; cfdv40.xsd SubTotal: «la suma
    # de los importes de los conceptos». 3 × 333.333333 = 999.999999 ⇒ $1,000.00 al centavo (ADR 0002).
    Variante("conceptos-seis-decimales", "tdCFDI t_Importe + cfdv40.xsd SubTotal", 100_000, 116_000,
             impuestos=16_000, variante={"conceptos": (ConceptoXml("333.333333"),) * 3}),
    # cfdv40.xsd, Concepto: un comprobante puede traer varios conceptos; el SubTotal es su suma.
    Variante("varios-conceptos", "cfdv40.xsd Conceptos/Concepto (1..n)", SUB, SUB + IVA,
             variante={"conceptos": (ConceptoXml("6000.00", cantidad="2", valor_unitario="3000.00"),
                                     ConceptoXml("4000.00"))}),
    # catCFDI.xsd c_TipoDeComprobante: E (nota de crédito) es válido y ampara una línea NEGATIVA del reporte.
    Variante("nota-de-credito-E", "catCFDI.xsd c_TipoDeComprobante", SUB, SUB + IVA,
             variante={"tipo_comprobante": "E"}),
    # T (traslado) también es válido; no se rechaza: queda NO_CONCILIABLE al cargarse.
    Variante("traslado-T", "catCFDI.xsd c_TipoDeComprobante", SUB, SUB + IVA,
             variante={"tipo_comprobante": "T"}),
]


@pytest.mark.parametrize("caso", VALIDAS, ids=[v.clave for v in VALIDAS])
def test_variante_bien_formada_del_cfdi40_pasa_todas_las_reglas(caso: Variante) -> None:
    """Antes, retenciones, descuento e impuestos locales se rechazaban: TOTALES_COHERENTES sólo sumaba
    SubTotal + trasladados federales."""
    xml = caso.xml()
    assert _reprobadas(xml) == []
    assert aprobado(validar(parsear_cfdi(xml), xml_texto=xml, rfc_receptor_esperado=RFC_RECEPTOR,
                            rfcs_agencias_registradas=PADRON, uuids_existentes=set()))


# --------------------------------------------------------------------------- #
# Comprobantes que rompen UNA regla
# --------------------------------------------------------------------------- #

RECHAZADAS = [
    # catCFDI.xsd, c_TipoDeComprobante = I, E, T, N, P. N no es un comprobante de comisión: se rechaza.
    Variante("tipo-N", "catCFDI.xsd c_TipoDeComprobante", SUB, SUB + IVA, variante={"tipo_comprobante": "N"}),
    # cfdv40.xsd SubTotal = suma de los importes de los conceptos: un centavo de diferencia es un hallazgo.
    Variante("conceptos-no-suman-subtotal", "cfdv40.xsd SubTotal", SUB, SUB + IVA,
             variante={"conceptos": (ConceptoXml("5000.00"), ConceptoXml("4999.99"))}),
    # cfdv40.xsd Descuento = descuentos de los conceptos: el del comprobante no coincide con el del concepto.
    Variante("descuento-no-coincide-con-conceptos", "cfdv40.xsd Comprobante@Descuento", SUB,
             SUB - 50_000 + 152_000, impuestos=152_000,
             variante={"descuento_centavos": 50_000,
                       "conceptos": (ConceptoXml("10000.00", descuento="400.00"),)}),
    # cfdv40.xsd Total resta los retenidos: un Total que los ignora no cuadra.
    Variante("retenciones-no-restadas", "cfdv40.xsd Total", SUB, SUB + IVA, rfc_emisor=RFC_FISICA,
             variante={"retenciones": (RetencionXml("001", "0.100000", 100_000),)}),
    # implocal.xsd TotaldeTraslados declarado, pero el Total no lo incluye.
    Variante("traslado-local-no-sumado", "implocal.xsd TotaldeTraslados", SUB, SUB + IVA,
             variante={"impuestos_locales": (20_000, 0)}),
    # cfdv40.xsd TipoCambio: «Es requerido cuando la clave de moneda es distinta de MXN y de XXX». El
    # comprobante en dólares está bien hecho; lo rechaza la regla de negocio (las comisiones son en pesos).
    Variante("usd-con-tipo-de-cambio", "cfdv40.xsd TipoCambio + c_Moneda", SUB, SUB + IVA, moneda="USD",
             variante={"tipo_cambio": "17.250000"}),
]

ESPERADO_RECHAZO = {
    "tipo-N": ["TIPO_COMPROBANTE"],
    "conceptos-no-suman-subtotal": ["CONCEPTOS_CUADRAN"],
    "descuento-no-coincide-con-conceptos": ["CONCEPTOS_CUADRAN"],
    "retenciones-no-restadas": ["TOTALES_COHERENTES"],
    "traslado-local-no-sumado": ["TOTALES_COHERENTES"],
    "usd-con-tipo-de-cambio": ["MONEDA_MXN"],
}


@pytest.mark.parametrize("caso", RECHAZADAS, ids=[v.clave for v in RECHAZADAS])
def test_variante_defectuosa_del_cfdi40_falla_solo_su_regla(caso: Variante) -> None:
    assert _reprobadas(caso.xml()) == ESPERADO_RECHAZO[caso.clave]


def test_un_complemento_de_pago_es_valido_pero_no_se_rechaza_por_moneda_ni_importe() -> None:
    """Revisión del 25-nov: P y T no son un rechazo. catCFDI.xsd: c_TipoDeComprobante incluye «P» y c_Moneda
    incluye «XXX»; el XSD admite SubTotal y Total en cero. MONEDA_MXN e IMPORTE_POSITIVO no le aplican."""
    xml = xml_variante(subtotal_centavos=0, total_centavos=0, impuestos_centavos=0, moneda="XXX",
                       tipo_comprobante="P")
    assert _reprobadas(xml) == []


@pytest.mark.parametrize("tipo", ["P", "T"])
def test_p_y_t_quedan_no_conciliables_con_motivo_y_no_como_rechazo(cliente, bd, escenario, tipo: str) -> None:
    """Revisión del 25-nov: P y T se archivan NO_CONCILIABLE con su motivo (201), no RECHAZADO (422); y la
    corrida no los toca."""
    importes = {"subtotal_centavos": 0, "total_centavos": 0, "impuestos_centavos": 0, "moneda": "XXX"} \
        if tipo == "P" else {"subtotal_centavos": SUB, "total_centavos": SUB + IVA}
    respuesta = cargar(cliente, escenario.como("alfa"), xml_variante(tipo_comprobante=tipo, **importes))
    corrida = conciliar_periodo_api(cliente, escenario.como("analista"))

    assert respuesta.status_code == 201, respuesta.text
    cuerpo = respuesta.json()
    assert cuerpo["estado"] == "NO_CONCILIABLE" and f"TipoDeComprobante {tipo}" in cuerpo["motivo_estado"]
    assert cuerpo["conciliacion"] is None
    assert (corrida["no_conciliables"], corrida["recibidos"]) == (1, 0)


# --------------------------------------------------------------------------- #
# Fidelidad del parseo: extrae lo que el documento dice, sin corregirlo
# --------------------------------------------------------------------------- #


def test_el_parseo_extrae_descuento_retenciones_impuestos_locales_y_conceptos() -> None:
    xml = xml_variante(subtotal_centavos=SUB, total_centavos=1, impuestos_centavos=152_000,
                       descuento_centavos=50_000, tipo_comprobante="E",
                       retenciones=(RetencionXml("001", "0.100000", 95_000),),
                       impuestos_locales=(19_000, 9_500),
                       conceptos=(ConceptoXml("6000.004", descuento="300.00"),
                                  ConceptoXml("3999.996", descuento="200.00")))
    parseado = parsear_cfdi(xml)

    assert parseado.tipo_comprobante == "E"
    assert parseado.descuento_centavos == 50_000
    assert parseado.impuestos_centavos == 152_000
    assert parseado.retenciones_centavos == 95_000
    assert (parseado.traslados_locales_centavos, parseado.retenciones_locales_centavos) == (19_000, 9_500)
    assert parseado.conceptos == 2
    # 6000.004 + 3999.996 = 10000.000 exacto: se suma en Decimal y se redondea una sola vez.
    assert parseado.suma_conceptos_centavos == SUB
    assert parseado.descuento_conceptos_centavos == 50_000
    assert parseado.total_centavos == 1                      # el Total declarado, aunque no cuadre


def test_un_cfdi_con_retenciones_y_descuento_se_carga_y_concilia_base_contra_base(cliente, bd,
                                                                                    escenario) -> None:
    """Antes respondía 422 (TOTALES_COHERENTES) a un comprobante bien hecho. Y con la base de comparación
    BASE (ADR 0006) se compara SubTotal − Descuento contra la comisión: las retenciones no lo descuadran."""
    base = SUB - 50_000
    total = base + 152_000 - 95_000
    linea(bd, base)
    bd.commit()
    xml = xml_variante(subtotal_centavos=SUB, total_centavos=total, impuestos_centavos=152_000,
                       descuento_centavos=50_000, retenciones=(RetencionXml("001", "0.100000", 95_000),))

    respuesta = cargar(cliente, escenario.como("alfa"), xml)
    conciliar_periodo_api(cliente, escenario.como("analista"))

    assert respuesta.status_code == 201, respuesta.text
    detalle = cliente.get(f"/api/cfdis/{respuesta.json()['id']}", headers=escenario.como("alfa")).json()
    assert detalle["estado"] == "CONCILIADO"
    assert detalle["conciliacion"]["monto_comparado_centavos"] == base
    assert (detalle["descuento_centavos"], detalle["retenciones_centavos"]) == (50_000, 95_000)
