import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";

import {
  stockTotalsFromRows, spoilageStockTotals, syncInventoryStockFromSpoilage,
  handleSpoilageStock, reconcileSpoilageStockFromInventory,
} from "../src/stock_parity.js";
import { handleUpdateProduct } from "../src/inventory_products.js";
import {
  handleInventoryCheck, handleCreateEntry, handleUpdateEntry, handleUndoSpoilage,
  handleSyncSpoilage, handleSetEntryNote, handleAuditStock, handleReport,
  handleDeleteEntry, handleListTrash, handleRestoreTrash, handleBackstockMove,
} from "../src/spoilage.js";
import { todayInTZ, addDaysIso } from "../src/util.js";

const ADMIN = {
  id: 1, username: "admin", display_name: "Admin", role: "admin",
  permissions: {
    canWriteSpoilage: true, canDeleteSpoilage: true, canRead: true,
    canExport: true, canAuditStock: true,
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
      deleted_at TEXT NOT NULL DEFAULT '',
      created_by TEXT NOT NULL DEFAULT '',
      updated_by TEXT NOT NULL DEFAULT '',
      location TEXT NOT NULL DEFAULT 'backstock',
      entry_mode TEXT NOT NULL DEFAULT 'delivery',
      thrown_away INTEGER NOT NULL DEFAULT 0,
      note TEXT NOT NULL DEFAULT '',
      short_dated INTEGER NOT NULL DEFAULT 0,
      field_updates TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE users (
      id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, display_name TEXT, role TEXT,
      active INTEGER DEFAULT 1, legacy INTEGER DEFAULT 0, must_change_password INTEGER DEFAULT 0,
      password_hash TEXT DEFAULT '', password_salt TEXT DEFAULT '', password_iterations INTEGER DEFAULT 100000,
      email TEXT DEFAULT '', aisles_restricted INTEGER DEFAULT 0, notify_email INTEGER DEFAULT 1,
      created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', last_login_at TEXT DEFAULT '', permissions TEXT DEFAULT ''
    );
    CREATE TABLE workflow_tasks (
      id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, description TEXT DEFAULT '',
      task_type TEXT DEFAULT 'custom', status TEXT DEFAULT 'open', priority TEXT DEFAULT 'normal',
      assignee_user_id INTEGER DEFAULT 0, assignee_username TEXT DEFAULT '', assignee_name TEXT DEFAULT '',
      db_slug TEXT DEFAULT '', upc TEXT DEFAULT '', due_date TEXT DEFAULT '',
      created_by_id INTEGER DEFAULT 0, created_by TEXT DEFAULT '', created_by_name TEXT DEFAULT '',
      claimed_at TEXT DEFAULT '', claimed_by TEXT DEFAULT '', completed_at TEXT DEFAULT '',
      completed_by TEXT DEFAULT '', created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '',
      rev INTEGER DEFAULT 1, deleted INTEGER DEFAULT 0
    );
    CREATE TABLE workflow_notifications (
      id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER DEFAULT 0, username TEXT DEFAULT '',
      kind TEXT DEFAULT 'activity', title TEXT DEFAULT '', body TEXT DEFAULT '',
      task_id INTEGER DEFAULT 0, note_id INTEGER DEFAULT 0, db_slug TEXT DEFAULT '', upc TEXT DEFAULT '',
      actor_name TEXT DEFAULT '', created_at TEXT DEFAULT '', read_at TEXT DEFAULT '',
      emailed_at TEXT DEFAULT '', dedupe_key TEXT DEFAULT ''
    );
    CREATE TABLE inventory_databases (
      slug TEXT PRIMARY KEY, label TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
      rev INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE inventory_categories (
      id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
      deleted INTEGER NOT NULL DEFAULT 0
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
    INSERT INTO users (id, username, display_name, role, active, must_change_password, email, aisles_restricted, notify_email, created_at, updated_at)
    VALUES (1, 'admin1', 'Admin One', 'admin', 1, 0, 'admin1@example.test', 0, 1, '2026-12-20T10:00:00Z', '2026-12-20T10:00:00Z'),
           (2, 'admin2', 'Admin Two', 'admin', 1, 0, 'admin2@example.test', 0, 1, '2026-12-20T10:00:00Z', '2026-12-20T10:00:00Z');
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

test("dual shelf/backstock delivery creates both lots, records history and syncs stock", async () => {
  const { env, db, product } = makeD1();
  const res = await handleCreateEntry(post({
    upc: "036000291452", expiration_date: "2027-01-15", shelf: 4, backstock: 6,
    op_id: "dual-add-1",
  }), env, ADMIN);
  assert.equal(res.status, 201);
  const body = await res.json();
  assert.equal(body.entries.length, 2);
  assert.deepEqual(body.entries.map((e) => [e.location, e.quantity]),
    [["shelf", 4], ["backstock", 6]]);
  assert.equal(body.entry.id, body.entries[0].id);
  assert.equal(body.shelf, 4);
  assert.equal(body.backstock, 6);
  assert.equal(body.inventory.updated, true);
  assert.equal(body.inventory.shelf_stock, 4);
  assert.equal(body.inventory.back_stock, 6);
  assert.equal(body.inventory.quantity_on_hand, 10);
  assert.equal(product().quantity_on_hand, 10);
  const rows = db.prepare(
    "SELECT location, quantity, entry_mode FROM expirations WHERE upc='036000291452' AND deleted=0 ORDER BY location"
  ).all();
  assert.deepEqual(rows.map((r) => [r.location, r.quantity, r.entry_mode]),
    [["backstock", 6, "delivery"], ["shelf", 4, "delivery"]]);
  const hist = db.prepare(
    "SELECT COUNT(*) AS n FROM edit_history WHERE action='add-checkin'"
  ).get();
  assert.equal(hist.n, 2);
  const acts = db.prepare(
    "SELECT COUNT(*) AS n FROM activity_log WHERE action='add-checkin'"
  ).get();
  assert.equal(acts.n, 1);

  // One-sided entry only creates the location with stock; both zero is rejected.
  const one = await handleCreateEntry(post({
    upc: "036000291452", expiration_date: "2027-01-16", shelf: 0, backstock: 2,
    op_id: "dual-add-2",
  }), env, ADMIN);
  assert.equal(one.status, 201);
  const oneBody = await one.json();
  assert.equal(oneBody.entries.length, 1);
  assert.equal(oneBody.entries[0].location, "backstock");
  const zero = await handleCreateEntry(post({
    upc: "036000291452", expiration_date: "2027-01-16", shelf: 0, backstock: 0,
    op_id: "dual-add-3",
  }), env, ADMIN);
  assert.equal(zero.status, 400);
});

test("short-dated delivery flags the row, red-flag report and urgent admin task", async () => {
  const { env, db } = makeD1();
  const today = todayInTZ("America/New_York");
  const exp = addDaysIso(today, 8);
  let res = await handleCreateEntry(post({
    upc: "036000291452", expiration_date: exp, shelf: 2, backstock: 1,
    op_id: "short-date-1",
  }), env, ADMIN);
  assert.equal(res.status, 201);
  let body = await res.json();
  assert.equal(body.short_dated, true);
  assert.equal(body.entries.every((e) => Number(e.short_dated) === 1), true);
  assert.ok(body.task);
  assert.equal(body.task.title, "Contact vendor for credit, investigate short-dated products");
  assert.equal(body.task.priority, "urgent");
  assert.equal(body.task.task_type, "receiving");
  assert.equal(body.task.db_slug, "dairy");
  assert.equal(body.task.upc, "036000291452");
  assert.match(body.task.description, /@admin1/);
  assert.match(body.task.description, /@admin2/);
  assert.match(body.task.description, /Aisle: Dairy \(dairy\)/);
  const taskRow = db.prepare("SELECT * FROM workflow_tasks").get();
  assert.equal(taskRow.title, "Contact vendor for credit, investigate short-dated products");
  assert.equal(taskRow.priority, "urgent");
  assert.equal(taskRow.db_slug, "dairy");
  assert.equal(taskRow.assignee_username, "admin1");
  const notes = db.prepare(
    "SELECT user_id, kind FROM workflow_notifications ORDER BY user_id"
  ).all();
  assert.deepEqual(notes.map((n) => [n.user_id, n.kind]),
    [[1, "task_assigned"], [2, "task_assigned"]]);

  const report = await (await handleReport(env, new URL("https://x.test/api/report?days=10"))).json();
  assert.equal(report.short_date_flags.length, 1);
  assert.equal(report.short_date_flags[0].upc, "036000291452");
  assert.equal(report.short_date_flags[0].units, 3);
  assert.deepEqual(report.short_date_flags[0].dates, [exp]);

  // 9 days out is not short-dated: no flag and no extra task.
  res = await handleCreateEntry(post({
    upc: "036000291452", expiration_date: addDaysIso(today, 9), shelf: 1, backstock: 0,
    op_id: "short-date-2",
  }), env, ADMIN);
  assert.equal(res.status, 201);
  body = await res.json();
  assert.ok(!body.short_dated);
  assert.ok(!body.task);
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM workflow_tasks").get().n, 1);
  const latest = db.prepare(
    "SELECT short_dated FROM expirations ORDER BY id DESC LIMIT 1"
  ).get();
  assert.equal(latest.short_dated, 0);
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

test("shared note updates every lot in a merged product/date group and undo restores it", async () => {
  const { env, db } = makeD1();
  db.exec(`
    INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                             location, entry_mode, thrown_away, note, deleted)
    VALUES ('036000291452', '2027-01-10', 3, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'shelf', 'delivery', 0, '', 0),
           ('036000291452', '2027-01-10', 2, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'backstock', 'delivery', 0, '', 0),
           ('036000291452', '2027-02-10', 4, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'shelf', 'delivery', 0, 'Other date', 0);
  `);
  const res = await handleSetEntryNote(post({
    upc: "036000291452", expiration_date: "2027-01-10",
    note: "  Check rotation  ", op_id: "note-1",
  }), env, ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.note, "Check rotation");
  assert.equal(body.updated, true);
  const rows = db.prepare(
    "SELECT expiration_date, note FROM expirations WHERE upc='036000291452' AND deleted=0 ORDER BY expiration_date, id"
  ).all();
  assert.deepEqual(rows.map((r) => r.note), ["Check rotation", "Check rotation", "Other date"]);
  const replay = await handleSetEntryNote(post({
    upc: "036000291452", expiration_date: "2027-01-10",
    note: "ignored replay", op_id: "note-1",
  }), env, ADMIN);
  assert.equal(replay.status, 200);
  assert.equal((await replay.json()).note, "Check rotation");
  const hist = db.prepare(
    "SELECT id FROM edit_history WHERE app='spoilage' AND action='note-edit' ORDER BY id DESC LIMIT 1"
  ).get();
  assert.ok(hist && hist.id);
  const undone = await handleUndoSpoilage(post({ id: hist.id, op_id: "undo-note" }), env, ADMIN);
  assert.equal(undone.status, 200);
  const afterUndo = db.prepare(
    "SELECT note FROM expirations WHERE upc='036000291452' AND expiration_date='2027-01-10' AND deleted=0"
  ).all();
  assert.deepEqual(afterUndo.map((r) => r.note), ["", ""]);
  const readonly = { ...ADMIN, role: "readonly", permissions: { ...ADMIN.permissions, canWriteSpoilage: false } };
  const denied = await handleSetEntryNote(post({
    upc: "036000291452", expiration_date: "2027-01-10", note: "nope", op_id: "note-deny",
  }), env, readonly);
  assert.equal(denied.status, 403);
});

test("admin-only audit stock replaces date lots, preserves notes, mirrors inventory and undoes", async () => {
  const { env, db, product } = makeD1();
  db.exec(`
    INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                             location, entry_mode, thrown_away, note, deleted)
    VALUES ('036000291452', '2027-01-10', 5, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'shelf', 'delivery', 1, 'Rotate', 0),
           ('036000291452', '2027-01-10', 3, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'backstock', 'delivery', 0, 'Rotate', 0),
           ('036000291452', '2027-02-10', 4, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'shelf', 'delivery', 0, 'Other date', 0);
  `);
  const staff = {
    ...ADMIN, role: "staff",
    permissions: { ...ADMIN.permissions, canAuditStock: false, canDeleteSpoilage: false },
  };
  const denied = await handleAuditStock(post({
    upc: "036000291452", expiration_date: "2027-01-10",
    shelf: 2, backstock: 6, op_id: "audit-deny",
  }), env, staff);
  assert.equal(denied.status, 403);

  const res = await handleAuditStock(post({
    upc: "036000291452", expiration_date: "2027-01-10",
    shelf: 2, backstock: 6, op_id: "audit-1",
  }), env, ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.shelf, 2);
  assert.equal(body.backstock, 6);
  assert.equal(body.inventory.updated, true);
  assert.equal(body.inventory.shelf_stock, 6);
  assert.equal(body.inventory.back_stock, 6);
  assert.equal(body.inventory.quantity_on_hand, 12);
  assert.equal(product().quantity_on_hand, 12);
  const dateRows = db.prepare(
    "SELECT location, quantity, thrown_away, note, entry_mode FROM expirations WHERE upc='036000291452' AND expiration_date='2027-01-10' AND deleted=0 ORDER BY location"
  ).all();
  assert.deepEqual(dateRows.map((r) => [r.location, r.quantity, r.thrown_away, r.note, r.entry_mode]), [
    ["backstock", 6, 0, "Rotate", "inventory"],
    ["shelf", 2, 0, "Rotate", "inventory"],
  ]);
  const other = db.prepare(
    "SELECT quantity, thrown_away, note FROM expirations WHERE upc='036000291452' AND expiration_date='2027-02-10' AND deleted=0"
  ).get();
  assert.deepEqual([other.quantity, other.thrown_away, other.note], [4, 0, "Other date"]);
  const replay = await handleAuditStock(post({
    upc: "036000291452", expiration_date: "2027-01-10",
    shelf: 99, backstock: 99, op_id: "audit-1",
  }), env, ADMIN);
  assert.equal(replay.status, 200);
  assert.equal(product().quantity_on_hand, 12);

  const hist = db.prepare(
    "SELECT id, changes_json FROM edit_history WHERE app='spoilage' AND action='audit-stock' ORDER BY id DESC LIMIT 1"
  ).get();
  assert.ok(hist && hist.id);
  assert.deepEqual(JSON.parse(hist.changes_json).total, { before: 7, after: 8 });
  const undone = await handleUndoSpoilage(post({ id: hist.id, op_id: "undo-audit" }), env, ADMIN);
  assert.equal(undone.status, 200);
  const restored = db.prepare(
    "SELECT location, quantity, thrown_away, note FROM expirations WHERE upc='036000291452' AND expiration_date='2027-01-10' AND deleted=0 ORDER BY location"
  ).all();
  assert.deepEqual(restored.map((r) => [r.location, r.quantity, r.thrown_away, r.note]), [
    ["backstock", 3, 0, "Rotate"],
    ["shelf", 5, 1, "Rotate"],
  ]);
  assert.equal(product().shelf_stock, 8);
  assert.equal(product().back_stock, 3);
  assert.equal(product().quantity_on_hand, 11);
});

test("inventory check preserves the shared note for matching expiration dates", async () => {
  const { env, db } = makeD1();
  db.exec(`
    INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                             location, entry_mode, thrown_away, note, deleted)
    VALUES ('036000291452', '2027-02-01', 5, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'shelf', 'delivery', 0, 'Keep me', 0);
  `);
  const res = await handleInventoryCheck(post({
    upc: "036000291452", location: "shelf", op_id: "check-note",
    lots: [{ expiration_date: "2027-02-01", quantity: 3 }, { expiration_date: "2027-03-01", quantity: 2 }],
  }), env, ADMIN);
  assert.equal(res.status, 200);
  const rows = db.prepare(
    "SELECT expiration_date, note FROM expirations WHERE upc='036000291452' AND deleted=0 ORDER BY expiration_date"
  ).all();
  assert.deepEqual(rows.map((r) => [r.expiration_date, r.note]), [
    ["2027-02-01", "Keep me"],
    ["2027-03-01", ""],
  ]);
});

test("desktop sync carries shared notes both ways with per-field conflicts", async () => {
  const { env, db } = makeD1();
  const base = {
    client_key: "desk-note-1", cloud_id: 0, legacy_id: 0, base_rev: 0,
    upc: "036000291452", expiration_date: "2027-06-01", quantity: 3,
    location: "shelf", entry_mode: "inventory", thrown_away: 0,
    source_db: "Dairy", note: "First note",
    recorded_at: "2026-12-21T12:00:00Z", updated_at: "2026-12-21T12:00:00Z",
  };
  let res = await handleSyncSpoilage(post({ entries: [base], deleted: [] }), env, ADMIN);
  assert.equal(res.status, 200);
  let body = await res.json();
  assert.equal(body.applied.created, 1);
  assert.equal(body.entries[0].note, "First note");
  const cloudId = body.entries[0].id;
  res = await handleSyncSpoilage(post({
    entries: [{
      ...base, cloud_id: cloudId, base_rev: 1,
      base_fields: {
        expiration_date: base.expiration_date, quantity: 3, location: "shelf",
        entry_mode: "inventory", thrown_away: 0, source_db: "Dairy", note: "First note",
      },
      note: "Desktop update", updated_at: "2026-12-21T12:05:00Z",
    }], deleted: [],
  }), env, ADMIN);
  assert.equal(res.status, 200);
  body = await res.json();
  assert.equal(body.applied.updated, 1);
  assert.equal(body.entries[0].note, "Desktop update");
  // Web changes the note; a stale desktop sync keeps the cloud value + conflict.
  const noteRes = await handleSetEntryNote(post({
    upc: "036000291452", expiration_date: "2027-06-01", note: "Web note", op_id: "web-note",
  }), env, ADMIN);
  assert.equal(noteRes.status, 200);
  res = await handleSyncSpoilage(post({
    entries: [{
      ...base, cloud_id: cloudId, base_rev: 2,
      base_fields: {
        expiration_date: base.expiration_date, quantity: 3, location: "shelf",
        entry_mode: "inventory", thrown_away: 0, source_db: "Dairy", note: "Desktop update",
      },
      note: "Stale desktop", updated_at: "2026-12-21T12:10:00Z",
    }], deleted: [],
  }), env, ADMIN);
  assert.equal(res.status, 200);
  body = await res.json();
  assert.ok(body.conflicts.some((c) => c.field === "note" && c.label === "Note"));
  const row = db.prepare("SELECT note FROM expirations WHERE id = ?").get(cloudId);
  assert.equal(row.note, "Web note");
});

test("inventory stock override reconciles tracked spoilage lots and preserves dates", async () => {
  const { env, db } = makeD1();
  db.exec(`
    INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                             location, entry_mode, thrown_away, deleted, rev)
    VALUES ('036000291452', '2027-01-10', 8, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'shelf', 'inventory', 2, 0, 1),
           ('036000291452', '2027-02-10', 5, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'backstock', 'inventory', 0, 0, 1),
           ('036000291452', '2027-03-10', 9, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'shelf', 'inventory', 0, 1, 1);
  `);
  const res = await reconcileSpoilageStockFromInventory(env, {
    upc: "036000291452", shelf: 5, backstock: 2, sourceDb: "Dairy",
    auth: { ...ADMIN, via: "session" }, create: false,
  });
  assert.equal(res.ok, true);
  assert.equal(res.changed, true);
  assert.equal(res.shelf_stock, 5);
  assert.equal(res.back_stock, 2);
  assert.equal(res.quantity_on_hand, 7);
  assert.equal(res.total, 7);
  assert.equal(res.updated, 2);
  assert.equal(res.deleted, 0);
  const active = db.prepare(
    "SELECT * FROM expirations WHERE upc='036000291452' AND deleted=0 ORDER BY expiration_date"
  ).all();
  assert.equal(active.length, 2);
  assert.equal(active[0].expiration_date, "2027-01-10");
  assert.equal(active[0].quantity, 7); // 8 - 1, thrown_away=2 preserved → 5 remaining
  assert.equal(active[0].thrown_away, 2);
  assert.equal(active[1].expiration_date, "2027-02-10");
  assert.equal(active[1].quantity, 2);
  const deleted = db.prepare(
    "SELECT * FROM expirations WHERE upc='036000291452' AND deleted=1 ORDER BY expiration_date"
  ).all();
  assert.equal(deleted.length, 1);
  assert.equal(deleted[0].expiration_date, "2027-03-10"); // pre-existing deleted lot untouched
  const audit = db.prepare(
    "SELECT * FROM activity_log WHERE action='inventory-override' AND target='036000291452'"
  ).all();
  assert.equal(audit.length, 1);
});

test("inventory stock override creates placeholder lots only with create=true and skips untracked bulk changes", async () => {
  const { env, db } = makeD1();
  const skipped = await reconcileSpoilageStockFromInventory(env, {
    upc: "036000291452", shelf: 3, backstock: 0, sourceDb: "Dairy", create: false,
  });
  assert.equal(skipped.ok, true);
  assert.equal(skipped.changed, false);
  assert.equal(skipped.skipped, true);
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM expirations").get().n, 0);
  const created = await reconcileSpoilageStockFromInventory(env, {
    upc: "036000291452", shelf: 3, backstock: 1, sourceDb: "Dairy",
    auth: { ...ADMIN, via: "session" }, create: true,
  });
  assert.equal(created.ok, true);
  assert.equal(created.changed, true);
  assert.equal(created.shelf_stock, 3);
  assert.equal(created.back_stock, 1);
  assert.equal(created.quantity_on_hand, 4);
  assert.equal(created.created, 2);
  const rows = db.prepare(
    "SELECT * FROM expirations WHERE upc='036000291452' AND deleted=0 ORDER BY location"
  ).all();
  assert.equal(rows.length, 2);
  assert.deepEqual(rows.map((r) => r.location), ["backstock", "shelf"]);
  assert.equal(rows[0].expiration_date, "9999-12-31");
  assert.equal(rows[0].note, "Inventory override — verify expiration date");
});

test("web session audit override mirrors spoilage even when inventory values are unchanged; token requests skip server mirror", async () => {
  const { env, db, product } = makeD1();
  db.exec(`
    INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                             location, entry_mode, thrown_away, deleted, rev)
    VALUES ('036000291452', '2027-01-10', 6, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'shelf', 'inventory', 0, 0, 1),
           ('036000291452', '2027-02-10', 5, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z', 'backstock', 'inventory', 0, 0, 1);
  `);
  const cookieAuth = {
    ...ADMIN, via: "session", device: "web",
    permissions: { ...ADMIN.permissions, canWriteInventory: true },
  };
  const req = new Request("https://x.test/api/inventory/products/036000291452?db=dairy", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      quantity_on_hand: 18, shelf_stock: 9, back_stock: 9,
      reconcile_spoilage: true,
    }),
  });
  const res = await handleUpdateProduct(req, env, "036000291452",
    new URL("https://x.test/api/inventory/products/036000291452?db=dairy"), cookieAuth);
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.spoilage.ok, true);
  assert.equal(data.spoilage.quantity_on_hand, 18);
  assert.equal(data.spoilage.shelf_stock, 9);
  assert.equal(data.spoilage.back_stock, 9);
  const active = db.prepare(
    "SELECT * FROM expirations WHERE upc='036000291452' AND deleted=0 ORDER BY expiration_date"
  ).all();
  assert.equal(active.length, 2);
  assert.equal(active[0].expiration_date, "2027-01-10");
  assert.equal(active[0].quantity, 9);
  assert.equal(active[1].quantity, 9);
  assert.equal(product().quantity_on_hand, 18);

  // Token clients (desktop) handle their own local spoilage store + sync, so
  // the server-side mirror is skipped and the response does not include it.
  db.exec("UPDATE expirations SET quantity = 9");
  const tokenAuth = { ...ADMIN, via: "token", permissions: cookieAuth.permissions };
  const tokenReq = new Request("https://x.test/api/inventory/products/036000291452?db=dairy", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      quantity_on_hand: 18, shelf_stock: 9, back_stock: 9,
      reconcile_spoilage: true,
    }),
  });
  const tokenRes = await handleUpdateProduct(tokenReq, env, "036000291452",
    new URL("https://x.test/api/inventory/products/036000291452?db=dairy"), tokenAuth);
  assert.equal(tokenRes.status, 200);
  const tokenData = await tokenRes.json();
  assert.equal(tokenData.spoilage, undefined);
});

