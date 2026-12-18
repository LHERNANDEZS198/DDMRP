//! SIRI: Sistema Inteligente de Redistribucion de Inventario (sobrestock tienda -> tienda).
//!
//! Funcion pura (sin base de datos) para poder probarla sola. El binario (`main.rs --modo siri`) arma la entrada desde Postgres
//! con la ultima corrida del motor DDMRP de la empresa y escribe la salida en ddmrp.siri_traslado / siri_protegido / siri_corrida.
//!
//! Reglas (todas parametrizables en «Reglas SIRI», por empresa):
//!  A. Sobrestock con colchon sobre el TOG ajustado.
//!     Origen:  base = inventario (+ transito si `usar_flujo_neto`); exceso_bruto = max(0, base - TOG);
//!              retenido = TOG * (1 + alpha); extraible = max(0, base - retenido) (sin TOG: exceso_bruto - exceso_bruto * alpha),
//!              nunca mas que el inventario fisico.
//!     Destino: activo, con venta demostrada (max(ADU, venta promedio mes) >= min_venta; en modo descontinuados > 0),
//!              tope = round(TOG * (1 + alpha)); cupo = tope - base si base < tope. Con `tope_usa_adu` (apagado por defecto) el tope parte del
//!              mayor entre TOG y ADU: round(max(TOG, round(ADU)) * (1 + alpha)).
//!  B. Protecciones (solo en modo estandar): promocion activa (bloqueo total) y periodo de gracia de productos nuevos
//!     (antiguedad <= meses_gracia y sin historico: ADU <= 0 o venta <= 0 o TOG <= 0).
//!  C. Rutas consolidadas: por tienda origen (de mayor a menor valor en exceso) se abren rutas cuyo valor consolidado supere
//!     el umbral de flete, prefiriendo local (<= km_local), regional (<= km_regional) y luego nacional; despues se cuelgan
//!     unidades sueltas en las rutas ya abiertas (sin exigir otro flete) y lo que quede va al CEDI o se reporta sin destino.
//!  D. Modo descontinuados: sin limite de distancia, origen se vacia (alpha origen 0) si se pide, flete flexible y una segunda
//!     pasada que reparte lo que sobre por velocidad de venta con el metodo del mayor resto (Hamilton).
use serde::Serialize;
use std::collections::HashMap;

pub const R_TIERRA_KM: f64 = 6371.0;

/// Distancia ortodromica (linea recta sobre la esfera) en km.
pub fn haversine_km(lat1: f64, lon1: f64, lat2: f64, lon2: f64) -> f64 {
    let (p1, p2) = (lat1.to_radians(), lat2.to_radians());
    let dp = (lat2 - lat1).to_radians();
    let dl = (lon2 - lon1).to_radians();
    let a = (dp / 2.0).sin().powi(2) + p1.cos() * p2.cos() * (dl / 2.0).sin().powi(2);
    2.0 * R_TIERRA_KM * a.sqrt().atan2((1.0 - a).sqrt())
}

/// Redondeo de Excel / Python round() a entero (mitad hacia el par, como el modelo original en Python).
pub fn rnd(x: f64) -> i64 {
    if !x.is_finite() {
        return 0;
    }
    let r = x.round();
    if (x - x.trunc()).abs() == 0.5 {
        let t = x.trunc();
        return if (t as i64) % 2 == 0 { t as i64 } else { r as i64 };
    }
    r as i64
}

#[derive(Clone, Debug)]
pub struct Config {
    pub alpha: f64,               // colchon sobre el TOG (0.15 = 15 %)
    pub meses_gracia: f64,        // periodo de gracia de productos nuevos (1..6)
    pub nuevo_sin_venta_previa: bool, // true: nuevo = entro dentro de la gracia y no vendia en esa tienda antes; false: ultima entrada + sin historico (SIRI original)
    pub proteger_promos: bool,
    pub umbral_flete: f64,        // valor minimo (COP) de una ruta consolidada tienda -> tienda
    pub max_dist_km: f64,
    pub min_venta: f64,           // venta minima (unidades/mes) para poder recibir
    pub modo_desc: bool,          // modo descontinuados / evacuacion
    pub vaciar_origen: bool,      // en modo descontinuados: alpha origen = 0
    pub flex_flete: bool,         // en modo descontinuados: usar umbral_desc
    pub umbral_desc: f64,
    pub fallback_cedi: bool,      // true: lo que nadie recibe se propone de retorno al CEDI; false: solo se reporta
    pub usar_flujo_neto: bool,    // inventario + transito en origen y destino
    pub tope_usa_adu: bool,       // true: el tope del destino sube al ADU si es mayor que el TOG; false (defecto): tope = TOG ajustado * (1 + alpha)
    pub km_local: f64,
    pub km_regional: f64,
    pub paso_km: f64,             // desempate por distancia dentro de un mismo nivel (cubetas de N km)
}

impl Default for Config {
    fn default() -> Self {
        Config {
            alpha: 0.15, meses_gracia: 3.0, nuevo_sin_venta_previa: true, proteger_promos: true, umbral_flete: 350_000.0, max_dist_km: 2000.0, min_venta: 1.0,
            modo_desc: false, vaciar_origen: true, flex_flete: true, umbral_desc: 0.0, fallback_cedi: true, usar_flujo_neto: true, tope_usa_adu: false,
            km_local: 35.0, km_regional: 180.0, paso_km: 25.0,
        }
    }
}

