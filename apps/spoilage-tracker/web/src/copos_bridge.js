// CoPOS bridge API: cloud catalog + safe imports into D1 inventory products.
import { json, apiError, readJson, nowIso, slugify, nextRev, canAccessAisle } from "./util.js";
import { logActivity, actorLabel } from "./users.js";
import { changedUpdateFields, mergeFieldMeta } from "./fields.js";
import {
  cleanText, parseNumber, effectiveCategoryMapping, canonicalCode,
} from "../public/co-pos/lib/format.js";
import {
  parseCoposItemsFromRows, buildImportPlan, resolveFieldSelection,
  FIELD_SPECS, ALL_IMPORT_FIELDS, compareCounts,
} from "../public/co-pos/lib/plan.js";
import { REASON_CODES } from "../public/co-pos/lib/counts_reconcile.js";
import { recordProvenance, loadRegistry } from "./mapping_registry.js";
import { reconcileSpoilageStockFromInventory } from "./stock_parity.js";

function canWrite(auth) { return Boolean(auth && auth.permissions && auth.permissions.canWriteInventory); }
function canAdmin(auth) { return Boolean(auth && auth.permissions && (auth.permissions.canManageDatabases || auth.permissions.canDeleteInventory)); }

export async function loadBridgeCatalog(env, auth = null) {
  const [dbsRes, prodRes] = await Promise.all([
    env.DB.prepare(
      `SELECT d.slug, d.label, d.sort_order, d.created_at, d.updated_at,
              COUNT(p.upc) AS count, COALESCE(SUM(p.quantity_on_hand), 0) AS units
         FROM inventory_databases d
         LEFT JOIN inventory_products p ON p.db_slug = d.slug AND p.deleted = 0
        WHERE d.deleted = 0
        GROUP BY d.slug ORDER BY d.label COLLATE NOCASE, d.slug`
    ).all(),
    env.DB.prepare(
      `SELECT p.*, d.label AS source_db, d.sort_order AS db_sort_order
         FROM inventory_products p JOIN inventory_databases d ON d.slug = p.db_slug
        WHERE p.deleted = 0 AND d.deleted = 0
        ORDER BY d.sort_order, d.slug, p.upc`
    ).all(),
  ]);
  const databases = (dbsRes.results || []).map((d) => ({
    slug: d.slug, label: d.label, sort_order: Number(d.sort_order || 0),
    count: Number(d.count || 0), units: Number(d.units || 0),
    created_at: d.created_at || "", updated_at: d.updated_at || "",
  }));
  const dbLabel = new Map(databases.map((d) => [d.slug, d.label]));
  let expiryDays = new Map();
  try {
    const expRes = await env.DB.prepare(
      `SELECT upc, AVG(julianday(date(expiration_date)) - julianday(date(recorded_at))) AS days
         FROM expirations
        WHERE TRIM(COALESCE(upc,'')) <> '' AND COALESCE(expiration_date,'') <> ''
          AND COALESCE(recorded_at,'') <> '' AND COALESCE(entry_mode,'') <> 'spoilage'
        GROUP BY upc`
    ).all();
    for (const r of expRes.results || []) {
      const v = Math.round(Number(r.days));
      if (Number.isFinite(v) && v >= 1 && v <= 3650) {
        expiryDays.set(String(r.upc), v);
        expiryDays.set(canonicalCode(String(r.upc)), v);
      }
    }
  } catch (_) { expiryDays = new Map(); }
  const products = (prodRes.results || []).map((p) => ({
    db_slug: p.db_slug, source_db: p.source_db || dbLabel.get(p.db_slug) || p.db_slug,
    upc: p.upc, title: p.title || "", brand: p.brand || "", vendor: p.vendor || "",
    description: p.description || "", category: p.category || "", gpc_category: p.gpc_category || "",
    size: p.size || "", image_url: p.image_url || "",
    srp: p.srp === null || p.srp === undefined ? null : Number(p.srp),
    cost: p.cost === null || p.cost === undefined ? null : Number(p.cost),
    shelf_stock: Number(p.shelf_stock || 0), back_stock: Number(p.back_stock || 0),
    quantity_on_hand: Number(p.quantity_on_hand || 0),
    lookup_status: p.lookup_status || "not_found", lookup_sources: p.lookup_sources || "",
    rev: Number(p.rev || 0), updated_at: p.updated_at || "", created_at: p.created_at || "",
    field_updates: p.field_updates || "{}",
    expiry_days: expiryDays.get(p.upc) ?? expiryDays.get(canonicalCode(p.upc)) ?? null,
  }));
  const catRes = await env.DB.prepare(
    `SELECT name FROM inventory_categories WHERE deleted = 0
     UNION SELECT DISTINCT category AS name FROM inventory_products WHERE deleted = 0 AND category <> ''
     ORDER BY name COLLATE NOCASE`
  ).all();
  const categories = (catRes.results || []).map((r) => r.name).filter(Boolean);
  const globalReader = !auth || auth.role === "admin" || auth.via === "token" || !auth.aisles_restricted;
  if (!globalReader) {
    const allowedDbs = databases.filter((d) => canAccessAisle(auth, d.slug, "read"));
    const allowedSlugs = new Set(allowedDbs.map((d) => d.slug));
    const allowedProducts = products.filter((p) => allowedSlugs.has(p.db_slug));
    const allowedCategories = [...new Set(allowedProducts.map((p) => p.category).filter(Boolean))]
      .sort((a, b) => a.localeCompare(b, undefined, { sensitivity: "base" }));
    return { databases: allowedDbs, products: allowedProducts, categories: allowedCategories, generated_at: nowIso() };
  }
  return { databases, products, categories, generated_at: nowIso() };
}

