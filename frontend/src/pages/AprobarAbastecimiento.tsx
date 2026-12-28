import { useEffect, useMemo, useRef, useState } from 'react'
import { ColDef, GridApi } from 'ag-grid-community'
import { Alert, Box, Button, Chip, Tab, Tabs, TextField, Typography } from '@mui/material'
import Tabla from '../Tabla'
import { api } from '../api'
import { useDocumentTitle } from '../hooks'
import { useEmpresa, NOMBRE_EMPRESA } from '../Empresa'

const COLOR_ESTADO: Record<string, string> = { pendiente: '#f9a825', aprobada: '#2e7d32', despachada: '#1565c0', rechazada: '#c62828', anulada: '#9e9e9e' }
const COLOR_ZONA: Record<string, string> = { ROJA: '#d32f2f', AMARILLA: '#f9a825', VERDE: '#2e7d32', AZUL: '#1976d2', NEGRA: '#212121', NO_APLICA: '#9e9e9e' }

/** Quien aprueba abastecimiento: ve lo pendiente por empresa con el estado de hoy (inventario, tránsito, días, zona del buffer, clase i-abc, sugerido nuestro) junto a lo pedido,
 *  cambia la cantidad o rechaza. Lo aprobado entra a la matriz de despacho como fila aprobada y sale una sola vez. */
