"""Compras: necesidades de compra del CEDI (solo lectura). Parte del buffer del CEDI de la ultima corrida del motor (ddmrp.sugerencias_cedi), deja los items que
SE COMPRAN en esa empresa (maestro «Criterios comprables») y que tienen algo que pedir, les pone proveedor, costo y multiplo de pedido de los maestros de compras
y los agrupa por proveedor. No crea ni envia nada: es lo que compras valida antes de armar ordenes."""
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import text
from .. import excel
from ..activos import solo_activos
from ..auditoria_xlsx import construir, PARAMS
from ..bitacora import evento, usuario_de
from ..db import pg
from ..reglas_empresa import todas_compras, todas_param
from ..orchestrator import recalcular_compras
from ..security import usuario_actual, filtro_sql_permisos, requiere

router = APIRouter(prefix="/compras", tags=["compras"], dependencies=[Depends(requiere("ver_compras", "gestionar_compras"))])
ULTIMA = "ANY (SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado='ok' GROUP BY empresa)"   # la ultima corrida buena de CADA empresa (sus filas solo existen bajo su propia corrida)
# categoria de compras = criterio del plan 001 de Siesa
CAT_ID = "(SELECT ci.criterio_id FROM ddmrp.item_criterio ci WHERE ci.empresa = s.empresa AND ci.producto_id = s.producto_id AND ci.plan_id = '001' LIMIT 1)"
CAT_NOM = ("(SELECT CASE WHEN cr.nombre IS NULL THEN ci.criterio_id ELSE ci.criterio_id || ' · ' || cr.nombre END FROM ddmrp.item_criterio ci "
           "LEFT JOIN ddmrp.criterio cr ON cr.plan_id = ci.plan_id AND cr.criterio_id = ci.criterio_id WHERE ci.empresa = s.empresa AND ci.producto_id = s.producto_id AND ci.plan_id = '001' LIMIT 1)")
# se compra si la categoria no esta marcada como produccion propia en esa empresa (sin fila o vacio = se compra)
# mercancia en consignacion = criterio 0001 del plan 007 de Siesa (esos items van en OC aparte, con el indicador de consignacion prendido)
CONSIG_PLAN, CONSIG_CRIT = "007", "0001"
CONSIG = f"(EXISTS (SELECT 1 FROM ddmrp.item_criterio cn WHERE cn.empresa = s.empresa AND cn.producto_id = s.producto_id AND cn.plan_id = '{CONSIG_PLAN}' AND cn.criterio_id = '{CONSIG_CRIT}'))"
COMPRABLE = f"COALESCE((SELECT cc.se_compra FROM ddmrp.categoria_compra cc WHERE cc.empresa = s.empresa AND cc.plan_id = '001' AND cc.criterio_id = {CAT_ID}), 1) <> 0"
CONFIG_DEFECTO = {"pedido_minimo_bloquea": 0.0, "poca_historia_meses": 3.0, "frecuencia_defecto": 15.0, "compras_sin_movimiento": 0.0}
_CACHE_NEC: dict = {}      # lo ya calculado de /compras/necesidades: volver a una lista que se acaba de ver no repite el calculo (se invalida solo al editar o al correr el motor)
_NEC_TTL = 60
SIN_MOV = "SIN MOV."   # «zona» de las filas que no vienen del buffer: items de compra sin ventas, inventario ni OC (regla compras_sin_movimiento)


def _fuente_cedi() -> str:
    """Origen de las filas `s` de Necesidades. Con la regla compras_sin_movimiento = Si en una empresa, a las filas del buffer del CEDI (ultima corrida) se suman, SOLO para esa
    empresa, los items de compra activos que el buffer no trae (sin ventas, inventario ni OC): salen con necesidad 0 para que compras les ponga la cantidad a mano."""
    ult_emp = "(SELECT max(em.id) FROM ddmrp.ejecucion_motor em WHERE em.estado = 'ok' AND em.empresa = ic0.empresa)"
    return f"""(SELECT ejecucion_id, empresa, bodega_id, producto_id, frecuencia, unidad_despacho, demanda_calificada, regla_objetivo, condenado, adu, lead_time, inventario, en_transito,
                flujo_neto, tor, toy_aj, tog_aj, pct_buffer, zona::text AS zona, cantidad_sugerida FROM ddmrp.sugerencias_cedi WHERE ejecucion_id = {ULTIMA}
              UNION ALL
              SELECT {ult_emp}, ic0.empresa, ce.bodega_id, ic0.producto_id, NULL::numeric, 1::numeric, 0::numeric, 0, false, 0::numeric, NULL::numeric, 0::numeric, 0::numeric,
                0::numeric, 0::numeric, 0::numeric, 0::numeric, NULL::numeric, '{SIN_MOV}'::text, 0::numeric
              FROM ddmrp.item_compra ic0
              JOIN (SELECT empresa, min(bodega_id) AS bodega_id FROM ddmrp.maestro_cedi GROUP BY empresa) ce ON ce.empresa = ic0.empresa
              JOIN ddmrp.v_compras_config vc ON vc.empresa = ic0.empresa AND vc.clave = 'compras_sin_movimiento' AND vc.valor >= 1
              WHERE NOT EXISTS (SELECT 1 FROM ddmrp.sugerencias_cedi x WHERE x.ejecucion_id = {ult_emp} AND x.empresa = ic0.empresa AND x.producto_id = ic0.producto_id))"""


def _csv(v: str | None) -> list[str]:
    return [x.strip() for x in (v or "").split(",") if x.strip()]


def _config(c, empresa: str | None = None) -> dict:
    """Reglas de compras de la empresa (las suyas o, si no las cambio, las generales)."""
    cfg = dict(CONFIG_DEFECTO)
    try:
        cfg.update(todas_compras(c, empresa))
    except Exception:
        pass
    return cfg


