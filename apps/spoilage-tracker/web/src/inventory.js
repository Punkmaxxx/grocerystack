// Inventory (barcode-inventory) handlers — labeled databases + online lookup.

import {
  json, apiError, readJson, nowIso, slugify, nextRev, getSyncRev,
  opIdFrom, findCachedOp, rememberOp, canAccessAisle,
} from "./util.js";
import { lookupProduct, normalizeBrand } from "./lookup.js";
import { parseFieldMeta, changedUpdateFields, mergeFieldMeta } from "./fields.js";
import { logActivity, actorLabel } from "./users.js";

const TEXT_FIELDS = [
  "title", "brand", "vendor", "description", "category", "gpc_category",
  "size", "image_url", "allergens", "ingredients", "nutriments",
];
const PRICE_FIELDS = ["srp", "cost"];
const QTY_FIELDS = ["shelf_stock", "back_stock", "quantity_on_hand"];
const FLAG_FIELDS = ["discontinued", "manually_populated"];
const STOCK_EDITABLE_FIELDS = ["quantity_on_hand", "shelf_stock", "back_stock"];
const EDITABLE_FIELDS = [
  ...TEXT_FIELDS, ...PRICE_FIELDS, ...QTY_FIELDS, ...FLAG_FIELDS,
];
const PRODUCT_COPY_COLS = [
  "upc", ...TEXT_FIELDS, ...PRICE_FIELDS, ...QTY_FIELDS, ...FLAG_FIELDS,
  "lookup_status", "lookup_sources", "last_scanned_at", "created_at",
  "updated_at", "created_by", "updated_by",
];

export function mapProduct(row) {
  if (!row) return null;
  const out = {
    db_slug: row.db_slug,
    upc: row.upc,
    quantity_on_hand: Number(row.quantity_on_hand || 0),
    shelf_stock: Number(row.shelf_stock || 0),
    back_stock: Number(row.back_stock || 0),
    discontinued: Number(row.discontinued || 0) ? 1 : 0,
    manually_populated: Number(row.manually_populated || 0) ? 1 : 0,
    srp: row.srp === null || row.srp === undefined ? null : Number(row.srp),
    cost: row.cost === null || row.cost === undefined ? null : Number(row.cost),
    lookup_status: row.lookup_status || "not_found",
    lookup_sources: row.lookup_sources || "",
    last_scanned_at: row.last_scanned_at || "",
    created_at: row.created_at || "",
    updated_at: row.updated_at || "",
    rev: Number(row.rev || 0),
    created_by: row.created_by || "",
    updated_by: row.updated_by || "",
    field_updates: parseFieldMeta(row.field_updates),
  };
  for (const f of TEXT_FIELDS) out[f] = row[f] || "";
  return out;
}

async function getDatabase(env, slug) {
  return env.DB.prepare(
    "SELECT * FROM inventory_databases WHERE slug = ? AND deleted = 0"
  ).bind(String(slug || "")).first();
}

async function getProductRow(env, dbSlug, upc) {
  return env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ? AND deleted = 0"
  ).bind(dbSlug, upc).first();
}

export async function loadCategories(env) {
  const custom = await env.DB.prepare(
    "SELECT name FROM inventory_categories WHERE deleted = 0 ORDER BY name COLLATE NOCASE"
  ).all();
  const used = await env.DB.prepare(
    "SELECT DISTINCT category FROM inventory_products WHERE deleted = 0 AND category <> ''"
  ).all();
  const byLower = new Map();
  for (const r of [...(custom.results || []), ...(used.results || [])]) {
    const name = String(r.name || r.category || "").trim();
    if (name && !byLower.has(name.toLowerCase())) byLower.set(name.toLowerCase(), name);
  }
  return [...byLower.values()].sort((a, b) => a.localeCompare(b));
}

async function dbList(env) {
  const res = await env.DB.prepare(
    `SELECT d.slug, d.label, d.sort_order, d.created_at, d.updated_at,
            COUNT(p.upc) AS count, COALESCE(SUM(p.quantity_on_hand), 0) AS units
     FROM inventory_databases d
     LEFT JOIN inventory_products p ON p.db_slug = d.slug AND p.deleted = 0
     WHERE d.deleted = 0
     GROUP BY d.slug
     ORDER BY d.sort_order, d.label COLLATE NOCASE`).all();
  return (res.results || []).map((r) => ({
    slug: r.slug, label: r.label, sort_order: Number(r.sort_order || 0),
    count: Number(r.count || 0), units: Number(r.units || 0),
    created_at: r.created_at || "", updated_at: r.updated_at || "",
  }));
}

