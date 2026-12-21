"""Usuarios PROVEEDOR: cuentas externas (una por proveedor/contacto) que entran a un portal de solo lectura con los datos de SUS laboratorios.
Reglas de seguridad (todas del lado del servidor):
  * viven en su propia tabla (ddmrp.proveedor_usuario) con la clave en bcrypt; no tienen nada que ver con reloj ni con los perfiles del personal;
  * su token lleva tipo=proveedor y sub='prov:<id>'. `security.usuario_actual` (la dependencia de TODAS las rutas del personal) lo RECHAZA, y ademas el middleware
    `acotar_proveedor` solo le deja pasar a /api/proveedor/* y solo con GET (salvo cambiar clave). Lo nuevo que se agregue al personal queda cerrado para ellos sin hacer nada;
  * el laboratorio sale de ddmrp.proveedor_lab (empresa + laboratorio) leido de la base en cada llamada, nunca de lo que mande el navegador."""
import hashlib
import logging
import re
import secrets
import time
from datetime import date, datetime, timedelta, timezone
import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from passlib.hash import bcrypt
from sqlalchemy import text
from .config import settings
from .db import pg
from .security import oauth2

log = logging.getLogger("proveedores")
PREFIJO = "prov:"
MINUTOS_SESION = 480            # 8 horas sin actividad (la sesion se renueva sola mientras la usan)
REPORTES = {"ventas": "Ventas", "inventario": "Inventario", "oc": "Órdenes de compra", "consignacion": "Consignación"}
TIPOS_NEGOCIACION = ("", "porcentaje_ventas", "valor_fijo", "pac")    # solo informativo (lo ve el equipo Funat, nunca el proveedor)
RE_USUARIO = re.compile(r"^[a-z0-9._@+-]{3,80}$")   # el usuario puede ser un correo

DDL = [
    """CREATE TABLE IF NOT EXISTS ddmrp.proveedor_usuario (
         id SERIAL PRIMARY KEY, usuario TEXT NOT NULL, nombre TEXT NOT NULL DEFAULT '', correo TEXT NOT NULL DEFAULT '', telefono TEXT NOT NULL DEFAULT '',
         nits TEXT[] NOT NULL DEFAULT '{}', clave_hash TEXT NOT NULL, debe_cambiar BOOLEAN NOT NULL DEFAULT TRUE, activo BOOLEAN NOT NULL DEFAULT TRUE,
         vigente_desde DATE, vigente_hasta DATE, reportes TEXT[] NOT NULL DEFAULT '{ventas,inventario,oc,consignacion}', ver_costos BOOLEAN NOT NULL DEFAULT FALSE,
         notas TEXT NOT NULL DEFAULT '', ultimo_acceso TIMESTAMPTZ, clave_cambiada TIMESTAMPTZ, creado TIMESTAMPTZ NOT NULL DEFAULT now(), creado_por TEXT)""",
    "ALTER TABLE ddmrp.proveedor_usuario ADD COLUMN IF NOT EXISTS tipo_negociacion TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE ddmrp.proveedor_usuario ADD COLUMN IF NOT EXISTS valor_mensual NUMERIC(16,2) NOT NULL DEFAULT 0",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_proveedor_usuario ON ddmrp.proveedor_usuario (lower(usuario))",
    """CREATE TABLE IF NOT EXISTS ddmrp.proveedor_lab (
         proveedor_id INT NOT NULL REFERENCES ddmrp.proveedor_usuario(id) ON DELETE CASCADE, empresa TEXT NOT NULL, laboratorio TEXT NOT NULL,
         PRIMARY KEY (proveedor_id, empresa, laboratorio))""",
    """CREATE TABLE IF NOT EXISTS ddmrp.proveedor_reset (
         id SERIAL PRIMARY KEY, proveedor_id INT NOT NULL REFERENCES ddmrp.proveedor_usuario(id) ON DELETE CASCADE, token_hash TEXT NOT NULL UNIQUE,
         vence TIMESTAMPTZ NOT NULL, usado BOOLEAN NOT NULL DEFAULT FALSE, creado TIMESTAMPTZ NOT NULL DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS ddmrp.proveedor_log (
         id BIGSERIAL PRIMARY KEY, proveedor_id INT, usuario TEXT, evento TEXT NOT NULL, detalle TEXT, ip TEXT, fecha TIMESTAMPTZ NOT NULL DEFAULT now())""",
    "CREATE INDEX IF NOT EXISTS idx_proveedor_log_fecha ON ddmrp.proveedor_log (fecha DESC)",
    # equivalencias de canal -> grupo que se le muestra al proveedor (los canales sin equivalencia salen como "Otros")
    """CREATE TABLE IF NOT EXISTS ddmrp.proveedor_canal_grupo (
         empresa TEXT NOT NULL, canal TEXT NOT NULL, grupo TEXT NOT NULL, PRIMARY KEY (empresa, canal))""",
    "ALTER TABLE ddmrp.proveedor_canal_grupo ADD COLUMN IF NOT EXISTS nuevo BOOLEAN NOT NULL DEFAULT FALSE",      # TRUE = apareció solo y nadie lo ha revisado
]


