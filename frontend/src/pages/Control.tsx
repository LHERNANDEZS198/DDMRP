import Plegable from '../Plegable'
import { useEffect, useMemo, useState, useRef } from 'react'
import Tabla from '../Tabla'
import { ColDef, ICellRendererParams } from 'ag-grid-community'
import { Autocomplete, Box, Button, Card, CardActionArea, Checkbox, Chip, FormControlLabel, MenuItem, Paper, Tab, Tabs, TextField, Tooltip, Typography } from '@mui/material'
import { useLocation, useSearchParams } from 'react-router-dom'
import { BufferTrend, ZonaShare, Punto } from '../TrendCharts'
import { api, bajar, guardarEstado, leerEstado } from '../api'
import { bodegasDeEmpresa, colsCobertura, tiendasDeEmpresa } from '../filtros'
import { AYUDA, ayudar } from '../ayuda'
import { useEmpresa } from '../Empresa'
import Calculando from '../Calculando'
import { BotonSolicitar } from '../Solicitudes'
import { useDocumentTitle, useControlFiltros, fijarFiltrosOp, leerFiltrosOp, useFiltrosOp } from '../hooks'
import ItemBuscador from '../ItemBuscador'

const COLOR: Record<string, string> = { ROJA: '#c62828', AMARILLA: '#f9a825', VERDE: '#2e7d32', EXCESO: '#1565c0', NO_APLICA: '#9e9e9e' }
const HEAT: Record<string, string> = { R: '#E8B9B7', A: '#FFC000', V: '#92D050', E: '#4792DC', N: '#D9D9D9' }   // mismos colores del Excel de control
const METRICAS_MAPA = [{ k: 'inventario', label: 'Inventario (u.)' }, { k: 'flujo_neto', label: 'Flujo neto (u.)' }, { k: 'pct_buffer', label: '% de buffer' }]
const ZONAS = ['ROJA', 'AMARILLA', 'VERDE', 'EXCESO', 'NO_APLICA']
const KEY: Record<string, string> = { ROJA: 'roja', AMARILLA: 'amarilla', VERDE: 'verde', EXCESO: 'exceso', NO_APLICA: 'no_aplica' }
const ETQ: Record<string, string> = { ROJA: 'Rojo', AMARILLA: 'Amarillo', VERDE: 'Verde', EXCESO: 'Exceso', NO_APLICA: 'No aplica' }
const NIVELES = [
  { k: 'empresa', label: 'Empresa' }, { k: 'bodega', label: 'Tienda' }, { k: 'clase', label: 'Clase de tienda' }, { k: 'laboratorio', label: 'Laboratorio' }, { k: 'criterio', label: 'Criterio de items' },
  { k: 'item', label: 'Item' }, { k: 'detalle', label: 'Tienda × item' },
] as const
type Nivel = typeof NIVELES[number]['k']
const SIGUIENTE: Record<Nivel, Nivel> = { empresa: 'bodega', clase: 'bodega', bodega: 'laboratorio', laboratorio: 'item', criterio: 'item', item: 'detalle', detalle: 'detalle' }
type F = { empresa: string[]; bodegas: string[]; labs: string[]; q: string; zonas: string[]; dia: string; plan: string; crit: string[] }
const VACIO: F = { empresa: [], bodegas: [], labs: [], q: '', zonas: [], dia: '', plan: '', crit: [] }

const qs = (f: F, sinZonas = false) => {
  const p = new URLSearchParams()
  if (f.empresa.length) p.set('empresa', f.empresa.join(','))
  if (f.bodegas.length) p.set('bodegas', f.bodegas.join(','))
  if (f.labs.length) p.set('labs', f.labs.join(','))
  if (f.q.trim()) p.set('q', f.q.trim())
  if (!sinZonas && f.zonas.length) p.set('zonas', f.zonas.join(','))
  if (f.dia) p.set('dia', f.dia)
  if (f.plan && f.crit.length) p.set('crit', f.crit.map(v => `${f.plan}:${v}`).join(','))
  return p
}

/** Barra apilada con el % de combinaciones en cada zona. Solo las que tienen buffer: las «No aplica» (sin ADU y sin stock) no ocupan espacio. */
function ZonaBar(p: ICellRendererParams) {
  const g = p.data; const base = (g?.n ?? 0) - (g?.no_aplica ?? 0); if (!g?.n || base <= 0) return null
  return (
    <Box sx={{ display: 'flex', height: 18, width: '100%', borderRadius: 1, overflow: 'hidden', alignSelf: 'center', mt: '9px' }}>
      {ZONAS.filter(z => z !== 'NO_APLICA').map(z => g[KEY[z]] > 0 && (
        <Tooltip key={z} title={`${z}: ${g[KEY[z]].toLocaleString()} (${((g[KEY[z]] / base) * 100).toFixed(1)}% de las ${base.toLocaleString()} con buffer${g.no_aplica ? ` · ${g.no_aplica.toLocaleString()} no aplican` : ''})`}>
          <Box sx={{ width: `${(g[KEY[z]] / base) * 100}%`, bgcolor: COLOR[z], color: '#fff', fontSize: 10, textAlign: 'center', lineHeight: '18px' }}>
            {(g[KEY[z]] / base) * 100 >= 9 ? Math.round((g[KEY[z]] / base) * 100) + '%' : ''}</Box>
        </Tooltip>))}
    </Box>)
}

/** Barra del buffer: rojo hasta TOR, amarillo hasta TOY aj., verde hasta TOG aj.; la raya negra es el flujo neto. */
function BufferBar(p: ICellRendererParams) {
  const d = p.data; if (!d) return null
  const tor = +d.tor, toy = +d.toy_aj, tog = +d.tog_aj, nfp = +d.flujo_neto
  const max = Math.max(tog * 1.25, nfp, 1)
  const w = (v: number) => `${(Math.max(v, 0) / max) * 100}%`
  const pos = `${(Math.min(Math.max(nfp, 0), max) / max) * 100}%`
  return (
    <Tooltip title={`Flujo neto ${nfp} · TOR ${tor} · TOY aj. ${toy} · TOG aj. ${tog}`}>
      <Box sx={{ position: 'relative', display: 'flex', height: 14, width: '100%', mt: '13px', borderRadius: .5, overflow: 'hidden', bgcolor: '#cfd8dc' }}>
        <Box sx={{ width: w(tor), bgcolor: COLOR.ROJA }} />
        <Box sx={{ width: w(toy - tor), bgcolor: COLOR.AMARILLA }} />
        <Box sx={{ width: w(tog - toy), bgcolor: COLOR.VERDE }} />
        <Box sx={{ position: 'absolute', left: pos, top: -2, bottom: -2, width: 3, bgcolor: '#000', transform: 'translateX(-1px)' }} />
      </Box>
    </Tooltip>)
}

