"""Usuarios y perfiles. La clave sigue viviendo en reloj (MySQL); aqui se decide QUE puede hacer cada usuario
(perfil = funciones) y SOBRE QUE (tiendas y laboratorios). El alcance se materializa en rbac_asignacion,
que es lo que ya usan control, despacho y maestros para filtrar y validar."""
import re
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from ..config import settings
from ..db import pg, mysql_engine
from .. import limite
from ..auth.mysql_auth import verify_password
from ..security import olvidar, crear_token, usuario_actual, requiere, permisos, PERMISOS, CLAVES_PERMISO, EMPRESAS, _bootstrap

router = APIRouter(prefix="/usuarios", tags=["usuarios"], dependencies=[Depends(requiere("admin_usuarios"))])
NIVELES = ("lectura", "edicion", "aprobacion")


def _audit(c, user, llave, campo, ant, nuevo):
    c.execute(text("INSERT INTO ddmrp.config_audit (tabla, llave, campo, valor_anterior, valor_nuevo, usuario) "
                   "VALUES ('usuarios', :l, :c, :a, :n, :u)"),
              {"l": llave, "c": campo, "a": ant, "n": nuevo, "u": user["nombre"]})


def sincronizar_rbac(c, uid: str):
    """Reescribe las filas de rbac_asignacion del usuario a partir de su perfil y alcance."""
    c.execute(text("DELETE FROM ddmrp.rbac_asignacion WHERE usuario_id = :u"), {"u": uid})
    u = c.execute(text("SELECT u.activo, u.bodegas, u.categorias, p.nivel, p.permisos FROM ddmrp.usuario u "
                       "JOIN ddmrp.perfil p ON p.perfil_id = u.perfil_id WHERE u.usuario_id = :u"), {"u": uid}).mappings().first()
    if not u or not u["activo"]:
        return
    if "admin" in (u["permisos"] or []):
        c.execute(text("INSERT INTO ddmrp.rbac_asignacion (usuario_id, bodega_id, categoria, nivel, es_admin) "
                       "VALUES (:u, '*', '*', 'aprobacion', true)"), {"u": uid})
        return
    c.execute(text("INSERT INTO ddmrp.rbac_asignacion (usuario_id, bodega_id, categoria, nivel, es_admin) "
                   "SELECT :u, b, k, CAST(:n AS ddmrp.nivel_permiso), false "
                   "FROM unnest(CAST(:b AS text[])) b, unnest(CAST(:k AS text[])) k"),
              {"u": uid, "n": u["nivel"], "b": u["bodegas"] or ["*"], "k": u["categorias"] or ["*"]})


@router.get("/catalogo")
def catalogo():
    return {"permisos": [{"clave": k, "label": l, "grupo": g} for k, l, g in PERMISOS], "niveles": list(NIVELES)}


@router.get("/opciones")
def opciones():
    """Tiendas y laboratorios para elegir el alcance."""
    with pg.connect() as c:
        t = c.execute(text("SELECT DISTINCT ON (bodega_id) bodega_id, coalesce(descripcion, '') FROM ddmrp.maestro_bodega ORDER BY 1")).all()
        if not t:
            t = c.execute(text("SELECT DISTINCT bodega_id, '' FROM ddmrp.abast_bitacora ORDER BY 1")).all()
        lb = c.execute(text("SELECT codigo, coalesce(min(nombre), '') FROM ddmrp.laboratorio GROUP BY codigo ORDER BY 1")).all()
    return {"tiendas": [{"id": a, "nombre": b} for a, b in t], "laboratorios": [{"id": a, "nombre": b} for a, b in lb]}


@router.get("/reloj")
def buscar_reloj(q: str = ""):
    """Busca usuarios en reloj (codigo o nombre) para no escribirlos a mano. Si reloj no responde, devuelve vacio."""
    q = q.strip()
    if len(q) < 2:
        return {"usuarios": [], "disponible": True}
    try:
        with mysql_engine().connect() as c:
            r = c.execute(text(settings.auth_buscar_query), {"q": f"%{q}%"}).mappings().all()
        return {"usuarios": [{"id": str(x["id"]), "nombre": x["nombre"]} for x in r], "disponible": True}
    except Exception:
        return {"usuarios": [], "disponible": False}


