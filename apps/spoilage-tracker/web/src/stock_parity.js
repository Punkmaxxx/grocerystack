// Keep the Barcode Inventory product stock fields in lock-step with the
// Spoilage Tracker lot totals. Spoilage is the physical-count/lot source for
// its products, so every stock-changing Spoilage operation mirrors the
// resulting shelf/backstock/total units onto the matching inventory_products
// row (shelf_stock, back_stock, quantity_on_hand).

import { nowIso, nextRev, json, apiError } from "./util.js";
import { changedUpdateFields, mergeFieldMeta } from "./fields.js";
import { actorLabel } from "./users.js";

/** Sum remaining (non-thrown) lot units by location for one UPC. */
export function stockTotalsFromRows(rows) {
  const out = { shelf: 0, backstock: 0, total: 0 };
  for (const row of rows || []) {
    const qty = Math.max(0, Number(row.quantity || 0) - Number(row.thrown_away || 0));
    const loc = String(row.location || "").trim().toLowerCase() === "shelf"
      ? "shelf" : "backstock";
    out[loc] += qty;
    out.total += qty;
  }
  return out;
}

export async function spoilageStockTotals(env, upc) {
  const res = await env.DB.prepare(
    "SELECT location, quantity, thrown_away FROM expirations WHERE upc = ? AND deleted = 0"
  ).bind(String(upc || "")).all();
  return stockTotalsFromRows(res.results || []);
}

const TARGET_SELECT = `
  SELECT p.*, d.slug AS parity_db_slug, d.label AS parity_db_label,
         d.sort_order AS parity_db_sort
    FROM inventory_products p
    JOIN inventory_databases d ON d.slug = p.db_slug AND d.deleted = 0
   WHERE p.deleted = 0 AND p.upc = ?`;

/** Find the active Barcode Inventory row for this UPC (prefer the aisle label). */
export async function findInventoryStockTarget(env, upc, sourceLabel = "") {
  let source = String(sourceLabel || "").trim();
  if (!source) {
    try {
      const ref = await env.DB.prepare(
        "SELECT source FROM reference_products WHERE upc = ?"
      ).bind(String(upc || "")).first();
      source = String((ref && ref.source) || "").trim();
    } catch (_) { /* reference view may be unavailable in unit fixtures */ }
  }
  if (source) {
    const bySource = await env.DB.prepare(
      `${TARGET_SELECT} AND lower(trim(d.label)) = lower(trim(?))
        ORDER BY d.sort_order, d.slug LIMIT 1`
    ).bind(String(upc || ""), source).first();
    if (bySource) return bySource;
  }
  return await env.DB.prepare(
    `${TARGET_SELECT} ORDER BY d.sort_order, d.slug LIMIT 1`
  ).bind(String(upc || "")).first();
}

/**
 * Mirror Spoilage lot totals onto the matching Barcode Inventory product.
 * Uses an optimistic revision compare-and-swap so concurrent inventory edits
 * are never silently clobbered; only the three stock fields are written, and
 * per-field editor metadata is refreshed for the fields that changed.
 */
export async function syncInventoryStockFromSpoilage(env, {
  upc, sourceDb = "", auth = null, actor = "", reason = "",
} = {}) {
  const code = String(upc || "").trim();
  if (!code) return { updated: false, found: false, reason: "missing UPC" };
  const stock = await spoilageStockTotals(env, code);
  let row = await findInventoryStockTarget(env, code, sourceDb);
  if (!row) {
    return { updated: false, found: false, stock, reason: "not found in Barcode Inventory" };
  }
  const who = actor || actorLabel(auth) || "Spoilage Tracker";
  for (let attempt = 0; attempt < 4; attempt += 1) {
    if (!row) {
      return { updated: false, found: false, stock, reason: "not found in Barcode Inventory" };
    }
    const dbSlug = String(row.parity_db_slug || row.db_slug || "");
    const dbLabel = String(row.parity_db_label || "");
    const updates = {
      shelf_stock: stock.shelf,
      back_stock: stock.backstock,
      quantity_on_hand: stock.total,
    };
    const changed = changedUpdateFields(row, updates);
    const before = {
      shelf_stock: Number(row.shelf_stock || 0),
      back_stock: Number(row.back_stock || 0),
      quantity_on_hand: Number(row.quantity_on_hand || 0),
    };
    if (!changed.length) {
      return {
        updated: false, found: true, db_slug: dbSlug, db_label: dbLabel,
        shelf_stock: stock.shelf, back_stock: stock.backstock,
        quantity_on_hand: stock.total, total: stock.total,
        stock, before, after: before, reason,
      };
    }
    const currentRev = Number(row.rev || 0);
    const rev = await nextRev(env);
    const now = nowIso();
    const write = {
      ...updates,
      updated_at: now,
      updated_by: who,
      rev,
      field_updates: mergeFieldMeta(row.field_updates, changed, who, now, rev),
    };
    const res = await env.DB.prepare(
      `UPDATE inventory_products
          SET shelf_stock = ?, back_stock = ?, quantity_on_hand = ?,
              updated_at = ?, updated_by = ?, rev = ?, field_updates = ?
        WHERE db_slug = ? AND upc = ? AND deleted = 0 AND rev = ?`
    ).bind(
      write.shelf_stock, write.back_stock, write.quantity_on_hand,
      write.updated_at, write.updated_by, write.rev, write.field_updates,
      dbSlug, code, currentRev,
    ).run();
    if (Number(res.meta?.changes || 0) > 0) {
      return {
        updated: true, found: true, db_slug: dbSlug, db_label: dbLabel,
        shelf_stock: stock.shelf, back_stock: stock.backstock,
        quantity_on_hand: stock.total, total: stock.total,
        stock, before, after: updates, rev, reason,
      };
    }
    // Concurrent change: re-read and retry against the latest revision.
    row = await findInventoryStockTarget(env, code, sourceDb);
  }
  return {
    updated: false, found: true, stock, reason: "inventory row changed during stock sync",
  };
}

/** GET /api/spoilage/stock?upc=... — compact dated-stock lookup for audit checks. */
export async function handleSpoilageStock(env, url) {
  const upc = String(url.searchParams.get("upc") || "").trim();
  if (!/^\d+$/.test(upc)) {
    return apiError("bad_input", "UPC/EAN must contain digits only.", 400);
  }
  const res = await env.DB.prepare(
    `SELECT location, quantity, thrown_away, source_db
       FROM expirations WHERE upc = ? AND deleted = 0`
  ).bind(upc).all();
  const rows = res.results || [];
  const totals = stockTotalsFromRows(rows);
  let source = "";
  for (const row of rows) {
    if (!source && row.source_db) source = String(row.source_db);
  }
  return json({
    ok: true, upc,
    shelf_stock: totals.shelf,
    back_stock: totals.backstock,
    quantity_on_hand: totals.total,
    total: totals.total,
    lots: rows.length,
    has_data: rows.length > 0,
    source,
  });
}
