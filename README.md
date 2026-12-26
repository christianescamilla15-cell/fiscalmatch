# Tally · `fiscalmatch`

[![ci](https://github.com/christianescamilla15-cell/fiscalmatch/actions/workflows/ci.yml/badge.svg)](https://github.com/christianescamilla15-cell/fiscalmatch/actions/workflows/ci.yml)
[![seguridad](https://github.com/christianescamilla15-cell/fiscalmatch/actions/workflows/seguridad.yml/badge.svg)](https://github.com/christianescamilla15-cell/fiscalmatch/actions/workflows/seguridad.yml)

**Español** · [English](README.en.md)

**Concilia facturas sin adivinar: lo que no cuadra le llega a una persona, con el motivo.**

Cada quincena, las agencias facturan la comisión de lo que vendieron. Tally revisa que cada factura (CFDI 4.0) esté bien
hecha y la compara con el reporte de ventas. Cuando dos facturas compiten por la misma venta, no toma la primera: la
decisión queda en manos de un analista, y el sistema guarda quién la tomó.

**[Haz que adivine](https://ch-demo-fiscalmatch.vercel.app/?lang=es)**: revuelve en tu navegador el orden en que llegan cinco
facturas. Un programa común da 12 respuestas distintas; Tally, una.

[![Las mismas cinco facturas en 120 órdenes: el programa común dio 12 respuestas distintas y Tally una sola](docs/capturas/demo-es.png)](https://ch-demo-fiscalmatch.vercel.app/?lang=es)

## Qué decide solo y qué no

| Lo que llega | Lo que hace |
|---|---|
| La factura coincide con su venta, o difiere a lo más $1 o 0.5 % | La concilia |
| Difiere más | A revisión, con la diferencia al centavo |
| Dos facturas iguales para una venta, o dos ventas iguales para una factura | A revisión: el analista elige |
| No hay venta reportada en esa quincena | A revisión |
| El IVA no corresponde al importe | A revisión, aunque el importe cuadre |
| Es para otro receptor, no suma o no es CFDI 4.0 | La rechaza y dice qué regla falló |
| La cancelaron ante el SAT después de conciliarla | La venta vuelve a quedar pendiente |
| Una agencia pide la factura de otra | No la entrega |

## El portal

Cada agencia carga sus facturas y ve sólo las suyas. El analista recibe la cola de lo que no cuadró, con el motivo de cada
una. **[Ábrelo con datos inventados](https://ch-demo-fiscalmatch.vercel.app/portal/)**; ahí mismo vienen los usuarios de prueba.

[![El panel del analista: 24 facturas, 14 conciliadas y 7 en revisión con su motivo](docs/capturas/tablero.png)](https://ch-demo-fiscalmatch.vercel.app/portal/)

## Con tus facturas

**[Concílialas en el navegador](https://ch-demo-fiscalmatch.vercel.app/facturas/)**: eliges tus XML, o el ZIP que baja del SAT,
y una hoja con lo que esperas cobrar o pagar. No hay que instalar nada y los archivos no salen de tu equipo: la página baja el
motor y lo corre ahí mismo. Una prueba exige que conteste lo mismo que el comando.

También desde la terminal, sin base de datos:

```bash
cd backend && pip install -r requirements.txt
python -m app.carpeta tests/golden/lote_2026_09/cfdis ../ejemplo/esperado.csv \
  --receptor FMA240101AB1 --cp 06600 --salida resultado.csv
```

La hoja es un CSV con `rfc`, `importe` (sin IVA) y `fecha`; `clave` es opcional. Para cada factura, `resultado.csv` dice si
cuadró, con qué venta y, si no, por qué. También lista las ventas que nadie facturó. Usa las mismas reglas que el portal: con
el lote de comparación da lo mismo, salvo la factura que está cancelada ante el SAT, porque eso no se consulta.

## Cómo está probado

| | |
|---|---|
| Reglas | [153 reglas](docs/reglas.md), cada una con su prueba. Otra prueba revisa que no falte ninguna |
| Lote de comparación | 33 facturas sintéticas con su resultado declarado a mano, factura por factura y regla por regla. Coinciden las 33. Si se altera el lote, la prueba lo detecta |
| Orden de llegada | Las 120 formas de ordenar cinco facturas dan el mismo reparto |
| Demo | La página corre una copia del reparto en JavaScript. En 3,000 casos al azar decide lo mismo que el motor, y por el mismo motivo |
| Cifras de control | Nueve cuadres en cada corrida. Para cada uno hay un caso hecho para romperlo |
| Al mismo tiempo | Una cancelación a media corrida, dos corridas a la vez y dos cargas del mismo reporte, contra PostgreSQL real |
| Portal | 15 recorridos en un navegador, como agencia y como analista |

```bash
make up && make seed    # portal en http://localhost:5173 · contraseña de los usuarios de la demo: demo1234
```

## Lo que no es

- **No consulta al SAT.** Del certificado sólo revisa la forma, y una cancelación la registra una persona.
- **La demo no guarda nada.** El portal publicado nace con los mismos datos inventados cada vez que arranca. El sistema
  completo, con PostgreSQL, se levanta en tu equipo con Docker.
- **Una factura por venta.** Si una venta se factura en partes, decide el analista.
- **Una sola tasa de IVA.** Una factura con otra tasa legítima, como la fronteriza, también pasa a revisión.
- **Los datos son inventados**: los RFC son de prueba, y los sellos y folios fiscales, sintéticos.

Lo que sigue es el detalle para quien quiera leer el código.

## Cómo fluye

```
Agencia ──carga XML──▶ Validación fiscal ──▶ Motor de conciliación ──▶ Resultados
 (rol limitado)        estructura CFDI 4.0    match vs reportes de venta   panel analista
                       RFC · UUID · totales   MATCH / PARCIAL / NO MATCH   export + audit trail
```

Python 3.12 · FastAPI · SQLAlchemy 2 · PostgreSQL · React 19 + Vite · TypeScript · Docker Compose · Playwright

El paquete, la API y la base conservan el nombre técnico `fiscalmatch`.

## Arquitectura

C4 (contexto, contenedores y componentes), máquina de estados del CFDI y despliegue local en
[`docs/arquitectura/README.md`](docs/arquitectura/README.md); decisiones en [`docs/adr/`](docs/adr/)
(dinero en centavos y `Decimal`, estados por operación, quincena con la fecha local del comprobante, corridas que no reducen lo
conciliado, base de comparación). El contrato de la API está versionado en [`docs/api/openapi.json`](docs/api/openapi.json).

## Cómo ejecutar

Con Docker (PostgreSQL + API + portal):

```bash
make up      # http://localhost:5173 (portal) · http://localhost:8000/docs (API)
make seed    # datos de demostración; la contraseña de todos los usuarios demo es demo1234
make humo    # prueba de humo: debe terminar en «todo responde»
```

El arranque, la migración manual de esquema y la reversa están en [`RUNBOOK.md`](RUNBOOK.md).

## Pruebas

```bash
cd backend && pip install -r requirements-dev.txt
pytest -q                                   # SQLite temporal (la concurrencia exige PostgreSQL; la demo, Chrome)
FM_TEST_DATABASE_URL=postgresql+psycopg://usuario:clave@localhost:5432/fiscalmatch_pruebas \
  FM_EXIGIR_POSTGRES=1 pytest -q            # contra PostgreSQL real, como el CI (o `make test-pg`)
cd ../frontend && npm ci && npm run build   # portal: tipos estrictos y build
cd .. && make up && make seed && make e2e   # E2E del portal por rol con Playwright (Node 20+)
```

El resultado esperado del lote sale de un guion declarado a mano y de una segunda lectura de las reglas escrita aparte, que
no usa el código del sistema (`backend/tests/golden/`). Los recorridos del portal salen de una matriz rol × pantalla ×
función (`e2e/`).

## Seguridad

Política y canal privado de reporte en [`SECURITY.md`](SECURITY.md). Cada cambio pasa por CodeQL, Semgrep,
Trivy (dependencias e imágenes), gitleaks, SBOM y la revisión de confidencialidad (`seguridad.yml`).

## Origen y licencia

Proyecto original, construido de cero: no contiene código, datos ni referencias de ningún cliente. Licencia [MIT](LICENSE).
