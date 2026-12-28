-- Trash retention: explicit deletes stay restorable in Spoilage Tracker Trash
-- for 14 days, then are permanently deleted automatically.
ALTER TABLE expirations ADD COLUMN deleted_at TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_expirations_deleted_at ON expirations(deleted_at);
