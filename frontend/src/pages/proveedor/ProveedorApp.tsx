import { useEffect, useState } from 'react'
import { Alert, AppBar, Box, Button, Chip, CircularProgress, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, Select, Stack, Tab, Tabs, TextField, Toolbar, Tooltip, Typography } from '@mui/material'
import { api, getUser, logout, enPrueba, volverDeProveedor } from '../../api'
import { VERDE } from '../../theme'
import { Reporte } from './ReportesProveedor'

// Portal del proveedor: solo lectura, solo los laboratorios que le asignaron. No usa el Shell del personal ni ninguno de sus contextos.
export type Yo = { id: number; usuario: string; nombre: string; correo: string; debe_cambiar: boolean; vista_previa: boolean; reportes: string[]; ver_costos: boolean
  empresas: { empresa: string; nombre: string; labs: { codigo: string; nombre: string }[] }[] }
const NOMBRES: Record<string, string> = { ventas: 'Ventas', inventario: 'Inventario', oc: 'Órdenes de compra', consignacion: 'Consignación' }

function CambiarClave({ forzado, onListo, onCerrar }: { forzado: boolean; onListo: () => void; onCerrar: () => void }) {
  const [actual, setActual] = useState(''); const [nueva, setNueva] = useState(''); const [rep, setRep] = useState('')
  const [err, setErr] = useState(''); const [cargando, setCargando] = useState(false)
  const guardar = async () => {
    setErr('')
    if (nueva !== rep) { setErr('Las dos claves nuevas no coinciden'); return }
    setCargando(true)
    try { await api('/proveedor/clave', { method: 'POST', body: JSON.stringify({ actual, nueva }) }); onListo() } catch (x: any) { setErr(x.message) } finally { setCargando(false) }
  }
  return (
    <Dialog open maxWidth="xs" fullWidth scroll="body" onClose={forzado ? undefined : onCerrar}>
      <DialogTitle>{forzado ? 'Crea tu clave personal' : 'Cambiar clave'}</DialogTitle>
      <DialogContent sx={{ display: 'grid', gap: 2, pt: '8px !important' }}>
        {forzado && <Alert severity="info">Entraste con una clave temporal. Define una clave propia para continuar.</Alert>}
        {err && <Alert severity="error">{err}</Alert>}
        <TextField size="small" type="password" label="Clave actual" value={actual} onChange={e => setActual(e.target.value)} autoComplete="current-password" />
        <TextField size="small" type="password" label="Clave nueva" value={nueva} onChange={e => setNueva(e.target.value)} autoComplete="new-password" helperText="Mínimo 7 caracteres, con letras y números" />
        <TextField size="small" type="password" label="Repite la clave nueva" value={rep} onChange={e => setRep(e.target.value)} autoComplete="new-password" />
      </DialogContent>
      <DialogActions>
        {forzado ? <Button onClick={logout}>Salir</Button> : <Button onClick={onCerrar}>Cancelar</Button>}
        <Button variant="contained" onClick={guardar} disabled={cargando || !actual || !nueva || !rep}>{cargando ? 'Guardando…' : 'Guardar'}</Button>
      </DialogActions>
    </Dialog>)
}

