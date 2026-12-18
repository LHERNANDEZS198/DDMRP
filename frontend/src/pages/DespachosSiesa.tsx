import { useCallback, useEffect, useState } from 'react'
import { Alert, Box, Button, Chip, CircularProgress, Dialog, DialogActions, DialogContent, DialogTitle, IconButton, LinearProgress, Stack, Table, TableBody, TableCell, TableHead, TableRow, Tooltip, Typography } from '@mui/material'
import Refresh from '@mui/icons-material/Refresh'
import Replay from '@mui/icons-material/Replay'
import { api } from '../api'

// Modal "Despachos enviados a Siesa": estado de cada envio que DDMRP entrego al BPM (proceso despacho_siesa_process). Se refresca solo mientras haya envios en curso.
const ESTADO: Record<string, { txt: string; color: 'default' | 'info' | 'warning' | 'success' | 'error' }> = {
  borrador: { txt: 'Borrador', color: 'default' }, en_bpm: { txt: 'En el BPM', color: 'info' }, en_revision: { txt: 'En revisión', color: 'warning' },
  aprobada: { txt: 'Aprobado', color: 'info' }, rechazada: { txt: 'Rechazado', color: 'error' }, creada: { txt: 'Creado en Siesa', color: 'success' },
  error: { txt: 'Error', color: 'error' }, cancelado: { txt: 'Cancelado', color: 'default' }, incierta: { txt: 'Incierto', color: 'warning' },
}
const EN_CURSO = ['borrador', 'en_bpm', 'en_revision', 'aprobada']
// fecha en que se entregó al BPM (la de creación mientras siga en borrador, sin entregar)
const fechaEnvio = (e: any) => { const v = e.enviado ?? e.creado; if (!v) return ''; const f = new Date(v); return isNaN(+f) ? '' : f.toLocaleString('es-CO', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }) }

// Progreso de cada RIT hasta la entrega (RIT en Siesa -> traslado CTS -> escaneo, despacho y entrega en la app de logística). Lo calcula el servidor; 5 = entregado.
const ETAPA_COLOR: Record<string, 'default' | 'info' | 'warning' | 'success' | 'primary'> = { '-1': 'default', '0': 'default', '1': 'warning', '2': 'info', '3': 'info', '4': 'primary', '5': 'success' }
const corto = (v?: string | null) => { if (!v) return ''; const f = new Date(v); return isNaN(+f) ? '' : f.toLocaleString('es-CO', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }) }
const ent = (v: any) => Math.round(Number(v ?? 0)).toLocaleString('es-CO')

