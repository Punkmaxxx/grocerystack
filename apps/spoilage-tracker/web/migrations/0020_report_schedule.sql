CREATE TABLE IF NOT EXISTS report_settings (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  send_time TEXT NOT NULL DEFAULT '07:00',
  frequency TEXT NOT NULL DEFAULT 'daily',
  last_sent_at TEXT NOT NULL DEFAULT '',
  last_sent_date TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT '',
  updated_by TEXT NOT NULL DEFAULT ''
);

INSERT OR IGNORE INTO report_settings (id, send_time, frequency)
VALUES (1, '07:00', 'daily');
