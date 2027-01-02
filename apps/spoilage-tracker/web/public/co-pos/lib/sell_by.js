// Sell-by risk / replenishment scoring (CoPOS velocity + inventory + spoilage).
// Mirrors copos-bridge/sell_by.py. Pure functions; used by the web bridge API
// and Node tests. No writes.
import { canonicalCode, parseNumber, pluCrossCheckCandidates } from "./format.js";
import { aliasCandidates } from "./registry.js";

const UNKNOWN_EXPIRY = "9999-12-31";

function clean(v) { return String(v ?? "").trim(); }
function num(v, fallback = 0) {
  const n = parseNumber(v);
  return n === null || n === undefined || Number.isNaN(Number(n)) ? fallback : Number(n);
}
function parseDay(v) {
  const s = clean(v).slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return null;
  const t = Date.UTC(Number(s.slice(0, 4)), Number(s.slice(5, 7)) - 1, Number(s.slice(8, 10)));
  return Number.isFinite(t) ? new Date(t) : null;
}
function dayIso(d) { return d ? d.toISOString().slice(0, 10) : ""; }
function daysBetween(earlier, later) {
  if (!earlier || !later) return null;
  return Math.round((later.getTime() - earlier.getTime()) / 86400000);
}

export function canonicalKey(code) {
  const raw = clean(code).replace(/^'/, "");
  return raw ? canonicalCode(raw) : "";
}

function standardCandidates(rawCode) {
  const raw = clean(rawCode).replace(/^'/, "");
  if (!raw) return [];
  const out = [];
  const add = (v) => { const c = clean(v); if (c && !out.includes(c)) out.push(c); };
  add(raw);
  if (/^\d+$/.test(raw)) {
    const stripped = raw.replace(/^0+/, "");
    for (const n of [8, 12, 13, 14]) if (raw.length >= n) add(raw.slice(-n));
    if (raw.length === 12) add("0" + raw);
    if (raw.length === 13 && raw.startsWith("0")) add(raw.slice(1));
    if (stripped && stripped.length >= 1 && stripped.length <= 7) add("." + stripped);
  }
  return out;
}

export function candidateKeys(rawCode, registry = null) {
  const raw = clean(rawCode).replace(/^'/, "");
  if (!raw) return [];
  const out = [];
  const add = (v) => { const c = clean(v); if (c && !out.includes(c)) out.push(c); };
  for (const c of standardCandidates(raw)) add(c);
  for (const c of pluCrossCheckCandidates(raw)) add(c);
  add(canonicalCode(raw));
  for (const c of pluCrossCheckCandidates(raw)) {
    if (/^\.?\d{1,7}$/.test(c)) add(canonicalCode(c));
  }
  for (const c of aliasCandidates(raw, registry || {})) {
    add(c);
    add(canonicalCode(c));
  }
  return out;
}

export function buildMatcher(items) {
  const byRaw = new Map();
  const byCanonical = new Map();
  for (const item of items || []) {
    for (const field of ["code", "alt_code"]) {
      const raw = clean(item[field]);
      if (!raw) continue;
      if (!byRaw.has(raw)) byRaw.set(raw, { item, field });
      const bare = raw.replace(/^'/, "");
      if (!byRaw.has(bare)) byRaw.set(bare, { item, field });
      const key = canonicalCode(bare);
      if (key && !byCanonical.has(key)) byCanonical.set(key, item);
    }
  }
  return { byRaw, byCanonical };
}

export function matchItem(code, matcher, registry = null) {
  const raw = clean(code).replace(/^'/, "");
  if (!raw) return { item: null, method: "" };
  const standard = new Set(standardCandidates(raw));
  for (const cand of candidateKeys(raw, registry)) {
    const hit = matcher.byRaw.get(cand);
    if (hit) {
      let method = hit.field === "alt_code" ? "alt_code" : "code";
      if (!standard.has(cand) && cand !== raw) method = "plu_suffix";
      return { item: hit.item, method };
    }
    const key = canonicalCode(cand);
    if (key && matcher.byCanonical.has(key)) {
      return { item: matcher.byCanonical.get(key),
        method: key === canonicalCode(raw) ? "code" : "plu_suffix" };
    }
  }
  return { item: null, method: "" };
}

export function lotsFor(code, lotsByCanonical, lotsByRaw, registry = null) {
  const seen = new Set();
  const out = [];
  for (const c of candidateKeys(code, registry)) {
    const raw = clean(c);
    const key = canonicalCode(raw);
    const pool = [
      ...(lotsByRaw.get(raw) || []),
      ...(lotsByCanonical.get(key) || []),
    ];
    for (const lot of pool) {
      const ident = `${lot.upc}\u0000${lot.expiration_date}\u0000${lot.remaining}\u0000${lot.location}`;
      if (seen.has(ident)) continue;
      seen.add(ident);
      out.push(lot);
    }
  }
  return out;
}

function primaryRank(r) {
  const qty = num(r.quantity_on_hand ?? r.qty ?? 0);
  return [
    qty > 0 ? 1 : 0,
    clean(r.db_slug || r.source_slug || r.source_db).toLowerCase() !== "default" ? 1 : 0,
    clean(r.title || r.description) ? 1 : 0,
    qty,
  ];
}
function better(row, rowB) {
  const a = primaryRank(row), b = primaryRank(rowB);
  for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) return a[i] > b[i];
  return false;
}

function dailyRate(item, recentSales, key) {
  const recent = num(recentSales?.[key], 0);
  if (recent > 0) return { rate: recent / 30, basis: "30d", recent30: recent, sales6mo: item ? num(item.sales_6mo, 0) : null };
  if (item) {
    for (const [field, days, label] of [["sales_30d", 30, "30d"], ["sales_3mo", 90, "3mo"], ["sales_6mo", 180, "6mo"]]) {
      const val = num(item[field], 0);
      if (val > 0) return { rate: val / days, basis: label, recent30: 0, sales6mo: item.sales_6mo === undefined || item.sales_6mo === null ? null : num(item.sales_6mo, 0) };
    }
  }
  return { rate: 0, basis: "none", recent30: 0, sales6mo: item && item.sales_6mo !== undefined && item.sales_6mo !== null ? num(item.sales_6mo, 0) : null };
}

export function scoreSellByRisk({
  products = [], coposItems = [], spoilageRows = [], recentSales = {},
  today = "", windowDays = 14, limit = 100, registry = null,
} = {}) {
  const todayIso = /^\d{4}-\d{2}-\d{2}$/.test(clean(today)) ? clean(today) : new Date().toISOString().slice(0, 10);
  const todayDay = parseDay(todayIso);
  const window = Math.max(1, Math.trunc(Number(windowDays) || 14));
  const matcher = buildMatcher(coposItems);
  const lotsByCanonical = new Map(), lotsByRaw = new Map();
  let activeSpoilageLots = 0;
  for (const lot of spoilageRows || []) {
    if (clean(lot.entry_mode).toLowerCase() === "spoilage") continue;
    if (Number(lot.deleted || 0) !== 0) continue;
    const rem = Math.max(0, Math.trunc(num(lot.quantity) - num(lot.thrown_away)));
    if (rem <= 0) continue;
    const upc = clean(lot.upc);
    if (!upc) continue;
    const expiry = parseDay(lot.expiration_date);
    const entry = {
      upc,
      expiration_date: expiry ? dayIso(expiry) : "",
      remaining: rem,
      location: ["shelf", "shelves"].includes(clean(lot.location).toLowerCase()) ? "shelf" : "backstock",
      entry_mode: clean(lot.entry_mode).toLowerCase() || "delivery",
    };
    if (!lotsByRaw.has(upc)) lotsByRaw.set(upc, []);
    lotsByRaw.get(upc).push(entry);
    activeSpoilageLots += 1;
    const key = canonicalKey(upc);
    if (key) {
      if (!lotsByCanonical.has(key)) lotsByCanonical.set(key, []);
      lotsByCanonical.get(key).push(entry);
    }
  }
  const primary = new Map();
  for (const row of products || []) {
    const upc = clean(row.upc);
    const key = canonicalKey(upc);
    if (!key) continue;
    const prev = primary.get(key);
    if (!prev || better(row, prev)) primary.set(key, row);
  }
  const pseudo = [];
  for (const [key, lots] of lotsByCanonical) {
    if (primary.has(key)) continue;
    const rem = lots.reduce((s, l) => s + l.remaining, 0);
    if (rem <= 0) continue;
    pseudo.push({
      upc: clean(lots[0].upc), title: "", brand: "", category: "",
      source_db: "", db_slug: "", source_slug: "", quantity_on_hand: rem,
      shelf_stock: lots.filter((l) => l.location === "shelf").reduce((s, l) => s + l.remaining, 0),
      back_stock: lots.filter((l) => l.location !== "shelf").reduce((s, l) => s + l.remaining, 0),
      _spoilage_only: true,
    });
  }

  function evaluate(product, spoilageOnly = false) {
    const upc = clean(product.upc);
    if (!upc) return null;
    const key = canonicalKey(upc);
    const { item, method } = matchItem(upc, matcher, registry);
    const lots = lotsFor(upc, lotsByCanonical, lotsByRaw, registry);
    const remTotal = lots.reduce((s, l) => s + l.remaining, 0);
    const shelfLots = lots.filter((l) => l.location === "shelf").reduce((s, l) => s + l.remaining, 0);
    const backLots = remTotal - shelfLots;
    const known = lots.map((l) => parseDay(l.expiration_date)).filter((d) => d && dayIso(d) !== UNKNOWN_EXPIRY);
    known.sort((a, b) => a.getTime() - b.getTime());
    const earliest = known.length ? known[0] : null;
    const daysLeft = earliest ? daysBetween(todayDay, earliest) : null;
    const expired = Boolean(daysLeft !== null && daysLeft < 0 && remTotal > 0);

    let onHand = spoilageOnly ? remTotal : Math.trunc(num(product.quantity_on_hand ?? product.qty ?? 0));
    let shelf = Math.trunc(num(product.shelf_stock));
    let back = Math.trunc(num(product.back_stock));
    if (product.shelf_stock === undefined && product.back_stock === undefined) {
      shelf = Math.max(0, onHand); back = 0;
    } else if (shelf + back !== onHand && onHand >= 0) {
      back = Math.min(Math.max(0, back), onHand);
      shelf = onHand - back;
    }
    const dr = dailyRate(item, recentSales, key);
    let rate = dr.rate;
    let basis = dr.basis;
    const recent30 = dr.recent30;
    let sales30d = item && item.sales_30d !== undefined && item.sales_30d !== null ? num(item.sales_30d, 0) : recent30;
    if (!item && recentSales[key]) {
      rate = num(recentSales[key], 0) / 30;
      basis = "30d";
    }
    const daysSupply = rate > 0 ? onHand / rate : null;
    const sales3mo = item && item.sales_3mo !== undefined && item.sales_3mo !== null ? num(item.sales_3mo, 0) : 0;
    const sales6mo = item ? (item.sales_6mo === undefined || item.sales_6mo === null ? null : num(item.sales_6mo, 0)) : null;

    let riskUnits = 0;
    if (remTotal > 0 && daysLeft !== null) {
      if (daysLeft < 0) riskUnits = remTotal;
      else riskUnits = Math.max(0, remTotal - rate * Math.max(0, daysLeft));
    }
    const riskUnitsInt = Math.round(riskUnits);
    let risk = "low", action = "Monitor", score = 0;
    if (expired) {
      risk = "critical";
      action = "Expired stock — remove/markdown and check the lot";
      score = 500 + remTotal * 10 + Math.abs(daysLeft || 0) * 5;
    } else if (daysLeft !== null && daysLeft <= window && remTotal > 0) {
      if (riskUnitsInt > 0 || rate <= 0) {
        risk = "high";
        action = "Markdown / rotate now — stock may expire before it sells";
        score = 350 + riskUnitsInt * 10 + Math.max(0, window - daysLeft) * 4;
      } else {
        risk = "medium";
        action = "Expiring soon — rotate and watch sell-through";
        score = 230 + remTotal * 2 + Math.max(0, window - daysLeft) * 2;
      }
    } else if (onHand > 0 && rate <= 0) {
      risk = "medium";
      action = "No recent sales — review overstock / consider markdown";
      score = 180 + onHand;
    } else if (daysSupply !== null && daysSupply >= 45 && onHand > 0) {
      risk = daysSupply >= 90 ? "medium" : "low";
      action = "Overstock vs sales velocity — reduce order";
      score = (risk === "medium" ? 210 : 60) + daysSupply;
    }
    const reorderNeeded = Boolean(rate > 0 && onHand <= 0);
    if (reorderNeeded) {
      action = "Out of stock — reorder";
      score = Math.max(score, 120 + rate * 5);
    }
    if (risk === "low" && !reorderNeeded && onHand >= 0 && !expired) return null;
    const description = clean(product.title || product.description || (item ? item.description : ""));
    let srp = parseNumber(product.srp !== undefined && product.srp !== null ? product.srp : product.price);
    let cost = parseNumber(product.cost);
    if (srp === null && item) srp = parseNumber(item.unit_srp);
    if (cost === null && item) cost = parseNumber(item.unit_cost);
    const stockValue = Number((Math.max(0, onHand) * num(cost ?? srp ?? 0)).toFixed(2));
    return {
      upc,
      copos_code: item ? clean(item.code) : "",
      description: description || (item ? clean(item.description) : ""),
      brand: clean(product.brand || ""),
      category: clean(product.category || ""),
      db: clean(product.source_db || product.db_slug || product.source_slug || ""),
      on_hand: onHand,
      shelf_stock: shelf,
      back_stock: back,
      spoilage_remaining: remTotal,
      spoilage_shelf: shelfLots,
      spoilage_back: backLots,
      lot_count: lots.length,
      earliest_expiry: earliest ? dayIso(earliest) : "",
      days_left: daysLeft,
      expired,
      risk, action, risk_score: score, risk_units: riskUnitsInt,
      sales_30d: Number(sales30d.toFixed(2)),
      sales_3mo: Number(sales3mo.toFixed(2)),
      sales_6mo: sales6mo === null ? null : Number(sales6mo.toFixed(2)),
      sales_basis: basis,
      daily_rate: Number(rate.toFixed(3)),
      days_of_supply: daysSupply === null ? null : Number(daysSupply.toFixed(1)),
      reorder_needed: reorderNeeded,
      unit_srp: srp,
      unit_cost: cost,
      stock_value: Number.isFinite(stockValue) ? stockValue : 0,
      last_sold: item ? clean(item.date_last_sold) : "",
      match_method: method,
      spoilage_only: spoilageOnly,
    };
  }

  const rows = [];
  for (const row of primary.values()) {
    const res = evaluate(row);
    if (res) rows.push(res);
  }
  for (const row of pseudo) {
    const res = evaluate(row, true);
    if (res) rows.push(res);
  }
  rows.sort((a, b) => {
    if (b.risk_score !== a.risk_score) return b.risk_score - a.risk_score;
    const da = a.days_left === null ? 99999 : a.days_left;
    const db = b.days_left === null ? 99999 : b.days_left;
    if (da !== db) return da - db;
    const desc = a.description.toLowerCase().localeCompare(b.description.toLowerCase());
    if (desc) return desc;
    return a.upc.localeCompare(b.upc);
  });
  const counts = { critical: 0, high: 0, medium: 0, low: 0 };
  for (const r of rows) counts[r.risk] = (counts[r.risk] || 0) + 1;
  const summary = {
    today: todayIso,
    window_days: window,
    items_evaluated: primary.size + pseudo.length,
    rows: rows.length,
    returned: Math.min(rows.length, Math.max(0, Math.trunc(Number(limit) || 100))),
    risk_counts: counts,
    expired_items: rows.filter((r) => r.expired).length,
    expiring_items: rows.filter((r) => r.days_left !== null && r.days_left >= 0 && r.days_left <= window).length,
    at_risk_units: rows.reduce((s, r) => s + r.risk_units, 0),
    stock_value_at_risk: Number(rows.filter((r) => ["critical", "high"].includes(r.risk))
      .reduce((s, r) => s + r.stock_value, 0).toFixed(2)),
    reorder_items: rows.filter((r) => r.reorder_needed).length,
    no_sales_stock_items: rows.filter((r) => r.sales_basis === "none" && r.on_hand > 0).length,
    copos_items: (coposItems || []).length,
    spoilage_lots: activeSpoilageLots,
  };
  return { summary, rows: rows.slice(0, Math.max(0, Math.trunc(Number(limit) || 100))) };
}
