//! Motor DDMRP – modelo de la hoja "Modelo" (Descripcion y Formulas DDMRP.xlsx, fila 6).
//!
//! Resumen del modelo (columnas del Excel entre parentesis):
//!  1. Bloque pronostico (BI..CB): con las ventas de la ventana se calcula un ADU de referencia (BK) y, con ese ADU, un buffer
//!     completo (zonas BP..BV, topes ajustados BW/BX). El "Pronostico" (BZ) es TOY aj + (TOG aj - TOY aj) / divisor (Excel: 3) y se
//!     ajusta a 30-60 dias de inventario del ADU de referencia (CA, CB) -> Forecast (P/Q). NO viene del maestro de pronosticos
//!     (salvo `pron_calculado = 0`, o tiendas/referencias nuevas con pocos meses de venta).
//!  2. Bloque principal (R..AM): ADU (W) = promedio de los ultimos 4 meses + Q, mas su variabilidad.
//!     Zonas: ZA, ZRB, ZRS, ZV; topes TOR, TOY, TOG; ajuste por cotas/promocion -> TOY y TOG ajustados.
//!  3. Flujo neto = inventario + transito - demanda calificada; zona y cantidad sugerida
//!     (esta ultima parte NO esta en el Excel: es una propuesta, ver `decidir`).
pub mod siri;

use rayon::prelude::*;
use serde::Serialize;

// ---------- utilidades con semantica de Excel ----------

const EPS: f64 = 1e-9;

/// REDONDEAR.MAS / ROUNDUP (sobre positivos). EPS evita que 3.0000000000000004 suba a 4.
pub fn roundup(x: f64) -> f64 {
    (x - EPS).ceil() + 0.0
}

/// REDONDEAR / ROUND (mitades se alejan de cero, igual que Excel).
pub fn round_xl(x: f64) -> f64 {
    if x >= 0.0 { (x + EPS).round() } else { (x - EPS).round() }
}

pub fn promedio(xs: &[f64]) -> f64 {
    if xs.is_empty() { 0.0 } else { xs.iter().sum::<f64>() / xs.len() as f64 }
}

/// DESVEST.M (desviacion estandar muestral). Con menos de 2 datos Excel da error -> aqui 0.
pub fn desvest_m(xs: &[f64]) -> f64 {
    let n = xs.len();
    if n < 2 { return 0.0; }
    let m = promedio(xs);
    (xs.iter().map(|x| (x - m).powi(2)).sum::<f64>() / (n as f64 - 1.0)).sqrt()
}

fn div(a: f64, b: f64) -> f64 {
    if b == 0.0 { 0.0 } else { a / b } // SI.ERROR(a/b; 0)
}

// ---------- parametros y factores (tablas editables) ----------

#[derive(Debug, Clone)]
pub struct Tramo {
    pub factor: f64,
    pub desde: f64,
    pub hasta: Option<f64>,
}

#[derive(Debug, Clone)]
pub struct Factores {
    pub lt: Vec<Tramo>,
    pub var: Vec<Tramo>,
}

/// Replica los SI(Y(x>=desde; x<=hasta)...) del Excel: el primer tramo incluye `desde`,
/// los demas son (desde, hasta]; el ultimo puede ser abierto. Fuera de tramos -> 0.
pub fn factor(tramos: &[Tramo], x: f64) -> f64 {
    let mut ord: Vec<&Tramo> = tramos.iter().collect();
    ord.sort_by(|a, b| a.desde.partial_cmp(&b.desde).unwrap());
    for (i, t) in ord.iter().enumerate() {
        let sobre = if i == 0 { x >= t.desde } else { x > t.desde };
        if sobre && t.hasta.map_or(true, |h| x <= h) {
            return t.factor;
        }
    }
    0.0
}

#[derive(Debug, Clone)]
pub struct Parametros {
    pub mult_cota_max_promo: f64, // AZ = cota max x 1.2
    pub mult_cota_min_promo: f64, // BA = cota min x 1.1
    pub tope_cota_max_promo: f64, // AZ no pasa de esto (Excel de Felipe: 200% = 2.0); 0 = sin tope. BA no lleva tope: 200%-(200%-AY*1.7) = AY*1.7
    pub adu_bajo_min: f64,        // ADU entre min y max => ZRB = 0
    pub adu_bajo_max: f64,
    // --- reglas de pedido (editables en la pantalla "Reglas") ---
    pub regla_disparo: u8,        // 1 = NFP <= TOY aj, 2 = NFP <= TOR, 3 = NFP < TOG aj
    pub regla_objetivo: u8,       // 1 = TOG aj, 2 = TOY aj, 3 = TOY aj + mitad de la zona verde ajustada
    pub regla_redondeo: u8,       // 1 = arriba, 2 = cercano, 3 = abajo (al multiplo de despacho)
    pub sumar_vectorizacion: bool,
    pub vect_en_adu: bool,           // Excel (Promedio ADU, col. T): con promocion (indicativo 1) y promedio < vectorizacion, el promedio del ADU es la vectorizacion
    pub incluir_transito: bool,
    pub restar_demanda_calificada: bool,
    pub cantidad_minima: f64,
    // --- ventana de historia ---
    pub meses_historia: usize, // meses de venta para BK/variabilidad (Excel: 7, incluye el mes en curso)
    pub meses_adu: usize,      // ultimos meses (+ forecast) que entran al ADU (Excel: 4)
    pub pron_meses_minimos: usize, // con menos meses de venta que esto, el pronostico se usa tal cual (0 = nunca; tienda/lab nuevo)
    pub pron_calculado: bool,  // true: el pronostico (BZ) se calcula del propio historial (Excel BI..CB); false: valor estatico del maestro
    pub vect_piso_pron: bool,  // modelo de Felipe (AU): la vectorizacion es SIEMPRE el piso del ADU de referencia (promedio de la ventana) del bloque de pronostico, haya o no promocion
    pub promo_en_pron: bool,   // true: el pronostico calculado aplica las cotas de promocion (BW/BX); false: usa TOY y TOG a secas (Felipe). La promocion igual ajusta el TOG del buffer principal
    pub arranque: bool,        // reglas de arranque: tienda SV sin inventario ni ventas de un laboratorio dado (tiendas por prefijo): se piden `arranque_u` unidades (`arranque_u_promo` con promocion 1), al multiplo de despacho
    pub arranque_prefijos: Vec<String>, // prefijos de codigo de tienda a los que aplica (ddmrp.arranque_prefijo, ej. SV)
    pub arranque_lab: f64,     // laboratorio al que aplican (codigo numerico, ej. 19 = '019'); 0 = cualquiera
    pub arranque_u: f64,
    pub arranque_u_promo: f64,
    pub pron_divisor: f64,     // BZ = TOY aj + (TOG aj - TOY aj) / divisor (Excel de ejemplo: 3)
}

