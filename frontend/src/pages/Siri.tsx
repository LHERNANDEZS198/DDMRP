import { useEffect, useMemo, useState } from 'react'
import { Link as RouterLink } from 'react-router-dom'
import { Alert, Autocomplete, Box, Button, Card, CardContent, CardHeader, Chip, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, IconButton, MenuItem, Paper, Stack, Switch, Tab, Tabs, TextField, Tooltip, Typography } from '@mui/material'
import type { ColDef } from 'ag-grid-community'
import Download from '@mui/icons-material/Download'
import PlayArrow from '@mui/icons-material/PlayArrow'
import Sync from '@mui/icons-material/Sync'
import ArrowBack from '@mui/icons-material/ArrowBack'
import HelpOutline from '@mui/icons-material/HelpOutline'
import Close from '@mui/icons-material/Close'
import { api, bajar, conProgreso } from '../api'
import Aviso from '../Aviso'
import Tabla from '../Tabla'
import MapaTiendas, { Linea, Punto } from '../MapaTiendas'
import { useYo } from '../Yo'
import { NOMBRE_EMPRESA } from '../Empresa'
import { BarraEmpresaReglas, useEmpresaReglas } from '../SelectorEmpresaReglas'
import { useDocumentTitle } from '../hooks'
import { SkuPicker } from '../reportes/comun'
import { confirmar, esc } from '../alertas'

/** SIRI — redistribución de sobrestock entre tiendas. A demanda: lee la última corrida del motor de la empresa y propone traslados
 *  tienda → tienda (y lo que nadie puede recibir, al CEDI o «sin destino»). No toca la matriz de despacho. Salida: Excel. */

const cop = (v: number | null | undefined) => '$' + Math.round(v ?? 0).toLocaleString('es-CO')
const und = (v: number | null | undefined) => Math.round(v ?? 0).toLocaleString('es-CO')
const TIPO: Record<string, { txt: string; color: string }> = {
  TIENDA_TIENDA: { txt: 'Tienda a tienda', color: '#2e7d32' }, CONSOLIDADO: { txt: 'Consolidado', color: '#66bb6a' },
  PRORRATEO: { txt: 'Prorrateo', color: '#8e24aa' }, CEDI: { txt: 'Retorno CEDI', color: '#ef6c00' }, SIN_DESTINO: { txt: 'Sin destino', color: '#c62828' },
}
const MOTIVO: Record<string, string> = { PROMOCION: 'Promoción', NUEVO_GRACIA: 'Nuevo (gracia)' }

type Regla = { grupo: string; clave: string; titulo: string; ayuda: string; opciones?: { valor: number; label: string }[]; valor: number | string | null; defecto: number | null; min?: number; max?: number; texto?: boolean; propio?: boolean }
type Tienda = { bodega_id: string; descripcion: string | null; ciudad: string | null; zona_comercial: string | null; lat: number | null; lng: number | null }

export default function Siri() {
  useDocumentTitle('SIRI · Redistribución de sobrestock')
  const { puede } = useYo(); const correrOk = puede('correr_siri')
  const er = useEmpresaReglas(); const emp = er.emp
  const [tab, setTab] = useState(0)
  const [msg, setMsg] = useState('')
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 1.5 }}>
      <Stack direction="row" sx={{ alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
        <Button component={RouterLink} to="/despacho" size="small" startIcon={<ArrowBack />} sx={{ textTransform: 'none' }}>Matriz de despacho</Button>
        <Typography variant="h6" sx={{ fontWeight: 700 }}>SIRI · Redistribución de sobrestock entre tiendas</Typography>
        <ComoFunciona />
      </Stack>
      <BarraEmpresaReglas {...er} />
      <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="scrollable" scrollButtons="auto">
        <Tab label="Resultado" /><Tab label="Reglas SIRI" /><Tab label="Coordenadas" /><Tab label="Tiendas excluidas" />
      </Tabs>
      {tab === 0 && <Resultado emp={emp} correrOk={correrOk} setMsg={setMsg} />}
      {tab === 1 && <Reglas emp={emp} editar={correrOk} setMsg={setMsg} />}
      {tab === 2 && <Coordenadas emp={emp} editar={correrOk} setMsg={setMsg} />}
      {tab === 3 && <Exclusiones emp={emp} editar={correrOk} setMsg={setMsg} />}
      <Aviso msg={msg} onClose={() => setMsg('')} />
    </Box>)
}

