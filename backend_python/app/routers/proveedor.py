"""Portal del PROVEEDOR (/api/proveedor/*): solo lectura, solo lo de SUS laboratorios. Ver proveedores.py para las reglas de seguridad.
Cada consulta arma su filtro con `alcance()` (laboratorios de la empresa pedida, leidos de la base) y los filtros de la pantalla solo pueden recortarlo.
NO se reutilizan los informes de compras del personal: traen costo, margen y rentabilidad. Aqui cada columna se elige a proposito (ver el modulo de cada reporte).
Los parametros llegan por GET; el unico POST con sesion es cambiar la clave."""
import hashlib
import io
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from pydantic import BaseModel
from sqlalchemy import text
from .. import correo, limite, proveedores as pv
from ..activos import en_informes
from ..db import pg

router = APIRouter(prefix="/proveedor", tags=["proveedor"])
TOPE_FILAS = 20000
NOMBRE_EMPRESA = {"05": "Funat", "21": "Stores"}
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
ULTIMA = "ANY (SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado='ok' GROUP BY empresa)"
CONSIG_PLAN, CONSIG_CRIT = "007", "0001"       # mercancia en consignacion (igual que el informe del personal)


# ---------------------------------------------------------------- entrada: login, clave, olvide
class LoginIn(BaseModel):
    usuario: str
    clave: str


@router.post("/login")
def login(b: LoginIn, request: Request):
    usuario = b.usuario.strip().lower()
    with pg.connect() as c:
        # entra con el usuario o con el correo; si un correo lo comparten varios usuarios, solo sirve el usuario exacto (nunca se adivina cual)
        rs = c.execute(text("""SELECT id, nombre, clave_hash, lower(usuario) FROM ddmrp.proveedor_usuario
                               WHERE lower(usuario) = :u OR (correo <> '' AND lower(correo) = :u) ORDER BY (lower(usuario) = :u) DESC, id LIMIT 2"""), {"u": usuario}).all()
    r = rs[0] if rs and (rs[0][3] == usuario or len(rs) == 1) else None
    k = "prov:" + (r[3] if r else usuario)       # el bloqueo cuenta por usuario real, entre lo que escriba (usuario o correo)
    limite.revisar(k)
    ok = bool(r) and pv.verificar(b.clave, r[2])
    if not ok:
        limite.fallo(k)
        pv.registrar("login_fallido", r[0] if r else None, usuario[:80], "", pv.ip_de(request))
        raise HTTPException(401, "Credenciales invalidas")
    u = pv.cargar(r[0])
    motivo = pv.vigente(u)
    if motivo:
        pv.registrar("login_rechazado", u["id"], usuario, motivo, pv.ip_de(request))
        raise HTTPException(403, motivo)
    limite.acierto(k)
    with pg.begin() as c:
        c.execute(text("UPDATE ddmrp.proveedor_usuario SET ultimo_acceso = now() WHERE id = :i"), {"i": u["id"]})
    pv.registrar("login", u["id"], usuario, "", pv.ip_de(request))
    return {"access_token": pv.crear_token(u["id"], u["nombre"] or u["usuario"]), "token_type": "bearer", "usuario": u["nombre"] or u["usuario"], "debe_cambiar": u["debe_cambiar"]}


class ClaveIn(BaseModel):
    actual: str
    nueva: str


@router.post("/clave")
def cambiar_clave(b: ClaveIn, request: Request, u=Depends(pv.proveedor_actual)):
    if u["vista_previa"]:
        raise HTTPException(403, "En la vista previa no se puede cambiar la clave")
    k = "prov:" + u["usuario"].lower()
    limite.revisar(k)
    if not pv.verificar(b.actual, u["clave_hash"]):
        limite.fallo(k)
        raise HTTPException(400, "La clave actual no es correcta")
    pv.validar_clave(b.nueva, u["usuario"])
    if pv.verificar(b.nueva, u["clave_hash"]):
        raise HTTPException(400, "La clave nueva debe ser distinta de la actual")
    with pg.begin() as c:
        c.execute(text("UPDATE ddmrp.proveedor_usuario SET clave_hash = :h, debe_cambiar = FALSE, clave_cambiada = now() WHERE id = :i"), {"h": pv.hashear(b.nueva), "i": u["id"]})
    limite.acierto(k)
    pv.registrar("clave_cambiada", u["id"], u["usuario"], "", pv.ip_de(request))
    return {"ok": True}


class OlvideIn(BaseModel):
    usuario: str