def _redondear(q: float, u: float, modo: str) -> float:
    """Cantidad al multiplo de la unidad de pedido: arriba (por defecto), cercano o abajo."""
    u = u if u and u > 0 else 1.0
    k = q / u
    n = math.floor(k + 1e-9) if modo == "abajo" else math.floor(k + 0.5) if modo == "cercano" else math.ceil(k - 1e-9)
    return float(max(n, 0) * u)


def _subir(q: float, u: float) -> float:
    """Cantidad llevada SIEMPRE hacia arriba al multiplo de la unidad de pedido (para el MOQ)."""
    u = u if u and u > 0 else 1.0
    return float(math.ceil(q / u - 1e-9) * u)


def _mes_hace(meses: int) -> str:
    t = date.today(); m = t.year * 12 + t.month - 1 - meses
    return f"{m // 12:04d}{m % 12 + 1:02d}"


def _necesidades(user, empresa, proveedores, categorias, labs, zonas, q, limite: int = 5000, todos: bool = False) -> dict:
    w, p = filtro_sql_permisos(user, "s.bodega_id", "mi.categoria")
    # entran los que piden algo Y los que compras ya edito (la cantidad editada se conserva aunque el motor ya no pida nada)
    cond = [f"s.ejecucion_id = {ULTIMA}", "NOT s.condenado", *([] if todos else ["(s.cantidad_sugerida > 0 OR cm.cantidad IS NOT NULL)"]), solo_activos("s"), COMPRABLE, "COALESCE(ic.activo, 1) <> 0", w]
    if _csv(empresa):
        cond.append("s.empresa = ANY(:f_emp)"); p["f_emp"] = _csv(empresa)
    if _csv(categorias):
        cond.append(f"{CAT_ID} = ANY(:f_cat)"); p["f_cat"] = _csv(categorias)
    if _csv(labs):
        cond.append("COALESCE(mi.categoria, '') = ANY(:f_lab)"); p["f_lab"] = _csv(labs)
    if _csv(zonas):
        cond.append("s.zona::text = ANY(:f_zona)"); p["f_zona"] = _csv(zonas)
    if q and q.strip():
        cond.append("(s.producto_id ILIKE :f_q OR mi.descripcion ILIKE :f_q)"); p["f_q"] = f"%{q.strip()}%"
    # el calculo de ventas e inventario de tiendas solo hace falta para los items de compra (y, si se filtro por laboratorio, solo para los de ese laboratorio)
    x_hist = x_tien = ""
    if _csv(labs):
        x_hist = " AND EXISTS (SELECT 1 FROM ddmrp.maestro_item mx WHERE mx.empresa = a.empresa AND mx.producto_id = a.producto_id AND COALESCE(mx.categoria, '') = ANY(:f_lab))"
        x_tien = " AND EXISTS (SELECT 1 FROM ddmrp.maestro_item mx WHERE mx.empresa = e.empresa AND mx.producto_id = e.producto_id AND COALESCE(mx.categoria, '') = ANY(:f_lab))"
    base = f"""WITH hist AS MATERIALIZED (
      SELECT empresa, producto_id, count(*) FILTER (WHERE q > 0)::int AS meses,
             sum(q) FILTER (WHERE mes >= :mes4) AS total4, sum(qt) FILTER (WHERE mes >= :mes4) AS tiendas4 FROM (   -- total4/tiendas4: venta de los meses que entran al ADU, partida en tiendas y venta directa del CEDI (su bodega y las que venden por factura: domicilios, web, Melonn…), en el mismo recorrido
        SELECT o.empresa, a.producto_id, a.mes, sum(a.cantidad) AS q, sum(a.cantidad) FILTER (WHERE o.origen <> o.cedi AND bf.bodega_id IS NULL) AS qt
        FROM ddmrp.ventas_mensual a JOIN ddmrp.v_origen_cedi o ON o.empresa = a.empresa AND o.origen = a.bodega_id
        LEFT JOIN ddmrp.bodega_factura bf ON bf.empresa = o.empresa AND bf.bodega_id = o.origen
        WHERE a.mes >= :mes12 AND EXISTS (SELECT 1 FROM ddmrp.item_compra icx WHERE icx.empresa = a.empresa AND icx.producto_id = a.producto_id){x_hist} GROUP BY 1, 2, 3) x GROUP BY 1, 2),
    tiendas AS MATERIALIZED (   -- inventario de todas las tiendas de la empresa (sin el CEDI) en la ultima corrida
      SELECT e.empresa, e.producto_id, sum(e.inventario) AS inv FROM ddmrp.sugerencias_envio e
      WHERE e.ejecucion_id = {ULTIMA} AND NOT EXISTS (SELECT 1 FROM ddmrp.maestro_cedi mc WHERE mc.empresa = e.empresa AND mc.bodega_id = e.bodega_id)
        AND EXISTS (SELECT 1 FROM ddmrp.item_compra icx WHERE icx.empresa = e.empresa AND icx.producto_id = e.producto_id){x_tien}
      GROUP BY 1, 2)
      SELECT s.empresa, s.bodega_id, s.producto_id, mi.descripcion, COALESCE(mi.categoria, '') AS lab_cod, lb.nombre AS lab_nombre, {CAT_NOM} AS categoria, {CONSIG} AS consignacion,
             ic.proveedor_id, ic.sucursal, pv.nombre AS proveedor_nombre, COALESCE(pv.activo, 1) AS prov_activo, COALESCE(pv.redondeo, 'arriba') AS redondeo,
             pv.pedido_minimo::float8 AS pedido_minimo,
             s.frecuencia::float8 AS frecuencia, s.unidad_despacho::float8 AS unidad_despacho, s.demanda_calificada::float8 AS demanda_calificada,
             COALESCE(s.regla_objetivo, 0)::int AS regla_objetivo, s.condenado::int AS condenado,
             s.adu::float8 AS adu, ROUND(s.adu::numeric * COALESCE(LEAST(1, GREATEST(0, h.tiendas4 / NULLIF(h.total4, 0))), 1), 2)::float8 AS adu_tiendas,
             (ROUND(s.adu::numeric, 2) - ROUND(s.adu::numeric * COALESCE(LEAST(1, GREATEST(0, h.tiendas4 / NULLIF(h.total4, 0))), 1), 2))::float8 AS adu_cedi, s.lead_time::float8 AS lead_time, s.inventario::float8 AS inventario, COALESCE(tn.inv, 0)::float8 AS inventario_tiendas, s.en_transito::float8 AS en_transito, s.flujo_neto::float8 AS flujo_neto,
             s.tor::float8 AS tor, s.toy_aj::float8 AS toy_aj, s.tog_aj::float8 AS tog_aj, s.pct_buffer::float8 AS pct_buffer, s.zona::text AS zona, s.cantidad_sugerida::float8 AS qty_buffer,
             COALESCE(NULLIF(ic.moq, 0), 1)::float8 AS moq, pv.frecuencia::float8 AS frecuencia_proveedor,
             COALESCE(NULLIF(ic.unidad_pedido, 0), 1)::float8 AS unidad_pedido, COALESCE(NULLIF(ic.unidad_empaque, 0), 1)::float8 AS unidad_empaque,
             COALESCE(ic.cotizacion, ic.cotizacion_siesa, ic.ultimo_costo)::float8 AS costo,
             ccs.costo::float8 AS costo_manual,
             CASE WHEN ic.cotizacion IS NOT NULL THEN 'Manual' WHEN ic.cotizacion_siesa IS NOT NULL THEN 'Cotización' WHEN ic.ultimo_costo IS NOT NULL THEN 'Última compra' END AS origen_costo,
             CASE WHEN ic.cotizacion IS NOT NULL THEN NULL WHEN ic.cotizacion_siesa IS NOT NULL THEN ic.cotizacion_fecha ELSE ic.ultimo_costo_fecha END AS costo_fecha,
             ic.iva_tasa::float8 AS iva_tasa, COALESCE(h.meses, 0) AS meses_venta, pv.leadtime::float8 AS leadtime_proveedor, pv.cond_pago AS cond_pago, COALESCE(pv.email_para, '') AS prov_email_para, COALESCE(pv.email_cc, '') AS prov_email_cc,
             cm.cantidad::float8 AS qty_manual, cm.nota AS qty_nota, cm.usuario AS qty_usuario, cm.actualizado AS qty_fecha
      FROM ddmrp.sugerencias_cedi s
      JOIN ddmrp.item_compra ic ON ic.empresa = s.empresa AND ic.producto_id = s.producto_id
      LEFT JOIN ddmrp.compras_cantidad cm ON cm.empresa = s.empresa AND cm.producto_id = s.producto_id
      LEFT JOIN ddmrp.compras_costo ccs ON ccs.empresa = s.empresa AND ccs.producto_id = s.producto_id
      LEFT JOIN ddmrp.proveedor pv ON pv.empresa = ic.empresa AND pv.proveedor_id = ic.proveedor_id AND pv.sucursal = ic.sucursal
      LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = s.empresa AND mi.producto_id = s.producto_id
      LEFT JOIN ddmrp.laboratorio lb ON lb.empresa = mi.empresa AND lb.codigo = mi.categoria
      LEFT JOIN hist h ON h.empresa = s.empresa AND h.producto_id = s.producto_id
      LEFT JOIN tiendas tn ON tn.empresa = s.empresa AND tn.producto_id = s.producto_id"""
    p["mes12"] = _mes_hace(11); p["mes4"] = _mes_hace(3)      # 4 = meses que entran al ADU del motor
    prov_cond = _csv(proveedores)
    with pg.connect() as c:
        cfgs = {e: _config(c, e) for e in (_csv(empresa) or ["05", "21"])}     # cada empresa con sus reglas de compras
        fuente = _fuente_cedi() if any(v.get("compras_sin_movimiento", 0) >= 1 for v in cfgs.values()) else "ddmrp.sugerencias_cedi"
        base = base.replace("      FROM ddmrp.sugerencias_cedi s\n      JOIN ddmrp.item_compra ic", f"      FROM {fuente} s\n      JOIN ddmrp.item_compra ic", 1)
        cfg = cfgs[(_csv(empresa) or ["05"])[0]]                                    # la que se muestra en pantalla: la de la empresa elegida (con varias, la primera)
        ej = c.execute(text(f"SELECT id, fecha_calculo FROM ddmrp.ejecucion_motor WHERE id = {ULTIMA} ORDER BY id LIMIT 1")).mappings().first()
        con_prov = " AND ".join(cond + ["ic.proveedor_id IS NOT NULL"] + (["ic.proveedor_id = ANY(:f_prov)"] if prov_cond else []))
        if prov_cond:
            p["f_prov"] = prov_cond
        sin_cond = " AND ".join(cond + ["ic.proveedor_id IS NULL"])

        def _filas():
            with pg.connect() as c2:
                return [dict(r) for r in c2.execute(text(f"{base} WHERE {con_prov} ORDER BY CASE s.zona::text WHEN 'ROJA' THEN 0 WHEN 'AMARILLA' THEN 1 WHEN 'VERDE' THEN 2 ELSE 3 END, s.pct_buffer NULLS FIRST, s.producto_id LIMIT :lim"), {**p, "lim": limite + 1}).mappings()]

        def _sin():
            with pg.connect() as c2:
                return [dict(r) for r in c2.execute(text(f"{base} WHERE {sin_cond} ORDER BY s.pct_buffer NULLS FIRST, s.producto_id LIMIT 1000"), p).mappings()]

        def _n_sin():
            with pg.connect() as c2:
                return c2.execute(text(f"SELECT count(*) FROM {fuente} s JOIN ddmrp.item_compra ic ON ic.empresa = s.empresa AND ic.producto_id = s.producto_id "
                                       f"LEFT JOIN ddmrp.compras_cantidad cm ON cm.empresa = s.empresa AND cm.producto_id = s.producto_id "
                                       f"LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = s.empresa AND mi.producto_id = s.producto_id WHERE {sin_cond}"), {k: v for k, v in p.items() if k != "mes12"}).scalar()
        with ThreadPoolExecutor(max_workers=3) as ex:      # las tres consultas son independientes: corren a la vez
            f1, f2, f3 = ex.submit(_filas), ex.submit(_sin), ex.submit(_n_sin)
            filas, sin, n_sin = f1.result(), f2.result(), f3.result()
    truncado = len(filas) > limite
    filas = filas[:limite]
    poca_de = lambda e: cfgs.get(e, cfg).get("poca_historia_meses", 3.0)
    grupos: dict[tuple, dict] = {}
    for f in filas:
        base = _redondear(f["qty_buffer"], f["unidad_pedido"], f["redondeo"])
        moq_m = _subir(f["moq"], f["unidad_pedido"])
        f["subio_moq"] = base > 0 and base < moq_m                    # el pedido quedaba por debajo del MOQ del ítem: se sube al mínimo (al múltiplo de pedido)
        f["qty_calculada"] = moq_m if f["subio_moq"] else base
        f["editada"] = f["qty_manual"] is not None
        f["qty_pedir"] = f["qty_manual"] if f["editada"] else f["qty_calculada"]   # lo que compras edito manda sobre el calculo
        f["costo_calculado"] = f["costo"]                  # la cotizacion: manual › Siesa › ultima compra
        f["costo_editado"] = f["costo_manual"] is not None
        if f["costo_editado"]:
            f["costo"] = f["costo_manual"]; f["origen_costo"] = "Editado"
        costo = f["costo"]
        f["valor"] = f["qty_pedir"] * costo if costo is not None else None
        f["iva"] = f["valor"] * f["iva_tasa"] / 100 if f["valor"] is not None and f["iva_tasa"] is not None else None
        f["total"] = (f["valor"] + (f["iva"] or 0)) if f["valor"] is not None else None
        a = (f["adu"] or 0) / 30
        f["cobertura_dias"] = f["inventario"] / a if a > 0 else None
        alertas = []
        if costo is None: alertas.append("Sin cotización")
        if f["costo_editado"]:
            ref = f["costo_calculado"]
            alertas.append("Costo editado" + (f" ({(costo / ref - 1) * 100:+.0f}% vs cotización)" if ref else " (sin cotización de referencia)"))
        if f["meses_venta"] < poca_de(f["empresa"]): alertas.append(f"Poca historia ({f['meses_venta']} m)")
        if not f["prov_activo"]: alertas.append("Proveedor inactivo")
        if f["editada"]:
            alertas.append(f"Cantidad editada (el buffer pedía {round(f['qty_buffer']):,})".replace(",", "."))
            u = f["unidad_pedido"]
            if u > 1 and abs(f["qty_manual"] / u - round(f["qty_manual"] / u)) > 1e-9: alertas.append("No es múltiplo de la unidad de pedido")
            if f["qty_manual"] > 2 * max(f["qty_buffer"], 1): alertas.append("Más del doble de lo que pide el buffer")
            if f["qty_manual"] < f["moq"]: alertas.append(f"Menor que el MOQ ({f['moq']:g})")
        elif f["qty_pedir"] <= 0 and f["qty_buffer"] > 0: alertas.append("Redondeo a 0")
        elif f["subio_moq"]: alertas.append(f"Subió al MOQ ({f['moq']:g})")
        if f["zona"] == SIN_MOV: alertas.append("Sin movimiento (sin ventas, inventario ni OC): el buffer no calcula, la cantidad se pone a mano")
        f["alertas"] = "; ".join(alertas)
        k = (f["empresa"], f["proveedor_id"], f["sucursal"])
        g = grupos.setdefault(k, {"empresa": f["empresa"], "proveedor_id": f["proveedor_id"], "sucursal": f["sucursal"], "proveedor_nombre": f["proveedor_nombre"],
                                  "activo": bool(f["prov_activo"]), "redondeo": f["redondeo"], "pedido_minimo": f["pedido_minimo"],
                                  "cond_pago": f["cond_pago"], "leadtime": f["leadtime_proveedor"], "frecuencia": f["frecuencia_proveedor"] if f["frecuencia_proveedor"] is not None else cfgs.get(f["empresa"], cfg).get("frecuencia_defecto", 15.0), "items": 0, "unidades": 0.0, "valor": 0.0, "iva": 0.0, "total": 0.0, "sin_costo": 0, "poca_historia": 0, "editadas": 0})
        g["items"] += 1; g["unidades"] += f["qty_pedir"]
        g["email_para"] = f["prov_email_para"]; g["email_cc"] = f["prov_email_cc"]
        if f["editada"]: g["editadas"] += 1
        if f["valor"] is None: g["sin_costo"] += 1 if f["qty_pedir"] > 0 else 0      # los ítems sin necesidad no cuentan como faltantes
        else: g["valor"] += f["valor"]; g["iva"] += f["iva"] or 0; g["total"] += f["total"]
        if f["meses_venta"] < poca_de(f["empresa"]) and f["qty_pedir"] > 0: g["poca_historia"] += 1
    provs = []
    for g in grupos.values():
        pm = g["pedido_minimo"]
        g["bajo_minimo"] = bool(pm and pm > 0 and g["items"] > g["sin_costo"] and g["valor"] < pm and g["unidades"] > 0)
        g["sin_cond_pago"] = not (g["cond_pago"] or "").strip()
        g["sin_email"] = not (g.get("email_para") or "").strip()
        # datos que le faltan al proveedor para poder montar su OC (la fila sale en naranja en la vista por proveedor)
        g["faltan"] = "; ".join(x for x in ("Sin correo" if g["sin_email"] else "", "Sin condición de pago" if g["sin_cond_pago"] else "",
                                            f"Sin cotización ({g['sin_costo']})" if g["sin_costo"] else "", "Proveedor inactivo" if not g["activo"] else "") if x)
        g["estado"] = ("Bajo el pedido mínimo" if g["bajo_minimo"] else "Sin condición de pago" if g["sin_cond_pago"] else "Incompleto (ítems sin cotización)" if g["sin_costo"]
                       else "Proveedor inactivo" if not g["activo"] else "Sin correo del proveedor" if g["sin_email"] else "OK")
        provs.append(g)
    bloqueados = [g for g in provs if g["bajo_minimo"] and cfgs.get(g["empresa"], cfg).get("pedido_minimo_bloquea", 0) >= 1]   # cada empresa decide si bloquea o solo avisa
    if bloqueados:   # «bloquear y no mostrar»: los proveedores bajo su pedido minimo salen de la lista (y de los totales)
        quitar = {(g["empresa"], g["proveedor_id"], g["sucursal"]) for g in bloqueados}
        filas = [f for f in filas if (f["empresa"], f["proveedor_id"], f["sucursal"]) not in quitar]
        provs = [g for g in provs if (g["empresa"], g["proveedor_id"], g["sucursal"]) not in quitar]
    provs.sort(key=lambda g: -g["total"])
    tot = {"proveedores": len(provs), "items": sum(1 for f in filas if f["qty_pedir"] > 0), "unidades": sum(f["qty_pedir"] for f in filas), "valor": sum(g["valor"] for g in provs),
           "iva": sum(g["iva"] for g in provs), "total": sum(g["total"] for g in provs), "sin_costo": sum(1 for f in filas if f["costo"] is None and f["qty_pedir"] > 0),
           "poca_historia": sum(1 for f in filas if f["meses_venta"] < poca_de(f["empresa"]) and f["qty_pedir"] > 0), "editadas": sum(1 for f in filas if f["editada"]), "bajo_minimo": sum(1 for g in provs if g["bajo_minimo"]), "bloqueados": len(bloqueados)}
    aviso = None if ej else "Aún no hay una corrida del motor con el buffer del CEDI: corre el motor."
    return {"config": cfg, "ejecucion": dict(ej) if ej else None, "aviso": aviso, "filas": filas, "proveedores": provs, "bloqueados": bloqueados,
            "sin_proveedor": {"total": n_sin, "filas": sin}, "totales": tot, "truncado": truncado}


