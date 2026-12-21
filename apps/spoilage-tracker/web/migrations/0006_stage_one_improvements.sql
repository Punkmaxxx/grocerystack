-- Stage one spoilage improvements:
--   * shelf/backstock location + delivery/inventory entry mode for expiration lots
--   * admin-managed running list of daily/week report email recipients

ALTER TABLE expirations ADD COLUMN location TEXT NOT NULL DEFAULT 'backstock';
ALTER TABLE expirations ADD COLUMN entry_mode TEXT NOT NULL DEFAULT 'delivery';

CREATE TABLE IF NOT EXISTS report_recipients (
    email       TEXT PRIMARY KEY COLLATE NOCASE,
    created_at  TEXT NOT NULL,
    created_by  TEXT NOT NULL DEFAULT ''
);
