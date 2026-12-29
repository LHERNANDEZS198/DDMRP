import { ReactElement, Suspense, lazy, useEffect, useState } from 'react'
import { Route, Routes, Navigate } from 'react-router-dom'
import { Box, Button, CircularProgress, Typography } from '@mui/material'
import { api, hasToken, logout, esProveedor, RUTA_PROVEEDOR } from './api'
import Login from './Login'
import Shell from './Shell'
import { EmpresaProvider } from './Empresa'
import Control from './pages/Control'
import Dashboard from './pages/Dashboard'
import Config from './pages/Config'
import Despacho from './pages/Despacho'
// SIRI va en su propio paquete: Leaflet (el mapa) solo se descarga al abrir la pantalla
const Siri = lazy(() => import('./pages/Siri'))
import Auditoria from './pages/Auditoria'
import Reglas from './pages/Reglas'
import ReglasCompras from './pages/ReglasCompras'
import Motor from './pages/Motor'
import Usuarios from './pages/Usuarios'
import Log from './pages/Log'
import Solicitudes from './pages/Solicitudes'
import SugerirAbastecimiento from './pages/SugerirAbastecimiento'
import AprobarAbastecimiento from './pages/AprobarAbastecimiento'
import PorQue from './pages/PorQue'
import Diagnostico from './pages/Diagnostico'
import Lanzamientos from './pages/Lanzamientos'
import Clasificacion from './pages/Clasificacion'
import Necesidades from './pages/Necesidades'
import Tablero from './pages/Tablero'
import ReporteVentas from './pages/ReporteVentas'
import ReporteConsignacion from './pages/ReporteConsignacion'
import ReporteProveedor from './pages/ReporteProveedor'
import ReporteIndicadores from './pages/ReporteIndicadores'
import TableroDetalle from './pages/TableroDetalle'
import SaludInventario from './pages/Salud'
import Tienda from './pages/Tienda'
import Apertura from './pages/Apertura'
import ReportesAbastecimiento from './pages/ReportesAbastecimiento'
import Proveedores from './pages/Proveedores'
// el portal de proveedores va en su propio paquete: el personal no lo descarga y el proveedor no descarga nada del personal
const ProveedorApp = lazy(() => import('./pages/proveedor/ProveedorApp'))
const RestablecerClave = lazy(() => import('./pages/proveedor/RestablecerClave'))
import { SaludProvider } from './Salud'
import { Yo, YoCtx, useYo } from './Yo'

/** Pantallas y la función que las habilita (basta una). Se usa también en el menú. */
export const PANTALLAS = [
  { to: '/control', req: ['ver_control'] },
  { to: '/lanzamientos', req: ['ver_control'] },
  { to: '/salud-inventario', req: ['ver_control'] },
  { to: '/tienda', req: ['ver_control'] },
  { to: '/clasificacion', req: ['ver_control'] },
  { to: '/dashboard', req: ['ver_alertas'] },
  { to: '/despacho', req: ['ver_despacho'] },
  { to: '/siri', req: ['ver_siri', 'correr_siri'] },
  { to: '/reportes/abastecimiento', req: ['ver_reportes_abastecimiento'] },
  { to: '/auditoria', req: ['ver_auditoria'] },
  { to: '/motor', req: ['correr_motor'] },
  { to: '/reglas', req: ['editar_reglas', 'correr_motor'] },
  { to: '/config', req: ['ver_maestros', 'cargar_maestros', 'sincronizar_siesa'] },
  { to: '/apertura-tienda', req: ['ver_maestros', 'cargar_maestros'] },
  { to: '/compras/tablero', req: ['ver_control_compras'] },
  { to: '/compras/reportes/ventas', req: ['ver_control_compras'] },
  { to: '/compras/reportes/consignacion', req: ['ver_control_compras'] },
  { to: '/compras/reportes/proveedor', req: ['ver_control_compras'] },
  { to: '/compras/reportes/indicadores', req: ['ver_control_compras'] },
  { to: '/compras/necesidades', req: ['ver_compras', 'gestionar_compras'] },
  { to: '/compras/maestros', req: ['ver_compras', 'cargar_maestros_compras'] },
  { to: '/compras/reglas', req: ['ver_compras', 'cargar_maestros_compras', 'editar_reglas_compras'] },
  { to: '/usuarios', req: ['admin_usuarios'] },
  { to: '/proveedores', req: ['admin_proveedores'] },
  { to: '/solicitudes', req: ['solicitar_cambios', 'aprobar_cambios', 'aprobar_compras'] },
  { to: '/sugerir-abastecimiento', req: ['sugerir_abastecimiento'] },
  { to: '/aprobar-abastecimiento', req: ['aprobar_abastecimiento'] },
  { to: '/por-que', req: ['ver_despacho', 'ver_auditoria'] },
  { to: '/log', req: ['ver_log'] },
  { to: '/diagnostico', req: ['ver_diagnostico'] },
]

function Req({ to, children }: { to: string; children: ReactElement }) {
  const { puede } = useYo()
  const p = PANTALLAS.find(x => to.startsWith(x.to))
  return !p || puede(...p.req) ? children : <Navigate to="/" replace />
}

