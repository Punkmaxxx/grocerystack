import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";

import { handleCountsSource, handleCountsReconcile, handleCountsExport } from "../src/count_reconcile.js";
import { handleBridgePriceSync, handleBridgePriceSyncExport } from "../src/price_sync.js";
import { handleBridgeImportCounts } from "../src/copos_bridge.js";
import { parseCountsText, parsePricingText } from "../public/co-pos/lib/format.js";
import { buildCountReconciliation } from "../public/co-pos/lib/counts_reconcile.js";
import { scorePriceSync } from "../public/co-pos/lib/price_sync.js";
import { permissionsFor } from "../src/util.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CODE = "999000111001";
const ADMIN = { id: 1, username: "admin", display_name: "Admin", role: "admin",
  permissions: permissionsFor("admin") };

function makeD1() {
  const db = new DatabaseSync(":memory:");
  return {
    prepare(sql) {
      const stmt = db.prepare(sql);
      const api = { _p: [], bind(...args) { api._p = args; return api; },
        async first() { const r = stmt.get(...api._p); return r ? { ...r } : null; },
        async all() { return { results: (stmt.all(...api._p) || []).map((r) => ({ ...r })) }; },
        async run() { const r = stmt.run(...api._p); return { success: true, meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) } }; } };
      return api;
    },
    async batch(stmts) { const out = []; for (const s of stmts) out.push(await s.run()); return out; },
    exec(sql) { db.exec(sql); },
    _db: db,
  };
}
function setupEnv() {
  const DB = makeD1(), COPOS_DB = makeD1();
  COPOS_DB.exec(fs.readFileSync(path.join(HERE, "../migrations/0010_copos.sql"), "utf8"));
  DB.exec(`
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    INSERT INTO meta(key,value) VALUES('sync_rev','1');
    CREATE TABLE activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT,
      device TEXT, action TEXT, db_slug TEXT, target TEXT, detail TEXT);
    CREATE TABLE inventory_databases (slug TEXT PRIMARY KEY, label TEXT, sort_order INTEGER DEFAULT 0,
      created_at TEXT, updated_at TEXT, rev INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0);
    CREATE TABLE inventory_categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, deleted INTEGER DEFAULT 0);
    CREATE TABLE inventory_products (db_slug TEXT, upc TEXT, title TEXT, brand TEXT, vendor TEXT, description TEXT,
      category TEXT, gpc_category TEXT, size TEXT, image_url TEXT, srp REAL, cost REAL,
      shelf_stock INTEGER DEFAULT 0, back_stock INTEGER DEFAULT 0, quantity_on_hand INTEGER DEFAULT 0,
      lookup_status TEXT, lookup_sources TEXT, rev INTEGER DEFAULT 0, updated_at TEXT,
      updated_by TEXT, created_at TEXT, field_updates TEXT DEFAULT '{}', deleted INTEGER DEFAULT 0);
    CREATE TABLE expirations (id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT, expiration_date TEXT,
      quantity INTEGER DEFAULT 0, source_db TEXT DEFAULT '', recorded_at TEXT, updated_at TEXT,
      location TEXT DEFAULT 'backstock', entry_mode TEXT DEFAULT 'delivery', thrown_away INTEGER DEFAULT 0,
      note TEXT DEFAULT '', client_key TEXT, deleted INTEGER DEFAULT 0, deleted_at TEXT DEFAULT '',
      created_by TEXT DEFAULT '', updated_by TEXT DEFAULT '', field_updates TEXT DEFAULT '{}',
      rev INTEGER DEFAULT 1, short_dated INTEGER DEFAULT 0);
    INSERT INTO inventory_databases(slug,label,sort_order,created_at,updated_at,deleted) VALUES
      ('produce','Produce',0,'2026-12-01T00:00:00Z','2026-12-01T00:00:00Z',0);
    INSERT INTO inventory_products(db_slug,upc,title,brand,vendor,category,size,srp,cost,
      shelf_stock,back_stock,quantity_on_hand,lookup_status,lookup_sources,rev,updated_at,created_at)
    VALUES('produce','${CODE}','Test Apples','Brand','V1','Produce','1 LB',2.50,1.00,
      4,6,10,'found','test',1,'2026-12-18T00:00:00Z','2026-12-01T00:00:00Z');
    INSERT INTO expirations(upc,expiration_date,quantity,location,entry_mode,thrown_away,
      recorded_at,updated_at,deleted,client_key) VALUES
      ('${CODE}','2026-12-25',10,'shelf','delivery',1,'2026-12-18T00:00:00Z','2026-12-19T12:00:00Z',0,'lot-1');
  `);
  COPOS_DB.exec(`
    INSERT INTO copos_categories(code,description,food_item,random_weight,margin)
      VALUES('PROD','Produce','Y','N',33);
    INSERT INTO copos_items(code,description,department,category_code,brand_code,vendor_code,
      vendor_sku,unit_cost,unit_srp,margin,pack_size,item_units,food_item,random_weight,
      qty_on_hand,reorder_level,active,sales_6mo,alt_code,sale_price,sale_starts,sale_ends)
      VALUES('${CODE}','Test Apples','1','PROD','Brand','V1','SKU1',2.00,3.50,60,
      '1 LB','EA','Y','N',10,2,'Y',10,'',1.99,'2026-12-01','2026-12-10');
    INSERT INTO copos_counts(count_month,code,qty,description,imported_at)
      VALUES('202612','${CODE}',8,'Test Apples','2026-12-20T00:00:00Z');
  `);
  return { DB, COPOS_DB, STORE_TZ: "America/New_York", _d1: DB };
}