impl Config {
    pub fn alpha_origen(&self) -> f64 {
        if self.modo_desc && self.vaciar_origen { 0.0 } else { self.alpha }
    }
    pub fn umbral_efectivo(&self) -> f64 {
        if self.modo_desc && self.flex_flete { self.umbral_desc.max(0.0) } else { self.umbral_flete.max(0.0) }
    }
    pub fn max_dist_efectiva(&self) -> f64 {
        if self.modo_desc { f64::INFINITY } else { self.max_dist_km }
    }
}

#[derive(Clone, Debug, Default)]
pub struct Tienda {
    pub id: String,
    pub lat: Option<f64>,
    pub lng: Option<f64>,
    pub activa: bool,
    pub puede_origen: bool,   // no excluida como origen
    pub puede_destino: bool,  // no excluida como destino
}

#[derive(Clone, Debug, Default)]
pub struct Sku {
    pub id: String,
    pub costo: f64,           // costo promedio unitario (COP); 0 = sin costo
}

/// Una referencia en una tienda (de la ultima corrida del motor).
#[derive(Clone, Debug, Default)]
pub struct Linea {
    pub tienda: usize,
    pub sku: usize,
    pub inventario: f64,
    pub transito: f64,
    pub tog: f64,             // TOG ajustado
    pub adu: f64,             // unidades / mes
    pub venta_mes: f64,       // venta promedio mensual de los ultimos meses
    pub promo: bool,
    pub meses_antiguedad: Option<f64>,   // desde la ultima entrada; None = sin fecha (no aplica gracia)
    pub venta_previa: bool,   // la tienda vendio la referencia ANTES del periodo de gracia (entonces no es nueva: solo se repuso)
    pub condenado: bool,      // NxP en esa tienda: no puede recibir
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub enum Tipo {
    TiendaTienda,   // ruta abierta que supera el flete minimo
    Consolidado,    // colgado en una ruta ya abierta (sin flete adicional)
    Prorrateo,      // modo descontinuados: reparto por velocidad de venta
    Cedi,           // ultimo recurso: retorno al CEDI
    SinDestino,     // nadie lo recibe y el retorno al CEDI esta apagado: solo se reporta
}

impl Tipo {
    pub fn as_db(&self) -> &'static str {
        match self {
            Tipo::TiendaTienda => "TIENDA_TIENDA",
            Tipo::Consolidado => "CONSOLIDADO",
            Tipo::Prorrateo => "PRORRATEO",
            Tipo::Cedi => "CEDI",
            Tipo::SinDestino => "SIN_DESTINO",
        }
    }
}

#[derive(Clone, Debug)]
pub struct Traslado {
    pub origen: usize,              // indice de tienda
    pub destino: Option<usize>,     // None = CEDI o sin destino
    pub sku: usize,
    pub unidades: i64,
    pub tipo: Tipo,
    pub distancia_km: Option<f64>,
    pub regla: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub enum Motivo {
    Promocion,
    NuevoGracia,
}

impl Motivo {
    pub fn as_db(&self) -> &'static str {
        match self { Motivo::Promocion => "PROMOCION", Motivo::NuevoGracia => "NUEVO_GRACIA" }
    }
}

#[derive(Clone, Debug)]
pub struct Protegido {
    pub linea: usize,
    pub unidades: i64,
    pub motivo: Motivo,
}

/// Lo que el modelo calculo para cada linea (para el detalle y el Excel).
#[derive(Clone, Debug, Default)]
pub struct Calculo {
    pub base: i64,               // inventario (+ transito)
    pub exceso_bruto: i64,
    pub retenido: i64,           // colchon que se queda en origen
    pub extraible: i64,          // exceso neto antes de protecciones
    pub redistribuible: i64,     // lo que sale al algoritmo (0 si esta protegido)
    pub tope_destino: i64,
    pub tiene_venta: bool,
    pub cupo: i64,               // capacidad de absorcion inicial como destino
}

#[derive(Clone, Debug, Default, Serialize)]
pub struct Kpis {
    pub modo_descontinuados: bool,
    pub umbral_flete_efectivo_cop: f64,
    pub pct_sobrestock_param: f64,
    pub meses_rotacion_gracia: f64,
    pub unidades_brutas_sobrestock: i64,
    pub costo_bruto_sobrestock_cop: f64,
    pub unidades_retenidas_origen: i64,
    pub costo_retenido_origen_cop: f64,
    pub unidades_protegidas_promocion: i64,
    pub costo_protegido_promocion_cop: f64,
    pub unidades_protegidas_nuevos_gracia: i64,
    pub costo_protegido_nuevos_gracia_cop: f64,
    pub total_unidades_gestionadas: i64,
    pub total_costo_gestionado_cop: f64,
    pub unidades_redistribuidas_tiendas: i64,
    pub costo_redistribuido_tiendas_cop: f64,
    pub pct_recuperacion_tiendas: f64,
    pub unidades_prorrateo_descontinuados: i64,
    pub costo_prorrateo_descontinuados_cop: f64,
    pub unidades_fallback_cedi: i64,
    pub costo_fallback_cedi_cop: f64,
    pub pct_fallback_cedi: f64,
    pub unidades_sin_destino: i64,
    pub costo_sin_destino_cop: f64,
    pub rutas_tienda_a_tienda_aprobadas: usize,
    pub distancia_promedio_km: f64,
    pub tiendas_emisoras: usize,
    pub tiendas_receptoras: usize,
    pub tiendas_activas: usize,
    pub tiendas_inactivas: usize,
    pub tiendas_sin_coordenadas: usize,
    pub skus_intervenidos: usize,
    pub skus_sin_costo_con_exceso: usize,
}

