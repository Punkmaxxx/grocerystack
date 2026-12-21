-- Admin-only site access log: authenticated page loads and sign-ins.
-- Database edits, tasks, notes, imports, etc. remain in activity_log; the
-- admin access-log endpoint merges both tables and is restricted to admin users.
CREATE TABLE IF NOT EXISTS site_access_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  user_id INTEGER NOT NULL DEFAULT 0,
  username TEXT NOT NULL DEFAULT '',
  display_name TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT '',
  event TEXT NOT NULL DEFAULT 'page-load',
  page TEXT NOT NULL DEFAULT '',
  path TEXT NOT NULL DEFAULT '',
  device TEXT NOT NULL DEFAULT '',
  user_agent TEXT NOT NULL DEFAULT '',
  client_ip TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_site_access_log_at ON site_access_log(at DESC);
CREATE INDEX IF NOT EXISTS idx_site_access_log_username ON site_access_log(username);
