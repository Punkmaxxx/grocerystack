// Inventory product handlers: scan, edit, delete, re-lookup.

import {
  json, apiError, readJson, nowIso, nextRev, ensureSyncRev, opIdFrom,
  findCachedOp, rememberOp, canAccessAisle, hasPermission,
} from "./util.js";
import { lookupProduct } from "./lookup.js";
import { mapProduct, loadCategories } from "./inventory.js";
import {
  changedUpdateFields, detectFieldConflicts, mergeFieldMeta, otherFieldNotices,
  parseFieldMeta, fieldLabel, valuesEqual,
} from "./fields.js";
import { logActivity, actorLabel } from "./users.js";
import { recordEdit, getHistoryRow, deleteHistoryRow, historyUsername, HISTORY_KEEP_PER_USER } from "./history.js";
import { notifyEditConflict } from "./workflow.js";
import { reconcileSpoilageStockFromInventory } from "./stock_parity.js";

async function mirrorSpoilageStockFromInventory(env, auth, dbSlug, upc, finalRow,
                                                create = false) {
  // Local desktop writes its own spoilage SQLite store and syncs the changed
  // lots (token API calls), so this server-side mirror only handles browser
  // sessions.
  if (!auth || auth.via === "token" || !finalRow) return null;
  try {
    let source = String(dbSlug || "").trim();
    try {
      const dbRow = await env.DB.prepare(
        "SELECT label FROM inventory_databases WHERE slug = ?"
      ).bind(source).first();
      if (dbRow && dbRow.label) source = String(dbRow.label);
    } catch (_) { /* database label unavailable */ }
    return await reconcileSpoilageStockFromInventory(env, {
      upc, shelf: finalRow.shelf_stock, backstock: finalRow.back_stock,
      sourceDb: source, auth, create: create === true,
    });
  } catch (err) {
    console.error("spoilage stock mirror failed:", err && err.stack ? err.stack : err);
    return { ok: false, changed: false, error: String(err && err.message ? err.message : err) };
  }
}

const TEXT_FIELDS = [
  "title", "brand", "vendor", "description", "category", "gpc_category",
  "size", "image_url", "allergens", "ingredients", "nutriments",
];
const PRICE_FIELDS = ["srp", "cost"];
const QTY_FIELDS = ["shelf_stock", "back_stock", "quantity_on_hand"];
const FLAG_FIELDS = ["discontinued", "manually_populated"];
const STOCK_EDITABLE_FIELDS = new Set(["quantity_on_hand", "shelf_stock", "back_stock"]);
const EDITABLE_FIELDS = [
  ...TEXT_FIELDS, ...PRICE_FIELDS, ...QTY_FIELDS, ...FLAG_FIELDS,
];
const MAX_QTY = 100000000;

function toFlag(value) {
  if (value === true || value === 1 || value === "1") return 1;
  const s = String(value ?? "").trim().toLowerCase();
  return (s === "1" || s === "true" || s === "yes" || s === "on") ? 1 : 0;
}

function parseFlagInput(value) {
  if (value === true || value === false || value === 1 || value === 0) {
    return value ? 1 : 0;
  }
  if (value === null || value === undefined) return 0;
  const s = String(value).trim().toLowerCase();
  if (["1", "true", "yes", "on"].includes(s)) return 1;
  if (["", "0", "false", "no", "off"].includes(s)) return 0;
  return null;
}

function historyValue(value, field = "") {
  if (FLAG_FIELDS.includes(field)) return toFlag(value) ? "yes" : "no";
  if (value === null || value === undefined || value === "") return "—";
  const s = String(value);
  return s.length > 32 ? `${s.slice(0, 29)}…` : s;
}

function inventoryChangeMap(beforeRow, afterRow, fields = EDITABLE_FIELDS) {
  const changes = {};
  for (const field of fields) {
    const before = beforeRow ? beforeRow[field] : null;
    const after = afterRow ? afterRow[field] : null;
    if (!valuesEqual(field, before ?? "", after ?? "")) {
      changes[field] = { before, after };
    }
  }
  return changes;
}

function inventorySummary(kind, beforeRow, afterRow, changes, upc) {
  const title = (afterRow && afterRow.title) || (beforeRow && beforeRow.title) || upc;
  const changed = Object.entries(changes || {});
  const bits = changed.slice(0, 4).map(([field, c]) =>
    `${fieldLabel(field)} ${historyValue(c.before, field)} → ${historyValue(c.after, field)}`);
  if (!beforeRow) {
    return `Added product ${title} (UPC ${upc})` +
      (afterRow ? ` · qty ${afterRow.quantity_on_hand}` : "") +
      (changed.length ? ` · ${bits.join(", ")}` : "");
  }
  if (!afterRow) {
    return `Deleted product ${title} (UPC ${upc})` +
      (beforeRow ? ` · qty ${beforeRow.quantity_on_hand}` : "");
  }
  return `${kind === "quantity" ? "Quantity" : (kind === "scan" ? "Scan" : "Edit")} · ${title} (UPC ${upc})` +
    (bits.length ? ` — ${bits.join(", ")}` : "");
}

async function recordInventoryEdit(env, { dbSlug, auth, action, upc, before, after, changes, kind }) {
  await recordEdit(env, {
    app: "inventory",
    scope: dbSlug,
    auth,
    action,
    target: upc,
    summary: inventorySummary(kind || action, before, after, changes, upc),
    before,
    after,
    changes,
  });
}

function normalizeRestoreProduct(payload, dbSlug, upc, existing) {
  const src = payload && typeof payload === "object" ? payload : {};
  const out = {};
  const textFields = [...TEXT_FIELDS, "lookup_status", "lookup_sources",
    "last_scanned_at", "created_at", "created_by", "updated_by"];
  for (const field of textFields) {
    if (field in src) out[field] = src[field] === null || src[field] === undefined ? "" : String(src[field]);
  }
  for (const field of PRICE_FIELDS) {
    if (!(field in src)) continue;
    const raw = src[field];
    if (raw === null || raw === undefined || String(raw).trim() === "") out[field] = null;
    else {
      const n = Number(raw);
      if (!Number.isFinite(n) || n < 0) throw new Error(`${field} must be a nonnegative number.`);
      out[field] = n;
    }
  }
  for (const field of QTY_FIELDS) {
    if (!(field in src)) continue;
    const raw = String(src[field] ?? "").trim();
    if (!/^-?\d+$/.test(raw || "0")) throw new Error(`${field} must be a whole number.`);
    const q = Number(raw || 0);
    if (!Number.isSafeInteger(q) || q < -MAX_QTY || q > MAX_QTY) throw new Error(`${field} is out of range.`);
    out[field] = q;
  }
  for (const field of FLAG_FIELDS) {
    if (!(field in src)) continue;
    const flag = parseFlagInput(src[field]);
    if (flag === null) throw new Error(`${field} must be yes or no.`);
    out[field] = flag;
  }
  if ("field_updates" in src) {
    const fu = src.field_updates;
    out.field_updates = typeof fu === "string" ? fu : JSON.stringify(fu && typeof fu === "object" ? fu : {});
  } else if (existing && existing.field_updates !== undefined) {
    out.field_updates = existing.field_updates;
  }
  out.lookup_status = out.lookup_status === "found" ? "found" : (out.lookup_status || "not_found");
  // Fill defaults needed for a fresh row.
  const defaults = {
    ...Object.fromEntries(TEXT_FIELDS.map((f) => [f, ""])),
    srp: null, cost: null,
    shelf_stock: 0, back_stock: 0, discontinued: 0, manually_populated: 0,
    quantity_on_hand: 0,
    lookup_status: "not_found", lookup_sources: "",
    last_scanned_at: "", created_at: nowIso(), created_by: "",
    updated_by: "", field_updates: "{}",
  };
  const merged = { ...defaults, ...(existing ? {} : {}), ...out };
  if (existing) {
    // Preserve existing values for fields absent from the restore snapshot.
    for (const key of Object.keys(defaults)) {
      if (!(key in src) && existing[key] !== undefined) merged[key] = existing[key];
    }
    if (!("field_updates" in src) && existing.field_updates !== undefined) merged.field_updates = existing.field_updates;
  }
  return merged;
}

