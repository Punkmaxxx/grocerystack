import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import vm from "node:vm";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const uiJs = readFileSync(path.join(ROOT, "public/ui.js"), "utf8");
const invHtml = readFileSync(path.join(ROOT, "public/inventory/index.html"), "utf8");
const spoHtml = readFileSync(path.join(ROOT, "public/spoilage/index.html"), "utf8");
const invCss = readFileSync(path.join(ROOT, "public/inventory/style.css"), "utf8");
const mobileCss = readFileSync(path.join(ROOT, "public/camera-scan.css"), "utf8");
const spoCss = readFileSync(path.join(ROOT, "public/spoilage/style.css"), "utf8");
const invJs = readFileSync(path.join(ROOT, "public/inventory/app.js"), "utf8");
const spoJs = readFileSync(path.join(ROOT, "public/spoilage/app.js"), "utf8");
const swJs = readFileSync(path.join(ROOT, "public/sw.js"), "utf8");
const priceJs = readFileSync(path.join(ROOT, "public/price-batches.js"), "utf8");
const categoryJs = readFileSync(path.join(ROOT, "public/category-changes.js"), "utf8");

function loadSuiteUi({ systemDark = false } = {}) {
  const storage = new Map();
  const events = [];
  const root = { dataset: {}, style: {} };
  const document = {
    readyState: "loading",
    documentElement: root,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {},
  };
  const window = {
    matchMedia: () => ({ matches: systemDark, addEventListener: () => {} }),
    dispatchEvent: (ev) => events.push(ev),
    addEventListener: () => {},
    innerWidth: 1024, innerHeight: 768,
  };
  const context = {
    window,
    document,
    CustomEvent: class CustomEvent {
      constructor(type, init = {}) { this.type = type; this.detail = init.detail; }
    },
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    console,
  };
  vm.runInNewContext(uiJs, context, { filename: "ui.js" });
  return { api: window.SuiteUi, root, storage, events };
}

test("shared web UI kit resolves light/dark/system themes and persists the mode", () => {
  const { api, root, storage, events } = loadSuiteUi({ systemDark: true });
  assert.ok(api, "window.SuiteUi exported");
  assert.deepEqual([...api.themes], ["system", "light", "dark"]);
  assert.equal(api.getTheme(), "system");
  assert.equal(api.resolveTheme("dark"), "dark");
  assert.equal(api.resolveTheme("light"), "light");
  assert.equal(api.resolveTheme("system"), "dark");
  assert.equal(api.applyTheme("dark"), "dark");
  assert.equal(root.dataset.theme, "dark");
  assert.equal(root.dataset.themeMode, "dark");
  assert.equal(storage.get(api.storageKey), "dark");
  assert.equal(events.at(-1).detail.resolved, "dark");
  assert.equal(api.applyTheme("light"), "light");
  assert.equal(root.dataset.theme, "light");
  assert.equal(storage.get(api.storageKey), "light");
  assert.equal(api.applyTheme("system"), "dark");
  assert.equal(root.dataset.theme, "dark");
  assert.equal(root.dataset.themeMode, "system");
});

