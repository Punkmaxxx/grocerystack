-- Price batches: staged price changes (SRP/Cost) with approval, scheduled
-- effective dates, auto-apply when due, and rollback with previous-value
-- snapshots. Products keep the workflow of draft -> approved/scheduled -> applied
-- -> rolled_back. Internal task/price edits never delete products.

CREATE TABLE IF NOT EXISTS price_batches (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    title               TEXT NOT NULL DEFAULT '',
    note                TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL DEFAULT 'draft',
    effective_date      TEXT NOT NULL DEFAULT '',
    created_by_id       INTEGER NOT NULL DEFAULT 0,
    created_by_username TEXT NOT NULL DEFAULT '',
    created_by_name     TEXT NOT NULL DEFAULT '',
    approved_at         TEXT NOT NULL DEFAULT '',
    approved_by         TEXT NOT NULL DEFAULT '',
    applied_at          TEXT NOT NULL DEFAULT '',
    applied_by          TEXT NOT NULL DEFAULT '',
    rolled_back_at      TEXT NOT NULL DEFAULT '',
    rolled_back_by      TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL DEFAULT '',
    updated_at          TEXT NOT NULL DEFAULT '',
    rev                 INTEGER NOT NULL DEFAULT 1,
    deleted             INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_price_batches_status ON price_batches(status);
CREATE INDEX IF NOT EXISTS idx_price_batches_effective ON price_batches(effective_date);
CREATE INDEX IF NOT EXISTS idx_price_batches_updated ON price_batches(updated_at DESC);

CREATE TABLE IF NOT EXISTS price_batch_lines (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id        INTEGER NOT NULL,
    db_slug         TEXT NOT NULL,
    upc             TEXT NOT NULL,
    title           TEXT NOT NULL DEFAULT '',
    note            TEXT NOT NULL DEFAULT '',
    new_srp         REAL,
    new_cost        REAL,
    base_srp        REAL,
    base_cost       REAL,
    prev_srp        REAL,
    prev_cost       REAL,
    result          TEXT NOT NULL DEFAULT 'pending',
    result_detail   TEXT NOT NULL DEFAULT '',
    applied_at      TEXT NOT NULL DEFAULT '',
    rolled_back_at  TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL DEFAULT '',
    updated_at      TEXT NOT NULL DEFAULT '',
    rev             INTEGER NOT NULL DEFAULT 1,
    deleted         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_price_batch_lines_batch ON price_batch_lines(batch_id, deleted, id);
CREATE INDEX IF NOT EXISTS idx_price_batch_lines_product ON price_batch_lines(db_slug, upc);
