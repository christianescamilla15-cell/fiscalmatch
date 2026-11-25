# Arquitectura · FiscalMatch (Tally)

Modelo C4: contexto → contenedores → componentes, más la máquina de estados del CFDI y el despliegue local.
Los diagramas son texto (Mermaid), se versionan con el código y describen lo que HAY, no lo deseado. Las
decisiones que explican la forma están en [`docs/adr/`](../adr/); las reglas de negocio y sus pruebas, en
[`docs/reglas.md`](../reglas.md); el contrato de la API, en [`docs/api/openapi.json`](../api/openapi.json).

## 1. Contexto

```mermaid
C4Context
  title Contexto · FiscalMatch
  Person(agencia, "Agencia de viajes", "Rol AGENCIA: carga los CFDIs de comisión que emite y consulta sólo los suyos")
  Person(analista, "Analista de conciliación", "Rol ANALISTA (o ADMIN): resuelve excepciones, consulta el tablero, exporta y audita")
  System(fm, "FiscalMatch", "Valida CFDIs 4.0 de comisiones y los concilia contra el reporte de venta de la quincena")
  System_Ext(ventas, "Sistema de ventas", "Origen de la comisión devengada por agencia y quincena")
  System_Ext(pac, "SAT / PAC", "Timbra los CFDIs que emite la agencia")
  Rel(agencia, pac, "Timbra sus CFDIs")
  Rel(agencia, fm, "Carga XML y consulta lo suyo", "HTTPS")
  Rel(analista, fm, "Resuelve, exporta y audita", "HTTPS")
  Rel(ventas, fm, "Reporte de venta por quincena: encabezado + líneas", "POST /api/reportes-venta (JSON)")
```

FiscalMatch **no consulta al SAT**: la regla CERTIFICADO_VIGENTE sólo revisa la forma del número de
certificado y lo declara como simulación. Los RFC, sellos y UUID de los ejemplos son sintéticos.

## 2. Contenedores

```mermaid
C4Container
  title Contenedores · FiscalMatch
  Person(agencia, "Agencia")
  Person(analista, "Analista")
  System_Boundary(b, "FiscalMatch") {
    Container(web, "Portal", "React 19 + Vite · nginx sin privilegios :5173", "SPA de carga y panel del analista; reenvía /api a la API")
    Container(api, "API", "Python 3.12 · FastAPI · SQLAlchemy 2 · uvicorn :8000", "Autenticación, validación fiscal, motor de conciliación, operación y bitácora")
    ContainerDb(bd, "Base de datos", "PostgreSQL 16", "Agencias, usuarios, CFDIs con su XML, validaciones, reportes de venta, conciliaciones y bitácora")
    Container(seed, "Siembra de demostración", "Python · seed/sembrar.py", "Agencias, usuarios, reportes de venta y 24 CFDIs pasados por la validación, la carga de reportes y el motor reales")
  }
  Container(e2e, "E2E por rol", "Playwright · e2e/", "Matriz rol × pantalla × función; lectura por omisión, escritura sólo con candado y en la pila local")
  Rel(e2e, web, "Ejerce el portal como agencia y como analista", "HTTP")
  Rel(agencia, web, "Usa", "HTTPS")
  Rel(analista, web, "Usa", "HTTPS")
  Rel(web, api, "Llama", "JSON / multipart sobre HTTP, Bearer JWT")
  Rel(api, bd, "Lee y escribe", "psycopg 3")
  Rel(seed, bd, "Siembra", "SQLAlchemy")
```

## 3. Componentes de la API