function infoUpdateSets(info, source, now, rev, existingRow = null, actor = "Online lookup") {
  const sets = [];
  const params = [];
  const updates = {};
  for (const f of TEXT_FIELDS) {
    const v = info ? info[f] : "";
    if (v) { sets.push(`${f} = ?`); params.push(String(v)); updates[f] = String(v); }
  }
  for (const f of PRICE_FIELDS) {
    const v = info ? info[f] : null;
    if (v !== null && v !== undefined && Number.isFinite(Number(v))) {
      sets.push(`${f} = ?`); params.push(Number(v)); updates[f] = Number(v);
    }
  }
  if (existingRow) {
    const changed = changedUpdateFields(existingRow, updates);
    if (changed.length) {
      sets.push("field_updates = ?");
      params.push(mergeFieldMeta(existingRow.field_updates, changed, actor, now, rev));
    }
  }
  sets.push("lookup_status = ?"); params.push("found");
  sets.push("lookup_sources = ?"); params.push(source || "");
  sets.push("updated_at = ?"); params.push(now);
  sets.push("rev = ?"); params.push(rev);
  return { sets, params };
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

function scanConflict(message, row, dbSlug, upc, baseRev) {
  return json({
    error: "conflict",
    message,
    product: mapProduct(row),
    conflict: {
      db_slug: dbSlug, upc, expected_rev: baseRev,
      current_rev: Number(row.rev || 0),
      updated_by: row.updated_by || "",
      updated_at: row.updated_at || "",
    },
  }, 409);
}

export async function handleScan(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const role = auth ? auth.role : "admin";
  const auditMode = body.audit === true;
  const force = body.force === true;
  if (role === "readonly" && (!auditMode || force)) {
    return apiError("forbidden", "Read-only users can only read/export (audit product catalog mode is the sole write exception).", 403);
  }
  if (auditMode) {
    if (!hasPermission(auth, "canAuditCatalog")) {
      return apiError("forbidden", "Your account does not have permission to run catalog audits.", 403);
    }
  } else if (!hasPermission(auth, "canWriteInventory")) {
    return apiError("forbidden", "Your account does not have permission to add or count inventory stock.", 403);
  }
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);

  const dbSlug = String(body.db || "").trim();
  const upc = String(body.upc || "").trim();
  const db = await getDatabase(env, dbSlug);
  if (!db) return apiError("not_found", "Database not found.", 404);
  if (!canAccessAisle(auth, dbSlug, auditMode ? "read" : "write")) {
    return apiError("forbidden", "You do not have write access to this aisle database.", 403);
  }
  if (!/^\d{4,24}$/.test(upc)) {
    return apiError("bad_upc", "UPC/EAN must be 4-24 digits.", 400);
  }
  let delta = 1;
  if (body.quantity_delta !== undefined) {
    delta = Number(body.quantity_delta);
    if (!Number.isInteger(delta) || delta < 1 || delta > 100000) {
      return apiError("bad_input", "Invalid quantity delta.", 400);
    }
  }
  const hasBaseRev = body.base_rev !== undefined && body.base_rev !== null && body.base_rev !== "";
  let baseRev = 0;
  if (hasBaseRev) {
    baseRev = Number(body.base_rev);
    if (!Number.isInteger(baseRev) || baseRev < 0) {
      return apiError("bad_input", "Invalid base revision.", 400);
    }
  }
  const existing = await env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
  ).bind(dbSlug, upc).first();
  const beforeActive = existing && Number(existing.deleted || 0) === 0 ? existing : null;
  if (!beforeActive && !hasPermission(auth, "canCreateProducts")) {
    return apiError("forbidden", "Your account does not have permission to create new products.", 403);
  }

  // Optimistic concurrency: clients send the rev they last saw (0 for a UPC
  // they don't know yet). If another employee added/edited the row in the
  // meantime, return 409 with the current product so the client can prompt:
  // "edited/added elsewhere" -> force this add/edit or keep existing data.
  if (hasBaseRev && !force && existing && Number(existing.deleted || 0) === 0) {
    const currentRev = Number(existing.rev || 0);
    if (currentRev !== baseRev) {
      const who = existing.updated_by ? ` by ${existing.updated_by}` : "";
      const msg = `${upc} was already added/edited${who} on another device.`;
      await notifyEditConflict(env, { auth, other: existing.updated_by || "", dbSlug, upc, message: msg });
      return scanConflict(msg, existing, dbSlug, upc, baseRev);
    }
  }
  if (auditMode && !force && existing && Number(existing.deleted || 0) === 0) {
    // Audit product catalog mode: existing active UPCs are ignored completely (no
    // quantity change, no timestamp bump, no lookup).
    const resp = {
      product: mapProduct(existing),
      lookup: { queued: false, attempted: false, found: existing.lookup_status === "found", source: "", had_error: false },
      audit: { ignored: true, added: false },
    };
    await rememberOp(env, opId, resp);
    return json(resp);
  }

  const actor = actorLabel(auth);
  const now = nowIso();
  const rev = await nextRev(env);
  const cols = ["db_slug", "upc", ...TEXT_FIELDS, ...PRICE_FIELDS, ...QTY_FIELDS,
    "lookup_status", "lookup_sources",
    "last_scanned_at", "created_at", "updated_at",
    "created_by", "updated_by", "rev", "deleted"];
  const placeholders = cols.map(() => "?").join(", ");
  const values = [
    dbSlug, upc, ...Array(TEXT_FIELDS.length).fill(""),
    null, null, delta, 0, delta,
    "not_found", "",
    now, now, now, actor, actor, rev, 0,
  ];
  const auditConditional = auditMode && !force;
  if (auditConditional) {
    // Add only when absent or previously deleted; an active row appearing
    // concurrently leaves it untouched and reports audit-ignored.
    const up = await env.DB.prepare(
      `INSERT INTO inventory_products (${cols.join(", ")}) VALUES (${placeholders})
       ON CONFLICT(db_slug, upc) DO UPDATE SET
         quantity_on_hand = excluded.quantity_on_hand,
         shelf_stock = excluded.shelf_stock,
         back_stock = excluded.back_stock,
         last_scanned_at = excluded.last_scanned_at,
         updated_at = excluded.updated_at,
         created_by = CASE WHEN inventory_products.deleted = 1 THEN excluded.created_by ELSE inventory_products.created_by END,
         updated_by = excluded.updated_by,
         rev = MAX(inventory_products.rev + 1, excluded.rev),
         deleted = 0
       WHERE inventory_products.deleted = 1`
    ).bind(...values).run();
    if (!Number(up.meta?.changes || 0)) {
      const rowNow = await env.DB.prepare(
        "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
      ).bind(dbSlug, upc).first();
      const resp = {
        product: mapProduct(rowNow),
        lookup: { queued: false, attempted: false, found: rowNow && rowNow.lookup_status === "found", source: "", had_error: false },
        audit: { ignored: true, added: false },
      };
      await rememberOp(env, opId, resp);
      return json(resp);
    }
  } else {
    await env.DB.prepare(
      `INSERT INTO inventory_products (${cols.join(", ")}) VALUES (${placeholders})
       ON CONFLICT(db_slug, upc) DO UPDATE SET
         quantity_on_hand = CASE WHEN inventory_products.deleted = 1 THEN excluded.quantity_on_hand ELSE inventory_products.quantity_on_hand + excluded.quantity_on_hand END,
         shelf_stock = CASE WHEN inventory_products.deleted = 1 THEN excluded.shelf_stock ELSE inventory_products.shelf_stock + excluded.shelf_stock END,
         back_stock = CASE WHEN inventory_products.deleted = 1 THEN excluded.back_stock ELSE inventory_products.back_stock END,
         last_scanned_at = excluded.last_scanned_at,
         updated_at = excluded.updated_at,
         created_by = CASE WHEN inventory_products.deleted = 1 THEN excluded.created_by ELSE inventory_products.created_by END,
         updated_by = excluded.updated_by,
         rev = MAX(inventory_products.rev + 1, excluded.rev),
         deleted = 0`
    ).bind(...values).run();
  }

  const finalRow = await env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
  ).bind(dbSlug, upc).first();
  if (finalRow && Number(finalRow.rev || 0) > rev) {
    await ensureSyncRev(env, finalRow.rev);
  }
  if (finalRow) {
    const action = auditMode && !force ? "audit-scan" : (force ? "scan-forced" : "scan");
    const changes = beforeActive
      ? inventoryChangeMap(beforeActive, finalRow, QTY_FIELDS) : {};
    if (!beforeActive || Object.keys(changes).length) {
      await recordInventoryEdit(env, {
        dbSlug, auth, action, upc, before: beforeActive, after: finalRow,
        changes, kind: "scan",
      });
    }
  }
  const needLookup = !finalRow || finalRow.lookup_status !== "found";
  const lookup = { queued: false, attempted: false, found: false, source: "", had_error: false };
  if (needLookup) {
    const qres = await env.DB.prepare(
      `INSERT OR IGNORE INTO inventory_lookup_queue
         (db_slug, upc, state, queued_at) VALUES (?, ?, 'queued', ?)`
    ).bind(dbSlug, upc, now).run();
    lookup.queued = true;
    if (Number(qres.meta?.changes || 0) > 0) lookup.enqueued = true;
  }
  await logActivity(env, auth, auditMode && !force ? "audit-scan" : (force ? "scan-forced" : "scan"), {
    db_slug: dbSlug, target: upc,
    detail: `scanned ${upc} (qty ${finalRow ? finalRow.quantity_on_hand : delta})`,
  });
  const spoilageSync = await mirrorSpoilageStockFromInventory(
    env, auth, dbSlug, upc, finalRow, false);
  const resp = { product: mapProduct(finalRow), lookup };
  if (spoilageSync) resp.spoilage = spoilageSync;
  if (auditMode) resp.audit = { ignored: false, added: true, forced: force };
  await rememberOp(env, opId, resp);
  return json(resp);
}

const BULK_QTY_MAX = 60;

async function runPreparedBatch(env, stmts, size = 80) {
  for (let i = 0; i < stmts.length; i += size) {
    await env.DB.batch(stmts.slice(i, i + size));
  }
}

