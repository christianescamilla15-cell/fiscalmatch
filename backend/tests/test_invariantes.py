"""Invariantes ENTRE corridas y frente al orden (docs/reglas.md, sección 11).

Lo que se escapó en otros sistemas pese a miles de pruebas por regla: cada corrida era correcta por sí sola,
pero la SEGUNDA (con reglas nuevas, un comprobante repetido o los lotes en otro orden) deshacía o cambiaba lo
que la primera ya había resuelto. Revisión de una sesión con experiencia en conciliación de CFDIs
(25-nov-2026):

* El par vigente se conserva si el CFDI todavía puede amparar su línea; sólo una REGLA que lo impide detiene
  la corrida. Cancelación ante el SAT y baja de una persona (con nombre y motivo) son reducciones legítimas.
* Hay una operación explícita para volver a los pares de una corrida anterior.
* El resultado no depende del orden; un CFDI ampara un solo periodo; un empate va a revisión manual.
* Ingesta idempotente por UUID: el original sustituye al registro previo en el MISMO registro.
"""
from __future__ import annotations

import ast
import itertools
import random
from dataclasses import replace
from datetime import date

from sqlalchemy import func, select

from app.domain.models import (
    Cfdi,
    CfdiRelacion,
    Conciliacion,
    EstadoCfdi,
    EventoAuditoria,
    MetodoMatch,
    ParCorrida,
    ResultadoMatch,
)
from app.services.conciliacion import (
    CandidatoReporte,
    CfdiEnCorrida,
    ReglasConciliacion,
    cancelar_cfdi,
    dar_de_baja,
    pesos,
    planear_corrida,
    resolver_manual,
)
from app.services.corridas import APLICADA, DETENIDA, conciliar_periodo, restaurar_corrida

from apoyo import RAIZ_REPO, RFC_ALFA, RFC_BETA, cargar, conciliar_periodo_api, linea, nuevo_uuid, xml_cfdi

E = EstadoCfdi
TOL = {"tolerancia_centavos": 100, "tolerancia_porcentaje": 0.005}
P = "2026-09-P1"
BASE = 1_000_000


def _cfdi(bd, escenario, *, base: int = BASE, periodo: str = P, dia: int = 3, metodo_pago: str = "PUE",
          forma_pago: str = "03", tipo: str = "I") -> Cfdi:
    cfdi = Cfdi(uuid=nuevo_uuid(), rfc_emisor=RFC_ALFA, rfc_receptor="FMA240101AB1",
                fecha_emision=date(int(periodo[:4]), int(periodo[5:7]), dia), periodo=periodo,
                subtotal_centavos=base, impuestos_centavos=base * 16 // 100, total_centavos=base * 116 // 100,
                xml_original="<cfdi/>", nombre_archivo="x.xml", estado=E.VALIDADO, metodo_pago=metodo_pago,
                forma_pago=forma_pago, tipo_comprobante=tipo, agencia_id=escenario.agencia_alfa.id)
    bd.add(cfdi)
    bd.flush()
    return cfdi


def _correr(bd, periodo: str = P, **reglas):
    return conciliar_periodo(bd, periodo, actor="analista", reglas=ReglasConciliacion(**{**TOL, **reglas}))


def _foto(bd, periodo: str = P) -> dict[str, tuple]:
    bd.expire_all()
    return {c.uuid: (c.estado, c.conciliacion.reporte_id if c.conciliacion else None,
                     c.conciliacion.regla if c.conciliacion else None)
            for c in bd.scalars(select(Cfdi).where(Cfdi.periodo == periodo))}


# --------------------------------------------------------------------------- #
# El par vigente: se conserva si el CFDI aún puede amparar; sólo una REGLA detiene
# --------------------------------------------------------------------------- #


def test_reconciliar_no_deshace_la_aceptacion_del_analista(bd, escenario) -> None:
    """Defecto de la primera vuelta: el motor sobrescribía la aceptación manual y borraba quién y por qué."""
    cfdi = _cfdi(bd, escenario)
    linea(bd, BASE - 50_000)                                        # fuera de tolerancia: PARCIAL
    _correr(bd)
    analista = escenario.usuarios["analista"].id
    resolver_manual(bd, cfdi.conciliacion, usuario_id=analista, nota="ajuste autorizado", aceptar=True)

    _correr(bd)

    c = cfdi.conciliacion
    assert cfdi.estado is E.CONCILIADO
    assert (c.metodo, c.resultado, c.resuelta_por_id, c.nota_resolucion) == (
        MetodoMatch.MANUAL, ResultadoMatch.MATCH, analista, "ajuste autorizado")


