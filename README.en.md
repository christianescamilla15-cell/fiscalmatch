# Tally · `fiscalmatch`

[![ci](https://github.com/christianescamilla15-cell/fiscalmatch/actions/workflows/ci.yml/badge.svg)](https://github.com/christianescamilla15-cell/fiscalmatch/actions/workflows/ci.yml)
[![seguridad](https://github.com/christianescamilla15-cell/fiscalmatch/actions/workflows/seguridad.yml/badge.svg)](https://github.com/christianescamilla15-cell/fiscalmatch/actions/workflows/seguridad.yml)

[Español](README.md) · **English**

**Reconciles invoices without guessing: whatever doesn’t match goes to a person, with the reason.**

Twice a month, agencies invoice the commission on what they sold. Tally checks that each invoice (CFDI 4.0, Mexico’s
electronic invoice) is well formed and compares it with the sales report. When two invoices compete for the same sale, it
doesn’t take the first one: an analyst decides, and the system records who did.

**[Make it guess](https://ch-demo-fiscalmatch.vercel.app/?lang=en)**: shuffle, in your browser, the order in which five
invoices arrive. An ordinary program gives 12 different answers; Tally gives one.

[![The same five invoices in 120 orders: the ordinary program gave 12 different answers and Tally a single one](docs/capturas/demo-en.png)](https://ch-demo-fiscalmatch.vercel.app/?lang=en)

## What it decides on its own, and what it doesn’t

| What arrives | What it does |
|---|---|
| The invoice matches its sale, or differs by at most $1 or 0.5% | Reconciles it |
| It differs by more | To review, with the difference to the cent |
| Two identical invoices for one sale, or two identical sales for one invoice | To review: the analyst chooses |
| No sale reported for that half-month | To review |
| The VAT doesn’t correspond to the amount | To review, even if the amount matches |
| It is addressed to someone else, doesn’t add up, or isn’t CFDI 4.0 | Rejects it and names the rule that failed |
| It is cancelled with the tax authority after being reconciled | The sale goes back to pending |
| An agency asks for another agency’s invoice | Doesn’t hand it over |

## The portal

Each agency uploads its invoices and sees only its own. The analyst gets the queue of whatever didn’t match, with the reason
for each one. **[Open it on made-up data](https://ch-demo-fiscalmatch.vercel.app/portal/)** (in Spanish); the test users are
listed right there.

[![The analyst’s panel: 24 invoices, 14 reconciled and 7 under review, each with its reason](docs/capturas/tablero.png)](https://ch-demo-fiscalmatch.vercel.app/portal/)

## With your own invoices

**[Match them in the browser](https://ch-demo-fiscalmatch.vercel.app/facturas/?lang=en)**: choose your XML files, or the ZIP you
download from the tax authority (SAT), and a sheet with what you expect to collect or pay. There is nothing to install and your
files never leave your machine: the page downloads the engine and runs it there. A test requires it to give the same answer as
the command.

It also runs from the terminal, with no database:

```bash
cd backend && pip install -r requirements.txt
python -m app.carpeta tests/golden/lote_2026_09/cfdis ../ejemplo/esperado.csv \
  --receptor FMA240101AB1 --cp 06600 --salida resultado.csv
```

The sheet is a CSV with `rfc`, `importe` (amount before VAT) and `fecha` (date); `clave` (your reference) is optional. For
each invoice, `resultado.csv` says whether it matched, with which sale and, if not, why. It also lists the sales nobody
invoiced. It uses the same rules as the portal: on the comparison batch it gives the same answers, except for the invoice
that was cancelled at the tax authority (SAT), because that is not looked up. Its messages are in Spanish.

## How it is tested

| | |
|---|---|
| Rules | [153 rules](docs/reglas.md) (in Spanish), each with its own test. Another test checks that none is missing |
| Comparison batch | 33 synthetic invoices with their outcome declared by hand, invoice by invoice and rule by rule. All 33 agree. If the batch is altered, the test catches it |
| Order of arrival | All 120 ways of ordering five invoices give the same result |
| Demo | The page runs a JavaScript copy of the matching. On 3,000 random cases it decides the same as the engine, for the same reason |
| Control totals | Nine checks on every run. Each one has a case built to break it |
| At the same time | A cancellation in the middle of a run, two runs at once, and the same report loaded twice, against a real PostgreSQL |
| Portal | 15 walkthroughs in a browser, as an agency and as an analyst |

```bash
make up && make seed    # portal at http://localhost:5173 · password for the demo users: demo1234
```

## What it is not

- **It doesn’t query the tax authority.** It only checks the form of the certificate number, and a person records cancellations.
- **The demo keeps nothing.** The published portal is born with the same made-up data every time it starts. The full system,
  with PostgreSQL, runs on your machine with Docker.
- **One invoice per sale.** If a sale is invoiced in parts, the analyst decides.
- **A single VAT rate.** An invoice with another legitimate rate, such as the border one, also goes to review.
- **The data is made up**: test tax IDs, and synthetic seals and fiscal folios.

The rest is detail for anyone who wants to read the code. The code, its comments and the documents are in Spanish.

## Stack

Python 3.12 · FastAPI · SQLAlchemy 2 · PostgreSQL · React 19 + Vite · TypeScript · Docker Compose · Playwright

The package, the API and the database keep the technical name `fiscalmatch`.

## Where to look

| | |
|---|---|
| Matching engine | [`conciliacion.py`](backend/app/services/conciliacion.py): decides over whole sets, so the order of arrival doesn’t matter |
| Invoice checks | [`validacion.py`](backend/app/services/validacion.py): 13 rules, all of them evaluated and reported |
| Control totals and restore | [`corridas.py`](backend/app/services/corridas.py): every run keeps a snapshot of its pairs and can be restored |
| Architecture | [C4 diagrams and the invoice’s state machine](docs/arquitectura/README.md), and [six decisions](docs/adr/) with their alternatives |
| API contract | [`openapi.json`](docs/api/openapi.json), versioned and checked by a test |
| Operation | [`RUNBOOK.md`](RUNBOOK.md): start-up, schema migration and rollback |

## Security

Private reporting channel in [`SECURITY.md`](SECURITY.md). Every change goes through CodeQL, Semgrep, Trivy, gitleaks, an SBOM
and a confidentiality check.

## Origin and license

An original project, built from scratch: it contains no code, data or references from any client. [MIT](LICENSE) license.
