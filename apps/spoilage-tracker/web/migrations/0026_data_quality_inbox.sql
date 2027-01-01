-- Data-quality work inbox: link generated findings to shared workflow tasks
-- (idempotent source_key) and allow dismissing findings.
ALTER TABLE workflow_tasks ADD COLUMN source_system TEXT NOT NULL DEFAULT '';
ALTER TABLE workflow_tasks ADD COLUMN source_ref TEXT NOT NULL DEFAULT '';
ALTER TABLE workflow_tasks ADD COLUMN source_key TEXT NOT NULL DEFAULT '';
ALTER TABLE workflow_tasks ADD COLUMN finding_kind TEXT NOT NULL DEFAULT '';
ALTER TABLE workflow_tasks ADD COLUMN last_seen_at TEXT NOT NULL DEFAULT '';

CREATE UNIQUE INDEX IF NOT EXISTS idx_workflow_tasks_source_key
  ON workflow_tasks (source_key) WHERE source_key <> '';
CREATE INDEX IF NOT EXISTS idx_workflow_tasks_source_system
  ON workflow_tasks (source_system, finding_kind);

CREATE TABLE IF NOT EXISTS data_quality_dismissals (
  source_key TEXT PRIMARY KEY,
  reason TEXT NOT NULL DEFAULT '',
  dismissed_by TEXT NOT NULL DEFAULT '',
  dismissed_at TEXT NOT NULL DEFAULT '',
  until TEXT NOT NULL DEFAULT ''
);
