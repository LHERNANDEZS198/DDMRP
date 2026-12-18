import sys, io, re
sys.path.insert(0, '.')
from datetime import date, timedelta
from fastapi import FastAPI, Depends
from fastapi.testclient import TestClient
from sqlalchemy import text
from app.db import pg
from app import proveedores as pv, correo, limite
from app.security import usuario_actual, requiere, crear_token
from app.routers import proveedor as r_prov, proveedores_admin as r_adm
from openpyxl import load_workbook

pv.asegurar_esquema()
hoy = date.today(); per = f"{hoy.year}{hoy.month:02d}"
with pg.begin() as c:
    for t in ("proveedor_log", "proveedor_reset", "proveedor_lab", "proveedor_usuario"):
        c.execute(text(f"TRUNCATE ddmrp.{t} RESTART IDENTITY CASCADE"))
    for t in ("rep_venta_mes", "inventario_cedi", "inventario_actual", "transitos", "rep_otif", "item_criterio", "maestro_item", "laboratorio", "maestro_bodega", "item_compra", "costo_item"):
        c.execute(text(f"DELETE FROM ddmrp.{t}"))
    items = [("05", "A", "Item A", "L1"), ("05", "C", "=1+1 Item C", "L1"), ("05", "B", "Item B", "L2"), ("21", "X", "Item X", "L1"), ("21", "Y", "Item Y", "L9")]
    for e, pid, d, cat in items:
        c.execute(text("INSERT INTO ddmrp.maestro_item (empresa, producto_id, descripcion, categoria) VALUES (:e,:p,:d,:c)"), dict(e=e, p=pid, d=d, c=cat))
        c.execute(text("INSERT INTO ddmrp.rep_venta_mes (empresa, periodo, producto_id, canal, cantidad, valor_bruto, descuento, costo) VALUES (:e,:per,:p,'Tiendas',10,1000,100,600)"), dict(e=e, p=pid, per=per))
        c.execute(text("INSERT INTO ddmrp.inventario_cedi (empresa, producto_id, disponible, fecha_corte) VALUES (:e,:p,50,current_date)"), dict(e=e, p=pid))
        c.execute(text("INSERT INTO ddmrp.inventario_actual (empresa, producto_id, bodega_id, fecha_corte, disponible) VALUES (:e,:p,'SV021',current_date,5)"), dict(e=e, p=pid))
        c.execute(text("INSERT INTO ddmrp.transitos (empresa, producto_id, bodega_id, documento, cantidad, fecha_oc, fecha_esperada) VALUES (:e,:p,'CEDI','OC-1',7,current_date-10,current_date-3)"), dict(e=e, p=pid))
        c.execute(text("INSERT INTO ddmrp.rep_otif (empresa, oc, producto_id, proveedor_id, fecha_oc, periodo, a_tiempo, completa, cant_pedida, cant_entrada) VALUES (:e,'OC-1',:p,'900','2026-01-01',:per,1,1,10,10)"), dict(e=e, p=pid, per=per))
        c.execute(text("INSERT INTO ddmrp.item_criterio (empresa, producto_id, plan_id, criterio_id) VALUES (:e,:p,'007','0001')"), dict(e=e, p=pid))
        c.execute(text("INSERT INTO ddmrp.item_compra (empresa, producto_id, iva_tasa, cotizacion) VALUES (:e,:p,19,100)"), dict(e=e, p=pid))
    for e, cod, n in (("05", "L1", "Lab Uno F"), ("05", "L2", "Lab Dos F"), ("21", "L1", "Lab Uno S"), ("21", "L9", "Lab Nueve S")):
        c.execute(text("INSERT INTO ddmrp.laboratorio (empresa, codigo, nombre) VALUES (:e,:c,:n)"), dict(e=e, c=cod, n=n))
    c.execute(text("INSERT INTO ddmrp.maestro_bodega (empresa, bodega_id, descripcion) VALUES ('05','SV021','Tienda 21')"))

