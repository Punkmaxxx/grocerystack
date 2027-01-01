import test from "node:test";
import assert from "node:assert/strict";
import {
  REFERENCE_SCREENS, GLOBAL_COMMANDS, referenceScreen, signedOnText, versionText, controllerStatusText,
} from "../public/co-pos/lib/reference.js";
import { reconcileCatalogs, reconcileText } from "../public/co-pos/lib/reconcile.js";
import { buildCoposExport, ITEM_COLUMNS } from "../public/co-pos/lib/format.js";

test("CoPOS reference screens cover hardware/system/controller/global key commands", () => {
  for (const code of ["9.4", "9.5", "9.8", "9.15", "9.16", "9.20", "9.22", "9.24",
    "10.5", "10.14", "10.17", "10.20", "10.28", "10.30", "10.31",
    "13.1", "13.2", "13.3", "13.4", "13.5", "13.6", "4.11", "6.21", "6.26",
    "8.8.1", "8.8.2", "8.9.8", "8.9.9", "11.10"]) {
    const r = referenceScreen(code);
    assert.ok(r.title && r.body && r.body.length > 20, code);
  }
  assert.match(versionText(), /4\.4/);
  assert.match(controllerStatusText("Test Store", 12, 3), /N2/);
  assert.match(controllerStatusText("Test Store", 12, 3), /100-114/);
  assert.match(controllerStatusText("Test Store", 12, 3), /#115/);
  const signed = signedOnText("Test Store");
  assert.match(signed, /Login name: ON/);
  assert.match(signed, /100-114/);
  const keys = GLOBAL_COMMANDS.map(([k]) => k);
  for (const k of ["Esc", "F10", ".v", ".Q / 12 / logout", ".O", "ON"]) assert.ok(keys.includes(k), k);
  assert.ok(Object.keys(REFERENCE_SCREENS).length >= 30);
});

test("reconcileCatalogs matches zero-padded GTIN to scale PLU and reports mismatches", () => {
  const app = [
    { code: "000000506670", description: "Apricot Preserves", unit_cost: 1, unit_srp: 2 },
    { code: "111111111111", description: "Only App", unit_cost: 1, unit_srp: 2 },
  ];
  const copos = [
    { code: "50667", description: "Apricot Preserves", unit_cost: 1.5, unit_srp: 2.2, active: "Y", sales_6mo: 5 },
    { code: "999", description: "Only CoPOS", active: "Y", sales_6mo: 12 },
  ];
  const r = reconcileCatalogs(app, copos);
  assert.equal(r.summary.matched, 1);
  assert.equal(r.summary.plu_matches, 1);
  assert.equal(r.summary.cost_mismatch, 1);
  assert.equal(r.summary.srp_mismatch, 1);
  assert.equal(r.summary.app_only, 1);
  assert.equal(r.summary.copos_only, 1);
  assert.equal(r.summary.copos_movers_only, 1);
  const text = reconcileText(r);
  assert.match(text, /CLEAN-ROOM APP INVENTORY/);
  assert.match(text, /APP ITEMS MISSING FROM CoPOS/);
  assert.match(text, /CoPOS MOVERS MISSING FROM APP/);
});

test("buildCoposExport uses spoilage-derived expiry_days before mapping default", () => {
  const catalog = {
    products: [
      { upc: "012000161001", title: "Chips", brand: "Test", category: "Chips", size: "8 oz",
        cost: 2, srp: 3, quantity_on_hand: 4, expiry_days: 14 },
      { upc: "012000161002", title: "Crackers", brand: "Test", category: "Chips", size: "8 oz",
        cost: 2, srp: 3, quantity_on_hand: 4, expiry_days: null },
    ],
    categories: ["Chips"], databases: [{ slug: "chips", label: "Chips" }], db_labels: { chips: "Chips" },
  };
  const built = buildCoposExport(catalog, { categories: { Chips: { code: "CHIPS" } }, default_expiry_days: "30" });
  const lines = built.files.items.text.split("\n");
  const hi = lines.findIndex((l) => l.includes("Item Code") && l.includes("Expiration"));
  assert.ok(hi >= 0, "item header row present");
  const header = lines[hi].split("\t");
  const col = header.indexOf(ITEM_COLUMNS.find(([k]) => k === "expiry_days")[1]);
  assert.ok(col >= 0);
  const rows = lines.slice(hi + 1).filter(Boolean).map((l) => l.split("\t"));
  assert.equal(rows[0][col], "14");
  assert.equal(rows[1][col], "30");
});
