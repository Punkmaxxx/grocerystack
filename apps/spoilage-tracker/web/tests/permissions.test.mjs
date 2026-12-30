// Per-user permission catalog, overrides in users.permissions, and enforcement checks.
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import {
  permissionsFor, permissionDefaultsForRole, parsePermissionOverrides, hasPermission,
  PERMISSION_KEYS,
} from "../src/util.js";
import { handleWorkflowUsers } from "../src/workflow.js";
import { handleCreateProduct, handleUpdateProduct, handleScan } from "../src/inventory_products.js";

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
    CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, display_name TEXT, role TEXT,
      active INTEGER DEFAULT 1, legacy INTEGER DEFAULT 0, must_change_password INTEGER DEFAULT 0,
      password_hash TEXT DEFAULT '', password_salt TEXT DEFAULT '', password_iterations INTEGER DEFAULT 100000,
      email TEXT DEFAULT '', aisles_restricted INTEGER DEFAULT 0, notify_email INTEGER DEFAULT 1,
      permissions TEXT DEFAULT '', created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '',
      last_login_at TEXT DEFAULT '');
    CREATE TABLE user_aisles (user_id INTEGER, db_slug TEXT, access TEXT, created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', PRIMARY KEY (user_id, db_slug));
    CREATE TABLE inventory_databases (slug TEXT PRIMARY KEY, label TEXT, sort_order INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0);
    CREATE TABLE activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT, device TEXT, action TEXT, db_slug TEXT, target TEXT, detail TEXT);
    CREATE TABLE workflow_tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, description TEXT DEFAULT '', task_type TEXT DEFAULT 'custom',
      status TEXT DEFAULT 'open', priority TEXT DEFAULT 'normal', assignee_user_id INTEGER DEFAULT 0, assignee_username TEXT DEFAULT '',
      assignee_name TEXT DEFAULT '', db_slug TEXT DEFAULT '', upc TEXT DEFAULT '', due_date TEXT DEFAULT '', created_by_id INTEGER DEFAULT 0,
      created_by TEXT DEFAULT '', created_by_name TEXT DEFAULT '', claimed_at TEXT DEFAULT '', claimed_by TEXT DEFAULT '', completed_at TEXT DEFAULT '',
      completed_by TEXT DEFAULT '', created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', rev INTEGER DEFAULT 1, deleted INTEGER DEFAULT 0);
    CREATE TABLE workflow_notes (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER DEFAULT 0, db_slug TEXT DEFAULT '', upc TEXT DEFAULT '',
      body TEXT, mentions_json TEXT DEFAULT '[]', author_id INTEGER DEFAULT 0, author_username TEXT DEFAULT '', author_name TEXT DEFAULT '',
      created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', deleted INTEGER DEFAULT 0);
    CREATE TABLE workflow_notifications (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER DEFAULT 0, username TEXT DEFAULT '',
      kind TEXT DEFAULT 'activity', title TEXT DEFAULT '', body TEXT DEFAULT '', task_id INTEGER DEFAULT 0, note_id INTEGER DEFAULT 0,
      db_slug TEXT DEFAULT '', upc TEXT DEFAULT '', actor_name TEXT DEFAULT '', created_at TEXT DEFAULT '', read_at TEXT DEFAULT '',
      emailed_at TEXT DEFAULT '', dedupe_key TEXT DEFAULT '');
  `);
  d1.exec(`
    INSERT INTO inventory_databases (slug, label, sort_order, deleted) VALUES ('dairy','Dairy',0,0);
    INSERT INTO users (id, username, display_name, role, active, must_change_password, email, aisles_restricted, notify_email, permissions, created_at, updated_at)
      VALUES (1,'admin1','Admin One','admin',1,0,'admin@example.test',0,1,'','2026-12-20T10:00:00Z','2026-12-20T10:00:00Z'),
             (2,'staff1','Staff One','staff',1,0,'staff@example.test',0,1,'','2026-12-20T10:00:00Z','2026-12-20T10:00:00Z');
  `);
}

const ADMIN = {
  id: 1, username: "admin1", display_name: "Admin One", role: "admin",
  via: "session", permissions: permissionsFor("admin"),
};
const req = (method, path, body) => new Request(`https://example.test${path}`, {
  method, headers: { "content-type": "application/json" },
  body: body === undefined ? undefined : JSON.stringify(body),
});

