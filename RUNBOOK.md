# Runbook · FiscalMatch

## Dónde corre

El sistema completo corre en local: la pila se levanta con `docker compose` (`docker-compose.yml`) y el CI
construye y ARRANCA esas mismas imágenes en cada cambio (job `imagen` de `.github/workflows/ci.yml`). No se
publica ninguna imagen. En la nube sólo está la demo, con datos inventados: ver «La demo pública».

| Pieza | Imagen | Puerto | Notas |
|---|---|---|---|
| `db` | `postgres:16-alpine` | 5432 | volumen `datos-db`; `pg_isready` como healthcheck |
| `api` | `backend/Dockerfile` (`python:3.12-slim`, usuario 10001) | 8000 | crea el esquema al arrancar (`create_all`); `/health` |
| `web` | `frontend/Dockerfile` (`nginx-unprivileged`, usuario 101) | 5173 | SPA; reenvía `/api` a `api:8000` |

Variables de la API (prefijo `FM_`): `FM_AMBIENTE` (desarrollo | pruebas | produccion), `FM_DATABASE_URL`,
`FM_JWT_SECRET`, `FM_RFC_RECEPTOR_ESPERADO`, `FM_TOLERANCIA_CENTAVOS`, `FM_TOLERANCIA_PORCENTAJE`. Los valores de
`docker-compose.yml` son de desarrollo (y la revisión de producción los rechaza).

## Arrancar (local)

```bash
make up      # construye y levanta db → api → web
make seed    # agencias, usuarios demo (contraseña demo1234), reportes y 24 CFDIs por la validación real
make humo    # herramientas/humo.sh http://localhost:8000 http://localhost:5173 → debe salir con 0
```

La prueba de humo revisa `/health`, `/api/version`, que una ruta protegida sin token dé 401 (contesta la app),
que un login inexistente dé 401 (la base está viva y la bitácora escribe), que el portal sirva la SPA y sus
rutas profundas, y que el proxy `/api` del portal llegue a la API.

E2E del portal por rol (Playwright, Node 20 o más; `PW_CANAL=chrome` usa el Chrome del sistema):

```bash
make e2e              # 14 escenarios de lectura contra la pila sembrada (E2E_MODO=ensayo: sin navegador)
make e2e-escritura    # E01, el único que escribe: exige E2E_CANDADO=E01 y un portal local
make seed             # después de E01, para volver a los datos que esperan los escenarios de lectura
```

## La demo pública

https://ch-demo-fiscalmatch.vercel.app · proyecto `ch-demo-fiscalmatch` de Vercel, que **no** está conectado a Git: se
publica a mano desde una carpeta armada con lo que hay en el repo.

| Ruta | Qué es | De dónde sale |
|---|---|---|
| `/` | «Haz que adivine»: una copia del reparto en JavaScript | `demo/` (ahí viven también los encabezados y las rutas, en `vercel.json`) |
| `/facturas/` | «Concilia tus facturas»: el motor de Python, corriendo en el navegador del visitante | `demo/facturas/`, y `backend/app` con el intérprete que baja `despliegue/motor_navegador.py` |
| `/portal/` | El portal completo | `frontend/`, construido con base `/portal/` |
| `/api`, `/health` | La API como función, con SQLite en `/tmp` y sembrada en cada arranque | `backend/app`, `seed/` y `despliegue/api.py` |

```bash
despliegue/armar_demo.sh                     # deja en .demo/ lo que se publica
cd .demo
vercel link --project ch-demo-fiscalmatch    # sólo la primera vez
vercel deploy                                # vista previa: abrirla y revisarla
vercel promote <url-de-la-vista-previa>
cd .. && herramientas/humo.sh demo           # páginas, portal y API, y que los motores publicados sean los del repo
```

Si cambia `repartir` en `backend/app/services/conciliacion.py`, `backend/tests/test_demo.py` falla hasta que
`demo/motor.mjs` vuelva a decidir lo mismo; después hay que publicar. «Concilia tus facturas» no lleva copia: sólo hay que
publicar. Para probarla en local, primero `python3 despliegue/motor_navegador.py`. Para revertir: `vercel rollback` y otra vez
`herramientas/humo.sh demo`.

## Operar un periodo

