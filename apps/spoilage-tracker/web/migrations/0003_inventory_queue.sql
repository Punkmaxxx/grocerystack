-- 0003: persistent per-database inventory lookup queue (parity with desktop)
CREATE TABLE IF NOT EXISTS inventory_lookup_queue (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    db_slug    TEXT NOT NULL,
    upc        TEXT NOT NULL,
    state      TEXT NOT NULL DEFAULT 'queued',   -- queued | running
    queued_at  TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT '',
    attempts   INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    UNIQUE (db_slug, upc)
);
CREATE INDEX IF NOT EXISTS idx_inv_lookup_queue_state_id
    ON inventory_lookup_queue(state, id);
CREATE INDEX IF NOT EXISTS idx_inv_lookup_queue_db
    ON inventory_lookup_queue(db_slug);