impl Default for Parametros {
    fn default() -> Self {
        Parametros {
            mult_cota_max_promo: 1.2, mult_cota_min_promo: 1.1, tope_cota_max_promo: 2.0, adu_bajo_min: 1.0, adu_bajo_max: 4.0,
            regla_disparo: 1, regla_objetivo: 1, regla_redondeo: 1,
            sumar_vectorizacion: true, vect_en_adu: true, incluir_transito: true, restar_demanda_calificada: true, cantidad_minima: 0.0,
            meses_historia: 7, meses_adu: 4, pron_meses_minimos: 3, pron_calculado: true, vect_piso_pron: false, promo_en_pron: true, arranque: false, arranque_prefijos: vec!["SV".to_string()], arranque_lab: 19.0, arranque_u: 2.0, arranque_u_promo: 3.0, pron_divisor: 3.0,
        }
    }
}

// ---------- entrada / salida ----------

#[derive(Debug, Clone)]
pub struct Entrada {
    pub empresa: String,
    pub bodega_id: String,
    pub producto_id: String,
    /// Ventas mensuales de los ultimos 7 meses: [mes-6, ..., mes-1, mes actual] (columnas J..P).
    pub ventas: Vec<f64>, // oldest -> mes en curso; el motor usa los ultimos `meses_historia`
    pub pronostico: f64,
    pub lead_time: f64,       // AA (dias)
    pub frecuencia: f64,      // AC
    pub unidad_despacho: f64, // AD
    pub cota_max: f64,        // AX
    pub cota_min: f64,        // AY
    pub promo: i16,           // indicativo de promocion (AN): 0, 1, 2
    pub aum_cota_max: f64,    // % de aumento de la cota max en promocion de ESTA referencia (AZ = AX x (1+x)); negativo = sin dato -> multiplicador global
    pub aum_cota_min: f64,    // idem para la cota min (BA = AY x (1+x))
    pub vectorizacion: f64,   // vectorización
    pub inventario: f64,
    pub en_transito: f64,
    pub demanda_calificada: f64,
    /// 0 = usa la regla global; 1, 2 o 3 = regla propia de este item (o de su laboratorio)
    pub regla_objetivo: u8,
    /// 0 = usa la regla de disparo global; 1, 2 o 3 = la de este item (p. ej. 3 = pide tambien en zona verde, lo que se configura por proveedor en compras)
    pub regla_disparo: u8,
    /// Colchon del proveedor: multiplica la zona roja (base + seguridad). 1 (o menos) = sin cambio.
    pub factor_tor: f64,
    /// Meses CON pronostico de ESTA tienda (apertura de tienda), contados desde su primera venta: durante esos meses el pronostico del maestro se usa tal cual y despues manda el historial.
    /// Negativo = la tienda no tiene apertura registrada: rige la regla global `pron_meses_minimos`. 0 = nunca.
    pub meses_espejo: f64,
    pub laboratorio: String,  // codigo del laboratorio (categoria del item)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub enum Zona {
    Roja,
    Amarilla,
    Verde,
    Exceso,
    /// Sin buffer (sin ADU) y sin stock: no hay nada que gestionar, ni alerta ni semaforo
    NoAplica,
}

impl Zona {
    pub fn as_db(&self) -> &'static str {
        match self {
            Zona::Roja => "ROJA",
            Zona::Amarilla => "AMARILLA",
            Zona::Verde => "VERDE",
            Zona::Exceso => "EXCESO",
            Zona::NoAplica => "NO_APLICA",
        }
    }
}

#[derive(Debug, Clone, Copy, Serialize)]
pub struct Zonas {
    pub zrb: f64,
    pub zrs: f64,
    pub za: f64,
    pub zv: f64,
    pub tor: f64,
    pub toy: f64,
    pub tog: f64,
}

#[derive(Debug, Clone, Serialize)]
pub struct Resultado {
    pub empresa: String,
    pub bodega_id: String,
    pub producto_id: String,
    pub adu: f64,      // W
    pub iv: f64,       // Y
    pub forecast: f64, // Q
    pub lead_time: f64,
    pub frecuencia: f64,
    pub unidad_despacho: f64,
    pub zonas: Zonas,
    pub toy_aj: f64, // AL
    pub tog_aj: f64, // AM
    pub inventario: f64,
    pub en_transito: f64,
    pub demanda_calificada: f64,
    pub flujo_neto: f64,
    pub pct_buffer: f64,
    pub zona: Zona,
    pub vectorizacion: f64,
    pub cantidad_sugerida: f64,
    /// regla de "hasta donde se repone" que se uso en esta fila (1, 2 o 3)
    pub objetivo_usado: u8,
}

// ---------- calculo ----------