// ------------------------------------------------------------------------------------------------ ayuda
function ComoFunciona() {
  const [abierto, setAbierto] = useState(false)
  const [vista, setVista] = useState(0)
  const T = ({ children }: { children: React.ReactNode }) => <Typography sx={{ fontWeight: 700, mt: 1.5, mb: 0.5 }}>{children}</Typography>
  return (<>
    <Tooltip title="¿Cómo funciona y cómo se usa SIRI?"><IconButton size="small" color="primary" aria-label="Cómo funciona SIRI" onClick={() => setAbierto(true)}><HelpOutline /></IconButton></Tooltip>
    <Dialog open={abierto} onClose={() => setAbierto(false)} maxWidth="md" fullWidth scroll="paper">
      <DialogTitle sx={{ fontWeight: 700, pb: 0 }}>SIRI · ayuda</DialogTitle>
      <Tabs value={vista} onChange={(_, v) => setVista(v)} sx={{ px: 2 }}><Tab label="Cómo usarlo" /><Tab label="Cómo funciona" /></Tabs>
      <DialogContent dividers sx={{ '& li': { mb: 0.5 }, '& ol, & ul': { pl: 2.5, my: 0 }, fontSize: 14 }}>
        {vista === 0 ? <>
        <T>Antes de la primera corrida (una vez por empresa)</T>
        <Typography component="ol" variant="body2">
          <li><b>Coordenadas:</b> en la pestaña Coordenadas, pulsa <b>Sincronizar coordenadas de reloj</b>. Revisa el aviso naranja de tiendas sin coordenadas: elige la tienda en la tabla, haz clic en el mapa donde queda y <b>Guardar pin</b>. Una tienda sin coordenadas no envía ni recibe tienda a tienda.</li>
          <li><b>Reglas SIRI:</b> revisa el colchón (15 %), el valor mínimo de la ruta ($350.000), la venta mínima del destino y qué hacer con lo que sobra (retorno al CEDI o solo reportar). Rigen desde la próxima corrida.</li>
          <li><b>Tiendas excluidas:</b> confirma las que no deben participar (TC*, DM*, Melonn…). Puedes marcar que una tienda no envíe, no reciba o ambas.</li>
        </Typography>
        <T>Cada vez que quieras una propuesta</T>
        <Typography component="ol" variant="body2">
          <li>Verifica que el <b>motor</b> de la empresa haya corrido hoy: SIRI usa su última corrida buena (se ve arriba de «Nueva corrida»).</li>
          <li>En <b>Resultado › Nueva corrida</b>, si quieres acotar: solo ciertos laboratorios, referencias o zonas, o tiendas que esta vez no envían / no reciben. Sin filtros revisa toda la empresa.</li>
          <li>Pulsa <b>Correr SIRI</b> (tarda unos segundos; no se puede mientras corre el motor o el ETL).</li>
          <li>Lee los <b>avisos</b> (tiendas sin coordenadas, referencias sin costo, periodo de gracia inactivo) y los <b>indicadores</b>: cuánto se redistribuye entre tiendas frente a cuánto vuelve al CEDI o queda sin destino.</li>
          <li>Revisa el <b>mapa</b> y la tabla de <b>Rutas</b>; en el <b>Detalle por referencia</b> filtra por tipo y mira la columna «Por qué» de cada línea. En <b>Protegidos</b> ves lo que no se tocó por promoción o por ser nuevo.</li>
          <li>Descarga el <b>Excel consolidado</b> (para analizar y compartir) y la <b>Matriz por tienda (ZIP)</b>: un archivo por cada tienda que envía, con sus destinos en columnas y la hoja de guías.</li>
          <li>Si algo no cuadra, ajusta reglas, coordenadas o exclusiones y vuelve a correr: cada corrida queda guardada con sus parámetros y la puedes volver a abrir en «Corrida SIRI».</li>
        </Typography>
        <T>Descontinuados</T>
        <Typography variant="body2">Activa <b>Modo descontinuados</b>, elige los laboratorios o busca y agrega las referencias (también puedes pegar varios códigos), y corre. Las tiendas se vacían de esos productos y se reparten entre las que los venden, sin colchón y sin tope de distancia.</Typography>
        <Alert severity="info" sx={{ mt: 1.5, py: 0 }}>SIRI solo propone: no crea traslados en Siesa ni cambia la matriz de despacho. Los traslados se hacen con el Excel (más adelante irá por el BPM).</Alert>
        </> : <>
        <Typography variant="body2">SIRI toma el <b>sobrestock</b> de las tiendas y propone pasarlo a otras tiendas que sí lo venden; lo que nadie puede recibir se propone devolver al CEDI.
          Es <b>a demanda e independiente</b>: no toca la matriz de despacho, el motor ni Siesa. Por ahora la salida es un Excel.</Typography>
        <T>De dónde saca los datos</T>
        <Typography variant="body2">De la <b>última corrida buena del motor DDMRP</b> de la empresa (inventario, tránsito, TOG ajustado y ADU por tienda y referencia), más las ventas por mes,
          el costo, las promociones, la fecha de última entrada de Siesa (t400) y las coordenadas de cada tienda (sincronizadas desde reloj).</Typography>
        <T>Cómo calcula</T>
        <Typography component="ol" variant="body2">
          <li><b>Exceso:</b> lo que una tienda tiene por encima de su TOG. Se queda con un colchón (15 % del TOG por defecto) y el resto es lo que puede enviar, nunca más que su inventario físico.</li>
          <li><b>Protecciones:</b> no salen las referencias en <b>promoción</b> ni los <b>productos nuevos</b> en la tienda (entraron en los últimos 3 meses y la tienda no los vendía antes).</li>
          <li><b>Quién recibe:</b> tiendas activas que <b>venden</b> la referencia (mínimo 1 und/mes) y están por debajo de su tope: TOG ajustado + 15 % (nunca queda por encima; en «Reglas SIRI» se puede dejar que el ADU lo suba). Cuenta inventario + tránsito, para no mandarle a quien ya tiene producto en camino.</li>
          <li><b>Rutas:</b> una ruta tienda → tienda solo se abre si lo que lleva vale más de <b>$350.000</b>. Prioriza destinos locales (&lt; 35 km), luego regionales (hasta 180 km) y luego nacionales. Con la ruta abierta, le suma referencias pequeñas aunque solas no alcancen ese valor (consolidado).</li>
          <li><b>Lo que sobra:</b> se propone devolver al CEDI o se reporta como «sin destino», según la regla.</li>
        </Typography>
        <T>Modo descontinuados</T>
        <Typography variant="body2">Eliges laboratorios o referencias. La tienda se vacía sin colchón, se reparte entre las que más venden, se flexibiliza el valor mínimo de la ruta y no hay límite de distancia.</Typography>
        <T>Quedan fuera</T>
        <Typography variant="body2">CEDIs, tiendas inactivas, virtuales, sin coordenadas y las de «Tiendas excluidas» (TC*, DM*, Melonn y las que agregues).</Typography>
        <T>Lo que entrega</T>
        <Typography component="ul" variant="body2">
          <li>Indicadores en pesos (gestionado, redistribuido, retorno al CEDI, sin destino, blindado) y el mapa de rutas con su detalle.</li>
          <li><b>Excel consolidado</b>: rutas, traslados, protegidos y tablas por tienda y por zona.</li>
          <li><b>ZIP</b> con la matriz de sobre stock de cada tienda que envía.</li>
        </Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mt: 1.5 }}>Los valores (15 %, $350.000, 35/180 km, 3 meses…) son los de por defecto: cada empresa los cambia en la pestaña <b>Reglas SIRI</b>.</Typography>
        </>}
      </DialogContent>
      <DialogActions><Button onClick={() => setAbierto(false)}>Entendido</Button></DialogActions>
    </Dialog>
  </>)
}

// ------------------------------------------------------------------------------------------------ resultado
function Kpi({ titulo, valor, detalle, color }: { titulo: string; valor: string; detalle?: string; color?: string }) {
  return (
    <Paper variant="outlined" sx={{ p: 1.25, minWidth: 0 }}>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', lineHeight: 1.2 }}>{titulo}</Typography>
      <Typography sx={{ fontWeight: 700, fontSize: 20, color, fontVariantNumeric: 'tabular-nums' }}>{valor}</Typography>
      {detalle && <Typography variant="caption" color="text.secondary">{detalle}</Typography>}
    </Paper>)
}

