-- Per-field edit metadata for conflict notices + device labels in activity log
ALTER TABLE inventory_products ADD COLUMN field_updates TEXT NOT NULL DEFAULT '{}';
ALTER TABLE expirations ADD COLUMN field_updates TEXT NOT NULL DEFAULT '{}';
ALTER TABLE activity_log ADD COLUMN device TEXT NOT NULL DEFAULT '';
