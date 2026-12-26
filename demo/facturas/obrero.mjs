// El motor de Tally (Python, el mismo del portal) en este navegador, dentro de un worker para no trabar la página.
// Los archivos llegan de la página por memoria y viven aquí sólo mientras está abierta. Este worker sólo pide el
// intérprete y el código, y sólo la primera vez.
const LUGAR = '/visita';
let motor;

async function arrancar() {
  const respuesta = await fetch('/facturas/motor/tally.json', { cache: 'no-cache' });
  if (!respuesta.ok) throw new Error(`tally.json: HTTP ${respuesta.status}`);
  const { pyodide, paquetes, archivos } = await respuesta.json();
  const indexURL = `/facturas/motor/pyodide-${pyodide}/`;
  const { loadPyodide } = await import(`${indexURL}pyodide.mjs`);
  const py = await loadPyodide({ indexURL });
  await py.loadPackage(paquetes, { messageCallback() {} });
  for (const [ruta, texto] of Object.entries(archivos)) escribir(py, `/motor/${ruta}`, texto);
  py.runPython("import sys; sys.path.insert(0, '/motor')\nimport puente, shutil");
  return py;
}

function escribir(py, ruta, contenido) {
  py.FS.mkdirTree(ruta.slice(0, ruta.lastIndexOf('/')));
  py.FS.writeFile(ruta, contenido);
}

const listo = () => (motor ??= arrancar().catch((error) => { motor = undefined; throw error; }));

self.onmessage = async ({ origin, data: { id, facturas, hoja, pedido } }) => {
  if (origin && origin !== self.location.origin) return;       // a este proceso sólo le escribe la página que lo abrió
  try {
    const py = await listo();
    if (!facturas) return self.postMessage({ id });
    py.runPython(`shutil.rmtree('${LUGAR}', ignore_errors=True)`);
    py.FS.mkdirTree(`${LUGAR}/facturas`);
    for (const [ruta, contenido] of facturas) escribir(py, `${LUGAR}/facturas/${ruta}`, new Uint8Array(contenido));
    escribir(py, `${LUGAR}/esperado.csv`, new Uint8Array(hoja));
    self.postMessage({ id, respuesta: JSON.parse(py.globals.get('puente').conciliar(LUGAR, JSON.stringify(pedido))) });
  } catch (error) {
    self.postMessage({ id, falla: String(error?.message ?? error) });
  }
};
