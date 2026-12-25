// Shared CoPOS DB amendment parsing/planning for web bridge (browser + Worker).
import {
  cleanText, cleanDescription, parseNumber, parseDateIso, excelDateToIso, yn, canonicalCode,
  pluCrossCheckCandidates,
} from "./format.js";

export const AMEND_GROUPS = {
  product: [
    "description", "department", "category_code", "brand_code", "vendor_code",
    "vendor_sku", "pack_size", "item_units", "food_item", "random_weight",
    "ebt_eligible", "discountable", "taxable", "shelf_tags", "receipt_desc",
    "location", "active", "alt_code",
  ],
  pricing: [
    "unit_cost", "margin", "unit_srp", "case_cost", "case_retail", "qty_case",
    "single_item_price", "member_price", "sale_price", "sale_cost",
    "sale_starts", "sale_ends", "sale_with_member_disc", "sale_members_only",
    "member_sale_price", "member_sale_with_disc",
  ],
  movement: ["sales_6mo", "date_last_sold", "date_added"],
  stock: ["qty_on_hand", "reorder_level", "ideal_level"],
};
export const ALL_AMEND_FIELDS = Object.values(AMEND_GROUPS).flat();
export const AMEND_FIELD_GROUP = Object.fromEntries(
  Object.entries(AMEND_GROUPS).flatMap(([g, fields]) => fields.map((f) => [f, g])),
);
const NUMERIC_FIELDS = new Set([
  "unit_cost", "margin", "unit_srp", "case_cost", "case_retail", "qty_case",
  "single_item_price", "member_price", "sale_price", "sale_cost",
  "member_sale_price", "qty_on_hand", "reorder_level", "ideal_level", "sales_6mo",
]);
const DATE_FIELDS = new Set(["sale_starts", "sale_ends", "date_added", "date_last_sold"]);
const BOOL_FIELDS = new Set([
  "food_item", "random_weight", "ebt_eligible", "discountable", "taxable",
  "shelf_tags", "active", "sale_with_member_disc", "sale_members_only",
  "member_sale_with_disc",
]);
const APOSTROPHE_FIELDS = new Set(["code", "alt_code", "vendor_sku", "location"]);
export const AMEND_SALE_FIELDS = ["sale_price", "sale_cost", "sale_starts", "sale_ends"];
export const SUPPORTED_AMEND_KINDS = ["items", "pricing", "movement", "sale_file"];
export const AMEND_KIND_LABELS = {
  items: "Items / XLSX snapshot",
  pricing: "IPTMP price file",
  movement: "Movement report",
  sale_file: "Sale file",
};
export const AMEND_GROUPS_INFO = [
  { key: "product", label: "Product details" },
  { key: "pricing", label: "Pricing & sale prices" },
  { key: "movement", label: "Movement figures" },
  { key: "stock", label: "Stock quantities (QOH/reorder)" },
];

function cleanCode(raw) {
  const s = cleanText(raw);
  return s.startsWith("'") ? s.slice(1).trim() : s;
}

function convertItemField(field, raw) {
  if (raw === null || raw === undefined) return undefined;
  if (NUMERIC_FIELDS.has(field)) {
    const n = parseNumber(raw);
    return n === null ? undefined : n;
  }
  if (DATE_FIELDS.has(field)) {
    const d = excelDateToIso(raw);
    return d || undefined;
  }
  if (BOOL_FIELDS.has(field)) {
    const s = cleanText(raw);
    if (!s) return undefined;
    if (field === "taxable" && /^Y\d+$/i.test(s)) return s.toUpperCase();
    const v = yn(s, "");
    return v || undefined;
  }
  if (field === "description") {
    const d = cleanDescription(raw);
    return d || undefined;
  }
  let s = cleanText(raw);
  if (APOSTROPHE_FIELDS.has(field) && s.startsWith("'")) s = s.slice(1).trim();
  return s || undefined;
}

export function itemAmendFieldsFromRaw(raw) {
  const out = {};
  for (const field of ALL_AMEND_FIELDS) {
    if (!Object.prototype.hasOwnProperty.call(raw || {}, field)) continue;
    const v = convertItemField(field, raw[field]);
    if (v !== undefined) out[field] = v;
  }
  return out;
}

