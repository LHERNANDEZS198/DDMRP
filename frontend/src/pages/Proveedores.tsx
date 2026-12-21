import { useCallback, useEffect, useMemo, useState } from 'react'
import { Alert, Autocomplete, Box, Button, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, FormGroup, IconButton, MenuItem, Select, Stack, Switch, Tab, Table, TableBody, TableCell, TableHead,
  TableRow, Tabs, TextField, Tooltip, Typography } from '@mui/material'
import Refresh from '@mui/icons-material/Refresh'
import ContentCopy from '@mui/icons-material/ContentCopy'
import { api, verComoProveedor } from '../api'
import { useDocumentTitle, useDebouncedValue } from '../hooks'

// Administración de los usuarios proveedor (permiso admin_proveedores): quién entra, a qué laboratorios (por empresa) y qué reportes ve; claves; correo; registro de accesos y descargas.
const EMPRESAS: Record<string, string> = { '05': 'Funat', '21': 'Stores' }
const fh = (v?: string | null) => { if (!v) return ''; const f = new Date(v); return isNaN(+f) ? '' : f.toLocaleString('es-CO', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }) }
const NEGOCIACION: Record<string, string> = { porcentaje_ventas: '% de ventas', valor_fijo: 'Valor fijo', pac: 'PAC' }
type Cat = { empresa: string; codigo: string; nombre: string; items: number }
const VACIO = { usuario: '', nombre: '', correo: '', telefono: '', nits: '', clave: '', laboratorios: [] as { empresa: string; laboratorio: string }[], reportes: ['ventas', 'inventario', 'oc', 'consignacion'],
  ver_costos: false, activo: true, vigente_desde: '', vigente_hasta: '', notas: '', tipo_negociacion: '', valor_mensual: 0, enviar_enlace: false }

