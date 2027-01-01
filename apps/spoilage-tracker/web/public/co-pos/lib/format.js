// Shared CoPOS format codecs, normalization and export builder.
// Pure ES module used by the /co-pos browser apps, the Worker bridge API and
// Node tests. Ported from copos-bridge/copos-sim Python codecs.

export const ITEM_COLUMNS = [
  ["code", "UPC/PLU"], ["description", "Description"], ["department", "Department #"],
  ["category_code", "Item Category Code"], ["brand_code", "Brand Code"],
  ["vendor_code", "Vendor Code"], ["vendor_sku", "Vendor Code # (SKU)"],
  ["unit_cost", "Unit Cost"], ["margin", "Margin"], ["unit_srp", "Unit SRP"],
  ["case_cost", "Case Cost"], ["case_retail", "Case Retail"], ["qty_case", "Qty/Case"],
  ["break_pack", "Break Pack (Enter # of Singles/ Pack)"],
  ["single_item_price", "Single Item Price"], ["member_price", "Member Only Price"],
  ["pack_size", "Pack Size"], ["item_units", "Item Units"], ["food_item", "Food Item (Y/N)"],
  ["random_weight", "Random Wt Pricing (Y/N)"], ["ebt_eligible", "EBT Eligible (Y/N)"],
  ["discountable", "Discountable (Y/N)"], ["taxable", "Taxable (Y/N)"],
  ["shelf_tags", "Shelf Tags (Y/N)"], ["receipt_desc", "Desc for Receipt"],
  ["location", "Location"], ["hotlist", "Hotlist Inclusion (Y/N)"],
  ["bottle_deposit", "Bottle Deposit Amount"], ["tare_weight", "Default Tare Wt"],
  ["expiry_days", "Default # Expiration Days"],
  ["keyword1", "Keyword"], ["keyword2", "Keyword"], ["keyword3", "Keyword"],
  ["keyword4", "Keyword"], ["keyword5", "Keyword"], ["keyword6", "Keyword"],
  ["keyword7", "Keyword"], ["shelf_tag_status", "Shelf Tag Status"],
  ["green_local", "Green Info - Local (Y/N)"], ["green_regional", "Green Info - Regional (Y/N)"],
  ["green_organic", "Green Info - Organic (Y/N)"],
  ["green_free_range", "Green Info - Free Range (Y/N)"],
  ["green_fair_trade", "Green Info - Fair Trade (Y/N)"],
  ["green_p6", "Green Info P6 Standards (Y/N)"],
  ["green_independent", "Green Info - Independent (Y/N)"],
  ["green_non_gmo", "Green Info Non-GMO (Y/N)"], ["basics", "Basics (Y/N)"],
  ["custom", "Custom (Y/N)"], ["qty_received", "Quantity Received"],
  ["sale_price", "Sale Unit Price"], ["sale_cost", "Sale Unit Cost"],
  ["sale_starts", "Starts On"], ["sale_ends", "Ends On"],
  ["sale_with_member_disc", "Use Sale Price With Member Discounts"],
  ["sale_members_only", "Restrict Sale to Members Only (Y/N)"], ["flyer_type", "Flyer Type"],
  ["member_sale_price", "Member Only Sale Unit Price"],
  ["member_sale_starts", "Date Member Only Sale Starts"],
  ["member_sale_ends", "Date Member Only Sale Ends"],
  ["member_sale_with_disc", "Use Member Only Sale with Member Discounts"],
  ["qty_on_hand", "Inventory QOH"], ["reorder_level", "Inventory Re-Order Level"],
  ["ideal_level", "Inventory Ideal Level"], ["out_of_stock", "Out of Stock"],
  ["age_minimum", "Age Minimum (Y/N)"], ["active", "Active (Y/N)"],
  ["date_added", "Date Added"], ["date_last_sold", "Date Last Sold"],
  ["sales_6mo", "$Sales for Last 6 Months"], ["alt_code", "Alternate Item Code"],
  ["signage_text", "Signage Text"],
  ["old_code", "Old Item Code (Only Use when changing the Item Code)"],
  ["item_int", "Item Int# (CoPOS Internal Use Only)"],
  ["allergen_string", "Allergen String (CoPOS Internal Use Only)"],
];
export const ITEM_KEYS = ITEM_COLUMNS.map(([k]) => k);
export const ITEM_LABELS = ITEM_COLUMNS.map(([, l]) => l);

export const CATEGORY_COLUMNS = [
  ["code", "Category Code"], ["description", "Description"], ["food_item", "Food Item"],
  ["random_weight", "Random Weight"], ["margin", "Category Default Margin"],
];
export const PRICING_COLUMNS = [
  ["code", "UPC/PLU"], ["description", "Description"], ["unit_cost", "Unit Cost"],
  ["unit_srp", "Unit SRP"], ["qty_case", "Qty/Case"], ["case_cost", "Case Cost"],
  ["case_retail", "Case Retail"],
];
export const SALE_FILE_COLUMNS = [
  ["code", "UPC/PLU"], ["vendor_sku", "Vendor Code (SKU)"], ["description", "Item Description"],
  ["qty_case", "Qty/Case"], ["starts_on", "Start Date"], ["ends_on", "End Date"],
  ["sale_cost", "Sale Cost (CS/EA)"], ["sale_unit", "CS/EA"], ["sale_price", "Sale Unit Price"],
].map(([k, l]) => [k, l]);
export const LOCATION_COLUMNS = [
  ["code", "Location Code"], ["description", "Description"], ["linear_feet", "Linear Feet"],
];

