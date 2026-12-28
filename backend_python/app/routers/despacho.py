from datetime import date
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from ..db import pg
from .. import reparto, bitacora
from ..plano_siesa import co_derivado, generar_xlsx, notas_por_defecto
from ..activos import solo_activos
from ..rec_despacho import liberar, rec_primero, registrar
from ..security import usuario_actual, filtro_sql_permisos, exigir, requiere, empresas_permitidas
from ..reglas_empresa import param
from ..sugerir import sincronizar_despacho as sincronizar_solicitudes

router = APIRouter(prefix="/despacho", tags=["despacho"])
ULTIMA = "ANY (SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado='ok' GROUP BY empresa)"   # la ultima corrida buena de CADA empresa (sus filas solo existen bajo su propia corrida)
# lo que NO se sugiere ni se envia: laboratorios sin envio (maestro) e items sin stock en el CEDI de su empresa
SIN_ENVIO = "NOT EXISTS (SELECT 1 FROM ddmrp.maestro_item mi_x JOIN ddmrp.laboratorio_sin_envio ls_x ON ls_x.empresa = mi_x.empresa AND ls_x.laboratorio = mi_x.categoria WHERE mi_x.empresa = s.empresa AND mi_x.producto_id = s.producto_id)"
CON_CEDI = "(s.stock_cedi IS NULL OR s.stock_cedi > 0)"
ACTIVO = solo_activos("s")   # items inactivos o bloqueados en Siesa no se sugieren ni se envian (regla solo_items_activos)


@router.get("/dias")
def dias(empresa: str | None = None, user=Depends(requiere("ver_despacho"))):
    """DIA de abastecimiento de cada tienda (maestro dias-bodega) y todas las bodegas, para armar la corrida. Con `empresa`, solo las de esa
    empresa (un mismo codigo de bodega puede existir en las dos)."""
    with pg.connect() as c:
        por_dia: dict[int, list[str]] = {}
        for dia, b in c.execute(text("SELECT dia, bodega_id FROM ddmrp.bodega_dia WHERE (CAST(:e AS text) IS NULL OR empresa = :e) ORDER BY dia, bodega_id"), {"e": empresa}).all():
            por_dia.setdefault(dia, []).append(b)
        todas = [r[0] for r in c.execute(text("SELECT bodega_id FROM ddmrp.abast_bitacora WHERE COALESCE(activa, 1) = 1 AND (CAST(:e AS text) IS NULL OR empresa = :e) ORDER BY bodega_id"), {"e": empresa}).all()]
        emp = {b: e for b, e in c.execute(text("SELECT bodega_id, empresa FROM ddmrp.abast_bitacora WHERE COALESCE(activa, 1) = 1 AND (CAST(:e AS text) IS NULL OR empresa = :e)"), {"e": empresa}).all()}
        por_clase: dict[str, list[str]] = {}
        for k, b in c.execute(text("SELECT clase, bodega_id FROM ddmrp.v_tienda_clase WHERE clase IS NOT NULL AND (CAST(:e AS text) IS NULL OR empresa = :e) ORDER BY clase, bodega_id"), {"e": empresa}).all():
            if b in emp:
                por_clase.setdefault(k, []).append(b)
        modo = reparto.modo_clase(c, empresa)
    return {"dias": [{"dia": k, "bodegas": v} for k, v in sorted(por_dia.items())], "bodegas": todas, "empresa_de": emp,
            "clases": [{"clase": k, "bodegas": v} for k, v in sorted(por_clase.items())], "modo_clase": modo}


