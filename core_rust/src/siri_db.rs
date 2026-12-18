//! `ddmrp_core --modo siri --corrida-id N`: lee la corrida SIRI (ddmrp.siri_corrida, parametros ya resueltos por la API),
//! arma la entrada con la ULTIMA corrida buena del motor DDMRP de la empresa, corre siri::redistribuir y escribe
//! ddmrp.siri_traslado, ddmrp.siri_protegido y los KPIs en ddmrp.siri_corrida.
use anyhow::{bail, Context, Result};
use ddmrp_core::siri::{redistribuir, Config, Linea, Sku, Tienda, Tipo};
use postgres::Client;
use serde_json::Value;
use std::collections::HashMap;
use std::io::Write;

/// Tiendas de la empresa: bitacora activa o no (las inactivas cuentan en los KPIs pero no envian ni reciben), sin los CEDIs.
/// Exclusiones (ddmrp.siri_exclusion): codigo exacto o prefijo terminado en * (ej. TC*), como origen y/o como destino.
const SQL_TIENDAS: &str = r#"
SELECT b.bodega_id,
       b.lat::float8 AS lat, b.lng::float8 AS lng,
       (COALESCE(b.activa, 1) = 1 AND NOT (COALESCE(b.es_virtual, 0) = 1 AND $2::bool)) AS activa,
       NOT EXISTS (SELECT 1 FROM ddmrp.siri_exclusion x WHERE x.empresa = b.empresa AND COALESCE(x.como_origen, 1) = 1
                   AND (x.bodega_id = b.bodega_id OR (right(x.bodega_id, 1) = '*' AND b.bodega_id LIKE rtrim(x.bodega_id, '*') || '%'))) AS puede_origen,
       NOT EXISTS (SELECT 1 FROM ddmrp.siri_exclusion x WHERE x.empresa = b.empresa AND COALESCE(x.como_destino, 1) = 1
                   AND (x.bodega_id = b.bodega_id OR (right(x.bodega_id, 1) = '*' AND b.bodega_id LIKE rtrim(x.bodega_id, '*') || '%'))) AS puede_destino
FROM ddmrp.abast_bitacora b
WHERE b.empresa = $1
  AND NOT EXISTS (SELECT 1 FROM ddmrp.maestro_cedi mc WHERE mc.empresa = b.empresa AND mc.bodega_id = b.bodega_id)
  AND (cardinality($3::text[]) = 0 OR COALESCE(b.zona_comercial, '') = ANY($3::text[]))
ORDER BY b.bodega_id
"#;

/// Una fila por tienda/referencia de la corrida del motor. $1 empresa, $2 ejecucion, $3 meses de venta, $4 laboratorios, $5 referencias, $6 fecha de corte,
/// $7 meses de gracia (venta_previa = la tienda la vendio antes de ese periodo: no es nueva, solo se repuso).
const SQL_LINEAS: &str = r#"
WITH meses AS (
  SELECT to_char(date_trunc('month', $6::text::date) - make_interval(months => n), 'YYYYMM') AS mes
  FROM generate_series(1, GREATEST($3::int, 1)) AS n
),
vt AS (
  SELECT v.bodega_id, v.producto_id, SUM(v.cantidad)::float8 / GREATEST($3::int, 1) AS venta_mes
  FROM ddmrp.ventas_mensual v JOIN meses m ON m.mes = v.mes
  WHERE v.empresa = $1
  GROUP BY 1, 2
)
SELECT s.bodega_id, s.producto_id,
       s.inventario::float8 AS inventario, s.en_transito::float8 AS transito, s.tog_aj::float8 AS tog, s.adu::float8 AS adu,
       COALESCE(vt.venta_mes, 0)::float8 AS venta_mes,
       (COALESCE(pr.indicativo, 0) > 0) AS promo,
       CASE WHEN fe.fecha IS NULL THEN NULL ELSE GREATEST($6::text::date - fe.fecha, 0)::float8 / 30.4375 END AS meses_antiguedad,
       EXISTS (SELECT 1 FROM ddmrp.ventas_mensual vp WHERE vp.empresa = s.empresa AND vp.bodega_id = s.bodega_id AND vp.producto_id = s.producto_id
               AND vp.cantidad > 0 AND vp.mes < to_char(date_trunc('month', $6::text::date) - make_interval(months => $7::int), 'YYYYMM')) AS venta_previa,
       COALESCE(s.condenado, false) AS condenado,
       COALESCE(ci.costo, 0)::float8 AS costo
