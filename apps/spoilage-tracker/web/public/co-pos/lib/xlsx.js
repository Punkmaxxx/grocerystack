// CoPOS 4.1 Item Database .xlsx reader (browser + Node, stdlib only).
import { readZipEntries } from "./zip.js";
import {
  ITEM_KEYS, ITEM_LABELS, cleanText, parseNumber, excelDateToIso, parseDateIso,
} from "./format.js";

const NS_FIELDS = new Set([
  "sale_starts", "sale_ends", "member_sale_starts", "member_sale_ends", "date_added", "date_last_sold",
]);
const NUM_FIELDS = new Set([
  "unit_cost", "margin", "unit_srp", "case_cost", "case_retail", "qty_case",
  "single_item_price", "member_price", "bottle_deposit", "tare_weight", "expiry_days",
  "qty_received", "sale_price", "sale_cost", "member_sale_price", "qty_on_hand",
  "reorder_level", "ideal_level", "sales_6mo",
]);
const APOSTROPHE_FIELDS = new Set(["code", "vendor_sku", "alt_code", "location"]);

function norm(s) {
  return String(s ?? "").toLowerCase().replace(/[^a-z0-9]+/g, "");
}

const HEADER_MAP = (() => {
  const map = new Map();
  const add = (label, key) => { const n = norm(label); if (n) map.set(n, key); };
  for (let i = 0; i < ITEM_KEYS.length; i += 1) add(ITEM_LABELS[i], ITEM_KEYS[i]);
  const aliases = {
    "UPC/PLU": "code", "Item Code": "code", UPC: "code",
    "Description": "description",
    "Department #": "department", Department: "department",
    "Item Category Code": "category_code",
    "Brand Code": "brand_code",
    "Vendor Code": "vendor_code",
    "Vendor# (SKU)": "vendor_sku", "Vendor Code # (SKU)": "vendor_sku", "Vendor SKU": "vendor_sku",
    "Unit Cost": "unit_cost", Margin: "margin", "Unit SRP": "unit_srp",
    "Case Cost": "case_cost", "Case SRP": "case_retail", "Case Retail": "case_retail",
    "Qty/Case": "qty_case", "Break Pack": "break_pack",
    "Single Item Price": "single_item_price", "Member Only Price": "member_price",
    "Pack Size": "pack_size", "Item Units": "item_units",
    "Food Flag (Y/N)": "food_item", "Food Item (Y/N)": "food_item",
    "Random Wt Flag (Y/N)": "random_weight", "Random Wt Pricing (Y/N)": "random_weight",
    "EBT Eligible (Y/N)": "ebt_eligible",
    "Discountable Flag (Y/N)": "discountable", "Discountable (Y/N)": "discountable",
    "Taxable (Y/N)": "taxable",
    "Shelf Tags (Y/N)": "shelf_tags",
    "Receipt Desc": "receipt_desc", "Desc for Receipt": "receipt_desc",
    Location: "location",
    "Hotlisted (Y/N)": "hotlist", "Hotlist Inclusion (Y/N)": "hotlist",
    "Attached Bottle Deposit": "bottle_deposit", "Bottle Deposit Amount": "bottle_deposit",
    "Def Tare Wt": "tare_weight", "Default Tare Wt": "tare_weight",
    "Def #Expiration Days": "expiry_days", "Default # Expiration Days": "expiry_days",
    "Shelf Tag Status": "shelf_tag_status",
    "Local (Y/N)": "green_local", "Regional (Y/N)": "green_regional",
    "Organic (Y/N)": "green_organic", "Free Range (Y/N)": "green_free_range",
    "Fair Trade (Y/N)": "green_fair_trade", "P6 Cooperative Principles (Y/N)": "green_p6",
    Independent: "green_independent", "Non-GMO": "green_non_gmo",
    Basics: "basics", "Custom Green Field": "custom",
    "Qty Received": "qty_received", "Sale Unit Price": "sale_price", "Sale Unit Cost": "sale_cost",
    "Date Sale Starts": "sale_starts", "Starts On": "sale_starts",
    "Date Sale Ends": "sale_ends", "Ends On": "sale_ends",
    "Use Sale Price w/ Member Discounts (Y/N)": "sale_with_member_disc",
    "Restricted to Members Only (Y/N)": "sale_members_only",
    "Flyer Type": "flyer_type",
    "Member Only Sale Unit Price": "member_sale_price",
    "Date Member Only Sale Starts": "member_sale_starts",
    "Date Member Only Sale Ends": "member_sale_ends",
    "Use M/O Sale Price w/ Member Discounts (Y/N)": "member_sale_with_disc",
    "Inventory, QOH": "qty_on_hand", "Inventory QOH": "qty_on_hand",
    "Inventory, Reorder Level": "reorder_level", "Inventory Re-Order Level": "reorder_level",
    "Inventory, Ideal Level": "ideal_level", "Out of Stock": "out_of_stock",
    "Minimum Age (Y/N)": "age_minimum", "Active (Y/N)": "active",
    "Date Added": "date_added", "Date Last Sold": "date_last_sold",
    "Net Sales Last 6 Completed Mos": "sales_6mo", "$Sales for Last 6 Months": "sales_6mo",
    "Alternate Item Code": "alt_code", "Signage Text": "signage_text",
    "Old Item Code": "old_code", "Item Int#": "item_int",
    "Allergen String": "allergen_string",
    "WIC Status": "wic_status", "Country of Origin": "country_of_origin", Inactive: "inactive",
  };
  for (const [label, key] of Object.entries(aliases)) add(label, key);
  for (let i = 1; i <= 7; i += 1) { add(`Keyword #${i}`, `keyword${i}`); add(`Keyword ${i}`, `keyword${i}`); }
  return map;
})();

