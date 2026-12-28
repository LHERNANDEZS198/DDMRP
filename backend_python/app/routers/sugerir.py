"""Sugerir abastecimiento. Vendedoras (permiso «sugerir_abastecimiento»): eligen una tienda de sus zonas de reloj, ven inventario, transito, dias de inventario y el sugerido
del DDMRP, ponen su cantidad y envian la solicitud. Aprobadores (permiso «aprobar_abastecimiento»): ven lo pendiente por empresa, con la zona del buffer y la clase i-abc,
cambian la cantidad o rechazan; lo aprobado entra a la matriz de despacho como fila APROBADA (ver app/sugerir.py). Queda quien monto cada solicitud, para que tienda y cuando."""
import logging
from datetime import date
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from .. import bitacora, sugerir
from ..db import pg
from ..security import requiere, empresas_permitidas, EMPRESAS
from .despacho import SIN_ENVIO, CON_CEDI, ACTIVO

router = APIRouter(prefix="/sugerir", tags=["sugerir"])
log = logging.getLogger("sugerir")
MAX_LINEAS = 300
MAX_CANT = 100000


VENTA_3M = ("(SELECT COALESCE(sum(v.cantidad), 0)::float8 / 3.0 FROM ddmrp.ventas_mensual v WHERE v.empresa = s.empresa AND v.bodega_id = s.bodega_id "
            "AND v.producto_id = s.producto_id AND v.mes = ANY(CAST(:meses AS text[])))")


def _meses_3() -> list[str]:
    """Los 3 meses completos anteriores al actual (YYYYMM): la venta mensual que se muestra es su promedio."""
    hoy = date.today(); y, m = hoy.year, hoy.month
    out = []
    for _ in range(3):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        out.append(f"{y:04d}{m:02d}")
    return out


def _ultima(emp: str) -> str:
    return f"(SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado = 'ok' AND empresa = '{emp}')"


def _tienda_permitida(c, user, empresa: str, bodega: str) -> dict:
    t = next((x for x in sugerir.tiendas_de(c, user["id"]) if x["empresa"] == empresa and x["bodega_id"] == bodega), None)
    if not t:
        raise HTTPException(403, "Esa tienda no esta en tus zonas")
    return t


# ---------------------------------------------------------------- vendedora
@router.get("/tiendas")
def tiendas(user=Depends(requiere("sugerir_abastecimiento"))):
    with pg.connect() as c:
        t = sugerir.tiendas_de(c, user["id"])
    z = sugerir.zonas_de(user["id"])
    return {"tiendas": t, "zonas": z["zonas"], "reloj_ok": z["ok"]}


@router.get("/laboratorios")
def laboratorios(empresa: str, bodega_id: str, user=Depends(requiere("sugerir_abastecimiento"))):
    if empresa not in EMPRESAS:
        raise HTTPException(400, "Empresa no valida")
    with pg.connect() as c:
        _tienda_permitida(c, user, empresa, bodega_id)
        r = c.execute(text(f"""SELECT mi.categoria AS codigo, COALESCE(NULLIF(btrim(lb.nombre), ''), mi.categoria) AS nombre, count(*) AS items
                               FROM ddmrp.sugerencias_envio s JOIN ddmrp.maestro_item mi ON mi.empresa = s.empresa AND mi.producto_id = s.producto_id
                                    LEFT JOIN ddmrp.laboratorio lb ON lb.empresa = mi.empresa AND lb.codigo = mi.categoria
                               WHERE s.ejecucion_id = {_ultima(empresa)} AND s.empresa = :e AND s.bodega_id = :b AND s.zona::text <> 'NO_APLICA'
                                 AND {CON_CEDI} AND {SIN_ENVIO} AND {ACTIVO} AND mi.categoria IS NOT NULL
                               GROUP BY 1, 2 ORDER BY 2"""), {"e": empresa, "b": bodega_id})
        return [dict(x) for x in r.mappings()]