test("web UI kit provides dropdown menu and collapsible Activity Log helpers", () => {
  assert.match(uiJs, /details\.menu-btn/);
  assert.match(uiJs, /function positionMenu\(details\)/);
  assert.match(uiJs, /function closeMenus\(except\)/);
  assert.match(uiJs, /document\.addEventListener\("keydown"/);
  assert.match(uiJs, /ev\.key === "Escape"/);
  assert.match(uiJs, /function wireActivityPanels\(\)/);
  assert.match(uiJs, /details\.activity-panel/);
  assert.match(uiJs, /toggle\.textContent = details\.open \? "Hide log" : "Show log"/);
  assert.match(uiJs, /spoil_theme_v1/);
  assert.match(uiJs, /spoil_activity_open_v1/);
});

test("both web apps share compact headers, theme selector, grouped dropdown toolbars and collapsible log", () => {
  for (const html of [invHtml, spoHtml]) {
    assert.match(html, /<script src="\/ui\.js"><\/script>/);
    assert.match(html, /id="themeSelect"/);
    assert.match(html, /<option value="system">Theme: System<\/option>/);
    assert.match(html, /<option value="light">Theme: Light<\/option>/);
    assert.match(html, /<option value="dark">Theme: Dark<\/option>/);
    assert.match(html, /class="title-line"/);
    assert.match(html, /id="stats" class="stats stat-pill"/);
    assert.match(html, /<details class="menu-btn"/);
    assert.match(html, /class="menu-panel"/);
    assert.match(html, /menu-item/);
    // Activity log lives at the bottom, collapsed by default with Show/Hide wording.
    assert.ok(html.indexOf('id="activityPanel"') > html.indexOf('id="entriesTable"'),
      "activity panel should sit below the table");
    assert.match(html, /<details id="activityPanel" class="activity-panel card">/);
    assert.match(html, /class="activity-toggle">Show log<\/span>/);
    // Quick filters (desktop chips parity)
    assert.match(html, /id="clearFiltersBtn"/);
    assert.match(html, /id="matchCount"/);
    assert.match(html, /class="btn filter-chip"/);
    // Selected-row export actions
    assert.match(html, /id="exportSelCsvBtn"/);
    assert.match(html, /id="exportSelJsonBtn"/);
  }
});

test("inventory web toolbar mirrors desktop menus and adds quick filters + export selected", () => {
  for (const id of [
    "databasesMenu", "syncMenu", "productMenu", "toolsMenu", "categoriesMenu", "auditMenu",
  ]) {
    assert.match(invHtml, new RegExp(`id="${id}"`));
  }
  assert.match(invHtml, /<summary class="btn">Databases ▾<\/summary>/);
  assert.match(invHtml, /<summary class="btn">Sync ▾<\/summary>/);
  assert.match(invHtml, /<summary class="btn">Product ▾<\/summary>/);
  assert.match(invHtml, /<summary class="btn">Tools ▾<\/summary>/);
  assert.match(invHtml, /<summary class="btn">Categories ▾<\/summary>/);
  assert.match(invHtml, /<summary class="btn">Audit ▾<\/summary>/);
  assert.match(invHtml, /id="chipNotFoundBtn"[^>]*>Not found \(0\)</);
  assert.match(invHtml, /id="showNotFoundBtn"[^>]*>Show not found products \(0\)</);
  assert.match(invHtml, /id="chipMissingBtn"[^>]*>Missing info</);
  assert.match(invHtml, /id="chipLowBtn"[^>]*>Low stock</);
  assert.match(invHtml, /id="chipNegativeBtn"[^>]*>Negative \(0\)</);
  assert.match(invHtml, /id="chipDiscontinuedBtn"[^>]*>Discontinued</);
  // Every old button id remains reachable inside the menus.
  for (const id of [
    "newDbBtn", "manageDbBtn", "bulkCatBtn", "syncDataBtn", "refreshBtn", "editBtn",
    "qtyPlusBtn", "qtyMinusBtn", "bulkQtyBtn", "deleteBtn", "relookupBtn",
    "dataQualityBtn", "undoBtn", "addCatBtn", "manageCatBtn", "auditLostBtn",
    "auditProductBtn", "inventoryAuditBtn", "anomaliesBtn",
    "exportCsvBtn", "exportJsonBtn",
  ]) {
    assert.match(invHtml, new RegExp(`id="${id}"`));
  }
  // Audit anomalies dialog is split into missing tags and new catalog items.
  for (const id of ["anomaliesMissingTitle", "anomaliesMissingBody", "anomaliesMissingEmpty",
    "anomaliesNewTitle", "anomaliesNewBody", "anomaliesNewEmpty"]) {
    assert.match(invHtml, new RegExp(`id="${id}"`));
  }
  assert.ok(!invHtml.includes('id="anomaliesBody"'));
  assert.ok(invHtml.includes('>Audit lost tags</button>'));
  assert.ok(invHtml.includes('>Audit product catalog</button>'));
  assert.match(invJs, /state\.auditMode === "lost"/);
  assert.match(invJs, /state\.auditMode === "product"/);
  assert.match(invJs, /function setAuditMode\(mode, announce = true\)/);
  assert.ok(invJs.includes("function renderAnomaliesModal()"));
  assert.ok(invJs.includes("No Audit lost tags scan recorded yet"));
  assert.ok(invJs.includes("No new items — turn on Audit product catalog"));
  assert.ok(invHtml.includes('id="bulkQtyBtn" class="btn menu-item" type="button" disabled title="Set the same quantity on hand for all selected products">Edit quantity in bulk…</button>'));
  assert.ok(invHtml.includes('id="bulkQtyModal" class="modal hidden" role="dialog"'));
  assert.ok(invHtml.includes('id="bulkQtyInput" type="number" min="-100000000" max="100000000" step="1"'));
  assert.ok(invJs.includes("function openBulkQtyModal()"));
  assert.ok(invJs.includes("function applyBulkQuantity()"));
  assert.ok(invJs.includes("Are you sure you want to change the quantity on hand to ${qty} for ${products.length} selected ${noun}?"));
  assert.ok(invJs.includes("el.bulkQtyBtn.disabled"));
  // CoPOS populate stays a full-stack-only extra (stripped in Groceryslim).
  assert.ok(!invHtml.includes('id="coposPopulateBtn"') ||
    /id="coposPopulateBtn"[^>]*menu-item/.test(invHtml));
  assert.match(invJs, /QUICK_FILTERS_KEY = "inventory_quick_filters_v1"/);
  assert.match(invJs, /function productIsNotFound\(p\)/);
  assert.match(invJs, /function productMissingInfo\(p\)/);
  assert.match(invJs, /function productMatchesQuickFilters\(p\)/);
  assert.match(invJs, /active\.has\("notfound"\)/);
  assert.match(invJs, /active\.has\("missing"\)/);
  assert.match(invJs, /active\.has\("low"\)/);
  assert.match(invJs, /active\.has\("negative"\)/);
  assert.match(invJs, /active\.has\("discontinued"\)/);
  assert.match(invJs, /el\.showNotFoundBtn\.textContent/);
  assert.match(invJs, /\["notfound", "missing", "low", "negative", "discontinued"\]/);
  assert.match(invJs, /const ua = productIsNotFound\(a\) \? 1 : 0/);
  assert.match(invJs, /function toggleQuickFilter\(key\)/);
  assert.ok(invJs.includes("identified: state.products.filter((p) => !productIsNotFound(p)).length"));
  assert.ok(invJs.includes("if (!productIsNotFound(p)) identified += 1;"));
  assert.match(invJs, /function exportSelectedData\(fmt\)/);
  assert.match(invJs, /inventory-selected-\$\{stamp\}/);
  assert.match(invJs, /el\.matchCount\.textContent/);
  assert.match(priceJs, /#toolsMenuPanel, #spoilToolsMenuPanel/);
  assert.match(categoryJs, /#toolsMenuPanel, #spoilToolsMenuPanel/);
  // Product edit dialog simplification: legacy long-form fields are no longer
  // rendered or collected (data stays in schema/exports/sync).
  for (const removedId of ["pfAllergens", "pfIngredients", "pfNutriments"]) {
    assert.ok(!invHtml.includes(`id="${removedId}"`), `${removedId} removed from modal`);
  }
  assert.ok(!invJs.includes('["allergens", "pfAllergens"]'));
  assert.ok(!invJs.includes('["ingredients", "pfIngredients"]'));
  assert.ok(!invJs.includes('["nutriments", "pfNutriments"]'));
});

test("spoilage web app adds dashboard cards, quick filters and multi-select bulk actions", () => {
  assert.match(spoHtml, /id="entriesMenu"/);
  assert.match(spoHtml, /id="emailMenu"/);
  assert.match(spoHtml, /id="dataMenu"/);
  assert.match(spoHtml, /<summary class="btn">Entries ▾<\/summary>/);
  assert.match(spoHtml, /<summary class="btn">Email ▾<\/summary>/);
  assert.match(spoHtml, /<summary class="btn">Data ▾<\/summary>/);
  assert.match(spoHtml, /id="spoilageDashboard"/);
  assert.match(spoHtml, /id="dashboardBars"/);
  assert.match(spoHtml, /id="dashboardRedCard"/);
  assert.match(spoHtml, /id="dashboardWasteValue"/);
  assert.match(spoHtml, /id="chipExpiringBtn"/);
  assert.match(spoHtml, /id="chipExpiredBtn"/);
  assert.match(spoHtml, /id="chipBackstockBtn"/);
  assert.match(spoHtml, /id="chipShelfBtn"/);

  assert.match(spoJs, /QUICK_FILTERS_KEY = "spoilage_quick_filters_v1"/);
  assert.match(spoJs, /selectedIds: new Set\(\)/);
  assert.match(spoJs, /function groupMatchesFilters\(g\)/);
  assert.match(spoJs, /function toggleQuickFilter\(key\)/);
  assert.match(spoJs, /function buildDashboardData\(\)/);
  assert.match(spoJs, /function renderDashboard\(\)/);
  assert.match(spoJs, /dash-bar level-\$\{day\.level\}/);
  assert.match(spoJs, /state\.dashboardDayFilter = state\.dashboardDayFilter === day\.date \? null : day\.date/);
  assert.match(spoJs, /state\.dashboardRedFlagOnly = !state\.dashboardRedFlagOnly/);
  assert.match(spoJs, /dashboardFilterHint/);
  assert.match(spoJs, /function selectEntry\(id, ev\)/);
  assert.match(spoJs, /ev\.ctrlKey \|\| ev\.metaKey/);
  assert.match(spoJs, /ev\.shiftKey/);
  assert.match(spoJs, /function selectedGroupsForState\(\)/);
  assert.match(spoJs, /function bulkThrowAwayGroups\(groups\)/);
  assert.match(spoJs, /function deleteGroups\(groups\)/);
  assert.match(spoJs, /function exportSelectedData\(fmt\)/);
  assert.match(spoJs, /spoilage-selected-\$\{stamp\}/);
  assert.match(spoJs, /Mark all remaining units in \$\{groups\.length\} selected entry/);
  assert.match(spoJs, /Delete \$\{groups\.length\} selected entries/);
  assert.match(spoJs, /Thrown away selected \(\$\{groups\.length\}\)/);
});

test("web styles ship the desktop light/dark palette, menu buttons, chips, dashboard and activity log", () => {
  for (const css of [invCss, spoCss]) {
    assert.match(css, /:root\[data-theme="dark"\]/);
    assert.match(css, /--bg: #1c1c1e/);
    assert.match(css, /--card: #2c2c2e/);
    assert.match(css, /--accent: #0a84ff/);
    assert.match(css, /--secondary: #c2c2c7/);
    assert.match(css, /--row-selected: #1e3a5f/);
    assert.match(css, /\.stat-pill/);
    assert.match(css, /\.theme-select/);
    assert.match(css, /\.menu-btn > summary/);
    assert.match(css, /\.menu-panel \.menu-item/);
    assert.match(css, /\.filter-chip\[aria-pressed="true"\]/);
    assert.match(css, /\.activity-panel\.card/);
    assert.match(css, /\.activity-toggle/);
    assert.match(css, /\.btn:disabled \{ opacity: 1; color: var\(--secondary\)/);
  }
  assert.match(spoCss, /\.spoilage-dashboard/);
  assert.match(spoCss, /\.dash-bars/);
  assert.match(spoCss, /\.dash-bar-fill/);
  assert.match(spoCss, /\.dash-button\[aria-pressed="true"\]/);
  assert.match(spoCss, /\.dash-card \{/);
});

test("spoilage delivery modal has separate shelf stock and backstock fields", () => {
  const html = readFileSync(path.join(ROOT, "public/spoilage/index.html"), "utf8");
  const appJs = readFileSync(path.join(ROOT, "public/spoilage/app.js"), "utf8");
  assert.match(html, /id="entryDeliveryFields"[\s\S]*for="entryShelfQty">Shelf stock</);
  assert.match(html, /id="entryBackQty"[^>]*type="number"/);
  assert.match(html, /for="entryShelfQty">Shelf stock<\/label>/);
  assert.match(html, /for="entryBackQty">Backstock<\/label>/);
  assert.match(html, /id="entryEditFields" class="hidden"/);
  assert.match(appJs, /offlineDeliverySave/);
  assert.match(appJs, /shelf, backstock, op_id: opId\(\)/);
  assert.match(appJs, /after this delivery: Shelf/);
});

test("spoilage short-dated delivery shows an all-CAPS red warning, separate red-flag section and report lines", () => {
  const html = readFileSync(path.join(ROOT, "public/spoilage/index.html"), "utf8");
  const appJs = readFileSync(path.join(ROOT, "public/spoilage/app.js"), "utf8");
  const css = readFileSync(path.join(ROOT, "public/spoilage/style.css"), "utf8");
  assert.match(html, /id="shortDateBanner"/);
  assert.match(html, /id="shortDateModal"[^>]*role="alertdialog"/);
  assert.match(html, /YOU MAY HAVE BEEN SHORT-DATED BY THE VENDOR\. PLEASE CONTACT YOUR MANAGER AND APPROPRIATE VENDOR, TO REPORT THIS INCIDENT AND RECIEVE CREDIT\./);
  assert.match(html, /id="shortDateContinueBtn"[^>]*>Continue check-in/);
  assert.match(css, /\.short-date-card\s*\{[\s\S]*?border:\s*3px solid #dc2626/);
  assert.match(appJs, /function shortDateItems/);
  assert.match(appJs, /function promptShortDateWarning/);
  assert.match(appJs, /SHORT-DATED DELIVERIES — CONTACT VENDOR FOR CREDIT/);
  assert.match(appJs, /return exp <= addDays\(today, 8\)/);
  assert.match(appJs, /SHORT-DATED DELIVERY — contact vendor for credit/);
});

test("mobile card layout constrains long product titles and dialogs within the viewport", () => {
  assert.ok(mobileCss.includes("body.is-mobile.inventory-app #entriesTable {\n  width: 100%;\n  max-width: 100%;"));
  assert.ok(mobileCss.includes("body.is-mobile.inventory-app #entriesTable tbody td {\n  line-height: 1.2;\n  min-width: 0;\n  max-width: 100%;\n  overflow: hidden !important;"));
  assert.ok(mobileCss.includes("body.is-mobile tbody tr {"));
  assert.ok(mobileCss.includes("overflow: hidden;\n}"));
  assert.ok(mobileCss.includes("body.is-mobile .modal-card {\n  width: 100%;\n  max-width: 100%;"));
  assert.ok(invCss.includes("body.is-mobile .dq-controls label { display: flex; flex-direction: column; gap: 4px; }"));
  assert.ok(invCss.includes("body.is-mobile .dq-controls select { width: 100%; max-width: 100%; min-width: 0; }"));
});

test("spoilage Trash can and hidden thrown-away filter are shipped on web", () => {
  const html = readFileSync(path.join(ROOT, "public/spoilage/index.html"), "utf8");
  const appJs = readFileSync(path.join(ROOT, "public/spoilage/app.js"), "utf8");
  const css = readFileSync(path.join(ROOT, "public/spoilage/style.css"), "utf8");
  assert.match(html, /id="trashBtn"[^>]*>Trash can…/);
  assert.match(html, /id="trashModal"/);
  assert.match(html, /id="trashRestoreBtn"/);
  assert.match(html, /Deleted entries stay here for 14 days/);
  assert.match(html, /id="chipThrownBtn"[^>]*>Thrown away \(0\)</);
  assert.match(appJs, /function isThrownAwayGroup/);
  assert.match(appJs, /function setThrownFilterCount/);
  assert.match(appJs, /\["expiring", "expired", "backstock", "shelf", "thrown"\]/);
  assert.match(appJs, /showingThrown \? isThrownAwayGroup\(g\) : !isThrownAwayGroup\(g\)/);
  assert.match(appJs, /function openTrashModal/);
  assert.match(appJs, /function applyTrashRestore/);
  assert.match(appJs, /\/api\/expirations\/trash\/restore/);
  assert.match(appJs, /Restored \$\{restored\} deleted entr/);
  assert.match(css, /\.trash-card \{ width: min\(760px, 100%\); \}/);
});

test("service worker caches the shared UI kit and bumps the shell version", () => {
  assert.match(swJs, /const CACHE_NAME = "(?:spoilage-tracker-shell-v8[0-9]|groceryslim-shell-v2[0-9]|groceryslim-shell-v3[0-9])"/);
  assert.match(swJs, /"\/ui\.js"/);
});

test("spoilage mode toggle uses two buttons and mobile check actions share a row", () => {
  assert.match(spoHtml, /id="modeDeliveryBtn"[^>]*>Delivery check-in</);
  assert.match(spoHtml, /id="modeInventoryBtn"[^>]*>Inventory check</);
  assert.doesNotMatch(spoHtml, /id="modeSelect"/);
  assert.match(spoJs, /el\.modeDeliveryBtn\.addEventListener\("click", \(\) => setScanMode\("delivery"\)\)/);
  assert.match(spoJs, /el\.modeInventoryBtn\.addEventListener\("click", \(\) => setScanMode\("inventory"\)\)/);
  assert.match(spoHtml, /id="checkCancelMobileBtn"[^>]*>Cancel check</);
  assert.match(spoHtml, /id="checkCancelLotsBtn"[^>]*>Cancel check</);
  assert.match(spoCss, /#checkStepTotal \.check-total-actions,\s*#checkStepLots \.check-lots-actions \{ flex-direction: row; flex-wrap: wrap;/);
  assert.match(spoCss, /#checkTotalNextBtn,\s*#checkStepLots \.check-lots-actions #checkAddBtn \{ order: 3; flex: 0 0 100%;/);
  assert.match(spoCss, /#checkModal\[data-step="lots"\] \.check-footer-cancel \{ display: none; \}/);
  assert.match(spoCss, /@media \(min-width: 701px\) \{ \.check-inline-cancel \{ display: none; \} \}/);
  assert.match(spoJs, /el\.checkModal\.dataset\.step = step;/);
  assert.match(spoJs, /el\.checkCancelLotsBtn\.addEventListener\("click", closeModal\)/);
});


test("spoilage web has the web-only Back-stocker third mode (stripped UI, totals fixed)", () => {
  assert.match(spoHtml, /id="modeBackstockBtn"[^>]*>Back-stocker</);
  assert.match(spoHtml, /id="backstockPanel"/);
  assert.match(spoHtml, /id="bsMoveInput"/);
  assert.match(spoHtml, /How many did you stock on the shelf\?</);
  assert.doesNotMatch(spoHtml, /id="bsShelfInput"/);
  assert.doesNotMatch(spoHtml, /id="bsBackInput"/);
  assert.match(spoHtml, /id="bsSaveBtn"[^>]*>Stock on shelf</);
  assert.match(spoHtml, /id="bsClearBtn"[^>]*>Cancel</);
  assert.match(spoHtml, /id="bsShelfNow"/);
  assert.match(spoHtml, /id="bsBackNow"/);
  assert.match(spoHtml, /id="bsTotalNow"/);
  assert.match(spoHtml, /Totals never change in this mode and Barcode Inventory numbers are not touched/);
  assert.doesNotMatch(spoHtml, /id="modeSelect"/);
  assert.match(spoJs, /saved === "inventory" \|\| saved === "backstock"/);
  assert.match(spoJs, /el\.modeBackstockBtn\.addEventListener\("click", \(\) => setScanMode\("backstock"\)\)/);
  assert.match(spoJs, /function applyBackstockView\(\)/);
  assert.match(spoJs, /appView\.classList\.toggle\("backstock-mode", on\)/);
  assert.match(spoJs, /function openBackstockPanel\(/);
  assert.match(spoJs, /function updateBackstockPreview\(/);
  assert.match(spoJs, /function submitBackstockMove\(/);
  assert.match(spoJs, /function backstockStockTotals\(/);
  assert.match(spoJs, /\/api\/expirations\/backstock-move/);
  assert.match(spoJs, /if \(state\.scanMode === "backstock"\)/);
  assert.match(spoJs, /el\.bsMoveInput\.addEventListener\("input", \(\) => updateBackstockPreview\(\)\)/);
  assert.match(spoJs, /Only \$\{cur\.backstock\} unit\(s\) in backstock — you cannot stock more than that/);
  assert.match(spoJs, /Stocking \$\{moved\} on the shelf: Shelf \$\{cur\.shelf\} → \$\{nextShelf\}/);
  assert.match(spoJs, /upc: bs\.upc, move: move\.moved,/);
  assert.match(spoJs, /el\.bsSaveBtn\.textContent = `Stock \$\{moved\} on shelf`/);
  assert.match(spoJs, /Back-stocker needs a connection/);
  assert.match(spoCss, /#appView\.backstock-mode \.toolbar,/);
  assert.match(spoCss, /#appView\.backstock-mode \.table-wrap,/);
  assert.match(spoCss, /#appView\.backstock-mode #activityPanel \{ display: none !important; \}/);
  assert.match(spoCss, /\.backstock-panel \.bs-counts \{/);
  assert.match(spoCss, /\.backstock-panel \.bs-fields \{[^}]*grid-template-columns: minmax\(0, 1fr\)/);
  assert.match(spoCss, /\.backstock-panel \.bs-fields input \{[^}]*min-height: 58px;/);
  assert.match(spoCss, /\.backstock-panel \.bs-actions #bsSaveBtn \{ width: 100%; min-height: 48px;/);
});

test("unknown-product dialog, inventory add deep link and user permission toggles are present", () => {
  const workflowJs = readFileSync(path.join(ROOT, "public/workflow.js"), "utf8");
  assert.match(spoHtml, /id="unknownProductModal"/);
  assert.match(spoHtml, /This product isn't in the database, please add this item with the Barcode Inventory App\. Make sure you're in the right aisle\/database when adding new items\./);
  assert.match(spoHtml, /id="unknownOpenInventoryBtn"[^>]*>Open Barcode Inventory</);
  assert.match(spoHtml, /id="unknownCancelBtn"[^>]*>Cancel</);
  assert.match(spoJs, /function showUnknownProductDialog\(/);
  assert.match(spoJs, /if \(err\.status === 404\) \{\s*showUnknownProductDialog\(upc\);/);
  assert.match(spoJs, /window\.location\.href = `\/inventory\/\?add=\$\{encodeURIComponent\(upc\)\}`/);
  assert.match(spoJs, /canCreateProducts/);
  assert.match(invJs, /function maybeOpenAddDeepLink\(/);
  assert.match(invJs, /params\.get\("add"\)/);
  assert.match(invJs, /function openQuickAddModal\(/);
  assert.match(invJs, /function submitQuickAdd\(/);
  assert.match(invJs, /Select database…/);
  assert.match(invJs, /quickAddSaveBtn\.disabled = quickAddBusy \|\| !el\.quickAddDb\.value/);
  assert.match(invJs, /openQuickAddModal\(upc\)/);
  assert.doesNotMatch(invJs, /openManualAddModal\(upc\)/);
  assert.match(invHtml, /id="quickAddModal"/);
  assert.match(invHtml, /id="quickAddDb"/);
  assert.match(invHtml, /id="quickAddSaveBtn"[^>]*disabled/);
  assert.match(invJs, /inventory_audit: true/);
  assert.match(invJs, /canCreateProducts/);
  assert.match(workflowJs, /function userPermissionsHtml\(/);
  assert.match(workflowJs, /data-perm-key/);
  assert.match(workflowJs, /data-wf-role-select/);
  assert.match(workflowJs, /permission_catalog/);
  assert.match(workflowJs, /permissions\.\[?/);
  assert.match(swJs, /const CACHE_NAME = "(?:spoilage-tracker-shell-v8[0-9]|groceryslim-shell-v2[0-9]|groceryslim-shell-v3[0-9])"/);
});