function Formulario({ inicial, id, catalogo, reportes, onClose, onListo }: { inicial: typeof VACIO; id: number | null; catalogo: Cat[]; reportes: Record<string, string>; onClose: () => void; onListo: (r: any) => void }) {
  const [f, setF] = useState(inicial); const [err, setErr] = useState(''); const [cargando, setCargando] = useState(false)
  const set = (k: string, v: any) => setF(x => ({ ...x, [k]: v }))
  const labsDe = (e: string) => f.laboratorios.filter(l => l.empresa === e).map(l => l.laboratorio)
  const setLabs = (e: string, v: string[]) => set('laboratorios', [...f.laboratorios.filter(l => l.empresa !== e), ...v.map(laboratorio => ({ empresa: e, laboratorio }))])
  const guardar = async () => {
    setErr(''); setCargando(true)
    const body = { ...f, nits: f.nits.split(/[,;\s]+/).filter(Boolean), vigente_desde: f.vigente_desde || null, vigente_hasta: f.vigente_hasta || null, clave: f.clave || null, valor_mensual: Number(f.valor_mensual) || 0 }
    try { onListo(await api(id ? `/proveedores-admin/${id}` : '/proveedores-admin', { method: id ? 'PUT' : 'POST', body: JSON.stringify(body) })) } catch (x: any) { setErr(x.message) } finally { setCargando(false) }
  }
  return (
    <Dialog open onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>{id ? `Editar proveedor · ${inicial.usuario}` : 'Nuevo proveedor'}</DialogTitle>
      <DialogContent sx={{ display: 'grid', gap: 2, pt: '8px !important' }}>
        {err && <Alert severity="error">{err}</Alert>}
        <Stack direction={{ xs: 'column', md: 'row' }} spacing={2}>
          <TextField size="small" label="Usuario" value={f.usuario} disabled={!!id} onChange={e => set('usuario', e.target.value.toLowerCase())} helperText="Opcional: si lo dejas vacío, entra con su correo. Puede ser el mismo correo." fullWidth />
          <TextField size="small" label="Nombre / razón social" value={f.nombre} onChange={e => set('nombre', e.target.value)} fullWidth />
        </Stack>
        <Stack direction={{ xs: 'column', md: 'row' }} spacing={2}>
          <TextField size="small" label="Correo" value={f.correo} onChange={e => set('correo', e.target.value)} fullWidth />
          <TextField size="small" label="Teléfono" value={f.telefono} onChange={e => set('telefono', e.target.value)} fullWidth />
          <TextField size="small" label="NIT(s) del proveedor" value={f.nits} onChange={e => set('nits', e.target.value)} fullWidth helperText="Opcional. Con NIT, el cumplimiento (OTIF) solo cuenta las OC de ese proveedor" />
        </Stack>
        {!id && <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} sx={{ alignItems: 'flex-start' }}>
          <TextField size="small" label="Clave inicial" value={f.clave} onChange={e => set('clave', e.target.value)} fullWidth helperText="Vacía = se genera una. El proveedor deberá cambiarla al primer ingreso" />
          <FormControlLabel sx={{ minWidth: 260 }} control={<Switch checked={f.enviar_enlace} onChange={e => set('enviar_enlace', e.target.checked)} disabled={!f.correo} />} label="Enviar enlace por correo en vez de clave" />
        </Stack>}
        <Box>
          <Typography variant="subtitle2" sx={{ fontWeight: 700, mb: 1 }}>Laboratorios que puede ver (cada uno atado a su empresa)</Typography>
          <Stack spacing={1.5}>
            {Object.keys(EMPRESAS).map(e => {
              const op = catalogo.filter(c => c.empresa === e)
              return <Autocomplete key={e} multiple size="small" options={op.map(c => c.codigo)} value={labsDe(e)} onChange={(_, v) => setLabs(e, v)}
                getOptionLabel={o => { const c = op.find(x => x.codigo === o); return c ? `${o}${c.nombre ? ' · ' + c.nombre : ''} (${c.items} ítems)` : o }}
                renderInput={p => <TextField {...p} label={`Laboratorios en ${EMPRESAS[e]}`} />} />
            })}
          </Stack>
        </Box>
        <Box>
          <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>Reportes habilitados</Typography>
          <FormGroup row>{Object.entries(reportes).map(([k, n]) => (
            <FormControlLabel key={k} control={<Checkbox checked={f.reportes.includes(k)} onChange={e => set('reportes', e.target.checked ? [...f.reportes, k] : f.reportes.filter(x => x !== k))} />} label={n} />))}</FormGroup>
          <FormControlLabel control={<Switch checked={f.ver_costos} onChange={e => set('ver_costos', e.target.checked)} />}
            label="Ver costo e IVA en Consignación (el costo de compra que se le liquida; nunca margen ni rentabilidad)" />
        </Box>
        <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} sx={{ alignItems: 'center' }}>
          <TextField size="small" type="date" label="Acceso desde" value={f.vigente_desde} onChange={e => set('vigente_desde', e.target.value)} slotProps={{ inputLabel: { shrink: true } }} />
          <TextField size="small" type="date" label="Acceso hasta" value={f.vigente_hasta} onChange={e => set('vigente_hasta', e.target.value)} slotProps={{ inputLabel: { shrink: true } }} />
          <FormControlLabel control={<Switch checked={f.activo} onChange={e => set('activo', e.target.checked)} />} label="Activo" />
        </Stack>
        <Stack direction={{ xs: 'column', md: 'row' }} spacing={2}>
          <TextField select size="small" label="Tipo de negociación" value={f.tipo_negociacion} onChange={e => set('tipo_negociacion', e.target.value)} fullWidth helperText="Solo informativo; el proveedor no lo ve">
            <MenuItem value="">Sin definir</MenuItem><MenuItem value="porcentaje_ventas">% de ventas</MenuItem><MenuItem value="valor_fijo">Valor fijo</MenuItem><MenuItem value="pac">PAC</MenuItem>
          </TextField>
          <TextField size="small" type="number" label="Valor mensual" value={f.valor_mensual} onChange={e => set('valor_mensual', e.target.value)} fullWidth slotProps={{ htmlInput: { min: 0, step: 'any' } }} helperText="Informativo. 0 por defecto" />
        </Stack>
        <TextField size="small" label="Notas internas" value={f.notas} onChange={e => set('notas', e.target.value)} multiline minRows={2} />
      </DialogContent>
      <DialogActions><Button onClick={onClose}>Cancelar</Button><Button variant="contained" onClick={guardar} disabled={cargando || !f.laboratorios.length || (!id && !f.usuario && !f.correo)}>{cargando ? 'Guardando…' : 'Guardar'}</Button></DialogActions>
    </Dialog>)
}

