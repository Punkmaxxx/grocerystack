// CoPOS item parsing, field-selection and import-plan builder (shared).
import {
  ITEM_COLUMNS, ITEM_KEYS, parseTableText, cleanText, cleanDescription,
  parseNumber, yn, canonicalCode, displayUpc, splitPackSuffix, parseDateIso,
  excelDateToIso, cleanSize, categoryCodeFor, categoryDescription, normalizeCatalog,
  pluCrossCheckCanonicalKeys, isZeroPaddedPlu,
} from "./format.js";
import { aliasCandidates } from "./registry.js";

export const BOOL_ITEM_FIELDS = [
  "food_item", "random_weight", "ebt_eligible", "discountable", "taxable", "shelf_tags", "active",
];

export const FIELD_SPECS = {
  title: {
    label: "Title (Description)", gui_label: "Title",
    headings: ["Description", "Item Description"],
    aliases: ["title", "description", "name", "product name"], columns: ["title"],
  },
  brand: {
    label: "Brand (Brand Code)", gui_label: "Brand",
    headings: ["Brand Code", "Brand", "Brand Name"],
    aliases: ["brand", "brand code", "brand name"], columns: ["brand"],
  },
  vendor: {
    label: "Vendor (Vendor Code)", gui_label: "Vendor",
    headings: ["Vendor Code", "Vendor", "Vendor Name"],
    aliases: ["vendor", "vendor code", "vendor name", "supplier"], columns: ["vendor"],
  },
  category: {
    label: "Category (Item Category Code)", gui_label: "Category",
    headings: ["Item Category Code", "Category", "CoPOS Category", "Vendor's Category"],
    aliases: ["category", "item category code", "item category", "copos category", "vendor category", "vendor's category"],
    columns: ["category"],
  },
  size: {
    label: "Size (Pack Size)", gui_label: "Size",
    headings: ["Pack Size", "Size", "Pack"], aliases: ["size", "pack size", "pack"], columns: ["size"],
  },
  price: {
    label: "Price (SRP)", gui_label: "Price",
    headings: ["Unit SRP", "SRP", "MSRP", "Retail Price", "Unit Price", "Price"],
    aliases: ["price", "prices", "srp", "unit srp", "msrp", "retail", "retail price", "unit price"],
    columns: ["srp"],
  },
  cost: {
    label: "Cost (Unit Cost)", gui_label: "Cost",
    headings: ["Unit Cost", "Cost"], aliases: ["cost", "costs", "unit cost", "item cost"],
    columns: ["cost"],
  },
  qty_on_hand: {
    label: "Quantity on hand (QOH)", gui_label: "Qty",
    headings: ["Inventory QOH", "QOH", "Quantity on Hand", "Quantity"],
    aliases: ["qty", "qty_on_hand", "quantity", "quantity_on_hand", "on hand", "qoh", "inventory qoh", "quantity on hand"],
    columns: ["quantity_on_hand"],
  },
};
export const ALL_IMPORT_FIELDS = Object.keys(FIELD_SPECS);

function normFieldToken(value) {
  return cleanText(value).toLowerCase();
}

export function resolveFieldSelection(values) {
  if (values === null || values === undefined) return null;
  let raw = values;
  if (typeof raw === "string") raw = [raw];
  if (!Array.isArray(raw)) raw = [raw];
  const items = [];
  for (const v of raw) {
    if (v === null || v === undefined) continue;
    for (const part of String(v).split(",")) {
      if (part.trim()) items.push(part.trim());
    }
  }
  if (!items.length) throw new Error("No import fields selected — choose at least one field (or 'all').");
  if (items.some((x) => ["all", "all fields", "*"].includes(normFieldToken(x)))) return null;
  const lookup = new Map();
  for (const [key, spec] of Object.entries(FIELD_SPECS)) {
    for (const tok of [key, spec.label, spec.gui_label || "", ...(spec.headings || []), ...(spec.aliases || [])]) {
      const n = normFieldToken(tok);
      if (n && !lookup.has(n)) lookup.set(n, key);
    }
  }
  const selected = new Set();
  const unknown = [];
  for (const token of items) {
    const key = lookup.get(normFieldToken(token));
    if (key) selected.add(key); else unknown.push(token);
  }
  if (unknown.length) {
    const valid = ALL_IMPORT_FIELDS.map((k) => `${k} = ${FIELD_SPECS[k].headings.join(", ")}`).join("; ");
    throw new Error(`Unknown import field(s): ${unknown.join(", ")}. Valid fields/headings: ${valid}`);
  }
  return [...selected].sort();
}

export function dbSlugFilter(dbSlugs) {
  if (dbSlugs === null || dbSlugs === undefined) return null;
  const arr = Array.isArray(dbSlugs) ? dbSlugs : [dbSlugs];
  const set = new Set(arr.map((x) => cleanText(x)).filter(Boolean));
  return set.size ? set : null;
}

