// Shared mapping registry helpers (pure): category mapping, aisle/location map,
// PLU alias registry and field provenance. Mirrors copos-bridge MappingConfig
// registry keys; used by web bridge and server APIs.
import { cleanText, parseNumber, canonicalCode } from "./format.js";

export const REGISTRY_DEFAULTS = {
  default_department: "1",
  default_vendor: "UNFI",
  default_margin: 33,
  default_food: "Y",
  default_ebt: "Y",
  default_discountable: "Y",
  default_taxable: "N",
  default_shelf_tags: "Y",
  default_expiry_days: "",
  default_units: "EA",
  target_label: "copos-import",
  random_weight_categories: ["Produce", "Bulk", "Meat & Seafood", "Deli", "Bakery"],
};

const clean = (v, max = 200) => cleanText(v).slice(0, max);
const numOr = (v, fallback) => {
  const n = parseNumber(v);
  return n === null || n === undefined || Number.isNaN(Number(n)) ? fallback : Number(n);
};
const yn = (v, fallback = "N") => {
  const s = clean(v, 1).toUpperCase();
  return s === "Y" || s === "N" ? s : fallback;
};

export function normalizeCategoryEntry(raw = {}) {
  const e = raw && typeof raw === "object" ? raw : {};
  return {
    code: clean(e.code, 8).toUpperCase(),
    description: clean(e.description, 30),
    department: clean(e.department ?? "1", 4) || "1",
    food: yn(e.food, "Y"),
    random_weight: yn(e.random_weight, "N"),
    margin: numOr(e.margin, 33),
    active: e.active === false || Number(e.active) === 0 ? 0 : 1,
  };
}

export function normalizeLocationEntry(raw = {}) {
  const e = raw && typeof raw === "object" ? raw : {};
  return {
    db_slug: clean(e.db_slug || e.slug || e.source_slug, 120).toLowerCase(),
    db_label: clean(e.db_label || e.label, 120),
    copos_department: clean(e.copos_department ?? e.department ?? "1", 4) || "1",
    copos_location: clean(e.copos_location ?? e.location ?? "", 20),
    note: clean(e.note, 300),
    active: e.active === false || Number(e.active) === 0 ? 0 : 1,
  };
}

export function normalizeAliasEntry(raw = {}) {
  const e = raw && typeof raw === "object" ? raw : {};
  const canonical = clean(e.canonical_key || e.upc || e.canonical, 80);
  const alias = clean(e.alias_code || e.alias || e.code, 80);
  return {
    id: Number(e.id || 0) || 0,
    canonical_key: canonical || (canonicalCode(alias) ? canonicalCode(alias) : ""),
    alias_code: alias,
    alias_kind: ["plu", "alt_code", "upc", "gtin", "vendor"].includes(clean(e.alias_kind || e.kind, 20))
      ? clean(e.alias_kind || e.kind, 20) : "plu",
    label: clean(e.label || e.title, 160),
    note: clean(e.note, 300),
    active: e.active === false || Number(e.active) === 0 ? 0 : 1,
  };
}

export function normalizeProvenanceEntry(raw = {}) {
  const e = raw && typeof raw === "object" ? raw : {};
  return {
    id: Number(e.id || 0) || 0,
    entity_type: clean(e.entity_type || "product", 40) || "product",
    entity_key: clean(e.entity_key || e.upc || e.key, 120),
    field_name: clean(e.field_name || e.field, 80),
    value: clean(e.value, 200),
    source_system: clean(e.source_system || e.source, 80),
    source_ref: clean(e.source_ref || e.ref, 200),
    confidence: Math.max(0, Math.min(1, numOr(e.confidence, 1))),
    seen_at: clean(e.seen_at || e.updated_at, 40),
    updated_at: clean(e.updated_at, 40),
    updated_by: clean(e.updated_by, 80),
  };
}