/// ZA, ZRB, ZRS, ZV y topes para un ADU (unidades/mes) y su indice de variabilidad.
pub fn zonas(adu: f64, iv: f64, lt: f64, frec: f64, ud: f64, f: &Factores, p: &Parametros) -> Zonas {
    let za = roundup(lt * (adu / 30.0)); // AG
    let zrb = if adu >= p.adu_bajo_min && adu <= p.adu_bajo_max {
        0.0
    } else {
        round_xl(za * factor(&f.lt, lt)) // AE
    };
    let zrs = round_xl(zrb * factor(&f.var, iv)); // AF
    let tor = zrb + zrs; // AI
    let toy = tor + za; // AJ
    let zv = if adu == 0.0 || toy == 0.0 {
        0.0
    } else {
        roundup(frec * (adu / 30.0)).max(ud).max(zrb) // AH
    };
    Zonas { zrb, zrs, za, zv, tor, toy, tog: toy + zv }
}

/// Colchon por proveedor: multiplica la zona roja (base y seguridad) por `k`. La amarilla y la verde conservan su tamano, asi que
/// TOY y TOG suben en lo mismo que la roja. `k` <= 1, no finito o sin zona roja = sin cambio.
pub fn con_colchon(z: Zonas, k: f64) -> Zonas {
    if !k.is_finite() || k <= 1.0 || z.tor <= 0.0 {
        return z;
    }
    let zrb = round_xl(z.zrb * k);
    let zrs = round_xl(z.zrs * k);
    let tor = zrb + zrs;
    let toy = tor + z.za;
    let zv = if z.zv > 0.0 { z.zv.max(zrb) } else { 0.0 };
    Zonas { zrb, zrs, za: z.za, zv, tor, toy, tog: toy + zv }
}

/// Forecast ajustado (Q = CB) a partir del pronostico estatico y el ADU de referencia (BK).
pub fn forecast_ajustado(pronostico: f64, bk: f64) -> f64 {
    let ca = div(pronostico, bk) * 30.0; // dias de inventario del pronostico
    if ca == 0.0 {
        return 0.0; // IFERROR: division por cero
    }
    if ca < 30.0 {
        pronostico / ca * 30.0
    } else if ca > 60.0 {
        pronostico / ca * 60.0
    } else {
        pronostico
    }
}

/// ADU de referencia del bloque de pronostico (BK) con las ventas de la ventana.
pub fn adu_referencia(ventas: &[f64]) -> f64 {
    adu_y_variabilidad(ventas).0
}

/// (BK, BM): ADU de referencia y su indice de variabilidad (desviacion / promedio de la ventana).
fn adu_y_variabilidad(ventas: &[f64]) -> (f64, f64) { adu_y_variabilidad_piso(ventas, 0.0) }

/// Igual, con `piso` como minimo del promedio (Excel de Felipe, AU: =SI(PROMEDIO(G:O)<Vectorizacion; Vectorizacion; PROMEDIO(G:O))); la variabilidad se mide contra ese promedio.
fn adu_y_variabilidad_piso(ventas: &[f64], piso: f64) -> (f64, f64) {
    let bi = promedio(ventas);
    let bi = if piso > 0.0 && bi < piso { piso } else { bi };
    let bm = div(desvest_m(ventas), bi);
    (roundup(bi + bi * bm), bm)
}

/// Pronostico calculado (BZ del Excel): con el ADU de referencia (BK) se arma un buffer completo (BN..BV), se ajusta por promocion
/// (BW/BX: sin promocion son TOY y TOG a secas; con promocion se aplican las cotas de promocion) y el pronostico es
/// TOY aj + (TOG aj - TOY aj) / divisor, redondeado.
impl Entrada {
    /// Multiplicador de la cota maxima en promocion: 1 + % propio de la referencia; sin dato, el multiplicador global.
    pub fn mult_max(&self, p: &Parametros) -> f64 { if self.aum_cota_max >= 0.0 { 1.0 + self.aum_cota_max } else { p.mult_cota_max_promo } }
    /// AZ del Excel: cota maxima ajustada en promocion = SI(AX*mult > tope; tope; AX*mult)
    pub fn az(&self, p: &Parametros) -> f64 {
        let a = self.cota_max * self.mult_max(p);
        if p.tope_cota_max_promo > 0.0 { a.min(p.tope_cota_max_promo) } else { a }
    }
    pub fn mult_min(&self, p: &Parametros) -> f64 { if self.aum_cota_min >= 0.0 { 1.0 + self.aum_cota_min } else { p.mult_cota_min_promo } }
}

pub fn pronostico_calculado(bk: f64, bm: f64, e: &Entrada, promo: i16, f: &Factores, p: &Parametros) -> f64 {
    let z = zonas(bk, bm, e.lead_time, e.frecuencia, e.unidad_despacho, f, p);
    let (bw, bx) = if promo == 1 {
        let bw = roundup(z.tog * e.az(p) + z.tor + z.za);
        (bw, roundup(bw + z.zv + z.tog * (e.cota_min * e.mult_min(p))))
    } else {
        (z.toy, z.tog)
    };
    let d = if p.pron_divisor > 0.0 { p.pron_divisor } else { 3.0 };
    round_xl((bx - bw) / d + bw)
}

