// Scenario Lab: read-only what-if projections combining Barcode Inventory
// stock, Spoilage Tracker lots, CoPOS sales velocity/prices and shared aliases.
// Linear-v1 model: units = daily sales rate × horizon × (1 + demand%),
// revenue = units × SRP × (1 + price%), COGS = units × cost × (1 + cost%),
// spoilage at risk from expiring lots × (1 + shrink%).
import { cleanText, parseNumber, canonicalCode } from "./format.js";
import { canonicalKey } from "./sell_by.js";
import { aliasCandidates } from "./registry.js";

const clean = (v, max = 200) => cleanText(v).slice(0, max);
const num = (v, fallback = 0) => {
  const n = parseNumber(v);
  return n === null || n === undefined || Number.isNaN(Number(n)) ? fallback : Number(n);
};
const r2 = (v) => Math.round((Number(v) || 0) * 100) / 100;
const r1 = (v) => Math.round((Number(v) || 0) * 10) / 10;
const UNKNOWN_EXPIRY = "9999-12-31";

function clampPct(raw, lo, hi, fallback = 0) {
  const n = num(raw, fallback);
  return r2(Math.max(lo, Math.min(hi, n)));
}

export function normalizeScenarioParams(raw = {}) {
  const r = raw && typeof raw === "object" ? raw : {};
  const horizonRaw = Math.trunc(num(r.horizon_days ?? r.days ?? 14, 14));
  const params = {
    horizon_days: Math.max(1, Math.min(365, horizonRaw || 14)),
    demand_change_pct: clampPct(r.demand_change_pct ?? r.demand_pct ?? 0, -90, 500, 0),
    price_change_pct: clampPct(r.price_change_pct ?? r.price_pct ?? 0, -90, 500, 0),
    cost_change_pct: clampPct(r.cost_change_pct ?? r.cost_pct ?? 0, -90, 500, 0),
    shrink_change_pct: clampPct(r.shrink_change_pct ?? r.shrink_pct ?? 0, -100, 500, 0),
    category: clean(r.category || "", 120),
    db_slugs: [...new Set((Array.isArray(r.db_slugs) ? r.db_slugs : [])
      .map((x) => clean(x, 120).toLowerCase()).filter(Boolean))].slice(0, 50),
  };
  return params;
}

export function scenarioParamsText(params = {}) {
  const p = normalizeScenarioParams(params);
  const pct = (v) => `${v > 0 ? "+" : ""}${v}%`;
  return `${p.horizon_days}-day horizon · demand ${pct(p.demand_change_pct)} · ` +
    `SRP ${pct(p.price_change_pct)} · cost ${pct(p.cost_change_pct)} · ` +
    `shrink/waste ${pct(p.shrink_change_pct)} · ` +
    `category ${p.category || "all"} · aisles ${p.db_slugs.length ? p.db_slugs.join(", ") : "all"}`;
}

