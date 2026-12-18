-- Verificacion de la lectura de CTB (traslados entre bodegas) hacia los canales virtuales. Se corre en la BASE DE SIESA (SSMS), no en Postgres.
-- Ajusta @desde y la lista de destinos. Comparalo con Siesa > Movimientos de inventario (bodega destino, tipo CTB, mismas fechas).

-- 0) Si la consulta ctb_siesa.sql falla por un nombre de columna, esto muestra como se llaman en TU Siesa:
SELECT TABLE_NAME, COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_NAME IN ('t470_cm_movto_invent', 't350_co_docto_contable') AND (COLUMN_NAME LIKE '%bodega%' OR COLUMN_NAME LIKE '%docto%' OR COLUMN_NAME LIKE '%naturaleza%')
ORDER BY TABLE_NAME, COLUMN_NAME;

DECLARE @desde date = '2026-01-30';
DECLARE @cia smallint = 1;

-- 1) Unidades que ENTRARON por CTB a cada destino en el periodo (debe coincidir con «Entradas (inv.)» de la pantalla de Movimientos, filtrando bodega y tipo CTB)
SELECT RTRIM(bod.f150_id) AS destino, SUM(det.f470_cant_1) AS unidades_entrada, COUNT(DISTINCT enc.f350_rowid) AS documentos
FROM dbo.t350_co_docto_contable enc
JOIN dbo.t470_cm_movto_invent det ON det.f470_rowid_docto = enc.f350_rowid AND det.f470_id_cia = @cia
JOIN dbo.t150_mc_bodegas bod ON bod.f150_rowid = det.f470_rowid_bodega
WHERE enc.f350_id_cia = @cia AND enc.f350_id_tipo_docto = 'CTB' AND enc.f350_ind_estado = 1 AND enc.f350_fecha >= @desde
  AND det.f470_ind_naturaleza = 1 AND bod.f150_id IN ('SVS01', 'SVW01', 'SVM01', 'SVD01')
GROUP BY bod.f150_id;

-- 2) Parejas que la consulta NO puede emparejar: un item de un documento que sale de varias bodegas o entra a varias (deberia dar 0 o muy pocas)
SELECT COUNT(*) AS parejas_ambiguas FROM (
  SELECT det.f470_rowid_docto, det.f470_rowid_item_ext
  FROM dbo.t470_cm_movto_invent det JOIN dbo.t350_co_docto_contable enc ON enc.f350_rowid = det.f470_rowid_docto
  WHERE enc.f350_id_cia = @cia AND enc.f350_id_tipo_docto = 'CTB' AND enc.f350_ind_estado = 1 AND enc.f350_fecha >= @desde AND det.f470_id_cia = @cia
  GROUP BY det.f470_rowid_docto, det.f470_rowid_item_ext
  HAVING COUNT(DISTINCT CASE WHEN det.f470_ind_naturaleza = 2 THEN det.f470_rowid_bodega END) > 1
      OR COUNT(DISTINCT CASE WHEN det.f470_ind_naturaleza = 1 THEN det.f470_rowid_bodega END) > 1) x;