@router.get("/necesidades")
def necesidades(empresa: str | None = None, proveedores: str | None = None, categorias: str | None = None, labs: str | None = None, zonas: str | None = None,
                q: str | None = None, todos: bool = False, limit: int = Query(5000, ge=1, le=20000), user=Depends(usuario_actual)):
    """Necesidades de compra del CEDI: items a pedir con proveedor, cantidad (al multiplo de pedido), costo y valor; resumen por proveedor; y los items que se compran
    pero no tienen proveedor. Filtros: empresa, proveedores (NIT), categorias (codigos del plan 001), labs, zonas, texto."""
    # Cache: la misma consulta del mismo usuario se devuelve de memoria mientras no cambie nada. La "huella" cambia con una corrida nueva del motor y con cualquier edicion
    # (cantidades, costos) o montaje de OC; los correos de proveedor y los maestros se ven a mas tardar en _NEC_TTL segundos.
    with pg.connect() as c:
        huella = tuple(c.execute(text(f"""SELECT (SELECT string_agg(id::text, ',' ORDER BY id) FROM ddmrp.ejecucion_motor WHERE id = {ULTIMA}),
                      (SELECT count(*)::text || '/' || COALESCE(max(actualizado)::text, '') FROM ddmrp.compras_cantidad),
                      (SELECT count(*)::text || '/' || COALESCE(max(actualizado)::text, '') FROM ddmrp.compras_costo)""")).one())
    clave = (user["id"], empresa, proveedores, categorias, labs, zonas, q, limit, todos, huella)
    hit = _CACHE_NEC.get(clave)
    if hit and time.time() - hit[0] < _NEC_TTL:
        return hit[1]
    r = _necesidades(user, empresa, proveedores, categorias, labs, zonas, q, limit, todos=todos)
    if len(_CACHE_NEC) >= 24:
        _CACHE_NEC.pop(next(iter(_CACHE_NEC)))
    _CACHE_NEC[clave] = (time.time(), r)
    return r


