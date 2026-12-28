import { useEffect, useMemo, useState } from 'react'
import { Autocomplete, Box, Button, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, IconButton, MenuItem,
  Paper, Stack, Switch, Tab, Table, TableBody, TableCell, TableHead, TableRow, Tabs, TextField, Tooltip, Typography, useMediaQuery, useTheme } from '@mui/material'
import Add from '@mui/icons-material/Add'
import Edit from '@mui/icons-material/Edit'
import DeleteOutline from '@mui/icons-material/DeleteOutline'
import Visibility from '@mui/icons-material/Visibility'
import LockOpen from '@mui/icons-material/LockOpen'
import Alert from '@mui/material/Alert'
import { api, verComo } from '../api'
import Aviso from '../Aviso'
import { useYo } from '../Yo'
import { confirmar } from '../alertas'
import { useConsulta, useDebouncedValue, useDocumentTitle } from '../hooks'

const LISTA0: any[] = []; const OP0 = { tiendas: [] as Op[], laboratorios: [] as Op[] }      // vacíos estables mientras llegan los datos

type Perm = { clave: string; label: string; grupo: string }
type Perfil = { perfil_id: string; nombre: string; descripcion: string; nivel: string; permisos: string[]; sistema: boolean; usuarios: number }
type Usr = { usuario_id: string; nombre: string; email?: string | null; solicitante?: string | null; perfil_id: string; perfil: string; activo: boolean; bodegas: string[]; categorias: string[]; empresas?: string[]; bootstrap: boolean }
type Op = { id: string; nombre: string }

const NIVELES: Record<string, string> = {
  lectura: 'Lectura — solo ve',
  edicion: 'Edición — puede corregir datos de sus tiendas',
  aprobacion: 'Aprobación — además aprueba y genera planos',
}
const NOM_EMP: Record<string, string> = { '05': 'Funat', '21': 'Stores' }
const alcance = (u: Usr) => `${(u.empresas ?? []).length ? (u.empresas ?? []).map(e => NOM_EMP[e] ?? e).join(' + ') : 'Ambas empresas'} · ${u.bodegas.length ? u.bodegas.length + ' tienda(s)' : 'Todas las tiendas'} · ${u.categorias.length ? u.categorias.length + ' lab(s)' : 'todos los labs'}`

