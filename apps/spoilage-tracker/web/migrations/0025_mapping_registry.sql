-- Shared mapping registry: category mapping, aisle/location map, PLU alias
-- registry and field provenance. Replaces browser-local mapping as source of truth.
CREATE TABLE IF NOT EXISTS mapping_registry_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT '',
  updated_by TEXT NOT NULL DEFAULT '',
  rev INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS mapping_registry_categories (
  name TEXT PRIMARY KEY,
  code TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  department TEXT NOT NULL DEFAULT '1',
  food TEXT NOT NULL DEFAULT 'Y',
  random_weight TEXT NOT NULL DEFAULT 'N',
  margin REAL NOT NULL DEFAULT 33.0,
  active INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL DEFAULT '',
  updated_by TEXT NOT NULL DEFAULT '',
  rev INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS mapping_registry_locations (
  db_slug TEXT PRIMARY KEY,
  db_label TEXT NOT NULL DEFAULT '',
  copos_department TEXT NOT NULL DEFAULT '1',
  copos_location TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT NOT NULL DEFAULT '',
  updated_by TEXT NOT NULL DEFAULT '',
  rev INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS mapping_registry_aliases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  canonical_key TEXT NOT NULL,
  alias_code TEXT NOT NULL,
  alias_kind TEXT NOT NULL DEFAULT 'plu',
  label TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT '',
  updated_by TEXT NOT NULL DEFAULT '',
  rev INTEGER NOT NULL DEFAULT 1,
  UNIQUE (canonical_key, alias_code)
);
CREATE INDEX IF NOT EXISTS idx_mapping_registry_aliases_key
  ON mapping_registry_aliases (canonical_key, active);
CREATE INDEX IF NOT EXISTS idx_mapping_registry_aliases_alias
  ON mapping_registry_aliases (alias_code, active);

CREATE TABLE IF NOT EXISTS mapping_registry_provenance (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_type TEXT NOT NULL,
  entity_key TEXT NOT NULL,
  field_name TEXT NOT NULL,
  value TEXT NOT NULL DEFAULT '',
  source_system TEXT NOT NULL,
  source_ref TEXT NOT NULL DEFAULT '',
  confidence REAL NOT NULL DEFAULT 1.0,
  seen_at TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT '',
  updated_by TEXT NOT NULL DEFAULT '',
  UNIQUE (entity_type, entity_key, field_name, source_system, source_ref)
);
CREATE INDEX IF NOT EXISTS idx_mapping_registry_provenance_entity
  ON mapping_registry_provenance (entity_type, entity_key);

INSERT OR IGNORE INTO mapping_registry_settings(key, value) VALUES
  ('default_department', '1'),
  ('default_vendor', 'UNFI'),
  ('default_margin', '33'),
  ('default_food', 'Y'),
  ('default_ebt', 'Y'),
  ('default_discountable', 'Y'),
  ('default_taxable', 'N'),
  ('default_shelf_tags', 'Y'),
  ('default_expiry_days', ''),
  ('default_units', 'EA'),
  ('target_label', 'copos-import'),
  ('random_weight_categories', '["Produce","Bulk","Meat & Seafood","Deli","Bakery"]');
