// Inventory data-quality reports + non-destructive enrichment previews.
// Mirrors barcode-inventory/data_quality.py rules (Node tests share the cases).
import { json, apiError, readJson, getSyncRev, canAccessAisle } from "./util.js";
import { lookupProduct } from "./lookup.js";
import { mapProduct, loadCategories } from "./inventory.js";

export const ENRICH_FIELDS = [
  "vendor", "cost", "category", "srp", "title", "brand", "size", "description",
];
export const MISSING_FIELDS = ["vendor", "cost", "category"];
export const PRICE_FIELDS = new Set(["cost", "srp"]);
export const FIELD_LABELS = {
  vendor: "Vendor", cost: "Cost", category: "Category", srp: "SRP",
  title: "Title", brand: "Brand", size: "Size", description: "Description",
};
export const MAX_EXTERNAL_LOOKUPS = 50;

export function isEmptyValue(value, field = "") {
  if (value === null || value === undefined) return true;
  if (typeof value === "string") return value.trim() === "";
  return false;
}

export function gs1Check(code) {
  const raw = code === null || code === undefined ? "" : String(code).trim();
  if (!raw) return { valid: false, reason: "empty code", format: "", gtin14: "", expected: null };
  if (!/^\d+$/.test(raw)) {
    return { valid: false, reason: "non-numeric code (PLU or text)", format: "", gtin14: "", expected: null };
  }
  if (raw.length < 8 || raw.length > 14) {
    return { valid: false, reason: "length must be 8-14 digits", format: "", gtin14: "", expected: null };
  }
  let sum = 0;
  for (let i = 0, pos = 0; i < raw.length - 1; i += 1, pos += 1) {
    const digit = Number(raw[raw.length - 2 - i]);
    sum += digit * (pos % 2 === 0 ? 3 : 1);
  }
  const expected = (10 - (sum % 10)) % 10;
  const actual = Number(raw[raw.length - 1]);
  const format = { 8: "EAN-8", 12: "UPC-A", 13: "EAN-13", 14: "GTIN-14" }[raw.length] || `GTIN-${raw.length}`;
  const gtin14 = raw.slice(-14).padStart(14, "0");
  if (actual !== expected) {
    return { valid: false, reason: `check digit mismatch (expected ${expected})`, format, gtin14, expected };
  }
  return { valid: true, reason: "", format, gtin14, expected };
}

export function gtinValid(code) {
  return gs1Check(code).valid;
}

function rowDbSlug(row) {
  return String((row && (row.db_slug ?? row._db_slug)) || "").trim();
}

function rowDbLabel(row, labels = {}) {
  const explicit = row && (row.db_label ?? row._db_label);
  if (explicit) return String(explicit);
  const slug = rowDbSlug(row);
  return labels[slug] ? String(labels[slug]) : slug;
}

export function compactRow(row, labels = {}) {
  const src = row || {};
  const out = {
    db_slug: rowDbSlug(src),
    db_label: rowDbLabel(src, labels),
    upc: String(src.upc || "").trim(),
    title: src.title === null || src.title === undefined ? "" : String(src.title),
    brand: src.brand === null || src.brand === undefined ? "" : String(src.brand),
    vendor: src.vendor === null || src.vendor === undefined ? "" : String(src.vendor),
    category: src.category === null || src.category === undefined ? "" : String(src.category),
    size: src.size === null || src.size === undefined ? "" : String(src.size),
    lookup_status: src.lookup_status === null || src.lookup_status === undefined ? "" : String(src.lookup_status),
    updated_at: src.updated_at === null || src.updated_at === undefined ? "" : String(src.updated_at),
    quantity_on_hand: Number(src.quantity_on_hand || 0),
    shelf_stock: Number(src.shelf_stock || 0),
    back_stock: Number(src.back_stock || 0),
    rev: Number(src.rev || 0),
    srp: null,
    cost: null,
  };
  for (const k of ["srp", "cost"]) {
    const v = src[k];
    if (v === null || v === undefined || (typeof v === "string" && v.trim() === "")) out[k] = null;
    else {
      const n = Number(v);
      out[k] = Number.isFinite(n) ? n : null;
    }
  }
  return out;
}

