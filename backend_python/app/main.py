import logging, time
import jwt
from contextlib import asynccontextmanager
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from .config import settings
from .esquema import asegurar_esquema
from .bitacora import cerrar_huerfanas
from .progreso import Ocupado
from .orchestrator import revisar_pipeline
from .etl.reportes_compras import revisar_reportes
from .routers import proveedor, proveedores_admin, auth, alertas, maestros, despacho, admin, reglas, control, usuarios, log, auditoria, lanzamientos, clasificacion, salud, vistas, diagnostico, compras, tablero, cumplimiento, oc, bpm_oc, apertura, reportes_compras, solicitudes, tienda, despacho_siesa, bpm_despacho, siri, reportes_abastecimiento, sugerir, explicar
from . import consultas, proveedores as prov_core

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    asegurar_esquema()
    prov_core.asegurar_esquema()
    cerrar_huerfanas()
    consultas.arrancar()
    sch = BackgroundScheduler(timezone="America/Bogota")
    # cada minuto mira en Reglas de pedido si toca correr (si esta activa, la hora y cada cuantos dias); asi se prende, apaga o mueve sin reiniciar
    sch.add_job(revisar_pipeline, "cron", minute="*", id="nocturno", max_instances=1, coalesce=True)
    # reportes de compras (historico de ventas / compras / OTIF): cada 10 minutos mira si toca la actualizacion diaria (regla rep_auto y rep_hora)
    sch.add_job(revisar_reportes, "cron", minute="*/10", id="reportes_compras", max_instances=1, coalesce=True)
    sch.start()
    yield
    sch.shutdown()


app = FastAPI(title="DDMRP API", lifespan=lifespan, **({} if settings.habilitar_docs else {"docs_url": None, "redoc_url": None, "openapi_url": None}))
@app.exception_handler(Ocupado)
async def _ocupado(request: Request, exc: Ocupado):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.middleware("http")
async def _registrar_consulta(request: Request, call_next):
    """Anota en ddmrp.consulta_log cada llamada a la API (menos la salud, el login y la pantalla de diagnostico)."""
    ruta = request.url.path
    if request.method == "OPTIONS" or not ruta.startswith("/api") or ruta.startswith(consultas.OMITIR):
        return await call_next(request)
    det = consultas.iniciar()
    t0 = time.perf_counter()
    usuario = None
    try:
        tok = request.headers.get("authorization", "").split(" ", 1)[-1]
        usuario = jwt.decode(tok, options={"verify_signature": False}).get("nombre") if tok else None
    except Exception:       # noqa: BLE001
        pass
    try:
        resp = await call_next(request)
    except Exception as e:
        consultas.encolar({"usuario": usuario, "metodo": request.method, "ruta": ruta, "params": consultas.parametros(request.url.query), "http": 500,
                           "estado": "error", "ms": int((time.perf_counter() - t0) * 1000), "error": f"{type(e).__name__}: {e}"[:500], **{k: v for k, v in det.items() if k not in ("estado", "error")}})
        raise
    ms = int((time.perf_counter() - t0) * 1000)
    estado = det.get("estado") or ("ok" if resp.status_code < 400 else "rechazado" if resp.status_code < 500 else "error")
    try:
        nbytes = int(resp.headers.get("content-length") or 0) or None
    except ValueError:
        nbytes = None
    consultas.encolar({"usuario": usuario, "metodo": request.method, "ruta": ruta, "params": consultas.parametros(request.url.query), "http": resp.status_code,
                       "ms": ms, "bytes": nbytes, **{**det, "estado": estado}})
    return resp


@app.middleware("http")
async def _renovar_sesion(request: Request, call_next):
    """Sesion deslizante: al usar la app con la mitad de la vida del token ya gastada, se manda uno nuevo en X-Nuevo-Token (el front lo guarda). Asi la sesion solo vence
    tras JWT_EXPIRE_MINUTES SIN actividad y no a las horas fijas de haber entrado. Los tokens temporales de «ver como perfil» no se renuevan."""
    resp = await call_next(request)
    try:
        ruta = request.url.path
        if resp.status_code < 400 and ruta.startswith("/api") and not ruta.endswith("/auth/login"):
            tok = request.headers.get("authorization", "").split(" ", 1)[-1]
            p = jwt.decode(tok, settings.jwt_secret, algorithms=["HS256"]) if tok else None
            if p and p.get("tipo") == "proveedor":       # proveedor: sesion corta que se renueva con la actividad; la vista previa de un administrador no se renueva
                if not p.get("vp") and p["exp"] - time.time() < prov_core.MINUTOS_SESION * 30:
                    resp.headers["X-Nuevo-Token"] = prov_core.crear_token(int(str(p["sub"])[len(prov_core.PREFIJO):]), p["nombre"])
            elif p and not str(p["sub"]).startswith("prueba:") and p["exp"] - time.time() < settings.jwt_expire_minutes * 30:
                from .security import crear_token
                resp.headers["X-Nuevo-Token"] = crear_token({"id": p["sub"], "nombre": p["nombre"]})
    except Exception:       # noqa: BLE001  token invalido o vencido: lo dice usuario_actual, aqui no se hace nada
        pass
    return resp


app.middleware("http")(prov_core.acotar_proveedor)       # el ultimo que se agrega es el mas externo: corre antes que todo lo demas


for r in (proveedor, proveedores_admin, auth, alertas, maestros, despacho, admin, reglas, control, usuarios, log, auditoria, lanzamientos, clasificacion, salud, vistas, diagnostico, compras, tablero, cumplimiento, oc, bpm_oc, apertura, reportes_compras, solicitudes, tienda, despacho_siesa, bpm_despacho, siri, reportes_abastecimiento, sugerir, explicar):
    app.include_router(r.router, prefix="/api")


@app.get("/api/health")
def health():
    return {"ok": True}