test("spoilage cloud sync with skip_inventory_mirror updates lots without overwriting inventory", async () => {
  const { env, db, product } = makeD1();
  const res = await handleSyncSpoilage(post({
    skip_inventory_mirror: true,
    entries: [{
      client_key: "desk-skip-mirror-1", cloud_id: 0, legacy_id: 0, base_rev: 0,
      upc: "036000291452", expiration_date: "2027-07-01", quantity: 7,
      location: "shelf", entry_mode: "inventory", thrown_away: 0,
      source_db: "Dairy", note: "",
      recorded_at: "2026-12-26T00:00:00Z", updated_at: "2026-12-26T00:00:00Z",
    }],
    deleted: [],
  }), env, ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.ok, true);
  assert.equal(body.applied.created, 1);
  assert.deepEqual(body.inventory, []);
  const row = product();
  assert.equal(row.shelf_stock, 9);
  assert.equal(row.back_stock, 9);
  assert.equal(row.quantity_on_hand, 18);
  await spoilageStockTotals(env, "036000291452");
  const lots = db.prepare(
    "SELECT * FROM expirations WHERE upc='036000291452' AND deleted=0"
  ).all();
  assert.equal(lots.length, 1);
  assert.equal(lots[0].quantity, 7);
});

test("spoilage Trash can keeps deletes for 14 days, restores, and purges older entries", async () => {
  const { env, db } = makeD1();
  db.prepare(
    `INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                              location, entry_mode, thrown_away, note, deleted, deleted_at, rev, client_key)
     VALUES ('036000291452', '2027-02-01', 4, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z',
             'shelf', 'delivery', 0, '', 0, '', 1, 'trash-web-1')`
  ).run();
  const id = Number(db.prepare("SELECT id FROM expirations WHERE client_key='trash-web-1'").get().id);

  const del = await handleDeleteEntry(post({ op_id: "trash-del-1" }), env, id, ADMIN);
  assert.equal(del.status, 200);
  let row = db.prepare("SELECT deleted, deleted_at FROM expirations WHERE id = ?").get(id);
  assert.equal(Number(row.deleted), 1);
  assert.ok(row.deleted_at);

  let res = await handleListTrash(env);
  let data = await res.json();
  assert.equal(res.status, 200);
  assert.equal(data.retention_days, 14);
  assert.equal(data.entries.length, 1);
  assert.equal(data.entries[0].id, id);
  assert.equal(data.entries[0].upc, "036000291452");
  assert.equal(data.entries[0].quantity, 4);
  assert.ok(data.entries[0].deleted_at);
  assert.ok(data.entries[0].days_left >= 13);

  const staff = { ...ADMIN, permissions: { ...ADMIN.permissions, canDeleteSpoilage: false } };
  const denied = await handleRestoreTrash(post({ id, op_id: "trash-restore-denied" }), env, staff);
  assert.equal(denied.status, 403);

  const restore = await handleRestoreTrash(post({ id, op_id: "trash-restore-1" }), env, ADMIN);
  assert.equal(restore.status, 200);
  const restored = await restore.json();
  assert.equal(restored.ok, true);
  assert.equal(restored.entry.id, id);
  assert.equal(restored.entry.upc, "036000291452");
  row = db.prepare("SELECT deleted, deleted_at FROM expirations WHERE id = ?").get(id);
  assert.equal(Number(row.deleted), 0);
  assert.equal(row.deleted_at, "");
  data = await (await handleListTrash(env)).json();
  assert.equal(data.entries.length, 0);

  // Delete again and age the Trash snapshot past 14 days -> auto purged.
  await handleDeleteEntry(post({ op_id: "trash-del-2" }), env, id, ADMIN);
  const old = new Date(Date.now() - 15 * 86400000).toISOString();
  db.prepare("UPDATE expirations SET deleted_at = ? WHERE id = ?").run(old, id);
  data = await (await handleListTrash(env)).json();
  assert.equal(data.purged, 1);
  assert.equal(data.entries.length, 0);
  assert.equal(db.prepare("SELECT id FROM expirations WHERE id = ?").get(id), undefined);
  const gone = await handleRestoreTrash(post({ id, op_id: "trash-restore-old" }), env, ADMIN);
  assert.equal(gone.status, 404);
});

