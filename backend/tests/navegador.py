"""Un Chrome sin ventana que ve la demo como la ve un visitante, con los encabezados con los que se publica.

Chrome recibe órdenes por los descriptores 3 y 4 (`--remote-debugging-pipe`), un JSON por mensaje: no hay nada
que instalar. No puede resolver ningún nombre, así que tampoco sale de la máquina.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

CHROME = shutil.which("google-chrome") or shutil.which("chromium")
LIMITE_S = 60


class _Publicada(SimpleHTTPRequestHandler):
    """Sirve la carpeta con los encabezados de su `vercel.json`: la página corre bajo su propia CSP."""

    def end_headers(self) -> None:
        reglas = json.loads((Path(self.directory) / "vercel.json").read_text(encoding="utf-8"))["headers"]
        ruta = urlsplit(self.path).path
        for regla in reglas:
            if re.fullmatch(regla["source"], ruta):
                for encabezado in regla["headers"]:
                    self.send_header(encabezado["key"], encabezado["value"])
        super().end_headers()

    def log_message(self, *_) -> None:
        """Lo que pide la página es ruido en la salida de las pruebas."""

    def log_request(self, *_) -> None:
        self.server.pedidos.append(f"{self.command} {self.path}")


@contextmanager
def _servir(carpeta: Path, pedidos: list[str]) -> Iterator[str]:
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(_Publicada, directory=str(carpeta))) as servidor:
        servidor.pedidos = pedidos
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{servidor.server_port}/"
        servidor.shutdown()


@contextmanager
def _chrome(perfil: Path, *opciones: str) -> Iterator[tuple[Callable[..., dict], list[dict]]]:
    """Entrega `pedir(metodo, **parametros)` y la lista de todo lo que ha dicho Chrome."""
    chrome = subprocess.Popen(
        ["sh", "-c", 'exec "$@" 3<&0 4>&1 >/dev/null 2>&1', "sh", CHROME, "--headless=new",
         "--remote-debugging-pipe", f"--user-data-dir={perfil}", "--no-first-run",
         "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
         *opciones, "about:blank"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    limite = threading.Timer(LIMITE_S, chrome.kill)      # si se atora, su salida termina y la prueba falla
    limite.start()
    dicho: list[dict] = []
    sesion: dict[str, str] = {}

    def mensajes() -> Iterator[dict]:
        resto = b""
        while trozo := chrome.stdout.read1():
            *completos, resto = (resto + trozo).split(b"\0")
            yield from map(json.loads, completos)
        raise AssertionError(f"Chrome se cerró, o tardó más de {LIMITE_S} s")

    pendientes = mensajes()

    def pedir(metodo: str, hasta: str | None = None, **parametros) -> dict:
        numero = len(dicho) + 1
        orden = {"id": numero, "method": metodo, "params": parametros, **sesion}
        chrome.stdin.write(json.dumps(orden).encode() + b"\0")
        chrome.stdin.flush()
        respuesta, llego = None, hasta is None
        while respuesta is None or not llego:
            dicho.append(mensaje := next(pendientes))
            respuesta = mensaje if mensaje.get("id") == numero else respuesta
            llego = llego or mensaje.get("method") == hasta
        return respuesta["result"]

    try:
        pagina = pedir("Target.createTarget", url="about:blank")["targetId"]
        sesion["sessionId"] = pedir("Target.attachToTarget", targetId=pagina, flatten=True)["sessionId"]
        yield pedir, dicho
    finally:
        limite.cancel()
        chrome.kill()
        chrome.communicate()


def visitar(carpeta: Path, consulta: str, guion: str, perfil: Path,
            *opciones: str, pedidos: list[str] | None = None) -> tuple[object, list[str]]:
    """Abre la página, corre el guion y devuelve lo que contestó y los errores de la consola.

    En `pedidos` queda, en orden, todo lo que la página le pidió al servidor."""
    pedidos = [] if pedidos is None else pedidos
    with _servir(carpeta, pedidos) as raiz, _chrome(perfil, *opciones) as (pedir, dicho):
        for dominio in ("Page", "Runtime", "Log"):
            pedir(f"{dominio}.enable")
        pedir("Page.navigate", hasta="Page.loadEventFired", url=raiz + consulta)
        visto = pedir("Runtime.evaluate", expression=guion, awaitPromise=True, returnByValue=True)
        assert "exceptionDetails" not in visto, visto["exceptionDetails"]
        errores = [m["params"]["entry"]["text"] for m in dicho
                   if m.get("method") == "Log.entryAdded" and m["params"]["entry"]["level"] == "error"]
        errores += [m["params"]["exceptionDetails"]["exception"]["description"] for m in dicho
                    if m.get("method") == "Runtime.exceptionThrown"]
        return visto["result"]["value"], errores