@router.get("/items")
def items(empresa: str, bodega_id: str, laboratorio: str | None = None, q: str | None = None, limit: int = 300, user=Depends(requiere("sugerir_abastecimiento"))):
    if empresa not in EMPRESAS:
        raise HTTPException(400, "Empresa no valida")
    limit = max(1, min(int(limit), 500))
    with pg.connect() as c:
        _tienda_permitida(c, user, empresa, bodega_id)
        busca = bool(q and q.strip())
        r = c.execute(text(f"""SELECT s.producto_id, mi.descripcion, mi.categoria AS laboratorio, COALESCE(NULLIF(btrim(lb.nombre), ''), mi.categoria) AS laboratorio_nombre,
                                      s.inventario::float8 AS inventario, s.en_transito::float8 AS en_transito, s.adu::float8 AS adu,
                                      s.cantidad_sugerida::float8 AS sugerido, s.unidad_despacho::float8 AS unidad_despacho, {VENTA_3M} AS venta_mensual
                               FROM ddmrp.sugerencias_envio s JOIN ddmrp.maestro_item mi ON mi.empresa = s.empresa AND mi.producto_id = s.producto_id
                                    LEFT JOIN ddmrp.laboratorio lb ON lb.empresa = mi.empresa AND lb.codigo = mi.categoria
                               WHERE s.ejecucion_id = {_ultima(empresa)} AND s.empresa = :e AND s.bodega_id = :b AND {CON_CEDI} AND {SIN_ENVIO} AND {ACTIVO}
                                 AND (CAST(:l AS text) IS NULL OR mi.categoria = :l)
                                 AND (:busca OR s.zona::text <> 'NO_APLICA')
                                 AND (NOT :busca OR s.producto_id ILIKE :q OR mi.descripcion ILIKE :q)
                               ORDER BY (s.cantidad_sugerida > 0) DESC, mi.descripcion LIMIT :n"""),
                      {"e": empresa, "b": bodega_id, "l": laboratorio or None, "busca": busca, "q": f"%{(q or '').strip()}%", "n": limit, "meses": _meses_3()})
        filas = []
        for x in r.mappings():
            d = dict(x)
            adu = d.pop("adu") or 0
            d["dias_inventario"] = round(d["inventario"] / (adu / 30), 1) if adu and adu > 0 and d["inventario"] is not None else None
            filas.append(d)
        return filas


class Linea(BaseModel):
    producto_id: str
    cantidad: float


class Nueva(BaseModel):
    empresa: str
    bodega_id: str
    nota: str = ""
    lineas: list[Linea]


@router.post("/solicitudes")
def crear(b: Nueva, user=Depends(requiere("sugerir_abastecimiento"))):
    if b.empresa not in EMPRESAS:
        raise HTTPException(400, "Empresa no valida")
    if not b.lineas:
        raise HTTPException(400, "Agrega al menos un item")
    if len(b.lineas) > MAX_LINEAS:
        raise HTTPException(400, f"Maximo {MAX_LINEAS} items por solicitud")
    pedido: dict[str, float] = {}
    for ln in b.lineas:
        if not ln.producto_id.strip() or not (0 < ln.cantidad <= MAX_CANT):
            raise HTTPException(400, f"Cantidad no valida para {ln.producto_id!r} (entre 0 y {MAX_CANT})")
        pedido[ln.producto_id.strip()] = pedido.get(ln.producto_id.strip(), 0) + float(ln.cantidad)
    with pg.begin() as c:
        t = _tienda_permitida(c, user, b.empresa, b.bodega_id)
        datos = {r["producto_id"]: r for r in c.execute(text(f"""SELECT s.producto_id, s.inventario::float8 AS inv, s.en_transito::float8 AS tr, s.adu::float8 AS adu,
                                    s.cantidad_sugerida::float8 AS sug, s.zona::text AS zona
                             FROM ddmrp.sugerencias_envio s
                             WHERE s.ejecucion_id = {_ultima(b.empresa)} AND s.empresa = :e AND s.bodega_id = :b AND s.producto_id = ANY(:p)
                               AND {CON_CEDI} AND {SIN_ENVIO} AND {ACTIVO}"""), {"e": b.empresa, "b": b.bodega_id, "p": list(pedido)}).mappings()}
        malos = [p for p in pedido if p not in datos]
        if malos:
            raise HTTPException(400, "Estos items no se pueden pedir para la tienda (no existen, estan inactivos, sin stock en el CEDI o su laboratorio no se envia): " + ", ".join(malos[:10]))
        sid = c.execute(text("""INSERT INTO ddmrp.solicitud_abast (empresa, bodega_id, zona, solicitante, solicitante_nombre, nota) VALUES (:e, :b, :z, :u, :n, :t) RETURNING id"""),
                        {"e": b.empresa, "b": b.bodega_id, "z": t.get("zona"), "u": user["id"], "n": user.get("nombre") or user["id"], "t": (b.nota or "").strip()[:500]}).scalar()
        for p, q in pedido.items():
            d = datos[p]
            dias = round(d["inv"] / (d["adu"] / 30), 1) if d["adu"] and d["adu"] > 0 and d["inv"] is not None else None
            c.execute(text("""INSERT INTO ddmrp.solicitud_abast_linea (solicitud_id, producto_id, cantidad_pedida, sugerido, inventario, en_transito, dias_inventario, zona_buffer)
                              VALUES (:s, :p, :q, :sug, :i, :t, :d, :z)"""), {"s": sid, "p": p, "q": q, "sug": d["sug"], "i": d["inv"], "t": d["tr"], "d": dias, "z": d["zona"]})
    sugerir.precalentar_clases(b.empresa, b.bodega_id)      # la clase i-abc queda lista antes de que quien aprueba abra la pantalla
    bitacora.evento("aprobacion", bitacora.usuario_de(user), f"Solicitud de abastecimiento #{sid}: {len(pedido)} items para {b.bodega_id} ({b.empresa})",
                    {"solicitud": sid, "tienda": b.bodega_id, "empresa": b.empresa, "items": len(pedido)})
    return {"ok": True, "id": sid, "items": len(pedido)}


