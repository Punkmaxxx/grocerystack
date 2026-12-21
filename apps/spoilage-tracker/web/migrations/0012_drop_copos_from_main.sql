-- 0012: CoPOS simulator/bridge tables now live in the dedicated `copos-tracker-db`
-- D1 database (binding COPOS_DB). Drop the legacy empty/copied copies from the
-- inventory+spoilage database only after verifying the dedicated DB copy.
DROP TABLE IF EXISTS copos_sales_lines;
DROP TABLE IF EXISTS copos_sales_headers;
DROP TABLE IF EXISTS copos_counts;
DROP TABLE IF EXISTS copos_locations;
DROP TABLE IF EXISTS copos_categories;
DROP TABLE IF EXISTS copos_items;
DROP TABLE IF EXISTS copos_meta;
