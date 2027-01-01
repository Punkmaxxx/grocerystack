// Replenishment & par suggestions: read-only recommendations combining
// Barcode Inventory stock, Spoilage Tracker lots/expiry, CoPOS sales velocity
// and prices (via copos bridge/simulator) and shared aliases. Falls back to
// explicit inventory-only thresholds when no sales velocity is available.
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

function clampInt(raw, lo, hi, fallback) {
  const n = Math.trunc(num(raw, fallback));
  if (!Number.isFinite(n)) return fallback;
  return Math.max(lo, Math.min(hi, n));
}

export function normalizeReplenishmentParams(raw = {}) {
  const r = raw && typeof raw === "object" ? raw : {};
  const lead = clampInt(r.lead_days ?? r.lead_time_days ?? r.lead, 0, 60, 3);
  const safety = clampInt(r.safety_days ?? r.safety_stock_days ?? r.safety, 0, 60, 3);
  const par = clampInt(r.par_days ?? r.par_cover_days ?? r.par, 1, 120, 10);
  return {
    lead_days: lead,
    safety_days: safety,
    par_days: par,
    fallback_par_units: clampInt(r.fallback_par_units ?? r.fallback_par, 1, 1000, 6),
    fallback_reorder_floor: clampInt(r.fallback_reorder_floor ?? r.fallback_floor, 0, 998, 2),
    category: clean(r.category || "", 120),
    vendor: clean(r.vendor || "", 120),
    db_slugs: [...new Set((Array.isArray(r.db_slugs) ? r.db_slugs
      : (typeof r.db_slugs === "string" ? String(r.db_slugs).split(",") : []))
      .map((x) => clean(x, 120).toLowerCase()).filter(Boolean))].slice(0, 50),
  };
}

export function replenishmentParamsText(params = {}) {
  const p = normalizeReplenishmentParams(params);
  return `lead ${p.lead_days}d · safety ${p.safety_days}d · par cover ${Math.max(p.par_days, p.lead_days + p.safety_days + 1)}d` +
    ` · fallback par ${p.fallback_par_units}u / floor ${p.fallback_reorder_floor}u` +
    ` · category ${p.category || "all"} · vendor ${p.vendor || "all"} · aisles ${p.db_slugs.length ? p.db_slugs.join(", ") : "all"}`;
}

