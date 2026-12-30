// Spoilage Tracker handlers (expirations + reference lookups); shares D1 with inventory.

import {
  json, apiError, readJson, nowIso, todayInTZ, normalizeDateInput, parseQuantity,
  addDaysIso, nextRev, opIdFrom, findCachedOp, rememberOp, slugify, hasPermission,
} from "./util.js";
import { logActivity, actorLabel } from "./users.js";
import {
  changedUpdateFields, detectFieldConflicts, mergeFieldMeta, otherFieldNotices,
  parseFieldMeta, valuesEqual, fieldLabel,
} from "./fields.js";
import { recordEdit, getHistoryRow, deleteHistoryRow } from "./history.js";
import { notifyEditConflict, createShortDateTask } from "./workflow.js";
import { syncInventoryStockFromSpoilage } from "./stock_parity.js";

export const DEFAULT_REPORT_DAYS = 6; // today + next 6 = 7-day coming week
export const RED_FLAG_DAYS = [3, 4];
export const SHORT_DATE_DAYS = 8;
export const SHORT_DATE_WARNING = "YOU MAY HAVE BEEN SHORT-DATED BY THE VENDOR. PLEASE CONTACT YOUR MANAGER AND APPROPRIATE VENDOR, TO REPORT THIS INCIDENT AND RECIEVE CREDIT.";
export const DEFAULT_RED_FLAG_UNITS = 12;
export const LOCATIONS = ["shelf", "backstock"];
export const NOTE_MAX_LEN = 1000;
export const TRASH_RETENTION_DAYS = 14;

export function trashDaysLeft(deletedAt, now = Date.now()) {
  const stamp = Date.parse(String(deletedAt || ""));
  const base = now instanceof Date ? now.getTime()
    : (typeof now === "number" ? now : Date.parse(String(now || "")));
  if (!Number.isFinite(stamp) || !Number.isFinite(base)) return 0;
  const remaining = TRASH_RETENTION_DAYS * 86400000 - (base - stamp);
  if (remaining <= 0) return 0;
  return Math.max(1, Math.ceil(remaining / 86400000));
}

export async function purgeExpiredTrash(env, now = nowIso()) {
  const base = Number.isFinite(Date.parse(String(now || ""))) ? String(now) : nowIso();
  const cutoff = new Date(Date.parse(base) - TRASH_RETENTION_DAYS * 86400000).toISOString();
  const res = await env.DB.prepare(
    "DELETE FROM expirations WHERE deleted = 1 AND deleted_at != '' " +
    "AND julianday(deleted_at) <= julianday(?)"
  ).bind(cutoff).run();
  return Number(res.meta?.changes || 0);
}

export function normalizeNote(value) {
  const s = String(value ?? "").replace(/\r\n/g, "\n").trim();
  if (s.length > NOTE_MAX_LEN) {
    throw new Error(`Note is too long (max ${NOTE_MAX_LEN} characters).`);
  }
  return s;
}

export function combineNotes(values) {
  const out = [];
  for (const value of values || []) {
    const text = value ? normalizeNote(value) : "";
    if (text && !out.includes(text)) out.push(text);
  }
  return out.join(" · ");
}

export function groupEntries(rows) {
  const groups = new Map();
  for (const row of rows || []) {
    const upc = String(row.upc ?? "");
    const exp = String(row.expiration_date ?? "");
    const key = `${upc}|${exp}`;
    let g = groups.get(key);
    if (!g) {
      g = {
        key, id: Number(row.id ?? 0), ids: [],
        upc, expiration_date: exp,
        title: row.title || "", brand: row.brand || "",
        category: row.category || "", size: row.size || "",
        source_db: row.source_db || "",
        lots: [], shelf_rows: [], backstock_rows: [],
        shelf_quantity: 0, shelf_thrown: 0, shelf_remaining: 0,
        backstock_quantity: 0, backstock_thrown: 0, backstock_remaining: 0,
        quantity: 0, thrown_away: 0, remaining_quantity: 0,
        recorded_at: "", updated_at: "", _notes: [],
      };
      groups.set(key, g);
    }
    for (const field of ["title", "brand", "category", "size", "source_db"]) {
      if (!g[field] && row[field]) g[field] = row[field];
    }
    if (row.recorded_at && String(row.recorded_at) > String(g.recorded_at || "")) {
      g.recorded_at = row.recorded_at;
    }
    if (row.updated_at && String(row.updated_at) > String(g.updated_at || "")) {
      g.updated_at = row.updated_at;
    }
    const qty = Number(row.quantity || 0);
    const thrown = Number(row.thrown_away || 0);
    const remaining = Math.max(0, Number(row.remaining_quantity != null
      ? row.remaining_quantity : qty - thrown) || 0);
    const loc = normalizeLocation(row.location || "backstock");
    g.ids.push(Number(row.id ?? 0));
    g.lots.push(row);
    g[`${loc}_rows`].push(row);
    g[`${loc}_quantity`] += qty;
    g[`${loc}_thrown`] += thrown;
    g[`${loc}_remaining`] += remaining;
    g.quantity += qty;
    g.thrown_away += thrown;
    g.remaining_quantity += remaining;
    const note = row.note ? normalizeNote(row.note) : "";
    if (note && !g._notes.includes(note)) g._notes.push(note);
  }
  const out = [];
  for (const g of groups.values()) {
    g.notes = g._notes; delete g._notes;
    g.note = g.notes.join(" · ");
    g.locations = LOCATIONS.filter((loc) => g[`${loc}_rows`].length > 0);
    g.lots.sort((a, b) => LOCATIONS.indexOf(normalizeLocation(a.location || "backstock"))
      - LOCATIONS.indexOf(normalizeLocation(b.location || "backstock"))
      || Number(a.id || 0) - Number(b.id || 0));
    out.push(g);
  }
  return out;
}

async function syncInventoryStock(env, upc, sourceDb, auth) {
  try {
    return await syncInventoryStockFromSpoilage(env, { upc, sourceDb, auth });
  } catch (err) {
    return {
      updated: false, found: false,
      error: err && err.message ? err.message : String(err),
    };
  }
}

export function normalizeLocation(value, fallback = "backstock") {
  const s = String(value ?? "").trim().toLowerCase();
  if (!s) return fallback;
  if (s === "shelf" || s === "shelves") return "shelf";
  if (s === "backstock" || s === "back stock" || s === "back-stock" || s === "storage") return "backstock";
  throw new Error("Location must be 'shelf' or 'backstock'.");
}

export function normalizeEntryMode(value, fallback = "delivery") {
  const s = String(value ?? "").trim().toLowerCase();
  return ["delivery", "inventory", "spoilage"].includes(s) ? s : fallback;
}

export function stockLotsOnly(rows) {
  return (rows || []).filter((r) => normalizeEntryMode(r && r.entry_mode) !== "spoilage");
}

export function redFlagThreshold(env) {
  const n = Number.parseInt(env && env.RED_FLAG_UNITS != null ? env.RED_FLAG_UNITS : "", 10);
  return Number.isFinite(n) && n > 0 ? n : DEFAULT_RED_FLAG_UNITS;
}

function daysFromToday(today, iso) {
  const a = Date.parse(`${today}T00:00:00Z`);
  const b = Date.parse(`${String(iso || "").slice(0, 10)}T00:00:00Z`);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return null;
  return Math.round((b - a) / 86400000);
}

export function redFlagItems(entries, today, threshold = DEFAULT_RED_FLAG_UNITS) {
  const min = Number(threshold) > 0 ? Number(threshold) : DEFAULT_RED_FLAG_UNITS;
  const grouped = new Map();
  for (const e of entries || []) {
    const qty = e.remaining_quantity != null
      ? Math.max(0, Number(e.remaining_quantity) || 0)
      : Math.max(0, Number(e.quantity || 0) - Number(e.thrown_away || 0));
    if (qty <= 0) continue;
    const offset = e.days_until != null && Number.isFinite(Number(e.days_until))
      ? Number(e.days_until) : daysFromToday(today, e.expiration_date);
    if (!RED_FLAG_DAYS.includes(offset)) continue;
    const upc = String(e.upc || "");
    if (!upc) continue;
    let item = grouped.get(upc);
    if (!item) {
      item = {
        upc, title: e.title || "", brand: e.brand || "", source_db: e.source_db || "",
        units: 0, dates: new Set(), days: new Set(),
      };
      grouped.set(upc, item);
    }
    if (!item.title && e.title) item.title = e.title;
    if (!item.brand && e.brand) item.brand = e.brand;
    if (!item.source_db && e.source_db) item.source_db = e.source_db;
    item.units += qty;
    if (e.expiration_date) item.dates.add(e.expiration_date);
    item.days.add(offset);
  }
  const out = [];
  for (const item of grouped.values()) {
    if (item.units < min) continue;
    out.push({
      ...item,
      dates: [...item.dates].sort(),
      days: [...item.days].sort((a, b) => a - b),
    });
  }
  out.sort((a, b) => b.units - a.units
    || String(a.title || "").toLowerCase().localeCompare(String(b.title || "").toLowerCase())
    || a.upc.localeCompare(b.upc));
  return out;
}

export function shortDateFlagItems(entries, today) {
  const grouped = new Map();
  for (const e of entries || []) {
    if (!Number(e.short_dated || 0)) continue;
    if (normalizeEntryMode(e.entry_mode) === "spoilage") continue;
    const qty = e.remaining_quantity != null
      ? Math.max(0, Number(e.remaining_quantity) || 0)
      : Math.max(0, Number(e.quantity || 0) - Number(e.thrown_away || 0));
    if (qty <= 0) continue;
    const offset = e.days_until != null && Number.isFinite(Number(e.days_until))
      ? Number(e.days_until) : daysFromToday(today, e.expiration_date);
    const upc = String(e.upc || "");
    if (!upc) continue;
    let item = grouped.get(upc);
    if (!item) {
      item = {
        upc, title: e.title || "", brand: e.brand || "", source_db: e.source_db || "",
        units: 0, dates: new Set(), days: new Set(),
      };
      grouped.set(upc, item);
    }
    if (!item.title && e.title) item.title = e.title;
    if (!item.brand && e.brand) item.brand = e.brand;
    if (!item.source_db && e.source_db) item.source_db = e.source_db;
    item.units += qty;
    if (e.expiration_date) item.dates.add(e.expiration_date);
    if (offset != null) item.days.add(offset);
  }
  const out = [];
  for (const item of grouped.values()) {
    out.push({
      ...item,
      dates: [...item.dates].sort(),
      days: [...item.days].sort((a, b) => a - b),
    });
  }
  out.sort((a, b) => String(a.dates[0] || "").localeCompare(String(b.dates[0] || ""))
    || String(a.title || "").toLowerCase().localeCompare(String(b.title || "").toLowerCase())
    || a.upc.localeCompare(b.upc));
  return out;
}

export function redFlagLines(flags) {
  return (flags || []).map((f) => {
    const title = f.title || "(unknown product)";
    const extra = [f.brand, f.source_db].filter(Boolean).map(String);
    const dates = (f.dates || []).join(", ");
    let line = `🚩 RED FLAG — plan a sale: ${title} — ${f.units} units expiring in 3–4 days — UPC ${f.upc}`;
    if (dates) line += ` (${dates})`;
    if (extra.length) line += " · " + extra.join(" · ");
    return line;
  });
}

const ENTRY_SELECT = `
  SELECT e.*, p.title, p.brand, p.category, p.size, p.source AS product_source
  FROM expirations e
  LEFT JOIN reference_products p ON p.upc = e.upc`;

export function mapEntry(row) {
  const quantity = Number(row.quantity || 0);
  const thrownAway = Number(row.thrown_away || 0);
  return {
    id: Number(row.id),
    upc: row.upc,
    title: row.title || "",
    brand: row.brand || "",
    category: row.category || "",
    size: row.size || "",
    source_db: row.source_db || row.product_source || "",
    location: normalizeLocation(row.location || "backstock"),
    entry_mode: normalizeEntryMode(row.entry_mode),
    thrown_away: thrownAway,
    short_dated: Number(row.short_dated || 0),
    remaining_quantity: Math.max(0, quantity - thrownAway),
    expiration_date: row.expiration_date,
    quantity,
    note: row.note ? String(row.note) : "",
    recorded_at: row.recorded_at || "",
    updated_at: row.updated_at || "",
    rev: Number(row.rev || 0),
    deleted_at: String(row.deleted_at || ""),
    created_by: row.created_by || "",
    updated_by: row.updated_by || "",
    client_key: row.client_key || "",
    field_updates: parseFieldMeta(row.field_updates),
  };
}