export async function handleBridgeCatalog(env, auth = null) {
  const catalog = await loadBridgeCatalog(env, auth);
  return json(catalog);
}

const BRIDGE_DB_BATCH = 80;

function resolveDbSlugs(raw, catalog) {
  if (raw === undefined || raw === null) return null;
  if (!Array.isArray(raw)) throw new Error("db_slugs must be an array of inventory database slugs.");
  const valid = new Set((catalog.databases || []).map((d) => d.slug));
  const slugs = [];
  for (const v of raw) {
    const slug = cleanText(v);
    if (!slug) continue;
    if (!valid.has(slug)) throw new Error(`Unknown inventory database slug: ${slug}`);
    if (!slugs.includes(slug)) slugs.push(slug);
  }
  if (!slugs.length) throw new Error("Select at least one inventory database.");
  return slugs;
}

function productKey(dbSlug, upc) {
  return `${dbSlug}\u0000${upc}`;
}

/** Fetch inventory rows for many (db_slug, upc) pairs grouped by database in chunks. */
async function prefetchProducts(env, pairs) {
  const groups = new Map();
  for (const { dbSlug, upc } of pairs || []) {
    if (!dbSlug || !upc) continue;
    if (!groups.has(dbSlug)) groups.set(dbSlug, new Set());
    groups.get(dbSlug).add(upc);
  }
  const rows = new Map();
  for (const [dbSlug, upcSet] of groups) {
    const list = [...upcSet];
    for (let i = 0; i < list.length; i += 80) {
      const chunk = list.slice(i, i + 80);
      const res = await env.DB.prepare(
        `SELECT * FROM inventory_products WHERE db_slug = ? AND upc IN (${chunk.map(() => "?").join(",")})`
      ).bind(dbSlug, ...chunk).all();
      for (const row of res.results || []) rows.set(productKey(row.db_slug, row.upc), row);
    }
  }
  return rows;
}

function mapLogicFieldToCol(field) {
  if (field === "price") return { col: "srp", valueType: "price" };
  if (field === "cost") return { col: "cost", valueType: "cost" };
  if (field === "qty_on_hand") return { col: "quantity_on_hand", valueType: "qty" };
  if (["title", "brand", "vendor", "category", "size"].includes(field)) return { col: field, valueType: "text" };
  return null;
}

export function sanitizeCategoryReference(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const out = {};
  for (const [rawCode, val] of Object.entries(raw).slice(0, 1000)) {
    const code = cleanText(rawCode).toUpperCase();
    if (!code || !val || typeof val !== "object") continue;
    out[code] = {
      code,
      description: cleanText(val.description).slice(0, 60),
      food_item: cleanText(val.food_item || "Y").slice(0, 8) || "Y",
      random_weight: cleanText(val.random_weight || "N").slice(0, 8) || "N",
      margin: parseNumber(val.margin),
    };
  }
  return out;
}

