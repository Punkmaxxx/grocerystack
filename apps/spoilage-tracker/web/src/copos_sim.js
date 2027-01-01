// CoPOS web simulator API handlers (cloud D1 store + read-only app source).
import { json, apiError, readJson, nowIso, todayInTZ, MAX_QTY } from "./util.js";
import {
  ITEM_KEYS, ITEM_DEFAULTS, cleanText, cleanDescription, parseNumber, yn,
  parseDateIso, formatDateUs, flagYes, categoryCodeFor, categoryDescription,
  guessRandomWeight, canonicalCode, displayUpc, ITEM_COLUMNS, CATEGORY_COLUMNS,
  PRICING_COLUMNS, MOVEMENT_COLUMNS, DAILY_MOVEMENT_COLUMNS, TLOG_LAYOUTS, writeTableText,
  sanitizeCell, ITEM_PREAMBLE, CATEGORY_PREAMBLE,
  pluCrossCheckCandidates,
} from "../public/co-pos/lib/format.js";
import { loadAppCatalogItems, findAppItem } from "./copos_app_source.js";
import { reconcileCatalogs, reconcileText } from "../public/co-pos/lib/reconcile.js";
import { logActivity, actorLabel } from "./users.js";

// D1 table has every item template column except old_code (matches desktop DB).
export const SIM_ITEM_COLS = ITEM_KEYS.filter((k) => k !== "old_code");
const NUM_FIELDS = new Set([
  "unit_cost", "margin", "unit_srp", "case_cost", "case_retail", "qty_case",
  "single_item_price", "member_price", "bottle_deposit", "tare_weight", "expiry_days",
  "qty_received", "sale_price", "sale_cost", "member_sale_price", "qty_on_hand",
  "reorder_level", "ideal_level", "sales_6mo",
]);
const DATE_FIELDS = new Set(["sale_starts", "sale_ends", "member_sale_starts", "member_sale_ends", "date_added", "date_last_sold"]);
const BOOL_FIELDS = new Set([
  "food_item", "random_weight", "ebt_eligible", "discountable", "taxable", "shelf_tags",
  "hotlist", "out_of_stock", "active", "sale_with_member_disc", "sale_members_only",
  "member_sale_with_disc", "green_local", "green_regional", "green_organic", "green_free_range",
  "green_fair_trade", "green_p6", "green_independent", "green_non_gmo", "basics", "custom",
]);

function canWrite(auth) { return Boolean(auth && auth.permissions && auth.permissions.canWriteInventory); }
function canAdmin(auth) { return Boolean(auth && auth.permissions && (auth.permissions.canManageDatabases || auth.permissions.canDeleteInventory)); }

export async function nextCoposRev(env) {
  const row = await env.COPOS_DB.prepare(
    "UPDATE copos_meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'rev' RETURNING value"
  ).first();
  if (row) return Number(row.value || 1);
  await env.COPOS_DB.prepare(
    "INSERT INTO copos_meta (key, value) VALUES ('rev', '1') ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1"
  ).run();
  const row2 = await env.COPOS_DB.prepare("SELECT value FROM copos_meta WHERE key='rev'").first();
  return Number(row2?.value || 1);
}

async function getCoposMeta(env) {
  const res = await env.COPOS_DB.prepare("SELECT key, value FROM copos_meta").all();
  return Object.fromEntries((res.results || []).map((r) => [r.key, r.value]));
}

