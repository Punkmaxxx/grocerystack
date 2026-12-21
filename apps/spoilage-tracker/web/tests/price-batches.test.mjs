// Price batches: draft -> approve -> scheduled/approved -> auto/manual apply
// -> rollback, per-aisle manager access and admin approval.
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { permissionsFor } from "../src/util.js";
import { handlePriceBatches, applyDuePriceBatches } from "../src/price_batches.js";

function makeD1() {
  const db = new DatabaseSync(":memory:");
  function wrap(sql) {
    const stmt = db.prepare(sql);
    const api = {
      _params: [],
      bind(...args) { api._params = args; return api; },
      async first() { const row = stmt.get(...api._params); return row ? { ...row } : null; },
      async all() { return { results: (stmt.all(...api._params) || []).map((r) => ({ ...r })) }; },
      async run() { const r = stmt.run(...api._params); return { success: true, meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) } }; },
    };
    return api;
  }
  return { prepare: wrap, exec(sql) { db.exec(sql); }, _db: db };
}
function schema(d1) {
  d1.exec(`
    CREATE TABLE inventory_databases (slug TEXT PRIMARY KEY, label TEXT, sort_order INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0);
    CREATE TABLE inventory_products (db_slug TEXT NOT NULL, upc TEXT NOT NULL, title TEXT DEFAULT '', brand TEXT DEFAULT '',
      category TEXT DEFAULT '', srp REAL, cost REAL, quantity_on_hand INTEGER DEFAULT 0, shelf_stock INTEGER DEFAULT 0,
      back_stock INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0, created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', rev INTEGER DEFAULT 0,
      PRIMARY KEY (db_slug, upc));
    CREATE TABLE activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT, device TEXT DEFAULT '',
      action TEXT, db_slug TEXT DEFAULT '', target TEXT DEFAULT '', detail TEXT DEFAULT '');
    CREATE TABLE price_batches (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'draft', effective_date TEXT NOT NULL DEFAULT '', created_by_id INTEGER NOT NULL DEFAULT 0,
      created_by_username TEXT NOT NULL DEFAULT '', created_by_name TEXT NOT NULL DEFAULT '', approved_at TEXT NOT NULL DEFAULT '',
      approved_by TEXT NOT NULL DEFAULT '', applied_at TEXT NOT NULL DEFAULT '', applied_by TEXT NOT NULL DEFAULT '',
      rolled_back_at TEXT NOT NULL DEFAULT '', rolled_back_by TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '',
      updated_at TEXT NOT NULL DEFAULT '', rev INTEGER NOT NULL DEFAULT 1, deleted INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE price_batch_lines (id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER NOT NULL, db_slug TEXT NOT NULL,
      upc TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', new_srp REAL, new_cost REAL,
      base_srp REAL, base_cost REAL, prev_srp REAL, prev_cost REAL, result TEXT NOT NULL DEFAULT 'pending',
      result_detail TEXT NOT NULL DEFAULT '', applied_at TEXT NOT NULL DEFAULT '', rolled_back_at TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '', rev INTEGER NOT NULL DEFAULT 1, deleted INTEGER NOT NULL DEFAULT 0);
    INSERT INTO inventory_databases (slug,label,sort_order,deleted) VALUES ('dairy','Dairy',0,0),('chips','Chips',1,0),('frozen','Frozen',2,0);
    INSERT INTO inventory_products (db_slug,upc,title,srp,cost,quantity_on_hand,shelf_stock,back_stock,deleted,rev) VALUES
      ('dairy','012000161001','Milk 1L',3.99,2.10,10,6,4,0,5),
      ('dairy','036000291452','Butter',5.49,3.60,8,5,3,0,2),
      ('chips','012000161002','Chips',4.29,2.50,15,10,5,0,1),
      ('frozen','012000161003','Frozen Peas',2.99,1.80,7,4,3,0,1);
  `);
}
const A = { id: 1, username: "admin1", display_name: "Admin One", role: "admin", via: "session", aisle_accesses: {}, permissions: permissionsFor("admin") };
const M = { id: 2, username: "mgr1", display_name: "Manager One", role: "manager", via: "session", aisles_restricted: true, aisle_accesses: { dairy: "write", chips: "read" }, permissions: permissionsFor("manager") };
const S = { id: 3, username: "staff1", display_name: "Staff One", role: "staff", via: "session", aisle_accesses: { dairy: "write" }, permissions: permissionsFor("staff") };
const R = { id: 4, username: "read1", display_name: "Read Only", role: "readonly", via: "session", permissions: permissionsFor("readonly") };
function req(method, path, body) {
  return new Request(`https://example.test${path}`, { method, headers: { "content-type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
}
const call = async (method, path, body, env, auth) => {
  const res = await handlePriceBatches(req(method, path, body), env, auth, new URL(`https://example.test${path}`));
  return { status: res.status, data: await res.json() };
};
const product = (d1, slug, upc) => ({ ...d1._db.prepare("SELECT * FROM inventory_products WHERE db_slug=? AND upc=?").get(slug, upc) });

test("price batches: manager drafts aisles they can write; staff/read-only blocked; admin approves and schedules", async () => {
  const d1 = makeD1(); schema(d1); const env = { DB: d1 };
  let out = await call("GET", "/api/price-batches", undefined, env, S); assert.equal(out.status, 403);
  out = await call("GET", "/api/price-batches", undefined, env, R); assert.equal(out.status, 403);
  out = await call("POST", "/api/price-batches", { title: "Bad aisle", lines: [{ db_slug: "frozen", upc: "012000161003", new_srp: 3.49 }] }, env, M);
  assert.equal(out.status, 400); assert.match(out.data.message, /write access/i);
  out = await call("POST", "/api/price-batches", { title: "Bad aisle 2", lines: [{ db_slug: "chips", upc: "012000161002", new_srp: 4.49 }] }, env, M);
  assert.equal(out.status, 400);
  out = await call("POST", "/api/price-batches", {
    title: "Week 1 price update", note: "Dairy increase", effective_date: "2099-01-05",
    lines: [
      { db_slug: "dairy", upc: "012000161001", new_srp: 4.19, new_cost: 2.25, note: "Milk" },
      { db_slug: "dairy", upc: "036000291452", new_srp: 5.69 },
    ],
  }, env, M);
  assert.equal(out.status, 201);
  const batch = out.data.batch;
  assert.equal(batch.status, "draft"); assert.equal(batch.line_count, 2);
  assert.equal(batch.lines[0].base_srp, 3.99); assert.equal(batch.lines[0].title, "Milk 1L");
  // Duplicate line / missing product / invalid date / no new price.
  out = await call("PATCH", `/api/price-batches/${batch.id}`, { add_lines: [{ db_slug: "dairy", upc: "012000161001", new_srp: 4.29 }] }, env, M);
  assert.equal(out.status, 400); assert.match(out.data.message, /Duplicate/);
  out = await call("PATCH", `/api/price-batches/${batch.id}`, { add_lines: [{ db_slug: "dairy", upc: "999999999999", new_srp: 1 }] }, env, M);
  assert.equal(out.status, 400);
  out = await call("PATCH", `/api/price-batches/${batch.id}`, { add_lines: [{ db_slug: "dairy", upc: "036000291452", new_srp: "", new_cost: "" }] }, env, M);
  assert.equal(out.status, 400);
  out = await call("PATCH", `/api/price-batches/${batch.id}`, { title: "Week 1 price update", effective_date: "bad-date" }, env, M);
  assert.equal(out.status, 400);
  // Manager edits header/adds and removes lines with base_rev.
  out = await call("PATCH", `/api/price-batches/${batch.id}`, {
    title: "Week 1 dairy prices", effective_date: "2099-01-05", add_lines: [{ db_slug: "dairy", upc: "036000291452", new_cost: 3.75 }],
    base_rev: batch.rev,
  }, env, M);
  // Duplicate product on add is rejected because Butter is already on a line.
  assert.equal(out.status, 400);
  out = await call("PATCH", `/api/price-batches/${batch.id}`, { base_rev: batch.rev - 1, title: "Oops" }, env, M);
  assert.equal(out.status, 409);
  out = await call("PATCH", `/api/price-batches/${batch.id}`, {
    base_rev: batch.rev, title: "Week 1 dairy prices",
    remove_line_ids: [batch.lines[1].id],
    add_lines: [{ db_slug: "dairy", upc: "036000291452", new_cost: 3.75, note: "Cost only" }],
  }, env, M);
  assert.equal(out.status, 200); const edited = out.data.batch;
  assert.equal(edited.title, "Week 1 dairy prices"); assert.equal(edited.line_count, 2);
  assert.equal(edited.lines.find((l) => l.upc === "036000291452").new_srp, null);
  // Manager cannot approve; admin can approve into scheduled.
  out = await call("POST", `/api/price-batches/${batch.id}/approve`, undefined, env, M); assert.equal(out.status, 403);
  out = await call("POST", `/api/price-batches/${batch.id}/approve`, undefined, env, A);
  assert.equal(out.status, 200); assert.equal(out.data.batch.status, "scheduled");
  assert.equal(out.data.batch.approved_by, "Admin One");
  // Manager sees batch in list; admin/manager detail; staff forbidden.
  out = await call("GET", "/api/price-batches", undefined, env, M);
  assert.equal(out.status, 200); assert.equal(out.data.batches.some((b) => b.id === batch.id && b.line_count === 2), true);
  out = await call("GET", `/api/price-batches/${batch.id}`, undefined, env, M); assert.equal(out.status, 200);
  // Future scheduled batch cannot be applied yet.
  out = await call("POST", `/api/price-batches/${batch.id}/apply`, undefined, env, A);
  assert.equal(out.status, 400); assert.match(out.data.message, /not due until/i);
  assert.equal(product(d1, "dairy", "012000161001").srp, 3.99);
  // Non-draft edit rejected.
  out = await call("PATCH", `/api/price-batches/${batch.id}`, { title: "Nope" }, env, M);
  assert.equal(out.status, 400);
});

test("price batches: approved/apply updates only selected fields; rollback restores and respects later edits", async () => {
  const d1 = makeD1(); schema(d1); const env = { DB: d1 };
  let out = await call("POST", "/api/price-batches", {
    title: "Manual prices", lines: [
      { db_slug: "dairy", upc: "012000161001", new_srp: 4.49, new_cost: 2.35 },
      { db_slug: "chips", upc: "012000161002", new_srp: 4.79 },
      { db_slug: "frozen", upc: "012000161003", new_cost: 1.95 },
    ],
  }, env, A);
  assert.equal(out.status, 201); const id = out.data.batch.id;
  out = await call("POST", `/api/price-batches/${id}/approve`, undefined, env, A);
  assert.equal(out.status, 200); assert.equal(out.data.batch.status, "approved");
  out = await call("POST", `/api/price-batches/${id}/apply`, undefined, env, A);
  assert.equal(out.status, 200); assert.equal(out.data.batch.status, "applied");
  assert.equal(out.data.applied, 3); assert.equal(out.data.skipped, 0);
  const milk = product(d1, "dairy", "012000161001");
  assert.equal(milk.srp, 4.49); assert.equal(milk.cost, 2.35); assert.equal(milk.quantity_on_hand, 10);
  assert.equal(milk.shelf_stock, 6); assert.equal(milk.back_stock, 4); assert.equal(milk.rev, 6);
  const chips = product(d1, "chips", "012000161002"); assert.equal(chips.srp, 4.79); assert.equal(chips.cost, 2.50);
  const peas = product(d1, "frozen", "012000161003"); assert.equal(peas.srp, 2.99); assert.equal(peas.cost, 1.95);
  assert.equal(out.data.batch.lines.find((l) => l.upc === "012000161001").prev_srp, 3.99);
  assert.equal(out.data.batch.lines.find((l) => l.upc === "012000161001").prev_cost, 2.10);
  // Change chips SRP after apply: rollback must skip that line, restore the others.
  d1._db.prepare("UPDATE inventory_products SET srp = 9.99, rev = rev + 1 WHERE db_slug='chips' AND upc='012000161002'").run();
  out = await call("POST", `/api/price-batches/${id}/apply`, undefined, env, A);
  assert.equal(out.status, 400);
  out = await call("POST", `/api/price-batches/${id}/rollback`, undefined, env, A);
  assert.equal(out.status, 200); assert.equal(out.data.batch.status, "rolled_back");
  assert.equal(out.data.restored, 2); assert.equal(out.data.skipped, 1);
  assert.equal(product(d1, "dairy", "012000161001").srp, 3.99);
  assert.equal(product(d1, "dairy", "012000161001").cost, 2.10);
  assert.equal(product(d1, "frozen", "012000161003").cost, 1.80);
  assert.equal(product(d1, "chips", "012000161002").srp, 9.99); // kept later change
  const conflictLine = out.data.batch.lines.find((l) => l.upc === "012000161002");
  assert.equal(conflictLine.result, "conflict"); assert.match(conflictLine.result_detail, /changed since apply/i);
  // Rollback again rejected.
  out = await call("POST", `/api/price-batches/${id}/rollback`, undefined, env, A); assert.equal(out.status, 400);
});

test("price batches: due scheduled batches auto-apply on list and via cron helper; missing product lines skipped", async () => {
  const d1 = makeD1(); schema(d1); const env = { DB: d1 };
  let out = await call("POST", "/api/price-batches", {
    title: "Due prices", effective_date: "2000-01-01",
    lines: [
      { db_slug: "dairy", upc: "036000291452", new_srp: 5.99 },
      { db_slug: "frozen", upc: "012000161003", new_srp: 3.29, new_cost: 1.95 },
    ],
  }, env, A);
  const id = out.data.batch.id;
  out = await call("POST", `/api/price-batches/${id}/approve`, undefined, env, A);
  assert.equal(out.data.batch.status, "scheduled");
  // Soft-delete the frozen product before apply: that line becomes missing, the other applies.
  d1._db.prepare("UPDATE inventory_products SET deleted = 1 WHERE db_slug='frozen' AND upc='012000161003'").run();
  assert.deepEqual(await applyDuePriceBatches(env), [id]);
  assert.equal(product(d1, "dairy", "036000291452").srp, 5.99);
  out = await call("GET", `/api/price-batches/${id}`, undefined, env, A);
  assert.equal(out.data.batch.status, "applied");
  assert.equal(out.data.batch.lines.find((l) => l.db_slug === "dairy").result, "applied");
  assert.equal(out.data.batch.lines.find((l) => l.db_slug === "frozen").result, "missing");
  // Applying again rejected.
  out = await call("POST", `/api/price-batches/${id}/apply`, undefined, env, A); assert.equal(out.status, 400);

  // A due scheduled batch created while no one is looking is auto-applied by GET list.
  out = await call("POST", "/api/price-batches", { title: "Auto list", effective_date: "2001-01-01",
    lines: [{ db_slug: "chips", upc: "012000161002", new_srp: 5.29 }] }, env, A);
  const id2 = out.data.batch.id;
  await call("POST", `/api/price-batches/${id2}/approve`, undefined, env, A);
  out = await call("GET", "/api/price-batches", undefined, env, A);
  assert.equal(out.status, 200);
  assert.deepEqual(out.data.auto_applied, [id2]);
  assert.equal(product(d1, "chips", "012000161002").srp, 5.29);
  const listed = out.data.batches.find((b) => b.id === id2);
  assert.equal(listed.status, "applied");
});

test("price batches: auto-detect aisle by UPC and helpful wrong-aisle errors", async () => {
  const d1 = makeD1(); schema(d1); const env = { DB: d1 };
  // Auto-detect (blank db_slug) finds the product in Dairy for a manager with dairy write.
  let out = await call("POST", "/api/price-batches", {
    title: "Auto aisle line", lines: [{ db_slug: "", upc: "012000161001", new_srp: 4.09 }],
  }, env, M);
  assert.equal(out.status, 201);
  assert.equal(out.data.batch.lines[0].db_slug, "dairy");
  assert.equal(out.data.batch.lines[0].title, "Milk 1L");
  assert.equal(out.data.batch.lines[0].new_srp, 4.09);
  // Auto-detect does not leak/select an aisle the manager cannot edit (frozen is not assigned).
  out = await call("POST", "/api/price-batches", {
    title: "Auto hidden aisle", lines: [{ db_slug: "", upc: "012000161003", new_srp: 3.29 }],
  }, env, M);
  assert.equal(out.status, 400); assert.match(out.data.message, /aisle you can edit/);
  // Explicit wrong aisle explains where the active UPC actually is (admin can edit chips).
  out = await call("POST", "/api/price-batches", {
    title: "Wrong aisle", lines: [{ db_slug: "chips", upc: "012000161001", new_srp: 4.29 }],
  }, env, A);
  assert.equal(out.status, 400); assert.match(out.data.message, /found in dairy/);
  // Admin can auto-detect any aisle.
  out = await call("POST", "/api/price-batches", {
    title: "Admin auto", lines: [{ db_slug: "auto", upc: "012000161003", new_cost: 1.99 }],
  }, env, A);
  assert.equal(out.status, 201); assert.equal(out.data.batch.lines[0].db_slug, "frozen");
});
