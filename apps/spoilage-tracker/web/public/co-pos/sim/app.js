// CoPOS Simulator web app (clean-room blue-screen clone at /co-pos/sim/).
import { initAuth, roleLabel } from "../auth.js";
import {
  ITEM_KEYS, ITEM_DEFAULTS, cleanText, parseNumber, formatDateUs, parseDateIso,
  detectTextKind, parseCategoryText, parsePricingText, parseCountsText,
  parseSaleFileText, parseLocationText, parseMovementText, parseTlogText,
  ITEM_COLUMNS,
} from "../lib/format.js";
import { parseItemTemplateRows } from "../lib/plan.js";
import { parseCoposItemXlsx } from "../lib/xlsx.js";
import { REFERENCE_SCREENS, GLOBAL_COMMANDS, referenceScreen, signedOnText, versionText, controllerStatusText } from "../lib/reference.js";

const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v) => (v === null || v === undefined || v === "" ? "" : (Number.isFinite(Number(v)) ? `$${Number(v).toFixed(2)}` : ""));
const num = (v) => (v === null || v === undefined || v === "" ? "" : String(Number.isFinite(Number(v)) ? Number(v) : v));
const todayIso = () => new Date().toLocaleDateString("en-CA");

const state = {
  auth: null, session: null, source: "copos", info: null, current: "main",
  items: { rows: [], total: 0, offset: 0, limit: 100, sort: "code", dir: "asc", search: "", selected: null },
  cats: { rows: [], sort: "code", dir: "asc", selected: null },
  locs: { rows: [], sort: "location_code", dir: "asc", selected: null },
  register: { lines: [], txn: "S", member: "", tender: "cash", lastReceipt: null },
  reportKind: "recap",
  modalOpen: false,
  currentItem: null,
  currentPriceItem: null,
  refCode: "",
  refBack: "main",
  controllerBack: "main",
};

let auth;
let clockStarted = false;
let refreshStarted = false;
let itemsReqSeq = 0;
let writeBusy = false;
let ringBusy = false;

function setStatus(msg, isError = false) {
  const el = $("statusLine");
  if (!el) return;
  el.textContent = msg || "";
  el.style.color = isError ? "#8f1d16" : "#222";
}
function setPrompt(show, label = "Job =>:") {
  const line = $("promptLine");
  if (!line) return;
  line.classList.toggle("hidden", !show);
  if (label) $("promptLabel").textContent = label;
  if (show) setTimeout(() => $("promptInput")?.focus(), 20);
}
function setChoices(items) {
  const box = $("choiceBar");
  box.innerHTML = "";
  for (const it of items) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "choice-btn" + (it.primary ? " primary" : "");
    b.textContent = it.label;
    b.disabled = Boolean(it.disabled);
    b.addEventListener("click", () => it.onClick?.());
    box.appendChild(b);
  }
}
function closeModal() {
  $("modalRoot").innerHTML = "";
  state.modalOpen = false;
}
function openModal(title, bodyHtml, footerHtml = "") {
  state.modalOpen = true;
  $("modalRoot").innerHTML = `<div class="modal-backdrop"><div class="modal-card">
    <div class="modal-head"><h2>${esc(title)}</h2><button type="button" class="modal-close" id="modalClose">Close [Esc]</button></div>
    <div id="modalBody">${bodyHtml}</div>
    <div class="btn-row" id="modalFooter">${footerHtml}</div>
  </div></div>`;
  $("modalClose")?.addEventListener("click", closeModal);
  $("modalRoot").querySelector(".modal-backdrop")?.addEventListener("mousedown", (ev) => {
    if (ev.target.classList.contains("modal-backdrop")) closeModal();
  });
}
function isReadOnly() { return state.source === "app"; }
function canWrite() { return Boolean(state.session?.permissions?.canWriteInventory) && !isReadOnly(); }
function canAdmin() { return Boolean(state.session?.permissions?.canManageDatabases || state.session?.permissions?.canDeleteInventory); }

function renderSourceBar() {
  $("srcCopos").classList.toggle("active", state.source === "copos");
  $("srcApp").classList.toggle("active", state.source === "app");
  $("readonlyBar").classList.toggle("hidden", state.source !== "app");
  const c = state.info?.counts || {};
  const a = state.info?.app || {};
  $("sourceMeta").textContent = state.source === "copos"
    ? `CoPOS database: cloud D1 · items: ${c.items ?? "…"} · categories: ${c.categories ?? "…"} · locations: ${c.locations ?? "…"} · build 4.4 (clean-room)`
    : `App database (READ-ONLY): cloud Barcode Inventory · items: ${a.items ?? "…"} · databases: ${a.databases ?? "…"} · categories: ${a.categories ?? "…"} · derived view`;
}
async function loadState() {
  try {
    state.info = await auth.api("/api/copos/sim/state");
    renderSourceBar();
    return true;
  } catch (err) {
    if (err.status !== 401) setStatus(err.message || "Could not load simulator state.", true);
    return false;
  }
}

const PARENT = {
  main: null, database: "main", items: "database", categories: "database", locations: "database",
  inventory: "main", counts: "inventory", register: "main", reports: "main",
  pricing: "main", priceeditor: "pricing", margincalc: "other", pricingfiles: "pricing",
  system: "main", constants: "system", status: "system", backup: "system", disk: "system", itemcount: "system",
  other: "main", import: "other", export: "other", ie: "other", departments: "other", help: "main",
  reference: "main", controller: "main",
  mergeitems: "items", mergecats: "categories", replacetext: "inventory",
  receivables: "main", specialorders: "main", membership: "main", units: "database", inactivate: "inventory",
};
const COMMANDS = {
  "1": "register", "2": "receivables", "3": "reports", "3.1": "reports", "3.2": "reports",
  "3.4": "reports", "3.7": "reports", "3.12": "reports",
  "4": "database", "4.1": "items", "4.1.1": "mergeitems", "4.2": "categories", "4.2.1": "mergecats",
  "4.6": "locations", "4.7": "units",
  "5": "specialorders",
  "6": "inventory", "6.1": "inventory", "6.1.1": "counts", "6.1.2": "counts", "6.1.3": "counts",
  "6.2": "locations", "6.2.1": "locations", "6.5": "reports", "6.8": "export",
  "6.9": "replacetext", "6.10": "inactivate",
  "7": "membership",
  "8": "pricing", "8.1": "priceeditor", "8.2": "priceeditor", "8.9": "pricingfiles",
  "8.10.1": "priceeditor", "8.10.2": "reports", "8.10.7": "reports",
  "9": "system", "9.1": "constants", "9.8": "system", "9.8.1": "backup",
  "9.8.3": "disk", "9.10.6": "itemcount",
  "10": "other", "10.6": "import", "10.6.1": "import", "10.6.2": "export", "10.7": "export",
  "10.8.1": "margincalc", "10.9": "departments",
  "11": "help", "13": "controller", "controller": "controller",
};
function go(screen, opts = {}) {
  if (screen === "logout") { auth.logout(); return; }
  closeModal();
  state.current = screen;
  if (opts.reportKind) state.reportKind = opts.reportKind;
  renderScreen();
}
function back() {
  if (state.modalOpen) { closeModal(); return; }
  if (state.current === "reference") { go(state.refBack || "main"); return; }
  if (state.current === "controller") { go(state.controllerBack || "main"); return; }
  const parent = PARENT[state.current];
  if (parent) go(parent); else go("main");
}
function openReference(code, back = null) {
  if (state.current !== "reference") state.refBack = state.current;
  if (back) state.refBack = back;
  state.refCode = String(code || "");
  go("reference");
}
function openController(back = null) {
  if (state.current !== "reference" && state.current !== "controller") state.controllerBack = state.current;
  if (back) state.controllerBack = back;
  go("controller");
}

async function renderScreen() {
  if (!auth.requireAuth()) return;
  const screen = state.current;
  setPrompt(false);
  $("screen").innerHTML = `<div class="hint">Loading…</div>`;
  try {
    if (screen === "main") renderMainMenu();
    else if (screen === "database") renderSubMenu("4", "Database", [
      ["4.1", "ITEM — add / edit / query / merge / delete", "items", "Lookup, search, add, edit, delete and merge item maintenance"],
      ["4.2", "ITEM CATEGORY — add / edit / merge / delete", "categories", "Categories organize items within departments"],
      ["4.6", "IN-STORE LOCATION — locations file", "locations", "Aisle / shelf location codes and linear feet"],
      ["4.7", "Units of Sale (EA / LBS / …)", "units", "Units of sale reference (EA, LBS, OZ)"],
      ["4.11", "EMPLOYEES — EMPS####.TXT reference", "ref:4.11", "37-column employee import / security 1-9 reference"],
    ]);
    else if (screen === "inventory") renderSubMenu("6", "Inventory / Item", [
      ["6.1.1", "PERIODIC — ENTER MANY COUNTS", "counts", "Periodic inventory count screen"],
      ["6.1.2", "PERIODIC — ENTER SINGLE COUNTS", "counts", "Scan/type item code and enter counted quantity on hand"],
      ["6.1.3", "PERIODIC — EXPORT COUNT (INYYYYMM.TXT)", "counts", "Save a count snapshot and export the count file"],
      ["6.2.1", "LOCATION — ASSIGN LOCATIONS", "locations", "Locations file used by items"],
      ["6.5", "INVENTORY VALUATION / STATUS", "reports", "Stock value, item status and department summary", "valuation"],
      ["6.8", "EXPORT ITEMS (ITEMS001.TXT)", "export", "Export the ITEMS item file"],
      ["6.9", "REPLACE TEXT IN ITEMS", "replacetext", "Find and replace in descriptions, pack size or receipt description"],
      ["6.21", "EXPORT ITEMS (ITEMS###.TXT)", "ref:6.21", "74-column item template export reference"],
      ["6.26", "IMPORT INGREDIENTS", "ref:6.26", "Ingredient file (4 columns) reference"],
      ["6.10", "INACTIVATE ITEMS", "inactivate", "Set an item's Active field to N in 4.1 Item Edit"],
    ]);
    else if (screen === "pricing") renderSubMenu("8", "Pricing / Margin", [
      ["8.1", "ITEM PRICES — cost / margin / SRP", "priceeditor", "Change SRP/cost and schedule sale / member prices"],
      ["8.2", "SALE PRICES — sale price and date window", "priceeditor", "Change SRP/cost and schedule sale / member prices"],
      ["8.9", "PROCESS FILES — price change / sale files", "pricingfiles", "8.9.8 sale files (SA######.TXT); 8.9.9 price files (IPTMP###.TXT)"],
      ["8.10.1", "INQUIRIES — ITEM PRICES", "priceeditor", "Look up item pricing and sale schedules"],
      ["8.10.2", "INQUIRIES — ITEMS ON SALE", "reports", "Items with a sale price and active date window", "on-sale"],
      ["8.10.7", "INQUIRIES — ITEMS MISSING COST", "reports", "Active items missing a unit cost", "missing-cost"],
      ["8.8.1", "CAP / TPR SALE PRICE FILE", "ref:8.8.1", "11-column CAP/TPR template reference"],
      ["8.8.2", "TPR — TEMPORARY PRICE REDUCTION", "ref:8.8.2", "11-column TPR template reference"],
      ["8.9.8", "PROCESS SALE FILES (SA######.TXT)", "ref:8.9.8", "9-column sale file processing reference"],
      ["8.9.9", "PROCESS PRICE FILES (IPTMP###.TXT)", "ref:8.9.9", "7-column price change file reference"],
    ]);
    else if (screen === "system") renderSubMenu("9", "System Maintenance", [
      ["9.1", "CONFIGURATION — EDIT CONSTANTS", "constants", "Store name, tax rate and member discount rate"],
      ["9.8.1", "DATABASE — BACKUP / RESTORE (backup)", "backup", "Download a JSON backup snapshot of the CoPOS database"],
      ["9.8.3", "DATABASE — DISK USAGE", "disk", "Row counts and approximate database size"],
      ["9.10.6", "HIDDEN OPTIONS — ITEM COUNT", "itemcount", "Item, active and category counts"],
      ["9.4", "SERVER DEVICES — 15 stations max", "ref:9.4", "Device table: server #1, stations 100-114, N1/N2"],
      ["9.5", "CoPOS STATIONS — 100-114", "ref:9.5", "Station numbers and CoTERM key/channel"],
      ["9.8", "FILE TRANSFER PATHS — C: POS / D: USB", "ref:9.8", "File transfer paths and system constants #288/#328"],
      ["9.15", "DAILY EXPORT TABLE (USB)", "ref:9.15", "Automatic Daily Startup exports to USB / EXPORTD"],
      ["9.16", "EMAIL EXPORT TABLES (PDF/XLS)", "ref:9.16", "Prior-day email reports (requires #257)"],
      ["9.20", "SYSTEM PATH MAP", "ref:9.20", "Logical to DOS path mapping"],
      ["9.22", "EXPORT MEMBERS / PAYMENTS (MPMTS)", "ref:9.22", "MPMTS export / 60-column MEMBERS#.TXT"],
      ["9.24", "CUSTOM EXPORTS / IMPORTS", "ref:9.24", "Vendor-built custom import/export templates"]
    ]);
    else if (screen === "other") renderSubMenu("10", "Other / Custom / Controller", [
      ["10.6.1", "FILE IMPORT — CoPOS exports / templates", "import", "Import CoPOS exports, templates and .xlsx snapshots"],
      ["10.6.2", "FILE EXPORT — CoPOS-compatible files", "export", "Export CoPOS-compatible files"],
      ["10.8.1", "CALCULATORS — MARGIN / MARKUP", "margincalc", "Work out margin %, markup % and implied retail"],
      ["10.9", "DEPARTMENT LIST", "departments", "Departments and item counts"],
      ["10.10", "APP <-> CoPOS CATALOG AUDIT (clean-room)", "reports", "Compare app inventory vs CoPOS: missing items, cost/SRP/description mismatches", "reconcile"],
      ["10.5", "CoSAT — laptop inventory/remote register", "ref:10.5", "CoSAT SOA.LZH 4.4 / ITEMSI.TXT reference"],
      ["10.14", "REMOTE REGISTER / WEIGH STATION", "ref:10.14", "Legacy CoSAT and wireless CoTERM Remote Register reference"],
      ["10.17", "RENAME SALES / PRICING FILES", "ref:10.17", "Rename generated sales/pricing files"],
      ["10.20", "VIEW CONTROLLER STATUS", "ref:10.20", "Controller status from any station"],
      ["10.28", "VIEW CONTROLLER CHANNEL STATUS", "ref:10.28", "Device #115 CoPOS <-> Controller channel"],
      ["10.30", "VIEW LIST OF FILES ON USB", "ref:10.30", "Server USB file listing reference"],
      ["10.31", "CoPOS COMPANION", "ref:10.31", "Server-side Companion options 10.31.1-10.31.8"]
    ]);
    else if (screen === "items") await renderItems();
    else if (screen === "categories") await renderCategories();
    else if (screen === "locations") await renderLocations();
    else if (screen === "register") await renderRegister();
    else if (screen === "counts") await renderCounts();
    else if (screen === "reports") await renderReports();
    else if (screen === "priceeditor") await renderPriceEditor();
    else if (screen === "margincalc") renderMarginCalc();
    else if (screen === "pricingfiles") await renderPricingFiles();
    else if (screen === "constants") await renderConstants();
    else if (screen === "status") await renderStatus();
    else if (screen === "backup") await renderBackupScreen();
    else if (screen === "disk") await renderDiskUsage();
    else if (screen === "itemcount") await renderItemCount();
    else if (screen === "departments") await renderDepartments();
    else if (screen === "mergeitems") await renderMergeItems();
    else if (screen === "mergecats") await renderMergeCategories();
    else if (screen === "replacetext") renderReplaceText();
    else if (screen === "import") await renderFileScreen("import");
    else if (screen === "export") await renderFileScreen("export");
    else if (screen === "ie") await renderImportExport();
    else if (screen === "units") renderScope("4.7) Units of Sale", "CoPOS units of sale used by this simulator: EA (each), LBS (pounds), OZ.\nRandom-weight categories default to LBS; other items default to EA.");
    else if (screen === "inactivate") renderScope("6.10) Inactivate Items", "Set an item's Active field to N in 4.1 Item Edit.\nInactive items are hidden from register lookups and item queries.");
    else if (screen === "receivables") renderScope("2) Receivables (IOUs)", "Receivables / IOUs (menu 2) are not modeled by this clean-room clone.\nCoPOS tracks member IOUs, payouts and statements here.");
    else if (screen === "specialorders") renderScope("5) Special Orders", "Special Orders (menu 5) are not modeled by this clean-room clone.");
    else if (screen === "membership") renderScope("7) Membership", "Membership (menu 7: sales/equity/patronage reports) is not modeled by this clean-room clone.");
    else if (screen === "help") renderHelp();
    else if (screen === "reference") renderReference();
    else if (screen === "controller") await renderController();
    else go("main");
  } catch (err) {
    if (err.status === 401) return;
    $("screen").innerHTML = `<div class="screen-note">${esc(err.message || "Screen failed to load.")}</div>`;
    setStatus(err.message || "Error", true);
  }
}

function setHeader(id, title) {
  $("screenId").textContent = id;
  $("screenTitle").textContent = title;
}