La carga de un CFDI lo valida y lo archiva (VALIDADO, o NO_CONCILIABLE si es P o T); **no lo concilia**. La
conciliación la hace la corrida del periodo, que decide por conjuntos: el resultado no depende del orden de carga.

1. El sistema de ventas manda el reporte del periodo: `POST /api/reportes-venta` (analista o administrador) con
   `periodo`, `total_declarado_centavos`, `lineas_declaradas` y sus líneas (comisiones positivas, devoluciones o
   ajustes NEGATIVOS, líneas en cero; cada una con su `clave`). Si no cuadra con el encabezado, 422 sin cargar
   nada; si una clave ya existe en el periodo, 409. Recargar el mismo contenido responde 200 con la carga original.
2. `POST /api/periodos/{periodo}/conciliar` concilia y registra las cifras de control (`GET /api/corridas`). Si
   `cuadra` es falso, `descuadres` dice qué cuadre falló (K0–K8 en `docs/reglas.md`). `reducciones_legitimas`
   lista lo que dejó de estar conciliado por una cancelación o una baja. Si responde **409 (DETENIDA)**, una
   REGLA (p. ej. el veto por método de pago recién encendido) sacaría de CONCILIADO a los comprobantes de
   `detalle`: no se aplicó nada; revisar la bandera antes de repetir. Un cambio de tolerancia NO la detiene: los
   pares vigentes se conservan.
3. En la cola, un EMPATE (2+ líneas iguales o 2+ CFDIs por la misma línea) lo decide el analista:
   `POST /api/conciliaciones/{id}/resolver` con `aceptar: true` y la `reporte_id` elegida (409 si ya la ampara otro).
4. Cancelación ante el SAT (con el acuse o la consulta de estatus): `POST /api/cfdis/{id}/cancelar` con su
   `motivo`. El CFDI deja de amparar y su línea vuelve a pendiente; queda en la bitácora.
5. Baja decidida por una persona: `POST /api/conciliaciones/{id}/baja` con su `motivo`; queda su nombre.
6. Volver atrás: `POST /api/periodos/{periodo}/restaurar` con `corrida_id` (o `hasta`, una fecha) y `motivo`.
   Lo cancelado después no se restaura y se informa en `detalle`.
7. Registro previo desde los metadatos del SAT (aún sin XML): `POST /api/cfdis/previos`. Cuando el agente sube el
   original, lo sustituye en el MISMO registro (200) y conserva su bitácora, su cancelación y sus relaciones.

Banderas de la conciliación (`FM_`): `BASE_CONCILIACION` = `BASE` (por omisión: SubTotal − Descuento contra la
comisión, con el IVA verificado aparte contra `TASA_IVA`) o `NETO` (Total contra comisión neta; ADR 0006);
`REGLA_VETO_METODO_PAGO` (apagada) veta la relación si no es PUE con forma de pago definida. El receptor esperado
se configura completo: `RFC_RECEPTOR_ESPERADO`, `NOMBRE_RECEPTOR_ESPERADO`, `REGIMEN_RECEPTOR_ESPERADO` y
`CP_RECEPTOR_ESPERADO`. `python -m app.core.config` las lista.

## Cambiar de versión

1. Todo cambio entra por PR a `main` con los checks en verde: `ci` (pruebas en PostgreSQL y SQLite, front,
   imágenes) y `seguridad` (confidencialidad, gitleaks, CodeQL, Semgrep, Trivy, SBOM).