test("spoilage cloud sync carries deleted_at for Trash and excludes non-trash tombstones", async () => {
  const { env, db } = makeD1();
  db.prepare(
    `INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                              location, entry_mode, thrown_away, note, deleted, deleted_at, rev, client_key)
     VALUES ('036000291452', '2027-02-02', 5, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z',
             'shelf', 'delivery', 0, '', 0, '', 1, 'sync-trash-1')`
  ).run();
  const stamp = "2026-12-20T12:00:00Z";
  const res = await handleSyncSpoilage(post({
    skip_inventory_mirror: true,
    entries: [],
    deleted: [{ cloud_id: 0, client_key: "sync-trash-1", deleted_at: stamp }],
  }), env, ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.ok, true);
  assert.equal(body.applied.deleted, 1);
  const row = db.prepare("SELECT deleted, deleted_at FROM expirations WHERE client_key = 'sync-trash-1'").get();
  assert.equal(Number(row.deleted), 1);
  assert.equal(row.deleted_at, stamp);
  const list = await (await handleListTrash(env)).json();
  assert.equal(list.entries.length, 1);
  assert.equal(list.entries[0].deleted_at, stamp);
  assert.equal(list.entries[0].client_key, "sync-trash-1");
  assert.ok(list.entries[0].days_left >= 1);

  // A tombstone without deleted_at (audit/lot replacement) is not Trash.
  db.prepare(
    `INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                              location, entry_mode, thrown_away, note, deleted, deleted_at, rev, client_key)
     VALUES ('012000161155', '2027-02-03', 2, 'Chips', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z',
             'shelf', 'delivery', 0, '', 0, '', 1, 'sync-nontrash-1')`
  ).run();
  const res2 = await handleSyncSpoilage(post({
    skip_inventory_mirror: true,
    entries: [],
    deleted: [{ cloud_id: 0, client_key: "sync-nontrash-1", deleted_at: "" }],
  }), env, ADMIN);
  assert.equal(res2.status, 200);
  const row2 = db.prepare("SELECT deleted, deleted_at FROM expirations WHERE client_key = 'sync-nontrash-1'").get();
  assert.equal(Number(row2.deleted), 1);
  assert.equal(row2.deleted_at, "");
  const list2 = await (await handleListTrash(env)).json();
  assert.equal(list2.entries.length, 1);
  assert.equal(list2.entries[0].client_key, "sync-trash-1");
});


