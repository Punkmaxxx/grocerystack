-- Track units thrown away per expiration entry (shown struck through when > 0;
-- remaining stock/report quantities subtract thrown_away).

ALTER TABLE expirations ADD COLUMN thrown_away INTEGER NOT NULL DEFAULT 0;