@router.get("/matriz")
def matriz(empresa: str, bodega_id: str | None = None, bodegas: str | None = None, solo_pendientes: bool = True,
           estado: str | None = None, sin_necesidad: bool = False, solo_condenados: bool = False, user=Depends(requiere("ver_despacho"))):
    """empresa (05 o 21) es obligatoria: cada empresa tiene su CEDI y su matriz. bodegas = lista separada por comas (las tiendas
    elegidas para la corrida del dia). No se sugieren los items sin stock en el CEDI ni los laboratorios sin envio."""
    if empresa not in ("05", "21"):
        raise HTTPException(400, "Elige la empresa (05 o 21)")
    perm = empresas_permitidas(user["id"])
    if perm and empresa not in perm:
        raise HTTPException(403, f"Tu usuario no tiene asignada la empresa {empresa}")
    w, p = filtro_sql_permisos(user)
    # solo_condenados: unicamente las filas condenadas (NxP) que ademas traen vectorizacion > 0 (se contradicen: el motor las deja en 0)
    cant = "AND s.condenado AND s.vectorizacion > 0" if solo_condenados else ('' if sin_necesidad else 'AND (s.cantidad_sugerida > 0 OR s.cantidad_necesaria > 0)')
    f = f"s.ejecucion_id = {ULTIMA} AND s.empresa = :emp {cant} AND {w} AND {CON_CEDI} AND {SIN_ENVIO} AND {ACTIVO}"
    p["emp"] = empresa
    if bodega_id: f += " AND s.bodega_id=:b"; p["b"] = bodega_id
    if bodegas: f += " AND s.bodega_id = ANY(:bs)"; p["bs"] = [x.strip() for x in bodegas.split(",") if x.strip()]
    if estado is None:
        estado = "pendiente" if solo_pendientes else "todas"
    if estado.lower() in ("pendiente", "aprobada", "enviada"):
        f += f" AND s.estado='{estado.upper()}'"
    sql = f"""SELECT s.ejecucion_id, s.empresa, s.producto_id, mi.descripcion, mi.categoria, s.bodega_id, s.zona::text zona,
                     s.inventario, s.en_transito, s.flujo_neto, s.tor, s.toy_aj, s.tog_aj, s.adu::float8 adu, s.unidad_despacho,
                     s.vectorizacion, s.cantidad_sugerida::float8 cantidad_sugerida, s.cantidad_aprobada, s.estado::text estado, s.cantidad_necesaria::float8 cantidad_necesaria, s.stock_cedi::float8 stock_cedi,
                     ci.costo::float8 AS costo, s.regla_objetivo, tc.clase AS clase_tienda, s.condenado,
                     (SELECT max(current_date - r.fecha) FROM ddmrp.rit_alerta r WHERE r.empresa = s.empresa AND r.producto_id = s.producto_id AND r.bodega_id = s.bodega_id) AS rit_dias,
                     (SELECT string_agg(split_part(r.documento, '-', 2) || '-' || split_part(r.documento, '-', 3) || ' (' || (current_date - r.fecha) || ' d, ' || round(r.saldo) || ' u)', ', ') FROM ddmrp.rit_alerta r WHERE r.empresa = s.empresa AND r.producto_id = s.producto_id AND r.bodega_id = s.bodega_id) AS rit_detalle
              FROM ddmrp.sugerencias_envio s LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = s.empresa AND mi.producto_id = s.producto_id
                   LEFT JOIN ddmrp.v_tienda_clase tc ON tc.empresa = s.empresa AND tc.bodega_id = s.bodega_id
                   LEFT JOIN ddmrp.costo_item ci ON ci.empresa = s.empresa AND ci.producto_id = s.producto_id
              WHERE {f} ORDER BY s.bodega_id, s.pct_buffer"""
    # Lo que se reparte de cada item (suma de lo sugerido a todas las tiendas de la empresa) se calcula aparte y se cruza aqui: dentro del mismo SELECT, con
    # estadisticas viejas Postgres repetia esa agregacion de ~400 mil filas por cada fila de la matriz (consultas de 20 minutos y 504).
    # «CEDI después» = stock del CEDI - lo asignado a las tiendas QUE COMPITIERON por ese stock en el reparto (las del alcance: los DIAs elegidos, o todas) y que
    # reciben envio (sin laboratorios sin envio ni items inactivos: los mismos filtros de reparto.aplicar_a_ejecucion). Las tiendas de otros DIAs no compiten (quedan con
    # lo que pide su buffer, sin limite): restarlas dejaba el CEDI en negativo (stock 47, asignado a otros DIAs 137 -> -90) aunque el reparto de la corrida si cuadraba.
    with pg.connect() as c:
        dias = reparto.dias_alcance(c, empresa)
        clases = reparto.clases_alcance(c, empresa)
        sql_tot = (f"SELECT s.producto_id, SUM(s.cantidad_sugerida)::float8 FROM ddmrp.sugerencias_envio s WHERE s.ejecucion_id = {ULTIMA} AND s.empresa = :emp "
                   f"AND NOT s.condenado AND {SIN_ENVIO} AND {ACTIVO}"
                   + (" AND (s.empresa, s.bodega_id) IN (SELECT empresa, bodega_id FROM ddmrp.bodega_dia WHERE dia = ANY(CAST(:dias AS int[])))" if dias else "")
                   + (f" AND {reparto.FILTRO_CLASE}" if clases else "")
                   + " GROUP BY s.producto_id")
        c.execute(text("SET LOCAL statement_timeout = 50000"))        # menos que el timeout de nginx (60 s): falla con mensaje en vez de dejar consultas colgadas
        try:
            tot = dict(c.execute(text(sql_tot), {"emp": empresa, **({"dias": dias} if dias else {}), **({"cl": clases} if clases else {})}).all())
            filas = [dict(r) for r in c.execute(text(sql), p).mappings()]
        except DBAPIError as e:
            if "statement timeout" in str(e):
                raise HTTPException(503, "La matriz tardo demasiado en calcularse. Elige una tienda en 'Corrida' o avisa a sistemas (estadisticas de la base).")
            raise
        for f in filas:
            f["cedi_despues"] = None if f["stock_cedi"] is None else float(f["stock_cedi"]) - tot.get(f["producto_id"], 0.0)
        for f in filas:   # lo asignado ya viene repartido por el motor (cantidad_sugerida); necesario = lo que pedia el buffer
            f["cantidad_necesaria"] = float(f["cantidad_necesaria"] if f["cantidad_necesaria"] is not None else f["cantidad_sugerida"])
            f["limitado"] = f["cantidad_sugerida"] + 1e-9 < f["cantidad_necesaria"]
        return filas


