// Sync endpoints: change feed + bulk inventory import (backup restore / seeding).

import { json, apiError, readJson, nowIso, slugify, nextRev, getSyncRev } from "./util.js";
import { logActivity, actorLabel } from "./users.js";
import { changedUpdateFields, mergeFieldMeta } from "./fields.js";
import { mapProduct } from "./inventory.js";

export async function handleSyncChanges(env, url) {
  const since = Math.max(0, Number.parseInt(url.searchParams.get("since") || "0", 10) || 0);
  const [dbs, cats, prods, exps] = await Promise.all([
    env.DB.prepare("SELECT * FROM inventory_databases WHERE rev > ? ORDER BY rev ASC").bind(since).all(),
    env.DB.prepare("SELECT * FROM inventory_categories WHERE rev > ? ORDER BY rev ASC").bind(since).all(),
    env.DB.prepare("SELECT * FROM inventory_products WHERE rev > ? ORDER BY rev ASC").bind(since).all(),
    env.DB.prepare("SELECT * FROM expirations WHERE rev > ? ORDER BY rev ASC").bind(since).all(),
  ]);
  const rev = await getSyncRev(env);
  return json({
    since,
    rev,
    inventory_databases: dbs.results || [],
    inventory_categories: cats.results || [],
    inventory_products: prods.results || [],
    expirations: exps.results || [],
  });
}

const PRODUCT_COLS = [
  "db_slug", "upc", "title", "brand", "vendor", "description", "category",
  "gpc_category", "size", "image_url", "srp", "cost", "shelf_stock",
  "back_stock", "discontinued", "manually_populated", "allergens", "ingredients", "nutriments", "lookup_status",
  "lookup_sources", "quantity_on_hand", "last_scanned_at", "created_at",
  "updated_at", "rev", "deleted",
];

async function runBatch(env, stmts, size = 80) {
  for (let i = 0; i < stmts.length; i += size) {
    await env.DB.batch(stmts.slice(i, i + size));
  }
}

