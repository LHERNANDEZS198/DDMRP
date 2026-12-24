//! Binario: lee Postgres, calcula DDMRP en paralelo y escribe sugerencias_envio.
//! Uso: ddmrp_core --ejecucion-id <id> [--fecha YYYY-MM-DD]
//!      ddmrp_core --modo siri --corrida-id <id>   (SIRI: redistribucion de sobrestock tienda -> tienda, ver siri_db.rs)
//! Entorno: DATABASE_URL=postgres://user:pass@host:5432/db
mod siri_db;

use anyhow::{bail, Context, Result};
use ddmrp_core::{calcular_lote, Entrada, Factores, Parametros, Tramo};
use postgres::{Client, NoTls, Row};
use std::io::Write;

/// $1 = fecha de calculo (texto YYYY-MM-DD). Se leen 12 meses calendario terminando en el mes de $1; el motor usa los ultimos `meses_historia`.
/// Universo: bodega/producto con ventas en la ventana, vectorizacion, pronostico, inventario o cotas.
/// Items REC (ddmrp.v_item_rec): su venta, inventario y transitos se suman al item ORIGINAL y el REC no se calcula aparte.
/// Items inactivos o bloqueados en Siesa (ddmrp.item_estado) no entran, salvo que la regla solo_items_activos este en 0.
/// Solo entran items del maestro (ddmrp.maestro_item = los que pasan el filtro de criterios SIESA_CRITERIOS_ITEMS): lo que este en
/// inventario/ventas pero fuera de la seleccion (ej. materia prima) no se calcula. Con el maestro vacio (antes del primer ETL) no se filtra.
const SQL_ENTRADA: &str = r#"
WITH meses AS (
  SELECT n, to_char(date_trunc('month', $1::text::date) - make_interval(months => 11 - n), 'YYYYMM') AS mes
  FROM generate_series(0, 11) AS n
),
rec AS (SELECT empresa, rec_id, original_id FROM ddmrp.v_item_rec),
v AS (
  SELECT a.empresa, a.bodega_id, COALESCE(r.original_id, a.producto_id) AS producto_id,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 0), 0)::float8 AS m0,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 1), 0)::float8 AS m1,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 2), 0)::float8 AS m2,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 3), 0)::float8 AS m3,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 4), 0)::float8 AS m4,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 5), 0)::float8 AS m5,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 6), 0)::float8 AS m6,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 7), 0)::float8 AS m7,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 8), 0)::float8 AS m8,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 9), 0)::float8 AS m9,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 10), 0)::float8 AS m10,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 11), 0)::float8 AS m11
  FROM ddmrp.v_ventas_demanda a JOIN meses m ON m.mes = a.mes
  LEFT JOIN rec r ON r.empresa = a.empresa AND r.rec_id = a.producto_id
  WHERE ($2::text = '' OR a.empresa = $2::text)   -- --empresa se filtra AQUI, en la lectura (no al final): una constante arriba le da al planificador estimaciones de 3 filas y elige bucles anidados eternos
  GROUP BY a.empresa, a.bodega_id, COALESCE(r.original_id, a.producto_id)
),
inv AS (
  SELECT ia.empresa, ia.bodega_id, COALESCE(r.original_id, ia.producto_id) AS producto_id, SUM(ia.disponible) AS disponible
  FROM ddmrp.inventario_actual ia
  LEFT JOIN rec r ON r.empresa = ia.empresa AND r.rec_id = ia.producto_id
  WHERE ($2::text = '' OR ia.empresa = $2::text)
  GROUP BY 1, 2, 3
),
tr AS (
  SELECT tt.empresa, tt.bodega_id, COALESCE(r.original_id, tt.producto_id) AS producto_id, SUM(tt.cantidad) AS cant
  FROM ddmrp.transitos tt
  LEFT JOIN rec r ON r.empresa = tt.empresa AND r.rec_id = tt.producto_id
  WHERE ($2::text = '' OR tt.empresa = $2::text)
  GROUP BY 1, 2, 3
),
llaves AS (
  SELECT empresa, bodega_id, producto_id FROM v
  UNION SELECT empresa, bodega_id, producto_id FROM ddmrp.abast_vectorizacion WHERE vectorizacion <> 0 AND ($2::text = '' OR empresa = $2::text)
  UNION SELECT empresa, bodega_id, producto_id FROM ddmrp.pronostico WHERE pronostico <> 0 AND ($2::text = '' OR empresa = $2::text)
  UNION SELECT empresa, bodega_id, producto_id FROM inv WHERE disponible <> 0
  UNION SELECT empresa, bodega_id, producto_id FROM ddmrp.abast_control_referencias WHERE ($2::text = '' OR empresa = $2::text)
),
emp_maestro AS (SELECT DISTINCT empresa FROM ddmrp.maestro_item)   -- empresas que ya tienen maestro de items (una sola lectura, no un barrido por fila)
SELECT b.empresa, k.bodega_id, k.producto_id,
  COALESCE(v.m0, 0) AS m0, COALESCE(v.m1, 0) AS m1, COALESCE(v.m2, 0) AS m2, COALESCE(v.m3, 0) AS m3, COALESCE(v.m4, 0) AS m4, COALESCE(v.m5, 0) AS m5, COALESCE(v.m6, 0) AS m6, COALESCE(v.m7, 0) AS m7, COALESCE(v.m8, 0) AS m8, COALESCE(v.m9, 0) AS m9, COALESCE(v.m10, 0) AS m10, COALESCE(v.m11, 0) AS m11,
  COALESCE(p.pronostico, 0)::float8        AS pronostico,
  COALESCE(b.leadtime, 0)::float8          AS lead_time,
  COALESCE(b.frecuencia, 1)::float8        AS frecuencia,
  COALESCE(ud.unidad_despacho, 1)::float8  AS unidad_despacho,
  COALESCE(c.cota_maxima, 0)::float8       AS cota_max,
  COALESCE(c.cota_minima, 0)::float8       AS cota_min,
  COALESCE(pr.indicativo, 0)::int2         AS promo,
  COALESCE(pr.aum_cota_max, -1)::float8    AS aum_cota_max,
  COALESCE(pr.aum_cota_min, -1)::float8    AS aum_cota_min,
  COALESCE(ve.vectorizacion, 0)::float8    AS vectorizacion,
  (EXISTS (SELECT 1 FROM ddmrp.item_condenado cd WHERE cd.empresa = k.empresa AND cd.producto_id = k.producto_id AND cd.bodega_id IN (k.bodega_id, '*')))::int::int2 AS condenado,
  COALESCE(i.disponible, 0)::float8        AS inventario,
  COALESCE(t.cant, 0)::float8              AS en_transito,
  COALESCE(d.cantidad, 0)::float8          AS demanda_calificada,
  COALESCE(oi.regla, ol.regla, 0)::int2    AS regla_objetivo,
  0::int2                                  AS regla_disparo,
  1::float8                                AS factor_tor,
  COALESCE(ap.meses_espejo, -1)::float8    AS meses_espejo,  -- apertura de tienda: meses que dura el espejo (-1 = sin apertura: regla global)
  COALESCE(mi.categoria, '')::text         AS laboratorio