def test_con_tolerancia_mas_estricta_el_par_vigente_se_conserva(bd, escenario) -> None:
    """Política «conservar el par vigente si el CFDI sigue pudiendo amparar»: la tolerancia en cero no baja
    un CONCILIADO por $0.50 de diferencia (antes la corrida se detenía con 409)."""
    cfdi = _cfdi(bd, escenario)
    linea(bd, BASE - 50)
    _correr(bd)
    antes = _foto(bd)

    corrida = _correr(bd, tolerancia_centavos=0, tolerancia_porcentaje=0)

    assert corrida.estado == APLICADA and _foto(bd) == antes
    assert cfdi.conciliacion.regla == "EN_TOLERANCIA"


def test_una_regla_que_impide_amparar_detiene_la_corrida_sin_soltar_resultados(bd, escenario) -> None:
    """Reducción causada por una REGLA: con la bandera de método de pago encendida, un PPD conciliado ya no
    puede amparar su línea. La corrida se DETIENE, lo dice y no cambia nada."""
    cfdi = _cfdi(bd, escenario, metodo_pago="PPD", forma_pago="99")
    linea(bd, BASE)
    _correr(bd)
    antes = _foto(bd)

    corrida = _correr(bd, veto_metodo_pago=True)

    assert corrida.estado == DETENIDA
    assert cfdi.uuid in corrida.detalle and "PPD" in corrida.detalle
    assert _foto(bd) == antes


# --------------------------------------------------------------------------- #
# Reducciones LEGÍTIMAS: cancelación ante el SAT y baja de una persona
# --------------------------------------------------------------------------- #


def test_la_cancelacion_libera_la_linea_con_rastro_y_la_corrida_la_informa_sin_detenerse(bd,
                                                                                         escenario) -> None:
    cfdi = _cfdi(bd, escenario)
    fila = linea(bd, BASE)
    _correr(bd)

    cancelar_cfdi(bd, cfdi, motivo="acuse de cancelación del 20-sep")
    corrida = _correr(bd)

    assert cfdi.estado is E.CANCELADO and "acuse de cancelación" in cfdi.motivo_estado
    c = cfdi.conciliacion
    assert (c.regla, c.reporte_id, c.resultado) == ("CANCELADO_SAT", fila.id, ResultadoMatch.NO_MATCH)
    assert corrida.estado == APLICADA
    assert (corrida.cancelados, corrida.lineas_conciliadas, corrida.lineas_sin_factura) == (1, 0, 1)
    assert cfdi.uuid in corrida.reducciones_legitimas


def test_la_linea_que_libera_una_cancelacion_la_toma_el_que_esperaba(bd, escenario) -> None:
    """Su línea vuelve a pendiente: el CFDI que no la pudo tomar (ya estaba amparada) la toma ahora."""
    primero = _cfdi(bd, escenario)
    linea(bd, BASE)
    _correr(bd)
    reemision = _cfdi(bd, escenario)                               # misma base, otro UUID
    _correr(bd)
    assert reemision.conciliacion.regla == "REPORTE_YA_CONCILIADO"

    cancelar_cfdi(bd, primero, motivo="sustituido por la reemisión")
    _correr(bd)

    assert reemision.estado is E.CONCILIADO and reemision.conciliacion.regla == "EXACTA"


def test_la_baja_de_una_persona_es_legitima_y_la_corrida_la_informa(bd, escenario) -> None:
    cfdi = _cfdi(bd, escenario)
    linea(bd, BASE)
    _correr(bd)

    dar_de_baja(bd, cfdi.conciliacion, usuario_id=escenario.usuarios["analista"].id,
                motivo="se renegoció la comisión del periodo")
    corrida = _correr(bd)

    assert corrida.estado == APLICADA
    assert "se renegoció la comisión" in corrida.reducciones_legitimas


# --------------------------------------------------------------------------- #
# Restaurar desde una corrida anterior
# --------------------------------------------------------------------------- #


