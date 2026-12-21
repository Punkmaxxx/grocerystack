-- Discontinued / no longer available products are kept in the catalog rather
-- than deleted, so they can still be found and restored if another vendor is
-- found. 0 = active, 1 = discontinued.
ALTER TABLE inventory_products ADD COLUMN discontinued INTEGER NOT NULL DEFAULT 0;
