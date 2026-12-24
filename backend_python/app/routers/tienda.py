"""Vista por tienda: ventas (unidades, pesos, margen), inventario, GMROI y rotacion mes a mes, zonas del buffer por dia, comparativo (mismo periodo del anio anterior y
promedio de las tiendas de su clase) y pareto de items y laboratorios. Las ventas estan por mes (ventas_mensual); el inventario y las zonas tienen historia diaria."""
import logging
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
import re
from datetime import date
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from ..activos import solo_activos_informe as solo_activos      # informes: sin las categorias ocultas (Suministros); el abastecimiento usa activos.solo_activos
from ..db import pg
from ..security import filtro_sql_permisos, requiere, empresas_permitidas, asignaciones
from .control import FROM as CTRL_FROM, ULTIMA

log = logging.getLogger(__name__)
router = APIRouter(prefix="/tienda", tags=["tienda"])
_MES = re.compile(r"^\d{6}$")
_CACHE: dict = {}          # misma consulta del mismo usuario en pocos minutos: se devuelve lo ya calculado (la vista de todas las tiendas tarda)
_CACHE_TTL = 300


def _meses(desde: str, hasta: str) -> list[str]:
    if not (_MES.match(desde) and _MES.match(hasta)) or desde > hasta:
        raise HTTPException(400, "Elige un rango de meses valido (desde <= hasta)")
    y, m = int(desde[:4]), int(desde[4:])
    out = []
    while f"{y:04d}{m:02d}" <= hasta:
        out.append(f"{y:04d}{m:02d}"); m += 1
        if m == 13: y, m = y + 1, 1
        if len(out) > 36:
            raise HTTPException(400, "Maximo 36 meses")
    return out


def _ant(m: str) -> str:
    return f"{int(m[:4]) - 1:04d}{m[4:]}"


def _clase_abc(filas: list[dict], clave: str, a: float = 80.0, b: float = 95.0) -> None:
    """Clase ABC por el aporte acumulado de `clave` (los que no aportan quedan en C)."""
    tot = sum(max(f[clave] or 0.0, 0.0) for f in filas)
    acum = 0.0
    for f in sorted(filas, key=lambda x: -(x[clave] or 0.0)):
        v = max(f[clave] or 0.0, 0.0)
        acum += v
        pct = 100.0 * acum / tot if tot > 0 else 100.0
        f["pct_acum"] = round(pct, 1)
        f["clase"] = "A" if v > 0 and (pct - 100.0 * v / tot) < a else ("B" if v > 0 and (pct - 100.0 * v / tot) < b else "C")


@router.get("")
def vista(desde: str, hasta: str, bodega: str | None = None, empresa: str | None = None, bodegas: str | None = None, labs: str | None = None, comparar: bool = True,
          user=Depends(requiere("ver_control"))):
    """Una tienda (bodega + empresa) o varias: bodegas = lista «empresa:bodega» separada por comas (p. ej. 05:SV021,05:GN413)."""
    # la huella cambia al traer ventas (venta diaria nueva) o al correr el ETL / el motor: asi no se devuelve una respuesta vieja de antes de la carga
    try:
        with pg.connect() as c:
            huella = tuple(str(x) for x in c.execute(text("SELECT (SELECT count(*) || '/' || COALESCE(max(fecha)::text, '') FROM ddmrp.ventas_dia), "
                                                        "(SELECT count(*) FILTER (WHERE estado::text = 'ok') || '/' || COALESCE(max(inicio)::text, '') FROM ddmrp.bitacora WHERE tipo::text IN ('ventas', 'etl', 'motor'))")).one())
    except Exception:
        huella = ()
    clave = (user["id"], bodega, empresa, bodegas, desde, hasta, labs, comparar, huella)
    hit = _CACHE.get(clave)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        return hit[1]
    try:
        r = _vista(bodega, empresa, bodegas, desde, hasta, labs, comparar, user)
        if len(_CACHE) >= 32:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[clave] = (time.time(), r)
        return r
    except HTTPException:
        raise
    except Exception as e:      # que la pantalla muestre la causa en vez de un "Internal Server Error" mudo
        log.exception("tienda")
        fr = traceback.extract_tb(e.__traceback__)[-1]
        raise HTTPException(500, f"Vista por tienda: {type(e).__name__}: {str(e).strip()[:400]} (tienda.py linea {fr.lineno}: {(fr.line or '').strip()[:200]})")