def crear_enlace(proveedor_id: int, horas: float) -> str:
    """Token de un solo uso (se guarda solo su hash). Devuelve el enlace completo para la pantalla de restablecer."""
    tok = secrets.token_urlsafe(32)
    with pg.begin() as c:
        c.execute(text("UPDATE ddmrp.proveedor_reset SET usado = TRUE WHERE proveedor_id = :i AND NOT usado"), {"i": proveedor_id})
        c.execute(text("INSERT INTO ddmrp.proveedor_reset (proveedor_id, token_hash, vence) VALUES (:i, :h, :v)"),
                  {"i": proveedor_id, "h": hashlib.sha256(tok.encode()).hexdigest(), "v": datetime.now(timezone.utc) + timedelta(hours=horas)})
    base = correo.config().get("app_url", "").rstrip("/")
    return f"{base}/restablecer-clave?token={tok}" if base else ""


def correo_enlace(u: dict, enlace: str, horas: float, invitacion: bool) -> tuple[bool, str]:
    base = correo.config().get("app_url", "").rstrip("/")
    portal = f"{base}/portal-proveedores" if base else ""
    cuando = f"{int(horas)} horas" if horas >= 2 else "1 hora"
    titulo = "Crea tu clave de acceso" if invitacion else "Restablece tu clave"
    intro = "Se creo tu acceso al portal de proveedores de Laboratorios Funat." if invitacion else "Recibimos una solicitud para restablecer tu clave del portal de proveedores de Laboratorios Funat."
    html = (f"<div style='font-family:Arial,sans-serif;font-size:14px;color:#222'><p>Hola {u['nombre'] or u['usuario']},</p><p>{intro}</p>"
            f"<p><a href='{enlace}' style='background:#4a7c2a;color:#fff;padding:10px 18px;border-radius:6px;text-decoration:none'>{titulo}</a></p>"
            f"<p>Tu usuario es <b>{u['usuario']}</b>. El enlace sirve una sola vez y vence en {cuando}.</p>"
            + (f"<p>Despues, entra siempre por <a href='{portal}'>{portal}</a></p>" if portal else "") +
            f"<p style='color:#666'>Si no lo pediste, ignora este correo: tu clave no cambia.</p></div>")
    texto = f"Hola {u['nombre'] or u['usuario']},\n\n{intro}\n\n{titulo}: {enlace}\n\nTu usuario es {u['usuario']}. El enlace sirve una sola vez y vence en {cuando}.\nSi no lo pediste, ignora este correo." + (f"\nPara entrar al portal: {portal}" if portal else "")
    return correo.enviar(u["correo"], f"Laboratorios Funat · {titulo}", html, texto)


@router.post("/olvide")
def olvide(b: OlvideIn, request: Request):
    """Siempre responde lo mismo, exista o no el usuario: asi no se puede averiguar quien es proveedor."""
    ip = pv.ip_de(request)
    k = "olvide:" + ip
    limite.revisar(k); limite.fallo(k)           # tope por origen: cuenta cada solicitud (5 por ventana)
    dato = b.usuario.strip().lower()
    with pg.connect() as c:
        r = c.execute(text("SELECT id FROM ddmrp.proveedor_usuario WHERE (lower(usuario) = :d OR lower(correo) = :d) AND activo AND correo <> '' ORDER BY id LIMIT 1"), {"d": dato}).first()
    if r:
        u = pv.cargar(r[0])
        if not pv.vigente(u):
            enlace = crear_enlace(u["id"], 1)
            ok, det = correo_enlace(u, enlace, 1, False) if enlace else (False, "Falta la direccion de la aplicacion en Proveedores > Correo")
            pv.registrar("olvide_enviado" if ok else "olvide_fallo", u["id"], u["usuario"], "" if ok else det, ip)
    return {"ok": True, "mensaje": "Si los datos coinciden con un usuario activo, te enviamos un correo con el enlace para crear una clave nueva."}


class RestablecerIn(BaseModel):
    token: str
    nueva: str


@router.post("/restablecer")
def restablecer(b: RestablecerIn, request: Request):
    ip = pv.ip_de(request)
    k = "restablecer:" + ip
    limite.revisar(k)
    h = hashlib.sha256(b.token.encode()).hexdigest()
    with pg.connect() as c:
        r = c.execute(text("SELECT id, proveedor_id FROM ddmrp.proveedor_reset WHERE token_hash = :h AND NOT usado AND vence > now()"), {"h": h}).first()
    if not r:
        limite.fallo(k)
        raise HTTPException(400, "El enlace no es valido o ya vencio. Pide uno nuevo.")
    u = pv.cargar(r[1])
    if not u or pv.vigente(u):
        raise HTTPException(400, "El enlace no es valido o ya vencio. Pide uno nuevo.")
    pv.validar_clave(b.nueva, u["usuario"])
    with pg.begin() as c:
        c.execute(text("UPDATE ddmrp.proveedor_usuario SET clave_hash = :h, debe_cambiar = FALSE, clave_cambiada = now() WHERE id = :i"), {"h": pv.hashear(b.nueva), "i": u["id"]})
        c.execute(text("UPDATE ddmrp.proveedor_reset SET usado = TRUE WHERE proveedor_id = :i"), {"i": u["id"]})
    limite.acierto("prov:" + u["usuario"].lower())
    pv.registrar("clave_restablecida", u["id"], u["usuario"], "", ip)
    return {"ok": True}


