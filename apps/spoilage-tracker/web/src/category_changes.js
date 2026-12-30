// Category parity audit + category change approval (merge/rename).
// Manager/admin proposes with preview; admin approves (applies across all active
// inventory_products + registry) or rejects.
import { json, apiError, readJson, nowIso, hasPermission } from "./util.js";

const clean = (v, max = 200) => String(v === null || v === undefined ? "" : v).replace(/\s+/g, " ").trim().slice(0, max);
const lower = (s) => clean(s, 200).toLowerCase();
function isAdmin(auth) {
  return !auth || auth.via === "token"
    || (auth.role === "admin" && hasPermission(auth, "canManageCategoryChanges"));
}
function isManager(auth) {
  return isAdmin(auth) || ((auth && auth.role !== "readonly") && hasPermission(auth, "canManageCategoryChanges"));
}
function actorName(auth) { return clean(auth && (auth.display_name || auth.username) || (auth && auth.via === "token" ? "API token" : "Catalog Admin"), 80) || "Catalog Admin"; }
function actorId(auth) { return Number(auth && auth.id || 0) || 0; }
function parseReq(row) {
  if (!row) return null;
  let preview = {}, result = {};
  try { preview = JSON.parse(row.preview_json || "{}") || {}; } catch (_) {}
  try { result = JSON.parse(row.result_json || "{}") || {}; } catch (_) {}
  return { ...row, id: Number(row.id), rev: Number(row.rev || 0), preview, result };
}
async function logActivity(env, auth, action, target, detail) {
  try {
    await env.DB.prepare(
      "INSERT INTO activity_log (at, actor, actor_role, device, action, db_slug, target, detail) VALUES (?, ?, ?, '', ?, '', ?, ?)"
    ).bind(nowIso(), auth ? actorName(auth) : "Catalog approval", auth ? clean(auth.role || "admin", 40) : "system", action, target, detail).run();
  } catch (_) {}
}

export async function categoryAudit(env) {
  const regRows = await env.DB.prepare(
    "SELECT name FROM inventory_categories WHERE deleted = 0 ORDER BY name COLLATE NOCASE"
  ).all();
  const registry = (regRows.results || []).map((r) => r.name);
  const regMap = new Map(registry.map((n) => [n.toLowerCase(), n]));
  const prodRows = await env.DB.prepare(
    `SELECT p.db_slug, p.category, COUNT(*) AS count, COALESCE(d.label, p.db_slug) AS label
       FROM inventory_products p LEFT JOIN inventory_databases d ON d.slug = p.db_slug AND d.deleted = 0
      WHERE p.deleted = 0 AND p.category != ''
      GROUP BY p.db_slug, p.category`
  ).all();
  const byName = new Map();
  for (const row of prodRows.results || []) {
    const name = String(row.category || "");
    const key = name.toLowerCase();
    if (!byName.has(key)) byName.set(key, { name, count: 0, dbs: [] });
    const item = byName.get(key);
    item.count += Number(row.count || 0);
    item.dbs.push({ db_slug: row.db_slug, label: row.label || row.db_slug, count: Number(row.count || 0) });
  }
  const categories = [];
  for (const [key, item] of byName) {
    categories.push({ ...item, in_registry: regMap.has(key), registry_name: regMap.get(key) || "", dbs: item.dbs.sort((a, b) => a.label.localeCompare(b.label)) });
  }
  categories.sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
  const used = new Set(byName.keys());
  const missing_registry = categories.filter((c) => !c.in_registry).map((c) => c.name);
  const unused_registry = registry.filter((n) => !used.has(n.toLowerCase()));
  const near = [];
  const norm = (s) => s.toLowerCase().replace(/[^a-z0-9]/g, "");
  const editDist = (a, b) => {
    if (Math.abs(a.length - b.length) > 2) return 99;
    const dp = Array.from({ length: b.length + 1 }, (_, i) => i);
    for (let i = 1; i <= a.length; i += 1) {
      let prev = dp[0]; dp[0] = i;
      for (let j = 1; j <= b.length; j += 1) {
        const temp = dp[j];
        dp[j] = Math.min(dp[j] + 1, dp[j - 1] + 1, prev + (a[i - 1] === b[j - 1] ? 0 : 1));
        prev = temp;
      }
    }
    return dp[b.length];
  };
  for (let i = 0; i < categories.length; i += 1) {
    for (let j = i + 1; j < categories.length; j += 1) {
      const a = categories[i].name, b = categories[j].name;
      const na = norm(a), nb = norm(b);
      if (na === nb) near.push({ a, b, reason: "Same letters/punctuation" });
      else if (Math.min(na.length, nb.length) >= 5 && editDist(na, nb) <= 1) {
        near.push({ a, b, reason: "Possible spelling variant (1 letter)" });
      }
    }
  }
  const pendingRes = await env.DB.prepare(
    "SELECT COUNT(*) AS n FROM category_change_requests WHERE status = 'pending'"
  ).first();
  return {
    categories, registry, missing_registry, unused_registry, near_variants: near,
    pending_requests: Number(pendingRes?.n || 0),
  };
}

