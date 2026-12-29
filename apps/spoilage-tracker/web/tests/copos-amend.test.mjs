import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";

import { ITEM_KEYS, PRICING_COLUMNS, MOVEMENT_COLUMNS, writeTableText } from "../public/co-pos/lib/format.js";
import {
  AMEND_GROUPS, amendCodeCandidates, amendSourceRows, sanitizeAmendRows, buildAmendEntries, selectedAmendFields,
} from "../public/co-pos/lib/amend.js";
import {
  handleBridgeAmendPreview, handleBridgeAmendBackup, handleBridgeAmendApply,
  handleBridgeAmendFinalize, handleBridgeAmendBackups, handleBridgeAmendRestore,
} from "../src/copos_amend.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));

function makeD1() {
  const db = new DatabaseSync(":memory:");
  const fake = {
    prepare(sql) {
      const stmt = db.prepare(sql);
      const api = {
        _p: [],
        bind(...args) { api._p = args; return api; },
        async first() { const r = stmt.get(...api._p); return r ? { ...r } : null; },
        async all() { return { results: (stmt.all(...api._p) || []).map((r) => ({ ...r })) }; },
        async run() {
          const r = stmt.run(...api._p);
          return { success: true, meta: { changes: Number(r.changes || 0), last_row_id: Number(r.lastInsertRowid || 0) } };
        },
      };
      return api;
    },
    async batch(stmts) { const out = []; for (const s of stmts) out.push(await s.run()); return out; },
    exec(sql) { db.exec(sql); }, _db: db,
  };
  return fake;
}

function makeEnv() {
  const d1 = makeD1();
  const numericCols = new Set(["unit_cost", "margin", "unit_srp", "case_cost", "case_retail", "qty_case",
    "single_item_price", "member_price", "bottle_deposit", "tare_weight", "expiry_days", "qty_received",
    "sale_price", "sale_cost", "member_sale_price", "qty_on_hand", "reorder_level", "ideal_level", "sales_6mo"]);
  const cols = ITEM_KEYS.map((k) => {
    if (k === "code") return '"code" TEXT PRIMARY KEY';
    if (k === "item_int") return '"item_int" INTEGER';
    if (numericCols.has(k)) return `"${k}" REAL`;
    return `"${k}" TEXT DEFAULT ''`;
  });
  d1.exec(`
    CREATE TABLE copos_items (${cols.join(", ")}, created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '', rev INTEGER DEFAULT 0);
    CREATE TABLE copos_meta (key TEXT PRIMARY KEY, value TEXT);
    INSERT INTO copos_meta(key, value) VALUES ('rev', '7');
    CREATE TABLE activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, actor TEXT, actor_role TEXT, device TEXT, action TEXT, db_slug TEXT, target TEXT, detail TEXT);
  `);
  d1.exec(fs.readFileSync(path.join(HERE, "../migrations/0018_copos_amend_backups.sql"), "utf8"));
  d1.exec(`
    INSERT INTO copos_items(code, description, unit_cost, unit_srp, qty_on_hand, active, item_int, rev, sales_6mo)
    VALUES('012000161001', 'Cheerios', 3.25, 5.99, 10, 'Y', 101, 3, 42),
          ('036000291452', 'Milk', 2.50, 4.99, 5, 'Y', 102, 2, 7);
  `);
  return { COPOS_DB: d1, DB: d1, STORE_TZ: "America/New_York", _d1: d1 };
}

const ADMIN = {
  username: "admin", display_name: "Admin", role: "admin",
  permissions: { canWriteInventory: true, canDeleteInventory: true, canManageDatabases: true, canRead: true },
};
const READONLY = { username: "ro", display_name: "RO", role: "staff", permissions: { canRead: true, canInventory: true } };