export function filterCatalogByDbs(catalogNorm, dbSlugs) {
  const allow = dbSlugFilter(dbSlugs);
  if (!allow) return catalogNorm;
  const products = (catalogNorm.products || []).filter((p) =>
    allow.has(cleanText(p.db_slug || p.source_slug)));
  return {
    ...catalogNorm,
    products,
    databases: (catalogNorm.databases || []).filter((d) => allow.has(cleanText(d.slug))),
    categories: catalogNorm.categories,
  };
}

export function fieldSelectionLabel(selection) {
  if (selection === null || selection === undefined) return "all fields";
  return selection.map((k) => FIELD_SPECS[k]?.label || k).join(", ");
}

const NUMERIC_RAW_FIELDS = [
  "unit_cost", "margin", "unit_srp", "case_cost", "case_retail", "qty_case",
  "single_item_price", "member_price", "bottle_deposit", "tare_weight", "expiry_days",
  "qty_received", "sale_price", "sale_cost", "member_sale_price", "qty_on_hand",
  "reorder_level", "ideal_level", "sales_6mo",
];
const DATE_RAW_FIELDS = ["sale_starts", "sale_ends", "member_sale_starts", "member_sale_ends", "date_added", "date_last_sold"];
const APOSTROPHE_FIELDS = new Set(["code", "vendor_sku", "alt_code", "location"]);

function cleanRawField(key, value) {
  let s = cleanText(value);
  if (APOSTROPHE_FIELDS.has(key) && s.startsWith("'")) s = s.slice(1).trim();
  return s;
}

/** Parse an ITEMS###.TXT template into cleaned, typed rows keyed by ITEM_KEYS. */
export function parseItemTemplateRows(text) {
  const rawRows = parseTableText(text, ITEM_COLUMNS);
  const out = [];
  for (const raw of rawRows) {
    const row = {};
    for (const key of ITEM_KEYS) {
      let val = raw[key] ?? "";
      if (APOSTROPHE_FIELDS.has(key)) val = cleanRawField(key, val);
      else val = cleanText(val);
      if (!val) { row[key] = key === "description" ? "" : ""; continue; }
      if (DATE_RAW_FIELDS.includes(key)) row[key] = excelDateToIso(val);
      else if (NUMERIC_RAW_FIELDS.includes(key)) row[key] = parseNumber(val);
      else if (key === "item_int") {
        const n = parseNumber(val);
        row[key] = n !== null ? Math.trunc(n) : cleanText(val);
      } else row[key] = val;
    }
    if (!row.code) continue;
    out.push(row);
  }
  return out;
}

/** CoPOS item row normalized for bridge import matching/planning. */
export function normalizeCoposItem(raw) {
  const code = cleanRawField("code", raw.code ?? raw.item_code ?? "");
  if (!code) return null;
  const [, packSuffix] = splitPackSuffix(code);
  const canonical = canonicalCode(code) || ("RAW:" + code.toUpperCase());
  const alt = cleanRawField("alt_code", raw.alt_code ?? "");
  const item = {
    item_code: code,
    canonical_key: canonical,
    pack_hint: packSuffix,
    alt_code: alt,
    alt_canonical_key: alt ? canonicalCode(alt) : "",
    description: cleanDescription(raw.description ?? ""),
    department: cleanText(raw.department),
    category_code: cleanText(raw.category_code),
    brand_code: cleanText(raw.brand_code),
    vendor_code: cleanText(raw.vendor_code),
    vendor_sku: cleanRawField("vendor_sku", raw.vendor_sku ?? ""),
    unit_cost: parseNumber(raw.unit_cost),
    margin: parseNumber(raw.margin),
    unit_srp: parseNumber(raw.unit_srp),
    case_cost: parseNumber(raw.case_cost),
    case_retail: parseNumber(raw.case_retail),
    qty_case: parseNumber(raw.qty_case),
    break_pack: cleanText(raw.break_pack),
    single_item_price: parseNumber(raw.single_item_price),
    member_price: parseNumber(raw.member_price),
    pack_size: cleanText(raw.pack_size),
    item_units: cleanText(raw.item_units),
    receipt_desc: cleanText(raw.receipt_desc),
    location: cleanRawField("location", raw.location ?? ""),
    qty_on_hand: parseNumber(raw.qty_on_hand),
    reorder_level: parseNumber(raw.reorder_level),
    ideal_level: parseNumber(raw.ideal_level),
    out_of_stock: cleanText(raw.out_of_stock),
    date_added: parseDateIso(raw.date_added ?? ""),
    date_last_sold: parseDateIso(raw.date_last_sold ?? ""),
    sales_6mo: parseNumber(raw.sales_6mo),
    sale_price: parseNumber(raw.sale_price),
    sale_cost: parseNumber(raw.sale_cost),
    sale_starts: parseDateIso(raw.sale_starts ?? ""),
    sale_ends: parseDateIso(raw.sale_ends ?? ""),
    member_sale_price: parseNumber(raw.member_sale_price),
    item_internal: cleanText(raw.item_int ?? raw.item_internal ?? ""),
    expiry_days: parseNumber(raw.expiry_days),
    tare_weight: parseNumber(raw.tare_weight),
  };
  for (const f of BOOL_ITEM_FIELDS) {
    const def = f === "food_item" || f === "active" ? "Y" : "N";
    const rawVal = raw[f];
    item[f] = rawVal === undefined || rawVal === null ? def : yn(rawVal, def);
  }
  return item;
}

