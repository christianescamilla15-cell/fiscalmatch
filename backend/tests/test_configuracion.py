"""Configuración por ambiente: un valor de prueba no llega a producción, ni uno de producción a las pruebas.

Razón (RUNBOOK, «Riesgos conocidos», 20-nov-2026): la API arrancaba con la llave de firma por omisión y
cualquiera podía firmar tokens. Y la suite BORRA las tablas de la base a la que apunta: con una variable mal
exportada podía borrar la de desarrollo. FiscalMatch no envía correo ni tiene agendas: no hay destinatarios
por ambiente que revisar.
"""
from __future__ import annotations

import re

import pytest
import yaml

from app.core.config import (
    LLAVES_CONOCIDAS,
    ConfiguracionInsegura,
    Settings,
    destinos,
    exigir_configuracion,
    get_settings,
    revisar_configuracion,
)

from apoyo import RAIZ_REPO

LLAVE_FUERTE = "k" * 48
PRODUCCION = {"ambiente": "produccion", "jwt_secret": LLAVE_FUERTE,
              "database_url": "postgresql+psycopg://fm:clave@bd-interna:5432/fiscalmatch"}


def _config(**cambios) -> Settings:
    return Settings(**{**PRODUCCION, **cambios})


def _llaves_del_repositorio() -> set[str]:
    """Los FM_JWT_SECRET que aparecen en docker-compose.yml y en los workflows del CI."""
    compose = yaml.safe_load((RAIZ_REPO / "docker-compose.yml").read_text(encoding="utf-8"))
    llaves = {s["environment"]["FM_JWT_SECRET"] for s in compose["services"].values()
              if "FM_JWT_SECRET" in s.get("environment", {})}
    for flujo in (RAIZ_REPO / ".github" / "workflows").glob("*.yml"):
        llaves |= set(re.findall(r"FM_JWT_SECRET=([^\s\\]+)", flujo.read_text(encoding="utf-8")))
    return llaves


def test_una_configuracion_de_produccion_bien_hecha_no_tiene_problemas() -> None:
    assert revisar_configuracion(_config()) == []
    exigir_configuracion(_config())


@pytest.mark.parametrize("llave", sorted(LLAVES_CONOCIDAS))
def test_en_produccion_una_llave_del_repositorio_detiene_el_arranque(llave: str) -> None:
    with pytest.raises(ConfiguracionInsegura, match="valor público"):
        exigir_configuracion(_config(jwt_secret=llave))


def test_las_llaves_que_viven_en_el_compose_y_el_ci_son_conocidas_como_de_prueba() -> None:
    """Si alguien agrega otra llave de prueba al compose o al CI sin listarla, aquí se entera."""
    llaves = _llaves_del_repositorio()
    assert llaves, "no se encontró ninguna FM_JWT_SECRET: la prueba no estaría midiendo nada"
    assert llaves <= LLAVES_CONOCIDAS


@pytest.mark.parametrize(
    ("cambio", "fragmento"),
    [
        ({"jwt_secret": "corta"}, "5 caracteres"),
        ({"database_url": "postgresql+psycopg://fm:clave@localhost:5432/fiscalmatch"}, "localhost"),
        ({"database_url": "postgresql+psycopg://fm:clave@bd-interna:5432/fiscalmatch_pruebas"}, "pruebas"),
        ({"database_url": "sqlite+pysqlite:///fiscalmatch.db"}, "sqlite"),
        ({"ambiente": "prod"}, "no es uno de"),
    ],
    ids=["llave-corta", "base-local", "base-de-pruebas", "sqlite", "ambiente-desconocido"],
)
def test_un_valor_de_prueba_o_de_desarrollo_no_pasa_en_produccion(cambio: dict, fragmento: str) -> None:
    problemas = revisar_configuracion(_config(**cambio))
    assert problemas and fragmento in " ".join(problemas)


def test_al_reves_la_suite_no_corre_contra_una_base_que_no_es_de_pruebas() -> None:
    config = Settings(ambiente="pruebas",
                      database_url="postgresql+psycopg://fiscalmatch:fiscalmatch@localhost:5432/fiscalmatch")
    with pytest.raises(ConfiguracionInsegura, match="BORRA las tablas"):
        exigir_configuracion(config)


def test_la_suite_corre_con_una_configuracion_de_pruebas_valida() -> None:
    config = get_settings()
    assert config.ambiente == "pruebas" and revisar_configuracion(config) == []


def test_en_desarrollo_se_informa_pero_no_se_detiene() -> None:
    exigir_configuracion(Settings(ambiente="desarrollo"))


def test_la_lista_de_destinos_dice_adonde_va_cada_cosa_sin_secretos() -> None:
    config = _config(database_url="postgresql+psycopg://fm:contraseña-secreta@bd-interna:5432/fiscalmatch")
    lista = dict(destinos(config))

    assert lista["Base de datos"] == "postgresql · host bd-interna · base fiscalmatch"
    assert lista["Firma de tokens"].endswith("definida (no se muestra)")
    assert "no envía correo" in lista["Correo y agendas"]
    texto = repr(lista)
    assert "contraseña-secreta" not in texto and LLAVE_FUERTE not in texto


def test_la_api_no_arranca_en_produccion_con_la_llave_por_omision(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    configuracion = get_settings()
    monkeypatch.setattr(configuracion, "ambiente", "produccion")
    with pytest.raises(ConfiguracionInsegura), TestClient(app):
        pass
