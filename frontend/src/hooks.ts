import { useCallback, useEffect, useState } from 'react'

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
