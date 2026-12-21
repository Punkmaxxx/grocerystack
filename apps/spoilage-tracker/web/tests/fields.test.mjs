import test from "node:test";
import assert from "node:assert/strict";

import {
  normalizeFieldValue, valuesEqual, parseFieldMeta, mergeFieldMeta,
  changedUpdateFields, detectFieldConflicts, otherFieldNotices, fieldLabel,
} from "../src/fields.js";

test("normalizeFieldValue / valuesEqual handle prices, quantities and text", () => {
  assert.equal(normalizeFieldValue("srp", " 2.50 "), 2.5);
  assert.equal(normalizeFieldValue("srp", ""), null);
  assert.equal(normalizeFieldValue("srp", null), null);
  assert.equal(normalizeFieldValue("shelf_stock", " 12 "), 12);
  assert.equal(normalizeFieldValue("quantity_on_hand", " 12 "), 12);
  assert.equal(normalizeFieldValue("title", "  Chips  "), "Chips");
  assert.equal(valuesEqual("srp", null, ""), true);
  assert.equal(valuesEqual("srp", 2.5, "2.50"), true);
  assert.equal(valuesEqual("srp", 2.5, 2.75), false);
  assert.equal(valuesEqual("quantity_on_hand", 5, "5"), true);
  assert.equal(valuesEqual("quantity_on_hand", 5, 6), false);
  assert.equal(valuesEqual("back_stock", 2, "2"), true);
  assert.equal(valuesEqual("title", "Chips", " Chips "), true);
  assert.equal(valuesEqual("title", "Chips", "Crackers"), false);
  assert.equal(valuesEqual("expiration_date", "2026-01-02", "2026-01-02"), true);
  assert.equal(fieldLabel("quantity_on_hand"), "Quantity on hand");
  assert.equal(fieldLabel("vendor"), "Vendor");
  assert.equal(fieldLabel("srp"), "SRP");
  assert.equal(fieldLabel("cost"), "Cost");
  assert.equal(fieldLabel("shelf_stock"), "Shelf stock");
  assert.equal(fieldLabel("brand"), "Brand");
  assert.equal(fieldLabel("expiration_date"), "Expiration date");
  assert.equal(normalizeFieldValue("discontinued", "yes"), 1);
  assert.equal(normalizeFieldValue("discontinued", "0"), 0);
  assert.equal(normalizeFieldValue("discontinued", true), 1);
  assert.equal(valuesEqual("discontinued", 0, "false"), true);
  assert.equal(valuesEqual("discontinued", 0, 1), false);
  assert.equal(fieldLabel("discontinued"), "Discontinued");
  assert.equal(normalizeFieldValue("manually_populated", "yes"), 1);
  assert.equal(normalizeFieldValue("manually_populated", "0"), 0);
  assert.equal(valuesEqual("manually_populated", 0, "false"), true);
  assert.equal(valuesEqual("manually_populated", 0, 1), false);
  assert.equal(fieldLabel("manually_populated"), "Manually populated");
});

test("parseFieldMeta tolerates missing/invalid JSON and non-objects", () => {
  assert.deepEqual(parseFieldMeta(undefined), {});
  assert.deepEqual(parseFieldMeta(""), {});
  assert.deepEqual(parseFieldMeta("not json"), {});
  assert.deepEqual(parseFieldMeta("[1,2]"), {});
  assert.deepEqual(parseFieldMeta('{"title":{"by":"A"}}'), { title: { by: "A" } });
  assert.deepEqual(parseFieldMeta({ title: { by: "B" } }), { title: { by: "B" } });
});

test("changedUpdateFields only lists fields whose values actually changed", () => {
  const existing = {
    title: "Old", brand: "Brand", quantity_on_hand: 5, shelf_stock: 5,
    back_stock: 0, srp: 2.5, cost: null, updated_at: "t0",
  };
  const updates = {
    title: " Old ", brand: "New Brand", quantity_on_hand: "5",
    shelf_stock: "5", back_stock: "", srp: "2.50", cost: "",
    updated_at: "t1", rev: 9,
  };
  assert.deepEqual(changedUpdateFields(existing, updates), ["brand"]);
});