FROM llaves k
JOIN ddmrp.abast_bitacora b ON b.empresa = k.empresa AND b.bodega_id = k.bodega_id AND COALESCE(b.activa, 1) = 1   -- tienda apagada en la bitacora: no se calcula
LEFT JOIN v ON v.empresa = k.empresa AND v.bodega_id = k.bodega_id AND v.producto_id = k.producto_id
LEFT JOIN ddmrp.pronostico p ON p.empresa = b.empresa AND p.bodega_id = k.bodega_id AND p.producto_id = k.producto_id
LEFT JOIN ddmrp.abast_unidad_despacho ud ON ud.empresa = b.empresa AND ud.producto_id = k.producto_id
LEFT JOIN ddmrp.abast_control_referencias c ON c.empresa = b.empresa AND c.bodega_id = k.bodega_id AND c.producto_id = k.producto_id
LEFT JOIN ddmrp.promocion pr ON pr.empresa = b.empresa AND pr.producto_id = k.producto_id
LEFT JOIN ddmrp.abast_vectorizacion ve ON ve.empresa = b.empresa AND ve.bodega_id = k.bodega_id AND ve.producto_id = k.producto_id
LEFT JOIN inv i ON i.empresa = k.empresa AND i.bodega_id = k.bodega_id AND i.producto_id = k.producto_id
LEFT JOIN tr t ON t.empresa = k.empresa AND t.bodega_id = k.bodega_id AND t.producto_id = k.producto_id
LEFT JOIN ddmrp.demanda_calificada d ON d.empresa = k.empresa AND d.bodega_id = k.bodega_id AND d.producto_id = k.producto_id
LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = b.empresa AND mi.producto_id = k.producto_id
LEFT JOIN ddmrp.reposicion_item oi ON oi.empresa = b.empresa AND oi.producto_id = k.producto_id
LEFT JOIN ddmrp.reposicion_laboratorio ol ON ol.empresa = b.empresa AND ol.laboratorio = mi.categoria
LEFT JOIN ddmrp.apertura_tienda ap ON ap.empresa = b.empresa AND ap.bodega_id = k.bodega_id AND ap.activa
WHERE NOT EXISTS (SELECT 1 FROM rec r2 WHERE r2.empresa = b.empresa AND r2.rec_id = k.producto_id)
  AND (mi.producto_id IS NOT NULL OR NOT EXISTS (SELECT 1 FROM emp_maestro mx WHERE mx.empresa = b.empresa))   -- el item debe existir en el maestro de SU empresa (Funat no se calcula en Stores ni al reves)
  AND (b.leadtime IS NOT NULL OR b.frecuencia IS NOT NULL)   -- bodega en la bitacora sin lead time ni frecuencia = no configurada: no se calcula
  AND ((SELECT COALESCE(max(valor), 1) FROM ddmrp.parametro WHERE clave = 'solo_items_activos') = 0
       OR NOT EXISTS (SELECT 1 FROM ddmrp.item_estado ie WHERE ie.empresa = b.empresa AND ie.producto_id = k.producto_id AND ie.estado <> 1))
