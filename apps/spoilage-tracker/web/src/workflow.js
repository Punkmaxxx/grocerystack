// Multi-user workflow layer: roles + per-aisle permissions, assignable tasks,
// @mention notes, and the shared activity/conflict inbox (web + desktop API).
import {
  json, apiError, readJson, nowIso, aisleAccessFor, canAccessAisle,
  canManageTasksForAisle, permissionsFor, parsePermissionOverrides,
  permissionCatalogForClient, PERMISSION_KEYS,
} from "./util.js";
import { logActivity, actorLabel, hashPassword, loadAisleAccesses } from "./users.js";

const ROLES = ["admin", "manager", "staff", "readonly"];
const ACCESS_LEVELS = ["read", "write", "manage"];
const TASK_TYPES = ["counts", "markdowns", "planogram_reset", "receiving", "custom"];
const TASK_STATUSES = ["open", "in_progress", "blocked", "done"];
const TASK_PRIORITIES = ["low", "normal", "high", "urgent"];
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

const clean = (v, max = 500) => String(v === null || v === undefined ? "" : v).replace(/\s+/g, " ").trim().slice(0, max);
const cleanMultiline = (v, max = 2000) => String(v === null || v === undefined ? "" : v).replace(/\r\n?/g, "\n").trim().slice(0, max);
const boolInt = (v) => (v === true || v === 1 || v === "1" || v === "true" || v === "yes" ? 1 : 0);

function parseTask(row) {
  if (!row) return null;
  return {
    id: Number(row.id || 0),
    title: row.title || "",
    description: row.description || "",
    task_type: row.task_type || "custom",
    status: row.status || "open",
    priority: row.priority || "normal",
    assignee_user_id: Number(row.assignee_user_id || 0),
    assignee_username: row.assignee_username || "",
    assignee_name: row.assignee_name || "",
    db_slug: row.db_slug || "",
    upc: row.upc || "",
    due_date: row.due_date || "",
    created_by_id: Number(row.created_by_id || 0),
    created_by: row.created_by || "",
    created_by_name: row.created_by_name || "",
    claimed_at: row.claimed_at || "",
    claimed_by: row.claimed_by || "",
    completed_at: row.completed_at || "",
    completed_by: row.completed_by || "",
    created_at: row.created_at || "",
    updated_at: row.updated_at || "",
    source_system: row.source_system || "",
    source_ref: row.source_ref || "",
    source_key: row.source_key || "",
    finding_kind: row.finding_kind || "",
    last_seen_at: row.last_seen_at || "",
    rev: Number(row.rev || 0),
    deleted: Number(row.deleted || 0),
  };
}

function parseNote(row) {
  let mentions = [];
  try { mentions = JSON.parse(row.mentions_json || "[]"); } catch (_) { mentions = []; }
  return {
    id: Number(row.id || 0),
    task_id: Number(row.task_id || 0),
    db_slug: row.db_slug || "",
    upc: row.upc || "",
    body: row.body || "",
    mentions: Array.isArray(mentions) ? mentions : [],
    author_id: Number(row.author_id || 0),
    author_username: row.author_username || "",
    author_name: row.author_name || "",
    created_at: row.created_at || "",
    updated_at: row.updated_at || "",
  };
}

function parseNotification(row) {
  return {
    id: Number(row.id || 0),
    kind: row.kind || "activity",
    title: row.title || "",
    body: row.body || "",
    task_id: Number(row.task_id || 0),
    note_id: Number(row.note_id || 0),
    db_slug: row.db_slug || "",
    upc: row.upc || "",
    actor_name: row.actor_name || "",
    created_at: row.created_at || "",
    read_at: row.read_at || "",
    emailed_at: row.emailed_at || "",
  };
}

function pill(access) {
  return ACCESS_LEVELS.includes(access) ? access : "read";
}

/** Resolve a named user row for workflow actions (session user or token actor). */
export async function resolveWorkflowUser(env, auth) {
  if (!env || !env.DB || !auth) return null;
  try {
    if (Number(auth.id || 0) > 0) {
      const row = await env.DB.prepare(
        `SELECT id, username, display_name, role, email, aisles_restricted, notify_email, active
           FROM users WHERE id = ?`
      ).bind(Number(auth.id)).first();
      if (row && Number(row.active ?? 1) === 1) return row;
    }
    if (auth.via === "token" && auth.username) {
      const row = await env.DB.prepare(
        `SELECT id, username, display_name, role, email, aisles_restricted, notify_email, active
           FROM users WHERE (lower(username) = lower(?) OR lower(display_name) = lower(?)) AND active = 1`
      ).bind(auth.username, auth.username).first();
      if (row) return row;
      // Machine/desktop sync token without a matching user row: allow the
      // service actor to create/read workflow items (e.g. short-date tasks).
      return {
        id: 0, username: String(auth.username).trim(),
        display_name: String(auth.display_name || auth.username).trim(),
        role: "admin", email: "", aisles_restricted: 0, notify_email: 0, active: 1,
      };
    }
  } catch (_) { /* migration/test double */ }
  return null;
}

const SHORT_DATE_TASK_TITLE = "Contact vendor for credit, investigate short-dated products";

export async function createShortDateTask(env, auth, info = {}) {
  if (!env || !env.DB) return null;
  try {
    const me = await resolveWorkflowUser(env, auth) || {
      id: 0, username: clean(auth?.username || "system", 80),
      display_name: clean(auth?.display_name || auth?.username || "System", 120),
    };
    const adminRes = await env.DB.prepare(
      `SELECT id, username, display_name, email, notify_email
         FROM users WHERE role = 'admin' AND active = 1 ORDER BY id`
    ).all();
    const admins = adminRes.results || [];
    const primary = admins[0] || null;
    const now = nowIso();
    const dbSlug = clean(info.db_slug, 120);
    const aisleLabel = clean(info.aisle_label || info.source_db || dbSlug, 120);
    const title = clean(SHORT_DATE_TASK_TITLE, 200);
    const quantity = Number(info.quantity || 0);
    const splitBits = [];
    if (Number(info.shelf || 0) > 0) splitBits.push(`shelf ${Number(info.shelf)}`);
    if (Number(info.backstock || 0) > 0) splitBits.push(`backstock ${Number(info.backstock)}`);
    const lines = [
      `Short-dated delivery checked in: ${clean(info.title || info.upc || "product", 240)}`
        + (info.upc ? ` (UPC ${clean(info.upc, 80)})` : ""),
      `Aisle: ${aisleLabel || "unknown"}${dbSlug ? ` (${dbSlug})` : ""}`,
      `Expires ${clean(info.expiration_date || "", 20)} · ${quantity} unit(s)`
        + (splitBits.length ? ` (${splitBits.join(" · ")})` : ""),
    ];
    if (info.note) lines.push(`Note: ${cleanMultiline(info.note, 500)}`);
    if (admins.length) {
      lines.push(`Admin users included: ${admins.map((a) => `@${a.username}`).join(" ")}`);
    } else {
      lines.push("Admin users included: no active admin accounts found");
    }
    const description = cleanMultiline(lines.join("\n"), 4000);
    const res = await env.DB.prepare(
      `INSERT INTO workflow_tasks
         (title, description, task_type, status, priority, assignee_user_id, assignee_username,
          assignee_name, db_slug, upc, due_date, created_by_id, created_by, created_by_name,
          created_at, updated_at, rev)
       VALUES (?, ?, 'receiving', 'open', 'urgent', ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, 1)`
    ).bind(
      title, description, primary ? Number(primary.id) : 0,
      primary ? String(primary.username || "") : "",
      primary ? String(primary.display_name || primary.username || "") : "",
      dbSlug, clean(info.upc, 80), Number(me.id || 0), me.username || "",
      me.display_name || me.username || "", now, now,
    ).run();
    const taskId = Number(res.meta?.last_row_id || 0);
    if (!taskId) return null;
    for (const admin of admins) {
      await notifyUser(env, {
        userId: Number(admin.id), kind: "task_assigned",
        title: `Urgent short-dated task: ${title}`,
        body: description, taskId, dbSlug, upc: clean(info.upc, 80),
        actorName: me.display_name || me.username || "System",
        dedupeKey: `short-date-task:${taskId}:${admin.id}`, sendEmail: true,
      });
    }
    await logActivity(env, auth, "task-create", {
      db_slug: dbSlug, target: String(taskId),
      detail: `created urgent short-dated task "${title}"` +
        (primary ? ` for admins (${admins.map((a) => a.username).join(", ")})` : ""),
    });
    return await getTask(env, taskId);
  } catch (_) {
    return null;
  }
}

