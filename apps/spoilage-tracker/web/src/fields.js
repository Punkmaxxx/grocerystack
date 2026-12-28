// Per-field conflict detection, value normalization and per-field edit metadata.
// Shared by inventory_products.js (products) and spoilage.js (expirations).

export const FIELD_LABELS = {
  title: "Product name",
  brand: "Brand",
  vendor: "Vendor",
  description: "Description",
  category: "Category",
  gpc_category: "GS1 category (GPC)",
  size: "Size",
  image_url: "Image URL",
  srp: "SRP",
  cost: "Cost",
  shelf_stock: "Shelf stock",
  back_stock: "Back stock",
  discontinued: "Discontinued",
  manually_populated: "Manually populated",
  allergens: "Allergens",
  ingredients: "Ingredients",
  nutriments: "Nutriment JSON",
  quantity_on_hand: "Quantity on hand",
  expiration_date: "Expiration date",
  quantity: "Stock / inventory",
  location: "Location",
  thrown_away: "Thrown away",
  note: "Note",
  short_dated: "Short-dated delivery",
};

const PRICE_FIELDS = new Set(["srp", "cost"]);
const QTY_FIELDS = new Set(["shelf_stock", "back_stock", "quantity_on_hand", "quantity", "thrown_away"]);
const FLAG_FIELDS = new Set(["discontinued", "manually_populated", "short_dated"]);

function normalizeFlag(value) {
  if (value === true || value === 1 || value === "1") return 1;
  const s = String(value ?? "").trim().toLowerCase();
  return (s === "1" || s === "true" || s === "yes" || s === "on") ? 1 : 0;
}

export function fieldLabel(field) {
  return FIELD_LABELS[field] || String(field || "");
}

/** Normalize one editable field value for comparisons / storage. */
export function normalizeFieldValue(field, value) {
  if (PRICE_FIELDS.has(field)) {
    if (value === null || value === undefined) return null;
    const s = String(value).trim();
    if (s === "") return null;
    const n = Number(s);
    return Number.isFinite(n) ? Math.round(n * 1e6) / 1e6 : s;
  }
  if (FLAG_FIELDS.has(field)) {
    return normalizeFlag(value);
  }
  if (QTY_FIELDS.has(field)) {
    const n = Number(String(value ?? "").trim());
    return Number.isFinite(n) ? Math.trunc(n) : String(value ?? "").trim();
  }
  return String(value ?? "").trim();
}

/** True when two values for the same field are effectively identical. */
export function valuesEqual(field, a, b) {
  const x = normalizeFieldValue(field, a);
  const y = normalizeFieldValue(field, b);
  if (PRICE_FIELDS.has(field)) {
    if (x === null || y === null) return x === y;
    if (typeof x === "number" && typeof y === "number") return Math.abs(x - y) < 1e-9;
    return x === y;
  }
  if (QTY_FIELDS.has(field) || FLAG_FIELDS.has(field)) {
    if (typeof x === "number" && typeof y === "number") return x === y;
    return x === y;
  }
  return String(x) === String(y);
}

/** Parse the field_updates JSON column into a plain object. */
export function parseFieldMeta(raw) {
  if (raw && typeof raw === "object" && !Array.isArray(raw)) return { ...raw };
  try {
    const parsed = JSON.parse(String(raw || "{}"));
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch (_) {
    return {};
  }
}

export function serializeFieldMeta(meta) {
  return JSON.stringify(meta || {});
}

/** Fields whose normalized value actually differs from the stored row. */
export function changedUpdateFields(existing, updates) {
  const out = [];
  for (const field of Object.keys(updates || {})) {
    if (field === "updated_at" || field === "updated_by" || field === "rev" ||
        field === "field_updates") continue;
    if (!valuesEqual(field, existing ? existing[field] : "", updates[field])) {
      out.push(field);
    }
  }
  return out;
}

/** Stamp per-field last-editor metadata for the fields that changed. */
export function mergeFieldMeta(raw, changedFields, actor, now, rev) {
  const meta = parseFieldMeta(raw);
  for (const field of changedFields || []) {
    meta[field] = {
      by: String(actor || "").slice(0, 80),
      at: String(now || ""),
      rev: Number(rev || 0),
    };
  }
  return serializeFieldMeta(meta);
}

/**
 * Per-field conflict check: for each supplied field that has a baseline in
 * baseFields, compare the current stored value against the client's baseline.
 * Returns [] when no supplied field changed since the client loaded it.
 */
export function detectFieldConflicts({ updates, baseFields, existing, meta,
  fallbackActor = "", fallbackAt = "" }) {
  if (!baseFields || typeof baseFields !== "object" || Array.isArray(baseFields)) return [];
  const fieldMeta = parseFieldMeta(meta);
  const conflicts = [];
  for (const field of Object.keys(updates || {})) {
    if (!Object.prototype.hasOwnProperty.call(baseFields, field)) continue;
    const base = baseFields[field];
    if (valuesEqual(field, existing ? existing[field] : "", base)) continue;
    const info = fieldMeta[field] || {};
    conflicts.push({
      field,
      label: fieldLabel(field),
      base_value: base === undefined ? "" : base,
      current_value: existing ? (existing[field] === undefined ? "" : existing[field]) : "",
      updated_by: info.by || fallbackActor ||
        (existing && typeof existing.updated_by === "string" ? existing.updated_by : ""),
      updated_at: info.at || fallbackAt ||
        (existing && typeof existing.updated_at === "string" ? existing.updated_at : ""),
    });
  }
  return conflicts;
}

/** Other fields updated since the client's base revision (version notice). */
export function otherFieldNotices(raw, baseRev, suppliedFields = []) {
  if (baseRev === null || baseRev === undefined || baseRev === "" ||
      !Number.isFinite(Number(baseRev))) return [];
  const base = Number(baseRev);
  const supplied = new Set(suppliedFields || []);
  const meta = parseFieldMeta(raw);
  const out = [];
  for (const [field, info] of Object.entries(meta)) {
    if (!info || typeof info !== "object") continue;
    if (supplied.has(field)) continue;
    if (FIELD_LABELS[field] === undefined && !String(field)) continue;
    const rev = Number(info.rev || 0);
    if (rev > base) {
      out.push({
        field,
        label: fieldLabel(field),
        updated_by: info.by || "",
        updated_at: info.at || "",
        rev,
      });
    }
  }
  out.sort((a, b) => b.rev - a.rev);
  return out;
}
