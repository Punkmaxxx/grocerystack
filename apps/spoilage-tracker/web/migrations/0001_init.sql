-- Spoilage Tracker D1 schema (Cloudflare)

CREATE TABLE IF NOT EXISTS products (
    upc      TEXT PRIMARY KEY,
    title    TEXT NOT NULL DEFAULT '',
    brand    TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    size     TEXT NOT NULL DEFAULT '',
    source   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_products_source ON products(source);

CREATE TABLE IF NOT EXISTS expirations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    upc             TEXT NOT NULL,
    expiration_date TEXT NOT NULL,              -- ISO YYYY-MM-DD
    quantity        INTEGER NOT NULL DEFAULT 0, -- stock / inventory received
    source_db       TEXT NOT NULL DEFAULT '',   -- reference database label
    recorded_at     TEXT NOT NULL,              -- ISO 8601 UTC
    updated_at      TEXT NOT NULL,
    client_key      TEXT UNIQUE                 -- reserved for desktop/app sync
);
CREATE INDEX IF NOT EXISTS idx_expirations_date ON expirations(expiration_date);
CREATE INDEX IF NOT EXISTS idx_expirations_upc  ON expirations(upc);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
