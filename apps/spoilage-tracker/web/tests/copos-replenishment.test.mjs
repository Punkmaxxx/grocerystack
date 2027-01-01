import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";

import {
  normalizeReplenishmentParams, replenishmentParamsText, buildReplenishmentSuggestions,
  replenishmentText, replenishmentRowsCsv,
} from "../public/co-pos/lib/replenishment.js";
import { canonicalKey } from "../public/co-pos/lib/sell_by.js";
import { handleReplenishment } from "../src/replenishment.js";
import { permissionsFor } from "../src/util.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CODE = "999000111001";
const CODE2 = "999000222001";
const CODE3 = "999000333001";
const CODE4 = "999000444001";
const CODE5 = "999000555001";
const ADMIN = { id: 1, username: "admin", display_name: "Admin", role: "admin", permissions: permissionsFor("admin") };
const READONLY = { id: 3, username: "ro", display_name: "RO", role: "readonly", permissions: permissionsFor("readonly") };

function makeEnv() {
  const db = new DatabaseSync(":memory:");
  db.exec(`
    CREATE TABLE inventory_databases (slug TEXT PRIMARY KEY, label TEXT NOT NULL, sort_order INTEGER DEFAULT 1,
      created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', deleted INTEGER DEFAULT 0);
    CREATE TABLE inventory_categories (name TEXT PRIMARY KEY, deleted INTEGER DEFAULT 0);
    CREATE TABLE inventory_products (upc TEXT NOT NULL, db_slug TEXT NOT NULL, title TEXT DEFAULT '',
      description TEXT DEFAULT '', vendor TEXT DEFAULT '', brand TEXT DEFAULT '', category TEXT DEFAULT '',
      size TEXT DEFAULT '', srp REAL, price REAL, cost REAL, quantity_on_hand REAL DEFAULT 0,
      shelf_stock REAL DEFAULT 0, back_stock REAL DEFAULT 0, deleted INTEGER DEFAULT 0,
      updated_at TEXT DEFAULT '', recorded_at TEXT DEFAULT '', created_at TEXT DEFAULT '',
      lookup_status TEXT DEFAULT '', lookup_sources TEXT DEFAULT '', rev INTEGER DEFAULT 0,
      field_updates TEXT DEFAULT '{}', PRIMARY KEY (upc, db_slug));
    CREATE TABLE expirations (id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT, expiration_date TEXT,
      quantity REAL DEFAULT 0, thrown_away REAL DEFAULT 0, location TEXT DEFAULT 'shelf',
      entry_mode TEXT DEFAULT 'delivery', deleted INTEGER DEFAULT 0, recorded_at TEXT DEFAULT '',
      created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '');
    CREATE TABLE copos_items (code TEXT PRIMARY KEY, alt_code TEXT DEFAULT '', description TEXT DEFAULT '',
      category_code TEXT DEFAULT '', department TEXT DEFAULT '', location TEXT DEFAULT '',
      unit_srp REAL, unit_cost REAL, margin REAL, active TEXT DEFAULT 'Y', sale_price REAL,
      sale_starts TEXT DEFAULT '', sale_ends TEXT DEFAULT '', member_sale_price REAL,
      member_sale_starts TEXT DEFAULT '', member_sale_ends TEXT DEFAULT '', qty_on_hand REAL DEFAULT 0,
      reorder_level REAL, expiry_days REAL, sales_6mo REAL DEFAULT 0, sales_3mo REAL DEFAULT 0,
      sales_30d REAL DEFAULT 0, date_last_sold TEXT DEFAULT '');
    CREATE TABLE copos_daily_movements (period_start TEXT NOT NULL, period_end TEXT NOT NULL,
      canonical_key TEXT DEFAULT '', item_code TEXT NOT NULL, description TEXT DEFAULT '',
      qty_sold REAL DEFAULT 0, qty_spoiled REAL DEFAULT 0, PRIMARY KEY (period_start, period_end, item_code));
  `);
  db.exec(fs.readFileSync(path.join(HERE, "../migrations/0025_mapping_registry.sql"), "utf8"));
  const env = {
    DB: {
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
    },
    _db: db,
  };
  env.COPOS_DB = env.DB;
  return env;
}