async function getEntry(env, id) {
  const row = await env.DB.prepare(`${ENTRY_SELECT} WHERE e.id = ? AND e.deleted = 0`)
    .bind(Number(id)).first();
  return row ? mapEntry(row) : null;
}

async function getEntryRaw(env, id, includeDeleted = false) {
  const row = await env.DB.prepare(
    includeDeleted
      ? "SELECT * FROM expirations WHERE id = ?"
      : "SELECT * FROM expirations WHERE id = ? AND deleted = 0"
  ).bind(Number(id)).first();
  return row ? { ...row } : null;
}

function entrySnapshot(row) {
  if (!row) return null;
  const raw = typeof row.field_updates === "string"
    ? row.field_updates
    : JSON.stringify(row.field_updates && typeof row.field_updates === "object" ? row.field_updates : {});
  return {
    id: Number(row.id),
    upc: String(row.upc ?? ""),
    expiration_date: String(row.expiration_date ?? ""),
    quantity: Number(row.quantity ?? 0),
    source_db: String(row.source_db ?? ""),
    location: normalizeLocation(row.location || "backstock"),
    entry_mode: normalizeEntryMode(row.entry_mode === "inventory" ? "inventory"
      : (row.entry_mode === "spoilage" ? "spoilage" : row.entry_mode)),
    thrown_away: Number(row.thrown_away ?? 0),
    short_dated: Number(row.short_dated ?? 0),
    note: String(row.note ?? ""),
    recorded_at: String(row.recorded_at ?? ""),
    updated_at: String(row.updated_at ?? ""),
    client_key: String(row.client_key ?? ""),
    rev: Number(row.rev ?? 0),
    deleted: Number(row.deleted ?? 0),
    created_by: String(row.created_by ?? ""),
    updated_by: String(row.updated_by ?? ""),
    field_updates: raw || "{}",
  };
}

function entryChangeMap(before, after, fields) {
  const out = {};
  for (const field of fields) {
    const b = before ? before[field] : null;
    const a = after ? after[field] : null;
    if (!valuesEqual(field, b ?? "", a ?? "")) out[field] = { before: b, after: a };
  }
  return out;
}

function historyValue(value) {
  if (value === null || value === undefined || value === "") return "—";
  const s = String(value);
  return s.length > 32 ? `${s.slice(0, 29)}…` : s;
}

function spoilageSummary(kind, before, after, changes, target) {
  const title = (after && after.title) || (before && before.title) ||
    (after && after.upc) || (before && before.upc) || target;
  const bits = Object.entries(changes || {}).slice(0, 4).map(([field, c]) =>
    `${fieldLabel(field)} ${historyValue(c.before)} → ${historyValue(c.after)}`);
  if (!before) {
    return `Added entry #${target}: ${title} · expires ${after ? after.expiration_date : ""} · qty ${after ? after.quantity : ""} · ${after ? after.location : ""}`;
  }
  if (!after) {
    return `Deleted entry #${target}: ${title} · expires ${before.expiration_date} · qty ${before.quantity}`;
  }
  const label = kind === "throw-away" ? "Thrown away"
    : (kind === "inventory-check" ? "Inventory check"
      : (kind === "audit-stock" ? "Stock audit"
        : (kind === "note-edit" ? "Note edited" : "Edit entry")));
  return `${label} #${target}: ${title}` + (bits.length ? ` — ${bits.join(", ")}` : "");
}

async function recordSpoilageEdit(env, { auth, action, id, summary, before, after, changes }) {
  await recordEdit(env, {
    app: "spoilage", scope: "", auth, action, target: String(id),
    summary, before, after, changes: changes || {},
  });
}

const HISTORY_ENTRY_FIELDS = [
  "upc", "expiration_date", "quantity", "location", "entry_mode",
  "thrown_away", "source_db", "note",
];

async function locationRowsRaw(env, upc, location, includeDeleted = false) {
  const locClause = location === "backstock"
    ? "(location = 'backstock' OR location = '' OR location IS NULL)"
    : "location = ?";
  const delClause = includeDeleted ? "" : " AND deleted = 0";
  const params = location === "backstock" ? [upc] : [upc, location];
  const res = await env.DB.prepare(
    `SELECT * FROM expirations WHERE upc = ?${delClause} AND ${locClause} ORDER BY id ASC`
  ).bind(...params).all();
  return (res.results || []).map((r) => ({ ...r }));
}

async function dateRowsRaw(env, upc, expirationDate, includeDeleted = false) {
  const res = await env.DB.prepare(
    `SELECT * FROM expirations WHERE upc = ? AND expiration_date = ?${includeDeleted ? "" : " AND deleted = 0"} ORDER BY id ASC`
  ).bind(upc, expirationDate).all();
  return (res.results || []).map((r) => ({ ...r }));
}

async function activeStockRowsForUpc(env, upc) {
  const res = await env.DB.prepare(
    `SELECT * FROM expirations WHERE upc = ? AND deleted = 0
       AND LOWER(COALESCE(entry_mode, 'delivery')) != 'spoilage'
     ORDER BY expiration_date ASC, id ASC`
  ).bind(String(upc || "")).all();
  return (res.results || []).map((r) => ({ ...r }));
}

function rowSignature(rows) {
  return rows.map((r) => [
    String(r.upc ?? ""), String(r.expiration_date ?? ""), Number(r.quantity ?? 0),
    normalizeLocation(r.location || "backstock"), normalizeEntryMode(r.entry_mode),
    Number(r.thrown_away ?? 0), String(r.source_db ?? ""), String(r.note ?? ""),
  ].join("|")).sort().join("||");
}

export async function handleMeta(env) {
  const res = await env.DB.prepare(
    `SELECT source, COUNT(*) AS count, MIN(sort_order) AS ord
     FROM reference_products
     GROUP BY source
     ORDER BY source COLLATE NOCASE`).all();
  const labels = (res.results || []).map((r) => ({
    label: r.source || "", count: Number(r.count || 0),
  }));
  return json({
    today: todayInTZ(env.STORE_TZ),
    tz: env.STORE_TZ || "America/New_York",
    labels,
    product_count: labels.reduce((a, b) => a + b.count, 0),
    report_days: (() => {
      const n = Number.parseInt(env.REPORT_DAYS ?? "", 10);
      return Number.isFinite(n) ? n : DEFAULT_REPORT_DAYS;
    })(),
    red_flag_units: redFlagThreshold(env),
    red_flag_days: RED_FLAG_DAYS,
  });
}

export async function handleListEntries(env, url) {
  await purgeExpiredTrash(env);
  const source = (url.searchParams.get("source") || "").trim();
  let sql = `${ENTRY_SELECT} WHERE e.deleted = 0`;
  const params = [];
  if (source) {
    sql += " AND COALESCE(NULLIF(e.source_db, ''), p.source, '') = ?";
    params.push(source);
  }
  sql += " ORDER BY e.expiration_date ASC, e.id ASC";
  const res = await env.DB.prepare(sql).bind(...params).all();
  return json({
    today: todayInTZ(env.STORE_TZ),
    entries: (res.results || []).map(mapEntry),
  });
}

export async function handleCatalog(env) {
  const res = await env.DB.prepare(
    "SELECT upc, title, brand, category, size, source FROM reference_products ORDER BY source, title COLLATE NOCASE, upc"
  ).all();
  return json({ products: res.results || [] });
}

export async function handleProductLookup(env, upc) {
  if (!upc) return apiError("bad_upc", "No UPC given.", 400);
  const row = await env.DB.prepare(
    "SELECT upc, title, brand, category, size, source FROM reference_products WHERE upc = ?"
  ).bind(upc).first();
  if (!row) return apiError("not_found", "UPC/EAN is not in the reference database.", 404);
  return json({ product: row });
}

export function isShortDated(expirationDate, todayIso) {
  const exp = String(expirationDate || "").trim();
  const today = String(todayIso || "").trim();
  if (!exp || !today) return false;
  return exp <= addDaysIso(today, SHORT_DATE_DAYS);
}

async function shortDateTaskForEntry(env, auth, info, today) {
  if (!isShortDated(info.expiration_date, today)) return null;
  const source = String(info.source_db || "").trim();
  const slug = slugify(source || "database");
  let dbSlug = source ? slug : "";
  let aisleLabel = source;
  try {
    const row = await env.DB.prepare(
      `SELECT slug, label FROM inventory_databases
        WHERE deleted = 0 AND (slug = ? OR lower(label) = lower(?)) LIMIT 1`
    ).bind(slug, source).first();
    if (row) {
      dbSlug = String(row.slug || dbSlug);
      aisleLabel = String(row.label || aisleLabel);
    }
  } catch (_) { /* test double without aisle table */ }
  return await createShortDateTask(env, auth, {
    ...info, source_db: source, db_slug: dbSlug, aisle_label: aisleLabel,
  });
}

export function parseSplitQuantity(value, label = "Stock / inventory") {
  const raw = String(value == null ? "" : value).trim();
  if (raw === "") return 0;
  if (!/^\d+$/.test(raw)) throw new Error(`${label} must be a whole number (0 or more).`);
  const qty = Number(raw);
  if (!Number.isSafeInteger(qty) || qty > 10000000) throw new Error(`${label} is too large.`);
  return qty;
}

export async function handleCreateEntry(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);

  const upc = String(body.upc ?? "").trim();
  if (!upc || !/^\d+$/.test(upc)) {
    return apiError("bad_upc", "UPC/EAN must contain digits only.", 400);
  }
  const product = await env.DB.prepare(
    "SELECT upc, title, brand, category, size, source FROM reference_products WHERE upc = ?"
  ).bind(upc).first();
  if (!product) {
    return apiError("not_in_reference", "UPC/EAN is not in the reference database.", 404);
  }
  const today = todayInTZ(env.STORE_TZ);
  const isSplit = body.shelf !== undefined || body.backstock !== undefined;

  if (isSplit) {
    let expDate, shelf, backstock, note;
    try {
      expDate = normalizeDateInput(body.expiration_date, today);
      shelf = parseSplitQuantity(body.shelf, "Shelf stock");
      backstock = parseSplitQuantity(body.backstock, "Backstock");
      note = normalizeNote(body.note);
      if (shelf + backstock <= 0) {
        throw new Error("Enter shelf stock or backstock units (at least one must be more than 0).");
      }
    } catch (err) {
      return apiError("bad_input", err.message, 400);
    }
    const now = nowIso();
    const rev = await nextRev(env);
    const actor = actorLabel(auth);
    const shortFlag = isShortDated(expDate, today) ? 1 : 0;
    const parts = [];
    if (shelf > 0) parts.push({ location: "shelf", quantity: shelf });
    if (backstock > 0) parts.push({ location: "backstock", quantity: backstock });
    const stmts = parts.map((part) => env.DB.prepare(
      `INSERT INTO expirations (upc, expiration_date, quantity, source_db, location,
                                entry_mode, thrown_away, note, short_dated, recorded_at, updated_at, client_key,
                                rev, deleted, created_by, updated_by)
       VALUES (?, ?, ?, ?, ?, 'delivery', 0, ?, ?, ?, ?, NULL, ?, 0, ?, ?)`
    ).bind(upc, expDate, part.quantity, product.source || "", part.location,
      note, shortFlag, now, now, rev, actor, actor));
    const results = await env.DB.batch(stmts);
    const entries = [];
    for (const res of results) {
      const id = res.meta?.last_row_id;
      if (!id) continue;
      const entry = await getEntry(env, id);
      if (!entry) continue;
      entries.push(entry);
      const rawAfter = await getEntryRaw(env, id, false);
      await recordSpoilageEdit(env, {
        auth, action: "add-checkin", id,
        summary: spoilageSummary("add-checkin", null, rawAfter || entrySnapshot(entry), {}, id),
        before: null, after: rawAfter || entrySnapshot(entry), changes: {},
      });
    }
    const inventory = await syncInventoryStock(env, upc, product.source || "", auth);
    const splitBits = [];
    if (shelf > 0) splitBits.push(`shelf ${shelf}`);
    if (backstock > 0) splitBits.push(`backstock ${backstock}`);
    await logActivity(env, auth, "add-checkin", {
      target: upc, detail: `checked in ${product.title || upc} · expires ${expDate} · ${splitBits.join(" · ")}`
        + (note ? ` · note: ${note}` : ""),
    });
    const task = await shortDateTaskForEntry(env, auth, {
      upc, title: product.title || upc, expiration_date: expDate,
      quantity: shelf + backstock, shelf, backstock,
      source_db: product.source || "", note,
    }, today);
    const resp = {
      entries, entry: entries[0] || null, inventory,
      upc, shelf, backstock, short_dated: shortFlag === 1,
      ...(task ? { task } : {}),
    };
    await rememberOp(env, opId, resp);
    return json(resp, 201);
  }

  let expDate, qty, location, thrownAway, note;
  try {
    expDate = normalizeDateInput(body.expiration_date, today);
    qty = parseQuantity(body.quantity);
    location = normalizeLocation(body.location);
    thrownAway = body.thrown_away !== undefined && body.thrown_away !== null
      ? parseQuantity(body.thrown_away) : 0;
    note = normalizeNote(body.note);
    if (thrownAway > qty) throw new Error(`Thrown away units cannot exceed the entry's units (${qty}).`);
    if (thrownAway > 0 && !hasPermission(auth, "canRemoveStock")) {
      return apiError("forbidden", "Your account does not have permission to remove stock by throwing units away.", 403);
    }
  } catch (err) {
    return apiError("bad_input", err.message, 400);
  }
  const now = nowIso();
  const rev = await nextRev(env);
  const actor = actorLabel(auth);
  const shortFlag = isShortDated(expDate, today) ? 1 : 0;
  const result = await env.DB.prepare(
    `INSERT INTO expirations (upc, expiration_date, quantity, source_db, location,
                              entry_mode, thrown_away, note, short_dated, recorded_at, updated_at, client_key,
                              rev, deleted, created_by, updated_by)
     VALUES (?, ?, ?, ?, ?, 'delivery', ?, ?, ?, ?, ?, NULL, ?, 0, ?, ?)`
    ).bind(upc, expDate, qty, product.source || "", location, thrownAway,
      note, shortFlag, now, now, rev, actor, actor).run();
  const id = result.meta?.last_row_id;
  const entry = await getEntry(env, id);
  const rawAfter = await getEntryRaw(env, id, false);
  await recordSpoilageEdit(env, {
    auth, action: "add-checkin", id,
    summary: spoilageSummary("add-checkin", null, rawAfter || entrySnapshot(entry), {}, id),
    before: null, after: rawAfter || entrySnapshot(entry), changes: {},
  });
  const inventory = await syncInventoryStock(env, upc, product.source || "", auth);
  await logActivity(env, auth, "add-checkin", {
    target: upc, detail: `checked in ${product.title || upc} · qty ${qty} · expires ${expDate} · ${location}`
      + (thrownAway > 0 ? ` · ${thrownAway} thrown away` : ""),
  });
  const task = await shortDateTaskForEntry(env, auth, {
    upc, title: product.title || upc, expiration_date: expDate,
    quantity: qty, shelf: location === "shelf" ? qty : 0,
    backstock: location === "backstock" ? qty : 0,
    source_db: product.source || "", note,
  }, today);
  const resp = {
    entry, inventory,
    ...(shortFlag ? { short_dated: true } : {}),
    ...(task ? { task } : {}),
  };
  await rememberOp(env, opId, resp);
  return json(resp, 201);
}

