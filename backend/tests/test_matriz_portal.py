"""La matriz E2E (e2e/matriz.json) contra su oráculo: el PLAN declarado a mano en seed/sembrar.py.

Los escenarios dorados del portal llevan valores fijos (cuántos comprobantes ve la agencia, qué suma, qué
diferencia muestra el dictamen...). Esos valores NO se copiaron de la pantalla: aquí se recalculan desde el
guion de la siembra con aritmética propia (IVA en Decimal, redondeo a la mitad hacia arriba) y deben
coincidir.
Si alguien cambia la siembra o la matriz sin la otra, falla aquí antes de que falle la E2E.

También fija la forma de la matriz (rol × pantalla × función, un solo escenario que escribe y con candado)
y que las pistas de acceso del portal sean usuarios que la siembra crea (defecto que encontró la E2E en
L01/L07).
"""
from __future__ import annotations

import json
import re
import sys
from decimal import ROUND_HALF_UP, Decimal

import pytest

from apoyo import RAIZ_REPO

sys.path.insert(0, str(RAIZ_REPO / "seed"))
import sembrar  # noqa: E402  (sólo se leen sus constantes declaradas a mano)

MATRIZ = json.loads((RAIZ_REPO / "e2e" / "matriz.json").read_text(encoding="utf-8"))
ESCENARIOS = {e["id"]: e for e in MATRIZ["escenarios"]}