export function parseCoposItemsText(text) {
  const out = [];
  for (const raw of parseTableText(text, ITEM_COLUMNS)) {
    const normalized = normalizeCoposItem(raw);
    if (normalized) out.push(normalized);
  }
  return out;
}

export function parseCoposItemsFromRows(rows) {
  return (rows || []).map(normalizeCoposItem).filter(Boolean);
}

function comparablePrice(v) {
  const n = parseNumber(v);
  return n === null ? null : Math.round(n * 100) / 100;
}

function reverseCategoryMap(mapping) {
  const out = new Map();
  const cats = mapping?.categories || {};
  for (const [local, entry] of Object.entries(cats)) {
    const code = cleanText(entry.code).toUpperCase();
    if (code) out.set(code, local);
  }
  return out;
}

function coposCategoryLocal(code, revCats, categoriesByCode = {}) {
  const c = cleanText(code).toUpperCase();
  if (!c) return ["", false];
  if (revCats.has(c)) return [revCats.get(c), true];
  const cat = categoriesByCode[c] || categoriesByCode[cleanText(code)];
  if (cat && cat.description) return [categoryDescription(cat.description), false];
  return ["", false];
}

function planMatched(it, local, revCats, selectedFields, matchMethod, categoriesByCode) {
  const selected = new Set(selectedFields === null ? ALL_IMPORT_FIELDS : selectedFields);
  const [catLocalValue, catMapped] = coposCategoryLocal(it.category_code, revCats, categoriesByCode);
  const coposBrand = cleanText(it.brand_code);
  const coposPrice = comparablePrice(it.unit_srp);
  const localPrice = comparablePrice(local.price);
  const coposVendor = cleanText(it.vendor_code);
  const localVendor = cleanText(local.vendor);
  const coposCost = comparablePrice(it.unit_cost);
  const localCost = comparablePrice(local.cost);
  const localTitle = cleanText(local.title);
  const coposTitle = cleanText(it.description);
  const coposSize = cleanSize(it.pack_size);
  const localBrand = cleanText(local.brand);
  const localCategory = cleanText(local.category);
  const localSize = cleanSize(local.size);
  const candidates = {};
  if (selected.has("title")) candidates.title = [localTitle, coposTitle];
  if (selected.has("vendor")) candidates.vendor = [localVendor, coposVendor];
  if (selected.has("category")) candidates.category = [localCategory, catLocalValue];
  if (selected.has("size")) candidates.size = [localSize, coposSize];
  if (selected.has("price")) candidates.price = [localPrice, coposPrice];
  if (selected.has("cost")) candidates.cost = [localCost, coposCost];
  const fill = {};
  const conflicts = [];
  if (selected.has("brand") && !localBrand && coposBrand) fill.brand = coposBrand;
  for (const [field, [ours, theirs]] of Object.entries(candidates)) {
    const numeric = field === "price" || field === "cost";
    const theirsNorm = numeric ? comparablePrice(theirs) : cleanText(theirs);
    const oursNorm = numeric ? comparablePrice(ours) : ours;
    if ([null, "", 0, 0.0].includes(theirsNorm)) continue;
    if ([null, "", 0, 0.0].includes(oursNorm)) fill[field] = theirsNorm;
    else if (oursNorm !== theirsNorm) conflicts.push({ field, ours: oursNorm, copos: theirsNorm });
  }
  const localInfo = {
    upc: local.upc, db: local.source_db || local.db || "", db_slug: local.db_slug || local.source_slug || "",
    slug: local.source_slug || local.db_slug || "", title: localTitle, brand: localBrand,
    vendor: localVendor, category: localCategory, size: localSize,
    price: localPrice, cost: localCost, qty: local.qty || 0,
    rev: local.rev || 0,
  };
  return {
    canonical_key: it.canonical_key, item_code: it.item_code, match_method: matchMethod,
    local: localInfo, fill, conflicts, copos_category_mapped: catMapped,
    copos: {
      item_code: it.item_code, canonical_key: it.canonical_key, description: it.description,
      category_code: it.category_code, brand_code: it.brand_code,
      vendor_code: it.vendor_code, pack_size: it.pack_size,
      unit_srp: it.unit_srp, unit_cost: it.unit_cost, qty_on_hand: it.qty_on_hand,
      active: it.active, item_internal: it.item_internal, alt_code: it.alt_code,
    },
  };
}

