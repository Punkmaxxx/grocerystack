import test from "node:test";
import assert from "node:assert/strict";

import {
  FIELD_LABELS, normalizeFieldValue, valuesEqual,
} from "../src/fields.js";
import {
  DEFAULT_REPORT_DAYS, RED_FLAG_DAYS, mapEntry, normalizeLocation,
  groupEntries, normalizeNote, combineNotes,
  redFlagItems, redFlagLines,
} from "../src/spoilage.js";
import {
  buildReportText, buildReportHtml, buildReportSubject, parseRecipients,
  isValidRecipient, resolveReportDays, renderDailyReport,
} from "../src/daily_email.js";

const TODAY = "2026-12-16";
const off = (n) => {
  const d = new Date(Date.UTC(2026, 11, 16 + n));
  return d.toISOString().slice(0, 10);
};
const entry = (upc, title, offset, quantity, extra = {}) => ({
  id: 1, upc, title, brand: "Brand", source_db: "Dairy",
  location: "backstock", entry_mode: "delivery",
  expiration_date: off(offset), quantity, ...extra,
});

test("stage-one defaults: 7-day coming week and 3-4 day red flag days", () => {
  assert.equal(DEFAULT_REPORT_DAYS, 6);
  assert.deepEqual(RED_FLAG_DAYS, [3, 4]);
  assert.equal(normalizeLocation(""), "backstock");
  assert.equal(normalizeLocation("shelves"), "shelf");
  assert.equal(normalizeLocation("Back Stock"), "backstock");
  assert.throws(() => normalizeLocation("freezer"), /shelf.*backstock/);
});

test("redFlagItems aggregates across days 3-4 and respects threshold", () => {
  const entries = [
    entry("036000291452", "Whole Milk", 2, 50),
    entry("036000291452", "Whole Milk", 3, 8),
    entry("036000291452", "Whole Milk", 4, 5, { location: "shelf" }),
    entry("036000291452", "Whole Milk", 3, 2),
    entry("036000291452", "Whole Milk", 5, 40),
    entry("012000161155", "Chips", 4, 11),
  ];
  const flags = redFlagItems(entries, TODAY, 12);
  assert.equal(flags.length, 1);
  assert.equal(flags[0].upc, "036000291452");
  assert.equal(flags[0].units, 15);
  assert.deepEqual(flags[0].dates, [off(3), off(4)]);
  assert.deepEqual(flags[0].days, [3, 4]);
  assert.equal(redFlagItems(entries, TODAY, 100).length, 0);
  const lines = redFlagLines(flags);
  assert.equal(lines.length, 1);
  assert.match(lines[0], /RED FLAG — plan a sale: Whole Milk — 15 units expiring in 3–4 days/);
});

