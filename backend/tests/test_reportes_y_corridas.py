"""Reporte de venta (cuadre e idempotencia) y corrida por periodo (cifras de control e invariantes).

    reporte ─cuadra con su encabezado?─▶ se guarda (una vez: la huella lo hace idempotente)
    corrida del periodo ─▶ re-concilia ─▶ ¿reduciría lo conciliado? ─sí─▶ DETENIDA, sin aplicar nada
                                                                     └no─▶ APLICADA + cifras de control
"""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.domain.models import (
    CargaReporteVenta,
    Cfdi,
    Conciliacion,
    CorridaConciliacion,
    EstadoCfdi,
    MetodoMatch,
    ReporteVenta,
)
from app.services.conciliacion import (
    CandidatoReporte,
    CfdiEnCorrida,
    ReglasConciliacion,
    planear_corrida,
    resolver_manual,
)
from app.services.corridas import APLICADA, DETENIDA, cifras_del_periodo, conciliar_periodo
from app.services.reportes import (
    LineaReporte,
    ReporteDeclarado,
    ReporteDescuadrado,
    ReporteEnConflicto,
    cargar_reporte,
)

from apoyo import RFC_ALFA, RFC_BETA, cargar, xml_cfdi

E = EstadoCfdi
P = "2026-09-P1"
TOL = {"tolerancia_centavos": 100, "tolerancia_porcentaje": 0.005}
ESTRICTA = {"tolerancia_centavos": 0, "tolerancia_porcentaje": 0}
SUB_ALFA, SUB_BETA = 1_000_000, 500_000


def _reporte(*lineas: tuple[str, int], periodo: str = P, total: int | None = None, n: int | None = None,
             referencia: str = "RV-1") -> ReporteDeclarado:
    return ReporteDeclarado(
        periodo=periodo, referencia=referencia,
        total_declarado_centavos=sum(c for _, c in lineas) if total is None else total,
        lineas_declaradas=len(lineas) if n is None else n,
        lineas=tuple(LineaReporte(rfc, comision, 1) for rfc, comision in lineas),
    )


def _conteo(bd, modelo) -> int:
    bd.expire_all()
    return bd.scalar(select(func.count()).select_from(modelo))


# --------------------------------------------------------------------------- #
# Carga del reporte de venta
# --------------------------------------------------------------------------- #


def test_un_reporte_que_cuadra_se_guarda_con_su_encabezado(bd) -> None:
    resultado = cargar_reporte(bd, _reporte((RFC_ALFA, 1_160_000), (RFC_BETA, 580_000)), actor="analista")
    bd.commit()

    assert resultado.nueva
    assert (resultado.carga.total_declarado_centavos, resultado.carga.lineas_declaradas) == (1_740_000, 2)
    assert _conteo(bd, ReporteVenta) == 2 and len(resultado.carga.huella) == 64


@pytest.mark.parametrize(
    ("reporte", "fragmento"),
    [
        (_reporte((RFC_ALFA, 1_160_000), (RFC_BETA, 580_000), total=1_740_001), "suman 1740000"),
        (_reporte((RFC_ALFA, 1_160_000), n=2), "Llegaron 1 línea(s)"),          # archivo truncado
        (ReporteDeclarado(periodo=P, total_declarado_centavos=2, lineas_declaradas=2,
                          lineas=(LineaReporte(RFC_ALFA, 1, clave="L1"),
                                  LineaReporte(RFC_BETA, 1, clave="L1"))),
         "repetida"),
        (_reporte((RFC_ALFA, 1_160_000), periodo="2026-13-P1"), "AAAA-MM-P1"),
    ],
    ids=["suma-distinta-del-total", "lineas-faltantes", "clave-repetida",
         "periodo-malformado"],
)
def test_un_reporte_que_no_cuadra_se_rechaza_completo(bd, reporte, fragmento) -> None:
    with pytest.raises(ReporteDescuadrado) as error:
        cargar_reporte(bd, reporte, actor="analista")

    assert any(fragmento in d for d in error.value.descuadres), error.value.descuadres
    bd.rollback()
    assert (_conteo(bd, ReporteVenta), _conteo(bd, CargaReporteVenta)) == (0, 0)


