import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";

import {
  handleRegistryGet, handleRegistryWrite, recordProvenance, loadRegistry,
} from "../src/mapping_registry.js";
import {
  normalizeRegistry, registryToMapping, aliasCandidates, registrySummary,
} from "../public/co-pos/lib/registry.js";
import { scorePriceSync } from "../public/co-pos/lib/price_sync.js";
import { scoreSellByRisk } from "../public/co-pos/lib/sell_by.js";
import { buildCountReconciliation, buildCountExport } from "../public/co-pos/lib/counts_reconcile.js";
import { buildCoposExport } from "../public/co-pos/lib/format.js";
import { permissionsFor } from "../src/util.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CODE = "999000111001";
const ADMIN = { id: 1, username: "admin", display_name: "Admin", role: "admin", permissions: permissionsFor("admin") };
const READONLY = { id: 2, username: "ro", display_name: "RO", role: "readonly", permissions: permissionsFor("readonly") };

function makeD1() {
  const db = new DatabaseSync(":memory:");
  return {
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
    _db: db,
  };
}

function setupEnv(withMigration = true) {
  const DB = makeD1();
  DB.exec(`
    CREATE TABLE activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT,
      device TEXT, action TEXT, db_slug TEXT, target TEXT, detail TEXT);
  `);
  if (withMigration) DB.exec(fs.readFileSync(path.join(HERE, "../migrations/0025_mapping_registry.sql"), "utf8"));
  return { DB, _db: DB };
}

