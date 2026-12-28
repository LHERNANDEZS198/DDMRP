import { useEffect, useMemo, useState } from 'react'
import { Alert, Autocomplete, Box, Button, Chip, IconButton, MenuItem, Paper, Tab, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, Tabs, TextField, Tooltip, Typography } from '@mui/material'
import DeleteOutline from '@mui/icons-material/DeleteOutline'
import { api } from '../api'
import { useDocumentTitle } from '../hooks'
import { NOMBRE_EMPRESA } from '../Empresa'

type Tienda = { empresa: string; bodega_id: string; nombre: string; zona?: string }
type Item = { producto_id: string; descripcion: string; laboratorio: string; laboratorio_nombre: string; inventario: number; en_transito: number; dias_inventario: number | null; venta_mensual: number | null; sugerido: number; unidad_despacho: number }
type Lab = { codigo: string; nombre: string; items: number }
type Linea = { producto_id: string; descripcion: string; cantidad: string }

const n0 = (v: number | null | undefined) => v == null ? '—' : Math.round(v).toLocaleString('es-CO')
const fecha = (s: string) => new Date(s).toLocaleString('es-CO', { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' })

/** Vendedoras: eligen una tienda de sus zonas, ven inventario, tránsito, días de inventario y el sugerido del DDMRP, ponen su cantidad y envían la solicitud. */
export default function SugerirAbastecimiento() {
  useDocumentTitle('Sugerir abastecimiento')
  const [tab, setTab] = useState<'pedir' | 'historial'>('pedir')
  const [tiendas, setTiendas] = useState<Tienda[]>([]); const [relojOk, setRelojOk] = useState(true); const [zonas, setZonas] = useState<string[]>([])
  const [clave, setClave] = useState('')                       // empresa|bodega
  const [labs, setLabs] = useState<Lab[]>([]); const [lab, setLab] = useState(''); const [q, setQ] = useState('')
  const [items, setItems] = useState<Item[]>([]); const [cargando, setCargando] = useState(false)
  const [cant, setCant] = useState<Record<string, string>>({})   // cantidad escrita por item (si no, el sugerido)
  const [carrito, setCarrito] = useState<Linea[]>([]); const [nota, setNota] = useState('')
  const [err, setErr] = useState(''); const [ok, setOk] = useState(''); const [enviando, setEnviando] = useState(false)
  const [hist, setHist] = useState<any[]>([])

  useEffect(() => {
    api('/sugerir/tiendas').then((r: any) => { setTiendas(r.tiendas); setZonas(r.zonas); setRelojOk(r.reloj_ok); if (r.tiendas.length === 1) setClave(r.tiendas[0].empresa + '|' + r.tiendas[0].bodega_id) })
      .catch((e: any) => setErr(e.message))
  }, [])
  const tienda = tiendas.find(t => t.empresa + '|' + t.bodega_id === clave)
  const hayDosEmpresas = new Set(tiendas.map(t => t.empresa)).size > 1

  useEffect(() => {
    setLabs([]); setLab(''); setItems([]); setCant({})
    if (!tienda) return
    api(`/sugerir/laboratorios?empresa=${tienda.empresa}&bodega_id=${encodeURIComponent(tienda.bodega_id)}`).then(setLabs).catch((e: any) => setErr(e.message))
  }, [clave])  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!tienda || (!lab && q.trim().length < 2)) { setItems([]); return }
    const t = setTimeout(() => {
      setCargando(true); setErr('')
      const p = new URLSearchParams({ empresa: tienda.empresa, bodega_id: tienda.bodega_id })
      if (lab) p.set('laboratorio', lab)
      if (q.trim()) p.set('q', q.trim())
      api(`/sugerir/items?${p}`).then(setItems).catch((e: any) => setErr(e.message)).finally(() => setCargando(false))
    }, 350)
    return () => clearTimeout(t)
  }, [clave, lab, q])  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { if (tab === 'historial') api('/sugerir/historial').then(setHist).catch((e: any) => setErr(e.message)) }, [tab])

  const valor = (i: Item) => cant[i.producto_id] ?? String(Math.round(i.sugerido))
  const agregar = (i: Item) => {
    const v = Number(String(valor(i)).replace(',', '.'))
    if (!(v > 0)) { setErr(`Escribe una cantidad mayor que 0 para ${i.producto_id}`); return }
    setErr(''); setOk('')
    setCarrito(c => c.some(x => x.producto_id === i.producto_id) ? c.map(x => x.producto_id === i.producto_id ? { ...x, cantidad: String(v) } : x) : [...c, { producto_id: i.producto_id, descripcion: i.descripcion, cantidad: String(v) }])
  }
  const enviar = async () => {
    if (!tienda || !carrito.length) return
    const lineas = carrito.map(l => ({ producto_id: l.producto_id, cantidad: Number(String(l.cantidad).replace(',', '.')) }))
    if (lineas.some(l => !(l.cantidad > 0))) { setErr('Hay cantidades vacías o en 0 en tu solicitud'); return }
    setEnviando(true); setErr(''); setOk('')
    try {
      const r: any = await api('/sugerir/solicitudes', { method: 'POST', body: JSON.stringify({ empresa: tienda.empresa, bodega_id: tienda.bodega_id, nota, lineas }) })
      setOk(`Solicitud #${r.id} enviada: ${r.items} items para ${tienda.nombre}. Quien aprueba la revisará.`); setCarrito([]); setNota(''); setCant({})
    } catch (e: any) { setErr(e.message) } finally { setEnviando(false) }
  }
  const porSolicitud = useMemo(() => {
    const m = new Map<number, any>()
    hist.forEach(h => { if (!m.has(h.id)) m.set(h.id, { ...h, lineas: [] }); m.get(h.id).lineas.push(h) })
    return [...m.values()]
  }, [hist])

  if (!tiendas.length && !err) return <Box sx={{ p: 2 }}><Typography>Cargando tus tiendas…</Typography></Box>
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5, maxWidth: 1200 }}>
      <Typography variant="h6" sx={{ fontWeight: 700 }}>Sugerir abastecimiento</Typography>
      <Tabs value={tab} onChange={(_, v) => setTab(v)} sx={{ minHeight: 36 }}>
        <Tab value="pedir" label="Nueva solicitud" sx={{ minHeight: 36 }} /><Tab value="historial" label="Lo que he pedido" sx={{ minHeight: 36 }} />
      </Tabs>
      {err && <Alert severity="error" onClose={() => setErr('')}>{err}</Alert>}
      {ok && <Alert severity="success" onClose={() => setOk('')}>{ok}</Alert>}
      {!tiendas.length && <Alert severity="info">{relojOk ? 'No hay tiendas activas en tus zonas de reloj' + (zonas.length ? ` (${zonas.join(', ')})` : '') + '. Si crees que es un error, avisa a sistemas.' : 'No se pudo consultar reloj en este momento. Intenta de nuevo en unos minutos.'}</Alert>}

      {tab === 'pedir' && !!tiendas.length && <>
        <Box sx={{ display: 'flex', gap: 1.5, flexWrap: 'wrap', alignItems: 'center' }}>
          <TextField select size="small" label="Tienda" value={clave} onChange={e => setClave(e.target.value)} sx={{ minWidth: 280 }}
            disabled={!!carrito.length} helperText={carrito.length ? 'Envía o vacía la solicitud para cambiar de tienda' : undefined}>
            {tiendas.map(t => <MenuItem key={t.empresa + t.bodega_id} value={t.empresa + '|' + t.bodega_id}>{t.nombre} ({t.bodega_id}{hayDosEmpresas ? ` · ${NOMBRE_EMPRESA[t.empresa] ?? t.empresa}` : ''})</MenuItem>)}
          </TextField>
          <Autocomplete size="small" sx={{ minWidth: 280 }} options={labs} value={labs.find(l => l.codigo === lab) ?? null} onChange={(_, v) => setLab(v?.codigo ?? '')} disabled={!tienda}
            getOptionLabel={l => l.nombre} isOptionEqualToValue={(a, b) => a.codigo === b.codigo} renderInput={p => <TextField {...p} label="Laboratorio" />} noOptionsText="Sin laboratorios" />
          <TextField size="small" label="Buscar item (código o nombre)" value={q} onChange={e => setQ(e.target.value)} disabled={!tienda} sx={{ minWidth: 260 }} />
        </Box>
        {tienda && !lab && q.trim().length < 2 && <Typography color="text.secondary">Elige un laboratorio o escribe al menos 2 letras del item para ver qué pedir.</Typography>}
        {!!items.length && <TableContainer component={Paper} variant="outlined" sx={{ maxHeight: 440 }}>
          <Table size="small" stickyHeader>
            <TableHead><TableRow>
              <TableCell>Item</TableCell><TableCell>Descripción</TableCell><TableCell align="right">Inventario</TableCell><TableCell align="right">Tránsito</TableCell>
              <TableCell align="right">Días de inv.</TableCell><TableCell align="right"><Tooltip title="Promedio de lo vendido en esta tienda en los 3 últimos meses completos"><span>Venta mensual</span></Tooltip></TableCell><TableCell align="right">Sugerido</TableCell><TableCell align="right" sx={{ width: 110 }}>Tu cantidad</TableCell><TableCell />
            </TableRow></TableHead>
            <TableBody>
              {items.map(i => { const en = carrito.some(x => x.producto_id === i.producto_id); return (
                <TableRow key={i.producto_id} hover selected={en}>
                  <TableCell>{i.producto_id}</TableCell><TableCell>{i.descripcion}</TableCell>
                  <TableCell align="right">{n0(i.inventario)}</TableCell><TableCell align="right">{n0(i.en_transito)}</TableCell>
                  <TableCell align="right">{i.dias_inventario == null ? '—' : i.dias_inventario.toLocaleString('es-CO', { maximumFractionDigits: 1 })}</TableCell>
                  <TableCell align="right">{n0(i.venta_mensual)}</TableCell>
                  <TableCell align="right"><b>{n0(i.sugerido)}</b></TableCell>
                  <TableCell align="right"><TextField size="small" type="number" value={valor(i)} onChange={e => setCant(c => ({ ...c, [i.producto_id]: e.target.value }))} inputProps={{ min: 0, style: { textAlign: 'right', padding: '4px 6px' } }} /></TableCell>
                  <TableCell><Button size="small" variant={en ? 'outlined' : 'contained'} onClick={() => agregar(i)}>{en ? 'Actualizar' : 'Agregar'}</Button></TableCell>
                </TableRow>) })}
            </TableBody>
          </Table>
        </TableContainer>}
        {cargando && <Typography color="text.secondary">Buscando…</Typography>}
        {!cargando && tienda && (lab || q.trim().length >= 2) && !items.length && <Typography color="text.secondary">No hay items para ese filtro.</Typography>}

        <Paper variant="outlined" sx={{ p: 1.5 }}>
          <Typography sx={{ fontWeight: 600, mb: 1 }}>Tu solicitud{tienda ? ` para ${tienda.nombre}` : ''} · {carrito.length} items</Typography>
          {!carrito.length ? <Typography color="text.secondary">Agrega items con el botón «Agregar». Puedes cambiar de laboratorio y seguir sumando.</Typography> : <>
            <Table size="small"><TableBody>
              {carrito.map(l => (
                <TableRow key={l.producto_id}>
                  <TableCell>{l.producto_id}</TableCell><TableCell>{l.descripcion}</TableCell>
                  <TableCell align="right" sx={{ width: 120 }}><TextField size="small" type="number" value={l.cantidad} inputProps={{ min: 0, style: { textAlign: 'right', padding: '4px 6px' } }}
                    onChange={e => setCarrito(c => c.map(x => x.producto_id === l.producto_id ? { ...x, cantidad: e.target.value } : x))} /></TableCell>
                  <TableCell sx={{ width: 40 }}><Tooltip title="Quitar"><IconButton size="small" onClick={() => setCarrito(c => c.filter(x => x.producto_id !== l.producto_id))}><DeleteOutline fontSize="small" /></IconButton></Tooltip></TableCell>
                </TableRow>))}
            </TableBody></Table>
            <Box sx={{ display: 'flex', gap: 1, mt: 1.5, flexWrap: 'wrap' }}>
              <TextField size="small" label="Nota (opcional)" value={nota} onChange={e => setNota(e.target.value)} sx={{ flex: 1, minWidth: 260 }} inputProps={{ maxLength: 500 }} />
              <Button variant="contained" disabled={enviando} onClick={enviar}>{enviando ? 'Enviando…' : 'Enviar solicitud'}</Button>
              <Button variant="outlined" color="inherit" disabled={enviando} onClick={() => setCarrito([])}>Vaciar</Button>
            </Box></>}
        </Paper>
      </>}

      {tab === 'historial' && <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
        {!porSolicitud.length && <Typography color="text.secondary">Todavía no has enviado solicitudes.</Typography>}
        {porSolicitud.map(s => (
          <Paper key={s.id} variant="outlined" sx={{ p: 1.5 }}>
            <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap', mb: .5 }}>
              <Typography sx={{ fontWeight: 600 }}>Solicitud #{s.id} · {s.tienda}</Typography>
              <Chip size="small" label={NOMBRE_EMPRESA[s.empresa] ?? s.empresa} /><Typography variant="caption" color="text.secondary">{fecha(s.creada)}</Typography>
            </Box>
            {s.nota && <Typography variant="body2" color="text.secondary" sx={{ mb: .5 }}>{s.nota}</Typography>}
            <Table size="small"><TableBody>
              {s.lineas.map((l: any) => <TableRow key={l.producto_id}><TableCell sx={{ width: 100 }}>{l.producto_id}</TableCell><TableCell>{l.descripcion}</TableCell><TableCell align="right" sx={{ width: 100 }}>{n0(l.cantidad)}</TableCell></TableRow>)}
            </TableBody></Table>
          </Paper>))}
      </Box>}
    </Box>)
}