export async function handleSyncInventory(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const databases = Array.isArray(body.databases) ? body.databases : [];
  const categories = Array.isArray(body.categories) ? body.categories : [];
  const products = Array.isArray(body.products) ? body.products : [];
  const now = nowIso();
  const out = { ok: true, databases: 0, categories: 0, products: 0, skipped: 0 };

  // Databases
  for (const d of databases) {
    const label = String(d?.label || d?.slug || "").replace(/\s+/g, " ").trim();
    if (!label) continue;
    const slug = String(d.slug || slugify(label)).trim();
    const sortOrder = Number.isFinite(Number(d.sort_order)) ? Number(d.sort_order) : 0;
    const rev = await nextRev(env);
    const stmt = env.DB.prepare(
      `INSERT INTO inventory_databases
         (slug, label, sort_order, created_at, updated_at, rev, deleted)
       VALUES (?, ?, ?, ?, ?, ?, 0)
       ON CONFLICT(slug) DO UPDATE SET
         label = excluded.label, sort_order = excluded.sort_order,
         updated_at = excluded.updated_at, rev = excluded.rev, deleted = 0`
    ).bind(slug, label, sortOrder, d.created_at || now, d.updated_at || now, rev);
    await stmt.run();
    out.databases += 1;
  }

  // Categories
  if (categories.length) {
    const rev = await nextRev(env);
    const stmts = [];
    for (const raw of categories) {
      const name = String(raw || "").replace(/\s+/g, " ").trim();
      if (!name) continue;
      stmts.push(env.DB.prepare(
        "INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES (?, ?, ?, 0)"
      ).bind(name, now, rev));
    }
    await runBatch(env, stmts);
    out.categories = stmts.length;
  }

  // Products (chunks share one revision number per chunk; change feed returns all rows)
  const clean = [];
  for (const p of products) {
    const dbSlug = String(p?.db_slug || "").trim();
    const upc = String(p?.upc || "").trim();
    if (!dbSlug || !/^\d+$/.test(upc)) { out.skipped += 1; continue; }
    clean.push({ ...p, db_slug: dbSlug, upc });
  }
  const placeholders = PRODUCT_COLS.map(() => "?").join(", ");
  const updateCols = PRODUCT_COLS.slice(2).map((c) => `${c} = excluded.${c}`).join(", ");
  const sql = `INSERT INTO inventory_products (${PRODUCT_COLS.join(", ")})
    VALUES (${placeholders})
    ON CONFLICT(db_slug, upc) DO UPDATE SET ${updateCols}`;
  const text = (v) => (v === null || v === undefined ? "" : String(v));
  const numOrNull = (v) => {
    if (v === null || v === undefined || v === "") return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  };
  const rows = clean.map((p) => {
    const nowStamp = now;
    const qtyRaw = Math.trunc(Number(p.quantity_on_hand) || 0);
    const qty = Math.max(-100000000, Math.min(100000000, qtyRaw));
    let shelf;
    let back;
    if (qty < 0) {
      shelf = qty;
      back = 0;
    } else {
      const shelfRaw = p.shelf_stock;
      shelf = shelfRaw === null || shelfRaw === undefined ? qty
        : Math.max(0, Math.trunc(Number(shelfRaw) || 0));
      const backRaw = p.back_stock;
      back = backRaw === null || backRaw === undefined ? 0
        : Math.max(0, Math.trunc(Number(backRaw) || 0));
    }
    const srp = p.srp !== undefined && p.srp !== null && p.srp !== ""
      ? p.srp : (p.highest_price !== undefined && p.highest_price !== null
        ? p.highest_price : p.lowest_price);
    const vendor = p.vendor !== undefined && p.vendor !== null && p.vendor !== ""
      ? p.vendor : p.manufacturer;
    return [
      p.db_slug, p.upc,
      text(p.title), text(p.brand), text(vendor), text(p.description),
      text(p.category), text(p.gpc_category), text(p.size),
      text(p.image_url), numOrNull(srp), numOrNull(p.cost), shelf, back,
      Number(p.discontinued || 0) ? 1 : 0,
      Number(p.manually_populated || 0) ? 1 : 0,
      text(p.allergens), text(p.ingredients), text(p.nutriments),
      text(p.lookup_status || "not_found"), text(p.lookup_sources),
      qty,
      text(p.last_scanned_at), text(p.created_at) || nowStamp,
      text(p.updated_at) || nowStamp, 0, Number(p.deleted || 0) ? 1 : 0,
    ];
  });

  for (let i = 0; i < rows.length; i += 80) {
    const chunk = rows.slice(i, i + 80);
    const rev = await nextRev(env);
    const stmts = chunk.map((r) => {
      const vals = [...r];
      vals[vals.length - 2] = rev; // rev column
      return env.DB.prepare(sql).bind(...vals);
    });
    await env.DB.batch(stmts);
    out.products += chunk.length;
  }

  return json(out);
}


// ---------------------------------------------------------------------------
// Safe additive sync for multi-user catalog backups (Sync Data)
// ---------------------------------------------------------------------------

async function batchChangeCount(env, stmts, size = 80) {
  let added = 0;
  for (let i = 0; i < stmts.length; i += size) {
    const chunk = stmts.slice(i, i + size);
    const results = await env.DB.batch(chunk);
    for (const r of results || []) added += Number(r?.meta?.changes || 0);
  }
  return added;
}

