import { TEXTOS } from './textos.mjs';

const VISIBLES = 300;        // renglones en pantalla; el CSV los trae todos
const BIEN = ['CONCILIADA', 'NO APLICA'];
const EJEMPLO = { receptor: 'FMA240101AB1', cp: '06600' };
const RFC = /^[A-ZÑ&]{3,4}\d{6}[A-Z\d]{3}$/;
const COLUMNAS = ['col_resultado', 'col_archivo', 'col_rfc', 'col_importe', 'col_venta', 'col_motivo'];
const OPCIONES = ['nombre', 'regimen', 'cp', 'iva', 'tolerancia', 'porcentaje'];

const pedido = new URLSearchParams(location.search).get('lang');
let idioma = Object.hasOwn(TEXTOS, pedido) ? pedido : navigator.language.startsWith('es') ? 'es' : 'en';
const $ = (id) => document.getElementById(id);
const di = (clave, huecos = {}) => TEXTOS[idioma][clave].replace(/\{(\w+)\}/g, (_, hueco) => huecos[hueco]);

let facturas = [];           // [ruta, File] de lo que se eligió
let hoja;
let dicho = [''];            // lo que dice el estado: [clave, huecos]
let renglones;
let filtro = 'todas';

// ------------------------------------------------------------------------------------------------------ el motor

let obrero;
let ultimo = 0;

/** Sin facturas sólo carga el motor. Contesta con lo que diga `puente.py`. */
function pedir(mensaje = {}, traspaso = []) {
  obrero ??= new Worker('/facturas/obrero.mjs', { type: 'module' });
  const id = (ultimo += 1);
  return new Promise((bien, mal) => {
    const oir = ({ data }) => {
      if (data.id !== id) return;
      obrero.removeEventListener('message', oir);
      if (data.falla) mal(new Error(data.falla));
      else bien(data.respuesta);
    };
    obrero.addEventListener('message', oir);
    obrero.postMessage({ id, ...mensaje }, traspaso);
  });
}

// ------------------------------------------------------------------------------------------------- lo que se elige

function elegir(archivos) {
  const usados = new Set();
  facturas = [...archivos].filter(({ name }) => /\.(xml|zip)$/i.test(name)).map((archivo) => {
    let ruta = archivo.webkitRelativePath || archivo.name;
    for (let n = 2; usados.has(ruta); n += 1) ruta = `${n}/${archivo.name}`;       // dos carpetas con el mismo nombre de archivo
    usados.add(ruta);
    return [ruta, archivo];
  });
  pintarElegido();
  if (facturas.length > 0) pedir().catch(() => {});       // el motor va cargando mientras se elige lo demás
}

function pintarElegido() {
  const nombres = facturas.slice(0, 3).map(([, { name }]) => name).join(', ');
  const resto = facturas.length > 3 ? ` ${di('y_mas', { n: facturas.length - 3 })}` : '';
  $('elegido-facturas').textContent = facturas.length === 0 ? '' : di(facturas.length === 1 ? 'elegida_una' : 'elegidas', { n: facturas.length, nombres: nombres + resto });
  $('elegido-hoja').textContent = hoja?.name ?? '';
}

// --------------------------------------------------------------------------------------------------- lo que se dice

function decir(...que) {
  dicho = que;
  $('estado').textContent = dicho[0] ? di(...dicho) : '';
}

function nodo(etiqueta, texto = '', clase = '') {
  const n = document.createElement(etiqueta);
  n.textContent = texto;
  if (clase) n.className = clase;
  return n;
}

const cifra = (importe) => (importe === null ? '' : Number(importe).toLocaleString('en-US', { style: 'currency', currency: 'USD' }));

function pintar() {
  if (!renglones) return;
  const cuantos = Map.groupBy(renglones, ({ resultado }) => resultado);
  const deFacturas = renglones.filter(({ archivo }) => archivo);
  const bien = deFacturas.filter(({ resultado }) => BIEN.includes(resultado)).length;
  $('titulo-resultado').textContent = di(deFacturas.length === 1 ? 'resumen_uno' : 'resumen', { n: deFacturas.length, bien });
  $('conteo').replaceChildren(...['todas', ...cuantos.keys()].map((cual) => {
    const boton = nodo('button', '', `cuenta ${BIEN.includes(cual) ? 'bien' : cual === 'todas' ? '' : 'pendiente'}`);
    boton.type = 'button';
    boton.dataset.cual = cual;
    boton.setAttribute('aria-pressed', filtro === cual);
    boton.append(nodo('b', cual === 'todas' ? renglones.length : cuantos.get(cual).length), nodo('span', di(cual)));
    boton.addEventListener('click', () => { filtro = cual; pintar(); $('conteo').querySelector(`[data-cual="${cual}"]`).focus(); });
    return boton;
  }));
  const suyos = filtro === 'todas' ? renglones : cuantos.get(filtro);
  $('renglones').replaceChildren(...suyos.slice(0, VISIBLES).map((r) => {
    const fila = nodo('tr', '', BIEN.includes(r.resultado) ? 'bien' : 'pendiente');
    const motivo = nodo('td', r.motivo, 'motivo');
    motivo.lang = 'es';
    fila.append(nodo('th', di(r.resultado)), nodo('td', r.archivo, 'archivo'), nodo('td', r.rfc), nodo('td', cifra(r.importe), 'numero'), nodo('td', r.venta), motivo);
    fila.firstChild.scope = 'row';
    [...fila.cells].forEach((celda, i) => { celda.dataset.columna = di(COLUMNAS[i]); });       // en el teléfono, cada dato lleva su título
    return fila;
  }));
  $('recorte').textContent = suyos.length > VISIBLES ? di('recorte', { n: VISIBLES }) : '';
}

