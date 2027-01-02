// CoPOS Option 3.21 Daily Sales (Movement) By Item report parser + preview.
// Shared by the web bridge page, Worker tests and pure JS previews.
import {
  DAILY_MOVEMENT_COLUMNS, DAILY_MOVEMENT_NUMERIC_KEYS, cleanText, parseNumber,
  canonicalCode, parseDateIso, normalizeCatalog, isZeroPaddedPlu, pluCrossCheckCanonicalKeys,
} from "./format.js";

const COL_KEYS = DAILY_MOVEMENT_COLUMNS.map(([k]) => k);
const HEADER_MAP = new Map(DAILY_MOVEMENT_COLUMNS.map(([k, label]) => [
  cleanText(label).toLowerCase().replace(/\s+/g, " "), k,
]));
const TEXT_KEYS = new Set(COL_KEYS.filter((k) => !DAILY_MOVEMENT_NUMERIC_KEYS.has(k)));
const DATE_KEYS = ["last_sold_on", "gen_sale_starts", "gen_sale_ends", "mo_sale_starts", "mo_sale_ends"];

function splitCells(line) {
  return String(line ?? "").replace(/\r$/, "").split("\t").map((c) => cleanText(c));
}

function reportDate(raw) {
  const s = cleanText(raw).replace(/\s+(Mon|Tue|Wed|Thu|Fri|Sat|Sun)$/i, "");
  if (!s) return "";
  const iso = parseDateIso(s);
  if (iso) return iso;
  const m = /^([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})$/.exec(s);
  if (!m) return "";
  const months = {
    jan: 1, january: 1, feb: 2, february: 2, mar: 3, march: 3, apr: 4, april: 4,
    may: 5, jun: 6, june: 6, jul: 7, july: 7, aug: 8, august: 8,
    sep: 9, sept: 9, september: 9, oct: 10, october: 10, nov: 11, november: 11,
    dec: 12, december: 12,
  };
  const mo = months[m[1].toLowerCase()];
  const d = Number(m[2]);
  const y = Number(m[3]);
  if (!mo || d < 1 || d > 31) return "";
  return `${String(y).padStart(4, "0")}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

function reportCreated(raw) {
  const s = cleanText(raw);
  const m = /([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\s+at\s+(\d{1,2}):(\d{2})\s*(AM|PM)?/i.exec(s);
  if (!m) return "";
  const date = reportDate(`${m[1]} ${m[2]}, ${m[3]}`);
  if (!date) return "";
  let hour = Number(m[4]);
  if (m[6] && m[6].toUpperCase() === "PM" && hour < 12) hour += 12;
  if (m[6] && m[6].toUpperCase() === "AM" && hour === 12) hour = 0;
  return `${date}T${String(hour).padStart(2, "0")}:${String(m[5]).padStart(2, "0")}`;
}

/** Parse a CoPOS Option 3.21 report into metadata, rows and report totals. */
export function parseDailyMovementReport(text) {
  const lines = String(text ?? "").replace(/^\ufeff/, "").split(/\r?\n/);
  let headerIdx = -1;
  let colKeys = [];
  for (let i = 0; i < Math.min(lines.length, 48); i += 1) {
    const cells = splitCells(lines[i]);
    if (!cells.length || cleanText(cells[0]).toLowerCase() !== "item code") continue;
    const norm = cells.map((c) => c.toLowerCase().replace(/\s+/g, " "));
    if (!norm.includes("qty sold") || !norm.includes("qty spoiled")) continue;
    headerIdx = i;
    colKeys = cells.map((c) => {
      const key = HEADER_MAP.get(cleanText(c).toLowerCase().replace(/\s+/g, " "));
      return key || null;
    });
    break;
  }
  if (headerIdx < 0) {
    throw new Error("Daily movement report header (Item Code + Qty Sold + Qty Spoiled) was not found.");
  }
  const metadata = {
    title: "", created_on: "", created_on_raw: "", sorted_by: "",
    from_date: "", to_date: "", from_date_raw: "", to_date_raw: "",
    vendor_filter: "", brand_filter: "", category_filter: "", departments: "",
    basis: "", include_spoilage_figures: false, include_sale_sales: false,
    summary: {},
  };
  for (let i = 0; i < headerIdx; i += 1) {
    const line = cleanText(lines[i]);
    const low = line.toLowerCase();
    if (low.startsWith("source ")) metadata.title = line;
    else if (low.startsWith("created on ")) {
      metadata.created_on_raw = line.slice("Created On ".length).trim();
      metadata.created_on = reportCreated(metadata.created_on_raw);
    } else if (low.startsWith("sorted by ")) metadata.sorted_by = line.slice("Sorted By ".length).trim();
    else if (low.startsWith("from date ")) {
      metadata.from_date_raw = line.slice("From Date ".length).trim();
      metadata.from_date = reportDate(metadata.from_date_raw);
    } else if (low.startsWith("thru date ")) {
      metadata.to_date_raw = line.slice("Thru Date ".length).trim();
      metadata.to_date = reportDate(metadata.to_date_raw);
    } else if (low.startsWith("for vendor ")) metadata.vendor_filter = line.slice("For Vendor ".length).trim();
    else if (low.startsWith("for brand ")) metadata.brand_filter = line.slice("For Brand ".length).trim();
    else if (low.startsWith("for category ")) metadata.category_filter = line.slice("For Category ".length).trim();
    else if (low.startsWith("for dept(s) ")) metadata.departments = line.slice("For Dept(s) ".length).trim();
    else if (low.startsWith("use: ")) metadata.basis = line.slice("Use: ".length).trim();
    else if (low === "include spoilage figures") metadata.include_spoilage_figures = true;
    else if (low === "incl s/o sales") metadata.include_sale_sales = true;
    else if (low.startsWith("#sold")) metadata.summary.qty_sold = parseNumber(line.split(/\s+/).pop());
    else if (line.startsWith("$Sold")) metadata.summary.sales_amount = parseNumber(line.split(/\s+/).pop());
    else if (line.startsWith("$Cost")) metadata.summary.cost_amount = parseNumber(line.split(/\s+/).pop());
    else if (line.startsWith("$Profit")) metadata.summary.profit_amount = parseNumber(line.split(/\s+/).pop());
    else if (low.startsWith("avg margin")) metadata.summary.avg_margin = parseNumber(line.split(/\s+/).pop());
  }
  const rows = [];
  const totals = {};
  for (let i = headerIdx + 1; i < lines.length; i += 1) {
    if (!lines[i].trim()) continue;
    const cells = splitCells(lines[i]);
    if (!cells.length || !cells.some(Boolean)) continue;
    if (cells[0].toLowerCase().startsWith("report totals")) {
      cells.forEach((cell, col) => {
        const key = colKeys[col];
        if (!key) return;
        totals[key] = TEXT_KEYS.has(key) ? cell : parseNumber(cell);
      });
      continue;
    }
    const raw = {};
    cells.forEach((cell, col) => {
      const key = colKeys[col];
      if (!key) return;
      raw[key] = TEXT_KEYS.has(key) ? cell : parseNumber(cell);
    });
    const code = cleanText(raw.code).replace(/^'/, "").trim();
    if (!code) continue;
    raw.code = code;
    raw.description = cleanText(raw.description).replace(/^'/, "").trim();
    raw.qty_sold = raw.qty_sold ?? 0;
    raw.qty_spoiled = raw.qty_spoiled ?? 0;
    for (const k of DATE_KEYS) {
      if (raw[k]) raw[k] = parseDateIso(raw[k]) || cleanText(raw[k]);
    }
    rows.push(raw);
  }
  if (!metadata.from_date || !metadata.to_date) {
    throw new Error("Daily movement report must include From Date and Thru Date.");
  }
  if (metadata.from_date > metadata.to_date) {
    throw new Error("Daily movement report From Date is after Thru Date.");
  }
  return { metadata, rows, totals };
}

export function roundUnits(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.round(n);
}

function splitForTarget(target, oldBack = 0) {
  const total = Math.trunc(Number(target) || 0);
  if (total < 0) return { shelf: total, back: 0 };
  const back = Math.min(Math.max(0, Math.trunc(Number(oldBack) || 0)), total);
  return { shelf: total - back, back };
}

function localStock(p) {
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

/** Top N products by Qty Sold for the daily movement preview breakdown. */
export function dailyMovementTopProducts(entries, rows, limit = 10) {
  const byCode = new Map();
  for (const row of rows || []) {
    const code = cleanText(row && (row.item_code ?? row.code)).replace(/^'/, "").trim();
    if (code && !byCode.has(code)) byCode.set(code, row);
  }
  const ranked = [...(entries || [])].sort((a, b) =>
    (Number(b.qty_sold) || 0) - (Number(a.qty_sold) || 0)
    || (Number(b.qty_spoiled) || 0) - (Number(a.qty_spoiled) || 0)
    || String(a.code || "").localeCompare(String(b.code || "")));
  return ranked.slice(0, Math.max(0, limit)).map((entry, idx) => {
    const row = byCode.get(String(entry.code || "")) || {};
    const target = entry.target_qty;
    return {
      rank: idx + 1,
      code: String(entry.code || ""),
      description: entry.description || row.description || "",
      brand: row.brand || "",
      qty_sold: Number(entry.qty_sold || 0),
      sold_units: Number(entry.sold_units || 0),
      qty_sold_on_sale: Number(row.qty_sold_on_sale || 0),
      qty_spoiled: Number(entry.qty_spoiled || 0),
      spoiled_units: Number(entry.spoiled_units || 0),
      total_srp: Number(row.total_srp || 0),
      status: entry.status || "",
      matched: entry.status !== "not_found",
      local_db: entry.local?.db || entry.local?.db_slug || entry.source_db || "",
      current_qty: entry.current_qty,
      target_qty: target,
      units: Number(entry.qty_sold || 0),
      secondary: Number(row.qty_sold_on_sale || 0),
      tertiary: Number(entry.qty_spoiled || 0),
      amount: Number(row.total_srp || 0),
      db: entry.local?.db || entry.local?.db_slug || entry.source_db || "",
      stock: target,
      negative: target !== undefined && target !== null && Number(target) < 0,
    };
  });
}

/** Top N products by 6-month units sold for the legacy movement preview. */
export function movementTopProducts(rows, limit = 10) {
  const ranked = [...(rows || [])].sort((a, b) =>
    (Number(b.sold_6mo) || 0) - (Number(a.sold_6mo) || 0)
    || (Number(b.sold_3mo) || 0) - (Number(a.sold_3mo) || 0)
    || (Number(b.sold_30d) || 0) - (Number(a.sold_30d) || 0)
    || String(a.code || "").localeCompare(String(b.code || "")));
  return ranked.slice(0, Math.max(0, limit)).map((r, idx) => ({
    rank: idx + 1,
    code: r.code || "",
    description: r.description || "",
    brand: r.brand || "",
    units: Number(r.sold_6mo || 0),
    sold_6mo: Number(r.sold_6mo || 0),
    secondary: Number(r.sold_3mo || 0),
    sold_3mo: Number(r.sold_3mo || 0),
    tertiary: Number(r.sold_30d || 0),
    sold_30d: Number(r.sold_30d || 0),
    srp: r.srp,
    amount: r.srp,
    status: r.inactive || "reference",
  }));
}

/**
 * Pure preview without prior-applied awareness (client-side convenience).
 * The bridge page asks the Worker preview endpoint for exact deltas that
 * account for previously applied report quantities.
 */
/** Movement codes are added to Default only when numeric (UPC/PLU style). */
export function isDefaultNewCode(code) {
  const upc = cleanText(code).replace(/^'/, "").trim();
  return Boolean(upc) && /^\d+$/.test(upc);
}

export function defaultMovementProduct(row, source = "daily_movement") {
  if (!row || typeof row !== "object") return null;
  const upc = cleanText(row.item_code ?? row.code).replace(/^'/, "").trim();
  if (!isDefaultNewCode(upc)) return null;
  const isLegacy = source === "movement";
  return {
    upc,
    title: cleanText(row.description),
    brand: cleanText(row.brand),
    vendor: cleanText(isLegacy ? row.vendor : (row.vendor || row.vendor_code)),
    description: "", category: "", gpc_category: "",
    size: isLegacy ? "" : cleanText(row.pack_size),
    image_url: "",
    srp: parseNumber(isLegacy
      ? row.srp
      : (row.current_unit_srp ?? row.unit_srp)),
    cost: parseNumber(isLegacy
      ? row.cost
      : (row.current_unit_cost ?? row.unit_cost)),
    shelf_stock: 0, back_stock: 0, quantity_on_hand: 0,
    discontinued: 0, manually_populated: 0,
    allergens: "", ingredients: "", nutriments: "",
    lookup_status: "not_found", lookup_sources: "",
    source,
  };
}

/** Deduplicated Default products for unmatched movement rows (all DBs checked). */
export function buildDefaultNewItems(rows, catalog, unmatchedCodes = null, source = "daily_movement") {
  const wanted = unmatchedCodes ? new Set([...unmatchedCodes].map((c) => cleanText(c).replace(/^'/, "").trim())) : null;
  const existingKeys = new Set();
  for (const p of (catalog && catalog.products) || []) {
    if (Number(p.deleted || 0) !== 0) continue;
    const upc = cleanText(p.upc);
    const key = canonicalCode(upc) || `RAW:${upc.toUpperCase()}`;
    if (key) existingKeys.add(key);
    if (upc) existingKeys.add(`UPC:${upc}`);
    if (isZeroPaddedPlu(upc)) {
      const titleText = cleanText(p.title || p.description || "");
      const statusText = cleanText(p.lookup_status || "").toLowerCase();
      if (!titleText || statusText === "not_found") {
        for (const alias of pluCrossCheckCanonicalKeys(upc)) existingKeys.add(alias);
      }
    }
  }
  const seen = new Set();
  const items = [];
  for (const row of rows || []) {
    const code = cleanText(row.item_code ?? row.code).replace(/^'/, "").trim();
    if (wanted && !wanted.has(code)) continue;
    const item = defaultMovementProduct(row, source);
    if (!item) continue;
    const key = canonicalCode(item.upc) || `RAW:${item.upc.toUpperCase()}`;
    const candidateKeys = key ? [key] : [];
    if (key && isZeroPaddedPlu(item.upc)) {
      for (const alias of pluCrossCheckCanonicalKeys(item.upc)) {
        if (alias && !candidateKeys.includes(alias)) candidateKeys.push(alias);
      }
    }
    if (!candidateKeys.length || candidateKeys.some((k) => existingKeys.has(k) || seen.has(k))) continue;
    for (const k of candidateKeys) seen.add(k);
    items.push(item);
  }
  return items;
}

export function buildDailyMovementPreview(report, catalog, { db_slugs = null } = {}) {
  const norm = normalizeCatalog(catalog);
  const allowed = db_slugs && db_slugs.length ? new Set(db_slugs) : null;
  const products = norm.products.filter((p) => !allowed || allowed.has(p.source_slug || p.db_slug));
  const byKey = new Map();
  const byPlu = new Map();
  for (const p of products) {
    const key = p.canonical_key || canonicalCode(p.upc);
    if (!key) continue;
    if (!byKey.has(key)) byKey.set(key, []);
    byKey.get(key).push(p);
    if (isZeroPaddedPlu(p.upc)) {
      const titleText = cleanText(p.title || p.description || "");
      const statusText = cleanText(p.lookup_status || "").toLowerCase();
      if (!titleText || statusText === "not_found") {
        for (const pluKey of pluCrossCheckCanonicalKeys(p.upc)) {
          if (!byPlu.has(pluKey)) byPlu.set(pluKey, []);
          byPlu.get(pluKey).push(p);
        }
      }
    }
  }
  const pick = (code) => {
    const key = canonicalCode(code);
    let cands = (byKey.get(key) || []).slice();
    if (!cands.length) {
      const exact = products.filter((p) => p.upc === code);
      cands.push(...exact);
    }
    if (!cands.length && /^PLU:/.test(key)) {
      const cross = (byPlu.get(key) || []).slice();
      if (cross.length && new Set(cross.map((p) => p.upc)).size <= 1) cands = cross;
    }
    if (!cands.length) return null;
    return cands.map((p, idx) => ({
      p, idx, score: [
        Number(p.qty || 0) > 0 ? 1 : 0,
        cleanText(p.source_slug || p.db_slug).toLowerCase() !== "default" ? 1 : 0,
        p.title ? 1 : 0,
        Number(p.qty || 0),
      ],
    })).sort((a, b) => {
      for (let i = 0; i < a.score.length; i += 1) if (a.score[i] !== b.score[i]) return b.score[i] - a.score[i];
      return a.idx - b.idx;
    })[0].p;
  };
  const entries = [];
  const markers = new Map();
  const totals = {
    rows: 0, matched: 0, not_found: 0, updates: 0, unchanged: 0,
    qty_sold: 0, qty_spoiled: 0, matched_qty_sold: 0, matched_qty_spoiled: 0,
    stock_sales_units: 0, stock_spoiled_units: 0, stock_units_before: 0, stock_units_after: 0,
    negative_rows: 0, negative_units: 0,
  };
  for (const row of report.rows || []) {
    const code = cleanText(row.item_code ?? row.code).replace(/^'/, "").trim();
    if (!code) continue;
    totals.rows += 1;
    const soldRaw = Number(row.qty_sold || 0);
    const spoiledRaw = Number(row.qty_spoiled || 0);
    const soldUnits = roundUnits(soldRaw);
    const spoiledUnits = roundUnits(spoiledRaw);
    totals.qty_sold += soldRaw;
    totals.qty_spoiled += spoiledRaw;
    const local = pick(code);
    if (local) {
      const { total, shelf, back } = localStock(local);
      const target = total - soldUnits - spoiledUnits;
      const { shelf: newShelf, back: newBack } = splitForTarget(target, back);
      totals.matched += 1;
      totals.matched_qty_sold += soldRaw;
      totals.matched_qty_spoiled += spoiledRaw;
      totals.stock_units_before += total;
      totals.stock_units_after += target;
      if (target < 0) { totals.negative_rows += 1; totals.negative_units += target; }
      const changed = soldUnits || spoiledUnits;
      if (changed) { totals.updates += 1; totals.stock_sales_units += soldUnits; totals.stock_spoiled_units += spoiledUnits; }
      else totals.unchanged += 1;
      entries.push({
        status: changed ? "update" : "unchanged", code, canonical_key: canonicalCode(code),
        description: row.description || "", qty_sold: soldRaw, qty_spoiled: spoiledRaw,
        sold_units: soldUnits, spoiled_units: spoiledUnits,
        current_qty: total, current_shelf: shelf, current_back: back,
        target_qty: target, target_shelf: newShelf, target_back: newBack,
        delta_qty: target - total, upc: local.upc, db_slug: local.db_slug,
        source_db: local.source_db || local.db_slug, title: local.title || "",
        local: { upc: local.upc, db_slug: local.db_slug, db: local.source_db || local.db_slug,
          title: local.title || "" },
      });
    } else {
      totals.not_found += 1;
      entries.push({ status: "not_found", code, canonical_key: canonicalCode(code),
        description: row.description || "", qty_sold: soldRaw, qty_spoiled: spoiledRaw,
        sold_units: soldUnits, spoiled_units: spoiledUnits, local: null });
    }
    if (/^\d+$/.test(code) && spoiledUnits > 0) {
      const cur = markers.get(code) || { upc: code, description: row.description || "", spoiled_units: 0, source_db: "" };
      cur.spoiled_units += spoiledUnits;
      if (local && !cur.source_db) cur.source_db = local.source_db || local.db_slug || "";
      markers.set(code, cur);
    }
  }
  const notFoundCodes = entries.filter((e) => e.status === "not_found").map((e) => e.code);
  const defaultNewItems = buildDefaultNewItems(report.rows || [], catalog, notFoundCodes, "daily_movement");
  const defaultNewKeys = new Set(defaultNewItems.map((it) => canonicalCode(it.upc)));
  for (const e of entries) {
    if (e.status === "not_found") e.default_new = defaultNewKeys.has(canonicalCode(e.code));
  }
  for (const m of markers.values()) {
    if (!cleanText(m.source_db || "") && defaultNewKeys.has(canonicalCode(m.upc))) {
      m.source_db = "Default";
    }
  }
  totals.default_new = defaultNewItems.length;
  return {
    period_start: report.metadata?.from_date || "",
    period_end: report.metadata?.to_date || "",
    metadata: report.metadata || {}, report_totals: report.totals || {},
    entries, markers: [...markers.values()],
    default_new_items: defaultNewItems,
    top_products: dailyMovementTopProducts(entries, report.rows || [], 10),
    totals,
  };
}