function Resultado({ emp, correrOk, setMsg }: { emp: string; correrOk: boolean; setMsg: (s: string) => void }) {
  const [op, setOp] = useState<any>(null)
  const [corridas, setCorridas] = useState<any[]>([])
  const [cid, setCid] = useState<number | null>(null)
  const [det, setDet] = useState<any>(null)
  const [tras, setTras] = useState<any[] | null>(null)
  const [prot, setProt] = useState<any[] | null>(null)
  const [tipo, setTipo] = useState<string>('')
  const [tienda, setTienda] = useState<string>('')      // '' = todas; con una, todo el resultado se limita a lo que esa tienda envía o recibe
  const [corriendo, setCorriendo] = useState(false)
  // parametros de la corrida
  const [desc, setDesc] = useState(false)
  const [labs, setLabs] = useState<string[]>([])
  const [refs, setRefs] = useState<string[]>([])
  const [zonas, setZonas] = useState<string[]>([])
  const [exO, setExO] = useState<string[]>([])
  const [exD, setExD] = useState<string[]>([])

  const cargarLista = (elegir?: number) => api('/siri/corridas?empresa=' + emp).then((l: any[]) => {
    setCorridas(l); setCid(elegir ?? (l.find(x => x.estado === 'ok')?.id ?? null))
  }).catch(e => setMsg('Error: ' + e.message))
  useEffect(() => {
    setOp(null); setDet(null); setTras(null); setProt(null); setCid(null); setLabs([]); setZonas([]); setExO([]); setExD([])
    api('/siri/opciones?empresa=' + emp).then(setOp).catch(e => setMsg('Error: ' + e.message))
    cargarLista()
  }, [emp])
  useEffect(() => {
    setDet(null); setTras(null); setProt(null); setTienda('')
    if (!cid) return
    api('/siri/corridas/' + cid).then(setDet).catch(e => setMsg('Error: ' + e.message))
    api('/siri/corridas/' + cid + '/traslados').then(setTras).catch(e => setMsg('Error: ' + e.message))
    api('/siri/corridas/' + cid + '/protegidos').then(setProt).catch(e => setMsg('Error: ' + e.message))
  }, [cid])

  const correr = async () => {
    const lista = refs
    if (desc && !labs.length && !lista.length) { setMsg('En modo descontinuados elige los laboratorios o pega las referencias que se descontinúan.'); return }
    if (desc && !(await confirmar('Correr en modo descontinuados', `Las tiendas se vacían de ${labs.length ? 'los laboratorios ' + labs.join(', ') : ''}${labs.length && lista.length ? ' y de ' : ''}${lista.length ? lista.length + ' referencia(s)' : ''}: se reparte todo lo que pase del TOG entre las tiendas que lo venden, sin colchón en origen. Es solo una propuesta en Excel, no mueve nada.`, { si: 'Sí, correr' }))) return
    setCorriendo(true); setMsg('Corriendo SIRI…')
    try {
      const r = await conProgreso(setMsg, () => api('/siri/correr', { method: 'POST', body: JSON.stringify({
        empresa: emp, modo_descontinuados: desc, laboratorios: labs, referencias: lista, zonas, excluir_origen: exO, excluir_destino: exD }) }))
      setMsg(`SIRI listo: ${r.traslados} líneas de traslado, ${r.protegidos} protegidas, ${r.lineas} tienda-referencia evaluadas.`
        + (r.fechas_entrada && !r.fechas_entrada.ok ? ` OJO: periodo de gracia inactivo (${r.fechas_entrada.error}).` : ''))
      await cargarLista(r.corrida_id)
    } catch (e: any) { setMsg('Error: ' + e.message) } finally { setCorriendo(false) }
  }

  const k = det?.kpis ?? {}
  const tiendas: Tienda[] = op?.tiendas ?? []
  const codigos = tiendas.map(t => t.bodega_id)
  // etiquetas de los filtros: «codigo · descripcion» (el valor que se manda sigue siendo el codigo)
  const etq = useMemo(() => {
    const lab = new Map<string, string>((op?.laboratorios ?? []).map((l: any) => [l.codigo, l.nombre ? `${l.codigo} · ${l.nombre}` : l.codigo]))
    const zona = new Map<string, string>((op?.zonas ?? []).map((z: any) => [z.codigo, `${z.codigo} · ${z.nombre ?? ''} (${z.tiendas} tiendas)`]))
    const tienda = new Map<string, string>(tiendas.map(t => [t.bodega_id, `${t.bodega_id} · ${t.descripcion ?? ''}${t.ciudad ? ` (${t.ciudad})` : ''}`]))
    return { lab: (c: string) => lab.get(c) ?? c, zona: (c: string) => zona.get(c) ?? c, tienda: (c: string) => tienda.get(c) ?? c }
  }, [op, tiendas])
  const labCods: string[] = (op?.laboratorios ?? []).map((l: any) => l.codigo)
  const zonaCods: string[] = (op?.zonas ?? []).map((z: any) => z.codigo)
  const { puntos, lineas } = useMemo(() => {
    const mov = new Map<string, any>((det?.tiendas ?? []).map((t: any) => [t.bodega_id, t]))
    const maxV = Math.max(1, ...(det?.tiendas ?? []).map((t: any) => Math.max(t.sale, t.entra)))
    const puntos: Punto[] = tiendas.filter(t => t.lat != null && t.lng != null).map(t => {
      const m = mov.get(t.bodega_id); const sale = m?.sale ?? 0, entra = m?.entra ?? 0
      const color = sale > 0 ? '#d32f2f' : entra > 0 ? '#2e7d32' : '#9e9e9e'
      return { id: `${t.bodega_id} · ${t.descripcion ?? ''}`, lat: t.lat!, lng: t.lng!, color, radio: (t.bodega_id === tienda ? 4 : 0) + 4 + 10 * Math.sqrt(Math.max(sale, entra) / maxV),
        borde: t.bodega_id === tienda ? '#000' : undefined,
        popup: `<b>${esc(t.bodega_id)}</b> ${esc(t.descripcion ?? '')}<br>${esc(t.ciudad ?? '')}${sale ? `<br>Sale: <b>${cop(sale)}</b>` : ''}${entra ? `<br>Entra: <b>${cop(entra)}</b>` : ''}` }
    })
    const lineas: Linea[] = (det?.rutas ?? []).filter((r: any) => r.lat_o != null && r.lat_d != null && (!tienda || r.origen === tienda || r.destino === tienda)).map((r: any) => ({
      a: [r.lat_o, r.lng_o], b: [r.lat_d, r.lng_d], peso: r.valor, color: r.prorrateo ? '#8e24aa' : '#1565c0', punteada: r.prorrateo,
      popup: `<b>${esc(r.origen)} → ${esc(r.destino)}</b><br>${esc(r.ciudad_origen ?? '')} → ${esc(r.ciudad_destino ?? '')} · ${Math.round(r.km ?? 0)} km<br>${r.referencias} ref · ${und(r.unidades)} und · <b>${cop(r.valor)}</b>` }))
    const relacionadas = new Set<string>([tienda, ...(det?.rutas ?? []).filter((r: any) => r.origen === tienda || r.destino === tienda).flatMap((r: any) => [r.origen, r.destino])])
    return { puntos: tienda ? puntos.filter(p => relacionadas.has(p.id.split(' · ')[0])) : puntos, lineas }
  }, [det, tiendas, tienda])

  const colsRutas: ColDef[] = [
    { field: 'origen', headerName: 'Origen', width: 90, pinned: 'left' }, { field: 'nombre_origen', headerName: 'Nombre', width: 150 }, { field: 'ciudad_origen', headerName: 'Ciudad', width: 110 },
    { field: 'destino', headerName: 'Destino', width: 90 }, { field: 'nombre_destino', headerName: 'Nombre', width: 150 }, { field: 'ciudad_destino', headerName: 'Ciudad', width: 110 },
    { field: 'km', headerName: 'Km', type: 'numericColumn', width: 80, valueFormatter: p => p.value == null ? '—' : Math.round(p.value).toLocaleString('es-CO') },
    { field: 'referencias', headerName: 'Ref.', type: 'numericColumn', width: 75 }, { field: 'unidades', headerName: 'Unidades', type: 'numericColumn', width: 95, valueFormatter: p => und(p.value) },
    { field: 'valor', headerName: 'Valor', type: 'numericColumn', width: 120, valueFormatter: p => cop(p.value), sort: 'desc' },
    { field: 'prorrateo', headerName: 'Tipo', width: 110, valueFormatter: p => p.value ? 'Prorrateo' : 'Tienda a tienda' },
  ]
  const colsTras: ColDef[] = [
    { field: 'tipo', headerName: 'Tipo', width: 120, valueFormatter: p => TIPO[p.value]?.txt ?? p.value, cellStyle: p => ({ color: TIPO[p.value]?.color, fontWeight: 600 }) },
    { field: 'origen', headerName: 'Origen', width: 85, pinned: 'left' }, { field: 'destino', headerName: 'Destino', width: 85 },
    { field: 'producto_id', headerName: 'Referencia', width: 105 }, { field: 'descripcion', headerName: 'Descripción', width: 230 }, { field: 'laboratorio', headerName: 'Laboratorio', width: 130 },
    { field: 'adu_origen', headerName: 'ADU origen', type: 'numericColumn', width: 95, valueFormatter: p => (p.value ?? 0).toLocaleString('es-CO', { maximumFractionDigits: 1 }) },
    { field: 'tog_origen', headerName: 'TOG origen', type: 'numericColumn', width: 95, valueFormatter: p => und(p.value) },
    { field: 'inv_origen', headerName: 'Inv. origen', type: 'numericColumn', width: 95, valueFormatter: p => und(p.value) },
    { field: 'retenido_origen', headerName: 'Retenido', type: 'numericColumn', width: 90 }, { field: 'extraible_origen', headerName: 'Extraíble', type: 'numericColumn', width: 90 },
    { field: 'inv_destino', headerName: 'Inv. destino', type: 'numericColumn', width: 100, valueFormatter: p => p.value == null ? '' : und(p.value) },
    { field: 'tope_destino', headerName: 'Tope destino', type: 'numericColumn', width: 100 },
    { field: 'venta_mes_destino', headerName: 'Venta/mes dest.', type: 'numericColumn', width: 115, valueFormatter: p => p.value == null ? '' : p.value.toLocaleString('es-CO', { maximumFractionDigits: 1 }) },
    { field: 'unidades', headerName: 'Unidades', type: 'numericColumn', width: 95, cellStyle: { fontWeight: 700 } },
    { field: 'valor', headerName: 'Valor', type: 'numericColumn', width: 115, valueFormatter: p => cop(p.value) },
    { field: 'distancia_km', headerName: 'Km', type: 'numericColumn', width: 75, valueFormatter: p => p.value == null ? '' : Math.round(p.value).toLocaleString('es-CO') },
    { field: 'regla', headerName: 'Por qué', width: 320, tooltipField: 'regla' },
  ]
  const colsProt: ColDef[] = [
    { field: 'motivo', headerName: 'Motivo', width: 130, valueFormatter: p => MOTIVO[p.value] ?? p.value }, { field: 'bodega_id', headerName: 'Tienda', width: 85 },
    { field: 'nombre_tienda', headerName: 'Nombre', width: 150 }, { field: 'producto_id', headerName: 'Referencia', width: 105 }, { field: 'descripcion', headerName: 'Descripción', width: 230 },
    { field: 'unidades', headerName: 'Unidades protegidas', type: 'numericColumn', width: 140 }, { field: 'inventario', headerName: 'Inventario', type: 'numericColumn', width: 100, valueFormatter: p => und(p.value) },
    { field: 'tog', headerName: 'TOG', type: 'numericColumn', width: 80, valueFormatter: p => und(p.value) },
    { field: 'meses_antiguedad', headerName: 'Meses desde la entrada', type: 'numericColumn', width: 160, valueFormatter: p => p.value == null ? '' : p.value.toLocaleString('es-CO', { maximumFractionDigits: 1 }) },
    { field: 'valor', headerName: 'Valor', type: 'numericColumn', width: 115, valueFormatter: p => cop(p.value) },
  ]
  const trasT = useMemo(() => (tras ?? []).filter(t => !tienda || t.origen === tienda || t.destino === tienda), [tras, tienda])
  const vistaTras = useMemo(() => trasT.filter(t => !tipo || t.tipo === tipo), [trasT, tipo])
  const conteo = useMemo(() => { const m: Record<string, number> = {}; trasT.forEach(t => { m[t.tipo] = (m[t.tipo] ?? 0) + 1 }); return m }, [trasT])
  const rutasT = useMemo(() => (det?.rutas ?? []).filter((r: any) => !tienda || r.origen === tienda || r.destino === tienda), [det, tienda])
  const protT = useMemo(() => (prot ?? []).filter(p => !tienda || p.bodega_id === tienda), [prot, tienda])
  // resumen de la tienda elegida
  const resT = useMemo(() => {
    if (!tienda) return null
    const r = { sale: 0, uSale: 0, entra: 0, uEntra: 0, cedi: 0, sin: 0, refs: new Set<string>(), destinos: new Set<string>(), origenes: new Set<string>() }
    for (const t of trasT) {
      if (t.origen === tienda) {
        r.refs.add(t.producto_id)
        if (t.tipo === 'CEDI') r.cedi += t.valor ?? 0
        else if (t.tipo === 'SIN_DESTINO') r.sin += t.valor ?? 0
        else { r.sale += t.valor ?? 0; r.uSale += t.unidades; r.destinos.add(t.destino) }
      } else if (t.destino === tienda) { r.entra += t.valor ?? 0; r.uEntra += t.unidades; r.origenes.add(t.origen) }
    }
    return { ...r, prot: protT.reduce((a, p) => a + (p.valor ?? 0), 0), envia: trasT.some(t => t.origen === tienda) }
  }, [tienda, trasT, protT])
  // tiendas con algo en la corrida (envian, reciben o tienen protegidos), de mayor a menor valor que sale
  const opcTiendas = useMemo(() => {
    const m = new Map<string, number>((det?.tiendas ?? []).map((t: any) => [t.bodega_id, t.sale]))
    ;(prot ?? []).forEach(p => { if (!m.has(p.bodega_id)) m.set(p.bodega_id, 0) })
    return [...m.entries()].sort((a, b) => b[1] - a[1]).map(([b]) => b)
  }, [det, prot])
  const salePor = useMemo(() => new Map<string, any>((det?.tiendas ?? []).map((t: any) => [t.bodega_id, t])), [det])
  const fe = det?.parametros?.fechas_entrada

  return (
    <Stack spacing={1.5}>
      <Paper variant="outlined" sx={{ p: 1.5, display: 'grid', gap: 1.25 }}>
        <Stack direction="row" sx={{ gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
          <Typography sx={{ fontWeight: 700 }}>Nueva corrida</Typography>
          <Typography variant="body2" color="text.secondary">
            {op?.ejecucion ? `Usa la corrida ${op.ejecucion.id} del motor (${op.ejecucion.fecha_calculo}) de ${NOMBRE_EMPRESA[emp] ?? emp}: inventario, tránsito, TOG ajustado y ADU.` : 'Sin corrida buena del motor para esta empresa.'}
          </Typography>
        </Stack>
        <Stack direction="row" sx={{ gap: 1, flexWrap: 'wrap', alignItems: 'center' }}>
          <FormControlLabel control={<Switch checked={desc} onChange={e => setDesc(e.target.checked)} color="secondary" />} label="Modo descontinuados" />
          <Autocomplete multiple size="small" options={labCods} getOptionLabel={etq.lab} value={labs} onChange={(_, v) => setLabs(v)} sx={{ minWidth: 240, flex: 1 }}
            renderInput={p => <TextField {...p} label={desc ? 'Laboratorios descontinuados' : 'Solo estos laboratorios'} />} />
          <SkuPicker label={desc ? 'Referencias descontinuadas' : 'Solo estas referencias'} ruta="/siri/items" empresaFija={emp} valor={refs} onChange={setRefs} sx={{ minWidth: 240, flex: 1 }} />
        </Stack>
        <Stack direction="row" sx={{ gap: 1, flexWrap: 'wrap', alignItems: 'center' }}>
          <Autocomplete multiple size="small" options={zonaCods} getOptionLabel={etq.zona} value={zonas} onChange={(_, v) => setZonas(v)} sx={{ minWidth: 200, flex: 1 }}
            renderInput={p => <TextField {...p} label="Solo estas zonas" />} />
          <Autocomplete multiple size="small" options={codigos} getOptionLabel={etq.tienda} value={exO} onChange={(_, v) => setExO(v)} sx={{ minWidth: 200, flex: 1 }}
            renderInput={p => <TextField {...p} label="No envían (esta corrida)" />} />
          <Autocomplete multiple size="small" options={codigos} getOptionLabel={etq.tienda} value={exD} onChange={(_, v) => setExD(v)} sx={{ minWidth: 200, flex: 1 }}
            renderInput={p => <TextField {...p} label="No reciben (esta corrida)" />} />
          <Button variant="contained" startIcon={<PlayArrow />} disabled={!correrOk || corriendo || !op?.ejecucion} onClick={correr}>Correr SIRI</Button>
        </Stack>
        {!correrOk && <Typography variant="caption" color="text.secondary">Tu perfil puede ver las corridas pero no correr SIRI (permiso «Correr SIRI»).</Typography>}
      </Paper>

      <Stack direction="row" sx={{ gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
        <TextField select size="small" label="Corrida SIRI" value={cid ?? ''} onChange={e => setCid(Number(e.target.value) || null)} sx={{ minWidth: 380 }}>
          {corridas.map(c => <MenuItem key={c.id} value={c.id} disabled={c.estado !== 'ok'}>
            #{c.id} · {new Date(c.inicio).toLocaleString('es-CO', { dateStyle: 'short', timeStyle: 'short' })} · {c.usuario ?? ''}{c.modo_descontinuados ? ' · descontinuados' : ''}{c.estado !== 'ok' ? ` · ${c.estado}` : ` · ${cop(c.redistribuido)} a tiendas`}
          </MenuItem>)}
        </TextField>
        <Box sx={{ flex: 1 }} />
        <Button size="small" variant="outlined" startIcon={<Download />} disabled={!cid}
          onClick={() => bajar(`/siri/corridas/${cid}/excel`, `SIRI_${emp}_${cid}.xlsx`).catch(e => setMsg('Error: ' + e.message))}>Excel consolidado</Button>
        <Button size="small" variant="outlined" startIcon={<Download />} disabled={!cid}
          onClick={() => bajar(`/siri/corridas/${cid}/matrices`, `SIRI_matrices_${emp}_${cid}.zip`).catch(e => setMsg('Error: ' + e.message))}>Matriz por tienda (ZIP)</Button>
      </Stack>

      {!cid && <Alert severity="info">Aún no hay corridas SIRI de {NOMBRE_EMPRESA[emp] ?? emp}. Revisa las reglas y las coordenadas, y corre la primera.</Alert>}
      {det && <>
        {k.modo_descontinuados && <Alert severity="info" sx={{ py: 0 }}>Corrida en modo descontinuados: sin colchón en origen y valor mínimo de ruta {cop(k.umbral_flete_efectivo_cop)}.</Alert>}
        {fe && !fe.ok && <Alert severity="warning" sx={{ py: 0 }}>Periodo de gracia de productos nuevos inactivo en esta corrida: {fe.error}.</Alert>}
        {k.tiendas_sin_coordenadas > 0 && <Alert severity="warning" sx={{ py: 0 }}>{k.tiendas_sin_coordenadas} tienda(s) sin coordenadas: no abren rutas (ni envían ni reciben tienda a tienda). Corrígelas en la pestaña Coordenadas.</Alert>}
        {k.skus_sin_costo_con_exceso > 0 && <Alert severity="warning" sx={{ py: 0 }}>{k.skus_sin_costo_con_exceso} referencia(s) con exceso y sin costo: valen $0 para el flete y casi nunca abren una ruta solas.</Alert>}
        <Paper variant="outlined" sx={{ p: 1.25, display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap', bgcolor: tienda ? '#f3f7ea' : undefined }}>
          <Autocomplete size="small" options={opcTiendas} value={tienda || null} onChange={(_, v) => { setTienda(v ?? ''); setTipo('') }} sx={{ minWidth: 380 }}
            getOptionLabel={b => { const t = salePor.get(b); return `${etq.tienda(b)}${t?.sale ? ` — sale ${cop(t.sale)}` : t?.entra ? ` — recibe ${cop(t.entra)}` : ''}` }}
            renderInput={p => <TextField {...p} label="Ver una tienda" placeholder="Todas las tiendas" />} />
          {resT && <>
            <Chip size="small" color="error" variant="outlined" label={`Envía a tiendas ${cop(resT.sale)} · ${und(resT.uSale)} und · ${resT.destinos.size} destino(s)`} />
            {resT.cedi > 0 && <Chip size="small" color="warning" variant="outlined" label={`Al CEDI ${cop(resT.cedi)}`} />}
            {resT.sin > 0 && <Chip size="small" variant="outlined" label={`Sin destino ${cop(resT.sin)}`} />}
            {resT.entra > 0 && <Chip size="small" color="success" variant="outlined" label={`Recibe ${cop(resT.entra)} · ${und(resT.uEntra)} und de ${resT.origenes.size} tienda(s)`} />}
            {resT.prot > 0 && <Chip size="small" variant="outlined" label={`Blindado ${cop(resT.prot)}`} />}
            <Box sx={{ flex: 1 }} />
            <Tooltip title={resT.envia ? 'Matriz de sobre stock de esta tienda: sus referencias, a qué tienda va cada una (o al CEDI) y la hoja de guías' : 'Esta tienda no envía nada en esta corrida'}>
              <span><Button size="small" variant="contained" startIcon={<Download />} disabled={!resT.envia}
                onClick={() => bajar(`/siri/corridas/${cid}/matriz/${encodeURIComponent(tienda)}`, `Sobre_Stock_${tienda}_SIRI${cid}.xlsx`).catch(e => setMsg('Error: ' + e.message))}>Excel de {tienda}</Button></span>
            </Tooltip>
          </>}
          {!tienda && <Typography variant="caption" color="text.secondary">Elige una tienda para ver solo lo que envía y recibe, y descargar su Excel para una solicitud puntual.</Typography>}
        </Paper>
        {tienda && <Typography variant="caption" color="text.secondary">Los indicadores de abajo son de toda la corrida; el mapa y las tablas, solo de {tienda}.</Typography>}
        <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(180px, 1fr))', gap: 1 }}>
          <Kpi titulo="Sobrestock bruto (sobre TOG)" valor={cop(k.costo_bruto_sobrestock_cop)} detalle={`${und(k.unidades_brutas_sobrestock)} und`} />
          <Kpi titulo="Gestionado (extraíble)" valor={cop(k.total_costo_gestionado_cop)} detalle={`${und(k.total_unidades_gestionadas)} und · colchón ${cop(k.costo_retenido_origen_cop)}`} />
          <Kpi titulo="Redistribuido a tiendas" valor={cop((k.costo_redistribuido_tiendas_cop ?? 0) + (k.costo_prorrateo_descontinuados_cop ?? 0))} color="#2e7d32"
            detalle={`${(k.pct_recuperacion_tiendas ?? 0).toLocaleString('es-CO', { maximumFractionDigits: 1 })} % · ${und((k.unidades_redistribuidas_tiendas ?? 0) + (k.unidades_prorrateo_descontinuados ?? 0))} und`} />
          <Kpi titulo="Retorno al CEDI" valor={cop(k.costo_fallback_cedi_cop)} color="#ef6c00" detalle={`${(k.pct_fallback_cedi ?? 0).toLocaleString('es-CO', { maximumFractionDigits: 1 })} % · ${und(k.unidades_fallback_cedi)} und`} />
          <Kpi titulo="Sin destino" valor={cop(k.costo_sin_destino_cop)} color="#c62828" detalle={`${und(k.unidades_sin_destino)} und`} />
          <Kpi titulo="Blindado (promoción / gracia)" valor={cop((k.costo_protegido_promocion_cop ?? 0) + (k.costo_protegido_nuevos_gracia_cop ?? 0))}
            detalle={`${und(k.unidades_protegidas_promocion)} promo · ${und(k.unidades_protegidas_nuevos_gracia)} nuevos`} />
          <Kpi titulo="Rutas tienda → tienda" valor={und(k.rutas_tienda_a_tienda_aprobadas)} detalle={`${(k.distancia_promedio_km ?? 0).toLocaleString('es-CO', { maximumFractionDigits: 0 })} km promedio`} />
          <Kpi titulo="Tiendas" valor={`${und(k.tiendas_emisoras)} → ${und(k.tiendas_receptoras)}`} detalle={`envían → reciben · ${und(k.skus_intervenidos)} referencias`} />
        </Box>
        <Card variant="outlined">
          <CardHeader title="Mapa de rutas" subheader="Rojo: tiendas que envían · verde: reciben · gris: sin movimiento. El grosor de la línea es el valor de la ruta; punteada = prorrateo de descontinuados."
            slotProps={{ title: { variant: 'subtitle1', fontWeight: 700 }, subheader: { variant: 'caption' } }} sx={{ py: 1 }} />
          <CardContent sx={{ pt: 0 }}><MapaTiendas puntos={puntos} lineas={lineas} alto={480} /></CardContent>
        </Card>
        <Typography sx={{ fontWeight: 700 }}>Rutas ({rutasT.length}){tienda && ` de ${tienda}`}</Typography>
        <Box className="ag-theme-quartz" sx={{ height: 320 }}>
          <Tabla rowData={rutasT} columnDefs={colsRutas} memoria="siri_rutas" vacio="Ninguna ruta tienda → tienda superó el valor mínimo" />
        </Box>
        <Stack direction="row" sx={{ gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
          <Typography sx={{ fontWeight: 700 }}>Detalle por referencia</Typography>
          <Chip size="small" label={`Todos (${trasT.length})`} color={!tipo ? 'primary' : 'default'} onClick={() => setTipo('')} />
          {Object.entries(TIPO).filter(([t]) => conteo[t]).map(([t, v]) =>
            <Chip key={t} size="small" label={`${v.txt} (${conteo[t]})`} onClick={() => setTipo(t)} variant={tipo === t ? 'filled' : 'outlined'}
              sx={{ borderColor: v.color, ...(tipo === t ? { bgcolor: v.color, color: '#fff' } : { color: v.color }) }} />)}
        </Stack>
        <Box className="ag-theme-quartz" sx={{ height: 460 }}>
          <Tabla rowData={vistaTras} columnDefs={colsTras} memoria="siri_traslados" cargando={tras == null} tooltipShowDelay={300} />
        </Box>
        <Typography sx={{ fontWeight: 700 }}>Protegidos ({protT.length})</Typography>
        <Box className="ag-theme-quartz" sx={{ height: 300 }}>
          <Tabla rowData={protT} columnDefs={colsProt} memoria="siri_protegidos" cargando={prot == null} vacio="Nada quedó blindado en esta corrida" />
        </Box>
      </>}
    </Stack>)
}

// ------------------------------------------------------------------------------------------------ reglas
function Reglas({ emp, editar, setMsg }: { emp: string; editar: boolean; setMsg: (s: string) => void }) {
  const [reglas, setReglas] = useState<Regla[]>([])
  const cargar = () => api('/siri/reglas?empresa=' + emp).then(setReglas).catch(e => setMsg('Error: ' + e.message))
  useEffect(() => { setReglas([]); cargar() }, [emp])
  const guardar = async (r: Regla, v: number | string) => {
    try {
      await api('/siri/reglas/' + r.clave, { method: 'PUT', body: JSON.stringify(r.texto ? { texto: String(v), empresa: emp } : { valor: Number(v), empresa: emp }) })
      setMsg(`${r.titulo}: guardado. Rige desde la próxima corrida.`); cargar()
    } catch (e: any) { setMsg('Error: ' + e.message) }
  }
  const restablecer = async (r: Regla) => {
    try { await api(`/siri/reglas/${r.clave}?empresa=${emp}`, { method: 'DELETE' }); setMsg(`${r.titulo}: vuelve al valor por defecto.`); cargar() }
    catch (e: any) { setMsg('Error: ' + e.message) }
  }
  const grupos = [...new Set(reglas.map(r => r.grupo))]
  return (
    <Box sx={{ maxWidth: 900, display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 2 }}>
      <Typography variant="body2" color="text.secondary">Reglas de SIRI de {NOMBRE_EMPRESA[emp] ?? emp}. Rigen desde la próxima corrida (las anteriores guardan las que usaron).{!editar && ' Tu perfil solo puede verlas.'}</Typography>
      {grupos.map(g => (
        <Card key={g} variant="outlined">
          <CardHeader title={g} slotProps={{ title: { variant: 'subtitle1', fontWeight: 700 } }} sx={{ bgcolor: '#eef2e3', py: 1 }} />
          <CardContent sx={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 2 }}>
            {reglas.filter(r => r.grupo === g).map(r => (
              <Box key={r.clave} sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 300px' }, gap: 1, alignItems: 'center' }}>
                <Stack>
                  <Typography sx={{ fontWeight: 600 }}>{r.titulo}
                    {r.propio && <Chip size="small" color="warning" label="Cambiada" sx={{ ml: 1 }} onDelete={editar ? () => restablecer(r) : undefined} />}</Typography>
                  <Typography variant="caption" color="text.secondary">{r.ayuda}{r.defecto != null && !r.opciones && ` Por defecto: ${r.defecto.toLocaleString('es-CO')}.`}</Typography>
                </Stack>
                {r.opciones
                  ? <TextField select size="small" disabled={!editar} value={r.valor ?? ''} onChange={e => guardar(r, Number(e.target.value))}>
                      {r.opciones.map(o => <MenuItem key={o.valor} value={o.valor}>{o.label}</MenuItem>)}</TextField>
                  : <TextField size="small" disabled={!editar} type={r.texto ? 'text' : 'number'} defaultValue={r.valor ?? ''} key={`${r.clave}-${r.valor}`}
                      placeholder={r.texto ? 'CEDI del maestro' : undefined} slotProps={{ htmlInput: { step: 'any', min: r.min, max: r.max } }}
                      onBlur={e => { const v = e.target.value; if (String(r.valor ?? '') === v || (!r.texto && v === '')) return; guardar(r, r.texto ? v : Number(v)) }} />}
              </Box>))}
          </CardContent>
        </Card>))}
    </Box>)
}

// ------------------------------------------------------------------------------------------------ coordenadas
function Coordenadas({ emp, editar, setMsg }: { emp: string; editar: boolean; setMsg: (s: string) => void }) {
  const [filas, setFilas] = useState<any[] | null>(null)
  const [sel, setSel] = useState<any>(null)
  const [nueva, setNueva] = useState<[number, number] | null>(null)
  const [buscar, setBuscar] = useState('')
  const [estado, setEstado] = useState('todas')
  const cargar = () => api('/siri/coordenadas?empresa=' + emp).then(setFilas).catch(e => setMsg('Error: ' + e.message))
  useEffect(() => { setFilas(null); setSel(null); setNueva(null); cargar() }, [emp])
  const sincronizar = async () => {
    try {
      const r = await api('/siri/coordenadas/sincronizar', { method: 'POST' })
      setMsg(`Reloj: ${r.tiendas_reloj} tiendas leídas, ${r.actualizadas} cruzadas con la bitácora (${r.con_coordenada} con coordenada). ${r.sin_cruce} de la bitácora no están en TIENDAS. Las coordenadas fijadas a mano no se tocan.`)
      cargar()
    } catch (e: any) { setMsg('Error: ' + e.message) }
  }
  const guardar = async (lat: number | null, lng: number | null) => {
    if (!sel) return
    try {
      await api('/siri/coordenadas/' + encodeURIComponent(sel.bodega_id), { method: 'PUT', body: JSON.stringify({ empresa: emp, lat, lng }) })
      setMsg(lat == null ? `${sel.bodega_id}: vuelve a tomar la coordenada de reloj en la próxima sincronización.` : `${sel.bodega_id}: coordenada fijada a mano (la sincronización ya no la cambia).`)
      setNueva(null); cargar()
    } catch (e: any) { setMsg('Error: ' + e.message) }
  }
  // buscador (código, nombre, ciudad o zona; varias palabras deben aparecer todas) + filtro por estado; filtra tabla y mapa
  const vistas = useMemo(() => {
    const pal = buscar.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').split(/\s+/).filter(Boolean)
    return (filas ?? []).filter(f => {
      if (estado === 'sin' && !(f.lat == null && f.activa && !f.es_cedi)) return false
      if (estado === 'manual' && f.coord_origen !== 'manual') return false
      if (estado === 'reloj' && f.coord_origen !== 'reloj') return false
      if (estado === 'activas' && !f.activa) return false
      if (estado === 'inactivas' && f.activa) return false
      if (!pal.length) return true
      const h = `${f.bodega_id} ${f.descripcion ?? ''} ${f.ciudad ?? ''} ${f.zona_comercial ?? ''}`.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '')
      return pal.every(w => h.includes(w))
    })
  }, [filas, buscar, estado])
  const puntos: Punto[] = useMemo(() => {
    const p: Punto[] = vistas.filter(f => f.lat != null && f.lng != null).map(f => ({
      id: `${f.bodega_id} · ${f.descripcion ?? ''}`, lat: f.lat, lng: f.lng, radio: sel?.bodega_id === f.bodega_id ? 10 : 6,
      color: f.es_cedi ? '#1565c0' : !f.activa ? '#9e9e9e' : f.coord_origen === 'manual' ? '#ef6c00' : '#2e7d32', borde: sel?.bodega_id === f.bodega_id ? '#000' : undefined,
      popup: `<b>${esc(f.bodega_id)}</b> ${esc(f.descripcion ?? '')}<br>${esc(f.ciudad ?? '')} · ${esc(f.zona_comercial ?? '')}<br>${f.coord_origen === 'manual' ? 'Fijada a mano' : 'De reloj'}` }))
    if (nueva) p.push({ id: 'Nueva posición', lat: nueva[0], lng: nueva[1], color: '#000', radio: 8 })
    return p
  }, [vistas, sel, nueva])
  const sinCoord = (filas ?? []).filter(f => f.lat == null && f.activa && !f.es_cedi).length
  const cols: ColDef[] = [
    { field: 'bodega_id', headerName: 'Tienda', width: 90, pinned: 'left' }, { field: 'descripcion', headerName: 'Nombre', width: 170 },
    { field: 'ciudad', headerName: 'Ciudad', width: 120 }, { field: 'zona_comercial', headerName: 'Zona', width: 90 },
    { field: 'lat', headerName: 'Lat', width: 100, valueFormatter: p => p.value == null ? 'SIN' : p.value.toFixed(5), cellStyle: p => p.value == null ? { color: '#c62828', fontWeight: 700 } : null },
    { field: 'lng', headerName: 'Lng', width: 100, valueFormatter: p => p.value == null ? 'SIN' : p.value.toFixed(5) },
    { field: 'coord_origen', headerName: 'Origen', width: 90, valueFormatter: p => p.value === 'manual' ? 'Manual' : p.value === 'reloj' ? 'Reloj' : '—' },
    { field: 'activa', headerName: 'Activa', width: 80, valueFormatter: p => p.value ? 'Sí' : 'No' }, { field: 'es_virtual', headerName: 'Virtual', width: 80, valueFormatter: p => p.value ? 'Sí' : '' },
  ]
  return (
    <Stack spacing={1.5}>
      <Stack direction="row" sx={{ gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
        <Button variant="contained" startIcon={<Sync />} disabled={!editar} onClick={sincronizar}>Sincronizar coordenadas de reloj</Button>
        <Typography variant="body2" color="text.secondary">Trae de TIENDAS (admin_bodegas) la coordenada, ciudad, zona y si es virtual, por código Siesa. Lo fijado aquí a mano queda «Manual» y no se pisa.</Typography>
        {sinCoord > 0 && <Chip color="warning" label={`${sinCoord} tienda(s) activas sin coordenadas`} onClick={() => setEstado('sin')} />}
      </Stack>
      <Stack direction="row" sx={{ gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
        <TextField size="small" label="Buscar tienda" placeholder="código, nombre, ciudad o zona" value={buscar} onChange={e => setBuscar(e.target.value)} sx={{ minWidth: 260, flex: '0 1 340px' }}
          slotProps={{ input: { endAdornment: buscar ? <IconButton size="small" onClick={() => setBuscar('')}><Close fontSize="small" /></IconButton> : undefined } }} />
        <TextField select size="small" label="Mostrar" value={estado} onChange={e => setEstado(e.target.value)} sx={{ width: 210 }}>
          <MenuItem value="todas">Todas</MenuItem><MenuItem value="sin">Activas sin coordenadas</MenuItem><MenuItem value="manual">Fijadas a mano</MenuItem>
          <MenuItem value="reloj">De reloj</MenuItem><MenuItem value="activas">Solo activas</MenuItem><MenuItem value="inactivas">Solo inactivas</MenuItem>
        </TextField>
        <Typography variant="body2" color="text.secondary">{vistas.length} de {(filas ?? []).length} tiendas</Typography>
      </Stack>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: 'minmax(0, 1fr) minmax(0, 1fr)' }, gap: 1.5 }}>
        <Box className="ag-theme-quartz" sx={{ height: 520 }}>
          <Tabla rowData={vistas} cargando={filas == null} columnDefs={cols} memoria="siri_coord" rowSelection="single"
            onRowClicked={e => { setSel(e.data); setNueva(null) }} />
        </Box>
        <Stack spacing={1}>
          <Paper variant="outlined" sx={{ p: 1, display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap', minHeight: 48 }}>
            {!sel ? <Typography variant="body2" color="text.secondary">Elige una tienda en la tabla y haz clic en el mapa donde queda para fijar su pin.</Typography> : <>
              <Typography variant="body2" sx={{ fontWeight: 700 }}>{sel.bodega_id} · {sel.descripcion}</Typography>
              {nueva ? <Typography variant="body2">→ {nueva[0].toFixed(5)}, {nueva[1].toFixed(5)}</Typography> : <Typography variant="body2" color="text.secondary">clic en el mapa…</Typography>}
              <Box sx={{ flex: 1 }} />
              <Button size="small" variant="contained" disabled={!editar || !nueva} onClick={() => nueva && guardar(nueva[0], nueva[1])}>Guardar pin</Button>
              <Tooltip title="Quita la marca «Manual»: en la próxima sincronización toma la coordenada de reloj">
                <span><Button size="small" disabled={!editar || sel.coord_origen !== 'manual'} onClick={() => guardar(null, null)}>Volver a reloj</Button></span></Tooltip>
            </>}
          </Paper>
          <MapaTiendas puntos={puntos} alto={470} encuadrar={!nueva} onClick={editar && sel ? (la, ln) => setNueva([la, ln]) : undefined} />
          <Typography variant="caption" color="text.secondary">Verde: de reloj · naranja: fijada a mano · azul: CEDI · gris: inactiva.</Typography>
        </Stack>
      </Box>
    </Stack>)
}

// ------------------------------------------------------------------------------------------------ exclusiones
function Exclusiones({ emp, editar, setMsg }: { emp: string; editar: boolean; setMsg: (s: string) => void }) {
  const [filas, setFilas] = useState<any[]>([])
  const [b, setB] = useState(''); const [mot, setMot] = useState(''); const [o, setO] = useState(true); const [d, setD] = useState(true)
  const cargar = () => api('/siri/exclusiones?empresa=' + emp).then(setFilas).catch(e => setMsg('Error: ' + e.message))
  useEffect(() => { cargar() }, [emp])
  const guardar = async (x: { bodega_id: string; como_origen: boolean; como_destino: boolean; motivo: string | null }) => {
    try { await api('/siri/exclusiones', { method: 'PUT', body: JSON.stringify({ empresa: emp, ...x }) }); setB(''); setMot(''); cargar() }
    catch (e: any) { setMsg('Error: ' + e.message) }
  }
  const borrar = async (bod: string) => {
    if (!(await confirmar('Quitar la exclusión', `${bod} vuelve a participar en SIRI desde la próxima corrida.`, { si: 'Quitar' }))) return
    try { await api(`/siri/exclusiones?empresa=${emp}&bodega_id=${encodeURIComponent(bod)}`, { method: 'DELETE' }); cargar() } catch (e: any) { setMsg('Error: ' + e.message) }
  }
  return (
    <Stack spacing={1.5} sx={{ maxWidth: 900 }}>
      <Typography variant="body2" color="text.secondary">Tiendas que no participan en SIRI de {NOMBRE_EMPRESA[emp] ?? emp}: un código exacto o un prefijo terminado en * (TC* = todas las que empiezan por TC). Los CEDIs, las tiendas inactivas y (según la regla) las virtuales ya quedan fuera solos.</Typography>
      {editar && <Paper variant="outlined" sx={{ p: 1.5, display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
        <TextField size="small" label="Tienda o prefijo*" value={b} onChange={e => setB(e.target.value.toUpperCase())} sx={{ width: 160 }} />
        <TextField size="small" label="Motivo" value={mot} onChange={e => setMot(e.target.value)} sx={{ flex: 1, minWidth: 180 }} />
        <FormControlLabel control={<Switch checked={o} onChange={e => setO(e.target.checked)} />} label="No envía" />
        <FormControlLabel control={<Switch checked={d} onChange={e => setD(e.target.checked)} />} label="No recibe" />
        <Button variant="contained" disabled={!b.trim() || (!o && !d)} onClick={() => guardar({ bodega_id: b.trim(), como_origen: o, como_destino: d, motivo: mot || null })}>Agregar</Button>
      </Paper>}
      {filas.map(f => (
        <Paper key={f.bodega_id} variant="outlined" sx={{ p: 1, display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
          <Typography sx={{ fontWeight: 700, minWidth: 90 }}>{f.bodega_id}</Typography>
          <Typography variant="body2" sx={{ flex: 1 }} color="text.secondary">{f.motivo}</Typography>
          <FormControlLabel control={<Switch size="small" checked={f.como_origen} disabled={!editar} onChange={e => guardar({ ...f, como_origen: e.target.checked })} />} label="No envía" />
          <FormControlLabel control={<Switch size="small" checked={f.como_destino} disabled={!editar} onChange={e => guardar({ ...f, como_destino: e.target.checked })} />} label="No recibe" />
          {editar && <Button size="small" color="error" onClick={() => borrar(f.bodega_id)}>Quitar</Button>}
        </Paper>))}
      {!filas.length && <Alert severity="info">No hay tiendas excluidas.</Alert>}
    </Stack>)
}