function seed(env) {
  env._db.exec(`
    INSERT INTO inventory_databases (slug, label, sort_order) VALUES ('produce', 'Produce', 1), ('dairy', 'Dairy', 2);
    INSERT INTO inventory_products (upc, db_slug, title, vendor, category, srp, cost, quantity_on_hand, shelf_stock, back_stock)
      VALUES ('${CODE}', 'produce', 'Test Apples', 'V1', 'Produce', 2, 1, 10, 4, 6),
             ('${CODE2}', 'dairy', 'Dairy Milk', 'V2', 'Dairy', 4, 3, 1, 1, 0);
    INSERT INTO copos_items (code, description, unit_srp, unit_cost, active, sales_30d, sales_6mo)
      VALUES ('${CODE}', 'Test Apples', 2, 1, 'Y', 30, 180);
    INSERT INTO expirations (upc, expiration_date, quantity, thrown_away, location, entry_mode)
      VALUES ('${CODE}', '2026-12-22', 8, 0, 'shelf', 'delivery');
    INSERT INTO copos_daily_movements (period_start, period_end, item_code, description, qty_sold)
      VALUES ('2026-12-01', '2026-12-19', '${CODE}', 'Test Apples', 60);
  `);
}

test("replenishment pure model: velocity/par/ROP/order, expiry risk, fallback, negative count-first, filters, CSV", () => {
  const p = normalizeReplenishmentParams({
    lead_days: 999, safety_days: -5, par_days: 0, fallback_par_units: 0,
    fallback_reorder_floor: -1, db_slugs: ["Produce", "produce", ""],
  });
  assert.equal(p.lead_days, 60);
  assert.equal(p.safety_days, 0);
  assert.equal(p.par_days, 1);
  assert.equal(p.fallback_par_units, 1);
  assert.equal(p.fallback_reorder_floor, 0);
  assert.deepEqual(p.db_slugs, ["produce"]);
  assert.match(replenishmentParamsText({ lead_days: 3 }), /lead 3d/);

  const products = [
    { db_slug: "produce", source_slug: "produce", upc: CODE, title: "Test Apples", vendor: "V1", category: "Produce", srp: 2, cost: 1, quantity_on_hand: 10, shelf_stock: 4, back_stock: 6 },
    { db_slug: "dairy", source_slug: "dairy", upc: CODE2, title: "Dairy Milk", vendor: "V2", category: "Dairy", srp: 4, cost: 3, quantity_on_hand: 2, shelf_stock: 1, back_stock: 1 },
    { db_slug: "chips", source_slug: "chips", upc: CODE3, title: "Fallback Chips", vendor: "V3", category: "Snacks", srp: 3, cost: 2, quantity_on_hand: 1, shelf_stock: 1, back_stock: 0 },
    { db_slug: "dairy", source_slug: "dairy", upc: CODE4, title: "Overstock Milk", vendor: "V4", category: "Dairy", srp: 4, cost: 3, quantity_on_hand: 15, shelf_stock: 15, back_stock: 0 },
    { db_slug: "produce", source_slug: "produce", upc: CODE5, title: "Negative Apples", vendor: "V1", category: "Produce", srp: 2, cost: 1, quantity_on_hand: -2, shelf_stock: -1, back_stock: -1 },
  ];
  const coposItems = [
    { code: CODE, description: "Test Apples", unit_srp: 2, unit_cost: 1, active: "Y", sales_6mo: 180, sales_30d: 30, sales_3mo: 90 },
    { code: CODE2, description: "Dairy Milk", unit_srp: 4, unit_cost: 3, active: "Y", sales_6mo: 180, sales_30d: 0, sales_3mo: 0 },
  ];
  const spoilageRows = [{ upc: CODE, expiration_date: "2026-12-22", quantity: 8, thrown_away: 0, location: "shelf", entry_mode: "delivery" }];
  const recentSales = { [canonicalKey(CODE)]: 60 }; // movement 60/30d = 2/day overrides item sales
  const params = { lead_days: 3, safety_days: 3, par_days: 10 };
  const copy = JSON.stringify(products);
  const result = buildReplenishmentSuggestions({ products, coposItems, spoilageRows, recentSales, params, today: "2026-12-20", limit: 100 });
  assert.equal(JSON.stringify(products), copy);
  assert.equal(result.model_version, "par-v1");
  assert.equal(result.today, "2026-12-20");
  const apple = result.rows.find((r) => r.upc === CODE);
  assert.equal(apple.daily_rate, 2);
  assert.equal(apple.velocity_basis, "movement_30d");
  assert.equal(apple.velocity_source, "copos_daily_movement_30d");
  assert.equal(apple.confidence, "high");
  assert.equal(apple.spoilage_risk, 4); // expiry +2d, rate2→ capacity4, lot8 → risk4
  assert.equal(apple.usable_stock, 6);
  assert.equal(apple.reorder_point, 12);
  assert.equal(apple.par_suggestion, 20);
  assert.equal(apple.projected_stock_at_delivery, 0);
  assert.equal(apple.suggested_order, 20);
  assert.equal(apple.estimated_order_cost, 20);
  assert.equal(apple.status, "order_now");
  assert.equal(apple.priority, "urgent");
  assert.equal(apple.reasons.includes("expiring_stock"), true);
  assert.equal(apple.reasons.includes("lead_time_risk"), true);
  assert.equal(apple.earliest_expiry, "2026-12-22");
  assert.equal(apple.expiring_units, 8);
  const milk = result.rows.find((r) => r.upc === CODE2);
  assert.equal(milk.velocity_source, "copos_items_6mo");
  assert.equal(milk.velocity_basis, "6mo");
  assert.equal(milk.daily_rate, 1);
  assert.equal(milk.reorder_point, 6);
  assert.equal(milk.par_suggestion, 10);
  assert.equal(milk.projected_stock_at_delivery, 0);
  assert.equal(milk.suggested_order, 10);
  assert.equal(milk.estimated_order_cost, 30);
  assert.equal(milk.status, "order_now");
  assert.equal(milk.priority, "urgent");
  const chips = result.rows.find((r) => r.upc === CODE3);
  assert.equal(chips.velocity_source, "inventory_only_fallback");
  assert.equal(chips.confidence, "low");
  assert.equal(chips.reorder_point, 2);
  assert.equal(chips.par_suggestion, 6);
  assert.equal(chips.usable_stock, 1);
  assert.equal(chips.suggested_order, 5);
  assert.equal(chips.status, "order_now");
  assert.equal(chips.priority, "medium");
  assert.equal(chips.reasons.includes("inventory_only_fallback"), true);
  const over = result.rows.find((r) => r.upc === CODE4);
  assert.equal(over.status, "overstock");
  assert.equal(over.suggested_order, 0);
  const neg = result.rows.find((r) => r.upc === CODE5);
  assert.equal(neg.status, "count_first");
  assert.equal(neg.priority, "high");
  assert.equal(neg.suggested_order, 0);
  assert.equal(neg.needs_count, true);
  assert.equal(neg.reasons.includes("negative_stock"), true);
  // sort: order_now/urgent first, count_first after order_now statuses
  assert.ok(result.rows.findIndex((r) => r.status === "order_now") < result.rows.findIndex((r) => r.status === "count_first"));
  const s = result.summary;
  assert.equal(s.items_in_scope, 5);
  assert.equal(s.order_lines, 3);
  assert.equal(s.order_units, 35); // apple 20 + milk 10 + chips 5
  assert.equal(s.estimated_order_cost, 20 + 30 + 10);
  assert.equal(s.by_velocity_source.copos_daily_movement_30d, 1);
  assert.equal(s.by_velocity_source.inventory_only_fallback, 3);
  assert.equal(s.vendors_with_orders, 3);
  assert.ok(result.vendors.some((v) => v.name === "V1" && v.suggested_order === 20 && v.estimated_cost === 20));
  assert.match(replenishmentText(result, 10), /REPLENISHMENT & PAR SUGGESTIONS/);
  assert.match(replenishmentRowsCsv(result), /upc,description/);
  assert.match(replenishmentRowsCsv(result), new RegExp(CODE));
  // JS half-up rounding parity locked: 37.5/30 = 1.25/day → daily_rate 1.3, risk 2.5 → 3
  const odd = buildReplenishmentSuggestions({
    products: [{ db_slug: "produce", source_slug: "produce", upc: CODE, title: "Odd Rate", vendor: "V1", category: "Produce", srp: 2, cost: 1, quantity_on_hand: 5 }],
    coposItems: [{ code: CODE, description: "Odd Rate", active: "Y", sales_30d: 37.5, unit_srp: 2, unit_cost: 1 }],
    spoilageRows: [{ upc: CODE, expiration_date: "2026-12-22", quantity: 5, thrown_away: 0, location: "shelf", entry_mode: "delivery" }],
    params, today: "2026-12-20",
  });
  assert.equal(odd.rows[0].daily_rate, 1.3);
  assert.equal(odd.rows[0].spoilage_risk, 3);
  assert.equal(odd.rows[0].usable_stock, 2);
  // Audit parity locks: PLU suffix match, inactive item ignored, null quantity normalized lot
  const plu = buildReplenishmentSuggestions({
    products: [{ db_slug: "produce", source_slug: "produce", upc: "000000050128", title: "Scale PLU", vendor: "V1", category: "Produce", srp: 2, cost: 1, quantity_on_hand: 5 }],
    coposItems: [{ code: "50128", description: "Scale PLU", active: "Y", sales_30d: 30, unit_srp: 2, unit_cost: 1 }],
    params, today: "2026-12-20",
  });
  assert.equal(plu.rows[0].daily_rate, 1);
  assert.equal(plu.rows[0].match_method, "plu_suffix");
  assert.equal(plu.rows[0].suggested_order, 8);
  const inactive = buildReplenishmentSuggestions({
    products: [{ db_slug: "produce", source_slug: "produce", upc: "000000050128", title: "Scale PLU", vendor: "V1", category: "Produce", srp: 2, cost: 1, quantity_on_hand: 5 }],
    coposItems: [{ code: "000000050128", description: "Scale PLU", active: "N", sales_30d: 30, unit_srp: 2, unit_cost: 1 }],
    params, today: "2026-12-20",
  });
  assert.equal(inactive.rows[0].velocity_source, "inventory_only_fallback");
  assert.equal(inactive.rows[0].suggested_order, 0);
  const nullQty = buildReplenishmentSuggestions({
    products: [{ db_slug: "produce", source_slug: "produce", upc: "000000050128", title: "Scale PLU", vendor: "V1", category: "Produce", srp: 2, cost: 1, quantity_on_hand: 5 }],
    coposItems: [{ code: "000000050128", description: "Scale PLU", active: "Y", sales_30d: 30, unit_srp: 2, unit_cost: 1 }],
    spoilageRows: [{ upc: "000000050128", quantity: null, remaining: 7, expiration_date: "2026-12-22", location: "shelf", entry_mode: "delivery" }],
    params, today: "2026-12-20",
  });
  assert.equal(nullQty.rows[0].expiring_units, 7);
  assert.equal(nullQty.rows[0].spoilage_risk, 5);
  // Scope filters
  const onlyV2 = buildReplenishmentSuggestions({ products, coposItems, spoilageRows, recentSales, params: { ...params, vendor: "V2" }, today: "2026-12-20" });
  assert.equal(onlyV2.rows_total, 1);
  assert.equal(onlyV2.rows[0].upc, CODE2);
  const onlyDairy = buildReplenishmentSuggestions({ products, coposItems, spoilageRows, recentSales, params: { ...params, category: "Dairy" }, today: "2026-12-20" });
  assert.equal(onlyDairy.rows_total, 2);
  const onlyAisle = buildReplenishmentSuggestions({ products, coposItems, spoilageRows, recentSales, params: { ...params, db_slugs: ["chips"] }, today: "2026-12-20" });
  assert.equal(onlyAisle.rows_total, 1);
  assert.equal(onlyAisle.rows[0].upc, CODE3);
});

