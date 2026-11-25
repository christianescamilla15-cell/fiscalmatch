# ADR 0006 · Base de comparación: BASE contra BASE por omisión; NETO detrás de una bandera

- Estado: aceptada · Fecha: 2026-11-25

## Contexto
El motor comparaba el **Total** del CFDI contra la comisión del reporte. Con retenciones (una persona física que
factura su comisión, o un régimen con retención), el Total es NETO: `SubTotal − Descuento + trasladados −
retenidos`. Contra una comisión devengada que el sistema de ventas reporta antes de impuestos, un comprobante
bien hecho caía en PARCIAL: un falso descuadre. Además, el cuadre de importes de la corrida comparaba Totales
contra comisiones: dos bases distintas en los dos lados.

Una revisión de alguien con experiencia en conciliación de CFDIs (25-nov) pidió decidirlo como regla de negocio,
con las dos opciones explícitas.

## Opciones
1. **BASE contra BASE** (la elegida por omisión): `SubTotal − Descuento` del CFDI contra la comisión de la línea.
   El IVA trasladado se verifica APARTE contra el esperado (`base × FM_TASA_IVA`, con un centavo de redondeo por
   concepto). El Total neto, con retenciones, queda para el lado del pago o de tesorería.
2. **NETO contra comisión neta**: el Total del CFDI contra una comisión que el sistema de ventas ya reporta neta
   de retenciones. No verifica el IVA aparte.

## Decisión
- `FM_BASE_CONCILIACION` = `BASE` (por omisión) o `NETO`; otro valor es un problema de configuración.
- Cada conciliación guarda lo que comparó (`monto_comparado_centavos`) y con qué base (`base_comparacion`); la
  diferencia es `monto comparado − |comisión|`, y las cifras de control cuadran los dos lados en esa MISMA base.
- Cada corrida guarda sus reglas (base, tasa, tolerancias, banderas): su foto se puede explicar después.

## Consecuencias
- Pruebas: `docs/reglas.md`, C12, C15 y la sección 12. El caso de una persona física con retención (G17 del lote
  golden y `test_una_persona_fisica_con_retencion_ya_no_cae_en_falso_descuadre`) cuadra con BASE y cae en PARCIAL
  con NETO contra una comisión bruta.
- Hay UNA tasa de IVA configurada: un CFDI con otra tasa legítima (p. ej. la de región fronteriza) cae en
  IVA_DISTINTO y lo resuelve el analista.
- Cambiar la base no baja pares vigentes: la corrida los conserva mientras el CFDI pueda amparar su línea (ADR
  0005).
