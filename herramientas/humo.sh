#!/usr/bin/env bash
# Prueba de humo de FiscalMatch: sale con 0 sólo si la API (y el portal, si se da) responden como deben.
#
#   herramientas/humo.sh <url-api> [url-portal]
#   herramientas/humo.sh http://localhost:8000 http://localhost:5173      # pila de docker compose
#   herramientas/humo.sh demo [url]                                       # la demo: página, portal y API
#
# La usan el job «imagen» del CI (contra la imagen recién construida y PostgreSQL) y el RUNBOOK.
# Cada llamada espera hasta HUMO_TIMEOUT segundos (90 por omisión) a que el servicio arranque.
set -uo pipefail

DEMO=""
if [ "${1:-}" = "demo" ]; then
  DEMO="${2:-https://ch-demo-fiscalmatch.vercel.app}"
  DEMO="${DEMO%/}"
  set -- "$DEMO" "$DEMO/portal"
fi
API="${1:?uso: herramientas/humo.sh <url-api> [url-portal] | demo [url]}"
FRONT="${2:-}"
TIMEOUT="${HUMO_TIMEOUT:-90}"
API="${API%/}"
FRONT="${FRONT%/}"
fallas=0

ok()    { echo "  ok    $1"; }
falla() { echo "  FALLA $1"; fallas=$((fallas + 1)); }

# Espera a que /health conteste (el contenedor puede tardar en crear el esquema).
esperar() {
  local url="$1" limite=$((SECONDS + TIMEOUT))
  until curl -fsS --max-time 5 "$url" >/dev/null 2>&1; do
    if [ "$SECONDS" -ge "$limite" ]; then return 1; fi
    sleep 2
  done
}

echo "humo: API ${API}"
if esperar "${API}/health"; then
  salud="$(curl -fsS --max-time 10 "${API}/health")"
  if printf '%s' "$salud" | grep -q '"estado":"ok"'; then ok "/health estado=ok"; else falla "/health: ${salud:0:200}"; fi
else
  falla "/health no respondió en ${TIMEOUT} s"
fi

version="$(curl -fsS --max-time 10 "${API}/api/version" 2>&1)"
if printf '%s' "$version" | grep -q '"nombre":"FiscalMatch API"'; then
  ok "/api/version $(printf '%s' "$version" | sed -n 's/.*"version":"\([^"]*\)".*/\1/p')"
else
  falla "/api/version: ${version:0:200}"
fi

# Contesta la app (no un proxy): una ruta protegida sin token es 401.
codigo="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "${API}/api/auth/yo")"
if [ "$codigo" = "401" ]; then ok "/api/auth/yo sin token → 401"; else falla "/api/auth/yo sin token → ${codigo}"; fi

# Toca la base: el login consulta usuarios y deja el intento fallido en la bitácora.
codigo="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 -H 'Content-Type: application/json' \
  -d '{"email":"humo@fiscalmatch.invalid","password":"no-existe"}' "${API}/api/auth/login")"
if [ "$codigo" = "401" ]; then ok "login inexistente → 401 (base de datos viva)"; else falla "login → ${codigo}"; fi

if [ -n "$FRONT" ]; then
  echo "humo: portal ${FRONT}"
  if esperar "${FRONT}/"; then
    if curl -fsS --max-time 10 "${FRONT}/" | grep -qi '<div id="raiz"'; then ok "portal sirve la SPA"; else falla "portal sin #raiz"; fi
  else
    falla "el portal no respondió en ${TIMEOUT} s"
  fi
  codigo="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "${FRONT}/excepciones")"
  if [ "$codigo" = "200" ]; then ok "ruta profunda → index.html"; else falla "ruta profunda → ${codigo}"; fi
  origen="$(printf '%s' "$FRONT" | cut -d/ -f1-3)"                 # el portal llama a /api en su mismo origen
  if curl -fsS --max-time 10 "${origen}/api/version" | grep -q '"nombre":"FiscalMatch API"'; then
    ok "el portal reenvía /api a la API"
  else
    falla "el proxy /api del portal no llega a la API"
  fi
fi

if [ -n "$DEMO" ]; then
  echo "humo: página de la demo ${DEMO}"
  if curl -fsS --max-time 10 "${DEMO}/" | grep -q 'src="app.mjs"'; then ok "la página carga"; else falla "la página no es la de demo/"; fi
  # Lo publicado es lo del repo: la página corre exactamente la copia del motor que revisan las pruebas.
  if curl -fsS --max-time 10 "${DEMO}/motor.mjs" | cmp -s - "$(dirname "$0")/../demo/motor.mjs"; then
    ok "su motor es el del repositorio"
  else
    falla "su motor no es el de demo/motor.mjs: hay que volver a publicar"
  fi
  if curl -fsS --max-time 10 "${DEMO}/facturas/" | grep -q 'src="/facturas/app.mjs"'; then
    ok "«Concilia tus facturas» carga"
  else
    falla "/facturas/ no es la página de demo/facturas/"
  fi
  if curl -fsS --max-time 10 "${DEMO}/facturas/motor/tally.json" | python3 -c '
import json, pathlib, sys
raiz, archivos = pathlib.Path(sys.argv[1]), json.load(sys.stdin)["archivos"]
rutas = {"puente.py": raiz / "demo/facturas/puente.py"}
sys.exit(any(texto != rutas.get(r, raiz / "backend" / r).read_text(encoding="utf-8") for r, texto in archivos.items()))
' "$(dirname "$0")/.."; then
    ok "y corre el motor del repositorio"
  else
    falla "/facturas/ no corre el motor de backend/app: hay que volver a publicar"
  fi
fi

if [ "$fallas" -gt 0 ]; then
  echo "humo: ${fallas} falla(s)"
  exit 1
fi
echo "humo: todo responde"
