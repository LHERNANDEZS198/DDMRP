"""Excel de SIRI: el consolidado de una corrida y la matriz de sobre stock por tienda de origen (ZIP)."""
import io, zipfile
from collections import defaultdict
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

AZUL = PatternFill("solid", fgColor="1F4E79")
GRIS = PatternFill("solid", fgColor="D9E1F2")
BLANCO = Font(bold=True, color="FFFFFF")
NEGRITA = Font(bold=True)
PESOS = '"$"#,##0'
ENTERO = "#,##0"
DEC = "#,##0.0"
A_TIENDAS = ("TIENDA_TIENDA", "CONSOLIDADO", "PRORRATEO")
TIPO_TXT = {"TIENDA_TIENDA": "Tienda a tienda", "CONSOLIDADO": "Consolidado en ruta abierta", "PRORRATEO": "Prorrateo (descontinuados)",
            "CEDI": "Retorno al CEDI", "SIN_DESTINO": "Sin destino"}
MOTIVO_TXT = {"PROMOCION": "Promoción blindada", "NUEVO_GRACIA": "Producto nuevo (periodo de gracia)"}

KPI_TXT = [
    ("unidades_brutas_sobrestock", "Unidades en exceso sobre el TOG", ENTERO), ("costo_bruto_sobrestock_cop", "Costo del exceso bruto", PESOS),
    ("unidades_retenidas_origen", "Unidades retenidas en origen (colchón)", ENTERO), ("costo_retenido_origen_cop", "Costo retenido en origen", PESOS),
    ("unidades_protegidas_promocion", "Unidades blindadas por promoción", ENTERO), ("costo_protegido_promocion_cop", "Costo blindado por promoción", PESOS),
    ("unidades_protegidas_nuevos_gracia", "Unidades en periodo de gracia", ENTERO), ("costo_protegido_nuevos_gracia_cop", "Costo en periodo de gracia", PESOS),
    ("total_unidades_gestionadas", "Unidades gestionadas (extraíbles)", ENTERO), ("total_costo_gestionado_cop", "Costo gestionado", PESOS),
    ("unidades_redistribuidas_tiendas", "Unidades redistribuidas a tiendas", ENTERO), ("costo_redistribuido_tiendas_cop", "Costo redistribuido a tiendas", PESOS),
    ("pct_recuperacion_tiendas", "% recuperado en tiendas", '0.0" %"'),
    ("unidades_prorrateo_descontinuados", "Unidades en prorrateo (descontinuados)", ENTERO), ("costo_prorrateo_descontinuados_cop", "Costo en prorrateo", PESOS),
    ("unidades_fallback_cedi", "Unidades de retorno al CEDI", ENTERO), ("costo_fallback_cedi_cop", "Costo de retorno al CEDI", PESOS),
    ("pct_fallback_cedi", "% que vuelve al CEDI", '0.0" %"'),
    ("unidades_sin_destino", "Unidades sin destino", ENTERO), ("costo_sin_destino_cop", "Costo sin destino", PESOS),
    ("rutas_tienda_a_tienda_aprobadas", "Rutas tienda → tienda", ENTERO), ("distancia_promedio_km", "Distancia promedio de las rutas (km)", DEC),
    ("tiendas_emisoras", "Tiendas que envían", ENTERO), ("tiendas_receptoras", "Tiendas que reciben", ENTERO),
    ("tiendas_activas", "Tiendas activas evaluadas", ENTERO), ("tiendas_inactivas", "Tiendas inactivas", ENTERO),
    ("tiendas_sin_coordenadas", "Tiendas sin coordenadas (no abren rutas)", ENTERO),
    ("skus_intervenidos", "Referencias intervenidas", ENTERO), ("skus_sin_costo_con_exceso", "Referencias con exceso y sin costo", ENTERO),
    ("lineas_evaluadas", "Líneas tienda-referencia evaluadas", ENTERO), ("lineas_con_fecha_entrada", "Líneas con fecha de última entrada", ENTERO),
]


