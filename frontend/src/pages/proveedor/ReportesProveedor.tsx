import { useEffect, useMemo, useState } from 'react'
import { Alert, Autocomplete, Box, Button, Chip, MenuItem, ToggleButton, useMediaQuery, CircularProgress, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, Paper, Stack, Switch, Table, TableBody, TableCell, TableHead, TableRow, TableSortLabel, TextField, Typography } from '@mui/material'
import Download from '@mui/icons-material/Download'
import { api, bajar } from '../../api'
import { useDebouncedValue } from '../../hooks'
import { Kpi, Lineas, COLOR, MM, ent, mesLargo } from '../../reportes/comun'
import theme from '../../theme'

// Los cuatro reportes del portal de proveedor. Todos piden la empresa y (opcional) un recorte de laboratorios; el servidor siempre aplica SUS laboratorios.
type Lab = { codigo: string; nombre: string }
type Col = { k: string; h: string; align?: 'right'; fmt?: (v: any, r: any) => any }
const MAX_FILAS = 500
const pesos = (v: any) => v == null ? '' : '$' + Math.round(Number(v)).toLocaleString('es-CO')
const pc = (v: any) => v == null ? '—' : (Number(v) * 100).toLocaleString('es-CO', { maximumFractionDigits: 1 }) + ' %'
const dec = (v: any) => v == null ? '' : Number(v).toLocaleString('es-CO', { maximumFractionDigits: 1 })
const fecha = (v: any) => v ? String(v).slice(0, 10) : ''
const aaaamm = (m: string) => m.replace('-', '')               // 2026-10 -> 202610
const aMes = (p: string) => p ? `${p.slice(0, 4)}-${p.slice(4)}` : ''
const hoy = new Date()
const MES_HOY = `${hoy.getFullYear()}-${String(hoy.getMonth() + 1).padStart(2, '0')}`
const MES_12 = (() => { const d = new Date(hoy.getFullYear(), hoy.getMonth() - 11, 1); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}` })()
const MES_CERRADO = (() => { const d = new Date(hoy.getFullYear(), hoy.getMonth() - 1, 1); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}` })()

// Orden al hacer clic en el encabezado: ascendente, descendente y sin orden. Numeros como numeros, texto con acentos y numeracion natural, vacios siempre al final.
function comparar(a: any, b: any): number {
  const na = a == null || a === '', nb = b == null || b === ''
  if (na || nb) return na === nb ? 0 : na ? 1 : -1
  if (typeof a === 'number' && typeof b === 'number') return a - b
  return String(a).localeCompare(String(b), 'es', { numeric: true, sensitivity: 'base' })
}

