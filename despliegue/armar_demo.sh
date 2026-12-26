#!/usr/bin/env bash
# Arma en .demo/ lo que se publica: las páginas de demo/ en la raíz, el portal en /portal/ y la API como función.
#
#   despliegue/armar_demo.sh        # después: vercel deploy .demo   (RUNBOOK.md, «La demo pública»)
set -euo pipefail
raiz=$(cd "$(dirname "$0")/.." && pwd)
demo=$raiz/.demo

mkdir -p "$demo"
find "$demo" -mindepth 1 -maxdepth 1 ! -name .vercel -exec rm -rf {} +      # .vercel liga la carpeta con su proyecto

mkdir -p "$demo/api/_tally"
cp "$raiz/despliegue/api.py" "$demo/api/index.py"
cp -r "$raiz/backend/app" "$raiz/seed" "$demo/api/_tally/"
find "$demo/api" -name __pycache__ -prune -exec rm -rf {} +
# Las mismas versiones que la API; el servidor y PostgreSQL no hacen falta en la función.
grep -vE '^(#|$|uvicorn|uvloop|httptools|watchfiles|websockets|psycopg)' "$raiz/backend/requirements.txt" > "$demo/requirements.txt"

python3 "$raiz/despliegue/motor_navegador.py"      # el motor de «Concilia tus facturas»
cp -r "$raiz/demo" "$demo/public"
rm -rf "$demo/public/facturas/"{puente.py,__pycache__}      # el puente viaja dentro de motor/tally.json
mv "$demo/public/vercel.json" "$demo/"
cd "$raiz/frontend"
npm ci --no-audit --no-fund
npx tsc --noEmit
npx vite build --base=/portal/ --outDir "$demo/public/portal" --emptyOutDir
echo "demo armada en $demo"
