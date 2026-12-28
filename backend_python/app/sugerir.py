"""Sugerir abastecimiento (nucleo): zonas del usuario en reloj, alta automatica de vendedoras y paso de lo aprobado a la matriz de despacho.

Flujo: una vendedora (entra por reloj) ve las tiendas activas cuya «zona_reloj» (bitacora) esta entre sus zonas de reloj (tabla Usuarios_Zonas) y sugiere cantidades; quien tenga
el permiso «aprobar_abastecimiento» las aprueba (puede cambiar la cantidad) o rechaza. Lo aprobado se vuelve una fila APROBADA de la matriz de despacho (la de esa tienda e item
en la ultima corrida) con la cantidad aprobada, UNA sola vez: al marcarse ENVIADA la linea queda «despachada» y no vuelve a salir. Las filas de la matriz se rehacen en cada corrida
del motor, por eso `aplicar` se llama de nuevo al terminar el motor mientras la linea no se haya despachado."""
import logging, threading, time
from datetime import date
from sqlalchemy import text
from .config import settings
from .db import pg, mysql_engine

log = logging.getLogger("sugerir")

# lo que reloj dice de la empresa del empleado -> empresa del DDMRP (20 = Funat, 21 = Stores en los codigos de Siesa)
EMPRESA_RELOJ = {"20": "05", "05": "05", "5": "05", "funat": "05", "21": "21", "stores": "21", "store": "21"}
PERFIL_VENDEDORA = "vendedora"


def norm_zona(z) -> str:
    s = str(z or "").strip().upper()
    return s.zfill(2) if s.isdigit() and len(s) < 2 else s


_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()
TTL = 60


def _cedula(usuario_id: str) -> str:
    return str(usuario_id).replace(",", "").replace(".", "").strip()


def zonas_de(usuario_id: str) -> dict:
    """{'zonas': [...], 'empresa': '05'|'21'|None, 'ok': bool} desde reloj (se recuerda 60 s). `ok` = False si reloj no respondio: no es lo mismo que «sin zonas»."""
    if not settings.auth_mysql_host or str(usuario_id).startswith(("prueba:", "prov:")):
        return {"zonas": [], "empresa": None, "ok": True}
    ahora = time.monotonic()
    with _lock:
        v = _cache.get(usuario_id)
    if v and ahora - v[0] < TTL:
        return v[1]
    ced = _cedula(usuario_id)
    try:
        with mysql_engine().connect() as c:
            zonas = sorted({norm_zona(r[0]) for r in c.execute(text(settings.auth_zonas_query), {"usuario": ced}) if r[0] is not None and str(r[0]).strip()})
            emp = None
            if settings.auth_empresa_query.strip():
                r = c.execute(text(settings.auth_empresa_query), {"usuario": ced}).first()
                if r and r[0] is not None:
                    emp = EMPRESA_RELOJ.get(str(r[0]).strip().lower(), "-")      # «-» = empleado de otra empresa (ej. GLA): no tiene tiendas en este DDMRP
        res = {"zonas": zonas, "empresa": emp, "ok": True}
    except Exception as e:      # noqa: BLE001  reloj caido o consulta mal configurada: se conserva lo ultimo que se supo
        log.warning("No se pudieron leer las zonas de %s en reloj: %s: %s", usuario_id, type(e).__name__, str(e)[:200])
        return v[1] if v else {"zonas": [], "empresa": None, "ok": False}
    with _lock:
        _cache[usuario_id] = (ahora, res)
    return res