test("counts source/reconcile/export endpoints and variance-reason gated apply", async () => {
  const env = setupEnv();
  const src = await handleCountsSource(env, new URL("https://x.test/api/copos/bridge/counts/source?month=202612"), ADMIN);
  assert.equal(src.status, 200);
  const srcData = await src.json();
  assert.equal(srcData.month, "202612");
  assert.equal(srcData.rows.length, 1);
  assert.equal(srcData.rows[0].code, CODE);
  assert.equal(srcData.rows[0].quantity, 8);

  const recReq = new Request("https://x.test/api/copos/bridge/counts/reconcile", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ month: "202612", db_slugs: ["produce"], rows: srcData.rows }),
  });
  const rec = await (await handleCountsReconcile(recReq, env, ADMIN)).json();
  assert.equal(rec.ok, true);
  assert.equal(rec.summary.matched, 1);
  assert.equal(rec.summary.variance_rows, 1);
  assert.equal(rec.summary.variance_short, 1);
  assert.equal(rec.summary.missing_reason, 1);
  assert.equal(rec.summary.spoilage_mismatches, 1);
  const e = rec.entries[0];
  assert.equal(e.current_qty, 10);
  assert.equal(e.counted_qty, 8);
  assert.equal(e.variance, -2);
  assert.equal(e.variance_direction, "short");
  assert.equal(e.spoilage_shelf, 9);
  assert.equal(e.spoilage_total, 9);
  assert.equal(e.spoilage_mismatch, true);
  assert.equal(e.reason_required, true);

  // Missing reason is rejected by the apply handler.
  const applyReq = (body) => new Request("https://x.test/api/copos/bridge/import/counts", {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  const missing = await handleBridgeImportCounts(applyReq({
    month: "202612", rows: srcData.rows, db_slugs: ["produce"], enforce_reasons: true, reasons: {},
  }), env, ADMIN);
  assert.equal(missing.status, 400);
  const missingText = await missing.json();
  assert.match(missingText.error?.message || JSON.stringify(missingText), /reason required/i);

  const applied = await handleBridgeImportCounts(applyReq({
    month: "202612", rows: srcData.rows, db_slugs: ["produce"], enforce_reasons: true,
    reasons: { [CODE]: "spoilage_waste" },
  }), env, ADMIN);
  assert.equal(applied.status, 200);
  const appliedData = await applied.json();
  assert.equal(appliedData.updated, 1);
  assert.equal(appliedData.spoilage_reconciled, 1);
  const prod = env._d1._db.prepare("SELECT quantity_on_hand,shelf_stock,back_stock FROM inventory_products WHERE upc=?").get(CODE);
  assert.equal(prod.quantity_on_hand, 8);
  assert.equal(prod.shelf_stock, 2);
  assert.equal(prod.back_stock, 6);
  const lots = env._d1._db.prepare("SELECT location, quantity, thrown_away FROM expirations WHERE upc=? ORDER BY location").all(CODE);
  assert.equal(lots.reduce((s, r) => s + Math.max(0, Number(r.quantity) - Number(r.thrown_away)), 0), 8);
  const shelfLot = lots.find((r) => r.location === "shelf");
  assert.equal(Math.max(0, shelfLot.quantity - shelfLot.thrown_away), 2);
  const backLot = lots.find((r) => r.location === "backstock");
  assert.ok(backLot && Math.max(0, backLot.quantity - backLot.thrown_away) === 6);

  const exp = await handleCountsExport(env, new URL("https://x.test/api/copos/bridge/counts/export?month=202612&db_slugs=produce"), ADMIN);
  assert.equal(exp.status, 200);
  const expData = await exp.json();
  assert.equal(expData.filename, "IN202612.TXT");
  assert.equal(expData.summary.rows, 1);
  const parsed = parseCountsText(expData.text);
  assert.equal(parsed.length, 1);
  assert.equal(parsed[0].code, CODE);
  assert.equal(Number(parsed[0].quantity), 8);
});

