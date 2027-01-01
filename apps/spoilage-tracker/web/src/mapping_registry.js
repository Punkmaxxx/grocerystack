// Shared mapping registry API: categories, aisle/location map, PLU aliases and
// field provenance stored centrally in spoilage-tracker-db (migration 0025).
import { json, apiError, readJson, nowIso, hasPermission } from "./util.js";
import {
  normalizeRegistry, normalizeCategoryEntry, normalizeLocationEntry,
  normalizeAliasEntry, normalizeProvenanceEntry, registrySummary, REGISTRY_DEFAULTS,
} from "../public/co-pos/lib/registry.js";

const clean = (v, max = 200) => String(v === null || v === undefined ? "" : v).trim().slice(0, max);

function actorOf(auth) {
  return clean(auth && (auth.display_name || auth.username || auth.name) || "Mapping Registry", 80);
}

async function logMappingActivity(env, auth, action, detail) {
  try {
    const now = nowIso();
    await env.DB.prepare(
      "INSERT INTO activity_log (at, actor, actor_role, device, action, db_slug, target, detail) VALUES (?, ?, ?, '', ?, '', ?, ?)"
    ).bind(now, actorOf(auth), clean(auth && auth.role || "", 40), "mapping-registry", action, clean(detail, 1000)).run();
  } catch (_) { /* logging must not break mapping writes */ }
}

function canEdit(auth) {
  if (!auth) return false;
  return hasPermission(auth, "canImportData") || hasPermission(auth, "canEditProductMetadata")
    || hasPermission(auth, "canManageCategoryChanges");
}

function parseSettingsValue(key, raw) {
  if (raw === undefined || raw === null) return "";
  if (key === "random_weight_categories") {
    if (Array.isArray(raw)) return raw;
    try { const p = JSON.parse(String(raw)); return Array.isArray(p) ? p : []; } catch (_) { return String(raw).split(/[,;]+/).map((s) => s.trim()).filter(Boolean); }
  }
  if (key === "default_margin") {
    const n = Number(raw);
    return Number.isFinite(n) ? n : 33;
  }
  return String(raw);
}

function serializeSetting(key, value) {
  if (key === "random_weight_categories" && Array.isArray(value)) return JSON.stringify(value);
  if (value === undefined || value === null) return "";
  return String(value);
}

export async function loadRegistry(env) {
  const defaults = { ...REGISTRY_DEFAULTS };
  try {
    const sres = await env.DB.prepare("SELECT key, value FROM mapping_registry_settings").all();
    for (const row of sres.results || []) {
      if (row.key in defaults || row.key === "random_weight_categories") {
        defaults[row.key] = parseSettingsValue(row.key, row.value);
      }
    }
  } catch (err) {
    if (String(err?.message || err).includes("no such table")) {
      throw new Error("Mapping registry is unavailable until migration 0025 is applied.");
    }
    throw err;
  }
  const [cats, locs, aliases, prov] = await Promise.all([
    env.DB.prepare("SELECT * FROM mapping_registry_categories ORDER BY name COLLATE NOCASE").all().catch(() => ({ results: [] })),
    env.DB.prepare("SELECT * FROM mapping_registry_locations ORDER BY db_slug COLLATE NOCASE").all().catch(() => ({ results: [] })),
    env.DB.prepare("SELECT * FROM mapping_registry_aliases ORDER BY id").all().catch(() => ({ results: [] })),
    env.DB.prepare("SELECT * FROM mapping_registry_provenance ORDER BY id DESC LIMIT 1000").all().catch(() => ({ results: [] })),
  ]);
  const categories = {};
  for (const row of cats.results || []) {
    categories[clean(row.name)] = {
      code: clean(row.code, 8), description: clean(row.description, 30),
      department: clean(row.department, 4) || "1", food: clean(row.food, 1) || "Y",
      random_weight: clean(row.random_weight, 1) || "N", margin: Number(row.margin ?? 33),
      active: Number(row.active) === 0 ? 0 : 1, updated_at: clean(row.updated_at),
      updated_by: clean(row.updated_by), rev: Number(row.rev || 0),
    };
  }
  const locations = {};
  for (const row of locs.results || []) {
    const e = normalizeLocationEntry(row);
    locations[e.db_slug] = { ...e, updated_at: clean(row.updated_at), updated_by: clean(row.updated_by), rev: Number(row.rev || 0) };
  }
  const plu_aliases = (aliases.results || []).map((r) => normalizeAliasEntry(r)).filter((a) => a.canonical_key && a.alias_code);
  const field_provenance = (prov.results || []).map((r) => normalizeProvenanceEntry(r)).filter((p) => p.entity_key && p.field_name && p.source_system);
  const reg = normalizeRegistry({ defaults, categories, locations, plu_aliases, field_provenance });
  return { ...reg, summary: registrySummary(reg) };
}