function Usuarios() {
  const [d, setD] = useState<any>({ usuarios: [], reportes: {} }); const [cat, setCat] = useState<Cat[]>([]); const [msg, setMsg] = useState(''); const [form, setForm] = useState<any>(null)
  const [clave, setClave] = useState<{ usuario: string; clave: string } | null>(null)
  const cargar = useCallback(() => { api('/proveedores-admin').then(setD).catch((x: any) => setMsg('Error: ' + x.message)) }, [])
  useEffect(() => { cargar(); api('/proveedores-admin/catalogo').then(setCat).catch(() => {}) }, [cargar])
  const accion = async (ruta: string, ok: (r: any) => string, id?: number) => {
    try { const r = await api(ruta, { method: 'POST', body: JSON.stringify({}) }); setMsg(ok(r)); cargar(); return r } catch (x: any) { setMsg('Error: ' + x.message) }
  }
  const restablecer = async (u: any) => { const r = await accion(`/proveedores-admin/${u.id}/clave`, () => ''); if (r) setClave({ usuario: u.usuario, clave: r.clave_temporal }) }
  const editar = (u: any) => setForm({ id: u.id, inicial: { ...VACIO, ...u, nits: (u.nits ?? []).join(', '), clave: '', vigente_desde: u.vigente_desde ?? '', vigente_hasta: u.vigente_hasta ?? '', laboratorios: u.laboratorios } })
  return (
    <Box>
      <Stack direction="row" spacing={1} sx={{ mb: 1, alignItems: 'center' }}>
        <Button variant="contained" size="small" onClick={() => setForm({ id: null, inicial: VACIO })}>Nuevo proveedor</Button>
        <Tooltip title="Actualizar"><IconButton size="small" onClick={cargar}><Refresh fontSize="small" /></IconButton></Tooltip>
      </Stack>
      {msg && <Alert severity={msg.startsWith('Error') ? 'error' : 'info'} onClose={() => setMsg('')} sx={{ mb: 1 }}>{msg}</Alert>}
      <Table size="small">
        <TableHead><TableRow><TableCell>Usuario</TableCell><TableCell>Nombre</TableCell><TableCell>Correo</TableCell><TableCell>Negociación</TableCell><TableCell>Laboratorios</TableCell><TableCell>Estado</TableCell><TableCell>Último acceso</TableCell><TableCell>Acciones</TableCell></TableRow></TableHead>
        <TableBody>
          {d.usuarios.map((u: any) => (
            <TableRow key={u.id} hover>
              <TableCell sx={{ fontWeight: 600 }}>{u.usuario}</TableCell><TableCell>{u.nombre}</TableCell><TableCell>{u.correo}</TableCell><TableCell sx={{ whiteSpace: 'nowrap' }}>{NEGOCIACION[u.tipo_negociacion] ?? '—'}{Number(u.valor_mensual) > 0 ? ` · $${Number(u.valor_mensual).toLocaleString('es-CO')}` : ''}</TableCell>
              <TableCell sx={{ maxWidth: 280 }}>{u.laboratorios.map((l: any) => <Chip key={l.empresa + l.laboratorio} size="small" sx={{ mr: .5, mb: .5 }} label={`${EMPRESAS[l.empresa] ?? l.empresa} · ${l.laboratorio}`} />)}</TableCell>
              <TableCell sx={{ whiteSpace: 'nowrap' }}>
                <Chip size="small" color={u.activo ? 'success' : 'default'} label={u.activo ? 'Activo' : 'Inactivo'} />
                {u.debe_cambiar && <Tooltip title="Aún no cambia su clave temporal"><Chip size="small" color="warning" sx={{ ml: .5 }} label="Clave temporal" /></Tooltip>}
                {u.bloqueado && <Chip size="small" color="error" sx={{ ml: .5 }} label="Bloqueado" />}
              </TableCell>
              <TableCell sx={{ whiteSpace: 'nowrap' }}>{fh(u.ultimo_acceso) || 'Nunca'}</TableCell>
              <TableCell sx={{ whiteSpace: 'nowrap' }}>
                <Button size="small" onClick={() => editar(u)}>Editar</Button>
                <Button size="small" onClick={() => restablecer(u)}>Nueva clave</Button>
                <Button size="small" disabled={!u.correo} onClick={() => accion(`/proveedores-admin/${u.id}/enlace`, r => r.ok ? `Enlace enviado a ${r.enviado_a}` : `No se envió: ${r.detalle}`)}>Enviar enlace</Button>
                {u.bloqueado && <Button size="small" onClick={() => accion(`/proveedores-admin/${u.id}/desbloquear`, () => 'Desbloqueado')}>Desbloquear</Button>}
                <Button size="small" onClick={() => verComoProveedor(u.id).catch((x: any) => setMsg('Error: ' + x.message))}>Ver como</Button>
              </TableCell>
            </TableRow>))}
          {!d.usuarios.length && <TableRow><TableCell colSpan={8}><Typography color="text.secondary">Aún no hay proveedores. Crea el primero con «Nuevo proveedor».</Typography></TableCell></TableRow>}
        </TableBody>
      </Table>
      {form && <Formulario inicial={form.inicial} id={form.id} catalogo={cat} reportes={d.reportes} onClose={() => setForm(null)}
        onListo={r => { const nuevo = !form.id; setForm(null); cargar(); if (nuevo && r.clave_temporal) setClave({ usuario: r.usuario, clave: r.clave_temporal }); else if (nuevo && r.correo) setMsg(r.correo.ok ? `Proveedor creado. Enlace enviado a ${r.correo.enviado_a}` : `Proveedor creado, pero no se pudo enviar el enlace: ${r.correo.detalle}`) }} />}
      <Dialog open={!!clave} onClose={() => setClave(null)} maxWidth="xs" fullWidth>
        <DialogTitle>Clave temporal de {clave?.usuario}</DialogTitle>
        <DialogContent>
          <Alert severity="warning" sx={{ mb: 2 }}>Cópiala ahora: no se vuelve a mostrar. El proveedor deberá cambiarla al entrar.</Alert>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
            <Typography sx={{ fontFamily: 'monospace', fontSize: 22, fontWeight: 700, letterSpacing: 1 }}>{clave?.clave}</Typography>
            <Tooltip title="Copiar"><IconButton onClick={() => navigator.clipboard?.writeText(clave?.clave ?? '')}><ContentCopy fontSize="small" /></IconButton></Tooltip>
          </Stack>
        </DialogContent>
        <DialogActions><Button onClick={() => setClave(null)}>Listo</Button></DialogActions>
      </Dialog>
    </Box>)
}