pub fn calcular(e: &Entrada, f: &Factores, p: &Parametros) -> Resultado {
    // Bloque pronostico -> Q
    let n = p.meses_historia.clamp(2, e.ventas.len().max(2)).min(e.ventas.len());
    let hist = &e.ventas[e.ventas.len() - n..];
    let (bk, bm_ref) = adu_y_variabilidad_piso(hist, if p.vect_piso_pron { e.vectorizacion } else { 0.0 });
    // Promocion: no aplica a bodegas TC / DM
    let pref = e.bodega_id.get(..2).unwrap_or("");
    let promo = if e.promo != 0 && (pref == "TC" || pref == "DM") { 0 } else { e.promo };
    // pronostico del que parte el ajuste a 30-60 dias: el calculado del historial (Excel BI..BZ) o el valor estatico del maestro
    let pron_base = if p.pron_calculado { pronostico_calculado(bk, bm_ref, e, if p.promo_en_pron { promo } else { 0 }, f, p) } else { e.pronostico };
    // meses con historia = desde la primera venta de la ventana hasta hoy (los meses en cero antes de abrir no cuentan)
    let meses_hist = hist.iter().position(|x| *x > 0.0).map_or(0, |i| hist.len() - i);
    // duracion del caso nuevo: con apertura registrada, el pronostico rige durante `meses_espejo` meses de venta (el mes en curso cuenta como el 1) y desde el siguiente manda el
    // historial; sin apertura rige la regla global (`pron_meses_minimos`: pronostico mientras haya MENOS meses que ese numero)
    let min_meses = if e.meses_espejo >= 0.0 { let m = e.meses_espejo.round() as usize; if m > 0 { m + 1 } else { 0 } } else { p.pron_meses_minimos };
    let pron_directo = min_meses > 0 && e.pronostico > 0.0 && meses_hist < min_meses;
    // Pronostico ajustado: normalmente queda entre 1 y 2 veces el ADU de referencia (si no hay historial da 0). En un caso nuevo
    // (pocos meses de venta) el historial no es confiable: se usa el pronostico tal cual y solo se promedian los meses con venta.
    let q = if pron_directo { e.pronostico } else { forecast_ajustado(pron_base, bk) };

    // Bloque principal: ultimos `meses_adu` meses (Excel: 4, M..P) + forecast
    let k = p.meses_adu.clamp(1, n);
    let mut v: Vec<f64> = if pron_directo { hist[hist.len() - meses_hist.min(k)..].to_vec() } else { hist[n - k..].to_vec() };
    if pron_directo && meses_hist == 0 { v.clear(); }
    v.push(q);
    let u = promedio(&v);
    // Excel, columna Promedio ADU: =SI(Y(PROMEDIO(L:P)<Vectorizacion; Promocion=1); Vectorizacion; PROMEDIO(L:P)). Con promocion 1 la vectorizacion es el piso del promedio, y de ahi salen IV y ADU (zonas).
    let u = if p.vect_en_adu && promo == 1 && e.vectorizacion > 0.0 && u < e.vectorizacion { e.vectorizacion } else { u };
    let y = div(desvest_m(&v), u);
    let w = roundup(u + u * y); // ADU (W)

    let z = con_colchon(zonas(w, y, e.lead_time, e.frecuencia, e.unidad_despacho, f, p), e.factor_tor);

    let adu_bajo = w >= p.adu_bajo_min && w <= p.adu_bajo_max;

    let az = e.az(p);
    let ba = e.cota_min * e.mult_min(p);
    let toy_aj = if adu_bajo && promo == 0 {
        z.toy
    } else if promo == 1 {
        roundup(z.tog * az + z.tor + z.za)
    } else {
        roundup(z.tog * e.cota_max + z.tor + z.za)
    };
    let usa_ba = promo == 1 || (promo == 2 && pref == "GN");
    let tog_aj = if adu_bajo && promo == 0 {
        z.tog
    } else if usa_ba {
        roundup(toy_aj + z.zv + z.tog * ba)
    } else {
        roundup(toy_aj + z.zv + z.tog * e.cota_min)
    };

    decidir(e, &z, w, y, q, toy_aj, tog_aj, promo, p)
}

/// Redondea `x` al multiplo de `ud` segun la regla (1 arriba, 2 cercano, 3 abajo).
pub fn a_multiplo(x: f64, ud: f64, regla: u8) -> f64 {
    let ud = if ud > 1.0 { ud } else { 1.0 };
    let k = x / ud;
    let k = match regla { 2 => round_xl(k), 3 => (k + 1e-9).floor(), _ => roundup(k) };
    k * ud
}

/// Flujo neto, zona y cantidad sugerida. PROPUESTA (el Excel termina en los topes ajustados), parametrizada:
///  - flujo neto = inventario + transito - demanda calificada (cada termino activable)
///  - zona segun TOR / TOY ajustado / TOG ajustado
///  - se pide segun `regla_disparo`; se repone hasta `regla_objetivo`, al multiplo de despacho (`regla_redondeo`)
///  - se suma la vectorización si `sumar_vectorizacion`
fn decidir(e: &Entrada, z: &Zonas, w: f64, y: f64, q: f64, toy_aj: f64, tog_aj: f64, promo: i16, p: &Parametros) -> Resultado {
    let transito = if p.incluir_transito { e.en_transito } else { 0.0 };
    let dem = if p.restar_demanda_calificada { e.demanda_calificada } else { 0.0 };
    let nfp = e.inventario + transito - dem;
    let zona = if tog_aj <= 0.0 {
        if nfp > 0.0 { Zona::Exceso } else { Zona::NoAplica } // sin buffer: con stock es sobrestock (capital sin demanda, gestionable); sin stock no aplica
    } else if nfp <= z.tor {
        Zona::Roja
    } else if nfp <= toy_aj {
        Zona::Amarilla
    } else if nfp <= tog_aj {
        Zona::Verde
    } else {
        Zona::Exceso
    };
    let disparo = if (1..=3).contains(&e.regla_disparo) { e.regla_disparo } else { p.regla_disparo };
    let pide = tog_aj > 0.0
        && match disparo {
            2 => nfp <= z.tor,
            3 => nfp < tog_aj,
            _ => nfp <= toy_aj,
        };
    let regla_obj = if (1..=3).contains(&e.regla_objetivo) { e.regla_objetivo } else if (1..=3).contains(&p.regla_objetivo) { p.regla_objetivo } else { 1 };
    // 3 = tope amarillo + la mitad de la zona verde ajustada (sin pasar el tope verde)
    let objetivo = match regla_obj { 2 => toy_aj, 3 => roundup(toy_aj + (tog_aj - toy_aj).max(0.0) / 2.0), _ => tog_aj };
    let base = if pide {
        let falta = objetivo - nfp;
        if falta > 0.0 { a_multiplo(falta, e.unidad_despacho, p.regla_redondeo) } else { 0.0 }
    } else {
        0.0
    };
    let base = if base > 0.0 && base < p.cantidad_minima { 0.0 } else { base };
    let vect = if p.sumar_vectorizacion { e.vectorizacion } else { 0.0 };
    // Reglas de arranque (Excel de Felipe, BT): tienda SV, sin inventario y sin ventas, de un laboratorio dado (019): se piden 2 unidades, o 3 si esta en promocion (indicativo 1), al multiplo de despacho
    let lab_ok = p.arranque_lab <= 0.0 || e.laboratorio.trim().parse::<f64>().map_or(false, |l| (l - p.arranque_lab).abs() < 1e-9);
    let (base, vect) = if p.arranque && p.arranque_prefijos.iter().any(|x| !x.is_empty() && e.bodega_id.starts_with(x.as_str())) && lab_ok && e.inventario <= 0.0 && nfp <= 0.0 && e.ventas.iter().all(|x| *x <= 0.0) {
        (a_multiplo(if promo == 1 { p.arranque_u_promo } else { p.arranque_u }, e.unidad_despacho, 1), 0.0)
    } else { (base, vect) };
    Resultado {
        empresa: e.empresa.clone(),
        bodega_id: e.bodega_id.clone(),
        producto_id: e.producto_id.clone(),
        adu: w,
        iv: y,
        forecast: q,
        lead_time: e.lead_time,
        frecuencia: e.frecuencia,
        unidad_despacho: e.unidad_despacho,
        zonas: *z,
        toy_aj,
        tog_aj,
        inventario: e.inventario,
        en_transito: e.en_transito,
        demanda_calificada: e.demanda_calificada,
        flujo_neto: nfp,
        pct_buffer: if tog_aj > 0.0 { nfp / tog_aj * 100.0 } else { 0.0 },
        zona,
        vectorizacion: e.vectorizacion,
        cantidad_sugerida: base + vect,
        objetivo_usado: regla_obj,
    }
}