async function upsertCategory(env, auth, name, entry) {
  const nm = clean(name, 160);
  if (!nm) throw new Error("Category name is required.");
  const e = normalizeCategoryEntry({ ...(entry || {}), name: nm });
  const now = nowIso(), actor = actorOf(auth);
  await env.DB.prepare(
    `INSERT INTO mapping_registry_categories
       (name, code, description, department, food, random_weight, margin, active, updated_at, updated_by, rev)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
     ON CONFLICT(name) DO UPDATE SET
       code=excluded.code, description=excluded.description, department=excluded.department,
       food=excluded.food, random_weight=excluded.random_weight, margin=excluded.margin,
       active=excluded.active, updated_at=excluded.updated_at, updated_by=excluded.updated_by,
       rev=mapping_registry_categories.rev + 1`
  ).bind(nm, e.code, e.description, e.department, e.food, e.random_weight, e.margin, e.active, now, actor).run();
}

async function upsertLocation(env, auth, entry) {
  const e = normalizeLocationEntry(entry || {});
  if (!e.db_slug) throw new Error("db_slug is required.");
  const now = nowIso(), actor = actorOf(auth);
  await env.DB.prepare(
    `INSERT INTO mapping_registry_locations
       (db_slug, db_label, copos_department, copos_location, note, active, updated_at, updated_by, rev)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
     ON CONFLICT(db_slug) DO UPDATE SET
       db_label=excluded.db_label, copos_department=excluded.copos_department,
       copos_location=excluded.copos_location, note=excluded.note, active=excluded.active,
       updated_at=excluded.updated_at, updated_by=excluded.updated_by,
       rev=mapping_registry_locations.rev + 1`
  ).bind(e.db_slug, e.db_label, e.copos_department, e.copos_location, e.note, e.active, now, actor).run();
}

async function upsertAlias(env, auth, entry) {
  const e = normalizeAliasEntry(entry || {});
  if (!e.canonical_key || !e.alias_code) throw new Error("canonical_key and alias_code are required.");
  const now = nowIso(), actor = actorOf(auth);
  const existing = e.id ? await env.DB.prepare("SELECT id FROM mapping_registry_aliases WHERE id = ?").bind(e.id).first() : null;
  if (existing) {
    await env.DB.prepare(
      `UPDATE mapping_registry_aliases SET canonical_key=?, alias_code=?, alias_kind=?, label=?, note=?,
         active=?, updated_at=?, updated_by=?, rev=rev + 1 WHERE id=?`
    ).bind(e.canonical_key, e.alias_code, e.alias_kind, e.label, e.note, e.active, now, actor, e.id).run();
    return Number(e.id);
  }
  await env.DB.prepare(
    `INSERT INTO mapping_registry_aliases
       (canonical_key, alias_code, alias_kind, label, note, active, created_at, updated_at, updated_by, rev)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
     ON CONFLICT(canonical_key, alias_code) DO UPDATE SET
       alias_kind=excluded.alias_kind, label=excluded.label, note=excluded.note, active=excluded.active,
       updated_at=excluded.updated_at, updated_by=excluded.updated_by,
       rev=mapping_registry_aliases.rev + 1`
  ).bind(e.canonical_key, e.alias_code, e.alias_kind, e.label, e.note, e.active, now, now, actor).run();
  const row = await env.DB.prepare("SELECT id FROM mapping_registry_aliases WHERE canonical_key=? AND alias_code=?")
    .bind(e.canonical_key, e.alias_code).first();
  return Number(row?.id || 0);
}

async function upsertProvenance(env, auth, entry) {
  const e = normalizeProvenanceEntry(entry || {});
  if (!e.entity_key || !e.field_name || !e.source_system) {
    throw new Error("entity_key, field_name and source_system are required.");
  }
  const now = nowIso(), actor = actorOf(auth);
  await env.DB.prepare(
    `INSERT INTO mapping_registry_provenance
       (entity_type, entity_key, field_name, value, source_system, source_ref, confidence,
        seen_at, updated_at, updated_by)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(entity_type, entity_key, field_name, source_system, source_ref) DO UPDATE SET
       value=excluded.value, confidence=excluded.confidence, seen_at=excluded.seen_at,
       updated_at=excluded.updated_at, updated_by=excluded.updated_by`
  ).bind(e.entity_type, e.entity_key, e.field_name, e.value, e.source_system, e.source_ref,
    e.confidence, e.seen_at || now, now, actor).run();
}