export function Progreso({ s, cargando, onActualizar }: { s: any; cargando: boolean; onActualizar: () => void }) {
  const tiendas: any[] = s?.tiendas ?? []
  if (!s) return null
  const filas = tiendas.flatMap((t: any) => t.cts.length ? t.cts.map((c: any) => ({ t, c })) : [{ t, c: null }])
  const entregadas = tiendas.filter(t => t.etapa === 5).length
  return (
    <Box sx={{ mb: 2, p: 1.5, border: '1px solid', borderColor: 'divider', borderRadius: 2 }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 0.5 }}>
        <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>Progreso por RIT</Typography>
        {Object.entries(s.resumen ?? {}).map(([k, n]) => <Chip key={k} size="small" color={ETAPA_COLOR[k]} variant={k === '5' ? 'filled' : 'outlined'} label={`${s.etapas?.[k] ?? k}: ${n}`} />)}
        {!!s.novedades && <Chip size="small" color="error" label={`Con novedad: ${s.novedades}`} />}
        <Box sx={{ flex: 1 }} />
        {s.actualizado && <Typography variant="caption" color="text.secondary">Consultado {corto(s.actualizado)}</Typography>}
        <Tooltip title="Consultar de nuevo Siesa y Logística"><span><IconButton size="small" onClick={onActualizar} disabled={cargando}>{cargando ? <CircularProgress size={16} /> : <Refresh fontSize="small" />}</IconButton></span></Tooltip>
      </Stack>
      {tiendas.length > 0 && <Box sx={{ mt: 1 }}>
        <LinearProgress variant="determinate" value={tiendas.length ? (100 * entregadas) / tiendas.length : 0} color="success" sx={{ height: 8, borderRadius: 4 }} />
        <Typography variant="caption" color="text.secondary">{entregadas} de {tiendas.length} tiendas entregadas</Typography>
      </Box>}
      {(s.avisos ?? []).map((a: string, i: number) => <Alert key={i} severity="info" sx={{ mt: 1, py: 0 }}>{a}</Alert>)}
      {!!filas.length && <Table size="small" sx={{ mt: 1 }}>
        <TableHead><TableRow><TableCell>Tienda</TableCell><TableCell>RIT</TableCell><TableCell>Traslado</TableCell><TableCell>Etapa</TableCell><TableCell>Cajas</TableCell>
          <TableCell>Transportadora · guía</TableCell><TableCell>Despachado</TableCell><TableCell>Entregado</TableCell><TableCell align="right">Uds enviadas / traslado</TableCell></TableRow></TableHead>
        <TableBody>{filas.map(({ t, c }, i) => {
          const et = c ? c.etapa : t.etapa, nov = c ? c.novedad : t.novedad
          return (<TableRow key={i} hover>
            <TableCell>{t.bodega_id}</TableCell><TableCell>{t.rit}</TableCell><TableCell>{c?.cts ?? ''}</TableCell>
            <TableCell sx={{ whiteSpace: 'nowrap' }}><Chip size="small" color={ETAPA_COLOR[String(et)]} label={s.etapas?.[String(et)] ?? ''} />{nov && <Tooltip title={c?.estado_txt || 'Con novedad'}><Chip size="small" color="error" label="Novedad" sx={{ ml: 0.5 }} /></Tooltip>}</TableCell>
            <TableCell>{c?.cajas ?? ''}</TableCell>
            <TableCell>{c ? [c.transportadora, c.guia].filter(Boolean).join(' · ') : ''}</TableCell>
            <TableCell sx={{ whiteSpace: 'nowrap' }}>{corto(c?.fecha_despacho)}</TableCell><TableCell sx={{ whiteSpace: 'nowrap' }}>{corto(c?.fecha_entrega)}</TableCell>
            <TableCell align="right">{ent(t.uds_enviadas)}{c ? ` / ${ent(c.unidades)}` : ''}</TableCell>
          </TableRow>)
        })}</TableBody></Table>}
    </Box>)
}