test("mergeFieldMeta stamps changed fields and preserves other metadata", () => {
  const prior = JSON.stringify({ brand: { by: "Ira", at: "t0", rev: 3 } });
  const merged = JSON.parse(mergeFieldMeta(prior, ["title", "quantity_on_hand"],
    "Zack", "2026-01-01T00:00:00Z", 7));
  assert.deepEqual(merged.brand, { by: "Ira", at: "t0", rev: 3 });
  assert.deepEqual(merged.title, { by: "Zack", at: "2026-01-01T00:00:00Z", rev: 7 });
  assert.deepEqual(merged.quantity_on_hand,
    { by: "Zack", at: "2026-01-01T00:00:00Z", rev: 7 });
  assert.deepEqual(JSON.parse(mergeFieldMeta("{}", [], "Zack", "t", 8)), {});
});

test("detectFieldConflicts flags only same-field edits changed since baseline", () => {
  const existing = {
    title: "Theirs Changed", brand: "Brand Old", quantity_on_hand: 8,
    srp: 3.5, shelf_stock: 8, back_stock: 0, updated_by: "Ira", updated_at: "t5",
  };
  const meta = {
    title: { by: "Boone", at: "t4", rev: 6 },
    brand: { by: "Ira", at: "t2", rev: 2 },
  };
  // User edited brand and quantity: only quantity changed elsewhere.
  let conflicts = detectFieldConflicts({
    updates: { brand: "Brand New", quantity_on_hand: 9 },
    baseFields: { brand: "Brand Old", quantity_on_hand: 5 },
    existing, meta,
  });
  assert.equal(conflicts.length, 1);
  assert.equal(conflicts[0].field, "quantity_on_hand");
  assert.equal(conflicts[0].label, "Quantity on hand");
  assert.equal(conflicts[0].base_value, 5);
  assert.equal(conflicts[0].current_value, 8);
  // Meta has no quantity entry => falls back to row-level attribution.
  assert.equal(conflicts[0].updated_by, "Ira");
  assert.equal(conflicts[0].updated_at, "t5");

  // Title changed on the server since the user's baseline -> conflict.
  conflicts = detectFieldConflicts({
    updates: { title: "Mine" },
    baseFields: { title: "Base Title" },
    existing, meta,
  });
  assert.equal(conflicts.length, 1);
  assert.equal(conflicts[0].field, "title");
  assert.equal(conflicts[0].updated_by, "Boone");
  assert.equal(conflicts[0].updated_at, "t4");

  // Same value as baseline (e.g. price formatting) -> no conflict.
  conflicts = detectFieldConflicts({
    updates: { srp: 3.5 },
    baseFields: { srp: "3.50" },
    existing, meta,
  });
  assert.deepEqual(conflicts, []);

  // No base_fields (offline replay / legacy clients) => no per-field check.
  assert.deepEqual(detectFieldConflicts({
    updates: { title: "Mine" }, baseFields: null, existing, meta,
  }), []);
  // Field missing from baseFields has no baseline -> not treated as conflict.
  assert.deepEqual(detectFieldConflicts({
    updates: { brand: "New" }, baseFields: {}, existing, meta,
  }), []);
});

test("otherFieldNotices reports fields changed after the client's base rev", () => {
  const meta = JSON.stringify({
    title: { by: "Ira", at: "t9", rev: 9 },
    brand: { by: "Boone", at: "t8", rev: 8 },
    category: { by: "Zack", at: "t2", rev: 2 },
  });
  const notices = otherFieldNotices(meta, 5, ["brand"]);
  assert.equal(notices.length, 1);
  assert.equal(notices[0].field, "title");
  assert.equal(notices[0].label, "Product name");
  assert.equal(notices[0].updated_by, "Ira");
  assert.equal(notices[0].rev, 9);
  assert.deepEqual(otherFieldNotices(meta, 9, ["brand"]), []);
  assert.deepEqual(otherFieldNotices(meta, null, []), []);
  assert.equal(otherFieldNotices(meta, 0, []).length, 3);
});