def asegurar_esquema() -> None:
    from . import correo
    with pg.begin() as c:
        for s in DDL + correo.DDL:
            c.execute(text(s))


# ---------------------------------------------------------------- claves
def validar_clave(clave: str, usuario: str = "") -> None:
    if len(clave) < 7:
        raise HTTPException(400, "La clave debe tener al menos 7 caracteres")
    if len(clave.encode()) > 72:
        raise HTTPException(400, "La clave es demasiado larga (maximo 72 caracteres)")
    if not re.search(r"[A-Za-z]", clave) or not re.search(r"\d", clave):
        raise HTTPException(400, "La clave debe tener letras y numeros")
    if usuario and clave.lower() == usuario.lower():
        raise HTTPException(400, "La clave no puede ser igual al usuario")


def hashear(clave: str) -> str:
    return bcrypt.hash(clave)


def verificar(clave: str, h: str) -> bool:
    try:
        return bcrypt.verify(clave, h)
    except ValueError:
        return False


def clave_temporal() -> str:
    """Legible (sin 0/O/1/l) y siempre con letras y numeros, para dictarla por telefono si hace falta."""
    abc, num = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ", "23456789"
    s = [secrets.choice(abc) for _ in range(9)] + [secrets.choice(num) for _ in range(3)]
    secrets.SystemRandom().shuffle(s)
    return "".join(s)


def registrar(evento: str, proveedor_id: int | None, usuario: str, detalle: str = "", ip: str = "") -> None:
    try:
        with pg.begin() as c:
            c.execute(text("INSERT INTO ddmrp.proveedor_log (proveedor_id, usuario, evento, detalle, ip) VALUES (:p, :u, :e, :d, :i)"),
                      {"p": proveedor_id, "u": usuario[:80], "e": evento, "d": detalle[:500], "i": ip[:64]})
    except Exception:       # noqa: BLE001  el registro nunca debe tumbar la accion
        log.exception("No se pudo registrar %s", evento)


def ip_de(request: Request) -> str:
    xf = request.headers.get("x-forwarded-for", "")
    return (xf.split(",")[0].strip() if xf else (request.client.host if request.client else ""))


# ---------------------------------------------------------------- token
def crear_token(pid: int, nombre: str, minutos: int | None = None, vista_previa: bool = False) -> str:
    exp = datetime.now(timezone.utc) + timedelta(minutes=minutos or MINUTOS_SESION)
    p = {"sub": f"{PREFIJO}{pid}", "nombre": nombre, "tipo": "proveedor", "exp": exp}
    if vista_previa:
        p["vp"] = 1         # «Ver como este proveedor» (lo pide un administrador): no exige clave nueva ni que la cuenta este activa
    return jwt.encode(p, settings.jwt_secret, algorithm="HS256")


def _decodificar(token: str) -> dict:
    try:
        p = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(401, "Token invalido")
    if p.get("tipo") != "proveedor" or not str(p.get("sub", "")).startswith(PREFIJO):
        raise HTTPException(403, "Esta pantalla es solo para proveedores")
    return p


