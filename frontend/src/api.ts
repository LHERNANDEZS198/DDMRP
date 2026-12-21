let token = localStorage.getItem('token') || ''
export const setToken = (t: string) => { token = t; localStorage.setItem('token', t) }
export const hasToken = () => !!token
export const getUser = () => localStorage.getItem('user') || ''
/** Direccion propia del portal de proveedores: es la que se les entrega, y a la que vuelven al salir, al vencer la sesion o al crear la clave. */
export const RUTA_PROVEEDOR = '/portal-proveedores'
export const logout = () => { const prov = esProveedor(); ['token', 'user', 'token_admin', 'user_admin'].forEach(k => localStorage.removeItem(k)); location.href = prov ? RUTA_PROVEEDOR : '/' }

/** Modo "ver como perfil": se guarda el token del administrador y se entra con uno temporal del perfil elegido (sin reloj). */
export const enPrueba = () => !!localStorage.getItem('token_admin')
export async function verComo(perfil_id: string, bodegas: string[], categorias: string[], empresas: string[] = []) {
  const r = await api('/usuarios/ver-como', { method: 'POST', body: JSON.stringify({ perfil_id, bodegas, categorias, empresas }) })
  if (!enPrueba()) { localStorage.setItem('token_admin', token); localStorage.setItem('user_admin', getUser()) }
  setToken(r.access_token); localStorage.setItem('user', r.usuario); location.href = '/'
}
export async function volverDePrueba() {
  const ta = localStorage.getItem('token_admin') || ''
  try { await api('/auth/salir-prueba', { method: 'POST' }) } catch { /* el token temporal pudo vencer: igual se vuelve */ }
  setToken(ta); localStorage.setItem('user', localStorage.getItem('user_admin') || '')
  localStorage.removeItem('token_admin'); localStorage.removeItem('user_admin'); location.href = '/usuarios'
}

/** Mensaje de error de una respuesta: lee el cuerpo UNA sola vez y saca `detail` si es JSON de FastAPI. */
/** Tamano maximo de un archivo que se sube (el nginx del servidor corta en 30 MB). */
export const MAX_SUBIDA_MB = 30
const MSG_ARCHIVO_GRANDE = `El archivo no debe superar los ${MAX_SUBIDA_MB} MB`

async function errorDe(r: Response): Promise<string> {
  const t = await r.text()
  if (r.status === 413) return MSG_ARCHIVO_GRANDE      // el proxy responde una pagina HTML fea: se cambia por un mensaje claro
  try { const j = JSON.parse(t); return typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail ?? j) } catch { return t || `Error ${r.status}` }
}

/** «Ver solo CEDI» de los Informes: se guarda en el navegador y se agrega como ?solo_cedi=true a las consultas de Control, Alertas, Salud y Clasificación. */
const LS_CEDI = 'ddmrp_solo_cedi'
export const soloCediOn = () => { try { return localStorage.getItem(LS_CEDI) === '1' } catch { return false } }
export const setSoloCedi = (v: boolean) => { try { localStorage.setItem(LS_CEDI, v ? '1' : '0') } catch { /* sin almacenamiento */ } }
const RUTAS_INFORMES = /^\/(control|alertas|salud|clasificacion)(\/|\?|$)/
// ?modo=todos en la dirección de la pantalla (p.ej. el enlace de Necesidades de compra a Control): tiendas Y CEDI juntos
const modoUrl = () => { try { return new URLSearchParams(location.search).get('modo') } catch { return null } }
const conModo = (path: string) => {
  if (!RUTAS_INFORMES.test(path) || /[?&]solo_cedi=/.test(path)) return path
  const m = modoUrl() === 'todos' ? 'todos' : soloCediOn() ? 'true' : ''
  return m ? path + (path.includes('?') ? '&' : '?') + 'solo_cedi=' + m : path
}

