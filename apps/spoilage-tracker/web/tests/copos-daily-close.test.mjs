import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";

import { handleDailyMovementPreview } from "../src/copos_daily_movement.js";
import { handleDailyCloseSource, buildCoposDailyMovementRows } from "../src/copos_daily_close.js";
import { handleBridgeSellByRisk } from "../src/sell_by_risk.js";
import { scoreSellByRisk } from "../public/co-pos/lib/sell_by.js";
import { permissionsFor } from "../src/util.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));

function makeD1() {
  const db = new DatabaseSync(":memory:");
  return {
    prepare(sql) {
      const stmt = db.prepare(sql);
      const api = {
        _p: [],
        bind(...args) { api._p = args; return api; },
        async first() { const r = stmt.get(...api._p); return r ? { ...r } : null; },
        async all() { return { results: (stmt.all(...api._p) || []).map((r) => ({ ...r })) }; },
        async run() {
          const r = stmt.run(...api._p);
          return { success: true, meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) } };
        },
      };
      return api;
    },
    async batch(stmts) { const out = []; for (const s of stmts) out.push(await s.run()); return out; },
    exec(sql) { db.exec(sql); },
    _db: db,
  };
}

const CODE = "999000111001";
const ADMIN = {
  username: "admin", display_name: "Admin", role: "admin",
  permissions: permissionsFor("admin"),
};

