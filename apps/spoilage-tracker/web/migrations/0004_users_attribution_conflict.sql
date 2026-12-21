-- Multi-user accounts, attribution, activity log, conflict tracking
ALTER TABLE inventory_products ADD COLUMN created_by TEXT NOT NULL DEFAULT '';
ALTER TABLE inventory_products ADD COLUMN updated_by TEXT NOT NULL DEFAULT '';
ALTER TABLE expirations ADD COLUMN created_by TEXT NOT NULL DEFAULT '';
ALTER TABLE expirations ADD COLUMN updated_by TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS users (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  username          TEXT NOT NULL UNIQUE COLLATE NOCASE,
  display_name      TEXT NOT NULL DEFAULT '',
  password_hash     TEXT NOT NULL DEFAULT '',
  password_salt     TEXT NOT NULL DEFAULT '',
  password_iterations INTEGER NOT NULL DEFAULT 100000,
  must_change_password INTEGER NOT NULL DEFAULT 1,
  role              TEXT NOT NULL DEFAULT 'readonly',   -- admin | staff | readonly
  active            INTEGER NOT NULL DEFAULT 1,
  legacy            INTEGER NOT NULL DEFAULT 0,          -- legacy APP_PASSWORD admin account
  created_at        TEXT NOT NULL DEFAULT '',
  updated_at        TEXT NOT NULL DEFAULT '',
  last_login_at     TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_lower ON users(lower(username));

CREATE TABLE IF NOT EXISTS activity_log (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  at          TEXT NOT NULL,
  actor       TEXT NOT NULL DEFAULT '',
  actor_role  TEXT NOT NULL DEFAULT '',
  action      TEXT NOT NULL,
  db_slug     TEXT NOT NULL DEFAULT '',
  target      TEXT NOT NULL DEFAULT '',
  detail      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_activity_at ON activity_log(at DESC);

-- Preserve the existing shared admin password as username "admin" (legacy=1).
INSERT OR IGNORE INTO users
  (username, display_name, role, legacy, must_change_password, active, created_at, updated_at)
VALUES
  ('admin', 'Admin', 'admin', 1, 0, 1, datetime('now'), datetime('now'));