# ---------- perfiles ----------
@router.get("/perfiles")
def perfiles():
    with pg.connect() as c:
        r = c.execute(text("SELECT p.perfil_id, p.nombre, p.descripcion, p.nivel, p.permisos, p.sistema, "
                           "(SELECT count(*) FROM ddmrp.usuario u WHERE u.perfil_id = p.perfil_id) AS usuarios "
                           "FROM ddmrp.perfil p ORDER BY p.sistema DESC, p.nombre")).mappings().all()
    return [dict(x) for x in r]


class PerfilIn(BaseModel):
    nombre: str
    descripcion: str = ""
    nivel: str = "lectura"
    permisos: list[str] = []


@router.put("/perfiles/{perfil_id}")
def guardar_perfil(perfil_id: str, b: PerfilIn, user=Depends(usuario_actual)):
    if not re.fullmatch(r"[a-z0-9_]{2,40}", perfil_id):
        raise HTTPException(400, "El id del perfil va en minusculas, numeros o _ (2 a 40 caracteres)")
    if not b.nombre.strip():
        raise HTTPException(400, "El perfil necesita un nombre")
    if b.nivel not in NIVELES:
        raise HTTPException(400, "Nivel invalido")
    malos = [p for p in b.permisos if p not in CLAVES_PERMISO and p != "admin"]
    if malos:
        raise HTTPException(400, f"Permisos desconocidos: {malos}")
    perm = sorted(set(b.permisos))
    with pg.begin() as c:
        ant = c.execute(text("SELECT nivel || ' ' || array_to_string(permisos, ',') FROM ddmrp.perfil WHERE perfil_id = :p"),
                        {"p": perfil_id}).scalar()
        if perfil_id == "administrador" and "admin" not in perm:
            raise HTTPException(400, "El perfil Administrador siempre tiene todo")
        # que el propio usuario no se quite el acceso a esta pantalla
        mi = c.execute(text("SELECT perfil_id FROM ddmrp.usuario WHERE usuario_id = :u"), {"u": user["id"]}).scalar()
        if mi == perfil_id and not _bootstrap(user["id"]) and "admin" not in perm and "admin_usuarios" not in perm:
            raise HTTPException(400, "No puedes quitarle 'Administrar usuarios' al perfil con el que estas entrando")
        c.execute(text("INSERT INTO ddmrp.perfil (perfil_id, nombre, descripcion, nivel, permisos) VALUES (:i, :n, :d, :v, :p) "
                       "ON CONFLICT (perfil_id) DO UPDATE SET nombre = EXCLUDED.nombre, descripcion = EXCLUDED.descripcion, "
                       "nivel = EXCLUDED.nivel, permisos = EXCLUDED.permisos"),
                  {"i": perfil_id, "n": b.nombre.strip(), "d": b.descripcion.strip(), "v": b.nivel, "p": perm})
        for (u,) in c.execute(text("SELECT usuario_id FROM ddmrp.usuario WHERE perfil_id = :p"), {"p": perfil_id}).all():
            sincronizar_rbac(c, u)
        _audit(c, user, perfil_id, "perfil", ant, f"{b.nivel} {','.join(perm)}")
    return {"ok": True}


@router.delete("/perfiles/{perfil_id}")
def borrar_perfil(perfil_id: str, user=Depends(usuario_actual)):
    with pg.begin() as c:
        p = c.execute(text("SELECT sistema FROM ddmrp.perfil WHERE perfil_id = :p"), {"p": perfil_id}).first()
        if not p:
            raise HTTPException(404, "No existe")
        if p[0]:
            raise HTTPException(400, "Los perfiles base no se borran (puedes editar sus permisos)")
        n = c.execute(text("SELECT count(*) FROM ddmrp.usuario WHERE perfil_id = :p"), {"p": perfil_id}).scalar()
        if n:
            raise HTTPException(400, f"Hay {n} usuario(s) con este perfil; cambialos de perfil primero")
        c.execute(text("DELETE FROM ddmrp.perfil WHERE perfil_id = :p"), {"p": perfil_id})
        _audit(c, user, perfil_id, "perfil", "existia", None)
    return {"ok": True}


