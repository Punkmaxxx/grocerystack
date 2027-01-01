// Web Count Reconciliation endpoints: CoPOS counts source, reconcile, export INYYYYMM.
import { json, apiError, readJson, todayInTZ } from "./util.js";
import { cleanText, parseDateIso } from "../public/co-pos/lib/format.js";
import { loadBridgeCatalog } from "./copos_bridge.js";
import { loadRegistry } from "./mapping_registry.js";
import { buildCountReconciliation, buildCountExport } from "../public/co-pos/lib/counts_reconcile.js";

function parseMonth(value, fallback = "") {
  const s = cleanText(value);
  if (/^\d{6}$/.test(s)) return s;
  const iso = parseDateIso(s);
  if (iso) return iso.slice(0, 7).replace("-", "");
  return fallback;
}

function parseDbSlugs(url) {
  const raw = url.searchParams.getAll("db_slugs").flatMap((v) => cleanText(v).split(",")).map((v) => v.trim()).filter(Boolean);
  const one = cleanText(url.searchParams.get("db_slug") || "");
  if (one) raw.push(one);
  return raw.length ? [...new Set(raw)] : null;
}

export async function handleCountsSource(env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  const requested = parseMonth(url.searchParams.get("month") || "");
  try {
    const monthsRes = await env.COPOS_DB.prepare(
      "SELECT DISTINCT count_month FROM copos_counts ORDER BY count_month DESC"
    ).all();
    const months = (monthsRes.results || []).map((r) => cleanText(r.count_month)).filter(Boolean);
    const month = requested || months[0] || "";
    let rows = [];
    if (month) {
      const res = await env.COPOS_DB.prepare(
        "SELECT count_month, code, qty, description, imported_at FROM copos_counts WHERE count_month = ? ORDER BY code"
      ).bind(month).all();
      rows = (res.results || []).map((r) => ({
        code: cleanText(r.code), quantity: Number(r.qty || 0),
        description: cleanText(r.description), count_month: cleanText(r.count_month),
      }));
    }
    return json({ ok: true, source: "copos-db", month, months, rows, count: rows.length });
  } catch (err) {
    const msg = String(err?.message || err);
    if (msg.includes("no such table")) {
      return apiError("source_unavailable",
        "CoPOS simulator counts table is unavailable in copos-tracker-db. Import INYYYYMM.TXT instead.", 409);
    }
    return apiError("counts_source_failed", msg, 500);
  }
}

export async function handleCountsReconcile(request, env, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  const body = await readJson(request);
  if (!body || !Array.isArray(body.rows)) {
    return apiError("bad_request", "Invalid count reconciliation body (rows required).", 400);
  }
  if (body.rows.length > 5000) return apiError("bad_input", "Too many count rows in one reconciliation (max 5000).", 400);
  const dbSlugs = Array.isArray(body.db_slugs) && body.db_slugs.length ? body.db_slugs.map((x) => cleanText(x)) : null;
  const reasons = body.reasons && typeof body.reasons === "object" ? body.reasons : {};
  try {
    const [catalog, registry] = await Promise.all([
      loadBridgeCatalog(env, auth),
      loadRegistry(env).catch(() => null),
    ]);
    let spoilageRows = [];
    try {
      const res = await env.DB.prepare(
        `SELECT upc, expiration_date, quantity, thrown_away, location, entry_mode
           FROM expirations WHERE COALESCE(deleted, 0) = 0`
      ).all();
      spoilageRows = res.results || [];
    } catch (_) { spoilageRows = []; }
    const result = buildCountReconciliation(body.rows, catalog, {
      month: cleanText(body.month || ""), dbSlugs, spoilageRows, reasons, registry,
    });
    return json({ ok: true, ...result });
  } catch (err) {
    return apiError("counts_reconcile_failed", String(err?.message || err), 500);
  }
}

export async function handleCountsExport(env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  const month = parseMonth(url.searchParams.get("month") || "") || todayInTZ(env.STORE_TZ || "America/New_York").slice(0, 7).replace("-", "");
  const dbSlugs = parseDbSlugs(url);
  try {
    const catalog = await loadBridgeCatalog(env, auth);
    const built = buildCountExport(catalog, { month, dbSlugs });
    return json({
      ok: true, month: built.month, filename: built.filename,
      text: built.text, summary: built.summary,
    });
  } catch (err) {
    return apiError("counts_export_failed", String(err?.message || err), 500);
  }
}
