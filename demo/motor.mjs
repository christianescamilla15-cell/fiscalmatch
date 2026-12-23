// El reparto de Tally, copiado de `repartir` en backend/app/services/conciliacion.py. Los importes van en centavos
// enteros. Aquí todas las facturas son de la misma agencia y quincena; lo que el sistema revisa antes de repartir
// (que el CFDI esté bien hecho, el IVA, las notas de crédito) no está en esta página.

export const VENTAS = [
  { clave: 'Cancún', importe: 1_000_000 },
  { clave: 'Madrid', importe: 400_000 },
  { clave: 'Lima', importe: 401_500 },
];
export const FACTURAS = [            // en el orden en que llegan
  { clave: 'A', importe: 1_000_000 },
  { clave: 'C', importe: 400_000 },
  { clave: 'D', importe: 401_500 },
  { clave: 'E', importe: 400_800 },
  { clave: 'B', importe: 1_000_000 },
];

/** Las reglas con las que Tally concilia solo. Con cualquier otra, la factura va a una persona. */
export const CONCILIAN = ['EXACTA', 'EN_TOLERANCIA'];

/** Lo que se perdona en una venta: $1 o 0.5 %, lo que sea mayor. La fracción de centavo no cuenta. */
export const umbral = (venta) => Math.max(100, Math.floor(venta.importe / 200));

const distancia = (factura, venta) => Math.abs(factura.importe - venta.importe);
const cabe = (factura, venta) => distancia(factura, venta) <= umbral(venta);

/** Los que quedan a la menor distancia. Si son varios, ninguno gana. */
function masCercanos(lista, lejania) {
  const menor = Math.min(...lista.map(lejania));
  return lista.filter((x) => lejania(x) === menor);
}

/**
 * Una factura y una venta se concilian si cada una es la ÚNICA mejor opción de la otra. Se repite con lo que queda
 * libre hasta que ya no sale ningún par; lo demás va a una persona, con la regla que lo explica.
 */
export function repartir(facturas, ventas) {
  const decisiones = new Map();
  const amparada = new Map();
  let pendientes = facturas;
  for (;;) {
    const libres = ventas.filter((venta) => !amparada.has(venta));
    const pares = [];
    for (const factura of pendientes) {
      const [venta, otra] = masCercanos(libres.filter((v) => cabe(factura, v)), (v) => distancia(factura, v));
      if (!venta || otra) continue;
      const mejores = masCercanos(pendientes.filter((f) => cabe(f, venta)), (f) => distancia(f, venta));
      if (mejores.length === 1 && mejores[0] === factura) pares.push([factura, venta]);
    }
    if (pares.length === 0) break;
    for (const [factura, venta] of pares) {
      amparada.set(venta, factura);
      decisiones.set(factura.clave, dictamen(distancia(factura, venta) === 0 ? 'EXACTA' : 'EN_TOLERANCIA', factura, [venta]));
    }
    pendientes = pendientes.filter((factura) => !decisiones.has(factura.clave));
  }
  for (const factura of pendientes) decisiones.set(factura.clave, sinPareja(factura, pendientes, ventas, amparada));
  return decisiones;
}

/** Con una sola venta se sabe cuál y por cuánto; con varias, no se escoge ninguna. */
function dictamen(regla, factura, ventas, otras = []) {
  const venta = ventas.length === 1 ? ventas[0] : null;
  return {
    regla, venta: venta && venta.clave, diferencia: venta ? factura.importe - venta.importe : 0,
    ventas: ventas.map((v) => v.clave), otras: otras.map((f) => f.clave).sort(),
  };
}

function sinPareja(factura, pendientes, ventas, amparada) {
  const suyas = ventas.filter((venta) => cabe(factura, venta));
  const libres = suyas.filter((venta) => !amparada.has(venta));
  if (libres.length > 0) {
    const rivales = pendientes.filter((f) => f !== factura && libres.some((venta) => cabe(f, venta)));
    return { ...dictamen('EMPATE', factura, libres, rivales), venta: null, diferencia: 0 };
  }
  if (suyas.length > 0) return dictamen('REPORTE_YA_CONCILIADO', factura, suyas, suyas.map((venta) => amparada.get(venta)));
  return dictamen('FUERA_DE_TOLERANCIA', factura, masCercanos(ventas, (venta) => distancia(factura, venta)));
}

/** Lo que hace un programa común: conforme llegan, cada factura se queda con la primera venta libre en la que cabe. */
export function tomarLaPrimera(facturas, ventas) {
  const libres = new Set(ventas);
  return new Map(facturas.map((factura) => {
    const venta = [...libres].find((v) => cabe(factura, v)) ?? null;
    libres.delete(venta);
    return [factura.clave, venta && venta.clave];
  }));
}

/** Todos los órdenes posibles de una lista. */
export function ordenes(lista) {
  if (lista.length < 2) return [lista];
  return lista.flatMap((x, i) => ordenes(lista.filter((_, j) => j !== i)).map((resto) => [x, ...resto]));
}
