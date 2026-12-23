// Escenarios dorados del portal por rol. La MATRIZ (matriz.json) manda: cada escenario que declara se corre
// aquí con sus valores esperados; un escenario sin implementación, o una implementación fuera de la matriz,
// hace fallar la corrida. Selectores por rol y texto; se espera a la red y a lo visible, nunca a un tiempo fijo.
import { mkdirSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test, type Locator, type Page, type TestInfo } from '@playwright/test'

type Rol = 'AGENCIA' | 'ANALISTA'
interface Escenario {
  id: string
  modo: 'lectura' | 'escritura'
  candado?: string
  rol: Rol
  pantalla: string
  pasos: string[]
  esperado: Record<string, any>
  fuente: string
}
interface Matriz {
  roles: Record<Rol, { usuario: string; pista: string; nombre: string; agencia?: string; rfc?: string }>
  matriz: { rol: Rol; pantalla: string; funcion: string; permitida: boolean; escenarios: string[] }[]
  escenarios: Escenario[]
}

const AQUI = dirname(fileURLToPath(import.meta.url))
const MATRIZ: Matriz = JSON.parse(readFileSync(join(AQUI, 'matriz.json'), 'utf8'))
const PASSWORD = 'demo1234' // la de la siembra de demostración (seed/sembrar.py), nunca la de un ambiente real

const MODO = process.env.E2E_MODO || 'lectura'
const CANDADO = process.env.E2E_CANDADO || ''
if (!['ensayo', 'lectura', 'ejecutar'].includes(MODO)) {
  throw new Error(`E2E_MODO='${MODO}': usa ensayo, lectura o ejecutar`)
}

// --------------------------------------------------------------------------------------------- apoyo

/** Un paso con su evidencia: captura de pantalla adjunta al reporte y guardada en evidencia/<id>/. */
async function paso(page: Page, info: TestInfo, id: string, nombre: string, accion: () => Promise<void>) {
  await test.step(nombre, async () => {
    await accion()
    const carpeta = join(AQUI, 'evidencia', id)
    mkdirSync(carpeta, { recursive: true })
    const ruta = join(carpeta, `${String(info.attachments.length + 1).padStart(2, '0')}-${nombre.replace(/[^\p{L}\p{N}]+/gu, '-')}.png`)
    await page.screenshot({ path: ruta, fullPage: true })
    await info.attach(nombre, { path: ruta, contentType: 'image/png' })
  })
}

async function entrarEscribiendo(page: Page, rol: Rol) {
  await page.goto('/')
  await page.getByLabel('Correo').fill(MATRIZ.roles[rol].usuario)
  await page.getByLabel('Contraseña').fill(PASSWORD)
  await entrar(page)
}

async function entrar(page: Page) {
  const login = page.waitForResponse((r) => r.url().endsWith('/api/auth/login'))
  await page.getByRole('button', { name: 'Entrar', exact: true }).click()
  expect((await login).status(), 'el login respondió con error').toBe(200)
}

function panel(page: Page, titulo: string): Locator {
  return page.locator('section').filter({ has: page.getByRole('heading', { name: titulo, exact: true }) })
}

/** El <dd> de la etiqueta EXACTA (por texto, sin expresiones construidas en tiempo de ejecución). */
function dato(contenedor: Locator, etiqueta: string): Locator {
  return contenedor.locator(`xpath=.//dt[normalize-space(.)="${etiqueta}"]/following-sibling::dd[1]`)
}

/** El botón de una pista de acceso: lleva la etiqueta del rol y debajo el correo. */
function pista(page: Page, rol: Rol): Locator {
  return page.getByRole('button').filter({ has: page.getByText(MATRIZ.roles[rol].pista, { exact: true }) })
}

function tarjeta(page: Page, titulo: string): Locator {
  return page.locator('article').filter({ hasText: titulo })
}

async function abrirFolio(page: Page, folio: string) {
  const detalle = page.waitForResponse((r) => /\/api\/cfdis\/\d+$/.test(r.url()) && r.ok())
  await panel(page, 'Comprobantes cargados').getByRole('row').filter({ hasText: folio }).click()
  await detalle
}

async function colaCargada(page: Page): Promise<Locator> {
  const cola = panel(page, 'Cola de excepciones')
  await expect(cola.getByRole('button', { name: 'Resolver' }).first()).toBeVisible()
  return cola
}

/** CSV mínimo (RFC 4180: comillas dobles, comas dentro de comillas). */
function leerCsv(texto: string): string[][] {
  const filas: string[][] = []
  let fila: string[] = []
  let celda = ''
  let entreComillas = false
  for (let i = 0; i < texto.length; i++) {
    const c = texto[i]
    if (entreComillas) {
      if (c === '"' && texto[i + 1] === '"') { celda += '"'; i++ } else if (c === '"') entreComillas = false
      else celda += c
    } else if (c === '"') entreComillas = true
    else if (c === ',') { fila.push(celda); celda = '' } else if (c === '\n') { fila.push(celda); filas.push(fila); fila = []; celda = '' } else if (c !== '\r') celda += c
  }
  if (celda || fila.length) { fila.push(celda); filas.push(fila) }
  return filas
}

