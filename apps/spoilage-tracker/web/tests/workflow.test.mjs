// Multi-user workflow tests: roles, per-aisle access, tasks, notes/@mentions, inbox, conflicts.
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { permissionsFor, aisleAccessFor, canAccessAisle, canManageTasksForAisle } from "../src/util.js";
import {
  handleWorkflowUsers, handleWorkflowDirectory, handleWorkflowTasks, handleWorkflowNotes,
  handleWorkflowInbox, notifyEditConflict,
} from "../src/workflow.js";

function makeD1() {
  const db = new DatabaseSync(":memory:");
  function wrap(sql) {
    const stmt = db.prepare(sql);
    const api = {
      _stmt: stmt, _params: [],
      bind(...args) { api._params = args; return api; },
      async first() { const row = stmt.get(...api._params); return row ? { ...row } : null; },
      async all() { return { results: (stmt.all(...api._params) || []).map((r) => ({ ...r })) }; },
      async run() { const r = stmt.run(...api._params); return { success: true, meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) } }; },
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
    CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, display_name TEXT, role TEXT, active INTEGER DEFAULT 1,
      legacy INTEGER DEFAULT 0, must_change_password INTEGER DEFAULT 0, password_hash TEXT DEFAULT '', password_salt TEXT DEFAULT '',
      password_iterations INTEGER DEFAULT 100000, email TEXT DEFAULT '', aisles_restricted INTEGER DEFAULT 0, notify_email INTEGER DEFAULT 1,
      created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', last_login_at TEXT DEFAULT '', permissions TEXT DEFAULT '');
    CREATE TABLE user_aisles (user_id INTEGER, db_slug TEXT, access TEXT, created_at TEXT, updated_at TEXT, PRIMARY KEY (user_id, db_slug));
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
  const now = "2026-12-20T10:00:00.000Z";
  d1.exec(`
    INSERT INTO inventory_databases (slug,label,sort_order,deleted) VALUES ('dairy','Dairy',0,0),('chips','Chips',1,0),('frozen','Frozen',2,0);
    INSERT INTO users (id,username,display_name,role,active,must_change_password,email,aisles_restricted,notify_email,created_at,updated_at)
      VALUES (1,'admin1','Admin One','admin',1,0,'admin@example.test',0,1,'${now}','${now}'),
             (2,'mgr1','Manager One','manager',1,0,'mgr@example.test',1,1,'${now}','${now}'),
             (3,'staff1','Staff One','staff',1,0,'staff@example.test',1,1,'${now}','${now}'),
             (4,'read1','Read Only','readonly',1,0,'','',1,'${now}','${now}');
    INSERT INTO user_aisles (user_id,db_slug,access,created_at,updated_at) VALUES (2,'dairy','write','${now}','${now}'),(2,'chips','read','${now}','${now}'),(3,'dairy','write','${now}','${now}'),(3,'chips','read','${now}','${now}'),(4,'dairy','read','${now}','${now}');
  `);
}

