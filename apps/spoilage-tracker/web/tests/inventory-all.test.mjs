import test from "node:test";
import assert from "node:assert/strict";
import { handleInventoryState, ALL_DATABASES_SLUG } from "../src/inventory.js";

const DB_ROWS = [
  { slug: "a", label: "Aisle A", sort_order: 0, count: 2, units: 5, created_at: "", updated_at: "" },
  { slug: "b", label: "Aisle B", sort_order: 1, count: 1, units: 2, created_at: "", updated_at: "" },
];
const PRODUCT_A = {
  db_slug: "a", upc: "012000161001", title: "Cereal", brand: "ACME", vendor: "", description: "",
  category: "Dairy", gpc_category: "", size: "12 oz", image_url: "", allergens: "", ingredients: "",
  nutriments: "", srp: 3.5, cost: 2, shelf_stock: 3, back_stock: 2, quantity_on_hand: 5,
  discontinued: 0, lookup_status: "found", lookup_sources: "seed", last_scanned_at: "",
  created_at: "", updated_at: "", created_by: "", updated_by: "", rev: 2,
  field_updates: "{}", deleted: 0,
};
const PRODUCT_B = {
  ...PRODUCT_A, db_slug: "b", upc: "012000161001", title: "Cereal duplicate",
  quantity_on_hand: 2, shelf_stock: 2, back_stock: 0, rev: 3,
};

function fakeEnv(productsForAll) {
  const calls = [];
  const env = {
    DB: {
      prepare(sql) {
        const call = { sql, args: [] };
        calls.push(call);
        const api = {
          bind(...args) { call.args = args; return api; },
          async all() {
            if (sql.includes("FROM inventory_databases d")) return { results: DB_ROWS };
            if (sql.includes("JOIN inventory_databases d ON d.slug = p.db_slug")) {
              return { results: productsForAll };
            }
            if (sql.includes("WHERE db_slug = ? AND deleted = 0")) {
              return { results: call.args[0] === "a" ? [PRODUCT_A] : call.args[0] === "b" ? [PRODUCT_B] : [] };
            }
            if (sql.includes("FROM inventory_categories")) return { results: [] };
            if (sql.includes("SELECT DISTINCT category")) return { results: [{ category: "Dairy" }] };
            return { results: [] };
          },
          async first() {
            if (sql.includes("FROM meta")) return { value: "7" };
            return null;
          },
          async run() { return { meta: { changes: 0 } }; },
        };
        return api;
      },
    },
  };
  return { env, calls };
}

test("inventory state exposes combined read-only All databases view", async () => {
  const { env, calls } = fakeEnv([PRODUCT_A, PRODUCT_B]);
  const resp = await handleInventoryState(env, new URL(`https://x.test/api/inventory/state?db=${ALL_DATABASES_SLUG}`));
  assert.equal(resp.status, 200);
  const data = await resp.json();
  assert.equal(data.db_slug, ALL_DATABASES_SLUG);
  assert.equal(data.all_databases, true);
  assert.equal(data.products.length, 2);
  assert.deepEqual(data.products.map((p) => p.db_slug), ["a", "b"]);
  assert.equal(data.stats.products, 2);
  assert.equal(data.stats.units, 7);
  assert.equal(data.stats.identified, 2);
  assert.equal(data.rev, 7);
  assert.equal(data.databases.length, 2);
  assert.ok(calls.some((c) => c.sql.includes("JOIN inventory_databases d ON d.slug = p.db_slug")));
  assert.ok(calls.some((c) => c.sql.includes("FROM inventory_databases d") && c.sql.includes("ORDER BY d.label COLLATE NOCASE")));
});

test("inventory state counts manually populated rows as identified", async () => {
  const manual = {
    ...PRODUCT_B, upc: "012000161002", lookup_status: "not_found",
    manually_populated: 1, quantity_on_hand: 1, shelf_stock: 1, back_stock: 0,
  };
  const unknown = {
    ...PRODUCT_B, upc: "012000161003", lookup_status: "not_found",
    manually_populated: 0, quantity_on_hand: 2, shelf_stock: 2, back_stock: 0,
  };
  const { env } = fakeEnv([PRODUCT_A, manual, unknown]);
  const resp = await handleInventoryState(env, new URL(`https://x.test/api/inventory/state?db=${ALL_DATABASES_SLUG}`));
  assert.equal(resp.status, 200);
  const data = await resp.json();
  assert.equal(data.stats.products, 3);
  assert.equal(data.stats.identified, 2, "found + manually populated count as identified; unknown does not");
  assert.equal(data.stats.units, 8);
});

test("inventory state still returns a single selected database normally", async () => {
  const { env } = fakeEnv([PRODUCT_A, PRODUCT_B]);
  const resp = await handleInventoryState(env, new URL("https://x.test/api/inventory/state?db=a"));
  const data = await resp.json();
  assert.equal(data.db_slug, "a");
  assert.equal(data.all_databases, false);
  assert.equal(data.products.length, 1);
  assert.equal(data.products[0].db_slug, "a");
});