const EVENTOS = ['login', 'login_fallido', 'login_rechazado', 'consulta', 'descarga', 'clave_cambiada', 'olvide_enviado', 'clave_restablecida']

function Registro() {
  const [filas, setFilas] = useState<any[]>([]); const [err, setErr] = useState('')
  const [origen, setOrigen] = useState('proveedores'); const [evento, setEvento] = useState(''); const [uTxt, setUTxt] = useState(''); const usuario = useDebouncedValue(uTxt.trim(), 500)
  const cargar = useCallback(() => {
    const p = new URLSearchParams({ origen, limite_filas: '500' }); if (evento) p.set('evento', evento); if (usuario) p.set('usuario', usuario)
    api(`/proveedores-admin/registro?${p}`).then(r => { setFilas(r); setErr('') }).catch((x: any) => setErr(x.message))
  }, [origen, evento, usuario])
  useEffect(() => { cargar() }, [cargar])
  return (
    <Box>
      <Stack direction="row" sx={{ mb: 1, alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }} spacing={1}>
        <TextField select size="small" label="Quién" value={origen} onChange={e => setOrigen(e.target.value)} sx={{ minWidth: 190 }}>
          <MenuItem value="proveedores">Lo que hacen los proveedores</MenuItem><MenuItem value="admin">Lo que hacemos nosotros</MenuItem><MenuItem value="todo">Todo</MenuItem>
        </TextField>
        <TextField size="small" label="Usuario" value={uTxt} onChange={e => setUTxt(e.target.value)} sx={{ width: 200 }} />
        {origen !== 'admin' && <TextField select size="small" label="Evento" value={evento} onChange={e => setEvento(e.target.value)} sx={{ minWidth: 170 }}>
          <MenuItem value="">Todos</MenuItem>{EVENTOS.map(x => <MenuItem key={x} value={x}>{x}</MenuItem>)}</TextField>}
        <Tooltip title="Actualizar"><IconButton size="small" onClick={cargar}><Refresh fontSize="small" /></IconButton></Tooltip>
        <Typography variant="caption" color="text.secondary">Ingresos, intentos fallidos, consultas de reportes (una por reporte cada 10 min), descargas y cambios de clave. Últimos 500.</Typography>
      </Stack>
      {err && <Alert severity="error">{err}</Alert>}
      <Table size="small"><TableHead><TableRow><TableCell>Fecha</TableCell><TableCell>Usuario</TableCell><TableCell>Evento</TableCell><TableCell>Detalle</TableCell><TableCell>IP</TableCell></TableRow></TableHead>
        <TableBody>{filas.map(r => <TableRow key={r.id}><TableCell sx={{ whiteSpace: 'nowrap' }}>{fh(r.fecha)}</TableCell><TableCell>{r.usuario}</TableCell>
          <TableCell><Chip size="small" color={/fallido|fallo|rechazado/.test(r.evento) ? 'error' : 'default'} label={r.evento} /></TableCell><TableCell sx={{ maxWidth: 480 }}>{r.detalle}</TableCell><TableCell>{r.ip}</TableCell></TableRow>)}
          {!filas.length && <TableRow><TableCell colSpan={5}><Typography color="text.secondary">Sin eventos con estos filtros.</Typography></TableCell></TableRow>}</TableBody></Table>
    </Box>)
}