# ---------------------------------------------------------------- quien soy
@router.get("/me")
def me(u=Depends(pv.proveedor_actual)):
    with pg.connect() as c:
        nombres = {(r[0], r[1]): r[2] for r in c.execute(text("SELECT empresa, codigo, nombre FROM ddmrp.laboratorio"))}
    emp: dict[str, list] = {}
    for e, lab in u["labs"]:
        emp.setdefault(e, []).append({"codigo": lab, "nombre": nombres.get((e, lab)) or ""})
    return {"id": u["id"], "usuario": u["usuario"], "nombre": u["nombre"], "correo": u["correo"], "debe_cambiar": u["debe_cambiar"] and not u["vista_previa"],
            "vista_previa": u["vista_previa"], "reportes": [r for r in u["reportes"] if r in pv.REPORTES], "ver_costos": u["ver_costos"],
            "empresas": [{"empresa": e, "nombre": NOMBRE_EMPRESA.get(e, e), "labs": v} for e, v in sorted(emp.items())]}


# ---------------------------------------------------------------- utilidades de los reportes
def _permitir(u: dict, reporte: str) -> None:
    if reporte not in u["reportes"]:
        raise HTTPException(403, "No tienes habilitado este reporte")


def _periodo(v: str | None, nombre: str, defecto: str) -> str:
    v = (v or "").strip() or defecto
    if not (v.isdigit() and len(v) == 6 and 1 <= int(v[4:]) <= 12):
        raise HTTPException(400, f"El periodo «{nombre}» debe ser AAAAMM (ej. 202610)")
    return v


def _doce_meses() -> tuple[str, str]:
    h = date.today()
    y, m = (h.year - 1, h.month + 1) if h.month < 12 else (h.year, 1)
    return f"{y}{m:02d}", f"{h.year}{h.month:02d}"


def _mes_cerrado() -> str:
    h = date.today()
    return f"{h.year - 1}12" if h.month == 1 else f"{h.year}{h.month - 1:02d}"


def _tres_meses() -> tuple[str, str]:
    """Ultimos 3 meses cerrados (desde, hasta) para la rotacion del inventario."""
    h = date.today()
    ym = h.year * 12 + h.month - 1            # mes en curso (base 0)
    f = lambda n: f"{n // 12}{n % 12 + 1:02d}"
    return f(ym - 3), f(ym - 1)


def _like(q: str | None) -> str | None:
    q = (q or "").strip()
    return f"%{q}%" if q else None


def _excel(nombre: str, hojas: list[tuple[str, list[str], list[list]]], u: dict, empresa: str, filtros: str, request: Request | None = None) -> Response:
    """Excel con valores (sin formulas). Los textos se escriben como texto aunque empiecen por = + - @ (asi un dato no puede convertirse en formula)."""
    wb = Workbook(); wb.remove(wb.active)
    for titulo, cab, filas in hojas:
        ws = wb.create_sheet(titulo[:31])
        for i, t in enumerate(cab, 1):
            c = ws.cell(row=1, column=i, value=t); c.font = Font(bold=True); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for n, f in enumerate(filas[:TOPE_FILAS], 2):
            for i, v in enumerate(f, 1):
                c = ws.cell(row=n, column=i, value=v)
                if isinstance(v, str):
                    c.data_type = "s"
        for i, t in enumerate(cab, 1):
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = max(12, min(48, len(t) + 4))
        ws.freeze_panes = "A2"
        if filas:
            ws.auto_filter.ref = ws.dimensions
    buf = io.BytesIO(); wb.save(buf)
    pv.registrar("descarga", u["id"], u["usuario"], f"{nombre} empresa={empresa} {filtros}"[:480], pv.ip_de(request) if request else "")
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{nombre}_{date.today().isoformat()}.xlsx"'})


_ULT_CONSULTA: dict[tuple, float] = {}
VENTANA_CONSULTA_S = 600


def _consulta(u: dict, request: Request, reporte: str, empresa: str, filtros: str) -> None:
    """Deja rastro de que el proveedor abrio un reporte (no de cada cambio de filtro: una fila por reporte y empresa cada 10 minutos)."""
    ahora = time.monotonic(); k = (u["id"], reporte, empresa)
    if ahora - _ULT_CONSULTA.get(k, -1e9) < VENTANA_CONSULTA_S:
        return
    if len(_ULT_CONSULTA) > 5000:
        _ULT_CONSULTA.clear()
    _ULT_CONSULTA[k] = ahora
    pv.registrar("consulta", u["id"], u["usuario"], f"{reporte} empresa={empresa} {filtros}".strip()[:480], pv.ip_de(request))