app = FastAPI()
app.middleware("http")(pv.acotar_proveedor)
app.include_router(r_prov.router, prefix="/api"); app.include_router(r_adm.router, prefix="/api")
@app.get("/api/control/foto")
def foto(u=Depends(usuario_actual)): return {"secreto": True}
@app.post("/api/despacho/aprobar")
def aprobar(u=Depends(usuario_actual)): return {"hecho": True}
@app.get("/api/usuarios")
def usuarios(u=Depends(requiere("admin_usuarios"))): return []
cl = TestClient(app)
H = lambda t: {"Authorization": f"Bearer {t}"}
admin = crear_token({"id": "admin1", "nombre": "Admin"})        # ADMIN_BOOTSTRAP: tiene todos los permisos

def crear(usuario, labs, **kw):
    b = dict(usuario=usuario, nombre=usuario.upper(), correo=f"{usuario}@x.co", laboratorios=[{"empresa": e, "laboratorio": l} for e, l in labs], clave="Clave12345x") | kw
    r = cl.post("/api/proveedores-admin", json=b, headers=H(admin)); assert r.status_code == 200, r.text; return r.json()
def entrar(usuario, clave="Clave12345x"):
    r = cl.post("/api/proveedor/login", json={"usuario": usuario, "clave": clave}); return r
def tok(usuario, nueva="Nueva12345y"):
    r = entrar(usuario); assert r.status_code == 200, r.text
    t = r.json()["access_token"]; assert r.json()["debe_cambiar"] is True
    assert cl.get("/api/proveedor/ventas", params={"empresa": "05"}, headers=H(t)).status_code == 403      # clave temporal: nada hasta cambiarla
    assert cl.get("/api/proveedor/me", headers=H(t)).json()["debe_cambiar"] is True
    r = cl.post("/api/proveedor/clave", json={"actual": "Clave12345x", "nueva": nueva}, headers=H(t)); assert r.status_code == 200, r.text
    return entrar(usuario, nueva).json()["access_token"]

# ---- administracion
assert cl.get("/api/proveedores-admin", headers=H(crear_token({"id": "nadie", "nombre": "n"}))).status_code in (401, 403)
r1 = crear("prov1", [("05", "L1")]); r2 = crear("prov2", [("21", "L1"), ("05", "L2")], ver_costos=True)
assert cl.post("/api/proveedores-admin", json=dict(usuario="prov1", laboratorios=[{"empresa": "05", "laboratorio": "L1"}], clave="Clave12345x"), headers=H(admin)).status_code == 409
assert cl.post("/api/proveedores-admin", json=dict(usuario="prov3", laboratorios=[{"empresa": "05", "laboratorio": "NOEXISTE"}], clave="Clave12345x"), headers=H(admin)).status_code == 400
assert cl.post("/api/proveedores-admin", json=dict(usuario="prov3", laboratorios=[{"empresa": "05", "laboratorio": "L1"}], clave="corta"), headers=H(admin)).status_code == 400
assert cl.post("/api/proveedores-admin", json=dict(usuario="P 3!", laboratorios=[{"empresa": "05", "laboratorio": "L1"}]), headers=H(admin)).status_code == 400
t1, t2 = tok("prov1"), tok("prov2")

