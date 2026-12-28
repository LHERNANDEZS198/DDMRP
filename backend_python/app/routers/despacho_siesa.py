"""Despachos a Siesa por el BPM: la requisicion inter-bodega (RIT) que hoy se baja como Excel, ahora tambien como plano de ancho fijo (0440/0441) que DDMRP entrega al BPM
(proceso despacho_siesa_process) y el BPM crea en Siesa por web service. Mismo patron de las ordenes de compra (routers/oc.py + routers/bpm_oc.py).

  UI (navegador):
    GET  /api/despacho/siesa/estado            -> si el envio por BPM esta encendido y configurado (la matriz muestra u oculta el boton)
    POST /api/despacho/siesa/enviar            -> arma los envios con lo APROBADO y los entrega al BPM
    GET  /api/despacho/siesa/envios            -> el modal «Despachos enviados a Siesa»
    GET  /api/despacho/siesa/envios/{id}       -> sus lineas
    POST /api/despacho/siesa/envios/{id}/reintentar
    GET/PUT /api/despacho/siesa/config         -> datos del documento (solicitante por defecto, tipo, bodega de salida...) editables en Reglas
  BPM (cabecera X-OC-Secret, ver routers/bpm_despacho.py): estado, plano vigente, detalle.

Un envio = un archivo: de todo el DIA (un documento por tienda dentro del archivo) o de una sola tienda (regla despacho_archivos). Cada envio tiene su consecutivo propio (el id) y su
referencia (f440_referencia = DDMRPD000012), que va en las notas del documento y es la llave anti-duplicados en Siesa. La aprobacion en el BPM va APAGADA por defecto (despacho_requiere_aprobacion).
Nada de esto envia si despacho_destino = 0 (solo archivo de Excel)."""
import json
import re
import urllib.error
import urllib.request
from datetime import date
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from .. import bitacora, conexiones, seguimiento_despacho, siesa_oc
from ..config import settings
from ..db import pg
from ..plano_siesa import MESES, armar_plano_rit, co_derivado, referencia_envio
from ..reglas_empresa import param
from ..sugerir import sincronizar_despacho as sincronizar_solicitudes
from ..rec_despacho import rec_primero
from ..security import exigir, requiere
from .despacho import ACTIVO, CON_CEDI, SIN_ENVIO, consumir_vectorizacion, tiendas_bajo_minimo

router = APIRouter(prefix="/despacho/siesa", tags=["despacho-siesa"])
EMPRESAS = ("05", "21")
ESTADOS_REINTENTO = ("borrador", "error", "incierta")     # incierta: el BPM consulta Siesa por la referencia antes de reenviar, nunca a ciegas

# Datos fijos del documento: (clave, titulo, ayuda). El valor sale de la UI (ddmrp.conexion, clave despacho_<campo>_<empresa>) y, si esta vacio, del .env (config.py).
CAMPOS = [
    ("solicitante", "Solicitante", "Solicitante por defecto de la empresa (f440_id_solicitante, máximo 5). Se usa solo si el usuario que envía no tiene el suyo en Usuarios."),
    ("tipo_docto", "Tipo de documento", "Tipo de la requisición en Siesa (RIT)."),
    ("bodega_salida", "Bodega de salida", "Bodega del CEDI de donde sale lo que se despacha (PT001)."),
    ("concepto", "Concepto", "607 = transferencias, 605 = transferencias en tránsito, 602 = salida."),
    ("clase_docto", "Clase de documento", "75 = requisiciones internas de transferencia."),
    ("estado", "Estado del documento", "1 = aprobado, 0 = en elaboración."),
    ("motivo", "Motivo del movimiento", "Código de motivo de la línea (01)."),
    ("unidad_medida", "Unidad de medida", "UND."),
    ("un_movto", "Unidad de negocio del movimiento", "12."),
    ("dias_entrega", "Días de entrega", "0 a 999."),
    ("referencia_prefijo", "Prefijo del consecutivo del envío", "Letras/números (máx. 14). La referencia queda prefijo + id de 6 dígitos (ej. DDMRPD000012) y va en las notas. Las OC de compras usan DDMRP + 5 dígitos: este debe ser distinto."),
]


