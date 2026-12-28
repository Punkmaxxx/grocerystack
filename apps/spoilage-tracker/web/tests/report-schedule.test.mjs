import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";

import {
  handleReportRecipients, handleSendReportEmail, handleMarkReportSent,
  handleRunDailyEmail, readReportSettings, writeReportSettings,
} from "../src/daily_email.js";

const ADMIN = {
  id: 1, username: "admin", display_name: "Admin", role: "admin",
  device: "test",
  permissions: {
    canRead: true, canManageRecipients: true, canSendReportEmail: true,
  },
};

function makeD1() {
  const db = new DatabaseSync(":memory:");
  db.exec(`
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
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
      quantity_on_hand INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
      rev INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0,
      field_updates TEXT NOT NULL DEFAULT '{}',
      PRIMARY KEY (db_slug, upc)
    );
    CREATE VIEW reference_products AS
      SELECT p.upc, p.title, p.brand, p.category, p.size,
             d.label AS source, d.sort_order AS sort_order
        FROM inventory_products p
        JOIN inventory_databases d ON d.slug = p.db_slug
       WHERE p.deleted = 0 AND d.deleted = 0;
    CREATE TABLE report_recipients (
      email TEXT PRIMARY KEY,
      created_at TEXT NOT NULL DEFAULT '',
      created_by TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE report_settings (
      id INTEGER PRIMARY KEY CHECK (id = 1),
      send_time TEXT NOT NULL DEFAULT '07:00',
      frequency TEXT NOT NULL DEFAULT 'daily',
      last_sent_at TEXT NOT NULL DEFAULT '',
      last_sent_date TEXT NOT NULL DEFAULT '',
      updated_at TEXT NOT NULL DEFAULT '',
      updated_by TEXT NOT NULL DEFAULT ''
    );
    INSERT INTO report_settings (id, send_time, frequency) VALUES (1, '07:00', 'daily');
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
    INSERT INTO inventory_products (db_slug, upc, title, brand, category, size, deleted)
    VALUES ('dairy', '036000291452', 'Whole Milk', 'Lactaid', 'Milk', '1 gal', 0);
    INSERT INTO expirations
      (upc, expiration_date, quantity, source_db, recorded_at, updated_at,
       location, entry_mode, deleted)
    VALUES ('036000291452', '2026-12-20', 4, 'dairy',
            '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z', 'shelf', 'delivery', 0);
  `);
  const wrap = (stmt, params = []) => ({
    bind(...args) { return wrap(stmt, args); },
    async first() { return stmt.get(...params); },
    async all() { return { results: stmt.all(...params) }; },
    async run() {
      const info = stmt.run(...params);
      return { meta: { changes: Number(info.changes || 0) } };
    },
    _stmt: stmt, _params: params,
  });
  return {
    prepare(sql) { return wrap(db.prepare(sql)); },
    async batch(stmts) {
      const out = [];
      for (const st of stmts) {
        if (st && st._stmt) {
          const info = st._stmt.run(...(st._params || []));
          out.push({ meta: { changes: Number(info.changes || 0) } });
        } else if (st && typeof st.run === "function") {
          out.push(await st.run());
        }
      }
      return out;
    },
    exec(sql) { db.exec(sql); },
    _raw: db,
  };
}

function makeEnv() {
  return {
    DB: makeD1(),
    STORE_TZ: "UTC",
    REPORT_DAYS: "6",
    RED_FLAG_UNITS: "12",
    DAILY_EMAIL_TO: "fallback@example.com",
    DAILY_EMAIL_FROM: "Spoilage <spoilage@example.com>",
    BREVO_API_KEY: "test-brevo-key",
    CRON_SECRET: "cron-secret",
  };
}

function req(url, method = "GET", body = null, headers = {}) {
  const init = { method, headers: { ...headers } };
  if (body !== null) {
    init.headers["content-type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  return new Request(`https://example.test${url}`, init);
}

async function withFetch(fn) {
  const old = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), body: JSON.parse(init.body || "{}"), headers: init.headers || {} });
    return new Response(JSON.stringify({ messageId: `msg-${calls.length}` }), {
      status: 201, headers: { "content-type": "application/json" },
    });
  };
  try {
    return await fn(calls);
  } finally {
    globalThis.fetch = old;
  }
}