export async function handleInventoryCheck(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);

  const upc = String(body.upc ?? "").trim();
  if (!upc || !/^\d+$/.test(upc)) {
    return apiError("bad_upc", "UPC/EAN must contain digits only.", 400);
  }
  const product = await env.DB.prepare(
    "SELECT upc, title, brand, category, size, source FROM reference_products WHERE upc = ?"
  ).bind(upc).first();
  if (!product) {
    return apiError("not_in_reference", "UPC/EAN is not in the reference database.", 404);
  }
  const today = todayInTZ(env.STORE_TZ);
  let location;
  try {
    location = normalizeLocation(body.location);
  } catch (err) {
    return apiError("bad_input", err.message, 400);
  }
  if (!Array.isArray(body.lots)) {
    return apiError("bad_input", "Expected a lots array of expiration date + unit count.", 400);
  }
  if (body.lots.length > 200) {
    return apiError("bad_input", "Too many lots in one inventory check (max 200).", 400);
  }
  const lots = [];
  try {
    for (const lot of body.lots) {
      if (!lot || typeof lot !== "object") throw new Error("Each lot must be an object.");
      const expDate = normalizeDateInput(lot.expiration_date, today);
      const qty = parseQuantity(lot.quantity);
      if (qty > 0) lots.push({ expiration_date: expDate, quantity: qty });
    }
  } catch (err) {
    return apiError("bad_input", err.message, 400);
  }
  lots.sort((a, b) => a.expiration_date.localeCompare(b.expiration_date));

  const now = nowIso();
  const rev = await nextRev(env);
  const actor = actorLabel(auth);
  const beforeRows = stockLotsOnly(await locationRowsRaw(env, upc, location, false));
  const notesByDate = new Map();
  for (const row of beforeRows) {
    const key = String(row.expiration_date || "");
    notesByDate.set(key, combineNotes([notesByDate.get(key) || "", row.note || ""]));
  }
  const stmts = [
    env.DB.prepare(
      `UPDATE expirations SET deleted = 1, deleted_at = '', rev = ?, updated_at = ?, updated_by = ?
       WHERE upc = ? AND deleted = 0
         AND COALESCE(entry_mode, 'delivery') != 'spoilage'
         AND (location = ? OR (location = '' AND ? = 'backstock'))`
    ).bind(rev, now, actor, upc, location, location),
  ];
  for (const lot of lots) {
    stmts.push(
      env.DB.prepare(
        `INSERT INTO expirations (upc, expiration_date, quantity, source_db, location,
                                entry_mode, thrown_away, note, recorded_at, updated_at, client_key, rev,
                                deleted, created_by, updated_by, field_updates)
        VALUES (?, ?, ?, ?, ?, 'inventory', 0, ?, ?, ?, NULL, ?, 0, ?, ?, '{}')`
        ).bind(upc, lot.expiration_date, lot.quantity, product.source || "", location,
        notesByDate.get(lot.expiration_date) || "",
        now, now, rev, actor, actor),
    );
  }
  await env.DB.batch(stmts);

  const res = await env.DB.prepare(
    `${ENTRY_SELECT} WHERE e.upc = ? AND e.deleted = 0
     ORDER BY e.expiration_date ASC, e.id ASC`
  ).bind(upc).all();
  const entries = (res.results || []).map(mapEntry);
  const units = lots.reduce((sum, lot) => sum + lot.quantity, 0);
  const afterRows = stockLotsOnly(await locationRowsRaw(env, upc, location, false));
  const beforeUnits = beforeRows.reduce((s, r) => s + Number(r.quantity || 0), 0);
  const afterUnits = afterRows.reduce((s, r) => s + Number(r.quantity || 0), 0);
  await recordSpoilageEdit(env, {
    auth, action: "inventory-check", id: upc,
    summary: `Inventory check (${location}) · UPC ${upc} — ${beforeUnits} → ${afterUnits} unit(s) across ${beforeRows.length} → ${afterRows.length} lot(s)`,
    before: { upc, location, rows: beforeRows.map(entrySnapshot) },
    after: { upc, location, rows: afterRows.map(entrySnapshot) },
    changes: {
      location: { before: location, after: location },
      before_count: { before: beforeRows.length, after: afterRows.length },
      units: { before: beforeUnits, after: afterUnits },
    },
  });
  const inventory = await syncInventoryStock(env, upc, product.source || "", auth);
  await logActivity(env, auth, "inventory-check", {
    target: upc,
    detail: `inventory check (${location}): ${product.title || upc} · stock ${units} unit(s) across ${lots.length} lot(s)`,
  });
  const resp = {
    ok: true, upc, location, units, lots: lots.length,
    product_source: product.source || "", entries, inventory,
  };
  await rememberOp(env, opId, resp);
  return json(resp);
}

/** POST /api/expirations/backstock-move — web-only Back-stocker mode.
 *  Moves units from backstock lots onto shelf lots (FEFO by expiration date),
 *  keeping the Spoilage total identical and never touching Barcode Inventory. */