function decodeXml(s) {
  return String(s ?? "")
    .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, "$1")
    .replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCodePoint(parseInt(h, 16)))
    .replace(/&#(\d+);/g, (_, d) => String.fromCodePoint(Number(d)))
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'").replace(/&amp;/g, "&");
}

function cellText(xml) {
  return (xml.match(/<t\b[^>]*>([\s\S]*?)<\/t>/g) || [])
    .map((part) => decodeXml(part.replace(/^<t\b[^>]*>|<\/t>$/g, ""))).join("");
}

function colIndex(ref) {
  const m = /^([A-Z]+)/.exec(ref || "A1");
  let n = 0;
  for (const ch of m ? m[1] : "A") n = n * 26 + (ch.charCodeAt(0) - 64);
  return n - 1;
}

function parseSheetRows(xml) {
  const rows = [];
  const rowRe = /<row\b[^>]*>([\s\S]*?)<\/row>/g;
  let rm;
  while ((rm = rowRe.exec(xml))) {
    const cells = [];
    const cellRe = /<c\b([^>]*?)(?:\/>|>([\s\S]*?)<\/c>)/g;
    let cm;
    while ((cm = cellRe.exec(rm[1]))) {
      const attrs = cm[1] || "";
      const inner = cm[2] || "";
      const refM = /\br="([^"]+)"/.exec(attrs);
      const typeM = /\bt="([^"]+)"/.exec(attrs);
      const type = typeM ? typeM[1] : "";
      let val = "";
      if (type === "inlineStr") val = cellText(inner);
      else if (type === "b") {
        const vm = /<v\b[^>]*>([\s\S]*?)<\/v>/.exec(inner);
        val = vm && vm[1] === "1" ? "1" : "0";
      } else {
        const vm = /<v\b[^>]*>([\s\S]*?)<\/v>/.exec(inner);
        val = vm ? decodeXml(vm[1]) : "";
      }
      const idx = refM ? colIndex(refM[1]) : cells.length;
      cells[idx] = { val, type };
    }
    rows.push(cells);
  }
  return rows;
}

function cleanCell(value) {
  let s = String(value ?? "").replace(/\r/g, " ").replace(/\n/g, " ").replace(/\t/g, " ");
  s = s.replace(/_x[0-9A-Fa-f]{4}_/g, " ").replace(/\s{2,}/g, " ");
  return s.trim();
}