def test_restaurar_vuelve_a_los_pares_de_la_corrida_anterior_por_id_y_por_fecha(bd, escenario) -> None:
    uno, dos = _cfdi(bd, escenario), _cfdi(bd, escenario, base=2_000_000)
    linea(bd, BASE)
    linea(bd, 2_000_000)
    primera = _correr(bd)
    bd.commit()
    foto_primera = _foto(bd)
    dar_de_baja(bd, uno.conciliacion, usuario_id=escenario.usuarios["analista"].id, motivo="error de captura")
    _correr(bd)
    assert _foto(bd) != foto_primera

    por_id = restaurar_corrida(bd, P, actor="analista", motivo="la baja fue un error", corrida_id=primera.id)

    assert _foto(bd) == foto_primera
    assert (por_id.estado, por_id.restaurada_desde_id, por_id.conciliados) == ("RESTAURADA", primera.id, 2)
    dar_de_baja(bd, dos.conciliacion, usuario_id=escenario.usuarios["analista"].id, motivo="otra prueba")
    por_fecha = restaurar_corrida(bd, P, actor="analista", motivo="de nuevo", hasta=por_id.ejecutada_en)
    assert por_fecha.restaurada_desde_id == por_id.id and _foto(bd) == foto_primera


def test_restaurar_no_des_cancela_lo_cancelado_despues(bd, escenario) -> None:
    cfdi = _cfdi(bd, escenario)
    linea(bd, BASE)
    primera = _correr(bd)
    cancelar_cfdi(bd, cfdi, motivo="cancelación posterior")

    restaurada = restaurar_corrida(bd, P, actor="analista", motivo="volver", corrida_id=primera.id)

    assert cfdi.estado is E.CANCELADO
    assert cfdi.uuid in restaurada.detalle and "cancelado después" in restaurada.detalle


def test_restaurar_por_la_api_sin_corrida_anterior_responde_404(cliente, escenario) -> None:
    respuesta = cliente.post(f"/api/periodos/{P}/restaurar", json={"corrida_id": 999, "motivo": "probar"},
                             headers=escenario.como("analista"))
    ambos = cliente.post(f"/api/periodos/{P}/restaurar",
                         json={"corrida_id": 1, "hasta": "2026-09-30T00:00:00Z", "motivo": "probar"},
                         headers=escenario.como("analista"))
    assert (respuesta.status_code, ambos.status_code) == (404, 422)


# --------------------------------------------------------------------------- #
# El resultado no depende del orden; un CFDI ampara un solo periodo; empates a revisión
# --------------------------------------------------------------------------- #

R_A = "AAA010101AA1"
LINEAS = [
    CandidatoReporte(1, P, R_A, 100_000, clave="L-100"),
    CandidatoReporte(2, P, R_A, 100_000, clave="L-100-bis"),     # empate exacto con L-100
    CandidatoReporte(3, P, R_A, 200_000, clave="L-200"),
    CandidatoReporte(4, P, R_A, 300_050, clave="L-300"),
    CandidatoReporte(5, P, R_A, -50_000, clave="L-DEVOLUCION"),
    CandidatoReporte(6, P, R_A, 0, clave="L-CERO"),
]
CFDIS = [
    CfdiEnCorrida(1, "U-100", P, R_A, 116_000, E.VALIDADO, base_centavos=100_000, impuestos_centavos=16_000),
    CfdiEnCorrida(2, "U-200a", P, R_A, 232_000, E.VALIDADO, base_centavos=200_000, impuestos_centavos=32_000),
    CfdiEnCorrida(3, "U-200b", P, R_A, 232_000, E.VALIDADO, base_centavos=200_000, impuestos_centavos=32_000),
    CfdiEnCorrida(4, "U-300", P, R_A, 348_000, E.VALIDADO, base_centavos=300_000, impuestos_centavos=48_000),
    CfdiEnCorrida(5, "U-NC", P, R_A, 58_000, E.VALIDADO, tipo="E", base_centavos=50_000,
                  impuestos_centavos=8_000),
]


def _decisiones(cfdis, lineas) -> dict[str, tuple]:
    clave = {x.id: x.clave for x in lineas}
    plan = planear_corrida(cfdis, lineas, ReglasConciliacion(**TOL))
    return {c.uuid: (v.resultado, v.regla.value, clave.get(v.reporte_id)) for c, v in plan.decisiones}


