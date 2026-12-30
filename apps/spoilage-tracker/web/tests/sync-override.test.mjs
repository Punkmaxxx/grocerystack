// Override sync endpoint: cloud catalog is made to match the desktop local copy.
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { handleSyncInventoryOverride } from "../src/sync.js";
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
        return {
          success: true,
          meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) },
          results: [],
        };
      },
    };
    return api;
  }
  async function runOne(wrapped) {
    if (/^\s*SELECT\b/i.test(wrapped._sql)) {
      return { success: true, results: (wrapped._stmt.all(...wrapped._params) || []).map((r) => ({ ...r })) };
    }
    const r = wrapped._stmt.run(...wrapped._params);
    return {
      success: true,
      meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) },
      results: [],
    };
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
    CREATE TABLE sync_ops (op_id TEXT PRIMARY KEY, result_json TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE inventory_databases (
      slug TEXT PRIMARY KEY, label TEXT NOT NULL,
      sort_order INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      rev INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE inventory_categories (
      name TEXT PRIMARY KEY, created_at TEXT NOT NULL,
      rev INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0
    );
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
    CREATE TABLE inventory_lookup_queue (
      id INTEGER PRIMARY KEY AUTOINCREMENT, db_slug TEXT NOT NULL, upc TEXT NOT NULL,
      state TEXT NOT NULL DEFAULT 'queued', queued_at TEXT NOT NULL,
      started_at TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0,
      last_error TEXT NOT NULL DEFAULT '', UNIQUE (db_slug, upc)
    );
    CREATE TABLE activity_log (
      id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
      actor TEXT NOT NULL DEFAULT '', actor_role TEXT NOT NULL DEFAULT '',
      device TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,
      db_slug TEXT NOT NULL DEFAULT '', target TEXT NOT NULL DEFAULT '',
      detail TEXT NOT NULL DEFAULT ''
    );
  `);
}

function authFor(role) {
  return {
    id: 1, username: `${role}1`, display_name: `${role} one`, role,
    via: "session", device: "desktop", permissions: permissionsFor(role),
  };
}

function request(payload) {
  return { json: async () => payload };
}

function seed(env) {
  const at = "2026-12-01T00:00:00.000Z";
  env.DB.prepare(
    `INSERT INTO inventory_databases (slug, label, sort_order, created_at, updated_at, rev, deleted)
     VALUES (?, ?, ?, ?, ?, ?, 0)`
  ).bind("default", "Default", 0, at, at, 5).run();
  env.DB.prepare(
    `INSERT INTO inventory_databases (slug, label, sort_order, created_at, updated_at, rev, deleted)
     VALUES (?, ?, ?, ?, ?, ?, 0)`
  ).bind("chips", "Chips", 1, at, at, 6).run();
  env.DB.prepare(
    `INSERT INTO inventory_databases (slug, label, sort_order, created_at, updated_at, rev, deleted)
     VALUES (?, ?, ?, ?, ?, ?, 0)`
  ).bind("old-aisle", "Old Aisle", 2, at, at, 7).run();
  const insertProduct = (slug, upc, fields) => {
    const cols = ["db_slug", "upc", "created_at", "updated_at", "rev", "deleted",
      "title", "quantity_on_hand", "shelf_stock", "back_stock", "lookup_status", "category"];
    const vals = [slug, upc, at, at, 8, 0,
      fields.title || "", fields.qty || 0,
      fields.shelf ?? (fields.qty || 0),
      fields.back || 0, "found", fields.category || ""];
    return env.DB.prepare(
      `INSERT INTO inventory_products (${cols.join(", ")})
       VALUES (${cols.map(() => "?").join(", ")})`
    ).bind(...vals).run();
  };
  insertProduct("default", "111111111111", { title: "Cloud Stale", qty: 1 });
  insertProduct("default", "222222222222", { title: "Moved Old", qty: 5 });
  insertProduct("old-aisle", "333333333333", { title: "Old Item", qty: 4 });
  // Destination tombstone from an earlier move.
  const t = env.DB.prepare(
    `INSERT INTO inventory_products (db_slug, upc, title, quantity_on_hand, shelf_stock,
       rev, deleted, created_at, updated_at, lookup_status)
     VALUES ('chips', '222222222222', 'Tombstone', 0, 0, 9, 1, ?, ?, 'found')`
  ).bind(at, at).run();
  env.DB.prepare(
    "INSERT INTO inventory_lookup_queue (db_slug, upc, queued_at) VALUES ('default', '111111111111', ?)"
  ).bind(at).run();
  env.DB.prepare(
    "INSERT INTO inventory_lookup_queue (db_slug, upc, queued_at) VALUES ('chips', '222222222222', ?)"
  ).bind(at).run();
  return t;
}

test("override sync writes local rows and deletes cloud-only rows/databases", async () => {
  const d1 = makeD1();
  schema(d1);
  const env = { DB: d1 };
  seed(env);
  const payload = {
    databases: [
      { slug: "default", label: "Default", sort_order: 0 },
      { slug: "chips", label: "Chips", sort_order: 1 },
    ],
    categories: ["Dairy", "Dairy"],
    products: [
      {
        db_slug: "default", upc: "111111111111", title: "Local Kept",
        category: "Dairy", quantity_on_hand: 8, shelf_stock: 8, back_stock: 0,
        lookup_status: "found", lookup_sources: "desk",
        created_at: "2026-11-01T00:00:00.000Z", updated_at: "2026-12-20T00:00:00.000Z",
      },
      {
        db_slug: "chips", upc: "222222222222", title: "Moved New",
        category: "Chips", quantity_on_hand: 5, shelf_stock: 5, back_stock: 0,
        lookup_status: "found",
      },
      {
        db_slug: "chips", upc: "444444444444", title: "Brand New",
        quantity_on_hand: 2, shelf_stock: 2, back_stock: 0,
        lookup_status: "not_found", srp: 3.49, discontinued: 1,
      },
    ],
    delete_keys: ["default:222222222222", "old-aisle:333333333333", "chips:222222222222"],
    delete_databases: ["old-aisle"],
  };
  const resp = await handleSyncInventoryOverride(
    request(payload), env, authFor("admin"),
  );
  const out = await resp.json();
  assert.equal(out.ok, true);
  assert.equal(out.databases, 2);
  assert.equal(out.categories, 1);
  assert.equal(out.products, 3);
  assert.equal(out.products_deleted, 2);
  assert.equal(out.databases_deleted, 1);
  assert.ok(out.rev >= 10);

  const all = (sql, ...args) => d1.prepare(sql).bind(...args).all().then((r) => r.results);
  const one = (sql, ...args) => d1.prepare(sql).bind(...args).first();

  const kept = await one("SELECT * FROM inventory_products WHERE db_slug='default' AND upc='111111111111'");
  assert.equal(kept.title, "Local Kept");
  assert.equal(kept.quantity_on_hand, 8);
  assert.equal(kept.deleted, 0);
  assert.ok(kept.rev > 10);

  const movedSrc = await one("SELECT * FROM inventory_products WHERE db_slug='default' AND upc='222222222222'");
  assert.equal(movedSrc.deleted, 1);

  const movedDst = await one("SELECT * FROM inventory_products WHERE db_slug='chips' AND upc='222222222222'");
  assert.equal(movedDst.deleted, 0);
  assert.equal(movedDst.title, "Moved New");
  assert.equal(movedDst.quantity_on_hand, 5);

  const brandNew = await one("SELECT * FROM inventory_products WHERE db_slug='chips' AND upc='444444444444'");
  assert.equal(brandNew.deleted, 0);
  assert.equal(brandNew.title, "Brand New");
  assert.equal(brandNew.discontinued, 1);
  assert.equal(brandNew.srp, 3.49);

  const oldItem = await one("SELECT * FROM inventory_products WHERE db_slug='old-aisle' AND upc='333333333333'");
  assert.equal(oldItem.deleted, 1);
  const oldDb = await one("SELECT * FROM inventory_databases WHERE slug='old-aisle'");
  assert.equal(oldDb.deleted, 1);

  const cats = await all("SELECT * FROM inventory_categories WHERE name='Dairy'");
  assert.equal(cats.length, 1);
  assert.equal(cats[0].deleted, 0);
  assert.ok(cats[0].rev > 10);

  const queue = await all("SELECT * FROM inventory_lookup_queue");
  assert.equal(queue.length, 0);

  const log = await one("SELECT * FROM activity_log WHERE action='sync-override'");
  assert.ok(log);
  assert.match(log.detail, /3 product\(s\) written/);
});
