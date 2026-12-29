import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import * as fmt from "../public/co-pos/lib/format.js";
import * as plan from "../public/co-pos/lib/plan.js";
import { parseCoposItemXlsx } from "../public/co-pos/lib/xlsx.js";
import { makeZip, readZipEntries } from "../public/co-pos/lib/zip.js";

const FIXTURE_DIR = path.join(path.dirname(fileURLToPath(import.meta.url)), "fixtures");

function makeCatalog() {
  return {
    databases: [
      { slug: "a", label: "A", sort_order: 0, count: 3, units: 16 },
      { slug: "b", label: "B", sort_order: 1, count: 2, units: 4 },
    ],
    categories: ["BREAKFAST CEREAL", "CHEESE", "SNACKS"],
    products: [
      {
        db_slug: "a", source_db: "A", upc: "012000161001", title: "Cheerios Original",
        brand: "General Mills", category: "BREAKFAST CEREAL", size: "12 OZ",
        srp: 5.99, cost: 3.25, shelf_stock: 6, back_stock: 4, quantity_on_hand: 10,
        created_at: "2026-12-18T00:00:00Z", rev: 1,
      },
      {
        db_slug: "b", source_db: "B", upc: "012000161001", title: "Cheerios Duplicate",
        brand: "General Mills", category: "BREAKFAST CEREAL", size: "12 OZ",
        srp: 5.99, cost: 3.25, shelf_stock: 0, back_stock: 0, quantity_on_hand: 0,
        created_at: "2026-12-18T00:00:00Z", rev: 1,
      },
      {
        db_slug: "a", source_db: "A", upc: "013562143771", title: "Organic Cheddar Bunnies",
        brand: "Annie's", category: "CHEESE", size: "6 OZ",
        srp: 4.49, cost: 2.4, shelf_stock: 2, back_stock: 0, quantity_on_hand: 2,
        created_at: "2026-12-18T00:00:00Z", rev: 1,
      },
      {
        db_slug: "a", source_db: "A", upc: "036000291452", title: "New Snack Bar",
        brand: "Snack Co", category: "SNACKS", size: "1 CT",
        srp: 1.99, cost: 0.9, shelf_stock: 4, back_stock: 0, quantity_on_hand: 4,
        created_at: "2026-12-18T00:00:00Z", rev: 1,
      },
      {
        db_slug: "b", source_db: "B", upc: "036000291452", title: "New Snack Bar B",
        brand: "Snack Co", category: "SNACKS", size: "1 CT",
        srp: 1.99, cost: 0.9, shelf_stock: 0, back_stock: 0, quantity_on_hand: 0,
        created_at: "2026-12-18T00:00:00Z", rev: 1,
      },
    ],
  };
}

test("buildCoposExport writes reciprocal ITMCAT/ITEMS/IPTMP/manifest and merges duplicate GTINs", () => {
  const built = fmt.buildCoposExport(makeCatalog(), { categories: {} }, {
    databases: ["a", "b"], prefix: "001", write_pricing: true,
  });
  assert.equal(built.summary.local_rows, 5);
  assert.equal(built.summary.items, 3);
  assert.equal(built.summary.categories, 3);
  assert.equal(built.summary.pricing_rows, 3);
  assert.equal(built.summary.duplicates_merged, 2);
  assert.equal(built.files.items.name, "ITEMS001.TXT");
  assert.equal(built.files.categories.name, "ITMCAT.TXT");
  assert.equal(built.files.pricing.name, "IPTMP001.TXT");
  assert.ok(built.files.manifest.name.endsWith(".json"));
  const manifest = JSON.parse(built.files.manifest.text);
  assert.equal(manifest.summary.items, 3);

  const catRows = fmt.parseTableText(built.files.categories.text, fmt.CATEGORY_COLUMNS);
  assert.equal(catRows.length, 3);
  for (const row of catRows) {
    assert.ok(row.code.length > 0 && row.code.length <= 8, `category code ${row.code} must fit 8 chars`);
    assert.ok(row.description.length <= 30, "category description must fit 30 chars");
  }
  const items = plan.parseCoposItemsText(built.files.items.text);
  assert.equal(items.length, 3);
  const cheerios = items.find((i) => i.item_code === "012000161001");
  assert.ok(cheerios);
  assert.equal(cheerios.description, "Cheerios Original");
  assert.equal(cheerios.unit_srp, 5.99);
  assert.equal(cheerios.qty_on_hand, 10, "duplicate merge keeps the stocked A row");
  assert.equal(cheerios.active, "Y");
  const pricing = fmt.parsePricingText(built.files.pricing.text);
  assert.equal(pricing.length, 3);
  assert.equal(pricing.find((p) => p.code === "012000161001").unit_srp, 5.99);

  const onlyA = fmt.buildCoposExport(makeCatalog(), { categories: {} }, { databases: ["a"], prefix: "A1", write_pricing: false });
  assert.equal(onlyA.summary.local_rows, 3);
  assert.equal(onlyA.summary.items, 3);
  assert.equal(onlyA.summary.duplicates_merged, 0);
  assert.equal(onlyA.files.pricing, undefined, "pricing file omitted when write_pricing is false");
  assert.equal(onlyA.files.items.name, "ITEMSA1.TXT");
});