```mermaid
C4Component
  title Componentes · API de FiscalMatch
  Container(web, "Portal", "React")
  ContainerDb(bd, "Base de datos", "PostgreSQL 16")
  Container_Boundary(api, "API") {
    Component(auth, "routers_auth", "FastAPI", "POST /api/auth/login, GET /api/auth/yo; login fallido a bitácora")
    Component(cfdi, "routers_cfdi", "FastAPI", "Carga (parsear → frontera por agencia → UUID único → validar → archivar → conciliar), listado, detalle y XML")
    Component(oper, "routers_operacion", "FastAPI", "Cola de excepciones, resolución (409 si la transición es inválida), tablero, CSV, bitácora, carga de reportes y corrida por periodo; sólo ANALISTA/ADMIN")
    Component(deps, "deps", "Python", "Identidad desde el JWT releída de la base, requiere_rol, frontera por agencia, registrar_auditoria")
    Component(seg, "seguridad", "hashlib · hmac", "PBKDF2-SHA256 para contraseñas y JWT HS256 firmado a mano (alg fijado por el servidor)")
    Component(val, "validacion", "xml.etree · Decimal · zoneinfo", "parsear_cfdi (fiel: descuento, retenciones, impuestos locales, conceptos), cuadres del comprobante y validar (13 reglas)")
    Component(conc, "conciliacion", "Python puro + Session", "conciliar (umbral Decimal truncado; un reporte concilia un comprobante), planear_corrida, conciliar_cfdi (FOR UPDATE; no reduce lo conciliado), resolver_manual")
    Component(rep, "reportes", "Python + Session", "cargar_reporte: cuadre líneas = encabezado, huella sha256 idempotente, conflictos")
    Component(corr, "corridas", "Python puro + Session", "cifras_de_control (K1–K8) y conciliar_periodo: se detiene si reduciría lo conciliado; registra la corrida")
    Component(conf, "config + esquema", "pydantic-settings · inspect", "Revisión por ambiente (FM_AMBIENTE) y del esquema vivo al arrancar")
    Component(modelo, "models + db", "SQLAlchemy 2", "Agencia, Usuario, Cfdi, Validacion, ReporteVenta, CargaReporteVenta, Conciliacion (con su regla), CorridaConciliacion, EventoAuditoria; importes BIGINT")
  }
  Rel(web, auth, "Inicia sesión")
  Rel(web, cfdi, "Carga y consulta")
  Rel(web, oper, "Opera")
  Rel(auth, seg, "Verifica contraseña y emite token")
  Rel(cfdi, deps, "Identidad, rol y bitácora")
  Rel(oper, deps, "Identidad, rol y bitácora")
  Rel(cfdi, val, "Parsea y valida")
  Rel(cfdi, conc, "Concilia lo validado")
  Rel(oper, conc, "Resuelve excepciones")
  Rel(oper, rep, "Carga el reporte de venta")
  Rel(oper, corr, "Corre el periodo")
  Rel(corr, conc, "Planea y aplica veredictos")
  Rel(corr, val, "Cuadre interno de cada CFDI")
  Rel(conc, modelo, "Lee reportes y persiste el veredicto")
  Rel(modelo, bd, "SQL")
```

## 4. Máquina de estados del CFDI

```mermaid
stateDiagram-v2
  [*] --> VALIDADO: carga · pasan las 13 reglas
  [*] --> RECHAZADO: carga · falla alguna regla (se archiva con su desglose)
  VALIDADO --> CONCILIADO: conciliar · MATCH
  VALIDADO --> EN_EXCEPCION: conciliar · PARCIAL o NO_MATCH
  EN_EXCEPCION --> CONCILIADO: resolver(aceptar) · MANUAL
  EN_EXCEPCION --> EN_EXCEPCION: resolver(no aceptar) · sigue en la cola
  EN_EXCEPCION --> CONCILIADO: re-conciliar · llegó el reporte
  CONCILIADO --> CONCILIADO: re-conciliar · sigue cuadrando (una aceptación manual no la toca el motor)
  RECHAZADO --> [*]
```

Re-conciliar NUNCA saca de CONCILIADO (invariante INV1, ADR 0005): si con las reglas vigentes un comprobante
conciliado dejaría de cuadrar, `conciliar_cfdi` lanza `ReduceLoConciliado` y la corrida del periodo se detiene
sin aplicar nada (DETENIDA, 409).

Inválidas (prueba en `docs/reglas.md`, sección 6): conciliar un RECHAZADO o RECIBIDO, resolver algo que no
esté EN_EXCEPCION (la API responde 409 sin cambios ni bitácora). RECIBIDO existe en el enum pero la carga
dictamina en la misma transacción, así que nunca se persiste.

## 5. Despliegue

No hay despliegue en la nube (ni Vercel, ni Render, ni otro): la pila corre con `docker compose` y el CI
construye y arranca las mismas imágenes. Ver [`RUNBOOK.md`](../../RUNBOOK.md).

```mermaid
flowchart LR
  navegador["Navegador"] -- ":5173" --> web["web · nginx-unprivileged<br/>usuario 101"]
  web -- "/api → api:8000" --> api["api · python:3.12-slim<br/>uvicorn, usuario 10001"]
  api -- "db:5432" --> db[("db · postgres:16-alpine<br/>volumen datos-db")]
```