FROM ddmrp.sugerencias_envio s
LEFT JOIN vt ON vt.bodega_id = s.bodega_id AND vt.producto_id = s.producto_id
LEFT JOIN ddmrp.promocion pr ON pr.empresa = s.empresa AND pr.producto_id = s.producto_id
LEFT JOIN ddmrp.siri_fecha_entrada fe ON fe.empresa = s.empresa AND fe.bodega_id = s.bodega_id AND fe.producto_id = s.producto_id
LEFT JOIN ddmrp.costo_item ci ON ci.empresa = s.empresa AND ci.producto_id = s.producto_id
LEFT JOIN ddmrp.maestro_item mi ON mi.empresa = s.empresa AND mi.producto_id = s.producto_id
WHERE s.ejecucion_id = $2 AND s.empresa = $1
  AND (cardinality($4::text[]) = 0 OR COALESCE(mi.categoria, '') = ANY($4::text[]))
  AND (cardinality($5::text[]) = 0 OR s.producto_id = ANY($5::text[]))
"#;

fn num(v: &Value, k: &str, d: f64) -> f64 {
    v.get(k).and_then(|x| x.as_f64().or_else(|| x.as_str().and_then(|s| s.parse().ok()))).unwrap_or(d)
}
fn flag(v: &Value, k: &str, d: bool) -> bool {
    match v.get(k) {
        Some(Value::Bool(b)) => *b,
        Some(x) => x.as_f64().map(|n| n != 0.0).unwrap_or(d),
        None => d,
    }
}
fn lista(v: &Value, k: &str) -> Vec<String> {
    v.get(k).and_then(|x| x.as_array()).map(|a| a.iter().filter_map(|s| s.as_str().map(|t| t.trim().to_string())).filter(|s| !s.is_empty()).collect()).unwrap_or_default()
}

pub fn config_de(p: &Value) -> Config {
    let d = Config::default();
    Config {
        alpha: num(p, "pct_sobrestock_tog", d.alpha).clamp(0.0, 1.0),
        meses_gracia: num(p, "meses_rotacion_gracia", d.meses_gracia).clamp(0.0, 12.0),
        nuevo_sin_venta_previa: flag(p, "nuevo_sin_venta_previa", d.nuevo_sin_venta_previa),
        proteger_promos: flag(p, "proteger_promociones", d.proteger_promos),
        umbral_flete: num(p, "umbral_flete_cop", d.umbral_flete).max(0.0),
        max_dist_km: num(p, "max_distancia_km", d.max_dist_km).max(0.0),
        min_venta: num(p, "min_venta_mes", d.min_venta).max(0.0),
        modo_desc: flag(p, "modo_descontinuados", false),
        vaciar_origen: flag(p, "vaciar_origen_descontinuados", d.vaciar_origen),
        flex_flete: flag(p, "flexibilizar_flete_descontinuados", d.flex_flete),
        umbral_desc: num(p, "umbral_flete_descontinuados_cop", d.umbral_desc).max(0.0),
        fallback_cedi: flag(p, "retorno_cedi", d.fallback_cedi),
        usar_flujo_neto: flag(p, "usar_flujo_neto", d.usar_flujo_neto),
        tope_usa_adu: flag(p, "tope_destino_usa_adu", d.tope_usa_adu),
        km_local: num(p, "km_local", d.km_local),
        km_regional: num(p, "km_regional", d.km_regional),
        paso_km: num(p, "paso_km", d.paso_km),
    }
}

