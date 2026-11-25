# ADR 0005 · Corridas por periodo que no reducen lo conciliado, y un reporte que concilia un solo comprobante

- Estado: aceptada · Fecha: 2026-11-25 · Revisada el mismo día (segunda vuelta, al final)

## Contexto
Cada corrida del motor era correcta por sí sola, pero la SEGUNDA podía deshacer lo que la primera ya había
resuelto. Al escribir las pruebas de invariantes entre corridas aparecieron tres defectos:

1. Re-conciliar un CFDI aceptado a mano lo regresaba a la cola y borraba quién y por qué lo aceptó.
2. Re-conciliar con reglas más estrictas bajaba un CONCILIADO a EN_EXCEPCION sin avisar.
3. Dos CFDIs del mismo importe con distinto UUID (la agencia reemite sin cancelar el primero) quedaban ambos
   CONCILIADOS contra la misma comisión: un pago doble. Con dos cargas simultáneas pasaba aun en orden.

Además, el reporte de venta no tenía forma de llegar (se insertaba directo en la base) ni había cifras de
control que dijeran, por corrida, si lo conciliado cuadraba contra ambos lados.

## Decisión
- **Un reporte concilia a lo más un comprobante en automático.** El segundo que cuadraría con él queda PARCIAL
  con la regla `REPORTE_YA_CONCILIADO` y el UUID del primero en el motivo: lo decide el analista. Los reportes
  candidatos se leen con `FOR UPDATE` para que dos cargas simultáneas se serialicen.
- **Re-conciliar nunca saca de CONCILIADO.** `conciliar_cfdi` lanza `ReduceLoConciliado` sin tocar nada y no
  sobrescribe una aceptación manual. La corrida del periodo (`conciliar_periodo`) planea primero en puro
  (`planear_corrida`: lo conciliado conserva su reporte) y, si algo se perdería, NO aplica nada: queda
  registrada como DETENIDA con la lista y la API responde 409.
- **Cada corrida registra sus cifras de control** (`corridas_conciliacion`): conciliados + excepciones +
  pendientes = recibidos, importe conciliado contra ambos lados, líneas del reporte contra lo declarado y
  cuadre interno de cada CFDI. Son una función pura del dominio (`cifras_de_control`).
- **El reporte de venta llega con su encabezado** (`POST /api/reportes-venta`): se rechaza completo si sus
  líneas no suman el total declarado o contradicen lo cargado, y su huella sha256 lo hace idempotente.
- Cada veredicto guarda la **regla** que lo decidió, como texto (no ENUM nativo: agregar un valor exigiría un
  `ALTER TYPE` que `create_all` no hace).

## Alternativas
- Facturación por partes (varios CFDIs que suman la comisión): es una regla de negocio que nadie ha dicho; se
  dejó al analista en vez de suponerla. Si llega, cambia C9, no el invariante.
- Que la corrida aplique lo que sí puede y reporte lo demás: suelta resultados a medias y el «antes» ya no
  se puede reconstruir. Detenerse completa es reversible; aplicar a medias no.
- Una herramienta de migraciones (Alembic) para la columna nueva: se prefirió el bloque SQL del RUNBOOK,
  probado contra PostgreSQL desde el esquema del 19-nov, y que la API se niegue a arrancar con un esquema
  desactualizado. Si los cambios de esquema se vuelven frecuentes, esta decisión se revisa.

## Consecuencias
- Pruebas: `docs/reglas.md`, secciones 3 (C9, C10), 11 (INV1–INV8), 12 (RV, CO, K) y 13 (PG1–PG9).
- El orden de carga decide cuál de dos duplicados se concilia (el primero que llega); los conteos e importes
  del lote no cambian (prueba P3).
- Bases anteriores al 25-nov necesitan su migración (RUNBOOK); sin ella la API no arranca y dice qué falta.

## Revisión (segunda vuelta, 25-nov-2026)
Una revisión de alguien con experiencia en conciliación de CFDIs ajustó la decisión:

- **Conservar el par vigente si el CFDI sigue pudiendo amparar su línea** (vigente, misma agencia, periodo y
  signo, sin una regla de elegibilidad que lo vete). Un cambio de TOLERANCIA ya no detiene la corrida: el par se
  conserva. Sólo una REGLA que impide amparar (p. ej. el veto por método de pago encendido sobre un PPD) detiene
  la corrida con 409 y la lista.
- **Reducciones legítimas**: la cancelación ante el SAT (el CFDI deja de amparar y su línea vuelve a pendiente,
  con motivo y rastro) y la baja decidida por una persona con nombre y motivo. La corrida las informa
  (`reducciones_legitimas`, contra la foto de la corrida anterior) y no se detiene.
- **Restaurar**: cada corrida guarda la foto de sus pares; `POST /api/periodos/{periodo}/restaurar` vuelve a los
  de una corrida anterior (por id o por fecha), sin «des-cancelar» lo cancelado después.
- **La decisión no depende del orden**: la carga ya no concilia; la corrida decide por conjuntos (rondas de mejor
  pareja mutua). Dos CFDIs que compiten igual por una línea, o uno que cuadra igual con dos, van a revisión
  manual (EMPATE): el motor nunca toma «el primero». Esto reemplaza «el primero que llega se queda la línea».
- **Una línea no la amparan dos comprobantes** tampoco por aceptación manual: aceptar contra una línea ocupada es
  409; al resolver un EMPATE el analista elige la línea.