export const MOVEMENT_COLUMNS = [
  ["code", "Item Code"], ["description", "Description"], ["department", "Department"],
  ["category", "Category"], ["brand", "Brand"], ["vendor", "Vendor"], ["cost", "Cost"],
  ["srp", "SRP"], ["cogs", "COGS"], ["gross_profit", "Gross Profit"],
  ["achieved_margin", "Achieved Margin"], ["applied_margin", "Applied Margin"],
  ["date_added", "Date Added"], ["date_last_sold", "Date Last Sold"],
  ["sold_6mo", "Sold last 6 months"], ["sold_3mo", "Sold last 3 months"],
  ["sold_30d", "Sold last 30 days"], ["inactive", "Inactive"],
];
// CoPOS Option 3.21 Daily Sales (Movement) By Item report (44 columns).
export const DAILY_MOVEMENT_COLUMNS = [
  ["code", "Item Code"], ["description", "Item Description"], ["brand", "Brand"],
  ["pack_size", "Pack Size"], ["vendor_code", "Vendor Code"], ["vendor_sku", "Vendor SKU"],
  ["category_code", "Category Code"], ["department", "Department"],
  ["item_location", "Item Location"], ["current_unit_srp", "Current Unit SRP"],
  ["current_unit_cost", "Current Unit Cost"], ["applied_margin", "Applied Margin"],
  ["avg_srp", "Avg SRP"], ["avg_cost", "Avg Cost"], ["qty_sold", "Qty Sold"],
  ["qty_sold_on_sale", "Qty Sold (While On Sale)"], ["total_srp", "Total SRP"],
  ["total_cogs", "Total COGS"], ["gross_profit", "Gross Profit"],
  ["gross_profit_regular", "Gross Profit (Regular)"],
  ["gross_profit_on_sale", "Gross Profit (On Sale)"], ["achieved_margin", "Achieved Margin"],
  ["member_avg_srp", "Member Avg SRP"], ["member_qty_sold", "Member Qty Sold"],
  ["member_total_srp", "Member Total SRP"], ["member_total_cogs", "Member Total COGS"],
  ["member_gross_profit", "Member Gross Profit"],
  ["member_achieved_margin", "Member Achieved Margin"],
  ["non_member_avg_srp", "Non-Member Avg SRP"], ["non_member_qty_sold", "Non-Member Qty Sold"],
  ["non_member_total_srp", "Non-Member Total SRP"],
  ["non_member_total_cogs", "Non-Member Total COGS"],
  ["non_member_gross_profit", "Non-Member Gross Profit"],
  ["non_member_achieved_margin", "Non-Member Achieved Margin"],
  ["last_sold_on", "Last Sold On"], ["gen_sale_price", "Gen Sale Price"],
  ["gen_sale_starts", "Gen Sale Starts"], ["gen_sale_ends", "Gen Sale Ends"],
  ["mo_sale_price", "M/O Sale Price"], ["mo_sale_starts", "M/O Sale Starts"],
  ["mo_sale_ends", "M/O Sale Ends"], ["qty_low", "Qty Low"], ["qty_spoiled", "Qty Spoiled"],
  ["qty_case", "Qty/Case"],
];
export const DAILY_MOVEMENT_NUMERIC_KEYS = new Set([
  "current_unit_srp", "current_unit_cost", "applied_margin", "avg_srp", "avg_cost",
  "qty_sold", "qty_sold_on_sale", "total_srp", "total_cogs", "gross_profit",
  "gross_profit_regular", "gross_profit_on_sale", "achieved_margin",
  "member_avg_srp", "member_qty_sold", "member_total_srp", "member_total_cogs",
  "member_gross_profit", "member_achieved_margin", "non_member_avg_srp",
  "non_member_qty_sold", "non_member_total_srp", "non_member_total_cogs",
  "non_member_gross_profit", "non_member_achieved_margin", "gen_sale_price",
  "mo_sale_price", "qty_low", "qty_spoiled", "qty_case",
]);
export const TLOG_LAYOUTS = {
  SH: ["txn_type", "record_type", "sale_date", "sale_no", "gross_sale", "voided", "total_discount", "basic_member_discount", "worker_member_discount", "senior_discount", "employee_discount", "other_discount", "total_coupons", "manufacturer_coupons", "store_coupons", "total_sale", "sales_tax_total", "sales_tax_high", "sales_tax_low", "net_sale", "taxable_sales", "taxable_high", "taxable_low", "cash_paid_in", "cash_back", "check_paid_in", "credit_card_paid_in", "gift_cert_paid_in", "ebt_paid_in", "fees_paid_in", "charged_to_iou", "sale_time", "items_in_sale", "seconds_to_ring", "register_session", "cashier", "register_no", "member_no", "member_internal", "check_no", "gift_cert_purchased", "deposits_paid_in", "deposits_paid_out", "credit_card_code", "credit_card_internal", "amount_charged_cc", "non_member_surcharge", "iou_paid", "iou_written_off", "iou_credit", "pct_basic_member_discount", "pct_senior_discount", "pct_worker_discount", "pct_employee_discount", "pct_other_discount", "reserved_56", "uncollected_sales_tax", "total_if_tax_collected", "total_if_low_tax", "total_if_high_tax", "tax_exempt_entity", "iou_repaid", "iou_repaid_pointer", "equity_paid_in", "equity_paid_date", "reserved_66", "base_payment", "repeating_fee", "equity_segment", "non_equity_segment", "member_join_flag", "member_join_cashier", "savings_on_sale_items", "special_order_deposit_used", "customer_internal", "special_ordered_items", "cogs", "gross_profit", "void_flag", "voided_by", "special_order_deposit_later", "zip_code", "periodic_discount", "periodic_discount_type", "donated_discount", "donated_discount_bucket", "wic_paid_in", "wic_coupons", "patronage_accrued", "donations_paid", "special_order_balance_used", "special_order_deposit_collected", "special_order_deposit_returned", "bag_charges", "rerun_from_void", "paper_gift_cert_code", "import_flag", "consignee_reimburse", "attached_member_internal", "variable_day_member_flag", "fixed_one_time_discount", "storewide_coupon", "storewide_coupon_type", "delivery_charge"],
  SL: ["txn_type", "record_type", "sale_date", "sale_no", "item_code", "item_internal", "units_of_sale", "department", "category_code", "category_internal", "food_item", "random_weight", "base_price", "price_used", "sale_indicator", "qty_sold", "extension", "sales_tax", "low_rate_tax_ind", "item_coupon_amount", "coupon_type", "variable_coupon_amount", "special_order_no", "special_order_items_received", "special_order_contract_price", "cogs", "gross_profit", "price_override", "price_increment", "bottle_deposit_increment", "wic_coupon_amount", "qty_pack", "singles_price", "line_discount_suppression", "sales_tax_adjustment", "price_overwritten_units"],
  RH: ["txn_type", "record_type", "return_date", "return_no", "gross_return", "total_return", "sales_tax_total", "sales_tax_high", "sales_tax_low", "net_return", "register_no", "return_time", "cashier", "returned_items", "basic_member_discount", "senior_discount", "worker_discount", "employee_discount", "other_discount", "member_no", "member_internal", "return_method_code", "credit_card_code", "credit_card_internal", "non_member_surcharge", "total_bottle_deposits", "pct_total_discount", "pct_senior_discount", "pct_worker_discount", "pct_employee_discount", "store_credit_pointer", "non_member_name", "non_member_phone", "return_method_unused", "tax_exempt_member", "taxable_returns_total", "taxable_returns_high", "taxable_returns_low", "customer_internal", "consignor_payout"],
  RL: ["txn_type", "record_type", "return_date", "return_no", "item_code", "item_internal", "item_units", "department", "category_code", "category_internal", "food_item", "random_weight", "price_used", "sale_indicator", "qty_returned", "extension", "sales_tax", "item_bad", "gross_return", "bottle_deposits", "cogs", "random_weight_uom"],
};

export const ITEM_DEFAULTS = {
  department: "1", item_units: "EA", food_item: "Y", random_weight: "N",
  ebt_eligible: "Y", discountable: "Y", taxable: "N", shelf_tags: "Y", hotlist: "N",
  active: "Y", qty_on_hand: 0, qty_received: 0,
};

export const DEFAULT_MAPPING = {
  default_department: "1", default_vendor: "UNFI", default_margin: 33.0,
  default_food: "Y", default_ebt: "Y", default_discountable: "Y", default_taxable: "N",
  default_shelf_tags: "Y", default_expiry_days: "", default_units: "EA",
  random_weight_categories: ["Produce", "Bulk", "Meat & Seafood", "Deli", "Bakery"],
  target_label: "copos-import", categories: {}, brand_codes: {}, category_departments: {},
};

