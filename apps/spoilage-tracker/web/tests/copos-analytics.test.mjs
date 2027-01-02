import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";

import {
  normalizeAnalyticsParams, analyticsParamsText, buildAnalytics,
  analyticsText, analyticsDailyCsv, analyticsTopCsv,
} from "../public/co-pos/lib/business_metrics.js";
import { canonicalKey } from "../public/co-pos/lib/sell_by.js";
import { handleAnalytics } from "../src/analytics.js";
import { permissionsFor } from "../src/util.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CODE = "999000111001";
const CODE2 = "999000222001";
const CODE3 = "999000333001";
const CODE4 = "999000444001";
const PLU1 = "000000050128";
// Separate padded UPC so the inactive CoPOS code 50129 stays unmatched for parity assertions.
const PLU2 = "000000050199";
const ORPHAN = "999000999001";
const ADMIN = { id: 1, username: "admin", display_name: "Admin", role: "admin", permissions: permissionsFor("admin") };
const READONLY = { id: 3, username: "ro", display_name: "RO", role: "readonly", permissions: permissionsFor("readonly") };
const TODAY = "2026-12-20";

function fixture() {
  const products = [
    { db_slug: "produce", source_slug: "produce", source_db: "Produce", upc: CODE, title: "Test Apples", vendor: "V1", category: "Produce", srp: 2, cost: 1, quantity_on_hand: 10, shelf_stock: 4, back_stock: 6 },
    // Duplicate UPC in Default: ranking must choose stocked, non-default Produce row.
    { db_slug: "default", source_slug: "default", source_db: "Default", upc: CODE, title: "Default Apples", vendor: "V1", category: "Produce", srp: 2, cost: 1, quantity_on_hand: 5, shelf_stock: 5, back_stock: 0 },
    { db_slug: "dairy", source_slug: "dairy", source_db: "Dairy", upc: CODE2, title: "Dairy Milk", vendor: "V2", category: "Dairy", srp: 4, cost: 3, quantity_on_hand: 3, shelf_stock: 2, back_stock: 1 },
    { db_slug: "snacks", source_slug: "snacks", source_db: "Snacks", upc: CODE3, title: "Chips", vendor: "V3", category: "Snacks", srp: 3, cost: 2, quantity_on_hand: 0, shelf_stock: 0, back_stock: 0 },
    { db_slug: "produce", source_slug: "produce", source_db: "Produce", upc: CODE4, title: "Negative Apples", vendor: "V1", category: "Produce", srp: 2, cost: 1, quantity_on_hand: -2, shelf_stock: -2, back_stock: 0 },
    { db_slug: "produce", source_slug: "produce", source_db: "Produce", upc: PLU1, title: "Scale Potatoes", vendor: "V1", category: "Produce", srp: 2, cost: 1, quantity_on_hand: 5, shelf_stock: 3, back_stock: 2 },
    { db_slug: "produce", source_slug: "produce", source_db: "Produce", upc: PLU2, title: "Inactive Scale", vendor: "V1", category: "Produce", srp: 2, cost: 1, quantity_on_hand: 5, shelf_stock: 5, back_stock: 0 },
    { db_slug: "produce", source_slug: "produce", source_db: "Produce", upc: "", title: "No Code", vendor: "V1", category: "Produce", srp: 1, cost: 1, quantity_on_hand: 3 },
  ];
  const coposItems = [
    { code: CODE, description: "Test Apples", unit_srp: 2, unit_cost: 1, active: "Y" },
    { code: CODE2, description: "Dairy Milk", unit_srp: 4, unit_cost: 3, active: "Y" },
    { code: CODE3, description: "Chips", unit_srp: 3, unit_cost: 2, active: "Y" },
    { code: CODE4, description: "Negative Apples", unit_srp: 2, unit_cost: 1, active: "Y" },
    { code: "50128", alt_code: "", description: "Scale Potatoes", unit_srp: 2, unit_cost: 1, active: "Y" },
    { code: "50129", alt_code: "", description: "Inactive Scale", unit_srp: 2, unit_cost: 1, active: "N" },
  ];
  const dailyMovements = [
    { period_end: "2026-12-15", item_code: CODE, description: "Test Apples", qty_sold: 10, qty_spoiled: 2, current_unit_srp: 2, current_unit_cost: 1, total_srp: 20, total_cogs: 10, gross_profit: 10 },
    { period_end: "2026-12-18", item_code: CODE, description: "Test Apples", qty_sold: 4, qty_spoiled: 0, current_unit_srp: 2, current_unit_cost: 1, total_srp: null, total_cogs: null, gross_profit: null },
    { period_end: "2026-12-20", item_code: CODE2, description: "Dairy Milk", qty_sold: 3, qty_spoiled: 1, current_unit_srp: 4, current_unit_cost: 3, total_srp: 12, total_cogs: 9, gross_profit: 3 },
    { period_end: "2026-12-16", item_code: "50128", description: "Scale Potatoes", qty_sold: 2, qty_spoiled: 0.5, current_unit_srp: 2, current_unit_cost: 1, total_srp: null, total_cogs: null, gross_profit: null },
    { period_end: "2026-12-17", item_code: "50129", description: "Inactive Scale", qty_sold: 5, qty_spoiled: 1, current_unit_srp: 2, current_unit_cost: 1, total_srp: null, total_cogs: null, gross_profit: null },
    { period_end: "2026-12-10", item_code: CODE, description: "Test Apples", qty_sold: 10, qty_spoiled: 1, current_unit_srp: 2, current_unit_cost: 1, total_srp: 20, total_cogs: 10, gross_profit: 10 },
    { period_end: "2026-12-12", item_code: CODE2, description: "Dairy Milk", qty_sold: 5, qty_spoiled: 1, current_unit_srp: 4, current_unit_cost: 3, total_srp: 20, total_cogs: 15, gross_profit: 5 },
    { period_end: "2026-11-30", item_code: CODE, description: "Out of range", qty_sold: 99, qty_spoiled: 9, current_unit_srp: 2, current_unit_cost: 1 },
  ];
  const spoilageRows = [
    { upc: CODE, expiration_date: "2026-12-23", quantity: 6, thrown_away: 2, location: "shelf", entry_mode: "delivery" },
    { upc: CODE, expiration_date: "2026-12-18", quantity: 2, thrown_away: 0, location: "backstock", entry_mode: "delivery" },
    { upc: CODE2, expiration_date: "2026-12-27", quantity: 5, thrown_away: 0, location: "shelf", entry_mode: "delivery" },
    { upc: CODE3, expiration_date: "2027-01-05", quantity: 4, thrown_away: 0, location: "shelf", entry_mode: "delivery" },
    { upc: PLU1, expiration_date: "2026-12-31", quantity: null, remaining: 7, thrown_away: 0, location: "shelf", entry_mode: "delivery" },
    { upc: ORPHAN, expiration_date: "2026-12-24", quantity: 3, thrown_away: 0, location: "shelf", entry_mode: "delivery" },
    // Ignored marker / deleted / zero lots.
    { upc: CODE, expiration_date: "2026-12-18", quantity: 9, thrown_away: 9, location: "shelf", entry_mode: "spoilage" },
    { upc: CODE, expiration_date: "2026-12-18", quantity: 9, thrown_away: 0, location: "shelf", entry_mode: "delivery", deleted: 1 },
    { upc: CODE, expiration_date: "2026-12-18", quantity: 4, thrown_away: 4, location: "shelf", entry_mode: "delivery" },
  ];
  return { products, coposItems, dailyMovements, spoilageRows };
}

