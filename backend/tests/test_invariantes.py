"""Invariantes ENTRE corridas: reprocesar nunca reduce lo ya conciliado y un reporte no concilia dos veces.

Lo que se escapó en otros sistemas pese a miles de pruebas por regla: cada corrida era correcta por sí sola,
pero la SEGUNDA (con reglas nuevas, o con un comprobante repetido) deshacía lo que la primera ya había
resuelto. Estas pruebas comparan el estado antes y después de volver a pasar por el motor.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import func, select

from app.domain.models import (
    Cfdi,
    Conciliacion,
    EstadoCfdi,
    MetodoMatch,
    ReporteVenta,
    ResultadoMatch,
)
from app.services.conciliacion import ReduceLoConciliado, conciliar_cfdi, resolver_manual

from apoyo import RFC_ALFA, cargar, nuevo_uuid, total_de, xml_cfdi

E = EstadoCfdi
TOL = {"tolerancia_centavos": 100, "tolerancia_porcentaje": 0.005}
ESTRICTA = {"tolerancia_centavos": 0, "tolerancia_porcentaje": 0}
PERIODO = "2026-09-P1"


def _cfdi(bd, escenario, *, total: int = 1_160_000, estado: EstadoCfdi = E.VALIDADO) -> Cfdi:
    cfdi = Cfdi(uuid=nuevo_uuid(), rfc_emisor=RFC_ALFA, rfc_receptor="FMA240101AB1",
                fecha_emision=date(2026, 9, 3), periodo=PERIODO, subtotal_centavos=1_000_000,
                impuestos_centavos=total - 1_000_000, total_centavos=total, xml_original="<cfdi/>",
                nombre_archivo="x.xml", estado=estado, agencia_id=escenario.agencia_alfa.id)
    bd.add(cfdi)
    bd.flush()
    return cfdi


def _reporte(bd, comision: int) -> ReporteVenta:
    reporte = ReporteVenta(periodo=PERIODO, rfc_agencia=RFC_ALFA, comision_centavos=comision)
    bd.add(reporte)
    bd.flush()
    return reporte


# --------------------------------------------------------------------------- #
# Re-conciliar no reduce lo conciliado
# --------------------------------------------------------------------------- #


def test_reconciliar_no_deshace_la_aceptacion_del_analista(bd, escenario) -> None:
    """Antes: el motor sobrescribía la aceptación manual, el CFDI volvía a la cola y se perdía quién lo
    aceptó y por qué (la evidencia de auditoría de la decisión)."""
    cfdi = _cfdi(bd, escenario)
    _reporte(bd, cfdi.total_centavos - 50_000)                       # fuera de tolerancia: PARCIAL
    conciliacion = conciliar_cfdi(bd, cfdi, **TOL)
    analista = escenario.usuarios["analista"].id
    resolver_manual(bd, conciliacion, usuario_id=analista, nota="ajuste autorizado", aceptar=True)

    otra = conciliar_cfdi(bd, cfdi, **TOL)

    assert cfdi.estado is E.CONCILIADO
    assert (otra.metodo, otra.resultado) == (MetodoMatch.MANUAL, ResultadoMatch.MATCH)
    assert (otra.resuelta_por_id, otra.nota_resolucion) == (analista, "ajuste autorizado")


def test_reconciliar_con_reglas_mas_estrictas_no_baja_un_conciliado(bd, escenario) -> None:
    """Antes: con la tolerancia en cero el CFDI conciliado (diferencia de $0.50) caía a EN_EXCEPCION."""
    cfdi = _cfdi(bd, escenario)
    _reporte(bd, cfdi.total_centavos - 50)
    conciliar_cfdi(bd, cfdi, **TOL)
    assert cfdi.estado is E.CONCILIADO
    foto = (cfdi.conciliacion.resultado, cfdi.conciliacion.diferencia_centavos, cfdi.conciliacion.metodo)

    with pytest.raises(ReduceLoConciliado, match=cfdi.uuid):
        conciliar_cfdi(bd, cfdi, **ESTRICTA)

    assert cfdi.estado is E.CONCILIADO
    c = cfdi.conciliacion
    assert (c.resultado, c.diferencia_centavos, c.metodo) == foto


# --------------------------------------------------------------------------- #
# Un reporte de venta concilia a lo más un comprobante en automático
# --------------------------------------------------------------------------- #


def test_dos_cfdis_del_mismo_importe_no_se_concilian_contra_el_mismo_reporte(cliente, bd, escenario) -> None:
    """Antes: la agencia volvía a emitir el comprobante con OTRO UUID (sin cancelar el primero) y ambos
    quedaban CONCILIADOS contra la misma comisión: se pagaba dos veces."""
    bd.add(ReporteVenta(periodo=PERIODO, rfc_agencia=RFC_ALFA, comision_centavos=total_de(1_000_000)))
    bd.commit()
    primero = cargar(cliente, escenario.como("alfa"), xml_cfdi(subtotal_centavos=1_000_000)).json()
    repetido = cargar(cliente, escenario.como("alfa"), xml_cfdi(subtotal_centavos=1_000_000)).json()

    assert primero["estado"] == "CONCILIADO"
    assert repetido["estado"] == "EN_EXCEPCION"
    assert repetido["conciliacion"]["regla"] == "REPORTE_YA_CONCILIADO"
    assert primero["uuid"] in repetido["conciliacion"]["motivo"]
    bd.expire_all()
    conciliados = select(func.count()).select_from(Cfdi).where(Cfdi.estado == E.CONCILIADO)
    assert bd.scalar(conciliados) == 1


def test_el_cfdi_que_ya_concilia_su_reporte_lo_conserva_al_reconciliar(bd, escenario) -> None:
    """Re-conciliar al dueño del reporte no lo confunde con «otro» que ya lo consumió."""
    cfdi = _cfdi(bd, escenario)
    _reporte(bd, cfdi.total_centavos)
    conciliar_cfdi(bd, cfdi, **TOL)

    otra = conciliar_cfdi(bd, cfdi, **TOL)

    assert cfdi.estado is E.CONCILIADO and otra.regla == "EXACTA"
    assert bd.scalar(select(func.count()).select_from(Conciliacion)) == 1