function coerceValue(key, raw, { snapshot = false, templateOnly = false } = {}) {
  if (raw === undefined) return undefined;
  if (key === "code") return cleanText(raw).replace(/^'/, "");
  if (raw === null || raw === undefined) {
    if (templateOnly) return undefined;
    return NUM_FIELDS.has(key) ? null : "";
  }
  if (templateOnly && cleanText(raw) === "") return undefined;
  if (key === "item_int") {
    const n = parseNumber(raw);
    return n !== null ? Math.trunc(n) : null;
  }
  if (NUM_FIELDS.has(key)) return parseNumber(raw);
  if (DATE_FIELDS.has(key)) return parseDateIso(raw);
  if (BOOL_FIELDS.has(key)) {
    const s = cleanText(raw);
    if (snapshot) return s;
    if (!s) return templateOnly ? undefined : "";
    if (key === "taxable") {
      const up = s.toUpperCase();
      if (up === "Y" || up === "N") return up;
      if (/^Y\d+$/.test(up)) return up;
      return yn(s, "");
    }
    return yn(s, "");
  }
  return cleanText(raw);
}

/** Coerce supplied fields for normal edit/save (blanks clear fields when supplied). */
export function normalizeItemData(data, { snapshot = false, templateOnly = false } = {}) {
  const out = {};
  for (const key of SIM_ITEM_COLS) {
    if (!(key in data)) continue;
    const v = coerceValue(key, data[key], { snapshot, templateOnly });
    if (v !== undefined) out[key] = v;
  }
  return out;
}

const SIM_DB_BATCH = 80;

function batchChanges(result, index = 0) {
  const item = Array.isArray(result) ? result[index] : result;
  return Number(item?.meta?.changes ?? item?.changes ?? 0);
}

function validMonth(raw) {
  return /^\d{4}-(0[1-9]|1[0-2])$/.test(String(raw || ""));
}

export function standardCodeCandidates(rawCode) {
  const raw = cleanText(rawCode).replace(/^'/, "");
  if (!raw) return [];
  const candidates = new Set([raw]);
  if (/^\d+$/.test(raw)) {
    const stripped = raw.replace(/^0+/, "");
    for (const n of [8, 12, 13, 14]) {
      if (raw.length >= n) candidates.add(raw.slice(-n));
    }
    if (raw.length === 12) candidates.add("0" + raw);
    if (raw.length === 13 && raw.startsWith("0")) candidates.add(raw.slice(1));
    if (stripped && stripped.length >= 1 && stripped.length <= 7) candidates.add("." + stripped);
  }
  return [...candidates];
}

export function codeCandidates(rawCode) {
  const out = standardCodeCandidates(rawCode);
  for (const c of pluCrossCheckCandidates(rawCode)) {
    if (!out.includes(c)) out.push(c);
  }
  return out;
}

async function findCoposRow(env, rawCode) {
  const candidates = codeCandidates(rawCode);
  if (!candidates.length) return null;
  for (const code of candidates) {
    const row = await env.COPOS_DB.prepare("SELECT * FROM copos_items WHERE code = ?").bind(code).first();
    if (row) return row;
  }
  // Case-insensitive raw code fallback
  return env.COPOS_DB.prepare("SELECT * FROM copos_items WHERE code = ? COLLATE NOCASE").bind(candidates[0]).first();
}

/** Resolve many raw item codes in one/few batched queries instead of per-line lookups. */
async function findCoposRows(env, rawCodes) {
  const wanted = [...new Set((rawCodes || []).map((c) => cleanText(c).replace(/^'/, "")).filter(Boolean))];
  const candidateSets = new Map();
  const allCodes = new Set();
  for (const raw of wanted) {
    const candidates = codeCandidates(raw);
    candidateSets.set(raw, candidates);
    for (const c of candidates) allCodes.add(c);
  }
  const byCode = new Map();
  const list = [...allCodes];
  for (let i = 0; i < list.length; i += 80) {
    const chunk = list.slice(i, i + 80);
    const rs = await env.COPOS_DB.prepare(
      `SELECT * FROM copos_items WHERE code IN (${chunk.map(() => "?").join(",")})`
    ).bind(...chunk).all();
    for (const r of rs.results || []) byCode.set(r.code, r);
  }
  const resolved = new Map();
  const unresolved = [];
  for (const raw of wanted) {
    let row = null;
    for (const code of candidateSets.get(raw) || []) {
      if (byCode.has(code)) { row = byCode.get(code); break; }
    }
    if (row) resolved.set(raw, row);
    else unresolved.push(raw);
  }
  for (const raw of unresolved) {
    const row = await env.COPOS_DB.prepare("SELECT * FROM copos_items WHERE code = ? COLLATE NOCASE").bind(raw).first();
    if (row) resolved.set(raw, row);
  }
  return resolved;
}

function sortKeyValue(value, numeric) {
  if (numeric) {
    const n = parseNumber(value);
    return n === null ? [1, 0] : [0, n];
  }
  return [0, String(value ?? "").toLowerCase()];
}

function appSortItems(items, sortCol, desc) {
  const numeric = ["dept", "cost", "srp", "qoh", "item_int"].includes(sortCol);
  const getter = {
    code: (r) => r.code, description: (r) => r.description, dept: (r) => r.department,
    category: (r) => r.category_code, brand: (r) => r.brand_display || r.brand_code,
    cost: (r) => r.unit_cost, srp: (r) => r.unit_srp, qoh: (r) => r.qty_on_hand,
    active: (r) => r.active, item_int: (r) => r.item_int, src: (r) => r.source_db,
  }[sortCol] || ((r) => r.code);
  const non = [];
  const blank = [];
  for (const r of items) {
    const v = getter(r);
    if (v === null || v === undefined || (typeof v === "string" && !v.trim())) blank.push(r);
    else non.push([sortKeyValue(v, numeric), r]);
  }
  non.sort((a, b) => {
    const av = a[0], bv = b[0];
    let cmp = av[0] !== bv[0] ? av[0] - bv[0] : (numeric ? av[1] - bv[1] : av[1].localeCompare(bv[1]));
    return desc ? -cmp : cmp;
  });
  return [...non.map((p) => p[1]), ...blank];
}

function matchesSearch(item, q) {
  if (!q) return true;
  const needle = q.toLowerCase();
  return ["code", "description", "brand_code", "brand_display", "vendor_sku", "category_code", "category_display", "vendor_code", "source_db"]
    .some((k) => String(item[k] ?? "").toLowerCase().includes(needle));
}

const SORT_SQL = {
  code: "code COLLATE NOCASE", description: "description COLLATE NOCASE",
  dept: "CAST(department AS REAL)", category: "category_code COLLATE NOCASE",
  brand: "COALESCE(NULLIF(brand_code,''),'') COLLATE NOCASE",
  cost: "unit_cost", srp: "unit_srp", qoh: "qty_on_hand",
  active: "active COLLATE NOCASE", item_int: "item_int", src: "'CoPOS'",
};

export async function handleSimState(env) {
  const [meta, counts, cats, locs, sales, appRow] = await Promise.all([
    getCoposMeta(env),
    env.COPOS_DB.prepare(
      `SELECT COUNT(*) AS total,
              SUM(CASE WHEN active <> 'N' THEN 1 ELSE 0 END) AS active,
              SUM(CASE WHEN qty_on_hand IS NOT NULL THEN 1 ELSE 0 END) AS tracked,
              SUM(CASE WHEN qty_on_hand < 0 THEN 1 ELSE 0 END) AS negative
         FROM copos_items`
    ).first(),
    env.COPOS_DB.prepare("SELECT COUNT(*) AS n FROM copos_categories").first(),
    env.COPOS_DB.prepare("SELECT COUNT(*) AS n FROM copos_locations").first(),
    env.COPOS_DB.prepare("SELECT COUNT(*) AS n FROM copos_sales_headers").first(),
    env.DB.prepare(
      `SELECT COUNT(*) AS n, COUNT(DISTINCT CASE WHEN TRIM(COALESCE(p.category,'')) <> '' THEN p.category END) AS cats,
              COUNT(DISTINCT p.db_slug) AS dbs
         FROM inventory_products p JOIN inventory_databases d ON d.slug = p.db_slug
        WHERE p.deleted = 0 AND d.deleted = 0`
    ).first(),
  ]);
  return json({
    ok: true, meta, rev: Number(meta.rev || 1),
    counts: {
      items: Number(counts?.total || 0), active: Number(counts?.active || 0),
      tracked: Number(counts?.tracked || 0), negative: Number(counts?.negative || 0),
      categories: Number(cats?.n || 0), locations: Number(locs?.n || 0),
      sales: Number(sales?.n || 0),
    },
    app: {
      items: Number(appRow?.n || 0), categories: Number(appRow?.cats || 0),
      databases: Number(appRow?.dbs || 0),
    },
  });
}

export async function handleSimItems(env, url) {
  const source = url.searchParams.get("source") === "app" ? "app" : "copos";
  const search = cleanText(url.searchParams.get("search") || "");
  const sort = url.searchParams.get("sort") || "code";
  const desc = (url.searchParams.get("dir") || "asc").toLowerCase() === "desc";
  const limit = Math.min(500, Math.max(1, Number(url.searchParams.get("limit") || 100) || 100));
  const offset = Math.max(0, Number(url.searchParams.get("offset") || 0) || 0);
  if (source === "app") {
    const app = await loadAppCatalogItems(env);
    let items = app.items.filter((it) => matchesSearch(it, search));
    items = appSortItems(items, sort, desc);
    return json({
      source, read_only: true, total: items.length, offset, limit,
      items: items.slice(offset, offset + limit),
      meta: { databases: app.databases, raw_count: app.raw_count },
    });
  }
  const where = [];
  const params = [];
  if (search) {
    const likeCols = ["code", "description", "brand_code", "vendor_sku", "category_code", "vendor_code"];
    where.push("(" + likeCols.map((c) => `instr(lower(${c}), lower(?)) > 0`).join(" OR ") + ")");
    for (let i = 0; i < likeCols.length; i += 1) params.push(search);
  }
  const whereSql = where.length ? " WHERE " + where.join(" AND ") : "";
  const expr = SORT_SQL[sort] || SORT_SQL.code;
  const dirSql = desc ? "DESC" : "ASC";
  const orderSql = ` ORDER BY (CASE WHEN ${expr} IS NULL OR ${expr} = '' THEN 1 ELSE 0 END) ASC, ${expr} ${dirSql}, code COLLATE NOCASE ASC`;
  const totalRow = await env.COPOS_DB.prepare(`SELECT COUNT(*) AS n FROM copos_items${whereSql}`).bind(...params).first();
  const res = await env.COPOS_DB.prepare(
    `SELECT * FROM copos_items${whereSql}${orderSql} LIMIT ? OFFSET ?`
  ).bind(...params, limit, offset).all();
  return json({
    source, read_only: false, total: Number(totalRow?.n || 0), offset, limit,
    items: (res.results || []).map((r) => ({ ...r, source_kind: "copos" })),
  });
}

export async function handleSimItemGet(env, url, code) {
  const source = url.searchParams.get("source") === "app" ? "app" : "copos";
  const rawCode = cleanText(code).replace(/^'/, "");
  if (source === "app") {
    const app = await loadAppCatalogItems(env);
    const item = findAppItem(app.items, rawCode);
    if (!item) return apiError("not_found", `Item ${rawCode} not found in app database.`, 404);
    return json({ source, read_only: true, item });
  }
  const row = await findCoposRow(env, rawCode);
  if (!row) return apiError("not_found", `Item ${rawCode} not found.`, 404);
  return json({ source, read_only: false, item: { ...row, source_kind: "copos" } });
}

export async function handleSimItemSave(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot edit the CoPOS database.", 403);
  const body = await readJson(request);
  if (!body || typeof body !== "object" || Array.isArray(body)) return apiError("bad_request", "Invalid JSON body.", 400);
  const data = body.data && typeof body.data === "object" && !Array.isArray(body.data) ? body.data : body;
  const original = cleanText(body.original_code ?? "").replace(/^'/, "") || cleanText(data.original_code ?? "").replace(/^'/, "");
  const rec = normalizeItemData(data);
  const existing = original ? await findCoposRow(env, original) : null;
  if (original && !existing) return apiError("not_found", `Item ${original} not found.`, 404);
  const suppliedCode = cleanText(rec.code ?? data.code ?? "").replace(/^'/, "");
  const code = suppliedCode || (existing ? existing.code : "");
  if (!code) return apiError("bad_input", "Item code (UPC/PLU) is required.", 400);
  const hasDescription = Object.prototype.hasOwnProperty.call(data, "description");
  if (!existing) {
    if (!cleanText(data.description ?? "")) return apiError("bad_input", "Description is required.", 400);
    rec.description = cleanDescription(data.description);
  } else if (hasDescription) {
    if (!cleanText(data.description ?? "")) return apiError("bad_input", "Description is required.", 400);
    rec.description = cleanDescription(data.description);
  } else {
    delete rec.description;
  }
  rec.code = code;
  const now = nowIso();
  if (existing && code !== existing.code) {
    const dup = await env.COPOS_DB.prepare("SELECT code FROM copos_items WHERE code = ?").bind(code).first();
    if (dup) return apiError("duplicate", `Item code ${code} already exists.`, 409);
  }
  if (!existing) {
    const dup = await env.COPOS_DB.prepare("SELECT code FROM copos_items WHERE code = ?").bind(code).first();
    if (dup) return apiError("duplicate", `Item code ${code} already exists.`, 409);
  }
  if (existing && code !== existing.code) {
    const rev = await nextCoposRev(env);
    const fields = { ...rec };
    const sets = Object.keys(fields).map((k) => `${k} = ?`);
    await env.COPOS_DB.batch([
      env.COPOS_DB.prepare(`UPDATE copos_items SET ${sets.join(", ")}, updated_at = ?, rev = ? WHERE code = ?`)
        .bind(...Object.values(fields), now, rev, existing.code),
      env.COPOS_DB.prepare("UPDATE copos_sales_lines SET item_code = ? WHERE item_code = ?").bind(code, existing.code),
      env.COPOS_DB.prepare("UPDATE copos_counts SET code = ? WHERE code = ?").bind(code, existing.code),
    ]);
    await logActivity(env, auth, "copos-edit-item", { target: code, detail: `renamed and saved item ${existing.code} -> ${code}` });
    const item = await env.COPOS_DB.prepare("SELECT * FROM copos_items WHERE code = ?").bind(code).first();
    return json({ ok: true, created: false, item });
  }
  if (existing) {
    const fields = { ...rec };
    delete fields.created_at;
    const keys = Object.keys(fields);
    if (!keys.length) {
      const item = await env.COPOS_DB.prepare("SELECT * FROM copos_items WHERE code = ?").bind(existing.code).first();
      return json({ ok: true, created: false, item });
    }
    const sets = keys.map((k) => `${k} = ?`);
    const rev = await nextCoposRev(env);
    await env.COPOS_DB.prepare(
      `UPDATE copos_items SET ${sets.join(", ")}, updated_at = ?, rev = ? WHERE code = ?`
    ).bind(...Object.values(fields), now, rev, existing.code).run();
    await logActivity(env, auth, "copos-edit-item", { target: existing.code, detail: `saved item ${existing.code}` });
    const item = await env.COPOS_DB.prepare("SELECT * FROM copos_items WHERE code = ?").bind(existing.code).first();
    return json({ ok: true, created: false, item });
  }
  // New item: defaults then supplied fields
  const rev = await nextCoposRev(env);
  const vals = {};
  for (const key of SIM_ITEM_COLS) {
    if (key in rec) vals[key] = rec[key];
    else if (key in ITEM_DEFAULTS) vals[key] = ITEM_DEFAULTS[key];
    else if (NUM_FIELDS.has(key)) vals[key] = null;
    else vals[key] = "";
  }
  vals.description = cleanDescription(rec.description);
  if (!vals.active) vals.active = "Y";
  if (!vals.food_item) vals.food_item = "Y";
  if (!vals.item_units) vals.item_units = "EA";
  if (!vals.department) vals.department = "1";
  if (!vals.date_added) vals.date_added = todayInTZ(env.STORE_TZ || "America/New_York");
  if (vals.item_int === undefined || vals.item_int === null) {
    const m = await env.COPOS_DB.prepare("SELECT COALESCE(MAX(item_int), 0) AS m FROM copos_items").first();
    vals.item_int = Number(m?.m || 0) + 1;
  }
  vals.created_at = now;
  vals.updated_at = now;
  const cols = ["code", ...Object.keys(vals), "rev"];
  const params = [code, ...Object.values(vals), rev];
  await env.COPOS_DB.prepare(
    `INSERT INTO copos_items(${cols.join(", ")}) VALUES(${cols.map(() => "?").join(", ")})`
  ).bind(...params).run();
  await logActivity(env, auth, "copos-add-item", { target: code, detail: `added item ${code} — ${vals.description}` });
  const item = await env.COPOS_DB.prepare("SELECT * FROM copos_items WHERE code = ?").bind(code).first();
  return json({ ok: true, created: true, item }, 201);
}

export async function handleSimItemDelete(env, auth, code) {
  if (!canAdmin(auth)) return apiError("forbidden", "Admin permission is required to delete items.", 403);
  const rawCode = cleanText(code).replace(/^'/, "");
  const row = await findCoposRow(env, rawCode);
  if (!row) return apiError("not_found", `Item ${rawCode} not found.`, 404);
  const used = await env.COPOS_DB.prepare("SELECT COUNT(*) AS n FROM copos_sales_lines WHERE item_code = ?").bind(row.code).first();
  if (Number(used?.n || 0) > 0) {
    return apiError("conflict", `Item ${row.code} has sales history — inactivate it or keep it instead of deleting.`, 409);
  }
  const result = await env.COPOS_DB.batch([
    env.COPOS_DB.prepare("DELETE FROM copos_items WHERE code = ? AND rev = ?").bind(row.code, Number(row.rev || 0)),
    env.COPOS_DB.prepare(
      "DELETE FROM copos_counts WHERE code = ? AND NOT EXISTS (SELECT 1 FROM copos_items WHERE code = ?)"
    ).bind(row.code, row.code),
  ]);
  if (batchChanges(result, 0) < 1) {
    return apiError("conflict", `Item ${row.code} was changed by someone else — reload and try again.`, 409);
  }
  const rev = await nextCoposRev(env);
  await logActivity(env, auth, "copos-delete-item", { target: row.code, detail: `deleted item ${row.code}` });
  return json({ ok: true, deleted: row.code, rev });
}

export async function handleSimCategories(env, url) {
  const source = url.searchParams.get("source") === "app" ? "app" : "copos";
  if (source === "app") {
    const app = await loadAppCatalogItems(env);
    return json({ source, read_only: true, categories: app.categories });
  }
  const res = await env.COPOS_DB.prepare("SELECT * FROM copos_categories ORDER BY code COLLATE NOCASE").all();
  return json({ source, read_only: false, categories: res.results || [] });
}

export async function handleSimCategorySave(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot edit CoPOS categories.", 403);
  const body = await readJson(request);
  if (!body || typeof body !== "object" || Array.isArray(body)) return apiError("bad_request", "Invalid JSON body.", 400);
  const data = body.data && typeof body.data === "object" && !Array.isArray(body.data) ? body.data : body;
  const original = cleanText(body.original_code ?? "").replace(/^'/, "") || cleanText(data.original_code ?? "").replace(/^'/, "");
  const existing = original ? await env.COPOS_DB.prepare("SELECT * FROM copos_categories WHERE code = ?").bind(original).first() : null;
  if (original && !existing) return apiError("not_found", `Category ${original} not found.`, 404);
  const has = (k) => Object.prototype.hasOwnProperty.call(data, k);
  const code = cleanText(has("code") ? data.code : (existing ? existing.code : original)).replace(/^'/, "").slice(0, 8);
  if (!code) return apiError("bad_input", "Category code is required (max 8 chars).", 400);
  const desc = has("description") ? cleanText(data.description).slice(0, 30) : (existing?.description ?? "");
  const food = has("food_item") ? yn(data.food_item, "Y") : (existing?.food_item || "Y");
  const rw = has("random_weight") ? yn(data.random_weight, "N") : (existing?.random_weight || "N");
  const marginRaw = has("margin") ? data.margin : existing?.margin;
  const margin = marginRaw === null || marginRaw === undefined || String(marginRaw).trim() === ""
    ? null : parseNumber(marginRaw);
  const now = nowIso();
  if (!existing) {
    const dup = await env.COPOS_DB.prepare("SELECT code FROM copos_categories WHERE code = ?").bind(code).first();
    if (dup) return apiError("duplicate", `Category code ${code} already exists.`, 409);
    const rev = await nextCoposRev(env);
    const meta = await getCoposMeta(env);
    let nextInt = Number(meta.next_category_int || 1) || 1;
    const maxRow = await env.COPOS_DB.prepare("SELECT COALESCE(MAX(category_int), 0) AS m FROM copos_categories").first();
    nextInt = Math.max(nextInt, Number(maxRow?.m || 0) + 1);
    await env.COPOS_DB.batch([
      env.COPOS_DB.prepare(
        `INSERT INTO copos_categories(code, description, food_item, random_weight, margin, category_int, updated_at, rev)
         VALUES(?,?,?,?,?,?,?,?)`
      ).bind(code, desc, food, rw, margin, nextInt, now, rev),
      env.COPOS_DB.prepare("UPDATE copos_meta SET value = ? WHERE key = 'next_category_int'").bind(String(nextInt + 1)),
    ]);
    await logActivity(env, auth, "copos-add-category", { target: code, detail: `added category ${code}` });
    const row = await env.COPOS_DB.prepare("SELECT * FROM copos_categories WHERE code = ?").bind(code).first();
    return json({ ok: true, created: true, category: row }, 201);
  }
  if (code !== existing.code) {
    const dup = await env.COPOS_DB.prepare("SELECT code FROM copos_categories WHERE code = ?").bind(code).first();
    if (dup) return apiError("duplicate", `Category code ${code} already exists.`, 409);
  }
  const rev = await nextCoposRev(env);
  if (code !== existing.code) {
    await env.COPOS_DB.batch([
      env.COPOS_DB.prepare(
        `UPDATE copos_categories SET code=?, description=?, food_item=?, random_weight=?, margin=?, updated_at=?, rev=? WHERE code=?`
      ).bind(code, desc, food, rw, margin, now, rev, existing.code),
      env.COPOS_DB.prepare("UPDATE copos_items SET category_code = ? WHERE category_code = ?").bind(code, existing.code),
    ]);
  } else {
    await env.COPOS_DB.prepare(
      `UPDATE copos_categories SET description=?, food_item=?, random_weight=?, margin=?, updated_at=?, rev=? WHERE code=?`
    ).bind(desc, food, rw, margin, now, rev, code).run();
  }
  await logActivity(env, auth, "copos-edit-category", { target: code, detail: `saved category ${code}` });
  const row = await env.COPOS_DB.prepare("SELECT * FROM copos_categories WHERE code = ?").bind(code).first();
  return json({ ok: true, created: false, category: row });
}

export async function handleSimCategoryDelete(env, auth, code) {
  if (!canAdmin(auth)) return apiError("forbidden", "Admin permission is required to delete categories.", 403);
  const key = cleanText(code);
  const row = await env.COPOS_DB.prepare("SELECT * FROM copos_categories WHERE code = ?").bind(key).first();
  if (!row) return apiError("not_found", `Category ${key} not found.`, 404);
  const used = await env.COPOS_DB.prepare("SELECT COUNT(*) AS n FROM copos_items WHERE category_code = ?").bind(key).first();
  if (Number(used?.n || 0) > 0) {
    return apiError("conflict", `Category ${key} is still used by ${Number(used.n)} item(s) — change those items first.`, 409);
  }
  const result = await env.COPOS_DB.prepare("DELETE FROM copos_categories WHERE code = ?").bind(key).run();
  if (Number(result?.meta?.changes || 0) < 1) return apiError("not_found", `Category ${key} not found.`, 404);
  const rev = await nextCoposRev(env);
  await logActivity(env, auth, "copos-delete-category", { target: key, detail: `deleted category ${key}` });
  return json({ ok: true, deleted: key, rev });
}

export async function handleSimLocations(env, url) {
  if (url?.searchParams?.get("source") === "app") {
    return json({ source: "app", read_only: true, locations: [] });
  }
  const res = await env.COPOS_DB.prepare("SELECT * FROM copos_locations ORDER BY location_code COLLATE NOCASE").all();
  return json({ source: "copos", read_only: false, locations: res.results || [] });
}

export async function handleSimLocationSave(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot edit locations.", 403);
  const body = await readJson(request);
  if (!body || typeof body !== "object" || Array.isArray(body)) return apiError("bad_request", "Invalid JSON body.", 400);
  const data = body.data && typeof body.data === "object" && !Array.isArray(body.data) ? body.data : body;
  const original = cleanText(body.original_code ?? "").replace(/^'/, "") || cleanText(data.original_code ?? "").replace(/^'/, "");
  const existing = original ? await env.COPOS_DB.prepare("SELECT * FROM copos_locations WHERE location_code = ?").bind(original).first() : null;
  if (original && !existing) return apiError("not_found", `Location ${original} not found.`, 404);
  const has = (k) => Object.prototype.hasOwnProperty.call(data, k);
  const rawCode = has("location_code") ? data.location_code : (has("code") ? data.code : (existing ? existing.location_code : original));
  const code = cleanText(rawCode);
  if (!code) return apiError("bad_input", "Location code is required.", 400);
  const desc = has("description") ? cleanText(data.description) : (existing?.description ?? "");
  const feetRaw = has("linear_feet") ? data.linear_feet : existing?.linear_feet;
  const feet = feetRaw === null || feetRaw === undefined || String(feetRaw).trim() === ""
    ? null : parseNumber(feetRaw);
  const now = nowIso();
  if (!existing) {
    const dup = await env.COPOS_DB.prepare("SELECT location_code FROM copos_locations WHERE location_code = ?").bind(code).first();
    if (dup) return apiError("duplicate", `Location ${code} already exists.`, 409);
    const rev = await nextCoposRev(env);
    await env.COPOS_DB.prepare(
      "INSERT INTO copos_locations(location_code, description, linear_feet, updated_at, rev) VALUES(?,?,?,?,?)"
    ).bind(code, desc, feet, now, rev).run();
    await logActivity(env, auth, "copos-add-location", { target: code, detail: `added location ${code}` });
    const row = await env.COPOS_DB.prepare("SELECT * FROM copos_locations WHERE location_code = ?").bind(code).first();
    return json({ ok: true, created: true, location: row }, 201);
  }
  if (code !== existing.location_code) {
    const dup = await env.COPOS_DB.prepare("SELECT location_code FROM copos_locations WHERE location_code = ?").bind(code).first();
    if (dup) return apiError("duplicate", `Location ${code} already exists.`, 409);
  }
  const rev = await nextCoposRev(env);
  if (code !== existing.location_code) {
    await env.COPOS_DB.batch([
      env.COPOS_DB.prepare(
        "UPDATE copos_locations SET location_code=?, description=?, linear_feet=?, updated_at=?, rev=? WHERE location_code=?"
      ).bind(code, desc, feet, now, rev, existing.location_code),
      env.COPOS_DB.prepare("UPDATE copos_items SET location = ? WHERE location = ?").bind(code, existing.location_code),
    ]);
  } else {
    await env.COPOS_DB.prepare(
      "UPDATE copos_locations SET description=?, linear_feet=?, updated_at=?, rev=? WHERE location_code=?"
    ).bind(desc, feet, now, rev, code).run();
  }
  await logActivity(env, auth, "copos-edit-location", { target: code, detail: `saved location ${code}` });
  const row = await env.COPOS_DB.prepare("SELECT * FROM copos_locations WHERE location_code = ?").bind(code).first();
  return json({ ok: true, created: false, location: row });
}

export async function handleSimLocationDelete(env, auth, code) {
  if (!canAdmin(auth)) return apiError("forbidden", "Admin permission is required to delete locations.", 403);
  const key = cleanText(code);
  const row = await env.COPOS_DB.prepare("SELECT * FROM copos_locations WHERE location_code = ?").bind(key).first();
  if (!row) return apiError("not_found", `Location ${key} not found.`, 404);
  const used = await env.COPOS_DB.prepare("SELECT COUNT(*) AS n FROM copos_items WHERE location = ?").bind(key).first();
  if (Number(used?.n || 0) > 0) {
    return apiError("conflict", `Location ${key} is used by ${Number(used.n)} item(s) — clear those items first.`, 409);
  }
  const result = await env.COPOS_DB.prepare("DELETE FROM copos_locations WHERE location_code = ?").bind(key).run();
  if (Number(result?.meta?.changes || 0) < 1) return apiError("not_found", `Location ${key} not found.`, 404);
  const rev = await nextCoposRev(env);
  await logActivity(env, auth, "copos-delete-location", { target: key, detail: `deleted location ${key}` });
  return json({ ok: true, deleted: key, rev });
}

export async function handleSimMetaSave(request, env, auth) {
  if (!canAdmin(auth)) return apiError("forbidden", "Admin permission is required to edit store constants.", 403);
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const updates = {};
  for (const key of ["store_name", "tax_rate", "member_discount_rate"]) {
    if (!(key in body)) continue;
    const val = cleanText(body[key]);
    if (key === "store_name") {
      if (!val) return apiError("bad_input", "Store name is required.", 400);
      updates.store_name = val.slice(0, 80);
    } else {
      const n = parseNumber(val);
      if (n === null || n < 0 || n > 100) return apiError("bad_input", "Tax and member discount rates must be 0–100.", 400);
      updates[key] = String(n);
    }
  }
  if (!Object.keys(updates).length) return apiError("bad_input", "Nothing to update.", 400);
  const stmts = Object.entries(updates).map(([key, val]) =>
    env.COPOS_DB.prepare("INSERT INTO copos_meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value").bind(key, val));
  await env.COPOS_DB.batch(stmts);
  await logActivity(env, auth, "copos-settings", { target: "meta", detail: `updated ${Object.keys(updates).join(", ")}` });
  return json({ ok: true, meta: await getCoposMeta(env) });
}

// ---------------------------------------------------------------------------
// Inventory counts
// ---------------------------------------------------------------------------
export async function handleSimCount(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot enter inventory counts.", 403);
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const row = await findCoposRow(env, body.code);
  if (!row) return apiError("not_found", `Item ${cleanText(body.code)} not found.`, 404);
  const qty = parseNumber(body.qty);
  if (qty === null || qty < 0) return apiError("bad_input", "Counted quantity must be a nonnegative number.", 400);
  if (qty > MAX_QTY) return apiError("bad_input", "Counted quantity is out of range.", 400);
  const month = validMonth(body.month) ? body.month
    : todayInTZ(env.STORE_TZ || "America/New_York").slice(0, 7);
  const now = nowIso();
  const rev = await nextCoposRev(env);
  await env.COPOS_DB.batch([
    env.COPOS_DB.prepare("UPDATE copos_items SET qty_on_hand = ?, updated_at = ?, rev = ? WHERE code = ?")
      .bind(qty, now, rev, row.code),
    env.COPOS_DB.prepare(
      `INSERT INTO copos_counts(count_month, code, qty, description, imported_at)
       VALUES(?,?,?,?,?) ON CONFLICT(count_month, code) DO UPDATE SET qty = excluded.qty,
         description = excluded.description, imported_at = excluded.imported_at`
    ).bind(month, row.code, qty, row.description || "", now),
  ]);
  await logActivity(env, auth, "copos-count", { target: row.code, detail: `set ${row.code} count ${qty} (${month})` });
  return json({ ok: true, code: row.code, description: row.description, qty_on_hand: qty, count_month: month, rev });
}

export async function handleSimCountsList(env, url) {
  const month = cleanText(url.searchParams.get("month") || "");
  const sql = month
    ? "SELECT * FROM copos_counts WHERE count_month = ? ORDER BY imported_at DESC, code LIMIT 500"
    : "SELECT * FROM copos_counts ORDER BY imported_at DESC, code LIMIT 500";
  const res = month
    ? await env.COPOS_DB.prepare(sql).bind(month).all()
    : await env.COPOS_DB.prepare(sql).all();
  return json({ month, counts: res.results || [] });
}

// ---------------------------------------------------------------------------
// Register sales / returns
// ---------------------------------------------------------------------------
function round2(n) { return Math.round((Number(n) + Number.EPSILON) * 100) / 100; }

function activeSalePrice(item, onDate) {
  const srp = parseNumber(item.unit_srp);
  const sp = parseNumber(item.sale_price);
  if (sp === null || sp === 0) return [srp, false];
  const starts = parseDateIso(item.sale_starts || "");
  const ends = parseDateIso(item.sale_ends || "");
  const inWindow = (!starts || onDate >= starts) && (!ends || onDate <= ends);
  if (inWindow) return [sp, true];
  return [srp, false];
}

export async function handleSimSale(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot ring sales.", 403);
  const body = await readJson(request);
  if (!body || typeof body !== "object") return apiError("bad_request", "Invalid JSON body.", 400);
  const txnType = body.txn_type === "R" ? "R" : "S";
  const rawLines = Array.isArray(body.lines) ? body.lines : [];
  if (!rawLines.length) return apiError("bad_input", "Cannot ring an empty sale.", 400);
  if (rawLines.length > 200) return apiError("bad_input", "Too many lines in one sale (max 200).", 400);
  const meta = await getCoposMeta(env);
  const taxRate = (parseNumber(meta.tax_rate) ?? 7.0) / 100;
  const memberRate = (parseNumber(meta.member_discount_rate) ?? 10.0) / 100;
  const saleDate = parseDateIso(body.sale_date || "") || todayInTZ(env.STORE_TZ || "America/New_York");
  const now = nowIso();
  const registerNo = cleanText(body.register_no || "1").slice(0, 20) || "1";
  const memberNo = cleanText(body.member_no || "").slice(0, 60);
  const tender = cleanText(body.tender || "cash").toLowerCase() === "card" ? "card" : "cash";
  const rawCodes = [];
  for (const raw of rawLines) {
    const code = cleanText(raw?.code ?? "").replace(/^'/, "");
    if (!code) return apiError("bad_input", "Sale line missing item code.", 400);
    rawCodes.push(code);
  }
  const itemMap = await findCoposRows(env, rawCodes);
  const parsed = [];
  for (const raw of rawLines) {
    const code = cleanText(raw.code ?? "").replace(/^'/, "");
    const qty = parseNumber(raw.qty ?? 1);
    if (qty === null || qty <= 0 || qty > MAX_QTY) return apiError("bad_input", `Invalid quantity for ${code}.`, 400);
    const item = itemMap.get(code) || null;
    if (!item || (txnType === "S" && String(item.active || "").toUpperCase() === "N")) {
      return apiError("not_found", `Unknown or inactive item code: ${code}`, 404);
    }
    const regularPrice = parseNumber(item.unit_srp);
    const override = parseNumber(raw.price);
    let price, basePrice, usedSale = false;
    if (txnType === "R") {
      price = override !== null ? override : regularPrice;
      basePrice = regularPrice;
    } else {
      const [activePrice, wasSale] = activeSalePrice(item, saleDate);
      basePrice = regularPrice ?? activePrice;
      price = override !== null ? override : activePrice;
      usedSale = override === null && wasSale;
    }
    if (price === null || price <= 0) return apiError("bad_input", `Item ${item.code} has no sellable price.`, 400);
    parsed.push({ item, qty: Number(qty), price: Number(price), basePrice: Number(basePrice ?? price), usedSale });
  }
  let txnNo = 0;
  for (let attempt = 0; attempt < 4; attempt += 1) {
    const maxRow = await env.COPOS_DB.prepare(
      "SELECT COALESCE(MAX(txn_no), 0) AS m FROM copos_sales_headers WHERE txn_type = ? AND sale_date = ?"
    ).bind(txnType, saleDate).first();
    txnNo = Number(maxRow?.m || 0) + 1;
    let grossPreTax = 0, totalDiscount = 0, totalTax = 0, totalCogs = 0, units = 0;
    const computed = [];
    parsed.forEach((pl, idx) => {
      const ext = round2(pl.price * pl.qty);
      let discount = 0;
      if (txnType === "S" && memberNo && memberRate > 0 && flagYes(pl.item.discountable)) {
        discount = round2(ext * memberRate);
      }
      const tax = flagYes(pl.item.taxable) ? round2((ext - discount) * taxRate) : 0;
      const cost = Number(pl.item.unit_cost || 0);
      const cogs = round2(cost * pl.qty);
      const gp = round2(ext - discount - cogs);
      grossPreTax += ext; totalDiscount += discount; totalTax += tax; totalCogs += cogs; units += pl.qty;
      computed.push({ lineNo: idx + 1, ...pl, ext, discount, tax, cogs, gp });
    });
    const grossSale = round2(grossPreTax + totalTax);
    const totalSale = round2(grossSale - totalDiscount);
    const netSale = round2(totalSale - totalTax);
    const grossProfit = round2(netSale - totalCogs);
    const itemsCount = Math.round(units);
    const headerStmt = env.COPOS_DB.prepare(
      `INSERT INTO copos_sales_headers(txn_type, sale_date, txn_no, register_no, cashier, member_no,
         member_internal, gross_sale, total_discount, total_sale, sales_tax, net_sale, items_count,
         cogs, gross_profit, void_flag, tender, sale_time, return_method, seconds_to_ring, created_at)
       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`
    ).bind(
      txnType, saleDate, txnNo, registerNo, actorLabel(auth), memberNo, "",
      grossSale, totalDiscount, totalSale, round2(totalTax), netSale, itemsCount, round2(totalCogs),
      grossProfit, "", tender, now.slice(11, 19), txnType === "R" ? 1 : null, 0, now
    );
    const lineStmts = computed.map((c) => env.COPOS_DB.prepare(
      `INSERT INTO copos_sales_lines(txn_type, sale_date, txn_no, line_no, register_no, item_code,
         item_int, qty, price_used, base_price, extension, sales_tax, cogs, gross_profit, discount,
         sale_indicator, department, category_code, food_item, random_weight, units_of_sale)
       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`
    ).bind(
      txnType, saleDate, txnNo, c.lineNo, registerNo, c.item.code, c.item.item_int ?? null,
      c.qty, c.price, c.basePrice, c.ext, c.tax, c.cogs, c.gp, c.discount,
      c.usedSale ? "Y" : "", c.item.department || "", c.item.category_code || "",
      c.item.food_item || "Y", c.item.random_weight || "N", c.item.item_units || "EA"
    ));
    try {
      await env.COPOS_DB.batch([headerStmt, ...lineStmts]);
    } catch (err) {
      const msg = String(err?.message || err || "");
      const retryable = /UNIQUE constraint failed|copos_sales_headers|SQLITE_BUSY|database is locked/i.test(msg);
      if (attempt === 3 || !retryable) throw err;
      continue;
    }
    let rev = null;
    try { rev = await nextCoposRev(env); } catch (_) { /* sale is committed; do not retry and duplicate it */ }
    await logActivity(env, auth, txnType === "R" ? "copos-return" : "copos-sale", {
      target: `${txnType}-${saleDate}-${txnNo}`,
      detail: `${txnType === "R" ? "Return" : "Sale"} ${txnType} #${txnNo}: total ${totalSale.toFixed(2)} (${computed.length} lines)`,
    });
    return json({
      ok: true, txn_type: txnType, sale_date: saleDate, sale_no: txnNo, register_no: registerNo,
      cashier: actorLabel(auth), member_no: memberNo, tender, gross_sale: grossSale,
      total_discount: round2(totalDiscount), total_sale: totalSale, sales_tax: round2(totalTax),
      net_sale: netSale, cogs: round2(totalCogs), gross_profit: grossProfit, items_count: itemsCount,
      rev,
      lines: computed.map((c) => ({
        item_code: c.item.code, description: c.item.description, qty: c.qty, price: c.price,
        extension: c.ext, discount: c.discount, tax: c.tax, used_sale_price: c.usedSale,
      })),
    }, 201);
  }
  return apiError("conflict", "Could not allocate a sale number; please retry.", 409);
}

// ---------------------------------------------------------------------------
// Reports
// ---------------------------------------------------------------------------
export async function handleSimReport(env, url) {
  const kind = url.searchParams.get("kind") || "recap";
  const source = url.searchParams.get("source") === "app" ? "app" : "copos";
  const today = todayInTZ(env.STORE_TZ || "America/New_York");
  const from = parseDateIso(url.searchParams.get("from") || "") || today;
  const to = parseDateIso(url.searchParams.get("to") || "") || today;
  if (kind === "reconcile") {
    const app = await loadAppCatalogItems(env);
    const rs = await env.COPOS_DB.prepare("SELECT * FROM copos_items ORDER BY code COLLATE NOCASE").all();
    const result = reconcileCatalogs(app.items, rs.results || []);
    return json({ kind, source, from, to, summary: result.summary, rows: result.rows,
      text: reconcileText(result), app_only: result.app_only, copos_only: result.copos_only,
      movers: result.movers });
  }
  if (source === "app" && kind !== "valuation" && kind !== "missing-cost" && kind !== "on-sale") {
    return json({ kind, source, from, to, empty: true, rows: [], totals: {},
      message: "App database mode is read-only and has no sales history." });
  }
  if (kind === "missing-cost" || kind === "on-sale") {
    let items;
    if (source === "app") {
      const app = await loadAppCatalogItems(env);
      items = app.items;
    } else {
      const rs = await env.COPOS_DB.prepare(
        "SELECT * FROM copos_items WHERE COALESCE(active,'Y') != 'N' ORDER BY code COLLATE NOCASE"
      ).all();
      items = rs.results || [];
    }
    if (kind === "missing-cost") {
      const rows = items
        .filter((r) => r.unit_cost === null || r.unit_cost === undefined || r.unit_cost === "" || Number(r.unit_cost) <= 0)
        .map((r) => ({
          item_code: r.code, description: r.description || "",
          category_code: r.category_code || "",
          unit_srp: round2(r.unit_srp || 0),
        }));
      return json({ kind, source, from, to, rows });
    }
    const onDate = from || todayInTZ(env.STORE_TZ || "America/New_York");
    const rows = items
      .filter((r) => r.sale_price !== null && r.sale_price !== undefined && Number(r.sale_price) > 0)
      .map((r) => {
        const starts = parseDateIso(r.sale_starts || "");
        const ends = parseDateIso(r.sale_ends || "");
        const inWindow = (!starts || onDate >= starts) && (!ends || onDate <= ends);
        return {
          item_code: r.code, description: r.description || "",
          unit_srp: round2(r.unit_srp || 0), sale_price: round2(r.sale_price || 0),
          sale_starts: starts, sale_ends: ends, active_sale: inWindow ? "YES" : "no",
        };
      });
    return json({ kind, source, from: onDate, to: onDate, rows });
  }
  if (kind === "valuation") {
    if (source === "app") {
      const app = await loadAppCatalogItems(env);
      const items = app.items;
      const tracked = items.filter((i) => i.qty_on_hand !== null && i.qty_on_hand !== undefined);
      const valCost = tracked.reduce((a, i) => a + Number(i.qty_on_hand || 0) * Number(i.unit_cost || 0), 0);
      const valRetail = tracked.reduce((a, i) => a + Number(i.qty_on_hand || 0) * Number(i.unit_srp || 0), 0);
      return json({
        kind, source, from, to,
        summary: {
          items: items.length, active: items.filter((i) => i.active !== "N").length,
          inactive: items.filter((i) => i.active === "N").length,
          tracked: tracked.length, untracked: items.length - tracked.length,
          negative: tracked.filter((i) => i.qty_on_hand < 0).length,
          categories: app.categories.length,
          total_qty: round2(tracked.reduce((a, i) => a + Number(i.qty_on_hand || 0), 0)),
          cost_value: round2(valCost), retail_value: round2(valRetail),
        },
        rows: [],
      });
    }
    const row = await env.COPOS_DB.prepare(
      `SELECT COUNT(*) AS items,
              SUM(CASE WHEN active = 'N' THEN 1 ELSE 0 END) AS inactive,
              SUM(CASE WHEN qty_on_hand IS NOT NULL THEN 1 ELSE 0 END) AS tracked,
              SUM(CASE WHEN qty_on_hand < 0 THEN 1 ELSE 0 END) AS negative,
              SUM(CASE WHEN qty_on_hand IS NOT NULL THEN COALESCE(qty_on_hand,0) ELSE 0 END) AS total_qty,
              SUM(CASE WHEN qty_on_hand IS NOT NULL THEN COALESCE(qty_on_hand,0) * COALESCE(unit_cost,0) ELSE 0 END) AS cost_value,
              SUM(CASE WHEN qty_on_hand IS NOT NULL THEN COALESCE(qty_on_hand,0) * COALESCE(unit_srp,0) ELSE 0 END) AS retail_value
         FROM copos_items`
    ).first();
    const cats = await env.COPOS_DB.prepare("SELECT COUNT(*) AS n FROM copos_categories").first();
    const items = Number(row?.items || 0);
    return json({
      kind, source, from, to,
      summary: {
        items, active: items - Number(row?.inactive || 0), inactive: Number(row?.inactive || 0),
        tracked: Number(row?.tracked || 0), untracked: items - Number(row?.tracked || 0),
        negative: Number(row?.negative || 0), categories: Number(cats?.n || 0),
        total_qty: round2(row?.total_qty || 0), cost_value: round2(row?.cost_value || 0),
        retail_value: round2(row?.retail_value || 0),
      },
      rows: [],
    });
  }
  if (kind === "recap") {
    const res = await env.COPOS_DB.prepare(
      `SELECT sale_date,
              SUM(CASE WHEN txn_type = 'S' THEN 1 ELSE 0 END) AS sales_count,
              SUM(CASE WHEN txn_type = 'R' THEN 1 ELSE 0 END) AS returns_count,
              SUM(CASE WHEN txn_type = 'S' THEN gross_sale ELSE 0 END) AS gross_sale,
              SUM(CASE WHEN txn_type = 'S' THEN total_discount ELSE 0 END) AS total_discount,
              SUM(CASE WHEN txn_type = 'S' THEN total_sale ELSE 0 END) AS total_sale,
              SUM(CASE WHEN txn_type = 'S' THEN sales_tax ELSE 0 END) AS sales_tax,
              SUM(CASE WHEN txn_type = 'S' THEN net_sale ELSE 0 END) AS net_sale,
              SUM(CASE WHEN txn_type = 'S' THEN cogs ELSE 0 END) AS cogs,
              SUM(CASE WHEN txn_type = 'S' THEN gross_profit ELSE 0 END) AS gross_profit,
              SUM(CASE WHEN txn_type = 'S' THEN items_count ELSE 0 END) AS items_count,
              SUM(CASE WHEN txn_type = 'R' THEN total_sale ELSE 0 END) AS return_total,
              SUM(CASE WHEN txn_type = 'R' THEN sales_tax ELSE 0 END) AS return_tax,
              SUM(CASE WHEN txn_type = 'R' THEN net_sale ELSE 0 END) AS return_net,
              SUM(CASE WHEN txn_type = 'R' THEN cogs ELSE 0 END) AS return_cogs,
              SUM(CASE WHEN txn_type = 'R' THEN gross_profit ELSE 0 END) AS return_gross_profit
         FROM copos_sales_headers
        WHERE sale_date >= ? AND sale_date <= ? AND COALESCE(void_flag,'') NOT IN ('V','Y')
        GROUP BY sale_date ORDER BY sale_date`
    ).bind(from, to).all();
    const rows = (res.results || []).map((r) => ({
      sale_date: r.sale_date, sales_count: Number(r.sales_count || 0), returns_count: Number(r.returns_count || 0),
      gross_sale: round2(r.gross_sale || 0), total_discount: round2(r.total_discount || 0),
      total_sale: round2(r.total_sale || 0), sales_tax: round2(r.sales_tax || 0),
      net_sale: round2(r.net_sale || 0), cogs: round2(r.cogs || 0),
      gross_profit: round2(r.gross_profit || 0), items_count: Number(r.items_count || 0),
      return_total: round2(r.return_total || 0), return_tax: round2(r.return_tax || 0),
      return_net: round2(r.return_net || 0), return_cogs: round2(r.return_cogs || 0),
      return_gross_profit: round2(r.return_gross_profit || 0),
    }));
    const totals = rows.reduce((a, r) => {
      for (const k of ["sales_count", "returns_count", "gross_sale", "total_discount", "total_sale",
        "sales_tax", "net_sale", "cogs", "gross_profit", "items_count", "return_total",
        "return_tax", "return_net", "return_cogs", "return_gross_profit"]) a[k] = round2((a[k] || 0) + r[k]);
      return a;
    }, {});
    totals.net_sales_less_returns = round2((totals.net_sale || 0) - (totals.return_net || 0));
    totals.gross_profit_less_returns = round2((totals.gross_profit || 0) - (totals.return_gross_profit || 0));
    return json({ kind, source, from, to, rows, totals });
  }
  if (kind === "dept") {
    const res = await env.COPOS_DB.prepare(
      `SELECT COALESCE(l.department,'') AS department,
              SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END) AS qty,
              SUM(CASE WHEN l.txn_type='S' THEN l.extension - l.discount ELSE -(l.extension - l.discount) END) AS extension,
              SUM(CASE WHEN l.txn_type='S' THEN l.sales_tax ELSE -l.sales_tax END) AS sales_tax,
              SUM(CASE WHEN l.txn_type='S' THEN l.cogs ELSE -l.cogs END) AS cogs,
              SUM(CASE WHEN l.txn_type='S' THEN l.gross_profit ELSE -l.gross_profit END) AS gross_profit
         FROM copos_sales_lines l
         JOIN copos_sales_headers h ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date
              AND h.txn_no=l.txn_no AND h.register_no=l.register_no
        WHERE l.sale_date >= ? AND l.sale_date <= ? AND COALESCE(h.void_flag,'') NOT IN ('V','Y')
        GROUP BY l.department ORDER BY extension DESC`
    ).bind(from, to).all();
    const rows = (res.results || []).map((r) => ({
      department: r.department || "(none)", qty: round2(r.qty || 0), extension: round2(r.extension || 0),
      sales_tax: round2(r.sales_tax || 0), cogs: round2(r.cogs || 0), gross_profit: round2(r.gross_profit || 0),
    }));
    return json({ kind, source, from, to, rows });
  }
  if (kind === "top") {
    const res = await env.COPOS_DB.prepare(
      `SELECT l.item_code, COALESCE(i.description,'') AS description,
              SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END) AS qty,
              SUM(CASE WHEN l.txn_type='S' THEN l.extension - l.discount ELSE -(l.extension - l.discount) END) AS extension
         FROM copos_sales_lines l
         LEFT JOIN copos_items i ON i.code = l.item_code
         JOIN copos_sales_headers h ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date
              AND h.txn_no=l.txn_no AND h.register_no=l.register_no
        WHERE l.sale_date >= ? AND l.sale_date <= ? AND COALESCE(h.void_flag,'') NOT IN ('V','Y')
        GROUP BY l.item_code ORDER BY extension DESC LIMIT 25`
    ).bind(from, to).all();
    const rows = (res.results || []).map((r) => ({
      item_code: r.item_code, description: r.description || "", qty: round2(r.qty || 0),
      extension: round2(r.extension || 0),
    }));
    return json({ kind, source, from, to, rows });
  }
  if (kind === "returns") {
    const res = await env.COPOS_DB.prepare(
      `SELECT l.sale_date, l.txn_no, l.item_code, COALESCE(i.description,'') AS description,
              l.qty, l.price_used, l.extension
         FROM copos_sales_lines l LEFT JOIN copos_items i ON i.code = l.item_code
        WHERE l.txn_type='R' AND l.sale_date >= ? AND l.sale_date <= ?
        ORDER BY l.sale_date, l.txn_no, l.line_no LIMIT 2000`
    ).bind(from, to).all();
    const rows = (res.results || []).map((r) => ({
      sale_date: r.sale_date, txn_no: r.txn_no, item_code: r.item_code,
      description: r.description || "", qty: round2(r.qty || 0),
      price_used: round2(r.price_used || 0), extension: round2(r.extension || 0),
    }));
    return json({ kind, source, from, to, rows });
  }
  if (kind === "daily") {
    const res = await env.COPOS_DB.prepare(
      `SELECT l.item_code,
              COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END), 0) AS qty,
              COALESCE(MAX(l.sale_date), '') AS last_date
         FROM copos_sales_lines l
         JOIN copos_sales_headers h ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date
              AND h.txn_no=l.txn_no AND h.register_no=l.register_no
        WHERE l.sale_date >= ? AND l.sale_date <= ? AND COALESCE(h.void_flag,'') NOT IN ('V','Y')
        GROUP BY l.item_code ORDER BY l.item_code COLLATE NOCASE`
    ).bind(from, to).all();
    const itemsRes = await env.COPOS_DB.prepare("SELECT * FROM copos_items ORDER BY code COLLATE NOCASE").all();
    const byCode = new Map((itemsRes.results || []).map((r) => [r.code, r]));
    const rows = [];
    for (const st of res.results || []) {
      const qty = Number(st.qty || 0);
      if (Math.abs(qty) < 1e-9) continue;
      const item = byCode.get(st.item_code);
      if (!item) continue;
      const cost = Number(item.unit_cost || 0), srp = Number(item.unit_srp || 0);
      const totalSrp = qty * srp, cogs = qty * cost, gp = totalSrp - cogs;
      rows.push({
        item_code: item.code, description: item.description || "",
        category_code: item.category_code || "", department: item.department || "",
        qty_sold: round2(qty), qty_spoiled: 0,
        unit_srp: round2(srp), unit_cost: round2(cost),
        total_srp: round2(totalSrp), total_cogs: round2(cogs), gross_profit: round2(gp),
        last_sold_on: st.last_date || "",
      });
    }
    return json({ kind, source, from, to, rows,
      summary: { items: rows.length, qty_sold: round2(rows.reduce((a, r) => a + r.qty_sold, 0)) } });
  }
  if (kind === "movement") {
    const anchor = to || todayInTZ(env.STORE_TZ || "America/New_York");
    const shift = (days) => {
      const d = new Date(`${anchor}T12:00:00Z`);
      d.setUTCDate(d.getUTCDate() - days);
      return d.toISOString().slice(0, 10);
    };
    const cut180 = shift(183), cut90 = shift(92), cut30 = shift(30);
    const statsRes = await env.COPOS_DB.prepare(
      `SELECT l.item_code,
              COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END), 0) AS all_qty,
              COALESCE(MAX(l.sale_date), '') AS all_last,
              COALESCE(SUM(CASE WHEN l.sale_date >= ? THEN
                  CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END ELSE 0 END), 0) AS s6,
              COALESCE(SUM(CASE WHEN l.sale_date >= ? THEN
                  CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END ELSE 0 END), 0) AS s3,
              COALESCE(SUM(CASE WHEN l.sale_date >= ? THEN
                  CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END ELSE 0 END), 0) AS s30,
              COALESCE(MAX(CASE WHEN l.sale_date >= ? THEN l.sale_date ELSE '' END), '') AS last6
         FROM copos_sales_lines l
         JOIN copos_sales_headers h ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date
              AND h.txn_no=l.txn_no AND h.register_no=l.register_no
        WHERE COALESCE(h.void_flag,'') != 'Y'
        GROUP BY l.item_code`
    ).bind(cut180, cut90, cut30, cut180).all();
    const stats = new Map((statsRes.results || []).map((r) => [r.item_code, r]));
    const itemsRes = await env.COPOS_DB.prepare(
      "SELECT * FROM copos_items ORDER BY code COLLATE NOCASE"
    ).all();
    const rows = (itemsRes.results || []).map((r) => {
      const st = stats.get(r.code);
      const s6 = Number(st?.s6 || 0), s3 = Number(st?.s3 || 0), s30 = Number(st?.s30 || 0);
      const last = st ? (st.last6 || st.all_last || "") : "";
      const cost = Number(r.unit_cost || 0), srp = Number(r.unit_srp || 0);
      const revenue = s6 * srp, cogs = s6 * cost, gp = revenue - cogs;
      const achieved = revenue ? gp / revenue * 100 : 0;
      let applied = r.margin;
      if (applied === null || applied === undefined) {
        applied = srp ? (srp - cost) / srp * 100 : 0;
      }
      return {
        item_code: r.code, description: r.description || "",
        department: r.department || "", category: r.category_code || "",
        brand: r.brand_code || "", vendor: r.vendor_code || "",
        cost: round2(cost), srp: round2(srp), cogs: round2(cogs), gross_profit: round2(gp),
        achieved_margin: Math.round(achieved * 10) / 10,
        applied_margin: Math.round(Number(applied || 0) * 10) / 10,
        date_added: r.date_added || "", date_last_sold: last || "",
        sold_6mo: round2(s6), sold_3mo: round2(s3), sold_30d: round2(s30),
        inactive: String(r.active || "").toUpperCase() === "N" ? "Y" : "",
      };
    });
    return json({ kind, source, from: cut180, to: anchor,
      rows, summary: { items: rows.length, cut_6mo: cut180, cut_3mo: cut90, cut_30d: cut30 } });
  }
  return apiError("bad_input", `Unknown report kind: ${kind}.`, 400);
}

// ---------------------------------------------------------------------------
// Exports
// ---------------------------------------------------------------------------
const MONEY_FIELDS = new Set([
  "unit_cost", "unit_srp", "case_cost", "case_retail", "single_item_price",
  "member_price", "bottle_deposit", "sale_price", "sale_cost", "member_sale_price", "sales_6mo",
]);
const DATE_ITEM_FIELDS = new Set(["date_added", "date_last_sold", "sale_starts", "sale_ends", "member_sale_starts", "member_sale_ends"]);
const COUNT_COLUMNS = [
  ["code", "Item Code"], ["quantity", "Quantity"], ["break_pack", "Break Pack"],
  ["description", "Description"], ["brand", "Brand"], ["location", "Location"],
  ["department", "Department"], ["category", "Category"],
];

function fmtMoney(v) {
  if (v === null || v === undefined || v === "") return "";
  const n = Number(v);
  return Number.isFinite(n) ? n.toFixed(2) : "";
}
function fmtNum(v) {
  if (v === null || v === undefined || v === "") return "";
  const n = Number(v);
  return Number.isFinite(n) ? String(Math.round(n * 1e6) / 1e6) : String(v);
}

function isoShift(anchor, days) {
  const d = new Date(`${anchor}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() - days);
  return d.toISOString().slice(0, 10);
}

function formatTlogTxns(txns) {
  const lines = [];
  const recordLine = (ttype, rec, values) => {
    const names = TLOG_LAYOUTS[`${ttype}${rec}`] || [];
    const row = names.map((name) => sanitizeCell(values[name] ?? ""));
    if (row.length >= 2) { row[0] = ttype; row[1] = rec; }
    return row.join("\t");
  };
  for (const txn of txns) {
    const ttype = txn.txn_type;
    if (txn.header) lines.push(recordLine(ttype, "H", txn.header));
    for (const line of txn.lines || []) lines.push(recordLine(ttype, "L", line));
  }
  return lines.join("\n") + "\n";
}

function itemTemplateRow(r) {
  const out = {};
  for (const key of ITEM_KEYS) {
    if (key === "code") out.code = r.code ?? "";
    else if (key === "old_code") out.old_code = "";
    else {
      const v = r[key];
      if (MONEY_FIELDS.has(key)) out[key] = fmtMoney(v);
      else if (NUM_FIELDS.has(key)) out[key] = fmtNum(v);
      else if (DATE_ITEM_FIELDS.has(key)) out[key] = formatDateUs(v || "");
      else if (key === "item_int") out[key] = v !== null && v !== undefined && v !== "" ? String(v) : "";
      else out[key] = v === null || v === undefined ? "" : String(v);
    }
  }
  return out;
}

export async function handleSimExport(request, env, url, auth) {
  const source = url.searchParams.get("source") === "app" ? "app" : "copos";
  const kind = url.searchParams.get("kind") || "items";
  let itemsRows = [];
  let categoryRows = [];
  if (source === "app") {
    if (kind === "counts" || kind === "movement" || kind === "daily" || kind === "tlog") {
      return apiError("read_only", "This export requires CoPOS database mode.", 403);
    }
    const app = await loadAppCatalogItems(env);
    itemsRows = app.items;
    categoryRows = app.categories;
  } else {
    const res = await env.COPOS_DB.prepare("SELECT * FROM copos_items ORDER BY code COLLATE NOCASE").all();
    itemsRows = res.results || [];
    const cr = await env.COPOS_DB.prepare("SELECT * FROM copos_categories ORDER BY code COLLATE NOCASE").all();
    categoryRows = cr.results || [];
  }
  let text = "";
  let filename = "export.txt";
  let contentType = "text/tab-separated-values; charset=utf-8";
  if (kind === "items") {
    filename = "ITEMS001.TXT";
    text = writeTableText(ITEM_COLUMNS, itemsRows.map(itemTemplateRow), { preamble: ITEM_PREAMBLE });
  } else if (kind === "categories") {
    filename = "ITMCAT.TXT";
    const rows = categoryRows.map((r) => ({
      code: r.code, description: r.description || "", food_item: r.food_item || "Y",
      random_weight: r.random_weight || "N", margin: fmtNum(r.margin),
    }));
    text = writeTableText(CATEGORY_COLUMNS, rows, { preamble: CATEGORY_PREAMBLE });
  } else if (kind === "pricing") {
    filename = "IPTMP001.TXT";
    const pricing = [];
    for (const r of itemsRows) {
      if ((r.unit_cost === null || r.unit_cost === undefined) &&
          (r.unit_srp === null || r.unit_srp === undefined)) continue;
      pricing.push({
        code: r.code, description: r.description || "", unit_cost: fmtMoney(r.unit_cost),
        unit_srp: fmtMoney(r.unit_srp), qty_case: fmtNum(r.qty_case),
        case_cost: fmtMoney(r.case_cost), case_retail: fmtMoney(r.case_retail),
      });
    }
    const pricingPreamble = [
      "CoPOS Price Change File (tab-delimited) - exported by CoPOS web simulator",
      "Load with CoPOS option 8.9.9 (Process Price Change Files) as IPTMP###.TXT.",
    ];
    text = writeTableText(PRICING_COLUMNS, pricing, { preamble: pricingPreamble });
  } else if (kind === "counts") {
    const month = todayInTZ(env.STORE_TZ || "America/New_York").slice(0, 7).replace("-", "");
    filename = `IN${month}.TXT`;
    const rows = itemsRows.map((r) => ({
      code: r.code, quantity: fmtNum(r.qty_on_hand ?? 0), break_pack: r.break_pack || "",
      description: r.description || "", brand: r.brand_code || "", location: r.location || "",
      department: r.department || "", category: r.category_code || "",
    }));
    text = writeTableText(COUNT_COLUMNS, rows, { preamble: [] });
  } else if (kind === "movement") {
    filename = "MOVEMENT.TXT";
    const today = todayInTZ(env.STORE_TZ || "America/New_York");
    const cut180 = isoShift(today, 183), cut90 = isoShift(today, 92), cut30 = isoShift(today, 30);
    const statsRes = await env.COPOS_DB.prepare(
      `SELECT l.item_code,
              COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END), 0) AS all_qty,
              COALESCE(MAX(l.sale_date), '') AS all_last,
              COALESCE(SUM(CASE WHEN l.sale_date >= ? THEN
                  CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END ELSE 0 END), 0) AS s6,
              COALESCE(SUM(CASE WHEN l.sale_date >= ? THEN
                  CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END ELSE 0 END), 0) AS s3,
              COALESCE(SUM(CASE WHEN l.sale_date >= ? THEN
                  CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END ELSE 0 END), 0) AS s30,
              COALESCE(MAX(CASE WHEN l.sale_date >= ? THEN l.sale_date ELSE '' END), '') AS last6
         FROM copos_sales_lines l
         JOIN copos_sales_headers h ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date
              AND h.txn_no=l.txn_no AND h.register_no=l.register_no
        WHERE COALESCE(h.void_flag,'') != 'Y'
        GROUP BY l.item_code`
    ).bind(cut180, cut90, cut30, cut180).all();
    const stats = new Map((statsRes.results || []).map((r) => [r.item_code, r]));
    const rows = itemsRows.map((r) => {
      const st = stats.get(r.code);
      const s6 = Number(st?.s6 || 0), s3 = Number(st?.s3 || 0), s30 = Number(st?.s30 || 0);
      const last = st ? (st.last6 || st.all_last || "") : "";
      const cost = Number(r.unit_cost || 0), srp = Number(r.unit_srp || 0);
      const revenue = s6 * srp, cogs = s6 * cost, gp = revenue - cogs;
      const achieved = revenue ? gp / revenue * 100 : 0;
      let applied = r.margin;
      if (applied === null || applied === undefined) applied = srp ? (srp - cost) / srp * 100 : 0;
      return {
        code: r.code, description: r.description || "", department: r.department || "",
        category: r.category_code || "", brand: r.brand_code || "", vendor: r.vendor_code || "",
        cost: fmtMoney(r.unit_cost), srp: fmtMoney(r.unit_srp),
        cogs: cogs.toFixed(2), gross_profit: gp.toFixed(2),
        achieved_margin: achieved.toFixed(1), applied_margin: fmtNum(applied),
        date_added: formatDateUs(r.date_added || ""), date_last_sold: formatDateUs(last || ""),
        sold_6mo: fmtNum(s6), sold_3mo: fmtNum(s3), sold_30d: fmtNum(s30),
        inactive: String(r.active || "").toUpperCase() === "N" ? "Y" : "",
      };
    });
    text = writeTableText(MOVEMENT_COLUMNS, rows, { preamble: [] });
  } else if (kind === "daily") {
    const today = todayInTZ(env.STORE_TZ || "America/New_York");
    const to = parseDateIso(url.searchParams.get("to") || "") || today;
    const from = parseDateIso(url.searchParams.get("from") || "") || to;
    filename = "DAILYMOVEMENT.TXT";
    const statsRes = await env.COPOS_DB.prepare(
      `SELECT l.item_code,
              COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END), 0) AS qty,
              COALESCE(MAX(l.sale_date), '') AS last_date
         FROM copos_sales_lines l
         JOIN copos_sales_headers h ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date
              AND h.txn_no=l.txn_no AND h.register_no=l.register_no
        WHERE l.sale_date >= ? AND l.sale_date <= ? AND COALESCE(h.void_flag,'') NOT IN ('V','Y')
        GROUP BY l.item_code`
    ).bind(from, to).all();
    const stats = new Map((statsRes.results || []).map((r) => [r.item_code, r]));
    const byCode = new Map((itemsRows || []).map((r) => [r.code, r]));
    const rows = [];
    let totalQty = 0, totalSales = 0, totalCogs = 0;
    for (const code of [...new Set([...stats.keys(), ...byCode.keys()])].sort()) {
      const st = stats.get(code);
      const qty = Number(st?.qty || 0);
      if (Math.abs(qty) < 1e-9) continue;
      const item = byCode.get(code);
      if (!item) continue;
      const cost = Number(item.unit_cost || 0), srp = Number(item.unit_srp || 0);
      const revenue = qty * srp, cogs = qty * cost, gp = revenue - cogs;
      const achieved = revenue ? gp / revenue * 100 : 0;
      let applied = item.margin;
      if (applied === null || applied === undefined) applied = srp ? (srp - cost) / srp * 100 : 0;
      const row = Object.fromEntries(DAILY_MOVEMENT_COLUMNS.map(([k]) => [k, ""]));
      Object.assign(row, {
        code, description: item.description || "", brand: item.brand_code || "",
        pack_size: item.pack_size || "", vendor_code: item.vendor_code || "",
        vendor_sku: item.vendor_sku || "", category_code: item.category_code || "",
        department: item.department || "", item_location: item.location || "",
        current_unit_srp: fmtMoney(item.unit_srp), current_unit_cost: fmtMoney(item.unit_cost),
        applied_margin: fmtNum(applied), avg_srp: fmtMoney(srp), avg_cost: fmtMoney(cost),
        qty_sold: fmtNum(qty), qty_sold_on_sale: "", total_srp: revenue.toFixed(2),
        total_cogs: cogs.toFixed(2), gross_profit: gp.toFixed(2),
        gross_profit_regular: gp.toFixed(2), gross_profit_on_sale: "0.00",
        achieved_margin: achieved.toFixed(1), last_sold_on: formatDateUs(st?.last_date || ""),
        gen_sale_price: fmtMoney(item.sale_price),
        gen_sale_starts: formatDateUs(item.sale_starts || ""),
        gen_sale_ends: formatDateUs(item.sale_ends || ""),
        mo_sale_price: fmtMoney(item.member_sale_price),
        mo_sale_starts: formatDateUs(item.member_sale_starts || ""),
        mo_sale_ends: formatDateUs(item.member_sale_ends || ""),
        qty_low: fmtNum(item.reorder_level), qty_spoiled: "0", qty_case: fmtNum(item.qty_case),
      });
      rows.push(row);
      totalQty += qty; totalSales += revenue; totalCogs += cogs;
    }
    const preamble = [
      "CoPOS Option 3.21 — Daily Sales (Movement) By Item (clean-room web simulator export)",
      "Source Daily Sales (Movement) By Item",
      `Created On ${formatDateUs(today)} 12:00:00 PM`,
      "Sorted By Item Code",
      `From Date ${formatDateUs(from)}`, `Thru Date ${formatDateUs(to)}`,
      "Use: Units", `#Sold ${fmtNum(totalQty)}`, `$Sold ${totalSales.toFixed(2)}`,
      `$Cost ${totalCogs.toFixed(2)}`,
    ];
    text = writeTableText(DAILY_MOVEMENT_COLUMNS, rows, { preamble });
  } else if (kind === "tlog") {
    const wanted = parseDateIso(url.searchParams.get("date") || "");
    let saleDate = wanted;
    if (!saleDate) {
      const latest = await env.COPOS_DB.prepare(
        "SELECT COALESCE(MAX(sale_date), '') AS d FROM copos_sales_headers"
      ).first();
      saleDate = latest?.d || todayInTZ(env.STORE_TZ || "America/New_York");
    }
    const [y, m, d] = saleDate.split("-");
    filename = `tx${m}${d}${y.slice(2)}.txt`;
    const headers = await env.COPOS_DB.prepare(
      "SELECT * FROM copos_sales_headers WHERE sale_date = ? ORDER BY txn_type, txn_no, register_no"
    ).bind(saleDate).all();
    const catRes = await env.COPOS_DB.prepare("SELECT code, category_int FROM copos_categories").all();
    const catInt = new Map((catRes.results || []).map((r) => [r.code, Number(r.category_int || 0)]));
    const txns = [];
    for (const h of headers.results || []) {
      const lineRes = await env.COPOS_DB.prepare(
        `SELECT * FROM copos_sales_lines
          WHERE txn_type = ? AND sale_date = ? AND txn_no = ? AND register_no = ?
          ORDER BY line_no`
      ).bind(h.txn_type, saleDate, h.txn_no, h.register_no).all();
      const rawLines = lineRes.results || [];
      if (h.txn_type === "S") {
        const header = {
          txn_type: "S", record_type: "H",
          sale_date: formatDateUs(saleDate), sale_no: String(h.txn_no),
          gross_sale: fmtMoney(h.gross_sale),
          total_discount: Number(h.total_discount) ? fmtMoney(h.total_discount) : "",
          total_sale: fmtMoney(h.total_sale), sales_tax_total: fmtMoney(h.sales_tax),
          net_sale: fmtMoney(h.net_sale),
          cash_paid_in: (h.tender || "cash") === "cash" ? fmtMoney(h.total_sale) : "",
          credit_card_paid_in: h.tender === "card" ? fmtMoney(h.total_sale) : "",
          check_paid_in: h.tender === "check" ? fmtMoney(h.total_sale) : "",
          sale_time: h.sale_time || "",
          items_in_sale: String(h.items_count ?? 0), seconds_to_ring: String(h.seconds_to_ring || 0),
          register_session: "1", cashier: h.cashier || "", register_no: String(h.register_no || "1"),
          member_no: h.member_no || "", member_internal: h.member_internal || "",
          cogs: fmtMoney(h.cogs), gross_profit: fmtMoney(h.gross_profit), void_flag: h.void_flag || "",
        };
        const lines = rawLines.map((l) => ({
          txn_type: "S", record_type: "L", sale_date: formatDateUs(saleDate),
          sale_no: String(h.txn_no), item_code: l.item_code,
          item_internal: l.item_int !== null && l.item_int !== undefined && l.item_int !== "" ? String(l.item_int) : "",
          units_of_sale: l.units_of_sale || "EA", department: l.department || "",
          category_code: l.category_code || "",
          category_internal: String(catInt.get(l.category_code || "") || 0),
          food_item: l.food_item || "Y", random_weight: l.random_weight || "N",
          base_price: fmtMoney(l.base_price), price_used: fmtMoney(l.price_used),
          sale_indicator: l.sale_indicator || "", qty_sold: fmtNum(l.qty),
          extension: fmtMoney(l.extension), sales_tax: fmtMoney(l.sales_tax),
          cogs: fmtMoney(l.cogs), gross_profit: fmtMoney(l.gross_profit),
        }));
        txns.push({ txn_type: "S", header, lines });
      } else {
        const header = {
          txn_type: "R", record_type: "H", return_date: formatDateUs(saleDate),
          return_no: String(h.txn_no), gross_return: fmtMoney(h.gross_sale),
          total_return: fmtMoney(h.total_sale), sales_tax_total: fmtMoney(h.sales_tax),
          net_return: fmtMoney(h.net_sale), register_no: String(h.register_no || "1"),
          return_time: h.sale_time || "", cashier: h.cashier || "",
          returned_items: String(h.items_count || 0),
          basic_member_discount: Number(h.total_discount) ? fmtMoney(h.total_discount) : "",
          member_no: h.member_no || "", member_internal: h.member_internal || "",
          return_method_code: String(h.return_method || 1),
        };
        const lines = rawLines.map((l) => ({
          txn_type: "R", record_type: "L", return_date: formatDateUs(saleDate),
          return_no: String(h.txn_no), item_code: l.item_code,
          item_internal: l.item_int !== null && l.item_int !== undefined && l.item_int !== "" ? String(l.item_int) : "",
          item_units: l.units_of_sale || "EA", department: l.department || "",
          category_code: l.category_code || "",
          category_internal: String(catInt.get(l.category_code || "") || 0),
          food_item: l.food_item || "Y", random_weight: l.random_weight || "N",
          price_used: fmtMoney(l.price_used), sale_indicator: l.sale_indicator || "",
          qty_returned: fmtNum(l.qty), extension: fmtMoney(l.extension),
          sales_tax: fmtMoney(l.sales_tax),
          gross_return: fmtMoney(l.gross_sale !== undefined ? l.gross_sale : (l.extension || 0)),
          cogs: fmtMoney(l.cogs),
        }));
        txns.push({ txn_type: "R", header, lines });
      }
    }
    text = formatTlogTxns(txns);
  } else {
    return apiError("bad_input", `Unknown export kind: ${kind}.`, 400);
  }
  return new Response(text, {
    status: 200,
    headers: {
      "content-type": contentType,
      "content-disposition": `attachment; filename="${filename}"`,
      "cache-control": "no-store",
    },
  });
}

// ---------------------------------------------------------------------------
// Imports (client parses files; server validates & writes atomically in batches)
// ---------------------------------------------------------------------------
export async function handleSimImportRows(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot import CoPOS items.", 403);
  const body = await readJson(request);
  if (!body || !Array.isArray(body.rows)) return apiError("bad_request", "Invalid import body (rows array required).", 400);
  if (body.rows.length > 400) return apiError("bad_input", "Too many rows in one import batch (max 400).", 400);
  const mode = body.mode === "template" ? "template" : "snapshot";
  const autoCats = body.auto_categories === undefined ? mode === "snapshot" : Boolean(body.auto_categories);
  const meta = await getCoposMeta(env);
  const now = nowIso();
  const rev = await nextCoposRev(env);
  const today = todayInTZ(env.STORE_TZ || "America/New_York");
  const errors = [];
  const parsedRows = [];
  let skipped = 0;
  for (let i = 0; i < body.rows.length; i += 1) {
    const raw = body.rows[i];
    if (!raw || typeof raw !== "object") { skipped += 1; errors.push(`row ${i + 1}: not an object`); continue; }
    const rec = normalizeItemData(raw, { snapshot: mode === "snapshot", templateOnly: mode === "template" });
    const code = cleanText(rec.code ?? "").replace(/^'/, "");
    if (!code) { skipped += 1; errors.push(`row ${i + 1}: missing item code`); continue; }
    rec.code = code;
    if (mode === "template") {
      for (const [k, v] of Object.entries(rec)) {
        if (k !== "code" && (v === "" || v === null || v === undefined)) delete rec[k];
      }
    }
    if (rec.description !== undefined) rec.description = cleanDescription(rec.description);
    parsedRows.push(rec);
    if (parsedRows.length >= 400) break;
  }
  const codes = [...new Set(parsedRows.map((r) => r.code))];
  const existing = new Set();
  for (let i = 0; i < codes.length; i += 80) {
    const chunk = codes.slice(i, i + 80);
    const rs = await env.COPOS_DB.prepare(
      `SELECT code FROM copos_items WHERE code IN (${chunk.map(() => "?").join(",")})`
    ).bind(...chunk).all();
    for (const r of rs.results || []) existing.add(r.code);
  }
  const catRes = await env.COPOS_DB.prepare("SELECT code FROM copos_categories").all();
  const existingCats = new Set((catRes.results || []).map((r) => r.code));
  const maxIntRow = await env.COPOS_DB.prepare("SELECT COALESCE(MAX(item_int), 0) AS m FROM copos_items").first();
  const maxCatRow = await env.COPOS_DB.prepare("SELECT COALESCE(MAX(category_int), 0) AS m FROM copos_categories").first();
  let nextInt = Number(maxIntRow?.m || 0) + 1;
  let nextCatInt = Math.max(Number(meta.next_category_int || 1) || 1, Number(maxCatRow?.m || 0) + 1);
  const statements = [];
  let added = 0, updated = 0, categoriesAdded = 0;
  const seenSnapshot = new Set();
  for (const rec of parsedRows) {
    const code = rec.code;
    if (mode === "snapshot" && seenSnapshot.has(code)) {
      skipped += 1;
      errors.push(`${code}: duplicate code in workbook (skipped)`);
      continue;
    }
    seenSnapshot.add(code);
    if (mode === "snapshot" && !rec.description) {
      skipped += 1; errors.push(`${code}: missing description`); continue;
    }
    if (existing.has(code)) {
      const fields = { ...rec };
      delete fields.code;
      if (mode === "snapshot") {
        // Snapshot applies blanks/NULLs too; all mapped fields are already present.
        if (!fields.description) fields.description = rec.description ?? "";
      } else if (fields.description === undefined || fields.description === "") {
        delete fields.description;
      }
      const keys = Object.keys(fields);
      if (!keys.length) { skipped += 1; continue; }
      const sets = keys.map((k) => `${k} = ?`).join(", ");
      statements.push(
        env.COPOS_DB.prepare(`UPDATE copos_items SET ${sets}, updated_at = ?, rev = ? WHERE code = ?`)
          .bind(...Object.values(fields), now, rev, code)
      );
      updated += 1;
    } else {
      if (!rec.description) { skipped += 1; errors.push(`${code}: missing description for new item`); continue; }
      const vals = {};
      for (const key of SIM_ITEM_COLS) {
        if (key in rec) vals[key] = rec[key];
        else if (key in ITEM_DEFAULTS) vals[key] = ITEM_DEFAULTS[key];
        else if (NUM_FIELDS.has(key)) vals[key] = null;
        else vals[key] = "";
      }
      vals.description = cleanDescription(rec.description);
      if (!vals.active) vals.active = "Y";
      if (mode === "template") {
        if (!vals.item_units) vals.item_units = "EA";
        if (!vals.department) vals.department = "1";
        if (!vals.date_added) vals.date_added = today;
      }
      let itInt = rec.item_int;
      if (typeof itInt !== "number" || !Number.isFinite(itInt)) itInt = nextInt;
      nextInt = Math.max(nextInt, Math.trunc(itInt) + 1);
      vals.item_int = Math.trunc(itInt);
      const cols = ["code", ...SIM_ITEM_COLS, "created_at", "updated_at", "rev"];
      const params = [code, ...SIM_ITEM_COLS.map((k) => vals[k] ?? (NUM_FIELDS.has(k) ? null : "")), now, now, rev];
      statements.push(
        env.COPOS_DB.prepare(`INSERT INTO copos_items(${cols.join(", ")}) VALUES(${cols.map(() => "?").join(", ")})`)
          .bind(...params)
      );
      existing.add(code);
      added += 1;
    }
    const cat = cleanText(rec.category_code ?? "");
    if (autoCats && cat && !existingCats.has(cat)) {
      existingCats.add(cat);
      statements.push(env.COPOS_DB.prepare(
        `INSERT OR IGNORE INTO copos_categories(code, description, food_item, random_weight, margin, category_int, updated_at, rev)
         VALUES(?,?,?,?,?,?,?,?)`
      ).bind(cat, "", "Y", "N", null, nextCatInt, now, rev));
      nextCatInt += 1;
      categoriesAdded += 1;
    }
  }
  statements.push(env.COPOS_DB.prepare(
    "INSERT INTO copos_meta(key, value) VALUES('next_category_int', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value"
  ).bind(String(nextCatInt)));
  for (let i = 0; i < statements.length; i += SIM_DB_BATCH) {
    await env.COPOS_DB.batch(statements.slice(i, i + SIM_DB_BATCH));
  }
  await logActivity(env, auth, "copos-import-items", {
    target: "copos_items",
    detail: `${mode} import: parsed ${parsedRows.length}, added ${added}, updated ${updated}, skipped ${skipped}`,
  });
  return json({
    ok: true, mode, parsed: parsedRows.length, added, updated, skipped,
    categories_added: categoriesAdded, errors: errors.slice(0, 50), rev,
  });
}

export async function handleSimImportCategories(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot import categories.", 403);
  const body = await readJson(request);
  if (!body || !Array.isArray(body.rows)) return apiError("bad_request", "Invalid import body.", 400);
  if (body.rows.length > 500) return apiError("bad_input", "Too many categories in one batch.", 400);
  const now = nowIso();
  const rev = await nextCoposRev(env);
  const maxRow = await env.COPOS_DB.prepare("SELECT COALESCE(MAX(category_int), 0) AS m FROM copos_categories").first();
  let nextInt = Number(maxRow?.m || 0) + 1;
  const existing = new Set(((await env.COPOS_DB.prepare("SELECT code FROM copos_categories").all()).results || []).map((r) => r.code));
  const stmts = [];
  let added = 0, updated = 0, skipped = 0;
  for (const raw of body.rows) {
    const code = cleanText(raw.code ?? "").replace(/^'/, "").slice(0, 8);
    if (!code) { skipped += 1; continue; }
    const desc = cleanText(raw.description ?? "").slice(0, 30);
    const food = yn(raw.food_item ?? "Y", "Y");
    const rw = yn(raw.random_weight ?? "N", "N");
    const margin = parseNumber(raw.margin);
    if (existing.has(code)) {
      stmts.push(env.COPOS_DB.prepare(
        "UPDATE copos_categories SET description=?, food_item=?, random_weight=?, margin=?, updated_at=?, rev=? WHERE code=?"
      ).bind(desc, food, rw, margin, now, rev, code));
      updated += 1;
    } else {
      stmts.push(env.COPOS_DB.prepare(
        `INSERT INTO copos_categories(code, description, food_item, random_weight, margin, category_int, updated_at, rev)
         VALUES(?,?,?,?,?,?,?,?)`
      ).bind(code, desc, food, rw, margin, nextInt, now, rev));
      existing.add(code); nextInt += 1; added += 1;
    }
  }
  stmts.push(env.COPOS_DB.prepare(
    "INSERT INTO copos_meta(key, value) VALUES('next_category_int', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value"
  ).bind(String(nextInt)));
  for (let i = 0; i < stmts.length; i += SIM_DB_BATCH) await env.COPOS_DB.batch(stmts.slice(i, i + SIM_DB_BATCH));
  await logActivity(env, auth, "copos-import-categories", { target: "copos_categories", detail: `imported ${added + updated} categories (${added} new)` });
  return json({ ok: true, parsed: body.rows.length, added, updated, skipped, rev });
}

export async function handleSimImportSale(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot import sale files.", 403);
  const body = await readJson(request);
  if (!body || !Array.isArray(body.rows)) return apiError("bad_request", "Invalid import body (rows array required).", 400);
  if (body.rows.length > 2000) return apiError("bad_input", "Too many sale rows in one batch (max 2000).", 400);
  const now = nowIso();
  const rows = body.rows.filter((r) => r && typeof r === "object");
  const codeMap = await findCoposRows(env, rows.map((r) => cleanText(r.code ?? "").replace(/^'/, "")));
  const stmts = [];
  const unknown = [];
  let matched = 0;
  const rev = await nextCoposRev(env);
  for (const raw of rows) {
    const code = cleanText(raw.code ?? "").replace(/^'/, "");
    const sku = cleanText(raw.vendor_sku ?? "");
    let item = code ? codeMap.get(code) : null;
    if (!item && code) item = await findCoposRow(env, code);
    if (!item && sku) {
      item = await env.COPOS_DB.prepare(
        "SELECT * FROM copos_items WHERE vendor_sku = ? COLLATE NOCASE"
      ).bind(sku).first();
    }
    if (!item) { unknown.push(code || sku); continue; }
    const updates = {};
    const sp = parseNumber(raw.sale_price);
    if (sp !== null) updates.sale_price = sp;
    const sc = parseNumber(raw.sale_cost);
    if (sc !== null) updates.sale_cost = sc;
    updates.sale_starts = parseDateIso(raw.starts_on || "");
    updates.sale_ends = parseDateIso(raw.ends_on || "");
    const qc = parseNumber(raw.qty_case);
    if (qc !== null) updates.qty_case = qc;
    const keys = Object.keys(updates);
    const sets = keys.map((k) => `${k} = ?`).join(", ");
    stmts.push(env.COPOS_DB.prepare(
      `UPDATE copos_items SET ${sets}, updated_at = ?, rev = ? WHERE code = ?`
    ).bind(...Object.values(updates), now, rev, item.code));
    matched += 1;
  }
  for (let i = 0; i < stmts.length; i += SIM_DB_BATCH) {
    await env.COPOS_DB.batch(stmts.slice(i, i + SIM_DB_BATCH));
  }
  if (stmts.length) {
    await logActivity(env, auth, "copos-import-sale", {
      target: "copos_items", detail: `sale file import: parsed ${rows.length}, matched ${matched}, unknown ${unknown.length}`,
    });
  }
  return json({ ok: true, kind: "sale_file", parsed: rows.length, matched,
    unknown: unknown.slice(0, 50), rev: stmts.length ? rev : null });
}

export async function handleSimImportLocations(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot import locations.", 403);
  const body = await readJson(request);
  if (!body || !Array.isArray(body.rows)) return apiError("bad_request", "Invalid import body (rows array required).", 400);
  if (body.rows.length > 1000) return apiError("bad_input", "Too many location rows in one batch (max 1000).", 400);
  const now = nowIso();
  const rev = await nextCoposRev(env);
  const stmts = [];
  let stored = 0;
  for (const raw of body.rows) {
    if (!raw || typeof raw !== "object") continue;
    const code = cleanText(raw.code ?? raw.location_code ?? "").replace(/^'/, "");
    if (!code) continue;
    const feet = parseNumber(raw.linear_feet);
    stmts.push(env.COPOS_DB.prepare(
      `INSERT INTO copos_locations(location_code, description, linear_feet, updated_at, rev)
       VALUES(?,?,?,?,?)
       ON CONFLICT(location_code) DO UPDATE SET description=excluded.description,
         linear_feet=excluded.linear_feet, updated_at=excluded.updated_at, rev=excluded.rev`
    ).bind(code, cleanText(raw.description ?? ""), feet, now, rev));
    stored += 1;
  }
  for (let i = 0; i < stmts.length; i += SIM_DB_BATCH) await env.COPOS_DB.batch(stmts.slice(i, i + SIM_DB_BATCH));
  if (stored) {
    await logActivity(env, auth, "copos-import-locations", {
      target: "copos_locations", detail: `location import: parsed ${body.rows.length}, stored ${stored}`,
    });
  }
  return json({ ok: true, kind: "location", parsed: body.rows.length, stored, rev: stored ? rev : null });
}

export async function handleSimMergeItems(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot merge items.", 403);
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const source = await findCoposRow(env, cleanText(body.source_code ?? "").replace(/^'/, ""));
  const target = await findCoposRow(env, cleanText(body.target_code ?? "").replace(/^'/, ""));
  if (!source) return apiError("not_found", `Item not found: ${body.source_code || ""}.`, 404);
  if (!target) return apiError("not_found", `Item not found: ${body.target_code || ""}.`, 404);
  if (source.code === target.code) return apiError("bad_input", "Cannot merge an item into itself.", 400);
  const moved = await env.COPOS_DB.prepare(
    "SELECT COUNT(*) AS n FROM copos_sales_lines WHERE item_code = ?"
  ).bind(source.code).first();
  const sourceCounts = await env.COPOS_DB.prepare(
    "SELECT * FROM copos_counts WHERE code = ?"
  ).bind(source.code).all();
  const targetCounts = await env.COPOS_DB.prepare(
    "SELECT count_month FROM copos_counts WHERE code = ?"
  ).bind(target.code).all();
  const targetMonths = new Set((targetCounts.results || []).map((r) => r.count_month));
  const now = nowIso();
  const rev = await nextCoposRev(env);
  const stmts = [
    env.COPOS_DB.prepare(
      `UPDATE copos_sales_lines SET item_code = ?, item_int = ?, department = ?, category_code = ?
        WHERE item_code = ?`
    ).bind(target.code, target.item_int, target.department || "", target.category_code || "", source.code),
  ];
  for (const c of sourceCounts.results || []) {
    if (targetMonths.has(c.count_month)) {
      stmts.push(env.COPOS_DB.prepare(
        "UPDATE copos_counts SET qty = qty + ?, imported_at = ? WHERE count_month = ? AND code = ?"
      ).bind(Number(c.qty || 0), now, c.count_month, target.code));
      stmts.push(env.COPOS_DB.prepare(
        "DELETE FROM copos_counts WHERE count_month = ? AND code = ?"
      ).bind(c.count_month, source.code));
    } else {
      stmts.push(env.COPOS_DB.prepare(
        "UPDATE copos_counts SET code = ? WHERE count_month = ? AND code = ?"
      ).bind(target.code, c.count_month, source.code));
    }
  }
  stmts.push(env.COPOS_DB.prepare("DELETE FROM copos_items WHERE code = ?").bind(source.code));
  stmts.push(env.COPOS_DB.prepare("UPDATE copos_meta SET value = ? WHERE key = 'rev'").bind(String(rev)));
  for (let i = 0; i < stmts.length; i += SIM_DB_BATCH) await env.COPOS_DB.batch(stmts.slice(i, i + SIM_DB_BATCH));
  await logActivity(env, auth, "copos-merge-item", {
    target: target.code, detail: `merged item ${source.code} into ${target.code} (${Number(moved?.n || 0)} sales line(s) moved)`,
  });
  return json({ ok: true, source: source.code, target: target.code,
    sales_lines_moved: Number(moved?.n || 0) });
}

export async function handleSimMergeCategories(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot merge categories.", 403);
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const sourceCode = cleanText(body.source_code ?? "").replace(/^'/, "").slice(0, 8);
  const targetCode = cleanText(body.target_code ?? "").replace(/^'/, "").slice(0, 8);
  const source = await env.COPOS_DB.prepare(
    "SELECT * FROM copos_categories WHERE code = ?"
  ).bind(sourceCode).first();
  const target = await env.COPOS_DB.prepare(
    "SELECT * FROM copos_categories WHERE code = ?"
  ).bind(targetCode).first();
  if (!source) return apiError("not_found", `Category not found: ${sourceCode}.`, 404);
  if (!target) return apiError("not_found", `Category not found: ${targetCode}.`, 404);
  if (source.code === target.code) return apiError("bad_input", "Cannot merge a category into itself.", 400);
  const now = nowIso();
  const rev = await nextCoposRev(env);
  const moved = await env.COPOS_DB.prepare(
    "UPDATE copos_items SET category_code = ?, updated_at = ?, rev = ? WHERE category_code = ?"
  ).bind(target.code, now, rev, source.code).run();
  await env.COPOS_DB.prepare("DELETE FROM copos_categories WHERE code = ?").bind(source.code).run();
  await logActivity(env, auth, "copos-merge-category", {
    target: target.code, detail: `merged category ${source.code} into ${target.code} (${Number(moved.meta?.changes || 0)} item(s) moved)`,
  });
  return json({ ok: true, source: source.code, target: target.code,
    items_moved: Number(moved.meta?.changes || 0), rev });
}

export async function handleSimReplaceText(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot replace item text.", 403);
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const search = cleanText(body.search ?? "");
  if (!search) return apiError("bad_input", "Search text is required.", 400);
  const allowedAll = ["description", "pack_size", "receipt_desc"];
  const requested = Array.isArray(body.fields) ? body.fields : allowedAll;
  const fields = allowedAll.filter((f) => requested.includes(f));
  if (!fields.length) return apiError("bad_input", "No valid text fields selected.", 400);
  const replace = String(body.replace ?? "");
  let pattern;
  try {
    let escaped = "";
    for (const ch of search) { escaped += "\\^$.*+?()[]{}|".includes(ch) ? "\\" + ch : ch; }
    pattern = new RegExp(escaped, "gi");
  }
  catch (_) { return apiError("bad_input", "Invalid search text.", 400); }
  const rows = await env.COPOS_DB.prepare("SELECT * FROM copos_items ORDER BY code COLLATE NOCASE").all();
  const now = nowIso();
  const rev = await nextCoposRev(env);
  const stmts = [];
  let changed = 0;
  for (const r of rows.results || []) {
    if (body.include_inactive === false && String(r.active || "").toUpperCase() === "N") continue;
    const updates = {};
    for (const f of fields) {
      const val = String(r[f] ?? "");
      if (val.toLowerCase().includes(search.toLowerCase())) {
        const next = val.replace(pattern, () => replace);
        if (next !== val) updates[f] = next;
      }
    }
    if (Object.keys(updates).length) {
      const sets = Object.keys(updates).map((k) => `${k} = ?`).join(", ");
      stmts.push(env.COPOS_DB.prepare(
        `UPDATE copos_items SET ${sets}, updated_at = ?, rev = ? WHERE code = ?`
      ).bind(...Object.values(updates), now, rev, r.code));
      changed += 1;
    }
  }
  for (let i = 0; i < stmts.length; i += SIM_DB_BATCH) await env.COPOS_DB.batch(stmts.slice(i, i + SIM_DB_BATCH));
  if (changed) {
    await logActivity(env, auth, "copos-replace-text", {
      target: "copos_items", detail: `replaced ${JSON.stringify(search)} with ${JSON.stringify(replace)} in ${changed} item(s)`,
    });
  }
  return json({ ok: true, changed, search, replace, fields });
}

export async function handleSimDepartments(env, url) {
  const source = url.searchParams.get("source") === "app" ? "app" : "copos";
  let rows = [];
  if (source === "app") {
    const app = await loadAppCatalogItems(env);
    const counts = new Map();
    for (const item of app.items) {
      const dept = item.department || "1";
      counts.set(dept, (counts.get(dept) || 0) + 1);
    }
    rows = [...counts.entries()].sort((a, b) => String(a[0]).localeCompare(String(b[0])))
      .map(([department, n]) => ({ department, n }));
  } else {
    const res = await env.COPOS_DB.prepare(
      "SELECT COALESCE(department,'') AS department, COUNT(*) AS n FROM copos_items GROUP BY department ORDER BY department"
    ).all();
    rows = (res.results || []).map((r) => ({ department: r.department || "", n: Number(r.n || 0) }));
  }
  return json({ source, rows });
}

export async function handleSimBackup(env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot back up the CoPOS database.", 403);
  const [meta, items, categories, locations, counts, headers, lines] = await Promise.all([
    env.COPOS_DB.prepare("SELECT key, value FROM copos_meta").all(),
    env.COPOS_DB.prepare("SELECT * FROM copos_items ORDER BY code COLLATE NOCASE").all(),
    env.COPOS_DB.prepare("SELECT * FROM copos_categories ORDER BY code COLLATE NOCASE").all(),
    env.COPOS_DB.prepare("SELECT * FROM copos_locations ORDER BY location_code COLLATE NOCASE").all(),
    env.COPOS_DB.prepare("SELECT * FROM copos_counts ORDER BY count_month, code").all(),
    env.COPOS_DB.prepare("SELECT * FROM copos_sales_headers ORDER BY id").all(),
    env.COPOS_DB.prepare("SELECT * FROM copos_sales_lines ORDER BY id").all(),
  ]);
  const stamp = new Date().toISOString();
  await logActivity(env, auth, "copos-backup", {
    target: "copos-sim", detail: `backup snapshot: ${(items.results || []).length} item(s), ${(categories.results || []).length} category(ies)`,
  });
  return json({
    kind: "copos-sim-backup", format_version: 1, created_at: stamp, source: "copos",
    meta: Object.fromEntries((meta.results || []).map((r) => [r.key, r.value])),
    items: items.results || [], categories: categories.results || [],
    locations: locations.results || [], counts: counts.results || [],
    sales_headers: headers.results || [], sales_lines: lines.results || [],
  });
}

export async function handleSimImportCounts(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot import inventory counts.", 403);
  const body = await readJson(request);
  if (!body || !Array.isArray(body.rows)) return apiError("bad_request", "Invalid import body.", 400);
  if (body.rows.length > 300) return apiError("bad_input", "Too many count rows in one batch (max 300).", 400);
  const month = validMonth(body.month) ? body.month
    : todayInTZ(env.STORE_TZ || "America/New_York").slice(0, 7);
  const now = nowIso();
  const valid = body.rows.map((raw) => {
    const code = cleanText(raw?.code ?? "").replace(/^'/, "");
    const qty = parseNumber(raw?.quantity ?? raw?.qty);
    return { code, qty: (qty !== null && Number.isFinite(qty) && qty >= 0 && qty <= MAX_QTY) ? qty : null };
  });
  const rowsByCode = await findCoposRows(env, valid.map((r) => r.code).filter(Boolean));
  const stmts = [];
  let updated = 0, notFound = 0, skipped = 0;
  for (const raw of valid) {
    if (!raw.code || raw.qty === null) { skipped += 1; continue; }
    const row = rowsByCode.get(raw.code);
    if (!row) { notFound += 1; continue; }
    stmts.push({ row, qty: raw.qty });
    updated += 1;
  }
  const rev = updated > 0 ? await nextCoposRev(env) : null;
  const dbStmts = [];
  for (const { row, qty } of stmts) {
    dbStmts.push(env.COPOS_DB.prepare("UPDATE copos_items SET qty_on_hand=?, updated_at=?, rev=? WHERE code=?")
      .bind(qty, now, rev, row.code));
    dbStmts.push(env.COPOS_DB.prepare(
      `INSERT INTO copos_counts(count_month, code, qty, description, imported_at) VALUES(?,?,?,?,?)
       ON CONFLICT(count_month, code) DO UPDATE SET qty=excluded.qty, description=excluded.description, imported_at=excluded.imported_at`
    ).bind(month, row.code, qty, row.description || "", now));
  }
  for (let i = 0; i < dbStmts.length; i += SIM_DB_BATCH) await env.COPOS_DB.batch(dbStmts.slice(i, i + SIM_DB_BATCH));
  await logActivity(env, auth, "copos-import-counts", { target: month, detail: `counts import: updated ${updated}, not found ${notFound}` });
  return json({ ok: true, month, parsed: body.rows.length, updated, not_found: notFound, skipped, rev });
}