test("replenishment API: auth, recent movement velocity, expiry risk, fallback, filters, source counts", async () => {
  const env = makeEnv();
  seed(env);
  const get = async (auth, qs = "") => handleReplenishment(env, new URL(`https://x.test/api/replenishment${qs}`), auth);
  assert.equal((await get(null)).status, 401);
  const res = await get(READONLY, "?lead_days=3&safety_days=3&par_days=10&today=2026-12-20&limit=100");
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.ok, true);
  assert.equal(data.model_version, "par-v1");
  assert.equal(data.sources.copos_items, 1);
  assert.equal(data.sources.spoilage_lots, 1);
  assert.equal(data.sources.recent_daily_products, 1);
  assert.equal(data.today, "2026-12-20");
  assert.equal(data.params.lead_days, 3);
  assert.equal(data.summary.items_in_scope, 2);
  assert.equal(data.summary.order_lines, 2);
  assert.equal(data.summary.order_units, 25);
  assert.equal(data.summary.estimated_order_cost, 35);
  const apple = data.rows.find((r) => r.upc === CODE);
  assert.equal(apple.velocity_source, "copos_daily_movement_30d");
  assert.equal(apple.daily_rate, 2);
  assert.equal(apple.spoilage_risk, 4);
  assert.equal(apple.usable_stock, 6);
  assert.equal(apple.reorder_point, 12);
  assert.equal(apple.par_suggestion, 20);
  assert.equal(apple.projected_stock_at_delivery, 0);
  assert.equal(apple.suggested_order, 20);
  assert.equal(apple.status, "order_now");
  assert.equal(apple.priority, "urgent");
  const milk = data.rows.find((r) => r.upc === CODE2);
  assert.equal(milk.velocity_source, "inventory_only_fallback");
  assert.equal(milk.par_suggestion, 6);
  assert.equal(milk.reorder_point, 2);
  assert.equal(milk.suggested_order, 5);
  assert.equal(milk.status, "order_now");
  assert.equal(milk.priority, "medium");
  // Query filters and clamping
  const prod = await (await get(ADMIN, "?category=Produce&today=2026-12-20")).json();
  assert.equal(prod.summary.items_in_scope, 1);
  assert.equal(prod.rows[0].upc, CODE);
  const dairy = await (await get(ADMIN, "?db_slug=dairy&today=2026-12-20")).json();
  assert.equal(dairy.summary.items_in_scope, 1);
  assert.equal(dairy.rows[0].upc, CODE2);
  const vendor = await (await get(ADMIN, `?vendor=V2&today=2026-12-20`)).json();
  assert.equal(vendor.summary.items_in_scope, 1);
  const clamped = await (await get(ADMIN, "?lead_days=999&safety_days=-5&par_days=0&fallback_par_units=0&today=2026-12-20")).json();
  assert.equal(clamped.params.lead_days, 60);
  assert.equal(clamped.params.safety_days, 0);
  assert.equal(clamped.params.par_days, 1);
  assert.equal(clamped.params.fallback_par_units, 1);
  // Aisle-restricted accounts only see their aisles and cannot request others
  const restricted = { ...READONLY, aisles_restricted: true, aisle_accesses: { produce: "read" } };
  const scoped = await get(restricted, "?today=2026-12-20");
  assert.equal(scoped.status, 200);
  const scopedData = await scoped.json();
  assert.equal(scopedData.summary.items_in_scope, 1);
  assert.equal(scopedData.rows[0].upc, CODE);
  assert.equal((await get(restricted, "?db_slug=dairy&today=2026-12-20")).status, 403);
});

