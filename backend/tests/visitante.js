// Corre dentro de la página (backend/tests/test_demo.py): hace clic, escribe y devuelve lo que se ve.
const uno = (selector, dentro = document) => dentro.querySelector(selector);
const texto = (selector, dentro) => uno(selector, dentro).textContent;
const pausa = (ms) => new Promise((sigue) => setTimeout(sigue, ms));

function enPantalla() {
  const lado = (nombre) => [...uno(`#ventas-${nombre}`).children].map((casilla) => [casilla.firstElementChild.textContent, texto('.para', casilla)]);
  return {
    idioma: document.documentElement.lang,
    direccion: location.search,
    facturas: [...uno('#facturas').children].map((ficha) => [texto('b', ficha), uno('input', ficha).value]),
    otro: lado('otro'),
    tally: lado('tally'),
    palitos: ['otro', 'tally'].map((nombre) => uno(`#cuenta-${nombre} svg`).children.length),
    cuentas: ['otro', 'tally'].map((nombre) => texto(`#cuenta-${nombre} span`)),
    hilos: ['otro', 'tally'].map((nombre) => document.querySelectorAll(`#hilos .${nombre}:not(.suelto)`).length),
    motivos: [...uno('#motivos').children].map((fila) => [texto('dt', fila), texto('dd', fila)]),
    estado: texto('#estado'),
    traducidos: [...document.querySelectorAll('[data-t]')].map((n) => [n.dataset.t, n.textContent]),
    etiquetas: [...document.querySelectorAll('#facturas input')].map((n) => n.getAttribute('aria-label')),
  };
}

/** Cada paso es el id de lo que se oprime, `[factura, importe]` o los milisegundos que se esperan. */
async function visitarDemo(...pasos) {
  const momentos = [enPantalla()];
  for (const paso of pasos) {
    if (typeof paso === 'number') await pausa(paso);
    else if (typeof paso === 'string') uno(`#${paso}`).click();
    else {
      const campo = [...uno('#facturas').children].map((ficha) => uno('input', ficha)).find((n) => n.parentNode.previousSibling.textContent === paso[0]);
      campo.value = paso[1];
      campo.dispatchEvent(new Event('input'));
      campo.dispatchEvent(new Event('change'));
    }
    momentos.push(enPantalla());
  }
  return { textos: (await import('/textos.mjs')).TEXTOS, momentos };
}

/** Los mismos casos que resuelve el motor de Python, con el de la página. */
async function repartirEnLaPagina(casos) {
  const { CONCILIAN, repartir, tomarLaPrimera } = await import('/motor.mjs');
  return casos.map(([facturas, ventas]) => {
    const [f, v] = [facturas, ventas].map((lista) => lista.map(([clave, importe]) => ({ clave, importe })));
    const tally = [...repartir(f, v)].map(([clave, d]) => {
      const nombra = CONCILIAN.includes(d.regla) ? d.ventas : d.regla === 'REPORTE_YA_CONCILIADO' ? d.otras : [...d.ventas, ...d.otras];
      return [clave, [d.regla, d.venta, d.diferencia, nombra.sort()]];
    });
    return [Object.fromEntries(tally), Object.fromEntries(tomarLaPrimera(f, v))];
  });
}
