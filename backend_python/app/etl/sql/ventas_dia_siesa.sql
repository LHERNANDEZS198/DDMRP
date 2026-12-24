-- Ventas de tiendas AGREGADAS POR DIA Y BODEGA (sin item), directo de Siesa. Se ejecuta una vez por empresa (cada BD de Siesa).
-- Parametros: :cia (SIESA_CIA), :desde (primer dia de la ventana diaria), :bodegas (bodegas de la empresa), :facturas (bodegas que venden por factura).
-- Devuelve: dia (YYYYMMDD), bodega, cantidad (neta: las devoluciones restan) y valor (venta neta SIN IVA = bruto - descuento de linea - descuento global).
-- Es la MISMA logica y los MISMOS filtros que ventas_siesa.sql (tipos de documento, estado, items del maestro y activos), solo que por dia y sin el item:
-- asi el total del mes cuadra con la venta mensual. Alimenta las graficas dia por dia del reporte «Por tienda». No trae margen: no hay costo por dia.
SELECT dia, bodega, CONVERT(float, SUM(cantidad)) AS cantidad, CONVERT(float, SUM(valor)) AS valor
FROM (
  SELECT CONVERT(char(8), F1.f9820_id_fecha_docto, 112) AS dia, RTRIM(B.f150_id) AS bodega,
         CASE WHEN F2.f9830_ind_naturaleza = 1 THEN -F2.f9830_cant_1 ELSE F2.f9830_cant_1 END AS cantidad,
         CASE WHEN F2.f9830_ind_naturaleza = 1 THEN -1 ELSE 1 END * (F2.f9830_vlr_bruto - F2.f9830_vlr_dscto_linea - F2.f9830_vlr_dscto_global) AS valor
  FROM dbo.t9820_pdv_d_doctos F1
  JOIN dbo.t9830_pdv_d_movto_venta F2 ON F1.f9820_guid = F2.f9830_guid_docto
  JOIN dbo.t121_mc_items_extensiones ext ON ext.f121_rowid = F2.f9830_rowid_item_ext
  JOIN dbo.t120_mc_items i ON i.f120_rowid = ext.f121_rowid_item
  JOIN dbo.t150_mc_bodegas B ON B.f150_rowid = F2.f9830_rowid_bodega
  WHERE F1.f9820_id_tipo_docto IN ('PFA', 'PFM', 'PNA', 'FEP', 'NCP', 'FMC', 'PFE', 'EFB', 'NC2', 'FM2')
    AND F1.f9820_ind_estado = 1 AND F1.f9820_id_fecha_docto >= :desde
    AND i.f120_id_cia = :cia AND B.f150_id_cia = :cia AND B.f150_id IN :bodegas /*ACTIVO:ext,i*/
  UNION ALL
  SELECT CONVERT(char(8), F1.f9920_id_fecha_docto, 112), RTRIM(B.f150_id),
         CASE WHEN F2.f9930_ind_naturaleza = 1 THEN -F2.f9930_cant_1 ELSE F2.f9930_cant_1 END,
         CASE WHEN F2.f9930_ind_naturaleza = 1 THEN -1 ELSE 1 END * (F2.f9930_vlr_bruto - F2.f9930_vlr_dscto_linea - F2.f9930_vlr_dscto_global)
  FROM dbo.t9920_pdv_a_doctos F1
  JOIN dbo.t9930_pdv_a_movto_venta F2 ON F1.f9920_guid = F2.f9930_guid_docto
  JOIN dbo.t121_mc_items_extensiones ext ON ext.f121_rowid = F2.f9930_rowid_item_ext
  JOIN dbo.t120_mc_items i ON i.f120_rowid = ext.f121_rowid_item
  JOIN dbo.t150_mc_bodegas B ON B.f150_rowid = F2.f9930_rowid_bodega
  WHERE F1.f9920_id_tipo_docto IN ('PFA', 'PFM', 'PNA', 'FEP', 'NCP', 'FMC', 'PFE', 'EFB', 'NC2', 'FM2')
    AND F1.f9920_ind_estado = 1 AND F1.f9920_id_fecha_docto >= :desde
    AND i.f120_id_cia = :cia AND B.f150_id_cia = :cia AND B.f150_id IN :bodegas /*ACTIVO:ext,i*/
  UNION ALL
  SELECT CONVERT(char(8), enc.f350_fecha, 112), RTRIM(bod.f150_id),
         CASE WHEN det.f470_ind_naturaleza = 1 THEN -det.f470_cant_1 ELSE det.f470_cant_1 END,
         CASE WHEN det.f470_ind_naturaleza = 1 THEN -1 ELSE 1 END * (det.f470_vlr_bruto - det.f470_vlr_dscto_linea - det.f470_vlr_dscto_global)
  FROM dbo.t350_co_docto_contable enc
  JOIN dbo.t470_cm_movto_invent det ON enc.f350_rowid = det.f470_rowid_docto_fact
  JOIN dbo.t150_mc_bodegas bod ON bod.f150_rowid = det.f470_rowid_bodega
  JOIN dbo.t121_mc_items_extensiones ext ON ext.f121_rowid = det.f470_rowid_item_ext
  JOIN dbo.t120_mc_items ite ON ite.f120_rowid = ext.f121_rowid_item
  WHERE enc.f350_id_cia = :cia AND enc.f350_ind_estado = 1 AND det.f470_id_cia = :cia AND bod.f150_id_cia = :cia
    AND enc.f350_id_tipo_docto IN ('CFV', 'FED', 'FEM', 'NED', 'NCM', 'NCB', 'WEB', 'NYR', 'YR1', 'OVI', 'ARK', 'FML', 'ML', 'FAL')
    AND bod.f150_id IN :facturas
    AND bod.f150_id IN :bodegas AND ite.f120_id_cia = :cia AND enc.f350_fecha >= :desde /*ACTIVO:ext,ite*/
) v
GROUP BY dia, bodega