def test_una_agencia_puede_tener_comision_devolucion_negativa_y_linea_en_cero(bd) -> None:
    """Revisión del 25-nov: la nota de crédito (E) ampara las líneas NEGATIVAS (devoluciones o ajustes); una
    agencia puede tener varias líneas en el periodo, cada una con su clave. Antes se rechazaba el reporte
    («Agencia con más de una línea», «Comisión negativa»)."""
    reporte = ReporteDeclarado(
        periodo=P, referencia="RV-NC", total_declarado_centavos=1_000_000 - 50_000, lineas_declaradas=3,
        lineas=(LineaReporte(RFC_ALFA, 1_000_000, clave="V-1"), LineaReporte(RFC_ALFA, -50_000, clave="D-1"),
                LineaReporte(RFC_ALFA, 0)),
    )

    resultado = cargar_reporte(bd, reporte, actor="analista")
    bd.commit()

    assert resultado.nueva
    lineas = {r.clave: r.comision_centavos for r in bd.scalars(select(ReporteVenta))}
    assert lineas == {"V-1": 1_000_000, "D-1": -50_000, f"{RFC_ALFA}#3": 0}


def test_recargar_el_mismo_reporte_no_duplica_nada(bd) -> None:
    primero = cargar_reporte(bd, _reporte((RFC_ALFA, 1_160_000), (RFC_BETA, 580_000)), actor="analista")
    bd.commit()
    # Mismo contenido con otro nombre de archivo y las líneas en otro orden: es el mismo reporte.
    otra_vez = cargar_reporte(bd, _reporte((RFC_BETA, 580_000), (RFC_ALFA, 1_160_000), referencia="copia"),
                              actor="otro")
    bd.commit()

    assert otra_vez.nueva is False and otra_vez.carga.id == primero.carga.id
    assert (_conteo(bd, ReporteVenta), _conteo(bd, CargaReporteVenta)) == (2, 1)


def test_un_reporte_que_contradice_lo_cargado_se_rechaza_sin_tocar_nada(bd) -> None:
    cargar_reporte(bd, _reporte((RFC_ALFA, 1_160_000)), actor="analista")
    bd.commit()

    with pytest.raises(ReporteEnConflicto, match=RFC_ALFA):
        cargar_reporte(bd, _reporte((RFC_ALFA, 1_100_000), (RFC_BETA, 580_000), referencia="RV-2"),
                       actor="analista")

    bd.rollback()
    assert (_conteo(bd, ReporteVenta), _conteo(bd, CargaReporteVenta)) == (1, 1)


def test_dos_reportes_complementarios_del_periodo_cuadran_contra_lo_que_declararon(bd) -> None:
    cargar_reporte(bd, _reporte((RFC_ALFA, 1_160_000)), actor="analista")
    cargar_reporte(bd, _reporte((RFC_BETA, 580_000), referencia="RV-2"), actor="analista")
    bd.commit()

    cifras = cifras_del_periodo(bd, P)

    assert (cifras.total_reportado_centavos, cifras.total_declarado_centavos) == (1_740_000, 1_740_000)
    assert cifras.cuadra


# --------------------------------------------------------------------------- #
# Corrida por periodo
# --------------------------------------------------------------------------- #


def _cargar_cfdis(cliente, escenario, **variante) -> dict[str, dict]:
    """Alfa y Beta suben un CFDI cada una ANTES de que exista el reporte, y Alfa uno rechazado. La carga ya
    no concilia: quedan VALIDADOS (pendientes de la corrida del periodo)."""
    alfa = cargar(cliente, escenario.como("alfa"), xml_cfdi(rfc_emisor=RFC_ALFA, subtotal_centavos=SUB_ALFA,
                                                           **variante))
    beta = cargar(cliente, escenario.como("beta"), xml_cfdi(rfc_emisor=RFC_BETA, subtotal_centavos=SUB_BETA))
    rechazado = cargar(cliente, escenario.como("alfa"), xml_cfdi(rfc_emisor=RFC_ALFA, moneda="USD"))
    assert [r.status_code for r in (alfa, beta, rechazado)] == [201, 201, 422]
    return {"alfa": alfa.json(), "beta": beta.json()}