export async function handleBackstockMove(request, env, auth = null) {
  if (!auth || !auth.permissions?.canWriteSpoilage) {
    return apiError("forbidden", "Your permission level cannot move backstock.", 403);
  }
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);

  const upc = String(body.upc ?? "").trim();
  if (!upc || !/^\d+$/.test(upc)) {
    return apiError("bad_upc", "UPC/EAN must contain digits only.", 400);
  }
  const product = await env.DB.prepare(
    "SELECT upc, title, brand, category, size, source FROM reference_products WHERE upc = ?"
  ).bind(upc).first();
  if (!product) {
    return apiError("not_in_reference", "UPC/EAN is not in the reference database.", 404);
  }
  const beforeRows = await activeStockRowsForUpc(env, upc);
  const before = totalsFromRows(beforeRows);
  const hasBaseShelf = body.base_shelf !== undefined && body.base_shelf !== null && body.base_shelf !== "";
  const hasBaseBack = body.base_backstock !== undefined && body.base_backstock !== null && body.base_backstock !== "";
  if ((hasBaseShelf && Number(body.base_shelf) !== before.shelf)
      || (hasBaseBack && Number(body.base_backstock) !== before.backstock)) {
    return apiError("conflict",
      `Stock for ${upc} changed since it was scanned (Shelf ${before.shelf} · Backstock ${before.backstock}). Scan it again.`, 409);
  }

  const hasShelf = body.shelf !== undefined && body.shelf !== null && body.shelf !== "";
  const hasBack = body.backstock !== undefined && body.backstock !== null && body.backstock !== "";
  const hasMove = body.move !== undefined && body.move !== null && body.move !== "";
  if (!hasShelf && !hasBack && !hasMove) {
    return apiError("bad_input", "Provide the new shelf count, the new backstock count, or the units to move.", 400);
  }
  let targetShelf;
  let targetBackstock;
  try {
    if (hasShelf) {
      targetShelf = parseSplitQuantity(body.shelf, "Shelf count");
      if (targetShelf > before.total) {
        throw new Error(`Shelf count ${targetShelf} is above the total stock (${before.total}); enter ${before.shelf}–${before.total}.`);
      }
      targetBackstock = before.total - targetShelf;
    } else if (hasBack) {
      targetBackstock = parseSplitQuantity(body.backstock, "Backstock count");
      if (targetBackstock > before.total) {
        throw new Error(`Backstock count ${targetBackstock} is above the total stock (${before.total}).`);
      }
      targetShelf = before.total - targetBackstock;
    } else {
      const moved = parseSplitQuantity(body.move, "Units to move");
      if (moved > before.backstock) {
        throw new Error(`Not enough backstock — ${before.backstock} unit(s) in backstock, trying to move ${moved}.`);
      }
      targetShelf = before.shelf + moved;
      targetBackstock = before.backstock - moved;
    }
  } catch (err) {
    return apiError("bad_input", err.message, 400);
  }
  if (targetShelf < before.shelf || targetBackstock > before.backstock) {
    return apiError("bad_input",
      "Back-stocker only moves stock from backstock to the shelf — shelf cannot decrease and backstock cannot increase.", 400);
  }
  const delta = targetShelf - before.shelf;
  if (delta <= 0) {
    return apiError("bad_input", "No change — enter a higher shelf count (or lower backstock count) to move stock.", 400);
  }

  const backRows = beforeRows.filter((r) =>
    normalizeLocation(r.location || "backstock") === "backstock"
    && Math.max(0, Number(r.quantity || 0) - Number(r.thrown_away || 0)) > 0);
  backRows.sort((a, b) =>
    String(a.expiration_date || "").localeCompare(String(b.expiration_date || ""))
    || Number(a.id || 0) - Number(b.id || 0));

  const rev = await nextRev(env);
  const now = nowIso();
  const actor = actorLabel(auth);
  const stmts = [];
  const movedLots = [];
  let need = delta;
  for (const row of backRows) {
    if (need <= 0) break;
    const avail = Math.max(0, Number(row.quantity || 0) - Number(row.thrown_away || 0));
    if (avail <= 0) continue;
    const m = Math.min(avail, need);
    const rowThrow = Number(row.thrown_away || 0);
    const whole = m === avail && rowThrow === 0;
    if (whole) {
      stmts.push(env.DB.prepare(
        `UPDATE expirations SET location = 'shelf', rev = ?, updated_at = ?, updated_by = ?, field_updates = ?
          WHERE id = ? AND deleted = 0`
      ).bind(rev, now, actor,
        mergeFieldMeta(row.field_updates, ["location"], actor, now, rev), Number(row.id)));
    } else {
      stmts.push(env.DB.prepare(
        `UPDATE expirations SET quantity = ?, rev = ?, updated_at = ?, updated_by = ?, field_updates = ?
          WHERE id = ? AND deleted = 0`
      ).bind(Number(row.quantity || 0) - m, rev, now, actor,
        mergeFieldMeta(row.field_updates, ["quantity"], actor, now, rev), Number(row.id)));
      stmts.push(env.DB.prepare(
        `INSERT INTO expirations (upc, expiration_date, quantity, source_db, location, entry_mode,
                                  thrown_away, note, short_dated, recorded_at, updated_at, client_key,
                                  rev, deleted, created_by, updated_by, field_updates)
         VALUES (?, ?, ?, ?, 'shelf', ?, 0, ?, ?, ?, ?, NULL, ?, 0, ?, ?, ?)`
      ).bind(
        upc, String(row.expiration_date || ""), m,
        String(row.source_db || product.source || ""),
        normalizeEntryMode(row.entry_mode),
        String(row.note || ""), Number(row.short_dated || 0),
        String(row.recorded_at || now), now, rev,
        String(row.created_by || actor), actor,
        mergeFieldMeta("{}", ["quantity"], actor, now, rev),
      ));
    }
    movedLots.push({
      id: Number(row.id), expiration_date: String(row.expiration_date || ""),
      quantity: m, from: "backstock", to: "shelf", whole_lot: whole,
    });
    need -= m;
  }
  if (need > 0) {
    return apiError("conflict",
      `Backstock lots changed while moving stock (${need} unit(s) unaccounted). Scan again to refresh.`, 409);
  }
  await env.DB.batch(stmts);
  const afterRows = await activeStockRowsForUpc(env, upc);
  const after = totalsFromRows(afterRows);
  if (after.shelf !== targetShelf || after.backstock !== targetBackstock) {
    return apiError("conflict",
      `Stock changed while saving (Shelf ${after.shelf} · Backstock ${after.backstock}). Scan again to refresh.`, 409);
  }

  await recordSpoilageEdit(env, {
    auth, action: "backstock-move", id: upc,
    summary: `Back-stocker move · UPC ${upc}: ${product.title || upc} — moved ${delta} unit(s) backstock → shelf (Shelf ${before.shelf} → ${after.shelf} · Backstock ${before.backstock} → ${after.backstock} · total ${before.total} unchanged)`,
    before: { upc, rows: beforeRows.map(entrySnapshot) },
    after: { upc, rows: afterRows.map(entrySnapshot) },
    changes: {
      shelf: { before: before.shelf, after: after.shelf },
      backstock: { before: before.backstock, after: after.backstock },
      moved: { before: 0, after: delta },
      total: { before: before.total, after: after.total },
    },
  });
  await logActivity(env, auth, "backstock-move", {
    target: upc,
    detail: `back-stocker: ${product.title || upc} · moved ${delta} unit(s) backstock → shelf · Shelf ${after.shelf} · Backstock ${after.backstock} (total ${after.total} unchanged; Barcode Inventory not changed)`,
  });
  const resp = {
    ok: true, upc, moved: delta,
    shelf: after.shelf, backstock: after.backstock, total: after.total,
    before: { shelf: before.shelf, backstock: before.backstock, total: before.total },
    moved_lots: movedLots,
    inventory_changed: false,
    entries: await entriesForUpc(env, upc),
  };
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleUpdateEntry(request, env, id, auth = null) {
  let existing = await getEntry(env, id);
  if (!existing) return apiError("not_found", "Entry not found.", 404);
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const force = body.force === true;
  const hasBaseRev = body.base_rev !== undefined && body.base_rev !== null && body.base_rev !== "";
  let baseRev = 0;
  if (hasBaseRev) {
    baseRev = Number(body.base_rev);
    if (!Number.isInteger(baseRev) || baseRev < 0) return apiError("bad_input", "Invalid base revision.", 400);
  }
  const baseFields = body.base_fields && typeof body.base_fields === "object" && !Array.isArray(body.base_fields)
    ? body.base_fields : null;

  const updates = {};
  const today = todayInTZ(env.STORE_TZ);
  try {
    if (body.expiration_date !== undefined) {
      updates.expiration_date = normalizeDateInput(body.expiration_date, today);
    }
    if (body.quantity !== undefined) updates.quantity = parseQuantity(body.quantity);
    if (body.location !== undefined) updates.location = normalizeLocation(body.location);
    if (body.thrown_away !== undefined) updates.thrown_away = parseQuantity(body.thrown_away);
    if (body.note !== undefined) updates.note = normalizeNote(body.note);
  } catch (err) {
    return apiError("bad_input", err.message, 400);
  }
  const nextQty = updates.quantity !== undefined ? updates.quantity : Number(existing.quantity || 0);
  const nextThrown = updates.thrown_away !== undefined
    ? updates.thrown_away : Number(existing.thrown_away || 0);
  if (nextThrown > nextQty) {
    return apiError("bad_input",
      `Thrown away units cannot exceed the entry's units (${nextQty}).`, 400);
  }
  if (updates.thrown_away !== undefined && nextThrown > Number(existing.thrown_away || 0)
      && !hasPermission(auth, "canRemoveStock")) {
    return apiError("forbidden", "Your account does not have permission to remove stock by throwing units away.", 403);
  }
  if (updates.quantity !== undefined && nextQty < Number(existing.quantity || 0)
      && !hasPermission(auth, "canRemoveStock")) {
    return apiError("forbidden", "Your account does not have permission to remove stock.", 403);
  }
  if (updates.quantity !== undefined && nextQty === 0 && Number(existing.quantity || 0) !== 0
      && !hasPermission(auth, "canResetStock")) {
    return apiError("forbidden", "Your account does not have permission to reset stock.", 403);
  }
  const keys = Object.keys(updates);
  if (!keys.length) return apiError("bad_input", "Nothing to update.", 400);

  const actor = actorLabel(auth);
  let entry = null;
  let applied = false;
  let appliedBefore = null;
  let appliedChanges = [];
  const metaKeys = Object.keys(updates);
  // Compare-and-swap retry so concurrent edits cannot silently overwrite
  // each other: a lost race re-reads the row and re-runs field conflict checks.
  for (let attempt = 0; attempt < 4; attempt += 1) {
    if (attempt > 0) {
      existing = await getEntry(env, id);
      if (!existing) return apiError("not_found", "Entry not found.", 404);
    }
    const now = nowIso();
    const currentRev = Number(existing.rev || 0);
    if (!force) {
      if (baseFields) {
        const conflicts = detectFieldConflicts({
          updates, baseFields, existing,
          meta: parseFieldMeta(existing.field_updates),
          fallbackActor: existing.updated_by || "",
          fallbackAt: existing.updated_at || "",
        });
        if (conflicts.length) {
          const labels = conflicts.map((c) =>
            `${c.label} (yours ${JSON.stringify(c.base_value)}, now ${JSON.stringify(c.current_value)}` +
            `${c.updated_by ? ` by ${c.updated_by}` : ""})`).join("; ");
          const first = conflicts[0];
          const msg = `Entry #${id}: ${conflicts.length} field(s) changed on another device — ${labels}.`;
          await notifyEditConflict(env, { auth, other: first.updated_by || existing.updated_by || "", upc: existing.upc || "", message: msg });
          return json({
            error: "conflict",
            message: msg,
            entry: existing,
            conflicts,
            conflict: { id: Number(id), expected_rev: hasBaseRev ? baseRev : currentRev, current_rev: currentRev,
                        updated_by: first.updated_by || existing.updated_by || "",
                        updated_at: first.updated_at || existing.updated_at || "" },
          }, 409);
        }
      } else if (hasBaseRev && currentRev !== baseRev) {
        const who = existing.updated_by ? ` by ${existing.updated_by}` : "";
        const msg = `Entry #${id} was edited${who} on another device.`;
        await notifyEditConflict(env, { auth, other: existing.updated_by || "", upc: existing.upc || "", message: msg });
        return json({
          error: "conflict",
          message: msg,
          entry: existing,
          conflict: { id: Number(id), expected_rev: baseRev, current_rev: currentRev,
                      updated_by: existing.updated_by || "", updated_at: existing.updated_at || "" },
        }, 409);
      }
    }

    const rev = await nextRev(env);
    const changedFields = changedUpdateFields(existing, updates);
    const rawBefore = await getEntryRaw(env, id, false);
    const write = {
      ...updates,
      updated_at: now,
      updated_by: actor,
      rev,
      field_updates: mergeFieldMeta(existing.field_updates, changedFields, actor, now, rev),
    };
    const sets = Object.keys(write).map((k) => `${k} = ?`).join(", ");
    const res = await env.DB.prepare(
      `UPDATE expirations SET ${sets} WHERE id = ? AND deleted = 0 AND rev = ?`
    ).bind(...Object.values(write), Number(id), currentRev).run();
    if (Number(res.meta?.changes || 0) > 0) {
      entry = await getEntry(env, id);
      if (!entry) return apiError("not_found", "Entry not found.", 404);
      applied = true;
      appliedBefore = rawBefore;
      appliedChanges = changedFields;
      break;
    }
  }
  if (!applied || !entry) {
    const latest = await getEntry(env, id);
    if (!latest) return apiError("not_found", "Entry not found.", 404);
    const saveMsg = `Entry #${id} changed on another device while saving — reload and try again.`;
    await notifyEditConflict(env, { auth, other: latest.updated_by || "", upc: latest.upc || "", message: saveMsg });
    return json({
      error: "conflict",
      message: saveMsg,
      entry: latest,
      conflict: { id: Number(id), expected_rev: baseRev,
                  current_rev: Number(latest.rev || 0),
                  updated_by: latest.updated_by || "", updated_at: latest.updated_at || "" },
    }, 409);
  }
  const notices = (!force && hasBaseRev)
    ? otherFieldNotices(existing.field_updates, baseRev, metaKeys) : [];
  const onlyThrown = metaKeys.length === 1 && metaKeys[0] === "thrown_away";
  const onlyNote = metaKeys.length === 1 && metaKeys[0] === "note";
  const action = onlyThrown ? "throw-away" : (onlyNote ? "note-edit" : "edit-checkin");
  if (applied && appliedChanges.length) {
    const rawAfter = await getEntryRaw(env, id, false) || entrySnapshot(entry);
    const beforeSnap = appliedBefore ? entrySnapshot(appliedBefore) : null;
    const changes = {};
    for (const field of appliedChanges) {
      changes[field] = {
        before: beforeSnap ? beforeSnap[field] : null,
        after: rawAfter ? rawAfter[field] : null,
      };
    }
    await recordSpoilageEdit(env, {
      auth, action, id,
      summary: spoilageSummary(action, beforeSnap, rawAfter, changes, id),
      before: beforeSnap, after: rawAfter, changes,
    });
  }
  const editDetail = onlyThrown
    ? (updates.thrown_away > 0
      ? `marked entry #${id} thrown away: ${updates.thrown_away} unit(s)`
      : `cleared thrown-away mark for entry #${id}`)
    : `edited entry #${id}${force ? " (forced)" : ""}: ${keys.join(", ")}`;
  const inventory = await syncInventoryStock(env, entry.upc, entry.source_db || "", auth);
  await logActivity(env, auth, action, {
    target: entry.upc, detail: editDetail +
      (notices.length ? ` · also changed elsewhere: ${notices.map((n) => `${n.label}${n.updated_by ? ` by ${n.updated_by}` : ""}`).join(", ")}` : ""),
  });
  const resp = { entry, inventory };
  if (notices.length) resp.notices = notices;
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleDeleteEntry(request, env, id, auth = null) {
  const existing = await getEntry(env, id);
  if (!existing) return apiError("not_found", "Entry not found.", 404);
  const rawExisting = await getEntryRaw(env, id, false);
  const body = await readJson(request) || {};
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const force = body.force === true;
  const hasBaseRev = body.base_rev !== undefined && body.base_rev !== null && body.base_rev !== "";
  if (hasBaseRev && !force) {
    const baseRev = Number(body.base_rev);
    if (!Number.isInteger(baseRev) || baseRev < 0) return apiError("bad_input", "Invalid base revision.", 400);
    const currentRev = Number(existing.rev || 0);
    if (currentRev !== baseRev) {
      const who = existing.updated_by ? ` by ${existing.updated_by}` : "";
      const delMsg = `Entry #${id} was edited${who} on another device.`;
      await notifyEditConflict(env, { auth, other: existing.updated_by || "", upc: existing.upc || "", message: delMsg });
      return json({
        error: "conflict",
        message: delMsg,
        entry: existing,
        conflict: { id: Number(id), expected_rev: baseRev, current_rev: currentRev,
                    updated_by: existing.updated_by || "", updated_at: existing.updated_at || "" },
      }, 409);
    }
  }

  let rev = await nextRev(env);
  let now = nowIso();
  let delRes = await env.DB.prepare(
    "UPDATE expirations SET deleted = 1, deleted_at = ?, rev = ?, updated_at = ?, updated_by = ? WHERE id = ? AND deleted = 0 AND rev = ?"
  ).bind(now, rev, now, actorLabel(auth), Number(id), Number(existing.rev || 0)).run();
  if (Number(delRes.meta?.changes || 0) === 0 && force) {
    delRes = await env.DB.prepare(
      "UPDATE expirations SET deleted = 1, deleted_at = ?, rev = ?, updated_at = ?, updated_by = ? WHERE id = ? AND deleted = 0"
    ).bind(now, rev, now, actorLabel(auth), Number(id)).run();
  }
  if (Number(delRes.meta?.changes || 0) === 0) {
    const latest = await getEntry(env, id);
    if (!latest) return apiError("not_found", "Entry not found.", 404);
    const delSaveMsg = `Entry #${id} changed on another device while deleting — reload and try again.`;
    await notifyEditConflict(env, { auth, other: latest.updated_by || "", upc: latest.upc || "", message: delSaveMsg });
    return json({
      error: "conflict",
      message: delSaveMsg,
      entry: latest,
      conflict: { id: Number(id), expected_rev: Number(body.base_rev || 0),
                  current_rev: Number(latest.rev || 0),
                  updated_by: latest.updated_by || "", updated_at: latest.updated_at || "" },
    }, 409);
  }
  await logActivity(env, auth, "delete-checkin", {
    target: existing.upc, detail: `deleted entry #${id}${force ? " (forced)" : ""}`,
  });
  const beforeSnap = entrySnapshot(rawExisting || existing);
  await recordSpoilageEdit(env, {
    auth, action: "delete-checkin", id,
    summary: spoilageSummary("delete-checkin", beforeSnap, null, {}, id),
    before: beforeSnap, after: null, changes: {},
  });
  const inventory = await syncInventoryStock(env, existing.upc, existing.source_db || "", auth);
  const resp = { ok: true, id: Number(id), inventory };
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleListTrash(env) {
  const purged = await purgeExpiredTrash(env);
  const res = await env.DB.prepare(
    `${ENTRY_SELECT} WHERE e.deleted = 1 AND e.deleted_at != ''
      ORDER BY e.deleted_at DESC, e.id DESC`
  ).all();
  const now = nowIso();
  return json({
    retention_days: TRASH_RETENTION_DAYS,
    purged,
    entries: (res.results || []).map((r) => ({
      ...mapEntry(r),
      deleted_at: String(r.deleted_at || ""),
      days_left: trashDaysLeft(r.deleted_at, now),
    })),
  });
}

/** POST /api/expirations/trash/restore — restore a deleted entry within 14 days. */
export async function handleRestoreTrash(request, env, auth = null) {
  if (!auth || !auth.permissions?.canDeleteSpoilage) {
    return apiError("forbidden", "Admin permission is required to restore a deleted entry.", 403);
  }
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const id = Number.parseInt(body.id, 10);
  if (!Number.isFinite(id) || id <= 0) return apiError("bad_input", "Invalid Trash entry id.", 400);
  await purgeExpiredTrash(env);
  const row = await env.DB.prepare(
    "SELECT * FROM expirations WHERE id = ? AND deleted = 1 AND deleted_at != ''"
  ).bind(id).first();
  if (!row) {
    return apiError("not_found", "This deleted entry is no longer in Trash (entries older than 14 days are deleted automatically).", 404);
  }
  const rev = await nextRev(env);
  const now = nowIso();
  const actor = actorLabel(auth);
  const res = await env.DB.prepare(
    `UPDATE expirations SET deleted = 0, deleted_at = '', rev = ?, updated_at = ?, updated_by = ?
      WHERE id = ? AND deleted = 1 AND rev = ?`
  ).bind(rev, now, actor, id, Number(row.rev || 0)).run();
  if (Number(res.meta?.changes || 0) === 0) {
    return apiError("conflict", "This deleted entry changed while restoring — reload Trash and try again.", 409);
  }
  const entry = await getEntry(env, id);
  const inventory = await syncInventoryStock(env, row.upc, row.source_db || "", auth);
  await logActivity(env, auth, "restore-checkin", {
    target: String(row.upc || ""),
    detail: `restored entry #${id} from Trash: ${row.upc} · expires ${row.expiration_date} · ${row.quantity} unit(s)`,
  });
  const resp = { ok: true, id: Number(id), entry, inventory };
  await rememberOp(env, opId, resp);
  return json(resp);
}

const SYNC_FIELDS = ["expiration_date", "quantity", "location", "entry_mode", "thrown_away", "source_db", "note", "short_dated"];

function syncTime(value) {
  const n = Date.parse(String(value || ""));
  return Number.isFinite(n) ? n : 0;
}

function normalizeSyncFields(raw, today, now) {
  const fields = {};
  if (raw.upc !== undefined && raw.upc !== null) {
    const upc = String(raw.upc).trim();
    if (!upc || !/^\d+$/.test(upc)) throw new Error("UPC/EAN must contain digits only.");
    fields.upc = upc;
  }
  if (raw.expiration_date !== undefined) {
    fields.expiration_date = normalizeDateInput(raw.expiration_date, today);
  }
  if (raw.quantity !== undefined) fields.quantity = parseQuantity(raw.quantity);
  if (raw.location !== undefined) fields.location = normalizeLocation(raw.location);
  if (raw.entry_mode !== undefined) {
    fields.entry_mode = normalizeEntryMode(raw.entry_mode);
  }
  if (raw.thrown_away !== undefined) fields.thrown_away = parseQuantity(raw.thrown_away);
  if (raw.source_db !== undefined) fields.source_db = String(raw.source_db ?? "").trim();
  if (raw.note !== undefined) fields.note = normalizeNote(raw.note);
  if (raw.short_dated !== undefined) fields.short_dated = Number(raw.short_dated) ? 1 : 0;
  if (raw.recorded_at !== undefined) fields.recorded_at = String(raw.recorded_at ?? "").trim() || now;
  if (raw.updated_at !== undefined) fields.updated_at = String(raw.updated_at ?? "").trim() || now;
  if (fields.thrown_away !== undefined && fields.quantity !== undefined
      && fields.thrown_away > fields.quantity) {
    throw new Error(`Thrown away units cannot exceed the entry's units (${fields.quantity}).`);
  }
  return fields;
}

async function findSyncTarget(env, raw, fields) {
  const cloudId = Number.parseInt(raw.cloud_id ?? "", 10);
  const clientKey = String(raw.client_key ?? "").trim();
  const legacyId = Number.parseInt(raw.legacy_id ?? "", 10);
  let row = null;
  if (Number.isFinite(cloudId) && cloudId > 0) {
    row = await env.DB.prepare("SELECT * FROM expirations WHERE id = ?").bind(cloudId).first();
  }
  if (!row && clientKey) {
    row = await env.DB.prepare("SELECT * FROM expirations WHERE client_key = ?").bind(clientKey).first();
  }
  if (!row && clientKey && Number.isFinite(legacyId) && legacyId > 0 && fields.upc) {
    const cand = await env.DB.prepare(
      "SELECT * FROM expirations WHERE id = ? AND upc = ? AND (client_key IS NULL OR client_key = '')"
    ).bind(legacyId, fields.upc).first();
    if (cand) {
      // Legacy desktop rows seeded alongside D1 rows: only adopt when the
      // original recorded timestamp matches (never accidentally absorb a new
      // desktop row whose local id collides with an unrelated web row).
      const a = syncTime(cand.recorded_at);
      const b = syncTime(fields.recorded_at);
      const match = a && b ? a === b : String(cand.recorded_at || "") === String(fields.recorded_at || "");
      if (match) row = cand;
    }
  }
  return { row, clientKey, cloudId: Number.isFinite(cloudId) ? cloudId : 0 };
}

/**
 * Desktop <-> D1 sync endpoint (`POST /api/sync/spoilage`).
 *
 * Entries are matched by cloud_id -> client_key -> one-time legacy adoption
 * (desktop row id + UPC + recorded_at).  When base_fields is supplied, only
 * fields changed locally are considered; fields also changed on the web keep
 * the cloud value and are reported in `conflicts` while non-conflicting local
 * fields merge.  Without base_fields (legacy/first sync) the newer updated_at
 * wins.  Removed desktop entries arrive in `deleted` and are soft-deleted.
 * The response returns all active + tombstoned rows so clients can converge.
 */
export async function handleSyncSpoilage(request, env, auth = null) {
  const body = await readJson(request);
  if (!body || typeof body !== "object") return apiError("bad_request", "Invalid JSON body.", 400);
  const rawEntries = Array.isArray(body.entries) ? body.entries : [];
  const rawDeleted = Array.isArray(body.deleted) ? body.deleted : [];
  const today = todayInTZ(env.STORE_TZ);
  const actor = actorLabel(auth || {}) || "Desktop sync";
  let created = 0, updated = 0, unchanged = 0, deletedCount = 0;
  const conflicts = [];
  const errors = [];
  const touchedUpcs = new Set();

  for (const raw of rawEntries) {
    if (!raw || typeof raw !== "object") {
      errors.push({ client_key: "", error: "entry must be an object" });
      continue;
    }
    const clientKey = String(raw.client_key ?? "").trim();
    try {
      let row = null;
      let matched;
      const fields = normalizeSyncFields(raw, today, nowIso());
      matched = await findSyncTarget(env, raw, fields);
      row = matched.row;

      if (row && Number(row.deleted || 0) === 1) {
        if (raw.restore === true && clientKey && String(row.client_key || "") === clientKey) {
          // Explicit undo-restore from the desktop outbox: bring a tombstoned
          // row back with the client's snapshot instead of cloud-delete win.
          let restored = false;
          for (let attempt = 0; attempt < 3 && !restored; attempt += 1) {
            const live = await env.DB.prepare(
              "SELECT * FROM expirations WHERE id = ?"
            ).bind(Number(row.id)).first();
            if (!live) throw new Error("Entry no longer exists for restore.");
            if (Number(live.deleted || 0) === 0) { restored = true; break; }
            const qty = fields.quantity !== undefined ? fields.quantity : Number(live.quantity || 0);
            const thrown = fields.thrown_away !== undefined ? fields.thrown_away : Number(live.thrown_away || 0);
            if (thrown > qty) throw new Error(`Thrown away units cannot exceed the entry's units (${qty}).`);
            const expDate = fields.expiration_date || live.expiration_date;
            const upcVal = fields.upc || live.upc;
            if (!upcVal || !expDate) throw new Error("Restored entries need upc and expiration_date.");
            const locVal = fields.location || normalizeLocation(live.location || "backstock");
            const modeVal = normalizeEntryMode(fields.entry_mode || live.entry_mode);
            const rev = await nextRev(env);
            const now = nowIso();
            const res = await env.DB.prepare(
              `UPDATE expirations SET upc = ?, expiration_date = ?, quantity = ?,
                      source_db = ?, location = ?, entry_mode = ?, thrown_away = ?, note = ?,
                      short_dated = ?, recorded_at = ?, updated_at = ?, deleted = 0, deleted_at = '', rev = ?,
                      updated_by = ?, client_key = ?
                WHERE id = ? AND deleted = 1 AND rev = ?`
            ).bind(
              upcVal, expDate, qty,
              fields.source_db !== undefined ? fields.source_db : (live.source_db || ""),
              locVal, modeVal, thrown,
              fields.note !== undefined ? fields.note : (live.note || ""),
              fields.short_dated !== undefined ? fields.short_dated : Number(live.short_dated || 0),
              fields.recorded_at || live.recorded_at || now, now, rev,
              actor, clientKey, Number(live.id), Number(live.rev || 0),
            ).run();
            if (Number(res.meta?.changes || 0) > 0) {
              updated += 1;
              restored = true;
              break;
            }
            // Another sync touched the tombstone; re-read/retry.
          }
          if (!restored) throw new Error("Entry changed while restoring from undo.");
          touchedUpcs.add(String(upcVal || fields.upc || ""));
          continue;
        }
        // Cloud deletion wins; client will remove its local copy from `deleted`.
        unchanged += 1;
        continue;
      }

      if (!row) {
        if (!clientKey) throw new Error("New entries must include client_key.");
        if (!fields.upc || !fields.expiration_date || fields.quantity === undefined) {
          throw new Error("New entries need upc, expiration_date and quantity.");
        }
        const now = nowIso();
        const rev = await nextRev(env);
        const key = clientKey;
        const existingKey = await env.DB.prepare("SELECT id FROM expirations WHERE client_key = ?").bind(key).first();
        if (existingKey) throw new Error(`client_key ${key} already exists on another entry.`);
        await env.DB.prepare(
          `INSERT INTO expirations (upc, expiration_date, quantity, source_db, location,
                                    entry_mode, thrown_away, note, short_dated, recorded_at, updated_at, client_key,
                                    rev, deleted, created_by, updated_by, field_updates)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, '{}')`
        ).bind(
          fields.upc, fields.expiration_date, fields.quantity,
          fields.source_db ?? "", fields.location ?? "backstock",
          fields.entry_mode ?? "delivery", fields.thrown_away ?? 0,
          fields.note ?? "", fields.short_dated ?? 0,
          fields.recorded_at ?? now, now, key, rev, actor, actor
        ).run();
        touchedUpcs.add(String(fields.upc || ""));
        created += 1;
        continue;
      }

      // Existing row: determine fields to apply, with a compare-and-swap retry
      // if another edit/sync writes the row between our read and UPDATE.
      const base = raw.base_fields && typeof raw.base_fields === "object" && !Array.isArray(raw.base_fields)
        ? raw.base_fields : null;
      let done = false;
      for (let attempt = 0; attempt < 4 && !done; attempt += 1) {
        if (attempt > 0) {
          matched = await findSyncTarget(env, raw, fields);
          row = matched.row;
          if (!row) {
            errors.push({ client_key: clientKey, error: "Entry disappeared while syncing; retry." });
            done = true;
            break;
          }
          if (Number(row.deleted || 0) === 1) {
            unchanged += 1;
            done = true;
            break;
          }
        }
        const apply = {};
        const pendingConflicts = [];
        const identityKey = clientKey || row.client_key || "";
        if (base) {
          for (const field of SYNC_FIELDS) {
            if (!(field in fields)) continue;
            if (Object.prototype.hasOwnProperty.call(base, field)
                && valuesEqual(field, base[field], fields[field])) {
              continue; // local value unchanged since last sync
            }
            if (Object.prototype.hasOwnProperty.call(base, field)
                && !valuesEqual(field, base[field], row[field])) {
              pendingConflicts.push({
                client_key: identityKey || row.client_key || "", cloud_id: Number(row.id),
                field, label: fieldLabel(field),
                local_value: fields[field], cloud_value: row[field] ?? "",
              });
              continue; // keep cloud value on conflict
            }
            apply[field] = fields[field];
          }
        } else {
          const incomingTs = syncTime(fields.updated_at);
          const cloudTs = syncTime(row.updated_at);
          const localWins = incomingTs >= cloudTs;
          for (const field of SYNC_FIELDS) {
            if (!(field in fields)) continue;
            if (valuesEqual(field, row[field] ?? "", fields[field])) continue;
            if (localWins) apply[field] = fields[field];
            else {
              pendingConflicts.push({
                client_key: identityKey || row.client_key || "", cloud_id: Number(row.id),
                field, label: fieldLabel(field),
                local_value: fields[field], cloud_value: row[field] ?? "",
              });
            }
          }
        }

        const updates = {};
        for (const [field, value] of Object.entries(apply)) {
          if (!valuesEqual(field, row[field] ?? "", value)) updates[field] = value;
        }
        const nextQty = updates.quantity !== undefined ? updates.quantity : Number(row.quantity || 0);
        const nextThrown = updates.thrown_away !== undefined ? updates.thrown_away : Number(row.thrown_away || 0);
        if (nextThrown > nextQty) {
          throw new Error(`Thrown away units cannot exceed the entry's units (${nextQty}).`);
        }

        const dataKeys = Object.keys(updates);
        if (!dataKeys.length) {
          // Adopt the client key one time so subsequent lookups are stable.
          if (!row.client_key && clientKey) {
            await env.DB.prepare("UPDATE expirations SET client_key = ? WHERE id = ? AND (client_key IS NULL OR client_key = '')")
              .bind(clientKey, Number(row.id)).run();
          }
          conflicts.push(...pendingConflicts);
          unchanged += 1;
          done = true;
          break;
        }

        const now = nowIso();
        const rev = await nextRev(env);
        const changedFields = changedUpdateFields(row, updates);
        updates.updated_at = now;
        updates.updated_by = actor;
        updates.rev = rev;
        updates.field_updates = mergeFieldMeta(row.field_updates, changedFields, actor, now, rev);
        if (!row.client_key && clientKey) updates.client_key = clientKey;
        const sets = Object.keys(updates).map((k) => `${k} = ?`).join(", ");
        const res = await env.DB.prepare(
          `UPDATE expirations SET ${sets} WHERE id = ? AND deleted = 0 AND rev = ?`
        ).bind(...Object.values(updates), Number(row.id), Number(row.rev || 0)).run();
        if (Number(res.meta?.changes || 0) > 0) {
          touchedUpcs.add(String(row.upc || fields.upc || ""));
          conflicts.push(...pendingConflicts);
          updated += 1;
          done = true;
          break;
        }
      }
      if (!done) {
        errors.push({ client_key: clientKey, error: "Entry changed on another device while syncing; retry." });
      }
    } catch (err) {
      errors.push({ client_key: clientKey, error: err.message || String(err) });
    }
  }

  if (rawDeleted.length) {
    if (!(auth && auth.permissions && auth.permissions.canDeleteSpoilage)) {
      errors.push({ deleted: rawDeleted.length, error: "Your permission level cannot delete entries." });
    } else {
      for (const del of rawDeleted) {
        if (!del || typeof del !== "object") continue;
        const cloudId = Number.parseInt(del.cloud_id ?? "", 10);
        const clientKey = String(del.client_key ?? "").trim();
        let row = null;
        if (Number.isFinite(cloudId) && cloudId > 0) {
          row = await env.DB.prepare("SELECT * FROM expirations WHERE id = ?").bind(cloudId).first();
        }
        if (!row && clientKey) {
          row = await env.DB.prepare("SELECT * FROM expirations WHERE client_key = ?").bind(clientKey).first();
        }
        if (!row || Number(row.deleted || 0) === 1) continue;
        const rev = await nextRev(env);
        const hasStamp = Object.prototype.hasOwnProperty.call(del, "deleted_at");
        const delNow = hasStamp ? String(del.deleted_at || "") : nowIso();
        await env.DB.prepare(
          "UPDATE expirations SET deleted = 1, deleted_at = ?, rev = ?, updated_at = ?, updated_by = ? WHERE id = ?"
        ).bind(delNow, rev, nowIso(), actor, Number(row.id)).run();
        touchedUpcs.add(String(row.upc || ""));
        deletedCount += 1;
      }
    }
  }

  const inventory = [];
  if (body.skip_inventory_mirror !== true) {
    for (const touchedUpc of touchedUpcs) {
      if (!touchedUpc) continue;
      const parity = await syncInventoryStock(env, touchedUpc, "", auth);
      inventory.push({ upc: touchedUpc, ...parity });
    }
  }
  if (created || updated || deletedCount || conflicts.length) {
    await logActivity(env, auth, "sync-spoilage", {
      target: "spoilage",
      detail: `desktop sync: created ${created}, updated ${updated}, deleted ${deletedCount}, conflicts ${conflicts.length}`
        + (errors.length ? `, errors ${errors.length}` : ""),
    });
  }

  const activeRes = await env.DB.prepare(
    `${ENTRY_SELECT} WHERE e.deleted = 0 ORDER BY e.expiration_date ASC, e.id ASC`
  ).all();
  const deletedRes = await env.DB.prepare(
    "SELECT id, client_key, rev, updated_at, deleted_at FROM expirations WHERE deleted = 1 ORDER BY id ASC"
  ).all();

  return json({
    ok: true,
    server_time: nowIso(),
    entries: (activeRes.results || []).map(mapEntry),
    deleted: (deletedRes.results || []).map((r) => ({
      id: Number(r.id), client_key: r.client_key || "", rev: Number(r.rev || 0),
      updated_at: r.updated_at || "", deleted_at: r.deleted_at || "",
    })),
    applied: { created, updated, unchanged, deleted: deletedCount, conflicts: conflicts.length },
    conflicts,
    errors,
    inventory,
  });
}

export async function queryReport(env, today, days) {
  const end = addDaysIso(today, days);
  const res = await env.DB.prepare(
    `${ENTRY_SELECT}
     WHERE e.deleted = 0 AND e.expiration_date >= ? AND e.expiration_date <= ?
       AND (e.quantity - COALESCE(e.thrown_away, 0)) > 0
     ORDER BY e.expiration_date ASC, e.upc ASC, e.id ASC`)
    .bind(today, end).all();
  return (res.results || []).map(mapEntry);
}

export async function handleReport(env, url) {
  const today = todayInTZ(env.STORE_TZ);
  const rawDays = url.searchParams.get("days");
  const defaultDays = Number.parseInt(env.REPORT_DAYS ?? "", 10);
  const fallback = Number.isFinite(defaultDays) ? defaultDays : DEFAULT_REPORT_DAYS;
  const parsed = rawDays == null ? fallback : Number.parseInt(rawDays, 10);
  const days = Math.max(0, Math.min(30, Number.isFinite(parsed) ? parsed : fallback));
  const entries = await queryReport(env, today, days);
  const threshold = redFlagThreshold(env);
  const redFlags = redFlagItems(entries, today, threshold);
  const shortFlags = shortDateFlagItems(entries, today);
  return json({
    today, days, count: entries.length, entries,
    red_flags: redFlags, short_date_flags: shortFlags,
    red_flag_units: threshold, red_flag_days: RED_FLAG_DAYS,
  });
}

// ---------------------------------------------------------------------------
// Restore snapshots + undo history for spoilage entries
// ---------------------------------------------------------------------------

async function restoreEntrySnapshot(env, snapshot, auth) {
  const now = nowIso();
  const rev = await nextRev(env);
  const actor = actorLabel(auth);
  const id = Number(snapshot.id);
  if (!Number.isFinite(id) || id <= 0) throw new Error("Invalid entry snapshot id.");
  const fields = {
    upc: String(snapshot.upc || ""),
    expiration_date: String(snapshot.expiration_date || ""),
    quantity: Number(snapshot.quantity || 0),
    source_db: String(snapshot.source_db || ""),
    location: normalizeLocation(snapshot.location || "backstock"),
    entry_mode: normalizeEntryMode(snapshot.entry_mode === "inventory" ? "inventory"
      : (snapshot.entry_mode === "spoilage" ? "spoilage" : snapshot.entry_mode)),
    thrown_away: Number(snapshot.thrown_away || 0),
    note: normalizeNote(snapshot.note || ""),
    recorded_at: String(snapshot.recorded_at || now),
    client_key: snapshot.client_key ? String(snapshot.client_key) : null,
    created_by: String(snapshot.created_by || actor),
    field_updates: typeof snapshot.field_updates === "string"
      ? (snapshot.field_updates || "{}")
      : JSON.stringify(snapshot.field_updates && typeof snapshot.field_updates === "object" ? snapshot.field_updates : {}),
  };
  if (!fields.upc || !fields.expiration_date) throw new Error("Entry snapshot needs upc and expiration_date.");
  if (fields.thrown_away > fields.quantity) throw new Error("Thrown away units cannot exceed the entry's units.");
  const existing = await env.DB.prepare("SELECT id FROM expirations WHERE id = ?").bind(id).first();
  if (existing) {
    await env.DB.prepare(
      `UPDATE expirations SET upc = ?, expiration_date = ?, quantity = ?, source_db = ?,
              location = ?, entry_mode = ?, thrown_away = ?, note = ?, recorded_at = ?, updated_at = ?,
              deleted = 0, deleted_at = '', rev = ?, client_key = ?, created_by = ?, updated_by = ?,
              field_updates = ?
        WHERE id = ?`
    ).bind(
      fields.upc, fields.expiration_date, fields.quantity, fields.source_db,
      fields.location, fields.entry_mode, fields.thrown_away, fields.note, fields.recorded_at, now,
      rev, fields.client_key, fields.created_by, actor, fields.field_updates, id,
    ).run();
  } else {
    await env.DB.prepare(
      `INSERT INTO expirations
         (id, upc, expiration_date, quantity, source_db, location, entry_mode,
          thrown_away, note, recorded_at, updated_at, client_key, rev, deleted,
          created_by, updated_by, field_updates)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)`
    ).bind(
      id, fields.upc, fields.expiration_date, fields.quantity, fields.source_db,
      fields.location, fields.entry_mode, fields.thrown_away, fields.note, fields.recorded_at,
      now, fields.client_key, rev, fields.created_by, actor, fields.field_updates,
    ).run();
  }
  return getEntryRaw(env, id, false);
}

async function updateGroupNote(env, upc, expirationDate, note, auth) {
  const clean = normalizeNote(note);
  const actor = actorLabel(auth);
  for (let attempt = 0; attempt < 4; attempt += 1) {
    const rows = await dateRowsRaw(env, upc, expirationDate, false);
    if (!rows.length) return [];
    const rev = await nextRev(env);
    const now = nowIso();
    const stmts = [];
    for (const row of rows) {
      const fu = mergeFieldMeta(
        row.field_updates || "{}",
        changedUpdateFields(row, { note: clean }),
        actor, now, rev,
      );
      stmts.push(env.DB.prepare(
        `UPDATE expirations SET note = ?, updated_at = ?, updated_by = ?, rev = ?, field_updates = ?
          WHERE id = ? AND deleted = 0 AND rev = ?`
      ).bind(clean, now, actor, rev, fu, Number(row.id), Number(row.rev || 0)));
    }
    const results = await env.DB.batch(stmts);
    if ((results || []).every((r) => Number(r?.meta?.changes || 0) > 0)) {
      return await dateRowsRaw(env, upc, expirationDate, false);
    }
  }
  throw new Error("Entry changed on another device while saving the note; try again.");
}

function totalsFromRows(rows) {
  const out = { shelf: 0, backstock: 0, total: 0 };
  for (const row of rows || []) {
    const qty = Math.max(0, Number(row.quantity || 0) - Number(row.thrown_away || 0));
    const loc = normalizeLocation(row.location || "backstock");
    out[loc] += qty;
    out.total += qty;
  }
  return out;
}

async function entriesForUpc(env, upc) {
  const res = await env.DB.prepare(
    `${ENTRY_SELECT} WHERE e.upc = ? AND e.deleted = 0 ORDER BY e.expiration_date ASC, e.id ASC`
  ).bind(upc).all();
  return (res.results || []).map(mapEntry);
}

/** POST /api/expirations/note — shared note on a merged product/date entry. */
export async function handleSetEntryNote(request, env, auth = null) {
  if (!auth || !auth.permissions?.canWriteSpoilage) {
    return apiError("forbidden", "Your permission level cannot edit spoilage notes.", 403);
  }
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const upc = String(body.upc ?? "").trim();
  if (!upc || !/^\d+$/.test(upc)) {
    return apiError("bad_upc", "UPC/EAN must contain digits only.", 400);
  }
  const today = todayInTZ(env.STORE_TZ);
  let expDate, note;
  try {
    expDate = normalizeDateInput(body.expiration_date, today);
    note = normalizeNote(body.note);
  } catch (err) {
    return apiError("bad_input", err.message, 400);
  }
  const beforeRows = await dateRowsRaw(env, upc, expDate, false);
  if (!beforeRows.length) {
    return apiError("not_found", "No active entries for that product/expiration date.", 404);
  }
  const beforeNote = combineNotes(beforeRows.map((r) => r.note || ""));
  let afterRows = beforeRows;
  const updated = beforeNote !== note;
  if (updated) {
    afterRows = await updateGroupNote(env, upc, expDate, note, auth);
    const beforeSnaps = beforeRows.map(entrySnapshot);
    const afterSnaps = afterRows.map(entrySnapshot);
    await recordSpoilageEdit(env, {
      auth, action: "note-edit", id: `${upc}|${expDate}`,
      summary: `Note edited on UPC ${upc} (expires ${expDate}): ${historyValue(beforeNote)} → ${historyValue(note)}`,
      before: { upc, expiration_date: expDate, note: beforeNote, rows: beforeSnaps },
      after: { upc, expiration_date: expDate, note, rows: afterSnaps },
      changes: { note: { before: beforeNote, after: note } },
    });
    await logActivity(env, auth, "note-update", {
      target: upc,
      detail: `note on entry expiring ${expDate}: ${historyValue(note)}`,
    });
  }
  const resp = { ok: true, upc, expiration_date: expDate, note, updated };
  await rememberOp(env, opId, resp);
  return json(resp);
}

/** POST /api/expirations/audit-stock — admin-only quick shelf/backstock audit. */
export async function handleAuditStock(request, env, auth = null) {
  if (!auth || !auth.permissions?.canAuditStock) {
    return apiError("forbidden", "Admin permission is required to audit stock.", 403);
  }
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const upc = String(body.upc ?? "").trim();
  if (!upc || !/^\d+$/.test(upc)) {
    return apiError("bad_upc", "UPC/EAN must contain digits only.", 400);
  }
  const today = todayInTZ(env.STORE_TZ);
  let expDate, shelf, backstock;
  try {
    expDate = normalizeDateInput(body.expiration_date, today);
    shelf = parseQuantity(body.shelf);
    backstock = parseQuantity(body.backstock);
  } catch (err) {
    return apiError("bad_input", err.message, 400);
  }
  const product = await env.DB.prepare(
    "SELECT upc, title, brand, category, size, source FROM reference_products WHERE upc = ?"
  ).bind(upc).first();
  const beforeRows = stockLotsOnly(await dateRowsRaw(env, upc, expDate, false));
  const beforeSnaps = beforeRows.map(entrySnapshot);
  const beforeTotals = totalsFromRows(beforeRows);
  const groupNote = combineNotes(beforeRows.map((r) => r.note || ""));
  let sourceDb = String((product && product.source) || "");
  if (!sourceDb) {
    const withSource = beforeRows.find((r) => String(r.source_db || "").trim());
    if (withSource) sourceDb = String(withSource.source_db).trim();
  }
  const now = nowIso();
  const rev = await nextRev(env);
  const actor = actorLabel(auth);
  const targetKey = `${upc}|${expDate}`;
  const stmts = [
    env.DB.prepare(
      `UPDATE expirations SET deleted = 1, deleted_at = '', rev = ?, updated_at = ?, updated_by = ?
        WHERE upc = ? AND expiration_date = ? AND deleted = 0
          AND COALESCE(entry_mode, 'delivery') != 'spoilage'`
    ).bind(rev, now, actor, upc, expDate),
  ];
  for (const [loc, qty] of [["shelf", shelf], ["backstock", backstock]]) {
    if (qty <= 0) continue;
    stmts.push(env.DB.prepare(
      `INSERT INTO expirations (upc, expiration_date, quantity, source_db, location,
                                entry_mode, thrown_away, note, recorded_at, updated_at,
                                client_key, rev, deleted, created_by, updated_by, field_updates)
       VALUES (?, ?, ?, ?, ?, 'inventory', 0, ?, ?, ?, NULL, ?, 0, ?, ?, '{}')`
    ).bind(upc, expDate, qty, sourceDb, loc, groupNote, now, now, rev, actor, actor));
  }
  await env.DB.batch(stmts);
  const afterRows = stockLotsOnly(await dateRowsRaw(env, upc, expDate, false));
  const afterSnaps = afterRows.map(entrySnapshot);
  await recordSpoilageEdit(env, {
    auth, action: "audit-stock", id: targetKey,
    summary: `Stock audit (expires ${expDate}) · UPC ${upc} — Shelf ${beforeTotals.shelf} → ${shelf} · Backstock ${beforeTotals.backstock} → ${backstock} (total ${beforeTotals.total} → ${shelf + backstock} units)`,
    before: { upc, expiration_date: expDate, note: groupNote, rows: beforeSnaps },
    after: { upc, expiration_date: expDate, note: groupNote, rows: afterSnaps },
    changes: {
      shelf: { before: beforeTotals.shelf, after: shelf },
      backstock: { before: beforeTotals.backstock, after: backstock },
      total: { before: beforeTotals.total, after: shelf + backstock },
    },
  });
  const inventory = await syncInventoryStock(env, upc, sourceDb, auth);
  await logActivity(env, auth, "audit-stock", {
    target: upc,
    detail: `stock audit expires ${expDate}: ${(product && product.title) || upc} · Shelf ${shelf} · Backstock ${backstock} · Total ${shelf + backstock} unit(s)`,
  });
  const resp = {
    ok: true, upc, expiration_date: expDate, shelf, backstock,
    entries: await entriesForUpc(env, upc), inventory,
  };
  await rememberOp(env, opId, resp);
  return json(resp);
}

export async function handleUndoSpoilage(request, env, auth = null) {
  if (!auth || !auth.permissions?.canWriteSpoilage) {
    return apiError("forbidden", "Your permission level cannot undo spoilage changes.", 403);
  }
  const body = await readJson(request);
  if (!body || typeof body !== "object") return apiError("bad_request", "Invalid JSON body.", 400);
  const opId = opIdFrom(request, body);
  const cached = await findCachedOp(env, opId);
  if (cached) return json(cached, 200);
  const historyId = Number.parseInt(body.id, 10);
  if (!Number.isFinite(historyId) || historyId <= 0) return apiError("bad_input", "Invalid history id.", 400);
  const edit = await getHistoryRow(env, { app: "spoilage", scope: "", auth, id: historyId });
  if (!edit) {
    return apiError("not_found", "That recent edit is no longer available to undo (it may already be undone).", 404);
  }
  if (edit.action === "delete-checkin" && !auth.permissions.canDeleteSpoilage) {
    return apiError("forbidden", "Admin permission is required to restore a deleted entry.", 403);
  }
  const actor = actorLabel(auth);
  const conflict = (message) => apiError("conflict", message, 409);
  let actionTaken = "";
  let resultEntry = null;
  let resultDeleted = false;
  let undoUpc = "";

  if (edit.action === "backstock-move") {
    const before = edit.before || {};
    const after = edit.after || {};
    const upc = String(before.upc || after.upc || edit.target || "");
    if (!upc) return apiError("bad_input", "Back-stocker history is missing its UPC.", 400);
    undoUpc = upc;
    const beforeRows = Array.isArray(before.rows) ? before.rows : [];
    const afterRows = Array.isArray(after.rows) ? after.rows : [];
    let applied = false;
    for (let attempt = 0; attempt < 4 && !applied; attempt += 1) {
      const live = await activeStockRowsForUpc(env, upc);
      if (rowSignature(live) !== rowSignature(afterRows)) {
        return conflict(`Cannot undo this back-stocker move: stock for UPC ${upc} changed afterwards. Undo the newer edit(s) first.`);
      }
      const rev = await nextRev(env);
      const now = nowIso();
      const stmts = [
        env.DB.prepare(
          `UPDATE expirations SET deleted = 1, deleted_at = '', rev = ?, updated_at = ?, updated_by = ?
            WHERE upc = ? AND deleted = 0
              AND LOWER(COALESCE(entry_mode, 'delivery')) != 'spoilage'`
        ).bind(rev, now, actor, upc),
      ];
      for (const snap of beforeRows) {
        const locVal = normalizeLocation(snap.location || "backstock");
        const fu = typeof snap.field_updates === "string"
          ? (snap.field_updates || "{}")
          : JSON.stringify(snap.field_updates && typeof snap.field_updates === "object" ? snap.field_updates : {});
        stmts.push(env.DB.prepare(
          `UPDATE expirations SET upc = ?, expiration_date = ?, quantity = ?, source_db = ?,
                  location = ?, entry_mode = ?, thrown_away = ?, note = ?, recorded_at = ?, updated_at = ?,
                  deleted = 0, deleted_at = '', rev = ?, client_key = ?, created_by = ?, updated_by = ?, field_updates = ?
            WHERE id = ?`
        ).bind(
          String(snap.upc || upc), String(snap.expiration_date || ""), Number(snap.quantity || 0),
          String(snap.source_db || ""), locVal, normalizeEntryMode(snap.entry_mode), Number(snap.thrown_away || 0),
          String(snap.note || ""),
          String(snap.recorded_at || now), now, rev,
          snap.client_key ? String(snap.client_key) : null, String(snap.created_by || actor),
          actor, fu, Number(snap.id),
        ));
      }
      const results = await env.DB.batch(stmts);
      const changed = (results || []).map((r) => Number(r?.meta?.changes || 0));
      const maxKeyResults = changed.slice(1);
      const deleteOk = afterRows.length === 0 ? true : changed[0] > 0;
      if (changed.length && deleteOk
          && maxKeyResults.length === beforeRows.length
          && maxKeyResults.every((n) => n > 0)) {
        applied = true;
        actionTaken = "undo-backstock-move";
        break;
      }
    }
    if (!applied) return conflict(`Cannot undo this back-stocker move: the entries changed on another device. Reload and try again.`);
    resultEntry = await entriesForUpc(env, upc);
  } else if (edit.action === "inventory-check" || edit.action === "audit-stock") {
    const before = edit.before || {};
    const after = edit.after || {};
    const upc = String(before.upc || after.upc || edit.target || "");
    if (!upc) return apiError("bad_input", "Stock audit history is missing its UPC.", 400);
    undoUpc = upc;
    const expDate = String(before.expiration_date || after.expiration_date || "");
    const location = normalizeLocation(before.location || after.location || "backstock");
    const beforeRows = Array.isArray(before.rows) ? before.rows : [];
    const afterRows = Array.isArray(after.rows) ? after.rows : [];
    const kindLabel = edit.action === "audit-stock" ? "stock audit" : "inventory check";
    const scopeLabel = expDate ? `expires ${expDate}` : location;
    const fetchScope = async () => stockLotsOnly(expDate
      ? await dateRowsRaw(env, upc, expDate, false)
      : await locationRowsRaw(env, upc, location, false));
    const current = await fetchScope();
    if (rowSignature(current) !== rowSignature(afterRows)) {
      return conflict(`Cannot undo this ${kindLabel}: stock for UPC ${upc} (${scopeLabel}) changed afterwards. Undo the newer edit(s) first.`);
    }
    let applied = false;
    for (let attempt = 0; attempt < 3 && !applied; attempt += 1) {
      const live = await fetchScope();
      if (rowSignature(live) !== rowSignature(afterRows)) {
        return conflict(`Cannot undo this ${kindLabel}: stock for UPC ${upc} (${scopeLabel}) changed meanwhile.`);
      }
      const rev = await nextRev(env);
      const now = nowIso();
      const stmts = [];
      stmts.push(expDate
        ? env.DB.prepare(
          `UPDATE expirations SET deleted = 1, deleted_at = '', rev = ?, updated_at = ?, updated_by = ?
            WHERE upc = ? AND expiration_date = ? AND deleted = 0
              AND COALESCE(entry_mode, 'delivery') != 'spoilage'`
        ).bind(rev, now, actor, upc, expDate)
        : env.DB.prepare(
          `UPDATE expirations SET deleted = 1, deleted_at = '', rev = ?, updated_at = ?, updated_by = ?
            WHERE upc = ? AND deleted = 0
              AND COALESCE(entry_mode, 'delivery') != 'spoilage'
              AND (location = ? OR (location = '' AND ? = 'backstock'))`
        ).bind(rev, now, actor, upc, location, location));
      for (const snap of beforeRows) {
        const locVal = normalizeLocation(snap.location || location);
        const modeVal = normalizeEntryMode(snap.entry_mode);
        const fu = typeof snap.field_updates === "string"
          ? (snap.field_updates || "{}")
          : JSON.stringify(snap.field_updates && typeof snap.field_updates === "object" ? snap.field_updates : {});
        stmts.push(env.DB.prepare(
          `UPDATE expirations SET upc = ?, expiration_date = ?, quantity = ?, source_db = ?,
                  location = ?, entry_mode = ?, thrown_away = ?, note = ?, recorded_at = ?, updated_at = ?,
                  deleted = 0, deleted_at = '', rev = ?, client_key = ?, created_by = ?, updated_by = ?, field_updates = ?
            WHERE id = ?`
        ).bind(
          String(snap.upc || upc), String(snap.expiration_date || ""), Number(snap.quantity || 0),
          String(snap.source_db || ""), locVal, modeVal, Number(snap.thrown_away || 0),
          String(snap.note || ""),
          String(snap.recorded_at || now), now, rev,
          snap.client_key ? String(snap.client_key) : null, String(snap.created_by || actor),
          actor, fu, Number(snap.id),
        ));
      }
      const results = await env.DB.batch(stmts);
      const changed = (results || []).map((r) => Number(r?.meta?.changes || 0));
      const maxKeyResults = changed.slice(1);
      const deleteOk = afterRows.length === 0 ? true : changed[0] > 0;
      if (changed.length && deleteOk
          && maxKeyResults.length === beforeRows.length
          && maxKeyResults.every((n) => n > 0)) {
        applied = true;
        actionTaken = edit.action === "audit-stock" ? "undo-audit-stock" : "undo-inventory-check";
        break;
      }
    }
    if (!applied) return conflict(`Cannot undo this ${kindLabel}: the entries changed on another device. Reload and try again.`);
    resultEntry = await entriesForUpc(env, upc);
  } else if (edit.action === "note-edit") {
    const before = edit.before || {};
    const after = edit.after || {};
    const upc = String(before.upc || after.upc || "");
    const expDate = String(before.expiration_date || after.expiration_date || "");
    if (!upc || !expDate) return apiError("bad_input", "Note edit history is missing its entry key.", 400);
    undoUpc = upc;
    const beforeNote = normalizeNote(before.note ?? "");
    const afterNote = normalizeNote(after.note ?? "");
    const currentRows = await dateRowsRaw(env, upc, expDate, false);
    const currentNote = combineNotes(currentRows.map((r) => r.note || ""));
    if (currentNote !== afterNote) {
      return conflict(`Cannot undo this note edit: the note is now ${historyValue(currentNote)} (was ${historyValue(afterNote)}). Undo the newer edit(s) first.`);
    }
    await updateGroupNote(env, upc, expDate, beforeNote, auth);
    actionTaken = "undo-note-edit";
    resultEntry = await entriesForUpc(env, upc);
  } else if (!edit.before) {
    // Undo adding a delivery entry: soft-delete the entry.
    const after = edit.after || {};
    undoUpc = String(after.upc || "");
    const id = Number(after.id || edit.target);
    const current = await getEntryRaw(env, id, false);
    if (!current) return conflict(`Cannot undo this addition: entry #${id} is no longer active. Undo the newer change first.`);
    const conflicts = [];
    for (const field of HISTORY_ENTRY_FIELDS) {
      if (!(field in after)) continue;
      if (!valuesEqual(field, current[field], after[field])) {
        conflicts.push(`${fieldLabel(field)} is now ${historyValue(current[field])} (was ${historyValue(after[field])})`);
      }
    }
    if (conflicts.length) {
      return conflict(`Cannot undo this addition: ${conflicts.slice(0, 4).join("; ")} changed later. Undo the newer edit(s) first.`);
    }
    let applied = false;
    for (let attempt = 0; attempt < 3 && !applied; attempt += 1) {
      const fresh = await getEntryRaw(env, id, false);
      if (!fresh) return conflict(`Cannot undo this addition: entry #${id} changed meanwhile.`);
      const rev = await nextRev(env);
      const undoNow = nowIso();
      const res = await env.DB.prepare(
        "UPDATE expirations SET deleted = 1, deleted_at = ?, rev = ?, updated_at = ?, updated_by = ? WHERE id = ? AND deleted = 0 AND rev = ?"
      ).bind(undoNow, rev, undoNow, actor, id, Number(fresh.rev || 0)).run();
      if (Number(res.meta?.changes || 0) > 0) applied = true;
    }
    if (!applied) return conflict(`Cannot undo this addition: entry #${id} changed on another device. Reload and try again.`);
    actionTaken = "undo-add-checkin";
    resultEntry = null;
    resultDeleted = true;
  } else if (!edit.after) {
    // Undo a deletion: restore the full prior snapshot.
    const before = edit.before;
    undoUpc = String(before.upc || "");
    const raw = await env.DB.prepare(
      "SELECT id, deleted FROM expirations WHERE id = ?"
    ).bind(Number(before.id)).first();
    if (raw && Number(raw.deleted || 0) === 0) {
      return conflict(`Cannot undo this deletion: entry #${before.id} already exists. Undo the newer addition first.`);
    }
    await restoreEntrySnapshot(env, before, auth);
    actionTaken = "undo-delete-checkin";
    resultEntry = await getEntry(env, before.id);
  } else {
    const changes = edit.changes && typeof edit.changes === "object" ? edit.changes : {};
    const fields = Object.keys(changes).filter((f) =>
      ["expiration_date", "quantity", "location", "thrown_away", "note"].includes(f));
    if (!fields.length) return apiError("bad_input", "This history entry has no reversible field changes.", 400);
    const id = Number(edit.target);
    let applied = false;
    for (let attempt = 0; attempt < 4 && !applied; attempt += 1) {
      const current = await getEntryRaw(env, id, false);
      if (!current) {
        return conflict(`Cannot undo this edit: entry #${id} is no longer active. Undo the newer deletion first.`);
      }
      undoUpc = String(current.upc || undoUpc);
      const conflicts = [];
      for (const field of fields) {
        const c = changes[field] || {};
        const after = Object.prototype.hasOwnProperty.call(c, "after") ? c.after : current[field];
        if (!valuesEqual(field, current[field], after)) {
          conflicts.push(`${fieldLabel(field)} is now ${historyValue(current[field])} (was ${historyValue(after)})`);
        }
      }
      if (conflicts.length) {
        return conflict(`Cannot undo this edit: ${conflicts.slice(0, 4).join("; ")} changed later. Undo the newer edit(s) first.`);
      }
      const dataUpdates = {};
      for (const field of fields) {
        const c = changes[field] || {};
        const before = Object.prototype.hasOwnProperty.call(c, "before") ? c.before : null;
        const restoreValue = field === "location" ? normalizeLocation(before) : before;
        if (!valuesEqual(field, current[field], restoreValue ?? "")) dataUpdates[field] = restoreValue;
      }
      const nextQty = dataUpdates.quantity !== undefined ? Number(dataUpdates.quantity) : Number(current.quantity || 0);
      const nextThrown = dataUpdates.thrown_away !== undefined ? Number(dataUpdates.thrown_away) : Number(current.thrown_away || 0);
      if (nextThrown > nextQty) {
        return conflict(`Cannot undo this edit: restoring would set thrown-away units (${nextThrown}) above the entry's units (${nextQty}).`);
      }
      if (!Object.keys(dataUpdates).length) {
        resultEntry = await getEntry(env, id);
        actionTaken = edit.action === "throw-away" ? "undo-throw-away" : "undo-edit-checkin";
        applied = true;
        break;
      }
      const now = nowIso();
      const rev = await nextRev(env);
      const changedFields = changedUpdateFields(current, dataUpdates);
      const write = {
        ...dataUpdates,
        updated_at: now,
        updated_by: actor,
        rev,
        field_updates: mergeFieldMeta(current.field_updates, changedFields, actor, now, rev),
      };
      const sets = Object.keys(write).map((k) => `${k} = ?`).join(", ");
      const res = await env.DB.prepare(
        `UPDATE expirations SET ${sets} WHERE id = ? AND deleted = 0 AND rev = ?`
      ).bind(...Object.values(write), id, Number(current.rev || 0)).run();
      if (Number(res.meta?.changes || 0) > 0) {
        resultEntry = await getEntry(env, id);
        actionTaken = edit.action === "throw-away" ? "undo-throw-away" : "undo-edit-checkin";
        applied = true;
        break;
      }
    }
    if (!applied) return conflict(`Cannot undo this edit: entry #${id} changed on another device. Reload and try again.`);
  }

  if (!undoUpc && resultEntry && !Array.isArray(resultEntry)) {
    undoUpc = String(resultEntry.upc || "");
  }
  const undoSource = resultEntry && !Array.isArray(resultEntry)
    ? (resultEntry.source_db || "") : "";
  const inventory = undoUpc && edit.action !== "backstock-move"
    ? await syncInventoryStock(env, undoUpc, undoSource, auth) : null;
  await deleteHistoryRow(env, edit.id);
  await logActivity(env, auth, actionTaken, {
    target: edit.target || "",
    detail: `undid ${edit.action} #${edit.id}: ${edit.summary || edit.action}`,
  });
  const resp = {
    ok: true, undone: true, history_id: edit.id, action: edit.action,
    action_taken: actionTaken, summary: edit.summary || "",
    entry: Array.isArray(resultEntry) ? null : resultEntry,
    entries: Array.isArray(resultEntry) ? resultEntry : undefined,
    deleted: resultDeleted || !resultEntry,
    inventory,
  };
  await rememberOp(env, opId, resp);
  return json(resp);
}