@router.get("/historial")
def historial(user=Depends(requiere("sugerir_abastecimiento"))):
    """Lo que la persona pidio (tienda, item, cantidad, fecha). No muestra el resultado."""
    with pg.connect() as c:
        r = c.execute(text("""SELECT s.id, s.creada, s.empresa, s.bodega_id, COALESCE(NULLIF(btrim(b.descripcion), ''), s.bodega_id) AS tienda, s.nota,
                                     l.producto_id, mi.descripcion, l.cantidad_pedida::float8 AS cantidad
                              FROM ddmrp.solicitud_abast s JOIN ddmrp.solicitud_abast_linea l ON l.solicitud_id = s.id
                                   LEFT JOIN ddmrp.abast_bitacora b ON b.empresa = s.empresa AND b.bodega_id = s.bodega_id
                                   LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = s.empresa AND mi.producto_id = l.producto_id
                              WHERE s.solicitante = :u ORDER BY s.id DESC, mi.descripcion LIMIT 1500"""), {"u": user["id"]})
        return [dict(x) for x in r.mappings()]


# ---------------------------------------------------------------- aprobador
def _empresas_ok(user, empresa: str | None) -> list[str]:
    perm = empresas_permitidas(user["id"]) or list(EMPRESAS)
    if empresa and empresa not in ("*", ""):
        if empresa not in perm:
            raise HTTPException(403, f"Tu usuario no tiene asignada la empresa {empresa}")
        return [empresa]
    return list(perm)