async function callWrite(env, action, method, body, auth = ADMIN) {
  const url = new URL(`https://x.test/api/mapping-registry/${action}?action=${action}`);
  const req = new Request(url.href, {
    method, headers: { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return handleRegistryWrite(req, env, url, auth);
}

test("mapping registry API: defaults, category/location/alias/provenance writes, permissions, import", async () => {
  const env = setupEnv();
  const unauth = await handleRegistryGet(env, new URL("https://x.test/api/mapping-registry"), null);
  assert.equal(unauth.status, 401);
  const initial = await (await handleRegistryGet(env, new URL("https://x.test/api/mapping-registry"), READONLY)).json();
  assert.equal(initial.ok, true);
  assert.equal(initial.defaults.default_department, "1");
  assert.deepEqual(initial.defaults.random_weight_categories, ["Produce", "Bulk", "Meat & Seafood", "Deli", "Bakery"]);
  assert.equal(initial.categories["Bakery & Bread"], undefined);

  const forbidden = await callWrite(env, "category", "POST", { name: "Bakery & Bread", entry: { code: "BREAD" } }, READONLY);
  assert.equal(forbidden.status, 403);

  const savedCat = await callWrite(env, "category", "POST", {
    name: "Bakery & Bread",
    entry: { code: "bread", description: "Bakery & Bread", department: "2", food: "Y", random_weight: "N", margin: 35 },
  });
  assert.equal(savedCat.status, 200);
  const catData = await savedCat.json();
  assert.equal(catData.categories["Bakery & Bread"].code, "BREAD");
  assert.equal(catData.categories["Bakery & Bread"].department, "2");
  assert.equal(catData.categories["Bakery & Bread"].active, 1);

  const loc = await callWrite(env, "location", "POST", {
    db_slug: "produce", db_label: "Produce", copos_department: "1", copos_location: "COOL1", note: "cooler",
  });
  assert.equal(loc.status, 200);
  assert.equal((await loc.json()).locations.produce.copos_location, "COOL1");

  const alias = await callWrite(env, "alias", "POST", {
    canonical_key: CODE, alias_code: "50667", alias_kind: "plu", label: "Test Apples",
  });
  assert.equal(alias.status, 200);
  const aliasData = await alias.json();
  assert.equal(aliasData.plu_aliases.length, 1);
  assert.equal(aliasData.plu_aliases[0].alias_code, "50667");
  const aliasId = aliasData.plu_aliases[0].id;

  const prov = await callWrite(env, "provenance", "POST", {
    entity_type: "product", entity_key: CODE, field_name: "srp", value: "2.50",
    source_system: "CoPOS Item Template", source_ref: "ITEMS001.TXT", confidence: 0.9,
  });
  assert.equal(prov.status, 200);
  const provData = await prov.json();
  assert.equal(provData.field_provenance.length, 1);
  assert.equal(provData.field_provenance[0].source_ref, "ITEMS001.TXT");
  assert.equal(provData.field_provenance[0].confidence, 0.9);

  const settings = await callWrite(env, "settings", "POST", { key: "default_vendor", value: "ACME" });
  assert.equal(settings.status, 200);
  assert.equal((await settings.json()).defaults.default_vendor, "ACME");

  const delAlias = await callWrite(env, "alias", "DELETE", { id: aliasId });
  assert.equal(delAlias.status, 200);
  const afterDel = await (await handleRegistryGet(env, new URL("https://x.test/api/mapping-registry"), ADMIN)).json();
  assert.equal(afterDel.plu_aliases[0].active, 0);

  // Bulk import (desktop registry JSON / browser migration path)
  const imp = await callWrite(env, "import", "POST", {
    mode: "merge",
    registry: {
      defaults: { default_margin: 40 },
      categories: { Produce: { code: "PROD", description: "Produce", department: "1", food: "Y", random_weight: "Y", margin: 33 } },
      locations: { produce: { db_label: "Produce", copos_department: "1", copos_location: "COOL1", active: 1 } },
      plu_aliases: [{ canonical_key: CODE, alias_code: "ALT-77", alias_kind: "alt_code", active: 1 }],
      field_provenance: [{ entity_type: "product", entity_key: CODE, field_name: "cost", value: "1.00",
        source_system: "Barcode Inventory", source_ref: "manual", confidence: 1.0 }],
    },
  });
  assert.equal(imp.status, 200);
  const impData = await imp.json();
  assert.equal(impData.summary.categories, 2);
  assert.equal(impData.summary.locations, 1);
  assert.equal(impData.summary.aliases, 1);
  assert.equal(impData.summary.provenance, 2);
  assert.equal(impData.defaults.default_margin, 40);
  assert.ok(impData.summary && impData.summary.aliases >= 1);
});

test("registry unavailable before migration returns 503 rather than crashing", async () => {
  const env = setupEnv(false);
  const res = await handleRegistryGet(env, new URL("https://x.test/api/mapping-registry"), ADMIN);
  assert.equal(res.status, 503);
  const data = await res.json();
  assert.match(data.message || "", /migration 0025/);
  await assert.rejects(() => loadRegistry(env), /migration 0025/);
});

test("registry alias matching integrates with price sync, sell-by risk, count reconciliation and location export", () => {
  const registry = normalizeRegistry({
    defaults: { default_department: "1", default_units: "EA" },
    categories: { Produce: { code: "PROD", description: "Produce", department: "1", food: "Y", random_weight: "N", margin: 33, active: 1 } },
    locations: { produce: { db_slug: "produce", db_label: "Produce", copos_department: "1", copos_location: "COOL1", active: 1 } },
    plu_aliases: [
      { canonical_key: CODE, alias_code: "ALT-77", alias_kind: "alt_code", active: 1 },
      { canonical_key: "000000506670", alias_code: "50667", alias_kind: "plu", active: 1 },
    ],
    field_provenance: [],
  });
  assert.ok(aliasCandidates(CODE, registry).includes("ALT-77"));
  assert.ok(aliasCandidates("000000506670", registry).includes("50667"));
  const mapping = registryToMapping(registry);
  assert.equal(mapping.categories.Produce.code, "PROD");
  assert.equal(mapping.locations.produce.copos_location, "COOL1");

  const catalog = {
    databases: [{ slug: "produce", label: "Produce" }],
    products: [{
      db_slug: "produce", source_db: "Produce", source_slug: "produce", upc: CODE,
      title: "Test Apples", category: "Produce", size: "1 LB", srp: 2.00, cost: 1.00,
      quantity_on_hand: 10, shelf_stock: 4, back_stock: 6,
    }],
  };

  const price = scorePriceSync(catalog, [{
    code: "ALT-77", description: "Test Apples", unit_srp: 3.00, unit_cost: 1.50, active: "Y",
  }], { today: "2026-12-20", registry });
  assert.equal(price.summary.matched, 1);
  assert.equal(price.summary.mismatch_rows, 1);
  assert.equal(price.rows[0].upc, CODE);
  assert.equal(price.rows[0].copos_code, "ALT-77");

  const sell = scoreSellByRisk({
    products: catalog.products,
    coposItems: [{ code: "ALT-77", description: "Test Apples", sales_6mo: 180, active: "Y" }],
    spoilageRows: [{ upc: CODE, expiration_date: "2026-12-25", quantity: 10, thrown_away: 0,
      location: "shelf", entry_mode: "delivery" }],
    recentSales: {}, today: "2026-12-20", registry,
  });
  assert.equal(sell.summary.items_evaluated, 1);
  assert.equal(sell.rows[0].upc, CODE);
  assert.equal(sell.rows[0].sales_basis, "6mo");

  const rec = buildCountReconciliation([{ code: "ALT-77", quantity: 8 }], catalog, {
    month: "202612", registry, spoilageRows: [], reasons: {},
  });
  assert.equal(rec.entries[0].matched, true);
  assert.equal(rec.entries[0].upc, CODE);
  assert.equal(rec.entries[0].match_method, "alias");
  assert.equal(rec.entries[0].variance, -2);

  const exported = buildCoposExport(catalog, mapping, { databases: ["produce"] });
  assert.equal(exported.itemRows.length, 1);
  assert.equal(exported.itemRows[0].location, "COOL1");
  assert.equal(exported.categoryRows[0].code, "PROD");

  const countExport = buildCountExport(catalog, { month: "202612", dbSlugs: ["produce"] });
  assert.equal(countExport.summary.rows, 1);
  assert.ok(countExport.text.includes(CODE));
});

test("bridge web UI exposes Registry tab and SW caches registry.js", () => {
  const root = path.join(HERE, "..");
  const html = fs.readFileSync(path.join(root, "public/co-pos/bridge/index.html"), "utf8");
  const app = fs.readFileSync(path.join(root, "public/co-pos/bridge/app.js"), "utf8");
  const sw = fs.readFileSync(path.join(root, "public/sw.js"), "utf8");
  for (const id of ["tabRegistry", "registryPanel", "registrySummary", "registryRefreshBtn",
    "registryExportBtn", "registryImportFile", "migrateBrowserMappingBtn", "locSlug", "addLocationBtn",
    "registryLocationBody", "aliasCanonical", "addAliasBtn", "registryAliasBody",
    "provKey", "addProvenanceBtn", "registryProvenanceBody"]) {
    assert.ok(html.includes(`id="${id}"`), id);
  }
  for (const fn of ["loadSharedRegistry", "renderRegistry", "persistMappingCategory",
    "registryWrite", "applyRegistryResponse"]) {
    assert.ok(app.includes(`function ${fn}`), fn);
  }
  assert.match(sw, /const CACHE_NAME = "spoilage-tracker-shell-v[0-9]+"/);
  assert.ok(sw.includes("/co-pos/lib/registry.js"));
});