function setupEnv() {
  const DB = makeD1();
  const COPOS_DB = makeD1();
  COPOS_DB.exec(fs.readFileSync(path.join(HERE, "../migrations/0010_copos.sql"), "utf8"));
  DB.exec(`
    CREATE TABLE activity_log (
      id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT,
      device TEXT, action TEXT, db_slug TEXT, target TEXT, detail TEXT
    );
    CREATE TABLE inventory_databases (
      slug TEXT PRIMARY KEY, label TEXT, sort_order INTEGER DEFAULT 0,
      created_at TEXT, updated_at TEXT, rev INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0
    );
    CREATE TABLE inventory_categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, deleted INTEGER DEFAULT 0);
    CREATE TABLE inventory_products (
      db_slug TEXT, upc TEXT, title TEXT, brand TEXT, vendor TEXT, description TEXT,
      category TEXT, gpc_category TEXT, size TEXT, image_url TEXT, srp REAL, cost REAL,
      shelf_stock INTEGER DEFAULT 0, back_stock INTEGER DEFAULT 0, quantity_on_hand INTEGER DEFAULT 0,
      lookup_status TEXT, lookup_sources TEXT, rev INTEGER DEFAULT 0, updated_at TEXT,
      updated_by TEXT, created_at TEXT, field_updates TEXT DEFAULT '{}', deleted INTEGER DEFAULT 0
    );
    CREATE TABLE expirations (
      id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT, expiration_date TEXT, quantity INTEGER DEFAULT 0,
      source_db TEXT DEFAULT '', recorded_at TEXT, updated_at TEXT, location TEXT DEFAULT 'backstock',
      entry_mode TEXT DEFAULT 'delivery', thrown_away INTEGER DEFAULT 0, note TEXT DEFAULT '',
      client_key TEXT, deleted INTEGER DEFAULT 0, rev INTEGER DEFAULT 1, field_updates TEXT DEFAULT '{}'
    );
    CREATE TABLE copos_daily_movement_applied (
      period_start TEXT, period_end TEXT, db_slug TEXT, upc TEXT,
      qty_sold_applied REAL DEFAULT 0, qty_spoiled_applied REAL DEFAULT 0,
      PRIMARY KEY(period_start, period_end, db_slug, upc)
    );
    CREATE TABLE copos_daily_movements (
      period_start TEXT, period_end TEXT, canonical_key TEXT, item_code TEXT,
      description TEXT, qty_sold REAL DEFAULT 0, qty_spoiled REAL DEFAULT 0,
      raw_json TEXT DEFAULT '{}', source_file TEXT DEFAULT '', imported_at TEXT DEFAULT ''
    );
    INSERT INTO inventory_databases(slug,label,sort_order,created_at,updated_at,deleted) VALUES
      ('produce','Produce',0,'2026-12-01T00:00:00Z','2026-12-01T00:00:00Z',0),
      ('default','Default',1,'2026-12-01T00:00:00Z','2026-12-01T00:00:00Z',0);
    INSERT INTO inventory_products(db_slug,upc,title,brand,vendor,category,size,srp,cost,
      shelf_stock,back_stock,quantity_on_hand,lookup_status,lookup_sources,rev,updated_at,created_at)
    VALUES('produce','${CODE}','Test Apples','Brand','V1','Produce','1 LB',2.50,1.00,
      4,6,10,'found','test',1,'2026-12-18T00:00:00Z','2026-12-01T00:00:00Z');
    INSERT INTO expirations(upc,expiration_date,quantity,location,entry_mode,thrown_away,
      recorded_at,updated_at,deleted) VALUES
      ('${CODE}','2026-12-25',10,'shelf','delivery',1,'2026-12-18T00:00:00Z','2026-12-19T12:00:00Z',0);
    INSERT INTO copos_daily_movements(period_start,period_end,canonical_key,item_code,
      description,qty_sold,qty_spoiled,source_file,imported_at)
    VALUES('2026-12-18','2026-12-18','${CODE}','${CODE}','Test Apples',9,0,'test','2026-12-19T00:00:00Z');
  `);
  COPOS_DB.exec(`
    INSERT INTO copos_categories(code,description,food_item,random_weight,margin)
      VALUES('PROD','Produce','Y','N',33);
    INSERT INTO copos_items(code,description,department,category_code,brand_code,vendor_code,
      vendor_sku,unit_cost,unit_srp,margin,pack_size,item_units,food_item,random_weight,
      qty_on_hand,reorder_level,active,sales_6mo,alt_code)
      VALUES('${CODE}','Test Apples','1','PROD','Brand','V1','SKU1',1.00,2.50,60,
      '1 LB','EA','Y','N',10,2,'Y',10,'');
    INSERT INTO copos_sales_headers(txn_type,sale_date,txn_no,register_no,void_flag,tender)
      VALUES('S','2026-12-19',1,'1','','cash');
    INSERT INTO copos_sales_lines(txn_type,sale_date,txn_no,line_no,register_no,item_code,
      qty,price_used,extension) VALUES('S','2026-12-19',1,1,'1','${CODE}',2,2.50,5.00);
  `);
  return { DB, COPOS_DB, STORE_TZ: "America/New_York", _d1: DB, _copos: COPOS_DB };
}

test("daily close source builds 3.21 movement rows from CoPOS COPOS_DB sales", async () => {
  const env = setupEnv();
  const res = await handleDailyCloseSource(env, new URL(
    "https://x.test/api/copos/bridge/daily-close/source?from=2026-12-19&to=2026-12-19"), ADMIN);
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.source, "copos-db");
  assert.equal(data.from_date, "2026-12-19");
  assert.equal(data.to_date, "2026-12-19");
  assert.equal(data.rows.length, 1);
  assert.equal(data.rows[0].code, CODE);
  assert.equal(Number(data.rows[0].qty_sold), 2);
  assert.equal(Number(data.rows[0].qty_spoiled), 0);
  assert.equal(data.totals.qty_sold, 2);
  assert.equal(data.metadata.from_date, "2026-12-19");
  assert.match(data.source_file, /copos-db:2026-12-19/);
  const unauth = await handleDailyCloseSource(env, new URL("https://x.test/x"), null);
  assert.equal(unauth.status, 401);
  const bad = await handleDailyCloseSource(env, new URL("https://x.test/x?from=nope"), ADMIN);
  assert.equal(bad.status, 400);
});