function parseDay(value) {
  const s = clean(value, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return null;
  const [y, m, d] = s.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return Number.isNaN(dt.getTime()) ? null : dt;
}
function daysBetween(a, b) { return Math.round((b.getTime() - a.getTime()) / 86400000); }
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

function lotsFor(code, lotsByCanonical, lotsByRaw, registry) {
  const out = [], seen = new Set();
  const keys = [clean(code)];
  const ck = canonicalKey(code);
  if (ck) keys.unshift(ck);
  for (const alias of aliasCandidates(code, registry)) {
    keys.push(clean(alias));
    const k = canonicalKey(alias);
    if (k) keys.push(k);
  }
  for (const k of keys) {
    for (const lot of [...(lotsByRaw.get(k) || []), ...(lotsByCanonical.get(k) || [])]) {
      const ident = `${lot.upc}|${lot.expiration_date}|${lot.remaining}|${lot.location}`;
      if (!seen.has(ident)) { seen.add(ident); out.push(lot); }
    }
  }
  return out;
}

function spoilageAtRisk(lots, rate, horizonDays) {
  const inWindow = lots.filter((l) => l.expiry && l.expiration_date !== UNKNOWN_EXPIRY &&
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

function velocityFor(item, recentSales, key) {
  const recent = num(recentSales?.[key], 0);
  if (recent > 0) return { rate: recent / 30, basis: "movement_30d", source: "copos_daily_movement_30d", confidence: "high" };
  if (item) {
    for (const [field, days, label] of [["sales_30d", 30, "30d"], ["sales_3mo", 90, "3mo"], ["sales_6mo", 180, "6mo"]]) {
      const v = num(item[field], 0);
      if (v > 0) {
        return { rate: v / days, basis: label, source: `copos_items_${label}`, confidence: label === "30d" ? "high" : "medium" };
      }
    }
  }
  return { rate: 0, basis: "none", source: "inventory_only_fallback", confidence: "low" };
}

export function buildReplenishmentSuggestions({
  products = [], coposItems = [], spoilageRows = [], recentSales = {},
  registry = null, params = {}, today = "", limit = 300,
} = {}) {
  const p = normalizeReplenishmentParams(params);
  const todayVal = todayIso(today);
  const todayDay = parseDay(todayVal);
  const lead = p.lead_days, safety = p.safety_days;
  const parDays = Math.max(p.par_days, lead + safety + 1);
  const horizon = Math.max(parDays, lead + safety);
  const catFilter = p.category.toLowerCase();
  const vendorFilter = p.vendor.toLowerCase();
  const aisleFilter = new Set(p.db_slugs);
  const cap = clampInt(limit, 1, 1000, 300);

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
    const lot = {
      upc, remaining: rem, expiry,
      expiration_date: expiry ? expiry.toISOString().slice(0, 10) : "",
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
    if (vendorFilter && clean(product.vendor, 120).toLowerCase() !== vendorFilter) return false;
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
    const rank = (r) => [num(r.quantity_on_hand ?? r.qty, 0) > 0 ? 1 : 0,
      clean(r.db_slug || r.source_slug).toLowerCase() !== "default" ? 1 : 0,
      clean(r.title || r.description) ? 1 : 0, num(r.quantity_on_hand ?? r.qty, 0)];
    const a = rank(prev), b = rank(product);
    let better = false;
    for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) { better = b[i] > a[i]; break; }
    if (better) primary.set(key, product);
  }

  const rows = [];
  for (const product of primary.values()) {
    const upc = clean(product.upc, 80);
    const key = canonicalKey(upc);
    const { item, method } = matchItem(upc, matcher, registry);
    const lots = lotsFor(upc, lotsByCanonical, lotsByRaw, registry);
    const expiringLots = lots.filter((l) => l.days_left !== null && l.days_left <= horizon);
    const expiringUnits = expiringLots.reduce((s, l) => s + l.remaining, 0);
    const known = expiringLots.map((l) => l.expiration_date).filter((d) => d && d !== UNKNOWN_EXPIRY).sort();
    const earliestExpiry = known.length ? known[0] : "";
    const daysLeft = earliestExpiry ? daysBetween(todayDay, parseDay(earliestExpiry)) : null;
    const onHand = Math.trunc(num(product.quantity_on_hand ?? product.qty ?? 0));
    const shelf = product.shelf_stock === undefined || product.shelf_stock === null ? null : Math.trunc(num(product.shelf_stock));
    const back = product.back_stock === undefined || product.back_stock === null ? null : Math.trunc(num(product.back_stock));
    const srp = num(product.srp ?? product.price ?? item?.unit_srp, 0);
    const cost = num(product.cost ?? item?.unit_cost, 0);
    const vel = velocityFor(item, recentSales, key);
    const rate = vel.rate;
    const suffix = { description: clean(product.title || product.description || item?.description || upc, 160) };
    const base = {
      upc, description: suffix.description, brand: clean(product.brand, 80),
      vendor: clean(product.vendor, 120), category: clean(product.category, 120) || "Uncategorized",
      db_slug: clean(product.db_slug || product.source_slug || product.source_db, 120).toLowerCase(),
      copos_code: clean(item?.code, 80), match_method: method || (item ? "code" : ""),
      on_hand: onHand, shelf_stock: shelf, back_stock: back,
      srp: r2(srp), cost: r2(cost),
      expiring_units: expiringUnits, earliest_expiry: earliestExpiry, days_left: daysLeft,
    };
    let row;
    if (onHand < 0) {
      const fallbackPar = p.fallback_par_units;
      const parSuggestion = rate > 0 ? Math.ceil(rate * parDays) : fallbackPar;
      const rop = rate > 0 ? Math.ceil(rate * (lead + safety)) : p.fallback_reorder_floor;
      const spoilRisk = Math.min(Math.max(0, onHand), Math.round(spoilageAtRisk(lots, rate, horizon)));
      row = {
        ...base, usable_stock: 0, spoilage_risk: spoilRisk,
        daily_rate: r1(rate), velocity_basis: vel.basis, velocity_source: vel.source, confidence: "low",
        days_of_supply: null, usable_days_supply: null,
        reorder_point: rop, par_suggestion: parSuggestion, par_days_effective: parDays,
        projected_stock_at_delivery: 0, suggested_order: 0, estimated_order_cost: 0,
        status: "count_first", priority: "high", action: "Fix negative stock count first — do not order until counted",
        reasons: ["negative_stock"], needs_count: true,
      };
    } else if (rate <= 0) {
      const parSuggestion = p.fallback_par_units;
      const rop = p.fallback_reorder_floor;
      const spoilRisk = Math.min(onHand, Math.round(spoilageAtRisk(lots, 0, horizon)));
      const usable = Math.max(0, onHand - spoilRisk);
      const low = onHand <= rop;
      let status, priority, action, orderQty = 0;
      if (onHand <= 0) {
        status = "order_now"; priority = "medium";
        action = "Out of stock — inventory-only fallback (no sales velocity); verify demand";
        orderQty = Math.max(1, parSuggestion - usable);
      } else if (low) {
        status = "order_now"; priority = "medium";
        action = "Low stock — inventory-only fallback (no sales velocity); verify demand";
        orderQty = Math.max(0, parSuggestion - usable);
      } else if (spoilRisk >= onHand * 0.5 && onHand > 0) {
        status = "watch"; priority = "medium";
        action = "Expiring/low-velocity stock — do not order; markdown or rotate first";
        orderQty = 0;
      } else if (onHand > parSuggestion * 2) {
        status = "overstock"; priority = "low";
        action = "Overstock vs fallback par — no order";
        orderQty = 0;
      } else {
        status = "no_order"; priority = "low";
        action = "No order needed (inventory-only fallback; stock above floor)";
        orderQty = 0;
      }
      row = {
        ...base, usable_stock: usable, spoilage_risk: spoilRisk,
        daily_rate: 0, velocity_basis: "none", velocity_source: "inventory_only_fallback", confidence: "low",
        days_of_supply: null, usable_days_supply: null,
        reorder_point: rop, par_suggestion: parSuggestion, par_days_effective: null,
        projected_stock_at_delivery: usable, suggested_order: orderQty,
        estimated_order_cost: r2(orderQty * cost),
        status, priority, action,
        reasons: ["inventory_only_fallback", ...(low ? ["below_fallback_floor"] : []), ...(spoilRisk > 0 ? ["expiring_stock"] : []),
          ...(onHand > parSuggestion * 2 ? ["overstock_vs_par"] : [])],
      };
    } else {
      const rop = Math.max(1, Math.ceil(rate * (lead + safety)));
      const parSuggestion = Math.max(rop, Math.ceil(rate * parDays));
      const spoilRisk = Math.min(onHand, Math.round(spoilageAtRisk(lots, rate, horizon)));
      const usable = Math.max(0, onHand - spoilRisk);
      const projected = Math.max(0, r2(usable - rate * lead));
      const daysSupply = r1(onHand / rate);
      const usableDays = r1(usable / rate);
      const below = usable <= rop;
      const projectedShort = projected <= 0 && usable > 0 || onHand <= 0;
      let status, priority, action, orderQty = 0;
      if (onHand <= 0) {
        status = "order_now"; priority = "urgent";
        action = "Out of stock — order now";
        orderQty = Math.max(1, Math.ceil(parSuggestion - projected));
      } else if (below) {
        status = "order_now";
        priority = (usableDays <= lead || projected <= 0) ? "urgent" : "high";
        action = usableDays <= lead
          ? "Order now — stock will not cover lead time"
          : "Order now — below reorder point";
        orderQty = Math.max(1, Math.ceil(parSuggestion - projected));
      } else if (spoilRisk >= onHand * 0.5 && onHand > 0) {
        status = "watch"; priority = "medium";
        action = "High spoilage risk — do not order; sell by/markdown first";
        orderQty = 0;
      } else if (onHand > parSuggestion * 1.5) {
        status = "overstock"; priority = "low";
        action = "Overstock vs par — no order";
        orderQty = 0;
      } else {
        status = "no_order"; priority = "low";
        action = "Stock above reorder point — no order";
        orderQty = 0;
      }
      row = {
        ...base, usable_stock: usable, spoilage_risk: spoilRisk,
        daily_rate: r1(rate), velocity_basis: vel.basis, velocity_source: vel.source, confidence: vel.confidence,
        days_of_supply: daysSupply, usable_days_supply: usableDays,
        reorder_point: rop, par_suggestion: parSuggestion, par_days_effective: parDays,
        projected_stock_at_delivery: projected, suggested_order: orderQty,
        estimated_order_cost: r2(orderQty * cost),
        status, priority, action,
        reasons: [...(onHand <= 0 ? ["out_of_stock"] : []), ...(below ? ["below_reorder_point"] : []),
          ...(usableDays <= lead ? ["lead_time_risk"] : []), ...(spoilRisk > 0 ? ["expiring_stock"] : []),
          ...(onHand > parSuggestion * 1.5 ? ["overstock_vs_par"] : []),
          ...(projectedShort ? ["stockout_before_delivery"] : [])],
      };
    }
    rows.push(row);
  }

  const statusOrder = { order_now: 0, count_first: 1, watch: 2, overstock: 3, no_order: 4 };
  const prioOrder = { urgent: 0, high: 1, medium: 2, low: 3 };
  rows.sort((a, b) => {
    const so = (statusOrder[a.status] ?? 9) - (statusOrder[b.status] ?? 9);
    if (so) return so;
    const po = (prioOrder[a.priority] ?? 9) - (prioOrder[b.priority] ?? 9);
    if (po) return po;
    const oc = (b.suggested_order * (b.cost || 1)) - (a.suggested_order * (a.cost || 1));
    if (oc) return oc > 0 ? 1 : -1;
    return (a.description + a.upc).localeCompare(b.description + b.upc);
  });

  const by_status = {}, by_priority = {}, by_velocity_source = {}, by_category = {}, by_aisle = {}, by_vendor = {};
  let orderLines = 0, orderUnits = 0, estimatedCost = 0;
  for (const r of rows) {
    by_status[r.status] = (by_status[r.status] || 0) + 1;
    by_priority[r.priority] = (by_priority[r.priority] || 0) + 1;
    by_velocity_source[r.velocity_source] = (by_velocity_source[r.velocity_source] || 0) + 1;
    const cat = r.category || "Uncategorized";
    by_category[cat] = (by_category[cat] || 0) + 1;
    const aisle = r.db_slug || "(no aisle)";
    by_aisle[aisle] = (by_aisle[aisle] || 0) + 1;
    const vendor = r.vendor || "(no vendor)";
    if (!by_vendor[vendor]) by_vendor[vendor] = { items: 0, order_lines: 0, suggested_order: 0, estimated_cost: 0 };
    by_vendor[vendor].items += 1;
    if (r.suggested_order > 0) {
      orderLines += 1;
      orderUnits += r.suggested_order;
      estimatedCost = r2(estimatedCost + r.suggested_order * r.cost);
      by_vendor[vendor].order_lines += 1;
      by_vendor[vendor].suggested_order += r.suggested_order;
      by_vendor[vendor].estimated_cost = r2(by_vendor[vendor].estimated_cost + r.suggested_order * r.cost);
    }
  }
  const vendorList = Object.entries(by_vendor).map(([name, v]) => ({ name, ...v }))
    .sort((a, b) => b.estimated_cost - a.estimated_cost || b.items - a.items || a.name.localeCompare(b.name));
  const summary = {
    items_in_scope: rows.length,
    order_lines: orderLines, order_units: orderUnits, estimated_order_cost: estimatedCost,
    by_status, by_priority, by_velocity_source, by_category, by_aisle, by_vendor,
    vendors_with_orders: vendorList.filter((v) => v.order_lines > 0).length,
    velocity_sources: Object.keys(by_velocity_source).length,
  };
  const topRows = rows.slice(0, cap);
  return {
    model_version: "par-v1",
    generated_at: new Date().toISOString(),
    today: todayVal,
    params: p,
    params_text: replenishmentParamsText(p),
    assumptions: "Read-only replenishment suggestion. Never changes stock, orders, prices or CoPOS data. " +
      "When CoPOS sales/movement velocity is available: ROP = ceil(daily rate × (lead+safety days)); " +
      "par = ceil(daily rate × max(par days, lead+safety+1)); order up to par minus projected usable stock at delivery; " +
      "usable stock = on-hand minus FEFO expiring-lot spoilage risk. Without velocity: inventory-only fallback " +
      `(par ${p.fallback_par_units}u, floor ${p.fallback_reorder_floor}u) and low confidence. Negative stock is flagged count-first.`,
    summary,
    rows_total: rows.length,
    rows_returned: topRows.length,
    rows: topRows,
    vendors: vendorList,
  };
}

export function replenishmentText(result, maxRows = 30) {
  const s = result?.summary || {};
  const lines = [
    "REPLENISHMENT & PAR SUGGESTIONS (read-only — no live data changed)",
    `Scenario: ${result?.params_text || ""}`,
    `Items ${s.items_in_scope || 0} · order lines ${s.order_lines || 0} · order units ${s.order_units || 0} · est cost $${Number(s.estimated_order_cost || 0).toFixed(2)} · vendors with orders ${s.vendors_with_orders || 0}`,
    `Status: ${Object.entries(s.by_status || {}).map(([k, v]) => `${k}=${v}`).join(", ") || "none"} · sources: ${Object.entries(s.by_velocity_source || {}).map(([k, v]) => `${k}=${v}`).join(", ") || "none"}`,
  ];
  if (s.vendors_with_orders) {
    lines.push("Vendors to order:");
    for (const v of (result.vendors || []).filter((x) => x.order_lines > 0).slice(0, 15)) {
      lines.push(`  ${v.name.slice(0, 36).padEnd(36)} lines ${v.order_lines} units ${v.suggested_order} est $${Number(v.estimated_cost).toFixed(2)}`);
    }
  }
  const rows = result?.rows || [];
  if (!rows.length) {
    lines.push("No in-scope products found.");
    return lines.join("\n") + "\n";
  }
  lines.push(`Top ${Math.min(rows.length, maxRows)} of ${result.rows_total} item(s):`);
  for (const r of rows.slice(0, maxRows)) {
    lines.push(`  [${(r.priority || "").toUpperCase().padEnd(6)}] ${r.status.padEnd(10)} ${r.description.slice(0, 42).padEnd(42)} ` +
      `${String(r.db_slug || "—").padEnd(11)} on_hand ${r.on_hand} usable ${r.usable_stock} rate ${r.daily_rate}/d (${r.velocity_source}) ` +
      `ROP ${r.reorder_point} par ${r.par_suggestion} order ${r.suggested_order} ($${Number(r.estimated_order_cost).toFixed(2)}) — ${r.action}`);
  }
  return lines.join("\n") + "\n";
}

export function replenishmentRowsCsv(result) {
  const cols = ["upc", "description", "brand", "vendor", "category", "db_slug", "copos_code", "match_method",
    "on_hand", "shelf_stock", "back_stock", "usable_stock", "spoilage_risk", "expiring_units",
    "earliest_expiry", "days_left", "daily_rate", "velocity_basis", "velocity_source", "confidence",
    "days_of_supply", "usable_days_supply", "reorder_point", "par_suggestion", "par_days_effective",
    "projected_stock_at_delivery", "suggested_order", "estimated_order_cost", "srp", "cost",
    "status", "priority", "action", "reasons"];
  const esc = (v) => {
    const s = Array.isArray(v) ? v.join(";") : (v === null || v === undefined ? "" : String(v));
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const lines = [cols.join(",")];
  for (const r of result?.rows || []) lines.push(cols.map((c) => esc(r[c])).join(","));
  return lines.join("\r\n") + "\r\n";
}
