import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";

import {
  stockTotalsFromRows, spoilageStockTotals, syncInventoryStockFromSpoilage,
  handleSpoilageStock,
} from "../src/stock_parity.js";
import {
  handleInventoryCheck, handleCreateEntry, handleUpdateEntry, handleUndoSpoilage,
  handleSyncSpoilage,
} from "../src/spoilage.js";

const ADMIN = {
  id: 1, username: "admin", display_name: "Admin", role: "admin",
  permissions: {
    canWriteSpoilage: true, canDeleteSpoilage: true, canRead: true,
    canExport: true,
  },
};

function makeD1() {
  const db = new DatabaseSync(":memory:");
  db.exec(`
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    INSERT INTO meta (key, value) VALUES ('sync_rev', '1');
    CREATE TABLE sync_ops (op_id TEXT PRIMARY KEY, result_json TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE expirations (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      upc TEXT NOT NULL,
      expiration_date TEXT NOT NULL,
      quantity INTEGER NOT NULL DEFAULT 0,
      source_db TEXT NOT NULL DEFAULT '',
      recorded_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      client_key TEXT UNIQUE,
      rev INTEGER NOT NULL DEFAULT 1,
      deleted INTEGER NOT NULL DEFAULT 0,
      created_by TEXT NOT NULL DEFAULT '',
      updated_by TEXT NOT NULL DEFAULT '',
      location TEXT NOT NULL DEFAULT 'backstock',
      entry_mode TEXT NOT NULL DEFAULT 'delivery',
      thrown_away INTEGER NOT NULL DEFAULT 0,
      field_updates TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE inventory_databases (
      slug TEXT PRIMARY KEY, label TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
      rev INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE inventory_products (
      db_slug TEXT NOT NULL, upc TEXT NOT NULL,
      title TEXT NOT NULL DEFAULT '', brand TEXT NOT NULL DEFAULT '',
      vendor TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
      category TEXT NOT NULL DEFAULT '', gpc_category TEXT NOT NULL DEFAULT '',
      size TEXT NOT NULL DEFAULT '', image_url TEXT NOT NULL DEFAULT '',
      srp REAL, cost REAL,
      shelf_stock INTEGER NOT NULL DEFAULT 0,
      back_stock INTEGER NOT NULL DEFAULT 0,
      discontinued INTEGER NOT NULL DEFAULT 0,
      manually_populated INTEGER NOT NULL DEFAULT 0,
      allergens TEXT NOT NULL DEFAULT '', ingredients TEXT NOT NULL DEFAULT '',
      nutriments TEXT NOT NULL DEFAULT '',
      lookup_status TEXT NOT NULL DEFAULT 'not_found',
      lookup_sources TEXT NOT NULL DEFAULT '',
      quantity_on_hand INTEGER NOT NULL DEFAULT 0,
      last_scanned_at TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '',
      updated_at TEXT NOT NULL DEFAULT '',
      rev INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0,
      created_by TEXT NOT NULL DEFAULT '', updated_by TEXT NOT NULL DEFAULT '',
      field_updates TEXT NOT NULL DEFAULT '{}',
      PRIMARY KEY (db_slug, upc)
    );
    CREATE VIEW reference_products AS
      SELECT p.upc, p.title, p.brand, p.category, p.size,
             d.label AS source, d.sort_order AS sort_order
        FROM inventory_products p
        JOIN inventory_databases d ON d.slug = p.db_slug
       WHERE p.deleted = 0 AND d.deleted = 0;
    CREATE TABLE edit_history (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      app TEXT NOT NULL, scope TEXT NOT NULL DEFAULT '', username TEXT NOT NULL,
      actor TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,
      target TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
      before_json TEXT NOT NULL DEFAULT '', after_json TEXT NOT NULL DEFAULT '',
      changes_json TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
    );
    CREATE TABLE activity_log (
      id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
      actor TEXT NOT NULL DEFAULT '', actor_role TEXT NOT NULL DEFAULT '',
      device TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,
      db_slug TEXT NOT NULL DEFAULT '', target TEXT NOT NULL DEFAULT '',
      detail TEXT NOT NULL DEFAULT ''
    );
  `);
  db.exec(`
    INSERT INTO inventory_databases (slug, label, sort_order, created_at, updated_at, rev, deleted)
    VALUES ('dairy', 'Dairy', 1, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 1, 0);
    INSERT INTO inventory_products
      (db_slug, upc, title, brand, category, size, shelf_stock, back_stock,
       quantity_on_hand, rev, deleted, field_updates)
    VALUES ('dairy', '036000291452', 'Whole Milk', 'Lactaid', 'Milk', '1 gal',
            9, 9, 18, 5, 0, '{}');
  `);
  const wrap = (stmt, params) => ({
    bind(...args) { return wrap(stmt, args); },
    async first() { return stmt.get(...params); },
    async all() { return { results: stmt.all(...params) }; },
    async run() {
      const info = stmt.run(...params);
      return { meta: { changes: Number(info.changes || 0), last_row_id: Number(info.lastInsertRowid || 0) } };
    },
    _stmt: stmt, _params: params,
  });
  const D1 = {
    prepare(sql) { return wrap(db.prepare(sql), []); },
    async batch(stmts) {
      const out = [];
      for (const s of stmts) out.push(await s.run());
      return out;
    },
  };
  return {
    env: { DB: D1, STORE_TZ: "America/New_York" },
    db,
    product() {
      return db.prepare("SELECT * FROM inventory_products WHERE db_slug='dairy' AND upc='036000291452'").get();
    },
    entries(includeDeleted = false) {
      return db.prepare(
        "SELECT * FROM expirations WHERE upc='036000291452'" + (includeDeleted ? "" : " AND deleted=0")
      ).all();
    },
  };
}

