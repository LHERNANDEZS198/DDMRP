"""Archivo plano de Siesa: requisicion inter-bodega (RIT) desde el CEDI a cada tienda.
Formato tomado de docs/Abastecimiento dia 4_15102026.xlsx: hojas Inicial, Documentos, Movimientos y Final.
Un documento por bodega destino; un movimiento por referencia. Las referencias van como texto (ceros a la izquierda)."""
from datetime import date
from io import BytesIO
from itertools import groupby
from openpyxl import Workbook
from .config import settings

MESES = ["ENERO", "FEBRERO", "MARZO", "ABRIL", "MAYO", "JUNIO", "JULIO", "AGOSTO", "SEPTIEMBRE", "OCTUBRE",
         "NOVIEMBRE", "DICIEMBRE"]

DOC_COLS = ["COMPAÑIA", "f440_id_co", "f440_id_tipo_docto", "f440_consec_docto", "f440_fecha", "f440_id_solicitante",
            "f440_fecha_entrega", "f440_num_dias_entrega", "f440_notas", "f440_id_bodega_salida",
            "f440_id_bodega_entrada", "f440_referencia"]
MOV_COLS = ["COMPAÑIA", "f441_id_co", "f441_id_tipo_docto", "f441_consec_docto", "f441_nro_registro",
            "f441_referencia_item", "f441_id_bodega", "f441_id_motivo", "f441_id_unidad_medida", "f441_cant_base",
            "f441_fecha_entrega", "f441_num_dias_entrega", "f441_id_co_movto", "f441_id_un_movto"]


def notas_por_defecto(fecha: date, dia: int | None = None) -> str:
    return f"ABASTECIMIENTO DEL {fecha.day} DE {MESES[fecha.month - 1]}" + (f" DÍA {dia}" if dia else "")


def co_derivado(bodega_id: str) -> str:
    """Regla observada en el archivo de ejemplo (37 de 37): los 3 digitos finales del codigo; si no hay, '000'."""
    t = bodega_id[-3:]
    return t if t.isdigit() else "000"


def generar_xlsx(lineas: list[tuple[str, str, str, float]], *, fecha: date, consec_inicial: int = 1,
                 notas: str | None = None, solicitante: str | None = None) -> bytes:
    """lineas = [(bodega_destino, id_co, referencia, cantidad)], cantidades > 0."""
    ymd = fecha.strftime("%Y%m%d")
    notas = notas or notas_por_defecto(fecha)
    cia = settings.siesa_cia
    wb = Workbook()
    ini = wb.active; ini.title = "Inicial"
    ini.append(["COMPAÑIA"]); ini.append(["1" if cia == 1 else str(cia)])
    docs = wb.create_sheet("Documentos"); docs.append(DOC_COLS)
    movs = wb.create_sheet("Movimientos"); movs.append(MOV_COLS)
    fin = wb.create_sheet("Final")
    fin.append(["COMPAÑIA"]); fin.append(["1" if cia == 1 else str(cia)])

    consec = consec_inicial
    for bodega, grupo in groupby(sorted(lineas, key=lambda x: (x[0], x[2])), key=lambda x: x[0]):
        grupo = list(grupo)
        co = grupo[0][1]
        docs.append([cia, co, settings.plano_tipo_docto, consec, ymd, (solicitante or settings.plano_solicitante), ymd,
                     settings.plano_dias_entrega, notas, settings.plano_bodega_salida, bodega, settings.plano_referencia])
        for n, (_, _, ref, cant) in enumerate(grupo, start=1):
            movs.append([cia, co, settings.plano_tipo_docto, consec, n, ref, settings.plano_bodega_salida,
                         settings.plano_motivo, settings.plano_unidad_medida, int(round(cant)), ymd,
                         settings.plano_dias_entrega, "000", settings.plano_un_movto])
        consec += 1
    for row in movs.iter_rows(min_row=2, min_col=2, max_col=2):  # columna del CO como texto, igual al ejemplo
        row[0].number_format = "@"
    out = BytesIO(); wb.save(out)
    return out.getvalue()


