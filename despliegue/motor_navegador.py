#!/usr/bin/env python3
"""Deja en demo/facturas/motor/ lo que «Concilia tus facturas» necesita para correr el motor en el navegador.

    python3 despliegue/motor_navegador.py

- El intérprete (Pyodide: Python compilado a WebAssembly) y SQLAlchemy, de su CDN. Cada archivo se compara con
  la huella escrita aquí; si no coincide, no se publica nada.
- El código del motor tal cual está en `backend/app`: es el mismo que usa el portal, no una copia aparte.
- Un ejemplo para probar: las facturas inventadas del lote de comparación y su hoja.
"""
from __future__ import annotations

import hashlib
import json
import sys
import urllib.request
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
PAGINA = RAIZ / "demo" / "facturas"
MOTOR = PAGINA / "motor"
LOTE = RAIZ / "backend" / "tests" / "golden" / "lote_2026_09" / "cfdis"

PYODIDE = "314.0.8"
CDN = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE}/full/"
HUELLAS = {
    "pyodide.mjs": "1bb8cc14f9405aaa7cd4e00c12edd0a8539de9cc026618d6ee5a9663f367dc70",
    "pyodide.asm.mjs": "22514b8be6980e28a02c8b1d6387ce8dfe666fc4edf8d547cff5dce29ff4d972",
    "pyodide.asm.wasm": "e14d49ceca9b4a0e274ea918f3a898de2d3880b6e5573a6cfe1a2267ecc70329",
    "python_stdlib.zip": "2bd3394a145bfbbe5bbc9d9d6ab9136abbb986c6fef6c142b3a2962227aa5c28",
    "pyodide-lock.json": "5dc2fc119108bc148c7457dc86e7675b5c87e1cafd420b9c34c1eaef7b36c010",
    "sqlalchemy-2.0.48-cp314-cp314-pyemscripten_2026_0_wasm32.whl":
        "e12ade7bb0e2746d59fddb40ed0a26caf70d2d3bb483e2e022850939322c5105",
    "typing_extensions-4.15.0-py3-none-any.whl":
        "4fec68770a05408e668a4fa53d6bf4f0f684b9dacf820c7c5d6e97d3ad225e29",
}
# Lo que importa `app.carpeta`. Si algún día importa algo más, backend/tests/test_facturas_navegador.py falla.
MODULOS = ("app/domain/models.py", "app/services/conciliacion.py", "app/services/validacion.py",
           "app/carpeta.py")


def _bajar(nombre: str, huella: str, carpeta: Path) -> None:
    destino = carpeta / nombre
    if destino.is_file() and hashlib.sha256(destino.read_bytes()).hexdigest() == huella:
        return
    # La dirección sale de las constantes de arriba, nunca de fuera, y lo bajado se compara con su huella.
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
    with urllib.request.urlopen(CDN + nombre, timeout=60) as respuesta:
        contenido = respuesta.read()
    if hashlib.sha256(contenido).hexdigest() != huella:
        sys.exit(f"{CDN}{nombre}: no es el archivo esperado (su huella no coincide)")
    destino.write_bytes(contenido)


def codigo() -> dict[str, str]:
    """El motor que viaja a la página: {ruta: texto}."""
    archivos = {m: (RAIZ / "backend" / m).read_text(encoding="utf-8") for m in MODULOS}
    return archivos | {"puente.py": (PAGINA / "puente.py").read_text(encoding="utf-8")}


def main() -> None:
    interprete = MOTOR / f"pyodide-{PYODIDE}"
    interprete.mkdir(parents=True, exist_ok=True)
    for nombre, huella in HUELLAS.items():
        _bajar(nombre, huella, interprete)
    manifiesto = {"pyodide": PYODIDE, "paquetes": ["sqlalchemy"], "archivos": codigo()}
    (MOTOR / "tally.json").write_text(json.dumps(manifiesto, ensure_ascii=False), encoding="utf-8")
    with zipfile.ZipFile(MOTOR / "ejemplo.zip", "w", zipfile.ZIP_DEFLATED) as ejemplo:
        for xml in sorted(LOTE.glob("*.xml")):
            entrada = zipfile.ZipInfo(xml.name, (2026, 9, 30, 0, 0, 0))      # siempre el mismo ZIP
            ejemplo.writestr(entrada, xml.read_bytes(), zipfile.ZIP_DEFLATED)
    (MOTOR / "ejemplo.csv").write_bytes((RAIZ / "ejemplo" / "esperado.csv").read_bytes())
    print(f"motor del navegador: Pyodide {PYODIDE}, {len(MODULOS)} módulos de backend/app")


if __name__ == "__main__":
    main()