test("daily close preview uses source rows, exposes negative-safe stock target and spoil reconciliation", async () => {
  const env = setupEnv();
  const source = await buildCoposDailyMovementRows(env, "2026-12-19", "2026-12-19");
  const request = new Request("https://x.test/api/copos/bridge/import/daily-movement/preview", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({
      period_start: source.from_date, period_end: source.to_date,
      metadata: source.metadata, totals: source.totals, source_file: source.source_file,
      rows: source.rows, db_slugs: ["produce"], add_new_default: true, source: "copos-db",
    }),
  });
  const res = await handleDailyMovementPreview(request, env, ADMIN);
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.totals.matched, 1);
  assert.equal(data.totals.updates, 1);
  const entry = data.entries[0];
  // shelf 4 -> deduct 2 from shelf first => shelf 2, back 6; inventory total 8.
  assert.equal(entry.current_qty, 10);
  assert.equal(entry.target_qty, 8);
  assert.equal(entry.current_shelf, 4);
  assert.equal(entry.target_shelf, 2);
  assert.equal(entry.target_back, 6);
  assert.equal(data.source, "copos-db");
  const rec = data.spoilage_reconciliation;
  assert.ok(rec);
  assert.equal(rec.available, true);
  assert.equal(rec.summary.spoilage_tracker_units, 1);
  assert.equal(rec.summary.copos_higher, 0);
  assert.equal(rec.summary.spoilage_tracker_higher, 1);
  assert.equal(rec.rows[0].status, "spoilage_tracker_higher");
});

test("daily close spoil reconciliation flags CoPOS Qty Spoiled missing from Spoilage Tracker", async () => {
  const env = setupEnv();
  env._d1.exec("UPDATE expirations SET thrown_away = 0, updated_at = '2026-12-18T00:00:00Z'");
  const request = new Request("https://x.test/api/copos/bridge/import/daily-movement/preview", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({
      period_start: "2026-12-19", period_end: "2026-12-19", db_slugs: ["produce"],
      rows: [{ code: CODE, description: "Test Apples", qty_sold: "1", qty_spoiled: "2" }],
      metadata: { from_date: "2026-12-19", to_date: "2026-12-19" }, totals: {},
    }),
  });
  const data = await (await handleDailyMovementPreview(request, env, ADMIN)).json();
  assert.equal(data.spoilage_reconciliation.summary.copos_units, 2);
  assert.equal(data.spoilage_reconciliation.summary.copos_higher, 1);
  assert.equal(data.spoilage_reconciliation.rows[0].difference, 2);
});

test("sell-by risk handler combines CoPOS velocity, inventory stock and spoilage lots", async () => {
  const env = setupEnv();
  const url = new URL("https://x.test/api/copos/bridge/sell-by-risk?days=14&today=2026-12-19&limit=100");
  const res = await handleBridgeSellByRisk(env, url, ADMIN);
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.ok, true);
  assert.equal(data.summary.today, "2026-12-19");
  assert.equal(data.summary.window_days, 14);
  assert.equal(data.summary.items_evaluated, 1);
  assert.equal(data.summary.expired_items, 0);
  assert.equal(data.summary.expiring_items, 1);
  assert.equal(data.summary.risk_counts.high, 1);
  assert.equal(data.rows.length, 1);
  const row = data.rows[0];
  assert.equal(row.upc, CODE);
  assert.equal(row.risk, "high");
  assert.equal(row.days_left, 6);
  assert.equal(row.earliest_expiry, "2026-12-25");
  assert.equal(row.on_hand, 10);
  assert.equal(row.shelf_stock, 4);
  assert.equal(row.back_stock, 6);
  assert.equal(row.spoilage_remaining, 9);
  assert.equal(row.risk_units, 7);
  assert.equal(row.match_method, "code");
  assert.equal(data.sources.recent_daily_products, 1);
  const unauth = await handleBridgeSellByRisk(env, url, null);
  assert.equal(unauth.status, 401);
});

