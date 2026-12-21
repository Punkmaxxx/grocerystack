-- 0002: unified back-end (barcode inventory tables, reference view, sync revisions)
ALTER TABLE expirations ADD COLUMN rev INTEGER NOT NULL DEFAULT 1;
ALTER TABLE expirations ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0;
INSERT OR IGNORE INTO meta (key, value) VALUES ('sync_rev', '1');
CREATE TABLE IF NOT EXISTS inventory_databases (
    slug       TEXT PRIMARY KEY,
    label      TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    rev        INTEGER NOT NULL DEFAULT 0,
    deleted    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS inventory_products (
    db_slug          TEXT NOT NULL,
    upc              TEXT NOT NULL,
    title            TEXT NOT NULL DEFAULT '',
    brand            TEXT NOT NULL DEFAULT '',
    manufacturer     TEXT NOT NULL DEFAULT '',
    description      TEXT NOT NULL DEFAULT '',
    category         TEXT NOT NULL DEFAULT '',
    gpc_category     TEXT NOT NULL DEFAULT '',
    size             TEXT NOT NULL DEFAULT '',
    model            TEXT NOT NULL DEFAULT '',
    color            TEXT NOT NULL DEFAULT '',
    image_url        TEXT NOT NULL DEFAULT '',
    lowest_price     REAL,
    highest_price    REAL,
    currency         TEXT NOT NULL DEFAULT '',
    serving_size     TEXT NOT NULL DEFAULT '',
    allergens        TEXT NOT NULL DEFAULT '',
    ingredients      TEXT NOT NULL DEFAULT '',
    nutriments       TEXT NOT NULL DEFAULT '',
    lookup_status    TEXT NOT NULL DEFAULT 'not_found',
    lookup_sources   TEXT NOT NULL DEFAULT '',
    quantity_on_hand INTEGER NOT NULL DEFAULT 0,
    last_scanned_at  TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL DEFAULT '',
    updated_at       TEXT NOT NULL DEFAULT '',
    rev              INTEGER NOT NULL DEFAULT 0,
    deleted          INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (db_slug, upc)
);
CREATE INDEX IF NOT EXISTS idx_inv_products_rev ON inventory_products(rev);
CREATE INDEX IF NOT EXISTS idx_inv_products_db ON inventory_products(db_slug);

CREATE TABLE IF NOT EXISTS inventory_categories (
    name       TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    rev        INTEGER NOT NULL DEFAULT 0,
    deleted    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sync_ops (
    op_id       TEXT PRIMARY KEY,
    result_json TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

DROP VIEW IF EXISTS reference_products;
CREATE VIEW reference_products AS
SELECT upc, title, brand, category, size, source, sort_order
FROM (
    SELECT p.upc, p.title, p.brand, p.category, p.size,
           d.label AS source, d.sort_order AS sort_order,
           ROW_NUMBER() OVER (PARTITION BY p.upc ORDER BY d.sort_order, d.slug, p.upc) AS rn
    FROM inventory_products p
    JOIN inventory_databases d ON d.slug = p.db_slug
    WHERE p.deleted = 0 AND d.deleted = 0
) WHERE rn = 1;
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Baby & Toddler', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Bakery & Bread', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Baking Supplies', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Beer, Wine & Spirits', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Beverages', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Breakfast & Cereal', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Broth & Stock', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Candy', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Canned Goods', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Cheese', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Chips & Crisps', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Chocolate', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Coffee', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Condiments', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Cookies', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Crackers', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Dips', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Dried Fruit & Trail Mix', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Floral & Plants', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Frozen Appetizers & Snacks', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Frozen Breakfast', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Frozen Fruit', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Frozen Meals', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Frozen Meat & Seafood', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Frozen Pizza', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Frozen Vegetables', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('General Merchandise', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Health & Wellness', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Household Cleaning', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Household Essentials', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Housewares & Kitchen', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Ice Cream & Frozen Desserts', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('International Foods', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Jams & Preserves', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Laundry Care', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Meat', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Milk', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Nut Butters', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Nuts & Seeds', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Oils & Vinegars', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Other Dairy', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Packaged Meals', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Pasta & Noodles', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Personal Care', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Pet Food & Supplies', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Popcorn, Puffs & Pretzels', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Poultry', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Produce', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Rice & Grains', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Salad Dressings', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Salsa', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Sauces & Marinades', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Seasonal & Party', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Seasonings & Spices', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Side Dishes', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Snack Bars & Fruit Snacks', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Soup', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Sweet Spreads', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Tea', '2026-12-16T00:00:00Z', 1, 0);
INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES ('Yogurt', '2026-12-16T00:00:00Z', 1, 0);
