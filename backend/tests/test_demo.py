"""La demo pública (`demo/`) corre una copia en JavaScript del reparto. Aquí responde ante el original.

Miles de casos al azar pasan por `planear_corrida` y por la página, en un Chrome sin ventana: misma regla,
misma línea, misma diferencia y los mismos nombres en el motivo.
"""
from __future__ import annotations

import itertools
import json
import os
import random
import re
from pathlib import Path

import navegador
import pytest

from app.domain.models import EstadoCfdi
from app.services.conciliacion import CandidatoReporte, CfdiEnCorrida, ReglasConciliacion, planear_corrida

from apoyo import RAIZ_REPO

VISITANTE = (Path(__file__).parent / "visitante.js").read_text(encoding="utf-8")
VENTAS = [("Cancún", 1_000_000), ("Madrid", 400_000), ("Lima", 401_500)]
FACTURAS = [("A", 1_000_000), ("C", 400_000), ("D", 401_500), ("E", 400_800), ("B", 1_000_000)]
CONCILIAN = {"EXACTA", "EN_TOLERANCIA"}


def _tally(facturas, ventas) -> dict[str, list]:
    """Lo que decide el motor: {factura: [regla, venta, diferencia, nombres que da el motivo]}."""
    lineas = [CandidatoReporte(i, "2026-09-P1", "AAA010101AA1", importe, clave=clave)
              for i, (clave, importe) in enumerate(ventas)]
    cfdis = [CfdiEnCorrida(i, clave, "2026-09-P1", "AAA010101AA1", importe * 116 // 100, EstadoCfdi.VALIDADO,
                           base_centavos=importe, impuestos_centavos=importe * 16 // 100)
             for i, (clave, importe) in enumerate(facturas)]
    nombres = re.compile("|".join(rf"\b{re.escape(clave)}\b" for clave, _ in [*facturas, *ventas]))
    decisiones = planear_corrida(cfdis, lineas, ReglasConciliacion()).decisiones
    return {c.uuid: [v.regla.value, None if v.reporte_id is None else ventas[v.reporte_id][0],
                     v.diferencia_centavos, sorted(set(nombres.findall(v.motivo)))] for c, v in decisiones}


def _comun(facturas, ventas) -> dict[str, str | None]:
    """Lo que hace el programa común: cada factura toma la primera venta libre en la que cabe."""
    libres, reparto = dict(ventas), {}
    for factura, importe in facturas:
        caben = [v for v, monto in libres.items() if abs(importe - monto) <= max(100, monto // 200)]
        reparto[factura] = caben[0] if caben else None
        libres.pop(reparto[factura], None)
    return reparto


def _conciliadas(decisiones: dict[str, list]) -> dict[str, str | None]:
    return {f: venta if regla in CONCILIAN else None for f, (regla, venta, *_) in decisiones.items()}


def _respuestas(programa, facturas) -> int:
    """Cuántos repartos distintos da ese programa en todos los órdenes de llegada."""
    return len({json.dumps(programa(orden, VENTAS), sort_keys=True)
                for orden in itertools.permutations(facturas)})


def _casos(n: int) -> list[tuple[list, list]]:
    """Importes apretados alrededor de los bordes de la tolerancia, para que salgan todas las reglas."""
    azar, casos = random.Random(23), []
    for _ in range(n):
        centro = azar.choice((400_000, 20_100, 15_000))              # 0.5 % manda, empata con $1 y pierde
        borde = max(100, centro // 200)
        saltos = (0, 0, 1, borde // 3, borde - 1, borde, borde + 1, 2 * borde, 5 * borde)
        ventas = [(f"L-{i}", centro + azar.choice(saltos)) for i in range(azar.randint(1, 4))]
        facturas = [(f"U-{i}", centro + azar.choice((-1, 1)) * azar.choice(saltos))
                    for i in range(azar.randint(1, 6))]
        casos.append((facturas, ventas))
    return casos


@pytest.fixture(scope="module")
def visitar(tmp_path_factory):
    if navegador.CHROME is None:
        assert not os.environ.get("CI"), "el CI necesita Chrome: sin él nadie compara la página con el motor"
        pytest.skip("sin Chrome no hay cómo ver la demo")

    def _visitar(consulta: str, llamada: str, *opciones: str):
        visto, errores = navegador.visitar(RAIZ_REPO / "demo", consulta, f"{VISITANTE}\n{llamada}",
                                           tmp_path_factory.mktemp("chrome"), *opciones)
        assert errores == []
        return visto

    return _visitar


@pytest.fixture(scope="module")
def quieta(visitar):
    """La página sin animaciones: cada paso termina antes de que siga el otro."""
    return lambda consulta, *pasos: visitar(consulta, f"visitarDemo(...{json.dumps(pasos)})",
                                            "--force-prefers-reduced-motion")


def _lista(nombres: list[str], idioma: str) -> str:
    y = {"es": " y ", "en": " and "}[idioma]
    if len(nombres) < 3:
        return y.join(nombres)
    return ", ".join(nombres[:-1]) + ("," if idioma == "en" else "") + y + nombres[-1]


def _pesos(centavos: int) -> str:
    return f"${centavos / 100:,.2f}".removesuffix(".00")


def _motivo(factura: str, decision: list, facturas: dict, textos: dict, idioma: str) -> tuple[str, str]:
    """La frase que le toca a esa decisión del motor, y su llave en `textos.mjs`."""
    regla, venta, diferencia, nombres = decision
    otras = [n for n in nombres if n in facturas]
    ventas = [v for v, _ in VENTAS if v in nombres] or [
        v for v, monto in VENTAS if abs(facturas[factura] - monto) <= max(100, monto // 200)]
    huecos = {"ventas": _lista(ventas, idioma), "otras": _lista(otras, idioma)}
    if regla == "FUERA_DE_TOLERANCIA" and venta:
        llave = "de_mas" if diferencia > 0 else "de_menos"
        huecos["diferencia"] = _pesos(abs(diferencia))
        huecos["umbral"] = _pesos(max(100, dict(VENTAS)[venta] // 200))
    else:
        llave = regla + ("" if not otras else "_uno" if len(otras) == 1 else "_varios")
    return llave, textos[llave].format(**huecos)


def _facturas(momento: dict) -> list[tuple[str, int]]:
    """Las que se ven en la página, en su orden y en centavos."""
    return [(clave, round(float(importe.replace(",", "")) * 100)) for clave, importe in momento["facturas"]]


def test_la_pagina_decide_lo_mismo_que_el_motor(visitar) -> None:
    casos = _casos(3_000)
    en_la_pagina = visitar("", f"repartirEnLaPagina({json.dumps(casos)})")
    reglas, distintos = set(), 0
    for (facturas, ventas), (tally, comun) in zip(casos, en_la_pagina, strict=True):
        esperado = _tally(facturas, ventas)
        assert tally == esperado, (facturas, ventas)
        assert comun == _comun(facturas, ventas), (facturas, ventas)
        reglas |= {(regla, venta is not None) for regla, venta, _, _ in esperado.values()}
        distintos += comun != _conciliadas(esperado)
    una_o_varias = itertools.product(("REPORTE_YA_CONCILIADO", "FUERA_DE_TOLERANCIA"), (True, False))
    assert reglas == {("EXACTA", True), ("EN_TOLERANCIA", True), ("EMPATE", False), *una_o_varias}
    assert distintos > 500


def test_en_los_120_ordenes_tally_da_una_sola_respuesta_y_el_programa_comun_doce(quieta) -> None:
    assert (_respuestas(_comun, FACTURAS), _respuestas(_tally, FACTURAS)) == (12, 1)

    inicio, final = quieta("?lang=es", "todos")["momentos"]

    assert inicio["palitos"] == [1, 1] and final["palitos"] == [12, 1]
    assert final["cuentas"] == ["12 respuestas distintas", "Una sola respuesta"]
    assert final["tally"] == inicio["tally"]


def test_revolver_no_repite_un_orden_hasta_que_ya_salieron_todos(quieta) -> None:
    *antes, ultimo = quieta("?lang=es", *["revolver"] * 119)["momentos"]
    assert len({str(m["facturas"]) for m in [*antes, ultimo]}) == 120
    assert ultimo["palitos"] == [12, 1]
    assert ultimo["estado"].startswith("Ésos son todos") and not antes[-1]["estado"].startswith("Ésos")


PASOS = ["revolver", ["A", "4100.01"], ["A", "3,900"], ["A", "7007.50"], ["C", "3985"], ["B", "4007.5"],
         ["E", "4007.5"], ["C", "1"], ["D", "1"], ["E", "abc"], "revolver"]


@pytest.mark.parametrize("idioma", ["es", "en"])
def test_la_pagina_muestra_lo_que_decide_el_motor_y_por_que(quieta, idioma) -> None:
    visita = quieta(f"?lang={idioma}", *PASOS)
    textos, dichas = visita["textos"][idioma], set()
    assert len(visita["momentos"]) == len(PASOS) + 1
    for momento in visita["momentos"]:
        facturas = _facturas(momento)
        decisiones, comun = _tally(facturas, VENTAS), _comun(facturas, VENTAS)
        conciliadas = _conciliadas(decisiones)
        for lado, reparto, resto in (("otro", comun, "sobran"), ("tally", conciliadas, "persona")):
            suyas = {v: "".join(sorted(f for f in reparto if reparto[f] == v)) for v in [*dict(VENTAS), None]}
            assert momento[lado] == [[venta or textos[resto], letras] for venta, letras in suyas.items()]
        assert momento["hilos"] == [sum(v is not None for v in r.values()) for r in (comun, conciliadas)]
        esperados = {f: _motivo(f, d, dict(facturas), textos, idioma) for f, d in sorted(decisiones.items())
                     if d[0] not in CONCILIAN}
        assert momento["motivos"] == [[f, frase] for f, (_, frase) in esperados.items()]
        dichas |= {llave for llave, _ in esperados.values()}
    assert dichas == {llave for llave in textos if re.match("[A-Z]|de_m", llave)}


def test_un_importe_nuevo_empieza_la_cuenta_otra_vez(quieta) -> None:
    sin_rivales = [["C", "1"], ["E", "1"], ["B", "1"]]
    visita = quieta("?lang=es", "todos", ["E", "4008.01"], "todos", *sin_rivales, "todos")
    textos, momentos = visita["textos"]["es"], visita["momentos"]
    assert [m["palitos"][0] for m in momentos] == [1, 12, 1, 12, 1, 1, 1, 1]
    assert {m["palitos"][1] for m in momentos} == {1}
    assert momentos[2]["estado"] == textos["estado_importe"]
    assert momentos[-1]["estado"] == textos["estado_todos_igual"]


def test_cambiar_de_idioma_no_borra_lo_probado(quieta) -> None:
    visita = quieta("?lang=es", ["E", "4100"], "revolver", "todos", "idioma", 300, "idioma")    # sin recargar
    textos, (*_, antes, _, despues, regreso) = visita["textos"], visita["momentos"]
    assert (despues["idioma"], despues["direccion"]) == ("en", "?lang=en")
    for dato in ("facturas", "palitos", "hilos"):
        assert antes[dato] == despues[dato]
    k = _respuestas(_comun, _facturas(antes))
    assert antes["palitos"] == [k, 1] and despues["estado"] == textos["en"]["estado_todos"].format(k=k)
    assert [e.split()[-1] for e in despues["etiquetas"]] == [clave for clave, _ in despues["facturas"]]
    assert all(e.startswith("Amount") for e in despues["etiquetas"])
    assert regreso == antes


def test_todo_esta_en_los_dos_idiomas(quieta) -> None:
    visita = quieta("?lang=constructor", "idioma")            # un idioma que no existe no rompe nada
    textos = visita["textos"]
    es, en = ({llave: sorted(re.findall(r"\{\w+\}", frase)) for llave, frase in textos[idioma].items()}
              for idioma in ("es", "en"))
    assert es == en
    assert {m["idioma"] for m in visita["momentos"]} == {"es", "en"}
    for momento in visita["momentos"]:
        assert len(momento["traducidos"]) > 20
        assert all(frase == textos[momento["idioma"]][llave] for llave, frase in momento["traducidos"])


def test_probar_todos_se_detiene_si_cambias_un_importe_y_si_no_llega_al_final(visitar) -> None:
    """Con animación, los 120 órdenes tardan unos segundos y se puede hacer otra cosa a la mitad."""
    pasos = ["todos", 300, ["E", "4008.01"], 300, "todos", 300, "revolver", 600, "todos", 9_000]
    visita = visitar("?lang=es", f"visitarDemo(...{json.dumps(pasos)})")
    textos, m = visita["textos"]["es"], visita["momentos"]
    assert m[1]["estado"] == m[2]["estado"] == textos["estado_probando"] and m[2]["palitos"][0] > 1
    assert m[3]["estado"] == textos["estado_importe"] and m[4] == m[3]
    assert m[7]["estado"].startswith("Órdenes probados") and m[8] == m[7]
    assert m[-1]["estado"] == textos["estado_todos"].format(k=12) and m[-1]["palitos"] == [12, 1]
