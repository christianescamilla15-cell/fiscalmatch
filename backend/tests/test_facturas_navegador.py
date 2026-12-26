"""«Concilia tus facturas» (`demo/facturas/`): `app.carpeta`, corriendo en el navegador, contra el comando.

El motor lo arma `despliegue/motor_navegador.py` (baja el intérprete). Sin él, en local estas pruebas
se saltan; en el CI es obligatorio.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import navegador
import pytest
from golden import generar_lote as lote

from app.carpeta import main

from apoyo import RAIZ_REPO, RFC_ALFA, RFC_RECEPTOR, xml_cfdi

DEMO = RAIZ_REPO / "demo"
LOTE = Path(__file__).parent / "golden" / "lote_2026_09"
EJEMPLO = RAIZ_REPO / "ejemplo" / "esperado.csv"
HOJA = f"rfc,fecha,importe,clave\n{RFC_ALFA},2026-09-02,10000,Cancún\n{RFC_ALFA},2026-09-02,5000,Lima\n"


def _modulo(ruta: Path):
    especificacion = importlib.util.spec_from_file_location(ruta.stem, ruta)
    modulo = importlib.util.module_from_spec(especificacion)
    especificacion.loader.exec_module(modulo)
    return modulo


motor = _modulo(RAIZ_REPO / "despliegue" / "motor_navegador.py")
puente = _modulo(DEMO / "facturas" / "puente.py")

VISITANTE = """
// Lo que se baja se guarda al crearse: después la CSP no deja leerlo, porque sólo permite el propio sitio.
const crear = URL.createObjectURL;
let bajado;
URL.createObjectURL = (archivo) => { bajado = archivo; return crear.call(URL, archivo); };
const $ = (id) => document.getElementById(id);
const espera = async (listo) => { while (!listo()) await new Promise((sigue) => setTimeout(sigue, 50)); };
const poner = (id, ...archivos) => {
  const caja = new DataTransfer();
  for (const [nombre, texto] of archivos) caja.items.add(new File([texto], nombre));
  $(id).files = caja.files;
  $(id).dispatchEvent(new Event('change', { bubbles: true }));
};
const terminar = async () => {
  await espera(() => !$('conciliar').disabled && !/\\.\\.\\.|…|MB/.test($('estado').textContent));
  return {
    idioma: document.documentElement.lang,
    estado: $('estado').textContent,
    titulo: $('titulo-resultado').textContent,
    conteo: [...$('conteo').children].map((n) => [n.dataset.cual, Number(n.firstChild.textContent)]),
    filas: [...$('renglones').children].map((f) => [...f.children].map((c) => c.textContent)),
    csv: bajado && $('bajar').href.startsWith('blob:') && await bajado.text(),
    foco: document.activeElement.id,
  };
};
const conciliar = () => { $('conciliar').click(); return terminar(); };
const ejemplo = () => { $('ejemplo').click(); return terminar(); };
"""


@pytest.fixture(scope="module")
def visitar(tmp_path_factory):
    if navegador.CHROME is None or not (motor.MOTOR / "tally.json").is_file():
        falta = "falta Chrome o el motor del navegador (python3 despliegue/motor_navegador.py)"
        assert not os.environ.get("CI"), falta
        pytest.skip(falta)
    motor.main()          # con lo que diga hoy backend/app, no con lo que se armó otro día

    def _visitar(guion: str, consulta: str = "facturas/?lang=es"):
        pedidos: list[str] = []
        visto, errores = navegador.visitar(DEMO, consulta, f"(async () => {{ {VISITANTE}\n{guion} }})()",
                                           tmp_path_factory.mktemp("chrome"), pedidos=pedidos)
        assert errores == []
        return visto, pedidos

    return _visitar


def test_la_pagina_contesta_lo_mismo_que_el_comando(visitar, tmp_path):
    """El lote de comparación entero: el CSV que baja el visitante es el mismo que escribe la terminal."""
    salida = tmp_path / "resultado.csv"
    main([str(LOTE / "cfdis"), str(EJEMPLO), "--receptor", RFC_RECEPTOR, "--cp", lote.CP_RECEPTOR,
          "--salida", str(salida)])
    visto, _ = visitar("return ejemplo();")
    # La página abre un ZIP: el archivo lleva delante el nombre del paquete.
    assert visto["csv"].replace("ejemplo/", "") == salida.read_text(encoding="utf-8-sig")
    renglones = visto["csv"].count("\n") - 1
    assert dict(visto["conteo"])["todas"] == len(visto["filas"]) == renglones > 33
    assert visto["titulo"].startswith("33 facturas") and visto["foco"] == "titulo-resultado"


def test_ya_cargado_el_motor_la_pagina_no_pide_nada_mas(visitar):
    """Lo que promete la página: después de cargar se puede conciliar sin internet, y nada se envía nunca."""
    xml = xml_cfdi(subtotal_centavos=1_000_000, uuid="11111111-2222-4333-8444-555555555555")
    guion = f"""
      await ejemplo();
      await fetch('/?ya-cargo');
      poner('facturas', ['mía.xml', {json.dumps(xml)}]);
      poner('hoja', ['hoja.csv', {json.dumps(HOJA)}]);
      $('receptor').value = {json.dumps(RFC_RECEPTOR.lower())};
      $('cp').value = '';
      return conciliar();
    """
    visto, pedidos = visitar(guion)
    assert [f[:2] + f[4:5] for f in visto["filas"]] == [["Venta sin factura", "", "Lima"],
                                                        ["Conciliada", "mía.xml", "Cancún"]]
    assert visto["titulo"] == "1 factura, 1 sin pendientes"
    assert pedidos[-1] == "GET /?ya-cargo", "después de cargar el motor, la página volvió a pedir algo"
    assert all(p.startswith("GET ") for p in pedidos)


def test_lo_que_falta_o_esta_mal_se_dice_y_no_se_concilia(visitar):
    xml = xml_cfdi()
    guion = f"""
      const dicho = [];
      const intenta = async () => {{
        const {{ estado, foco }} = await conciliar();
        dicho.push([estado, foco]);
      }};
      await intenta();
      poner('facturas', ['a.xml', {json.dumps(xml)}], ['notas.txt', 'no es factura']);
      const elegido = $('elegido-facturas').textContent;
      await intenta();
      poner('hoja', ['mala.csv', 'rfc,monto\\nX,1\\n']);
      await intenta();
      $('receptor').value = {json.dumps(RFC_RECEPTOR)};
      await intenta();
      poner('hoja', ['buena.csv', {json.dumps(HOJA)}]);
      $('tolerancia').value = 'poquito';
      await intenta();
      return [elegido, $('resultado').hidden, dicho];
    """
    (elegido, oculto, dicho), _ = visitar(guion)
    assert elegido == "a.xml" and oculto
    assert [foco for _, foco in dicho[:3]] == ["facturas", "hoja", "receptor"]
    assert "falta la columna importe, fecha" in dicho[3][0] and "van con números" in dicho[4][0]


def test_la_pagina_en_ingles_y_sus_textos_completos(visitar):
    guion = """
      const { TEXTOS } = await import('/facturas/textos.mjs');
      const antes = await ejemplo();
      $('idioma').click();
      const despues = await terminar();
      const puestos = [...document.querySelectorAll('[data-t]')].map((n) => [n.dataset.t, n.textContent]);
      return [TEXTOS, antes, despues, puestos];
    """
    (textos, antes, despues, puestos), _ = visitar(guion, "facturas/?lang=es")
    huecos = {i: {c: sorted(re.findall(r"\{\w+\}", t)) for c, t in textos[i].items()} for i in ("es", "en")}
    assert huecos["es"] == huecos["en"]
    assert despues["idioma"] == "en" and despues["titulo"].startswith("33 invoices")
    assert (despues["conteo"], despues["csv"]) == (antes["conteo"], antes["csv"])
    assert len(puestos) > 30 and all(texto == textos["en"][clave] for clave, texto in puestos)


# -- el puente, sin navegador --------------------------------------------------------------------------------
def _pedir(lugar: Path, facturas: dict[str, bytes], hoja: str = HOJA, **pedido) -> dict:
    for nombre, contenido in facturas.items():
        ruta = lugar / "facturas" / nombre
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_bytes(contenido)
    (lugar / "esperado.csv").write_text(hoja, encoding="utf-8")
    return json.loads(puente.conciliar(str(lugar), json.dumps({"receptor": RFC_RECEPTOR} | pedido)))


def _zip(**archivos: str) -> bytes:
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as z:
        for nombre, texto in archivos.items():
            z.writestr(nombre, texto)
    return salida.getvalue()


def test_un_zip_se_abre_dentro_de_su_carpeta_y_solo_saca_los_xml(tmp_path):
    paquete = _zip(**{"sat/a.xml": xml_cfdi(), "../../fuera.xml": xml_cfdi(folio="2"),
                      "/raiz.XML": xml_cfdi(folio="3"), "leeme.txt": "x", "__MACOSX/sat/._a.xml": "basura"})
    respuesta = _pedir(tmp_path, {"sat.zip": paquete})
    assert sorted(r["archivo"] for r in respuesta["renglones"] if r["archivo"]) == [
        "sat/fuera.xml", "sat/raiz.XML", "sat/sat/a.xml"]
    assert not list(tmp_path.glob("*.xml")) and not list(tmp_path.parent.glob("fuera.xml"))


def _con_contrasena(paquete: bytes) -> bytes:
    """El mismo ZIP con la marca de «cifrado» en sus dos encabezados (zipfile los lee, no los escribe)."""
    marcado = bytearray(paquete)
    marcado[paquete.index(b"PK\x03\x04") + 6] |= 1
    marcado[paquete.index(b"PK\x01\x02") + 8] |= 1
    return bytes(marcado)


@pytest.mark.parametrize(("nombre", "contenido", "dice"), [
    ("sat.zip", _con_contrasena(_zip(**{"a.xml": xml_cfdi()})), "sat.zip: tiene contraseña"),
    ("roto.zip", b"esto no es un zip", "roto.zip: no es un ZIP"),
    ("nada.zip", _zip(**{"leeme.txt": "x"}), "No hay ningún XML"),
])
def test_un_zip_que_no_sirve_se_explica(tmp_path, nombre, contenido, dice):
    assert dice in _pedir(tmp_path, {nombre: contenido})["error"]


def test_un_zip_que_al_abrirse_llena_la_memoria_no_se_abre(tmp_path, monkeypatch):
    monkeypatch.setattr(puente, "MAXIMO_POR_ZIP", 100)
    assert "demasiado grande" in _pedir(tmp_path, {"bomba.zip": _zip(**{"a.xml": "x" * 101})})["error"]


def test_las_opciones_de_la_pagina_son_las_del_comando(tmp_path):
    """Con $51 de más en una venta de $10,000: $60 lo perdonan y 1 % también; lo normal ($1 o 0.5 %), no."""
    cfdi = {"a.xml": xml_cfdi(subtotal_centavos=1_005_100).encode()}
    def resultado(**opciones) -> str:
        return next(r["resultado"] for r in _pedir(tmp_path, cfdi, **opciones)["renglones"] if r["archivo"])
    assert resultado() == "A REVISIÓN"
    assert resultado(tolerancia="60") == resultado(porcentaje="1") == "CONCILIADA"
    assert resultado(tolerancia="60", cp="99999") == "RECHAZADA"
    otra_quincena = HOJA.replace("2026-09-02", "2026-10-20")
    respuesta = _pedir(tmp_path, {"a.xml": xml_cfdi().encode()}, otra_quincena, sin_quincena=True)
    assert "CONCILIADA" in {r["resultado"] for r in respuesta["renglones"]}
    for malo in ("mucho", "NaN", "-1"):
        assert "van con números" in _pedir(tmp_path, cfdi, tolerancia=malo)["error"]


def test_viaja_todo_lo_que_importa_el_motor_y_nada_mas():
    """Un módulo nuevo en `app.carpeta` que no viaje dejaría la página publicada sin arrancar."""
    codigo = ("import app.carpeta, sys, json; print(json.dumps(sorted(n.replace('.', '/') + '.py' "
              "for n, m in sys.modules.items() if n.startswith('app.') and m.__file__)))")
    salida = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ_REPO / "backend", check=True,
                            capture_output=True, text=True)
    assert json.loads(salida.stdout) == sorted(motor.MODULOS)
