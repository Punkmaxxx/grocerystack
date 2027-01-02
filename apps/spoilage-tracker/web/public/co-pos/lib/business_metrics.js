// Read-only analytics model (analytics-v1): inventory snapshot + staged CoPOS
// daily movement + spoilage lots. Pure functions; never writes live data.
import { cleanText, parseNumber, canonicalCode } from "./format.js";
import { canonicalKey, candidateKeys, buildMatcher, matchItem, lotsFor } from "./sell_by.js";
import { aliasCandidates } from "./registry.js";

const clean = (v, max = 200) => cleanText(v).slice(0, max);
const num = (v, fallback = 0) => {
  const n = parseNumber(v);
  return n === null || n === undefined || Number.isNaN(Number(n)) ? fallback : Number(n);
};
const r2 = (v) => Math.round((Number(v) || 0) * 100) / 100;
const r1 = (v) => Math.round((Number(v) || 0) * 10) / 10;
const UNKNOWN_EXPIRY = "9999-12-31";

function clampInt(raw, lo, hi, fallback) {
  const n = Math.trunc(num(raw, fallback));
  if (!Number.isFinite(n)) return fallback;
  return Math.max(lo, Math.min(hi, n));
}

function parseDay(value) {
  const s = clean(value, 20);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return null;
  const [y, m, d] = s.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) return null;
  return dt;
}
function dayIso(dt) { return dt.toISOString().slice(0, 10); }
function addDaysIso(iso, delta) {
  const day = parseDay(iso);
  if (!day) return "";
  return dayIso(new Date(day.getTime() + delta * 86400000));
}
function resolveToday(raw) {
  const s = cleanText(raw);
  return /^\d{4}-\d{2}-\d{2}$/.test(s) && parseDay(s) ? s : new Date().toISOString().slice(0, 10);
}

export function normalizeAnalyticsParams(raw = {}) {
  const r = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
  const rawSlugs = r.db_slugs !== undefined ? r.db_slugs
    : (r.db_slug !== undefined ? r.db_slug : (r.aisles !== undefined ? r.aisles : r.aisle));
  const slugList = Array.isArray(rawSlugs) ? rawSlugs
    : (typeof rawSlugs === "string" ? String(rawSlugs).split(",") : []);
  const db_slugs = [...new Set(slugList
    .map((x) => clean(x, 120).toLowerCase()).filter(Boolean))].slice(0, 50);
  return {
    days: clampInt(r.days, 1, 365, 30),
    category: clean(r.category || "", 120),
    vendor: clean(r.vendor || "", 120),
    db_slugs,
    limit: clampInt(r.limit, 1, 500, 200),
  };
}

export function analyticsParamsText(params = {}) {
  const p = normalizeAnalyticsParams(params);
  return `${p.days} days · category ${p.category || "all"} · vendor ${p.vendor || "all"}` +
    ` · aisles ${p.db_slugs.length ? p.db_slugs.join(", ") : "all"}`;
}

function slugOf(row) {
  return clean(row && (row.db_slug || row.source_slug || row.source_db), 120).toLowerCase();
}

function primaryRank(row) {
  const qty = Math.trunc(num(row.quantity_on_hand ?? row.qty ?? 0));
  return [
    qty > 0 ? 1 : 0,
    slugOf(row) !== "default" ? 1 : 0,
    clean(row.title || row.description) ? 1 : 0,
    qty,
  ];
}
function betterRank(row, prev) {
  const a = primaryRank(row), b = primaryRank(prev);
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return a[i] > b[i];
  }
  return false;
}