// ---------------------------------------------------------------------------
// Main / submenus
// ---------------------------------------------------------------------------
function renderMainMenu() {
  setHeader("[4.4]", ">>> CoPOS - Main Menu <<<");
  setPrompt(true, "Job =>:");
  setChoices([]);
  $("screen").innerHTML = `<div class="menu-box">
    <div class="menu-title">&lt;&lt;&lt;&lt; CoPOS - Main Menu &gt;&gt;&gt;&gt;</div>
    <div class="menu-sub">[F10] Help · 855-772-6767 · clean-room simulator on store.example.invalid/co-pos</div>
    <div class="menu-list" id="mainMenuList"></div>
    <div class="menu-sub" style="margin-top:14px">Type an option number in Job =&gt;: or click a line. Esc goes back; .Q / 12 logs out; .v version; .O export filenames; 13 Controller.</div>
  </div>`;
  const items = [
    ["*1)", "Register", () => go("register")],
    ["*2)", "Receivables (IOUs)", () => go("receivables")],
    ["*3)", "Reports/Labels/Graphs", () => go("reports")],
    ["*4)", "Database", () => go("database")],
    ["*5)", "Special Orders", () => go("specialorders")],
    ["*6)", "Inventory/Item", () => go("inventory")],
    ["*7)", "Membership", () => go("membership")],
    ["*8)", "Pricing/Margin", () => go("pricing")],
    ["*9)", "System Maintenance", () => go("system")],
    ["*10)", "Other/Custom/Controller", () => go("other")],
    ["*11)", "Help and Resources", () => go("help")],
    ["13)", "Controller (server console)", () => openController("main")],
    ["12)", "LOG OUT", () => auth.logout()],
  ];
  const list = $("mainMenuList");
  for (const [n, label, fn] of items) {
    const b = document.createElement("button");
    b.type = "button"; b.className = "menu-item";
    b.innerHTML = `<span class="num">${esc(n)}</span><span>${esc(label)}</span>`;
    b.addEventListener("click", fn);
    list.appendChild(b);
  }
  setStatus("Main menu ready.");
}
function renderSubMenu(id, title, entries) {
  setHeader(`[${id}]`, `>>> ${title} <<<`);
  setPrompt(true, "Option =>:");
  setChoices([{ label: "Back", onClick: back }, { label: "Main Menu", onClick: () => go("main") }]);
  $("screen").innerHTML = `<div class="menu-box">
    <div class="menu-title">&lt;&lt;&lt;&lt; ${esc(title)} &gt;&gt;&gt;&gt;</div>
    <div class="menu-list" id="subMenuList"></div>
  </div>`;
  const list = $("subMenuList");
  for (const [numText, label, target, desc, reportKind] of entries) {
    const b = document.createElement("button");
    b.type = "button"; b.className = "menu-item";
    b.innerHTML = `<span class="num">${esc(numText)})</span><span>${esc(label)}<br><span class="hint" style="color:var(--dim);font-size:11px">${esc(desc || "")}</span></span>`;
    b.addEventListener("click", () => {
      if (String(target || "").startsWith("ref:")) openReference(target.slice(4));
      else go(target, reportKind ? { reportKind } : {});
    });
    list.appendChild(b);
  }
  setStatus(`Select an option (${id}.x).`);
}

// ---------------------------------------------------------------------------
// 4.1 Items table (server-side sort/search/paging, clickable headings)
// ---------------------------------------------------------------------------
const ITEM_TABLE_COLS = [
  { col: "code", label: "Item Code", numeric: false },
  { col: "description", label: "Description", numeric: false },
  { col: "dept", label: "Dept", numeric: true },
  { col: "category", label: "Category", numeric: false },
  { col: "brand", label: "Brand", numeric: false },
  { col: "cost", label: "Cost", numeric: true },
  { col: "srp", label: "SRP", numeric: true },
  { col: "qoh", label: "QOH", numeric: true },
  { col: "active", label: "Act", numeric: false },
  { col: "item_int", label: "Int#", numeric: true },
  { col: "src", label: "Source DB", numeric: false },
];

function itemCellValue(r, col) {
  if (col === "code") return r.code ?? "";
  if (col === "description") return r.description ?? "";
  if (col === "dept") return r.department ?? "";
  if (col === "category") return r.category_code || r.category_display || "";
  if (col === "brand") return r.brand_display || r.brand_code || "";
  if (col === "cost") return money(r.unit_cost);
  if (col === "srp") return money(r.unit_srp);
  if (col === "qoh") return num(r.qty_on_hand);
  if (col === "active") return r.active || "Y";
  if (col === "item_int") return r.item_int ?? "";
  if (col === "src") return r.source_db || "CoPOS";
  return "";
}

function setItemsChoices() {
  const ro = isReadOnly();
  setChoices([
    { label: "Add", onClick: () => openItemEditor(null), disabled: ro || !canWrite() },
    { label: "Edit", onClick: () => editSelectedItem(), disabled: !state.items.selected },
    { label: "Merge", onClick: () => go("mergeitems"), disabled: ro || !canWrite() },
    { label: "Delete", onClick: () => deleteSelectedItem(), disabled: ro || !canAdmin() || !state.items.selected },
    { label: "Back", onClick: () => go("database") },
    { label: "Main Menu", onClick: () => go("main") },
  ]);
}

async function renderItems() {
  setHeader("[4.1]", ">>> Item Database (with Query) <<<");
  setPrompt(false);
  const ro = isReadOnly();
  setItemsChoices();
  const st = state.items;
  $("screen").innerHTML = `
    ${ro ? `<div class="screen-note">APP DATABASE (READ-ONLY) — showing cloud Barcode Inventory products as CoPOS items (derived category/brand codes, dept 1, SRP from srp). Editing is disabled; switch SOURCE to CoPOS database to edit.</div>` : ""}
    <div class="toolbar">
      <label for="itemSearch">Query / Find:</label>
      <input id="itemSearch" class="term-input" type="text" value="${esc(st.search)}" placeholder="code, description, brand, category">
      <button type="button" id="itemSearchBtn" class="term-btn">Search</button>
      <button type="button" id="itemClearBtn" class="term-btn secondary">Clear</button>
      <span class="spacer"></span>
      <span class="nav-pages">
        <button type="button" id="itemsPrev" class="term-btn secondary">◀ Prev</button>
        <span id="itemsRange"></span>
        <button type="button" id="itemsNext" class="term-btn secondary">Next ▶</button>
      </span>
      <span id="itemsCount" class="count-label"></span>
    </div>
    <div class="table-wrap">
      <table class="data-table" id="itemsTable">
        <thead><tr id="itemsHead"></tr></thead>
        <tbody id="itemsBody"><tr><td colspan="11">Loading…</td></tr></tbody>
      </table>
    </div>
    <div class="hint" style="margin-top:6px">Click a column heading to sort ascending / descending (▲/▼). Double-click a row to open the item editor. Sort/search run on the full database; 100 rows per page.</div>`;
  $("itemSearchBtn").addEventListener("click", () => {
    st.search = $("itemSearch").value.trim(); st.offset = 0; loadItems();
  });
  $("itemSearch").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") { st.search = $("itemSearch").value.trim(); st.offset = 0; loadItems(); }
  });
  $("itemClearBtn").addEventListener("click", () => { $("itemSearch").value = ""; st.search = ""; st.offset = 0; loadItems(); });
  $("itemsPrev").addEventListener("click", () => { if (st.offset > 0) { st.offset = Math.max(0, st.offset - st.limit); loadItems(); } });
  $("itemsNext").addEventListener("click", () => { if (st.offset + st.limit < st.total) { st.offset += st.limit; loadItems(); } });
  renderItemsHead();
  await loadItems();
}

function renderItemsHead() {
  const st = state.items;
  const head = $("itemsHead");
  if (!head) return;
  head.innerHTML = ITEM_TABLE_COLS.map((c) => {
    const arrow = st.sort === c.col ? (st.dir === "asc" ? " ▲" : " ▼") : "";
    return `<th data-col="${c.col}" class="${st.sort === c.col ? "sorted" : ""}" title="Click to sort by ${esc(c.label)}">${esc(c.label)}${arrow}</th>`;
  }).join("");
  head.querySelectorAll("th").forEach((th) => {
    th.addEventListener("click", () => {
      const col = th.dataset.col;
      if (st.sort === col) st.dir = st.dir === "asc" ? "desc" : "asc";
      else { st.sort = col; st.dir = "asc"; }
      st.offset = 0;
      renderItemsHead();
      loadItems();
    });
  });
}

async function loadItems() {
  const st = state.items;
  const seq = ++itemsReqSeq;
  const params = new URLSearchParams({
    source: state.source, search: st.search, sort: st.sort, dir: st.dir,
    limit: String(st.limit), offset: String(st.offset),
  });
  try {
    const data = await auth.api(`/api/copos/sim/items?${params}`);
    if (seq !== itemsReqSeq || state.current !== "items") return;
    const fetched = data.items || [];
    st.total = Number(data.total || 0);
    // Deleting the last row of the last page can leave offset past the end.
    if (!fetched.length && st.offset > 0 && st.total > 0 && st.offset >= st.total) {
      st.offset = Math.max(0, Math.floor((st.total - 1) / st.limit) * st.limit);
      return loadItems();
    }
    st.rows = fetched;
    renderItemsBody();
    renderItemsHead();
    const countEl = $("itemsCount");
    if (countEl) countEl.textContent = `${st.total} item(s) found`;
    const rangeEl = $("itemsRange");
    if (rangeEl) {
      if (!st.total) rangeEl.textContent = "0–0 of 0";
      else rangeEl.textContent = `${st.offset + 1}–${Math.min(st.offset + st.rows.length, st.total)} of ${st.total}`;
    }
    const prev = $("itemsPrev"), next = $("itemsNext");
    if (prev) prev.disabled = st.offset <= 0;
    if (next) next.disabled = st.offset + st.limit >= st.total;
  } catch (err) {
    if (err.status === 401 || seq !== itemsReqSeq) return;
    const body = $("itemsBody");
    if (body) body.innerHTML = `<tr><td colspan="11">${esc(err.message)}</td></tr>`;
  }
}

function renderItemsBody() {
  const st = state.items;
  const body = $("itemsBody");
  if (!body) return;
  if (!st.rows.length) {
    body.innerHTML = `<tr><td colspan="11">No items match. ${st.search ? "Clear the search or try another term." : "Import a CoPOS file from menu 10.6."}</td></tr>`;
    return;
  }
  body.innerHTML = st.rows.map((r) => {
    const code = r.code ?? "";
    const qoh = r.qty_on_hand;
    const isNeg = qoh !== null && qoh !== undefined && Number(qoh) < 0;
    const inactive = String(r.active || "Y").toUpperCase() === "N";
    const selected = st.selected === code ? " selected" : "";
    const cls = (inactive ? " inactive" : "") + selected;
    return `<tr data-code="${esc(code)}" class="${cls.trim()}" tabindex="0">${ITEM_TABLE_COLS.map((c) => {
      const v = itemCellValue(r, c.col);
      const title = String(v ?? "");
      if (c.col === "qoh") return `<td class="${isNeg ? "qoh-neg" : ""}" title="${esc(title)}">${esc(v)}</td>`;
      return `<td title="${esc(title)}">${esc(v)}</td>`;
    }).join("")}</tr>`;
  }).join("");
  body.querySelectorAll("tr[data-code]").forEach((tr) => {
    tr.addEventListener("click", () => {
      st.selected = tr.dataset.code;
      body.querySelectorAll("tr").forEach((x) => x.classList.toggle("selected", x === tr));
      setItemsChoices();
    });
    tr.addEventListener("dblclick", () => {
      const row = state.items.rows.find((r) => r.code === tr.dataset.code);
      if (row) openItemEditor(row, isReadOnly() || !canWrite());
    });
  });
  const selectedRow = st.rows.find((r) => r.code === st.selected);
  if (!selectedRow) {
    st.selected = null;
    if (state.current === "items") setItemsChoices();
  }
}

async function editSelectedItem() {
  if (!state.items.selected) { setStatus("Select a row first.", true); return; }
  try {
    const data = await auth.api(`/api/copos/sim/items/${encodeURIComponent(state.items.selected)}?source=${state.source}`);
    openItemEditor(data.item, isReadOnly() || !canWrite());
  } catch (err) {
    setStatus(err.message, true);
  }
}
async function deleteSelectedItem() {
  const code = state.items.selected;
  if (!code) { setStatus("Select a row first.", true); return; }
  if (!window.confirm(`Delete item ${code}? This cannot be undone.`)) return;
  try {
    await auth.api(`/api/copos/sim/items/${encodeURIComponent(code)}?source=copos`, { method: "DELETE" });
    state.items.selected = null;
    setStatus(`Item ${code} deleted.`);
    await loadState();
    await loadItems();
  } catch (err) {
    setStatus(err.message, true);
  }
}

const EDITOR_FIELDS = [
  ["code", "UPC/PLU", "text", 1, true], ["description", "Description", "text", 2],
  ["department", "Department #", "text", 1], ["category_code", "Item Category Code", "text", 1],
  ["brand_code", "Brand Code", "text", 1], ["vendor_code", "Vendor Code", "text", 1],
  ["vendor_sku", "Vendor# (SKU)", "text", 1], ["pack_size", "Pack Size", "text", 1],
  ["item_units", "Item Units", "text", 1], ["location", "Location", "text", 1],
  ["receipt_desc", "Receipt Desc", "text", 2], ["unit_cost", "Unit Cost", "number", 1],
  ["margin", "Margin", "number", 1], ["unit_srp", "Unit SRP", "number", 1],
  ["case_cost", "Case Cost", "number", 1], ["case_retail", "Case Retail", "number", 1],
  ["qty_case", "Qty/Case", "number", 1], ["break_pack", "Break Pack", "text", 1],
  ["single_item_price", "Single Item Price", "number", 1], ["member_price", "Member Only Price", "number", 1],
  ["bottle_deposit", "Bottle Deposit", "number", 1], ["tare_weight", "Tare Weight", "number", 1],
  ["expiry_days", "Expiry Days", "number", 1], ["qty_on_hand", "Inventory QOH", "number", 1],
  ["reorder_level", "Reorder Level", "number", 1], ["ideal_level", "Ideal Level", "number", 1],
  ["item_int", "Item Int#", "number", 1], ["sale_price", "Sale Unit Price", "number", 1],
  ["sale_cost", "Sale Unit Cost", "number", 1], ["sale_starts", "Sale Starts", "date", 1],
  ["sale_ends", "Sale Ends", "date", 1], ["member_sale_price", "Member Sale Price", "number", 1],
  ["member_sale_starts", "Member Sale Starts", "date", 1], ["member_sale_ends", "Member Sale Ends", "date", 1],
  ["age_minimum", "Age Minimum", "text", 1], ["flyer_type", "Flyer Type", "text", 1],
  ["shelf_tag_status", "Shelf Tag Status", "text", 1], ["signage_text", "Signage Text", "text", 2],
  ["allergen_string", "Allergen String", "text", 2],
  ["food_item", "Food Item Y/N", "yn", 1], ["random_weight", "Random Wt Y/N", "yn", 1],
  ["ebt_eligible", "EBT Eligible Y/N", "yn", 1], ["discountable", "Discountable Y/N", "yn", 1],
  ["taxable", "Taxable (Y/N/Y2…)", "text", 1], ["shelf_tags", "Shelf Tags Y/N", "yn", 1],
  ["hotlist", "Hotlist Y/N", "yn", 1], ["active", "Active Y/N", "yn", 1],
  ["sale_with_member_disc", "Sale w/ Member Disc.", "yn", 1],
  ["sale_members_only", "Members Only Sale", "yn", 1],
  ["member_sale_with_disc", "M/O Sale w/ Disc.", "yn", 1],
];

function editorInput(key, label, type, span, isCode, value, disabled) {
  const id = `ef_${key}`;
  let input;
  if (type === "yn") {
    const options = ["Y", "N"].map((v) => `<option value="${v}" ${String(value || "").toUpperCase() === v ? "selected" : ""}>${v}</option>`).join("");
    const custom = value && !["Y", "N"].includes(String(value).toUpperCase()) ? `<option value="${esc(value)}" selected>${esc(value)}</option>` : "";
    input = `<select id="${id}" ${disabled ? "disabled" : ""}>${options}${custom}</select>`;
  } else if (type === "date") {
    const iso = parseDateIso(value || "");
    input = `<input id="${id}" type="date" value="${esc(iso)}" ${disabled ? "disabled" : ""}>`;
  } else if (type === "number") {
    const v = value === null || value === undefined ? "" : value;
    input = `<input id="${id}" type="number" step="any" value="${esc(v)}" ${disabled ? "disabled" : ""}>`;
  } else {
    input = `<input id="${id}" type="text" value="${esc(value ?? "")}" ${disabled || (isCode && key === "code" && state.editingExisting) ? "readonly" : ""}>`;
  }
  return `<label class="${span === 2 ? "span2" : ""}">${esc(label)}${input}</label>`;
}

