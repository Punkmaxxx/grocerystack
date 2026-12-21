-- Product fields: SRP + Cost, Vendor, Shelf/Back stock, and removal of
-- online price/model/color/currency/serving-size fields.
--
-- Existing rows:
--   * manufacturer -> vendor (existing vendor data preserved)
--   * srp <- old highest_price (fallback lowest_price) when available
--   * shelf_stock <- existing quantity_on_hand, back_stock <- 0 so the split
--     invariant (shelf + back == quantity_on_hand) holds after migration.
--
-- The reference_products view only selects upc/title/brand/category/size/
-- source/sort_order, so it is recreated after the column changes.

DROP VIEW IF EXISTS reference_products;

ALTER TABLE inventory_products RENAME COLUMN manufacturer TO vendor;

ALTER TABLE inventory_products ADD COLUMN srp REAL;
ALTER TABLE inventory_products ADD COLUMN cost REAL;
ALTER TABLE inventory_products ADD COLUMN shelf_stock INTEGER NOT NULL DEFAULT 0;
ALTER TABLE inventory_products ADD COLUMN back_stock INTEGER NOT NULL DEFAULT 0;

UPDATE inventory_products
   SET srp = COALESCE(highest_price, lowest_price),
       shelf_stock = COALESCE(quantity_on_hand, 0),
       back_stock = 0;

ALTER TABLE inventory_products DROP COLUMN color;
ALTER TABLE inventory_products DROP COLUMN currency;
ALTER TABLE inventory_products DROP COLUMN model;
ALTER TABLE inventory_products DROP COLUMN highest_price;
ALTER TABLE inventory_products DROP COLUMN lowest_price;
ALTER TABLE inventory_products DROP COLUMN serving_size;

CREATE VIEW reference_products AS
SELECT upc, title, brand, category, size, source, sort_order
FROM (
    SELECT p.upc, p.title, p.brand, p.category, p.size,
           d.label AS source, d.sort_order AS sort_order,
           ROW_NUMBER() OVER (PARTITION BY p.upc ORDER BY d.sort_order, d.slug, p.upc) AS rn
    FROM inventory_products p
    JOIN inventory_databases d ON d.slug = p.db_slug
    WHERE p.deleted = 0 AND d.deleted = 0
) WHERE rn = 1;