// Bulk absolute-quantity apply used by desktop outbox batching. Each item is
// independent: conflicts / missing rows are reported per product so the
// desktop can adopt cloud values or drop the matching queued op, while the
// rest of the batch still applies atomically in one SQL batch.
export async function handleCreateProduct(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const role = auth ? auth.role : "admin";
  if (role === "readonly") {
    return apiError("forbidden", "Read-only users cannot add products.", 403);
  }
  if (!hasPermission(auth, "canCreateProducts") || !hasPermission(auth, "canWriteInventory")) {
    return apiError("forbidden", "Your account does not have permission to create new products.", 403);
  }
  const dbSlug = String(body.db || "").trim();
  const upc = String(body.upc || "").trim();
  if (!/^[0-9]{4,24}$/.test(upc)) {
    return apiError("bad_upc", "UPC/EAN must be 4-24 digits.", 400);
  }
  const db = await getDatabase(env, dbSlug);
  if (!db) return apiError("not_found", "Database not found.", 404);
  if (!canAccessAisle(auth, dbSlug, "write")) {
    return apiError("forbidden", "You do not have write access to this aisle database.", 403);
  }
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);

  const existing = await env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
  ).bind(dbSlug, upc).first();
  if (existing && Number(existing.deleted || 0) === 0) {
    return json({
      error: "duplicate",
      message: `UPC ${upc} is already in '${db.label || db.slug}'.`,
    }, 409);
  }

  const cats = await loadCategories(env);
  const updates = {};
  for (const key of TEXT_FIELDS) {
    let value = body[key] === null || body[key] === undefined ? "" : String(body[key]).trim();
    if (key === "category" && value) {
      const match = cats.find((c) => c.toLowerCase() === value.toLowerCase());
      if (!match) return apiError("bad_input", "Choose a category from the preset list.", 400);
      value = match;
    }
    updates[key] = value;
  }
  for (const key of PRICE_FIELDS) {
    const raw = body[key];
    if (raw === null || raw === undefined || String(raw).trim() === "") {
      updates[key] = null;
    } else {
      const n = Number(raw);
      const label = key === "srp" ? "SRP" : "Cost";
      if (!Number.isFinite(n)) return apiError("bad_input", `${label} must be a number.`, 400);
      if (n < 0) return apiError("bad_input", `${label} cannot be negative.`, 400);
      updates[key] = n;
    }
  }
  for (const key of QTY_FIELDS) {
    const raw = body[key];
    const blank = raw === null || raw === undefined || String(raw).trim() === "";
    const label = key === "quantity_on_hand" ? "Quantity on hand"
      : (key === "shelf_stock" ? "Shelf stock" : "Back stock");
    if (blank) {
      updates[key] = null;
      continue;
    }
    const s = String(raw).trim();
    if (!/^-?[0-9]+$/.test(s)) return apiError("bad_input", `${label} must be a whole number.`, 400);
    const n = Number(s);
    if (!Number.isSafeInteger(n) || n < -MAX_QTY || n > MAX_QTY) {
      return apiError("bad_input", `${label} is out of range.`, 400);
    }
    updates[key] = n;
  }
  for (const key of FLAG_FIELDS) {
    const flag = parseFlagInput(body[key]);
    if (flag === null) {
      const label = key === "discontinued" ? "Discontinued" : "Manually populated";
      return apiError("bad_input", `${label} must be yes or no.`, 400);
    }
    updates[key] = flag;
  }
  const qty = updates.quantity_on_hand === null ? 0 : updates.quantity_on_hand;
  const shelf = updates.shelf_stock === null ? qty : updates.shelf_stock;
  const back = updates.back_stock === null ? 0 : updates.back_stock;
  updates.quantity_on_hand = qty;
  updates.shelf_stock = shelf;
  updates.back_stock = back;
  const lookupStatus = updates.title ? "found" : "not_found";

  const actor = actorLabel(auth);
  const now = nowIso();
  const rev = await nextRev(env);
  const cols = ["db_slug", "upc", ...TEXT_FIELDS, ...PRICE_FIELDS, ...QTY_FIELDS,
    "lookup_status", "lookup_sources", "last_scanned_at", "created_at", "updated_at",
    "created_by", "updated_by", "rev", "deleted"];
  const values = [
    dbSlug, upc,
    ...TEXT_FIELDS.map((k) => updates[k]),
    ...PRICE_FIELDS.map((k) => updates[k]),
    shelf, back, qty,
    lookupStatus, "", now, now, now, actor, actor, rev, 0,
  ];
  const placeholders = cols.map(() => "?").join(", ");
  const updateSets = cols.filter((c) => c !== "db_slug" && c !== "upc")
    .map((c) => `${c} = excluded.${c}`).join(", ");
  const res = await env.DB.prepare(
    `INSERT INTO inventory_products (${cols.join(", ")}) VALUES (${placeholders})
     ON CONFLICT(db_slug, upc) DO UPDATE SET
       ${updateSets},
       rev = MAX(inventory_products.rev + 1, excluded.rev),
       deleted = 0
     WHERE inventory_products.deleted = 1`
  ).bind(...values).run();
  if (!Number(res.meta?.changes || 0)) {
    const rowNow = await getProductRow(env, dbSlug, upc);
    return json({
      error: "duplicate",
      message: `UPC ${upc} is already in '${db.label || db.slug}'.`,
      product: rowNow ? mapProduct(rowNow) : null,
    }, 409);
  }
  const finalRow = await env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
  ).bind(dbSlug, upc).first();
  if (finalRow && Number(finalRow.rev || 0) > rev) {
    await ensureSyncRev(env, finalRow.rev);
  }
  if (finalRow) {
    const changes = inventoryChangeMap(null, finalRow);
    await recordInventoryEdit(env, {
      dbSlug, auth, action: "manual-add", upc, before: null, after: finalRow,
      changes, kind: "edit",
    });
    await logActivity(env, auth, "manual-add", {
      db_slug: dbSlug, target: upc,
      detail: `added product ${upc} manually (qty ${finalRow.quantity_on_hand})`,
    });
    await mirrorSpoilageStockFromInventory(env, auth, dbSlug, upc, finalRow, false);
  }
  if (finalRow && finalRow.lookup_status !== "found") {
    try {
      await env.DB.prepare(
        `INSERT OR IGNORE INTO inventory_lookup_queue
           (db_slug, upc, state, queued_at) VALUES (?, ?, 'queued', ?)`
      ).bind(dbSlug, upc, now).run();
    } catch (_) { /* queue table may not exist in legacy test stubs */ }
  }
  const resp = { product: mapProduct(finalRow), lookup: { queued: !!(finalRow && finalRow.lookup_status !== "found") } };
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleBulkQuantityBatch(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const role = auth ? auth.role : "admin";
  if (role === "readonly") {
    return apiError("forbidden", "Read-only users cannot edit.", 403);
  }
  if (!hasPermission(auth, "canWriteInventory")) {
    return apiError("forbidden", "Your account does not have permission to edit inventory stock.", 403);
  }
  const rawItems = Array.isArray(body.items) ? body.items : [];
  if (!rawItems.length) return apiError("bad_input", "No products in batch.", 400);
  if (rawItems.length > BULK_QTY_MAX) {
    return apiError("bad_input", `At most ${BULK_QTY_MAX} products per bulk quantity batch.`, 400);
  }
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);

  const actor = actorLabel(auth);
  const now = nowIso();
  const results = new Array(rawItems.length).fill(null);
  const prepared = [];
  for (let i = 0; i < rawItems.length; i += 1) {
    const raw = rawItems[i] && typeof rawItems[i] === "object" ? rawItems[i] : {};
    const dbSlug = String(raw.db_slug || raw.db || "").trim();
    const upc = String(raw.upc || "").trim();
    if (!dbSlug || !/^\d{4,24}$/.test(upc)) {
      results[i] = { db_slug: dbSlug, upc, status: "rejected", error: "bad_input", message: "Invalid database or UPC." };
      continue;
    }
    if (!canAccessAisle(auth, dbSlug, "write")) {
      results[i] = { db_slug: dbSlug, upc, status: "rejected", error: "forbidden", message: "You do not have write access to this aisle database." };
      continue;
    }
    const updates = {};
    let bad = "";
    for (const key of QTY_FIELDS) {
      if (!(key in raw)) {
        if (key === "quantity_on_hand") { bad = "Quantity on hand is required."; break; }
        continue;
      }
      const qraw = String(raw[key] ?? "").trim();
      if (qraw === "" && key !== "quantity_on_hand") { updates[key] = 0; continue; }
      if (!/^-?\d+$/.test(qraw)) { bad = `${fieldLabel(key)} must be a whole number.`; break; }
      const q = Number(qraw);
      if (!Number.isSafeInteger(q) || q < -MAX_QTY || q > MAX_QTY) { bad = `${fieldLabel(key)} is out of range.`; break; }
      updates[key] = q;
    }
    if (bad) {
      results[i] = { db_slug: dbSlug, upc, status: "rejected", error: "bad_input", message: bad };
      continue;
    }
    const baseFields = raw.base_fields && typeof raw.base_fields === "object" && !Array.isArray(raw.base_fields)
      ? raw.base_fields : null;
    prepared.push({ idx: i, dbSlug, upc, updates, baseFields });
  }

  let spoilageResults = null;
  if (prepared.length) {
    const selects = prepared.map((it) => env.DB.prepare(
      "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ? AND deleted = 0"
    ).bind(it.dbSlug, it.upc));
    const selectOut = await env.DB.batch(selects);
    const rows = selectOut.map((r) => (r && r.results && r.results[0]) ? r.results[0] : null);
    const plans = [];
    for (let j = 0; j < prepared.length; j += 1) {
      const it = prepared[j];
      const row = rows[j];
      if (!row) {
        results[it.idx] = { db_slug: it.dbSlug, upc: it.upc, status: "not_found", error: "not_found", message: "Product not found." };
        continue;
      }
      let denied = "";
      for (const key of QTY_FIELDS) {
        if (!(key in it.updates)) continue;
        const oldVal = Number(row[key] ?? 0);
        const newVal = Number(it.updates[key]);
        if (newVal < oldVal && !hasPermission(auth, "canRemoveStock")) denied = "Your account does not have permission to remove stock.";
        if (key === "quantity_on_hand" && newVal === 0 && oldVal !== 0
            && !hasPermission(auth, "canResetStock")) denied = "Your account does not have permission to reset stock.";
      }
      if (denied) {
        results[it.idx] = { db_slug: it.dbSlug, upc: it.upc, status: "rejected", error: "forbidden", message: denied };
        continue;
      }
      const meta = parseFieldMeta(row.field_updates);
      if (it.baseFields) {
        const conflicts = detectFieldConflicts({
          updates: it.updates, baseFields: it.baseFields, existing: row, meta,
          fallbackActor: row.updated_by || "", fallbackAt: row.updated_at || "",
        });
        if (conflicts.length) {
          const labels = conflicts.map((c) =>
            `${c.label} (yours ${JSON.stringify(c.base_value)}, now ${JSON.stringify(c.current_value)}` +
            `${c.updated_by ? ` by ${c.updated_by}` : ""})`).join("; ");
          const first = conflicts[0];
          const who = first.updated_by || row.updated_by || "";
          const msg = `${it.upc}: ${conflicts.length} field(s) changed on another device — ${labels}.`;
          await notifyEditConflict(env, { auth, other: who, dbSlug: it.dbSlug, upc: it.upc, message: msg });
          results[it.idx] = {
            db_slug: it.dbSlug, upc: it.upc, status: "conflict", message: msg,
            product: mapProduct(row), conflicts,
            conflict: {
              db_slug: it.dbSlug, upc: it.upc, current_rev: Number(row.rev || 0),
              updated_by: who, updated_at: first.updated_at || row.updated_at || "",
            },
          };
          continue;
        }
      }
      const changed = changedUpdateFields(row, it.updates);
      if (!changed.length) {
        results[it.idx] = { db_slug: it.dbSlug, upc: it.upc, status: "unchanged", product: mapProduct(row) };
        continue;
      }
      plans.push({ it, row, changed });
    }
    if (plans.length) {
      const rev = await nextRev(env);
      const stmts = [];
      for (const plan of plans) {
        const { it, row, changed } = plan;
        const fieldUpdates = mergeFieldMeta(row.field_updates, changed, actor, now, rev);
        const write = { ...it.updates, updated_at: now, updated_by: actor, rev, field_updates: fieldUpdates };
        const sets = Object.keys(write).map((k) => `${k} = ?`).join(", ");
        plan.finalRow = { ...row, ...write };
        stmts.push(env.DB.prepare(
          `UPDATE inventory_products SET ${sets} WHERE db_slug = ? AND upc = ? AND deleted = 0 AND rev = ?`
        ).bind(...Object.values(write), it.dbSlug, it.upc, Number(row.rev || 0)));
      }
      const updatedOut = await env.DB.batch(stmts);
      const okPlans = [];
      for (let k = 0; k < plans.length; k += 1) {
        const plan = plans[k];
        const { it } = plan;
        if (Number(updatedOut[k] && updatedOut[k].meta && updatedOut[k].meta.changes || 0) > 0) {
          okPlans.push(plan);
          results[it.idx] = { db_slug: it.dbSlug, upc: it.upc, status: "updated", product: mapProduct(plan.finalRow) };
          continue;
        }
        const latest = await getProductRow(env, it.dbSlug, it.upc);
        if (!latest) {
          results[it.idx] = { db_slug: it.dbSlug, upc: it.upc, status: "not_found", error: "not_found", message: "Product not found." };
        } else {
          const msg = `${it.upc} changed on another device while saving — reload and try again.`;
          await notifyEditConflict(env, { auth, other: latest.updated_by || "", dbSlug: it.dbSlug, upc: it.upc, message: msg });
          results[it.idx] = {
            db_slug: it.dbSlug, upc: it.upc, status: "conflict", message: msg,
            product: mapProduct(latest),
            conflict: {
              db_slug: it.dbSlug, upc: it.upc, current_rev: Number(latest.rev || 0),
              updated_by: latest.updated_by || "", updated_at: latest.updated_at || "",
            },
          };
        }
      }
      if (okPlans.length) {
        try {
          const username = historyUsername(auth);
          const historyStmts = [];
          const activityStmts = [];
          const scopes = new Set();
          for (const plan of okPlans) {
            const { it, row, finalRow, changed } = plan;
            const changes = {};
            for (const field of changed) {
              changes[field] = { before: row ? row[field] : null, after: finalRow ? finalRow[field] : null };
            }
            const summaryText = inventorySummary("quantity", row, finalRow, changes, it.upc);
            historyStmts.push(env.DB.prepare(
              `INSERT INTO edit_history
                 (app, scope, username, actor, action, target, summary,
                  before_json, after_json, changes_json, created_at)
               VALUES ('inventory', ?, ?, ?, 'quantity', ?, ?, ?, ?, ?, ?)`
            ).bind(
              String(it.dbSlug || ""), username, actor.slice(0, 80),
              String(it.upc).slice(0, 120), summaryText.slice(0, 400),
              row ? JSON.stringify(row) : "", finalRow ? JSON.stringify(finalRow) : "",
              JSON.stringify(changes || {}), now,
            ));
            scopes.add(String(it.dbSlug || ""));
            activityStmts.push(env.DB.prepare(
              `INSERT INTO activity_log (at, actor, actor_role, device, action, db_slug, target, detail)
               VALUES (?, ?, ?, ?, 'amend-quantity', ?, ?, ?)`
            ).bind(
              now, actor.slice(0, 80), String((auth && auth.role) || "").slice(0, 20),
              String((auth && auth.device) || "").slice(0, 48),
              String(it.dbSlug || "").slice(0, 120), String(it.upc).slice(0, 200),
              (`quantity → ${finalRow ? finalRow.quantity_on_hand : ""}`).slice(0, 500),
            ));
          }
          await runPreparedBatch(env, historyStmts);
          const cleanups = [...scopes].map((scope) => env.DB.prepare(
            `DELETE FROM edit_history
              WHERE app = 'inventory' AND scope = ? AND username = ?
                AND id NOT IN (
                  SELECT id FROM edit_history
                   WHERE app = 'inventory' AND scope = ? AND username = ?
                   ORDER BY id DESC LIMIT ?
                )`
          ).bind(scope, username, scope, username, HISTORY_KEEP_PER_USER));
          await runPreparedBatch(env, cleanups);
          await runPreparedBatch(env, activityStmts);
        } catch (err) {
          // History/activity must never fail the successful stock update.
          console.error("bulk quantity history failed:", err && err.stack ? err.stack : err);
        }
        const spill = [];
        for (const plan of okPlans) {
          const sync = await mirrorSpoilageStockFromInventory(
            env, auth, plan.it.dbSlug, plan.it.upc, plan.finalRow, false);
          if (sync && (sync.changed || sync.ok === false)) {
            spill.push({ upc: plan.it.upc, db_slug: plan.it.dbSlug, ...sync });
          }
        }
        if (spill.length) spoilageResults = spill;
      }
    }
  }

  const resp = { ok: true, results };
  if (spoilageResults) resp.spoilage = spoilageResults;
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleUpdateProduct(request, env, upc, url, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const role = auth ? auth.role : "admin";
  if (role === "readonly") {
    return apiError("forbidden", "Read-only users cannot edit.", 403);
  }
  const suppliedEditable = EDITABLE_FIELDS.filter((key) => key in body);
  const hasStockFields = suppliedEditable.some((key) => QTY_FIELDS.includes(key));
  const hasMetaFields = suppliedEditable.some((key) => !QTY_FIELDS.includes(key));
  if (hasMetaFields && !hasPermission(auth, "canEditProductMetadata")) {
    return apiError("forbidden", "Your account does not have permission to edit product metadata.", 403);
  }
  if (hasStockFields && !(hasPermission(auth, "canWriteInventory")
      || hasPermission(auth, "canAmendInventory") || hasPermission(auth, "canResetStock"))) {
    return apiError("forbidden", "Your account does not have permission to edit inventory stock.", 403);
  }
  if (role === "staff" && hasMetaFields && !hasPermission(auth, "canEditProductMetadata")) {
    return apiError("forbidden", "Staff can amend inventory quantities only (quantity on hand, shelf stock, back stock), not product metadata.", 403);
  }
  const dbSlug = url.searchParams.get("db") || body.db || "";
  if (!canAccessAisle(auth, dbSlug, "write")) {
    return apiError("forbidden", "You do not have write access to this aisle database.", 403);
  }
  let existing = await getProductRow(env, dbSlug, upc);
  if (!existing) return apiError("not_found", "Product not found.", 404);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);

  const force = body.force === true;
  const hasBaseRev = body.base_rev !== undefined && body.base_rev !== null && body.base_rev !== "";
  let baseRev = 0;
  if (hasBaseRev) {
    baseRev = Number(body.base_rev);
    if (!Number.isInteger(baseRev) || baseRev < 0) {
      return apiError("bad_input", "Invalid base revision.", 400);
    }
  }
  const baseFields = body.base_fields && typeof body.base_fields === "object" && !Array.isArray(body.base_fields)
    ? body.base_fields : null;

  const cats = await loadCategories(env);
  const updates = {};
  for (const key of EDITABLE_FIELDS) {
    if (!(key in body)) continue;
    if (PRICE_FIELDS.includes(key)) {
      const raw = body[key];
      if (raw === null || raw === undefined || String(raw).trim() === "") {
        updates[key] = null;
      } else {
        const n = Number(raw);
        const label = key === "srp" ? "SRP" : "Cost";
        if (!Number.isFinite(n)) {
          return apiError("bad_input", `${label} must be a number.`, 400);
        }
        if (n < 0) return apiError("bad_input", `${label} cannot be negative.`, 400);
        updates[key] = n;
      }
    } else if (QTY_FIELDS.includes(key)) {
      const qraw = String(body[key] ?? "").trim();
      const label = key === "quantity_on_hand" ? "Quantity on hand"
        : (key === "shelf_stock" ? "Shelf stock" : "Back stock");
      if (qraw === "" && key !== "quantity_on_hand") {
        updates[key] = 0;
        continue;
      }
      if (!/^-?\d+$/.test(qraw)) {
        return apiError("bad_input", `${label} must be a whole number.`, 400);
      }
      const q = Number(qraw);
      if (!Number.isSafeInteger(q) || q < -100000000 || q > 100000000) {
        return apiError("bad_input", `${label} is out of range.`, 400);
      }
      updates[key] = q;
    } else if (FLAG_FIELDS.includes(key)) {
      const flag = parseFlagInput(body[key]);
      if (flag === null) {
        const label = key === "discontinued" ? "Discontinued" : "Manually populated";
        return apiError("bad_input", `${label} must be yes or no.`, 400);
      }
      updates[key] = flag;
    } else {
      let sv = body[key] === null || body[key] === undefined ? "" : String(body[key]);
      if (key === "category") {
        if (sv.trim()) {
          const match = cats.find((c) => c.toLowerCase() === sv.trim().toLowerCase());
          if (!match) return apiError("bad_input", "Choose a category from the preset list.", 400);
          sv = match;
        } else {
          sv = "";
        }
      }
      updates[key] = sv;
    }
  }
  if (!Object.keys(updates).length) return apiError("bad_input", "Nothing to update.", 400);
  const wantsAudit = body.inventory_audit === true || body.audit_inventory === true;
  if (wantsAudit && (!hasPermission(auth, "canAuditInventory") || !hasPermission(auth, "canResetStock"))) {
    return apiError("forbidden", "Your account needs Audit inventory and Reset/override stock permissions for an inventory audit.", 403);
  }
  for (const key of QTY_FIELDS) {
    if (!(key in updates)) continue;
    const oldVal = Number(existing[key] ?? 0);
    const newVal = Number(updates[key] ?? 0);
    if (newVal < oldVal && !hasPermission(auth, "canRemoveStock")) {
      return apiError("forbidden", "Your account does not have permission to remove stock.", 403);
    }
    if (key === "quantity_on_hand" && newVal === 0 && oldVal !== 0
        && !hasPermission(auth, "canResetStock")) {
      return apiError("forbidden", "Your account does not have permission to reset stock.", 403);
    }
  }

  const actor = actorLabel(auth);
  let finalRow = null;
  let applied = false;
  let appliedBefore = null;
  let appliedChanged = [];
  // Optimistic compare-and-swap retry: if another request writes this row
  // between our read and UPDATE, re-read and re-evaluate conflicts so
  // same-field edits get a prompt and different-field edits merge cleanly.
  for (let attempt = 0; attempt < 4; attempt += 1) {
    if (attempt > 0) {
      existing = await getProductRow(env, dbSlug, upc);
      if (!existing) return apiError("not_found", "Product not found.", 404);
    }
    const now = nowIso();
    const meta = parseFieldMeta(existing.field_updates);
    const currentRev = Number(existing.rev || 0);
    if (!force) {
      if (baseFields) {
        // Per-field concurrency: only fields the client edited whose current
        // stored value differs from the client's baseline conflict; unrelated
        // field edits elsewhere merge cleanly.
        const conflicts = detectFieldConflicts({
          updates, baseFields, existing, meta,
          fallbackActor: existing.updated_by || "",
          fallbackAt: existing.updated_at || "",
        });
        if (conflicts.length) {
          const labels = conflicts.map((c) =>
            `${c.label} (yours ${JSON.stringify(c.base_value)}, now ${JSON.stringify(c.current_value)}` +
            `${c.updated_by ? ` by ${c.updated_by}` : ""})`).join("; ");
          const first = conflicts[0];
          const who = first.updated_by || existing.updated_by || "";
          const conflictMessage = `${upc}: ${conflicts.length} field(s) changed on another device — ${labels}.`;
          await notifyEditConflict(env, { auth, other: who, dbSlug, upc, message: conflictMessage });
          return json({
            error: "conflict",
            message: conflictMessage,
            product: mapProduct(existing),
            conflicts,
            conflict: {
              db_slug: dbSlug, upc,
              expected_rev: hasBaseRev ? baseRev : currentRev,
              current_rev: currentRev,
              updated_by: who,
              updated_at: first.updated_at || existing.updated_at || "",
            },
          }, 409);
        }
      } else if (hasBaseRev && currentRev !== baseRev) {
        // Legacy whole-row revision check (older clients that omit base_fields).
        const who = existing.updated_by ? ` by ${existing.updated_by}` : "";
        const legacyMsg = `${upc} was edited${who} on another device.`;
        await notifyEditConflict(env, { auth, other: existing.updated_by || "", dbSlug, upc, message: legacyMsg });
        return json({
          error: "conflict",
          message: legacyMsg,
          product: mapProduct(existing),
          conflict: {
            db_slug: dbSlug, upc, expected_rev: baseRev, current_rev: currentRev,
            updated_by: existing.updated_by || "", updated_at: existing.updated_at || "",
          },
        }, 409);
      }
    }

    const rev = await nextRev(env);
    const changedFields = changedUpdateFields(existing, updates);
    const write = {
      ...updates,
      updated_at: now,
      updated_by: actor,
      rev,
      field_updates: mergeFieldMeta(existing.field_updates, changedFields, actor, now, rev),
    };
    const sets = Object.keys(write).map((k) => `${k} = ?`).join(", ");
    const res = await env.DB.prepare(
      `UPDATE inventory_products SET ${sets} WHERE db_slug = ? AND upc = ? AND deleted = 0 AND rev = ?`
    ).bind(...Object.values(write), dbSlug, upc, currentRev).run();
    if (Number(res.meta?.changes || 0) > 0) {
      finalRow = await env.DB.prepare(
        "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
      ).bind(dbSlug, upc).first();
      applied = true;
      appliedBefore = existing;
      appliedChanged = changedFields;
      break;
    }
  }
  if (!applied || !finalRow) {
    const latest = await getProductRow(env, dbSlug, upc);
    if (!latest) return apiError("not_found", "Product not found.", 404);
    const saveMsg = `${upc} changed on another device while saving — reload and try again.`;
    await notifyEditConflict(env, { auth, other: latest.updated_by || "", dbSlug, upc, message: saveMsg });
    return json({
      error: "conflict",
      message: saveMsg,
      product: mapProduct(latest),
      conflict: {
        db_slug: dbSlug, upc, expected_rev: baseRev,
        current_rev: Number(latest.rev || 0),
        updated_by: latest.updated_by || "", updated_at: latest.updated_at || "",
      },
    }, 409);
  }
  const action = suppliedEditable.length === 1 && suppliedEditable[0] === "quantity_on_hand"
    ? "amend-quantity" : "edit-product";
  const notices = (!force && hasBaseRev)
    ? otherFieldNotices(existing.field_updates, baseRev, suppliedEditable) : [];
  if (appliedChanged.length) {
    const changes = {};
    for (const field of appliedChanged) {
      changes[field] = { before: appliedBefore ? appliedBefore[field] : null, after: updates[field] };
    }
    const historyAction = appliedChanged.every((f) => QTY_FIELDS.includes(f)) ? "quantity" : "edit";
    await recordInventoryEdit(env, {
      dbSlug, auth, action: historyAction, upc,
      before: appliedBefore, after: finalRow, changes, kind: historyAction,
    });
  }
  const noticeText = notices.length
    ? ` · also changed elsewhere: ${notices.map((n) => `${n.label}${n.updated_by ? ` by ${n.updated_by}` : ""}`).join(", ")}`
    : "";
  await logActivity(env, auth, action, {
    db_slug: dbSlug, target: upc,
    detail: `${action === "amend-quantity" ? "quantity → " + updates.quantity_on_hand : "edited fields: " + suppliedEditable.join(", ")}${force ? " (forced)" : ""}${noticeText}`,
  });
  const forceSpoilageMirror = body.reconcile_spoilage === true;
  let spoilageSync = null;
  if (forceSpoilageMirror || appliedChanged.some((field) => QTY_FIELDS.includes(field))) {
    spoilageSync = await mirrorSpoilageStockFromInventory(
      env, auth, dbSlug, upc, finalRow, forceSpoilageMirror);
  }
  const resp = { product: mapProduct(finalRow) };
  if (notices.length) resp.notices = notices;
  if (spoilageSync) resp.spoilage = spoilageSync;
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleDeleteProduct(request, env, upc, url, auth = null) {
  const body = (await readJson(request)) || {};
  const dbSlug = url.searchParams.get("db") || body.db || "";
  if (!canAccessAisle(auth, dbSlug, "write")) {
    return apiError("forbidden", "You do not have write access to this aisle database.", 403);
  }
  const existing = await getProductRow(env, dbSlug, upc);
  if (!existing) return apiError("not_found", "Product not found.", 404);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const force = body.force === true;
  const hasBaseRev = body.base_rev !== undefined && body.base_rev !== null && body.base_rev !== "";
  if (hasBaseRev && !force) {
    const baseRev = Number(body.base_rev);
    if (!Number.isInteger(baseRev) || baseRev < 0) {
      return apiError("bad_input", "Invalid base revision.", 400);
    }
    const currentRev = Number(existing.rev || 0);
    if (currentRev !== baseRev) {
      const who = existing.updated_by ? ` by ${existing.updated_by}` : "";
      const delMsg = `${upc} was edited${who} on another device.`;
      await notifyEditConflict(env, { auth, other: existing.updated_by || "", dbSlug, upc, message: delMsg });
      return json({
        error: "conflict",
        message: delMsg,
        product: mapProduct(existing),
        conflict: {
          db_slug: dbSlug, upc, expected_rev: baseRev, current_rev: currentRev,
          updated_by: existing.updated_by || "", updated_at: existing.updated_at || "",
        },
      }, 409);
    }
  }
  let rev = await nextRev(env);
  let delRes = await env.DB.prepare(
    "UPDATE inventory_products SET deleted = 1, rev = ?, updated_at = ?, updated_by = ? WHERE db_slug = ? AND upc = ? AND deleted = 0 AND rev = ?"
  ).bind(rev, nowIso(), actorLabel(auth), dbSlug, upc, Number(existing.rev || 0)).run();
  if (Number(delRes.meta?.changes || 0) === 0 && force) {
    delRes = await env.DB.prepare(
      "UPDATE inventory_products SET deleted = 1, rev = ?, updated_at = ?, updated_by = ? WHERE db_slug = ? AND upc = ? AND deleted = 0"
    ).bind(rev, nowIso(), actorLabel(auth), dbSlug, upc).run();
  }
  if (Number(delRes.meta?.changes || 0) === 0) {
    const latest = await getProductRow(env, dbSlug, upc);
    if (!latest) return apiError("not_found", "Product not found.", 404);
    const delSaveMsg = `${upc} changed on another device while deleting — reload and try again.`;
    await notifyEditConflict(env, { auth, other: latest.updated_by || "", dbSlug, upc, message: delSaveMsg });
    return json({
      error: "conflict",
      message: delSaveMsg,
      product: mapProduct(latest),
      conflict: {
        db_slug: dbSlug, upc, expected_rev: Number(body.base_rev || 0),
        current_rev: Number(latest.rev || 0), updated_by: latest.updated_by || "",
        updated_at: latest.updated_at || "",
      },
    }, 409);
  }
  await env.DB.prepare(
    "DELETE FROM inventory_lookup_queue WHERE db_slug = ? AND upc = ?"
  ).bind(dbSlug, upc).run();
  await recordInventoryEdit(env, {
    dbSlug, auth, action: "delete", upc, before: existing, after: null,
    changes: {}, kind: "delete",
  });
  await logActivity(env, auth, "delete-product", {
    db_slug: dbSlug, target: upc, detail: `deleted product ${existing.title || upc}${force ? " (forced)" : ""}`,
  });
  const resp = { ok: true, db_slug: dbSlug, upc };
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleRelookup(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const dbSlug = String(body.db || "").trim();
  const upc = String(body.upc || "").trim();
  if (!canAccessAisle(auth, dbSlug, "write")) {
    return apiError("forbidden", "You do not have write access to this aisle database.", 403);
  }
  const existing = await getProductRow(env, dbSlug, upc);
  if (!existing) return apiError("not_found", "Product not found.", 404);
  const cats = await loadCategories(env);
  const result = await lookupProduct(upc, cats);
  if (result.found) {
    const rev = await nextRev(env);
    const u = infoUpdateSets(result.info, result.source, nowIso(), rev, existing, actorLabel(auth));
    await env.DB.prepare(
      `UPDATE inventory_products SET ${u.sets.join(", ")} WHERE db_slug = ? AND upc = ?`
    ).bind(...u.params, dbSlug, upc).run();
  }
  if (result.found || !result.had_error) {
    await env.DB.prepare(
      "DELETE FROM inventory_lookup_queue WHERE db_slug = ? AND upc = ?"
    ).bind(dbSlug, upc).run();
  }
  const finalRow = await env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
  ).bind(dbSlug, upc).first();
  const resp = {
    product: mapProduct(finalRow),
    lookup: { attempted: true, found: !!result.found, source: result.source || "", had_error: !!result.had_error },
  };
  await rememberOp(env, opId, resp);
  return json(resp);
}


