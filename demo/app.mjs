import { CONCILIAN, FACTURAS, VENTAS, ordenes, repartir, tomarLaPrimera, umbral } from './motor.mjs';
import { TEXTOS } from './textos.mjs';

const PASO = 28;             // ms entre un orden y el siguiente al probarlos todos
const DESLIZ = 420;          // ms que tarda una factura en llegar a su lugar

const pedido = new URLSearchParams(location.search).get('lang');
let idioma = Object.hasOwn(TEXTOS, pedido) ? pedido : navigator.language.startsWith('es') ? 'es' : 'en';
const $ = (id) => document.getElementById(id);
const di = (clave, huecos = {}) => TEXTOS[idioma][clave].replace(/\{(\w+)\}/g, (_, hueco) => huecos[hueco]);
const cifra = (centavos) => (centavos / 100).toLocaleString('en-US', { minimumFractionDigits: centavos % 100 ? 2 : 0 });
const pesos = (centavos) => `$${cifra(centavos)}`;
const lista = (nombres) => new Intl.ListFormat(idioma, { type: 'conjunction' }).format(nombres);
const quieto = matchMedia('(prefers-reduced-motion: reduce)');

function nodo(etiqueta, texto = '', clase = '') {
  const n = document.createElement(etiqueta);
  n.textContent = texto;
  if (clase) n.className = clase;
  return n;
}

function trazo(d = '') {
  const n = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  n.setAttribute('d', d);
  return n;
}

function traducir() {
  document.documentElement.lang = idioma;
  document.title = `Tally · ${di('titulo')}`;
  document.querySelector('meta[name="description"]').content = di('descripcion');
  for (const n of document.querySelectorAll('[data-t]')) n.textContent = di(n.dataset.t);
  for (const [clave, ficha] of Object.entries(fichas)) ficha.querySelector('input').setAttribute('aria-label', di('importe_de', { clave }));
  const otro = idioma === 'es' ? 'en' : 'es';
  Object.assign($('idioma'), { textContent: di('otro_idioma'), href: `?lang=${otro}`, hreflang: otro, lang: otro });
  for (const n of document.querySelectorAll('a[href^="/facturas/"]')) n.href = `/facturas/?lang=${idioma}`;
}

// ------------------------------------------------------------------------------------------------ los dos programas

/** Cada uno devuelve, por factura, la venta con la que la concilió. */
const PROGRAMAS = {
  otro: (facturas) => tomarLaPrimera(facturas, VENTAS),
  tally: (facturas) => new Map([...repartir(facturas, VENTAS)].map(([clave, { regla, venta }]) => [clave, CONCILIAN.includes(regla) ? venta : null])),
};
const ORDENES = ordenes(FACTURAS.map(({ clave }) => clave));

let orden = FACTURAS.map((factura) => ({ ...factura }));
let probados;                // los órdenes que ya se vieron con estos importes
let distintos;               // de cada programa, los repartos distintos que ha dado
const repartos = {};         // de cada programa, el del orden en pantalla

function empezar() {
  probados = new Set();
  distintos = { otro: new Set(), tally: new Set() };
}

function probar() {
  probados.add(orden.map(({ clave }) => clave).join());
  for (const [nombre, programa] of Object.entries(PROGRAMAS)) {
    repartos[nombre] = programa(orden);
    distintos[nombre].add([...repartos[nombre]].map(String).sort().join(' '));
  }
}

// --------------------------------------------------------------------------------------------------------- la mesa

const fichas = {};           // la tarjeta de cada factura
const casillas = { otro: {}, tally: {} };      // la casilla de cada venta; en `resto`, la de las que no tienen
const hilos = { otro: {}, tally: {} };