def _estado(bd, uuid: str) -> tuple:
    bd.expire_all()
    cfdi = bd.scalars(select(Cfdi).where(Cfdi.uuid == uuid)).one()
    c = cfdi.conciliacion
    return cfdi.estado, c.resultado, c.regla, c.diferencia_centavos, c.metodo, c.resuelta_por_id


def test_la_corrida_concilia_lo_que_esperaba_su_reporte_y_sus_cifras_cuadran(cliente, bd, escenario) -> None:
    cfdis = _cargar_cfdis(cliente, escenario)
    assert {(c["estado"], c["resultado"]) for c in cfdis.values()} == {("VALIDADO", None)}
    desviacion_beta = 50_000                                             # $500.00 fuera de tolerancia
    cargar_reporte(bd, _reporte((RFC_ALFA, SUB_ALFA),
                                (RFC_BETA, SUB_BETA - desviacion_beta)), actor="analista")

    corrida = conciliar_periodo(bd, P, actor="analista@prueba.dev", **TOL)
    bd.commit()

    assert corrida.estado == APLICADA and corrida.cuadra, corrida.descuadres
    assert _estado(bd, cfdis["alfa"]["uuid"])[:3] == (E.CONCILIADO, "MATCH", "EXACTA")
    assert _estado(bd, cfdis["beta"]["uuid"])[:4] == (E.EN_EXCEPCION, "PARCIAL", "FUERA_DE_TOLERANCIA",
                                                      desviacion_beta)
    # Cifras de control escritas a mano a partir del escenario.
    assert (corrida.cargados, corrida.rechazados, corrida.recibidos) == (3, 1, 2)
    assert (corrida.conciliados, corrida.excepciones, corrida.pendientes) == (1, 1, 0)
    importes = (corrida.importe_conciliado_cfdi_centavos, corrida.importe_conciliado_reporte_centavos)
    assert importes == (SUB_ALFA, SUB_ALFA)
    assert corrida.total_reportado_centavos == corrida.total_declarado_centavos == (
        SUB_ALFA + SUB_BETA - desviacion_beta)


def test_una_regla_nueva_que_impide_amparar_detiene_la_corrida_y_no_suelta_resultados(cliente, bd,
                                                                                       escenario) -> None:
    """INV6: con la regla de método de pago encendida, el PPD ya conciliado no puede amparar su línea: la
    corrida queda DETENIDA, lo dice y no cambia nada (una tolerancia más estricta, en cambio, lo conserva)."""
    cfdis = _cargar_cfdis(cliente, escenario, metodo_pago="PPD", forma_pago="99")
    cargar_reporte(bd, _reporte((RFC_ALFA, SUB_ALFA - 50)), actor="analista")
    conciliar_periodo(bd, P, actor="analista", **TOL)
    bd.commit()
    antes = _estado(bd, cfdis["alfa"]["uuid"])
    assert antes[:3] == (E.CONCILIADO, "MATCH", "EN_TOLERANCIA")

    conservada = conciliar_periodo(bd, P, actor="analista", **ESTRICTA)
    detenida = conciliar_periodo(bd, P, actor="analista",
                                 reglas=ReglasConciliacion(**TOL, veto_metodo_pago=True))
    bd.commit()

    assert conservada.estado == APLICADA and conservada.conciliados == 1
    assert detenida.estado == DETENIDA
    assert cfdis["alfa"]["uuid"] in detenida.detalle and "PPD" in detenida.detalle
    assert _estado(bd, cfdis["alfa"]["uuid"]) == antes
    assert detenida.conciliados == 1                                    # las cifras del periodo como estaba


