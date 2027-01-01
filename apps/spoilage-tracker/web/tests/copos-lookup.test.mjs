// Read-only per-UPC CoPOS lookup + apply planning for "Populate from CoPOS…".
import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { handleBridgeLookup } from "../src/copos_lookup.js";
import { handleBridgeCatalog } from "../src/copos_bridge.js";
import { coposLookupCandidate, coposApplyPlan, lookupFieldSpecs, normalizeCoposItem } from "../public/co-pos/lib/plan.js";
import { permissionsFor } from "../src/util.js";

function makeD1() {
  const db = new DatabaseSync(":memory:");
  function wrap(sql) {
    const stmt = db.prepare(sql);
    const api = {
      _stmt: stmt, _params: [],
      bind(...args) {
        if (args.length > 100) throw new Error("D1_ERROR: too many SQL variables");
        api._params = args; return api;
      },
      async first() { const row = stmt.get(...api._params); return row ? { ...row } : null; },
      async all() { return { results: (stmt.all(...api._params) || []).map((r) => ({ ...r })) }; },
      async run() { const r = stmt.run(...api._params); return { success: true, meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) } }; },
    };
    return api;
  }
  return {
    prepare: wrap,
    async batch(stmts) { const out = []; for (const s of stmts) out.push(await s.run()); return out; },
    exec(sql) { db.exec(sql); },
  };
}

function seedEnv() {
  const DB = makeD1();
  const COPOS_DB = makeD1();
  DB.exec(`
    CREATE TABLE inventory_databases (
      slug TEXT PRIMARY KEY, label TEXT, sort_order INTEGER DEFAULT 0,
      created_at TEXT, updated_at TEXT, deleted INTEGER DEFAULT 0
    );
    CREATE TABLE inventory_categories (name TEXT, deleted INTEGER DEFAULT 0);
    CREATE TABLE inventory_products (
      db_slug TEXT, upc TEXT, title TEXT, brand TEXT, vendor TEXT, description TEXT,
      category TEXT, gpc_category TEXT, size TEXT, image_url TEXT, srp REAL, cost REAL,
      shelf_stock INTEGER DEFAULT 0, back_stock INTEGER DEFAULT 0, quantity_on_hand INTEGER DEFAULT 0,
      lookup_status TEXT, lookup_sources TEXT, rev INTEGER DEFAULT 0, updated_at TEXT,
      updated_by TEXT, created_at TEXT, field_updates TEXT DEFAULT '{}', deleted INTEGER DEFAULT 0
    );
  `);
  DB.exec(`
    INSERT INTO inventory_databases(slug,label,sort_order,created_at,updated_at,deleted) VALUES
      ('dairy','Dairy',0,'2026-12-01T00:00:00Z','2026-12-01T00:00:00Z',0),
      ('chips','Chips',1,'2026-12-01T00:00:00Z','2026-12-01T00:00:00Z',0),
      ('baking','Baking',2,'2026-12-01T00:00:00Z','2026-12-01T00:00:00Z',0);
    INSERT INTO inventory_categories(name,deleted) VALUES ('CHEESE',0), ('SNACKS',0), ('DAIRY',0);
    INSERT INTO inventory_products(db_slug,upc,title,brand,vendor,description,category,gpc_category,size,image_url,srp,cost,shelf_stock,back_stock,quantity_on_hand,lookup_status,lookup_sources,rev,updated_at,updated_by,created_at) VALUES
      ('dairy','012000161001','Cheerios Old','','','','','','', '',NULL,NULL,0,0,0,'not_found','copos',3,'2026-12-20T00:00:00Z','mgr1','2026-12-01T00:00:00Z'),
      ('dairy','012000161002','Existing Cookies','OldBrand','OldVendor','','SNACKS','','6 OZ','',3.99,2.10,3,2,5,'found','copos',7,'2026-12-20T00:00:00Z','mgr1','2026-12-01T00:00:00Z'),
      ('dairy','012000161888','Alt Local','','','','CHEESE','','', '',2.5,1.1,1,0,1,'not_found','audit',1,'2026-12-20T00:00:00Z','staff1','2026-12-01T00:00:00Z'),
      ('baking','000000050128','','','','','','','', '',NULL,NULL,1,0,1,'not_found','',1,'2026-12-20T00:00:00Z','mgr1','2026-12-01T00:00:00Z'),
      ('baking','000000050111','','','','','','','', '',NULL,NULL,1,0,1,'not_found','',1,'2026-12-20T00:00:00Z','mgr1','2026-12-01T00:00:00Z'),
      ('baking','000000000192','','','','','','','', '',NULL,NULL,1,0,1,'not_found','',1,'2026-12-20T00:00:00Z','mgr1','2026-12-01T00:00:00Z');
    CREATE TABLE copos_meta (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE copos_items (
      code TEXT PRIMARY KEY, description TEXT, category_code TEXT, brand_code TEXT,
      vendor_code TEXT, unit_srp REAL, unit_cost REAL, pack_size TEXT, qty_on_hand REAL,
      alt_code TEXT, active TEXT
    );
    CREATE TABLE copos_categories (
      code TEXT PRIMARY KEY, description TEXT, food_item TEXT, random_weight TEXT, margin REAL
    );
  `);
  // NOTE: DB is separate from COPOS_DB; seed CoPOS tables on COPOS_DB below.
  return { env: { DB, COPOS_DB }, DB, COPOS_DB };
}

