"""Endpoints que usa el BPM (no el navegador) para los despachos a Siesa. Autenticacion: cabecera X-OC-Secret == secreto de la conexion con el BPM (el mismo de las OC).
  POST /api/bpm/despacho/{id}/estado        -> callback de estado del BPM (en_revision, aprobada, rechazada, creada, error, incierta)
  POST /api/bpm/despacho/{id}/plano/vigente -> plano con la fecha de HOY (el BPM lo pide justo antes de crear en Siesa: Siesa exige que la fecha del documento sea la del sistema)
  GET  /api/bpm/despacho/{id}               -> el envio con sus lineas (lo que ve el aprobador cuando la aprobacion esta encendida)
Contrato completo: docs/DESPACHO_BPM_CONTRATO.md"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from .. import siesa_oc
from ..bitacora import evento
from ..db import pg
from .bpm_oc import _secreto
from .despacho_siesa import _marcar, plano_de

router = APIRouter(prefix="/bpm/despacho", tags=["bpm"], dependencies=[Depends(_secreto)])
ESTADOS = {"en_revision", "aprobada", "rechazada", "creada", "error", "incierta"}


class EstadoIn(BaseModel):
    estado: str
    mensaje: str | None = None
    consecutivo: str | None = None       # p.ej. RIT-1234 o RIT-1234 a RIT-1260 (los documentos que Siesa creo con esa referencia)
    grupo: str | None = None
    tomada_por: str | None = None
    instance_id: str | None = None


@router.post("/{envio_id}/estado")
def estado(envio_id: int, b: EstadoIn):
    if b.estado not in ESTADOS:
        raise HTTPException(400, f"Estado inválido: {b.estado}")
    with pg.connect() as c:
        r = c.execute(text("SELECT referencia, estado FROM ddmrp.despacho_envio WHERE id = :i"), {"i": envio_id}).mappings().first()
    if not r:
        raise HTTPException(404, "No existe ese envío")
    if r["estado"] == "cancelado":      # se devolvieron sus filas a aprobadas: un aviso tardio del BPM no lo revive
        return {"ok": True, "ignorado": "cancelado"}
    if r["estado"] == "creada" and b.estado != "creada":      # lo creado en Siesa no retrocede (llamadas repetidas o tardias del BPM)
        return {"ok": True, "ignorado": "ya estaba creado"}
    extra = {}
    for col, v in (("grupo", b.grupo), ("tomada_por", b.tomada_por), ("bpm_id", b.instance_id), ("siesa_consecutivo", b.consecutivo if b.estado == "creada" else None)):
        if v:
            extra[col] = v
    _marcar(envio_id, b.estado, b.mensaje or b.estado, **extra)
    if b.estado == "creada":
        evento("plano", b.tomada_por, f"Despacho {r['referencia']} creado en Siesa por el BPM" + (f" ({b.consecutivo})" if b.consecutivo else ""), {"envio_id": envio_id, "consecutivo": b.consecutivo})
    elif b.estado in ("error", "incierta"):
        evento("plano", None, f"Despacho {r['referencia']}: Siesa no lo creó ({b.estado})", {"envio_id": envio_id, "mensaje": (b.mensaje or "")[:300]})
    return {"ok": True}


@router.post("/{envio_id}/plano/vigente")
def plano_vigente(envio_id: int):
    """El mismo envio (mismas lineas) con la fecha de HOY. Si DDMRP no responde, el BPM NO envia un plano viejo: el paso falla y se reintenta."""
    with pg.connect() as c:
        e = c.execute(text("SELECT estado FROM ddmrp.despacho_envio WHERE id = :i"), {"i": envio_id}).mappings().first()
    if not e:
        raise HTTPException(404, "No existe ese envío")
    if e["estado"] == "creada":
        raise HTTPException(409, "El despacho ya está creado en Siesa")
    if e["estado"] == "cancelado":
        raise HTTPException(409, "El despacho fue cancelado en DDMRP: sus filas se devolvieron a aprobadas")
    hoy = siesa_oc.hoy()
    plano, _ = plano_de(envio_id, hoy)
    with pg.begin() as c:
        c.execute(text("UPDATE ddmrp.despacho_envio SET fecha_plano = :f WHERE id = :i"), {"f": hoy, "i": envio_id})
    return {"plano": plano}


@router.get("/{envio_id}")
def detalle(envio_id: int):
    with pg.connect() as c:
        e = c.execute(text("""SELECT id, empresa, referencia, estado, nota, dia, tiendas, lineas, unidades::float8 AS unidades, valor::float8 AS valor, creado_por, requiere_revision
                              FROM ddmrp.despacho_envio WHERE id = :i"""), {"i": envio_id}).mappings().first()
        if not e:
            raise HTTPException(404, "No existe ese envío")
        lineas = [dict(r) for r in c.execute(text("""SELECT l.bodega_id, l.producto_id, COALESCE(mi.descripcion, '') AS descripcion, l.cantidad::float8 AS cantidad
                                                    FROM ddmrp.despacho_envio_linea l LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = :e AND mi.producto_id = l.producto_id
                                                    WHERE l.envio_id = :i ORDER BY l.bodega_id, l.producto_id"""), {"i": envio_id, "e": e["empresa"]}).mappings()]
    return dict(e) | {"lineas": lineas}