def test_el_reparto_esperado_del_caso_de_permutaciones() -> None:
    """El caso fijo: empate de líneas (U-100), empate de CFDIs (U-200a/b), un par único (U-300) y una nota de
    crédito que ampara SÓLO la línea negativa; la línea en cero no la ampara nadie."""
    assert _decisiones(CFDIS, LINEAS) == {
        "U-100": (ResultadoMatch.PARCIAL, "EMPATE", None),
        "U-200a": (ResultadoMatch.PARCIAL, "EMPATE", None),
        "U-200b": (ResultadoMatch.PARCIAL, "EMPATE", None),
        "U-300": (ResultadoMatch.MATCH, "EN_TOLERANCIA", "L-300"),
        "U-NC": (ResultadoMatch.MATCH, "EXACTA", "L-DEVOLUCION"),
    }


def test_el_resultado_no_depende_del_orden_de_los_lotes() -> None:
    """Revisión del 25-nov: la misma corrida con los lotes permutados da el mismo resultado. Se prueban las
    120 permutaciones de los CFDIs contra las líneas en orden directo e inverso, con los ids reasignados
    (como si se hubieran cargado en otro orden)."""
    esperado = _decisiones(CFDIS, LINEAS)
    for orden in itertools.permutations(CFDIS):
        cfdis = [replace(c, id=i) for i, c in enumerate(orden, start=10)]
        for lineas in (LINEAS, list(reversed(LINEAS))):
            renumeradas = [replace(x, id=i) for i, x in enumerate(lineas, start=50)]
            assert _decisiones(cfdis, renumeradas) == esperado


