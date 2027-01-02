// Read-only Analytics API (analytics-v1): inventory snapshot + CoPOS daily
// movement + spoilage lots, with optional deterministic health summaries.
// SELECT-only; never writes inventory, spoilage, CoPOS, prices or ledger data.
import { json, apiError, todayInTZ } from "./util.js";
import { loadBridgeCatalog } from "./copos_bridge.js";
import { loadRegistry } from "./mapping_registry.js";
import { normalizeAnalyticsParams, buildAnalytics } from "../public/co-pos/lib/business_metrics.js";
import { canonicalKey } from "../public/co-pos/lib/sell_by.js";
import { scorePriceSync } from "../public/co-pos/lib/price_sync.js";
import { buildReplenishmentSuggestions } from "../public/co-pos/lib/replenishment.js";

const clean = (v, max = 200) => String(v ?? "").replace(/\s+/g, " ").trim().slice(0, max);

function validDate(value) {
  const s = String(value ?? "").trim();
  if (s.length !== 10 || !/^\d{4}-\d{2}-\d{2}$/.test(s)) return "";
  const [y, m, d] = s.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) return "";
  return s;
}
function addDays(iso, delta) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d) + delta * 86400000).toISOString().slice(0, 10);
}

export async function handleAnalytics(env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  try {
    const q = url.searchParams;
    const rawSlugs = [];
    for (const key of ["db_slug", "db_slugs", "aisle", "aisles"]) {
      const values = typeof q.getAll === "function" ? q.getAll(key) : [q.get(key)];
      for (const value of values) {
        if (value) rawSlugs.push(...String(value).split(","));
      }
    }
    const todayParam = validDate(q.get("today") || "");
    const today = todayParam || todayInTZ(env.STORE_TZ || "America/New_York");
    const params = normalizeAnalyticsParams({
      days: q.get("days"),
      category: q.get("category") || "",
      vendor: q.get("vendor") || "",
      db_slugs: rawSlugs,
      limit: q.get("limit"),
    });

    const catalog = await loadBridgeCatalog(env, auth);
    const restricted = Boolean(auth && auth.aisles_restricted && auth.role !== "admin" && auth.via !== "token");
    if (restricted && params.db_slugs.length) {
      const allowed = new Set((catalog.databases || []).map((d) => clean(d.slug, 120).toLowerCase()));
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
        `SELECT * FROM expirations WHERE COALESCE(deleted, 0) = 0`
      ).all()).results || [];
    } catch (_) { spoilageRows = []; }

    const from = addDays(today, -(params.days - 1));
    const previousTo = addDays(from, -1);
    const previousFrom = addDays(previousTo, -(params.days - 1));
    let dailyMovements = [];
    try {
      dailyMovements = (await env.DB.prepare(
        `SELECT * FROM copos_daily_movements
          WHERE period_end >= ? AND period_end <= ?
          ORDER BY period_end, period_start, item_code`
      ).bind(previousFrom, today).all()).results || [];
    } catch (_) { dailyMovements = []; }

    // --- optional deterministic health blocks (each isolated) ----------------
    const health = {};
    let healthAny = false;
    try {
      const ps = scorePriceSync(catalog, coposItems, { today, registry });
      const s = ps.summary || {};
      health.price_sync = {
        drift_rows: Number(s.mismatch_rows || 0),
        clean: Number(s.clean || 0),
        matched: Number(s.matched || 0),
        local_only: Number(s.local_only || 0),
        copos_only: Number(s.copos_only || 0),
      };
      healthAny = true;
    } catch (_) { /* analytics stays available without price sync */ }
    try {
      const recentStart = addDays(today, -29);
      const recentSales = {};
      for (const r of dailyMovements) {
        const end = clean(r.period_end, 10);
        if (!/^\d{4}-\d{2}-\d{2}$/.test(end) || end < recentStart || end > today) continue;
        const key = canonicalKey(r.item_code);
        if (!key) continue;
        const qty = Number(r.qty_sold);
        recentSales[key] = (recentSales[key] || 0) + (Number.isFinite(qty) ? qty : 0);
      }
      const rep = buildReplenishmentSuggestions({
        products: catalog.products || [], coposItems, spoilageRows, recentSales, registry,
        params: { lead_days: 3, safety_days: 3, par_days: 10 }, today, limit: 500,
      });
      const s = rep.summary || {};
      health.replenishment = {
        order_lines: Number(s.order_lines || 0),
        order_units: Number(s.order_units || 0),
        estimated_order_cost: Number(s.estimated_order_cost || 0),
        by_status: s.by_status || {},
        vendors_with_orders: Number(s.vendors_with_orders || 0),
      };
      healthAny = true;
    } catch (_) { /* analytics stays available without replenishment */ }

    const result = buildAnalytics({
      products: catalog.products || [],
      coposItems,
      dailyMovements,
      spoilageRows,
      registry,
      params,
      today,
      limit: params.limit,
      includeUnmatched: !restricted,
      health: healthAny ? health : null,
    });
    return json({
      ok: true,
      ...result,
      sources: {
        inventory_products: (catalog.products || []).length,
        copos_items: coposItems.length,
        daily_movement_rows: dailyMovements.length,
        spoilage_lots: spoilageRows.length,
        today,
      },
    });
  } catch (err) {
    return apiError("analytics_failed", String(err?.message || err), 500);
  }
}
