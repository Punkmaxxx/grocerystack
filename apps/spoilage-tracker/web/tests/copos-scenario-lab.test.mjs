import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";

import {
  normalizeScenarioParams, scenarioParamsText, buildScenarioProjection,
  scenarioProjectionText, scenarioRowsCsv,
} from "../public/co-pos/lib/scenario_lab.js";
import {
  handleScenarioLabGet, handleScenarioLabPreview, handleScenarioLabSave, handleScenarioLabRuns,
} from "../src/scenario_lab.js";
import { permissionsFor } from "../src/util.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CODE = "999000111001";
const CODE2 = "999000222001";
const ADMIN = { id: 1, username: "admin", display_name: "Admin", role: "admin", permissions: permissionsFor("admin") };
const STAFF = { id: 2, username: "staff", display_name: "Staff", role: "staff", permissions: permissionsFor("staff") };

function makeEnv(migrateScenario = true) {
  const db = new DatabaseSync(":memory:");
  db.exec(`
    CREATE TABLE activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT,
      device TEXT DEFAULT '', action TEXT, db_slug TEXT DEFAULT '', target TEXT DEFAULT '', detail TEXT DEFAULT '');
    CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, display_name TEXT, role TEXT,
      email TEXT DEFAULT '', active INTEGER DEFAULT 1, aisles_restricted INTEGER DEFAULT 0,
      notify_email INTEGER DEFAULT 0, permissions TEXT DEFAULT '{}', created_at TEXT DEFAULT '',
      updated_at TEXT DEFAULT '', last_login_at TEXT DEFAULT '', must_change_password INTEGER DEFAULT 0,
      legacy INTEGER DEFAULT 0);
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
  `);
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
  db.exec(fs.readFileSync(path.join(HERE, "../migrations/0025_mapping_registry.sql"), "utf8"));
  if (migrateScenario) db.exec(fs.readFileSync(path.join(HERE, "../migrations/0028_scenario_lab.sql"), "utf8"));
  return env;
}

function seed(env) {
  const expiry3 = new Date(Date.now() + 3 * 86400000).toLocaleDateString("en-CA", { timeZone: "America/New_York" });
  env._db.exec(`
    INSERT INTO users (id, username, display_name, role) VALUES
      (1, 'admin', 'Admin', 'admin'), (2, 'staff', 'Staff', 'staff');
    INSERT INTO inventory_databases (slug, label, sort_order) VALUES ('produce', 'Produce', 1), ('dairy', 'Dairy', 2);
    INSERT INTO inventory_products (upc, db_slug, title, category, srp, cost, quantity_on_hand, shelf_stock, back_stock)
      VALUES ('${CODE}', 'produce', 'Test Apples', 'Produce', 2.00, 1.00, 10, 4, 6),
             ('${CODE2}', 'dairy', 'Dairy Milk', 'Dairy', 4.00, 3.00, 3, 2, 1);
    INSERT INTO copos_items (code, description, unit_srp, unit_cost, active, sales_30d, sales_6mo)
      VALUES ('${CODE}', 'Test Apples', 2.00, 1.00, 'Y', 30, 180),
             ('${CODE2}', 'Dairy Milk', 4.00, 3.00, 'Y', 0, 0);
    INSERT INTO expirations (upc, expiration_date, quantity, thrown_away, location, entry_mode)
      VALUES ('${CODE}', '${expiry3}', 8, 0, 'shelf', 'delivery');
  `);
}

const getReq = async (env, auth) => handleScenarioLabGet(env, auth);
const previewReq = async (env, auth, body) => handleScenarioLabPreview(new Request("https://x.test/api/scenario-lab/preview", {
  method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
}), env, auth);
const saveReq = async (env, auth, body) => handleScenarioLabSave(new Request("https://x.test/api/scenario-lab/save", {
  method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
}), env, auth);
const runsReq = async (env, auth, method, qs = "") => {
  const url = new URL(`https://x.test/api/scenario-lab/runs${qs}`);
  const req = new Request(url.href, { method, headers: { "content-type": "application/json" },
    body: method === "DELETE" ? undefined : undefined });
  return handleScenarioLabRuns(req, env, url, auth, method);
};