class CantidadIn(BaseModel):
    empresa: str
    producto_id: str
    cantidad: float | None = None    # None = quitar la edicion (vuelve al calculo)
    nota: str | None = None


@router.put("/cantidad")
def guardar_cantidad(b: CantidadIn, user=Depends(requiere("gestionar_compras"))):
    """Guarda la cantidad a pedir que compras edito para un item (o la quita). Vive aparte del calculo: sobrevive a las corridas del motor y se conserva hasta que se monte la OC."""
    if b.cantidad is not None and not (b.cantidad >= 0 and b.cantidad < 1e9):
        raise HTTPException(400, "La cantidad debe ser un número mayor o igual a 0")
    with pg.begin() as c:
        if not c.execute(text("SELECT 1 FROM ddmrp.item_compra WHERE empresa = :e AND producto_id = :p"), {"e": b.empresa, "p": b.producto_id}).first():
            raise HTTPException(404, "Ese ítem no existe en los maestros de compras de esa empresa")
        if b.cantidad is None:
            c.execute(text("DELETE FROM ddmrp.compras_cantidad WHERE empresa = :e AND producto_id = :p"), {"e": b.empresa, "p": b.producto_id})
        else:
            c.execute(text("""INSERT INTO ddmrp.compras_cantidad (empresa, producto_id, cantidad, nota, usuario, actualizado) VALUES (:e, :p, :q, :n, :u, now())
                              ON CONFLICT (empresa, producto_id) DO UPDATE SET cantidad = EXCLUDED.cantidad, nota = COALESCE(EXCLUDED.nota, ddmrp.compras_cantidad.nota),
                                                                              usuario = EXCLUDED.usuario, actualizado = now()"""),
                      {"e": b.empresa, "p": b.producto_id, "q": b.cantidad, "n": (b.nota or "").strip() or None, "u": usuario_de(user)})
    evento("compras", usuario_de(user), f"Cantidad a pedir de {b.empresa}/{b.producto_id}: " + ("restablecida al cálculo" if b.cantidad is None else f"{b.cantidad:g}"),
           {"empresa": b.empresa, "producto_id": b.producto_id, "cantidad": b.cantidad})
    return {"ok": True}