def _ctx(u: dict, reporte: str, empresa: str, labs: str | None) -> list[str]:
    _permitir(u, reporte)
    return pv.restringir(pv.alcance(u, empresa), labs)


# ---------------------------------------------------------------- 1. ventas
# Al proveedor nunca se le muestra el canal real: solo el grupo que definio el administrador (Proveedores > Canales); lo que no tiene equivalencia sale como «Otros».
GRUPO_CANAL = "COALESCE(NULLIF(cg.grupo, ''), 'Otros')"

def _ventas(u, empresa, desde, hasta, labs, q, canal) -> dict:
    d0, d1 = _doce_meses()
    desde, hasta = _periodo(desde, "desde", d0), _periodo(hasta, "hasta", d1)
    if desde > hasta:
        raise HTTPException(400, "«Desde» no puede ser posterior a «Hasta»")
    L = _ctx(u, "ventas", empresa, labs)
    p = {"emp": empresa, "labs": L, "d": desde, "h": hasta, "q": _like(q), "canal": (canal or "").strip() or None}
    base = f"""FROM ddmrp.rep_venta_mes x JOIN ddmrp.maestro_item mi ON mi.empresa = x.empresa AND mi.producto_id = x.producto_id
               LEFT JOIN ddmrp.laboratorio lb ON lb.empresa = mi.empresa AND lb.codigo = mi.categoria
               LEFT JOIN ddmrp.proveedor_canal_grupo cg ON cg.empresa = x.empresa AND cg.canal = COALESCE(x.canal, '')
               WHERE x.empresa = :emp AND mi.categoria = ANY(:labs) AND x.periodo BETWEEN :d AND :h AND {en_informes('x')}
                 AND (CAST(:q AS text) IS NULL OR x.producto_id ILIKE :q OR mi.descripcion ILIKE :q) AND (CAST(:canal AS text) IS NULL OR {GRUPO_CANAL} = :canal)"""
    with pg.connect() as c:
        k = dict(c.execute(text(f"SELECT count(DISTINCT x.producto_id)::int AS items, COALESCE(SUM(x.cantidad),0)::float8 AS unidades, COALESCE(SUM(x.valor_bruto - x.descuento),0)::float8 AS venta_neta {base}"), p).mappings().first())
        serie = [dict(r) for r in c.execute(text(f"SELECT x.periodo, SUM(x.cantidad)::float8 AS unidades, SUM(x.valor_bruto - x.descuento)::float8 AS venta_neta {base} GROUP BY 1 ORDER BY 1"), p).mappings()]
        canales = [dict(r) for r in c.execute(text(f"SELECT {GRUPO_CANAL} AS grupo, count(DISTINCT x.producto_id)::int AS items, SUM(x.cantidad)::float8 AS unidades, SUM(x.valor_bruto - x.descuento)::float8 AS venta_neta {base} GROUP BY 1 ORDER BY 4 DESC NULLS LAST"), p).mappings()]
        filas = [dict(r) for r in c.execute(text(f"""SELECT x.producto_id, COALESCE(mi.descripcion, '') AS descripcion, COALESCE(mi.categoria || ' - ' || NULLIF(lb.nombre, ''), mi.categoria, '') AS laboratorio,
                                                   SUM(x.cantidad)::float8 AS unidades, SUM(x.valor_bruto - x.descuento)::float8 AS venta_neta
                                                   {base} GROUP BY 1, 2, 3 ORDER BY 4 DESC NULLS LAST, 1 LIMIT {TOPE_FILAS}"""), p).mappings()]
        act = c.execute(text("SELECT max(fecha) FROM ddmrp.rep_actualizacion WHERE empresa = :e AND tarea LIKE 'ventas%'"), {"e": empresa}).scalar()
    # promedio mensual = total del periodo / meses calendario del rango (los meses sin venta cuentan como cero; el mes en curso cuenta completo)
    meses = (int(hasta[:4]) - int(desde[:4])) * 12 + int(hasta[4:6]) - int(desde[4:6]) + 1
    for r in filas + [k]:
        r["unidades_mes"] = r["unidades"] / meses
        r["venta_mes"] = r["venta_neta"] / meses
    k["meses"] = meses
    return {"desde": desde, "hasta": hasta, "kpis": k, "serie": serie, "canales": canales, "filas": filas, "actualizado": act.isoformat() if act else None}