test("scenario lab pure model normalizes bounds and projects demand/price/cost/shrink/expiry/stockout", () => {
  const p = normalizeScenarioParams({
    horizon_days: 1000, demand_change_pct: 999, price_change_pct: -200, cost_change_pct: 10,
    shrink_change_pct: -200, category: "Produce", db_slugs: ["Produce", "produce", ""],
  });
  assert.equal(p.horizon_days, 365);
  assert.equal(p.demand_change_pct, 500);
  assert.equal(p.price_change_pct, -90);
  assert.equal(p.cost_change_pct, 10);
  assert.equal(p.shrink_change_pct, -100);
  assert.deepEqual(p.db_slugs, ["produce"]);
  assert.match(scenarioParamsText({ horizon_days: 14, demand_change_pct: 20 }), /14-day horizon/);

  const products = [
    { db_slug: "produce", source_db: "Produce", upc: CODE, title: "Test Apples", category: "Produce", srp: 2, cost: 1, quantity_on_hand: 10, shelf_stock: 4, back_stock: 6 },
    { db_slug: "dairy", source_db: "Dairy", upc: CODE2, title: "Dairy Milk", category: "Dairy", srp: 4, cost: 3, quantity_on_hand: 3, shelf_stock: 2, back_stock: 1 },
  ];
  const coposItems = [
    { code: CODE, description: "Test Apples", unit_srp: 2, unit_cost: 1, active: "Y", sales_30d: 30, sales_6mo: 180 },
    { code: CODE2, description: "Dairy Milk", unit_srp: 4, unit_cost: 3, active: "Y", sales_30d: 0, sales_6mo: 0 },
  ];
  const spoilageRows = [{ upc: CODE, expiration_date: "2026-12-23", quantity: 8, thrown_away: 0, location: "shelf", entry_mode: "delivery" }];
  const params = { horizon_days: 14, demand_change_pct: 50, price_change_pct: 10, cost_change_pct: 5, shrink_change_pct: -50 };
  const prodCopy = JSON.stringify(products);
  const proj = buildScenarioProjection({ products, coposItems, spoilageRows, params, today: "2026-12-20", limit: 50 });
  assert.equal(JSON.stringify(products), prodCopy); // read-only simulation
  assert.equal(proj.model_version, "linear-v1");
  assert.equal(proj.baseline.units, 14);
  assert.equal(proj.scenario.units, 21);
  assert.equal(proj.baseline.revenue, 28);
  assert.equal(proj.scenario.revenue, 46.2);
  assert.equal(proj.baseline.cogs, 14);
  assert.equal(proj.scenario.cogs, 22.05);
  assert.equal(proj.baseline.gross_profit, 14);
  assert.equal(proj.scenario.gross_profit, 24.15);
  assert.equal(proj.baseline.margin_pct, 50);
  assert.ok(proj.scenario.margin_pct > 50);
  assert.equal(proj.baseline.spoilage_units, 5);
  assert.equal(proj.scenario.spoilage_units, 2);
  assert.equal(proj.delta.spoilage_units, -3);
  assert.equal(proj.delta.units, 7);
  assert.equal(proj.baseline.stockout_units, 9);
  assert.equal(proj.scenario.stockout_units, 13);
  assert.equal(proj.scenario.reorder_units, 13);
  assert.equal(proj.rows_total, 2);
  const apple = proj.rows.find((r) => r.upc === CODE);
  assert.equal(apple.daily_rate, 1);
  assert.equal(apple.sales_basis, "30d");
  assert.equal(apple.expiring_units, 8);
  assert.equal(apple.earliest_expiry, "2026-12-23");
  assert.equal(apple.days_left, 3);
  assert.equal(apple.matched_code ?? apple.copos_code, CODE);
  assert.equal(apple.baseline_spoilage, 5);
  assert.equal(apple.scenario_spoilage, 2);
  assert.equal(apple.reorder_qty, 13);
  assert.equal(apple.ending_stock, 0);
  assert.ok(proj.highlights.reorder.some((r) => r.upc === CODE));
  assert.ok(proj.highlights.spoilage_risks.some((r) => r.upc === CODE));
  assert.ok(proj.by_aisle.some((g) => g.name === "produce"));
  assert.ok(proj.by_category.some((g) => g.name === "Produce"));
  assert.match(scenarioProjectionText(proj, 5), /SCENARIO LAB/);
  assert.match(scenarioRowsCsv(proj), /upc,description/);
  assert.match(scenarioRowsCsv(proj), new RegExp(CODE));
  // Scope filters
  const onlyProduce = buildScenarioProjection({ products, coposItems, spoilageRows, params: { ...params, category: "Produce", db_slugs: ["produce"] }, today: "2026-12-20" });
  assert.equal(onlyProduce.rows_total, 1);
  assert.equal(onlyProduce.rows[0].upc, CODE);
});