class CorreoIn(BaseModel):
    empresa: str
    proveedor_id: str
    sucursal: str = "001"
    email_para: str | None = None
    email_cc: str | None = None


class LlaveProv(BaseModel):
    empresa: str
    proveedor_id: str
    sucursal: str = "001"


@router.post("/proveedor-correos")
def leer_correos(llaves: list[LlaveProv], user=Depends(requiere("gestionar_compras", "ver_compras"))):
    """Correos VIGENTES en el maestro de proveedores de esos proveedores: la pantalla de necesidades los usa para ponerse al dia (si alguien los cargo en Maestros despues de
    calcular) sin recalcular las necesidades."""
    if not llaves:
        return {}
    with pg.connect() as c:
        rows = c.execute(text("""SELECT p.empresa, p.proveedor_id, p.sucursal, COALESCE(p.email_para, '') AS email_para, COALESCE(p.email_cc, '') AS email_cc
                                 FROM ddmrp.proveedor p JOIN unnest(CAST(:e AS text[]), CAST(:p AS text[]), CAST(:s AS text[])) k(e, p, s)
                                   ON k.e = p.empresa AND k.p = p.proveedor_id AND k.s = p.sucursal"""),
                         {"e": [x.empresa for x in llaves], "p": [x.proveedor_id for x in llaves], "s": [x.sucursal for x in llaves]}).mappings().all()
    return {f"{r['empresa']}|{r['proveedor_id']}|{r['sucursal']}": {"email_para": r["email_para"], "email_cc": r["email_cc"]} for r in rows}