test("autoCategoryMap keeps codes unique and within CoPOS length limits", () => {
  const map = fmt.autoCategoryMap([
    "BREAKFAST CEREAL", "Frozen Foods", "Frozen Foods!",
    "Very Long Category Name That Exceeds Thirty Characters Easily",
  ]);
  const codes = Object.values(map).map((m) => m.code);
  assert.equal(new Set(codes).size, codes.length, "codes must be unique");
  for (const entry of Object.values(map)) {
    assert.ok(entry.code.length > 0 && entry.code.length <= 8);
    assert.equal(entry.code, entry.code.toUpperCase());
    assert.ok(entry.description.length <= 30);
  }
});

test("resolveFieldSelection accepts CoPOS headings and rejects unknown fields", () => {
  assert.deepEqual(plan.resolveFieldSelection("Unit SRP"), ["price"]);
  assert.deepEqual(plan.resolveFieldSelection(["title", "Inventory QOH"]).sort(), ["qty_on_hand", "title"]);
  assert.equal(plan.resolveFieldSelection(null), null);
  assert.equal(plan.resolveFieldSelection("all fields"), null);
  assert.throws(() => plan.resolveFieldSelection([]), /No import fields selected/);
  assert.throws(() => plan.resolveFieldSelection("mystery column"), /Unknown import field/);
  assert.match(plan.fieldSelectionLabel(["price"]), /Price/);
});

test("zero-padded PLU UPC cross-check candidates + bulk plan fallback with incomplete-row safety", () => {
  const candidates = fmt.pluCrossCheckCandidates("000000050128");
  assert.equal(candidates[0], "50128");
  assert.ok(candidates.includes("050128"));
  assert.ok(candidates.includes(".50128"));
  assert.ok(candidates.includes("128"));
  assert.ok(candidates.includes(".128"));
  assert.deepEqual(fmt.pluCrossCheckCandidates("012000161001"), []);
  assert.deepEqual(fmt.pluCrossCheckCanonicalKeys("000000050128"), ["PLU:50128", "PLU:128"]);
  assert.equal(fmt.isZeroPaddedPlu("000000050128"), true);
  assert.equal(fmt.isZeroPaddedPlu("0000050128"), true);
  assert.equal(fmt.isZeroPaddedPlu("000050128"), false);

  const catalog = {
    databases: [{ slug: "a", label: "A", sort_order: 0, count: 3, units: 3 }],
    categories: [],
    products: [
      { db_slug: "a", source_db: "A", upc: "000000050128", title: "", lookup_status: "not_found", quantity_on_hand: 1 },
      { db_slug: "a", source_db: "A", upc: "000000050111", title: "", lookup_status: "not_found", quantity_on_hand: 1 },
      { db_slug: "a", source_db: "A", upc: "000000040426", title: "Fresh Red Plum", lookup_status: "found", quantity_on_hand: 1 },
    ],
  };
  const items = plan.parseCoposItemsFromRows([
    { code: "50128", description: "POTATO SALAD", unit_srp: "5.49" },
    { code: "111", description: "TURKEY & BRIE SANDWICH", unit_srp: "6.99" },
    { code: "426", description: "MIND,BODY,AND SOUL", unit_srp: "6.99" },
  ]);
  const res = plan.buildImportPlan(items, catalog, { fields: null, target_label: "A" });
  const potato = res.entries.find((e) => e.item_code === "50128");
  assert.equal(potato.status, "matched");
  assert.equal(potato.match_method, "plu_suffix");
  assert.equal(potato.local.upc, "000000050128");
  assert.equal(potato.fill.title, "POTATO SALAD");
  const turkey = res.entries.find((e) => e.item_code === "111");
  assert.equal(turkey.status, "matched");
  assert.equal(turkey.match_method, "plu_suffix");
  assert.equal(turkey.local.upc, "000000050111");
  const found = res.entries.find((e) => e.item_code === "426");
  assert.equal(found.status, "new", "already-identified row is not matched by a short suffix");
});

