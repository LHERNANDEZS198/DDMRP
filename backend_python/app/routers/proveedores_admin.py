"""Administracion de los usuarios PROVEEDOR (solo quien tenga el permiso admin_proveedores): crear, asignar laboratorios por empresa, restablecer claves, enlace por correo,
configurar el correo (copiado del BPM) y ver el registro de accesos y descargas. Nunca se devuelve una clave guardada: la temporal se muestra una sola vez al generarla."""
import re
from datetime import date
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text
from .. import correo, limite, proveedores as pv
from ..db import pg
from ..security import requiere
from .proveedor import _doce_meses, correo_enlace, crear_enlace

router = APIRouter(prefix="/proveedores-admin", tags=["proveedores"], dependencies=[Depends(requiere("admin_proveedores"))])
EMPRESAS = ("05", "21")
RE_CORREO = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")


class Lab(BaseModel):
    empresa: str
    laboratorio: str


class ProveedorIn(BaseModel):
    usuario: str | None = None
    nombre: str = ""
    correo: str = ""
    telefono: str = ""
    nits: list[str] = []
    clave: str | None = None
    laboratorios: list[Lab] = []
    reportes: list[str] = list(pv.REPORTES)
    ver_costos: bool = False
    activo: bool = True
    vigente_desde: date | None = None
    vigente_hasta: date | None = None
    notas: str = ""
    tipo_negociacion: str = ""
    valor_mensual: float = 0
    enviar_enlace: bool = False


def _validar(b: ProveedorIn) -> None:
    if b.correo and not RE_CORREO.match(b.correo.strip()):
        raise HTTPException(400, "El correo no es valido")
    if any(r not in pv.REPORTES for r in b.reportes):
        raise HTTPException(400, "Reporte desconocido")
    if b.tipo_negociacion not in pv.TIPOS_NEGOCIACION:
        raise HTTPException(400, "Tipo de negociacion desconocido")
    if b.valor_mensual < 0 or b.valor_mensual > 9_999_999_999_999:
        raise HTTPException(400, "El valor mensual debe ser un numero positivo")
    if b.vigente_desde and b.vigente_hasta and b.vigente_desde > b.vigente_hasta:
        raise HTTPException(400, "La vigencia «desde» no puede ser posterior a «hasta»")
    if not b.laboratorios:
        raise HTTPException(400, "Asigna al menos un laboratorio")
    with pg.connect() as c:
        for lb in b.laboratorios:
            if lb.empresa not in EMPRESAS:
                raise HTTPException(400, f"Empresa invalida: {lb.empresa}")
            if not c.execute(text("SELECT 1 FROM ddmrp.maestro_item WHERE empresa = :e AND categoria = :l LIMIT 1"), {"e": lb.empresa, "l": lb.laboratorio}).first():
                raise HTTPException(400, f"El laboratorio {lb.laboratorio} no existe en la empresa {lb.empresa}")


def _guardar_labs(c, pid: int, labs: list[Lab]) -> None:
    c.execute(text("DELETE FROM ddmrp.proveedor_lab WHERE proveedor_id = :i"), {"i": pid})
    for lb in {(x.empresa, x.laboratorio) for x in labs}:
        c.execute(text("INSERT INTO ddmrp.proveedor_lab (proveedor_id, empresa, laboratorio) VALUES (:i, :e, :l)"), {"i": pid, "e": lb[0], "l": lb[1]})


@router.get("")
def lista():
    with pg.connect() as c:
        us = [dict(r) for r in c.execute(text("""SELECT id, usuario, nombre, correo, telefono, nits, debe_cambiar, activo, vigente_desde, vigente_hasta, reportes, ver_costos, notas, tipo_negociacion, valor_mensual, ultimo_acceso, clave_cambiada, creado, creado_por
                                                 FROM ddmrp.proveedor_usuario ORDER BY lower(usuario)""")).mappings()]
        labs = c.execute(text("SELECT proveedor_id, empresa, laboratorio FROM ddmrp.proveedor_lab ORDER BY 2, 3")).all()
    por: dict[int, list] = {}
    for pid, e, lab in labs:
        por.setdefault(pid, []).append({"empresa": e, "laboratorio": lab})
    for u in us:
        u["laboratorios"] = por.get(u["id"], [])
        u["bloqueado"] = _bloqueado(u["usuario"])
    return {"usuarios": us, "reportes": pv.REPORTES}


def _bloqueado(usuario: str) -> bool:
    try:
        limite.revisar("prov:" + usuario.lower())
        return False
    except Exception:       # noqa: BLE001  HTTPException 429
        return True