function TablaSimple({ cols, filas: todas, onFila, vacio }: { cols: Col[]; filas: any[]; onFila?: (r: any) => void; vacio?: string }) {
  const [orden, setOrden] = useState<{ k: string; dir: 'asc' | 'desc' } | null>(null)
  const activo = orden && cols.some(c => c.k === orden.k) ? orden : null
  const filas = useMemo(() => {
    if (!activo) return todas
    const sg = activo.dir === 'asc' ? 1 : -1
    return [...todas].sort((x, y) => {
      const a = x[activo.k], b = y[activo.k]
      const vacio = (v: any) => v == null || v === ''
      return vacio(a) || vacio(b) ? comparar(a, b) : sg * comparar(a, b)      // los vacios van al final en ambos sentidos
    })
  }, [todas, activo?.k, activo?.dir])
  const clic = (k: string) => setOrden(o => !o || o.k !== k ? { k, dir: 'asc' } : o.dir === 'asc' ? { k, dir: 'desc' } : null)
  const celular = useMediaQuery(theme.breakpoints.down('sm'))
  const [cuantas, setCuantas] = useState(30)
  if (celular) {
    // En el celular una tabla de 6-10 columnas no cabe: cada fila es una tarjeta (la primera columna de titulo, el resto en dos columnas) y el orden se elige en un selector.
    const c0 = cols[0]; const c1 = cols.length > 1 && cols[1].k === 'descripcion' ? cols[1] : null
    const campos = cols.slice(c1 ? 2 : 1)
    const tope = Math.min(MAX_FILAS, cuantas)
    return (
      <Box>
        <Stack direction="row" spacing={1} sx={{ mb: 1, alignItems: 'center' }}>
          <TextField select size="small" label="Ordenar por" value={activo?.k ?? ''} onChange={e => setOrden(e.target.value ? { k: e.target.value, dir: orden?.dir ?? 'asc' } : null)} sx={{ flex: 1, minWidth: 0 }}>
            <MenuItem value="">Sin orden</MenuItem>{cols.map(c => <MenuItem key={c.k} value={c.k}>{c.h}</MenuItem>)}
          </TextField>
          <ToggleButton size="small" value="dir" selected={activo?.dir === 'desc'} disabled={!activo} onChange={() => activo && setOrden({ k: activo.k, dir: activo.dir === 'asc' ? 'desc' : 'asc' })} sx={{ textTransform: 'none', whiteSpace: 'nowrap', height: 40 }}>
            {activo?.dir === 'desc' ? '↓ Mayor a menor' : '↑ Menor a mayor'}</ToggleButton>
        </Stack>
        <Box sx={{ display: 'grid', gap: 1, gridTemplateColumns: 'minmax(0, 1fr)' }}>
          {filas.slice(0, tope).map((r, i) => (
            <Paper key={i} variant="outlined" onClick={onFila ? () => onFila(r) : undefined} sx={{ p: 1.25, cursor: onFila ? 'pointer' : 'default', minWidth: 0, '&:active': onFila ? { bgcolor: '#f0f3e8' } : {} }}>
              <Typography sx={{ fontWeight: 700, overflowWrap: 'anywhere' }}>{c0.fmt ? c0.fmt(r[c0.k], r) : r[c0.k]}</Typography>
              {c1 && <Typography variant="body2" color="text.secondary" sx={{ mb: .75, overflowWrap: 'anywhere' }}>{c1.fmt ? c1.fmt(r[c1.k], r) : r[c1.k]}</Typography>}
              <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', columnGap: 1.5, rowGap: .5, mt: c1 ? 0 : .5 }}>
                {campos.map(c => (
                  <Box key={c.k} sx={{ minWidth: 0 }}>
                    <Typography variant="caption" color="text.secondary" sx={{ display: 'block', lineHeight: 1.2 }}>{c.h}</Typography>
                    <Typography variant="body2" component="div" sx={{ fontWeight: 600, overflowWrap: 'anywhere', minHeight: 20 }}>{c.fmt ? c.fmt(r[c.k], r) : r[c.k]}</Typography>
                  </Box>))}
              </Box>
            </Paper>))}
          {!filas.length && <Typography color="text.secondary" sx={{ p: 1 }}>{vacio ?? 'Sin datos con estos filtros.'}</Typography>}
        </Box>
        {filas.length > tope && (
          <Button fullWidth variant="outlined" size="small" sx={{ mt: 1 }} onClick={() => setCuantas(n => n + 30)}>
            {`Ver más (${tope.toLocaleString('es-CO')} de ${filas.length.toLocaleString('es-CO')})`}</Button>)}
        {filas.length > MAX_FILAS && tope >= MAX_FILAS && <Alert severity="info" sx={{ mt: 1 }}>Se muestran {MAX_FILAS} de {filas.length.toLocaleString('es-CO')} filas. El Excel trae todas.</Alert>}
      </Box>)
  }
  return (
    <Paper variant="outlined" sx={{ overflow: 'auto', maxHeight: 520 }}>
      <Table size="small" stickyHeader>
        <TableHead><TableRow>{cols.map(c => <TableCell key={c.k} align={c.align} sx={{ fontWeight: 700, whiteSpace: 'nowrap' }} sortDirection={activo?.k === c.k ? activo.dir : false}>
          <TableSortLabel active={activo?.k === c.k} direction={activo?.k === c.k ? activo.dir : 'asc'} onClick={() => clic(c.k)}>{c.h}</TableSortLabel></TableCell>)}</TableRow></TableHead>
        <TableBody>
          {filas.slice(0, MAX_FILAS).map((r, i) => (
            <TableRow key={i} hover={!!onFila} sx={{ cursor: onFila ? 'pointer' : 'default' }} onClick={onFila ? () => onFila(r) : undefined}>
              {cols.map(c => <TableCell key={c.k} align={c.align} sx={{ whiteSpace: c.align ? 'nowrap' : 'normal' }}>{c.fmt ? c.fmt(r[c.k], r) : r[c.k]}</TableCell>)}
            </TableRow>))}
          {!filas.length && <TableRow><TableCell colSpan={cols.length}><Typography color="text.secondary">{vacio ?? 'Sin datos con estos filtros.'}</Typography></TableCell></TableRow>}
        </TableBody>
      </Table>
      {filas.length > MAX_FILAS && <Alert severity="info" sx={{ borderRadius: 0 }}>Se muestran {MAX_FILAS} de {filas.length.toLocaleString('es-CO')} filas{activo ? ' (ordenadas)' : ''}. El Excel trae todas.</Alert>}
    </Paper>)
}

