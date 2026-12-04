"""Regla de despacho «REC primero»: en el calculo el item REC (recodificado) se suma a su original, pero al abastecer las tiendas hay que sacar
primero el inventario del REC (para evacuarlo) y solo despues el del original.

El motor sigue pidiendo UNA cantidad por item (la del original, con el REC sumado). Al armar el plano o el envio al BPM, esa cantidad se parte:
primero lo que haya en el CEDI del REC (hasta agotarlo, repartido entre las tiendas en orden de bodega) y el resto con la referencia del original.
Regla `despacho_rec_primero` (por empresa; 0 = se envia todo con la referencia del original, como antes). Si `rec_suma_original` esta apagada no hay REC unificados y esto no hace nada."""
from math import floor
from sqlalchemy import text
from .reglas_empresa import param


def partir(lineas: list[tuple], stock: dict[str, float], recs_de: dict[str, list[str]]) -> list[tuple]:
    """Funcion pura. lineas = [(bodega, producto, cantidad, ...resto)], stock = {rec_id: unidades disponibles en el CEDI}, recs_de = {original: [rec_id, ...]}.
    Devuelve las lineas con cada original partido: primero sus REC (mientras haya stock) y al final el original con lo que falte. El total por linea no cambia."""
    resto = dict(stock)
    out: list[tuple] = []
    for ln in sorted(lineas, key=lambda x: (x[0], x[1])):
        b, p, q = ln[0], ln[1], float(ln[2])
        faltan = q
        for rid in recs_de.get(p, []):
            tomar = min(floor(faltan + 1e-9), floor(resto.get(rid, 0.0) + 1e-9))
            if tomar >= 1:
                out.append((b, rid, float(tomar)) + tuple(ln[3:]))
                resto[rid] = resto.get(rid, 0.0) - tomar
                faltan -= tomar
        if faltan >= 0.5:
            out.append((b, p, faltan) + tuple(ln[3:]))
    return out


def rec_primero(c, empresa: str, lineas: list[tuple]) -> tuple[list[tuple], dict[str, str]]:
    """Aplica la regla a las lineas (bodega, producto, cantidad, ...) de una empresa. Devuelve (lineas, {rec_id: original}) para los REC que se usaron."""
    if not lineas or int(param(c, "despacho_rec_primero", empresa, 1) or 0) != 1:
        return list(lineas), {}
    c.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "rec_primero:" + empresa})      # dos despachos a la vez no se reparten el mismo stock del REC
    originales = sorted({ln[1] for ln in lineas})
    pares = c.execute(text("SELECT rec_id, original_id FROM ddmrp.v_item_rec WHERE empresa = :e AND original_id = ANY(:o) ORDER BY rec_id"), {"e": empresa, "o": originales}).all()
    if not pares:
        return list(lineas), {}
    recs = [p[0] for p in pares]
    # inventario del CEDI de cada REC, menos lo que ya se mando a Siesa por el BPM desde el corte de ese inventario (aun no se refleja en el)
    st = {r[0]: (float(r[1] or 0), r[2]) for r in c.execute(text(
        "SELECT producto_id, sum(disponible), max(fecha_corte) FROM ddmrp.inventario_cedi WHERE empresa = :e AND producto_id = ANY(:r) GROUP BY 1"), {"e": empresa, "r": recs}).all()}
    stock = {k: v[0] for k, v in st.items() if v[0] > 0}
    if not stock:
        return list(lineas), {}
    for rid, enviado in c.execute(text("""SELECT l.producto_id, sum(l.cantidad) FROM ddmrp.despacho_envio e JOIN ddmrp.despacho_envio_linea l ON l.envio_id = e.id
                                          JOIN (SELECT producto_id, max(fecha_corte) AS corte FROM ddmrp.inventario_cedi WHERE empresa = :e GROUP BY 1) ic ON ic.producto_id = l.producto_id
                                          WHERE e.empresa = :e AND l.producto_id = ANY(:r) AND e.estado NOT IN ('error', 'rechazada', 'cancelado') AND e.creado::date >= ic.corte
                                          GROUP BY 1"""), {"e": empresa, "r": recs}).all():
        if rid in stock:
            stock[rid] = max(0.0, stock[rid] - float(enviado or 0))
    for rid, salido in c.execute(text("""SELECT x.rec_id, sum(x.cantidad) FROM ddmrp.despacho_rec_salida x
                                         JOIN (SELECT producto_id, max(fecha_corte) AS corte FROM ddmrp.inventario_cedi WHERE empresa = :e GROUP BY 1) ic ON ic.producto_id = x.rec_id
                                         WHERE x.empresa = :e AND x.rec_id = ANY(:r) AND x.creado::date >= ic.corte GROUP BY 1"""), {"e": empresa, "r": recs}).all():
        if rid in stock:
            stock[rid] = max(0.0, stock[rid] - float(salido or 0))
    if not any(v > 0 for v in stock.values()):
        return list(lineas), {}
    recs_de: dict[str, list[str]] = {}
    for rid, o in pares:
        recs_de.setdefault(o, []).append(rid)
    nuevas = partir(lineas, stock, recs_de)
    de_rec = {rid: o for o, rs in recs_de.items() for rid in rs}
    usados = {ln[1]: de_rec[ln[1]] for ln in nuevas if ln[1] in de_rec}
    return nuevas, usados


def registrar(c, empresa: str, ejecucion_id: int, lineas: list[tuple], usados: dict[str, str]) -> int:
    """Anota lo que sale del REC cuando las filas pasan a ENVIADA sin el BPM (lineas = las que devolvio rec_primero, usados = {rec_id: original})."""
    n = 0
    for ln in lineas:
        if ln[1] in usados:
            c.execute(text("INSERT INTO ddmrp.despacho_rec_salida (empresa, ejecucion_id, bodega_id, original_id, rec_id, cantidad) VALUES (:e, :x, :b, :o, :r, :q)"),
                      {"e": empresa, "x": ejecucion_id, "b": ln[0], "o": usados[ln[1]], "r": ln[1], "q": float(ln[2])})
            n += 1
    return n


def liberar(c, ejecucion_id: int, bodega_id: str, original_id: str, empresa: str | None) -> int:
    """La fila volvio de ENVIADA a APROBADA: ese REC vuelve a estar disponible."""
    return c.execute(text("DELETE FROM ddmrp.despacho_rec_salida WHERE ejecucion_id = :x AND bodega_id = :b AND original_id = :o AND (CAST(:e AS text) IS NULL OR empresa = :e)"),
                     {"x": ejecucion_id, "b": bodega_id, "o": original_id, "e": empresa}).rowcount