export async function handleBridgeImportItems(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot import into inventory.", 403);
  const body = await readJson(request);
  if (!body || !Array.isArray(body.rows)) return apiError("bad_request", "Invalid import body (rows required).", 400);
  if (body.rows.length > 400) return apiError("bad_input", "Too many rows in one import batch (max 400).", 400);
  let selectedFields;
  try { selectedFields = resolveFieldSelection(body.fields ?? null); }
  catch (err) { return apiError("bad_input", err.message, 400); }
  const mappingIn = body.mapping && typeof body.mapping === "object" && !Array.isArray(body.mapping) ? body.mapping : {};
  const overwrite = body.overwrite === true;
  const overwriteQty = body.overwrite_qty === true;
  const applyNew = body.apply_new !== false;
  const writeMode = body.write_mode === "selected" ? "selected" : "single";
  let targetLabel = cleanText(body.target_label || mappingIn.target_label || "copos-import").slice(0, 60) || "copos-import";
  const now = nowIso();
  const actor = actorLabel(auth);
  const catalog = await loadBridgeCatalog(env, auth);
  let dbSlugs = null;
  try { dbSlugs = resolveDbSlugs(body.db_slugs, catalog); }
  catch (err) { return apiError("bad_input", err.message, 400); }
  const mapping = effectiveCategoryMapping(catalog, mappingIn);
  const categoriesByCode = sanitizeCategoryReference(body.categories_by_code);
  const coposItems = parseCoposItemsFromRows(body.rows);
  if (!coposItems.length) return apiError("bad_input", "No usable CoPOS item rows found.", 400);
  // Single target (default): bottom dropdown is authoritative and only that DB
  // is matched/written. Multi-target "Write selected databases": matched rows
  // are updated in every selected DB containing the UPC, and new items are
  // created in each selected DB (unless Create new items is off).
  if (writeMode === "selected" && (!dbSlugs || !dbSlugs.length)) {
    return apiError("bad_input", "Write selected databases needs at least one checked database in the import scope.", 400);
  }
  let targetSlug = "";
  let targetDb = null;
  if (writeMode === "single") {
    targetSlug = slugify(targetLabel);
    targetDb = catalog.databases.find((d) => d.slug === targetSlug) || null;
    if (targetDb) targetLabel = targetDb.label;
  } else {
    targetLabel = cleanText(body.target_label || `${dbSlugs.length} selected databases`).slice(0, 60) || `${dbSlugs.length} selected databases`;
  }
  const newTargetSlugs = writeMode === "selected" ? [...dbSlugs] : [targetSlug];
  const plan = buildImportPlan(coposItems, catalog, {
    fields: selectedFields, mapping, target_label: targetLabel,
    target_slug: targetSlug, target_only: writeMode !== "selected",
    multi_target: writeMode === "selected", new_target_slugs: newTargetSlugs,
    db_slugs: writeMode === "selected" ? dbSlugs : (targetDb ? [targetSlug] : null),
    categories_by_code: categoriesByCode,
  });
  const qtyAllowed = plan.selected_fields === null || plan.selected_fields.includes("qty_on_hand");
  const hasNew = plan.entries.some((e) => e.status === "new" && e.fill && e.fill.upc);
  const matchedEntries = plan.entries.filter((e) => e.status === "matched");
  const newEntries = applyNew ? plan.entries.filter((e) => e.status === "new" && e.fill?.upc) : [];
  const prefetched = await prefetchProducts(env, [
    ...matchedEntries.map((e) => ({ dbSlug: e.local?.db_slug, upc: e.local?.upc })),
    ...newEntries.flatMap((e) => newTargetSlugs.map((dbSlug) => ({ dbSlug, upc: e.fill?.upc }))),
  ]);
  if (writeMode === "single" && applyNew && hasNew && !targetDb && !canAdmin(auth)) {
    return apiError("forbidden", "Admin permission is required to create the target inventory database.", 403);
  }
  const rev = await nextRev(env);
  const statements = [];
  let createdDb = false;
  const dbStatements = [];
  if (writeMode === "single" && applyNew && hasNew && !targetDb) {
    const maxRow = await env.DB.prepare("SELECT COALESCE(MAX(sort_order), -1) AS m FROM inventory_databases").first();
    const sortOrder = Number(maxRow?.m ?? -1) + 1;
    const existingDb = await env.DB.prepare("SELECT * FROM inventory_databases WHERE slug = ?").bind(targetSlug).first();
    if (existingDb) {
      dbStatements.push(env.DB.prepare(
        "UPDATE inventory_databases SET label=?, sort_order=?, updated_at=?, rev=?, deleted=0 WHERE slug=?"
      ).bind(targetLabel, sortOrder, now, rev, targetSlug));
    } else {
      dbStatements.push(env.DB.prepare(
        `INSERT INTO inventory_databases(slug, label, sort_order, created_at, updated_at, rev, deleted)
         VALUES(?,?,?,?,?,?,0)`
      ).bind(targetSlug, targetLabel, sortOrder, now, now, rev));
    }
    createdDb = true;
    catalog.databases.push({ slug: targetSlug, label: targetLabel, count: 0 });
  }
  const items = [];
  let added = 0, updated = 0, skipped = 0;
  let conflicts = plan.counts.conflicts || 0;
  let duplicatesCopos = 0;
  for (const e of plan.entries) {
    duplicatesCopos += (e.duplicates_copos || []).length;
    if (e.status === "matched") {
      const copos = e.copos || {};
      const fields = { ...(e.fill || {}) };
      if (overwrite) {
        for (const c of e.conflicts || []) fields[c.field] = c.copos;
      }
      if (overwriteQty && qtyAllowed && copos.qty_on_hand !== null && copos.qty_on_hand !== undefined) {
        fields.quantity_on_hand = Math.max(0, Math.trunc(Number(copos.qty_on_hand) || 0));
      }
      if (!Object.keys(fields).length) {
        skipped += 1;
        items.push({ upc: e.local.upc, db: e.local.db, status: "unchanged" });
        continue;
      }
      const local = e.local;
      const row = prefetched.get(productKey(local.db_slug, local.upc)) || null;
      if (!row || Number(row.deleted || 0) !== 0) {
        skipped += 1;
        items.push({ upc: local.upc, db: local.db, status: "missing_local" });
        continue;
      }
      const updates = {};
      for (const [field, val] of Object.entries(fields)) {
        const m = mapLogicFieldToCol(field);
        if (!m) continue;
        if (m.valueType === "price") {
          const n = parseNumber(val);
          if (n !== null) updates.srp = n;
        } else if (m.valueType === "cost") {
          const n = parseNumber(val);
          if (n !== null) updates.cost = n;
        } else if (m.valueType === "qty") {
          const qty = Math.max(0, Math.trunc(Number(val) || 0));
          const oldBack = Math.max(0, Math.trunc(Number(row.back_stock || 0)));
          const back = Math.min(oldBack, qty);
          updates.quantity_on_hand = qty;
          updates.shelf_stock = qty - back;
          updates.back_stock = back;
        } else if (val !== null && val !== undefined) {
          updates[m.col] = cleanText(val);
        }
      }
      const changed = changedUpdateFields(row, updates);
      if (!changed.length) {
        skipped += 1;
        items.push({ upc: local.upc, db: local.db, status: "unchanged" });
        continue;
      }
      const write = {
        ...updates, updated_at: now, updated_by: actor, rev,
        field_updates: mergeFieldMeta(row.field_updates, changed, actor, now, rev),
      };
      const sets = Object.keys(write).map((k) => `${k} = ?`).join(", ");
      statements.push(env.DB.prepare(
        `UPDATE inventory_products SET ${sets} WHERE db_slug = ? AND upc = ? AND deleted = 0`
      ).bind(...Object.values(write), local.db_slug, local.upc));
      updated += 1;
      items.push({ upc: local.upc, db: local.db, status: "updated", fields: Object.keys(write).filter((k) => !["updated_at", "updated_by", "rev", "field_updates"].includes(k)) });
    } else if (e.status === "new") {
      if (!applyNew) {
        skipped += 1;
        items.push({ upc: e.fill?.upc || "", status: "skipped_new" });
        continue;
      }
      const p = e.fill || {};
      const upc = cleanText(p.upc);
      if (!upc) { skipped += 1; continue; }
      for (const destSlug of newTargetSlugs) {
        const existing = prefetched.get(productKey(destSlug, upc)) || null;
        if (existing && Number(existing.deleted || 0) === 0) {
          const updates = {};
          const old = existing;
          for (const field of ["title", "brand", "vendor", "category", "size"]) {
            if (field in p && p[field] && !old[field]) updates[field] = cleanText(p[field]);
          }
          if ("srp" in p && p.srp !== null && (old.srp === null || old.srp === undefined || Number(old.srp) === 0)) {
            updates.srp = p.srp;
          }
          if ("cost" in p && p.cost !== null && p.cost !== undefined &&
              (old.cost === null || old.cost === undefined || Number(old.cost) === 0)) {
            updates.cost = p.cost;
          }
          if (Object.keys(updates).length) {
            const write = {
              ...updates, updated_at: now, updated_by: actor, rev,
              field_updates: mergeFieldMeta(rowFieldUpdates(old), Object.keys(updates), actor, now, rev),
            };
            const allSets = Object.keys(write).map((k) => `${k} = ?`).join(", ");
            statements.push(env.DB.prepare(
              `UPDATE inventory_products SET ${allSets} WHERE db_slug = ? AND upc = ? AND deleted = 0`
            ).bind(...Object.values(write), destSlug, upc));
            updated += 1;
            items.push({ upc, db: destSlug, status: "updated_existing_target", fields: Object.keys(updates) });
          } else {
            skipped += 1;
            items.push({ upc, db: destSlug, status: "exists_in_target" });
          }
          continue;
        }
        const qtyRaw = "quantity_on_hand" in p ? Math.max(0, Math.trunc(Number(p.quantity_on_hand) || 0)) : 0;
        const values = {
          title: "title" in p ? p.title : "",
          brand: "brand" in p ? p.brand : "",
          vendor: "vendor" in p && p.vendor ? cleanText(p.vendor) : "",
          category: "category" in p ? p.category : "",
          size: "size" in p ? p.size : "",
          srp: "srp" in p && p.srp !== null ? p.srp : null,
          cost: "cost" in p && p.cost !== null && p.cost !== undefined ? p.cost : null,
          quantity_on_hand: qtyRaw,
          shelf_stock: qtyRaw,
          back_stock: 0,
          lookup_status: p.lookup_status || "not_found",
          lookup_sources: p.lookup_sources || "copos",
        };
        if (existing) {
          // Revive a soft-deleted target row instead of violating PK.
          const allSets = Object.keys(values).map((k) => `${k} = ?`).join(", ");
          statements.push(env.DB.prepare(
            `UPDATE inventory_products SET ${allSets}, vendor='', description='', gpc_category='', image_url='',
               cost=NULL, allergens='', ingredients='', nutriments='', last_scanned_at='',
               created_at=?, updated_at=?, rev=?, deleted=0, created_by=?, updated_by=?, field_updates='{}'
             WHERE db_slug=? AND upc=?`
          ).bind(...Object.values(values), now, now, rev, actor, actor, destSlug, upc));
        } else {
          statements.push(env.DB.prepare(
            `INSERT INTO inventory_products(
               db_slug, upc, title, brand, vendor, description, category, gpc_category, size, image_url,
               srp, cost, shelf_stock, back_stock, allergens, ingredients, nutriments,
               lookup_status, lookup_sources, quantity_on_hand, last_scanned_at, created_at, updated_at,
               rev, deleted, created_by, updated_by, field_updates
             ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`
          ).bind(
            destSlug, upc, values.title, values.brand, values.vendor, "", values.category, "", values.size, "",
            values.srp, values.cost, values.shelf_stock, values.back_stock, "", "", "",
            values.lookup_status, values.lookup_sources, values.quantity_on_hand, "",
            now, now, rev, 0, actor, actor, "{}"
          ));
        }
        added += 1;
        items.push({ upc, db: destSlug, status: "added" });
      }
    }
  }
  const allStatements = [...dbStatements, ...statements];
  for (let i = 0; i < allStatements.length; i += BRIDGE_DB_BATCH) {
    await env.DB.batch(allStatements.slice(i, i + BRIDGE_DB_BATCH));
  }
  const targetSummary = {
    kind: "items", target_label: targetLabel, target_slug: targetSlug || "__selected__",
    target_slugs: newTargetSlugs, write_mode: writeMode, created_db: createdDb,
    parsed: coposItems.length, added, updated, skipped, conflicts,
    duplicates_copos: duplicatesCopos, fields: plan.selected_fields, db_slugs: dbSlugs,
    field_labels: plan.selected_fields === null ? "all fields"
      : plan.selected_fields.map((k) => FIELD_SPECS[k]?.gui_label || k).join(", "),
    items: items.slice(0, 200), entries: plan.entries.length,
  };
  await logActivity(env, auth, "copos-bridge-import", {
    db_slug: targetSlug || (dbSlugs && dbSlugs[0]) || "", target: targetLabel,
    detail: `items import (${writeMode === "selected" ? `${dbSlugs.length} selected DB(s)` : targetLabel}): added ${added}, updated ${updated}, skipped ${skipped}`,
  });
  return json({ ok: true, ...targetSummary });
}

