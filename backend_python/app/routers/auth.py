import logging
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import OAuth2PasswordRequestForm
from ..auth.mysql_auth import autenticar, sigue_activo
from ..security import crear_token, usuario_actual, asignaciones, permisos, empresas_permitidas, EMPRESAS, activo_en_app, olvidar

router = APIRouter(prefix="/auth", tags=["auth"])
from ..config import settings
from .. import limite
log = logging.getLogger("auth")


@router.post("/login")
def login(request: Request, form: OAuth2PasswordRequestForm = Depends()):
    ip = limite.ip_cliente(request)
    limite.revisar_login(form.username, ip)          # bloqueado por intentos fallidos (ese usuario desde esa IP, o esa IP): ni se consulta reloj
    try:
        u = autenticar(form.username, form.password)
    except Exception as e:  # reloj inalcanzable, columna inexistente, etc.: no es una clave mala
        log.exception("Fallo consultando el MySQL de reloj")
        raise HTTPException(503, f"No se pudo consultar reloj ({type(e).__name__}). Revisa AUTH_MYSQL_* y los logs del backend.")
    if not u or str(u["id"]).startswith(("prueba:", "prov:")):
        limite.fallo_login(form.username, ip)
        log.warning("Login fallido de %r desde %s", form.username[:64], ip)
        raise HTTPException(401, "Credenciales invalidas")
    limite.acierto_login(form.username, ip)
    try:      # vendedora con zonas en reloj y sin usuario en esta app: queda registrada con el perfil Vendedora (solo ve «Sugerir abastecimiento»)
        from .. import sugerir
        sugerir.aprovisionar(u["id"], u["nombre"])
    except Exception:       # noqa: BLE001  el alta automatica nunca debe impedir entrar
        log.exception("No se pudo registrar automaticamente a %s", u["id"])
    olvidar(u["id"])       # al entrar se pregunta de nuevo (no se confia en lo recordado)
    if not activo_en_app(u["id"]):
        raise HTTPException(403, "Tu usuario esta inactivo o no tiene acceso a esta aplicacion: pide que te habiliten en Usuarios")
    if settings.auth_activo_query.strip() and sigue_activo(u["id"]) is False:
        raise HTTPException(403, "Tu usuario ya no esta activo en reloj")
    return {"access_token": crear_token(u), "token_type": "bearer", "usuario": u["nombre"]}


@router.get("/enlaces")
def enlaces():
    """Publico (lo usa la pantalla de login, antes de entrar): solo el enlace del boton «¿Olvidaste tu clave?». Se edita en Usuarios."""
    from sqlalchemy import text
    from ..db import pg
    try:
        with pg.connect() as c:
            v = c.execute(text("SELECT valor FROM ddmrp.ajuste_texto WHERE clave = 'url_restablecer_clave'")).scalar()
    except Exception:  # noqa: BLE001  tabla aun sin crear: el login no debe caerse por esto
        v = ""
    return {"restablecer": (v or "").strip()}


@router.get("/me")
def me(user=Depends(usuario_actual)):
    a = asignaciones(user["id"])
    fun = permisos(user["id"])
    sugiere = False       # «Sugerir abastecimiento» solo se muestra a quien tiene tiendas en sus zonas de reloj (o si reloj no respondio: no se le esconde por eso)
    if "sugerir_abastecimiento" in fun:
        try:
            from .. import sugerir
            from ..db import pg
            with pg.connect() as c:
                sugiere = bool(sugerir.tiendas_de(c, user["id"])) or not sugerir.zonas_de(user["id"])["ok"]
        except Exception:       # noqa: BLE001
            log.exception("No se pudo revisar las tiendas de %s", user["id"])
            sugiere = True
    return {**user, "funciones": sorted(fun), "sugiere": sugiere, "es_admin": any(x["es_admin"] for x in a), "alcance": a,
            "empresas": empresas_permitidas(user["id"]) or list(EMPRESAS)}


@router.post("/salir-prueba")
def salir_prueba(user=Depends(usuario_actual)):
    """Termina un 'Ver como perfil': borra el usuario temporal. Solo actua sobre usuarios 'prueba:*'."""
    from sqlalchemy import text
    from ..db import pg
    if not str(user["id"]).startswith("prueba:"):
        return {"ok": True, "eliminado": False}
    with pg.begin() as c:
        c.execute(text("DELETE FROM ddmrp.rbac_asignacion WHERE usuario_id = :u"), {"u": user["id"]})
        c.execute(text("DELETE FROM ddmrp.vista_guardada WHERE usuario_id = :u"), {"u": user["id"]})
        c.execute(text("DELETE FROM ddmrp.usuario WHERE usuario_id = :u"), {"u": user["id"]})
    olvidar(user["id"])
    return {"ok": True, "eliminado": True}
