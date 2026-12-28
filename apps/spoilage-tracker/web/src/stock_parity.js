// Keep the Barcode Inventory product stock fields in lock-step with the
// Spoilage Tracker lot totals. Spoilage is the physical-count/lot source for
// its products, so every stock-changing Spoilage operation mirrors the
// resulting shelf/backstock/total units onto the matching inventory_products
// row (shelf_stock, back_stock, quantity_on_hand).

import { nowIso, nextRev, json, apiError } from "./util.js";
import { changedUpdateFields, mergeFieldMeta } from "./fields.js";
import { actorLabel, logActivity } from "./users.js";

export const UNKNOWN_EXPIRY_DATE = "9999-12-31";
export const INVENTORY_OVERRIDE_NOTE = "Inventory override — verify expiration date";

function isStockLot(row) {
  return String((row && row.entry_mode) || "").trim().toLowerCase() !== "spoilage";
}

/** Sum remaining (non-thrown) lot units by location for one UPC. */
export function stockTotalsFromRows(rows) {
  const out = { shelf: 0, backstock: 0, total: 0 };
  for (const row of rows || []) {
    if (!isStockLot(row)) continue; // informational daily spoilage markers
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
    "SELECT location, quantity, thrown_away, entry_mode FROM expirations WHERE upc = ? AND deleted = 0"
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

/**
 * Align D1 Spoilage lots with a Barcode Inventory stock override/edit.
 *
 * Desktop (local mode) mirrors its own spoilage SQLite store and pushes the
 * changed lots to D1, so token-authenticated API calls skip this server mirror
 * (see inventory_products.js callers).  Browser/session edits call this after
 * changing inventory stock: existing lots keep their expiry dates/notes; a
 * decrease consumes soonest-expiring lots first, an increase extends the
 * latest-expiring lot (or creates a lot from the newest existing date), and an
 * explicit audit override on a UPC with no lots creates placeholder lots dated
 * 9999-12-31 with a note to verify the expiry.  Bulk/scan changes only touch
 * UPCs already tracked by Spoilage Tracker.
 */
export async function reconcileSpoilageStockFromInventory(env, {
  upc, shelf = 0, backstock = 0, sourceDb = "", auth = null, actor = "",
  create = false,
} = {}) {
  const code = String(upc || "").trim();
  if (!/^\d+$/.test(code)) {
    return { ok: false, changed: false, error: "UPC/EAN must contain digits only." };
  }
  const shelfTarget = Math.max(0, Number.parseInt(shelf || 0, 10) || 0);
  const backTarget = Math.max(0, Number.parseInt(backstock || 0, 10) || 0);
  const who = String(actor || actorLabel(auth) || "Inventory override").slice(0, 80);
  const source = String(sourceDb || "").trim();

  for (let attempt = 0; attempt < 4; attempt += 1) {
    const res = await env.DB.prepare(
      `SELECT * FROM expirations
        WHERE upc = ? AND deleted = 0
        ORDER BY expiration_date ASC, id ASC`
    ).bind(code).all();
    const rows = (res.results || []).filter(isStockLot);
    if (!rows.length && !create) {
      return {
        ok: true, changed: false, skipped: true, upc: code,
        reason: "not tracked in Spoilage Tracker",
        shelf_stock: 0, back_stock: 0, quantity_on_hand: 0, total: 0,
        lots: 0, has_data: false, source,
      };
    }
    const origRows = rows.map((r) => ({
      ...r,
      quantity: Number(r.quantity || 0),
      thrown_away: Number(r.thrown_away || 0),
    }));
    const work = new Map(origRows.map((r) => [Number(r.id), { ...r, deleted: 0 }]));
    const actions = [];
    let created = 0, updated = 0, deleted = 0;
    const targets = { shelf: shelfTarget, backstock: backTarget };

    for (const loc of ["shelf", "backstock"]) {
      const locRows = [...work.values()]
        .filter((r) => !r.deleted && (String(r.location || "").trim().toLowerCase() === "shelf" ? "shelf" : "backstock") === loc)
        .sort((a, b) => String(a.expiration_date || "").localeCompare(String(b.expiration_date || "")) || Number(a.id) - Number(b.id));
      const current = locRows.reduce((sum, r) => sum + Math.max(0, r.quantity - r.thrown_away), 0);
      const target = targets[loc];
      if (current > target) {
        let delta = current - target;
        for (const row of locRows) {
          if (delta <= 0) break;
          const rem = Math.max(0, row.quantity - row.thrown_away);
          const take = Math.min(rem, delta);
          if (take <= 0) continue;
          const newRem = rem - take;
          delta -= take;
          if (newRem <= 0) {
            row.deleted = 1;
            actions.push({ kind: "delete", row: { ...row } });
            deleted += 1;
          } else {
            row.quantity = row.thrown_away + newRem;
            actions.push({ kind: "update", row: { ...row }, quantity: row.quantity });
            updated += 1;
          }
        }
      } else if (current < target) {
        const delta = target - current;
        if (locRows.length) {
          const pivot = locRows[locRows.length - 1];
          const live = work.get(Number(pivot.id));
          if (live) {
            live.quantity += delta;
            actions.push({ kind: "update", row: { ...live }, quantity: live.quantity });
            updated += 1;
          }
        } else {
          const donor = [...origRows].sort((a, b) =>
            String(b.expiration_date || "").localeCompare(String(a.expiration_date || "")) || Number(b.id) - Number(a.id))[0] || null;
          const exp = donor ? String(donor.expiration_date || "") : UNKNOWN_EXPIRY_DATE;
          const note = donor ? String(donor.note || "") : INVENTORY_OVERRIDE_NOTE;
          const src = donor && donor.source_db ? String(donor.source_db) : source;
          actions.push({
            kind: "insert",
            row: {
              upc: code, expiration_date: exp || UNKNOWN_EXPIRY_DATE,
              quantity: delta, source_db: src, location: loc,
              entry_mode: "inventory", thrown_away: 0, note,
              client_key: `invoverride-${crypto.randomUUID()}`,
            },
          });
          created += 1;
        }
      }
    }

    if (!actions.length) {
      const totals = stockTotalsFromRows([...work.values()].filter((r) => !r.deleted));
      let src = source;
      for (const r of work.values()) { if (!src && r.source_db) src = String(r.source_db); }
      return {
        ok: true, changed: false, skipped: false, upc: code,
        shelf_stock: totals.shelf, back_stock: totals.backstock,
        quantity_on_hand: totals.total, total: totals.total,
        lots: [...work.values()].filter((r) => !r.deleted).length,
        has_data: [...work.values()].some((r) => !r.deleted), source: src,
      };
    }

    const now = nowIso();
    const rev = await nextRev(env);
    const stmts = actions.map((action) => {
      const row = action.row || {};
      if (action.kind === "insert") {
        return env.DB.prepare(
          `INSERT INTO expirations (upc, expiration_date, quantity, source_db, location,
                                    entry_mode, thrown_away, note, recorded_at, updated_at,
                                    client_key, rev, deleted, created_by, updated_by, field_updates)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, '{}')`
        ).bind(
          row.upc, row.expiration_date, row.quantity, row.source_db || "",
          row.location, row.entry_mode || "inventory", row.thrown_away || 0,
          row.note || "", now, now, row.client_key, rev, who, who
        );
      }
      if (action.kind === "update") {
        return env.DB.prepare(
          `UPDATE expirations
              SET quantity = ?, updated_at = ?, updated_by = ?, rev = ?, field_updates = ?
            WHERE id = ? AND deleted = 0 AND rev = ?`
        ).bind(
          action.quantity, now, who, rev,
          mergeFieldMeta(row.field_updates, ["quantity"], who, now, rev),
          Number(row.id), Number(row.rev || 0)
        );
      }
      return env.DB.prepare(
        `UPDATE expirations
            SET deleted = 1, deleted_at = '', rev = ?, updated_at = ?, updated_by = ?
          WHERE id = ? AND deleted = 0 AND rev = ?`
      ).bind(rev, now, who, Number(row.id), Number(row.rev || 0));
    });
    const results = await env.DB.batch(stmts);
    let raced = false;
    results.forEach((result, index) => {
      const action = actions[index];
      if (action.kind === "update" || action.kind === "delete") {
        if (Number(result.meta?.changes || 0) <= 0) raced = true;
      }
    });
    if (raced) continue;

    const afterRes = await env.DB.prepare(
      `SELECT * FROM expirations WHERE upc = ? AND deleted = 0
        ORDER BY expiration_date ASC, id ASC`
    ).bind(code).all();
    const afterRows = (afterRes.results || []).filter(isStockLot);
    const totals = stockTotalsFromRows(afterRows);
    let src = source;
    for (const r of afterRows) { if (!src && r.source_db) src = String(r.source_db); }
    try {
      await logActivity(env, auth, "inventory-override", {
        db_slug: source, target: code,
        detail: `inventory stock synced to Spoilage Tracker · ${updated} updated, ${created} created, ${deleted} removed · total ${totals.total}`,
      });
    } catch (_) { /* activity fixtures may omit table */ }
    return {
      ok: true, changed: true, skipped: false, upc: code,
      shelf_stock: totals.shelf, back_stock: totals.backstock,
      quantity_on_hand: totals.total, total: totals.total,
      lots: afterRows.length, has_data: afterRows.length > 0, source: src,
      created, updated, deleted, rev,
      shelf: totals.shelf, backstock: totals.backstock,
      after: { shelf: totals.shelf, backstock: totals.backstock, total: totals.total },
    };
  }
  return { ok: false, changed: false, error: "Spoilage lots changed during stock sync — retry." };
}

/** GET /api/spoilage/stock?upc=... — compact dated-stock lookup for audit checks. */
export async function handleSpoilageStock(env, url) {
  const upc = String(url.searchParams.get("upc") || "").trim();
  if (!/^\d+$/.test(upc)) {
    return apiError("bad_input", "UPC/EAN must contain digits only.", 400);
  }
  const res = await env.DB.prepare(
    `SELECT location, quantity, thrown_away, source_db, entry_mode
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
