-- Unified Operations Ledger: one chronological, idempotent cross-system event log
-- fed by activity_log, structured bridge/workflow tables, and explicit API records.
CREATE TABLE IF NOT EXISTS ops_ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_key TEXT NOT NULL UNIQUE,
  occurred_at TEXT NOT NULL,
  ingested_at TEXT NOT NULL,
  store_day TEXT NOT NULL DEFAULT '',
  source_system TEXT NOT NULL DEFAULT '',
  source_app TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT 'other',
  action TEXT NOT NULL DEFAULT '',
  outcome TEXT NOT NULL DEFAULT 'ok',
  actor TEXT NOT NULL DEFAULT '',
  actor_role TEXT NOT NULL DEFAULT '',
  actor_id INTEGER NOT NULL DEFAULT 0,
  db_slug TEXT NOT NULL DEFAULT '',
  entity_type TEXT NOT NULL DEFAULT '',
  entity_key TEXT NOT NULL DEFAULT '',
  reference TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '',
  qty_delta REAL,
  amount_delta REAL,
  before_json TEXT NOT NULL DEFAULT '',
  after_json TEXT NOT NULL DEFAULT '',
  correlation_id TEXT NOT NULL DEFAULT '',
  source_ref TEXT NOT NULL DEFAULT '',
  source_table TEXT NOT NULL DEFAULT '',
  source_row_id TEXT NOT NULL DEFAULT '',
  device TEXT NOT NULL DEFAULT '',
  metadata_json TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ops_ledger_occurred ON ops_ledger(occurred_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_ops_ledger_day ON ops_ledger(store_day, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_ops_ledger_category ON ops_ledger(category, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_ops_ledger_source ON ops_ledger(source_system, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_ops_ledger_aisle ON ops_ledger(db_slug, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_ops_ledger_entity ON ops_ledger(entity_key, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_ops_ledger_reference ON ops_ledger(reference);
