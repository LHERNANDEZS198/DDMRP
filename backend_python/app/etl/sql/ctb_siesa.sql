-- Traslados entre bodegas (CTB) de las tiendas hacia las bodegas de los canales virtuales (maestro «CTB que cuentan como venta»), agregados por mes.
-- Se ejecuta una vez por empresa. Parametros: :cia, :desde (primer dia del primer mes de la ventana), :bodegas (tiendas de la empresa que se leen),
--   :destinos (bodegas destino del maestro ctb_destino), :todas (tiendas + destinos).
--   Un destino puede ser tambien una bodega que se lee como tienda (p.ej. SVS01 vende por factura): por eso la direccion se decide por :destinos primero.
--   Los traslados entre dos destinos no cuentan.
-- Devuelve: mes (YYYYMM), bodega (la TIENDA de origen: es a la que se le cuenta la venta), referencia, destino y cantidad.
--   * tienda -> destino: suma (salio de la tienda hacia un canal virtual: el modelo la repone como si la hubiera vendido)
--   * destino -> tienda: resta (devolucion del canal a la tienda; asi el neto es lo que de verdad se quedo en el canal)
-- Un CTB mueve cada item en dos lineas de t470: la SALIDA (naturaleza 2) en la bodega de origen y la ENTRADA (naturaleza 1) en la de destino.
-- Se emparejan por documento + item. Si un mismo item de un mismo documento sale de varias bodegas o entra a varias, no se puede saber quien le dio a quien
-- y esa pareja se deja por fuera (docs/sql/verificar_ctb.sql muestra cuantas hay). Misma unidad que las ventas (f470_cant_1).
-- El valor NO se trae: estas unidades solo cuentan para la demanda del modelo y no tocan la venta en pesos, el margen ni la clasificacion ABC.
-- Los comentarios de esta consulta van en lineas completas: el ETL quita las lineas que empiezan por dos guiones.
WITH mov AS (
  SELECT enc.f350_rowid AS docto, enc.f350_fecha AS fecha, det.f470_rowid_item_ext AS item_ext, RTRIM(ite.f120_referencia) AS referencia,
         RTRIM(bod.f150_id) AS bodega, det.f470_ind_naturaleza AS nat, SUM(det.f470_cant_1) AS cant
  FROM dbo.t350_co_docto_contable enc
  JOIN dbo.t470_cm_movto_invent det ON det.f470_rowid_docto = enc.f350_rowid AND det.f470_id_cia = :cia
  JOIN dbo.t150_mc_bodegas bod ON bod.f150_rowid = det.f470_rowid_bodega
  JOIN dbo.t121_mc_items_extensiones ext ON ext.f121_rowid = det.f470_rowid_item_ext
  JOIN dbo.t120_mc_items ite ON ite.f120_rowid = ext.f121_rowid_item
  WHERE enc.f350_id_cia = :cia AND enc.f350_id_tipo_docto = 'CTB' AND enc.f350_ind_estado = 1 AND enc.f350_fecha >= :desde
    AND bod.f150_id_cia = :cia AND ite.f120_id_cia = :cia AND bod.f150_id IN :todas /*ACTIVO:ext,ite*/
    AND EXISTS (SELECT 1 FROM dbo.t470_cm_movto_invent d2 JOIN dbo.t150_mc_bodegas b2 ON b2.f150_rowid = d2.f470_rowid_bodega
                WHERE d2.f470_rowid_docto = enc.f350_rowid AND d2.f470_id_cia = :cia AND b2.f150_id_cia = :cia AND b2.f150_id IN :destinos)
  GROUP BY enc.f350_rowid, enc.f350_fecha, det.f470_rowid_item_ext, ite.f120_referencia, bod.f150_id, det.f470_ind_naturaleza
)
SELECT CONVERT(char(6), s.fecha, 112) AS mes,
       CASE WHEN s.bodega IN :destinos THEN e.bodega ELSE s.bodega END AS bodega,
       s.referencia,
       CASE WHEN s.bodega IN :destinos THEN s.bodega ELSE e.bodega END AS destino,
       CONVERT(float, CASE WHEN s.bodega IN :destinos THEN -s.cant ELSE s.cant END) AS cantidad
FROM mov s
JOIN mov e ON e.docto = s.docto AND e.item_ext = s.item_ext AND e.nat = 1
WHERE s.nat = 2
  AND ((s.bodega IN :bodegas AND s.bodega NOT IN :destinos AND e.bodega IN :destinos)
    OR (s.bodega IN :destinos AND e.bodega IN :bodegas AND e.bodega NOT IN :destinos))
  AND (SELECT COUNT(*) FROM mov x WHERE x.docto = s.docto AND x.item_ext = s.item_ext AND x.nat = 2) = 1
  AND (SELECT COUNT(*) FROM mov x WHERE x.docto = s.docto AND x.item_ext = s.item_ext AND x.nat = 1) = 1
