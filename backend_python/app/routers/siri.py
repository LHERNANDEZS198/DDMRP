"""SIRI — Sistema Inteligente de Redistribución de Inventario (sobrestock tienda -> tienda).

A demanda e independiente: lee la ULTIMA corrida buena del motor DDMRP de la empresa (ddmrp.sugerencias_envio: inventario, transito, TOG
ajustado, ADU) y propone traslados entre tiendas. No toca la matriz de despacho, ni el motor, ni Siesa. Por ahora la salida es Excel
(siri_excel.py); cuando este probado se lleva al BPM.

  - Reglas SIRI por empresa (ddmrp.siri_config; los valores por defecto viven aqui en REGLAS)
  - Coordenadas de las tiendas: se sincronizan desde TIENDAS de reloj (admin_bodegas.php) a la bitacora y se pueden corregir aqui
    (las corregidas quedan 'manual' y la sincronizacion ya no las pisa)
  - Fecha de ultima entrada de cada referencia a cada tienda (Siesa t400) para el periodo de gracia de productos nuevos
  - Correr: crea ddmrp.siri_corrida con los parametros resueltos y llama al motor Rust `--modo siri --corrida-id N`
"""
import json, logging, os, subprocess
from datetime import date
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import bindparam, text
from ..config import settings
from ..db import pg, mysql_engine, siesa_engine
from .. import progreso, bitacora
from ..security import requiere, empresas_permitidas
from ..bitacora import usuario_de

log = logging.getLogger("siri")
router = APIRouter(prefix="/siri", tags=["siri"])
ULTIMA_EMP = "(SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado = 'ok' AND empresa = :e)"
SI_NO = [{"valor": 1, "label": "Sí"}, {"valor": 0, "label": "No"}]