function senderFromEnv(env) {
  const raw = String(env.DAILY_EMAIL_FROM || "Spoilage Tracker <spoilage@store.example.invalid>").trim();
  const m = /^(.*)<([^>]+)>$/.exec(raw);
  if (m) return { name: m[1].trim() || m[2].trim(), email: m[2].trim() };
  return { name: "", email: raw };
}

async function sendWorkflowEmail(env, to, subject, text) {
  if (!env || !env.BREVO_API_KEY || !to) return { ok: false, skipped: true };
  const base = String(env.BREVO_API_BASE || "https://api.brevo.com").trim().replace(/\/+$/, "");
  const sender = senderFromEnv(env);
  try {
    const resp = await fetch(`${base}/v3/smtp/email`, {
      method: "POST",
      headers: {
        "api-key": String(env.BREVO_API_KEY || ""),
        "content-type": "application/json",
        "accept": "application/json",
        "user-agent": "spoilage-tracker-workflow/1.0",
      },
      body: JSON.stringify({
        sender,
        to: [{ email: to }],
        subject,
        textContent: text,
        htmlContent: `<div style="font-family:-apple-system,Segoe UI,Arial,sans-serif;line-height:1.45;color:#1d1d1f"><pre style="white-space:pre-wrap;font-family:inherit">${String(text || "").replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]))}</pre></div>`,
      }),
    });
    return { ok: resp.ok };
  } catch (_) {
    return { ok: false };
  }
}