def aprovisionar(usuario_id: str, nombre: str) -> bool:
    """Al entrar por reloj: si el usuario aun no existe en esta app y reloj le asigna zonas, queda registrado con el perfil Vendedora (solo ve «Sugerir abastecimiento»).
    Nunca toca a un usuario que ya existe (ni reactiva a uno que un administrador desactivo). True = se creo."""
    if str(usuario_id).startswith(("prueba:", "prov:")):
        return False
    with pg.connect() as c:
        if c.execute(text("SELECT 1 FROM ddmrp.usuario WHERE usuario_id = :u"), {"u": usuario_id}).first():
            return False
    z = zonas_de(usuario_id)
    if not z["zonas"] or z["empresa"] == "-":
        return False
    with pg.begin() as c:
        if not c.execute(text("SELECT 1 FROM ddmrp.perfil WHERE perfil_id = :p"), {"p": PERFIL_VENDEDORA}).first():
            return False
        n = c.execute(text("INSERT INTO ddmrp.usuario (usuario_id, nombre, perfil_id, activo, empresas, actualizado) VALUES (:u, :n, :p, true, :e, now()) ON CONFLICT DO NOTHING"),
                      {"u": usuario_id, "n": (nombre or usuario_id)[:120], "p": PERFIL_VENDEDORA, "e": [z["empresa"]] if z["empresa"] in ("05", "21") else []}).rowcount
    if n:
        log.info("Vendedora registrada al entrar por reloj: %s (zonas %s)", usuario_id, ",".join(z["zonas"]))
    return bool(n)


def tiendas_de(c, usuario_id: str) -> list[dict]:
    """Tiendas activas que la vendedora puede ver: las de la bitacora cuya zona_reloj esta entre sus zonas (y de su empresa si reloj la dice).
    Un usuario «Ver como perfil» (prueba:*) ve las tiendas que se le dieron en el alcance."""
    if str(usuario_id).startswith("prueba:"):
        r = c.execute(text("""SELECT b.empresa, b.bodega_id, COALESCE(NULLIF(btrim(b.descripcion), ''), b.bodega_id) AS nombre, b.zona_reloj AS zona
                              FROM ddmrp.abast_bitacora b JOIN ddmrp.usuario u ON u.usuario_id = :u
                              WHERE COALESCE(b.activa, 1) = 1 AND (cardinality(u.bodegas) = 0 OR b.bodega_id = ANY(u.bodegas))
                                AND (cardinality(u.empresas) = 0 OR b.empresa = ANY(u.empresas)) ORDER BY b.empresa, b.bodega_id"""), {"u": usuario_id})
        return [dict(x) for x in r.mappings()]
    z = zonas_de(usuario_id)
    if not z["zonas"]:
        return []
    r = c.execute(text("""SELECT b.empresa, b.bodega_id, COALESCE(NULLIF(btrim(b.descripcion), ''), b.bodega_id) AS nombre, b.zona_reloj AS zona
                          FROM ddmrp.abast_bitacora b
                          WHERE COALESCE(b.activa, 1) = 1 AND upper(btrim(b.zona_reloj)) = ANY(:z) AND (CAST(:e AS text) IS NULL OR b.empresa = :e)
                            AND NOT EXISTS (SELECT 1 FROM ddmrp.maestro_cedi mc WHERE mc.empresa = b.empresa AND mc.bodega_id = b.bodega_id)
                          ORDER BY b.empresa, b.bodega_id"""), {"z": z["zonas"], "e": z["empresa"]})
    return [dict(x) for x in r.mappings()]


# ---------------------------------------------------------------- hacia la matriz de despacho
def _ultima(c, empresa: str):
    return c.execute(text("SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado = 'ok' AND empresa = :e"), {"e": empresa}).scalar()


