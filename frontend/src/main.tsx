import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter } from 'react-router-dom'
import { CssBaseline, ThemeProvider } from '@mui/material'
import 'ag-grid-community/styles/ag-grid.css'
import 'ag-grid-community/styles/ag-theme-quartz.css'
import './grid.css'
import theme from './theme'
import App from './App'
// Caché de consultas: los datos se consideran frescos 30 s (volver a una pantalla no los pide otra vez); sin reintentos automáticos ni recarga al enfocar la ventana
// (los informes son pesados y `api` ya maneja la sesión vencida).
const qc = new QueryClient({ defaultOptions: { queries: { staleTime: 30_000, retry: false, refetchOnWindowFocus: false } } })
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={qc}><ThemeProvider theme={theme}><CssBaseline /><BrowserRouter><App /></BrowserRouter></ThemeProvider></QueryClientProvider>)
