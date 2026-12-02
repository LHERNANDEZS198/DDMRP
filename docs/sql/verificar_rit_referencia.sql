-- Correr en Siesa (SQL Server, base UnoEE de la empresa). Confirma en que columna de t440_docto_req_int queda la referencia del documento.
-- El BPM la busca en f440_referencia (configurable: params.ref_columna de la tarea o variable RIT_REF_COL).
SELECT TOP 5 * FROM t440_docto_req_int WHERE f440_id_tipo_docto = 'RIT' ORDER BY f440_rowid DESC;
SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('t440_docto_req_int') AND name LIKE '%refer%';