@router.get("/ventas")
def ventas(request: Request, empresa: str, desde: str | None = None, hasta: str | None = None, labs: str | None = None, q: str | None = None, canal: str | None = None, u=Depends(pv.proveedor_al_dia)):
    d = _ventas(u, empresa, desde, hasta, labs, q, canal)
    _consulta(u, request, 'ventas', empresa, f"{d['desde']}-{d['hasta']} labs={labs or ''} q={q or ''} canal={canal or ''}")
    return d


@router.get("/ventas/excel")
def ventas_excel(request: Request, empresa: str, desde: str | None = None, hasta: str | None = None, labs: str | None = None, q: str | None = None, canal: str | None = None, u=Depends(pv.proveedor_al_dia)):
    d = _ventas(u, empresa, desde, hasta, labs, q, canal)
    hojas = [("Ventas por producto", ["Referencia", "Descripción", "Laboratorio", "Uds vendidas", "Venta neta", "Uds vendidas prom. mensual", "Venta neta prom. mensual"],
              [[r["producto_id"], r["descripcion"], r["laboratorio"], r["unidades"], r["venta_neta"], round(r["unidades_mes"], 2), round(r["venta_mes"], 2)] for r in d["filas"]]),
             ("Por mes", ["Periodo", "Uds vendidas", "Venta neta"], [[r["periodo"], r["unidades"], r["venta_neta"]] for r in d["serie"]]),
             ("Por canal", ["Canal", "Ítems", "Uds vendidas", "Venta neta"], [[r["grupo"], r["items"], r["unidades"], r["venta_neta"]] for r in d["canales"]])]
    return _excel("Ventas", hojas, u, empresa, f"{d['desde']}-{d['hasta']} labs={labs or ''} q={q or ''} canal={canal or ''}", request)


# ---------------------------------------------------------------- 2. inventario
def _inventario(u, empresa, labs, q, solo_con_stock) -> dict:
    L = _ctx(u, "inventario", empresa, labs)
    d3, h3 = _tres_meses()
    p = {"emp": empresa, "labs": L, "q": _like(q), "d3": d3, "h3": h3}
    sql = f"""SELECT mi.producto_id, COALESCE(mi.descripcion, '') AS descripcion, COALESCE(mi.categoria || ' - ' || NULLIF(lb.nombre, ''), mi.categoria, '') AS laboratorio,
                     COALESCE(ic.disp, 0)::float8 AS cedi, COALESCE(it.disp, 0)::float8 AS tiendas, GREATEST(COALESCE(ad.adu, 0), 0)::float8 AS rotacion
              FROM ddmrp.maestro_item mi
              LEFT JOIN ddmrp.laboratorio lb ON lb.empresa = mi.empresa AND lb.codigo = mi.categoria
              LEFT JOIN (SELECT producto_id, SUM(disponible) AS disp FROM ddmrp.inventario_cedi WHERE empresa = :emp GROUP BY 1) ic ON ic.producto_id = mi.producto_id
              LEFT JOIN (SELECT producto_id, SUM(disponible) AS disp FROM ddmrp.inventario_actual WHERE empresa = :emp GROUP BY 1) it ON it.producto_id = mi.producto_id
              LEFT JOIN (SELECT producto_id, SUM(cantidad) / 3.0 AS adu FROM ddmrp.rep_venta_mes WHERE empresa = :emp AND periodo BETWEEN :d3 AND :h3 GROUP BY 1) ad ON ad.producto_id = mi.producto_id
              WHERE mi.empresa = :emp AND mi.categoria = ANY(:labs) AND {en_informes('mi')} AND (CAST(:q AS text) IS NULL OR mi.producto_id ILIKE :q OR mi.descripcion ILIKE :q)
              ORDER BY 3, 1 LIMIT {TOPE_FILAS}"""
    with pg.connect() as c:
        filas = [dict(r) for r in c.execute(text(sql), p).mappings()]
        fecha = c.execute(text("SELECT max(fecha_corte) FROM ddmrp.inventario_cedi WHERE empresa = :e"), {"e": empresa}).scalar()
    for r in filas:
        r["total"] = r["cedi"] + r["tiendas"]
        r["dias_cobertura"] = round(r["total"] / (r["rotacion"] / 30), 1) if r["rotacion"] > 0 else None      # rotacion = ventas totales (CEDI + tiendas, todos los canales) de los ultimos 3 meses cerrados / 3; cobertura = existencia total / (rotacion / 30)
    filas = [r for r in filas if r["total"] > 0]      # el portal solo muestra lo que tiene existencia (sin opcion de ver el resto)
    k = {"items": len(filas), "cedi": sum(r["cedi"] for r in filas), "tiendas": sum(r["tiendas"] for r in filas), "total": sum(r["total"] for r in filas),
         "sin_stock": 0}
    return {"kpis": k, "filas": filas, "corte": fecha.isoformat() if fecha else None}