function seedCopos(COPOS_DB) {
  COPOS_DB.exec(`
    CREATE TABLE copos_items (
      code TEXT PRIMARY KEY, description TEXT, category_code TEXT, brand_code TEXT,
      vendor_code TEXT, unit_srp REAL, unit_cost REAL, pack_size TEXT, qty_on_hand REAL,
      alt_code TEXT, active TEXT
    );
    CREATE TABLE copos_categories (
      code TEXT PRIMARY KEY, description TEXT, food_item TEXT, random_weight TEXT, margin REAL
    );
    INSERT INTO copos_categories(code,description,food_item,random_weight,margin) VALUES
      ('CHEESE','Cheese','Y','N',33), ('SNACKS','Snacks','Y','N',33), ('19','Seasonal Produce','Y','Y',20);
    INSERT INTO copos_items(code,description,category_code,brand_code,vendor_code,unit_srp,unit_cost,pack_size,qty_on_hand,alt_code,active) VALUES
      ('012000161001','Cheerios Original','CHEESE','General Mills','VEND1',5.99,3.25,'12 OZ',9,'','Y'),
      ('012000161002','Cookies Deluxe','SNACKS','NewBrand','NewVendor',4.49,2.50,'10 OZ',8,'','Y'),
      ('012000161777','Alt CoPOS Item','CHEESE','AltBrand','AltVendor',3.49,1.75,'8 OZ',4,'012000161888','Y'),
      ('012000161999','Only CoPOS Item','19','Brand X','VENDX',6.99,4.00,'1 CT',2,'','Y'),
      ('50128','POTATO SALAD','CHEESE','Kitchen','VEND1',5.49,2.50,'8 OZ',3,'','Y'),
      ('50111','TURKEY & BRIE SANDWICH','SNACKS','Deli','VEND2',6.99,3.50,'1 EA',2,'','Y'),
      ('192','LAST THREE PLU','CHEESE','Brand Y','VEND1',1.99,0.90,'1 EA',1,'','Y');
  `);
}

const ADMIN = { id: 1, username: "admin1", display_name: "Admin One", role: "admin", via: "session", permissions: permissionsFor("admin") };
function restrictedManager(aisles) {
  return {
    id: 2, username: "mgr1", display_name: "Manager One", role: "manager", via: "session",
    aisles_restricted: true, aisle_accesses: aisles, permissions: permissionsFor("manager"),
  };
}

