import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";

import { buildDataQualityFindings, findingSummaryText } from "../public/co-pos/lib/dq_inbox.js";
import {
  handleDataQualityInbox, handleDataQualitySync, handleDataQualityDismiss,
} from "../src/data_quality_inbox.js";
import { permissionsFor } from "../src/util.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CODE = "999000111001";
const ADMIN = { id: 1, username: "admin", display_name: "Admin", role: "admin", permissions: permissionsFor("admin") };
const STAFF = { id: 2, username: "staff", display_name: "Staff", role: "staff", permissions: permissionsFor("staff") };
const READONLY = { id: 3, username: "ro", display_name: "RO", role: "readonly", permissions: permissionsFor("readonly") };

function makeD1(migrate = true) {
  const db = new DatabaseSync(":memory:");
  db.exec(`
    CREATE TABLE activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT,
      device TEXT, action TEXT, db_slug TEXT, target TEXT, detail TEXT);
    CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, display_name TEXT, role TEXT,
      email TEXT, active INTEGER DEFAULT 1, aisles_restricted INTEGER DEFAULT 0, notify_email INTEGER DEFAULT 1,
      permissions TEXT DEFAULT '{}', created_at TEXT, updated_at TEXT, last_login_at TEXT,
      must_change_password INTEGER DEFAULT 0, legacy INTEGER DEFAULT 0);
    CREATE TABLE workflow_notifications (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER DEFAULT 0,
      username TEXT DEFAULT '', kind TEXT DEFAULT '', title TEXT DEFAULT '', body TEXT DEFAULT '',
      task_id INTEGER DEFAULT 0, note_id INTEGER DEFAULT 0, db_slug TEXT DEFAULT '', upc TEXT DEFAULT '',
      actor_name TEXT DEFAULT '', created_at TEXT DEFAULT '', dedupe_key TEXT DEFAULT '',
      read_at TEXT DEFAULT '', emailed_at TEXT DEFAULT '');
    CREATE TABLE workflow_tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
      description TEXT NOT NULL DEFAULT '', task_type TEXT NOT NULL DEFAULT 'custom',
      status TEXT NOT NULL DEFAULT 'open', priority TEXT NOT NULL DEFAULT 'normal',
      assignee_user_id INTEGER NOT NULL DEFAULT 0, assignee_username TEXT NOT NULL DEFAULT '',
      assignee_name TEXT NOT NULL DEFAULT '', db_slug TEXT NOT NULL DEFAULT '', upc TEXT NOT NULL DEFAULT '',
      due_date TEXT NOT NULL DEFAULT '', created_by_id INTEGER NOT NULL DEFAULT 0,
      created_by TEXT NOT NULL DEFAULT '', created_by_name TEXT NOT NULL DEFAULT '',
      claimed_at TEXT NOT NULL DEFAULT '', claimed_by TEXT NOT NULL DEFAULT '',
      completed_at TEXT NOT NULL DEFAULT '', completed_by TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
      rev INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0);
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
      _db: db,
    },
    _db: db,
  };
  if (migrate) {
    db.exec(fs.readFileSync(path.join(HERE, "../migrations/0025_mapping_registry.sql"), "utf8"));
    db.exec(fs.readFileSync(path.join(HERE, "../migrations/0026_data_quality_inbox.sql"), "utf8"));
  }
  return env;
}

function seed(env) {
  const db = env._db;
  db.exec(`
    INSERT INTO users (id, username, display_name, role, email, active, created_at, updated_at)
      VALUES (1, 'admin', 'Admin', 'admin', 'admin@example.test', 1, '2026-12-20', '2026-12-20'),
             (2, 'staff', 'Staff', 'staff', 'staff@example.test', 1, '2026-12-20', '2026-12-20'),
             (3, 'ro', 'RO', 'readonly', 'ro@example.test', 1, '2026-12-20', '2026-12-20');
    CREATE TABLE inventory_databases (slug TEXT PRIMARY KEY, label TEXT NOT NULL, sort_order INTEGER DEFAULT 1,
      created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', deleted INTEGER DEFAULT 0);
    CREATE TABLE inventory_categories (name TEXT PRIMARY KEY, deleted INTEGER DEFAULT 0);
    CREATE TABLE inventory_products (upc TEXT NOT NULL, db_slug TEXT NOT NULL, title TEXT DEFAULT '',
      description TEXT DEFAULT '', vendor TEXT DEFAULT '', brand TEXT DEFAULT '', category TEXT DEFAULT '',
      size TEXT DEFAULT '', srp REAL, price REAL, cost REAL, quantity_on_hand REAL DEFAULT 0,
      shelf_stock REAL DEFAULT 0, back_stock REAL DEFAULT 0, deleted INTEGER DEFAULT 0,
      updated_at TEXT DEFAULT '', recorded_at TEXT DEFAULT '', lookup_status TEXT DEFAULT '',
      PRIMARY KEY (upc, db_slug));
    CREATE TABLE expirations (id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT, expiration_date TEXT,
      quantity REAL DEFAULT 0, thrown_away REAL DEFAULT 0, location TEXT DEFAULT 'shelf',
      entry_mode TEXT DEFAULT 'delivery', deleted INTEGER DEFAULT 0, recorded_at TEXT DEFAULT '',
      created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '');
    INSERT INTO inventory_databases (slug, label, sort_order) VALUES
      ('produce', 'Produce', 1), ('dairy', 'Dairy', 2), ('chips', 'Chips', 3), ('default', 'Default', 99);
    INSERT INTO inventory_products
      (upc, db_slug, title, vendor, brand, category, size, srp, cost, quantity_on_hand, shelf_stock, back_stock)
      VALUES
      ('${CODE}', 'produce', 'Test Apples', '', '', 'Produce', '', 2.00, 2.00, 10, 4, 6),
      ('${CODE}', 'chips', 'Test Apples', 'VendorCo', 'BrandCo', 'Produce', '1 LB', 2.00, 2.00, 0, 0, 0),
      ('999000222001', 'dairy', 'Negative Milk', 'DairyCo', 'MilkCo', 'Dairy', '1 GAL', 4.00, 3.00, -2, -1, -1);
    INSERT INTO expirations (upc, expiration_date, quantity, thrown_away, location, entry_mode)
      VALUES ('${CODE}', '2026-12-25', 5, 0, 'shelf', 'delivery'),
             ('999000333001', '2026-12-10', 2, 0, 'backstock', 'delivery');
  `);
  env.COPOS_DB = {
    prepare(sql) {
      const stmt = db.prepare(sql);
      const api = { _p: [], bind(...args) { api._p = args; return api; },
        async all() { return { results: (stmt.all(...api._p) || []).map((r) => ({ ...r })) }; },
        async first() { const r = stmt.get(...api._p); return r ? { ...r } : null; } };
      return api;
    },
    _db: db,
  };
  db.exec(`
    CREATE TABLE copos_items (code TEXT PRIMARY KEY, alt_code TEXT DEFAULT '', description TEXT DEFAULT '',
      category_code TEXT DEFAULT '', department TEXT DEFAULT '', location TEXT DEFAULT '',
      unit_srp REAL, unit_cost REAL, margin REAL, active TEXT DEFAULT 'Y',
      sale_price REAL, sale_starts TEXT DEFAULT '', sale_ends TEXT DEFAULT '',
      member_sale_price REAL, member_sale_starts TEXT DEFAULT '', member_sale_ends TEXT DEFAULT '',
      qty_on_hand REAL DEFAULT 0, expiry_days REAL, sales_6mo REAL DEFAULT 0, sales_3mo REAL DEFAULT 0,
      sales_30d REAL DEFAULT 0, date_last_sold TEXT DEFAULT '');
    INSERT INTO copos_items (code, description, unit_srp, unit_cost, active, sale_price, sale_ends, sales_6mo, sales_30d)
      VALUES ('${CODE}', 'Test Apples', 3.00, 1.50, 'Y', 2.50, '2026-12-01', 180, 20),
             ('888000111', 'Mover Item', 2.50, 1.00, 'Y', 0, '', 90, 5);
  `);
}

async function callGet(env, auth, query = "") {
  return handleDataQualityInbox(env, new URL(`https://x.test/api/data-quality/inbox${query}`), auth);
}
async function callSync(env, auth, body) {
  const req = new Request("https://x.test/api/data-quality/inbox/sync", {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body || {}),
  });
  return handleDataQualitySync(req, env, auth);
}
async function callDismiss(env, auth, body, method = "POST") {
  const req = new Request("https://x.test/api/data-quality/inbox/dismiss", {
    method, headers: { "content-type": "application/json" }, body: JSON.stringify(body || {}),
  });
  return handleDataQualityDismiss(req, env, auth);
}

test("pure data-quality findings cover catalog audit, inventory quality, spoilage/expiry, sale and registry gaps", () => {
  const catalog = {
    databases: [{ slug: "produce", label: "Produce" }, { slug: "dairy", label: "Dairy" }, { slug: "chips", label: "Chips" }],
    products: [
      { db_slug: "produce", upc: CODE, title: "Test Apples", category: "Produce", srp: 2, cost: 2,
        quantity_on_hand: 10, shelf_stock: 4, back_stock: 6 },
      { db_slug: "chips", upc: CODE, title: "Test Apples", vendor: "V", brand: "B", size: "1LB",
        category: "Produce", srp: 2, cost: 2, quantity_on_hand: 0, shelf_stock: 0, back_stock: 0 },
      { db_slug: "dairy", upc: "999000222001", title: "Negative Milk", vendor: "D", brand: "M",
        category: "Dairy", size: "1G", srp: 4, cost: 3, quantity_on_hand: -2, shelf_stock: -1, back_stock: -1 },
    ],
  };
  const coposItems = [
    { code: CODE, description: "Test Apples", unit_srp: 3, unit_cost: 1.5, active: "Y",
      sale_price: 2.5, sale_ends: "2026-12-01", sales_6mo: 180, sales_30d: 20 },
    { code: "888000111", description: "Mover Item", unit_srp: 2.5, unit_cost: 1, active: "Y", sales_6mo: 90 },
  ];
  const spoilageRows = [
    { upc: CODE, expiration_date: "2026-12-25", quantity: 5, thrown_away: 0, location: "shelf", entry_mode: "delivery" },
    { upc: "999000333001", expiration_date: "2026-12-10", quantity: 2, thrown_away: 0, location: "backstock", entry_mode: "delivery" },
    { upc: "999000999001", expiration_date: "2026-12-30", quantity: 3, thrown_away: 0, location: "shelf", entry_mode: "spoilage" },
  ];
  const registry = {
    defaults: {}, categories: {}, locations: { produce: { db_slug: "produce", active: 1 } },
    plu_aliases: [], field_provenance: [],
  };
  const result = buildDataQualityFindings({
    products: catalog.products, coposItems, spoilageRows,
    databases: catalog.databases, registry, today: "2026-12-20", limit: 500,
  });
  const kinds = new Set(result.findings.map((f) => f.kind));
  for (const k of ["copos_missing_item", "copos_mover_unmapped", "srp_mismatch", "cost_mismatch",
    "expired_sale_window", "negative_stock", "missing_metadata", "duplicate_product",
    "spoilage_parity", "spoilage_orphan", "expired_lot", "missing_location_map", "missing_category_map"]) {
    assert.ok(kinds.has(k), `missing kind ${k}: ${[...kinds].join(",")}`);
  }
  for (const f of result.findings) {
    assert.ok(f.key.startsWith("dq:v1:"));
    assert.ok(f.key.length < 240);
    assert.ok(["urgent", "high", "medium", "low"].includes(f.severity));
    assert.ok(["urgent", "high", "normal", "low"].includes(f.priority));
    assert.ok(["counts", "markdowns", "custom"].includes(f.task_type));
    assert.ok(f.source_system && f.title && f.detail);
  }
  assert.equal(new Set(result.findings.map((f) => f.key)).size, result.findings.length);
  const negative = result.findings.find((f) => f.kind === "negative_stock");
  assert.equal(negative.key, "dq:v1:negative_stock:dairy:999000222001");
  assert.equal(negative.priority, "high");
  assert.ok(result.summary.by_kind.negative_stock >= 1);
  const text = findingSummaryText(result, 10);
  assert.match(text, /DATA-QUALITY WORK INBOX/);
  assert.match(text, /NEGATIVE_STOCK|negative_stock/i);
});

test("work inbox API: permissions, migration guard, findings, idempotent workflow sync, done respect, dismiss/restore", async () => {
  const pre = makeD1(false);
  const preRes = await callGet(pre, ADMIN);
  assert.equal(preRes.status, 503);
  assert.match((await preRes.json()).message, /migration 0026/);

  const env = makeD1(true);
  seed(env);
  assert.equal((await callGet(env, null)).status, 401);
  const roRes = await callGet(env, READONLY);
  assert.equal(roRes.status, 200);
  const first = await roRes.json();
  assert.equal(first.ok, true);
  assert.ok(first.findings.length >= 8);
  assert.ok(first.summary.total === first.findings.length);
  assert.equal(first.summary.tasked, 0);
  assert.ok(first.summary.untasked >= 8);
  assert.equal(first.summary.dismissed, 0);
  const kinds = new Set(first.findings.map((f) => f.kind));
  for (const k of ["copos_missing_item", "copos_mover_unmapped", "srp_mismatch", "expired_sale_window",
    "negative_stock", "missing_metadata", "duplicate_product", "spoilage_parity", "spoilage_orphan",
    "expired_lot", "missing_location_map", "missing_category_map"]) assert.ok(kinds.has(k), k);

  // Staff cannot push into shared tasks
  const staffSync = await callSync(env, STAFF, {});
  assert.equal(staffSync.status, 403);

  // Select a couple of findings, assign staff, sync creates idempotent tasks
  const selected = first.findings.filter((f) => ["negative_stock", "expired_lot", "missing_location_map"].includes(f.kind));
  assert.ok(selected.length >= 3);
  const res1 = await callSync(env, ADMIN, { keys: selected.map((f) => f.key), assignee_username: "staff" });
  assert.equal(res1.status, 200);
  const s1 = await res1.json();
  assert.equal(s1.created, selected.length);
  assert.equal(s1.updated, 0);
  assert.equal(s1.selected, selected.length);
  const db = env._db;
  const taskRows = db.prepare("SELECT * FROM workflow_tasks WHERE source_system='data-quality' ORDER BY id").all();
  assert.equal(taskRows.length, selected.length);
  for (const t of taskRows) {
    assert.ok(t.source_key.startsWith("dq:v1:"));
    assert.ok(t.finding_kind);
    assert.equal(t.assignee_username, "staff");
    assert.equal(t.assignee_name, "Staff");
    assert.equal(t.status, "open");
    assert.equal(t.created_by, "admin");
  }
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM workflow_notifications WHERE kind='task_assigned'").get().n, selected.length);

  // Idempotent second sync updates nothing / does not duplicate
  const res2 = await callSync(env, ADMIN, { keys: selected.map((f) => f.key) });
  const s2 = await res2.json();
  assert.equal(s2.created, 0);
  assert.equal(s2.updated, 0);
  assert.ok(s2.skipped_unchanged >= selected.length);
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM workflow_tasks WHERE source_system='data-quality'").get().n, selected.length);

  // Done task is respected (not reopened)
  const doneTask = taskRows[0];
  db.prepare("UPDATE workflow_tasks SET status='done', completed_at='2026-12-20T12:00:00Z' WHERE id=?").run(doneTask.id);
  const res3 = await callSync(env, ADMIN, { keys: [doneTask.source_key] });
  const s3 = await res3.json();
  assert.equal(s3.skipped_done, 1);
  assert.equal(db.prepare("SELECT status FROM workflow_tasks WHERE id=?").get(doneTask.id).status, "done");

  // GET annotates linked tasks
  const second = await (await callGet(env, ADMIN)).json();
  assert.equal(second.summary.tasked, selected.length);
  assert.ok(second.summary.open_tasks >= selected.length - 1);
  assert.equal(second.summary.done_tasks, 1);
  const neg = second.findings.find((f) => f.key === selected.find((x) => x.kind === "negative_stock").key);
  assert.ok(neg.existing_task && neg.existing_status === "open");

  // Assignee validation
  const badAssign = await callSync(env, ADMIN, { keys: [selected[0].key], assignee_username: "nobody" });
  assert.equal(badAssign.status, 400);

  // Dismiss hides finding, restore brings it back
  const key = second.findings.find((f) => f.kind === "spoilage_parity").key;
  assert.equal((await callDismiss(env, READONLY, { keys: [key], reason: "ro denied" })).status, 403);
  assert.equal((await callDismiss(env, STAFF, { keys: [key], reason: "staff denied" })).status, 403);
  const dis = await callDismiss(env, ADMIN, { keys: [key], reason: "known during remodel" });
  assert.equal(dis.status, 200);
  const afterDis = await (await callGet(env, ADMIN)).json();
  assert.equal(afterDis.summary.dismissed, 1);
  assert.ok(!afterDis.findings.some((f) => f.key === key));
  assert.equal(afterDis.summary.total, second.summary.total - 1);
  const restore = await callDismiss(env, ADMIN, { keys: [key] }, "DELETE");
  assert.equal(restore.status, 200);
  const afterRestore = await (await callGet(env, ADMIN)).json();
  assert.equal(afterRestore.summary.dismissed, 0);
  assert.ok(afterRestore.findings.some((f) => f.key === key));
  assert.ok(afterRestore.findings.find((f) => f.key === key).existing_task === undefined);
});

test("bridge web UI exposes Work Inbox tab and shell bumped", () => {
  const root = path.join(HERE, "..");
  const html = fs.readFileSync(path.join(root, "public/co-pos/bridge/index.html"), "utf8");
  const app = fs.readFileSync(path.join(root, "public/co-pos/bridge/app.js"), "utf8");
  const sw = fs.readFileSync(path.join(root, "public/sw.js"), "utf8");
  for (const id of ["tabDqInbox", "dqInboxPanel", "dqRefreshBtn", "dqAssignee", "dqSyncAllBtn",
    "dqSyncSelectedBtn", "dqDismissReason", "dqDismissSelectedBtn", "dqSeverity", "dqKind",
    "dqHideTasked", "dqMeta", "dqSummary", "dqTableWrap", "dqLog"]) {
    assert.ok(html.includes(`id="${id}"`), id);
  }
  for (const fn of ["loadDqInbox", "renderDqInbox", "syncDqInbox", "dismissDqSelected"]) {
    assert.ok(app.includes(`function ${fn}`), fn);
  }
  assert.match(sw, /const CACHE_NAME = "spoilage-tracker-shell-v[0-9]+"/);
  assert.ok(html.includes("/api/data-quality") || app.includes("/api/data-quality/inbox"));
});
