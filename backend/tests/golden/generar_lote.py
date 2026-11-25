"""Genera el lote golden 2026-09 (N08b): CFDIs sintéticos, reportes de venta y resultado esperado.

    python backend/tests/golden/generar_lote.py            # reescribe los archivos del lote
    python backend/tests/golden/generar_lote.py --revisar  # sólo dice si los versionados están al día

El resultado esperado NO sale del código que se prueba (`app.services.*`): sale del GUION, donde cada caso
declara a mano su veredicto y la regla que lo decide, y este script lo contrasta con su PROPIA lectura de
las reglas (docs/reglas.md y los esquemas del SAT; aritmética Decimal escrita aparte). Si el guion y esa
segunda lectura no coinciden, el script se detiene: el oráculo no se escribe con dudas.

Por CFDI el oráculo escribe la decisión con la regla que la decide y el veredicto de CADA una de las 13 reglas
fiscales: la prueba mide la coincidencia POR REGLA. Por periodo escribe el reporte con su encabezado (líneas
positivas, negativas y en cero) y las cifras que debe registrar la corrida; aparte, qué CFDIs se cancelan
ante el SAT después de la primera corrida y qué cambia con la bandera del método de pago encendida.

Reglas de la segunda vuelta (revisión de conciliación, 25-nov-2026): base contra base (SubTotal − Descuento
contra |comisión|) con el IVA verificado aparte; I ampara líneas positivas y E negativas; P y T no concilian;
el empate va a revisión; la decisión es por conjuntos (no depende del orden); la Fecha es hora local.

Todo es ficticio: RFC de prueba, sellos de relleno y UUID derivados del nombre del caso.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import uuid as uuidlib
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from pathlib import Path

CARPETA = Path(__file__).resolve().parent / "lote_2026_09"
RAIZ_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(RAIZ_REPO / "seed"))

from generar_cfdi import ConceptoXml, RetencionXml, construir_cfdi_xml  # noqa: E402

# --------------------------------------------------------------------------- #
# Parámetros de la corrida (los mismos que fija tests/conftest.py y la configuración por omisión)
# --------------------------------------------------------------------------- #

RFC_RECEPTOR = "FMA240101AB1"
RFC_RECEPTOR_AJENO = "XEXX010101000"
CP_RECEPTOR, CP_AJENO = "06600", "64000"
NO_CERTIFICADO = "30001000000500009901"
TOLERANCIA_CENTAVOS = Decimal(100)
TOLERANCIA_PORCENTAJE = Decimal("0.005")
TASA_IVA = Decimal("0.16")
_NS = uuidlib.uuid5(uuidlib.NAMESPACE_DNS, "golden.fiscalmatch.dev")

AGENCIAS: dict[str, tuple[str, str]] = {
    "A": ("GAL010101AA1", "AGENCIA GOLDEN ALFA SA DE CV"),
    "B": ("GBE020202BB2", "AGENCIA GOLDEN BETA SA DE CV"),
    "C": ("GCE030303CC3", "AGENCIA GOLDEN GAMA SA DE CV"),
    "D": ("GDE040404DD4", "AGENCIA GOLDEN DELTA SA DE CV"),
    "E": ("GEP050505EE5", "AGENCIA GOLDEN EPSILON SA DE CV"),
    # Persona física (RFC de 4 letras): factura su comisión con retenciones.
    "F": ("FICT800101AB1", "PERSONA FISICA GOLDEN FICTICIA"),
}

#: Las 13 reglas fiscales, en el orden en que el sistema las reporta (docs/reglas.md, sección 1).
REGLAS_FISCALES = (
    "ESTRUCTURA_CFDI40", "TIPO_COMPROBANTE", "UUID_PRESENTE", "UUID_NO_DUPLICADO", "RFC_EMISOR_VALIDO",
    "RECEPTOR_ESPERADO", "EMISOR_REGISTRADO", "CONCEPTOS_CUADRAN", "TOTALES_COHERENTES", "MONEDA_MXN",
    "IMPORTE_POSITIVO", "SELLO_PRESENTE", "CERTIFICADO_VIGENTE",
)
RE_UUID = re.compile(r"^[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}$")
RE_RFC = re.compile(r"^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$")


@dataclass(frozen=True)
class Caso:
    clave: str
    agencia: str
    fecha: str                      # tal cual va en el XML (hora local, sin zona)
    subtotal_centavos: int
    #: línea del reporte = base − desviación (con el signo del tipo); None ⇒ el caso no aporta línea
    desviacion_centavos: int | None
    resultado: str                  # MATCH | PARCIAL | NO_MATCH | "" (rechazado o no conciliable)
    #: regla que decide, reglas fiscales reprobadas unidas por «+», TIPO_NO_CONCILIABLE o CANCELADO_SAT
    regla: str
    caso: str
    #: TOTALES | RECEPTOR | VERSION | MONEDA | RETENCION_NO_RESTADA | CP_RECEPTOR
    defecto: str | None = None
    #: descuento, retenciones, impuestos_locales, conceptos, tipo, moneda, tipo_cambio, metodo_pago,
    #: forma_pago, iva (otro IVA), relacionado (clave del CFDI relacionado), cancelar, clave_linea
    variante: dict = field(default_factory=dict)


ISR_10 = ("001", "0.100000", 100_000)
IVA_RET = ("002", "0.106667", 106_667)

# El GUION: el veredicto y la regla de cada fila están declarados a mano.
GUION: tuple[Caso, ...] = (
    Caso("G01", "A", "2026-09-03T10:00:00", 1_000_000, 0, "PARCIAL", "EMPATE",
         "compite con G25 (mismo importe, misma línea): los dos van a revisión"),
    Caso("G02", "B", "2026-09-15T23:59:59", 15_000, 100, "MATCH", "EN_TOLERANCIA",
         "borde absoluto inclusivo (+$1.00) en el último segundo de P1"),
    Caso("G03", "C", "2026-09-10T09:00:00", 15_000, 101, "PARCIAL", "FUERA_DE_TOLERANCIA",
         "un centavo arriba del borde absoluto"),
    Caso("G04", "D", "2026-09-12T10:00:00", 20_000_000, 99_502, "MATCH", "EN_TOLERANCIA",
         "borde porcentual inclusivo: 0.5 % de $199,004.98 = 99,502.49 → 99,502"),
    Caso("G05", "A", "2026-09-16T00:00:00", 20_000_001, 99_503, "PARCIAL", "FUERA_DE_TOLERANCIA",
         "un centavo arriba del borde porcentual, en el primer segundo de P2"),
    Caso("G06", "B", "2026-09-20T12:00:00", 582_800, 2_900, "PARCIAL", "FUERA_DE_TOLERANCIA",
         "umbral truncado: 0.5 % de $5,799.00 = 2,899.5 → 2,899 (redondeando sería MATCH)"),
    Caso("G07", "C", "2026-09-30T23:00:00", 582_800, 2_800, "MATCH", "EN_TOLERANCIA",
         "dentro de la tolerancia porcentual"),
    Caso("G08", "D", "2026-09-25T08:00:00", 250_000, -90_000, "PARCIAL", "FUERA_DE_TOLERANCIA",
         "factura de menos (diferencia negativa)"),
    Caso("G09", "A", "2026-10-05T10:00:00", 300_000, None, "NO_MATCH", "SIN_REPORTE",
         "periodo sin línea de la agencia"),
    Caso("G10", "E", "2026-09-30T23:59:59", 86_207, 0, "MATCH", "EXACTA",
         "Fecha local (p. ej. Tijuana) en el último segundo del mes: P2, sin reinterpretar la zona"),
    Caso("G11", "A", "2026-09-04T10:00:00", 500_000, 0, "", "TOTALES_COHERENTES",
         "rechazado: Total = SubTotal + IVA + 1 centavo", defecto="TOTALES"),
    Caso("G12", "B", "2026-09-05T10:00:00", 400_000, 0, "", "RECEPTOR_ESPERADO",
         "rechazado: emitido a otro RFC receptor", defecto="RECEPTOR"),
    Caso("G13", "C", "2026-09-18T10:00:00", 350_000, 0, "", "ESTRUCTURA_CFDI40+RECEPTOR_ESPERADO",
         "rechazado: CFDI 3.3 (tampoco trae régimen ni CP del receptor)", defecto="VERSION"),
    Caso("G14", "D", "2026-09-19T10:00:00", 450_000, 0, "", "MONEDA_MXN", "rechazado: moneda USD",
         defecto="MONEDA"),
    Caso("G15", "E", "2026-09-09T10:00:00", 200_000, None, "NO_MATCH", "SIN_REPORTE",
         "agencia sin línea en P1"),
    Caso("G16", "C", "2026-10-06T10:00:00", 2_586_206_897, 0, "MATCH", "EXACTA",
         "base mayor a INT32 ($25,862,068.97)"),
    # --- Variantes del CFDI 4.0 (cfdv40.xsd, implocal.xsd, catCFDI.xsd; ver test_variantes_cfdi40.py) -------
    Caso("G17", "F", "2026-09-07T10:00:00", 1_000_000, 0, "MATCH", "EXACTA",
         "persona física con retención de ISR e IVA: base contra base, sin falso descuadre por el neto",
         variante={"retenciones": (ISR_10, IVA_RET)}),
    Caso("G18", "B", "2026-10-05T10:00:00", 1_000_000, 0, "MATCH", "EXACTA",
         "descuento: base = SubTotal − Descuento, IVA sobre la base", variante={"descuento": 50_000}),
    Caso("G19", "D", "2026-10-07T10:00:00", 500_000, 150, "MATCH", "EN_TOLERANCIA",
         "traslado local (implocal) sumado al Total; no entra a la base",
         variante={"impuestos_locales": (10_000, 0)}),
    Caso("G20", "E", "2026-10-08T10:00:00", 100_000, 0, "MATCH", "EXACTA",
         "tres conceptos de 333.333333 = 999.999999 → SubTotal $1,000.00",
         variante={"conceptos": ("333.333333",) * 3}),
    Caso("G21", "A", "2026-10-12T10:00:00", 400_000, None, "NO_MATCH", "SIN_REPORTE",
         "nota de crédito sin devolución de su agencia en el reporte: nunca toma una comisión positiva",
         variante={"tipo": "E"}),
    Caso("G22", "B", "2026-10-13T10:00:00", 400_000, None, "", "CONCEPTOS_CUADRAN",
         "rechazado: los conceptos suman un centavo menos que el SubTotal",
         variante={"conceptos": ("2000.00", "1999.99")}),
    Caso("G23", "F", "2026-10-14T10:00:00", 1_000_000, None, "", "TOTALES_COHERENTES",
         "rechazado: declara retención de ISR pero el Total no la resta", defecto="RETENCION_NO_RESTADA",
         variante={"retenciones": (ISR_10,)}),
    Caso("G24", "D", "2026-10-14T11:00:00", 450_000, None, "", "MONEDA_MXN",
         "rechazado: dólares con TipoCambio (bien hecho, pero las comisiones son en pesos)",
         variante={"moneda": "USD", "tipo_cambio": "17.250000"}),
    Caso("G25", "A", "2026-09-03T18:00:00", 1_000_000, None, "PARCIAL", "EMPATE",
         "la agencia reemite G01 con otro UUID sin cancelarlo: compiten por la misma línea"),
    # --- Segunda vuelta: E, P/T, cancelación, empate de líneas, receptor 4.0, IVA y método de pago --------
    Caso("G26", "B", "2026-09-22T10:00:00", 50_000, 0, "MATCH", "EXACTA",
         "nota de crédito (E) relacionada con G06: ampara la devolución (línea negativa)",
         variante={"tipo": "E", "relacionado": "G06", "clave_linea": "B-DEV-1"}),
    Caso("G28", "D", "2026-09-08T10:00:00", 0, None, "", "TIPO_NO_CONCILIABLE",
         "complemento de pago (P): válido, no ampara una comisión", variante={"tipo": "P", "moneda": "XXX"}),
    Caso("G29", "E", "2026-09-21T10:00:00", 100_000, None, "", "TIPO_NO_CONCILIABLE",
         "traslado (T): válido, no ampara una comisión", variante={"tipo": "T"}),
    Caso("G30", "E", "2026-10-09T10:00:00", 700_000, 0, "NO_MATCH", "CANCELADO_SAT",
         "concilia exacto y después se cancela ante el SAT: su línea vuelve a pendiente",
         variante={"cancelar": True}),
    Caso("G31", "F", "2026-09-23T10:00:00", 300_000, None, "PARCIAL", "EMPATE",
         "cuadra igual con dos líneas de su agencia (F-1 y F-2): el motor no toma la primera"),
    Caso("G32", "D", "2026-10-16T10:00:00", 400_000, None, "", "RECEPTOR_ESPERADO",
         "rechazado: mismo RFC receptor, pero otro código postal (a nombre de otro receptor en 4.0)",
         defecto="CP_RECEPTOR"),
    Caso("G33", "B", "2026-09-11T10:00:00", 700_000, 0, "MATCH", "EXACTA",
         "PPD con forma 99: concilia con la bandera apagada; con la bandera encendida se veta",
         variante={"metodo_pago": "PPD", "forma_pago": "99"}),
    Caso("G34", "D", "2026-09-24T10:00:00", 600_000, 0, "PARCIAL", "IVA_DISTINTO",
         "la base cuadra con su línea, pero el IVA es del 8 % y no del 16 % esperado",
         variante={"iva": 48_000}),
)

#: Líneas que no salen de un caso: dos líneas iguales para el empate de G31 y una línea en cero.
LINEAS_EXTRA: tuple[tuple[str, str, int, str], ...] = (
    ("2026-09-P2", "F", 300_000, "F-1"),
    ("2026-09-P2", "F", 300_000, "F-2"),
    ("2026-10-P1", "D", 0, "D-CERO"),
)

#: Control negativo 1: el resultado esperado alterado a propósito (qué debe detectar la comparación).
ALTERACIONES_ESPERADO = {"distintas": {"G04": ["resultado", "estado"], "G06": ["total"], "G25": ["regla"]},
                         "sobrantes": ["G09"], "faltantes": ["G02"]}
#: Control negativo 2: la línea de G07 baja $30.00 ⇒ la diferencia excede el umbral.
ALTERACION_REPORTE = ("G07", -3_000)
#: Control negativo 3: el oráculo por regla dice lo contrario en UNA regla de UN CFDI.
ALTERACION_REGLA = ("G22", "CONCEPTOS_CUADRAN")
#: Control negativo 4: un reporte cuyas líneas no suman su encabezado (se rechaza completo).
DESCUADRE_REPORTE = 1


# --------------------------------------------------------------------------- #
# Segunda lectura de las reglas (independiente de app.services)
# --------------------------------------------------------------------------- #


def uuid_de(clave: str) -> str:
    return str(uuidlib.uuid5(_NS, clave)).upper()


def redondea(valor: Decimal) -> int:
    return int(valor.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def periodo_esperado(fecha: str) -> str:
    """La parte de FECHA de la Fecha (hora local del lugar de expedición, sin zona)."""
    anio, mes, dia = int(fecha[:4]), int(fecha[5:7]), int(fecha[8:10])
    return f"{anio:04d}-{mes:02d}-P{1 if dia <= 15 else 2}"


def tipo_de(caso: Caso) -> str:
    return caso.variante.get("tipo", "I")


def base_de(caso: Caso) -> int:
    return caso.subtotal_centavos - caso.variante.get("descuento", 0)


def iva_del_caso(caso: Caso) -> int:
    return caso.variante.get("iva", redondea(Decimal(base_de(caso)) * TASA_IVA))


def retenido_del_caso(caso: Caso) -> int:
    return sum(r[2] for r in caso.variante.get("retenciones", ()))


def total_del_caso(caso: Caso) -> int:
    """El Total que se ESCRIBE en el XML (con el defecto sembrado, si lo hay)."""
    traslado_local, retencion_local = caso.variante.get("impuestos_locales", (0, 0))
    total = base_de(caso) + iva_del_caso(caso) - retenido_del_caso(caso) + traslado_local - retencion_local
    if caso.defecto == "TOTALES":
        total += 1
    if caso.defecto == "RETENCION_NO_RESTADA":
        total += retenido_del_caso(caso)
    return total


def reglas_fiscales(caso: Caso) -> dict[str, bool]:
    """Veredicto de cada regla fiscal, leído de los parámetros del caso (no del XML ni del sistema)."""
    rfc = AGENCIAS[caso.agencia][0]
    tipo = tipo_de(caso)
    no_aplica = tipo in ("P", "T")
    conceptos = caso.variante.get("conceptos")
    suma_conceptos = (caso.subtotal_centavos if conceptos is None else
                      redondea(sum(Decimal(c) for c in conceptos) * 100))
    traslado_local, retencion_local = caso.variante.get("impuestos_locales", (0, 0))
    desglose = base_de(caso) + iva_del_caso(caso) - retenido_del_caso(caso) + traslado_local - retencion_local
    return {
        "ESTRUCTURA_CFDI40": caso.defecto != "VERSION",
        "TIPO_COMPROBANTE": tipo in ("I", "E", "P", "T"),
        "UUID_PRESENTE": bool(RE_UUID.match(uuid_de(caso.clave))),
        "UUID_NO_DUPLICADO": True,                      # cada caso lleva su propio UUID
        "RFC_EMISOR_VALIDO": bool(RE_RFC.match(rfc)),
        # 4.0: RFC, nombre, régimen y CP del receptor. Un 3.3 no trae régimen ni CP.
        "RECEPTOR_ESPERADO": caso.defecto not in ("RECEPTOR", "CP_RECEPTOR", "VERSION"),
        "EMISOR_REGISTRADO": rfc in {r for r, _ in AGENCIAS.values()},
        "CONCEPTOS_CUADRAN": suma_conceptos == caso.subtotal_centavos,
        "TOTALES_COHERENTES": desglose == total_del_caso(caso),
        "MONEDA_MXN": no_aplica or (caso.defecto != "MONEDA" and caso.variante.get("moneda", "MXN") == "MXN"),
        "IMPORTE_POSITIVO": no_aplica or total_del_caso(caso) > 0,
        "SELLO_PRESENTE": True,                         # el generador siempre escribe Sello y Certificado
        "CERTIFICADO_VIGENTE": len(NO_CERTIFICADO) == 20 and NO_CERTIFICADO.isdigit(),
    }


def conciliable(caso: Caso) -> bool:
    return all(reglas_fiscales(caso).values()) and tipo_de(caso) in ("I", "E")


def lineas_del_reporte(guion: tuple[Caso, ...] = GUION) -> list[dict]:
    """Las líneas del reporte: una por caso que la aporta (con el signo de su tipo) más las extra."""
    lineas = []
    for caso in guion:
        if caso.desviacion_centavos is None or not conciliable(caso):
            continue
        signo = -1 if tipo_de(caso) == "E" else 1
        lineas.append({"periodo": periodo_esperado(caso.fecha), "rfc": AGENCIAS[caso.agencia][0],
                       "comision": signo * (base_de(caso) - caso.desviacion_centavos),
                       "clave": caso.variante.get("clave_linea", ""), "origen": caso.clave})
    for periodo, agencia, comision, clave in LINEAS_EXTRA:
        lineas.append({"periodo": periodo, "rfc": AGENCIAS[agencia][0], "comision": comision, "clave": clave,
                       "origen": clave})
    vistas: dict[tuple[str, str], int] = {}
    for linea in lineas:                                 # la clave que deriva el cargador: RFC#n
        llave = (linea["periodo"], linea["rfc"])
        vistas[llave] = vistas.get(llave, 0) + 1
        linea["clave"] = linea["clave"] or f"{linea['rfc']}#{vistas[llave]}"
    return lineas


def _umbral(comision: int) -> Decimal:
    porcentual = (Decimal(abs(comision)) * TOLERANCIA_PORCENTAJE).to_integral_value(ROUND_DOWN)
    return max(TOLERANCIA_CENTAVOS, porcentual)


def dictamenes(lineas: list[dict], *, veto_metodo_pago: bool = False,
               cancelados: frozenset[str] = frozenset(), previos: dict | None = None) -> dict[str, tuple]:
    """{clave: (resultado, diferencia, regla, línea)} por conjuntos, escrito aquí sin reutilizar el motor.

    `previos` son los pares que ya estaban conciliados (se conservan); `cancelados`, los CFDIs cancelados.
    """
    previos = previos or {}
    ocupadas = {linea_ for clave, (res, _, _, linea_) in previos.items()
                if res == "MATCH" and clave not in cancelados}
    pendientes = {}
    salida: dict[str, tuple] = {}
    for caso in GUION:
        if not conciliable(caso) or caso.clave in cancelados or previos.get(caso.clave, ("",))[0] == "MATCH":
            continue
        metodo = caso.variante.get("metodo_pago", "PUE"), caso.variante.get("forma_pago", "03")
        if veto_metodo_pago and not (metodo[0] == "PUE" and metodo[1] != "99"):
            salida[caso.clave] = ("PARCIAL", 0, "METODO_PAGO", None)
            continue
        conceptos = len(caso.variante.get("conceptos", ("x",)))
        if abs(iva_del_caso(caso) - redondea(Decimal(base_de(caso)) * TASA_IVA)) > conceptos:
            salida[caso.clave] = ("PARCIAL", 0, "IVA_DISTINTO", None)
            continue
        pendientes[caso.clave] = caso

    def compatibles(caso: Caso) -> list[dict]:
        negativa = tipo_de(caso) == "E"
        return [x for x in lineas if x["periodo"] == periodo_esperado(caso.fecha)
                and x["rfc"] == AGENCIAS[caso.agencia][0] and x["comision"] != 0
                and (x["comision"] < 0) == negativa]

    def dif(caso: Caso, linea_: dict) -> int:
        return base_de(caso) - abs(linea_["comision"])

    while True:
        libres = [x for x in lineas if x["clave"] not in ocupadas]
        dentro = {k: [x for x in compatibles(c) if x in libres and abs(dif(c, x)) <= _umbral(x["comision"])]
                  for k, c in pendientes.items()}
        nuevos = []
        for k, cands in dentro.items():
            minimo = min((abs(dif(pendientes[k], y)) for y in cands), default=None)
            mejores = [x for x in cands if abs(dif(pendientes[k], x)) == minimo]
            if len(mejores) != 1:
                continue
            rivales = {j: abs(dif(pendientes[j], mejores[0])) for j in pendientes if mejores[0] in dentro[j]}
            if [j for j, d in rivales.items() if d == min(rivales.values())] == [k]:
                nuevos.append((k, mejores[0]))
        if not nuevos:
            break
        for k, linea_ in nuevos:
            d = dif(pendientes.pop(k), linea_)
            salida[k] = ("MATCH", d, "EXACTA" if d == 0 else "EN_TOLERANCIA", linea_["clave"])
            ocupadas.add(linea_["clave"])
    for k, caso in pendientes.items():
        libres = [x for x in compatibles(caso) if x["clave"] not in ocupadas]
        if any(abs(dif(caso, x)) <= _umbral(x["comision"]) for x in libres):
            salida[k] = ("PARCIAL", 0, "EMPATE", None)
        elif any(abs(dif(caso, x)) <= _umbral(x["comision"]) for x in compatibles(caso)):
            salida[k] = ("PARCIAL", 0, "REPORTE_YA_CONCILIADO", None)
        elif compatibles(caso):
            cercana = min(compatibles(caso), key=lambda x: abs(dif(caso, x)))
            salida[k] = ("PARCIAL", dif(caso, cercana), "FUERA_DE_TOLERANCIA", cercana["clave"])
        else:
            salida[k] = ("NO_MATCH", 0, "SIN_REPORTE", None)
    return salida


def decision_final(lineas: list[dict], *, veto_metodo_pago: bool = False) -> dict[str, tuple]:
    """Primera corrida, cancelaciones ante el SAT y segunda corrida (conserva los pares vigentes)."""
    primera = dictamenes(lineas, veto_metodo_pago=veto_metodo_pago)
    cancelados = frozenset(c.clave for c in GUION if c.variante.get("cancelar"))
    segunda = dictamenes(lineas, veto_metodo_pago=veto_metodo_pago, cancelados=cancelados, previos=primera)
    final = {**primera, **segunda}
    for clave in cancelados:
        resultado, diferencia, _, linea_ = primera[clave]
        final[clave] = ("NO_MATCH", diferencia, "CANCELADO_SAT", linea_)
    return final


def pesos(centavos: int | None) -> str:
    return "" if centavos is None else f"{Decimal(centavos) / 100:.2f}"


# --------------------------------------------------------------------------- #
# Construcción de los archivos
# --------------------------------------------------------------------------- #


def xml_del_caso(caso: Caso) -> str:
    rfc, razon = AGENCIAS[caso.agencia]
    v = caso.variante
    extras: dict = {}
    if "descuento" in v:
        extras["descuento_centavos"] = v["descuento"]
    if "retenciones" in v:
        extras["retenciones"] = tuple(RetencionXml(*r) for r in v["retenciones"])
    if "impuestos_locales" in v:
        extras["impuestos_locales"] = v["impuestos_locales"]
    if "conceptos" in v:
        extras["conceptos"] = tuple(ConceptoXml(importe) for importe in v["conceptos"])
    if "tipo" in v:
        extras["tipo_comprobante"] = v["tipo"]
    if "tipo_cambio" in v:
        extras["tipo_cambio"] = v["tipo_cambio"]
    for campo in ("metodo_pago", "forma_pago"):
        if campo in v:
            extras[campo] = v[campo]
    if caso.defecto == "CP_RECEPTOR":
        extras["lugar_expedicion"] = CP_AJENO
    xml = construir_cfdi_xml(
        uuid_str=uuid_de(caso.clave),
        rfc_emisor=rfc,
        nombre_emisor=razon,
        rfc_receptor=RFC_RECEPTOR_AJENO if caso.defecto == "RECEPTOR" else RFC_RECEPTOR,
        serie="G",
        folio=caso.clave[1:],
        fecha_iso=caso.fecha,
        subtotal_centavos=caso.subtotal_centavos,
        impuestos_centavos=iva_del_caso(caso),
        total_centavos=total_del_caso(caso),
        no_certificado=NO_CERTIFICADO,
        version="3.3" if caso.defecto == "VERSION" else "4.0",
        moneda="USD" if caso.defecto == "MONEDA" else v.get("moneda", "MXN"),
        descripcion=f"Comisión del lote golden · {caso.caso}",
        **extras,
    )
    if "relacionado" in v:                               # catCFDI.xsd c_TipoRelacion 01
        xml = xml.replace("  <cfdi:Emisor", '  <cfdi:CfdiRelacionados TipoRelacion="01">\n'
                          f'    <cfdi:CfdiRelacionado UUID="{uuid_de(v["relacionado"])}"/>\n'
                          "  </cfdi:CfdiRelacionados>\n  <cfdi:Emisor", 1)
    return xml


COLUMNAS = ["uuid", "rfc_emisor", "periodo", "total", "resultado", "diferencia", "estado", "regla"]


def fila_esperada(caso: Caso, dictamen: tuple | None) -> dict[str, str]:
    reprobadas = [r for r, ok in reglas_fiscales(caso).items() if not ok]
    base = {"uuid": uuid_de(caso.clave), "rfc_emisor": AGENCIAS[caso.agencia][0],
            "periodo": periodo_esperado(caso.fecha), "total": pesos(total_del_caso(caso))}
    if reprobadas:
        return {**base, "resultado": "", "diferencia": "", "estado": "RECHAZADO",
                "regla": "+".join(reprobadas)}
    if tipo_de(caso) in ("P", "T"):
        return {**base, "resultado": "", "diferencia": "", "estado": "NO_CONCILIABLE",
                "regla": "TIPO_NO_CONCILIABLE"}
    assert dictamen is not None
    resultado, diferencia, regla, _ = dictamen
    estado = ("CANCELADO" if regla == "CANCELADO_SAT" else "CONCILIADO" if resultado == "MATCH"
              else "EN_EXCEPCION")
    return {**base, "resultado": resultado, "diferencia": pesos(diferencia), "estado": estado, "regla": regla}


def huella(fila: dict[str, str]) -> str:
    """Hash por fila con llave estable (el UUID va primero): sha256 de los campos unidos por «|»."""
    return hashlib.sha256("|".join(fila[c] for c in COLUMNAS).encode("utf-8")).hexdigest()


def cifras_de_corrida(periodo: str, final: dict[str, tuple], lineas: list[dict]) -> dict:
    """Lo que debe registrar la SEGUNDA corrida del periodo, contado aquí sobre el guion."""
    casos = [c for c in GUION if periodo_esperado(c.fecha) == periodo]
    del_periodo = [x for x in lineas if x["periodo"] == periodo]
    estado = {c.clave: fila_esperada(c, final.get(c.clave))["estado"] for c in casos}
    conciliados = [c for c in casos if estado[c.clave] == "CONCILIADO"]
    usadas = {final[c.clave][3] for c in conciliados}
    signo = {c.clave: -1 if tipo_de(c) == "E" else 1 for c in casos}
    cancelados_con_linea = [c for c in casos if estado[c.clave] == "CANCELADO"]
    return {
        "cargados": len(casos),
        "rechazados": sum(1 for e in estado.values() if e == "RECHAZADO"),
        "no_conciliables": sum(1 for e in estado.values() if e == "NO_CONCILIABLE"),
        "cancelados": len(cancelados_con_linea),
        "recibidos": sum(1 for e in estado.values() if e in ("CONCILIADO", "EN_EXCEPCION", "VALIDADO")),
        "conciliados": len(conciliados),
        "excepciones": sum(1 for e in estado.values() if e == "EN_EXCEPCION"),
        "pendientes": 0,
        "lineas": len(del_periodo),
        "lineas_conciliadas": len(usadas),
        "lineas_sin_factura": sum(1 for x in del_periodo if x["comision"] != 0 and x["clave"] not in usadas),
        "lineas_en_cero": sum(1 for x in del_periodo if x["comision"] == 0),
        "importe_conciliado_cfdi_centavos": sum(signo[c.clave] * base_de(c) for c in conciliados),
        "importe_conciliado_reporte_centavos": sum(x["comision"] for x in del_periodo
                                                   if x["clave"] in usadas),
        "total_reportado_centavos": sum(x["comision"] for x in del_periodo),
        "total_declarado_centavos": sum(x["comision"] for x in del_periodo) if del_periodo else None,
        "cuadra": True,
        "reducciones_legitimas": len(cancelados_con_linea),
    }


def cifras_control(filas: list[dict[str, str]], reglas: list[dict[str, str]], corridas: dict,
                   con_veto: dict) -> dict:
    """Conteo, sumas en Decimal (nunca float), conteos por regla y hash del lote independiente del orden."""
    def contar(campo: str, vacio: str) -> dict[str, int]:
        cuenta: dict[str, int] = {}
        for fila in filas:
            cuenta[fila[campo] or vacio] = cuenta.get(fila[campo] or vacio, 0) + 1
        return dict(sorted(cuenta.items()))

    reglas_fiscales_cuenta = {
        regla: {"aprobada": sum(1 for r in reglas if r["regla"] == regla and r["aprobada"] == "true"),
                "reprobada": sum(1 for r in reglas if r["regla"] == regla and r["aprobada"] == "false")}
        for regla in REGLAS_FISCALES
    }
    return {
        "conteo": len(filas),
        "suma_total": f"{sum((Decimal(f['total']) for f in filas), Decimal(0)):.2f}",
        "suma_diferencia": f"{sum((Decimal(f['diferencia'] or 0) for f in filas), Decimal(0)):.2f}",
        "por_estado": contar("estado", ""),
        "por_resultado": contar("resultado", "(sin conciliar)"),
        "por_regla": contar("regla", "(sin regla)"),
        "hash_lote": hashlib.sha256("\n".join(sorted(huella(f) for f in filas)).encode()).hexdigest(),
        "reglas_fiscales": reglas_fiscales_cuenta,
        "corridas": corridas,
        "con_veto_metodo_pago": con_veto,
        "definicion_hash": "sha256('|'.join(uuid, rfc_emisor, periodo, total, resultado, diferencia, "
                           "estado, regla)); importes con 2 decimales y vacío si no hay; hash_lote = sha256 "
                           "de las huellas ordenadas unidas por salto de línea",
    }


def csv_de(filas: list[dict[str, str]], columnas: list[str]) -> str:
    salida = io.StringIO()
    escritor = csv.DictWriter(salida, fieldnames=columnas, lineterminator="\n")
    escritor.writeheader()
    escritor.writerows(filas)
    return salida.getvalue()


def reporte_json(periodo: str, lineas: list[dict], *, descuadre: int = 0) -> str:
    """Reporte de venta del periodo como lo manda el sistema de ventas: encabezado + líneas con su clave."""
    del_periodo = sorted((x for x in lineas if x["periodo"] == periodo), key=lambda x: (x["rfc"], x["clave"]))
    cuerpo = {
        "periodo": periodo,
        "referencia": f"RV-GOLDEN-{periodo}",
        "total_declarado_centavos": sum(x["comision"] for x in del_periodo) + descuadre,
        "lineas_declaradas": len(del_periodo),
        "lineas": [{"rfc_agencia": x["rfc"], "comision_centavos": x["comision"],
                    "boletos": max(1, abs(x["comision"]) // 42_500), "clave": x["clave"]}
                   for x in del_periodo],
    }
    return json.dumps(cuerpo, indent=2, ensure_ascii=False) + "\n"


def construir() -> dict[str, str]:
    """{ruta relativa a lote_2026_09/: contenido} de todo el lote."""
    archivos: dict[str, str] = {}
    lineas = lineas_del_reporte()
    final = decision_final(lineas)

    esperadas, reglas = [], []
    for caso in GUION:
        fila = fila_esperada(caso, final.get(caso.clave))
        if (fila["resultado"], fila["regla"]) != (caso.resultado, caso.regla):
            dice = f"{caso.resultado or '(sin resultado)'}/{caso.regla}"
            da = f"{fila['resultado'] or '(sin resultado)'}/{fila['regla']}"
            raise SystemExit(f"{caso.clave}: el guion dice {dice} y la lectura de las reglas da {da}; "
                             "no se escribe el oráculo.")
        esperadas.append(fila)
        reglas += [{"uuid": uuid_de(caso.clave), "regla": regla, "aprobada": "true" if ok else "false"}
                   for regla, ok in reglas_fiscales(caso).items()]
        archivos[f"cfdis/{caso.clave}-{AGENCIAS[caso.agencia][0]}.xml"] = xml_del_caso(caso)

    periodos_lineas = sorted({x["periodo"] for x in lineas})
    for periodo in periodos_lineas:
        archivos[f"reportes/{periodo}.json"] = reporte_json(periodo, lineas)
    corridas = {p: cifras_de_corrida(p, final, lineas) for p in sorted({f["periodo"] for f in esperadas})}

    # Lo que cambia con la bandera del método de pago encendida (medido aparte, «coincide en N de M»).
    con_veto = decision_final(lineas, veto_metodo_pago=True)
    cambios = {}
    for caso in GUION:
        normal = fila_esperada(caso, final.get(caso.clave))
        vetada = fila_esperada(caso, con_veto.get(caso.clave))
        if normal != vetada:
            cambios[uuid_de(caso.clave)] = vetada

    archivos["agencias.csv"] = csv_de(
        [{"clave": k, "rfc": rfc, "razon_social": razon} for k, (rfc, razon) in AGENCIAS.items()],
        ["clave", "rfc", "razon_social"])
    archivos["cancelaciones.csv"] = csv_de(
        [{"uuid": uuid_de(c.clave), "motivo": f"Cancelado ante el SAT (golden {c.clave})"}
         for c in GUION if c.variante.get("cancelar")], ["uuid", "motivo"])
    archivos["esperado.csv"] = csv_de(esperadas, COLUMNAS)
    archivos["esperado_reglas.csv"] = csv_de(reglas, ["uuid", "regla", "aprobada"])
    cifras = cifras_control(esperadas, reglas, corridas, cambios)
    archivos["cifras_control.json"] = json.dumps(cifras, indent=2, ensure_ascii=False) + "\n"
    archivos["guion.csv"] = csv_de(
        [{"clave": c.clave, "uuid": uuid_de(c.clave), "agencia": AGENCIAS[c.agencia][0], "fecha": c.fecha,
          "tipo": tipo_de(c), "resultado": c.resultado or "(sin resultado)", "regla": c.regla, "caso": c.caso}
         for c in GUION],
        ["clave", "uuid", "agencia", "fecha", "tipo", "resultado", "regla", "caso"])

    # Control negativo 1: esperado alterado.
    por_clave = {c.clave: dict(f) for c, f in zip(GUION, esperadas, strict=True)}
    alteradas = []
    for caso in GUION:
        fila = dict(por_clave[caso.clave])
        if caso.clave in ALTERACIONES_ESPERADO["sobrantes"]:
            continue                                      # el golden «olvida» la fila
        if caso.clave == "G04":
            fila["resultado"], fila["estado"] = "PARCIAL", "EN_EXCEPCION"
        if caso.clave == "G06":
            fila["total"] = pesos(int(Decimal(fila["total"]) * 100) + 1)
        if caso.clave == "G25":
            fila["regla"] = "FUERA_DE_TOLERANCIA"         # misma decisión, otro motivo
        alteradas.append(fila)
        if caso.clave in ALTERACIONES_ESPERADO["faltantes"]:
            alteradas.append(dict(fila))                  # el golden pide la fila DOS veces
    archivos["control_negativo/esperado_alterado.csv"] = csv_de(alteradas, COLUMNAS)

    # Control negativo 2: línea alterada (el reporte sigue cuadrando por dentro: es OTRA comisión).
    clave, ajuste = ALTERACION_REPORTE
    alteradas_lineas = [dict(x, comision=x["comision"] + ajuste) if x["origen"] == clave else x
                        for x in lineas]
    periodo_alterado = next(x["periodo"] for x in lineas if x["origen"] == clave)
    archivos[f"control_negativo/reporte_{periodo_alterado}_alterado.json"] = reporte_json(periodo_alterado,
                                                                                         alteradas_lineas)

    # Control negativo 3: el oráculo por regla dice lo contrario en UNA regla de UN CFDI.
    clave_r, regla_r = ALTERACION_REGLA
    archivos["control_negativo/esperado_reglas_alterado.csv"] = csv_de(
        [{**r, "aprobada": {"true": "false", "false": "true"}[r["aprobada"]]}
         if (r["uuid"], r["regla"]) == (uuid_de(clave_r), regla_r) else r for r in reglas],
        ["uuid", "regla", "aprobada"])

    # Control negativo 4: un reporte que no cuadra con su encabezado.
    archivos["control_negativo/reporte_descuadrado.json"] = reporte_json(periodos_lineas[0], lineas,
                                                                         descuadre=DESCUADRE_REPORTE)

    archivos["control_negativo/alteraciones.json"] = json.dumps({
        "distintas": {uuid_de(k): v for k, v in ALTERACIONES_ESPERADO["distintas"].items()},
        "sobrantes": [uuid_de(k) for k in ALTERACIONES_ESPERADO["sobrantes"]],
        "faltantes": [uuid_de(k) for k in ALTERACIONES_ESPERADO["faltantes"]],
        "reporte_alterado": {"periodo": periodo_alterado, "uuid": uuid_de(clave),
                             "campos": ["resultado", "diferencia", "estado", "regla"]},
        "regla_alterada": {"uuid": uuid_de(clave_r), "regla": regla_r},
        "reporte_descuadrado": {"periodo": periodos_lineas[0], "descuadre_centavos": DESCUADRE_REPORTE},
    }, indent=2, ensure_ascii=False) + "\n"
    return archivos


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--revisar", action="store_true", help="no escribe; sale con 1 si algo difiere")
    args = parser.parse_args()
    archivos = construir()
    versionados = {p.relative_to(CARPETA).as_posix() for p in CARPETA.rglob("*") if p.is_file()}
    distintos = [r for r, c in archivos.items()
                 if not (CARPETA / r).is_file() or (CARPETA / r).read_text(encoding="utf-8") != c]
    sobrantes = sorted(versionados - set(archivos))
    if args.revisar:
        print(f"{len(archivos)} archivos · {len(distintos)} distintos de lo versionado: {distintos}"
              f" · sobrantes: {sobrantes}")
        return 1 if distintos or sobrantes else 0
    for ruta in sobrantes:
        (CARPETA / ruta).unlink()
    for ruta, contenido in archivos.items():
        destino = CARPETA / ruta
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(contenido, encoding="utf-8")
    print(f"{len(archivos)} archivos escritos en {CARPETA} ({len(distintos)} cambiaron, "
          f"{len(sobrantes)} sobrantes borrados)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
