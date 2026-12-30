"""Reportes de abastecimiento (para quien abastece las tiendas). Permiso `ver_reportes_abastecimiento`: el mismo que abrira los reportes que se agreguen despues.

  GET  /reportes-abastecimiento/despachos              -> los despachos enviados a Siesa de un rango de fechas (una semana del mes, el mes entero...): indicadores, tarjetas por etapa y lista
  GET  /reportes-abastecimiento/despachos/{id}         -> el detalle de un despacho (sus tiendas y el progreso de cada una hasta la entrega; las lineas no se listan, se bajan en Excel)
  GET  /reportes-abastecimiento/despachos/{id}/excel   -> las lineas del despacho (tienda, item, cantidad) en Excel, con los permisos del usuario
  POST /reportes-abastecimiento/despachos/{id}/seguimiento -> consulta de nuevo Siesa y Logistica para ese despacho (solo lectura)
  POST /reportes-abastecimiento/despachos/actualizar   -> lo mismo para los despachos del rango que aun no estan entregados (tope de MAX_ACTUALIZAR por vez)

Misma fuente que el modal «Despachos enviados a Siesa» (ddmrp.despacho_envio, _linea y _seguimiento). La unidad que se cuenta es la TIENDA de cada despacho (su RIT), porque el
seguimiento es por RIT: una tienda esta en la etapa de su traslado mas atrasado. Los filtros de item, laboratorio y criterio dejan solo las tiendas que recibieron algo de eso
y cuentan unicamente esas unidades. La fecha del despacho es la del documento (fecha_plano), no el dia de abastecimiento. Los permisos por tienda y laboratorio se respetan."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import text
from .. import excel, seguimiento_despacho
from ..db import pg
from ..security import empresas_permitidas, filtro_sql_permisos, requiere
from .control import _cond_crit, _csv

router = APIRouter(prefix="/reportes-abastecimiento", tags=["reportes-abastecimiento"])
PERM = "ver_reportes_abastecimiento"
EMPRESAS = ("05", "21")
FECHA = "COALESCE(e.fecha_plano, (e.creado AT TIME ZONE 'America/Bogota')::date)"
ETAPAS = {-2: "Por consultar", -1: "Sin RIT", **seguimiento_despacho.ETAPAS}    # -2: ya esta creado en Siesa pero todavia no se ha consultado su avance; -1: aun no esta en Siesa
NO_CUENTAN = ("cancelado", "rechazada")     # envios que no llegaron a ser un despacho: salen en la lista pero no entran en los porcentajes
MAX_DIAS = 93
MAX_LISTA = 500
MAX_ACTUALIZAR = 40
MINUTOS_VIGENTE = seguimiento_despacho.MINUTOS_VIGENTE


def _fechas(desde: str, hasta: str) -> tuple[date, date]:
    try:
        d0, d1 = date.fromisoformat(desde), date.fromisoformat(hasta)
    except ValueError:
        raise HTTPException(400, "Las fechas van como AAAA-MM-DD")
    if d1 < d0:
        raise HTTPException(400, "La fecha final es anterior a la inicial")
    if (d1 - d0).days > MAX_DIAS:
        raise HTTPException(400, f"El rango no puede pasar de {MAX_DIAS} días")
    return d0, d1


def _empresa_ok(user: dict, empresa: str) -> None:
    if empresa not in EMPRESAS:
        raise HTTPException(400, "Elige la empresa (05 Funat o 21 Stores)")
    perm = empresas_permitidas(user["id"])
    if perm and empresa not in perm:
        raise HTTPException(403, f"Tu usuario no tiene asignada la empresa {empresa}")


def _etapa(estado: str, etapa_s) -> int:
    if estado != "creada":
        return -1
    return -2 if etapa_s is None else int(etapa_s)


def _filas(user: dict, empresa: str, d0: date, d1: date, bodegas=None, labs=None, q=None, crit=None) -> list[dict]:
    """Una fila por (despacho, tienda) con sus unidades, y la etapa de su RIT, ya con permisos y filtros."""
    w, p = filtro_sql_permisos(user, "l.bodega_id", "mi.categoria")
    cond = [w, "e.empresa = :emp", f"{FECHA} BETWEEN :d0 AND :d1"]
    p.update(emp=empresa, d0=d0, d1=d1)
    if _csv(bodegas):
        cond.append("l.bodega_id = ANY(:f_bod)"); p["f_bod"] = _csv(bodegas)
    if _csv(labs):
        cond.append("COALESCE(mi.categoria, '') = ANY(:f_lab)"); p["f_lab"] = [("" if x == "(sin laboratorio)" else x) for x in _csv(labs)]
    if q and q.strip():
        cond.append("(l.producto_id ILIKE :f_q OR mi.descripcion ILIKE :f_q)"); p["f_q"] = f"%{q.strip()}%"
    cc = _cond_crit("e", crit, p) if _csv(crit) else None      # el criterio se resuelve por (empresa, producto): se aplica a la linea con el alias de la empresa del despacho
    if cc:
        cond.append(cc.replace("e.producto_id", "l.producto_id"))
    sql = f"""WITH U AS (
                SELECT e.id AS envio_id, l.bodega_id, SUM(l.cantidad)::float8 AS uds, SUM(l.cantidad * COALESCE(ci.costo, 0))::float8 AS valor, COUNT(*) AS lineas
                FROM ddmrp.despacho_envio e
                JOIN ddmrp.despacho_envio_linea l ON l.envio_id = e.id
                LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = e.empresa AND mi.producto_id = l.producto_id
                LEFT JOIN ddmrp.costo_item ci ON ci.empresa = e.empresa AND ci.producto_id = l.producto_id
                WHERE {' AND '.join(cond)} GROUP BY 1, 2),
              S AS (SELECT envio_id, bodega_id, MIN(etapa) AS etapa, BOOL_OR(novedad) AS novedad, MAX(fecha_entrega) AS entrega FROM ddmrp.despacho_seguimiento GROUP BY 1, 2)
              SELECT e.id, e.referencia, e.estado, e.siesa_consecutivo, e.mensaje, e.seguimiento_fecha, {FECHA} AS fecha, u.bodega_id, u.uds, u.valor, u.lineas,
                     s.etapa AS etapa_s, COALESCE(s.novedad, false) AS novedad, (s.entrega AT TIME ZONE 'America/Bogota')::date AS entrega
              FROM U u JOIN ddmrp.despacho_envio e ON e.id = u.envio_id LEFT JOIN S s ON s.envio_id = u.envio_id AND s.bodega_id = u.bodega_id
              ORDER BY e.id DESC, u.bodega_id"""
    with pg.connect() as c:
        rows = [dict(r) for r in c.execute(text(sql), p).mappings()]
    for r in rows:
        r["etapa"] = _etapa(r["estado"], r["etapa_s"])
    return rows


def _pct(n: float, total: float) -> float | None:
    return round(100.0 * n / total, 1) if total else None


@router.get("/despachos")
def despachos(empresa: str, desde: str, hasta: str, bodegas: str | None = None, labs: str | None = None, q: str | None = None, crit: str | None = None,
              estado: str | None = None, etapa: int | None = None, user=Depends(requiere(PERM))):
    _empresa_ok(user, empresa)
    d0, d1 = _fechas(desde, hasta)
    rows = _filas(user, empresa, d0, d1, bodegas, labs, q, crit)
    cuentan = [r for r in rows if r["estado"] not in NO_CUENTAN]
    n = len(cuentan)
    por_etapa: dict[int, int] = defaultdict(int)
    por_estado: dict[str, int] = defaultdict(int)
    for r in cuentan:
        por_etapa[r["etapa"]] += 1
    seen: set[int] = set()
    for r in rows:
        if r["id"] not in seen:
            seen.add(r["id"]); por_estado[r["estado"]] += 1
    entregadas = por_etapa.get(5, 0)
    dias = [(r["entrega"] - r["fecha"]).days for r in cuentan if r["etapa"] == 5 and r["entrega"] and r["fecha"]]
    kpis = {"despachos": len({r["id"] for r in cuentan}), "tiendas": n, "unidades": round(sum(r["uds"] for r in cuentan)), "valor": round(sum(r["valor"] for r in cuentan)),
            "entregadas": entregadas, "pct_entregado": _pct(entregadas, n), "novedades": sum(1 for r in cuentan if r["novedad"]), "pct_novedad": _pct(sum(1 for r in cuentan if r["novedad"]), n),
            "dias_entrega": round(sum(dias) / len(dias), 1) if dias else None, "excluidos": len({r["id"] for r in rows if r["estado"] in NO_CUENTAN})}
    etapas = [{"etapa": k, "txt": ETAPAS[k], "n": por_etapa.get(k, 0), "pct": _pct(por_etapa.get(k, 0), n)} for k in sorted(ETAPAS)]
    # la lista: un renglon por despacho, con la etapa de su tienda mas atrasada
    por_envio: dict[int, dict] = {}
    for r in rows:
        e = por_envio.get(r["id"])
        if not e:
            e = por_envio[r["id"]] = {"id": r["id"], "referencia": r["referencia"], "estado": r["estado"], "siesa_consecutivo": r["siesa_consecutivo"], "mensaje": r["mensaje"] or "",
                                      "fecha": r["fecha"].isoformat() if r["fecha"] else None, "consultado": r["seguimiento_fecha"].isoformat() if r["seguimiento_fecha"] else None,
                                      "tiendas": 0, "empacadas": 0, "despachadas": 0, "entregadas": 0, "novedades": 0, "unidades": 0.0, "valor": 0.0, "lineas": 0, "etapa": 5, "etapas": set(), "cuenta": r["estado"] not in NO_CUENTAN}
        e["tiendas"] += 1; e["empacadas"] += r["etapa"] >= 1      # empacada = ya tiene traslado (CTS): de «Sin escanear» en adelante; «RIT creado» es sin empacar
        e["despachadas"] += r["etapa"] >= 3; e["entregadas"] += r["etapa"] == 5; e["novedades"] += bool(r["novedad"])
        e["unidades"] += r["uds"]; e["valor"] += r["valor"]; e["lineas"] += r["lineas"]
        e["etapas"].add(r["etapa"]); e["etapa"] = min(e["etapa"], r["etapa"])
    lista = list(por_envio.values())
    if estado:
        lista = [e for e in lista if e["estado"] == estado]
    if etapa is not None:
        lista = [e for e in lista if etapa in e["etapas"]]
    total_lista = len(lista)
    for e in lista:
        e["etapas"] = sorted(e["etapas"]); e["etapa_txt"] = ETAPAS.get(e["etapa"], ""); e["unidades"] = round(e["unidades"]); e["valor"] = round(e["valor"])
    return {"periodo": {"desde": d0.isoformat(), "hasta": d1.isoformat()}, "kpis": kpis, "etapas": etapas, "estados": dict(por_estado), "envios": lista[:MAX_LISTA],
            "total_lista": total_lista, "truncado": total_lista > MAX_LISTA, "por_consultar": _por_consultar(rows)}


def _por_consultar(rows: list[dict]) -> int:
    """Despachos ya creados en Siesa que todavia no estan entregados del todo: su avance se ve viejo hasta que alguien lo consulte (boton «Actualizar estados»)."""
    return len({r["id"] for r in rows if r["estado"] == "creada" and r["etapa"] in (-2, 0, 1, 2, 3, 4)})


@router.get("/despachos/{envio_id}")
def detalle(envio_id: int, user=Depends(requiere(PERM))):
    """Cabecera, tiendas (con sus unidades) y progreso. Las lineas (item por item) no se listan: se bajan con /excel."""
    with pg.connect() as c:
        e = c.execute(text("SELECT id, empresa, referencia, estado, mensaje, nota, siesa_consecutivo, fecha_plano, creado FROM ddmrp.despacho_envio WHERE id = :i"), {"i": envio_id}).mappings().first()
        if not e:
            raise HTTPException(404, "No existe ese despacho")
        _empresa_ok(user, e["empresa"])
        w, p = filtro_sql_permisos(user, "l.bodega_id", "mi.categoria")
        p.update(i=envio_id, e=e["empresa"])
        tiendas = [dict(r) for r in c.execute(text(f"""SELECT l.bodega_id, COUNT(*)::int AS lineas, SUM(l.cantidad)::float8 AS unidades
                                                      FROM ddmrp.despacho_envio_linea l LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = :e AND mi.producto_id = l.producto_id
                                                      WHERE l.envio_id = :i AND {w} GROUP BY l.bodega_id ORDER BY l.bodega_id"""), p).mappings()]
    if not tiendas:
        raise HTTPException(404, "Ese despacho no tiene filas de tiendas o laboratorios que puedas ver")
    return {**{k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in e.items()}, "tiendas": tiendas, "n_lineas": sum(t["lineas"] for t in tiendas),
            "unidades": sum(t["unidades"] for t in tiendas), "seguimiento": _solo_visibles(seguimiento_despacho.leer(envio_id), {t["bodega_id"] for t in tiendas})}


COLS_EXCEL = [{"t": "Tienda", "k": "bodega_id", "w": 10}, {"t": "Nombre de la tienda", "k": "tienda", "w": 34}, {"t": "Ítem", "k": "producto_id", "w": 12}, {"t": "Descripción", "k": "descripcion", "w": 48},
              {"t": "Laboratorio", "k": "laboratorio", "w": 18}, {"t": "Cantidad", "k": "cantidad", "f": "int", "w": 11}]


@router.get("/despachos/{envio_id}/excel")
def excel_despacho(envio_id: int, user=Depends(requiere(PERM))):
    """Los items enviados de ese despacho (solo las tiendas y laboratorios que el usuario puede ver), en Excel."""
    with pg.connect() as c:
        e = c.execute(text("SELECT id, empresa, referencia, siesa_consecutivo FROM ddmrp.despacho_envio WHERE id = :i"), {"i": envio_id}).mappings().first()
        if not e:
            raise HTTPException(404, "No existe ese despacho")
        _empresa_ok(user, e["empresa"])
        w, p = filtro_sql_permisos(user, "l.bodega_id", "mi.categoria")
        p.update(i=envio_id, e=e["empresa"])
        filas = [dict(r) for r in c.execute(text(f"""SELECT l.bodega_id, COALESCE(mb.descripcion, '') AS tienda, l.producto_id, COALESCE(mi.descripcion, '') AS descripcion,
                                                            COALESCE(mi.categoria, '') AS laboratorio, l.cantidad::float8 AS cantidad
                                                     FROM ddmrp.despacho_envio_linea l
                                                     LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = :e AND mi.producto_id = l.producto_id
                                                     LEFT JOIN ddmrp.maestro_bodega mb ON mb.empresa = :e AND mb.bodega_id = l.bodega_id
                                                     WHERE l.envio_id = :i AND {w} ORDER BY l.bodega_id, l.producto_id"""), p).mappings()]
    if not filas:
        raise HTTPException(404, "Ese despacho no tiene filas de tiendas o laboratorios que puedas ver")
    wb = excel.libro()
    excel.hoja(wb, "Items enviados", COLS_EXCEL, filas, fijar=2)
    excel.hoja_texto(wb, "Despacho", [("Referencia", e["referencia"]), ("Consecutivo Siesa", e["siesa_consecutivo"] or ""), ("Empresa", e["empresa"]), ("Generado", datetime.now().strftime("%Y-%m-%d %H:%M")),
                                      ("Usuario", f"{user.get('nombre', '')} ({user.get('id', '')})"), ("Filas", len(filas)), ("Unidades", round(sum(f["cantidad"] for f in filas)))])
    nombre = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(e["referencia"]))[:60] or f"despacho_{envio_id}"
    return Response(excel.a_bytes(wb), media_type=excel.XLSX, headers={"Content-Disposition": f'attachment; filename="{nombre}_items.xlsx"'})


def _solo_visibles(s: dict, visibles: set[str]) -> dict:
    """El seguimiento guardado trae todas las tiendas del despacho: se dejan solo las que el usuario puede ver y se rehace el resumen."""
    tiendas = [t for t in s.get("tiendas", []) if t["bodega_id"] in visibles]
    resumen: dict[str, int] = {}
    for t in tiendas:
        resumen[str(t["etapa"])] = resumen.get(str(t["etapa"]), 0) + 1
    return {**s, "tiendas": tiendas, "resumen": dict(sorted(resumen.items(), key=lambda kv: int(kv[0]))), "novedades": sum(1 for t in tiendas if t["novedad"])}


def _dueno(envio_id: int, user: dict) -> str:
    with pg.connect() as c:
        emp = c.execute(text("SELECT empresa FROM ddmrp.despacho_envio WHERE id = :i"), {"i": envio_id}).scalar()
    if not emp:
        raise HTTPException(404, "No existe ese despacho")
    _empresa_ok(user, emp)
    return emp


@router.post("/despachos/{envio_id}/seguimiento")
def actualizar_uno(envio_id: int, user=Depends(requiere(PERM))):
    """Consulta Siesa y la app de logistica y deja guardado el avance de ese despacho. Solo lectura: no cambia nada en Siesa ni en logistica."""
    _dueno(envio_id, user)
    s = seguimiento_despacho.actualizar(envio_id)
    w, p = filtro_sql_permisos(user, "l.bodega_id", "mi.categoria")
    p["i"] = envio_id
    with pg.connect() as c:
        visibles = {r[0] for r in c.execute(text(f"SELECT DISTINCT l.bodega_id FROM ddmrp.despacho_envio_linea l JOIN ddmrp.despacho_envio e ON e.id = l.envio_id "
                                                 f"LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = e.empresa AND mi.producto_id = l.producto_id WHERE l.envio_id = :i AND {w}"), p).all()}
    return _solo_visibles(s, visibles)


class ActualizarIn(BaseModel):
    empresa: str
    desde: str
    hasta: str


@router.post("/despachos/actualizar")
def actualizar_rango(b: ActualizarIn, user=Depends(requiere(PERM))):
    """Consulta Siesa y Logistica de los despachos del rango que ya estan creados en Siesa y aun no estan entregados (o nunca se han consultado). Hasta MAX_ACTUALIZAR por vez:
    si hay mas, el boton se vuelve a pulsar. Los que se consultaron hace menos de MINUTOS_VIGENTE minutos se saltan."""
    _empresa_ok(user, b.empresa)
    d0, d1 = _fechas(b.desde, b.hasta)
    with pg.connect() as c:
        ids = [r[0] for r in c.execute(text(f"""SELECT e.id FROM ddmrp.despacho_envio e
                    WHERE e.empresa = :emp AND e.estado = 'creada' AND {FECHA} BETWEEN :d0 AND :d1
                      AND (e.seguimiento_fecha IS NULL OR e.seguimiento_fecha < now() - make_interval(mins => :m))
                      AND (NOT EXISTS (SELECT 1 FROM ddmrp.despacho_seguimiento s WHERE s.envio_id = e.id)
                           OR EXISTS (SELECT 1 FROM ddmrp.despacho_seguimiento s WHERE s.envio_id = e.id AND s.etapa < 5))
                    ORDER BY e.id DESC"""), {"emp": b.empresa, "d0": d0, "d1": d1, "m": MINUTOS_VIGENTE}).all()]
    lote = ids[:MAX_ACTUALIZAR]
    fallas: list[str] = []

    def uno(i: int):
        try:
            seguimiento_despacho.actualizar(i)
            return None
        except Exception as ex:     # noqa: BLE001
            return f"{i}: {str(ex)[:120]}"
    with ThreadPoolExecutor(max_workers=4) as ex:
        for r in ex.map(uno, lote):
            if r:
                fallas.append(r)
    return {"consultados": len(lote) - len(fallas), "faltan": max(0, len(ids) - len(lote)), "fallas": fallas[:5]}