function planNew(it, revCats, mapping, selectedFields, categoriesByCode) {
  const selected = new Set(selectedFields === null ? ALL_IMPORT_FIELDS : selectedFields);
  const [catLocalValue, catMapped] = coposCategoryLocal(it.category_code, revCats, categoriesByCode);
  const title = cleanText(it.description);
  const price = comparablePrice(it.unit_srp);
  const qty = it.qty_on_hand || 0;
  const upc = displayUpc(it.item_code);
  const product = { upc };
  if (selected.has("title")) product.title = title;
  if (selected.has("brand")) product.brand = cleanText(it.brand_code);
  if (selected.has("vendor")) product.vendor = cleanText(it.vendor_code);
  if (selected.has("category")) product.category = catLocalValue;
  if (selected.has("size")) product.size = cleanSize(it.pack_size);
  if (selected.has("price")) product.srp = price;
  if (selected.has("cost")) product.cost = comparablePrice(it.unit_cost);
  if (selected.has("qty_on_hand")) product.quantity_on_hand = qty > 0 ? Math.trunc(qty) : 0;
  product.lookup_status = selected.has("title") && title ? "found" : "not_found";
  product.lookup_sources = "copos";
  return {
    canonical_key: it.canonical_key, item_code: it.item_code, match_method: "",
    local: null, fill: product, conflicts: [], copos_category_mapped: catMapped,
    copos: {
      item_code: it.item_code, canonical_key: it.canonical_key, description: it.description,
      category_code: it.category_code, brand_code: it.brand_code,
      vendor_code: it.vendor_code, pack_size: it.pack_size,
      unit_srp: it.unit_srp, unit_cost: it.unit_cost, qty_on_hand: it.qty_on_hand,
      active: it.active, item_internal: it.item_internal, alt_code: it.alt_code,
    },
  };
}

