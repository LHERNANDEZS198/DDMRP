"""Reparto del inventario finito del CEDI entre las tiendas que lo piden ("repartir la pobreza").
Es una funcion pura (repartir) mas el cargador de datos; se usa en la Matriz de despacho, entre las tiendas de la corrida."""
import math
from sqlalchemy import text
from .activos import solo_activos
from . import clase_tienda

EPS = 1e-9
REGLAS = {0: "No limitar", 1: "Proporcional a la rotacion", 4: "Proporcional a la necesidad", 2: "Parejo", 3: "Prioridad al mas critico", 5: "Por clase de tienda (A primero)"}


def _bloques(x: float, u: float) -> float:
    """Mayor multiplo de u que cabe en x."""
    return math.floor(x / u + EPS) * u


def repartir(filas: list[tuple], disponible: float, regla: int) -> dict:
    """filas = [(clave, necesidad, unidad_despacho, prioridad, rotacion[, clase])]. prioridad menor = mas critico; rotacion = ADU; clase = A/B/C de la tienda.
    regla: 0 no limita | 1 proporcional a la rotacion | 4 proporcional a la necesidad | 2 parejo | 3 prioridad | 5 por clase de tienda (A, luego B, luego C).
    Desempate (mismo % de buffer): mejor clase de tienda y, al final, el codigo de bodega.
    Si la necesidad total cabe en lo disponible, cada tienda recibe lo que pide. Si no, se reparte segun la regla,
    siempre en multiplos de la unidad de despacho, sin pasar lo disponible ni la necesidad de cada tienda."""
    total = sum(f[1] for f in filas)
    if regla == 0 or total <= disponible + EPS:
        return {f[0]: f[1] for f in filas}
    rk = {f[0]: clase_tienda.rango(f[5] if len(f) > 5 else None) for f in filas}
    if regla == 5:                                   # por clase: se cubre toda la clase A antes de pasar a la B; dentro de cada clase, proporcional a la rotacion
        a5: dict = {}; resto5 = max(disponible, 0.0)
        for r in sorted(set(rk.values())):
            sub = [f for f in filas if rk[f[0]] == r]
            res = repartir(sub, resto5, 1)
            a5.update(res); resto5 -= sum(res.values())
        return a5
    orden = sorted(filas, key=lambda f: (f[3], rk[f[0]], str(f[0])))
    u_de = {f[0]: (f[2] if f[2] and f[2] > 0 else 1.0) for f in filas}
    q = {f[0]: f[1] for f in filas}
    a = {f[0]: 0.0 for f in filas}
    resto = max(disponible, 0.0)

    def sobrantes(orden_):   # bloques sueltos de la unidad de despacho: de a uno, siguiendo el orden dado
        nonlocal resto
        cambio = True
        while cambio:
            cambio = False
            for k in orden_:
                u = u_de[k]
                if resto + EPS >= u and a[k] + u <= q[k] + EPS:
                    a[k] += u; resto -= u; cambio = True

    if regla == 3:                                   # prioridad: el mas critico se cubre primero
        for f in orden:
            k = f[0]; dar = min(q[k], _bloques(resto, u_de[k]))
            a[k] = dar; resto -= dar
    elif regla == 2:                                 # parejo: nivel comun, los que piden menos quedan cubiertos
        pend = [f[0] for f in orden]
        while pend and resto > EPS:
            nivel = resto / len(pend)
            cubiertos = [k for k in pend if q[k] - a[k] <= nivel + EPS]
            if cubiertos:
                for k in cubiertos:
                    dar = q[k] - a[k]; a[k] += dar; resto -= dar
                pend = [k for k in pend if k not in cubiertos]
                continue
            for k in pend:
                dar = _bloques(nivel, u_de[k]); a[k] += dar; resto -= dar
            break
        sobrantes([f[0] for f in orden])
    else:                                            # proporcional: (peso de la tienda / peso total) x disponible
        peso = {f[0]: (f[4] if regla == 1 else f[1]) for f in filas}
        if sum(peso.values()) <= 0:
            peso = dict(q)                           # sin rotacion en ninguna: se usa la necesidad
        fijos: dict = {}
        pend = [f[0] for f in orden]
        libre = max(disponible, 0.0)
        while pend:                                  # la tienda a la que le toca mas de lo que pide queda cubierta; su sobrante se reparte
            sw = sum(peso[k] for k in pend)
            if sw <= 0:
                break
            llenas = [k for k in pend if libre * peso[k] / sw >= q[k] - EPS]
            if not llenas:
                break
            for k in llenas:
                fijos[k] = q[k]; libre -= q[k]
            pend = [k for k in pend if k not in llenas]
        sw = sum(peso[k] for k in pend)
        crudo = {k: (libre * peso[k] / sw if sw > 0 else 0.0) for k in pend}
        for k, v in fijos.items():
            a[k] = v
        for k in pend:
            a[k] = min(q[k], _bloques(crudo[k], u_de[k]))
        resto = max(disponible, 0.0) - sum(a.values())
        sobrantes(sorted(pend, key=lambda k: (-(crudo[k] - a[k]), next(f[3] for f in filas if f[0] == k), rk[k], str(k))) + [k for k in fijos])
    return a


