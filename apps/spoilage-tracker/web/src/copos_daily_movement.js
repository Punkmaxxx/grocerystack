// CoPOS daily sales / spoilage movement (Option 3.21) -> cloud inventory + spoilage.
//
// Qty Sold and Qty Spoiled are deducted from the matched inventory row
// (shelf first, then backstock).  Qty Spoiled is also written to a
// `spoilage` entry (quantity == thrown_away) so the daily thrown-away numbers
// show up in Spoilage Tracker, including unmatched deli/service items.  Only
// the informational spoilage markers use `entry_mode='spoilage'`; real stock
// lots are reconciled to the new inventory totals via stock_parity.
//
// Re-applying a report period is idempotent: applied quantities are compared
// with the previous values stored in copos_daily_movement_applied and only the
// extra delta (positive or negative) is applied.
import { json, apiError, readJson, nowIso, nextRev } from "./util.js";
import { logActivity, actorLabel } from "./users.js";
import { changedUpdateFields, mergeFieldMeta } from "./fields.js";
import { cleanText, parseNumber, canonicalCode, parseDateIso, isZeroPaddedPlu, pluCrossCheckCanonicalKeys } from "../public/co-pos/lib/format.js";
import { loadBridgeCatalog } from "./copos_bridge.js";
import { reconcileSpoilageStockFromInventory } from "./stock_parity.js";
import { dailyMovementTopProducts, buildDefaultNewItems } from "../public/co-pos/lib/daily.js";

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
const MARKER_PREFIX = "copos-dm-";
const BATCH = 80;

function canWrite(auth) {
  return Boolean(auth && auth.permissions && auth.permissions.canWriteInventory);
}

