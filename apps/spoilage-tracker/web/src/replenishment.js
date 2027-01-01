// Replenishment & par suggestions API: read-only cross-system recommendations.
import { json, apiError } from "./util.js";
import { loadBridgeCatalog } from "./copos_bridge.js";
import { loadRegistry } from "./mapping_registry.js";
import { normalizeReplenishmentParams, buildReplenishmentSuggestions } from "../public/co-pos/lib/replenishment.js";
import { canonicalKey } from "../public/co-pos/lib/sell_by.js";

const clean = (v, max = 200) => String(v ?? "").replace(/\s+/g, " ").trim().slice(0, max);

function todayInTZ(tz) {
  try {
    return new Intl.DateTimeFormat("en-CA", { timeZone: tz || "America/New_York" }).format(new Date());
  } catch (_) {
    return new Date().toISOString().slice(0, 10);
  }
}

export async function handleReplenishment(env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  try {
    const q = url.searchParams;
    const rawSlugs = [];
    for (const key of ["db_slug", "db_slugs", "aisle", "aisles"]) {
      const v = q.get(key);
      if (v) rawSlugs.push(...String(v).split(","));
    }
    const rawParams = {
      lead_days: q.get("lead_days"), safety_days: q.get("safety_days"), par_days: q.get("par_days"),
      fallback_par_units: q.get("fallback_par_units"), fallback_reorder_floor: q.get("fallback_reorder_floor"),
      category: q.get("category") || "", vendor: q.get("vendor") || "", db_slugs: rawSlugs,
    };
    const params = normalizeReplenishmentParams(rawParams);
    const todayParam = clean(q.get("today") || "", 10);
    const today = /^\d{4}-\d{2}-\d{2}$/.test(todayParam) ? todayParam : todayInTZ(env.STORE_TZ || "America/New_York");
    const limit = Math.max(1, Math.min(1000, Number.parseInt(q.get("limit") || "300", 10) || 300));

    const catalog = await loadBridgeCatalog(env, auth);
    if (auth && auth.aisles_restricted && auth.role !== "admin" && auth.via !== "token" && params.db_slugs.length) {
      const allowed = new Set((catalog.databases || []).map((d) => d.slug));
      if (params.db_slugs.some((slug) => !allowed.has(slug))) {
        return apiError("forbidden", "You do not have access to one or more requested aisle databases.", 403);
      }
    }
    const registry = await loadRegistry(env).catch(() => null);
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
    // Recent daily movement velocity (last 30 days) gives true 30-day rate when present.
    const recentSales = {};
    try {
      const cutoffDate = new Date(`${today}T12:00:00Z`);
      cutoffDate.setUTCDate(cutoffDate.getUTCDate() - 30);
      const cutoffIso = cutoffDate.toISOString().slice(0, 10);
      const recentRes = await env.DB.prepare(
        `SELECT item_code, COALESCE(SUM(qty_sold), 0) AS qty
           FROM copos_daily_movements
          WHERE period_end >= ? AND period_end <= ?
          GROUP BY item_code`
      ).bind(cutoffIso, today).all();
      for (const r of recentRes.results || []) {
        const key = canonicalKey(r.item_code);
        if (key) recentSales[key] = (recentSales[key] || 0) + Number(r.qty || 0);
      }
    } catch (_) { /* table absent or empty */ }

    const result = buildReplenishmentSuggestions({
      products: catalog.products || [], coposItems, spoilageRows, recentSales,
      registry, params, today, limit,
    });
    return json({
      ok: true, ...result,
      sources: {
        copos_items: coposItems.length,
        spoilage_lots: spoilageRows.length,
        recent_daily_products: Object.keys(recentSales).length,
        today, params,
      },
    });
  } catch (err) {
    return apiError("replenishment_failed", String(err?.message || err), 500);
  }
}