#[derive(Clone, Debug, Default)]
pub struct Resultado {
    pub calculo: Vec<Calculo>,     // uno por linea, mismo orden
    pub traslados: Vec<Traslado>,
    pub protegidos: Vec<Protegido>,
    pub kpis: Kpis,
}

fn dist(t: &[Tienda], a: usize, b: usize) -> Option<f64> {
    match (t[a].lat, t[a].lng, t[b].lat, t[b].lng) {
        (Some(la), Some(lo), Some(lb), Some(lob)) => Some(haversine_km(la, lo, lb, lob)),
        _ => None,
    }
}

/// Paso 1 (reglas A y B): exceso extraible en origen y cupo en destino de cada linea.
pub fn calcular_lineas(lineas: &[Linea], tiendas: &[Tienda], c: &Config) -> (Vec<Calculo>, Vec<Protegido>) {
    let a_or = c.alpha_origen();
    let mut out = Vec::with_capacity(lineas.len());
    let mut prot = vec![];
    for (i, l) in lineas.iter().enumerate() {
        let inv = rnd(l.inventario).max(0);
        let base = if c.usar_flujo_neto { rnd(l.inventario + l.transito).max(0) } else { inv };
        let tog = rnd(l.tog).max(0);
        let exceso_bruto = (base - tog).max(0);
        let extraible = if exceso_bruto <= 0 {
            0
        } else if tog > 0 {
            (base - rnd(tog as f64 * (1.0 + a_or))).max(0)
        } else {
            (exceso_bruto - rnd(exceso_bruto as f64 * a_or)).max(0)
        }
        .min(inv);   // solo se puede mandar lo que fisicamente esta en la tienda
        let retenido = (exceso_bruto - extraible).max(0);

        let mut redistribuible = extraible;
        if !c.modo_desc && extraible > 0 {
            if c.proteger_promos && l.promo {
                prot.push(Protegido { linea: i, unidades: extraible, motivo: Motivo::Promocion });
                redistribuible = 0;
            } else if let Some(m) = l.meses_antiguedad {
                // la ultima entrada se mueve con cada reposicion del CEDI: por si sola marcaria «nueva» casi cualquier referencia surtida hace poco.
                // Por defecto, nueva = entro dentro de la gracia y la tienda NO la vendia antes de ese periodo. El criterio original queda como opcion.
                let nueva = if c.nuevo_sin_venta_previa { !l.venta_previa } else { l.adu <= 0.0 || l.venta_mes <= 0.0 || l.tog <= 0.0 };
                if m <= c.meses_gracia && nueva {
                    prot.push(Protegido { linea: i, unidades: extraible, motivo: Motivo::NuevoGracia });
                    redistribuible = 0;
                }
            }
        }
        let t = &tiendas[l.tienda];
        if !t.activa || !t.puede_origen {
            redistribuible = 0;
        }

        let oportunidad = l.adu.max(l.venta_mes);
        let tiene_venta = if c.modo_desc { oportunidad > 0.0 } else { oportunidad >= c.min_venta };
        let tog_ef = if c.tope_usa_adu { tog.max(rnd(l.adu)) } else { tog };
        let tope = rnd(tog_ef as f64 * (1.0 + c.alpha));
        let cupo = if t.activa && t.puede_destino && !l.condenado && tiene_venta && base < tope { tope - base } else { 0 };
        out.push(Calculo { base, exceso_bruto, retenido, extraible, redistribuible, tope_destino: tope, tiene_venta, cupo });
    }
    (out, prot)
}