export function buildImportPlan(coposInputItems, catalog, options = {}) {
  const selectedFields = resolveFieldSelection(options.fields);
  const mapping = options.mapping || {};
  const targetLabel = options.target_label || mapping.target_label || "copos-import";
  const multiTarget = Boolean(options.multi_target);
  const newTargetSlugs = multiTarget
    ? [...new Set((options.new_target_slugs || options.db_slugs || []).map((x) => cleanText(x)).filter(Boolean))]
    : [cleanText(options.target_slug || "")].filter(Boolean);
  let catalogNorm = filterCatalogByDbs(normalizeCatalog(catalog), options.db_slugs);
  if (options.target_only && !multiTarget) {
    // Single-target item import: match/write only the chosen target database.
    const tSlug = cleanText(options.target_slug || "");
    const tLabel = cleanText(targetLabel);
    const products = (catalogNorm.products || []).filter((p) => {
      const slug = cleanText(p.db_slug || p.source_slug);
      if (tSlug) return slug === tSlug;
      return cleanText(p.source_db) === tLabel;
    });
    catalogNorm = { ...catalogNorm, products };
  }
  const revCats = reverseCategoryMap(mapping);
  const categoriesByCode = options.categories_by_code || {};
  const localByKey = new Map();
  const localByAltForm = new Map();
  const localByPluSuffix = new Map();
  for (const raw of catalogNorm.products) {
    const key = raw.canonical_key || canonicalCode(raw.upc);
    if (!key) continue;
    if (!localByKey.has(key)) localByKey.set(key, []);
    localByKey.get(key).push(raw);
    const exact = raw.upc.toUpperCase();
    if (!localByAltForm.has(exact)) localByAltForm.set(exact, []);
    localByAltForm.get(exact).push(raw);
    // PLU cross-check fallback: padded UPCs (5+ leading zeros) whose last
    // 3-6 digits may be a CoPOS PLU code.  Incomplete local rows only, so
    // already-identified products cannot be matched to a short suffix.
    if (pluCrossCheckCanonicalKeys(raw.upc).length) {
      const titleText = cleanText(raw.title || raw.description || "");
      const statusText = cleanText(raw.lookup_status || "").toLowerCase();
      if (!titleText || statusText === "not_found") {
        for (const suffixKey of pluCrossCheckCanonicalKeys(raw.upc)) {
          if (!localByPluSuffix.has(suffixKey)) localByPluSuffix.set(suffixKey, []);
          localByPluSuffix.get(suffixKey).push(raw);
        }
      }
    }
  }
  const items = (coposInputItems || []).map((it) => (it.canonical_key ? it : normalizeCoposItem(it))).filter(Boolean);
  const grouped = new Map();
  const order = [];
  for (const it of items) {
    const key = it.canonical_key || ("RAW:" + it.item_code.toUpperCase());
    const copy = { ...it, canonical_key: key };
    if (!grouped.has(key)) { grouped.set(key, []); order.push(key); }
    grouped.get(key).push(copy);
  }
  const entries = [];
  for (const key of order) {
    const group = grouped.get(key);
    const rank = (it) => [it.active === "Y" ? 1 : 0, it.description ? 1 : 0, it.unit_srp !== null && it.unit_srp !== undefined ? 1 : 0, Number(it.item_internal || 0)];
    let best = group[group.length - 1];
    let bestRank = rank(best);
    for (let i = group.length - 2; i >= 0; i -= 1) {
      const r = rank(group[i]);
      let better = false;
      for (let j = 0; j < r.length; j += 1) {
        if (r[j] !== bestRank[j]) { better = r[j] > bestRank[j]; break; }
      }
      if (better) { best = group[i]; bestRank = r; }
    }
    const duplicates = group.filter((it) => it !== best);
    best = { ...best };
    let matches = localByKey.get(key) || [];
    let matchMethod = "gtin";
    if (!matches.length && best.alt_canonical_key) {
      matches = localByKey.get(best.alt_canonical_key) || [];
      matchMethod = "alt_code";
    }
    if (!matches.length) {
      matches = localByAltForm.get(best.item_code.trim().toUpperCase()) || [];
      matchMethod = "code";
    }
    if (!matches.length) {
      const pluKeys = [];
      if (key.startsWith("PLU:")) pluKeys.push(key);
      const altKey = best.alt_canonical_key || "";
      if (altKey.startsWith("PLU:") && !pluKeys.includes(altKey)) pluKeys.push(altKey);
      const crossMatches = [];
      for (const pluKey of pluKeys) {
        for (const row of localByPluSuffix.get(pluKey) || []) {
          if (!crossMatches.includes(row)) crossMatches.push(row);
        }
      }
      if (crossMatches.length && new Set(crossMatches.map((r) => r.upc)).size <= 1) {
        matches = crossMatches;
        matchMethod = "plu_suffix";
      }
    }
    if (matches.length) {
      matches = [...matches].sort((a, b) => {
        const sa = [a.qty > 0 ? 1 : 0, a.title ? 1 : 0, (a.source_db === targetLabel) ? 1 : 0];
        const sb = [b.qty > 0 ? 1 : 0, b.title ? 1 : 0, (b.source_db === targetLabel) ? 1 : 0];
        for (let i = 0; i < sa.length; i += 1) if (sa[i] !== sb[i]) return sb[i] - sa[i];
        return 0;
      });
      // Multi-target "Write selected databases" produces one matched entry per
      // database containing the UPC (same CoPOS row, each local target updated).
      const matchTargets = multiTarget ? matches : [matches[0]];
      for (const match of matchTargets) {
        const entry = planMatched(best, match, revCats, selectedFields, matchMethod, categoriesByCode);
        entry.status = "matched";
        entry.write_mode = multiTarget ? "selected" : "single";
        entry.target_slugs = multiTarget ? [cleanText(match.db_slug || match.source_slug)] : newTargetSlugs;
        entry.other_local_matches = matches.filter((m) => m !== match).map((m) => ({
          upc: m.upc, db: m.source_db || m.db_slug, title: m.title || "",
        }));
        entry.duplicates_copos = duplicates.map((d) => ({
          item_code: d.item_code, description: d.description || "", active: d.active || "",
          qty_on_hand: d.qty_on_hand || 0, alt_code: d.alt_code || "",
        }));
        entry.copos = best;
        entries.push(entry);
      }
    } else {
      const entry = planNew(best, revCats, mapping, selectedFields, categoriesByCode);
      entry.status = "new";
      entry.other_local_matches = [];
      entry.write_mode = multiTarget ? "selected" : "single";
      entry.target_slugs = newTargetSlugs;
      entry.duplicates_copos = duplicates.map((d) => ({
        item_code: d.item_code, description: d.description || "", active: d.active || "",
        qty_on_hand: d.qty_on_hand || 0, alt_code: d.alt_code || "",
      }));
      entry.copos = best;
      entries.push(entry);
    }
  }
  const counts = { matched: 0, new: 0, conflicts: 0, duplicate_copos: 0, skipped: 0 };
  for (const e of entries) {
    counts[e.status] = (counts[e.status] || 0) + 1;
    counts.conflicts += (e.conflicts || []).length;
    counts.duplicate_copos += (e.duplicates_copos || []).length;
  }
  return {
    entries, counts, local_rows: catalogNorm.products.length,
    local_categories: catalogNorm.categories, selected_fields: selectedFields,
    target_label: targetLabel, multi_target: multiTarget, new_target_slugs: newTargetSlugs,
  };
}

