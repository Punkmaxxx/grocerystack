import test from "node:test";
import assert from "node:assert/strict";
import {
  gs1Check, gtinValid, analyzeProducts, buildCrossAislePreview, buildExternalPreview,
  recheckProposal, handleDataQuality, handleEnrichPreview, ENRICH_FIELDS,
} from "../src/data_quality.js";

const baseRow = (over = {}) => ({
  db_slug: "dairy", db_label: "Dairy", upc: "012000161001", title: "Milk",
  brand: "ACME", vendor: "", category: "Dairy", size: "1 gal", description: "",
  srp: null, cost: null, quantity_on_hand: 3, shelf_stock: 3, back_stock: 0,
  lookup_status: "found", rev: 1, updated_at: "",
  ...over,
});

test("gs1Check validates UPC/EAN/GTIN check digits and formats", () => {
  assert.deepEqual(gs1Check("012000161001"), {
    valid: true, reason: "", format: "UPC-A", gtin14: "00012000161001", expected: 1,
  });
  assert.equal(gs1Check("400123456003").valid, true);
  assert.equal(gs1Check("036000291452").valid, true);
  const bad = gs1Check("012000161002");
  assert.equal(bad.valid, false);
  assert.match(bad.reason, /check digit mismatch \(expected 1\)/);
  assert.equal(gs1Check(".1001").reason, "non-numeric code (PLU or text)");
  assert.equal(gs1Check("1234").reason, "length must be 8-14 digits");
  assert.equal(gs1Check("").reason, "empty code");
  assert.equal(gtinValid("012000161001"), true);
  assert.equal(gtinValid("012000161002"), false);
});

test("analyzeProducts reports duplicates, missing fields and invalid GTINs", () => {
  const rows = [
    baseRow({ vendor: "", cost: null, category: "", upc: "012000161001" }),
    baseRow({ db_slug: "chips", db_label: "Chips", upc: "012000161001", title: "Milk duplicate", vendor: "ACME", cost: 2, category: "Dairy" }),
    baseRow({ db_slug: "baking", db_label: "Baking", upc: "012000161002", title: "Bad code" }),
    baseRow({ db_slug: "baking", db_label: "Baking", upc: ".1001", title: "PLU item", category: "" }),
  ];
  const rep = analyzeProducts(rows);
  assert.equal(rep.summary.products, 4);
  assert.equal(rep.summary.databases, 3);
  assert.equal(rep.summary.duplicate_groups, 1);
  assert.equal(rep.summary.duplicate_rows, 2);
  assert.equal(rep.summary.missing.vendor, 3);
  assert.equal(rep.summary.missing.cost, 3);
  assert.equal(rep.summary.missing.category, 2);
  assert.equal(rep.summary.invalid_gtins, 2);
  assert.equal(rep.duplicates[0].upc, "012000161001");
  assert.deepEqual(rep.duplicates[0].rows.map((r) => r.db_slug), ["chips", "dairy"]);
  assert.equal(rep.duplicates[0].keeper_slug, "chips");
  assert.equal(rep.invalid_gtins[0].gs1.valid, false);
});

test("duplicate keeper defaults to the aisle database instead of Default", () => {
  const rows = [
    baseRow({ db_slug: "default", db_label: "Default", upc: "012000161001",
              title: "Rich Default", quantity_on_hand: 9, srp: 5, cost: 2 }),
    baseRow({ db_slug: "produce", db_label: "Produce", upc: "012000161001",
              title: "", brand: "", vendor: "", category: "", size: "", srp: null, cost: null,
              quantity_on_hand: 0, lookup_status: "not_found" }),
  ];
  const rep = analyzeProducts(rows);
  assert.equal(rep.duplicates[0].keeper_slug, "produce");
});

test("cross-aisle preview fills only empty fields and never overwrites", () => {
  const rows = [
    baseRow({ db_slug: "dairy", db_label: "Dairy", vendor: "", cost: null, category: "", title: "Milk A", srp: 4.5 }),
    baseRow({ db_slug: "chips", db_label: "Chips", vendor: "ACME", cost: 2.1, category: "Dairy", title: "Milk B", srp: 9.9, size: "1 gal" }),
  ];
  const preview = buildCrossAislePreview(rows, { fields: ["vendor", "cost", "category"] });
  assert.equal(preview.length, 1);
  const p = preview[0];
  assert.equal(p.db_slug, "dairy");
  assert.deepEqual(p.fields, { vendor: "ACME", cost: 2.1, category: "Dairy" });
  assert.equal(p.source, "Chips");
  assert.equal(p.source_kind, "cross-aisle");
  assert.deepEqual(p.changes.map((c) => c.field), ["vendor", "cost", "category"]);
  // Existing non-empty target fields are absent from the proposal.
  assert.equal("title" in p.fields, false);
  assert.equal("srp" in p.fields, false);
  // Restrict source to a keeper aisle.
  const onlyDairy = buildCrossAislePreview(rows, { sourceSlug: "dairy" });
  assert.equal(onlyDairy.length, 0);
  // Unsupported category values are not proposed.
  const noCat = buildCrossAislePreview(rows, { allowedCategories: ["Chips"] });
  assert.equal(noCat[0].fields.category, undefined);
});

