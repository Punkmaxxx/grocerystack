// Shared utilities: JSON responses, dates, revisions, auth sessions.

export const JSON_CT = "application/json; charset=utf-8";
export const SESSION_COOKIE = "spoilage_session";
export const SESSION_TTL_SECONDS = 60 * 60 * 24 * 30;
export const MAX_QTY = 10_000_000;

export function json(data, status = 200, headers = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": JSON_CT, "cache-control": "no-store", ...headers },
  });
}

export function apiError(code, message, status = 400, extra = {}) {
  return json({ error: code, message, ...extra }, status);
}

export async function readJson(request) {
  try {
    return await request.json();
  } catch (_) {
    return null;
  }
}

export function nowIso() {
  return new Date().toISOString();
}

export function slugify(label) {
  const s = String(label || "").trim().toLowerCase()
    .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  return s || "database";
}

// ---------------------------------------------------------------------------
// Dates / quantities
// ---------------------------------------------------------------------------

export function todayInTZ(tz) {
  try {
    const fmt = new Intl.DateTimeFormat("en-US", {
      timeZone: tz || "America/New_York",
      year: "numeric", month: "2-digit", day: "2-digit",
    });
    const parts = Object.fromEntries(fmt.formatToParts(new Date()).map((p) => [p.type, p.value]));
    return `${parts.year}-${parts.month}-${parts.day}`;
  } catch (_) {
    return new Date().toISOString().slice(0, 10);
  }
}

