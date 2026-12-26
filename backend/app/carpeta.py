"""Concilia una carpeta de facturas contra una hoja con lo que se esperaba, sin portal ni base de datos.

    python -m app.carpeta facturas/ esperado.csv --receptor FMA240101AB1 --salida resultado.csv

Es la misma validación y el mismo reparto que usa el portal: aquí sólo se leen los archivos y se escribe la
respuesta. Nada sale del equipo. `esperado.csv` trae una venta por renglón: `rfc`, `importe` (antes de IVA) y
`fecha` o `quincena`; con `clave`, el resultado dice con cuál se concilió.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import astuple, dataclass, fields
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.domain.models import EstadoCfdi, ResultadoMatch
from app.services.conciliacion import (
    CandidatoReporte,
    CfdiEnCorrida,
    ReglasConciliacion,
    periodo_de,
    planear_corrida,
)
from app.services.validacion import (
    TIPOS_NO_CONCILIABLES,
    CfdiParseado,
    ErrorParseoCfdi,
    a_centavos,
    parsear_cfdi,
    validar,
)

CONCILIADA, A_REVISION, RECHAZADA = "CONCILIADA", "A REVISIÓN", "RECHAZADA"
NO_APLICA, ILEGIBLE, SIN_FACTURA = "NO APLICA", "ILEGIBLE", "SIN FACTURA"
BIEN = (CONCILIADA, NO_APLICA)
TODO_JUNTO = "todo"
_IMPORTE = re.compile(r"-?\$?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?")
_QUINCENA = re.compile(r"\d{4}-(0[1-9]|1[0-2])-P[12]")


class HojaInvalida(ValueError):
    """La hoja de lo esperado no se puede leer; el mensaje dice el renglón."""


@dataclass(frozen=True)
class Renglon:
    """Una línea del resultado. El orden de los campos es el de las columnas."""

    resultado: str
    archivo: str = ""
    uuid: str = ""
    rfc: str = ""
    importe: Decimal | None = None
    venta: str = ""
    diferencia: Decimal | None = None
    regla: str = ""
    motivo: str = ""


def _en_pesos(centavos: int) -> Decimal:
    return Decimal(centavos).scaleb(-2)


def _texto(ruta: Path) -> str:
    """UTF-8 o, si no lo es, lo que guarda Excel en Windows."""
    crudo = ruta.read_bytes()
    try:
        return crudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        return crudo.decode("cp1252", errors="replace")


def leer_esperado(ruta: Path, *, por_quincena: bool = True) -> list[CandidatoReporte]:
    lineas = _texto(ruta).splitlines()
    separador = ";" if lineas and lineas[0].count(";") > lineas[0].count(",") else ","
    hoja = csv.DictReader(lineas, delimiter=separador)
    hoja.fieldnames = [c.strip().lower() for c in hoja.fieldnames or []]
    cuando = "quincena" if "quincena" in hoja.fieldnames else "fecha"
    hacen_falta = ["rfc", "importe", cuando] if por_quincena else ["rfc", "importe"]
    if faltan := [c for c in hacen_falta if c not in hoja.fieldnames]:
        raise HojaInvalida(f"{ruta.name}: falta la columna {', '.join(faltan)}")
    ventas = []
    for i, fila in enumerate(hoja, start=1):
        donde = f"{ruta.name}, renglón {i}"
        dato = {c: (v or "").strip() for c, v in fila.items() if c is not None}
        importe = dato["importe"].replace(" ", "")
        if None in fila or not dato["rfc"] or not _IMPORTE.fullmatch(importe):
            raise HojaInvalida(f"{donde}: no se entiende (rfc «{dato['rfc']}», importe «{dato['importe']}»)")
        ventas.append(CandidatoReporte(
            id=i, periodo=_periodo(dato[cuando], donde) if por_quincena else TODO_JUNTO,
            rfc_agencia=dato["rfc"].upper(), clave=dato.get("clave") or f"renglón {i}",
            comision_centavos=a_centavos(re.sub("[$,]", "", importe), campo="importe"),
        ))
    if not ventas:
        raise HojaInvalida(f"{ruta.name}: no trae ninguna venta")
    return ventas


def _periodo(texto: str, donde: str) -> str:
    if _QUINCENA.fullmatch(texto):
        return texto
    try:
        return periodo_de(date.fromisoformat(texto))
    except ValueError:
        raise HojaInvalida(f"{donde}: «{texto}» no es una fecha como 2026-09-03 ni una quincena "
                           "como 2026-09-P1") from None


@dataclass(frozen=True)
class Receptor:
    """A nombre de quién deben venir las facturas. Lo que no se diga no se revisa."""

    rfc: str
    nombre: str | None = None
    regimen: str | None = None
    cp: str | None = None


def revisar(carpeta: Path, ventas: list[CandidatoReporte], receptor: Receptor,
            reglas: ReglasConciliacion | None = None, *, por_quincena: bool = True) -> list[Renglon]:
    """Un renglón por factura y uno por cada venta que nadie facturó."""
    reglas = reglas or ReglasConciliacion()
    registrados = {v.rfc_agencia for v in ventas}
    vistos: set[str] = set()
    salida: list[Renglon] = []
    pendientes: dict[str, tuple[str, CfdiParseado, CfdiEnCorrida]] = {}
    for ruta in sorted(p for p in carpeta.rglob("*") if p.suffix.lower() == ".xml" and p.is_file()):
        archivo = ruta.relative_to(carpeta).as_posix()
        try:
            xml = ruta.read_bytes().decode("utf-8-sig")
            cfdi = parsear_cfdi(xml)
        except UnicodeDecodeError:
            salida.append(Renglon(ILEGIBLE, archivo, motivo="el archivo no está en UTF-8"))
            continue
        except ErrorParseoCfdi as error:
            salida.append(Renglon(ILEGIBLE, archivo, motivo=str(error)))
            continue
        base = cfdi.subtotal_centavos - cfdi.descuento_centavos
        datos = {"archivo": archivo, "uuid": cfdi.uuid.upper(), "rfc": cfdi.rfc_emisor,
                 "importe": _en_pesos(base)}
        fallas = [r for r in validar(
            cfdi, xml_texto=xml, rfc_receptor_esperado=receptor.rfc, rfcs_agencias_registradas=registrados,
            uuids_existentes=vistos, nombre_receptor_esperado=receptor.nombre,
            regimen_receptor_esperado=receptor.regimen, cp_receptor_esperado=receptor.cp,
        ) if not r.aprobada]
        vistos.add(cfdi.uuid.upper())
        tipo = cfdi.tipo_comprobante.strip().upper()
        if fallas:
            salida.append(Renglon(RECHAZADA, **datos, regla="+".join(r.regla for r in fallas),
                                  motivo=" ".join(r.detalle for r in fallas)))
        elif tipo in TIPOS_NO_CONCILIABLES:
            salida.append(Renglon(NO_APLICA, **datos, regla="TIPO_NO_CONCILIABLE",
                                  motivo=f"Es de tipo {tipo}: está bien hecha, pero no cobra una venta."))
        else:
            pendientes[cfdi.uuid.upper()] = (archivo, cfdi, CfdiEnCorrida(
                id=len(pendientes) + 1, uuid=cfdi.uuid.upper(), rfc_emisor=cfdi.rfc_emisor, tipo=tipo,
                periodo=periodo_de(cfdi.fecha_emision) if por_quincena else TODO_JUNTO,
                total_centavos=cfdi.total_centavos, estado=EstadoCfdi.VALIDADO, base_centavos=base,
                impuestos_centavos=cfdi.impuestos_centavos, conceptos=max(1, cfdi.conceptos),
                metodo_pago=cfdi.metodo_pago, forma_pago=cfdi.forma_pago,
            ))
    veces = Counter(v.clave for v in ventas)
    clave = {v.id: v.clave if veces[v.clave] == 1 else f"{v.clave} (renglón {v.id})" for v in ventas}
    amparadas = set()
    for cfdi, v in planear_corrida([p[2] for p in pendientes.values()], ventas, reglas).decisiones:
        cuadra = v.resultado is ResultadoMatch.MATCH
        amparadas |= {v.reporte_id} if cuadra else set()
        salida.append(Renglon(
            CONCILIADA if cuadra else A_REVISION, pendientes[cfdi.uuid][0], cfdi.uuid, cfdi.rfc_emisor,
            _en_pesos(cfdi.base_centavos or 0), clave.get(v.reporte_id or 0, ""),
            _en_pesos(v.diferencia_centavos), v.regla.value, v.motivo,
        ))
    salida += [Renglon(SIN_FACTURA, rfc=v.rfc_agencia, importe=_en_pesos(v.comision_centavos),
                      venta=clave[v.id], motivo="Ninguna factura la cubre todavía.")
               for v in ventas if v.id not in amparadas and v.comision_centavos]
    orden = [A_REVISION, ILEGIBLE, RECHAZADA, SIN_FACTURA, CONCILIADA, NO_APLICA]
    return sorted(salida, key=lambda r: (orden.index(r.resultado), r.archivo, r.venta))


def _celda(valor: str | Decimal | None) -> str | Decimal | None:
    """Excel ejecuta el texto que empieza así. Una factura la escribe otro: que se lea como texto."""
    return f"'{valor}" if isinstance(valor, str) and valor[:1] in ("=", "+", "-", "@", "\t", "\r") else valor


def escribir(renglones: Iterable[Renglon], ruta: Path) -> None:
    with ruta.open("w", encoding="utf-8-sig", newline="") as archivo:   # con BOM, Excel respeta los acentos
        hoja = csv.writer(archivo)
        hoja.writerow(f.name for f in fields(Renglon))
        hoja.writerows([_celda(x) for x in astuple(r)] for r in renglones)


def main(argumentos: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.carpeta", description=(__doc__ or "").split("\n")[0])
    parser.add_argument("carpeta", type=Path, help="con los XML, también en subcarpetas")
    parser.add_argument("esperado", type=Path, help="CSV con rfc, importe y fecha o quincena")
    parser.add_argument("--receptor", required=True, metavar="RFC", help="a quién deben venir las facturas")
    parser.add_argument("--nombre", help="y su nombre, si se quiere revisar")
    parser.add_argument("--regimen", help="su régimen fiscal")
    parser.add_argument("--cp", help="su código postal")
    parser.add_argument("--iva", type=Decimal, default=Decimal("0.16"))
    parser.add_argument("--tolerancia", type=Decimal, default=Decimal("1.00"), help="en pesos")
    parser.add_argument("--porcentaje", type=Decimal, default=Decimal("0.005"), help="0.005 es 0.5 %%")
    parser.add_argument("--sin-quincena", action="store_true", help="la factura puede ser de otra quincena")
    parser.add_argument("--salida", type=Path, help="guarda el detalle en un CSV que abre Excel")
    a = parser.parse_args(argumentos)
    try:
        if not a.carpeta.is_dir():
            raise HojaInvalida(f"{a.carpeta}: no es una carpeta")
        ventas = leer_esperado(a.esperado, por_quincena=not a.sin_quincena)
        reglas = ReglasConciliacion(int(a.tolerancia * 100), a.porcentaje, tasa_iva=a.iva)
        renglones = revisar(a.carpeta, ventas, Receptor(a.receptor, a.nombre, a.regimen, a.cp), reglas,
                            por_quincena=not a.sin_quincena)
    except (HojaInvalida, InvalidOperation, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    if not any(r.archivo for r in renglones):
        print(f"{a.carpeta}: no hay ningún XML", file=sys.stderr)
        return 2
    for resultado, cuantos in Counter(r.resultado for r in renglones).items():
        print(f"{cuantos:>6,}  {resultado}")
        for r in [r for r in renglones if r.resultado == resultado and resultado not in BIEN][:5]:
            importe = "—" if r.importe is None else f"${r.importe:,}"
            print(f"        {r.archivo or r.venta} · {importe} · {r.motivo}")
    print("No se consultó al SAT: una factura cancelada sigue contando.")
    if a.salida:
        escribir(renglones, a.salida)
    return 0 if all(r.resultado in BIEN for r in renglones) else 1


if __name__ == "__main__":
    sys.exit(main())
