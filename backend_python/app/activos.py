"""Items activos. El estado de cada item sale de Siesa (extension del item, t121_mc_items_extensiones.f121_ind_estado, configurable con SIESA_ITEM_ESTADO_COL) y el ETL lo deja en
ddmrp.item_estado (empresa, producto_id, estado): 1 activo, 0 inactivo, 2 bloqueado. Solo los ACTIVOS entran al modelo
(ETL, motor, matriz de despacho, controles) mientras la regla 'solo_items_activos' este en Si (por defecto).
Un item sin fila en item_estado (estado desconocido, p.ej. antes del primer ETL con estado) se trata como activo."""

SOLO_ACTIVOS = "(SELECT COALESCE(max(valor), 1) FROM ddmrp.parametro WHERE clave = 'solo_items_activos')"

ESTADOS = {1: "Activo", 0: "Inactivo", 2: "Bloqueado"}


def en_maestro(a: str = "s") -> str:
    """Fragmento WHERE: solo items del maestro DE SU EMPRESA (ddmrp.maestro_item = los que pasan el filtro de criterios de Siesa; un item de Funat no se
    muestra en Stores ni al reves). Lo que no esta ahi (materia prima, etc.) no sale ni se usa.
    Una empresa con el maestro vacio (antes de su primer «Traer items») no filtra. Un item REC vale si su original esta.
    La condicion de maestro vacio es NOT IN sobre una subconsulta sin correlacion (se evalua UNA vez); como NOT EXISTS correlacionado recorria el maestro entero
    por cada fila de sugerencias (24 millones de lecturas, 50 s)."""
    return (f"({a}.empresa NOT IN (SELECT DISTINCT mi_e.empresa FROM ddmrp.maestro_item mi_e) "
            f"OR EXISTS (SELECT 1 FROM ddmrp.maestro_item mi_m WHERE mi_m.empresa = {a}.empresa AND mi_m.producto_id = {a}.producto_id) "
            f"OR EXISTS (SELECT 1 FROM ddmrp.item_rec ir_m JOIN ddmrp.maestro_item mo_m ON mo_m.empresa = ir_m.empresa AND mo_m.producto_id = ir_m.original_id "
            f"WHERE ir_m.empresa = {a}.empresa AND ir_m.rec_id = {a}.producto_id))")


def solo_activos(a: str = "s") -> str:
    """Fragmento WHERE de lo que SI entra al modelo: item del maestro (siempre) y que no sea un item inactivo/bloqueado de su empresa
    (esto ultimo con la regla en No no filtra nada). `a` = alias de la tabla con empresa y producto_id."""
    return (f"({en_maestro(a)} AND (({SOLO_ACTIVOS}) = 0 OR NOT EXISTS (SELECT 1 FROM ddmrp.item_estado ie_x "
            f"WHERE ie_x.empresa = {a}.empresa AND ie_x.producto_id = {a}.producto_id AND ie_x.estado <> 1)))")


OCULTAR_INFORMES = "(SELECT COALESCE(max(valor), 1) FROM ddmrp.parametro WHERE clave = 'ocultar_categorias_en_informes')"


def en_informes(a: str = "s") -> str:
    """Fragmento WHERE: el item NO es de una categoria oculta en los informes (Maestros > Criterios comprables, columna ocultar_informes; hoy Suministros). Solo para INFORMES:
    el abastecimiento (motor, despacho, necesidades, ETL) no lo usa y sigue viendo todo. La subconsulta no esta correlacionada (se evalua una vez)."""
    return (f"(({OCULTAR_INFORMES}) = 0 OR ({a}.empresa, {a}.producto_id) NOT IN (SELECT ic_o.empresa, ic_o.producto_id FROM ddmrp.item_criterio ic_o "
            f"JOIN ddmrp.categoria_compra cc_o ON cc_o.empresa = ic_o.empresa AND cc_o.plan_id = ic_o.plan_id AND cc_o.criterio_id = ic_o.criterio_id WHERE cc_o.ocultar_informes = 1))")


def solo_activos_informe(a: str = "s") -> str:
    """solo_activos + sin las categorias ocultas en informes: lo que usan las pantallas e informes de lectura."""
    return f"({solo_activos(a)} AND {en_informes(a)})"


# tablas que se llenan desde Siesa / el motor y llevan (empresa, producto_id)
TABLAS_CON_ITEM = ("ventas_mensual", "ventas_ctb_mensual", "inventario_actual", "transitos", "demanda_calificada", "buffer_historia", "inventario_mes", "sugerencias_envio", "sugerencias_cedi", "cedi_evento")


def purgas_fuera_del_maestro() -> list[str]:
    """DELETEs que sacan de las tablas de datos los items que no estan en el maestro (se ejecutan con cualquier cursor/conexion)."""
    return [f"DELETE FROM ddmrp.{t} x WHERE NOT {en_maestro('x')}" for t in TABLAS_CON_ITEM]