@router.get("/condenados")
def condenados(empresa: str, bodegas: str | None = None, user=Depends(requiere("ver_despacho"))):
    """Referencias CONDENADAS (NxP) en una tienda que ademas traen vectorizacion > 0: el motor las deja en 0 y no se despachan. La matriz las avisa
    (y con solo_condenados=true las lista). Mismos filtros que la matriz: ultima corrida, permisos, items activos, laboratorios con envio, stock en el CEDI y, si se
    pasa `bodegas`, solo las tiendas de la corrida."""
    if empresa not in ("05", "21"):
        raise HTTPException(400, "Elige la empresa (05 o 21)")
    perm = empresas_permitidas(user["id"])
    if perm and empresa not in perm:
        raise HTTPException(403, f"Tu usuario no tiene asignada la empresa {empresa}")
    w, p = filtro_sql_permisos(user)
    p["emp"] = empresa
    f = f"s.ejecucion_id = {ULTIMA} AND s.empresa = :emp AND s.estado = 'PENDIENTE' AND s.condenado AND s.vectorizacion > 0 AND {w} AND {CON_CEDI} AND {SIN_ENVIO} AND {ACTIVO}"
    if bodegas:
        f += " AND s.bodega_id = ANY(:bs)"; p["bs"] = [x.strip() for x in bodegas.split(",") if x.strip()]
    with pg.connect() as c:
        filas = c.execute(text(f"SELECT s.bodega_id, s.producto_id FROM ddmrp.sugerencias_envio s WHERE {f} ORDER BY s.bodega_id, s.producto_id"), p).all()
    return {"n": len(filas), "tiendas": len({b for b, _ in filas}), "ejemplos": [{"bodega_id": b, "producto_id": i} for b, i in filas[:5]]}


@router.get("/cedi")
def cedi(empresa: str | None = None, user=Depends(requiere("ver_despacho"))):
    """Estado del inventario del CEDI y la regla de reparto (de la empresa indicada; sin ella, la de Funat), para mostrarlo en la matriz."""
    empresa = empresa if empresa in ("05", "21") else "05"
    from ..config import settings
    with pg.connect() as c:
        n, con, corte = c.execute(text("SELECT count(*), count(*) FILTER (WHERE disponible > 0), max(fecha_corte) FROM ddmrp.inventario_cedi")).first()
        por_empresa = [dict(r) for r in c.execute(text("SELECT empresa, count(*) AS productos, count(*) FILTER (WHERE disponible > 0) AS con_stock, max(fecha_corte) AS corte FROM ddmrp.inventario_cedi GROUP BY empresa ORDER BY empresa")).mappings()]
        regla = reparto.regla_actual(c, empresa)
        ult = c.execute(text(f"SELECT count(*) FILTER (WHERE cantidad_necesaria > cantidad_sugerida) FROM ddmrp.sugerencias_envio WHERE ejecucion_id = {ULTIMA} AND empresa = :e"), {"e": empresa}).scalar()
        res = c.execute(text("SELECT count(*) FROM ddmrp.reserva_cedi WHERE porcentaje > 0 AND empresa = :e"), {"e": empresa}).scalar()
        minimo = float(param(c, "valor_minimo_envio", empresa, 0) or 0)
        con_costos = c.execute(text("SELECT count(*) FROM ddmrp.costo_item")).scalar()
        dias_reparto = reparto.dias_alcance(c, empresa)
        clases_reparto = reparto.clases_alcance(c, empresa)
        sin_minimo = [r[0] for r in c.execute(text("SELECT bodega_id FROM ddmrp.abast_bitacora WHERE empresa = :e AND COALESCE(sin_minimo, 0) = 1 ORDER BY bodega_id"), {"e": empresa}).all()]
    return {"minimo_envio": minimo, "sin_minimo": sin_minimo, "con_costos": con_costos, "dias_reparto": dias_reparto, "clases_reparto": clases_reparto, "bodega": settings.siesa_cedi_bodega, "por_empresa": por_empresa, "productos": n, "con_stock": con, "corte": corte, "regla": regla,
            "regla_nombre": reparto.REGLAS.get(regla, "?"), "items_con_reserva": res, "limitadas": ult, "activo": regla != 0 and n > 0}

class FilaPedido(BaseModel):
    b: str            # bodega
    p: str            # producto
    q: float          # cantidad a enviar tal como se ve en pantalla (incluye lo editado a mano)


class ExcelPedido(BaseModel):
    empresa: str
    filas: list[FilaPedido] = Field(min_length=1, max_length=50000)


