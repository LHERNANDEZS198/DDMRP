"""Seguimiento de los despachos enviados a Siesa: de cada RIT (uno por tienda) hasta que se entrega.

  RIT (Siesa, se halla por la referencia DDMRPD000012)  ->  traslado CTS (Siesa: t441 -> t470 -> t350, el mismo vinculo que usa logistica_seguimiento.php)
  CTS  ->  estado en la app de logistica (ChaTest: /logistica/api/external/pedido/, solo lee su base: escaneo, despacho, guia y entrega de la transportadora)

DDMRP CONSULTA (la app de logistica no empuja nada) y guarda el ultimo estado en ddmrp.despacho_seguimiento; el modal lo lee de ahi y se refresca al abrir el detalle o con el boton.
Solo lectura sobre Siesa y sobre logistica. Etapas: 0 RIT creado, 1 sin escanear, 2 escaneando, 3 despachado, 4 en transito, 5 entregado (-1: todavia no hay RIT). «Novedad» es una marca aparte.
Hasta aqui llega: no se mira si la tienda ya recibio en Siesa."""
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from sqlalchemy import bindparam, text
from . import conexiones
from .config import settings
from .db import pg, siesa_engine

log = logging.getLogger("seguimiento_despacho")
TIPO_TRASLADO = "CTS"          # tipo de documento del traslado que genera la requisicion (el que busca logistica_seguimiento.php)
ETAPAS = {-1: "Sin RIT", 0: "RIT creado", 1: "Sin escanear", 2: "Escaneando", 3: "Despachado", 4: "En tránsito", 5: "Entregado"}
MINUTOS_VIGENTE = 10           # el modal vuelve a consultar si lo guardado es mas viejo que esto (y aun hay algo sin entregar)

SQL_RIT = text("""SELECT d.f440_rowid AS rowid, RTRIM(d.f440_id_co) AS co, RTRIM(d.f440_id_tipo_docto) AS tipo, d.f440_consec_docto AS consec,
                         d.f440_fecha_ts_creacion AS fecha, RTRIM(b.f150_id) AS bodega
                  FROM t440_docto_req_int d LEFT JOIN t150_mc_bodegas b ON b.f150_rowid = d.f440_rowid_bodega_ent
                  WHERE d.f440_id_cia = :cia AND d.f440_referencia = :ref AND d.f440_ind_estado <> 9""")
SQL_RIT_NOTAS = text(SQL_RIT.text.replace("d.f440_referencia = :ref", "d.f440_notas LIKE :ref"))
# el traslado de cada RIT: misma cadena que el PHP (CTS -> t450/t470 -> t441 -> t440); las anuladas (ind_estado = 2) no cuentan
SQL_CTS = text("""SELECT r.f441_rowid_docto_req_int AS rit_rowid, RTRIM(enc.f350_id_tipo_docto) AS tipo, enc.f350_consec_docto AS consec,
                         MIN(enc.f350_fecha_ts_creacion) AS fecha, SUM(det.f470_cant_base) AS unidades
                  FROM t441_movto_req_int r
                  JOIN t470_cm_movto_invent det ON det.f470_rowid_movto_req_int = r.f441_rowid
                  JOIN t350_co_docto_contable enc ON enc.f350_rowid = det.f470_rowid_docto
                  JOIN t450_cm_docto_invent e2 ON e2.f450_rowid_docto = enc.f350_rowid
                  WHERE r.f441_rowid_docto_req_int IN :rowids AND enc.f350_ind_estado <> 2 AND enc.f350_id_tipo_docto = :tipo
                  GROUP BY r.f441_rowid_docto_req_int, enc.f350_id_tipo_docto, enc.f350_consec_docto""").bindparams(bindparam("rowids", expanding=True))


def _iso(v) -> str | None:
    return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v else None)