/** Convert parsed export rows into [{code, fields}] source rows. */
export function amendSourceRows(kind, rows) {
  const out = [];
  for (const r of rows || []) {
    if (!r || typeof r !== "object") continue;
    let code = "";
    let fields = {};
    if (kind === "items") {
      code = cleanCode(r.code ?? r.item_code ?? r.upc ?? "");
      fields = itemAmendFieldsFromRaw(r);
    } else if (kind === "pricing") {
      code = cleanCode(r.code ?? "");
      for (const f of ["unit_cost", "unit_srp", "qty_case", "case_cost", "case_retail"]) {
        const n = parseNumber(r[f]);
        if (n !== null) fields[f] = n;
      }
    } else if (kind === "movement") {
      code = cleanCode(r.code ?? "");
      const sold = parseNumber(r.sold_6mo ?? r.sales_6mo);
      if (sold !== null) fields.sales_6mo = sold;
      const dl = parseDateIso(r.date_last_sold ?? "");
      if (dl) fields.date_last_sold = dl;
      const da = parseDateIso(r.date_added ?? "");
      if (da) fields.date_added = da;
    } else if (kind === "sale_file") {
      code = cleanCode(r.code ?? "");
      for (const [src, dst] of [["sale_price", "sale_price"], ["sale_cost", "sale_cost"]]) {
        const n = parseNumber(r[src]);
        if (n !== null) fields[dst] = n;
      }
      const st = parseDateIso(r.starts_on ?? r.sale_starts ?? "");
      if (st) fields.sale_starts = st;
      const en = parseDateIso(r.ends_on ?? r.sale_ends ?? "");
      if (en) fields.sale_ends = en;
    } else {
      throw new Error(`Unsupported CoPOS amend file kind: ${kind}`);
    }
    if (!code || !Object.keys(fields).length) continue;
    out.push({ code, fields });
  }
  return out;
}

/** Sanitize client-provided source rows for server planning/apply. */
export function sanitizeAmendRows(kind, rows) {
  if (!SUPPORTED_AMEND_KINDS.includes(kind)) throw new Error(`Unsupported CoPOS amend file kind: ${kind}`);
  const out = [];
  for (const r of rows || []) {
    if (!r || typeof r !== "object") continue;
    const code = cleanCode(r.code ?? "");
    if (!code) continue;
    const src = r.fields && typeof r.fields === "object" && !Array.isArray(r.fields) ? r.fields : {};
    const fields = {};
    for (const field of ALL_AMEND_FIELDS) {
      if (!Object.prototype.hasOwnProperty.call(src, field)) continue;
      const v = convertItemField(field, src[field]);
      if (v !== undefined) fields[field] = v;
    }
    if (!Object.keys(fields).length) continue;
    out.push({ code, fields });
  }
  return out;
}

export function selectedAmendFields(kind, groups = null) {
  if (!SUPPORTED_AMEND_KINDS.includes(kind)) throw new Error(`Unsupported CoPOS amend file kind: ${kind}`);
  if (kind === "items") {
    const chosen = groups === null || groups === undefined ? Object.keys(AMEND_GROUPS) : (Array.isArray(groups) ? groups : [groups]);
    const use = [];
    for (const g of Object.keys(AMEND_GROUPS)) if (chosen.includes(g)) use.push(...AMEND_GROUPS[g]);
    if (!use.length) throw new Error("Select at least one amend field group (product, pricing, movement, stock).");
    return use;
  }
  if (kind === "pricing") return [...AMEND_GROUPS.pricing];
  if (kind === "movement") return [...AMEND_GROUPS.movement];
  if (kind === "sale_file") return [...AMEND_SALE_FIELDS];
  return [];
}

function codeCandidates(raw) {
  const code = cleanCode(raw);
  if (!code) return [];
  const out = [];
  const add = (c) => {
    const s = cleanText(c);
    if (s && !out.includes(s)) out.push(s);
  };
  add(code);
  if (/^\d+$/.test(code)) {
    const stripped = code.replace(/^0+/, "");
    if (code.length <= 14) add(code.padStart(14, "0"));
    for (const n of [8, 12, 13, 14]) if (code.length >= n) add(code.slice(-n));
    if (code.length === 12) add("0" + code);
    if (code.length === 13 && code.startsWith("0")) add(code.slice(1));
    if (stripped && stripped.length >= 1 && stripped.length <= 7) add("." + stripped);
  }
  for (const extra of pluCrossCheckCandidates(code)) add(extra);
  return out;
}
export { codeCandidates as amendCodeCandidates };

function sameValue(field, oldVal, newVal) {
  if (oldVal === null || oldVal === undefined || oldVal === "") {
    return newVal === null || newVal === undefined || newVal === "";
  }
  if (NUMERIC_FIELDS.has(field)) {
    const a = Number(oldVal), b = Number(newVal);
    return Number.isFinite(a) && Number.isFinite(b) && Math.abs(a - b) < 1e-9;
  }
  return String(oldVal).trim() === String(newVal).trim();
}

