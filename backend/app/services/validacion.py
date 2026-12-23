"""Validación fiscal de CFDI 4.0 para FiscalMatch.

Dos responsabilidades separadas a propósito:

1. `parsear_cfdi` — **fidelidad**: extrae del XML lo que el documento dice, sin
   corregirlo ni normalizarlo. Sólo falla (con `ErrorParseoCfdi`) cuando el
   documento es ilegible: XML mal formado, nodo raíz equivocado o un importe
   que no es un decimal.
2. `validar` — **juicio**: aplica las reglas fiscales sobre lo ya extraído y
   devuelve un veredicto POR REGLA. Nunca lanza: un CFDI malo no es un error
   del programa, es un hallazgo que hay que registrar en la bitácora.

Todo importe se convierte a CENTAVOS enteros con `Decimal`. Nunca `float`:
en materia fiscal un centavo de diferencia es un hallazgo, y `0.1 + 0.2` en
binario no da `0.3`.

Sin dependencias externas: `xml.etree.ElementTree` de la biblioteca estándar.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from xml.etree import ElementTree as ET

# --------------------------------------------------------------------------- #
# Constantes del estándar
# --------------------------------------------------------------------------- #

NS_CFDI = "http://www.sat.gob.mx/cfd/4"
NS_TFD = "http://www.sat.gob.mx/TimbreFiscalDigital"
#: Complemento de impuestos locales: http://www.sat.gob.mx/sitio_internet/cfd/implocal/implocal.xsd
NS_IMPLOCAL = "http://www.sat.gob.mx/implocal"

#: Mapa de espacios de nombres oficial del CFDI 4.0.
NS: dict[str, str] = {"cfdi": NS_CFDI, "tfd": NS_TFD}

VERSION_ESPERADA = "4.0"
#: catCFDI.xsd, c_TipoDeComprobante = I, E, T, N, P. I ampara comisiones (líneas positivas del reporte) y
#: E notas de crédito (líneas negativas: devoluciones o ajustes). P y T son válidos pero no amparan una
#: comisión: quedan NO_CONCILIABLE con su motivo. N no es un comprobante de comisión: se rechaza.
TIPOS_CONCILIABLES = frozenset({"I", "E"})
TIPOS_NO_CONCILIABLES = frozenset({"P", "T"})

MONEDA_ESPERADA = "MXN"
DIGITOS_NO_CERTIFICADO = 20

# UUID del timbre: 8-4-4-4-12 hexadecimal.
RE_UUID = re.compile(
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$"
)
# RFC mexicano: 3 letras (moral) o 4 (física) + fecha AAMMDD + homoclave.
RE_RFC = re.compile(r"^[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}$")
# Número de certificado del SAT: exactamente 20 dígitos.
RE_NO_CERTIFICADO = re.compile(r"^[0-9]{20}$")

#: Identificadores de las reglas, en el orden en que se evalúan y se reportan.
REGLAS: tuple[str, ...] = (
    "ESTRUCTURA_CFDI40",
    "TIPO_COMPROBANTE",
    "UUID_PRESENTE",
    "UUID_NO_DUPLICADO",
    "RFC_EMISOR_VALIDO",
    "RECEPTOR_ESPERADO",
    "EMISOR_REGISTRADO",
    "CONCEPTOS_CUADRAN",
    "TOTALES_COHERENTES",
    "MONEDA_MXN",
    "IMPORTE_POSITIVO",
    "SELLO_PRESENTE",
    "CERTIFICADO_VIGENTE",
)


class ErrorParseoCfdi(ValueError):
    """El XML no pudo leerse como un CFDI. El mensaje dice exactamente qué falló."""


# --------------------------------------------------------------------------- #
# Estructuras de datos
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class CfdiParseado:
    """Datos extraídos del XML tal como vienen. Los importes ya en centavos.

    `impuestos_centavos` son los TRASLADADOS federales (Impuestos@TotalImpuestosTrasladados); los
    retenidos, el descuento y los impuestos locales van aparte porque el Total los combina con signo.
    """

    uuid: str
    rfc_emisor: str
    rfc_receptor: str
    serie: str | None
    folio: str | None
    fecha_emision: date
    subtotal_centavos: int
    impuestos_centavos: int
    total_centavos: int
    moneda: str
    no_certificado: str
    tipo_comprobante: str = ""
    descuento_centavos: int = 0
    retenciones_centavos: int = 0
    traslados_locales_centavos: int = 0
    retenciones_locales_centavos: int = 0
    #: Número de `cfdi:Concepto` y la suma de sus importes y descuentos, redondeada UNA vez al centavo.
    conceptos: int = 0
    suma_conceptos_centavos: int = 0
    descuento_conceptos_centavos: int = 0
    receptor_nombre: str = ""
    receptor_regimen: str = ""
    receptor_cp: str = ""
    metodo_pago: str = ""
    forma_pago: str = ""
    #: (TipoRelacion, UUID) de cada cfdi:CfdiRelacionado: NO son el UUID de este comprobante.
    relacionados: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ResultadoRegla:
    """Veredicto de UNA regla de validación fiscal."""

    regla: str
    aprobada: bool
    detalle: str


# --------------------------------------------------------------------------- #
# Utilidades de parseo
# --------------------------------------------------------------------------- #


def _nombre_local(etiqueta: str) -> str:
    """Devuelve el nombre del elemento sin su espacio de nombres."""
    return etiqueta.rsplit("}", 1)[-1]


def _raiz(xml_texto: str) -> ET.Element:
    """Devuelve el nodo `cfdi:Comprobante` o lanza `ErrorParseoCfdi`."""
    if not (xml_texto or "").strip():
        raise ErrorParseoCfdi("El XML viene vacío.")
    try:
        raiz = ET.fromstring(xml_texto)
    except ET.ParseError as exc:
        raise ErrorParseoCfdi(f"El XML está mal formado: {exc}.") from exc
    if _nombre_local(raiz.tag) != "Comprobante":
        raise ErrorParseoCfdi(
            f"El nodo raíz es '{_nombre_local(raiz.tag)}' y se esperaba 'cfdi:Comprobante'."
        )
    return raiz


def _hijo(padre: ET.Element, nombre: str) -> ET.Element | None:
    """Hijo directo por nombre local (tolerante al espacio de nombres declarado)."""
    encontrado = padre.find(f"cfdi:{nombre}", NS)
    if encontrado is not None:
        return encontrado
    for hijo in padre:
        if _nombre_local(hijo.tag) == nombre:
            return hijo
    return None


def _descendiente(raiz: ET.Element, nombre: str) -> ET.Element | None:
    """Primer descendiente por nombre local (el timbre vive dentro de Complemento)."""
    for elemento in raiz.iter():
        if _nombre_local(elemento.tag) == nombre:
            return elemento
    return None


def _atributo(elemento: ET.Element, nombre: str) -> str:
    """Atributo ya recortado; cadena vacía si no está."""
    return (elemento.get(nombre) or "").strip()


def _opcional(valor: str) -> str | None:
    """Serie y Folio son opcionales en el CFDI: vacío se guarda como NULL."""
    return valor or None


def _a_decimal(valor: str, *, campo: str) -> Decimal:
    """Importe en texto → `Decimal` exacto (con todos sus decimales), o `ErrorParseoCfdi`."""
    texto = (valor or "").strip()
    if not texto:
        raise ErrorParseoCfdi(f"El atributo '{campo}' viene vacío y es obligatorio.")
    try:
        importe = Decimal(texto)
    except InvalidOperation as exc:
        raise ErrorParseoCfdi(
            f"El atributo '{campo}' no es un importe decimal válido: '{texto}'."
        ) from exc
    if not importe.is_finite():
        raise ErrorParseoCfdi(f"El atributo '{campo}' no es un importe finito: '{texto}'.")
    return importe


def _centavos_de(importe: Decimal) -> int:
    """Un `Decimal` en pesos → centavos enteros, redondeando la mitad hacia arriba (ADR 0002)."""
    return int(importe.scaleb(2).to_integral_value(ROUND_HALF_UP))


def a_centavos(valor: str, *, campo: str) -> int:
    """Convierte un importe decimal en texto ("1234.56") a centavos enteros.

    Usa `Decimal` de principio a fin. Jamás `float`: `float("0.1") + float("0.2")`
    da 0.30000000000000004 y eso, acumulado sobre un periodo, es una diferencia
    que nadie puede explicar en una auditoría.
    """
    return _centavos_de(_a_decimal(valor, campo=campo))


def _opcional_centavos(elemento: ET.Element | None, nombre: str, *, campo: str) -> int:
    """Atributo de importe opcional: ausente (o el nodo ausente) vale 0."""
    if elemento is None or not _atributo(elemento, nombre):
        return 0
    return a_centavos(_atributo(elemento, nombre), campo=campo)


def _a_fecha(valor: str) -> date:
    """Día de emisión: la parte de FECHA del atributo, tal cual.

    cfdv40.xsd, Fecha: «Se expresa en la forma AAAA-MM-DDThh:mm:ss y debe corresponder con la hora local donde
    se expide el comprobante»; su patrón (tdCFDI.xsd t_FechaH) no admite zona. Es una fecha local INGENUA: no
    se convierte a UTC ni se reinterpreta con la zona del centro del país (el comprobante puede expedirse en
    Quintana Roo o en Baja California). Si un documento trae un sufijo de zona, igual decide la parte de
    fecha.
    """
    texto = (valor or "").strip()
    if not texto:
        raise ErrorParseoCfdi("El atributo 'Fecha' viene vacío y es obligatorio.")
    try:
        return date.fromisoformat(texto[:10])
    except ValueError as exc:
        raise ErrorParseoCfdi(
            f"El atributo 'Fecha' no es una fecha ISO 8601 válida: '{texto}'."
        ) from exc


# --------------------------------------------------------------------------- #
# Parseo
# --------------------------------------------------------------------------- #


def parsear_cfdi(xml_texto: str) -> CfdiParseado:
    """Extrae del XML los datos del CFDI. No juzga: eso le toca a `validar`.

    Lo que **sí** hace fallar el parseo (con `ErrorParseoCfdi`): XML mal formado,
    nodo raíz distinto de `cfdi:Comprobante`, falta de `cfdi:Emisor`/`cfdi:Receptor`,
    o un importe/fecha ilegible.

    Lo que **no** hace fallar el parseo (lo reporta después una regla): versión
    distinta de 4.0, ausencia de timbre, RFC con formato inválido, moneda
    extranjera o números de certificado raros.
    """
    raiz = _raiz(xml_texto)

    emisor = _hijo(raiz, "Emisor")
    if emisor is None:
        raise ErrorParseoCfdi("El comprobante no trae el nodo 'cfdi:Emisor'.")
    receptor = _hijo(raiz, "Receptor")
    if receptor is None:
        raise ErrorParseoCfdi("El comprobante no trae el nodo 'cfdi:Receptor'.")

    # El UUID del comprobante es el de SU timbre (tfd:TimbreFiscalDigital, dentro de cfdi:Complemento). Los
    # cfdi:CfdiRelacionado, que van ANTES en el documento, traen el UUID de OTROS comprobantes.
    # El timbre puede faltar (CFDI sin timbrar): se reporta como regla, no como error.
    timbre = _descendiente(raiz, "TimbreFiscalDigital")
    uuid = _atributo(timbre, "UUID") if timbre is not None else ""
    relacionados = tuple(
        (_atributo(grupo, "TipoRelacion"), _atributo(rel, "UUID").upper())
        for grupo in raiz if _nombre_local(grupo.tag) == "CfdiRelacionados"
        for rel in grupo if _nombre_local(rel.tag) == "CfdiRelacionado"
    )

    # Impuestos del comprobante: nodo hijo DIRECTO (los de cada concepto viven más adentro). Sin él, 0.
    nodo_impuestos = _hijo(raiz, "Impuestos")
    impuestos_centavos = _opcional_centavos(
        nodo_impuestos, "TotalImpuestosTrasladados", campo="Impuestos@TotalImpuestosTrasladados"
    )
    retenciones_centavos = _opcional_centavos(
        nodo_impuestos, "TotalImpuestosRetenidos", campo="Impuestos@TotalImpuestosRetenidos"
    )

    # Complemento implocal (dentro de cfdi:Complemento): TotaldeTraslados y TotaldeRetenciones, con esa
    # capitalización exacta en implocal.xsd.
    locales = _descendiente(raiz, "ImpuestosLocales")
    traslados_locales = _opcional_centavos(locales, "TotaldeTraslados", campo="implocal@TotaldeTraslados")
    retenciones_locales = _opcional_centavos(
        locales, "TotaldeRetenciones", campo="implocal@TotaldeRetenciones"
    )

    # Conceptos: se suman en Decimal con TODOS sus decimales (t_Importe admite seis) y se redondea UNA
    # vez al centavo; redondear cada concepto antes de sumar acumula error.
    nodo_conceptos = _hijo(raiz, "Conceptos")
    conceptos = [] if nodo_conceptos is None else [
        hijo for hijo in nodo_conceptos if _nombre_local(hijo.tag) == "Concepto"
    ]
    suma_conceptos = sum(
        (_a_decimal(_atributo(c, "Importe"), campo=f"Concepto[{i}]@Importe")
         for i, c in enumerate(conceptos, start=1)),
        Decimal(0),
    )
    descuento_conceptos = sum(
        (_a_decimal(_atributo(c, "Descuento"), campo=f"Concepto[{i}]@Descuento")
         for i, c in enumerate(conceptos, start=1) if _atributo(c, "Descuento")),
        Decimal(0),
    )

    return CfdiParseado(
        uuid=uuid,
        rfc_emisor=_atributo(emisor, "Rfc"),
        rfc_receptor=_atributo(receptor, "Rfc"),
        serie=_opcional(_atributo(raiz, "Serie")),
        folio=_opcional(_atributo(raiz, "Folio")),
        fecha_emision=_a_fecha(_atributo(raiz, "Fecha")),
        subtotal_centavos=a_centavos(_atributo(raiz, "SubTotal"), campo="SubTotal"),
        impuestos_centavos=impuestos_centavos,
        total_centavos=a_centavos(_atributo(raiz, "Total"), campo="Total"),
        moneda=_atributo(raiz, "Moneda"),
        no_certificado=_atributo(raiz, "NoCertificado"),
        tipo_comprobante=_atributo(raiz, "TipoDeComprobante"),
        receptor_nombre=_atributo(receptor, "Nombre"),
        receptor_regimen=_atributo(receptor, "RegimenFiscalReceptor"),
        receptor_cp=_atributo(receptor, "DomicilioFiscalReceptor"),
        metodo_pago=_atributo(raiz, "MetodoPago"),
        forma_pago=_atributo(raiz, "FormaPago"),
        relacionados=relacionados,
        descuento_centavos=_opcional_centavos(raiz, "Descuento", campo="Descuento"),
        retenciones_centavos=retenciones_centavos,
        traslados_locales_centavos=traslados_locales,
        retenciones_locales_centavos=retenciones_locales,
        conceptos=len(conceptos),
        suma_conceptos_centavos=_centavos_de(suma_conceptos),
        descuento_conceptos_centavos=_centavos_de(descuento_conceptos),
    )


# --------------------------------------------------------------------------- #
# Cuadres internos del comprobante (los usa la validación y la corrida)
# --------------------------------------------------------------------------- #


def total_esperado_centavos(parseado: CfdiParseado) -> int:
    """Total que exige el estándar a partir del desglose del propio comprobante.

    cfdv40.xsd, atributo Total: «la suma del subtotal, menos los descuentos aplicables, más las
    contribuciones recibidas (impuestos trasladados - federales y/o locales, ...) menos los impuestos
    retenidos federales y/o locales». Los locales son los totales del complemento implocal.
    """
    return (
        parseado.subtotal_centavos
        - parseado.descuento_centavos
        + parseado.impuestos_centavos
        - parseado.retenciones_centavos
        + parseado.traslados_locales_centavos
        - parseado.retenciones_locales_centavos
    )


def descuadre_de_conceptos(parseado: CfdiParseado) -> str | None:
    """Motivo por el que los conceptos no cuadran con el encabezado, o `None` si cuadran.

    cfdv40.xsd: SubTotal es «la suma de los importes de los conceptos» y el Descuento del comprobante
    «se debe registrar cuando existan conceptos con descuento» (es el total de esos descuentos).
    """
    if parseado.conceptos == 0:
        return "El comprobante no trae conceptos (cfdi:Conceptos/cfdi:Concepto)."
    motivos = []
    if parseado.suma_conceptos_centavos != parseado.subtotal_centavos:
        motivos.append(
            f"La suma de los importes de los {parseado.conceptos} concepto(s) es "
            f"{_pesos(parseado.suma_conceptos_centavos)} y el SubTotal declarado es "
            f"{_pesos(parseado.subtotal_centavos)} (diferencia de "
            f"{parseado.subtotal_centavos - parseado.suma_conceptos_centavos} centavos)."
        )
    if parseado.descuento_conceptos_centavos != parseado.descuento_centavos:
        motivos.append(
            f"Los descuentos de los conceptos suman {_pesos(parseado.descuento_conceptos_centavos)} y el "
            f"Descuento del comprobante es {_pesos(parseado.descuento_centavos)}."
        )
    return " ".join(motivos) or None


def _desglose_total(parseado: CfdiParseado) -> str:
    partes = [f"SubTotal {_pesos(parseado.subtotal_centavos)}"]
    for signo, etiqueta, centavos in (
        ("−", "descuento", parseado.descuento_centavos),
        ("+", "trasladados", parseado.impuestos_centavos),
        ("−", "retenidos", parseado.retenciones_centavos),
        ("+", "trasladados locales", parseado.traslados_locales_centavos),
        ("−", "retenidos locales", parseado.retenciones_locales_centavos),
    ):
        if centavos or etiqueta == "trasladados":
            partes.append(f"{signo} {etiqueta} {_pesos(centavos)}")
    return " ".join(partes)


def descuadre_de_totales(parseado: CfdiParseado) -> str | None:
    """Motivo por el que el Total no es el que dicta su desglose, o `None` si cuadra al centavo."""
    esperado = total_esperado_centavos(parseado)
    if esperado == parseado.total_centavos:
        return None
    return (
        f"{_desglose_total(parseado)} = {_pesos(esperado)}, pero el Total declarado es "
        f"{_pesos(parseado.total_centavos)} (diferencia de {parseado.total_centavos - esperado} centavos)."
    )


def descuadres_del_cfdi(parseado: CfdiParseado) -> list[str]:
    """Cuadres internos del comprobante (conceptos = SubTotal; desglose = Total). Vacía si cuadra."""
    return [m for m in (descuadre_de_conceptos(parseado), descuadre_de_totales(parseado)) if m]


# --------------------------------------------------------------------------- #
# Validación
# --------------------------------------------------------------------------- #


def _normalizar_texto(texto: str | None) -> str:
    """Mayúsculas y espacios colapsados: un nombre capturado con otro espaciado es el mismo receptor."""
    return " ".join((texto or "").upper().split())


def _pesos(centavos: int) -> str:
    """Formatea centavos como pesos para el detalle legible del hallazgo."""
    signo = "-" if centavos < 0 else ""
    entero, resto = divmod(abs(centavos), 100)
    return f"{signo}{entero:,}.{resto:02d}"


def _version_del_xml(xml_texto: str) -> str:
    """Versión declarada en el Comprobante; cadena vacía si el XML no se pudo leer."""
    try:
        return _atributo(_raiz(xml_texto), "Version")
    except ErrorParseoCfdi:
        return ""


def validar(
    parseado: CfdiParseado,
    *,
    xml_texto: str,
    rfc_receptor_esperado: str,
    rfcs_agencias_registradas: set[str],
    uuids_existentes: set[str],
    nombre_receptor_esperado: str | None = None,
    regimen_receptor_esperado: str | None = None,
    cp_receptor_esperado: str | None = None,
) -> list[ResultadoRegla]:
    """Evalúa TODAS las reglas fiscales y devuelve un resultado por cada una.

    No corta al primer fallo: el analista necesita ver el cuadro completo del
    CFDI en un solo paso, no descubrir un problema por reintento.

    Los RFC y el UUID se comparan sin distinguir mayúsculas (el SAT los emite en
    mayúsculas, pero un catálogo cargado a mano no siempre respeta eso).
    """
    resultados: list[ResultadoRegla] = []

    # El sello y el certificado viven en el XML crudo, no en el modelo parseado.
    try:
        raiz: ET.Element | None = _raiz(xml_texto)
        motivo_ilegible = ""
    except ErrorParseoCfdi as exc:
        raiz = None
        motivo_ilegible = str(exc)

    # --- ESTRUCTURA_CFDI40 -------------------------------------------------- #
    version = _version_del_xml(xml_texto)
    resultados.append(
        ResultadoRegla(
            regla="ESTRUCTURA_CFDI40",
            aprobada=version == VERSION_ESPERADA,
            detalle=(
                f"Version={VERSION_ESPERADA}."
                if version == VERSION_ESPERADA
                else f"Se esperaba Version='{VERSION_ESPERADA}' y se encontró "
                f"'{version or '(ausente)'}'. {motivo_ilegible}".strip()
            ),
        )
    )

    # --- TIPO_COMPROBANTE --------------------------------------------------- #
    # catCFDI.xsd, c_TipoDeComprobante = I, E, T, N, P. I y E se concilian (E contra las líneas NEGATIVAS);
    # P y T son válidos pero quedan NO_CONCILIABLE (no es un rechazo); N o una clave ajena se rechaza.
    tipo = parseado.tipo_comprobante.strip().upper()
    tipo_valido = tipo in TIPOS_CONCILIABLES | TIPOS_NO_CONCILIABLES
    resultados.append(
        ResultadoRegla(
            regla="TIPO_COMPROBANTE",
            aprobada=tipo_valido,
            detalle=(
                f"TipoDeComprobante={tipo}"
                + ("." if tipo in TIPOS_CONCILIABLES else ": válido, pero no ampara una comisión.")
                if tipo_valido
                else f"TipoDeComprobante='{tipo or '(ausente)'}': no es un comprobante de comisión "
                "(se concilian I y E; P y T se archivan como no conciliables)."
            ),
        )
    )
    no_aplica = tipo in TIPOS_NO_CONCILIABLES

    # --- UUID_PRESENTE ------------------------------------------------------ #
    uuid = parseado.uuid.strip()
    uuid_bien_formado = bool(RE_UUID.match(uuid))
    resultados.append(
        ResultadoRegla(
            regla="UUID_PRESENTE",
            aprobada=uuid_bien_formado,
            detalle=(
                f"UUID del timbre fiscal: {uuid}."
                if uuid_bien_formado
                else (
                    "El comprobante no trae UUID en 'tfd:TimbreFiscalDigital' (¿sin timbrar?)."
                    if not uuid
                    else f"El UUID '{uuid}' no cumple el formato 8-4-4-4-12 hexadecimal."
                )
            ),
        )
    )

    # --- UUID_NO_DUPLICADO -------------------------------------------------- #
    conocidos = {existente.strip().upper() for existente in uuids_existentes}
    duplicado = bool(uuid) and uuid.upper() in conocidos
    resultados.append(
        ResultadoRegla(
            regla="UUID_NO_DUPLICADO",
            aprobada=not duplicado,
            detalle=(
                f"El UUID '{uuid}' ya fue cargado antes: el CFDI está duplicado."
                if duplicado
                else "El UUID no había sido recibido antes."
            ),
        )
    )

    # --- RFC_EMISOR_VALIDO -------------------------------------------------- #
    rfc_emisor = parseado.rfc_emisor.strip()
    emisor_valido = bool(RE_RFC.match(rfc_emisor))
    resultados.append(
        ResultadoRegla(
            regla="RFC_EMISOR_VALIDO",
            aprobada=emisor_valido,
            detalle=(
                f"RFC del emisor: {rfc_emisor}."
                if emisor_valido
                else f"El RFC del emisor '{rfc_emisor or '(ausente)'}' no cumple el formato "
                "de persona moral (3 letras) ni física (4 letras) + AAMMDD + homoclave."
            ),
        )
    )

    # --- RECEPTOR_ESPERADO -------------------------------------------------- #
    # cfdv40.xsd, Receptor: Rfc, Nombre, RegimenFiscalReceptor y DomicilioFiscalReceptor (CP). En 4.0 los
    # cuatro identifican al receptor: «a nombre de otro receptor» es causa de no conciliar, con motivo.
    rfc_receptor = parseado.rfc_receptor.strip()
    esperado = {
        "Rfc": (rfc_receptor, rfc_receptor_esperado),
        "Nombre": (parseado.receptor_nombre, nombre_receptor_esperado),
        "RegimenFiscalReceptor": (parseado.receptor_regimen, regimen_receptor_esperado),
        "DomicilioFiscalReceptor": (parseado.receptor_cp, cp_receptor_esperado),
    }
    distintos = [
        f"{campo} '{encontrado or '(ausente)'}' en vez de '{debia}'"
        for campo, (encontrado, debia) in esperado.items()
        if debia is not None and _normalizar_texto(encontrado) != _normalizar_texto(debia)
    ]
    resultados.append(
        ResultadoRegla(
            regla="RECEPTOR_ESPERADO",
            aprobada=not distintos,
            detalle=(
                f"El comprobante está emitido a {rfc_receptor_esperado}."
                if not distintos
                else "El CFDI está a nombre de otro receptor: " + "; ".join(distintos) + "."
            ),
        )
    )

    # --- EMISOR_REGISTRADO -------------------------------------------------- #
    registradas = {rfc.strip().upper() for rfc in rfcs_agencias_registradas}
    registrado = bool(rfc_emisor) and rfc_emisor.upper() in registradas
    resultados.append(
        ResultadoRegla(
            regla="EMISOR_REGISTRADO",
            aprobada=registrado,
            detalle=(
                f"La agencia {rfc_emisor} está dada de alta y activa."
                if registrado
                else f"El emisor '{rfc_emisor or '(ausente)'}' no corresponde a ninguna agencia "
                "registrada en el padrón."
            ),
        )
    )

    # --- CONCEPTOS_CUADRAN -------------------------------------------------- #
    motivo_conceptos = descuadre_de_conceptos(parseado)
    resultados.append(
        ResultadoRegla(
            regla="CONCEPTOS_CUADRAN",
            aprobada=motivo_conceptos is None,
            detalle=motivo_conceptos or (
                f"Los {parseado.conceptos} concepto(s) suman el SubTotal "
                f"{_pesos(parseado.subtotal_centavos)}."
            ),
        )
    )

    # --- TOTALES_COHERENTES ------------------------------------------------- #
    motivo_totales = descuadre_de_totales(parseado)
    resultados.append(
        ResultadoRegla(
            regla="TOTALES_COHERENTES",
            aprobada=motivo_totales is None,
            detalle=motivo_totales or (
                f"{_desglose_total(parseado)} = Total {_pesos(parseado.total_centavos)}."
            ),
        )
    )

    # --- MONEDA_MXN --------------------------------------------------------- #
    moneda = parseado.moneda.strip().upper()
    resultados.append(
        ResultadoRegla(
            regla="MONEDA_MXN",
            aprobada=no_aplica or moneda == MONEDA_ESPERADA,
            detalle=(
                f"No aplica al tipo {tipo} (no ampara una comisión)."
                if no_aplica
                else "El comprobante está en pesos mexicanos."
                if moneda == MONEDA_ESPERADA
                else f"La moneda es '{moneda or '(ausente)'}' y las comisiones se liquidan "
                f"únicamente en {MONEDA_ESPERADA}."
            ),
        )
    )

    # --- IMPORTE_POSITIVO --------------------------------------------------- #
    positivo = parseado.total_centavos > 0
    resultados.append(
        ResultadoRegla(
            regla="IMPORTE_POSITIVO",
            aprobada=no_aplica or positivo,
            detalle=(
                f"No aplica al tipo {tipo} (no ampara una comisión)."
                if no_aplica
                else f"Total del comprobante: {_pesos(parseado.total_centavos)}."
                if positivo
                else f"El Total es {_pesos(parseado.total_centavos)} y debe ser mayor a cero."
            ),
        )
    )

    # --- SELLO_PRESENTE ----------------------------------------------------- #
    sello = _atributo(raiz, "Sello") if raiz is not None else ""
    certificado = _atributo(raiz, "Certificado") if raiz is not None else ""
    sellado = bool(sello) and bool(certificado)
    if sellado:
        detalle_sello = "El comprobante trae Sello y Certificado."
    elif raiz is None:
        detalle_sello = f"No se pudo leer el XML para revisar el sello. {motivo_ilegible}"
    else:
        faltantes = [
            nombre
            for nombre, valor in (("Sello", sello), ("Certificado", certificado))
            if not valor
        ]
        detalle_sello = f"El Comprobante no trae {' ni '.join(faltantes)}."
    resultados.append(
        ResultadoRegla(regla="SELLO_PRESENTE", aprobada=sellado, detalle=detalle_sello)
    )

    # --- CERTIFICADO_VIGENTE ------------------------------------------------ #
    # SIMULACIÓN: aquí sólo se comprueba la FORMA del número de certificado
    # (20 dígitos). La vigencia real —que el certificado exista, no esté revocado
    # y cubriera la fecha de emisión— sólo puede resolverla una consulta al SAT,
    # que este módulo deliberadamente no hace para no depender de la red.
    no_certificado = parseado.no_certificado.strip()
    forma_correcta = bool(RE_NO_CERTIFICADO.match(no_certificado))
    resultados.append(
        ResultadoRegla(
            regla="CERTIFICADO_VIGENTE",
            aprobada=forma_correcta,
            detalle=(
                f"NoCertificado {no_certificado} tiene los {DIGITOS_NO_CERTIFICADO} dígitos "
                "esperados. SIMULACIÓN: la vigencia real exige consultar al SAT; aquí sólo se "
                "verifica el formato."
                if forma_correcta
                else f"El NoCertificado '{no_certificado or '(ausente)'}' no tiene "
                f"{DIGITOS_NO_CERTIFICADO} dígitos. SIMULACIÓN: la vigencia real exige "
                "consultar al SAT; aquí sólo se verifica el formato."
            ),
        )
    )

    return resultados


def aprobado(resultados: list[ResultadoRegla]) -> bool:
    """True sólo si TODAS las reglas quedaron aprobadas.

    Una lista vacía devuelve False a propósito: "no se evaluó nada" no es
    "pasó la validación". Fallar abierto en un control fiscal es un hallazgo.
    """
    return bool(resultados) and all(resultado.aprobada for resultado in resultados)