def _vista(bodega, empresa, bodegas, desde, hasta, labs, comparar, user):
    pares = []
    if bodegas:
        for x in bodegas.split(","):
            e_, _, b_ = x.strip().partition(":")
            if e_ and b_ and (e_, b_) not in pares:
                pares.append((e_, b_))
    elif bodega and empresa:
        pares = [(empresa, bodega)]
    if not pares:
        raise HTTPException(400, "Elige al menos una tienda")
    if len(pares) > 400:
        raise HTTPException(400, "Demasiadas tiendas")
    perm = empresas_permitidas(user["id"])
    for e_ in {e for e, _ in pares}:
        if e_ not in ("05", "21"):
            raise HTTPException(400, "Elige la empresa")
        if perm and e_ not in perm:
            raise HTTPException(403, f"Tu usuario no tiene asignada la empresa {e_}")
    una = len(pares) == 1
    empresa, bodega = pares[0]       # con varias tiendas solo se usan para el comparativo de una sola tienda
    sel = lambda a: f"({a}.empresa, {a}.bodega_id) IN (SELECT unnest(CAST(:emps AS text[])), unnest(CAST(:bods AS text[])))"     # la(s) tienda(s) elegida(s)
    meses = _meses(desde, hasta)
    ant = [_ant(m) for m in meses]
    lista_labs = [("" if x == "(sin laboratorio)" else x) for x in (labs or "").split(",") if x.strip()]
    wp, p = filtro_sql_permisos(user, "a.bodega_id", "mi.categoria")
    p.update(emp=empresa, bod=bodega, ms=meses, ma=meses + ant, emps=[e for e, _ in pares], bods=[b for _, b in pares])
    cl = " AND COALESCE(mi.categoria, '') = ANY(:labs)" if lista_labs else ""
    if lista_labs:
        p["labs"] = lista_labs
    ventas_from = """FROM ddmrp.ventas_mensual a
        LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = a.empresa AND mi.producto_id = a.producto_id
        LEFT JOIN ddmrp.costo_item ci ON ci.empresa = a.empresa AND ci.producto_id = a.producto_id"""
    base = f"{sel('a')} AND {wp}{cl}"
    f_ini, f_fin = date(int(desde[:4]), int(desde[4:]), 1), date(int(hasta[:4]) + (int(hasta[4:]) == 12), int(hasta[4:]) % 12 + 1, 1)
    # Cada bloque abre su propia conexion y corre en paralelo (la vista de varias tiendas tardaba ~26 s sumando las consultas una tras otra)
    tiempos: dict[str, int] = {}
    # con varias tiendas y mas de 3 meses, las zonas por dia son millones de filas de buffer_historia: se toma una foto por semana (mas los ultimos dias)
    semanal = (not una) and (f_fin - f_ini).days > 92
    mues = " AND ((h.fecha - CAST(:fi AS date)) % 7 = 0 OR h.fecha >= CURRENT_DATE - 2)" if semanal else ""

    def _q_info():
        t0 = time.time()
        with pg.connect() as c:
            info = c.execute(text("SELECT mb.descripcion AS nombre, tc.clase FROM ddmrp.maestro_bodega mb LEFT JOIN ddmrp.v_tienda_clase tc ON tc.empresa = mb.empresa AND tc.bodega_id = mb.bodega_id "
                                  "WHERE mb.empresa = :emp AND mb.bodega_id = :bod LIMIT 1"), {"emp": empresa, "bod": bodega}).mappings().first() if una else None
        tiempos["info"] = int((time.time() - t0) * 1000)
        return info

    def _q_vm():
        t0 = time.time()
        with pg.connect() as c:
            # --- ventas por mes (y las del mismo periodo del anio anterior)
            vm: dict[str, dict] = {}
            for mes, cant, val, vcc, cv in c.execute(text(f"""
                SELECT a.mes, sum(a.cantidad)::float8, sum(a.valor)::float8, sum(a.valor) FILTER (WHERE ci.costo IS NOT NULL)::float8,
                       sum(a.cantidad * ci.costo)::float8 {ventas_from} WHERE {base} AND a.mes = ANY(:ma) GROUP BY a.mes"""), p):
                vm[mes] = {"unidades": cant or 0.0, "venta": val or 0.0, "margen": (vcc or 0.0) - (cv or 0.0), "venta_con_costo": vcc or 0.0}
        tiempos["vm"] = int((time.time() - t0) * 1000)
        return vm

    def _q_clase_prom():
        t0 = time.time()
        with pg.connect() as c:
            # --- promedio de las tiendas de la misma clase (mismos meses y laboratorios)
            clase_prom: dict[str, dict] = {}
            if info and info["clase"]:
                pc = {"emp": empresa, "bod": bodega, "ms": meses, "clase": info["clase"]}
                clc = " AND COALESCE(mi.categoria, '') = ANY(:labs)" if lista_labs else ""
                if lista_labs:
                    pc["labs"] = lista_labs
                for mes, nt, cant, val in c.execute(text(f"""
                    SELECT a.mes, count(DISTINCT a.bodega_id), sum(a.cantidad)::float8, sum(a.valor)::float8
                    FROM ddmrp.ventas_mensual a JOIN ddmrp.v_tienda_clase tc ON tc.empresa = a.empresa AND tc.bodega_id = a.bodega_id AND tc.clase = :clase
                    LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = a.empresa AND mi.producto_id = a.producto_id
                    WHERE a.empresa = :emp AND a.bodega_id <> :bod AND a.mes = ANY(:ms){clc} GROUP BY a.mes"""), pc):
                    if nt:
                        clase_prom[mes] = {"unidades": (cant or 0.0) / nt, "venta": (val or 0.0) / nt, "tiendas": nt}
        tiempos["clase_prom"] = int((time.time() - t0) * 1000)
        return clase_prom

    def _q_inv():
        t0 = time.time()
        with pg.connect() as c:
            # --- inventario promedio del mes (a costo y en unidades) y % de dias sin stock
            wi = wp.replace("a.bodega_id", "im.bodega_id")
            inv: dict[str, dict] = {}
            for mes, iu, ic, dz, dt in c.execute(text(f"""
                SELECT im.mes, sum(im.inv_suma / NULLIF(im.dias, 0))::float8, sum(im.inv_suma / NULLIF(im.dias, 0) * ci.costo)::float8, sum(im.dias_cero)::float8, sum(im.dias)::float8
                FROM ddmrp.inventario_mes im LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = im.empresa AND mi.producto_id = im.producto_id
                LEFT JOIN ddmrp.costo_item ci ON ci.empresa = im.empresa AND ci.producto_id = im.producto_id
                WHERE {sel('im')} AND im.mes = ANY(:ms) AND {wi}{cl} GROUP BY im.mes"""), p):
                inv[mes] = {"inv_unidades": iu or 0.0, "inv_costo": ic or 0.0, "pct_sin_stock": 100.0 * (dz or 0.0) / dt if dt else None}
        tiempos["inv"] = int((time.time() - t0) * 1000)
        return inv

    def _q_zonas():
        t0 = time.time()
        with pg.connect() as c:
            # --- zonas del buffer por dia
            wh = wp.replace("a.bodega_id", "h.bodega_id")
            zonas = [{"fecha": str(f), "roja": r, "amarilla": am, "verde": v, "exceso": e, "no_aplica": n, "agotado": ag, "n": t} for f, r, am, v, e, n, ag, t in c.execute(text(f"""
                SELECT h.fecha, count(*) FILTER (WHERE h.zona::text = 'ROJA'), count(*) FILTER (WHERE h.zona::text = 'AMARILLA'), count(*) FILTER (WHERE h.zona::text = 'VERDE'),
                       count(*) FILTER (WHERE h.zona::text = 'EXCESO'), count(*) FILTER (WHERE h.zona::text = 'NO_APLICA'),
                       count(*) FILTER (WHERE h.zona::text <> 'NO_APLICA' AND COALESCE(h.inventario, 0) <= 0), count(*)
                FROM ddmrp.buffer_historia h LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = h.empresa AND mi.producto_id = h.producto_id
                WHERE {sel('h')} AND h.fecha >= :fi AND h.fecha < :ff AND {wh}{cl}{mues} GROUP BY h.fecha ORDER BY h.fecha"""), {**p, "fi": f_ini, "ff": f_fin})]
        tiempos["zonas"] = int((time.time() - t0) * 1000)
        return zonas

    def _q_items():
        t0 = time.time()
        with pg.connect() as c:
            # --- pareto de items y de laboratorios en el periodo
            items = [dict(r) for r in c.execute(text(f"""
                SELECT a.producto_id, max(mi.descripcion) AS descripcion, max(COALESCE(mi.categoria, '')) AS laboratorio, sum(a.cantidad)::float8 AS unidades, sum(a.valor)::float8 AS venta,
                       (COALESCE(sum(a.valor) FILTER (WHERE ci.costo IS NOT NULL), 0) - COALESCE(sum(a.cantidad * ci.costo), 0))::float8 AS margen
                {ventas_from} WHERE {base} AND a.mes = ANY(:ms) GROUP BY a.producto_id HAVING sum(a.valor) <> 0 OR sum(a.cantidad) <> 0"""), p).mappings()]
            nombres = {k: v for k, v in c.execute(text("SELECT codigo, nombre FROM ddmrp.laboratorio"))}
        tiempos["items"] = int((time.time() - t0) * 1000)
        return items, nombres

    # Un solo mes (inicio = fin): graficas dia por dia. Las ventas solo existen por mes; el inventario y el buffer si tienen foto diaria (buffer_historia)
    diario = desde == hasta

    def _q_dia():
        t0 = time.time()
        with pg.connect() as c:
            wh2 = wp.replace("a.bodega_id", "h.bodega_id")
            r = [{"fecha": str(f), "inv_unidades": iu, "inv_costo": ic, "agotados": ag, "con_buffer": cb} for f, iu, ic, ag, cb in c.execute(text(f"""
                SELECT h.fecha, COALESCE(sum(h.inventario), 0)::float8, COALESCE(sum(h.inventario * ci.costo), 0)::float8,
                       count(*) FILTER (WHERE h.zona::text <> 'NO_APLICA' AND COALESCE(h.inventario, 0) <= 0), count(*) FILTER (WHERE h.zona::text <> 'NO_APLICA')
                FROM ddmrp.buffer_historia h LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = h.empresa AND mi.producto_id = h.producto_id
                LEFT JOIN ddmrp.costo_item ci ON ci.empresa = h.empresa AND ci.producto_id = h.producto_id
                WHERE {sel('h')} AND h.fecha >= :fi AND h.fecha < :ff AND {wh2}{cl} GROUP BY h.fecha ORDER BY h.fecha"""), {**p, "fi": f_ini, "ff": f_fin})]
        tiempos["dia"] = int((time.time() - t0) * 1000)
        return r

    # Venta diaria (por bodega, sin item): no se puede partir por laboratorio ni respetar un permiso por laboratorio, asi que en esos casos no se muestra
    asigs = asignaciones(user["id"])
    sin_lab_perm = any(a["es_admin"] for a in asigs) or all(a["categoria"] == "*" for a in asigs)
    nota_vdia = None
    if diario and lista_labs:
        nota_vdia = "con filtro de laboratorio no hay venta diaria (se guarda por tienda, sin detalle de ítem)"
    elif diario and not sin_lab_perm:
        nota_vdia = "tu usuario está limitado por laboratorio y la venta diaria no se guarda por laboratorio"

    def _q_vdia():
        t0 = time.time()
        with pg.connect() as c:
            r = {str(f): (float(u or 0), float(v or 0)) for f, u, v in c.execute(text(f"""
                SELECT a.fecha, sum(a.cantidad), sum(a.valor) FROM ddmrp.ventas_dia a
                WHERE {sel('a')} AND a.fecha >= :fi AND a.fecha < :ff AND {wp} GROUP BY a.fecha"""), {**p, "fi": f_ini, "ff": f_fin})}
        tiempos["vdia"] = int((time.time() - t0) * 1000)
        return r

    def _q_hoy():
        t0 = time.time()
        with pg.connect() as c:
            # --- hoy: inventario a costo y zonas (ultima corrida del motor)
            pw, pp = filtro_sql_permisos(user, "s.bodega_id", "mi.categoria")
            pp.update(emp=empresa, bod=bodega, emps=[e for e, _ in pares], bods=[b for _, b in pares])
            cs = ""
            if lista_labs:
                cs = " AND COALESCE(mi.categoria, '') = ANY(:labs)"; pp["labs"] = lista_labs
            hoy = c.execute(text(f"""
                SELECT count(*) FILTER (WHERE s.zona::text = 'ROJA'), count(*) FILTER (WHERE s.zona::text = 'AMARILLA'), count(*) FILTER (WHERE s.zona::text = 'VERDE'),
                       count(*) FILTER (WHERE s.zona::text = 'EXCESO'), count(*) FILTER (WHERE s.zona::text = 'NO_APLICA'),
                       count(*) FILTER (WHERE s.zona::text <> 'NO_APLICA' AND COALESCE(s.inventario, 0) <= 0), COALESCE(sum(s.inventario), 0)::float8,
                       COALESCE(sum(s.inventario * cx.costo), 0)::float8, COALESCE(sum(s.cantidad_sugerida), 0)::float8,
                       COALESCE(sum(s.tor), 0)::float8, COALESCE(sum(s.toy_aj), 0)::float8, COALESCE(sum(s.tog_aj), 0)::float8,
                       COALESCE(sum(s.tor * cx.costo), 0)::float8, COALESCE(sum(s.toy_aj * cx.costo), 0)::float8, COALESCE(sum(s.tog_aj * cx.costo), 0)::float8,
                       COALESCE(sum(s.cantidad_sugerida * cx.costo), 0)::float8
                {CTRL_FROM} LEFT JOIN ddmrp.costo_item cx ON cx.empresa = s.empresa AND cx.producto_id = s.producto_id
                WHERE s.ejecucion_id = {ULTIMA} AND {sel('s')} AND {pw} AND {solo_activos('s')}{cs}"""), pp).one()
        tiempos["hoy"] = int((time.time() - t0) * 1000)
        return hoy

    info = _q_info()
    with ThreadPoolExecutor(max_workers=6) as ex:
        f_vm = ex.submit(_q_vm); f_cp = ex.submit(_q_clase_prom) if (info and info["clase"]) else None; f_inv = ex.submit(_q_inv)
        f_zonas = ex.submit(_q_zonas); f_items = ex.submit(_q_items); f_hoy = ex.submit(_q_hoy); f_dia = ex.submit(_q_dia) if diario else None
        f_vd = ex.submit(_q_vdia) if diario and not nota_vdia else None
        vm = f_vm.result(); clase_prom = f_cp.result() if f_cp else {}; inv = f_inv.result(); zonas = f_zonas.result()
        items, nombres = f_items.result(); hoy = f_hoy.result(); dias_inv = f_dia.result() if f_dia else []
        vdia = f_vd.result() if f_vd else {}
    log.info("tienda tiempos ms: %s", tiempos)
    # --- armado
    serie = []
    for m in meses:
        v = vm.get(m, {"unidades": 0.0, "venta": 0.0, "margen": 0.0, "venta_con_costo": 0.0})
        i = inv.get(m, {})
        a_ = vm.get(_ant(m)) if comparar else None
        cp = clase_prom.get(m) if comparar else None
        gm = (v["margen"] * 12.0 / i["inv_costo"]) if i.get("inv_costo") else None
        rot = (v["unidades"] / i["inv_unidades"]) if i.get("inv_unidades") else None
        serie.append({"mes": m, **v, "margen_pct": (100.0 * v["margen"] / v["venta_con_costo"]) if v["venta_con_costo"] else None,
                      "inv_costo": i.get("inv_costo"), "inv_unidades": i.get("inv_unidades"), "pct_sin_stock": i.get("pct_sin_stock"), "gmroi": gm, "rotacion": rot,
                      "venta_ant": a_["venta"] if a_ else None, "unidades_ant": a_["unidades"] if a_ else None, "margen_ant": a_["margen"] if a_ else None,
                      "venta_clase": cp["venta"] if cp else None, "unidades_clase": cp["unidades"] if cp else None})
    tot_v = sum(s["venta"] for s in serie); tot_u = sum(s["unidades"] for s in serie); tot_m = sum(s["margen"] for s in serie); tot_vcc = sum(s["venta_con_costo"] for s in serie)
    ics = [s["inv_costo"] for s in serie if s["inv_costo"]]
    inv_prom = sum(ics) / len(ics) if ics else None
    ant_v = sum((s["venta_ant"] or 0.0) for s in serie) if comparar else None
    _clase_abc(items, "margen")
    por_margen = sorted(items, key=lambda x: -(x["margen"] or 0.0))
    labs_g: dict[str, dict] = {}
    for it in items:
        g = labs_g.setdefault(it["laboratorio"], {"laboratorio": it["laboratorio"] or "(sin laboratorio)", "nombre": nombres.get(it["laboratorio"]), "items": 0, "unidades": 0.0, "venta": 0.0, "margen": 0.0})
        g["items"] += 1; g["unidades"] += it["unidades"] or 0.0; g["venta"] += it["venta"] or 0.0; g["margen"] += it["margen"] or 0.0
    labs_l = list(labs_g.values()); _clase_abc(labs_l, "margen")
    for g in labs_l:
        g["margen_pct"] = 100.0 * g["margen"] / g["venta"] if g["venta"] else None
        g["rot_promedio"] = g["unidades"] / len(meses)
    for it in items:
        it["margen_pct"] = 100.0 * (it["margen"] or 0.0) / it["venta"] if it["venta"] else None
        it["rot_promedio"] = (it["unidades"] or 0.0) / len(meses)      # unidades por mes en promedio durante el periodo
    ventas_dia = []
    if diario and not nota_vdia:
        if not vdia:
            nota_vdia = "aún no hay venta diaria de ese mes: se trae con «Traer ventas» y solo cubre los últimos meses (regla «Meses de venta diaria por tienda»)"
        else:
            d_ = f_ini
            while d_ < f_fin and d_ <= date.today():
                u_, v_ = vdia.get(str(d_), (0.0, 0.0))
                ventas_dia.append({"fecha": str(d_), "unidades": u_, "venta": v_}); d_ = date.fromordinal(d_.toordinal() + 1)
    dias_periodo = max(1, (f_fin - f_ini).days)
    inv_hoy_u = hoy[6]
    return {
        "tienda": {"bodega_id": bodega if una else None, "nombre": (info["nombre"] if info else bodega) if una else f"{len(pares)} tiendas", "clase": info["clase"] if info else None, "empresa": empresa, "n": len(pares)},
        "kpi": {"venta": tot_v, "unidades": tot_u, "margen": tot_m, "margen_pct": 100.0 * tot_m / tot_vcc if tot_vcc else None, "venta_ant": ant_v,
                "var_venta_pct": 100.0 * (tot_v - ant_v) / ant_v if ant_v else None, "inv_costo_hoy": hoy[7], "inv_unidades_hoy": inv_hoy_u, "inv_costo_prom": inv_prom,
                "gmroi": (tot_m * 365.0 / dias_periodo / inv_prom) if inv_prom else None, "rotacion_mes": (tot_u / (dias_periodo / 30.4375) / (sum(s["inv_unidades"] or 0.0 for s in serie) / max(1, len([s for s in serie if s["inv_unidades"]])))) if any(s["inv_unidades"] for s in serie) else None,
                "dias_inventario": (inv_hoy_u / (tot_u / dias_periodo)) if tot_u > 0 else None, "sugerido_hoy": hoy[8], "sugerido_costo_hoy": hoy[15], "rot_promedio": tot_u / len(meses),
                "buffer": {"tor": hoy[9], "toy": hoy[10], "tog": hoy[11], "tor_costo": hoy[12], "toy_costo": hoy[13], "tog_costo": hoy[14]},
                "hoy": {"roja": hoy[0], "amarilla": hoy[1], "verde": hoy[2], "exceso": hoy[3], "no_aplica": hoy[4], "agotado": hoy[5]}},
        "serie": serie, "zonas": zonas, "zonas_semanal": semanal, "diario": diario, "dias": dias_inv, "ventas_dia": ventas_dia, "ventas_dia_nota": nota_vdia, "tiempos_ms": tiempos, "top_items": por_margen[:20], "peores_items": [x for x in reversed(por_margen[-10:]) if (x["margen"] or 0.0) <= 0][:10],
        "labs": sorted(labs_l, key=lambda x: -(x["margen"] or 0.0))[:25],
        "comparativo": {"clase": info["clase"] if info else None, "tiendas_clase": max((v["tiendas"] for v in clase_prom.values()), default=0)},
        "nota": "Margen = venta neta - unidades x costo promedio actual (Siesa). Las ventas son mensuales; inventario y zonas tienen historia diaria.",
    }