// ---------------------------------------------------------------------------
// State + database management
// ---------------------------------------------------------------------------

export const ALL_DATABASES_SLUG = "__all__";

export async function handleInventoryState(env, url, auth = null) {
  const allDatabasesList = await dbList(env);
  const databases = auth
    ? allDatabasesList.filter((d) => canAccessAisle(auth, d.slug, "read"))
    : allDatabasesList;
  const wanted = (url.searchParams.get("db") || "").trim();
  const allDatabases = wanted === ALL_DATABASES_SLUG;
  if (!allDatabases && wanted) {
    const exists = allDatabasesList.some((d) => d.slug === wanted);
    const allowed = databases.some((d) => d.slug === wanted);
    if (exists && !allowed) return apiError("forbidden", "You do not have access to this aisle database.", 403);
  }
  let selected = allDatabases
    ? { slug: ALL_DATABASES_SLUG, label: "All databases" }
    : (databases.find((d) => d.slug === wanted) || databases[0] || null);
  let products = [];
  if (allDatabases) {
    const res = await env.DB.prepare(
      `SELECT p.* FROM inventory_products p
         JOIN inventory_databases d ON d.slug = p.db_slug AND d.deleted = 0
       WHERE p.deleted = 0
       ORDER BY p.last_scanned_at DESC, d.sort_order ASC, d.label COLLATE NOCASE ASC, p.upc ASC`
    ).all();
    products = (res.results || []).map(mapProduct)
      .filter((p) => !auth || databases.some((d) => d.slug === p.db_slug));
  } else if (selected) {
    const res = await env.DB.prepare(
      `SELECT * FROM inventory_products
       WHERE db_slug = ? AND deleted = 0
       ORDER BY last_scanned_at DESC, upc ASC`).bind(selected.slug).all();
    products = (res.results || []).map(mapProduct);
  }
  const categories = await loadCategories(env);
  const identified = products.filter((p) =>
    p.lookup_status === "found" || Boolean(Number(p.manually_populated || 0))).length;
  return json({
    databases,
    categories,
    db_slug: selected ? selected.slug : "",
    all_databases: allDatabases,
    products,
    stats: {
      products: products.length,
      identified,
      units: products.reduce((a, p) => a + Number(p.quantity_on_hand || 0), 0),
    },
    rev: await getSyncRev(env),
  });
}

export async function handleCreateDatabase(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const label = String(body.label || "").replace(/\s+/g, " ").trim();
  if (!label) return apiError("bad_input", "Enter a database label.", 400);
  if (label.length > 60) return apiError("bad_input", "Database label is too long.", 400);
  const slug = slugify(label);
  if (slug === "default") {
    const existingDefault = await env.DB.prepare(
      "SELECT * FROM inventory_databases WHERE slug = 'default'").first();
    if (existingDefault && !existingDefault.deleted) {
      return apiError("duplicate", "A database named Default already exists.", 409);
    }
  }
  const existing = await env.DB.prepare(
    "SELECT * FROM inventory_databases WHERE slug = ?").bind(slug).first();
  const now = nowIso();
  const rev = await nextRev(env);
  if (existing && !existing.deleted) {
    return apiError("duplicate", "A database with that label already exists.", 409);
  }
  const maxRow = await env.DB.prepare(
    "SELECT COALESCE(MAX(sort_order), -1) AS max_order FROM inventory_databases").first();
  const sortOrder = Number(maxRow?.max_order ?? -1) + 1;
  if (existing) {
    await env.DB.prepare(
      `UPDATE inventory_databases
       SET label = ?, sort_order = ?, updated_at = ?, rev = ?, deleted = 0
       WHERE slug = ?`).bind(label, sortOrder, now, rev, slug).run();
  } else {
    await env.DB.prepare(
      `INSERT INTO inventory_databases
         (slug, label, sort_order, created_at, updated_at, rev, deleted)
       VALUES (?, ?, ?, ?, ?, ?, 0)`).bind(slug, label, sortOrder, now, now, rev).run();
  }
  const resp = { ok: true, database: { slug, label, sort_order: sortOrder } };
  await logActivity(env, auth, "create-database", { db_slug: slug, target: label, detail: `created database "${label}"` });
  await rememberOp(env, opId, resp);
  return json(resp, 201);
}