function rowFieldUpdates(row) {
  try { return row && row.field_updates ? row.field_updates : "{}"; } catch (_) { return "{}"; }
}

export async function handleBridgeImportCounts(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot apply inventory counts.", 403);
  const body = await readJson(request);
  if (!body || !Array.isArray(body.rows)) return apiError("bad_request", "Invalid counts body (rows required).", 400);
  if (body.rows.length > 300) return apiError("bad_input", "Too many count rows in one batch (max 300).", 400);
  const month = cleanText(body.month || "");
  const now = nowIso();
  const actor = actorLabel(auth);
  const rev = await nextRev(env);
  const catalog = await loadBridgeCatalog(env, auth);
  let dbSlugs = null;
  try { dbSlugs = resolveDbSlugs(body.db_slugs, catalog); }
  catch (err) { return apiError("bad_input", err.message, 400); }
  const registry = await loadRegistry(env).catch(() => null);
  const stats = compareCounts(body.rows, catalog, { db_slugs: dbSlugs }, registry);
  const matchedEntries = stats.entries.filter((e) => e.matched);
  const enforceReasons = Boolean(body.enforce_reasons);
  const reasonMap = body.reasons && typeof body.reasons === "object" ? body.reasons : {};
  const rowReason = new Map();
  for (const raw of body.rows || []) {
    const code = cleanText(raw.code).replace(/^'/, "");
    const reason = cleanText(raw.reason || reasonMap[code] || "");
    if (code && reason) rowReason.set(code, reason);
  }
  function reasonFor(e) {
    const code = cleanText(e.code).replace(/^'/, "");
    const upc = cleanText(e.upc).replace(/^'/, "");
    let reason = cleanText(rowReason.get(code) || rowReason.get(upc) || reasonMap[code] || reasonMap[upc] || "");
    if (!reason && code) reason = cleanText(reasonMap[canonicalCode(code)] || "");
    return reason;
  }
  if (enforceReasons) {
    const missing = [], invalid = [];
    for (const e of stats.entries) {
      if (!e.matched) continue;
      if (Number(e.counted_qty) === Number(e.current_qty)) continue;
      const reason = reasonFor(e);
      if (!reason) missing.push(cleanText(e.code));
      else if (!REASON_CODES.has(reason)) invalid.push(`${cleanText(e.code)}:${reason}`);
    }
    if (missing.length) {
      return apiError("bad_input", `Variance reason required before applying: ${missing.slice(0, 12).join(", ")}${missing.length > 12 ? " …" : ""}`, 400);
    }
    if (invalid.length) {
      return apiError("bad_input", `Unknown variance reason code(s): ${invalid.slice(0, 12).join(", ")}`, 400);
    }
  }
  const prefetched = await prefetchProducts(env, matchedEntries.map((e) => ({ dbSlug: e.db_slug, upc: e.upc })));
  const statements = [];
  const items = [];
  const spoilageTargets = [];
  const reasonsApplied = {};
  let updated = 0, notFound = 0, skipped = 0;
  for (const e of stats.entries) {
    if (!e.matched) {
      notFound += 1;
      items.push({ code: e.code, status: "not_found", counted_qty: e.counted_qty });
      continue;
    }
    // Use the exact row compareCounts selected for the preview (best-stocked duplicate rule).
    const row = prefetched.get(productKey(e.db_slug, e.upc)) || null;
    if (!row || Number(row.deleted || 0) !== 0) {
      notFound += 1;
      items.push({ code: e.code, status: "not_found", counted_qty: e.counted_qty });
      continue;
    }
    const targetQty = Math.max(0, Math.round(Number(e.counted_qty) || 0));
    const oldBack = Math.max(0, Math.trunc(Number(row.back_stock || 0)));
    const back = Math.min(oldBack, targetQty);
    const shelf = targetQty - back;
    const updates = {
      quantity_on_hand: targetQty, shelf_stock: shelf, back_stock: back,
    };
    const changed = changedUpdateFields(row, updates);
    if (!changed.length) {
      skipped += 1;
      items.push({ upc: e.upc, db: e.source_db, status: "unchanged", qty: targetQty });
      continue;
    }
    const write = {
      ...updates, updated_at: now, updated_by: actor, rev,
      field_updates: mergeFieldMeta(row.field_updates, changed, actor, now, rev),
    };
    const sets = Object.keys(write).map((k) => `${k} = ?`).join(", ");
    statements.push(env.DB.prepare(
      `UPDATE inventory_products SET ${sets} WHERE db_slug = ? AND upc = ? AND deleted = 0`
    ).bind(...Object.values(write), e.db_slug, e.upc));
    updated += 1;
    const reason = reasonFor(e) || "";
    if (reason) reasonsApplied[cleanText(e.code)] = reason;
    items.push({ upc: e.upc, db: e.source_db, status: "updated", old_qty: e.current_qty, qty: targetQty, reason });
    spoilageTargets.push({ upc: e.upc, shelf, backstock: back, sourceDb: e.source_db || e.db_slug });
  }
  for (let i = 0; i < statements.length; i += BRIDGE_DB_BATCH) await env.DB.batch(statements.slice(i, i + BRIDGE_DB_BATCH));
  try {
    const provenance = [];
    for (const item of items) {
      const tgt = spoilageTargets.find((x) => x.upc === item.upc);
      provenance.push({
        entity_type: "product", entity_key: item.upc, field_name: "quantity_on_hand",
        value: String(item.qty), source_system: "Barcode Inventory count reconciliation",
        source_ref: `${month || stats.counts || "counts"}${item.reason ? ":" + item.reason : ""}`,
        confidence: 1.0, updated_by: actor,
      });
      if (tgt) {
        provenance.push({
          entity_type: "product", entity_key: item.upc, field_name: "shelf_stock",
          value: String(tgt.shelf), source_system: "Barcode Inventory count reconciliation",
          source_ref: `${month || stats.counts || "counts"}${item.reason ? ":" + item.reason : ""}`,
          confidence: 1.0, updated_by: actor,
        });
        provenance.push({
          entity_type: "product", entity_key: item.upc, field_name: "back_stock",
          value: String(tgt.backstock), source_system: "Barcode Inventory count reconciliation",
          source_ref: `${month || stats.counts || "counts"}${item.reason ? ":" + item.reason : ""}`,
          confidence: 1.0, updated_by: actor,
        });
      }
    }
    await recordProvenance(env, auth, provenance);
  } catch (_) { /* provenance is best-effort */ }
  let spoilageReconciled = 0;
  for (const t of spoilageTargets) {
    try {
      const r = await reconcileSpoilageStockFromInventory(env, {
        upc: t.upc, shelf: t.shelf, backstock: t.backstock, sourceDb: t.sourceDb,
        auth, actor, create: false,
      });
      if (r && r.changed) spoilageReconciled += 1;
    } catch (_) { /* counts still apply if spoilage mirror fixture is unavailable */ }
  }
  await logActivity(env, auth, "copos-bridge-counts", {
    target: month || "counts",
    detail: `counts import: updated ${updated}, not found ${notFound}, spoilage reconciled ${spoilageReconciled}, reasons ${Object.keys(reasonsApplied).length}${Object.keys(reasonsApplied).length ? ` (${[...new Set(Object.values(reasonsApplied))].join(",")})` : ""}`,
  });
  return json({
    ok: true, kind: "counts", month, count_month: stats.counts,
    parsed: stats.entries.length, updated, not_found: notFound, skipped,
    spoilage_reconciled: spoilageReconciled, reasons_applied: reasonsApplied,
    items: items.slice(0, 200),
  });
}

export { ALL_IMPORT_FIELDS };
