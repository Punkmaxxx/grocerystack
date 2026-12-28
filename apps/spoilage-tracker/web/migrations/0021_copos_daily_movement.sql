-- CoPOS daily movement / spoilage feed (Option 3.21 reports).
CREATE TABLE IF NOT EXISTS copos_daily_movement_reports (
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  metadata_json TEXT NOT NULL DEFAULT '{}',
  totals_json TEXT NOT NULL DEFAULT '{}',
  source_file TEXT NOT NULL DEFAULT '',
  imported_at TEXT NOT NULL DEFAULT '',
  imported_by TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (period_start, period_end)
);

CREATE TABLE IF NOT EXISTS copos_daily_movements (
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  canonical_key TEXT NOT NULL DEFAULT '',
  item_code TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  brand TEXT NOT NULL DEFAULT '',
  pack_size TEXT NOT NULL DEFAULT '',
  vendor_code TEXT NOT NULL DEFAULT '',
  vendor_sku TEXT NOT NULL DEFAULT '',
  category_code TEXT NOT NULL DEFAULT '',
  department TEXT NOT NULL DEFAULT '',
  item_location TEXT NOT NULL DEFAULT '',
  current_unit_srp REAL,
  current_unit_cost REAL,
  qty_sold REAL NOT NULL DEFAULT 0,
  qty_sold_on_sale REAL NOT NULL DEFAULT 0,
  total_srp REAL,
  total_cogs REAL,
  gross_profit REAL,
  qty_low REAL,
  qty_spoiled REAL NOT NULL DEFAULT 0,
  qty_case REAL,
  raw_json TEXT NOT NULL DEFAULT '{}',
  source_file TEXT NOT NULL DEFAULT '',
  imported_at TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (period_start, period_end, item_code)
);
CREATE INDEX IF NOT EXISTS idx_copos_daily_movements_period
  ON copos_daily_movements(period_end, period_start);

CREATE TABLE IF NOT EXISTS copos_daily_movement_applied (
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  db_slug TEXT NOT NULL,
  upc TEXT NOT NULL,
  qty_sold_applied REAL NOT NULL DEFAULT 0,
  qty_spoiled_applied REAL NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL DEFAULT '',
  updated_by TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (period_start, period_end, db_slug, upc)
);