REGLAS = [
    dict(grupo="Sobrestock", clave="pct_sobrestock_tog", titulo="Colchón que se queda en la tienda de origen (% del TOG)", defecto=0.15, min=0, max=1,
         ayuda="Del exceso sobre el TOG ajustado, la tienda que envía se queda con este % del TOG como colchón (0,15 = 15 %). Lo que pasa de ahí es lo que se puede trasladar. "
               "El mismo % es el tope de lo que una tienda puede recibir: TOG ajustado × (1 + %) (mira la regla siguiente si quieres que el ADU lo suba)."),
    dict(grupo="Sobrestock", clave="tope_destino_usa_adu", titulo="Tope de lo que recibe una tienda", defecto=0, opciones=[
         {"valor": 0, "label": "TOG ajustado × (1 + %): una tienda nunca queda por encima"},
         {"valor": 1, "label": "El mayor entre TOG y ADU × (1 + %): deja pasar el TOG cuando el ADU lo supera"}],
         ayuda="Hasta dónde se le puede mandar a una tienda destino. Con la primera opción (la regla de compras) el tope es siempre el TOG ajustado más el colchón, aunque el ADU mensual sea mayor que el TOG. "
               "Con la segunda, si el ADU supera el TOG el tope se calcula sobre el ADU y la tienda puede quedar muy por encima de su TOG. Una referencia sin TOG no recibe con la primera opción."),
    dict(grupo="Sobrestock", clave="usar_flujo_neto", titulo="Contar el tránsito (flujo neto)", defecto=1, opciones=[
         {"valor": 1, "label": "Sí: inventario + tránsito (no se le manda a quien ya tiene producto en camino)"}, {"valor": 0, "label": "No: solo inventario físico"}],
         ayuda="Con qué se mide lo que tiene cada tienda frente a su TOG, tanto para el exceso del origen como para el cupo del destino. Lo que se puede extraer nunca pasa del inventario físico."),
    dict(grupo="Protecciones", clave="meses_rotacion_gracia", titulo="Periodo de gracia de productos nuevos (meses)", defecto=3, min=0, max=12, entero=True,
         ayuda="Una referencia que entró a la tienda hace menos de estos meses no se toca: aún no tiene historia para juzgar si es sobrestock. Usa la fecha de última entrada de Siesa (t400). 0 = sin gracia."),
    dict(grupo="Protecciones", clave="nuevo_sin_venta_previa", titulo="Cómo se reconoce un producto nuevo", defecto=1, opciones=[
         {"valor": 1, "label": "Entró en la gracia y la tienda no lo vendía antes (recomendado)"},
         {"valor": 0, "label": "Solo por la última entrada y sin venta reciente (SIRI original)"}],
         ayuda="La fecha de última entrada de Siesa cambia con cada reposición del CEDI, así que por sí sola marca como «nueva» casi cualquier referencia surtida hace poco. "
               "Recomendado: nueva = entró dentro del periodo de gracia y la tienda no tiene ventas de ella antes de ese periodo (ventas por mes). "
               "Si la gracia es igual o mayor que los meses de historia de ventas (Reglas de pedido), no hay ventas «de antes» para comparar y todo lo surtido en la gracia cuenta como nuevo."),
    dict(grupo="Protecciones", clave="proteger_promociones", titulo="Blindar referencias en promoción", defecto=1, opciones=SI_NO,
         ayuda="Sí: una referencia con indicativo de promoción (maestro de promociones) no sale de ninguna tienda."),
    dict(grupo="Destinos", clave="min_venta_mes", titulo="Venta mínima del destino (unidades / mes)", defecto=1, min=0, max=1e6,
         ayuda="Una tienda solo recibe una referencia si la vende al menos esto al mes (promedio de los meses de venta). Así no se le manda a quien no rota el producto."),
    dict(grupo="Destinos", clave="meses_venta", titulo="Meses de venta para el promedio", defecto=3, min=1, max=12, entero=True,
         ayuda="Meses completos (sin el actual) con que se promedia la venta mensual de cada tienda (ventas por mes de Siesa)."),
    dict(grupo="Destinos", clave="excluir_virtuales", titulo="Excluir tiendas virtuales", defecto=1, opciones=SI_NO,
         ayuda="Sí: las tiendas marcadas como virtuales en reloj (TIENDAS.es_virtual) no envían ni reciben. Las demás exclusiones (TC, DM, Melonn…) se editan en Tiendas excluidas."),
    dict(grupo="Rutas y flete", clave="umbral_flete_cop", titulo="Valor mínimo de una ruta tienda → tienda ($)", defecto=350000, min=0, max=1e12, entero=True,
         ayuda="Una ruta solo se abre si lo que lleva (a costo promedio) supera este valor: por debajo el flete no se paga. Una vez abierta, se le suman otras referencias aunque cada una sea pequeña (consolidado)."),
    dict(grupo="Rutas y flete", clave="max_distancia_km", titulo="Distancia máxima de una ruta (km)", defecto=2000, min=1, max=5000,
         ayuda="No se proponen traslados entre tiendas más lejanas que esto (distancia en línea recta entre coordenadas)."),
    dict(grupo="Rutas y flete", clave="km_local", titulo="Radio «local» (km)", defecto=35, min=1, max=500,
         ayuda="Solo para priorizar: primero se buscan destinos a menos de esta distancia, después los regionales y al final los nacionales."),
    dict(grupo="Rutas y flete", clave="km_regional", titulo="Radio «regional» (km)", defecto=180, min=1, max=2000,
         ayuda="Solo para priorizar: destinos entre el radio local y este son regionales; más allá, nacionales."),
    dict(grupo="Rutas y flete", clave="paso_km", titulo="Tramos de distancia para desempatar (km)", defecto=25, min=1, max=500,
         ayuda="Dentro de un mismo nivel, los destinos a distancias parecidas (en tramos de estos km) se ordenan por valor de la ruta, no por unos pocos km."),
    dict(grupo="Lo que nadie recibe", clave="retorno_cedi", titulo="Excedente sin tienda destino", defecto=1, opciones=[
         {"valor": 1, "label": "Proponer retorno al CEDI"}, {"valor": 0, "label": "Solo reportarlo como «sin destino»"}],
         ayuda="Qué se hace con lo extraíble que ninguna tienda puede recibir (sin cupo, sin venta, o rutas que no llegan al valor mínimo)."),
    dict(grupo="Lo que nadie recibe", clave="cedi_retorno", titulo="CEDI de retorno", defecto=None, texto=True,
         ayuda="Código del CEDI al que se propone devolver. Vacío = el CEDI de la empresa en el maestro de CEDIs."),
    dict(grupo="Modo descontinuados", clave="vaciar_origen_descontinuados", titulo="Vaciar la tienda de origen", defecto=1, opciones=SI_NO,
         ayuda="En modo descontinuados: Sí = la tienda no se queda con colchón (se extrae todo lo que pasa del TOG). Los descontinuados se eligen al correr (laboratorios / referencias)."),
    dict(grupo="Modo descontinuados", clave="flexibilizar_flete_descontinuados", titulo="Flexibilizar el valor mínimo de la ruta", defecto=1, opciones=SI_NO,
         ayuda="En modo descontinuados: Sí = usa el valor mínimo de abajo en vez del general, para que salga todo aunque la ruta sea pequeña. También quita la distancia máxima."),
    dict(grupo="Modo descontinuados", clave="umbral_flete_descontinuados_cop", titulo="Valor mínimo de la ruta en descontinuados ($)", defecto=0, min=0, max=1e12, entero=True,
         ayuda="0 = cualquier ruta sirve. Con un valor, el prorrateo se concentra en las tiendas que más venden y en las rutas ya abiertas."),
]
CLAVES = {r["clave"]: r for r in REGLAS}


def _emp(empresa: str | None, user: dict) -> str:
    e = (empresa or "").strip()
    if e not in ("05", "21"):
        raise HTTPException(400, "Elige la empresa (05 o 21)")
    perm = empresas_permitidas(user["id"])
    if perm and e not in perm:
        raise HTTPException(403, f"Tu usuario no tiene asignada la empresa {e}")
    return e


def valores(c, empresa: str) -> dict:
    """Reglas SIRI vigentes de la empresa: lo guardado en siri_config y, si no, el valor por defecto."""
    guardado = {k: (v, t) for k, v, t in c.execute(text("SELECT clave, valor::float8, valor_texto FROM ddmrp.siri_config WHERE empresa = :e"), {"e": empresa}).all()}
    out = {}
    for r in REGLAS:
        v, t = guardado.get(r["clave"], (None, None))
        out[r["clave"]] = (t if r.get("texto") else v) if r["clave"] in guardado else r["defecto"]
    return out


