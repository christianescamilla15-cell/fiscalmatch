"""Paridad contra un oráculo independiente (N08b): el lote golden 2026-09 de punta a punta, POR REGLA.

El lote (`golden/lote_2026_09/`) son 33 CFDIs sintéticos (variantes reales del CFDI 4.0, notas de crédito,
complementos de pago y traslados, un empate, una cancelación…), el reporte de venta de cada periodo con su
encabezado (líneas positivas, negativas y en cero) y lo que el oráculo espera, escrito por el guion de
`golden/generar_lote.py`, que lo contrasta con su propia lectura de las reglas (no reutiliza `app.services`).

La prueba hace lo que haría la operación real: el analista carga los reportes por la API, cada agencia sube
sus XML, el analista corre la conciliación de cada periodo, registra las cancelaciones ante el SAT, vuelve a
correr y exporta el corte. Se compara:

* la DECISIÓN de cada CFDI (estado, resultado, diferencia y la regla que lo decidió o las reglas fiscales
  que reprobó) por multiconjunto con llave UUID, más las cifras control del lote;
* la coincidencia POR REGLA: cada una de las 13 reglas fiscales y cada regla de decisión («coincide en N
  de M»);
* las cifras de control que registra cada corrida contra las que calculó el oráculo.

El listón son los CONTROLES NEGATIVOS: un esperado alterado, un reporte alterado, un oráculo por regla
alterado y un reporte que no cuadra deben producir exactamente lo sembrado. Si el comparador dijera «todo
igual» siempre, estas pruebas fallarían.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.core.seguridad import crear_token
from app.domain.models import Agencia, CargaReporteVenta, ReporteVenta, Rol, Usuario

from apoyo import cargar
from paridad import (
    COLUMNAS,
    Diferencias,
    cifras_control,
    coincidencia_por_decision,
    coincidencia_por_regla_fiscal,
    comparar,
    leer_csv,
    tabla,
)

GOLDEN = Path(__file__).resolve().parent / "golden"
LOTE = GOLDEN / "lote_2026_09"
CONTROL_NEGATIVO = LOTE / "control_negativo"
CAMPOS_CORRIDA = ("cargados", "rechazados", "no_conciliables", "cancelados", "recibidos", "conciliados",
                  "excepciones", "pendientes", "lineas", "lineas_conciliadas", "lineas_sin_factura",
                  "lineas_en_cero", "importe_conciliado_cfdi_centavos", "importe_conciliado_reporte_centavos",
                  "total_reportado_centavos", "total_declarado_centavos", "cuadra")


def _leer(ruta: Path) -> str:
    return ruta.read_text(encoding="utf-8")


def _golden() -> dict:
    return json.loads(_leer(LOTE / "cifras_control.json"))


def _cifras_golden() -> dict:
    cifras = _golden()
    for llave in ("definicion_hash", "reglas_fiscales", "corridas", "con_veto_metodo_pago"):
        cifras.pop(llave)
    return cifras


def _reglas(ruta: Path) -> dict[tuple[str, str], bool]:
    with ruta.open(encoding="utf-8") as archivo:
        return {(f["uuid"], f["regla"]): f["aprobada"] == "true" for f in csv.DictReader(archivo)}


def _sembrar(bd) -> dict[str, dict[str, str]]:
    """Agencias, un usuario por agencia y un analista. Devuelve los encabezados por RFC y del analista."""
    encabezados: dict[str, dict[str, str]] = {}
    with (LOTE / "agencias.csv").open(encoding="utf-8") as archivo:
        for fila in csv.DictReader(archivo):
            agencia = Agencia(rfc=fila["rfc"], razon_social=fila["razon_social"])
            bd.add(agencia)
            bd.flush()
            usuario = Usuario(email=f"{fila['clave'].lower()}@golden.dev", nombre=fila["razon_social"],
                              rol=Rol.AGENCIA, agencia_id=agencia.id, password_hash="sin-acceso")
            bd.add(usuario)
            bd.flush()
            token = crear_token(usuario.id, usuario.rol, agencia.id)
            encabezados[fila["rfc"]] = {"Authorization": f"Bearer {token}"}
    analista = Usuario(email="analista@golden.dev", nombre="Analista", rol=Rol.ANALISTA,
                       password_hash="sin-acceso")
    bd.add(analista)
    bd.commit()
    encabezados["analista"] = {"Authorization": f"Bearer {crear_token(analista.id, analista.rol, None)}"}
    return encabezados


def _reportes(reemplazo: Path | None = None) -> list[Path]:
    """Los reportes del lote; `reemplazo` sustituye al de su mismo periodo (control negativo)."""
    rutas = sorted((LOTE / "reportes").glob("*.json"))
    if reemplazo is None:
        return rutas
    periodo = json.loads(_leer(reemplazo))["periodo"]
    return [reemplazo if json.loads(_leer(r))["periodo"] == periodo else r for r in rutas]


def _cargar_reportes(cliente, encabezados, rutas: list[Path]) -> list[int]:
    return [cliente.post("/api/reportes-venta", json=json.loads(_leer(r)), headers=encabezados["analista"])
            .status_code for r in rutas]


def _subir_lote(cliente, encabezados, *, inverso: bool = False) -> dict[str, int]:
    """Cada agencia sube sus propios XML; devuelve el código HTTP por archivo."""
    xmls = sorted((LOTE / "cfdis").glob("*.xml"), reverse=inverso)
    assert len(xmls) == 33
    codigos = {}
    for xml in xmls:
        rfc = xml.stem.split("-", 1)[1]
        codigos[xml.stem] = cargar(cliente, encabezados[rfc], _leer(xml), nombre=xml.name).status_code
    return codigos


def _conciliar_periodos(cliente, encabezados) -> dict[str, dict]:
    corridas = {}
    for periodo in sorted(_golden()["corridas"]):
        respuesta = cliente.post(f"/api/periodos/{periodo}/conciliar", headers=encabezados["analista"])
        assert respuesta.status_code == 200, respuesta.text
        corridas[periodo] = respuesta.json()
    return corridas


def _exportar(cliente, encabezados) -> list[tuple[str, ...]]:
    respuesta = cliente.get("/api/exportar.csv", headers=encabezados["analista"])
    assert respuesta.status_code == 200
    return leer_csv(respuesta.text)


def _reglas_del_sistema(cliente, encabezados) -> dict[tuple[str, str], bool]:
    """(uuid, regla) → ¿aprobó?, leído del detalle de cada CFDI como lo vería el analista."""
    lista = cliente.get("/api/cfdis?limit=500", headers=encabezados["analista"]).json()
    obtenido = {}
    for cfdi in lista:
        detalle = cliente.get(f"/api/cfdis/{cfdi['id']}", headers=encabezados["analista"]).json()
        obtenido |= {(detalle["uuid"], v["regla"]): v["aprobada"] for v in detalle["validaciones"]}
    return obtenido


def _codigos_esperados() -> dict[str, int]:
    estado = {f[0]: f[6] for f in ESPERADO}
    with (LOTE / "guion.csv").open(encoding="utf-8") as archivo:
        return {f"{f['clave']}-{f['agencia']}": 422 if estado[f["uuid"]] == "RECHAZADO" else 201
                for f in csv.DictReader(archivo)}


def _cancelar(cliente, encabezados) -> None:
    """Las cancelaciones ante el SAT del lote, registradas por el analista después de la primera corrida."""
    cfdis = cliente.get("/api/cfdis?limit=500", headers=encabezados["analista"]).json()
    lista = {c["uuid"]: c["id"] for c in cfdis}
    with (LOTE / "cancelaciones.csv").open(encoding="utf-8") as archivo:
        for fila in csv.DictReader(archivo):
            respuesta = cliente.post(f"/api/cfdis/{lista[fila['uuid']]}/cancelar",
                                     json={"motivo": fila["motivo"]}, headers=encabezados["analista"])
            assert respuesta.status_code == 200, respuesta.text


def _correr(cliente, bd, *, reemplazo: Path | None = None, inverso: bool = False,
            reportes_primero: bool = True) -> tuple[dict, list[tuple[str, ...]], dict]:
    """Corre el lote completo. Devuelve (encabezados, filas exportadas, corridas por periodo)."""
    encabezados = _sembrar(bd)
    if reportes_primero:
        assert set(_cargar_reportes(cliente, encabezados, _reportes(reemplazo))) == {201}
    assert _subir_lote(cliente, encabezados, inverso=inverso) == _codigos_esperados()
    if not reportes_primero:
        assert set(_cargar_reportes(cliente, encabezados, _reportes(reemplazo))) == {201}
    _conciliar_periodos(cliente, encabezados)
    _cancelar(cliente, encabezados)
    corridas = _conciliar_periodos(cliente, encabezados)
    return encabezados, _exportar(cliente, encabezados), corridas


ESPERADO = leer_csv(_leer(LOTE / "esperado.csv"))
REGLAS_ESPERADAS = _reglas(LOTE / "esperado_reglas.csv")


# --------------------------------------------------------------------------- #
# El oráculo es coherente consigo mismo y con su guion
# --------------------------------------------------------------------------- #


def test_el_golden_esta_al_dia_con_su_guion() -> None:
    """Nadie editó a mano un archivo del lote: regenerarlo desde el guion da lo mismo, byte a byte."""
    spec = importlib.util.spec_from_file_location("generar_lote", GOLDEN / "generar_lote.py")
    generador = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = generador          # dataclasses resuelve anotaciones por módulo
    spec.loader.exec_module(generador)

    archivos = generador.construir()

    versionados = sorted(p.relative_to(LOTE).as_posix() for p in LOTE.rglob("*") if p.is_file())
    assert versionados == sorted(archivos)
    for ruta, contenido in archivos.items():
        assert _leer(LOTE / ruta) == contenido, f"{ruta} no corresponde al guion"


def test_las_cifras_control_cuadran_con_las_filas_del_golden() -> None:
    assert len(ESPERADO) == 33 and len(REGLAS_ESPERADAS) == 33 * 13
    assert cifras_control(ESPERADO) == _cifras_golden()


# --------------------------------------------------------------------------- #
# Paridad del sistema contra el golden
# --------------------------------------------------------------------------- #


def test_paridad_del_lote_contra_el_golden(cliente, bd) -> None:
    _, obtenido, _ = _correr(cliente, bd)

    assert comparar(ESPERADO, obtenido) == Diferencias()
    assert cifras_control(obtenido) == _cifras_golden()


def test_la_coincidencia_es_completa_en_cada_regla_fiscal_y_de_decision(cliente, bd) -> None:
    encabezados, obtenido, _ = _correr(cliente, bd)

    por_regla = coincidencia_por_regla_fiscal(REGLAS_ESPERADAS, _reglas_del_sistema(cliente, encabezados))
    por_decision = coincidencia_por_decision(ESPERADO, obtenido)

    incompletas = [c for c in (*por_regla.values(), *por_decision.values()) if c.coinciden != c.total]
    assert incompletas == [], tabla(por_regla) + "\n" + tabla(por_decision)
    assert len(por_regla) == 13 and all(c.total == 33 for c in por_regla.values())
    assert {r: c.total for r, c in por_decision.items()} == _cifras_golden()["por_regla"]


def test_cada_corrida_registra_las_cifras_de_control_del_oraculo(cliente, bd) -> None:
    _, _, corridas = _correr(cliente, bd)

    for periodo, esperadas in _golden()["corridas"].items():
        obtenidas = {campo: corridas[periodo][campo] for campo in CAMPOS_CORRIDA}
        assert obtenidas == {campo: esperadas[campo] for campo in CAMPOS_CORRIDA}, periodo
        assert corridas[periodo]["descuadres"] == [] and corridas[periodo]["estado"] == "APLICADA"
        assert len(corridas[periodo]["reducciones_legitimas"]) == esperadas["reducciones_legitimas"]


def test_el_reporte_que_llega_despues_de_los_cfdis_da_el_mismo_resultado(cliente, bd) -> None:
    """Sin reporte todo queda NO_MATCH; al llegar el reporte, la corrida del periodo los concilia."""
    _, obtenido, corridas = _correr(cliente, bd, reportes_primero=False)

    assert comparar(ESPERADO, obtenido) == Diferencias()
    assert all(c["cuadra"] for c in corridas.values())


def test_el_orden_de_carga_no_cambia_el_resultado(cliente, bd) -> None:
    """Revisión del 25-nov: la misma corrida con el lote en orden inverso da EXACTAMENTE el mismo resultado,
    incluido el par de duplicados G01/G25 (antes el primero que llegaba se quedaba con la línea)."""
    _, obtenido, _ = _correr(cliente, bd, inverso=True)

    assert comparar(ESPERADO, obtenido) == Diferencias()
    assert cifras_control(obtenido) == _cifras_golden()


def test_con_la_bandera_de_metodo_de_pago_solo_cambia_lo_que_el_oraculo_dice(cliente, bd,
                                                                             monkeypatch) -> None:
    """Bandera APAGADA por omisión: encendida, el oráculo dice qué filas cambian (el PPD) y cómo; nada más."""
    monkeypatch.setattr(get_settings(), "regla_veto_metodo_pago", True)
    cambios = _golden()["con_veto_metodo_pago"]
    esperado = [leer_csv(",".join(COLUMNAS) + "\n" + ",".join(cambios[f[0]][c] for c in COLUMNAS))[0]
                if f[0] in cambios else f for f in ESPERADO]

    _, obtenido, _ = _correr(cliente, bd)

    assert comparar(esperado, obtenido) == Diferencias()
    por_decision = coincidencia_por_decision(ESPERADO, obtenido)
    assert str(por_decision["EXACTA"]).startswith(f"EXACTA: coincide en {7 - len(cambios)} de 7")


def test_reenviar_el_lote_completo_es_idempotente(cliente, bd) -> None:
    encabezados, primero, _ = _correr(cliente, bd)

    segundo_envio = _subir_lote(cliente, encabezados, inverso=True)
    reportes_otra_vez = _cargar_reportes(cliente, encabezados, _reportes())

    assert set(segundo_envio.values()) == {409}
    assert set(reportes_otra_vez) == {200}
    lineas = sum(json.loads(_leer(r))["lineas_declaradas"] for r in _reportes())
    assert (bd.query(CargaReporteVenta).count(), bd.query(ReporteVenta).count()) == (len(_reportes()), lineas)
    assert comparar(primero, _exportar(cliente, encabezados)) == Diferencias()
    assert comparar(ESPERADO, primero) == Diferencias()


# --------------------------------------------------------------------------- #
# Controles negativos: lo alterado a propósito DEBE detectarse, y nada más
# --------------------------------------------------------------------------- #

SEMBRADO = json.loads(_leer(CONTROL_NEGATIVO / "alteraciones.json"))


def test_control_negativo_un_golden_alterado_se_detecta(cliente, bd) -> None:
    alterado = leer_csv(_leer(CONTROL_NEGATIVO / "esperado_alterado.csv"))
    _, obtenido, _ = _correr(cliente, bd)

    diferencias = comparar(alterado, obtenido)

    assert diferencias.distintas == SEMBRADO["distintas"]
    assert diferencias.sobrantes == SEMBRADO["sobrantes"]
    assert diferencias.faltantes == SEMBRADO["faltantes"]
    assert cifras_control(alterado) != cifras_control(obtenido)


def test_control_negativo_un_reporte_de_venta_alterado_se_detecta(cliente, bd) -> None:
    sembrado = SEMBRADO["reporte_alterado"]
    reemplazo = CONTROL_NEGATIVO / f"reporte_{sembrado['periodo']}_alterado.json"

    _, obtenido, _ = _correr(cliente, bd, reemplazo=reemplazo)

    assert comparar(ESPERADO, obtenido) == Diferencias(distintas={sembrado["uuid"]: sembrado["campos"]})
    assert cifras_control(obtenido)["suma_diferencia"] != _cifras_golden()["suma_diferencia"]
    por_decision = coincidencia_por_decision(ESPERADO, obtenido)
    assert str(por_decision["EN_TOLERANCIA"]).startswith("EN_TOLERANCIA: coincide en 3 de 4")


def test_control_negativo_un_oraculo_por_regla_alterado_se_detecta_en_esa_regla(cliente, bd) -> None:
    sembrado = SEMBRADO["regla_alterada"]
    encabezados, _, _ = _correr(cliente, bd)

    por_regla = coincidencia_por_regla_fiscal(_reglas(CONTROL_NEGATIVO / "esperado_reglas_alterado.csv"),
                                              _reglas_del_sistema(cliente, encabezados))

    incompletas = {r: (c.coinciden, c.total, c.distintas) for r, c in por_regla.items()
                   if c.coinciden != c.total}
    assert incompletas == {sembrado["regla"]: (len(ESPERADO) - 1, len(ESPERADO), (sembrado["uuid"],))}


def test_control_negativo_un_reporte_que_no_cuadra_se_rechaza_completo(cliente, bd) -> None:
    encabezados = _sembrar(bd)
    descuadrado = json.loads(_leer(CONTROL_NEGATIVO / "reporte_descuadrado.json"))

    respuesta = cliente.post("/api/reportes-venta", json=descuadrado, headers=encabezados["analista"])

    assert respuesta.status_code == 422
    assert f"diferencia de {SEMBRADO['reporte_descuadrado']['descuadre_centavos']}" in (
        respuesta.json()["detail"]["descuadres"][0])
    assert bd.query(ReporteVenta).count() == 0 and bd.query(CargaReporteVenta).count() == 0


# --------------------------------------------------------------------------- #
# El comparador mismo
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("orden", ["igual", "inverso"])
def test_el_comparador_es_por_multiconjunto_y_no_posicional(orden: str) -> None:
    obtenido = ESPERADO if orden == "igual" else list(reversed(ESPERADO))
    assert comparar(ESPERADO, obtenido) == Diferencias()
    duplicado = obtenido + [obtenido[0]]
    assert comparar(ESPERADO, duplicado) == Diferencias(sobrantes=[obtenido[0][0]])


def test_el_comparador_normaliza_separador_de_miles_bom_y_mayusculas() -> None:
    fila = dict(zip(COLUMNAS, ESPERADO[3], strict=True))
    con_miles = f"{Decimal(fila['total']):,.2f}"
    assert "," in con_miles
    exportado = ("﻿" + ",".join(COLUMNAS) + "\n"
                 + f"{fila['uuid'].lower()},{fila['rfc_emisor']},{fila['periodo']},\"{con_miles}\","
                   f"{fila['resultado']},{fila['diferencia']},{fila['estado']},{fila['regla']}\n")
    assert leer_csv(exportado) == [ESPERADO[3]]
