// Scenario Lab API: read-only what-if projections + saved shared scenario runs.
import { json, apiError, readJson, nowIso, hasPermission } from "./util.js";
import { logActivity } from "./users.js";
import { loadBridgeCatalog } from "./copos_bridge.js";
import { loadRegistry } from "./mapping_registry.js";
import {
  normalizeScenarioParams, scenarioParamsText, buildScenarioProjection,
} from "../public/co-pos/lib/scenario_lab.js";

const clean = (v, max = 200) => String(v === null || v === undefined ? "" : v).trim().slice(0, max);

function migrationGuard(err) {
  const msg = String(err?.message || err);
  if (msg.includes("no such table") || msg.includes("no such column")) {
    return apiError("scenario_lab_unavailable", "Scenario Lab is unavailable until migration 0028 is applied.", 503);
  }
  return null;
}

function todayDate(env) {
  try {
    return new Intl.DateTimeFormat("en-CA", { timeZone: env.STORE_TZ || "America/New_York" }).format(new Date());
  } catch (_) {
    return new Date().toISOString().slice(0, 10);
  }
}

async function ensureMigrated(env) {
  try {
    await env.DB.prepare("SELECT id FROM scenario_lab_runs LIMIT 1").first();
    return true;
  } catch (err) {
    throw Object.assign(new Error(String(err?.message || err)), { code: "scenario_lab_unavailable" });
  }
}

function parseJson(text) {
  if (!text) return {};
  try { return JSON.parse(text); } catch (_) { return {}; }
}

async function loadInputs(env, auth = null) {
  const [catalog, registry] = await Promise.all([
    loadBridgeCatalog(env, auth),
    loadRegistry(env).catch(() => null),
  ]);
  let coposItems = [];
  try {
    coposItems = (await env.COPOS_DB.prepare("SELECT * FROM copos_items ORDER BY code COLLATE NOCASE").all()).results || [];
  } catch (_) { coposItems = []; }
  let spoilageRows = [];
  try {
    spoilageRows = (await env.DB.prepare(
      `SELECT upc, expiration_date, quantity, thrown_away, location, entry_mode
         FROM expirations WHERE COALESCE(deleted, 0) = 0`
    ).all()).results || [];
  } catch (_) { spoilageRows = []; }
  return { catalog, registry, coposItems, spoilageRows };
}

function summarizeRun(r, includeResult = false) {
  const params = normalizeScenarioParams(parseJson(r.params_json));
  const result = parseJson(r.result_json);
  const out = {
    id: Number(r.id || 0), name: r.name || "", note: r.note || "",
    params, params_text: scenarioParamsText(params),
    horizon_days: Number(r.horizon_days || params.horizon_days),
    generation: result.generated_at || r.created_at || "",
    today: result.today || "",
    model_version: result.model_version || "linear-v1",
    baseline: result.baseline || null, scenario: result.scenario || null, delta: result.delta || null,
    rows_total: result.rows_total || 0,
    created_by_id: Number(r.created_by_id || 0), created_by_username: r.created_by_username || "",
    created_by_name: r.created_by_name || "", created_at: r.created_at || "",
    updated_at: r.updated_at || "", rev: Number(r.rev || 0),
    deleted: Number(r.deleted || 0),
  };
  if (includeResult) {
    out.result = result;
    out.rows = result.rows || [];
    out.highlights = result.highlights || {};
    out.by_category = result.by_category || [];
    out.by_aisle = result.by_aisle || [];
    out.assumptions = result.assumptions || "";
    out.params_text = result.params_text || out.params_text;
  }
  return out;
}

async function listRuns(env, limit = 50) {
  try {
    const res = await env.DB.prepare(
      `SELECT id, name, note, horizon_days, demand_change_pct, price_change_pct, cost_change_pct,
              shrink_change_pct, category, db_slugs_json, params_json, result_json, created_by_id,
              created_by_username, created_by_name, created_at, updated_at, rev, deleted
         FROM scenario_lab_runs WHERE deleted = 0 ORDER BY created_at DESC, id DESC LIMIT ?`
    ).bind(Math.max(1, Math.min(100, Number(limit) || 50))).all();
    return (res.results || []).map((r) => summarizeRun(r, false));
  } catch (_) {
    return [];
  }
}