test("bridge web UI exposes Replenish tab and SW bumped", () => {
  const root = path.join(HERE, "..");
  const html = fs.readFileSync(path.join(root, "public/co-pos/bridge/index.html"), "utf8");
  const app = fs.readFileSync(path.join(root, "public/co-pos/bridge/app.js"), "utf8");
  const sw = fs.readFileSync(path.join(root, "public/sw.js"), "utf8");
  for (const id of ["tabReplenish", "replenishPanel", "replenishRefreshBtn", "replenishExportCsvBtn",
    "replenishExportJsonBtn", "replenishLeadDays", "replenishSafetyDays", "replenishParDays",
    "replenishFallbackPar", "replenishFallbackFloor", "replenishCategory", "replenishVendor",
    "replenishAisles", "replenishStatus", "replenishHideNoOrder", "replenishSummary",
    "replenishMeta", "replenishAssumptions", "replenishVendorsWrap", "replenishRowsWrap", "replenishLog"]) {
    assert.ok(html.includes(`id="${id}"`), id);
  }
  for (const fn of ["initReplenishment", "refreshReplenishment", "renderReplenishment",
    "populateReplenishFacets", "exportReplenishmentJson", "exportReplenishmentCsv"]) {
    assert.ok(app.includes(`function ${fn}`), fn);
  }
  assert.match(sw, /const CACHE_NAME = "spoilage-tracker-shell-v[0-9]+"/);
});