export async function handleRenameDatabase(request, env, slug, auth = null) {
  const db = await getDatabase(env, slug);
  if (!db) return apiError("not_found", "Database not found.", 404);
  if (slug === "default") return apiError("protected", "Default cannot be renamed.", 400);
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const label = String(body.label || "").replace(/\s+/g, " ").trim();
  if (!label) return apiError("bad_input", "Enter a database label.", 400);
  if (label.length > 60) return apiError("bad_input", "Database label is too long.", 400);
  const dup = await env.DB.prepare(
    "SELECT slug FROM inventory_databases WHERE lower(label) = lower(?) AND slug <> ? AND deleted = 0"
  ).bind(label, slug).first();
  if (dup) return apiError("duplicate", "A database with that label already exists.", 409);
  const rev = await nextRev(env);
  await env.DB.prepare(
    "UPDATE inventory_databases SET label = ?, updated_at = ?, rev = ? WHERE slug = ?"
  ).bind(label, nowIso(), rev, slug).run();
  const resp = { ok: true, database: { slug, label } };
  await logActivity(env, auth, "rename-database", { db_slug: slug, target: label, detail: `renamed database to "${label}"` });
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleClearDatabase(request, env, slug, auth = null) {
  const db = await getDatabase(env, slug);
  if (!db) return apiError("not_found", "Database not found.", 404);
  const body = await readJson(request) || {};
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const rev = await nextRev(env);
  const now = nowIso();
  const res = await env.DB.prepare(
    "UPDATE inventory_products SET deleted = 1, rev = ?, updated_at = ?, updated_by = ? WHERE db_slug = ? AND deleted = 0"
  ).bind(rev, now, actorLabel(auth), slug).run();
  await env.DB.prepare(
    "DELETE FROM inventory_lookup_queue WHERE db_slug = ?"
  ).bind(slug).run();
  await env.DB.prepare(
    "DELETE FROM edit_history WHERE app = 'inventory' AND scope = ?"
  ).bind(slug).run();
  const resp = { ok: true, cleared: Number(res.meta?.changes || 0) };
  await logActivity(env, auth, "clear-database", { db_slug: slug, target: db.label, detail: `cleared ${resp.cleared} product(s)` });
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleDeleteDatabase(request, env, slug, auth = null) {
  const db = await getDatabase(env, slug);
  if (!db) return apiError("not_found", "Database not found.", 404);
  if (slug === "default") return apiError("protected", "Default cannot be deleted.", 400);
  const body = await readJson(request) || {};
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const rev = await nextRev(env);
  const now = nowIso();
  await env.DB.prepare(
    "UPDATE inventory_databases SET deleted = 1, rev = ?, updated_at = ? WHERE slug = ?"
  ).bind(rev, now, slug).run();
  await env.DB.prepare(
    "UPDATE inventory_products SET deleted = 1, rev = ?, updated_at = ?, updated_by = ? WHERE db_slug = ? AND deleted = 0"
  ).bind(rev, now, actorLabel(auth), slug).run();
  await env.DB.prepare(
    "DELETE FROM inventory_lookup_queue WHERE db_slug = ?"
  ).bind(slug).run();
  await env.DB.prepare(
    "DELETE FROM edit_history WHERE app = 'inventory' AND scope = ?"
  ).bind(slug).run();
  const resp = { ok: true, deleted: slug };
  await logActivity(env, auth, "delete-database", { db_slug: slug, target: db.label, detail: `deleted database "${db.label}"` });
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleCopyDatabase(request, env, slug, auth = null) {
  const source = await getDatabase(env, slug);
  if (!source) return apiError("not_found", "Source database not found.", 404);
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const label = String(body.label || "").replace(/\s+/g, " ").trim();
  if (!label) return apiError("bad_input", "Enter a label for the copy.", 400);
  const newSlug = slugify(label);
  const existing = await env.DB.prepare(
    "SELECT slug FROM inventory_databases WHERE slug = ? AND deleted = 0").bind(newSlug).first();
  if (existing || await getDatabase(env, newSlug)) {
    return apiError("duplicate", "A database with that label already exists.", 409);
  }
  const now = nowIso();
  const maxRow = await env.DB.prepare(
    "SELECT COALESCE(MAX(sort_order), -1) AS max_order FROM inventory_databases").first();
  const sortOrder = Number(maxRow?.max_order ?? -1) + 1;
  const dbRev = await nextRev(env);
  await env.DB.prepare(
    `INSERT INTO inventory_databases
       (slug, label, sort_order, created_at, updated_at, rev, deleted)
     VALUES (?, ?, ?, ?, ?, ?, 0)`).bind(newSlug, label, sortOrder, now, now, dbRev).run();
  const prodRev = await nextRev(env);
  const selectCols = PRODUCT_COPY_COLS.join(", ");
  await env.DB.prepare(
    `INSERT INTO inventory_products (db_slug, ${selectCols}, rev, deleted)
     SELECT ?, ${selectCols}, ?, 0 FROM inventory_products
     WHERE db_slug = ? AND deleted = 0`).bind(newSlug, prodRev, slug).run();
  const resp = { ok: true, database: { slug: newSlug, label, sort_order: sortOrder } };
  await logActivity(env, auth, "copy-database", { db_slug: newSlug, target: label, detail: `copied "${source.label}" to "${label}"` });
  await rememberOp(env, opId, resp);
  return json(resp, 201);
}

export async function handleAddCategory(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const name = normalizeBrand(String(body.name || "").replace(/\s+/g, " ").trim());
  if (!name) return apiError("bad_input", "Enter a category name.", 400);
  if (name.length > 80) return apiError("bad_input", "Category name is too long.", 400);
  const existing = await env.DB.prepare(
    "SELECT name FROM inventory_categories WHERE lower(name) = lower(?)").bind(name).first();
  const used = await env.DB.prepare(
    "SELECT category FROM inventory_products WHERE lower(category) = lower(?) LIMIT 1"
  ).bind(name).first();
  if (existing || used) return apiError("duplicate", "That category already exists.", 409);
  const rev = await nextRev(env);
  await env.DB.prepare(
    "INSERT INTO inventory_categories (name, created_at, rev, deleted) VALUES (?, ?, ?, 0)"
  ).bind(name, nowIso(), rev).run();
  const resp = { ok: true, name };
  await logActivity(env, auth, "add-category", { target: name, detail: `added category "${name}"` });
  await rememberOp(env, opId, resp);
  return json(resp, 201);
}

async function updateCategoryProducts(env, oldName, newName, actor) {
  const oldLower = String(oldName || "").toLowerCase();
  // Keyset-paginate so categories with >1 D1 result-page rows still rename
  // completely (rows leave the predicate as they move, so OFFSET would skip).
  const allRows = [];
  let cursorSlug = "";
  let cursorUpc = "";
  for (;;) {
    const page = await env.DB.prepare(
      `SELECT * FROM inventory_products
        WHERE deleted = 0 AND lower(category) = lower(?)
          AND (db_slug > ? OR (db_slug = ? AND upc > ?))
        ORDER BY db_slug, upc LIMIT 200`
    ).bind(oldLower, cursorSlug, cursorSlug, cursorUpc).all();
    const batch = page.results || [];
    if (!batch.length) break;
    allRows.push(...batch);
    const lastRow = batch[batch.length - 1];
    cursorSlug = lastRow.db_slug;
    cursorUpc = lastRow.upc;
    if (batch.length < 200) break;
  }
  let pending = allRows;
  let updated = 0;
  for (let attempt = 0; attempt < 4 && pending.length; attempt += 1) {
    const rev = await nextRev(env);
    const now = nowIso();
    const retry = [];
    for (let i = 0; i < pending.length; i += 80) {
      const chunk = pending.slice(i, i + 80);
      const stmts = chunk.map((row) => {
        const meta = mergeFieldMeta(row.field_updates, ["category"], actor, now, rev);
        return env.DB.prepare(
          `UPDATE inventory_products
              SET category = ?, field_updates = ?, updated_at = ?,
                  updated_by = ?, rev = ?
            WHERE db_slug = ? AND upc = ? AND deleted = 0 AND rev = ?`
        ).bind(newName, meta, now, actor, rev, row.db_slug, row.upc, Number(row.rev || 0));
      });
      const results = await env.DB.batch(stmts);
      for (let j = 0; j < chunk.length; j += 1) {
        if (Number(results[j]?.meta?.changes || 0) > 0) {
          updated += 1;
          continue;
        }
        const fresh = await env.DB.prepare(
          "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ? AND deleted = 0"
        ).bind(chunk[j].db_slug, chunk[j].upc).first();
        if (fresh && String(fresh.category || "").toLowerCase() === oldLower) retry.push(fresh);
      }
    }
    pending = retry;
  }
  return updated;
}

export async function handleRenameCategory(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const oldRaw = String(body.name || "").replace(/\s+/g, " ").trim();
  if (!oldRaw) return apiError("bad_input", "Choose a category to rename.", 400);
  const newName = normalizeBrand(String(body.new_name ?? body.newName ?? "")
    .replace(/\s+/g, " ").trim());
  if (!newName) return apiError("bad_input", "Enter a category name.", 400);
  if (newName.length > 80) return apiError("bad_input", "Category name is too long.", 400);
  const names = await loadCategories(env);
  let oldName = names.find((n) => n.toLowerCase() === oldRaw.toLowerCase());
  if (!oldName) {
    if (!body.ensure) return apiError("not_found", "Category not found.", 404);
    // Desktop preset defaults don't exist in the cloud category table until
    // used; accept an ensure-flagged rename so other clients see the change.
    oldName = oldRaw;
  }
  if (newName.toLowerCase() === oldName.toLowerCase()) {
    return apiError("bad_input", "That is already the category name.", 400);
  }
  if (names.some((n) => n.toLowerCase() === newName.toLowerCase()
      && n.toLowerCase() !== oldName.toLowerCase())) {
    return apiError("duplicate", "That category already exists.", 409);
  }
  const actor = actorLabel(auth);
  const updated = await updateCategoryProducts(env, oldName, newName, actor);
  const now = nowIso();
  const catRev = await nextRev(env);
  const oldRow = await env.DB.prepare(
    "SELECT * FROM inventory_categories WHERE lower(name) = lower(?) AND deleted = 0 LIMIT 1"
  ).bind(oldName).first();
  const newRow = await env.DB.prepare(
    "SELECT * FROM inventory_categories WHERE lower(name) = lower(?) LIMIT 1"
  ).bind(newName).first();
  if (oldRow) {
    await env.DB.prepare(
      "UPDATE inventory_categories SET deleted = 1, rev = ? WHERE name = ?"
    ).bind(catRev, oldRow.name).run();
  } else {
    await env.DB.prepare(
      "INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES (?, ?, ?, 1)"
    ).bind(oldName, now, catRev).run();
  }
  if (newRow) {
    await env.DB.prepare(
      "UPDATE inventory_categories SET name = ?, deleted = 0, rev = ? WHERE name = ?"
    ).bind(newName, catRev, newRow.name).run();
  } else {
    await env.DB.prepare(
      "INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES (?, ?, ?, 0)"
    ).bind(newName, now, catRev).run();
  }
  const resp = { ok: true, old_name: oldName, name: newName, updated };
  await logActivity(env, auth, "rename-category", {
    target: newName,
    detail: `renamed category "${oldName}" to "${newName}" (${updated} product(s))`,
  });
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleDeleteCategory(request, env, auth = null) {
  const body = (await readJson(request)) || {};
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const oldRaw = String(body.name || "").replace(/\s+/g, " ").trim();
  if (!oldRaw) return apiError("bad_input", "Choose a category to delete.", 400);
  const row = await env.DB.prepare(
    "SELECT * FROM inventory_categories WHERE lower(name) = lower(?) AND deleted = 0 LIMIT 1"
  ).bind(oldRaw).first();
  const used = await env.DB.prepare(
    "SELECT COUNT(*) AS count FROM inventory_products WHERE deleted = 0 AND lower(category) = lower(?)"
  ).bind(oldRaw).first();
  const usedCount = Number(used?.count || 0);
  if (usedCount > 0) {
    return apiError("in_use",
      `${usedCount} product(s) still use "${oldRaw}". Reassign them to another category first.`,
      409);
  }
  if (!row) {
    if (!body.ensure || usedCount > 0) {
      return apiError("not_found", "Category not found.", 404);
    }
    // Desktop-only unused default: write a tombstone so other desktop
    // clients remove it from their shared category registry on sync.
    const rev = await nextRev(env);
    const now = nowIso();
    await env.DB.prepare(
      "INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES (?, ?, ?, 1)"
    ).bind(oldRaw, now, rev).run();
    await env.DB.prepare(
      "UPDATE inventory_categories SET deleted = 1, rev = ? WHERE name = ?"
    ).bind(rev, oldRaw).run();
    const resp = { ok: true, deleted: oldRaw };
    await logActivity(env, auth, "delete-category", {
      target: oldRaw, detail: `deleted category "${oldRaw}"`,
    });
    await rememberOp(env, opId, resp);
    return json(resp);
  }
  const rev = await nextRev(env);
  await env.DB.prepare(
    "UPDATE inventory_categories SET deleted = 1, rev = ? WHERE name = ?"
  ).bind(rev, row.name).run();
  const resp = { ok: true, deleted: row.name };
  await logActivity(env, auth, "delete-category", {
    target: row.name, detail: `deleted category "${row.name}"`,
  });
  await rememberOp(env, opId, resp);
  return json(resp);
}
