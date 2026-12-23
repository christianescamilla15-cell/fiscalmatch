-- Esquema de FiscalMatch al 19-nov-2026 (PostgreSQL 16), punto de partida de backend/tests/test_esquema_postgres.py.
-- Origen: los modelos del commit 69cbe59 (backend/app/domain/models.py) creados con Base.metadata.create_all
-- sobre postgres:16 y volcados con pg_dump --schema-only --no-owner --no-privileges; se quitaron los SET, los
-- comentarios y el prefijo «public.» para poder aplicarlo en un esquema aparte. No se edita a mano.
CREATE TYPE estadocfdi AS ENUM (
    'RECIBIDO',
    'VALIDADO',
    'RECHAZADO',
    'CONCILIADO',
    'EN_EXCEPCION'
);

CREATE TYPE metodomatch AS ENUM (
    'AUTOMATICO',
    'MANUAL'
);

CREATE TYPE resultadomatch AS ENUM (
    'MATCH',
    'PARCIAL',
    'NO_MATCH'
);

CREATE TYPE rol AS ENUM (
    'AGENCIA',
    'ANALISTA',
    'ADMIN'
);

CREATE TABLE agencias (
    id integer NOT NULL,
    rfc character varying(13) NOT NULL,
    razon_social character varying(200) NOT NULL,
    activa boolean NOT NULL,
    creada_en timestamp with time zone NOT NULL
);

CREATE SEQUENCE agencias_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE agencias_id_seq OWNED BY agencias.id;

CREATE TABLE cfdis (
    id integer NOT NULL,
    uuid character varying(36) NOT NULL,
    rfc_emisor character varying(13) NOT NULL,
    rfc_receptor character varying(13) NOT NULL,
    serie character varying(25),
    folio character varying(40),
    fecha_emision date NOT NULL,
    periodo character varying(10) NOT NULL,
    subtotal_centavos integer NOT NULL,
    impuestos_centavos integer NOT NULL,
    total_centavos integer NOT NULL,
    moneda character varying(3) NOT NULL,
    no_certificado character varying(20),
    xml_original text NOT NULL,
    nombre_archivo character varying(255) NOT NULL,
    estado estadocfdi NOT NULL,
    agencia_id integer NOT NULL,
    cargado_por_id integer,
    cargado_en timestamp with time zone NOT NULL
);

CREATE SEQUENCE cfdis_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE cfdis_id_seq OWNED BY cfdis.id;

CREATE TABLE conciliaciones (
    id integer NOT NULL,
    cfdi_id integer NOT NULL,
    reporte_id integer,
    resultado resultadomatch NOT NULL,
    diferencia_centavos integer NOT NULL,
    motivo character varying(300) NOT NULL,
    metodo metodomatch NOT NULL,
    resuelta_por_id integer,
    nota_resolucion character varying(500),
    conciliada_en timestamp with time zone NOT NULL
);

CREATE SEQUENCE conciliaciones_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE conciliaciones_id_seq OWNED BY conciliaciones.id;

CREATE TABLE eventos_auditoria (
    id integer NOT NULL,
    actor character varying(200) NOT NULL,
    accion character varying(60) NOT NULL,
    entidad character varying(40) NOT NULL,
    entidad_id character varying(40) NOT NULL,
    detalle text NOT NULL,
    ocurrido_en timestamp with time zone NOT NULL
);

CREATE SEQUENCE eventos_auditoria_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE eventos_auditoria_id_seq OWNED BY eventos_auditoria.id;

CREATE TABLE reportes_venta (
    id integer NOT NULL,
    periodo character varying(10) NOT NULL,
    rfc_agencia character varying(13) NOT NULL,
    comision_centavos integer NOT NULL,
    boletos integer NOT NULL,
    referencia character varying(60) NOT NULL,
    cargado_en timestamp with time zone NOT NULL
);

CREATE SEQUENCE reportes_venta_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE reportes_venta_id_seq OWNED BY reportes_venta.id;

CREATE TABLE usuarios (
    id integer NOT NULL,
    email character varying(200) NOT NULL,
    password_hash character varying(255) NOT NULL,
    nombre character varying(200) NOT NULL,
    rol rol NOT NULL,
    activo boolean NOT NULL,
    agencia_id integer,
    creado_en timestamp with time zone NOT NULL
);

CREATE SEQUENCE usuarios_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE usuarios_id_seq OWNED BY usuarios.id;

CREATE TABLE validaciones (
    id integer NOT NULL,
    cfdi_id integer NOT NULL,
    regla character varying(60) NOT NULL,
    aprobada boolean NOT NULL,
    detalle character varying(500) NOT NULL,
    evaluada_en timestamp with time zone NOT NULL
);

CREATE SEQUENCE validaciones_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE validaciones_id_seq OWNED BY validaciones.id;

ALTER TABLE ONLY agencias ALTER COLUMN id SET DEFAULT nextval('agencias_id_seq'::regclass);

