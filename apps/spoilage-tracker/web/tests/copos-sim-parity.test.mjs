import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";

import {
  handleSimSale, handleSimReport, handleSimExport, handleSimImportSale,
  handleSimImportLocations, handleSimMergeItems, handleSimMergeCategories,
  handleSimReplaceText, handleSimDepartments, handleSimBackup,
} from "../src/copos_sim.js";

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

function setupEnv() {
  const d1 = makeD1();
  d1.exec(fs.readFileSync(path.join(HERE, "../migrations/0010_copos.sql"), "utf8"));
  d1.exec(`
    CREATE TABLE activity_log (
      id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT,
      device TEXT, action TEXT, db_slug TEXT, target TEXT, detail TEXT
    );
    INSERT INTO copos_items(code, description, department, category_code, brand_code, vendor_code,
      vendor_sku, unit_cost, unit_srp, qty_on_hand, active, item_int, taxable, discountable,
      food_item, random_weight, item_units, pack_size, receipt_desc, rev)
    VALUES
      ('012000161001', 'Cheerios Old', '1', 'CAT1', 'B1', 'V1', 'SKU-CH', 3.25, 5.99, 10, 'Y', 101, 'Y', 'Y', 'Y', 'N', 'EA', '12 OZ', 'CHEER', 1),
      ('036000291452', 'Milk Old', '1', 'CAT2', 'B2', 'V2', 'SKU-MK', 0, 4.99, 5, 'Y', 102, 'Y', 'Y', 'Y', 'N', 'EA', '1 GAL', 'MILK', 1),
      ('099999999999', 'Missing Cost Item', '2', 'CAT2', 'B3', 'V3', 'SKU-MC', NULL, 2.99, 1, 'Y', 103, 'Y', 'Y', 'Y', 'N', 'EA', '', '', 1);
    INSERT INTO copos_categories(code, description, food_item, random_weight, category_int)
    VALUES ('CAT1', 'Category One', 'Y', 'N', 1), ('CAT2', 'Category Two', 'Y', 'N', 2);
    INSERT INTO copos_counts(count_month, code, qty, description)
    VALUES ('2026-12', '012000161001', 4, 'Cheerios Old'), ('2026-12', '036000291452', 3, 'Milk Old');
  `);
  return { DB: d1, COPOS_DB: d1, STORE_TZ: "America/New_York", _d1: d1 };
}

const ADMIN = {
  username: "admin", display_name: "Admin", role: "admin",
  permissions: { canWriteInventory: true, canDeleteInventory: true, canManageDatabases: true, canRead: true },
};
const READONLY = { username: "ro", display_name: "RO", role: "staff", permissions: { canRead: true } };

