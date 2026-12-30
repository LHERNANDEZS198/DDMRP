import { useMemo, useState } from 'react'
import { Alert, Autocomplete, Box, Button, Chip, CircularProgress, Dialog, DialogActions, DialogContent, DialogTitle, Paper, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, Tooltip, Typography, LinearProgress } from '@mui/material'
import Refresh from '@mui/icons-material/Refresh'
import Download from '@mui/icons-material/Download'
import { api, bajar } from '../api'
import { useEmpresa, NOMBRE_EMPRESA } from '../Empresa'
import { useConsulta, useControlFiltros, useDebouncedValue, useDocumentTitle } from '../hooks'
import { Kpi } from '../reportes/comun'
import { Progreso } from './DespachosSiesa'

// Reporte para los abastecedores: los despachos enviados a Siesa de una semana (o de todo el mes), con el avance de cada tienda hasta la entrega.
// Los números salen de lo último consultado a Siesa y Logística; «Actualizar estados» los consulta de nuevo (solo lectura).
const MESES = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre']
const ESTADO: Record<string, { txt: string; color: 'default' | 'info' | 'warning' | 'success' | 'error' }> = {
  borrador: { txt: 'Borrador', color: 'default' }, en_bpm: { txt: 'En el BPM', color: 'info' }, en_revision: { txt: 'En revisión', color: 'warning' },
  aprobada: { txt: 'Aprobado', color: 'info' }, rechazada: { txt: 'Rechazado', color: 'error' }, creada: { txt: 'Creado en Siesa', color: 'success' },
  error: { txt: 'Error', color: 'error' }, cancelado: { txt: 'Cancelado', color: 'default' }, incierta: { txt: 'Incierto', color: 'warning' },
}
const COLOR_ETAPA: Record<number, string> = { [-2]: '#9e9e9e', [-1]: '#9e9e9e', 0: '#78909c', 1: '#ed6c02', 2: '#0288d1', 3: '#0288d1', 4: '#3f51b5', 5: '#2e7d32' }
const n0 = (v: any) => Math.round(Number(v ?? 0)).toLocaleString('es-CO')
const pesos = (v: any) => '$' + n0(v)
const pc = (v: any) => v == null ? '—' : Number(v).toLocaleString('es-CO', { maximumFractionDigits: 1 }) + ' %'
const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const corto = (s: string) => { const [, m, d] = s.split('-'); return `${Number(d)} ${MESES[Number(m) - 1].slice(0, 3)}` }

type Semana = { clave: string; label: string; desde: string; hasta: string }
/** Semanas lunes–domingo recortadas al mes (la primera y la última pueden ser parciales). */
function semanasDe(anio: number, mes: number): Semana[] {
  const ult = new Date(anio, mes, 0).getDate()
  const out: Semana[] = []
  let d = 1, i = 1
  while (d <= ult) {
    const f = new Date(anio, mes - 1, d)
    const dow = (f.getDay() + 6) % 7              // 0 = lunes
    const fin = Math.min(ult, d + (6 - dow))
    const a = iso(f), b = iso(new Date(anio, mes - 1, fin))
    out.push({ clave: 's' + i, label: `Semana ${i}`, desde: a, hasta: b })
    d = fin + 1; i++
  }
  return out
}