async function upsertSetting(env, auth, key, value) {
  const k = clean(key, 80);
  if (!k) throw new Error("Setting key is required.");
  const now = nowIso(), actor = actorOf(auth);
  await env.DB.prepare(
    `INSERT INTO mapping_registry_settings(key, value, updated_at, updated_by, rev)
     VALUES (?, ?, ?, ?, 1)
     ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at,
       updated_by=excluded.updated_by, rev=mapping_registry_settings.rev + 1`
  ).bind(k, serializeSetting(k, value), now, actor).run();
}

export async function handleRegistryGet(env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  try {
    const registry = await loadRegistry(env);
    return json({ ok: true, ...registry });
  } catch (err) {
    const msg = String(err?.message || err);
    if (msg.includes("no such table") || msg.includes("migration 0025")) {
      return apiError("registry_unavailable", "Mapping registry is unavailable until migration 0025 is applied.", 503);
    }
    return apiError("registry_failed", msg, 500);
  }
}

export async function handleRegistryWrite(request, env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  if (!canEdit(auth)) return apiError("forbidden", "Your account does not have permission to edit the mapping registry.", 403);
  const action = clean(url.searchParams.get("action") || "", 40);
  try {
    if (action === "category") {
      const body = await readJson(request);
      if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
      if (request.method === "DELETE") {
        const catName = clean(body.name || url.searchParams.get("name"), 120);
        if (!catName) return apiError("bad_input", "Category name is required to delete.", 400);
        await upsertCategory(env, auth, catName, { ...(body.entry || {}), active: 0 });
        await logMappingActivity(env, auth, "delete-category", catName);
      } else {
        await upsertCategory(env, auth, body.name, body.entry || body);
        await logMappingActivity(env, auth, "save-category", clean(body.name || ""));
      }
    } else if (action === "location") {
      const body = await readJson(request);
      if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
      if (request.method === "DELETE") {
        const slug = clean(body.db_slug || url.searchParams.get("db_slug") || body.slug, 120).toLowerCase();
        if (!slug) return apiError("bad_input", "db_slug is required to delete a location mapping.", 400);
        const cur = await env.DB.prepare("SELECT * FROM mapping_registry_locations WHERE db_slug=?").bind(slug).first();
        await upsertLocation(env, auth, { ...(cur || { db_slug: slug }), active: 0 });
        await logMappingActivity(env, auth, "delete-location", slug);
      } else {
        await upsertLocation(env, auth, body.entry || body);
        await logMappingActivity(env, auth, "save-location", clean(body.db_slug || body.slug, 120));
      }
    } else if (action === "alias") {
      const body = await readJson(request);
      if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
      if (request.method === "DELETE") {
        const id = Number(body.id || url.searchParams.get("id") || 0);
        if (id > 0) {
          await env.DB.prepare("UPDATE mapping_registry_aliases SET active=0, updated_at=?, rev=rev+1 WHERE id=?")
            .bind(nowIso(), id).run();
          await logMappingActivity(env, auth, "delete-alias", `id=${id}`);
        } else {
          const key = clean(body.canonical_key || url.searchParams.get("canonical_key"), 80);
          const alias = clean(body.alias_code || url.searchParams.get("alias_code"), 80);
          if (!key || !alias) return apiError("bad_input", "Alias id or canonical_key and alias_code are required to delete.", 400);
          await env.DB.prepare("UPDATE mapping_registry_aliases SET active=0, updated_at=?, rev=rev+1 WHERE canonical_key=? AND alias_code=?")
            .bind(nowIso(), key, alias).run();
          await logMappingActivity(env, auth, "delete-alias", `${key}->${alias}`);
        }
      } else {
        const id = await upsertAlias(env, auth, body.entry || body);
        await logMappingActivity(env, auth, "save-alias", `${clean(body.canonical_key || body.alias_code || "")}`);
        const registry = await loadRegistry(env);
        return json({ ok: true, id, ...registry });
      }
    } else if (action === "provenance") {
      const body = await readJson(request);
      if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
      if (request.method === "DELETE") {
        const id = Number(body.id || url.searchParams.get("id") || 0);
        if (id > 0) await env.DB.prepare("DELETE FROM mapping_registry_provenance WHERE id=?").bind(id).run();
        await logMappingActivity(env, auth, "delete-provenance", String(id));
      } else {
        await upsertProvenance(env, auth, body.entry || body);
        await logMappingActivity(env, auth, "save-provenance",
          `${clean(body.entity_type || "product")}:${clean(body.entity_key || "")}:${clean(body.field_name || "")}`);
      }
    } else if (action === "settings") {
      const body = await readJson(request);
      if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
      if (request.method === "DELETE") {
        const key = clean(body.key || url.searchParams.get("key"), 80);
        if (key) await env.DB.prepare("DELETE FROM mapping_registry_settings WHERE key=?").bind(key).run();
        await logMappingActivity(env, auth, "delete-setting", key);
      } else {
        await upsertSetting(env, auth, body.key, body.value);
        await logMappingActivity(env, auth, "save-setting", clean(body.key || ""));
      }
    } else if (action === "import") {
      const body = await readJson(request);
      if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
      const source = body.registry || body;
      const reg = normalizeRegistry(source);
      const mode = clean(body.mode || "merge", 20);
      // Upsert first; in replace mode only deactivate old entries missing from
      // the import AFTER all upserts succeed (avoids wiping the live registry
      // if an import fails midway).
      for (const [k, v] of Object.entries(reg.defaults || {})) await upsertSetting(env, auth, k, v);
      const importedCategories = Object.keys(reg.categories || {});
      for (const [name, entry] of Object.entries(reg.categories || {})) await upsertCategory(env, auth, name, entry);
      const importedLocations = Object.values(reg.locations || {}).map((e) => clean(e.db_slug || e.slug, 120).toLowerCase()).filter(Boolean);
      for (const entry of Object.values(reg.locations || {})) await upsertLocation(env, auth, entry);
      const importedAliases = new Set((reg.plu_aliases || []).map((e) => `${clean(e.canonical_key || "", 80)}\u0000${clean(e.alias_code || "", 80)}`));
      for (const entry of reg.plu_aliases || []) await upsertAlias(env, auth, entry);
      for (const entry of reg.field_provenance || []) await upsertProvenance(env, auth, entry);
      if (mode === "replace") {
        const stamp = nowIso();
        const catSet = new Set(importedCategories.map((n) => clean(n, 120)));
        const locSet = new Set(importedLocations);
        const curCats = await env.DB.prepare("SELECT name FROM mapping_registry_categories WHERE active=1").all();
        const curLocs = await env.DB.prepare("SELECT db_slug FROM mapping_registry_locations WHERE active=1").all();
        const curAliases = await env.DB.prepare("SELECT id, canonical_key, alias_code FROM mapping_registry_aliases WHERE active=1").all();
        const deactivate = [];
        for (const r of curCats.results || []) if (!catSet.has(clean(r.name, 120))) {
          deactivate.push(env.DB.prepare("UPDATE mapping_registry_categories SET active=0, updated_at=? WHERE name=?").bind(stamp, r.name));
        }
        for (const r of curLocs.results || []) if (!locSet.has(clean(r.db_slug, 120).toLowerCase())) {
          deactivate.push(env.DB.prepare("UPDATE mapping_registry_locations SET active=0, updated_at=? WHERE db_slug=?").bind(stamp, r.db_slug));
        }
        for (const r of curAliases.results || []) if (!importedAliases.has(`${clean(r.canonical_key, 80)}\u0000${clean(r.alias_code, 80)}`)) {
          deactivate.push(env.DB.prepare("UPDATE mapping_registry_aliases SET active=0, updated_at=?, rev=rev+1 WHERE id=?").bind(stamp, r.id));
        }
        for (let i = 0; i < deactivate.length; i += 40) await env.DB.batch(deactivate.slice(i, i + 40));
      }
      await logMappingActivity(env, auth, "import-registry",
        `mode=${mode}; categories=${Object.keys(reg.categories).length}; locations=${Object.keys(reg.locations).length}; aliases=${reg.plu_aliases.length}; provenance=${reg.field_provenance.length}`);
    } else {
      return apiError("bad_request", "Unknown registry action.", 400);
    }
    const registry = await loadRegistry(env);
    return json({ ok: true, ...registry });
  } catch (err) {
    const msg = String(err?.message || err);
    if (msg.includes("no such table") || msg.includes("migration 0025")) {
      return apiError("registry_unavailable", "Mapping registry is unavailable until migration 0025 is applied.", 503);
    }
    return apiError("registry_write_failed", msg, 500);
  }
}

export async function recordProvenance(env, auth, entries) {
  for (const entry of Array.isArray(entries) ? entries : [entries]) {
    if (!entry) continue;
    try { await upsertProvenance(env, auth, entry); } catch (_) { /* best-effort */ }
  }
}