test("report recipients GET/PUT stores every address plus time and frequency", async () => {
  const env = makeEnv();
  let res = await handleReportRecipients(req("/api/report/recipients"), env, ADMIN,
    new URL("https://example.test/api/report/recipients"));
  assert.equal(res.status, 200);
  let data = await res.json();
  assert.deepEqual(data.recipients, []);
  assert.equal(data.source, "env");
  assert.equal(data.schedule.send_time, "07:00");
  assert.equal(data.schedule.frequency, "daily");
  assert.equal(data.schedule.timezone, "UTC");

  res = await handleReportRecipients(
    req("/api/report/recipients", "PUT", {
      emails: ["one@example.com", "two@example.com", "one@example.com"],
      send_time: "8:15", frequency: "2x a day",
    }), env, ADMIN, new URL("https://example.test/api/report/recipients"));
  assert.equal(res.status, 200);
  data = await res.json();
  assert.deepEqual(data.recipients, ["one@example.com", "two@example.com"]);
  assert.equal(data.source, "list");
  assert.equal(data.schedule.send_time, "08:15");
  assert.equal(data.schedule.frequency, "twice_daily");
  assert.equal(data.schedule.frequency_label, "2x a day");
  const rows = env.DB._raw.prepare("SELECT email FROM report_recipients ORDER BY email").all();
  assert.deepEqual(rows.map((r) => r.email), ["one@example.com", "two@example.com"]);

  // Invalid schedule is rejected without touching the saved list.
  res = await handleReportRecipients(
    req("/api/report/recipients", "PUT", {
      emails: ["bad@example.com"], send_time: "25:00", frequency: "daily",
    }), env, ADMIN, new URL("https://example.test/api/report/recipients"));
  assert.equal(res.status, 400);
  res = await handleReportRecipients(
    req("/api/report/recipients", "PUT", {
      emails: ["bad@example.com"], send_time: "07:00", frequency: "hourly",
    }), env, ADMIN, new URL("https://example.test/api/report/recipients"));
  assert.equal(res.status, 400);
  const settings = await readReportSettings(env);
  assert.equal(settings.send_time, "08:15");
  assert.equal(settings.frequency, "twice_daily");
  const still = env.DB._raw.prepare("SELECT email FROM report_recipients ORDER BY email").all();
  assert.deepEqual(still.map((r) => r.email), ["one@example.com", "two@example.com"]);

  // Non-admin cannot read or write recipients.
  const staff = { ...ADMIN, role: "staff", permissions: { canRead: true } };
  res = await handleReportRecipients(req("/api/report/recipients"), env, staff,
    new URL("https://example.test/api/report/recipients"));
  assert.equal(res.status, 403);
});

