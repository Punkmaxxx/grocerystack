// Read-only per-UPC CoPOS lookup for the inventory "Populate from CoPOS…" tool.
// Reuses the bridge catalog + FIELD_SPECS / normalized CoPOS mapping and the
// category reverse mapping; writes happen only through the normal inventory
// PATCH endpoint (optimistic rev/base_fields, undo + activity log).
import { json, apiError, readJson, nowIso, canAccessAisle } from "./util.js";
import { cleanText, effectiveCategoryMapping, displayUpc, pluCrossCheckCandidates } from "../public/co-pos/lib/format.js";
import {
  normalizeCoposItem, coposLookupCandidate, lookupFieldSpecs,
} from "../public/co-pos/lib/plan.js";
import { loadBridgeCatalog, sanitizeCategoryReference } from "./copos_bridge.js";
import { codeCandidates, standardCodeCandidates } from "./copos_sim.js";

const MAX_LOOKUPS = 200;
// Cloudflare D1 allows at most 100 bound parameters per query; the
// code/alt_code OR query binds this chunk twice (2*45 = 90), and the local
// inventory query binds it once plus the db slug.
const CHUNK = 45;

function splitUpcList(value) {
  return String(value || "").split(/[\s,;]+/).map((s) => cleanText(s)).filter(Boolean);
}

