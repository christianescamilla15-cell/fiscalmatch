"""La conciliación de una carpeta: con el lote de referencia tiene que decir lo mismo que el portal."""
from __future__ import annotations

import csv
import json
from decimal import Decimal
from pathlib import Path

import pytest
from golden import generar_lote as lote

from app.carpeta import (
    A_REVISION,
    CONCILIADA,
    ILEGIBLE,
    NO_APLICA,
    RECHAZADA,
    SIN_FACTURA,
    HojaInvalida,
    Receptor,
    leer_esperado,
    main,
    revisar,
)
from app.domain.models import EstadoCfdi

from apoyo import RFC_ALFA, RFC_BETA, RFC_RECEPTOR, xml_cfdi

LOTE = Path(__file__).parent / "golden" / "lote_2026_09"
EJEMPLO = Path(__file__).parents[2] / "ejemplo" / "esperado.csv"
COMO_SE_LLAMA = {EstadoCfdi.CONCILIADO: CONCILIADA, EstadoCfdi.EN_EXCEPCION: A_REVISION,
                 EstadoCfdi.RECHAZADO: RECHAZADA, EstadoCfdi.NO_CONCILIABLE: NO_APLICA}


UNA_VENTA = f"rfc,fecha,importe\n{RFC_ALFA},2026-09-02,10000\n"


def leer(ruta: Path) -> list[dict[str, str]]:
    with ruta.open(encoding="utf-8-sig", newline="") as archivo:
        return list(csv.DictReader(archivo))


@pytest.fixture
def caso(tmp_path):
    """Escribe facturas y la hoja, y devuelve lo que diría el comando."""
    def corre(facturas: dict[str, str], hoja: str, **opciones):
        for nombre, xml in facturas.items():
            ruta = tmp_path / "facturas" / nombre
            ruta.parent.mkdir(parents=True, exist_ok=True)
            ruta.write_text(xml, encoding="utf-8")
        (tmp_path / "esperado.csv").write_text(hoja, encoding="utf-8")
        ventas = leer_esperado(tmp_path / "esperado.csv", **opciones)
        return revisar(tmp_path / "facturas", ventas, Receptor(RFC_RECEPTOR), **opciones)
    return corre


def test_el_lote_de_referencia_da_lo_mismo_que_el_portal(tmp_path):
    """33 facturas con el resultado declarado a mano. Una está cancelada ante el SAT: eso aquí no se sabe."""
    salida = tmp_path / "resultado.csv"
    assert main([str(LOTE / "cfdis"), str(EJEMPLO), "--receptor", RFC_RECEPTOR,
                 "--cp", lote.CP_RECEPTOR, "--salida", str(salida)]) == 1
    obtenido = {r["uuid"]: (r["resultado"], r["regla"], r["diferencia"] or "0.00")
                for r in leer(salida) if r["uuid"]}
    esperado = {}
    for r in leer(LOTE / "esperado.csv"):
        cancelada = r["estado"] == "CANCELADO"
        esperado[r["uuid"]] = (CONCILIADA, "EXACTA", "0.00") if cancelada else (
            COMO_SE_LLAMA[EstadoCfdi(r["estado"])], r["regla"], r["diferencia"] or "0.00")
    assert len(obtenido) == 33
    assert obtenido == esperado


def test_la_hoja_de_ejemplo_es_la_de_los_reportes_del_lote():
    del_lote = []
    for reporte in sorted((LOTE / "reportes").glob("*.json")):
        dado = json.loads(reporte.read_text(encoding="utf-8"))
        del_lote += [(x["rfc_agencia"], dado["periodo"], x["comision_centavos"], x["clave"])
                     for x in dado["lineas"]]
    hoja = [(v.rfc_agencia, v.periodo, v.comision_centavos, v.clave) for v in leer_esperado(EJEMPLO)]
    assert hoja == del_lote


def test_dice_que_ventas_no_tienen_factura(caso):
    r = caso({"a.xml": xml_cfdi()}, UNA_VENTA + f"{RFC_BETA},2026-09-02,\"$5,000.50\"\n")
    assert [(x.resultado, x.rfc, x.importe, x.venta) for x in r] == [
        (SIN_FACTURA, RFC_BETA, Decimal("5000.50"), "renglón 2"),
        (CONCILIADA, RFC_ALFA, Decimal("10000.00"), "renglón 1"),
    ]


