-- Shared worker/manager notes on spoilage entries (merged product/date lots).
ALTER TABLE expirations ADD COLUMN note TEXT NOT NULL DEFAULT '';