@router.get("/pendientes")
def pendientes(empresa: str | None = None, estado: str = "pendiente", user=Depends(requiere("aprobar_abastecimiento"))):
    """Lineas por aprobar (o ya resueltas) con los datos de HOY de la matriz: inventario, transito, dias de inventario, zona del buffer, clase i-abc y sugerido nuestro,
    junto a lo que se pidio. Los filtros (tienda, laboratorio, texto) se hacen en la tabla."""
    if estado not in ("pendiente", "aprobada", "despachada", "rechazada", "anulada", "todas"):
        raise HTTPException(400, "Estado no valido")
    emps = _empresas_ok(user, empresa)
    with pg.connect() as c:
        filas = [dict(x) for x in c.execute(text("""
            SELECT l.id, l.solicitud_id, s.creada, s.empresa, s.bodega_id, COALESCE(NULLIF(btrim(b.descripcion), ''), s.bodega_id) AS tienda, s.zona AS zona_reloj,
                   s.solicitante, COALESCE(NULLIF(s.solicitante_nombre, ''), s.solicitante) AS solicitante_nombre, s.nota,
                   l.producto_id, mi.descripcion, mi.categoria AS laboratorio, COALESCE(NULLIF(btrim(lb.nombre), ''), mi.categoria) AS laboratorio_nombre,
                   l.cantidad_pedida::float8 AS cantidad_pedida, l.cantidad_aprobada::float8 AS cantidad_aprobada, l.estado,
                   l.sugerido::float8 AS sugerido_al_pedir, l.inventario::float8 AS inventario_al_pedir, l.en_transito::float8 AS transito_al_pedir, l.dias_inventario::float8 AS dias_al_pedir,
                   COALESCE(NULLIF(l.resuelto_nombre, ''), l.resuelto_por) AS resuelto_por, l.resuelto_en, l.nota_resolucion, l.despachada_en,
                   g.inventario::float8 AS inventario, g.en_transito::float8 AS en_transito, g.adu::float8 AS adu, g.zona::text AS zona, g.cantidad_sugerida::float8 AS sugerido,
                   g.stock_cedi::float8 AS stock_cedi, g.unidad_despacho::float8 AS unidad_despacho,
                   (SELECT COALESCE(sum(v.cantidad), 0)::float8 / 3.0 FROM ddmrp.ventas_mensual v WHERE v.empresa = s.empresa AND v.bodega_id = s.bodega_id
                       AND v.producto_id = l.producto_id AND v.mes = ANY(CAST(:meses AS text[]))) AS venta_mensual
            FROM ddmrp.solicitud_abast_linea l JOIN ddmrp.solicitud_abast s ON s.id = l.solicitud_id
                 LEFT JOIN ddmrp.abast_bitacora b ON b.empresa = s.empresa AND b.bodega_id = s.bodega_id
                 LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = s.empresa AND mi.producto_id = l.producto_id
                 LEFT JOIN ddmrp.laboratorio lb ON lb.empresa = mi.empresa AND lb.codigo = mi.categoria
                 LEFT JOIN ddmrp.sugerencias_envio g ON g.empresa = s.empresa AND g.bodega_id = s.bodega_id AND g.producto_id = l.producto_id
                      AND g.ejecucion_id = (SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado = 'ok' AND empresa = s.empresa)
            WHERE s.empresa = ANY(:e) AND (:st = 'todas' OR l.estado = :st)
            ORDER BY l.id DESC LIMIT 5000"""), {"e": emps, "st": estado, "meses": _meses_3()}).mappings()]
    clases: dict[tuple, dict | None] = {}
    for f in filas:         # la clase i-abc solo se lee de la cache (rapido); lo que falta lo pide la pantalla aparte en /clases para no hacer esperar la lista
        k = (f["empresa"], f["bodega_id"])
        if k not in clases:
            clases[k] = sugerir.clase_en_cache(*k) if estado in ("pendiente", "todas") else {}
        f["clase"] = (clases[k] or {}).get(f["producto_id"])
        adu = f.pop("adu") or 0
        f["dias_inventario"] = round(f["inventario"] / (adu / 30), 1) if adu > 0 and f["inventario"] is not None else None
    faltan = sorted({k for k, v in clases.items() if v is None})
    return {"filas": filas, "clases_faltan": [{"empresa": e, "bodega_id": b} for e, b in faltan]}


@router.get("/clases")
def clases(empresa: str, bodegas: str, user=Depends(requiere("aprobar_abastecimiento"))):
    """Clase i-abc de los items de unas tiendas (separadas por coma): {tienda: {producto: clase}}. La primera vez tras correr el motor tarda unos segundos."""
    _empresas_ok(user, empresa)
    lista = [b.strip() for b in bodegas.split(",") if b.strip()][:60]
    if empresa not in EMPRESAS or not lista:
        raise HTTPException(400, "Empresa o tiendas no validas")
    return sugerir.clases_de(empresa, lista)


class Resolver(BaseModel):
    ids: list[int]
    accion: str                                # aprobar | rechazar | anular
    cantidades: dict[str, float] = {}          # id de linea -> cantidad a aprobar (si cambia lo pedido)
    nota: str = ""


