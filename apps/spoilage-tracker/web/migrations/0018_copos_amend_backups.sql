-- 0018: cloud CoPOS amendment backups (applied to dedicated copos-tracker-db / COPOS_DB).
-- Every manual "Amend CoPOS DB" apply snapshots affected copos_items rows here
-- BEFORE writing and can restore them later. Main spoilage-tracker-db does not
-- use these tables.

CREATE TABLE IF NOT EXISTS copos_amend_backups (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    actor TEXT DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    source_file TEXT DEFAULT '',
    target TEXT NOT NULL DEFAULT 'copos_items',
    groups TEXT DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    row_count INTEGER NOT NULL DEFAULT 0,
    update_count INTEGER NOT NULL DEFAULT 0,
    create_count INTEGER NOT NULL DEFAULT 0,
    summary TEXT DEFAULT '{}',
    restored_at TEXT DEFAULT '',
    restored_by TEXT DEFAULT '',
    safety_backup_id TEXT DEFAULT '',
    event TEXT NOT NULL DEFAULT 'amend'
);
CREATE INDEX IF NOT EXISTS idx_copos_amend_backups_created
    ON copos_amend_backups(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_copos_amend_backups_event
    ON copos_amend_backups(event, created_at DESC);

CREATE TABLE IF NOT EXISTS copos_amend_backup_rows (
    backup_id TEXT NOT NULL,
    code TEXT NOT NULL,
    action TEXT NOT NULL DEFAULT 'update',
    before_json TEXT,
    PRIMARY KEY (backup_id, code)
);
CREATE INDEX IF NOT EXISTS idx_copos_amend_backup_rows_backup
    ON copos_amend_backup_rows(backup_id);
