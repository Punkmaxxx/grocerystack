// Bulk absolute-quantity endpoint used by desktop outbox batching.
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { handleBulkQuantityBatch } from "../src/inventory_products.js";
import { permissionsFor } from "../src/util.js";

function makeD1() {
  const db = new DatabaseSync(":memory:");
  function wrap(sql) {
    const stmt = db.prepare(sql);
    const api = {
      _sql: sql, _stmt: stmt, _params: [],
      bind(...args) { api._params = args; return api; },
      async first() { const row = stmt.get(...api._params); return row ? { ...row } : null; },
      async all() { return { results: (stmt.all(...api._params) || []).map((r) => ({ ...r })) }; },
      async run() {
        const r = stmt.run(...api._params);
        return { success: true, meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) }, results: [] };
      },
    };
    return api;
  }
  async function runOne(wrapped) {
    if (/^\s*SELECT\b/i.test(wrapped._sql)) {
      return { success: true, results: (wrapped._stmt.all(...wrapped._params) || []).map((r) => ({ ...r })) };
    }
    const r = wrapped._stmt.run(...wrapped._params);
    return { success: true, meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) }, results: [] };
  }
  return {
    prepare: wrap,
    async batch(stmts) { const out = []; for (const s of stmts) out.push(await runOne(s)); return out; },
    exec(sql) { db.exec(sql); },
  };
}