test("daily schedule skips before due, sends all recipients once, and marks last sent", async () => {
  const env = makeEnv();
  await writeReportSettings(env, { send_time: "08:15", frequency: "twice_daily" }, ADMIN);
  await handleReportRecipients(
    req("/api/report/recipients", "PUT", {
      emails: ["one@example.com", "two@example.com"],
      send_time: "08:15", frequency: "twice_daily",
    }), env, ADMIN, new URL("https://example.test/api/report/recipients"));

  await withFetch(async (calls) => {
    const run = async (iso, query = "") => {
      const url = new URL(`https://example.test/api/run-daily-email${query}`);
      return handleRunDailyEmail(
        new Request(url, { method: "POST", headers: { Authorization: "Bearer cron-secret" } }),
        env, url, iso);
    };

    // Before the 08:15 slot: nothing sent yet.
    let res = await run("2026-12-16T08:14:00Z");
    let data = await res.json();
    assert.equal(res.status, 200);
    assert.equal(data.sent, false);
    assert.equal(data.skipped, "not_due");
    assert.equal(calls.length, 0);

    // At the slot: Brevo payload includes every saved recipient.
    res = await run("2026-12-16T08:15:05Z");
    data = await res.json();
    assert.equal(res.status, 200);
    assert.equal(data.sent, true);
    assert.equal(data.sent_to, 2);
    assert.deepEqual(data.recipients, ["one@example.com", "two@example.com"]);
    assert.equal(data.recipients_source, "list");
    assert.equal(calls.length, 1);
    assert.deepEqual(calls[0].body.to.map((t) => t.email), ["one@example.com", "two@example.com"]);
    assert.equal(data.schedule.last_sent_at, "2026-12-16T08:15:05.000Z");
    assert.equal(data.schedule.last_sent_date, "2026-12-16");

    // Same slot again is not due.
    res = await run("2026-12-16T08:20:00Z");
    data = await res.json();
    assert.equal(data.sent, false);
    assert.equal(data.skipped, "not_due");
    assert.equal(calls.length, 1);

    // Dry run at the next slot (20:15) previews without sending or marking.
    res = await run("2026-12-16T20:15:00Z", "?dry=1");
    data = await res.json();
    assert.equal(data.dry, true);
    assert.equal(data.sent, false);
    assert.equal(data.schedule.due, true);
    assert.equal(calls.length, 1);
    const settings = await readReportSettings(env);
    assert.equal(settings.last_sent_at, "2026-12-16T08:15:05.000Z");

    // Force bypasses the not-due gate and still sends to everyone.
    res = await run("2026-12-16T08:30:00Z", "?force=1");
    data = await res.json();
    assert.equal(data.sent, true);
    assert.equal(data.sent_to, 2);
    assert.equal(calls.length, 2);

    // Missing CRON_SECRET auth is rejected.
    res = await handleRunDailyEmail(
      new Request("https://example.test/api/run-daily-email"),
      env, new URL("https://example.test/api/run-daily-email"), "2026-12-16T08:30:00Z");
    assert.equal(res.status, 401);
  });
});

test("manual send and mark-sent cover every recipient and affect the shared schedule", async () => {
  const env = makeEnv();
  await handleReportRecipients(
    req("/api/report/recipients", "PUT", {
      emails: ["one@example.com", "two@example.com"],
      send_time: "07:00", frequency: "daily",
    }), env, ADMIN, new URL("https://example.test/api/report/recipients"));

  await withFetch(async (calls) => {
    let res = await handleSendReportEmail(
      req("/api/report/send-email", "POST", {}), env, ADMIN,
      new URL("https://example.test/api/report/send-email?dry=1"));
    let data = await res.json();
    assert.equal(data.dry, true);
    assert.equal(data.sent, false);
    assert.equal(data.sent_to, undefined);
    assert.deepEqual(data.recipients, ["one@example.com", "two@example.com"]);
    assert.equal(calls.length, 0);

    res = await handleSendReportEmail(
      req("/api/report/send-email", "POST", {}), env, ADMIN,
      new URL("https://example.test/api/report/send-email"), "2026-12-16T08:30:00Z");
    data = await res.json();
    assert.equal(res.status, 200);
    assert.equal(data.sent, true);
    assert.equal(data.sent_to, 2);
    assert.deepEqual(calls[0].body.to.map((t) => t.email), ["one@example.com", "two@example.com"]);
    assert.equal(data.schedule.last_sent_date, "2026-12-16");

    // Mark-sent (desktop SMTP path) records the send for the schedule.
    res = await handleMarkReportSent(
      req("/api/report/mark-sent", "POST", {}), env, ADMIN,
      new URL("https://example.test/api/report/mark-sent"), "2026-12-17T06:30:00Z");
    data = await res.json();
    assert.equal(res.status, 200);
    assert.equal(data.schedule.last_sent_at, "2026-12-17T06:30:00.000Z");
    assert.equal(data.schedule.last_sent_date, "2026-12-17");

    // Manual send to empty list uses env fallback (still sends to that address).
    await handleReportRecipients(
      req("/api/report/recipients", "PUT", {
        emails: [], send_time: "07:00", frequency: "daily",
      }), env, ADMIN, new URL("https://example.test/api/report/recipients"));
    res = await handleSendReportEmail(
      req("/api/report/send-email", "POST", {}), env, ADMIN,
      new URL("https://example.test/api/report/send-email?dry=1"));
    data = await res.json();
    assert.deepEqual(data.recipients, ["fallback@example.com"]);
    assert.equal(data.recipients_source, "env");
  });
});