function authFor(id, username, name, role, restricted, accesses = {}) {
  return {
    id, username, display_name: name, role, email: `${username}@example.test`, aisles_restricted: restricted,
    aisle_accesses: accesses, notify_email: true, via: "session", permissions: permissionsFor(role),
  };
}
function req(method, path, body) {
  return new Request(`https://example.test${path}`, { method, headers: { "content-type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
}
async function jbody(res) { return await res.json(); }

const A = authFor(1, "admin1", "Admin One", "admin", false);
const M = authFor(2, "mgr1", "Manager One", "manager", true, { dairy: "write", chips: "read" });
const S = authFor(3, "staff1", "Staff One", "staff", true, { dairy: "write", chips: "read" });
const R = authFor(4, "read1", "Read Only", "readonly", true, { dairy: "read" });

test("manager role permissions and per-aisle access helper", () => {
  const mp = permissionsFor("manager");
  assert.equal(mp.canEditProductMetadata, true);
  assert.equal(mp.canDeleteInventory, true);
  assert.equal(mp.canManageDatabases, false);
  assert.equal(mp.canManageUsers, false);
  assert.equal(mp.canSyncWrite, false);
  assert.equal(mp.canManageTasks, true);
  assert.equal(permissionsFor("staff").canEditProductMetadata, false);
  assert.equal(permissionsFor("staff").canDeleteSpoilage, false);
  assert.equal(permissionsFor("readonly").canWriteInventory, false);
  assert.equal(aisleAccessFor(A, "frozen"), "manage");
  assert.equal(aisleAccessFor(M, "dairy"), "write");
  assert.equal(aisleAccessFor(M, "chips"), "read");
  assert.equal(aisleAccessFor(M, "frozen"), "none");
  assert.equal(aisleAccessFor(S, "dairy"), "write");
  assert.equal(aisleAccessFor(S, "chips"), "read");
  assert.equal(aisleAccessFor(R, "dairy"), "read");
  assert.equal(aisleAccessFor(R, "frozen"), "none");
  assert.equal(canAccessAisle(S, "chips", "write"), false);
  assert.equal(canAccessAisle(S, "dairy", "write"), true);
  assert.equal(canManageTasksForAisle(M, "dairy"), true);
  assert.equal(canManageTasksForAisle(M, "frozen"), false);
  assert.equal(canManageTasksForAisle(S, "dairy"), false);
  const legacyStaff = authFor(9, "legacy", "Legacy Staff", "staff", false);
  assert.equal(aisleAccessFor(legacyStaff, "frozen"), "write");
});

test("admin user PATCH updates roles, email, notification toggle and aisle assignments; last admin protected", async () => {
  const d1 = makeD1(); schema(d1); const env = { DB: d1 };
  let res = await handleWorkflowUsers(req("GET", "/api/workflow/users"), env, A, new URL("https://example.test/api/workflow/users"));
  assert.equal(res.status, 200); let data = await jbody(res);
  assert.equal(data.roles.includes("manager"), true);
  assert.equal(data.users.length, 4);
  const staff = data.users.find((u) => u.username === "staff1");
  res = await handleWorkflowUsers(req("PATCH", `/api/workflow/users/${staff.id}`, {
    display_name: "Staff Updated", role: "staff", email: "new@example.test", notify_email: false,
    aisles_restricted: true, aisles: [{ db_slug: "dairy", access: "manage" }, { db_slug: "frozen", access: "read" }],
  }), env, A, new URL(`https://example.test/api/workflow/users/${staff.id}`));
  assert.equal(res.status, 200); data = await jbody(res);
  assert.equal(data.user.display_name, "Staff Updated");
  assert.equal(data.user.email, "new@example.test");
  assert.equal(data.user.notify_email, false);
  assert.equal(data.user.aisles_restricted, true);
  assert.deepEqual(data.user.aisles, [{ db_slug: "dairy", access: "manage" }, { db_slug: "frozen", access: "read" }]);
  res = await handleWorkflowUsers(req("PATCH", "/api/workflow/users/3", { role: "staff" }), env, M, new URL("https://example.test/api/workflow/users/3"));
  assert.equal(res.status, 403);
  res = await handleWorkflowUsers(req("PATCH", "/api/workflow/users/1", { role: "staff" }), env, A, new URL("https://example.test/api/workflow/users/1"));
  assert.equal(res.status, 400);
  assert.match((await jbody(res)).message, /active admin/i);
  res = await handleWorkflowUsers(req("PATCH", "/api/workflow/users/3", { email: "not-an-email" }), env, A, new URL("https://example.test/api/workflow/users/3"));
  assert.equal(res.status, 400);
});

test("tasks: manager creates/assigns, staff claims/completes, notes with @mention and inbox", async () => {
  const d1 = makeD1(); schema(d1); const env = { DB: d1, DAILY_EMAIL_FROM: "Store <store@example.test>" };
  const dir = await jbody(await handleWorkflowDirectory(env));
  assert.equal(dir.users.length, 4);
  let res = await handleWorkflowTasks(req("POST", "/api/workflow/tasks", {
    title: "Count dairy case", task_type: "counts", priority: "high", db_slug: "dairy",
    upc: "012000161001", due_date: "2026-12-22", description: "Shelf + backstock",
  }), env, M, new URL("https://example.test/api/workflow/tasks"));
  assert.equal(res.status, 201); const created = (await jbody(res)).task;
  assert.equal(created.db_slug, "dairy");
  res = await handleWorkflowTasks(req("POST", "/api/workflow/tasks", { title: "Frozen reset", db_slug: "frozen" }), env, M, new URL("https://example.test/api/workflow/tasks"));
  assert.equal(res.status, 403);
  res = await handleWorkflowTasks(req("POST", "/api/workflow/tasks", { title: "No", db_slug: "dairy" }), env, S, new URL("https://example.test/api/workflow/tasks"));
  assert.equal(res.status, 403);
  res = await handleWorkflowTasks(req("POST", "/api/workflow/tasks", { title: "Frozen receiving", task_type: "receiving", db_slug: "frozen" }), env, A, new URL("https://example.test/api/workflow/tasks"));
  const frozenTask = (await jbody(res)).task;
  res = await handleWorkflowTasks(req("GET", "/api/workflow/tasks"), env, M, new URL("https://example.test/api/workflow/tasks"));
  const list = await jbody(res);
  assert.equal(list.tasks.some((t) => t.id === frozenTask.id), false);
  res = await handleWorkflowTasks(req("GET", `/api/workflow/tasks/${frozenTask.id}`), env, M, new URL(`https://example.test/api/workflow/tasks/${frozenTask.id}`));
  assert.equal(res.status, 403);
  res = await handleWorkflowTasks(req("PATCH", `/api/workflow/tasks/${created.id}`, { action: "claim" }), env, S, new URL(`https://example.test/api/workflow/tasks/${created.id}`));
  assert.equal(res.status, 200); let task = (await jbody(res)).task;
  assert.equal(task.assignee_username, "staff1"); assert.equal(task.status, "in_progress");
  res = await handleWorkflowTasks(req("PATCH", `/api/workflow/tasks/${created.id}`, { action: "unclaim" }), env, S, new URL(`https://example.test/api/workflow/tasks/${created.id}`));
  task = (await jbody(res)).task;
  assert.equal(task.assignee_username, ""); assert.equal(task.status, "open");
  res = await handleWorkflowTasks(req("PATCH", `/api/workflow/tasks/${created.id}`, { assignee_user_id: 3, priority: "urgent", base_rev: task.rev }), env, M, new URL(`https://example.test/api/workflow/tasks/${created.id}`));
  assert.equal(res.status, 200); task = (await jbody(res)).task;
  res = await handleWorkflowTasks(req("PATCH", `/api/workflow/tasks/${created.id}`, { status: "done", base_rev: task.rev - 1 }), env, S, new URL(`https://example.test/api/workflow/tasks/${created.id}`));
  assert.equal(res.status, 409);
  res = await handleWorkflowInbox(req("GET", "/api/workflow/inbox"), env, S, new URL("https://example.test/api/workflow/inbox"));
  let inbox = await jbody(res);
  assert.equal(inbox.unread_count, 1);
  assert.equal(inbox.notifications[0].kind, "task_assigned");
  res = await handleWorkflowTasks(req("PATCH", `/api/workflow/tasks/${created.id}`, { title: "Hacked", base_rev: task.rev }), env, S, new URL(`https://example.test/api/workflow/tasks/${created.id}`));
  assert.equal(res.status, 403);
  res = await handleWorkflowNotes(req("POST", "/api/workflow/notes", { task_id: created.id, body: "Started @mgr1 please check" }), env, S, new URL("https://example.test/api/workflow/notes"));
  assert.equal(res.status, 201); const note = await jbody(res);
  assert.deepEqual(note.mentions.map((m) => m.username), ["mgr1"]);
  res = await handleWorkflowInbox(req("GET", "/api/workflow/inbox"), env, M, new URL("https://example.test/api/workflow/inbox"));
  inbox = await jbody(res);
  assert.equal(inbox.notifications.some((n) => n.kind === "mention"), true);
  res = await handleWorkflowTasks(req("PATCH", `/api/workflow/tasks/${created.id}`, { status: "done", base_rev: task.rev }), env, S, new URL(`https://example.test/api/workflow/tasks/${created.id}`));
  task = (await jbody(res)).task;
  assert.equal(task.status, "done"); assert.equal(task.completed_by, "Staff One");
  const active = await jbody(await handleWorkflowTasks(req("GET", "/api/workflow/tasks"), env, S, new URL("https://example.test/api/workflow/tasks")));
  assert.equal(active.tasks.some((t) => t.id === created.id), false);
  const finished = await jbody(await handleWorkflowTasks(req("GET", "/api/workflow/tasks?status=done"), env, S, new URL("https://example.test/api/workflow/tasks?status=done")));
  assert.equal(finished.tasks.some((t) => t.id === created.id && t.status === "done"), true);
  assert.equal(finished.tasks.every((t) => t.status === "done"), true);
  const all = await jbody(await handleWorkflowTasks(req("GET", "/api/workflow/tasks?include_done=1"), env, S, new URL("https://example.test/api/workflow/tasks?include_done=1")));
  assert.equal(all.tasks.some((t) => t.id === created.id && t.status === "done"), true);
  // Finishing a task clears its inbox entries and unread badge for assignee + mention recipients.
  inbox = await jbody(await handleWorkflowInbox(req("GET", "/api/workflow/inbox"), env, S, new URL("https://example.test/api/workflow/inbox")));
  assert.equal(inbox.unread_count, 0);
  assert.equal(inbox.notifications.some((n) => n.task_id === created.id), false);
  const mgrInbox = await jbody(await handleWorkflowInbox(req("GET", "/api/workflow/inbox?unread_only=1"), env, M, new URL("https://example.test/api/workflow/inbox?unread_only=1")));
  assert.equal(mgrInbox.unread_count, 0);
  assert.equal(mgrInbox.notifications.some((n) => n.task_id === created.id), false);
  res = await handleWorkflowNotes(req("POST", "/api/workflow/notes", { db_slug: "dairy", body: "no" }), env, R, new URL("https://example.test/api/workflow/notes"));
  assert.equal(res.status, 403);
  res = await handleWorkflowNotes(req("POST", "/api/workflow/notes", { db_slug: "chips", body: "read aisle write" }), env, S, new URL("https://example.test/api/workflow/notes"));
  assert.equal(res.status, 403);
  res = await handleWorkflowNotes(req("POST", "/api/workflow/notes", { db_slug: "dairy", body: "Dairy note @read1" }), env, S, new URL("https://example.test/api/workflow/notes"));
  assert.equal(res.status, 201);
  inbox = await jbody(await handleWorkflowInbox(req("GET", "/api/workflow/inbox"), env, R, new URL("https://example.test/api/workflow/inbox")));
  assert.equal(inbox.notifications.some((n) => n.kind === "mention"), true);
  res = await handleWorkflowInbox(req("POST", "/api/workflow/inbox/read", { all: true }), env, R, new URL("https://example.test/api/workflow/inbox/read"));
  assert.equal((await jbody(res)).unread_count, 0);
});

test("machine token task creation resolves service actor and notifies mentioned admins", async () => {
  const d1 = makeD1(); schema(d1);
  d1.exec(`INSERT INTO users (id,username,display_name,role,active,must_change_password,email,aisles_restricted,notify_email,created_at,updated_at)
    VALUES (5,'admin2','Admin Two','admin',1,0,'admin2@example.test',0,1,'2026-12-20T10:00:00Z','2026-12-20T10:00:00Z')`);
  const env = { DB: d1 };
  const tokenAuth = {
    id: 0, username: "Main Desktop", display_name: "Main Desktop", role: "admin",
    via: "token", permissions: permissionsFor("admin"),
  };
  let res = await handleWorkflowTasks(req("POST", "/api/workflow/tasks", {
    title: "Contact vendor for credit, investigate short-dated products",
    description: "Short-dated delivery\nAisle: Dairy (dairy)\nAdmin users included: @admin1 @admin2",
    task_type: "receiving", priority: "urgent", db_slug: "dairy",
    upc: "036000291452", assignee_username: "admin1",
  }), env, tokenAuth, new URL("https://example.test/api/workflow/tasks"));
  assert.equal(res.status, 201);
  const data = await jbody(res);
  assert.equal(data.task.priority, "urgent");
  assert.equal(data.task.db_slug, "dairy");
  assert.equal(data.task.assignee_username, "admin1");
  assert.equal(data.task.created_by_name, "Main Desktop");
  const notifRes = await d1.prepare(
    "SELECT user_id, kind FROM workflow_notifications WHERE task_id = ? ORDER BY user_id"
  ).bind(data.task.id).all();
  const rows = (notifRes.results || []).map((r) => [Number(r.user_id), r.kind]);
  assert.deepEqual(rows, [[1, "task_assigned"], [5, "mention"]]);
});

test("conflict notifications reach both actors and optional email sends through Brevo", async () => {
  const d1 = makeD1(); schema(d1);
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), body: JSON.parse(init.body) });
    return new Response(JSON.stringify({ messageId: "test" }), { status: 201, headers: { "content-type": "application/json" } });
  };
  try {
    const env = { DB: d1, BREVO_API_KEY: "test-key", DAILY_EMAIL_FROM: "Store <store@example.test>" };
    await notifyEditConflict(env, { auth: A, other: "Manager One", dbSlug: "dairy", upc: "012000161001", message: "Product name changed on another device." });
    let res = await handleWorkflowInbox(req("GET", "/api/workflow/inbox"), env, A, new URL("https://example.test/api/workflow/inbox"));
    let data = await jbody(res);
    assert.equal(data.notifications.some((n) => n.kind === "conflict" && n.upc === "012000161001"), true);
    res = await handleWorkflowInbox(req("GET", "/api/workflow/inbox"), env, M, new URL("https://example.test/api/workflow/inbox"));
    data = await jbody(res);
    assert.equal(data.notifications.some((n) => n.kind === "conflict" && n.actor_name === "Admin One"), true);
    assert.equal(calls.length, 2);
    assert.match(calls[0].url, /\/v3\/smtp\/email$/);
    assert.equal(calls[0].body.to[0].email, "admin@example.test");
    assert.equal(calls[0].body.sender.email, "store@example.test");
    d1.exec("UPDATE users SET notify_email = 0 WHERE id = 2");
    const before = calls.length;
    await notifyEditConflict(env, { auth: A, other: "mgr1", dbSlug: "dairy", upc: "036000291452", message: "Conflict on chips." });
    assert.equal(calls.length, before + 1);
    assert.equal(calls[calls.length - 1].body.to[0].email, "admin@example.test");
    res = await handleWorkflowInbox(req("GET", "/api/workflow/inbox"), env, M, new URL("https://example.test/api/workflow/inbox"));
    data = await jbody(res);
    assert.equal(data.notifications.some((n) => n.kind === "conflict" && n.upc === "036000291452"), true);
  } finally {
    globalThis.fetch = originalFetch;
  }
});
