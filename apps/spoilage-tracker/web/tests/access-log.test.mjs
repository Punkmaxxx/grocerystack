// Admin-only site access log: authenticated page-load/login records merged
// with global activity (DB edits, tasks, notes, imports) and access control.
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { handleAccessLog, logSiteAccess, pageLabelForPath } from "../src/access_log.js";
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
    CREATE TABLE site_access_log (
      id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, user_id INTEGER NOT NULL DEFAULT 0,
      username TEXT NOT NULL DEFAULT '', display_name TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT '',
      event TEXT NOT NULL DEFAULT 'page-load', page TEXT NOT NULL DEFAULT '', path TEXT NOT NULL DEFAULT '',
      device TEXT NOT NULL DEFAULT '', user_agent TEXT NOT NULL DEFAULT '', client_ip TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE activity_log (
      id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT, device TEXT,
      action TEXT, db_slug TEXT, target TEXT, detail TEXT
    );
  `);
}

function authFor(role, username = "admin1", via = "session") {
  return {
    id: role === "admin" ? 1 : 2, username, display_name: username === "admin1" ? "Admin One" : "Staff One",
    role, via, device: "browser", permissions: permissionsFor(role),
  };
}
const ADMIN = authFor("admin");
const MANAGER = authFor("manager", "mgr1");
const TOKEN = { ...ADMIN, via: "token", username: "desktop-sync" };

test("site access log logs authenticated page loads and logins with request metadata; page labels cover app routes", async () => {
  const d1 = makeD1(); schema(d1); const env = { DB: d1 };
  assert.equal(pageLabelForPath("/inventory/"), "Barcode Inventory");
  assert.equal(pageLabelForPath("/spoilage/"), "Spoilage Tracker");
  assert.equal(pageLabelForPath("/co-pos/bridge/"), "CoPOS Bridge");
  assert.equal(pageLabelForPath("/assets/foo.js"), "");
  const req = new Request("https://example.test/inventory/", {
    headers: { "User-Agent": "TestBrowser/1.0", "CF-Connecting-IP": "203.0.113.9", "X-Device": "desk-1" },
  });
  await logSiteAccess(env, { ...ADMIN, device: "" }, { event: "page-load", page: "Barcode Inventory", path: "/inventory/", request: req });
  await logSiteAccess(env, MANAGER, { event: "login", page: "Sign in", path: "/api/login", request: req });
  const rows = await d1.prepare("SELECT * FROM site_access_log ORDER BY id").all();
  assert.equal(rows.results.length, 2);
  assert.equal(rows.results[0].username, "admin1");
  assert.equal(rows.results[0].discard, undefined);
  assert.equal(rows.results[0].user_agent, "TestBrowser/1.0");
  assert.equal(rows.results[0].client_ip, "203.0.113.9");
  assert.equal(rows.results[0].device, "desk-1");
  assert.equal(rows.results[1].event, "login");
  assert.equal(rows.results[1].page, "Sign in");
});

test("admin access log merges access + changes, filters kind/q, hides no-op syncs, and rejects non-admins", async () => {
  const d1 = makeD1(); schema(d1); const env = { DB: d1 };
  const req = new Request("https://example.test/", { headers: { "User-Agent": "TestBrowser/1.0" } });
  await logSiteAccess(env, ADMIN, { event: "page-load", page: "Barcode Inventory", path: "/inventory/", request: req });
  await logSiteAccess(env, authFor("staff", "staff1"), { event: "page-load", page: "Spoilage Tracker", path: "/spoilage/", request: req });
  d1.exec(`
    INSERT INTO activity_log (at, actor, actor_role, device, action, db_slug, target, detail) VALUES
      ('2026-12-21T04:00:00.000Z', 'Staff One', 'staff', 'browser', 'task-create', 'dairy', '7', 'created task "Count dairy"'),
      ('2026-12-21T04:01:00.000Z', 'Staff One', 'staff', 'browser', 'note-add', 'dairy', 'task:7', 'added note on task 7'),
      ('2026-12-21T04:02:00.000Z', 'desktop-sync', 'admin', 'desktop', 'sync-add', '', '', 'additive sync by desktop-sync: +0 db, +0 categories, +0 products (80 skipped)'),
      ('2026-12-21T04:03:00.000Z', 'desktop-sync', 'admin', 'desktop', 'sync-add', '', '', 'additive sync by desktop-sync: +0 db, +0 categories, +1 product');
  `);
  const url = new URL("https://example.test/api/admin/access-log?limit=50");
  const res = await handleAccessLog(env, url, ADMIN);
  assert.equal(res.status, 200);
  const data = await res.json();
  const actions = data.entries.map((e) => `${e.source}:${e.action}`);
  assert.ok(actions.includes("access:page-load"));
  assert.ok(actions.includes("changes:task-create"));
  assert.ok(actions.includes("changes:note-add"));
  assert.ok(actions.includes("changes:sync-add"));
  assert.equal(actions.filter((a) => a === "changes:sync-add").length, 1, "no-op sync-add excluded");
  assert.equal(data.entries.every((e) => typeof e.actor === "string" && e.at), true);
  for (let i = 1; i < data.entries.length; i += 1) assert.ok(data.entries[i - 1].at >= data.entries[i].at, "descending by time");

  const accessOnly = await (await handleAccessLog(env, new URL("https://example.test/api/admin/access-log?kind=access"), ADMIN)).json();
  assert.equal(accessOnly.entries.length, 2);
  assert.equal(accessOnly.entries.every((e) => e.source === "access"), true);
  const changesOnly = await (await handleAccessLog(env, new URL("https://example.test/api/admin/access-log?kind=changes"), ADMIN)).json();
  assert.equal(changesOnly.entries.every((e) => e.source === "changes"), true);
  const qStaff = await (await handleAccessLog(env, new URL("https://example.test/api/admin/access-log?q=staff"), ADMIN)).json();
  assert.ok(qStaff.entries.length >= 2);
  assert.equal(qStaff.entries.every((e) => `${e.actor} ${e.actor_role} ${e.action} ${e.detail}`.toLowerCase().includes("staff")), true);

  const mgrRes = await handleAccessLog(env, url, MANAGER);
  assert.equal(mgrRes.status, 403);
  assert.match((await mgrRes.json()).message, /admin/i);
  const tokenRes = await handleAccessLog(env, url, TOKEN);
  assert.equal(tokenRes.status, 403);
});