def cargar(pid: int) -> dict | None:
    with pg.connect() as c:
        u = c.execute(text("SELECT * FROM ddmrp.proveedor_usuario WHERE id = :i"), {"i": pid}).mappings().first()
        if not u:
            return None
        labs = [(r[0], r[1]) for r in c.execute(text("SELECT empresa, laboratorio FROM ddmrp.proveedor_lab WHERE proveedor_id = :i ORDER BY 1, 2"), {"i": pid})]
    return {**dict(u), "labs": labs}


def vigente(u: dict) -> str | None:
    """Motivo por el que NO puede entrar, o None."""
    if not u["activo"]:
        return "Tu usuario esta inactivo. Comunicate con Laboratorios Funat."
    hoy = date.today()
    if u["vigente_desde"] and hoy < u["vigente_desde"]:
        return "Tu acceso aun no esta vigente."
    if u["vigente_hasta"] and hoy > u["vigente_hasta"]:
        return "Tu acceso vencio. Comunicate con Laboratorios Funat."
    return None


def proveedor_actual(token: str = Depends(oauth2)) -> dict:
    """Dependencia de TODAS las rutas del portal: valida el token, la cuenta (activa y vigente) y entrega sus laboratorios leidos de la base."""
    p = _decodificar(token)
    u = cargar(int(p["sub"][len(PREFIJO):]))
    if not u:
        raise HTTPException(401, "Tu usuario ya no existe")
    vp = bool(p.get("vp"))
    if not vp:
        motivo = vigente(u)
        if motivo:
            raise HTTPException(401, motivo)
    u["vista_previa"] = vp
    return u


def proveedor_al_dia(u: dict = Depends(proveedor_actual)) -> dict:
    """Igual que proveedor_actual pero ademas exige haber cambiado la clave temporal (todo el portal salvo /me y /clave)."""
    if u["debe_cambiar"] and not u["vista_previa"]:
        raise HTTPException(403, "Debes cambiar tu clave antes de continuar")
    return u


def alcance(u: dict, empresa: str) -> list[str]:
    """Laboratorios de ESA empresa que el proveedor tiene asignados. 403 si la empresa no es suya."""
    labs = sorted({lab for e, lab in u["labs"] if e == empresa})
    if not labs:
        raise HTTPException(403, "No tienes acceso a esa empresa")
    return labs


def restringir(labs_asignados: list[str], pedidos: str | None) -> list[str]:
    """Los laboratorios pedidos en un filtro solo pueden RECORTAR lo asignado: un codigo ajeno se descarta (nunca amplia)."""
    if not pedidos:
        return labs_asignados
    ped = {x.strip() for x in pedidos.split(",") if x.strip()}
    return [x for x in labs_asignados if x in ped]


# ---------------------------------------------------------------- cierre por defecto para el personal / acotado del proveedor
def es_token_proveedor(auth: str) -> bool | None:
    """True si el encabezado trae un token firmado de proveedor; False si trae uno de otro tipo; None si no hay token valido (que lo juzgue la ruta)."""
    tok = auth.split(" ", 1)[-1].strip() if auth else ""
    if not tok:
        return None
    try:
        p = jwt.decode(tok, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    return p.get("tipo") == "proveedor" or str(p.get("sub", "")).startswith(PREFIJO)


async def acotar_proveedor(request: Request, call_next):
    """Middleware (el mas externo): un token de proveedor solo llega a /api/proveedor/* y solo con GET, salvo cambiar clave. Cualquier otra cosa: 403, sin tocar la ruta."""
    ruta = request.url.path
    if request.method != "OPTIONS" and ruta.startswith("/api") and ruta != "/api/health" and es_token_proveedor(request.headers.get("authorization", "")):
        permitido = ruta.startswith("/api/proveedor/") and (request.method in ("GET", "HEAD") or ruta == "/api/proveedor/clave")
        if not permitido:
            return JSONResponse(status_code=403, content={"detail": "Tu cuenta de proveedor no tiene acceso a esta funcion"})
    return await call_next(request)
