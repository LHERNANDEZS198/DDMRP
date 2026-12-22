"""Alertas: resumen por zona y lista de zona roja de la ultima corrida. Mismos filtros que Control DDMRP (empresa, tienda, laboratorio,
criterio de items, item), resueltos en el servidor y siempre limitados a lo que el usuario puede leer."""
import time
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import text
from .. import excel
from ..db import pg
from ..security import usuario_actual, requiere
from ..modo import fijar_modo
from .control import _filtros

router = APIRouter(prefix="/alertas", tags=["alertas"], dependencies=[Depends(requiere("ver_alertas")), Depends(fijar_modo)])

ULTIMA = "ANY (SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado='ok' GROUP BY empresa)"   # la ultima corrida buena de CADA empresa (sus filas solo existen bajo su propia corrida)
BASE = "FROM ddmrp.v_sugerencias_informe s LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = s.empresa AND mi.producto_id = s.producto_id"
BASE_C = BASE + " LEFT JOIN ddmrp.costo_item ci ON ci.empresa = s.empresa AND ci.producto_id = s.producto_id"
# unidades que sobran (sobre el tope verde ajustado, solo en sobrestock) o faltan (distancia al tope verde, en las demas zonas); x costo promedio = plata
SOBRAN = "CASE WHEN s.zona::text = 'EXCESO' THEN GREATEST(s.flujo_neto - GREATEST(s.tog_aj, 0), 0) ELSE 0 END"
FALTAN = "CASE WHEN s.zona::text <> 'EXCESO' THEN GREATEST(s.tog_aj - s.flujo_neto, 0) ELSE 0 END"

_CACHE: dict = {}      # resumen por (corrida del motor, permisos y filtros): el calculo recorre todo el buffer (3-5 s); se reutiliza 5 min
_CACHE_TTL = 300


def _donde(user, bodegas, labs, q, empresa, crit) -> tuple[str, dict]:
    cond, p = _filtros(user, bodegas, labs, q, None, None, empresa, crit=crit)   # permisos + solo items activos + filtros elegidos
    return " AND ".join([f"s.ejecucion_id = {ULTIMA}"] + cond), p


@router.get("/resumen")
def resumen(bodegas: str | None = None, labs: str | None = None, q: str | None = None, empresa: str | None = None, crit: str | None = None,
            user=Depends(usuario_actual)):
    w, p = _donde(user, bodegas, labs, q, empresa, crit)
    with pg.connect() as c:
        ej = c.execute(text(f"SELECT string_agg(id::text, ',' ORDER BY id) FROM ddmrp.ejecucion_motor WHERE id = {ULTIMA}")).scalar()   # cambia si corre el motor de cualquier empresa
        clave = (ej, w, repr(sorted((k, repr(v)) for k, v in p.items())))
        hit = _CACHE.get(clave)
        if hit and time.time() - hit[0] < _CACHE_TTL:
            return hit[1]
        res = [dict(r) for r in c.execute(text(f"""
            SELECT s.zona::text AS zona, count(*) n,
                   COALESCE(sum({SOBRAN}) FILTER (WHERE NOT s.condenado), 0)::float8 AS sobran,
                   COALESCE(sum({FALTAN}) FILTER (WHERE NOT s.condenado), 0)::float8 AS faltan,
                   COALESCE(sum({SOBRAN} * ci.costo) FILTER (WHERE NOT s.condenado), 0)::float8 AS sobran_costo,
                   COALESCE(sum({FALTAN} * ci.costo) FILTER (WHERE NOT s.condenado), 0)::float8 AS faltan_costo,
                   count(*) FILTER (WHERE NOT s.condenado AND ci.costo IS NULL AND ({SOBRAN} + {FALTAN}) > 0) AS sin_costo,
                   COALESCE(sum(s.inventario * ci.costo), 0)::float8 AS inv_costo     -- inventario de hoy a costo: base de los % del total
            {BASE_C} WHERE {w} GROUP BY 1"""), p).mappings()]
    if len(_CACHE) >= 64:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[clave] = (time.time(), res)
    return res


ZONAS = ("ROJA", "AMARILLA", "VERDE", "EXCESO", "NO_APLICA")