/// Procesa todo el lote en paralelo (rayon). Sin estado compartido mutable -> sin locks.
pub fn calcular_lote(items: &[Entrada], f: &Factores, p: &Parametros) -> Vec<Resultado> {
    items.par_iter().map(|e| calcular(e, f, p)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Parametros de las pruebas "a mano": el pronostico es el valor estatico del maestro (no el calculado del historial).
    fn pdef() -> Parametros { let mut p = Parametros::default(); p.pron_calculado = false; p }

    fn factores() -> Factores {
        Factores {
            lt: vec![
                Tramo { factor: 0.61, desde: 0.0, hasta: Some(3.0) },
                Tramo { factor: 0.41, desde: 3.0, hasta: Some(5.0) },
                Tramo { factor: 0.21, desde: 5.0, hasta: Some(50.0) },
            ],
            var: vec![
                Tramo { factor: 0.21, desde: 0.0, hasta: Some(0.5) },
                Tramo { factor: 0.41, desde: 0.5, hasta: Some(0.8) },
                Tramo { factor: 0.61, desde: 0.8, hasta: None },
            ],
        }
    }

    fn base() -> Entrada {
        Entrada {
            empresa: "05".into(),
            bodega_id: "GN442".into(),
            producto_id: "019901".into(),
            ventas: vec![10.0; 7],
            pronostico: 0.0,
            lead_time: 3.0,
            frecuencia: 2.0,
            unidad_despacho: 1.0,
            cota_max: 0.0,
            cota_min: 0.0,
            promo: 0,
            aum_cota_max: -1.0,
            aum_cota_min: -1.0,
            vectorizacion: 0.0,
            inventario: 0.0,
            en_transito: 0.0,
            demanda_calificada: 0.0,
            regla_objetivo: 0,
            regla_disparo: 0,
            factor_tor: 1.0,
            meses_espejo: -1.0,
            laboratorio: String::new(),
        }
    }

    #[test]
    fn factores_por_tramo() {
        let f = factores();
        assert_eq!(factor(&f.lt, 0.0), 0.61); // el primer tramo incluye el limite inferior
        assert_eq!(factor(&f.lt, 3.0), 0.61); // limite superior incluido
        assert_eq!(factor(&f.lt, 3.01), 0.41);
        assert_eq!(factor(&f.lt, 5.0), 0.41);
        assert_eq!(factor(&f.lt, 50.0), 0.21);
        assert_eq!(factor(&f.lt, 51.0), 0.0); // fuera de rango (FALSO en Excel)
        assert_eq!(factor(&f.var, 0.5), 0.21);
        assert_eq!(factor(&f.var, 0.51), 0.41);
        assert_eq!(factor(&f.var, 5.0), 0.61);
    }

    #[test]
    fn roundup_ignora_ruido_flotante() {
        assert_eq!(roundup(3.0000000000000004), 3.0);
        assert_eq!(roundup(1.3), 2.0);
        assert_eq!(roundup(0.0), 0.0);
        assert_eq!(round_xl(2.5), 3.0);
    }

    #[test]
    fn pronostico_directo_en_caso_nuevo() {
        let p = pdef(); let f = factores();
        // tienda nueva: sin ventas, pronostico 30/mes -> ADU = 30 (antes quedaba en 0)
        let mut e = base(); e.ventas = vec![0.0; 7]; e.pronostico = 30.0;
        assert_eq!(calcular(&e, &f, &p).adu, 30.0);
        // un mes de venta (10) y pronostico 30: se usa el pronostico tal cual, promediando con el mes que si vendio
        let mut e = base(); e.ventas = vec![0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 10.0]; e.pronostico = 30.0;
        assert!(calcular(&e, &f, &p).adu >= 20.0);
        // historial de 7 meses: se mantiene el ajuste normal (pronostico 30 con ADU ref 10 -> Q = 20)
        let mut e = base(); e.pronostico = 30.0;
        let r = calcular(&e, &f, &p);
        assert!((r.forecast - 20.0).abs() < 1e-9, "{}", r.forecast);
        // regla apagada: tienda nueva vuelve a 0
        let mut p0 = pdef(); p0.pron_meses_minimos = 0;
        let mut e = base(); e.ventas = vec![0.0; 7]; e.pronostico = 30.0;
        assert_eq!(calcular(&e, &f, &p0).adu, 0.0);
    }

    #[test]
    fn forecast_ajusta_a_30_60_dias() {
        // pronostico 0 -> 0
        assert_eq!(forecast_ajustado(0.0, 10.0), 0.0);
        // CA = 3/10*30 = 9 (<30) -> se lleva al ADU de referencia (10)
        assert!((forecast_ajustado(3.0, 10.0) - 10.0).abs() < 1e-9);
        // CA = 40/10*30 = 120 (>60) -> pronostico/CA*60 = 20
        assert!((forecast_ajustado(40.0, 10.0) - 20.0).abs() < 1e-9);
        // CA = 15/10*30 = 45 (entre 30 y 60) -> queda el pronostico
        assert_eq!(forecast_ajustado(15.0, 10.0), 15.0);
        // sin historial no hay ADU de referencia -> 0
        assert_eq!(forecast_ajustado(15.0, 0.0), 0.0);
    }

    #[test]
    fn ejemplo_a_mano() {
        // Ventas 10/mes, LT 3, frecuencia 2, sin cotas. Calculo a mano:
        // valores [10,10,10,10,0] -> U=8, DesvEst=4.4721, Y=0.559, W=ceil(12.47)=13
        // ZA=ceil(3*13/30)=2 ; ZRB=round(2*0.61)=1 ; ZRS=round(1*0.41)=0 ; ZV=max(ceil(2*13/30)=1,1,1)=1
        let f = factores();
        let r = calcular(&base(), &f, &pdef());
        assert_eq!(r.adu, 13.0);
        assert_eq!(r.zonas.za, 2.0);
        assert_eq!(r.zonas.zrb, 1.0);
        assert_eq!(r.zonas.zrs, 0.0);
        assert_eq!(r.zonas.zv, 1.0);
        assert_eq!((r.zonas.tor, r.zonas.toy, r.zonas.tog), (1.0, 3.0, 4.0));
        assert_eq!((r.toy_aj, r.tog_aj), (3.0 + 0.0, 4.0)); // sin cotas: ajustados = topes
        assert_eq!(r.zona, Zona::Roja);
        assert_eq!(r.cantidad_sugerida, 4.0);
    }

    #[test]
    fn cotas_ajustan_topes() {
        // AL = ceil(TOG*cotaMax + TOR + ZA) = ceil(4*0.35+1+2)=5 ; AM = ceil(AL+ZV+TOG*cotaMin)=ceil(5+1+0.6)=7
        let mut e = base();
        e.cota_max = 0.35;
        e.cota_min = 0.15;
        let r = calcular(&e, &factores(), &pdef());
        assert_eq!((r.toy_aj, r.tog_aj), (5.0, 7.0));
    }

    #[test]
    fn promocion_con_porcentaje_propio_por_referencia() {
        let mut e = base();
        e.cota_max = 0.5; e.cota_min = 0.3; e.promo = 1;
        let p = Parametros::default();
        assert_eq!(e.mult_max(&p), 1.2);          // sin dato: multiplicador global
        e.aum_cota_max = 1.0; e.aum_cota_min = 0.7;
        assert!((e.mult_max(&p) - 2.0).abs() < 1e-9 && (e.mult_min(&p) - 1.7).abs() < 1e-9);
        assert!((e.cota_max * e.mult_max(&p) - 1.0).abs() < 1e-9); // 50% x 2 = 100% (AZ del Excel)
        assert!((e.az(&p) - 1.0).abs() < 1e-9);
        e.cota_max = 1.2;                                           // 120% x 2 = 240% -> tope 200%
        assert!((e.az(&p) - 2.0).abs() < 1e-9);
        let mut p0 = p.clone(); p0.tope_cota_max_promo = 0.0;        // 0 = sin tope
        assert!((e.az(&p0) - 2.4).abs() < 1e-9);
    }

    #[test]
    fn promocion_usa_cotas_aumentadas_salvo_tc_dm() {
        let mut e = base();
        e.cota_max = 0.35;
        e.cota_min = 0.15;
        e.promo = 1;
        let r = calcular(&e, &factores(), &pdef());
        // AL = ceil(4*0.42+1+2)=ceil(4.68)=5 ; AM = ceil(5+1+4*0.165)=ceil(6.66)=7
        assert_eq!((r.toy_aj, r.tog_aj), (5.0, 7.0));
        let mut e2 = e.clone();
        e2.bodega_id = "TC001".into(); // en TC/DM la promocion no aplica
        let r2 = calcular(&e2, &factores(), &pdef());
        assert_eq!((r2.toy_aj, r2.tog_aj), (5.0, 7.0)); // igual a la ruta sin promo con cotas normales
    }

    #[test]
    fn adu_bajo_sin_promo_no_usa_cotas() {
        // ventas muy bajas: ADU entre 1 y 4 -> ZRB=0 y los topes ajustados son los topes
        let mut e = base();
        e.ventas = vec![1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0];
        e.cota_max = 0.5;
        e.cota_min = 0.5;
        let r = calcular(&e, &factores(), &pdef());
        assert!(r.adu >= 1.0 && r.adu <= 4.0);
        assert_eq!(r.zonas.zrb, 0.0);
        assert_eq!(r.toy_aj, r.zonas.toy);
        assert_eq!(r.tog_aj, r.zonas.tog);
    }

    #[test]
    fn multiplo_de_despacho_y_vectorizacion() {
        let mut e = base();
        e.unidad_despacho = 12.0;
        e.vectorizacion = 6.0;
        let r = calcular(&e, &factores(), &pdef());
        // ZV = max(1, 12, 1) = 12 -> TOG = 3+12 = 15 ; falta 15 -> 24 (2 cajas) + 6 de vectorización
        assert_eq!(r.zonas.zv, 12.0);
        assert_eq!(r.cantidad_sugerida, 24.0 + 6.0);
    }

    #[test]
    fn vectorizacion_es_piso_del_adu_solo_en_promocion() {
        let f = factores();
        let mut e = base();          // ventas 10 por mes -> promedio 10
        e.vectorizacion = 40.0; e.cota_max = 0.5; e.cota_min = 0.3;
        let sin = calcular(&e, &f, &pdef());
        e.promo = 1;
        let con = calcular(&e, &f, &pdef());
        assert!(con.adu >= 40.0, "con promocion el ADU parte de la vectorizacion: {}", con.adu);
        let mut p = pdef(); p.vect_en_adu = false;
        assert_eq!(calcular(&e, &f, &p).adu, sin.adu);        // apagada: igual que sin vectorizacion en el ADU
        e.promo = 0;
        assert_eq!(calcular(&e, &f, &pdef()).adu, sin.adu);   // sin promocion no cambia
        e.promo = 1; e.vectorizacion = 5.0;                   // promedio (10) mayor que la vectorizacion: no cambia
        assert_eq!(calcular(&e, &f, &pdef()).adu, calcular(&e, &f, &p).adu);
    }

    #[test]
    fn exceso_no_sugiere_y_sin_buffer_no_alerta() {
        let mut e = base();
        e.inventario = 500.0;
        let r = calcular(&e, &factores(), &pdef());
        assert_eq!(r.zona, Zona::Exceso);
        assert_eq!(r.cantidad_sugerida, 0.0);

        let mut vacio = base();
        vacio.ventas = vec![0.0; 7];
        let r = calcular(&vacio, &factores(), &pdef());
        assert_eq!(r.zonas.tog, 0.0);
        assert_eq!(r.zona, Zona::NoAplica); // sin buffer y sin stock: no aplica
        assert_eq!(r.cantidad_sugerida, 0.0);
    }

    #[test]
    fn reglas_configurables() {
        let f = factores();
        // base(): TOR 1, TOY 3, TOG 4. Inventario 3 => amarilla (NFP <= TOY)
        let mut e = base(); e.inventario = 3.0;
        let p = pdef();
        assert_eq!(calcular(&e, &f, &p).cantidad_sugerida, 1.0); // TOG 4 - 3
        let mut p2 = pdef(); p2.regla_disparo = 2; // solo si roja
        assert_eq!(calcular(&e, &f, &p2).cantidad_sugerida, 0.0);
        let mut p3 = pdef(); p3.regla_objetivo = 2; // hasta TOY: falta 0
        assert_eq!(calcular(&e, &f, &p3).cantidad_sugerida, 0.0);
        // 3 = TOY aj + mitad de la zona verde: TOY 3, TOG 4 -> objetivo ceil(3.5) = 4 ; con inventario 3 pide 1
        let mut p4 = pdef(); p4.regla_objetivo = 3;
        let r4 = calcular(&e, &f, &p4);
        assert_eq!((r4.cantidad_sugerida, r4.objetivo_usado), (1.0, 3));
        // la regla propia del item gana sobre la global (global 1 = TOG, item 2 = TOY -> no pide)
        let mut e5 = e.clone(); e5.regla_objetivo = 2;
        let r5 = calcular(&e5, &f, &pdef());
        assert_eq!((r5.cantidad_sugerida, r5.objetivo_usado), (0.0, 2));
        // transito: con inventario 0 y transito 4 => NFP 4 (verde), sin contar transito => pide 4
        let mut e2 = base(); e2.inventario = 0.0; e2.en_transito = 4.0;
        assert_eq!(calcular(&e2, &f, &p).cantidad_sugerida, 0.0);
        let mut p4 = pdef(); p4.incluir_transito = false;
        assert_eq!(calcular(&e2, &f, &p4).cantidad_sugerida, 4.0);
        // vectorizacion y minimo
        let mut e3 = base(); e3.vectorizacion = 5.0;
        let mut p5 = pdef(); p5.sumar_vectorizacion = false;
        assert_eq!(calcular(&e3, &f, &p5).cantidad_sugerida, 4.0);
        let mut p6 = pdef(); p6.cantidad_minima = 10.0;
        assert_eq!(calcular(&base(), &f, &p6).cantidad_sugerida, 0.0);
        // redondeo a multiplo de 10: falta 4 => arriba 10, cercano 0, abajo 0
        assert_eq!(a_multiplo(4.0, 10.0, 1), 10.0);
        assert_eq!(a_multiplo(4.0, 10.0, 2), 0.0);
        assert_eq!(a_multiplo(6.0, 10.0, 2), 10.0);
        assert_eq!(a_multiplo(14.0, 10.0, 3), 10.0);
    }

    #[test]
    fn ventana_configurable() {
        let f = factores();
        let mut e = base();
        // 12 meses: los 5 mas viejos en 100, los 7 ultimos en 10
        e.ventas = [vec![100.0; 5], vec![10.0; 7]].concat();
        // por defecto solo cuenta la ventana de 7 meses (igual al caso base)
        assert_eq!(calcular(&e, &f, &pdef()).adu, 13.0);
        // ventana de 12 meses: el ADU de referencia (BK) sube
        assert!(adu_referencia(&e.ventas) > adu_referencia(&e.ventas[5..]));
        // ADU con 1 mes + forecast en vez de 4: cambia el resultado
        e.ventas[11] = 40.0;
        let a4 = calcular(&e, &f, &pdef()).adu;
        let mut p = pdef(); p.meses_adu = 1;
        assert_ne!(calcular(&e, &f, &p).adu, a4);
        // parametros absurdos se acotan (no revientan)
        let mut p = pdef(); p.meses_historia = 99; p.meses_adu = 0;
        let _ = calcular(&e, &f, &p);
    }

    #[test]
    fn lote_paralelo() {
        let items = vec![base(); 50_000];
        assert_eq!(calcular_lote(&items, &factores(), &pdef()).len(), 50_000);
    }

    #[test]
    fn forecast_calculado_como_el_excel_de_ejemplo() {
        // Fila 4 del Excel de ejemplo (GN410 / 199850): 9 meses G..O, LT 3, frecuencia 2, cotas 0.5 / 0.3, sin promocion.
        // BI=18.89, BM=0.186, BK=23 -> zonas con ADU 23: ZA=3, ZRB=2, TOY=5, ZV=2, TOG=7 -> BW=5, BX=7 -> BZ=ROUND(2/3+5)=6
        // CA=6/23*30=7.8 (<30) -> CB = 23 -> Forecast = 23; ADU = ROUNDUP(avg(16,16,19,18,23) * (1+IV)) = 22; TOY aj 9, TOG aj 14.
        let mut p = Parametros::default(); p.meses_historia = 9; p.meses_adu = 4;
        let mut e = base(); e.bodega_id = "GN410".into(); e.producto_id = "199850".into();
        e.ventas = vec![24.0, 14.0, 24.0, 21.0, 18.0, 16.0, 16.0, 19.0, 18.0];
        e.cota_max = 0.5; e.cota_min = 0.3; e.pronostico = 999.0; // el maestro NO cuenta
        let r = calcular(&e, &factores(), &p);
        assert_eq!(r.forecast, 23.0);
        assert_eq!(r.adu, 22.0);
        assert_eq!((r.toy_aj, r.tog_aj), (9.0, 14.0));
        // con `pron_calculado = 0` vuelve a mandar el maestro (CA=999/23*30 > 60 -> 999/CA*60 = 46)
        p.pron_calculado = false;
        assert_eq!(calcular(&e, &factores(), &p).forecast, 46.0);
        // 5 meses con venta pero el maestro en 0: el forecast calculado igual existe (antes salia 0)
        let mut e0 = base(); e0.pronostico = 0.0; p.pron_calculado = true;
        assert!(calcular(&e0, &factores(), &p).forecast > 0.0);
    }

    #[test]
    fn espejo_por_tienda() {
        let p = pdef(); // regla global: pron_meses_minimos = 3 (pronostico mientras haya menos de 3 meses de venta)
        // 3 meses de venta (10 u/mes) y pronostico 100: con la regla global el caso nuevo ya termino y manda el historial
        let mut e = base(); e.ventas = vec![0.0, 0.0, 0.0, 0.0, 10.0, 10.0, 10.0]; e.pronostico = 100.0;
        assert_ne!(calcular(&e, &factores(), &p).forecast, 100.0);
        // apertura con 3 meses con pronostico: el tercer mes de venta todavia usa el pronostico
        e.meses_espejo = 3.0;
        assert_eq!(calcular(&e, &factores(), &p).forecast, 100.0);
        // 5 meses con pronostico: sigue
        e.meses_espejo = 5.0;
        assert_eq!(calcular(&e, &factores(), &p).forecast, 100.0);
        // 2 meses con pronostico: en el tercer mes de venta ya manda el historial
        e.meses_espejo = 2.0;
        assert_ne!(calcular(&e, &factores(), &p).forecast, 100.0);
        // 2 meses de venta: la regla global (3) la tiene en espejo; con 2 meses con pronostico todavia; con 1 ya no; 0 = nunca
        let mut e = base(); e.ventas = vec![0.0, 0.0, 0.0, 0.0, 0.0, 10.0, 10.0]; e.pronostico = 100.0;
        assert_eq!(calcular(&e, &factores(), &p).forecast, 100.0);
        e.meses_espejo = 2.0;
        assert_eq!(calcular(&e, &factores(), &p).forecast, 100.0);
        e.meses_espejo = 1.0;
        assert_ne!(calcular(&e, &factores(), &p).forecast, 100.0);
        e.meses_espejo = 0.0;
        assert_ne!(calcular(&e, &factores(), &p).forecast, 100.0);
        // sin pronostico cargado el espejo no cambia nada
        e.meses_espejo = 6.0; e.pronostico = 0.0;
        assert_ne!(calcular(&e, &factores(), &p).forecast, 100.0);
    }

    #[test]
    fn pedir_en_verde_por_item() {
        // verde: inventario entre TOY aj y TOG aj. Con la regla global (1) no pide; con regla_disparo = 3 repone hasta el TOG
        let f = factores();
        let mut e = base();
        e.ventas = vec![300.0; 7];
        e.lead_time = 8.0;
        e.frecuencia = 15.0;
        let sin = calcular(&e, &f, &pdef());
        let (toy, tog) = (sin.toy_aj, sin.tog_aj);
        assert!(tog > toy);
        e.inventario = toy + 1.0;
        let r0 = calcular(&e, &f, &pdef());
        assert_eq!(r0.zona, Zona::Verde);
        assert_eq!(r0.cantidad_sugerida, 0.0);
        e.regla_disparo = 3;
        let r3 = calcular(&e, &f, &pdef());
        assert_eq!(r3.cantidad_sugerida, tog - (toy + 1.0));
    }

    #[test]
    fn colchon_sube_la_zona_roja() {
        let f = factores();
        let mut e = base();
        e.ventas = vec![300.0; 7];
        e.lead_time = 8.0;
        e.frecuencia = 15.0;
        let r1 = calcular(&e, &f, &pdef());
        e.factor_tor = 2.0;
        let r2 = calcular(&e, &f, &pdef());
        assert_eq!(r2.zonas.tor, r1.zonas.zrb * 2.0 + r1.zonas.zrs * 2.0);
        assert!(r2.zonas.toy > r1.zonas.toy && r2.zonas.tog > r1.zonas.tog);
        assert_eq!(r2.zonas.za, r1.zonas.za);
        // factor 1 (o menor) no cambia nada
        e.factor_tor = 0.5;
        assert_eq!(calcular(&e, &f, &pdef()).zonas.tor, r1.zonas.tor);
    }
}