// ---------------------------------------------------------------------------
// Per-database persistent lookup queue (async scan enrichment)
// ---------------------------------------------------------------------------

export async function handleQueueStatus(env, auth = null) {
  const res = await env.DB.prepare(
    `SELECT q.db_slug AS db_slug,
            COALESCE(d.label, q.db_slug) AS label,
            COUNT(*) AS count,
            COALESCE(MAX(d.sort_order), 999999) AS sort_order
       FROM inventory_lookup_queue q
       LEFT JOIN inventory_databases d ON d.slug = q.db_slug
       LEFT JOIN inventory_products p ON p.db_slug = q.db_slug AND p.upc = q.upc
      WHERE p.lookup_status IS NULL OR p.lookup_status <> 'found'
      GROUP BY q.db_slug
      ORDER BY sort_order, q.db_slug`
  ).all();
  const pending = (res.results || []).map((r) => ({
    db_slug: r.db_slug,
    label: r.label || r.db_slug,
    count: Number(r.count || 0),
  })).filter((p) => !auth || canAccessAisle(auth, p.db_slug, "read"));
  const counts = {};
  for (const p of pending) counts[p.db_slug] = p.count;
  return json({
    total: pending.reduce((a, p) => a + p.count, 0),
    pending,
    counts,
  });
}