test("buildImportPlan reports matches, conflicts, duplicates and new item fills by selected fields", () => {
  const coposItems = plan.parseCoposItemsFromRows([
    { code: "012000161001", description: "Cheerios", unit_srp: "6.49", qty_on_hand: "9" },
    { code: "031200001234", description: "New Snack Bar", unit_srp: "2.19", qty_on_hand: "4", category_code: "SNACKS" },
    { code: "031200001234", description: "New Snack Bar older copy", qty_on_hand: "1" },
  ]);
  assert.equal(coposItems.length, 3);
  const priceOnly = plan.buildImportPlan(coposItems, makeCatalog(), {
    fields: ["price"], target_label: "A",
    mapping: { categories: { SNACKS: { code: "SNACKS", description: "Snacks" } } },
  });
  assert.equal(priceOnly.selected_fields.length, 1);
  assert.equal(priceOnly.selected_fields[0], "price");
  assert.equal(priceOnly.counts.matched, 1);
  assert.equal(priceOnly.counts.new, 1);
  assert.equal(priceOnly.counts.duplicate_copos, 1);
  const matched = priceOnly.entries.find((e) => e.status === "matched");
  assert.equal(matched.local.db, "A");
  assert.equal(matched.conflicts.length, 1);
  assert.deepEqual(matched.conflicts[0], { field: "price", ours: 5.99, copos: 6.49 });
  const fresh = priceOnly.entries.find((e) => e.status === "new");
  assert.equal(fresh.fill.upc, "031200001234");
  assert.equal(fresh.fill.srp, 2.19);
  assert.equal(fresh.fill.quantity_on_hand, undefined, "qty not filled when only price is selected");
  assert.ok(fresh.duplicates_copos.length >= 1);

  const allFields = plan.buildImportPlan(coposItems, makeCatalog(), { fields: null, target_label: "A" });
  const freshAll = allFields.entries.find((e) => e.status === "new");
  assert.equal(freshAll.fill.title, "New Snack Bar");
  assert.equal(freshAll.fill.quantity_on_hand, 4);
});

test("compareCounts matches canonical UPCs, computes deltas and lists unmatched", () => {
  const result = plan.compareCounts([
    { code: "012000161001", quantity: 9 },
    { code: "999999999999", quantity: 2 },
  ], makeCatalog());
  assert.equal(result.counts.total, 2);
  assert.equal(result.counts.matched, 1);
  assert.equal(result.counts.not_found, 1);
  const hit = result.entries.find((e) => e.matched);
  assert.equal(hit.upc, "012000161001");
  assert.equal(hit.db_slug, "a");
  assert.equal(hit.current_qty, 10);
  assert.equal(hit.counted_qty, 9);
  assert.equal(hit.delta, -1);
  const miss = result.entries.find((e) => !e.matched);
  assert.equal(miss.code, "999999999999");
  assert.equal(miss.counted_qty, 2);
});