# ---------------------------------------------------------------- reglas
@router.get("/reglas")
def reglas(empresa: str, user=Depends(requiere("ver_siri", "correr_siri"))):
    e = _emp(empresa, user)
    with pg.connect() as c:
        propios = {k for (k,) in c.execute(text("SELECT clave FROM ddmrp.siri_config WHERE empresa = :e"), {"e": e}).all()}
        v = valores(c, e)
    return [{**r, "valor": v.get(r["clave"]), "propio": r["clave"] in propios} for r in REGLAS]


class Cambio(BaseModel):
    valor: float | None = None
    texto: str | None = None
    empresa: str


@router.put("/reglas/{clave}")
def cambiar_regla(clave: str, body: Cambio, user=Depends(requiere("correr_siri"))):
    r = CLAVES.get(clave)
    if not r:
        raise HTTPException(404, "Regla desconocida")
    e = _emp(body.empresa, user)
    with pg.begin() as c:
        if r.get("texto"):
            t = (body.texto or "").strip().upper() or None
            if t and not c.execute(text("SELECT 1 FROM ddmrp.maestro_cedi WHERE empresa = :e AND bodega_id = :b"), {"e": e, "b": t}).first():
                raise HTTPException(400, f"{t} no está en el maestro de CEDIs de la empresa {e}")
            c.execute(text("INSERT INTO ddmrp.siri_config (empresa, clave, valor_texto, actualizado_por) VALUES (:e, :c, :t, :u) "
                           "ON CONFLICT (empresa, clave) DO UPDATE SET valor_texto = EXCLUDED.valor_texto, actualizado_por = EXCLUDED.actualizado_por, actualizado = now()"),
                      {"e": e, "c": clave, "t": t, "u": usuario_de(user)})
            return {"ok": True}
        v = body.valor
        if v is None:
            raise HTTPException(400, "Falta el valor")
        if r.get("opciones") and v not in {o["valor"] for o in r["opciones"]}:
            raise HTTPException(400, "Valor no permitido")
        if not r.get("opciones") and (v < r.get("min", 0) or v > r.get("max", 1e12)):
            raise HTTPException(400, f"Debe estar entre {r.get('min', 0)} y {r.get('max')}")
        if r.get("entero") and v != int(v):
            raise HTTPException(400, "Debe ser un número entero")
        if clave in ("km_local", "km_regional"):
            otro = valores(c, e)["km_regional" if clave == "km_local" else "km_local"]
            if (clave == "km_local" and v >= otro) or (clave == "km_regional" and v <= otro):
                raise HTTPException(400, "El radio local debe ser menor que el regional")
        c.execute(text("INSERT INTO ddmrp.siri_config (empresa, clave, valor, actualizado_por) VALUES (:e, :c, :v, :u) "
                       "ON CONFLICT (empresa, clave) DO UPDATE SET valor = EXCLUDED.valor, actualizado_por = EXCLUDED.actualizado_por, actualizado = now()"),
                  {"e": e, "c": clave, "v": v, "u": usuario_de(user)})
        c.execute(text("INSERT INTO ddmrp.config_audit (tabla, llave, campo, valor_anterior, valor_nuevo, usuario) VALUES ('reglas_siri', :c, 'valor', NULL, :n, :u)"),
                  {"c": f"{clave} [{e}]", "n": str(v), "u": user.get("nombre")})
    return {"ok": True}


@router.delete("/reglas/{clave}")
def restablecer_regla(clave: str, empresa: str, user=Depends(requiere("correr_siri"))):
    if clave not in CLAVES:
        raise HTTPException(404, "Regla desconocida")
    e = _emp(empresa, user)
    with pg.begin() as c:
        c.execute(text("DELETE FROM ddmrp.siri_config WHERE empresa = :e AND clave = :c"), {"e": e, "c": clave})
    return {"ok": True}


# ---------------------------------------------------------------- opciones para filtrar la corrida
@router.get("/opciones")
def opciones(empresa: str, user=Depends(requiere("ver_siri", "correr_siri"))):
    e = _emp(empresa, user)
    with pg.connect() as c:
        ej = c.execute(text(f"SELECT id, fecha_calculo, fin FROM ddmrp.ejecucion_motor WHERE id = {ULTIMA_EMP}"), {"e": e}).mappings().first()
        # filtros con su descripcion: laboratorio = codigo + nombre (maestro de laboratorios); zona = codigo + las ciudades de sus tiendas (no hay maestro de nombres de zona)
        labs = [dict(r) for r in c.execute(text(
            "SELECT DISTINCT mi.categoria AS codigo, lb.nombre FROM ddmrp.maestro_item mi "
            "LEFT JOIN ddmrp.laboratorio lb ON lb.empresa = mi.empresa AND lb.codigo = mi.categoria "
            "WHERE mi.empresa = :e AND COALESCE(mi.categoria, '') <> '' ORDER BY 1"), {"e": e}).mappings()]
        zonas = [dict(r) for r in c.execute(text(
            "SELECT zona_comercial AS codigo, string_agg(DISTINCT initcap(ciudad), ', ' ORDER BY initcap(ciudad)) AS nombre, count(*) AS tiendas "
            "FROM ddmrp.abast_bitacora WHERE empresa = :e AND COALESCE(zona_comercial, '') <> '' AND COALESCE(activa, 1) = 1 GROUP BY 1 ORDER BY 1"), {"e": e}).mappings()]
        tiendas = [dict(r) for r in c.execute(text(
            "SELECT b.bodega_id, b.descripcion, b.ciudad, b.zona_comercial, b.lat::float8 lat, b.lng::float8 lng FROM ddmrp.abast_bitacora b "
            "WHERE b.empresa = :e AND COALESCE(b.activa, 1) = 1 AND NOT EXISTS (SELECT 1 FROM ddmrp.maestro_cedi m WHERE m.empresa = b.empresa AND m.bodega_id = b.bodega_id) ORDER BY 1"), {"e": e}).mappings()]
        fe = c.execute(text("SELECT count(*), max(fecha) FROM ddmrp.siri_fecha_entrada WHERE empresa = :e"), {"e": e}).first()
    return {"ejecucion": dict(ej) if ej else None, "laboratorios": labs, "zonas": zonas, "tiendas": tiendas,
            "fechas_entrada": {"filas": fe[0], "max": fe[1]}}


