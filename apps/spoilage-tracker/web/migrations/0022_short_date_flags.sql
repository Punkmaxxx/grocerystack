-- Short-dated delivery flags: a delivery checked in with <=8 days before
-- expiration is flagged for the separate short-date red-flag section and a
-- task is created for admin users.
ALTER TABLE expirations ADD COLUMN short_dated INTEGER NOT NULL DEFAULT 0;