export function normalizeRegistry(input = {}) {
  const raw = input && typeof input === "object" ? input : {};
  const defaults = { ...REGISTRY_DEFAULTS };
  if (raw.defaults && typeof raw.defaults === "object") {
    for (const [k, v] of Object.entries(raw.defaults)) {
      if (k === "random_weight_categories") {
        if (Array.isArray(v)) defaults[k] = v.map((x) => clean(x, 80)).filter(Boolean);
        else if (typeof v === "string") {
          try { const p = JSON.parse(v); if (Array.isArray(p)) defaults[k] = p.map((x) => clean(x, 80)).filter(Boolean); } catch (_) {}
        }
      } else if (k === "default_margin") defaults[k] = numOr(v, 33);
      else if (k in defaults) defaults[k] = clean(v, 120);
    }
  }
  if (raw.mapping && typeof raw.mapping === "object") {
    for (const [k, v] of Object.entries(raw.mapping)) {
      if (k === "categories" || k === "brand_codes" || k === "category_departments" || k === "locations") continue;
      if (k in defaults) defaults[k] = k === "default_margin" ? numOr(v, 33) : v;
    }
  }
  const categories = {};
  const catInput = raw.categories && typeof raw.categories === "object" ? raw.categories : {};
  for (const [name, entry] of Object.entries(catInput)) {
    const nm = clean(name, 160);
    if (!nm) continue;
    categories[nm] = normalizeCategoryEntry({ ...entry, name: nm });
  }
  const locations = {};
  const locInput = raw.locations && typeof raw.locations === "object"
    ? raw.locations : (Array.isArray(raw.locations) ? Object.fromEntries(raw.locations.map((l) => [l.db_slug || l.slug, l])) : {});
  for (const [slug, entry] of Object.entries(locInput)) {
    const e = normalizeLocationEntry({ ...entry, db_slug: entry.db_slug || slug });
    if (e.db_slug) locations[e.db_slug] = e;
  }
  const aliasInput = Array.isArray(raw.plu_aliases) ? raw.plu_aliases
    : (raw.plu_aliases && typeof raw.plu_aliases === "object" ? Object.values(raw.plu_aliases) : []);
  const plu_aliases = aliasInput.map(normalizeAliasEntry).filter((a) => a.canonical_key && a.alias_code);
  const provInput = Array.isArray(raw.field_provenance) ? raw.field_provenance
    : (raw.field_provenance && typeof raw.field_provenance === "object" ? Object.values(raw.field_provenance) : []);
  const field_provenance = provInput.map(normalizeProvenanceEntry)
    .filter((p) => p.entity_key && p.field_name && p.source_system);
  return { version: 1, defaults, categories, locations, plu_aliases, field_provenance };
}

/** Convert a shared registry into the mapping input shape consumed by format.js export/import. */
export function registryToMapping(registryInput = {}) {
  const reg = normalizeRegistry(registryInput);
  const categories = {};
  for (const [name, e] of Object.entries(reg.categories)) {
    if (e.active) categories[name] = { ...e };
  }
  return { ...reg.defaults, categories, locations: reg.locations, plu_aliases: reg.plu_aliases };
}

/** Mapping overlay of browser-local legacy overrides (used only for migration/fallback). */
export function legacyBrowserMapping(registryInput = {}, browserMapping = {}) {
  const reg=normalizeRegistry(registryInput);
  const out = {};
  const browserCats = browserMapping && browserMapping.categories && typeof browserMapping.categories === "object" ? browserMapping.categories : {};
  for (const [name, e] of Object.entries(browserCats)) {
    if (!e || typeof e !== "object") continue;
    const nm = clean(name,160);
    const cur = reg.categories[nm];
    if (!cur || !cur.active) out[nm] = normalizeCategoryEntry({ ...e, name: nm });
  }
  return out;
}

/** All known code candidates for a raw UPC/PLU including registry aliases (both directions). */
export function aliasCandidates(rawCode, registryInput = {}) {
  const reg = registryInput && registryInput.plu_aliases !== undefined && registryInput.categories !== undefined
    ? registryInput : normalizeRegistry(registryInput);
  const raw = clean(rawCode).replace(/^'/, "");
  if (!raw) return [];
  const key = canonicalCode(raw);
  const out = [];
  const add = (v) => { const c = clean(v); if (c && !out.includes(c)) out.push(c); };
  add(raw);
  add(key);
  for (const a of reg.plu_aliases || []) {
    if (!a.active) continue;
    const aKey = canonicalCode(a.canonical_key);
    const bKey = canonicalCode(a.alias_code);
    const hit = raw === a.alias_code || raw === a.canonical_key || key === aKey || key === bKey;
    if (!hit) continue;
    add(a.alias_code);
    add(a.canonical_key);
    if (aKey) add(aKey);
    if (bKey) add(bKey);
    add(a.alias_code.replace(/^\./, ""));
    add(a.canonical_key.replace(/^PLU:/, ""));
  }
  return out;
}

export function registrySummary(registryInput = {}) {
  const reg = normalizeRegistry(registryInput);
  const cats = Object.values(reg.categories);
  return {
    categories: cats.filter((c) => c.active).length,
    categories_total: cats.length,
    locations: Object.values(reg.locations).filter((l) => l.active).length,
    aliases: reg.plu_aliases.filter((a) => a.active).length,
    provenance: reg.field_provenance.length,
    settings: Object.keys(reg.defaults || {}).length,
  };
}