@router.get("/items")
def buscar_items(empresa: str, buscar: str = "", user=Depends(requiere("ver_siri", "correr_siri"))):
    """Sugerencias del selector de referencias de SIRI: por codigo o descripcion, codigo exacto y los que empiezan por el texto primero."""
    e, b = _emp(empresa, user), (buscar or "").strip()
    if len(b) < 2:
        return []
    with pg.connect() as c:
        return [dict(r) for r in c.execute(text(
            "SELECT producto_id AS id, min(descripcion) AS descripcion FROM ddmrp.maestro_item "
            "WHERE empresa = :e AND (producto_id ILIKE :b OR descripcion ILIKE :b) "
            "GROUP BY producto_id ORDER BY (producto_id = :ex) DESC, (producto_id ILIKE :pre) DESC, producto_id LIMIT 30"),
            {"e": e, "b": f"%{b}%", "ex": b, "pre": f"{b}%"}).mappings()]


# ---------------------------------------------------------------- tiendas excluidas
class Exclusion(BaseModel):
    empresa: str
    bodega_id: str
    como_origen: bool = True
    como_destino: bool = True
    motivo: str | None = None


@router.get("/exclusiones")
def exclusiones(empresa: str, user=Depends(requiere("ver_siri", "correr_siri"))):
    e = _emp(empresa, user)
    with pg.connect() as c:
        return [dict(r) for r in c.execute(text("SELECT bodega_id, como_origen = 1 AS como_origen, como_destino = 1 AS como_destino, motivo "
                                                "FROM ddmrp.siri_exclusion WHERE empresa = :e ORDER BY bodega_id"), {"e": e}).mappings()]


@router.put("/exclusiones")
def guardar_exclusion(body: Exclusion, user=Depends(requiere("correr_siri"))):
    e = _emp(body.empresa, user)
    b = body.bodega_id.strip().upper()
    if not b or (b.count("*") and not (b.endswith("*") and b.count("*") == 1)):
        raise HTTPException(400, "Código de tienda, o prefijo terminado en * (ej. TC*)")
    with pg.begin() as c:
        c.execute(text("INSERT INTO ddmrp.siri_exclusion (empresa, bodega_id, como_origen, como_destino, motivo) VALUES (:e, :b, :o, :d, :m) "
                       "ON CONFLICT (empresa, bodega_id) DO UPDATE SET como_origen = EXCLUDED.como_origen, como_destino = EXCLUDED.como_destino, motivo = EXCLUDED.motivo"),
                  {"e": e, "b": b, "o": int(body.como_origen), "d": int(body.como_destino), "m": body.motivo})
    return {"ok": True}


@router.delete("/exclusiones")
def borrar_exclusion(empresa: str, bodega_id: str, user=Depends(requiere("correr_siri"))):
    e = _emp(empresa, user)
    with pg.begin() as c:
        c.execute(text("DELETE FROM ddmrp.siri_exclusion WHERE empresa = :e AND bodega_id = :b"), {"e": e, "b": bodega_id.strip().upper()})
    return {"ok": True}


# ---------------------------------------------------------------- coordenadas
def _mismo_emp(a, b) -> bool:
    a, b = str(a or "").strip().lstrip("0"), str(b or "").strip().lstrip("0")
    return a == b