@router.post("/resolver")
def resolver(b: Resolver, user=Depends(requiere("aprobar_abastecimiento"))):
    if b.accion not in ("aprobar", "rechazar", "anular") or not b.ids:
        raise HTTPException(400, "Elige una accion y al menos una linea")
    permitidas = _empresas_ok(user, None)
    nombre = user.get("nombre") or user["id"]
    hechas, empresas_tocadas = 0, set()
    with pg.begin() as c:
        for lid in dict.fromkeys(b.ids):
            f = c.execute(text("""SELECT l.estado, l.cantidad_pedida::float8, s.empresa FROM ddmrp.solicitud_abast_linea l JOIN ddmrp.solicitud_abast s ON s.id = l.solicitud_id
                                  WHERE l.id = :i FOR UPDATE OF l"""), {"i": lid}).first()
            if not f or f[2] not in permitidas:
                continue
            est, pedida, emp = f
            if b.accion == "anular":          # solo lo aprobado que aun no salio
                if est != "aprobada":
                    continue
                nuevo, cant = "anulada", None
            elif est != "pendiente":
                continue
            elif b.accion == "rechazar":
                nuevo, cant = "rechazada", None
            else:
                cant = float(b.cantidades.get(str(lid), pedida))
                if not (0 < cant <= MAX_CANT):
                    raise HTTPException(400, f"Cantidad no valida en la linea {lid} (entre 0 y {MAX_CANT}; para no enviar nada, rechazala)")
                nuevo = "aprobada"
            c.execute(text("""UPDATE ddmrp.solicitud_abast_linea SET estado = :n, cantidad_aprobada = COALESCE(:q, cantidad_aprobada), resuelto_por = :u, resuelto_nombre = :nm, resuelto_en = now(),
                                     nota_resolucion = :t, aplicada_ejecucion = CASE WHEN CAST(:n AS text) = 'anulada' THEN aplicada_ejecucion ELSE NULL END
                                     WHERE id = :i"""),
                      {"n": nuevo, "q": cant, "u": user["id"], "nm": nombre, "t": (b.nota or "").strip()[:500] or None, "i": lid})
            hechas += 1
            empresas_tocadas.add(emp)
        pasadas = {}
        for emp in empresas_tocadas:       # lo aprobado entra YA a la matriz de la ultima corrida (las anuladas salen de ahi si no se habian enviado)
            if b.accion == "anular":
                _quitar_de_matriz(c, emp)
            pasadas[emp] = sugerir.aplicar(c, emp)
    bitacora.evento("aprobacion", bitacora.usuario_de(user), f"Solicitudes de abastecimiento: {hechas} lineas ({b.accion})", {"lineas": hechas, "accion": b.accion})
    return {"ok": True, "resueltas": hechas, "matriz": pasadas}


def _quitar_de_matriz(c, empresa: str):
    """Una linea anulada ya aplicada a la matriz: su cantidad se descuenta de la fila APROBADA (si queda en 0 la fila vuelve a PENDIENTE)."""
    eid = c.execute(text("SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado = 'ok' AND empresa = :e"), {"e": empresa}).scalar()
    if not eid:
        return
    # las lineas anuladas que se habian aplicado a esta corrida: su cantidad aprobada se resta de la fila (solo de esas filas)
    grupos = c.execute(text("""SELECT s.bodega_id, l.producto_id, sum(l.cantidad_aprobada)::float8 FROM ddmrp.solicitud_abast_linea l JOIN ddmrp.solicitud_abast s ON s.id = l.solicitud_id
                               WHERE s.empresa = :e AND l.estado = 'anulada' AND l.aplicada_ejecucion = :x GROUP BY 1, 2"""), {"e": empresa, "x": eid}).all()
    for bodega, prod, q in grupos:
        r = c.execute(text("""UPDATE ddmrp.sugerencias_envio SET cantidad_aprobada = GREATEST(COALESCE(cantidad_aprobada, 0) - :q, 0)
                              WHERE ejecucion_id = :x AND empresa = :e AND bodega_id = :b AND producto_id = :p AND estado = 'APROBADA' RETURNING cantidad_aprobada"""),
                      {"q": q or 0, "x": eid, "e": empresa, "b": bodega, "p": prod}).first()
        if r is not None and float(r[0] or 0) <= 0:
            c.execute(text("""UPDATE ddmrp.sugerencias_envio SET estado = 'PENDIENTE'::ddmrp.estado_sugerencia, cantidad_aprobada = NULL, aprobado_por = NULL, aprobado_en = NULL
                              WHERE ejecucion_id = :x AND empresa = :e AND bodega_id = :b AND producto_id = :p"""), {"x": eid, "e": empresa, "b": bodega, "p": prod})
    c.execute(text("""UPDATE ddmrp.solicitud_abast_linea l SET aplicada_ejecucion = NULL FROM ddmrp.solicitud_abast s
                      WHERE s.id = l.solicitud_id AND s.empresa = :e AND l.estado = 'anulada' AND l.aplicada_ejecucion IS NOT NULL"""), {"e": empresa})      # ya restadas: no se restan dos veces


@router.get("/contadores")
def contadores(user=Depends(requiere("aprobar_abastecimiento"))):
    emps = _empresas_ok(user, None)
    with pg.connect() as c:
        n = c.execute(text("""SELECT count(*) FROM ddmrp.solicitud_abast_linea l JOIN ddmrp.solicitud_abast s ON s.id = l.solicitud_id
                              WHERE l.estado = 'pendiente' AND s.empresa = ANY(:e)"""), {"e": emps}).scalar()
    return {"pendientes": int(n or 0)}