@router.post("/excel-pedido")
def excel_pedido(req: ExcelPedido, user=Depends(requiere("ver_despacho"))):
    """Excel de lo que se ve en la matriz: tienda, referencia, descripcion, cantidad, COSTO UNITARIO y COSTO TOTAL (costo promedio), con totales y un resumen por tienda.
    No es el plano de Siesa (ese no cambia): es para revisar o compartir el pedido. Solo salen filas de la ultima corrida a las que el usuario tiene acceso."""
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    if req.empresa not in ("05", "21"):
        raise HTTPException(400, "Elige la empresa (05 o 21)")
    perm = empresas_permitidas(user["id"])
    if perm and req.empresa not in perm:
        raise HTTPException(403, f"Tu usuario no tiene asignada la empresa {req.empresa}")
    w, p = filtro_sql_permisos(user, "s.bodega_id", "mi.categoria")
    cant = {(f.b, f.p): f.q for f in req.filas}
    llaves = list(cant)
    p.update(emp=req.empresa, k_b=[k[0] for k in llaves], k_p=[k[1] for k in llaves])
    with pg.connect() as c:
        datos = c.execute(text(f"""SELECT s.bodega_id, s.producto_id, mi.descripcion, mi.categoria AS laboratorio, ci.costo::float8 AS costo
                                   FROM ddmrp.sugerencias_envio s LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = s.empresa AND mi.producto_id = s.producto_id
                                        LEFT JOIN ddmrp.costo_item ci ON ci.empresa = s.empresa AND ci.producto_id = s.producto_id
                                   WHERE s.ejecucion_id = {ULTIMA} AND s.empresa = :emp AND {w}
                                     AND (s.bodega_id, s.producto_id) IN (SELECT k.b, k.p FROM unnest(CAST(:k_b AS text[]), CAST(:k_p AS text[])) k(b, p))
                                   ORDER BY s.bodega_id, s.producto_id"""), p).all()
    if not datos:
        raise HTTPException(404, "Ninguna de esas filas está en la última corrida del motor (¿cambió la corrida?). Recarga la matriz.")
    wb = Workbook(); ws = wb.active; ws.title = "Pedido"
    enc = ["CodBodega", "Referencia", "Desc. item", "Laboratorio", "Total", "Costo unitario", "Costo total"]
    ws.append(enc)
    for i, (b, pid, desc, lab, costo) in enumerate(datos, start=2):
        ws.append([b, pid, desc, lab, cant[(b, pid)], costo, f"=IF(F{i}=\"\",\"\",E{i}*F{i})"])
    n = len(datos) + 1
    ws.append(["TOTAL", None, None, None, f"=SUM(E2:E{n})", None, f"=SUM(G2:G{n})"])
    ws.append([]); ws.append(["Costo unitario = costo promedio del maestro de costos. Las filas sin costo quedan vacías y no suman al costo total."])
    azul = PatternFill("solid", fgColor="1F4E78")
    for c_ in ws[1]:
        c_.font = Font(bold=True, color="FFFFFF"); c_.fill = azul; c_.alignment = Alignment(horizontal="center")
    for c_ in ws[n + 1]:
        c_.font = Font(bold=True)
    for r in range(2, n + 2):
        ws.cell(r, 5).number_format = "#,##0"; ws.cell(r, 6).number_format = '"$"#,##0.00'; ws.cell(r, 7).number_format = '"$"#,##0'
    for col, ancho in zip("ABCDEFG", (11, 12, 44, 16, 10, 16, 16)):
        ws.column_dimensions[col].width = ancho
    ws.freeze_panes = "A2"; ws.auto_filter.ref = f"A1:G{n}"
    rs = wb.create_sheet("Resumen por tienda")
    rs.append(["CodBodega", "Referencias", "Unidades", "Costo total"])
    tiendas = sorted({d[0] for d in datos})
    for i, b in enumerate(tiendas, start=2):
        rs.append([b, f"=COUNTIF(Pedido!A$2:A${n},A{i})", f"=SUMIF(Pedido!A$2:A${n},A{i},Pedido!E$2:E${n})", f"=SUMIF(Pedido!A$2:A${n},A{i},Pedido!G$2:G${n})"])
    m = len(tiendas) + 1
    rs.append(["TOTAL", f"=SUM(B2:B{m})", f"=SUM(C2:C{m})", f"=SUM(D2:D{m})"])
    for c_ in rs[1]:
        c_.font = Font(bold=True, color="FFFFFF"); c_.fill = azul; c_.alignment = Alignment(horizontal="center")
    for c_ in rs[m + 1]:
        c_.font = Font(bold=True)
    for r in range(2, m + 2):
        rs.cell(r, 3).number_format = "#,##0"; rs.cell(r, 4).number_format = '"$"#,##0'
    for i, ancho in enumerate((12, 13, 12, 16), start=1):
        rs.column_dimensions[get_column_letter(i)].width = ancho
    out = BytesIO(); wb.save(out)
    sin_costo = sum(1 for d in datos if d[4] is None)
    bitacora.evento("excel_pedido", bitacora.usuario_de(user), f"Excel del pedido (matriz de despacho, empresa {req.empresa}): {len(datos)} filas, {len(tiendas)} tiendas",
                    {"filas": len(datos), "tiendas": len(tiendas), "sin_costo": sin_costo})
    h = {"Content-Disposition": f'attachment; filename="Pedido_matriz_{date.today():%Y%m%d}.xlsx"', "X-Filas": str(len(datos)), "X-Sin-Costo": str(sin_costo)}
    return Response(out.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers=h)



