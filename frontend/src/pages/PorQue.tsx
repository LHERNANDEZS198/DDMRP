import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Alert, Autocomplete, Box, Button, Chip, CircularProgress, MenuItem, Paper, Table, TableBody, TableCell, TableHead, TableRow, TextField, Typography } from '@mui/material'
import CheckCircle from '@mui/icons-material/CheckCircle'
import Cancel from '@mui/icons-material/Cancel'
import WarningAmber from '@mui/icons-material/WarningAmber'
import InfoOutlined from '@mui/icons-material/InfoOutlined'
import { api } from '../api'
import { useDocumentTitle } from '../hooks'
import { useEmpresa, NOMBRE_EMPRESA } from '../Empresa'

type Bodega = { bodega_id: string; nombre: string; activa: number; cedi: boolean }
type ItemOpc = { producto_id: string; descripcion: string; laboratorio: string }
type Paso = { clave: string; titulo: string; estado: 'ok' | 'bloquea' | 'alerta' | 'info'; texto: string; datos: [string, string][] }
type Comp = { bodega_id: string; nombre: string; clase: string | null; pct_buffer: number | null; adu: number; necesidad: number; asignado: number; esta: boolean }
type Hist = { fecha: string; zona: string; inventario: number; flujo_neto: number; tog: number; pct_buffer: number }
type Resp = {
  empresa: string; bodega: { id: string; nombre: string; cedi: boolean }; producto: { id: string; descripcion: string; laboratorio: string; laboratorio_nombre: string }
  corrida: { id: number; fecha: string } | null; veredicto: { estado: 'si' | 'parcial' | 'no'; titulo: string; detalle: string }
  pasos: Paso[]; competidores: Comp[]; n_competidores: number; historia: Hist[]
}

const ICONO: Record<Paso['estado'], JSX.Element> = {
  ok: <CheckCircle sx={{ color: '#2e7d32' }} />, bloquea: <Cancel sx={{ color: '#c62828' }} />, alerta: <WarningAmber sx={{ color: '#ef6c00' }} />, info: <InfoOutlined sx={{ color: '#757575' }} />,
}
const BORDE: Record<Paso['estado'], string> = { ok: '#c8e6c9', bloquea: '#ef9a9a', alerta: '#ffcc80', info: '#e0e0e0' }
const COLOR_ZONA: Record<string, string> = { ROJA: '#d32f2f', AMARILLA: '#f9a825', VERDE: '#2e7d32', EXCESO: '#1976d2', AZUL: '#1976d2', NEGRA: '#212121', NO_APLICA: '#9e9e9e' }
const n1 = (v: number | null | undefined) => v == null ? '—' : v.toLocaleString('es-CO', { maximumFractionDigits: 1 })

/** ¿Por qué sí / por qué no se envía? Se elige empresa, bodega y referencia y recorre, con los números de la última corrida, todo lo que decide si el sistema sugiere inventario:
 *  maestro, estado en Siesa, laboratorio sin envío, bodega, condenado, cálculo del buffer, reparto del stock del CEDI y matriz de despacho. Solo consulta. */