export function rowKey(row) {
  return `${rowDbSlug(row)}::${String((row && row.upc) || "").trim()}`;
}

export function analyzeProducts(rows, labels = {}) {
  const list = Array.isArray(rows) ? rows : [];
  const byUpc = new Map();
  const missing = Object.fromEntries(MISSING_FIELDS.map((f) => [f, []]));
  const invalid = [];
  const dbs = new Set();
  for (const raw of list) {
    const slug = rowDbSlug(raw);
    if (slug) dbs.add(slug);
    const upc = String(raw.upc || "").trim();
    if (!byUpc.has(upc)) byUpc.set(upc, []);
    byUpc.get(upc).push(raw);
    const compact = compactRow(raw, labels);
    for (const field of MISSING_FIELDS) {
      if (isEmptyValue(raw[field], field)) missing[field].push(compact);
    }
    const check = gs1Check(upc);
    if (!check.valid) invalid.push({ ...compact, gs1: check });
  }
  const duplicates = [];
  for (const [upc, group] of byUpc.entries()) {
    const slugs = new Set(group.map(rowDbSlug).filter(Boolean));
    if (slugs.size < 2) continue;
    const groupRows = group.map((r) => compactRow(r, labels))
      .sort((a, b) => (a.db_label.toLowerCase().localeCompare(b.db_label.toLowerCase())) || a.db_slug.localeCompare(b.db_slug));
    const scoreKeeper = (r) => {
      const slug = String(r.db_slug || "").trim().toLowerCase();
      const nondefault = slug === "default" ? 0 : 1;
      const stock = Number(r.quantity_on_hand || 0) || 0;
      let filled = ["title", "brand", "vendor", "category", "size"]
        .reduce((n, f) => n + (String(r[f] || "").trim() ? 1 : 0), 0);
      if (r.srp !== null && r.srp !== undefined) filled += 1;
      if (r.cost !== null && r.cost !== undefined) filled += 1;
      return [nondefault, stock > 0 ? 1 : 0, filled, stock];
    };
    let keeperRow = groupRows[0] || null;
    let keeperScore = keeperRow ? scoreKeeper(keeperRow) : null;
    for (const r of groupRows.slice(1)) {
      const sc = scoreKeeper(r);
      let better = false;
      for (let i = 0; i < sc.length; i += 1) {
        if (sc[i] !== keeperScore[i]) { better = sc[i] > keeperScore[i]; break; }
      }
      if (better) { keeperRow = r; keeperScore = sc; }
    }
    duplicates.push({
      upc, rows: groupRows, databases: groupRows.map((r) => r.db_label),
      keeper_slug: keeperRow ? keeperRow.db_slug : "",
    });
  }
  duplicates.sort((a, b) => (b.rows.length - a.rows.length) || a.upc.localeCompare(b.upc));
  for (const field of MISSING_FIELDS) {
    missing[field].sort((a, b) => (a.db_label.toLowerCase().localeCompare(b.db_label.toLowerCase())) || a.upc.localeCompare(b.upc));
  }
  invalid.sort((a, b) => (a.db_label.toLowerCase().localeCompare(b.db_label.toLowerCase())) || a.upc.localeCompare(b.upc));
  const databases = [...dbs].sort().map((slug) => ({ slug, label: labels[slug] || slug }));
  return {
    summary: {
      products: list.length,
      databases: dbs.size,
      duplicate_groups: duplicates.length,
      duplicate_rows: duplicates.reduce((n, g) => n + g.rows.length, 0),
      missing: Object.fromEntries(MISSING_FIELDS.map((f) => [f, missing[f].length])),
      invalid_gtins: invalid.length,
    },
    duplicates,
    missing,
    invalid_gtins: invalid,
    databases,
  };
}

