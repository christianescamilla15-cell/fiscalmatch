"""Lo que la página le pide al motor. Corre en el navegador del visitante, con los archivos que eligió.

La página deja las facturas en `<lugar>/facturas` y la hoja en `<lugar>/esperado.csv`. Aquí se abren los ZIP,
se llama a `app.carpeta` (la misma que corre en la terminal) y se contesta con los renglones y con el CSV.
"""
from __future__ import annotations

import json
import zipfile
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath

from app.carpeta import HojaInvalida, Receptor, escribir, leer_esperado, revisar
from app.services.conciliacion import ReglasConciliacion

MAXIMO_POR_ZIP = 300_000_000     # abierto: para que un ZIP hecho con mala fe no se acabe la memoria


def _abrir(paquete: Path) -> None:
    """Saca los XML del ZIP a una carpeta con su nombre; lo demás se ignora."""
    try:
        with zipfile.ZipFile(paquete) as contenido:
            xmls = [x for x in contenido.infolist()
                    if x.filename.lower().endswith(".xml") and "__MACOSX" not in x.filename]
            if sum(x.file_size for x in xmls) > MAXIMO_POR_ZIP:
                raise HojaInvalida(f"{paquete.name}: es demasiado grande para abrirlo aquí")
            for x in xmls:
                partes = PurePosixPath(x.filename.replace("\\", "/")).parts
                destino = paquete.with_suffix("").joinpath(*(p for p in partes if p not in ("/", "..")))
                destino.parent.mkdir(parents=True, exist_ok=True)
                destino.write_bytes(contenido.read(x))
    except zipfile.BadZipFile:
        raise HojaInvalida(f"{paquete.name}: no es un ZIP, o está dañado") from None
    except RuntimeError:          # así avisa zipfile que el archivo pide contraseña
        raise HojaInvalida(f"{paquete.name}: tiene contraseña; ábrelo y elige los XML") from None


def _numero(texto: str | None, de_siempre: str) -> Decimal:
    numero = Decimal(texto or de_siempre)
    if not numero.is_finite() or numero < 0:
        raise InvalidOperation
    return numero


def conciliar(lugar: str, pedido: str) -> str:
    """`pedido` y la respuesta son JSON. La respuesta trae `error`, o `renglones` y `csv`."""
    base, p = Path(lugar), json.loads(pedido)
    try:
        for paquete in sorted((base / "facturas").rglob("*")):
            if paquete.is_file() and paquete.suffix.lower() == ".zip":
                _abrir(paquete)
        por_quincena = not p.get("sin_quincena")
        ventas = leer_esperado(base / "esperado.csv", por_quincena=por_quincena)
        reglas = ReglasConciliacion(int(_numero(p.get("tolerancia"), "1") * 100),
                                    _numero(p.get("porcentaje"), "0.5") / 100,
                                    tasa_iva=_numero(p.get("iva"), "16") / 100)
        receptor = Receptor(p["receptor"], *(p.get(c) or None for c in ("nombre", "regimen", "cp")))
        renglones = revisar(base / "facturas", ventas, receptor, reglas, por_quincena=por_quincena)
    except HojaInvalida as error:
        return json.dumps({"error": str(error)}, ensure_ascii=False)
    except InvalidOperation:
        return json.dumps({"error": "La tolerancia y el IVA van con números, como 1.00 o 16"},
                          ensure_ascii=False)
    if not any(r.archivo for r in renglones):
        return json.dumps({"error": "No hay ningún XML en lo que elegiste"}, ensure_ascii=False)
    escribir(renglones, base / "resultado.csv")
    return json.dumps({
        "renglones": [{c: str(v) if isinstance(v, Decimal) else v for c, v in asdict(r).items()}
                      for r in renglones],
        "csv": (base / "resultado.csv").read_text(encoding="utf-8-sig"),
    }, ensure_ascii=False)
