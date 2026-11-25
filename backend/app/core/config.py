"""Configuración central y su revisión por ambiente. Todo el dinero se maneja en CENTAVOS (enteros).

`FM_AMBIENTE` (desarrollo | pruebas | produccion) no cambia ninguna regla de negocio: sólo dice contra qué se
revisa la configuración antes de arrancar.

* produccion: la API se NIEGA a arrancar con un valor de desarrollo o de pruebas (la llave de firma de tokens
  del compose o del CI, una base local o una base de pruebas). Antes arrancaba con la llave por omisión y
  cualquiera podía firmar tokens (riesgo anotado en el RUNBOOK).
* pruebas: al revés, la base debe ser de pruebas (su nombre lleva «pruebas»): la suite BORRA las tablas y
  no debe poder apuntar, por una variable exportada, a la base de desarrollo.

`python -m app.core.config` lista adónde va cada cosa y sale con 1 si hay problemas. FiscalMatch no envía
correo ni tiene agendas: no hay destinatarios que revisar.
"""
from __future__ import annotations

import sys
from decimal import Decimal, InvalidOperation
from functools import lru_cache

from pydantic_settings import BaseSettings
from sqlalchemy.engine import make_url

AMBIENTES = ("desarrollo", "pruebas", "produccion")
#: BASE: SubTotal − Descuento del CFDI contra la comisión (por omisión). NETO: Total contra comisión neta.
BASES_DE_CONCILIACION = ("BASE", "NETO")

#: El portal de agencias corre en Vite durante el desarrollo (en compose llama por el mismo origen).
ORIGENES_CORS = ["http://localhost:5173", "http://127.0.0.1:5173"]

#: Llaves de firma que viven en el repositorio (valor por omisión, compose, pruebas y CI): son públicas.
LLAVES_CONOCIDAS = frozenset({
    "dev-secret-cambiar-en-produccion",
    "cambia-esta-llave-en-produccion",
    "solo-para-pruebas-no-es-un-secreto",
    "solo-para-ci-no-es-un-secreto",
})
LARGO_MINIMO_LLAVE = 32
HOSTS_LOCALES = frozenset({"localhost", "127.0.0.1", "::1"})


class Settings(BaseSettings):
    app_name: str = "FiscalMatch"
    ambiente: str = "desarrollo"
    database_url: str = "postgresql+psycopg://fiscalmatch:fiscalmatch@localhost:5432/fiscalmatch"
    jwt_secret: str = "dev-secret-cambiar-en-produccion"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 480

    # Receptor de las facturas de comisión: en CFDI 4.0 deben coincidir RFC, nombre, régimen y CP.
    rfc_receptor_esperado: str = "FMA240101AB1"
    nombre_receptor_esperado: str = "FISCALMATCH SA DE CV"
    regimen_receptor_esperado: str = "601"
    cp_receptor_esperado: str = "06600"

    # Tolerancia de conciliación
    tolerancia_centavos: int = 100          # ±1.00 MXN absoluto
    tolerancia_porcentaje: float = 0.005    # ±0.5 %

    # Base de comparación (ADR 0006) y tasa del IVA esperado sobre esa base.
    base_conciliacion: str = "BASE"
    tasa_iva: str = "0.16"

    # Reglas de negocio detrás de bandera, APAGADAS por omisión.
    #: Veta la relación si el comprobante no es PUE con forma de pago definida (PPD o forma 99).
    regla_veto_metodo_pago: bool = False

    model_config = {"env_file": ".env", "env_prefix": "FM_", "extra": "ignore"}


@lru_cache
def get_settings() -> Settings:
    return Settings()


class ConfiguracionInsegura(RuntimeError):
    """La configuración no corresponde a su ambiente: la API no arranca."""


def _base(config: Settings) -> tuple[str, str, str]:
    """(motor, host, nombre de la base) de la URL, sin la contraseña."""
    url = make_url(config.database_url)
    return url.get_backend_name(), url.host or "", url.database or ""


