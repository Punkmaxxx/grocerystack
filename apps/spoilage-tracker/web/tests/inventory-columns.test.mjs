import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const appJs = readFileSync(path.join(ROOT, "public/inventory/app.js"), "utf8");
const css = readFileSync(path.join(ROOT, "public/inventory/style.css"), "utf8");

test("inventory headers provide draggable column resize handles with persistence and reset", () => {
  assert.match(appJs, /COLUMN_WIDTHS_KEY = "inventory_column_widths_v1"/);
  assert.match(appJs, /const MIN_COL_WIDTHS = \{/);
  assert.match(appJs, /function applyColumnWidths\(\)/);
  assert.match(appJs, /function freezeVisibleColumnWidths\(\)/);
  assert.match(appJs, /function setColumnWidth\(key, width\)/);
  assert.match(appJs, /function resetColumnWidth\(key\)/);
  assert.match(appJs, /function bindColumnResizer\(handle, th, col\)/);
  assert.match(appJs, /handle\.className = "col-resizer"/);
  assert.match(appJs, /handle\.addEventListener\("pointerdown"/);
  assert.match(appJs, /window\.addEventListener\("pointermove"/);
  assert.match(appJs, /addEventListener\("dblclick"/);
  assert.match(appJs, /columnResizeClickGuardUntil/);
  assert.match(appJs, /saveColumnWidths\(\)/);
  // Every header keeps a dedicated label span so resize handles survive sorting.
  assert.match(appJs, /label\.className = "th-label"/);
  assert.match(appJs, /th\.appendChild\(handle\)/);
  assert.match(appJs, /applyColumnWidths\(\);/);
  assert.match(css, /thead th \.col-resizer \{/);
  assert.match(css, /cursor: col-resize/);
  assert.match(css, /body\.col-resizing/);
});

test("inventory move and add-category state updates keep database units and selects fresh", () => {
  assert.match(appJs, /const trackMoved = \(fromDb, p\) => \{/);
  assert.match(appJs, /fromRec\.units = Math\.max\(0, Number\(fromRec\.units \|\| 0\) - qty\)/);
  assert.match(appJs, /dest\.units = Number\(dest\.units \|\| 0\) \+ qty/);
  assert.match(appJs, /state\.categories\.push\(res\.name\);[\s\S]{0,180}render\(\);/);
});
