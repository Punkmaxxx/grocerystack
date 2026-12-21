// Per-user recent edit history (last 10 shown) + shared query helpers.
import { json, apiError, nowIso } from "./util.js";
import { actorLabel } from "./users.js";

export const HISTORY_LIMIT_VISIBLE = 10;
export const HISTORY_KEEP_PER_USER = 20;

export function historyUsername(auth) {
  const raw = auth && auth.username ? String(auth.username).trim().toLowerCase() : "";
  return (raw || "unknown").slice(0, 100);
}

function flag(value) {
  return value ? 1 : 0;
}

export async function recordEdit(env, {
  app, scope = "", auth, action, target = "", summary = "",
  before = null, after = null, changes = {},
}) {
  const username = historyUsername(auth);
  const actor = actorLabel(auth).slice(0, 80);
  const now = nowIso();
  try {
    await env.DB.prepare(
      `INSERT INTO edit_history
         (app, scope, username, actor, action, target, summary,
          before_json, after_json, changes_json, created_at)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
    ).bind(
      String(app), String(scope || ""), username, actor,
      String(action || "edit").slice(0, 80), String(target || "").slice(0, 120),
      String(summary || "").slice(0, 400),
      before === null || before === undefined ? "" : JSON.stringify(before),
      after === null || after === undefined ? "" : JSON.stringify(after),
      JSON.stringify(changes || {}), now,
    ).run();
    // Keep only the newest 20 active edits per user/scope so undoing a middle
    // entry reveals older history without unbounded growth.
    await env.DB.prepare(
      `DELETE FROM edit_history
        WHERE app = ? AND scope = ? AND username = ?
          AND id NOT IN (
            SELECT id FROM edit_history
             WHERE app = ? AND scope = ? AND username = ?
             ORDER BY id DESC LIMIT ?
          )`
    ).bind(
      app, String(scope || ""), username,
      app, String(scope || ""), username, HISTORY_KEEP_PER_USER,
    ).run();
  } catch (err) {
    // History must never break the actual mutation; log for diagnostics.
    console.error("recordEdit failed:", err && err.stack ? err.stack : err);
  }
}

export async function getHistoryRow(env, { app, scope = "", auth, id }) {
  const row = await env.DB.prepare(
    `SELECT * FROM edit_history
      WHERE id = ? AND app = ? AND scope = ? AND username = ?`
  ).bind(Number(id), String(app), String(scope || ""), historyUsername(auth)).first();
  if (!row) return null;
  const parse = (raw, fallback) => {
    if (raw === null || raw === undefined || raw === "") return fallback;
    try { return JSON.parse(raw); } catch (_) { return fallback; }
  };
  return {
    ...row,
    id: Number(row.id),
    before: parse(row.before_json, null),
    after: parse(row.after_json, null),
    changes: parse(row.changes_json, {}),
  };
}

export async function deleteHistoryRow(env, id) {
  await env.DB.prepare("DELETE FROM edit_history WHERE id = ?").bind(Number(id)).run();
}

export async function listRecentHistory(env, { app, scope = "", auth, limit = HISTORY_LIMIT_VISIBLE }) {
  const res = await env.DB.prepare(
    `SELECT id, action, target, summary, actor, created_at, changes_json
       FROM edit_history
      WHERE app = ? AND scope = ? AND username = ?
      ORDER BY id DESC LIMIT ?`
  ).bind(String(app), String(scope || ""), historyUsername(auth), Math.max(1, Math.min(Number(limit) || HISTORY_LIMIT_VISIBLE, 20))).all();
  return (res.results || []).map((row) => {
    let changes = {};
    try { changes = JSON.parse(row.changes_json || "{}") || {}; } catch (_) {}
    return {
      id: Number(row.id),
      action: row.action,
      target: row.target || "",
      summary: row.summary || "",
      changes,
      actor: row.actor || "",
      created_at: row.created_at || "",
    };
  });
}

export async function handleHistoryList(env, url, auth) {
  const app = String(url.searchParams.get("app") || "").trim().toLowerCase();
  if (app !== "inventory" && app !== "spoilage") {
    return apiError("bad_input", "app must be inventory or spoilage.", 400);
  }
  const scope = app === "inventory"
    ? String(url.searchParams.get("scope") || "").trim()
    : "";
  if (app === "inventory" && !scope) {
    return json({ app, scope, user: { username: historyUsername(auth), actor: actorLabel(auth) }, entries: [] });
  }
  if (app === "inventory") {
    const db = await env.DB.prepare(
      "SELECT 1 FROM inventory_databases WHERE slug = ? AND deleted = 0"
    ).bind(scope).first();
    if (!db) return apiError("not_found", "Database not found.", 404);
  }
  const entries = await listRecentHistory(env, { app, scope, auth });
  return json({
    app, scope,
    limit: HISTORY_LIMIT_VISIBLE,
    user: { username: historyUsername(auth), actor: actorLabel(auth) },
    entries,
  });
}

export { flag };