# ---------- usuarios ----------
@router.get("")
def usuarios():
    with pg.connect() as c:
        r = c.execute(text("SELECT u.usuario_id, u.nombre, u.email, u.perfil_id, p.nombre AS perfil, u.activo, u.bodegas, u.categorias, u.empresas, u.solicitante "
                           "FROM ddmrp.usuario u LEFT JOIN ddmrp.perfil p ON p.perfil_id = u.perfil_id WHERE u.usuario_id NOT LIKE 'prueba:%' ORDER BY u.activo DESC, u.usuario_id")).mappings().all()
    return [{**dict(x), "bootstrap": _bootstrap(x["usuario_id"])} for x in r]


class UsuarioIn(BaseModel):
    nombre: str = ""
    email: str = ""              # correo para los avisos de sus ordenes de compra (BPM); varios separados por ;
    solicitante: str = ""        # codigo de solicitante en Siesa (max 5) que va en los despachos que arma; vacio = el de la empresa (Reglas)
    perfil_id: str
    activo: bool = True
    bodegas: list[str] = []      # vacio = todas las tiendas
    categorias: list[str] = []   # vacio = todos los laboratorios
    empresas: list[str] = []     # vacio = ambas empresas (05 Funat, 21 Stores)


class VerComoIn(BaseModel):
    perfil_id: str
    bodegas: list[str] = []
    categorias: list[str] = []
    empresas: list[str] = []


@router.post("/ver-como")
def ver_como(b: VerComoIn, user=Depends(usuario_actual)):
    """Entrar como un perfil (con el alcance dado) sin pasar por reloj, para ver sus menus. Crea un usuario temporal
    'prueba:<admin>' y devuelve un token de 2 horas. Queda en el log; al salir (o al repetir) se borra."""
    if str(user["id"]).startswith("prueba:"):
        raise HTTPException(400, "Ya estas en modo prueba: vuelve a tu usuario primero")
    uid = "prueba:" + user["id"]
    bodegas = [x for x in dict.fromkeys(b.bodegas) if x and x != "*"]
    cats = [x for x in dict.fromkeys(b.categorias) if x and x != "*"]
    emps = [x for x in dict.fromkeys(b.empresas) if x in EMPRESAS]
    with pg.begin() as c:
        p = c.execute(text("SELECT nombre FROM ddmrp.perfil WHERE perfil_id = :p"), {"p": b.perfil_id}).first()
        if not p:
            raise HTTPException(400, "Perfil inexistente")
        nombre = f"PRUEBA · {p[0]}"
        c.execute(text("INSERT INTO ddmrp.usuario (usuario_id, nombre, perfil_id, activo, bodegas, categorias, empresas, actualizado) "
                       "VALUES (:u, :n, :p, true, :b, :k, :e, now()) ON CONFLICT (usuario_id) DO UPDATE SET nombre = EXCLUDED.nombre, "
                       "perfil_id = EXCLUDED.perfil_id, activo = true, bodegas = EXCLUDED.bodegas, categorias = EXCLUDED.categorias, empresas = EXCLUDED.empresas, actualizado = now()"),
                  {"u": uid, "n": nombre, "p": b.perfil_id, "b": bodegas, "k": cats, "e": emps})
        sincronizar_rbac(c, uid)
        _audit(c, user, uid, "ver_como", None, f"{b.perfil_id} t={len(bodegas) or 'todas'} l={len(cats) or 'todos'}")
    olvidar(uid)
    return {"access_token": crear_token({"id": uid, "nombre": nombre}, 120), "token_type": "bearer", "usuario": nombre}


# ---------- soporte de acceso (clave en reloj, bloqueo por intentos) ----------
def _filas_reloj(usuario_id: str) -> list[dict]:
    with mysql_engine().connect() as c:
        return [dict(r) for r in c.execute(text(settings.auth_user_query), {"usuario": usuario_id.strip()}).mappings().all()]


def _tipo_hash(h: str) -> str:
    h = (h or "").strip()
    if not h:
        return "vacia"
    if h.startswith(("$2y$", "$2a$", "$2b$")):
        return "bcrypt"
    if len(h) == 32:
        return "md5"
    return "formato desconocido (" + str(len(h)) + " caracteres): el login no la acepta nunca"