def sincronizar_coordenadas(usuario: str | None = None) -> dict:
    """TIENDAS de reloj -> abast_bitacora (por Bodega_Siesa y empresa). Trae lat/lng (solo si la tienda no tiene coordenada 'manual'),
    ciudad, zona comercial y es_virtual (siempre). Las columnas de geo de TIENDAS son opcionales (tiendas_geo.php las crea): se usan las que haya."""
    with bitacora.registrar("siri", "manual", usuario, "Coordenadas desde reloj") as reg:
        with mysql_engine().connect() as m:
            cols = {r[0].lower(): r[0] for r in m.execute(text("SHOW COLUMNS FROM TIENDAS")).all()}
            def col(n, alias):
                return f"`{cols[n.lower()]}` AS {alias}" if n.lower() in cols else f"NULL AS {alias}"
            filas = [dict(r) for r in m.execute(text(
                f"SELECT {col('Bodega_Siesa', 'bodega')}, {col('EMPRESA', 'empresa')}, {col('lat', 'lat')}, {col('lng', 'lng')}, "
                f"{col('ciudad_nombre', 'ciudad')}, {col('Zona', 'zona')}, {col('es_virtual', 'es_virtual')} FROM TIENDAS")).mappings()]
        por_bod: dict[str, list[dict]] = {}
        for f in filas:
            b = str(f["bodega"] or "").strip().upper()
            if b:
                por_bod.setdefault(b, []).append(f)
        n_coord = n_datos = sin = 0
        with pg.begin() as c:
            bit = c.execute(text("SELECT empresa, bodega_id, coord_origen FROM ddmrp.abast_bitacora")).all()
            for emp, bod, origen in bit:
                cand = por_bod.get(bod.upper(), [])
                f = next((x for x in cand if _mismo_emp(x["empresa"], emp)), None) or (cand[0] if len(cand) == 1 else None)
                if not f:
                    sin += 1
                    continue
                c.execute(text("UPDATE ddmrp.abast_bitacora SET ciudad = :c, zona_comercial = :z, es_virtual = :v WHERE empresa = :e AND bodega_id = :b"),
                          {"c": (f["ciudad"] or None), "z": (f["zona"] or None), "v": int(f["es_virtual"] or 0), "e": emp, "b": bod})
                n_datos += 1
                if origen != "manual" and f["lat"] not in (None, "") and f["lng"] not in (None, ""):
                    lat, lng = float(f["lat"]), float(f["lng"])
                    if -90 <= lat <= 90 and -180 <= lng <= 180 and (lat, lng) != (0.0, 0.0):
                        c.execute(text("UPDATE ddmrp.abast_bitacora SET lat = :la, lng = :ln, coord_origen = 'reloj', coord_actualizado = now() "
                                       "WHERE empresa = :e AND bodega_id = :b AND (lat IS DISTINCT FROM CAST(:la AS numeric) OR lng IS DISTINCT FROM CAST(:ln AS numeric) OR coord_origen IS NULL)"),
                                  {"la": round(lat, 7), "ln": round(lng, 7), "e": emp, "b": bod})
                        n_coord += 1
        reg.resumen = res = {"tiendas_reloj": len(filas), "actualizadas": n_datos, "con_coordenada": n_coord, "sin_cruce": sin}
        reg.mensaje = f"{n_coord} coordenadas, {sin} tiendas de la bitácora sin cruce en reloj"
        return res


@router.post("/coordenadas/sincronizar")
def coord_sincronizar(user=Depends(requiere("correr_siri"))):
    try:
        return sincronizar_coordenadas(usuario_de(user))
    except Exception as ex:
        log.exception("No se pudo leer TIENDAS de reloj")
        raise HTTPException(502, f"No se pudo leer TIENDAS de reloj: {str(ex)[:200]}")


@router.get("/coordenadas")
def coordenadas(empresa: str, user=Depends(requiere("ver_siri", "correr_siri"))):
    e = _emp(empresa, user)
    with pg.connect() as c:
        return [dict(r) for r in c.execute(text(
            "SELECT b.bodega_id, b.descripcion, b.ciudad, b.zona_comercial, b.lat::float8 lat, b.lng::float8 lng, b.coord_origen, b.coord_actualizado, "
            "COALESCE(b.activa, 1) = 1 AS activa, COALESCE(b.es_virtual, 0) = 1 AS es_virtual, "
            "EXISTS (SELECT 1 FROM ddmrp.maestro_cedi m WHERE m.empresa = b.empresa AND m.bodega_id = b.bodega_id) AS es_cedi "
            "FROM ddmrp.abast_bitacora b WHERE b.empresa = :e ORDER BY b.bodega_id"), {"e": e}).mappings()]


class Coord(BaseModel):
    empresa: str
    lat: float | None = None
    lng: float | None = None


@router.put("/coordenadas/{bodega}")
def coord_fijar(bodega: str, body: Coord, user=Depends(requiere("correr_siri"))):
    """Fija la coordenada a mano (queda 'manual': la sincronizacion con reloj ya no la cambia). Sin lat/lng: vuelve a 'reloj' en la proxima sincronizacion."""
    e = _emp(body.empresa, user)
    with pg.begin() as c:
        if body.lat is None or body.lng is None:
            n = c.execute(text("UPDATE ddmrp.abast_bitacora SET coord_origen = NULL WHERE empresa = :e AND bodega_id = :b"), {"e": e, "b": bodega}).rowcount
        else:
            if not (-5 <= body.lat <= 14 and -82 <= body.lng <= -66):
                raise HTTPException(400, "Esa coordenada no queda en Colombia")
            n = c.execute(text("UPDATE ddmrp.abast_bitacora SET lat = :la, lng = :ln, coord_origen = 'manual', coord_actualizado = now() WHERE empresa = :e AND bodega_id = :b"),
                          {"la": round(body.lat, 7), "ln": round(body.lng, 7), "e": e, "b": bodega}).rowcount
    if not n:
        raise HTTPException(404, "La tienda no está en la bitácora")
    return {"ok": True}


# ---------------------------------------------------------------- fecha de ultima entrada (periodo de gracia)
CANDIDATAS_FECHA = ("f400_fecha_ult_entrada", "f400_fecha_ultima_entrada", "f400_fecha_ult_compra")


