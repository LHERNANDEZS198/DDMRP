import { useState } from 'react'
import { Alert, Box, Button, Paper, TextField } from '@mui/material'
import { api, RUTA_PROVEEDOR } from '../../api'
import { VERDE } from '../../theme'

// Pantalla publica del enlace del correo: /restablecer-clave?token=...  El enlace sirve una sola vez.
export default function RestablecerClave() {
  const token = new URLSearchParams(location.search).get('token') || ''
  const [n, setN] = useState(''); const [r, setR] = useState(''); const [err, setErr] = useState(''); const [ok, setOk] = useState(false); const [cargando, setCargando] = useState(false)
  const guardar = async (e: React.FormEvent) => {
    e.preventDefault(); setErr('')
    if (n !== r) { setErr('Las dos claves no coinciden'); return }
    setCargando(true)
    try { await api('/proveedor/restablecer', { method: 'POST', body: JSON.stringify({ token, nueva: n }) }); setOk(true) } catch (x: any) { setErr(x.message) } finally { setCargando(false) }
  }
  return (
    <Box sx={{ minHeight: '100vh', bgcolor: '#f5f7f0', display: 'flex', alignItems: 'center', justifyContent: 'center', px: 2 }}>
      <Paper elevation={3} sx={{ width: '100%', maxWidth: 400, borderRadius: 3, overflow: 'hidden' }}>
        <Box sx={{ bgcolor: 'white', py: 3, display: 'flex', justifyContent: 'center', borderBottom: `4px solid ${VERDE}` }}>
          <Box component="img" src="/logo-sersa.jpeg" alt="Logo" sx={{ height: 64, objectFit: 'contain' }} />
        </Box>
        <Box component="form" onSubmit={guardar} sx={{ p: 4, display: 'grid', gap: 2 }}>
          <Box sx={{ fontSize: 20, fontWeight: 700 }}>Crea tu clave</Box>
          {ok ? <>
            <Alert severity="success">Listo, tu clave quedó guardada.</Alert>
            <Button variant="contained" href={RUTA_PROVEEDOR}>Ir a iniciar sesión</Button>
          </> : <>
            {!token && <Alert severity="error">El enlace no trae el código. Abre el enlace completo del correo.</Alert>}
            {err && <Alert severity="error">{err}</Alert>}
            <TextField size="small" type="password" label="Clave nueva" value={n} onChange={e => setN(e.target.value)} autoComplete="new-password" helperText="Mínimo 7 caracteres, con letras y números" />
            <TextField size="small" type="password" label="Repite la clave" value={r} onChange={e => setR(e.target.value)} autoComplete="new-password" />
            <Button type="submit" variant="contained" size="large" disabled={cargando || !token || !n || !r}>{cargando ? 'Guardando…' : 'Guardar clave'}</Button>
          </>}
        </Box>
      </Paper>
    </Box>)
}