test("zero-padded PLU reference prefixes match CoPOS imports and counts", () => {
  const cands = fmt.pluCrossCheckCandidates("000000800235");
  assert.equal(cands[0], "80023");
  assert.ok(cands.includes(".80023"));
  assert.ok(fmt.pluCrossCheckCanonicalKeys("000000800235").includes("PLU:80023"));
  assert.equal(fmt.pluCrossCheckCandidates("000000506670")[0], "50667");
  assert.ok(fmt.pluCrossCheckCanonicalKeys("000000506670").includes("PLU:50667"));
  assert.equal(fmt.pluCrossCheckCandidates("012000161001").length, 0);
  const catalog = makeCatalog();
  catalog.products.push(
    { db_slug: "a", source_db: "A", upc: "000000800235", title: "", description: "",
      lookup_status: "not_found", quantity_on_hand: 7, shelf_stock: 7, back_stock: 0, rev: 1 },
    { db_slug: "a", source_db: "A", upc: "000000506670", title: "", description: "",
      lookup_status: "not_found", quantity_on_hand: 8, shelf_stock: 6, back_stock: 2, rev: 1 },
  );
  const items = plan.parseCoposItemsFromRows([
    { code: "80023", description: "GEORGES MILL MILLSTONE WASH RIND", unit_srp: "7.99", qty_on_hand: "2" },
    { code: "50667", description: "APRICOT RESERVES", unit_srp: "8.49", qty_on_hand: "1" },
  ]);
  const res = plan.buildImportPlan(items, catalog, { fields: null, target_label: "A" });
  const rind = res.entries.find((e) => e.item_code === "80023");
  assert.equal(rind.status, "matched");
  assert.equal(rind.match_method, "plu_suffix");
  assert.equal(rind.local.upc, "000000800235");
  const reserves = res.entries.find((e) => e.item_code === "50667");
  assert.equal(reserves.status, "matched");
  assert.equal(reserves.match_method, "plu_suffix");
  assert.equal(reserves.local.upc, "000000506670");
  const counts = plan.compareCounts([{ code: "80023", quantity: 4 }], catalog);
  assert.equal(counts.counts.matched, 1);
  const countHit = counts.entries[0];
  assert.equal(countHit.matched, true);
  assert.equal(countHit.upc, "000000800235");
  assert.equal(countHit.match_method, "plu_suffix");
  assert.equal(countHit.delta, -3);
});

test("parseCountsText and parsePricingText tolerate CoPOS headers and preambles", () => {
  const counts = fmt.parseCountsText(
    "CoPOS Counts File\nItem Code\tQuantity\tDescription\n" +
    "'012000161001\t8\tCereal\n999999999999\t2\tUnknown\n"
  );
  assert.equal(counts.length, 2);
  assert.equal(counts[0].code, "012000161001");
  assert.equal(counts[0].quantity, 8);
  const pricing = fmt.parsePricingText(
    "CoPOS Price Change File (tab-delimited)\nLoad with CoPOS option 8.9.9\n" +
    "UPC/PLU\tDescription\tUnit Cost\tUnit SRP\tQty/Case\tCase Cost\tCase Retail\n" +
    "012000161001\tCheerios Original\t3.40\t6.49\t12\t30.60\t58.41\n"
  );
  assert.equal(pricing.length, 1);
  assert.equal(pricing[0].code, "012000161001");
  assert.equal(Number(pricing[0].unit_cost), 3.4);
  assert.equal(Number(pricing[0].unit_srp), 6.49);
});