@router.get("/zona-roja")
def zona_roja(bodegas: str | None = None, labs: str | None = None, q: str | None = None, empresa: str | None = None, crit: str | None = None,
              zona: str = "ROJA", limit: int = Query(5000, ge=1, le=20000), user=Depends(usuario_actual)):
    """{total, filas}: lista de la zona elegida (por defecto la roja). total = cuantas hay con los filtros; filas = las primeras `limit`
    (las mas vacias primero), con el stock del CEDI antes y despues de repartir lo sugerido a todas las tiendas de la empresa."""
    zona = zona.upper()
    if zona not in ZONAS:
        raise HTTPException(400, f"zona debe ser una de {list(ZONAS)}")
    w, p = _donde(user, bodegas, labs, q, empresa, crit)
    w += " AND s.zona::text = :zona AND NOT s.condenado"; p["zona"] = zona
    with pg.connect() as c:
        # el informe se recorre UNA vez a una tabla temporal y de ahi salen el conteo, las filas y los totales (antes eran 3 recorridos completos: 17 s en prod)
        c.execute(text(f"""CREATE TEMP TABLE _zr ON COMMIT DROP AS
            SELECT s.empresa, s.producto_id, mi.descripcion, s.bodega_id, s.inventario, s.en_transito, s.flujo_neto, s.tor, s.tog_aj, s.pct_buffer, s.cantidad_sugerida,
                   s.stock_cedi::float8 AS stock_cedi, s.adu::float8 AS rotacion, s.adu,
                   {SOBRAN}::float8 AS sobran, {FALTAN}::float8 AS faltan, ci.costo::float8 AS costo,
                   ({SOBRAN} * ci.costo)::float8 AS sobran_costo, ({FALTAN} * ci.costo)::float8 AS faltan_costo
            {BASE_C} WHERE {w}"""), p)
        total = c.execute(text("SELECT count(*) FROM _zr")).scalar()
        filas = [dict(r) for r in c.execute(text("""
            SELECT empresa, producto_id, descripcion, bodega_id, inventario, en_transito, flujo_neto, tor, tog_aj, pct_buffer, cantidad_sugerida, stock_cedi, rotacion,
                   sobran, faltan, costo, sobran_costo, faltan_costo FROM _zr ORDER BY pct_buffer LIMIT :lim"""), {"lim": limit}).mappings()]
        # totales de TODA la lista con estos filtros (no solo de las filas que se alcanzan a mostrar)
        totales = dict(c.execute(text("""
            SELECT COALESCE(sum(inventario), 0)::float8 AS inventario, COALESCE(sum(en_transito), 0)::float8 AS en_transito, COALESCE(sum(flujo_neto), 0)::float8 AS flujo_neto,
                   COALESCE(sum(cantidad_sugerida), 0)::float8 AS cantidad_sugerida, COALESCE(sum(adu), 0)::float8 AS rotacion,
                   COALESCE(sum(sobran), 0)::float8 AS sobran, COALESCE(sum(faltan), 0)::float8 AS faltan,
                   COALESCE(sum(sobran_costo), 0)::float8 AS sobran_costo, COALESCE(sum(faltan_costo), 0)::float8 AS faltan_costo,
                   count(*) FILTER (WHERE costo IS NULL AND (sobran + faltan) > 0) AS sin_costo
            FROM _zr""")).mappings().one())
        if filas:   # lo que se reparte de cada item entre TODAS las tiendas de la empresa (no solo las filtradas), calculado aparte
            tot = {(e, pr): v for e, pr, v in c.execute(text(
                f"SELECT empresa, producto_id, SUM(cantidad_sugerida)::float8 FROM ddmrp.sugerencias_envio WHERE ejecucion_id = {ULTIMA} AND NOT condenado "
                "AND producto_id = ANY(:ps) GROUP BY 1, 2"), {"ps": list({f['producto_id'] for f in filas})}).all()}
            for f in filas:
                f["cedi_despues"] = None if f["stock_cedi"] is None else f["stock_cedi"] - tot.get((f["empresa"], f["producto_id"]), 0.0)
    return {"total": total, "filas": filas, "zona": zona, "totales": totales}