function Inicio() {
  const { puede, yo } = useYo()
  // quien tiene perfil de Compras entra directo al tablero de compras; el resto, a su primera pantalla
  const p = puede('ver_control_compras') ? PANTALLAS.find(x => x.to === '/compras/tablero') : PANTALLAS.find(x => puede(...x.req))
  if (p) return <Navigate to={p.to} replace />
  return (
    <Box sx={{ maxWidth: 520, mx: 'auto', mt: 8, textAlign: 'center', display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 1.5 }}>
      <Typography variant="h6" sx={{ fontWeight: 700 }}>Tu usuario aún no tiene un perfil</Typography>
      <Typography color="text.secondary">Entraste como {yo?.nombre}, pero nadie te ha dado acceso a esta aplicación. Pídele al administrador que te asigne un perfil.</Typography>
      <Box><Button onClick={logout}>Cerrar sesión</Button></Box>
    </Box>)
}

export default function App() {
  const [ok, setOk] = useState(hasToken())
  const [yo, setYo] = useState<Yo | null>(null)
  useEffect(() => { if (ok && !esProveedor()) api('/auth/me').then(setYo).catch(() => {}) }, [ok])
  const cargandoPortal = <Box sx={{ display: 'grid', placeItems: 'center', height: '100vh' }}><CircularProgress /></Box>
  if (location.pathname === '/restablecer-clave') return <Suspense fallback={cargandoPortal}><RestablecerClave /></Suspense>      // enlace del correo: pantalla publica
  if (!ok) return <Login modo={location.pathname === RUTA_PROVEEDOR ? 'proveedor' : 'personal'} onOk={() => setOk(true)} />
  if (esProveedor()) return <Suspense fallback={cargandoPortal}><ProveedorApp /></Suspense>      // cuenta de proveedor: su portal, sin el menu ni los contextos del personal
  if (!yo) return <Box sx={{ display: 'grid', placeItems: 'center', height: '100vh' }}><CircularProgress /></Box>
  return (
    <YoCtx.Provider value={yo}>
      <Routes>
        <Route element={<EmpresaProvider><SaludProvider><Shell /></SaludProvider></EmpresaProvider>}>
          <Route path="/control" element={<Req to="/control"><Control /></Req>} />
          <Route path="/control/cambios" element={<Req to="/control"><Control /></Req>} />
          <Route path="/control/tendencia" element={<Req to="/control"><Control /></Req>} />
          <Route path="/control/mapa" element={<Req to="/control"><Control /></Req>} />
          <Route path="/tienda" element={<Req to="/tienda"><Tienda /></Req>} />
          <Route path="/salud-inventario" element={<Req to="/salud-inventario"><SaludInventario /></Req>} />
          <Route path="/clasificacion" element={<Req to="/clasificacion"><Clasificacion /></Req>} />
          <Route path="/lanzamientos" element={<Req to="/lanzamientos"><Lanzamientos /></Req>} />
          <Route path="/dashboard" element={<Req to="/dashboard"><Dashboard /></Req>} />
          <Route path="/despacho" element={<Req to="/despacho"><Despacho /></Req>} />
          <Route path="/siri" element={<Req to="/siri"><Suspense fallback={<Box sx={{ p: 2 }}>Cargando SIRI…</Box>}><Siri /></Suspense></Req>} />
          <Route path="/reportes/abastecimiento" element={<Req to="/reportes/abastecimiento"><ReportesAbastecimiento /></Req>} />
          <Route path="/auditoria" element={<Req to="/auditoria"><Auditoria /></Req>} />
          <Route path="/motor" element={<Req to="/motor"><Motor /></Req>} />
          <Route path="/reglas" element={<Req to="/reglas"><Reglas /></Req>} />
          <Route path="/compras/reglas" element={<Req to="/compras/reglas"><ReglasCompras /></Req>} />
          <Route path="/config" element={<Req to="/config"><Config key="ddmrp" grupo="ddmrp" /></Req>} />
          <Route path="/apertura-tienda" element={<Req to="/apertura-tienda"><Apertura /></Req>} />
          <Route path="/compras/tablero" element={<Req to="/compras/tablero"><Tablero /></Req>} />
          <Route path="/compras/tablero/:tipo" element={<Req to="/compras/tablero"><TableroDetalle /></Req>} />
          <Route path="/compras/reportes/ventas" element={<Req to="/compras/reportes/ventas"><ReporteVentas /></Req>} />
          <Route path="/compras/reportes/consignacion" element={<Req to="/compras/reportes/consignacion"><ReporteConsignacion /></Req>} />
          <Route path="/compras/reportes/proveedor" element={<Req to="/compras/reportes/proveedor"><ReporteProveedor /></Req>} />
          <Route path="/compras/reportes/indicadores" element={<Req to="/compras/reportes/indicadores"><ReporteIndicadores /></Req>} />
          <Route path="/compras/necesidades" element={<Req to="/compras/necesidades"><Necesidades /></Req>} />
          <Route path="/compras/maestros" element={<Req to="/compras/maestros"><Config key="compras" grupo="compras" /></Req>} />
          <Route path="/proveedores" element={<Req to="/proveedores"><Proveedores /></Req>} />
          <Route path="/usuarios" element={<Req to="/usuarios"><Usuarios /></Req>} />
          <Route path="/solicitudes" element={<Req to="/solicitudes"><Solicitudes /></Req>} />
          <Route path="/sugerir-abastecimiento" element={<Req to="/sugerir-abastecimiento"><SugerirAbastecimiento /></Req>} />
          <Route path="/aprobar-abastecimiento" element={<Req to="/aprobar-abastecimiento"><AprobarAbastecimiento /></Req>} />
          <Route path="/por-que" element={<Req to="/por-que"><PorQue /></Req>} />
          <Route path="/log" element={<Req to="/log"><Log /></Req>} />
          <Route path="/diagnostico" element={<Req to="/diagnostico"><Diagnostico /></Req>} />
          <Route path="*" element={<Inicio />} />
        </Route>
      </Routes>
    </YoCtx.Provider>)
}