def test_reprocesar_el_periodo_sin_cambios_da_las_mismas_cifras_y_no_duplica(cliente, bd, escenario) -> None:
    cfdis = _cargar_cfdis(cliente, escenario)
    cargar_reporte(bd, _reporte((RFC_ALFA, SUB_ALFA), (RFC_BETA, SUB_BETA)), actor="a")
    primera = conciliar_periodo(bd, P, actor="analista", **TOL)
    bd.commit()
    foto = {uuid: _estado(bd, c["uuid"]) for uuid, c in cfdis.items()}

    segunda = conciliar_periodo(bd, P, actor="analista", **TOL)
    bd.commit()

    campos = ("cargados", "recibidos", "conciliados", "excepciones", "pendientes",
              "importe_conciliado_cfdi_centavos", "importe_conciliado_reporte_centavos",
              "total_reportado_centavos", "cuadra", "descuadres")
    assert [getattr(segunda, c) for c in campos] == [getattr(primera, c) for c in campos]
    assert {uuid: _estado(bd, c["uuid"]) for uuid, c in cfdis.items()} == foto
    assert _conteo(bd, Conciliacion) == 2 and _conteo(bd, CorridaConciliacion) == 2


def test_la_corrida_conserva_las_aceptaciones_manuales(cliente, bd, escenario) -> None:
    cfdis = _cargar_cfdis(cliente, escenario)
    cargar_reporte(bd, _reporte((RFC_BETA, SUB_BETA - 50_000)), actor="a")
    conciliar_periodo(bd, P, actor="analista", **TOL)
    conciliacion = bd.scalars(select(Cfdi).where(Cfdi.uuid == cfdis["beta"]["uuid"])).one().conciliacion
    resolver_manual(bd, conciliacion, usuario_id=escenario.usuarios["analista"].id, nota="autorizado",
                    aceptar=True)
    bd.commit()

    corrida = conciliar_periodo(bd, P, actor="analista", **ESTRICTA)
    bd.commit()

    assert corrida.estado == APLICADA
    estado = _estado(bd, cfdis["beta"]["uuid"])
    assert (estado[0], estado[4], estado[5]) == (E.CONCILIADO, MetodoMatch.MANUAL,
                                                 escenario.usuarios["analista"].id)


def test_la_corrida_de_un_periodo_vacio_cuadra_en_cero(bd) -> None:
    corrida = conciliar_periodo(bd, "2030-01-P1", actor="analista", **TOL)

    assert (corrida.estado, corrida.cuadra, corrida.cargados, corrida.importe_conciliado_cfdi_centavos) == (
        APLICADA, True, 0, 0)


def test_el_que_ya_esta_conciliado_conserva_su_reporte_aunque_un_pendiente_anterior_tambien_cuadre() -> None:
    """Plan puro: el par vigente se conserva (no se re-decide) y el pendiente de menor id no se lo quita."""
    pendiente = CfdiEnCorrida(1, "U-PENDIENTE", P, RFC_ALFA, 1_160_000, E.EN_EXCEPCION,
                              base_centavos=1_000_000, impuestos_centavos=160_000)
    conciliado = CfdiEnCorrida(2, "U-CONCILIADO", P, RFC_ALFA, 1_160_000, E.CONCILIADO,
                               MetodoMatch.AUTOMATICO, 7, base_centavos=1_000_000, impuestos_centavos=160_000)

    plan = planear_corrida([pendiente, conciliado], [CandidatoReporte(7, P, RFC_ALFA, 1_000_000)], **TOL)

    decisiones = {c.uuid: (v.resultado.value, v.regla.value) for c, v in plan.decisiones}
    assert decisiones == {"U-PENDIENTE": ("PARCIAL", "REPORTE_YA_CONCILIADO")}
    assert [c.uuid for c in plan.conservados] == ["U-CONCILIADO"] and plan.perdidos == []


# --------------------------------------------------------------------------- #
# Por la API: sólo analista y administrador
# --------------------------------------------------------------------------- #