"#;

/// Mismas columnas que SQL_ENTRADA, pero la fila es el CEDI de cada empresa (el primero de maestro_cedi): su demanda es la venta de las tiendas que
/// abastece (NO los despachos: efecto latigo) mas su venta directa (mayorista / digital); los traslados no cuentan (ya van en la venta de las tiendas).
/// Inventario = el del CEDI (inventario_cedi). Lead time = el del item en abast_leadtime_cedi > el del proveedor del item (ddmrp.proveedor) > el general '*' > 8 dias. Frecuencia de compra = la del proveedor > compras_config.frecuencia_defecto > 15 dias. Sin
/// unidad de despacho (1), sin cotas, promocion, vectorizacion ni demanda calificada. Transito = saldo de las OC abiertas hacia el CEDI (ETL: SQL_OC_ABIERTAS).
/// El pronostico del CEDI es la suma del de las tiendas que abastece (como en las tiendas: sin pronostico el ADU promedia un cero de mas).
const SQL_ENTRADA_CEDI: &str = r#"
WITH meses AS (
  SELECT n, to_char(date_trunc('month', $1::text::date) - make_interval(months => 11 - n), 'YYYYMM') AS mes
  FROM generate_series(0, 11) AS n
),
rec AS (SELECT empresa, rec_id, original_id FROM ddmrp.v_item_rec),
cedis AS (SELECT empresa, min(bodega_id) AS bodega_id FROM ddmrp.maestro_cedi GROUP BY empresa),
cfg AS (   -- reglas de compras de cada empresa (la propia o, si no tiene, la general): una lectura por empresa
  SELECT empresa, max(valor) FILTER (WHERE clave = 'transito_ignorar_dias') AS ignorar, max(valor) FILTER (WHERE clave = 'frecuencia_defecto') AS freq,
         max(valor) FILTER (WHERE clave = 'pedir_en_verde') AS pverde
  FROM ddmrp.v_compras_config WHERE ($2::text = '' OR empresa = $2::text) GROUP BY empresa
),
v AS (
  SELECT o.empresa, o.cedi AS bodega_id, COALESCE(r.original_id, a.producto_id) AS producto_id,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 0), 0)::float8 AS m0,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 1), 0)::float8 AS m1,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 2), 0)::float8 AS m2,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 3), 0)::float8 AS m3,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 4), 0)::float8 AS m4,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 5), 0)::float8 AS m5,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 6), 0)::float8 AS m6,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 7), 0)::float8 AS m7,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 8), 0)::float8 AS m8,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 9), 0)::float8 AS m9,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 10), 0)::float8 AS m10,
    COALESCE(SUM(a.cantidad) FILTER (WHERE m.n = 11), 0)::float8 AS m11
  FROM ddmrp.v_ventas_demanda a JOIN meses m ON m.mes = a.mes
  JOIN ddmrp.v_origen_cedi o ON o.empresa = a.empresa AND o.origen = a.bodega_id
  LEFT JOIN rec r ON r.empresa = a.empresa AND r.rec_id = a.producto_id
  WHERE ($2::text = '' OR a.empresa = $2::text)
  GROUP BY o.empresa, o.cedi, COALESCE(r.original_id, a.producto_id)
),
inv AS (
  SELECT ic.empresa, ce.bodega_id, COALESCE(r.original_id, ic.producto_id) AS producto_id, SUM(ic.disponible) AS disponible
  FROM ddmrp.inventario_cedi ic
  JOIN cedis ce ON ce.empresa = ic.empresa
  LEFT JOIN rec r ON r.empresa = ic.empresa AND r.rec_id = ic.producto_id
  WHERE ($2::text = '' OR ic.empresa = $2::text)
  GROUP BY 1, 2, 3
),
tr AS (   -- OC abiertas (saldo por recibir) con destino el CEDI, que el ETL deja en transitos con documento 'OC-...'
  SELECT t.empresa, t.bodega_id, COALESCE(r.original_id, t.producto_id) AS producto_id, SUM(t.cantidad)::float8 AS cant
  FROM ddmrp.transitos t
  JOIN cedis ce ON ce.empresa = t.empresa AND ce.bodega_id = t.bodega_id
  LEFT JOIN rec r ON r.empresa = t.empresa AND r.rec_id = t.producto_id
  LEFT JOIN cfg cf ON cf.empresa = t.empresa
  WHERE t.documento LIKE 'OC-%' AND ($2::text = '' OR t.empresa = $2::text)
    -- OC con mas de N dias de atraso (compras_config.transito_ignorar_dias; 0 = no ignorar nada) ya no cuentan como transito: casi siempre son saldos que no van a llegar
    AND (COALESCE(cf.ignorar, 30) <= 0
         OR COALESCE(t.fecha_esperada, t.fecha_oc) IS NULL
         OR COALESCE(t.fecha_esperada, t.fecha_oc) >= $1::text::date - COALESCE(cf.ignorar, 30)::int)
  GROUP BY 1, 2, 3
),
pron AS (
  SELECT o.empresa, o.cedi AS bodega_id, p.producto_id, SUM(p.pronostico)::float8 AS pronostico
  FROM ddmrp.pronostico p
  JOIN ddmrp.v_origen_cedi o ON o.empresa = p.empresa AND o.origen = p.bodega_id
  WHERE ($2::text = '' OR p.empresa = $2::text)
  GROUP BY 1, 2, 3
),
llaves AS (
  SELECT empresa, bodega_id, producto_id FROM v
  UNION SELECT empresa, bodega_id, producto_id FROM inv WHERE disponible <> 0
  UNION SELECT empresa, bodega_id, producto_id FROM tr WHERE cant <> 0
)
SELECT k.empresa, k.bodega_id, k.producto_id,
  COALESCE(v.m0, 0) AS m0, COALESCE(v.m1, 0) AS m1, COALESCE(v.m2, 0) AS m2, COALESCE(v.m3, 0) AS m3, COALESCE(v.m4, 0) AS m4, COALESCE(v.m5, 0) AS m5, COALESCE(v.m6, 0) AS m6, COALESCE(v.m7, 0) AS m7, COALESCE(v.m8, 0) AS m8, COALESCE(v.m9, 0) AS m9, COALESCE(v.m10, 0) AS m10, COALESCE(v.m11, 0) AS m11,
  COALESCE(p.pronostico, 0)::float8                       AS pronostico,
  COALESCE(li.leadtime, pv.leadtime, lg.leadtime, 8)::float8 AS lead_time,
  COALESCE(pv.frecuencia, cfk.freq, 15)::float8 AS frecuencia,
  1::float8                                               AS unidad_despacho,
  0::float8                                               AS cota_max,
  0::float8                                               AS cota_min,
  0::int2                                                 AS promo,
  (-1)::float8                                            AS aum_cota_max,
  (-1)::float8                                            AS aum_cota_min,
  0::float8                                               AS vectorizacion,
  (EXISTS (SELECT 1 FROM ddmrp.item_condenado cd WHERE cd.empresa = k.empresa AND cd.producto_id = k.producto_id AND cd.bodega_id IN (k.bodega_id, '*')))::int::int2 AS condenado,
  COALESCE(i.disponible, 0)::float8                       AS inventario,
  COALESCE(t.cant, 0)::float8                             AS en_transito,
  0::float8                                               AS demanda_calificada,
  COALESCE(oi.regla, ol.regla, 0)::int2                   AS regla_objetivo,
  -- pedir tambien en zona verde (regla de disparo 3): el proveedor manda; si no tiene dato, la regla general de compras (pedir_en_verde); 0 = la regla global del motor
  (CASE WHEN COALESCE(pv.pedir_verde::int, cfk.pverde::int, 0) >= 1 THEN 3 ELSE 0 END)::int2 AS regla_disparo,
  -- colchon del proveedor: multiplica la zona roja (1 = sin cambio)
  GREATEST(COALESCE(pv.factor_tor, 1), 1)::float8         AS factor_tor,
  (-1)::float8                                            AS meses_espejo,
  COALESCE(mi.categoria, '')::text                        AS laboratorio