/** Sesion deslizante: el servidor manda un token nuevo (X-Nuevo-Token) cuando el actual ya gasto la mitad de su vida; se guarda sin que el usuario note nada. */
const renovar = (r: Response) => { const n = r.headers.get('X-Nuevo-Token'); if (n && n !== token && !enPrueba()) setToken(n) }
/** Sesion vencida (401): se guarda el motivo para mostrarlo en la pantalla de ingreso en vez de dejar al usuario sin explicacion. */
async function sesionVencida(r: Response) {
  let m = 'Tu sesión venció, entra de nuevo.'
  try { const j = JSON.parse(await r.clone().text()); if (typeof j.detail === 'string' && j.detail) m = j.detail } catch { /* sin detalle */ }
  try { sessionStorage.setItem('aviso_sesion', m + ' (' + new Date().toLocaleTimeString('es-CO') + ')') } catch { /* sin almacenamiento */ }
  const prov = esProveedor()
  localStorage.removeItem('token')
  if (prov && location.pathname !== RUTA_PROVEEDOR) location.href = RUTA_PROVEEDOR; else location.reload()
}

export async function api<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const r = await fetch('/api' + conModo(path), {
    ...init,
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}`, ...(init.headers || {}) },
  })
  if (r.status === 401) await sesionVencida(r)
  renovar(r)
  if (!r.ok) throw new Error(await errorDe(r))
  return r.json()
}

/** GET de una lista que el servidor puede recortar: devuelve las filas y el total real (cabecera X-Total-Rows). */
export async function apiLista<T = any>(path: string): Promise<{ datos: T[]; total: number }> {
  const r = await fetch('/api' + conModo(path), { headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` } })
  if (r.status === 401) await sesionVencida(r)
  renovar(r)
  if (!r.ok) throw new Error(await errorDe(r))
  const datos = await r.json()
  return { datos, total: Number(r.headers.get('x-total-rows') ?? datos.length) }
}

export async function login(usuario: string, clave: string) {
  const r = await fetch('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ username: usuario, password: clave }),
  })
  if (r.status === 401) throw new Error('Credenciales invalidas')
  if (!r.ok) throw new Error(await errorDe(r))
  setToken((await r.json()).access_token); localStorage.setItem('user', usuario)
}

/** POST que devuelve un archivo: lo descarga en el navegador. Devuelve el nombre y los avisos del servidor. */
export async function descargar(path: string, body: unknown) {
  const r = await fetch('/api' + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
    body: JSON.stringify(body),
  })
  if (r.status === 401) await sesionVencida(r)
  renovar(r)
  if (!r.ok) throw new Error(await errorDe(r))
  const nombre = /filename="([^"]+)"/.exec(r.headers.get('content-disposition') ?? '')?.[1] ?? 'archivo.xlsx'
  const url = URL.createObjectURL(await r.blob())
  const a = document.createElement('a'); a.href = url; a.download = nombre; a.click(); URL.revokeObjectURL(url)
  return { nombre, derivado: r.headers.get('x-bodegas-co-derivado'), bajoMinimo: r.headers.get('x-bodegas-bajo-minimo') }
}

function bajarBlob(blob: Blob, nombre: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a'); a.href = url; a.download = nombre; a.click(); URL.revokeObjectURL(url)
}

/** GET que devuelve un archivo (p.ej. el Excel de un maestro). */
export async function bajar(path: string, nombre: string) {
  const r = await fetch('/api' + conModo(path), { headers: { Authorization: `Bearer ${token}` } })
  if (r.status === 401) await sesionVencida(r)
  renovar(r)
  if (!r.ok) throw new Error(await errorDe(r))
  bajarBlob(await r.blob(), nombre)
}

/** POST multipart con un archivo (Excel / CSV). */
export async function subir<T = any>(path: string, archivo: File): Promise<T> {
  if (archivo.size > MAX_SUBIDA_MB * 1024 * 1024) throw new Error(`${MSG_ARCHIVO_GRANDE} (el tuyo pesa ${(archivo.size / 1024 / 1024).toFixed(1)} MB)`)
  const fd = new FormData(); fd.append('archivo', archivo)
  const r = await fetch('/api' + path, { method: 'POST', headers: { Authorization: `Bearer ${token}` }, body: fd })
  if (r.status === 401) await sesionVencida(r)
  renovar(r)
  if (!r.ok) throw new Error(await errorDe(r))
  return r.json()
}

