"""Genera el lote golden 2026-09 (N08b): CFDIs sintéticos, reportes de venta y resultado esperado.

    python backend/tests/golden/generar_lote.py            # reescribe los archivos del lote
    python backend/tests/golden/generar_lote.py --revisar  # sólo dice si los versionados están al día

El resultado esperado NO sale del código que se prueba (`app.services.*`): sale del GUION, donde cada caso
declara a mano su veredicto y la regla que lo decide, y este script lo contrasta con su PROPIA lectura de
las reglas (docs/reglas.md y los esquemas del SAT; aritmética Decimal escrita aparte). Si el guion y esa
segunda lectura no coinciden, el script se detiene: el oráculo no se escribe con dudas.

Por CFDI el oráculo escribe la decisión (conciliado, excepción o rechazo) con la regla que la decide, y el
veredicto de CADA una de las 13 reglas fiscales: la prueba mide la coincidencia POR REGLA, no sólo el total.
Por periodo escribe el reporte de venta con su encabezado y las cifras de control que debe dar la corrida.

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
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

CARPETA = Path(__file__).resolve().parent / "lote_2026_09"
RAIZ_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(RAIZ_REPO / "seed"))

from generar_cfdi import ConceptoXml, RetencionXml, construir_cfdi_xml  # noqa: E402

# --------------------------------------------------------------------------- #
# Parámetros de la corrida (los mismos que fija tests/conftest.py)
# --------------------------------------------------------------------------- #

RFC_RECEPTOR = "FMA240101AB1"
RFC_RECEPTOR_AJENO = "XEXX010101000"
NO_CERTIFICADO = "30001000000500009901"
TOLERANCIA_CENTAVOS = Decimal(100)
TOLERANCIA_PORCENTAJE = Decimal("0.005")
TASA_IVA = Decimal("0.16")
ZONA = ZoneInfo("America/Mexico_City")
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
    "ESTRUCTURA_CFDI40", "TIPO_INGRESO", "UUID_PRESENTE", "UUID_NO_DUPLICADO", "RFC_EMISOR_VALIDO",
    "RFC_RECEPTOR_ESPERADO", "EMISOR_REGISTRADO", "CONCEPTOS_CUADRAN", "TOTALES_COHERENTES", "MONEDA_MXN",
    "IMPORTE_POSITIVO", "SELLO_PRESENTE", "CERTIFICADO_VIGENTE",
)
RE_UUID = re.compile(r"^[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}$")
RE_RFC = re.compile(r"^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$")


@dataclass(frozen=True)
class Caso:
    clave: str
    agencia: str
    fecha: str                      # tal cual va en el XML
    subtotal_centavos: int
    #: comisión del reporte = total del CFDI − desviación; None ⇒ este caso no aporta línea al reporte
    desviacion_centavos: int | None
    resultado: str                  # MATCH | PARCIAL | NO_MATCH | "" (rechazado, no se concilia)
    #: regla que decide (del motor) o reglas fiscales reprobadas unidas por «+», declarada A MANO
    regla: str
    caso: str
    defecto: str | None = None      # TOTALES | RECEPTOR | VERSION | MONEDA | RETENCION_NO_RESTADA
    #: variante del CFDI 4.0: descuento, retenciones, impuestos_locales, conceptos, tipo, moneda, tipo_cambio
    variante: dict = field(default_factory=dict)


ISR_10 = ("001", "0.100000", 100_000)
IVA_RET = ("002", "0.106667", 106_667)

# El GUION: el veredicto y la regla de cada fila están declarados a mano.
GUION: tuple[Caso, ...] = (
    Caso("G01", "A", "2026-09-03T10:00:00", 1_000_000, 0, "MATCH", "EXACTA", "coincidencia exacta"),
    Caso("G02", "B", "2026-09-15T23:59:59", 12_931, 100, "MATCH", "EN_TOLERANCIA",
         "borde absoluto inclusivo (+$1.00) en el último segundo de P1"),
    Caso("G03", "C", "2026-09-10T09:00:00", 12_931, 101, "PARCIAL", "FUERA_DE_TOLERANCIA",
         "un centavo arriba del borde absoluto"),
    Caso("G04", "D", "2026-09-12T10:00:00", 17_241_379, 99_502, "MATCH", "EN_TOLERANCIA",
         "borde porcentual inclusivo: 0.5 % de $199,004.98 = 99,502.49 → 99,502"),
    Caso("G05", "A", "2026-09-16T00:00:00", 17_241_379, 99_503, "PARCIAL", "FUERA_DE_TOLERANCIA",
         "un centavo arriba del borde porcentual, en el primer segundo de P2"),
    Caso("G06", "B", "2026-09-20T12:00:00", 502_414, 2_900, "PARCIAL", "FUERA_DE_TOLERANCIA",
         "umbral truncado: 0.5 % de $5,799.00 = 2,899.5 → 2,899 (redondeando sería MATCH)"),
    Caso("G07", "C", "2026-09-30T23:00:00", 502_414, 2_800, "MATCH", "EN_TOLERANCIA",
         "dentro de la tolerancia porcentual"),
    Caso("G08", "D", "2026-09-25T08:00:00", 250_000, -90_000, "PARCIAL", "FUERA_DE_TOLERANCIA",
         "factura de menos (diferencia negativa)"),
    Caso("G09", "A", "2026-10-05T10:00:00", 300_000, None, "NO_MATCH", "SIN_REPORTE",
         "periodo sin reporte de venta"),
    Caso("G10", "E", "2026-10-01T05:00:00Z", 86_207, 0, "MATCH", "EXACTA",
         "Fecha en UTC: 30-sep 23:00 en México ⇒ concilia en 2026-09-P2, no en octubre"),
    Caso("G11", "A", "2026-09-04T10:00:00", 500_000, 0, "", "TOTALES_COHERENTES",
         "rechazado: Total = SubTotal + IVA + 1 centavo", defecto="TOTALES"),
    Caso("G12", "B", "2026-09-05T10:00:00", 400_000, 0, "", "RFC_RECEPTOR_ESPERADO",
         "rechazado: emitido a otro receptor", defecto="RECEPTOR"),
    Caso("G13", "C", "2026-09-18T10:00:00", 350_000, 0, "", "ESTRUCTURA_CFDI40", "rechazado: CFDI 3.3",
         defecto="VERSION"),
    Caso("G14", "D", "2026-09-19T10:00:00", 450_000, 0, "", "MONEDA_MXN", "rechazado: moneda USD",
         defecto="MONEDA"),
    Caso("G15", "E", "2026-09-09T10:00:00", 200_000, None, "NO_MATCH", "SIN_REPORTE",
         "agencia sin reporte en P1"),
    Caso("G16", "C", "2026-10-06T10:00:00", 2_586_206_897, 0, "MATCH", "EXACTA",
         "importe mayor a INT32 ($30,000,000.01)"),
    # --- Variantes del CFDI 4.0 (cfdv40.xsd, implocal.xsd, catCFDI.xsd; ver test_variantes_cfdi40.py) -------
    Caso("G17", "F", "2026-09-07T10:00:00", 1_000_000, 0, "MATCH", "EXACTA",
         "persona física con retención de ISR e IVA: Total = SubTotal + IVA − retenidos",
         variante={"retenciones": (ISR_10, IVA_RET)}),
    Caso("G18", "B", "2026-10-05T10:00:00", 1_000_000, 0, "MATCH", "EXACTA",
         "descuento: IVA sobre SubTotal − Descuento", variante={"descuento": 50_000}),
    Caso("G19", "D", "2026-10-07T10:00:00", 500_000, 150, "MATCH", "EN_TOLERANCIA",
         "traslado local (implocal) sumado al Total", variante={"impuestos_locales": (10_000, 0)}),
    Caso("G20", "E", "2026-10-08T10:00:00", 100_000, 0, "MATCH", "EXACTA",
         "tres conceptos de 333.333333 = 999.999999 → SubTotal $1,000.00",
         variante={"conceptos": ("333.333333",) * 3}),
    Caso("G21", "A", "2026-10-12T10:00:00", 400_000, None, "", "TIPO_INGRESO",
         "rechazado: nota de crédito (TipoDeComprobante E)", variante={"tipo": "E"}),
    Caso("G22", "B", "2026-10-13T10:00:00", 400_000, None, "", "CONCEPTOS_CUADRAN",
         "rechazado: los conceptos suman un centavo menos que el SubTotal",
         variante={"conceptos": ("2000.00", "1999.99")}),
    Caso("G23", "F", "2026-10-14T10:00:00", 1_000_000, None, "", "TOTALES_COHERENTES",
         "rechazado: declara retención de ISR pero el Total no la resta", defecto="RETENCION_NO_RESTADA",
         variante={"retenciones": (ISR_10,)}),
    Caso("G24", "D", "2026-10-14T11:00:00", 450_000, None, "", "MONEDA_MXN",
         "rechazado: dólares con TipoCambio (bien hecho, pero las comisiones son en pesos)",
         variante={"moneda": "USD", "tipo_cambio": "17.250000"}),
    Caso("G25", "A", "2026-09-03T18:00:00", 1_000_000, None, "PARCIAL", "REPORTE_YA_CONCILIADO",
         "la agencia reemite G01 con otro UUID sin cancelarlo: el reporte ya está conciliado"),
)

#: Control negativo 1: el resultado esperado alterado a propósito (qué debe detectar la comparación).
ALTERACIONES_ESPERADO = {"distintas": {"G04": ["resultado", "estado"], "G06": ["total"], "G25": ["regla"]},
                         "sobrantes": ["G09"], "faltantes": ["G01"]}
#: Control negativo 2: el reporte de venta de G07 baja $30.00 ⇒ la diferencia excede el umbral.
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


def iva(base: int) -> int:
    return int((Decimal(base) * TASA_IVA).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def periodo_esperado(fecha: str) -> str:
    momento = datetime.fromisoformat(fecha.replace("Z", "+00:00"))
    if momento.tzinfo is not None:
        momento = momento.astimezone(ZONA)
    return f"{momento.year:04d}-{momento.month:02d}-P{1 if momento.day <= 15 else 2}"


def iva_del_caso(caso: Caso) -> int:
    return iva(caso.subtotal_centavos - caso.variante.get("descuento", 0))


def retenido_del_caso(caso: Caso) -> int:
    return sum(r[2] for r in caso.variante.get("retenciones", ()))


def total_del_caso(caso: Caso) -> int:
    """El Total que se ESCRIBE en el XML (con el defecto sembrado, si lo hay)."""
    traslado_local, retencion_local = caso.variante.get("impuestos_locales", (0, 0))
    total = (caso.subtotal_centavos - caso.variante.get("descuento", 0) + iva_del_caso(caso)
             - retenido_del_caso(caso) + traslado_local - retencion_local)
    if caso.defecto == "TOTALES":
        total += 1
    if caso.defecto == "RETENCION_NO_RESTADA":
        total += retenido_del_caso(caso)
    return total


def reglas_fiscales(caso: Caso) -> dict[str, bool]:
    """Veredicto de cada regla fiscal, leído de los parámetros del caso (no del XML ni del sistema)."""
    rfc = AGENCIAS[caso.agencia][0]
    conceptos = caso.variante.get("conceptos")
    suma_conceptos = (caso.subtotal_centavos if conceptos is None else
                      int((sum(Decimal(c) for c in conceptos) * 100).quantize(Decimal(1), ROUND_HALF_UP)))
    traslado_local, retencion_local = caso.variante.get("impuestos_locales", (0, 0))
    total_que_dicta_el_desglose = (caso.subtotal_centavos - caso.variante.get("descuento", 0)
                                   + iva_del_caso(caso) - retenido_del_caso(caso)
                                   + traslado_local - retencion_local)
    return {
        "ESTRUCTURA_CFDI40": caso.defecto != "VERSION",
        "TIPO_INGRESO": caso.variante.get("tipo", "I") == "I",
        "UUID_PRESENTE": bool(RE_UUID.match(uuid_de(caso.clave))),
        "UUID_NO_DUPLICADO": True,                      # cada caso lleva su propio UUID
        "RFC_EMISOR_VALIDO": bool(RE_RFC.match(rfc)),
        "RFC_RECEPTOR_ESPERADO": caso.defecto != "RECEPTOR",
        "EMISOR_REGISTRADO": rfc in {r for r, _ in AGENCIAS.values()},
        "CONCEPTOS_CUADRAN": suma_conceptos == caso.subtotal_centavos,
        "TOTALES_COHERENTES": total_que_dicta_el_desglose == total_del_caso(caso),
        "MONEDA_MXN": caso.defecto != "MONEDA" and caso.variante.get("moneda", "MXN") == "MXN",
        "IMPORTE_POSITIVO": total_del_caso(caso) > 0,
        "SELLO_PRESENTE": True,                         # el generador siempre escribe Sello y Certificado
        "CERTIFICADO_VIGENTE": len(NO_CERTIFICADO) == 20 and NO_CERTIFICADO.isdigit(),
    }


def lineas_de_reporte(guion: tuple[Caso, ...] = GUION) -> dict[tuple[str, str], tuple[str, int]]:
    """{(periodo, rfc): (clave del caso que la origina, comisión)}: una línea por agencia y periodo."""
    lineas: dict[tuple[str, str], tuple[str, int]] = {}
    for caso in guion:
        if caso.desviacion_centavos is None or not all(reglas_fiscales(caso).values()):
            continue                                    # sin línea, o rechazado (no llega al reporte)
        llave = (periodo_esperado(caso.fecha), AGENCIAS[caso.agencia][0])
        if llave in lineas:
            raise SystemExit(f"{caso.clave}: ya hay línea de reporte para {llave} (la tabla es UNIQUE)")
        lineas[llave] = (caso.clave, total_del_caso(caso) - caso.desviacion_centavos)
    return lineas


def dictamenes(comisiones: dict[tuple[str, str], int]) -> dict[str, tuple[str, int, str]]:
    """{clave: (resultado, diferencia, regla)} en el orden de carga (por clave), con reportes consumidos.

    docs/reglas.md C1–C5 y C9: sin reporte → NO_MATCH; |dif| ≤ umbral → MATCH, salvo que el reporte ya
    concilie otro comprobante (PARCIAL); si no, PARCIAL. Escrito aquí sin reutilizar el motor.
    """
    consumidos: set[tuple[str, str]] = set()
    salida = {}
    for caso in sorted(GUION, key=lambda c: c.clave):
        if not all(reglas_fiscales(caso).values()):
            continue
        llave = (periodo_esperado(caso.fecha), AGENCIAS[caso.agencia][0])
        if llave not in comisiones:
            salida[caso.clave] = ("NO_MATCH", 0, "SIN_REPORTE")
            continue
        comision = comisiones[llave]
        diferencia = total_del_caso(caso) - comision
        umbral = max(TOLERANCIA_CENTAVOS,
                     (Decimal(abs(comision)) * TOLERANCIA_PORCENTAJE).to_integral_value(rounding=ROUND_DOWN))
        if abs(diferencia) > umbral:
            salida[caso.clave] = ("PARCIAL", diferencia, "FUERA_DE_TOLERANCIA")
        elif llave in consumidos:
            salida[caso.clave] = ("PARCIAL", diferencia, "REPORTE_YA_CONCILIADO")
        else:
            consumidos.add(llave)
            salida[caso.clave] = ("MATCH", diferencia, "EXACTA" if diferencia == 0 else "EN_TOLERANCIA")
    return salida


def pesos(centavos: int | None) -> str:
    return "" if centavos is None else f"{Decimal(centavos) / 100:.2f}"


# --------------------------------------------------------------------------- #
# Construcción de los archivos
# --------------------------------------------------------------------------- #


def xml_del_caso(caso: Caso) -> str:
    rfc, razon = AGENCIAS[caso.agencia]
    sin_zona = caso.fecha[:19]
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
    xml = construir_cfdi_xml(
        uuid_str=uuid_de(caso.clave),
        rfc_emisor=rfc,
        nombre_emisor=razon,
        rfc_receptor=RFC_RECEPTOR_AJENO if caso.defecto == "RECEPTOR" else RFC_RECEPTOR,
        serie="G",
        folio=caso.clave[1:],
        fecha_iso=sin_zona,
        subtotal_centavos=caso.subtotal_centavos,
        impuestos_centavos=iva_del_caso(caso),
        total_centavos=total_del_caso(caso),
        no_certificado=NO_CERTIFICADO,
        version="3.3" if caso.defecto == "VERSION" else "4.0",
        moneda="USD" if caso.defecto == "MONEDA" else v.get("moneda", "MXN"),
        descripcion=f"Comisión del lote golden · {caso.caso}",
        **extras,
    )
    if caso.fecha != sin_zona:
        xml = xml.replace(f' Fecha="{sin_zona}"', f' Fecha="{caso.fecha}"', 1)
    return xml


COLUMNAS = ["uuid", "rfc_emisor", "periodo", "total", "resultado", "diferencia", "estado", "regla"]


def fila_esperada(caso: Caso, dictamen: tuple[str, int, str] | None) -> dict[str, str]:
    reprobadas = [r for r, ok in reglas_fiscales(caso).items() if not ok]
    if reprobadas:
        resultado, diferencia, estado, regla = "", None, "RECHAZADO", "+".join(reprobadas)
    else:
        assert dictamen is not None
        resultado, diferencia, regla = dictamen
        estado = "CONCILIADO" if resultado == "MATCH" else "EN_EXCEPCION"
    return {"uuid": uuid_de(caso.clave), "rfc_emisor": AGENCIAS[caso.agencia][0],
            "periodo": periodo_esperado(caso.fecha), "total": pesos(total_del_caso(caso)),
            "resultado": resultado, "diferencia": pesos(diferencia), "estado": estado, "regla": regla}


def huella(fila: dict[str, str]) -> str:
    """Hash por fila con llave estable (el UUID va primero): sha256 de los campos unidos por «|»."""
    return hashlib.sha256("|".join(fila[c] for c in COLUMNAS).encode("utf-8")).hexdigest()


def cifras_de_corrida(periodo: str, filas: list[dict[str, str]], comisiones: dict[tuple[str, str], int],
                      dictamen: dict[str, tuple[str, int, str]]) -> dict:
    """Lo que debe registrar la corrida del periodo, contado aquí sobre las filas del oráculo."""
    del_periodo = [f for f in filas if f["periodo"] == periodo]
    centavos = [(f, int(Decimal(f["total"]) * 100)) for f in del_periodo]
    conciliados = [(f, t) for f, t in centavos if f["estado"] == "CONCILIADO"]
    lineas = {rfc: c for (p, rfc), c in comisiones.items() if p == periodo}
    return {
        "cargados": len(del_periodo),
        "rechazados": sum(1 for f in del_periodo if f["estado"] == "RECHAZADO"),
        "recibidos": sum(1 for f in del_periodo if f["estado"] != "RECHAZADO"),
        "conciliados": len(conciliados),
        "excepciones": sum(1 for f in del_periodo if f["estado"] == "EN_EXCEPCION"),
        "pendientes": 0,
        "importe_conciliado_cfdi_centavos": sum(t for _, t in conciliados),
        "importe_conciliado_reporte_centavos": sum(lineas[f["rfc_emisor"]] for f, _ in conciliados),
        "total_reportado_centavos": sum(lineas.values()),
        "total_declarado_centavos": sum(lineas.values()),
        "cuadra": True,
    }


def cifras_control(filas: list[dict[str, str]], reglas: list[dict[str, str]], corridas: dict) -> dict:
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


def reporte_json(periodo: str, comisiones: dict[tuple[str, str], int], *, descuadre: int = 0) -> str:
    """Reporte de venta del periodo como lo manda el sistema de ventas: encabezado + líneas."""
    lineas = sorted((rfc, c) for (p, rfc), c in comisiones.items() if p == periodo)
    cuerpo = {
        "periodo": periodo,
        "referencia": f"RV-GOLDEN-{periodo}",
        "total_declarado_centavos": sum(c for _, c in lineas) + descuadre,
        "lineas_declaradas": len(lineas),
        "lineas": [{"rfc_agencia": rfc, "comision_centavos": c, "boletos": max(1, c // 42_500)}
                   for rfc, c in lineas],
    }
    return json.dumps(cuerpo, indent=2, ensure_ascii=False) + "\n"


def construir() -> dict[str, str]:
    """{ruta relativa a lote_2026_09/: contenido} de todo el lote."""
    archivos: dict[str, str] = {}
    origen = lineas_de_reporte()
    comisiones = {llave: comision for llave, (_, comision) in origen.items()}
    dictamen = dictamenes(comisiones)

    esperadas, reglas = [], []
    for caso in GUION:
        fila = fila_esperada(caso, dictamen.get(caso.clave))
        if (fila["resultado"], fila["regla"]) != (caso.resultado, caso.regla):
            raise SystemExit(f"{caso.clave}: el guion dice {caso.resultado or 'RECHAZADO'}/{caso.regla} y la "
                             f"lectura de las reglas da {fila['resultado'] or 'RECHAZADO'}/{fila['regla']}; "
                             "no se escribe el oráculo.")
        esperadas.append(fila)
        reglas += [{"uuid": uuid_de(caso.clave), "regla": regla, "aprobada": "true" if ok else "false"}
                   for regla, ok in reglas_fiscales(caso).items()]
        archivos[f"cfdis/{caso.clave}-{AGENCIAS[caso.agencia][0]}.xml"] = xml_del_caso(caso)

    periodos = sorted({f["periodo"] for f in esperadas})
    for periodo in sorted({p for p, _ in comisiones}):
        archivos[f"reportes/{periodo}.json"] = reporte_json(periodo, comisiones)
    corridas = {p: cifras_de_corrida(p, esperadas, comisiones, dictamen) for p in periodos}

    archivos["agencias.csv"] = csv_de(
        [{"clave": k, "rfc": rfc, "razon_social": razon} for k, (rfc, razon) in AGENCIAS.items()],
        ["clave", "rfc", "razon_social"])
    archivos["esperado.csv"] = csv_de(esperadas, COLUMNAS)
    archivos["esperado_reglas.csv"] = csv_de(reglas, ["uuid", "regla", "aprobada"])
    archivos["cifras_control.json"] = json.dumps(cifras_control(esperadas, reglas, corridas), indent=2,
                                                 ensure_ascii=False) + "\n"
    archivos["guion.csv"] = csv_de(
        [{"clave": c.clave, "uuid": uuid_de(c.clave), "agencia": AGENCIAS[c.agencia][0], "fecha": c.fecha,
          "resultado": c.resultado or "RECHAZADO", "regla": c.regla, "caso": c.caso} for c in GUION],
        ["clave", "uuid", "agencia", "fecha", "resultado", "regla", "caso"])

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

    # Control negativo 2: reporte de venta alterado (sigue cuadrando por dentro: es OTRA comisión).
    clave, ajuste = ALTERACION_REPORTE
    caso_alterado = next(c for c in GUION if c.clave == clave)
    llave = (periodo_esperado(caso_alterado.fecha), AGENCIAS[caso_alterado.agencia][0])
    alterado = dict(comisiones)
    alterado[llave] += ajuste
    archivos[f"control_negativo/reporte_{llave[0]}_alterado.json"] = reporte_json(llave[0], alterado)

    # Control negativo 3: el oráculo por regla dice lo contrario en UNA regla de UN CFDI.
    clave_r, regla_r = ALTERACION_REGLA
    archivos["control_negativo/esperado_reglas_alterado.csv"] = csv_de(
        [{**r, "aprobada": {"true": "false", "false": "true"}[r["aprobada"]]}
         if (r["uuid"], r["regla"]) == (uuid_de(clave_r), regla_r) else r for r in reglas],
        ["uuid", "regla", "aprobada"])

    # Control negativo 4: un reporte que no cuadra con su encabezado.
    archivos["control_negativo/reporte_descuadrado.json"] = reporte_json(periodos[0], comisiones,
                                                                         descuadre=DESCUADRE_REPORTE)

    archivos["control_negativo/alteraciones.json"] = json.dumps({
        "distintas": {uuid_de(k): v for k, v in ALTERACIONES_ESPERADO["distintas"].items()},
        "sobrantes": [uuid_de(k) for k in ALTERACIONES_ESPERADO["sobrantes"]],
        "faltantes": [uuid_de(k) for k in ALTERACIONES_ESPERADO["faltantes"]],
        "reporte_alterado": {"periodo": llave[0], "uuid": uuid_de(clave),
                             "campos": ["resultado", "diferencia", "estado", "regla"]},
        "regla_alterada": {"uuid": uuid_de(clave_r), "regla": regla_r},
        "reporte_descuadrado": {"periodo": periodos[0], "descuadre_centavos": DESCUADRE_REPORTE},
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