export async function handleDrainQueue(request, env, url, auth = null) {
  let limit = Number(url.searchParams.get("limit") || 1);
  if (request.method === "POST") {
    const body = (await readJson(request)) || {};
    if (body.limit !== undefined) limit = Number(body.limit);
  }
  limit = Math.max(1, Math.min(Number.isFinite(limit) ? limit : 1, 3));
  let allowedSlugs = null;
  if (auth && auth.role !== "admin" && auth.via !== "token") {
    const set = new Set();
    try {
      const dbs = await env.DB.prepare("SELECT slug FROM inventory_databases WHERE deleted = 0").all();
      for (const d of (dbs.results || [])) if (canAccessAisle(auth, d.slug, "read")) set.add(d.slug);
    } catch (_) { /* ignore */ }
    allowedSlugs = [...set];
  }
  const result = await drainLookupQueue(env, { limit, allowedSlugs });
  return json({ ok: true, ...result });
}

export async function drainLookupQueue(env, opts = {}) {
  const limit = Math.max(1, Math.min(Number(opts.limit || 1), 4));
  const summary = { processed: 0, found: 0, notFound: 0, requeued: 0 };

  // Recover jobs left "running" by a crashed/timed-out worker invocation.
  try {
    const cutoff = new Date(Date.now() - 5 * 60 * 1000).toISOString();
    await env.DB.prepare(
      "UPDATE inventory_lookup_queue SET state = 'queued', started_at = '' WHERE state = 'running' AND started_at <> '' AND started_at < ?"
    ).bind(cutoff).run();

    // Drop jobs for rows already resolved (found) by any path (web lookup,
    // desktop lookup propagation) plus orphan jobs whose product/database is gone.
    await env.DB.prepare(
      `DELETE FROM inventory_lookup_queue
        WHERE EXISTS (
          SELECT 1 FROM inventory_products p
          WHERE p.db_slug = inventory_lookup_queue.db_slug
            AND p.upc = inventory_lookup_queue.upc
            AND p.lookup_status = 'found'
        ) OR NOT EXISTS (
          SELECT 1 FROM inventory_products p
          JOIN inventory_databases d ON d.slug = p.db_slug
          WHERE p.db_slug = inventory_lookup_queue.db_slug
            AND p.upc = inventory_lookup_queue.upc
            AND p.deleted = 0 AND d.deleted = 0
        )`
    ).run();

    const allowedSlugs = Array.isArray(opts.allowedSlugs) ? [...new Set(opts.allowedSlugs.map(String))] : null;
    for (let i = 0; i < limit; i++) {
      if (allowedSlugs && !allowedSlugs.length) break;
      // Strict global FIFO among accessible aisles: only the oldest queued job
      // is eligible if no earlier job is still queued or running.
      let job;
      if (allowedSlugs) {
        const ph = allowedSlugs.map(() => "?").join(",");
        job = await env.DB.prepare(
          `SELECT j.* FROM inventory_lookup_queue j
            WHERE j.state = 'queued' AND j.db_slug IN (${ph})
              AND NOT EXISTS (SELECT 1 FROM inventory_lookup_queue b WHERE b.id < j.id AND b.db_slug IN (${ph}))
            ORDER BY j.id LIMIT 1`
        ).bind(...allowedSlugs, ...allowedSlugs).first();
      } else {
        job = await env.DB.prepare(
          `SELECT j.* FROM inventory_lookup_queue j
            WHERE j.state = 'queued'
              AND NOT EXISTS (SELECT 1 FROM inventory_lookup_queue b WHERE b.id < j.id)
            ORDER BY j.id LIMIT 1`
        ).first();
      }
      if (!job) break;

      const claim = await env.DB.prepare(
        "UPDATE inventory_lookup_queue SET state = 'running', started_at = ?, attempts = attempts + 1 WHERE id = ? AND state = 'queued'"
      ).bind(nowIso(), job.id).run();
      if (!Number(claim.meta?.changes || 0)) {
        // Another invocation claimed it; stop and let that one finish.
        break;
      }

      const row = await env.DB.prepare(
        `SELECT p.* FROM inventory_products p
         JOIN inventory_databases d ON d.slug = p.db_slug
         WHERE p.db_slug = ? AND p.upc = ? AND p.deleted = 0 AND d.deleted = 0`
      ).bind(job.db_slug, job.upc).first();
      if (!row) {
        await env.DB.prepare("DELETE FROM inventory_lookup_queue WHERE id = ?")
          .bind(job.id).run();
        continue;
      }

      summary.processed += 1;
      let result;
      try {
        const cats = await loadCategories(env);
        result = await lookupProduct(job.upc, cats);
      } catch (err) {
        result = { found: false, source: "", had_error: true };
      }

      if (result.found) {
        const rev = await nextRev(env);
        const u = infoUpdateSets(result.info, result.source, nowIso(), rev, row, "Online lookup");
        await env.DB.prepare(
          `UPDATE inventory_products SET ${u.sets.join(", ")} WHERE db_slug = ? AND upc = ?`
        ).bind(...u.params, job.db_slug, job.upc).run();
        await env.DB.prepare("DELETE FROM inventory_lookup_queue WHERE id = ?")
          .bind(job.id).run();
        summary.found += 1;
      } else if (result.had_error && Number(job.attempts || 0) + 1 < 3) {
        // Network trouble: keep the placeholder + pending marker and let a
        // later waitUntil/cron/poll retry (max 3 attempts total; the claim
        // above already incremented attempts by one).
        await env.DB.prepare(
          "UPDATE inventory_lookup_queue SET state = 'queued', started_at = '', last_error = ? WHERE id = ?"
        ).bind("network error during lookup", job.id).run();
        summary.requeued += 1;
        break;
      } else {
        // Clean not-found (or third failed attempt): placeholder stays unknown.
        await env.DB.prepare("DELETE FROM inventory_lookup_queue WHERE id = ?")
          .bind(job.id).run();
        summary.notFound += 1;
      }
    }
  } catch (err) {
    console.error("drainLookupQueue:", err && err.stack ? err.stack : err);
  }
  return summary;
}