class Aprobacion(BaseModel):
    ejecucion_id: int
    producto_id: str
    bodega_id: str
    empresa: str | None = None           # una misma tienda puede existir en las dos empresas: el front la manda siempre
    cantidad_aprobada: float
    aprobar: bool = True


@router.post("/aprobar")
def aprobar(items: list[Aprobacion], user=Depends(requiere("aprobar_despacho"))):
    with pg.begin() as c:
        for it in items:
            cat = c.execute(text("SELECT categoria FROM ddmrp.maestro_item WHERE producto_id=:p AND (CAST(:em AS text) IS NULL OR empresa = :em) LIMIT 1"),
                            {"p": it.producto_id, "em": it.empresa}).scalar()
            exigir(user, it.bodega_id, cat, "aprobacion" if it.aprobar else "edicion")
            c.execute(text("""UPDATE ddmrp.sugerencias_envio SET cantidad_aprobada=:q,
                              estado = CASE WHEN :ap THEN 'APROBADA'::ddmrp.estado_sugerencia ELSE estado END,
                              aprobado_por=:u, aprobado_en=now()
                              WHERE ejecucion_id=:e AND producto_id=:p AND bodega_id=:b AND (CAST(:em AS text) IS NULL OR empresa = :em)"""),
                      {"q": it.cantidad_aprobada, "ap": it.aprobar, "u": user["nombre"],
                       "e": it.ejecucion_id, "p": it.producto_id, "b": it.bodega_id, "em": it.empresa})
    bitacora.evento("aprobacion", bitacora.usuario_de(user),
                    f"{'Aprobó' if items and items[0].aprobar else 'Guardó cantidades de'} {len(items)} filas", {"filas": len(items), "ejecucion_id": items[0].ejecucion_id if items else None})
    return {"ok": True, "n": len(items)}


class Clave(BaseModel):
    ejecucion_id: int
    producto_id: str
    bodega_id: str
    empresa: str | None = None


@router.post("/desaprobar")
def desaprobar(items: list[Clave], user=Depends(requiere("aprobar_despacho"))):
    """Vuelta atras: las APROBADAS vuelven a PENDIENTE (y pierden la cantidad aprobada). Las ya ENVIADAS no se tocan."""
    n = 0
    with pg.begin() as c:
        for it in items:
            cat = c.execute(text("SELECT categoria FROM ddmrp.maestro_item WHERE producto_id=:p AND (CAST(:em AS text) IS NULL OR empresa = :em) LIMIT 1"), {"p": it.producto_id, "em": it.empresa}).scalar()
            exigir(user, it.bodega_id, cat, "aprobacion")
            n += c.execute(text("""UPDATE ddmrp.sugerencias_envio SET estado='PENDIENTE'::ddmrp.estado_sugerencia, cantidad_aprobada=NULL,
                                   aprobado_por=:u, aprobado_en=now()
                                   WHERE ejecucion_id=:e AND producto_id=:p AND bodega_id=:b AND estado='APROBADA'
                                     AND (CAST(:em AS text) IS NULL OR empresa = :em)"""),
                           {"u": user["nombre"], "e": it.ejecucion_id, "p": it.producto_id, "b": it.bodega_id, "em": it.empresa}).rowcount
    bitacora.evento("aprobacion", bitacora.usuario_de(user), f"Devolvió a pendiente {n} filas", {"devueltas": n, "omitidas": len(items) - n})
    return {"ok": True, "devueltas": n, "omitidas": len(items) - n}