def refrescar_fechas_entrada(empresa: str) -> dict:
    """Fecha de la ultima entrada de cada referencia a cada tienda desde Siesa (t400). La columna se busca (cambia entre versiones de Siesa);
    si no existe ninguna, el periodo de gracia queda inactivo y la corrida lo dice en sus KPIs."""
    db = settings.siesa_db if empresa == "05" else settings.siesa_db_s
    if not db:
        return {"ok": False, "error": "sin base de Siesa configurada"}
    with pg.connect() as c:
        bodegas = [r[0] for r in c.execute(text("SELECT bodega_id FROM ddmrp.abast_bitacora WHERE empresa = :e"), {"e": empresa}).all()]
    if not bodegas:
        return {"ok": False, "error": "sin tiendas"}
    eng = siesa_engine(db)
    with eng.connect() as cn:
        hay = {r[0].lower() for r in cn.execute(text("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = 't400_cm_existencia'")).all()}
        col = next((x for x in CANDIDATAS_FECHA if x in hay), None)
        if not col:
            return {"ok": False, "error": "t400 no tiene columna de fecha de última entrada", "columna": None}
        stmt = text(f"""SELECT RTRIM(b.f150_id), RTRIM(i.f120_referencia), MAX(CONVERT(date, e.{col}))
            FROM t400_cm_existencia e
            JOIN t150_mc_bodegas b ON b.f150_rowid = e.f400_rowid_bodega
            JOIN t121_mc_items_extensiones x ON x.f121_rowid = e.f400_rowid_item_ext
            JOIN t120_mc_items i ON i.f120_rowid = x.f121_rowid_item
            WHERE e.f400_id_cia = :cia AND b.f150_id_cia = :cia AND i.f120_id_cia = :cia AND b.f150_id IN :bodegas
              AND e.{col} IS NOT NULL AND e.f400_cant_existencia_1 > 0
            GROUP BY b.f150_id, i.f120_referencia""").bindparams(bindparam("bodegas", expanding=True))
        filas = [(empresa, b, p, f) for b, p, f in cn.execute(stmt, {"cia": settings.siesa_cia, "bodegas": bodegas}).all() if f and f.year > 1900]
    with pg.begin() as c:
        c.execute(text("DELETE FROM ddmrp.siri_fecha_entrada WHERE empresa = :e"), {"e": empresa})
        for i in range(0, len(filas), 5000):
            c.execute(text("INSERT INTO ddmrp.siri_fecha_entrada (empresa, bodega_id, producto_id, fecha) VALUES (:e, :b, :p, :f) ON CONFLICT DO NOTHING"),
                      [{"e": e, "b": b, "p": p, "f": f} for e, b, p, f in filas[i:i + 5000]])
    return {"ok": True, "columna": col, "filas": len(filas)}


# ---------------------------------------------------------------- correr
class Corrida(BaseModel):
    empresa: str
    modo_descontinuados: bool = False
    laboratorios: list[str] = []
    referencias: list[str] = []
    zonas: list[str] = []
    excluir_origen: list[str] = []
    excluir_destino: list[str] = []
    solo_origen: list[str] = []
    refrescar_fechas: bool = True


@router.post("/correr")
def correr(body: Corrida, user=Depends(requiere("correr_siri"))):
    e = _emp(body.empresa, user)
    if body.modo_descontinuados and not (body.laboratorios or body.referencias):
        raise HTTPException(400, "En modo descontinuados elige los laboratorios o las referencias que se descontinúan")
    with pg.connect() as c:
        eid = c.execute(text(ULTIMA_EMP), {"e": e}).scalar()
        if not eid:
            raise HTTPException(409, f"La empresa {e} no tiene una corrida buena del motor: córrelo primero")
        p = valores(c, e)
        cedi = p.pop("cedi_retorno", None) or c.execute(text("SELECT min(bodega_id) FROM ddmrp.maestro_cedi WHERE empresa = :e"), {"e": e}).scalar() or "PT001"
    refs = sorted({r.strip().upper() for r in body.referencias if r.strip()})
    p.update(cedi=cedi, modo_descontinuados=body.modo_descontinuados, filtrar_laboratorios=body.laboratorios, filtrar_referencias=refs,
             filtrar_zonas=body.zonas, excluir_tiendas_origen=body.excluir_origen, excluir_tiendas_destino=body.excluir_destino, solo_tiendas_origen=body.solo_origen)
    with progreso.tarea("SIRI", "SIRI listo"), bitacora.registrar("siri", "manual", usuario_de(user), f"Redistribución {e}" + (" (descontinuados)" if body.modo_descontinuados else "")) as reg:
        fechas = None
        if body.refrescar_fechas:
            progreso.avance("Leyendo de Siesa la fecha de última entrada (periodo de gracia)…")
            try:
                fechas = refrescar_fechas_entrada(e)
            except Exception as ex:
                log.exception("No se pudo leer la fecha de ultima entrada de Siesa")
                fechas = {"ok": False, "error": str(ex)[:200]}
        p["fechas_entrada"] = fechas
        with pg.begin() as c:
            cid = c.execute(text("INSERT INTO ddmrp.siri_corrida (empresa, ejecucion_id, usuario, parametros) VALUES (:e, :x, :u, CAST(:p AS jsonb)) RETURNING id"),
                            {"e": e, "x": eid, "u": usuario_de(user), "p": json.dumps(p, default=str)}).scalar_one()
        progreso.avance("Calculando la redistribución con el motor Rust…")
        try:
            out = subprocess.run([settings.core_bin, "--modo", "siri", "--corrida-id", str(cid)],
                                 env={**os.environ, "DATABASE_URL": settings.pg_dsn}, capture_output=True, text=True, timeout=600, check=True)
            res = json.loads(out.stdout.strip().splitlines()[-1])
        except Exception as ex:
            msg = (getattr(ex, "stderr", None) or str(ex))[-500:]
            with pg.begin() as c:
                c.execute(text("UPDATE ddmrp.siri_corrida SET estado = 'error', fin = now(), mensaje = :m WHERE id = :i"), {"m": msg, "i": cid})
            raise HTTPException(500, f"SIRI falló: {msg.strip().splitlines()[-1] if msg.strip() else msg}")
        with pg.begin() as c:
            c.execute(text("UPDATE ddmrp.siri_corrida SET estado = 'ok', fin = now() WHERE id = :i"), {"i": cid})
        reg.resumen = {"corrida": cid, **res, "fechas_entrada": fechas}
        reg.mensaje = f"Corrida SIRI {cid}: {res.get('traslados', 0)} traslados"
    return {"corrida_id": cid, **res, "fechas_entrada": fechas}