# ---- aislamiento entre laboratorios y empresas
def prods(r): assert r.status_code == 200, r.text; return sorted(x["producto_id"] for x in r.json()["filas"])
g = lambda t, ruta, **q: cl.get("/api/proveedor/" + ruta, params=q, headers=H(t))
assert prods(g(t1, "ventas", empresa="05")) == ["A", "C"]
assert g(t1, "ventas", empresa="21").status_code == 403
assert prods(g(t1, "ventas", empresa="05", labs="L2")) == []                   # pedir otro laboratorio no amplia
assert prods(g(t1, "ventas", empresa="05", labs="L1,L2")) == ["A", "C"]
assert prods(g(t2, "ventas", empresa="21")) == ["X"] and prods(g(t2, "ventas", empresa="05")) == ["B"]
k = g(t1, "ventas", empresa="05").json()["kpis"]; assert k["items"] == 2 and k["unidades"] == 20 and k["venta_neta"] == 1800, k
assert "costo" not in str(g(t1, "ventas", empresa="05").json()) and "rent" not in str(g(t1, "ventas", empresa="05").json())
assert prods(g(t1, "inventario", empresa="05")) == ["A", "C"] and prods(g(t2, "inventario", empresa="21")) == ["X"]
assert g(t1, "inventario/tiendas", empresa="05", producto_id="B").status_code == 404       # item de otro laboratorio
assert g(t1, "inventario/tiendas", empresa="21", producto_id="X").status_code == 403
assert len(g(t1, "inventario/tiendas", empresa="05", producto_id="A").json()["filas"]) == 1
o = g(t1, "oc", empresa="05").json(); assert sorted(x["producto_id"] for x in o["pendientes"]) == ["A", "C"] and sorted(x["producto_id"] for x in o["lineas"]) == ["A", "C"]
assert o["pendientes"][0]["dias_atraso"] == 3, o["pendientes"][0]
assert prods(g(t2, "oc", empresa="21").json() and g(t2, "oc", empresa="21")) if False else True
assert [x["producto_id"] for x in g(t2, "oc", empresa="21").json()["pendientes"]] == ["X"]
c1 = g(t1, "consignacion", empresa="05").json(); assert c1["con_costos"] is False and "costo" not in str(c1["filas"]) and "total" not in c1["kpis"], c1["kpis"]
c2 = g(t2, "consignacion", empresa="21", desde=per, hasta=per).json(); assert c2["con_costos"] is True and c2["filas"][0]["costo"] == 100 and round(c2["filas"][0]["total"]) == round(100 * 10 * 1.19), c2["filas"][0]
# nits: con NIT asignado, solo cuenta el OTIF de ese proveedor
with pg.begin() as c: c.execute(text("UPDATE ddmrp.proveedor_usuario SET nits = '{111}' WHERE usuario = 'prov1'"))
assert g(t1, "oc", empresa="05").json()["kpis"]["lineas"] == 0
with pg.begin() as c: c.execute(text("UPDATE ddmrp.proveedor_usuario SET nits = '{900}' WHERE usuario = 'prov1'"))
assert g(t1, "oc", empresa="05").json()["kpis"]["lineas"] == 2
# reporte deshabilitado
with pg.begin() as c: c.execute(text("UPDATE ddmrp.proveedor_usuario SET reportes = '{ventas}' WHERE usuario = 'prov1'"))
assert g(t1, "inventario", empresa="05").status_code == 403 and g(t1, "ventas", empresa="05").status_code == 200
with pg.begin() as c: c.execute(text("UPDATE ddmrp.proveedor_usuario SET reportes = '{ventas,inventario,oc,consignacion}' WHERE usuario = 'prov1'"))
# periodo invalido
assert g(t1, "ventas", empresa="05", desde="2026-01").status_code == 400

# ---- excel: mismo filtro, texto que parece formula queda como texto, y se registra
r = g(t1, "ventas/excel", empresa="05"); assert r.status_code == 200 and "spreadsheetml" in r.headers["content-type"]
ws = load_workbook(io.BytesIO(r.content))["Ventas por producto"]
desc = {row[0].value: row[1] for row in ws.iter_rows(min_row=2)}; assert set(desc) == {"A", "C"} and desc["C"].data_type == "s" and desc["C"].value == "=1+1 Item C", desc["C"].data_type
for ruta in ("inventario", "oc", "consignacion"):
    assert g(t1, ruta + "/excel", empresa="05").status_code == 200, ruta
assert g(t1, "ventas/excel", empresa="21").status_code == 403
log = cl.get("/api/proveedores-admin/registro", headers=H(admin)).json(); assert sum(1 for x in log if x["evento"] == "descarga") == 4, [x["evento"] for x in log]

# ---- un proveedor no sale de su portal
assert cl.get("/api/control/foto", headers=H(t1)).status_code == 403
assert cl.post("/api/despacho/aprobar", headers=H(t1)).status_code == 403
assert cl.get("/api/usuarios", headers=H(t1)).status_code == 403
assert cl.get("/api/proveedores-admin", headers=H(t1)).status_code == 403
assert cl.post("/api/proveedores-admin", json={}, headers=H(t1)).status_code == 403
assert cl.post("/api/proveedor/olvide", json={"usuario": "x"}, headers=H(t1)).status_code == 403      # con sesion de proveedor solo GET (y cambiar clave)
# y el personal no entra al portal con su token
assert cl.get("/api/proveedor/me", headers=H(admin)).status_code == 403
# token de proveedor sin la ruta de personal: tambien lo rechaza la dependencia aunque el middleware no estuviera
app2 = FastAPI(); app2.get("/api/control/foto")(lambda u=Depends(usuario_actual): {"x": 1}); assert TestClient(app2).get("/api/control/foto", headers=H(t1)).status_code == 403
assert cl.get("/api/control/foto", headers=H(admin)).status_code == 200