function csvCell(v) {
  let s = v === null || v === undefined ? "" : String(v);
  if (/^[=+\-@\t\r]/.test(s) && !/^-?\d+(\.\d+)?$/.test(s)) s = "'" + s;
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

export function buildAnalytics({
  products = [], coposItems = [], dailyMovements = [], spoilageRows = [],
  registry = null, params = {}, today = "", limit = undefined,
  includeUnmatched = true, health = null,
} = {}) {
  const p = normalizeAnalyticsParams(params);
  const cap = clampInt(limit !== undefined ? limit : p.limit, 1, 500, p.limit);
  p.limit = cap;
  const todayVal = resolveToday(today);
  const todayDay = parseDay(todayVal);
  const D = p.days;
  const fromIso = addDaysIso(todayVal, -(D - 1));
  const prevToIso = addDaysIso(fromIso, -1);
  const prevFromIso = addDaysIso(prevToIso, -(D - 1));
  const period = {
    from: fromIso, to: todayVal,
    previous_from: prevFromIso, previous_to: prevToIso,
    days: D,
  };
  const catFilter = p.category.toLowerCase();
  const vendorFilter = p.vendor.toLowerCase();
  const aisleFilter = new Set(p.db_slugs);
  const filtersActive = Boolean(catFilter || vendorFilter || aisleFilter.size);
  function inScope(row) {
    if (catFilter && clean(row.category, 120).toLowerCase() !== catFilter) return false;
    if (vendorFilter && clean(row.vendor, 120).toLowerCase() !== vendorFilter) return false;
    if (aisleFilter.size && !aisleFilter.has(slugOf(row))) return false;
    return true;
  }

  // --- inventory snapshot (dedupe by canonical UPC key) --------------------
  const primary = new Map();
  for (const row of products || []) {
    if (!row || typeof row !== "object") continue;
    if (!inScope(row)) continue;
    const key = canonicalKey(row.upc);
    if (!key) continue;
    const prev = primary.get(key);
    if (!prev) { primary.set(key, row); continue; }
    if (betterRank(row, prev)) primary.set(key, row);
  }
  const recs = new Map();
  for (const [key, row] of primary) {
    const upc = clean(row.upc, 80);
    const qty = Math.trunc(num(row.quantity_on_hand ?? row.qty ?? 0));
    const hasShelf = row.shelf_stock !== undefined && row.shelf_stock !== null;
    const hasBack = row.back_stock !== undefined && row.back_stock !== null;
    let shelf, back;
    if (!hasShelf && !hasBack) {
      shelf = Math.max(0, qty); back = 0;
    } else {
      shelf = Math.trunc(num(row.shelf_stock));
      back = Math.trunc(num(row.back_stock));
      if (shelf + back !== qty && qty >= 0) {
        back = Math.min(Math.max(0, back), qty);
        shelf = qty - back;
      }
    }
    const srpRaw = row.srp !== undefined && row.srp !== null ? row.srp : row.price;
    const srp = parseNumber(srpRaw);
    const cost = parseNumber(row.cost);
    const db_slug = slugOf(row);
    const category = clean(row.category, 120) || "Uncategorized";
    const vendor = clean(row.vendor, 120) || "(no vendor)";
    const aisleName = clean(row.source_db, 120) || db_slug || "(no aisle)";
    const description = clean(row.title || row.description, 200) || upc;
    recs.set(key, {
      key, product: row, upc, description, category, vendor, db_slug, aisleName,
      qty, shelf, back, srp, cost,
      stock_cost_value: r2(Math.max(0, qty) * (cost !== null ? cost : 0)),
      stock_retail_value: r2(Math.max(0, qty) * (srp !== null ? srp : 0)),
    });
  }

  let onHandUnits = 0, shelfUnits = 0, backUnits = 0;
  let stockValueCost = 0, stockValueSrp = 0;
  let outOfStockItems = 0, negativeStockItems = 0;
  const catSet = new Set(), vendorSet = new Set(), aisleSet = new Set();
  for (const rec of recs.values()) {
    onHandUnits += rec.qty;
    shelfUnits += rec.shelf;
    backUnits += rec.back;
    stockValueCost += Math.max(0, rec.qty) * (rec.cost !== null ? rec.cost : 0);
    stockValueSrp += Math.max(0, rec.qty) * (rec.srp !== null ? rec.srp : 0);
    if (rec.qty <= 0) outOfStockItems += 1;
    if (rec.qty < 0) negativeStockItems += 1;
    catSet.add(rec.category);
    vendorSet.add(rec.vendor);
    aisleSet.add(rec.db_slug || "(no aisle)");
  }

  // --- spoilage lots (remaining units + expiry windows) --------------------
  const lotsByCanonical = new Map(), lotsByRaw = new Map();
  const processedLots = [];
  for (const rawLot of spoilageRows || []) {
    if (!rawLot || typeof rawLot !== "object") continue;
    if (clean(rawLot.entry_mode, 40).toLowerCase() === "spoilage") continue;
    if (Number(rawLot.deleted || 0) !== 0) continue;
    const qtyMissing = rawLot.quantity === undefined || rawLot.quantity === null;
    const rem = qtyMissing && rawLot.remaining !== undefined && rawLot.remaining !== null
      ? Math.max(0, Math.trunc(num(rawLot.remaining)))
      : Math.max(0, Math.trunc(num(rawLot.quantity) - num(rawLot.thrown_away)));
    if (rem <= 0) continue;
    const upc = clean(rawLot.upc, 80);
    if (!upc) continue;
    const expiryDay = parseDay(rawLot.expiration_date);
    const expiryIso = expiryDay ? dayIso(expiryDay) : "";
    const location = ["shelf", "shelves"].includes(clean(rawLot.location, 40).toLowerCase())
      ? "shelf" : "backstock";
    const lot = {
      raw: rawLot, upc, canonical: canonicalKey(upc),
      expiration_date: expiryIso, expiryDay,
      remaining: rem, location,
      entry_mode: clean(rawLot.entry_mode, 40).toLowerCase() || "delivery",
      days_left: expiryDay ? Math.round((expiryDay.getTime() - todayDay.getTime()) / 86400000) : null,
    };
    processedLots.push(lot);
    if (!lotsByRaw.has(upc)) lotsByRaw.set(upc, []);
    lotsByRaw.get(upc).push(lot);
    if (lot.canonical) {
      if (!lotsByCanonical.has(lot.canonical)) lotsByCanonical.set(lot.canonical, []);
      lotsByCanonical.get(lot.canonical).push(lot);
    }
  }
  function lotUnitValue(lot, rec) {
    if (rec) {
      if (rec.cost !== null) return rec.cost;
      if (rec.srp !== null) return rec.srp;
      return 0;
    }
    const rc = parseNumber(lot.raw && lot.raw.cost);
    if (rc !== null) return rc;
    const rs = parseNumber(lot.raw && (lot.raw.srp !== undefined ? lot.raw.srp : lot.raw.price));
    return rs !== null ? rs : 0;
  }
  const assignedLots = new Set();
  const matchedLots = [];
  for (const rec of recs.values()) {
    const lots = lotsFor(rec.product.upc, lotsByCanonical, lotsByRaw, registry);
    for (const lot of lots) {
      if (assignedLots.has(lot)) continue;
      assignedLots.add(lot);
      matchedLots.push({ lot, rec });
    }
  }
  let invExpiredUnits = 0, invExpiredLots = 0, invExpiredValue = 0;
  let invExpiring7Units = 0, invExpiring7Value = 0;
  let invExpiring14Units = 0, invAtRiskValue = 0;
  for (const { lot, rec } of matchedLots) {
    if (lot.days_left === null) continue;
    const value = r2(lot.remaining * lotUnitValue(lot, rec));
    if (lot.days_left < 0) {
      invExpiredUnits += lot.remaining;
      invExpiredLots += 1;
      invExpiredValue += value;
    }
    if (lot.days_left >= 0 && lot.days_left <= 7) {
      invExpiring7Units += lot.remaining;
      invExpiring7Value += value;
    }
    if (lot.days_left >= 0 && lot.days_left <= 14) invExpiring14Units += lot.remaining;
    if (lot.days_left <= 14) invAtRiskValue += value;
  }

  // Orphan lots (no in-scope product match) are shown in the spoilage section
  // only when unfiltered/unrestricted, and never add to product stock counts.
  const includeOrphans = Boolean(includeUnmatched) && !filtersActive;
  let orphanLots = [];
  if (includeOrphans) {
    const seenOrphan = new Set();
    for (const lot of processedLots) {
      if (assignedLots.has(lot)) continue;
      const ident = `${lot.upc}\u0000${lot.expiration_date}\u0000${lot.remaining}\u0000${lot.location}`;
      if (seenOrphan.has(ident)) continue;
      seenOrphan.add(ident);
      orphanLots.push(lot);
    }
  }
  let spoExpiredUnits = invExpiredUnits, spoExpiring7Units = invExpiring7Units;
  let spoExpiring14Units = invExpiring14Units, spoAtRiskValue = invAtRiskValue;
  for (const lot of orphanLots) {
    if (lot.days_left === null) continue;
    const value = r2(lot.remaining * lotUnitValue(lot, null));
    if (lot.days_left < 0) spoExpiredUnits += lot.remaining;
    if (lot.days_left >= 0 && lot.days_left <= 7) spoExpiring7Units += lot.remaining;
    if (lot.days_left >= 0 && lot.days_left <= 14) spoExpiring14Units += lot.remaining;
    if (lot.days_left <= 14) spoAtRiskValue += value;
  }

  // --- movement matching setup ---------------------------------------------
  const activeItems = (coposItems || []).filter((it) =>
    it && clean(it.active, 10).toUpperCase() !== "N");
  const matcher = buildMatcher(activeItems);
  const productByKey = new Map();
  for (const rec of recs.values()) {
    productByKey.set(rec.key, rec);
    const key = canonicalKey(rec.product.upc);
    if (key) productByKey.set(key, rec);
    for (const cand of [...candidateKeys(rec.product.upc, registry || {}),
      ...aliasCandidates(rec.product.upc, registry || {})]) {
      const ck = canonicalKey(cand);
      if (ck && !productByKey.has(ck)) productByKey.set(ck, rec);
    }
  }
  const itemToRec = new Map();
  for (const rec of recs.values()) {
    const { item } = matchItem(rec.product.upc, matcher, registry);
    if (!item) continue;
    itemToRec.set(item, rec);
    for (const k of [canonicalKey(item.code), canonicalKey(item.alt_code)]) {
      if (k && !productByKey.has(k)) productByKey.set(k, rec);
    }
  }
  function resolveProduct(row) {
    const rawCode = clean(row.item_code, 80).replace(/^'/, "");
    const directKey = canonicalKey(rawCode);
    if (directKey && productByKey.has(directKey)) return productByKey.get(directKey);
    const ckField = clean(row.canonical_key, 80);
    if (ckField) {
      if (productByKey.has(ckField)) return productByKey.get(ckField);
      const fieldCanon = canonicalKey(ckField);
      if (fieldCanon && productByKey.has(fieldCanon)) return productByKey.get(fieldCanon);
    }
    if (rawCode) {
      const { item } = matchItem(rawCode, matcher, registry);
      if (item) {
        if (itemToRec.has(item)) return itemToRec.get(item);
        for (const k of [canonicalKey(item.code), canonicalKey(item.alt_code)]) {
          if (k && productByKey.has(k)) return productByKey.get(k);
        }
      }
      for (const cand of aliasCandidates(rawCode, registry || {})) {
        const ck = canonicalKey(cand);
        if (ck && productByKey.has(ck)) return productByKey.get(ck);
      }
      for (const cand of candidateKeys(rawCode, registry || {})) {
        const ck = canonicalKey(cand);
        if (ck && productByKey.has(ck)) return productByKey.get(ck);
      }
    }
    return null;
  }

  const currentRows = [], previousRows = [];
  for (const row of dailyMovements || []) {
    if (!row || typeof row !== "object") continue;
    const endDay = parseDay(clean(row.period_end, 20));
    if (!endDay) continue;
    const endIso = dayIso(endDay);
    const inCurrent = endIso >= fromIso && endIso <= todayVal;
    const inPrevious = endIso >= prevFromIso && endIso <= prevToIso;
    if (!inCurrent && !inPrevious) continue;
    const rawCode = clean(row.item_code, 80).replace(/^'/, "");
    let rec = resolveProduct(row);
    let unmatched = false;
    let pseudo = null;
    if (!rec) {
      if (!(includeUnmatched && !filtersActive)) continue;
      unmatched = true;
      const upc = clean(row.canonical_key, 80) || canonicalKey(rawCode) || rawCode || "(unknown)";
      pseudo = {
        upc,
        description: clean(row.description, 200) || upc,
        category: "Unmapped",
        vendor: "(no vendor)",
        db_slug: "",
        aisleName: "(no aisle)",
      };
    }
    const units = num(row.qty_sold, 0);
    const qtySpoiled = num(row.qty_spoiled, 0);
    const rowSrp = parseNumber(row.current_unit_srp);
    const rowCost = parseNumber(row.current_unit_cost);
    const totalSrp = parseNumber(row.total_srp);
    const totalCogs = parseNumber(row.total_cogs);
    const grossVal = parseNumber(row.gross_profit);
    const baseSrp = rec ? rec.srp : null;
    const baseCost = rec ? rec.cost : null;
    const revenue = totalSrp !== null && Number.isFinite(totalSrp)
      ? totalSrp : units * (rowSrp !== null ? rowSrp : (baseSrp !== null ? baseSrp : 0));
    const cogs = totalCogs !== null && Number.isFinite(totalCogs)
      ? totalCogs : units * (rowCost !== null ? rowCost : (baseCost !== null ? baseCost : 0));
    const gross = grossVal !== null && Number.isFinite(grossVal) ? grossVal : revenue - cogs;
    const spoilageUnitValue = rec
      ? (rec.cost !== null ? rec.cost : (rec.srp !== null ? rec.srp : 0))
      : (rowCost !== null ? rowCost : (rowSrp !== null ? rowSrp : 0));
    const unmatchedKey = canonicalKey(rawCode) || rawCode || pseudo?.upc || "";
    const entry = {
      row, date: endIso, rec, pseudo, unmatched,
      groupKey: unmatched ? `unmatched:${unmatchedKey}` : rec.key,
      itemKey: unmatched ? unmatchedKey : rec.key,
      units, qty_spoiled: qtySpoiled, revenue, cogs, gross_profit: gross,
      rowSrp, rowCost, spoilageUnitValue,
    };
    if (inCurrent) currentRows.push(entry);
    if (inPrevious) previousRows.push(entry);
  }

  function summarize(entries) {
    let units = 0, revenue = 0, cogs = 0, gross = 0, qtySpoiled = 0;
    const itemSet = new Set(), daySet = new Set();
    for (const e of entries) {
      units += e.units;
      revenue += e.revenue;
      cogs += e.cogs;
      gross += e.gross_profit;
      qtySpoiled += e.qty_spoiled;
      if (e.units > 0) {
        itemSet.add(e.itemKey);
        daySet.add(e.date);
      }
    }
    const margin = revenue > 0 ? r1((gross / revenue) * 100) : 0;
    const moveUnits = units + qtySpoiled;
    const shrink = moveUnits > 0 ? r1((qtySpoiled / moveUnits) * 100) : 0;
    return {
      units_sold: r2(units), revenue: r2(revenue), cogs: r2(cogs),
      gross_profit: r2(gross), margin_pct: margin,
      items_sold: itemSet.size, days_with_sales: daySet.size,
      avg_daily_units: r1(units / D), avg_daily_revenue: r1(revenue / D),
      qty_spoiled: r2(qtySpoiled), shrink_rate_pct: shrink,
    };
  }
  const current = summarize(currentRows);
  const previous = summarize(previousRows);
  const delta = {};
  const deltaPct = {};
  const deltaKeys = {
    units_sold: r2, revenue: r2, gross_profit: r2,
    margin_pct: r1, qty_spoiled: r2, shrink_rate_pct: r1,
  };
  for (const [k, round] of Object.entries(deltaKeys)) {
    delta[k] = round(Number(current[k] || 0) - Number(previous[k] || 0));
  }
  for (const k of ["units_sold", "revenue", "gross_profit", "qty_spoiled"]) {
    const prevVal = Number(previous[k] || 0);
    deltaPct[k] = Math.abs(prevVal) > 0.00001
      ? r1(((Number(current[k] || 0) - prevVal) / Math.abs(prevVal)) * 100)
      : null;
  }

  // --- daily series ---------------------------------------------------------
  const dayMap = new Map();
  for (let i = 0; i < D; i += 1) {
    const iso = addDaysIso(fromIso, i);
    dayMap.set(iso, { date: iso, units: 0, revenue: 0, cogs: 0, gross: 0, spoiled: 0, itemSet: new Set() });
  }
  for (const e of currentRows) {
    const day = dayMap.get(e.date);
    if (!day) continue;
    day.units += e.units;
    day.revenue += e.revenue;
    day.cogs += e.cogs;
    day.gross += e.gross_profit;
    day.spoiled += e.qty_spoiled;
    if (e.units > 0) day.itemSet.add(e.itemKey);
  }
  const daily = [...dayMap.values()].map((d) => ({
    date: d.date,
    units_sold: r2(d.units),
    revenue: r2(d.revenue),
    cogs: r2(d.cogs),
    gross_profit: r2(d.gross),
    qty_spoiled: r2(d.spoiled),
    items_sold: d.itemSet.size,
  }));

  // --- breakdowns + top sellers --------------------------------------------
  const itemAgg = new Map();
  for (const rec of recs.values()) {
    itemAgg.set(rec.key, {
      key: rec.key, rec, unmatched: false,
      upc: rec.upc, description: rec.description, category: rec.category,
      db_slug: rec.db_slug, vendor: rec.vendor,
      units: 0, revenue: 0, cogs: 0, gross: 0, spoiled: 0,
      on_hand: rec.qty, srp: rec.srp, cost: rec.cost,
    });
  }
  for (const e of currentRows) {
    let agg = itemAgg.get(e.groupKey);
    if (!agg) {
      agg = {
        key: e.groupKey, rec: null, unmatched: true,
        upc: e.pseudo.upc, description: e.pseudo.description,
        category: e.pseudo.category, db_slug: e.pseudo.db_slug, vendor: e.pseudo.vendor,
        units: 0, revenue: 0, cogs: 0, gross: 0, spoiled: 0,
        on_hand: 0, srp: e.rowSrp, cost: e.rowCost,
      };
      itemAgg.set(e.groupKey, agg);
    }
    agg.units += e.units;
    agg.revenue += e.revenue;
    agg.cogs += e.cogs;
    agg.gross += e.gross_profit;
    agg.spoiled += e.qty_spoiled;
    if (agg.unmatched) {
      if (agg.srp === null && e.rowSrp !== null) agg.srp = e.rowSrp;
      if (agg.cost === null && e.rowCost !== null) agg.cost = e.rowCost;
    }
  }
  const allTop = [...itemAgg.values()].map((a) => {
    const revenue = r2(a.revenue);
    return {
      upc: a.upc,
      description: a.description,
      category: a.category,
      db_slug: a.db_slug,
      vendor: a.vendor,
      units_sold: r2(a.units),
      revenue,
      cogs: r2(a.cogs),
      gross_profit: r2(a.gross),
      margin_pct: revenue > 0 ? r1((a.gross / a.revenue) * 100) : 0,
      qty_spoiled: r2(a.spoiled),
      on_hand: r2(a.on_hand),
      srp: a.srp === null ? null : r2(a.srp),
      cost: a.cost === null ? null : r2(a.cost),
    };
  });
  allTop.sort((a, b) =>
    (b.revenue - a.revenue) || (b.units_sold - a.units_sold) ||
    a.description.toLowerCase().localeCompare(b.description.toLowerCase()) ||
    a.upc.localeCompare(b.upc));
  const topSellers = allTop.slice(0, cap);

  function buildBreakdown(kind) {
    const groups = new Map();
    function groupFor(name, slug) {
      const key = kind === "aisle" ? String(slug ?? "") : String(name ?? "");
      let g = groups.get(key);
      if (!g) {
        g = {
          name: name || (kind === "aisle" ? "(no aisle)" : (kind === "vendor" ? "(no vendor)" : "Uncategorized")),
          ...(kind === "aisle" ? { slug: slug || "" } : {}),
          itemSet: new Set(),
          units: 0, revenue: 0, cogs: 0, gross: 0, spoiled: 0,
          onHand: 0, stockValueCost: 0,
        };
        groups.set(key, g);
      } else if (kind === "aisle" && !g.name && name) {
        g.name = name;
      }
      return g;
    }
    for (const rec of recs.values()) {
      let name, slug;
      if (kind === "category") { name = rec.category; slug = ""; }
      else if (kind === "aisle") { name = rec.aisleName; slug = rec.db_slug; }
      else { name = rec.vendor; slug = ""; }
      const g = groupFor(name, slug);
      g.itemSet.add(rec.key);
      g.onHand += rec.qty;
      g.stockValueCost += Math.max(0, rec.qty) * (rec.cost !== null ? rec.cost : 0);
    }
    for (const e of currentRows) {
      let name, slug;
      if (e.unmatched) {
        if (kind === "category") { name = e.pseudo.category; slug = ""; }
        else if (kind === "aisle") { name = e.pseudo.aisleName; slug = ""; }
        else { name = e.pseudo.vendor; slug = ""; }
      } else if (kind === "category") {
        name = e.rec.category; slug = "";
      } else if (kind === "aisle") {
        name = e.rec.aisleName; slug = e.rec.db_slug;
      } else {
        name = e.rec.vendor; slug = "";
      }
      const g = groupFor(name, slug);
      g.itemSet.add(e.itemKey);
      g.units += e.units;
      g.revenue += e.revenue;
      g.cogs += e.cogs;
      g.gross += e.gross_profit;
      g.spoiled += e.qty_spoiled;
    }
    const rows = [...groups.values()].map((g) => {
      const revenue = r2(g.revenue);
      return {
        name: g.name,
        ...(kind === "aisle" ? { slug: g.slug } : {}),
        items: g.itemSet.size,
        units_sold: r2(g.units),
        revenue,
        cogs: r2(g.cogs),
        gross_profit: r2(g.gross),
        margin_pct: revenue > 0 ? r1((g.gross / g.revenue) * 100) : 0,
        qty_spoiled: r2(g.spoiled),
        on_hand_units: r2(g.onHand),
        stock_value_cost: r2(g.stockValueCost),
      };
    });
    rows.sort((a, b) =>
      (b.revenue - a.revenue) || (b.units_sold - a.units_sold) ||
      a.name.toLowerCase().localeCompare(b.name.toLowerCase()) ||
      (kind === "aisle" ? String(a.slug || "").localeCompare(String(b.slug || "")) : 0));
    return rows;
  }
  const byCategory = buildBreakdown("category");
  const byAisle = buildBreakdown("aisle");
  const byVendor = buildBreakdown("vendor").slice(0, 50);

  // --- spoilage top items (current movement qty_spoiled > 0) ---------------
  const spoilAgg = new Map();
  for (const e of currentRows) {
    if (!(e.qty_spoiled > 0)) continue;
    let agg = spoilAgg.get(e.groupKey);
    if (!agg) {
      if (e.unmatched) {
        agg = {
          upc: e.pseudo.upc, description: e.pseudo.description,
          category: e.pseudo.category, db_slug: e.pseudo.db_slug,
          spoiled: 0, value: 0,
        };
      } else {
        agg = {
          upc: e.rec.upc, description: e.rec.description,
          category: e.rec.category, db_slug: e.rec.db_slug,
          spoiled: 0, value: 0,
        };
      }
      spoilAgg.set(e.groupKey, agg);
    }
    agg.spoiled += e.qty_spoiled;
    agg.value += e.qty_spoiled * e.spoilageUnitValue;
  }
  const spoilTop = [...spoilAgg.values()].map((a) => ({
    upc: a.upc,
    description: a.description,
    category: a.category,
    db_slug: a.db_slug,
    qty_spoiled: r2(a.spoiled),
    estimated_value: r2(a.value),
  })).sort((a, b) =>
    (b.qty_spoiled - a.qty_spoiled) || (b.estimated_value - a.estimated_value) ||
    a.description.toLowerCase().localeCompare(b.description.toLowerCase()) ||
    a.upc.localeCompare(b.upc));

  // --- spoilage expiring lots (<=14 days including expired) ----------------
  const expiringMap = new Map();
  function addExpiringLot(lot, rec) {
    if (lot.days_left === null || lot.days_left > 14) return;
    const ident = `${lot.upc}\u0000${lot.expiration_date}\u0000${lot.remaining}\u0000${lot.location}`;
    if (expiringMap.has(ident)) return;
    expiringMap.set(ident, {
      upc: rec ? rec.upc : lot.upc,
      description: rec ? rec.description : (clean(lot.raw && lot.raw.description, 200) || lot.upc),
      category: rec ? rec.category : "Unmapped",
      db_slug: rec ? rec.db_slug : "",
      expiration_date: lot.expiration_date,
      days_left: lot.days_left,
      remaining: r2(lot.remaining),
      location: lot.location,
      estimated_value: r2(lot.remaining * lotUnitValue(lot, rec)),
    });
  }
  for (const { lot, rec } of matchedLots) addExpiringLot(lot, rec);
  for (const lot of orphanLots) addExpiringLot(lot, null);
  const expiring = [...expiringMap.values()].sort((a, b) =>
    String(a.expiration_date).localeCompare(String(b.expiration_date)) ||
    (b.remaining - a.remaining) || String(a.upc).localeCompare(String(b.upc))).slice(0, 100);

  const inventorySummary = {
    items_in_scope: recs.size,
    on_hand_units: r2(onHandUnits),
    shelf_units: r2(shelfUnits),
    back_units: r2(backUnits),
    stock_value_cost: r2(stockValueCost),
    stock_value_srp: r2(stockValueSrp),
    out_of_stock_items: outOfStockItems,
    negative_stock_items: negativeStockItems,
    categories: catSet.size,
    vendors: vendorSet.size,
    aisles: aisleSet.size,
    expiring_units_7d: r2(invExpiring7Units),
    expiring_units_14d: r2(invExpiring14Units),
    expired_units: r2(invExpiredUnits),
    spoilage_at_risk_value: r2(invAtRiskValue),
  };
  const spoilageSummary = {
    expired_units: r2(spoExpiredUnits),
    expiring_units_7d: r2(spoExpiring7Units),
    expiring_units_14d: r2(spoExpiring14Units),
    spoilage_at_risk_value: r2(spoAtRiskValue),
    top_items: spoilTop,
    expiring,
  };

  // --- deterministic insights (fixed order) --------------------------------
  const insights = [];
  if (currentRows.length === 0) {
    insights.push({
      code: "no_sales", severity: "info",
      title: "No sales movement rows",
      detail: `No staged daily movement data was found for ${fromIso}..${todayVal}.`,
    });
  }
  const fmtNum = (v) => {
    const n = Number(v) || 0;
    return Number.isInteger(n) ? String(n) : String(r2(n));
  };
  const fmtMoney = (v) => (Number(v) || 0).toFixed(2);
  if (inventorySummary.negative_stock_items > 0) {
    insights.push({
      code: "negative_stock", severity: "high",
      title: "Negative stock needs correction",
      detail: `${inventorySummary.negative_stock_items} item(s) have negative on-hand stock; fix counts before ordering.`,
    });
  }
  if (inventorySummary.expired_units > 0) {
    insights.push({
      code: "expired_stock", severity: "high",
      title: "Expired lots on hand",
      detail: `${fmtNum(inventorySummary.expired_units)} unit(s) across ${invExpiredLots} expired lot(s) are on hand (estimated value $${fmtMoney(invExpiredValue)}).`,
    });
  }
  if (inventorySummary.expiring_units_7d > 0) {
    insights.push({
      code: "expiring_soon", severity: "medium",
      title: "Lots expiring within 7 days",
      detail: `${fmtNum(inventorySummary.expiring_units_7d)} unit(s) expire within 7 days (estimated value $${fmtMoney(invExpiring7Value)}).`,
    });
  }
  if (inventorySummary.out_of_stock_items > 0) {
    insights.push({
      code: "out_of_stock", severity: "medium",
      title: "Out-of-stock items",
      detail: `${inventorySummary.out_of_stock_items} item(s) have zero or less on-hand stock.`,
    });
  }
  if (current.shrink_rate_pct >= 5) {
    insights.push({
      code: "high_shrink",
      severity: current.shrink_rate_pct >= 10 ? "high" : "medium",
      title: "Shrink rate needs attention",
      detail: `Spoilage/shrink is ${fmtNum(current.shrink_rate_pct)}% of movement units this period.`,
    });
  }
  if (previous.revenue > 0 && deltaPct.revenue !== null && deltaPct.revenue <= -10) {
    insights.push({
      code: "sales_drop", severity: "medium",
      title: "Sales revenue down",
      detail: `Revenue is ${fmtNum(Math.abs(deltaPct.revenue))}% below the previous ${D}-day period.`,
    });
  } else if (previous.revenue > 0 && deltaPct.revenue !== null && deltaPct.revenue >= 10) {
    insights.push({
      code: "sales_growth", severity: "info",
      title: "Sales revenue up",
      detail: `Revenue is ${fmtNum(deltaPct.revenue)}% above the previous ${D}-day period.`,
    });
  }
  if (health && typeof health === "object") {
    if (Number(health.price_sync?.drift_rows || 0) > 0) {
      insights.push({
        code: "price_drift", severity: "medium",
        title: "Price drift detected",
        detail: `${Number(health.price_sync.drift_rows)} item price(s) differ between inventory and CoPOS.`,
      });
    }
    if (Number(health.replenishment?.order_lines || 0) > 0) {
      const hr = health.replenishment;
      insights.push({
        code: "replenishment", severity: "info",
        title: "Replenishment suggestions ready",
        detail: `${fmtNum(hr.order_lines)} order line(s), ${fmtNum(hr.order_units)} unit(s), est cost $${fmtMoney(hr.estimated_order_cost)}.`,
      });
    }
  }

  const summary = {
    current, previous, delta, delta_pct: deltaPct,
    inventory: inventorySummary,
    health: health === undefined ? null : health,
  };

  return {
    model_version: "analytics-v1",
    generated_at: new Date().toISOString(),
    today: todayVal,
    params: p,
    params_text: analyticsParamsText(p),
    assumptions: "Read-only analytics (analytics-v1). Uses staged CoPOS daily movement rows for sales/spoilage and the " +
      "Barcode Inventory product snapshot for on-hand stock and spoilage lots. No writes are made and there are no forecasts.",
    period,
    summary,
    daily,
    by_category: byCategory,
    by_aisle: byAisle,
    by_vendor: byVendor,
    top_sellers: topSellers,
    spoilage: spoilageSummary,
    insights,
    rows_total: allTop.length,
    rows_returned: topSellers.length,
  };
}

export function analyticsText(result, maxRows = 30) {
  const r = result || {};
  const s = r.summary || {};
  const c = s.current || {}, p = s.previous || {}, d = s.delta || {}, inv = s.inventory || {};
  const money = (v) => `$${Number(v || 0).toFixed(2)}`;
  const signed = (v, digits = 2) => `${Number(v || 0) > 0 ? "+" : ""}${Number(v || 0).toFixed(digits)}`;
  const lines = [
    "ANALYTICS DASHBOARD (analytics-v1 — read-only, no live data changed)",
    `Period: ${r.period?.from || ""}..${r.period?.to || ""} · previous ${r.period?.previous_from || ""}..${r.period?.previous_to || ""} · today ${r.today || ""}`,
    `Scope: ${r.params_text || ""}`,
    `Current: units ${c.units_sold ?? 0}, revenue ${money(c.revenue)}, COGS ${money(c.cogs)}, gross ${money(c.gross_profit)}, margin ${c.margin_pct ?? 0}%, items ${c.items_sold ?? 0}, days with sales ${c.days_with_sales ?? 0}, avg daily ${c.avg_daily_units ?? 0} u / ${money(c.avg_daily_revenue)}, spoiled ${c.qty_spoiled ?? 0}, shrink ${c.shrink_rate_pct ?? 0}%`,
    `Previous: units ${p.units_sold ?? 0}, revenue ${money(p.revenue)}, COGS ${money(p.cogs)}, gross ${money(p.gross_profit)}, margin ${p.margin_pct ?? 0}%, spoiled ${p.qty_spoiled ?? 0}, shrink ${p.shrink_rate_pct ?? 0}%`,
    `Delta: units ${signed(d.units_sold, 2)}, revenue ${signed(d.revenue, 2)}, gross ${signed(d.gross_profit, 2)}, margin ${signed(d.margin_pct, 1)}ppt, spoiled ${signed(d.qty_spoiled, 2)}, shrink ${signed(d.shrink_rate_pct, 1)}ppt` +
      ` · Δ% units ${s.delta_pct?.units_sold === null || s.delta_pct?.units_sold === undefined ? "—" : `${signed(s.delta_pct.units_sold, 1)}%`}, revenue ${s.delta_pct?.revenue === null || s.delta_pct?.revenue === undefined ? "—" : `${signed(s.delta_pct.revenue, 1)}%`}`,
    `Inventory: ${inv.items_in_scope ?? 0} item(s), on hand ${inv.on_hand_units ?? 0} (shelf ${inv.shelf_units ?? 0}, back ${inv.back_units ?? 0}), stock ${money(inv.stock_value_cost)} cost / ${money(inv.stock_value_srp)} SRP, out of stock ${inv.out_of_stock_items ?? 0}, negative ${inv.negative_stock_items ?? 0}, expiring 7d ${inv.expiring_units_7d ?? 0} u, 14d ${inv.expiring_units_14d ?? 0} u, expired ${inv.expired_units ?? 0} u, at risk ${money(inv.spoilage_at_risk_value)}`,
  ];
  lines.push("Top categories:");
  const cats = (r.by_category || []).slice(0, 10);
  if (!cats.length) lines.push("  none");
  for (const row of cats) {
    lines.push(`  ${String(row.name).slice(0, 30).padEnd(30)} items ${row.items} units ${row.units_sold} revenue ${money(row.revenue)} gross ${money(row.gross_profit)} margin ${row.margin_pct}% spoiled ${row.qty_spoiled}`);
  }
  lines.push(`Top sellers (${Math.min((r.top_sellers || []).length, maxRows)} of ${(r.top_sellers || []).length}):`);
  const tops = (r.top_sellers || []).slice(0, maxRows);
  if (!tops.length) lines.push("  none");
  for (const row of tops) {
    lines.push(`  ${String(row.upc).padEnd(16)} ${String(row.description).slice(0, 36).padEnd(36)} ${String(row.category).slice(0, 14).padEnd(14)} units ${row.units_sold} revenue ${money(row.revenue)} gross ${money(row.gross_profit)} margin ${row.margin_pct}% on hand ${row.on_hand}`);
  }
  lines.push("Spoilage:");
  const spoTop = (r.spoilage?.top_items || []).slice(0, 10);
  if (!spoTop.length) lines.push("  top items: none");
  for (const row of spoTop) {
    lines.push(`  ${String(row.upc).padEnd(16)} ${String(row.description).slice(0, 36).padEnd(36)} spoiled ${row.qty_spoiled} est ${money(row.estimated_value)}`);
  }
  const expiring = (r.spoilage?.expiring || []).slice(0, 10);
  if (!expiring.length) lines.push("  expiring: none");
  for (const row of expiring) {
    lines.push(`  ${String(row.upc).padEnd(16)} ${String(row.description).slice(0, 32).padEnd(32)} exp ${row.expiration_date} (${row.days_left}d) rem ${row.remaining} ${row.location} est ${money(row.estimated_value)}`);
  }
  lines.push("Insights:");
  if (!(r.insights || []).length) lines.push("  none");
  for (const ins of r.insights || []) {
    lines.push(`  [${String(ins.severity).toUpperCase().padEnd(6)}] ${ins.code}: ${ins.title} — ${ins.detail}`);
  }
  return lines.join("\n") + "\n";
}

export function analyticsDailyCsv(result) {
  const cols = ["date", "units_sold", "revenue", "cogs", "gross_profit", "qty_spoiled", "items_sold"];
  const lines = [cols.join(",")];
  for (const d of result?.daily || []) {
    lines.push([d.date, d.units_sold, d.revenue, d.cogs, d.gross_profit, d.qty_spoiled, d.items_sold]
      .map(csvCell).join(","));
  }
  return lines.join("\r\n") + "\r\n";
}

export function analyticsTopCsv(result) {
  const cols = ["upc", "description", "category", "db_slug", "vendor", "units_sold", "revenue",
    "cogs", "gross_profit", "margin_pct", "qty_spoiled", "on_hand", "srp", "cost"];
  const lines = [cols.join(",")];
  for (const r of result?.top_sellers || []) {
    lines.push(cols.map((c) => csvCell(r[c])).join(","));
  }
  return lines.join("\r\n") + "\r\n";
}