export async function categoryPreview(env, oldRaw, newRaw) {
  const oldNameIn = clean(oldRaw, 80);
  const newNameIn = clean(newRaw, 80);
  if (!oldNameIn || !newNameIn) return { error: "Choose the source category and a target category name." };
  if (newNameIn.length > 80) return { error: "Target category name is too long." };
  if (oldNameIn.toLowerCase() === newNameIn.toLowerCase() && oldNameIn === newNameIn) {
    return { error: "Source and target category are the same." };
  }
  const regRes = await env.DB.prepare(
    "SELECT name, deleted FROM inventory_categories WHERE lower(name) = lower(?) LIMIT 1"
  ).bind(oldNameIn).all();
  const oldReg = (regRes.results || [])[0] || null;
  const newRes = await env.DB.prepare(
    "SELECT name, deleted FROM inventory_categories WHERE lower(name) = lower(?) LIMIT 1"
  ).bind(newNameIn).all();
  const newReg = (newRes.results || [])[0] || null;
  const rows = await env.DB.prepare(
    `SELECT p.db_slug, p.upc, p.title, p.category, COALESCE(d.label, p.db_slug) AS label
       FROM inventory_products p LEFT JOIN inventory_databases d ON d.slug = p.db_slug AND d.deleted = 0
      WHERE p.deleted = 0 AND lower(p.category) = lower(?)
      ORDER BY p.db_slug, p.upc`
  ).bind(oldNameIn).all();
  const products = rows.results || [];
  if (!oldReg && !products.length) return { error: `Category "${oldNameIn}" was not found in the registry or active products.` };
  const sourceName = oldReg ? oldReg.name : String(products[0].category || oldNameIn);
  const targetName = newReg ? newReg.name : newNameIn;
  if (sourceName === targetName) return { error: "Source and target category are the same." };
  const byDbMap = new Map();
  for (const p of products) {
    const k = p.db_slug;
    if (!byDbMap.has(k)) byDbMap.set(k, { db_slug: k, label: p.label || k, count: 0 });
    byDbMap.get(k).count += 1;
  }
  return {
    old_name: sourceName, new_name: targetName,
    old_registry_exists: Boolean(oldReg), old_registry_deleted: Boolean(oldReg && Number(oldReg.deleted || 0) === 1),
    new_registry_exists: Boolean(newReg), new_registry_deleted: Boolean(newReg && Number(newReg.deleted || 0) === 1),
    product_count: products.length,
    by_db: [...byDbMap.values()].sort((a, b) => a.label.localeCompare(b.label)),
    sample: products.slice(0, 10).map((p) => ({ db_slug: p.db_slug, upc: p.upc, title: p.title || "" })),
    warnings: [
      ...(products.length === 0 ? ["No active products currently use this category — only the registry label will change."] : []),
      ...(newReg && Number(newReg.deleted || 0) === 1 ? ["Target category was previously deleted and will be restored."] : []),
    ],
  };
}