function Correo() {
  const [c, setC] = useState<any>(null); const [msg, setMsg] = useState(''); const [pass, setPass] = useState(''); const [para, setPara] = useState('')
  useEffect(() => { api('/proveedores-admin/correo').then(setC).catch((x: any) => setMsg('Error: ' + x.message)) }, [])
  const set = (k: string, v: any) => setC((x: any) => ({ ...x, [k]: v }))
  const guardar = async () => {
    try { setC(await api('/proveedores-admin/correo', { method: 'PUT', body: JSON.stringify({ ...c, smtp_pass: pass || null }) })); setPass(''); setMsg('Guardado') } catch (x: any) { setMsg('Error: ' + x.message) }
  }
  const probar = async () => { try { const r = await api('/proveedores-admin/correo/prueba', { method: 'POST', body: JSON.stringify({ para }) }); setMsg(r.ok ? 'Correo de prueba enviado' : `No se envió: ${r.detalle}`) } catch (x: any) { setMsg('Error: ' + x.message) } }
  if (!c) return <Typography color="text.secondary">{msg || 'Cargando…'}</Typography>
  return (
    <Box sx={{ display: 'grid', gap: 2, maxWidth: 640 }}>
      <Alert severity="info">Usa los mismos datos SMTP que el BPM (Admin → correo). El proveedor ve el correo como «{c.nombre_remitente}». Aquí se envían los enlaces para crear o restablecer la clave.</Alert>
      {msg && <Alert severity={msg.startsWith('Error') || msg.startsWith('No se') ? 'error' : 'success'} onClose={() => setMsg('')}>{msg}</Alert>}
      <FormControlLabel control={<Switch checked={!!c.enabled} onChange={e => set('enabled', e.target.checked)} />} label="Envío de correo activo" />
      <Stack direction="row" spacing={2}>
        <TextField size="small" label="Servidor SMTP" value={c.smtp_host} onChange={e => set('smtp_host', e.target.value)} fullWidth />
        <TextField size="small" label="Puerto" type="number" value={c.smtp_port} onChange={e => set('smtp_port', Number(e.target.value))} sx={{ width: 120 }} />
        <Select size="small" value={c.smtp_secure} onChange={e => set('smtp_secure', e.target.value)} sx={{ width: 160 }}>
          <MenuItem value="starttls">STARTTLS</MenuItem><MenuItem value="tls">TLS (SSL)</MenuItem><MenuItem value="none">Sin cifrado</MenuItem></Select>
      </Stack>
      <Stack direction="row" spacing={2}>
        <TextField size="small" label="Usuario SMTP" value={c.smtp_user} onChange={e => set('smtp_user', e.target.value)} fullWidth />
        <TextField size="small" type="password" label="Clave SMTP" value={pass} onChange={e => setPass(e.target.value)} fullWidth placeholder={c.tiene_clave ? '(guardada; escribe para cambiarla)' : ''} autoComplete="new-password" />
      </Stack>
      <Stack direction="row" spacing={2}>
        <TextField size="small" label="Dirección remitente" value={c.from_address} onChange={e => set('from_address', e.target.value)} fullWidth />
        <TextField size="small" label="Nombre que ve el proveedor" value={c.nombre_remitente} onChange={e => set('nombre_remitente', e.target.value)} fullWidth />
      </Stack>
      <TextField size="small" label="Dirección de la aplicación (para los enlaces)" value={c.app_url} onChange={e => set('app_url', e.target.value)} helperText="Ej. https://ddmrp.funat.com.co:8096 — los enlaces del correo salen de aquí" />
      <Stack direction="row" spacing={1}><Button variant="contained" onClick={guardar}>Guardar</Button></Stack>
      <Stack direction="row" spacing={1}>
        <TextField size="small" label="Enviar prueba a" value={para} onChange={e => setPara(e.target.value)} fullWidth /><Button variant="outlined" onClick={probar} disabled={!para}>Probar</Button>
      </Stack>
    </Box>)
}

