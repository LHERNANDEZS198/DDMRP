"""¿Por qué sí / por qué no se envía? Dada una referencia y una bodega, recorre en orden todo lo que decide si el sistema le sugiere inventario y dice,
paso por paso y con los números de la ultima corrida, que paso lo permite o lo frena: maestro, estado en Siesa, laboratorio sin envio, configuracion de la
bodega, condenado (NxP), calculo del buffer en el motor, reparto del stock del CEDI y filtros de la matriz de despacho.
Solo LEE: no escribe nada. Cada paso se evalua aislado (savepoint): si uno falla, ese paso dice que no pudo evaluarse y los demas siguen."""
import logging
import math
from datetime import date
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from .. import reparto
from ..db import pg
from ..reglas_empresa import param
from ..security import requiere, empresas_permitidas, filtro_sql_permisos
from .despacho import SIN_ENVIO, CON_CEDI, ACTIVO

router = APIRouter(prefix="/explicar", tags=["explicar"])
log = logging.getLogger("explicar")
PERM = ("ver_despacho", "ver_auditoria")
DISPARO = {1: "el flujo neto es menor o igual al tope amarillo (TOY aj)", 2: "el flujo neto es menor o igual al tope rojo (TOR)", 3: "el flujo neto es menor al tope verde (TOG aj)"}
OBJETIVO = {1: "el tope verde (TOG aj)", 2: "el tope amarillo (TOY aj)", 3: "el tope amarillo mas la mitad de la zona verde"}
REDONDEO = {1: "hacia arriba", 2: "al mas cercano", 3: "hacia abajo"}


def _n(x, dec=1) -> str:
    """Numero para texto en formato colombiano (punto de miles, coma decimal) y sin ceros de mas."""
    if x is None:
        return "—"
    s = f"{float(x):,.{dec}f}"
    if dec:
        s = s.rstrip("0").rstrip(".")
    return s.replace(",", "§").replace(".", ",").replace("§", ".")


def _roundup(x: float) -> float:
    return math.ceil(x - 1e-9)


def _multiplo(x: float, ud: float, regla: int) -> float:
    ud = ud if ud and ud > 1 else 1.0
    k = x / ud
    k = math.floor(k + 0.5) if regla == 2 else math.floor(k + 1e-9) if regla == 3 else _roundup(k)
    return k * ud


def _paso(clave: str, titulo: str, estado: str, texto: str, datos: list | None = None) -> dict:
    """estado: ok (no frena) | bloquea (por aqui no se envia) | alerta (reduce o condiciona) | info (contexto)."""
    return {"clave": clave, "titulo": titulo, "estado": estado, "texto": texto, "datos": datos or []}


def _seguro(c, clave: str, titulo: str, fn):
    """Corre un paso aislado: si falla, devuelve un paso informativo en vez de tumbar la explicacion."""
    try:
        with c.begin_nested():
            return fn()
    except Exception as e:      # noqa: BLE001
        log.warning("explicar: paso %s fallo: %s", clave, e)
        return _paso(clave, titulo, "info", f"No se pudo evaluar este paso ({type(e).__name__}).")


def _alcance_ok(user, empresa: str, bodega: str, producto: str, c) -> bool:
    """El usuario puede explicar solo bodegas/categorias dentro de su alcance (mismo filtro que la matriz de despacho)."""
    perm = empresas_permitidas(user["id"])
    if perm and empresa not in perm:
        return False
    w, p = filtro_sql_permisos(user)
    return bool(c.execute(text(f"SELECT 1 FROM (SELECT CAST(:b AS text) AS bodega_id) s LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = :e AND mi.producto_id = :p WHERE {w}"),
                          {**p, "b": bodega, "e": empresa, "p": producto}).first())


@router.get("/bodegas")
def bodegas(empresa: str, user=Depends(requiere(*PERM))):
    """Bodegas (tiendas y CEDI) de la empresa para elegir en la pantalla. La explicacion en si aplica el alcance del usuario (bodega y laboratorio)."""
    if empresa not in ("05", "21"):
        raise HTTPException(400, "Elige la empresa (05 o 21)")
    perm = empresas_permitidas(user["id"])
    if perm and empresa not in perm:
        raise HTTPException(403, f"Tu usuario no tiene asignada la empresa {empresa}")
    with pg.connect() as c:
        filas = c.execute(text("SELECT b.bodega_id, COALESCE(mb.descripcion, '') AS nombre, COALESCE(b.activa, 1) AS activa "
                               "FROM ddmrp.abast_bitacora b LEFT JOIN ddmrp.maestro_bodega mb ON mb.empresa = b.empresa AND mb.bodega_id = b.bodega_id "
                               "WHERE b.empresa = :e ORDER BY b.bodega_id"), {"e": empresa}).mappings().all()
        cedis = {r[0] for r in c.execute(text("SELECT bodega_id FROM ddmrp.maestro_cedi WHERE empresa = :e"), {"e": empresa}).all()}
        out = [{**dict(f), "cedi": f["bodega_id"] in cedis} for f in filas]
        ya = {o["bodega_id"] for o in out}
        for b in sorted(cedis - ya):      # el CEDI no siempre esta en la bitacora
            out.append({"bodega_id": b, "nombre": "CEDI", "activa": 1, "cedi": True})
    return out