export async function notifyUser(env, { userId = 0, username = "", emailTarget = null, kind, title, body = "", taskId = 0, noteId = 0, dbSlug = "", upc = "", actorName = "", dedupeKey = "", sendEmail = false }) {
  try {
    let user = null;
    if (userId) user = emailTarget || await resolveUserById(env, userId);
    if (!user && username) user = await resolveUserByUsername(env, username);
    if (!user && !userId && !username) return null;
    const uid = Number(user ? user.id : userId || 0);
    const uname = String(user ? user.username : username || "");
    if (dedupeKey) {
      const existing = await env.DB.prepare(
        "SELECT id FROM workflow_notifications WHERE user_id = ? AND dedupe_key = ? LIMIT 1"
      ).bind(uid, dedupeKey).first();
      if (existing) return null;
    }
    const now = nowIso();
    const res = await env.DB.prepare(
      `INSERT INTO workflow_notifications
         (user_id, username, kind, title, body, task_id, note_id, db_slug, upc, actor_name, created_at, dedupe_key)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
    ).bind(uid, uname, kind, clean(title, 200), cleanMultiline(body, 4000),
      Number(taskId || 0), Number(noteId || 0), clean(dbSlug, 120), clean(upc, 120),
      clean(actorName, 80), now, clean(dedupeKey, 180)).run();
    if (sendEmail && user && Number(user.notify_email ?? 1) === 1 && user.email && EMAIL_RE.test(String(user.email))) {
      const sent = await sendWorkflowEmail(env, String(user.email), `[Store workflow] ${clean(title, 120)}`,
        `${title}\n\n${body}\n\nOpen the workflow inbox in the store apps to view details.`);
      if (sent.ok) {
        await env.DB.prepare(
          "UPDATE workflow_notifications SET emailed_at = ? WHERE id = ?"
        ).bind(nowIso(), Number(res.meta?.last_row_id || 0)).run();
      }
    }
    return res;
  } catch (_) { return null; }
}

async function resolveUserById(env, id) {
  if (!env || !env.DB || !id) return null;
  return env.DB.prepare(
    `SELECT id, username, display_name, role, active, must_change_password, legacy,
            email, aisles_restricted, notify_email, permissions, created_at, updated_at, last_login_at
       FROM users WHERE id = ?`
  ).bind(Number(id)).first();
}

async function resolveUserByUsername(env, username) {
  if (!env || !env.DB || !username) return null;
  return env.DB.prepare(
    "SELECT id, username, display_name, role, email, notify_email, active FROM users WHERE lower(username) = lower(?) AND active = 1"
  ).bind(String(username).trim()).first();
}

async function resolveUserByMention(env, token) {
  if (!env || !env.DB || !token) return null;
  return env.DB.prepare(
    `SELECT id, username, display_name, role, email, notify_email, active
       FROM users WHERE active = 1 AND (lower(username) = lower(?) OR lower(display_name) = lower(?))`
  ).bind(String(token).trim(), String(token).trim()).first();
}

function parseMentionTokens(text) {
  const out = [];
  const s = String(text || "");
  const re = /(?:^|[^A-Za-z0-9_.-])@"([^"\n]{1,80})"|(?:^|[^A-Za-z0-9_.-])@([A-Za-z0-9_.-]{1,64})/g;
  let m;
  while ((m = re.exec(s)) !== null) {
    const token = (m[1] || m[2] || "").trim();
    if (token) out.push(token);
  }
  return [...new Set(out)];
}

async function resolveMentions(env, text) {
  const tokens = parseMentionTokens(text);
  const users = [];
  const seen = new Set();
  for (const token of tokens) {
    try {
      const user = await resolveUserByMention(env, token);
      if (user && !seen.has(Number(user.id))) {
        seen.add(Number(user.id));
        users.push(user);
      }
    } catch (_) { /* ignore */ }
  }
  return users;
}

// ---------------------------------------------------------------------------
// Task access / validation helpers
// ---------------------------------------------------------------------------
function isAdminOrManager(auth) {
  return !auth || auth.via === "token" || auth.role === "admin" || auth.role === "manager";
}

function canViewTask(auth, task) {
  if (!auth || auth.via === "token" || auth.role === "admin") return true;
  if (task.db_slug) {
    const need = auth.role === "manager" ? "read" : "read";
    if (!canAccessAisle(auth, task.db_slug, need)) return false;
    if (auth.role === "manager") return aisleAccessFor(auth, task.db_slug) !== "none";
    return true;
  }
  if (auth.role === "manager") return true;
  const uid = Number(auth.id || 0);
  const uname = String(auth.username || "").toLowerCase();
  const assigned = (Number(task.assignee_user_id || 0) > 0 && Number(task.assignee_user_id) === uid)
    || (task.assignee_username && String(task.assignee_username).toLowerCase() === uname);
  return assigned || (Number(task.created_by_id || 0) > 0 && Number(task.created_by_id) === uid);
}

function canEditTaskFields(auth, task, nextDbSlug = undefined) {
  if (!auth || auth.via === "token" || auth.role === "admin") return true;
  if (auth.role !== "manager") return false;
  if (task && task.db_slug && aisleAccessFor(auth, task.db_slug) === "none") return false;
  if (nextDbSlug !== undefined && nextDbSlug && aisleAccessFor(auth, nextDbSlug) === "none") return false;
  return true;
}

function canUpdateTaskStatus(auth, task) {
  if (!auth || auth.via === "token" || auth.role === "admin") return true;
  if (auth.role === "manager") return !task.db_slug || aisleAccessFor(auth, task.db_slug) !== "none";
  if (auth.role === "staff") {
    const uid = Number(auth.id || 0);
    const uname = String(auth.username || "").toLowerCase();
    return (Number(task.assignee_user_id || 0) > 0 && Number(task.assignee_user_id) === uid)
      || (task.assignee_username && String(task.assignee_username).toLowerCase() === uname);
  }
  return false;
}

function taskAssignableTo(auth, dbSlug) {
  if (!auth || auth.via === "token" || auth.role === "admin") return true;
  if (auth.role !== "manager") return false;
  if (!dbSlug) return true;
  return aisleAccessFor(auth, dbSlug) !== "none";
}

async function validateAisleSlug(env, slug) {
  if (!slug) return "";
  const row = await env.DB.prepare(
    "SELECT slug FROM inventory_databases WHERE slug = ? AND deleted = 0"
  ).bind(slug).first();
  return row ? String(row.slug) : null;
}

function validateTaskFields(body, partial = false) {
  const out = {};
  if (!partial || "title" in body) {
    const title = clean(body.title, 200);
    if (!title) return { error: "Task title is required." };
    out.title = title;
  }
  if ("description" in body) out.description = cleanMultiline(body.description, 4000);
  if ("task_type" in body) {
    const t = clean(body.task_type, 40) || "custom";
    if (!TASK_TYPES.includes(t)) return { error: "Invalid task type." };
    out.task_type = t;
  }
  if ("status" in body) {
    const st = clean(body.status, 30) || "open";
    if (!TASK_STATUSES.includes(st)) return { error: "Invalid task status." };
    out.status = st;
  }
  if ("priority" in body) {
    const p = clean(body.priority, 30) || "normal";
    if (!TASK_PRIORITIES.includes(p)) return { error: "Invalid task priority." };
    out.priority = p;
  }
  if ("due_date" in body) {
    const d = clean(body.due_date, 20);
    if (d && !/^\d{4}-\d{2}-\d{2}$/.test(d)) return { error: "Due date must be YYYY-MM-DD." };
    out.due_date = d;
  }
  if ("upc" in body) out.upc = clean(body.upc, 80);
  return { fields: out };
}

async function resolveAssignee(env, body) {
  if (!("assignee_user_id" in body) && !("assignee_username" in body)) return { changed: false };
  let user = null;
  if (Number(body.assignee_user_id || 0) > 0) {
    user = await resolveUserById(env, Number(body.assignee_user_id));
  } else if (body.assignee_username) {
    user = await resolveUserByUsername(env, String(body.assignee_username).trim());
  }
  if (body.assignee_user_id && Number(body.assignee_user_id) > 0 && (!user || Number(user.active ?? 1) !== 1)) {
    return { error: "Assignee account is not active." };
  }
  if (body.assignee_username && !user && !body.assignee_user_id) {
    return { error: "Assignee not found." };
  }
  return {
    changed: true,
    user,
    id: user ? Number(user.id) : 0,
    username: user ? String(user.username || "") : "",
    name: user ? String(user.display_name || user.username || "") : "",
  };
}

async function getTask(env, id) {
  return parseTask(await env.DB.prepare("SELECT * FROM workflow_tasks WHERE id = ? AND deleted = 0").bind(Number(id)).first());
}

// ---------------------------------------------------------------------------
// User/aisle administration
// ---------------------------------------------------------------------------
async function userWithAisles(env, row) {
  const assignments = [];
  try {
    const res = await env.DB.prepare(
      "SELECT db_slug, access FROM user_aisles WHERE user_id = ? ORDER BY db_slug"
    ).bind(Number(row.id)).all();
    for (const r of (res.results || [])) assignments.push({ db_slug: r.db_slug, access: pill(r.access) });
  } catch (_) { /* ignore */ }
  return { ...row, id: Number(row.id || 0), email: row.email || "", aisles_restricted: Number(row.aisles_restricted || 0) === 1,
    notify_email: Number(row.notify_email ?? 1) === 1, aisles: assignments };
}

function publicWorkflowUser(row) {
  return {
    id: Number(row.id || 0), username: row.username || "", display_name: row.display_name || row.username || "",
    role: row.role || "readonly", active: Number(row.active ?? 1) === 1,
    must_change_password: Number(row.must_change_password || 0) === 1,
    legacy: Number(row.legacy || 0) === 1, email: row.email || "",
    aisles_restricted: Number(row.aisles_restricted || 0) === 1,
    notify_email: Number(row.notify_email ?? 1) === 1,
    aisles: row.aisles || [],
    permissions: permissionsFor(row.role, parsePermissionOverrides(row.permissions)),
    permission_overrides: parsePermissionOverrides(row.permissions),
    created_at: row.created_at || "", updated_at: row.updated_at || "", last_login_at: row.last_login_at || "",
  };
}

async function validateAisleAssignments(env, list) {
  if (!Array.isArray(list)) return { error: "aisles must be an array." };
  const out = [];
  const seen = new Set();
  for (const item of list) {
    if (!item || typeof item !== "object") continue;
    const slug = clean(item.db_slug || item.slug, 120);
    const access = clean(item.access, 20) || "read";
    if (!slug || !ACCESS_LEVELS.includes(access)) return { error: "Each aisle assignment needs a valid database slug and access level (read/write/manage)." };
    if (seen.has(slug)) continue;
    seen.add(slug);
    const valid = await validateAisleSlug(env, slug);
    if (valid === null) return { error: `Unknown inventory database: ${slug}` };
    out.push({ db_slug: slug, access });
  }
  return { aisles: out };
}

function cleanPermissionOverrides(raw, strict = true) {
  const out = {};
  if (raw === undefined || raw === null) return { value: out, provided: false };
  if (typeof raw !== "object" || Array.isArray(raw)) {
    return { error: "permissions must be an object of boolean permission toggles." };
  }
  for (const [key, val] of Object.entries(raw)) {
    if (!PERMISSION_KEYS.includes(key)) continue;
    if (typeof val !== "boolean") {
      if (strict) return { error: `Permission '${key}' must be true or false.` };
      continue;
    }
    out[key] = val;
  }
  return { value: out, provided: true };
}

export async function handleWorkflowUsers(request, env, auth, url = null) {
  if (!auth || !auth.permissions.canManageUsers) {
    return apiError("forbidden", "Admin permission is required to manage users and aisle permissions.", 403);
  }
  const method = String(request.method || "GET").toUpperCase();
  if (method === "GET") {
    const res = await env.DB.prepare(
      `SELECT id, username, display_name, role, active, must_change_password, legacy,
              email, aisles_restricted, notify_email, permissions, created_at, updated_at, last_login_at
         FROM users ORDER BY id ASC`
    ).all();
    const users = [];
    for (const row of (res.results || [])) users.push(publicWorkflowUser(await userWithAisles(env, row)));
    const dbs = await env.DB.prepare(
      "SELECT slug, label FROM inventory_databases WHERE deleted = 0 ORDER BY label COLLATE NOCASE, slug"
    ).all();
    return json({
      users,
      databases: (dbs.results || []).map((d) => ({ slug: d.slug, label: d.label || d.slug })),
      roles: ROLES, access_levels: ACCESS_LEVELS,
      ...permissionCatalogForClient(),
    });
  }
  if (method === "POST") {
    const body = await readJson(request);
    if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
    const username = clean(body.username, 100).toLowerCase();
    if (!/^[a-z0-9_.-]{2,100}$/.test(username)) return apiError("bad_input", "Username must be 2-100 letters, digits, dot, dash or underscore.", 400);
    const existing = await env.DB.prepare("SELECT id FROM users WHERE lower(username) = ?").bind(username).first();
    if (existing) return apiError("conflict", "That username already exists.", 409);
    const displayName = clean(body.display_name, 80) || username;
    const role = clean(body.role, 20) || "staff";
    if (!ROLES.includes(role)) return apiError("bad_input", "Invalid role.", 400);
    const email = clean(body.email, 200);
    if (email && !EMAIL_RE.test(email)) return apiError("bad_input", "Enter a valid email address or leave blank.", 400);
    const password = typeof body.password === "string" ? body.password : "";
    if (password.length < 6 || password.length > 200) return apiError("bad_input", "Password must be 6-200 characters.", 400);
    const aislesCheck = body.aisles !== undefined ? await validateAisleAssignments(env, body.aisles) : { aisles: [] };
    if (aislesCheck.error) return apiError("bad_input", aislesCheck.error, 400);
    const permCheck = cleanPermissionOverrides(body.permissions);
    if (permCheck.error) return apiError("bad_input", permCheck.error, 400);
    const permissionsJson = permCheck.provided ? JSON.stringify(permCheck.value) : "";
    const saltBytes = crypto.getRandomValues(new Uint8Array(16));
    const salt = [...saltBytes].map((b) => b.toString(16).padStart(2, "0")).join("");
    const hash = await hashPassword(password, salt, 100000);
    const now = nowIso();
    const res = await env.DB.prepare(
      `INSERT INTO users (username, display_name, role, legacy, must_change_password, active, password_hash, password_salt, password_iterations, email, aisles_restricted, notify_email, permissions, created_at, updated_at)
       VALUES (?, ?, ?, 0, ?, 1, ?, ?, 100000, ?, ?, ?, ?, ?, ?)`
    ).bind(username, displayName, role, boolInt(body.must_change_password ?? 1),
      hash, salt, email, boolInt(body.aisles_restricted), boolInt(body.notify_email ?? 1),
      permissionsJson, now, now).run();
    const uid = Number(res.meta?.last_row_id || 0);
    if (uid && aislesCheck.aisles.length) {
      const stmts = aislesCheck.aisles.map((a) => env.DB.prepare(
        "INSERT OR REPLACE INTO user_aisles (user_id, db_slug, access, created_at, updated_at) VALUES (?, ?, ?, ?, ?)"
      ).bind(uid, a.db_slug, a.access, now, now));
      await env.DB.batch(stmts);
    }
    const row = await resolveUserById(env, uid);
    await logActivity(env, auth, "user-create", { target: username, detail: `created ${role} account ${displayName}` });
    return json({ ok: true, user: publicWorkflowUser(await userWithAisles(env, row)) }, 201);
  }
  const idMatch = /^\/api\/workflow\/users\/(\d+)$/.exec(url ? url.pathname : "");
  if (idMatch) {
    const uid = Number(idMatch[1]);
    if (method !== "PATCH") return apiError("method_not_allowed", "Method not allowed.", 405);
    const target = await resolveUserById(env, uid);
    if (!target) return apiError("not_found", "User not found.", 404);
    const body = await readJson(request);
    if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
    const updates = {};
    if ("display_name" in body) {
      const dn = clean(body.display_name, 80);
      if (!dn) return apiError("bad_input", "Display name cannot be empty.", 400);
      updates.display_name = dn;
    }
    if ("role" in body) {
      const role = clean(body.role, 20);
      if (!ROLES.includes(role)) return apiError("bad_input", "Invalid role.", 400);
      updates.role = role;
    }
    if ("active" in body) {
      const active = boolInt(body.active);
      updates.active = active;
    }
    if ("email" in body) {
      const email = clean(body.email, 200);
      if (email && !EMAIL_RE.test(email)) return apiError("bad_input", "Enter a valid email address or leave blank.", 400);
      updates.email = email;
    }
    if ("notify_email" in body) updates.notify_email = boolInt(body.notify_email);
    if ("aisles_restricted" in body) updates.aisles_restricted = boolInt(body.aisles_restricted);
    if ("must_change_password" in body) updates.must_change_password = boolInt(body.must_change_password);
    let permCheck = null;
    if ("permissions" in body) {
      permCheck = cleanPermissionOverrides(body.permissions);
      if (permCheck.error) return apiError("bad_input", permCheck.error, 400);
      updates.permissions = permCheck.provided ? JSON.stringify(permCheck.value) : "";
    }
    let assignments = null;
    if ("aisles" in body) {
      const checked = await validateAisleAssignments(env, body.aisles);
      if (checked.error) return apiError("bad_input", checked.error, 400);
      assignments = checked.aisles;
    }
    // Never leave the system without an active admin.
    const nextRole = updates.role ?? target.role;
    const nextActive = updates.active !== undefined ? Number(updates.active) : Number(target.active ?? 1);
    if (target.role === "admin" && Number(target.active ?? 1) === 1 && (nextRole !== "admin" || nextActive !== 1)) {
      const row = await env.DB.prepare(
        "SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND active = 1 AND id <> ?"
      ).bind(uid).first();
      if (Number(row?.n || 0) === 0) {
        return apiError("bad_input", "At least one active admin account is required.", 400);
      }
    }
    const nextPermissionsJson = "permissions" in updates ? updates.permissions
      : (Object.prototype.hasOwnProperty.call(target, "permissions") ? target.permissions : "");
    const nextCanManage = Number(nextActive) === 1
      && permissionsFor(nextRole, parsePermissionOverrides(nextPermissionsJson)).canManageUsers;
    if (!nextCanManage) {
      const allUsers = await env.DB.prepare(
        "SELECT id, role, active, permissions FROM users WHERE active = 1 AND id <> ?"
      ).bind(uid).all();
      const others = (allUsers.results || []).filter((u) => permissionsFor(
        u.role, parsePermissionOverrides(u.permissions)).canManageUsers);
      if (!others.length) {
        return apiError("bad_input",
          "At least one active user must keep the 'Manage users & permissions' permission.", 400);
      }
    }
    const now = nowIso();
    let row = null;
    if (Object.keys(updates).length) {
      const sets = Object.keys(updates).map((k) => `${k} = ?`).join(", ");
      await env.DB.prepare(`UPDATE users SET ${sets}, updated_at = ? WHERE id = ?`)
        .bind(...Object.values(updates), now, uid).run();
    } else {
      await env.DB.prepare("UPDATE users SET updated_at = ? WHERE id = ?").bind(now, uid).run();
    }
    if (assignments !== null) {
      const stmts = [env.DB.prepare("DELETE FROM user_aisles WHERE user_id = ?").bind(uid)];
      for (const a of assignments) {
        stmts.push(env.DB.prepare(
          "INSERT INTO user_aisles (user_id, db_slug, access, created_at, updated_at) VALUES (?, ?, ?, ?, ?)"
        ).bind(uid, a.db_slug, a.access, now, now));
      }
      await env.DB.batch(stmts);
    }
    row = await resolveUserById(env, uid);
    const detail = Object.keys(updates).length ? `updated ${Object.keys(updates).join(", ")}` : "updated aisle assignments";
    await logActivity(env, auth, "user-update", { target: target.username, detail });
    return json({ ok: true, user: publicWorkflowUser(await userWithAisles(env, row)) });
  }
  return apiError("not_found", "Workflow user route not found.", 404);
}

export async function handleWorkflowDirectory(env) {
  const res = await env.DB.prepare(
    "SELECT id, username, display_name, role FROM users WHERE active = 1 ORDER BY lower(display_name), lower(username)"
  ).all();
  return json({ users: (res.results || []).map((u) => ({
    id: Number(u.id || 0), username: u.username || "",
    display_name: u.display_name || u.username || "", role: u.role || "staff",
  })) });
}

// ---------------------------------------------------------------------------
// Tasks
// ---------------------------------------------------------------------------
export async function handleWorkflowTasks(request, env, auth, url) {
  const method = String(request.method || "GET").toUpperCase();
  if (method === "GET" && !/^\/api\/workflow\/tasks\/\d+$/.test(url.pathname)) {
    const status = clean(url.searchParams.get("status") || "", 30);
    const type = clean(url.searchParams.get("task_type") || "", 40);
    const assignee = clean(url.searchParams.get("assignee") || "", 100).toLowerCase();
    const dbFilter = clean(url.searchParams.get("db_slug") || "", 120);
    const includeDone = url.searchParams.get("include_done") === "1" || url.searchParams.get("include_done") === "true";
    const limit = Math.max(1, Math.min(500, Number.parseInt(url.searchParams.get("limit") || "300", 10) || 300));
    const rows = await env.DB.prepare(
      "SELECT * FROM workflow_tasks WHERE deleted = 0 ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'in_progress' THEN 1 WHEN 'blocked' THEN 2 ELSE 3 END, CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, CASE due_date WHEN '' THEN '9999-99-99' ELSE due_date END, id DESC LIMIT 1000"
    ).all();
    const tasks = [];
    for (const raw of (rows.results || [])) {
      const t = parseTask(raw);
      if (!t || t.deleted) continue;
      if (!canViewTask(auth, t)) continue;
      if (status && t.status !== status) continue;
      if (!status && !includeDone && t.status === "done") continue;
      if (type && t.task_type !== type) continue;
      if (dbFilter && t.db_slug !== dbFilter) continue;
      if (assignee) {
        const match = (t.assignee_username || "").toLowerCase() === assignee || (t.assignee_name || "").toLowerCase() === assignee;
        if (!match) continue;
      }
      tasks.push(t);
      if (tasks.length >= limit) break;
    }
    return json({ tasks, task_types: TASK_TYPES, statuses: TASK_STATUSES, priorities: TASK_PRIORITIES });
  }
  if (method === "POST") {
    const me = await resolveWorkflowUser(env, auth);
    if (!me) return apiError("forbidden", "Workflow actions require a named user account (sign in on desktop).", 403);
    const body = await readJson(request);
    if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
    const checked = validateTaskFields(body, false);
    if (checked.error) return apiError("bad_input", checked.error, 400);
    const fields = checked.fields;
    const dbSlugRaw = clean(body.db_slug, 120);
    const dbSlug = dbSlugRaw ? await validateAisleSlug(env, dbSlugRaw) : "";
    if (dbSlugRaw && dbSlug === null) return apiError("bad_input", "Unknown inventory database.", 400);
    if (!taskAssignableTo(auth, dbSlug)) {
      return apiError("forbidden", "You can only create tasks for aisles you can access (manager/admin).", 403);
    }
    const assignee = await resolveAssignee(env, body);
    if (assignee.error) return apiError("bad_input", assignee.error, 400);
    const now = nowIso();
    const res = await env.DB.prepare(
      `INSERT INTO workflow_tasks
         (title, description, task_type, status, priority, assignee_user_id, assignee_username,
          assignee_name, db_slug, upc, due_date, created_by_id, created_by, created_by_name,
          created_at, updated_at, rev)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)`
    ).bind(
      fields.title, fields.description || "", fields.task_type || "custom", fields.status || "open",
      fields.priority || "normal", assignee.changed ? assignee.id : 0,
      assignee.changed ? assignee.username : "", assignee.changed ? assignee.name : "",
      dbSlug, fields.upc || "", fields.due_date || "", Number(me.id), me.username, me.display_name || me.username,
      now, now,
    ).run();
    const taskId = Number(res.meta?.last_row_id || 0);
    const task = await getTask(env, taskId);
    if (task && task.assignee_user_id && task.assignee_user_id !== Number(me.id)) {
      await notifyUser(env, {
        userId: task.assignee_user_id, kind: "task_assigned",
        title: `Task assigned: ${task.title}`,
        body: `${me.display_name || me.username} assigned you a ${task.task_type} task` +
          (task.db_slug ? ` for aisle ${task.db_slug}` : "") +
          (task.due_date ? ` (due ${task.due_date})` : "") + (task.description ? `\n\n${task.description}` : ""),
        taskId: task.id, dbSlug: task.db_slug, upc: task.upc, actorName: me.display_name || me.username,
        sendEmail: true, dedupeKey: `task-assigned:${task.id}:${now}`,
      });
    }
    if (task) {
      const mentioned = await resolveMentions(env, `${task.title}\n${task.description}`);
      for (const user of mentioned) {
        if (Number(user.id) === Number(task.assignee_user_id || 0)) continue;
        await notifyUser(env, {
          userId: Number(user.id), kind: "mention",
          title: `Mentioned in task: ${task.title}`,
          body: `${me.display_name || me.username} mentioned you in a ${task.task_type} task` +
            (task.db_slug ? ` for aisle ${task.db_slug}` : "") +
            (task.description ? `\n\n${task.description}` : ""),
          taskId: task.id, dbSlug: task.db_slug, upc: task.upc,
          actorName: me.display_name || me.username, sendEmail: true,
          dedupeKey: `task-mention:${task.id}:${user.id}`,
        });
      }
    }
    await logActivity(env, auth, "task-create", {
      db_slug: task?.db_slug || "", target: String(taskId),
      detail: `created ${task?.task_type || "custom"} task "${task?.title || fields.title}"` +
        (task?.assignee_name ? ` assigned to ${task.assignee_name}` : ""),
    });
    return json({ ok: true, task }, 201);
  }
  const idMatch = /^\/api\/workflow\/tasks\/(\d+)$/.exec(url.pathname);
  if (!idMatch) return apiError("not_found", "Workflow task route not found.", 404);
  const taskId = Number(idMatch[1]);
  const existing = await getTask(env, taskId);
  if (!existing) return apiError("not_found", "Task not found.", 404);
  if (!canViewTask(auth, existing)) return apiError("forbidden", "You cannot access tasks for this aisle.", 403);
  if (method === "GET") return json({ task: existing });
  if (method === "DELETE") {
    if (!canEditTaskFields(auth, existing)) return apiError("forbidden", "Manager or admin permission is required to delete tasks.", 403);
    if (!isAdminOrManager(auth)) return apiError("forbidden", "Manager or admin permission is required.", 403);
    const now = nowIso();
    await env.DB.prepare("UPDATE workflow_tasks SET deleted = 1, updated_at = ?, rev = rev + 1 WHERE id = ?").bind(now, taskId).run();
    await env.DB.prepare("UPDATE workflow_notifications SET read_at = ? WHERE task_id = ? AND read_at = ''").bind(now, taskId).run();
    await logActivity(env, auth, "task-delete", { db_slug: existing.db_slug, target: String(taskId), detail: `deleted task "${existing.title}"` });
    return json({ ok: true, id: taskId });
  }
  if (method !== "PATCH") return apiError("method_not_allowed", "Method not allowed.", 405);
  const me = await resolveWorkflowUser(env, auth);
  if (!me) return apiError("forbidden", "Workflow actions require a named user account.", 403);
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const actorName = me.display_name || me.username;
  // Claim / unclaim actions (staff can claim an unassigned open task / release their own)
  if (body.action === "claim" || body.action === "unclaim") {
    if (body.action === "claim") {
      if (existing.status === "done") return apiError("bad_input", "Completed tasks cannot be claimed; reopen it first.", 400);
      if (existing.assignee_user_id && existing.assignee_user_id !== Number(me.id)) {
        return apiError("conflict", `Task is already assigned to ${existing.assignee_name || existing.assignee_username}.`, 409);
      }
      if (!canViewTask(auth, existing)) return apiError("forbidden", "You cannot claim tasks for this aisle.", 403);
      const now = nowIso();
      const res = await env.DB.prepare(
        `UPDATE workflow_tasks SET assignee_user_id = ?, assignee_username = ?, assignee_name = ?,
           status = CASE WHEN status = 'open' THEN 'in_progress' ELSE status END,
           claimed_at = ?, claimed_by = ?, updated_at = ?, rev = rev + 1
         WHERE id = ? AND rev = ? AND deleted = 0`
      ).bind(Number(me.id), me.username, actorName, now, actorName, now, taskId, existing.rev).run();
      if (Number(res.meta?.changes || 0) === 0) return apiError("conflict", "Task changed on another device — reload and try again.", 409);
      const task = await getTask(env, taskId);
      if (task && task.created_by_id && task.created_by_id !== Number(me.id)) {
        await notifyUser(env, {
          userId: task.created_by_id, kind: "task_updated", title: `Task claimed: ${task.title}`,
          body: `${actorName} claimed this task.`, taskId, dbSlug: task.db_slug, upc: task.upc,
          actorName, sendEmail: true, dedupeKey: `task-claim:${taskId}:${task.rev}`,
        });
      }
      await logActivity(env, auth, "task-claim", { db_slug: existing.db_slug, target: String(taskId), detail: `claimed task "${existing.title}"` });
      return json({ ok: true, task });
    }
    // unclaim
    const isAssignedToMe = (existing.assignee_user_id && existing.assignee_user_id === Number(me.id)) ||
      (existing.assignee_username && existing.assignee_username.toLowerCase() === me.username.toLowerCase());
    if (!isAssignedToMe && auth.role !== "admin" && auth.role !== "manager") {
      return apiError("forbidden", "Only the assignee (or a manager/admin) can unclaim this task.", 403);
    }
    if (existing.status === "done") return apiError("bad_input", "Reopen the completed task before unclaiming.", 400);
    const now = nowIso();
    const res = await env.DB.prepare(
      `UPDATE workflow_tasks SET assignee_user_id = 0, assignee_username = '', assignee_name = '',
         status = 'open', claimed_at = '', claimed_by = '', updated_at = ?, rev = rev + 1
       WHERE id = ? AND rev = ? AND deleted = 0`
    ).bind(now, taskId, existing.rev).run();
    if (Number(res.meta?.changes || 0) === 0) return apiError("conflict", "Task changed on another device — reload and try again.", 409);
    const task = await getTask(env, taskId);
    if (existing.created_by_id && existing.created_by_id !== Number(me.id)) {
      await notifyUser(env, {
        userId: existing.created_by_id, kind: "task_updated", title: `Task unclaimed: ${existing.title}`,
        body: `${actorName} unclaimed this task.`, taskId, dbSlug: existing.db_slug, upc: existing.upc,
        actorName, sendEmail: true, dedupeKey: `task-unclaim:${taskId}:${task.rev}`,
      });
    }
    await logActivity(env, auth, "task-unclaim", { db_slug: existing.db_slug, target: String(taskId), detail: `unclaimed task "${existing.title}"` });
    return json({ ok: true, task });
  }
  const checked = validateTaskFields(body, true);
  if (checked.error) return apiError("bad_input", checked.error, 400);
  const updates = { ...checked.fields };
  const wantsFieldEdit = ["title", "description", "task_type", "priority", "due_date", "upc", "db_slug", "assignee_user_id", "assignee_username"]
    .some((k) => k in body);
  if (wantsFieldEdit && !canEditTaskFields(auth, existing, clean(body.db_slug, 120))) {
    return apiError("forbidden", "Manager or admin permission is required to edit these task fields.", 403);
  }
  if ("status" in updates || "description" in updates) {
    if (!canUpdateTaskStatus(auth, existing) && !canEditTaskFields(auth, existing)) {
      return apiError("forbidden", "Only the assignee, manager, or admin can update this task.", 403);
    }
  }
  if (!auth || (auth.role === "readonly" && auth.via !== "token")) {
    return apiError("forbidden", "Read-only accounts cannot update tasks.", 403);
  }
  if ("db_slug" in body) {
    const rawSlug = clean(body.db_slug, 120);
    const slug = rawSlug ? await validateAisleSlug(env, rawSlug) : "";
    if (rawSlug && slug === null) return apiError("bad_input", "Unknown inventory database.", 400);
    if (!taskAssignableTo(auth, slug)) return apiError("forbidden", "You can only move tasks to aisles you can access.", 403);
    updates.db_slug = slug;
  }
  let nextAssignee = null;
  if ("assignee_user_id" in body || "assignee_username" in body) {
    const assignee = await resolveAssignee(env, body);
    if (assignee.error) return apiError("bad_input", assignee.error, 400);
    nextAssignee = assignee;
    updates.assignee_user_id = assignee.id;
    updates.assignee_username = assignee.username;
    updates.assignee_name = assignee.name;
  }
  const hasBaseRev = body.base_rev !== undefined && body.base_rev !== null && body.base_rev !== "";
  if (hasBaseRev && Number(body.base_rev) !== existing.rev) {
    return json({
      error: "conflict", message: "Task changed on another device — reload and try again.",
      task: existing, conflict: { expected_rev: Number(body.base_rev), current_rev: existing.rev },
    }, 409);
  }
  const finalStatus = updates.status ?? existing.status;
  const now = nowIso();
  if (finalStatus === "done" && existing.status !== "done") {
    updates.completed_at = now;
    updates.completed_by = actorName;
  } else if (finalStatus !== "done" && existing.status === "done") {
    updates.completed_at = "";
    updates.completed_by = "";
  }
  updates.updated_at = now;
  const sets = Object.keys(updates).map((k) => `${k} = ?`).join(", ");
  const res = await env.DB.prepare(
    `UPDATE workflow_tasks SET ${sets}, rev = rev + 1 WHERE id = ? AND rev = ? AND deleted = 0`
  ).bind(...Object.values(updates), taskId, existing.rev).run();
  if (Number(res.meta?.changes || 0) === 0) {
    const latest = await getTask(env, taskId);
    if (!latest) return apiError("not_found", "Task not found.", 404);
    return json({
      error: "conflict", message: "Task changed on another device — reload and try again.",
      task: latest, conflict: { expected_rev: existing.rev, current_rev: latest.rev },
    }, 409);
  }
  const task = await getTask(env, taskId);
  const changes = Object.keys(updates).filter((k) => !["updated_at", "completed_at", "completed_by"].includes(k));
  const summaryBits = [];
  if (updates.status) summaryBits.push(`status → ${updates.status}`);
  if (updates.priority) summaryBits.push(`priority → ${updates.priority}`);
  if (updates.due_date !== undefined) summaryBits.push(updates.due_date ? `due ${updates.due_date}` : "due date cleared");
  if (updates.assignee_user_id !== undefined) summaryBits.push(nextAssignee && nextAssignee.id ? `assigned to ${nextAssignee.name}` : "unassigned");
  if (updates.title) summaryBits.push(`title " ${updates.title} "`);
  if (updates.description !== undefined && !updates.status && !summaryBits.length) summaryBits.push("description updated");
  const detail = summaryBits.join(", ").replace(/"/g, "") || "updated task";
  const notifyIds = new Set();
  if (task) {
    if (task.assignee_user_id && Number(task.assignee_user_id) !== Number(me.id)) notifyIds.add(Number(task.assignee_user_id));
    else if (existing.assignee_user_id && Number(existing.assignee_user_id) !== Number(me.id)) notifyIds.add(Number(existing.assignee_user_id));
    if (task.created_by_id && Number(task.created_by_id) !== Number(me.id)) notifyIds.add(Number(task.created_by_id));
    if (updates.assignee_user_id !== undefined && nextAssignee && nextAssignee.id && Number(nextAssignee.id) !== Number(me.id)) notifyIds.add(Number(nextAssignee.id));
  }
  for (const uid of notifyIds) {
    await notifyUser(env, {
      userId: uid, kind: updates.assignee_user_id !== undefined && nextAssignee && uid === Number(nextAssignee.id) ? "task_assigned" : "task_updated",
      title: `${updates.assignee_user_id !== undefined && nextAssignee && uid === Number(nextAssignee.id) ? "Task assigned" : "Task updated"}: ${task?.title || existing.title}`,
      body: `${actorName}: ${detail}`,
      taskId, dbSlug: task?.db_slug || "", upc: task?.upc || "", actorName,
      sendEmail: true, dedupeKey: `task-update:${taskId}:${task?.rev || existing.rev + 1}:${uid}`,
    });
  }
  if (finalStatus === "done" && existing.status !== "done") {
    // Finishing a task clears its actionable Inbox notifications (including any update notice just queued).
    await env.DB.prepare("UPDATE workflow_notifications SET read_at = ? WHERE task_id = ? AND read_at = ''").bind(now, taskId).run();
  }
  await logActivity(env, auth, "task-update", { db_slug: task?.db_slug || existing.db_slug, target: String(taskId), detail });
  return json({ ok: true, task });
}

// ---------------------------------------------------------------------------
// Notes + @mentions
// ---------------------------------------------------------------------------
async function verifyNoteTarget(env, auth, body, forWrite = true) {
  const taskId = Number(body.task_id || 0);
  const dbSlug = clean(body.db_slug, 120);
  if (taskId) {
    const task = await getTask(env, taskId);
    if (!task) return { error: apiError("not_found", "Task not found.", 404) };
    if (!canViewTask(auth, task)) return { error: apiError("forbidden", "You cannot access notes for this task.", 403) };
    if (forWrite && auth.role === "readonly") return { error: apiError("forbidden", "Read-only accounts cannot add notes.", 403) };
    return { task, taskId, dbSlug: task.db_slug || dbSlug, upc: task.upc || clean(body.upc, 80) };
  }
  if (!dbSlug) return { error: apiError("bad_input", "Provide task_id or db_slug for a note.", 400) };
  const valid = await validateAisleSlug(env, dbSlug);
  if (valid === null) return { error: apiError("bad_input", "Unknown inventory database.", 400) };
  if (forWrite) {
    if (!canAccessAisle(auth, dbSlug, "write")) return { error: apiError("forbidden", "You need write access to add notes for this aisle.", 403) };
  } else if (!canAccessAisle(auth, dbSlug, "read")) {
    return { error: apiError("forbidden", "You cannot access notes for this aisle.", 403) };
  }
  return { task: null, taskId: 0, dbSlug, upc: clean(body.upc, 80) };
}

export async function handleWorkflowNotes(request, env, auth, url) {
  const method = String(request.method || "GET").toUpperCase();
  if (method === "GET") {
    const taskId = Number(url.searchParams.get("task_id") || 0);
    const dbSlug = clean(url.searchParams.get("db_slug") || "", 120);
    const upc = clean(url.searchParams.get("upc") || "", 80);
    const limit = Math.max(1, Math.min(200, Number.parseInt(url.searchParams.get("limit") || "100", 10) || 100));
    if (!taskId && !dbSlug) return apiError("bad_input", "Provide task_id or db_slug.", 400);
    if (taskId) {
      const task = await getTask(env, taskId);
      if (!task) return apiError("not_found", "Task not found.", 404);
      if (!canViewTask(auth, task)) return apiError("forbidden", "You cannot access notes for this task.", 403);
    } else if (!canAccessAisle(auth, dbSlug, "read")) {
      return apiError("forbidden", "You cannot access notes for this aisle.", 403);
    }
    let res;
    if (taskId) {
      res = await env.DB.prepare(
        "SELECT * FROM workflow_notes WHERE task_id = ? AND deleted = 0 ORDER BY id ASC LIMIT ?"
      ).bind(taskId, limit).all();
    } else if (upc) {
      res = await env.DB.prepare(
        "SELECT * FROM workflow_notes WHERE task_id = 0 AND db_slug = ? AND upc = ? AND deleted = 0 ORDER BY id ASC LIMIT ?"
      ).bind(dbSlug, upc, limit).all();
    } else {
      res = await env.DB.prepare(
        "SELECT * FROM workflow_notes WHERE task_id = 0 AND db_slug = ? AND deleted = 0 ORDER BY id ASC LIMIT ?"
      ).bind(dbSlug, limit).all();
    }
    return json({ notes: (res.results || []).map(parseNote) });
  }
  if (method === "POST") {
    const me = await resolveWorkflowUser(env, auth);
    if (!me) return apiError("forbidden", "Notes require a named user account.", 403);
    const body = await readJson(request);
    if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
    const bodyText = cleanMultiline(body.body, 4000);
    if (!bodyText) return apiError("bad_input", "Write a note first.", 400);
    const target = await verifyNoteTarget(env, auth, body, true);
    if (target.error) return target.error;
    let task = target.task;
    if (task && task.id) {
      task = await getTask(env, taskIdSafe(task.id)) || task;
    }
    const mentionUsers = await resolveMentions(env, bodyText);
    const mentionStamp = mentionUsers.map((u) => ({ id: Number(u.id), username: u.username, display_name: u.display_name || u.username }));
    const now = nowIso();
    const res = await env.DB.prepare(
      `INSERT INTO workflow_notes (task_id, db_slug, upc, body, mentions_json, author_id, author_username, author_name, created_at, updated_at)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
    ).bind(
      Number(target.taskId || 0), target.dbSlug || "", target.upc || "", bodyText,
      JSON.stringify(mentionStamp), Number(me.id), me.username, me.display_name || me.username, now, now,
    ).run();
    const noteId = Number(res.meta?.last_row_id || 0);
    const actorName = me.display_name || me.username;
    const mentionedIds = new Set(mentionUsers.map((u) => Number(u.id)));
    for (const mentioned of mentionUsers) {
      if (Number(mentioned.id) === Number(me.id)) continue;
      await notifyUser(env, {
        userId: mentioned.id, kind: "mention", title: `You were mentioned by ${actorName}`,
        body: bodyText, taskId: target.taskId || 0, noteId, dbSlug: target.dbSlug || "",
        upc: target.upc || "", actorName, sendEmail: true,
        dedupeKey: `mention:${noteId}:${mentioned.id}`,
      });
    }
    if (target.taskId) {
      const taskRow = await getTask(env, target.taskId);
      const notifyIds = new Set();
      if (taskRow) {
        if (taskRow.assignee_user_id && !mentionedIds.has(Number(taskRow.assignee_user_id)) && Number(taskRow.assignee_user_id) !== Number(me.id)) notifyIds.add(Number(taskRow.assignee_user_id));
        if (taskRow.created_by_id && !mentionedIds.has(Number(taskRow.created_by_id)) && Number(taskRow.created_by_id) !== Number(me.id)) notifyIds.add(Number(taskRow.created_by_id));
      }
      for (const uid of notifyIds) {
        await notifyUser(env, {
          userId: uid, kind: "task_comment", title: `New note on task: ${taskRow?.title || target.taskId}`,
          body: `${actorName}: ${bodyText}`, taskId: target.taskId, noteId, dbSlug: target.dbSlug || "",
          upc: target.upc || "", actorName, sendEmail: true,
          dedupeKey: `note:${noteId}:${uid}`,
        });
      }
    }
    await logActivity(env, auth, "note-add", {
      db_slug: target.dbSlug || "", target: target.taskId ? `task:${target.taskId}` : (target.upc || "note"),
      detail: `added note${mentionStamp.length ? ` mentioning ${mentionStamp.map((u) => "@" + u.username).join(", ")}` : ""}`,
    });
    const note = parseNote(await env.DB.prepare("SELECT * FROM workflow_notes WHERE id = ?").bind(noteId).first());
    return json({ ok: true, note, mentions: mentionStamp }, 201);
  }
  const delMatch = /^\/api\/workflow\/notes\/(\d+)$/.exec(url.pathname);
  if (delMatch && method === "DELETE") {
    const noteId = Number(delMatch[1]);
    const row = await env.DB.prepare("SELECT * FROM workflow_notes WHERE id = ? AND deleted = 0").bind(noteId).first();
    if (!row) return apiError("not_found", "Note not found.", 404);
    if (Number(row.author_id || 0) !== Number(auth.id || 0) && auth.role !== "admin" && auth.role !== "manager") {
      return apiError("forbidden", "Only the author, manager, or admin can delete this note.", 403);
    }
    await env.DB.prepare("UPDATE workflow_notes SET deleted = 1, updated_at = ? WHERE id = ?").bind(nowIso(), noteId).run();
    await logActivity(env, auth, "note-delete", { db_slug: row.db_slug || "", target: `note:${noteId}`, detail: "deleted note" });
    return json({ ok: true, id: noteId });
  }
  return apiError("not_found", "Workflow note route not found.", 404);
}

