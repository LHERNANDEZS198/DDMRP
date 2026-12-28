/** Para los sondeos periodicos (estado del motor, campana de solicitudes, etc.): no consultar al servidor si la pestana esta oculta,
 *  espaciar las consultas si nadie toca la pantalla, y consultar de una apenas la persona vuelve. En el log del servidor, el 87 % de las
 *  peticiones eran estos sondeos desde pestanas olvidadas abiertas. */
const INACTIVO_MS = 10 * 60 * 1000          // sin mover el mouse/teclear/desplazar en 10 min = pantalla desatendida
const ESPACIADO_INACTIVO_MS = 5 * 60 * 1000  // y entonces se consulta cada 5 min en vez de cada 30-60 s
let ultima = Date.now()

const marcar = () => {
  const estabaInactivo = Date.now() - ultima > INACTIVO_MS
  ultima = Date.now()
  if (estabaInactivo) window.dispatchEvent(new Event('actividad-vuelve'))
}
if (typeof window !== 'undefined') for (const ev of ['mousemove', 'mousedown', 'keydown', 'scroll', 'touchstart', 'wheel']) window.addEventListener(ev, marcar, { passive: true })

export const oculta = () => typeof document !== 'undefined' && document.visibilityState === 'hidden'
export const inactivo = () => Date.now() - ultima > INACTIVO_MS
/** Tiempo hasta el siguiente sondeo. `urgente` (algo corriendo y la persona lo esta mirando) conserva el ritmo normal. */
export const espaciar = (ms: number, urgente = false) => (!urgente && inactivo() ? Math.max(ms, ESPACIADO_INACTIVO_MS) : ms)
/** Llama a `fn` cuando la pestana vuelve a estar visible o la persona vuelve tras un rato sin tocar nada. Devuelve la funcion para cancelar. */
export function alVolver(fn: () => void): () => void {
  const vis = () => { if (document.visibilityState === 'visible') fn() }
  document.addEventListener('visibilitychange', vis); window.addEventListener('actividad-vuelve', fn)
  return () => { document.removeEventListener('visibilitychange', vis); window.removeEventListener('actividad-vuelve', fn) }
}
