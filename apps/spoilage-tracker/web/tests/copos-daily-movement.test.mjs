import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";

import {
  parseDailyMovementReport, buildDailyMovementPreview,
  dailyMovementTopProducts, movementTopProducts,
} from "../public/co-pos/lib/daily.js";
import {
  handleDailyMovementPreview, handleDailyMovementApply, handleDailyMovementList,
} from "../src/copos_daily_movement.js";
import { stockTotalsFromRows } from "../src/stock_parity.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const FIXTURE = path.resolve(HERE, "../../../copos-bridge/fixtures/pack-daily-movement/DAILY-MOVEMENT-REPORT.TXT");

const ADMIN = {
  id: 1, username: "admin", display_name: "Admin", role: "admin",
  permissions: { canWriteInventory: true, canDeleteInventory: true, canRead: true },
};
const READONLY = {
  username: "ro", display_name: "RO", role: "staff",
  permissions: { canRead: true },
};

function makeD1() {
  const db = new DatabaseSync(":memory:");
  db.exec(`
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    INSERT INTO meta (key, value) VALUES ('sync_rev', '1');
    CREATE TABLE activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT, device TEXT, action TEXT, db_slug TEXT, target TEXT, detail TEXT);
    CREATE TABLE expirations (
      id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT NOT NULL, expiration_date TEXT NOT NULL,
      quantity INTEGER NOT NULL DEFAULT 0, source_db TEXT NOT NULL DEFAULT '',
      recorded_at TEXT NOT NULL, updated_at TEXT NOT NULL, client_key TEXT UNIQUE,
      rev INTEGER NOT NULL DEFAULT 1, deleted INTEGER NOT NULL DEFAULT 0,
      deleted_at TEXT NOT NULL DEFAULT '',
      created_by TEXT NOT NULL DEFAULT '', updated_by TEXT NOT NULL DEFAULT '',
      location TEXT NOT NULL DEFAULT 'backstock', entry_mode TEXT NOT NULL DEFAULT 'delivery',
      thrown_away INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
      field_updates TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE inventory_databases (
      slug TEXT PRIMARY KEY, label TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
      rev INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE inventory_categories (
      id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE inventory_products (
      db_slug TEXT NOT NULL, upc TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
      brand TEXT NOT NULL DEFAULT '', vendor TEXT NOT NULL DEFAULT '',
      description TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '',
      gpc_category TEXT NOT NULL DEFAULT '', size TEXT NOT NULL DEFAULT '',
      image_url TEXT NOT NULL DEFAULT '', srp REAL, cost REAL,
      shelf_stock INTEGER NOT NULL DEFAULT 0, back_stock INTEGER NOT NULL DEFAULT 0,
      discontinued INTEGER NOT NULL DEFAULT 0, manually_populated INTEGER NOT NULL DEFAULT 0,
      allergens TEXT NOT NULL DEFAULT '', ingredients TEXT NOT NULL DEFAULT '',
      nutriments TEXT NOT NULL DEFAULT '', lookup_status TEXT NOT NULL DEFAULT 'not_found',
      lookup_sources TEXT NOT NULL DEFAULT '', quantity_on_hand INTEGER NOT NULL DEFAULT 0,
      last_scanned_at TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '',
      updated_at TEXT NOT NULL DEFAULT '', rev INTEGER NOT NULL DEFAULT 0,
      deleted INTEGER NOT NULL DEFAULT 0, created_by TEXT NOT NULL DEFAULT '',
      updated_by TEXT NOT NULL DEFAULT '', field_updates TEXT NOT NULL DEFAULT '{}',
      PRIMARY KEY (db_slug, upc)
    );
    CREATE TABLE edit_history (
      id INTEGER PRIMARY KEY AUTOINCREMENT, app TEXT NOT NULL, scope TEXT NOT NULL DEFAULT '',
      username TEXT NOT NULL, actor TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,
      target TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
      before_json TEXT NOT NULL DEFAULT '', after_json TEXT NOT NULL DEFAULT '',
      changes_json TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
    );
    CREATE TABLE sync_ops (op_id TEXT PRIMARY KEY, result_json TEXT NOT NULL, created_at TEXT NOT NULL);
  `);
  db.exec(fs.readFileSync(path.join(HERE, "../migrations/0021_copos_daily_movement.sql"), "utf8"));
  db.exec(`
    INSERT INTO inventory_databases(slug, label, sort_order)
    VALUES ('grocery', 'Grocery', 1);
    INSERT INTO inventory_products
      (db_slug, upc, title, brand, category, size, shelf_stock, back_stock, quantity_on_hand, rev, field_updates)
    VALUES
      ('grocery', '012000161001', 'Cheerios Original', 'General Mills', 'Cereal', '12 OZ', 8, 2, 10, 3, '{}'),
      ('grocery', '400123456003', 'Kettle Chips Sea Salt', 'Kettle', 'Snacks', '8 OZ', 2, 2, 4, 4, '{}'),
      ('grocery', '036000291452', 'Snack Bar', 'Snack Co', 'Snacks', '1 CT', 4, 0, 4, 5, '{}');
    INSERT INTO expirations(upc, expiration_date, quantity, source_db, recorded_at, updated_at, client_key, rev, location, entry_mode, thrown_away, note)
    VALUES
      ('012000161001', '2026-12-28', 6, 'Grocery', '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z', 'lot-c1', 1, 'shelf', 'inventory', 0, ''),
      ('012000161001', '2027-01-05', 2, 'Grocery', '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z', 'lot-c2', 1, 'shelf', 'inventory', 0, ''),
      ('012000161001', '2027-01-06', 2, 'Grocery', '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z', 'lot-c3', 1, 'backstock', 'inventory', 0, ''),
      ('400123456003', '2027-01-01', 2, 'Grocery', '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z', 'lot-k1', 1, 'shelf', 'inventory', 0, ''),
      ('400123456003', '2027-01-02', 2, 'Grocery', '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z', 'lot-k2', 1, 'backstock', 'inventory', 0, '');
  `);
  const wrap = (stmt, params) => ({
    bind(...args) { return wrap(stmt, args); },
    async first() { const r = stmt.get(...params); return r ? { ...r } : null; },
    async all() { return { results: (stmt.all(...params) || []).map((r) => ({ ...r })) }; },
    async run() {
      const info = stmt.run(...params);
      return { success: true, meta: { changes: Number(info.changes || 0), last_row_id: Number(info.lastInsertRowid || 0) } };
    },
    _stmt: stmt, _params: params,
  });
  const D1 = {
    prepare(sql) { return wrap(db.prepare(sql), []); },
    async batch(stmts) { const out = []; for (const s of stmts) out.push(await s.run()); return out; },
    exec(sql) { db.exec(sql); },
  };
  return { env: { DB: D1, STORE_TZ: "America/New_York" }, db };
}