def aplicar(c, empresa: str, eid: int | None = None) -> dict:
    """Pasa a la matriz lo aprobado y aun no despachado: la fila (tienda, item) de la corrida `eid` (la ultima si no se da) queda APROBADA con la cantidad aprobada.
    - fila PENDIENTE: pasa a APROBADA con esa cantidad (el numero de la solicitud reemplaza al sugerido: es lo que el aprobador reviso).
    - fila ya APROBADA por otro camino: la cantidad de la solicitud se SUMA.
    - fila ENVIADA (hoy ya salio algo): la solicitud espera a la proxima corrida; no se toca lo enviado.
    - sin fila (el item ya no esta en la corrida): espera.
    Es idempotente: una linea ya aplicada a esta corrida no se vuelve a sumar. Debe llamarse dentro de una transaccion (usa `c`)."""
    eid = eid or _ultima(c, empresa)
    if not eid:
        return {"aplicadas": 0, "esperan": 0}
    # lo que se aplico a una corrida anterior y no se despacho vuelve a quedar pendiente de aplicar (las filas se rehacen en cada corrida)
    c.execute(text("""UPDATE ddmrp.solicitud_abast_linea l SET aplicada_ejecucion = NULL FROM ddmrp.solicitud_abast s
                      WHERE s.id = l.solicitud_id AND s.empresa = :e AND l.estado = 'aprobada' AND l.aplicada_ejecucion IS NOT NULL AND l.aplicada_ejecucion <> :x"""), {"e": empresa, "x": eid})
    # una aplicada a ESTA corrida cuya fila ya no esta APROBADA ni ENVIADA (la desaprobaron en la matriz) tambien vuelve a aplicarse
    c.execute(text("""UPDATE ddmrp.solicitud_abast_linea l SET aplicada_ejecucion = NULL FROM ddmrp.solicitud_abast s
                      WHERE s.id = l.solicitud_id AND s.empresa = :e AND l.estado = 'aprobada' AND l.aplicada_ejecucion = :x
                        AND NOT EXISTS (SELECT 1 FROM ddmrp.sugerencias_envio g WHERE g.ejecucion_id = :x AND g.empresa = s.empresa AND g.bodega_id = s.bodega_id
                                        AND g.producto_id = l.producto_id AND g.estado IN ('APROBADA', 'ENVIADA'))"""), {"e": empresa, "x": eid})
    grupos = c.execute(text("""SELECT s.bodega_id, l.producto_id, sum(l.cantidad_aprobada)::float8 AS q, array_agg(l.id) AS ids
                               FROM ddmrp.solicitud_abast_linea l JOIN ddmrp.solicitud_abast s ON s.id = l.solicitud_id
                               WHERE s.empresa = :e AND l.estado = 'aprobada' AND l.aplicada_ejecucion IS NULL AND l.cantidad_aprobada > 0
                               GROUP BY s.bodega_id, l.producto_id"""), {"e": empresa}).all()
    ok = espera = 0
    for bodega, prod, q, ids in grupos:
        f = c.execute(text("""SELECT estado::text, COALESCE(cantidad_aprobada, 0)::float8, cantidad_sugerida::float8, COALESCE(cantidad_necesaria, 0)::float8
                              FROM ddmrp.sugerencias_envio WHERE ejecucion_id = :x AND empresa = :e AND bodega_id = :b AND producto_id = :p FOR UPDATE"""),
                      {"x": eid, "e": empresa, "b": bodega, "p": prod}).first()
        if not f or f[0] == "ENVIADA":
            espera += 1
            continue
        nueva = q + (f[1] if f[0] == "APROBADA" else 0.0)
        # la matriz solo lista filas con sugerido o necesidad > 0: si ambos son 0 la fila quedaria oculta, asi que se deja el numero pedido como sugerido
        c.execute(text("""UPDATE ddmrp.sugerencias_envio SET estado = 'APROBADA'::ddmrp.estado_sugerencia, cantidad_aprobada = :q,
                                 cantidad_sugerida = CASE WHEN cantidad_sugerida > 0 OR COALESCE(cantidad_necesaria, 0) > 0 THEN cantidad_sugerida ELSE :q END,
                                 aprobado_por = 'Solicitud de abastecimiento', aprobado_en = now()
                          WHERE ejecucion_id = :x AND empresa = :e AND bodega_id = :b AND producto_id = :p"""),
                  {"q": nueva, "x": eid, "e": empresa, "b": bodega, "p": prod})
        c.execute(text("UPDATE ddmrp.solicitud_abast_linea SET aplicada_ejecucion = :x WHERE id = ANY(:i)"), {"x": eid, "i": list(ids)})
        ok += 1
    return {"aplicadas": ok, "esperan": espera}