test("back-stocker moves backstock lots to shelf FEFO, never touches inventory, and undoes", async () => {
  const { env, db, product } = makeD1();
  db.exec(`
    INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                             location, entry_mode, thrown_away, note, deleted)
    VALUES ('036000291452', '2027-01-01', 3, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z',
            'shelf', 'delivery', 1, 'Shelf lot', 0),
           ('036000291452', '2027-01-10', 5, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z',
            'backstock', 'delivery', 0, 'Older backstock', 0),
           ('036000291452', '2027-02-10', 4, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z',
            'backstock', 'delivery', 0, 'Newer backstock', 0),
           ('036000291452', '2027-01-15', 9, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z',
            'shelf', 'spoilage', 9, 'Daily spoilage marker', 0);
  `);
  const readonly = {
    ...ADMIN, role: "readonly",
    permissions: { ...ADMIN.permissions, canWriteSpoilage: false },
  };
  const denied = await handleBackstockMove(post({
    upc: "036000291452", shelf: 7, op_id: "bs-deny",
  }), env, readonly);
  assert.equal(denied.status, 403);

  assert.deepEqual(await spoilageStockTotals(env, "036000291452"), { shelf: 2, backstock: 9, total: 11 });
  const res = await handleBackstockMove(post({
    upc: "036000291452", shelf: 7,
    base_shelf: 2, base_backstock: 9, op_id: "bs-1",
  }), env, ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.moved, 5);
  assert.equal(body.shelf, 7);
  assert.equal(body.backstock, 4);
  assert.equal(body.total, 11);
  assert.equal(body.inventory_changed, false);
  assert.deepEqual(body.moved_lots, [
    { id: body.moved_lots[0].id, expiration_date: "2027-01-10", quantity: 5,
      from: "backstock", to: "shelf", whole_lot: true },
  ]);
  assert.deepEqual(await spoilageStockTotals(env, "036000291452"), { shelf: 7, backstock: 4, total: 11 });

  // FEFO picked the older backstock lot (whole-lot move keeps its id).
  const older = db.prepare(
    "SELECT location, quantity, thrown_away, note FROM expirations WHERE upc='036000291452' AND expiration_date='2027-01-10' AND deleted=0"
  ).get();
  assert.deepEqual([older.location, older.quantity, older.thrown_away, older.note], ["shelf", 5, 0, "Older backstock"]);
  const newer = db.prepare(
    "SELECT location, quantity FROM expirations WHERE upc='036000291452' AND expiration_date='2027-02-10' AND deleted=0"
  ).get();
  assert.deepEqual([newer.location, newer.quantity], ["backstock", 4]);

  // Barcode Inventory numbers are untouched.
  assert.deepEqual([product().shelf_stock, product().back_stock, product().quantity_on_hand], [9, 9, 18]);
  assert.ok(!("inventory" in body));

  // Replay is idempotent.
  const replay = await handleBackstockMove(post({ upc: "036000291452", shelf: 99, op_id: "bs-1" }), env, ADMIN);
  assert.equal(replay.status, 200);
  assert.equal((await replay.json()).shelf, 7);
  assert.deepEqual(await spoilageStockTotals(env, "036000291452"), { shelf: 7, backstock: 4, total: 11 });

  // Stale base counts conflict.
  const stale = await handleBackstockMove(post({
    upc: "036000291452", shelf: 8, base_shelf: 2, base_backstock: 9, op_id: "bs-stale",
  }), env, ADMIN);
  assert.equal(stale.status, 409);

  const hist = db.prepare(
    "SELECT id, changes_json, summary FROM edit_history WHERE app='spoilage' AND action='backstock-move' ORDER BY id DESC LIMIT 1"
  ).get();
  assert.ok(hist && hist.id);
  const changes = JSON.parse(hist.changes_json);
  assert.deepEqual(changes.moved, { before: 0, after: 5 });
  assert.deepEqual(changes.total, { before: 11, after: 11 });
  const act = db.prepare(
    "SELECT action, detail FROM activity_log WHERE action='backstock-move' ORDER BY id DESC LIMIT 1"
  ).get();
  assert.ok(act && /moved 5 unit\(s\) backstock → shelf/.test(act.detail));

  // Undo restores the original split and still leaves Barcode Inventory alone.
  const undone = await handleUndoSpoilage(post({ id: hist.id, op_id: "undo-bs" }), env, ADMIN);
  assert.equal(undone.status, 200);
  const undoBody = await undone.json();
  assert.equal(undoBody.action_taken, "undo-backstock-move");
  assert.equal(undoBody.inventory, null);
  assert.deepEqual(await spoilageStockTotals(env, "036000291452"), { shelf: 2, backstock: 9, total: 11 });
  const restored = db.prepare(
    "SELECT location, quantity, note FROM expirations WHERE upc='036000291452' AND expiration_date='2027-01-10' AND deleted=0"
  ).get();
  assert.deepEqual([restored.location, restored.quantity, restored.note], ["backstock", 5, "Older backstock"]);
  assert.deepEqual([product().shelf_stock, product().back_stock, product().quantity_on_hand], [9, 9, 18]);
});