@router.put("/proveedor-correo")
def guardar_correo(b: CorreoIn, user=Depends(requiere("gestionar_compras"))):
    """Guarda los correos del proveedor (varios separados por ; o coma) desde la vista por proveedor. Solo cambia el campo que llega (None = no tocar, vacio = borrar)."""
    from .maestros import _EMAIL
    sets, p = [], {"e": b.empresa, "p": b.proveedor_id, "s": b.sucursal}
    for campo, v in (("email_para", b.email_para), ("email_cc", b.email_cc)):
        if v is None:
            continue
        partes = [x.strip().lower() for x in v.split(";") if x.strip()]      # el maestro pide varios correos separados por ; (no coma ni espacios)
        malos = [x for x in partes if not _EMAIL.match(x)]
        if malos:
            raise HTTPException(400, f"Correo inválido: {', '.join(malos)}. Escribe cada correo completo y sepáralos con ; (punto y coma).")
        p[campo] = "; ".join(dict.fromkeys(partes)) or None
        sets.append(f"{campo} = :{campo}")
    if not sets:
        raise HTTPException(400, "No llegó ningún correo")
    with pg.begin() as c:
        if not c.execute(text(f"UPDATE ddmrp.proveedor SET {', '.join(sets)} WHERE empresa = :e AND proveedor_id = :p AND sucursal = :s RETURNING 1"), p).first():
            raise HTTPException(404, "Ese proveedor no existe en el maestro de proveedores")
    _CACHE_NEC.clear()
    evento("compras", usuario_de(user), f"Correos del proveedor {b.empresa}/{b.proveedor_id}: " + "; ".join(f"{k}={p[k] or '(vacío)'}" for k in ("email_para", "email_cc") if k in p),
           {"empresa": b.empresa, "proveedor_id": b.proveedor_id})
    return {"ok": True, "email_para": p.get("email_para"), "email_cc": p.get("email_cc")}


class CostoIn(BaseModel):
    empresa: str
    producto_id: str
    costo: float | None = None       # None = quitar la edicion (vuelve a la cotizacion)


@router.put("/costo")
def guardar_costo(b: CostoIn, user=Depends(requiere("gestionar_compras"))):
    """Guarda el costo que compras edito para un item (o lo quita). Se compara contra la cotizacion para decidir si la OC pasa por revision; se conserva hasta que se monte la OC."""
    if b.costo is not None and not (0 < b.costo < 1e12):
        raise HTTPException(400, "El costo debe ser un número mayor a 0")
    with pg.begin() as c:
        if not c.execute(text("SELECT 1 FROM ddmrp.item_compra WHERE empresa = :e AND producto_id = :p"), {"e": b.empresa, "p": b.producto_id}).first():
            raise HTTPException(404, "Ese ítem no existe en los maestros de compras de esa empresa")
        if b.costo is None:
            c.execute(text("DELETE FROM ddmrp.compras_costo WHERE empresa = :e AND producto_id = :p"), {"e": b.empresa, "p": b.producto_id})
        else:
            c.execute(text("""INSERT INTO ddmrp.compras_costo (empresa, producto_id, costo, usuario, actualizado) VALUES (:e, :p, :c, :u, now())
                              ON CONFLICT (empresa, producto_id) DO UPDATE SET costo = EXCLUDED.costo, usuario = EXCLUDED.usuario, actualizado = now()"""),
                      {"e": b.empresa, "p": b.producto_id, "c": b.costo, "u": usuario_de(user)})
    evento("compras", usuario_de(user), f"Costo de {b.empresa}/{b.producto_id}: " + ("restablecido a la cotización" if b.costo is None else f"{b.costo:g}"),
           {"empresa": b.empresa, "producto_id": b.producto_id, "costo": b.costo})
    return {"ok": True}


@router.post("/recalcular")
def recalcular(empresa: str | None = None, user=Depends(requiere("gestionar_compras"))):
    """Recalcula las necesidades de compra SIN correr el motor completo: inventario fresco y OC abiertas del CEDI + buffer del CEDI. No toca las tiendas ni los despachos;
    las cantidades editadas se conservan."""
    try:
        return recalcular_compras("manual", usuario_de(user), empresa if empresa in ("05", "21") else None)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    finally:
        _CACHE_NEC.clear()