@router.get("/inventario")
def inventario(request: Request, empresa: str, labs: str | None = None, q: str | None = None, solo_con_stock: bool = False, u=Depends(pv.proveedor_al_dia)):
    d = _inventario(u, empresa, labs, q, solo_con_stock)
    _consulta(u, request, 'inventario', empresa, f"labs={labs or ''} q={q or ''}")
    return d


@router.get("/inventario/tiendas")
def inventario_tiendas(request: Request, empresa: str, producto_id: str, u=Depends(pv.proveedor_al_dia)):
    """Inventario de UN item por tienda. El item debe ser de uno de SUS laboratorios (si no, 404: no se confirma que exista)."""
    L = _ctx(u, "inventario", empresa, None)
    with pg.connect() as c:
        ok = c.execute(text("SELECT 1 FROM ddmrp.maestro_item WHERE empresa = :e AND producto_id = :p AND categoria = ANY(:l)"), {"e": empresa, "p": producto_id, "l": L}).first()
        if not ok:
            raise HTTPException(404, "Item no encontrado")
        filas = [dict(r) for r in c.execute(text("""SELECT i.bodega_id, COALESCE(b.descripcion, '') AS tienda, i.disponible::float8 AS disponible
                                                    FROM ddmrp.inventario_actual i LEFT JOIN ddmrp.maestro_bodega b ON b.empresa = i.empresa AND b.bodega_id = i.bodega_id
                                                    WHERE i.empresa = :e AND i.producto_id = :p AND i.disponible <> 0 ORDER BY 3 DESC, 1"""), {"e": empresa, "p": producto_id}).mappings()]
    return {"producto_id": producto_id, "filas": filas}


@router.get("/inventario/excel")
def inventario_excel(request: Request, empresa: str, labs: str | None = None, q: str | None = None, solo_con_stock: bool = False, u=Depends(pv.proveedor_al_dia)):
    d = _inventario(u, empresa, labs, q, solo_con_stock)
    hojas = [("Inventario", ["Referencia", "Descripción", "Laboratorio", "CEDI", "Tiendas", "Total", "Rotación (uds vendidas/mes, prom. 3 meses)", "Días de cobertura"],
              [[r["producto_id"], r["descripcion"], r["laboratorio"], r["cedi"], r["tiendas"], r["total"], r["rotacion"], r["dias_cobertura"]] for r in d["filas"]])]
    return _excel("Inventario", hojas, u, empresa, f"labs={labs or ''} q={q or ''}", request)


# ---------------------------------------------------------------- 3. ordenes de compra (pendientes y cumplimiento)
def _oc(u, empresa, desde, hasta, labs, q) -> dict:
    d0, d1 = _doce_meses()
    desde, hasta = _periodo(desde, "desde", d0), _periodo(hasta, "hasta", d1)
    L = _ctx(u, "oc", empresa, labs)
    nits = [n for n in (u["nits"] or []) if n]
    p = {"emp": empresa, "labs": L, "q": _like(q), "d": desde, "h": hasta, "nits": nits}
    filtro_nit = "AND (cardinality(CAST(:nits AS text[])) = 0 OR x.proveedor_id = ANY(CAST(:nits AS text[])))"
    with pg.connect() as c:
        pend = [dict(r) for r in c.execute(text(f"""SELECT t.documento, t.producto_id, COALESCE(mi.descripcion, '') AS descripcion, t.cantidad::float8 AS cantidad, t.fecha_oc, t.fecha_esperada,
                                                           GREATEST(current_date - t.fecha_esperada, 0) AS dias_atraso
                                                    FROM ddmrp.transitos t JOIN ddmrp.maestro_item mi ON mi.empresa = t.empresa AND mi.producto_id = t.producto_id
                                                    WHERE t.empresa = :emp AND t.documento LIKE 'OC-%' AND t.cantidad > 0 AND mi.categoria = ANY(:labs) AND {en_informes('mi')}
                                                      AND (CAST(:q AS text) IS NULL OR t.producto_id ILIKE :q OR mi.descripcion ILIKE :q)
                                                    ORDER BY t.fecha_esperada NULLS LAST, t.documento, t.producto_id LIMIT {TOPE_FILAS}"""), p).mappings()]
        base = f"""FROM ddmrp.rep_otif x JOIN ddmrp.maestro_item mi ON mi.empresa = x.empresa AND mi.producto_id = x.producto_id
                   WHERE x.empresa = :emp AND mi.categoria = ANY(:labs) AND x.periodo BETWEEN :d AND :h AND {en_informes('x')} {filtro_nit}
                     AND (CAST(:q AS text) IS NULL OR x.producto_id ILIKE :q OR mi.descripcion ILIKE :q)"""
        serie = [dict(r) for r in c.execute(text(f"""SELECT x.periodo, AVG(x.completa)::float8 AS infull, AVG(x.a_tiempo)::float8 AS ontime, AVG((x.completa * x.a_tiempo)::int)::float8 AS otif, count(*)::int AS lineas
                                                     {base} GROUP BY 1 ORDER BY 1"""), p).mappings()]
        tot = dict(c.execute(text(f"SELECT AVG(x.completa)::float8 AS infull, AVG(x.a_tiempo)::float8 AS ontime, AVG((x.completa * x.a_tiempo)::int)::float8 AS otif, count(*)::int AS lineas {base}"), p).mappings().first())
        lineas = [dict(r) for r in c.execute(text(f"""SELECT x.oc, x.producto_id, COALESCE(mi.descripcion, '') AS descripcion, x.fecha_oc, x.fecha_pactada, x.fecha_entrada,
                                                       x.cant_pedida::float8 AS pedida, x.cant_entrada::float8 AS entrada, x.a_tiempo, x.completa
                                                       {base} ORDER BY x.fecha_oc DESC NULLS LAST, x.oc, x.producto_id LIMIT 2000"""), p).mappings()]
    k = {"pendientes": len(pend), "ocs": len({r["documento"] for r in pend}), "unidades": sum(r["cantidad"] for r in pend), "atrasadas": sum(1 for r in pend if r["dias_atraso"] > 0), **tot}
    return {"desde": desde, "hasta": hasta, "kpis": k, "pendientes": pend, "serie": serie, "lineas": lineas, "filtrado_por_nit": bool(nits)}


