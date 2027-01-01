// User accounts, password changes, permissions info, and activity log.
import { logSiteAccess } from "./access_log.js";
import {
  json, apiError, readJson, nowIso, issueSession, getCookie,
  SESSION_COOKIE, SESSION_TTL_SECONDS, sessionCookieHeader,
  timingSafeEqual, getAuth, permissionsFor, parsePermissionOverrides, aisleAccessFor,
} from "./util.js";

const PBKDF2_ITERATIONS = 100000;

function bytesToHex(bytes) {
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function hexToBytes(hex) {
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  return out;
}

export async function hashPassword(password, saltHex, iterations = PBKDF2_ITERATIONS) {
  const key = await crypto.subtle.importKey(
    "raw", new TextEncoder().encode(String(password)), "PBKDF2", false, ["deriveBits"]
  );
  const bits = await crypto.subtle.deriveBits(
    { name: "PBKDF2", salt: hexToBytes(saltHex), iterations, hash: "SHA-256" },
    key, 256
  );
  return bytesToHex(new Uint8Array(bits));
}

export async function verifyPassword(password, user) {
  if (!user) return false;
  if (Number(user.legacy || 0) === 1) return false; // legacy checked against env secret
  if (!user.password_hash || !user.password_salt) return false;
  const iterations = Number(user.password_iterations || PBKDF2_ITERATIONS);
  const candidate = await hashPassword(password, user.password_salt, iterations);
  return timingSafeEqual(candidate, user.password_hash);
}

export function publicUser(row) {
  if (!row) return null;
  return {
    id: Number(row.id || 0),
    username: row.username || "",
    display_name: row.display_name || row.username || "",
    role: row.role || "readonly",
    must_change_password: Number(row.must_change_password || 0) === 1,
    active: Number(row.active ?? 1) === 1,
    legacy: Number(row.legacy || 0) === 1,
    email: row.email || "",
    aisles_restricted: Number(row.aisles_restricted || 0) === 1,
    notify_email: Number(row.notify_email ?? 1) === 1,
    created_at: row.created_at || "",
    last_login_at: row.last_login_at || "",
    permissions: permissionsFor(row.role, parsePermissionOverrides(row.permissions)),
  };
}

export async function loadAisleAccesses(env, userId) {
  const accesses = {};
  if (!env || !env.DB || !userId) return accesses;
  try {
    const res = await env.DB.prepare(
      "SELECT db_slug, access FROM user_aisles WHERE user_id = ?"
    ).bind(userId).all();
    for (const row of (res.results || [])) {
      if (row && row.db_slug) accesses[String(row.db_slug)] = String(row.access || "read");
    }
  } catch (_) { /* migration not applied / test double */ }
  return accesses;
}

export async function loadSessionAisles(env, auth) {
  const out = { restricted: false, aisles: [] };
  if (!auth) return out;
  out.restricted = Boolean(auth.aisles_restricted);
  if (!env || !env.DB) return out;
  try {
    const res = await env.DB.prepare(
      `SELECT slug, label FROM inventory_databases
        WHERE deleted = 0 ORDER BY label COLLATE NOCASE, slug`
    ).all();
    for (const row of (res.results || [])) {
      const slug = String(row.slug || "");
      if (!slug) continue;
      const access = aisleAccessFor(auth, slug);
      if (access === "none") continue;
      out.aisles.push({ slug, label: row.label || slug, access });
    }
  } catch (_) { /* no inventory tables yet */ }
  return out;
}

function authFromUserRow(row, env) {
  const role = ["admin", "manager", "staff", "readonly"].includes(row.role) ? row.role : "readonly";
  return {
    id: row.id, username: row.username, display_name: row.display_name || row.username,
    role, email: row.email || "",
    aisles_restricted: Number(row.aisles_restricted || 0) === 1,
    notify_email: Number(row.notify_email ?? 1) === 1,
    aisle_accesses: {}, must_change_password: Number(row.must_change_password || 0) === 1,
    via: "session", device: "",
    permissions: permissionsFor(role, parsePermissionOverrides(row.permissions)),
  };
}

async function sessionPayload(env, auth) {
  const aisleInfo = await loadSessionAisles(env, auth);
  return {
    username: auth.username,
    display_name: auth.display_name || auth.username,
    role: auth.role,
    email: auth.email || "",
    aisles_restricted: Boolean(auth.aisles_restricted),
    notify_email: auth.notify_email !== false,
    must_change_password: Boolean(auth.must_change_password),
    via_token: auth.via === "token",
    permissions: auth.permissions || permissionsFor(auth.role),
    aisles: aisleInfo.aisles,
  };
}

export async function handleLogin(request, env) {
  if (!env.SESSION_SECRET) {
    return apiError("server_not_configured",
      "Login is not configured yet (SESSION_SECRET secret missing).", 503);
  }
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const username = String(body.username || "").trim();
  const password = typeof body.password === "string" ? body.password : "";
  if (!username || !password) {
    return apiError("invalid_login", "Enter your username and password.", 400);
  }
  if (username.length > 100 || password.length > 500) {
    return apiError("invalid_credentials", "Incorrect username or password.", 401);
  }
  const key = username.toLowerCase();
  const user = await env.DB.prepare(
    "SELECT * FROM users WHERE lower(username) = ? AND active = 1"
  ).bind(key).first();
  let ok = false;
  if (user) {
    if (Number(user.legacy || 0) === 1) {
      ok = !!env.APP_PASSWORD && timingSafeEqual(password, env.APP_PASSWORD);
    } else {
      ok = await verifyPassword(password, user);
    }
  } else {
    // Burn comparable PBKDF2 time for unknown usernames so response timing
    // does not reveal which account names exist.
    await hashPassword(password, "00000000000000000000000000000000");
  }
  if (!ok) {
    return apiError("invalid_credentials", "Incorrect username or password.", 401);
  }
  const now = nowIso();
  await env.DB.prepare("UPDATE users SET last_login_at = ? WHERE id = ?")
    .bind(now, user.id).run();
  const token = await issueSession(env, user);
  const updated = { ...user, last_login_at: now };
  const auth = authFromUserRow(updated, env);
  auth.aisle_accesses = await loadAisleAccesses(env, user.id);
  const aisleInfo = await loadSessionAisles(env, auth);
  await logSiteAccess(env, auth, { event: "login", page: "Sign in", path: "/api/login", request });
  return json({
    ok: true,
    must_change_password: Number(user.must_change_password || 0) === 1,
    user: publicUser(updated),
    permissions: auth.permissions,
    aisles_restricted: Boolean(auth.aisles_restricted),
    aisles: aisleInfo.aisles,
  }, 200, {
    "Set-Cookie": sessionCookieHeader(request, token, SESSION_TTL_SECONDS),
  });
}

export async function handleSession(request, env) {
  const auth = await getAuth(request, env);
  if (!auth) return json({ authenticated: false });
  const payload = await sessionPayload(env, auth);
  return json({
    authenticated: true,
    must_change_password: Boolean(auth.must_change_password),
    user: {
      username: auth.username,
      display_name: auth.display_name || auth.username,
      role: auth.role,
      email: auth.email || "",
      aisles_restricted: Boolean(auth.aisles_restricted),
      notify_email: auth.notify_email !== false,
      must_change_password: Boolean(auth.must_change_password),
      via_token: auth.via === "token",
    },
    permissions: auth.permissions || permissionsFor(auth.role),
    aisles_restricted: payload.aisles_restricted,
    aisles: payload.aisles,
  });
}

export async function handleChangePassword(request, env, auth) {
  if (!auth || auth.via === "token" || !auth.id) {
    return apiError("bad_request", "The machine sync token cannot change a user password.", 400);
  }
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const newPassword = typeof body.new_password === "string" ? body.new_password : "";
  const confirm = typeof body.confirm_password === "string" ? body.confirm_password : newPassword;
  if (newPassword.length < 6) {
    return apiError("weak_password", "Password must be at least 6 characters.", 400);
  }
  if (newPassword.length > 200) {
    return apiError("bad_input", "Password is too long.", 400);
  }
  if (confirm !== newPassword) {
    return apiError("mismatch", "New password and confirmation do not match.", 400);
  }
  const saltBytes = crypto.getRandomValues(new Uint8Array(16));
  const salt = bytesToHex(saltBytes);
  const hash = await hashPassword(newPassword, salt, PBKDF2_ITERATIONS);
  const now = nowIso();
  await env.DB.prepare(
    `UPDATE users SET password_hash = ?, password_salt = ?, password_iterations = ?,
       legacy = 0, must_change_password = 0, updated_at = ? WHERE id = ?`
  ).bind(hash, salt, PBKDF2_ITERATIONS, now, auth.id).run();
  const row = await env.DB.prepare("SELECT * FROM users WHERE id = ?").bind(auth.id).first();
  await logActivity(env, auth, "password-change", { target: auth.username, detail: "changed their password" });
  const token = await issueSession(env, row);
  return json({
    ok: true,
    must_change_password: false,
    user: publicUser(row),
    permissions: permissionsFor(row.role, parsePermissionOverrides(row.permissions)),
  }, 200, {
    "Set-Cookie": sessionCookieHeader(request, token, SESSION_TTL_SECONDS),
  });
}

export async function handleListUsers(env) {
  const res = await env.DB.prepare(
    `SELECT id, username, display_name, role, must_change_password, active, legacy,
            email, aisles_restricted, notify_email, permissions, created_at, updated_at, last_login_at
       FROM users ORDER BY id ASC`
  ).all();
  return json({ users: (res.results || []).map(publicUser) });
}

export async function handleActivityList(env, url, auth = null) {
  const raw = Number.parseInt(url.searchParams.get("limit") || "100", 10);
  const limit = Math.max(1, Math.min(500, Number.isFinite(raw) ? raw : 100));
  const res = await env.DB.prepare(
    `SELECT id, at, actor, actor_role, device, action, db_slug, target, detail
       FROM activity_log ORDER BY id DESC LIMIT ?`
  ).bind(limit).all();
  const rows = [];
  for (const entry of (res.results || [])) {
    if (auth && auth.role !== "admin" && auth.via !== "token") {
      const slug = String(entry.db_slug || "");
      if (slug && aisleAccessFor(auth, slug) === "none") continue;
    }
    rows.push(entry);
    if (rows.length >= limit) break;
  }
  return json({ entries: rows });
}

export async function logActivity(env, auth, action, opts = {}) {
  try {
    const actor = String((auth && (auth.display_name || auth.username)) || "unknown").slice(0, 80);
    const role = String((auth && auth.role) || "").slice(0, 20);
    const device = String(opts.device !== undefined ? opts.device : ((auth && auth.device) || "")).slice(0, 48);
    const at = nowIso();
    const actionVal = String(action || "mutation").slice(0, 80);
    const dbSlugVal = String(opts.db_slug || "").slice(0, 120);
    const targetVal = String(opts.target || "").slice(0, 200);
    const detailVal = String(opts.detail || "").slice(0, 500);
    const res = await env.DB.prepare(
      `INSERT INTO activity_log (at, actor, actor_role, device, action, db_slug, target, detail)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?)`
    ).bind(at, actor, role, device, actionVal, dbSlugVal, targetVal, detailVal).run();
    const activityId = Number(res?.meta?.last_row_id || 0);
    if (activityId) {
      try {
        const { insertActivityLedgerEntry } = await import("./ops_ledger_core.js");
        await insertActivityLedgerEntry(env, {
          id: activityId, at, actor, actor_role: role, device, action: actionVal,
          db_slug: dbSlugVal, target: targetVal, detail: detailVal,
        });
      } catch (_) { /* ledger module/table absent (e.g. POS-free slim snapshot) */ }
    }
  } catch (_) { /* activity log must never break the operation */ }
}

export function actorLabel(auth) {
  if (!auth) return "unknown";
  return String(auth.display_name || auth.username || "unknown");
}
