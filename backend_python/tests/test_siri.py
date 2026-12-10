"""SIRI sin base de datos: reglas coherentes y Excel (consolidado y matriz por tienda). Correr: python -m pytest tests -q"""
import io, sys, zipfile
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openpyxl import load_workbook  # noqa: E402
from app import siri_excel  # noqa: E402


def _t(tipo, origen, destino, sku, u, costo=1000.0, **kw):
    base = dict(tipo=tipo, origen=origen, destino=destino, producto_id=sku, unidades=u, costo_unitario=costo, valor=u * costo, distancia_km=12.5,
                viable_flete=tipo in ("TIENDA_TIENDA", "CONSOLIDADO"), regla="", descripcion=f"Item {sku}", laboratorio="LAB",
                nombre_origen=f"Tienda {origen}", ciudad_origen="Medellín", zona_origen="ANT", nombre_destino=f"Tienda {destino}" if destino else None,
                ciudad_destino="Bello", zona_destino="ANT", adu_origen=2.0, tog_origen=10.0, inv_origen=80.0, transito_origen=0.0,
                exceso_bruto_origen=70, retenido_origen=2, extraible_origen=68, inv_destino=1.0, transito_destino=0.0, tog_destino=20.0,
                venta_mes_destino=5.0, tope_destino=23)
    base.update(kw)
    return base


CORRIDA = {"id": 7, "empresa": "05", "ejecucion_id": 99, "inicio": datetime(2026, 12, 10, 9, 0), "usuario": "Lucas",
           "parametros": {"cedi": "PT001", "pct_sobrestock_tog": 0.15, "filtrar_laboratorios": [], "fechas_entrada": {"ok": False, "error": "sin columna"}},
           "kpis": {"total_costo_gestionado_cop": 68000.0, "pct_recuperacion_tiendas": 0.9, "modo_descontinuados": False}}
TRAS = [_t("TIENDA_TIENDA", "A01", "B01", "100", 40), _t("CONSOLIDADO", "A01", "B01", "200", 5), _t("TIENDA_TIENDA", "A01", "C01", "100", 20),
        _t("CEDI", "A01", None, "100", 8), _t("SIN_DESTINO", "D01", None, "300", 3)]
PROT = [dict(motivo="PROMOCION", bodega_id="A01", nombre_tienda="Tienda A01", ciudad="Medellín", producto_id="400", descripcion="X", laboratorio="LAB",
             unidades=9, inventario=30.0, tog=10.0, adu=1.0, venta_mes=1.0, meses_antiguedad=None, costo_unitario=500.0, valor=4500.0)]


def test_reglas_siri_coherentes():
    from app.routers.siri import REGLAS
    claves = [r["clave"] for r in REGLAS]
    assert len(claves) == len(set(claves))
    for r in REGLAS:
        if r.get("opciones"):
            assert r["defecto"] in {o["valor"] for o in r["opciones"]}, r["clave"]
        elif not r.get("texto"):
            assert r["min"] <= r["defecto"] <= r["max"], r["clave"]
    # las claves que el motor Rust lee (siri_db.rs::config_de)
    for k in ("pct_sobrestock_tog", "meses_rotacion_gracia", "proteger_promociones", "umbral_flete_cop", "max_distancia_km", "min_venta_mes",
              "vaciar_origen_descontinuados", "flexibilizar_flete_descontinuados", "umbral_flete_descontinuados_cop", "retorno_cedi", "usar_flujo_neto",
              "km_local", "km_regional", "paso_km", "meses_venta", "excluir_virtuales", "nuevo_sin_venta_previa"):
        assert k in claves, k


def test_consolidado():
    wb = load_workbook(io.BytesIO(siri_excel.consolidado(CORRIDA, TRAS, PROT)))
    assert wb.sheetnames == ["KPIs", "Rutas", "Tienda_a_Tienda", "Retorno_CEDI", "Sin_destino", "Protegidos", "TD_Tiendas", "TD_Zonas"]
    rutas = list(wb["Rutas"].values)
    assert rutas[1][0] == "A01" and rutas[1][3] == "B01" and rutas[1][7] == 2 and rutas[1][8] == 45   # A01 -> B01: 2 referencias, 45 u (la de mas valor primero)
    assert wb["Tienda_a_Tienda"].max_row == 4 and wb["Retorno_CEDI"].max_row == 2 and wb["Sin_destino"].max_row == 2
    kp = {r[0]: r[1] for r in wb["KPIs"].values if r and r[0]}
    assert "INACTIVO" in str(kp["Periodo de gracia"])


def test_matrices_por_tienda():
    z = zipfile.ZipFile(io.BytesIO(siri_excel.matrices_zip(CORRIDA, TRAS)))
    assert sorted(z.namelist()) == ["Sobre_Stock_A01.xlsx", "Sobre_Stock_D01.xlsx"]
    wb = load_workbook(io.BytesIO(z.read("Sobre_Stock_A01.xlsx")))
    assert wb.sheetnames == ["Sobre Stock", "Guias_Tienda_a_Tienda"]
    ws = wb["Sobre Stock"]
    assert ws["A1"].value.startswith("LABORATORIOS FUNAT — COSTO TOTAL POR DESTINO") and "15%" in ws["A2"].value
    enc = [c.value for c in ws[3]]                                     # formato original: encabezados en la fila 3
    assert enc[:13] == ["ciudad origen", "Cod tienda", "Nombre tienda", "Referencia", "Desc. item", "Lab", "ADU", "TOG AJUSTADO.", "Inv. Actual tiendas",
                        "Und en exceso bruto", "Retenido (15% TOG)", "Suma de Und a enviar", "Costo prom. unit. (ins)"]
    assert enc[13:] == ["B01", "C01", "PT001", "Total distribuido", "Dif"]  # destinos por costo, el CEDI al final
    assert [c.value for c in ws[2]][13:16] == [45, 20, 8]               # fila 2: unidades por destino
    assert ws.cell(1, 14).value == 45000                                 # fila 1: costo por destino (B01: 45 und x $1.000)
    f = [c.value for c in ws[4]]
    assert f[3] == "100" and f[13:16] == [40, 20, 8] and f[16] == 68 and f[17] == 0   # 68 extraibles, todo con destino
    g = list(wb["Guias_Tienda_a_Tienda"].values)
    assert g[3][0] == "Tipo_Destino" and len(g) == 4 + 3                 # 3 envios tienda -> tienda
    # D01 solo tiene «sin destino»: queda en Dif
    d = load_workbook(io.BytesIO(z.read("Sobre_Stock_D01.xlsx")))["Sobre Stock"]
    assert [c.value for c in d[4]][-1] == 68