COLS_EXCEL = [{"t": "Empresa", "k": "empresa", "w": 9}, {"t": "Bodega", "k": "bodega_id", "w": 10}, {"t": "Nombre tienda", "k": "bodega_nombre", "w": 28},
              {"t": "Producto", "k": "producto_id", "w": 11}, {"t": "Descripción", "k": "descripcion", "w": 44},
              {"t": "Inventario", "k": "inventario", "f": "int"}, {"t": "Tránsito", "k": "en_transito", "f": "int"}, {"t": "Flujo neto", "k": "flujo_neto", "f": "int"},
              {"t": "TOR", "k": "tor", "f": "int"}, {"t": "TOG aj.", "k": "tog_aj", "f": "int"},
              {"t": "Sobran (u.)", "k": "sobran", "f": "int"}, {"t": "Faltan (u.)", "k": "faltan", "f": "int"},
              {"t": "Rotación (uds/mes)", "k": "rotacion", "f": "dec2"}, {"t": "Cobertura (días)", "k": "cob_dias", "f": "dec1"}, {"t": "TOG (días)", "k": "tog_dias", "f": "dec1"},
              {"t": "% buffer", "k": "pct_buffer", "f": "dec1"}, {"t": "Sugerido", "k": "cantidad_sugerida", "f": "int"},
              {"t": "CEDI antes", "k": "stock_cedi", "f": "int"}, {"t": "CEDI después", "k": "cedi_despues", "f": "int"},
              {"t": "Costo unitario $", "k": "costo", "f": "cop"}, {"t": "Sobra a costo $", "k": "sobran_costo", "f": "cop"}, {"t": "Falta a costo $", "k": "faltan_costo", "f": "cop"}]


@router.get("/excel")
def exportar(bodegas: str | None = None, labs: str | None = None, q: str | None = None, empresa: str | None = None, crit: str | None = None,
             zona: str = "ROJA", user=Depends(usuario_actual)):
    """Excel de la lista de la zona elegida con los mismos filtros de la pantalla, COMPLETA (la pantalla corta a 5.000 filas) y con las mismas columnas más el nombre de la tienda,
    el costo y la cobertura en días. Una hoja Filtros deja constancia de qué se filtró y los totales de toda la lista."""
    d = zona_roja(bodegas, labs, q, empresa, crit, zona, 1_000_000, user)
    filas = d["filas"]
    with pg.connect() as c:
        nombres = {(e, b): n for e, b, n in c.execute(text("SELECT empresa, bodega_id, descripcion FROM ddmrp.maestro_bodega")).all()}
    for f in filas:
        f["bodega_nombre"] = nombres.get((f["empresa"], f["bodega_id"])) or ""
        a = float(f.get("rotacion") or 0) / 30      # ADU es mensual: la cobertura se da en días de venta (float: flujo_neto y tog_aj llegan como Decimal)
        f["cob_dias"] = float(f["flujo_neto"]) / a if a > 0 and f.get("flujo_neto") is not None else None
        f["tog_dias"] = float(f["tog_aj"]) / a if a > 0 and f.get("tog_aj") is not None else None
    wb = excel.libro()
    excel.hoja(wb, f"Zona {d['zona'].lower()}", COLS_EXCEL, filas, fijar=5)
    t = d["totales"]
    excel.hoja_texto(wb, "Filtros", [("Reporte", f"Alertas · zona {d['zona'].lower()}"), ("Generado", datetime.now().strftime("%Y-%m-%d %H:%M")),
                                     ("Usuario", f"{user.get('nombre', '')} ({user.get('id', '')})"), ("Empresa", empresa or "todas"), ("Tiendas", bodegas or "todas"),
                                     ("Laboratorios", labs or "todos"), ("Criterios de items", crit or ""), ("Búsqueda", q or ""), ("Filas", d["total"]),
                                     ("Total inventario", round(t["inventario"])), ("Total tránsito", round(t["en_transito"])), ("Total sobran (u.)", round(t["sobran"])),
                                     ("Total faltan (u.)", round(t["faltan"])), ("Sobra a costo $", round(t["sobran_costo"])), ("Falta a costo $", round(t["faltan_costo"])),
                                     ("Nota", "Sin items condenados. Sobran/Faltan son la distancia al tope verde ajustado (TOG aj.), no el sugerido del motor.")])
    return Response(excel.a_bytes(wb), media_type=excel.XLSX,
                    headers={"Content-Disposition": f'attachment; filename="alertas_{d["zona"].lower()}_{datetime.now():%Y%m%d_%H%M}.xlsx"'})
