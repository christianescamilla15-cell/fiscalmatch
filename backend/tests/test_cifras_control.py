"""Cifras de control por corrida (puras): un periodo que cuadra y un caso que rompe CADA cuadre a propósito.

Los números del periodo base están sacados a mano de las filas de abajo (no del código); el caso que rompe
un cuadre cambia UNA cosa y exige que aparezca exactamente ese descuadre. Si `cifras_de_control` dijera
«cuadra» siempre, estas pruebas fallarían.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from app.domain.models import EstadoCfdi
from app.services.corridas import FilaCifras, ReporteCifras, cifras_de_control

E = EstadoCfdi
P = "2026-09-P1"
R1, R2, R3 = "AAA010101AA1", "BBB020202BB2", "CCC030303CC3"


def _fila(uuid: str, estado: EstadoCfdi, total: int, *, rfc: str = R1, reporte_id: int | None = None,
          diferencia: int = 0, conciliacion: bool = True) -> FilaCifras:
    return FilaCifras(uuid=uuid, periodo=P, rfc_emisor=rfc, estado=estado, total_centavos=total,
                      tiene_conciliacion=conciliacion, reporte_id=reporte_id, diferencia_centavos=diferencia)


#   A  CONCILIADO exacto contra el reporte 1        1,000
#   B  CONCILIADO +50 contra el reporte 2            2,050  (comisión 2,000)
#   C  EN_EXCEPCION +500 contra el reporte 3         3,000  (comisión 2,500)
#   D  EN_EXCEPCION sin reporte                        400
#   E  RECHAZADO (no entra a la conciliación)          999
#   F  CONCILIADO a mano sin reporte                   700
FILAS = [
    _fila("A", E.CONCILIADO, 1_000, reporte_id=1),
    _fila("B", E.CONCILIADO, 2_050, rfc=R2, reporte_id=2, diferencia=50),
    _fila("C", E.EN_EXCEPCION, 3_000, rfc=R3, reporte_id=3, diferencia=500),
    _fila("D", E.EN_EXCEPCION, 400, rfc=R3),
    _fila("E", E.RECHAZADO, 999, conciliacion=False),
    _fila("F", E.CONCILIADO, 700, rfc=R2),
]
REPORTES = [ReporteCifras(1, P, R1, 1_000), ReporteCifras(2, P, R2, 2_000), ReporteCifras(3, P, R3, 2_500)]
DECLARADO = [5_500]


def test_un_periodo_que_cuadra_da_sus_cifras_y_ningun_descuadre() -> None:
    cifras = cifras_de_control(FILAS, REPORTES, DECLARADO)

    assert cifras.descuadres == () and cifras.cuadra
    assert (cifras.cargados, cifras.rechazados, cifras.recibidos) == (6, 1, 5)
    assert (cifras.conciliados, cifras.excepciones, cifras.pendientes) == (3, 2, 0)
    assert cifras.importe_recibido_centavos == 1_000 + 2_050 + 3_000 + 400 + 700
    assert cifras.importe_conciliado_cfdi_centavos == 1_000 + 2_050 + 700
    assert cifras.conciliado_sin_reporte_centavos == 700
    assert cifras.diferencia_conciliada_centavos == 50
    assert cifras.importe_conciliado_reporte_centavos == 1_000 + 2_000
    assert (cifras.total_reportado_centavos, cifras.total_declarado_centavos) == (5_500, 5_500)


def test_el_importe_conciliado_cuadra_contra_ambos_lados() -> None:
    """Lado CFDI − conciliado sin reporte − diferencias = lado reporte (1,000 + 2,050 + 700 − 700 − 50)."""
    c = cifras_de_control(FILAS, REPORTES, DECLARADO)
    assert (c.importe_conciliado_cfdi_centavos - c.conciliado_sin_reporte_centavos
            - c.diferencia_conciliada_centavos) == c.importe_conciliado_reporte_centavos == 3_000


def _cambia(fila: str, **cambios) -> list[FilaCifras]:
    return [replace(f, **cambios) if f.uuid == fila else f for f in FILAS]


CASOS_QUE_ROMPEN = {
    # K1: un CFDI que nunca recibió dictamen fiscal no cabe en ningún cajón.
    "K1-estado-fuera-del-ciclo": (FILAS + [_fila("G", E.RECIBIDO, 10, conciliacion=False)], REPORTES,
                                  DECLARADO),
    # K2: dictaminado sin su fila de conciliación.
    "K2-conciliado-sin-conciliacion": (_cambia("A", tiene_conciliacion=False), REPORTES, DECLARADO),
    # K3: el reporte se corrigió DESPUÉS de conciliar: la diferencia guardada quedó vieja.
    "K3-diferencia-vieja": (FILAS, [ReporteCifras(1, P, R1, 990), *REPORTES[1:]], [5_490]),
    # K4: el mismo reporte concilia dos comprobantes (pago doble).
    "K4-reporte-conciliado-dos-veces": (_cambia("B", rfc_emisor=R1, reporte_id=1, diferencia_centavos=1_050),
                                        REPORTES,
                                        DECLARADO),
    # K5: conciliado contra el reporte de OTRO periodo.
    "K5-reporte-de-otro-periodo": (_cambia("A", reporte_id=9), REPORTES, DECLARADO),
    # K7: las líneas no suman lo que declaró su carga.
    "K7-lineas-contra-lo-declarado": (FILAS, REPORTES, [5_000]),
    "K7-lineas-sin-carga": (FILAS, REPORTES, None),
    # K8: un CFDI conciliado (p. ej. validado con reglas viejas) no cuadra por dentro.
    "K8-cfdi-que-no-cuadra-por-dentro": (_cambia("A", descuadres_internos=("Total no cuadra.",)), REPORTES,
                                         DECLARADO),
}


@pytest.mark.parametrize("caso", sorted(CASOS_QUE_ROMPEN))
def test_cada_cuadre_detecta_el_caso_que_lo_rompe(caso: str) -> None:
    filas, reportes, declarado = CASOS_QUE_ROMPEN[caso]
    ajenos = [ReporteCifras(9, "2026-08-P2", R1, 1_000)] if caso.startswith("K5") else []

    cifras = cifras_de_control(filas, reportes, declarado, reportes_ajenos=ajenos)

    assert [d.split(":")[0] for d in cifras.descuadres] == [caso.split("-")[0]]
    assert cifras.cuadra is False
