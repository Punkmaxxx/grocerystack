// Daily Close source: build CoPOS Option 3.21 daily movement rows from the
// cloud simulator database (COPOS_DB) so the bridge can preview/apply without
// requiring a manual report file. Mirrors daily_close.py.
import { json, apiError, todayInTZ } from "./util.js";
import { cleanText, parseNumber, parseDateIso } from "../public/co-pos/lib/format.js";

function num(v, fallback = 0) {
  const n = parseNumber(v);
  return n === null || n === undefined || Number.isNaN(Number(n)) ? fallback : Number(n);
}
function fmtNum(v) {
  const n = parseNumber(v);
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "";
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(4)));
}
function fmtMoney(v) {
  const n = parseNumber(v);
  return n === null || n === undefined || Number.isNaN(Number(n)) ? "" : n.toFixed(2);
}
function fmtDateUs(iso) {
  const s = cleanText(iso).slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return "";
  return `${s.slice(5, 7)}/${s.slice(8, 10)}/${s.slice(0, 4)}`;
}
function yesterdayInTZ(tz) {
  const today = todayInTZ(tz || "America/New_York");
  const d = new Date(`${today}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() - 1);
  return d.toISOString().slice(0, 10);
}

export async function buildCoposDailyMovementRows(env, from, to) {
  const start = parseDateIso(from || "") || yesterdayInTZ(env.STORE_TZ);
  const end = parseDateIso(to || "") || start;
  if (start > end) throw new Error("Daily Close From Date is after Thru Date.");
  const [statsRes, itemsRes] = await Promise.all([
    env.COPOS_DB.prepare(
      `SELECT l.item_code,
              COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END), 0) AS qty,
              COALESCE(MAX(l.sale_date), '') AS last_date
         FROM copos_sales_lines l
         JOIN copos_sales_headers h
           ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date
          AND h.txn_no=l.txn_no AND h.register_no=l.register_no
        WHERE l.sale_date >= ? AND l.sale_date <= ?
          AND COALESCE(h.void_flag,'') NOT IN ('V','Y')
        GROUP BY l.item_code`
    ).bind(start, end).all(),
    env.COPOS_DB.prepare("SELECT * FROM copos_items ORDER BY code").all(),
  ]);
  const stats = new Map();
  for (const r of statsRes.results || []) stats.set(cleanText(r.item_code), r);
  const items = new Map();
  for (const r of itemsRes.results || []) {
    const code = cleanText(r.code || r.item_code);
    if (code) items.set(code, r);
  }
  const codes = [...new Set([...stats.keys(), ...items.keys()])].sort();
  const rows = [];
  let totalQty = 0, totalSales = 0, totalCogs = 0;
  for (const code of codes) {
    const st = stats.get(code);
    const qty = st ? Number(st.qty || 0) : 0;
    if (Math.abs(qty) < 1e-9) continue;
    const item = items.get(code);
    if (!item) continue;
    const cost = num(item.unit_cost), srp = num(item.unit_srp);
    const revenue = qty * srp, cogs = qty * cost, gp = revenue - cogs;
    const achieved = revenue ? gp / revenue * 100 : 0;
    let applied = parseNumber(item.margin);
    if (applied === null || applied === undefined) applied = srp ? (srp - cost) / srp * 100 : 0;
    rows.push({
      code,
      description: cleanText(item.description),
      brand: cleanText(item.brand_code),
      pack_size: cleanText(item.pack_size),
      vendor_code: cleanText(item.vendor_code),
      vendor_sku: cleanText(item.vendor_sku),
      category_code: cleanText(item.category_code),
      department: cleanText(item.department),
      item_location: cleanText(item.location),
      current_unit_srp: fmtMoney(item.unit_srp),
      current_unit_cost: fmtMoney(item.unit_cost),
      applied_margin: fmtNum(applied),
      avg_srp: fmtMoney(srp),
      avg_cost: fmtMoney(cost),
      qty_sold: fmtNum(qty),
      qty_sold_on_sale: "",
      total_srp: revenue.toFixed(2),
      total_cogs: cogs.toFixed(2),
      gross_profit: gp.toFixed(2),
      gross_profit_regular: gp.toFixed(2),
      gross_profit_on_sale: "0.00",
      achieved_margin: achieved.toFixed(1),
      member_avg_srp: "", member_qty_sold: "", member_total_srp: "",
      member_total_cogs: "", member_gross_profit: "", member_achieved_margin: "",
      non_member_avg_srp: "", non_member_qty_sold: "", non_member_total_srp: "",
      non_member_total_cogs: "", non_member_gross_profit: "", non_member_achieved_margin: "",
      last_sold_on: fmtDateUs(st?.last_date || ""),
      gen_sale_price: fmtMoney(item.sale_price),
      gen_sale_starts: fmtDateUs(item.sale_starts || ""),
      gen_sale_ends: fmtDateUs(item.sale_ends || ""),
      mo_sale_price: fmtMoney(item.member_sale_price),
      mo_sale_starts: fmtDateUs(item.member_sale_starts || ""),
      mo_sale_ends: fmtDateUs(item.member_sale_ends || ""),
      qty_low: fmtNum(item.reorder_level),
      qty_spoiled: "0",
      qty_case: fmtNum(item.qty_case),
    });
    totalQty += qty; totalSales += revenue; totalCogs += cogs;
  }
  const sourceFile = `copos-db:${start}..${end}`;
  const metadata = {
    from_date: start, to_date: end, source: "copos-db", source_file: sourceFile,
    created_on: fmtDateUs(todayInTZ(env.STORE_TZ || "America/New_York")),
    sorted_by: "Item Code", use_units: "Units",
    summary: { qty_sold: Number(totalQty.toFixed(4)), qty_spoiled: 0,
      items: rows.length, rows: rows.length, sales: Number(totalSales.toFixed(2)),
      cogs: Number(totalCogs.toFixed(2)) },
  };
  const totals = {
    qty_sold: Number(totalQty.toFixed(4)), qty_spoiled: 0,
    sales: Number(totalSales.toFixed(2)), cogs: Number(totalCogs.toFixed(2)), rows: rows.length,
  };
  return { ok: true, from_date: start, to_date: end, source: "copos-db",
    source_file: sourceFile, rows, metadata, totals };
}

export async function handleDailyCloseSource(env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  const from = cleanText(url.searchParams.get("from") || "");
  const to = cleanText(url.searchParams.get("to") || "");
  try {
    if (from && !parseDateIso(from)) return apiError("bad_input", "from must be YYYY-MM-DD.", 400);
    if (to && !parseDateIso(to)) return apiError("bad_input", "to must be YYYY-MM-DD.", 400);
    const result = await buildCoposDailyMovementRows(env, from || undefined, to || undefined);
    return json(result);
  } catch (err) {
    const msg = String(err?.message || err);
    if (msg.includes("no such table")) {
      return apiError("source_unavailable",
        "CoPOS simulator sales tables are unavailable in copos-tracker-db. Ring/import sales in the simulator or use a 3.21 report file in Import ← CoPOS.", 409);
    }
    if (msg.includes("From Date is after")) return apiError("bad_input", msg, 400);
    return apiError("daily_close_source_failed", msg, 500);
  }
}