function Canales() {
  const [emp, setEmp] = useState('05'); const [filas, setFilas] = useState<{ canal: string; venta: number; grupo: string; nuevo: boolean; revisado?: boolean }[]>([]); const [grupos, setGrupos] = useState<string[]>([])
  const [msg, setMsg] = useState(''); const [sucio, setSucio] = useState(false); const [cargando, setCargando] = useState(false)
  const cargar = useCallback(() => {
    setCargando(true); setMsg('')
    api('/proveedores-admin/canales?empresa=' + emp).then(r => { setFilas(r.canales); setGrupos(r.grupos); setSucio(false) }).catch((x: any) => setMsg('Error: ' + x.message)).finally(() => setCargando(false))
  }, [emp])
  useEffect(() => { cargar() }, [cargar])
  const opciones = useMemo(() => Array.from(new Set([...grupos, ...filas.map(f => f.grupo).filter(Boolean), 'Digital', 'Otros'])).sort(), [grupos, filas])
  const poner = (canal: string, grupo: string) => { setFilas(fs => fs.map(f => f.canal === canal ? { ...f, grupo, revisado: true } : f)); setSucio(true) }
  const confirmar = (canal: string) => { setFilas(fs => fs.map(f => f.canal === canal ? { ...f, revisado: true } : f)); setSucio(true) }
  const guardar = async () => {
    try { const r = await api('/proveedores-admin/canales', { method: 'PUT', body: JSON.stringify({ empresa: emp, items: filas.map(f => ({ canal: f.canal, grupo: f.grupo, revisado: !!f.revisado })) }) }); setMsg(`Guardado (${r.guardados} canales).`); setSucio(false); cargar() }
    catch (x: any) { setMsg('Error: ' + x.message) }
  }
  const sin = filas.filter(f => f.nuevo && !f.revisado).length
  return (
    <Box>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>El proveedor nunca ve el canal real, solo el grupo que pongas aquí en «Por canal» de Ventas. Los canales nuevos quedan solos en «Otros» y marcados «Nuevo» hasta que los revises (cambia el grupo o toca «Nuevo» para confirmar que «Otros» está bien). Un mismo nombre de grupo junta varios canales.</Typography>
      <Stack direction="row" spacing={1} sx={{ mb: 1, alignItems: 'center', flexWrap: 'wrap' }} useFlexGap>
        <TextField select size="small" label="Empresa" value={emp} onChange={e => setEmp(e.target.value)} sx={{ width: 140 }}>{Object.entries(EMPRESAS).map(([k, v]) => <MenuItem key={k} value={k}>{v}</MenuItem>)}</TextField>
        <Button variant="contained" size="small" disabled={!sucio || cargando} onClick={guardar}>Guardar</Button>
        <Tooltip title="Recargar"><IconButton size="small" onClick={cargar}><Refresh fontSize="small" /></IconButton></Tooltip>
        {sin > 0 && <Chip size="small" color="warning" label={`${sin} nuevo${sin === 1 ? '' : 's'} por revisar (mientras tanto salen como «Otros»)`} />}
      </Stack>
      {msg && <Alert severity={msg.startsWith('Error') ? 'error' : 'success'} onClose={() => setMsg('')} sx={{ mb: 1 }}>{msg}</Alert>}
      <Table size="small" sx={{ maxWidth: 760 }}>
        <TableHead><TableRow><TableCell>Canal real (solo lo ves tú)</TableCell><TableCell align="right">Venta 12 meses</TableCell><TableCell sx={{ width: 260 }}>Grupo que ve el proveedor</TableCell></TableRow></TableHead>
        <TableBody>
          {filas.map(f => (
            <TableRow key={f.canal} hover>
              <TableCell>{f.canal || '(sin canal)'} {f.nuevo && !f.revisado && <Chip size="small" color="warning" label="Nuevo" onClick={() => confirmar(f.canal)} sx={{ ml: 1 }} />}</TableCell>
              <TableCell align="right">{Math.round(f.venta).toLocaleString('es-CO')}</TableCell>
              <TableCell><Autocomplete freeSolo size="small" options={opciones} value={f.grupo} inputValue={f.grupo} onInputChange={(_, v) => v !== f.grupo && poner(f.canal, v)} onChange={(_, v) => poner(f.canal, v ?? '')}
                renderInput={p => <TextField {...p} placeholder="Otros" />} /></TableCell>
            </TableRow>))}
          {!filas.length && !cargando && <TableRow><TableCell colSpan={3}><Typography color="text.secondary">Sin canales de venta para esta empresa.</Typography></TableCell></TableRow>}
        </TableBody>
      </Table>
    </Box>)
}

export default function Proveedores() {
  useDocumentTitle('Proveedores')
  const [tab, setTab] = useState('usuarios')
  const T = useMemo(() => ({ usuarios: <Usuarios />, registro: <Registro />, correo: <Correo />, canales: <Canales /> }), [])
  return (
    <Box sx={{ p: { xs: 1, md: 2 }, overflow: 'auto', height: '100%' }}>
      <Typography variant="h6" sx={{ fontWeight: 700 }}>Proveedores</Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>Cuentas externas con acceso de solo lectura a los datos de sus laboratorios.</Typography>
      <Tabs value={tab} onChange={(_, v) => setTab(v)} sx={{ mb: 2, borderBottom: 1, borderColor: 'divider' }}>
        <Tab value="usuarios" label="Usuarios" /><Tab value="registro" label="Registro de accesos" /><Tab value="canales" label="Canales" /><Tab value="correo" label="Correo" />
      </Tabs>
      {(T as any)[tab]}
    </Box>)
}