@router.get("/necesidades/excel")
def necesidades_excel(empresa: str | None = None, proveedores: str | None = None, categorias: str | None = None, labs: str | None = None, zonas: str | None = None,
                      q: str | None = None, todos: bool = False, user=Depends(usuario_actual)):
    """Excel de las necesidades (lo filtrado): resumen por proveedor, detalle, ítems sin proveedor y, como en la Auditoría, la hoja «Cálculo CEDI» con TODO el cálculo
    como fórmulas vivas de Excel (ventas de los últimos meses → ADU → zonas → necesidad del buffer → cantidad a pedir → valor e IVA) y la hoja de parámetros."""
    r = _necesidades(user, empresa, proveedores, categorias, labs, zonas, q, 20000, todos=todos)
    wb = excel.libro()
    excel.hoja(wb, "Por proveedor", [
        {"t": "NIT", "k": "proveedor_id", "w": 13}, {"t": "Proveedor", "k": "proveedor_nombre", "w": 36}, {"t": "Empresa", "k": "empresa", "w": 9}, {"t": "Sucursal", "k": "sucursal", "w": 9},
        {"t": "Ítems", "k": "items", "f": "int", "w": 8}, {"t": "Unidades", "k": "unidades", "f": "int", "w": 11}, {"t": "Valor sin IVA", "k": "valor", "f": "cop", "w": 15},
        {"t": "IVA estimado", "k": "iva", "f": "cop", "w": 14}, {"t": "Total", "k": "total", "f": "cop", "w": 15}, {"t": "Cond. de pago", "k": "cond_pago", "w": 10}, {"t": "Lead time (d)", "k": "leadtime", "f": "int", "w": 10}, {"t": "Frecuencia de compra (d)", "k": "frecuencia", "f": "int", "w": 11}, {"t": "Pedido mínimo", "k": "pedido_minimo", "f": "cop", "w": 14},
        {"t": "Ítems sin cotización", "k": "sin_costo", "f": "int", "w": 12}, {"t": "Poca historia", "k": "poca_historia", "f": "int", "w": 11},
        {"t": "Redondeo", "k": "redondeo", "w": 10}, {"t": "Estado", "k": "estado", "w": 30}], r["proveedores"], fijar=2)
    excel.hoja(wb, "Detalle", [
        {"t": "Producto (SKU)", "k": "producto_id", "w": 12}, {"t": "Descripción", "k": "descripcion", "w": 40}, {"t": "Empresa", "k": "empresa", "w": 9},
        {"t": "NIT", "k": "proveedor_id", "w": 13}, {"t": "Proveedor", "k": "proveedor_nombre", "w": 32}, {"t": "Categoría", "k": "categoria", "w": 24}, {"t": "Laboratorio", "k": "lab_nombre", "w": 20},
        {"t": "Zona", "k": "zona", "w": 11, "zona": True}, {"t": "ADU (u/mes)", "k": "adu", "f": "dec2", "w": 11}, {"t": "ADU CEDI", "k": "adu_cedi", "f": "dec2", "w": 10}, {"t": "ADU tiendas", "k": "adu_tiendas", "f": "dec2", "w": 11}, {"t": "Lead time (d)", "k": "lead_time", "f": "int", "w": 9},
        {"t": "Inventario CEDI", "k": "inventario", "f": "int", "w": 11}, {"t": "Inventario tiendas", "k": "inventario_tiendas", "f": "int", "w": 11}, {"t": "Tránsito", "k": "en_transito", "f": "int", "w": 10}, {"t": "Flujo neto", "k": "flujo_neto", "f": "int", "w": 11},
        {"t": "TOG aj.", "k": "tog_aj", "f": "int", "w": 10}, {"t": "Cobertura (días)", "k": "cobertura_dias", "f": "dec1", "w": 11},
        {"t": "Pide el buffer", "k": "qty_buffer", "f": "int", "w": 11}, {"t": "Unidad de pedido", "k": "unidad_pedido", "f": "dec2", "w": 10}, {"t": "MOQ (u.)", "k": "moq", "f": "dec2", "w": 9}, {"t": "A pedir", "k": "qty_pedir", "f": "int", "w": 10},
        {"t": "Calculada", "k": "qty_calculada", "f": "int", "w": 10}, {"t": "Editada por compras", "k": "qty_manual", "f": "int", "w": 11},
        {"t": "Costo", "k": "costo", "f": "dec2", "w": 12}, {"t": "Origen del costo", "k": "origen_costo", "w": 14}, {"t": "Costo vigente desde", "k": "costo_fecha", "w": 14},
        {"t": "Valor sin IVA", "k": "valor", "f": "cop", "w": 14}, {"t": "IVA % (est.)", "k": "iva_tasa", "f": "dec1", "w": 9}, {"t": "Total", "k": "total", "f": "cop", "w": 14}, {"t": "Alertas", "k": "alertas", "w": 34}], r["filas"], fijar=2)
    excel.hoja(wb, "Sin proveedor", [
        {"t": "Producto (SKU)", "k": "producto_id", "w": 12}, {"t": "Descripción", "k": "descripcion", "w": 40}, {"t": "Empresa", "k": "empresa", "w": 9}, {"t": "Categoría", "k": "categoria", "w": 24},
        {"t": "Laboratorio", "k": "lab_nombre", "w": 20}, {"t": "Zona", "k": "zona", "w": 11, "zona": True}, {"t": "ADU (u/mes)", "k": "adu", "f": "dec2", "w": 11}, {"t": "ADU CEDI", "k": "adu_cedi", "f": "dec2", "w": 10}, {"t": "ADU tiendas", "k": "adu_tiendas", "f": "dec2", "w": 11},
        {"t": "Flujo neto", "k": "flujo_neto", "f": "int", "w": 11}, {"t": "Pide el buffer", "k": "qty_buffer", "f": "int", "w": 11}], r["sin_proveedor"]["filas"], fijar=2)
    cfg = r["config"]; t = r["totales"]
    excel.hoja_texto(wb, "Filtros", [
        ("Reporte", "Necesidades de compra del CEDI"), ("Generado", datetime.now().strftime("%Y-%m-%d %H:%M")), ("Usuario", f"{user.get('nombre', '')} ({user.get('id', '')})"),
        ("Corrida del motor", f"{r['ejecucion']['fecha_calculo']} (ejecución {r['ejecucion']['id']})" if r["ejecucion"] else ""),
        ("Empresa", empresa or "ambas"), ("Proveedores", proveedores or ""), ("Categorías", categorias or ""), ("Laboratorios", labs or ""), ("Zonas", zonas or ""), ("Texto", q or ""),
        ("Pedido mínimo", "los proveedores bajo su mínimo NO se muestran" if cfg.get("pedido_minimo_bloquea", 0) >= 1 else "se muestran con alerta (no se bloquean)"),
        ("Poca historia", f"menos de {cfg.get('poca_historia_meses', 3):g} meses con venta (solo alerta)"),
        ("Ítems / unidades / valor / total", f"{t['items']} / {t['unidades']:,.0f} / ${t['valor']:,.0f} / ${t['total']:,.0f}"),
        ("Hoja «Cálculo CEDI»", "El cálculo completo como fórmulas de Excel (hasta 10.000 ítems, los más críticos): ventas por mes → ADU → zonas → necesidad → a pedir → valor e IVA. Mira «Cómo leerlo»."),
        ("Cantidades editadas", f"{t['editadas']} ítems: en «Detalle», «A pedir» es la cantidad que compras editó y «Calculada» la del sistema. En «Cálculo CEDI», A PEDIR es siempre el cálculo."),
        ("Nota", "Los ítems sin cotización quedan con valor vacío y no suman a los totales. El IVA es una tarifa estimada: Siesa lo calcula al crear la OC.")])
    if r["ejecucion"] and r["filas"]:
        _hoja_calculo(wb, r)
    return Response(excel.a_bytes(wb), media_type=excel.XLSX,
                    headers={"Content-Disposition": f'attachment; filename="necesidades_compra_{datetime.now():%Y%m%d_%H%M}.xlsx"'})


