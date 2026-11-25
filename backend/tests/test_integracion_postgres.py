"""Trampas que en SQLite pasan y en PostgreSQL no: concurrencia, llaves únicas, enums y `IN ()` vacío.

La capa que más defectos atrapa es la integración contra la base REAL: SQLite serializa toda escritura (dos
transacciones nunca se cruzan) y compara un ENUM como texto cualquiera. Las de concurrencia sólo corren en
PostgreSQL (en el CI son obligatorias); las de traducción del ORM corren en las dos bases.

Las de concurrencia son DETERMINISTAS: la primera transacción toma su candado y espera; la segunda arranca
cuando la primera ya escribió y antes de que confirme. Sin el `FOR UPDATE` la segunda no ve nada y cae en la
trampa; con él, espera y ve lo confirmado.
"""
from __future__ import annotations

import ast
import threading
import time
from collections.abc import Callable
from datetime import date

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.domain.models import (
    CargaReporteVenta,
    Cfdi,
    Conciliacion,
    CorridaConciliacion,
    EstadoCfdi,
    ReporteVenta,
)
from app.services.conciliacion import cancelar_por_id
from app.services.corridas import APLICADA, conciliar_periodo
from app.services.reportes import LineaReporte, ReporteDeclarado, cargar_reporte

from apoyo import RAIZ_REPO, RFC_ALFA, nuevo_uuid

E = EstadoCfdi
P = "2026-09-P1"
TOL = {"tolerancia_centavos": 100, "tolerancia_porcentaje": 0.005}
ESPERA = 0.6          # lo que la primera transacción retiene su candado antes de confirmar


def _en_paralelo(primera: Callable[[Session], object], segunda: Callable[[Session], object]) -> list:
    """Corre `primera` (escribe, avisa, espera y confirma) y `segunda` (arranca tras el aviso)."""
    escribio = threading.Event()
    resultados: list = [None, None]
    errores: list[BaseException] = []

    def _uno() -> None:
        with SessionLocal() as sesion:
            try:
                resultados[0] = primera(sesion)
                sesion.flush()
                escribio.set()
                time.sleep(ESPERA)
                sesion.commit()
            except BaseException as exc:  # noqa: BLE001 — se reporta en el hilo principal
                errores.append(exc)
                escribio.set()

    def _dos() -> None:
        escribio.wait(timeout=10)
        with SessionLocal() as sesion:
            try:
                resultados[1] = segunda(sesion)
                sesion.commit()
            except BaseException as exc:  # noqa: BLE001
                errores.append(exc)

    hilos = [threading.Thread(target=_uno), threading.Thread(target=_dos)]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join(timeout=30)
    assert errores == []
    return resultados


def _cfdi(bd, escenario, total: int = 1_160_000) -> int:
    cfdi = Cfdi(uuid=nuevo_uuid(), rfc_emisor=RFC_ALFA, rfc_receptor="FMA240101AB1",
                fecha_emision=date(2026, 9, 3), periodo=P, subtotal_centavos=1_000_000,
                impuestos_centavos=total - 1_000_000, total_centavos=total, xml_original="<cfdi/>",
                nombre_archivo="x.xml", estado=E.VALIDADO, agencia_id=escenario.agencia_alfa.id)
    bd.add(cfdi)
    bd.commit()
    return cfdi.id


def _contar(bd, consulta) -> int:
    bd.expire_all()
    return bd.scalar(consulta)


# --------------------------------------------------------------------------- #
# Concurrencia (sólo PostgreSQL)
# --------------------------------------------------------------------------- #


def test_una_cancelacion_simultanea_a_la_corrida_deja_el_rastro_completo(postgres, bd, escenario) -> None:
    """La corrida concilia y retiene sus candados; la cancelación llega en medio. Sin FOR UPDATE en la
    cancelación, ésta no veía la conciliación recién creada: el CFDI quedaba CANCELADO pero su conciliación
    seguía como MATCH (EXACTA), sin el rastro de la cancelación."""
    cfdi_id = _cfdi(bd, escenario)
    bd.add(ReporteVenta(periodo=P, rfc_agencia=RFC_ALFA, comision_centavos=1_000_000))
    bd.commit()

    def correr(sesion: Session) -> str:
        return conciliar_periodo(sesion, P, actor="analista", **TOL).estado

    def cancelar(sesion: Session) -> str:
        return cancelar_por_id(sesion, cfdi_id, motivo="acuse del SAT").estado.value

    assert _en_paralelo(correr, cancelar) == [APLICADA, "CANCELADO"]
    bd.expire_all()
    cfdi = bd.get(Cfdi, cfdi_id)
    assert (cfdi.estado, cfdi.conciliacion.regla) == (E.CANCELADO, "CANCELADO_SAT")