test("pure sell-by risk scoring types: expired critical, PLU alias, reorder and no-sales stock", () => {
  const result = scoreSellByRisk({
    today: "2026-12-19", windowDays: 14, limit: 100,
    products: [
      { upc: "000000506670", title: "Apricot Preserves", db_slug: "grocery",
        quantity_on_hand: 10, shelf_stock: 10, back_stock: 0, srp: 2, cost: 1 },
      { upc: "111111111111", title: "Dead Stock", db_slug: "grocery",
        quantity_on_hand: 5, shelf_stock: 5, back_stock: 0 },
      { upc: "222222222222", title: "Empty Milk", db_slug: "dairy",
        quantity_on_hand: 0, shelf_stock: 0, back_stock: 0 },
    ],
    coposItems: [
      { code: "50667", description: "Apricot Preserves", sales_6mo: 18, unit_cost: 1, unit_srp: 2, active: "Y" },
      { code: "222222222222", description: "Empty Milk", sales_6mo: 180, active: "Y" },
    ],
    spoilageRows: [
      { upc: "000000506670", expiration_date: "2026-12-29", quantity: 10, thrown_away: 0, location: "shelf" },
      { upc: "111111111111", expiration_date: "2026-12-10", quantity: 5, thrown_away: 0, location: "shelf" },
      // Markers, deleted rows and zero-remaining lots are not active spoilage lots.
      { upc: "000000506670", expiration_date: "2026-12-29", quantity: 3, thrown_away: 3, location: "shelf", entry_mode: "spoilage" },
      { upc: "000000506670", expiration_date: "2026-12-29", quantity: 2, thrown_away: 0, location: "shelf", deleted: 1 },
      { upc: "000000506670", expiration_date: "2026-12-29", quantity: 4, thrown_away: 4, location: "shelf" },
    ],
    recentSales: {},
  });
  const byUpc = Object.fromEntries(result.rows.map((r) => [r.upc, r]));
  assert.equal(byUpc["000000506670"].match_method, "plu_suffix");
  assert.equal(byUpc["000000506670"].risk, "high");
  assert.equal(byUpc["111111111111"].risk, "critical");
  assert.equal(byUpc["111111111111"].days_left, -9);
  assert.equal(byUpc["222222222222"].reorder_needed, true);
  assert.equal(byUpc["222222222222"].action, "Out of stock — reorder");
  assert.equal(result.summary.risk_counts.critical, 1);
  assert.equal(result.summary.risk_counts.high, 1);
  assert.equal(result.summary.expired_items, 1);
  assert.equal(result.summary.spoilage_lots, 2);
});


test("bridge web UI exposes Daily Close + Sell-By Risk tabs and SW caches sell_by", async () => {
  const root = path.join(HERE, "..");
  const html = fs.readFileSync(path.join(root, "public/co-pos/bridge/index.html"), "utf8");
  const app = fs.readFileSync(path.join(root, "public/co-pos/bridge/app.js"), "utf8");
  const sw = fs.readFileSync(path.join(root, "public/sw.js"), "utf8");
  for (const id of ["tabDailyClose", "dailyClosePanel", "previewDailyCloseBtn", "applyDailyCloseBtn",
    "dailyCloseReconcileWrap", "dailyCloseHistoryWrap", "tabSellBy", "sellByRiskPanel",
    "refreshSellByBtn", "sellByDays", "sellByTableWrap"]) {
    assert.ok(html.includes(`id="${id}"`), id);
  }
  for (const fn of ["previewDailyClose", "applyDailyClose", "loadDailyCloseHistory",
    "renderReconciliationHtml", "renderSellByRisk", "refreshSellByRisk"]) {
    assert.ok(app.includes(`function ${fn}`), fn);
  }
  assert.match(sw, /const CACHE_NAME = "spoilage-tracker-shell-v[0-9]+"/);
  assert.ok(sw.includes("/co-pos/lib/sell_by.js"));
});