function schema(d1) {
  d1.exec(`
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    INSERT INTO meta (key, value) VALUES ('sync_rev', '10');
    CREATE TABLE sync_ops (op_id TEXT PRIMARY KEY, result_json TEXT, created_at TEXT);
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
    id: 1, username: `${role}1`, display_name: `${role} one`, role,
    via: "session", device: "desktop", permissions: permissionsFor(role),
  };
}

function post(payload) {
  return new Request("https://example.test/api/inventory/products/quantity-batch", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Device": "desktop" },
    body: JSON.stringify(payload),
  });
}

test("bulk quantity accepts negative stock to expose bad movement numbers", async () => {
  const d1 = makeD1();
  schema(d1);
  d1.exec(`
    INSERT INTO inventory_products
      (db_slug, upc, title, lookup_status, quantity_on_hand, shelf_stock, back_stock, rev, updated_by)
    VALUES ('dairy', '444444444444', 'Yogurt', 'found', 2, 2, 0, 3, 'seed');
  `);
  const env = { DB: d1 };
  const res = await handleBulkQuantityBatch(post({
    op_id: "bulk-qty-neg-1",
    items: [{ db_slug: "dairy", upc: "444444444444", quantity_on_hand: -3,
      shelf_stock: -3, back_stock: 0, base_fields: { quantity_on_hand: 2 } }],
  }), env, authFor("manager"));
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.results[0].status, "updated");
  assert.equal(data.results[0].product.quantity_on_hand, -3);
  assert.equal(data.results[0].product.shelf_stock, -3);
  assert.equal(data.results[0].product.back_stock, 0);
});

test("bulk quantity applies updates, reports conflicts/missing/rejected, and records history once", async () => {
  const d1 = makeD1();
  schema(d1);
  d1.exec(`
    INSERT INTO inventory_products
      (db_slug, upc, title, lookup_status, quantity_on_hand, shelf_stock, back_stock, rev, updated_by)
    VALUES
      ('dairy', '111111111111', 'Milk', 'found', 1, 1, 0, 3, 'seed'),
      ('dairy', '222222222222', 'Cheese', 'found', 5, 5, 0, 3, 'seed'),
      ('dairy', '333333333333', 'Yogurt', 'found', 2, 2, 0, 3, 'seed');
  `);
  const env = { DB: d1 };
  const payload = {
    op_id: "bulk-qty-op-1",
    items: [
      { db_slug: "dairy", upc: "111111111111", quantity_on_hand: 10, shelf_stock: 10,
        back_stock: 0, base_fields: { quantity_on_hand: 1, shelf_stock: 1 } },
      { db_slug: "dairy", upc: "222222222222", quantity_on_hand: 8, shelf_stock: 8,
        back_stock: 0, base_fields: { quantity_on_hand: 1, shelf_stock: 1 } },
      { db_slug: "dairy", upc: "333333333333", quantity_on_hand: 2, shelf_stock: 2,
        back_stock: 0, base_fields: { quantity_on_hand: 2, shelf_stock: 2 } },
      { db_slug: "dairy", upc: "444444444444", quantity_on_hand: 4, shelf_stock: 4, back_stock: 0 },
      { db_slug: "dairy", upc: "bad!", quantity_on_hand: 1 },
    ],
  };
  const res = await handleBulkQuantityBatch(post(payload), env, authFor("manager"));
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.ok, true);
  assert.deepEqual(data.results.map((r) => r.status),
    ["updated", "conflict", "unchanged", "not_found", "rejected"]);
  assert.equal(data.results[0].product.quantity_on_hand, 10);
  assert.equal(data.results[0].product.shelf_stock, 10);
  assert.deepEqual(new Set(data.results[1].conflicts.map((c) => c.field)),
    new Set(["quantity_on_hand", "shelf_stock"]));
  assert.equal(data.results[1].product.quantity_on_hand, 5);
  assert.equal(data.results[2].product.quantity_on_hand, 2);

  const row = await env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug='dairy' AND upc='111111111111'").first();
  assert.equal(row.quantity_on_hand, 10);
  assert.equal(row.shelf_stock, 10);
  assert.equal(row.back_stock, 0);
  assert.ok(row.rev > 3);
  assert.equal(row.updated_by, "manager one");
  const meta = JSON.parse(row.field_updates);
  assert.equal(meta.quantity_on_hand.by, "manager one");
  assert.equal(meta.shelf_stock.by, "manager one");

  const conflictRow = await env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug='dairy' AND upc='222222222222'").first();
  assert.equal(conflictRow.quantity_on_hand, 5);
  assert.equal(conflictRow.rev, 3);

  const history = await env.DB.prepare(
    "SELECT * FROM edit_history WHERE app='inventory' AND scope='dairy'").all();
  assert.equal(history.results.length, 1);
  const changes = JSON.parse(history.results[0].changes_json);
  assert.equal(changes.quantity_on_hand.before, 1);
  assert.equal(changes.quantity_on_hand.after, 10);
  const activity = await env.DB.prepare(
    "SELECT * FROM activity_log WHERE action='amend-quantity'").all();
  assert.equal(activity.results.length, 1);
  assert.equal(activity.results[0].target, "111111111111");

  // Replaying the same batch op_id is idempotent: no second rev or history row.
  const againRes = await handleBulkQuantityBatch(post(payload), env, authFor("manager"));
  assert.equal(againRes.status, 200);
  const again = await againRes.json();
  assert.deepEqual(again, data);
  const rowAfterReplay = await env.DB.prepare(
    "SELECT rev FROM inventory_products WHERE db_slug='dairy' AND upc='111111111111'").first();
  assert.equal(rowAfterReplay.rev, row.rev);
  const historyAfterReplay = await env.DB.prepare(
    "SELECT COUNT(*) AS n FROM edit_history WHERE app='inventory' AND scope='dairy'").first();
  assert.equal(historyAfterReplay.n, 1);
});

test("bulk quantity enforces role/length rules and allows staff quantity edits", async () => {
  const d1 = makeD1();
  schema(d1);
  d1.exec(`INSERT INTO inventory_products
    (db_slug, upc, title, lookup_status, quantity_on_hand, shelf_stock, back_stock, rev, updated_by)
    VALUES ('dairy', '111111111111', 'Milk', 'found', 1, 1, 0, 3, 'seed')`);
  const env = { DB: d1 };
  const base = {
    op_id: "bulk-qty-staff-1",
    items: [{ db_slug: "dairy", upc: "111111111111", quantity_on_hand: 6,
      shelf_stock: 6, back_stock: 0, base_fields: { quantity_on_hand: 1, shelf_stock: 1 } }],
  };
  let res = await handleBulkQuantityBatch(post(base), env, authFor("readonly"));
  assert.equal(res.status, 403);
  res = await handleBulkQuantityBatch(post({ op_id: "bulk-empty", items: [] }), env, authFor("staff"));
  assert.equal(res.status, 400);
  const tooMany = Array.from({ length: 61 }, (_, i) => ({
    db_slug: "dairy", upc: `${i}`.padStart(12, "0"), quantity_on_hand: 1,
  }));
  res = await handleBulkQuantityBatch(post({ op_id: "bulk-big", items: tooMany }), env, authFor("staff"));
  assert.equal(res.status, 400);
  assert.match((await res.json()).message, /At most 60/);

  res = await handleBulkQuantityBatch(post(base), env, authFor("staff"));
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.results[0].status, "updated");
  assert.equal(data.results[0].product.quantity_on_hand, 6);
  const row = await env.DB.prepare(
    "SELECT quantity_on_hand, shelf_stock, updated_by FROM inventory_products WHERE upc='111111111111'").first();
  assert.equal(row.quantity_on_hand, 6);
  assert.equal(row.shelf_stock, 6);
  assert.equal(row.updated_by, "staff one");
});
