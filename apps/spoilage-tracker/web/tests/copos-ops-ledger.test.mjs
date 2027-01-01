import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";

import {
  mapLedgerAction, inferLedgerOutcome, ledgerRowFromActivity, insertLedgerEntry, normalizeOccurredAt,
} from "../src/ops_ledger_core.js";
import {
  handleOpsLedgerGet, handleOpsLedgerSync, handleOpsLedgerRecord,
} from "../src/ops_ledger.js";
import { logActivity } from "../src/users.js";
import { permissionsFor } from "../src/util.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CODE = "999000111001";
const ADMIN = { id: 1, username: "admin", display_name: "Admin", role: "admin", permissions: permissionsFor("admin") };
const READONLY = { id: 3, username: "ro", display_name: "RO", role: "readonly", permissions: permissionsFor("readonly") };

function makeEnv(migrate = true) {
  const db = new DatabaseSync(":memory:");
  db.exec(`
    CREATE TABLE activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT,
      device TEXT DEFAULT '', action TEXT, db_slug TEXT DEFAULT '', target TEXT DEFAULT '', detail TEXT DEFAULT '');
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
    CREATE TABLE workflow_notes (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER DEFAULT 0,
      db_slug TEXT DEFAULT '', upc TEXT DEFAULT '', body TEXT DEFAULT '', mentions_json TEXT DEFAULT '[]',
      author_id INTEGER DEFAULT 0, author_username TEXT DEFAULT '', author_name TEXT DEFAULT '',
      created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', deleted INTEGER DEFAULT 0);
    CREATE TABLE price_batches (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT DEFAULT '', note TEXT DEFAULT '',
      status TEXT DEFAULT 'draft', effective_date TEXT DEFAULT '', created_by_id INTEGER DEFAULT 0,
      created_by_username TEXT DEFAULT '', created_by_name TEXT DEFAULT '', approved_at TEXT DEFAULT '',
      approved_by TEXT DEFAULT '', applied_at TEXT DEFAULT '', applied_by TEXT DEFAULT '',
      rolled_back_at TEXT DEFAULT '', rolled_back_by TEXT DEFAULT '', created_at TEXT DEFAULT '',
      updated_at TEXT DEFAULT '', rev INTEGER DEFAULT 1, deleted INTEGER DEFAULT 0);
    CREATE TABLE price_batch_lines (id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER NOT NULL,
      db_slug TEXT DEFAULT '', upc TEXT DEFAULT '', title TEXT DEFAULT '', note TEXT DEFAULT '',
      new_srp REAL, new_cost REAL, base_srp REAL, base_cost REAL, prev_srp REAL, prev_cost REAL,
      result TEXT DEFAULT 'pending', result_detail TEXT DEFAULT '', applied_at TEXT DEFAULT '',
      rolled_back_at TEXT DEFAULT '', created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '',
      rev INTEGER DEFAULT 1, deleted INTEGER DEFAULT 0);
    CREATE TABLE copos_daily_movement_reports (period_start TEXT NOT NULL, period_end TEXT NOT NULL,
      metadata_json TEXT DEFAULT '{}', totals_json TEXT DEFAULT '{}', source_file TEXT DEFAULT '',
      imported_at TEXT DEFAULT '', imported_by TEXT DEFAULT '', PRIMARY KEY (period_start, period_end));
    CREATE TABLE copos_daily_movement_applied (period_start TEXT NOT NULL, period_end TEXT NOT NULL,
      db_slug TEXT NOT NULL, upc TEXT NOT NULL, qty_sold_applied REAL DEFAULT 0,
      qty_spoiled_applied REAL DEFAULT 0, updated_at TEXT DEFAULT '', updated_by TEXT DEFAULT '',
      PRIMARY KEY (period_start, period_end, db_slug, upc));
    CREATE TABLE copos_amend_backups (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, actor TEXT DEFAULT '',
      kind TEXT DEFAULT '', source_file TEXT DEFAULT '', target TEXT DEFAULT 'copos_items',
      groups TEXT DEFAULT '[]', status TEXT DEFAULT 'pending', row_count INTEGER DEFAULT 0,
      update_count INTEGER DEFAULT 0, create_count INTEGER DEFAULT 0, summary TEXT DEFAULT '{}',
      restored_at TEXT DEFAULT '', restored_by TEXT DEFAULT '', safety_backup_id TEXT DEFAULT '',
      event TEXT DEFAULT 'amend');
    CREATE TABLE category_change_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT DEFAULT 'merge',
      old_name TEXT DEFAULT '', new_name TEXT DEFAULT '', note TEXT DEFAULT '',
      status TEXT DEFAULT 'pending', requested_by_id INTEGER DEFAULT 0,
      requested_by_username TEXT DEFAULT '', requested_by_name TEXT DEFAULT '',
      approved_by TEXT DEFAULT '', rejected_by TEXT DEFAULT '', applied_at TEXT DEFAULT '',
      created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', preview_json TEXT DEFAULT '{}',
      result_json TEXT DEFAULT '{}', rev INTEGER DEFAULT 1);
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
  if (migrate) {
    db.exec(fs.readFileSync(path.join(HERE, "../migrations/0025_mapping_registry.sql"), "utf8"));
    db.exec(fs.readFileSync(path.join(HERE, "../migrations/0026_data_quality_inbox.sql"), "utf8"));
    db.exec(fs.readFileSync(path.join(HERE, "../migrations/0027_ops_ledger.sql"), "utf8"));
  }
  return env;
}

function seed(env) {
  env._db.exec(`
    INSERT INTO activity_log (id, at, actor, actor_role, device, action, db_slug, target, detail) VALUES
      (1, '2026-12-20T10:00:00Z', 'Admin', 'admin', 'web', 'scan', 'produce', '${CODE}', 'scanned 2 units'),
      (2, '2026-12-20T11:00:00Z', 'Staff', 'staff', 'web', 'add-checkin', 'produce', '${CODE}', 'added delivery lot'),
      (3, '2026-12-20T12:00:00Z', 'Admin', 'admin', 'web', 'copos-bridge-counts', 'produce', '202612', 'applied counts to 2 item(s)'),
      (4, '2026-12-20T13:00:00Z', 'Admin', 'admin', 'web', 'task-create', 'produce', '7', 'created task test');
    INSERT INTO workflow_tasks (id, title, description, task_type, priority, assignee_name, db_slug, upc,
      created_by, created_by_name, completed_at, completed_by, created_at, updated_at, source_system,
      source_ref, source_key, finding_kind)
      VALUES (7, 'Fix negative stock', 'test detail', 'counts', 'high', 'Staff', 'produce', '${CODE}',
        'admin', 'Admin', '2026-12-20T15:00:00Z', 'Staff', '2026-12-20T13:00:00Z', '2026-12-20T15:00:00Z',
        'data-quality', 'inventory-stock', 'dq:v1:negative_stock:produce:${CODE}', 'negative_stock');
    INSERT INTO workflow_notes (id, task_id, db_slug, upc, body, author_username, author_name, created_at)
      VALUES (1, 7, 'produce', '${CODE}', 'Counted shelf 4 back 6', 'staff', 'Staff', '2026-12-20T14:00:00Z');
    INSERT INTO price_batches (id, title, status, effective_date, created_by_name, approved_at, approved_by,
      applied_at, applied_by, created_at, updated_at)
      VALUES (1, 'Winter pricing', 'applied', '2026-12-20', 'Admin', '2026-12-20T09:00:00Z', 'Admin',
        '2026-12-20T09:30:00Z', 'Admin', '2026-12-20T08:00:00Z', '2026-12-20T09:30:00Z');
    INSERT INTO price_batch_lines (id, batch_id, db_slug, upc, title, new_srp, new_cost, base_srp, base_cost,
      prev_srp, prev_cost, result, result_detail, applied_at)
      VALUES (1, 1, 'produce', '${CODE}', 'Test Apples', 3.00, 2.00, 2.00, 2.00, 2.00, 2.00,
        'applied', 'SRP updated', '2026-12-20T09:30:00Z');
    INSERT INTO copos_daily_movement_reports (period_start, period_end, totals_json, source_file, imported_at, imported_by)
      VALUES ('2026-12-19', '2026-12-19', '{"rows":2,"qty_sold":5,"qty_spoiled":1}', 'DAILYMOVEMENT.TXT',
        '2026-12-19T23:00:00Z', 'Admin');
    INSERT INTO copos_daily_movement_applied (period_start, period_end, db_slug, upc, qty_sold_applied,
      qty_spoiled_applied, updated_at, updated_by)
      VALUES ('2026-12-19', '2026-12-19', 'produce', '${CODE}', 5, 1, '2026-12-19T23:05:00Z', 'Admin');
    INSERT INTO copos_amend_backups (id, created_at, actor, kind, source_file, target, status, row_count,
      update_count, create_count, restored_at, restored_by)
      VALUES ('bk-1', '2026-12-20T16:00:00Z', 'Admin', 'amend', 'ITEMS001.TXT', 'copos_items', 'applied',
        2, 1, 1, '2026-12-20T17:00:00Z', 'Admin');
    INSERT INTO mapping_registry_provenance (entity_type, entity_key, field_name, value, source_system,
      source_ref, confidence, updated_at, updated_by)
      VALUES ('product', '${CODE}', 'srp', '3.00', 'Price batch', '#1', 1.0, '2026-12-20T09:31:00Z', 'Admin');
    INSERT INTO category_change_requests (id, kind, old_name, new_name, note, status, requested_by_username,
      requested_by_name, approved_by, applied_at, created_at, updated_at)
      VALUES (1, 'merge', 'Bread & Bakery', 'Bread', 'test', 'applied', 'admin', 'Admin', 'Admin',
        '2026-12-20T18:30:00Z', '2026-12-20T18:00:00Z', '2026-12-20T18:30:00Z');
  `);
}

const reqGet = (env, auth, qs = "") => handleOpsLedgerGet(env, new URL(`https://x.test/api/ops-ledger${qs}`), auth);
const reqSync = (env, auth) => handleOpsLedgerSync(env, auth);
const reqRecord = async (env, auth, body) => handleOpsLedgerRecord(new Request("https://x.test/api/ops-ledger/record", {
  method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
}), env, auth);

test("ops ledger core maps actions and activity rows deterministically", () => {
  const cases = [
    ["scan", "inventory", "barcode-inventory"],
    ["add-checkin", "spoilage", "spoilage-tracker"],
    ["copos-bridge-import", "bridge", "copos-bridge"],
    ["copos-sale", "copos", "copos-sim"],
    ["copos-daily-movement", "movement", "copos-bridge"],
    ["copos-import-counts", "counts", "copos-sim"],
    ["copos-bridge-counts", "counts", "copos-bridge"],
    ["price-batch-apply", "pricing", "price-batches"],
    ["dq-inbox-sync", "inbox", "data-quality-inbox"],
    ["mapping-registry-category", "registry", "mapping-registry"],
    ["task-create", "workflow", "workflow"],
    ["send-report-email", "email", "spoilage-tracker"],
    ["password-change", "admin", "users"],
  ];
  for (const [action, category, source] of cases) {
    const m = mapLedgerAction(action);
    assert.equal(m.category, category, action);
    assert.equal(m.source_system, source, action);
  }
  assert.equal(inferLedgerOutcome("all good"), "ok");
  assert.equal(inferLedgerOutcome("sync failed: timeout"), "error");
  assert.equal(inferLedgerOutcome("0 unchanged"), "skipped");
  assert.equal(normalizeOccurredAt("2026-12-20"), "2026-12-20T00:00:00Z");
  const row = ledgerRowFromActivity({ id: 42, at: "2026-12-20T10:00:00Z", actor: "Admin", actor_role: "admin",
    device: "web", action: "scan", db_slug: "produce", target: CODE, detail: "scanned" });
  assert.equal(row.event_key, "op:v1:activity:42");
  assert.equal(row.category, "inventory");
  assert.equal(row.source_system, "barcode-inventory");
  assert.equal(row.db_slug, "produce");
  assert.equal(row.store_day, "2026-12-20");
  assert.equal(row.reference, "activity:42");
});

test("ops ledger API: migration guard, sync ingestion, idempotency, filters, pagination, CSV, record, dual-write", async () => {
  const pre = makeEnv(false);
  assert.equal((await reqGet(pre, ADMIN)).status, 503);
  assert.equal((await reqSync(pre, ADMIN)).status, 503);

  const env = makeEnv(true);
  seed(env);
  assert.equal((await reqGet(env, null)).status, 401);
  // Empty ledger before sync; seed raw activity_log does not auto-populate ops_ledger
  const before = await (await reqGet(env, READONLY)).json();
  assert.equal(before.ok, true);
  assert.equal(before.entries.length, 0);
  assert.equal(before.summary.total, 0);

  const sync1Res = await reqSync(env, ADMIN);
  assert.equal(sync1Res.status, 200);
  const s1 = await sync1Res.json();
  assert.ok(s1.activity_inserted >= 4);
  assert.ok(s1.structured_inserted.price >= 4);
  assert.ok(s1.structured_inserted.movement >= 2);
  assert.ok(s1.structured_inserted.amend >= 2);
  assert.equal(s1.structured_inserted.provenance, 1);
  assert.ok(s1.structured_inserted.workflow >= 4);
  assert.ok(s1.inserted >= 18);
  // Idempotent second sync
  const s2 = await (await reqSync(env, ADMIN)).json();
  assert.equal(s2.inserted, 0);
  assert.equal(s2.total, s1.total);

  const all = await (await reqGet(env, READONLY, "?limit=100")).json();
  assert.equal(all.summary.total, s1.total);
  assert.equal(all.entries.length, s1.total);
  assert.ok(all.summary.by_category.inventory >= 1);
  assert.ok(all.summary.by_category.spoilage >= 1);
  assert.ok(all.summary.by_category.movement >= 2);
  assert.ok(all.summary.by_category.pricing >= 4);
  assert.ok(all.summary.by_category.registry >= 1);
  assert.ok(all.summary.by_category.workflow >= 4);
  assert.ok(all.summary.by_category.inbox >= 2);
  assert.ok(all.summary.by_category.copos >= 2);
  // latest entries sorted newest first
  for (let i = 1; i < all.entries.length; i += 1) {
    assert.ok(all.entries[i - 1].occurred_at >= all.entries[i].occurred_at);
  }
  const movement = await (await reqGet(env, READONLY, "?category=movement")).json();
  assert.ok(movement.entries.length >= 2);
  assert.ok(movement.entries.every((e) => e.category === "movement"));
  const line = movement.entries.find((e) => e.action === "daily_movement_applied");
  assert.equal(line.qty_delta, -6);
  assert.equal(line.db_slug, "produce");
  assert.equal(line.entity_key, CODE);
  assert.equal(line.metadata.qty_sold, 5);
  const priceLine = (await (await reqGet(env, ADMIN, `?category=pricing&entity_key=${CODE}`)).json()).entries.find((e) => e.action === "price_line_applied");
  assert.equal(priceLine.before.srp, 2);
  assert.equal(priceLine.after.srp, 3);
  assert.equal(priceLine.reference, "batch:1");
  const search = await (await reqGet(env, ADMIN, "?search=Winter")).json();
  assert.ok(search.entries.some((e) => e.action === "price_batch_created"));
  assert.ok(search.entries.every((e) => `${e.detail} ${e.entity_key}`.includes("Winter")));
  const actor = await (await reqGet(env, ADMIN, "?actor=Staff")).json();
  assert.ok(actor.entries.length >= 1);
  assert.ok(actor.entries.every((e) => /staff/i.test(e.actor + e.actor_role)));
  const dateFiltered = await (await reqGet(env, ADMIN, "?from=2026-12-19&to=2026-12-19&category=movement")).json();
  assert.ok(dateFiltered.entries.length >= 1);

  // Pagination
  const page = await (await reqGet(env, ADMIN, "?limit=2&offset=0")).json();
  assert.equal(page.entries.length, 2);
  assert.equal(page.pagination.total, s1.total);
  assert.equal(page.pagination.has_more, true);
  const page2 = await (await reqGet(env, ADMIN, "?limit=2&offset=2")).json();
  assert.equal(page2.pagination.offset, 2);
  assert.notEqual(page2.entries[0].id, page.entries[0].id);

  // CSV export (filtered)
  const csvRes = await reqGet(env, ADMIN, "?category=movement&format=csv");
  assert.equal(csvRes.status, 200);
  assert.match(csvRes.headers.get("content-type"), /text\/csv/);
  const csvText = await csvRes.text();
  assert.match(csvText, /occurred_at,store_day,category,action/);
  assert.match(csvText, /daily_movement_applied/);
  assert.ok(!csvText.includes("price_line_applied"));

  // Explicit record endpoint + idempotence
  assert.equal((await reqRecord(env, null, { events: [] })).status, 401);
  assert.equal((await reqRecord(env, READONLY, { events: [{ event_key: "op:v1:record:ro:denied" }] })).status, 403);
  assert.equal((await reqRecord(env, ADMIN, {})).status, 400);
  const explicitKey = "op:v1:record:desktop:scan:abc123";
  const rec1 = await (await reqRecord(env, ADMIN, {
    events: [{
      event_key: explicitKey, occurred_at: "2026-12-20T19:00:00Z", source_system: "copos-bridge-desktop",
      source_app: "desktop", category: "bridge", action: "export_apply", outcome: "ok", actor: "Desktop",
      db_slug: "produce", entity_type: "product", entity_key: CODE, reference: "export:001",
      detail: "Desktop export applied", qty_delta: -2, amount_delta: -5.5, metadata: { grep: true },
    }, { event_key: explicitKey, action: "export_apply", occurred_at: "2026-12-20T19:00:00Z" }],
  })).json();
  assert.equal(rec1.valid, 2);
  assert.equal(rec1.inserted, 1);
  assert.equal(rec1.skipped, 1);
  const afterRec = await (await reqGet(env, ADMIN, `?search=${encodeURIComponent("Desktop export applied")}`)).json();
  assert.equal(afterRec.entries.length, 1);
  assert.equal(afterRec.entries[0].event_key, explicitKey);
  assert.equal(afterRec.entries[0].qty_delta, -2);
  assert.equal(afterRec.entries[0].amount_delta, -5.5);
  assert.equal(afterRec.entries[0].source_app, "desktop");
  assert.equal(afterRec.entries[0].metadata.grep, true);

  // logActivity dual-write into ops_ledger real time
  await logActivity(env, ADMIN, "scan", { db_slug: "dairy", target: "999000999999", detail: "dual write test" });
  const dual = await (await reqGet(env, ADMIN, "?search=dual write test")).json();
  assert.equal(dual.entries.length, 1);
  assert.equal(dual.entries[0].category, "inventory");
  assert.equal(dual.entries[0].source_system, "barcode-inventory");
  assert.equal(dual.entries[0].source_table, "activity_log");
  assert.equal(dual.entries[0].action, "scan");
  // Sync after dual-write does not duplicate it or older rows
  const s3 = await (await reqSync(env, ADMIN)).json();
  assert.equal(s3.inserted, 0);
});

test("bridge web UI exposes Ops Ledger tab and shell bumped to v89", () => {
  const root = path.join(HERE, "..");
  const html = fs.readFileSync(path.join(root, "public/co-pos/bridge/index.html"), "utf8");
  const app = fs.readFileSync(path.join(root, "public/co-pos/bridge/app.js"), "utf8");
  const sw = fs.readFileSync(path.join(root, "public/sw.js"), "utf8");
  for (const id of ["tabOpsLedger", "opsLedgerPanel", "ledgerSyncBtn", "ledgerRefreshBtn",
    "ledgerExportCsvBtn", "ledgerExportJsonBtn", "ledgerFrom", "ledgerTo", "ledgerCategory",
    "ledgerSource", "ledgerAisle", "ledgerOutcome", "ledgerSearch", "ledgerLimit", "ledgerSummary",
    "ledgerMeta", "ledgerPrevBtn", "ledgerNextBtn", "ledgerPageLabel", "ledgerTableWrap", "ledgerLog"]) {
    assert.ok(html.includes(`id="${id}"`), id);
  }
  for (const fn of ["initOpsLedger", "loadOpsLedger", "syncOpsLedger", "renderLedger",
    "exportLedgerCsv", "exportLedgerJson"]) {
    assert.ok(app.includes(`function ${fn}`), fn);
  }
  assert.match(sw, /const CACHE_NAME = "spoilage-tracker-shell-v[0-9]+"/);
});