pub fn correr(client: &mut Client, corrida: i64) -> Result<String> {
    let r = client.query_opt("SELECT empresa, ejecucion_id, parametros::text, COALESCE(fecha_corte, CURRENT_DATE)::text FROM ddmrp.siri_corrida WHERE id = $1", &[&corrida])?
        .context("no existe la corrida SIRI")?;
    let empresa: String = r.get(0);
    let ejecucion: i64 = r.get(1);
    let p: Value = serde_json::from_str(&r.get::<_, String>(2)).context("parametros de la corrida SIRI no son JSON")?;
    let fecha: String = r.get(3);
    let cfg = config_de(&p);
    let cedi: String = p.get("cedi").and_then(|x| x.as_str()).unwrap_or("PT001").to_string();

    // tiendas
    let excl_virt = flag(&p, "excluir_virtuales", true);
    let zonas = lista(&p, "filtrar_zonas");
    let excl_or = lista(&p, "excluir_tiendas_origen");
    let excl_de = lista(&p, "excluir_tiendas_destino");
    let solo_or = lista(&p, "solo_tiendas_origen");
    let mut tiendas: Vec<Tienda> = vec![];
    let mut idx_t: HashMap<String, usize> = HashMap::new();
    for row in client.query(SQL_TIENDAS, &[&empresa, &excl_virt, &zonas])? {
        let id: String = row.get(0);
        let mut t = Tienda { id: id.clone(), lat: row.get(1), lng: row.get(2), activa: row.get(3), puede_origen: row.get(4), puede_destino: row.get(5) };
        if excl_or.contains(&id) || (!solo_or.is_empty() && !solo_or.contains(&id)) { t.puede_origen = false; }
        if excl_de.contains(&id) { t.puede_destino = false; }
        idx_t.insert(id, tiendas.len());
        tiendas.push(t);
    }
    if tiendas.is_empty() {
        bail!("no hay tiendas en la bitacora de la empresa {empresa} (o el filtro de zona no deja ninguna)");
    }

    // lineas
    let meses = num(&p, "meses_venta", 3.0).clamp(1.0, 12.0) as i32;
    let labs = lista(&p, "filtrar_laboratorios");
    let refs = lista(&p, "filtrar_referencias");
    let mut skus: Vec<Sku> = vec![];
    let mut idx_s: HashMap<String, usize> = HashMap::new();
    let mut lineas: Vec<Linea> = vec![];
    let gracia = cfg.meses_gracia.ceil() as i32;
    for row in client.query(SQL_LINEAS, &[&empresa, &ejecucion, &meses, &labs, &refs, &fecha, &gracia])? {
        let b: String = row.get(0);
        let Some(&ti) = idx_t.get(&b) else { continue };
        let pid: String = row.get(1);
        let ks = match idx_s.get(&pid) {
            Some(&k) => k,
            None => { idx_s.insert(pid.clone(), skus.len()); skus.push(Sku { id: pid, costo: row.get("costo") }); skus.len() - 1 }
        };
        lineas.push(Linea {
            tienda: ti, sku: ks,
            inventario: row.get("inventario"), transito: row.get("transito"), tog: row.get("tog"), adu: row.get("adu"),
            venta_mes: row.get("venta_mes"), promo: row.get("promo"), meses_antiguedad: row.get("meses_antiguedad"), venta_previa: row.get("venta_previa"), condenado: row.get("condenado"),
        });
    }
    if lineas.is_empty() {
        bail!("la corrida {ejecucion} del motor no tiene filas para la empresa {empresa} con esos filtros");
    }

    let res = redistribuir(&lineas, &tiendas, &skus, &cfg);
    let pos: HashMap<(usize, usize), usize> = lineas.iter().enumerate().map(|(i, l)| ((l.tienda, l.sku), i)).collect();

    // valor consolidado de cada ruta tienda -> tienda
    let mut valor_ruta: HashMap<(usize, usize), f64> = HashMap::new();
    for t in &res.traslados {
        if let Some(d) = t.destino {
            *valor_ruta.entry((t.origen, d)).or_default() += t.unidades as f64 * skus[t.sku].costo.max(0.0);
        }
    }
    let umbral = cfg.umbral_efectivo();

    let q = |s: &str| format!("\"{}\"", s.replace('"', "\"\""));
    let o = |x: Option<f64>| x.map(|v| format!("{v:.3}")).unwrap_or_default();
    let mut tx = client.transaction()?;
    tx.execute("DELETE FROM ddmrp.siri_traslado WHERE corrida_id = $1", &[&corrida])?;
    tx.execute("DELETE FROM ddmrp.siri_protegido WHERE corrida_id = $1", &[&corrida])?;
    {
        let mut w = tx.copy_in(
            "COPY ddmrp.siri_traslado (corrida_id, tipo, origen, destino, producto_id, unidades, costo_unitario, distancia_km, valor_ruta, viable_flete, \
             inv_origen, transito_origen, tog_origen, adu_origen, exceso_bruto_origen, retenido_origen, extraible_origen, \
             inv_destino, transito_destino, tog_destino, adu_destino, venta_mes_destino, tope_destino, regla) FROM STDIN WITH (FORMAT csv)")?;
        for t in &res.traslados {
            let lo = &lineas[pos[&(t.origen, t.sku)]];
            let co = &res.calculo[pos[&(t.origen, t.sku)]];
            let ld = t.destino.and_then(|d| pos.get(&(d, t.sku)).map(|&i| (&lineas[i], &res.calculo[i])));
            let destino = match (t.destino, t.tipo) {
                (Some(d), _) => tiendas[d].id.clone(),
                (None, Tipo::Cedi) => cedi.clone(),
                _ => String::new(),
            };
            let vr = t.destino.map(|d| valor_ruta[&(t.origen, d)]);
            let viable = match t.tipo {
                Tipo::TiendaTienda | Tipo::Consolidado => vr.map(|v| v > umbral).unwrap_or(false),
                _ => false,
            };
            writeln!(w, "{},{},{},{},{},{},{:.4},{},{},{},{:.3},{:.3},{:.3},{:.3},{},{},{},{},{},{},{},{},{},{}",
                corrida, t.tipo.as_db(), q(&tiendas[t.origen].id), if destino.is_empty() { String::new() } else { q(&destino) }, q(&skus[t.sku].id), t.unidades,
                skus[t.sku].costo, o(t.distancia_km), o(vr), viable,
                lo.inventario, lo.transito, lo.tog, lo.adu, co.exceso_bruto, co.retenido, co.extraible,
                ld.map(|x| format!("{:.3}", x.0.inventario)).unwrap_or_default(), ld.map(|x| format!("{:.3}", x.0.transito)).unwrap_or_default(),
                ld.map(|x| format!("{:.3}", x.0.tog)).unwrap_or_default(), ld.map(|x| format!("{:.3}", x.0.adu)).unwrap_or_default(),
                ld.map(|x| format!("{:.3}", x.0.venta_mes)).unwrap_or_default(), ld.map(|x| x.1.tope_destino.to_string()).unwrap_or_default(),
                q(&t.regla))?;
        }
        w.finish()?;
    }
    {
        let mut w = tx.copy_in("COPY ddmrp.siri_protegido (corrida_id, bodega_id, producto_id, motivo, unidades, inventario, tog, adu, venta_mes, meses_antiguedad, costo_unitario) FROM STDIN WITH (FORMAT csv)")?;
        for p in &res.protegidos {
            let l = &lineas[p.linea];
            writeln!(w, "{},{},{},{},{},{:.3},{:.3},{:.3},{:.3},{},{:.4}", corrida, q(&tiendas[l.tienda].id), q(&skus[l.sku].id), p.motivo.as_db(), p.unidades,
                l.inventario, l.tog, l.adu, l.venta_mes, o(l.meses_antiguedad.map(|m| (m * 100.0).round() / 100.0)), skus[l.sku].costo)?;
        }
        w.finish()?;
    }
    let mut kpis = serde_json::to_value(&res.kpis)?;
    if let Value::Object(m) = &mut kpis {
        m.insert("lineas_evaluadas".into(), lineas.len().into());
        m.insert("tiendas_evaluadas".into(), tiendas.len().into());
        m.insert("lineas_con_fecha_entrada".into(), lineas.iter().filter(|l| l.meses_antiguedad.is_some()).count().into());
    }
    let kj = kpis.to_string();
    tx.execute("UPDATE ddmrp.siri_corrida SET kpis = CAST($2 AS text)::jsonb WHERE id = $1", &[&corrida, &kj])?;
    tx.commit()?;
    Ok(format!("{{\"ok\":true,\"traslados\":{},\"protegidos\":{},\"lineas\":{}}}", res.traslados.len(), res.protegidos.len(), lineas.len()))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn config_lee_parametros() {
        let p: Value = serde_json::from_str(r#"{"pct_sobrestock_tog": 0.2, "modo_descontinuados": 1, "retorno_cedi": 0, "umbral_flete_cop": "400000"}"#).unwrap();
        let c = config_de(&p);
        assert_eq!(c.alpha, 0.2);
        assert!(c.modo_desc);
        assert!(!c.fallback_cedi);
        assert_eq!(c.umbral_flete, 400_000.0);
        assert!(c.usar_flujo_neto);
        assert!(!c.tope_usa_adu);   // por defecto el tope del destino es TOG x (1 + %), sin subirlo por el ADU
        let p2: Value = serde_json::from_str(r#"{"tope_destino_usa_adu": 1}"#).unwrap();
        assert!(config_de(&p2).tope_usa_adu);
    }
}