// ---------------------------------------------------------------------------
// Restore a soft-deleted product snapshot (desktop sync undo) + undo history
// ---------------------------------------------------------------------------

const RESTORE_COLS = [
  ...TEXT_FIELDS, "srp", "cost", "shelf_stock", "back_stock", "discontinued", "manually_populated",
  "lookup_status", "lookup_sources", "quantity_on_hand", "last_scanned_at",
  "created_at", "created_by", "updated_by", "field_updates",
];

async function restoreInventoryProductRow(env, { dbSlug, upc, snapshot, auth }) {
  const existing = await env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
  ).bind(dbSlug, upc).first();
  const parsed = normalizeRestoreProduct(snapshot, dbSlug, upc, existing);
  const now = nowIso();
  const rev = await nextRev(env);
  const actor = actorLabel(auth);
  if (existing) {
    const sets = [];
    const params = [];
    for (const col of RESTORE_COLS) {
      if (col in parsed) { sets.push(`${col} = ?`); params.push(parsed[col]); }
    }
    sets.push("deleted = 0", "rev = ?", "updated_at = ?", "updated_by = ?");
    params.push(rev, now, actor);
    await env.DB.prepare(
      `UPDATE inventory_products SET ${sets.join(", ")} WHERE db_slug = ? AND upc = ?`
    ).bind(...params, dbSlug, upc).run();
  } else {
    const cols = ["db_slug", "upc", ...RESTORE_COLS.filter((c) => c in parsed),
      "rev", "deleted", "updated_at", "updated_by"];
    const vals = [dbSlug, upc, ...RESTORE_COLS.filter((c) => c in parsed).map((c) => parsed[c]),
      rev, 0, now, actor];
    await env.DB.prepare(
      `INSERT INTO inventory_products (${cols.join(", ")}) VALUES (${cols.map(() => "?").join(", ")})`
    ).bind(...vals).run();
  }
  const row = await env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
  ).bind(dbSlug, upc).first();
  if (row && row.lookup_status !== "found") {
    try {
      await env.DB.prepare(
        `INSERT OR IGNORE INTO inventory_lookup_queue
           (db_slug, upc, state, queued_at) VALUES (?, ?, 'queued', ?)`
      ).bind(dbSlug, upc, now).run();
    } catch (_) { /* queue is optional here */ }
  }
  return row;
}

// ---------------------------------------------------------------------------
// Move a product to another aisle database (soft-deletes the source row;
// revives a destination tombstone if present; refuses an active destination
// duplicate). Records a per-user undo history entry under the source database.
// ---------------------------------------------------------------------------

const MOVE_COPY_COLS = [
  "title", "brand", "vendor", "description", "category", "gpc_category",
  "size", "image_url", "srp", "cost", "shelf_stock", "back_stock",
  "discontinued", "manually_populated", "allergens", "ingredients", "nutriments", "lookup_status",
  "lookup_sources", "quantity_on_hand", "last_scanned_at", "created_at",
  "created_by", "field_updates",
];

