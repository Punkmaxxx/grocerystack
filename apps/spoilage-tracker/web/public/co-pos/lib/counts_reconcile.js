// Count reconciliation + CoPOS INYYYYMM.TXT export helpers (mirrors count_reconcile.py).
import {
  cleanText, parseNumber, canonicalCode, pluCrossCheckCandidates,
  normalizeCatalog, COUNT_COLUMNS, writeTableText,
} from "./format.js";
import { compareCounts } from "./plan.js";
import { aliasCandidates } from "./registry.js";

export const VARIANCE_REASONS = [
  { code: "spoilage_waste", label: "Spoilage / waste",
    hint: "Product expired, damaged, or was thrown away; check Spoilage Tracker throw-aways." },
  { code: "unrecorded_sales", label: "Unrecorded sales / returns",
    hint: "CoPOS sales/returns not yet applied to inventory (run Daily Close)." },
  { code: "receiving", label: "Receiving / delivery error",
    hint: "Delivery checked in late, mis-scanned, or entered under another aisle." },
  { code: "theft_shrink", label: "Theft / unknown shrink",
    hint: "Unexplained loss not attributed to spoilage or sales." },
  { code: "count_error", label: "Count error / recount needed",
    hint: "Recount the shelf/backstock before trusting the variance." },
  { code: "other", label: "Other (note)",
    hint: "Other documented reason." },
];
export const REASON_CODES = new Set(VARIANCE_REASONS.map((r) => r.code));
export const REASON_LABELS = Object.fromEntries(VARIANCE_REASONS.map((r) => [r.code, r.label]));

function _num(v, fallback = 0) {
  const n = parseNumber(v);
  return n === null || n === undefined || Number.isNaN(Number(n)) ? fallback : Number(n);
}