function modelInfo() {
  return {
    version: "linear-v1",
    safe: "Read-only projections only. Preview and save never change inventory quantities, Spoilage lots, CoPOS items or prices.",
    formula: "Units = daily CoPOS sales rate × horizon × (1+demand%); Revenue = units × SRP × (1+price%); COGS = units × cost × (1+cost%); spoilage at risk from expiring lots uses FEFO capacity × (1+shrink%); stockout/reorder compare projected need to Barcode Inventory on-hand stock.",
    levers: ["horizon_days (1..365)", "demand_change_pct (-90..500)", "price_change_pct (-90..500)",
      "cost_change_pct (-90..500)", "shrink_change_pct (-100..500)", "category", "db_slugs"],
  };
}

function canSeeAllAisles(auth) {
  return Boolean(auth && (auth.role === "admin" || auth.via === "token" || !auth.aisles_restricted));
}

function forbidRestricted(auth) {
  if (canSeeAllAisles(auth)) return null;
  return apiError("forbidden", "Scenario Lab is a cross-aisle planning view; restricted accounts need all-aisle access.", 403);
}

export async function handleScenarioLabGet(env, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  if (!hasPermission(auth, "canUseWorkflow")) {
    return apiError("forbidden", "Your account does not have Scenario Lab access.", 403);
  }
  { const blocked = forbidRestricted(auth); if (blocked) return blocked; }
  try {
    await ensureMigrated(env);
    const catalog = await loadBridgeCatalog(env, auth);
    const categoryCounts = {}, aisleCounts = {};
    for (const p of catalog.products || []) {
      const cat = clean(p.category, 120) || "Uncategorized";
      categoryCounts[cat] = (categoryCounts[cat] || 0) + 1;
      const slug = clean(p.db_slug, 120);
      if (slug) aisleCounts[slug] = (aisleCounts[slug] || 0) + 1;
    }
    const runs = await listRuns(env, 50);
    return json({
      ok: true, generated_at: nowIso(), today: todayDate(env),
      defaults: normalizeScenarioParams({}), params_text: scenarioParamsText({}),
      model: modelInfo(),
      facets: {
        categories: Object.keys(categoryCounts).sort((a, b) => a.localeCompare(b)),
        category_counts: categoryCounts,
        databases: (catalog.databases || []).map((d) => ({
          slug: d.slug, label: d.label, count: aisleCounts[d.slug] || 0,
        })),
      },
      runs,
    });
  } catch (err) {
    return migrationGuard(err) || (err?.code === "scenario_lab_unavailable"
      ? apiError("scenario_lab_unavailable", "Scenario Lab is unavailable until migration 0028 is applied.", 503)
      : apiError("scenario_lab_failed", String(err?.message || err), 500));
  }
}

export async function handleScenarioLabPreview(request, env, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  if (!hasPermission(auth, "canUseWorkflow")) {
    return apiError("forbidden", "Your account does not have Scenario Lab access.", 403);
  }
  { const blocked = forbidRestricted(auth); if (blocked) return blocked; }
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  try {
    const params = normalizeScenarioParams(body.params || body);
    const limit = Math.max(1, Math.min(500, Number.parseInt(body.limit || "150", 10) || 150));
    const inputs = await loadInputs(env, auth);
    const projection = buildScenarioProjection({
      products: inputs.catalog.products || [], coposItems: inputs.coposItems,
      spoilageRows: inputs.spoilageRows, registry: inputs.registry,
      params, today: todayDate(env), limit,
    });
    return json({
      ok: true, name: clean(body.name, 120) || "", note: clean(body.note, 500) || "",
      params: projection.params, projection,
    });
  } catch (err) {
    return apiError("scenario_preview_failed", String(err?.message || err), 500);
  }
}