function post(body, url = "https://x.test/api") {
  return new Request(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

test("stockTotalsFromRows sums remaining units by shelf/backstock", () => {
  assert.deepEqual(stockTotalsFromRows([
    { location: "shelf", quantity: 4, thrown_away: 1 },
    { location: "backstock", quantity: 5, thrown_away: 2 },
    { location: "", quantity: 1, thrown_away: 0 },
  ]), { shelf: 3, backstock: 4, total: 7 });
});

test("syncInventoryStockFromSpoilage copies spoilage split onto Barcode Inventory", async () => {
  const { env, db, product } = makeD1();
  db.exec(`
    INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                             location, entry_mode, thrown_away, deleted)
    VALUES ('036000291452', '2027-01-01', 5, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'shelf', 'inventory', 1, 0),
           ('036000291452', '2027-02-01', 4, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'backstock', 'inventory', 0, 0);
  `);
  assert.deepEqual(await spoilageStockTotals(env, "036000291452"), { shelf: 4, backstock: 4, total: 8 });
  const res = await syncInventoryStockFromSpoilage(env, {
    upc: "036000291452", sourceDb: "Dairy", auth: ADMIN, reason: "inventory-check",
  });
  assert.equal(res.updated, true);
  assert.equal(res.shelf_stock, 4);
  assert.equal(res.back_stock, 4);
  assert.equal(res.quantity_on_hand, 8);
  assert.equal(res.db_slug, "dairy");
  assert.equal(res.db_label, "Dairy");
  assert.equal(Number(res.before.shelf_stock), 9);
  const row = product();
  assert.equal(row.shelf_stock, 4);
  assert.equal(row.back_stock, 4);
  assert.equal(row.quantity_on_hand, 8);
  assert.equal(row.updated_by, "Admin");
  assert.match(JSON.parse(row.field_updates).shelf_stock.by, /Admin/);
  assert.equal(row.rev, res.rev);
  // Already in parity -> no extra revision write.
  const metaBefore = db.prepare("SELECT value FROM meta WHERE key='sync_rev'").get().value;
  const again = await syncInventoryStockFromSpoilage(env, { upc: "036000291452", sourceDb: "Dairy", auth: ADMIN });
  assert.equal(again.updated, false);
  assert.equal(again.found, true);
  assert.equal(again.quantity_on_hand, 8);
  assert.equal(db.prepare("SELECT value FROM meta WHERE key='sync_rev'").get().value, metaBefore);
});

test("inventory check replaces spoilage lots and mirrors the complete shelf/back split", async () => {
  const { env, db, product } = makeD1();
  db.exec(`
    INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                             location, entry_mode, thrown_away, deleted)
    VALUES ('036000291452', '2027-01-10', 2, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'backstock', 'delivery', 0, 0);
  `);
  const res = await handleInventoryCheck(post({
    upc: "036000291452", location: "shelf", op_id: "check-1",
    lots: [{ expiration_date: "2027-02-01", quantity: 3 }, { expiration_date: "2027-03-01", quantity: 4 }],
  }), env, ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.units, 7);
  assert.equal(body.lots, 2);
  assert.equal(body.inventory.updated, true);
  assert.equal(body.inventory.shelf_stock, 7);
  assert.equal(body.inventory.back_stock, 2);
  assert.equal(body.inventory.quantity_on_hand, 9);
  const row = product();
  assert.equal(row.shelf_stock, 7);
  assert.equal(row.back_stock, 2);
  assert.equal(row.quantity_on_hand, 9);
  assert.equal(row.shelf_stock + row.back_stock, row.quantity_on_hand);
  const active = db.prepare(
    "SELECT location, SUM(quantity) AS units FROM expirations WHERE upc='036000291452' AND deleted=0 GROUP BY location ORDER BY location"
  ).all();
  assert.deepEqual(active.map((r) => [r.location, r.units]), [["backstock", 2], ["shelf", 7]]);
  // Replay returns cached response without double-applying or touching stock again.
  const replay = await handleInventoryCheck(post({
    upc: "036000291452", location: "shelf", op_id: "check-1", lots: [],
  }), env, ADMIN);
  assert.equal(replay.status, 200);
  assert.equal((await replay.json()).inventory.quantity_on_hand, 9);
  assert.equal(product().quantity_on_hand, 9);
});

test("delivery, edit/throw-away and undo keep both inventories in absolute parity", async () => {
  const { env, db, product } = makeD1();
  const created = await handleCreateEntry(post({
    upc: "036000291452", expiration_date: "2027-01-15", quantity: 6,
    location: "backstock", op_id: "add-1",
  }), env, ADMIN);
  assert.equal(created.status, 201);
  let body = await created.json();
  assert.equal(body.inventory.updated, true);
  assert.equal(body.inventory.shelf_stock, 0);
  assert.equal(body.inventory.back_stock, 6);
  assert.equal(body.inventory.quantity_on_hand, 6);
  assert.equal(product().quantity_on_hand, 6);

  const entryId = body.entry.id;
  const edited = await handleUpdateEntry(new Request("https://x.test/api/expirations/1", {
    method: "PATCH", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ quantity: 8, thrown_away: 3, op_id: "edit-1" }),
  }), env, entryId, ADMIN);
  assert.equal(edited.status, 200);
  body = await edited.json();
  assert.equal(body.inventory.updated, true);
  assert.equal(body.inventory.shelf_stock, 0);
  assert.equal(body.inventory.back_stock, 5);
  assert.equal(body.inventory.quantity_on_hand, 5);
  assert.equal(product().quantity_on_hand, 5);

  // Undo the edit through the per-user spoilage history.
  const hist = db.prepare(
    "SELECT id FROM edit_history WHERE app='spoilage' AND action='edit-checkin' ORDER BY id DESC LIMIT 1"
  ).get();
  assert.ok(hist && hist.id);
  const undone = await handleUndoSpoilage(post({ id: hist.id, op_id: "undo-1" }), env, ADMIN);
  assert.equal(undone.status, 200);
  body = await undone.json();
  assert.equal(body.inventory.updated, true);
  assert.equal(body.inventory.back_stock, 6);
  assert.equal(body.inventory.quantity_on_hand, 6);
  assert.equal(product().quantity_on_hand, 6);
  assert.equal(product().shelf_stock, 0);
});