test("price sync reports drift + expired sale window and exports IPTMP001 from local prices", async () => {
  const env = setupEnv();
  const res = await handleBridgePriceSync(env, new URL(
    "https://x.test/api/copos/bridge/price-sync?today=2026-12-20"), ADMIN);
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.ok, true);
  assert.equal(data.summary.matched, 1);
  assert.equal(data.summary.mismatch_rows, 1);
  assert.equal(data.summary.srp_mismatch, 1);
  assert.equal(data.summary.cost_mismatch, 1);
  assert.equal(data.summary.sale_expired_rows, 1);
  const row = data.rows[0];
  assert.equal(row.upc, CODE);
  assert.equal(row.srp_local, 2.5);
  assert.equal(row.srp_copos, 3.5);
  assert.equal(row.srp_delta, 1);
  assert.equal(row.cost_local, 1);
  assert.equal(row.cost_copos, 2);
  assert.equal(row.sale_issue, "sale_expired");
  assert.equal(row.can_pull_copos, true);
  assert.equal(row.can_push_local, true);

  // An active sale window on the same item isn't flagged as expired.
  const activeRes = await handleBridgePriceSync(env, new URL(
    "https://x.test/api/copos/bridge/price-sync?today=2026-12-05"), ADMIN);
  const activeData = await activeRes.json();
  assert.equal(activeData.summary.sale_expired_rows, 0);
  assert.equal(activeData.summary.sale_active_rows, 1);

  // Make local higher than CoPOS -> local_to_copos export includes the item.
  env._d1._db.exec(`UPDATE inventory_products SET srp=5.00, cost=3.00 WHERE upc='${CODE}'`);
  const exported = await handleBridgePriceSyncExport(env, new URL(
    "https://x.test/api/copos/bridge/price-sync/export?direction=local_to_copos&today=2026-12-20"), ADMIN);
  assert.equal(exported.status, 200);
  const exp = await exported.json();
  assert.equal(exp.filename, "IPTMP001.TXT");
  assert.equal(exp.summary.rows, 1);
  const pricing = parsePricingText(exp.text);
  assert.equal(pricing.length, 1);
  assert.equal(pricing[0].code, CODE);
  assert.equal(Number(pricing[0].unit_srp), 5);
  assert.equal(Number(pricing[0].unit_cost), 3);
});