export const ITEM_PREAMBLE = [
  "CoPOS Item File (tab-delimited) - generated by copos-bridge (web)",
  "Load with CoPOS option 4.1 (ITEMS###.TXT) or option 8.1 / 8.8.8 for cost and price updates.",
  "Columns follow the CoPOS Item Template layout; blank optional columns are left untouched.",
];
export const CATEGORY_PREAMBLE = [
  "CoPOS Item Category File (tab-delimited) - generated by copos-bridge (web)",
  "Load with CoPOS option 4.2 as ITMCAT.TXT; matching category codes are overwritten.",
];
export const PRICING_PREAMBLE = [
  "CoPOS Price Change File (tab-delimited) - generated by copos-bridge (web)",
  "Load with CoPOS option 8.9.9 (Process Price Change Files) as IPTMP###.TXT.",
];

export function cleanText(value) {
  if (value === null || value === undefined) return "";
  let s = String(value).replace(/\u00a0/g, " ").replace(/\u200b/g, "").normalize("NFKC");
  s = s.replace(/[\t\r\n]+/g, " ").replace(/\s{2,}/g, " ");
  return s.trim();
}

export function cleanDescription(value) {
  return cleanText(value).replace(/^[ _*#~|-]+|[ _*#~|-]+$/g, "");
}

export function parseNumber(value) {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  let s = cleanText(value);
  if (!s || ["-", "--", "N/A", "n/a"].includes(s)) return null;
  const neg = s.startsWith("(") && s.endsWith(")");
  s = s.replace(/^\(+|\)+$/g, "").replace(/[$,%]/g, "").trim();
  s = s.replace(/[^0-9.\-]/g, "");
  if (["", "-", ".", "-."].includes(s)) return null;
  const v = Number(s);
  if (!Number.isFinite(v)) return null;
  return neg ? -v : v;
}

export function yn(value, defaultValue = "N") {
  const s = cleanText(value).toLowerCase();
  if (["y", "yes", "true", "t", "1"].includes(s)) return "Y";
  if (["n", "no", "false", "f", "0"].includes(s)) return "N";
  return defaultValue;
}

export function flagYes(value) {
  return cleanText(value).toUpperCase().startsWith("Y");
}

export function digitsOnly(value) {
  return String(value ?? "").replace(/\D/g, "");
}

export function splitPackSuffix(raw) {
  const s = cleanText(raw);
  const m = /^(\d{8,14})\s*[-/]\s*(\d{1,3})$/.exec(s);
  return m ? [m[1], m[2]] : [s, ""];
}

export function canonicalCode(raw) {
  const s = cleanText(raw);
  if (!s) return "";
  const [base] = splitPackSuffix(s);
  const plu = /^(?:\.|plu\s*[:#]?\s*)(\d{1,7})$/i.exec(base);
  if (plu) return "PLU:" + (plu[1].replace(/^0+/, "") || "0");
  if (/^\d+$/.test(base)) {
    if (base.length >= 8 && base.length <= 14) return base.padStart(14, "0");
    if (base.length >= 1 && base.length <= 7) return "PLU:" + (base.replace(/^0+/, "") || "0");
    if (base.length > 14) return base.slice(0, 14).padStart(14, "0");
  }
  return "RAW:" + base.toUpperCase();
}

export function isGtinKey(key) {
  return Boolean(key) && key.length === 14 && /^\d+$/.test(key);
}

export function gtinCheckDigit(body) {
  let total = 0;
  const rev = [...body].reverse();
  for (let i = 0; i < rev.length; i += 1) {
    total += Number(rev[i]) * (i % 2 === 0 ? 3 : 1);
  }
  return String((10 - (total % 10)) % 10);
}

export function gtinValid(code) {
  const d = digitsOnly(code);
  if (![8, 12, 13, 14].includes(d.length)) return false;
  return d.slice(-1) === gtinCheckDigit(d.slice(0, -1));
}

export function displayUpc(raw) {
  const [base] = splitPackSuffix(raw);
  const s = cleanText(base);
  if (/^\.\d{1,7}$/.test(s)) return s;
  const d = digitsOnly(s);
  if (d && /^[\d\s-]+$/.test(s)) return d;
  return s;
}

// PLU cross-check for zero-padded UPCs (5+ leading zeros).
// Barcode-inventory scans can arrive as 000000050128 while CoPOS stores the
// PLU code 50128 (or a shorter last-3/4/5/6-digit form), and scale-style
// codes can carry one trailing check/sequence digit after the PLU:
// 000000800235 -> 80023, 000000506670 -> 50667.  These helpers are fallbacks
// only; normal GTIN/PLU candidates win first.
const ZERO_PADDED_PLU_RE = /^0{5,}\d+$/;

export function isZeroPaddedPlu(rawCode) {
  const s = cleanText(rawCode).replace(/^'/, "");
  const [base] = splitPackSuffix(s);
  return ZERO_PADDED_PLU_RE.test(base);
}

export function pluCrossCheckCandidates(rawCode) {
  const s = cleanText(rawCode).replace(/^'/, "");
  const [base] = splitPackSuffix(s);
  if (!ZERO_PADDED_PLU_RE.test(base)) return [];
  const out = [];
  const add = (value) => {
    const c = cleanText(value);
    if (c && !out.includes(c)) out.push(c);
  };
  const stripped = base.replace(/^0+/, "");
  if (stripped && [4, 6, 8].includes(stripped.length)) {
    const prefix = stripped.slice(0, -1);
    if (prefix && prefix.length >= 1 && prefix.length <= 7) {
      add(prefix);
      add("." + prefix);
    }
  }
  for (const n of [6, 5, 4, 3]) {
    if (base.length < n) continue;
    const suffix = base.slice(-n);
    const digits = suffix.replace(/^0+/, "") || "0";
    for (const candidate of [digits, suffix, "." + digits, "." + suffix]) add(candidate);
  }
  if (stripped && stripped.length >= 1 && stripped.length <= 7) {
    add(stripped);
    add("." + stripped);
  }
  return out;
}

export function pluCrossCheckCanonicalKeys(rawCode) {
  const keys = [];
  for (const candidate of pluCrossCheckCandidates(rawCode)) {
    if (!/^\.?\d{1,7}$/.test(candidate)) continue;
    const key = canonicalCode(candidate);
    if (key.startsWith("PLU:") && !keys.includes(key)) keys.push(key);
  }
  return keys;
}

function validYmd(y, m, d) {
  if (!Number.isInteger(y) || !Number.isInteger(m) || !Number.isInteger(d)) return false;
  if (m < 1 || m > 12 || d < 1 || d > 31) return false;
  const dt = new Date(Date.UTC(y, m - 1, d));
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
}

export function parseDateIso(value) {
  const s = cleanText(value);
  if (!s) return "";
  const iso = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(s);
  if (iso) {
    const y = Number(iso[1]), mo = Number(iso[2]), d = Number(iso[3]);
    return validYmd(y, mo, d) ? `${String(y).padStart(4, "0")}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}` : "";
  }
  const us = /^(\d{1,2})[/-](\d{1,2})[/-](\d{2}|\d{4})(?:[ T].*)?$/.exec(s);
  if (us) {
    const mo = Number(us[1]), d = Number(us[2]);
    let yr = Number(us[3]);
    if (us[3].length === 2) yr = yr < 80 ? 2000 + yr : 1900 + yr;
    return validYmd(yr, mo, d) ? `${String(yr).padStart(4, "0")}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}` : "";
  }
  const compact = /^(\d{4})(\d{2})(\d{2})$/.exec(s);
  if (compact) {
    const y = Number(compact[1]), mo = Number(compact[2]), d = Number(compact[3]);
    return validYmd(y, mo, d) ? `${compact[1]}-${compact[2]}-${compact[3]}` : "";
  }
  return "";
}

export function excelDateToIso(value) {
  const s = cleanText(value).replace(/^'/, "");
  if (!s) return "";
  const num = Number(s);
  if (Number.isFinite(num) && num >= 20000 && num <= 90000) {
    const d = new Date(Date.UTC(1899, 11, 30) + Math.trunc(num) * 86400000);
    return d.toISOString().slice(0, 10);
  }
  return parseDateIso(s);
}

export function formatDateUs(iso) {
  const s = parseDateIso(iso);
  if (!s) return "";
  const [y, m, d] = s.split("-");
  return `${m}/${d}/${y}`;
}

export function brandCode(brand) {
  const s = cleanText(brand).toUpperCase().normalize("NFKD").replace(/[^\x00-\x7F]/g, "");
  if (!s) return "";
  return s.replace(/[^A-Z0-9]/g, "").slice(0, 6);
}

export function receiptDescription(desc, maxlen = 30) {
  return cleanDescription(desc).toUpperCase().replace(/\s{2,}/g, " ").slice(0, maxlen).trim();
}

export function categoryCodeFor(name, taken = new Set(), maxlen = 8) {
  const takenUpper = new Set([...taken].map((x) => String(x).toUpperCase()));
  let s = cleanText(name).toUpperCase().normalize("NFKD").replace(/[^\x00-\x7F]/g, "");
  const words = s.split(/[^A-Z0-9]+/).filter((w) => w && !["AND", "THE", "OF", "A"].includes(w));
  let base;
  if (!words.length) base = "CAT";
  else if (words.length === 1) base = words[0].slice(0, maxlen);
  else base = words.join("").slice(0, maxlen);
  base = base.slice(0, maxlen) || "CAT";
  let code = base;
  let n = 2;
  while (takenUpper.has(code.toUpperCase())) {
    const suffix = String(n);
    code = base.slice(0, maxlen - suffix.length) + suffix;
    n += 1;
  }
  return code;
}

export function categoryDescription(name, maxlen = 30) {
  let s = cleanText(name);
  if (s && s === s.toUpperCase() && /[A-Za-z]/.test(s)) {
    s = s.toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());
  }
  return s.slice(0, maxlen).trim();
}

export function guessRandomWeight(categoryName) {
  const c = cleanText(categoryName).toLowerCase();
  return ["produce", "bulk", "meat", "seafood", "deli", "bakery", "floral"].some((k) => c.includes(k));
}

export function cleanSize(value) {
  return cleanText(value).replace(/\s{2,}/g, " ").slice(0, 20).trim();
}

export function splitKeywords(...parts) {
  const words = [];
  for (const part of parts) {
    const found = cleanText(part).match(/[A-Za-z0-9][A-Za-z0-9'&.\-]+/g) || [];
    for (let w of found) {
      w = w.replace(/[.,-]+$/g, "").toLowerCase();
      if (w.length >= 3 && !words.includes(w)) {
        words.push(w);
        if (words.length >= 7) return words;
      }
    }
  }
  return words;
}

export function normHeaderLabel(s) {
  return cleanText(s).toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
}

export function splitTsvLine(line) {
  return String(line ?? "").replace(/\r$/, "").split("\t");
}

function headerColumnMap(cells, spec) {
  // Map header labels to spec keys; repeated labels (Keyword) consume keys in order.
  const labelMap = new Map();
  for (const [key, label] of spec) {
    const n = normHeaderLabel(label);
    if (!labelMap.has(n)) labelMap.set(n, []);
    labelMap.get(n).push(key);
  }
  const aliases = {
    upcplu: "code", upc: "code", code: "code", itemcode: "code", item: "code",
    description: "description", itemdescription: "description",
    department: "department", departmentno: "department",
    itemcategorycode: "category_code", category: "category_code", coposcategory: "category_code",
    brandcode: "brand_code", brand: "brand_code", brandname: "brand_code",
    vendorcode: "vendor_code", vendor: "vendor_code",
    vendorsku: "vendor_sku", vendorcodesku: "vendor_sku", sku: "vendor_sku",
    unitcost: "unit_cost", margin: "margin", unitsrp: "unit_srp", srp: "unit_srp", msrp: "unit_srp",
    casecost: "case_cost", caseretail: "case_retail", casesrp: "case_retail", qtycase: "qty_case",
    breakpack: "break_pack", singleitemprice: "single_item_price", memberonlyprice: "member_price",
    packsize: "pack_size", size: "pack_size", pack: "pack_size", itemunits: "item_units",
    fooditemyn: "food_item", foodflagyn: "food_item", fooditem: "food_item",
    randomwtpricingyn: "random_weight", randomwtflagyn: "random_weight", randomweight: "random_weight",
    ebtyn: "ebt_eligible", ebtingyn: "ebt_eligible", ebteligible: "ebt_eligible",
    discountableyn: "discountable", discountableflagyn: "discountable",
    taxableyn: "taxable", shelftagsyn: "shelf_tags", shelftags: "shelf_tags",
    descforreceipt: "receipt_desc", receiptdesc: "receipt_desc", location: "location",
    hotlistinclusionyn: "hotlist", hotlistedyn: "hotlist", hotlist: "hotlist",
    bottledepositamount: "bottle_deposit", attachedbottledeposit: "bottle_deposit",
    defaulttarewt: "tare_weight", deftarewt: "tare_weight",
    defexpirationdays: "expiry_days", defaultexpirationdays: "expiry_days",
    shelftagstatus: "shelf_tag_status", localyn: "green_local", greeninfolocalyn: "green_local",
    regionalyn: "green_regional", greeninforegionalyn: "green_regional",
    organicyn: "green_organic", greeninfoorganicyn: "green_organic",
    freerangeyn: "green_free_range", greeninfofreerangeyn: "green_free_range",
    fairtradeyn: "green_fair_trade", greeninfofairtradeyn: "green_fair_trade",
    p6cooperativeprinciplesyn: "green_p6", greeninfop6standardsyn: "green_p6",
    independent: "green_independent", independentyn: "green_independent", greeninfoindependentyn: "green_independent",
    nongmo: "green_non_gmo", nongmoyn: "green_non_gmo", greeninfonongmoyn: "green_non_gmo",
    basics: "basics", basicsyn: "basics", customgreenfield: "custom", customyn: "custom",
    qtyreceived: "qty_received", quantityreceived: "qty_received",
    saleunitprice: "sale_price", saleunitcost: "sale_cost",
    datesalestarts: "sale_starts", startson: "sale_starts", startdate: "sale_starts",
    datesaleends: "sale_ends", endson: "sale_ends", enddate: "sale_ends",
    usesalepricewithmemberdiscounts: "sale_with_member_disc", usesalepricewithmemberdiscountsyn: "sale_with_member_disc",
    restrictsaletomembersonlyyn: "sale_members_only", restrictedtomembersonlyyn: "sale_members_only",
    flyertype: "flyer_type", memberonlysaleunitprice: "member_sale_price",
    datememberonlysalestarts: "member_sale_starts",
    datememberonlysaleends: "member_sale_ends",
    usememberonlysalewithmemberdiscounts: "member_sale_with_disc",
    usemosalepricewithmemberdiscountsyn: "member_sale_with_disc",
    inventoryqoh: "qty_on_hand", qoh: "qty_on_hand", quantityonhand: "qty_on_hand",
    quantity: "qty_on_hand", count: "qty_on_hand", inventoryreorderlevel: "reorder_level",
    inventoryideallevel: "ideal_level", outofstock: "out_of_stock",
    minimumageyn: "age_minimum", ageminimumyn: "age_minimum",
    activeyn: "active", dateadded: "date_added", datelastsold: "date_last_sold",
    saleslast6months: "sales_6mo", netsaleslast6completedmos: "sales_6mo",
    alternateitemcode: "alt_code", signagetext: "signage_text",
    olditemcode: "old_code",
    itemint: "item_int", itemintcoposinternaluseonly: "item_int",
    allergenstring: "allergen_string", allergenstringcoposinternaluseonly: "allergen_string",
    categorycode: "code", categorydefaultmargin: "margin",
  };
  const used = new Set();
  const colKeys = [];
  for (const cell of cells) {
    const n = normHeaderLabel(cell);
    let key = null;
    const compact = n.replace(/\s+/g, "");
    const candidates = labelMap.get(n) || labelMap.get(compact) || [];
    if (candidates.length) {
      for (const c of candidates) {
        if (!used.has(c)) { key = c; break; }
      }
    }
    if (!key) {
      const a = aliases[compact];
      if (a && (spec.some(([k]) => k === a))) key = a;
    }
    if (key) used.add(key);
    colKeys.push(key);
  }
  return colKeys;
}

export function parseTableText(text, spec) {
  const lines = String(text ?? "").replace(/^\ufeff/, "").split(/\r?\n/);
  const allLabels = new Set(spec.map(([, l]) => normHeaderLabel(l)));
  let headerIdx = -1;
  let colKeys = [];
  for (let i = 0; i < Math.min(lines.length, 20); i += 1) {
    if (!lines[i].trim()) continue;
    const cells = splitTsvLine(lines[i]);
    const mapped = headerColumnMap(cells, spec);
    const found = mapped.filter(Boolean).length;
    if (found >= Math.min(3, spec.length)) {
      headerIdx = i;
      colKeys = mapped;
      break;
    }
  }
  const out = [];
  if (headerIdx >= 0) {
    for (const line of lines.slice(headerIdx + 1)) {
      if (!line.trim()) continue;
      const cells = splitTsvLine(line);
      if (!cells.some((c) => c.trim())) continue;
      const row = Object.fromEntries(spec.map(([k]) => [k, ""]));
      for (let c = 0; c < cells.length; c += 1) {
        const key = colKeys[c];
        if (key && key in row) row[key] = cells[c];
      }
      if (Object.values(row).some(Boolean)) out.push(row);
    }
    return out;
  }
  // Positional fallback, skipping preamble rows.
  let dataStarted = false;
  for (const line of lines) {
    if (!line.trim()) continue;
    const cells = splitTsvLine(line);
    if (!cells.some((c) => c.trim())) continue;
    if (!dataStarted) {
      const nonEmpty = cells.filter(Boolean);
      const first = (cells[0] || "").toLowerCase();
      if (nonEmpty.length <= 2 && (first.startsWith("copos") || first.includes("template") || first.includes("import") || first.includes("worksheet"))) continue;
      if (nonEmpty.length <= 2 && !/\d/.test(cells[0] || "")) continue;
      dataStarted = true;
    }
    const row = {};
    for (let c = 0; c < spec.length; c += 1) row[spec[c][0]] = cells[c] ?? "";
    out.push(row);
  }
  return out;
}

export function sanitizeCell(value) {
  if (value === null || value === undefined) return "";
  return String(value).replace(/[\t\r\n]+/g, " ").trim();
}

export function writeTableText(spec, rows, { preamble = [], header = true } = {}) {
  const lines = [...preamble];
  if (header) lines.push(spec.map(([, l]) => l).join("\t"));
  for (const row of rows) {
    lines.push(spec.map(([k]) => sanitizeCell(row[k])).join("\t"));
  }
  return lines.join("\n") + "\n";
}

export function parseCategoryText(text) {
  return parseTableText(text, CATEGORY_COLUMNS)
    .filter((r) => r.code || r.description)
    .map((r) => ({
      code: cleanText(r.code), description: cleanText(r.description),
      food_item: cleanText(r.food_item), random_weight: cleanText(r.random_weight),
      margin: parseNumber(r.margin),
    }));
}

export function parsePricingText(text) {
  return parseTableText(text, PRICING_COLUMNS).filter((r) => cleanText(r.code)).map((r) => ({
    code: cleanText(r.code), description: cleanText(r.description),
    unit_cost: parseNumber(r.unit_cost), unit_srp: parseNumber(r.unit_srp),
    qty_case: parseNumber(r.qty_case), case_cost: parseNumber(r.case_cost),
    case_retail: parseNumber(r.case_retail),
  }));
}

export function parseLocationText(text) {
  return parseTableText(text, LOCATION_COLUMNS).filter((r) => cleanText(r.code)).map((r) => ({
    code: cleanText(r.code), description: cleanText(r.description),
    linear_feet: parseNumber(r.linear_feet),
  }));
}

const COUNT_ALIASES = {
  "item code": "code", "upc/plu": "code", upc: "code", code: "code", item: "code",
  quantity: "quantity", qty: "quantity", "qty on hand": "quantity",
  "quantity on hand": "quantity", count: "quantity", qoh: "quantity", "inventory qoh": "quantity",
  "break pack": "break_pack", description: "description", "item description": "description",
  brand: "brand", location: "location", department: "department", "department #": "department",
  category: "category", "item category": "category", "item category code": "category",
};

export const COUNT_COLUMNS = [
  ["code", "Item Code"],
  ["quantity", "Quantity"],
  ["break_pack", "Break Pack"],
  ["description", "Description"],
  ["brand", "Brand"],
  ["location", "Location"],
  ["department", "Department"],
  ["category", "Category"],
];

export function parseCountsText(text) {
  const lines = String(text ?? "").replace(/^\ufeff/, "").split(/\r?\n/);
  let headerIdx = -1;
  let colMap = {};
  for (let i = 0; i < Math.min(lines.length, 16); i += 1) {
    const cells = splitTsvLine(lines[i]).map(normHeaderLabel);
    const mapped = {};
    cells.forEach((c, col) => { if (COUNT_ALIASES[c]) mapped[col] = COUNT_ALIASES[c]; });
    const vals = Object.values(mapped);
    if (vals.includes("code") || vals.includes("quantity")) { headerIdx = i; colMap = mapped; break; }
  }
  const toRow = (vals) => {
    const code = cleanText(vals.code).replace(/^'/, "");
    if (!code) return null;
    return {
      code, description: cleanText(vals.description),
      quantity: parseNumber(vals.quantity) ?? 0,
      break_pack: cleanText(vals.break_pack), brand: cleanText(vals.brand),
      location: cleanText(vals.location), department: cleanText(vals.department),
      category: cleanText(vals.category),
    };
  };
  const out = [];
  if (headerIdx >= 0) {
    for (const line of lines.slice(headerIdx + 1)) {
      if (!line.trim()) continue;
      const cells = splitTsvLine(line);
      const row = {};
      for (const [col, key] of Object.entries(colMap)) row[key] = cells[Number(col)] ?? "";
      const r = toRow(row);
      if (r) out.push(r);
    }
    return out;
  }
  let started = false;
  for (const line of lines) {
    if (!line.trim()) continue;
    const cells = splitTsvLine(line);
    if (!cells.some((c) => c.trim())) continue;
    if (!started) {
      if (cells.filter(Boolean).length <= 2 && !/\d/.test(cells[0] || "")) continue;
      started = true;
    }
    const r = toRow({
      code: cells[0] ?? "", quantity: cells[1] ?? "", break_pack: cells[2] ?? "",
      description: cells[3] ?? "", brand: cells[4] ?? "", location: cells[5] ?? "",
    });
    if (r) out.push(r);
  }
  return out;
}

export function parseSaleFileText(text) {
  return parseTableText(text, SALE_FILE_COLUMNS).filter((r) => cleanText(r.code) || cleanText(r.description)).map((r) => ({
    code: cleanText(r.code).replace(/^'/, ""), vendor_sku: cleanText(r.vendor_sku),
    description: cleanText(r.description), qty_case: parseNumber(r.qty_case),
    starts_on: cleanText(r.starts_on), ends_on: cleanText(r.ends_on),
    sale_cost: parseNumber(r.sale_cost), sale_unit: cleanText(r.sale_unit),
    sale_price: parseNumber(r.sale_price),
  }));
}

export function parseMovementText(text) {
  return parseTableText(text, MOVEMENT_COLUMNS, 16).filter((r) => cleanText(r.code)).map((r) => ({
    code: cleanText(r.code).replace(/^'/, ""), description: cleanText(r.description),
    department: cleanText(r.department), category: cleanText(r.category),
    brand: cleanText(r.brand), vendor: cleanText(r.vendor),
    cost: parseNumber(r.cost), srp: parseNumber(r.srp), cogs: parseNumber(r.cogs),
    gross_profit: parseNumber(r.gross_profit), achieved_margin: parseNumber(r.achieved_margin),
    applied_margin: parseNumber(r.applied_margin), date_added: cleanText(r.date_added),
    date_last_sold: cleanText(r.date_last_sold), sold_6mo: parseNumber(r.sold_6mo),
    sold_3mo: parseNumber(r.sold_3mo), sold_30d: parseNumber(r.sold_30d),
    inactive: cleanText(r.inactive),
  }));
}

export function parseTlogText(text) {
  const txns = [];
  const byKey = new Map();
  const lines = String(text ?? "").replace(/^\ufeff/, "").split(/\r?\n/);
  for (let lineno = 0; lineno < lines.length; lineno += 1) {
    const raw = lines[lineno];
    if (!raw.trim()) continue;
    const cells = raw.replace(/\r$/, "").split("\t").map((c) => c.trim());
    if (cells.length < 2 || !["S", "R"].includes(cells[0]) || !["H", "L"].includes(cells[1])) continue;
    const ttype = cells[0], rec = cells[1];
    const names = TLOG_LAYOUTS[`${ttype}${rec}`] || [];
    if (!names.length) continue;
    const rd = {};
    for (let i = 0; i < names.length; i += 1) rd[names[i]] = cells[i] ?? "";
    rd._raw_fields = cells.length; rd._line = lineno + 1;
    const dateKey = ttype === "S" ? "sale_date" : "return_date";
    const noKey = ttype === "S" ? "sale_no" : "return_no";
    const key = `${ttype}|${cleanText(rd[dateKey])}|${cleanText(rd[noKey])}`;
    if (rec === "H") {
      const current = { txn_type: ttype, header: rd, lines: [] };
      txns.push(current);
      byKey.set(key, current);
    } else {
      let current = byKey.get(key);
      if (!current) {
        current = { txn_type: ttype, header: null, lines: [], _orphan: true };
        txns.push(current); byKey.set(key, current);
      }
      current.lines.push(rd);
    }
  }
  return txns;
}

export function detectTextKind(fileName, text) {
  const base = String(fileName || "").split(/[\\/]/).pop();
  const low = base.toLowerCase();
  const rowsPat = [
    [/^itmcat\.txt$/i, "categories"],
    [/^items\d*\.txt$/i, "items"],
    [/^iptmp\d*\.txt$/i, "pricing"],
    [/^sa\d+\.txt$/i, "sale_file"],
    [/^in\d{6}\.txt$/i, "counts"],
    [/^tx\d{6}\.(txt|tsv)$/i, "tlog"],
    [/^loc.*\.txt$/i, "location"],
  ];
  for (const [re, kind] of rowsPat) if (re.test(base)) return kind;
  const lines = String(text ?? "").split(/\r?\n/).filter((l) => l.trim()).slice(0, 20);
  for (const line of lines) {
    const plain = line.trim().toLowerCase();
    if (plain.includes("daily sales (movement) by item")) return "daily_movement";
  }
  for (const line of lines) {
    const cells = splitTsvLine(line);
    if (cells.length >= 20 && (cells[0] === "S" || cells[0] === "R") && (cells[1] === "H" || cells[1] === "L")) return "tlog";
  }
  for (const line of lines) {
    const cells = splitTsvLine(line).map(normHeaderLabel).map((x) => x.replace(/\s+/g, ""));
    if (!cells.length) continue;
    if (cells.includes("qtysold") && cells.includes("qtyspoiled")) return "daily_movement";
    if (cells[0] === "itemcode" && (cells.includes("soldlast6months") || cells.includes("itemmovement"))) return "movement";
    if (cells.includes("achievedmargin") && cells.includes("soldlast6months")) return "movement";
    if (cells[0] === "upcplu" || cells[0] === "upc") {
      if (cells.includes("itemcategorycode") || cells.includes("department")) return "items";
      if (cells.includes("startdate") || cells.includes("startson")) return "sale_file";
      if (cells.includes("unitcost") || cells.includes("unitsrp")) return "pricing";
      if (cells.includes("description")) return "items";
    }
    if (cells[0] === "categorycode") return "categories";
    if (cells[0] === "locationcode") return "location";
    if (["itemcode", "upc", "code"].includes(cells[0]) && (cells.includes("quantity") || cells.includes("qoh"))) return "counts";
  }
  return "unknown";
}

export function autoCategoryMap(categoryNames, options = {}) {
  const names = [...new Set((categoryNames || []).map(cleanText).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  const taken = new Set();
  const out = {};
  for (const name of names) {
    const code = categoryCodeFor(name, taken);
    taken.add(code.toUpperCase());
    out[name] = {
      code,
      description: categoryDescription(name),
      department: String(options.default_department || "1"),
      food: options.default_food || "Y",
      random_weight: guessRandomWeight(name) ? "Y" : "N",
      margin: Number(options.default_margin ?? 33),
    };
  }
  return out;
}

/** Full local-category -> CoPOS mapping used by both export and import: deterministic auto entries merged with user overrides. */
export function effectiveCategoryMapping(catalogInput, mappingInput = {}) {
  const products = catalogInput?.products || [];
  const names = [...new Set(products.map((p) => cleanText(p.category)).filter(Boolean))];
  const overrides = mappingInput && mappingInput.categories && typeof mappingInput.categories === "object" && !Array.isArray(mappingInput.categories)
    ? mappingInput.categories : {};
  return { ...(mappingInput || {}), categories: { ...autoCategoryMap(names, mappingInput || {}), ...overrides } };
}

function priceOf(p) {
  const srp = parseNumber(p.srp);
  if (srp !== null && srp > 0) return Math.round(srp * 100) / 100;
  for (const k of ["lowest_price", "highest_price"]) {
    const v = parseNumber(p[k]);
    if (v !== null && v > 0) return Math.round(v * 100) / 100;
  }
  return null;
}

function costOf(p) {
  const c = parseNumber(p.cost);
  return c !== null && c >= 0 ? Math.round(c * 100) / 100 : null;
}

export function normalizeCatalog(catalog) {
  const databases = catalog.databases || [];
  const dbBySlug = new Map(databases.map((d) => [d.slug, d.label]));
  const products = (catalog.products || []).map((p) => ({
    ...p,
    upc: cleanText(p.upc),
    title: cleanText(p.title),
    description: cleanText(p.description),
    brand: cleanText(p.brand),
    category: cleanText(p.category),
    size: cleanText(p.size),
    source_db: p.source_db || dbBySlug.get(p.db_slug) || p.db_slug || "",
    source_slug: p.db_slug || "",
    qty: p.quantity_on_hand !== undefined ? parseNumber(p.quantity_on_hand) || 0 : (parseNumber(p.shelf_stock) || 0) + (parseNumber(p.back_stock) || 0),
    price: priceOf(p),
    cost: costOf(p),
    canonical_key: canonicalCode(p.upc) || ("RAW:" + cleanText(p.upc).toUpperCase()),
  })).filter((p) => p.upc);
  const categories = catalog.categories || [...new Set(products.map((p) => p.category).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  return { ...catalog, databases, products, categories };
}

export function dedupeCatalog(rows) {
  const groups = new Map();
  const order = [];
  for (const r of rows) {
    const key = r.canonical_key || ("RAW:" + String(r.upc || "").toUpperCase());
    if (!groups.has(key)) { groups.set(key, []); order.push(key); }
    groups.get(key).push(r);
  }
  const kept = [];
  const duplicates = [];
  for (const key of order) {
    const group = groups.get(key);
    let best = group[0];
    let bestScore = null;
    group.forEach((r, idx) => {
      const score = [r.qty > 0 ? 1 : 0, r.price !== null ? 1 : 0, r.title ? 1 : 0, -idx];
      let better = !bestScore;
      if (bestScore) {
        for (let j = 0; j < score.length; j += 1) {
          if (score[j] !== bestScore[j]) { better = score[j] > bestScore[j]; break; }
        }
      }
      if (better) { bestScore = score; best = r; }
    });
    kept.push(best);
    for (const r of group) if (r !== best) duplicates.push({ ...r, chosen: best });
  }
  return [kept, duplicates];
}

export function buildCoposExport(catalogInput, mappingInput = {}, options = {}) {
  const catalog = normalizeCatalog(catalogInput);
  const selectedSlugs = options.databases ? new Set(options.databases) : null;
  const products = selectedSlugs ? catalog.products.filter((p) => selectedSlugs.has(p.source_slug)) : catalog.products;
  const selectedNames = [...new Set(products.map((p) => p.category).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  const autoMap = autoCategoryMap(selectedNames, mappingInput);
  const categoryMap = {};
  for (const name of selectedNames) {
    categoryMap[name] = { ...autoMap[name], ...(mappingInput.categories?.[name] || {}) };
  }
  const existing = mappingInput.categories || {};
  for (const [name, entry] of Object.entries(existing)) {
    if (!categoryMap[name]) categoryMap[name] = { ...autoMap[name], ...entry };
  }
  const defaults = { ...DEFAULT_MAPPING, ...mappingInput };
  const [kept, duplicates] = dedupeCatalog(products);
  const warnings = [];
  const usedCategories = [...new Set(kept.map((r) => r.category).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  const catRows = [];
  const categoryCodeByName = new Map();
  const usedCategoryCodes = new Map();
  const allocCategoryCode = (rawCode, name) => {
    let base = cleanText(rawCode).toUpperCase().slice(0, 8) || "CAT";
    let code = base;
    let n = 2;
    while (usedCategoryCodes.has(code) && usedCategoryCodes.get(code) !== name) {
      const suffix = String(n++);
      code = base.slice(0, Math.max(0, 8 - suffix.length)) + suffix;
    }
    usedCategoryCodes.set(code, name);
    return code;
  };
  for (const name of usedCategories) {
    const entry = categoryMap[name] || autoMap[name] || {};
    const rawCode = cleanText(entry.code || categoryCodeFor(name)).toUpperCase();
    let desc = cleanText(entry.description || categoryDescription(name));
    if (desc.length > 30) {
      warnings.push({ level: "warn", code: rawCode, message: `category description truncated to 30 chars: '${name}'` });
      desc = desc.slice(0, 30).trim();
    }
    if (rawCode.length > 8) {
      warnings.push({ level: "warn", code: rawCode, message: `category code '${rawCode}' longer than 8 chars; CoPOS allows 8` });
    }
    const code = allocCategoryCode(rawCode || categoryCodeFor(name), name);
    categoryCodeByName.set(name, code);
    catRows.push({
      code, description: desc, food_item: yn(entry.food ?? defaults.default_food, "Y"),
      random_weight: yn(entry.random_weight ?? "N", "N"),
      margin: entry.margin ?? defaults.default_margin,
    });
  }
  if (kept.some((r) => !r.category)) {
    const uncatOwner = usedCategoryCodes.get("UNCAT");
    if (uncatOwner && cleanText(uncatOwner).toLowerCase() === "uncategorized") {
      categoryCodeByName.set("", "UNCAT");
    } else {
      const code = allocCategoryCode("UNCAT", "");
      categoryCodeByName.set("", code);
      catRows.push({
        code, description: "Uncategorized", food_item: yn(defaults.default_food, "Y"),
        random_weight: "N", margin: defaults.default_margin,
      });
    }
  }
  const itemRows = [];
  const pricingRows = [];
  const seenUpc = new Set();
  for (const r of kept) {
    const upc = displayUpc(r.upc);
    if (!upc) continue;
    if (seenUpc.has(upc)) {
      warnings.push({ level: "warn", code: upc, message: "duplicate UPC/PLU after cleanup; keeping first row" });
      continue;
    }
    seenUpc.add(upc);
    if (isGtinKey(r.canonical_key) && !gtinValid(r.upc)) {
      warnings.push({ level: "warn", code: upc, message: "UPC/EAN check digit invalid (recorded anyway)" });
    }
    const desc = cleanText(r.title || r.description || r.brand || upc);
    if (desc.length > 40) warnings.push({ level: "info", code: upc, message: "description longer than 40 chars; not truncated" });
    const catName = r.category || "";
    const entry = catName ? (categoryMap[catName] || {}) : {};
    if (!catName) warnings.push({ level: "warn", code: upc, message: "no category; using Uncategorized category" });
    const catCode = categoryCodeByName.get(catName) || cleanText(entry.code || "UNCAT").slice(0, 8);
    const row = Object.fromEntries(ITEM_KEYS.map((k) => [k, ""]));
    const dept = String(entry.department ?? defaults.default_department ?? "1");
    const rw = yn(entry.random_weight ?? "N", "N");
    let margin = parseNumber(entry.margin ?? defaults.default_margin);
    if (margin === null && (entry.margin === "" || entry.margin === null)) margin = null;
    const price = r.price;
    const localCost = r.cost;
    let unitSrp = null, unitCost = null;
    if (price !== null && price > 0 && localCost !== null && localCost >= 0) {
      unitSrp = Math.round(price * 100) / 100;
      unitCost = Math.round(localCost * 100) / 100;
    } else if (price !== null && price > 0 && margin !== null) {
      unitSrp = Math.round(price * 100) / 100;
      unitCost = Math.round(price * (1 - margin / 100) * 100) / 100;
    } else if (price !== null && price > 0) {
      unitSrp = Math.round(price * 100) / 100;
    } else {
      warnings.push({ level: "info", code: upc, message: "no price; SRP/cost left blank" });
    }
    const brand = r.brand || "";
    const brandCodeOut = defaults.brand_codes?.[brand] || brandCode(brand);
    const vendor = defaults.default_vendor || "";
    const keywords = splitKeywords(brand, catName, desc).slice(0, 7);
    const locations = mappingInput.locations && typeof mappingInput.locations === "object" ? mappingInput.locations : {};
    const locEntry = [r.source_slug, r.source_db, r.db_slug].map((x) => cleanText(x).toLowerCase()).filter(Boolean)
      .map((k) => locations[k]).find((x) => x && (x.active === undefined || Number(x.active) !== 0));
    Object.assign(row, {
      code: upc, description: desc, department: dept, category_code: catCode,
      brand_code: brandCodeOut, vendor_code: vendor,
      unit_cost: unitCost !== null ? unitCost.toFixed(2) : "",
      margin: margin !== null && unitSrp !== null ? String(margin) : "",
      unit_srp: unitSrp !== null ? unitSrp.toFixed(2) : "",
      pack_size: cleanSize(r.size),
      item_units: rw === "Y" ? "LBS" : (defaults.default_units || "EA"),
      food_item: yn(entry.food ?? defaults.default_food, "Y"), random_weight: rw,
      ebt_eligible: yn(defaults.default_ebt, "Y"), discountable: yn(defaults.default_discountable, "Y"),
      taxable: yn(defaults.default_taxable, "N"), shelf_tags: yn(defaults.default_shelf_tags, "Y"),
      receipt_desc: receiptDescription(desc),
      expiry_days: (Number(r.expiry_days) > 0 ? String(Math.round(Number(r.expiry_days))) : String(defaults.default_expiry_days ?? "")),
      qty_on_hand: String(Math.max(0, Math.trunc(r.qty || 0))),
      active: "Y",
      date_added: formatDateUs(String(r.created_at || "").slice(0, 10)),
      location: locEntry ? cleanText(locEntry.copos_location || locEntry.location || "") : "",
    });
    keywords.forEach((kw, i) => { row[`keyword${i + 1}`] = kw; });
    itemRows.push(row);
    if (unitSrp !== null || unitCost !== null) {
      pricingRows.push({
        code: upc, description: desc,
        unit_cost: unitCost !== null ? unitCost.toFixed(2) : "",
        unit_srp: unitSrp !== null ? unitSrp.toFixed(2) : "",
        qty_case: "", case_cost: "", case_retail: "",
      });
    }
  }
  for (const d of duplicates) {
    warnings.push({ level: "info", code: displayUpc(d.upc), message: `duplicate GTIN in ${d.source_db} merged into ${d.chosen.source_db} row` });
  }
  const prefix = String(options.prefix || "001").replace(/[^A-Za-z0-9]/g, "") || "001";
  const files = {
    categories: { name: "ITMCAT.TXT", text: writeTableText(CATEGORY_COLUMNS, catRows, { preamble: CATEGORY_PREAMBLE }) },
    items: { name: `ITEMS${prefix}.TXT`, text: writeTableText(ITEM_COLUMNS, itemRows, { preamble: ITEM_PREAMBLE }) },
  };
  if (options.write_pricing !== false && pricingRows.length) {
    files.pricing = { name: `IPTMP${prefix}.TXT`, text: writeTableText(PRICING_COLUMNS, pricingRows, { preamble: PRICING_PREAMBLE }) };
  }
  const summary = {
    databases: catalog.databases,
    local_rows: products.length, items: itemRows.length, categories: catRows.length,
    pricing_rows: pricingRows.length, duplicates_merged: duplicates.length,
    warnings: warnings.filter((w) => w.level === "warn").length,
    notes: warnings.filter((w) => w.level !== "warn").length,
    duplicates: duplicates.map((d) => ({ upc: d.upc, source_db: d.source_db, kept_db: d.chosen.source_db, title: d.title || "" })),
  };
  const manifest = {
    generated_at: new Date().toISOString(),
    source: "store.example.invalid /co-pos/bridge (cloud inventory catalog)",
    files: Object.fromEntries(Object.entries(files).map(([k, v]) => [k, v.name])),
    summary,
    warnings: warnings.filter((w) => w.level === "warn"),
    notes: warnings.filter((w) => w.level !== "warn"),
  };
  files.manifest = { name: "manifest.json", text: JSON.stringify(manifest, null, 2) + "\n" };
  return {
    files, manifest, summary, warnings, itemRows, categoryRows: catRows,
    pricingRows, mapping: { ...mappingInput, ...defaults, categories: categoryMap },
  };
}