# ---- datos ----
def datos_cedi(c, empresa: str | None = None) -> dict:
    """{(empresa, producto): stock} y {(empresa, producto): reserva_fraccion}. El inventario del CEDI es de cada empresa: solo se reparte
    entre las tiendas de esa empresa. Sin filas de una empresa en inventario_cedi no se limita nada de esa empresa. Con `empresa`, solo la de ella."""
    stock = {(e, p): float(d) for e, p, d in c.execute(text("SELECT empresa, producto_id, disponible FROM ddmrp.inventario_cedi "
                                                           "WHERE (CAST(:e AS text) IS NULL OR empresa = :e)"), {"e": empresa}).all()}
    res = {(e, p): float(r) for e, p, r in c.execute(text("SELECT empresa, producto_id, porcentaje FROM ddmrp.reserva_cedi "
                                                         "WHERE (CAST(:e AS text) IS NULL OR empresa = :e)"), {"e": empresa}).all()}
    return {"stock": stock, "reserva": res, "empresas": sorted({e for e, _ in stock})}


def regla_actual(c, empresa: str | None = None) -> int:
    """Regla de reparto del CEDI de la empresa (sin empresa, la general)."""
    from .reglas_empresa import param
    v = param(c, "cedi_regla_reparto", empresa)
    return int(v) if v is not None else 1


def modo_clase(c, empresa: str | None = None) -> bool:
    """True si el reparto del CEDI de la empresa se hace por clasificacion de tienda (A/B/C) en vez de por DIA."""
    return bool(c.execute(text("SELECT COALESCE(bool_or(por_clase), false) FROM ddmrp.reparto_modo WHERE (CAST(:e AS text) IS NULL OR empresa = :e)"), {"e": empresa}).scalar())


def clases_alcance(c, empresa: str | None = None) -> list[str]:
    """Clases de tienda (A/B/C) entre las que se reparte el CEDI cuando el modo es por clasificacion. Vacio = todas (o modo por DIA)."""
    if not modo_clase(c, empresa):
        return []
    return [r[0] for r in c.execute(text("SELECT DISTINCT clase FROM ddmrp.reparto_clase WHERE (CAST(:e AS text) IS NULL OR empresa = :e) ORDER BY clase"), {"e": empresa}).all()]


# tiendas (de la corrida) cuya clase esta entre las elegidas; sin clases elegidas compiten todas
FILTRO_CLASE = ("(cardinality(CAST(:cl AS text[])) = 0 OR (s.empresa, s.bodega_id) IN "
                "(SELECT empresa, bodega_id FROM ddmrp.v_tienda_clase WHERE clase = ANY(CAST(:cl AS text[]))))")


def dias_alcance(c, empresa: str | None = None) -> list[int]:
    """DIAs de abastecimiento entre cuyas tiendas se reparte el CEDI de la empresa. Vacio = todas las tiendas (o el modo es por clasificacion)."""
    if modo_clase(c, empresa):
        return []
    return [r[0] for r in c.execute(text("SELECT DISTINCT dia FROM ddmrp.reparto_dia WHERE (CAST(:e AS text) IS NULL OR empresa = :e) ORDER BY dia"), {"e": empresa}).all()]