test("parseCoposItemXlsx reads a CoPOS 4.1 Item Database export with dates, dirty flags and apostrophes", async () => {
  const buf = fs.readFileSync(path.join(FIXTURE_DIR, "copos-itemdb.xlsx"));
  const { meta, rows } = await parseCoposItemXlsx(new Uint8Array(buf));
  assert.equal(meta.sheet, "xl/worksheets/sheet1.xml");
  assert.equal(meta.preamble.length, 2);
  assert.deepEqual(meta.extra_headers, ["WIC Status", "Country of Origin", "Inactive"]);
  assert.deepEqual(meta.ignored_headers, ["Mystery Column"]);
  assert.equal(rows.length, 3);

  const one = rows[0];
  assert.equal(one.code, "012000161001", "leading apostrophe stripped from code");
  assert.equal(one.description, "Test XLSX Item One");
  assert.equal(one.category_code, "BEV");
  assert.equal(one.taxable, "Y2", "dirty tax class preserved");
  assert.equal(one.unit_srp, 7.99);
  assert.equal(one.unit_cost, 4.5);
  assert.equal(one.qty_on_hand, null, "blank QOH preserved");
  assert.equal(one.vendor_sku, "00310082");
  assert.equal(one.location, "13051");
  assert.equal(one.date_added, "2023-08-31", "Excel serial date converted");
  assert.equal(one.date_last_sold, "2026-09-09");
  assert.equal(one.sale_starts, "2026-11-14");
  assert.equal(one.sale_ends, "2026-12-29");
  assert.equal(one.item_int, 9539);

  const two = rows[1];
  assert.equal(two.code, "379");
  assert.equal(two.active, "N", "Inactive helper column maps to Active N");
  assert.equal(two.random_weight, "Y");
  assert.equal(two.qty_on_hand, -2);

  const three = rows[2];
  assert.equal(three.code, "ABC123");
  assert.equal(three.description, "'NDUJA", "leading apostrophe kept in description");
  assert.equal(three.taxable, "Y3");
  assert.equal(three.random_weight, "UNFI", "dirty random-weight flag preserved");
  assert.equal(three.item_int, 500);
});

test("makeZip writes store-only ZIPs readable by readZipEntries", async () => {
  const zip = makeZip([{ name: "a.txt", data: "hello CoPOS" }, { name: "dir/b.txt", data: "second" }]);
  const entries = await readZipEntries(zip);
  const dec = new TextDecoder();
  assert.equal(dec.decode(entries.get("a.txt")), "hello CoPOS");
  assert.equal(dec.decode(entries.get("dir/b.txt")), "second");
});

test("effectiveCategoryMapping reuses deterministic auto codes for imports and honors overrides", () => {
  const catalog = makeCatalog();
  const effective = fmt.effectiveCategoryMapping(catalog, { categories: { SNACKS: { code: "SNACKS" } } });
  assert.equal(effective.categories["BREAKFAST CEREAL"].code, "BREAKFAS");
  assert.equal(effective.categories["SNACKS"].code, "SNACKS");
  const planResult = plan.buildImportPlan([
    { item_code: "012000161001", description: "Cheerios Original", category_code: "BREAKFAS", unit_srp: 6.49 },
  ], { ...catalog, products: [{ ...catalog.products[0], category: "" }] }, {
    fields: ["category", "price"], mapping: effective, overwrite: false,
  });
  const entry = planResult.entries[0];
  assert.equal(entry.status, "matched");
  assert.equal(entry.fill.category, "BREAKFAST CEREAL");
});

test("parseDateIso rejects impossible calendar dates and compact dates", () => {
  assert.equal(fmt.parseDateIso("2026-02-31"), "");
  assert.equal(fmt.parseDateIso("2026-04-31"), "");
  assert.equal(fmt.parseDateIso("20260230"), "");
  assert.equal(fmt.parseDateIso("2/29/2025"), "");
  assert.equal(fmt.parseDateIso("2026-12-19"), "2026-12-19");
  assert.equal(fmt.parseDateIso("2/28/2026"), "2026-02-28");
});

test("CoPOS item headers map signage text compactly", () => {
  const parsed = fmt.parseTableText(
    "CoPOS Item Template\nUPC/PLU\tDescription\tSignage Text\n012000161001\tCheerios\tSALE\n",
    fmt.ITEM_COLUMNS
  );
  assert.equal(parsed.length, 1);
  assert.equal(parsed[0].signage_text, "SALE");
});