const espera = (ms: number) => new Promise(r => setTimeout(r, ms))
const texto = (e: any) => { const m: string = e.mensaje || 'Trabajando…'; return /…\s*$/.test(m) ? m : m + '…' }

/** Ejecuta una tarea larga (la peticion espera la respuesta) y mientras tanto muestra lo que el servidor va haciendo. */
export async function conProgreso<T>(setMsg: (s: string) => void, fn: () => Promise<T>): Promise<T> {
  let vivo = true
  const t = setInterval(async () => {
    try { const e = await api('/admin/progreso'); if (vivo && e.estado === 'corriendo') setMsg(texto(e)) } catch { /* sin progreso: se queda el mensaje inicial */ }
  }, 2000)
  try { return await fn() } finally { vivo = false; clearInterval(t) }
}

/** Para tareas que el servidor corre en segundo plano (ETL + motor): sigue el progreso hasta que termine. */
export async function seguirTarea(setMsg: (s: string) => void, inicioPrevio: number | null): Promise<{ estado: string; mensaje: string }> {
  let visto = false
  for (let i = 0; i < 2000; i++) {
    await espera(2000)
    try {
      const e = await api('/admin/progreso')
      if (e.inicio !== inicioPrevio) visto = true
      if (visto && e.estado === 'corriendo') setMsg(texto(e))
      else if (visto) return e
      else if (i > 10) return { estado: 'ok', mensaje: 'Lanzado; revisa Alertas en unos minutos' }
    } catch { /* reintenta */ }
  }
  return { estado: 'ok', mensaje: 'Sigue corriendo en segundo plano' }
}

// Conservar filtros al cambiar «Ver solo CEDI» (la pantalla se recarga): la pantalla guarda su estado en sessionStorage y, si el switch marcó la recarga, lo recupera
export const marcarRestaurar = () => { try { sessionStorage.setItem('ddmrp_restaurar', String(Date.now())) } catch { /* sin almacenamiento */ } }
export const restaurarPendiente = () => { try { return Date.now() - Number(sessionStorage.getItem('ddmrp_restaurar') || 0) < 30000 } catch { return false } }
export const guardarEstado = (k: string, v: unknown) => { try { sessionStorage.setItem('ddmrp_est_' + k, JSON.stringify(v)) } catch { /* sin almacenamiento */ } }
export const leerEstado = <T,>(k: string): T | null => { try { if (!restaurarPendiente()) return null; const r = sessionStorage.getItem('ddmrp_est_' + k); return r ? JSON.parse(r) as T : null } catch { return null } }

// ---------- cuentas de PROVEEDOR ----------
/** El token firmado lleva tipo=proveedor: solo sirve para elegir que pantalla mostrar (el servidor valida cada llamada y encierra a estas cuentas en /api/proveedor/*). */
export const esProveedor = () => { try { return JSON.parse(atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))).tipo === 'proveedor' } catch { return false } }
export async function loginProveedor(usuario: string, clave: string) {
  const r = await fetch('/api/proveedor/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ usuario, clave }) })
  if (r.status === 401) throw new Error('Usuario o clave incorrectos')
  if (!r.ok) throw new Error(await errorDe(r))
  const j = await r.json(); setToken(j.access_token); localStorage.setItem('user', j.usuario)
}
/** Un administrador entra al portal como ese proveedor (vista previa de 30 min, solo lectura). */
export async function verComoProveedor(id: number) {
  const r = await api('/proveedores-admin/' + id + '/ver-como', { method: 'POST' })
  if (!enPrueba()) { localStorage.setItem('token_admin', token); localStorage.setItem('user_admin', getUser()) }
  setToken(r.access_token); localStorage.setItem('user', r.usuario); location.href = '/'
}
export function volverDeProveedor() {
  setToken(localStorage.getItem('token_admin') || ''); localStorage.setItem('user', localStorage.getItem('user_admin') || '')
  localStorage.removeItem('token_admin'); localStorage.removeItem('user_admin'); location.href = '/proveedores'
}