function openItemEditor(item, readOnly = false) {
  const creating = !item;
  state.editingExisting = !creating;
  const data = creating ? {
    ...ITEM_DEFAULTS, code: "", description: "", category_code: "", brand_code: "", vendor_code: "",
    vendor_sku: "", pack_size: "", receipt_desc: "", location: "", item_units: "EA",
    department: "1", food_item: "Y", random_weight: "N", ebt_eligible: "Y", discountable: "Y",
    taxable: "N", shelf_tags: "Y", hotlist: "N", active: "Y", item_int: "", qty_on_hand: "",
    sale_with_member_disc: "N", sale_members_only: "N", member_sale_with_disc: "N",
  } : { ...item };
  const fieldsHtml = `<div class="form-grid">${EDITOR_FIELDS.map(([key, label, type, span]) =>
    editorInput(key, label, type, span, true, data[key] ?? "", readOnly)).join("")}</div>`;
  const footer = readOnly
    ? `<button type="button" class="term-btn" id="itemCloseBtn">Close</button>`
    : `<button type="button" class="term-btn primary" id="itemSaveBtn">${creating ? "Add Item" : "Save Item"}</button>
       ${!creating && canAdmin() ? `<button type="button" class="term-btn danger" id="itemDeleteBtn">Delete</button>` : ""}
       <button type="button" class="term-btn secondary" id="itemCancelBtn">Cancel</button>
       <span class="hint" id="itemEditorMsg"></span>`;
  openModal(creating ? "Add CoPOS Item" : `Item ${data.code}${readOnly ? " (read-only)" : ""}`, fieldsHtml, footer);
  $("itemCloseBtn")?.addEventListener("click", closeModal);
  $("itemCancelBtn")?.addEventListener("click", closeModal);
  $("itemSaveBtn")?.addEventListener("click", async () => {
    if (writeBusy) return;
    writeBusy = true;
    const btn = $("itemSaveBtn"); if (btn) btn.disabled = true;
    const payload = {};
    for (const [key, , type] of EDITOR_FIELDS) {
      const el = $(`ef_${key}`);
      if (!el) continue;
      payload[key] = el.value;
    }
    try {
      $("itemEditorMsg").textContent = "Saving…";
      const res = await auth.api("/api/copos/sim/items", {
        method: "POST", body: { original_code: creating ? "" : data.code, data: payload },
      });
      closeModal();
      state.items.selected = res.item?.code || payload.code;
      setStatus(`Item ${res.item?.code || payload.code} ${res.created ? "added" : "saved"}.`);
      await loadState();
      if (state.current === "items") await loadItems();
      else await renderScreen();
    } catch (err) {
      const msg = $("itemEditorMsg");
      if (msg) msg.textContent = err.message || "Save failed.";
      setStatus(err.message || "Save failed.", true);
    } finally {
      writeBusy = false;
      const b = $("itemSaveBtn"); if (b) b.disabled = false;
    }
  });
  $("itemDeleteBtn")?.addEventListener("click", async () => {
    if (writeBusy) return;
    if (!window.confirm(`Delete item ${data.code}? This cannot be undone.`)) return;
    writeBusy = true;
    const btn = $("itemDeleteBtn"); if (btn) btn.disabled = true;
    try {
      await auth.api(`/api/copos/sim/items/${encodeURIComponent(data.code)}?source=copos`, { method: "DELETE" });
      closeModal(); state.items.selected = null;
      setStatus(`Item ${data.code} deleted.`);
      await loadState();
      await loadItems();
    } catch (err) {
      const msg = $("itemEditorMsg"); if (msg) msg.textContent = err.message;
      setStatus(err.message, true);
    } finally {
      writeBusy = false;
      const b = $("itemDeleteBtn"); if (b) b.disabled = false;
    }
  });
}

// ---------------------------------------------------------------------------
// 4.2 Categories
// ---------------------------------------------------------------------------
function sortRowsClient(rows, getter, numeric, desc) {
  const non = [];
  const blank = [];
  for (const r of rows) {
    let v;
    try { v = getter(r); } catch (_) { v = null; }
    if (v === null || v === undefined || (typeof v === "string" && !v.trim())) blank.push(r);
    else non.push([v, r]);
  }
  non.sort((a, b) => {
    let av = a[0], bv = b[0];
    if (numeric) { av = parseNumber(av); bv = parseNumber(bv); av = av === null ? -Infinity : av; bv = bv === null ? -Infinity : bv; }
    else { av = String(av).toLowerCase(); bv = String(bv).toLowerCase(); }
    const cmp = av < bv ? -1 : av > bv ? 1 : 0;
    return desc ? -cmp : cmp;
  });
  return [...non.map((p) => p[1]), ...blank];
}

const CAT_TABLE_COLS = [
  { col: "code", label: "Category Code", numeric: false },
  { col: "description", label: "Description", numeric: false },
  { col: "food", label: "Food Items", numeric: false },
  { col: "rw", label: "R/Wt Items", numeric: false },
  { col: "margin", label: "Margin", numeric: true },
  { col: "int", label: "Int#", numeric: true },
];
function catValue(r, col) {
  if (col === "code") return r.code || "";
  if (col === "description") return r.description || "";
  if (col === "food") return r.food_item || "";
  if (col === "rw") return r.random_weight || "";
  if (col === "margin") return num(r.margin);
  if (col === "int") return r.category_int ?? "";
  return "";
}

async function loadCategoriesData() {
  const data = await auth.api(`/api/copos/sim/categories?source=${state.source}`);
  const st = state.cats;
  const getter = {
    code: (r) => r.code, description: (r) => r.description, food: (r) => r.food_item,
    rw: (r) => r.random_weight, margin: (r) => r.margin, int: (r) => r.category_int,
  }[st.sort] || ((r) => r.code);
  const numeric = ["margin", "int"].includes(st.sort);
  st.rows = sortRowsClient(data.categories || [], getter, numeric, st.dir === "desc");
}

async function renderCategories() {
  setHeader("[4.2]", ">>> Item Category Database (with Query) <<<");
  const ro = isReadOnly();
  setChoices([
    { label: "Add", onClick: () => openCategoryEditor(null), disabled: ro || !canWrite() },
    { label: "Edit", onClick: () => editSelectedCategory(), disabled: !state.cats.selected },
    { label: "Merge", onClick: () => go("mergecats"), disabled: ro || !canWrite() },
    { label: "Delete", onClick: () => deleteSelectedCategory(), disabled: ro || !canAdmin() || !state.cats.selected },
    { label: "Back", onClick: () => go("database") },
    { label: "Main Menu", onClick: () => go("main") },
  ]);
  $("screen").innerHTML = `
    ${ro ? `<div class="screen-note">APP DATABASE (READ-ONLY) — derived category codes/names from cloud Barcode Inventory products.</div>` : ""}
    <div class="table-wrap">
      <table class="data-table"><thead><tr id="catsHead"></tr></thead><tbody id="catsBody"><tr><td colspan="6">Loading…</td></tr></tbody></table>
    </div>
    <div class="hint" style="margin-top:6px">Click a heading to sort. Category codes are max 8 chars, descriptions max 30 chars.</div>`;
  await loadCategoriesData();
  renderCategoriesTable();
}

function renderCategoriesTable() {
  const st = state.cats;
  const head = $("catsHead"), body = $("catsBody");
  if (!head || !body) return;
  head.innerHTML = CAT_TABLE_COLS.map((c) => {
    const arrow = st.sort === c.col ? (st.dir === "asc" ? " ▲" : " ▼") : "";
    return `<th data-col="${c.col}" class="${st.sort === c.col ? "sorted" : ""}">${esc(c.label)}${arrow}</th>`;
  }).join("");
  head.querySelectorAll("th").forEach((th) => th.addEventListener("click", () => {
    const col = th.dataset.col;
    if (st.sort === col) st.dir = st.dir === "asc" ? "desc" : "asc";
    else { st.sort = col; st.dir = "asc"; }
    loadCategoriesData().then(renderCategoriesTable);
  }));
  if (!st.rows.length) {
    body.innerHTML = `<tr><td colspan="6">No categories yet. ${isReadOnly() ? "" : "Use Add to create one, or import ITMCAT.TXT from 10.6."}</td></tr>`;
    return;
  }
  body.innerHTML = st.rows.map((r) => `<tr data-code="${esc(r.code)}" class="${st.selected === r.code ? "selected" : ""}">${CAT_TABLE_COLS.map((c) => `<td>${esc(catValue(r, c.col))}</td>`).join("")}</tr>`).join("");
  body.querySelectorAll("tr[data-code]").forEach((tr) => {
    tr.addEventListener("click", () => {
      st.selected = tr.dataset.code;
      body.querySelectorAll("tr").forEach((x) => x.classList.toggle("selected", x === tr));
      setChoices([
        { label: "Add", onClick: () => openCategoryEditor(null), disabled: isReadOnly() || !canWrite() },
        { label: "Edit", onClick: () => editSelectedCategory(), disabled: !state.cats.selected },
        { label: "Merge", onClick: () => go("mergecats"), disabled: isReadOnly() || !canWrite() },
        { label: "Delete", onClick: () => deleteSelectedCategory(), disabled: isReadOnly() || !canAdmin() || !state.cats.selected },
        { label: "Back", onClick: () => go("database") },
        { label: "Main Menu", onClick: () => go("main") },
      ]);
    });
    tr.addEventListener("dblclick", () => {
      const row = st.rows.find((r) => r.code === tr.dataset.code);
      if (row) openCategoryEditor(row, isReadOnly() || !canWrite());
    });
  });
}
function editSelectedCategory() {
  const row = state.cats.rows.find((r) => r.code === state.cats.selected);
  if (!row) { setStatus("Select a category first.", true); return; }
  openCategoryEditor(row, isReadOnly() || !canWrite());
}
function openCategoryEditor(cat, readOnly = false) {
  const creating = !cat;
  const d = cat ? { ...cat } : { code: "", description: "", food_item: "Y", random_weight: "N", margin: "" };
  const dis = readOnly ? "disabled" : "";
  openModal(creating ? "Add Category" : `Category ${d.code}${readOnly ? " (read-only)" : ""}`, `<div class="form-grid">
    <label>Category Code (max 8)<input id="cf_code" maxlength="8" value="${esc(d.code || "")}" ${readOnly || !creating ? "readonly" : ""}></label>
    <label class="span2">Description (max 30)<input id="cf_description" maxlength="30" value="${esc(d.description || "")}" ${dis}></label>
    <label>Food Item<select id="cf_food" ${dis}><option value="Y" ${String(d.food_item || "Y").toUpperCase() !== "N" ? "selected" : ""}>Y</option><option value="N" ${String(d.food_item || "").toUpperCase() === "N" ? "selected" : ""}>N</option></select></label>
    <label>Random Weight<select id="cf_rw" ${dis}><option value="N" ${String(d.random_weight || "N").toUpperCase() !== "Y" ? "selected" : ""}>N</option><option value="Y" ${String(d.random_weight || "").toUpperCase() === "Y" ? "selected" : ""}>Y</option></select></label>
    <label>Default Margin<input id="cf_margin" type="number" step="any" value="${esc(d.margin ?? "")}" ${dis}></label>
  </div>`, readOnly
    ? `<button type="button" class="term-btn" id="cf_close">Close</button>`
    : `<button type="button" class="term-btn primary" id="cf_save">Save Category</button>
       ${!creating && canAdmin() ? `<button type="button" class="term-btn danger" id="cf_delete">Delete</button>` : ""}
       <button type="button" class="term-btn secondary" id="cf_cancel">Cancel</button><span id="cf_msg" class="hint"></span>`);
  $("cf_close")?.addEventListener("click", closeModal);
  $("cf_cancel")?.addEventListener("click", closeModal);
  $("cf_save")?.addEventListener("click", async () => {
    if (writeBusy) return;
    writeBusy = true;
    const btn = $("cf_save"); if (btn) btn.disabled = true;
    try {
      $("cf_msg").textContent = "Saving…";
      const res = await auth.api("/api/copos/sim/categories", {
        method: "POST", body: { original_code: creating ? "" : d.code, data: {
          code: $("cf_code").value, description: $("cf_description").value,
          food_item: $("cf_food").value, random_weight: $("cf_rw").value, margin: $("cf_margin").value,
        } },
      });
      closeModal(); state.cats.selected = res.category?.code || null;
      setStatus(`Category ${res.category?.code || ""} ${res.created ? "added" : "saved"}.`);
      await loadState(); await renderCategories();
    } catch (err) { $("cf_msg").textContent = err.message; setStatus(err.message, true); }
    finally { writeBusy = false; const b = $("cf_save"); if (b) b.disabled = false; }
  });
  $("cf_delete")?.addEventListener("click", async () => {
    if (writeBusy) return;
    if (!window.confirm(`Delete category ${d.code}?`)) return;
    writeBusy = true;
    const btn = $("cf_delete"); if (btn) btn.disabled = true;
    try {
      await auth.api(`/api/copos/sim/categories/${encodeURIComponent(d.code)}`, { method: "DELETE" });
      closeModal(); state.cats.selected = null; setStatus(`Category ${d.code} deleted.`);
      await loadState(); await renderCategories();
    } catch (err) { $("cf_msg").textContent = err.message; setStatus(err.message, true); }
    finally { writeBusy = false; const b = $("cf_delete"); if (b) b.disabled = false; }
  });
}
async function deleteSelectedCategory() {
  const code = state.cats.selected;
  if (!code) { setStatus("Select a category first.", true); return; }
  if (!window.confirm(`Delete category ${code}?`)) return;
  try {
    await auth.api(`/api/copos/sim/categories/${encodeURIComponent(code)}`, { method: "DELETE" });
    state.cats.selected = null; setStatus(`Category ${code} deleted.`);
    await loadState(); await renderCategories();
  } catch (err) { setStatus(err.message, true); }
}

// ---------------------------------------------------------------------------
// 4.6 Locations
// ---------------------------------------------------------------------------
async function loadLocationsData() {
  if (isReadOnly()) { state.locs.rows = []; return; }
  const data = await auth.api("/api/copos/sim/locations");
  const st = state.locs;
  const getter = {
    location_code: (r) => r.location_code, description: (r) => r.description, linear_feet: (r) => r.linear_feet,
  }[st.sort] || ((r) => r.location_code);
  st.rows = sortRowsClient(data.locations || [], getter, st.sort === "linear_feet", st.dir === "desc");
}
async function renderLocations() {
  setHeader("[4.6]", ">>> In-Store Location File <<<");
  const ro = isReadOnly();
  setChoices([
    { label: "Add", onClick: () => openLocationEditor(null), disabled: ro || !canWrite() },
    { label: "Edit", onClick: () => editSelectedLocation(), disabled: !state.locs.selected },
    { label: "Delete", onClick: () => deleteSelectedLocation(), disabled: ro || !canAdmin() || !state.locs.selected },
    { label: "Back", onClick: () => go("database") },
    { label: "Main Menu", onClick: () => go("main") },
  ]);
  $("screen").innerHTML = `
    ${ro ? `<div class="screen-note">APP DATABASE (READ-ONLY) — the app catalog has no in-store location table.</div>` : ""}
    <div class="table-wrap"><table class="data-table"><thead><tr id="locsHead"></tr></thead><tbody id="locsBody"><tr><td colspan="3">Loading…</td></tr></tbody></table></div>
    <div class="hint" style="margin-top:6px">Location Code (for item's Location field), Description, Linear Feet. Click headings to sort.</div>`;
  await loadLocationsData();
  renderLocationsTable();
}
function renderLocationsTable() {
  const st = state.locs, head = $("locsHead"), body = $("locsBody");
  if (!head || !body) return;
  const cols = [{ col: "location_code", label: "Location Code" }, { col: "description", label: "Description" }, { col: "linear_feet", label: "Linear Feet" }];
  head.innerHTML = cols.map((c) => {
    const arrow = st.sort === c.col ? (st.dir === "asc" ? " ▲" : " ▼") : "";
    return `<th data-col="${c.col}" class="${st.sort === c.col ? "sorted" : ""}">${esc(c.label)}${arrow}</th>`;
  }).join("");
  head.querySelectorAll("th").forEach((th) => th.addEventListener("click", () => {
    const col = th.dataset.col;
    if (st.sort === col) st.dir = st.dir === "asc" ? "desc" : "asc";
    else { st.sort = col; st.dir = "asc"; }
    loadLocationsData().then(renderLocationsTable);
  }));
  if (!st.rows.length) {
    body.innerHTML = `<tr><td colspan="3">${isReadOnly() ? "No locations in App database mode." : "No locations yet. Use Add or import a location file."}</td></tr>`;
    return;
  }
  body.innerHTML = st.rows.map((r) => `<tr data-code="${esc(r.location_code)}" class="${st.selected === r.location_code ? "selected" : ""}">
    <td>${esc(r.location_code)}</td><td>${esc(r.description || "")}</td><td>${esc(num(r.linear_feet))}</td></tr>`).join("");
  body.querySelectorAll("tr[data-code]").forEach((tr) => {
    tr.addEventListener("click", () => {
      st.selected = tr.dataset.code;
      body.querySelectorAll("tr").forEach((x) => x.classList.toggle("selected", x === tr));
    });
    tr.addEventListener("dblclick", () => {
      const row = st.rows.find((r) => r.location_code === tr.dataset.code);
      if (row) openLocationEditor(row, isReadOnly() || !canWrite());
    });
  });
}
function editSelectedLocation() {
  const row = state.locs.rows.find((r) => r.location_code === state.locs.selected);
  if (!row) { setStatus("Select a location first.", true); return; }
  openLocationEditor(row, isReadOnly() || !canWrite());
}
function openLocationEditor(loc, readOnly = false) {
  const creating = !loc;
  const d = loc ? { ...loc } : { location_code: "", description: "", linear_feet: "" };
  const dis = readOnly ? "disabled" : "";
  openModal(creating ? "Add Location" : `Location ${d.location_code}`, `<div class="form-grid">
    <label>Location Code<input id="lf_code" value="${esc(d.location_code || "")}" ${readOnly || !creating ? "readonly" : ""}></label>
    <label class="span2">Description<input id="lf_desc" value="${esc(d.description || "")}" ${dis}></label>
    <label>Linear Feet<input id="lf_feet" type="number" step="any" value="${esc(d.linear_feet ?? "")}" ${dis}></label>
  </div>`, readOnly ? `<button type="button" class="term-btn" id="lf_close">Close</button>`
    : `<button type="button" class="term-btn primary" id="lf_save">Save Location</button>
       ${!creating && canAdmin() ? `<button type="button" class="term-btn danger" id="lf_delete">Delete</button>` : ""}
       <button type="button" class="term-btn secondary" id="lf_cancel">Cancel</button><span id="lf_msg" class="hint"></span>`);
  $("lf_close")?.addEventListener("click", closeModal);
  $("lf_cancel")?.addEventListener("click", closeModal);
  $("lf_save")?.addEventListener("click", async () => {
    if (writeBusy) return;
    writeBusy = true;
    const btn = $("lf_save"); if (btn) btn.disabled = true;
    try {
      const res = await auth.api("/api/copos/sim/locations", {
        method: "POST", body: { original_code: creating ? "" : d.location_code, data: {
          location_code: $("lf_code").value, description: $("lf_desc").value, linear_feet: $("lf_feet").value,
        } },
      });
      closeModal(); state.locs.selected = res.location?.location_code || null;
      setStatus(`Location ${res.location?.location_code || ""} saved.`);
      await loadState(); await renderLocations();
    } catch (err) { $("lf_msg").textContent = err.message; setStatus(err.message, true); }
    finally { writeBusy = false; const b = $("lf_save"); if (b) b.disabled = false; }
  });
  $("lf_delete")?.addEventListener("click", async () => {
    if (writeBusy) return;
    if (!window.confirm(`Delete location ${d.location_code}?`)) return;
    writeBusy = true;
    const btn = $("lf_delete"); if (btn) btn.disabled = true;
    try {
      await auth.api(`/api/copos/sim/locations/${encodeURIComponent(d.location_code)}`, { method: "DELETE" });
      closeModal(); state.locs.selected = null; setStatus(`Location ${d.location_code} deleted.`);
      await loadState(); await renderLocations();
    } catch (err) { $("lf_msg").textContent = err.message; setStatus(err.message, true); }
    finally { writeBusy = false; const b = $("lf_delete"); if (b) b.disabled = false; }
  });
}
async function deleteSelectedLocation() {
  const code = state.locs.selected;
  if (!code) { setStatus("Select a location first.", true); return; }
  if (!window.confirm(`Delete location ${code}?`)) return;
  try {
    await auth.api(`/api/copos/sim/locations/${encodeURIComponent(code)}`, { method: "DELETE" });
    state.locs.selected = null; setStatus(`Location ${code} deleted.`);
    await loadState(); await renderLocations();
  } catch (err) { setStatus(err.message, true); }
}