function parseDay(value) {
  const s = clean(value, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return null;
  const [y, m, d] = s.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return Number.isNaN(dt.getTime()) ? null : dt;
}
function daysBetween(a, b) {
  return Math.round((b.getTime() - a.getTime()) / 86400000);
}
function todayIso(value) {
  return /^\d{4}-\d{2}-\d{2}$/.test(clean(value, 10)) ? clean(value, 10) : new Date().toISOString().slice(0, 10);
}

function buildMatcher(items) {
  const byRaw = new Map(), byCanonical = new Map();
  for (const item of items || []) {
    if (clean(item.active, 10).toUpperCase() === "N") continue;
    for (const field of ["code", "alt_code"]) {
      const raw = clean(item[field], 80).replace(/^'/, "");
      if (!raw) continue;
      byRaw.set(raw, { item, field });
      const key = canonicalCode(raw);
      if (key && !byCanonical.has(key)) byCanonical.set(key, item);
    }
  }
  return { byRaw, byCanonical };
}

function matchItem(code, matcher, registry) {
  const raw = clean(code, 80).replace(/^'/, "");
  if (!raw) return { item: null, method: "" };
  const standard = new Set([raw, canonicalCode(raw)]);
  const candidates = [[raw, "code"], [canonicalCode(raw), "code"]];
  for (const alias of aliasCandidates(raw, registry)) {
    const a = clean(alias, 80).replace(/^'/, "");
    if (!a) continue;
    candidates.push([a, standard.has(a) || alias === raw ? "code" : "alias"]);
    const k = canonicalCode(a);
    if (k) candidates.push([k, "alias"]);
  }
  for (const [cand, method] of candidates) {
    if (!cand) continue;
    const hitRaw = matcher.byRaw.get(cand);
    if (hitRaw) return { item: hitRaw.item, method: hitRaw.field === "alt_code" ? "alt_code" : method };
    const hit = matcher.byCanonical.get(canonicalCode(cand)) || matcher.byCanonical.get(cand);
    if (hit) return { item: hit, method };
  }
  return { item: null, method: "" };
}

function dailyRate(item) {
  if (!item) return { rate: 0, basis: "none" };
  for (const [field, days, label] of [["sales_30d", 30, "30d"], ["sales_3mo", 90, "3mo"], ["sales_6mo", 180, "6mo"]]) {
    const v = num(item[field], 0);
    if (v > 0) return { rate: v / days, basis: label };
  }
  return { rate: 0, basis: "none" };
}

function lotsForProduct(code, lotsByCanonical, lotsByRaw, registry) {
  const out = [], seen = new Set();
  const keys = [];
  const ck = canonicalKey(code);
  if (ck) keys.push(ck);
  keys.push(clean(code));
  for (const alias of aliasCandidates(code, registry)) {
    const k = canonicalKey(alias);
    if (k) keys.push(k);
    keys.push(clean(alias));
  }
  for (const k of keys) {
    for (const lot of lotsByRaw.get(k) || []) {
      const ident = `${lot.upc}|${lot.expiration_date}|${lot.remaining}|${lot.location}`;
      if (!seen.has(ident)) { seen.add(ident); out.push(lot); }
    }
    for (const lot of lotsByCanonical.get(k) || []) {
      const ident = `${lot.upc}|${lot.expiration_date}|${lot.remaining}|${lot.location}`;
      if (!seen.has(ident)) { seen.add(ident); out.push(lot); }
    }
  }
  return out;
}

function spoilageAtRisk(lots, rate, horizonDays) {
  const inWindow = lots.filter((l) => l.expiry && l.expiry !== UNKNOWN_EXPIRY &&
    l.days_left !== null && l.days_left <= horizonDays)
    .sort((a, b) => a.days_left - b.days_left);
  if (!inWindow.length) return 0;
  let risk = 0, usedCapacity = 0;
  for (const lot of inWindow) {
    const capacity = rate * Math.max(0, lot.days_left);
    const available = Math.max(0, capacity - usedCapacity);
    const sold = Math.min(lot.remaining, available);
    risk += lot.remaining - sold;
    usedCapacity += sold;
  }
  return Math.max(0, risk);
}

function emptyTotals() {
  return {
    items: 0, units: 0, revenue: 0, cogs: 0, gross_profit: 0,
    spoilage_units: 0, spoilage_cost_value: 0, stockout_units: 0,
    ending_stock: 0, reorder_units: 0, on_hand: 0,
    units_baseline: 0, revenue_baseline: 0, cogs_baseline: 0, gross_profit_baseline: 0,
    spoilage_units_baseline: 0, spoilage_cost_value_baseline: 0, stockout_units_baseline: 0,
    ending_stock_baseline: 0,
  };
}
function addRow(total, row) {
  total.items += 1;
  total.on_hand += row.on_hand;
  total.units += row.scenario_units; total.units_baseline += row.baseline_units;
  total.revenue += row.scenario_revenue; total.revenue_baseline += row.baseline_revenue;
  total.cogs += row.scenario_cogs; total.cogs_baseline += row.baseline_cogs;
  total.gross_profit += row.scenario_gross_profit; total.gross_profit_baseline += row.baseline_gross_profit;
  total.spoilage_units += row.scenario_spoilage; total.spoilage_units_baseline += row.baseline_spoilage;
  total.spoilage_cost_value += row.scenario_spoilage * row.scenario_cost;
  total.spoilage_cost_value_baseline += row.baseline_spoilage * row.cost;
  total.stockout_units += row.stockout_units; total.stockout_units_baseline += row.baseline_stockout_units;
  total.ending_stock += row.ending_stock; total.ending_stock_baseline += row.baseline_ending_stock;
  total.reorder_units += row.reorder_qty;
}
function finishTotals(t) {
  const marginB = t.revenue_baseline > 0 ? (t.gross_profit_baseline / t.revenue_baseline) * 100 : 0;
  const marginS = t.revenue > 0 ? (t.gross_profit / t.revenue) * 100 : 0;
  return {
    items: t.items, on_hand: r2(t.on_hand),
    units: r2(t.units_baseline), revenue: r2(t.revenue_baseline), cogs: r2(t.cogs_baseline),
    gross_profit: r2(t.gross_profit_baseline), margin_pct: r2(marginB),
    spoilage_units: r2(t.spoilage_units_baseline), spoilage_cost_value: r2(t.spoilage_cost_value_baseline),
    stockout_units: r2(t.stockout_units_baseline), ending_stock: r2(t.ending_stock_baseline),
    reorder_units: r2(0),
  };
}
function finishScenarioTotals(t) {
  const margin = t.revenue > 0 ? (t.gross_profit / t.revenue) * 100 : 0;
  return {
    items: t.items, on_hand: r2(t.on_hand),
    units: r2(t.units), revenue: r2(t.revenue), cogs: r2(t.cogs),
    gross_profit: r2(t.gross_profit), margin_pct: r2(margin),
    spoilage_units: r2(t.spoilage_units), spoilage_cost_value: r2(t.spoilage_cost_value),
    stockout_units: r2(t.stockout_units), ending_stock: r2(t.ending_stock),
    reorder_units: r2(t.reorder_units),
  };
}
function metricDelta(base, scen) {
  const out = {};
  for (const k of ["units", "revenue", "cogs", "gross_profit", "spoilage_units", "spoilage_cost_value",
    "stockout_units", "ending_stock", "reorder_units", "margin_pct", "items", "on_hand"]) {
    const b = Number(base[k] || 0), s = Number(scen[k] || 0);
    out[k] = r2(s - b);
    out[`${k}_pct`] = Math.abs(b) > 0.00001 ? r2(((s - b) / Math.abs(b)) * 100) : null;
  }
  return out;
}

export function buildScenarioProjection({
  products = [], coposItems = [], spoilageRows = [], registry = null,
  params = {}, today = "", limit = 150,
} = {}) {
  const p = normalizeScenarioParams(params);
  const todayVal = todayIso(today);
  const todayDay = parseDay(todayVal);
  const horizon = p.horizon_days;
  const demandMul = 1 + p.demand_change_pct / 100;
  const priceMul = 1 + p.price_change_pct / 100;
  const costMul = 1 + p.cost_change_pct / 100;
  const shrinkMul = Math.max(0, 1 + p.shrink_change_pct / 100);
  const catFilter = clean(p.category, 120).toLowerCase();
  const aisleFilter = new Set(p.db_slugs);
  const cap = Math.max(1, Math.min(500, Math.trunc(Number(limit) || 150)));

  const matcher = buildMatcher(coposItems);
  const lotsByCanonical = new Map(), lotsByRaw = new Map();
  for (const rawLot of spoilageRows || []) {
    if (clean(rawLot.entry_mode).toLowerCase() === "spoilage") continue;
    if (Number(rawLot.deleted || 0) !== 0) continue;
    const rem = rawLot.quantity === undefined && rawLot.remaining !== undefined
      ? Math.max(0, Math.trunc(num(rawLot.remaining)))
      : Math.max(0, Math.trunc(num(rawLot.quantity) - num(rawLot.thrown_away)));
    if (rem <= 0) continue;
    const upc = clean(rawLot.upc, 80);
    if (!upc) continue;
    const expiry = parseDay(rawLot.expiration_date);
    const expiryIso = expiry ? expiry.toISOString().slice(0, 10) : "";
    const lot = {
      upc, remaining: rem, expiry, expiration_date: expiryIso,
      location: ["shelf", "shelves"].includes(clean(rawLot.location).toLowerCase()) ? "shelf" : "backstock",
      days_left: expiry ? daysBetween(todayDay, expiry) : null,
    };
    if (!lotsByRaw.has(upc)) lotsByRaw.set(upc, []);
    lotsByRaw.get(upc).push(lot);
    const ck = canonicalKey(upc);
    if (ck) {
      if (!lotsByCanonical.has(ck)) lotsByCanonical.set(ck, []);
      lotsByCanonical.get(ck).push(lot);
    }
  }

  function inScope(product) {
    if (catFilter && clean(product.category, 120).toLowerCase() !== catFilter) return false;
    const slug = clean(product.db_slug || product.source_slug || product.source_db, 120).toLowerCase();
    if (aisleFilter.size && !aisleFilter.has(slug)) return false;
    return true;
  }

  const primary = new Map();
  for (const product of products || []) {
    if (!inScope(product)) continue;
    const upc = clean(product.upc, 80);
    const key = canonicalKey(upc);
    if (!key) continue;
    const prev = primary.get(key);
    if (!prev) { primary.set(key, product); continue; }
    const rank = (r) => [num(r.quantity_on_hand, 0) > 0 ? 1 : 0,
      clean(r.db_slug || r.source_slug).toLowerCase() !== "default" ? 1 : 0,
      clean(r.title || r.description) ? 1 : 0, num(r.quantity_on_hand, 0)];
    const a = rank(prev), b = rank(product);
    let better = false;
    for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) { better = b[i] > a[i]; break; }
    if (better) primary.set(key, product);
  }
  const rowsAll = [];

  function evaluate(product, spoilageOnly = false) {
    const upc = clean(product.upc, 80);
    if (!upc) return null;
    const key = canonicalKey(upc);
    const { item, method } = matchItem(upc, matcher, registry);
    const lots = spoilageOnly ? [] : lotsForProduct(upc, lotsByCanonical, lotsByRaw, registry);
    const lotPool = spoilageOnly
      ? (lotsByCanonical.get(key) || lotsByRaw.get(upc) || [])
      : lots;
    const remTotal = lotPool.reduce((s, l) => s + l.remaining, 0);
    const expiringLots = lotPool.filter((l) => l.days_left !== null && l.days_left <= horizon);
    const expiringUnits = expiringLots.reduce((s, l) => s + l.remaining, 0);
    const known = expiringLots.filter((l) => l.expiration_date && l.expiration_date !== UNKNOWN_EXPIRY)
      .map((l) => l.expiration_date).sort();
    const earliestExpiry = known.length ? known[0] : "";
    const daysLeft = earliestExpiry ? daysBetween(todayDay, parseDay(earliestExpiry)) : null;

    const onHand = spoilageOnly ? remTotal : Math.max(0, Math.trunc(num(product.quantity_on_hand ?? product.qty ?? 0)));
    const dr = dailyRate(item);
    const rate = dr.rate;
    const scenarioRate = Math.max(0, rate * demandMul);
    const srp = num(product.srp ?? product.price ?? item?.unit_srp, 0);
    const cost = num(product.cost ?? item?.unit_cost, 0);
    const scenarioSrp = r2(srp * priceMul);
    const scenarioCost = r2(cost * costMul);

    const baselineSpoilageRaw = spoilageAtRisk(lotPool, rate, horizon);
    const scenarioSpoilageRaw = spoilageAtRisk(lotPool, scenarioRate, horizon);
    const baselineSpoilage = Math.min(expiringUnits, Math.max(0, Math.round(baselineSpoilageRaw)));
    const scenarioSpoilage = Math.min(expiringUnits,
      Math.max(0, Math.round(scenarioSpoilageRaw * shrinkMul)));
    const baselineUnits = r2(rate * horizon);
    const scenarioUnits = r2(scenarioRate * horizon);
    const baselineRevenue = r2(baselineUnits * srp);
    const scenarioRevenue = r2(scenarioUnits * scenarioSrp);
    const baselineCogs = r2(baselineUnits * cost);
    const scenarioCogs = r2(scenarioUnits * scenarioCost);
    const baselineGp = r2(baselineRevenue - baselineCogs);
    const scenarioGp = r2(scenarioRevenue - scenarioCogs);
    const baselineNeed = baselineUnits + baselineSpoilage;
    const scenarioNeed = scenarioUnits + scenarioSpoilage;
    const baselineStockout = Math.max(0, r2(baselineNeed - onHand));
    const stockout = Math.max(0, r2(scenarioNeed - onHand));
    const baselineEnding = Math.max(0, r2(onHand - baselineNeed));
    const ending = Math.max(0, r2(onHand - scenarioNeed));
    const saleable = Math.max(0, onHand - scenarioSpoilage);
    const reorderQty = Math.max(0, Math.ceil(scenarioUnits - saleable - 0.000001));
    const description = clean(product.title || product.description || item?.description || upc, 160);
    return {
      upc, description, brand: clean(product.brand, 80),
      category: clean(product.category, 120) || "Uncategorized",
      db_slug: clean(product.db_slug || product.source_slug || "", 120).toLowerCase(),
      copos_code: clean(item?.code, 80), match_method: method || (item ? "code" : ""),
      on_hand: onHand, daily_rate: r1(rate), scenario_daily_rate: r1(scenarioRate),
      sales_basis: dr.basis, srp: r2(srp), cost: r2(cost),
      scenario_srp: scenarioSrp, scenario_cost: scenarioCost,
      expiring_units: expiringUnits, earliest_expiry: earliestExpiry, days_left: daysLeft,
      baseline_units: baselineUnits, scenario_units: scenarioUnits,
      baseline_revenue: baselineRevenue, scenario_revenue: scenarioRevenue,
      baseline_cogs: baselineCogs, scenario_cogs: scenarioCogs,
      baseline_gross_profit: baselineGp, scenario_gross_profit: scenarioGp,
      baseline_spoilage: baselineSpoilage, scenario_spoilage: scenarioSpoilage,
      stockout_units: stockout, baseline_stockout_units: baselineStockout,
      ending_stock: ending, baseline_ending_stock: baselineEnding,
      reorder_qty: reorderQty,
      days_coverage_baseline: rate > 0 ? r1(onHand / rate) : null,
      days_coverage_scenario: scenarioRate > 0 ? r1(onHand / scenarioRate) : null,
      delta_units: r2(scenarioUnits - baselineUnits),
      delta_revenue: r2(scenarioRevenue - baselineRevenue),
      delta_gross_profit: r2(scenarioGp - baselineGp),
      delta_spoilage: scenarioSpoilage - baselineSpoilage,
      spoilage_only: Boolean(spoilageOnly),
    };
  }

  // Pseudo products from orphan spoilage lots (skipped when a category/aisle scope is active)
  if (!catFilter && !aisleFilter.size) {
    for (const [key, lots] of lotsByCanonical) {
      if (primary.has(key)) continue;
      const rem = lots.reduce((s, l) => s + l.remaining, 0);
      if (rem <= 0) continue;
      const pseudo = { upc: clean(lots[0].upc, 80), title: "", category: "", db_slug: "", quantity_on_hand: rem };
      const row = evaluate(pseudo, true);
      if (row) rowsAll.push(row);
    }
  }
  for (const product of primary.values()) {
    const row = evaluate(product);
    if (row) rowsAll.push(row);
  }

  // Totals and group rollups
  const baseTotal = emptyTotals();
  const catMap = new Map(), aisleMap = new Map();
  for (const row of rowsAll) {
    addRow(baseTotal, row);
    for (const [map, key] of [[catMap, row.category || "Uncategorized"], [aisleMap, row.db_slug || "(no aisle)"]]) {
      if (!map.has(key)) map.set(key, emptyTotals());
      addRow(map.get(key), row);
    }
  }

  const baselineTotals = finishTotals(baseTotal);
  baselineTotals.reorder_units = 0;
  const scenarioTotals = finishScenarioTotals(baseTotal);
  const deltaTotals = metricDelta(baselineTotals, scenarioTotals);

  const groupOut = (map) => [...map.entries()].map(([name, t]) => {
    const b = finishTotals(t), s = finishScenarioTotals(t), d = metricDelta(b, s);
    return {
      name, baseline: b, scenario: s, delta: d,
    };
  }).sort((a, b) => Math.abs(b.delta.gross_profit) - Math.abs(a.delta.gross_profit) || a.name.localeCompare(b.name));

  const score = (row) => Math.abs(row.delta_gross_profit) +
    row.scenario_spoilage * Math.max(row.cost, 0) + row.stockout_units * Math.max(row.srp, 0);
  const rowsSorted = rowsAll.slice().sort((a, b) => score(b) - score(a) || a.description.localeCompare(b.description));
  const topRows = rowsSorted.slice(0, cap);
  const highlights = {
    profit_up: rowsSorted.filter((r) => r.delta_gross_profit > 0).sort((a, b) => b.delta_gross_profit - a.delta_gross_profit).slice(0, 5),
    profit_down: rowsSorted.filter((r) => r.delta_gross_profit < 0).sort((a, b) => a.delta_gross_profit - b.delta_gross_profit).slice(0, 5),
    spoilage_risks: rowsSorted.filter((r) => r.scenario_spoilage > 0)
      .sort((a, b) => (b.scenario_spoilage * b.scenario_cost) - (a.scenario_spoilage * a.scenario_cost)).slice(0, 8),
    stockout_risks: rowsSorted.filter((r) => r.stockout_units > 0)
      .sort((a, b) => b.stockout_units - a.stockout_units).slice(0, 8),
    reorder: rowsSorted.filter((r) => r.reorder_qty > 0)
      .sort((a, b) => b.reorder_qty - a.reorder_qty).slice(0, 8),
  };

  return {
    model_version: "linear-v1",
    generated_at: new Date().toISOString(),
    today: todayVal,
    params: p,
    params_text: scenarioParamsText(p),
    assumptions: "Read-only linear what-if model. No live inventory, spoilage, CoPOS or pricing data is changed. " +
      "Units = daily CoPOS sales rate × horizon × (1+demand%); Revenue = units × SRP × (1+price%); " +
      "COGS = units × cost × (1+cost%); spoilage at risk from expiring lots uses FEFO capacity × (1+shrink%); " +
      "stockout/reorder compare projected need to Barcode Inventory on-hand stock.",
    baseline: baselineTotals,
    scenario: scenarioTotals,
    delta: deltaTotals,
    rows_total: rowsAll.length,
    rows_returned: topRows.length,
    rows: topRows,
    by_category: groupOut(catMap),
    by_aisle: groupOut(aisleMap),
    highlights,
  };
}

export function scenarioProjectionText(projection, maxRows = 15) {
  const p = projection?.params || {};
  const b = projection?.baseline || {}, s = projection?.scenario || {}, d = projection?.delta || {};
  const money = (v) => `$${Number(v || 0).toFixed(2)}`;
  const lines = [
    "SCENARIO LAB (read-only projection — no live data changed)",
    `Scenario: ${projection?.params_text || scenarioParamsText(p)}`,
    `Baseline: units ${b.units ?? 0}, revenue ${money(b.revenue)}, COGS ${money(b.cogs)}, gross ${money(b.gross_profit)} (${b.margin_pct ?? 0}%), spoilage ${b.spoilage_units ?? 0} u/${money(b.spoilage_cost_value)}, stockout ${b.stockout_units ?? 0} u`,
    `Scenario: units ${s.units ?? 0}, revenue ${money(s.revenue)}, COGS ${money(s.cogs)}, gross ${money(s.gross_profit)} (${s.margin_pct ?? 0}%), spoilage ${s.spoilage_units ?? 0} u/${money(s.spoilage_cost_value)}, stockout ${s.stockout_units ?? 0} u, reorder ${s.reorder_units ?? 0} u`,
    `Delta: units ${d.units >= 0 ? "+" : ""}${d.units ?? 0}, revenue ${d.revenue >= 0 ? "+" : ""}${money(d.revenue)}, gross ${d.gross_profit >= 0 ? "+" : ""}${money(d.gross_profit)}, margin ${d.margin_pct >= 0 ? "+" : ""}${d.margin_pct ?? 0}ppt, spoilage ${d.spoilage_units >= 0 ? "+" : ""}${d.spoilage_units ?? 0} u, stockout ${d.stockout_units >= 0 ? "+" : ""}${d.stockout_units ?? 0} u`,
  ];
  const rows = projection?.rows || [];
  if (!rows.length) {
    lines.push("No in-scope products with inventory data.");
    return lines.join("\n") + "\n";
  }
  lines.push(`Top ${Math.min(rows.length, maxRows)} item(s) by impact (${projection.rows_total} total):`);
  for (const r of rows.slice(0, maxRows)) {
    lines.push(`  ${r.description.slice(0, 52).padEnd(52)} ${String(r.db_slug || "—").padEnd(12)} on_hand ${r.on_hand} rate ${r.daily_rate}/d ` +
      `units ${r.baseline_units}→${r.scenario_units} GP ${money(r.baseline_gross_profit)}→${money(r.scenario_gross_profit)} ` +
      `spoilage ${r.baseline_spoilage}→${r.scenario_spoilage} reorder ${r.reorder_qty}`);
  }
  return lines.join("\n") + "\n";
}

export function scenarioRowsCsv(projection) {
  const cols = ["upc", "description", "brand", "category", "db_slug", "copos_code", "on_hand", "daily_rate",
    "sales_basis", "srp", "cost", "scenario_srp", "scenario_cost", "earliest_expiry", "days_left",
    "expiring_units", "baseline_units", "scenario_units", "baseline_revenue", "scenario_revenue",
    "baseline_gross_profit", "scenario_gross_profit", "baseline_spoilage", "scenario_spoilage",
    "baseline_stockout_units", "stockout_units", "baseline_ending_stock", "ending_stock", "reorder_qty",
    "days_coverage_baseline", "days_coverage_scenario"];
  const esc = (v) => {
    const s = v === null || v === undefined ? "" : String(v);
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const lines = [cols.join(",")];
  for (const r of projection?.rows || []) lines.push(cols.map((c) => esc(r[c])).join(","));
  return lines.join("\r\n") + "\r\n";
}