function normalizeRequestedItems(rawItems, defaultDb) {
  const out = [];
  for (const raw of rawItems || []) {
    if (!raw) continue;
    let upc = "";
    let db = defaultDb;
    if (typeof raw === "string" || typeof raw === "number") {
      upc = cleanText(raw);
    } else if (typeof raw === "object") {
      upc = cleanText(raw.upc ?? raw.code ?? raw.barcode ?? "");
      const rawDb = raw.db ?? raw.db_slug ?? raw.target_db ?? raw.target ?? "";
      db = cleanText(rawDb || defaultDb || "");
    }
    upc = upc.replace(/^'/, "");
    if (!upc) continue;
    out.push({ upc, db: cleanText(db) });
  }
  return out;
}

async function parseLookupRequest(request, url, method) {
  const urlDb = cleanText(url.searchParams.get("db") || url.searchParams.get("db_slug") || "");
  if (method === "GET") {
    const upc = cleanText(url.searchParams.get("upc") || url.searchParams.get("code") || "");
    if (!upc) return { error: apiError("bad_input", "Provide ?upc=… (and optional &db=…).", 400) };
    return { items: normalizeRequestedItems([{ upc, db: urlDb }], urlDb) };
  }
  if (method !== "POST") return { error: apiError("method_not_allowed", "Method not allowed.", 405) };
  const body = await readJson(request);
  if (!body || typeof body !== "object" || Array.isArray(body)) {
    return { error: apiError("bad_input", "Invalid JSON body — send {upcs:[…], db} or {items:[{upc, db}]}.", 400) };
  }
  const bodyDb = cleanText(body.db ?? body.db_slug ?? body.target_db ?? urlDb ?? "");
  let rawItems = null;
  if (Array.isArray(body.items)) rawItems = body.items;
  else if (Array.isArray(body.upcs)) rawItems = body.upcs;
  else if (typeof body.upcs === "string") rawItems = splitUpcList(body.upcs).map((upc) => ({ upc, db: bodyDb }));
  else if (typeof body.upc === "string" || typeof body.upc === "number") rawItems = [{ upc: body.upc, db: bodyDb }];
  const items = normalizeRequestedItems(rawItems, bodyDb);
  if (!items.length) return { error: apiError("bad_input", "Provide at least one UPC (single or newline/comma-separated list).", 400) };
  if (items.length > MAX_LOOKUPS) {
    return { error: apiError("bad_input", `Too many UPCs in one lookup (${items.length}); limit is ${MAX_LOOKUPS}.`, 400) };
  }
  return { items };
}

async function loadCategoriesByCode(env) {
  try {
    const res = await env.COPOS_DB.prepare(
      "SELECT code, description, food_item, random_weight, margin FROM copos_categories"
    ).all();
    const raw = {};
    for (const row of res.results || []) {
      const code = cleanText(row.code).toUpperCase();
      if (!code) continue;
      raw[code] = {
        code, description: cleanText(row.description),
        food_item: row.food_item, random_weight: row.random_weight, margin: row.margin,
      };
    }
    return sanitizeCategoryReference(raw);
  } catch (_) {
    return {};
  }
}

async function loadLocalInventoryRows(env, items) {
  const byIndex = new Map();
  const groups = new Map();
  items.forEach((item, idx) => {
    if (!item.db) return;
    const candidates = new Set();
    for (const c of [item.upc, displayUpc(item.upc), ...standardCodeCandidates(item.upc)]) {
      const v = cleanText(c);
      if (v) candidates.add(v);
    }
    if (!candidates.size) return;
    if (!groups.has(item.db)) groups.set(item.db, []);
    groups.get(item.db).push({ idx, candidates: [...candidates] });
  });
  for (const [dbSlug, entries] of groups) {
    const all = new Set();
    for (const entry of entries) for (const c of entry.candidates) all.add(c);
    const list = [...all];
    const rows = new Map();
    for (let i = 0; i < list.length; i += CHUNK) {
      const chunk = list.slice(i, i + CHUNK);
      const res = await env.DB.prepare(
        `SELECT * FROM inventory_products
          WHERE db_slug = ? AND deleted = 0 AND upc IN (${chunk.map(() => "?").join(",")})`
      ).bind(dbSlug, ...chunk).all();
      for (const row of res.results || []) rows.set(row.upc, row);
    }
    for (const entry of entries) {
      for (const candidate of entry.candidates) {
        if (rows.has(candidate)) {
          byIndex.set(entry.idx, rows.get(candidate));
          break;
        }
      }
    }
  }
  return byIndex;
}

async function loadCoposMatches(env, items) {
  const candByRaw = new Map();
  const crossByRaw = new Map();
  const all = new Set();
  for (const item of items) {
    if (candByRaw.has(item.upc)) continue;
    const standard = new Set();
    for (const c of [item.upc, displayUpc(item.upc), ...standardCodeCandidates(item.upc)]) {
      const v = cleanText(c).replace(/^'/, "");
      if (v) standard.add(v);
    }
    const cross = new Set();
    for (const c of pluCrossCheckCandidates(item.upc)) {
      const v = cleanText(c).replace(/^'/, "");
      if (v && !standard.has(v)) cross.add(v);
    }
    const list = [...standard, ...cross];
    candByRaw.set(item.upc, list);
    crossByRaw.set(item.upc, cross);
    for (const c of list) all.add(c);
  }
  const byCode = new Map();
  const byAlt = new Map();
  const list = [...all];
  for (let i = 0; i < list.length; i += CHUNK) {
    const chunk = list.slice(i, i + CHUNK);
    const marksCode = chunk.map(() => "?").join(",");
    const res = await env.COPOS_DB.prepare(
      `SELECT * FROM copos_items WHERE code IN (${marksCode}) OR alt_code IN (${marksCode})`
    ).bind(...chunk, ...chunk).all();
    for (const row of res.results || []) {
      if (row.code) byCode.set(String(row.code), row);
      if (row.alt_code) {
        const alt = String(row.alt_code);
        if (!byAlt.has(alt)) byAlt.set(alt, []);
        byAlt.get(alt).push(row);
      }
    }
  }
  const fallback = new Map();
  for (const raw of candByRaw.keys()) {
    // The chunked query above already covers exact code/alt_code matches;
    // only pay for a NOCASE single-row fallback when no candidate matched.
    const candidates = candByRaw.get(raw) || [];
    const exact = candidates.some((c) => byCode.has(c) || (byAlt.get(c) || []).length);
    if (exact) continue;
    try {
      const row = await env.COPOS_DB.prepare(
        "SELECT * FROM copos_items WHERE code = ? COLLATE NOCASE OR alt_code = ? COLLATE NOCASE"
      ).bind(raw, raw).first();
      if (row) fallback.set(raw, row);
    } catch (_) { /* ignore */ }
  }
  const resolved = new Map();
  for (const item of items) {
    if (resolved.has(item.upc)) continue;
    const candidates = candByRaw.get(item.upc) || [];
    const crossCandidates = crossByRaw.get(item.upc) || new Set();
    let match = null;
    let method = "";
    let matchCodes = new Set();
    for (const c of candidates) {
      if (byCode.has(c)) matchCodes.add(byCode.get(c).code);
      for (const row of byAlt.get(c) || []) matchCodes.add(row.code);
    }
    for (const c of candidates) {
      if (byCode.has(c)) {
        match = byCode.get(c);
        method = crossCandidates.has(c) ? "plu_suffix" : "code";
        break;
      }
      const altMatches = byAlt.get(c);
      if (altMatches && altMatches.length) {
        match = altMatches[0];
        method = crossCandidates.has(c) ? "plu_suffix" : "alt_code";
        break;
      }
    }
    if (!match && fallback.has(item.upc)) { match = fallback.get(item.upc); method = "fallback"; matchCodes.add(match.code); }
    resolved.set(item.upc, { row: match, method, match_count: matchCodes.size });
  }
  return resolved;
}

export async function handleBridgeLookup(request, env, url, auth, method = request.method) {
  if (!env || !env.COPOS_DB) {
    return apiError("config", "CoPOS source database is not configured.", 503);
  }
  const parsed = await parseLookupRequest(request, url, method);
  if (parsed.error) return parsed.error;
  const items = parsed.items;
  if (!auth) return apiError("unauthorized", "Sign in to look up CoPOS items.", 401);

  const catalog = await loadBridgeCatalog(env);
  const dbBySlug = new Map((catalog.databases || []).map((d) => [d.slug, d]));
  for (const item of items) {
    if (!item.db) continue;
    if (!dbBySlug.has(item.db)) {
      return apiError("bad_input", `Unknown inventory database: ${item.db}`, 400);
    }
    if (!canAccessAisle(auth, item.db, "read")) {
      return apiError("forbidden", `You do not have read access to aisle database '${item.db}'.`, 403);
    }
  }

  const [categoriesByCode, localRows, coposMatches] = await Promise.all([
    loadCategoriesByCode(env),
    loadLocalInventoryRows(env, items),
    loadCoposMatches(env, items),
  ]);
  const mapping = effectiveCategoryMapping(catalog, {});
  const outItems = [];
  const counts = { requested: items.length, matched: 0, not_in_inventory: 0, not_in_copos: 0, missing: 0 };

  items.forEach((item, idx) => {
    const local = localRows.get(idx) || null;
    const match = coposMatches.get(item.upc) || { row: null, method: "", match_count: 0 };
    const normalized = match.row ? normalizeCoposItem(match.row) : null;
    const candidate = normalized
      ? coposLookupCandidate(normalized, local, {
        mapping, categories_by_code: categoriesByCode, categories: catalog.categories || [],
      })
      : null;
    let status = "missing";
    if (local && normalized) status = "matched";
    else if (normalized) status = "not_in_inventory";
    else if (local) status = "not_in_copos";
    counts[status] += 1;
    const dbLabel = item.db ? ((dbBySlug.get(item.db) || {}).label || item.db) : "";
    const warnings = [];
    if (!local) {
      warnings.push(`UPC not found in ${dbLabel || "the target database"} — add it with a scan or bridge import first.`);
    }
    if (!normalized) warnings.push("UPC not found in the CoPOS source database.");
    if (candidate && candidate.category_unmapped) {
      warnings.push(`CoPOS category code ${candidate.copos_category_code || "(blank)"} is not mapped to a preset inventory category.`);
    }
    if (match.match_count > 1) {
      warnings.push(`Multiple CoPOS rows matched this UPC (${match.match_count}); showing ${match.row?.code || "the first match"}.`);
    }
    outItems.push({
      input_upc: item.upc,
      upc: local ? local.upc : item.upc,
      db_slug: item.db || "",
      db_label: dbLabel,
      status,
      match_method: match.method || "",
      match_count: match.match_count || 0,
      local: local ? {
        upc: local.upc, db_slug: local.db_slug,
        title: local.title || "", brand: local.brand || "", vendor: local.vendor || "",
        category: local.category || "", size: local.size || "",
        srp: local.srp === null || local.srp === undefined ? null : Number(local.srp),
        cost: local.cost === null || local.cost === undefined ? null : Number(local.cost),
        quantity_on_hand: Number(local.quantity_on_hand || 0),
        shelf_stock: Number(local.shelf_stock || 0),
        back_stock: Number(local.back_stock || 0),
        rev: Number(local.rev || 0),
        updated_at: local.updated_at || "", updated_by: local.updated_by || "",
      } : null,
      copos: candidate ? candidate.copos : null,
      candidates: candidate ? candidate.candidates : null,
      copos_category_mapped: candidate ? candidate.copos_category_mapped : false,
      copos_category_code: candidate ? candidate.copos_category_code : "",
      category_unmapped: candidate ? candidate.category_unmapped : false,
      warnings,
    });
  });

  return json({
    ok: true,
    source: "copos-tracker-db",
    inventory_source: "spoilage-tracker-db",
    fields: lookupFieldSpecs(),
    items: outItems,
    counts,
    generated_at: nowIso(),
  });
}
