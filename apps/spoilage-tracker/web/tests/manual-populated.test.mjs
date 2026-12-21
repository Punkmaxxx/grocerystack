// Manually populated flag: edit-dialog metadata that hides the automatic
// Found / Not found highlight without changing lookup_status.
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { handleUpdateProduct } from "../src/inventory_products.js";
import { mapProduct } from "../src/inventory.js";
import { permissionsFor } from "../src/util.js";

function makeD1() {
  const db = new DatabaseSync(":memory:");
  function wrap(sql) {
    const stmt = db.prepare(sql);
    const api = {
      _stmt: stmt, _params: [],
      bind(...args) { api._params = args; return api; },
      async first() { const row = stmt.get(...api._params); return row ? { ...row } : null; },
      async all() { return { results: (stmt.all(...api._params) || []).map((r) => ({ ...r })) }; },
      async run() {
        const r = stmt.run(...api._params);
        return { success: true, meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) } };
      },
    };
    return api;
  }
  return {
    prepare: wrap,
    async batch(stmts) { const out = []; for (const s of stmts) out.push(await s.run()); return out; },
    exec(sql) { db.exec(sql); },
  };
}

function schema(d1) {
  d1.exec(`
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    INSERT INTO meta (key, value) VALUES ('sync_rev', '10');
    CREATE TABLE sync_ops (op_id TEXT PRIMARY KEY, result_json TEXT, created_at TEXT);
    CREATE TABLE inventory_categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, deleted INTEGER DEFAULT 0);
    CREATE TABLE inventory_products (
      db_slug TEXT NOT NULL, upc TEXT NOT NULL,
      title TEXT NOT NULL DEFAULT '', brand TEXT NOT NULL DEFAULT '',
      vendor TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
      category TEXT NOT NULL DEFAULT '', gpc_category TEXT NOT NULL DEFAULT '',
      size TEXT NOT NULL DEFAULT '', image_url TEXT NOT NULL DEFAULT '',
      allergens TEXT NOT NULL DEFAULT '', ingredients TEXT NOT NULL DEFAULT '',
      nutriments TEXT NOT NULL DEFAULT '', lookup_status TEXT NOT NULL DEFAULT 'not_found',
      lookup_sources TEXT NOT NULL DEFAULT '', quantity_on_hand INTEGER NOT NULL DEFAULT 0,
      last_scanned_at TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '',
      updated_at TEXT NOT NULL DEFAULT '', rev INTEGER NOT NULL DEFAULT 0,
      deleted INTEGER NOT NULL DEFAULT 0, created_by TEXT NOT NULL DEFAULT '',
      updated_by TEXT NOT NULL DEFAULT '', field_updates TEXT NOT NULL DEFAULT '{}',
      srp REAL, cost REAL, shelf_stock INTEGER NOT NULL DEFAULT 0,
      back_stock INTEGER NOT NULL DEFAULT 0, discontinued INTEGER NOT NULL DEFAULT 0,
      manually_populated INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY (db_slug, upc)
    );
    CREATE TABLE edit_history (
      id INTEGER PRIMARY KEY AUTOINCREMENT, app TEXT, scope TEXT, username TEXT,
      actor TEXT, action TEXT, target TEXT, summary TEXT,
      before_json TEXT, after_json TEXT, changes_json TEXT, created_at TEXT
    );
    CREATE TABLE activity_log (
      id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT,
      device TEXT, action TEXT, db_slug TEXT, target TEXT, detail TEXT
    );
  `);
}

function authFor(role) {
  return {
    id: role === "manager" ? 2 : 3,
    username: role === "manager" ? "mgr1" : "staff1",
    display_name: role === "manager" ? "Manager One" : "Staff One",
    role, via: "session", device: "browser", permissions: permissionsFor(role),
  };
}

test("mapProduct includes manually_populated while preserving lookup_status", () => {
  const mapped = mapProduct({
    db_slug: "dairy", upc: "012000161001", lookup_status: "not_found",
    manually_populated: 1, discontinued: 0, rev: 4,
  });
  assert.equal(mapped.manually_populated, 1);
  assert.equal(mapped.lookup_status, "not_found");
});

test("PATCH manually_populated toggles without touching lookup_status; validates and restricts staff", async () => {
  const d1 = makeD1(); schema(d1);
  d1.exec(`INSERT INTO inventory_products
    (db_slug, upc, title, lookup_status, quantity_on_hand, shelf_stock, back_stock, rev, updated_by)
    VALUES ('dairy', '012000161001', 'Mystery Item', 'not_found', 3, 3, 0, 4, 'seed')`);
  const env = { DB: d1 };
  const manager = authFor("manager");
  const call = async (body, auth = manager, upc = "012000161001") => {
    const req = new Request("https://example.test/api/inventory/products/" + upc + "?db=dairy", {
      method: "PATCH", headers: { "Content-Type": "application/json", "X-Device": "browser" },
      body: JSON.stringify(body),
    });
    const res = await handleUpdateProduct(req, env, upc, new URL(req.url), auth);
    return { status: res.status, data: await res.json() };
  };

  let out = await call({ op_id: "op-manual-1", manually_populated: 1, base_fields: { manually_populated: 0 } });
  assert.equal(out.status, 200);
  assert.equal(out.data.product.manually_populated, 1);
  assert.equal(out.data.product.lookup_status, "not_found");
  let state = await env.DB.prepare("SELECT * FROM inventory_products WHERE db_slug='dairy' AND upc='012000161001'").first();
  assert.equal(state.manually_populated, 1);
  assert.equal(state.lookup_status, "not_found");
  const hist = await env.DB.prepare("SELECT changes_json FROM edit_history ORDER BY id DESC LIMIT 1").first();
  const changes = JSON.parse(hist.changes_json);
  assert.deepEqual(changes.manually_populated, { before: 0, after: 1 });

  out = await call({ op_id: "op-manual-2", manually_populated: "no", base_fields: { manually_populated: 1 } });
  assert.equal(out.status, 200);
  assert.equal(out.data.product.manually_populated, 0);

  out = await call({ op_id: "op-manual-bad", manually_populated: "maybe" });
  assert.equal(out.status, 400);
  assert.match(out.data.message, /Manually populated must be yes or no/);

  out = await call({ op_id: "op-manual-staff", manually_populated: 1 }, authFor("staff"));
  assert.equal(out.status, 403);
  assert.match(out.data.message, /metadata/);
});