function _candidateKeys(code, registry = null) {
  const raw = cleanText(code).replace(/^'/, "");
  if (!raw) return [];
  const keys = [];
  const add = (v) => { const c = cleanText(v); if (c && !keys.includes(c)) keys.push(c); };
  add(raw);
  add(canonicalCode(raw));
  for (const c of pluCrossCheckCandidates(raw)) {
    add(c);
    add(canonicalCode(c));
  }
  for (const c of aliasCandidates(raw, registry || {})) {
    add(c);
    add(canonicalCode(c));
  }
  return keys;
}

function _spoilageLookup(rows, registry = null) {
  const lookup = new Map();
  for (const r of rows || []) {
    if (String(r.entry_mode || "").toLowerCase() === "spoilage") continue;
    if (Number(r.deleted || 0) !== 0) continue;
    const rem = Math.max(0, Math.trunc(_num(r.quantity) - _num(r.thrown_away)));
    if (rem <= 0) continue;
    const upc = cleanText(r.upc);
    if (!upc) continue;
    const lot = {
      upc, expiration_date: cleanText(r.expiration_date).slice(0, 10),
      remaining: rem,
      location: ["shelf", "shelves"].includes(cleanText(r.location).toLowerCase()) ? "shelf" : "backstock",
    };
    for (const key of _candidateKeys(upc, registry)) {
      if (!lookup.has(key)) lookup.set(key, []);
      lookup.get(key).push(lot);
    }
  }
  return lookup;
}

function _spoilageFor(code, upc, lookup, registry = null) {
  const seen = new Set();
  const lots = [];
  for (const raw of [code, upc]) {
    for (const key of _candidateKeys(raw, registry)) {
      for (const lot of lookup.get(key) || []) {
        const ident = `${lot.upc}\u0000${lot.expiration_date}\u0000${lot.remaining}\u0000${lot.location}`;
        if (seen.has(ident)) continue;
        seen.add(ident); lots.push(lot);
      }
    }
  }
  const shelf = lots.filter((l) => l.location === "shelf").reduce((s, l) => s + l.remaining, 0);
  const back = lots.reduce((s, l) => s + l.remaining, 0) - shelf;
  return { lots, shelf, back };
}

function _reasonLookup(reasons, ...codes) {
  const map = reasons || {};
  for (const code of codes) {
    const raw = cleanText(code);
    if (!raw) continue;
    if (map[raw]) return cleanText(map[raw]);
    const can = canonicalCode(raw);
    if (can && map[can]) return cleanText(map[can]);
  }
  return "";
}

export function buildCountReconciliation(countRows, catalog, {
  month = "", dbSlugs = null, spoilageRows = [], reasons = {}, registry = null,
} = {}) {
  const cmp = compareCounts(countRows || [], catalog, { db_slugs: dbSlugs }, registry);
  const lookup = _spoilageLookup(spoilageRows, registry);
  const norm = normalizeCatalog(catalog || {});
  const localByUpc = new Map((norm.products || []).map((p) => [cleanText(p.upc), p]));
  const entries = [];
  const totals = {
    total: (cmp.entries || []).length, matched: 0, not_found: 0,
    variance_rows: 0, variance_short: 0, variance_over: 0, matched_clean: 0,
    spoilage_matches: 0, spoilage_mismatches: 0, missing_reason: 0,
    local_qty: 0, counted_qty: 0, variance_units: 0, net_variance: 0,
  };
  for (const raw of cmp.entries || []) {
    const e = { ...raw };
    const code = cleanText(e.code);
    if (e.matched) {
      totals.matched += 1;
      const local = localByUpc.get(cleanText(e.upc)) || {};
      const localQty = _num(e.current_qty);
      const counted = _num(e.counted_qty);
      const delta = Math.round((counted - localQty) * 100) / 100;
      const st = _spoilageFor(code, cleanText(e.upc), lookup, registry);
      const stTotal = st.shelf + st.back;
      const tracked = st.lots.length > 0;
      const stDelta = tracked ? stTotal - localQty : null;
      const reason = _reasonLookup(reasons, code, e.upc, e.canonical_key);
      const reasonRequired = delta !== 0;
      e.status = delta === 0 ? "match" : "variance";
      e.current_qty = localQty;
      e.counted_qty = counted;
      e.variance = delta;
      e.variance_direction = delta < 0 ? "short" : (delta > 0 ? "over" : "none");
      e.current_shelf = local.shelf_stock !== undefined ? Math.trunc(_num(local.shelf_stock)) : Math.max(0, Math.trunc(localQty));
      e.current_back = local.back_stock !== undefined ? Math.trunc(_num(local.back_stock)) : 0;
      e.spoilage_tracked = tracked;
      e.spoilage_shelf = st.shelf;
      e.spoilage_back = st.back;
      e.spoilage_total = stTotal;
      e.spoilage_delta = stDelta;
      e.spoilage_mismatch = Boolean(tracked && stDelta !== 0);
      e.reason = reason;
      e.reason_label = REASON_LABELS[reason] || reason;
      e.reason_required = reasonRequired;
      e.suggested_reasons = delta < 0
        ? ["spoilage_waste", "theft_shrink", "count_error"]
        : (delta > 0 ? ["receiving", "unrecorded_sales", "count_error"] : []);
      totals.local_qty += localQty;
      totals.counted_qty += counted;
      if (delta) {
        totals.variance_rows += 1;
        totals.variance_units += Math.abs(Math.round(delta));
        totals.net_variance += delta;
        totals[delta < 0 ? "variance_short" : "variance_over"] += 1;
        if (!reason) totals.missing_reason += 1;
      } else {
        totals.matched_clean += 1;
      }
      if (tracked) {
        if (e.spoilage_mismatch) totals.spoilage_mismatches += 1;
        else totals.spoilage_matches += 1;
      }
    } else {
      totals.not_found += 1;
      e.status = "unknown";
      e.current_qty = null;
      e.counted_qty = _num(e.counted_qty);
      e.variance = null;
      e.variance_direction = "unknown";
      e.spoilage_tracked = false;
      e.spoilage_shelf = 0;
      e.spoilage_back = 0;
      e.spoilage_total = 0;
      e.spoilage_delta = null;
      e.spoilage_mismatch = false;
      e.reason = _reasonLookup(reasons, code);
      e.reason_label = REASON_LABELS[e.reason] || "";
      e.reason_required = false;
      e.suggested_reasons = ["count_error"];
      totals.counted_qty += _num(e.counted_qty);
    }
    entries.push(e);
  }
  totals.ready_to_apply = totals.missing_reason === 0;
  return {
    count_month: cleanText(month), entries,
    summary: { ...totals, spoilage_available: true },
    totals,
    reasons: VARIANCE_REASONS,
  };
}

function _localQty(p) {
  if (p.quantity_on_hand !== undefined && p.quantity_on_hand !== null) return _num(p.quantity_on_hand);
  if (p.qty !== undefined && p.qty !== null) return _num(p.qty);
  return _num(p.shelf_stock) + _num(p.back_stock);
}

export function buildCountExport(catalog, { month = "", dbSlugs = null } = {}) {
  const m = cleanText(month) || new Date().toISOString().slice(0, 7).replace("-", "");
  const norm = normalizeCatalog(catalog || {});
  const allowed = Array.isArray(dbSlugs) ? new Set(dbSlugs) : null;
  const products = (norm.products || []).filter((p) => !allowed || allowed.size === 0 || allowed.has(p.db_slug));
  const groups = new Map();
  for (const p of products) {
    const key = p.canonical_key || ("RAW:" + cleanText(p.upc).toUpperCase());
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(p);
  }
  const kept = [];
  let duplicates = 0;
  for (const group of groups.values()) {
    const best = group.slice().sort((a, b) => {
      const qa = _localQty(a) > 0 ? 1 : 0, qb = _localQty(b) > 0 ? 1 : 0;
      if (qa !== qb) return qb - qa;
      const pa = (a.price !== null && a.price !== undefined) ? 1 : 0;
      const pb = (b.price !== null && b.price !== undefined) ? 1 : 0;
      if (pa !== pb) return pb - pa;
      return (cleanText(b.title || b.description) ? 1 : 0) - (cleanText(a.title || a.description) ? 1 : 0);
    })[0];
    kept.push(best);
    duplicates += group.length - 1;
  }
  const rows = kept.map((p) => ({
    code: cleanText(p.upc),
    quantity: Math.max(0, Math.round(_localQty(p))),
    break_pack: "",
    description: cleanText(p.title || p.description),
    brand: cleanText(p.brand),
    location: cleanText(p.source_db || p.db_slug),
    department: "",
    category: cleanText(p.category),
  })).filter((r) => r.code).sort((a, b) => a.code.localeCompare(b.code));
  return {
    month: m, filename: `IN${m}.TXT`, rows,
    text: writeTableText(COUNT_COLUMNS, rows, { preamble: [] }),
    summary: {
      rows: rows.length, units: rows.reduce((s, r) => s + r.quantity, 0),
      duplicates_merged: duplicates, databases: (norm.databases || []).length,
    },
  };
}
