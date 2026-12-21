-- 0009: per-user recent edit history for selective undo (inventory + spoilage).
-- Snapshots/changes are JSON text; rows are pruned per user+app+scope.
CREATE TABLE IF NOT EXISTS edit_history (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    app           TEXT NOT NULL,                 -- 'inventory' | 'spoilage'
    scope         TEXT NOT NULL DEFAULT '',      -- inventory db_slug; '' for spoilage
    username      TEXT NOT NULL,                 -- canonical lower-case account / desktop actor
    actor         TEXT NOT NULL DEFAULT '',      -- display name at time of edit
    action        TEXT NOT NULL,
    target        TEXT NOT NULL DEFAULT '',      -- UPC / entry id / description
    summary       TEXT NOT NULL DEFAULT '',
    before_json   TEXT NOT NULL DEFAULT '',
    after_json    TEXT NOT NULL DEFAULT '',
    changes_json  TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_edit_history_lookup
    ON edit_history(app, scope, username, id DESC);