test("buildCoposExport keeps truncated category codes unique and emits Uncategorized row", () => {
  const catalog = makeCatalog();
  catalog.products[0].category = "";
  catalog.products[1].category = "Cat One";
  catalog.products[2].category = "Cat Two";
  catalog.products[3].category = "Cat Two";
  catalog.products[4].category = "Cat Two";
  const built = fmt.buildCoposExport(catalog, {
    categories: {
      "Cat One": { code: "ABCDEFGH1", description: "Category One" },
      "Cat Two": { code: "ABCDEFGH2", description: "Category Two" },
    },
  }, { databases: ["a", "b"], write_pricing: false });
  const catRows = fmt.parseTableText(built.files.categories.text, fmt.CATEGORY_COLUMNS);
  const codes = catRows.map((r) => r.code);
  assert.equal(new Set(codes).size, codes.length, "category codes must remain unique after truncation");
  for (const code of codes) assert.ok(code.length > 0 && code.length <= 8);
  const uncat = catRows.find((r) => r.description === "Uncategorized");
  assert.ok(uncat, "an UNCAT row is emitted for uncategorized items");
  const items = plan.parseCoposItemsText(built.files.items.text);
  for (const item of items) assert.ok(codes.includes(item.category_code), `item ${item.item_code} references existing category ${item.category_code}`);
  assert.equal(items.find((i) => i.item_code === "012000161001").category_code, uncat.code);
});

test("readZipEntries supports needed-entry filtering without inflating others", async () => {
  const zip = makeZip([{ name: "xl/sharedStrings.xml", data: "<sst/>" }, { name: "junk.bin", data: "x".repeat(5000) }]);
  const only = await readZipEntries(zip, (name) => name === "xl/sharedStrings.xml");
  assert.deepEqual([...only.keys()], ["xl/sharedStrings.xml"]);
  assert.equal(new TextDecoder().decode(only.get("xl/sharedStrings.xml")), "<sst/>");
  assert.equal(only.has("junk.bin"), false);
});

test("vendor and cost fields resolve by key and CoPOS heading", () => {
  assert.deepEqual(plan.resolveFieldSelection("Vendor Code"), ["vendor"]);
  assert.deepEqual(plan.resolveFieldSelection(["Vendor"]), ["vendor"]);
  assert.deepEqual(plan.resolveFieldSelection("Unit Cost"), ["cost"]);
  assert.deepEqual(plan.resolveFieldSelection("cost,vendor"), ["cost", "vendor"]);
  assert.equal(plan.fieldSelectionLabel(["vendor"]), "Vendor (Vendor Code)");
  assert.equal(plan.fieldSelectionLabel(["cost"]), "Cost (Unit Cost)");
});

test("vendor-only and cost-only plans isolate matching conflicts and new-item fills", () => {
  const catalog = makeCatalog();
  catalog.products[0].vendor = "UNFI";
  catalog.products[0].cost = 3.25;
  const coposItems = plan.parseCoposItemsFromRows([
    { code: "012000161001", description: "Cheerios", vendor_code: "ACME", unit_cost: "4.10", unit_srp: "6.49" },
    { code: "031200001234", description: "New Snack", vendor_code: "ACME", unit_cost: "2.50", unit_srp: "2.19" },
  ]);
  const vendorOnly = plan.buildImportPlan(coposItems, catalog, { fields: ["Vendor Code"], target_label: "A" });
  assert.deepEqual(vendorOnly.selected_fields, ["vendor"]);
  const vMatched = vendorOnly.entries.find((e) => e.status === "matched");
  assert.deepEqual(vMatched.conflicts, [{ field: "vendor", ours: "UNFI", copos: "ACME" }]);
  assert.deepEqual(vMatched.fill, {});
  const vNew = vendorOnly.entries.find((e) => e.status === "new");
  assert.equal(vNew.fill.vendor, "ACME");
  assert.equal(vNew.fill.cost, undefined);
  assert.equal(vNew.fill.srp, undefined);

  const costOnly = plan.buildImportPlan(coposItems, catalog, { fields: ["Unit Cost"], target_label: "A" });
  assert.deepEqual(costOnly.selected_fields, ["cost"]);
  const cMatched = costOnly.entries.find((e) => e.status === "matched");
  assert.deepEqual(cMatched.conflicts, [{ field: "cost", ours: 3.25, copos: 4.1 }]);
  assert.deepEqual(cMatched.fill, {});
  const cNew = costOnly.entries.find((e) => e.status === "new");
  assert.equal(cNew.fill.cost, 2.5);
  assert.equal(cNew.fill.vendor, undefined);
  assert.equal(cNew.fill.srp, undefined);
});