def _hoja(wb, titulo, cols, filas, formatos=None, primera=False):
    ws = wb.active if primera else wb.create_sheet()
    ws.title = titulo[:31]
    ws.append(cols)
    for c in ws[1]:
        c.fill, c.font, c.alignment = AZUL, BLANCO, Alignment(wrap_text=True, vertical="center")
    for f in filas:
        ws.append(list(f))
    formatos = formatos or {}
    for i, col in enumerate(cols, 1):
        fmt = formatos.get(col)
        if fmt:
            for (c,) in ws.iter_rows(min_row=2, min_col=i, max_col=i):
                c.number_format = fmt
        ws.column_dimensions[get_column_letter(i)].width = max(10, min(40, len(str(col)) + 4))
    ws.freeze_panes = "A2"
    if filas:
        ws.auto_filter.ref = ws.dimensions
    return ws


def consolidado(corrida: dict, traslados: list[dict], protegidos: list[dict]) -> bytes:
    wb = Workbook()
    k = corrida.get("kpis") or {}
    p = corrida.get("parametros") or {}
    # KPIs y parametros
    ws = wb.active
    ws.title = "KPIs"
    ws.append([f"SIRI — corrida {corrida['id']} · empresa {corrida['empresa']} · motor {corrida['ejecucion_id']} · {str(corrida['inicio'])[:16]} · {corrida.get('usuario') or ''}"])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append(["Modo descontinuados" if k.get("modo_descontinuados") else "Modo estándar"])
    ws.append([])
    ws.append(["Indicador", "Valor"])
    for c in ws[4]:
        c.fill, c.font = AZUL, BLANCO
    for clave, txt, fmt in KPI_TXT:
        if clave in k:
            ws.append([txt, k[clave]])
            ws.cell(ws.max_row, 2).number_format = fmt
    fe = p.get("fechas_entrada") or {}
    if not fe.get("ok"):
        ws.append(["Periodo de gracia", "INACTIVO: " + str(fe.get("error") or "no se leyó la fecha de última entrada")])
    ws.append([])
    ws.append(["Parámetro", "Valor"])
    for c in ws[ws.max_row]:
        c.fill, c.font = AZUL, BLANCO
    for clave, v in p.items():
        if clave != "fechas_entrada":
            ws.append([clave, ", ".join(map(str, v)) if isinstance(v, list) else v])
    ws.column_dimensions["A"].width = 46
    ws.column_dimensions["B"].width = 26

    # Rutas
    rutas = defaultdict(lambda: {"refs": set(), "u": 0, "v": 0.0})
    meta = {}
    for t in traslados:
        if t["tipo"] in A_TIENDAS:
            r = rutas[(t["origen"], t["destino"])]
            r["refs"].add(t["producto_id"]); r["u"] += t["unidades"]; r["v"] += t["valor"] or 0
            meta[(t["origen"], t["destino"])] = t
    filas = []
    for (o, d), r in sorted(rutas.items(), key=lambda x: -x[1]["v"]):
        m = meta[(o, d)]
        filas.append([o, m["nombre_origen"], m["ciudad_origen"], d, m["nombre_destino"], m["ciudad_destino"], m["distancia_km"], len(r["refs"]), r["u"], r["v"],
                      "Sí" if m["viable_flete"] else ("Prorrateo" if m["tipo"] == "PRORRATEO" else "No")])
    _hoja(wb, "Rutas", ["Origen", "Nombre origen", "Ciudad origen", "Destino", "Nombre destino", "Ciudad destino", "Km", "Referencias", "Unidades", "Valor", "Supera flete"],
          filas, {"Km": DEC, "Unidades": ENTERO, "Valor": PESOS})

    det_cols = ["Tipo", "Origen", "Nombre origen", "Ciudad origen", "Destino", "Nombre destino", "Ciudad destino", "Km", "Referencia", "Descripción", "Laboratorio",
                "ADU origen", "TOG origen", "Inv. origen", "Tránsito origen", "Exceso bruto", "Retenido", "Extraíble",
                "Inv. destino", "Tránsito destino", "TOG destino", "Venta/mes destino", "Tope destino", "Unidades", "Costo unit.", "Valor", "Regla"]
    fmts = {c: DEC for c in ("Km", "ADU origen", "TOG origen", "Inv. origen", "Tránsito origen", "Inv. destino", "Tránsito destino", "TOG destino", "Venta/mes destino")}
    fmts.update({"Unidades": ENTERO, "Costo unit.": PESOS, "Valor": PESOS})

    def det(ts):
        return [[TIPO_TXT.get(t["tipo"], t["tipo"]), t["origen"], t["nombre_origen"], t["ciudad_origen"], t["destino"], t["nombre_destino"], t["ciudad_destino"], t["distancia_km"],
                 t["producto_id"], t["descripcion"], t["laboratorio"], t["adu_origen"], t["tog_origen"], t["inv_origen"], t["transito_origen"],
                 t["exceso_bruto_origen"], t["retenido_origen"], t["extraible_origen"], t["inv_destino"], t["transito_destino"], t["tog_destino"],
                 t["venta_mes_destino"], t["tope_destino"], t["unidades"], t["costo_unitario"], t["valor"], t["regla"]] for t in ts]
    _hoja(wb, "Tienda_a_Tienda", det_cols, det([t for t in traslados if t["tipo"] in A_TIENDAS]), fmts)
    _hoja(wb, "Retorno_CEDI", det_cols, det([t for t in traslados if t["tipo"] == "CEDI"]), fmts)
    _hoja(wb, "Sin_destino", det_cols, det([t for t in traslados if t["tipo"] == "SIN_DESTINO"]), fmts)
    _hoja(wb, "Protegidos", ["Motivo", "Tienda", "Nombre", "Ciudad", "Referencia", "Descripción", "Laboratorio", "Unidades", "Inventario", "TOG", "ADU", "Venta/mes",
                             "Meses desde la entrada", "Costo unit.", "Valor"],
          [[MOTIVO_TXT.get(x["motivo"], x["motivo"]), x["bodega_id"], x["nombre_tienda"], x["ciudad"], x["producto_id"], x["descripcion"], x["laboratorio"], x["unidades"],
            x["inventario"], x["tog"], x["adu"], x["venta_mes"], x["meses_antiguedad"], x["costo_unitario"], x["valor"]] for x in protegidos],
          {"Unidades": ENTERO, "Inventario": DEC, "TOG": DEC, "ADU": DEC, "Venta/mes": DEC, "Meses desde la entrada": DEC, "Costo unit.": PESOS, "Valor": PESOS})

    # Tablas dinamicas ya resueltas
    td = defaultdict(lambda: [None, None, 0, 0.0, 0, 0.0, 0.0, 0.0])
    for t in traslados:
        o = td[t["origen"]]; o[0], o[1] = t["nombre_origen"], t["ciudad_origen"]
        o[2] += t["unidades"]; o[3] += t["valor"] or 0
        if t["tipo"] == "CEDI": o[6] += t["valor"] or 0
        if t["tipo"] == "SIN_DESTINO": o[7] += t["valor"] or 0
        if t["tipo"] in A_TIENDAS:
            d = td[t["destino"]]; d[0], d[1] = t["nombre_destino"], t["ciudad_destino"]
            d[4] += t["unidades"]; d[5] += t["valor"] or 0
    _hoja(wb, "TD_Tiendas", ["Tienda", "Nombre", "Ciudad", "Unidades que salen", "Valor que sale", "Unidades que entran", "Valor que entra", "Valor al CEDI", "Valor sin destino"],
          [[b, *v] for b, v in sorted(td.items(), key=lambda x: -x[1][3])],
          {"Unidades que salen": ENTERO, "Valor que sale": PESOS, "Unidades que entran": ENTERO, "Valor que entra": PESOS, "Valor al CEDI": PESOS, "Valor sin destino": PESOS})
    tz = defaultdict(lambda: [0, 0.0])
    for t in traslados:
        zo = t.get("zona_origen") or "(sin zona)"
        zd = (t.get("zona_destino") or "(sin zona)") if t["tipo"] in A_TIENDAS else TIPO_TXT[t["tipo"]]
        z = tz[(zo, zd)]; z[0] += t["unidades"]; z[1] += t["valor"] or 0
    _hoja(wb, "TD_Zonas", ["Zona origen", "Zona destino", "Unidades", "Valor"], [[a, b, *v] for (a, b), v in sorted(tz.items(), key=lambda x: -x[1][1])],
          {"Unidades": ENTERO, "Valor": PESOS})
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# Formato operativo «Sobre Stock» de las tiendas (el del archivo original SV049): mismos colores, filas de totales arriba, encabezados y orden.
VERDE_OSC, VERDE_MAR, VERDE_CLARO, CARBON = "20572D", "2E8B57", "E8F5E9", "29332F"
_BORDE = Border(*(Side(style="thin", color="BFBFBF"),) * 4)
F_TITULO = dict(font=Font(bold=True, size=13, color="FFFFFF"), fill=PatternFill("solid", fgColor=VERDE_OSC), alignment=Alignment(vertical="center"))
F_SUBT = dict(font=Font(bold=True, size=9, color=CARBON), fill=PatternFill("solid", fgColor=VERDE_CLARO), alignment=Alignment(vertical="center"))
F_ENC = dict(font=Font(bold=True, size=9, color="FFFFFF"), fill=PatternFill("solid", fgColor=VERDE_OSC), alignment=Alignment(horizontal="center", vertical="center", wrap_text=True))
F_ENC2 = dict(F_ENC, fill=PatternFill("solid", fgColor=VERDE_MAR))
F_TOT = dict(font=Font(bold=True, size=9), fill=PatternFill("solid", fgColor=VERDE_CLARO))
F9 = Font(size=9)