export default function DespachosSiesa({ abierto, onClose, empresa }: { abierto: boolean; onClose: () => void; empresa: string }) {
  const [d, setD] = useState<any>({ envios: [], resumen: {}, puede_reintentar: [] })
  const [msg, setMsg] = useState('')
  const [det, setDet] = useState<any>(null)
  const cargar = useCallback(() => api('/despacho/siesa/envios?empresa=' + empresa + '&dias=30').then(setD).catch((x: any) => setMsg('Error: ' + x.message)), [empresa])
  useEffect(() => { if (abierto) cargar() }, [abierto, cargar])
  const hayCurso = d.envios.some((e: any) => EN_CURSO.includes(e.estado))
  useEffect(() => { if (!abierto || !hayCurso) return; const t = setInterval(cargar, 8000); return () => clearInterval(t) }, [abierto, hayCurso, cargar])
  const reintentar = async (id: number) => {
    try { const r = await api(`/despacho/siesa/envios/${id}/reintentar`, { method: 'POST' }); setMsg(`${r.estado}: ${r.mensaje ?? ''}`); cargar() }
    catch (x: any) { setMsg('Error: ' + x.message) }
  }
  const [consultando, setConsultando] = useState(false)
  // consulta Siesa y Logística y deja el progreso en el detalle abierto (solo lectura)
  const consultar = async (id: number) => {
    setConsultando(true)
    try { const s = await api(`/despacho/siesa/envios/${id}/seguimiento`, { method: 'POST' }); setDet((d: any) => d && d.id === id ? { ...d, seguimiento: s } : d) }
    catch (x: any) { setMsg('Error: ' + x.message) } finally { setConsultando(false) }
  }
  // al abrir el detalle se muestra lo guardado y, si ya está creado en Siesa y lo guardado es viejo (o no hay), se consulta solo
  const ver = async (id: number) => {
    try { const x = await api(`/despacho/siesa/envios/${id}`); setDet(x); if (x.seguimiento?.creado_en_siesa && !x.seguimiento?.vigente) consultar(id) }
    catch (x: any) { setMsg('Error: ' + x.message) }
  }
  return (
    <Dialog open={abierto} onClose={onClose} maxWidth="lg" fullWidth>
      <DialogTitle>Despachos enviados a Siesa · empresa {empresa}
        <Tooltip title="Actualizar"><IconButton size="small" onClick={cargar} sx={{ ml: 1 }}><Refresh fontSize="small" /></IconButton></Tooltip></DialogTitle>
      <DialogContent>
        <Stack direction="row" spacing={1} sx={{ mb: 1 }}>{Object.entries(d.resumen).map(([k, n]) => <Chip key={k} size="small" color={ESTADO[k]?.color} label={`${ESTADO[k]?.txt ?? k}: ${n}`} />)}</Stack>
        {msg && <Alert severity="info" onClose={() => setMsg('')} sx={{ mb: 1 }}>{msg}</Alert>}
        <Table size="small" stickyHeader>
          <TableHead><TableRow><TableCell>Referencia</TableCell><TableCell>Fecha envío</TableCell><TableCell>Estado</TableCell><TableCell>Siesa</TableCell><TableCell align="right">Tiendas</TableCell><TableCell align="right">Unidades</TableCell>
            <TableCell align="right">Valor</TableCell><TableCell>Mensaje</TableCell><TableCell /></TableRow></TableHead>
          <TableBody>
            {d.envios.map((e: any) => (
              <TableRow key={e.id} hover>
                <TableCell><Button size="small" onClick={() => ver(e.id)}>{e.referencia}</Button></TableCell>
                <TableCell sx={{ whiteSpace: 'nowrap' }}>{fechaEnvio(e)}</TableCell>
                <TableCell><Chip size="small" color={ESTADO[e.estado]?.color} label={ESTADO[e.estado]?.txt ?? e.estado} /></TableCell>
                <TableCell>{e.siesa_consecutivo ?? ''}</TableCell>
                <TableCell align="right">{e.tiendas}</TableCell>
                <TableCell align="right">{Math.round(e.unidades ?? 0).toLocaleString('es-CO')}</TableCell>
                <TableCell align="right">{Math.round(e.valor ?? 0).toLocaleString('es-CO')}</TableCell>
                <TableCell sx={{ maxWidth: 360 }}><Typography variant="caption">{e.mensaje}</Typography></TableCell>
                <TableCell>{d.puede_reintentar.includes(e.estado) && <Tooltip title="Reintentar (antes se verifica en Siesa si ya quedó creado)"><IconButton size="small" onClick={() => reintentar(e.id)}><Replay fontSize="small" /></IconButton></Tooltip>}</TableCell>
              </TableRow>))}
            {!d.envios.length && <TableRow><TableCell colSpan={9}><Typography color="text.secondary">Sin envíos en los últimos 30 días.</Typography></TableCell></TableRow>}
          </TableBody>
        </Table>
        {det && <Box sx={{ mt: 2 }}>
          <Typography variant="subtitle2" sx={{ mb: 1 }}>{det.referencia} · {det.nota}</Typography>
          <Progreso s={det.seguimiento} cargando={consultando} onActualizar={() => consultar(det.id)} />
          <Typography variant="caption" color="text.secondary">{(det.tiendas ?? []).map((t: any) => `${t.bodega_id}: ${Math.round(t.unidades ?? 0)} u`).join(' · ')}</Typography>
          <Table size="small"><TableHead><TableRow><TableCell>Tienda</TableCell><TableCell>Ítem</TableCell><TableCell>Descripción</TableCell><TableCell align="right">Cantidad</TableCell></TableRow></TableHead>
            <TableBody>{(det.lineas ?? []).map((l: any, i: number) => <TableRow key={i}><TableCell>{l.bodega_id}</TableCell><TableCell>{l.producto_id}</TableCell><TableCell>{l.descripcion}</TableCell><TableCell align="right">{Math.round(l.cantidad)}</TableCell></TableRow>)}</TableBody></Table>
        </Box>}
      </DialogContent>
      <DialogActions><Button onClick={onClose}>Cerrar</Button></DialogActions>
    </Dialog>)
}