test("pure price-sync and count reconciliation helpers flag PLU and missing reasons", () => {
  const catalog = {
    databases: [{ slug: "grocery", label: "Grocery" }],
    products: [{ db_slug: "grocery", source_db: "Grocery", source_slug: "grocery",
      upc: "000000506670", title: "Apricot Preserves", srp: 2, cost: 1, quantity_on_hand: 5,
      shelf_stock: 5, back_stock: 0 }],
  };
  const price = scorePriceSync(catalog, [
    { code: "50667", description: "Apricot Preserves", unit_srp: 2, unit_cost: 1, active: "Y" },
  ], { today: "2026-12-20" });
  assert.equal(price.summary.matched, 1);
  assert.equal(price.summary.clean, 1);
  assert.equal(price.rows.length, 0);

  const rec = buildCountReconciliation([{ code: "000000506670", quantity: 3 }], catalog, {
    month: "202612",
    spoilageRows: [{ upc: "000000506670", expiration_date: "2026-12-25", quantity: 5,
      thrown_away: 0, location: "shelf", entry_mode: "delivery" }],
    reasons: {},
  });
  assert.equal(rec.entries[0].status, "variance");
  assert.equal(rec.entries[0].variance, -2);
  assert.equal(rec.entries[0].spoilage_total, 5);
  assert.equal(rec.entries[0].spoilage_mismatch, false);
  assert.equal(rec.summary.missing_reason, 1);
  assert.equal(rec.summary.ready_to_apply, false);
  const withReason = buildCountReconciliation([{ code: "000000506670", quantity: 3 }], catalog, {
    month: "202612", spoilageRows: [], reasons: { "000000506670": "count_error" },
  });
  assert.equal(withReason.summary.missing_reason, 0);
  assert.equal(withReason.summary.ready_to_apply, true);
});


test("bridge web UI exposes Counts + Price Sync tabs and SW cache bump", async () => {
  const root = path.join(HERE, "..");
  const html = fs.readFileSync(path.join(root, "public/co-pos/bridge/index.html"), "utf8");
  const app = fs.readFileSync(path.join(root, "public/co-pos/bridge/app.js"), "utf8");
  const sw = fs.readFileSync(path.join(root, "public/sw.js"), "utf8");
  for (const id of ["tabCounts", "countsReconcilePanel", "countMonth", "countSourceBtn",
    "countFileInput", "previewCountReconcileBtn", "applyCountReconcileBtn", "exportCountsBtn",
    "countsReconcileSummary", "countsReconcileTableWrap", "tabPriceSync", "priceSyncPanel",
    "refreshPriceSyncBtn", "priceBatchBtn", "priceExportBtn", "priceSyncSummary",
    "priceSyncTableWrap"]) {
    assert.ok(html.includes(`id="${id}"`), id);
  }
  for (const fn of ["loadCountSource", "handleCountFile", "previewCountReconcile",
    "applyCountReconcile", "exportCounts", "refreshPriceSync", "createPriceBatchFromSync",
    "downloadPricePushFile"]) {
    assert.ok(app.includes(`function ${fn}`), fn);
  }
  assert.match(sw, /const CACHE_NAME = "spoilage-tracker-shell-v[0-9]+"/);
});


test("architecture guardrail: CoPOS QOH is reference only, not checked by default in import UI", () => {
  const root = path.join(HERE, "..");
  const html = fs.readFileSync(path.join(root, "public/co-pos/bridge/index.html"), "utf8");
  const qtyLine = html.split("\n").find((l) => l.includes('data-field="qty_on_hand"'));
  assert.ok(qtyLine);
  assert.ok(!/data-field="qty_on_hand"\s+checked/.test(qtyLine), "Qty (CoPOS QOH) must be unchecked by default");
  assert.match(qtyLine, /reference only/i);
  assert.match(html, /Barcode Inventory is the real-world count source of truth/);
  assert.match(html, /CoPOS has no working inventory/);
});