async function performProductMove(env, { fromSlug, toSlug, upc, actor, baseRev = null, force = false, discontinued = null }) {
  if (!fromSlug || !toSlug) return { status: 400, error: "bad_input", message: "from_db and to_db are required." };
  if (fromSlug === toSlug) return { status: 400, error: "bad_input", message: "Choose a different destination database." };
  const fromDb = await env.DB.prepare(
    "SELECT slug, label FROM inventory_databases WHERE slug = ? AND deleted = 0"
  ).bind(fromSlug).first();
  const toDb = await env.DB.prepare(
    "SELECT slug, label FROM inventory_databases WHERE slug = ? AND deleted = 0"
  ).bind(toSlug).first();
  if (!fromDb) return { status: 404, error: "not_found", message: "Source database not found." };
  if (!toDb) return { status: 404, error: "not_found", message: "Destination database not found." };
  const source = await env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ? AND deleted = 0"
  ).bind(fromSlug, upc).first();
  if (!source) return { status: 404, error: "not_found", message: `Product ${upc} not found in ${fromSlug}.` };
  const sourceRev = Number(source.rev || 0);
  if (baseRev !== null && baseRev !== sourceRev && !force) {
    return {
      status: 409, error: "conflict",
      message: `${upc} changed on another device while moving — reload and try again.`,
      product: mapProduct(source),
      conflict: {
        db_slug: fromSlug, upc, expected_rev: baseRev, current_rev: sourceRev,
        updated_by: source.updated_by || "", updated_at: source.updated_at || "",
      },
    };
  }
  const destAny = await env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
  ).bind(toSlug, upc).first();
  if (destAny && Number(destAny.deleted || 0) === 0) {
    return {
      status: 409, error: "conflict",
      message: `${upc} already exists in "${toDb.label || toSlug}". Remove it there first or choose another database.`,
      product: mapProduct(destAny),
      conflict: {
        db_slug: toSlug, upc, expected_rev: baseRev, current_rev: Number(destAny.rev || 0),
        updated_by: destAny.updated_by || "", updated_at: destAny.updated_at || "",
        existing_in_destination: true,
      },
    };
  }
  const now = nowIso();
  const queueRow = await env.DB.prepare(
    "SELECT * FROM inventory_lookup_queue WHERE db_slug = ? AND upc = ?"
  ).bind(fromSlug, upc).first();
  if (destAny) {
    const destRev = await nextRev(env);
    const srcRev = await nextRev(env);
    const sets = MOVE_COPY_COLS.map((c) => `${c} = ?`).join(", ");
    const copyVals = MOVE_COPY_COLS.map((c) => {
      if (c === "discontinued" && discontinued !== null && discontinued !== undefined) {
        return discontinued ? 1 : 0;
      }
      return source[c] === undefined ? null : source[c];
    });
    const results = await env.DB.batch([
      env.DB.prepare(
        `UPDATE inventory_products SET ${sets}, deleted = 0, updated_at = ?, updated_by = ?, rev = ?
          WHERE db_slug = ? AND upc = ? AND deleted = 1`
      ).bind(...copyVals, now, actor, destRev, toSlug, upc),
      env.DB.prepare(
        `UPDATE inventory_products SET deleted = 1, rev = ?, updated_at = ?, updated_by = ?
          WHERE db_slug = ? AND upc = ? AND deleted = 0 AND rev = ?`
      ).bind(srcRev, now, actor, fromSlug, upc, sourceRev),
    ]);
    if (Number(results?.[0]?.meta?.changes || 0) !== 1 || Number(results?.[1]?.meta?.changes || 0) !== 1) {
      return { status: 409, error: "conflict", message: `${upc} changed on another device while moving — reload and try again.` };
    }
  } else {
    const rev = await nextRev(env);
    const sets = ["db_slug = ?", "rev = ?", "updated_at = ?", "updated_by = ?"];
    const vals = [toSlug, rev, now, actor];
    if (discontinued !== null && discontinued !== undefined) {
      sets.push("discontinued = ?"); vals.push(discontinued ? 1 : 0);
    }
    const res = await env.DB.prepare(
      `UPDATE inventory_products SET ${sets.join(", ")}
        WHERE db_slug = ? AND upc = ? AND deleted = 0 AND rev = ?`
    ).bind(...vals, fromSlug, upc, sourceRev).run();
    if (Number(res.meta?.changes || 0) !== 1) {
      return { status: 409, error: "conflict", message: `${upc} changed on another device while moving — reload and try again.` };
    }
  }
  if (queueRow) {
    await env.DB.prepare(
      "DELETE FROM inventory_lookup_queue WHERE db_slug = ? AND upc = ?"
    ).bind(fromSlug, upc).run();
    if (source.lookup_status !== "found") {
      await env.DB.prepare(
        `INSERT OR IGNORE INTO inventory_lookup_queue
           (db_slug, upc, state, queued_at, started_at, attempts, last_error)
         VALUES (?, ?, ?, ?, ?, ?, ?)`
      ).bind(toSlug, upc, queueRow.state || "queued", queueRow.queued_at || now,
        queueRow.started_at || "", Number(queueRow.attempts || 0), queueRow.last_error || "").run();
    }
  }
  const dest = await env.DB.prepare(
    "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
  ).bind(toSlug, upc).first();
  return { ok: true, source, dest, fromDb, toDb };
}

export async function handleMoveProduct(request, env, upc, url, auth = null) {
  if (!auth || !auth.permissions?.canEditProductMetadata) {
    return apiError("forbidden", "Admin permission is required to move products between databases.", 403);
  }
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const fromSlug = cleanMoveSlug(body.from_db || url.searchParams.get("db") || body.from || "");
  const toSlug = cleanMoveSlug(body.to_db || body.to || "");
  const normalizedUpc = String(upc || "").trim();
  if (!/^\d{4,24}$/.test(normalizedUpc)) return apiError("bad_input", "Invalid UPC.", 400);
  let baseRev = null;
  if (body.base_rev !== undefined && body.base_rev !== null && body.base_rev !== "") {
    baseRev = Number(body.base_rev);
    if (!Number.isInteger(baseRev) || baseRev < 0) return apiError("bad_input", "Invalid base revision.", 400);
  }
  let discontinued = null;
  if (body.discontinued !== undefined && body.discontinued !== null && body.discontinued !== "") {
    discontinued = parseFlagInput(body.discontinued);
    if (discontinued === null) return apiError("bad_input", "Discontinued must be yes or no.", 400);
  }
  const force = body.force === true;
  if (!canAccessAisle(auth, fromSlug, "write") || !canAccessAisle(auth, toSlug, "write")) {
    return apiError("forbidden", "You need write access to both the source and destination aisle databases.", 403);
  }
  const actor = actorLabel(auth);
  const moved = await performProductMove(env, {
    fromSlug, toSlug, upc: normalizedUpc, actor, baseRev, force, discontinued,
  });
  if (!moved.ok) {
    const payload = { error: moved.error || "conflict", message: moved.message || "Could not move product." };
    if (moved.product) payload.product = moved.product;
    if (moved.conflict) payload.conflict = moved.conflict;
    if (moved.error === "conflict" || moved.conflict) {
      await notifyEditConflict(env, {
        auth, other: moved.conflict?.updated_by || moved.product?.updated_by || "",
        dbSlug: fromSlug, upc: normalizedUpc, message: payload.message,
      });
    }
    return json(payload, moved.status || 409);
  }
  // The desktop may attach its local destination snapshot so local edits made
  // during reorganization survive the move (the server's source row may be a
  // stale cloud copy for rows that were never cloud-tracked).
  let destRow = moved.dest;
  const moveSnapshot = body.product && typeof body.product === "object" ? body.product : null;
  if (moveSnapshot) {
    const parsed = normalizeRestoreProduct(moveSnapshot, toSlug, normalizedUpc, destRow);
    const rev = await nextRev(env);
    const sets = [];
    const params = [];
    for (const col of RESTORE_COLS) {
      if (col === "created_by" || col === "created_at" || col === "field_updates") continue;
      if (col in parsed) { sets.push(`${col} = ?`); params.push(parsed[col]); }
    }
    sets.push("updated_at = ?", "updated_by = ?", "rev = ?", "deleted = 0");
    params.push(now, actor, rev);
    await env.DB.prepare(
      `UPDATE inventory_products SET ${sets.join(", ")} WHERE db_slug = ? AND upc = ?`
    ).bind(...params, toSlug, normalizedUpc).run();
    destRow = await env.DB.prepare(
      "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
    ).bind(toSlug, normalizedUpc).first();
  }
  const fromLabel = moved.fromDb.label || fromSlug;
  const toLabel = moved.toDb.label || toSlug;
  const summary = `Moved product ${moved.source.title || normalizedUpc} (UPC ${normalizedUpc}) from "${fromLabel}" to "${toLabel}"`
    + (Number(moved.source.discontinued || 0) !== Number(destRow.discontinued || 0) ? " · discontinued changed" : "");
  await recordEdit(env, {
    app: "inventory", scope: fromSlug, auth, action: "move-db",
    target: normalizedUpc, summary,
    before: moved.source, after: destRow,
    changes: {
      db_slug: { before: fromSlug, after: toSlug },
      ...(Number(moved.source.discontinued || 0) !== Number(destRow.discontinued || 0)
        ? { discontinued: { before: Number(moved.source.discontinued || 0), after: Number(destRow.discontinued || 0) } }
        : {}),
    },
  });
  await logActivity(env, auth, "move-product-db", {
    db_slug: fromSlug, target: normalizedUpc,
    detail: `moved product ${normalizedUpc} from ${fromLabel} to ${toLabel}`,
  });
  const resp = {
    ok: true, product: mapProduct(destRow),
    from_db: fromSlug, to_db: toSlug,
    from_label: fromLabel, to_label: toLabel,
  };
  await rememberOp(env, opId, resp);
  return json(resp);
}

function cleanMoveSlug(raw) {
  return String(raw || "").trim().toLowerCase().slice(0, 120);
}

