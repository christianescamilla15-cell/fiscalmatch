# ADR 0004 · La quincena se corta con la fecha LOCAL del comprobante, sin reinterpretar zonas

- Estado: aceptada · Fecha: 2026-11-20 · **Revisada: 2026-11-25** (sustituye la decisión original)

## Contexto
La comisión se liquida por quincena (días 1–15 y 16–fin de mes) y el periodo se deriva de la Fecha del CFDI.
`cfdv40.xsd` la define como la «fecha y hora de expedición [...] en la forma AAAA-MM-DDThh:mm:ss» que «debe
corresponder con la hora local donde se expide el comprobante»; su patrón (`tdCFDI.xsd`, `t_FechaH`) NO admite
zona.

La versión del 20-nov llevaba una Fecha con zona (`...Z`, `-05:00`) a `America/Mexico_City` antes de tomar el
día. Una revisión de alguien con experiencia en conciliación de CFDIs (25-nov) lo señaló como error: la hora
local del lugar de expedición puede ser la de Quintana Roo o la de Baja California; reinterpretarla con la zona
del centro mueve comprobantes de quincena.

## Decisión
- La Fecha es una fecha local INGENUA: decide la parte de fecha (`AAAA-MM-DD`), sin convertir a UTC ni a otra
  zona. Un sufijo de zona (fuera del patrón del SAT) no mueve el día.
- El periodo se calcula con esa fecha (`periodo_de`), nunca se pide a quien carga.

## Alternativas
- Mantener la conversión a la zona del centro: es la que causaba el defecto.
- Rechazar la Fecha con zona por no cumplir el patrón: más estricto; no se hizo porque el día que trae el
  documento es justamente la hora local que pide el SAT.

## Consecuencias
- Pruebas: `docs/reglas.md`, sección 5 (F1–F3) y caso G10 del lote golden (último segundo del mes en hora local).
- `tzdata` sigue en `requirements.txt` (la imagen slim no trae la base de zonas); la conciliación ya no la usa.