function poner() {
  for (const factura of orden) {
    const importe = Object.assign(nodo('input'), { type: 'text', inputMode: 'decimal', maxLength: 11, value: cifra(factura.importe) });
    importe.addEventListener('input', () => {
      detener();
      factura.importe = Math.round(Number(importe.value.replace(/[^\d.]/g, '')) * 100) || 0;
      empezar();
      probar();
      pintar('estado_importe');
    });
    importe.addEventListener('change', () => { importe.value = cifra(factura.importe); });
    const monto = nodo('span', '', 'monto');
    monto.append(importe);
    fichas[factura.clave] = nodo('li');
    fichas[factura.clave].append(nodo('b', factura.clave), monto);
  }
  $('facturas').append(...Object.values(fichas));
  for (const nombre of Object.keys(PROGRAMAS)) {
    for (const { clave, importe } of VENTAS) {
      casillas[nombre][clave] = nodo('li');
      casillas[nombre][clave].append(nodo('span', clave, 'venta'), nodo('span', pesos(importe), 'precio'), nodo('span', '', 'para'));
    }
    casillas[nombre].resto = nodo('li', '', 'resto');
    casillas[nombre].resto.append(nodo('span'), nodo('span', '', 'para'));
    casillas[nombre].resto.firstChild.dataset.t = nombre === 'otro' ? 'sobran' : 'persona';
    $(`ventas-${nombre}`).append(...Object.values(casillas[nombre]));
    for (const clave of Object.keys(fichas)) hilos[nombre][clave] = $('hilos').appendChild(trazo());
    for (const hilo of Object.values(hilos[nombre])) hilo.classList.add(nombre);
  }
}

/** Un hilo de cada factura a su casilla, a los dos lados. */
function trazar() {
  const mesa = $('mesa').getBoundingClientRect();
  $('hilos').setAttribute('viewBox', `0 0 ${mesa.width} ${mesa.height}`);
  for (const nombre of Object.keys(PROGRAMAS)) {
    const resto = orden.filter(({ clave }) => !repartos[nombre].get(clave));
    for (const factura of orden) {
      const venta = repartos[nombre].get(factura.clave);
      const de = fichas[factura.clave].getBoundingClientRect();
      const a = casillas[nombre][venta ?? 'resto'].getBoundingClientRect();
      const [x1, x2] = nombre === 'otro' ? [de.left, a.right] : [de.right, a.left];
      const altura = venta ? 0.5 : (resto.indexOf(factura) + 1) / (resto.length + 1);
      const [y1, y2] = [de.top + de.height / 2, a.top + a.height * altura].map((y) => y - mesa.top);
      const [desde, medio, hasta] = [x1, (x1 + x2) / 2, x2].map((x) => x - mesa.left);
      const hilo = hilos[nombre][factura.clave];
      hilo.setAttribute('d', `M${desde} ${y1}C${medio} ${y1} ${medio} ${y2} ${hasta} ${y2}`);
      hilo.classList.toggle('suelto', !venta);
    }
  }
}

/** Pone las facturas en ese orden. Con `desliz`, se ve a dónde se va cada una. */
function acomodar(claves, desliz = false) {
  const altura = (clave) => fichas[clave].getBoundingClientRect().top;
  const antes = claves.map(altura);
  orden = claves.map((clave) => orden.find((factura) => factura.clave === clave));
  $('facturas').append(...claves.map((clave) => fichas[clave]));
  if (!desliz || quieto.matches) return;
  const despues = claves.map(altura);
  const viajes = claves.map((clave, i) => fichas[clave].animate(
    [{ transform: `translateY(${antes[i] - despues[i]}px)` }, { transform: 'none' }], { duration: DESLIZ, easing: 'cubic-bezier(0.3, 0.8, 0.3, 1)' },
  ));
  const cuadro = () => {
    trazar();
    if (viajes.some((viaje) => viaje.playState === 'running')) requestAnimationFrame(cuadro);
  };
  requestAnimationFrame(cuadro);
}

// ----------------------------------------------------------------------------------------------------- lo que dice

/** Un palito por reparto distinto; el quinto cruza a los otros cuatro. Salen chuecos, pero siempre igual de chuecos. */
function palitos(svg, n) {
  while (svg.children.length > n) svg.lastChild.remove();
  while (svg.children.length < n) {
    const i = svg.children.length;
    const chueco = (semilla) => Math.sin(i * 12.9 + semilla * 4.1) * 1.8;
    const x = Math.floor(i / 5) * 54 + (i % 5) * 10 + 7;
    const palito = trazo(i % 5 === 4
      ? `M${x - 45} ${35 + chueco(1)}L${x + 1} ${13 + chueco(2)}`
      : `M${x + chueco(1)} ${5 + chueco(2)}L${x + chueco(3)} ${43 + chueco(4)}`);
    palito.setAttribute('pathLength', 1);
    svg.append(palito);
  }
  const ancho = Math.ceil(n / 5) * 54;
  svg.setAttribute('viewBox', `0 0 ${ancho} 48`);
  svg.setAttribute('width', ancho);
}

