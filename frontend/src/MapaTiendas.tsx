import { useEffect, useRef } from 'react'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { Box } from '@mui/material'

/** Mapa de OpenStreetMap con Leaflet (la misma base de admin_bodegas.php en reloj). Puntos = tiendas (círculos, sin íconos externos),
 *  líneas = rutas. `onClick` recibe la coordenada donde se hizo clic (para fijar el pin de una tienda a mano). */
export type Punto = { id: string; lat: number; lng: number; color: string; radio?: number; popup?: string; borde?: string }
export type Linea = { a: [number, number]; b: [number, number]; peso?: number; color?: string; popup?: string; punteada?: boolean }

const COLOMBIA: L.LatLngBoundsExpression = [[-4.3, -79.1], [12.5, -66.8]]

export default function MapaTiendas({ puntos, lineas = [], alto = 460, onClick, encuadrar = true }:
  { puntos: Punto[]; lineas?: Linea[]; alto?: number | string; onClick?: (lat: number, lng: number) => void; encuadrar?: boolean }) {
  const div = useRef<HTMLDivElement>(null)
  const mapa = useRef<L.Map | null>(null)
  const capa = useRef<L.LayerGroup | null>(null)
  const clic = useRef(onClick)
  clic.current = onClick

  useEffect(() => {
    if (!div.current) return
    const m = L.map(div.current, { zoomControl: true, attributionControl: true }).fitBounds(COLOMBIA)
    // OSM bloquea (403 «Blocked») las teselas que llegan sin Referer, y la app manda Referrer-Policy: same-origin (seguridad.inc), que lo quita
    // en todo pedido a otro dominio. Aqui se pide solo el origen (https://dominio, sin ruta ni datos), que es lo que exige su politica de uso.
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19, referrerPolicy: 'strict-origin-when-cross-origin', attribution: '&copy; colaboradores de <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    }).addTo(m)
    m.on('click', e => clic.current?.(e.latlng.lat, e.latlng.lng))
    capa.current = L.layerGroup().addTo(m)
    mapa.current = m
    const ro = new ResizeObserver(() => m.invalidateSize())
    ro.observe(div.current)
    return () => { ro.disconnect(); m.remove(); mapa.current = null }
  }, [])

  useEffect(() => {
    const m = mapa.current, g = capa.current
    if (!m || !g) return
    g.clearLayers()
    const max = Math.max(1, ...lineas.map(l => l.peso ?? 1))
    for (const l of lineas) {
      const pl = L.polyline([l.a, l.b], { color: l.color ?? '#1565c0', weight: 1.5 + 6 * Math.sqrt((l.peso ?? 1) / max), opacity: 0.75, dashArray: l.punteada ? '6 6' : undefined })
      if (l.popup) pl.bindPopup(l.popup)
      pl.addTo(g)
    }
    const caja: [number, number][] = []
    for (const p of puntos) {
      const c = L.circleMarker([p.lat, p.lng], { radius: p.radio ?? 6, color: p.borde ?? '#fff', weight: 1.5, fillColor: p.color, fillOpacity: 0.9 })
      c.bindTooltip(p.id)
      if (p.popup) c.bindPopup(p.popup)
      c.addTo(g)
      caja.push([p.lat, p.lng])
    }
    if (encuadrar && caja.length) m.fitBounds(L.latLngBounds(caja).pad(0.15), { maxZoom: 12 })
  }, [puntos, lineas, encuadrar])

  return <Box ref={div} sx={{ height: alto, width: '100%', borderRadius: 1, border: '1px solid', borderColor: 'divider', cursor: onClick ? 'crosshair' : undefined }} />
}