test("analytics pure model: inventory/sales/spoilage KPIs, deltas, rollups, insights, CSV, filters, read-only", () => {
  const params = normalizeAnalyticsParams({
    days: 999, category: "  Produce  ", vendor: " V1 ", db_slugs: "Produce, dairy, produce, ,", limit: 999,
  });
  assert.equal(params.days, 365);
  assert.equal(params.category, "Produce");
  assert.equal(params.vendor, "V1");
  assert.deepEqual(params.db_slugs, ["produce", "dairy"]);
  assert.equal(params.limit, 500);
  assert.equal(normalizeAnalyticsParams({ days: 0, limit: 0 }).days, 1);
  assert.equal(normalizeAnalyticsParams({ days: 0, limit: 0 }).limit, 1);
  assert.equal(normalizeAnalyticsParams({}).days, 30);
  assert.equal(normalizeAnalyticsParams({}).limit, 200);
  assert.equal(analyticsParamsText({ days: 30 }), "30 days · category all · vendor all · aisles all");
  assert.match(analyticsParamsText({ days: 7, category: "Produce", db_slugs: ["produce"] }), /7 days · category Produce · vendor all · aisles produce/);

  const data = fixture();
  const copies = {
    products: JSON.stringify(data.products), coposItems: JSON.stringify(data.coposItems),
    dailyMovements: JSON.stringify(data.dailyMovements), spoilageRows: JSON.stringify(data.spoilageRows),
  };
  const health = {
    price_sync: { drift_rows: 2, clean: 3, matched: 5, local_only: 1, copos_only: 0 },
    data_quality: { total: 3, by_severity: { medium: 3 } },
    replenishment: { order_lines: 4, order_units: 5, estimated_order_cost: 12.34, by_status: {}, vendors_with_orders: 2 },
  };
  const result = buildAnalytics({ ...data, params: { days: 7 }, today: TODAY, includeUnmatched: true, health });

  // Inputs were not mutated.
  assert.equal(JSON.stringify(data.products), copies.products);
  assert.equal(JSON.stringify(data.coposItems), copies.coposItems);
  assert.equal(JSON.stringify(data.dailyMovements), copies.dailyMovements);
  assert.equal(JSON.stringify(data.spoilageRows), copies.spoilageRows);

  assert.equal(result.model_version, "analytics-v1");
  assert.equal(result.today, TODAY);
  assert.deepEqual(result.period, {
    from: "2026-12-14", to: "2026-12-20",
    previous_from: "2026-12-07", previous_to: "2026-12-13", days: 7,
  });
  assert.equal(result.assumptions,
    "Read-only analytics (analytics-v1). Uses staged CoPOS daily movement rows for sales/spoilage and the " +
    "Barcode Inventory product snapshot for on-hand stock and spoilage lots. No writes are made and there are no forecasts.");
  assert.equal(result.params.days, 7);

  // Inventory snapshot: dedupe by canonical key, shelf/back, stock values, flags.
  const inv = result.summary.inventory;
  assert.equal(inv.items_in_scope, 6);
  assert.equal(inv.on_hand_units, 21);
  assert.equal(inv.shelf_units, 12);
  assert.equal(inv.back_units, 9);
  assert.equal(inv.stock_value_cost, 29);
  assert.equal(inv.stock_value_srp, 52);
  assert.equal(inv.out_of_stock_items, 2);
  assert.equal(inv.negative_stock_items, 1);
  assert.equal(inv.categories, 3);
  assert.equal(inv.vendors, 3);
  assert.equal(inv.aisles, 3);
  assert.equal(inv.expiring_units_7d, 9);
  assert.equal(inv.expiring_units_14d, 16);
  assert.equal(inv.expired_units, 2);
  assert.equal(inv.spoilage_at_risk_value, 28);

  // Current and previous movement summaries (includes decimal units and unmatched row).
  const cur = result.summary.current;
  assert.equal(cur.units_sold, 24);
  assert.equal(cur.revenue, 54);
  assert.equal(cur.cogs, 30);
  assert.equal(cur.gross_profit, 24);
  assert.equal(cur.margin_pct, 44.4);
  assert.equal(cur.items_sold, 4);
  assert.equal(cur.days_with_sales, 5);
  assert.equal(cur.avg_daily_units, 3.4);
  assert.equal(cur.avg_daily_revenue, 7.7);
  assert.equal(cur.qty_spoiled, 4.5);
  assert.equal(cur.shrink_rate_pct, 15.8);
  const prev = result.summary.previous;
  assert.equal(prev.units_sold, 15);
  assert.equal(prev.revenue, 40);
  assert.equal(prev.cogs, 25);
  assert.equal(prev.gross_profit, 15);
  assert.equal(prev.margin_pct, 37.5);
  assert.equal(prev.items_sold, 2);
  assert.equal(prev.days_with_sales, 2);
  assert.equal(prev.qty_spoiled, 2);
  assert.equal(prev.shrink_rate_pct, 11.8);
  assert.deepEqual(result.summary.delta, {
    units_sold: 9, revenue: 14, gross_profit: 9, margin_pct: 6.9,
    qty_spoiled: 2.5, shrink_rate_pct: 4,
  });
  assert.deepEqual(result.summary.delta_pct, { units_sold: 60, revenue: 35, gross_profit: 60, qty_spoiled: 125 });
  assert.equal(result.summary.health, health);

  // Daily series length and values.
  assert.equal(result.daily.length, 7);
  assert.equal(result.daily[0].date, "2026-12-14");
  assert.equal(result.daily[6].date, "2026-12-20");
  assert.deepEqual(result.daily[1], {
    date: "2026-12-15", units_sold: 10, revenue: 20, cogs: 10,
    gross_profit: 10, qty_spoiled: 2, items_sold: 1,
  });
  assert.equal(result.daily[2].qty_spoiled, 0.5);
  assert.equal(result.daily[3].items_sold, 1); // unmatched row counts as its own item
  assert.deepEqual(result.daily[4], {
    date: "2026-12-18", units_sold: 4, revenue: 8, cogs: 4,
    gross_profit: 4, qty_spoiled: 0, items_sold: 1,
  });
  assert.equal(result.daily[5].units_sold, 0);

  // Category / aisle / vendor rollups include inventory-only and unmatched rows.
  const produce = result.by_category.find((r) => r.name === "Produce");
  assert.deepEqual(produce, {
    name: "Produce", items: 4, units_sold: 16, revenue: 32, cogs: 16,
    gross_profit: 16, margin_pct: 50, qty_spoiled: 2.5,
    on_hand_units: 18, stock_value_cost: 20,
  });
  for (const row of result.by_category) assert.equal(Object.hasOwn(row, "slug"), false);
  const unmapped = result.by_category.find((r) => r.name === "Unmapped");
  assert.equal(unmapped.units_sold, 5);
  assert.equal(unmapped.revenue, 10);
  assert.equal(unmapped.on_hand_units, 0);
  assert.equal(result.by_category[0].name, "Produce");
  assert.equal(result.by_aisle.find((r) => r.slug === "produce").name, "Produce");
  assert.equal(result.by_aisle.find((r) => r.slug === "").name, "(no aisle)");
  assert.equal(result.by_aisle.find((r) => r.slug === "dairy").revenue, 12);
  for (const row of result.by_aisle) assert.equal(Object.hasOwn(row, "slug"), true);
  assert.equal(result.by_vendor.find((r) => r.name === "V1").items, 4);
  assert.equal(result.by_vendor.find((r) => r.name === "(no vendor)").revenue, 10);
  for (const row of result.by_vendor) assert.equal(Object.hasOwn(row, "slug"), false);

  // Top sellers ordering, fields, limit.
  assert.equal(result.top_sellers.length, 7);
  assert.equal(result.top_sellers[0].upc, CODE);
  assert.equal(result.top_sellers[0].units_sold, 14);
  assert.equal(result.top_sellers[0].revenue, 28);
  assert.equal(result.top_sellers[0].gross_profit, 14);
  assert.equal(result.top_sellers[0].margin_pct, 50);
  assert.equal(result.top_sellers[0].on_hand, 10);
  assert.equal(result.top_sellers[0].srp, 2);
  assert.equal(result.top_sellers[0].cost, 1);
  assert.equal(result.top_sellers[1].upc, CODE2);
  assert.equal(result.top_sellers[2].category, "Unmapped");
  assert.equal(result.top_sellers[2].upc, canonicalKey("50129"));
  assert.equal(result.top_sellers[2].units_sold, 5);
  assert.equal(result.top_sellers[2].srp, 2);
  assert.equal(result.top_sellers[2].cost, 1);
  assert.equal(result.top_sellers[3].upc, PLU1);
  assert.equal(result.rows_total, 7);
  assert.equal(result.rows_returned, 7);
  const limited = buildAnalytics({ ...data, params: { days: 7 }, today: TODAY, limit: 2 });
  assert.equal(limited.top_sellers.length, 2);
  assert.equal(limited.rows_total, 7);
  assert.equal(limited.rows_returned, 2);
  assert.equal(limited.params.limit, 2);

  // Spoilage top items, expiring/expired lots and orphan handling.
  assert.equal(result.spoilage.top_items.length, 4);
  assert.deepEqual(result.spoilage.top_items[0], {
    upc: CODE, description: "Test Apples", category: "Produce", db_slug: "produce",
    qty_spoiled: 2, estimated_value: 2,
  });
  assert.equal(result.spoilage.top_items[1].upc, CODE2);
  assert.equal(result.spoilage.top_items[1].estimated_value, 3);
  assert.equal(result.spoilage.top_items[2].category, "Unmapped");
  assert.equal(result.spoilage.top_items[2].qty_spoiled, 1);
  assert.equal(result.spoilage.top_items[2].estimated_value, 1);
  assert.equal(result.spoilage.expiring.length, 5);
  assert.equal(result.spoilage.expiring[0].upc, CODE);
  assert.equal(result.spoilage.expiring[0].days_left, -2);
  assert.equal(result.spoilage.expiring[0].estimated_value, 2);
  const orphanLot = result.spoilage.expiring.find((r) => r.upc === ORPHAN);
  assert.equal(orphanLot.category, "Unmapped");
  assert.equal(orphanLot.days_left, 4);
  assert.equal(orphanLot.remaining, 3);
  assert.equal(orphanLot.estimated_value, 0);
  const pluLot = result.spoilage.expiring.find((r) => r.upc === PLU1);
  assert.equal(pluLot.days_left, 11);
  assert.equal(pluLot.remaining, 7);
  assert.equal(pluLot.estimated_value, 7);
  // Inventory KPIs are matched-product lots only; spoilage section counts all lots (incl. orphan).
  assert.equal(inv.expired_units, 2);
  assert.equal(inv.expiring_units_7d, 9);
  assert.equal(inv.expiring_units_14d, 16);
  assert.equal(inv.spoilage_at_risk_value, 28);
  assert.equal(result.spoilage.expired_units, 2);
  assert.equal(result.spoilage.expiring_units_7d, 12); // includes orphan 3
  assert.equal(result.spoilage.expiring_units_14d, 19); // includes orphan 3
  assert.equal(result.spoilage.spoilage_at_risk_value, 28);

  // Insights exact order/codes with health blocks.
  assert.deepEqual(result.insights.map((i) => i.code), [
    "negative_stock", "expired_stock", "expiring_soon", "out_of_stock",
    "high_shrink", "sales_growth", "price_drift", "replenishment",
  ]);
  assert.deepEqual(result.insights.map((i) => i.severity), [
    "high", "high", "medium", "medium", "high", "info", "medium", "info",
  ]);
  // Data-quality health findings are desktop-local only; no data_quality insight branch on web.
  assert.ok(!result.insights.some((i) => i.code === "data_quality"));
  assert.equal(result.insights[0].title, "Negative stock needs correction");
  assert.match(result.insights[1].detail, /2 unit\(s\) across 1 expired lot\(s\).*\$2\.00/);
  assert.match(result.insights[2].detail, /9 unit\(s\) expire within 7 days.*\$19\.00/);
  // Insights must use matched-only inventory counts/values, not the all-lots spoilage totals.
  assert.ok(!result.insights[1].detail.includes("3 unit(s)"));
  assert.ok(!result.insights[2].detail.includes("12 unit(s)"));
  assert.ok(!result.insights[2].detail.includes("orphan"));
  assert.match(result.insights[5].detail, /35% above the previous 7-day period/);
  assert.match(result.insights[6].detail, /2 item price\(s\)/);

  // Empty movement rows -> no_sales first insight; invalid today falls back to UTC date.
  const empty = buildAnalytics({ ...data, dailyMovements: [], params: { days: 7 }, today: "bad-date", health: null });
  assert.equal(empty.insights[0].code, "no_sales");
  assert.equal(empty.insights[0].severity, "info");
  assert.equal(empty.insights[0].title, "No sales movement rows");
  assert.match(empty.today, /^\d{4}-\d{2}-\d{2}$/);
  assert.equal(empty.summary.health, null);

  // includeUnmatched false removes unmatched movement rows and orphan lots.
  const matchedOnly = buildAnalytics({ ...data, params: { days: 7 }, today: TODAY, includeUnmatched: false });
  assert.equal(matchedOnly.summary.current.units_sold, 19);
  assert.equal(matchedOnly.summary.current.revenue, 44);
  assert.equal(matchedOnly.summary.current.qty_spoiled, 3.5);
  assert.equal(matchedOnly.summary.current.items_sold, 3);
  assert.ok(!matchedOnly.top_sellers.some((r) => r.category === "Unmapped"));
  assert.ok(!matchedOnly.spoilage.top_items.some((r) => r.category === "Unmapped"));
  assert.ok(!matchedOnly.spoilage.expiring.some((r) => r.upc === ORPHAN));

  // Filters: category/vendor/db_slugs scope inventory + sales and skip unmatched rows.
  const produceOnly = buildAnalytics({ ...data, params: { days: 7, category: "produce" }, today: TODAY });
  assert.equal(produceOnly.summary.inventory.items_in_scope, 4);
  assert.equal(produceOnly.summary.current.units_sold, 16);
  assert.equal(produceOnly.summary.current.revenue, 32);
  assert.equal(produceOnly.summary.current.qty_spoiled, 2.5);
  assert.equal(produceOnly.by_category.length, 1);
  assert.equal(produceOnly.by_category[0].name, "Produce");
  assert.ok(!produceOnly.top_sellers.some((r) => r.category === "Unmapped"));
  assert.ok(!produceOnly.spoilage.expiring.some((r) => r.upc === ORPHAN));
  const vendorOnly = buildAnalytics({ ...data, params: { days: 7, vendor: "V2" }, today: TODAY });
  assert.equal(vendorOnly.summary.inventory.items_in_scope, 1);
  assert.equal(vendorOnly.summary.current.units_sold, 3);
  assert.equal(vendorOnly.summary.current.revenue, 12);
  const dairyOnly = buildAnalytics({ ...data, params: { days: 7, db_slugs: ["dairy"] }, today: TODAY });
  assert.equal(dairyOnly.summary.inventory.items_in_scope, 1);
  assert.equal(dairyOnly.top_sellers[0].upc, CODE2);
  assert.equal(dairyOnly.by_aisle.length, 1);
  assert.equal(dairyOnly.by_aisle[0].slug, "dairy");
  // db_slug filtering re-runs primary dedupe inside the selected aisle.
  const defaultOnly = buildAnalytics({ ...data, params: { days: 7, db_slugs: ["default"] }, today: TODAY });
  assert.equal(defaultOnly.summary.inventory.items_in_scope, 1);
  assert.equal(defaultOnly.summary.inventory.on_hand_units, 5);
  assert.equal(defaultOnly.top_sellers[0].upc, CODE);

  // PLU parity: a short movement code matches an incomplete padded local UPC
  // (no CoPOS item) via sell_by candidateKeys, without creating a pseudo row.
  const pluOnly = buildAnalytics({
    products: [{
      db_slug: "produce", source_slug: "produce", source_db: "Produce",
      upc: "000000050128", title: "Scale Potatoes", vendor: "V1", category: "Produce",
      srp: 2, cost: 1, quantity_on_hand: 4, shelf_stock: 4, back_stock: 0,
    }],
    coposItems: [],
    dailyMovements: [{
      period_end: "2026-12-15", item_code: "50128", description: "Scale Potatoes",
      qty_sold: 2, qty_spoiled: 0, current_unit_srp: 2, current_unit_cost: 1,
      total_srp: null, total_cogs: null, gross_profit: null,
    }],
    spoilageRows: [], params: { days: 7 }, today: TODAY, includeUnmatched: true,
  });
  assert.equal(pluOnly.summary.inventory.items_in_scope, 1);
  assert.equal(pluOnly.summary.current.units_sold, 2);
  assert.equal(pluOnly.summary.current.revenue, 4);
  assert.equal(pluOnly.summary.current.items_sold, 1);
  assert.equal(pluOnly.top_sellers.length, 1);
  assert.equal(pluOnly.top_sellers[0].upc, "000000050128");
  assert.equal(pluOnly.top_sellers[0].category, "Produce");
  assert.ok(!pluOnly.top_sellers.some((r) => r.category === "Unmapped" || r.upc === "PLU:50128"));
  assert.equal(pluOnly.by_category.length, 1);
  assert.equal(pluOnly.by_category[0].name, "Produce");
  assert.equal(pluOnly.by_category[0].items, 1);
  assert.ok(!pluOnly.by_category.some((r) => r.name === "Unmapped"));

  // Unmatched aggregation locks: canonical_key precedence, canonicalKey fallback,
  // first non-null current_unit_srp/current_unit_cost, and spoilage value fallback.
  const unmatchedMini = buildAnalytics({
    products: [], coposItems: [],
    dailyMovements: [
      { period_end: "2026-12-15", canonical_key: "CANON:777", item_code: "777000111", description: "Mystery One", qty_sold: 1, qty_spoiled: 0, current_unit_srp: null, current_unit_cost: null },
      { period_end: "2026-12-16", item_code: "777000111", description: "Mystery One", qty_sold: 2, qty_spoiled: 2, current_unit_srp: 4.5, current_unit_cost: 2.25 },
      { period_end: "2026-12-17", item_code: "777000222", description: "Mystery Two", qty_sold: 1, qty_spoiled: 1, current_unit_srp: 4, current_unit_cost: null },
      { period_end: "2026-12-18", item_code: "777000333", description: "Mystery Three", qty_sold: 1, qty_spoiled: 0, current_unit_srp: 3, current_unit_cost: 2 },
    ],
    spoilageRows: [], params: { days: 7 }, today: TODAY, includeUnmatched: true,
  });
  assert.equal(unmatchedMini.rows_total, 3);
  assert.equal(unmatchedMini.rows_returned, 3);
  const miniOne = unmatchedMini.top_sellers.find((r) => r.description === "Mystery One");
  assert.equal(miniOne.upc, "CANON:777");
  assert.equal(miniOne.srp, 4.5);
  assert.equal(miniOne.cost, 2.25);
  const miniTwo = unmatchedMini.top_sellers.find((r) => r.description === "Mystery Two");
  assert.equal(miniTwo.upc, canonicalKey("777000222"));
  assert.equal(miniTwo.srp, 4);
  assert.equal(miniTwo.cost, null);
  const miniThree = unmatchedMini.top_sellers.find((r) => r.description === "Mystery Three");
  assert.equal(miniThree.upc, canonicalKey("777000333"));
  const miniSpoilOne = unmatchedMini.spoilage.top_items.find((r) => r.description === "Mystery One");
  assert.equal(miniSpoilOne.qty_spoiled, 2);
  assert.equal(miniSpoilOne.estimated_value, 4.5); // cost 2.25 preferred over srp 4.5
  const miniSpoilTwo = unmatchedMini.spoilage.top_items.find((r) => r.description === "Mystery Two");
  assert.equal(miniSpoilTwo.qty_spoiled, 1);
  assert.equal(miniSpoilTwo.estimated_value, 4); // srp fallback when cost is null

  // Text summary and CSV exports (CRLF + formula injection guard).
  const text = analyticsText(result, 3);
  assert.match(text, /ANALYTICS DASHBOARD/);
  assert.match(text, /Current:/);
  assert.match(text, /Previous:/);
  assert.match(text, /Top categories:/);
  assert.match(text, /Top sellers/);
  assert.match(text, /Spoilage:/);
  assert.match(text, /Insights:/);
  assert.match(text, /\[HIGH  \] negative_stock/);
  assert.match(text, /Test Apples/);
  const dailyCsv = analyticsDailyCsv(result);
  assert.ok(dailyCsv.startsWith("date,units_sold,revenue,cogs,gross_profit,qty_spoiled,items_sold\r\n"));
  assert.ok(dailyCsv.includes("2026-12-15,10,20,10,10,2,1\r\n"));
  assert.ok(dailyCsv.endsWith("\r\n"));
  const topCsv = analyticsTopCsv(result);
  assert.ok(topCsv.startsWith("upc,description,category,db_slug,vendor,units_sold,revenue,cogs,gross_profit,margin_pct,qty_spoiled,on_hand,srp,cost\r\n"));
  assert.ok(topCsv.includes(`${CODE},Test Apples`));
  assert.ok(topCsv.includes("2026-12-20") === false);
  const guarded = {
    ...result,
    daily: [{ date: "=1+1", units_sold: 1, revenue: 2, cogs: 1, gross_profit: 1, qty_spoiled: 0, items_sold: 1 }],
    top_sellers: [{
      upc: "-bad", description: "=CMD()", category: "+SUM(A1)", db_slug: "@x", vendor: "\tTAB",
      units_sold: 1, revenue: 2, cogs: 1, gross_profit: 1, margin_pct: 50,
      qty_spoiled: 0, on_hand: -2, srp: null, cost: 1,
    }],
  };
  const guardedDaily = analyticsDailyCsv(guarded);
  assert.ok(guardedDaily.includes("\r\n'=1+1,1,2,1,1,0,1\r\n"));
  const guardedTop = analyticsTopCsv(guarded);
  assert.ok(guardedTop.includes("'-bad,'=CMD(),'+SUM(A1),'@x,'\tTAB,1,2,1,1,50,0,-2,,1\r\n"));
});

