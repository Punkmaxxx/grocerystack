-- Scenario Lab: saved what-if scenario runs (shared, read-only projections;
-- saving never changes inventory, CoPOS prices or any live data).
CREATE TABLE IF NOT EXISTS scenario_lab_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  horizon_days INTEGER NOT NULL DEFAULT 14,
  demand_change_pct REAL NOT NULL DEFAULT 0,
  price_change_pct REAL NOT NULL DEFAULT 0,
  cost_change_pct REAL NOT NULL DEFAULT 0,
  shrink_change_pct REAL NOT NULL DEFAULT 0,
  category TEXT NOT NULL DEFAULT '',
  db_slugs_json TEXT NOT NULL DEFAULT '[]',
  params_json TEXT NOT NULL DEFAULT '{}',
  result_json TEXT NOT NULL DEFAULT '{}',
  created_by_id INTEGER NOT NULL DEFAULT 0,
  created_by_username TEXT NOT NULL DEFAULT '',
  created_by_name TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT '',
  rev INTEGER NOT NULL DEFAULT 1,
  deleted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_scenario_lab_runs_created
  ON scenario_lab_runs(deleted, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_scenario_lab_runs_creator
  ON scenario_lab_runs(created_by_id, deleted);