def test_dos_ventas_con_la_misma_clave_no_se_confunden(caso):
    r = caso({"a.xml": xml_cfdi()}, f"rfc,quincena,importe,clave\n{RFC_ALFA},2026-08-P1,700,V-1\n"
                                    f"{RFC_ALFA},2026-09-P1,10000,V-1\n{RFC_ALFA},2026-09-P1,900,V-2\n")
    assert [(x.resultado, x.venta) for x in r] == [
        (SIN_FACTURA, "V-1 (renglón 1)"), (SIN_FACTURA, "V-2"), (CONCILIADA, "V-1 (renglón 2)"),
    ]


def test_la_misma_factura_en_dos_archivos_se_cuenta_una_vez(caso):
    xml = xml_cfdi()
    r = caso({"enero/a.XML": xml, "z.xml": xml}, UNA_VENTA)
    assert [(x.resultado, x.archivo, x.regla) for x in r] == [
        (RECHAZADA, "z.xml", "UUID_NO_DUPLICADO"), (CONCILIADA, "enero/a.XML", "EXACTA"),
    ]


def test_un_archivo_que_no_es_factura_se_dice_y_no_detiene_lo_demas(caso):
    r = caso({"a.xml": xml_cfdi(), "b.xml": "<html/>", "c.xml": ""}, UNA_VENTA)
    assert [(x.resultado, x.archivo) for x in r] == [
        (ILEGIBLE, "b.xml"), (ILEGIBLE, "c.xml"), (CONCILIADA, "a.xml"),
    ]
    assert all(x.motivo for x in r)


def test_la_quincena_se_puede_soltar(caso):
    facturas = {"a.xml": xml_cfdi(fecha="2026-10-20T10:00:00")}
    assert [x.resultado for x in caso(facturas, UNA_VENTA)] == [A_REVISION, SIN_FACTURA]
    assert [x.resultado for x in caso(facturas, UNA_VENTA, por_quincena=False)] == [CONCILIADA]


def test_una_factura_no_puede_meter_una_formula_en_excel(tmp_path):
    carpeta = tmp_path / "f"
    carpeta.mkdir()
    (carpeta / "=1+1.xml").write_text(xml_cfdi(), encoding="utf-8")
    hoja = f"rfc,fecha,importe,clave\n{RFC_ALFA},2026-09-02,10000,-2+3\n"
    (tmp_path / "e.csv").write_text(hoja, encoding="utf-8")
    salida = tmp_path / "r.csv"
    assert main([str(carpeta), str(tmp_path / "e.csv"), "--receptor", RFC_RECEPTOR,
                 "--salida", str(salida)]) == 0
    assert [(r["archivo"], r["venta"]) for r in leer(salida)] == [("'=1+1.xml", "'-2+3")]


def test_la_hoja_puede_venir_de_excel_en_espanol(tmp_path):
    ruta = tmp_path / "e.csv"
    ruta.write_bytes(f"RFC;Quincena;Importe;Clave\n{RFC_ALFA.lower()};2026-09-P1;1,250.00;Cancún\n".encode("cp1252"))
    [venta] = leer_esperado(ruta)
    assert (venta.rfc_agencia, venta.periodo, venta.comision_centavos, venta.clave) == (
        RFC_ALFA, "2026-09-P1", 125_000, "Cancún")


@pytest.mark.parametrize(("hoja", "error"), [
    ("rfc,fecha\n", "falta la columna importe"),
    ("rfc,importe\n", "falta la columna fecha"),
    ("rfc,importe,fecha\n", "no trae ninguna venta"),
    ("rfc,importe,fecha\nA,1,03/09/2026\n", "renglón 1: «03/09/2026» no es una fecha"),
    ("rfc,importe,fecha\nA,\"1,5\",2026-09-03\n", "renglón 1: no se entiende"),
    ("rfc,importe,fecha\n,1,2026-09-03\n", "renglón 1: no se entiende"),
    ("rfc,importe,fecha\nA,1,2026-09-03,x\n", "renglón 1: no se entiende"),
])
def test_una_hoja_que_no_se_entiende_dice_el_renglon(tmp_path, hoja, error):
    (tmp_path / "e.csv").write_text(hoja, encoding="utf-8")
    with pytest.raises(HojaInvalida, match=error):
        leer_esperado(tmp_path / "e.csv")


def test_sin_nada_que_revisar_no_dice_que_todo_esta_bien(tmp_path, capsys):
    (tmp_path / "e.csv").write_text(f"rfc,fecha,importe\n{RFC_ALFA},2026-09-02,1\n", encoding="utf-8")
    vacia = tmp_path / "vacia"
    assert main([str(vacia), str(tmp_path / "e.csv"), "--receptor", RFC_RECEPTOR]) == 2
    vacia.mkdir()
    assert main([str(vacia), str(tmp_path / "e.csv"), "--receptor", RFC_RECEPTOR]) == 2
    assert "no hay ningún XML" in capsys.readouterr().err