test("buildImportPlan and compareCounts restrict matching to selected database slugs", () => {
  const catalog = makeCatalog();
  const coposItems = plan.parseCoposItemsFromRows([
    { code: "012000161001", description: "Cheerios", unit_srp: "6.49", qty_on_hand: "9" },
  ]);
  const aOnly = plan.buildImportPlan(coposItems, catalog, { fields: ["price"], db_slugs: ["a"], target_label: "A" });
  assert.equal(aOnly.local_rows, 3);
  const am = aOnly.entries.find((e) => e.status === "matched");
  assert.equal(am.local.db_slug, "a");
  assert.equal(am.local.db, "A");
  const bOnly = plan.buildImportPlan(coposItems, catalog, { fields: ["price"], db_slugs: ["b"], target_label: "A" });
  assert.equal(bOnly.local_rows, 2);
  const bm = bOnly.entries.find((e) => e.status === "matched");
  assert.equal(bm.local.db_slug, "b");
  assert.equal(bm.local.db, "B");
  const countsA = plan.compareCounts([{ code: "012000161001", quantity: 8 }], catalog, { db_slugs: ["a"] });
  const hitA = countsA.entries.find((e) => e.matched);
  assert.equal(hitA.db_slug, "a");
  assert.equal(hitA.current_qty, 10);
  const countsB = plan.compareCounts([{ code: "012000161001", quantity: 8 }], catalog, ["b"]);
  const hitB = countsB.entries.find((e) => e.matched);
  assert.equal(hitB.db_slug, "b");
  assert.equal(hitB.current_qty, 0);
});

test("sale, movement, and TLOG parsers produce bridge summaries", () => {
  const saleText = [
    fmt.SALE_FILE_COLUMNS.map(([, label]) => label).join("\t"),
    ["012000161001", "", "Cheerios", "12", "01/01/26", "01/31/26", "2.50", "EA", "3.99", ""].join("\t"),
  ].join("\n");
  const sales = fmt.parseSaleFileText(saleText);
  assert.equal(sales.length, 1);
  assert.equal(sales[0].code, "012000161001");
  assert.equal(sales[0].sale_price, 3.99);

  const moveText = [
    fmt.MOVEMENT_COLUMNS.map(([, label]) => label).join("\t"),
    ["012000161001", "Cheerios", "1", "BREAKFAST CEREAL", "General Mills", "UNFI", "3.25", "5.99", "3.25", "2.74", "45.7", "35.0", "01/01/26", "01/20/26", "40", "20", "8", "N"].join("\t"),
  ].join("\n");
  const moves = fmt.parseMovementText(moveText);
  assert.equal(moves.length, 1);
  assert.equal(moves[0].vendor, "UNFI");
  assert.equal(moves[0].sold_30d, 8);

  function rec(t, r, vals) {
    const layout = fmt.TLOG_LAYOUTS[`${t}${r}`];
    return layout.map((name) => vals[name] ?? "").join("\t");
  }
  const tlog = [
    rec("S", "H", { txn_type: "S", record_type: "H", sale_date: "01/20/26", sale_no: "100", gross_sale: "10.00", sales_tax_total: "0.80", net_sale: "10.00", items_in_sale: "2" }),
    rec("S", "L", { txn_type: "S", record_type: "L", sale_date: "01/20/26", sale_no: "100", item_code: "012000161001", qty_sold: "2", extension: "10.00" }),
    rec("R", "H", { txn_type: "R", record_type: "H", return_date: "01/20/26", return_no: "5", gross_return: "5.00", sales_tax_total: "0.40", net_return: "5.00", returned_items: "1" }),
    rec("R", "L", { txn_type: "R", record_type: "L", return_date: "01/20/26", return_no: "5", item_code: "012000161001", qty_returned: "1", extension: "5.00" }),
  ].join("\n");
  const txns = fmt.parseTlogText(tlog);
  assert.equal(txns.length, 2);
  assert.equal(txns[0].lines.length, 1);
  const sm = plan.tlogSummary(txns, makeCatalog());
  assert.equal(sm.transactions, 2);
  assert.equal(sm.sales_count, 1);
  assert.equal(sm.return_count, 1);
  assert.equal(sm.gross_sale, 5);
  assert.equal(sm.net_sale, 5);
  assert.equal(sm.lines, 2);
  assert.equal(sm.top_items[0].code, "012000161001");
  assert.equal(sm.top_items[0].quantity, 1);
});

