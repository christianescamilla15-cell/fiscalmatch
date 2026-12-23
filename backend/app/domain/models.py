"""Modelo de dominio de FiscalMatch.

REGLA TRANSVERSAL: todo importe se guarda en CENTAVOS como entero (`*_centavos`).
Nunca float: en materia fiscal un centavo de diferencia es un hallazgo.

Los importes son BIGINT: un INTEGER de PostgreSQL topa en 2,147,483,647 centavos
($21,474,836.47) y un CFDI mayor reventaba la carga con error 500 (en SQLite no se
nota porque sus enteros son de 64 bits).
"""
from __future__ import annotations

import enum
import uuid as uuidlib
from datetime import UTC, date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


def _clave_de_linea(contexto) -> str:  # noqa: ANN001 - contexto de ejecución de SQLAlchemy
    """Clave de una línea insertada FUERA del cargador (siembras viejas, pruebas): única y marcada."""
    rfc = contexto.get_current_parameters().get("rfc_agencia", "")
    return f"{rfc}#sin-clave-{uuidlib.uuid4().hex[:8]}"


class Rol(str, enum.Enum):
    AGENCIA = "AGENCIA"      # sólo ve y carga lo suyo
    ANALISTA = "ANALISTA"    # ve todo, resuelve excepciones
    ADMIN = "ADMIN"


class EstadoCfdi(str, enum.Enum):
    """Estados del CFDI. Es un ENUM nativo en PostgreSQL: un valor nuevo exige `ALTER TYPE ... ADD VALUE`
    (RUNBOOK, migración del 25-nov) y la API no arranca si falta (app.core.esquema)."""

    RECIBIDO = "RECIBIDO"            # registro previo (metadatos): aún sin el XML original
    VALIDADO = "VALIDADO"            # pasó la validación fiscal; pendiente de la corrida del periodo
    RECHAZADO = "RECHAZADO"          # no pasó validación fiscal
    CONCILIADO = "CONCILIADO"
    EN_EXCEPCION = "EN_EXCEPCION"
    NO_CONCILIABLE = "NO_CONCILIABLE"  # tipo P o T: válido, pero no ampara una comisión
    CANCELADO = "CANCELADO"          # cancelado ante el SAT: deja de amparar


class ResultadoMatch(str, enum.Enum):
    MATCH = "MATCH"
    PARCIAL = "PARCIAL"
    NO_MATCH = "NO_MATCH"


class MetodoMatch(str, enum.Enum):
    AUTOMATICO = "AUTOMATICO"
    MANUAL = "MANUAL"


class ReglaConciliacion(str, enum.Enum):
    """Regla del motor que decidió el veredicto (docs/reglas.md, sección 3).

    Se guarda como TEXTO y no como ENUM nativo de PostgreSQL: agregar un valor a un ENUM nativo exige un
    `ALTER TYPE` que `create_all` no hace, y la columna fallaría al insertar la regla nueva.
    """

    EXACTA = "EXACTA"                                   # C3: diferencia cero
    EN_TOLERANCIA = "EN_TOLERANCIA"                     # C3/C5: |diferencia| ≤ umbral
    FUERA_DE_TOLERANCIA = "FUERA_DE_TOLERANCIA"         # C4
    SIN_REPORTE = "SIN_REPORTE"                         # C2
    REPORTE_YA_CONCILIADO = "REPORTE_YA_CONCILIADO"     # C9: la línea ya la ampara otro CFDI vigente
    EMPATE = "EMPATE"                                   # C11: cuadra igual con 2+ líneas o compite con otro
    IVA_DISTINTO = "IVA_DISTINTO"                       # C12: el IVA trasladado no es el esperado
    METODO_PAGO = "METODO_PAGO"                         # C13: vetado por método/forma de pago (bandera)
    BAJA_MANUAL = "BAJA_MANUAL"                         # E10: una persona dio de baja la conciliación
    CANCELADO_SAT = "CANCELADO_SAT"                     # E11: el CFDI se canceló ante el SAT


class Agencia(Base):
    __tablename__ = "agencias"
    id: Mapped[int] = mapped_column(primary_key=True)
    rfc: Mapped[str] = mapped_column(String(13), unique=True, index=True)
    razon_social: Mapped[str] = mapped_column(String(200))
    activa: Mapped[bool] = mapped_column(Boolean, default=True)
    creada_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    usuarios: Mapped[list[Usuario]] = relationship(back_populates="agencia")
    cfdis: Mapped[list[Cfdi]] = relationship(back_populates="agencia")