export function Reporte({ tipo, empresa, labs, sel, setSel }: { tipo: string; empresa: string; labs: Lab[]; verCostos?: boolean; sel: string[]; setSel: (v: string[]) => void }) {
  const conPeriodo = tipo !== 'inventario'
  const [desde, setDesde] = useState(tipo === 'consignacion' ? MES_CERRADO : MES_12)
  const [hasta, setHasta] = useState(tipo === 'consignacion' ? MES_CERRADO : MES_HOY)
  const [qTxt, setQTxt] = useState(''); const q = useDebouncedValue(qTxt.trim(), 500)
  const [canal, setCanal] = useState(''); const [conStock, setConStock] = useState(false); const [soloVentas, setSoloVentas] = useState(false)
  const [d, setD] = useState<any>(null); const [cargando, setCargando] = useState(false); const [err, setErr] = useState(''); const [bajando, setBajando] = useState(false)
  const [tiendas, setTiendas] = useState<any>(null)

  const qs = useMemo(() => {
    const p = new URLSearchParams({ empresa })
    if (conPeriodo && desde) p.set('desde', aaaamm(desde))
    if (conPeriodo && hasta) p.set('hasta', aaaamm(hasta))
    if (sel.length) p.set('labs', sel.join(','))
    if (q) p.set('q', q)
    if (tipo === 'ventas' && canal) p.set('canal', canal)
    if (tipo === 'inventario' && conStock) p.set('solo_con_stock', 'true')
    if (tipo === 'consignacion' && soloVentas) p.set('solo_ventas', 'true')
    return p.toString()
  }, [empresa, desde, hasta, sel, q, canal, conStock, soloVentas, tipo, conPeriodo])

  useEffect(() => {
    let vigente = true
    setCargando(true); setErr('')
    api(`/proveedor/${tipo}?${qs}`).then(r => { if (vigente) setD(r) }).catch((x: any) => { if (vigente) setErr(x.message) }).finally(() => { if (vigente) setCargando(false) })
    return () => { vigente = false }
  }, [tipo, qs])

  const excel = async () => {
    setBajando(true); setErr('')
    try { await bajar(`/proveedor/${tipo}/excel?${qs}`, `${tipo}.xlsx`) } catch (x: any) { setErr(x.message) } finally { setBajando(false) }
  }
  const verTiendas = async (r: any) => {
    try { setTiendas({ ...r, ...(await api(`/proveedor/inventario/tiendas?empresa=${empresa}&producto_id=${encodeURIComponent(r.producto_id)}`)) }) } catch (x: any) { setErr(x.message) }
  }
  const k = d?.kpis

  return (
    <Box>
      <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 1, mb: 1.5, alignItems: 'center' }}>
        {conPeriodo && <>
          <TextField size="small" type="month" label="Desde" value={desde} onChange={e => e.target.value && setDesde(e.target.value)} sx={{ width: { xs: 'calc(50% - 4px)', sm: 160 } }} slotProps={{ inputLabel: { shrink: true } }} />
          <TextField size="small" type="month" label="Hasta" value={hasta} onChange={e => e.target.value && setHasta(e.target.value)} sx={{ width: { xs: 'calc(50% - 4px)', sm: 160 } }} slotProps={{ inputLabel: { shrink: true } }} />
        </>}
        {labs.length > 1 && <Autocomplete multiple size="small" sx={{ width: { xs: '100%', sm: 'auto' }, minWidth: { sm: 240 }, maxWidth: { sm: 420 } }} options={labs.map(l => l.codigo)} value={sel} onChange={(_, v) => setSel(v)} limitTags={2}
          getOptionLabel={o => { const l = labs.find(x => x.codigo === o); return l?.nombre ? `${o} · ${l.nombre}` : o }} renderInput={p => <TextField {...p} label="Laboratorio" />} />}
        <TextField size="small" label="Referencia o descripción" value={qTxt} onChange={e => setQTxt(e.target.value)} sx={{ width: { xs: "100%", sm: 240 } }} autoComplete="off" />
        {tipo === 'ventas' && canal && <Chip label={`Canal: ${canal}`} onDelete={() => setCanal('')} />}
        {tipo === 'inventario' && <FormControlLabel control={<Switch size="small" checked={conStock} onChange={e => setConStock(e.target.checked)} />} label="Solo con existencia" />}
        {tipo === 'consignacion' && <FormControlLabel control={<Switch size="small" checked={soloVentas} onChange={e => setSoloVentas(e.target.checked)} />} label="Solo con ventas" />}
        <Box sx={{ flex: 1, display: { xs: 'none', sm: 'block' } }} />
        <Button variant="outlined" size="small" startIcon={bajando ? <CircularProgress size={14} /> : <Download />} onClick={excel} disabled={bajando || !d} sx={{ width: { xs: '100%', sm: 'auto' } }}>Descargar Excel</Button>
      </Stack>
      {err && <Alert severity="error" sx={{ mb: 1 }} onClose={() => setErr('')}>{err}</Alert>}
      {cargando && !d && <CircularProgress size={24} />}
      {d && <Box sx={{ opacity: cargando ? .55 : 1, display: 'grid', gap: 1.5, gridTemplateColumns: 'minmax(0, 1fr)' }}>
        {tipo === 'ventas' && <>
          <Stack direction="row" useFlexGap sx={{ gap: 1, flexWrap: 'wrap' }}>
            <Kpi titulo="Ítems con venta" valor={ent(k.items)} />
            <Kpi titulo="Unidades vendidas" valor={ent(k.unidades)} />
            <Kpi titulo="Venta neta" valor={MM(k.venta_neta)} sub={pesos(k.venta_neta)} ayuda="Valor facturado menos descuentos, sin costos ni márgenes" />
            <Kpi titulo="Venta prom. mensual" valor={MM(k.venta_mes)} sub={`${(+k.unidades_mes).toLocaleString('es-CO', { maximumFractionDigits: 0 })} und/mes · ${k.meses} meses`} ayuda="Total del periodo dividido entre los meses del rango (los meses sin venta cuentan como cero; el mes en curso cuenta completo)" />
          </Stack>
          <Paper variant="outlined" sx={{ p: { xs: 1, sm: 1.5 }, minWidth: 0, overflow: 'hidden' }}>
            <Typography sx={{ fontWeight: 700, mb: .5 }}>Venta neta por mes (millones)</Typography>
            <Lineas periodos={d.serie.map((s: any) => s.periodo)} series={[{ nombre: 'Venta neta', color: COLOR.azul, valores: d.serie.map((s: any) => s.venta_neta) }]} fmt={v => MM(v)} fmtEje={v => (v / 1e6).toLocaleString('es-CO', { maximumFractionDigits: 0 })} sinLeyenda />
          </Paper>
          <Typography sx={{ fontWeight: 700 }}>Por canal <Typography component="span" variant="caption" color="text.secondary">(clic para filtrar)</Typography></Typography>
          <TablaSimple onFila={r => setCanal(canal === r.grupo ? '' : r.grupo)} cols={[{ k: 'grupo', h: 'Canal', fmt: v => v || '(sin canal)' }, { k: 'items', h: 'Ítems', align: 'right', fmt: ent }, { k: 'unidades', h: 'Unidades', align: 'right', fmt: ent }, { k: 'venta_neta', h: 'Venta neta', align: 'right', fmt: pesos }]} filas={d.canales} />
          <Typography sx={{ fontWeight: 700 }}>Por producto</Typography>
          <TablaSimple cols={[{ k: 'producto_id', h: 'Referencia' }, { k: 'descripcion', h: 'Descripción' }, { k: 'laboratorio', h: 'Laboratorio' }, { k: 'unidades', h: 'Unidades', align: 'right', fmt: ent }, { k: 'venta_neta', h: 'Venta neta', align: 'right', fmt: pesos }, { k: 'unidades_mes', h: 'Und prom. mensual', align: 'right', fmt: v => (+v).toLocaleString('es-CO', { maximumFractionDigits: 1 }) }, { k: 'venta_mes', h: 'Venta prom. mensual', align: 'right', fmt: pesos }]} filas={d.filas} />
          {d.actualizado && <Typography variant="caption" color="text.secondary">Ventas actualizadas al {fecha(d.actualizado)}.</Typography>}
        </>}

        {tipo === 'inventario' && <>
          <Stack direction="row" useFlexGap sx={{ gap: 1, flexWrap: 'wrap' }}>
            <Kpi titulo="Ítems" valor={ent(k.items)} />
            <Kpi titulo="Inventario CEDI" valor={ent(k.cedi)} />
            <Kpi titulo="Inventario en tiendas" valor={ent(k.tiendas)} />
            <Kpi titulo="Total" valor={ent(k.total)} />
            <Kpi titulo="Sin existencia" valor={ent(k.sin_stock)} sub="con rotación" ayuda="Ítems sin unidades en CEDI ni tiendas que sí tienen ventas" />
          </Stack>
          <TablaSimple onFila={verTiendas} cols={[{ k: 'producto_id', h: 'Referencia' }, { k: 'descripcion', h: 'Descripción' }, { k: 'laboratorio', h: 'Laboratorio' }, { k: 'cedi', h: 'CEDI', align: 'right', fmt: ent },
            { k: 'tiendas', h: 'Tiendas', align: 'right', fmt: ent }, { k: 'total', h: 'Total', align: 'right', fmt: ent }, { k: 'rotacion', h: 'Rotación (uds/mes)', align: 'right', fmt: dec },
            { k: 'dias_cobertura', h: 'Días de cobertura', align: 'right', fmt: (v, r) => v == null ? '' : <Chip size="small" color={r.total <= 0 ? 'error' : v < 15 ? 'warning' : 'default'} label={dec(v)} /> }]} filas={d.filas} />
          <Typography variant="caption" color="text.secondary">Clic en un ítem para ver su inventario por tienda.{d.corte ? ` Inventario al ${d.corte}.` : ''}</Typography>
        </>}

        {tipo === 'oc' && <>
          <Stack direction="row" useFlexGap sx={{ gap: 1, flexWrap: 'wrap' }}>
            <Kpi titulo="OC por recibir" valor={ent(k.ocs)} sub={`${ent(k.pendientes)} líneas · ${ent(k.unidades)} uds`} />
            <Kpi titulo="Líneas atrasadas" valor={ent(k.atrasadas)} ayuda="Pendientes cuya fecha esperada ya pasó" />
            <Kpi titulo="OTIF" valor={pc(k.otif)} sub={`${ent(k.lineas)} líneas en el periodo`} ayuda="Líneas de OC que llegaron a tiempo y completas" />
            <Kpi titulo="A tiempo" valor={pc(k.ontime)} />
            <Kpi titulo="Completas" valor={pc(k.infull)} />
          </Stack>
          <Typography sx={{ fontWeight: 700 }}>Pendientes por recibir</Typography>
          <TablaSimple cols={[{ k: 'documento', h: 'Orden' }, { k: 'producto_id', h: 'Referencia' }, { k: 'descripcion', h: 'Descripción' }, { k: 'cantidad', h: 'Cantidad', align: 'right', fmt: ent }, { k: 'fecha_oc', h: 'Fecha OC', fmt: fecha },
            { k: 'fecha_esperada', h: 'Fecha esperada', fmt: fecha }, { k: 'dias_atraso', h: 'Atraso (días)', align: 'right', fmt: v => v > 0 ? <Chip size="small" color="warning" label={v} /> : '' }]} filas={d.pendientes} vacio="No tienes órdenes pendientes por recibir." />
          <Typography sx={{ fontWeight: 700 }}>Cumplimiento por mes</Typography>
          <TablaSimple cols={[{ k: 'periodo', h: 'Mes', fmt: v => mesLargo(v) }, { k: 'otif', h: 'OTIF', align: 'right', fmt: pc }, { k: 'ontime', h: 'A tiempo', align: 'right', fmt: pc }, { k: 'infull', h: 'Completas', align: 'right', fmt: pc }, { k: 'lineas', h: 'Líneas', align: 'right', fmt: ent }]} filas={d.serie} />
          <Typography sx={{ fontWeight: 700 }}>Detalle de las líneas</Typography>
          <TablaSimple cols={[{ k: 'oc', h: 'Orden' }, { k: 'producto_id', h: 'Referencia' }, { k: 'descripcion', h: 'Descripción' }, { k: 'fecha_oc', h: 'Fecha OC', fmt: fecha }, { k: 'fecha_pactada', h: 'Pactada', fmt: fecha },
            { k: 'fecha_entrada', h: 'Entrada', fmt: fecha }, { k: 'pedida', h: 'Pedida', align: 'right', fmt: ent }, { k: 'entrada', h: 'Recibida', align: 'right', fmt: ent },
            { k: 'a_tiempo', h: 'A tiempo', fmt: v => v == null ? '' : v ? 'Sí' : 'No' }, { k: 'completa', h: 'Completa', fmt: v => v == null ? '' : v ? 'Sí' : 'No' }]} filas={d.lineas} />
        </>}

        {tipo === 'consignacion' && <>
          <Alert severity="info" sx={{ py: 0 }}>Mercancía en consignación: ventas del periodo ({aMes(aaaamm(desde))} a {aMes(aaaamm(hasta))}) e inventario actual (CEDI + tiendas).</Alert>
          <Stack direction="row" useFlexGap sx={{ gap: 1, flexWrap: 'wrap' }}>
            <Kpi titulo="Ítems" valor={ent(k.items)} sub={`${ent(k.con_ventas)} con ventas`} />
            <Kpi titulo="Unidades vendidas" valor={ent(k.unidades)} />
            <Kpi titulo="Inventario" valor={ent(k.inventario)} />
            {d.con_costos && <><Kpi titulo="Costo total" valor={pesos(k.costo_total)} /><Kpi titulo="IVA total" valor={pesos(k.iva_total)} /><Kpi titulo="Total" valor={pesos(k.total)} /></>}
          </Stack>
          <TablaSimple cols={[{ k: 'producto_id', h: 'Referencia' }, { k: 'descripcion', h: 'Descripción' }, { k: 'laboratorio', h: 'Laboratorio' }, { k: 'ventas', h: 'Ventas (uds)', align: 'right', fmt: ent }, { k: 'inventario', h: 'Inventario', align: 'right', fmt: ent },
            ...(d.con_costos ? [{ k: 'costo', h: 'Costo', align: 'right' as const, fmt: pesos }, { k: 'iva_tasa', h: 'IVA %', align: 'right' as const, fmt: dec }, { k: 'costo_total', h: 'Costo total', align: 'right' as const, fmt: pesos },
              { k: 'iva_total', h: 'IVA total', align: 'right' as const, fmt: pesos }, { k: 'total', h: 'Total', align: 'right' as const, fmt: pesos }] : [])]} filas={d.filas} />
        </>}
      </Box>}

      <Dialog open={!!tiendas} onClose={() => setTiendas(null)} maxWidth="xs" fullWidth>
        <DialogTitle>{tiendas?.producto_id} · {tiendas?.descripcion}</DialogTitle>
        <DialogContent>
          <Table size="small"><TableHead><TableRow><TableCell>Tienda</TableCell><TableCell align="right">Disponible</TableCell></TableRow></TableHead>
            <TableBody>{(tiendas?.filas ?? []).map((r: any) => <TableRow key={r.bodega_id}><TableCell>{r.tienda || r.bodega_id}</TableCell><TableCell align="right">{ent(r.disponible)}</TableCell></TableRow>)}
              {!(tiendas?.filas ?? []).length && <TableRow><TableCell colSpan={2}><Typography color="text.secondary">Sin existencia en tiendas.</Typography></TableCell></TableRow>}</TableBody></Table>
        </DialogContent>
        <DialogActions><Button onClick={() => setTiendas(null)}>Cerrar</Button></DialogActions>
      </Dialog>
    </Box>)
}