const pill = (p: ICellRendererParams) => p.value == null ? '' :
  <Chip size="small" label={p.value} sx={{ bgcolor: COLOR[p.value] ?? '#999', color: '#fff', height: 20, fontSize: 11 }} />
const pctCell = (p: { value: any }) => p.value == null ? '' : Number(p.value).toFixed(0) + '%'

const hoy = () => new Date().toISOString().slice(0, 10)
const hace = (d: number) => new Date(Date.now() - d * 86400000).toISOString().slice(0, 10)
const MOVS = [
  { k: '', label: 'Todos los cambios' }, { k: 'entraron_rojo', label: 'Entraron a rojo' }, { k: 'salieron_rojo', label: 'Salieron de rojo' },
  { k: 'empeoraron', label: 'Empeoraron' }, { k: 'mejoraron', label: 'Mejoraron' }, { k: 'entraron_exceso', label: 'Entraron a exceso' },
]
const delta = (a: number, b: number, malo: 'sube' | 'baja' | null) => {   // flecha con color segun si subir es bueno o malo
  const d = b - a; if (!d) return <span style={{ color: '#777' }}>= 0</span>
  const mal = malo === null ? false : (malo === 'sube') === (d > 0)
  return <span style={{ color: malo === null ? '#555' : mal ? '#c62828' : '#2e7d32', fontWeight: 600 }}>{d > 0 ? '▲' : '▼'} {Math.abs(d).toLocaleString(undefined, { maximumFractionDigits: 1 })}</span>
}
function Antes({ p, ini, fin, malo }: { p: ICellRendererParams; ini: string; fin: string; malo: 'sube' | 'baja' | null }) {
  const a = +p.data[ini], b = +p.data[fin]
  return <span>{a.toLocaleString()} → <b>{b.toLocaleString()}</b> {delta(a, b, malo)}</span>
}
/** Dos barras finas: zonas al inicio y al final del periodo. */
function ZonaBar2(p: ICellRendererParams) {
  const g = p.data; if (!g) return null
  const una = (suf: string, n0: number) => { const n = n0 - (g['no_aplica' + suf] ?? 0)      // solo combinaciones con buffer: «No aplica» no ocupa espacio
    return (
    <Box sx={{ display: 'flex', height: 9, width: '100%', borderRadius: .5, overflow: 'hidden', bgcolor: '#eee' }}>
      {ZONAS.filter(z => z !== 'NO_APLICA').map(z => g[KEY[z] + suf] > 0 && n > 0 && <Box key={z} sx={{ width: `${(g[KEY[z] + suf] / n) * 100}%`, bgcolor: COLOR[z] }} />)}
    </Box>) }
  return <Box sx={{ display: 'grid', gap: '3px', alignSelf: 'center', width: '100%', mt: '9px' }}>{una('_ini', g.n_ini)}{una('_fin', g.n_fin)}</Box>
}

