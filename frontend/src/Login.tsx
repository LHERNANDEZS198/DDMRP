import { useEffect, useState } from 'react'
import { Alert, Box, Button, IconButton, InputAdornment, Paper, TextField } from '@mui/material'
import PersonOutline from '@mui/icons-material/PersonOutline'
import LockOutlined from '@mui/icons-material/LockOutlined'
import Visibility from '@mui/icons-material/Visibility'
import VisibilityOff from '@mui/icons-material/VisibilityOff'
import { login, loginProveedor, api, RUTA_PROVEEDOR } from './api'
import { VERDE } from './theme'

export default function Login({ onOk, modo = 'personal' }: { onOk: () => void; modo?: 'personal' | 'proveedor' }) {
  const [u, setU] = useState(''); const [p, setP] = useState(''); const [ver, setVer] = useState(false)
  const [aviso] = useState(() => { try { const m = sessionStorage.getItem('aviso_sesion') || ''; sessionStorage.removeItem('aviso_sesion'); return m } catch { return '' } })
  const [urlClave, setUrlClave] = useState('')      // enlace «¿Olvidaste tu clave?» (se edita en Usuarios); vacio = sin boton
  useEffect(() => { if (modo === 'personal') fetch('/api/auth/enlaces').then(r => r.ok ? r.json() : null).then(j => setUrlClave(j?.restablecer ?? '')).catch(() => {}) }, [modo])
  const prov = modo === 'proveedor'; const [olvide, setOlvide] = useState(false); const [msg, setMsg] = useState('')
  const [err, setErr] = useState(''); const [cargando, setCargando] = useState(false)
  const enviar = async (e: React.FormEvent) => {
    e.preventDefault(); setErr(''); setCargando(true)
    try { await (prov ? loginProveedor(u.trim(), p) : login(u.trim(), p)); onOk() } catch (x: any) { setErr(x.message) } finally { setCargando(false) }
  }
  const pedirEnlace = async () => {
    setErr(''); setMsg(''); setCargando(true)
    try { const r = await api('/proveedor/olvide', { method: 'POST', body: JSON.stringify({ usuario: u.trim() }) }); setMsg(r.mensaje) } catch (x: any) { setErr(x.message) } finally { setCargando(false) }
  }
  return (
    <Box sx={{ minHeight: '100vh', bgcolor: '#f5f7f0', display: 'flex', alignItems: 'center', justifyContent: 'center', px: 2 }}>
      <Paper elevation={3} sx={{ width: '100%', maxWidth: 400, borderRadius: 3, overflow: 'hidden' }}>
        <Box sx={{ bgcolor: 'white', py: 3, display: 'flex', justifyContent: 'center', borderBottom: `4px solid ${VERDE}` }}>
          <Box component="img" src="/logo-sersa.jpeg" alt="Logo" sx={{ height: 64, objectFit: 'contain' }} />
        </Box>
        <Box component="form" onSubmit={enviar} sx={{ p: 4, display: 'grid', gap: 2 }}>
          <Box>
            <Box sx={{ fontSize: 20, fontWeight: 700 }}>{prov ? 'Portal de proveedores' : 'Abastecimiento DDMRP'}</Box>
            <Box sx={{ color: 'text.secondary', fontSize: 14 }}>{olvide ? 'Escribe tu usuario o correo y te enviamos un enlace' : 'Inicia sesión para continuar'}</Box>
          </Box>
          {aviso && !err && <Alert severity="warning">{aviso}</Alert>}
          {err && <Alert severity="error">{err}</Alert>}
          {msg && <Alert severity="success">{msg}</Alert>}
          <TextField label={prov ? 'Usuario o correo' : 'Usuario'} value={u} onChange={e => setU(e.target.value)} autoFocus fullWidth size="small"
            slotProps={{ input: { startAdornment: <InputAdornment position="start"><PersonOutline fontSize="small" /></InputAdornment> } }} />
          {!olvide && <TextField label="Clave" type={ver ? 'text' : 'password'} value={p} onChange={e => setP(e.target.value)} fullWidth size="small"
            slotProps={{ input: {
              startAdornment: <InputAdornment position="start"><LockOutlined fontSize="small" /></InputAdornment>,
              endAdornment: <InputAdornment position="end"><IconButton size="small" onClick={() => setVer(!ver)}>{ver ? <VisibilityOff fontSize="small" /> : <Visibility fontSize="small" />}</IconButton></InputAdornment> } }} />}
          {olvide
            ? <Button variant="contained" size="large" disabled={cargando || !u} onClick={pedirEnlace}>{cargando ? 'Enviando…' : 'Enviarme el enlace'}</Button>
            : <Button type="submit" variant="contained" size="large" disabled={cargando || !u || !p}>{cargando ? 'Entrando…' : 'Entrar'}</Button>}
          {!prov && <Box sx={{ display: 'flex', justifyContent: urlClave ? 'space-between' : 'flex-end' }}>
            {urlClave && <Button size="small" href={urlClave}>¿Olvidaste tu clave?</Button>}
            <Button size="small" href={RUTA_PROVEEDOR}>Acceso para proveedores</Button>
          </Box>}
          {prov && <Box sx={{ display: 'flex', justifyContent: 'flex-end' }}>
            <Button size="small" onClick={() => { setOlvide(!olvide); setErr(''); setMsg('') }}>{olvide ? 'Volver' : '¿Olvidaste tu clave?'}</Button>
          </Box>}
        </Box>
      </Paper>
    </Box>)
}