@router.get("/{usuario_id}/acceso")
def acceso_usuario(usuario_id: str):
    """Diagnostico de por que alguien no entra: si existe en reloj, que tipo de clave tiene guardada (sin mostrarla),
    si esta activo en esta app y si esta bloqueado por intentos fallidos."""
    out: dict = {"usuario_id": usuario_id, **limite.estado(usuario_id)}
    try:
        filas = _filas_reloj(usuario_id)
        out["reloj"] = True
        out["filas_reloj"] = len(filas)
        out["tipo_clave"] = _tipo_hash(filas[0].get("password_hash")) if filas else None
    except Exception as e:  # noqa: BLE001
        out["reloj"] = False
        out["error_reloj"] = f"{type(e).__name__}: {str(e)[:160]}"
    with pg.connect() as c:
        r = c.execute(text("SELECT activo FROM ddmrp.usuario WHERE usuario_id = :u"), {"u": usuario_id.strip()}).first()
    out["en_app"] = r is not None
    out["activo_en_app"] = bool(r[0]) if r else False
    return out


@router.post("/{usuario_id}/desbloquear")
def desbloquear_usuario(usuario_id: str, user=Depends(usuario_actual)):
    estaba = limite.desbloquear(usuario_id)
    with pg.begin() as c:
        _audit(c, user, usuario_id.strip(), "desbloqueo_login", "bloqueado" if estaba else "sin bloqueo", None)
    return {"ok": True, "estaba_bloqueado": estaba}


class ClaveIn(BaseModel):
    clave: str


@router.post("/{usuario_id}/probar-clave")
def probar_clave(usuario_id: str, b: ClaveIn, user=Depends(usuario_actual)):
    """Compara la clave que el usuario dice tener contra la guardada en reloj. No la devuelve ni la guarda (el log solo dice si coincidio)
    y no cuenta como intento fallido de login. Si no coincide prueba variantes tipicas (espacios, mayusculas) para decir cual es el problema."""
    try:
        filas = _filas_reloj(usuario_id)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"No se pudo consultar reloj ({type(e).__name__})")
    if not filas:
        return {"coincide": False, "motivo": "El usuario no existe en reloj con ese código (revisa el código tal cual está en USUARIOS.CODIGO)"}
    guardada = filas[0].get("password_hash") or ""
    tipo = _tipo_hash(guardada)
    ok = verify_password(b.clave, guardada)
    pista = None
    if not ok:
        for nombre, v in (("tiene espacios al inicio o al final", b.clave.strip()), ("es igual pero en minúsculas", b.clave.lower()), ("es igual pero en mayúsculas", b.clave.upper())):
            if v != b.clave and verify_password(v, guardada):
                pista = f"No coincide tal cual, pero SÍ coincide si la clave {nombre}"
                break
    with pg.begin() as c:
        _audit(c, user, usuario_id.strip(), "probar_clave", None, "coincide" if ok else "no coincide")
    return {"coincide": ok, "tipo_clave": tipo, "filas_reloj": len(filas), "pista": pista,
            "motivo": None if ok else (pista or ("La clave guardada en reloj no es la que se escribió" if tipo in ("bcrypt", "md5") else "La clave guardada tiene un formato que esta app no puede verificar: hay que restablecerla en reloj"))}


class EnlaceIn(BaseModel):
    restablecer: str = ""


@router.get("/enlaces")
def leer_enlaces():
    with pg.connect() as c:
        v = c.execute(text("SELECT valor FROM ddmrp.ajuste_texto WHERE clave = 'url_restablecer_clave'")).scalar()
    return {"restablecer": v or ""}


@router.put("/enlaces")
def guardar_enlaces(b: EnlaceIn, user=Depends(usuario_actual)):
    """Enlace del boton «¿Olvidaste tu clave?» del login (la clave se cambia en reloj). Vacio = el login no muestra el boton."""
    v = (b.restablecer or "").strip()
    if v and not re.fullmatch(r"https?://[^\s<>\"']+", v):
        raise HTTPException(400, "El enlace debe empezar por https:// (o http://) y no llevar espacios")
    with pg.begin() as c:
        ant = c.execute(text("SELECT valor FROM ddmrp.ajuste_texto WHERE clave = 'url_restablecer_clave'")).scalar()
        c.execute(text("INSERT INTO ddmrp.ajuste_texto (clave, valor, actualizado) VALUES ('url_restablecer_clave', :v, now()) "
                       "ON CONFLICT (clave) DO UPDATE SET valor = EXCLUDED.valor, actualizado = now()"), {"v": v})
        _audit(c, user, "enlace_restablecer", "url", ant, v)
    return {"restablecer": v}