function sourceValueOk(field, value, allowedCategories) {
  if (isEmptyValue(value, field)) return false;
  if (field === "category" && Array.isArray(allowedCategories) && allowedCategories.length) {
    const allowed = new Set(allowedCategories.map((c) => String(c).trim().toLowerCase()).filter(Boolean));
    if (allowed.size && !allowed.has(String(value).trim().toLowerCase())) return false;
  }
  if (PRICE_FIELDS.has(field)) {
    const n = Number(value);
    return Number.isFinite(n) && n >= 0;
  }
  return true;
}

export function buildCrossAislePreview(rows, {
  targetKeys = null, fields = null, sourceSlug = null, labels = {}, allowedCategories = null,
} = {}) {
  const list = Array.isArray(rows) ? rows : [];
  const selected = (fields && fields.length ? fields : ENRICH_FIELDS).filter((f) => ENRICH_FIELDS.includes(f));
  const byUpc = new Map();
  for (const r of list) {
    const upc = String(r.upc || "").trim();
    if (!byUpc.has(upc)) byUpc.set(upc, []);
    byUpc.get(upc).push(r);
  }
  const keys = targetKeys instanceof Set ? targetKeys : (Array.isArray(targetKeys) ? new Set(targetKeys) : null);
  const targets = list.filter((r) => !keys || keys.has(rowKey(r)));
  targets.sort((a, b) => (rowDbLabel(a, labels).toLowerCase().localeCompare(rowDbLabel(b, labels).toLowerCase()))
    || rowDbSlug(a).localeCompare(rowDbSlug(b)) || String(a.upc || "").localeCompare(String(b.upc || "")));
  const proposals = [];
  for (const target of targets) {
    const slug = rowDbSlug(target);
    const upc = String(target.upc || "").trim();
    const sources = (byUpc.get(upc) || []).filter((s) => rowDbSlug(s) !== slug
      && (sourceSlug === null || sourceSlug === undefined || rowDbSlug(s) === sourceSlug));
    if (!sources.length) continue;
    sources.sort((a, b) => (rowDbLabel(a, labels).toLowerCase().localeCompare(rowDbLabel(b, labels).toLowerCase()))
      || rowDbSlug(a).localeCompare(rowDbSlug(b)));
    const proposed = {};
    const changes = [];
    const fieldSources = {};
    for (const field of selected) {
      if (!isEmptyValue(target[field], field)) continue;
      for (const src of sources) {
        const val = src[field];
        if (!sourceValueOk(field, val, allowedCategories)) continue;
        const out = PRICE_FIELDS.has(field) ? Number(val) : String(val).trim();
        proposed[field] = out;
        changes.push({ field, label: FIELD_LABELS[field] || field, after: out });
        fieldSources[field] = rowDbLabel(src, labels);
        break;
      }
    }
    if (!Object.keys(proposed).length) continue;
    const c = compactRow(target, labels);
    proposals.push({
      db_slug: slug, db_label: c.db_label, upc, title: c.title, brand: c.brand, rev: c.rev,
      fields: proposed, changes, field_sources: fieldSources,
      source: [...new Set(Object.values(fieldSources))].sort().join(", "),
      source_kind: "cross-aisle",
    });
  }
  return proposals;
}