export async function handleScenarioLabSave(request, env, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  if (!hasPermission(auth, "canUseWorkflow")) {
    return apiError("forbidden", "Your account does not have Scenario Lab access.", 403);
  }
  { const blocked = forbidRestricted(auth); if (blocked) return blocked; }
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  try {
    await ensureMigrated(env);
    const params = normalizeScenarioParams(body.params || body);
    const fallbackName = `Scenario ${params.horizon_days}d · demand ${params.demand_change_pct >= 0 ? "+" : ""}${params.demand_change_pct}% · SRP ${params.price_change_pct >= 0 ? "+" : ""}${params.price_change_pct}%`;
    const name = clean(body.name, 120) || fallbackName;
    const note = clean(body.note, 500);
    const inputs = await loadInputs(env, auth);
    const projection = buildScenarioProjection({
      products: inputs.catalog.products || [], coposItems: inputs.coposItems,
      spoilageRows: inputs.spoilageRows, registry: inputs.registry,
      params, today: todayDate(env), limit: 200,
    });
    const now = nowIso();
    const actorName = clean(auth.display_name || auth.username || "user", 120);
    const actorUsername = clean(auth.username || "", 80);
    const resolved = await env.DB.prepare(
      `INSERT INTO scenario_lab_runs
         (name, note, horizon_days, demand_change_pct, price_change_pct, cost_change_pct,
          shrink_change_pct, category, db_slugs_json, params_json, result_json,
          created_by_id, created_by_username, created_by_name, created_at, updated_at, rev)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)`
    ).bind(
      name, note, params.horizon_days, params.demand_change_pct, params.price_change_pct,
      params.cost_change_pct, params.shrink_change_pct, params.category,
      JSON.stringify(params.db_slugs), JSON.stringify(params), JSON.stringify(projection),
      Number(auth.id || 0), actorUsername, actorName, now, now
    ).run();
    const runId = Number(resolved.meta?.last_row_id || 0);
    try {
      await logActivity(env, auth, "scenario-lab-save", {
        target: String(runId), detail: `saved scenario #${runId} "${name}" — ${scenarioParamsText(params)}`,
      });
    } catch (_) {}
    return json({
      ok: true, run_id: runId,
      run: {
        id: runId, name, note, params, params_text: scenarioParamsText(params),
        horizon_days: params.horizon_days, generation: projection.generated_at,
        today: projection.today, model_version: projection.model_version,
        baseline: projection.baseline, scenario: projection.scenario, delta: projection.delta,
        rows_total: projection.rows_total, created_by_id: Number(auth.id || 0),
        created_by_username: actorUsername, created_by_name: actorName,
        created_at: now, updated_at: now, rev: 1, deleted: 0,
      },
      projection,
    });
  } catch (err) {
    return migrationGuard(err) || (err?.code === "scenario_lab_unavailable"
      ? apiError("scenario_lab_unavailable", "Scenario Lab is unavailable until migration 0028 is applied.", 503)
      : apiError("scenario_save_failed", String(err?.message || err), 500));
  }
}

export async function handleScenarioLabRuns(request, env, url, auth, method) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  if (!hasPermission(auth, "canUseWorkflow")) {
    return apiError("forbidden", "Your account does not have Scenario Lab access.", 403);
  }
  { const blocked = forbidRestricted(auth); if (blocked) return blocked; }
  try {
    await ensureMigrated(env);
    if (method === "GET") {
      const id = Number.parseInt(url.searchParams.get("id") || "0", 10) || 0;
      if (id > 0) {
        const row = await env.DB.prepare("SELECT * FROM scenario_lab_runs WHERE id = ? AND deleted = 0").bind(id).first();
        if (!row) return apiError("not_found", "Scenario run not found.", 404);
        return json({ ok: true, run: summarizeRun(row, true) });
      }
      const limit = Number.parseInt(url.searchParams.get("limit") || "50", 10) || 50;
      return json({ ok: true, runs: await listRuns(env, limit) });
    }
    if (method === "DELETE") {
      let id = Number.parseInt(url.searchParams.get("id") || "0", 10) || 0;
      if (!id) {
        const body = await readJson(request);
        id = Number(body?.id || 0);
      }
      if (!id) return apiError("bad_input", "Scenario run id is required.", 400);
      const row = await env.DB.prepare("SELECT * FROM scenario_lab_runs WHERE id = ? AND deleted = 0").bind(id).first();
      if (!row) return apiError("not_found", "Scenario run not found.", 404);
      const isOwner = Number(row.created_by_id || 0) === Number(auth.id || 0) && Number(auth.id || 0) > 0;
      const canManage = auth.via === "token" || auth.role === "admin" || auth.role === "manager" || hasPermission(auth, "canManageTasks");
      if (!isOwner && !canManage) {
        return apiError("forbidden", "Only the scenario creator, a manager or an admin can delete this saved scenario.", 403);
      }
      const now = nowIso();
      await env.DB.prepare(
        "UPDATE scenario_lab_runs SET deleted = 1, updated_at = ?, rev = rev + 1 WHERE id = ?"
      ).bind(now, id).run();
      try {
        await logActivity(env, auth, "scenario-lab-delete", {
          target: String(id), detail: `deleted scenario #${id} "${clean(row.name, 120)}"`,
        });
      } catch (_) {}
      return json({ ok: true, deleted: id });
    }
    return apiError("method_not_allowed", "Method not allowed.", 405);
  } catch (err) {
    return migrationGuard(err) || (err?.code === "scenario_lab_unavailable"
      ? apiError("scenario_lab_unavailable", "Scenario Lab is unavailable until migration 0028 is applied.", 503)
      : apiError("scenario_runs_failed", String(err?.message || err), 500));
  }
}