// ---------------------------------------------------------------------------
// 1 Register
// ---------------------------------------------------------------------------
function activeSalePrice(item) {
  const srp = parseNumber(item.unit_srp);
  const sp = parseNumber(item.sale_price);
  if (sp === null || sp === 0) return [srp, false];
  const today = todayIso();
  const starts = parseDateIso(item.sale_starts || "");
  const ends = parseDateIso(item.sale_ends || "");
  if ((!starts || today >= starts) && (!ends || today <= ends)) return [sp, true];
  return [srp, false];
}
function registerTotalsClient() {
  const meta = state.info?.meta || {};
  const taxRate = (parseNumber(meta.tax_rate) ?? 7) / 100;
  const memberRate = (parseNumber(meta.member_discount_rate) ?? 10) / 100;
  const hasMember = Boolean(state.register.member.trim());
  let subtotal = 0, discount = 0, tax = 0, cogs = 0;
  for (const l of state.register.lines) {
    const price = state.register.txn === "R" ? (parseNumber(l.base_price) ?? l.price) : l.price;
    const ext = Math.round(price * l.qty * 100) / 100;
    const d = state.register.txn === "S" && hasMember && l.discountable ? Math.round(ext * memberRate * 100) / 100 : 0;
    const t = l.taxable ? Math.round((ext - d) * taxRate * 100) / 100 : 0;
    subtotal += ext; discount += d; tax += t; cogs += (Number(l.unit_cost || 0) * l.qty);
  }
  subtotal = Math.round(subtotal * 100) / 100;
  const gross = Math.round((subtotal + tax) * 100) / 100;
  const total = Math.round((gross - discount) * 100) / 100;
  return { subtotal, discount, tax, gross, total, cogs: Math.round(cogs * 100) / 100 };
}
function renderRegisterCart() {
  const reg = state.register;
  const linesBody = $("regLines");
  if (!linesBody) return;
  if (!reg.lines.length) {
    linesBody.innerHTML = `<tr><td colspan="6">No items rung yet. Enter a code + qty and press Enter / Add Item.</td></tr>`;
  } else {
    linesBody.innerHTML = reg.lines.map((l, i) => {
      const price = reg.txn === "R" ? (parseNumber(l.base_price) ?? l.price) : l.price;
      return `<tr><td>${esc(l.code)}</td><td title="${esc(l.description)}">${esc(l.description)}</td><td>${esc(l.qty)}</td>
        <td>${money(price)}${l.used_sale && reg.txn === "S" ? " (sale)" : ""}</td>
        <td>${money(price * l.qty)}</td><td><button type="button" class="term-btn secondary" data-remove="${i}">Remove</button></td></tr>`;
    }).join("");
    linesBody.querySelectorAll("button[data-remove]").forEach((b) => b.addEventListener("click", () => {
      reg.lines.splice(Number(b.dataset.remove), 1);
      renderRegister();
    }));
  }
  const t = registerTotalsClient();
  const totalsEl = $("regTotals");
  if (totalsEl) totalsEl.innerHTML = `
    <div class="metrics">
      <div class="metric"><div class="k">Subtotal</div><div class="v">${money(t.subtotal)}</div></div>
      <div class="metric"><div class="k">Tax</div><div class="v">${money(t.tax)}</div></div>
      <div class="metric"><div class="k">Member disc.</div><div class="v">${money(t.discount)}</div></div>
      <div class="metric"><div class="k">Total</div><div class="v">${money(t.total)}</div></div>
    </div>`;
}
function formatReceipt(r) {
  const head = `${r.txn_type === "R" ? "RETURN" : "SALE"} ${r.txn_type} #${r.sale_no}  ${r.sale_date}  register ${r.register_no}`;
  const lines = (r.lines || []).map((l) => `${String(l.qty).padStart(4)} x ${l.item_code.padEnd(14)} ${l.description.slice(0, 26).padEnd(26)} ${l.price.toFixed(2).padStart(8)} ${l.extension.toFixed(2).padStart(8)}`);
  const sep = "-".repeat(66);
  return [
    head, sep, ...lines, sep,
    `Subtotal: ${r.net_sale.toFixed(2)}   Discount: ${r.total_discount.toFixed(2)}   Tax: ${r.sales_tax.toFixed(2)}`,
    `TOTAL: ${r.total_sale.toFixed(2)}  (${r.tender || "cash"})   COGS: ${r.cogs.toFixed(2)}   GP: ${r.gross_profit.toFixed(2)}`,
    `Items: ${r.items_count}   member: ${r.member_no || "—"}`,
  ].join("\n");
}
async function renderRegister() {
  setHeader("[1]", ">>> Register <<<");
  const ro = isReadOnly() || !canWrite();
  const reg = state.register;
  setChoices([
    { label: "Add Item", onClick: addRegisterLine, disabled: ro },
    { label: reg.txn === "R" ? "Complete Return" : "Complete Sale", onClick: completeSale, disabled: ro || !reg.lines.length, primary: true },
    { label: "Clear Cart", onClick: () => { reg.lines = []; renderRegister(); }, disabled: !reg.lines.length },
    { label: "Back", onClick: () => go("main") },
    { label: "Main Menu", onClick: () => go("main") },
  ]);
  $("screen").innerHTML = `
    ${isReadOnly() ? `<div class="screen-note">Register requires CoPOS database mode — app database is READ-ONLY.</div>` : ""}
    ${!isReadOnly() && !canWrite() ? `<div class="screen-note">Your account is read-only; ringing sales is disabled.</div>` : ""}
    <div class="two-col">
      <div>
        <div class="toolbar">
          <button type="button" id="regSaleBtn" class="term-btn ${reg.txn === "S" ? "" : "secondary"}">Sale</button>
          <button type="button" id="regReturnBtn" class="term-btn ${reg.txn === "R" ? "" : "secondary"}">Return</button>
          <label for="regCode">Item code:</label>
          <input id="regCode" class="term-input" type="text" ${ro ? "disabled" : ""} placeholder="scan / type code" autocomplete="off">
          <label for="regQty">Qty:</label>
          <input id="regQty" class="term-input" type="number" step="any" min="0.001" style="min-width:70px;width:80px" value="1" ${ro ? "disabled" : ""}>
          <button type="button" id="regAddBtn" class="term-btn primary" ${ro ? "disabled" : ""}>Add Item</button>
        </div>
        <div class="table-wrap" style="max-height:360px">
          <table class="data-table"><thead><tr><th class="nosort">Code</th><th class="nosort">Description</th><th class="nosort">Qty</th><th class="nosort">Price</th><th class="nosort">Ext</th><th class="nosort"></th></tr></thead>
          <tbody id="regLines"></tbody></table>
        </div>
        <div class="toolbar" style="margin-top:8px">
          <label for="regMember">Member #:</label>
          <input id="regMember" class="term-input" type="text" value="${esc(reg.member)}" placeholder="optional" style="min-width:110px;width:130px" ${ro ? "disabled" : ""}>
          <label for="regTender">Tender:</label>
          <select id="regTender" class="term-input" style="min-width:100px" ${ro ? "disabled" : ""}>
            <option value="cash" ${reg.tender === "cash" ? "selected" : ""}>Cash</option>
            <option value="card" ${reg.tender === "card" ? "selected" : ""}>Card</option>
          </select>
          <button type="button" id="regCompleteBtn2" class="term-btn primary" ${ro || !reg.lines.length ? "disabled" : ""}>Complete ${reg.txn === "R" ? "Return" : "Sale"}</button>
        </div>
      </div>
      <div>
        <div class="panel"><h3>Current Transaction</h3><div id="regTotals"></div>
          <div class="hint">Tax rate ${esc(state.info?.meta?.tax_rate ?? "7")}% · member discount ${esc(state.info?.meta?.member_discount_rate ?? "10")}% · sale prices apply in their date window.</div>
        </div>
        <div class="panel"><h3>Last Receipt</h3>
          <div class="receipt" id="regReceipt">${esc(reg.lastReceipt ? formatReceipt(reg.lastReceipt) : "No sale rung in this session yet.")}</div>
        </div>
      </div>
    </div>`;
  const bindInput = (id, key) => {
    const el = $(id);
    if (!el) return;
    el.addEventListener("input", () => { reg[key] = el.value; });
    el.addEventListener("change", () => { reg[key] = el.value; renderRegisterCart(); });
  };
  bindInput("regMember", "member");
  bindInput("regTender", "tender");
  const switchTxn = (txn) => {
    if (reg.txn === txn) return;
    reg.txn = txn;
    reg.lines = [];
    renderRegister();
    setStatus(`Switched to ${txn === "R" ? "Return" : "Sale"} — cart cleared.`);
  };
  $("regSaleBtn").addEventListener("click", () => switchTxn("S"));
  $("regReturnBtn").addEventListener("click", () => switchTxn("R"));
  $("regAddBtn").addEventListener("click", addRegisterLine);
  $("regCompleteBtn2").addEventListener("click", completeSale);
  $("regCode")?.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); addRegisterLine(); } });
  $("regQty")?.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); addRegisterLine(); } });
  renderRegisterCart();
  if (!ro) setTimeout(() => $("regCode")?.focus(), 40);
}
async function addRegisterLine() {
  const reg = state.register;
  if (isReadOnly() || !canWrite()) { setStatus("Register requires CoPOS database mode with write permission.", true); return; }
  const code = ($("regCode")?.value || "").trim().replace(/^'/, "");
  const qty = parseNumber($("regQty")?.value || 1) ?? 1;
  if (!code) { setStatus("Enter an item code.", true); return; }
  if (qty <= 0) { setStatus("Quantity must be positive.", true); return; }
  if (ringBusy) return;
  ringBusy = true;
  try {
    const data = await auth.api(`/api/copos/sim/items/${encodeURIComponent(code)}?source=copos`);
    const item = data.item;
    const isReturn = reg.txn === "R";
    if (!isReturn && String(item.active || "Y").toUpperCase() === "N") { setStatus(`Item ${item.code} is inactive.`, true); return; }
    let price, usedSale = false, basePrice;
    if (isReturn) {
      price = parseNumber(item.unit_srp);
      if (price === null || price <= 0) { setStatus(`Item ${item.code} has no return price (set SRP in 8.1).`, true); return; }
      basePrice = price;
    } else {
      [price, usedSale] = activeSalePrice(item);
      if (price === null || price <= 0) { setStatus(`Item ${item.code} has no sellable price (set SRP in 8.1).`, true); return; }
      basePrice = parseNumber(item.unit_srp) ?? price;
    }
    const existing = reg.lines.find((l) => l.code === item.code && l.price === price);
    if (existing) existing.qty = Math.round((existing.qty + qty) * 1e6) / 1e6;
    else {
      reg.lines.push({
        code: item.code, description: item.description || item.code, qty,
        price, base_price: basePrice, used_sale: usedSale,
        discountable: String(item.discountable || "").toUpperCase() === "Y",
        taxable: String(item.taxable || "").toUpperCase().startsWith("Y"),
        unit_cost: parseNumber(item.unit_cost) || 0,
      });
    }
    const codeEl = $("regCode"); if (codeEl) codeEl.value = "";
    const qtyEl = $("regQty"); if (qtyEl) qtyEl.value = "1";
    await renderRegister();
    setStatus(`Rung ${item.code} — ${item.description} @ ${money(price)}${usedSale ? " (sale)" : ""}.`);
    $("regCode")?.focus();
  } catch (err) {
    setStatus(err.message || "Item lookup failed.", true);
  } finally {
    ringBusy = false;
  }
}
async function completeSale() {
  const reg = state.register;
  if (isReadOnly() || !canWrite()) { setStatus("Register requires CoPOS database mode with write permission.", true); return; }
  if (!reg.lines.length) { setStatus("Cart is empty.", true); return; }
  if (writeBusy) return;
  writeBusy = true;
  try {
    const res = await auth.api("/api/copos/sim/sale", {
      method: "POST", body: {
        txn_type: reg.txn, lines: reg.lines.map((l) => ({ code: l.code, qty: l.qty })),
        member_no: reg.member.trim(), tender: reg.tender,
      },
    });
    reg.lastReceipt = res;
    reg.lines = [];
    setStatus(`${res.txn_type === "R" ? "Return" : "Sale"} ${res.txn_type} #${res.sale_no} complete — total ${money(res.total_sale)}.`);
    await loadState();
    await renderRegister();
  } catch (err) {
    setStatus(err.message || "Sale failed.", true);
  } finally {
    writeBusy = false;
  }
}

// ---------------------------------------------------------------------------
// 6.1.2 Periodic Inventory Counts
// ---------------------------------------------------------------------------
async function renderCounts() {
  setHeader("[6.1.2]", ">>> Enter Periodic Inventory Figures (One Item) <<<");
  const ro = isReadOnly() || !canWrite();
  setChoices([
    { label: "Save Count", onClick: saveCountEntry, disabled: ro },
    { label: "Find Item", onClick: findCountItem, disabled: false },
    { label: "Export Count", onClick: () => downloadExport("counts", `IN${todayIso().slice(0, 7).replace("-", "")}.TXT`), disabled: isReadOnly() || !canWrite() },
    { label: "Back", onClick: () => go("inventory") },
    { label: "Main Menu", onClick: () => go("main") },
  ]);
  const counts = await auth.api(`/api/copos/sim/counts`).catch(() => ({ counts: [] }));
  $("screen").innerHTML = `
    ${isReadOnly() ? `<div class="screen-note">Inventory counts require CoPOS database mode — app database is READ-ONLY.</div>` : ""}
    ${!isReadOnly() && !canWrite() ? `<div class="screen-note">Your account is read-only; saving counts is disabled.</div>` : ""}
    <div class="panel" style="margin-top:0">
      <h3>Count one item</h3>
      <div class="toolbar">
        <label for="countCode">Item code:</label>
        <input id="countCode" class="term-input" type="text" placeholder="scan / type UPC/PLU" autocomplete="off">
        <button type="button" id="countFindBtn" class="term-btn secondary">Find Item</button>
        <label for="countQty">Counted QOH:</label>
        <input id="countQty" class="term-input" type="number" step="any" style="width:110px" ${ro ? "disabled" : ""}>
        <button type="button" id="countSaveBtn" class="term-btn primary" ${ro ? "disabled" : ""}>Save Count</button>
      </div>
      <div id="countItemInfo" class="hint">Enter a code or scan an item to see its description and current quantity.</div>
    </div>
    <div class="panel"><h3>Recent count snapshots</h3>
      <div class="table-wrap" style="max-height:36vh"><table class="data-table"><thead><tr><th class="nosort">Month</th><th class="nosort">Code</th><th class="nosort">Description</th><th class="nosort">Qty</th><th class="nosort">Imported</th></tr></thead>
      <tbody>${(counts.counts || []).length ? counts.counts.map((c) => `<tr><td>${esc(c.count_month)}</td><td>${esc(c.code)}</td><td title="${esc(c.description)}">${esc(c.description)}</td><td>${esc(num(c.qty))}</td><td>${esc(String(c.imported_at || "").replace("T", " ").slice(0, 19))}</td></tr>`).join("") : `<tr><td colspan="5">No saved counts yet.</td></tr>`}</tbody></table></div>
    </div>`;
  $("countFindBtn").addEventListener("click", findCountItem);
  $("countSaveBtn").addEventListener("click", saveCountEntry);
  $("countCode")?.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); findCountItem(); } });
  $("countQty")?.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); saveCountEntry(); } });
}
async function findCountItem() {
  const code = ($("countCode")?.value || "").trim();
  if (!code) { setStatus("Enter an item code.", true); return; }
  try {
    const data = await auth.api(`/api/copos/sim/items/${encodeURIComponent(code)}?source=copos`);
    state.countItem = data.item;
    $("countItemInfo").innerHTML = `<strong>${esc(data.item.code)}</strong> — ${esc(data.item.description)} · current QOH: <strong>${esc(num(data.item.qty_on_hand) || "untracked")}</strong> · SRP ${money(data.item.unit_srp)} · active ${esc(data.item.active || "Y")}`;
    if ($("countQty") && !$("countQty").value) $("countQty").value = data.item.qty_on_hand ?? "";
    setStatus(`Found ${data.item.code}.`);
  } catch (err) { setStatus(err.message, true); state.countItem = null; }
}
async function saveCountEntry() {
  if (isReadOnly() || !canWrite()) { setStatus("Counts require CoPOS database mode with write permission.", true); return; }
  const code = ($("countCode")?.value || "").trim();
  const qty = $("countQty")?.value;
  if (!code) { setStatus("Enter an item code.", true); return; }
  if (qty === "" || parseNumber(qty) === null || parseNumber(qty) < 0) { setStatus("Enter a nonnegative counted quantity.", true); return; }
  try {
    const res = await auth.api("/api/copos/sim/count", { method: "POST", body: { code, qty } });
    await loadState();
    await renderCounts();
    if ($("countCode")) { $("countCode").value = res.code; await findCountItem(); }
    setStatus(`Count saved: ${res.code} ${res.description} → QOH ${num(res.qty_on_hand)} (${res.count_month}).`);
  } catch (err) { setStatus(err.message, true); }
}

