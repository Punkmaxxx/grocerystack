-- Category change approval requests (major catalog parity changes).
-- Manager/admin proposes a category merge/rename with a preview; admin approves
-- or rejects. Approval updates all active inventory_products rows from old_name
-- to new_name across aisles and repairs the inventory_categories registry.
CREATE TABLE IF NOT EXISTS category_change_requests (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    kind                 TEXT NOT NULL DEFAULT 'merge',
    old_name             TEXT NOT NULL DEFAULT '',
    new_name             TEXT NOT NULL DEFAULT '',
    note                 TEXT NOT NULL DEFAULT '',
    status               TEXT NOT NULL DEFAULT 'pending',
    requested_by_id      INTEGER NOT NULL DEFAULT 0,
    requested_by_username TEXT NOT NULL DEFAULT '',
    requested_by_name    TEXT NOT NULL DEFAULT '',
    approved_by          TEXT NOT NULL DEFAULT '',
    rejected_by          TEXT NOT NULL DEFAULT '',
    applied_at           TEXT NOT NULL DEFAULT '',
    created_at           TEXT NOT NULL DEFAULT '',
    updated_at           TEXT NOT NULL DEFAULT '',
    preview_json         TEXT NOT NULL DEFAULT '{}',
    result_json          TEXT NOT NULL DEFAULT '{}',
    rev                  INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_category_changes_status ON category_change_requests(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_category_changes_names ON category_change_requests(lower(old_name), lower(new_name));