def _c(ws, fila, col, valor, fmt=None, estilo=None):
    c = ws.cell(fila, col, valor)
    c.border = _BORDE
    c.font = F9
    for k, v in (estilo or {}).items():
        setattr(c, k, v)
    if fmt:
        c.number_format = fmt
    return c


def _miles(v: float) -> str:
    return f"{v:,.0f}".replace(",", ".")


def matriz_tienda(corrida: dict, origen: str, ts: list[dict], todos: list[dict] | None = None) -> bytes:
    """Excel de UNA tienda emisora con el layout operativo «Sobre Stock»:
    fila 1 = costo total por destino, fila 2 = unidades por destino, fila 3 = encabezados, desde la 4 una fila por referencia;
    destinos de mayor a menor costo y el CEDI al final; «Dif» = lo que no tuvo destino. Hoja 2 «Guias_Tienda_a_Tienda» con el detalle plano."""
    p = corrida.get("parametros") or {}
    k = corrida.get("kpis") or {}
    cedi = p.get("cedi") or "PT001"
    pct = int(round(float(p.get("pct_sobrestock_tog", 0.15)) * 100))
    umbral = float(k.get("umbral_flete_efectivo_cop", p.get("umbral_flete_cop", 350000)) or 0)
    desc = bool(k.get("modo_descontinuados"))
    wb = Workbook()
    ws = wb.active
    ws.title = "Sobre Stock"
    a_tienda = [t for t in ts if t["tipo"] in A_TIENDAS]
    if not ts:
        ws.append([f"La tienda {origen} no presenta unidades netas para redistribuir."])
        out = io.BytesIO(); wb.save(out); return out.getvalue()

    # pivote: referencia -> destino -> unidades (lo «sin destino» no tiene columna: queda en Dif, como en el original)
    filas: dict[str, dict] = {}
    for t in ts:
        f = filas.setdefault(t["producto_id"], {"t": t, "d": defaultdict(int)})
        if t["tipo"] in A_TIENDAS:
            f["d"][t["destino"]] += t["unidades"]
        elif t["tipo"] == "CEDI":
            f["d"][cedi] += t["unidades"]
    costo = lambda t: float(t["costo_unitario"] or 0)
    val_dest = defaultdict(float)
    for f in filas.values():
        for d, u in f["d"].items():
            val_dest[d] += u * costo(f["t"])
    destinos = sorted((d for d in val_dest if d != cedi), key=lambda d: -val_dest[d]) + ([cedi] if cedi in val_dest else [])
    orden = sorted(filas.values(), key=lambda f: -(f["t"]["extraible_origen"] or 0) * costo(f["t"]))

    fijos = ["ciudad origen", "Cod tienda", "Nombre tienda", "Referencia", "Desc. item", "Lab", "ADU", "TOG AJUSTADO.", "Inv. Actual tiendas",
             "Und en exceso bruto", f"Retenido ({pct}% TOG)", "Suma de Und a enviar", "Costo prom. unit. (ins)"]
    n = len(fijos)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=n)
    _c(ws, 1, 1, f"LABORATORIOS FUNAT — COSTO TOTAL POR DESTINO (> ${_miles(umbral)} COP)", estilo=F_TITULO)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=n)
    _c(ws, 2, 1, f"TOTAL UNIDADES A DISTRIBUIR POR DESTINO (Dejando {pct}% de sobrestock en origen)", estilo=F_SUBT)
    tot_u = {d: sum(f["d"].get(d, 0) for f in orden) for d in destinos}
    for j, d in enumerate(destinos):
        _c(ws, 1, n + 1 + j, val_dest[d], '"$"#,##0', F_TOT)
        _c(ws, 2, n + 1 + j, tot_u[d], "#,##0", F_TOT)
    ct = n + len(destinos) + 1
    _c(ws, 1, ct, sum(val_dest[d] for d in destinos), '"$"#,##0', F_TOT)
    _c(ws, 2, ct, sum(tot_u.values()), "#,##0", F_TOT)
    _c(ws, 1, ct + 1, 0, '"$"#,##0', F_TOT)
    _c(ws, 2, ct + 1, sum((f["t"]["extraible_origen"] or 0) - sum(f["d"].values()) for f in orden), "#,##0", F_TOT)
    for i, h in enumerate(fijos + destinos + ["Total distribuido", "Dif"], 1):
        _c(ws, 3, i, h, estilo=F_ENC if i <= n else F_ENC2)
    for r, f in enumerate(orden, 4):
        t = f["t"]
        tot = sum(f["d"].get(d, 0) for d in destinos)
        vals = [t["ciudad_origen"], origen, t["nombre_origen"], t["producto_id"], t["descripcion"], t["laboratorio"]]
        for i, v in enumerate(vals, 1):
            _c(ws, r, i, "" if v is None else str(v))
        _c(ws, r, 7, float(t["adu_origen"] or 0), "#,##0")
        for i, v in enumerate((t["tog_origen"], t["inv_origen"], t["exceso_bruto_origen"], t["retenido_origen"], t["extraible_origen"]), 8):
            _c(ws, r, i, int(round(float(v or 0))), "#,##0")
        _c(ws, r, 13, costo(t), '"$"#,##0')
        for j, d in enumerate(destinos):
            _c(ws, r, n + 1 + j, int(f["d"].get(d, 0)), "#,##0")
        _c(ws, r, ct, tot, "#,##0")
        _c(ws, r, ct + 1, int(t["extraible_origen"] or 0) - tot, "#,##0")
    ws.row_dimensions[1].height = 20
    ws.row_dimensions[2].height = 18
    ws.row_dimensions[3].height = 24
    for i, w in enumerate([13, 13, 26, 13, 36, 22, 15, 15, 15, 15, 15, 15, 18], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for i in range(n + 1, ct + 2):
        ws.column_dimensions[get_column_letter(i)].width = 13
    ws.freeze_panes = "F4"

    # Hoja 2: detalle plano de los envios aprobados tienda -> tienda (mismas columnas del original)
    if a_tienda:
        recibido = defaultdict(int)
        for t in (todos or ts):
            if t["tipo"] in A_TIENDAS:
                recibido[(t["destino"], t["producto_id"])] += t["unidades"]
        cols = ["Tipo_Destino", "Zona_Origen", "Ciudad_Origen", "Codigo_Tienda_Origen", "Nombre_Tienda_Origen", "Zona_Destino", "Ciudad_Destino",
                "Codigo_Tienda_Destino", "Nombre_Tienda_Destino", "Estado_Bitacora_Destino", "Distancia_km", "Referencia", "Descripcion_Referencia", "Laboratorio",
                "ADU", "TOG_Origen", "Inventario_Origen", "Exceso_Bruto_Origen", f"Retenido_{pct}pct_Origen", "Exceso_Inicial_Origen", "Unidades_Enviar",
                "Costo prom. unit. (ins)", "Costo_Total_Envio", "Costo_Consolidado_Ruta", "Viabilidad_Flete", "Modo_Operacion", "Es_Prorrateo_Descontinuados",
                "ADU_Destino", "Ventas_Historicas_Destino", "Inventario_Actual_Destino", "Stock_Proyectado_Destino", "TOG_Destino", "Tope_Seguro_Destino",
                "Proteccion_No_Sobrestock", "Regla_Aplicada"]
        fmt = {"Distancia_km": "#,##0.0", "ADU": "#,##0.00", "Costo prom. unit. (ins)": '"$"#,##0', "Costo_Total_Envio": '"$"#,##0', "Costo_Consolidado_Ruta": '"$"#,##0',
               "ADU_Destino": "#,##0.00", "Ventas_Historicas_Destino": "#,##0.0"}
        g = wb.create_sheet("Guias_Tienda_a_Tienda")
        g.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(cols))
        _c(g, 1, 1, f"LABORATORIOS FUNAT S.A.S. — DESPACHOS NACIONALES APROBADOS DESDE {origen} (> ${_miles(umbral)} COP)", estilo=F_TITULO)
        g.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(cols))
        _c(g, 2, 1, f"Motor SIRI DDMRP: Regla {pct}% Sobrestock sobre TOG | Protección de Promociones | Bitácora Activa | Flete > ${_miles(umbral)} COP", estilo=F_SUBT)
        for i, h in enumerate(cols, 1):
            _c(g, 4, i, h, estilo=F_ENC)
        for r, t in enumerate(sorted(a_tienda, key=lambda x: (-(x.get("valor_ruta") or 0), x["destino"], x["producto_id"])), 5):
            inv_d = float(t["inv_destino"] or 0)
            proy = int(round(inv_d)) + recibido[(t["destino"], t["producto_id"])]
            prorr = t["tipo"] == "PRORRATEO"
            fila = ["TIENDA RECEPTORA", t.get("zona_origen"), t["ciudad_origen"], origen, t["nombre_origen"], t.get("zona_destino"), t["ciudad_destino"],
                    t["destino"], t["nombre_destino"], "ACTIVA", t["distancia_km"], t["producto_id"], t["descripcion"], t["laboratorio"],
                    t["adu_origen"], int(round(float(t["tog_origen"] or 0))), int(round(float(t["inv_origen"] or 0))), t["exceso_bruto_origen"], t["retenido_origen"],
                    t["extraible_origen"], t["unidades"], costo(t), t["valor"], t.get("valor_ruta"),
                    "EVACUACIÓN FORZADA (DESCONTINUADOS)" if desc else (f"CUMPLE (> ${_miles(umbral)} COP)" if t["viable_flete"] else "NO CUMPLE"),
                    "MODO DESCONTINUADOS / EVACUACIÓN FORZADA" if desc else "ESTÁNDAR DDMRP", "SÍ" if prorr else "NO",
                    t.get("adu_destino"), t["venta_mes_destino"], int(round(inv_d)), proy, int(round(float(t["tog_destino"] or 0))), t["tope_destino"],
                    f"TOPE <= {100 + pct}% TOG ({proy}/{t['tope_destino']})", t["regla"]]
            for i, (h, v) in enumerate(zip(cols, fila), 1):
                _c(g, r, i, v, fmt.get(h, "#,##0" if isinstance(v, (int, float)) and not isinstance(v, bool) else None))
        for i, h in enumerate(cols, 1):
            g.column_dimensions[get_column_letter(i)].width = min(40, max(12, len(h) + 4))
        g.freeze_panes = "A5"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def matrices_zip(corrida: dict, traslados: list[dict]) -> bytes:
    por_origen = defaultdict(list)
    for t in traslados:
        por_origen[t["origen"]].append(t)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for o, ts in sorted(por_origen.items()):
            z.writestr(f"Sobre_Stock_{o}.xlsx", matriz_tienda(corrida, o, ts, traslados))
    return out.getvalue()