export default function ProveedorApp() {
  const [yo, setYo] = useState<Yo | null>(null); const [err, setErr] = useState('')
  const [emp, setEmp] = useState(''); const [tab, setTab] = useState(''); const [clave, setClave] = useState(false)
  const [selLabs, setSelLabs] = useState<Record<string, string[]>>({})   // laboratorios elegidos por empresa; se conservan al moverse entre reportes
  const [ver, setVer] = useState(0)   // sube al cambiar la clave: fuerza a recargar el reporte que quedo con el error 403
  const cargar = () => api('/proveedor/me').then((y: Yo) => { setYo(y); setEmp(e => e || y.empresas[0]?.empresa || ''); setTab(t => t || y.reportes[0] || '') }).catch((x: any) => setErr(x.message))
  useEffect(() => { cargar() }, [])
  if (err) return <Box sx={{ p: 4 }}><Alert severity="error" action={<Button color="inherit" onClick={logout}>Salir</Button>}>{err}</Alert></Box>
  if (!yo) return <Box sx={{ display: 'grid', placeItems: 'center', height: '100vh' }}><CircularProgress /></Box>
  const e = yo.empresas.find(x => x.empresa === emp)
  return (
    <Box sx={{ minHeight: '100vh', bgcolor: '#f5f7f0', overflowX: 'clip' }}>
      <AppBar position="static" color="primary">
        <Toolbar variant="dense" disableGutters sx={{ gap: { xs: .75, sm: 1.5 }, flexWrap: 'wrap', py: .5, px: { xs: 1, sm: 2 } }}>
          <Box component="img" src="/logo-sersa.jpeg" alt="Laboratorios Funat" sx={{ height: 30, bgcolor: '#fff', borderRadius: 1, p: .3 }} />
          <Typography noWrap sx={{ fontWeight: 700, fontSize: { xs: 15, sm: 20 } }}>Portal de proveedores</Typography>
          <Box sx={{ flex: 1 }} />
          {yo.empresas.length > 1 && (
            <Select size="small" value={emp} onChange={ev => setEmp(ev.target.value)} sx={{ bgcolor: '#fff', height: 32 }}>
              {yo.empresas.map(x => <MenuItem key={x.empresa} value={x.empresa}>{x.nombre}</MenuItem>)}
            </Select>)}
          <Typography variant="body2" noWrap sx={{ display: { xs: 'none', md: 'block' }, maxWidth: 220 }}>{yo.nombre || getUser()}</Typography>
          {!yo.vista_previa && <Button color="inherit" size="small" onClick={() => setClave(true)} sx={{ minWidth: 0 }}>Cambiar clave</Button>}
          <Button color="inherit" size="small" onClick={logout} sx={{ minWidth: 0 }}>Salir</Button>
        </Toolbar>
      </AppBar>
      {enPrueba() && <Alert severity="warning" sx={{ borderRadius: 0 }} action={<Button color="inherit" size="small" onClick={volverDeProveedor}>Volver a mi sesión</Button>}>Vista previa: estás viendo el portal como {yo.nombre || yo.usuario}. Solo lectura.</Alert>}
      <Box sx={{ maxWidth: 1400, mx: 'auto', p: { xs: 1, md: 2 }, minWidth: 0 }}>
        {!yo.empresas.length || !yo.reportes.length
          ? <Alert severity="info">Tu usuario todavía no tiene laboratorios o reportes habilitados. Comunícate con Laboratorios Funat.</Alert>
          : <>
            <Stack direction="row" spacing={1} sx={{ mb: 1, flexWrap: 'wrap', rowGap: .5, alignItems: 'center' }}>
              <Typography variant="caption" color="text.secondary">Tus laboratorios{yo.empresas.length > 1 ? ` en ${e?.nombre}` : ''}:</Typography>
              {e?.labs.map(l => <Tooltip key={l.codigo} title={l.nombre}><Chip size="small" label={l.nombre ? `${l.codigo} · ${l.nombre}` : l.codigo} /></Tooltip>)}
            </Stack>
            <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="scrollable" scrollButtons="auto" allowScrollButtonsMobile sx={{ mb: 1.5, borderBottom: 1, borderColor: 'divider', minHeight: 44, '& .MuiTab-root': { minWidth: 0, px: { xs: 1.5, sm: 2 } } }} textColor="inherit" TabIndicatorProps={{ style: { background: VERDE } }}>
              {yo.reportes.map(r => <Tab key={r} value={r} label={NOMBRES[r] ?? r} />)}
            </Tabs>
            {e && tab && !yo.debe_cambiar && <Reporte key={emp + tab + ver} tipo={tab} empresa={emp} labs={e.labs} verCostos={yo.ver_costos} sel={selLabs[emp] ?? []} setSel={v => setSelLabs(m => ({ ...m, [emp]: v }))} />}
          </>}
      </Box>
      {(yo.debe_cambiar || clave) && <CambiarClave forzado={yo.debe_cambiar} onCerrar={() => setClave(false)} onListo={() => { setClave(false); setVer(v => v + 1); cargar() }} />}
    </Box>)
}