2. En la máquina donde corre: `git pull && make up && make humo`.
3. **Si el cambio toca el esquema**: `create_all` crea tablas nuevas pero NO altera las existentes. Para pasar
   una base anterior al 20-nov-2026 a importes BIGINT y UUID normalizados (probado en PostgreSQL 16):

   ```bash
   docker compose exec -T db psql -U fiscalmatch -d fiscalmatch <<'SQL'
   BEGIN;
   ALTER TABLE cfdis ALTER COLUMN subtotal_centavos TYPE BIGINT,
                     ALTER COLUMN impuestos_centavos TYPE BIGINT,
                     ALTER COLUMN total_centavos TYPE BIGINT;
   ALTER TABLE reportes_venta ALTER COLUMN comision_centavos TYPE BIGINT;
   ALTER TABLE conciliaciones ALTER COLUMN diferencia_centavos TYPE BIGINT;
   UPDATE cfdis SET uuid = upper(uuid) WHERE uuid <> upper(uuid);
   COMMIT;
   SQL
   ```

   Si el `UPDATE` choca con la llave única, había dos CFDIs con el mismo UUID en distinta capitalización:
   es un duplicado real que hay que revisar a mano antes de repetir.

   Para pasar una base anterior al 25-nov-2026 (la conciliación guarda su regla y la base comparada; el CFDI
   guarda tipo, descuento, retenciones, método y forma de pago; estados NO_CONCILIABLE y CANCELADO; varias
   líneas por agencia y periodo, con su clave y su carga). Las tablas nuevas de relaciones, corridas y fotos de
   pares las crea `create_all` al arrancar:

   ```bash
   docker compose exec -T db psql -U fiscalmatch -d fiscalmatch <<'SQL'
   BEGIN;
   ALTER TABLE conciliaciones ADD COLUMN IF NOT EXISTS regla VARCHAR(40) NOT NULL DEFAULT '',
                              ADD COLUMN IF NOT EXISTS monto_comparado_centavos BIGINT NOT NULL DEFAULT '0',
                              ADD COLUMN IF NOT EXISTS base_comparacion VARCHAR(10) NOT NULL DEFAULT '';
   ALTER TYPE estadocfdi ADD VALUE IF NOT EXISTS 'NO_CONCILIABLE';
   ALTER TYPE estadocfdi ADD VALUE IF NOT EXISTS 'CANCELADO';
   ALTER TABLE cfdis ADD COLUMN IF NOT EXISTS tipo_comprobante VARCHAR(1) NOT NULL DEFAULT 'I',
                     ADD COLUMN IF NOT EXISTS descuento_centavos BIGINT NOT NULL DEFAULT '0',
                     ADD COLUMN IF NOT EXISTS retenciones_centavos BIGINT NOT NULL DEFAULT '0',
                     ADD COLUMN IF NOT EXISTS metodo_pago VARCHAR(3) NOT NULL DEFAULT '',
                     ADD COLUMN IF NOT EXISTS forma_pago VARCHAR(2) NOT NULL DEFAULT '',
                     ADD COLUMN IF NOT EXISTS origen VARCHAR(10) NOT NULL DEFAULT 'XML',
                     ADD COLUMN IF NOT EXISTS motivo_estado VARCHAR(300) NOT NULL DEFAULT '';
   CREATE TABLE IF NOT EXISTS cargas_reporte_venta (
       id SERIAL PRIMARY KEY,
       periodo VARCHAR(10) NOT NULL,
       referencia VARCHAR(60) NOT NULL,
       huella VARCHAR(64) NOT NULL CONSTRAINT cargas_reporte_venta_huella_key UNIQUE,
       lineas_declaradas INTEGER NOT NULL,
       total_declarado_centavos BIGINT NOT NULL,
       cargada_por VARCHAR(200) NOT NULL,
       cargada_en TIMESTAMP WITH TIME ZONE NOT NULL
   );
   CREATE INDEX IF NOT EXISTS ix_cargas_reporte_venta_periodo ON cargas_reporte_venta (periodo);
   ALTER TABLE reportes_venta DROP CONSTRAINT IF EXISTS uq_periodo_agencia;
   ALTER TABLE reportes_venta ADD COLUMN IF NOT EXISTS clave VARCHAR(80),
                              ADD COLUMN IF NOT EXISTS carga_id INTEGER
                                  CONSTRAINT reportes_venta_carga_id_fkey REFERENCES cargas_reporte_venta (id);
   UPDATE reportes_venta SET clave = rfc_agencia || '#1' WHERE clave IS NULL;
   ALTER TABLE reportes_venta ALTER COLUMN clave SET NOT NULL;
   ALTER TABLE reportes_venta ADD CONSTRAINT uq_periodo_clave UNIQUE (periodo, clave);
   COMMIT;
   SQL
   ```

   Las líneas anteriores (una por agencia y periodo) reciben la clave `RFC#1`, la misma que deriva el cargador.
   Sin esta migración la API no arranca: `EsquemaDesactualizado` dice qué columna o qué valor del ENUM falta.

   Las migraciones se aplican en orden y son las que prueba `backend/tests/test_esquema_postgres.py`: parte del
   esquema del 19-nov-2026, aplica los bloques `SQL` de esta sección tal cual y exige que el resultado, después
   de `create_all`, sea idéntico al esquema que crea el código desde cero.

