-- Multi-user workflow layer: manager role, per-aisle permissions, tasks,
-- @mention notes and the shared activity/conflict inbox.
ALTER TABLE users ADD COLUMN email TEXT NOT NULL DEFAULT '';
ALTER TABLE users ADD COLUMN aisles_restricted INTEGER NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN notify_email INTEGER NOT NULL DEFAULT 1;

CREATE TABLE IF NOT EXISTS user_aisles (
  user_id INTEGER NOT NULL,
  db_slug TEXT NOT NULL,
  access TEXT NOT NULL DEFAULT 'read',
  created_at TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (user_id, db_slug)
);
CREATE INDEX IF NOT EXISTS idx_user_aisles_slug ON user_aisles(db_slug);

CREATE TABLE IF NOT EXISTS workflow_tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  task_type TEXT NOT NULL DEFAULT 'custom',
  status TEXT NOT NULL DEFAULT 'open',
  priority TEXT NOT NULL DEFAULT 'normal',
  assignee_user_id INTEGER NOT NULL DEFAULT 0,
  assignee_username TEXT NOT NULL DEFAULT '',
  assignee_name TEXT NOT NULL DEFAULT '',
  db_slug TEXT NOT NULL DEFAULT '',
  upc TEXT NOT NULL DEFAULT '',
  due_date TEXT NOT NULL DEFAULT '',
  created_by_id INTEGER NOT NULL DEFAULT 0,
  created_by TEXT NOT NULL DEFAULT '',
  created_by_name TEXT NOT NULL DEFAULT '',
  claimed_at TEXT NOT NULL DEFAULT '',
  claimed_by TEXT NOT NULL DEFAULT '',
  completed_at TEXT NOT NULL DEFAULT '',
  completed_by TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT '',
  rev INTEGER NOT NULL DEFAULT 0,
  deleted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_workflow_tasks_status ON workflow_tasks(deleted, status);
CREATE INDEX IF NOT EXISTS idx_workflow_tasks_aisle ON workflow_tasks(db_slug);
CREATE INDEX IF NOT EXISTS idx_workflow_tasks_assignee ON workflow_tasks(assignee_user_id);

CREATE TABLE IF NOT EXISTS workflow_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL DEFAULT 0,
  db_slug TEXT NOT NULL DEFAULT '',
  upc TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL,
  mentions_json TEXT NOT NULL DEFAULT '[]',
  author_id INTEGER NOT NULL DEFAULT 0,
  author_username TEXT NOT NULL DEFAULT '',
  author_name TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT '',
  deleted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_workflow_notes_task ON workflow_notes(task_id, deleted);
CREATE INDEX IF NOT EXISTS idx_workflow_notes_aisle ON workflow_notes(db_slug, upc, deleted);

CREATE TABLE IF NOT EXISTS workflow_notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL DEFAULT 0,
  username TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'activity',
  title TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  task_id INTEGER NOT NULL DEFAULT 0,
  note_id INTEGER NOT NULL DEFAULT 0,
  db_slug TEXT NOT NULL DEFAULT '',
  upc TEXT NOT NULL DEFAULT '',
  actor_name TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT '',
  read_at TEXT NOT NULL DEFAULT '',
  emailed_at TEXT NOT NULL DEFAULT '',
  dedupe_key TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_workflow_notifications_user ON workflow_notifications(user_id, read_at, id);
CREATE INDEX IF NOT EXISTS idx_workflow_notifications_dedupe ON workflow_notifications(user_id, dedupe_key);