// ---------------------------------------------------------------------------
// 3 Reports
// ---------------------------------------------------------------------------
async function renderReports() {
  setHeader("[3]", ">>> Reports / Labels / Graphs <<<");
  setChoices([{ label: "Generate", onClick: runReport, primary: true }, { label: "Back", onClick: () => go("main") }, { label: "Main Menu", onClick: () => go("main") }]);
  const from = state.reportFrom || todayIso();
  const to = state.reportTo || from;
  const kinds = [
    ["recap", "3.1 Recap"], ["dept", "3.2 by Dept"], ["movement", "3.4 Movement"],
    ["returns", "3.7 Returns"], ["top", "3.12 Top Items"], ["daily", "3.21 Daily Movement"],
    ["valuation", "6.5 Valuation"], ["missing-cost", "8.10.7 Missing Cost"],
    ["on-sale", "8.10.2 On Sale"], ["reconcile", "10.10 App Audit"],
  ];
  $("screen").innerHTML = `
    <div class="toolbar">
      <label for="repKind">Report:</label>
      <select id="repKind" class="term-input" style="min-width:190px">
        ${kinds.map(([k, label]) => `<option value="${k}" ${state.reportKind === k ? "selected" : ""}>${esc(label)}</option>`).join("")}
      </select>
      <label for="repFrom">From:</label><input id="repFrom" class="term-input" type="date" value="${esc(from)}" style="min-width:140px">
      <label for="repTo">Thru:</label><input id="repTo" class="term-input" type="date" value="${esc(to)}" style="min-width:140px">
      <button type="button" id="repRunBtn" class="term-btn primary">Generate</button>
      ${isReadOnly() ? `<span class="hint">App mode: sales reports are empty; valuation, missing-cost and on-sale are available.</span>` : ""}
    </div>
    <div id="reportOut"><div class="hint">Choose a report and press Generate.</div></div>`;
  $("repRunBtn").addEventListener("click", runReport);
  $("repKind").addEventListener("change", () => { state.reportKind = $("repKind").value; });
  await runReport();
}
async function runReport() {
  const kindEl = $("repKind");
  if (kindEl) state.reportKind = kindEl.value;
  const from = $("repFrom")?.value || todayIso();
  const to = $("repTo")?.value || from;
  state.reportFrom = from; state.reportTo = to;
  const out = $("reportOut");
  if (!out) return;
  out.innerHTML = `<div class="hint">Running report…</div>`;
  try {
    const data = await auth.api(`/api/copos/sim/report?kind=${encodeURIComponent(state.reportKind)}&source=${state.source}&from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`);
    if (data.empty) {
      out.innerHTML = `<div class="screen-note">${esc(data.message || "No sales history available.")}</div>`;
      return;
    }
    if (state.reportKind === "reconcile") {
      out.innerHTML = `<pre class="report-text" style="white-space:pre-wrap;margin:0">${esc(data.text || "No differences found.")}</pre>`;
      setStatus(`App <-> CoPOS audit: ${data.summary?.matched || 0} matched, ${data.summary?.app_only || 0} app-only, ${data.summary?.copos_only || 0} CoPOS-only.`);
      return;
    }
    if (state.reportKind === "valuation") {
      const s = data.summary || {};
      out.innerHTML = `<div class="metrics">
        ${[["Items", s.items], ["Active", s.active], ["Inactive", s.inactive], ["Tracked QOH", s.tracked],
           ["Untracked", s.untracked], ["Negative QOH", s.negative], ["Categories", s.categories],
           ["Total Qty", s.total_qty], ["Cost Value", money(s.cost_value)], ["Retail Value", money(s.retail_value)]]
          .map(([k, v]) => `<div class="metric"><div class="k">${esc(k)}</div><div class="v">${esc(typeof v === "number" && k.includes("Qty") ? num(v) : (v ?? "—"))}</div></div>`).join("")}
      </div>`;
      return;
    }
    const colsByKind = {
      recap: [["sale_date", "Date"], ["sales_count", "Sales"], ["returns_count", "Returns"], ["net_sale", "Net Sales"], ["sales_tax", "Tax"], ["total_discount", "Discount"], ["total_sale", "Total"], ["cogs", "COGS"], ["gross_profit", "Profit"], ["return_total", "Returns Total"], ["return_net", "Returns Net"], ["items_count", "Items"]],
      dept: [["department", "Dept"], ["qty", "Qty"], ["extension", "Net Sales"], ["sales_tax", "Tax"], ["cogs", "COGS"], ["gross_profit", "Profit"]],
      top: [["item_code", "Code"], ["description", "Description"], ["qty", "Qty Sold"], ["extension", "Net Sales"]],
      movement: [["item_code", "Code"], ["description", "Description"], ["department", "Dept"], ["category", "Category"], ["cost", "Cost"], ["srp", "SRP"], ["sold_6mo", "Sold 6 Mo"], ["sold_3mo", "Sold 3 Mo"], ["sold_30d", "Sold 30d"], ["achieved_margin", "Achieved %"], ["applied_margin", "Applied %"], ["date_last_sold", "Last Sold"], ["inactive", "Inactive"]],
      returns: [["sale_date", "Date"], ["txn_no", "Txn"], ["item_code", "Code"], ["description", "Description"], ["qty", "Qty Returned"], ["price_used", "Price"], ["extension", "Extension"]],
      daily: [["item_code", "Code"], ["description", "Description"], ["department", "Dept"], ["qty_sold", "Qty Sold"], ["qty_spoiled", "Qty Spoiled"], ["unit_srp", "SRP"], ["unit_cost", "Cost"], ["total_srp", "Total SRP"], ["total_cogs", "COGS"], ["gross_profit", "Profit"], ["last_sold_on", "Last Sold"]],
      "missing-cost": [["item_code", "Code"], ["description", "Description"], ["category_code", "Category"], ["unit_srp", "SRP"]],
      "on-sale": [["item_code", "Code"], ["description", "Description"], ["unit_srp", "SRP"], ["sale_price", "Sale Price"], ["sale_starts", "Sale Starts"], ["sale_ends", "Sale Ends"], ["active_sale", "Active Sale"]],
    };
    const cols = colsByKind[state.reportKind] || colsByKind.recap;
    const moneyKeys = ["net_sale", "sales_tax", "total_discount", "total_sale", "cogs", "gross_profit", "extension", "return_total", "return_net", "price_used", "sale_price", "cost", "srp", "unit_srp", "unit_cost", "total_srp", "total_cogs"];
    let html = "";
    if (data.totals && state.reportKind === "recap" && data.rows?.length) {
      const t = data.totals;
      const metrics = [
        ["Sales", t.sales_count], ["Returns", t.returns_count], ["Net Sales", money(t.net_sale)],
        ["Tax", money(t.sales_tax)], ["Sales Total", money(t.total_sale)], ["COGS", money(t.cogs)],
        ["Gross Profit", money(t.gross_profit)], ["Returns Total", money(t.return_total)],
        ["Net less Returns", money(t.net_sales_less_returns)], ["Profit less Returns", money(t.gross_profit_less_returns)],
      ];
      html += `<div class="metrics">${metrics.map(([k, v]) => `<div class="metric"><div class="k">${esc(k)}</div><div class="v">${esc(v ?? "—")}</div></div>`).join("")}</div>`;
    }
    const rows = data.rows || [];
    if (!rows.length) html += `<div class="screen-note">No data for ${esc(from)} .. ${esc(to)}. Ring a sale in 1 Register, load a matching record, or check the date range.</div>`;
    else html += `<div class="table-wrap"><table class="data-table"><thead><tr>${cols.map(([, l]) => `<th class="nosort">${esc(l)}</th>`).join("")}</tr></thead><tbody>
      ${rows.map((r) => `<tr>${cols.map(([k]) => `<td>${esc(moneyKeys.includes(k) ? money(r[k]) : (r[k] ?? ""))}</td>`).join("")}</tr>`).join("")}
    </tbody></table></div>`;
    out.innerHTML = html;
    setStatus(`Report generated: ${state.reportKind} ${from}..${to}.`);
  } catch (err) {
    out.innerHTML = `<div class="screen-note">${esc(err.message || "Report failed.")}</div>`;
    setStatus(err.message || "Report failed.", true);
  }
}

// ---------------------------------------------------------------------------
// 8.1 Price & Sale Price Editor
// ---------------------------------------------------------------------------
async function renderPriceEditor() {
  setHeader("[8.1]", ">>> Price & Sale Price Editor <<<");
  setPrompt(false);
  setChoices([
    { label: "Save Pricing", onClick: savePriceEditor, disabled: isReadOnly() || !canWrite() || !state.currentPriceItem },
    { label: "Back", onClick: () => go("pricing") },
    { label: "Main Menu", onClick: () => go("main") },
  ]);
  const item = state.currentPriceItem;
  const dis = isReadOnly() || !canWrite() ? "disabled" : "";
  $("screen").innerHTML = `
    ${isReadOnly() ? `<div class="screen-note">App database mode is READ-ONLY — price edits are disabled.</div>` : ""}
    ${!isReadOnly() && !canWrite() ? `<div class="screen-note">Your account is read-only; price updates are disabled.</div>` : ""}
    <div class="toolbar">
      <label for="peCode">Item code:</label>
      <input id="peCode" class="term-input" type="text" value="${esc(item?.code || "")}" placeholder="UPC/PLU">
      <button type="button" id="peLoadBtn" class="term-btn primary">Load Item</button>
      <button type="button" id="peSaveBtn2" class="term-btn" ${dis || !item ? "disabled" : ""}>Save Pricing</button>
    </div>
    ${item ? `<div class="panel" style="margin-top:0">
      <h3>${esc(item.code)} — ${esc(item.description)}</h3>
      <div class="hint">Current active retail: <strong>${money(activeSalePrice(item)[0])}${activeSalePrice(item)[1] ? " (sale price in window)" : ""}</strong> · current margin: ${item.margin ?? "—"}</div>
      <div class="form-grid" style="margin-top:10px">
        <label>Unit Cost<input id="pe_cost" type="number" step="any" value="${esc(item.unit_cost ?? "")}" ${dis}></label>
        <label>Margin %<input id="pe_margin" type="number" step="any" value="${esc(item.margin ?? "")}" ${dis}></label>
        <label>Unit SRP<input id="pe_srp" type="number" step="any" value="${esc(item.unit_srp ?? "")}" ${dis}></label>
        <label>Discountable<select id="pe_disc" ${dis}><option value="Y" ${String(item.discountable || "").toUpperCase() === "Y" ? "selected" : ""}>Y</option><option value="N" ${String(item.discountable || "").toUpperCase() !== "Y" ? "selected" : ""}>N</option></select></label>
        <label>Taxable (Y/N/Y2…)<input id="pe_taxable" type="text" value="${esc(item.taxable ?? "N")}" ${dis}></label>
        <label>Sale Price<input id="pe_sale_price" type="number" step="any" value="${esc(item.sale_price ?? "")}" ${dis}></label>
        <label>Sale Starts<input id="pe_sale_starts" type="date" value="${esc(parseDateIso(item.sale_starts || ""))}" ${dis}></label>
        <label>Sale Ends<input id="pe_sale_ends" type="date" value="${esc(parseDateIso(item.sale_ends || ""))}" ${dis}></label>
        <label>Member Sale Price<input id="pe_member_sale_price" type="number" step="any" value="${esc(item.member_sale_price ?? "")}" ${dis}></label>
        <label>Member Sale Starts<input id="pe_member_sale_starts" type="date" value="${esc(parseDateIso(item.member_sale_starts || ""))}" ${dis}></label>
        <label>Member Sale Ends<input id="pe_member_sale_ends" type="date" value="${esc(parseDateIso(item.member_sale_ends || ""))}" ${dis}></label>
        <label>Sale w/ Member Disc.<select id="pe_sale_with_member_disc" ${dis}><option value="N" ${String(item.sale_with_member_disc || "").toUpperCase() !== "Y" ? "selected" : ""}>N</option><option value="Y" ${String(item.sale_with_member_disc || "").toUpperCase() === "Y" ? "selected" : ""}>Y</option></select></label>
      </div>
      <div class="hint" style="margin-top:8px">Leave sale starts/ends blank for an open-ended sale. Sale price applies only inside its date window.</div>
    </div>` : `<div class="panel" style="margin-top:0"><div class="hint">Enter an item code and press Load Item to edit its pricing and sale schedule.</div></div>`}`;
  $("peLoadBtn").addEventListener("click", loadPriceItem);
  $("peCode").addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); loadPriceItem(); } });
  $("peSaveBtn2")?.addEventListener("click", savePriceEditor);
  if (!item) setTimeout(() => $("peCode")?.focus(), 40);
}
async function loadPriceItem() {
  const code = ($("peCode")?.value || "").trim();
  if (!code) { setStatus("Enter an item code.", true); return; }
  try {
    const data = await auth.api(`/api/copos/sim/items/${encodeURIComponent(code)}?source=${state.source}`);
    state.currentPriceItem = data.item;
    setStatus(`Loaded ${data.item.code}.`);
    await renderPriceEditor();
  } catch (err) { setStatus(err.message, true); state.currentPriceItem = null; await renderPriceEditor(); }
}
async function savePriceEditor() {
  if (isReadOnly() || !canWrite()) { setStatus("Price edits require CoPOS database mode with write permission.", true); return; }
  const item = state.currentPriceItem;
  if (!item) { setStatus("Load an item first.", true); return; }
  if (writeBusy) return;
  writeBusy = true;
  const updates = {
    unit_cost: $("pe_cost").value, margin: $("pe_margin").value, unit_srp: $("pe_srp").value,
    discountable: $("pe_disc").value, taxable: $("pe_taxable").value,
    sale_price: $("pe_sale_price").value, sale_starts: $("pe_sale_starts").value,
    sale_ends: $("pe_sale_ends").value, member_sale_price: $("pe_member_sale_price").value,
    member_sale_starts: $("pe_member_sale_starts").value, member_sale_ends: $("pe_member_sale_ends").value,
    sale_with_member_disc: $("pe_sale_with_member_disc").value,
  };
  try {
    // Send only the pricing fields being edited; partial server saves preserve
    // fields changed concurrently by another user/station since Load Item.
    const res = await auth.api("/api/copos/sim/items", { method: "POST", body: { original_code: item.code, data: updates } });
    state.currentPriceItem = res.item;
    await loadState();
    await renderPriceEditor();
    setStatus(`Pricing saved for ${res.item.code}.`);
  } catch (err) { setStatus(err.message, true); }
  finally { writeBusy = false; }
}