# ---------------------------------------------------------------------------------------------------------------------------------
# Requisicion inter-bodega por WEB SERVICE de Siesa (plano de ancho fijo), el que viaja por el BPM. Layout: docs/Imp-UnoEE-Docto Requisiciones.xls
# -> "Documentos Version 02" (registro 0440, 375 car.) y "Movimientos Version 03" (registro 0441, 2.554 car.). El plano de Excel de arriba sigue igual.
# El BPM NO conoce este formato: lo arma DDMRP (como el de la OC) y el BPM solo lo transporta.
from .siesa_oc import A, N, _registro

DOC_RIT_V2 = [
    ("F_NUMERO_REG", 7, N), ("F_TIPO_REG", 4, N), ("F_SUBTIPO_REG", 2, N), ("F_VERSION_REG", 2, N), ("F_CIA", 3, N), ("F_CONSEC_AUTO_REG", 1, N),
    ("f440_id_co", 3, A), ("f440_id_tipo_docto", 3, A), ("f440_consec_docto", 8, N), ("f440_fecha", 8, A), ("f440_id_tercero", 15, A), ("f440_id_solicitante", 5, A),
    ("f440_fecha_entrega", 8, A), ("f440_num_dias_entrega", 3, N), ("f440_id_clase_docto", 3, N), ("f440_ind_estado", 1, N), ("f440_ind_impresion", 1, N),
    ("f440_notas", 255, A), ("f440_id_concepto", 3, N), ("f440_id_bodega_salida", 5, A), ("f440_id_bodega_entrada", 5, A), ("f440_referencia", 20, A),
    ("f440_id_ubicacion_ent", 10, A),
]
MOV_RIT_V3 = [
    ("F_NUMERO_REG", 7, N), ("F_TIPO_REG", 4, N), ("F_SUBTIPO_REG", 2, N), ("F_VERSION_REG", 2, N), ("F_CIA", 3, N),
    ("f441_id_co", 3, A), ("f441_id_tipo_docto", 3, A), ("f441_consec_docto", 8, N), ("f441_nro_registro", 10, N), ("f441_id_item", 7, N), ("f441_referencia_item", 50, A),
    ("f441_codigo_barras", 20, A), ("f441_id_ext1_detalle", 20, A), ("f441_id_ext2_detalle", 20, A), ("f441_id_bodega", 5, A), ("f441_id_concepto", 3, N),
    ("f441_id_motivo", 2, A), ("f441_id_unidad_medida", 4, A), ("f441_cant_base", 20, ("D", 15, 4)), ("f441_cant_2", 20, ("D", 15, 4)), ("f441_fecha_entrega", 8, A),
    ("f441_num_dias_entrega", 3, N), ("f441_id_co_movto", 3, A), ("f_campo", 2, A), ("f441_id_ccosto_movto", 15, A), ("f441_id_proyecto", 15, A), ("f441_notas", 255, A),
    ("f441_desc_varible", 2000, A), ("f441_id_un_movto", 20, A), ("f441_precio_unitario", 20, ("D", 15, 4)),
]
LARGO_DOC_RIT, LARGO_MOV_RIT = 375, 2554
assert sum(c[1] for c in DOC_RIT_V2) == LARGO_DOC_RIT and sum(c[1] for c in MOV_RIT_V3) == LARGO_MOV_RIT, "el layout de la requisicion no suma lo que dice el xls de Siesa"


def referencia_envio(envio_id: int, prefijo: str | None = None) -> str:
    """Referencia (f440_referencia, 20 car. max) y consecutivo propio del envio de DDMRP: DDMRPD000012. Es la llave anti-duplicados y va tambien en las notas."""
    r = f"{prefijo or settings.rit_referencia_prefijo}{int(envio_id):06d}"
    if len(r) > 20:
        raise ValueError(f"La referencia '{r}' pasa de 20 caracteres (limite de f440_referencia)")
    return r