function codeOf(row) {
  return cleanText(row && (row.item_code ?? row.code)).replace(/^'/, "").trim();
}

function canonicalFor(code, row = null) {
  const raw = code || cleanText(row && (row.item_code ?? row.code)).replace(/^'/, "").trim();
  return canonicalCode(raw) || `RAW:${raw.toUpperCase()}`;
}

function roundUnits(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.round(n);
}

function validPeriod(body) {
  const start = cleanText(body.period_start || (body.metadata && body.metadata.from_date));
  const end = cleanText(body.period_end || (body.metadata && body.metadata.to_date));
  if (!ISO_DATE.test(start) || !ISO_DATE.test(end)) {
    throw new Error("period_start and period_end must be YYYY-MM-DD dates.");
  }
  if (!parseDateIso(start) || !parseDateIso(end)) {
    throw new Error("period_start/period_end are not valid calendar dates.");
  }
  if (start > end) throw new Error("period_start cannot be after period_end.");
  return { start, end };
}

function resolveScope(raw, catalog) {
  if (raw === undefined || raw === null) return null;
  if (!Array.isArray(raw)) throw new Error("db_slugs must be an array of inventory database slugs.");
  const valid = new Set((catalog.databases || []).map((d) => d.slug));
  const out = [];
  for (const v of raw) {
    const slug = cleanText(v);
    if (!slug) continue;
    if (!valid.has(slug)) throw new Error(`Unknown inventory database slug: ${slug}`);
    if (!out.includes(slug)) out.push(slug);
  }
  if (!out.length) throw new Error("Select at least one inventory database.");
  return out;
}

function productKey(dbSlug, upc) {
  return `${dbSlug}\u0000${upc}`;
}

function buildIndex(catalog, dbSlugs) {
  const allowed = dbSlugs ? new Set(dbSlugs) : null;
  const products = (catalog.products || []).filter((p) =>
    (!allowed || allowed.has(p.db_slug)) && Number(p.deleted || 0) === 0);
  const byKey = new Map();
  const byUpc = new Map();
  const byPlu = new Map();
  for (const p of products) {
    const key = canonicalCode(cleanText(p.upc)) || `RAW:${cleanText(p.upc).toUpperCase()}`;
    if (!byKey.has(key)) byKey.set(key, []);
    byKey.get(key).push(p);
    if (!byUpc.has(p.upc)) byUpc.set(p.upc, []);
    byUpc.get(p.upc).push(p);
    if (isZeroPaddedPlu(cleanText(p.upc))) {
      const titleText = cleanText(p.title || p.description || "");
      const statusText = cleanText(p.lookup_status || "").toLowerCase();
      if (!titleText || statusText === "not_found") {
        for (const pluKey of pluCrossCheckCanonicalKeys(cleanText(p.upc))) {
          if (!byPlu.has(pluKey)) byPlu.set(pluKey, []);
          byPlu.get(pluKey).push(p);
        }
      }
    }
  }
  return { products, byKey, byUpc, byPlu };
}

function pickProduct(index, code) {
  const key = canonicalCode(code);
  let candidates = (index.byKey.get(key) || []).slice();
  if (!candidates.length) candidates = (index.byUpc.get(cleanText(code)) || []).slice();
  if (!candidates.length && /^PLU:/.test(key)) {
    const cross = (index.byPlu?.get(key) || []).slice();
    if (cross.length && new Set(cross.map((p) => p.upc)).size <= 1) candidates = cross;
  }
  if (!candidates.length) return null;
  return candidates.map((p, idx) => ({
    p, idx, score: [
      Number(p.quantity_on_hand ?? p.qty ?? 0) > 0 ? 1 : 0,
      cleanText(p.db_slug).toLowerCase() !== "default" ? 1 : 0,
      p.title ? 1 : 0,
      Number(p.quantity_on_hand ?? p.qty ?? 0),
    ],
  })).sort((a, b) => {
    for (let i = 0; i < a.score.length; i += 1) if (a.score[i] !== b.score[i]) return b.score[i] - a.score[i];
    return a.idx - b.idx;
  })[0].p;
}

function splitForTarget(target, oldBack = 0) {
  const total = Math.trunc(Number(target) || 0);
  if (total < 0) return { shelf: total, back: 0 };
  const back = Math.min(Math.max(0, Math.trunc(Number(oldBack) || 0)), total);
  return { shelf: total - back, back };
}

function stockFields(p) {
  const total = Math.trunc(Number(p.quantity_on_hand ?? p.qty ?? 0) || 0);
  const backRaw = Math.max(0, Math.trunc(Number(p.back_stock || 0) || 0));
  const shelfRaw = Math.max(0, Math.trunc(Number(p.shelf_stock || 0) || 0));
  if (p.shelf_stock === undefined && p.back_stock === undefined) {
    const s = splitForTarget(total, 0);
    return { total, shelf: s.shelf, back: s.back };
  }
  if (total < 0) {
    const s = splitForTarget(total, 0);
    return { total, shelf: s.shelf, back: s.back };
  }
  if (shelfRaw + backRaw !== total) {
    const s = splitForTarget(total, backRaw);
    return { total, shelf: s.shelf, back: s.back };
  }
  return { total, shelf: shelfRaw, back: backRaw };
}

async function prefetchFreshProducts(env, pairs) {
  const groups = new Map();
  for (const { dbSlug, upc } of pairs || []) {
    if (!dbSlug || !upc) continue;
    if (!groups.has(dbSlug)) groups.set(dbSlug, new Set());
    groups.get(dbSlug).add(upc);
  }
  const rows = new Map();
  for (const [dbSlug, set] of groups) {
    const list = [...set];
    for (let i = 0; i < list.length; i += BATCH) {
      const chunk = list.slice(i, i + BATCH);
      const res = await env.DB.prepare(
        `SELECT * FROM inventory_products
          WHERE db_slug = ? AND deleted = 0 AND upc IN (${chunk.map(() => "?").join(",")})`
      ).bind(dbSlug, ...chunk).all();
      for (const row of res.results || []) rows.set(productKey(row.db_slug, row.upc), row);
    }
  }
  return rows;
}

// Tracked spoilage stock lots are the current shelf/backstock placement when
// their total agrees with the inventory row (Back-stocker moves units between
// shelf and backstock without changing inventory numbers).  Sold units come
// off shelf stock first, then backstock.
async function loadSpoilageSplits(env, upcs) {
  const map = new Map();
  const list = [...new Set((upcs || []).map((u) => cleanText(u)).filter(Boolean))];
  for (let i = 0; i < list.length; i += 45) {
    const chunk = list.slice(i, i + 45);
    const res = await env.DB.prepare(
      `SELECT upc, quantity, thrown_away, location
         FROM expirations
        WHERE deleted = 0 AND LOWER(COALESCE(entry_mode, '')) != 'spoilage'
          AND upc IN (${chunk.map(() => "?").join(",")})`
    ).bind(...chunk).all();
    for (const r of res.results || []) {
      const rem = Math.max(0, Math.trunc(Number(r.quantity || 0) || 0) - Math.trunc(Number(r.thrown_away || 0) || 0));
      const loc = cleanText(r.location).toLowerCase() === "shelf" ? "shelf" : "backstock";
      const entry = map.get(String(r.upc)) || { shelf: 0, backstock: 0 };
      entry[loc] += rem;
      map.set(String(r.upc), entry);
    }
  }
  return map;
}

function spoilageSplitsFromRows(rowsByUpc) {
  const map = new Map();
  for (const [upc, rows] of rowsByUpc || []) {
    let shelf = 0, backstock = 0;
    for (const r of rows || []) {
      if (cleanText(r.entry_mode).toLowerCase() === "spoilage") continue;
      const rem = Math.max(0, Math.trunc(Number(r.quantity || 0) || 0) - Math.trunc(Number(r.thrown_away || 0) || 0));
      if (cleanText(r.location).toLowerCase() === "shelf") shelf += rem;
      else backstock += rem;
    }
    map.set(String(upc), { shelf, backstock });
  }
  return map;
}

function applySpoilageSplit(local, total, shelf, back, splits) {
  const sp = splits ? splits.get(String(local.upc)) : null;
  if (sp && total >= 0 && sp.shelf + sp.backstock === total) {
    return { shelf: sp.shelf, back: sp.backstock };
  }
  return { shelf, back };
}

async function appliedForPeriod(env, start, end) {
  const res = await env.DB.prepare(
    `SELECT * FROM copos_daily_movement_applied WHERE period_start = ? AND period_end = ?`
  ).bind(start, end).all();
  const map = new Map();
  for (const row of res.results || []) {
    map.set(productKey(row.db_slug, row.upc), row);
  }
  return map;
}

function markerKey(start, end, upc) {
  return `${MARKER_PREFIX}${start}-${end}-${upc}`;
}

function markerPrefix(start, end) {
  return `${MARKER_PREFIX}${start}-${end}-`;
}

function markerNote(start, end, qty, description) {
  const span = start === end ? start : `${start} → ${end}`;
  let note = `CoPOS daily movement spoilage · ${span} · Qty Spoiled (thrown away): ${qty}`;
  if (description) note += ` · ${description}`;
  return note.slice(0, 1000);
}

function rowVal(row, key) {
  const n = parseNumber(row && row[key]);
  return n === null ? null : n;
}

function rowNum(row, key) {
  return rowVal(row, key) ?? 0;
}

function previewEntry(row, index, applied, code, spoilageSplits = null) {
  const soldRaw = rowNum(row, "qty_sold");
  const spoiledRaw = rowNum(row, "qty_spoiled");
  const soldUnits = roundUnits(soldRaw);
  const spoiledUnits = roundUnits(spoiledRaw);
  const local = pickProduct(index, code);
  if (!local) {
    return {
      entry: {
        status: "not_found", code, canonical_key: canonicalFor(code), description: cleanText(row.description),
        qty_sold: soldRaw, qty_spoiled: spoiledRaw, sold_units: soldUnits, spoiled_units: spoiledUnits,
        local: null, upc: "", db_slug: "",
      },
      matched: false, soldRaw, spoiledRaw, soldUnits, spoiledUnits, local: null,
    };
  }
  const stock = stockFields(local);
  const total = stock.total;
  const { shelf, back } = applySpoilageSplit(local, total, stock.shelf, stock.back, spoilageSplits);
  const priorKey = productKey(local.db_slug, local.upc);
  const prior = applied.get(priorKey) || {};
  const priorSold = roundUnits(prior.qty_sold_applied);
  const priorSpoiled = roundUnits(prior.qty_spoiled_applied);
  const deltaSold = soldUnits - priorSold;
  const deltaSpoiled = spoiledUnits - priorSpoiled;
  const target = total - deltaSold - deltaSpoiled;
  const { shelf: newShelf, back: newBack } = splitForTarget(target, back);
  const changed = deltaSold !== 0 || deltaSpoiled !== 0;
  return {
    entry: {
      status: changed ? "update" : "unchanged", code, canonical_key: canonicalFor(local.upc),
      description: cleanText(row.description), qty_sold: soldRaw, qty_spoiled: spoiledRaw,
      sold_units: soldUnits, spoiled_units: spoiledUnits,
      prior_sold_units: priorSold, prior_spoiled_units: priorSpoiled,
      delta_sold_units: deltaSold, delta_spoiled_units: deltaSpoiled,
      current_qty: total, current_shelf: shelf, current_back: back,
      target_qty: target, target_shelf: newShelf, target_back: newBack,
      delta_qty: target - total, upc: local.upc, db_slug: local.db_slug,
      source_db: local.source_db || local.db_slug, title: local.title || "",
      local: {
        upc: local.upc, db_slug: local.db_slug, db: local.source_db || local.db_slug,
        title: local.title || "", source_db: local.source_db || local.db_slug,
      },
    },
    matched: true, soldRaw, spoiledRaw, soldUnits, spoiledUnits, local,
    priorSold, priorSpoiled, deltaSold, deltaSpoiled,
    total, shelf, back, target, newShelf, newBack, changed,
  };
}

function summarizeRows(rows, index, applied, spoilageSplits = null) {
  const entries = [];
  const markers = new Map();
  const totals = {
    rows: 0, matched: 0, not_found: 0, updates: 0, unchanged: 0,
    qty_sold: 0, qty_spoiled: 0, matched_qty_sold: 0, matched_qty_spoiled: 0,
    stock_sales_units: 0, stock_spoiled_units: 0,
    stock_units_before: 0, stock_units_after: 0,
    negative_rows: 0, negative_units: 0,
  };
  for (const row of rows || []) {
    const code = codeOf(row);
    if (!code) continue;
    totals.rows += 1;
    const info = previewEntry(row, index, applied, code, spoilageSplits);
    const { entry } = info;
    totals.qty_sold += info.soldRaw;
    totals.qty_spoiled += info.spoiledRaw;
    if (info.matched) {
      totals.matched += 1;
      totals.matched_qty_sold += info.soldRaw;
      totals.matched_qty_spoiled += info.spoiledRaw;
      totals.stock_units_before += info.total;
      totals.stock_units_after += info.target;
      if (info.target < 0) {
        totals.negative_rows += 1;
        totals.negative_units += info.target;
      }
      if (info.changed) {
        totals.updates += 1;
        totals.stock_sales_units += info.deltaSold;
        totals.stock_spoiled_units += info.deltaSpoiled;
      } else {
        totals.unchanged += 1;
      }
    } else {
      totals.not_found += 1;
    }
    entries.push(entry);
    if (/^\d+$/.test(code) && info.spoiledUnits > 0) {
      const m = markers.get(code) || {
        upc: code, description: cleanText(row.description), spoiled_units: 0, source_db: "",
      };
      m.spoiled_units += info.spoiledUnits;
      if (info.local && !m.source_db) m.source_db = info.local.source_db || info.local.db_slug || "";
      markers.set(code, m);
    }
  }
  return {
    entries, markers: [...markers.values()], totals,
    top_products: dailyMovementTopProducts(entries, rows || [], 10),
  };
}

function reportMeta(body, start, end, rows) {
  const metadata = body.metadata && typeof body.metadata === "object" ? body.metadata : {};
  if (!metadata.from_date) metadata.from_date = start;
  if (!metadata.to_date) metadata.to_date = end;
  const totals = body.totals && typeof body.totals === "object" ? body.totals : {};
  return { metadata, totals, rows };
}

export async function buildSpoilageReconciliation(env, rows, start, end) {
  const copos = new Map();
  for (const row of rows || []) {
    const code = codeOf(row);
    if (!code) continue;
    const rawSpoiled = rowNum(row, "qty_spoiled");
    if (!(rawSpoiled > 0)) continue;
    const units = roundUnits(rawSpoiled);
    const key = canonicalFor(code);
    const rec = copos.get(key) || {
      code, description: cleanText(row.description || ""),
      copos_spoiled: 0, spoiled_units: 0,
    };
    rec.copos_spoiled += rawSpoiled;
    rec.spoiled_units += units;
    copos.set(key, rec);
  }
  const st = new Map();
  let available = true;
  try {
    const res = await env.DB.prepare(
      `SELECT upc, SUM(COALESCE(thrown_away, 0)) AS st_spoiled, COUNT(*) AS lots,
              MAX(COALESCE(note, '')) AS note
         FROM expirations
        WHERE COALESCE(deleted, 0) = 0 AND COALESCE(thrown_away, 0) > 0
          AND LOWER(COALESCE(entry_mode, 'delivery')) != 'spoilage'
          AND substr(COALESCE(updated_at, recorded_at, ''), 1, 10) >= ?
          AND substr(COALESCE(updated_at, recorded_at, ''), 1, 10) <= ?
        GROUP BY upc`
    ).bind(start, end).all();
    for (const r of res.results || []) {
      const upc = cleanText(r.upc);
      if (!upc) continue;
      const key = canonicalFor(upc);
      const rec = st.get(key) || { upc, st_spoiled: 0, lots: 0, description: "" };
      rec.st_spoiled += Math.trunc(Number(r.st_spoiled || 0));
      rec.lots += Number(r.lots || 0);
      if (!rec.description) rec.description = cleanText(r.note || "");
      st.set(key, rec);
    }
  } catch (_) {
    available = false;
  }
  const outRows = [];
  const keys = [...new Set([...copos.keys(), ...st.keys()])].sort();
  for (const key of keys) {
    const c = copos.get(key) || {};
    const sr = st.get(key) || {};
    const coposUnits = Math.trunc(Number(c.spoiled_units || 0));
    const stUnits = Number(sr.st_spoiled || 0);
    const diff = coposUnits - stUnits;
    const status = diff === 0 ? "matched" : (diff > 0 ? "copos_higher" : "spoilage_tracker_higher");
    outRows.push({
      canonical_key: key,
      code: cleanText(c.code || sr.upc || ""),
      description: cleanText(c.description || sr.description || ""),
      copos_spoiled: Number(c.copos_spoiled || 0),
      copos_units: coposUnits,
      spoilage_tracker_spoiled: stUnits,
      difference: diff,
      status,
      lot_count: Number(sr.lots || 0),
    });
  }
  const matched = outRows.filter((r) => r.status === "matched").length;
  const coposHigher = outRows.filter((r) => r.status === "copos_higher").length;
  const stHigher = outRows.filter((r) => r.status === "spoilage_tracker_higher").length;
  return {
    available, period_start: start, period_end: end, rows: outRows,
    summary: {
      items: outRows.length, matched, copos_higher: coposHigher,
      spoilage_tracker_higher: stHigher,
      copos_units: outRows.reduce((s, r) => s + r.copos_units, 0),
      spoilage_tracker_units: outRows.reduce((s, r) => s + r.spoilage_tracker_spoiled, 0),
      difference_units: outRows.reduce((s, r) => s + r.difference, 0),
      needs_review: coposHigher + stHigher, spoilage_available: available,
    },
  };
}

export async function handleDailyMovementPreview(request, env, auth) {
  if (!canWrite(auth)) {
    return apiError("forbidden", "Your account cannot apply daily movement.", 403);
  }
  const body = await readJson(request);
  if (!body || !Array.isArray(body.rows)) {
    return apiError("bad_request", "Invalid daily movement preview body (rows required).", 400);
  }
  if (body.rows.length > 2000) {
    return apiError("bad_input", "Too many rows in one preview (max 2000).", 400);
  }
  let start, end;
  try { ({ start, end } = validPeriod(body)); }
  catch (err) { return apiError("bad_input", err.message, 400); }
  const catalog = await loadBridgeCatalog(env, auth);
  let dbSlugs;
  try { dbSlugs = resolveScope(body.db_slugs, catalog); }
  catch (err) { return apiError("bad_input", err.message, 400); }
  const index = buildIndex(catalog, dbSlugs);
  const applied = await appliedForPeriod(env, start, end);
  const matchedUpcs = [];
  for (const row of body.rows) {
    const code = codeOf(row);
    if (!code) continue;
    const local = pickProduct(index, code);
    if (local && local.upc) matchedUpcs.push(local.upc);
  }
  const spoilageSplits = await loadSpoilageSplits(env, matchedUpcs);
  const { entries, markers, totals, top_products } = summarizeRows(body.rows, index, applied, spoilageSplits);
  const addNewDefault = body.add_new_default !== false;
  let defaultNewItems = [];
  let defaultNewKeys = new Set();
  if (addNewDefault) {
    const notFoundCodes = entries.filter((e) => e.status === "not_found").map((e) => e.code);
    defaultNewItems = buildDefaultNewItems(body.rows, catalog, notFoundCodes, "daily_movement");
    defaultNewKeys = new Set(defaultNewItems.map((it) => canonicalFor(it.upc)));
    for (const e of entries) {
      if (e.status === "not_found") e.default_new = defaultNewKeys.has(canonicalFor(e.code));
    }
    totals.default_new = defaultNewItems.length;
  } else {
    for (const e of entries) if (e.status === "not_found") e.default_new = false;
    totals.default_new = 0;
  }
  // New Default rows are created from unmatched codes on first apply; mark
  // their preview markers as source "Default" now so the following apply
  // inserts that source and an identical re-apply sees no marker change.
  for (const m of markers) {
    if (!cleanText(m.source_db || "") && defaultNewKeys.has(canonicalFor(m.upc))) {
      m.source_db = "Default";
    }
  }
  const defaultItemsOut = defaultNewItems.map((it) => ({
    upc: it.upc, title: it.title, brand: it.brand, vendor: it.vendor,
    size: it.size, srp: it.srp, cost: it.cost,
  }));
  let spoilageReconciliation = { available: false, rows: [], summary: {} };
  try {
    spoilageReconciliation = await buildSpoilageReconciliation(env, body.rows, start, end);
  } catch (_) { /* preview still works without spoilage reconciliation */ }
  return json({
    ok: true, period_start: start, period_end: end,
    metadata: (body.metadata && typeof body.metadata === "object") ? body.metadata : {},
    report_totals: (body.totals && typeof body.totals === "object") ? body.totals : {},
    totals, entries: entries.slice(0, 400), entries_total: entries.length,
    default_new_items: defaultItemsOut,
    top_products, markers,
    spoilage_marker_count: markers.filter((m) => Number(m.spoiled_units) > 0).length,
    spoilage_reconciliation: spoilageReconciliation,
    source: cleanText(body.source || ""),
  });
}

function movementUpsertStatement(env, row, start, end, sourceFile, now, actor) {
  const code = codeOf(row);
  const cols = [
    "period_start", "period_end", "canonical_key", "item_code", "description", "brand",
    "pack_size", "vendor_code", "vendor_sku", "category_code", "department", "item_location",
    "current_unit_srp", "current_unit_cost", "qty_sold", "qty_sold_on_sale", "total_srp",
    "total_cogs", "gross_profit", "qty_low", "qty_spoiled", "qty_case", "raw_json",
    "source_file", "imported_at",
  ];
  const rawJson = (() => { try { return JSON.stringify(row); } catch (_) { return "{}"; } })();
  const vals = [
    start, end, canonicalFor(code), code, cleanText(row.description), cleanText(row.brand),
    cleanText(row.pack_size), cleanText(row.vendor_code), cleanText(row.vendor_sku),
    cleanText(row.category_code), cleanText(row.department), cleanText(row.item_location),
    rowVal(row, "current_unit_srp"), rowVal(row, "current_unit_cost"),
    rowNum(row, "qty_sold"), rowNum(row, "qty_sold_on_sale"), rowVal(row, "total_srp"),
    rowVal(row, "total_cogs"), rowVal(row, "gross_profit"), rowVal(row, "qty_low"),
    rowNum(row, "qty_spoiled"), rowVal(row, "qty_case"), rawJson, sourceFile, now,
  ];
  const setClause = cols.slice(4).map((c) => `${c} = excluded.${c}`).join(", ");
  return env.DB.prepare(
    `INSERT INTO copos_daily_movements(${cols.join(", ")})
     VALUES(${cols.map(() => "?").join(", ")})
     ON CONFLICT(period_start, period_end, item_code) DO UPDATE SET ${setClause}`
  ).bind(...vals);
}

export async function handleDailyMovementApply(request, env, auth) {
  if (!canWrite(auth)) {
    return apiError("forbidden", "Your account cannot apply daily movement.", 403);
  }
  const body = await readJson(request);
  if (!body || !Array.isArray(body.rows)) {
    return apiError("bad_request", "Invalid daily movement body (rows required).", 400);
  }
  if (body.rows.length > 500) {
    return apiError("bad_input", "Too many rows in one apply batch (max 500).", 400);
  }
  let start, end;
  try { ({ start, end } = validPeriod(body)); }
  catch (err) { return apiError("bad_input", err.message, 400); }
  const final = body.final === true;
  const markerSet = final && Array.isArray(body.marker_set)
    ? new Set(body.marker_set.map((x) => cleanText(x)).filter(Boolean)) : null;
  const catalog = await loadBridgeCatalog(env, auth);
  let dbSlugs;
  try { dbSlugs = resolveScope(body.db_slugs, catalog); }
  catch (err) { return apiError("bad_input", err.message, 400); }
  const index = buildIndex(catalog, dbSlugs);
  const sourceFile = cleanText(body.source_file || "");
  const now = nowIso();
  const actor = actorLabel(auth);
  const rev = await nextRev(env);
  const applied = await appliedForPeriod(env, start, end);

  const rows = body.rows.filter((r) => codeOf(r));
  const matched = [];
  const unmatched = [];
  for (const row of rows) {
    const code = codeOf(row);
    const local = pickProduct(index, code);
    if (local) matched.push({ row, code, local });
    else unmatched.push({ row, code });
  }
  const fresh = await prefetchFreshProducts(env, matched.map((m) => ({
    dbSlug: m.local.db_slug, upc: m.local.upc,
  })));

  // Existing spoilage rows for the matched UPCs (tracked stock lots), plus
  // all daily-marker rows for this report period (including soft-deleted ones
  // so a marker can be revived without violating the client_key uniqueness).
  const upcList = [...new Set(matched.map((m) => m.local.upc).filter(Boolean))];
  const spoilageByUpc = new Map();
  for (let i = 0; i < upcList.length; i += 45) {
    const chunk = upcList.slice(i, i + 45);
    const res = await env.DB.prepare(
      `SELECT id, upc, expiration_date, quantity, source_db, location, entry_mode,
              thrown_away, note, client_key, recorded_at, updated_at, deleted, rev, created_by,
              updated_by, field_updates
         FROM expirations
        WHERE upc IN (${chunk.map(() => "?").join(",")}) AND deleted = 0`
    ).bind(...chunk).all();
    for (const r of res.results || []) {
      if (!spoilageByUpc.has(r.upc)) spoilageByUpc.set(r.upc, []);
      spoilageByUpc.get(r.upc).push(r);
    }
  }
  const existingMarkers = new Map();
  const prefix = markerPrefix(start, end);
  const existingMarkerRes = await env.DB.prepare(
    `SELECT id, upc, expiration_date, quantity, source_db, location, entry_mode,
            thrown_away, note, client_key, deleted, rev, field_updates
       FROM expirations WHERE client_key LIKE ?`
  ).bind(`${prefix}%`).all();
  for (const r of existingMarkerRes.results || []) existingMarkers.set(r.client_key, r);
  const spoilageSplits = spoilageSplitsFromRows(spoilageByUpc);

  const statements = [];
  const items = [];
  let updated = 0, unchanged = 0, missing = 0, markersChanged = 0, appliedRecorded = 0;
  let negative = 0;
  let defaultAdded = 0, defaultSkipped = 0;
  const negativeItems = [];
  const reconcileQueue = [];
  const markersInChunk = new Map();
  for (const { row, code, local } of matched) {
    const soldRaw = rowNum(row, "qty_sold");
    const spoiledRaw = rowNum(row, "qty_spoiled");
    const soldUnits = roundUnits(soldRaw);
    const spoiledUnits = roundUnits(spoiledRaw);
    const rowFresh = fresh.get(productKey(local.db_slug, local.upc));
    if (!rowFresh) {
      missing += 1;
      items.push({ code, upc: local.upc, db: local.source_db || local.db_slug, status: "missing_local" });
      continue;
    }
    const priorKey = productKey(local.db_slug, local.upc);
    const prior = applied.get(priorKey) || {};
    const priorSold = roundUnits(prior.qty_sold_applied);
    const priorSpoiled = roundUnits(prior.qty_spoiled_applied);
    const deltaSold = soldUnits - priorSold;
    const deltaSpoiled = spoiledUnits - priorSpoiled;
    const oldTotal = Math.trunc(Number(rowFresh.quantity_on_hand || 0) || 0);
    let oldBack = Math.max(0, Math.trunc(Number(rowFresh.back_stock || 0) || 0));
    if (rowFresh.back_stock === undefined && rowFresh.shelf_stock === undefined) oldBack = 0;
    const sp = spoilageSplits.get(String(local.upc));
    if (sp && sp.shelf + sp.backstock === oldTotal && oldTotal >= 0) oldBack = sp.backstock;
    const target = oldTotal - deltaSold - deltaSpoiled;
    const { shelf: newShelf, back: newBack } = splitForTarget(target, oldBack);
    const updates = { quantity_on_hand: target, shelf_stock: newShelf, back_stock: newBack };
    const changed = changedUpdateFields(rowFresh, updates);
    if (changed.length) {
      const write = {
        ...updates, updated_at: now, updated_by: actor, rev,
        field_updates: mergeFieldMeta(rowFresh.field_updates, changed, actor, now, rev),
      };
      statements.push(env.DB.prepare(
        `UPDATE inventory_products SET ${Object.keys(write).map((k) => `${k} = ?`).join(", ")}
          WHERE db_slug = ? AND upc = ? AND deleted = 0`
      ).bind(...Object.values(write), local.db_slug, local.upc));
      updated += 1;
      if (target < 0) {
        negative += 1;
        if (negativeItems.length < 200) {
          negativeItems.push({
            upc: local.upc, code, db: local.source_db || local.db_slug,
            old_qty: oldTotal, new_qty: target, description: cleanText(row.description),
          });
        }
      }
      reconcileQueue.push({
        upc: local.upc, shelf: newShelf, backstock: newBack,
        sourceDb: local.source_db || local.db_slug, code,
      });
      items.push({
        code, upc: local.upc, db: local.source_db || local.db_slug, status: "updated",
        old_qty: oldTotal, qty: target, shelf_stock: newShelf, back_stock: newBack,
        sold_units: soldUnits, spoiled_units: spoiledUnits,
      });
    } else {
      unchanged += 1;
      items.push({
        code, upc: local.upc, db: local.source_db || local.db_slug, status: "unchanged",
        qty: target, sold_units: soldUnits, spoiled_units: spoiledUnits,
      });
    }
    if (!prior || priorSold !== soldUnits || priorSpoiled !== spoiledUnits) {
      statements.push(env.DB.prepare(
        `INSERT INTO copos_daily_movement_applied(
           period_start, period_end, db_slug, upc, qty_sold_applied,
           qty_spoiled_applied, updated_at, updated_by)
         VALUES(?,?,?,?,?,?,?,?)
         ON CONFLICT(period_start, period_end, db_slug, upc) DO UPDATE SET
           qty_sold_applied = excluded.qty_sold_applied,
           qty_spoiled_applied = excluded.qty_spoiled_applied,
           updated_at = excluded.updated_at,
           updated_by = excluded.updated_by`
      ).bind(start, end, local.db_slug, local.upc, soldUnits, spoiledUnits, now, actor));
      appliedRecorded += 1;
    }
    if (/^\d+$/.test(code) && spoiledUnits > 0) {
      const m = markersInChunk.get(code) || {
        upc: code, description: cleanText(row.description), spoiled_units: 0,
        source_db: local.source_db || local.db_slug || "",
      };
      m.spoiled_units += spoiledUnits;
      if (!m.source_db) m.source_db = local.source_db || local.db_slug || "";
      markersInChunk.set(code, m);
    }
  }
  // Unmatched rows with spoiled units still get a thrown-away marker so the
  // daily spoilage numbers are complete (deli/service items etc.).
  for (const { row, code } of unmatched) {
    const spoiledUnits = roundUnits(rowNum(row, "qty_spoiled"));
    if (/^\d+$/.test(code) && spoiledUnits > 0) {
      const m = markersInChunk.get(code) || {
        upc: code, description: cleanText(row.description), spoiled_units: 0, source_db: "",
      };
      m.spoiled_units += spoiledUnits;
      markersInChunk.set(code, m);
    }
  }

  // New movement UPCs go automatically into the Default database (unless the
  // caller explicitly opted out) so un-scanned register items can be sorted
  // into their proper aisle/category later.  Only codes absent from every
  // catalog database are candidates.  Record this period's applied totals on
  // the new Default rows so a re-import of the same report is idempotent.
  const addNewDefault = body.add_new_default !== false;
  const defaultNewItems = addNewDefault
    ? buildDefaultNewItems(rows, catalog, unmatched.map((u) => u.code), "daily_movement")
    : [];
  if (defaultNewItems.length) {
    const hasDefaultDb = (catalog.databases || []).some((d) => d.slug === "default");
    if (!hasDefaultDb) {
      const maxSort = Math.max(0, ...(catalog.databases || []).map((d) => Number(d.sort_order || 0)));
      statements.push(env.DB.prepare(
        `INSERT INTO inventory_databases(
           slug, label, sort_order, created_at, updated_at, rev, deleted)
         VALUES('default', 'Default', ?, ?, ?, 1, 0)
         ON CONFLICT(slug) DO UPDATE SET
           deleted = 0,
           updated_at = excluded.updated_at`
      ).bind(maxSort + 1, now, now));
    }
    const unmatchedByKey = new Map();
    for (const u of unmatched) {
      const key = canonicalFor(u.code);
      if (!unmatchedByKey.has(key)) unmatchedByKey.set(key, u);
    }
    for (const item of defaultNewItems) {
      const key = canonicalFor(item.upc);
      const u = unmatchedByKey.get(key);
      const soldUnits = roundUnits(rowNum(u && u.row, "qty_sold"));
      const spoiledUnits = roundUnits(rowNum(u && u.row, "qty_spoiled"));
      statements.push(env.DB.prepare(
        `INSERT INTO inventory_products(
           db_slug, upc, title, brand, vendor, description, category, gpc_category,
           size, image_url, srp, cost, shelf_stock, back_stock, discontinued,
           manually_populated, allergens, ingredients, nutriments, lookup_status,
           lookup_sources, quantity_on_hand, last_scanned_at, created_at, updated_at,
           rev, deleted, created_by, updated_by, field_updates)
         VALUES('default', ?, ?, ?, ?, '', '', '', ?, '', ?, ?, 0, 0, 0, 0,
               '', '', '', 'not_found', '', 0, '', ?, ?, ?, 0, ?, ?, '{}')
         ON CONFLICT(db_slug, upc) DO NOTHING`
      ).bind(
        item.upc, item.title, item.brand, item.vendor, item.size,
        item.srp, item.cost, now, now, rev, actor, actor,
      ));
      defaultAdded += 1;
      statements.push(env.DB.prepare(
        `INSERT INTO copos_daily_movement_applied(
           period_start, period_end, db_slug, upc, qty_sold_applied,
           qty_spoiled_applied, updated_at, updated_by)
         VALUES(?,?,?,?,?,?,?,?)
         ON CONFLICT(period_start, period_end, db_slug, upc) DO UPDATE SET
           qty_sold_applied = excluded.qty_sold_applied,
           qty_spoiled_applied = excluded.qty_spoiled_applied,
           updated_at = excluded.updated_at,
           updated_by = excluded.updated_by`
      ).bind(start, end, "default", item.upc, soldUnits, spoiledUnits, now, actor));
      appliedRecorded += 1;
    }
  }
  const defaultNewKeys = new Set(defaultNewItems.map((it) => canonicalFor(it.upc)));
  for (const marker of markersInChunk.values()) {
    if (!cleanText(marker.source_db || "") && defaultNewKeys.has(canonicalFor(marker.upc))) {
      marker.source_db = "Default";
    }
  }

  // Store every daily movement row (matched or not) for suite reporting.
  for (const row of rows) {
    statements.push(movementUpsertStatement(env, row, start, end, sourceFile, now, actor));
  }
  // Report metadata/totals snapshot.
  const metadata = (body.metadata && typeof body.metadata === "object") ? body.metadata : {};
  if (!metadata.from_date) metadata.from_date = start;
  if (!metadata.to_date) metadata.to_date = end;
  const totals = (body.totals && typeof body.totals === "object") ? body.totals : {};
  statements.push(env.DB.prepare(
    `INSERT INTO copos_daily_movement_reports(
       period_start, period_end, metadata_json, totals_json, source_file, imported_at, imported_by)
     VALUES(?,?,?,?,?,?,?)
     ON CONFLICT(period_start, period_end) DO UPDATE SET
       metadata_json = excluded.metadata_json, totals_json = excluded.totals_json,
       source_file = excluded.source_file, imported_at = excluded.imported_at,
       imported_by = excluded.imported_by`
  ).bind(start, end, JSON.stringify(metadata), JSON.stringify(totals), sourceFile, now, actor));

  // Upsert this chunk's positive spoilage markers as entry_mode='spoilage'
  // (quantity == thrown_away => zero remaining, excluded from stock math).
  for (const [upc, marker] of markersInChunk) {
    const qty = Math.max(0, Math.round(Number(marker.spoiled_units) || 0));
    if (!qty) continue;
    const key = markerKey(start, end, upc);
    const note = markerNote(start, end, qty, marker.description);
    const source = cleanText(marker.source_db || "");
    const ex = existingMarkers.get(key) || null;
    if (ex) {
      const exDeleted = Number(ex.deleted || 0) > 0;
      const exQty = Number(ex.quantity || 0);
      const exThrown = Number(ex.thrown_away || 0);
      const exMode = cleanText(ex.entry_mode).toLowerCase();
      const exSource = cleanText(ex.source_db || "");
      const exNote = String(ex.note || "");
      if (exDeleted || exQty !== qty || exThrown !== qty || exMode !== "spoilage"
          || exNote !== note || (source && exSource !== source)) {
        statements.push(env.DB.prepare(
          `UPDATE expirations
              SET quantity = ?, thrown_away = ?, source_db = ?, note = ?,
                  entry_mode = 'spoilage', location = 'shelf', expiration_date = ?,
                  deleted = 0, updated_at = ?, updated_by = ?, rev = ?,
                  field_updates = ?
            WHERE id = ?`
        ).bind(
          qty, qty, source || exSource, note, end, now, actor, rev,
          mergeFieldMeta(ex.field_updates, ["quantity", "thrown_away", "source_db", "note", "entry_mode"], actor, now, rev),
          Number(ex.id),
        ));
        markersChanged += 1;
      }
    } else {
      statements.push(env.DB.prepare(
        `INSERT INTO expirations(
           upc, expiration_date, quantity, source_db, location, entry_mode,
           thrown_away, note, recorded_at, updated_at, client_key, rev, deleted,
           created_by, updated_by, field_updates)
         VALUES(?,?,?,?, 'shelf', 'spoilage', ?,?,?,?,?,?, 0, ?, ?, '{}')`
      ).bind(
        upc, end, qty, source, qty, note, now, now, key, rev, actor, actor,
      ));
      existingMarkers.set(key, { id: null, client_key: key, upc, quantity: qty, thrown_away: qty, deleted: 0 });
      markersChanged += 1;
    }
  }

  // On the final chunk remove stale daily markers no longer present in the
  // report (Qty Spoiled corrected to zero / item removed).
  if (final && markerSet) {
    for (const ex of existingMarkers.values()) {
      if (Number(ex.deleted || 0) > 0) continue;
      const upc = cleanText(ex.upc);
      if (!upc || markerSet.has(upc)) continue;
      if (!String(ex.client_key || "").startsWith(prefix)) continue;
      statements.push(env.DB.prepare(
        `UPDATE expirations SET deleted = 1, deleted_at = '', rev = ?, updated_at = ?, updated_by = ?
          WHERE id = ? AND deleted = 0 AND COALESCE(entry_mode, 'delivery') = 'spoilage'`
      ).bind(rev, now, actor, Number(ex.id)));
      markersChanged += 1;
    }
  }

  for (let i = 0; i < statements.length; i += BATCH) {
    await env.DB.batch(statements.slice(i, i + BATCH));
  }
  // Existing tracked spiilage lots must match the new inventory stock totals.
  // (Informational spoilage markers are excluded inside stock_parity.)
  let reconciled = 0;
  for (const item of reconcileQueue) {
    const stockRows = (spoilageByUpc.get(item.upc) || []).filter(
      (r) => cleanText(r.entry_mode).toLowerCase() !== "spoilage");
    if (!stockRows.length) continue;
    const res = await reconcileSpoilageStockFromInventory(env, {
      upc: item.upc, shelf: item.shelf, backstock: item.backstock,
      sourceDb: item.sourceDb, auth, actor, create: false,
    });
    if (res && (res.changed || res.ok)) reconciled += 1;
  }
  if (final || rows.length) {
  await logActivity(env, auth, "copos-bridge-daily-movement", {
    target: `${start}|${end}`,
    detail: `daily movement ${start} → ${end}: inventory updated ${updated}, unchanged ${unchanged}, not found ${unmatched.length}, default added ${defaultAdded}, negative ${negative}, spoilage markers changed ${markersChanged}, movement rows ${rows.length}`,
  });
  }
  return json({
  ok: true, period_start: start, period_end: end,
  rows: rows.length, matched: matched.length, not_found: unmatched.length,
  default_new: defaultNewItems.length, default_added: defaultAdded,
  default_skipped: defaultSkipped, default_items: defaultNewItems.map((it) => it.upc),
  missing_local: missing, updated, unchanged, applied_recorded: appliedRecorded,
  negative, negative_items: negativeItems,
  spoilage_reconciled: reconciled, spoilage_markers: markersChanged,
  spoilage_marker_count: markersInChunk.size,
  items: items.slice(0, 200),
  });
}

export async function handleDailyMovementList(env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  const date = cleanText(url.searchParams.get("date") || "");
  const from = cleanText(url.searchParams.get("from") || "");
  const to = cleanText(url.searchParams.get("to") || "");
  const upc = cleanText(url.searchParams.get("upc") || "").replace(/^'/, "");
  const rawLimit = Number.parseInt(url.searchParams.get("limit") || "500", 10);
  const limit = Number.isFinite(rawLimit) ? Math.min(2000, Math.max(1, rawLimit)) : 500;
  const repWhere = [];
  const repParams = [];
  if (date) { repWhere.push("period_end = ?"); repParams.push(date); }
  if (from) { repWhere.push("period_end >= ?"); repParams.push(from); }
  if (to) { repWhere.push("period_end <= ?"); repParams.push(to); }
  const repSql = `SELECT * FROM copos_daily_movement_reports
                  ${repWhere.length ? `WHERE ${repWhere.join(" AND ")}` : ""}
                  ORDER BY period_end DESC, imported_at DESC LIMIT 120`;
  const reportsRes = await env.DB.prepare(repSql).bind(...repParams).all();
  const reports = (reportsRes.results || []).map((r) => {
    let metadata = {};
    let totals = {};
    try { metadata = JSON.parse(r.metadata_json || "{}"); } catch (_) { metadata = {}; }
    try { totals = JSON.parse(r.totals_json || "{}"); } catch (_) { totals = {}; }
    return { ...r, metadata, totals };
  });
  const rowWhere = [];
  const rowParams = [];
  if (date) { rowWhere.push("period_end = ?"); rowParams.push(date); }
  if (from) { rowWhere.push("period_end >= ?"); rowParams.push(from); }
  if (to) { rowWhere.push("period_end <= ?"); rowParams.push(to); }
  if (upc) { rowWhere.push("item_code = ?"); rowParams.push(upc); }
  const rowSql = `SELECT * FROM copos_daily_movements
                  ${rowWhere.length ? `WHERE ${rowWhere.join(" AND ")}` : ""}
                  ORDER BY period_end DESC, description COLLATE NOCASE, item_code LIMIT ?`;
  const rowRes = await env.DB.prepare(rowSql).bind(...rowParams, limit).all();
  const movements = (rowRes.results || []).map((r) => {
    let raw = null;
    try { raw = JSON.parse(r.raw_json || "null"); } catch (_) { raw = null; }
    return { ...r, raw };
  });
  return json({ ok: true, reports, movements, limit, filters: { date, from, to, upc } });
}