def _cuerpo(*lineas: tuple[str, int], total: int | None = None, referencia: str = "RV-API") -> dict:
    return {"periodo": P, "referencia": referencia,
            "total_declarado_centavos": sum(c for _, c in lineas) if total is None else total,
            "lineas_declaradas": len(lineas),
            "lineas": [{"rfc_agencia": r, "comision_centavos": c, "boletos": 1} for r, c in lineas]}


def test_reporte_y_corrida_por_la_api(cliente, bd, escenario, monkeypatch) -> None:
    analista, agencia = escenario.como("analista"), escenario.como("alfa")
    cfdis = _cargar_cfdis(cliente, escenario)
    cuerpo = _cuerpo((RFC_ALFA, SUB_ALFA - 50), (RFC_BETA, SUB_BETA))

    assert cliente.post("/api/reportes-venta", json=cuerpo, headers=agencia).status_code == 403
    nuevo = cliente.post("/api/reportes-venta", json=cuerpo, headers=analista)
    otra_vez = cliente.post("/api/reportes-venta", json={**cuerpo, "referencia": "copia"}, headers=analista)
    descuadrado = cliente.post("/api/reportes-venta", json=_cuerpo((RFC_ALFA, 1), total=2), headers=analista)
    en_conflicto = cliente.post("/api/reportes-venta", json=_cuerpo((RFC_ALFA, 7), referencia="RV-3"),
                                headers=analista)
    assert (nuevo.status_code, nuevo.json()["nueva"]) == (201, True)
    assert (otra_vez.status_code, otra_vez.json()["nueva"]) == (200, False)
    assert otra_vez.json()["id"] == nuevo.json()["id"]
    assert descuadrado.status_code == 422 and descuadrado.json()["detail"]["descuadres"]
    assert en_conflicto.status_code == 409 and RFC_ALFA in en_conflicto.json()["detail"]["conflictos"][0]

    assert cliente.post(f"/api/periodos/{P}/conciliar", headers=agencia).status_code == 403
    assert cliente.post("/api/periodos/2026-9-P1/conciliar", headers=analista).status_code == 422
    aplicada = cliente.post(f"/api/periodos/{P}/conciliar", headers=analista)
    assert aplicada.status_code == 200, aplicada.text
    cifras = aplicada.json()
    assert (cifras["estado"], cifras["conciliados"], cifras["cuadra"]) == (APLICADA, 2, True)

    # Con las tolerancias en cero los pares vigentes se CONSERVAN (no es una reducción): 200.
    configuracion = get_settings()
    monkeypatch.setattr(configuracion, "tolerancia_centavos", 0)
    monkeypatch.setattr(configuracion, "tolerancia_porcentaje", 0.0)
    conservada = cliente.post(f"/api/periodos/{P}/conciliar", headers=analista)
    assert (conservada.status_code, conservada.json()["conciliados"]) == (200, 2)
    # El veto por método de pago encendido no detiene nada aquí: los dos son PUE con forma 03. La
    # cancelación ante el SAT es una reducción legítima: la corrida la informa y no se detiene.
    monkeypatch.setattr(configuracion, "regla_veto_metodo_pago", True)
    cancelado = cfdis["alfa"]["id"]
    sigue = cliente.post(f"/api/periodos/{P}/conciliar", headers=analista)
    assert sigue.status_code == 200                                     # los dos son PUE con forma 03
    assert cliente.post(f"/api/cfdis/{cancelado}/cancelar", json={"motivo": "acuse del SAT"},
                        headers=analista).status_code == 200
    con_cancelacion = cliente.post(f"/api/periodos/{P}/conciliar", headers=analista).json()
    assert cfdis["alfa"]["uuid"] in " ".join(con_cancelacion["reducciones_legitimas"])

    corridas = cliente.get(f"/api/corridas?periodo={P}", headers=analista).json()
    assert [c["estado"] for c in corridas] == [APLICADA] * 4
    assert cliente.get("/api/corridas", headers=agencia).status_code == 403