test("coposLookupCandidate + coposApplyPlan reuse FIELD_SPECS and fill/overwrite rules incl qty split", () => {
  const specs = lookupFieldSpecs();
  assert.deepEqual(specs.map((f) => f.key), ["title", "brand", "vendor", "category", "size", "srp", "cost", "qty_on_hand"]);
  assert.equal(specs.find((f) => f.key === "srp").spec_key, "price");
  assert.equal(specs.find((f) => f.key === "qty_on_hand").optional_default_off, true);
  const it = normalizeCoposItem({
    code: "012000161002", description: "Cookies Deluxe", category_code: "SNACKS",
    brand_code: "NewBrand", vendor_code: "NewVendor", pack_size: "10 OZ",
    unit_srp: 4.49, unit_cost: 2.5, qty_on_hand: 8,
  });
  const local = {
    upc: "012000161002", title: "Existing Cookies", brand: "OldBrand", vendor: "",
    category: "", size: "6 OZ", srp: 3.99, cost: null, quantity_on_hand: 5,
    shelf_stock: 3, back_stock: 2, rev: 7,
  };
  const cand = coposLookupCandidate(it, local, {
    mapping: { categories: { SNACKS: { code: "SNACKS" } } },
    categories: ["CHEESE", "SNACKS"],
  });
  assert.equal(cand.candidates.title.has_current, true);
  assert.equal(cand.candidates.title.differs, true);
  assert.equal(cand.candidates.vendor.has_current, false);
  assert.equal(cand.candidates.vendor.has_copos, true);
  assert.equal(cand.candidates.category.has_copos, true);
  assert.equal(cand.candidates.category.copos, "SNACKS");
  assert.equal(cand.candidates.category_unmapped, undefined);
  assert.equal(cand.category_unmapped, false);
  // Fill empty fields only: blank vendor/category + qty if checked; existing title/brand kept.
  const fill = coposApplyPlan({ local, candidates: cand.candidates }, {
    title: { checked: true, mode: "fill" },
    vendor: { checked: true, mode: "fill" },
    category: { checked: true, mode: "fill" },
    brand: { checked: true, mode: "keep" },
    qty_on_hand: { checked: true, mode: "overwrite" },
    srp: { checked: false, mode: "overwrite" },
  });
  assert.equal(fill.ok, true);
  assert.equal(fill.fields.title, undefined, "existing title preserved in fill mode");
  assert.equal(fill.fields.vendor, "NewVendor");
  assert.equal(fill.fields.category, "SNACKS");
  assert.equal(fill.fields.quantity_on_hand, 8);
  assert.equal(fill.fields.shelf_stock, 6);
  assert.equal(fill.fields.back_stock, 2, "back stock split preserved");
  assert.equal(fill.base_fields.quantity_on_hand, 5);
  assert.equal(fill.base_fields.shelf_stock, 3);
  assert.equal(fill.base_fields.back_stock, 2);
  // Overwrite existing title + srp; no changes -> error.
  const over = coposApplyPlan({ local, candidates: cand.candidates }, {
    title: { checked: true, mode: "overwrite" },
    srp: { checked: true, mode: "overwrite" },
  });
  assert.equal(over.ok, true);
  assert.equal(over.fields.title, "Cookies Deluxe");
  assert.equal(over.fields.srp, 4.49);
  assert.equal(over.base_fields.title, "Existing Cookies");
  assert.equal(over.base_fields.srp, 3.99);
  const none = coposApplyPlan({ local, candidates: cand.candidates }, {
    title: { checked: true, mode: "fill" },
    brand: { checked: true, mode: "fill" }, // existing value => skipped
  });
  assert.equal(none.ok, false);
  assert.match(none.error, /No checked fields would change/);
  const noLocal = coposApplyPlan({ local: null, candidates: cand.candidates }, {});
  assert.equal(noLocal.ok, false);
  assert.match(noLocal.error, /not in the target inventory database/);
});

