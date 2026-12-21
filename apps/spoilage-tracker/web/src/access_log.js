// Admin-only site access log + sign-in logging.
// Page-load events live in site_access_log; combined admin view merges those
// with the global activity_log (database edits, tasks, notes, imports, etc.).
import { json, apiError, nowIso } from "./util.js";

const PAGE_LABELS = {
  "/": "Home / Login",
  "/index.html": "Home / Login",
  "/inventory/": "Barcode Inventory",
  "/inventory/index.html": "Barcode Inventory",
  "/spoilage/": "Spoilage Tracker",
  "/spoilage/index.html": "Spoilage Tracker",
  "/co-pos/": "CoPOS area",
  "/co-pos/index.html": "CoPOS area",
  "/co-pos/sim/": "CoPOS Simulator",
  "/co-pos/sim/index.html": "CoPOS Simulator",
  "/co-pos/bridge/": "CoPOS Bridge",
  "/co-pos/bridge/index.html": "CoPOS Bridge",
};

export function pageLabelForPath(pathname) {
  return PAGE_LABELS[String(pathname || "")] || "";
}

function cleanText(value, max = 200) {
  return String(value === null || value === undefined ? "" : value)
    .replace(/[\u0000-\u001f\u007f]/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, max);
}

export function requestClientInfo(request) {
  const headers = (request && request.headers) || new Headers();
  const ua = cleanText(headers.get("User-Agent") || "", 300);
  const ipRaw = (headers.get("CF-Connecting-IP") || headers.get("X-Forwarded-For") || "").split(",")[0];
  const ip = cleanText(ipRaw, 80);
  const device = cleanText(headers.get("X-Device") || "", 48);
  return { userAgent: ua, clientIp: ip, device };
}

export async function logSiteAccess(env, auth, opts = {}) {
  if (!env || !env.DB || !auth || !auth.username) return;
  try {
    const info = requestClientInfo(opts.request || null);
    const device = cleanText(opts.device !== undefined ? opts.device : ((auth && auth.device) || info.device), 48);
    await env.DB.prepare(
      `INSERT INTO site_access_log
         (at, user_id, username, display_name, role, event, page, path, device, user_agent, client_ip)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
    ).bind(
      nowIso(),
      Number(auth.id || 0),
      cleanText(auth.username, 100),
      cleanText(auth.display_name || auth.username, 100),
      cleanText(auth.role || "", 20),
      cleanText(opts.event || "page-load", 40),
      cleanText(opts.page || "", 80),
      cleanText(opts.path || "", 200),
      device,
      info.userAgent,
      info.clientIp
    ).run();
  } catch (err) { console.error("site_access_log insert failed:", err && err.message ? err.message : String(err)); }
}

function isAdminViewer(auth) {
  return Boolean(auth && auth.role === "admin" && auth.via !== "token");
}

function mapAccessRow(row) {
  const actor = row.display_name || row.username || "unknown";
  return {
    source: "access",
    id: `access:${row.id}`,
    row_id: row.id,
    at: row.at || "",
    actor,
    username: row.username || "",
    actor_role: row.role || "",
    action: row.event || "page-load",
    page: row.page || "",
    target: row.page || "",
    path: row.path || "",
    device: row.device || "",
    user_agent: row.user_agent || "",
    client_ip: row.client_ip || "",
    db_slug: "",
    detail: "",
  };
}

function mapChangeRow(row) {
  return {
    source: "changes",
    id: `change:${row.id}`,
    row_id: row.id,
    at: row.at || "",
    actor: row.actor || "unknown",
    username: "",
    actor_role: row.actor_role || "",
    action: row.action || "activity",
    page: "",
    target: row.target || "",
    path: "",
    device: row.device || "",
    user_agent: "",
    client_ip: "",
    db_slug: row.db_slug || "",
    detail: row.detail || "",
  };
}

export async function handleAccessLog(env, url, auth) {
  if (!isAdminViewer(auth)) {
    return apiError("forbidden", "Only admin accounts can view the site access log.", 403);
  }
  const rawLimit = Number.parseInt(url.searchParams.get("limit") || "300", 10);
  const limit = Math.max(1, Math.min(500, Number.isFinite(rawLimit) ? rawLimit : 300));
  const kindRaw = String(url.searchParams.get("kind") || "all").toLowerCase();
  const kind = ["all", "access", "changes"].includes(kindRaw) ? kindRaw : "all";
  const q = cleanText(url.searchParams.get("q") || "", 80).toLowerCase();
  const entries = [];

  if (kind === "all" || kind === "access") {
    const where = [];
    const binds = [];
    if (q) {
      where.push(`lower(username || ' ' || display_name || ' ' || role || ' ' || event || ' ' ||
        page || ' ' || path || ' ' || device || ' ' || user_agent || ' ' || client_ip) LIKE ?`);
      binds.push(`%${q}%`);
    }
    const sql = `SELECT id, at, username, display_name, role, event, page, path, device, user_agent, client_ip
      FROM site_access_log ${where.length ? `WHERE ${where.join(" AND ")}` : ""}
      ORDER BY id DESC LIMIT ?`;
    binds.push(limit);
    try {
      const res = await env.DB.prepare(sql).bind(...binds).all();
      for (const row of (res.results || [])) entries.push(mapAccessRow(row));
    } catch (_) { /* migration not applied yet */ }
  }

  if (kind === "all" || kind === "changes") {
    const where = ["NOT (action = 'sync-add' AND detail LIKE '%+0 db, +0 categories, +0 products%')"];
    const binds = [];
    if (q) {
      where.push(`lower(actor || ' ' || actor_role || ' ' || action || ' ' || db_slug || ' ' ||
        target || ' ' || detail || ' ' || device) LIKE ?`);
      binds.push(`%${q}%`);
    }
    const sql = `SELECT id, at, actor, actor_role, device, action, db_slug, target, detail
      FROM activity_log WHERE ${where.join(" AND ")} ORDER BY id DESC LIMIT ?`;
    binds.push(limit);
    try {
      const res = await env.DB.prepare(sql).bind(...binds).all();
      for (const row of (res.results || [])) entries.push(mapChangeRow(row));
    } catch (_) { /* activity_log not present in minimal test doubles */ }
  }

  entries.sort((a, b) => {
    if (a.at !== b.at) return a.at < b.at ? 1 : -1;
    if (a.source !== b.source) return a.source === "access" ? -1 : 1;
    return String(b.id).localeCompare(String(a.id));
  });
  const sliced = entries.slice(0, limit);
  return json({
    entries: sliced,
    kind,
    query: q,
    limit,
    counts: {
      access: sliced.filter((e) => e.source === "access").length,
      changes: sliced.filter((e) => e.source === "changes").length,
      entries: sliced.length,
    },
    generated_at: nowIso(),
  });
}