export default function AprobarAbastecimiento() {
  useDocumentTitle('Aprobar abastecimiento')
  const { una } = useEmpresa()
  const [estado, setEstado] = useState('pendiente')
  const [filas, setFilas] = useState<any[]>([]); const [sel, setSel] = useState<any[]>([]); const [calculandoClase, setCalculandoClase] = useState(false)
  const [nota, setNota] = useState(''); const [cargando, setCargando] = useState(false); const [err, setErr] = useState(''); const [ok, setOk] = useState('')
  const grid = useRef<GridApi | null>(null)
  // la clase i-abc se pide aparte (la primera vez tras correr el motor tarda unos segundos): la lista sale ya y la columna se llena sola
  const completarClases = async (faltan: { empresa: string; bodega_id: string }[]) => {
    if (!faltan.length) return
    setCalculandoClase(true)
    try {
      const porEmp: Record<string, string[]> = {}
      faltan.forEach(f => { (porEmp[f.empresa] ||= []).push(f.bodega_id) })
      for (const [emp, bods] of Object.entries(porEmp)) {
        const r: Record<string, Record<string, string>> = await api(`/sugerir/clases?empresa=${emp}&bodegas=${encodeURIComponent(bods.join(','))}`)
        setFilas(prev => prev.map(f => f.empresa === emp && f.clase == null ? { ...f, clase: r[f.bodega_id]?.[f.producto_id] ?? null } : f))
      }
    } catch { /* la columna queda en «—» */ } finally { setCalculandoClase(false) }
  }
  const cargar = () => {
    setCargando(true); setErr('')
    api(`/sugerir/pendientes?estado=${estado}${una ? `&empresa=${una}` : ''}`).then((r: any) => { setFilas(r.filas); setSel([]); completarClases(r.clases_faltan ?? []) }).catch((e: any) => setErr(e.message)).finally(() => setCargando(false))
  }
  useEffect(cargar, [estado, una])  // eslint-disable-line react-hooks/exhaustive-deps

  const pend = sel.filter(s => s.estado === 'pendiente'); const aprob = sel.filter(s => s.estado === 'aprobada')
  const accionar = async (accion: 'aprobar' | 'rechazar' | 'anular') => {
    const lista = accion === 'anular' ? aprob : pend
    setErr(''); setOk('')
    const cantidades: Record<string, number> = {}
    if (accion === 'aprobar') lista.forEach(f => { cantidades[String(f.id)] = Number(f.cant_aprobar ?? f.cantidad_pedida) })
    try {
      const r: any = await api('/sugerir/resolver', { method: 'POST', body: JSON.stringify({ ids: lista.map(f => f.id), accion, cantidades, nota }) })
      setOk(accion === 'aprobar' ? `${r.resueltas} líneas aprobadas: ya están en la matriz de despacho como aprobadas` : accion === 'rechazar' ? `${r.resueltas} líneas rechazadas` : `${r.resueltas} líneas anuladas`)
      setNota(''); cargar(); window.dispatchEvent(new Event('solicitudes-cambio'))
    } catch (e: any) { setErr(e.message) }
  }
  const num = (p: any) => p.value == null ? '—' : Math.round(p.value).toLocaleString('es-CO')
  const cols: ColDef[] = useMemo(() => [
    { field: 'id', headerName: '#', width: 80, pinned: 'left', checkboxSelection: true, headerCheckboxSelection: true },
    { field: 'estado', headerName: 'Estado', width: 110, filter: true, cellRenderer: (p: any) => <Chip size="small" label={p.value} sx={{ bgcolor: COLOR_ESTADO[p.value] ?? '#999', color: '#fff', height: 20, fontSize: 11 }} /> },
    { field: 'empresa', headerName: 'Empresa', width: 90, filter: true, valueFormatter: p => NOMBRE_EMPRESA[p.value] ?? p.value },
    { field: 'tienda', headerName: 'Tienda', width: 190, filter: true, tooltipField: 'bodega_id' },
    { field: 'laboratorio_nombre', headerName: 'Laboratorio', width: 170, filter: true },
    { field: 'producto_id', headerName: 'Item', width: 95, filter: true },
    { field: 'descripcion', headerName: 'Descripción', width: 240, filter: true },
    { field: 'inventario', headerName: 'Inventario', width: 100, valueFormatter: num, type: 'rightAligned' },
    { field: 'en_transito', headerName: 'Tránsito', width: 95, valueFormatter: num, type: 'rightAligned' },
    { field: 'dias_inventario', headerName: 'Días inv.', width: 90, type: 'rightAligned', valueFormatter: p => p.value == null ? '—' : Number(p.value).toLocaleString('es-CO', { maximumFractionDigits: 1 }) },
    { field: 'venta_mensual', headerName: 'Venta mensual (prom. 3 m)', width: 150, valueFormatter: num, type: 'rightAligned' },
    { field: 'zona', headerName: 'Zona buffer', width: 110, filter: true, cellRenderer: (p: any) => p.value ? <span style={{ color: COLOR_ZONA[p.value] ?? '#555', fontWeight: 700 }}>{p.value}</span> : '—' },
    { field: 'clase', headerName: 'Clase i-abc', width: 100, filter: true, valueFormatter: p => p.value ?? (calculandoClase ? '…' : '—') },
    { field: 'sugerido', headerName: 'Sugerido nuestro', width: 120, valueFormatter: num, type: 'rightAligned' },
    { field: 'cantidad_pedida', headerName: 'Solicitado', width: 100, valueFormatter: num, type: 'rightAligned', cellStyle: { fontWeight: 700 } },
    { field: 'cant_aprobar', headerName: 'A aprobar', width: 105, type: 'rightAligned', editable: p => p.data.estado === 'pendiente', cellStyle: p => p.data.estado === 'pendiente' ? { background: '#fffde7' } : undefined,
      valueGetter: p => p.data.estado === 'pendiente' ? (p.data.cant_aprobar ?? p.data.cantidad_pedida) : p.data.cantidad_aprobada,
      valueSetter: p => { const v = Number(String(p.newValue).replace(',', '.')); if (!(v >= 0) || isNaN(v)) return false; p.data.cant_aprobar = v; return true } },
    { field: 'stock_cedi', headerName: 'Stock CEDI', width: 100, valueFormatter: num, type: 'rightAligned' },
    { field: 'solicitante_nombre', headerName: 'Solicitó', width: 170, filter: true, tooltipField: 'solicitante' },
    { field: 'creada', headerName: 'Fecha', width: 150, valueFormatter: p => p.value ? new Date(p.value).toLocaleString('es-CO', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '' },
    { field: 'nota', headerName: 'Nota de la solicitud', width: 220 },
    { field: 'resuelto_por', headerName: 'Resuelta por', width: 160 },
    { field: 'nota_resolucion', headerName: 'Nota de resolución', width: 200 },
  ], [calculandoClase])
  const total = filas.length
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', height: '100%', gap: 1.5, minHeight: 500 }}>
      <Typography variant="h6" sx={{ fontWeight: 700 }}>Aprobar abastecimiento {una ? `· ${NOMBRE_EMPRESA[una] ?? una}` : '· todas las empresas'}</Typography>
      <Tabs value={estado} onChange={(_, v) => setEstado(v)} sx={{ minHeight: 36 }}>
        {[['pendiente', 'Pendientes'], ['aprobada', 'Aprobadas (sin enviar)'], ['despachada', 'Despachadas'], ['rechazada', 'Rechazadas'], ['todas', 'Todas']].map(([v, t]) => <Tab key={v} value={v} label={t} sx={{ minHeight: 36 }} />)}
      </Tabs>
      {err && <Alert severity="error" onClose={() => setErr('')}>{err}</Alert>}
      {ok && <Alert severity="success" onClose={() => setOk('')}>{ok}</Alert>}
      <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
        <TextField size="small" label="Nota (opcional)" value={nota} onChange={e => setNota(e.target.value)} sx={{ minWidth: 260 }} />
        <Button size="small" variant="contained" color="success" disabled={!pend.length} onClick={() => accionar('aprobar')}>Aprobar ({pend.length})</Button>
        <Button size="small" variant="outlined" color="error" disabled={!pend.length} onClick={() => accionar('rechazar')}>Rechazar ({pend.length})</Button>
        <Button size="small" variant="outlined" color="warning" disabled={!aprob.length} onClick={() => accionar('anular')} title="Quita de la matriz lo aprobado que aún no se ha enviado">Anular aprobadas ({aprob.length})</Button>
        <Typography variant="caption" color="text.secondary">{total.toLocaleString()} líneas · la columna amarilla «A aprobar» se puede cambiar antes de aprobar</Typography>
      </Box>
      <Box className="ag-theme-quartz" sx={{ flex: 1, minHeight: 300 }}>
        <Tabla memoria="aprobar-abastecimiento" cargando={cargando} vacio="No hay solicitudes en esta vista" rowData={filas} columnDefs={cols} rowSelection="multiple" suppressRowClickSelection
          singleClickEdit stopEditingWhenCellsLoseFocus onGridReady={e => { grid.current = e.api }} onSelectionChanged={e => setSel(e.api.getSelectedRows())} defaultColDef={{ resizable: true, sortable: true }} />
      </Box>
    </Box>)
}
