import { useMemo, useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { Alert, Box, Button, CircularProgress, FormControlLabel, MenuItem, Switch, TextField, Typography } from '@mui/material'
import { ColDef } from 'ag-grid-community'
import Tabla from '../Tabla'
import { api, bajar } from '../api'
import { Actualizacion, AvisoEmpresa, BarraFiltros, Kpi, MM, ent, mesLargo, pesos, useFiltros } from '../reportes/comun'
import { useDocumentTitle } from '../hooks'

const pesos2 = (v: any) => v == null ? '' : '$' + Number(v).toLocaleString('es-CO', { maximumFractionDigits: 2 })
// último mes calendario completo (AAAAMM): el periodo por defecto
const mesCerrado = () => { const h = new Date(); const t = h.getFullYear() * 12 + h.getMonth() - 1; return `${Math.floor(t / 12)}${String((t % 12) + 1).padStart(2, '0')}` }
const rangoMeses = (a: string, b: string) => { const r: string[] = []; let t = Number(a.slice(0, 4)) * 12 + Number(a.slice(4)) - 1; const fin = Number(b.slice(0, 4)) * 12 + Number(b.slice(4)) - 1; for (; t <= fin && r.length < 400; t++) r.push(`${Math.floor(t / 12)}${String((t % 12) + 1).padStart(2, '0')}`); return r }

/** Informe de consignación: lo marcado en consignación (plan 007 / criterio 0001), sus ventas del periodo y su inventario de hoy. El Excel sale con los mismos filtros. */
export default function ReporteConsignacion() {
  useDocumentTitle('Informe consignación')
  const { op, f, setF, qs, err, recargarOpciones } = useFiltros('consignacion')
  const cerrado = useMemo(mesCerrado, [])
  const [desde, setDesde] = useState(cerrado), [hasta, setHasta] = useState(cerrado)
  const [soloVentas, setSoloVentas] = useState(false)
  const [bajando, setBajando] = useState(false), [errExcel, setErrExcel] = useState('')
  // los filtros usuales sin su periodo (esta pantalla tiene el suyo: por defecto el mes cerrado)
  const qsInf = useMemo(() => {
    const p = new URLSearchParams(qs); p.delete('desde'); p.delete('hasta')
    p.set('desde', desde); p.set('hasta', hasta); if (soloVentas) p.set('solo_ventas', 'true')
    return p.toString()
  }, [qs, desde, hasta, soloVentas])
  const q = useQuery({ queryKey: ['rep-consignacion', qsInf], queryFn: () => api(`/compras/reportes/consignacion?${qsInf}`), enabled: !!f, placeholderData: keepPreviousData })
  const d: any = q.data ?? null
  const cargando = q.isFetching
  const e2 = q.error ? String((q.error as Error)?.message || q.error) : ''
  const excel = async () => {
    setBajando(true); setErrExcel('')
    try { await bajar(`/compras/reportes/consignacion/excel?${qsInf}`, `Informe_Consignacion_${desde === hasta ? desde : desde + '-' + hasta}.xlsx`) }
    catch (e: any) { setErrExcel(String(e?.message || e)) } finally { setBajando(false) }
  }
  const num = (campo: string, titulo: string, fmt: (v: any) => string, ancho = 115, tip?: string): ColDef => ({ field: campo, headerName: titulo, type: 'numericColumn', width: ancho, filter: 'agNumberColumnFilter', headerTooltip: tip, valueFormatter: (p: any) => fmt(p.value) })
  const cols: ColDef[] = useMemo(() => [
    { field: 'producto_id', headerName: 'Referencia', width: 105, pinned: 'left', filter: true },
    { field: 'descripcion', headerName: 'Descripción', width: 300, pinned: 'left', filter: true },
    num('iva_tasa', 'IVA', v => v == null ? '' : Number(v).toLocaleString('es-CO', { maximumFractionDigits: 2 }) + ' %', 80),
    num('cantidad', 'Ventas', ent, 95, 'Unidades vendidas en el periodo (las devoluciones restan)'),
    num('costo', 'Costo', pesos2, 110, 'Costo de compra: manual > cotización de Siesa > última compra > costo promedio'),
    num('costo_total', 'Costo x und', pesos, 130, 'Costo × ventas'),
    num('iva_und', 'IVA x und', pesos2, 115, 'Costo × tarifa de IVA'),
    num('iva_total', 'IVA total', pesos, 120, 'IVA x und × ventas'),
    num('total', 'Total', pesos, 130, 'Costo x und + IVA total'),
    num('inventario', 'Inventario', ent, 105, 'Existencia actual en todas las bodegas, leída de Siesa (igual a «Existencia a la fecha por bodega»)'),
    num('disp_ddmrp', 'Disp. DDMRP', ent, 110, 'Solo informativo: lo disponible para el modelo (CEDI en ubicaciones comprometibles + tiendas, menos lo comprometido). No es lo que se reporta al proveedor'),
    { field: 'laboratorio', headerName: 'Laboratorio', width: 200, filter: true },
    { field: 'razon_social', headerName: 'Razón social', width: 260, filter: true },
  ], [])
  const k = d?.kpis
  const total = k ? [{ descripcion: 'Total', cantidad: k.unidades, costo_total: k.costo_total, iva_total: k.iva_total, total: k.total, inventario: k.inventario }] : []
  if (err) return <Alert severity="error">{err}</Alert>
  if (!op || !f) return <Box sx={{ display: 'grid', placeItems: 'center', height: '40vh' }}><CircularProgress /></Box>
  const periodos = op.periodo_min && op.periodo_max ? rangoMeses(op.periodo_min, op.periodo_max > cerrado ? op.periodo_max : cerrado) : [cerrado]
  const periodoExtra = (
    <>
      <TextField select size="small" label="Desde" value={desde} onChange={e => { setDesde(e.target.value); if (e.target.value > hasta) setHasta(e.target.value) }} sx={{ width: 110 }}>
        {periodos.map(p => <MenuItem key={p} value={p}>{mesLargo(p)}</MenuItem>)}</TextField>
      <TextField select size="small" label="Hasta" value={hasta} onChange={e => { setHasta(e.target.value); if (e.target.value < desde) setDesde(e.target.value) }} sx={{ width: 110 }}>
        {periodos.map(p => <MenuItem key={p} value={p}>{mesLargo(p)}</MenuItem>)}</TextField>
      <FormControlLabel control={<Switch size="small" checked={soloVentas} onChange={e => setSoloVentas(e.target.checked)} />} label="Solo con ventas" />
      <Button variant="contained" size="small" onClick={excel} disabled={bajando || !d?.filas?.length} sx={{ ml: 'auto' }}>{bajando ? 'Generando…' : 'Descargar Excel'}</Button>
    </>)
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 1.5, pb: 3 }}>
      <Box sx={{ display: 'flex', alignItems: 'baseline', gap: 2, flexWrap: 'wrap' }}>
        <Typography variant="h5" sx={{ fontWeight: 700 }}>Informe consignación</Typography>
        <Actualizacion op={op} sinBotones alTerminar={() => { recargarOpciones(); q.refetch() }} />
      </Box>
      <BarraFiltros op={op} f={f} setF={setF} sinPeriodo extra={periodoExtra} />
      <AvisoEmpresa op={op} />
      {(e2 || errExcel) && <Alert severity="error">{e2 || errExcel}</Alert>}
      {!!d && !d.filas.length && !cargando && <Alert severity="info">No hay productos en consignación con estos filtros y periodo.</Alert>}
      {!!d?.avisos?.length && <Alert severity="warning">{d.avisos.join(' · ')}</Alert>}
      {!!k?.sin_costo && <Alert severity="warning">{ent(k.sin_costo)} producto(s) sin costo: salen con costo 0 en el informe.</Alert>}
      <Box sx={{ display: 'flex', gap: 1.25, flexWrap: 'wrap', opacity: cargando ? .6 : 1 }}>
        <Kpi titulo="Productos" valor={k ? ent(k.items) : '…'} sub={k ? `${ent(k.con_ventas)} con ventas` : undefined} />
        <Kpi titulo="Unidades vendidas" valor={k ? ent(k.unidades) : '…'} />
        <Kpi titulo="Costo de lo vendido" valor={k ? MM(k.costo_total) : '…'} />
        <Kpi titulo="Total con IVA" valor={k ? MM(k.total) : '…'} sub="a facturar por el proveedor" />
        <Kpi titulo="Inventario (uds)" valor={k ? ent(k.inventario) : '…'} sub={k ? MM(k.inv_valor) + ' a costo' : undefined} />
      </Box>
      <Typography variant="caption" color="text.secondary">
        {d ? `Ventas de ${d.desde === d.hasta ? mesLargo(d.desde) : mesLargo(d.desde) + ' a ' + mesLargo(d.hasta)} · inventario al ${d.hoy} · ${ent(d.filas.length)} filas` : ''} · el Excel descarga lo filtrado
      </Typography>
      <Box className="ag-theme-quartz">
        <Tabla memoria="rep_consignacion" cargando={cargando} textoCargando="Cargando…" vacio="Sin productos en consignación" rowData={d?.filas || []} columnDefs={cols}
          pinnedBottomRowData={total} defaultColDef={{ resizable: true, sortable: true }} tooltipShowDelay={300}
          pagination paginationPageSize={100} paginationPageSizeSelector={[25, 50, 100, 200]} domLayout="autoHeight" />
      </Box>
    </Box>)
}