test("zero-padded PLU UPCs cross-check CoPOS code/alt_code by last 3-6 digits", async () => {
  const { env, COPOS_DB } = seedEnv();
  seedCopos(COPOS_DB);
  const url = new URL("https://example.test/api/copos/bridge/lookup?upc=000000050128&db=baking");
  const res = await handleBridgeLookup(new Request(url.href), env, url, ADMIN, "GET");
  assert.equal(res.status, 200);
  const data = await res.json();
  const it = data.items[0];
  assert.equal(it.status, "matched");
  assert.equal(it.match_method, "plu_suffix");
  assert.equal(it.upc, "000000050128");
  assert.equal(it.copos.item_code, "50128");
  assert.equal(it.candidates.title.copos, "POTATO SALAD");
  assert.equal(it.candidates.qty_on_hand.copos, 3);

  const url2 = new URL("https://example.test/api/copos/bridge/lookup");
  const body = {
    db: "baking",
    items: [{ upc: "000000050111" }, { upc: "000000000192" }, { upc: "012000161001", db: "dairy" }],
  };
  const res2 = await handleBridgeLookup(new Request(url2.href, { method: "POST", body: JSON.stringify(body), headers: { "content-type": "application/json" } }), env, url2, ADMIN, "POST");
  assert.equal(res2.status, 200);
  const data2 = await res2.json();
  const byInput = new Map(data2.items.map((x) => [x.input_upc, x]));
  const five = byInput.get("000000050111");
  assert.equal(five.match_method, "plu_suffix");
  assert.equal(five.copos.item_code, "50111");
  assert.equal(five.status, "matched");
  const three = byInput.get("000000000192");
  assert.equal(three.match_method, "plu_suffix");
  assert.equal(three.copos.item_code, "192");
  assert.equal(three.status, "matched");
  assert.equal(byInput.get("012000161001").match_method, "code");
});

test("zero-padded PLU UPCs cross-check CoPOS code/alt_code by PLU reference", async () => {
  const { env, DB, COPOS_DB } = seedEnv();
  seedCopos(COPOS_DB);
  DB.exec(`
    INSERT INTO inventory_products(db_slug,upc,title,brand,vendor,description,category,gpc_category,size,image_url,srp,cost,shelf_stock,back_stock,quantity_on_hand,lookup_status,lookup_sources,rev,updated_at,updated_by,created_at) VALUES
      ('baking','000000800235','','','','','','','', '',NULL,NULL,1,0,1,'not_found','',1,'2026-12-20T00:00:00Z','mgr1','2026-12-01T00:00:00Z'),
      ('baking','000000506670','','','','','','','', '',NULL,NULL,1,0,1,'not_found','',1,'2026-12-20T00:00:00Z','mgr1','2026-12-01T00:00:00Z');
  `);
  COPOS_DB.exec(`
    INSERT INTO copos_items(code,description,category_code,brand_code,vendor_code,unit_srp,unit_cost,pack_size,qty_on_hand,alt_code,active) VALUES
      ('80023','GEORGES MILL MILLSTONE WASH RIND','CHEESE','Georges Mill','VEND1',7.99,4.50,'1 EA',2,'','Y'),
      ('50667','APRICOT RESERVES','CHEESE','Kitchen','VEND2',8.49,4.25,'8 OZ',1,'','Y');
  `);
  for (const [upc, plu, desc] of [
    ["000000800235", "80023", "GEORGES MILL MILLSTONE WASH RIND"],
    ["000000506670", "50667", "APRICOT RESERVES"],
  ]) {
    const url = new URL(`https://example.test/api/copos/bridge/lookup?upc=${upc}&db=baking`);
    const res = await handleBridgeLookup(new Request(url.href), env, url, ADMIN, "GET");
    assert.equal(res.status, 200);
    const data = await res.json();
    const it = data.items[0];
    assert.equal(it.status, "matched");
    assert.equal(it.match_method, "plu_suffix");
    assert.equal(it.copos.item_code, plu);
    assert.equal(it.candidates.title.copos, desc);
  }
});