@router.get("/catalogo")
def catalogo():
    """Laboratorios (categoria del item) de cada empresa, para el selector."""
    with pg.connect() as c:
        r = c.execute(text("""SELECT mi.empresa, mi.categoria AS codigo, COALESCE(NULLIF(lb.nombre, ''), '') AS nombre, count(*)::int AS items
                              FROM ddmrp.maestro_item mi LEFT JOIN ddmrp.laboratorio lb ON lb.empresa = mi.empresa AND lb.codigo = mi.categoria
                              WHERE COALESCE(mi.categoria, '') <> '' GROUP BY 1, 2, 3 ORDER BY 1, 2""")).mappings()
        return [dict(x) for x in r]


@router.post("")
def crear(b: ProveedorIn, request: Request, user=Depends(requiere("admin_proveedores"))):
    usuario = (b.usuario or "").strip().lower() or (b.correo or "").strip().lower()      # sin usuario, se usa el correo
    if not pv.RE_USUARIO.match(usuario):
        raise HTTPException(400, "El usuario (o el correo si lo dejas vacio) debe tener de 3 a 80 caracteres: letras minusculas, numeros y . _ - @ +")
    _validar(b)
    if b.enviar_enlace and not b.correo:
        raise HTTPException(400, "Para enviar el enlace el usuario necesita un correo")
    clave = (b.clave or "").strip() or pv.clave_temporal()
    pv.validar_clave(clave, usuario)
    with pg.begin() as c:
        if c.execute(text("SELECT 1 FROM ddmrp.proveedor_usuario WHERE lower(usuario) = :u"), {"u": usuario}).first():
            raise HTTPException(409, "Ya existe un usuario con ese nombre")
        pid = c.execute(text("""INSERT INTO ddmrp.proveedor_usuario (usuario, nombre, correo, telefono, nits, clave_hash, debe_cambiar, activo, vigente_desde, vigente_hasta, reportes, ver_costos, notas, creado_por, tipo_negociacion, valor_mensual)
                                VALUES (:u, :n, :c, :t, :nits, :h, TRUE, :a, :vd, :vh, :r, :vc, :no, :cp, :tn, :vm) RETURNING id"""),
                        {"u": usuario, "n": b.nombre.strip(), "c": b.correo.strip(), "t": b.telefono.strip(), "nits": [x.strip() for x in b.nits if x.strip()], "h": pv.hashear(clave),
                         "a": b.activo, "vd": b.vigente_desde, "vh": b.vigente_hasta, "r": b.reportes, "vc": b.ver_costos, "no": b.notas.strip(), "cp": user["id"], "tn": b.tipo_negociacion, "vm": b.valor_mensual}).scalar()
        _guardar_labs(c, pid, b.laboratorios)
    pv.registrar("admin_crear", pid, usuario, f"por {user['id']}", pv.ip_de(request))
    res = {"id": pid, "usuario": usuario, "clave_temporal": None if b.enviar_enlace else clave}
    if b.enviar_enlace:
        res["correo"] = _enviar(pid, 48, True)
    return res


@router.put("/{pid:int}")
def editar(pid: int, b: ProveedorIn, request: Request, user=Depends(requiere("admin_proveedores"))):
    _validar(b)
    with pg.begin() as c:
        r = c.execute(text("""UPDATE ddmrp.proveedor_usuario SET nombre = :n, correo = :c, telefono = :t, nits = :nits, activo = :a, vigente_desde = :vd, vigente_hasta = :vh,
                              reportes = :r, ver_costos = :vc, notas = :no, tipo_negociacion = :tn, valor_mensual = :vm WHERE id = :i RETURNING usuario"""),
                      {"i": pid, "n": b.nombre.strip(), "c": b.correo.strip(), "t": b.telefono.strip(), "nits": [x.strip() for x in b.nits if x.strip()], "a": b.activo,
                       "vd": b.vigente_desde, "vh": b.vigente_hasta, "r": b.reportes, "vc": b.ver_costos, "no": b.notas.strip(), "tn": b.tipo_negociacion, "vm": b.valor_mensual}).first()
        if not r:
            raise HTTPException(404, "No existe ese usuario")
        _guardar_labs(c, pid, b.laboratorios)
    pv.registrar("admin_editar", pid, r[0], f"por {user['id']}", pv.ip_de(request))
    return {"ok": True}


class ClaveAdmin(BaseModel):
    clave: str | None = None