@router.put("/{usuario_id}")
def guardar_usuario(usuario_id: str, b: UsuarioIn, user=Depends(usuario_actual)):
    usuario_id = usuario_id.strip()
    if not usuario_id:
        raise HTTPException(400, "Falta el codigo del usuario (el mismo con el que entra en reloj)")
    bodegas = [x for x in dict.fromkeys(b.bodegas) if x and x != "*"]
    cats = [x for x in dict.fromkeys(b.categorias) if x and x != "*"]
    emps = [x for x in dict.fromkeys(b.empresas) if x in EMPRESAS]
    if len(emps) == len(EMPRESAS):
        emps = []         # las dos = sin restriccion
    correos = [x.strip() for x in re.split(r"[;,\s]+", b.email or "") if x.strip()]
    if any(not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", x) for x in correos):
        raise HTTPException(400, "El correo no es válido (varios se separan con ;)")
    email = ";".join(correos) or None
    solic = (b.solicitante or "").strip().upper() or None
    if solic and not re.fullmatch(r"[A-Z0-9]{1,5}", solic):
        raise HTTPException(400, "El solicitante son 1 a 5 letras o números (código del tercero en Siesa)")
    with pg.begin() as c:
        p = c.execute(text("SELECT permisos FROM ddmrp.perfil WHERE perfil_id = :p"), {"p": b.perfil_id}).first()
        if not p:
            raise HTTPException(400, "Perfil inexistente")
        if usuario_id == user["id"] and not _bootstrap(user["id"]):
            if not b.activo or not ({"admin", "admin_usuarios"} & set(p[0])):
                raise HTTPException(400, "No puedes desactivarte ni quitarte el acceso a Usuarios tu mismo")
        ant = c.execute(text("SELECT perfil_id || ' ' || activo FROM ddmrp.usuario WHERE usuario_id = :u"), {"u": usuario_id}).scalar()
        c.execute(text("INSERT INTO ddmrp.usuario (usuario_id, nombre, email, solicitante, perfil_id, activo, bodegas, categorias, empresas, actualizado) "
                       "VALUES (:u, :n, :m, :s, :p, :a, :b, :k, :e, now()) ON CONFLICT (usuario_id) DO UPDATE SET nombre = EXCLUDED.nombre, email = EXCLUDED.email, solicitante = EXCLUDED.solicitante, "
                       "perfil_id = EXCLUDED.perfil_id, activo = EXCLUDED.activo, bodegas = EXCLUDED.bodegas, "
                       "categorias = EXCLUDED.categorias, empresas = EXCLUDED.empresas, actualizado = now()"),
                  {"u": usuario_id, "n": b.nombre.strip() or usuario_id, "m": email, "s": solic, "p": b.perfil_id, "a": b.activo, "b": bodegas, "k": cats, "e": emps})
        sincronizar_rbac(c, usuario_id)
        _audit(c, user, usuario_id, "usuario", ant, f"{b.perfil_id} {b.activo} t={len(bodegas) or 'todas'} l={len(cats) or 'todos'} e={','.join(emps) or 'ambas'}")
    olvidar(usuario_id)       # la baja o el cambio de perfil vale ya, sin esperar al cache
    return {"ok": True}


@router.delete("/{usuario_id}")
def borrar_usuario(usuario_id: str, user=Depends(usuario_actual)):
    if usuario_id == user["id"]:
        raise HTTPException(400, "No puedes borrarte a ti mismo")
    with pg.begin() as c:
        c.execute(text("DELETE FROM ddmrp.rbac_asignacion WHERE usuario_id = :u"), {"u": usuario_id})
        n = c.execute(text("DELETE FROM ddmrp.usuario WHERE usuario_id = :u"), {"u": usuario_id}).rowcount
        if n:
            _audit(c, user, usuario_id, "usuario", "existia", None)
    olvidar(usuario_id)
    return {"ok": True, "eliminado": bool(n)}