test("scenario lab API: migration guard, permissions, preview read-only, save/list/detail/delete shared runs", async () => {
  const pre = makeEnv(false);
  seed(pre);
  assert.equal((await getReq(pre, ADMIN)).status, 503);
  assert.equal((await getReq(pre, null)).status, 401);
  // Preview works without saved-run migration and does not mutate live tables
  const beforePreview = await previewReq(pre, ADMIN, { params: { horizon_days: 14 } });
  assert.equal(beforePreview.status, 200);

  const env = makeEnv(true);
  seed(env);
  assert.equal((await previewReq(env, null, {})).status, 401);
  const meta = await (await getReq(env, ADMIN)).json();
  assert.equal(meta.ok, true);
  assert.equal(meta.defaults.horizon_days, 14);
  assert.equal(meta.model.version, "linear-v1");
  assert.ok(meta.facets.categories.includes("Produce"));
  assert.ok(meta.facets.databases.some((d) => d.slug === "produce"));
  assert.deepEqual(meta.runs, []);

  // Preview with selected levers
  const pBody = {
    name: "Holiday apples", note: "test scenario",
    params: { horizon_days: 14, demand_change_pct: 50, price_change_pct: 10, cost_change_pct: 5, shrink_change_pct: -50, category: "Produce", db_slugs: ["produce"] },
  };
  const restrictedStaff = { ...STAFF, aisles_restricted: true, aisle_accesses: { produce: "read" } };
  assert.equal((await getReq(env, restrictedStaff)).status, 403);
  assert.equal((await previewReq(env, restrictedStaff, pBody)).status, 403);
  const pRes = await previewReq(env, STAFF, pBody);
  assert.equal(pRes.status, 200);
  const pData = await pRes.json();
  assert.equal(pData.projection.baseline.units, 14);
  assert.equal(pData.projection.scenario.units, 21);
  assert.equal(pData.projection.scenario.spoilage_units, 2);
  assert.equal(pData.projection.rows_total, 1);
  // Nothing live changed, no preview activity row
  const inv = env._db.prepare("SELECT COUNT(*) AS n, SUM(quantity_on_hand) AS q FROM inventory_products").get();
  assert.equal(inv.n, 2);
  assert.equal(inv.q, 13);
  assert.equal(env._db.prepare("SELECT COUNT(*) AS n FROM activity_log").get().n, 0);

  // Save scenario (recomputes server-side), visible in list/detail, logs activity
  const sRes = await saveReq(env, ADMIN, pBody);
  assert.equal(sRes.status, 200);
  const saved = await sRes.json();
  assert.ok(saved.run_id > 0);
  assert.equal(saved.run.name, "Holiday apples");
  assert.equal(saved.run.params.horizon_days, 14);
  assert.equal(saved.projection.scenario.units, 21);
  const row = env._db.prepare("SELECT * FROM scenario_lab_runs WHERE id=?").get(saved.run_id);
  assert.equal(row.name, "Holiday apples");
  assert.equal(row.created_by_username, "admin");
  assert.equal(row.deleted, 0);
  assert.equal(JSON.parse(row.params_json).demand_change_pct, 50);
  assert.equal(JSON.parse(row.result_json).scenario.units, 21);
  const act = env._db.prepare("SELECT * FROM activity_log ORDER BY id DESC LIMIT 1").get();
  assert.equal(act.action, "scenario-lab-save");
  assert.match(act.detail, /saved scenario/);

  const list = await (await runsReq(env, STAFF, "GET")).json();
  assert.equal(list.runs.length, 1);
  assert.equal(list.runs[0].id, saved.run_id);
  assert.equal(list.runs[0].scenario.units, 21);
  assert.equal(list.runs[0].result, undefined);
  const detail = await (await runsReq(env, STAFF, "GET", `?id=${saved.run_id}`)).json();
  assert.equal(detail.run.id, saved.run_id);
  assert.ok(Array.isArray(detail.run.result.rows));
  assert.equal(detail.run.result.rows_total, 1);
  assert.equal((await runsReq(env, STAFF, "GET", "?id=99999")).status, 404);

  // Second save with auto name works
  const s2 = await (await saveReq(env, STAFF, { params: { horizon_days: 7 } })).json();
  assert.ok(s2.run && s2.run.name.includes("Scenario 7d"));

  // Staff cannot delete admin's run; creator/admin can; delete is soft and logged
  assert.equal((await runsReq(env, STAFF, "DELETE", `?id=${saved.run_id}`)).status, 403);
  const del = await runsReq(env, ADMIN, "DELETE", `?id=${saved.run_id}`);
  assert.equal(del.status, 200);
  assert.equal((await runsReq(env, ADMIN, "GET", `?id=${saved.run_id}`)).status, 404);
  const afterList = await (await runsReq(env, ADMIN, "GET")).json();
  assert.ok(!afterList.runs.some((r) => r.id === saved.run_id));
  assert.equal(env._db.prepare("SELECT deleted FROM scenario_lab_runs WHERE id=?").get(saved.run_id).deleted, 1);
  const delAct = env._db.prepare("SELECT * FROM activity_log WHERE action='scenario-lab-delete' ORDER BY id DESC LIMIT 1").get();
  assert.equal(delAct.target, String(saved.run_id));
  // Staff deletes own run successfully
  const staffDel = await runsReq(env, STAFF, "DELETE", `?id=${s2.run_id}`);
  assert.equal(staffDel.status, 200);
});