@router.post("/{pid:int}/clave")
def restablecer_clave(pid: int, b: ClaveAdmin, request: Request, user=Depends(requiere("admin_proveedores"))):
    """Pone una clave temporal (la que escribas o una generada). El proveedor debera cambiarla al entrar. Se muestra UNA vez."""
    u = pv.cargar(pid)
    if not u:
        raise HTTPException(404, "No existe ese usuario")
    clave = (b.clave or "").strip() or pv.clave_temporal()
    pv.validar_clave(clave, u["usuario"])
    with pg.begin() as c:
        c.execute(text("UPDATE ddmrp.proveedor_usuario SET clave_hash = :h, debe_cambiar = TRUE WHERE id = :i"), {"h": pv.hashear(clave), "i": pid})
        c.execute(text("UPDATE ddmrp.proveedor_reset SET usado = TRUE WHERE proveedor_id = :i"), {"i": pid})
    limite.acierto("prov:" + u["usuario"].lower())
    pv.registrar("admin_clave", pid, u["usuario"], f"por {user['id']}", pv.ip_de(request))
    return {"clave_temporal": clave}


def _enviar(pid: int, horas: float, invitacion: bool) -> dict:
    u = pv.cargar(pid)
    if not u["correo"]:
        return {"ok": False, "detalle": "El usuario no tiene correo"}
    enlace = crear_enlace(pid, horas)
    if not enlace:
        return {"ok": False, "detalle": "Falta la direccion de la aplicacion en Proveedores > Correo"}
    ok, det = correo_enlace(u, enlace, horas, invitacion)
    pv.registrar("admin_enlace_ok" if ok else "admin_enlace_fallo", pid, u["usuario"], "" if ok else det)
    return {"ok": ok, "detalle": det, "enviado_a": u["correo"] if ok else None}


@router.post("/{pid:int}/enlace")
def enviar_enlace(pid: int):
    if not pv.cargar(pid):
        raise HTTPException(404, "No existe ese usuario")
    return _enviar(pid, 48, False)


@router.post("/{pid:int}/desbloquear")
def desbloquear(pid: int):
    u = pv.cargar(pid)
    if not u:
        raise HTTPException(404, "No existe ese usuario")
    limite.acierto("prov:" + u["usuario"].lower())
    return {"ok": True}


@router.post("/{pid:int}/ver-como")
def ver_como(pid: int, request: Request, user=Depends(requiere("admin_proveedores"))):
    """Token temporal (30 min, sin renovacion) para ver el portal tal como lo ve ese proveedor. No sirve para cambiar nada: el portal es de solo lectura."""
    u = pv.cargar(pid)
    if not u:
        raise HTTPException(404, "No existe ese usuario")
    pv.registrar("admin_ver_como", pid, u["usuario"], f"por {user['id']}", pv.ip_de(request))
    return {"access_token": pv.crear_token(pid, u["nombre"] or u["usuario"], minutos=30, vista_previa=True), "usuario": u["nombre"] or u["usuario"]}


@router.get("/registro")
def registro(proveedor_id: int | None = None, usuario: str = "", evento: str = "", origen: str = "proveedores", limite_filas: int = 300):
    """origen: proveedores (lo que hacen ellos), admin (lo que hacemos nosotros) o todo."""
    n = min(max(limite_filas, 10), 2000)
    with pg.connect() as c:
        r = c.execute(text("""SELECT id, proveedor_id, usuario, evento, detalle, ip, fecha FROM ddmrp.proveedor_log
                              WHERE (CAST(:p AS int) IS NULL OR proveedor_id = :p)
                                AND (CAST(:u AS text) IS NULL OR usuario ILIKE :u)
                                AND (CAST(:e AS text) IS NULL OR evento = :e)
                                AND (:o = 'todo' OR (:o = 'admin' AND evento LIKE 'admin\\_%') OR (:o = 'proveedores' AND evento NOT LIKE 'admin\\_%'))
                              ORDER BY id DESC LIMIT :n"""),
                      {"p": proveedor_id, "u": f"%{usuario.strip()}%" if usuario.strip() else None, "e": evento.strip() or None, "o": origen if origen in ("admin", "todo") else "proveedores", "n": n}).mappings()
        return [dict(x) for x in r]


# ---- equivalencias de canal -> grupo (lo que ve el proveedor en «Por canal»)
class CanalGrupo(BaseModel):
    canal: str
    grupo: str = ""
    revisado: bool = False      # el administrador lo toco o lo confirmo: deja de salir como «nuevo»