function makeEnv() {
  const db = new DatabaseSync(":memory:");
  db.exec(`
    CREATE TABLE activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT,
      device TEXT DEFAULT '', action TEXT, db_slug TEXT DEFAULT '', target TEXT DEFAULT '', detail TEXT DEFAULT '');
    CREATE TABLE inventory_databases (slug TEXT PRIMARY KEY, label TEXT NOT NULL, sort_order INTEGER DEFAULT 1,
      created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', deleted INTEGER DEFAULT 0);
    CREATE TABLE inventory_categories (name TEXT PRIMARY KEY, deleted INTEGER DEFAULT 0);
    CREATE TABLE inventory_products (upc TEXT NOT NULL, db_slug TEXT NOT NULL, title TEXT DEFAULT '',
      description TEXT DEFAULT '', vendor TEXT DEFAULT '', brand TEXT DEFAULT '', category TEXT DEFAULT '',
      size TEXT DEFAULT '', srp REAL, price REAL, cost REAL, quantity_on_hand REAL DEFAULT 0,
      shelf_stock REAL DEFAULT 0, back_stock REAL DEFAULT 0, deleted INTEGER DEFAULT 0,
      updated_at TEXT DEFAULT '', recorded_at TEXT DEFAULT '', created_at TEXT DEFAULT '',
      lookup_status TEXT DEFAULT '', lookup_sources TEXT DEFAULT '', rev INTEGER DEFAULT 0,
      field_updates TEXT DEFAULT '{}', PRIMARY KEY (upc, db_slug));
    CREATE TABLE expirations (id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT, expiration_date TEXT,
      quantity REAL DEFAULT 0, thrown_away REAL DEFAULT 0, location TEXT DEFAULT 'shelf',
      entry_mode TEXT DEFAULT 'delivery', deleted INTEGER DEFAULT 0, recorded_at TEXT DEFAULT '',
      created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '');
    CREATE TABLE copos_items (code TEXT PRIMARY KEY, alt_code TEXT DEFAULT '', description TEXT DEFAULT '',
      category_code TEXT DEFAULT '', department TEXT DEFAULT '', location TEXT DEFAULT '',
      unit_srp REAL, unit_cost REAL, margin REAL, active TEXT DEFAULT 'Y', sale_price REAL,
      sale_starts TEXT DEFAULT '', sale_ends TEXT DEFAULT '', member_sale_price REAL,
      member_sale_starts TEXT DEFAULT '', member_sale_ends TEXT DEFAULT '', qty_on_hand REAL DEFAULT 0,
      reorder_level REAL, expiry_days REAL, sales_6mo REAL DEFAULT 0, sales_3mo REAL DEFAULT 0,
      sales_30d REAL DEFAULT 0, date_last_sold TEXT DEFAULT '');
    CREATE TABLE copos_daily_movements (period_start TEXT NOT NULL, period_end TEXT NOT NULL,
      canonical_key TEXT DEFAULT '', item_code TEXT NOT NULL, description TEXT DEFAULT '',
      category_code TEXT DEFAULT '', current_unit_srp REAL, current_unit_cost REAL,
      qty_sold REAL DEFAULT 0, total_srp REAL, total_cogs REAL, gross_profit REAL,
      qty_spoiled REAL DEFAULT 0, PRIMARY KEY (period_start, period_end, item_code));
  `);
  db.exec(fs.readFileSync(path.join(HERE, "../migrations/0025_mapping_registry.sql"), "utf8"));
  const env = {
    DB: {
      prepare(sql) {
        const stmt = db.prepare(sql);
        const api = { _p: [], bind(...args) { api._p = args; return api; },
          async first() { const r = stmt.get(...api._p); return r ? { ...r } : null; },
          async all() { return { results: (stmt.all(...api._p) || []).map((r) => ({ ...r })) }; },
          async run() { const r = stmt.run(...api._p); return { success: true, meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) } }; } };
        return api;
      },
      async batch(stmts) { const out = []; for (const s of stmts) out.push(await s.run()); return out; },
      exec(sql) { db.exec(sql); },
    },
    _db: db,
  };
  env.COPOS_DB = env.DB;
  return env;
}