function traducir() {
  document.documentElement.lang = idioma;
  document.title = `Tally · ${di('titulo')}`;
  document.querySelector('meta[name="description"]').content = di('descripcion');
  for (const n of document.querySelectorAll('[data-t]')) n.textContent = di(n.dataset.t);
  const otro = idioma === 'es' ? 'en' : 'es';
  Object.assign($('idioma'), { textContent: di('otro_idioma'), href: `?lang=${otro}`, hreflang: otro, lang: otro });
  for (const id of ['inicio', 'juego']) $(id).href = `/?lang=${idioma}`;
  pintarElegido();
  decir(...dicho);
  pintar();
}

// ------------------------------------------------------------------------------------------------------- conciliar

let bajada;

async function conciliar() {
  const receptor = $('receptor').value.trim().toUpperCase();
  const falta = facturas.length === 0 ? 'falta_facturas' : !hoja ? 'falta_hoja' : !RFC.test(receptor) ? 'falta_rfc' : '';
  if (falta) {
    decir(falta);
    $({ falta_facturas: 'facturas', falta_hoja: 'hoja', falta_rfc: 'receptor' }[falta]).focus();
    return;
  }
  for (const id of ['conciliar', 'ejemplo']) $(id).disabled = true;
  try {
    decir('cargando');
    await pedir();
    decir('conciliando');
    const empezo = performance.now();
    const contenido = await Promise.all(facturas.map(async ([ruta, archivo]) => [ruta, await archivo.arrayBuffer()]));
    const deLaHoja = await hoja.arrayBuffer();
    const opciones = Object.fromEntries(OPCIONES.map((id) => [id, $(id).value.trim()]));
    const respuesta = await pedir(
      { facturas: contenido, hoja: deLaHoja, pedido: { ...opciones, receptor, sin_quincena: $('sin_quincena').checked } },
      [...contenido.map(([, bytes]) => bytes), deLaHoja],
    );
    if (respuesta.error) {
      decir('error', { motivo: respuesta.error });
      return;
    }
    renglones = respuesta.renglones;
    filtro = 'todas';
    if (bajada) URL.revokeObjectURL(bajada);
    bajada = URL.createObjectURL(new Blob(['\ufeff', respuesta.csv], { type: 'text/csv;charset=utf-8' }));
    $('bajar').href = bajada;
    $('resultado').hidden = false;
    pintar();
    decir('listo', { s: ((performance.now() - empezo) / 1000).toFixed(1) });
    $('titulo-resultado').focus();
  } catch (error) {
    decir('falla', { motivo: error.message });
  } finally {
    for (const id of ['conciliar', 'ejemplo']) $(id).disabled = false;
  }
}

async function probarEjemplo() {
  try {
    decir('cargando');
    const traer = async (nombre) => {
      const respuesta = await fetch(`/facturas/motor/${nombre}`);
      if (!respuesta.ok) throw new Error(`${nombre}: HTTP ${respuesta.status}`);
      return new File([await respuesta.blob()], nombre);
    };
    const [zip, csv] = await Promise.all([traer('ejemplo.zip'), traer('ejemplo.csv')]);
    hoja = csv;
    elegir([zip]);
    for (const [id, valor] of Object.entries(EJEMPLO)) $(id).value = valor;
    await conciliar();
  } catch (error) {
    decir('falla', { motivo: error.message });
  }
}

for (const id of ['facturas', 'carpeta']) $(id).addEventListener('change', ({ target }) => elegir(target.files));
$('hoja').addEventListener('change', ({ target }) => { [hoja] = target.files; pintarElegido(); });
$('forma').addEventListener('submit', (evento) => { evento.preventDefault(); conciliar(); });
$('ejemplo').addEventListener('click', probarEjemplo);
$('forma').addEventListener('dragover', (evento) => { evento.preventDefault(); $('forma').classList.add('encima'); });
$('forma').addEventListener('dragleave', (evento) => { if (!$('forma').contains(evento.relatedTarget)) $('forma').classList.remove('encima'); });
$('forma').addEventListener('drop', (evento) => {
  evento.preventDefault();
  $('forma').classList.remove('encima');
  const soltados = [...evento.dataTransfer.files];
  const csv = soltados.find(({ name }) => /\.csv$/i.test(name));
  if (csv) hoja = csv;
  if (soltados.some(({ name }) => /\.(xml|zip)$/i.test(name))) elegir(soltados);
  pintarElegido();
});
$('idioma').addEventListener('click', (evento) => {          // sin recargar, para no perder lo que ya se eligió
  if (evento.ctrlKey || evento.metaKey || evento.shiftKey) return;
  evento.preventDefault();
  history.replaceState(null, '', $('idioma').href);
  idioma = $('idioma').hreflang;
  traducir();
});
traducir();
$('todo').hidden = false;