// ------------------------------------------------------------------------------------- escenarios

type Implementacion = (page: Page, info: TestInfo, e: Escenario) => Promise<void>

const ESCENARIOS: Record<string, Implementacion> = {
  L01: async (page, info, e) => {
    await paso(page, info, e.id, 'pista de agencia', async () => {
      await page.goto('/')
      await pista(page, 'AGENCIA').click()
    })
    await paso(page, info, e.id, 'entra como agencia', async () => {
      await entrar(page)
      await expect(page.getByRole('heading', { level: 1 })).toHaveText(e.esperado.titulo)
      await expect(page.getByRole('banner')).toContainText(e.esperado.barra)
    })
  },

  L02: async (page, info, e) => {
    await entrarEscribiendo(page, 'AGENCIA')
    await paso(page, info, e.id, 'sus comprobantes y su suma', async () => {
      const rol = MATRIZ.roles.AGENCIA
      await expect(page.getByText(`${rol.agencia} · ${rol.rfc} · ${e.esperado.comprobantes} comprobante(s) por ${e.esperado.suma}`)).toBeVisible()
      const filas = panel(page, 'Comprobantes cargados').getByRole('row')
      await expect(filas).toHaveCount(e.esperado.comprobantes + 1)
      for (const folio of e.esperado.folios) await expect(filas.filter({ hasText: folio })).toHaveCount(1)
    })
  },

  L03: async (page, info, e) => {
    await entrarEscribiendo(page, 'AGENCIA')
    const filas = panel(page, 'Comprobantes cargados').getByRole('row')
    await expect(filas).toHaveCount(6)
    await paso(page, info, e.id, 'cada dictamen es de su RFC', async () => {
      for (const folio of ['A-1001', 'A-1002', 'A-1003', 'A-1004', 'B-1005']) {
        await abrirFolio(page, folio)
        await expect(dato(panel(page, 'Dictamen del comprobante'), 'Emisor')).toHaveText(e.esperado.emisor_de_todos)
      }
    })
  },

  L04: async (page, info, e) => {
    await entrarEscribiendo(page, 'AGENCIA')
    await paso(page, info, e.id, `dictamen de ${e.esperado.folio}`, async () => {
      await abrirFolio(page, e.esperado.folio)
      const dictamen = panel(page, 'Dictamen del comprobante')
      await expect(dato(dictamen, 'Total')).toHaveText(e.esperado.total)
      const regla = dictamen.getByRole('listitem').filter({ hasText: e.esperado.regla_reprobada })
      await expect(regla).toContainText('✕')
      await expect(dictamen.getByRole('listitem').filter({ hasText: '✕' })).toHaveCount(1)
      await expect(dictamen.getByText('El CFDI todavía no llegó al motor de conciliación')).toBeVisible()
      await expect(panel(page, 'Comprobantes cargados').getByRole('row').filter({ hasText: e.esperado.folio }))
        .toContainText(e.esperado.estado)
    })
  },

  L05: async (page, info, e) => {
    await entrarEscribiendo(page, 'AGENCIA')
    await paso(page, info, e.id, `dictamen de ${e.esperado.folio}`, async () => {
      await abrirFolio(page, e.esperado.folio)
      const dictamen = panel(page, 'Dictamen del comprobante')
      await expect(dictamen.getByText(e.esperado.resultado, { exact: true })).toBeVisible()
      await expect(dato(dictamen, 'Base del CFDI')).toHaveText(e.esperado.cfdi)
      await expect(dato(dictamen, 'Reporte de venta')).toHaveText(e.esperado.reporte)
      await expect(dato(dictamen, 'Diferencia')).toHaveText(e.esperado.diferencia)
    })
  },

  L06: async (page, info, e) => {
    await entrarEscribiendo(page, 'AGENCIA')
    await paso(page, info, e.id, 'sin panel, exportación ni bitácora', async () => {
      await expect(page.getByRole('heading', { level: 1 })).toHaveText('Mis CFDIs de comisión')
      await expect(page.getByRole('heading', { name: e.esperado.ausentes[0] })).toHaveCount(0)
      await expect(page.getByRole('button', { name: e.esperado.ausentes[1] })).toHaveCount(0)
      await expect(page.getByRole('button', { name: e.esperado.ausentes[2] })).toHaveCount(0)
    })
  },

  L07: async (page, info, e) => {
    await paso(page, info, e.id, 'pista de analista', async () => {
      await page.goto('/')
      await pista(page, 'ANALISTA').click()
    })
    await paso(page, info, e.id, 'entra como analista', async () => {
      await entrar(page)
      await expect(page.getByRole('heading', { level: 1 })).toHaveText(e.esperado.titulo)
      await expect(page.getByRole('banner')).toContainText(e.esperado.barra)
    })
  },

  L08: async (page, info, e) => {
    await entrarEscribiendo(page, 'ANALISTA')
    await paso(page, info, e.id, 'tarjetas del tablero', async () => {
      await expect(tarjeta(page, 'CFDIs recibidos')).toContainText(e.esperado.recibidos)
      await expect(tarjeta(page, 'Conciliados')).toContainText(e.esperado.conciliados)
      await expect(tarjeta(page, 'Conciliados')).toContainText(e.esperado.porcentaje)
      await expect(tarjeta(page, 'En excepción')).toContainText(e.esperado.en_excepcion)
      await expect(tarjeta(page, 'Monto conciliado')).toContainText(e.esperado.monto_conciliado)
      await expect(tarjeta(page, 'Monto conciliado')).toContainText(e.esperado.facturado)
    })
  },

  L09: async (page, info, e) => {
    await entrarEscribiendo(page, 'ANALISTA')
    await paso(page, info, e.id, 'la cola de excepciones', async () => {
      const cola = await colaCargada(page)
      await expect(cola.getByRole('row')).toHaveCount(e.esperado.filas + 1)
      await expect(page.getByRole('button', { name: /^Excepciones/ })).toContainText(e.esperado.contador)
      await expect(cola.getByRole('row').filter({ hasText: 'PARCIAL' })).toHaveCount(e.esperado.parciales)
      await expect(cola.getByRole('row').filter({ hasText: 'NO MATCH' })).toHaveCount(e.esperado.sin_reporte)
    })
  },

  L10: async (page, info, e) => {
    await entrarEscribiendo(page, 'ANALISTA')
    await paso(page, info, e.id, `excepción de ${e.esperado.rfc}`, async () => {
      const fila = (await colaCargada(page)).getByRole('row').filter({ hasText: e.esperado.rfc })
        .filter({ hasText: e.esperado.periodo })
      await expect(fila).toHaveCount(1)
      for (const valor of ['cfdi', 'reporte', 'diferencia', 'resultado']) await expect(fila).toContainText(e.esperado[valor])
    })
  },

  L11: async (page, info, e) => {
    await entrarEscribiendo(page, 'ANALISTA')
    const escrituras: string[] = []
    page.on('request', (r) => { if (r.method() !== 'GET' && r.url().includes('/resolver')) escrituras.push(r.url()) })
    const cola = await colaCargada(page)
    await paso(page, info, e.id, 'abrir Resolver sin nota', async () => {
      await cola.getByRole('button', { name: 'Resolver' }).first().click()
      const dialogo = page.getByRole('dialog', { name: 'Resolver excepción' })
      await expect(dialogo).toBeVisible()
      await expect(dialogo.getByRole('button', { name: 'Aceptar', exact: true })).toBeDisabled()
      await expect(dialogo.getByRole('button', { name: 'Mantener en excepción' })).toBeDisabled()
    })
    await paso(page, info, e.id, 'cancelar', async () => {
      await page.getByRole('dialog').getByRole('button', { name: 'Cancelar' }).click()
      await expect(page.getByRole('dialog')).toHaveCount(0)
      await expect(cola.getByRole('row')).toHaveCount(e.esperado.filas_despues + 1)
    })
    expect(escrituras, 'cancelar no debe escribir nada').toEqual([])
  },

  L12: async (page, info, e) => {
    await entrarEscribiendo(page, 'ANALISTA')
    await colaCargada(page)
    let texto = ''
    await paso(page, info, e.id, 'exportar CSV', async () => {
      const [descarga] = await Promise.all([
        page.waitForEvent('download'),
        page.getByRole('button', { name: /Exportar CSV/ }).click(),
      ])
      texto = readFileSync(await descarga.path(), 'utf8')
    })
    const [encabezado, ...filas] = leerCsv(texto.replace(/^﻿/, '')).filter((f) => f.length > 1)
    expect(encabezado.join(',')).toBe(e.esperado.columnas)
    expect(filas).toHaveLength(e.esperado.filas)
    const total = filas.reduce((suma, f) => suma + Math.round(Number(f[3].replace(/,/g, '')) * 100), 0)
    expect((total / 100).toFixed(2)).toBe(e.esperado.suma_total)
  },

  L13: async (page, info, e) => {
    await entrarEscribiendo(page, 'ANALISTA')
    await paso(page, info, e.id, 'bitácora', async () => {
      const bitacora = page.waitForResponse((r) => r.url().includes('/api/auditoria') && r.ok())
      await page.getByRole('button', { name: 'Bitácora', exact: true }).click()
      await bitacora
      const tabla = panel(page, 'Bitácora de auditoría')
      for (const accion of e.esperado.acciones) {
        await expect(tabla.getByText(accion, { exact: true }).first()).toBeVisible()
      }
      await expect(tabla.getByRole('row').filter({ hasText: 'LOGIN' }).filter({ hasText: e.esperado.actor_del_login }).first())
        .toBeVisible()
    })
  },

  L14: async (page, info, e) => {
    await entrarEscribiendo(page, 'ANALISTA')
    await paso(page, info, e.id, 'salir y recargar', async () => {
      await page.getByRole('button', { name: 'Salir' }).click()
      await expect(page.getByRole('button', { name: e.esperado.vuelve_a, exact: true })).toBeVisible()
      await page.reload()
      await expect(page.getByRole('button', { name: e.esperado.vuelve_a, exact: true })).toBeVisible()
    })
  },

  E01: async (page, info, e) => {
    await entrarEscribiendo(page, 'ANALISTA')
    const cola = await colaCargada(page)
    await paso(page, info, e.id, 'resolver la excepción', async () => {
      await cola.getByRole('row').filter({ hasText: 'ATP081124RB7' }).filter({ hasText: '2026-06-P2' })
        .getByRole('button', { name: 'Resolver' }).click()
      const dialogo = page.getByRole('dialog', { name: 'Resolver excepción' })
      await dialogo.getByRole('textbox').fill('Ajuste autorizado (escenario E2E E01 sobre la base de demostración)')
      const resolucion = page.waitForResponse((r) => r.url().includes('/resolver') && r.request().method() === 'POST')
      await dialogo.getByRole('button', { name: 'Aceptar', exact: true }).click()
      expect((await resolucion).status()).toBe(200)
      await expect(page.getByText(e.esperado.mensaje)).toBeVisible()
    })
    await paso(page, info, e.id, 'el tablero y la cola cambian', async () => {
      await expect(tarjeta(page, 'Conciliados')).toContainText(e.esperado.conciliados)
      await expect(tarjeta(page, 'En excepción')).toContainText(e.esperado.en_excepcion)
      await expect(cola.getByRole('row')).toHaveCount(e.esperado.filas + 1)
      await page.getByRole('button', { name: 'Bitácora', exact: true }).click()
      await expect(panel(page, 'Bitácora de auditoría').getByText(e.esperado.accion_en_bitacora, { exact: true }).first())
        .toBeVisible()
    })
  },
}