@router.get("/oc")
def oc(request: Request, empresa: str, desde: str | None = None, hasta: str | None = None, labs: str | None = None, q: str | None = None, u=Depends(pv.proveedor_al_dia)):
    d = _oc(u, empresa, desde, hasta, labs, q)
    _consulta(u, request, 'oc', empresa, f"{d['desde']}-{d['hasta']} labs={labs or ''} q={q or ''}")
    return d


@router.get("/oc/excel")
def oc_excel(request: Request, empresa: str, desde: str | None = None, hasta: str | None = None, labs: str | None = None, q: str | None = None, u=Depends(pv.proveedor_al_dia)):
    d = _oc(u, empresa, desde, hasta, labs, q)
    si = lambda v: None if v is None else ("Sí" if v else "No")      # noqa: E731
    hojas = [("Pendientes por recibir", ["Orden", "Referencia", "Descripción", "Cantidad", "Fecha OC", "Fecha esperada", "Días de atraso"],
              [[r["documento"], r["producto_id"], r["descripcion"], r["cantidad"], r["fecha_oc"], r["fecha_esperada"], r["dias_atraso"]] for r in d["pendientes"]]),
             ("Cumplimiento por mes", ["Periodo", "Completas %", "A tiempo %", "OTIF %", "Líneas"],
              [[r["periodo"], None if r["infull"] is None else round(r["infull"] * 100, 1), None if r["ontime"] is None else round(r["ontime"] * 100, 1),
                None if r["otif"] is None else round(r["otif"] * 100, 1), r["lineas"]] for r in d["serie"]]),
             ("Líneas de OC", ["Orden", "Referencia", "Descripción", "Fecha OC", "Fecha pactada", "Fecha entrada", "Pedida", "Recibida", "A tiempo", "Completa"],
              [[r["oc"], r["producto_id"], r["descripcion"], r["fecha_oc"], r["fecha_pactada"], r["fecha_entrada"], r["pedida"], r["entrada"], si(r["a_tiempo"]), si(r["completa"])] for r in d["lineas"]])]
    return _excel("OrdenesCompra", hojas, u, empresa, f"{d['desde']}-{d['hasta']} labs={labs or ''} q={q or ''}", request)