/// Algoritmo completo (reglas A a D).
pub fn redistribuir(lineas: &[Linea], tiendas: &[Tienda], skus: &[Sku], c: &Config) -> Resultado {
    let (calc, protegidos) = calcular_lineas(lineas, tiendas, c);
    let umbral = c.umbral_efectivo();
    let max_d = c.max_dist_efectiva();

    // cupo restante por sku -> [(tienda, cupo)] y por (tienda, sku)
    let mut cupo: HashMap<(usize, usize), i64> = HashMap::new();
    let mut vel: HashMap<usize, Vec<(usize, f64)>> = HashMap::new();   // sku -> tiendas con venta (para el prorrateo)
    for (i, l) in lineas.iter().enumerate() {
        if calc[i].cupo > 0 {
            cupo.insert((l.tienda, l.sku), calc[i].cupo);
        }
        let t = &tiendas[l.tienda];
        let v = l.adu.max(l.venta_mes);
        if v > 0.0 && t.activa && t.puede_destino && !l.condenado {
            vel.entry(l.sku).or_default().push((l.tienda, v));
        }
    }
    // destinos posibles por tienda (cualquiera con al menos un cupo)
    let mut destinos: Vec<usize> = cupo.keys().map(|(t, _)| *t).collect();
    destinos.sort_unstable();
    destinos.dedup();

    // excesos por tienda origen
    let mut por_origen: HashMap<usize, Vec<(usize, i64)>> = HashMap::new();   // tienda -> [(sku, unidades)]
    for (i, l) in lineas.iter().enumerate() {
        if calc[i].redistribuible > 0 {
            por_origen.entry(l.tienda).or_default().push((l.sku, calc[i].redistribuible));
        }
    }
    let costo = |k: usize| skus[k].costo.max(0.0);
    let mut origenes: Vec<(usize, f64)> = por_origen.iter().map(|(t, v)| (*t, v.iter().map(|(k, q)| *q as f64 * costo(*k)).sum())).collect();
    origenes.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap().then(tiendas[a.0].id.cmp(&tiendas[b.0].id)));

    let mut tr: Vec<Traslado> = vec![];
    for (o, _) in origenes {
        let mut rem: Vec<(usize, i64)> = por_origen.remove(&o).unwrap_or_default();
        rem.sort_by(|a, b| skus[a.0].id.cmp(&skus[b.0].id));
        let mut abiertas: Vec<usize> = vec![];
        // Etapas 1 y 2: apertura iterativa de rutas consolidadas
        loop {
            if rem.iter().all(|(_, q)| *q <= 0) {
                break;
            }
            let mut mejor: Option<(usize, f64, Option<f64>, (i64, i64, f64))> = None;
            for &j in &destinos {
                if j == o || abiertas.contains(&j) {
                    continue;
                }
                let d = dist(tiendas, o, j);
                if d.unwrap_or(f64::INFINITY) > max_d {
                    continue;
                }
                let pot: f64 = rem.iter().filter(|(_, q)| *q > 0)
                    .map(|(k, q)| (*q).min(*cupo.get(&(j, *k)).unwrap_or(&0)) as f64 * costo(*k)).sum();
                if pot <= umbral || pot <= 0.0 {
                    continue;
                }
                let dd = d.unwrap_or(f64::INFINITY);
                let score = if c.modo_desc {
                    (0, 0, -pot)
                } else {
                    let tier = if dd <= c.km_local { 0 } else if dd <= c.km_regional { 1 } else { 2 };
                    (tier, if dd.is_finite() { rnd(dd / c.paso_km.max(1.0)) } else { i64::MAX }, -pot)
                };
                let es_mejor = match &mejor {
                    None => true,
                    Some((jb, _, db, sb)) => {
                        let ord = if c.modo_desc {
                            // (-pot, dist): mas valor primero, luego mas cerca
                            score.2.partial_cmp(&sb.2).unwrap().then(dd.partial_cmp(&db.unwrap_or(f64::INFINITY)).unwrap())
                        } else {
                            (score.0, score.1).cmp(&(sb.0, sb.1)).then(score.2.partial_cmp(&sb.2).unwrap())
                        };
                        ord == std::cmp::Ordering::Less || (ord == std::cmp::Ordering::Equal && tiendas[j].id < tiendas[*jb].id)
                    }
                };
                if es_mejor {
                    mejor = Some((j, pot, d, score));
                }
            }
            let Some((j, pot, d, _)) = mejor else { break };
            abiertas.push(j);
            for (k, q) in rem.iter_mut() {
                if *q <= 0 {
                    continue;
                }
                let cp = cupo.entry((j, *k)).or_insert(0);
                let x = (*q).min(*cp);
                if x > 0 {
                    *q -= x;
                    *cp -= x;
                    tr.push(Traslado { origen: o, destino: Some(j), sku: *k, unidades: x, tipo: Tipo::TiendaTienda, distancia_km: d,
                        regla: format!("Ruta consolidada {} > umbral {} COP", pot.round(), umbral.round()) });
                }
            }
        }
        // Etapa 3: colgar lo suelto en las rutas ya abiertas (mas cercana primero), sin exigir otro flete minimo
        let mut por_cercania = abiertas.clone();
        por_cercania.sort_by(|a, b| dist(tiendas, o, *a).unwrap_or(f64::INFINITY).partial_cmp(&dist(tiendas, o, *b).unwrap_or(f64::INFINITY)).unwrap());
        for (k, q) in rem.iter_mut() {
            for &j in &por_cercania {
                if *q <= 0 {
                    break;
                }
                let cp = cupo.entry((j, *k)).or_insert(0);
                let x = (*q).min(*cp);
                if x > 0 {
                    *q -= x;
                    *cp -= x;
                    tr.push(Traslado { origen: o, destino: Some(j), sku: *k, unidades: x, tipo: Tipo::Consolidado, distancia_km: dist(tiendas, o, j),
                        regla: "Consolidado en ruta ya abierta (sin flete adicional)".into() });
                }
            }
        }
        // Etapa 3B: modo descontinuados, prorrateo por velocidad de venta (mayor resto / Hamilton)
        if c.modo_desc {
            for (k, q) in rem.iter_mut() {
                if *q <= 0 {
                    continue;
                }
                let cand: Vec<(usize, f64)> = vel.get(k).map(|v| v.iter().filter(|(t, _)| *t != o).cloned().collect()).unwrap_or_default();
                if cand.is_empty() {
                    continue;
                }
                let elegidos: Vec<(usize, f64)> = if umbral > 0.0 {
                    let en_abiertas: Vec<(usize, f64)> = cand.iter().filter(|(t, _)| abiertas.contains(t)).cloned().collect();
                    if !en_abiertas.is_empty() {
                        en_abiertas
                    } else if *q as f64 * costo(*k) > umbral {
                        let n = ((*q as f64 * costo(*k)) / umbral).floor().max(1.0) as usize;
                        let mut v = cand.clone();
                        v.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap().then(tiendas[a.0].id.cmp(&tiendas[b.0].id)));
                        v.truncate(n);
                        v
                    } else {
                        vec![]
                    }
                } else {
                    cand
                };
                if elegidos.is_empty() {
                    continue;
                }
                for (j, x) in hamilton(*q, &elegidos, |j| dist(tiendas, o, j)) {
                    if x > 0 {
                        tr.push(Traslado { origen: o, destino: Some(j), sku: *k, unidades: x, tipo: Tipo::Prorrateo, distancia_km: dist(tiendas, o, j),
                            regla: "Modo descontinuados: prorrateo por velocidad de venta (mayor resto)".into() });
                    }
                }
                *q = 0;
            }
        }
        // Etapa 4: ultimo recurso
        for (k, q) in rem.iter() {
            if *q <= 0 {
                continue;
            }
            let motivo = if vel.get(k).map(|v| v.iter().all(|(t, _)| *t == o)).unwrap_or(true) {
                "Ninguna tienda activa tiene venta de esta referencia"
            } else if costo(*k) <= 0.0 {
                "Sin costo: no suma para el flete minimo y no hubo ruta abierta con cupo"
            } else {
                "No hay cupo en tiendas con venta o la ruta no alcanza el flete minimo"
            };
            tr.push(Traslado { origen: o, destino: None, sku: *k, unidades: *q,
                tipo: if c.fallback_cedi { Tipo::Cedi } else { Tipo::SinDestino }, distancia_km: None, regla: motivo.into() });
        }
    }
    let traslados = consolidar(tr);
    let kpis = kpis(lineas, tiendas, skus, c, &calc, &protegidos, &traslados);
    Resultado { calculo: calc, traslados, protegidos, kpis }
}

