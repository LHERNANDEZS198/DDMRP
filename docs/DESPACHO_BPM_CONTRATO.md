# Contrato DDMRP ↔ BPM: despachos a Siesa (requisición inter-bodega)

Mismo patrón de la OC (`OC_BPM_CONTRATO.md`), **proceso aparte**: `despacho_siesa_process`.

## Flujo
1. Matriz de despacho → **Enviar a Siesa (BPM)** (`POST /despacho/siesa/enviar`). DDMRP agrupa las sugerencias APROBADAS (1 envío por DIA, o 1 por tienda según la regla `despacho_archivos`), las pasa a ENVIADAS y arma el plano (registros 0440 v2 / 0441 v3 del layout `Imp-UnoEE-Docto Requisiciones.xls`).
2. DDMRP → BPM: `POST {bpm}/api/internal/despacho` (cabecera `X-OC-Secret`), cuerpo `{id_externo, empresa, referencia, plano, docs_esperados, tiendas, lineas, unidades, valor, dia, nota, creado_por, email_creador, requiere_revision}`. Responde 202. Idempotente por `referencia`.
3. BPM: si `requiere_revision` (regla `despacho_requiere_aprobacion`, APAGADA por defecto) pasa por la tarea `revisarDespacho` (grupo `despacho_aprobadores`). Luego tarea genérica «Enviar XML a WS Siesa» (`enviarXmlSiesa`) con el verificador `requisicion_referencia`.
4. BPM → DDMRP (callbacks): `POST /api/bpm/despacho/{id}/estado` (`en_revision|aprobada|rechazada|creada|error|incierta`, `consecutivo`, `mensaje`), `POST /api/bpm/despacho/{id}/plano/vigente` (devuelve el plano con la fecha de hoy), `GET /api/bpm/despacho/{id}`.
5. Correo: **solo** si falla el envío a Siesa (`emailFalla`, a `emailCreador` + lista de Admin → Servicios sistema).

## Referencia / anti-duplicado
`f440_referencia` = prefijo (editable en Reglas, por defecto `DDMRPD`; las OC de compras usan `DDMRP` + 5 dígitos en otra tabla) + id del envío a 6 dígitos (ej. `DDMRPD000012`); también va en las notas como `[DDMRPD000012]`. Antes de enviar, el BPM consulta `t440_docto_req_int` por esa referencia: si ya hay documentos no reenvía; si hay menos de `docsEsperados` marca error (no duplica).
Pendiente de confirmar: nombre real de la columna (ver `docs/sql/verificar_rit_referencia.sql`; configurable con `params.ref_columna` o `RIT_REF_COL`).

## Reintento
Si el envío falla el proceso termina en error; se reintenta desde el modal «Despachos enviados a Siesa» (re-entrega la misma referencia).

## Puesta en marcha
- BPM: rebuild de `node`; desplegar `processes/despacho_siesa_process.bpmn20.xml` (Admin → Procesos); correr `scripts/despacho_siesa_forms.sql`; crear el grupo `despacho_aprobadores`; en Admin → Servicios sistema completar el WS de Siesa de `enviarXmlSiesa` y destinatarios de `emailFalla`.
- DDMRP: rebuild backend + frontend; en Reglas poner «Destino del despacho» = BPM; revisar «Datos del documento» (solicitante S810).