function req(body) {
  return new Request("https://x.test/api/copos/bridge/amend/test", {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
}

test("amend candidate cross-check translates zero-padded PLU UPCs", () => {
  const candidates = amendCodeCandidates("000000050128");
  assert.ok(candidates.includes("000000050128"));
  assert.ok(candidates.includes("50128"));
  assert.ok(candidates.includes("128"));
  assert.ok(candidates.includes(".50128"));
  const plain = amendCodeCandidates("012000161001");
  assert.equal(plain.includes("50128"), false, "normal GTINs do not get suffix fallbacks");
  const target = [{ code: "50128", description: "POTATO SALAD", unit_srp: 4.99 }];
  const plan = buildAmendEntries("items", [{ code: "000000050128", fields: { unit_srp: 5.49 } }], target, { groups: ["pricing"] });
  assert.equal(plan.counts.update, 1);
  assert.equal(plan.entries[0].target_code, "50128");
  assert.equal(plan.entries[0].status, "update");
  // Scale-style zero-padded barcodes strip the trailing digit to find the PLU.
  const dropCandidates = amendCodeCandidates("000000800235");
  assert.ok(dropCandidates.includes("80023"));
  assert.ok(dropCandidates.includes(".80023"));
  assert.ok(amendCodeCandidates("000000506670").includes("50667"));
  const dropTarget = [
    { code: "80023", description: "GEORGES MILL MILLSTONE WASH RIND", unit_srp: 6.99 },
    { code: "50667", description: "APRICOT RESERVES", unit_srp: 8.49 },
  ];
  const dropPlan = buildAmendEntries("items", [
    { code: "000000800235", fields: { unit_srp: 7.99 } },
    { code: "000000506670", fields: { unit_srp: 8.99 } },
  ], dropTarget, { groups: ["pricing"] });
  assert.equal(dropPlan.counts.update, 2);
  assert.deepEqual(dropPlan.entries.map((e) => e.target_code).sort(), ["50667", "80023"]);
});

test("amend source rows parse pricing/movement/items and preserve blanks", () => {
  assert.deepEqual(selectedAmendFields("pricing"), AMEND_GROUPS.pricing);
  const pricingRows = amendSourceRows("pricing", [{
    code: "012000161001", description: "Cheerios", unit_cost: 3.5, unit_srp: 6.49,
    qty_case: 12, case_cost: null, case_retail: null,
  }]);
  assert.deepEqual(pricingRows, [{ code: "012000161001", fields: { unit_cost: 3.5, unit_srp: 6.49, qty_case: 12 } }]);

  const movementRows = amendSourceRows("movement", [{
    code: "012000161001", sold_6mo: 99, date_last_sold: "12/20/2026", date_added: "12/16/2026",
  }]);
  assert.deepEqual(movementRows[0].fields, { sales_6mo: 99, date_last_sold: "2026-12-20", date_added: "2026-12-16" });

  // Blank booleans in an item template must not overwrite existing flags.
  const rawItem = Object.fromEntries(ITEM_KEYS.map((k) => [k, ""]));
  rawItem.code = "012000161001";
  rawItem.description = "Cheerios";
  rawItem.unit_srp = "6.99";
  rawItem.active = "";
  rawItem.taxable = "";
  const itemRows = amendSourceRows("items", [rawItem]);
  assert.equal(itemRows[0].fields.description, "Cheerios");
  assert.equal(itemRows[0].fields.unit_srp, 6.99);
  assert.equal("active" in itemRows[0].fields, false);
  assert.equal("taxable" in itemRows[0].fields, false);
  // Sanitizing client rows drops unknown / blank values.
  const clean = sanitizeAmendRows("pricing", [{ code: " 012000161001 ", fields: { unit_srp: "7.25", bogus: 1, description: "" } }]);
  assert.deepEqual(clean, [{ code: "012000161001", fields: { unit_srp: 7.25 } }]);
});

test("amend preview/backup/apply/finalize/list/restore round-trip", async () => {
  const env = makeEnv();
  const rows = [{ code: "012000161001", fields: { unit_cost: 3.5, unit_srp: 6.49, qty_case: 12 } }];
  let res = await handleBridgeAmendPreview(req({ kind: "pricing", rows, groups: ["pricing"] }), env, ADMIN);
  assert.equal(res.status, 200);
  let data = await res.json();
  assert.equal(data.counts.update, 1);
  assert.equal(data.counts.changed_fields, 3);
  assert.equal(data.entries[0].target_code, "012000161001");
  assert.equal(data.entries[0].base_rev, 3);
  const exp = [{ source_code: "012000161001", status: "update", target_code: "012000161001", base_rev: 3 }];

  res = await handleBridgeAmendBackup(req({ kind: "pricing", source_file: "IPTMP001.TXT", groups: ["pricing"], update_codes: ["012000161001"], create_codes: [] }), env, ADMIN);
  assert.equal(res.status, 200);
  const backup = await res.json();
  assert.ok(backup.backup_id.startsWith("amend-"));
  assert.equal(backup.update_count, 1);

  // Stale expected rev must refuse with 409 and leave the row untouched.
  res = await handleBridgeAmendApply(req({
    backup_id: backup.backup_id, kind: "pricing", rows, groups: ["pricing"], allow_new: false,
    expected: [{ ...exp[0], base_rev: 999 }],
  }), env, ADMIN);
  assert.equal(res.status, 409);
  const before = await env.COPOS_DB.prepare("SELECT unit_cost, unit_srp, qty_case, rev FROM copos_items WHERE code='012000161001'").first();
  assert.equal(before.unit_cost, 3.25);
  assert.equal(before.unit_srp, 5.99);
  assert.equal(before.rev, 3);

  res = await handleBridgeAmendApply(req({
    backup_id: backup.backup_id, kind: "pricing", rows, groups: ["pricing"], allow_new: false, expected: exp,
  }), env, ADMIN);
  assert.equal(res.status, 200);
  data = await res.json();
  assert.equal(data.updated, 1);
  const after = await env.COPOS_DB.prepare("SELECT unit_cost, unit_srp, qty_case, rev FROM copos_items WHERE code='012000161001'").first();
  assert.equal(after.unit_cost, 3.5);
  assert.equal(after.unit_srp, 6.49);
  assert.equal(after.qty_case, 12);
  assert.ok(after.rev > 3);

  res = await handleBridgeAmendFinalize(req({ backup_id: backup.backup_id, summary: { updated: 1, added: 0 } }), env, ADMIN);
  assert.equal(res.status, 200);
  res = await handleBridgeAmendBackups(env);
  data = await res.json();
  assert.equal(data.backups.length, 1);
  assert.equal(data.backups[0].status, "applied");
  assert.equal(data.backups[0].summary.updated, 1);

  // Restore requires admin.
  res = await handleBridgeAmendRestore(req({ backup_id: backup.backup_id }), env, READONLY);
  assert.equal(res.status, 403);
  res = await handleBridgeAmendRestore(req({ backup_id: backup.backup_id }), env, ADMIN);
  assert.equal(res.status, 200);
  data = await res.json();
  assert.equal(data.restored_rows, 1);
  const safetyId = data.safety_backup_id;
  assert.ok(safetyId);
  const restored = await env.COPOS_DB.prepare("SELECT unit_cost, unit_srp, qty_case FROM copos_items WHERE code='012000161001'").first();
  assert.equal(restored.unit_cost, 3.25);
  assert.equal(restored.unit_srp, 5.99);
  assert.equal(restored.qty_case, null);
  res = await handleBridgeAmendBackups(env);
  data = await res.json();
  assert.ok(data.backups.some((b) => b.id === backup.backup_id && b.status === "restored"));
  assert.ok(data.backups.some((b) => b.event === "pre-restore" && b.id === safetyId));
});

test("amend can create new items only when allowed and restore removes them", async () => {
  const env = makeEnv();
  const rows = [{
    code: "099999999999",
    fields: { description: "New CoPOS Item", unit_srp: 7.99, unit_cost: 3.0, active: "Y", food_item: "Y" },
  }];
  let res = await handleBridgeAmendPreview(req({ kind: "items", rows, groups: ["product", "pricing"], allow_new: false }), env, ADMIN);
  let data = await res.json();
  assert.equal(data.counts.new, 1);
  assert.equal(data.entries[0].status, "new");

  res = await handleBridgeAmendBackup(req({ kind: "items", source_file: "ITEMS001.TXT", groups: ["product", "pricing"], update_codes: [], create_codes: ["099999999999"] }), env, ADMIN);
  const backup = await res.json();
  assert.equal(backup.create_count, 1);
  res = await handleBridgeAmendApply(req({
    backup_id: backup.backup_id, kind: "items", rows, groups: ["product", "pricing"], allow_new: true,
    expected: [{ source_code: "099999999999", status: "new", target_code: "099999999999", base_rev: null }],
  }), env, ADMIN);
  assert.equal(res.status, 200);
  data = await res.json();
  assert.equal(data.added, 1);
  const created = await env.COPOS_DB.prepare("SELECT code, description, unit_srp, active FROM copos_items WHERE code='099999999999'").first();
  assert.equal(created.description, "New CoPOS Item");
  assert.equal(created.unit_srp, 7.99);
  assert.equal(created.active, "Y");
  await handleBridgeAmendFinalize(req({ backup_id: backup.backup_id, summary: { updated: 0, added: 1 } }), env, ADMIN);

  res = await handleBridgeAmendRestore(req({ backup_id: backup.backup_id }), env, ADMIN);
  assert.equal(res.status, 200);
  data = await res.json();
  assert.equal(data.removed_rows, 1);
  const gone = await env.COPOS_DB.prepare("SELECT code FROM copos_items WHERE code='099999999999'").first();
  assert.equal(gone, null);
});

test("amend API enforces write permissions and validates kind", async () => {
  const env = makeEnv();
  let res = await handleBridgeAmendBackup(req({ kind: "pricing", update_codes: ["012000161001"], create_codes: [] }), env, READONLY);
  assert.equal(res.status, 403);
  res = await handleBridgeAmendApply(req({ backup_id: "x", kind: "pricing", rows: [] }), env, READONLY);
  assert.equal(res.status, 403);
  res = await handleBridgeAmendPreview(req({ kind: "tlog", rows: [{ code: "012000161001", fields: {} }] }), env, ADMIN);
  assert.equal(res.status, 400);
});