export function buildExternalPreview(rows, lookups, {
  targetKeys = null, fields = null, labels = {}, allowedCategories = null,
} = {}) {
  const selected = (fields && fields.length ? fields : ENRICH_FIELDS).filter((f) => ENRICH_FIELDS.includes(f));
  const keys = targetKeys instanceof Set ? targetKeys : (Array.isArray(targetKeys) ? new Set(targetKeys) : null);
  const targets = (Array.isArray(rows) ? rows : []).filter((r) => !keys || keys.has(rowKey(r)));
  targets.sort((a, b) => (rowDbLabel(a, labels).toLowerCase().localeCompare(rowDbLabel(b, labels).toLowerCase()))
    || rowDbSlug(a).localeCompare(rowDbSlug(b)) || String(a.upc || "").localeCompare(String(b.upc || "")));
  const proposals = [];
  for (const target of targets) {
    const slug = rowDbSlug(target);
    const upc = String(target.upc || "").trim();
    const result = (lookups && lookups[upc]) || null;
    if (!result || !result.found) continue;
    const info = result.info || {};
    const proposed = {};
    const changes = [];
    for (const field of selected) {
      if (!isEmptyValue(target[field], field)) continue;
      const val = info[field];
      if (!sourceValueOk(field, val, allowedCategories)) continue;
      const out = PRICE_FIELDS.has(field) ? Number(val) : String(val).trim();
      proposed[field] = out;
      changes.push({ field, label: FIELD_LABELS[field] || field, after: out });
    }
    if (!Object.keys(proposed).length) continue;
    const c = compactRow(target, labels);
    proposals.push({
      db_slug: slug, db_label: c.db_label, upc, title: c.title, brand: c.brand, rev: c.rev,
      fields: proposed, changes,
      field_sources: Object.fromEntries(Object.keys(proposed).map((f) => [f, result.source || "online lookup"])),
      source: result.source || "online lookup",
      source_kind: "external",
    });
  }
  return proposals;
}

export function recheckProposal(targetRow, proposedFields, allowedCategories = null) {
  const out = {};
  for (const [field, val] of Object.entries(proposedFields || {})) {
    if (!ENRICH_FIELDS.includes(field)) continue;
    if (!isEmptyValue(targetRow[field], field)) continue;
    if (!sourceValueOk(field, val, allowedCategories)) continue;
    out[field] = PRICE_FIELDS.has(field) ? Number(val) : String(val).trim();
  }
  return out;
}

export function enrichTargets(rows, { targetKeys = null, fields = null } = {}) {
  const selected = (fields && fields.length ? fields : ENRICH_FIELDS).filter((f) => ENRICH_FIELDS.includes(f));
  const keys = targetKeys instanceof Set ? targetKeys : (Array.isArray(targetKeys) ? new Set(targetKeys) : null);
  return (Array.isArray(rows) ? rows : []).filter((r) => (!keys || keys.has(rowKey(r)))
    && selected.some((f) => isEmptyValue(r[f], f)));
}

async function loadAllRows(env) {
  const res = await env.DB.prepare(
    `SELECT p.*, d.label AS db_label FROM inventory_products p
       JOIN inventory_databases d ON d.slug = p.db_slug AND d.deleted = 0
     WHERE p.deleted = 0
     ORDER BY p.last_scanned_at DESC, d.sort_order ASC, d.label COLLATE NOCASE ASC, p.upc ASC`
  ).all();
  const dbs = await env.DB.prepare(
    "SELECT slug, label FROM inventory_databases WHERE deleted = 0 ORDER BY sort_order, label COLLATE NOCASE"
  ).all();
  const labels = {};
  for (const d of dbs.results || []) labels[d.slug] = d.label;
  return ((res.results || []).map(mapProduct)).map((p) => ({ ...p, db_label: p.db_label || labels[p.db_slug] || p.db_slug }));
}

export async function handleDataQuality(env, auth = null) {
  let rows = await loadAllRows(env);
  if (auth) rows = rows.filter((r) => canAccessAisle(auth, r.db_slug, "read"));
  const labels = {};
  for (const r of rows) labels[r.db_slug] = r.db_label;
  const report = analyzeProducts(rows, labels);
  report.rev = await getSyncRev(env);
  report.generated_at = new Date().toISOString();
  return json(report);
}