def armar_plano_rit(*, cia: int, fecha: date, referencia: str, notas: str, solicitante: str, bodega_salida: str,
                    lineas: list[tuple[str, str, str, float]], cfg: dict | None = None) -> str:
    """lineas = [(bodega_destino, id_co, referencia_item, cantidad)], cantidades > 0. Un documento 0440 por bodega destino (con su centro de operacion) y un 0441 por referencia.
    Devuelve el plano completo (control 0000, N x [0440 + 0441...], control 9999) separado por CRLF. El consecutivo del documento lo asigna Siesa (F_CONSEC_AUTO_REG = 1)."""
    cfg = cfg or {}
    g = lambda k, d: str(cfg.get(k) or d)
    if not lineas:
        raise ValueError("El envío no tiene líneas")
    if not (solicitante or "").strip():
        raise ValueError("Falta el solicitante (Reglas > Despacho a Siesa)")
    if len(solicitante.strip()) > 5:
        raise ValueError(f"El solicitante '{solicitante}' pasa de 5 caracteres (f440_id_solicitante)")
    ymd = fecha.strftime("%Y%m%d")
    tipo, concepto, clase = g("tipo_docto", settings.plano_tipo_docto), g("concepto", settings.rit_concepto), g("clase_docto", settings.rit_clase_docto)
    motivo, um, un = g("motivo", settings.plano_motivo), g("unidad_medida", settings.plano_unidad_medida), g("un_movto", settings.plano_un_movto)
    dias, estado = int(g("dias_entrega", settings.plano_dias_entrega)), int(g("estado", settings.rit_estado))
    reg, n_reg = [], 1                       # el numero de registro 1 es el de control (0000)
    for bodega, grupo in groupby(sorted(lineas, key=lambda x: (x[0], x[2])), key=lambda x: x[0]):
        grupo = list(grupo)
        co = grupo[0][1]
        n_reg += 1
        reg.append(_registro(DOC_RIT_V2, {
            "F_NUMERO_REG": n_reg, "F_TIPO_REG": 440, "F_SUBTIPO_REG": 0, "F_VERSION_REG": 2, "F_CIA": cia, "F_CONSEC_AUTO_REG": 1,
            "f440_id_co": co, "f440_id_tipo_docto": tipo, "f440_consec_docto": 0, "f440_fecha": ymd, "f440_id_solicitante": solicitante.strip(),
            "f440_fecha_entrega": ymd, "f440_num_dias_entrega": dias, "f440_id_clase_docto": clase, "f440_ind_estado": estado, "f440_ind_impresion": 0,
            "f440_notas": notas, "f440_id_concepto": concepto, "f440_id_bodega_salida": bodega_salida, "f440_id_bodega_entrada": bodega, "f440_referencia": referencia}))
        for n, (_, _, ref, cant) in enumerate(grupo, start=1):
            if not (cant and cant > 0):
                raise ValueError(f"{bodega} {ref}: cantidad 0")
            n_reg += 1
            reg.append(_registro(MOV_RIT_V3, {
                "F_NUMERO_REG": n_reg, "F_TIPO_REG": 441, "F_SUBTIPO_REG": 0, "F_VERSION_REG": 3, "F_CIA": cia,
                "f441_id_co": co, "f441_id_tipo_docto": tipo, "f441_consec_docto": 0, "f441_nro_registro": n, "f441_referencia_item": ref,
                "f441_id_bodega": bodega_salida, "f441_id_concepto": concepto, "f441_id_motivo": motivo, "f441_id_unidad_medida": um,
                "f441_cant_base": int(round(cant)), "f441_fecha_entrega": ymd, "f441_num_dias_entrega": dias, "f441_id_co_movto": "000", "f441_id_un_movto": un}))
    cab = f"{1:07d}0000" + "00" + "01" + f"{cia:03d}"
    cierre = f"{n_reg + 1:07d}9999" + "00" + "01" + f"{cia:03d}"
    return "\r\n".join([cab] + reg + [cierre]) + "\r\n"