def _defecto(campo: str, empresa: str) -> str:
    s = settings
    return str({"solicitante": s.plano_solicitante, "tipo_docto": s.plano_tipo_docto, "bodega_salida": s.siesa_cedi_bodega_s if empresa == "21" else s.plano_bodega_salida,
                "concepto": s.rit_concepto, "clase_docto": s.rit_clase_docto, "estado": s.rit_estado, "motivo": s.plano_motivo, "unidad_medida": s.plano_unidad_medida,
                "un_movto": s.plano_un_movto, "dias_entrega": s.plano_dias_entrega, "referencia_prefijo": s.rit_referencia_prefijo}[campo])


def _ui_todo() -> dict:
    try:
        with pg.connect() as c:
            return {k: (v or "").strip() for k, v in c.execute(text("SELECT clave, valor FROM ddmrp.conexion WHERE clave LIKE 'despacho\\_%'")).all()}
    except Exception:    # noqa: BLE001   (tabla aun no creada: se usa el .env)
        return {}


def solicitante_de(usuario_id: str | None, empresa: str) -> str:
    """Solicitante del documento: el del usuario que envia (Usuarios); si no tiene, el de la empresa (Reglas); si no, el del .env."""
    if usuario_id:
        try:
            with pg.connect() as c:
                s = (c.execute(text("SELECT solicitante FROM ddmrp.usuario WHERE usuario_id = :u"), {"u": usuario_id}).scalar() or "").strip()
            if s:
                return s
        except Exception:    # noqa: BLE001   (columna aun no creada)
            pass
    return cfg(empresa)["solicitante"]


def cfg(empresa: str) -> dict:
    """Datos del documento para la empresa: lo editado en la UI y, si esta vacio, el .env."""
    ui = _ui_todo()
    return {k: (ui.get(f"despacho_{k}_{empresa}") or _defecto(k, empresa)) for k, _, _ in CAMPOS}


@router.get("/config")
def ver_config(empresa: str, user=Depends(requiere("ver_despacho", "editar_reglas"))):
    if empresa not in EMPRESAS:
        raise HTTPException(400, "Empresa no válida (05 Funat, 21 Stores)")
    ui = _ui_todo()
    return [{"clave": k, "titulo": t, "ayuda": a, "valor": ui.get(f"despacho_{k}_{empresa}") or _defecto(k, empresa), "defecto": _defecto(k, empresa),
             "origen": "ui" if ui.get(f"despacho_{k}_{empresa}") else ".env"} for k, t, a in CAMPOS]


class ConfigIn(BaseModel):
    empresa: str
    valores: dict[str, str]          # vacio = vuelve a regir el .env