class Usuario(Base):
    __tablename__ = "usuarios"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    nombre: Mapped[str] = mapped_column(String(200))
    rol: Mapped[Rol] = mapped_column(Enum(Rol), default=Rol.AGENCIA)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    agencia_id: Mapped[int | None] = mapped_column(ForeignKey("agencias.id"), nullable=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    agencia: Mapped[Agencia | None] = relationship(back_populates="usuarios")


class Cfdi(Base):
    """CFDI de comisión emitido por una agencia."""
    __tablename__ = "cfdis"
    id: Mapped[int] = mapped_column(primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    rfc_emisor: Mapped[str] = mapped_column(String(13), index=True)
    rfc_receptor: Mapped[str] = mapped_column(String(13))
    serie: Mapped[str | None] = mapped_column(String(25), nullable=True)
    folio: Mapped[str | None] = mapped_column(String(40), nullable=True)
    fecha_emision: Mapped[date] = mapped_column(Date, index=True)
    periodo: Mapped[str] = mapped_column(String(10), index=True)  # "2026-08-P1"
    subtotal_centavos: Mapped[int] = mapped_column(BigInteger)
    impuestos_centavos: Mapped[int] = mapped_column(BigInteger, default=0)
    total_centavos: Mapped[int] = mapped_column(BigInteger)
    moneda: Mapped[str] = mapped_column(String(3), default="MXN")
    no_certificado: Mapped[str | None] = mapped_column(String(20), nullable=True)
    #: I ampara comisiones (líneas positivas), E notas de crédito (líneas negativas); P y T no concilian.
    tipo_comprobante: Mapped[str] = mapped_column(String(1), default="I", server_default="I")
    descuento_centavos: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    #: Retenidos federales + locales: separan el Total (neto) de la base de la comisión.
    retenciones_centavos: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    metodo_pago: Mapped[str] = mapped_column(String(3), default="", server_default="")
    forma_pago: Mapped[str] = mapped_column(String(2), default="", server_default="")
    #: XML (el original) o METADATOS (registro previo, sin XML todavía; lo sustituye el original).
    origen: Mapped[str] = mapped_column(String(10), default="XML", server_default="XML")
    #: Motivo con el que quedó NO_CONCILIABLE o CANCELADO; vacío en los demás estados.
    motivo_estado: Mapped[str] = mapped_column(String(300), default="", server_default="")
    xml_original: Mapped[str] = mapped_column(Text)
    nombre_archivo: Mapped[str] = mapped_column(String(255))
    estado: Mapped[EstadoCfdi] = mapped_column(Enum(EstadoCfdi), default=EstadoCfdi.RECIBIDO, index=True)
    agencia_id: Mapped[int] = mapped_column(ForeignKey("agencias.id"), index=True)
    cargado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    cargado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    agencia: Mapped[Agencia] = relationship(back_populates="cfdis")
    validaciones: Mapped[list[Validacion]] = relationship(back_populates="cfdi", cascade="all, delete-orphan")
    conciliacion: Mapped[Conciliacion | None] = relationship(
        back_populates="cfdi", uselist=False, cascade="all, delete-orphan"
    )
    relaciones: Mapped[list[CfdiRelacion]] = relationship(back_populates="cfdi", cascade="all, delete-orphan")

    @property
    def base_centavos(self) -> int:
        """Base de la comisión: SubTotal − Descuento (antes de impuestos)."""
        return self.subtotal_centavos - self.descuento_centavos

    @property
    def signo(self) -> int:
        """+1 si ampara ventas (I), −1 si ampara devoluciones o ajustes (E)."""
        return -1 if self.tipo_comprobante == "E" else 1


class CfdiRelacion(Base):
    """Un cfdi:CfdiRelacionado del comprobante. Se guarda por UUID (no por llave foránea): la relación
    existe aunque el CFDI relacionado todavía no se haya cargado."""

    __tablename__ = "cfdi_relaciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    cfdi_id: Mapped[int] = mapped_column(ForeignKey("cfdis.id"), index=True)
    tipo_relacion: Mapped[str] = mapped_column(String(2))           # catCFDI.xsd c_TipoRelacion 01..09
    uuid_relacionado: Mapped[str] = mapped_column(String(36), index=True)

    cfdi: Mapped[Cfdi] = relationship(back_populates="relaciones")


class Validacion(Base):
    """Resultado de UNA regla de validación fiscal sobre un CFDI."""
    __tablename__ = "validaciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    cfdi_id: Mapped[int] = mapped_column(ForeignKey("cfdis.id"), index=True)
    regla: Mapped[str] = mapped_column(String(60))       # ej. "TOTALES_COHERENTES"
    aprobada: Mapped[bool] = mapped_column(Boolean)
    detalle: Mapped[str] = mapped_column(String(500), default="")
    evaluada_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    cfdi: Mapped[Cfdi] = relationship(back_populates="validaciones")


class ReporteVenta(Base):
    """Una LÍNEA del reporte de venta: la contraparte del match.

    Una agencia puede tener varias líneas en un periodo (p. ej. su comisión y una devolución o ajuste,
    NEGATIVO, que ampara una nota de crédito). La llave es (periodo, clave): la clave de la línea en el
    sistema de ventas, o una derivada si no la manda.
    """
    __tablename__ = "reportes_venta"
    __table_args__ = (UniqueConstraint("periodo", "clave", name="uq_periodo_clave"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    periodo: Mapped[str] = mapped_column(String(10), index=True)
    rfc_agencia: Mapped[str] = mapped_column(String(13), index=True)
    clave: Mapped[str] = mapped_column(String(80), default=_clave_de_linea)
    carga_id: Mapped[int | None] = mapped_column(ForeignKey("cargas_reporte_venta.id"), nullable=True)
    #: Positiva: comisión de ventas (la ampara un I). Negativa: devolución o ajuste (la ampara un E).
    #: Cero: no la ampara nada.
    comision_centavos: Mapped[int] = mapped_column(BigInteger)
    boletos: Mapped[int] = mapped_column(Integer, default=0)
    referencia: Mapped[str] = mapped_column(String(60), default="")
    cargado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Conciliacion(Base):
    """Veredicto del motor: CFDI ↔ reporte de venta."""
    __tablename__ = "conciliaciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    cfdi_id: Mapped[int] = mapped_column(ForeignKey("cfdis.id"), unique=True, index=True)
    reporte_id: Mapped[int | None] = mapped_column(ForeignKey("reportes_venta.id"), nullable=True)
    resultado: Mapped[ResultadoMatch] = mapped_column(Enum(ResultadoMatch), index=True)
    diferencia_centavos: Mapped[int] = mapped_column(BigInteger, default=0)
    motivo: Mapped[str] = mapped_column(String(300), default="")
    #: Valor de `ReglaConciliacion`. Vacío sólo en filas anteriores a la migración del 25-nov-2026.
    regla: Mapped[str] = mapped_column(String(40), default="", server_default="")
    #: Lo que se comparó del CFDI contra |comisión|: su base (BASE) o su Total (NETO). La diferencia es
    #: monto_comparado − |comisión|; con el mismo monto se cuadran los dos lados.
    monto_comparado_centavos: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    base_comparacion: Mapped[str] = mapped_column(String(10), default="", server_default="")
    metodo: Mapped[MetodoMatch] = mapped_column(Enum(MetodoMatch), default=MetodoMatch.AUTOMATICO)
    resuelta_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    nota_resolucion: Mapped[str | None] = mapped_column(String(500), nullable=True)
    conciliada_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    cfdi: Mapped[Cfdi] = relationship(back_populates="conciliacion")
    reporte: Mapped[ReporteVenta | None] = relationship()

    @property
    def comision_centavos(self) -> int | None:
        """Comisión (con signo) de la línea contra la que se comparó; None si no hubo línea."""
        return self.reporte.comision_centavos if self.reporte is not None else None


class EventoAuditoria(Base):
    """Bitácora SOX: quién hizo qué, cuándo y sobre qué entidad."""
    __tablename__ = "eventos_auditoria"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str] = mapped_column(String(200), index=True)
    accion: Mapped[str] = mapped_column(String(60), index=True)
    entidad: Mapped[str] = mapped_column(String(40))
    entidad_id: Mapped[str] = mapped_column(String(40))
    detalle: Mapped[str] = mapped_column(Text, default="")
    ocurrido_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class CargaReporteVenta(Base):
    """Un reporte de venta tal como llegó: encabezado declarado + su huella (lo hace idempotente).

    Las líneas viven en `reportes_venta` (una por agencia y periodo). Aquí queda lo que el sistema de
    ventas DECLARÓ (total y número de líneas), contra lo que se cuadran las líneas al cargar y en cada
    corrida del periodo.
    """

    __tablename__ = "cargas_reporte_venta"
    id: Mapped[int] = mapped_column(primary_key=True)
    periodo: Mapped[str] = mapped_column(String(10), index=True)
    referencia: Mapped[str] = mapped_column(String(60), default="")
    #: sha256 del contenido canónico (periodo, total, líneas): el mismo reporte no se carga dos veces.
    huella: Mapped[str] = mapped_column(String(64), unique=True)
    lineas_declaradas: Mapped[int] = mapped_column(Integer)
    total_declarado_centavos: Mapped[int] = mapped_column(BigInteger)
    cargada_por: Mapped[str] = mapped_column(String(200), default="")
    cargada_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CorridaConciliacion(Base):
    """Una corrida del motor sobre un periodo, con sus cifras de control (docs/reglas.md, sección 12).

    `estado`: APLICADA (se escribieron los veredictos), DETENIDA (una REGLA habría sacado de CONCILIADO a un
    comprobante que todavía puede amparar su línea: no se aplicó nada y `detalle` dice cuáles) o RESTAURADA
    (se volvió a los pares de una corrida anterior).
    """

    __tablename__ = "corridas_conciliacion"
    id: Mapped[int] = mapped_column(primary_key=True)
    periodo: Mapped[str] = mapped_column(String(10), index=True)
    estado: Mapped[str] = mapped_column(String(20))
    ejecutada_por: Mapped[str] = mapped_column(String(200), default="")
    ejecutada_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    #: Reglas con las que corrió: tolerancias, base de comparación, tasa de IVA y banderas.
    reglas: Mapped[str] = mapped_column(Text, default="{}")
    restaurada_desde_id: Mapped[int | None] = mapped_column(
        ForeignKey("corridas_conciliacion.id"), nullable=True
    )

    # Lado CFDI: cargados = rechazados + no conciliables + cancelados + previos sin XML + recibidos.
    cargados: Mapped[int] = mapped_column(Integer, default=0)
    rechazados: Mapped[int] = mapped_column(Integer, default=0)
    no_conciliables: Mapped[int] = mapped_column(Integer, default=0)
    cancelados: Mapped[int] = mapped_column(Integer, default=0)
    previos_sin_xml: Mapped[int] = mapped_column(Integer, default=0)
    recibidos: Mapped[int] = mapped_column(Integer, default=0)
    conciliados: Mapped[int] = mapped_column(Integer, default=0)
    excepciones: Mapped[int] = mapped_column(Integer, default=0)
    pendientes: Mapped[int] = mapped_column(Integer, default=0)
    # Lado reporte: líneas = conciliadas + sin factura + en cero.
    lineas: Mapped[int] = mapped_column(Integer, default=0)
    lineas_conciliadas: Mapped[int] = mapped_column(Integer, default=0)
    lineas_sin_factura: Mapped[int] = mapped_column(Integer, default=0)
    lineas_en_cero: Mapped[int] = mapped_column(Integer, default=0)
    # Importes con signo (las notas de crédito y sus líneas restan), en la MISMA base de comparación.
    importe_conciliado_cfdi_centavos: Mapped[int] = mapped_column(BigInteger, default=0)
    importe_conciliado_reporte_centavos: Mapped[int] = mapped_column(BigInteger, default=0)
    diferencia_conciliada_centavos: Mapped[int] = mapped_column(BigInteger, default=0)
    conciliado_sin_reporte_centavos: Mapped[int] = mapped_column(BigInteger, default=0)
    importe_sin_factura_centavos: Mapped[int] = mapped_column(BigInteger, default=0)
    total_reportado_centavos: Mapped[int] = mapped_column(BigInteger, default=0)
    total_declarado_centavos: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    cuadra: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Lista JSON de descuadres (texto legible), vacía si todo cuadra.
    descuadres: Mapped[str] = mapped_column(Text, default="[]")
    #: Reducciones LEGÍTIMAS respecto de la corrida anterior (cancelaciones y bajas con nombre y motivo).
    reducciones_legitimas: Mapped[str] = mapped_column(Text, default="[]")
    detalle: Mapped[str] = mapped_column(Text, default="")


class ParCorrida(Base):
    """Foto del estado de cada CFDI del periodo DESPUÉS de una corrida aplicada: con ella se restaura."""

    __tablename__ = "pares_corrida"
    id: Mapped[int] = mapped_column(primary_key=True)
    corrida_id: Mapped[int] = mapped_column(ForeignKey("corridas_conciliacion.id"), index=True)
    cfdi_id: Mapped[int] = mapped_column(ForeignKey("cfdis.id"), index=True)
    uuid: Mapped[str] = mapped_column(String(36))
    estado: Mapped[str] = mapped_column(String(20))
    tiene_conciliacion: Mapped[bool] = mapped_column(Boolean, default=False)
    reporte_id: Mapped[int | None] = mapped_column(ForeignKey("reportes_venta.id"), nullable=True)
    resultado: Mapped[str] = mapped_column(String(20), default="")
    regla: Mapped[str] = mapped_column(String(40), default="")
    diferencia_centavos: Mapped[int] = mapped_column(BigInteger, default=0)
    monto_comparado_centavos: Mapped[int] = mapped_column(BigInteger, default=0)
    base_comparacion: Mapped[str] = mapped_column(String(10), default="")
    motivo: Mapped[str] = mapped_column(String(300), default="")
    metodo: Mapped[str] = mapped_column(String(20), default="")
    resuelta_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    nota_resolucion: Mapped[str | None] = mapped_column(String(500), nullable=True)