/* ---------------- Usuarios ---------------- */
function Usuarios({ perfiles, setMsg, vendedoras = false }: { perfiles: Perfil[]; setMsg: (s: string) => void; vendedoras?: boolean }) {
  const { yo } = useYo()
  const [q, setQ] = useState('')
  const [ed, setEd] = useState<Partial<Usr> & { nuevo?: boolean } | null>(null)
  const [ac, setAc] = useState<{ id: string; info?: any; clave: string; res?: any; cargando?: boolean } | null>(null)
  const abrirAcceso = async (id: string) => {
    setAc({ id, clave: '', cargando: true })
    try { const info = await api('/usuarios/' + encodeURIComponent(id) + '/acceso'); setAc({ id, info, clave: '' }) }
    catch (e: any) { setAc(null); setMsg('Error: ' + e.message) }
  }
  const desbloquear = async () => {
    try { await api('/usuarios/' + encodeURIComponent(ac!.id) + '/desbloquear', { method: 'POST' }); setMsg('Bloqueo quitado: ' + ac!.id + ' ya puede intentar entrar'); await abrirAcceso(ac!.id) }
    catch (e: any) { setMsg('Error: ' + e.message) }
  }
  const probar = async () => {
    try { const res = await api('/usuarios/' + encodeURIComponent(ac!.id) + '/probar-clave', { method: 'POST', body: JSON.stringify({ clave: ac!.clave }) }); setAc(a => ({ ...a!, res })) }
    catch (e: any) { setMsg('Error: ' + e.message) }
  }
  const [enl, setEnl] = useState<string | null>(null)      // enlace del boton «¿Olvidaste tu clave?» del login
  const abrirEnlace = async () => { try { setEnl((await api('/usuarios/enlaces')).restablecer) } catch (e: any) { setMsg('Error: ' + e.message) } }
  const guardarEnlace = async () => {
    try { await api('/usuarios/enlaces', { method: 'PUT', body: JSON.stringify({ restablecer: enl ?? '' }) }); setMsg(enl?.trim() ? 'Enlace guardado' : 'Enlace quitado: el login ya no muestra el botón'); setEnl(null) }
    catch (e: any) { setMsg('Error: ' + e.message) }
  }
  const [vc, setVc] = useState<{ perfil_id: string; bodegas: string[]; categorias: string[]; empresas: string[] } | null>(null)
  const { datos: listaD, error: errLista, recargar: cargar } = useConsulta<Usr[]>(['usuarios'], '/usuarios')
  const lista = listaD ?? LISTA0
  const { datos: opD } = useConsulta<{ tiendas: Op[]; laboratorios: Op[] }>(['usuarios-opciones'], '/usuarios/opciones')
  const op = opD ?? OP0

  // búsqueda en reloj al escribir el código/nombre de un usuario nuevo
  const textoReloj = useDebouncedValue(ed?.usuario_id ?? '', 350)
  const { datos: relojD } = useConsulta<{ usuarios: Op[]; disponible: boolean }>(['usuarios-reloj', textoReloj], ed?.nuevo && textoReloj.length >= 2 ? '/usuarios/reloj?q=' + encodeURIComponent(textoReloj) : null)
  const reloj = ed?.nuevo && (ed.usuario_id ?? '').length >= 2 ? (relojD?.usuarios ?? LISTA0 as Op[]) : (LISTA0 as Op[])
  const relojOk = relojD ? relojD.disponible : true

  const filas = useMemo(() => {
    const s = q.trim().toLowerCase()
    return lista.filter(u => (u.perfil_id === 'vendedora') === vendedoras).filter(u => !s || u.usuario_id.toLowerCase().includes(s) || (u.nombre ?? '').toLowerCase().includes(s) || (u.perfil ?? '').toLowerCase().includes(s))
  }, [lista, q, vendedoras])

  const guardar = async (u: Partial<Usr>, cerrar = true) => {
    try {
      await api('/usuarios/' + encodeURIComponent(u.usuario_id!.trim()), { method: 'PUT', body: JSON.stringify({
        nombre: u.nombre ?? '', email: u.email ?? '', solicitante: u.solicitante ?? '', perfil_id: u.perfil_id, activo: u.activo ?? true, bodegas: u.bodegas ?? [], categorias: u.categorias ?? [], empresas: u.empresas ?? [] }) })
      setMsg(`Usuario ${u.usuario_id} guardado`); if (cerrar) setEd(null); cargar()
    } catch (e: any) { setMsg('Error: ' + e.message) }
  }
  const borrar = async (u: Usr) => {
    if (!(await confirmar(`Quitar a ${u.nombre || u.usuario_id}`, 'No se borra de reloj: solo pierde el acceso a esta aplicación.', { peligro: true, si: 'Sí, quitar' }))) return
    try { await api('/usuarios/' + encodeURIComponent(u.usuario_id), { method: 'DELETE' }); setMsg('Usuario eliminado'); cargar() }
    catch (e: any) { setMsg('Error: ' + e.message) }
  }
  const perfilSel = perfiles.find(p => p.perfil_id === ed?.perfil_id)
  const esAdminPerfil = !!perfilSel?.permisos.includes('admin')

  return (
    <Stack spacing={1.5}>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
        <TextField size="small" label="Buscar" value={q} onChange={e => setQ(e.target.value)} sx={{ minWidth: { sm: 260 } }} />
        <Box sx={{ flex: 1 }} />
        <Button variant="outlined" onClick={abrirEnlace} title="Enlace del botón «¿Olvidaste tu clave?» de la pantalla de entrada">Enlace de clave</Button>
        <Button variant="outlined" startIcon={<Visibility />} onClick={() => setVc({ perfil_id: perfiles[0]?.perfil_id ?? '', bodegas: [], categorias: [], empresas: [] })}
          title="Entrar como un perfil, sin reloj, para ver sus menús">Ver como perfil</Button>
        <Button variant="contained" startIcon={<Add />} onClick={() => setEd({ nuevo: true, usuario_id: '', nombre: '', perfil_id: vendedoras ? 'vendedora' : 'consulta', activo: true, bodegas: [], categorias: [], empresas: [] })}>{vendedoras ? 'Agregar vendedora' : 'Agregar usuario'}</Button>
      </Stack>
      <Typography variant="body2" color="text.secondary">
        La clave sigue siendo la de reloj. Aquí se decide qué puede hacer cada persona (perfil) y sobre qué tiendas y laboratorios. Quien no esté en esta lista entra pero no ve nada.{vendedoras && ' Las vendedoras se registran solas al entrar por reloj si su cédula tiene zona; aquí puedes desactivarlas. Ven las tiendas activas de sus zonas (campo «zona de reloj» de la bitácora), no el alcance de tiendas.'}
      </Typography>
      <Paper variant="outlined" sx={{ overflow: 'auto' }}>
        <Table size="small">
          <TableHead><TableRow sx={{ bgcolor: '#eef2e3' }}>
            {['Código', 'Nombre', 'Perfil', 'Alcance', 'Activo', ''].map(h => <TableCell key={h} sx={{ fontWeight: 700 }}>{h}</TableCell>)}
          </TableRow></TableHead>
          <TableBody>
            {filas.map(u => (
              <TableRow key={u.usuario_id} hover sx={{ opacity: u.activo ? 1 : .5 }}>
                <TableCell>{u.usuario_id}{u.bootstrap && <Chip size="small" label="ADMIN_BOOTSTRAP" sx={{ ml: 1 }} title="Entra siempre como administrador por la configuración del servidor" />}</TableCell>
                <TableCell>{u.nombre}{u.email ? <Box component="span" sx={{ display: 'block', fontSize: 12, color: 'text.secondary' }}>{u.email}</Box> : null}</TableCell>
                <TableCell><Chip size="small" label={u.perfil ?? 'sin perfil'} color={u.perfil_id === 'administrador' ? 'primary' : 'default'} /></TableCell>
                <TableCell>{u.perfil_id === 'administrador' ? 'Todo' : u.perfil_id === 'vendedora' ? `${(u.empresas ?? []).length ? (u.empresas ?? []).map((e: string) => NOM_EMP[e] ?? e).join(' + ') : 'Ambas empresas'} · tiendas de sus zonas de reloj` : alcance(u)}</TableCell>
                <TableCell><Switch size="small" checked={u.activo} disabled={u.usuario_id === yo?.id}
                  onChange={e => guardar({ ...u, activo: e.target.checked }, false)} /></TableCell>
                <TableCell align="right" sx={{ whiteSpace: 'nowrap' }}>
                  <Tooltip title="Ver la aplicación como este usuario (sin reloj)"><span><IconButton size="small" disabled={!u.perfil_id || u.usuario_id === yo?.id}
                    onClick={() => verComo(u.perfil_id!, u.bodegas, u.categorias, u.empresas ?? []).catch(e => setMsg('Error: ' + e.message))}><Visibility fontSize="small" /></IconButton></span></Tooltip>
                  <Tooltip title="Problemas para entrar: ver bloqueo, comparar clave"><IconButton size="small" onClick={() => abrirAcceso(u.usuario_id)}><LockOpen fontSize="small" /></IconButton></Tooltip>
                  <Tooltip title="Editar"><IconButton size="small" onClick={() => setEd(u)}><Edit fontSize="small" /></IconButton></Tooltip>
                  <Tooltip title="Quitar acceso"><span><IconButton size="small" disabled={u.usuario_id === yo?.id} onClick={() => borrar(u)}><DeleteOutline fontSize="small" /></IconButton></span></Tooltip>
                </TableCell>
              </TableRow>))}
            {!filas.length && <TableRow><TableCell colSpan={6} align="center" sx={{ color: 'text.secondary', py: 3 }}>Sin usuarios</TableCell></TableRow>}
          </TableBody>
        </Table>
      </Paper>

      <Dialog open={!!vc} onClose={() => setVc(null)} maxWidth="sm" fullWidth>
        <DialogTitle>Ver como perfil</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ mt: 1 }}>
            <Typography variant="body2" color="text.secondary">Entras con ese perfil sin pasar por reloj. Arriba verás un aviso con el botón para volver a tu usuario; la sesión de prueba dura 2 horas.</Typography>
            <TextField select size="small" label="Perfil" value={vc?.perfil_id ?? ''} onChange={e => setVc(x => ({ ...x!, perfil_id: e.target.value }))}>
              {perfiles.map(p => <MenuItem key={p.perfil_id} value={p.perfil_id}>{p.nombre}</MenuItem>)}
            </TextField>
            <Autocomplete multiple size="small" options={['05', '21']} value={vc?.empresas ?? []}
              getOptionLabel={e => `${NOM_EMP[e] ?? e} (${e})`} onChange={(_, v) => setVc(x => ({ ...x!, empresas: v }))}
              renderInput={p => <TextField {...p} label="Empresas" placeholder={vc?.empresas?.length ? '' : 'Ambas empresas'} />} />
            <Autocomplete multiple size="small" options={op.tiendas.map(t => t.id)} value={vc?.bodegas ?? []}
              getOptionLabel={id => { const t = op.tiendas.find(x => x.id === id); return t?.nombre ? `${id} · ${t.nombre}` : id }}
              onChange={(_, v) => setVc(x => ({ ...x!, bodegas: v }))}
              renderInput={p => <TextField {...p} label="Tiendas" placeholder={vc?.bodegas?.length ? '' : 'Todas las tiendas'} />} />
            <Autocomplete multiple size="small" options={op.laboratorios.map(t => t.id)} value={vc?.categorias ?? []}
              getOptionLabel={id => { const t = op.laboratorios.find(x => x.id === id); return t?.nombre ? `${id} · ${t.nombre}` : id }}
              onChange={(_, v) => setVc(x => ({ ...x!, categorias: v }))}
              renderInput={p => <TextField {...p} label="Laboratorios" placeholder={vc?.categorias?.length ? '' : 'Todos los laboratorios'} />} />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setVc(null)}>Cancelar</Button>
          <Button variant="contained" disabled={!vc?.perfil_id} onClick={() => verComo(vc!.perfil_id, vc!.bodegas, vc!.categorias, vc!.empresas).catch(e => setMsg('Error: ' + e.message))}>Entrar</Button>
        </DialogActions>
      </Dialog>
      <Dialog open={!!ed} onClose={() => setEd(null)} maxWidth="sm" fullWidth>
        <DialogTitle>{ed?.nuevo ? 'Agregar usuario' : `Usuario ${ed?.usuario_id}`}</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ mt: 1 }}>
            {ed?.nuevo ? (
              <Autocomplete freeSolo options={reloj} getOptionLabel={o => typeof o === 'string' ? o : `${o.id} — ${o.nombre}`}
                inputValue={ed.usuario_id ?? ''} onInputChange={(_, v) => setEd(x => ({ ...x!, usuario_id: v.split(' — ')[0] }))}
                onChange={(_, v) => { if (v && typeof v !== 'string') setEd(x => ({ ...x!, usuario_id: v.id, nombre: v.nombre })) }}
                renderInput={p => <TextField {...p} size="small" label="Código de reloj (el que usa para entrar)"
                  helperText={relojOk ? 'Escribe el código o el nombre para buscarlo en reloj' : 'No pude consultar reloj: escribe el código y el nombre a mano'} />} />
            ) : null}
            <TextField size="small" label="Nombre" value={ed?.nombre ?? ''} onChange={e => setEd(x => ({ ...x!, nombre: e.target.value }))} />
            <TextField size="small" label="Correo" type="email" value={ed?.email ?? ''} onChange={e => setEd(x => ({ ...x!, email: e.target.value }))}
              helperText="Aquí le llegan los avisos de sus órdenes de compra (creada, rechazada, fallas de Siesa). Varios, separados por ;" />
            <TextField size="small" label="Solicitante en Siesa" value={ed?.solicitante ?? ''} onChange={e => setEd(x => ({ ...x!, solicitante: e.target.value.toUpperCase().slice(0, 5) }))}
              helperText="Código del tercero que va como solicitante en los despachos y planos que arma esta persona (máx. 5). Vacío = usa el de la empresa (Reglas → Envío a Siesa por el BPM)." />
            <TextField select size="small" label="Perfil" value={ed?.perfil_id ?? ''} onChange={e => setEd(x => ({ ...x!, perfil_id: e.target.value }))}
              helperText={perfilSel ? [perfilSel.descripcion, NIVELES[perfilSel.nivel]].filter(Boolean).join(' · ') : ''}>
              {perfiles.map(p => <MenuItem key={p.perfil_id} value={p.perfil_id}>{p.nombre}</MenuItem>)}
            </TextField>
            {esAdminPerfil ? <Typography variant="body2" color="text.secondary">El administrador ve todas las tiendas y laboratorios.</Typography> : <>
              <Autocomplete multiple size="small" options={['05', '21']} value={ed?.empresas ?? []}
                getOptionLabel={e => `${NOM_EMP[e] ?? e} (${e})`} onChange={(_, v) => setEd(x => ({ ...x!, empresas: v }))}
                renderInput={p => <TextField {...p} label="Empresas" placeholder={ed?.empresas?.length ? '' : 'Ambas empresas'} helperText="Vacío = ambas. Con una sola, el usuario no ve datos de la otra" />} />
              <Autocomplete multiple size="small" options={op.tiendas.map(t => t.id)} value={ed?.bodegas ?? []}
                getOptionLabel={id => { const t = op.tiendas.find(x => x.id === id); return t?.nombre ? `${id} · ${t.nombre}` : id }}
                onChange={(_, v) => setEd(x => ({ ...x!, bodegas: v }))}
                renderInput={p => <TextField {...p} label="Tiendas" placeholder={ed?.bodegas?.length ? '' : 'Todas las tiendas'} helperText="Vacío = todas las tiendas" />} />
              <Autocomplete multiple size="small" options={op.laboratorios.map(t => t.id)} value={ed?.categorias ?? []}
                getOptionLabel={id => { const t = op.laboratorios.find(x => x.id === id); return t?.nombre ? `${id} · ${t.nombre}` : id }}
                onChange={(_, v) => setEd(x => ({ ...x!, categorias: v }))}
                renderInput={p => <TextField {...p} label="Laboratorios" placeholder={ed?.categorias?.length ? '' : 'Todos los laboratorios'} helperText="Vacío = todos los laboratorios" />} />
            </>}
            <FormControlLabel control={<Switch checked={ed?.activo ?? true} onChange={e => setEd(x => ({ ...x!, activo: e.target.checked }))} />} label="Activo" />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setEd(null)}>Cancelar</Button>
          <Button variant="contained" disabled={!ed?.usuario_id?.trim() || !ed?.perfil_id} onClick={() => guardar(ed!)}>Guardar</Button>
        </DialogActions>
      </Dialog>
      <Dialog open={enl !== null} onClose={() => setEnl(null)} fullWidth maxWidth="sm">
        <DialogTitle>Botón «¿Olvidaste tu clave?» del login</DialogTitle>
        <DialogContent>
          <TextField fullWidth size="small" sx={{ mt: 1 }} label="Enlace" value={enl ?? ''} onChange={e => setEnl(e.target.value)}
            helperText="Donde se cambia la clave (reloj). Vacío = el login no muestra el botón" />
        </DialogContent>
        <DialogActions><Button onClick={() => setEnl(null)}>Cancelar</Button><Button variant="contained" onClick={guardarEnlace}>Guardar</Button></DialogActions>
      </Dialog>
      <Dialog open={!!ac} onClose={() => setAc(null)} fullWidth maxWidth="xs">
        <DialogTitle>Acceso de {ac?.id}</DialogTitle>
        <DialogContent>
          <Stack spacing={1.5} sx={{ mt: 0.5 }}>
            {ac?.info && <>
              {ac.info.bloqueado_min > 0
                ? <Alert severity="warning" action={<Button color="inherit" size="small" onClick={desbloquear}>Quitar bloqueo</Button>}>Bloqueado por intentos fallidos: faltan ~{ac.info.bloqueado_min} min{ac.info.ips_bloqueadas?.length ? ` (desde: ${ac.info.ips_bloqueadas.join(', ')})` : ''}.</Alert>
                : <Alert severity="success">No está bloqueado{ac.info.fallos ? ` (lleva ${ac.info.fallos} intento(s) fallido(s)` + ')' : ''}.</Alert>}
              {!ac.info.reloj && <Alert severity="error">No se pudo consultar reloj: {ac.info.error_reloj}</Alert>}
              {ac.info.reloj && !ac.info.filas_reloj && <Alert severity="error">No existe en reloj con ese código: ese es el motivo de «credenciales inválidas».</Alert>}
              {ac.info.filas_reloj > 1 && <Alert severity="warning">Aparece {ac.info.filas_reloj} veces en reloj; el login usa la primera fila.</Alert>}
              {ac.info.tipo_clave && <Typography variant="body2">Clave guardada en reloj: <b>{ac.info.tipo_clave}</b></Typography>}
              <Typography variant="body2">En esta aplicación: <b>{!ac.info.en_app ? 'no está dado de alta (créalo en Usuarios)' : ac.info.activo_en_app ? 'activo' : 'inactivo'}</b></Typography>
              <TextField size="small" label="Clave que dice tener el usuario" value={ac.clave} onChange={e => setAc(a => ({ ...a!, clave: e.target.value, res: undefined }))}
                helperText="Solo se compara contra reloj; no se guarda ni se muestra, y no cuenta como intento fallido" autoComplete="off" />
              <Button variant="outlined" disabled={!ac.clave} onClick={probar}>Comparar con la guardada</Button>
              {ac.res && (ac.res.coincide
                ? <Alert severity="success">Coincide: la clave es correcta. Si aun así no entra, es el bloqueo, que esté inactivo en la app o que la esté escribiendo distinto.</Alert>
                : <Alert severity="error">No coincide. {ac.res.motivo}</Alert>)}
            </>}
            {ac?.cargando && <Typography variant="body2" color="text.secondary">Consultando…</Typography>}
          </Stack>
        </DialogContent>
        <DialogActions><Button onClick={() => setAc(null)}>Cerrar</Button></DialogActions>
      </Dialog>
    </Stack>)
}