def _fecha(s):
    """Texto ISO de la app de logistica -> datetime (None si no viene o no se entiende)."""
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def etapa_de(p: dict | None) -> tuple[int, bool, dict]:
    """(etapa, novedad, datos) de un pedido de la app de logistica (None = el traslado todavia no esta en la app). La ultima guia que reporto la transportadora manda sobre las anteriores
    (un pedido puede salir con varias, como RIT637: una devuelta y otra entregada)."""
    if not p:
        return 1, False, {}
    ext = [s for s in (p.get("seguimiento_externo") or []) if (s.get("estado") or "") != "anulado"]
    ult = max(ext, key=lambda s: s.get("fecha_status") or s.get("actualizado_en") or "", default=None)
    datos = {"cajas_esc": p.get("cajas_escaneadas") or 0, "cajas_tot": p.get("total_cajas") or 0, "transportadora": (ult or {}).get("transportadora") or p.get("transportadora") or "",
             "guia": (ult or {}).get("guia") or p.get("guia_pedido") or "", "fecha_despacho": _fecha(p.get("fecha_despacho")),
             "fecha_entrega": _fecha(p.get("entrega_at")) or _fecha((ult or {}).get("fecha_entrega")) or (_fecha((ult or {}).get("fecha_status")) if (ult or {}).get("estado") == "entregado" else None),
             "estado_txt": (ult or {}).get("status_operador") or p.get("estado_display") or ""}
    est_ult = (ult or {}).get("estado") or ""
    novedad = p.get("estado") == "novedad" or est_ult in ("novedad", "devuelto")
    if p.get("entrega_at") or p.get("estado") == "entregado" or any((x.get("estado") or "") == "entregado" for x in ext):     # una guia entregada basta: una novedad posterior solo queda marcada
        return 5, novedad, datos
    if est_ult in ("en_transito", "en_reparto", "novedad", "devuelto"):
        return 4, novedad, datos
    if p.get("despachado") or p.get("estado") == "despachado" or est_ult:
        return 3, novedad, datos
    if (p.get("cajas_escaneadas") or 0) > 0:
        return 2, novedad, datos
    return 1, novedad, datos