def aplicar_a_ejecucion(c, eid: int) -> dict:
    """Reparte el inventario del CEDI de cada empresa entre las tiendas de ESA empresa, por referencia: todas las tiendas, o solo
    las de los DIAs elegidos (ddmrp.reparto_dia). Las tiendas fuera del alcance no compiten por el stock y quedan con lo que pide
    su buffer. Deja en sugerencias_envio: cantidad_necesaria (lo que pide el buffer), cantidad_sugerida (lo asignado) y stock_cedi
    (lo disponible de la referencia en el CEDI de su empresa: inventario menos la reserva; 0 si el CEDI no la tiene).
    Una empresa sin inventario del CEDI no se limita. Los laboratorios sin envio no compiten por el stock."""
    emp = c.execute(text("SELECT empresa FROM ddmrp.ejecucion_motor WHERE id = :e"), {"e": eid}).scalar()   # la corrida es de una empresa: sus reglas, su CEDI, sus DIAs
    regla = regla_actual(c, emp)
    try:
        with c.begin_nested():
            clase_tienda.recalcular(c, emp)          # la clase de tienda se calcula con cada corrida (desempate y regla 5)
    except Exception:
        pass
    c.execute(text("UPDATE ddmrp.sugerencias_envio SET cantidad_necesaria = cantidad_sugerida, stock_cedi = NULL WHERE ejecucion_id = :e"), {"e": eid})
    d = datos_cedi(c, emp)
    if regla == 0 or not d["stock"]:
        return {"limitadas": 0, "regla": regla, "aplicado": False}
    dias = dias_alcance(c, emp)
    clases = clases_alcance(c, emp)
    filas = c.execute(text("SELECT s.empresa, s.producto_id, s.bodega_id, s.cantidad_sugerida::float8, s.unidad_despacho::float8, "
                           "COALESCE(s.pct_buffer::float8, 1e9), COALESCE(s.adu::float8, 0), tc.clase FROM ddmrp.sugerencias_envio s "
                           "LEFT JOIN ddmrp.v_tienda_clase tc ON tc.empresa = s.empresa AND tc.bodega_id = s.bodega_id "
                           "WHERE s.ejecucion_id = :e AND s.cantidad_sugerida > 0 AND NOT s.condenado AND s.empresa = ANY(CAST(:em AS text[])) "
                           "AND NOT EXISTS (SELECT 1 FROM ddmrp.maestro_item mi JOIN ddmrp.laboratorio_sin_envio ls ON ls.empresa = mi.empresa AND ls.laboratorio = mi.categoria "
                           "                WHERE mi.empresa = s.empresa AND mi.producto_id = s.producto_id) "
                           f"AND {solo_activos('s')} "
                           "AND (cardinality(CAST(:d AS int[])) = 0 OR (s.empresa, s.bodega_id) IN (SELECT empresa, bodega_id FROM ddmrp.bodega_dia WHERE dia = ANY(CAST(:d AS int[])))) "
                           f"AND {FILTRO_CLASE}"),
                     {"e": eid, "d": dias, "cl": clases, "em": d["empresas"]}).all()
    por_item: dict = {}
    for emp, prod, bod, q, ud, pct, adu, clase in filas:
        por_item.setdefault((emp, prod), []).append((bod, q, ud, pct, adu, clase))
    cambios = []
    for (emp, prod), grupo in por_item.items():
        util = float(max(0, math.floor(d["stock"].get((emp, prod), 0.0) * (1 - d["reserva"].get((emp, prod), 0.0)) + EPS)))
        asign = repartir(grupo, util, regla)
        for bod, q, *_ in grupo:
            if asign[bod] + EPS < q:
                cambios.append((eid, emp, prod, bod, asign[bod]))
    # stock del CEDI de TODAS las filas de las empresas con inventario (tambien las de tiendas fuera del alcance o sin competir)
    c.execute(text("""UPDATE ddmrp.sugerencias_envio s
                      SET stock_cedi = GREATEST(0, FLOOR(COALESCE((SELECT ic.disponible FROM ddmrp.inventario_cedi ic
                                                                   WHERE ic.empresa = s.empresa AND ic.producto_id = s.producto_id), 0)
                                                         * (1 - COALESCE((SELECT r.porcentaje FROM ddmrp.reserva_cedi r WHERE r.empresa = s.empresa AND r.producto_id = s.producto_id), 0)) + 1e-9))
                      WHERE s.ejecucion_id = :e AND s.empresa = ANY(CAST(:em AS text[]))"""), {"e": eid, "em": d["empresas"]})
    if cambios:
        c.execute(text("CREATE TEMP TABLE IF NOT EXISTS stg_asig (e bigint, em text, p text, b text, q numeric) ON COMMIT DROP"))
        c.execute(text("TRUNCATE stg_asig"))
        c.execute(text("INSERT INTO stg_asig VALUES (:e, :em, :p, :b, :q)"), [{"e": a, "em": em, "p": b, "b": x, "q": q} for a, em, b, x, q in cambios])
        c.execute(text("UPDATE ddmrp.sugerencias_envio s SET cantidad_sugerida = t.q FROM stg_asig t "
                       "WHERE s.ejecucion_id = t.e AND s.empresa = t.em AND s.producto_id = t.p AND s.bodega_id = t.b"))
    return {"limitadas": len(cambios), "items_sin_alcanzar": len({(x[1], x[2]) for x in cambios}), "regla": regla, "aplicado": True,
            "dias": dias, "clases": clases, "tiendas_en_reparto": len({(f[0], f[2]) for f in filas}), "empresas": d["empresas"]}