# ---------------------------------------------------------------- consultar
def _corrida(c, cid: int, user) -> dict:
    r = c.execute(text("SELECT id, empresa, ejecucion_id, fecha_corte, inicio, fin, estado, usuario, parametros, kpis, mensaje FROM ddmrp.siri_corrida WHERE id = :i"), {"i": cid}).mappings().first()
    if not r:
        raise HTTPException(404, "No existe esa corrida SIRI")
    _emp(r["empresa"], user)
    return dict(r)


@router.get("/corridas")
def corridas(empresa: str, user=Depends(requiere("ver_siri", "correr_siri"))):
    e = _emp(empresa, user)
    with pg.connect() as c:
        return [dict(r) for r in c.execute(text(
            "SELECT id, ejecucion_id, inicio, fin, estado, usuario, mensaje, (parametros->>'modo_descontinuados')::bool AS modo_descontinuados, "
            "(kpis->>'total_costo_gestionado_cop')::float8 AS gestionado, (kpis->>'costo_redistribuido_tiendas_cop')::float8 AS redistribuido "
            "FROM ddmrp.siri_corrida WHERE empresa = :e ORDER BY id DESC LIMIT 30"), {"e": e}).mappings()]


SQL_TRASLADOS = """
SELECT t.*, mi.descripcion, mi.categoria AS laboratorio,
       bo.descripcion AS nombre_origen, bo.ciudad AS ciudad_origen, bo.zona_comercial AS zona_origen, bo.lat::float8 AS lat_origen, bo.lng::float8 AS lng_origen,
       bd.descripcion AS nombre_destino, bd.ciudad AS ciudad_destino, bd.zona_comercial AS zona_destino, bd.lat::float8 AS lat_destino, bd.lng::float8 AS lng_destino,
       (t.unidades * COALESCE(t.costo_unitario, 0))::float8 AS valor
FROM ddmrp.siri_traslado t
JOIN ddmrp.siri_corrida sc ON sc.id = t.corrida_id
LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = sc.empresa AND mi.producto_id = t.producto_id
LEFT JOIN ddmrp.abast_bitacora bo ON bo.empresa = sc.empresa AND bo.bodega_id = t.origen
LEFT JOIN ddmrp.abast_bitacora bd ON bd.empresa = sc.empresa AND bd.bodega_id = t.destino
WHERE t.corrida_id = :i"""

SQL_PROTEGIDOS = """
SELECT p.*, mi.descripcion, mi.categoria AS laboratorio, b.descripcion AS nombre_tienda, b.ciudad, (p.unidades * COALESCE(p.costo_unitario, 0))::float8 AS valor
FROM ddmrp.siri_protegido p JOIN ddmrp.siri_corrida sc ON sc.id = p.corrida_id
LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = sc.empresa AND mi.producto_id = p.producto_id
LEFT JOIN ddmrp.abast_bitacora b ON b.empresa = sc.empresa AND b.bodega_id = p.bodega_id
WHERE p.corrida_id = :i"""


def _num(r: dict) -> dict:
    from decimal import Decimal
    return {k: (float(v) if isinstance(v, Decimal) else v) for k, v in r.items()}


def traslados_de(c, cid: int) -> list[dict]:
    return [_num(dict(r)) for r in c.execute(text(SQL_TRASLADOS + " ORDER BY t.tipo, t.origen, t.destino, t.producto_id"), {"i": cid}).mappings()]


def protegidos_de(c, cid: int) -> list[dict]:
    return [_num(dict(r)) for r in c.execute(text(SQL_PROTEGIDOS + " ORDER BY p.motivo, p.bodega_id, p.producto_id"), {"i": cid}).mappings()]