function seedApi(env) {
  env._db.exec(`
    INSERT INTO activity_log (at, actor, actor_role, action, db_slug, target, detail)
      VALUES ('2026-12-20T08:00:00Z', 'admin', 'admin', 'seed', '', 'baseline', 'unchanged');
    INSERT INTO inventory_databases (slug, label, sort_order) VALUES ('produce', 'Produce', 1), ('dairy', 'Dairy', 2);
    INSERT INTO inventory_categories (name) VALUES ('Produce'), ('Dairy');
    INSERT INTO inventory_products (upc, db_slug, title, vendor, category, srp, cost, quantity_on_hand, shelf_stock, back_stock)
      VALUES ('${CODE}', 'produce', 'Test Apples', 'V1', 'Produce', 2, 1, 10, 4, 6),
             ('${CODE2}', 'dairy', 'Dairy Milk', 'V2', 'Dairy', 4, 3, 3, 2, 1);
    INSERT INTO copos_items (code, description, unit_srp, unit_cost, active, sales_30d, sales_6mo)
      VALUES ('${CODE}', 'Test Apples', 2, 1, 'Y', 0, 0),
             ('${CODE2}', 'Dairy Milk', 4, 3, 'Y', 0, 0);
    INSERT INTO expirations (upc, expiration_date, quantity, thrown_away, location, entry_mode, recorded_at)
      VALUES ('${CODE}', '2026-12-23', 6, 2, 'shelf', 'delivery', '2026-12-20'),
             ('${CODE}', '2026-12-18', 2, 0, 'shelf', 'delivery', '2026-12-20'),
             ('${CODE2}', '2026-12-27', 5, 0, 'shelf', 'delivery', '2026-12-20');
    INSERT INTO copos_daily_movements (period_start, period_end, item_code, description,
      current_unit_srp, current_unit_cost, qty_sold, qty_spoiled, total_srp, total_cogs, gross_profit)
      VALUES ('2026-12-15', '2026-12-15', '${CODE}', 'Test Apples', 2, 1, 10, 2, 20, 10, 10),
             ('2026-12-18', '2026-12-18', '${CODE2}', 'Dairy Milk', 4, 3, 3, 1, 12, 9, 3),
             ('2026-12-10', '2026-12-10', '${CODE2}', 'Dairy Milk', 4, 3, 5, 1, 20, 15, 5);
  `);
}