export async function handleSyncInventoryExport(env) {
  const [dbs, catRows, usedRows, prods] = await Promise.all([
    env.DB.prepare(
      `SELECT slug, label, sort_order, created_at, updated_at, rev
         FROM inventory_databases WHERE deleted = 0
        ORDER BY sort_order, label COLLATE NOCASE`
    ).all(),
    env.DB.prepare(
      "SELECT name FROM inventory_categories WHERE deleted = 0 ORDER BY name COLLATE NOCASE"
    ).all(),
    env.DB.prepare(
      "SELECT DISTINCT category FROM inventory_products WHERE deleted = 0 AND category <> ''"
    ).all(),
    env.DB.prepare(
      "SELECT * FROM inventory_products WHERE deleted = 0 ORDER BY db_slug, upc"
    ).all(),
  ]);
  const byLower = new Map();
  for (const r of [...(catRows.results || []), ...(usedRows.results || [])]) {
    const name = String(r.name || r.category || "").trim();
    if (name && !byLower.has(name.toLowerCase())) byLower.set(name.toLowerCase(), name);
  }
  return json({
    ok: true,
    rev: await getSyncRev(env),
    databases: dbs.results || [],
    categories: [...byLower.values()].sort((a, b) => a.localeCompare(b)),
    products: prods.results || [],
  });
}

export async function handleSyncInventoryAdd(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const databases = Array.isArray(body.databases) ? body.databases : [];
  const categories = Array.isArray(body.categories) ? body.categories : [];
  const products = Array.isArray(body.products) ? body.products : [];
  const now = nowIso();
  const out = {
    ok: true, databases_added: 0, databases_skipped: 0,
    categories_added: 0, products_added: 0, products_skipped: 0,
  };

  // Databases: add missing only; never overwrite labels/order/deleted state.
  const dbRows = await env.DB.prepare(
    "SELECT slug, deleted FROM inventory_databases"
  ).all();
  const dbState = new Map((dbRows.results || []).map((r) => [String(r.slug), Number(r.deleted || 0) === 0]));
  const activeSlugs = new Set([...dbState.entries()].filter(([, active]) => active).map(([slug]) => slug));
  for (const d of databases) {
    const label = String(d?.label || d?.slug || "").replace(/\s+/g, " ").trim();
    if (!label) { out.databases_skipped += 1; continue; }
    const slug = String(d?.slug || slugify(label)).trim();
    if (!slug) { out.databases_skipped += 1; continue; }
    if (dbState.has(slug)) { out.databases_skipped += 1; continue; }
    const sortOrder = Number.isFinite(Number(d.sort_order)) ? Number(d.sort_order) : 0;
    const rev = await nextRev(env);
    const res = await env.DB.prepare(
      `INSERT OR IGNORE INTO inventory_databases
         (slug, label, sort_order, created_at, updated_at, rev, deleted)
       VALUES (?, ?, ?, ?, ?, ?, 0)`
    ).bind(slug, label, sortOrder, d.created_at || now, d.updated_at || now, rev).run();
    if (Number(res.meta?.changes || 0) > 0) {
      out.databases_added += 1;
      dbState.set(slug, true);
      activeSlugs.add(slug);
    } else {
      out.databases_skipped += 1;
    }
  }

  // Categories: add missing only.
  const catNames = [];
  for (const raw of categories) {
    const name = String(raw || "").replace(/\s+/g, " ").trim();
    if (name) catNames.push(name);
  }
  if (catNames.length) {
    const rev = await nextRev(env);
    const stmts = catNames.map((name) => env.DB.prepare(
      "INSERT OR IGNORE INTO inventory_categories (name, created_at, rev, deleted) VALUES (?, ?, ?, 0)"
    ).bind(name, now, rev));
    out.categories_added = await batchChangeCount(env, stmts);
  }

  // Products: add entirely new (db_slug, upc) rows only. Existing cloud rows
  // (including soft-deleted tombstones) are never modified — safe for
  // concurrent multi-user scans/edits and local backups with stale counts.
  const clean = [];
  for (const p of products) {
    const dbSlug = String(p?.db_slug || "").trim();
    const upc = String(p?.upc || "").trim();
    if (!dbSlug || !/^\d+$/.test(upc) || !activeSlugs.has(dbSlug)) {
      out.products_skipped += 1;
      continue;
    }
    clean.push({ ...p, db_slug: dbSlug, upc });
  }
  const placeholders = PRODUCT_COLS.map(() => "?").join(", ");
  const sql = `INSERT INTO inventory_products (${PRODUCT_COLS.join(", ")})
    VALUES (${placeholders})
    ON CONFLICT(db_slug, upc) DO NOTHING`;
  const text = (v) => (v === null || v === undefined ? "" : String(v));
  const numOrNull = (v) => {
    if (v === null || v === undefined || v === "") return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  };
  const rows = clean.map((p) => {
    const qtyRaw = Math.trunc(Number(p.quantity_on_hand) || 0);
    const qty = Math.max(-100000000, Math.min(100000000, qtyRaw));
    let shelf;
    let back;
    if (qty < 0) {
      shelf = qty;
      back = 0;
    } else {
      const shelfRaw = p.shelf_stock;
      shelf = shelfRaw === null || shelfRaw === undefined ? qty
        : Math.max(0, Math.trunc(Number(shelfRaw) || 0));
      const backRaw = p.back_stock;
      back = backRaw === null || backRaw === undefined ? 0
        : Math.max(0, Math.trunc(Number(backRaw) || 0));
    }
    const srp = p.srp !== undefined && p.srp !== null && p.srp !== ""
      ? p.srp : (p.highest_price !== undefined && p.highest_price !== null
        ? p.highest_price : p.lowest_price);
    const vendor = p.vendor !== undefined && p.vendor !== null && p.vendor !== ""
      ? p.vendor : p.manufacturer;
    return [
      p.db_slug, p.upc,
      text(p.title), text(p.brand), text(vendor), text(p.description),
      text(p.category), text(p.gpc_category), text(p.size),
      text(p.image_url), numOrNull(srp), numOrNull(p.cost), shelf, back,
      Number(p.discontinued || 0) ? 1 : 0,
      Number(p.manually_populated || 0) ? 1 : 0,
      text(p.allergens), text(p.ingredients), text(p.nutriments),
      text(p.lookup_status || "not_found"), text(p.lookup_sources),
      qty,
      text(p.last_scanned_at), text(p.created_at) || now,
      text(p.updated_at) || now, 0, 0,
    ];
  });
  let added = 0;
  for (let i = 0; i < rows.length; i += 80) {
    const chunk = rows.slice(i, i + 80);
    const rev = await nextRev(env);
    const stmts = chunk.map((r) => {
      const vals = [...r];
      vals[vals.length - 2] = rev; // rev column (deleted stays 0)
      return env.DB.prepare(sql).bind(...vals);
    });
    added += await batchChangeCount(env, stmts, 80);
  }
  out.products_added = added;
  out.products_skipped += clean.length - added;
  await logActivity(env, auth, "sync-add", {
    detail: `additive sync by ${actorLabel(auth)}: +${out.databases_added} db, +${out.categories_added} categories, +${out.products_added} products (${out.products_skipped} skipped)`,
  });
  return json(out);
}