export function buildAmendEntries(kind, sourceRows, targetRows, options = {}) {
  const groups = options.groups ?? null;
  const allowNew = Boolean(options.allow_new);
  const selected = selectedAmendFields(kind, groups);
  const selectedSet = new Set(selected);
  const exact = new Map();
  const canonical = new Map();
  const altExact = new Map();
  const altCanonical = new Map();
  for (const row of targetRows || []) {
    const code = cleanText(row?.code);
    if (!code) continue;
    if (!exact.has(code)) exact.set(code, row);
    if (!exact.has(code.toLowerCase())) exact.set(code.toLowerCase(), row);
    const ck = canonicalCode(code);
    if (ck && !canonical.has(ck)) canonical.set(ck, row);
    const alt = cleanCode(row?.alt_code ?? "");
    if (alt) {
      if (!altExact.has(alt)) altExact.set(alt, row);
      if (!altExact.has(alt.toLowerCase())) altExact.set(alt.toLowerCase(), row);
      const ack = canonicalCode(alt);
      if (ack && !altCanonical.has(ack)) altCanonical.set(ack, row);
    }
  }
  const findTarget = (rawCode) => {
    const candidates = codeCandidates(rawCode);
    for (const c of candidates) {
      if (exact.has(c)) return exact.get(c);
      if (exact.has(c.toLowerCase())) return exact.get(c.toLowerCase());
      if (altExact.has(c)) return altExact.get(c);
      if (altExact.has(c.toLowerCase())) return altExact.get(c.toLowerCase());
    }
    for (const c of candidates) {
      const ck = canonicalCode(c);
      if (ck && canonical.has(ck)) return canonical.get(ck);
      if (ck && altCanonical.has(ck)) return altCanonical.get(ck);
    }
    const ck = canonicalCode(rawCode);
    if (ck && canonical.has(ck)) return canonical.get(ck);
    if (ck && altCanonical.has(ck)) return altCanonical.get(ck);
    return null;
  };
  const entries = [];
  const counts = { source_rows: (sourceRows || []).length, update: 0, unchanged: 0, new: 0, unknown: 0, errors: 0, changed_fields: 0 };
  for (const src of sourceRows || []) {
    const code = src.code;
    const fieldsIn = src.fields || {};
    const fields = Object.fromEntries(Object.entries(fieldsIn).filter(([k, v]) =>
      selectedSet.has(k) && v !== null && v !== undefined && v !== ""));
    if (!Object.keys(fields).length) {
      counts.errors += 1;
      entries.push({
        status: "unchanged", source_code: code, target_code: "", description: "",
        changes: [], fields: {}, warning: "No values for the selected field group(s).",
      });
      continue;
    }
    const target = findTarget(code);
    if (target) {
      const tcode = String(target.code ?? "");
      const changes = [];
      const updates = {};
      for (const field of selected) {
        if (!(field in fields)) continue;
        const newVal = fields[field];
        const oldVal = target[field];
        if (sameValue(field, oldVal, newVal)) continue;
        changes.push({ field, old: oldVal ?? null, new: newVal });
        updates[field] = newVal;
      }
      if (changes.length) {
        counts.update += 1;
        counts.changed_fields += changes.length;
        entries.push({
          status: "update", source_code: code, target_code: tcode,
          description: String(target.description || ""),
          base_rev: target.rev ?? null, changes, fields: updates,
        });
      } else {
        counts.unchanged += 1;
        entries.push({
          status: "unchanged", source_code: code, target_code: tcode,
          description: String(target.description || ""), changes: [], fields: {},
        });
      }
    } else if (kind === "items" && fields.description) {
      counts.new += 1;
      entries.push({
        status: "new", source_code: code, target_code: code,
        description: String(fields.description || ""), base_rev: null,
        changes: selected.filter((f) => f in fields).map((f) => ({ field: f, old: null, new: fields[f] })),
        fields,
        warning: allowNew ? "" : "New item — skipped unless Allow creating new items is checked.",
      });
    } else {
      counts.unknown += 1;
      entries.push({
        status: "unknown", source_code: code, target_code: "",
        description: String(fields.description || ""), changes: [], fields: {},
        warning: kind === "items" ? "New item requires a description to create." : `${AMEND_KIND_LABELS[kind]} cannot create new CoPOS items.`,
      });
    }
  }
  return { entries, counts };
}

export function copyRowsMap(changes) {
  const out = {};
  for (const c of changes || []) out[c.field] = c.old;
  return out;
}