@router.get("/items")
def items(empresa: str, q: str, user=Depends(requiere(*PERM))):
    """Busca items del maestro de la empresa por codigo o descripcion (maximo 15)."""
    q = (q or "").strip()
    if len(q) < 2:
        return []
    with pg.connect() as c:
        return [dict(r) for r in c.execute(text("SELECT producto_id, COALESCE(descripcion, '') AS descripcion, COALESCE(categoria, '') AS laboratorio FROM ddmrp.maestro_item "
                                                "WHERE empresa = :e AND (producto_id ILIKE :q OR descripcion ILIKE :q) ORDER BY (producto_id ILIKE :q2) DESC, producto_id LIMIT 15"),
                                           {"e": empresa, "q": f"%{q}%", "q2": f"{q}%"}).mappings()]


@router.get("")
def explicar(empresa: str, bodega: str, producto: str, user=Depends(requiere(*PERM))):
    if empresa not in ("05", "21"):
        raise HTTPException(400, "Elige la empresa (05 o 21)")
    bodega, producto = bodega.strip(), producto.strip()
    if not bodega or not producto:
        raise HTTPException(400, "Falta la bodega o la referencia")
    with pg.begin() as c:       # solo se lee; begin() para poder usar savepoints en cada paso
        if not _alcance_ok(user, empresa, bodega, producto, c):
            raise HTTPException(403, "Tu usuario no tiene alcance sobre esa bodega o ese laboratorio")
        return _explicar(c, empresa, bodega, producto)