def sincronizar_despacho(c, empresa: str, eid: int | None = None) -> int:
    """Llamar despues de marcar filas ENVIADA (o de devolverlas a APROBADA): la linea cuya fila quedo ENVIADA pasa a «despachada» (sale una sola vez) y, si la fila se
    reabrio, vuelve a «aprobada». Devuelve cuantas lineas cambiaron. Nunca debe romper el despacho: se ejecuta en un savepoint y un fallo solo se registra."""
    try:
        with c.begin_nested():
            eid = eid or _ultima(c, empresa)
            if not eid:
                return 0
            a = c.execute(text("""UPDATE ddmrp.solicitud_abast_linea l SET estado = 'despachada', despachada_en = now() FROM ddmrp.solicitud_abast s
                                  WHERE s.id = l.solicitud_id AND s.empresa = :e AND l.estado = 'aprobada' AND l.aplicada_ejecucion = :x
                                    AND EXISTS (SELECT 1 FROM ddmrp.sugerencias_envio g WHERE g.ejecucion_id = :x AND g.empresa = s.empresa AND g.bodega_id = s.bodega_id
                                                AND g.producto_id = l.producto_id AND g.estado = 'ENVIADA')"""), {"e": empresa, "x": eid}).rowcount or 0
            b = c.execute(text("""UPDATE ddmrp.solicitud_abast_linea l SET estado = 'aprobada', despachada_en = NULL FROM ddmrp.solicitud_abast s
                                  WHERE s.id = l.solicitud_id AND s.empresa = :e AND l.estado = 'despachada' AND l.aplicada_ejecucion = :x
                                    AND NOT EXISTS (SELECT 1 FROM ddmrp.sugerencias_envio g WHERE g.ejecucion_id = :x AND g.empresa = s.empresa AND g.bodega_id = s.bodega_id
                                                    AND g.producto_id = l.producto_id AND g.estado = 'ENVIADA')"""), {"e": empresa, "x": eid}).rowcount or 0
            return a + b
    except Exception:       # noqa: BLE001
        log.exception("No se pudo sincronizar las solicitudes de abastecimiento con el despacho")
        return 0


# ---------------------------------------------------------------- clase i-abc de cada item en una tienda (la de Clasificacion, nivel tienda x item)
_cache_clase: dict = {}


def clase_items(empresa: str, bodega_id: str) -> dict[str, str]:
    """{producto_id: clase} de los items de una tienda (clasificacion ABC tienda x item sobre los ultimos 12 meses, como en Clasificacion). Se recuerda 10 minutos por corrida.
    Si no se puede calcular devuelve {} (la pantalla muestra «—»)."""
    try:
        from .routers import clasificacion as k
        with pg.connect() as c:
            ej = c.execute(text("SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado = 'ok' AND empresa = :e"), {"e": empresa}).scalar()
        clave = (ej, empresa, bodega_id)
        hit = _cache_clase.get(clave)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        mes_desde, _, dias = k._ventana(12)
        nuevo = k.cl.mes_nuevo(date.today(), 3)
        with pg.connect() as c:
            c.execute(text("SET LOCAL statement_timeout = 40000"))
            cortes = k._cortes_iv(c, empresa)
            uni = k._universo(c, {"id": "sugerir"}, mes_desde, permiso=("TRUE", {}))
            filas = k._filtrar(c, uni, empresa, bodega_id, None, None, None)
        items = k.cl.agregar(filas, "tienda_item")
        k.cl.calcular(items, dias)
        criterio = "margen"
        if items and not any(i["valor"] for i in items):
            criterio = "costo"
        k.cl.clasificar(items, criterio, 80, 95, nuevo, cortes, "pareto", 93.0)
        res = {i["producto_id"]: i["clase"] for i in items if i.get("clase")}
        if len(_cache_clase) >= 80:
            _cache_clase.pop(next(iter(_cache_clase)))
        _cache_clase[clave] = (time.time(), res)
        return res
    except Exception:       # noqa: BLE001  es un dato de apoyo: sin el, la pantalla sigue funcionando
        log.exception("No se pudo calcular la clase i-abc de %s/%s", empresa, bodega_id)
        return {}