FROM llaves k
LEFT JOIN v ON v.empresa = k.empresa AND v.bodega_id = k.bodega_id AND v.producto_id = k.producto_id
LEFT JOIN pron p ON p.empresa = k.empresa AND p.bodega_id = k.bodega_id AND p.producto_id = k.producto_id
LEFT JOIN inv i ON i.empresa = k.empresa AND i.bodega_id = k.bodega_id AND i.producto_id = k.producto_id
LEFT JOIN tr t ON t.empresa = k.empresa AND t.bodega_id = k.bodega_id AND t.producto_id = k.producto_id
LEFT JOIN ddmrp.abast_leadtime_cedi li ON li.empresa = k.empresa AND li.producto_id = k.producto_id
LEFT JOIN ddmrp.abast_leadtime_cedi lg ON lg.empresa = k.empresa AND lg.producto_id = '*'
LEFT JOIN ddmrp.item_compra icp ON icp.empresa = k.empresa AND icp.producto_id = k.producto_id
LEFT JOIN ddmrp.proveedor pv ON pv.empresa = icp.empresa AND pv.proveedor_id = icp.proveedor_id AND pv.sucursal = icp.sucursal
LEFT JOIN cfg cfk ON cfk.empresa = k.empresa
LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = k.empresa AND mi.producto_id = k.producto_id
LEFT JOIN ddmrp.reposicion_item oi ON oi.empresa = k.empresa AND oi.producto_id = k.producto_id
LEFT JOIN ddmrp.reposicion_laboratorio ol ON ol.empresa = k.empresa AND ol.laboratorio = mi.categoria
WHERE NOT EXISTS (SELECT 1 FROM rec r2 WHERE r2.empresa = k.empresa AND r2.rec_id = k.producto_id)
  AND (mi.producto_id IS NOT NULL OR NOT EXISTS (SELECT 1 FROM ddmrp.maestro_item mx WHERE mx.empresa = k.empresa))
  AND ((SELECT COALESCE(max(valor), 1) FROM ddmrp.parametro WHERE clave = 'solo_items_activos') = 0
       OR NOT EXISTS (SELECT 1 FROM ddmrp.item_estado ie WHERE ie.empresa = k.empresa AND ie.producto_id = k.producto_id AND ie.estado <> 1))