@router.post("/reabrir")
def reabrir(items: list[Clave], user=Depends(requiere("aprobar_despacho"))):
    """Vuelta atras de ENVIADA a APROBADA (se marcó enviada por error, o el envío a Siesa falló). NO se reabre una fila que ya está en un envío vivo a Siesa
    (en el BPM, en revisión, creada, incierta...): se duplicaría el documento. Si el envío quedó en error o rechazado, se CANCELA (ya no se puede reintentar) para que
    el nuevo envío no choque con él. La vectorización consumida al marcar enviada (regla vectorizacion_un_solo_uso) NO se restituye."""
    n, bloqueadas, cancelados = 0, [], set()
    with pg.begin() as c:
        for it in items:
            cat = c.execute(text("SELECT categoria FROM ddmrp.maestro_item WHERE producto_id=:p AND (CAST(:em AS text) IS NULL OR empresa = :em) LIMIT 1"), {"p": it.producto_id, "em": it.empresa}).scalar()
            exigir(user, it.bodega_id, cat, "aprobacion")
            envios = c.execute(text("""SELECT e.id, e.referencia, e.estado FROM ddmrp.despacho_envio e JOIN ddmrp.despacho_envio_linea l ON l.envio_id = e.id
                                       WHERE e.ejecucion_id = :e AND l.bodega_id = :b AND l.producto_id = :p AND (CAST(:em AS text) IS NULL OR e.empresa = :em)"""),
                               {"e": it.ejecucion_id, "b": it.bodega_id, "p": it.producto_id, "em": it.empresa}).all()
            vivos = [x for x in envios if x[2] not in ("error", "rechazada", "cancelado")]
            if vivos:
                bloqueadas.append({"bodega_id": it.bodega_id, "producto_id": it.producto_id, "referencia": vivos[0][1], "estado": vivos[0][2]})
                continue
            k = c.execute(text("""UPDATE ddmrp.sugerencias_envio SET estado='APROBADA'::ddmrp.estado_sugerencia
                                  WHERE ejecucion_id=:e AND producto_id=:p AND bodega_id=:b AND estado='ENVIADA'
                                    AND (CAST(:em AS text) IS NULL OR empresa = :em)"""),
                          {"e": it.ejecucion_id, "p": it.producto_id, "b": it.bodega_id, "em": it.empresa}).rowcount
            n += k
            if k:
                liberar(c, it.ejecucion_id, it.bodega_id, it.producto_id, it.empresa)      # el REC que esa fila habia apartado vuelve a estar disponible
                cancelados.update(x[0] for x in envios if x[2] in ("error", "rechazada"))
        for e_id, emp_x in c.execute(text("SELECT DISTINCT id, empresa FROM ddmrp.ejecucion_motor WHERE id = ANY(:i)"), {"i": sorted({x.ejecucion_id for x in items})}).all():
            sincronizar_solicitudes(c, emp_x, e_id)      # una fila reabierta devuelve a «aprobada» la solicitud que ya habia salido
        for i in cancelados:
            c.execute(text("UPDATE ddmrp.despacho_envio SET estado='cancelado', mensaje = COALESCE(mensaje, '') || ' · Cancelado: las filas se devolvieron a aprobadas', estado_bpm_fecha = now() WHERE id = :i"), {"i": i})
    bitacora.evento("aprobacion", bitacora.usuario_de(user), f"Devolvió de enviadas a aprobadas {n} filas", {"devueltas": n, "bloqueadas": len(bloqueadas), "envios_cancelados": sorted(cancelados)})
    return {"ok": True, "devueltas": n, "omitidas": len(items) - n - len(bloqueadas), "bloqueadas": bloqueadas, "envios_cancelados": len(cancelados)}


def tiendas_bajo_minimo(c, eid: int, bodegas: list[str] | None = None, empresa: str | None = None) -> tuple[dict[str, float], float, bool]:
    """Tiendas cuyo despacho APROBADO vale menos que el minimo (regla valor_minimo_envio), a costo promedio. Las tiendas con sin_minimo = 1 en la bitacora quedan exentas.
    Devuelve ({tienda: valor}, minimo, hay_costos). Sin costos cargados o con minimo 0 la regla no se aplica."""
    minimo = float(param(c, "valor_minimo_envio", empresa, 0) or 0)   # el minimo es una regla de cada empresa
    hay = bool(c.execute(text("SELECT EXISTS (SELECT 1 FROM ddmrp.costo_item)")).scalar())
    if minimo <= 0 or not hay:
        return {}, minimo, hay
    rows = c.execute(text("""SELECT s.bodega_id, COALESCE(SUM(COALESCE(s.cantidad_aprobada, s.cantidad_sugerida) * COALESCE(ci.costo, 0)), 0)::float8
                             FROM ddmrp.sugerencias_envio s LEFT JOIN ddmrp.costo_item ci ON ci.empresa = s.empresa AND ci.producto_id = s.producto_id
                             LEFT JOIN ddmrp.abast_bitacora bi ON bi.empresa = s.empresa AND bi.bodega_id = s.bodega_id
                             WHERE s.ejecucion_id = :e AND s.estado = 'APROBADA' AND COALESCE(s.cantidad_aprobada, s.cantidad_sugerida) >= 0.5
                               AND COALESCE(bi.sin_minimo, 0) = 0     -- tiendas marcadas «sin mínimo» en la bitácora (Maestros): se despachan aunque no lleguen al valor mínimo
                               AND (CAST(:bs AS text[]) IS NULL OR s.bodega_id = ANY(CAST(:bs AS text[]))) AND (CAST(:em AS text) IS NULL OR s.empresa = :em)
                             GROUP BY s.bodega_id"""), {"e": eid, "bs": bodegas or None, "em": empresa}).all()
    return {b: v for b, v in rows if v < minimo}, minimo, True


def consumir_vectorizacion(c, eid, empresa, bodegas):
    """Regla 'vectorizacion_un_solo_uso' = 1: la vectorización se pone en 0 en el maestro al marcar la fila como ENVIADA,
    para que no se vuelva a sumar en la siguiente corrida. Con 0 (por defecto) la vectorización se sigue sumando mientras exista en el maestro."""
    if not (param(c, "vectorizacion_un_solo_uso", empresa, 0) or 0) >= 1 or not bodegas:
        return 0
    return c.execute(text("""UPDATE ddmrp.abast_vectorizacion v SET vectorizacion = 0
                             FROM ddmrp.sugerencias_envio s
                             WHERE s.ejecucion_id = :e AND s.estado = 'APROBADA' AND s.empresa = :emp AND s.bodega_id = ANY(:b)
                               AND COALESCE(s.cantidad_aprobada, s.cantidad_sugerida) >= 0.5
                               AND v.empresa = s.empresa AND v.bodega_id = s.bodega_id AND v.producto_id = s.producto_id AND v.vectorizacion <> 0"""),
                     {"e": eid, "emp": empresa, "b": list(bodegas)}).rowcount