def _hoja_calculo(wb, r: dict, tope: int = 10000) -> None:
    """Agrega al libro la hoja de calculo en formulas (la misma de la Auditoria, para el CEDI) con las ventas de los ultimos meses de cada item."""
    filas = r["filas"][:tope]
    fc = r["ejecucion"]["fecha_calculo"]
    with pg.connect() as c:
        emp_hoja = r["filas"][0]["empresa"] if r["filas"] else "05"     # la hoja se arma con las reglas y los factores de la empresa de las filas
        prm = todas_param(c, emp_hoja)
        factores = [dict(x) for x in c.execute(text("SELECT tipo, descripcion, factor::float8 factor, desde::float8 desde, hasta::float8 hasta FROM ddmrp.factor_tramo WHERE empresa = :e ORDER BY tipo, desde"), {"e": emp_hoja}).mappings()]
        n = int(min(max(prm.get("meses_historia", 7), 2), 12))
        meses, y, m = [], fc.year, fc.month
        for _ in range(n):
            meses.append(f"{y:04d}{m:02d}"); m -= 1
            if m == 0: y, m = y - 1, 12
        meses.reverse()
        idx = {(f["empresa"], f["producto_id"]): f for f in filas}
        for f in filas:
            f["ventas"] = [0.0] * n; f["pronostico"] = 0.0
        e, p = [f["empresa"] for f in filas], [f["producto_id"] for f in filas]
        for em, pid, mes, cant in c.execute(text("""
            SELECT o.empresa, a.producto_id, a.mes, sum(a.cantidad)::float8
            FROM ddmrp.ventas_mensual a JOIN ddmrp.v_origen_cedi o ON o.empresa = a.empresa AND o.origen = a.bodega_id
            JOIN unnest(CAST(:e AS text[]), CAST(:p AS text[])) k(e, p) ON k.e = o.empresa AND k.p = a.producto_id
            WHERE a.mes = ANY(:m) GROUP BY 1, 2, 3"""), {"e": e, "p": p, "m": meses}):
            if (em, pid) in idx:
                idx[(em, pid)]["ventas"][meses.index(mes)] = cant
        for em, pid, pr in c.execute(text("""
            SELECT o.empresa, pn.producto_id, sum(pn.pronostico)::float8 FROM ddmrp.pronostico pn JOIN ddmrp.v_origen_cedi o ON o.empresa = pn.empresa AND o.origen = pn.bodega_id
            JOIN unnest(CAST(:e AS text[]), CAST(:p AS text[])) k(e, p) ON k.e = o.empresa AND k.p = pn.producto_id GROUP BY 1, 2"""), {"e": e, "p": p}):
            if (em, pid) in idx:
                idx[(em, pid)]["pronostico"] = pr
    for f in filas:   # lo que espera la hoja de calculo (las claves del motor): el CEDI no tiene cotas, promocion, vectorizacion ni reparto
        f.update(laboratorio=f.get("lab_nombre") or f.get("lab_cod"), cota_max=0.0, cota_min=0.0, promo=0, vectorizacion=0.0,
                 toy_aj=f["toy_aj"], necesidad=f["qty_buffer"], cantidad_sugerida=f["qty_buffer"], stock_cedi=None, estado=None, cantidad_aprobada=None)
    ejec = {"id": r["ejecucion"]["id"], "fecha": fc.isoformat()}
    construir(filas, meses, {k: prm.get(k, d) for k, _, d in PARAMS}, factores, ejec, truncado=len(r["filas"]) if len(r["filas"]) > len(filas) else 0,
              wb=wb, titulo_hoja="Cálculo CEDI", es_cedi=True, compras=True)