export default function Control() {
  const ruta = useLocation().pathname
  const cambiosModo = ruta.startsWith('/control/cambios')
  const tendModo = ruta.startsWith('/control/tendencia')
  useDocumentTitle(cambiosModo ? 'Control · Cambios' : tendModo ? 'Control · Tendencia' : ruta.startsWith('/control/mapa') ? 'Control · Mapa de calor' : 'Control · Foto actual')
  const mapaModo = ruta.startsWith('/control/mapa')
  const [mapa, setMapa] = useState<{ fechas: string[]; filas: any[]; total: number; truncado: boolean }>({ fechas: [], filas: [], total: 0, truncado: false })
  const [paso, setPaso] = useState(1); const [metrica, setMetrica] = useState('inventario'); const [orden, setOrden] = useState('critico')
  const [ignorarVacios, setIgnorarVacios] = useState(true)   // mapa: esconde lo que no tiene ADU ni inventario (mucho ruido)
  const [bajando, setBajando] = useState(false)
  const [selGrp, setSelGrp] = useState<any[]>([])   // filas marcadas en los niveles Laboratorio / Item: base de «Solicitar cambio» a ese nivel
  const [selDet, setSelDet] = useState<any[]>([])   // filas marcadas en el detalle: base de «Solicitar cambio»
  const [serie, setSerie] = useState<Punto[]>([])
  const [desde, setDesde] = useState(hace(ruta.startsWith('/control/tendencia') ? 90 : ruta.startsWith('/control/mapa') ? 30 : 7)); const [hasta, setHasta] = useState(hoy())
  const [mov, setMov] = useState('')
  const [periodo, setPeriodo] = useState<{ desde: string; hasta: string } | null>(null)
  const [matriz, setMatriz] = useState<{ de: string; a: string; n: number }[]>([])
  // ?tienda=SV011&item=058076 (viene del boton de la matriz de despacho): abre filtrado en el detalle de esa tienda e item
  const [sp] = useSearchParams()
  const tiendaUrl = sp.get('tienda') ?? '', itemUrl = sp.get('item') ?? ''
  const { lista: empG } = useEmpresa()
  const guardado = useMemo(() => (tiendaUrl || itemUrl) ? null : leerEstado<{ f: F; nivel: Nivel; q: string }>('control'), [])   // recarga del switch «Ver solo CEDI»: se conservan los filtros
  const [f0Propio, setPropio] = useState<F>(() => {
    const i: F = guardado ? { ...VACIO, ...guardado.f } : ({ ...VACIO, bodegas: tiendaUrl ? [tiendaUrl] : [], q: itemUrl })
    if (guardado || tiendaUrl || itemUrl) fijarFiltrosOp({ bodegas: i.bodegas, labs: i.labs, plan: i.plan, crit: i.crit, q: i.q })      // el punto de partida (enlace o recarga de «Ver solo CEDI») manda sobre lo compartido
    return i
  })
  const [fop, setFop] = useFiltrosOp()      // tienda, laboratorio, criterio e item se comparten con las demás pantallas
  const f0 = useMemo<F>(() => ({ ...f0Propio, bodegas: fop.bodegas, labs: fop.labs, plan: fop.plan, crit: fop.crit, q: fop.q }), [f0Propio, fop])
  const f0Ref = useRef(f0); f0Ref.current = f0
  const setF = (u: F | ((x: F) => F)) => {
    const nx = typeof u === 'function' ? u(f0Ref.current) : u
    f0Ref.current = nx; setPropio(nx); setFop({ bodegas: nx.bodegas, labs: nx.labs, plan: nx.plan, crit: nx.crit, q: nx.q })
  }
  const f = useMemo<F>(() => ({ ...f0, empresa: empG }), [f0, empG.join()])
  const [qTxt, setQTxt] = useState(guardado ? guardado.q : itemUrl || leerFiltrosOp().q)
  const [nivel, setNivel] = useState<Nivel>(guardado ? guardado.nivel : tiendaUrl || itemUrl ? 'detalle' : 'empresa')
  useEffect(() => { guardarEstado('control', { f: f0, nivel, q: qTxt }) }, [f0, nivel, qTxt])
  const { opc, error: errOpc, cargando: opcCargando } = useControlFiltros({ tiendas: [], laboratorios: [], dias: [], empresas: [], criterios: [], ejecucion: null })
  // Cada dato se guarda con el modo (foto / cambios) con que se pidió: si cambias de pestaña no se usa lo de la otra
  const [kpiRaw, setKpi] = useState<{ m: boolean; v: any } | null>(null)
  const [gruposRaw, setGrupos] = useState<{ m: boolean; v: any[] } | null>(null)
  const [detRaw, setDet] = useState<{ m: boolean; v: { filas: any[]; total: number; truncado: boolean } } | null>(null)
  const kpi = kpiRaw && kpiRaw.m === cambiosModo ? kpiRaw.v : null
  const grupos = gruposRaw && gruposRaw.m === cambiosModo ? gruposRaw.v : []
  // la selección de filas es de los grupos que se ven: al cambiar de nivel o llegar otros grupos se descarta (ajuste durante el render, sin efecto)
  const [gruposVistos, setGruposVistos] = useState({ nivel, gruposRaw })
  if (gruposVistos.nivel !== nivel || gruposVistos.gruposRaw !== gruposRaw) { setGruposVistos({ nivel, gruposRaw }); setSelGrp([]) }
  const det = detRaw && detRaw.m === cambiosModo ? detRaw.v : { filas: [], total: 0, truncado: false }
  const [cargando, setCargando] = useState(false)
  const [kpiCargando, setKpiCargando] = useState(false)   // los indicadores y las opciones de filtro llegan aparte de la tabla
  const [errAcc, setErr] = useState('')
  const err = errAcc || errOpc

  useEffect(() => { const t = setTimeout(() => setF(x => x.q === qTxt ? x : { ...x, q: qTxt }), 400); return () => clearTimeout(t) }, [qTxt])

  const clave = qs(f).toString()
  const per = `desde=${desde}&hasta=${hasta}`
  useEffect(() => {
    let vivo = true; setCargando(true); setKpiCargando(false); setErr('')
    if (tendModo) {
      api(`/control/tendencia?${qs(f, true)}&${per}`).then(r => vivo && setSerie(r.serie)).catch(e => vivo && setErr(e.message)).finally(() => vivo && setCargando(false))
      return () => { vivo = false }
    }
    if (mapaModo) {
      api(`/control/mapa?limit=3000&paso=${paso}&metrica=${metrica}&orden=${orden}&ignorar_vacios=${ignorarVacios}&${qs(f)}&${per}`).then(r => vivo && setMapa(r)).catch(e => vivo && setErr(e.message)).finally(() => vivo && setCargando(false))
      setKpiCargando(true); api(`/control/resumen?agrupar=empresa&${qs(f, true)}`).then(r => vivo && setKpi({ m: false, v: r.total })).catch(() => {}).finally(() => vivo && setKpiCargando(false))
      return () => { vivo = false }
    }
    const base = cambiosModo ? '/control/cambios' : '/control/resumen'
    const extra = (cambiosModo ? '&' + per : '') + (nivel === 'criterio' ? '&plan=' + encodeURIComponent(f.plan || opc.criterios?.[0]?.plan_id || '') : '')
    setKpiCargando(true)
    api(`${base}?agrupar=empresa&${qs(f, true)}${extra}`).then(r => { if (!vivo) return; setKpi({ m: cambiosModo, v: r.total }); if (cambiosModo) { setPeriodo(r.periodo); setMatriz(r.matriz) } })
      .catch(e => vivo && setErr(e.message)).finally(() => vivo && setKpiCargando(false))
    const p = nivel === 'detalle'
      ? api(cambiosModo ? `/control/cambios/detalle?limit=5000&mov=${mov}&${qs(f)}&${per}` : '/control/detalle?limit=5000&' + qs(f)).then(r => vivo && setDet({ m: cambiosModo, v: r }))
      : api(`${base}?agrupar=${nivel}&${qs(f)}${extra}`).then(r => vivo && setGrupos({ m: cambiosModo, v: r.grupos }))
    p.catch(e => vivo && setErr(e.message)).finally(() => vivo && setCargando(false))
    return () => { vivo = false }
  }, [clave, f.plan, nivel === 'criterio' ? opc.criterios : null, nivel, cambiosModo, tendModo, mapaModo, desde, hasta, mov, paso, metrica, orden, ignorarVacios])

  const total = (cambiosModo ? kpi?.n_fin : kpi?.n) || 1
  const planNombre = (p: string) => opc.criterios?.find((x: any) => x.plan_id === p)?.nombre ?? p
  const critNombre = (p: string, v: string) => opc.criterios?.find((x: any) => x.plan_id === p)?.valores.find((y: any) => y.id === v)?.nombre ?? v
  const nombreTienda = (id: string) => opc.tiendas.find((t: any) => t.bodega_id === id)?.nombre
  const claseTienda = (id: string) => opc.tiendas.find((t: any) => t.bodega_id === id)?.clase
  const [clases, setClases] = useState<string[]>([])   // filtro por clase de tienda: marca las tiendas de esa clase en el filtro Tienda
  const elegirClases = (v: string[]) => { setClases(v); setF(x => ({ ...x, bodegas: v.length ? tiendasDeEmpresa(opc.tiendas, x.empresa).filter((t: any) => v.includes(t.clase)).map((t: any) => t.bodega_id) : [] })) }
  const entrar = (clave: string) => {   // zoom in: aplica el filtro del grupo y baja un nivel
    setF(x => nivel === 'empresa' ? { ...x, empresa: [clave] } : nivel === 'bodega' ? { ...x, bodegas: [clave] }
      : nivel === 'clase' ? { ...x, bodegas: tiendasDeEmpresa(opc.tiendas, x.empresa).filter((t: any) => (t.clase ?? '(sin clase)') === clave).map((t: any) => t.bodega_id) }
      : nivel === 'laboratorio' ? { ...x, labs: [clave] } : nivel === 'criterio' ? { ...x, plan: x.plan || opc.criterios?.[0]?.plan_id || '', crit: [clave] } : nivel === 'item' ? { ...x, q: clave } : x)
    if (nivel === 'item') setQTxt(clave)
    setNivel(SIGUIENTE[nivel])
  }
  const quitar = (k: keyof F, v?: string) => {   // zoom out: quita un filtro
    setF(x => ({ ...x, [k]: Array.isArray(x[k]) ? (x[k] as string[]).filter(y => y !== v) : '' }))
    if (k === 'q') setQTxt('')
  }
  const hayFiltros = f.bodegas.length + f.labs.length + f.zonas.length + f.crit.length > 0 || !!f.q || !!f.dia

  const colsGrupo: ColDef[] = useMemo(() => [
    { field: 'clave', headerName: NIVELES.find(n => n.k === nivel)?.label, width: 130, pinned: 'left', ...(nivel === 'laboratorio' || nivel === 'item' ? { checkboxSelection: true, headerCheckboxSelection: true } : {}) },
    { field: 'nombre', headerName: 'Nombre', flex: 1, minWidth: 180 },
    { field: 'clase_tienda', headerName: 'Clase', width: 80, filter: true, hide: nivel !== 'bodega', headerTooltip: AYUDA['Clase de tienda'] },
    { field: 'n', headerName: 'Combinaciones', type: 'numericColumn', width: 130, headerTooltip: 'Pares tienda × item que tiene el motor en este grupo: cada fila de buffer que calcula' },
    { field: 'inventario', headerName: 'Inventario', type: 'numericColumn', width: 115, valueFormatter: p => Math.round(p.value ?? 0).toLocaleString(), headerTooltip: 'Unidades en inventario hoy (suma de lo filtrado)' },
    { field: 'en_transito', headerName: 'Tránsito', type: 'numericColumn', width: 100, valueFormatter: p => Math.round(p.value ?? 0).toLocaleString() },
    { field: 'tog_aj', headerName: 'Buffer (TOG)', type: 'numericColumn', width: 120, valueFormatter: p => Math.round(p.value ?? 0).toLocaleString(), headerTooltip: 'Tope verde ajustado: hasta donde se repone' },
    { headerName: 'Zonas del buffer', cellRenderer: ZonaBar, width: 260, sortable: false },
    { field: 'roja', headerName: 'Rojo', type: 'numericColumn', width: 85, cellStyle: { color: COLOR.ROJA, fontWeight: 600 } },
    { field: 'amarilla', headerName: 'Amarillo', type: 'numericColumn', width: 95 },
    { field: 'verde', headerName: 'Verde', type: 'numericColumn', width: 85 },
    { field: 'exceso', headerName: 'Exceso', type: 'numericColumn', width: 90 },
    { field: 'no_aplica', headerName: 'No aplica', type: 'numericColumn', width: 100, headerTooltip: AYUDA['No aplica'] },
    { field: 'agotado', headerName: 'Agotado', type: 'numericColumn', width: 100, headerTooltip: AYUDA['Agotado'] },
    { field: 'pct_prom', headerName: '% buffer prom.', type: 'numericColumn', width: 130, valueFormatter: p => p.value == null ? '' : p.value + '%' },
    { field: 'a_pedir', headerName: 'A pedir', type: 'numericColumn', width: 100 },
    { field: 'unidades', headerName: 'Unidades sug.', type: 'numericColumn', width: 130, valueFormatter: p => Math.round(p.value).toLocaleString() },
  ], [nivel])
  const colsCambios: ColDef[] = useMemo(() => [
    { field: 'clave', headerName: NIVELES.find(n => n.k === nivel)?.label, width: 130, pinned: 'left' },
    { field: 'nombre', headerName: 'Nombre', flex: 1, minWidth: 170 },
    { headerName: 'Antes / ahora', cellRenderer: ZonaBar2, width: 200, sortable: false },
    { headerName: 'Rojo', width: 180, cellRenderer: (p: ICellRendererParams) => <Antes p={p} ini="roja_ini" fin="roja_fin" malo="sube" /> },
    { headerName: 'Amarillo', width: 170, cellRenderer: (p: ICellRendererParams) => <Antes p={p} ini="amarilla_ini" fin="amarilla_fin" malo={null} /> },
    { headerName: 'Verde', width: 180, cellRenderer: (p: ICellRendererParams) => <Antes p={p} ini="verde_ini" fin="verde_fin" malo="baja" /> },
    { headerName: 'Exceso', width: 170, cellRenderer: (p: ICellRendererParams) => <Antes p={p} ini="exceso_ini" fin="exceso_fin" malo="sube" /> },
    { headerName: 'No aplica', width: 170, cellRenderer: (p: ICellRendererParams) => <Antes p={p} ini="no_aplica_ini" fin="no_aplica_fin" malo={null} /> },
    { headerName: '% buffer prom.', width: 190, cellRenderer: (p: ICellRendererParams) => <Antes p={p} ini="pct_ini" fin="pct_fin" malo="baja" /> },
    { field: 'entraron_rojo', headerName: 'Entraron a rojo', type: 'numericColumn', width: 130, cellStyle: { color: COLOR.ROJA, fontWeight: 600 } },
    { field: 'salieron_rojo', headerName: 'Salieron de rojo', type: 'numericColumn', width: 135, cellStyle: { color: COLOR.VERDE, fontWeight: 600 } },
    { field: 'empeoraron', headerName: 'Empeoraron', type: 'numericColumn', width: 115 },
    { field: 'mejoraron', headerName: 'Mejoraron', type: 'numericColumn', width: 110 },
  ], [nivel])
  const colsDetCambios: ColDef[] = [
    { field: 'bodega_id', headerName: 'Tienda', width: 100, pinned: 'left', filter: true },
    { field: 'bodega_nombre', headerName: 'Nombre tienda', width: 160, filter: true },
    { field: 'clase_tienda', headerName: 'Clase', width: 80, filter: true, headerTooltip: AYUDA['Clase de tienda'] },
    { field: 'producto_id', headerName: 'Item', width: 100, filter: true },
    { field: 'descripcion', headerName: 'Descripción', flex: 1, minWidth: 220, filter: true },
    { field: 'laboratorio', headerName: 'Lab.', width: 90, filter: true },
    { field: 'zona_ini', headerName: 'Antes', width: 115, cellRenderer: pill, filter: true },
    { field: 'zona_fin', headerName: 'Ahora', width: 115, cellRenderer: pill, filter: true },
    { field: 'pct_ini', headerName: '% antes', type: 'numericColumn', width: 95, valueFormatter: pctCell },
    { field: 'pct_fin', headerName: '% ahora', type: 'numericColumn', width: 95, valueFormatter: pctCell },
    { field: 'delta', headerName: 'Cambio (pp)', type: 'numericColumn', width: 115, sort: 'asc', valueFormatter: p => p.value == null ? '' : (p.value > 0 ? '+' : '') + Number(p.value).toFixed(0) },
  ]
  const colsDet: ColDef[] = [
    { field: 'bodega_id', headerName: 'Tienda', width: 120, pinned: 'left', filter: true, checkboxSelection: true, headerCheckboxSelection: true },
    { field: 'bodega_nombre', headerName: 'Nombre tienda', width: 160, filter: true },
    { field: 'clase_tienda', headerName: 'Clase', width: 80, filter: true, headerTooltip: AYUDA['Clase de tienda'] },
    { field: 'producto_id', headerName: 'Item', width: 100, filter: true },
    { field: 'descripcion', headerName: 'Descripción', flex: 1, minWidth: 220, filter: true },
    { field: 'laboratorio', headerName: 'Lab.', width: 90, filter: true },
    { field: 'zona', width: 110, cellRenderer: pill, filter: true },
    { field: 'pct_buffer', headerName: '% buffer', type: 'numericColumn', width: 100, valueFormatter: pctCell, filter: 'agNumberColumnFilter' },
    { field: 'pct_buffer', colId: 'buffer_barra', headerName: 'Buffer', cellRenderer: BufferBar, width: 220, filter: 'agNumberColumnFilter', headerTooltip: 'Barra del buffer. Ordena y filtra por el % de buffer (0 = vacío, 100 = tope verde).' },
    { field: 'inventario', type: 'numericColumn', width: 100 },
    { field: 'en_transito', headerName: 'Tránsito', type: 'numericColumn', width: 95 },
    { field: 'rit_dias', headerName: 'RIT abierto (d)', type: 'numericColumn', width: 120, filter: true, headerTooltip: 'Días del RIT (requisición de abastecimiento) más viejo que sigue abierto para este item en esta tienda. Pasa el umbral de Configuración (rit_alerta_dias): hay que despacharlo o anularlo en Siesa', tooltipField: 'rit_detalle', cellStyle: p => p.value != null ? { color: '#b71c1c', fontWeight: 700 } : undefined },
    { field: 'flujo_neto', headerName: 'Flujo neto', type: 'numericColumn', width: 105 },
    { field: 'adu', headerName: 'ADU', type: 'numericColumn', width: 90 },
    ...colsCobertura(),
    { field: 'cantidad_sugerida', headerName: 'Sugerido', type: 'numericColumn', width: 100 },
    { field: 'costo', headerName: 'Costo prom.', type: 'numericColumn', width: 115, headerTooltip: 'Costo promedio por instalación (Siesa)', valueFormatter: p => p.value == null ? '' : '$' + Math.round(p.value).toLocaleString('es-CO') },
    { field: 'condenado', headerName: 'Condenado', width: 110, cellRenderer: (p: ICellRendererParams) => p.value ? <Chip size="small" label="NxP" sx={{ height: 20, fontSize: 11, bgcolor: '#424242', color: '#fff' }} /> : '' },
  ]

  const colsMapa: ColDef[] = useMemo(() => [
    { field: 'bodega_id', headerName: 'Tienda', width: 90, pinned: 'left', filter: true },
    { field: 'producto_id', headerName: 'Item', width: 90, pinned: 'left', filter: true },
    { field: 'descripcion', headerName: 'Descripción', width: 230, filter: true },
    { field: 'bodega_nombre', headerName: 'Nombre tienda', width: 150, filter: true },
    { field: 'laboratorio', headerName: 'Lab.', width: 80, filter: true },
    { field: 'adu', headerName: 'ADU', type: 'numericColumn', width: 80, valueFormatter: p => p.value == null ? '' : Number(p.value).toFixed(1) },
    { field: 'clase', headerName: 'Clase', width: 80, filter: true, headerTooltip: 'ABC × XYZ por margen (12 meses), recalculado con los filtros' },
    { field: 'ranking', headerName: 'Ranking', type: 'numericColumn', width: 90, headerTooltip: 'Puesto dentro de lo filtrado (1 = el que más aporta)' },
    { field: 'prom_venta', headerName: 'Prom. mes venta $', type: 'numericColumn', width: 135, valueFormatter: p => p.value == null ? '' : '$' + Math.round(p.value).toLocaleString('es-CO') },
    { field: 'prom_unid', headerName: 'Prom. mes unid.', type: 'numericColumn', width: 120, valueFormatter: p => p.value == null ? '' : Math.round(p.value).toLocaleString('es-CO') },
    ...mapa.fechas.map((fe, i): ColDef => ({
      headerName: fe.slice(5), width: 62, sortable: false, suppressMovable: true, headerTooltip: fe,
      valueGetter: p => p.data?.v?.[i] ?? null, valueFormatter: p => p.value == null ? '' : Number(p.value).toLocaleString(),
      cellStyle: p => { const c = HEAT[p.data?.z?.[i] ?? ' ']; return { textAlign: 'center', padding: 0, ...(c ? { backgroundColor: c } : {}) } },
    })),
  ], [mapa.fechas])
  const excel = async () => {
    setBajando(true); setErr('')
    try {
      const vista = tendModo ? 'tendencia' : cambiosModo ? 'cambios' : 'foto'
      if (mapaModo) await bajar(`/control/mapa/excel?paso=${paso}&metrica=${metrica}&orden=${orden}&ignorar_vacios=${ignorarVacios}&${qs(f)}&${per}`, 'mapa_calor.xlsx')
      else await bajar(`/control/excel?vista=${vista}&agrupar=${nivel === 'detalle' ? 'bodega' : nivel}&${qs(f, tendModo)}${vista !== 'foto' ? '&' + per : ''}${cambiosModo && mov ? '&mov=' + mov : ''}${nivel === 'criterio' ? '&plan=' + encodeURIComponent(f.plan || opc.criterios?.[0]?.plan_id || '') : ''}`, `control_${vista}.xlsx`)
    } catch (e: any) { setErr(e.message) } finally { setBajando(false) }
  }

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', height: '100%', gap: 1.5, minHeight: 600 }}>
      <Calculando activo={cargando || kpiCargando || opcCargando} texto={tendModo ? 'Calculando la tendencia' : mapaModo ? 'Calculando el mapa de calor' : cambiosModo ? 'Calculando los cambios del periodo' : (cargando || kpiCargando) ? 'Calculando el control' : 'Cargando las opciones de filtro'} />
      {/* Indicadores del alcance actual: clic en una zona = filtrar por ella */}
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
        <Typography variant="h6" sx={{ fontWeight: 700, flex: 1 }}>{mapaModo ? 'Control DDMRP · mapa de calor' : tendModo ? 'Control DDMRP · tendencia en el tiempo' : cambiosModo ? 'Control DDMRP · cambios en un periodo' : 'Control DDMRP · foto actual'}</Typography>
        {!tendModo && !mapaModo && !cambiosModo && (nivel === 'detalle' || nivel === 'laboratorio' || nivel === 'item') && <BotonSolicitar key={nivel} exigirTienda={nivel === 'detalle'} tiendasFiltradas={f.bodegas.length} hayFiltroTienda={f.bodegas.length > 0} nivelInicial={nivel === 'laboratorio' ? 'laboratorio' : nivel === 'item' ? 'item' : undefined}
          filas={nivel === 'detalle' ? selDet : selGrp.map(g => nivel === 'laboratorio' ? { laboratorio: g.clave, descripcion: g.nombre } : { producto_id: g.clave, descripcion: g.nombre })} empresas={empG} labsFiltro={f.labs} labNombres={Object.fromEntries((opc.laboratorios ?? []).map((l: any) => [l.codigo, l.nombre]))} />}
        <Tooltip title="Baja a Excel lo que ves, con los mismos filtros (sin el tope de filas de la pantalla)"><span><Button size="small" variant="outlined" disabled={bajando} onClick={excel}>{bajando ? 'Generando…' : 'Descargar Excel'}</Button></span></Tooltip>
      </Box>
      <Plegable id="control" titulo="indicadores y filtros" resumen={<>
        {!tendModo && kpi && <Chip size="small" label={`${(cambiosModo ? kpi.n_fin : kpi.n)?.toLocaleString()} combinaciones`} />}
        {!tendModo && kpi && ZONAS.map(z => <Chip key={z} size="small" label={`${ETQ[z]} ${(kpi[KEY[z] + (cambiosModo ? '_fin' : '')] ?? 0).toLocaleString()}`} sx={{ bgcolor: COLOR[z], color: '#fff' }} />)}
        {hayFiltros && <Chip size="small" variant="outlined" label="con filtros" />}</>}>
      {!tendModo && <Box sx={{ display: 'grid', flexShrink: 0, opacity: kpiCargando ? .5 : 1, transition: 'opacity .2s', gridTemplateColumns: { xs: 'repeat(2, 1fr)', md: 'repeat(7, 1fr)' }, gap: 1.5 }}>
        <Card variant="outlined" sx={{ borderLeft: '6px solid #6e8a37', flexShrink: 0 }}>
          <Box sx={{ p: 1.25 }}>
            <Typography variant="caption" color="text.secondary">Alcance actual</Typography>
            <Typography variant="h6" sx={{ fontWeight: 700, lineHeight: 1.2 }}>{kpi ? (cambiosModo ? kpi.n_fin : kpi.n)?.toLocaleString() : '…'}</Typography>
            <Typography variant="caption" color="text.secondary" title="Combinación = un item en una tienda (cada fila de buffer que calcula el motor)">combinaciones (tienda × item) · buffer prom. {cambiosModo ? kpi?.pct_fin : kpi?.pct_prom ?? '–'}%{!cambiosModo && kpi?.inventario != null && <> · inventario {Math.round(kpi.inventario).toLocaleString()} u.</>}</Typography>
          </Box>
        </Card>
        {ZONAS.map(z => {
          const n = kpi?.[KEY[z] + (cambiosModo ? '_fin' : '')] ?? 0, activo = f.zonas.includes(z)
          const n0 = kpi?.[KEY[z] + '_ini'] ?? 0
          return (
            <Tooltip key={z} title={AYUDA[ETQ[z]]} placement="top"><Card variant="outlined" sx={{ borderLeft: `6px solid ${COLOR[z]}`, outline: activo ? `2px solid ${COLOR[z]}` : 'none' }}>
              <CardActionArea sx={{ p: 1.25 }} onClick={() => setF(x => ({ ...x, zonas: activo ? x.zonas.filter(y => y !== z) : [...x.zonas, z] }))}>
                <Typography variant="caption" color="text.secondary">{ETQ[z]}</Typography>
                <Typography variant="h6" sx={{ fontWeight: 700, lineHeight: 1.2 }}>{n.toLocaleString()}</Typography>
                <Typography variant="caption" color="text.secondary">{((n / (z === 'NO_APLICA' ? total : Math.max(total - (kpi?.[cambiosModo ? 'no_aplica_fin' : 'no_aplica'] ?? 0), 1))) * 100).toFixed(1)}% {z === 'NO_APLICA' ? 'del alcance' : 'de las con buffer'}
                  {cambiosModo && <> · {delta(n0, n, z === 'VERDE' ? 'baja' : z === 'AMARILLA' || z === 'NO_APLICA' ? null : 'sube')}</>}</Typography>
              </CardActionArea>
            </Card></Tooltip>)
        })}
        <Tooltip title={AYUDA['Agotado']} placement="top"><Card variant="outlined" sx={{ borderLeft: '6px solid #000' }}>
          <Box sx={{ p: 1.25 }}>
            <Typography variant="caption" color="text.secondary">Agotado (inv. 0)</Typography>
            <Typography variant="h6" sx={{ fontWeight: 700, lineHeight: 1.2 }}>{cambiosModo || kpi?.agotado == null ? '—' : kpi.agotado.toLocaleString()}</Typography>
            <Typography variant="caption" color="text.secondary">{cambiosModo || kpi?.agotado == null ? 'foto del día (no aplica a cambios)' : `${((kpi.agotado / Math.max(kpi.n - (kpi.no_aplica ?? 0), 1)) * 100).toFixed(1)}% de las con buffer`}</Typography>
          </Box>
        </Card></Tooltip>
      </Box>}

      {/* Filtros */}
      <Paper variant="outlined" sx={{ flexShrink: 0, p: 1.25, display: 'flex', flexWrap: 'wrap', gap: 1, alignItems: 'center' }}>
        <Autocomplete multiple size="small" limitTags={2} sx={{ minWidth: 240, flex: '2 1 240px' }} options={tiendasDeEmpresa(opc.tiendas, f.empresa).map((t: any) => t.bodega_id)} value={f.bodegas}
          getOptionLabel={(o: string) => (nombreTienda(o) ? `${o} · ${nombreTienda(o)}` : o) + (claseTienda(o) ? ` [${claseTienda(o)}]` : '')}
          onChange={(_, v) => setF(x => ({ ...x, bodegas: v }))} renderInput={p => <TextField {...p} label="Tienda" />} />
        <Autocomplete multiple size="small" limitTags={3} sx={{ minWidth: 150, flex: '0 1 170px' }} options={['A', 'B', 'C']} value={clases}
          getOptionLabel={(o: string) => `Clase ${o}`} onChange={(_, v) => elegirClases(v)}
          renderInput={p => <TextField {...p} label="Clase de tienda" />} />
        <Autocomplete multiple size="small" limitTags={2} sx={{ minWidth: 240, flex: '2 1 240px' }} options={opc.laboratorios.map((l: any) => l.codigo)} value={f.labs}
          getOptionLabel={(o: string) => { const l = opc.laboratorios.find((x: any) => x.codigo === o); return l?.nombre ? `${o} · ${l.nombre}` : o }}
          onChange={(_, v) => setF(x => ({ ...x, labs: v }))} renderInput={p => <TextField {...p} label="Laboratorio" />} />
        {opc.criterios?.length > 0 && <>
          <TextField select size="small" label="Criterio de items" value={f.plan} onChange={e => setF(x => ({ ...x, plan: e.target.value, crit: [] }))} sx={{ minWidth: 190, flex: '1 1 190px' }}
            slotProps={{ select: { displayEmpty: true }, inputLabel: { shrink: true } }}>
            <MenuItem value="">(elige un criterio)</MenuItem>
            {opc.criterios.map((p: any) => <MenuItem key={p.plan_id} value={p.plan_id}>{p.nombre}</MenuItem>)}
          </TextField>
          {f.plan && <Autocomplete multiple size="small" limitTags={2} sx={{ minWidth: 220, flex: '2 1 220px' }}
            options={(opc.criterios.find((p: any) => p.plan_id === f.plan)?.valores ?? []).map((v: any) => v.id)} value={f.crit}
            getOptionLabel={(o: string) => critNombre(f.plan, o)} onChange={(_, v) => setF(x => ({ ...x, crit: v }))}
            renderInput={p => <TextField {...p} label="Valores" />} />}
        </>}
        <ItemBuscador valor={qTxt} onChange={setQTxt} sx={{ minWidth: 200, flex: '1 1 200px' }} />
        <TextField select size="small" label="DIA" value={f.dia} onChange={e => setF(x => ({ ...x, dia: e.target.value }))} sx={{ width: 100 }}
          slotProps={{ select: { native: true }, inputLabel: { shrink: true } }}>
          <option value="">Todos</option>{opc.dias.map((d: number) => <option key={d} value={d}>{d}</option>)}
        </TextField>
        {hayFiltros && <Button size="small" onClick={() => { setF(VACIO); setQTxt(''); setClases([]) }}>Toda la empresa</Button>}
      </Paper>

      {(cambiosModo || tendModo || mapaModo) && (
        <Paper variant="outlined" sx={{ flexShrink: 0, p: 1.25, display: 'flex', flexWrap: 'wrap', gap: 1, alignItems: 'center' }}>
          <Typography sx={{ fontWeight: 700 }}>Periodo</Typography>
          <TextField size="small" type="date" label="Desde" value={desde} onChange={e => e.target.value && setDesde(e.target.value)} slotProps={{ inputLabel: { shrink: true } }} />
          <TextField size="small" type="date" label="Hasta" value={hasta} onChange={e => e.target.value && setHasta(e.target.value)} slotProps={{ inputLabel: { shrink: true } }} />
          {(tendModo ? [['30 días', 30], ['90 días', 90], ['6 meses', 180], ['12 meses', 365]] : mapaModo ? [['15 días', 15], ['30 días', 30], ['90 días', 90], ['6 meses', 180]] : [['Ayer', 1], ['7 días', 7], ['30 días', 30], ['90 días', 90]]).map(([l, d]) =>
            <Button key={l as string} size="small" variant="outlined" onClick={() => { setDesde(hace(d as number)); setHasta(hoy()) }}>{l}</Button>)}
          {mapaModo && <>
            <TextField select size="small" label="Una columna cada" value={paso} onChange={e => setPaso(Number(e.target.value))} sx={{ width: 150 }}>
              {[[1, 'día'], [2, '2 días'], [5, '5 días'], [7, 'semana'], [15, '15 días']].map(([v, l]) => <MenuItem key={v} value={v}>{l}</MenuItem>)}</TextField>
            <TextField select size="small" label="Número en la celda" value={metrica} onChange={e => setMetrica(e.target.value)} sx={{ width: 180 }}>
              {METRICAS_MAPA.map(m => <MenuItem key={m.k} value={m.k}>{m.label}</MenuItem>)}</TextField>
            <TextField select size="small" label="Orden" value={orden} onChange={e => setOrden(e.target.value)} sx={{ width: 150 }}>
              <MenuItem value="critico">Más críticos</MenuItem><MenuItem value="item">Por item</MenuItem><MenuItem value="tienda">Por tienda</MenuItem></TextField>
            <Tooltip title="Esconde las combinaciones sin inventario en la última fecha del mapa y con ADU en 0 en la última corrida del motor">
              <FormControlLabel sx={{ m: 0 }} control={<Checkbox size="small" checked={ignorarVacios} onChange={e => setIgnorarVacios(e.target.checked)} />} label="Ignorar sin ADU ni inventario" />
            </Tooltip>
          </>}
          <Box sx={{ flex: 1 }} />
          {cambiosModo && periodo && <Typography variant="caption" color="text.secondary">Comparando la corrida del {periodo.desde} contra la del {periodo.hasta}
            {periodo.desde === periodo.hasta ? ' (solo hay una corrida guardada en ese rango)' : ''}</Typography>}
        </Paper>)}
      </Plegable>
      {cambiosModo && matriz.length > 0 && (
        <Paper variant="outlined" sx={{ flexShrink: 0, p: 1.25, overflow: 'auto' }}>
          <Typography variant="caption" color="text.secondary">Movimientos entre zonas (filas = antes, columnas = ahora)</Typography>
          <Box component="table" sx={{ borderCollapse: 'collapse', mt: .5, '& td, & th': { border: '1px solid #e0e0e0', px: 1.5, py: .4, textAlign: 'right', fontSize: 13 } }}>
            <thead><tr><th></th>{ZONAS.map(z => <th key={z} style={{ color: COLOR[z] }}>{z}</th>)}</tr></thead>
            <tbody>{ZONAS.map(a => (
              <tr key={a}><th style={{ color: COLOR[a], textAlign: 'left' }}>{a}</th>
                {ZONAS.map(b => { const n = matriz.find(m => m.de === a && m.a === b)?.n ?? 0
                  return <td key={b} style={{ background: a === b ? '#f5f5f5' : n ? 'rgba(110,138,55,.12)' : undefined, fontWeight: a !== b && n ? 700 : 400 }}>{n ? n.toLocaleString() : '·'}</td> })}
              </tr>))}</tbody>
          </Box>
        </Paper>)}

      {/* Zoom: nivel de agrupación + migas de pan para alejarse */}
      {tendModo && (
        <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1, alignItems: 'center' }}>
          <Box sx={{ flex: 1 }} />
          
          {f.bodegas.map(v => <Chip key={'b' + v} size="small" color="primary" label={`Tienda ${v}`} onDelete={() => quitar('bodegas', v)} />)}
          {f.labs.map(v => <Chip key={'l' + v} size="small" color="primary" label={`Lab ${v}`} onDelete={() => quitar('labs', v)} />)}
          {f.crit.map(v => <Chip key={'c' + v} size="small" color="primary" label={`${planNombre(f.plan)}: ${critNombre(f.plan, v)}`} onDelete={() => quitar('crit', v)} />)}
          {f.q && <Chip size="small" color="primary" label={`Item “${f.q}”`} onDelete={() => quitar('q')} />}
        </Box>)}
      {tendModo && (
        <Paper variant="outlined" sx={{ p: 1.5, flexShrink: 0, opacity: cargando ? .5 : 1, transition: 'opacity .2s', pointerEvents: cargando ? 'none' : 'auto' }}>
          <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>Semáforo en el tiempo (% de combinaciones con buffer por zona){serie.length ? ` · ${(serie[serie.length - 1].n - (serie[serie.length - 1].no_aplica ?? 0)).toLocaleString()} con buffer de ${serie[serie.length - 1].n.toLocaleString()}` : ''}</Typography>
          <Typography variant="caption" color="text.secondary">Cada día es la foto de la corrida del motor; la línea punteada es el % agotado (combinaciones con buffer e inventario 0), un indicador paralelo al semáforo: roja es riesgo de agotarse, agotado es estar en cero. Las «No aplica» (sin ventas y sin stock) no cuentan. Necesitas al menos 2 días de historia para ver la curva.</Typography>
          <ZonaShare serie={serie} />
          <Typography variant="subtitle2" sx={{ fontWeight: 700, mt: 2 }}>Buffer en el tiempo (unidades)</Typography>
          <Typography variant="caption" color="text.secondary">Para la curva de un solo item en una sola tienda, elige esa tienda y escribe el código del item. Si no, las unidades de todo lo filtrado se suman.</Typography>
          <BufferTrend serie={serie} />
        </Paper>)}
      {!tendModo && <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1, alignItems: 'center' }}>
        {!mapaModo && <Tabs value={nivel} onChange={(_, v) => setNivel(v)} variant="scrollable" sx={{ minHeight: 36, '& .MuiTab-root': { minHeight: 36, textTransform: 'none' } }}>
          {NIVELES.map(n => <Tab key={n.k} value={n.k} label={<Tooltip title={AYUDA[n.label] ?? ''} placement="top"><span>{n.label}</span></Tooltip>} />)}
        </Tabs>}
        <Box sx={{ flex: 1 }} />
        
        {f.bodegas.map(v => <Chip key={'b' + v} size="small" color="primary" label={`Tienda ${v}`} onDelete={() => quitar('bodegas', v)} />)}
        {f.labs.map(v => <Chip key={'l' + v} size="small" color="primary" label={`Lab ${v}`} onDelete={() => quitar('labs', v)} />)}
        {f.crit.map(v => <Chip key={'c' + v} size="small" color="primary" label={`${planNombre(f.plan)}: ${critNombre(f.plan, v)}`} onDelete={() => quitar('crit', v)} />)}
        {f.zonas.map(v => <Chip key={'z' + v} size="small" sx={{ bgcolor: COLOR[v], color: '#fff' }} label={v} onDelete={() => quitar('zonas', v)} />)}
        {f.q && <Chip size="small" color="primary" label={`Item “${f.q}”`} onDelete={() => quitar('q')} />}
        {f.dia && <Chip size="small" color="primary" label={`DIA ${f.dia}`} onDelete={() => quitar('dia')} />}
      </Box>}
      {cambiosModo && !tendModo && nivel === 'detalle' && (
        <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
          {MOVS.map(m => <Chip key={m.k} size="small" label={m.label} color={mov === m.k ? 'primary' : 'default'} variant={mov === m.k ? 'filled' : 'outlined'} onClick={() => setMov(m.k)} />)}
        </Box>)}
      {err && <Typography color="error" variant="body2">{err}</Typography>}
      {mapaModo && <Typography variant="caption" color="text.secondary">
        {mapa.truncado ? `Mostrando ${mapa.filas.length.toLocaleString()} de ${mapa.total.toLocaleString()} combinaciones (según el orden); filtra para ver el resto o baja el Excel` : `${mapa.total.toLocaleString()} combinaciones`}
        {' · '}celda vacía = ese día no hay foto del motor · colores: rojo, amarillo, verde, exceso (azul) y no aplica (gris) según la zona de ese día · el filtro de zona aplica a la última fecha
      </Typography>}
      {!tendModo && !mapaModo && opc.ejecucion && <Typography variant="caption" color="text.secondary">
        Corte del motor: {String(opc.ejecucion.fecha_calculo).slice(0, 10)}
        {nivel !== 'detalle' ? ' · clic en una fila para acercarte' : det.truncado ? ` · mostrando ${det.filas.length.toLocaleString()} de ${det.total.toLocaleString()} (las más críticas); filtra para ver el resto` : ` · ${det.total.toLocaleString()} filas`}
      </Typography>}

      {mapaModo && <Box className="ag-theme-quartz" sx={{ flex: 1, minHeight: 320 }}>
        <Tabla textoCargando="Calculando…" vacio="Sin resultados con estos filtros" key={'mapa' + mapa.fechas.join()} rowData={mapa.filas} columnDefs={colsMapa} rowBuffer={20} cargando={cargando} defaultColDef={{ resizable: true, sortable: true }} />
      </Box>}
      {!tendModo && !mapaModo && <Box className="ag-theme-quartz" sx={{ flex: 1, minHeight: 320 }}>
        {nivel === 'detalle'
          ? <Tabla rowSelection={cambiosModo ? undefined : 'multiple'} suppressRowClickSelection onSelectionChanged={e => setSelDet(e.api.getSelectedRows())} memoria={'control_det' + (cambiosModo ? '_cambios' : '')} textoCargando="Calculando…" vacio="Sin resultados con estos filtros" key={'det' + cambiosModo} rowData={det.filas} columnDefs={ayudar(cambiosModo ? colsDetCambios : colsDet)} tooltipShowDelay={300} getRowStyle={(p: any) => p.data?.rit_dias != null ? { background: 'rgba(239,108,0,0.14)' } : undefined} rowBuffer={20} cargando={cargando} defaultColDef={{ resizable: true, sortable: true }} />
          : <Tabla textoCargando="Calculando…" vacio="Sin resultados con estos filtros" key={nivel + cambiosModo} rowData={grupos} columnDefs={ayudar(cambiosModo ? colsCambios : colsGrupo)} tooltipShowDelay={300} rowBuffer={20} cargando={cargando} defaultColDef={{ resizable: true, sortable: true }}
              {...(!cambiosModo && (nivel === 'laboratorio' || nivel === 'item') ? { rowSelection: 'multiple' as const, suppressRowClickSelection: true, onSelectionChanged: (e: any) => setSelGrp(e.api.getSelectedRows()) } : {})}
              onRowClicked={e => { if ((e.event?.target as HTMLElement | null)?.closest?.('.ag-selection-checkbox, .ag-header-select-all')) return; e.data && entrar(String(e.data.clave)) }} rowStyle={{ cursor: 'pointer' }} rowHeight={40} />}
      </Box>}
    </Box>)
}