# ---------------------------------------------------------------- 4. consignacion
def _consignacion(u, empresa, desde, hasta, labs, q, solo_ventas) -> dict:
    d = _periodo(desde, "desde", _mes_cerrado())
    h = _periodo(hasta, "hasta", d)
    if d > h:
        raise HTTPException(400, "«Desde» no puede ser posterior a «Hasta»")
    L = _ctx(u, "consignacion", empresa, labs)
    p = {"emp": empresa, "labs": L, "q": _like(q), "d": d, "h": h, "plan": CONSIG_PLAN, "crit": CONSIG_CRIT}
    sql = f"""SELECT mi.producto_id, COALESCE(mi.descripcion, '') AS descripcion, COALESCE(mi.categoria || ' - ' || NULLIF(lb.nombre, ''), mi.categoria, '') AS laboratorio,
                     COALESCE(icm.iva_tasa, 0)::float8 AS iva_tasa, COALESCE(icm.cotizacion, icm.cotizacion_siesa, icm.ultimo_costo, ci.costo, 0)::float8 AS costo,
                     COALESCE(ve.cantidad, 0)::float8 AS ventas, COALESCE(ivc.disp, 0)::float8 + COALESCE(ivt.disp, 0)::float8 AS inventario
              FROM ddmrp.item_criterio cn
              JOIN ddmrp.maestro_item mi ON mi.empresa = cn.empresa AND mi.producto_id = cn.producto_id
              LEFT JOIN ddmrp.laboratorio lb ON lb.empresa = mi.empresa AND lb.codigo = mi.categoria
              LEFT JOIN ddmrp.item_compra icm ON icm.empresa = mi.empresa AND icm.producto_id = mi.producto_id
              LEFT JOIN ddmrp.costo_item ci ON ci.empresa = mi.empresa AND ci.producto_id = mi.producto_id
              LEFT JOIN (SELECT producto_id, SUM(cantidad) AS cantidad FROM ddmrp.rep_venta_mes WHERE empresa = :emp AND periodo BETWEEN :d AND :h GROUP BY 1) ve ON ve.producto_id = mi.producto_id
              LEFT JOIN (SELECT producto_id, SUM(disponible) AS disp FROM ddmrp.inventario_cedi WHERE empresa = :emp GROUP BY 1) ivc ON ivc.producto_id = mi.producto_id
              LEFT JOIN (SELECT producto_id, SUM(disponible) AS disp FROM ddmrp.inventario_actual WHERE empresa = :emp GROUP BY 1) ivt ON ivt.producto_id = mi.producto_id
              WHERE cn.empresa = :emp AND cn.plan_id = :plan AND cn.criterio_id = :crit AND mi.categoria = ANY(:labs) AND {en_informes('mi')}
                AND (CAST(:q AS text) IS NULL OR mi.producto_id ILIKE :q OR mi.descripcion ILIKE :q)
              ORDER BY 3, 1 LIMIT {TOPE_FILAS}"""
    with pg.connect() as c:
        filas = [dict(r) for r in c.execute(text(sql), p).mappings()]
    filas = [r for r in filas if r["ventas"] != 0 or (not solo_ventas and r["inventario"] != 0)]
    costos = bool(u["ver_costos"])
    for r in filas:
        if costos:
            iva_und = r["costo"] * r["iva_tasa"] / 100
            r.update(costo_total=r["costo"] * r["ventas"], iva_total=iva_und * r["ventas"])
            r["total"] = r["costo_total"] + r["iva_total"]
        else:
            for k in ("costo", "iva_tasa"):
                r.pop(k)
    kpi = {"items": len(filas), "con_ventas": sum(1 for r in filas if r["ventas"]), "unidades": sum(r["ventas"] for r in filas), "inventario": sum(r["inventario"] for r in filas)}
    if costos:
        kpi.update(costo_total=sum(r["costo_total"] for r in filas), iva_total=sum(r["iva_total"] for r in filas), total=sum(r["total"] for r in filas))
    return {"desde": d, "hasta": h, "kpis": kpi, "filas": filas, "con_costos": costos}


@router.get("/consignacion")
def consignacion(request: Request, empresa: str, desde: str | None = None, hasta: str | None = None, labs: str | None = None, q: str | None = None, solo_ventas: bool = False, u=Depends(pv.proveedor_al_dia)):
    d = _consignacion(u, empresa, desde, hasta, labs, q, solo_ventas)
    _consulta(u, request, 'consignacion', empresa, f"{d['desde']}-{d['hasta']} labs={labs or ''} q={q or ''}")
    return d


@router.get("/consignacion/excel")
def consignacion_excel(request: Request, empresa: str, desde: str | None = None, hasta: str | None = None, labs: str | None = None, q: str | None = None, solo_ventas: bool = False, u=Depends(pv.proveedor_al_dia)):
    d = _consignacion(u, empresa, desde, hasta, labs, q, solo_ventas)
    cab = ["Referencia", "Descripción", "Laboratorio", "Ventas (uds)", "Inventario"]
    if d["con_costos"]:
        cab += ["Costo", "IVA %", "Costo total", "IVA total", "Total"]
    filas = []
    for r in d["filas"]:
        f = [r["producto_id"], r["descripcion"], r["laboratorio"], r["ventas"], r["inventario"]]
        if d["con_costos"]:
            f += [r["costo"], r["iva_tasa"], r["costo_total"], r["iva_total"], r["total"]]
        filas.append(f)
    return _excel("Consignacion", [("Consignación", cab, filas)], u, empresa, f"{d['desde']}-{d['hasta']} labs={labs or ''} q={q or ''}", request)
