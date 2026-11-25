"""Migraciones de la primera versión a la última, contra PostgreSQL REAL (sólo tienen sentido ahí).

FiscalMatch no usa una herramienta de migraciones: la API corre `create_all` al arrancar (crea tablas
nuevas, NO altera las existentes) y cada cambio a una tabla existente trae su bloque SQL en RUNBOOK.md,
«Cambiar de versión». La trampa que esto deja abierta es que el código y la base se separen en silencio.
Aquí se cierra:

1. Se parte del esquema del 19-nov-2026 (`tests/esquemas/esquema_2026_11_19.sql`) con datos.
2. Se aplican, en orden y TAL CUAL, los bloques SQL del RUNBOOK (si el RUNBOOK miente, esto falla).
3. Se corre `create_all`, como al arrancar.
4. El resultado debe ser idéntico al esquema que el código crea desde cero, y los datos deben seguir ahí.

Todo ocurre dentro de una transacción que se deshace al final: no deja nada en la base de pruebas.
"""
from __future__ import annotations

import re
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Connection, Engine, inspect

from app.core.esquema import diferencias_de_esquema
from app.domain.models import Base

from apoyo import RAIZ_REPO

ESQUEMA_19NOV = Path(__file__).resolve().parent / "esquemas" / "esquema_2026_11_19.sql"
_BLOQUE_SQL = re.compile(r"<<'SQL'\n(.*?)\n\s*SQL\n", re.S)


def migraciones_del_runbook() -> list[str]:
    """Los bloques SQL de RUNBOOK.md, en orden, sin BEGIN/COMMIT (la prueba ya va en una transacción)."""
    texto = (RAIZ_REPO / "RUNBOOK.md").read_text(encoding="utf-8")
    bloques = []
    for crudo in _BLOQUE_SQL.findall(texto):
        lineas = [linea for linea in textwrap.dedent(crudo).splitlines()
                  if linea.strip().upper() not in ("BEGIN;", "COMMIT;")]
        bloques.append("\n".join(lineas))
    return bloques


@pytest.fixture
def transaccion(postgres: Engine) -> Iterator[Connection]:
    with postgres.connect() as conexion:
        trans = conexion.begin()
        try:
            yield conexion
        finally:
            trans.rollback()


def _en(conexion: Connection, esquema: str) -> None:
    conexion.exec_driver_sql(f"CREATE SCHEMA {esquema}")
    conexion.exec_driver_sql(f"SET LOCAL search_path TO {esquema}")


def _foto(conexion: Connection, esquema: str) -> dict:
    """Tablas → columnas (tipo, nulos, valor por omisión), índices, únicos y llaves foráneas."""
    inspector = inspect(conexion)

    def _sin_esquema(texto: str | None) -> str | None:
        return None if texto is None else texto.replace(f'"{esquema}".', "").replace(f"{esquema}.", "")

    foto = {}
    for tabla in sorted(inspector.get_table_names(schema=esquema)):
        foto[tabla] = {
            "columnas": {c["name"]: (str(c["type"]), c["nullable"], _sin_esquema(c.get("default")))
                         for c in inspector.get_columns(tabla, schema=esquema)},
            "indices": sorted((i["name"], tuple(i["column_names"]), i["unique"])
                              for i in inspector.get_indexes(tabla, schema=esquema)),
            "unicos": sorted((u["name"], tuple(u["column_names"]))
                             for u in inspector.get_unique_constraints(tabla, schema=esquema)),
            "foraneas": sorted(
                (tuple(f["constrained_columns"]), f["referred_table"], tuple(f["referred_columns"]))
                for f in inspector.get_foreign_keys(tabla, schema=esquema)
            ),
        }
    return foto


def _datos_de_la_version_anterior(conexion: Connection) -> None:
    conexion.exec_driver_sql(
        "INSERT INTO agencias (id, rfc, razon_social, activa, creada_en) "
        "VALUES (1, 'AAA010101AA1', 'AGENCIA DE PRUEBA', true, now())")
    conexion.exec_driver_sql(
        "INSERT INTO cfdis (id, uuid, rfc_emisor, rfc_receptor, fecha_emision, periodo, subtotal_centavos, "
        "impuestos_centavos, total_centavos, moneda, xml_original, nombre_archivo, estado, agencia_id, "
        "cargado_en) VALUES (1, 'a1b2c3d4-0000-4000-8000-000000000001', 'AAA010101AA1', 'FMA240101AB1', "
        "'2026-09-03', '2026-09-P1', 1000000, 160000, 1160000, 'MXN', '<cfdi/>', 'a.xml', 'CONCILIADO', 1, "
        "now())")
    conexion.exec_driver_sql(
        "INSERT INTO conciliaciones (id, cfdi_id, resultado, diferencia_centavos, motivo, metodo, "
        "conciliada_en) VALUES (1, 1, 'MATCH', 0, 'exacto', 'AUTOMATICO', now())")