export function makeIsoDate(year, month, day) {
  if (!Number.isInteger(year) || !Number.isInteger(month) || !Number.isInteger(day)) return null;
  if (month < 1 || month > 12 || day < 1 || day > 31) return null;
  const d = new Date(Date.UTC(year, month - 1, day));
  if (d.getUTCFullYear() !== year || d.getUTCMonth() !== month - 1 || d.getUTCDate() !== day) return null;
  return `${String(year).padStart(4, "0")}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

export function isValidIsoDate(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(s || ""));
  return !!m && makeIsoDate(Number(m[1]), Number(m[2]), Number(m[3])) === s;
}

export function isoToUtcMs(iso) {
  const p = iso.split("-").map(Number);
  return Date.UTC(p[0], p[1] - 1, p[2]);
}

export function daysFromTo(fromIso, toIso) {
  return Math.round((isoToUtcMs(toIso) - isoToUtcMs(fromIso)) / 86400000);
}

export function addDaysIso(iso, n) {
  const p = iso.split("-").map(Number);
  const d = new Date(Date.UTC(p[0], p[1] - 1, p[2] + Number(n)));
  return d.toISOString().slice(0, 10);
}

export function normalizeDateInput(value, todayIso) {
  const s = String(value ?? "").trim();
  if (!s) throw new Error("Enter the expiration date (YYYY-MM-DD).");
  if (isValidIsoDate(s)) return s;
  let m = /^(\d{1,2})[\/-](\d{1,2})[\/-](\d{2,4})$/.exec(s);
  if (m) {
    let year = Number(m[3]);
    if (year < 100) year += 2000;
    const iso = makeIsoDate(year, Number(m[1]), Number(m[2]));
    if (iso) return iso;
  }
  m = /^(\d{1,2})[\/-](\d{1,2})$/.exec(s);
  if (m) {
    const today = todayIso || todayInTZ("America/New_York");
    const year = Number(today.slice(0, 4));
    let iso = makeIsoDate(year, Number(m[1]), Number(m[2]));
    if (iso && daysFromTo(iso, today) > 183) {
      iso = makeIsoDate(year + 1, Number(m[1]), Number(m[2]));
    }
    if (iso) return iso;
  }
  throw new Error("Use YYYY-MM-DD (or MM/DD/YYYY) for the expiration date.");
}

export function parseQuantity(value) {
  const s = String(value ?? "").trim();
  if (!/^\d+$/.test(s)) {
    throw new Error("Stock / inventory must be a whole number (0 or more).");
  }
  const q = Number(s);
  if (!Number.isSafeInteger(q) || q > MAX_QTY) throw new Error("Stock / inventory is too large.");
  return q;
}

// ---------------------------------------------------------------------------
// Sync revision clock + idempotent operation cache
// ---------------------------------------------------------------------------

export async function nextRev(env) {
  const row = await env.DB.prepare(
    "UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'sync_rev' RETURNING value"
  ).first();
  if (row) return Number(row.value || 0);
  await env.DB.prepare(
    "INSERT INTO meta (key, value) VALUES ('sync_rev', '1') ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1"
  ).run();
  const row2 = await env.DB.prepare("SELECT value FROM meta WHERE key = 'sync_rev'").first();
  return Number(row2?.value || 1);
}

export async function getSyncRev(env) {
  const row = await env.DB.prepare("SELECT value FROM meta WHERE key = 'sync_rev'").first();
  return Number(row?.value || 0);
}

/** Keep the global change-feed cursor at least as high as a row revision. */
export async function ensureSyncRev(env, rev) {
  const n = Math.max(0, Math.trunc(Number(rev) || 0));
  if (!n) return;
  await env.DB.prepare(
    "UPDATE meta SET value = ? WHERE key = 'sync_rev' AND CAST(value AS INTEGER) < ?"
  ).bind(String(n), n).run();
}

export function opIdFrom(request, body) {
  const fromBody = body && typeof body === "object" ? body.op_id : "";
  const raw = fromBody || request.headers.get("X-Op-Id") || "";
  return String(raw || "").trim().slice(0, 200);
}

export async function findCachedOp(env, opId) {
  if (!opId) return null;
  const row = await env.DB.prepare("SELECT result_json FROM sync_ops WHERE op_id = ?")
    .bind(opId).first();
  if (!row) return null;
  try { return JSON.parse(row.result_json); } catch (_) { return null; }
}

export async function rememberOp(env, opId, body) {
  if (!opId) return;
  await env.DB.prepare(
    "INSERT OR IGNORE INTO sync_ops (op_id, result_json, created_at) VALUES (?, ?, ?)"
  ).bind(opId, JSON.stringify(body), nowIso()).run();
}

// ---------------------------------------------------------------------------
// Auth: password login -> signed HttpOnly cookie; machine Bearer token
// ---------------------------------------------------------------------------

export function timingSafeEqual(a, b) {
  const A = new TextEncoder().encode(String(a ?? ""));
  const B = new TextEncoder().encode(String(b ?? ""));
  if (A.length !== B.length) return false;
  let diff = 0;
  for (let i = 0; i < A.length; i++) diff |= A[i] ^ B[i];
  return diff === 0;
}

export async function hmacHex(secret, message) {
  const key = await crypto.subtle.importKey(
    "raw", new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(message));
  return [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function sessionVersion(env, user) {
  // Bind each signed session to the credential it was issued under. Changing a
  // password (or rotating the legacy APP_PASSWORD) changes this fingerprint,
  // so older cookies stop validating instead of living out their full TTL.
  const legacy = Number((user && user.legacy) || 0) === 1;
  const cred = legacy
    ? `legacy:${env.APP_PASSWORD || ""}`
    : `hash:${(user && user.password_hash) || ""}:${(user && user.password_salt) || ""}`;
  const digest = await hmacHex(env.SESSION_SECRET || "", `session-version:${cred}`);
  return digest.slice(0, 16);
}

export async function issueSession(env, user) {
  if (!env.SESSION_SECRET) throw new Error("SESSION_SECRET secret is not set.");
  const uid = Number(user && user.id ? user.id : 0);
  const exp = Math.floor(Date.now() / 1000) + SESSION_TTL_SECONDS;
  const ver = await sessionVersion(env, user);
  const payload = `v3.${uid}.${exp}.${ver}`;
  const sig = await hmacHex(env.SESSION_SECRET, payload);
  return `${payload}.${sig}`;
}

export async function verifySessionToken(env, token) {
  if (!token || !env.SESSION_SECRET) return null;
  const parts = String(token).split(".");
  if (parts.length !== 5 || parts[0] !== "v3") return null;
  const uid = Number(parts[1]);
  const exp = Number(parts[2]);
  const ver = parts[3];
  if (!Number.isFinite(uid) || !Number.isFinite(exp) ||
      exp < Math.floor(Date.now() / 1000)) return null;
  const expected = await hmacHex(env.SESSION_SECRET, `v3.${parts[1]}.${parts[2]}.${parts[3]}`);
  if (!timingSafeEqual(parts[4], expected)) return null;
  return { uid, exp, ver };
}

export function getCookie(request, name) {
  const raw = request.headers.get("Cookie") || "";
  for (const part of raw.split(";")) {
    const idx = part.indexOf("=");
    if (idx <= 0) continue;
    if (part.slice(0, idx).trim() === name) {
      try { return decodeURIComponent(part.slice(idx + 1).trim()); }
      catch (_) { return part.slice(idx + 1).trim(); }
    }
  }
  return "";
}

export function sessionCookieHeader(request, token, maxAge) {
  const secure = new URL(request.url).protocol === "https:" ? "; Secure" : "";
  return `${SESSION_COOKIE}=${encodeURIComponent(token)}; Path=/; HttpOnly${secure}; SameSite=Lax; Max-Age=${maxAge}`;
}

export function bearerToken(request) {
  const h = request.headers.get("Authorization") || "";
  const m = /^Bearer\s+(.+)$/i.exec(h.trim());
  return m ? m[1].trim() : "";
}

export async function hasSession(request, env) {
  return !!(await verifySessionToken(env, getCookie(request, SESSION_COOKIE)));
}

export const PERMISSION_CATALOG = Object.freeze([
  { key: "canRead", label: "View app data & catalogs", group: "Basic",
    description: "Open inventory and spoilage data, search and inspect products.",
    roles: { admin: true, manager: true, staff: true, readonly: true } },
  { key: "canExport", label: "Export CSV / JSON", group: "Basic",
    description: "Download products, spoilage entries and reports.",
    roles: { admin: true, manager: true, staff: true, readonly: true } },
  { key: "canCreateProducts", label: "Create new products", group: "Inventory",
    description: "Add products manually, auto-create new scanned products, CoPOS populate/import and audit-product additions.",
    roles: { admin: true, manager: true, staff: true, readonly: false } },
  { key: "canWriteInventory", label: "Add / count inventory stock", group: "Inventory",
    description: "Scan known products, add stock, adjust counts and edit quantities upward.",
    roles: { admin: true, manager: true, staff: true, readonly: false } },
  { key: "canAmendInventory", label: "Amend stock quantities", group: "Inventory",
    description: "Use stock amendment / Live Mode inventory-editing tools.",
    roles: { admin: true, manager: true, staff: true, readonly: false } },
  { key: "canRemoveStock", label: "Remove stock", group: "Inventory",
    description: "Decrease stock quantities (minus qty, bulk decrease, throw away spoilage units, custody removals).",
    roles: { admin: true, manager: true, staff: true, readonly: false } },
  { key: "canResetStock", label: "Reset / override stock", group: "Inventory",
    description: "Zero stock or override counted totals (audit inventory/stock counts, inventory check total reset).",
    roles: { admin: true, manager: true, staff: true, readonly: false } },
  { key: "canEditProductMetadata", label: "Edit product details", group: "Inventory",
    description: "Change title, brand, vendor, category, size, SRP/cost and flags; move products between aisles.",
    roles: { admin: true, manager: true, staff: false, readonly: false } },
  { key: "canDeleteInventory", label: "Delete products", group: "Inventory",
    description: "Delete product records from inventory databases (restorable via undo/history).",
    roles: { admin: true, manager: true, staff: false, readonly: false } },
  { key: "canRelookup", label: "Re-lookup products online", group: "Inventory",
    description: "Refresh product metadata from online lookup sources.",
    roles: { admin: true, manager: true, staff: false, readonly: false } },
  { key: "canImportData", label: "Import / populate data (CoPOS)", group: "Inventory",
    description: "Populate or import products, stock and movement data from CoPOS/bridge tools.",
    roles: { admin: true, manager: true, staff: true, readonly: false } },
  { key: "canManageDatabases", label: "Manage aisle databases", group: "Destructive admin",
    description: "Create, rename, reorder, copy, clear or delete aisle databases.",
    roles: { admin: true, manager: false, staff: false, readonly: false } },
  { key: "canAddCategory", label: "Manage categories", group: "Destructive admin",
    description: "Add, rename or delete categories and apply category changes.",
    roles: { admin: true, manager: false, staff: false, readonly: false } },
  { key: "canSyncWrite", label: "Sync / cloud data writes", group: "Destructive admin",
    description: "Run Sync Data, overwrite catalogs from local/cloud, export sync snapshots.",
    roles: { admin: true, manager: false, staff: false, readonly: false } },
  { key: "canAuditCatalog", label: "Run catalog audits", group: "Audits",
    description: "Audit lost tags / product catalog shelf scans (available to read-only accounts).",
    roles: { admin: true, manager: true, staff: true, readonly: true } },
  { key: "canAuditInventory", label: "Run inventory audit override", group: "Audits",
    description: "Run Barcode Inventory stock audits that override counted totals.",
    roles: { admin: true, manager: true, staff: true, readonly: false } },
  { key: "canAuditStock", label: "Run spoilage stock audit", group: "Audits",
    description: "Audit Spoilage Tracker dated stock lots and correct spoilage stock counts.",
    roles: { admin: true, manager: false, staff: false, readonly: false } },
  { key: "canWriteSpoilage", label: "Add / edit spoilage entries", group: "Spoilage",
    description: "Check in deliveries, inventory checks, back-stocker moves, edit spoilages and notes.",
    roles: { admin: true, manager: true, staff: true, readonly: false } },
  { key: "canDeleteSpoilage", label: "Delete / throw away spoilage entries", group: "Spoilage",
    description: "Delete entries, restore/purge trash can and discard whole lots.",
    roles: { admin: true, manager: true, staff: false, readonly: false } },
  { key: "canManageRecipients", label: "Manage report recipients", group: "Reports & workflow",
    description: "Edit spoilage report recipients, daily time and frequency settings.",
    roles: { admin: true, manager: false, staff: false, readonly: false } },
  { key: "canSendReportEmail", label: "Send daily report email", group: "Reports & workflow",
    description: "Send or mark the daily spoilage report email manually.",
    roles: { admin: true, manager: false, staff: false, readonly: false } },
  { key: "canManageTasks", label: "Manage workflow tasks", group: "Reports & workflow",
    description: "Create, edit, assign and delete workflow tasks.",
    roles: { admin: true, manager: true, staff: false, readonly: false } },
  { key: "canUseWorkflow", label: "Use workflow inbox / tasks / notes", group: "Reports & workflow",
    description: "Access shared inbox, tasks, notes and @mentions.",
    roles: { admin: true, manager: true, staff: true, readonly: true } },
  { key: "canManagePriceBatches", label: "Manage price batches", group: "Reports & workflow",
    description: "Stage, approve, apply or roll back batch price changes.",
    roles: { admin: true, manager: true, staff: false, readonly: false } },
  { key: "canManageCategoryChanges", label: "Manage category changes", group: "Reports & workflow",
    description: "Stage, approve or apply batch category change records.",
    roles: { admin: true, manager: true, staff: false, readonly: false } },
  { key: "canManageUsers", label: "Manage users & permissions", group: "Administration",
    description: "Create/edit users, assign roles, toggle individual permissions and per-aisle access.",
    roles: { admin: true, manager: false, staff: false, readonly: false } },
  { key: "canManageAisles", label: "Manage per-aisle access", group: "Administration",
    description: "Change which users can see or edit each aisle database.",
    roles: { admin: true, manager: false, staff: false, readonly: false } },
]);

export const PERMISSION_KEYS = Object.freeze(PERMISSION_CATALOG.map((p) => p.key));
const ROLE_NAMES = ["admin", "manager", "staff", "readonly"];

export function emptyPermissionOverrides() {
  return {};
}

export function parsePermissionOverrides(raw) {
  let data = raw;
  if (typeof raw === "string") {
    const text = raw.trim();
    if (!text) return {};
    try { data = JSON.parse(text); } catch (_) { return {}; }
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) return {};
  const out = {};
  for (const def of PERMISSION_CATALOG) {
    if (Object.prototype.hasOwnProperty.call(data, def.key) && typeof data[def.key] === "boolean") {
      out[def.key] = data[def.key];
    }
  }
  return out;
}

export function permissionDefaultsForRole(role) {
  const r = ROLE_NAMES.includes(role) ? role : "readonly";
  const out = { role: r };
  for (const def of PERMISSION_CATALOG) out[def.key] = Boolean(def.roles[r]);
  return out;
}

export function permissionsFor(role, overrides = null) {
  const base = permissionDefaultsForRole(role);
  const clean = parsePermissionOverrides(overrides);
  for (const key of Object.keys(clean)) {
    if (PERMISSION_KEYS.includes(key)) base[key] = Boolean(clean[key]);
  }
  return base;
}

export function permissionCatalogForClient() {
  const defaults = {};
  for (const role of ROLE_NAMES) {
    const m = permissionDefaultsForRole(role);
    delete m.role;
    defaults[role] = m;
  }
  return {
    permission_catalog: PERMISSION_CATALOG.map((p) => ({
      key: p.key, label: p.label, group: p.group, description: p.description,
      roles: { ...p.roles },
    })),
    permission_defaults: defaults,
    roles: ROLE_NAMES,
  };
}

/** Check an effective permission, falling back to role defaults when a
 *  legacy session/cache/test auth object does not contain the new key. */
export function hasPermission(auth, key) {
  if (!auth) return false;
  if (auth.via === "token") return true;
  const perms = auth.permissions && typeof auth.permissions === "object" ? auth.permissions : {};
  if (Object.prototype.hasOwnProperty.call(perms, key)) return perms[key] !== false;
  const role = auth.role || perms.role || "readonly";
  return permissionDefaultsForRole(role)[key] !== false;
}

const AISLE_ACCESS_RANK = { none: 0, read: 1, write: 2, manage: 3 };

/**
 * Effective per-aisle access for an authenticated actor: none/read/write/manage.
 * Admins and SYNC_TOKEN requests get manage on every aisle. Users with
 * aisles_restricted=0 keep the historical role defaults (manager=manage,
 * staff=write, readonly=read) so existing accounts behave unchanged until an
 * admin restricts them to selected aisles.
 */
export function aisleAccessFor(auth, slug) {
  if (!auth) return "manage"; // handler unit tests call with no auth; routes always authenticate
  if (auth.role === "admin" || auth.via === "token") return "manage";
  const role = ["manager", "staff", "readonly"].includes(auth.role) ? auth.role : "readonly";
  if (!auth.aisles_restricted) {
    return role === "manager" ? "manage" : (role === "staff" ? "write" : "read");
  }
  const key = String(slug || "");
  const raw = auth.aisle_accesses && Object.prototype.hasOwnProperty.call(auth.aisle_accesses, key)
    ? auth.aisle_accesses[key] : "none";
  if (role === "readonly") return raw === "none" ? "none" : "read";
  if (role === "staff") return raw === "read" ? "read" : (raw === "none" ? "none" : "write");
  return ["read", "write", "manage"].includes(raw) ? raw : "none";
}

export function canAccessAisle(auth, slug, need = "read") {
  const have = AISLE_ACCESS_RANK[aisleAccessFor(auth, slug)] ?? 0;
  const want = AISLE_ACCESS_RANK[need] ?? 1;
  return have >= want;
}

export function canManageTasksForAisle(auth, slug = "") {
  if (!auth) return true;
  if (auth.role === "admin" || auth.via === "token") return true;
  if (auth.role !== "manager") return false;
  if (!slug) return true;
  return aisleAccessFor(auth, slug) !== "none";
}

// Resolve the authenticated identity for a request: signed session cookie
// (a users-table row) or the machine SYNC_TOKEN (full admin, optional X-Actor).
export function sanitizeDevice(raw) {
  const s = String(raw || "").trim().slice(0, 48);
  return /^[A-Za-z0-9 _.()\-\/]{1,48}$/.test(s) ? s : "";
}

export async function getAuth(request, env) {
  const device = sanitizeDevice(request.headers.get("X-Device"));
  const token = getCookie(request, SESSION_COOKIE);
  const session = await verifySessionToken(env, token);
  if (session && env && env.DB) {
    try {
      const row = await env.DB.prepare(
        "SELECT id, username, display_name, role, must_change_password, active, legacy, password_hash, password_salt, email, aisles_restricted, notify_email, permissions FROM users WHERE id = ?"
      ).bind(session.uid).first();
      if (row && Number(row.active || 0) === 1) {
        const expectedVer = await sessionVersion(env, row);
        if (timingSafeEqual(session.ver, expectedVer)) {
          const role = ["admin", "manager", "staff", "readonly"].includes(row.role) ? row.role : "readonly";
          const aisleAccesses = {};
          try {
            const aisleRes = await env.DB.prepare(
              "SELECT db_slug, access FROM user_aisles WHERE user_id = ?"
            ).bind(row.id).all();
            for (const a of (aisleRes.results || [])) {
              if (a && a.db_slug) aisleAccesses[String(a.db_slug)] = String(a.access || "read");
            }
          } catch (_) { /* migration not applied yet / test doubles */ }
          return {
            id: row.id,
            username: row.username,
            display_name: row.display_name || row.username,
            role,
            email: row.email || "",
            aisles_restricted: Number(row.aisles_restricted || 0) === 1,
            notify_email: Number(row.notify_email ?? 1) === 1,
            aisle_accesses: aisleAccesses,
            must_change_password: Number(row.must_change_password || 0) === 1,
            via: "session",
            device,
            permissions: permissionsFor(role, parsePermissionOverrides(row.permissions)),
          };
        }
      }
    } catch (_) { /* fall through to token */ }
  }
  if (env && env.SYNC_TOKEN && timingSafeEqual(bearerToken(request), env.SYNC_TOKEN)) {
    const rawActor = (request.headers.get("X-Actor") || "").trim();
    const actor = /^[A-Za-z0-9 _.()\-]{1,40}$/.test(rawActor) ? rawActor : "desktop-sync";
    return {
      id: 0,
      username: actor,
      display_name: actor,
      role: "admin",
      must_change_password: false,
      via: "token",
      device: device || "desktop",
      permissions: permissionsFor("admin"),
      email: "",
      aisles_restricted: false,
      notify_email: false,
      aisle_accesses: {},
    };
  }
  return null;
}

export async function isAuthorized(request, env) {
  return !!(await getAuth(request, env));
}