/// Reparto entero exacto de `q` unidades en proporcion a la velocidad (metodo del mayor resto). Desempate: mayor fraccion,
/// mayor velocidad, menor distancia.
pub fn hamilton(q: i64, cand: &[(usize, f64)], d: impl Fn(usize) -> Option<f64>) -> Vec<(usize, i64)> {
    let total: f64 = cand.iter().map(|x| x.1).sum();
    if q <= 0 || total <= 0.0 {
        return vec![];
    }
    let mut filas: Vec<(usize, f64, i64, f64)> = cand.iter().map(|(t, v)| {
        let exact = q as f64 * v / total;
        let base = exact.floor() as i64;
        (*t, *v, base, exact - base as f64)
    }).collect();
    let resto = q - filas.iter().map(|f| f.2).sum::<i64>();
    filas.sort_by(|a, b| b.3.partial_cmp(&a.3).unwrap()
        .then(b.1.partial_cmp(&a.1).unwrap())
        .then(d(a.0).unwrap_or(f64::INFINITY).partial_cmp(&d(b.0).unwrap_or(f64::INFINITY)).unwrap())
        .then(a.0.cmp(&b.0)));
    for f in filas.iter_mut().take(resto.max(0) as usize) {
        f.2 += 1;
    }
    filas.into_iter().map(|f| (f.0, f.2)).collect()
}

/// Une los duplicados (origen, destino, sku): manda el primer tipo, salvo que alguno sea prorrateo.
fn consolidar(tr: Vec<Traslado>) -> Vec<Traslado> {
    let mut idx: HashMap<(usize, Option<usize>, usize, bool), usize> = HashMap::new();
    let mut out: Vec<Traslado> = vec![];
    for t in tr {
        let es_fondo = matches!(t.tipo, Tipo::Cedi | Tipo::SinDestino);
        let k = (t.origen, t.destino, t.sku, es_fondo);
        if let Some(&i) = idx.get(&k) {
            out[i].unidades += t.unidades;
            if t.tipo == Tipo::Prorrateo {
                out[i].tipo = Tipo::Prorrateo;
                out[i].regla = t.regla;
            }
        } else {
            idx.insert(k, out.len());
            out.push(t);
        }
    }
    out
}