def test_el_motivo_que_recibe_el_analista_es_cierto() -> None:
    """Dos defectos: la factura que perdía su línea contra otra más cercana de la MISMA corrida recibía
    «excede la tolerancia», aunque cabía en ella; y un empate decía «cuadra igual de bien» con líneas a
    distinta distancia. En mil periodos al azar, el motivo se vuelve a escribir aquí con otro cálculo."""
    azar, vistas = random.Random(7), set()

    def cabe(c: CfdiEnCorrida, x: CandidatoReporte) -> bool:
        return abs(c.base_centavos - x.comision_centavos) <= max(100, x.comision_centavos // 200)

    for _ in range(1_000):
        lineas = [CandidatoReporte(i, P, R_A, 400_000 + azar.choice((0, 700, 1_500, 3_000)), clave=f"L-{i}")
                  for i in range(azar.randint(1, 4))]
        bases = [400_000 + azar.choice((0, 700, 800, 1_500, 3_000, 9_000)) for _ in range(azar.randint(1, 5))]
        cfdis = [CfdiEnCorrida(i, f"U-{i}", P, R_A, b * 116 // 100, E.VALIDADO, base_centavos=b,
                               impuestos_centavos=b * 16 // 100) for i, b in enumerate(bases)]
        decisiones = planear_corrida(cfdis, lineas, ReglasConciliacion(**TOL)).decisiones
        amparadas = {v.reporte_id: c.uuid for c, v in decisiones if v.resultado is ResultadoMatch.MATCH}
        for c, v in decisiones:
            cuadran = [x for x in lineas if cabe(c, x)]
            libres = [x for x in cuadran if x.id not in amparadas]
            vistas.add(regla := v.regla.value)
            if v.resultado is ResultadoMatch.MATCH:
                assert v.reporte_id in {x.id for x in cuadran}
            elif regla == "EMPATE":
                otros = sorted(o.uuid for o, _ in decisiones if o.uuid not in {c.uuid, *amparadas.values()}
                               and any(cabe(o, x) for x in libres))
                compite = f" y compite con {', '.join(otros)}" if otros else ""
                assert libres and v.motivo.startswith(
                    f"Empate: {pesos(c.base_centavos)} cabe en la tolerancia de "
                    f"{', '.join(x.clave for x in libres)}{compite}. ")
            elif regla == "REPORTE_YA_CONCILIADO":
                dice = ("La línea que le corresponde ya la ampara el CFDI" if len(cuadran) == 1
                        else "Las líneas que le corresponden ya las amparan")
                assert cuadran and not libres and v.motivo.startswith(
                    f"{dice} {', '.join(sorted(amparadas[x.id] for x in cuadran))}: ")
            else:
                assert (regla, cuadran) == ("FUERA_DE_TOLERANCIA", [])
                assert "excede la tolerancia" in v.motivo or "no cuadra con ninguna línea" in v.motivo
    assert vistas == {"EXACTA", "EN_TOLERANCIA", "EMPATE", "REPORTE_YA_CONCILIADO", "FUERA_DE_TOLERANCIA"}


def test_un_cfdi_ampara_un_solo_periodo_y_nunca_uno_anterior_a_su_emision() -> None:
    """Emitido el 20-sep (P2): no ampara la línea de P1 (anterior a su emisión) ni la de octubre."""
    cfdi = CfdiEnCorrida(1, "U", "2026-09-P2", R_A, 116_000, E.VALIDADO, base_centavos=100_000,
                         impuestos_centavos=16_000)
    lineas = [CandidatoReporte(1, "2026-09-P1", R_A, 100_000),
              CandidatoReporte(2, "2026-10-P1", R_A, 100_000)]
    con_su_periodo = [*lineas, CandidatoReporte(3, "2026-09-P2", R_A, 100_000)]

    sin_su_periodo = planear_corrida([cfdi], lineas, ReglasConciliacion(**TOL)).decisiones[0][1]
    con_el = planear_corrida([cfdi], con_su_periodo, ReglasConciliacion(**TOL)).decisiones[0][1]

    assert (sin_su_periodo.regla.value, sin_su_periodo.reporte_id) == ("SIN_REPORTE", None)
    assert (con_el.regla.value, con_el.reporte_id) == ("EXACTA", 3)


def test_un_cfdi_tiene_a_lo_mas_una_conciliacion_en_la_base(bd, escenario) -> None:
    """Llave única de conciliaciones.cfdi_id: un CFDI no puede amparar dos líneas ni dos periodos."""
    cfdi = _cfdi(bd, escenario)
    linea(bd, BASE)
    _correr(bd)
    _correr(bd)
    suyas = select(func.count()).select_from(Conciliacion).where(Conciliacion.cfdi_id == cfdi.id)
    assert bd.scalar(suyas) == 1


def test_dos_cfdis_del_mismo_importe_nunca_se_concilian_ambos_contra_una_linea(cliente, bd,
                                                                              escenario) -> None:
    """Defecto de la primera vuelta (pago doble), ahora sin depender del orden: si llegan juntos, los dos van
    a revisión (EMPATE); el analista elige quién ampara la línea y el otro queda REPORTE_YA_CONCILIADO."""
    fila = linea(bd, BASE)
    bd.commit()
    uuids = [cargar(cliente, escenario.como("alfa"), xml_cfdi(subtotal_centavos=BASE)).json()["uuid"]
             for _ in range(2)]

    conciliar_periodo_api(cliente, escenario.como("analista"))

    assert {regla for _, _, regla in _foto(bd).values()} == {"EMPATE"}
    cola = cliente.get("/api/excepciones", headers=escenario.como("analista")).json()
    elegido = next(c for c in cola if c["uuid"] == uuids[0])["conciliacion"]["id"]
    resuelto = cliente.post(f"/api/conciliaciones/{elegido}/resolver",
                            json={"aceptar": True, "nota": "es el bueno", "reporte_id": fila.id},
                            headers=escenario.como("analista"))
    assert resuelto.status_code == 200 and resuelto.json()["reporte_id"] == fila.id
    conciliar_periodo_api(cliente, escenario.como("analista"))
    reglas = {uuid: regla for uuid, (_, _, regla) in _foto(bd).items()}
    assert reglas[uuids[1]] == "REPORTE_YA_CONCILIADO"
    assert sum(1 for estado, _, _ in _foto(bd).values() if estado is E.CONCILIADO) == 1
    otro = next(c for c in cliente.get("/api/excepciones", headers=escenario.como("analista")).json()
                if c["uuid"] == uuids[1])["conciliacion"]["id"]
    ocupada = cliente.post(f"/api/conciliaciones/{otro}/resolver",
                           json={"aceptar": True, "nota": "también", "reporte_id": fila.id},
                           headers=escenario.como("analista"))
    assert ocupada.status_code == 409 and "ya la ampara" in ocupada.json()["detail"]


# --------------------------------------------------------------------------- #
# Ingesta idempotente por UUID: el original sustituye al registro previo
# --------------------------------------------------------------------------- #


def _previo(cliente, escenario, uuid: str, *, rfc: str = RFC_ALFA):
    return cliente.post("/api/cfdis/previos",
                        json={"uuid": uuid, "rfc_emisor": rfc, "fecha_emision": "2026-09-03",
                              "total_centavos": 1_160_000},
                        headers=escenario.como("analista"))


def test_el_original_sustituye_al_registro_previo_en_el_mismo_registro(cliente, bd, escenario) -> None:
    uuid = nuevo_uuid()
    previo = _previo(cliente, escenario, uuid)
    assert previo.status_code == 201 and previo.json()["estado"] == "RECIBIDO"
    # Una nota de crédito que lo relaciona llega ANTES que el original.
    nota = xml_cfdi(subtotal_centavos=100_000).replace(
        '<cfdi:Emisor', f'<cfdi:CfdiRelacionados TipoRelacion="01"><cfdi:CfdiRelacionado UUID="{uuid}"/>'
                        '</cfdi:CfdiRelacionados><cfdi:Emisor', 1).replace('TipoDeComprobante="I"',
                                                                            'TipoDeComprobante="E"')
    assert cargar(cliente, escenario.como("alfa"), nota).status_code == 201

    original = cargar(cliente, escenario.como("alfa"), xml_cfdi(uuid=uuid))
    otra_vez = cargar(cliente, escenario.como("alfa"), xml_cfdi(uuid=uuid))

    assert original.status_code == 200, original.text
    assert original.json()["id"] == previo.json()["id"]             # el MISMO registro
    assert (original.json()["estado"], original.json()["origen"]) == ("VALIDADO", "XML")
    assert otra_vez.status_code == 409                               # ya no es un previo: idempotente
    bd.expire_all()
    assert bd.scalar(select(func.count()).select_from(Cfdi).where(Cfdi.uuid == uuid)) == 1
    relacion = bd.scalars(select(CfdiRelacion).where(CfdiRelacion.uuid_relacionado == uuid)).one()
    assert relacion.tipo_relacion == "01"
    eventos = {e.accion for e in bd.scalars(select(EventoAuditoria).where(
        EventoAuditoria.entidad_id == str(previo.json()["id"])))}
    assert {"REGISTRO_PREVIO", "SUSTITUCION_PREVIO"} <= eventos


def test_un_previo_cancelado_sigue_cancelado_cuando_llega_su_original(cliente, bd, escenario) -> None:
    uuid = nuevo_uuid()
    previo = _previo(cliente, escenario, uuid).json()
    cancelada = cliente.post(f"/api/cfdis/{previo['id']}/cancelar", json={"motivo": "estatus del SAT"},
                             headers=escenario.como("analista"))
    assert cancelada.status_code == 200 and cancelada.json()["estado"] == "CANCELADO"

    original = cargar(cliente, escenario.como("alfa"), xml_cfdi(uuid=uuid))

    assert original.status_code == 200
    assert (original.json()["id"], original.json()["estado"]) == (previo["id"], "CANCELADO")
    assert "estatus del SAT" in original.json()["motivo_estado"]


def test_un_previo_de_otro_emisor_no_lo_sustituye_cualquiera(cliente, escenario) -> None:
    uuid = nuevo_uuid()
    assert _previo(cliente, escenario, uuid, rfc=RFC_BETA).status_code == 201

    assert cargar(cliente, escenario.como("alfa"), xml_cfdi(uuid=uuid)).status_code == 409


# --------------------------------------------------------------------------- #
# Caché y precálculos
# --------------------------------------------------------------------------- #


def test_no_hay_cache_de_resultados_sin_la_version_del_codigo_en_su_llave() -> None:
    """Invariante de arquitectura (revisión del 25-nov): si hay caché o precálculo, su llave lleva la versión
    del código. Hoy la única caché es la de la configuración (no guarda resultados); la foto de pares de cada
    corrida guarda las reglas con que se calculó. Si alguien agrega otra caché, esta prueba lo obliga a
    revisarlo."""
    cacheadas = set()
    for archivo in sorted((RAIZ_REPO / "backend" / "app").rglob("*.py")):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            if isinstance(nodo, ast.FunctionDef):
                for d in nodo.decorator_list:
                    nombre = ast.unparse(d)
                    if "cache" in nombre:
                        cacheadas.add(f"{archivo.stem}.{nodo.name}")
    assert cacheadas == {"config.get_settings"}


def test_cada_corrida_guarda_las_reglas_con_que_se_calculo_su_foto(bd, escenario) -> None:
    _cfdi(bd, escenario)
    linea(bd, BASE)
    corrida = _correr(bd, base="NETO")
    assert '"base": "NETO"' in corrida.reglas
    fotos = select(func.count()).select_from(ParCorrida).where(ParCorrida.corrida_id == corrida.id)
    assert bd.scalar(fotos) == 1