def _iva(subtotal: int) -> int:
    return int((Decimal(subtotal) * Decimal("0.16")).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _total(plan) -> int:
    defecto = sembrar.DESCUADRE_CENTAVOS if plan.defecto == sembrar.DEFECTO_TOTALES else 0
    return plan.subtotal_centavos + _iva(plan.subtotal_centavos) + defecto


def _pesos(centavos: int) -> str:
    return f"${Decimal(abs(centavos)) / 100:,.2f}"


def _con_signo(centavos: int) -> str:
    return ("+" if centavos > 0 else "−") + _pesos(centavos)        # «−» es U+2212, como el portal


def _folios() -> dict[str, str]:
    """Serie-folio de cada plan: el sembrador numera por agencia desde 1001 en el orden del PLAN."""
    contador: dict[int, int] = {}
    folios = {}
    for plan in sembrar.PLAN:
        contador[plan.agencia] = contador.get(plan.agencia, 1000) + 1
        folios[plan.clave] = f"{plan.serie}-{contador[plan.agencia]}"
    return folios


def _plan(clave: str):
    return next(p for p in sembrar.PLAN if p.clave == clave)


AGENCIA = MATRIZ["roles"]["AGENCIA"]
INDICE = next(i for i, (rfc, _) in enumerate(sembrar.AGENCIAS) if rfc == AGENCIA["rfc"])
DE_LA_AGENCIA = [p for p in sembrar.PLAN if p.agencia == INDICE]
PARCIALES = [p for p in sembrar.PLAN if p.resultado is not None and p.resultado.value == "PARCIAL"]
#: El sembrador acepta a mano la excepción con la mayor sobrefacturación.
ACEPTADA = max(PARCIALES, key=lambda p: p.desviacion_centavos)
CONCILIADOS = [p for p in sembrar.PLAN
               if p.resultado is not None and p.resultado.value == "MATCH"] + [ACEPTADA]
EN_COLA = [p for p in sembrar.PLAN
           if p.resultado is not None and p.resultado.value != "MATCH" and p is not ACEPTADA]


def test_la_matriz_cubre_rol_pantalla_y_funcion_con_un_solo_escenario_que_escribe() -> None:
    assert len(ESCENARIOS) == len(MATRIZ["escenarios"]), "ids repetidos"
    assert 10 <= sum(e["modo"] == "lectura" for e in ESCENARIOS.values()) <= 15
    citados = {i for celda in MATRIZ["matriz"] for i in celda["escenarios"]}
    assert citados == set(ESCENARIOS)
    assert {celda["rol"] for celda in MATRIZ["matriz"]} == {"AGENCIA", "ANALISTA"}
    assert all(celda["pantalla"] in MATRIZ["pantallas"] for celda in MATRIZ["matriz"])
    assert any(not celda["permitida"] for celda in MATRIZ["matriz"]), "faltan funciones negadas por rol"
    escrituras = [e for e in ESCENARIOS.values() if e["modo"] == "escritura"]
    assert [(e["id"], e["candado"]) for e in escrituras] == [("E01", "E01")]


def test_los_usuarios_de_la_matriz_son_los_que_crea_la_siembra() -> None:
    nombre = sembrar.CONTACTOS_AGENCIA[INDICE]
    assert AGENCIA["usuario"] == f"agencia{INDICE + 1}@fiscalmatch.dev"
    assert (AGENCIA["agencia"], AGENCIA["nombre"]) == (sembrar.AGENCIAS[INDICE][1], nombre)
    assert MATRIZ["roles"]["ANALISTA"]["usuario"] == "analista1@fiscalmatch.dev"


def test_las_pistas_de_acceso_del_portal_son_usuarios_de_la_siembra() -> None:
    """Defecto (E2E L01/L07): las pistas decían agencia@… y analista@…, que la siembra no crea (401)."""
    vistas = (RAIZ_REPO / "frontend" / "src" / "vistas.tsx").read_text(encoding="utf-8")
    pistas = dict(re.findall(r"etiqueta: '(\w+)', email: '([^']+)'", vistas))
    assert pistas == {rol["pista"]: rol["usuario"] for rol in MATRIZ["roles"].values()}


def test_lo_que_ve_la_agencia_sale_del_plan() -> None:
    folios = _folios()
    l02 = ESCENARIOS["L02"]["esperado"]
    assert l02["comprobantes"] == len(DE_LA_AGENCIA)
    assert l02["suma"] == _pesos(sum(_total(p) for p in DE_LA_AGENCIA))
    assert sorted(l02["folios"]) == sorted(folios[p.clave] for p in DE_LA_AGENCIA)

    rechazado = next(p for p in DE_LA_AGENCIA if p.defecto == sembrar.DEFECTO_TOTALES)
    l04 = ESCENARIOS["L04"]["esperado"]
    assert (l04["folio"], l04["total"]) == (folios[rechazado.clave], _pesos(_total(rechazado)))

    parcial = next(p for p in DE_LA_AGENCIA if p in PARCIALES)
    l05 = ESCENARIOS["L05"]["esperado"]
    assert l05["folio"] == folios[parcial.clave]
    # Base contra base (ADR 0006): el dictamen muestra la base del CFDI y la comisión de su línea.
    base = parcial.subtotal_centavos
    assert (l05["cfdi"], l05["reporte"], l05["diferencia"]) == (
        _pesos(base), _pesos(base - parcial.desviacion_centavos), _con_signo(parcial.desviacion_centavos))


@pytest.mark.parametrize("escenario", ["L08", "E01"])
def test_las_cifras_del_tablero_salen_del_plan(escenario: str) -> None:
    esperado = ESCENARIOS[escenario]["esperado"]
    extra = 1 if escenario == "E01" else 0                      # E01 acepta una excepción más
    assert esperado["conciliados"] == str(len(CONCILIADOS) + extra)
    assert esperado["en_excepcion"] == str(len(EN_COLA) - extra)
    if escenario == "L08":
        assert esperado["recibidos"] == str(len(sembrar.PLAN))
        assert esperado["porcentaje"] == f"{round(len(CONCILIADOS) / len(sembrar.PLAN) * 100)}% del total"
        assert esperado["monto_conciliado"] == _pesos(sum(_total(p) for p in CONCILIADOS))
        assert esperado["facturado"] == f"de {_pesos(sum(_total(p) for p in sembrar.PLAN))} facturados"
    else:
        assert esperado["filas"] == len(EN_COLA) - 1


def test_la_cola_y_la_exportacion_salen_del_plan() -> None:
    l09 = ESCENARIOS["L09"]["esperado"]
    assert l09["filas"] == len(EN_COLA) and l09["contador"] == str(len(EN_COLA))
    assert l09["parciales"] == len([p for p in EN_COLA if p in PARCIALES])
    assert l09["sin_reporte"] == len([p for p in EN_COLA if p not in PARCIALES])

    l10 = ESCENARIOS["L10"]["esperado"]
    plan = next(p for p in EN_COLA
                if sembrar.AGENCIAS[p.agencia][0] == l10["rfc"] and p.periodo == l10["periodo"])
    assert (l10["cfdi"], l10["reporte"], l10["diferencia"]) == (
        _pesos(plan.subtotal_centavos), _pesos(plan.subtotal_centavos - plan.desviacion_centavos),
        _con_signo(plan.desviacion_centavos))

    l12 = ESCENARIOS["L12"]["esperado"]
    assert l12["filas"] == len(sembrar.PLAN)
    assert l12["suma_total"] == f"{Decimal(sum(_total(p) for p in sembrar.PLAN)) / 100:.2f}"
