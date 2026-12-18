"""CTB (traslados entre bodegas hacia los canales virtuales) que cuentan como venta de la tienda de origen. Ver etl/sql/ctb_siesa.sql y la regla ctb_cuenta_como_venta.
Aqui solo se LEEN, para mostrarlos en la matriz de despacho y en la auditoria."""
from datetime import date
from sqlalchemy import text


def meses_atras(fin: date, n: int) -> list[str]:
    """Los n meses que terminan en el mes de `fin` (YYYYMM), del mas viejo al mas nuevo."""
    y, m, out = fin.year, fin.month, []
    for _ in range(n):
        out.append(f"{y:04d}{m:02d}"); m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out[::-1]


def empresas_activas(c, empresas) -> set[str]:
    """Empresas (de las dadas) donde la regla ctb_cuenta_como_venta esta prendida."""
    em = sorted({e for e in empresas if e})
    if not em:
        return set()
    return {e for e, v in c.execute(text("SELECT empresa, valor FROM ddmrp.v_parametro WHERE clave = 'ctb_cuenta_como_venta' AND empresa = ANY(:e)"), {"e": em}).all() if v is not None and float(v) >= 1}


def anotar(c, filas: list[dict], meses: list[str]) -> bool:
    """Pone fila['ctb'] = unidades CTB de esa tienda y producto en `meses`, SOLO en las filas de empresas con la regla prendida (en las demas la clave no existe).
    Devuelve si alguna fila quedo con la columna."""
    act = empresas_activas(c, (f["empresa"] for f in filas))
    if not act:
        return False
    suma = {(e, b, p): float(q) for e, b, p, q in c.execute(text(
        "SELECT empresa, bodega_id, producto_id, SUM(cantidad) FROM ddmrp.ventas_ctb_mensual WHERE mes = ANY(:m) AND empresa = ANY(:e) GROUP BY 1, 2, 3"), {"m": meses, "e": sorted(act)}).all()}
    for f in filas:
        if f["empresa"] in act:
            f["ctb"] = suma.get((f["empresa"], f["bodega_id"], f["producto_id"]), 0.0)
    return True