@router.get("/corridas/{cid}")
def corrida(cid: int, user=Depends(requiere("ver_siri", "correr_siri"))):
    with pg.connect() as c:
        r = _corrida(c, cid, user)
        rutas = [_num(dict(x)) for x in c.execute(text(
            "SELECT t.origen, t.destino, bo.descripcion AS nombre_origen, bd.descripcion AS nombre_destino, bo.ciudad AS ciudad_origen, bd.ciudad AS ciudad_destino, "
            "bo.lat::float8 lat_o, bo.lng::float8 lng_o, bd.lat::float8 lat_d, bd.lng::float8 lng_d, max(t.distancia_km)::float8 AS km, "
            "count(DISTINCT t.producto_id) AS referencias, sum(t.unidades) AS unidades, sum(t.unidades * COALESCE(t.costo_unitario, 0))::float8 AS valor, "
            "bool_or(t.tipo = 'PRORRATEO') AS prorrateo "
            "FROM ddmrp.siri_traslado t JOIN ddmrp.siri_corrida sc ON sc.id = t.corrida_id "
            "LEFT JOIN ddmrp.abast_bitacora bo ON bo.empresa = sc.empresa AND bo.bodega_id = t.origen "
            "LEFT JOIN ddmrp.abast_bitacora bd ON bd.empresa = sc.empresa AND bd.bodega_id = t.destino "
            "WHERE t.corrida_id = :i AND t.tipo IN ('TIENDA_TIENDA', 'CONSOLIDADO', 'PRORRATEO') "
            "GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 10 ORDER BY valor DESC"), {"i": cid}).mappings()]
        tiendas = [_num(dict(x)) for x in c.execute(text(
            "WITH m AS (SELECT origen AS b, sum(unidades * COALESCE(costo_unitario, 0)) AS sale, 0::numeric AS entra FROM ddmrp.siri_traslado WHERE corrida_id = :i GROUP BY 1 "
            "  UNION ALL SELECT destino, 0, sum(unidades * COALESCE(costo_unitario, 0)) FROM ddmrp.siri_traslado WHERE corrida_id = :i AND tipo IN ('TIENDA_TIENDA','CONSOLIDADO','PRORRATEO') GROUP BY 1) "
            "SELECT m.b AS bodega_id, b.descripcion, b.ciudad, b.zona_comercial, b.lat::float8 lat, b.lng::float8 lng, sum(m.sale)::float8 AS sale, sum(m.entra)::float8 AS entra "
            "FROM m JOIN ddmrp.siri_corrida sc ON sc.id = :i LEFT JOIN ddmrp.abast_bitacora b ON b.empresa = sc.empresa AND b.bodega_id = m.b GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY sale DESC"), {"i": cid}).mappings()]
        por_tipo = [_num(dict(x)) for x in c.execute(text(
            "SELECT tipo, sum(unidades) AS unidades, sum(unidades * COALESCE(costo_unitario, 0))::float8 AS valor, count(*) AS lineas FROM ddmrp.siri_traslado WHERE corrida_id = :i GROUP BY 1"), {"i": cid}).mappings()]
    return {**r, "rutas": rutas, "tiendas": tiendas, "por_tipo": por_tipo}


@router.get("/corridas/{cid}/traslados")
def traslados(cid: int, user=Depends(requiere("ver_siri", "correr_siri"))):
    with pg.connect() as c:
        _corrida(c, cid, user)
        return traslados_de(c, cid)


@router.get("/corridas/{cid}/protegidos")
def protegidos(cid: int, user=Depends(requiere("ver_siri", "correr_siri"))):
    with pg.connect() as c:
        _corrida(c, cid, user)
        return protegidos_de(c, cid)


@router.get("/corridas/{cid}/excel")
def excel(cid: int, user=Depends(requiere("ver_siri", "correr_siri"))):
    from ..siri_excel import consolidado
    with pg.connect() as c:
        r = _corrida(c, cid, user)
        data = consolidado(r, traslados_de(c, cid), protegidos_de(c, cid))
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="SIRI_{r["empresa"]}_{cid}.xlsx"'})


@router.get("/corridas/{cid}/matrices")
def matrices(cid: int, user=Depends(requiere("ver_siri", "correr_siri"))):
    """ZIP con la matriz de sobre stock de cada tienda que envia (formato del archivo de redistribucion por tienda)."""
    from ..siri_excel import matrices_zip
    with pg.connect() as c:
        r = _corrida(c, cid, user)
        data = matrices_zip(r, traslados_de(c, cid))
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="SIRI_matrices_{r["empresa"]}_{cid}.zip"'})


@router.get("/corridas/{cid}/matriz/{bodega}")
def matriz_tienda(cid: int, bodega: str, user=Depends(requiere("ver_siri", "correr_siri"))):
    """Matriz de sobre stock de UNA tienda de origen (para solicitudes puntuales): sus referencias, a quien manda cada una y las guias."""
    from ..siri_excel import matriz_tienda as _matriz
    with pg.connect() as c:
        r = _corrida(c, cid, user)
        todos = traslados_de(c, cid)
    ts = [t for t in todos if t["origen"] == bodega]
    if not ts:
        raise HTTPException(404, f"{bodega} no envía nada en la corrida {cid}")
    return Response(_matriz(r, bodega, ts, todos), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="Sobre_Stock_{bodega}_SIRI{cid}.xlsx"'})