export function compareCounts(countRows, catalog, dbScope = null, registry = null) {
  const dbSlugs = Array.isArray(dbScope) ? dbScope : (dbScope && dbScope.db_slugs) || null;
  const norm = filterCatalogByDbs(normalizeCatalog(catalog), dbSlugs);
  const byKey = new Map();
  const byPluSuffix = new Map();
  const aliasKeys = new Set();
  for (const p of norm.products) {
    const key = p.canonical_key || canonicalCode(p.upc);
    if (!key) continue;
    if (!byKey.has(key)) byKey.set(key, []);
    byKey.get(key).push(p);
    if (registry) {
      for (const alias of aliasCandidates(p.upc, registry)) {
        const akey = canonicalCode(alias);
        if (!akey || akey === key) continue;
        aliasKeys.add(akey);
        if (!byKey.has(akey)) byKey.set(akey, []);
        if (!byKey.get(akey).some((x) => x === p)) byKey.get(akey).push(p);
      }
    }
    if (isZeroPaddedPlu(p.upc)) {
      const titleText = cleanText(p.title || p.description || "");
      const statusText = cleanText(p.lookup_status || "").toLowerCase();
      if (!titleText || statusText === "not_found") {
        for (const suffixKey of pluCrossCheckCanonicalKeys(p.upc)) {
          if (!byPluSuffix.has(suffixKey)) byPluSuffix.set(suffixKey, []);
          byPluSuffix.get(suffixKey).push(p);
        }
      }
    }
  }
  const entries = [];
  const counts = { matched: 0, not_found: 0, total: 0 };
  for (const row of countRows || []) {
    const code = cleanText(row.code).replace(/^'/, "");
    if (!code) continue;
    counts.total += 1;
    const key = canonicalCode(code);
    let candidates = (byKey.get(key) || []).slice();
    let matchMethod = aliasKeys.has(key) ? "alias" : "code";
    if (!candidates.length && /^PLU:/.test(key)) {
      const cross = (byPluSuffix.get(key) || []).slice();
      if (cross.length && new Set(cross.map((p) => p.upc)).size <= 1) {
        candidates = cross;
        matchMethod = "plu_suffix";
      }
    }
    const local = candidates.length
      ? candidates
        .map((p, idx) => ({ p, idx, score: [Number(p.qty || 0) > 0 ? 1 : 0, p.title ? 1 : 0, Number(p.qty || 0)] }))
        .sort((a, b) => {
          for (let i = 0; i < a.score.length; i += 1) {
            if (a.score[i] !== b.score[i]) return b.score[i] - a.score[i];
          }
          return a.idx - b.idx;
        })[0].p
      : norm.products.find((p) => p.upc === code);
    if (local) {
      counts.matched += 1;
      const current = Number(local.quantity_on_hand ?? local.qty ?? 0);
      entries.push({
        code, canonical_key: key, matched: true, upc: local.upc, db_slug: local.db_slug,
        source_db: local.source_db || local.db_slug, title: local.title || local.description || "",
        current_qty: current, counted_qty: Number(row.quantity ?? 0),
        delta: Math.round((Number(row.quantity ?? 0) - current) * 100) / 100,
        match_method: matchMethod,
      });
    } else {
      counts.not_found += 1;
      entries.push({ code, canonical_key: key, matched: false, counted_qty: Number(row.quantity ?? 0), match_method: "" });
    }
  }
  return { entries, counts };
}

export function tlogSummary(txns, catalog) {
  const norm = normalizeCatalog(catalog);
  const keys = new Set(norm.products.map((p) => canonicalCode(p.upc)));
  const top = new Map();
  let gross = 0, tax = 0, net = 0, cogs = 0, profit = 0, itemsCount = 0, lines = 0;
  const unmatched = new Set();
  let salesCount = 0, returnCount = 0;
  for (const t of txns || []) {
    const h = t.header || t;
    const sign = t.txn_type === "R" ? -1 : 1;
    if (sign > 0) salesCount += 1; else returnCount += 1;
    gross += sign * Number(h.gross_sale || h.gross_return || 0);
    tax += sign * Number(h.sales_tax_total || h.sales_tax || 0);
    net += sign * Number(h.net_sale || h.net_return || 0);
    cogs += sign * Number(h.cogs || 0);
    profit += sign * Number(h.gross_profit || 0);
    itemsCount += Number(h.items_in_sale ?? h.returned_items ?? 0) || 0;
    for (const l of t.lines || []) {
      lines += 1;
      const code = cleanText(l.item_code).replace(/^'/, "");
      if (code && !keys.has(canonicalCode(code))) unmatched.add(code);
      const key = code || "(unknown)";
      const cur = top.get(key) || { code, quantity: 0, extension: 0 };
      const lineQty = Number(l.qty_sold ?? l.qty_returned ?? l.qty ?? 0) || 0;
      cur.quantity += sign * Math.abs(lineQty);
      cur.extension += sign * (Number(l.extension || 0) || 0);
      top.set(key, cur);
    }
  }
  return {
    transactions: (txns || []).length, sales_count: salesCount, return_count: returnCount,
    gross_sale: Math.round(gross * 100) / 100,
    sales_tax: Math.round(tax * 100) / 100,
    net_sale: Math.round(net * 100) / 100,
    cogs: Math.round(cogs * 100) / 100,
    gross_profit: Math.round(profit * 100) / 100,
    items_count: itemsCount, lines,
    top_items: [...top.values()].sort((a, b) => b.extension - a.extension).slice(0, 20),
    unmatched: [...unmatched].sort(),
  };
}

export function categoryAliasFor(name) {
  return categoryCodeFor(name);
}

// ---------------------------------------------------------------------------
// Per-UPC CoPOS lookup + targeted populate (inventory "Populate from CoPOS…")
// Reuses FIELD_SPECS, normalized CoPOS items, category reverse mapping and the
// same fill/overwrite rules as the bulk bridge importer.
// ---------------------------------------------------------------------------
export const LOOKUP_FIELD_DEFS = [
  { key: "title", spec: "title", label: "Title" },
  { key: "brand", spec: "brand", label: "Brand" },
  { key: "vendor", spec: "vendor", label: "Vendor" },
  { key: "category", spec: "category", label: "Category" },
  { key: "size", spec: "size", label: "Size" },
  { key: "srp", spec: "price", label: "SRP" },
  { key: "cost", spec: "cost", label: "Cost" },
  { key: "qty_on_hand", spec: "qty_on_hand", label: "Qty", optional_default_off: true },
];
const LOOKUP_FIELD_TO_COLUMN = {
  title: "title", brand: "brand", vendor: "vendor", category: "category",
  size: "size", srp: "srp", cost: "cost", qty_on_hand: "quantity_on_hand",
};

export function lookupFieldSpecs() {
  return LOOKUP_FIELD_DEFS.map((def) => {
    const spec = FIELD_SPECS[def.spec];
    return {
      key: def.key, label: def.label, spec_key: def.spec,
      optional_default_off: Boolean(def.optional_default_off),
      source_label: spec ? spec.label : def.label,
      gui_label: spec ? (spec.gui_label || def.label) : def.label,
      headings: spec ? [...(spec.headings || [])] : [],
      aliases: spec ? [...(spec.aliases || [])] : [],
    };
  });
}

export function coposLookupCandidate(it, local = null, options = {}) {
  const mapping = options.mapping || {};
  const revCats = reverseCategoryMap(mapping);
  const categoriesByCode = options.categories_by_code || {};
  const validCategories = Array.isArray(options.categories) ? options.categories.filter(Boolean) : [];
  const [rawCat, catMapped] = coposCategoryLocal(it.category_code, revCats, categoriesByCode);
  let category = cleanText(rawCat);
  let categoryUnmapped = false;
  if (category && validCategories.length) {
    const match = validCategories.find((c) => cleanText(c).toLowerCase() === category.toLowerCase());
    if (match) category = match;
    else { category = ""; categoryUnmapped = true; }
  }
  const qtyRaw = it.qty_on_hand;
  const coposQty = qtyRaw === null || qtyRaw === undefined || qtyRaw === ""
    ? null : Math.max(0, Math.trunc(Number(qtyRaw) || 0));
  const coposVals = {
    title: cleanText(it.description),
    brand: cleanText(it.brand_code),
    vendor: cleanText(it.vendor_code),
    category,
    size: cleanSize(it.pack_size || ""),
    srp: comparablePrice(it.unit_srp),
    cost: comparablePrice(it.unit_cost),
    qty_on_hand: coposQty,
  };
  const localQty = local ? Math.max(0, Math.trunc(Number(local.quantity_on_hand ?? local.qty ?? 0) || 0)) : null;
  const localVals = {
    title: cleanText(local && local.title),
    brand: cleanText(local && local.brand),
    vendor: cleanText(local && local.vendor),
    category: cleanText(local && local.category),
    size: cleanSize((local && local.size) || ""),
    srp: comparablePrice(local && (local.srp ?? local.price)),
    cost: comparablePrice(local && local.cost),
    qty_on_hand: localQty,
  };
  const fields = {};
  for (const def of LOOKUP_FIELD_DEFS) {
    const key = def.key;
    const cv = coposVals[key];
    const lv = localVals[key];
    let hasCopos;
    let hasCurrent;
    let differs;
    if (key === "qty_on_hand") {
      hasCopos = cv !== null;
      hasCurrent = local !== null && localQty > 0;
      differs = hasCopos && (local === null || cv !== localQty);
    } else if (key === "srp" || key === "cost") {
      hasCopos = cv !== null && cv !== 0;
      hasCurrent = lv !== null && lv !== 0;
      differs = hasCopos && (!hasCurrent || Math.abs(Number(cv) - Number(lv)) > 0.0005);
    } else {
      hasCopos = Boolean(cv);
      hasCurrent = Boolean(lv);
      differs = hasCopos && (!hasCurrent || cv.toLowerCase() !== lv.toLowerCase());
    }
    fields[key] = {
      key, label: def.label, current: lv, copos: cv,
      has_copos: hasCopos, has_current: hasCurrent, differs,
      optional_default_off: Boolean(def.optional_default_off),
    };
  }
  return {
    candidates: fields,
    copos_category_mapped: catMapped,
    category_unmapped: categoryUnmapped,
    copos_category_code: cleanText(it.category_code),
    copos: {
      item_code: it.item_code || it.code || "",
      alt_code: cleanText(it.alt_code || ""),
      description: cleanText(it.description),
      category_code: cleanText(it.category_code),
      brand_code: cleanText(it.brand_code),
      vendor_code: cleanText(it.vendor_code),
      pack_size: cleanText(it.pack_size),
      unit_srp: comparablePrice(it.unit_srp),
      unit_cost: comparablePrice(it.unit_cost),
      qty_on_hand: coposQty,
    },
  };
}

/**
 * Turn per-field decisions ({field: {checked, mode: "keep"|"fill"|"overwrite"}})
 * into PATCH fields + base_fields for the existing inventory update endpoint.
 * Qty writes keep the existing back-stock split and set shelf + back totals.
 */
export function coposApplyPlan(item, decisions = {}) {
  const local = item && item.local;
  if (!local) return { ok: false, error: "UPC is not in the target inventory database." };
  const candidates = item.candidates || {};
  const fields = {};
  const baseFields = {};
  const skipped = [];
  const normText = (v) => cleanText(v ?? "").toLowerCase();
  for (const def of LOOKUP_FIELD_DEFS) {
    const key = def.key;
    const decision = decisions[key] || {};
    if (!decision.checked) continue;
    const mode = decision.mode || "keep";
    if (mode !== "fill" && mode !== "overwrite") continue;
    const cand = candidates[key];
    if (!cand || !cand.has_copos) { skipped.push(key); continue; }
    if (mode === "fill" && cand.has_current) { skipped.push(key); continue; }
    if (key === "qty_on_hand") {
      const newQty = Math.max(0, Math.trunc(Number(cand.copos) || 0));
      const oldQty = Math.max(0, Math.trunc(Number(local.quantity_on_hand ?? 0) || 0));
      if (newQty === oldQty) { skipped.push(key); continue; }
      const oldBack = Math.max(0, Math.trunc(Number(local.back_stock ?? 0) || 0));
      const newBack = Math.min(oldBack, newQty);
      const newShelf = Math.max(0, newQty - newBack);
      fields.quantity_on_hand = newQty;
      fields.shelf_stock = newShelf;
      fields.back_stock = newBack;
      baseFields.quantity_on_hand = oldQty;
      baseFields.shelf_stock = Math.max(0, Math.trunc(Number(local.shelf_stock ?? 0) || 0));
      baseFields.back_stock = oldBack;
      continue;
    }
    const col = LOOKUP_FIELD_TO_COLUMN[key];
    let value = cand.copos;
    if (key === "srp" || key === "cost") {
      value = value === null || value === undefined || value === "" ? null : Number(value);
    } else {
      value = value === null || value === undefined ? "" : String(value);
    }
    const currentValue = local[col];
    if (key === "srp" || key === "cost") {
      const a = currentValue === null || currentValue === undefined || currentValue === "" ? null : Number(currentValue);
      const b = value === null ? null : Number(value);
      if ((a === null && b === null) || (a !== null && b !== null && Math.abs(a - b) <= 0.0005)) {
        skipped.push(key); continue;
      }
    } else if (normText(currentValue) === normText(value)) {
      skipped.push(key); continue;
    }
    fields[col] = value;
    baseFields[col] = currentValue === undefined ? null : currentValue;
  }
  if (!Object.keys(fields).length) {
    return { ok: false, error: "No checked fields would change.", skipped };
  }
  return { ok: true, fields, base_fields: baseFields, skipped };
}