export default function ReportesAbastecimiento() {
  useDocumentTitle('Despachos por semana')
  const { una } = useEmpresa()
  const hoy = new Date()
  const [mes, setMes] = useState(`${hoy.getFullYear()}-${String(hoy.getMonth() + 1).padStart(2, '0')}`)
  const [anio, m] = mes.split('-').map(Number)
  const semanas = useMemo(() => semanasDe(anio, m), [anio, m])
  const hoyIso = iso(hoy)
  const [sel, setSel] = useState<string>('')                       // '' = la semana de hoy (o la primera) / 'mes' = todo el mes
  const actual = sel === 'mes' ? null : (semanas.find(s => s.clave === sel) ?? semanas.find(s => s.desde <= hoyIso && hoyIso <= s.hasta) ?? semanas[0])
  const desde = actual ? actual.desde : `${mes}-01`
  const hasta = actual ? actual.hasta : semanas[semanas.length - 1].hasta

  const { opc } = useControlFiltros({})
  const [bodegas, setBodegas] = useState<string[]>([])
  const [labs, setLabs] = useState<string[]>([])
  const [crit, setCrit] = useState<string[]>([])
  const [qTxt, setQTxt] = useState('')
  const q = useDebouncedValue(qTxt.trim(), 500)
  const [etapa, setEtapa] = useState<number | null>(null)
  const [estado, setEstado] = useState('')
  const [msg, setMsg] = useState('')
  const [actualizando, setActualizando] = useState(false)

  const opcionesCrit = useMemo(() => (opc.criterios ?? []).flatMap((p: any) => p.valores.map((v: any) => ({ id: `${p.plan_id}:${v.id}`, label: `${p.nombre}: ${v.nombre}` }))), [opc])
  const labsNombre = useMemo<Record<string, string>>(() => Object.fromEntries((opc.laboratorios ?? []).map((l: any) => [l.codigo, l.nombre ?? ''])), [opc])
  const tiendas: any[] = (opc.tiendas ?? []).filter((t: any) => !una || String(t.empresa ?? '').split(',').includes(una))

  const ruta = una ? `/reportes-abastecimiento/despachos?empresa=${una}&desde=${desde}&hasta=${hasta}` +
    (bodegas.length ? `&bodegas=${encodeURIComponent(bodegas.join(','))}` : '') + (labs.length ? `&labs=${encodeURIComponent(labs.join(','))}` : '') +
    (crit.length ? `&crit=${encodeURIComponent(crit.join(','))}` : '') + (q ? `&q=${encodeURIComponent(q)}` : '') +
    (etapa != null ? `&etapa=${etapa}` : '') + (estado ? `&estado=${estado}` : '') : null
  const { datos: d, cargando, error, recargar } = useConsulta<any>(['rep-abast', ruta], ruta)
  const k = d?.kpis

  const [det, setDet] = useState<any>(null)
  const [cargandoDet, setCargandoDet] = useState(false)
  const [bajandoXls, setBajandoXls] = useState(false); const [errXls, setErrXls] = useState('')
  const ver = async (id: number) => {
    setErrXls('')
    try { setDet(await api(`/reportes-abastecimiento/despachos/${id}`)) } catch (x: any) { setMsg('Error: ' + x.message) }
  }
  const excelDetalle = async (x: any) => {
    setBajandoXls(true); setErrXls('')
    try { await bajar(`/reportes-abastecimiento/despachos/${x.id}/excel`, `${String(x.referencia).replace(/[^\w-]/g, '_')}_items.xlsx`) } catch (e: any) { setErrXls(e.message) } finally { setBajandoXls(false) }
  }
  const consultarUno = async (id: number) => {
    setCargandoDet(true)
    try { const s = await api(`/reportes-abastecimiento/despachos/${id}/seguimiento`, { method: 'POST' }); setDet((x: any) => x && x.id === id ? { ...x, seguimiento: s } : x); recargar() }
    catch (x: any) { setMsg('Error: ' + x.message) } finally { setCargandoDet(false) }
  }
  const actualizarTodos = async () => {
    if (!una) return
    setActualizando(true); setMsg('')
    try {
      const r = await api('/reportes-abastecimiento/despachos/actualizar', { method: 'POST', body: JSON.stringify({ empresa: una, desde, hasta }) })
      setMsg(`Se consultaron ${r.consultados} despacho(s)` + (r.faltan ? `; faltan ${r.faltan} (vuelve a pulsar para seguir)` : '') + (r.fallas?.length ? `; fallaron ${r.fallas.length}` : '') + '.')
      recargar()
    } catch (x: any) { setMsg('Error: ' + x.message) } finally { setActualizando(false) }
  }

  const limpiar = () => { setBodegas([]); setLabs([]); setCrit([]); setQTxt(''); setEtapa(null); setEstado('') }
  const hayFiltros = bodegas.length || labs.length || crit.length || qTxt || etapa != null || estado

  if (!una) return (
    <Box sx={{ p: 3, maxWidth: 560 }}>
      <Alert severity="info">Este reporte se ve de una empresa a la vez. Elige Funat o Stores en el selector de empresa de la barra superior.</Alert>
    </Box>)

  return (
    <Box sx={{ p: { xs: 1, md: 2 }, overflow: 'auto', height: '100%' }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1, mb: 1 }}>
        <Typography variant="h6" sx={{ fontWeight: 700 }}>Despachos por semana · {NOMBRE_EMPRESA[una] ?? una}</Typography>
        <Box sx={{ flex: 1 }} />
        <Tooltip title="Consulta de nuevo Siesa y Logística los despachos del periodo que aún no están entregados (solo lectura)">
          <span><Button size="small" variant="outlined" onClick={actualizarTodos} disabled={actualizando} startIcon={actualizando ? <CircularProgress size={14} /> : <Refresh />}>Actualizar estados</Button></span>
        </Tooltip>
      </Stack>

      <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1, mb: 1 }}>
        <TextField size="small" type="month" label="Mes" value={mes} onChange={e => { if (e.target.value) { setMes(e.target.value); setSel('') } }} sx={{ width: 170 }} slotProps={{ inputLabel: { shrink: true } }} />
        {semanas.map(s => (
          <Chip key={s.clave} clickable color={actual?.clave === s.clave ? 'primary' : 'default'} variant={actual?.clave === s.clave ? 'filled' : 'outlined'} onClick={() => setSel(s.clave)}
            label={`${s.label} · ${corto(s.desde)}${s.hasta !== s.desde ? '–' + corto(s.hasta) : ''}`} />))}
        <Chip clickable color={!actual ? 'primary' : 'default'} variant={!actual ? 'filled' : 'outlined'} onClick={() => setSel('mes')} label={`Todo ${MESES[m - 1]}`} />
      </Stack>

      <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 1, mb: 1.5 }}>
        <Autocomplete multiple size="small" sx={{ minWidth: 230, maxWidth: 420 }} options={tiendas.map((t: any) => t.bodega_id)} value={bodegas} onChange={(_, v) => setBodegas(v)} limitTags={2}
          getOptionLabel={o => { const t = tiendas.find((x: any) => x.bodega_id === o); return t?.nombre ? `${o} · ${t.nombre}` : o }} renderInput={p => <TextField {...p} label="Tienda" />} />
        <Autocomplete multiple size="small" sx={{ minWidth: 230, maxWidth: 420 }} options={(opc.laboratorios ?? []).map((l: any) => l.codigo)} value={labs} onChange={(_, v) => setLabs(v)} limitTags={2}
          getOptionLabel={o => labsNombre[o] ? `${o} · ${labsNombre[o]}` : o} renderInput={p => <TextField {...p} label="Laboratorio / categoría" />} />
        <Autocomplete multiple size="small" sx={{ minWidth: 230, maxWidth: 420 }} options={opcionesCrit.map((c: any) => c.id)} value={crit} onChange={(_, v) => setCrit(v)} limitTags={2}
          getOptionLabel={o => opcionesCrit.find((c: any) => c.id === o)?.label ?? o} renderInput={p => <TextField {...p} label="Criterio" />} />
        <TextField size="small" label="Ítem (código o descripción)" value={qTxt} onChange={e => setQTxt(e.target.value)} sx={{ width: 240 }} />
        {hayFiltros ? <Button size="small" onClick={limpiar}>Limpiar filtros</Button> : null}
      </Stack>

      {error && <Alert severity="error" sx={{ mb: 1 }}>{error}</Alert>}
      {msg && <Alert severity={msg.startsWith('Error') ? 'error' : 'info'} onClose={() => setMsg('')} sx={{ mb: 1 }}>{msg}</Alert>}
      {cargando && <LinearProgress sx={{ mb: 1 }} />}
      {d && <Box sx={{ opacity: cargando ? 0.6 : 1 }}>
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }}>
          {corto(d.periodo.desde)} al {corto(d.periodo.hasta)} · cada «tienda» cuenta una vez por despacho; los cancelados y rechazados no entran en los porcentajes
          {!!k?.excluidos && ` (${k.excluidos} fuera)`}. {hayFiltros ? 'Con filtros: solo se cuentan las unidades y tiendas que cumplen.' : ''}
        </Typography>
        {d.por_consultar > 0 && <Alert severity="warning" sx={{ mb: 1, py: 0 }}>{d.por_consultar} despacho(s) creados en Siesa aún sin entregar: su avance es el de la última consulta. Pulsa «Actualizar estados» para ponerlos al día.</Alert>}

        <Stack direction="row" useFlexGap sx={{ flexWrap: 'wrap', gap: 1, mb: 1.5 }}>
          <Kpi titulo="Despachos" valor={n0(k.despachos)} sub={`${n0(k.tiendas)} tiendas-despacho`} />
          <Kpi titulo="% entregado" valor={pc(k.pct_entregado)} sub={`${n0(k.entregadas)} de ${n0(k.tiendas)}`} ayuda="Tiendas que ya recibieron, sobre el total de tiendas despachadas en el periodo" />
          <Kpi titulo="% con novedad" valor={pc(k.pct_novedad)} sub={`${n0(k.novedades)} tiendas`} ayuda="Tiendas con alguna novedad reportada por logística" />
          <Kpi titulo="Días a entrega" valor={k.dias_entrega == null ? '—' : String(k.dias_entrega).replace('.', ',')} sub="promedio, de las entregadas" ayuda="Desde la fecha del despacho hasta la fecha de entrega, promedio de las tiendas ya entregadas" />
          <Kpi titulo="Unidades" valor={n0(k.unidades)} />
          <Kpi titulo="Valor al costo" valor={pesos(k.valor)} />
        </Stack>

        <Typography variant="subtitle2" sx={{ fontWeight: 700, mb: 0.5 }}>Estado en Siesa y logística <Typography component="span" variant="caption" color="text.secondary">(clic en una tarjeta para filtrar la lista)</Typography></Typography>
        <Stack direction="row" useFlexGap sx={{ flexWrap: 'wrap', gap: 1, mb: 1 }}>
          {d.etapas.filter((e: any) => e.n > 0 || e.etapa >= 0).map((e: any) => {
            const on = etapa === e.etapa
            return (
              <Paper key={e.etapa} variant="outlined" onClick={() => setEtapa(on ? null : e.etapa)}
                sx={{ p: 1.25, minWidth: 128, flex: '1 1 128px', cursor: 'pointer', borderRadius: 2, borderLeft: `5px solid ${COLOR_ETAPA[e.etapa]}`, bgcolor: on ? 'action.selected' : '#fff', opacity: e.n ? 1 : 0.55, '&:hover': { bgcolor: 'action.hover' } }}>
                <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600 }}>{e.txt}</Typography>
                <Typography sx={{ fontSize: 24, fontWeight: 700, lineHeight: 1.2 }}>{n0(e.n)}</Typography>
                <Typography variant="caption" color="text.secondary">{pc(e.pct)} de la semana</Typography>
              </Paper>)
          })}
        </Stack>

        <Stack direction="row" spacing={1} sx={{ mb: 1, flexWrap: 'wrap', rowGap: 0.5, alignItems: 'center' }}>
          <Typography variant="caption" color="text.secondary">Estado del envío:</Typography>
          {Object.entries(d.estados).map(([e, n]) => (
            <Chip key={e} size="small" clickable color={ESTADO[e]?.color} variant={estado === e ? 'filled' : 'outlined'} label={`${ESTADO[e]?.txt ?? e}: ${n}`} onClick={() => setEstado(estado === e ? '' : e)} />))}
        </Stack>

        <Table size="small">
          <TableHead><TableRow>
            <TableCell>Referencia</TableCell><TableCell>Fecha</TableCell><TableCell>Estado</TableCell><TableCell>Siesa</TableCell><TableCell>Avance</TableCell>
            <TableCell align="right">Tiendas</TableCell><TableCell align="right">Entregadas</TableCell><TableCell align="right">Unidades</TableCell><TableCell align="right">Valor</TableCell></TableRow></TableHead>
          <TableBody>
            {d.envios.map((e: any) => (
              <TableRow key={e.id} hover sx={{ cursor: 'pointer', opacity: e.cuenta ? 1 : 0.6 }} onClick={() => ver(e.id)}>
                <TableCell><Button size="small">{e.referencia}</Button></TableCell>
                <TableCell sx={{ whiteSpace: 'nowrap' }}>{e.fecha ? corto(e.fecha) : ''}</TableCell>
                <TableCell><Chip size="small" color={ESTADO[e.estado]?.color} label={ESTADO[e.estado]?.txt ?? e.estado} /></TableCell>
                <TableCell>{e.siesa_consecutivo ?? ''}</TableCell>
                <TableCell sx={{ minWidth: 300 }}>
                  {e.cuenta && <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                    <Box sx={{ flex: 1, minWidth: 130, display: 'grid', gap: 0.5 }}>
                      {[{ n: e.empacadas, t: 'empacadas (ya tienen traslado)', c: 'warning' as const, l: 'Emp.' }, { n: e.despachadas, t: 'despachadas', c: 'info' as const, l: 'Desp.' }, { n: e.entregadas, t: 'entregadas', c: 'success' as const, l: 'Entr.' }].map(b => (
                        <Tooltip key={b.l} title={`${b.n} de ${e.tiendas} tiendas ${b.t}`}>
                          <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75 }}>
                            <Typography variant="caption" color="text.secondary" sx={{ width: 34 }}>{b.l}</Typography>
                            <LinearProgress variant="determinate" value={e.tiendas ? (100 * b.n) / e.tiendas : 0} color={b.c} sx={{ height: 7, borderRadius: 4, flex: 1 }} />
                            <Typography variant="caption" sx={{ fontWeight: 600, width: 36, textAlign: 'right' }}>{e.tiendas ? Math.round((100 * b.n) / e.tiendas) : 0} %</Typography>
                          </Box>
                        </Tooltip>))}
                    </Box>
                    <Chip size="small" variant="outlined" sx={{ borderColor: COLOR_ETAPA[e.etapa], color: COLOR_ETAPA[e.etapa], fontWeight: 600 }} label={e.etapa_txt} />
                    {e.novedades > 0 && <Chip size="small" color="error" label={`Novedad ${e.novedades}`} />}
                  </Box>}
                </TableCell>
                <TableCell align="right">{e.tiendas}</TableCell>
                <TableCell align="right">{e.entregadas}</TableCell>
                <TableCell align="right">{n0(e.unidades)}</TableCell>
                <TableCell align="right">{pesos(e.valor)}</TableCell>
              </TableRow>))}
            {!d.envios.length && <TableRow><TableCell colSpan={9}><Typography color="text.secondary">No hay despachos en este periodo con esos filtros.</Typography></TableCell></TableRow>}
          </TableBody>
        </Table>
        {d.truncado && <Alert severity="info" sx={{ mt: 1 }}>La lista muestra los {d.envios.length} más recientes de {d.total_lista}. Acota con los filtros para ver el resto.</Alert>}
      </Box>}

      <Dialog open={!!det} onClose={() => setDet(null)} maxWidth="lg" fullWidth>
        <DialogTitle>{det?.referencia} {det && <Chip size="small" sx={{ ml: 1 }} color={ESTADO[det.estado]?.color} label={ESTADO[det.estado]?.txt ?? det.estado} />}</DialogTitle>
        <DialogContent>
          {det?.nota && <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>{det.nota}</Typography>}
          {det?.mensaje && det.estado !== 'creada' && <Alert severity={det.estado === 'error' ? 'error' : 'info'} sx={{ mb: 1 }}>{det.mensaje}</Alert>}
          {det && <Progreso s={det.seguimiento} cargando={cargandoDet} onActualizar={() => consultarUno(det.id)} />}
          {det && <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }}>{(det.tiendas ?? []).map((t: any) => `${t.bodega_id}: ${n0(t.unidades)} u`).join(' · ')}</Typography>}
          {det && <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, flexWrap: 'wrap', mt: 1 }}>
            <Typography variant="body2" color="text.secondary">{n0(det.n_lineas)} líneas · {n0(det.unidades)} unidades en {(det.tiendas ?? []).length} tiendas</Typography>
            <Button variant="outlined" size="small" startIcon={bajandoXls ? <CircularProgress size={16} /> : <Download />} disabled={bajandoXls} onClick={() => excelDetalle(det)}>Descargar items en Excel</Button>
          </Box>}
          {errXls && <Alert severity="error" sx={{ mt: 1 }} onClose={() => setErrXls('')}>{errXls}</Alert>}
        </DialogContent>
        <DialogActions><Button onClick={() => setDet(null)}>Cerrar</Button></DialogActions>
      </Dialog>
    </Box>)
}