function motivo({ regla, ventas, otras, diferencia }) {
  const huecos = {
    ventas: lista(ventas), otras: lista(otras), diferencia: pesos(Math.abs(diferencia)),
    umbral: pesos(umbral(VENTAS.find(({ clave }) => clave === ventas[0]))),
  };
  if (regla === 'FUERA_DE_TOLERANCIA' && ventas.length === 1) return di(diferencia > 0 ? 'de_mas' : 'de_menos', huecos);
  return di(otras.length === 0 ? regla : `${regla}_${otras.length === 1 ? 'uno' : 'varios'}`, huecos);
}

let estado = 'estado_inicio';

function pintar(nuevo = estado) {
  estado = nuevo;
  for (const [nombre, reparto] of Object.entries(repartos)) {
    for (const [clave, casilla] of Object.entries(casillas[nombre])) {
      const suyas = [...reparto].filter(([, venta]) => (venta ?? 'resto') === clave).map(([factura]) => factura).sort();
      const para = casilla.querySelector('.para');
      if (para.textContent !== suyas.join('')) para.replaceChildren(...suyas.map((factura) => nodo('b', factura)));
    }
    const n = distintos[nombre].size;
    palitos($(`cuenta-${nombre}`).firstElementChild, n);
    $(`cuenta-${nombre}`).lastElementChild.textContent = di(n === 1 ? 'respuestas_uno' : 'respuestas_varios', { n });
  }
  const pendientes = [...repartir(orden, VENTAS)].filter(([, { regla }]) => !CONCILIAN.includes(regla)).sort(([a], [b]) => a.localeCompare(b));
  $('motivos').replaceChildren(...pendientes.map(([clave, decision]) => {
    const fila = nodo('div');
    fila.append(nodo('dt', clave), nodo('dd', motivo(decision)));
    return fila;
  }));
  trazar();
  const dicho = di(estado, { n: probados.size, k: distintos.otro.size });
  if ($('estado').textContent !== dicho) $('estado').textContent = dicho;
}

// ------------------------------------------------------------------------------------------------------ los botones

let reloj;
const detener = () => clearTimeout(reloj);
const cambia = () => distintos.otro.size > 1;

function revolver() {
  detener();
  const nuevos = ORDENES.filter((claves) => !probados.has(claves.join()));
  const posibles = nuevos.length > 0 ? nuevos : ORDENES;
  acomodar(posibles[Math.floor(Math.random() * posibles.length)], true);
  probar();
  const todos = probados.size === ORDENES.length;
  pintar(todos ? (cambia() ? 'estado_todos' : 'estado_todos_igual') : cambia() ? 'estado_distinto' : 'estado_igual');
}

function probarTodos() {
  detener();
  empezar();
  const faltan = [...ORDENES];
  const siguiente = () => {
    do {
      acomodar(faltan.pop());
      probar();
    } while (quieto.matches && faltan.length > 0);
    if (faltan.length > 0) reloj = setTimeout(siguiente, PASO);
    pintar(faltan.length > 0 ? 'estado_probando' : cambia() ? 'estado_todos' : 'estado_todos_igual');
  };
  siguiente();
}

poner();
traducir();
empezar();
probar();
for (const id of ['juego', 'razones']) $(id).hidden = false;
pintar();
$('revolver').addEventListener('click', revolver);
$('todos').addEventListener('click', probarTodos);
$('idioma').addEventListener('click', (evento) => {          // sin recargar, para no perder lo que ya se probó
  if (evento.ctrlKey || evento.metaKey || evento.shiftKey) return;
  evento.preventDefault();
  history.replaceState(null, '', $('idioma').href);
  idioma = $('idioma').hreflang;
  traducir();
  pintar();
});
new ResizeObserver(trazar).observe($('mesa'));