export default function PorQue() {
  useDocumentTitle('¿Por qué se envía o no?')
  const { opciones, una } = useEmpresa()
  const [sp, setSp] = useSearchParams()
  const empresas = opciones.filter(o => o !== '*')
  const [empresa, setEmpresa] = useState<string>(sp.get('empresa') || una || empresas[0] || '05')
  const [bodegas, setBodegas] = useState<Bodega[]>([])
  const [bodega, setBodega] = useState<string>(sp.get('bodega') || '')
  const [producto, setProducto] = useState<string>(sp.get('producto') || '')
  const [opc, setOpc] = useState<ItemOpc[]>([])
  const [buscando, setBuscando] = useState(false)
  const [r, setR] = useState<Resp | null>(null)
  const [cargando, setCargando] = useState(false); const [err, setErr] = useState('')
  const seq = useRef(0)

  useEffect(() => { api(`/explicar/bodegas?empresa=${empresa}`).then((b: Bodega[]) => setBodegas(b)).catch((e: any) => setErr(e.message)) }, [empresa])
  // búsqueda de items por código o descripción (la última respuesta es la que vale)
  const buscar = (q: string) => {
    setProducto(q)
    if (q.trim().length < 2) { setOpc([]); return }
    const mi = ++seq.current; setBuscando(true)
    api(`/explicar/items?empresa=${empresa}&q=${encodeURIComponent(q.trim())}`).then((x: ItemOpc[]) => { if (mi === seq.current) setOpc(x) }).catch(() => {}).finally(() => { if (mi === seq.current) setBuscando(false) })
  }
  const explicar = (e = empresa, b = bodega, p = producto) => {
    if (!b || !p.trim()) { setErr('Elige la bodega y escribe la referencia'); return }
    setCargando(true); setErr(''); setR(null)
    setSp({ empresa: e, bodega: b, producto: p.trim() }, { replace: true })
    api(`/explicar?empresa=${e}&bodega=${encodeURIComponent(b)}&producto=${encodeURIComponent(p.trim())}`).then((x: Resp) => setR(x)).catch((x: any) => setErr(x.message)).finally(() => setCargando(false))
  }
  // si llega con empresa, bodega y producto en la dirección (enlace), consulta de una vez
  useEffect(() => { if (sp.get('bodega') && sp.get('producto')) explicar(sp.get('empresa') || empresa, sp.get('bodega')!, sp.get('producto')!) }, [])  // eslint-disable-line react-hooks/exhaustive-deps

  const veredicto = r?.veredicto
  return (
    <Box sx={{ p: 2, maxWidth: 1100, mx: 'auto' }}>
      <Typography variant="h6">¿Por qué se envía o no?</Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
        Elige la tienda y la referencia y te explica, con los números de la última corrida del motor, por qué el sistema le sugiere (o no) inventario. Solo consulta: no cambia nada.
      </Typography>
      <Paper variant="outlined" sx={{ p: 2, mb: 2, display: 'flex', gap: 2, flexWrap: 'wrap', alignItems: 'center' }}>
        {empresas.length > 1 && (
          <TextField select size="small" label="Empresa" value={empresa} sx={{ width: 130 }} onChange={e => { setEmpresa(e.target.value); setBodega(''); setR(null) }}>
            {empresas.map(o => <MenuItem key={o} value={o}>{NOMBRE_EMPRESA[o] ?? o}</MenuItem>)}
          </TextField>
        )}
        <Autocomplete size="small" sx={{ minWidth: 300 }} options={bodegas} value={bodegas.find(b => b.bodega_id === bodega) ?? null} onChange={(_, v) => setBodega(v?.bodega_id ?? '')}
          getOptionLabel={b => `${b.bodega_id}${b.nombre ? ` · ${b.nombre}` : ''}${b.cedi ? ' (CEDI)' : ''}${b.activa ? '' : ' (apagada)'}`} isOptionEqualToValue={(a, b) => a.bodega_id === b.bodega_id}
          renderInput={p => <TextField {...p} label="Bodega / tienda" />} noOptionsText="Sin bodegas" />
        <Autocomplete size="small" freeSolo sx={{ minWidth: 340 }} options={opc} filterOptions={x => x} loading={buscando} inputValue={producto}
          onInputChange={(_, v, motivo) => { if (motivo === 'input') buscar(v); else if (motivo === 'clear') { setProducto(''); setOpc([]) } }}
          onChange={(_, v) => { if (v && typeof v !== 'string') { setProducto(v.producto_id); setOpc([]) } }}
          getOptionLabel={o => typeof o === 'string' ? o : o.producto_id} isOptionEqualToValue={(a, b) => a.producto_id === b.producto_id}
          renderOption={(p, o) => <li {...p} key={o.producto_id}><b>{o.producto_id}</b>&nbsp;{o.descripcion}</li>}
          renderInput={p => <TextField {...p} label="Referencia (código o nombre)" onKeyDown={e => { if (e.key === 'Enter') explicar() }} />} />
        <Button variant="contained" onClick={() => explicar()} disabled={cargando}>{cargando ? <CircularProgress size={20} color="inherit" /> : 'Explicar'}</Button>
      </Paper>
      {err && <Alert severity="error" sx={{ mb: 2 }}>{err}</Alert>}

      {r && veredicto && (<>
        <Alert severity={veredicto.estado === 'si' ? 'success' : veredicto.estado === 'parcial' ? 'warning' : 'error'} sx={{ mb: 2 }}>
          <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>{veredicto.titulo}</Typography>
          <Typography variant="body2">{veredicto.detalle}</Typography>
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: .5 }}>
            {r.producto.id} {r.producto.descripcion} · {r.bodega.id} {r.bodega.nombre} · {NOMBRE_EMPRESA[r.empresa] ?? r.empresa}{r.corrida ? ` · corrida #${r.corrida.id} del ${r.corrida.fecha}` : ''}
          </Typography>
        </Alert>

        <Typography variant="subtitle2" sx={{ mb: 1 }}>Paso a paso (en el orden en que el sistema decide)</Typography>
        <Box sx={{ display: 'grid', gap: 1, mb: 3 }}>
          {r.pasos.map(p => (
            <Paper key={p.clave} variant="outlined" sx={{ p: 1.5, borderColor: BORDE[p.estado], display: 'flex', gap: 1.5, alignItems: 'flex-start' }}>
              {ICONO[p.estado]}
              <Box sx={{ flex: 1, minWidth: 0 }}>
                <Typography variant="subtitle2">{p.titulo}</Typography>
                <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap' }}>{p.texto}</Typography>
                {p.datos.length > 0 && (
                  <Box sx={{ display: 'flex', gap: .75, flexWrap: 'wrap', mt: 1 }}>
                    {p.datos.map(([k, v]) => <Chip key={k} size="small" variant="outlined" label={<span>{k}: <b>{v}</b></span>} />)}
                  </Box>
                )}
              </Box>
            </Paper>
          ))}
        </Box>

        {r.competidores.length > 0 && (<>
          <Typography variant="subtitle2" sx={{ mb: 1 }}>Tiendas que piden esta referencia y compiten por el stock del CEDI ({r.n_competidores}{r.n_competidores > r.competidores.length ? `, se muestran ${r.competidores.length}` : ''})</Typography>
          <Paper variant="outlined" sx={{ mb: 3, overflowX: 'auto' }}>
            <Table size="small">
              <TableHead><TableRow>
                <TableCell>Tienda</TableCell><TableCell>Clase</TableCell><TableCell align="right">% buffer</TableCell><TableCell align="right">ADU</TableCell><TableCell align="right">Pide</TableCell><TableCell align="right">Asignado</TableCell>
              </TableRow></TableHead>
              <TableBody>
                {r.competidores.map(c => (
                  <TableRow key={c.bodega_id} sx={c.esta ? { bgcolor: '#fff8e1', fontWeight: 700 } : undefined}>
                    <TableCell>{c.bodega_id} {c.nombre}{c.esta ? '  ← esta' : ''}</TableCell><TableCell>{c.clase ?? '—'}</TableCell>
                    <TableCell align="right">{n1(c.pct_buffer)}</TableCell><TableCell align="right">{n1(c.adu)}</TableCell><TableCell align="right">{n1(c.necesidad)}</TableCell><TableCell align="right">{n1(c.asignado)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Paper>
        </>)}

        {r.historia.length > 0 && (<>
          <Typography variant="subtitle2" sx={{ mb: 1 }}>Últimos días de esta referencia en esta bodega</Typography>
          <Paper variant="outlined" sx={{ mb: 3, overflowX: 'auto' }}>
            <Table size="small">
              <TableHead><TableRow>
                <TableCell>Fecha</TableCell><TableCell>Zona</TableCell><TableCell align="right">Inventario</TableCell><TableCell align="right">Flujo neto</TableCell><TableCell align="right">TOG</TableCell><TableCell align="right">% buffer</TableCell>
              </TableRow></TableHead>
              <TableBody>
                {r.historia.map(h => (
                  <TableRow key={h.fecha}>
                    <TableCell>{h.fecha}</TableCell>
                    <TableCell><Chip size="small" label={h.zona} sx={{ bgcolor: COLOR_ZONA[h.zona] ?? '#999', color: '#fff', height: 20 }} /></TableCell>
                    <TableCell align="right">{n1(h.inventario)}</TableCell><TableCell align="right">{n1(h.flujo_neto)}</TableCell><TableCell align="right">{n1(h.tog)}</TableCell><TableCell align="right">{n1(h.pct_buffer)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Paper>
        </>)}
      </>)}
    </Box>
  )
}