/** Parse a CoPOS 4.1 Item Database .xlsx workbook. Returns {meta, rows}. */
export async function parseCoposItemXlsx(input) {
  const entries = await readZipEntries(input, (name) =>
    name === "xl/sharedStrings.xml" || /^xl\/worksheets\/sheet\d+\.xml$/.test(name));
  const shared = [];
  const sst = entries.get("xl/sharedStrings.xml");
  if (sst) {
    const sstXml = new TextDecoder("utf-8").decode(sst);
    const siRe = /<si\b[^>]*>([\s\S]*?)<\/si>/g;
    let m;
    while ((m = siRe.exec(sstXml))) shared.push(cellText(m[1]));
  }
  let sheetPaths = [...entries.keys()].filter((p) => /^xl\/worksheets\/sheet\d+\.xml$/.test(p)).sort();
  if (!sheetPaths.length) throw new Error("No worksheets found in .xlsx workbook.");
  for (const sheetPath of sheetPaths) {
    const xml = new TextDecoder("utf-8").decode(entries.get(sheetPath));
    const rawRows = parseSheetRows(xml);
    const decoded = rawRows.map((cells) => cells.map((c) => {
      if (!c) return "";
      if (c.type === "s") {
        const idx = Number(c.val);
        return Number.isInteger(idx) && shared[idx] !== undefined ? shared[idx] : "";
      }
      return c.val;
    }));
    let headerIdx = -1;
    let header = [];
    const preamble = [];
    for (let i = 0; i < decoded.length; i += 1) {
      const normCells = decoded[i].map((cell) => norm(cleanCell(cell)));
      const mappedKeys = normCells.map((n) => HEADER_MAP.get(n) || null);
      if (mappedKeys.includes("code") && mappedKeys.includes("description")) {
        headerIdx = i; header = decoded[i].map(cleanCell); break;
      }
      const nonEmpty = decoded[i].map(cleanCell).filter(Boolean);
      if (nonEmpty.length) preamble.push(nonEmpty.join(" "));
    }
    if (headerIdx < 0) continue;
    const headerKeys = header.map((h) => HEADER_MAP.get(norm(h)) || null);
    if (!headerKeys.includes("code") || !headerKeys.includes("description")) continue;
    const extraHeaders = header.filter((_, idx) => ["wic_status", "country_of_origin", "inactive"].includes(headerKeys[idx]));
    const ignoredHeaders = header.filter((h, idx) => headerKeys[idx] === null && h);
    const rows = [];
    for (let r = headerIdx + 1; r < decoded.length; r += 1) {
      const cells = decoded[r];
      if (!cells.some((c) => cleanCell(c))) continue;
      const raw = {};
      for (let c = 0; c < headerKeys.length; c += 1) {
        const key = headerKeys[c];
        if (!key) continue;
        raw[key] = cleanCell(cells[c] ?? "");
      }
      const rec = {};
      for (const key of ITEM_KEYS) {
        if (!(key in raw)) continue;
        let val = raw[key];
        if (key === "code") {
          val = val.startsWith("'") ? val.slice(1) : val;
          rec[key] = val;
          continue;
        }
        if (APOSTROPHE_FIELDS.has(key) && val.startsWith("'")) val = val.slice(1);
        if (key === "item_int") {
          const n = parseNumber(val);
          rec[key] = n !== null ? Math.trunc(n) : null;
        } else if (NS_FIELDS.has(key)) {
          rec[key] = excelDateToIso(val);
        } else if (NUM_FIELDS.has(key)) {
          rec[key] = parseNumber(val);
        } else if (key === "active") {
          if (val) rec.active = val;
          else {
            const inactive = raw.inactive || "";
            rec.active = inactive ? (inactive.toUpperCase().startsWith("Y") ? "N" : "Y") : "";
          }
        } else rec[key] = val;
      }
      if (!rec.code) continue;
      rows.push(rec);
    }
    return {
      meta: { sheet: sheetPath, preamble, headers: header, extra_headers: extraHeaders, ignored_headers: ignoredHeaders, rows_seen: rows.length },
      rows,
    };
  }
  throw new Error("Not a CoPOS Item Database export (no 'UPC/PLU' + 'Description' header row found).");
}