test("analytics API: auth, admin KPIs/health/sources, filters, aisle restriction, params clamp, read-only", async () => {
  const env = makeEnv();
  seedApi(env);
  const snapshot = () => ({
    activity: JSON.stringify(env._db.prepare("SELECT * FROM activity_log ORDER BY id").all()),
    products: JSON.stringify(env._db.prepare("SELECT * FROM inventory_products ORDER BY db_slug, upc").all()),
    expirations: JSON.stringify(env._db.prepare("SELECT * FROM expirations ORDER BY id").all()),
    movements: JSON.stringify(env._db.prepare("SELECT * FROM copos_daily_movements ORDER BY period_end, item_code").all()),
    copos: JSON.stringify(env._db.prepare("SELECT * FROM copos_items ORDER BY code").all()),
  });
  const before = snapshot();
  const get = async (auth, qs = "") => handleAnalytics(env, new URL(`https://x.test/api/analytics${qs}`), auth);

  assert.equal((await get(null, "?today=2026-12-20&days=7")).status, 401);
  const res = await get(ADMIN, "?today=2026-12-20&days=7");
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.ok, true);
  assert.equal(data.model_version, "analytics-v1");
  assert.equal(data.today, "2026-12-20");
  assert.equal(data.params.days, 7);
  assert.deepEqual(data.period, {
    from: "2026-12-14", to: "2026-12-20",
    previous_from: "2026-12-07", previous_to: "2026-12-13", days: 7,
  });
  assert.deepEqual(data.sources, {
    inventory_products: 2, copos_items: 2, daily_movement_rows: 3,
    spoilage_lots: 3, today: "2026-12-20",
  });
  const inv = data.summary.inventory;
  assert.equal(inv.items_in_scope, 2);
  assert.equal(inv.on_hand_units, 13);
  assert.equal(inv.shelf_units, 6);
  assert.equal(inv.back_units, 7);
  assert.equal(inv.stock_value_cost, 19);
  assert.equal(inv.stock_value_srp, 32);
  assert.equal(inv.out_of_stock_items, 0);
  assert.equal(inv.negative_stock_items, 0);
  assert.equal(inv.expiring_units_7d, 9);
  assert.equal(inv.expiring_units_14d, 9);
  assert.equal(inv.expired_units, 2);
  assert.equal(inv.spoilage_at_risk_value, 21);
  const cur = data.summary.current;
  assert.equal(cur.units_sold, 13);
  assert.equal(cur.revenue, 32);
  assert.equal(cur.cogs, 19);
  assert.equal(cur.gross_profit, 13);
  assert.equal(cur.margin_pct, 40.6);
  assert.equal(cur.items_sold, 2);
  assert.equal(cur.days_with_sales, 2);
  assert.equal(cur.qty_spoiled, 3);
  assert.equal(cur.shrink_rate_pct, 18.8);
  const prev = data.summary.previous;
  assert.equal(prev.units_sold, 5);
  assert.equal(prev.revenue, 20);
  assert.equal(prev.gross_profit, 5);
  assert.equal(prev.items_sold, 1);
  assert.deepEqual(data.summary.delta_pct, { units_sold: 160, revenue: 60, gross_profit: 160, qty_spoiled: 200 });
  assert.equal(data.daily.length, 7);
  assert.equal(data.by_category.length, 2);
  assert.equal(data.by_category[0].name, "Produce");
  assert.equal(data.top_sellers[0].upc, CODE);
  assert.equal(data.spoilage.expiring.length, 3);
  assert.deepEqual(data.insights.map((i) => i.code), [
    "expired_stock", "expiring_soon", "high_shrink", "sales_growth", "replenishment",
  ]);

  // Optional health summaries built deterministically from the existing modules.
  const health = data.summary.health;
  assert.ok(health && typeof health === "object");
  assert.deepEqual(Object.keys(health).sort(), ["price_sync", "replenishment"]);
  assert.equal(health.data_quality, undefined);
  assert.deepEqual(health.price_sync, {
    drift_rows: 0, clean: 2, matched: 2, local_only: 0, copos_only: 0,
  });
  assert.equal(health.replenishment.order_lines, 1);
  assert.equal(health.replenishment.order_units, 3);
  assert.equal(health.replenishment.estimated_order_cost, 9);
  assert.equal(health.replenishment.by_status.watch, 1);
  assert.equal(health.replenishment.by_status.order_now, 1);
  assert.equal(health.replenishment.vendors_with_orders, 1);

  // Filters apply to inventory + current sales.
  const dairy = await (await get(ADMIN, "?today=2026-12-20&days=7&category=Dairy")).json();
  assert.equal(dairy.summary.inventory.items_in_scope, 1);
  assert.equal(dairy.summary.current.units_sold, 3);
  assert.equal(dairy.summary.current.revenue, 12);
  assert.equal(dairy.by_category.length, 1);
  assert.equal(dairy.by_category[0].name, "Dairy");
  const vendor = await (await get(ADMIN, "?today=2026-12-20&days=7&vendor=V1")).json();
  assert.equal(vendor.summary.inventory.items_in_scope, 1);
  assert.equal(vendor.summary.current.revenue, 20);
  const dbSlug = await (await get(ADMIN, "?today=2026-12-20&days=7&db_slug=dairy")).json();
  assert.equal(dbSlug.summary.inventory.items_in_scope, 1);
  assert.equal(dbSlug.top_sellers[0].upc, CODE2);

  // Aisle-restricted account sees only accessible aisle; requesting another -> 403.
  const restricted = { ...READONLY, aisles_restricted: true, aisle_accesses: { produce: "read" } };
  const scopedRes = await get(restricted, "?today=2026-12-20&days=7");
  assert.equal(scopedRes.status, 200);
  const scoped = await scopedRes.json();
  assert.equal(scoped.sources.inventory_products, 1);
  assert.equal(scoped.summary.inventory.items_in_scope, 1);
  assert.equal(scoped.summary.inventory.on_hand_units, 10);
  assert.equal(scoped.summary.current.units_sold, 10);
  assert.equal(scoped.summary.current.revenue, 20);
  assert.equal(scoped.top_sellers[0].upc, CODE);
  assert.equal((await get(restricted, "?today=2026-12-20&days=7&db_slug=dairy")).status, 403);
  assert.equal((await get(restricted, "?today=2026-12-20&days=7&db_slugs=dairy")).status, 403);
  assert.equal((await get(restricted, "?today=2026-12-20&days=7&db_slug=produce")).status, 200);

  // Params clamp and invalid today fallback.
  const clamped = await (await get(ADMIN, "?today=2026-12-20&days=999&limit=9999")).json();
  assert.equal(clamped.params.days, 365);
  assert.equal(clamped.params.limit, 500);
  assert.equal(clamped.period.days, 365);
  const clampedLow = await (await get(ADMIN, "?today=2026-12-20&days=0&limit=0")).json();
  assert.equal(clampedLow.params.days, 1);
  assert.equal(clampedLow.params.limit, 1);
  assert.equal(clampedLow.top_sellers.length, 1);
  const fallbackToday = await (await get(ADMIN, "?today=not-a-date&days=7")).json();
  assert.match(fallbackToday.today, /^\d{4}-\d{2}-\d{2}$/);
  assert.match(fallbackToday.period.from, /^\d{4}-\d{2}-\d{2}$/);

  assert.deepEqual(snapshot(), before); // strictly read-only
});