test("permission catalog defaults and per-user override helpers", () => {
  assert.ok(PERMISSION_KEYS.includes("canCreateProducts"));
  assert.ok(PERMISSION_KEYS.includes("canRemoveStock"));
  assert.ok(PERMISSION_KEYS.includes("canResetStock"));
  assert.equal(permissionsFor("staff").canEditProductMetadata, false);
  assert.equal(permissionsFor("staff").canRemoveStock, true);
  assert.equal(permissionsFor("readonly").canCreateProducts, false);
  assert.equal(permissionsFor("admin").canManageUsers, true);
  const staff = permissionsFor("staff", { canEditProductMetadata: true, canCreateProducts: false });
  assert.equal(staff.canEditProductMetadata, true);
  assert.equal(staff.canCreateProducts, false);
  assert.equal(permissionsFor("admin", { canManageUsers: false }).canManageUsers, false);
  assert.deepEqual(parsePermissionOverrides('{"canRemoveStock":false,"bogus":true,"canResetStock":"yes"}'), { canRemoveStock: false });
  assert.equal(hasPermission({ role: "readonly", permissions: {} }, "canAuditCatalog"), true);
  assert.equal(hasPermission({ role: "staff", permissions: { canWriteInventory: false } }, "canWriteInventory"), false);
  assert.equal(permissionDefaultsForRole("manager").canManagePriceBatches, true);
});

test("workflow users API stores per-user permission toggles and guards manage-users", async () => {
  const d1 = makeD1(); schema(d1); const env = { DB: d1 };
  let res = await handleWorkflowUsers(req("GET", "/api/workflow/users"), env, ADMIN, new URL("https://example.test/api/workflow/users"));
  assert.equal(res.status, 200);
  let data = await res.json();
  assert.ok(data.permission_catalog.some((p) => p.key === "canDeleteInventory" && p.label === "Delete products"));
  assert.equal(data.permission_defaults.admin.canCreateProducts, true);
  assert.equal(data.permission_defaults.readonly.canWriteInventory, false);
  assert.equal(data.users.find((u) => u.id === 2).permissions.canRemoveStock, true);

  res = await handleWorkflowUsers(req("POST", "/api/workflow/users", {
    username: "newbie", display_name: "New Bee", role: "staff", password: "secret1",
    permissions: { canCreateProducts: false, canEditProductMetadata: true, canRemoveStock: false },
  }), env, ADMIN, new URL("https://example.test/api/workflow/users"));
  assert.equal(res.status, 201);
  data = await res.json();
  const created = data.user;
  assert.equal(created.permissions.canCreateProducts, false);
  assert.equal(created.permissions.canEditProductMetadata, true);
  assert.equal(created.permissions.canRemoveStock, false);
  assert.equal(created.permissions.canResetStock, true); // untouched key falls back to staff default

  res = await handleWorkflowUsers(req("PATCH", `/api/workflow/users/${created.id}`, {
    permissions: { canDeleteInventory: true, canAuditStock: true },
  }), env, ADMIN, new URL(`https://example.test/api/workflow/users/${created.id}`));
  assert.equal(res.status, 200);
  data = await res.json();
  assert.equal(data.user.permissions.canDeleteInventory, true);
  assert.equal(data.user.permissions.canAuditStock, true);
  assert.equal(data.user.permissions.canCreateProducts, true); // cleared overrides -> staff defaults

  // Last active manager-user cannot lose Manage users & permissions.
  res = await handleWorkflowUsers(req("PATCH", "/api/workflow/users/1", {
    permissions: { canManageUsers: false },
  }), env, ADMIN, new URL("https://example.test/api/workflow/users/1"));
  assert.equal(res.status, 400);
  data = await res.json();
  assert.match(data.message, /Manage users/);

  // A staff user explicitly granted Manage users can manage users too.
  const staffAdmin = {
    id: 2, username: "staff1", display_name: "Staff One", role: "staff", via: "session",
    permissions: permissionsFor("staff", { canManageUsers: true }),
  };
  res = await handleWorkflowUsers(req("GET", "/api/workflow/users"), env, staffAdmin, new URL("https://example.test/api/workflow/users"));
  assert.equal(res.status, 200);
});

test("new granular permissions are enforced server-side", async () => {
  const staffNoCreate = { role: "staff", via: "session", permissions: permissionsFor("staff", { canCreateProducts: false }) };
  let res = await handleCreateProduct(req("POST", "/api/inventory/products", {
    db: "dairy", upc: "012000161001", title: "Nope",
  }), {}, staffNoCreate);
  assert.equal(res.status, 403);
  assert.match((await res.json()).message, /create new products/i);

  const staffNoWrite = { role: "staff", via: "session", permissions: permissionsFor("staff", { canWriteInventory: false }) };
  res = await handleScan(req("POST", "/api/inventory/scan", {
    db: "dairy", upc: "012000161001",
  }), {}, staffNoWrite);
  assert.equal(res.status, 403);

  // Staff cannot edit metadata by default (but can with an explicit toggle).
  const staff = { role: "staff", via: "session", permissions: permissionsFor("staff"),
    aisles_restricted: false, aisle_accesses: {} };
  res = await handleUpdateProduct(req("PATCH", "/api/inventory/products/012000161001?db=dairy", {
    title: "Changed",
  }), { DB: { prepare() { throw new Error("should not reach DB"); } } }, "012000161001",
  new URL("https://example.test/api/inventory/products/012000161001?db=dairy"), staff);
  assert.equal(res.status, 403);
  assert.match((await res.json()).message, /product metadata/i);
});