// ------------------------------------------------------------------------------------- registro

test('la matriz y los escenarios están completos', () => {
  const ids = MATRIZ.escenarios.map((e) => e.id)
  expect(new Set(ids).size, 'ids repetidos').toBe(ids.length)
  expect(Object.keys(ESCENARIOS).sort(), 'implementaciones contra la matriz').toEqual([...ids].sort())
  const citados = new Set(MATRIZ.matriz.flatMap((c) => c.escenarios))
  expect([...citados].sort(), 'escenarios citados por la matriz').toEqual([...ids].sort())
  expect(MATRIZ.escenarios.filter((e) => e.modo === 'escritura').map((e) => e.candado)).toEqual(['E01'])
  if (MODO === 'ensayo') {
    for (const e of MATRIZ.escenarios) console.log(`${e.id} [${e.modo}] ${e.rol} · ${e.pantalla}: ${e.pasos.join(' → ')}`)
  }
})

test.describe('escenarios', () => {
  // Declarativo (antes de los fixtures): en ensayo no se abre ningún navegador.
  test.skip(MODO === 'ensayo', 'ensayo: sólo se valida la matriz y se listan los pasos')

  for (const escenario of MATRIZ.escenarios) {
    const escribe = escenario.modo === 'escritura'
    const nombre = `${escenario.id} · ${escenario.rol} · ${escenario.pantalla}`
    test(nombre, { tag: escribe ? '@escritura' : '@lectura' }, async ({ page, baseURL }, info) => {
      test.skip(escribe && MODO !== 'ejecutar', `modo ${MODO}: la escritura sólo corre con E2E_MODO=ejecutar`)
      if (escribe) {
        if (CANDADO !== escenario.candado) {
          throw new Error(`candado cerrado: E2E_CANDADO='${CANDADO}' y este escenario exige '${escenario.candado}'`)
        }
        const host = new URL(baseURL || '').hostname
        if (!['localhost', '127.0.0.1'].includes(host)) throw new Error(`sólo se escribe en una pila local, no en ${host}`)
      }
      info.annotations.push({ type: 'fuente', description: escenario.fuente })
      await ESCENARIOS[escenario.id](page, info, escenario)
    })
  }
})
