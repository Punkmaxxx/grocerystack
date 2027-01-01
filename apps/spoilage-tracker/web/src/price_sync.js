// Web Price Sync API: compare inventory SRP/cost with CoPOS simulator items,
// plus build IPTMP pricing files for mismatch rows.
import { json, apiError, todayInTZ } from "./util.js";
import { cleanText } from "../public/co-pos/lib/format.js";
import { loadBridgeCatalog } from "./copos_bridge.js";
import { loadRegistry } from "./mapping_registry.js";
import { scorePriceSync, pricePushText } from "../public/co-pos/lib/price_sync.js";

function parseCoposItems(rows) {
  return (rows || []).map((r) => ({
    code: cleanText(r.code), alt_code: cleanText(r.alt_code),
    description: cleanText(r.description), category_code: cleanText(r.category_code),
    department: cleanText(r.department), vendor_code: cleanText(r.vendor_code),
    unit_srp: r.unit_srp, unit_cost: r.unit_cost, margin: r.margin,
    sale_price: r.sale_price, sale_starts: cleanText(r.sale_starts),
    sale_ends: cleanText(r.sale_ends), member_sale_price: r.member_sale_price,
    member_sale_starts: cleanText(r.member_sale_starts),
    member_sale_ends: cleanText(r.member_sale_ends),
    active: cleanText(r.active), expiry_days: r.expiry_days,
    qty_on_hand: r.qty_on_hand, sales_6mo: r.sales_6mo,
    date_last_sold: cleanText(r.date_last_sold),
  }));
}

async function buildResult(env, { today = "", tolerance = 0.005, limit = 250, auth = null } = {}) {
  const [catalog, res, registry] = await Promise.all([
    loadBridgeCatalog(env, auth),
    env.COPOS_DB.prepare("SELECT * FROM copos_items ORDER BY code COLLATE NOCASE").all(),
    loadRegistry(env).catch(() => null),
  ]);
  const coposItems = parseCoposItems(res.results || []);
  const t = cleanText(today) || todayInTZ(env.STORE_TZ || "America/New_York");
  const result = scorePriceSync(catalog, coposItems, {
    today: t, tolerance: Number.isFinite(Number(tolerance)) ? Number(tolerance) : 0.005,
    limit: Number.isFinite(Number(limit)) ? Number(limit) : 250,
    registry,
  });
  result.summary.sources = {
    copos_items: coposItems.length,
    inventory_products: (catalog.products || []).length,
    today: t,
  };
  return result;
}

export async function handleBridgePriceSync(env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  const tolerance = Number.parseFloat(url.searchParams.get("tolerance") || "0.005");
  const limitRaw = Number.parseInt(url.searchParams.get("limit") || "250", 10);
  const limit = Number.isFinite(limitRaw) ? Math.min(1000, Math.max(1, limitRaw)) : 250;
  const today = cleanText(url.searchParams.get("today") || "");
  try {
    const result = await buildResult(env, {
      today, tolerance: Number.isFinite(tolerance) ? tolerance : 0.005, limit, auth,
    });
    return json({ ok: true, ...result });
  } catch (err) {
    return apiError("price_sync_failed", String(err?.message || err), 500);
  }
}

export async function handleBridgePriceSyncExport(env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  const direction = url.searchParams.get("direction") === "copos_to_local" ? "copos_to_local" : "local_to_copos";
  const today = cleanText(url.searchParams.get("today") || "");
  try {
    const result = await buildResult(env, { today, limit: 1000, auth });
    const built = pricePushText(result, direction);
    return json({
      ok: true, direction, filename: built.filename, text: built.text,
      summary: { ...built.summary, mode: "price_sync" },
      rows: built.rows,
    });
  } catch (err) {
    return apiError("price_sync_export_failed", String(err?.message || err), 500);
  }
}