/* ---------------- Perfiles (matriz de permisos) ---------------- */
function Perfiles({ perfiles, permisos, recargar, setMsg }: { perfiles: Perfil[]; permisos: Perm[]; recargar: () => void; setMsg: (s: string) => void }) {
  const [nuevo, setNuevo] = useState<{ id: string; nombre: string; descripcion: string } | null>(null)
  const guardar = async (p: Perfil, cambio: Partial<Perfil>) => {
    const x = { ...p, ...cambio }
    try {
      await api('/usuarios/perfiles/' + p.perfil_id, { method: 'PUT', body: JSON.stringify({ nombre: x.nombre, descripcion: x.descripcion, nivel: x.nivel, permisos: x.permisos }) })
      setMsg(`Perfil “${x.nombre}” guardado`); recargar()
    } catch (e: any) { setMsg('Error: ' + e.message) }
  }
  const alternar = (p: Perfil, clave: string, on: boolean) =>
    guardar(p, { permisos: on ? [...p.permisos, clave] : p.permisos.filter(c => c !== clave) })
  const borrar = async (p: Perfil) => {
    if (!(await confirmar(`Borrar el perfil “${p.nombre}”`, 'Solo se puede borrar si ningún usuario lo tiene asignado.', { peligro: true, si: 'Sí, borrar' }))) return
    try { await api('/usuarios/perfiles/' + p.perfil_id, { method: 'DELETE' }); setMsg('Perfil borrado'); recargar() } catch (e: any) { setMsg('Error: ' + e.message) }
  }
  const crear = async () => {
    if (!nuevo) return
    try {
      await api('/usuarios/perfiles/' + nuevo.id, { method: 'PUT', body: JSON.stringify({ nombre: nuevo.nombre, descripcion: nuevo.descripcion, nivel: 'lectura', permisos: ['ver_control'] }) })
      setNuevo(null); setMsg('Perfil creado: marca sus funciones en la matriz'); recargar()
    } catch (e: any) { setMsg('Error: ' + e.message) }
  }
  const grupos = [...new Set(permisos.map(p => p.grupo))]
  // celular: la matriz (una columna por perfil) no cabe; se muestra UN perfil a la vez, con sus funciones en una lista de casillas
  const theme = useTheme(); const movil = useMediaQuery(theme.breakpoints.down('md'))
  const [pm, setPm] = useState('')
  const sel = perfiles.find(p => p.perfil_id === pm) ?? perfiles[0]
  return (
    <Stack spacing={1.5}>
      <Stack direction={{ xs: 'column', md: 'row' }} spacing={1} sx={{ alignItems: { xs: 'stretch', md: 'center' } }}>
        <Typography variant="body2" color="text.secondary" sx={{ flex: 1 }}>
          {movil ? 'Elige un perfil y marca lo que puede hacer.' : 'Cada columna es un perfil; marca lo que puede hacer.'} Los cambios se guardan al instante y aplican a todos sus usuarios.
          El <b>nivel</b> define qué puede hacer sobre las tiendas y laboratorios de cada usuario.
        </Typography>
        <Button variant="contained" startIcon={<Add />} onClick={() => setNuevo({ id: '', nombre: '', descripcion: '' })}>Nuevo perfil</Button>
      </Stack>
      {movil ? (sel && <Paper variant="outlined" sx={{ p: 1.5 }}>
        <Stack spacing={1.5}>
          <TextField select size="small" label="Perfil" value={sel.perfil_id} onChange={e => setPm(e.target.value)}>
            {perfiles.map(p => <MenuItem key={p.perfil_id} value={p.perfil_id}>{p.nombre} · {p.usuarios} usuario(s)</MenuItem>)}
          </TextField>
          {sel.descripcion && <Typography variant="body2" color="text.secondary">{sel.descripcion}</Typography>}
          <TextField select size="small" label="Nivel sobre sus tiendas" value={sel.nivel} disabled={sel.permisos.includes('admin')} onChange={e => guardar(sel, { nivel: e.target.value })}
            helperText={NIVELES[sel.nivel]}>
            {Object.entries(NIVELES).map(([k, l]) => <MenuItem key={k} value={k}>{k[0].toUpperCase() + k.slice(1)}</MenuItem>)}
          </TextField>
          {grupos.map(g => <Box key={g}>
            <Typography sx={{ bgcolor: '#f6f7f1', px: 1, py: .5, fontWeight: 700, fontSize: 12, letterSpacing: .5, textTransform: 'uppercase', color: 'text.secondary' }}>{g}</Typography>
            {permisos.filter(x => x.grupo === g).map(x => {
              const adm = sel.permisos.includes('admin')
              return <FormControlLabel key={x.clave} sx={{ display: 'flex', alignItems: 'flex-start', m: 0, py: .25, borderBottom: '1px solid #eee', '& .MuiFormControlLabel-label': { fontSize: 14, pt: .75 } }}
                control={<Checkbox size="small" checked={adm || sel.permisos.includes(x.clave)} disabled={adm} onChange={e => alternar(sel, x.clave, e.target.checked)} />} label={x.label} />
            })}
          </Box>)}
          {!sel.sistema && <Button color="error" size="small" startIcon={<DeleteOutline />} onClick={() => borrar(sel)}>Borrar este perfil</Button>}
        </Stack>
      </Paper>) : <Paper variant="outlined" sx={{ overflow: 'auto' }}>
        <Table size="small" sx={{ minWidth: 700, width: '100%' }}>
          <TableHead><TableRow sx={{ bgcolor: '#eef2e3' }}>
            <TableCell sx={{ fontWeight: 700, minWidth: 320, position: 'sticky', left: 0, zIndex: 2, bgcolor: '#eef2e3' }}>Función</TableCell>
            {perfiles.map(p => (
              <TableCell key={p.perfil_id} align="center" sx={{ minWidth: 120, verticalAlign: 'top' }}>
                <Tooltip title={p.descripcion || ''}><Box sx={{ fontWeight: 700 }}>{p.nombre}</Box></Tooltip>
                <Box sx={{ fontSize: 11, color: 'text.secondary' }}>{p.usuarios} usuario(s)</Box>
                {!p.sistema && <IconButton size="small" onClick={() => borrar(p)} title="Borrar perfil"><DeleteOutline fontSize="inherit" /></IconButton>}
              </TableCell>))}
          </TableRow></TableHead>
          <TableBody>
            <TableRow>
              <TableCell sx={{ position: 'sticky', left: 0, zIndex: 1, bgcolor: 'background.paper' }}><b>Nivel sobre sus tiendas</b><Box sx={{ fontSize: 12, color: 'text.secondary' }}>Lectura · Edición · Aprobación</Box></TableCell>
              {perfiles.map(p => (
                <TableCell key={p.perfil_id} align="center">
                  <TextField select size="small" value={p.nivel} disabled={p.permisos.includes('admin')} onChange={e => guardar(p, { nivel: e.target.value })} sx={{ minWidth: 112 }}>
                    {Object.entries(NIVELES).map(([k, l]) => <MenuItem key={k} value={k} title={l}>{k[0].toUpperCase() + k.slice(1)}</MenuItem>)}
                  </TextField></TableCell>))}
            </TableRow>
            {grupos.map(g => [
              <TableRow key={'g' + g}><TableCell colSpan={perfiles.length + 1} sx={{ bgcolor: '#f6f7f1', fontWeight: 700, fontSize: 12, letterSpacing: .5, textTransform: 'uppercase', color: 'text.secondary' }}>{g}</TableCell></TableRow>,
              ...permisos.filter(x => x.grupo === g).map(x => (
                <TableRow key={x.clave} hover>
                  <TableCell sx={{ position: 'sticky', left: 0, zIndex: 1, bgcolor: 'background.paper' }}>{x.label}</TableCell>
                  {perfiles.map(p => {
                    const adm = p.permisos.includes('admin')
                    return <TableCell key={p.perfil_id} align="center" padding="checkbox">
                      <Checkbox size="small" checked={adm || p.permisos.includes(x.clave)} disabled={adm} onChange={e => alternar(p, x.clave, e.target.checked)} /></TableCell>
                  })}
                </TableRow>))])}
          </TableBody>
        </Table>
      </Paper>}
      <Dialog open={!!nuevo} onClose={() => setNuevo(null)} maxWidth="xs" fullWidth>
        <DialogTitle>Nuevo perfil</DialogTitle>
        <DialogContent><Stack spacing={2} sx={{ mt: 1 }}>
          <TextField size="small" label="Nombre" value={nuevo?.nombre ?? ''} onChange={e => setNuevo(x => ({ ...x!, nombre: e.target.value,
            id: x!.id && x!.id !== slug(x!.nombre) ? x!.id : slug(e.target.value) }))} />
          <TextField size="small" label="Id (minúsculas, sin espacios)" value={nuevo?.id ?? ''} onChange={e => setNuevo(x => ({ ...x!, id: e.target.value }))} />
          <TextField size="small" label="Descripción" value={nuevo?.descripcion ?? ''} onChange={e => setNuevo(x => ({ ...x!, descripcion: e.target.value }))} />
        </Stack></DialogContent>
        <DialogActions><Button onClick={() => setNuevo(null)}>Cancelar</Button>
          <Button variant="contained" disabled={!nuevo?.id || !nuevo?.nombre.trim()} onClick={crear}>Crear</Button></DialogActions>
      </Dialog>
    </Stack>)
}
const slug = (s: string) => s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '').slice(0, 40)