function taskIdSafe(id) { return Number(id) || 0; }

// ---------------------------------------------------------------------------
// Inbox + conflict notifications
// ---------------------------------------------------------------------------
export async function handleWorkflowInbox(request, env, auth, url) {
  const me = await resolveWorkflowUser(env, auth);
  return await _inboxImpl(request, env, auth, url, me);
}

async function _inboxImpl(request, env, auth, url, me) {
  const method = String(request.method || "GET").toUpperCase();
  if (!me) return apiError("forbidden", "Workflow inbox requires a named user account (sign in on desktop).", 403);
  if (method === "GET") {
    const limit = Math.max(1, Math.min(200, Number.parseInt(url.searchParams.get("limit") || "100", 10) || 100));
    const unreadOnly = ["1", "true"].includes(String(url.searchParams.get("unread_only") || ""));
    // Finished/deleted task notifications are cleared from the Inbox: hide rows linked to
    // tasks that are done or soft-deleted, and exclude them from the unread badge.
    const liveTask = "(n.task_id = 0 OR EXISTS (SELECT 1 FROM workflow_tasks wt WHERE wt.id = n.task_id AND wt.deleted = 0 AND wt.status != 'done'))";
    const notifRes = await env.DB.prepare(
      `SELECT n.* FROM workflow_notifications n WHERE n.user_id = ? AND ${liveTask}
         ${unreadOnly ? "AND n.read_at = ''" : ""} ORDER BY n.id DESC LIMIT ?`
    ).bind(Number(me.id), limit).all();
    const unreadRow = await env.DB.prepare(
      `SELECT COUNT(*) AS n FROM workflow_notifications n WHERE n.user_id = ? AND n.read_at = '' AND ${liveTask}`
    ).bind(Number(me.id)).first();
    const actRes = await env.DB.prepare(
      `SELECT id, at, actor, actor_role, device, action, db_slug, target, detail
         FROM activity_log ORDER BY id DESC LIMIT ?`
    ).bind(Math.min(500, limit * 2)).all();
    const activity = [];
    for (const entry of (actRes.results || [])) {
      const slug = String(entry.db_slug || "");
      if (auth && auth.role !== "admin" && auth.via !== "token" && slug && aisleAccessFor(auth, slug) === "none") continue;
      activity.push(entry);
      if (activity.length >= limit) break;
    }
    return json({
      notifications: (notifRes.results || []).map(parseNotification),
      unread_count: Number(unreadRow?.n || 0),
      activity,
      user: { id: Number(me.id), username: me.username, display_name: me.display_name || me.username, role: me.role, notify_email: Number(me.notify_email ?? 1) === 1 },
    });
  }
  if (method === "POST") {
    const body = await readJson(request);
    if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
    const now = nowIso();
    if (body.all === true) {
      await env.DB.prepare(
        "UPDATE workflow_notifications SET read_at = ? WHERE user_id = ? AND read_at = ''"
      ).bind(now, Number(me.id)).run();
    } else if (Array.isArray(body.ids)) {
      const ids = [...new Set(body.ids.map((x) => Number(x)).filter((x) => Number.isInteger(x) && x > 0))].slice(0, 200);
      if (ids.length) {
        const stmts = ids.map((id) => env.DB.prepare(
          "UPDATE workflow_notifications SET read_at = ? WHERE id = ? AND user_id = ? AND read_at = ''"
        ).bind(now, id, Number(me.id)));
        await env.DB.batch(stmts);
      }
    } else {
      return apiError("bad_input", "Provide ids or all:true.", 400);
    }
    const liveTask = "(n.task_id = 0 OR EXISTS (SELECT 1 FROM workflow_tasks wt WHERE wt.id = n.task_id AND wt.deleted = 0 AND wt.status != 'done'))";
    const unreadRow = await env.DB.prepare(
      `SELECT COUNT(*) AS n FROM workflow_notifications n WHERE n.user_id = ? AND n.read_at = '' AND ${liveTask}`
    ).bind(Number(me.id)).first();
    return json({ ok: true, unread_count: Number(unreadRow?.n || 0) });
  }
  return apiError("method_not_allowed", "Method not allowed.", 405);
}