test("Bridge lookup endpoint returns CoPOS candidates + current inventory values, alt/UPC matching, warnings, permission checks", async () => {
  const { env, COPOS_DB } = seedEnv();
  seedCopos(COPOS_DB);
  // GET single: matched, empty local fields show as fill candidates.
  const url1 = new URL("https://example.test/api/copos/bridge/lookup?upc=012000161001&db=dairy");
  const res1 = await handleBridgeLookup(new Request(url1.href), env, url1, ADMIN, "GET");
  assert.equal(res1.status, 200);
  const data1 = await res1.json();
  assert.equal(data1.ok, true);
  assert.equal(data1.source, "copos-tracker-db");
  assert.equal(data1.fields.length, 8);
  assert.equal(data1.items.length, 1);
  const it1 = data1.items[0];
  assert.equal(it1.status, "matched");
  assert.equal(it1.upc, "012000161001");
  assert.equal(it1.db_slug, "dairy");
  assert.equal(it1.db_label, "Dairy");
  assert.equal(it1.match_method, "code");
  assert.equal(it1.candidates.title.current, "Cheerios Old");
  assert.equal(it1.candidates.title.copos, "Cheerios Original");
  assert.equal(it1.candidates.title.has_current, true);
  assert.equal(it1.candidates.vendor.has_current, false);
  assert.equal(it1.candidates.vendor.copos, "VEND1");
  assert.equal(it1.candidates.category.copos, "CHEESE");
  assert.equal(it1.candidates.srp.copos, 5.99);
  assert.equal(it1.candidates.qty_on_hand.copos, 9);
  assert.equal(it1.candidates.qty_on_hand.has_current, false, "zero qty is fillable");
  assert.equal(it1.local.rev, 3);
  assert.equal(it1.local.shelf_stock, 0);
  assert.equal(data1.counts.matched, 1);

  // POST list: existing conflict, alt-code match, not-in-inventory, unmapped category, not-in-CoPOS, no-db.
  const body = {
    db: "dairy",
    items: [
      { upc: "012000161002" },
      { upc: "012000161888" },
      { upc: "012000161999" },
      { upc: "555555555555" },
      { upc: "012000161001", db: "" },
    ],
  };
  const url2 = new URL("https://example.test/api/copos/bridge/lookup");
  const res2 = await handleBridgeLookup(new Request(url2.href, { method: "POST", body: JSON.stringify(body), headers: { "content-type": "application/json" } }), env, url2, ADMIN, "POST");
  assert.equal(res2.status, 200);
  const data2 = await res2.json();
  assert.equal(data2.items.length, 5);
  const byInput = new Map(data2.items.map((x) => [x.input_upc, x]));
  const second = byInput.get("012000161002");
  assert.equal(second.status, "matched");
  assert.equal(second.candidates.brand.current, "OldBrand");
  assert.equal(second.candidates.brand.copos, "NewBrand");
  assert.equal(second.candidates.brand.differs, true);
  assert.equal(second.candidates.vendor.has_current, true);
  assert.equal(second.candidates.vendor.differs, true);
  assert.equal(second.local.shelf_stock, 3);
  const alt = byInput.get("012000161888");
  assert.equal(alt.status, "matched");
  assert.equal(alt.match_method, "alt_code");
  assert.equal(alt.copos.item_code, "012000161777");
  assert.equal(alt.candidates.title.copos, "Alt CoPOS Item");
  const onlyCopos = byInput.get("012000161999");
  assert.equal(onlyCopos.status, "not_in_inventory");
  assert.equal(onlyCopos.local, null);
  assert.equal(onlyCopos.category_unmapped, true);
  assert.equal(onlyCopos.candidates.category.has_copos, false, "unmapped CoPOS category not offered");
  assert.ok(onlyCopos.warnings.some((w) => /not mapped to a preset inventory category/.test(w)));
  assert.ok(onlyCopos.warnings.some((w) => /not found in Dairy/.test(w)));
  const notCopos = byInput.get("555555555555");
  assert.equal(notCopos.status, "missing");
  assert.equal(notCopos.copos, null);
  const noDb = byInput.get("012000161001");
  assert.equal(noDb.status, "matched", "blank per-item db falls back to request default db");
  assert.equal(noDb.db_slug, "dairy");
  assert.equal(noDb.local.rev, 3);
  assert.equal(data2.counts.requested, 5);
  assert.equal(data2.counts.matched, 3);
  assert.equal(data2.counts.not_in_inventory, 1);
  assert.equal(data2.counts.not_in_copos, 0);
  assert.equal(data2.counts.missing, 1);

  // Permission: restricted manager without dairy read/write gets 403; with read gets 200; unknown db 400.
  const mgrNone = restrictedManager({ chips: "read" });
  const resDenied = await handleBridgeLookup(new Request(url1.href), env, url1, mgrNone, "GET");
  assert.equal(resDenied.status, 403);
  assert.match((await resDenied.json()).message, /read access/i);
  const mgrRead = restrictedManager({ dairy: "read" });
  const resRead = await handleBridgeLookup(new Request(url1.href), env, url1, mgrRead, "GET");
  assert.equal(resRead.status, 200);
  const badUrl = new URL("https://example.test/api/copos/bridge/lookup?upc=012000161001&db=missing");
  const resBad = await handleBridgeLookup(new Request(badUrl.href), env, badUrl, ADMIN, "GET");
  assert.equal(resBad.status, 400);
  const emptyUrl = new URL("https://example.test/api/copos/bridge/lookup");
  const resEmpty = await handleBridgeLookup(new Request(emptyUrl.href, { method: "POST", body: "{}", headers: { "content-type": "application/json" } }), env, emptyUrl, ADMIN, "POST");
  assert.equal(resEmpty.status, 400);

  // Large batch (> D1's 100 bound-parameter limit for the OR query) must stay
  // under the chunk limit and return every requested item.
  const many = Array.from({ length: 80 }, (_, i) => ({
    upc: `99900000${String(i).padStart(4, "0")}`, db: "dairy",
  }));
  const resMany = await handleBridgeLookup(
    new Request(url2.href, { method: "POST", body: JSON.stringify({ db: "dairy", items: many }), headers: { "content-type": "application/json" } }),
    env, url2, ADMIN, "POST");
  assert.equal(resMany.status, 200);
  const dataMany = await resMany.json();
  assert.equal(dataMany.items.length, 80);
  assert.equal(dataMany.counts.requested, 80);
});


test("bridge catalog attaches spoilage-derived expiry_days for CoPOS export", async () => {
  const { env, DB } = seedEnv();
  DB.exec(`
    CREATE TABLE expirations (
      id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT, expiration_date TEXT, recorded_at TEXT,
      entry_mode TEXT DEFAULT 'delivery', deleted_at TEXT DEFAULT ''
    );
    INSERT INTO expirations(upc,expiration_date,recorded_at,entry_mode) VALUES
      ('012000161001','2026-01-15','2026-01-01T09:00:00Z','delivery'),
      ('012000161001','9999-12-31','2026-12-31T09:00:00Z','spoilage');
  `);
  const res = await handleBridgeCatalog(env);
  assert.equal(res.status, 200);
  const catalog = await res.json();
  const product = catalog.products.find((p) => p.upc === "012000161001");
  assert.equal(product.expiry_days, 14);
  assert.equal(catalog.products.find((p) => p.upc === "012000161002").expiry_days, null);
});
