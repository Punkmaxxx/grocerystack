// Read-only CoPOS-style view of the cloud barcode-inventory catalog (D1).
// Mirrors copos-sim/copos_sources.py AppCatalogSource mapping.
import {
  canonicalCode, brandCode, categoryCodeFor, categoryDescription, guessRandomWeight,
  cleanText, parseDateIso, parseNumber,
} from "../public/co-pos/lib/format.js";

export async function loadAppCatalogItems(env) {
  const [dbs, res] = await Promise.all([
    env.DB.prepare(
      `SELECT slug, label, sort_order FROM inventory_databases WHERE deleted = 0 ORDER BY sort_order, label COLLATE NOCASE`
    ).all(),
    env.DB.prepare(
      `SELECT p.*, d.label AS source_db, d.sort_order AS db_sort_order
         FROM inventory_products p JOIN inventory_databases d ON d.slug = p.db_slug
        WHERE p.deleted = 0 AND d.deleted = 0
        ORDER BY d.sort_order, d.slug, p.upc`
    ).all(),
  ]);
  const rows = res.results || [];
  const dbLabel = new Map((dbs.results || []).map((d) => [d.slug, d.label]));
  const raw = rows.map((p) => {
    const upc = cleanText(p.upc);
    if (!upc) return null;
    const vendor = cleanText(p.vendor || p.manufacturer || "");
    const srp = parseNumber(p.srp);
    const lp = parseNumber(p.lowest_price), hp = parseNumber(p.highest_price);
    let price = null;
    if (srp !== null && srp > 0) price = Math.round(srp * 100) / 100;
    else if (lp !== null && lp > 0) price = Math.round(lp * 100) / 100;
    else if (hp !== null && hp > 0) price = Math.round(hp * 100) / 100;
    const cost = parseNumber(p.cost);
    return {
      ...p,
      upc, vendor,
      source_db: p.source_db || dbLabel.get(p.db_slug) || p.db_slug || "",
      _title: cleanText(p.title || p.description || p.brand || upc),
      _brand: cleanText(p.brand || ""),
      _category: cleanText(p.category || ""),
      _size: cleanText(p.size || "").slice(0, 20),
      _price: price,
      _cost: cost !== null && cost >= 0 ? Math.round(cost * 100) / 100 : null,
      _qty: parseNumber(p.quantity_on_hand) || 0,
      _created: parseDateIso(cleanText(p.created_at || "").slice(0, 10)),
    };
  }).filter(Boolean);

  // Deterministic category codes (unique <=8, descriptions <=30).
  const catNames = [...new Set(raw.map((r) => r._category).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  const taken = new Set();
  const categories = [];
  const byName = new Map();
  catNames.forEach((name, i) => {
    const code = categoryCodeFor(name, taken);
    taken.add(code.toUpperCase());
    const rec = {
      code, description: categoryDescription(name), food_item: "Y",
      random_weight: guessRandomWeight(name) ? "Y" : "N", margin: 33.0,
      category_int: i + 1, updated_at: "", source_name: name,
    };
    categories.push(rec);
    byName.set(name, rec);
  });

  // Deduplicate per canonical code: stock>0 then priced then named then db order.
  const groups = new Map();
  const order = [];
  for (const r of raw) {
    const key = canonicalCode(r.upc) || ("RAW:" + r.upc.toUpperCase());
    if (!groups.has(key)) { groups.set(key, []); order.push(key); }
    groups.get(key).push(r);
  }
  const chosen = [];
  for (const key of order) {
    const group = groups.get(key);
    let best = group[0];
    let bestScore = null;
    group.forEach((r, idx) => {
      const score = [r._qty > 0 ? 1 : 0, r._price !== null ? 1 : 0, Boolean(r._title) ? 1 : 0, -idx];
      if (!bestScore) { best = r; bestScore = score; return; }
      let better = false;
      for (let j = 0; j < score.length; j += 1) {
        if (score[j] !== bestScore[j]) { better = score[j] > bestScore[j]; break; }
      }
      if (better) { best = r; bestScore = score; }
    });
    chosen.push({ r: best, groupSize: group.length });
  }
  chosen.sort((a, b) => a.r.upc.toUpperCase().localeCompare(b.r.upc.toUpperCase()));
  const items = chosen.map(({ r }, idx) => {
    const cat = byName.get(r._category);
    const catCode = cat ? cat.code : "";
    const rw = cat ? cat.random_weight : "N";
    return {
      code: r.upc, description: r._title, department: "1",
      category_code: catCode, category_display: r._category,
      brand_code: brandCode(r._brand), brand_display: r._brand,
      vendor_code: "", vendor_sku: "", unit_cost: r._cost, margin: null,
      unit_srp: r._price, case_cost: null, case_retail: null, qty_case: null,
      break_pack: "", single_item_price: null, member_price: null,
      pack_size: r._size, item_units: rw === "Y" ? "LBS" : "EA",
      food_item: "Y", random_weight: rw, ebt_eligible: "Y", discountable: "Y",
      taxable: "N", shelf_tags: "Y", receipt_desc: cleanText(r._title).toUpperCase().slice(0, 30),
      location: "", hotlist: "N", bottle_deposit: null, tare_weight: null, expiry_days: null,
      keyword1: "", keyword2: "", keyword3: "", keyword4: "", keyword5: "", keyword6: "", keyword7: "",
      shelf_tag_status: "", green_local: "", green_regional: "", green_organic: "",
      green_free_range: "", green_fair_trade: "", green_p6: "", green_independent: "",
      green_non_gmo: "", basics: "", custom: "", qty_received: 0,
      sale_price: null, sale_cost: null, sale_starts: "", sale_ends: "",
      sale_with_member_disc: "", sale_members_only: "", flyer_type: "",
      member_sale_price: null, member_sale_starts: "", member_sale_ends: "",
      member_sale_with_disc: "", qty_on_hand: r._qty, reorder_level: null, ideal_level: null,
      out_of_stock: "", age_minimum: "", active: "Y",
      date_added: r._created, date_last_sold: "", sales_6mo: null,
      alt_code: "", signage_text: "", item_int: 1001 + idx, allergen_string: "",
      created_at: cleanText(r.created_at || ""), updated_at: cleanText(r.updated_at || ""),
      source_db: r.source_db || r.db_slug || "", source_slug: r.db_slug || "",
      source_kind: "app", read_only: true,
    };
  });
  return {
    databases: (dbs.results || []).map((d) => ({ slug: d.slug, label: d.label, sort_order: Number(d.sort_order || 0) })),
    categories, raw_count: raw.length, items, read_only: true,
  };
}

export function findAppItem(appItems, code) {
  const raw = cleanText(code).replace(/^'/, "");
  if (!raw) return null;
  const exact = appItems.find((it) => it.code === raw);
  if (exact) return exact;
  const key = canonicalCode(raw);
  return appItems.find((it) => canonicalCode(it.code) === key) || null;
}