function req(body) {
  return new Request("https://x.test/api/copos/sim", {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
}

test("web simulator report parity: movement, returns, missing-cost, on-sale", async () => {
  const env = setupEnv();
  const sale = await handleSimSale(req({
    txn_type: "S", sale_date: "2026-12-28", tender: "cash",
    lines: [{ code: "012000161001", qty: 2 }],
  }), env, ADMIN);
  assert.equal(sale.status, 201);
  const ret = await handleSimSale(req({
    txn_type: "R", sale_date: "2026-12-28", tender: "cash",
    lines: [{ code: "012000161001", qty: 1 }],
  }), env, ADMIN);
  assert.equal(ret.status, 201);

  const url = (kind, extra = "") => new URL(`https://x.test/api/copos/sim/report?kind=${kind}&source=copos&from=2026-12-28&to=2026-12-28${extra}`);
  const movement = await (await handleSimReport(env, url("movement"))).json();
  assert.equal(movement.kind, "movement");
  const cheerios = movement.rows.find((r) => r.item_code === "012000161001");
  assert.ok(cheerios);
  assert.equal(Number(cheerios.sold_6mo), 1, "movement sales are net of returns");
  assert.equal(cheerios.cost, 3.25);

  const returns = await (await handleSimReport(env, url("returns"))).json();
  assert.equal(returns.rows.length, 1);
  assert.equal(returns.rows[0].item_code, "012000161001");
  assert.equal(Number(returns.rows[0].qty), 1);

  const missing = await (await handleSimReport(env, url("missing-cost"))).json();
  assert.deepEqual(missing.rows.map((r) => r.item_code).sort(), ["036000291452", "099999999999"]);
  assert.equal(missing.rows.some((r) => r.item_code === "012000161001"), false);

  env._d1.exec(`UPDATE copos_items SET sale_price = 4.49, sale_starts = '2026-12-01', sale_ends = '2026-12-31' WHERE code = '012000161001';
                UPDATE copos_items SET sale_price = 3.99, sale_starts = '2026-11-01', sale_ends = '2026-11-30' WHERE code = '036000291452';`);
  const onSale = await (await handleSimReport(env, url("on-sale"))).json();
  assert.equal(onSale.rows.length, 2);
  const active = onSale.rows.find((r) => r.item_code === "012000161001");
  assert.equal(active.active_sale, "YES");
  assert.equal(onSale.rows.find((r) => r.item_code === "036000291452").active_sale, "no");
});

test("web simulator export parity: movement and TLOG files", async () => {
  const env = setupEnv();
  const sale = await handleSimSale(req({
    txn_type: "S", sale_date: "2026-12-28", tender: "cash",
    lines: [{ code: "012000161001", qty: 2 }],
  }), env, ADMIN);
  assert.equal(sale.status, 201);

  const reqFor = (kind, extra = "") => new Request(`https://x.test/api/copos/sim/export?kind=${kind}&source=copos${extra}`);
  const movementUrl = new URL("https://x.test/api/copos/sim/export?kind=movement&source=copos");
  const mv = await handleSimExport(reqFor("movement"), env, movementUrl, ADMIN);
  assert.equal(mv.status, 200);
  assert.match(mv.headers.get("content-disposition") || "", /MOVEMENT\.TXT/);
  const mvText = await mv.text();
  assert.match(mvText, /Cheerios Old/);
  assert.match(mvText, /012000161001/);
  assert.match(mvText.split("\n")[0], /sold|6/i);

  const tlogUrl = new URL("https://x.test/api/copos/sim/export?kind=tlog&source=copos&date=2026-12-28");
  const tlog = await handleSimExport(reqFor("tlog", "&date=2026-12-28"), env, tlogUrl, ADMIN);
  assert.equal(tlog.status, 200);
  assert.match(tlog.headers.get("content-disposition") || "", /tx122826\.txt/i);
  const tlogText = await tlog.text();
  assert.match(tlogText, /^S\tH/m);
  assert.match(tlogText, /^S\tL/m);

  const appTlogUrl = new URL("https://x.test/api/copos/sim/export?kind=tlog&source=app");
  const blocked = await handleSimExport(reqFor("tlog"), env, appTlogUrl, ADMIN);
  assert.equal(blocked.status, 403);
});

test("web simulator import parity: sale files and locations", async () => {
  const env = setupEnv();
  const saleRes = await handleSimImportSale(req({
    rows: [{
      code: "012000161001", vendor_sku: "", sale_price: 4.25, sale_cost: 2.75,
      starts_on: "12/01/2026", ends_on: "12/31/2026", qty_case: 12,
    }],
  }), env, ADMIN);
  assert.equal(saleRes.status, 200);
  const saleJson = await saleRes.json();
  assert.deepEqual({ parsed: saleJson.parsed, matched: saleJson.matched }, { parsed: 1, matched: 1 });
  const updated = await env.COPOS_DB.prepare("SELECT sale_price, sale_cost, sale_starts, sale_ends, qty_case FROM copos_items WHERE code = '012000161001'").first();
  assert.equal(updated.sale_price, 4.25);
  assert.equal(updated.sale_cost, 2.75);
  assert.equal(updated.sale_starts, "2026-12-01");
  assert.equal(updated.sale_ends, "2026-12-31");
  assert.equal(updated.qty_case, 12);

  const locRes = await handleSimImportLocations(req({
    rows: [{ code: "A1", description: "Aisle 1", linear_feet: 12.5 }, { code: "B2", description: "Aisle 2", linear_feet: 8 }],
  }), env, ADMIN);
  assert.equal(locRes.status, 200);
  const locJson = await locRes.json();
  assert.equal(locJson.stored, 2);
  const loc = await env.COPOS_DB.prepare("SELECT description, linear_feet FROM copos_locations WHERE location_code = 'A1'").first();
  assert.equal(loc.description, "Aisle 1");
  assert.equal(loc.linear_feet, 12.5);

  const roSale = await handleSimImportSale(req({ rows: [{ code: "012000161001", sale_price: 1 }] }), env, READONLY);
  assert.equal(roSale.status, 403);
  const roLoc = await handleSimImportLocations(req({ rows: [{ code: "Z9" }] }), env, READONLY);
  assert.equal(roLoc.status, 403);
});

test("web simulator merge items/categories, replace text, departments and backup", async () => {
  const env = setupEnv();
  const sale = await handleSimSale(req({
    txn_type: "S", sale_date: "2026-12-28", tender: "cash",
    lines: [{ code: "036000291452", qty: 1 }],
  }), env, ADMIN);
  assert.equal(sale.status, 201);

  const mergeItems = await handleSimMergeItems(req({ source_code: "036000291452", target_code: "012000161001" }), env, ADMIN);
  assert.equal(mergeItems.status, 200);
  const mj = await mergeItems.json();
  assert.equal(mj.source, "036000291452");
  assert.equal(mj.target, "012000161001");
  assert.ok(mj.sales_lines_moved >= 1);
  assert.equal(await env.COPOS_DB.prepare("SELECT code FROM copos_items WHERE code = '036000291452'").first(), null);
  assert.ok(await env.COPOS_DB.prepare("SELECT code FROM copos_items WHERE code = '012000161001'").first());
  const movedLine = await env.COPOS_DB.prepare("SELECT item_code FROM copos_sales_lines WHERE item_code = '012000161001'").first();
  assert.equal(movedLine.item_code, "012000161001");
  const mergedCount = await env.COPOS_DB.prepare("SELECT qty FROM copos_counts WHERE count_month = '2026-12' AND code = '012000161001'").first();
  assert.equal(Number(mergedCount.qty), 7);
  assert.equal(await env.COPOS_DB.prepare("SELECT code FROM copos_counts WHERE code = '036000291452'").first(), null);

  const mergeCats = await handleSimMergeCategories(req({ source_code: "CAT2", target_code: "CAT1" }), env, ADMIN);
  assert.equal(mergeCats.status, 200);
  const catRows = await env.COPOS_DB.prepare("SELECT DISTINCT category_code FROM copos_items").all();
  assert.deepEqual(catRows.results.map((r) => r.category_code), ["CAT1"]);
  assert.equal(await env.COPOS_DB.prepare("SELECT code FROM copos_categories WHERE code = 'CAT2'").first(), null);

  const replace = await handleSimReplaceText(req({
    search: "old", replace: "New", fields: ["description", "receipt_desc", "pack_size"],
  }), env, ADMIN);
  assert.equal(replace.status, 200);
  const rj = await replace.json();
  assert.ok(rj.changed >= 1);
  const row = await env.COPOS_DB.prepare("SELECT description, receipt_desc FROM copos_items WHERE code = '012000161001'").first();
  assert.equal(row.description, "Cheerios New");
  assert.equal(row.receipt_desc, "CHEER");

  // Regex metacharacters are treated literally.
  const literal = await handleSimReplaceText(req({ search: "Cheerios New", replace: "Cheerios [New]", fields: ["description"] }), env, ADMIN);
  assert.equal(literal.status, 200);
  assert.equal((await literal.json()).changed, 1);
  assert.equal((await env.COPOS_DB.prepare("SELECT description FROM copos_items WHERE code = '012000161001'").first()).description, "Cheerios [New]");

  const depts = await (await handleSimDepartments(env, new URL("https://x.test/api/copos/sim/departments?source=copos"))).json();
  assert.equal(depts.rows.length, 2);
  assert.ok(depts.rows.find((r) => r.department === "1" && Number(r.n) === 1));

  const backup = await handleSimBackup(env, ADMIN);
  assert.equal(backup.status, 200);
  const bj = await backup.json();
  assert.equal(bj.kind, "copos-sim-backup");
  assert.ok(Array.isArray(bj.items) && bj.items.length >= 2);
  assert.ok(Array.isArray(bj.sales_lines) && bj.sales_lines.length >= 1);
  assert.equal((await handleSimBackup(env, READONLY)).status, 403);
  assert.equal((await handleSimMergeItems(req({ source_code: "012000161001", target_code: "099999999999" }), env, READONLY)).status, 403);
  assert.equal((await handleSimMergeCategories(req({ source_code: "CAT1", target_code: "CAT1" }), env, ADMIN)).status, 400);
});


test("web simulator 3.21 daily movement report/export and app-mode guard", async () => {
  const env = setupEnv();
  const sale = await handleSimSale(req({
    txn_type: "S", sale_date: "2026-12-28", tender: "cash",
    lines: [{ code: "012000161001", qty: 2 }],
  }), env, ADMIN);
  assert.equal(sale.status, 201);
  const report = await (await handleSimReport(env, new URL(
    "https://x.test/api/copos/sim/report?kind=daily&source=copos&from=2026-12-28&to=2026-12-28"))).json();
  assert.equal(report.kind, "daily");
  assert.equal(report.rows.length, 1);
  assert.equal(report.rows[0].item_code, "012000161001");
  assert.equal(Number(report.rows[0].qty_sold), 2);
  assert.equal(Number(report.rows[0].qty_spoiled), 0);

  const exportUrl = new URL("https://x.test/api/copos/sim/export?kind=daily&source=copos&from=2026-12-28&to=2026-12-28");
  const exportReq = new Request(exportUrl.toString());
  const daily = await handleSimExport(exportReq, env, exportUrl, ADMIN);
  assert.equal(daily.status, 200);
  assert.match(daily.headers.get("content-disposition") || "", /DAILYMOVEMENT\.TXT/);
  const text = await daily.text();
  assert.match(text, /Daily Sales \(Movement\) By Item/);
  assert.match(text, /From Date 12\/28\/2026/);
  assert.match(text, /Qty Sold/);
  assert.match(text, /Qty Spoiled/);
  assert.match(text, /012000161001/);

  const appReport = await (await handleSimReport(env, new URL(
    "https://x.test/api/copos/sim/report?kind=daily&source=app&from=2026-12-28&to=2026-12-28"))).json();
  assert.equal(appReport.empty, true);
  const appExportUrl = new URL("https://x.test/api/copos/sim/export?kind=daily&source=app");
  const blocked = await handleSimExport(new Request(appExportUrl.toString()), env, appExportUrl, ADMIN);
  assert.equal(blocked.status, 403);
});