"#;

fn arg(name: &str) -> Option<String> {
    let a: Vec<String> = std::env::args().collect();
    a.iter().position(|x| x == name).and_then(|p| a.get(p + 1).cloned())
}

fn f(r: &Row, col: &str) -> f64 {
    r.get::<_, f64>(col)
}

/// Factores por tramo de la empresa de la corrida (cada empresa tiene los suyos); sin --empresa (compatibilidad) usa los de Funat.
fn leer_factores(client: &mut Client, empresa: &str) -> Result<Factores> {
    let mut lt = vec![];
    let mut var = vec![];
    let emp = if empresa.is_empty() { "05" } else { empresa };
    for r in client.query(
        "SELECT tipo, factor::float8, desde::float8, hasta::float8 FROM ddmrp.factor_tramo WHERE empresa = $1",
        &[&emp],
    )? {
        let t = Tramo { factor: r.get(1), desde: r.get(2), hasta: r.get(3) };
        match r.get::<_, String>(0).as_str() {
            "LT" => lt.push(t),
            _ => var.push(t),
        }
    }
    if lt.is_empty() || var.is_empty() {
        bail!("ddmrp.factor_tramo sin tramos LT/VAR para la empresa {}", emp);
    }
    Ok(Factores { lt, var })
}

/// Reglas de la empresa de la corrida: la regla general (ddmrp.parametro) con lo que la empresa tenga propio (ddmrp.parametro_empresa) por encima.
fn leer_parametros(client: &mut Client, empresa: &str) -> Result<Parametros> {
    let mut p = Parametros::default();
    let filas = client.query(
        "SELECT p.clave, COALESCE(e.valor, p.valor)::float8 FROM ddmrp.parametro p LEFT JOIN ddmrp.parametro_empresa e ON e.clave = p.clave AND e.empresa = $1",
        &[&empresa],
    )?;
    for r in filas {
        let v: f64 = r.get(1);
        match r.get::<_, String>(0).as_str() {
            "mult_cota_max_promo" => p.mult_cota_max_promo = v,
            "mult_cota_min_promo" => p.mult_cota_min_promo = v,
            "tope_cota_max_promo" => p.tope_cota_max_promo = v,
            "adu_bajo_min" => p.adu_bajo_min = v,
            "adu_bajo_max" => p.adu_bajo_max = v,
            "regla_disparo" => p.regla_disparo = v as u8,
            "regla_objetivo" => p.regla_objetivo = v as u8,
            "regla_redondeo" => p.regla_redondeo = v as u8,
            "sumar_vectorizacion" => p.sumar_vectorizacion = v != 0.0,
            "vectorizacion_en_adu" => p.vect_en_adu = v != 0.0,
            "incluir_transito" => p.incluir_transito = v != 0.0,
            "restar_demanda_calificada" => p.restar_demanda_calificada = v != 0.0,
            "cantidad_minima" => p.cantidad_minima = v,
            "meses_historia" => p.meses_historia = (v as usize).clamp(2, 12),
            "meses_adu" => p.meses_adu = (v as usize).clamp(1, 12),
            "pron_meses_minimos" => p.pron_meses_minimos = (v as usize).min(12),
            "pron_calculado" => p.pron_calculado = v != 0.0,
            "vectorizacion_piso_pronostico" => p.vect_piso_pron = v != 0.0,
            "promo_en_pronostico" => p.promo_en_pron = v != 0.0,
            "reglas_arranque" => p.arranque = v != 0.0,
            "arranque_laboratorio" => p.arranque_lab = v,
            "arranque_unidades" => p.arranque_u = v,
            "arranque_unidades_promo" => p.arranque_u_promo = v,
            "pron_divisor" => p.pron_divisor = if v > 0.0 { v } else { 3.0 },
            _ => {}
        }
    }
    // tiendas a las que aplican las reglas de arranque (se editan en Maestros); sin filas, ninguna
    p.arranque_prefijos = client.query("SELECT prefijo FROM ddmrp.arranque_prefijo WHERE empresa = $1", &[&empresa])?.iter().map(|r| r.get::<_, String>(0).trim().to_string()).collect();
    Ok(p)
}