@router.put("/config")
def cambiar_config(b: ConfigIn, user=Depends(requiere("editar_reglas"))):
    if b.empresa not in EMPRESAS:
        raise HTTPException(400, "Empresa no válida (05 Funat, 21 Stores)")
    claves = {k for k, _, _ in CAMPOS}
    for k, v in b.valores.items():
        if k not in claves:
            raise HTTPException(400, f"Campo desconocido: {k}")
        v = (v or "").strip()
        if k == "solicitante" and (not v or len(v) > 5):
            raise HTTPException(400, "El solicitante es obligatorio y de máximo 5 caracteres")
        if k == "referencia_prefijo" and v and not re.fullmatch(r"[A-Za-z0-9]{1,14}", v):
            raise HTTPException(400, "El prefijo son 1 a 14 letras o números")
        if k in ("concepto", "clase_docto", "estado", "dias_entrega") and v and not v.isdigit():
            raise HTTPException(400, f"{k}: debe ser numérico")
        b.valores[k] = v
    with pg.begin() as c:
        for k, v in b.valores.items():
            llave = f"despacho_{k}_{b.empresa}"
            antes = c.execute(text("SELECT valor FROM ddmrp.conexion WHERE clave = :k"), {"k": llave}).scalar()
            if v:
                c.execute(text("INSERT INTO ddmrp.conexion (clave, valor, actualizado_por) VALUES (:k, :v, :u) ON CONFLICT (clave) DO UPDATE SET valor = EXCLUDED.valor, actualizado_por = EXCLUDED.actualizado_por, actualizado = now()"),
                          {"k": llave, "v": v, "u": user["nombre"]})
            else:
                c.execute(text("DELETE FROM ddmrp.conexion WHERE clave = :k"), {"k": llave})
            if (antes or "") != v:
                c.execute(text("INSERT INTO ddmrp.config_audit (tabla, llave, campo, valor_anterior, valor_nuevo, usuario) VALUES ('conexion', :k, 'valor', :a, :n, :u)"),
                          {"k": llave, "a": antes, "n": v, "u": user["nombre"]})
    return ver_config(b.empresa, user)


def _estado_envio(empresa: str) -> dict:
    with pg.connect() as c:
        destino = int(param(c, "despacho_destino", empresa, 0) or 0)
        aprob = int(param(c, "despacho_requiere_aprobacion", empresa, 0) or 0)
        archivos = int(param(c, "despacho_archivos", empresa, 1) or 1)
    bpm = bool(conexiones.bpm_url() and conexiones.bpm_secret())
    return {"destino_bpm": destino == 1, "bpm_configurado": bpm, "requiere_aprobacion": aprob == 1, "archivos": "tienda" if archivos == 2 else "dia",
            "listo": destino == 1 and bpm}


@router.get("/estado")
def estado(empresa: str, user=Depends(requiere("ver_despacho"))):
    if empresa not in EMPRESAS:
        raise HTTPException(400, "Empresa no válida (05 Funat, 21 Stores)")
    return _estado_envio(empresa)


# ---------------------------------------------------------------- armado del plano
def _lineas_envio(c, envio_id: int) -> list[tuple[str, str, str, float]]:
    return [(r[0], r[1] or co_derivado(r[0]), r[2], float(r[3])) for r in c.execute(
        text("SELECT bodega_id, id_co, producto_id, cantidad FROM ddmrp.despacho_envio_linea WHERE envio_id = :i ORDER BY bodega_id, producto_id"), {"i": envio_id}).all()]


def plano_de(envio_id: int, fecha: date | None = None) -> tuple[str, dict]:
    """Plano del envio con la fecha indicada (por defecto HOY en Colombia: Siesa exige que la fecha del documento sea la del sistema). Devuelve (plano, envio)."""
    with pg.connect() as c:
        e = c.execute(text("SELECT * FROM ddmrp.despacho_envio WHERE id = :i"), {"i": envio_id}).mappings().first()
        if not e:
            raise HTTPException(404, "No existe ese envío")
        lineas = _lineas_envio(c, envio_id)
    fecha = fecha or siesa_oc.hoy()
    try:
        plano = armar_plano_rit(cia=int(siesa_oc.cia_ws(e["empresa"]) or settings.siesa_cia), fecha=fecha, referencia=e["referencia"], notas=e["nota"] or "",
                                solicitante=(e.get("solicitante") or cfg(e["empresa"])["solicitante"]), bodega_salida=cfg(e["empresa"])["bodega_salida"], lineas=lineas, cfg=cfg(e["empresa"]))
    except ValueError as ex:
        raise HTTPException(400, str(ex)) from ex
    return plano, dict(e)


def _marcar(envio_id: int, estado: str, mensaje: str, **extra) -> None:
    sets, p = ["estado = :e", "mensaje = :m", "estado_bpm_fecha = now()"], {"e": estado, "m": mensaje[:1500], "i": envio_id}
    for k, v in extra.items():
        sets.append(f"{k} = :{k}"); p[k] = v
    with pg.begin() as c:
        c.execute(text(f"UPDATE ddmrp.despacho_envio SET {', '.join(sets)} WHERE id = :i"), p)