export default function UsuariosPage() {
  useDocumentTitle('Usuarios y permisos')
  const [tab, setTab] = useState(0)
  const [msg, setMsg] = useState('')
  const { datos: perfD, error: errPerf, recargar: cargar } = useConsulta<Perfil[]>(['usuarios-perfiles'], '/usuarios/perfiles')
  const perfiles = perfD ?? LISTA0
  const { datos: catD } = useConsulta<{ permisos: Perm[] }>(['usuarios-catalogo'], '/usuarios/catalogo')
  const permisos = catD?.permisos ?? LISTA0
  return (
    <Box sx={{ maxWidth: tab === 2 ? 'none' : 1100, mx: 'auto', display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 1.5 }}>   {/* la matriz de perfiles usa todo el ancho; Usuarios queda más angosta */}
      <Typography variant="h6" sx={{ fontWeight: 700 }}>Usuarios y perfiles</Typography>
      <Tabs value={tab} onChange={(_, v) => { setTab(v); cargar() }}><Tab label="Usuarios" /><Tab label="Vendedoras" /><Tab label="Perfiles y permisos" /></Tabs>
      {tab < 2 ? <Usuarios key={tab} perfiles={perfiles} setMsg={setMsg} vendedoras={tab === 1} /> : <Perfiles perfiles={perfiles} permisos={permisos} recargar={cargar} setMsg={setMsg} />}
      <Aviso msg={msg || (errPerf ? 'Error: ' + errPerf : '')} onClose={() => setMsg('')} />
    </Box>)
}
