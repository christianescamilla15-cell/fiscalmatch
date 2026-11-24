"""Carga del reporte de venta del periodo: cuadre interno, idempotencia y conflictos.

El sistema de ventas manda, por periodo, un ENCABEZADO (total de comisión y número de líneas) y las LÍNEAS
(una por agencia). Antes de guardar nada:

* `descuadres_del_reporte()` (pura) exige que la suma de las líneas sea el total declarado y que el número de
  líneas sea el declarado. Si no cuadra, se rechaza el reporte completo: un archivo truncado o duplicado no
  entra a medias.
* La `huella` (sha256 del contenido canónico) hace la carga idempotente: el mismo reporte recargado, aunque
  cambie su referencia o el orden de las líneas, devuelve la carga original y no duplica nada.
* Una línea de una agencia que YA tiene comisión en el periodo (de otra carga) es un conflicto: el reporte se
  rechaza completo. Corregir o reemplazar una comisión que quizá ya se concilió no lo decide una carga, y así
  la suma de las líneas del periodo siempre es la suma de lo que declararon sus cargas.

No hace commit: la transacción la cierra quien llama.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.models import CargaReporteVenta, ReporteVenta

RE_PERIODO = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-P[12]$")


class ReporteDescuadrado(ValueError):
    """El reporte no cuadra consigo mismo (líneas contra encabezado): no se guardó nada."""

    def __init__(self, descuadres: list[str]) -> None:
        super().__init__("; ".join(descuadres))
        self.descuadres = descuadres


class ReporteEnConflicto(ValueError):
    """Alguna línea contradice una comisión ya cargada del periodo: no se guardó nada."""

    def __init__(self, conflictos: list[str]) -> None:
        super().__init__("; ".join(conflictos))
        self.conflictos = conflictos


@dataclass(frozen=True)
class LineaReporte:
    rfc_agencia: str
    comision_centavos: int
    boletos: int = 0


@dataclass(frozen=True)
class ReporteDeclarado:
    periodo: str
    total_declarado_centavos: int
    lineas_declaradas: int
    lineas: tuple[LineaReporte, ...]
    referencia: str = ""


@dataclass(frozen=True)
class ResultadoCarga:
    carga: CargaReporteVenta
    #: False si el mismo reporte ya estaba cargado (no se tocó nada).
    nueva: bool


def _rfc(linea: LineaReporte) -> str:
    return linea.rfc_agencia.strip().upper()


def descuadres_del_reporte(reporte: ReporteDeclarado) -> list[str]:
    """Cuadres internos del reporte. Vacía si cuadra; si no, un motivo legible por descuadre."""
    descuadres = []
    if not RE_PERIODO.match(reporte.periodo.strip()):
        descuadres.append(f"El periodo '{reporte.periodo}' no tiene la forma AAAA-MM-P1 / AAAA-MM-P2.")
    suma = sum(linea.comision_centavos for linea in reporte.lineas)
    if suma != reporte.total_declarado_centavos:
        descuadres.append(
            f"Las {len(reporte.lineas)} línea(s) suman {suma} centavos y el encabezado declara "
            f"{reporte.total_declarado_centavos} (diferencia de {reporte.total_declarado_centavos - suma})."
        )
    if len(reporte.lineas) != reporte.lineas_declaradas:
        descuadres.append(
            f"Llegaron {len(reporte.lineas)} línea(s) y el encabezado declara {reporte.lineas_declaradas}."
        )
    repetidas = sorted(rfc for rfc, n in Counter(_rfc(linea) for linea in reporte.lineas).items() if n > 1)
    if repetidas:
        descuadres.append(f"Agencia(s) con más de una línea en el periodo: {', '.join(repetidas)}.")
    negativas = sorted(_rfc(linea) for linea in reporte.lineas if linea.comision_centavos < 0)
    if negativas:
        descuadres.append(f"Comisión negativa para: {', '.join(negativas)}.")
    return descuadres


def huella_del_reporte(reporte: ReporteDeclarado) -> str:
    """sha256 del contenido canónico: periodo, total, número de líneas y líneas ordenadas por RFC.

    La referencia NO entra: el mismo contenido con otro nombre de archivo es el mismo reporte.
    """
    lineas = sorted(f"{_rfc(linea)}|{linea.comision_centavos}|{linea.boletos}" for linea in reporte.lineas)
    encabezado = [reporte.periodo.strip(), str(reporte.total_declarado_centavos)]
    canonico = "\n".join([*encabezado, str(reporte.lineas_declaradas), *lineas])
    return hashlib.sha256(canonico.encode("utf-8")).hexdigest()


def _ya_cargada(db: Session, huella: str) -> CargaReporteVenta | None:
    return db.scalar(select(CargaReporteVenta).where(CargaReporteVenta.huella == huella))


def cargar_reporte(db: Session, reporte: ReporteDeclarado, *, actor: str) -> ResultadoCarga:
    """Guarda el reporte si cuadra, no contradice lo cargado y no estaba ya (sin commit).

    Lanza `ReporteDescuadrado` o `ReporteEnConflicto` sin haber escrito nada. Dos cargas SIMULTÁNEAS del
    mismo reporte: la llave única de la huella (y la de periodo+agencia) deja pasar a una; la otra
    deshace su transacción y devuelve la carga ganadora como «ya cargada».
    """
    descuadres = descuadres_del_reporte(reporte)
    if descuadres:
        raise ReporteDescuadrado(descuadres)

    periodo = reporte.periodo.strip()
    huella = huella_del_reporte(reporte)
    previa = _ya_cargada(db, huella)
    if previa is not None:
        return ResultadoCarga(carga=previa, nueva=False)

    existentes = {
        r.rfc_agencia.strip().upper(): r
        for r in db.scalars(select(ReporteVenta).where(ReporteVenta.periodo == periodo))
    }
    conflictos = [
        f"{_rfc(linea)} ya tiene en {periodo} una comisión de {existentes[_rfc(linea)].comision_centavos} "
        f"centavos (reporte {existentes[_rfc(linea)].referencia or existentes[_rfc(linea)].id}); "
        f"este reporte trae {linea.comision_centavos}"
        for linea in reporte.lineas
        if _rfc(linea) in existentes
    ]
    if conflictos:
        raise ReporteEnConflicto(conflictos)

    carga = CargaReporteVenta(
        periodo=periodo,
        referencia=reporte.referencia[:60],
        huella=huella,
        lineas_declaradas=reporte.lineas_declaradas,
        total_declarado_centavos=reporte.total_declarado_centavos,
        cargada_por=actor,
    )
    db.add(carga)
    for linea in reporte.lineas:
        db.add(ReporteVenta(periodo=periodo, rfc_agencia=_rfc(linea),
                            comision_centavos=linea.comision_centavos, boletos=linea.boletos,
                            referencia=reporte.referencia[:60]))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        ganadora = _ya_cargada(db, huella)
        if ganadora is None:
            raise
        return ResultadoCarga(carga=ganadora, nueva=False)
    return ResultadoCarga(carga=carga, nueva=True)