fn kpis(lineas: &[Linea], tiendas: &[Tienda], skus: &[Sku], c: &Config, calc: &[Calculo], prot: &[Protegido], tr: &[Traslado]) -> Kpis {
    let costo = |k: usize| skus[k].costo.max(0.0);
    let mut k = Kpis {
        modo_descontinuados: c.modo_desc,
        umbral_flete_efectivo_cop: c.umbral_efectivo(),
        pct_sobrestock_param: c.alpha,
        meses_rotacion_gracia: c.meses_gracia,
        ..Default::default()
    };
    let mut sin_costo: std::collections::HashSet<usize> = Default::default();
    for (i, l) in lineas.iter().enumerate() {
        let cu = costo(l.sku);
        k.unidades_brutas_sobrestock += calc[i].exceso_bruto;
        k.costo_bruto_sobrestock_cop += calc[i].exceso_bruto as f64 * cu;
        k.unidades_retenidas_origen += calc[i].retenido;
        k.costo_retenido_origen_cop += calc[i].retenido as f64 * cu;
        if calc[i].exceso_bruto > 0 && cu <= 0.0 {
            sin_costo.insert(l.sku);
        }
    }
    for p in prot {
        let cu = costo(lineas[p.linea].sku);
        match p.motivo {
            Motivo::Promocion => { k.unidades_protegidas_promocion += p.unidades; k.costo_protegido_promocion_cop += p.unidades as f64 * cu; }
            Motivo::NuevoGracia => { k.unidades_protegidas_nuevos_gracia += p.unidades; k.costo_protegido_nuevos_gracia_cop += p.unidades as f64 * cu; }
        }
    }
    let mut rutas: std::collections::HashSet<(usize, usize)> = Default::default();
    let (mut emis, mut rec): (std::collections::HashSet<usize>, std::collections::HashSet<usize>) = Default::default();
    let mut skus_i: std::collections::HashSet<usize> = Default::default();
    let (mut dsum, mut dn) = (0.0, 0usize);
    for t in tr {
        let v = t.unidades as f64 * costo(t.sku);
        k.total_unidades_gestionadas += t.unidades;
        k.total_costo_gestionado_cop += v;
        skus_i.insert(t.sku);
        match t.tipo {
            Tipo::TiendaTienda | Tipo::Consolidado | Tipo::Prorrateo => {
                k.unidades_redistribuidas_tiendas += t.unidades;
                k.costo_redistribuido_tiendas_cop += v;
                if t.tipo == Tipo::Prorrateo {
                    k.unidades_prorrateo_descontinuados += t.unidades;
                    k.costo_prorrateo_descontinuados_cop += v;
                }
                if let Some(d) = t.destino {
                    if rutas.insert((t.origen, d)) {
                        if let Some(km) = t.distancia_km { dsum += km; dn += 1; }
                    }
                    rec.insert(d);
                }
                emis.insert(t.origen);
            }
            Tipo::Cedi => { k.unidades_fallback_cedi += t.unidades; k.costo_fallback_cedi_cop += v; }
            Tipo::SinDestino => { k.unidades_sin_destino += t.unidades; k.costo_sin_destino_cop += v; }
        }
    }
    let tot = k.total_unidades_gestionadas.max(1) as f64;
    k.pct_recuperacion_tiendas = (k.unidades_redistribuidas_tiendas as f64 / tot * 1000.0).round() / 10.0;
    k.pct_fallback_cedi = (k.unidades_fallback_cedi as f64 / tot * 1000.0).round() / 10.0;
    k.rutas_tienda_a_tienda_aprobadas = rutas.len();
    k.distancia_promedio_km = if dn > 0 { (dsum / dn as f64 * 10.0).round() / 10.0 } else { 0.0 };
    k.tiendas_emisoras = emis.len();
    k.tiendas_receptoras = rec.len();
    k.tiendas_activas = tiendas.iter().filter(|t| t.activa).count();
    k.tiendas_inactivas = tiendas.len() - k.tiendas_activas;
    k.tiendas_sin_coordenadas = tiendas.iter().filter(|t| t.activa && (t.lat.is_none() || t.lng.is_none())).count();
    k.skus_intervenidos = skus_i.len();
    k.skus_sin_costo_con_exceso = sin_costo.len();
    k
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tienda(id: &str, lat: f64, lng: f64) -> Tienda {
        Tienda { id: id.into(), lat: Some(lat), lng: Some(lng), activa: true, puede_origen: true, puede_destino: true }
    }
    fn linea(t: usize, k: usize, inv: f64, tog: f64, adu: f64) -> Linea {
        Linea { tienda: t, sku: k, inventario: inv, tog, adu, venta_mes: adu, ..Default::default() }
    }
    fn cfg() -> Config { Config { usar_flujo_neto: false, ..Default::default() } }

    #[test]
    fn haversine_medellin_bogota() {
        let d = haversine_km(6.2442, -75.5812, 4.7110, -74.0721);
        assert!((d - 240.0).abs() < 10.0, "{d}");
    }

    #[test]
    fn hamilton_reparte_exacto() {
        let r = hamilton(10, &[(0, 1.0), (1, 1.0), (2, 1.0)], |_| None);
        assert_eq!(r.iter().map(|x| x.1).sum::<i64>(), 10);
        let mut v: Vec<i64> = r.iter().map(|x| x.1).collect();
        v.sort();
        assert_eq!(v, vec![3, 3, 4]);
    }

    /// Prueba 1: Inv=80, TOG=20, alpha=0.15 -> retenido 3 (se queda 23), extraible 57; ningun destino pasa round(max(TOG, ADU) * 1.15).
    #[test]
    fn regla_15_por_ciento() {
        let t = vec![tienda("A", 6.2, -75.6), tienda("B", 6.21, -75.6), tienda("C", 6.22, -75.6)];
        let s = vec![Sku { id: "001".into(), costo: 100_000.0 }];
        let l = vec![linea(0, 0, 80.0, 20.0, 5.0), linea(1, 0, 2.0, 20.0, 10.0), linea(2, 0, 0.0, 10.0, 30.0)];
        let c = Config { tope_usa_adu: true, ..cfg() };   // opcion encendida: el tope parte del ADU cuando es mayor que el TOG
        let (calc, _) = calcular_lineas(&l, &t, &c);
        assert_eq!(calc[0].exceso_bruto, 60);
        assert_eq!(calc[0].retenido, 3);
        assert_eq!(calc[0].extraible, 57);
        let r = redistribuir(&l, &t, &s, &c);
        let recibe = |d: usize| r.traslados.iter().filter(|x| x.destino == Some(d)).map(|x| x.unidades).sum::<i64>();
        assert!(2 + recibe(1) <= rnd(20.0 * 1.15));       // B: tope 23
        assert!(0 + recibe(2) <= rnd(30.0 * 1.15));       // C: tope sobre el ADU (30) porque es mayor que su TOG
        assert_eq!(recibe(1), 21);
        assert_eq!(recibe(2), 34);
        let cedi: i64 = r.traslados.iter().filter(|x| x.tipo == Tipo::Cedi).map(|x| x.unidades).sum();
        assert_eq!(cedi, 2);
    }

    /// Regla de compras: el destino nunca queda por encima de TOG ajustado x 1,15, aunque el ADU sea mayor (caso SV041 / 192013: TOG 26, ADU 81, base 54).
    #[test]
    fn tope_destino_solo_sobre_el_tog() {
        let t = vec![tienda("A", 6.2, -75.6), tienda("B", 6.21, -75.6), tienda("C", 6.22, -75.6)];
        let s = vec![Sku { id: "001".into(), costo: 100_000.0 }];
        let l = vec![linea(0, 0, 200.0, 20.0, 5.0), linea(1, 0, 54.0, 26.0, 81.0), linea(2, 0, 0.0, 10.0, 30.0)];
        let c = cfg();   // por defecto el ADU no sube el tope
        let (calc, _) = calcular_lineas(&l, &t, &c);
        assert_eq!(calc[1].tope_destino, rnd(26.0 * 1.15));   // 30
        assert_eq!(calc[1].cupo, 0);                           // ya esta en 54, sobre el tope: no recibe nada
        assert_eq!(calc[2].tope_destino, rnd(10.0 * 1.15));   // 12, no 35 (ADU 30)
        let r = redistribuir(&l, &t, &s, &c);
        let recibe = |d: usize| r.traslados.iter().filter(|x| x.destino == Some(d)).map(|x| x.unidades).sum::<i64>();
        assert_eq!(recibe(1), 0);
        assert!(recibe(2) <= rnd(10.0 * 1.15));
        // con la opcion encendida se recupera el comportamiento anterior (tope sobre el ADU)
        let c2 = Config { tope_usa_adu: true, ..cfg() };
        let (calc2, _) = calcular_lineas(&l, &t, &c2);
        assert_eq!(calc2[1].tope_destino, rnd(81.0 * 1.15));  // 93
        assert!(calc2[1].cupo > 0);
    }

    /// Prueba 2: producto nuevo sin historico dentro del periodo de gracia: no se extrae y queda protegido.
    #[test]
    fn periodo_de_gracia() {
        let t = vec![tienda("A", 6.2, -75.6), tienda("B", 6.21, -75.6)];
        let s = vec![Sku { id: "001".into(), costo: 100_000.0 }];
        let mut a = linea(0, 0, 50.0, 0.0, 0.0);
        a.meses_antiguedad = Some(2.0);
        let l = vec![a, linea(1, 0, 0.0, 20.0, 10.0)];
        let r = redistribuir(&l, &t, &s, &cfg());
        assert_eq!(r.calculo[0].redistribuible, 0);
        assert!(r.protegidos.iter().any(|p| p.motivo == Motivo::NuevoGracia && p.unidades > 0));
        assert!(r.traslados.is_empty());
        // fuera del periodo si sale
        let mut l2 = l.clone();
        l2[0].meses_antiguedad = Some(5.0);
        assert!(redistribuir(&l2, &t, &s, &cfg()).calculo[0].redistribuible > 0);
    }

    /// La ultima entrada reciente no basta: una referencia que la tienda ya vendia antes de la gracia solo se repuso y si se redistribuye.
    /// Con el criterio original (sin_venta_previa = false) una referencia con venta y ADU tampoco queda protegida, pero una sin venta reciente si.
    #[test]
    fn gracia_no_protege_lo_repuesto() {
        let t = vec![tienda("A", 6.2, -75.6), tienda("B", 6.21, -75.6)];
        let s = vec![Sku { id: "001".into(), costo: 100_000.0 }];
        let mut a = linea(0, 0, 50.0, 10.0, 0.0);      // sin venta en los ultimos meses, surtida hace 1 mes
        a.meses_antiguedad = Some(1.0);
        a.venta_previa = true;                          // pero la tienda la vendia antes: no es nueva
        let l = vec![a, linea(1, 0, 0.0, 20.0, 10.0)];
        assert!(redistribuir(&l, &t, &s, &cfg()).calculo[0].redistribuible > 0);
        let mut orig = cfg();
        orig.nuevo_sin_venta_previa = false;            // criterio original: sin venta reciente => la protege
        assert_eq!(redistribuir(&l, &t, &s, &orig).calculo[0].redistribuible, 0);
        let mut l2 = l.clone();
        l2[0].venta_previa = false;                     // de verdad nueva en la tienda: protegida aunque ya venda
        l2[0].adu = 3.0; l2[0].venta_mes = 3.0;
        assert_eq!(redistribuir(&l2, &t, &s, &cfg()).calculo[0].redistribuible, 0);
    }

    /// Prueba 3: referencia en promocion: no se extrae en modo estandar y queda en protegidos.
    #[test]
    fn promocion_blindada() {
        let t = vec![tienda("A", 6.2, -75.6), tienda("B", 6.21, -75.6)];
        let s = vec![Sku { id: "001".into(), costo: 100_000.0 }];
        let mut a = linea(0, 0, 80.0, 20.0, 5.0);
        a.promo = true;
        let l = vec![a, linea(1, 0, 0.0, 20.0, 10.0)];
        let r = redistribuir(&l, &t, &s, &cfg());
        assert!(r.traslados.is_empty());
        assert_eq!(r.protegidos[0].motivo, Motivo::Promocion);
        assert_eq!(r.protegidos[0].unidades, 57);
    }

    /// Prueba 4: tienda inactiva nunca recibe.
    #[test]
    fn tienda_inactiva_no_recibe() {
        let mut t = vec![tienda("A", 6.2, -75.6), tienda("B", 6.21, -75.6), tienda("C", 6.22, -75.6)];
        t[1].activa = false;
        let s = vec![Sku { id: "001".into(), costo: 100_000.0 }];
        let l = vec![linea(0, 0, 80.0, 20.0, 5.0), linea(1, 0, 0.0, 50.0, 40.0), linea(2, 0, 0.0, 20.0, 10.0)];
        let r = redistribuir(&l, &t, &s, &cfg());
        assert!(r.traslados.iter().all(|x| x.destino != Some(1)));
        assert!(r.traslados.iter().any(|x| x.destino == Some(2)));
    }

    /// Prueba 5: ruta que no supera el flete minimo no se aprueba; lo suelto se cuelga de una ruta ya abierta.
    #[test]
    fn flete_minimo_y_consolidado() {
        let t = vec![tienda("A", 6.2, -75.6), tienda("B", 6.21, -75.6), tienda("C", 6.25, -75.6)];
        let s = vec![Sku { id: "001".into(), costo: 10_000.0 }, Sku { id: "002".into(), costo: 1_000.0 }];
        // A tiene 57 extraibles de 001 (570.000) y 20 de 002; B (cerca) recibe 001 y 002; C solo 002 (valor chico, no abre ruta)
        let l = vec![
            linea(0, 0, 80.0, 20.0, 5.0), linea(0, 1, 40.0, 17.0, 5.0),
            linea(1, 0, 0.0, 60.0, 50.0), linea(1, 1, 0.0, 5.0, 5.0),
            linea(2, 1, 0.0, 50.0, 40.0),
        ];
        let r = redistribuir(&l, &t, &s, &cfg());
        assert!(r.traslados.iter().all(|x| x.destino != Some(2)), "C no llega a 350.000 COP: no se abre ruta");
        assert!(r.traslados.iter().any(|x| x.destino == Some(1) && x.sku == 0 && x.tipo == Tipo::TiendaTienda));
        // con un umbral alto nada sale tienda -> tienda
        let c2 = Config { umbral_flete: 10_000_000.0, ..cfg() };
        let r2 = redistribuir(&l, &t, &s, &c2);
        assert!(r2.traslados.iter().all(|x| x.tipo == Tipo::Cedi));
        // consolidado: B con cupo de 002 pero el valor de 002 solo (6 u * 1000) no abre ruta; va colgado de la ruta de 001
        let l3 = vec![
            linea(0, 0, 80.0, 20.0, 5.0), linea(0, 1, 40.0, 17.0, 5.0),
            linea(1, 0, 0.0, 60.0, 50.0), linea(1, 1, 0.0, 5.0, 5.0),
        ];
        let r3 = redistribuir(&l3, &t, &s, &cfg());
        assert!(r3.traslados.iter().any(|x| x.destino == Some(1) && x.sku == 1));
    }

    /// Prueba 6: modo descontinuados con umbral 0 reparte el 100 % y no manda nada al CEDI.
    #[test]
    fn modo_descontinuados_cero_cedi() {
        let t = vec![tienda("A", 6.2, -75.6), tienda("B", 4.7, -74.0), tienda("C", 3.4, -76.5), tienda("D", 11.0, -74.8)];
        let s = vec![Sku { id: "001".into(), costo: 5_000.0 }];
        let l = vec![linea(0, 0, 200.0, 20.0, 5.0), linea(1, 0, 10.0, 10.0, 3.0), linea(2, 0, 10.0, 10.0, 1.0), linea(3, 0, 0.0, 0.0, 0.0)];
        let c = Config { modo_desc: true, vaciar_origen: true, flex_flete: true, umbral_desc: 0.0, ..cfg() };
        let r = redistribuir(&l, &t, &s, &c);
        assert_eq!(r.kpis.unidades_fallback_cedi, 0);
        let enviado: i64 = r.traslados.iter().map(|x| x.unidades).sum();
        assert_eq!(enviado, 180);   // TOG 20 con alpha origen 0: se va todo lo que pasa del TOG
        assert!(r.traslados.iter().all(|x| x.destino != Some(3)), "D no tiene venta");
        assert!(r.traslados.iter().any(|x| x.tipo == Tipo::Prorrateo));
    }

    /// Fallback apagado: lo que nadie recibe queda como SIN_DESTINO, no como retorno al CEDI.
    #[test]
    fn sin_retorno_al_cedi() {
        let t = vec![tienda("A", 6.2, -75.6)];
        let s = vec![Sku { id: "001".into(), costo: 5_000.0 }];
        let l = vec![linea(0, 0, 80.0, 20.0, 5.0)];
        let r = redistribuir(&l, &t, &s, &Config { fallback_cedi: false, ..cfg() });
        assert_eq!(r.traslados.len(), 1);
        assert_eq!(r.traslados[0].tipo, Tipo::SinDestino);
        assert_eq!(r.kpis.unidades_fallback_cedi, 0);
        assert_eq!(r.kpis.unidades_sin_destino, 57);
    }

    /// Con flujo neto, el transito cuenta en el destino (no se le llena dos veces) y en el origen solo sale lo fisico.
    #[test]
    fn flujo_neto() {
        let t = vec![tienda("A", 6.2, -75.6), tienda("B", 6.21, -75.6)];
        let s = vec![Sku { id: "001".into(), costo: 200_000.0 }];
        let mut b = linea(1, 0, 0.0, 20.0, 10.0);
        b.transito = 20.0;
        let l = vec![linea(0, 0, 80.0, 20.0, 5.0), b];
        let r = redistribuir(&l, &t, &s, &Config { usar_flujo_neto: true, ..cfg() });
        assert_eq!(r.traslados.iter().filter(|x| x.destino == Some(1)).map(|x| x.unidades).sum::<i64>(), 3);
    }

    /// Sin coordenadas no se puede medir la distancia: en modo estandar no se abre ruta.
    #[test]
    fn sin_coordenadas_no_abre_ruta() {
        let mut t = vec![tienda("A", 6.2, -75.6), tienda("B", 6.21, -75.6)];
        t[1].lat = None;
        let s = vec![Sku { id: "001".into(), costo: 100_000.0 }];
        let l = vec![linea(0, 0, 80.0, 20.0, 5.0), linea(1, 0, 0.0, 60.0, 50.0)];
        let r = redistribuir(&l, &t, &s, &cfg());
        assert!(r.traslados.iter().all(|x| x.tipo == Tipo::Cedi));
        assert_eq!(r.kpis.tiendas_sin_coordenadas, 1);
    }
}