async function nextRev(env) {
  const row = await env.DB.prepare("SELECT COALESCE(MAX(rev), 0) AS r FROM inventory_products").first();
  return Number(row?.r || 0) + 1;
}

async function applyMerge(env, preview, actor) {
  const { old_name: oldName, new_name: newName } = preview;
  const now = nowIso();
  const rev = await nextRev(env);
  const oldLower = String(oldName).toLowerCase();
  // Move every active product row (keyset pagination; rows leave predicate as they move).
  let cursorSlug = "", cursorUpc = "";
  const byDb = new Map();
  let updated = 0;
  for (;;) {
    const page = await env.DB.prepare(
      `SELECT db_slug, upc FROM inventory_products
        WHERE deleted = 0 AND lower(category) = ?
          AND (db_slug > ? OR (db_slug = ? AND upc > ?))
        ORDER BY db_slug, upc LIMIT 200`
    ).bind(oldLower, cursorSlug, cursorSlug, cursorUpc).all();
    const batch = page.results || [];
    if (!batch.length) break;
    for (const row of batch) {
      await env.DB.prepare(
        `UPDATE inventory_products SET category = ?, updated_at = ?, updated_by = ?, rev = COALESCE(rev, 0) + 1
          WHERE db_slug = ? AND upc = ? AND deleted = 0`
      ).bind(newName, now, actor, row.db_slug, row.upc).run();
      updated += 1;
      byDb.set(row.db_slug, (byDb.get(row.db_slug) || 0) + 1);
    }
    const last = batch[batch.length - 1];
    cursorSlug = last.db_slug; cursorUpc = last.upc;
    if (batch.length < 200) break;
  }
  // Repair registry: ensure target exists/active, remove old label unless same name.
  const newRow = await env.DB.prepare(
    "SELECT name, deleted FROM inventory_categories WHERE lower(name) = lower(?) LIMIT 1"
  ).bind(newName).first();
  if (newRow) {
    if (Number(newRow.deleted || 0) === 1 || newRow.name !== newName) {
      await env.DB.prepare("UPDATE inventory_categories SET deleted = 0, rev = ? WHERE name = ?").bind(rev, newRow.name).run();
    }
  } else {
    await env.DB.prepare(
      "INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES (?, ?, ?, 0)"
    ).bind(newName, now, rev).run();
  }
  if (oldName !== newName) {
    await env.DB.prepare("UPDATE inventory_categories SET deleted = 1, rev = ? WHERE lower(name) = lower(?) AND name != ?")
      .bind(rev, oldName, newName).run();
  }
  return { updated, by_db: [...byDb.entries()].map(([db_slug, count]) => ({ db_slug, count })), new_name: newName, rev };
}