## Revertir (no ensayado en un ambiente compartido: no existe)

1. Respaldo antes de tocar nada:
   `docker compose exec -T db pg_dump -U fiscalmatch -d fiscalmatch > respaldo_$(date +%F).sql`
2. Volver a la versión anterior: `git checkout <commit-anterior> && make up && make humo`.
3. Ampliar una columna a BIGINT es compatible hacia atrás (el código anterior lee y escribe igual); no hace
   falta deshacer la migración. Para restaurar datos: `docker compose exec -T db psql -U fiscalmatch -d
   fiscalmatch < respaldo_AAAA-MM-DD.sql` sobre una base vacía.
4. Empezar de cero (BORRA los datos): `docker compose down -v && make up && make seed`.

## Diagnóstico

| Síntoma | Causa probable | Qué hacer |
|---|---|---|
| `api` no arranca: `EsquemaDesactualizado: ... falta la columna ...` | La base es de una versión anterior y no se le aplicó su migración | Aplicar los bloques SQL de «Cambiar de versión» en orden y volver a `make up` |
| `api` reinicia en bucle con `connection refused` | La base aún no acepta conexiones o `FM_DATABASE_URL` apunta mal | `docker compose logs db api`; el `depends_on: service_healthy` espera a `pg_isready` |
| Carga de un CFDI grande responde 500 `NumericValueOutOfRange` | Base creada antes del cambio a BIGINT | Aplicar la migración de «Cambiar de versión» |
| Un CFDI cae en la quincena «equivocada» | La Fecha es hora LOCAL del lugar de expedición | Esperado: decide la parte de fecha, sin reinterpretar zonas (ADR 0004); revisar la Fecha del XML |
| `409` al cargar | El UUID ya existe (también en otra capitalización) | Esperado: reenvío idempotente; un CFDI corregido lleva UUID nuevo |
| `409` al resolver | El CFDI ya no está EN_EXCEPCION | Esperado (ADR 0003); refrescar la cola |
| `make seed` falla con `No module named app.seed` | Makefile anterior al 20-nov-2026 | Actualizar: ahora monta `seed/` en la imagen de la API |
| El portal carga pero todo da 502 | `web` no resuelve el host `api` (fuera de compose) | Levantar con `make up` o, a mano, `--add-host api:<ip de la API>` |

## Riesgos conocidos

- `FM_JWT_SECRET` tiene un valor de desarrollo por omisión. Con `FM_AMBIENTE=produccion` la API se niega a
  arrancar con él (o con cualquier llave del repositorio, corta, o con una base local o de pruebas); en
  `desarrollo` arranca igual. Antes de encender un ambiente compartido: `python -m app.core.config` (desde
  `backend/`, con sus variables) lista adónde va cada cosa y sale con 1 si algo no corresponde.
- CORS sólo permite `localhost:5173`; el portal de compose no lo necesita porque llama por el mismo origen.
- En la demo pública cualquiera puede entrar con cualquier rol: la contraseña de sus usuarios y su llave de firma están en
  este repositorio. Sólo tiene datos inventados y cada función guarda los suyos: dos visitantes pueden no ver lo mismo.
- La API no limita el tamaño de la carga: sólo el proxy del portal (20 MB). No exponer el puerto 8000 fuera
  de la red de compose sin un límite delante.
- Dos CFDIs SIN timbre chocan en la llave única de `uuid` (vacío): el segundo recibe 409 en vez del 422 de
  UUID_PRESENTE (ver `docs/reglas.md`, «Lo que NO cubre»).
- No hay herramienta de migraciones (Alembic): los cambios de esquema se documentan aquí, pero ya no a ciegas.
  `backend/tests/test_esquema_postgres.py` aplica estos bloques SQL sobre el esquema del 19-nov y exige el
  esquema que crea el código; y la API se niega a arrancar (`EsquemaDesactualizado`) si a la base le falta
  una columna o tiene otro tipo, en vez de responder 500 en la primera consulta.