test("bridge web UI exposes Analytics tab and shell cache bumped", () => {
  const root = path.join(HERE, "..");
  const html = fs.readFileSync(path.join(root, "public/co-pos/bridge/index.html"), "utf8");
  const app = fs.readFileSync(path.join(root, "public/co-pos/bridge/app.js"), "utf8");
  const css = fs.readFileSync(path.join(root, "public/co-pos/bridge/style.css"), "utf8");
  const sw = fs.readFileSync(path.join(root, "public/sw.js"), "utf8");
  const requiredIds = [
    "tabAnalytics", "analyticsPanel", "analyticsDays", "analyticsCategory", "analyticsVendor",
    "analyticsAisles", "analyticsRefreshBtn", "analyticsExportJsonBtn", "analyticsDailyCsvBtn",
    "analyticsTopCsvBtn", "analyticsSummary", "analyticsMeta", "analyticsAssumptions",
    "analyticsCompareWrap", "analyticsTrendWrap", "analyticsSpoilageTrendWrap",
    "analyticsCategoryWrap", "analyticsAisleWrap", "analyticsVendorWrap", "analyticsTopWrap",
    "analyticsSpoilageWrap", "analyticsExpiringWrap", "analyticsHealthWrap",
    "analyticsInsightsWrap", "analyticsLog",
  ];
  for (const id of requiredIds) assert.ok(html.includes(`id="${id}"`), id);
  const idxReplenish = html.indexOf('id="tabReplenish"');
  const idxAnalytics = html.indexOf('id="tabAnalytics"');
  const idxAmend = html.indexOf('id="tabAmend"');
  assert.ok(idxReplenish >= 0 && idxReplenish < idxAnalytics && idxAnalytics < idxAmend);
  const idxReplenishPanel = html.indexOf('id="replenishPanel"');
  const idxAnalyticsPanel = html.indexOf('id="analyticsPanel"');
  const idxAmendPanel = html.indexOf('id="amendPanel"');
  assert.ok(idxReplenishPanel < idxAnalyticsPanel && idxAnalyticsPanel < idxAmendPanel);
  for (const fn of ["initAnalytics", "refreshAnalytics", "renderAnalytics",
    "exportAnalyticsJson", "exportAnalyticsDailyCsv", "exportAnalyticsTopCsv"]) {
    assert.ok(app.includes(`function ${fn}`), fn);
  }
  assert.ok(app.includes("analyticsResult: null"));
  assert.ok(app.includes("analyticsLoading: false"));
  assert.ok(app.includes("analyticsDailyCsv") && app.includes("analyticsTopCsv"));
  assert.ok(css.includes(".analytics-bars"));
  assert.ok(html.includes("analytics-bars") === false); // bars are built at runtime
  assert.match(app, /class="analytics-bars"/);
  assert.match(app, /title="\$\{esc\(title\)\}"/);
  assert.ok(!/onclick=/.test(app.slice(app.indexOf("function renderAnalytics"), app.indexOf("async function refreshAnalytics"))));
  // Stale-cached bridge HTML (pre-Analytics) must not break boot: every Analytics DOM access is guarded.
  assert.ok(app.includes('if ($("tabAnalytics")) $("tabAnalytics").classList.toggle'));
  assert.ok(app.includes('if ($("analyticsPanel")) $("analyticsPanel").classList.toggle'));
  assert.ok(app.includes('if (tab === "analytics" && $("analyticsPanel")) initAnalytics()'));
  assert.ok(app.includes('if ($("tabAnalytics")) $("tabAnalytics").addEventListener'));
  assert.ok(app.includes('if ($("analyticsRefreshBtn")) $("analyticsRefreshBtn").addEventListener'));
  assert.ok(app.includes('if ($("analyticsExportJsonBtn")) $("analyticsExportJsonBtn").addEventListener'));
  assert.ok(app.includes('if ($("analyticsDailyCsvBtn")) $("analyticsDailyCsvBtn").addEventListener'));
  assert.ok(app.includes('if ($("analyticsTopCsvBtn")) $("analyticsTopCsvBtn").addEventListener'));
  assert.ok(app.includes('const el = $(id);\n    if (el) el.addEventListener("change", () => refreshAnalytics(false));'));
  assert.ok(app.includes('if (!$("analyticsPanel")) return;'));
  assert.ok(app.includes('if (!$("analyticsPanel") || !$("analyticsSummary")) return;'));
  assert.ok(app.includes('if (!$("analyticsPanel") || !state.analyticsResult) return;'));
  for (const line of app.split("\n")) {
    if (/\$\("(tabAnalytics|analyticsRefreshBtn|analyticsExportJsonBtn|analyticsDailyCsvBtn|analyticsTopCsvBtn)"\)\.addEventListener/.test(line)) {
      assert.ok(/^\s*if \(\$\("[^"]+"\)\)/.test(line), `unguarded analytics binding: ${line.trim()}`);
    }
  }
  assert.ok(app.includes('../lib/business_metrics.js'));
  assert.ok(!app.includes('../lib/analytics.js'));
  assert.ok(app.includes('/api/report-summary'));
  assert.ok(app.includes('__coPosBridgeBooted'));
  assert.ok(!/id="loginView"[^>]*hidden/.test(html));
  assert.ok(!/id="loginForm"[^>]*hidden/.test(html));
  assert.ok(html.includes('/co-pos/boot-guard.js'));
  assert.ok(sw.includes('/co-pos/lib/business_metrics.js'));
  assert.ok(sw.includes('/co-pos/boot-guard.js'));
  const indexJs = fs.readFileSync(path.join(root, 'src/index.js'), 'utf8');
  assert.ok(indexJs.includes('/api/report-summary'));
  assert.match(sw, /const CACHE_NAME = "spoilage-tracker-shell-v[0-9]+"/);
});
