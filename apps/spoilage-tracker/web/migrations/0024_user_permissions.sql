-- Per-user permission overrides (JSON object keyed by permission catalog keys).
-- Empty string = use the role defaults from permissionsFor(role).
ALTER TABLE users ADD COLUMN permissions TEXT NOT NULL DEFAULT '';