def _entregar_bpm(envio_id: int, usuario: str | None) -> dict:
    """DDMRP arma el plano y lo ENTREGA al BPM (202). Desde ahi el BPM (opcionalmente aprueba,) crea en Siesa y avisa por callback (/api/bpm/despacho/{id}/estado).
    El BPM es idempotente por referencia mientras la instancia siga viva: reenviar no crea otra."""
    bpm_u, bpm_s = conexiones.bpm_url(), conexiones.bpm_secret()
    if not (bpm_u and bpm_s):
        msg = "Falta configurar el BPM (Reglas de compras > Conexión con el BPM: URL y secreto)"
        _marcar(envio_id, "error", msg); return {"estado": "error", "mensaje": msg}
    try:
        plano, e = plano_de(envio_id)
    except HTTPException as ex:
        _marcar(envio_id, "error", str(ex.detail)); return {"estado": "error", "mensaje": str(ex.detail)}
    with pg.connect() as c:
        aprob = int(param(c, "despacho_requiere_aprobacion", e["empresa"], 0) or 0) == 1
        email = c.execute(text("SELECT email FROM ddmrp.usuario WHERE nombre = :u OR usuario_id = :u LIMIT 1"), {"u": e["creado_por"]}).scalar() if e["creado_por"] else None
    carga = {"id_externo": envio_id, "empresa": e["empresa"], "referencia": e["referencia"], "plano": plano, "docs_esperados": e["tiendas"] if not e["bodega_id"] else 1,
             "tiendas": e["tiendas"], "lineas": e["lineas"], "unidades": float(e["unidades"] or 0), "valor": float(e["valor"] or 0), "dia": e["dia"], "nota": e["nota"],
             "creado_por": e["creado_por"], "email_creador": email or "", "requiere_revision": aprob}
    req = urllib.request.Request(bpm_u.rstrip("/") + "/api/internal/despacho", data=json.dumps(carga).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-OC-Secret": bpm_s})
    try:
        with urllib.request.urlopen(req, timeout=settings.bpm_timeout) as resp:
            ans = json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as ex:
        msg = f"El BPM rechazó el envío (HTTP {ex.code}): {ex.read().decode('utf-8', 'replace')[:300]}"
        _marcar(envio_id, "error", msg); return {"estado": "error", "mensaje": msg}
    except Exception as ex:      # noqa: BLE001  el BPM es idempotente por referencia: reintentar es seguro
        msg = f"No se pudo entregar al BPM ({type(ex).__name__}); nada se creó en Siesa. Reintenta."
        _marcar(envio_id, "error", msg); return {"estado": "error", "mensaje": msg}
    with pg.begin() as c:
        c.execute(text("UPDATE ddmrp.despacho_envio SET estado = 'en_bpm', mensaje = :m, bpm_id = :b, requiere_revision = :r, enviado = now(), estado_bpm_fecha = now(), intentos = intentos + 1, fecha_plano = :f WHERE id = :i"),
                  {"m": "Entregado al BPM" + (" (pasa por revisión)" if aprob else " (sin aprobación: se crea en Siesa)"), "b": str(ans.get("instance_id") or ""), "r": aprob, "f": siesa_oc.hoy(), "i": envio_id})
    bitacora.evento("plano", usuario, f"Despacho {e['referencia']} entregado al BPM ({e['tiendas']} tiendas, {e['lineas']} líneas)", {"envio_id": envio_id, "revision": aprob})
    return {"estado": "en_bpm", "mensaje": "Entregado al BPM" + (": pasa por revisión" if aprob else ": se crea en Siesa sin aprobación")}


# ---------------------------------------------------------------- enviar
class EnviarReq(BaseModel):
    ejecucion_id: int | None = None      # por defecto, la ultima ejecucion ok de la empresa
    empresa: str                         # 05 o 21
    bodegas: list[str] | None = None     # solo estas tiendas (las de la corrida); None = todas las aprobadas
    dia: int | None = None               # DIA de abastecimiento: va en la nota
    nota: str | None = None              # por defecto "ABASTECIMIENTO DEL <dia> DE <MES> [DIA n]"; siempre se le agrega el consecutivo [DDMRPD000012]


@router.post("/enviar")
def enviar(req: EnviarReq, user=Depends(requiere("descargar_planos"))):
    """Arma los envios con las sugerencias APROBADAS, las pasa a ENVIADAS y las entrega al BPM. Las tiendas bajo el valor minimo (salvo las marcadas «sin mínimo») no se envian: quedan aprobadas."""
    if req.empresa not in EMPRESAS:
        raise HTTPException(400, "Elige la empresa (05 o 21)")
    est = _estado_envio(req.empresa)
    if not est["destino_bpm"]:
        raise HTTPException(409, "El envío por el BPM está apagado (Reglas de pedido > Despacho a Siesa: envío por el BPM). Puedes seguir bajando el archivo de Excel.")
    if not est["bpm_configurado"]:
        raise HTTPException(409, "Falta configurar el BPM (Reglas de compras > Conexión con el BPM: URL y secreto)")
    usuario = bitacora.usuario_de(user)
    solic = solicitante_de(user['id'], req.empresa)
    if len(solic) > 5:
        raise HTTPException(400, f"El solicitante '{solic}' pasa de 5 caracteres: corrígelo en Usuarios o en Reglas")
    hoy = siesa_oc.hoy()
    with pg.begin() as c:
        eid = req.ejecucion_id or c.execute(text("SELECT max(id) FROM ddmrp.ejecucion_motor WHERE estado='ok' AND empresa = :emp"), {"emp": req.empresa}).scalar()
        rows = c.execute(text(f"""SELECT s.bodega_id, s.producto_id, COALESCE(s.cantidad_aprobada, s.cantidad_sugerida) AS q, co.id_co
                                 FROM ddmrp.sugerencias_envio s
                                 LEFT JOIN ddmrp.abast_bitacora co ON co.bodega_id = s.bodega_id AND co.empresa = s.empresa
                                 WHERE s.ejecucion_id = :e AND s.estado = 'APROBADA' AND s.empresa = :emp
                                   AND COALESCE(s.cantidad_aprobada, s.cantidad_sugerida) >= 0.5 AND {CON_CEDI} AND {SIN_ENVIO} AND {ACTIVO}
                                   AND (CAST(:bs AS text[]) IS NULL OR s.bodega_id = ANY(CAST(:bs AS text[])))"""),
                         {"e": eid, "bs": req.bodegas or None, "emp": req.empresa}).all()
        if not rows:
            raise HTTPException(404, "No hay sugerencias aprobadas para enviar")
        bajo, minimo, _ = tiendas_bajo_minimo(c, eid, req.bodegas, req.empresa)
        if bajo:
            rows = [r for r in rows if r[0] not in bajo]
            if not rows:
                raise HTTPException(409, f"Ninguna tienda llega al valor mínimo de envío (${minimo:,.0f}): " + ", ".join(f"{b} ${v:,.0f}" for b, v in sorted(bajo.items())[:8]))
        tiendas = sorted({r[0] for r in rows})
        for b in tiendas:
            exigir(user, b, None, "aprobacion")
        sin_rec = {r[1] for r in rows}
        rows, rec_usados = rec_primero(c, req.empresa, rows)      # regla despacho_rec_primero: el REC con stock sale antes que el original
        costos = dict(c.execute(text("SELECT producto_id, costo FROM ddmrp.costo_item WHERE empresa = :e AND producto_id = ANY(:p)"), {"e": req.empresa, "p": sorted({r[1] for r in rows} | set(rec_usados.values()) | sin_rec)}).all())
        for rid, o in rec_usados.items():      # un REC sin costo propio vale lo que su original
            if not costos.get(rid): costos[rid] = costos.get(o)
        por_archivo = int(param(c, "despacho_archivos", req.empresa, 1) or 1) == 2
        grupos = {b: [r for r in rows if r[0] == b] for b in tiendas} if por_archivo else {None: rows}
        base = req.nota.strip() if req.nota and req.nota.strip() else f"ABASTECIMIENTO DEL {hoy.day} DE {MESES[hoy.month - 1]}" + (f" DÍA {req.dia}" if req.dia else "")
        envios = []
        for b, g in grupos.items():
            nt = len({r[0] for r in g})
            envio_id = c.execute(text("""INSERT INTO ddmrp.despacho_envio (empresa, ejecucion_id, dia, bodega_id, estado, tiendas, lineas, unidades, valor, creado_por, solicitante)
                                         VALUES (:e, :x, :d, :b, 'borrador', :t, :l, :u, :v, :us, :sol) RETURNING id"""),
                                 {"e": req.empresa, "x": eid, "d": req.dia, "b": b, "t": nt, "l": len(g), "u": sum(float(r[2]) for r in g),
                                  "v": sum(float(r[2]) * float(costos.get(r[1]) or 0) for r in g), "us": usuario, "sol": solic}).scalar()
            ref = referencia_envio(envio_id, cfg(req.empresa)["referencia_prefijo"])
            nota = f"{base}{f' {b}' if b else ''} [{ref}]"[:255]
            c.execute(text("UPDATE ddmrp.despacho_envio SET referencia = :r, nota = :n, fecha_plano = :f WHERE id = :i"), {"r": ref, "n": nota, "f": hoy, "i": envio_id})
            for r in g:
                c.execute(text("INSERT INTO ddmrp.despacho_envio_linea (envio_id, bodega_id, id_co, producto_id, cantidad) VALUES (:i, :b, :co, :p, :q)"),
                          {"i": envio_id, "b": r[0], "co": r[3] or co_derivado(r[0]), "p": r[1], "q": float(r[2])})
            envios.append({"id": envio_id, "referencia": ref, "tiendas": nt, "lineas": len(g)})
        # lo aprobado pasa a ENVIADA al armar los envios (igual que «Marcar como enviadas»): si el BPM no lo recibe, el envio queda en error y se reintenta desde el modal sin volver a aprobar
        consumir_vectorizacion(c, eid, req.empresa, tiendas)
        c.execute(text("""UPDATE ddmrp.sugerencias_envio SET estado = 'ENVIADA'::ddmrp.estado_sugerencia
                          WHERE ejecucion_id = :e AND estado = 'APROBADA' AND COALESCE(cantidad_aprobada, cantidad_sugerida) >= 0.5 AND bodega_id = ANY(:b) AND empresa = :emp"""),
                  {"e": eid, "b": tiendas, "emp": req.empresa})
        sincronizar_solicitudes(c, req.empresa, eid)      # lo que vino de «Sugerir abastecimiento» queda despachado (sale una sola vez)
    # fuera de la transaccion: la llamada al BPM no puede dejar bloqueadas las filas
    for e in envios:
        e.update(_entregar_bpm(e["id"], usuario))
    return {"ok": True, "envios": envios, "minimo": minimo, "bloqueadas": [{"bodega_id": b, "valor": round(v)} for b, v in sorted(bajo.items())]}


# ---------------------------------------------------------------- modal «Despachos enviados a Siesa»
@router.get("/envios")
def envios(empresa: str, dias: int = 7, estado: str | None = None, user=Depends(requiere("ver_despacho"))):
    if empresa not in EMPRESAS:
        raise HTTPException(400, "Empresa no válida (05 Funat, 21 Stores)")
    dias = max(1, min(int(dias), 180))
    with pg.connect() as c:
        rows = [dict(r) for r in c.execute(text("""SELECT id, empresa, referencia, estado, mensaje, siesa_consecutivo, dia, bodega_id, tiendas, lineas, unidades::float8 AS unidades, valor::float8 AS valor,
                    requiere_revision, grupo, tomada_por, intentos, creado_por, creado, enviado, estado_bpm_fecha
               FROM ddmrp.despacho_envio WHERE empresa = :e AND creado >= now() - make_interval(days => :d) AND (CAST(:s AS text) IS NULL OR estado = :s)
               ORDER BY id DESC LIMIT 500"""), {"e": empresa, "d": dias, "s": estado or None}).mappings()]
    resumen: dict[str, int] = {}
    for r in rows:
        resumen[r["estado"]] = resumen.get(r["estado"], 0) + 1
    return {"envios": rows, "resumen": resumen, "puede_reintentar": list(ESTADOS_REINTENTO)}


@router.get("/envios/{envio_id}")
def detalle(envio_id: int, user=Depends(requiere("ver_despacho"))):
    with pg.connect() as c:
        e = c.execute(text("SELECT id, empresa, referencia, estado, mensaje, nota, siesa_consecutivo FROM ddmrp.despacho_envio WHERE id = :i"), {"i": envio_id}).mappings().first()
        if not e:
            raise HTTPException(404, "No existe ese envío")
        lineas = [dict(r) for r in c.execute(text("""SELECT l.bodega_id, l.producto_id, COALESCE(mi.descripcion, '') AS descripcion, l.cantidad::float8 AS cantidad
                                                    FROM ddmrp.despacho_envio_linea l LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = :e AND mi.producto_id = l.producto_id
                                                    WHERE l.envio_id = :i ORDER BY l.bodega_id, l.producto_id"""), {"i": envio_id, "e": e["empresa"]}).mappings()]
    por_tienda: dict[str, dict] = {}
    for l in lineas:
        t = por_tienda.setdefault(l["bodega_id"], {"bodega_id": l["bodega_id"], "lineas": 0, "unidades": 0.0})
        t["lineas"] += 1; t["unidades"] += l["cantidad"]
    return dict(e) | {"tiendas": list(por_tienda.values()), "lineas": lineas, "seguimiento": seguimiento_despacho.leer(envio_id)}


@router.post("/envios/{envio_id}/seguimiento")
def actualizar_seguimiento(envio_id: int, user=Depends(requiere("ver_despacho"))):
    """Consulta el RIT y su traslado en Siesa y el estado de cada traslado en la app de logistica (escaneo, despacho, transito, entrega). Solo lectura: no cambia nada en Siesa ni en logistica."""
    return seguimiento_despacho.actualizar(envio_id)


@router.post("/envios/{envio_id}/reintentar")
def reintentar(envio_id: int, user=Depends(requiere("descargar_planos"))):
    """Vuelve a entregar el MISMO envio al BPM (misma referencia). Solo si fallo o quedo incierto: el BPM consulta a Siesa por la referencia antes de enviar, asi que no se duplica."""
    with pg.connect() as c:
        e = c.execute(text("SELECT referencia, estado, empresa FROM ddmrp.despacho_envio WHERE id = :i"), {"i": envio_id}).mappings().first()
        if not e:
            raise HTTPException(404, "No existe ese envío")
        tiendas = [r[0] for r in c.execute(text("SELECT DISTINCT bodega_id FROM ddmrp.despacho_envio_linea WHERE envio_id = :i"), {"i": envio_id}).all()]
    if e["estado"] not in ESTADOS_REINTENTO:
        raise HTTPException(409, f"El envío está '{e['estado']}': solo se reintentan los que fallaron o quedaron inciertos")
    est = _estado_envio(e["empresa"])
    if not est["destino_bpm"]:
        raise HTTPException(409, "El envío por el BPM está apagado (Reglas de pedido > Despacho a Siesa)")
    for b in tiendas:
        exigir(user, b, None, "aprobacion")
    return _entregar_bpm(envio_id, bitacora.usuario_de(user))