test("buildImportPlan uses staged ITMCAT category reference descriptions", () => {
  const catalog = makeCatalog();
  const rows = plan.parseCoposItemsFromRows([
    { code: "011111111111", description: "New Snack", category_code: "X9", unit_srp: "2.99" },
  ]);
  const p = plan.buildImportPlan(rows, catalog, {
    fields: ["category"],
    categories_by_code: { X9: { code: "X9", description: "Snack Zone", food_item: "Y", random_weight: "N", margin: 35 } },
  });
  assert.equal(p.entries[0].fill.category, "Snack Zone");
});


test("item imports with target_only match/write only the single target database (not other selected DBs)", () => {
  const catalog = makeCatalog();
  const items = plan.parseCoposItemsFromRows([
    { code: "012000161001", description: "Cheerios", unit_srp: "6.49", qty_on_hand: "9" },
  ]);
  // Target B while both A and B are in db_slugs: only B may match.
  const bPlan = plan.buildImportPlan(items, catalog, {
    fields: ["price"], target_label: "B", target_slug: "b", target_only: true, db_slugs: ["a", "b"],
  });
  assert.equal(bPlan.local_rows, 2);
  const bm = bPlan.entries.find((e) => e.status === "matched");
  assert.equal(bm.local.db_slug, "b");
  // Target A only: B's identical UPC must not be updated/selected.
  const aPlan = plan.buildImportPlan(items, catalog, {
    fields: ["price"], target_label: "A", target_slug: "a", target_only: true, db_slugs: ["a", "b"],
  });
  const am = aPlan.entries.find((e) => e.status === "matched");
  assert.equal(am.local.db_slug, "a");
  assert.equal(aPlan.entries.filter((e) => e.local && e.local.db_slug !== "a").length, 0);
  // New target: no matches anywhere, all entries new.
  const nPlan = plan.buildImportPlan(items, catalog, {
    fields: ["price"], target_label: "Brand New", target_slug: "brand-new", target_only: true, db_slugs: null,
  });
  assert.equal(nPlan.local_rows, 0);
  assert.equal(nPlan.entries[0].status, "new");
});

test("write selected databases (multi_target) plans matched rows for every selected DB and new items for each", () => {
  const catalog = makeCatalog();
  // Both A and B contain the same UPC 012000161001; C is unrelated.
  const items = plan.parseCoposItemsFromRows([
    { code: "012000161001", description: "Cheerios", unit_srp: "6.49", qty_on_hand: "9" },
    { code: "099999999999", description: "Brand New", unit_srp: "2.99" },
  ]);
  const multi = plan.buildImportPlan(items, catalog, {
    fields: ["price"], target_label: "Write selected (2): A, B", multi_target: true,
    db_slugs: ["a", "b"], new_target_slugs: ["a", "b"],
  });
  const matched = multi.entries.filter((e) => e.status === "matched");
  assert.equal(matched.length, 2);
  assert.deepEqual(matched.map((e) => e.local.db_slug).sort(), ["a", "b"]);
  assert.equal(matched.every((e) => e.write_mode === "selected"), true);
  const newEntry = multi.entries.find((e) => e.status === "new" && e.fill?.upc === "099999999999");
  assert.deepEqual([...newEntry.target_slugs].sort(), ["a", "b"]);
  assert.deepEqual([...multi.new_target_slugs].sort(), ["a", "b"]);
});