def _explicar(c, emp: str, bod: str, prod: str) -> dict:
    pasos: list[dict] = []
    ctx: dict = {}

    ej = c.execute(text("SELECT id, fecha_calculo FROM ddmrp.ejecucion_motor WHERE estado = 'ok' AND empresa = :e ORDER BY id DESC LIMIT 1"), {"e": emp}).first()
    corrida = {"id": ej[0], "fecha": str(ej[1])} if ej else None
    eid = ej[0] if ej else None
    item = c.execute(text("SELECT descripcion, categoria FROM ddmrp.maestro_item WHERE empresa = :e AND producto_id = :p"), {"e": emp, "p": prod}).first()
    nom_b = c.execute(text("SELECT descripcion FROM ddmrp.maestro_bodega WHERE empresa = :e AND bodega_id = :b"), {"e": emp, "b": bod}).scalar()
    lab = item[1] if item else None
    lab_nombre = c.execute(text("SELECT nombre FROM ddmrp.laboratorio WHERE empresa = :e AND codigo = :l"), {"e": emp, "l": lab}).scalar() if lab else None

    # 1. item en el maestro (y si es un REC)
    def p_item():
        rec = c.execute(text("SELECT original_id FROM ddmrp.v_item_rec WHERE empresa = :e AND rec_id = :p"), {"e": emp, "p": prod}).scalar()
        if rec:
            return _paso("item", "Referencia", "bloquea", f"{prod} es un item REC (reemplazo) de {rec}: el motor no lo calcula por separado, suma su venta al original. Consulta {rec}.", [["Original", rec]])
        hay = c.execute(text("SELECT EXISTS (SELECT 1 FROM ddmrp.maestro_item WHERE empresa = :e)"), {"e": emp}).scalar()
        if item:
            return _paso("item", "Referencia", "ok", f"{prod} está en el maestro de items de la empresa.", [["Descripción", item[0] or "—"], ["Laboratorio", f"{lab or '—'} {lab_nombre or ''}".strip()]])
        if hay:
            return _paso("item", "Referencia", "bloquea", f"{prod} no está en el maestro de items de la empresa {emp}: no pasa el filtro de criterios de Siesa, así que el sistema no lo calcula ni lo despacha en esta empresa.")
        return _paso("item", "Referencia", "info", "La empresa aún no tiene maestro de items cargado: no se filtra por maestro.")
    pasos.append(_seguro(c, "item", "Referencia", p_item))

    # 2. estado en Siesa
    def p_estado():
        solo = float(c.execute(text("SELECT COALESCE(max(valor), 1) FROM ddmrp.parametro WHERE clave = 'solo_items_activos'")).scalar() or 0)
        est = c.execute(text("SELECT estado FROM ddmrp.item_estado WHERE empresa = :e AND producto_id = :p"), {"e": emp, "p": prod}).scalar()
        nom = {1: "Activo", 0: "Inactivo", 2: "Bloqueado"}.get(est, "sin dato (se trata como activo)")
        if est is not None and est != 1 and solo != 0:
            return _paso("estado", "Estado del item en Siesa", "bloquea", f"El item está {nom.lower()} en Siesa y la regla «solo items activos» está en Sí: no se calcula ni se envía.", [["Estado Siesa", nom]])
        if est is not None and est != 1:
            return _paso("estado", "Estado del item en Siesa", "ok", f"El item está {nom.lower()} en Siesa, pero la regla «solo items activos» está apagada: no frena.", [["Estado Siesa", nom]])
        return _paso("estado", "Estado del item en Siesa", "ok", f"Item {nom.lower()} en Siesa.", [["Estado Siesa", nom]])
    pasos.append(_seguro(c, "estado", "Estado del item en Siesa", p_estado))

    # 3. laboratorio sin envio
    def p_lab():
        if not lab:
            return _paso("lab", "Laboratorio con envío", "info", "El item no tiene laboratorio en el maestro.")
        mot = c.execute(text("SELECT motivo FROM ddmrp.laboratorio_sin_envio WHERE empresa = :e AND laboratorio = :l"), {"e": emp, "l": lab}).first()
        if mot is not None:
            return _paso("lab", "Laboratorio con envío", "bloquea", f"El laboratorio {lab} {lab_nombre or ''} está marcado «sin envío» (no se sugiere ni se envía nada de él a las tiendas).", [["Motivo", mot[0] or "—"]])
        return _paso("lab", "Laboratorio con envío", "ok", f"El laboratorio {lab} {lab_nombre or ''} sí tiene envío.".replace("  ", " "))
    pasos.append(_seguro(c, "lab", "Laboratorio con envío", p_lab))

    # 4. bodega
    def p_bodega():
        b = c.execute(text("SELECT COALESCE(activa, 1), leadtime, frecuencia FROM ddmrp.abast_bitacora WHERE empresa = :e AND bodega_id = :b"), {"e": emp, "b": bod}).first()
        es_cedi = bool(c.execute(text("SELECT EXISTS (SELECT 1 FROM ddmrp.maestro_cedi WHERE empresa = :e AND bodega_id = :b)"), {"e": emp, "b": bod}).scalar())
        ctx["es_cedi"] = es_cedi
        cedis = [r[0] for r in c.execute(text("SELECT bodega_id FROM ddmrp.maestro_cedi WHERE empresa = :e ORDER BY 1"), {"e": emp}).all()]
        ctx["cedis"] = cedis
        if es_cedi:
            return _paso("bodega", "Bodega", "bloquea", f"{bod} es el CEDI de la empresa: de ahí sale el inventario que se reparte entre las tiendas, así que no recibe envíos de tienda. Si buscas por qué el CEDI pide o no pide una referencia, eso se ve en Compras (necesidades); si quieres saber por qué una tienda no recibe, elige esa tienda.", [["CEDI(s)", ", ".join(cedis)]])
        if b is None:
            return _paso("bodega", "Bodega", "bloquea", f"{bod} no está en la bitácora de abastecimiento: el motor no la calcula.")
        if b[0] == 0:
            return _paso("bodega", "Bodega", "bloquea", f"{bod} está apagada («activa = No») en la bitácora de abastecimiento: no se calcula.")
        if b[1] is None and b[2] is None:
            return _paso("bodega", "Bodega", "bloquea", f"{bod} está en la bitácora pero sin lead time ni frecuencia: se considera no configurada y no se calcula.")
        return _paso("bodega", "Bodega", "ok", f"{bod} {nom_b or ''} está activa y configurada en la bitácora.".replace("  ", " "), [["Lead time (d)", _n(b[1])], ["Frecuencia (d)", _n(b[2])], ["CEDI de la empresa", ", ".join(cedis) or "—"]])
    pasos.append(_seguro(c, "bodega", "Bodega", p_bodega))

    # 5. condenado
    def p_cond():
        r = c.execute(text("SELECT bodega_id, motivo FROM ddmrp.item_condenado WHERE empresa = :e AND producto_id = :p AND bodega_id IN (:b, '*')"), {"e": emp, "p": prod, "b": bod}).all()
        if r:
            donde = "en todas las bodegas" if any(x[0] == "*" for x in r) else f"en {bod}"
            return _paso("condenado", "Condenado (NxP)", "bloquea", f"La referencia está condenada {donde}: el motor calcula el buffer pero deja la cantidad a enviar en 0.", [["Motivo", r[0][1] or "—"]])
        return _paso("condenado", "Condenado (NxP)", "ok", "La referencia no está condenada en esta bodega.")
    pasos.append(_seguro(c, "condenado", "Condenado (NxP)", p_cond))

    # 6. la fila de la ultima corrida
    fila = None
    if eid is not None:
        fila = c.execute(text("""SELECT s.zona::text AS zona, s.inventario::float8 AS inventario, s.en_transito::float8 AS en_transito, s.demanda_calificada::float8 AS demanda_calificada,
                                        s.flujo_neto::float8 AS flujo_neto, s.tor::float8 AS tor, s.toy_aj::float8 AS toy_aj, s.tog_aj::float8 AS tog_aj, s.pct_buffer::float8 AS pct_buffer,
                                        s.adu::float8 AS adu, s.lead_time::float8 AS lead_time, s.frecuencia::float8 AS frecuencia, s.unidad_despacho::float8 AS unidad_despacho,
                                        s.vectorizacion::float8 AS vectorizacion, s.cantidad_necesaria::float8 AS necesaria, s.cantidad_sugerida::float8 AS sugerida,
                                        s.cantidad_aprobada::float8 AS aprobada, s.stock_cedi::float8 AS stock_cedi, s.estado::text AS estado, s.condenado, s.regla_objetivo
                                 FROM ddmrp.sugerencias_envio s WHERE s.ejecucion_id = :x AND s.empresa = :e AND s.bodega_id = :b AND s.producto_id = :p"""),
                         {"x": eid, "e": emp, "b": bod, "p": prod}).mappings().first()
    fila = dict(fila) if fila else None

    def p_fila():
        if eid is None:
            return _paso("calculo", "¿Entró al cálculo?", "bloquea", "No hay ninguna corrida buena del motor para esta empresa.")
        if fila:
            return _paso("calculo", "¿Entró al cálculo?", "ok", f"Sí: el motor calculó esta combinación en la corrida del {corrida['fecha']} (#{eid}).")
        meses = [(date.today().year * 12 + date.today().month - 1 - k) for k in range(12)]
        meses = [f"{m // 12:04d}{m % 12 + 1:02d}" for m in meses]
        ventas = float(c.execute(text("SELECT COALESCE(sum(cantidad), 0) FROM ddmrp.v_ventas_demanda WHERE empresa = :e AND bodega_id = :b AND producto_id = :p AND mes = ANY(CAST(:m AS text[]))"),
                                 {"e": emp, "b": bod, "p": prod, "m": meses}).scalar() or 0)
        inv = float(c.execute(text("SELECT COALESCE(sum(disponible), 0) FROM ddmrp.inventario_actual WHERE empresa = :e AND bodega_id = :b AND producto_id = :p"), {"e": emp, "b": bod, "p": prod}).scalar() or 0)
        tr = float(c.execute(text("SELECT COALESCE(sum(cant), 0) FROM ddmrp.transitos WHERE empresa = :e AND bodega_id = :b AND producto_id = :p"), {"e": emp, "b": bod, "p": prod}).scalar() or 0)
        vect = float(c.execute(text("SELECT COALESCE(sum(vectorizacion), 0) FROM ddmrp.abast_vectorizacion WHERE empresa = :e AND bodega_id = :b AND producto_id = :p"), {"e": emp, "b": bod, "p": prod}).scalar() or 0)
        pron = float(c.execute(text("SELECT COALESCE(sum(pronostico), 0) FROM ddmrp.pronostico WHERE empresa = :e AND bodega_id = :b AND producto_id = :p"), {"e": emp, "b": bod, "p": prod}).scalar() or 0)
        ctrl = bool(c.execute(text("SELECT EXISTS (SELECT 1 FROM ddmrp.abast_control_referencias WHERE empresa = :e AND bodega_id = :b AND producto_id = :p)"), {"e": emp, "b": bod, "p": prod}).scalar())
        datos = [["Ventas 12 meses", _n(ventas)], ["Inventario", _n(inv)], ["Tránsito", _n(tr)], ["Vectorización", _n(vect)], ["Pronóstico", _n(pron)], ["Control de referencias", "Sí" if ctrl else "No"]]
        # el motor crea la fila solo si la combinacion tiene ventas, inventario, vectorizacion, pronostico o esta en control de referencias
        if not any([ventas, inv, vect, pron, ctrl]):
            return _paso("calculo", "¿Entró al cálculo?", "bloquea", "No existe fila de esta referencia en esta bodega: sin ventas en 12 meses, sin inventario, sin vectorización, sin pronóstico y fuera del control de referencias, el motor ni siquiera la crea (no hay demanda que proteger).", datos)
        return _paso("calculo", "¿Entró al cálculo?", "bloquea", "No hay fila en la última corrida aunque hay movimiento. Lo más probable es que alguno de los pasos anteriores la saque (maestro, estado, bodega) o que la corrida sea anterior a ese dato: corre el motor y vuelve a consultar.", datos)
    pasos.append(_seguro(c, "calculo", "¿Entró al cálculo?", p_fila))

    # 7. el buffer en el motor
    if fila:
        def p_motor():
            f = fila
            disp = int(float(param(c, "regla_disparo", emp, 1) or 1)); obj = int(float(param(c, "regla_objetivo", emp, 1) or 1))
            red = int(float(param(c, "regla_redondeo", emp, 1) or 1)); minimo = float(param(c, "cantidad_minima", emp, 0) or 0)
            if f["regla_objetivo"] in (1, 2, 3):
                obj = f["regla_objetivo"]
            datos = [["Inventario", _n(f["inventario"])], ["Tránsito", _n(f["en_transito"])], ["Demanda calificada", _n(f["demanda_calificada"])],
                     ["Flujo neto", _n(f["flujo_neto"])], ["ADU", _n(f["adu"], 2)], ["TOR (rojo)", _n(f["tor"])], ["TOY aj (amarillo)", _n(f["toy_aj"])], ["TOG aj (verde)", _n(f["tog_aj"])],
                     ["% del buffer", _n(f["pct_buffer"]) + " %"], ["Zona", f["zona"]], ["Unidad de despacho", _n(f["unidad_despacho"])], ["Vectorización", _n(f["vectorizacion"])],
                     ["Lo que pide el buffer", _n(f["necesaria"])]]
            nfp, tor, toy, tog, ud = f["flujo_neto"], f["tor"], f["toy_aj"], f["tog_aj"], f["unidad_despacho"]
            nec = f["necesaria"] or 0
            if f["condenado"]:
                return _paso("motor", "Lo que pide el buffer", "bloquea", "El buffer se calcula, pero como la referencia está condenada la cantidad a enviar queda en 0.", datos)
            # regla de arranque (tiendas SV nuevas): se piden unas pocas unidades aunque el buffer no tenga historia
            arr = ""
            try:
                if float(param(c, "reglas_arranque", emp, 0) or 0) != 0:
                    pref = [r[0] for r in c.execute(text("SELECT prefijo FROM ddmrp.arranque_prefijo WHERE empresa = :e"), {"e": emp}).all()]
                    labx = float(param(c, "arranque_laboratorio", emp, 0) or 0)
                    lab_ok = labx <= 0 or (lab or "").strip().lstrip("0") == str(int(labx))
                    if any(x and bod.startswith(x.strip()) for x in pref) and lab_ok and f["inventario"] <= 0 and nfp <= 0:
                        arr = (f" Aplica además la regla de arranque (tienda con prefijo {', '.join(pref)} sin inventario y de ese laboratorio): "
                               f"se piden {_n(param(c, 'arranque_unidades', emp, 2))} unidades ({_n(param(c, 'arranque_unidades_promo', emp, 3))} con promoción) al múltiplo de despacho si no tiene ventas.")
            except Exception:      # noqa: BLE001
                arr = ""
            if tog <= 0:
                return _paso("motor", "Lo que pide el buffer", "bloquea" if nec <= 0 else "ok",
                             f"El buffer de esta combinación es 0 (TOG = 0): sin demanda (ADU {_n(f['adu'], 2)}) no hay nada que proteger, así que el motor no pide nada." + arr if nec <= 0 else
                             f"El buffer es 0 pero hay una cantidad pedida ({_n(nec)}) por regla especial.{arr}", datos)
            pide = {2: nfp <= tor + 1e-9, 3: nfp < tog - 1e-9}.get(disp, nfp <= toy + 1e-9)
            umbral = {2: tor, 3: tog}.get(disp, toy)
            if not pide:
                return _paso("motor", "Lo que pide el buffer", "bloquea" if nec <= 0 else "ok",
                             f"El flujo neto ({_n(nfp)} = inventario {_n(f['inventario'])} + tránsito {_n(f['en_transito'])} − demanda calificada {_n(f['demanda_calificada'])}) está por encima del umbral de pedido ({_n(umbral)}): "
                             f"la regla de pedido dispara cuando {DISPARO[disp]}. Zona {f['zona']}. No pide reposición." + arr, datos)
            objetivo = {2: toy, 3: _roundup(toy + max(tog - toy, 0) / 2)}.get(obj, tog)
            falta = objetivo - nfp
            base = _multiplo(falta, ud, red) if falta > 0 else 0.0
            calc = base
            if 0 < base < minimo:
                calc = 0.0
            calc += f["vectorizacion"] or 0
            txt = (f"El flujo neto ({_n(nfp)}) está en {f['zona']} y cumple la regla de pedido ({DISPARO[disp]}). Se repone hasta {OBJETIVO[obj]} = {_n(objetivo)}: "
                   f"faltan {_n(falta)}, redondeado {REDONDEO[red]} al múltiplo de despacho ({_n(ud)}) = {_n(base)}")
            if f["vectorizacion"]:
                txt += f", más vectorización {_n(f['vectorizacion'])}"
            txt += f". El motor pidió {_n(nec)}."
            if 0 < base < minimo:
                txt += f" Ojo: el pedido ({_n(base)}) queda por debajo de la cantidad mínima de la regla ({_n(minimo)}), por eso se descarta."
            if abs(calc - nec) > 0.5 and not arr:
                txt += f" (Con las reglas de hoy la cuenta da {_n(calc)}: la corrida pudo usar otras reglas o datos de otro momento.)"
            return _paso("motor", "Lo que pide el buffer", "ok" if nec > 0 else "bloquea", txt + arr, datos)
        pasos.append(_seguro(c, "motor", "Lo que pide el buffer", p_motor))

        # 8. reparto del stock del CEDI
        def p_reparto():
            f = fila
            nec = f["necesaria"] or 0; asig = f["sugerida"] or 0
            regla = reparto.regla_actual(c, emp)
            d = reparto.datos_cedi(c, emp)
            stock = d["stock"].get((emp, prod)); res = d["reserva"].get((emp, prod), 0.0)
            ctx["stock"] = stock
            nom_regla = reparto.REGLAS.get(regla, str(regla))
            cedis = ", ".join(ctx.get("cedis") or []) or "CEDI"
            if nec <= 0:
                return _paso("reparto", "Reparto del inventario del CEDI", "info", "Como el buffer no pide nada, no entra al reparto del CEDI.")
            if regla == 0 or not d["stock"]:
                return _paso("reparto", "Reparto del inventario del CEDI", "ok", "El reparto no limita (regla «No limitar» o la empresa no tiene inventario del CEDI cargado): recibe lo que pide el buffer.", [["Regla", nom_regla]])
            util = float(max(0, math.floor((stock or 0.0) * (1 - res) + 1e-9)))
            datos = [["Inventario del CEDI", _n(stock or 0)], ["Reserva del CEDI", _n(res * 100) + " %"], ["Disponible para repartir", _n(util)], ["Regla de reparto", nom_regla], ["Pide el buffer", _n(nec)], ["Se asignó", _n(asig)]]
            if stock is None or util <= 0:
                motivo = f"El CEDI ({cedis}) no tiene {prod} en el inventario cargado" if stock is None else f"El CEDI ({cedis}) tiene {_n(stock)} de {prod}, pero con la reserva ({_n(res * 100)} %) no queda disponible"
                return _paso("reparto", "Reparto del inventario del CEDI", "bloquea", f"{motivo}: no hay qué enviar y la fila queda fuera de la matriz de despacho. (Si ves stock en {cedis} en Siesa, revisa la fecha de corte del inventario del CEDI.)", datos)
            dias = reparto.dias_alcance(c, emp); clases = reparto.clases_alcance(c, emp)
            fuera = False
            if dias:
                fuera = not c.execute(text("SELECT EXISTS (SELECT 1 FROM ddmrp.bodega_dia WHERE empresa = :e AND bodega_id = :b AND dia = ANY(CAST(:d AS int[])))"), {"e": emp, "b": bod, "d": dias}).scalar()
                datos.append(["Reparto solo entre los DIA", ", ".join(map(str, dias))])
            if clases:
                clase_b = c.execute(text("SELECT clase FROM ddmrp.v_tienda_clase WHERE empresa = :e AND bodega_id = :b"), {"e": emp, "b": bod}).scalar()
                fuera = fuera or (clase_b not in clases)
                datos.append(["Reparto solo entre las clases", ", ".join(clases)])
            if fuera:
                return _paso("reparto", "Reparto del inventario del CEDI", "ok", "Esta tienda está fuera del alcance del reparto (DIA o clase elegidos): no compite por el stock y recibe lo que pide el buffer.", datos)
            # los competidores: mismas condiciones que el reparto; la necesidad es la del buffer (cantidad_necesaria), la asignacion la que quedo (cantidad_sugerida)
            comp = c.execute(text("SELECT s.bodega_id, COALESCE(mb.descripcion, '') AS nombre, tc.clase, COALESCE(s.pct_buffer::float8, 1e9) AS pct, COALESCE(s.adu::float8, 0) AS adu, s.cantidad_necesaria::float8 AS necesidad, "
                                  "s.unidad_despacho::float8 AS ud, s.cantidad_sugerida::float8 AS asignado FROM ddmrp.sugerencias_envio s "
                                  "LEFT JOIN ddmrp.v_tienda_clase tc ON tc.empresa = s.empresa AND tc.bodega_id = s.bodega_id LEFT JOIN ddmrp.maestro_bodega mb ON mb.empresa = s.empresa AND mb.bodega_id = s.bodega_id "
                                  "WHERE s.ejecucion_id = :x AND s.empresa = :e AND s.producto_id = :p AND s.cantidad_necesaria > 0 AND NOT s.condenado "
                                  "AND (cardinality(CAST(:d AS int[])) = 0 OR (s.empresa, s.bodega_id) IN (SELECT empresa, bodega_id FROM ddmrp.bodega_dia WHERE dia = ANY(CAST(:d AS int[])))) "
                                  f"AND {reparto.FILTRO_CLASE} ORDER BY COALESCE(s.pct_buffer::float8, 1e9), s.bodega_id"),
                              {"x": eid, "e": emp, "p": prod, "d": dias, "cl": clases}).mappings().all()
            comp = [dict(x) for x in comp]
            total = sum(x["necesidad"] for x in comp)
            ctx["competidores"] = [{"bodega_id": x["bodega_id"], "nombre": x["nombre"], "clase": x["clase"], "pct_buffer": None if x["pct"] >= 1e9 else x["pct"], "adu": x["adu"],
                                    "necesidad": x["necesidad"], "asignado": x["asignado"], "esta": x["bodega_id"] == bod} for x in comp[:40]]
            ctx["n_competidores"] = len(comp)
            datos += [["Tiendas que piden esta referencia", str(len(comp))], ["Pedido total de las tiendas", _n(total)]]
            if total <= util + 1e-9:
                return _paso("reparto", "Reparto del inventario del CEDI", "ok", f"El CEDI alcanza para todas: disponible {_n(util)} ≥ lo que piden las {len(comp)} tiendas ({_n(total)}). Cada una recibe lo que pide el buffer.", datos)
            grupo = [(x["bodega_id"], x["necesidad"], x["ud"], x["pct"], x["adu"], x["clase"]) for x in comp]
            rep = reparto.repartir(grupo, util, regla)
            mia = rep.get(bod, 0.0)
            ud_b = f["unidad_despacho"] or 1
            pesos = {1: ("la rotación (ADU)", lambda x: x["adu"]), 4: ("la necesidad", lambda x: x["necesidad"])}
            expl = ""
            if regla in pesos:
                nombre_p, fp = pesos[regla]
                sw = sum(fp(x) for x in comp) or 1
                mi = next(x for x in comp if x["bodega_id"] == bod)
                parte = util * fp(mi) / sw
                expl = f" Con la regla «{nom_regla}» le tocaba el {_n(100 * fp(mi) / sw)} % de {_n(util)} (según {nombre_p}) = {_n(parte)}; se entrega en múltiplos de la unidad de despacho ({_n(ud_b)})."
            elif regla == 3:
                antes = [x for x in comp if (x["pct"], x["bodega_id"]) < (next(y for y in comp if y["bodega_id"] == bod)["pct"], bod)]
                expl = f" Con la regla «{nom_regla}» se cubre primero al más crítico: hay {len(antes)} tienda(s) con menor % de buffer que ésta."
            elif regla == 5:
                expl = " Con la regla «Por clase de tienda» se cubre toda la clase A antes de pasar a la B y luego a la C."
            elif regla == 2:
                expl = " Con la regla «Parejo» todas reciben un nivel común."
            txt = (f"El CEDI tiene {_n(util)} disponibles de {prod} y las {len(comp)} tiendas que lo piden suman {_n(total)}: no alcanza para todas, y se reparte «{nom_regla}»."
                   f"{expl} A {bod} le quedaron {_n(mia)} de {_n(nec)} pedidos.")
            if mia <= 0 and util < ud_b:
                txt += f" Además el disponible ({_n(util)}) es menor que una unidad de despacho ({_n(ud_b)}), y solo se despacha en múltiplos."
            if abs(mia - asig) > 0.5:
                txt += f" (La matriz muestra {_n(asig)}: la cuenta de hoy da {_n(mia)}, puede que el inventario del CEDI haya cambiado después de la corrida.)"
            return _paso("reparto", "Reparto del inventario del CEDI", "bloquea" if asig <= 0 else "alerta" if asig + 1e-9 < nec else "ok", txt, datos)
        pasos.append(_seguro(c, "reparto", "Reparto del inventario del CEDI", p_reparto))

        # 9. lo que muestra la matriz de despacho
        def p_matriz():
            f = fila
            r = c.execute(text(f"SELECT ({CON_CEDI}) AS con_cedi, ({SIN_ENVIO}) AS con_envio, ({ACTIVO}) AS activo FROM ddmrp.sugerencias_envio s "
                               "WHERE s.ejecucion_id = :x AND s.empresa = :e AND s.bodega_id = :b AND s.producto_id = :p"), {"x": eid, "e": emp, "b": bod, "p": prod}).first()
            datos = [["Estado", f["estado"]], ["Sugerida", _n(f["sugerida"])], ["Aprobada", _n(f["aprobada"]) if f["aprobada"] is not None else "—"], ["Stock CEDI de la fila", _n(f["stock_cedi"]) if f["stock_cedi"] is not None else "sin dato"]]
            if r is not None and not all(r):
                falla = [n for n, ok in (("el CEDI no tiene stock (stock_cedi = 0)", r[0]), ("el laboratorio es «sin envío»", r[1]), ("el item no está activo", r[2])) if not ok]
                return _paso("matriz", "Matriz de despacho", "bloquea", f"La fila existe pero la matriz de despacho la oculta porque {' y '.join(falla)}.", datos)
            if f["estado"] == "ENVIADA":
                return _paso("matriz", "Matriz de despacho", "info", f"Ya se envió: la fila está ENVIADA ({_n(f['aprobada'] if f['aprobada'] is not None else f['sugerida'])} u). Un nuevo cálculo no la vuelve a sugerir el mismo día.", datos)
            if (f["sugerida"] or 0) > 0:
                return _paso("matriz", "Matriz de despacho", "ok", f"Aparece en la matriz de despacho como {f['estado']} con {_n(f['sugerida'])} sugeridas.", datos)
            return _paso("matriz", "Matriz de despacho", "info", "Aparece en la matriz sin cantidad sugerida (solo se ve si se piden filas «sin necesidad»).", datos)
        pasos.append(_seguro(c, "matriz", "Matriz de despacho", p_matriz))

    # 10. solicitudes aprobadas por las vendedoras
    def p_solic():
        r = c.execute(text("SELECT l.id, l.cantidad_pedida::float8, l.cantidad_aprobada::float8, l.estado, s.solicitante_nombre, s.creada::date FROM ddmrp.solicitud_abast_linea l "
                           "JOIN ddmrp.solicitud_abast s ON s.id = l.solicitud_id WHERE s.empresa = :e AND s.bodega_id = :b AND l.producto_id = :p AND l.estado IN ('pendiente', 'aprobada') ORDER BY l.id DESC LIMIT 5"),
                      {"e": emp, "b": bod, "p": prod}).all()
        if not r:
            return None
        datos = [[f"#{x[0]} · {x[3]}", f"pidió {_n(x[1])}" + (f", aprobada {_n(x[2])}" if x[2] is not None else "") + f" · {x[4] or ''} {x[5]}"] for x in r]
        return _paso("solicitud", "Solicitudes de Sugerir abastecimiento", "info", "Hay solicitudes abiertas de esta referencia para esta tienda (las aprobadas suman a la matriz de despacho).", datos)
    sol = _seguro(c, "solicitud", "Solicitudes de Sugerir abastecimiento", p_solic)
    if sol:
        pasos.append(sol)

    # historia de los ultimos dias
    historia = []
    try:
        with c.begin_nested():
            historia = [dict(r) for r in c.execute(text("SELECT fecha::text AS fecha, zona::text AS zona, inventario::float8 AS inventario, flujo_neto::float8 AS flujo_neto, tog_aj::float8 AS tog, pct_buffer::float8 AS pct_buffer "
                                                         "FROM ddmrp.buffer_historia WHERE empresa = :e AND bodega_id = :b AND producto_id = :p ORDER BY fecha DESC LIMIT 14"),
                                                    {"e": emp, "b": bod, "p": prod}).mappings()]
    except Exception:      # noqa: BLE001
        historia = []

    # veredicto: lo primero que frena, o el resultado final
    bloq = next((p for p in pasos if p["estado"] == "bloquea"), None)
    sug = (fila or {}).get("sugerida") or 0; nec = (fila or {}).get("necesaria") or 0
    if bloq:
        ver = {"estado": "no", "titulo": "No se envía", "detalle": bloq["texto"]}
    elif fila and sug > 0 and sug + 1e-9 < nec:
        ver = {"estado": "parcial", "titulo": f"Se envía parcial: {_n(sug)} de {_n(nec)}", "detalle": next((p["texto"] for p in pasos if p["clave"] == "reparto"), "")}
    elif fila and sug > 0:
        ver = {"estado": "si", "titulo": f"Sí se sugiere enviar {_n(sug)}", "detalle": next((p["texto"] for p in pasos if p["clave"] == "motor"), "")}
    else:
        ver = {"estado": "no", "titulo": "No se envía", "detalle": "Ningún paso lo frena, pero la cantidad sugerida es 0."}
    return {"empresa": emp, "bodega": {"id": bod, "nombre": nom_b or "", "cedi": bool(ctx.get("es_cedi"))}, "producto": {"id": prod, "descripcion": (item[0] if item else "") or "", "laboratorio": lab or "", "laboratorio_nombre": lab_nombre or ""},
            "corrida": corrida, "veredicto": ver, "pasos": pasos, "competidores": ctx.get("competidores", []), "n_competidores": ctx.get("n_competidores", 0), "historia": historia}