function post(body, url = "https://x.test/api/copos/bridge/import/daily-movement") {
  return new Request(url, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

const fixtureText = fs.readFileSync(FIXTURE, "utf8");
const parsed = parseDailyMovementReport(fixtureText);

function payload(rows = parsed.rows, extra = {}) {
  return {
    period_start: parsed.metadata.from_date,
    period_end: parsed.metadata.to_date,
    metadata: parsed.metadata, totals: parsed.totals,
    rows, db_slugs: ["grocery"], source_file: "DAILY-MOVEMENT-REPORT.TXT", ...extra,
  };
}

test("daily movement parser reads Option 3.21 metadata, quantities and parsed rows", () => {
  assert.equal(parsed.metadata.from_date, "2026-12-26");
  assert.equal(parsed.metadata.to_date, "2026-12-26");
  assert.equal(parsed.metadata.include_spoilage_figures, true);
  assert.equal(parsed.metadata.summary.qty_sold, 10.5);
  assert.equal(parsed.rows.length, 5);
  const cheerios = parsed.rows.find((r) => r.code === "012000161001");
  assert.equal(cheerios.qty_sold, 3);
  assert.equal(cheerios.qty_spoiled, 1);
  assert.equal(cheerios.last_sold_on, "2026-12-26");
  assert.equal(parsed.totals.qty_sold, 10.5);
});

test("daily movement preview matches best stocked cloud rows and reports markers", () => {
  const catalog = {
    databases: [{ slug: "grocery", label: "Grocery" }],
    products: [
      { db_slug: "grocery", source_db: "Grocery", upc: "012000161001", title: "Cheerios Original",
        quantity_on_hand: 10, shelf_stock: 8, back_stock: 2 },
      { db_slug: "grocery", source_db: "Grocery", upc: "400123456003", title: "Kettle Chips Sea Salt",
        quantity_on_hand: 4, shelf_stock: 2, back_stock: 2 },
    ],
  };
  const preview = buildDailyMovementPreview(parsed, catalog, { db_slugs: ["grocery"] });
  assert.equal(preview.totals.matched, 2);
  assert.equal(preview.totals.not_found, 3);
  assert.equal(preview.totals.default_new, 3);
  assert.deepEqual(preview.default_new_items.map((it) => it.upc).sort(), ["036000291452", "4011", "999000000004"]);
  assert.equal(preview.entries.find((e) => e.code === "999000000004").default_new, true);
  assert.equal(preview.entries.find((e) => e.code === "4011").default_new, true);
  assert.equal(preview.totals.stock_sales_units, 4);
  assert.equal(preview.totals.stock_spoiled_units, 3);
  assert.equal(preview.markers.length, 3);
  assert.equal(preview.markers.find((m) => m.upc === "999000000004").source_db, "Default");
  assert.equal(preview.markers.find((m) => m.upc === "012000161001").source_db, "Grocery");
  const cheerios = preview.entries.find((e) => e.code === "012000161001");
  assert.equal(cheerios.target_qty, 6);
  assert.equal(cheerios.target_shelf, 4);
  assert.equal(cheerios.target_back, 2);
  assert.equal(preview.top_products.length, 5);
  assert.equal(preview.top_products[0].code, "999000000004");
  assert.equal(preview.top_products[0].qty_sold, 4.5);
  assert.equal(preview.top_products[0].matched, false);
  assert.deepEqual(preview.top_products.map((r) => r.qty_sold),
    [...preview.top_products.map((r) => r.qty_sold)].sort((a, b) => b - a));
});

test("daily movement preview matches zero-padded local UPC by PLU reference", () => {
  const report = {
    metadata: { from_date: "2026-12-27", to_date: "2026-12-27" },
    rows: [{ code: "50667", description: "APRICOT RESERVES", qty_sold: 2, qty_spoiled: 0 }],
  };
  const catalog = {
    databases: [{ slug: "grocery", label: "Grocery" }],
    products: [
      { db_slug: "grocery", source_db: "Grocery", upc: "000000506670", title: "",
        description: "", lookup_status: "not_found",
        quantity_on_hand: 8, shelf_stock: 6, back_stock: 2 },
    ],
  };
  const preview = buildDailyMovementPreview(report, catalog, { db_slugs: ["grocery"] });
  assert.equal(preview.totals.matched, 1);
  assert.equal(preview.totals.not_found, 0);
  assert.equal(preview.totals.default_new, 0);
  const entry = preview.entries[0];
  assert.equal(entry.code, "50667");
  assert.equal(entry.status, "update");
  assert.equal(entry.upc, "000000506670");
  assert.equal(entry.local.upc, "000000506670");
  assert.equal(entry.target_qty, 6);
  assert.equal(entry.target_shelf, 4);
  assert.equal(entry.target_back, 2);
});

test("daily movement endpoint matches zero-padded local UPC by PLU reference", async () => {
  const { env, db } = makeD1();
  db.exec(`
    INSERT INTO inventory_products
      (db_slug, upc, title, brand, category, size, shelf_stock, back_stock, quantity_on_hand, lookup_status, rev, field_updates)
    VALUES
      ('grocery', '000000506670', '', '', '', '', 6, 2, 8, 'not_found', 1, '{}');
  `);
  const body = {
    period_start: "2026-12-27", period_end: "2026-12-27",
    metadata: { from_date: "2026-12-27", to_date: "2026-12-27" },
    rows: [{ code: "50667", item_code: "50667", description: "APRICOT RESERVES", qty_sold: 2, qty_spoiled: 0 }],
    db_slugs: ["grocery"], source_file: "DAILY-MOVEMENT-REPORT.TXT",
  };
  const res = await handleDailyMovementPreview(
    post(body, "https://x.test/preview"), env, ADMIN);
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.totals.matched, 1);
  assert.equal(data.totals.not_found, 0);
  assert.equal(data.totals.default_new, 0);
  const entry = data.entries.find((e) => e.code === "50667");
  assert.equal(entry.status, "update");
  assert.equal(entry.upc, "000000506670");
  assert.equal(entry.local.upc, "000000506670");
  assert.equal(entry.target_qty, 6);
});

test("daily and legacy movement top-10 helpers sort by units", () => {
  assert.equal(typeof dailyMovementTopProducts, "function");
  const legacy = movementTopProducts([
    { code: "A", description: "low", sold_6mo: 2, sold_3mo: 1, sold_30d: 1, srp: 1, inactive: "" },
    { code: "B", description: "top", sold_6mo: 20, sold_3mo: 9, sold_30d: 4, srp: 2, inactive: "Y" },
  ], 1);
  assert.equal(legacy.length, 1);
  assert.equal(legacy[0].code, "B");
  assert.equal(legacy[0].sold_6mo, 20);
  assert.equal(legacy[0].status, "Y");
});

test("daily movement preview endpoint requires write permission and reports deltas", async () => {
  const { env } = makeD1();
  const denied = await handleDailyMovementPreview(post(payload(), "https://x.test/preview"), env, READONLY);
  assert.equal(denied.status, 403);
  const res = await handleDailyMovementPreview(post(payload(), "https://x.test/preview"), env, ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.totals.matched, 3);
  assert.equal(body.totals.not_found, 2);
  assert.equal(body.totals.default_new, 2);
  assert.equal(body.default_new_items.length, 2);
  const offRes = await handleDailyMovementPreview(
    post(payload(parsed.rows, { add_new_default: false }), "https://x.test/preview"), env, ADMIN);
  const off = await offRes.json();
  assert.equal(off.totals.default_new, 0);
  assert.equal(off.default_new_items.length, 0);
  assert.equal(off.entries.find((e) => e.code === "999000000004").default_new, false);
  assert.equal(body.totals.updates, 3);
  assert.equal(body.totals.stock_sales_units, 6);
  assert.equal(body.totals.stock_spoiled_units, 3);
  assert.equal(body.markers.length, 3);
  assert.equal(body.markers.find((m) => m.upc === "999000000004").source_db, "Default");
  assert.equal(body.top_products.length, 5);
  assert.equal(body.top_products[0].code, "999000000004");
  assert.equal(body.top_products[0].matched, false);
  const cheerios = body.entries.find((e) => e.code === "012000161001");
  assert.equal(cheerios.current_qty, 10);
  assert.equal(cheerios.target_qty, 6);
  assert.equal(cheerios.target_shelf, 4);
  assert.equal(cheerios.target_back, 2);
  const snack = body.entries.find((e) => e.code === "036000291452");
  assert.equal(snack.target_qty, 2);
});

test("daily movement apply subtracts sold+spoiled, marks spoilage thrown away, reconciles lots, stores movement", async () => {
  const { env, db } = makeD1();
  const denied = await handleDailyMovementApply(post(payload()), env, READONLY);
  assert.equal(denied.status, 403);

  const markerSet = ["012000161001", "400123456003", "999000000004"];
  const res = await handleDailyMovementApply(
    post(payload(parsed.rows, { final: true, marker_set: markerSet })), env, ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.updated, 3);
  assert.equal(body.not_found, 2);
  assert.equal(body.default_added, 2);
  assert.deepEqual([...body.default_items].sort(), ["4011", "999000000004"]);
  assert.equal(body.spoilage_markers, 3);
  const defaultDb = db.prepare("SELECT label, deleted FROM inventory_databases WHERE slug='default'").get();
  assert.equal(defaultDb.label, "Default");
  assert.equal(defaultDb.deleted, 0);
  const newDefault = db.prepare(
    "SELECT title, brand, size, quantity_on_hand, lookup_status FROM inventory_products WHERE db_slug='default' AND upc='999000000004'").get();
  assert.deepEqual({ ...newDefault }, {
    title: "Unmatched Deli Soup", brand: "House", size: "16 OZ", quantity_on_hand: 0, lookup_status: "not_found",
  });
  const newPlu = db.prepare(
    "SELECT title, vendor, quantity_on_hand FROM inventory_products WHERE db_slug='default' AND upc='4011'").get();
  assert.equal(newPlu.title, "Bananas CV");
  assert.equal(newPlu.vendor, "4PRODUCE");
  assert.equal(newPlu.quantity_on_hand, 0);

  const cheerios = db.prepare(
    "SELECT quantity_on_hand, shelf_stock, back_stock FROM inventory_products WHERE db_slug='grocery' AND upc='012000161001'").get();
  assert.deepEqual({ ...cheerios }, { quantity_on_hand: 6, shelf_stock: 4, back_stock: 2 });
  const kettle = db.prepare(
    "SELECT quantity_on_hand, shelf_stock, back_stock FROM inventory_products WHERE db_slug='grocery' AND upc='400123456003'").get();
  assert.deepEqual({ ...kettle }, { quantity_on_hand: 1, shelf_stock: 0, back_stock: 1 });
  const snack = db.prepare(
    "SELECT quantity_on_hand, shelf_stock, back_stock FROM inventory_products WHERE db_slug='grocery' AND upc='036000291452'").get();
  assert.deepEqual({ ...snack }, { quantity_on_hand: 2, shelf_stock: 2, back_stock: 0 });

  // Inventory totals equal remaining spoilage-stock totals for tracked UPCs.
  for (const upc of ["012000161001", "400123456003"]) {
    const inv = db.prepare("SELECT shelf_stock, back_stock, quantity_on_hand FROM inventory_products WHERE upc=?").get(upc);
    const lots = db.prepare("SELECT location, quantity, thrown_away, entry_mode FROM expirations WHERE upc=? AND deleted=0").all(upc);
    const totals = stockTotalsFromRows(lots);
    assert.equal(totals.total, inv.quantity_on_hand, `${upc} total stock parity`);
    assert.equal(totals.shelf, inv.shelf_stock, `${upc} shelf parity`);
    assert.equal(totals.backstock, inv.back_stock, `${upc} back parity`);
  }
  // Daily spoilage markers are informational (quantity == thrown_away), including unmatched items.
  const marker = db.prepare(
    "SELECT quantity, thrown_away, entry_mode, note, source_db FROM expirations WHERE upc='999000000004' AND deleted=0").get();
  assert.ok(marker);
  assert.equal(marker.quantity, 1);
  assert.equal(marker.thrown_away, 1);
  assert.equal(marker.entry_mode, "spoilage");
  assert.equal(marker.source_db, "Default");
  assert.match(marker.note, /thrown away/i);
  const cheerMarker = db.prepare(
    "SELECT quantity, thrown_away, entry_mode FROM expirations WHERE upc='012000161001' AND entry_mode='spoilage' AND deleted=0").get();
  assert.equal(cheerMarker.quantity, 1);
  assert.equal(cheerMarker.thrown_away, 1);
  assert.equal(stockTotalsFromRows(db.prepare(
    "SELECT location, quantity, thrown_away, entry_mode FROM expirations WHERE upc='012000161001' AND deleted=0").all()).total, 6);

  // Daily movement rows/report totals stored for suite reporting.
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM copos_daily_movements").get().n, 5);
  const report = db.prepare("SELECT * FROM copos_daily_movement_reports").get();
  assert.equal(report.period_start, "2026-12-26");
  assert.equal(JSON.parse(report.totals_json).qty_sold, 10.5);
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM copos_daily_movement_applied").get().n, 5);
  const defaultApplied = db.prepare(
    "SELECT qty_sold_applied, qty_spoiled_applied FROM copos_daily_movement_applied WHERE db_slug='default' AND upc='999000000004'").get();
  assert.deepEqual({ ...defaultApplied }, { qty_sold_applied: 5, qty_spoiled_applied: 1 });

  // Re-applying the same report is idempotent (no double subtraction).
  const markerBefore = db.prepare(
    "SELECT * FROM expirations WHERE upc='999000000004' AND entry_mode='spoilage' AND deleted=0").get();
  const defaultBefore = db.prepare(
    "SELECT * FROM inventory_products WHERE db_slug='default' AND upc='999000000004'").get();
  const cheerBefore = db.prepare(
    "SELECT * FROM inventory_products WHERE db_slug='grocery' AND upc='012000161001'").get();
  const res2 = await handleDailyMovementApply(
    post(payload(parsed.rows, { final: true, marker_set: markerSet })), env, ADMIN);
  const body2 = await res2.json();
  assert.equal(body2.updated, 0);
  assert.equal(body2.unchanged, 3);
  assert.equal(body2.not_found, 2);
  assert.equal(body2.default_added, 0);
  assert.equal(body2.spoilage_markers, 0);
  assert.deepEqual({ ...db.prepare(
    "SELECT * FROM expirations WHERE upc='999000000004' AND entry_mode='spoilage' AND deleted=0").get() },
    { ...markerBefore });
  assert.deepEqual({ ...db.prepare(
    "SELECT * FROM inventory_products WHERE db_slug='default' AND upc='999000000004'").get() },
    { ...defaultBefore });
  assert.deepEqual({ ...db.prepare(
    "SELECT * FROM inventory_products WHERE db_slug='grocery' AND upc='012000161001'").get() },
    { ...cheerBefore });
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM inventory_products WHERE db_slug='default'").get().n, 2);
  assert.equal(db.prepare("SELECT quantity_on_hand FROM inventory_products WHERE upc='012000161001'").get().quantity_on_hand, 6);
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM expirations WHERE entry_mode='spoilage' AND deleted=0").get().n, 3);

  // A refreshed same-day report with higher cumulative Qty Sold applies only the delta.
  const changedRows = parsed.rows.map((r) => r.code === "012000161001" ? { ...r, qty_sold: 5 } : r);
  const pv3 = await handleDailyMovementPreview(post(payload(changedRows), "https://x.test/preview"), env, ADMIN);
  const pvBody = await pv3.json();
  assert.equal(pvBody.totals.stock_sales_units, 2); // delta 5 - 3
  const res3 = await handleDailyMovementApply(
    post(payload(changedRows, { final: true, marker_set: markerSet })), env, ADMIN);
  const body3 = await res3.json();
  assert.equal(body3.updated, 1);
  const after = db.prepare(
    "SELECT quantity_on_hand, shelf_stock, back_stock FROM inventory_products WHERE upc='012000161001'").get();
  assert.deepEqual({ ...after }, { quantity_on_hand: 4, shelf_stock: 2, back_stock: 2 });
  assert.equal(db.prepare("SELECT SUM(quantity - thrown_away) AS n FROM expirations WHERE upc='012000161001' AND deleted=0 AND COALESCE(entry_mode,'delivery') != 'spoilage'").get().n, 4);
});

test("daily movement list endpoint exposes stored daily numbers and filters", async () => {
  const { env } = makeD1();
  const reqList = new Request("https://x.test/api/copos/bridge/daily-movement?date=2026-12-26&upc=012000161001");
  assert.equal((await handleDailyMovementList(env, new URL(reqList.url), null)).status, 401);
  await handleDailyMovementApply(
    post(payload(parsed.rows, { final: true, marker_set: ["012000161001", "400123456003", "999000000004"] })), env, ADMIN);
  const res = await handleDailyMovementList(env, new URL(reqList.url), ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.reports.length, 1);
  assert.equal(body.reports[0].period_end, "2026-12-26");
  assert.equal(body.movements.length, 1);
  assert.equal(body.movements[0].item_code, "012000161001");
  assert.equal(body.movements[0].qty_sold, 3);
  assert.equal(body.movements[0].qty_spoiled, 1);
  assert.equal(body.movements[0].raw.code, "012000161001");
});

test("daily movement exposes negative stock when sold exceeds on hand", async () => {
  const { env, db } = makeD1();
  const rows = parsed.rows.map((r) => r.code === "012000161001"
    ? { ...r, qty_sold: 15, qty_spoiled: 1 } : r); // 10 on hand - 15 - 1 = -6
  const pvRes = await handleDailyMovementPreview(
    post(payload(rows), "https://x.test/preview"), env, ADMIN);
  assert.equal(pvRes.status, 200);
  const pv = await pvRes.json();
  assert.equal(pv.totals.negative_rows, 1);
  assert.equal(pv.totals.negative_units, -6);
  assert.equal(pv.top_products[0].code, "012000161001");
  assert.equal(pv.top_products[0].matched, true);
  assert.equal(pv.top_products[0].negative, true);
  assert.equal(pv.top_products[0].target_qty, -6);
  const entry = pv.entries.find((e) => e.code === "012000161001");
  assert.equal(entry.target_qty, -6);
  assert.equal(entry.target_shelf, -6);
  assert.equal(entry.target_back, 0);

  const res = await handleDailyMovementApply(
    post(payload(rows, { final: true, marker_set: ["012000161001", "400123456003", "999000000004"] })),
    env, ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.negative, 1);
  assert.equal(body.negative_items[0].upc, "012000161001");
  assert.equal(body.negative_items[0].new_qty, -6);
  const row = db.prepare(
    "SELECT quantity_on_hand, shelf_stock, back_stock FROM inventory_products WHERE upc='012000161001'").get();
  assert.deepEqual({ ...row }, { quantity_on_hand: -6, shelf_stock: -6, back_stock: 0 });
  // Spoilage stock lots clamp at zero while the informational marker remains.
  const lots = db.prepare(
    "SELECT location, quantity, thrown_away, entry_mode FROM expirations WHERE upc='012000161001' AND deleted=0").all();
  assert.equal(stockTotalsFromRows(lots).total, 0);
});

test("spoilage stock totals ignore informational spoilage markers and reconcile leaves them zero", () => {
  assert.deepEqual(stockTotalsFromRows([
    { location: "shelf", quantity: 4, thrown_away: 0, entry_mode: "inventory" },
    { location: "shelf", quantity: 5, thrown_away: 5, entry_mode: "spoilage" },
    { location: "backstock", quantity: 3, thrown_away: 1, entry_mode: "delivery" },
  ]), { shelf: 4, backstock: 2, total: 6 });
});

test("daily movement uses current spoilage shelf split and subtracts sold shelf first then backstock", async () => {
  const { env, db } = makeD1();
  db.prepare(`INSERT INTO inventory_products
      (db_slug, upc, title, brand, category, size, shelf_stock, back_stock, quantity_on_hand, rev, field_updates)
    VALUES ('grocery', '099999000011', 'Back-stocker Test', 'Test', 'Snacks', '1 CT', 0, 18, 18, 10, '{}')`).run();
  db.prepare(`INSERT INTO expirations
      (upc, expiration_date, quantity, source_db, recorded_at, updated_at, client_key, rev, location, entry_mode, thrown_away, note)
    VALUES
      ('099999000011', '2026-12-28', 6, 'Grocery', '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z', 'lot-bs-s', 1, 'shelf', 'inventory', 0, ''),
      ('099999000011', '2027-01-05', 12, 'Grocery', '2026-12-26T00:00:00Z', '2026-12-26T00:00:00Z', 'lot-bs-b', 1, 'backstock', 'inventory', 0, '')`).run();
  const rows = [{ code: "099999000011", description: "Back-stocker Test", qty_sold: 9, qty_spoiled: 0 }];
  const pvRes = await handleDailyMovementPreview(post(payload(rows), "https://x.test/preview"), env, ADMIN);
  assert.equal(pvRes.status, 200);
  const pv = await pvRes.json();
  const entry = pv.entries.find((e) => e.upc === "099999000011");
  assert.equal(entry.current_qty, 18);
  assert.equal(entry.current_shelf, 6);
  assert.equal(entry.current_back, 12);
  assert.equal(entry.target_qty, 9);
  assert.equal(entry.target_shelf, 0);
  assert.equal(entry.target_back, 9);
  const apRes = await handleDailyMovementApply(post(payload(rows, { final: true })), env, ADMIN);
  assert.equal(apRes.status, 200);
  const inv = db.prepare(
    "SELECT quantity_on_hand, shelf_stock, back_stock FROM inventory_products WHERE db_slug='grocery' AND upc='099999000011'").get();
  assert.deepEqual({ ...inv }, { quantity_on_hand: 9, shelf_stock: 0, back_stock: 9 });
  const lots = db.prepare(
    "SELECT location, quantity, thrown_away, entry_mode FROM expirations WHERE upc='099999000011' AND deleted=0").all();
  const totals = stockTotalsFromRows(lots);
  assert.equal(totals.total, 9);
  assert.equal(totals.shelf, 0);
  assert.equal(totals.backstock, 9);
});

test("daily movement prefers proper aisle database over a Default duplicate and goes negative there", async () => {
  const { env, db } = makeD1();
  db.prepare("INSERT INTO inventory_databases (slug, label, sort_order) VALUES ('default', 'Default', 0)").run();
  db.prepare(`INSERT INTO inventory_products
      (db_slug, upc, title, brand, category, size, shelf_stock, back_stock, quantity_on_hand, rev, field_updates)
    VALUES
      ('default', '099999000022', '', '', '', '', 0, 0, 0, 11, '{}'),
      ('grocery', '099999000022', '', '', '', '', 0, 0, 0, 11, '{}')`).run();
  const rows = [{ code: "099999000022", description: "Duplicate Test", qty_sold: 4, qty_spoiled: 0 }];
  const pvRes = await handleDailyMovementPreview(
    post(payload(rows, { db_slugs: ["grocery", "default"] }), "https://x.test/preview"), env, ADMIN);
  assert.equal(pvRes.status, 200);
  const pv = await pvRes.json();
  const entry = pv.entries.find((e) => e.upc === "099999000022");
  assert.equal(entry.db_slug, "grocery");
  assert.equal(entry.target_qty, -4);
  assert.equal(entry.target_shelf, -4);
  assert.equal(entry.target_back, 0);
  const apRes = await handleDailyMovementApply(
    post(payload(rows, { db_slugs: ["grocery", "default"], final: true })), env, ADMIN);
  assert.equal(apRes.status, 200);
  const aisle = db.prepare(
    "SELECT quantity_on_hand, shelf_stock, back_stock FROM inventory_products WHERE db_slug='grocery' AND upc='099999000022'").get();
  assert.deepEqual({ ...aisle }, { quantity_on_hand: -4, shelf_stock: -4, back_stock: 0 });
  const def = db.prepare(
    "SELECT quantity_on_hand, shelf_stock, back_stock FROM inventory_products WHERE db_slug='default' AND upc='099999000022'").get();
  assert.deepEqual({ ...def }, { quantity_on_hand: 0, shelf_stock: 0, back_stock: 0 });
});

test("daily movement does not add a PLU match already in an out-of-scope aisle to Default", async () => {
  const { env, db } = makeD1();
  db.prepare("INSERT INTO inventory_databases (slug, label, sort_order) VALUES ('other', 'Other', 2)").run();
  db.prepare(`INSERT INTO inventory_products
      (db_slug, upc, title, brand, category, size, shelf_stock, back_stock, quantity_on_hand, lookup_status, rev, field_updates)
    VALUES ('grocery', '000000506670', '', '', '', '', 6, 2, 8, 'not_found', 4, '{}')`).run();
  const rows = [{ code: "50667", description: "APRICOT RESERVES", qty_sold: 2, qty_spoiled: 0 }];
  const pvRes = await handleDailyMovementPreview(
    post(payload(rows, { db_slugs: ["other"] }), "https://x.test/preview"), env, ADMIN);
  assert.equal(pvRes.status, 200);
  const pv = await pvRes.json();
  assert.equal(pv.totals.matched, 0);
  assert.equal(pv.totals.not_found, 1);
  assert.equal(pv.totals.default_new, 0);
  assert.deepEqual(pv.default_new_items, []);
  const def = db.prepare("SELECT count(*) AS n FROM inventory_products WHERE db_slug='default' AND upc='50667'").get();
  assert.equal(def.n, 0);
});