test("report text and HTML cover 7 days, color-code today/tomorrow/+2, and show red flags", () => {
  const entries = [
    entry("036000291452", "Whole <Milk> & Co", 0, 2),
    entry("036000291452", "Whole <Milk> & Co", 1, 3),
    entry("036000291452", "Whole <Milk> & Co", 2, 4),
    entry("036000291452", "Whole <Milk> & Co", 3, 8),
    entry("036000291452", "Whole <Milk> & Co", 4, 5),
    entry("036000291452", "Whole <Milk> & Co", 6, 7),
  ];
  const text = buildReportText(entries, TODAY, 6);
  assert.match(text, /Spoilage report — 2026-12-16/);
  assert.match(text, /RED FLAG — plan a sale: Whole <Milk> & Co — 13 units/);
  assert.match(text, /Today — 2026-12-16  \(1 item\)/);
  assert.match(text, /In 2 days — 2026-12-18  \(1 item\)/);
  assert.match(text, /In 6 days — 2026-12-22  \(1 item\)/);

  const html = buildReportHtml(entries, TODAY, 6, null, 12);
  assert.match(html, /coming week \(7 days: today through 2026-12-22\)/);
  assert.match(html, /background-color:#fee2e2/); // today red
  assert.match(html, /background-color:#ffedd5/); // tomorrow orange
  assert.match(html, /background-color:#fef9c3/); // in 2 days yellow
  assert.match(html, /RED FLAG — plan a sale/);
  assert.match(html, /<th>Location<\/th>/);
  assert.match(html, /Whole &lt;Milk&gt; &amp; Co/);
  assert.doesNotMatch(html, /Whole <Milk>/);

  const rendered = renderDailyReport({ RED_FLAG_UNITS: "12" }, entries, TODAY, 6);
  assert.equal(rendered.count, 6);
  assert.equal(rendered.red_flags.length, 1);
  assert.match(rendered.subject, /Spoilage report — 2026-12-16 \(6 items expiring\)/);
  assert.match(buildReportSubject("Spoilage report", TODAY, 0), /none expiring/);
});

test("thrown away units reduce report stock and red-flag quantities", () => {
  assert.equal(FIELD_LABELS.thrown_away, "Thrown away");
  assert.equal(normalizeFieldValue("thrown_away", "3"), 3);
  assert.equal(valuesEqual("thrown_away", 3, "3"), true);
  const entries = [
    entry("036000291452", "Whole Milk", 3, 15, { thrown_away: 3 }),
    entry("012000161155", "Chips", 4, 5, { thrown_away: 5 }),
    entry("036000291452", "Whole Milk", 0, 10, { thrown_away: 4 }),
  ];
  const flags = redFlagItems(entries, TODAY, 12);
  assert.equal(flags.length, 1);
  assert.equal(flags[0].units, 12);
  assert.deepEqual(flags[0].days, [3]);
  const partial = entries.filter((e) => e.upc === "036000291452" && e.expiration_date === off(3)
    || e.expiration_date === off(0));
  const text = buildReportText(partial, TODAY, 6);
  assert.match(text, /Whole Milk — 12 units .*\(3 thrown away\)/);
  assert.match(text, /Whole Milk — 6 units .*\(4 thrown away\)/);
  const html = buildReportHtml(partial, TODAY, 6, null, 12);
  assert.match(html, /class='qty'[^>]*>12<\/td>/);
  assert.match(html, /class='qty'[^>]*>6<\/td>/);
  assert.match(html, /Whole Milk — <b>12 units<\/b>/);
});

test("mapEntry exposes thrown, remaining and cloud client_key parity fields", () => {
  const mapped = mapEntry({
    id: 7, upc: "036000291452", title: "Whole Milk", brand: "Lactaid",
    category: "Milk", size: "1 gal", source_db: "Dairy", location: "Shelf",
    entry_mode: "inventory", quantity: 10, thrown_away: 4,
    expiration_date: "2026-12-18", recorded_at: "2026-12-16T00:00:00Z",
    updated_at: "2026-12-18T00:00:00Z", rev: 12, client_key: "desk-1",
    field_updates: "{}",
  });
  assert.equal(mapped.location, "shelf");
  assert.equal(mapped.thrown_away, 4);
  assert.equal(mapped.remaining_quantity, 6);
  assert.equal(mapped.client_key, "desk-1");
  assert.equal(mapped.rev, 12);
  assert.equal(mapped.note, "");
});

test("groupEntries merges shelf/backstock same-date lots and keeps date lots separate", () => {
  assert.equal(normalizeNote("  Check \r\n dates  "), "Check \n dates");
  assert.equal(combineNotes(["A", "A", "B"]), "A · B");
  assert.throws(() => normalizeNote("x".repeat(1001)), /too long/);
  const groups = groupEntries([
    { ...entry("036000291452", "Whole Milk", 2, 4), id: 1, location: "shelf", note: "Check dates" },
    { ...entry("036000291452", "Whole Milk", 2, 3), id: 2, location: "backstock", note: "Check dates", thrown_away: 1 },
    { ...entry("036000291452", "Whole Milk", 2, 2), id: 3, location: "shelf" },
    { ...entry("036000291452", "Whole Milk", 5, 7), id: 4, location: "backstock" },
  ]);
  assert.equal(groups.length, 2);
  const first = groups.find((g) => g.expiration_date === off(2));
  assert.equal(first.key, `036000291452|${off(2)}`);
  assert.deepEqual(first.ids, [1, 2, 3]);
  assert.equal(first.shelf_quantity, 6);
  assert.equal(first.shelf_remaining, 6);
  assert.equal(first.backstock_quantity, 3);
  assert.equal(first.backstock_remaining, 2);
  assert.equal(first.quantity, 9);
  assert.equal(first.remaining_quantity, 8);
  assert.equal(first.thrown_away, 1);
  assert.equal(first.note, "Check dates");
  assert.deepEqual(first.lots.map((r) => r.location), ["shelf", "shelf", "backstock"]);
  const second = groups.find((g) => g.expiration_date === off(5));
  assert.equal(second.remaining_quantity, 7);
  assert.equal(second.shelf_remaining, 0);
  assert.equal(second.backstock_remaining, 7);
});

test("recipient parsing, validation and report days", () => {
  assert.deepEqual(
    parseRecipients("a@example.com, B@Example.com; b@example.com\nName <c@example.com>"),
    ["a@example.com", "B@Example.com", "c@example.com"],
  );
  assert.equal(isValidRecipient("a@example.com"), true);
  assert.equal(isValidRecipient("not-an-email"), false);
  assert.equal(isValidRecipient("a@b"), false);
  assert.equal(resolveReportDays({}, null), 6);
  assert.equal(resolveReportDays({ REPORT_DAYS: "2" }, null), 2);
  assert.equal(resolveReportDays({ REPORT_DAYS: "6" }, "3"), 3);
  assert.equal(resolveReportDays({ REPORT_DAYS: "6" }, "999"), 30);
  assert.equal(resolveReportDays({ REPORT_DAYS: "6" }, "not-a-number"), 6);
});