export async function handleCategoryChanges(request, env, auth, url) {
  const method = String(request.method || "GET").toUpperCase();
  const path = url.pathname.replace(/\/+$/, "") || "/";
  if (!isManager(auth)) return apiError("forbidden", "Manager or admin permission is required for category changes.", 403);
  try {
    if (path === "/api/category-changes/audit" && method === "GET") {
      return json({ ...(await categoryAudit(env)), can_approve: isAdmin(auth) });
    }
    if (path === "/api/category-changes/preview" && method === "POST") {
      const body = await readJson(request);
      if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
      const preview = await categoryPreview(env, body.old_name, body.new_name);
      if (preview.error) return apiError("bad_input", preview.error, 400);
      return json({ preview });
    }
    if (path === "/api/category-changes") {
      if (method === "GET") {
        const rows = await env.DB.prepare(
          "SELECT * FROM category_change_requests ORDER BY CASE WHEN status = 'pending' THEN 0 ELSE 1 END, id DESC LIMIT 100"
        ).all();
        return json({ requests: (rows.results || []).map(parseReq), audit: await categoryAudit(env), can_approve: isAdmin(auth) });
      }
      if (method === "POST") {
        const body = await readJson(request);
        if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
        const preview = await categoryPreview(env, body.old_name, body.new_name);
        if (preview.error) return apiError("bad_input", preview.error, 400);
        const duplicate = await env.DB.prepare(
          `SELECT id FROM category_change_requests WHERE status = 'pending'
             AND lower(old_name) = lower(?) AND lower(new_name) = lower(?) LIMIT 1`
        ).bind(preview.old_name, preview.new_name).first();
        if (duplicate) return apiError("duplicate", `A pending request already exists (#${duplicate.id}).`, 409);
        const now = nowIso();
        const res = await env.DB.prepare(
          `INSERT INTO category_change_requests
             (kind, old_name, new_name, note, status, requested_by_id, requested_by_username, requested_by_name, created_at, updated_at, preview_json, rev)
           VALUES ('merge', ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, 1)`
        ).bind(preview.old_name, preview.new_name, clean(body.note, 1000), actorId(auth), clean(auth && auth.username, 80), actorName(auth), now, now, JSON.stringify(preview)).run();
        const id = Number(res.meta?.last_row_id || 0);
        await logActivity(env, auth, "category-change-request", `${preview.old_name} → ${preview.new_name}`,
          `proposed category change #${id}: "${preview.old_name}" → "${preview.new_name}" (${preview.product_count} products)`);
        const row = await env.DB.prepare("SELECT * FROM category_change_requests WHERE id = ?").bind(id).first();
        return json({ ok: true, request: parseReq(row) }, 201);
      }
      return apiError("method_not_allowed", "Method not allowed.", 405);
    }
    const actMatch = /^\/api\/category-changes\/(\d+)\/(approve|reject)$/.exec(path);
    if (actMatch) {
      if (method !== "POST") return apiError("method_not_allowed", "Method not allowed.", 405);
      if (!isAdmin(auth)) return apiError("forbidden", "Admin permission is required to approve or reject category changes.", 403);
      const id = Number(actMatch[1]);
      const row = await env.DB.prepare("SELECT * FROM category_change_requests WHERE id = ?").bind(id).first();
      if (!row) return apiError("not_found", "Category change request not found.", 404);
      if (row.status !== "pending") return apiError("bad_input", `Request is already ${row.status}.`, 400);
      const now = nowIso();
      if (actMatch[2] === "reject") {
        await env.DB.prepare(
          "UPDATE category_change_requests SET status = 'rejected', rejected_by = ?, updated_at = ?, rev = rev + 1 WHERE id = ? AND status = 'pending'"
        ).bind(actorName(auth), now, id).run();
        await logActivity(env, auth, "category-change-reject", `${row.old_name} → ${row.new_name}`, `rejected category change #${id}`);
        return json({ ok: true, request: parseReq(await env.DB.prepare("SELECT * FROM category_change_requests WHERE id = ?").bind(id).first()) });
      }
      const preview = await categoryPreview(env, row.old_name, row.new_name);
      if (preview.error) return apiError("bad_input", preview.error, 400);
      const result = await applyMerge(env, preview, actorName(auth));
      await env.DB.prepare(
        `UPDATE category_change_requests SET status = 'applied', approved_by = ?, applied_at = ?, updated_at = ?,
           result_json = ?, rev = rev + 1 WHERE id = ? AND status = 'pending'`
      ).bind(actorName(auth), now, now, JSON.stringify(result), id).run();
      await logActivity(env, auth, "category-change-apply", `${row.old_name} → ${row.new_name}`,
        `approved and applied category change #${id}: "${row.old_name}" → "${row.new_name}" (${result.updated} products across ${result.by_db.length} aisle(s))`);
      return json({ ok: true, request: parseReq(await env.DB.prepare("SELECT * FROM category_change_requests WHERE id = ?").bind(id).first()), result, audit: await categoryAudit(env) });
    }
    return apiError("not_found", "Category change route not found.", 404);
  } catch (err) {
    if (String(err && err.message || "").includes("no such table")) {
      return apiError("server_error", "Category change approval is not available until migration 0015 is applied.", 503);
    }
    throw err;
  }
}