class MarcarReq(BaseModel):
    ejecucion_id: int | None = None
    bodegas: list[str] | None = None     # solo estas tiendas; None = todas las que tengan aprobadas
    empresa: str                         # 05 o 21


@router.post("/marcar-enviadas")
def marcar_enviadas(req: MarcarReq, user=Depends(requiere("aprobar_despacho", "descargar_planos"))):
    """APROBADAS -> ENVIADAS sin bajar el plano (p.ej. el plano ya se subio a Siesa). Una tienda cuyo despacho vale menos que el
    minimo no se deja enviar: queda aprobada y se informa."""
    with pg.begin() as c:
        if req.empresa not in ("05", "21"):
            raise HTTPException(400, "Elige la empresa (05 o 21)")
        eid = req.ejecucion_id or c.execute(text("SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado='ok' AND empresa = :emp"), {"emp": req.empresa}).scalar()
        tiendas = [r[0] for r in c.execute(text("""SELECT DISTINCT bodega_id FROM ddmrp.sugerencias_envio WHERE ejecucion_id = :e AND estado = 'APROBADA' AND empresa = :emp
                                                   AND (CAST(:bs AS text[]) IS NULL OR bodega_id = ANY(CAST(:bs AS text[])))"""),
                                      {"e": eid, "bs": req.bodegas or None, "emp": req.empresa}).all()]
        if not tiendas:
            raise HTTPException(404, "No hay sugerencias aprobadas para marcar como enviadas")
        for b in tiendas:
            exigir(user, b, None, "aprobacion")
        bajo, minimo, _ = tiendas_bajo_minimo(c, eid, req.bodegas, req.empresa)
        ok = [b for b in tiendas if b not in bajo]
        consumir_vectorizacion(c, eid, req.empresa, ok)
        if ok:   # el plano ya salio por fuera: se anota cuanto REC lleva, como lo habria partido el plano
            lin = c.execute(text(f"""SELECT s.bodega_id, s.producto_id, COALESCE(s.cantidad_aprobada, s.cantidad_sugerida) AS q, NULL AS co FROM ddmrp.sugerencias_envio s
                                      WHERE s.ejecucion_id = :e AND s.estado = 'APROBADA' AND s.empresa = :emp AND s.bodega_id = ANY(:b)
                                        AND COALESCE(s.cantidad_aprobada, s.cantidad_sugerida) >= 0.5 AND {CON_CEDI} AND {SIN_ENVIO} AND {ACTIVO}"""), {"e": eid, "b": ok, "emp": req.empresa}).all()
            nuevas, usados = rec_primero(c, req.empresa, lin)
            registrar(c, req.empresa, eid, nuevas, usados)
        n = c.execute(text("""UPDATE ddmrp.sugerencias_envio SET estado = 'ENVIADA'::ddmrp.estado_sugerencia
                              WHERE ejecucion_id = :e AND estado = 'APROBADA' AND bodega_id = ANY(:b) AND empresa = :emp"""), {"e": eid, "b": ok, "emp": req.empresa}).rowcount if ok else 0
        if n:
            sincronizar_solicitudes(c, req.empresa, eid)      # lo que vino de «Sugerir abastecimiento» queda despachado (sale una sola vez)
    bitacora.evento("aprobacion", bitacora.usuario_de(user), f"Marcó como enviadas {n} filas de {len(ok)} tiendas" + (f"; {len(bajo)} tiendas bajo el mínimo no se enviaron" if bajo else ""),
                    {"enviadas": n, "tiendas": len(ok), "bajo_minimo": len(bajo), "ejecucion_id": eid})
    return {"ok": True, "enviadas": n, "tiendas": len(ok), "minimo": minimo,
            "bloqueadas": [{"bodega_id": b, "valor": round(v)} for b, v in sorted(bajo.items())]}


class PlanoReq(BaseModel):
    ejecucion_id: int | None = None      # por defecto, la ultima ejecucion ok
    fecha: date | None = None            # fecha del documento (por defecto hoy)
    consec_inicial: int = 1              # consecutivo del primer documento
    notas: str | None = None             # por defecto "ABASTECIMIENTO DEL <dia> DE <MES>"
    marcar_enviadas: bool = False        # True: las filas exportadas pasan a estado ENVIADA
    bodegas: list[str] | None = None     # solo estas tiendas (las elegidas para la corrida); None = todas las aprobadas
    dia: int | None = None               # DIA de abastecimiento: se agrega a la nota por defecto
    empresa: str                         # 05 o 21: el plano es de una sola empresa