class CanalesIn(BaseModel):
    empresa: str
    items: list[CanalGrupo]


@router.get("/canales")
def canales(empresa: str):
    """Canales reales de venta de la empresa (ultimos 12 meses y los ya equivalentes) con su grupo; lo que no tiene grupo el proveedor lo ve como «Otros»."""
    if empresa not in EMPRESAS:
        raise HTTPException(400, "Empresa no valida")
    d0, _ = _doce_meses()
    with pg.begin() as c:
        # los canales que aparecen y aun no tienen equivalencia se registran solos en «Otros» y quedan marcados como nuevos hasta que alguien los revise
        c.execute(text("""INSERT INTO ddmrp.proveedor_canal_grupo (empresa, canal, grupo, nuevo)
                          SELECT DISTINCT :e, COALESCE(canal, ''), 'Otros', TRUE FROM ddmrp.rep_venta_mes WHERE empresa = :e AND periodo >= :d
                          ON CONFLICT (empresa, canal) DO NOTHING"""), {"e": empresa, "d": d0})
        filas = [dict(r) for r in c.execute(text("""
            SELECT t.canal, COALESCE(v.venta, 0)::float8 AS venta, COALESCE(cg.grupo, '') AS grupo, COALESCE(cg.nuevo, FALSE) AS nuevo
            FROM (SELECT DISTINCT COALESCE(canal, '') AS canal FROM ddmrp.rep_venta_mes WHERE empresa = :e AND periodo >= :d
                  UNION SELECT canal FROM ddmrp.proveedor_canal_grupo WHERE empresa = :e) t
            LEFT JOIN (SELECT COALESCE(canal, '') AS canal, SUM(valor_bruto - descuento) AS venta FROM ddmrp.rep_venta_mes WHERE empresa = :e AND periodo >= :d GROUP BY 1) v ON v.canal = t.canal
            LEFT JOIN ddmrp.proveedor_canal_grupo cg ON cg.empresa = :e AND cg.canal = t.canal
            ORDER BY 4 DESC, 2 DESC, 1"""), {"e": empresa, "d": d0}).mappings()]
        grupos = [r[0] for r in c.execute(text("SELECT DISTINCT grupo FROM ddmrp.proveedor_canal_grupo WHERE empresa = :e ORDER BY 1"), {"e": empresa}).all()]
    return {"canales": filas, "grupos": grupos}


@router.put("/canales")
def guardar_canales(b: CanalesIn, request: Request, user=Depends(requiere("admin_proveedores"))):
    if b.empresa not in EMPRESAS:
        raise HTTPException(400, "Empresa no valida")
    n = 0
    with pg.begin() as c:
        for it in b.items:
            g = " ".join(it.grupo.split())
            if len(g) > 40:
                raise HTTPException(400, "El nombre del grupo no puede pasar de 40 caracteres")
            g = g or "Otros"      # vacio = «Otros»
            c.execute(text("""INSERT INTO ddmrp.proveedor_canal_grupo (empresa, canal, grupo, nuevo) VALUES (:e, :c, :g, FALSE)
                              ON CONFLICT (empresa, canal) DO UPDATE SET grupo = EXCLUDED.grupo, nuevo = ddmrp.proveedor_canal_grupo.nuevo AND NOT :r"""),
                      {"e": b.empresa, "c": it.canal, "g": g, "r": it.revisado})
            n += 1
    pv.registrar("admin_canales", None, str(user["id"]), f"{b.empresa}: {n} canales", pv.ip_de(request))
    return {"ok": True, "guardados": n}


# ---- correo (copiado del esquema del BPM)
@router.get("/correo")
def leer_correo():
    return correo.config_publica()


class CorreoIn(BaseModel):
    enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_secure: str = "starttls"
    smtp_user: str = ""
    smtp_pass: str | None = None
    from_address: str = ""
    nombre_remitente: str = "Laboratorios Funat"
    app_url: str = ""


@router.put("/correo")
def guardar_correo(b: CorreoIn):
    try:
        correo.guardar_config(b.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))
    return correo.config_publica()


class PruebaIn(BaseModel):
    para: str


@router.post("/correo/prueba")
def prueba_correo(b: PruebaIn):
    ok, det = correo.enviar(b.para, "Laboratorios Funat · prueba de correo", "<p>Este es un correo de prueba de DDMRP. Si lo ves, el envio funciona.</p>", "Este es un correo de prueba de DDMRP. Si lo ves, el envio funciona.")
    return {"ok": ok, "detalle": det}
