"""Reglas de pedido configurables desde la UI. Viven en ddmrp.parametro y las lee el motor Rust en cada corrida."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from .. import conexiones
from ..db import pg
from ..security import usuario_actual, requiere
from .maestros import _puede_global
from ..reglas_empresa import es_global_param, es_global_compras

EMPRESAS = ('05', '21')


def _emp(empresa: str | None, obligatoria: bool = False) -> str | None:
    e = (empresa or '').strip() or None
    if e and e not in EMPRESAS:
        raise HTTPException(400, 'Empresa no valida (05 Funat, 21 Stores)')
    if obligatoria and not e:
        raise HTTPException(400, 'Elige una empresa: esta regla se configura por empresa')
    return e

router = APIRouter(prefix="/reglas", tags=["reglas"])

SI_NO = [{"valor": 1, "label": "Si"}, {"valor": 0, "label": "No"}]
REGLAS = [
    dict(clave="regla_disparo", titulo="Cuando se pide",
         ayuda="Condicion sobre el flujo neto (inventario + transito - demanda calificada).",
         opciones=[{"valor": 1, "label": "Flujo neto <= TOY ajustado (zona amarilla o roja)"},
                   {"valor": 2, "label": "Flujo neto <= TOR (solo zona roja)"},
                   {"valor": 3, "label": "Flujo neto < TOG ajustado (cualquier faltante)"}]),
    dict(clave="regla_objetivo", titulo="Hasta donde se repone",
         ayuda="Nivel al que se lleva el flujo neto al pedir. Es la regla general: un laboratorio o un item puede tener la suya en el maestro 'Hasta donde se repone por laboratorio o item' (la del item gana sobre la del laboratorio, y esta sobre la general).",
         opciones=[{"valor": 1, "label": "TOG ajustado (tope verde)"}, {"valor": 2, "label": "TOY ajustado (tope amarillo)"},
                   {"valor": 3, "label": "Amarillo + mitad de la zona verde (TOY aj + (TOG aj − TOY aj) / 2)"}]),
    dict(clave="regla_redondeo", titulo="Redondeo a la unidad de despacho",
         ayuda="La cantidad faltante se lleva a un multiplo de la unidad de despacho.",
         opciones=[{"valor": 1, "label": "Hacia arriba"}, {"valor": 2, "label": "Al multiplo mas cercano"},
                   {"valor": 3, "label": "Hacia abajo"}]),
    dict(clave="sumar_vectorizacion", titulo="Sumar vectorización",
         ayuda="Agrega las unidades de vectorizacion a lo sugerido (producto nuevo o campana).", opciones=SI_NO),
    dict(clave="vectorizacion_un_solo_uso", titulo="Vectorización: un solo uso o seguir enviando",
         ayuda="Seguir enviando: la vectorización del maestro se suma en cada corrida mientras exista (hay que borrarlo a mano). Un solo uso: al marcar la sugerencia como enviada (o bajar el plano marcando enviadas) la vectorización de esa tienda y referencia vuelve a 0 en el maestro.",
         opciones=[{"valor": 0, "label": "Seguir enviando"}, {"valor": 1, "label": "Un solo uso (se borra al enviar)"}]),
    dict(clave="incluir_transito", titulo="Contar traslados abiertos (transito)",
         ayuda="Los traslados abiertos hacia la tienda suman al flujo neto.", opciones=SI_NO),
    dict(clave="restar_demanda_calificada", titulo="Restar demanda calificada",
         ayuda="Pedidos abiertos o picos conocidos restan del flujo neto.", opciones=SI_NO),
    dict(clave="cantidad_minima", titulo="Cantidad minima a sugerir", ayuda="Sugeridos menores a este valor se descartan (0 = sin minimo).",
         opciones=None),
    dict(clave="meses_historia", titulo="Meses de historia de ventas", ayuda="Incluye el mes en curso. 2 a 12.", opciones=None, min=2, max=12, entero=True),
    dict(clave="ventas_dia_meses", titulo="Meses de venta diaria por tienda", ayuda="Venta por dia de cada bodega (sin item, liviana) para las graficas dia por dia del reporte Por tienda. Incluye el mes en curso. 0 = no traerla. Se actualiza al traer las ventas.", opciones=None, min=0, max=13, entero=True),
    dict(clave="meses_retencion_ventas", titulo="Meses de ventas que se conservan", ayuda="Al traer las ventas por mes se borran las de meses anteriores a este tope (el informe usa como maximo 12). 13 a 120.", opciones=None, min=13, max=120, entero=True),
    dict(clave="pron_meses_minimos", titulo="Pronostico directo en casos nuevos (meses de venta minimos)",
         ayuda="Si una tienda o referencia tiene menos meses de venta que este numero y tiene pronostico cargado, el motor usa el pronostico tal cual como venta mensual esperada (junto con los meses que si vendio). Con mas meses, el pronostico se ajusta contra el historial (queda entre 1 y 2 veces el ADU de referencia). 0 = nunca: sin historial el pronostico se ignora.",
         opciones=None, min=0, max=12, entero=True),
    dict(clave="apertura_meses_defecto", titulo="Apertura de tienda: meses que dura el espejo (por defecto)",
         ayuda="En Apertura de tienda cada tienda nueva puede tener su propia duracion; este es el valor que aparece por defecto. Mientras la tienda tenga menos meses de venta que esto, el motor usa su pronostico del maestro tal cual. El mes de apertura cuenta completo aunque la tienda abra a final de mes. No puede pasar de los meses de historia.",
         opciones=None, min=1, max=12, entero=True),
    dict(clave="apertura_factor_defecto", titulo="Apertura de tienda: factor por defecto",
         ayuda="Multiplica la venta de la tienda espejo para proponer el pronostico de la tienda nueva (1 = igual que la espejo, 0.8 = 20 % menos).", opciones=None, min=0.1, max=10),
    dict(clave="apertura_base_meses", titulo="Apertura de tienda: meses de venta de la espejo que se promedian",
         ayuda="Cuantos meses cerrados de venta de la tienda espejo se promedian para proponer el pronostico (no cuenta el mes en curso ni los meses anteriores a la apertura de la espejo).",
         opciones=None, min=1, max=12, entero=True),
    dict(clave="pron_calculado", titulo="Forecast: calcularlo del historial",
         ayuda="Si: el forecast (el que entra al ADU)): un ADU de referencia con las ventas de la ventana, el buffer de ese ADU y, de ahi, el pronostico ajustado a 30-60 dias de inventario. No: se usa el valor estatico del maestro de pronosticos.",
         opciones=[{"valor": 1, "label": "Si: calculado del historial"}, {"valor": 0, "label": "No: valor del maestro de pronosticos"}]),
    dict(clave="pron_divisor", titulo="Forecast calculado: divisor entre TOY aj y TOG aj",
         ayuda="Pronostico = TOY aj + (TOG aj - TOY aj) / divisor del buffer del ADU de referencia.", opciones=None, min=1, max=10),
    dict(clave="meses_adu", titulo="Meses que entran al ADU (+ forecast)", ayuda="1 hasta los meses de historia.", opciones=None, min=1, max=12, entero=True),
    dict(clave="cedi_solo_ubicaciones_validas", titulo="Inventario del CEDI: qué ubicaciones cuentan",
         ayuda="Siesa guarda la existencia del CEDI por ubicación. Sí: solo cuentan las ubicaciones ACTIVAS y COMPROMETIBLES (no suman averías, devoluciones, novedades, feria ni las inactivas). No: cuenta toda la existencia de la bodega. Se lee en Siesa cada vez que se refresca el inventario del CEDI.",
         opciones=[{"valor": 1, "label": "Sí: solo ubicaciones activas y comprometibles"}, {"valor": 0, "label": "No: toda la existencia de la bodega"}]),
    dict(clave="cedi_regla_reparto", titulo="Si el inventario del CEDI no alcanza",
         ayuda="Se aplica en cada corrida del motor, sumando la necesidad de la referencia en TODAS las tiendas. El inventario es el fresco de la bodega del CEDI (PT001) menos la reserva por item. Si la necesidad total cabe, cada tienda recibe lo que pide.",
         opciones=[{"valor": 1, "label": "Proporcional a la rotación de cada tienda (ADU): (rotación de la tienda / rotación total) × inventario del CEDI"},
                   {"valor": 4, "label": "Proporcional a lo que pide cada tienda: (necesidad de la tienda / necesidad total) × inventario del CEDI"},
                   {"valor": 2, "label": "Repartir parejo (igual a cada tienda hasta cubrir su necesidad)"},
                   {"valor": 3, "label": "Dar prioridad a la tienda mas critica (menor % de buffer)"},
                   {"valor": 5, "label": "Por clase de tienda: primero las A, luego B y C (dentro de cada clase, proporcional a la rotación)"},
                   {"valor": 0, "label": "No limitar (ignora el inventario del CEDI)"}]),
    dict(clave="clase_tienda_meses", titulo="Clase de tienda (ABC): meses de venta que se miden",
         ayuda="La clase A/B/C de cada tienda se calcula con su venta neta (sin IVA) de los ultimos meses cerrados, comparada con las demas tiendas de su empresa. Se recalcula en cada corrida del motor. En Maestros > Clase de tienda se puede fijar a mano. Sirve de desempate en el reparto del CEDI (si dos tiendas empatan, gana la mejor clase) y para la regla 'Por clase de tienda'.",
         opciones=None, min=1, max=12, entero=True),
    dict(clave="clase_tienda_corte_a", titulo="Clase de tienda (ABC): % de la venta que cubre la clase A",
         ayuda="Las tiendas que mas venden, hasta juntar este % de la venta total de la empresa, son A. La que cruza el corte queda en A.", opciones=None, min=1, max=100),
    dict(clave="clase_tienda_corte_b", titulo="Clase de tienda (ABC): % acumulado hasta la clase B",
         ayuda="Despues de las A, las tiendas que sigan hasta llegar a este % acumulado son B; el resto son C. Debe ser mayor que el corte A.", opciones=None, min=1, max=100),
    dict(clave="valor_minimo_envio", titulo="Valor mínimo del despacho a una tienda ($)",
         ayuda="Valor de lo que se envía a una tienda, a costo promedio. Si está por debajo, la Matriz de despacho no deja enviarla (ni exportar su plano). 0 = sin mínimo. Si aún no hay costos cargados no se aplica.",
         opciones=None, min=0, max=1e12),
    dict(clave="inv_tiendas_resta_comprometido", titulo="Inventario de las tiendas: restar lo comprometido",
         ayuda="No: el inventario es la existencia, como en el reporte 'Existencia a la fecha por bodega' de Siesa. Sí: existencia menos la cantidad comprometida. (El CEDI siempre descuenta lo comprometido.) Se aplica en el siguiente ETL.",
         opciones=[{"valor": 0, "label": "No: existencia (como Siesa)"}, {"valor": 1, "label": "Sí: existencia − comprometido"}]),
    dict(clave="inv_tiendas_resta_sin_acumular", titulo="Inventario de las tiendas: restar ventas sin acumular",
         ayuda="Sí: al inventario de la tienda se le restan las ventas del POS que aún no se han acumulado (salida sin confirmar), igual que el 'disponible' de Siesa; esas unidades ya salieron del estante y todavía no están en la demanda histórica. No: solo la existencia. No aplica al CEDI. Se aplica en el siguiente ETL.",
         opciones=[{"valor": 1, "label": "Sí: restar ventas sin acumular"}, {"valor": 0, "label": "No"}]),
    dict(clave="etl_traer_ventas", titulo="El ETL trae las ventas por mes de Siesa",
         ayuda="Si: cada corrida del ETL (y la nocturna) trae las ventas. No: solo con el boton 'Traer ventas por mes' de Maestros.", opciones=SI_NO),
    dict(clave="ventas_todas_tiendas", titulo="Ventas de todas las tiendas de Siesa (no solo las de la Bitácora)",
         ayuda="Sí: se traen las ventas por mes de todas las tiendas del catálogo de Siesa (Maestros > Traer tiendas de Siesa) y suman a la demanda del CEDI y a Necesidades de compra, estén o no en la Bitácora. No: solo las tiendas de la Bitácora. Las tiendas que no están en la Bitácora no tienen buffer ni envíos, solo aportan demanda al CEDI. Tras cambiarla: Traer tiendas, Traer ventas por mes y correr el motor.", opciones=SI_NO),
    dict(clave="solo_items_activos", titulo="Solo items ACTIVOS en el modelo",
         ayuda="Si: los items inactivos o bloqueados en Siesa (extension del item, f121_ind_estado) no entran al ETL, al motor, a la matriz de despacho ni a los controles. No: entran todos. Un item REC se trata como su original, aunque el REC este inactivo. Tras cambiarla corre el ETL y el motor.", opciones=SI_NO),
    dict(clave="ocultar_categorias_en_informes", titulo="Informes sin las categorías ocultas (Suministros)",
         ayuda="Si: Alertas, Control, Salud, Clasificación, Auditoría, Lanzamientos, Tienda e Informes de compras no muestran las categorías marcadas en Maestros > Criterios comprables (columna ocultar_informes; hoy Suministros). No: las muestran. No afecta el abastecimiento: el motor, la matriz de despacho y Necesidades de compra siguen viendo todo.", opciones=SI_NO),
    dict(clave="rec_suma_original", titulo="Items REC se suman a su original",
         ayuda="Si: un item cuya descripcion empieza por REC cuenta como su original (el SKU sin el primer digito: 2190340 -> 190340): su inventario, transito y ventas se suman al original y el REC sale del calculo. Los pares se ven y se corrigen en Maestros > Items REC. Tras cambiarla corre el motor.", opciones=SI_NO),
    dict(clave="vectorizacion_en_adu", titulo="Vectorización como piso del ADU (referencias en promoción)",
         ayuda="Si la referencia está en promoción (indicativo 1) y el promedio de los últimos meses + forecast es MENOR que la vectorización, el ADU con que se calculan las zonas del buffer parte de la vectorización en vez de ese promedio. Sin promoción o con promedio mayor, no cambia nada.",
         opciones=[{"valor": 1, "label": "Sí: la vectorización es el piso del ADU en promoción"}, {"valor": 0, "label": "No: el ADU sale solo del historial y el forecast"}]),
    dict(clave="vectorizacion_piso_pronostico", titulo="Vectorización como piso del ADU del pronóstico (modelo de excel)",
         ayuda="Sí: la vectorización es siempre el piso del promedio de ventas con el que se calcula el pronóstico (haya o no promoción), como en el Excel. No: solo cuenta como piso del ADU principal en promoción (regla anterior). Es lo que más mueve ítems al comparar con su modelo.",
         opciones=[{"valor": 0, "label": "No: como estaba"}, {"valor": 1, "label": "Sí: piso siempre (excel)"}]),
    dict(clave="promo_en_pronostico", titulo="Promoción dentro del pronóstico calculado",
         ayuda="Sí: el pronóstico calculado del historial aplica las cotas de promoción (así estaba). No: el pronóstico sale con el buffer sin promoción, como el Excel. La promoción sigue ajustando el TOG del buffer principal en ambos casos.",
         opciones=[{"valor": 1, "label": "Sí: aplica cotas de promoción"}, {"valor": 0, "label": "No: pronóstico sin promoción (Excel)"}]),
    dict(clave="reglas_arranque", titulo="Reglas de arranque (tienda sin inventario ni ventas)",
         ayuda="Sí: una tienda de las listadas en Maestros > «Reglas de arranque: tiendas» (por prefijo, ej. SV) con inventario 0 y sin ventas, de un item del laboratorio configurado (019), recibe 2 unidades, o 3 si el item está en promoción (indicativo 1), redondeadas hacia arriba al múltiplo de la unidad de despacho (regla de arranque del Excel). Reemplaza la sugerencia normal solo en ese caso.",
         opciones=[{"valor": 0, "label": "No"}, {"valor": 1, "label": "Sí (excel)"}]),
    dict(clave="arranque_laboratorio", titulo="Reglas de arranque: laboratorio", ayuda="Código numérico del laboratorio al que aplican (19 = laboratorio 019). 0 = cualquier laboratorio.", opciones=None, min=0, max=999, entero=True),
    dict(clave="arranque_unidades", titulo="Reglas de arranque: unidades", ayuda="Unidades que se piden en el arranque (sin promoción), antes de redondear al múltiplo de despacho.", opciones=None, min=0, max=50, entero=True),
    dict(clave="arranque_unidades_promo", titulo="Reglas de arranque: unidades con promoción", ayuda="Unidades que se piden en el arranque si el item está en promoción (indicativo 1).", opciones=None, min=0, max=50, entero=True),
    dict(clave="rit_abiertas_transito", titulo="Requisiciones RIT pendientes cuentan como tránsito",
         ayuda="Sí: el saldo de las requisiciones RIT (abastecimiento a tiendas) que el CEDI aún no despacha, es decir lo requerido menos lo ya despachado, se suma al tránsito de la tienda. Sin esto, mientras no exista el traslado en Siesa la tienda vuelve a pedir lo ya pedido. No: solo cuentan los traslados ya despachados. Se aplica en el siguiente ETL.",
         opciones=[{"valor": 1, "label": "Sí: cuentan como tránsito"}, {"valor": 0, "label": "No: solo traslados despachados"}]),
    dict(clave="rit_incluir_aprobadas", titulo="Requisiciones RIT: contar también las Aprobadas",
         ayuda="No: solo cuentan las líneas Comprometidas (el CEDI ya las reservó para despachar). Sí: también las Aprobadas, que el CEDI aún no compromete y pueden no salir nunca (por ejemplo sin stock). Se aplica en el siguiente ETL.",
         opciones=[{"valor": 0, "label": "No: solo las Comprometidas"}, {"valor": 1, "label": "Sí: también las Aprobadas"}]),
    dict(clave="rit_dias_historia", titulo="Requisiciones RIT: antigüedad máxima que cuenta como tránsito (días)",
         ayuda="Una requisición RIT abierta hace más días que esto NO suma al tránsito (una vieja sin cerrar en Siesa inflaría el tránsito para siempre). 0 = sin límite (hasta 365 días). Las viejas igual generan la alerta del item. Se aplica en el siguiente ETL.",
         opciones=None, min=0, max=365, entero=True),
    dict(clave="rit_alerta_dias", titulo="Requisiciones RIT: alerta en el item después de (días)",
         ayuda="Si un item tiene una requisición RIT COMPROMETIDA (el CEDI la reservó) hace más de estos días sin despacharse, sale la columna «RIT abierto (d)» y la fila resaltada en el Control y en la Matriz de despacho: hay que despacharla o anularla en Siesa. Las Aprobadas (aún sin comprometer) no generan alerta. Se aplica en el siguiente ETL.",
         opciones=None, min=1, max=365, entero=True),
    dict(clave="pipeline_auto", titulo="Corrida automática (ETL + motor)",
         ayuda="Si: el ETL y el motor de esta empresa corren solos a la hora indicada. No: no corre nada solo para esta empresa; el personal lo lanza cuando lo necesite (botón de correr el pipeline). Útil mientras una empresa está en pruebas o sin usar. Se configura por empresa y se aplica en menos de un minuto, sin reiniciar.",
         opciones=[{"valor": 1, "label": "Sí: corre sola a la hora indicada"}, {"valor": 0, "label": "No: solo cuando alguien la lance a mano"}]),
    dict(clave="pipeline_hora", titulo="Corrida automática: hora", ayuda="Hora de Colombia (0 a 23) a la que corre sola. Si el backend está apagado a esa hora, la corrida se pierde ese día (tolera hasta 30 minutos de retraso).", opciones=None, min=0, max=23, entero=True),
    dict(clave="pipeline_minuto", titulo="Corrida automática: minuto", ayuda="Minuto (0 a 59) de esa hora.", opciones=None, min=0, max=59, entero=True),
    dict(clave="pipeline_cada_dias", titulo="Corrida automática: cada cuántos días", ayuda="1 = todos los días, 2 = un día por medio, 7 = una vez por semana. Cuenta desde la última vez que corrió sola.", opciones=None, min=1, max=30, entero=True),
    dict(clave="retener_dias", titulo="Dias de historial que se conservan", ayuda="Para la vista de cambios en un periodo: se guarda la ultima corrida de cada dia. 7 a 730.", opciones=None, min=7, max=730, entero=True),
    dict(clave="mult_cota_max_promo", titulo="Multiplicador de cota maxima en promocion", ayuda="Hoja Modelo AZ.", opciones=None),
    dict(clave="tope_cota_max_promo", titulo="Tope de la cota maxima en promocion", ayuda="Hoja Modelo AZ: la cota maxima ajustada (cota x multiplicador) no pasa de este valor. 2 = 200 %. 0 = sin tope.", opciones=None),
    dict(clave="mult_cota_min_promo", titulo="Multiplicador de cota minima en promocion", ayuda="Hoja Modelo BA.", opciones=None),
    dict(clave="adu_bajo_min", titulo="ADU bajo: desde", ayuda="Entre desde y hasta, ZRB = 0.", opciones=None),
    dict(clave="adu_bajo_max", titulo="ADU bajo: hasta", ayuda="Entre desde y hasta, ZRB = 0.", opciones=None),
    dict(clave="despacho_destino", titulo="Despacho a Siesa: envío por el BPM",
         ayuda="Solo archivo: se sigue generando el plano de Excel y no se envía nada. BPM: en la matriz aparece «Enviar a Siesa (BPM)»; DDMRP arma el plano de la requisición (RIT) y el BPM lo crea en Siesa. Requiere la URL y el secreto del BPM (Reglas de compras > Conexión con el BPM).",
         opciones=[{"valor": 0, "label": "Solo archivo de Excel"}, {"valor": 1, "label": "Enviar al BPM (crea la requisición en Siesa)"}]),
    dict(clave="despacho_requiere_aprobacion", titulo="Despacho a Siesa: aprobación en el BPM",
         ayuda="No (por defecto): el despacho ya se aprobó en la matriz y el BPM lo crea en Siesa sin más pasos. Sí: el BPM crea una tarea de revisión y solo lo crea en Siesa cuando un aprobador del grupo despacho_aprobadores lo aprueba. Si falla el envío a Siesa, el BPM avisa por correo en ambos casos.",
         opciones=[{"valor": 0, "label": "No: se crea en Siesa sin aprobación"}, {"valor": 1, "label": "Sí: un aprobador lo revisa en el BPM"}]),
    dict(clave="despacho_rec_primero", titulo="Despacho: sacar primero el REC (recodificado)",
         ayuda="El cálculo suma cada item REC a su original (regla «Items REC se suman a su original»), así que el motor pide una sola cantidad. Con esta regla, al armar el plano de Siesa o el envío por el BPM esa cantidad se parte: primero sale lo que tenga el CEDI del REC (hasta agotarlo, repartido entre las tiendas por orden de bodega) y el resto con la referencia del original. Así se evacúa el inventario recodificado antes que el regular. No: todo se envía con la referencia del original. No aplica si los REC no se suman a su original.",
         opciones=[{"valor": 1, "label": "Sí: el REC con stock sale primero"}, {"valor": 0, "label": "No: todo con la referencia del original"}]),
    dict(clave="despacho_archivos", titulo="Despacho a Siesa: archivos por envío",
         ayuda="Un archivo por DIA de abastecimiento: todas las tiendas del día viajan juntas (un documento por tienda). Un archivo por tienda: cada tienda es su propio envío y, si una falla, las demás salen igual.",
         opciones=[{"valor": 1, "label": "Uno por DIA de abastecimiento"}, {"valor": 2, "label": "Uno por tienda"}]),
]
CLAVES = {r["clave"]: r for r in REGLAS}


@router.get("")
def listar(empresa: str | None = None, user=Depends(usuario_actual)):
    """Reglas de pedido. Con `empresa` el valor es el vigente para ella (propio o, si no lo cambio, el general) y `propio` dice si lo cambio; sin empresa, el general."""
    e = _emp(empresa)
    with pg.connect() as c:
        if e:
            vals = {k: (v, pr) for k, v, pr in c.execute(text("SELECT clave, valor::float8, propio FROM ddmrp.v_parametro WHERE empresa = :e"), {"e": e}).all()}
        else:
            vals = {k: (v, False) for k, v in c.execute(text("SELECT clave, valor::float8 FROM ddmrp.parametro")).all()}
    return [{**r, "valor": vals.get(r["clave"], (None, False))[0], "propio": bool(e) and vals.get(r["clave"], (None, False))[1], "global": es_global_param(r["clave"])} for r in REGLAS]


# ---- A que tiendas se reparte el inventario del CEDI cuando no alcanza ----
@router.get("/reparto-dias")
def reparto_dias(empresa: str | None = None, user=Depends(usuario_actual)):
    """DIAs elegidos (vacio = todas las tiendas) y los DIAs que existen con cuantas tiendas tiene cada uno, de la empresa."""
    e = _emp(empresa, True)
    with pg.connect() as c:
        elegidos = [r[0] for r in c.execute(text("SELECT dia FROM ddmrp.reparto_dia WHERE empresa = :e ORDER BY dia"), {"e": e}).all()]
        dias = [{"dia": d, "tiendas": n} for d, n in c.execute(text("SELECT dia, count(*) FROM ddmrp.bodega_dia WHERE empresa = :e GROUP BY dia ORDER BY dia"), {"e": e}).all()]
        por_clase = bool(c.execute(text("SELECT por_clase FROM ddmrp.reparto_modo WHERE empresa = :e"), {"e": e}).scalar())
        cl_elegidas = [r[0] for r in c.execute(text("SELECT clase FROM ddmrp.reparto_clase WHERE empresa = :e ORDER BY clase"), {"e": e}).all()]
        clases = [{"clase": k, "tiendas": n} for k, n in c.execute(text("SELECT clase, count(*) FROM ddmrp.v_tienda_clase WHERE empresa = :e AND clase IS NOT NULL GROUP BY clase ORDER BY clase"), {"e": e}).all()]
    return {"elegidos": elegidos, "dias": dias, "por_clase": por_clase, "clases_elegidas": cl_elegidas, "clases": clases}


class Dias(BaseModel):
    dias: list[int] | None = None        # None = no tocar los DIAs
    por_clase: bool | None = None        # True = repartir por clasificacion de tienda (A/B/C) en vez de por DIA
    clases: list[str] | None = None      # clases elegidas (vacio = todas); None = no tocarlas
    empresa: str | None = None


@router.put("/reparto-dias")
def cambiar_reparto_dias(body: Dias, user=Depends(requiere("editar_reglas"))):
    if not _puede_global(user):
        raise HTTPException(403, "Requiere permiso de edicion sobre todas las bodegas")
    e = _emp(body.empresa, True)
    with pg.begin() as c:
        def audit(llave, a, n):
            c.execute(text("INSERT INTO ddmrp.config_audit (tabla, llave, campo, valor_anterior, valor_nuevo, usuario) VALUES ('reglas', :ll, 'valor', :a, :n, :u)"),
                      {"ll": f"{llave} [{e}]", "a": a, "n": n, "u": user["nombre"]})
        if body.dias is not None:
            ant = [r[0] for r in c.execute(text("SELECT dia FROM ddmrp.reparto_dia WHERE empresa = :e ORDER BY dia"), {"e": e}).all()]
            existentes = {r[0] for r in c.execute(text("SELECT DISTINCT dia FROM ddmrp.bodega_dia WHERE empresa = :e"), {"e": e}).all()}
            nuevos = sorted(set(body.dias))
            if set(nuevos) - existentes:
                raise HTTPException(400, f"DIA(s) sin tiendas: {sorted(set(nuevos) - existentes)}")
            c.execute(text("DELETE FROM ddmrp.reparto_dia WHERE empresa = :e"), {"e": e})
            for d in nuevos:
                c.execute(text("INSERT INTO ddmrp.reparto_dia (empresa, dia) VALUES (:e, :d)"), {"e": e, "d": d})
            audit("reparto_dias", ",".join(map(str, ant)) or "todas", ",".join(map(str, nuevos)) or "todas")
        if body.por_clase is not None:
            ant = bool(c.execute(text("SELECT por_clase FROM ddmrp.reparto_modo WHERE empresa = :e"), {"e": e}).scalar())
            c.execute(text("INSERT INTO ddmrp.reparto_modo (empresa, por_clase) VALUES (:e, :p) ON CONFLICT (empresa) DO UPDATE SET por_clase = EXCLUDED.por_clase"), {"e": e, "p": body.por_clase})
            audit("reparto_modo", "clasificacion" if ant else "dias", "clasificacion" if body.por_clase else "dias")
        if body.clases is not None:
            nuevas = sorted({x.strip().upper() for x in body.clases if x and x.strip()})
            if set(nuevas) - {"A", "B", "C"}:
                raise HTTPException(400, f"Clase(s) invalida(s): {sorted(set(nuevas) - {'A', 'B', 'C'})}")
            ant = [r[0] for r in c.execute(text("SELECT clase FROM ddmrp.reparto_clase WHERE empresa = :e ORDER BY clase"), {"e": e}).all()]
            c.execute(text("DELETE FROM ddmrp.reparto_clase WHERE empresa = :e"), {"e": e})
            for k in nuevas:
                c.execute(text("INSERT INTO ddmrp.reparto_clase (empresa, clase) VALUES (:e, :k)"), {"e": e, "k": k})
            audit("reparto_clases", ",".join(ant) or "todas", ",".join(nuevas) or "todas")
    return {"ok": True, "aviso": "Se aplica en la proxima corrida del motor (o con 'Recalcular ahora')."}


class Cambio(BaseModel):
    valor: float
    empresa: str | None = None


# ---- Reglas de compras: viven en ddmrp.compras_config (las leen Necesidades de compra y las OC) ----
REGLAS_COMPRAS = [
    dict(grupo="Necesidades de compra", clave="pedido_minimo_bloquea", titulo="Proveedores bajo su pedido mínimo",
         ayuda="Qué pasa con un proveedor cuyo valor a pedir no llega a su pedido mínimo (se configura por proveedor en Maestros de compras).",
         opciones=[{"valor": 0, "label": "Se muestran con alerta (no se bloquean)"}, {"valor": 1, "label": "Se bloquean y no se muestran"}]),
    dict(grupo="Necesidades de compra", clave="poca_historia_meses", titulo="Poca historia: meses con venta",
         ayuda="Un ítem con menos de estos meses con venta (en los últimos 12) se marca «poca historia». Es solo una alerta, no bloquea.", opciones=None, min=1, max=12, entero=True),
    dict(grupo="Necesidades de compra", clave="frecuencia_defecto", titulo="Frecuencia de compra por defecto (días)",
         ayuda="Cada cuántos días se le compra a un proveedor que no tiene la suya. Define el tamaño de la zona verde del buffer del CEDI.", opciones=None, min=1, max=365, entero=True),
    dict(grupo="Necesidades de compra", clave="transito_ignorar_dias", titulo="Ignorar tránsito de OC con atraso mayor a (días)",
         ayuda="Una OC abierta en Siesa cuya fecha esperada pasó hace más de estos días NO cuenta como tránsito en el buffer del CEDI (casi siempre son saldos de pedidos parciales que no van a llegar, y inflan el flujo neto). 0 = contar todas. Se aplica al recalcular el CEDI o correr el motor.",
         opciones=None, min=0, max=3650, entero=True),
    dict(grupo="Necesidades de compra", clave="pedir_en_verde", titulo="Pedir también en zona verde",
         ayuda="No: se pide solo cuando el flujo neto cae a zona amarilla o roja (DDMRP puro). Sí: también cuando está en verde, hasta el tope verde (deja más colchón y más inventario). Cada proveedor puede tener el suyo en Maestros de compras › Proveedores (columna «Pedir en verde»); si no lo tiene, rige esta regla. Se aplica al recalcular el CEDI o correr el motor.",
         opciones=[{"valor": 0, "label": "No: solo amarillo y rojo"}, {"valor": 1, "label": "Sí: también en verde"}]),
    dict(grupo="Necesidades de compra", clave="compras_sin_movimiento", titulo="Mostrar ítems sin movimiento (necesidad 0)",
         ayuda="No: en Necesidades solo salen los ítems que el buffer del CEDI calcula, es decir los que tienen ventas, inventario en el CEDI u OC abiertas; un ítem nuevo no aparece hasta tener alguno. Sí: también salen los ítems de compra activos sin movimiento, con necesidad 0 y la zona «SIN MOV.», para que compras les ponga la cantidad a mano. Se ven con «Incluir ítems sin necesidad» encendido.",
         opciones=[{"valor": 0, "label": "No: solo los que calcula el buffer"}, {"valor": 1, "label": "Sí: también los ítems sin movimiento"}]),
    dict(grupo="Órdenes de compra (revisión en el BPM)", clave="oc_destino", titulo="Envío de las OC",
         ayuda="A dónde van las OC al enviarlas desde Necesidades de compra. Pausado: no se envía nada (útil en pruebas; la vista previa sigue funcionando). Directo a Siesa: se crean en Siesa ya aprobadas, sin pasar por nadie. Al BPM: allí se revisa y aprueba, se crea en Siesa, se genera el PDF y se envía el correo al proveedor.",
         opciones=[{"valor": 0, "label": "Pausado: no se envía ninguna OC"}, {"valor": 1, "label": "Directo a Siesa (sin BPM, sin correo al proveedor)"}, {"valor": 2, "label": "Al BPM (revisión, Siesa, PDF y correo al proveedor)"}]),
    dict(grupo="Órdenes de compra (revisión en el BPM)", clave="oc_umbral_total", titulo="Total hasta el cual una OC sin desvíos no se revisa ($)",
         ayuda="Total (con IVA, en pesos) hasta el cual una OC SIN desvíos se crea sin revisión en el BPM. 0 = toda OC pasa por revisión.", opciones=None, min=0, max=1e12),
    dict(grupo="Órdenes de compra (revisión en el BPM)", clave="oc_desvio_cant_pct", titulo="Desvío de cantidad que manda a revisión (%)",
         ayuda="Una línea pasa a revisión si la cantidad se aparta más de este % de la cantidad calculada (sugerida).", opciones=None, min=0, max=1000),
    dict(grupo="Órdenes de compra (revisión en el BPM)", clave="oc_desvio_cant_min", titulo="Desvío de cantidad: solo si la sugerida supera (unidades)",
         ayuda="La regla de cantidad solo se evalúa si la cantidad calculada (sugerida) supera estas unidades; así pedir 2 en vez de 1 no dispara revisión.", opciones=None, min=0, max=1e9),
    dict(grupo="Órdenes de compra (revisión en el BPM)", clave="oc_desvio_costo_pct", titulo="Subida de costo que manda a revisión (%)",
         ayuda="Una línea pasa a revisión si el costo editado sube más de este % frente a la cotización (manual › Siesa › última compra).", opciones=None, min=0, max=1000),
    dict(grupo="Órdenes de compra (revisión en el BPM)", clave="oc_exigir_entiendo", titulo="Confirmar antes de enviar la OC",
         ayuda="Si: para enviar una OC hay que marcar la casilla «Entiendo que se envía al BPM». No: no se pide esa confirmación.",
         opciones=[{"valor": 1, "label": "Sí: pedir la confirmación"}, {"valor": 0, "label": "No"}]),
    dict(grupo="Órdenes de compra (revisión en el BPM)", clave="oc_listado_dias", titulo="OC enviadas: días que muestra el listado",
         ayuda="Días hacia atrás que muestra por defecto el listado de OC enviadas (se puede cambiar con los filtros de la pantalla).", opciones=None, min=1, max=3650, entero=True),
    dict(grupo="Órdenes de compra (revisión en el BPM)", clave="oc_email_proveedor", titulo="Enviar la OC por correo al proveedor",
         ayuda="Sí: al terminar el proceso en el BPM, el correo con el PDF le llega al proveedor (a los correos de su maestro). No: no se le envía nada (úsalo mientras pruebas, para que nada llegue a un proveedor real).",
         opciones=[{"valor": 1, "label": "Sí: enviar al proveedor"}, {"valor": 0, "label": "No: no enviar nada (pruebas)"}]),
    dict(grupo="Órdenes de compra (revisión en el BPM)", clave="oc_exigir_email", titulo="Exigir correo del proveedor para montar la OC",
         ayuda="Sí: no se puede montar la OC de un proveedor que no tenga correo en el maestro (el correo se puede agregar en la vista por proveedor de Necesidades de compra). No: se monta igual.",
         opciones=[{"valor": 1, "label": "Sí: no dejar montar sin correo"}, {"valor": 0, "label": "No"}]),
    dict(grupo="Tablero de compras", clave="tablero_dias_trabada", titulo="OC trabada: días sin cerrar",
         ayuda="Una OC sin cerrar (borrador, enviando, incierta, con error o en el BPM) por más de estos días sale como trabada.", opciones=None, min=0, max=365, entero=True),
    dict(grupo="Tablero de compras", clave="tablero_leadtime_defecto", titulo="Lead time por defecto para «pedido y no recibido» (días)",
         ayuda="Una OC creada en Siesa y sin cumplir pasada esta cantidad de días (o el lead time del proveedor, si lo tiene) sale como pedida y no recibida.", opciones=None, min=1, max=365, entero=True),
    dict(grupo="Tablero de compras", clave="tablero_dias_cumplimiento", titulo="Cumplimiento: días hacia atrás",
         ayuda="Ventana del bloque de cumplimiento del proceso (OC creadas, desvíos de cantidad y costo, tiempos).", opciones=None, min=1, max=365, entero=True),
    dict(grupo="Tablero de compras", clave="tablero_cache_horas", titulo="Guardar «Qué pedir hoy» (horas)",
         ayuda="El bloque «Qué pedir hoy» recalcula todas las necesidades y es lo que hace lento el tablero. Se guarda estas horas por usuario para que abrirlo sea inmediato (el botón Actualizar lo recalcula). 0 = no guardar.", opciones=None, min=0, max=72, entero=True),
    dict(grupo="Tablero de compras", clave="tablero_top", titulo="Filas por lista",
         ayuda="Cuántas filas muestra cada lista del tablero.", opciones=None, min=5, max=200, entero=True),
    dict(grupo="Reportes de compras", clave="rep_auto", titulo="Actualizar los reportes solos",
         ayuda="Sí: una vez al día, a la hora de abajo, se traen de Siesa las ventas, compras y OTIF de los informes Ventas por producto y Proveedor / PT. No: solo con el botón «Actualizar datos» del informe.",
         opciones=[{"valor": 1, "label": "Sí"}, {"valor": 0, "label": "No: solo con el botón"}]),
    dict(grupo="Reportes de compras", clave="rep_hora", titulo="Corrida automática: hora",
         ayuda="Hora de Colombia (0 a 23). Es independiente del ETL del motor: conviene una hora en que no corra el pipeline nocturno ni el motor; si hay otra tarea corriendo espera y lo intenta de nuevo a los pocos minutos.", opciones=None, min=0, max=23, entero=True),
    dict(grupo="Reportes de compras", clave="rep_minuto", titulo="Corrida automática: minuto",
         ayuda="Minuto de la hora de arriba (0 a 59). Se revisa cada 10 minutos, así que puede arrancar hasta 10 minutos después.", opciones=None, min=0, max=59, entero=True),
    dict(grupo="Reportes de compras", clave="rep_abast_desde", titulo="% de abastecimiento: contar desde (AAAAMMDD)",
         ayuda="Primer día de la foto diaria del buffer que cuenta para el % de abastecimiento de Indicadores de compras (ej. 20261026). Los días anteriores no se cuentan, por ejemplo fotos de pruebas. 0 = se cuentan todos los días con foto. Al cambiarlo, pulsa Recalcular en el informe.", opciones=None, min=0, max=99991231, entero=True),
    dict(grupo="Reportes de compras", clave="rep_cada_dias", titulo="Corrida automática: cada cuántos días",
         ayuda="1 = todos los días; 2 = día por medio; 7 = una vez a la semana. Cuenta desde la última actualización, sea automática o con el botón.", opciones=None, min=1, max=30, entero=True),
    dict(grupo="Reportes de compras", clave="rep_recalcular_compras", titulo="Corrida automática: también recalcular las necesidades de compra",
         ayuda="Sí: en la misma corrida automática (misma hora, minuto y días de arriba) se recalculan antes las necesidades de compra: inventario fresco del CEDI, órdenes de compra abiertas de Siesa y buffer del CEDI, igual que el botón «Recalcular» de Necesidades. Sirve para que compras no quede desactualizado si el ETL del motor está apagado. No refresca las ventas ni las tiendas (eso lo hace el ETL) y necesita que el motor haya corrido al menos una vez. No: solo se actualizan los reportes.",
         opciones=[{"valor": 1, "label": "Sí"}, {"valor": 0, "label": "No: solo los reportes"}]),
    dict(grupo="Reportes de compras", clave="rep_calcular_indicadores", titulo="Corrida automática: también calcular los indicadores de compras",
         ayuda="Sí: en la misma corrida automática (misma hora, minuto y días de arriba) se calculan los indicadores de compras (GMROI, abastecimiento, bandas) y se guardan en la base; el informe «Indicadores de compras» solo lee eso, así abre rápido y no compite con el motor ni el ETL. También se puede calcular con el botón del informe.",
         opciones=[{"valor": 1, "label": "Sí"}, {"valor": 0, "label": "No: solo con el botón"}]),
    dict(grupo="Reportes de compras", clave="rep_meses_historia", titulo="Meses de historia que se traen",
         ayuda="Cuántos meses hacia atrás se cargan de Siesa en la primera actualización (o con «Recarga completa»). El año completo que muestran los informes sale de aquí.", opciones=None, min=12, max=120, entero=True),
    dict(grupo="Reportes de compras", clave="rep_meses_refresco", titulo="Meses que se releen en cada actualización",
         ayuda="Después de la primera carga solo se vuelven a leer los últimos N meses (incluye el actual): captura documentos que se contabilizan tarde sin releer toda la historia.", opciones=None, min=1, max=24, entero=True),
    dict(grupo="Reportes de compras", clave="rep_otif_dias_tolerancia", titulo="OTIF: días de gracia en la fecha pactada",
         ayuda="Una entrega cuenta como a tiempo si la última entrada llegó a más tardar la fecha pactada en la OC más estos días. 0 = exacto.", opciones=None, min=0, max=60, entero=True),
    dict(grupo="Reportes de compras", clave="rep_otif_pct_completo", titulo="OTIF: % de lo pedido para contar como completa",
         ayuda="Una línea de OC cuenta como completa si lo recibido es al menos este % de lo pedido (98 tolera un faltante del 2 %; 100 = exacto).", opciones=None, min=50, max=100),
    dict(grupo="Reportes de compras", clave="rep_otif_excluir_regularizadas", titulo="OTIF: ignorar OC montadas después de la entrada",
         ayuda="Sí: una OC creada el mismo día de la entrada (o después) es una regularización y no mide al proveedor, así que no entra al % a tiempo ni al % completo.",
         opciones=[{"valor": 1, "label": "Sí: no contarlas"}, {"valor": 0, "label": "No: contarlas"}]),
    dict(grupo="Reportes de compras", clave="rep_plan_categoria", titulo="Plan de criterios de la CATEGORÍA",
         ayuda="Número del plan de criterios de Siesa que es la categoría (1 = plan 001: productos Funat / de terceros / maquila). Filtra y muestra la categoría en los reportes.", opciones=None, min=1, max=999, entero=True),
    dict(grupo="Reportes de compras", clave="rep_plan_accion", titulo="Plan de criterios de la ACCIÓN",
         ayuda="Número del plan de criterios de Siesa que es la acción del producto (3 = plan 003). Es uno de los filtros de los reportes.", opciones=None, min=1, max=999, entero=True),
]
CLAVES_COMPRAS = {r["clave"]: r for r in REGLAS_COMPRAS}


@router.get("/compras")
def listar_compras(empresa: str | None = None, user=Depends(requiere("ver_compras", "cargar_maestros_compras", "editar_reglas_compras"))):
    e = _emp(empresa)
    with pg.connect() as c:
        if e:
            vals = {k: (v, pr) for k, v, pr in c.execute(text("SELECT clave, valor::float8, propio FROM ddmrp.v_compras_config WHERE empresa = :e"), {"e": e}).all()}
        else:
            vals = {k: (v, False) for k, v in c.execute(text("SELECT clave, valor::float8 FROM ddmrp.compras_config")).all()}
    return [{**r, "valor": vals.get(r["clave"], (None, False))[0], "propio": bool(e) and vals.get(r["clave"], (None, False))[1], "global": es_global_compras(r["clave"])} for r in REGLAS_COMPRAS]


class WsIn(BaseModel):
    url: str | None = None
    usuario: str | None = None
    clave: str | None = None           # None o vacio = no tocar; la clave nunca se devuelve
    conexion: str | None = None
    cia: str | None = None


class ConexionIn(BaseModel):
    bpm_url: str | None = None
    bpm_secret: str | None = None      # None o vacio = no tocar; el secreto nunca se devuelve
    logistica_url: str | None = None   # app de logistica (ChaTest): URL base; con su token se lee el estado de los traslados (seguimiento de despachos)
    logistica_token: str | None = None # None o vacio = no tocar; nunca se devuelve
    ws: dict[str, WsIn] | None = None  # web service de Siesa por empresa ('05', '21'): vacio = vuelve a regir el .env


@router.get("/conexiones")
def ver_conexiones(user=Depends(requiere("ver_compras", "cargar_maestros_compras", "editar_reglas_compras"))):
    """Conexion con el BPM (URL y secreto): de la UI y, si esta vacia, del .env. El secreto no se devuelve."""
    return conexiones.estado()


@router.put("/conexiones")
def cambiar_conexiones(body: ConexionIn, user=Depends(requiere("editar_reglas_compras"))):
    cambios = {}
    if body.bpm_url is not None:
        u = body.bpm_url.strip().rstrip("/")
        if u and not u.lower().startswith(("http://", "https://")):
            raise HTTPException(400, "La URL debe empezar por http:// o https://")
        cambios["bpm_url"] = u
    if body.bpm_secret and body.bpm_secret.strip():
        cambios["bpm_secret"] = body.bpm_secret.strip()
    if body.logistica_url is not None:
        u = body.logistica_url.strip().rstrip("/")
        if u and not u.lower().startswith(("http://", "https://")):
            raise HTTPException(400, "La URL de Logística debe empezar por http:// o https://")
        cambios["logistica_url"] = u
    if body.logistica_token and body.logistica_token.strip():
        cambios["logistica_token"] = body.logistica_token.strip()
    for emp, w in (body.ws or {}).items():
        if emp not in EMPRESAS:
            raise HTTPException(400, "Empresa desconocida")
        for campo in ("url", "usuario", "conexion", "cia"):
            v = getattr(w, campo)
            if v is not None:
                v = v.strip()
                if campo == "url" and v and not v.lower().startswith(("http://", "https://")):
                    raise HTTPException(400, "La URL del web service debe empezar por http:// o https://")
                cambios[f"siesa_ws_{campo}_{emp}"] = v
        if w.clave and w.clave.strip():
            cambios[f"siesa_ws_clave_{emp}"] = w.clave.strip()
    if not cambios:
        raise HTTPException(400, "No llego nada para guardar")
    with pg.begin() as c:
        for k, v in cambios.items():
            c.execute(text("INSERT INTO ddmrp.conexion (clave, valor, actualizado_por) VALUES (:k, :v, :u) ON CONFLICT (clave) DO UPDATE SET valor = EXCLUDED.valor, actualizado_por = EXCLUDED.actualizado_por, actualizado = now()"),
                      {"k": k, "v": v, "u": user["nombre"]})
            c.execute(text("INSERT INTO ddmrp.config_audit (tabla, llave, campo, valor_anterior, valor_nuevo, usuario) VALUES ('conexion', :k, 'valor', NULL, :n, :u)"),
                      {"k": k, "n": "(secreto cambiado)" if ("secret" in k or "clave" in k or "token" in k) else v, "u": user["nombre"]})
    return conexiones.estado()


@router.put("/compras/{clave}")
def cambiar_compras(clave: str, body: Cambio, user=Depends(requiere("cargar_maestros_compras", "editar_reglas_compras"))):
    r = CLAVES_COMPRAS.get(clave)
    if not r:
        raise HTTPException(404, "Regla desconocida")
    if r["opciones"] and body.valor not in {o["valor"] for o in r["opciones"]}:
        raise HTTPException(400, "Valor no permitido")
    if body.valor < r.get("min", 0) or body.valor > r.get("max", 1e12):
        raise HTTPException(400, f"Debe estar entre {r.get('min', 0)} y {r.get('max', 'sin tope')}")
    if r.get("entero") and body.valor != int(body.valor):
        raise HTTPException(400, "Debe ser un numero entero")
    glob = es_global_compras(clave)
    e = None if glob else _emp(body.empresa, True)
    with pg.begin() as c:
        if glob:
            ant = c.execute(text("SELECT valor::text FROM ddmrp.compras_config WHERE clave = :c"), {"c": clave}).scalar()
            c.execute(text("INSERT INTO ddmrp.compras_config (clave, valor, detalle) VALUES (:c, :v, :d) ON CONFLICT (clave) DO UPDATE SET valor = EXCLUDED.valor"),
                      {"c": clave, "v": body.valor, "d": r["ayuda"]})
        else:
            ant = c.execute(text("SELECT valor::text FROM ddmrp.v_compras_config WHERE clave = :c AND empresa = :e"), {"c": clave, "e": e}).scalar()
            c.execute(text("INSERT INTO ddmrp.compras_config (clave, valor, detalle) VALUES (:c, :v, :d) ON CONFLICT (clave) DO NOTHING"),     # la general debe existir
                      {"c": clave, "v": body.valor, "d": r["ayuda"]})
            c.execute(text("INSERT INTO ddmrp.compras_config_empresa (empresa, clave, valor) VALUES (:e, :c, :v) ON CONFLICT (empresa, clave) DO UPDATE SET valor = EXCLUDED.valor"),
                      {"e": e, "c": clave, "v": body.valor})
        c.execute(text("INSERT INTO ddmrp.config_audit (tabla, llave, campo, valor_anterior, valor_nuevo, usuario) "
                       "VALUES ('reglas_compras', :c, 'valor', :a, :n, :u)"), {"c": f"{clave} [{e}]" if e else clave, "a": ant, "n": str(body.valor), "u": user["nombre"]})
    return {"ok": True, "aviso": "Se aplica de inmediato."}


@router.delete("/compras/{clave}")
def restablecer_compras(clave: str, empresa: str | None = None, user=Depends(requiere("cargar_maestros_compras", "editar_reglas_compras"))):
    """Quita lo que la empresa cambio: vuelve a regir la regla general."""
    if clave not in CLAVES_COMPRAS or es_global_compras(clave):
        raise HTTPException(404, "Regla desconocida o que no es por empresa")
    e = _emp(empresa, True)
    with pg.begin() as c:
        ant = c.execute(text("SELECT valor::text FROM ddmrp.compras_config_empresa WHERE clave = :c AND empresa = :e"), {"c": clave, "e": e}).scalar()
        c.execute(text("DELETE FROM ddmrp.compras_config_empresa WHERE clave = :c AND empresa = :e"), {"c": clave, "e": e})
        c.execute(text("INSERT INTO ddmrp.config_audit (tabla, llave, campo, valor_anterior, valor_nuevo, usuario) VALUES ('reglas_compras', :c, 'valor', :a, 'general', :u)"),
                  {"c": f"{clave} [{e}]", "a": ant, "u": user["nombre"]})
    return {"ok": True, "aviso": "Vuelve a regir la regla general."}


@router.put("/{clave}")
def cambiar(clave: str, body: Cambio, user=Depends(requiere("editar_reglas"))):
    r = CLAVES.get(clave)
    if not r:
        raise HTTPException(404, "Regla desconocida")
    if not _puede_global(user):
        raise HTTPException(403, "Requiere permiso de edicion sobre todas las bodegas")
    if r["opciones"] and body.valor not in {o["valor"] for o in r["opciones"]}:
        raise HTTPException(400, "Valor no permitido")
    if body.valor < r.get("min", 0) or body.valor > r.get("max", 1e12):
        raise HTTPException(400, f"Debe estar entre {r.get('min', 0)} y {r.get('max', 'sin tope')}")
    if r.get("entero") and body.valor != int(body.valor):
        raise HTTPException(400, "Debe ser un numero entero")
    glob = es_global_param(clave)
    e = None if glob else _emp(body.empresa, True)
    with pg.begin() as c:
        if glob:
            ant = c.execute(text("SELECT valor::text FROM ddmrp.parametro WHERE clave=:c"), {"c": clave}).scalar()
            c.execute(text("INSERT INTO ddmrp.parametro (clave, valor) VALUES (:c, :v) "
                           "ON CONFLICT (clave) DO UPDATE SET valor = EXCLUDED.valor"), {"c": clave, "v": body.valor})
        else:
            ant = c.execute(text("SELECT valor::text FROM ddmrp.v_parametro WHERE clave = :c AND empresa = :e"), {"c": clave, "e": e}).scalar()
            c.execute(text("INSERT INTO ddmrp.parametro (clave, valor) VALUES (:c, :v) ON CONFLICT (clave) DO NOTHING"), {"c": clave, "v": body.valor})     # la general debe existir
            c.execute(text("INSERT INTO ddmrp.parametro_empresa (empresa, clave, valor) VALUES (:e, :c, :v) ON CONFLICT (empresa, clave) DO UPDATE SET valor = EXCLUDED.valor"),
                      {"e": e, "c": clave, "v": body.valor})
        c.execute(text("INSERT INTO ddmrp.config_audit (tabla, llave, campo, valor_anterior, valor_nuevo, usuario) "
                       "VALUES ('reglas', :c, 'valor', :a, :n, :u)"),
                  {"c": f"{clave} [{e}]" if e else clave, "a": ant, "n": str(body.valor), "u": user["nombre"]})
    if clave.startswith("pipeline_"):
        return {"ok": True, "aviso": "Se aplica en menos de un minuto: no hace falta reiniciar."}
    return {"ok": True, "aviso": "Se aplica en la proxima corrida del motor (o con 'Recalcular ahora')."}



@router.delete("/{clave}")
def restablecer(clave: str, empresa: str | None = None, user=Depends(requiere("editar_reglas"))):
    """Quita lo que la empresa cambio: vuelve a regir la regla general."""
    if clave not in CLAVES or es_global_param(clave):
        raise HTTPException(404, "Regla desconocida o que no es por empresa")
    if not _puede_global(user):
        raise HTTPException(403, "Requiere permiso de edicion sobre todas las bodegas")
    e = _emp(empresa, True)
    with pg.begin() as c:
        ant = c.execute(text("SELECT valor::text FROM ddmrp.parametro_empresa WHERE clave = :c AND empresa = :e"), {"c": clave, "e": e}).scalar()
        c.execute(text("DELETE FROM ddmrp.parametro_empresa WHERE clave = :c AND empresa = :e"), {"c": clave, "e": e})
        c.execute(text("INSERT INTO ddmrp.config_audit (tabla, llave, campo, valor_anterior, valor_nuevo, usuario) VALUES ('reglas', :c, 'valor', :a, 'general', :u)"),
                  {"c": f"{clave} [{e}]", "a": ant, "u": user["nombre"]})
    return {"ok": True, "aviso": "Vuelve a regir la regla general. Se aplica en la proxima corrida del motor."}