def destinos(config: Settings) -> list[tuple[str, str]]:
    """Qué → adónde va, para leerlo antes de arrancar. Nunca imprime contraseñas ni la llave."""
    motor, host, base = _base(config)
    llave = config.jwt_secret
    estado_llave = ("valor PÚBLICO del repositorio" if llave in LLAVES_CONOCIDAS
                    else f"corta ({len(llave)} caracteres)" if len(llave) < LARGO_MINIMO_LLAVE
                    else "definida (no se muestra)")
    return [
        ("Ambiente", config.ambiente),
        ("Base de datos", f"{motor} · host {host or '(archivo local)'} · base {base}"),
        ("Firma de tokens", f"{config.jwt_algorithm} · llave {estado_llave}"),
        ("Orígenes CORS", ", ".join(ORIGENES_CORS)),
        ("Receptor esperado", f"{config.rfc_receptor_esperado} · {config.nombre_receptor_esperado} · "
                              f"régimen {config.regimen_receptor_esperado} · "
                              f"CP {config.cp_receptor_esperado}"),
        ("Tolerancias", f"{config.tolerancia_centavos} centavos · {config.tolerancia_porcentaje}"),
        ("Base de conciliación", f"{config.base_conciliacion} · IVA esperado {config.tasa_iva}"),
        ("Banderas", "veto por método de pago "
                     + ("ENCENDIDA" if config.regla_veto_metodo_pago else "apagada")),
        ("Correo y agendas", "no tiene: FiscalMatch no envía correo ni corre tareas programadas"),
    ]


def revisar_configuracion(config: Settings) -> list[str]:
    """Problemas de la configuración para SU ambiente; vacía si está bien."""
    if config.ambiente not in AMBIENTES:
        return [f"FM_AMBIENTE='{config.ambiente}' no es uno de {', '.join(AMBIENTES)}."]
    motor, host, base = _base(config)
    problemas = []
    if config.base_conciliacion not in BASES_DE_CONCILIACION:
        problemas.append(f"FM_BASE_CONCILIACION='{config.base_conciliacion}' no es BASE ni NETO.")
    try:
        tasa = Decimal(config.tasa_iva)
        if not Decimal(0) <= tasa < Decimal(1):
            problemas.append(f"FM_TASA_IVA={config.tasa_iva} debe estar entre 0 y 1.")
    except InvalidOperation:
        problemas.append(f"FM_TASA_IVA='{config.tasa_iva}' no es un número decimal.")
    if config.ambiente == "produccion":
        if config.jwt_secret in LLAVES_CONOCIDAS:
            problemas.append("FM_JWT_SECRET es un valor público del repositorio: cualquiera podría "
                             "firmar tokens.")
        elif len(config.jwt_secret) < LARGO_MINIMO_LLAVE:
            problemas.append(f"FM_JWT_SECRET mide {len(config.jwt_secret)} caracteres; se exigen "
                             f"{LARGO_MINIMO_LLAVE} o más.")
        if motor != "postgresql":
            problemas.append(f"La base de producción es {motor}; se espera PostgreSQL.")
        if host in HOSTS_LOCALES:
            problemas.append(f"La base de producción apunta a {host}: es la de una máquina de desarrollo.")
        if "prueba" in base.lower():
            problemas.append(f"La base de producción se llama '{base}': es una base de pruebas.")
    if config.ambiente == "pruebas" and "prueba" not in base.lower():
        problemas.append(f"La suite de pruebas BORRA las tablas y apunta a la base '{base}': su nombre debe "
                         "llevar «pruebas» (p. ej. fiscalmatch_pruebas).")
    return problemas


def exigir_configuracion(config: Settings) -> None:
    """En producción y en pruebas, cualquier problema detiene el arranque; en desarrollo sólo se informa
    (con `python -m app.core.config`)."""
    problemas = revisar_configuracion(config)
    if problemas and config.ambiente in ("produccion", "pruebas"):
        raise ConfiguracionInsegura(" ".join(problemas))


def main() -> int:  # pragma: no cover - envoltorio de consola
    config = get_settings()
    for que, adonde in destinos(config):
        print(f"{que:<24} {adonde}")
    problemas = revisar_configuracion(config)
    for problema in problemas:
        print(f"PROBLEMA · {problema}")
    return 1 if problemas else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