export async function handleEnrichPreview(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const source = String(body.source || "").trim();
  if (source !== "cross-aisle" && source !== "external") {
    return apiError("bad_input", "source must be cross-aisle or external.", 400);
  }
  const requestedFields = Array.isArray(body.fields) && body.fields.length
    ? body.fields.map((f) => String(f).trim()).filter((f) => ENRICH_FIELDS.includes(f))
    : [...ENRICH_FIELDS];
  if (!requestedFields.length) return apiError("bad_input", "Choose at least one supported field.", 400);
  let rows = await loadAllRows(env);
  if (auth) rows = rows.filter((r) => canAccessAisle(auth, r.db_slug, "read"));
  const labels = {};
  const dbsRes = await env.DB.prepare(
    "SELECT slug, label FROM inventory_databases WHERE deleted = 0 ORDER BY sort_order, label COLLATE NOCASE"
  ).all();
  let allDbs = (dbsRes.results || []).map((d) => ({ slug: d.slug, label: d.label || d.slug }));
  if (auth) allDbs = allDbs.filter((d) => canAccessAisle(auth, d.slug, "read"));
  for (const d of allDbs) labels[d.slug] = d.label;
  for (const r of rows) {
    if (!labels[r.db_slug]) {
      labels[r.db_slug] = r.db_label;
      allDbs.push({ slug: r.db_slug, label: r.db_label });
    }
  }
  const scope = Array.isArray(body.db_slugs) && body.db_slugs.length
    ? new Set(body.db_slugs.map((s) => String(s).trim()))
    : null;
  const unknown = scope ? [...scope].filter((s) => !allDbs.some((d) => d.slug === s)) : [];
  if (unknown.length) return apiError("bad_input", `Unknown or inaccessible database(s): ${unknown.join(", ")}`, 400);
  const scopedRows = scope ? rows.filter((r) => scope.has(r.db_slug)) : rows;
  let targetKeys = null;
  if (Array.isArray(body.targets) && body.targets.length) {
    targetKeys = new Set();
    for (const t of body.targets) {
      if (!t || !t.db_slug || !t.upc) continue;
      const slug = String(t.db_slug).trim();
      if (scope && !scope.has(slug)) continue;
      targetKeys.add(`${slug}::${String(t.upc).trim()}`);
    }
  } else if (Array.isArray(body.upcs) && body.upcs.length) {
    const wanted = new Set(body.upcs.map((u) => String(u).trim()));
    targetKeys = new Set(scopedRows.filter((r) => wanted.has(String(r.upc).trim())).map(rowKey));
  }
  if (targetKeys && !targetKeys.size) return json({ source, proposals: [], truncated: false, looked_up: 0, total_candidates: 0, errors: [] });
  const cats = await loadCategories(env);
  if (source === "cross-aisle") {
    const sourceSlug = body.source_slug ? String(body.source_slug).trim() : null;
    const crossTargets = targetKeys || (scope ? new Set(scopedRows.map(rowKey)) : null);
    const proposals = buildCrossAislePreview(rows, {
      targetKeys: crossTargets, fields: requestedFields, sourceSlug, labels, allowedCategories: cats,
    });
    return json({ source, proposals, truncated: false, looked_up: 0,
      total_candidates: proposals.length, errors: [] });
  }
  const candidates = enrichTargets(scopedRows, { targetKeys, fields: requestedFields });
  const upcs = [...new Set(candidates.map((r) => String(r.upc || "").trim()).filter(Boolean))];
  const limited = upcs.slice(0, MAX_EXTERNAL_LOOKUPS);
  const lookups = {};
  const errors = [];
  for (const upc of limited) {
    try {
      const res = await lookupProduct(upc, cats);
      lookups[upc] = res;
      if (res.had_error && !res.found) errors.push({ upc, error: "lookup request failed" });
    } catch (err) {
      errors.push({ upc, error: String(err && err.message ? err.message : err) });
    }
  }
  const proposals = buildExternalPreview(scopedRows, lookups, {
    targetKeys, fields: requestedFields, labels, allowedCategories: cats,
  });
  return json({
    source, proposals, truncated: upcs.length > MAX_EXTERNAL_LOOKUPS,
    looked_up: limited.length, total_candidates: upcs.length, errors,
  });
}
