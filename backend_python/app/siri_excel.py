"""Excel de SIRI: el consolidado de una corrida y la matriz de sobre stock por tienda de origen (ZIP)."""
import io, zipfile
from collections import defaultdict
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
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


def matriz_tienda(corrida: dict, origen: str, ts: list[dict]) -> bytes:
    """Matriz «Sobre Stock» de una tienda: una fila por referencia que sale, una columna por destino (de mayor a menor valor; el CEDI al final)."""
    cedi = (corrida.get("parametros") or {}).get("cedi") or "PT001"
    val = defaultdict(float)
    for t in ts:
        val[t["destino"] or ("SIN DESTINO" if t["tipo"] == "SIN_DESTINO" else cedi)] += t["valor"] or 0
    fin = [d for d in (cedi, "SIN DESTINO") if d in val]
    destinos = sorted((d for d in val if d not in fin), key=lambda d: -val[d]) + fin
    nombres = {t["destino"]: t["nombre_destino"] for t in ts if t["destino"]}
    wb = Workbook()
    ws = wb.active
    ws.title = origen[:31]
    t0 = ts[0]
    ws.append(["Sobre Stock", f"{origen} — {t0['nombre_origen'] or ''}", t0["ciudad_origen"] or ""])
    ws.append([f"SIRI corrida {corrida['id']} · empresa {corrida['empresa']}", str(corrida["inicio"])[:10]])
    ws.append([])
    base = ["ciudad origen", "Cod tienda", "Nombre tienda", "Referencia", "Desc. item", "Lab", "ADU", "TOG AJUSTADO.", "Inv. Actual tiendas", "Und en exceso bruto",
            "Retenido (X% TOG)", "Suma de Und a enviar", "Costo prom. unit. (ins)"]
    ws.append(base + [f"{d}\n{nombres.get(d, '')}".strip() for d in destinos] + ["Total distribuido", "Dif"])
    for c in ws[4]:
        c.fill, c.font, c.alignment = AZUL, BLANCO, Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[4].height = 42
    ws["A1"].font = Font(bold=True, size=13)
    por_sku: dict[str, dict] = {}
    for t in ts:
        r = por_sku.setdefault(t["producto_id"], {"t": t, "d": defaultdict(int)})
        r["d"][t["destino"] or ("SIN DESTINO" if t["tipo"] == "SIN_DESTINO" else cedi)] += t["unidades"]
    n0 = len(base)
    for sku, r in sorted(por_sku.items(), key=lambda x: (x[1]["t"]["laboratorio"] or "", x[0])):
        t = r["t"]
        fila = ws.max_row + 1
        ws.append([t["ciudad_origen"], origen, t["nombre_origen"], sku, t["descripcion"], t["laboratorio"], t["adu_origen"], t["tog_origen"], t["inv_origen"],
                   t["exceso_bruto_origen"], t["retenido_origen"], t["extraible_origen"], t["costo_unitario"]] + [r["d"].get(d) or None for d in destinos])
        a, b = get_column_letter(n0 + 1), get_column_letter(n0 + len(destinos))
        ws.cell(fila, n0 + len(destinos) + 1, f"=SUM({a}{fila}:{b}{fila})")
        ws.cell(fila, n0 + len(destinos) + 2, f"=L{fila}-{get_column_letter(n0 + len(destinos) + 1)}{fila}")
        ws.cell(fila, 13).number_format = PESOS
        for col in (7, 8, 9):
            ws.cell(fila, col).number_format = DEC
    ult = ws.max_row
    ws.append(["Total"])
    for col in list(range(10, 13)) + list(range(n0 + 1, n0 + len(destinos) + 3)):
        L = get_column_letter(col)
        ws.cell(ult + 1, col, f"=SUM({L}5:{L}{ult})")
    for c in ws[ult + 1]:
        c.font, c.fill = NEGRITA, GRIS
    for i, w in enumerate([14, 10, 24, 12, 36, 18, 8, 10, 10, 10, 10, 10, 12], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for i in range(n0 + 1, n0 + len(destinos) + 3):
        ws.column_dimensions[get_column_letter(i)].width = 12
    ws.freeze_panes = ws.cell(5, 6)
    # guias: una por destino, con lo que lleva
    g = wb.create_sheet("Guias_Tienda_a_Tienda")
    g.append(["Origen", "Destino", "Nombre destino", "Ciudad destino", "Km", "Referencia", "Descripción", "Unidades", "Valor"])
    for c in g[1]:
        c.fill, c.font = AZUL, BLANCO
    for t in sorted((x for x in ts if x["tipo"] in A_TIENDAS), key=lambda x: (x["destino"], x["producto_id"])):
        g.append([origen, t["destino"], t["nombre_destino"], t["ciudad_destino"], t["distancia_km"], t["producto_id"], t["descripcion"], t["unidades"], t["valor"]])
        g.cell(g.max_row, 9).number_format = PESOS
    for i, w in enumerate([10, 10, 24, 16, 8, 12, 36, 10, 12], 1):
        g.column_dimensions[get_column_letter(i)].width = w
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
            z.writestr(f"Sobre_Stock_{o}.xlsx", matriz_tienda(corrida, o, ts))
    return out.getvalue()