// ---------------------------------------------------------------------------
// 8.2 Margin / markup calculator
// ---------------------------------------------------------------------------
function renderMarginCalc() {
  setHeader("[8.2]", ">>> Margin / Markup Calculator <<<");
  setPrompt(false);
  setChoices([{ label: "Calculate", onClick: calcMargin, primary: true }, { label: "Back", onClick: () => go("pricing") }, { label: "Main Menu", onClick: () => go("main") }]);
  $("screen").innerHTML = `<div class="panel" style="margin-top:0;max-width:720px">
    <h3>Cost / retail / margin</h3>
    <div class="form-grid">
      <label>Unit Cost<input id="mc_cost" type="number" step="any" placeholder="0.00"></label>
      <label>Unit SRP / Retail<input id="mc_srp" type="number" step="any" placeholder="0.00"></label>
      <label>Margin %<input id="mc_margin" type="number" step="any" placeholder="33"></label>
    </div>
    <div class="btn-row"><button type="button" id="mcCalcBtn" class="term-btn primary">Calculate</button></div>
    <div id="mcOut" class="receipt" style="margin-top:12px">Enter any two values (cost, retail, margin %) and press Calculate. Blank target is solved for.</div>
  </div>`;
  $("mcCalcBtn").addEventListener("click", calcMargin);
  $("mc_srp")?.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); calcMargin(); } });
  $("mc_cost")?.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); calcMargin(); } });
}
function calcMargin() {
  const cost = parseNumber($("mc_cost")?.value);
  const srp = parseNumber($("mc_srp")?.value);
  const margin = parseNumber($("mc_margin")?.value);
  const out = $("mcOut");
  if (!out) return;
  let c = cost, s = srp, m = margin;
  if (c !== null && s !== null && s > 0) m = ((s - c) / s) * 100;
  else if (c !== null && m !== null && m < 100) s = c / (1 - m / 100);
  else if (s !== null && m !== null && s > 0) c = s * (1 - m / 100);
  else { out.textContent = "Enter at least two valid values (cost, retail, margin %)."; setStatus("Not enough values.", true); return; }
  const markup = c ? ((s - c) / c) * 100 : null;
  out.textContent = [
    `Unit Cost : ${money(c)}`, `Unit SRP  : ${money(s)}`, `Margin %  : ${m.toFixed(2)}%`,
    `Markup %  : ${markup === null ? "—" : markup.toFixed(2) + "%"}`,
    `Gross Profit/unit: ${money(s - c)}`,
  ].join("\n");
  setStatus("Margin calculated.");
}

// ---------------------------------------------------------------------------
// 9.1 Store constants / 9.8 Status
// ---------------------------------------------------------------------------
async function renderConstants() {
  setHeader("[9.1]", ">>> Edit Store Constants <<<");
  const loaded = await loadState();
  const meta = loaded ? (state.info?.meta || {}) : {};
  const ro = !canAdmin() || !loaded;
  setChoices([{ label: "Save Constants", onClick: saveConstants, disabled: ro }, { label: "Back", onClick: () => go("system") }, { label: "Main Menu", onClick: () => go("main") }]);
  $("screen").innerHTML = `
    ${!loaded ? `<div class="screen-note">Could not load store constants — reload before editing to avoid overwriting values with defaults.</div>` : ""}
    ${canAdmin() && !loaded ? "" : ro ? `<div class="screen-note">Admin permission is required to change store constants.</div>` : ""}
    <div class="panel" style="margin-top:0;max-width:720px">
      <h3>Store constants</h3>
      <div class="form-grid">
        <label class="span2">Store Name<input id="const_name" value="${esc(loaded ? (meta.store_name || "") : "")}" ${ro ? "disabled" : ""}></label>
        <label>Sales Tax Rate %<input id="const_tax" type="number" step="any" value="${esc(loaded ? (meta.tax_rate ?? "7.0") : "")}" ${ro ? "disabled" : ""}></label>
        <label>Member Discount %<input id="const_member" type="number" step="any" value="${esc(loaded ? (meta.member_discount_rate ?? "10.0") : "")}" ${ro ? "disabled" : ""}></label>
      </div>
      <div class="btn-row"><button type="button" id="constSaveBtn" class="term-btn primary" ${ro ? "disabled" : ""}>Save Constants</button><span id="constMsg" class="hint"></span></div>
    </div>`;
  $("constSaveBtn")?.addEventListener("click", saveConstants);
}
async function saveConstants() {
  if (!canAdmin()) { setStatus("Admin permission required.", true); return; }
  if (!state.info || !state.info.meta) { setStatus("Store constants are not loaded; reload first.", true); return; }
  if (writeBusy) return;
  writeBusy = true;
  try {
    await auth.api("/api/copos/sim/meta", { method: "POST", body: {
      store_name: $("const_name").value, tax_rate: $("const_tax").value, member_discount_rate: $("const_member").value,
    } });
    setStatus("Store constants saved.");
    await loadState();
    await renderConstants();
  } catch (err) { const m = $("constMsg"); if (m) m.textContent = err.message; setStatus(err.message, true); }
  finally { writeBusy = false; }
}
async function renderStatus() {
  setHeader("[9.8]", ">>> Database Status / Valuation <<<");
  setPrompt(false);
  setChoices([{ label: "Refresh", onClick: () => renderStatus(), primary: true }, { label: "Back", onClick: () => go("system") }, { label: "Main Menu", onClick: () => go("main") }]);
  await loadState();
  const c = state.info?.counts || {}, a = state.info?.app || {}, meta = state.info?.meta || {};
  $("screen").innerHTML = `
    <div class="panel" style="margin-top:0"><h3>CoPOS database</h3>
      <div class="metrics">
        ${[["Items", c.items], ["Active", c.active], ["Tracked QOH", c.tracked], ["Negative QOH", c.negative], ["Categories", c.categories], ["Locations", c.locations], ["Sales", c.sales], ["Revision", state.info?.rev]]
          .map(([k, v]) => `<div class="metric"><div class="k">${esc(k)}</div><div class="v">${esc(v ?? "—")}</div></div>`).join("")}
      </div>
      <div class="hint">Store: ${esc(meta.store_name || "")} · tax ${esc(meta.tax_rate ?? "7.0")}% · member discount ${esc(meta.member_discount_rate ?? "10.0")}%</div>
    </div>
    ${!isReadOnly() ? `<div class="panel"><h3>Valuation snapshot</h3><div id="statusValuation" class="hint">Loading…</div></div>` : ""}
    <div class="panel"><h3>App database (read-only view)</h3>
      <div class="metrics">
        ${[["Items", a.items], ["Databases", a.databases], ["Categories", a.categories]].map(([k, v]) => `<div class="metric"><div class="k">${esc(k)}</div><div class="v">${esc(v ?? "—")}</div></div>`).join("")}
      </div>
      <div class="hint">Derived view over cloud Barcode Inventory products; switch SOURCE to App database (READ-ONLY) to browse.</div>
    </div>`;
  if (!isReadOnly()) {
    try {
      const v = await auth.api(`/api/copos/sim/report?kind=valuation&source=copos`);
      const s = v.summary || {};
      $("statusValuation").innerHTML = `<div class="metrics">
        ${[["Tracked", s.tracked], ["Total Qty", num(s.total_qty)], ["Cost Value", money(s.cost_value)], ["Retail Value", money(s.retail_value)], ["Negative QOH", s.negative]]
          .map(([k, val]) => `<div class="metric"><div class="k">${esc(k)}</div><div class="v">${esc(val ?? "—")}</div></div>`).join("")}
      </div>`;
    } catch (err) { $("statusValuation").textContent = err.message; }
  }
}