ALTER TABLE ONLY cfdis ALTER COLUMN id SET DEFAULT nextval('cfdis_id_seq'::regclass);

ALTER TABLE ONLY conciliaciones ALTER COLUMN id SET DEFAULT nextval('conciliaciones_id_seq'::regclass);

ALTER TABLE ONLY eventos_auditoria ALTER COLUMN id SET DEFAULT nextval('eventos_auditoria_id_seq'::regclass);

ALTER TABLE ONLY reportes_venta ALTER COLUMN id SET DEFAULT nextval('reportes_venta_id_seq'::regclass);

ALTER TABLE ONLY usuarios ALTER COLUMN id SET DEFAULT nextval('usuarios_id_seq'::regclass);

ALTER TABLE ONLY validaciones ALTER COLUMN id SET DEFAULT nextval('validaciones_id_seq'::regclass);

ALTER TABLE ONLY agencias
    ADD CONSTRAINT agencias_pkey PRIMARY KEY (id);

ALTER TABLE ONLY cfdis
    ADD CONSTRAINT cfdis_pkey PRIMARY KEY (id);

ALTER TABLE ONLY conciliaciones
    ADD CONSTRAINT conciliaciones_pkey PRIMARY KEY (id);

ALTER TABLE ONLY eventos_auditoria
    ADD CONSTRAINT eventos_auditoria_pkey PRIMARY KEY (id);

ALTER TABLE ONLY reportes_venta
    ADD CONSTRAINT reportes_venta_pkey PRIMARY KEY (id);

ALTER TABLE ONLY reportes_venta
    ADD CONSTRAINT uq_periodo_agencia UNIQUE (periodo, rfc_agencia);

ALTER TABLE ONLY usuarios
    ADD CONSTRAINT usuarios_pkey PRIMARY KEY (id);

ALTER TABLE ONLY validaciones
    ADD CONSTRAINT validaciones_pkey PRIMARY KEY (id);

CREATE UNIQUE INDEX ix_agencias_rfc ON agencias USING btree (rfc);

CREATE INDEX ix_cfdis_agencia_id ON cfdis USING btree (agencia_id);

CREATE INDEX ix_cfdis_estado ON cfdis USING btree (estado);

CREATE INDEX ix_cfdis_fecha_emision ON cfdis USING btree (fecha_emision);

CREATE INDEX ix_cfdis_periodo ON cfdis USING btree (periodo);

CREATE INDEX ix_cfdis_rfc_emisor ON cfdis USING btree (rfc_emisor);

CREATE UNIQUE INDEX ix_cfdis_uuid ON cfdis USING btree (uuid);

CREATE UNIQUE INDEX ix_conciliaciones_cfdi_id ON conciliaciones USING btree (cfdi_id);

CREATE INDEX ix_conciliaciones_resultado ON conciliaciones USING btree (resultado);

CREATE INDEX ix_eventos_auditoria_accion ON eventos_auditoria USING btree (accion);

CREATE INDEX ix_eventos_auditoria_actor ON eventos_auditoria USING btree (actor);

CREATE INDEX ix_eventos_auditoria_ocurrido_en ON eventos_auditoria USING btree (ocurrido_en);

CREATE INDEX ix_reportes_venta_periodo ON reportes_venta USING btree (periodo);

CREATE INDEX ix_reportes_venta_rfc_agencia ON reportes_venta USING btree (rfc_agencia);

CREATE UNIQUE INDEX ix_usuarios_email ON usuarios USING btree (email);

CREATE INDEX ix_validaciones_cfdi_id ON validaciones USING btree (cfdi_id);

ALTER TABLE ONLY cfdis
    ADD CONSTRAINT cfdis_agencia_id_fkey FOREIGN KEY (agencia_id) REFERENCES agencias(id);

ALTER TABLE ONLY cfdis
    ADD CONSTRAINT cfdis_cargado_por_id_fkey FOREIGN KEY (cargado_por_id) REFERENCES usuarios(id);

ALTER TABLE ONLY conciliaciones
    ADD CONSTRAINT conciliaciones_cfdi_id_fkey FOREIGN KEY (cfdi_id) REFERENCES cfdis(id);

ALTER TABLE ONLY conciliaciones
    ADD CONSTRAINT conciliaciones_reporte_id_fkey FOREIGN KEY (reporte_id) REFERENCES reportes_venta(id);

ALTER TABLE ONLY conciliaciones
    ADD CONSTRAINT conciliaciones_resuelta_por_id_fkey FOREIGN KEY (resuelta_por_id) REFERENCES usuarios(id);

ALTER TABLE ONLY usuarios
    ADD CONSTRAINT usuarios_agencia_id_fkey FOREIGN KEY (agencia_id) REFERENCES agencias(id);

ALTER TABLE ONLY validaciones
    ADD CONSTRAINT validaciones_cfdi_id_fkey FOREIGN KEY (cfdi_id) REFERENCES cfdis(id);