@router.post("/exportar-plano")
def exportar_plano(req: PlanoReq, user=Depends(requiere("descargar_planos"))):
    """FASE 2: archivo plano para Siesa con las sugerencias APROBADAS (una requisicion RIT por bodega)."""
    with pg.begin() as c:
        if req.empresa not in ("05", "21"):
            raise HTTPException(400, "Elige la empresa (05 o 21)")
        eid = req.ejecucion_id or c.execute(text("SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado='ok' AND empresa = :emp"), {"emp": req.empresa}).scalar()
        rows = c.execute(text(f"""SELECT s.bodega_id, s.producto_id, COALESCE(s.cantidad_aprobada, s.cantidad_sugerida) AS q,
                                        co.id_co
                                 FROM ddmrp.sugerencias_envio s
                                 LEFT JOIN ddmrp.abast_bitacora co ON co.bodega_id = s.bodega_id AND co.empresa = s.empresa
                                 WHERE s.ejecucion_id = :e AND s.estado = 'APROBADA' AND s.empresa = :emp
                                   AND COALESCE(s.cantidad_aprobada, s.cantidad_sugerida) >= 0.5 AND {CON_CEDI} AND {SIN_ENVIO} AND {ACTIVO}
                                   AND (CAST(:bs AS text[]) IS NULL OR s.bodega_id = ANY(CAST(:bs AS text[])))"""),
                         {"e": eid, "bs": req.bodegas or None, "emp": req.empresa}).all()
        if not rows:
            raise HTTPException(404, "No hay sugerencias aprobadas para exportar")
        bajo, minimo, _ = tiendas_bajo_minimo(c, eid, req.bodegas, req.empresa)
        if bajo:   # no se dejan enviar: quedan aprobadas y no entran al plano
            rows = [r for r in rows if r[0] not in bajo]
            if not rows:
                raise HTTPException(409, f"Ninguna tienda llega al valor mínimo de envío (${minimo:,.0f}): " +
                                    ", ".join(f"{b} ${v:,.0f}" for b, v in sorted(bajo.items())[:8]))
        for b in sorted({r[0] for r in rows}):
            exigir(user, b, None, "aprobacion")
        rows, rec_usados = rec_primero(c, req.empresa, rows)      # regla despacho_rec_primero: el REC con stock sale antes que el original
        if req.marcar_enviadas:
            registrar(c, req.empresa, eid, rows, rec_usados)      # lo que sale del REC se descuenta de su stock hasta el siguiente corte de inventario
        derivados = sorted({r[0] for r in rows if not r[3]})
        lineas = [(r[0], r[3] or co_derivado(r[0]), r[1], float(r[2])) for r in rows]
        fecha = req.fecha or date.today()
        from .despacho_siesa import solicitante_de   # import tardio: despacho_siesa importa este modulo
        data = generar_xlsx(lineas, fecha=fecha, consec_inicial=req.consec_inicial,
                            notas=req.notas or notas_por_defecto(fecha, req.dia), solicitante=solicitante_de(user['id'], req.empresa))
        if req.marcar_enviadas:
            consumir_vectorizacion(c, eid, req.empresa, sorted({r[0] for r in rows}))
            c.execute(text("""UPDATE ddmrp.sugerencias_envio SET estado = 'ENVIADA'::ddmrp.estado_sugerencia
                              WHERE ejecucion_id = :e AND estado = 'APROBADA'
                                AND COALESCE(cantidad_aprobada, cantidad_sugerida) >= 0.5 AND bodega_id = ANY(:b)
                                AND empresa = :emp"""),
                      {"e": eid, "b": sorted({r[0] for r in rows}), "emp": req.empresa})
            sincronizar_solicitudes(c, req.empresa, eid)      # lo que vino de «Sugerir abastecimiento» queda despachado (sale una sola vez)
    bitacora.evento("plano", bitacora.usuario_de(user),
                    f"Plano del {fecha:%Y-%m-%d}: {len(lineas)} líneas, {len({r[0] for r in rows})} tiendas" + (", marcadas como enviadas" if req.marcar_enviadas else "") + (f", {len(rec_usados)} items REC primero" if rec_usados else ""),
                    {"ejecucion_id": eid, "lineas": len(lineas), "tiendas": len({r[0] for r in rows}), "consec_inicial": req.consec_inicial,
                     "marcar_enviadas": req.marcar_enviadas, "dia": req.dia})
    headers = {"Content-Disposition": f'attachment; filename="Abastecimiento_{fecha:%Y%m%d}.xlsx"'}
    if bajo:
        headers["X-Bodegas-Bajo-Minimo"] = ",".join(f"{b}:{round(v)}" for b, v in sorted(bajo.items()))
    if derivados:  # bodegas sin centro de operacion cargado: se uso la regla observada en el ejemplo
        headers["X-Bodegas-CO-Derivado"] = ",".join(derivados)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers=headers)


@router.post("/enviar-siesa")
def enviar_siesa(user=Depends(requiere("descargar_planos"))):
    """FASE 3: envio directo por web service de Siesa."""
    raise HTTPException(501, "Pendiente: integracion web service Siesa")