def test_dos_cargas_simultaneas_del_mismo_reporte_dejan_una_sola_carga(postgres, bd) -> None:
    reporte = ReporteDeclarado(periodo=P, referencia="RV", total_declarado_centavos=1_160_000,
                               lineas_declaradas=1, lineas=(LineaReporte(RFC_ALFA, 1_160_000, 3),))

    resultados = _en_paralelo(lambda s: cargar_reporte(s, reporte, actor="uno").carga.id,
                              lambda s: cargar_reporte(s, reporte, actor="dos").carga.id)

    assert resultados[0] == resultados[1]
    assert _contar(bd, select(func.count()).select_from(CargaReporteVenta)) == 1
    assert _contar(bd, select(func.count()).select_from(ReporteVenta)) == 1


def test_dos_corridas_simultaneas_del_periodo_se_serializan(postgres, bd, escenario) -> None:
    """Sin FOR UPDATE sobre los CFDIs, las dos insertaban la conciliación del mismo CFDI y la segunda
    reventaba con la llave única de conciliaciones.cfdi_id."""
    for _ in range(3):
        _cfdi(bd, escenario)

    def correr(sesion: Session) -> str:
        return conciliar_periodo(sesion, P, actor="analista", **TOL).estado

    assert _en_paralelo(correr, correr) == [APLICADA, APLICADA]
    assert _contar(bd, select(func.count()).select_from(Conciliacion)) == 3
    assert _contar(bd, select(func.count()).select_from(CorridaConciliacion)) == 2


# --------------------------------------------------------------------------- #
# Traducciones del ORM (en las dos bases)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("ruta", ["/api/cfdis?estado=en_excepcion", "/api/exportar.csv?estado=CONCILIADA",
                                  "/api/cfdis?resultado=match"])
def test_un_valor_de_enum_mal_escrito_se_rechaza_antes_de_llegar_a_la_base(cliente, escenario, ruta) -> None:
    """En PostgreSQL comparar un ENUM nativo con un texto que no es de su catálogo es un error de la base
    (500); en SQLite sólo no encuentra nada. La API debe responder 422 en ambas."""
    assert cliente.get(ruta, headers=escenario.como("analista")).status_code == 422


def test_un_in_vacio_no_consulta_y_no_falla(bd) -> None:
    assert bd.scalars(select(Cfdi).where(Cfdi.id.in_([]))).all() == []


def test_las_cifras_de_la_corrida_salen_de_la_base_como_enteros(bd, escenario) -> None:
    """`sum()` de un BIGINT en PostgreSQL devuelve NUMERIC (Decimal): mezclado con int y serializado a JSON
    rompe sólo allá. Las cifras se calculan en Python sobre enteros y se guardan como BIGINT."""
    _cfdi(bd, escenario)
    bd.add(ReporteVenta(periodo=P, rfc_agencia=RFC_ALFA, comision_centavos=1_000_000))
    bd.commit()
    corrida = conciliar_periodo(bd, P, actor="analista", **TOL)
    bd.commit()
    bd.expire_all()

    guardada = bd.get(CorridaConciliacion, corrida.id)
    importes = [guardada.importe_conciliado_cfdi_centavos, guardada.total_reportado_centavos,
                guardada.importe_conciliado_reporte_centavos, guardada.importe_sin_factura_centavos]
    assert all(type(importe) is int for importe in importes)
    assert importes == [1_000_000, 1_000_000, 1_000_000, 0]


def test_ninguna_consulta_usa_like_sin_escapar() -> None:
    """Invariante de arquitectura: un LIKE con «_» o «%» del usuario cambia de significado; si alguien agrega
    uno, debe pasar `autoescape=True` o `escape=`. Hoy el código no tiene ninguno."""
    sin_escapar = []
    for archivo in sorted((RAIZ_REPO / "backend" / "app").rglob("*.py")):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            if (isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute)
                    and nodo.func.attr in {"like", "ilike", "notlike", "notilike"}
                    and not {k.arg for k in nodo.keywords} & {"autoescape", "escape"}):
                sin_escapar.append(f"{archivo.relative_to(RAIZ_REPO)}:{nodo.lineno}")
    assert sin_escapar == []