/** Called by mutation handlers when an optimistic-edit conflict is returned. */
export async function notifyEditConflict(env, { auth = null, other = "", dbSlug = "", upc = "", message = "" }) {
  try {
    const actor = await resolveWorkflowUser(env, auth);
    const actorName = actor ? (actor.display_name || actor.username) : actorLabel(auth);
    const body = cleanMultiline(message || `Edit conflict on ${upc} — another editor changed this item.`, 1000);
    const bucket = Math.floor(Date.now() / 60000);
    if (actor && Number(actor.id) > 0) {
      await notifyUser(env, {
        userId: actor.id, kind: "conflict", title: `Edit conflict: ${upc || "product"}`,
        body, dbSlug, upc, actorName, sendEmail: true,
        dedupeKey: `conflict:${dbSlug}:${upc}:${actor.id}:${bucket}`,
      });
    }
    const otherName = clean(other, 80);
    if (otherName && otherName.toLowerCase() !== actorName.toLowerCase()) {
      const otherUser = await resolveUserByUsername(env, otherName) || await resolveUserByMention(env, otherName);
      if (otherUser) {
        await notifyUser(env, {
          userId: otherUser.id, kind: "conflict", title: `Conflict with ${actorName}: ${upc || "product"}`,
          body, dbSlug, upc, actorName, sendEmail: true,
          dedupeKey: `conflict:${dbSlug}:${upc}:${otherUser.id}:${bucket}`,
        });
      }
    }
  } catch (_) { /* notification failures must not break the edit */ }
}