test("external preview maps lookup fields without overwriting", () => {
  const rows = [
    baseRow({ vendor: "", cost: null, category: "", title: "" }),
    baseRow({ db_slug: "chips", db_label: "Chips", upc: "012000161001", vendor: "Existing" }),
  ];
  const lookups = {
    "012000161001": {
      found: true, source: "openfoodfacts",
      info: { title: "Looked Up Milk", brand: "ACME", vendor: "ACME", category: "Dairy", size: "1 gal", description: "Fresh" },
    },
  };
  const preview = buildExternalPreview(rows, lookups, { fields: ["vendor", "category", "title", "brand", "cost"] });
  assert.equal(preview.length, 1); // only the empty dairy row is proposed
  assert.equal(preview[0].db_slug, "dairy");
  assert.equal(preview.some((p) => p.db_slug === "chips"), false);
  const proposals = buildExternalPreview([rows[0]], lookups, { fields: ["vendor", "category", "title", "brand"] });
  assert.equal(proposals.length, 1);
  assert.deepEqual(proposals[0].fields, { vendor: "ACME", category: "Dairy", title: "Looked Up Milk" });
  assert.equal(proposals[0].source, "openfoodfacts");
  // A target with an existing value keeps it even when a lookup has another value.
  const noOverwrite = buildExternalPreview([rows[1]], lookups, { fields: ["vendor"] });
  assert.equal(noOverwrite.length, 0);
});

test("recheckProposal drops fields filled after preview", () => {
  const target = baseRow({ vendor: "Filled Elsewhere", cost: null, category: "" });
  const fields = recheckProposal(target, { vendor: "ACME", cost: 2.5, category: "Dairy" });
  assert.deepEqual(fields, { cost: 2.5, category: "Dairy" });
  assert.deepEqual(recheckProposal(baseRow({ vendor: "x" }), { vendor: "ACME" }), {});
  assert.deepEqual(recheckProposal(baseRow(), { unknown: "x" }), {});
});

const PRODUCT_COLS = {
  upc: "012000161001", title: "Milk", brand: "ACME", vendor: "", description: "",
  category: "Dairy", gpc_category: "", size: "1 gal", image_url: "", allergens: "",
  ingredients: "", nutriments: "", srp: null, cost: null, shelf_stock: 3, back_stock: 0,
  quantity_on_hand: 3, discontinued: 0, lookup_status: "found", lookup_sources: "seed",
  last_scanned_at: "", created_at: "", updated_at: "", created_by: "", updated_by: "",
  rev: 2, field_updates: "{}", deleted: 0,
};
const SECOND = {
  ...PRODUCT_COLS, db_slug: "chips", title: "Milk duplicate", vendor: "ACME",
  cost: 2, category: "Dairy", title2: "",
};

function fakeEnv(productsAll) {
  return {
    DB: {
      prepare(sql) {
        const batchArgs = [];
        const api = {
          bind(...args) { batchArgs.push(...args); return api; },
          async all() {
            if (sql.includes("FROM inventory_products p") && sql.includes("d.label AS db_label")) return { results: productsAll };
            if (sql.includes("FROM inventory_databases")) {
              return { results: [{ slug: "dairy", label: "Dairy" }, { slug: "chips", label: "Chips" }] };
            }
            if (sql.includes("FROM inventory_categories")) return { results: [] };
            if (sql.includes("SELECT DISTINCT category")) return { results: [{ category: "Dairy" }] };
            if (sql.includes("FROM meta")) return { results: [] };
            return { results: [] };
          },
          async first() { return null; },
          async run() { return { meta: { changes: 0 } }; },
        };
        return api;
      },
    },
  };
}

test("handleDataQuality returns aggregate report", async () => {
  const env = fakeEnv([{ ...PRODUCT_COLS, db_slug: "dairy", db_label: "Dairy" },
    { ...SECOND, db_slug: "chips", db_label: "Chips" }]);
  const resp = await handleDataQuality(env);
  assert.equal(resp.status, 200);
  const data = await resp.json();
  assert.equal(data.summary.products, 2);
  assert.equal(data.summary.duplicate_groups, 1);
  assert.equal(data.summary.missing.vendor, 1);
  assert.ok(data.rev !== undefined);
});

test("handleEnrichPreview cross-aisle preview uses all source aisles", async () => {
  const env = fakeEnv([{ ...PRODUCT_COLS, db_slug: "dairy", db_label: "Dairy" },
    { ...SECOND, db_slug: "chips", db_label: "Chips" }]);
  const body = { source: "cross-aisle", db_slugs: ["dairy"], fields: ["vendor", "cost", "category"] };
  const req = new Request("https://x.test/api/inventory/enrich/preview", { method: "POST", body: JSON.stringify(body) });
  const resp = await handleEnrichPreview(req, env);
  assert.equal(resp.status, 200);
  const data = await resp.json();
  assert.equal(data.source, "cross-aisle");
  assert.equal(data.proposals.length, 1);
  assert.deepEqual(data.proposals[0].fields, { vendor: "ACME", cost: 2 });
  assert.equal(data.proposals[0].db_slug, "dairy");
  const bad = new Request("https://x.test/x", { method: "POST", body: JSON.stringify({ ...body, source: "nope" }) });
  const badResp = await handleEnrichPreview(bad, env);
  assert.equal(badResp.status, 400);
});
