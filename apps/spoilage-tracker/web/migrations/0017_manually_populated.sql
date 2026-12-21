-- Manually populated override: lets an item-edit checkbox hide the automatic
-- Found / Not found lookup highlight in the main inventory table without
-- discarding the underlying lookup_status. 0 = automatic, 1 = manually populated.
ALTER TABLE inventory_products ADD COLUMN manually_populated INTEGER NOT NULL DEFAULT 0;