def _consultar_pedido(base: str, token: str, cts: str, empresa: str) -> dict | None:
    """Pedido del traslado en la app de logistica; None si no existe todavia (404). Cualquier otro fallo sube como excepcion."""
    b = base.rstrip("/")
    if "/external/pedido" not in b:      # acepta la URL base (https://host) o el endpoint completo, como se configura en cn.php del PHP
        b += "/logistica/api/external/pedido"
    url = f"{b}/?" + urllib.parse.urlencode({"q": cts, "empresa": empresa})
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            return (json.loads(r.read().decode() or "{}") or {}).get("pedido")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            try:      # 404 de "no existe el pedido" trae JSON {found:false}; un 404 con HTML es que la URL esta mal
                if "found" in json.loads(e.read().decode() or "{}"):
                    return None
            except ValueError:
                pass
            raise RuntimeError(f"HTTP 404 en {url.split('?')[0]} (revisa la URL)") from e
        raise RuntimeError(f"HTTP {e.code} {e.reason}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"sin conexión con {b}: {e.reason}") from e


def actualizar(envio_id: int) -> dict:
    """Consulta Siesa y la app de logistica y deja guardado el progreso del envio. Devuelve lo mismo que leer()."""
    avisos: list[str] = []
    with pg.connect() as c:
        e = c.execute(text("SELECT id, empresa, referencia, estado FROM ddmrp.despacho_envio WHERE id = :i"), {"i": envio_id}).mappings().first()
        if not e:
            return {"actualizado": None, "avisos": ["No existe ese envío"], "tiendas": [], "resumen": {}}
        tiendas = [r[0] for r in c.execute(text("SELECT DISTINCT bodega_id FROM ddmrp.despacho_envio_linea WHERE envio_id = :i"), {"i": envio_id}).all()]
    emp = e["empresa"]; filas: list[dict] = []
    db = settings.siesa_db_s if emp == "21" else settings.siesa_db
    if e["estado"] != "creada":
        avisos.append("El envío todavía no está creado en Siesa: no hay RIT que seguir.")
    elif not (settings.siesa_host and db):
        avisos.append("Siesa no está configurado: no se puede buscar el RIT.")
    else:
        try:
            with siesa_engine(db).connect() as cn:
                try:
                    rits = [dict(r) for r in cn.execute(SQL_RIT, {"cia": settings.siesa_cia, "ref": e["referencia"]}).mappings()]
                except Exception:     # noqa: BLE001   (si la columna de referencia no existe con ese nombre, la referencia tambien va en las notas del documento)
                    cn.rollback()
                    rits = [dict(r) for r in cn.execute(SQL_RIT_NOTAS, {"cia": settings.siesa_cia, "ref": f"%{e['referencia']}%"}).mappings()]
                cts = [dict(r) for r in cn.execute(SQL_CTS, {"rowids": [r["rowid"] for r in rits], "tipo": TIPO_TRASLADO}).mappings()] if rits else []
        except Exception as ex:     # noqa: BLE001
            log.warning("Seguimiento de despacho %s: Siesa no respondio: %s", envio_id, ex)
            avisos.append(f"No se pudo consultar Siesa ({str(ex)[:120]})")
            rits, cts = [], []
        por_rit: dict[int, list[dict]] = {}
        for t in cts:
            por_rit.setdefault(t["rit_rowid"], []).append(t)
        # estado de cada traslado en la app de logistica (en paralelo: son consultas cortas a su base)
        base, token = conexiones.logistica_url(), conexiones.logistica_token()
        pedidos: dict[str, dict | None] = {}
        if cts and not (base and token):
            avisos.append("Falta la conexión con Logística (Reglas de compras > Conexión con Logística): se muestra solo hasta el traslado en Siesa.")
        elif cts:
            nombres = sorted({f"{t['tipo']}{t['consec']}" for t in cts})
            def uno(n: str):
                try:
                    return n, _consultar_pedido(base, token, n, emp), None
                except Exception as ex:     # noqa: BLE001
                    return n, None, (str(ex) or ex.__class__.__name__)[:160]
            with ThreadPoolExecutor(max_workers=8) as ex:
                fallas = 0; primer = ""
                for n, p, err in ex.map(uno, nombres):
                    pedidos[n] = p
                    if err:
                        fallas += 1; primer = primer or f"{n}: {err}"; pedidos[n] = {"_error": err}
                        log.warning("Seguimiento de despacho %s: Logística falló en %s: %s", envio_id, n, err)
            if fallas:
                avisos.append(f"{fallas} traslado(s) no se pudieron consultar en Logística; se conserva «sin escanear» hasta la próxima actualización. Primer error — {primer}")
        for r in rits:
            rit = f"{r['tipo']}{r['consec']}"
            lista = por_rit.get(r["rowid"], [])
            if not lista:
                filas.append({"bodega_id": r["bodega"] or "", "rit": rit, "rit_co": r["co"], "rit_fecha": r["fecha"], "cts": "", "cts_fecha": None, "uds_cts": 0, "etapa": 0, "novedad": False})
            for t in lista:
                n = f"{t['tipo']}{t['consec']}"; p = pedidos.get(n)
                et, nov, d = etapa_de(None if (p or {}).get("_error") else p)
                filas.append({"bodega_id": r["bodega"] or "", "rit": rit, "rit_co": r["co"], "rit_fecha": r["fecha"], "cts": n, "cts_fecha": t["fecha"], "uds_cts": float(t["unidades"] or 0),
                              "etapa": et, "novedad": nov, **d})
    with pg.begin() as c:
        c.execute(text("DELETE FROM ddmrp.despacho_seguimiento WHERE envio_id = :i"), {"i": envio_id})
        for f in filas:
            c.execute(text("""INSERT INTO ddmrp.despacho_seguimiento (envio_id, bodega_id, rit, rit_co, rit_fecha, cts, cts_fecha, uds_cts, etapa, novedad, cajas_esc, cajas_tot, transportadora, guia, fecha_despacho, fecha_entrega, estado_txt)
                              VALUES (:i, :b, :rit, :co, :rf, :cts, :cf, :u, :et, :nov, :ce, :ct, :tr, :g, :fd, :fe, :tx)
                              ON CONFLICT (envio_id, bodega_id, rit, cts) DO UPDATE SET etapa = EXCLUDED.etapa, novedad = EXCLUDED.novedad, actualizado = now()"""),
                      {"i": envio_id, "b": f["bodega_id"], "rit": f["rit"], "co": f["rit_co"], "rf": f["rit_fecha"], "cts": f["cts"], "cf": f["cts_fecha"], "u": f["uds_cts"], "et": f["etapa"], "nov": f["novedad"],
                       "ce": f.get("cajas_esc"), "ct": f.get("cajas_tot"), "tr": f.get("transportadora"), "g": f.get("guia"), "fd": f.get("fecha_despacho"), "fe": f.get("fecha_entrega"), "tx": f.get("estado_txt")})
        c.execute(text("UPDATE ddmrp.despacho_envio SET seguimiento_fecha = now() WHERE id = :i"), {"i": envio_id})
    return leer(envio_id, avisos)


def leer(envio_id: int, avisos: list[str] | None = None) -> dict:
    """Progreso guardado: una fila por tienda (con su RIT y sus traslados) y el resumen por etapa. `vigente` = lo guardado es reciente o ya no hay nada por seguir."""
    with pg.connect() as c:
        e = c.execute(text("SELECT estado, seguimiento_fecha FROM ddmrp.despacho_envio WHERE id = :i"), {"i": envio_id}).mappings().first() or {}
        uds = {r[0]: float(r[1]) for r in c.execute(text("SELECT bodega_id, SUM(cantidad) FROM ddmrp.despacho_envio_linea WHERE envio_id = :i GROUP BY 1"), {"i": envio_id}).all()}
        rows = [dict(r) for r in c.execute(text("SELECT * FROM ddmrp.despacho_seguimiento WHERE envio_id = :i ORDER BY bodega_id, rit, cts"), {"i": envio_id}).mappings()]
    por_t: dict[str, dict] = {}
    for b, u in uds.items():
        por_t[b] = {"bodega_id": b, "uds_enviadas": u, "rit": "", "rit_fecha": None, "cts": [], "etapa": -1, "novedad": False, "uds_traslado": 0.0}
    for r in rows:
        t = por_t.setdefault(r["bodega_id"], {"bodega_id": r["bodega_id"], "uds_enviadas": 0.0, "rit": "", "rit_fecha": None, "cts": [], "etapa": -1, "novedad": False, "uds_traslado": 0.0})
        t["rit"] = r["rit"]; t["rit_fecha"] = _iso(r["rit_fecha"])
        if r["cts"]:
            t["cts"].append({"cts": r["cts"], "unidades": float(r["uds_cts"] or 0), "etapa": r["etapa"], "etapa_txt": ETAPAS.get(r["etapa"], ""), "novedad": r["novedad"],
                             "cajas": f"{r['cajas_esc']}/{r['cajas_tot']}" if r["cajas_tot"] else "", "transportadora": r["transportadora"] or "", "guia": r["guia"] or "",
                             "fecha_despacho": _iso(r["fecha_despacho"]), "fecha_entrega": _iso(r["fecha_entrega"]), "estado_txt": r["estado_txt"] or ""})
            t["uds_traslado"] += float(r["uds_cts"] or 0)
        t["novedad"] = t["novedad"] or bool(r["novedad"])
        t["etapa"] = r["etapa"] if t["etapa"] == -1 else min(t["etapa"], r["etapa"])      # la tienda va tan avanzada como su traslado mas atrasado
    tiendas = sorted(por_t.values(), key=lambda t: t["bodega_id"])
    for t in tiendas:
        t["etapa_txt"] = ETAPAS.get(t["etapa"], "")
    resumen: dict[int, int] = {}
    for t in tiendas:
        resumen[t["etapa"]] = resumen.get(t["etapa"], 0) + 1
    f = e.get("seguimiento_fecha")
    pendiente = any(t["etapa"] < 5 for t in tiendas)
    vigente = bool(f) and (not pendiente or (datetime.now(timezone.utc) - f).total_seconds() < MINUTOS_VIGENTE * 60)
    return {"actualizado": _iso(f), "vigente": vigente, "avisos": avisos or [], "etapas": {str(k): v for k, v in ETAPAS.items()}, "resumen": {str(k): v for k, v in sorted(resumen.items())},
            "novedades": sum(1 for t in tiendas if t["novedad"]), "tiendas": tiendas, "creado_en_siesa": e.get("estado") == "creada"}
