"""Esquemas de entrada/salida de la API (Pydantic v2).

Regla transversal: el dinero viaja SIEMPRE como entero de centavos. Los campos
`*_formateado` son puro adorno de presentación y se calculan con aritmética
entera —nunca con float— para que la vista no pueda introducir un redondeo.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from app.domain.models import EstadoCfdi, MetodoMatch, ResultadoMatch, Rol


def formatear_centavos(centavos: int | None) -> str | None:
    """Convierte centavos a texto contable ("123456" → "1,234.56").

    Todo se calcula con enteros: la parte entera por división entera y los
    centavos por módulo.
    """
    if centavos is None:
        return None
    signo = "-" if centavos < 0 else ""
    absoluto = abs(centavos)
    return f"{signo}{absoluto // 100:,}.{absoluto % 100:02d}"


class ErrorOut(BaseModel):
    """Cuerpo de cualquier error de la API: FastAPI lo pone en `detail`.

    Casi siempre es un texto; el rechazo fiscal de una carga trae un objeto con
    `mensaje`, `estado` y `reglas_fallidas`.
    """

    detail: str | dict[str, Any] | list[Any]


_DESCRIPCION_ERRORES: dict[int, str] = {
    400: "Archivo que no es .xml, vacío, ilegible o que no se interpreta como CFDI",
    401: "Sin token Bearer válido, token vencido o usuario inactivo",
    403: "El rol del usuario o su agencia no permiten la operación",
    404: "No existe el recurso pedido",
    409: "Conflicto con el estado actual: UUID ya cargado, transición inválida, reporte que contradice lo "
         "cargado o corrida detenida porque reduciría lo conciliado",
    422: "Petición inválida, CFDI rechazado por la validación fiscal (queda archivado como RECHAZADO) o "
         "reporte de venta que no cuadra con su encabezado",
}


def respuestas_error(*codigos: int) -> dict[int | str, dict[str, Any]]:
    """Documenta en OpenAPI los errores que una ruta puede devolver, con su esquema."""
    return {codigo: {"model": ErrorOut, "description": _DESCRIPCION_ERRORES[codigo]} for codigo in codigos}


class _Desde(BaseModel):
    """Base para los esquemas que se hidratan desde entidades ORM."""

    model_config = ConfigDict(from_attributes=True)


# --------------------------------------------------------------------------- #
# Identidad
# --------------------------------------------------------------------------- #


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class AgenciaOut(_Desde):
    id: int
    rfc: str
    razon_social: str
    activa: bool


class UsuarioOut(_Desde):
    id: int
    email: str
    nombre: str
    rol: Rol
    activo: bool
    agencia_id: int | None = None
    agencia: AgenciaOut | None = None


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expira_en_minutos: int
    usuario: UsuarioOut


# --------------------------------------------------------------------------- #
# CFDI, validación y conciliación
# --------------------------------------------------------------------------- #


class ValidacionOut(_Desde):
    id: int
    regla: str
    aprobada: bool
    detalle: str = ""
    evaluada_en: datetime


class ReglaFallidaOut(BaseModel):
    """Detalle devuelto al rechazar una carga (no se persiste tal cual)."""

    regla: str
    detalle: str = ""


class ConciliacionOut(_Desde):
    id: int
    cfdi_id: int
    reporte_id: int | None = None
    resultado: ResultadoMatch
    diferencia_centavos: int = 0
    motivo: str = ""
    #: Regla del motor que decidió (EXACTA, EN_TOLERANCIA, FUERA_DE_TOLERANCIA, SIN_REPORTE,
    #: REPORTE_YA_CONCILIADO). Vacía en conciliaciones anteriores al 25-nov-2026.
    regla: str = ""
    metodo: MetodoMatch
    resuelta_por_id: int | None = None
    nota_resolucion: str | None = None
    conciliada_en: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def diferencia_formateada(self) -> str:
        return formatear_centavos(self.diferencia_centavos) or "0.00"


class ReporteVentaOut(_Desde):
    id: int
    periodo: str
    rfc_agencia: str
    comision_centavos: int
    boletos: int = 0
    referencia: str = ""
    cargado_en: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def comision_formateada(self) -> str:
        return formatear_centavos(self.comision_centavos) or "0.00"


class CfdiOut(_Desde):
    """Vista de lista: el CFDI con el veredicto de su conciliación."""

    id: int
    uuid: str
    rfc_emisor: str
    rfc_receptor: str
    serie: str | None = None
    folio: str | None = None
    fecha_emision: date
    periodo: str
    subtotal_centavos: int
    impuestos_centavos: int = 0
    total_centavos: int
    moneda: str = "MXN"
    nombre_archivo: str
    estado: EstadoCfdi
    agencia_id: int
    cargado_por_id: int | None = None
    cargado_en: datetime
    conciliacion: ConciliacionOut | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_formateado(self) -> str:
        return formatear_centavos(self.total_centavos) or "0.00"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def resultado(self) -> ResultadoMatch | None:
        """Veredicto del motor, o `None` si el CFDI aún no se concilió."""
        return self.conciliacion.resultado if self.conciliacion else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def diferencia_centavos(self) -> int | None:
        return self.conciliacion.diferencia_centavos if self.conciliacion else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def diferencia_formateada(self) -> str | None:
        return formatear_centavos(self.diferencia_centavos)


class CfdiDetalleOut(CfdiOut):
    """Vista de detalle: agrega el desglose regla por regla."""

    validaciones: list[ValidacionOut] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Operación
# --------------------------------------------------------------------------- #


class ResolverIn(BaseModel):
    """Resolución manual de una excepción por parte de un analista."""

    aceptar: bool
    nota: str = Field(default="", max_length=500)


class EventoAuditoriaOut(_Desde):
    id: int
    actor: str
    accion: str
    entidad: str
    entidad_id: str
    detalle: str = ""
    ocurrido_en: datetime


class ResumenOut(BaseModel):
    """Tablero agregado: conteos por estado y por veredicto, más totales."""

    periodo: str | None = None
    total_cfdis: int = 0
    por_estado: dict[str, int] = Field(default_factory=dict)
    por_resultado: dict[str, int] = Field(default_factory=dict)

    total_facturado_centavos: int = 0
    total_conciliado_centavos: int = 0
    total_reportado_centavos: int = 0
    diferencia_total_centavos: int = 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_facturado_formateado(self) -> str:
        return formatear_centavos(self.total_facturado_centavos) or "0.00"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_conciliado_formateado(self) -> str:
        return formatear_centavos(self.total_conciliado_centavos) or "0.00"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_reportado_formateado(self) -> str:
        return formatear_centavos(self.total_reportado_centavos) or "0.00"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def diferencia_total_formateada(self) -> str:
        return formatear_centavos(self.diferencia_total_centavos) or "0.00"


# --------------------------------------------------------------------------- #
# Reporte de venta y corridas por periodo
# --------------------------------------------------------------------------- #

PATRON_PERIODO = r"^\d{4}-(0[1-9]|1[0-2])-P[12]$"


class LineaReporteIn(BaseModel):
    rfc_agencia: str = Field(min_length=12, max_length=13)
    comision_centavos: int
    boletos: int = Field(default=0, ge=0)


class ReporteVentaIn(BaseModel):
    """Reporte de venta de UN periodo: encabezado declarado + líneas (una por agencia)."""

    periodo: str = Field(pattern=PATRON_PERIODO, description='Ej. "2026-09-P1"')
    referencia: str = Field(default="", max_length=60)
    total_declarado_centavos: int = Field(description="Suma de comisiones que declara el encabezado")
    lineas_declaradas: int = Field(ge=0)
    lineas: list[LineaReporteIn] = Field(max_length=10_000)


class CargaReporteOut(_Desde):
    id: int
    periodo: str
    referencia: str
    huella: str
    lineas_declaradas: int
    total_declarado_centavos: int
    cargada_por: str
    cargada_en: datetime
    #: False si el mismo reporte ya estaba cargado: no se tocó nada.
    nueva: bool = True


class CorridaOut(_Desde):
    """Corrida del motor sobre un periodo con sus cifras de control (docs/reglas.md, sección 12)."""

    id: int
    periodo: str
    estado: str
    ejecutada_por: str
    ejecutada_en: datetime
    tolerancia_centavos: int
    tolerancia_porcentaje: str
    cargados: int
    rechazados: int
    recibidos: int
    conciliados: int
    excepciones: int
    pendientes: int
    importe_recibido_centavos: int
    importe_conciliado_cfdi_centavos: int
    importe_conciliado_reporte_centavos: int
    diferencia_conciliada_centavos: int
    conciliado_sin_reporte_centavos: int
    total_reportado_centavos: int
    total_declarado_centavos: int | None = None
    cuadra: bool
    descuadres: list[str] = Field(default_factory=list)
    detalle: str = ""

    @field_validator("descuadres", mode="before")
    @classmethod
    def _desde_json(cls, valor: Any) -> Any:
        return json.loads(valor) if isinstance(valor, str) else valor
