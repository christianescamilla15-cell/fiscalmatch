"""Cifras de control por corrida (puras): un periodo que cuadra y un caso que rompe CADA cuadre a propósito.

Los números del periodo base están sacados a mano de las filas de abajo (no del código); el caso que rompe
un cuadre cambia UNA cosa y exige que aparezcan exactamente esos descuadres. Si `cifras_de_control` dijera
«cuadra» siempre, estas pruebas fallarían. Los importes conciliados se cuentan en la MISMA base en los dos
lados (lo que se comparó de cada CFDI contra |comisión|) y con signo: la nota de crédito y su línea restan.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from app.domain.models import EstadoCfdi
from app.services.corridas import FilaCifras, ReporteCifras, cifras_de_control

E = EstadoCfdi
P = "2026-09-P1"
R1, R2, R3 = "AAA010101AA1", "BBB020202BB2", "CCC030303CC3"


def _fila(uuid: str, estado: EstadoCfdi, base: int, *, rfc: str = R1, reporte_id: int | None = None,
          diferencia: int = 0, conciliacion: bool = True, tipo: str = "I",
          aprobado: bool = True) -> FilaCifras:
    # Total = base + IVA: el cuadre NO debe usarlo (antes comparaba el Total contra la comisión).
    return FilaCifras(uuid=uuid, periodo=P, rfc_emisor=rfc, estado=estado, total_centavos=base * 116 // 100,
                      tiene_conciliacion=conciliacion, reporte_id=reporte_id, diferencia_centavos=diferencia,
                      tipo=tipo, monto_comparado_centavos=base, aprobado_fiscal=aprobado)


#   A   CONCILIADO exacto contra la línea 1                       base 1,000
#   B   CONCILIADO +50 contra la línea 2                          base 2,050  (comisión 2,000)
#   NC  CONCILIADO nota de crédito contra la línea 5 (negativa)   base   300  (comisión −300)
#   C   EN_EXCEPCION +500 contra la línea 3                       base 3,000  (comisión 2,500)
#   D   EN_EXCEPCION sin línea                                    base   400
#   F   CONCILIADO a mano sin línea                               base   700
#   R   RECHAZADO · T  NO_CONCILIABLE · X  CANCELADO · V  previo sin XML (RECIBIDO)
#   Líneas: 1 (1,000), 2 (2,000), 3 (2,500), 4 (1,200, sin factura), 5 (−300), 6 (0, en cero)
FILAS = [
    _fila("A", E.CONCILIADO, 1_000, reporte_id=1),
    _fila("B", E.CONCILIADO, 2_050, rfc=R2, reporte_id=2, diferencia=50),
    _fila("NC", E.CONCILIADO, 300, reporte_id=5, tipo="E"),
    _fila("C", E.EN_EXCEPCION, 3_000, rfc=R3, reporte_id=3, diferencia=500),
    _fila("D", E.EN_EXCEPCION, 400, rfc=R3),
    _fila("F", E.CONCILIADO, 700, rfc=R2),
    _fila("R", E.RECHAZADO, 999, conciliacion=False, aprobado=False),
    _fila("T", E.NO_CONCILIABLE, 0, conciliacion=False, tipo="T"),
    _fila("X", E.CANCELADO, 500, conciliacion=False),
    _fila("V", E.RECIBIDO, 800, conciliacion=False, aprobado=False),
]
REPORTES = [ReporteCifras(1, P, R1, 1_000), ReporteCifras(2, P, R2, 2_000), ReporteCifras(3, P, R3, 2_500),
            ReporteCifras(4, P, R1, 1_200), ReporteCifras(5, P, R1, -300), ReporteCifras(6, P, R2, 0)]
DECLARADO = [6_400]


def test_un_periodo_que_cuadra_da_sus_cifras_y_ningun_descuadre() -> None:
    cifras = cifras_de_control(FILAS, REPORTES, DECLARADO)

    assert cifras.descuadres == () and cifras.cuadra
    assert (cifras.cargados, cifras.rechazados, cifras.no_conciliables, cifras.cancelados,
            cifras.previos_sin_xml, cifras.recibidos) == (10, 1, 1, 1, 1, 6)
    assert (cifras.conciliados, cifras.excepciones, cifras.pendientes) == (4, 2, 0)
    assert (cifras.lineas, cifras.lineas_conciliadas, cifras.lineas_sin_factura, cifras.lineas_en_cero) == (
        6, 3, 2, 1)
    assert cifras.importe_conciliado_cfdi_centavos == 1_000 + 2_050 - 300 + 700
    assert cifras.conciliado_sin_reporte_centavos == 700
    assert cifras.diferencia_conciliada_centavos == 50
    assert cifras.importe_conciliado_reporte_centavos == 1_000 + 2_000 - 300
    assert cifras.importe_sin_factura_centavos == 2_500 + 1_200
    assert (cifras.total_reportado_centavos, cifras.total_declarado_centavos) == (6_400, 6_400)


def test_el_importe_conciliado_cuadra_contra_ambos_lados_en_la_misma_base() -> None:
    """Lado CFDI − conciliado sin línea − diferencias = lado reporte: 3,450 − 700 − 50 = 2,700."""
    c = cifras_de_control(FILAS, REPORTES, DECLARADO)
    assert (c.importe_conciliado_cfdi_centavos - c.conciliado_sin_reporte_centavos
            - c.diferencia_conciliada_centavos) == c.importe_conciliado_reporte_centavos == 2_700


def test_el_lado_reporte_cuadra_por_lineas_e_importes() -> None:
    """Revisión del 25-nov: líneas conciliadas + sin factura + en cero = líneas del periodo, y sus importes
    suman lo reportado."""
    c = cifras_de_control(FILAS, REPORTES, DECLARADO)
    assert c.lineas_conciliadas + c.lineas_sin_factura + c.lineas_en_cero == c.lineas
    importes = c.importe_conciliado_reporte_centavos + c.importe_sin_factura_centavos
    assert importes == c.total_reportado_centavos


def _cambia(fila: str, **cambios) -> list[FilaCifras]:
    return [replace(f, **cambios) if f.uuid == fila else f for f in FILAS]


CASOS_QUE_ROMPEN = {
    # K0/K1: un CONCILIADO que en realidad reprobó su validación (estado y validaciones se contradicen).
    "K0K1-conciliado-que-reprobo": (_cambia("A", aprobado_fiscal=False), REPORTES, DECLARADO),
    # K2: dictaminado sin su fila de conciliación.
    "K2-conciliado-sin-conciliacion": (_cambia("A", tiene_conciliacion=False), REPORTES, DECLARADO),
    # K3: la línea se corrigió DESPUÉS de conciliar: la diferencia guardada quedó vieja.
    "K3-diferencia-vieja": (FILAS, [ReporteCifras(1, P, R1, 990), *REPORTES[1:]], [6_390]),
    # K4: la misma línea la amparan dos comprobantes (pago doble).
    "K4-linea-amparada-dos-veces": (_cambia("B", rfc_emisor=R1, reporte_id=1, diferencia_centavos=1_050),
                                    REPORTES, DECLARADO),
    # K5: conciliado contra la línea de OTRO periodo.
    "K5-linea-de-otro-periodo": (_cambia("A", reporte_id=9), REPORTES, DECLARADO),
    # K5: un I contra una línea NEGATIVA (los signos nunca se cruzan); además esa línea ya es de la NC (K4).
    "K5K4-ingreso-contra-linea-negativa": (_cambia("A", reporte_id=5, diferencia_centavos=700), REPORTES,
                                         DECLARADO),
    # K6: una línea en cero «amparada» cae en dos cajones a la vez.
    "K5K6-linea-en-cero-amparada": (_cambia("F", reporte_id=6, diferencia_centavos=700), REPORTES, DECLARADO),
    # K7: las líneas no suman lo que declaró su carga.
    "K7-lineas-contra-lo-declarado": (FILAS, REPORTES, [6_000]),
    "K7-lineas-sin-carga": (FILAS, REPORTES, None),
    # K8: un CFDI conciliado (p. ej. validado con reglas viejas) no cuadra por dentro.
    "K8-cfdi-que-no-cuadra-por-dentro": (_cambia("A", descuadres_internos=("Total no cuadra.",)), REPORTES,
                                         DECLARADO),
}


@pytest.mark.parametrize("caso", sorted(CASOS_QUE_ROMPEN))
def test_cada_cuadre_detecta_el_caso_que_lo_rompe(caso: str) -> None:
    filas, reportes, declarado = CASOS_QUE_ROMPEN[caso]
    ajenos = [ReporteCifras(9, "2026-08-P2", R1, 1_000)] if caso.startswith("K5-linea-de-otro") else []
    codigos = caso.split("-")[0]
    esperados = [codigos[i:i + 2] for i in range(0, len(codigos), 2)]

    cifras = cifras_de_control(filas, reportes, declarado, reportes_ajenos=ajenos)

    assert [d.split(":")[0] for d in cifras.descuadres] == esperados
    assert cifras.cuadra is False
