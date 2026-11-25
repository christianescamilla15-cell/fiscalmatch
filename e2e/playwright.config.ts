// E2E del portal de FiscalMatch por rol, contra la pila LOCAL (docker compose + make seed). Nunca contra otra.
//
//   make up && make seed                                  # la pila con los datos conocidos
//   npm ci --prefix e2e && npx --prefix e2e playwright install --with-deps chromium
//   npm test --prefix e2e                                 # modo lectura (por omisión)
//   E2E_MODO=ensayo npm test --prefix e2e                 # sin navegador: valida la matriz y lista los pasos
//   E2E_MODO=ejecutar E2E_CANDADO=E01 npm test --prefix e2e -- --grep @escritura   # el escenario que escribe
//
// E2E_URL cambia el portal (sólo localhost o 127.0.0.1 para escribir); PW_CANAL=chrome usa el Chrome del
// sistema en vez del Chromium de Playwright.
import { defineConfig, devices } from '@playwright/test'

export default defineConfig({
  testDir: '.',
  testMatch: /.*\.e2e\.ts$/,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  retries: 0,
  // Lo que escribe va en serie y al final; los escenarios de lectura comparten la misma base sembrada.
  workers: 1,
  fullyParallel: false,
  reporter: [['list'], ['html', { open: 'never', outputFolder: 'playwright-report' }]],
  outputDir: 'test-results',
  use: {
    baseURL: process.env.E2E_URL || 'http://localhost:5173',
    locale: 'es-MX',
    timezoneId: 'America/Mexico_City',
    acceptDownloads: true,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [
    {
      name: 'escritorio',
      use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 1000 }, channel: process.env.PW_CANAL || undefined },
    },
  ],
})