fn num(x: f64) -> f64 {
    if x.is_finite() { x } else { 0.0 }
}

/// Como `num`, pero acotado al rango de la columna destino (p. ej. NUMERIC(10,4) admite menos de 10^6): un ADU casi 0 vuelve enorme el IV
/// (desviacion / promedio) y un solo valor fuera de rango tumbaba toda la corrida («numeric field overflow»). Un IV de 999999 ya es «variabilidad altisima».
fn acotado(x: f64, max: f64) -> f64 {
    num(x).clamp(-max, max)
}

fn main() -> Result<()> {
    let url = std::env::var("DATABASE_URL").context("falta DATABASE_URL")?;
    if arg("--modo").as_deref() == Some("siri") {
        let corrida: i64 = arg("--corrida-id").context("falta --corrida-id")?.parse()?;
        let mut client = Client::connect(&url, NoTls)?;
        println!("{}", siri_db::correr(&mut client, corrida)?);
        return Ok(());
    }
    let ejecucion_id: i64 = arg("--ejecucion-id").context("falta --ejecucion-id")?.parse()?;
    let fecha_arg = arg("--fecha");
    let empresa_arg = arg("--empresa").unwrap_or_default();   // una empresa por corrida; vacio = todas (compatibilidad)
    // --modo cedi: calcula el buffer del CEDI (SQL_ENTRADA_CEDI) y lo escribe en ddmrp.sugerencias_cedi; sin el, las tiendas en ddmrp.sugerencias_envio
    let modo_cedi = arg("--modo").as_deref() == Some("cedi");

    let mut client = Client::connect(&url, NoTls)?;
    let fecha: String = match fecha_arg {
        Some(f) => client.query_one("SELECT $1::text::date::text", &[&f])?.get(0),
        None => client.query_one("SELECT CURRENT_DATE::text", &[])?.get(0),
    };

    let factores = leer_factores(&mut client, &empresa_arg)?;
    let params = leer_parametros(&mut client, &empresa_arg)?;

    let rows = client.query(if modo_cedi { SQL_ENTRADA_CEDI } else { SQL_ENTRADA }, &[&fecha, &empresa_arg])?;
    let items: Vec<Entrada> = rows
        .iter()
        .map(|r| Entrada {
            empresa: r.get("empresa"),
            bodega_id: r.get("bodega_id"),
            producto_id: r.get("producto_id"),
            // m0 = mes-6 (el mas antiguo) ... m6 = mes actual
            ventas: (0..12).map(|i| f(r, &format!("m{i}"))).collect(),
            pronostico: f(r, "pronostico"),
            lead_time: f(r, "lead_time"),
            frecuencia: f(r, "frecuencia"),
            unidad_despacho: f(r, "unidad_despacho"),
            cota_max: f(r, "cota_max"),
            cota_min: f(r, "cota_min"),
            promo: r.get("promo"),
            aum_cota_max: f(r, "aum_cota_max"),
            aum_cota_min: f(r, "aum_cota_min"),
            vectorizacion: f(r, "vectorizacion"),
            inventario: f(r, "inventario"),
            en_transito: f(r, "en_transito"),
            demanda_calificada: f(r, "demanda_calificada"),
            regla_objetivo: r.get::<_, i16>("regla_objetivo") as u8,
            regla_disparo: r.get::<_, i16>("regla_disparo") as u8,
            factor_tor: f(r, "factor_tor"),
            meses_espejo: f(r, "meses_espejo"),
            laboratorio: r.get::<_, String>("laboratorio"),
        })
        .collect();
    if items.is_empty() {
        if modo_cedi {   // sin CEDI configurado o sin datos: no es un error de la corrida
            println!("{{\"ok\":true,\"filas\":0,\"modo\":\"cedi\"}}");
            return Ok(());
        }
        bail!("no hay combinaciones bodega/producto para calcular (ventas_mensual / abast_bitacora vacias?)");
    }

    let condenado: Vec<bool> = rows.iter().map(|r| r.get::<_, i16>("condenado") != 0).collect();
    let mut res = calcular_lote(&items, &factores, &params);
    // NxP (condenado): se calcula el buffer pero no se despacha nada
    for (r, c) in res.iter_mut().zip(&condenado) {
        if *c { r.cantidad_sugerida = 0.0; }
    }

    // Escritura masiva via COPY (CSV); los ids son texto sin comas, se entrecomillan por seguridad.
    let q = |s: &str| format!("\"{}\"", s.replace('"', "\"\""));
    let tabla = if modo_cedi { "ddmrp.sugerencias_cedi" } else { "ddmrp.sugerencias_envio" };
    let copia = format!(
        "COPY {tabla} (ejecucion_id, fecha_calculo, empresa, bodega_id, producto_id, adu, iv, forecast, \
         lead_time, frecuencia, unidad_despacho, zrb, zrs, za, zv, tor, toy, tog, toy_aj, tog_aj, inventario, en_transito, \
         demanda_calificada, flujo_neto, pct_buffer, zona, vectorizacion, cantidad_sugerida, condenado, regla_objetivo) FROM STDIN WITH (FORMAT csv)",
    );
    let mut w = client.copy_in(copia.as_str())?;
    for (i, r) in res.iter().enumerate() {
        let z = &r.zonas;
        if r.iv.is_finite() && r.iv.abs() >= 1_000_000.0 {
            eprintln!("aviso: IV fuera de rango ({:.1}) en {} / {} / {}: se guarda 999999 (revisa su ADU, debe ser casi 0)", r.iv, r.empresa, r.bodega_id, r.producto_id);
        }
        writeln!(
            w,
            "{},{},{},{},{},{:.2},{:.4},{:.2},{:.2},{:.2},{:.2},{:.2},{:.2},{:.2},{:.2},{:.2},{:.2},{:.2},{:.2},{:.2},{:.3},{:.3},{:.3},{:.3},{:.2},{},{:.2},{:.3},{},{}",
            ejecucion_id, fecha, q(&r.empresa), q(&r.bodega_id), q(&r.producto_id),
            num(r.adu), acotado(r.iv, 999_999.0), num(r.forecast), r.lead_time, r.frecuencia, r.unidad_despacho,
            z.zrb, z.zrs, z.za, z.zv, z.tor, z.toy, z.tog, r.toy_aj, r.tog_aj,
            r.inventario, r.en_transito, r.demanda_calificada, r.flujo_neto, acotado(r.pct_buffer, 99_999_999.0),
            r.zona.as_db(), r.vectorizacion, r.cantidad_sugerida, condenado[i], items[i].regla_objetivo
        )?;
    }
    w.finish()?;
    println!("{{\"ok\":true,\"filas\":{}}}", res.len());
    Ok(())
}