test("back-stocker splits partial lots, accepts backstock/move counts, and rejects invalid changes", async () => {
  const { env, db, product } = makeD1();
  db.exec(`
    INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                             location, entry_mode, thrown_away, note, deleted)
    VALUES ('036000291452', '2027-01-05', 10, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z',
            'backstock', 'inventory', 2, 'Rotate', 0);
  `);
  // Shelf above total / no change / backstock increase are rejected.
  const above = await handleBackstockMove(post({ upc: "036000291452", shelf: 9, op_id: "bs-above" }), env, ADMIN);
  assert.equal(above.status, 400);
  assert.match((await above.json()).message, /above the total stock \(8\)/);
  const noChange = await handleBackstockMove(post({ upc: "036000291452", shelf: 0, op_id: "bs-same" }), env, ADMIN);
  assert.equal(noChange.status, 400);
  assert.match((await noChange.json()).message, /No change/);

  // Enter the new backstock count (3) -> shelf becomes 5; throws are preserved.
  const res = await handleBackstockMove(post({ upc: "036000291452", backstock: 3, op_id: "bs-2" }), env, ADMIN);
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.moved, 5);
  assert.equal(body.shelf, 5);
  assert.equal(body.backstock, 3);
  assert.deepEqual(body.moved_lots[0].whole_lot, false);
  const rows = db.prepare(
    "SELECT location, quantity, thrown_away, note, entry_mode, expiration_date FROM expirations WHERE upc='036000291452' AND deleted=0 ORDER BY location"
  ).all();
  assert.deepEqual(rows.map((r) => [r.location, r.quantity, r.thrown_away, r.note, r.entry_mode, r.expiration_date]), [
    ["backstock", 5, 2, "Rotate", "inventory", "2027-01-05"],
    ["shelf", 5, 0, "Rotate", "inventory", "2027-01-05"],
  ]);
  assert.deepEqual(await spoilageStockTotals(env, "036000291452"), { shelf: 5, backstock: 3, total: 8 });

  // Shelf cannot decrease and backstock cannot increase after the move.
  const down = await handleBackstockMove(post({ upc: "036000291452", shelf: 2, op_id: "bs-down" }), env, ADMIN);
  assert.equal(down.status, 400);
  assert.match((await down.json()).message, /only moves stock from backstock to the shelf/);
  const up = await handleBackstockMove(post({ upc: "036000291452", backstock: 5, op_id: "bs-up" }), env, ADMIN);
  assert.equal(up.status, 400);
  assert.match((await up.json()).message, /only moves stock from backstock to the shelf/);

  // A second product can move with the `move` units form.
  db.exec(`
    INSERT INTO inventory_products
      (db_slug, upc, title, brand, category, size, shelf_stock, back_stock,
       quantity_on_hand, rev, deleted, field_updates)
    VALUES ('dairy', '012000161155', 'Tortilla Chips', 'Late July', 'Chips', '14 oz',
            0, 4, 4, 1, 0, '{}');
    INSERT INTO expirations (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
                             location, entry_mode, thrown_away, note, deleted)
    VALUES ('012000161155', '2027-03-01', 4, 'Dairy', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z',
            'backstock', 'delivery', 0, '', 0);
  `);
  const moved = await handleBackstockMove(post({ upc: "012000161155", move: 3, op_id: "bs-3" }), env, ADMIN);
  assert.equal(moved.status, 200);
  const movedBody = await moved.json();
  assert.equal(movedBody.moved, 3);
  assert.equal(movedBody.shelf, 3);
  assert.equal(movedBody.backstock, 1);
  const tooMuch = await handleBackstockMove(post({ upc: "012000161155", move: 5, op_id: "bs-4" }), env, ADMIN);
  assert.equal(tooMuch.status, 400);
  assert.match((await tooMuch.json()).message, /Not enough backstock/);
  assert.equal(product().quantity_on_hand, 18);
  const chips = db.prepare(
    "SELECT shelf_stock, back_stock, quantity_on_hand FROM inventory_products WHERE upc='012000161155'"
  ).get();
  assert.deepEqual([chips.shelf_stock, chips.back_stock, chips.quantity_on_hand], [0, 4, 4]);
});