# ---- login: mala clave, bloqueo, inactivo, vigencia
assert entrar("prov1", "mala").status_code == 401 and entrar("noexiste").status_code == 401
for _ in range(5): entrar("prov1", "mala")
assert entrar("prov1", "Nueva12345y").status_code == 429
assert cl.post(f"/api/proveedores-admin/{r1['id']}/desbloquear", headers=H(admin)).status_code == 200 and entrar("prov1", "Nueva12345y").status_code == 200
b = dict(nombre="P1", laboratorios=[{"empresa": "05", "laboratorio": "L1"}], activo=False)
assert cl.put(f"/api/proveedores-admin/{r1['id']}", json=b, headers=H(admin)).status_code == 200
assert entrar("prov1", "Nueva12345y").status_code == 403 and g(t1, "ventas", empresa="05").status_code == 401          # sesion abierta se cae al desactivarlo
b["activo"] = True; b["vigente_hasta"] = str(date.today() - timedelta(days=1))
cl.put(f"/api/proveedores-admin/{r1['id']}", json=b, headers=H(admin)); assert entrar("prov1", "Nueva12345y").status_code == 403
b["vigente_hasta"] = None; cl.put(f"/api/proveedores-admin/{r1['id']}", json=b, headers=H(admin)); assert entrar("prov1", "Nueva12345y").status_code == 200

# ---- restablecer: admin (clave temporal), olvide (siempre igual) y enlace de un solo uso
r = cl.post(f"/api/proveedores-admin/{r2['id']}/clave", json={}, headers=H(admin)); temp = r.json()["clave_temporal"]; assert len(temp) == 12
assert entrar("prov2", "Nueva12345y").status_code == 401 and entrar("prov2", temp).json()["debe_cambiar"] is True
m1 = cl.post("/api/proveedor/olvide", json={"usuario": "prov2"}).json(); m2 = cl.post("/api/proveedor/olvide", json={"usuario": "nadie@x.co"}).json(); assert m1 == m2
correo.guardar_config({"enabled": True, "smtp_host": "h", "from_address": "w@f.co", "app_url": "https://ddmrp.funat.com.co:8096"})
enviados = []; correo.enviar = lambda para, a, h, t: (enviados.append((para, t)) or (True, "enviado")); r_prov.correo.enviar = correo.enviar
limite.acierto("olvide:testclient")
cl.post("/api/proveedor/olvide", json={"usuario": "PROV2@X.CO"}); assert enviados and enviados[0][0] == "prov2@x.co"
token = re.search(r"token=([\w-]+)", enviados[0][1]).group(1)
assert cl.post("/api/proveedor/restablecer", json={"token": token, "nueva": "corta"}).status_code == 400
assert cl.post("/api/proveedor/restablecer", json={"token": token, "nueva": "Otra12345zz"}).status_code == 200
assert cl.post("/api/proveedor/restablecer", json={"token": token, "nueva": "Otra12345zz"}).status_code == 400        # un solo uso
assert entrar("prov2", "Otra12345zz").json()["debe_cambiar"] is False
assert cl.post("/api/proveedor/restablecer", json={"token": "inventado", "nueva": "Otra12345zz"}).status_code == 400
c = correo.config_publica(); assert "smtp_pass" not in c and c["enabled"] is True
assert cl.put("/api/proveedores-admin/correo", json={"smtp_host": "h2", "smtp_secure": "ssl"}, headers=H(admin)).status_code == 400
assert cl.put("/api/proveedores-admin/correo", json={"enabled": True, "smtp_host": "h2", "smtp_pass": "secreta", "from_address": "w@f.co"}, headers=H(admin)).json()["tiene_clave"] is True

# ---- ver como proveedor (administrador)
vp = cl.post(f"/api/proveedores-admin/{r2['id']}/ver-como", headers=H(admin)).json()["access_token"]
assert g(vp, "ventas", empresa="21").status_code == 200 and prods(g(vp, "ventas", empresa="21")) == ["X"]
assert cl.post("/api/proveedor/clave", json={"actual": "a", "nueva": "Otra12345zz"}, headers=H(vp)).status_code == 403
print("TODO OK")