// ---------------------------------------------------------------------------
// Desktop lookup-result propagation: fill empty cloud fields, mark lookup
// found, and clear the matching cloud lookup-queue job so the web worker does
// not keep retrying items the desktop already resolved.
// ---------------------------------------------------------------------------

const LOOKUP_TEXT_FIELDS = [
  "title", "brand", "vendor", "description", "category", "gpc_category",
  "size", "image_url", "allergens", "ingredients", "nutriments",
];
const LOOKUP_PRICE_FIELDS = ["srp", "cost"];

export async function handleSyncInventoryLookup(request, env, auth = null) {
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const rawItems = Array.isArray(body.items) ? body.items : [body];
  if (rawItems.length > 200) {
    return apiError("bad_input", "Too many lookup results in one batch (max 200).", 400);
  }
  const now = nowIso();
  const actor = actorLabel(auth) || "desktop-sync";
  const out = {
    ok: true, processed: 0, updated: 0, cleared: 0, skipped: 0, results: [],
  };
  for (const raw of rawItems) {
    const dbSlug = String(raw?.db_slug || raw?.db || "").trim();
    const upc = String(raw?.upc || "").trim();
    if (!dbSlug || !/^\d{4,24}$/.test(upc)) {
      out.skipped += 1;
      continue;
    }
    const row = await env.DB.prepare(
      "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ? AND deleted = 0"
    ).bind(dbSlug, upc).first();
    if (!row) {
      out.skipped += 1;
      out.results.push({ db_slug: dbSlug, upc, status: "missing", updated: false, cleared: false });
      continue;
    }
    out.processed += 1;
    const info = raw?.info && typeof raw.info === "object" ? raw.info : {};
    const found = raw?.status === "found" || raw?.lookup_status === "found"
      || info.lookup_status === "found";
    const status = found ? "found" : "not_found";
    const updates = {};
    if (found) {
      for (const field of LOOKUP_TEXT_FIELDS) {
        const val = cleanLookupText(info[field]);
        if (val && !String(row[field] || "").trim()) updates[field] = val;
      }
      for (const field of LOOKUP_PRICE_FIELDS) {
        const rawVal = info[field];
        if (rawVal === null || rawVal === undefined || String(rawVal).trim() === "") continue;
        const n = Number(rawVal);
        if (!Number.isFinite(n) || n < 0) continue;
        if (row[field] === null || row[field] === undefined || row[field] === "") {
          updates[field] = n;
        }
      }
      if (row.lookup_status !== "found") updates.lookup_status = "found";
      const existingSources = String(row.lookup_sources || "").split(",")
        .map((x) => x.trim()).filter(Boolean);
      const rawSources = Array.isArray(raw?.sources) ? raw.sources
        : Array.isArray(raw?.lookup_sources) ? raw.lookup_sources
        : String(raw?.lookup_sources || "").split(",");
      const sources = [...existingSources];
      for (const src of rawSources) {
        const one = cleanLookupText(src).slice(0, 40);
        if (one && !sources.includes(one)) sources.push(one);
      }
      if (sources.length && sources.join(",") !== String(row.lookup_sources || "")) {
        updates.lookup_sources = sources.join(",");
      }
    }
    let product = row;
    let updated = false;
    if (Object.keys(updates).length) {
      const rev = await nextRev(env);
      const changed = changedUpdateFields(row, updates);
      const write = {
        ...updates, updated_at: now,
        updated_by: found ? "Online lookup" : actor, rev,
      };
      if (changed.length) {
        write.field_updates = mergeFieldMeta(
          row.field_updates, changed, found ? "Online lookup" : actor, now, rev
        );
      }
      const sets = Object.keys(write).map((key) => `${key} = ?`).join(", ");
      const res = await env.DB.prepare(
        `UPDATE inventory_products SET ${sets}
          WHERE db_slug = ? AND upc = ? AND deleted = 0 AND rev = ?`
      ).bind(...Object.values(write), dbSlug, upc, Number(row.rev || 0)).run();
      if (Number(res.meta?.changes || 0) > 0) {
        product = await env.DB.prepare(
          "SELECT * FROM inventory_products WHERE db_slug = ? AND upc = ?"
        ).bind(dbSlug, upc).first();
        out.updated += 1;
        updated = true;
      } else {
        out.skipped += 1;
        out.results.push({
          db_slug: dbSlug, upc, status: "conflict", updated: false,
          cleared: false, product: mapProduct(row),
        });
        continue;
      }
    }
    const shouldClear = found || raw?.clear_queue === true;
    let cleared = false;
    if (shouldClear) {
      const del = await env.DB.prepare(
        "DELETE FROM inventory_lookup_queue WHERE db_slug = ? AND upc = ?"
      ).bind(dbSlug, upc).run();
      cleared = Number(del.meta?.changes || 0) > 0;
      if (cleared) out.cleared += 1;
    }
    out.results.push({
      db_slug: dbSlug, upc, status, updated, cleared,
      product: product ? mapProduct(product) : null,
    });
  }
  if (out.updated || out.cleared) {
    await logActivity(env, auth, "sync-lookup", {
      detail: `desktop lookup sync: updated ${out.updated}, cleared ${out.cleared} queue job(s)`,
    });
  }
  return json(out);
}

function cleanLookupText(value) {
  if (value === null || value === undefined) return "";
  return String(value).replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim().slice(0, 2000);
}
