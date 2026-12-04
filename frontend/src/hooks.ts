import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { api } from './api'

/** Devuelve `valor` con retraso: solo cambia cuando el usuario deja de escribir `ms` milisegundos (para filtros de texto que disparan una consulta). */
export function useDebouncedValue<T>(valor: T, ms = 400): T {
  const [v, setV] = useState(valor)
  useEffect(() => { const t = setTimeout(() => setV(valor), ms); return () => clearTimeout(t) }, [valor, ms])
  return v
}

/** Como useState pero recordado en el navegador (localStorage). Guarda al cambiar, no en un efecto; si no hay almacenamiento sigue funcionando en memoria. */
export function useLocalStorage<T>(clave: string, inicial: T): [T, (v: T) => void] {
  const [valor, setValor] = useState<T>(() => {
    try { const g = localStorage.getItem(clave); return g == null ? inicial : (JSON.parse(g) as T) } catch { return inicial }
  })
  const poner = useCallback((v: T) => {
    setValor(v)
    try { localStorage.setItem(clave, JSON.stringify(v)) } catch { /* sin almacenamiento */ }
  }, [clave])
  return [valor, poner]
}

/** Título de la pestaña del navegador mientras la pantalla está abierta; al salir vuelve al anterior. */
export function useDocumentTitle(titulo: string) {
  useEffect(() => { const antes = document.title; document.title = titulo; return () => { document.title = antes } }, [titulo])
}

/** Callback que siempre ve el estado más reciente pero con identidad estable: sirve para registrar listeners una sola vez sin dejar datos viejos
 *  (equivale al `useEffectEvent` de React 19.2). Solo se llama desde efectos y handlers, nunca durante el render. */
export function useEvento<A extends unknown[], R>(fn: (...a: A) => R): (...a: A) => R {
  const ref = useRef(fn)
  useLayoutEffect(() => { ref.current = fn })
  return useCallback((...a: A) => ref.current(...a), [])
}

/** Lectura de datos del servidor con caché (TanStack Query). `leer` es la ruta o una función que trae los datos; `null` = todavía no se puede pedir.
 *  Mientras llegan datos nuevos se conservan los anteriores (la pantalla solo se atenua con `cargando`); una respuesta vieja nunca pisa a una nueva. */
export function useConsulta<T = any>(clave: readonly unknown[], leer: string | (() => Promise<T>) | null, opts: { staleTime?: number } = {}) {
  const q = useQuery<T>({ queryKey: clave, queryFn: () => typeof leer === 'function' ? leer() : api<T>(leer as string), enabled: leer !== null, placeholderData: keepPreviousData, staleTime: opts.staleTime })
  return { datos: q.data as T | undefined, cargando: q.isFetching, error: q.error ? String((q.error as Error)?.message || q.error) : '', recargar: () => q.refetch() }
}

/** Listas de los filtros de Control, Alertas, Salud, Clasificación, Despacho… (tiendas, laboratorios, criterios): una sola consulta compartida y guardada 5 minutos. */
export function useControlFiltros<B extends Record<string, unknown>>(base: B) {
  const { datos, error, cargando } = useConsulta<any>(['control-filtros'], '/control/filtros', { staleTime: 5 * 60_000 })
  const opc = useMemo<any>(() => ({ ...base, ...(datos ?? {}) }), [datos])
  return { opc, error, cargando }
}

/** Error de una acción (descargar un Excel, guardar…) ligado a la consulta que hay en pantalla: al cambiar los filtros se descarta solo. */
export function useErrorDe(clave: string): [string, (m: string) => void] {
  const [e, setE] = useState<{ clave: string; msg: string } | null>(null)
  return [e?.clave === clave ? e.msg : '', (msg: string) => setE({ clave, msg })]
}


// ---------- filtros compartidos entre las pantallas operativas (Dashboard, Salud, Clasificación, Necesidades, Control, Lanzamientos) ----------
// Tienda, laboratorio y criterio de items se conservan al moverte de una pantalla a otra (y al recargar, como los de los reportes). El texto del item
// se conserva solo mientras la pestaña siga abierta: un item suelto olvidado de otro día daría una pantalla vacía sin explicación.
export type FiltrosOp = { bodegas: string[]; labs: string[]; plan: string; crit: string[]; q: string }
const FOP0: FiltrosOp = { bodegas: [], labs: [], plan: '', crit: [], q: '' }
const LSK_FOP = 'ddmrp_filtros_op'
let fop: FiltrosOp = (() => { try { const g = localStorage.getItem(LSK_FOP); if (g) return { ...FOP0, ...JSON.parse(g), q: '' } } catch { /* sin almacenamiento */ } return FOP0 })()
const suscritos = new Set<() => void>()
const mismo = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)
function aplicarFop(p: Partial<FiltrosOp>, avisar: boolean) {
  const nuevo = { ...fop, ...p }
  if (mismo(nuevo, fop)) return
  fop = nuevo
  try { const { q: _q, ...resto } = fop; localStorage.setItem(LSK_FOP, JSON.stringify(resto)) } catch { /* sin almacenamiento */ }
  if (avisar) suscritos.forEach(f => f())
}
/** Cambia filtros compartidos sin avisar a nadie: solo para fijar el punto de partida (enlace con ?tienda=, restauración) antes del primer render. */
export const fijarFiltrosOp = (p: Partial<FiltrosOp>) => aplicarFop(p, false)
export const leerFiltrosOp = () => fop
const cambiarFop = (p: Partial<FiltrosOp>) => aplicarFop(p, true)
const limpiarFop = () => aplicarFop({ ...FOP0 }, true)
const suscribirFop = (cb: () => void) => { suscritos.add(cb); return () => { suscritos.delete(cb) } }
const leerFop = () => fop
export function useFiltrosOp(): [FiltrosOp, (p: Partial<FiltrosOp>) => void, () => void] {
  const f = useSyncExternalStore(suscribirFop, leerFop)
  return [f, cambiarFop, limpiarFop]
}