test("inventory check confirmation endpoint falls back to an active UPC row without source label", async () => {
  const { env, db, product } = makeD1();
  db.exec("UPDATE inventory_databases SET label='Different Label' WHERE slug='dairy'");
  const res = await handleInventoryCheck(post({
    upc: "036000291452", location: "shelf", op_id: "check-fallback",
    lots: [{ expiration_date: "2027-04-01", quantity: 4 }],
  }), env, ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.inventory.updated, true);
  assert.equal(product().shelf_stock, 4);
  assert.equal(product().quantity_on_hand, 4);
});

test("desktop sync also mirrors touched UPC lots onto Barcode Inventory stock", async () => {
  const { env, product } = makeD1();
  const res = await handleSyncSpoilage(post({
    entries: [{
      client_key: "desk-check-1", cloud_id: 0, legacy_id: 0, base_rev: 0,
      upc: "036000291452", expiration_date: "2027-05-01", quantity: 3,
      location: "shelf", entry_mode: "inventory", thrown_away: 0,
      source_db: "Dairy", recorded_at: "2026-12-21T12:00:00Z",
      updated_at: "2026-12-21T12:00:00Z",
    }], deleted: [],
  }), env, ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.applied.created, 1);
  assert.equal(body.inventory.length, 1);
  assert.equal(body.inventory[0].upc, "036000291452");
  assert.equal(body.inventory[0].updated, true);
  assert.equal(body.inventory[0].shelf_stock, 3);
  assert.equal(body.inventory[0].back_stock, 0);
  assert.equal(body.inventory[0].quantity_on_hand, 3);
  const row = product();
  assert.equal(row.shelf_stock, 3);
  assert.equal(row.back_stock, 0);
  assert.equal(row.quantity_on_hand, 3);
});

test("spoilage stock lookup returns dated shelf/back/total and rejects bad UPCs", async () => {
  const { env, db } = makeD1();
  db.exec(`
    INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                             location, entry_mode, thrown_away, deleted)
    VALUES ('036000291452', '2027-01-01', 5, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'shelf', 'inventory', 1, 0),
           ('036000291452', '2027-02-01', 4, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'backstock', 'delivery', 0, 0),
           ('036000291452', '2027-03-01', 9, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'shelf', 'delivery', 0, 1);
  `);
  const ok = await handleSpoilageStock(env, new URL("https://x.test/api/spoilage/stock?upc=036000291452"));
  assert.equal(ok.status, 200);
  const body = await ok.json();
  assert.equal(body.ok, true);
  assert.equal(body.shelf_stock, 4);
  assert.equal(body.back_stock, 4);
  assert.equal(body.quantity_on_hand, 8);
  assert.equal(body.total, 8);
  assert.equal(body.lots, 2);
  assert.equal(body.source, "Dairy");
  assert.equal(body.has_data, true);
  const empty = await handleSpoilageStock(env, new URL("https://x.test/api/spoilage/stock?upc=999999999999"));
  const eb = await empty.json();
  assert.equal(empty.status, 200);
  assert.equal(eb.quantity_on_hand, 0);
  assert.equal(eb.has_data, false);
  assert.equal(eb.lots, 0);
  const bad = await handleSpoilageStock(env, new URL("https://x.test/api/spoilage/stock?upc=abc"));
  assert.equal(bad.status, 400);
});