def test_el_runbook_trae_las_migraciones_en_orden() -> None:
    bloques = migraciones_del_runbook()
    assert len(bloques) >= 2
    assert "BIGINT" in bloques[0] and "regla" in bloques[1]


def test_de_la_primera_version_a_la_ultima_por_las_migraciones_del_runbook(transaccion) -> None:
    conexion = transaccion
    _en(conexion, "esquema_fresco")
    Base.metadata.create_all(conexion)

    _en(conexion, "esquema_migrado")
    conexion.exec_driver_sql(ESQUEMA_19NOV.read_text(encoding="utf-8"))
    _datos_de_la_version_anterior(conexion)
    for bloque in migraciones_del_runbook():
        conexion.exec_driver_sql(bloque)
    Base.metadata.create_all(conexion)                                  # lo que hace la API al arrancar

    assert _foto(conexion, "esquema_migrado") == _foto(conexion, "esquema_fresco")
    assert diferencias_de_esquema(conexion, esquema="esquema_migrado") == []
    # Los datos sobrevivieron: UUID normalizado, regla vacía (anterior a la regla) y cabe un importe > INT32.
    fila = conexion.exec_driver_sql("SELECT c.uuid, k.regla FROM cfdis c JOIN conciliaciones k ON "
                                    "k.cfdi_id = c.id").one()
    assert tuple(fila) == ("A1B2C3D4-0000-4000-8000-000000000001", "")
    conexion.exec_driver_sql("UPDATE cfdis SET total_centavos = 3000000001 WHERE id = 1")


def test_una_base_sin_su_migracion_se_detecta_antes_de_atender(transaccion) -> None:
    """Sin la migración del 25-nov la API arrancaba y respondía 500 al tocar una columna nueva."""
    conexion = transaccion
    _en(conexion, "esquema_viejo")
    conexion.exec_driver_sql(ESQUEMA_19NOV.read_text(encoding="utf-8"))
    sin_migrar = diferencias_de_esquema(conexion, esquema="esquema_viejo")

    conexion.exec_driver_sql(migraciones_del_runbook()[0])
    a_medias = diferencias_de_esquema(conexion, esquema="esquema_viejo")

    assert "falta la columna conciliaciones.regla" in sin_migrar
    assert "cfdis.total_centavos es INTEGER y el código espera BIGINT" in sin_migrar
    assert "falta la columna conciliaciones.regla" in a_medias
    assert "falta la columna reportes_venta.clave" in a_medias
    assert "al tipo estadocfdi le faltan los valores NO_CONCILIABLE, CANCELADO" in a_medias
    assert not any("BIGINT" in d for d in a_medias)


def test_un_enum_nativo_sin_sus_valores_nuevos_se_detecta(transaccion) -> None:
    """`create_all` no hace `ALTER TYPE ... ADD VALUE`: con todo migrado MENOS los valores nuevos del ENUM, la
    API arrancaba y fallaba al guardar el primer CANCELADO. Ahora se detecta antes de atender."""
    conexion = transaccion
    _en(conexion, "esquema_sin_enum")
    conexion.exec_driver_sql(ESQUEMA_19NOV.read_text(encoding="utf-8"))
    for bloque in migraciones_del_runbook():
        sin_alter_type = [linea for linea in bloque.splitlines() if "ALTER TYPE" not in linea]
        conexion.exec_driver_sql("\n".join(sin_alter_type))
    Base.metadata.create_all(conexion)

    assert diferencias_de_esquema(conexion, esquema="esquema_sin_enum") == [
        "al tipo estadocfdi le faltan los valores NO_CONCILIABLE, CANCELADO"]


def test_la_api_no_arranca_con_un_esquema_desactualizado(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import app.main as principal

    monkeypatch.setattr(principal, "diferencias_de_esquema", lambda _c: ["falta la columna x.y"])
    with pytest.raises(principal.EsquemaDesactualizado, match="RUNBOOK"), TestClient(principal.app):
        pass