export async function handleRestoreProduct(request, env, upc, url, auth = null) {
  if (!auth || !auth.permissions?.canDeleteInventory) {
    return apiError("forbidden", "Admin permission is required to restore deleted products.", 403);
  }
  const body = await readJson(request);
  if (!body || typeof body !== "object") return apiError("bad_request", "Invalid JSON body.", 400);
  const dbSlug = String(url.searchParams.get("db") || body.db || "").trim();
  if (!dbSlug) return apiError("bad_input", "Database slug is required.", 400);
  if (!canAccessAisle(auth, dbSlug, "write")) {
    return apiError("forbidden", "You do not have write access to this aisle database.", 403);
  }
  if (!/^\d{4,24}$/.test(String(upc || ""))) return apiError("bad_upc", "UPC/EAN must be 4-24 digits.", 400);
  const db = await env.DB.prepare(
    "SELECT 1 FROM inventory_databases WHERE slug = ? AND deleted = 0"
  ).bind(dbSlug).first();
  if (!db) return apiError("not_found", "Database not found.", 404);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const snapshot = body.product && typeof body.product === "object" ? body.product : (body.snapshot || body);
  let row;
  try {
    row = await restoreInventoryProductRow(env, { dbSlug, upc, snapshot, auth });
  } catch (err) {
    return apiError("bad_input", err.message || String(err), 400);
  }
  await logActivity(env, auth, "restore-product", {
    db_slug: dbSlug, target: upc,
    detail: `restored product ${(snapshot && snapshot.title) || upc}`,
  });
  const resp = { ok: true, product: mapProduct(row) };
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleUndoInventory(request, env, url, auth = null) {
  if (!auth || !auth.permissions?.canWriteInventory) {
    return apiError("forbidden", "Your permission level cannot undo inventory changes.", 403);
  }
  const body = await readJson(request);
  if (!body || typeof body !== "object") return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const dbSlug = String(body.db || url.searchParams.get("db") || "").trim();
  if (!dbSlug) return apiError("bad_input", "Database slug is required.", 400);
  if (!canAccessAisle(auth, dbSlug, "write")) {
    return apiError("forbidden", "You do not have write access to this aisle database.", 403);
  }
  const db = await env.DB.prepare(
    "SELECT 1 FROM inventory_databases WHERE slug = ? AND deleted = 0"
  ).bind(dbSlug).first();
  if (!db) return apiError("not_found", "Database not found.", 404);
  const historyId = Number.parseInt(body.id, 10);
  if (!Number.isFinite(historyId) || historyId <= 0) return apiError("bad_input", "Invalid history id.", 400);
  const edit = await getHistoryRow(env, { app: "inventory", scope: dbSlug, auth, id: historyId });
  if (!edit) {
    return apiError("not_found", "That recent edit is no longer available to undo (it may already be undone).", 404);
  }
  if (edit.action === "delete" && !auth.permissions.canDeleteInventory) {
    return apiError("forbidden", "Admin permission is required to restore a deleted product.", 403);
  }
  if (edit.action === "edit" && !auth.permissions.canEditProductMetadata) {
    return apiError("forbidden", "Your permission level cannot undo product metadata edits.", 403);
  }
  const upc = String(edit.target || "").trim();
  if (!/^\d{4,24}$/.test(upc)) return apiError("bad_input", "History entry has an invalid target.", 400);
  const actor = actorLabel(auth);
  const conflict = (message) => apiError("conflict", message, 409);
  let resultRow = null;
  let actionTaken = "";

  if (edit.action === "move-db" && edit.before && edit.after) {
    if (!auth.permissions.canEditProductMetadata) {
      return apiError("forbidden", "Admin permission is required to undo a database move.", 403);
    }
    const before = edit.before;
    const after = edit.after;
    const fromSlug = String(before.db_slug || edit.scope || "");
    const toSlug = String(after.db_slug || (edit.changes && edit.changes.db_slug && edit.changes.db_slug.after) || "");
    if (!fromSlug || !toSlug || fromSlug === toSlug) {
      return apiError("bad_input", "This move record is incomplete.", 400);
    }
    const current = await getProductRow(env, toSlug, upc);
    if (!current) {
      return conflict(`Cannot undo this move: product ${upc} is no longer in ${toSlug}. Undo the newer change first.`);
    }
    if (Number(current.rev || 0) !== Number(after.rev || 0)) {
      return conflict(`Cannot undo this move: product ${upc} changed in ${toSlug} afterwards. Undo the newer edit(s) first.`);
    }
    const movedBack = await performProductMove(env, {
      fromSlug: toSlug, toSlug: fromSlug, upc, actor: actorLabel(auth),
      baseRev: Number(current.rev || 0), force: false,
      discontinued: before.discontinued === undefined || before.discontinued === null
        ? null : Number(before.discontinued || 0),
    });
    if (!movedBack.ok) return conflict(movedBack.message || "Cannot undo this move.");
    resultRow = movedBack.dest;
    actionTaken = "undo-move-db";
  } else if (!edit.before) {
    // Undo creation/scan of a new product: remove it (soft delete).
    const current = await getProductRow(env, dbSlug, upc);
    if (!current) return conflict(`Cannot undo this addition: product ${upc} is no longer in ${dbSlug}. Undo the newer change first.`);
    const after = edit.after || {};
    const afterRev = Number(after.rev || 0);
    const meta = parseFieldMeta(current.field_updates);
    for (const [field, info] of Object.entries(meta)) {
      if (!info || typeof info !== "object") continue;
      const by = String(info.by || "");
      if (by && !/^online lookup$/i.test(by) && Number(info.rev || 0) > afterRev) {
        return conflict(`Cannot undo this addition: ${fieldLabel(field)} was edited later by ${by}. Undo that newer edit first.`);
      }
    }
    for (const field of QTY_FIELDS) {
      if (after[field] === undefined) continue;
      if (!valuesEqual(field, current[field], after[field])) {
        return conflict(`Cannot undo this addition: ${fieldLabel(field)} is now ${current[field]} (was ${after[field]} when added). Undo the newer change first.`);
      }
    }
    for (let attempt = 0; attempt < 3; attempt += 1) {
      const fresh = attempt === 0 ? current : await getProductRow(env, dbSlug, upc);
      if (!fresh) return conflict(`Cannot undo this addition: product ${upc} changed meanwhile.`);
      const rev = await nextRev(env);
      const now = nowIso();
      const res = await env.DB.prepare(
        "UPDATE inventory_products SET deleted = 1, rev = ?, updated_at = ?, updated_by = ? WHERE db_slug = ? AND upc = ? AND deleted = 0 AND rev = ?"
      ).bind(rev, now, actor, dbSlug, upc, Number(fresh.rev || 0)).run();
      if (Number(res.meta?.changes || 0) > 0) {
        await env.DB.prepare(
          "DELETE FROM inventory_lookup_queue WHERE db_slug = ? AND upc = ?"
        ).bind(dbSlug, upc).run();
        resultRow = null;
        actionTaken = "undo-add-product";
        break;
      }
    }
    if (!actionTaken) return conflict(`Cannot undo this addition: ${upc} changed on another device. Reload and try again.`);
  } else if (!edit.after) {
    // Undo a delete: restore the before snapshot.
    const anyRow = await env.DB.prepare(
      "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
    ).bind(dbSlug, upc).first();
    if (anyRow && Number(anyRow.deleted || 0) === 0) {
      return conflict(`Cannot undo this deletion: a product with UPC ${upc} already exists in ${dbSlug}. Undo the newer addition first.`);
    }
    try {
      resultRow = await restoreInventoryProductRow(env, {
        dbSlug, upc, snapshot: edit.before, auth,
      });
    } catch (err) {
      return apiError("bad_input", err.message || String(err), 400);
    }
    actionTaken = "undo-delete-product";
  } else {
    const changes = edit.changes && typeof edit.changes === "object" ? edit.changes : {};
    const fields = Object.keys(changes).filter((f) => EDITABLE_FIELDS.includes(f));
    if (!fields.length) return apiError("bad_input", "This history entry has no reversible field changes.", 400);
    for (let attempt = 0; attempt < 4; attempt += 1) {
      const current = await getProductRow(env, dbSlug, upc);
      if (!current) {
        return conflict(`Cannot undo this edit: product ${upc} is no longer in ${dbSlug}. Undo the newer deletion first.`);
      }
      const conflicts = [];
      for (const field of fields) {
        const c = changes[field] || {};
        const after = Object.prototype.hasOwnProperty.call(c, "after") ? c.after : current[field];
        if (!valuesEqual(field, current[field], after)) {
          conflicts.push(`${fieldLabel(field)} is now ${historyValue(current[field], field)} (was ${historyValue(after, field)})`);
        }
      }
      if (conflicts.length) {
        return conflict(`Cannot undo this edit: ${conflicts.slice(0, 4).join("; ")} changed later. Undo the newer edit(s) first.`);
      }
      const updates = {};
      for (const field of fields) {
        const c = changes[field] || {};
        const before = Object.prototype.hasOwnProperty.call(c, "before") ? c.before : null;
        if (!valuesEqual(field, current[field], before ?? "")) {
          updates[field] = before ?? (PRICE_FIELDS.includes(field) ? null : (FLAG_FIELDS.includes(field) ? 0 : ""));
        }
      }
      if (!Object.keys(updates).length) {
        resultRow = current;
        actionTaken = edit.action === "quantity" ? "undo-quantity" : (edit.action === "scan" ? "undo-scan" : "undo-edit-product");
        break;
      }
      const now = nowIso();
      const rev = await nextRev(env);
      const changedFields = changedUpdateFields(current, updates);
      const write = {
        ...updates,
        updated_at: now,
        updated_by: actor,
        rev,
        field_updates: mergeFieldMeta(current.field_updates, changedFields, actor, now, rev),
      };
      const sets = Object.keys(write).map((k) => `${k} = ?`).join(", ");
      const res = await env.DB.prepare(
        `UPDATE inventory_products SET ${sets} WHERE db_slug = ? AND upc = ? AND deleted = 0 AND rev = ?`
      ).bind(...Object.values(write), dbSlug, upc, Number(current.rev || 0)).run();
      if (Number(res.meta?.changes || 0) > 0) {
        resultRow = await env.DB.prepare(
          "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
        ).bind(dbSlug, upc).first();
        actionTaken = edit.action === "quantity" ? "undo-quantity" : (edit.action === "scan" ? "undo-scan" : "undo-edit-product");
        break;
      }
    }
    if (!actionTaken) {
      return conflict(`Cannot undo this edit: ${upc} changed on another device. Reload and try again.`);
    }
  }

  await deleteHistoryRow(env, edit.id);
  await logActivity(env, auth, actionTaken, {
    db_slug: dbSlug, target: upc,
    detail: `undid ${edit.action} #${edit.id}: ${edit.summary || edit.action}`,
  });
  const resp = {
    ok: true, undone: true, history_id: edit.id, action: edit.action,
    action_taken: actionTaken, db_slug: dbSlug, upc,
    summary: edit.summary || "",
    product: resultRow ? mapProduct(resultRow) : null,
    deleted: resultRow ? false : true,
  };
  await rememberOp(env, opId, resp);
  return json(resp);
}
