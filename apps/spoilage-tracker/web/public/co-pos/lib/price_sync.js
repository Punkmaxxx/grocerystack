// Price sync / drift audit between Barcode Inventory and CoPOS.
// Mirrors copos-bridge/price_sync.py. Read-only scoring only.
import {
  cleanText, parseNumber, canonicalCode, pluCrossCheckCandidates,
  normalizeCatalog, writeTableText, PRICING_COLUMNS, PRICING_PREAMBLE,
} from "./format.js";
import { aliasCandidates } from "./registry.js";

function _num(v) { return parseNumber(v); }
function _parseDay(v) {
  const s = cleanText(v).slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return null;
  const d = new Date(`${s}T12:00:00Z`);
  return Number.isFinite(d.getTime()) ? s : null;
}
function standardCandidates(rawCode) {
  const raw = cleanText(rawCode).replace(/^'/, "");
  if (!raw) return [];
  const out = [];
  const add = (v) => { const c = cleanText(v); if (c && !out.includes(c)) out.push(c); };
  add(raw);
  if (/^\d+$/.test(raw)) {
    const stripped = raw.replace(/^0+/, "");
    for (const n of [8, 12, 13, 14]) if (raw.length >= n) add(raw.slice(-n));
    if (raw.length === 12) add("0" + raw);
    if (raw.length === 13 && raw.startsWith("0")) add(raw.slice(1));
    if (stripped && stripped.length <= 7) add("." + stripped);
  }
  return out;
}
function candidateKeys(rawCode, registry = null) {
  const raw = cleanText(rawCode).replace(/^'/, "");
  const out = [];
  const add = (v) => { const c = cleanText(v); if (c && !out.includes(c)) out.push(c); };
  for (const c of standardCandidates(raw)) add(c);
  for (const c of pluCrossCheckCandidates(raw)) add(c);
  add(canonicalCode(raw));
  for (const c of aliasCandidates(raw, registry || {})) {
    add(c);
    add(canonicalCode(c));
  }
  return out;
}
function buildMatcher(items) {
  const byRaw = new Map(), byCanonical = new Map();
  for (const item of items || []) {
    for (const field of ["code", "alt_code"]) {
      const raw = cleanText(item[field]);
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
function matchItem(code, matcher, registry = null) {
  const raw = cleanText(code).replace(/^'/, "");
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
      return { item: matcher.byCanonical.get(key), method: key === canonicalCode(raw) ? "code" : "plu_suffix" };
    }
  }
  return { item: null, method: "" };
}

function primaryProducts(catalog) {
  const norm = normalizeCatalog(catalog || {});
  const primary = new Map();
  for (const p of norm.products || []) {
    const upc = cleanText(p.upc);
    const key = canonicalCode(upc);
    if (!key) continue;
    const prev = primary.get(key);
    if (!prev) { primary.set(key, p); continue; }
    const rank = (r) => [
      Number(r.quantity_on_hand ?? r.qty ?? 0) > 0 ? 1 : 0,
      cleanText(r.db_slug || r.source_slug).toLowerCase() !== "default" ? 1 : 0,
      cleanText(r.title || r.description) ? 1 : 0,
      Number(r.quantity_on_hand ?? r.qty ?? 0),
    ];
    const a = rank(p), b = rank(prev);
    let better = false;
    for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) { better = a[i] > b[i]; break; }
    if (better) primary.set(key, p);
  }
  return primary;
}

function saleState(item, todayIso) {
  const salePrice = _num(item.sale_price);
  const starts = _parseDay(item.sale_starts);
  const ends = _parseDay(item.sale_ends);
  const hasSale = salePrice !== null && salePrice > 0;
  let active = false, expired = false, upcoming = false;
  if (hasSale) {
    if (starts && starts > todayIso) upcoming = true;
    else if (ends && ends < todayIso) expired = true;
    else active = true;
  }
  const msale = _num(item.member_sale_price);
  const mstarts = _parseDay(item.member_sale_starts);
  const mends = _parseDay(item.member_sale_ends);
  const mactive = msale !== null && msale > 0 && (!mstarts || mstarts <= todayIso) && (!mends || mends >= todayIso);
  return {
    sale_price: salePrice,
    sale_starts: cleanText(item.sale_starts).slice(0, 10),
    sale_ends: cleanText(item.sale_ends).slice(0, 10),
    sale_active: active, sale_expired: expired, sale_upcoming: upcoming,
    member_sale_price: msale, member_sale_active: mactive,
  };
}

export function scorePriceSync(catalog, coposItems, {
  today = "", tolerance = 0.005, limit = 250, registry = null,
} = {}) {
  const todayIso = _parseDay(today) || new Date().toISOString().slice(0, 10);
  const tol = Math.max(0, Number(tolerance) || 0.005);
  const primary = primaryProducts(catalog);
  const matcher = buildMatcher(coposItems);
  const matchedCodes = new Set();
  const rows = [];
  const localOnly = [];
  let matched = 0, clean = 0;
  for (const p of primary.values()) {
    const upc = cleanText(p.upc);
    const { item, method } = matchItem(upc, matcher, registry);
    if (!item) {
      localOnly.push({ upc, description: cleanText(p.title || p.description), db: cleanText(p.source_db || p.db_slug) });
      continue;
    }
    matched += 1;
    matchedCodes.add(cleanText(item.code));
    const lsrp = _num(p.srp !== undefined && p.srp !== null ? p.srp : p.price);
    const lcost = _num(p.cost);
    const csrp = _num(item.unit_srp);
    const ccost = _num(item.unit_cost);
    const srpDelta = csrp !== null && lsrp !== null ? Math.round((csrp - lsrp) * 100) / 100 : null;
    const costDelta = ccost !== null && lcost !== null ? Math.round((ccost - lcost) * 100) / 100 : null;
    const issues = [];
    if (lsrp !== null && csrp !== null) {
      if (Math.abs(csrp - lsrp) > tol) issues.push(csrp > lsrp ? "srp_copos_higher" : "srp_local_higher");
    } else if (lsrp === null && csrp !== null) issues.push("srp_missing_local");
    else if (csrp === null && lsrp !== null) issues.push("srp_missing_copos");
    if (lcost !== null && ccost !== null) {
      if (Math.abs(ccost - lcost) > tol) issues.push(ccost > lcost ? "cost_copos_higher" : "cost_local_higher");
    } else if (lcost === null && ccost !== null) issues.push("cost_missing_local");
    else if (ccost === null && lcost !== null) issues.push("cost_missing_copos");
    const sale = saleState(item, todayIso);
    const saleIssue = sale.sale_expired ? "sale_expired" : (sale.sale_active ? "sale_active" : (sale.sale_upcoming ? "sale_upcoming" : ""));
    if (!issues.length && !saleIssue) { clean += 1; continue; }
    let action = "";
    if (issues.length) {
      action = issues.some((x) => x.endsWith("_missing_copos") || x.endsWith("_higher"))
        ? "Review: local and CoPOS prices differ (push IPTMP or pull CoPOS)"
        : "Review: CoPOS prices missing or lower (pull from CoPOS or update CoPOS)";
    }
    if (saleIssue === "sale_expired") action = (action ? action + "; " : "") + "Sale window expired — verify/clear CoPOS sale";
    else if (saleIssue === "sale_active") action = (action ? action + "; " : "") + "Sale active in CoPOS";
    else if (saleIssue === "sale_upcoming") action = (action ? action + "; " : "") + "Sale starts soon";
    const canPush = (lsrp !== null || lcost !== null) && issues.length > 0;
    const canPull = (csrp !== null || ccost !== null) && issues.length > 0;
    rows.push({
      upc, local_db: cleanText(p.source_db || p.db_slug), db_slug: cleanText(p.db_slug || p.source_slug),
      description: cleanText(p.title || p.description || item.description),
      copos_code: cleanText(item.code), match_method: method,
      srp_local: lsrp, srp_copos: csrp, srp_delta: srpDelta,
      cost_local: lcost, cost_copos: ccost, cost_delta: costDelta,
      margin_local: lsrp && lcost !== null && lsrp > 0 ? Math.round((lsrp - lcost) / lsrp * 1000) / 10 : null,
      margin_copos: _num(item.margin),
      issues, drift: issues.length > 0, sale, sale_issue: saleIssue, action,
      has_issue: Boolean(issues.length || saleIssue),
      can_push_local: canPush, can_pull_copos: canPull,
    });
  }
  const coposOnly = (coposItems || []).filter((i) => !matchedCodes.has(cleanText(i.code)));
  rows.sort((a, b) => {
    if (a.drift !== b.drift) return a.drift ? -1 : 1;
    if ((a.sale_issue === "sale_expired") !== (b.sale_issue === "sale_expired")) return a.sale_issue === "sale_expired" ? -1 : 1;
    const d = a.description.toLowerCase().localeCompare(b.description.toLowerCase());
    return d || a.upc.localeCompare(b.upc);
  });
  const summary = {
    today: todayIso, tolerance: tol,
    local_items: primary.size, copos_items: (coposItems || []).length,
    matched, clean,
    mismatch_rows: rows.filter((r) => r.drift).length,
    sale_issue_rows: rows.filter((r) => ["sale_expired", "sale_active", "sale_upcoming"].includes(r.sale_issue)).length,
    sale_expired_rows: rows.filter((r) => r.sale_issue === "sale_expired").length,
    sale_active_rows: rows.filter((r) => r.sale_issue === "sale_active").length,
    srp_mismatch: rows.filter((r) => r.issues.some((x) => x.startsWith("srp_"))).length,
    cost_mismatch: rows.filter((r) => r.issues.some((x) => x.startsWith("cost_"))).length,
    missing_price_rows: rows.filter((r) => r.issues.some((x) => x.includes("_missing_"))).length,
    local_only: localOnly.length, copos_only: coposOnly.length,
    rows: rows.length, returned: Math.min(rows.length, Math.max(0, Math.trunc(Number(limit) || 250))),
  };
  return {
    summary,
    rows: rows.slice(0, Math.max(0, Math.trunc(Number(limit) || 250))),
    local_only: localOnly.slice(0, 50),
    copos_only: coposOnly.slice(0, 50).map((c) => ({
      code: cleanText(c.code), description: cleanText(c.description),
      unit_srp: c.unit_srp, unit_cost: c.unit_cost, sales_6mo: c.sales_6mo,
    })),
  };
}

export function buildPricePushRows(result, direction = "local_to_copos") {
  const out = [];
  for (const r of result.rows || []) {
    if (direction === "local_to_copos") {
      if (!r.can_push_local || !r.drift) continue;
      if (r.srp_local === null && r.cost_local === null) continue;
      out.push({
        code: r.upc, description: cleanText(r.description),
        unit_cost: r.cost_local !== null ? Number(r.cost_local).toFixed(2) : "",
        unit_srp: r.srp_local !== null ? Number(r.srp_local).toFixed(2) : "",
        qty_case: "", case_cost: "", case_retail: "",
      });
    } else {
      if (!r.can_pull_copos || !r.drift) continue;
      if (r.srp_copos === null && r.cost_copos === null) continue;
      out.push({
        code: r.copos_code || r.upc, description: cleanText(r.description),
        unit_cost: r.cost_copos !== null ? Number(r.cost_copos).toFixed(2) : "",
        unit_srp: r.srp_copos !== null ? Number(r.srp_copos).toFixed(2) : "",
        qty_case: "", case_cost: "", case_retail: "",
      });
    }
  }
  return out;
}

export function pricePushText(result, direction = "local_to_copos") {
  const rows = buildPricePushRows(result, direction);
  return {
    direction, rows, filename: "IPTMP001.TXT",
    text: writeTableText(PRICING_COLUMNS, rows, { preamble: PRICING_PREAMBLE }),
    summary: { rows: rows.length, direction },
  };
}