test("bridge web UI exposes Scenario Lab tab and shell bumped to v90", () => {
  const root = path.join(HERE, "..");
  const html = fs.readFileSync(path.join(root, "public/co-pos/bridge/index.html"), "utf8");
  const app = fs.readFileSync(path.join(root, "public/co-pos/bridge/app.js"), "utf8");
  const sw = fs.readFileSync(path.join(root, "public/sw.js"), "utf8");
  for (const id of ["tabScenarioLab", "scenarioLabPanel", "scenarioRefreshBtn", "scenarioPreviewBtn",
    "scenarioSaveBtn", "scenarioExportJsonBtn", "scenarioExportCsvBtn", "scenarioName", "scenarioNote",
    "scenarioHorizon", "scenarioDemand", "scenarioPrice", "scenarioCost", "scenarioShrink",
    "scenarioCategory", "scenarioAisles", "scenarioSummary", "scenarioMeta", "scenarioCompareWrap",
    "scenarioAssumptions", "scenarioHighlights", "scenarioRowsWrap", "scenarioRunsWrap", "scenarioLog",
    "scenarioSavedBadge"]) {
    assert.ok(html.includes(`id="${id}"`), id);
  }
  for (const fn of ["initScenarioLab", "loadScenarioMeta", "previewScenario", "saveScenario",
    "renderScenario", "loadSavedScenario", "deleteSavedScenario", "exportScenarioJson", "exportScenarioCsv"]) {
    assert.ok(app.includes(`function ${fn}`), fn);
  }
  assert.match(sw, /const CACHE_NAME = "spoilage-tracker-shell-v[0-9]+"/);
});
