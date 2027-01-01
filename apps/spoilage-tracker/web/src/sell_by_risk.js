// Web bridge Sell-By Risk report: CoPOS velocity + inventory stock + spoilage lots.
import { json, apiError, todayInTZ } from "./util.js";
import { cleanText, parseDateIso, canonicalCode } from "../public/co-pos/lib/format.js";
import { loadBridgeCatalog } from "./copos_bridge.js";
import { loadRegistry } from "./mapping_registry.js";
import { scoreSellByRisk, canonicalKey } from "../public/co-pos/lib/sell_by.js";

export async function handleBridgeSellByRisk(env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  const rawDays = Number.parseInt(url.searchParams.get("days") || url.searchParams.get("window_days") || "14", 10);
  const windowDays = Number.isFinite(rawDays) ? Math.min(90, Math.max(1, rawDays)) : 14;
  const rawLimit = Number.parseInt(url.searchParams.get("limit") || "100", 10);
  const limit = Number.isFinite(rawLimit) ? Math.min(500, Math.max(1, rawLimit)) : 100;
  const todayParam = parseDateIso(url.searchParams.get("today") || "");
  const today = todayParam || todayInTZ(env.STORE_TZ || "America/New_York");
  try {
    const catalog = await loadBridgeCatalog(env, auth);
    const [itemsRes, spoilageRes, registry] = await Promise.all([
      env.COPOS_DB.prepare("SELECT * FROM copos_items ORDER BY code COLLATE NOCASE").all(),
      env.DB.prepare(
        `SELECT upc, expiration_date, quantity, thrown_away, location, entry_mode
           FROM expirations WHERE COALESCE(deleted, 0) = 0`
      ).all(),
      loadRegistry(env).catch(() => null),
    ]);
    const coposItems = (itemsRes.results || []).map((r) => ({
      code: cleanText(r.code), alt_code: cleanText(r.alt_code),
      description: cleanText(r.description), category_code: cleanText(r.category_code),
      department: cleanText(r.department), location: cleanText(r.location),
      unit_srp: r.unit_srp, unit_cost: r.unit_cost, qty_on_hand: r.qty_on_hand,
      reorder_level: r.reorder_level, expiry_days: r.expiry_days,
      active: cleanText(r.active), sales_6mo: r.sales_6mo,
      sales_3mo: r.sales_3mo, sales_30d: r.sales_30d,
      date_last_sold: cleanText(r.date_last_sold),
    }));
    const spoilageRows = (spoilageRes.results || []).map((r) => ({
      upc: cleanText(r.upc), expiration_date: cleanText(r.expiration_date),
      quantity: Number(r.quantity || 0), thrown_away: Number(r.thrown_away || 0),
      location: cleanText(r.location), entry_mode: cleanText(r.entry_mode),
    }));
    // Recent daily movement gives a true 30-day velocity even though CoPOS
    // items carry a 6-month sales total only.
    const recentSales = {};
    try {
      const cutoff = new Date(`${today}T12:00:00Z`);
      cutoff.setUTCDate(cutoff.getUTCDate() - 30);
      const cutoffIso = cutoff.toISOString().slice(0, 10);
      const recentRes = await env.DB.prepare(
        `SELECT item_code, COALESCE(SUM(qty_sold), 0) AS qty
           FROM copos_daily_movements
          WHERE period_end >= ? AND period_end <= ?
          GROUP BY item_code`
      ).bind(cutoffIso, today).all();
      for (const r of recentRes.results || []) {
        const key = canonicalKey(r.item_code);
        if (!key) continue;
        recentSales[key] = (recentSales[key] || 0) + Number(r.qty || 0);
      }
    } catch (_) { /* table absent or pre-migration */ }
    const result = scoreSellByRisk({
      products: catalog.products || [], coposItems, spoilageRows,
      recentSales, today, windowDays, limit, registry,
    });
    return json({
      ok: true, ...result,
      sources: {
        copos_items: coposItems.length,
        spoilage_lots: spoilageRows.length,
        recent_daily_products: Object.keys(recentSales).length,
        today, window_days: windowDays,
      },
    });
  } catch (err) {
    return apiError("sell_by_risk_failed", String(err?.message || err), 500);
  }
}