// ---------------------------------------------------------------------------
// 10.6 Import / Export
// ---------------------------------------------------------------------------
async function downloadExport(kind, filename, extra = "") {
  try {
    const text = await auth.api(`/api/copos/sim/export?kind=${encodeURIComponent(kind)}&source=${state.source}${extra ? `&${extra}` : ""}`);
    const blob = new Blob([text], { type: "text/tab-separated-values;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
    setStatus(`Exported ${filename}.`);
  } catch (err) { setStatus(err.message || "Export failed.", true); }
}
async function renderFileScreen(mode) {
  const exporting = mode === "export";
  setHeader(exporting ? "[10.6.2]" : "[10.6.1]", exporting ? ">>> File Export <<<" : ">>> File Import <<<");
  setPrompt(false);
  setChoices([{ label: "Back", onClick: () => go("other") }, { label: "Main Menu", onClick: () => go("main") }]);
  const ro = isReadOnly() || !canWrite();
  if (exporting) {
    $("screen").innerHTML = `
      ${isReadOnly() ? `<div class="screen-note">APP DATABASE (READ-ONLY) — exports reflect the app catalog view. Transaction Log (TLOG), counts and Daily Movement need CoPOS database mode.</div>` : ""}
      <div class="panel" style="margin-top:0"><h3>Export CoPOS files</h3>
        <div class="btn-row">
          <button type="button" id="expItems" class="term-btn primary">6.8 Item Export (ITEMS001.TXT)</button>
          <button type="button" id="expCats" class="term-btn">4.2 Item Categories (ITMCAT.TXT)</button>
          <button type="button" id="expPrice" class="term-btn">8.1 Pricing File (IPTMP001.TXT)</button>
          <button type="button" id="expMovement" class="term-btn" ${isReadOnly() ? "disabled" : ""}>6.21 Item Movement Report</button>
          <button type="button" id="expDaily" class="term-btn" ${isReadOnly() ? "disabled" : ""}>3.21 Daily Sales Movement (DAILYMOVEMENT.TXT)</button>
          <button type="button" id="expCounts" class="term-btn" ${isReadOnly() ? "disabled" : ""}>6.1.3 Inventory Count (INYYYYMM.TXT)</button>
          <button type="button" id="expTlog" class="term-btn" ${isReadOnly() ? "disabled" : ""}>Transaction Log (txMMDDYY.TXT)</button>
        </div>
        <div class="toolbar" style="margin-top:6px">
          <label for="expTlogDate">TLOG date (optional):</label>
          <input type="date" id="expTlogDate" class="term-input" value="${esc(todayIso())}">
          <label for="expDailyFrom">Daily movement From:</label>
          <input type="date" id="expDailyFrom" class="term-input" value="${esc(todayIso())}">
          <label for="expDailyTo">Thru:</label>
          <input type="date" id="expDailyTo" class="term-input" value="${esc(todayIso())}">
        </div>
        <div class="hint">Write CoPOS-compatible files. Files are generated from the active SOURCE (CoPOS database or derived App database). Counts, movement, daily movement and TLOG require CoPOS database mode.</div>
      </div>`;
    $("expItems").addEventListener("click", () => downloadExport("items", "ITEMS001.TXT"));
    $("expCats").addEventListener("click", () => downloadExport("categories", "ITMCAT.TXT"));
    $("expPrice").addEventListener("click", () => downloadExport("pricing", "IPTMP001.TXT"));
    $("expMovement").addEventListener("click", () => downloadExport("movement", "MOVEMENT.TXT"));
    $("expDaily")?.addEventListener("click", () => {
      const from = $("expDailyFrom")?.value || todayIso();
      const to = $("expDailyTo")?.value || from;
      downloadExport("daily", "DAILYMOVEMENT.TXT", `from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`);
    });
    $("expCounts").addEventListener("click", () => downloadExport("counts", `IN${todayIso().slice(0, 7).replace("-", "")}.TXT`));
    $("expTlog").addEventListener("click", () => {
      const d = ($("expTlogDate")?.value || todayIso()).replace(/-/g, "");
      downloadExport("tlog", `tx${d.slice(4, 6)}${d.slice(6, 8)}${d.slice(2, 4)}.txt`,
        `date=${encodeURIComponent($("expTlogDate")?.value || todayIso())}`);
    });
  } else {
    $("screen").innerHTML = `
      ${isReadOnly() ? `<div class="screen-note">APP DATABASE (READ-ONLY) — importing is disabled. Switch to CoPOS database mode.</div>` : ""}
      ${!isReadOnly() && !canWrite() ? `<div class="screen-note">Read-only account — importing is disabled.</div>` : ""}
      <div class="panel" style="margin-top:0"><h3>Import CoPOS files</h3>
        <div class="toolbar">
          <input type="file" id="importFile" accept=".TXT,.txt,.TSV,.tsv,.xlsx,.xlsm,.LOC,.loc" ${ro ? "disabled" : ""}>
          <button type="button" id="importBtn" class="term-btn primary" ${ro ? "disabled" : ""}>Import File</button>
        </div>
        <div class="hint">Auto-detects CoPOS 4.1 Item Database <strong>.xlsx</strong> (full snapshot), ITEMS###.TXT template, ITMCAT.TXT categories, IPTMP###.TXT pricing, INYYYYMM.TXT counts, SA######.TXT sale files, and in-store location files (LOC###.TXT). Movement/TLOG files are not import files in the desktop bridge either. Large files upload in batches.</div>
        <div id="importProgress" class="progress" style="margin-top:8px"></div>
      </div>`;
    $("importBtn").addEventListener("click", importSelectedFile);
  }
}
async function renderImportExport() {
  return renderFileScreen("import");
}
async function importSelectedFile() {
  if (isReadOnly() || !canWrite()) { setStatus("Import requires CoPOS database mode with write permission.", true); return; }
  const file = $("importFile")?.files?.[0];
  if (!file) { setStatus("Choose a file to import first.", true); return; }
  const progress = $("importProgress");
  const log = (line) => { if (progress) progress.textContent += (progress.textContent ? "\n" : "") + line; };
  const name = file.name || "file";
  const low = name.toLowerCase();
  const totals = { parsed: 0, added: 0, updated: 0, skipped: 0, categories_added: 0, not_found: 0, matched: 0, stored: 0, errors: [] };
  try {
    log(`Reading ${name}…`);
    if (low.endsWith(".xlsx") || low.endsWith(".xlsm")) {
      const parsed = await parseCoposItemXlsx(await file.arrayBuffer());
      log(`XLSX parsed: ${parsed.rows.length} item row(s), ${parsed.meta.sheet}, extras: ${parsed.meta.extra_headers.join(", ") || "none"}`);
      const chunkSize = 300;
      for (let i = 0; i < parsed.rows.length; i += chunkSize) {
        const chunk = parsed.rows.slice(i, i + chunkSize);
        const res = await auth.api("/api/copos/sim/import/rows", { method: "POST", body: { mode: "snapshot", rows: chunk, auto_categories: true } });
        totals.parsed += res.parsed || 0; totals.added += res.added || 0; totals.updated += res.updated || 0;
        totals.skipped += res.skipped || 0; totals.categories_added += res.categories_added || 0;
        totals.errors.push(...(res.errors || []));
        log(`  ${Math.min(i + chunkSize, parsed.rows.length)}/${parsed.rows.length} rows — added ${totals.added}, updated ${totals.updated}, skipped ${totals.skipped}`);
      }
    } else {
      const text = await file.text();
      const kind = detectTextKind(name, text);
      log(`Detected kind: ${kind}`);
      if (kind === "items") {
        const rows = parseItemTemplateRows(text);
        log(`ITEMS template parsed: ${rows.length} row(s)`);
        for (let i = 0; i < rows.length; i += 300) {
          const res = await auth.api("/api/copos/sim/import/rows", { method: "POST", body: { mode: "template", rows: rows.slice(i, i + 300), auto_categories: false } });
          totals.parsed += res.parsed || 0; totals.added += res.added || 0; totals.updated += res.updated || 0;
          totals.skipped += res.skipped || 0; totals.errors.push(...(res.errors || []));
          log(`  ${Math.min(i + 300, rows.length)}/${rows.length} — added ${totals.added}, updated ${totals.updated}, skipped ${totals.skipped}`);
        }
      } else if (kind === "categories") {
        const rows = parseCategoryText(text);
        const res = await auth.api("/api/copos/sim/import/categories", { method: "POST", body: { rows } });
        totals.parsed = res.parsed || 0; totals.added = res.added || 0; totals.updated = res.updated || 0; totals.skipped = res.skipped || 0;
        log(`Categories parsed: ${rows.length} — added ${res.added}, updated ${res.updated}, skipped ${res.skipped}`);
      } else if (kind === "pricing") {
        const rows = parsePricingText(text).map((r) => ({
          code: r.code, description: r.description, unit_cost: r.unit_cost, unit_srp: r.unit_srp,
          qty_case: r.qty_case, case_cost: r.case_cost, case_retail: r.case_retail,
        }));
        log(`Pricing rows parsed: ${rows.length}`);
        for (let i = 0; i < rows.length; i += 300) {
          const res = await auth.api("/api/copos/sim/import/rows", { method: "POST", body: { mode: "template", rows: rows.slice(i, i + 300), auto_categories: false } });
          totals.parsed += res.parsed || 0; totals.updated += res.updated || 0; totals.skipped += res.skipped || 0;
          log(`  ${Math.min(i + 300, rows.length)}/${rows.length} — updated ${totals.updated}`);
        }
      } else if (kind === "counts") {
        const rows = parseCountsText(text);
        const m = /IN(\d{4})(\d{2})/i.exec(name);
        const month = m ? `${m[1]}-${m[2]}` : "";
        log(`Counts parsed: ${rows.length}, month: ${month || "(current)"}`);
        for (let i = 0; i < rows.length; i += 300) {
          const res = await auth.api("/api/copos/sim/import/counts", { method: "POST", body: { month, rows: rows.slice(i, i + 300) } });
          totals.parsed += res.parsed || 0; totals.updated += res.updated || 0; totals.not_found += res.not_found || 0;
          log(`  ${Math.min(i + 300, rows.length)}/${rows.length} — updated ${totals.updated}, not found ${totals.not_found}`);
        }
      } else if (kind === "sale_file") {
        const rows = parseSaleFileText(text);
        log(`Sale file parsed: ${rows.length} row(s)`);
        for (let i = 0; i < rows.length; i += 300) {
          const res = await auth.api("/api/copos/sim/import/sale", { method: "POST", body: { rows: rows.slice(i, i + 300) } });
          totals.parsed += res.parsed || 0; totals.matched += res.matched || 0; totals.not_found += (res.unknown || []).length;
          if (res.unknown?.length) totals.errors.push(`unmatched: ${res.unknown.slice(0, 5).join(", ")}`);
          log(`  ${Math.min(i + 300, rows.length)}/${rows.length} — matched ${totals.matched}, unknown ${totals.not_found}`);
        }
      } else if (kind === "location") {
        const rows = parseLocationText(text);
        log(`Locations parsed: ${rows.length} row(s)`);
        for (let i = 0; i < rows.length; i += 300) {
          const res = await auth.api("/api/copos/sim/import/locations", { method: "POST", body: { rows: rows.slice(i, i + 300) } });
          totals.parsed += res.parsed || 0; totals.stored += res.stored || 0;
          log(`  ${Math.min(i + 300, rows.length)}/${rows.length} — stored ${totals.stored}`);
        }
      } else if (kind === "movement" || kind === "tlog") {
        log(`Kind ${kind} is recognized but not an import file type; CoPOS movement and TLOG files are report/export outputs.`);
        setStatus(`Unsupported import kind: ${kind}`, true);
        return;
      } else {
        log(`Kind ${kind} is recognized but not importable. Use ITEMS template / pricing / categories / counts / sale / location files, or upload the CoPOS 4.1 .xlsx export.`);
        setStatus(`Unsupported import kind: ${kind}`, true);
        return;
      }
    }
    log(`DONE — parsed ${totals.parsed}, added ${totals.added}, updated ${totals.updated}, skipped ${totals.skipped}, matched ${totals.matched}, stored ${totals.stored}, categories +${totals.categories_added}, not found ${totals.not_found}${totals.errors.length ? ", notes: " + totals.errors.slice(0, 5).join("; ") : ""}`);
    setStatus(`Import done: added ${totals.added}, updated ${totals.updated}, skipped ${totals.skipped}.`);
    await loadState();
    if ($("importFile")) $("importFile").value = "";
  } catch (err) {
    log(`ERROR: ${err.message || err}`);
    setStatus(err.message || "Import failed.", true);
    if ($("importFile")) $("importFile").value = "";
  }
}

// ---------------------------------------------------------------------------
// Additional desktop-parity screens: 8.9, merges, replace text, system, depts
// ---------------------------------------------------------------------------
async function renderPricingFiles() {
  setHeader("[8.9]", ">>> Process Price / Sale Files <<<");
  setPrompt(false);
  const ro = isReadOnly() || !canWrite();
  setChoices([
    { label: "Price File", onClick: () => $("pfPriceFile")?.click(), disabled: ro },
    { label: "Sale File", onClick: () => $("pfSaleFile")?.click(), disabled: ro },
    { label: "Back", onClick: () => go("pricing") },
    { label: "Main Menu", onClick: () => go("main") },
  ]);
  $("screen").innerHTML = `
    ${isReadOnly() ? `<div class="screen-note">APP DATABASE (READ-ONLY) — processing pricing/sale files is disabled.</div>` : ""}
    ${!isReadOnly() && !canWrite() ? `<div class="screen-note">Read-only account — processing pricing/sale files is disabled.</div>` : ""}
    <div class="panel" style="margin-top:0">
      <h3>Process Price / Sale Files</h3>
      <div class="hint">8.9.8 Process CoPOS Sales Files (SA######.TXT)<br>8.9.9 Process Price Change Files (IPTMP###.TXT)<br><br>Both file types update matching items in the simulator database.</div>
      <div class="toolbar" style="margin-top:8px">
        <label for="pfPriceFile">8.9.9 Price File (IPTMP###.TXT):</label>
        <input type="file" id="pfPriceFile" accept=".TXT,.txt,.TSV,.tsv" ${ro ? "disabled" : ""}>
        <button type="button" id="pfPriceBtn" class="term-btn" ${ro ? "disabled" : ""}>Import Price File (IPTMP###.TXT)…</button>
      </div>
      <div class="toolbar" style="margin-top:6px">
        <label for="pfSaleFile">8.9.8 Sale File (SA######.TXT):</label>
        <input type="file" id="pfSaleFile" accept=".TXT,.txt,.TSV,.tsv" ${ro ? "disabled" : ""}>
        <button type="button" id="pfSaleBtn" class="term-btn" ${ro ? "disabled" : ""}>Import Sale File (SA######.TXT)…</button>
      </div>
      <div id="pfLog" class="progress" style="margin-top:8px"></div>
    </div>`;
  $("pfPriceBtn")?.addEventListener("click", () => processPricingFileInput($("pfPriceFile")));
  $("pfSaleBtn")?.addEventListener("click", () => processSaleFileInput($("pfSaleFile")));
  $("pfPriceFile")?.addEventListener("change", () => processPricingFileInput($("pfPriceFile")));
  $("pfSaleFile")?.addEventListener("change", () => processSaleFileInput($("pfSaleFile")));
}
async function processPricingFileInput(input) {
  const file = input?.files?.[0];
  if (!file) { setStatus("Choose a price file first.", true); return; }
  if (isReadOnly() || !canWrite()) { setStatus("Processing requires CoPOS database mode with write permission.", true); return; }
  const logEl = $("pfLog");
  const log = (line) => { if (logEl) logEl.textContent += (logEl.textContent ? "\n" : "") + line; };
  try {
    const text = await file.text();
    const rows = parsePricingText(text).map((r) => ({
      code: r.code, description: r.description, unit_cost: r.unit_cost, unit_srp: r.unit_srp,
      qty_case: r.qty_case, case_cost: r.case_cost, case_retail: r.case_retail,
    }));
    log(`8.9.9 Price file parsed: ${rows.length} row(s)`);
    let updated = 0, parsed = 0;
    for (let i = 0; i < rows.length; i += 300) {
      const res = await auth.api("/api/copos/sim/import/rows", { method: "POST", body: { mode: "template", rows: rows.slice(i, i + 300), auto_categories: false } });
      parsed += res.parsed || 0; updated += res.updated || 0;
    }
    log(`DONE — parsed ${parsed}, updated ${updated}`);
    setStatus(`Price file processed: updated ${updated}.`);
    await loadState();
    input.value = "";
  } catch (err) { log(`ERROR: ${err.message || err}`); setStatus(err.message || "Price file failed.", true); input.value = ""; }
}
async function processSaleFileInput(input) {
  const file = input?.files?.[0];
  if (!file) { setStatus("Choose a sale file first.", true); return; }
  if (isReadOnly() || !canWrite()) { setStatus("Processing requires CoPOS database mode with write permission.", true); return; }
  const logEl = $("pfLog");
  const log = (line) => { if (logEl) logEl.textContent += (logEl.textContent ? "\n" : "") + line; };
  try {
    const text = await file.text();
    const rows = parseSaleFileText(text);
    log(`8.9.8 Sale file parsed: ${rows.length} row(s)`);
    let matched = 0, parsed = 0; const unknownTotal = [];
    for (let i = 0; i < rows.length; i += 300) {
      const res = await auth.api("/api/copos/sim/import/sale", { method: "POST", body: { rows: rows.slice(i, i + 300) } });
      parsed += res.parsed || 0; matched += res.matched || 0; unknownTotal.push(...(res.unknown || []));
    }
    log(`DONE — parsed ${parsed}, matched ${matched}, unknown ${unknownTotal.length}${unknownTotal.length ? " (" + unknownTotal.slice(0, 5).join(", ") + ")" : ""}`);
    setStatus(`Sale file processed: matched ${matched}, unknown ${unknownTotal.length}.`);
    await loadState();
    input.value = "";
  } catch (err) { log(`ERROR: ${err.message || err}`); setStatus(err.message || "Sale file failed.", true); input.value = ""; }
}

async function renderMergeItems() {
  setHeader("[4.1.1]", ">>> Merge Items <<<");
  setPrompt(false);
  const ro = isReadOnly() || !canWrite();
  setChoices([{ label: "Back", onClick: () => go("items") }, { label: "Main Menu", onClick: () => go("main") }]);
  const source = state.items.selected || "";
  $("screen").innerHTML = `
    <div class="panel" style="margin-top:0;max-width:720px">
      <h3>4.1.1 Merge Items</h3>
      <div class="hint">Merge one item (source) into another item (target). Sales history and counts move to the target; the source item is deleted.</div>
      <div class="form-grid" style="margin-top:10px">
        <label>Source Item Code (merge FROM)<input id="mi_source" type="text" value="${esc(source)}" ${ro ? "disabled" : ""}></label>
        <label>Target Item Code (keep)<input id="mi_target" type="text" placeholder="existing target item" ${ro ? "disabled" : ""}></label>
      </div>
      <div class="btn-row"><button type="button" id="mi_merge" class="term-btn danger" ${ro ? "disabled" : ""}>Merge Items</button><span id="mi_msg" class="hint"></span></div>
    </div>`;
  $("mi_merge")?.addEventListener("click", async () => {
    if (writeBusy) return;
    if (isReadOnly() || !canWrite()) { setStatus("Merge requires CoPOS database mode with write permission.", true); return; }
    const src = ($("mi_source")?.value || "").trim().replace(/^'/, "");
    const dst = ($("mi_target")?.value || "").trim().replace(/^'/, "");
    if (!src || !dst) { $("mi_msg").textContent = "Enter both source and target item codes."; return; }
    if (src === dst) { $("mi_msg").textContent = "Source and target must differ."; return; }
    if (!window.confirm(`Merge item ${src} into ${dst}? The source item will be deleted.`)) return;
    writeBusy = true;
    try {
      $("mi_msg").textContent = "Merging…";
      const res = await auth.api("/api/copos/sim/merge/items", { method: "POST", body: { source_code: src, target_code: dst } });
      setStatus(`Merged ${res.source} into ${res.target} (${res.sales_lines_moved} sales line(s) moved).`);
      state.items.selected = res.target;
      await loadState();
      go("items");
    } catch (err) { $("mi_msg").textContent = err.message; setStatus(err.message, true); }
    finally { writeBusy = false; }
  });
}

async function renderMergeCategories() {
  setHeader("[4.2]", ">>> Merge Item Categories <<<");
  setPrompt(false);
  const ro = isReadOnly() || !canWrite();
  setChoices([{ label: "Back", onClick: () => go("categories") }, { label: "Main Menu", onClick: () => go("main") }]);
  const source = state.cats.selected || "";
  $("screen").innerHTML = `
    <div class="panel" style="margin-top:0;max-width:720px">
      <h3>Merge Item Categories</h3>
      <div class="hint">Move all items from the source category to the target category, then delete the source category.</div>
      <div class="form-grid" style="margin-top:10px">
        <label>Source Category Code<input id="mc_source" type="text" maxlength="8" value="${esc(source)}" ${ro ? "disabled" : ""}></label>
        <label>Target Category Code<input id="mc_target" type="text" maxlength="8" placeholder="existing target category" ${ro ? "disabled" : ""}></label>
      </div>
      <div class="btn-row"><button type="button" id="mc_merge" class="term-btn danger" ${ro ? "disabled" : ""}>Merge Categories</button><span id="mc_msg" class="hint"></span></div>
    </div>`;
  $("mc_merge")?.addEventListener("click", async () => {
    if (writeBusy) return;
    if (isReadOnly() || !canWrite()) { setStatus("Merge requires CoPOS database mode with write permission.", true); return; }
    const src = ($("mc_source")?.value || "").trim().replace(/^'/, "");
    const dst = ($("mc_target")?.value || "").trim().replace(/^'/, "");
    if (!src || !dst) { $("mc_msg").textContent = "Enter both source and target category codes."; return; }
    if (src === dst) { $("mc_msg").textContent = "Source and target must differ."; return; }
    if (!window.confirm(`Merge category ${src} into ${dst}? Items will be reassigned.`)) return;
    writeBusy = true;
    try {
      $("mc_msg").textContent = "Merging…";
      const res = await auth.api("/api/copos/sim/merge/categories", { method: "POST", body: { source_code: src, target_code: dst } });
      setStatus(`Merged category ${res.source} into ${res.target} (${res.items_moved} item(s) moved).`);
      state.cats.selected = res.target;
      await loadState();
      go("categories");
    } catch (err) { $("mc_msg").textContent = err.message; setStatus(err.message, true); }
    finally { writeBusy = false; }
  });
}

function renderReplaceText() {
  setHeader("[6.9]", ">>> Replace Text in Items <<<");
  setPrompt(false);
  const ro = isReadOnly() || !canWrite();
  setChoices([{ label: "Back", onClick: () => go("inventory") }, { label: "Main Menu", onClick: () => go("main") }]);
  $("screen").innerHTML = `
    <div class="panel" style="margin-top:0;max-width:760px">
      <h3>6.9 Replace Text in Items</h3>
      <div class="hint">Replace text in item descriptions, pack size or receipt description (case-insensitive).</div>
      <div class="form-grid" style="margin-top:10px">
        <label>Search For<input id="rt_search" type="text" ${ro ? "disabled" : ""}></label>
        <label>Replace With<input id="rt_replace" type="text" ${ro ? "disabled" : ""}></label>
      </div>
      <div class="btn-row">
        <label><input type="checkbox" id="rt_description" checked ${ro ? "disabled" : ""}> Description</label>
        <label><input type="checkbox" id="rt_pack" checked ${ro ? "disabled" : ""}> Pack Size</label>
        <label><input type="checkbox" id="rt_receipt" checked ${ro ? "disabled" : ""}> Receipt Desc</label>
      </div>
      <div class="btn-row"><button type="button" id="rt_run" class="term-btn primary" ${ro ? "disabled" : ""}>Replace Text</button><span id="rt_msg" class="hint"></span></div>
    </div>`;
  $("rt_run")?.addEventListener("click", async () => {
    if (writeBusy) return;
    if (isReadOnly() || !canWrite()) { setStatus("Replace requires CoPOS database mode with write permission.", true); return; }
    const search = ($("rt_search")?.value || "").trim();
    if (!search) { $("rt_msg").textContent = "Enter text to search for."; return; }
    const fields = [];
    if ($("rt_description")?.checked) fields.push("description");
    if ($("rt_pack")?.checked) fields.push("pack_size");
    if ($("rt_receipt")?.checked) fields.push("receipt_desc");
    if (!fields.length) { $("rt_msg").textContent = "Select at least one field."; return; }
    if (!window.confirm(`Replace "${search}" with "${$("rt_replace").value}" in ${fields.join(", ")} across matching items?`)) return;
    writeBusy = true;
    try {
      $("rt_msg").textContent = "Replacing…";
      const res = await auth.api("/api/copos/sim/replace-text", { method: "POST", body: {
        search, replace: $("rt_replace").value, fields,
      } });
      $("rt_msg").textContent = `Changed ${res.changed} item(s).`;
      setStatus(`Replaced text in ${res.changed} item(s).`);
      await loadState();
    } catch (err) { $("rt_msg").textContent = err.message; setStatus(err.message, true); }
    finally { writeBusy = false; }
  });
}

async function renderBackupScreen() {
  setHeader("[9.8.1]", ">>> Database — Backup / Restore (backup) <<<");
  setPrompt(false);
  const ro = !canWrite() || isReadOnly();
  setChoices([{ label: "Download Backup", onClick: downloadSimBackup, disabled: ro }, { label: "Back", onClick: () => go("system") }, { label: "Main Menu", onClick: () => go("main") }]);
  const loaded = await loadState();
  const c = state.info?.counts || {};
  $("screen").innerHTML = `
    <div class="panel" style="margin-top:0;max-width:760px">
      <h3>9.8.1 Database Backup</h3>
      <div class="hint">Downloads a complete JSON snapshot (meta, items, categories, locations, counts, sales headers and lines) from the cloud CoPOS D1 database. Restore is done by importing files / D1 operations outside this simulator.</div>
      <div class="metrics" style="margin-top:10px">
        ${[["Items", c.items], ["Categories", c.categories], ["Locations", c.locations], ["Sales", c.sales]].map(([k, v]) => `<div class="metric"><div class="k">${esc(k)}</div><div class="v">${esc(v ?? "—")}</div></div>`).join("")}
      </div>
      <div class="btn-row"><button type="button" id="backupBtn" class="term-btn primary" ${ro ? "disabled" : ""}>Download Backup (JSON)</button><span id="backupMsg" class="hint">${loaded ? "" : "Could not load database state."}</span></div>
    </div>`;
  $("backupBtn")?.addEventListener("click", downloadSimBackup);
}
async function downloadSimBackup() {
  if (isReadOnly() || !canWrite()) { setStatus("Backup requires CoPOS database mode with write permission.", true); return; }
  try {
    const data = await auth.api("/api/copos/sim/backup");
    const stamp = String(data.created_at || new Date().toISOString()).replace(/[:.]/g, "-").slice(0, 19);
    const filename = `copos-sim-backup-${stamp}.json`;
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
    setStatus(`Backup downloaded: ${filename}.`);
    const msg = $("backupMsg"); if (msg) msg.textContent = `Saved ${filename}`;
  } catch (err) {
    const msg = $("backupMsg"); if (msg) msg.textContent = err.message;
    setStatus(err.message || "Backup failed.", true);
  }
}

async function renderDiskUsage() {
  setHeader("[9.8.3]", ">>> Database — Disk Usage <<<");
  setPrompt(false);
  setChoices([{ label: "Refresh", onClick: () => renderDiskUsage(), primary: true }, { label: "Back", onClick: () => go("system") }, { label: "Main Menu", onClick: () => go("main") }]);
  await loadState();
  const c = state.info?.counts || {};
  const approx = (c.items || 0) * 2048 + (c.categories || 0) * 256 + (c.locations || 0) * 256 + (c.sales || 0) * 512;
  $("screen").innerHTML = `
    <div class="panel" style="margin-top:0"><h3>9.8.3 CoPOS Database — Disk Usage</h3>
      <div class="metrics">
        ${[["Items", c.items], ["Categories", c.categories], ["Locations", c.locations], ["Sales", c.sales],
           ["Approx. size", `~${num(Math.round(approx / 1024))} KB`]].map(([k, v]) => `<div class="metric"><div class="k">${esc(k)}</div><div class="v">${esc(v ?? "—")}</div></div>`).join("")}
      </div>
      <div class="hint">Cloud D1 database (managed by Cloudflare). Approximate size is estimated from row counts; use 9.8.1 for a downloadable backup snapshot.</div>
    </div>`;
}

async function renderItemCount() {
  setHeader("[9.10.6]", ">>> Hidden Options — Item Count <<<");
  setPrompt(false);
  setChoices([{ label: "Refresh", onClick: () => renderItemCount(), primary: true }, { label: "Back", onClick: () => go("system") }, { label: "Main Menu", onClick: () => go("main") }]);
  await loadState();
  const c = state.info?.counts || {};
  $("screen").innerHTML = `
    <div class="panel" style="margin-top:0"><h3>9.10.6 Item Count</h3>
      <div class="metrics">
        ${[["Items", c.items], ["Active", c.active], ["Tracked QOH", c.tracked], ["Negative QOH", c.negative], ["Categories", c.categories], ["Locations", c.locations]].map(([k, v]) => `<div class="metric"><div class="k">${esc(k)}</div><div class="v">${esc(v ?? "—")}</div></div>`).join("")}
      </div>
      <div class="hint">Current CoPOS database record counts (revision ${esc(state.info?.rev ?? "—")}).</div>
    </div>`;
}

async function renderDepartments() {
  setHeader("[10.9]", ">>> Department List <<<");
  setPrompt(false);
  setChoices([{ label: "Refresh", onClick: () => renderDepartments(), primary: true }, { label: "Back", onClick: () => go("other") }, { label: "Main Menu", onClick: () => go("main") }]);
  $("screen").innerHTML = `<div class="table-wrap"><table class="data-table"><thead><tr><th class="nosort">Department</th><th class="nosort">Item Count</th></tr></thead><tbody id="deptBody"><tr><td colspan="2">Loading…</td></tr></tbody></table></div>`;
  try {
    const data = await auth.api(`/api/copos/sim/departments?source=${state.source}`);
    const rows = data.rows || [];
    $("deptBody").innerHTML = rows.length
      ? rows.map((r) => `<tr><td>${esc(r.department || "(blank)")}</td><td>${esc(num(r.n))}</td></tr>`).join("")
      : `<tr><td colspan="2">No departments found.</td></tr>`;
    setStatus(`Department list loaded: ${rows.length} department(s).`);
  } catch (err) {
    $("deptBody").innerHTML = `<tr><td colspan="2">${esc(err.message || "Failed.")}</td></tr>`;
    setStatus(err.message || "Department list failed.", true);
  }
}

function referencePayload(code) {
  if (code === ".v") return { head: ".v", title: "Version / License", body: versionText() };
  if (code === "on") {
    return { head: "ON", title: "Signed-on / Station Status",
      body: signedOnText(state.info?.meta?.store_name || "CoPOS Sim Store") };
  }
  const r = referenceScreen(code);
  return { head: code, title: r.title, body: r.body };
}
function renderReference() {
  const code = state.refCode || "11.10";
  const p = referencePayload(code);
  setHeader(`[${p.head}]`, `>>> ${p.title} <<<`);
  setPrompt(false);
  setChoices([{ label: "Back", onClick: back }, { label: "Main Menu", onClick: () => go("main") }]);
  $("screen").innerHTML = `<div class="panel" style="margin-top:0"><h3>${esc(p.title)}</h3>
    <pre class="report-text" style="white-space:pre-wrap;margin:0">${esc(p.body)}</pre>
    <div class="hint" style="margin-top:8px">CoPOS 4.4 public reference / clean-room simulator (not affiliated with CoPOS).</div></div>`;
  setStatus(`${p.title} — type Back/Esc or another option.`);
}
async function renderController() {
  setHeader("[13]", ">>> Controller (server console) <<<");
  setPrompt(true, "Controller Option =>:");
  await loadState();
  const c = state.info?.counts || {};
  const body = controllerStatusText(state.info?.meta?.store_name || "CoPOS Sim Store", c.items || 0, c.categories || 0, new Date().toLocaleString());
  setChoices([
    { label: "STATUS", onClick: () => openReference("13.1"), primary: true },
    { label: "BACKUP", onClick: () => go("backup") },
    { label: "Back", onClick: () => go(state.controllerBack || "main") },
    { label: "Main Menu", onClick: () => go("main") },
  ]);
  const opts = [
    ["13.1", "STATUS — server/CoPOS/controller/backup", () => openReference("13.1")],
    ["13.2", "BACKUP — backup / restore screen", () => go("backup")],
    ["13.3", "CLOUD — CoPOS Cloud (vendor support/backups)", () => openReference("13.3")],
    ["13.4", "UPGRADE — CoPOS/Controller/Kernel", () => openReference("13.4")],
    ["13.5", "POWER — quit/restart/reboot", () => openReference("13.5")],
    ["13.6", "MORE — network/time/devices/terminal speed", () => openReference("13.6")],
  ];
  $("screen").innerHTML = `<div class="panel" style="margin-top:0"><h3>13) Controller (server console)</h3>
    <pre class="report-text" style="white-space:pre-wrap;margin:0 0 10px">${esc(body)}</pre>
    <div class="menu-list" id="controllerMenuList"></div>
    <div class="hint" style="margin-top:8px">Server Option 13 / Ctrl+Alt+F2. Clean-room simulation — no live server or network is touched.</div></div>`;
  const list = $("controllerMenuList");
  for (const [n, label, fn] of opts) {
    const b = document.createElement("button");
    b.type = "button"; b.className = "menu-item";
    b.innerHTML = `<span class="num">${esc(n)})</span><span>${esc(label)}</span>`;
    b.addEventListener("click", fn);
    list.appendChild(b);
  }
  setStatus("Controller (server Option 13 / Ctrl+Alt+F2) — clean-room simulation.");
}
function renderScope(title, text) {
  const m = /^([0-9.]+)\)\s*(.*)$/.exec(title || "");
  const id = m ? m[1] : "";
  const name = m ? m[2] : (title || "Info");
  setHeader(`[${id}]`, `>>> ${name} <<<`);
  setPrompt(false);
  const parent = PARENT[state.current] || "main";
  setChoices([{ label: "Back", onClick: () => go(parent) }, { label: "Main Menu", onClick: () => go("main") }]);
  $("screen").innerHTML = `<div class="panel" style="margin-top:0"><h3>${esc(title)}</h3>
    <div class="hint" style="white-space:pre-line">${esc(text)}</div>
    <div class="hint" style="margin-top:8px">Informational page (not part of the clean-room scope).</div></div>`;
}

// ---------------------------------------------------------------------------
// 11 Help
// ---------------------------------------------------------------------------
function renderHelp() {
  setHeader("[11]", ">>> Help and Resources <<<");
  setPrompt(false);
  setChoices([{ label: "Back", onClick: () => go("main") }, { label: "Main Menu", onClick: () => go("main") }]);
  $("screen").innerHTML = `<div class="help-text">
    <h3>CoPOS web simulator (clean-room)</h3>
    <p>This is an independent, clean-room simulator of CoPOS screens and file formats, based only on CoPOS's publicly published templates, manual and screenshots. It is not affiliated with CoPOS. The desktop version lives in the <strong>copos-sim</strong> repo; this page is its cloud sibling.</p>
    <h3>Data sources (SOURCE bar)</h3>
    <p><strong>CoPOS database</strong> — the simulator's own cloud D1 store, seeded from the terminal's CoPOS 4.1 Item Database export. Read/write according to your account role (admin/staff edit, ring, count and import; admin deletes; read-only accounts inspect/export).</p>
    <p><strong>App database (READ-ONLY)</strong> — a live derived CoPOS view over the cloud Barcode Inventory catalog: UPC→code, title→description, category→derived ≤8-char code, brand→derived ≤6-char code, SRP/cost/QOH from the current inventory schema, department 1, random-weight categories mapped to LBS. No inventory data is modified.</p>
    <h3>What is modeled here</h3>
    <ul>
      <li><strong>1 Register</strong> — ring sale/return lines, active sale windows, member discount, 7% default tax (store constants editable under 9.1), cash/card, persisted sale headers + lines, receipt preview.</li>
      <li><strong>3 Reports</strong> — 3.1 Recap, 3.2 Dept, 3.4 Movement, 3.7 Returns, 3.12 Top Items, 3.21 Daily Sales Movement, 6.5 Valuation, 8.10.7 Missing Cost, 8.10.2 On Sale, 10.10 App ↔ CoPOS Audit (clean-room); date ranges; app mode explains sales reports and serves catalog reports.</li>
      <li><strong>4 Database</strong> — 4.1 Item Database (query/search, server-side clickable heading sort ▲/▼, 100-row pages, add/edit/delete/merge items 4.1.1); 4.2 Categories (add/edit/delete/merge categories); 4.6 Locations; 4.7 Units of Sale reference.</li>
      <li><strong>6 Inventory</strong> — 6.1.1/6.1.2 periodic counts, 6.1.3 count export, 6.2.1 locations, 6.5 valuation, 6.8 item export, 6.9 replace text in descriptions/pack size/receipt desc, 6.10 inactivate reference.</li>
      <li><strong>8 Pricing / Margin</strong> — 8.1/8.2 price &amp; sale editor, 8.9.8 sale-file (SA######.TXT) and 8.9.9 price-file (IPTMP###.TXT) processing, 8.10.1/8.10.2/8.10.7 inquiries.</li>
      <li><strong>9 System</strong> — 9.1 store constants, 9.8.1 JSON database backup download, 9.8.3 disk usage, 9.10.6 item count, and reference pages for 9.4 devices, 9.5 stations, 9.8 paths, 9.15 daily export table, 9.16 email export tables, 9.20 path map, 9.22 member/payment export, 9.24 custom templates.</li>
      <li><strong>13 Controller</strong> — server console status, backup screen shortcut, cloud/upgrade/power/more reference pages (menu line or Ctrl+Alt+F2).</li>
      <li><strong>10 Other</strong> — 10.6.1 file import, 10.6.2 file export (ITEMS/ITMCAT/IPTMP/movement/daily movement/counts/TLOG), 10.8.1 margin/markup calculator, 10.9 department list, 10.10 App ↔ CoPOS Audit, 10.5/10.14/10.17/10.20/10.28/10.30/10.31 reference pages (CoSAT, Remote Register, controller status/channel, USB files, Companion). Import supports CoPOS 4.1 <code>.xlsx</code>, ITEMS###.TXT, ITMCAT.TXT, IPTMP###.TXT, INYYYYMM.TXT, SA######.TXT sale files and in-store location files.</li>
    </ul>
    <h3>Limits / not modeled</h3>
    <ul>
      <li>Movement/TLOG files are export/report outputs, not import files (same as the desktop bridge). Cloud D1 backups download as JSON snapshots rather than SQLite files.</li>
      <li>Tax class suffixes Y1/Y2/Y3 are preserved as text and all count as taxable at the single store tax rate; class-specific rates are not modeled.</li>
      <li>Image/age-restriction/EBT tender flows, membership accounts and menu 2/5/7 modules are out of scope. Main-menu submenus mirror the desktop clone's modeled paths.</li>
      <li><strong>Notify / help:</strong> support 855-772-6767 is shown for CoPOS fidelity and is not affiliated with this simulator.</li>
    </ul>
    <h3>Keyboard</h3>
    <p><code>Esc</code> closes a dialog or goes back one menu; type option numbers (e.g. <code>4.1</code>, <code>6.1.2</code>, <code>10.6.1</code>) in the prompt and press Enter. Date format: YYYY-MM-DD; amounts display with two decimals.</p>
    <h3>Global key commands (same on local Qt/Tk + web)</h3>
    <ul>${GLOBAL_COMMANDS.map(([k, v]) => `<li><code>${esc(k)}</code> — ${esc(v)}</li>`).join("")}</ul>
  </div>`;
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------
function startClock() {
  if (clockStarted) return;
  clockStarted = true;
  const tick = () => {
    const el = $("clock");
    if (el) el.textContent = new Date().toLocaleString("en-US", { month: "2-digit", day: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit" });
  };
  tick();
  setInterval(tick, 30000);
}
function switchSource(src) {
  if (!auth.requireAuth()) return;
  if (state.source === src) return;
  state.source = src;
  state.items.selected = null; state.items.offset = 0;
  state.cats.selected = null; state.locs.selected = null;
  state.register.lines = [];
  state.currentPriceItem = null;
  closeModal();
  renderSourceBar();
  setStatus(src === "app" ? "Switched to App database (READ-ONLY)." : "Switched to CoPOS database.");
  renderScreen();
}
async function boot(session) {
  state.session = session;
  renderSourceBar();
  await loadState();
  startClock();
  renderScreen();
  if (refreshStarted) return;
  refreshStarted = true;
  setInterval(async () => {
    if (!auth.requireAuth() || state.modalOpen) return;
    const tag = document.activeElement?.tagName;
    if (["INPUT", "TEXTAREA", "SELECT"].includes(tag)) return;
    if (state.current === "items") {
      const beforeRev = state.info?.rev;
      await loadState();
      if (state.info?.rev !== beforeRev) await loadItems();
    } else if (state.current === "main" || state.current === "database") await loadState();
  }, 30000);
}

auth = initAuth({
  title: "CoPOS Simulator",
  subtitle: "Clean-room CoPOS simulator · shared Spoilage Tracker login",
  onReady: boot,
});
$("srcCopos").addEventListener("click", () => switchSource("copos"));
$("srcApp").addEventListener("click", () => switchSource("app"));
$("promptInput")?.addEventListener("keydown", (ev) => {
  if (ev.key !== "Enter") return;
  ev.preventDefault();
  const cmd = ($("promptInput").value || "").trim().toLowerCase();
  $("promptInput").value = "";
  if (!cmd) return;
  if (state.current === "controller") {
    const ctrl = {
      "13.1": () => openReference("13.1"), "13.2": () => go("backup"),
      "13.3": () => openReference("13.3"), "13.4": () => openReference("13.4"),
      "13.5": () => openReference("13.5"), "13.6": () => openReference("13.6"),
      "13": () => openController(), "0": () => go(state.controllerBack || "main"),
    };
    if (ctrl[cmd]) { ctrl[cmd](); return; }
  }
  if (cmd === "12" || cmd === "logout" || cmd === "exit" || cmd === "quit" || cmd === ".q") { auth.logout(); return; }
  if (cmd === ".v") { openReference(".v"); return; }
  if (cmd === ".o" || cmd === "o" || cmd === "11.10") { openReference("11.10"); return; }
  if (cmd === "on") { openReference("on"); return; }
  if (cmd === "controller" || cmd === "13") { openController(); return; }
  if (cmd === "10.10") { go("reports", { reportKind: "reconcile" }); return; }
  if (cmd === "3.21") { go("reports", { reportKind: "daily" }); return; }
  if (REFERENCE_SCREENS[cmd]) { openReference(cmd); return; }
  const reportKinds = {
    "3.1": "recap", "3.2": "dept", "3.4": "movement", "3.7": "returns",
    "3.12": "top", "6.5": "valuation", "8.10.2": "on-sale", "8.10.7": "missing-cost",
  };
  if (reportKinds[cmd]) { go("reports", { reportKind: reportKinds[cmd] }); return; }
  const target = COMMANDS[cmd];
  if (target) go(target);
  else setStatus(`Unknown option: ${cmd}. Try 4.1, 3, 6.1.2, 10.6.1, 11, .v, .o or 13.`, true);
});
document.addEventListener("keydown", (ev) => {
  if (!auth.requireAuth()) return;
  if (ev.key === "F10") { ev.preventDefault(); go("help"); return; }
  if (ev.ctrlKey && ev.altKey && ev.key === "F2") { ev.preventDefault(); openController(); return; }
  if (ev.key === "Escape") { ev.preventDefault(); back(); }
});
auth.start();
