-- 0010: CoPOS web simulator + bridge tables (clean-room simulator store).
-- Mirrors the desktop copos-sim schema so the web simulator can browse, edit,
-- ring sales, report, import/export the same 74-column CoPOS item layout.
-- No store data is seeded by this migration; data is imported by the operator
-- or via the web import tools.

CREATE TABLE IF NOT EXISTS copos_items (
    code TEXT PRIMARY KEY,
    description TEXT DEFAULT '',
    department TEXT DEFAULT '',
    category_code TEXT DEFAULT '',
    brand_code TEXT DEFAULT '',
    vendor_code TEXT DEFAULT '',
    vendor_sku TEXT DEFAULT '',
    unit_cost REAL,
    margin REAL,
    unit_srp REAL,
    case_cost REAL,
    case_retail REAL,
    qty_case REAL,
    break_pack TEXT DEFAULT '',
    single_item_price REAL,
    member_price REAL,
    pack_size TEXT DEFAULT '',
    item_units TEXT DEFAULT '',
    food_item TEXT DEFAULT '',
    random_weight TEXT DEFAULT '',
    ebt_eligible TEXT DEFAULT '',
    discountable TEXT DEFAULT '',
    taxable TEXT DEFAULT '',
    shelf_tags TEXT DEFAULT '',
    receipt_desc TEXT DEFAULT '',
    location TEXT DEFAULT '',
    hotlist TEXT DEFAULT '',
    bottle_deposit REAL,
    tare_weight REAL,
    expiry_days REAL,
    keyword1 TEXT DEFAULT '',
    keyword2 TEXT DEFAULT '',
    keyword3 TEXT DEFAULT '',
    keyword4 TEXT DEFAULT '',
    keyword5 TEXT DEFAULT '',
    keyword6 TEXT DEFAULT '',
    keyword7 TEXT DEFAULT '',
    shelf_tag_status TEXT DEFAULT '',
    green_local TEXT DEFAULT '',
    green_regional TEXT DEFAULT '',
    green_organic TEXT DEFAULT '',
    green_free_range TEXT DEFAULT '',
    green_fair_trade TEXT DEFAULT '',
    green_p6 TEXT DEFAULT '',
    green_independent TEXT DEFAULT '',
    green_non_gmo TEXT DEFAULT '',
    basics TEXT DEFAULT '',
    custom TEXT DEFAULT '',
    qty_received REAL,
    sale_price REAL,
    sale_cost REAL,
    sale_starts TEXT DEFAULT '',
    sale_ends TEXT DEFAULT '',
    sale_with_member_disc TEXT DEFAULT '',
    sale_members_only TEXT DEFAULT '',
    flyer_type TEXT DEFAULT '',
    member_sale_price REAL,
    member_sale_starts TEXT DEFAULT '',
    member_sale_ends TEXT DEFAULT '',
    member_sale_with_disc TEXT DEFAULT '',
    qty_on_hand REAL,
    reorder_level REAL,
    ideal_level REAL,
    out_of_stock TEXT DEFAULT '',
    age_minimum TEXT DEFAULT '',
    active TEXT DEFAULT '',
    date_added TEXT DEFAULT '',
    date_last_sold TEXT DEFAULT '',
    sales_6mo REAL,
    alt_code TEXT DEFAULT '',
    signage_text TEXT DEFAULT '',
    item_int INTEGER,
    allergen_string TEXT DEFAULT '',
    created_at TEXT DEFAULT '',
    updated_at TEXT DEFAULT '',
    rev INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_copos_items_category ON copos_items(category_code);
CREATE INDEX IF NOT EXISTS idx_copos_items_description ON copos_items(description COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_copos_items_active ON copos_items(active);

CREATE TABLE IF NOT EXISTS copos_categories (
    code TEXT PRIMARY KEY,
    description TEXT DEFAULT '',
    food_item TEXT DEFAULT 'Y',
    random_weight TEXT DEFAULT 'N',
    margin REAL,
    category_int INTEGER DEFAULT 0,
    updated_at TEXT DEFAULT '',
    rev INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS copos_locations (
    location_code TEXT PRIMARY KEY,
    description TEXT DEFAULT '',
    linear_feet REAL,
    updated_at TEXT DEFAULT '',
    rev INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS copos_counts (
    count_month TEXT NOT NULL,
    code TEXT NOT NULL,
    qty REAL DEFAULT 0,
    description TEXT DEFAULT '',
    imported_at TEXT DEFAULT '',
    PRIMARY KEY (count_month, code)
);

CREATE TABLE IF NOT EXISTS copos_sales_headers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_type TEXT NOT NULL DEFAULT 'S',
    sale_date TEXT NOT NULL,
    txn_no INTEGER NOT NULL,
    register_no TEXT DEFAULT '1',
    cashier TEXT DEFAULT '',
    member_no TEXT DEFAULT '',
    member_internal TEXT DEFAULT '',
    gross_sale REAL DEFAULT 0,
    total_discount REAL DEFAULT 0,
    total_sale REAL DEFAULT 0,
    sales_tax REAL DEFAULT 0,
    net_sale REAL DEFAULT 0,
    items_count INTEGER DEFAULT 0,
    cogs REAL DEFAULT 0,
    gross_profit REAL DEFAULT 0,
    void_flag TEXT DEFAULT '',
    tender TEXT DEFAULT 'cash',
    sale_time TEXT DEFAULT '',
    return_method INTEGER,
    seconds_to_ring INTEGER DEFAULT 0,
    created_at TEXT DEFAULT '',
    UNIQUE(txn_type, sale_date, txn_no, register_no)
);
CREATE INDEX IF NOT EXISTS idx_copos_sales_date ON copos_sales_headers(sale_date);

CREATE TABLE IF NOT EXISTS copos_sales_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_type TEXT NOT NULL DEFAULT 'S',
    sale_date TEXT NOT NULL,
    txn_no INTEGER NOT NULL,
    line_no INTEGER NOT NULL,
    register_no TEXT DEFAULT '1',
    item_code TEXT DEFAULT '',
    item_int INTEGER,
    qty REAL DEFAULT 0,
    price_used REAL,
    base_price REAL,
    extension REAL DEFAULT 0,
    sales_tax REAL DEFAULT 0,
    cogs REAL DEFAULT 0,
    gross_profit REAL DEFAULT 0,
    discount REAL DEFAULT 0,
    sale_indicator TEXT DEFAULT '',
    department TEXT DEFAULT '',
    category_code TEXT DEFAULT '',
    food_item TEXT DEFAULT '',
    random_weight TEXT DEFAULT '',
    units_of_sale TEXT DEFAULT '',
    UNIQUE(txn_type, sale_date, txn_no, line_no, register_no)
);
CREATE INDEX IF NOT EXISTS idx_copos_lines_item ON copos_sales_lines(item_code);
CREATE INDEX IF NOT EXISTS idx_copos_lines_date ON copos_sales_lines(sale_date);

CREATE TABLE IF NOT EXISTS copos_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
INSERT OR IGNORE INTO copos_meta (key, value) VALUES ('store_name', 'CoPOS Web Store');
INSERT OR IGNORE INTO copos_meta (key, value) VALUES ('tax_rate', '7.0');
INSERT OR IGNORE INTO copos_meta (key, value) VALUES ('member_discount_rate', '10.0');
INSERT OR IGNORE INTO copos_meta (key, value) VALUES ('next_category_int', '1');
INSERT OR IGNORE INTO copos_meta (key, value) VALUES ('rev', '1');
