// CoPOS Bridge web app (Export cloud inventory -> CoPOS files; import CoPOS -> inventory).
import { initAuth, roleLabel } from "../auth.js";
import {
  DEFAULT_MAPPING, autoCategoryMap, effectiveCategoryMapping, buildCoposExport, detectTextKind,
  parseCategoryText, parsePricingText, parseCountsText, parseLocationText,
  parseSaleFileText, parseMovementText, parseTlogText,
  cleanText, parseNumber, ITEM_COLUMNS, parseTableText,
} from "../lib/format.js";
import {
  parseCoposItemsText, parseCoposItemsFromRows, buildImportPlan,
  compareCounts, tlogSummary, resolveFieldSelection, fieldSelectionLabel, FIELD_SPECS,
  ALL_IMPORT_FIELDS,
} from "../lib/plan.js";
import { parseDailyMovementReport, movementTopProducts } from "../lib/daily.js";
import { parseCoposItemXlsx } from "../lib/xlsx.js";
import {
  AMEND_GROUPS_INFO, AMEND_KIND_LABELS, SUPPORTED_AMEND_KINDS,
  amendSourceRows, AMEND_GROUPS,
} from "../lib/amend.js";
import { makeZip } from "../lib/zip.js";
import { normalizeRegistry, registryToMapping, registrySummary } from "../lib/registry.js";
import { analyticsDailyCsv, analyticsTopCsv } from "../lib/business_metrics.js";

const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const MAPPING_KEY = "copos_bridge_mapping_v1";
const MAPPING_CACHE_KEY = "copos_bridge_mapping_cache_v2";

const state = {
  session: null, catalog: null, selectedDbs: new Set(),
  mapping: { categories: {} }, selectedMappingCategory: null,
  exportResult: null, previewKey: "categories",
  tab: "export",
  importData: null, importPlan: null, countsPreview: null,
  dailyPreview: null, dailyDbSlugs: null,
  dailyCloseSource: null, dailyClosePreview: null, dailyCloseDbSlugs: null,
  sellByRisk: null,
  countRows: null, countMonth: "", countReconcile: null, countReasons: {},
  countReconcileMetaBase: "",
  priceSyncResult: null,
  registry: null, registryLoaded: false, registryError: "", registryFilter: "",
  legacyBrowserMapping: { categories: {} },
  dqResult: null, dqSelected: new Set(), dqSeverity: "", dqKind: "", dqHideTasked: false,
  ledgerResult: null, ledgerOffset: 0, ledgerLoading: false, ledgerInitialized: false,
  scenarioMeta: null, scenarioResult: null, scenarioSavedRun: null, scenarioLoading: false,
  replenishResult: null, replenishLoading: false,
  analyticsResult: null, analyticsLoading: false,
  categoryReference: {}, countsDbSlugs: null,
  amendFile: null, amendKind: "", amendRows: [], amendPlan: null, amendSig: null,
  busy: false, selectedFileKey: null,
};
let auth;

function notice(msg, isError = false) {
  const el = $("notice");
  if (!el) return;
  el.textContent = msg || "";
  el.classList.toggle("error", Boolean(isError) && Boolean(msg));
}
function logLine(line) {
  const el = $("importLog");
  if (!el) return;
  el.textContent += (el.textContent ? "\n" : "") + line;
}
function canWrite() { return Boolean(state.session?.permissions?.canWriteInventory); }
function isAdmin() { return Boolean(state.session?.permissions?.canManageDatabases); }

function parseMappingJson(raw) {
  try {
    const parsed = JSON.parse(raw);
    const categories = parsed && parsed.categories && typeof parsed.categories === "object" && !Array.isArray(parsed.categories)
      ? parsed.categories : {};
    return { ...(parsed && typeof parsed === "object" ? parsed : {}), categories };
  } catch (_) { return { categories: {} }; }
}
function loadLegacyMapping() {
  try { return parseMappingJson(localStorage.getItem(MAPPING_KEY) || "null"); }
  catch (_) { return { categories: {} }; }
}
function loadSavedMapping() {
  try {
    const cached = localStorage.getItem(MAPPING_CACHE_KEY);
    if (cached) return parseMappingJson(cached);
    const legacy = localStorage.getItem(MAPPING_KEY);
    return legacy ? parseMappingJson(legacy) : { categories: {} };
  } catch (_) { return { categories: {} }; }
}
function saveMapping() {
  try { localStorage.setItem(MAPPING_CACHE_KEY, JSON.stringify(state.mapping)); } catch (_) {}
}
function registryReady() { return Boolean(state.registry && state.registryLoaded); }
function applyRegistryResponse(res) {
  state.registry = normalizeRegistry(res);
  state.registryLoaded = true;
  state.registryError = "";
  state.mapping = registryToMapping(state.registry);
  saveMapping();
  if ($("mapBody")) renderMappingTable();
  renderRegistry();
  if (state.catalog) invalidateExport();
}
async function loadSharedRegistry(showNotice = false) {
  if (!auth.requireAuth()) return null;
  try {
    const res = await auth.api("/api/mapping-registry");
    applyRegistryResponse(res);
    if (showNotice) notice(`Shared mapping registry loaded: ${state.registry.summary?.categories ?? Object.keys(state.registry.categories).length} categor(ies), ${registrySummary(state.registry).aliases} alias(es).`);
    return state.registry;
  } catch (err) {
    state.registryLoaded = false;
    state.registryError = err.message || "Shared mapping registry unavailable.";
    if ($("mapBody")) renderMappingTable();
    renderRegistry();
    if (showNotice) notice(state.registryError, true);
    return null;
  }
}
async function persistMappingCategory(name, entry) {
  saveMapping();
  if (!registryReady()) return;
  try {
    const res = await auth.api("/api/mapping-registry/category", {
      method: "POST", body: { name, entry },
    });
    state.registry = normalizeRegistry(res);
    state.mapping = registryToMapping(state.registry);
    saveMapping();
    renderRegistry();
    invalidateExport();
    notice(`Saved category mapping for “${name}” to the shared registry.`);
  } catch (err) {
    notice(`Saved locally only — shared registry update failed: ${err.message}`, true);
  }
}
async function registryWrite(action, body, method = "POST") {
  try {
    const res = await auth.api(`/api/mapping-registry/${action}`, { method, body });
    applyRegistryResponse(res);
    return res;
  } catch (err) {
    notice(err.message || `Mapping registry ${action} failed.`, true);
    return null;
  }
}
function renderRegistry() {
  const bodyIds = ["registryLocationBody", "registryAliasBody", "registryProvenanceBody"];
  if (!bodyIds.every((id) => $(id))) return;
  const status = $("registryStatus");
  if (!registryReady()) {
    if (status) status.textContent = `Shared registry unavailable (${state.registryError || "not loaded yet"}). Using browser-local mapping cache as fallback; edits are saved locally until the registry is reachable.`;
    $("registrySummary").innerHTML = "";
    $("registryLocationBody").innerHTML = `<tr><td colspan="7" class="wrap-more">Registry not loaded — click Refresh registry.</td></tr>`;
    $("registryAliasBody").innerHTML = `<tr><td colspan="7" class="wrap-more">Registry not loaded.</td></tr>`;
    $("registryProvenanceBody").innerHTML = `<tr><td colspan="10" class="wrap-more">Registry not loaded.</td></tr>`;
    return;
  }
  const reg = state.registry;
  const sum = registrySummary(reg);
  $("registrySummary").innerHTML = [
    ["Categories", sum.categories], ["Inactive categories", sum.categories_total - sum.categories],
    ["Location mappings", sum.locations], ["PLU aliases", sum.aliases],
    ["Provenance records", sum.provenance], ["Settings", sum.settings],
  ].map(([k, v]) => statusCard(k, v)).join("");
  if (status) status.textContent = `Shared cloud registry loaded; browser cache is offline fallback. Legacy browser categories present: ${Object.keys(state.legacyBrowserMapping?.categories || {}).length} (use Migrate button to import).`;
  const locations = Object.values(reg.locations || {}).sort((a, b) => a.db_slug.localeCompare(b.db_slug));
  $("registryLocationBody").innerHTML = locations.length ? locations.map((l) => `<tr data-loc="${esc(l.db_slug)}">
    <td class="mono">${esc(l.db_slug)}</td>
    <td><input class="input reg-input" data-f="db_label" value="${esc(l.db_label || "")}" style="width:130px"></td>
    <td><input class="input reg-input" data-f="copos_department" value="${esc(l.copos_department || "1")}" style="width:64px"></td>
    <td><input class="input reg-input" data-f="copos_location" value="${esc(l.copos_location || "")}" style="width:110px"></td>
    <td><input class="input reg-input" data-f="note" value="${esc(l.note || "")}" style="width:180px"></td>
    <td><input type="checkbox" data-f="active" ${l.active ? "checked" : ""}></td>
    <td><button class="btn" type="button" data-act="save-location">Save</button>
        <button class="btn" type="button" data-act="del-location">Remove</button></td></tr>`).join("")
    : `<tr><td colspan="7" class="wrap-more">No locations mapped. Add an aisle mapping above (e.g. produce → dept 1 / location PRODUCE).</td></tr>`;
  for (const tr of document.querySelectorAll("#registryLocationBody tr[data-loc]")) {
    tr.querySelectorAll("button[data-act]").forEach((btn) => btn.addEventListener("click", async () => {
      const slug = tr.dataset.loc;
      if (btn.dataset.act === "del-location") {
        if (!confirm(`Remove location mapping for ${slug}?`)) return;
        await registryWrite("location", { db_slug: slug }, "DELETE");
        return;
      }
      const get = (f) => tr.querySelector(`[data-f="${f}"]`);
      await registryWrite("location", {
        db_slug: slug, db_label: get("db_label").value, copos_department: get("copos_department").value,
        copos_location: get("copos_location").value, note: get("note").value,
        active: get("active").checked ? 1 : 0,
      });
    }));
  }
  const aliases = (reg.plu_aliases || []).slice().sort((a, b) => a.canonical_key.localeCompare(b.canonical_key) || a.alias_code.localeCompare(b.alias_code));
  $("registryAliasBody").innerHTML = aliases.length ? aliases.map((a) => `<tr data-alias-id="${esc(a.id || "")}" data-canon="${esc(a.canonical_key)}" data-alias="${esc(a.alias_code)}">
    <td><input class="input reg-input" data-f="canonical_key" value="${esc(a.canonical_key)}" style="width:150px"></td>
    <td><input class="input reg-input" data-f="alias_code" value="${esc(a.alias_code)}" style="width:110px"></td>
    <td><select class="input reg-input" data-f="alias_kind" style="width:100px">${["plu","alt_code","upc","gtin","vendor"].map((k) => `<option value="${k}" ${a.alias_kind === k ? "selected" : ""}>${k}</option>`).join("")}</select></td>
    <td><input class="input reg-input" data-f="label" value="${esc(a.label || "")}" style="width:140px"></td>
    <td><input class="input reg-input" data-f="note" value="${esc(a.note || "")}" style="width:150px"></td>
    <td><input type="checkbox" data-f="active" ${a.active ? "checked" : ""}></td>
    <td><button class="btn" type="button" data-act="save-alias">Save</button>
        <button class="btn" type="button" data-act="del-alias">Remove</button></td></tr>`).join("")
    : `<tr><td colspan="7" class="wrap-more">No explicit PLU aliases yet. Automatic PLU cross-check rules still apply.</td></tr>`;
  for (const tr of document.querySelectorAll("#registryAliasBody tr[data-alias-id], #registryAliasBody tr[data-canon]")) {
    tr.querySelectorAll("button[data-act]").forEach((btn) => btn.addEventListener("click", async () => {
      if (btn.dataset.act === "del-alias") {
        if (!confirm(`Remove alias ${tr.dataset.canon} ↔ ${tr.dataset.alias}?`)) return;
        const body = { id: Number(tr.dataset.aliasId || 0), canonical_key: tr.dataset.canon, alias_code: tr.dataset.alias };
        await registryWrite("alias", body, "DELETE");
        return;
      }
      const get = (f) => tr.querySelector(`[data-f="${f}"]`);
      await registryWrite("alias", {
        id: Number(tr.dataset.aliasId || 0),
        canonical_key: get("canonical_key").value, alias_code: get("alias_code").value,
        alias_kind: get("alias_kind").value, label: get("label").value, note: get("note").value,
        active: get("active").checked ? 1 : 0,
      });
    }));
  }
  const filter = (state.registryFilter || "").toLowerCase();
  let prov = (reg.field_provenance || []).slice();
  if (filter) prov = prov.filter((p) => [p.entity_type, p.entity_key, p.field_name, p.value, p.source_system, p.source_ref, p.updated_by]
    .some((v) => String(v || "").toLowerCase().includes(filter)));
  $("registryProvenanceBody").innerHTML = prov.length ? prov.map((p) => `<tr data-prov-id="${esc(p.id || 0)}">
    <td>${esc((p.updated_at || "").replace("T", " ").slice(0, 19))}</td>
    <td>${esc(p.entity_type)}</td><td class="mono">${esc(p.entity_key)}</td><td>${esc(p.field_name)}</td>
    <td>${esc((p.value || "").slice(0, 60))}</td><td>${esc(p.source_system)}</td>
    <td>${esc((p.source_ref || "").slice(0, 50))}</td><td>${esc(Number(p.confidence ?? 1).toFixed(2))}</td>
    <td>${esc(p.updated_by || "")}</td><td><button class="btn" type="button" data-act="del-prov">Remove</button></td></tr>`).join("")
    : `<tr><td colspan="10" class="wrap-more">${filter ? "No provenance records match this filter." : "No provenance records yet."}</td></tr>`;
  for (const tr of document.querySelectorAll("#registryProvenanceBody tr[data-prov-id]")) {
    const btn = tr.querySelector("button[data-act='del-prov']");
    if (btn) btn.addEventListener("click", async () => {
      if (!confirm("Remove this provenance record?")) return;
      await registryWrite("provenance", { id: Number(tr.dataset.provId || 0) }, "DELETE");
    });
  }
}
function registryAliasSummaryCounts() { return state.registry ? registrySummary(state.registry) : null; }
function renderRegistryScopeHint() {
  const el = $("registryStatus");
  if (el && state.registryLoaded) renderRegistry();
}

async function loadCatalog(quiet = false) {
  const data = await auth.api("/api/copos/bridge/catalog");
  state.catalog = data;
  const validSlugs = new Set(data.databases.map((d) => d.slug));
  if (!state.selectedDbs.size) for (const d of data.databases) state.selectedDbs.add(d.slug);
  for (const s of [...state.selectedDbs]) if (!validSlugs.has(s)) state.selectedDbs.delete(s);
  renderCatalogMeta();
  renderDbPicker();
  renderMappingTable();
  renderTargetSelect();
  if (!quiet) notice("");
}

function renderCatalogMeta() {
  const c = state.catalog;
  const el = $("stats");
  if (!el || !c) return;
  el.textContent = `${c.databases.length} database(s) · ${c.products.length.toLocaleString()} product(s) · ${c.categories.length} categories`;
}

function renderDbPicker() {
  if (!state.catalog) return;
  const boxes = [$("dbPicker"), $("importDbPicker")].filter(Boolean);
  if (!boxes.length) return;
  if (!state.catalog.databases.length) {
    for (const box of boxes) box.innerHTML = `<div class="hint">No cloud inventory databases yet. Add products in Barcode Inventory first.</div>`;
    return;
  }
  for (const box of boxes) {
    box.innerHTML = state.catalog.databases.map((d) => `<label class="db-check">
      <input type="checkbox" data-db="${esc(d.slug)}" ${state.selectedDbs.has(d.slug) ? "checked" : ""}>
      <span>${esc(d.label)}</span>
      <span class="count">${esc(d.count)} items · ${esc(d.units)} units</span>
    </label>`).join("");
  }
  document.querySelectorAll("#dbPicker input[data-db], #importDbPicker input[data-db]").forEach((cb) => cb.addEventListener("change", () => {
    if (cb.checked) state.selectedDbs.add(cb.dataset.db); else state.selectedDbs.delete(cb.dataset.db);
    renderDbPicker();
    renderTargetSelect();
    invalidateExport();
    clearPlan();
  }));
}

function usedCategories() {
  const set = new Set((state.catalog?.products || []).map((p) => p.category).filter(Boolean));
  return [...set].sort((a, b) => a.localeCompare(b));
}

function mergedMappingEntries() {
  const used = usedCategories();
  const auto = autoCategoryMap(used, DEFAULT_MAPPING);
  const out = [];
  for (const name of used) {
    const override = state.mapping.categories?.[name] || {};
    out.push([name, { ...auto[name], ...override }]);
  }
  return out;
}

function renderMappingTable() {
  const body = $("mapBody");
  if (!body) return;
  const entries = mergedMappingEntries();
  if (!entries.length) {
    body.innerHTML = `<tr><td colspan="7" class="wrap-more">No categorized products in the cloud catalog yet. The export will use Uncategorized defaults.</td></tr>`;
    return;
  }
  body.innerHTML = entries.map(([name, e]) => `<tr data-cat="${esc(name)}" class="${state.selectedMappingCategory === name ? "selected" : ""}" tabindex="0">
    <td class="cat-name" title="${esc(name)}">${esc(name)}</td>
    <td>${mapInput(name, "code", e.code, 8, "text")}</td>
    <td>${mapInput(name, "description", e.description, 30, "text")}</td>
    <td>${mapInput(name, "department", e.department, 4, "text", "70px")}</td>
    <td>${mapSelect(name, "food", e.food, ["Y", "N"], "56px")}</td>
    <td>${mapSelect(name, "random_weight", e.random_weight, ["Y", "N"], "56px")}</td>
    <td>${mapInput(name, "margin", e.margin, 6, "number", "70px")}</td>
  </tr>`).join("");
  body.querySelectorAll("tr[data-cat]").forEach((tr) => {
    tr.addEventListener("click", () => {
      state.selectedMappingCategory = tr.dataset.cat;
      body.querySelectorAll("tr[data-cat]").forEach((x) => x.classList.toggle("selected", x === tr));
    });
  });
  if (state.selectedMappingCategory && !entries.some(([name]) => name === state.selectedMappingCategory)) {
    state.selectedMappingCategory = null;
  }
  body.querySelectorAll("input[data-field], select[data-field]").forEach((el) => {
    const cat = el.dataset.cat, field = el.dataset.field;
    el.addEventListener("change", () => {
      if (!state.mapping.categories[cat]) state.mapping.categories[cat] = {};
      state.mapping.categories[cat][field] = el.value;
      saveMapping();
      persistMappingCategory(cat, state.mapping.categories[cat]).catch(() => {});
    });
  });
}
function mapInput(cat, field, value, maxlength, type, width = "") {
  return `<input type="${type}" data-cat="${esc(cat)}" data-field="${field}" value="${esc(value ?? "")}" ${maxlength ? `maxlength="${maxlength}"` : ""} ${width ? `style="width:${width}"` : ""}>`;
}
function mapSelect(cat, field, value, options, width) {
  return `<select data-cat="${esc(cat)}" data-field="${field}" style="width:${width}">${options.map((o) => `<option value="${o}" ${String(value || "").toUpperCase() === o ? "selected" : ""}>${o}</option>`).join("")}</select>`;
}

function invalidateExport() {
  state.exportResult = null;
  $("exportSummary").innerHTML = "";
  $("exportWarnings").innerHTML = "";
  $("exportDownloads").innerHTML = "";
  $("exportPreviewWrap").classList.add("hidden");
  $("downloadZipBtn").disabled = true;
  if (state.catalog) notice("Export inputs changed — press Generate CoPOS files again.", false);
}

function generateExport() {
  if (!state.catalog) { notice("Catalog is not loaded yet.", true); return; }
  if (!state.selectedDbs.size) { notice("Select at least one inventory database to export.", true); return; }
  const prefix = ($("prefixInput")?.value || "001").trim() || "001";
  const writePricing = Boolean($("writePricing")?.checked);
  try {
    const built = buildCoposExport(state.catalog, effectiveCategoryMapping(state.catalog, state.mapping), {
      databases: [...state.selectedDbs], prefix, write_pricing: writePricing,
    });
    state.exportResult = built;
    state.previewKey = built.files.items ? "items" : "categories";
    renderExportResult(built);
    notice(`Generated ${built.summary.items} items, ${built.summary.categories} categories, ${built.summary.pricing_rows} pricing rows (${built.summary.warnings} warnings).`);
  } catch (err) {
    notice(err.message || "Export failed.", true);
  }
}

function renderExportResult(built) {
  const s = built.summary;
  $("exportSummary").innerHTML = [
    ["Local rows", s.local_rows], ["Items", s.items], ["Categories", s.categories],
    ["Pricing rows", s.pricing_rows], ["Duplicates merged", s.duplicates_merged],
    ["Warnings", s.warnings], ["Notes", s.notes],
  ].map(([k, v]) => `<div class="summary-card"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join("");
  const warns = built.warnings || [];
  const shown = warns.slice(0, 40);
  $("exportWarnings").innerHTML = shown.map((w) => `<div class="${w.level === "warn" ? "warn-item" : "note-item"}">${esc(w.level === "warn" ? "WARN" : "NOTE")} ${esc(w.code || "")} — ${esc(w.message)}</div>`).join("")
    + (warns.length > shown.length ? `<div class="wrap-more">… ${warns.length - shown.length} more warning(s) in manifest.json</div>` : "");
  const downloads = $("exportDownloads");
  downloads.innerHTML = "";
  for (const [key, f] of Object.entries(built.files)) {
    const b = document.createElement("button");
    b.type = "button"; b.className = "btn"; b.textContent = `Download ${f.name}`;
    b.addEventListener("click", () => downloadText(f.name, f.text, f.name.endsWith(".json") ? "application/json" : "text/tab-separated-values"));
    downloads.appendChild(b);
  }
  $("downloadZipBtn").disabled = false;
  const sel = $("previewSelect");
  sel.innerHTML = Object.entries(built.files).map(([k, f]) => `<option value="${k}">${esc(f.name)}</option>`).join("");
  sel.value = state.previewKey;
  $("exportPreviewWrap").classList.remove("hidden");
  renderPreview();
  sel.onchange = () => { state.previewKey = sel.value; renderPreview(); };
}

function renderPreview() {
  const built = state.exportResult;
  if (!built) return;
  const key = state.previewKey;
  const f = built.files[key] || Object.values(built.files)[0];
  if (!f) return;
  $("previewMeta").textContent = `${f.text.length.toLocaleString()} chars · ${f.text.split(/\r?\n/).length.toLocaleString()} lines`;
  const limit = 24000;
  $("filePreview").textContent = f.text.length > limit
    ? f.text.slice(0, limit) + `\n… [preview truncated — download ${f.name} for the full file]`
    : f.text;
}

function downloadText(name, text, mime = "text/plain") {
  const blob = text instanceof Blob ? text : new Blob([text], { type: mime + ";charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function downloadZip() {
  const built = state.exportResult;
  if (!built) return;
  const zip = makeZip(Object.values(built.files).map((f) => ({ name: f.name, data: f.text })));
  downloadText("copos-export.zip", new Blob([zip], { type: "application/zip" }), "application/zip");
  notice("Downloaded copos-export.zip.");
}

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------
function setTab(tab) {
  state.tab = tab;
  $("tabExport").classList.toggle("active", tab === "export");
  $("tabImport").classList.toggle("active", tab === "import");
  $("tabDailyClose").classList.toggle("active", tab === "dailyclose");
  $("tabSellBy").classList.toggle("active", tab === "sellby");
  $("tabCounts").classList.toggle("active", tab === "counts");
  $("tabPriceSync").classList.toggle("active", tab === "pricesync");
  $("tabRegistry").classList.toggle("active", tab === "registry");
  $("tabDqInbox").classList.toggle("active", tab === "dqinbox");
  $("tabOpsLedger").classList.toggle("active", tab === "opsledger");
  $("tabScenarioLab").classList.toggle("active", tab === "scenariolab");
  $("tabReplenish").classList.toggle("active", tab === "replenish");
  if ($("tabAnalytics")) $("tabAnalytics").classList.toggle("active", tab === "analytics");
  $("tabAmend").classList.toggle("active", tab === "amend");
  $("exportPanel").classList.toggle("hidden", tab !== "export");
  $("importPanel").classList.toggle("hidden", tab !== "import");
  $("dailyClosePanel").classList.toggle("hidden", tab !== "dailyclose");
  $("sellByRiskPanel").classList.toggle("hidden", tab !== "sellby");
  $("countsReconcilePanel").classList.toggle("hidden", tab !== "counts");
  $("priceSyncPanel").classList.toggle("hidden", tab !== "pricesync");
  $("registryPanel").classList.toggle("hidden", tab !== "registry");
  $("dqInboxPanel").classList.toggle("hidden", tab !== "dqinbox");
  $("opsLedgerPanel").classList.toggle("hidden", tab !== "opsledger");
  $("scenarioLabPanel").classList.toggle("hidden", tab !== "scenariolab");
  $("replenishPanel").classList.toggle("hidden", tab !== "replenish");
  if ($("analyticsPanel")) $("analyticsPanel").classList.toggle("hidden", tab !== "analytics");
  $("amendPanel").classList.toggle("hidden", tab !== "amend");
  if (tab === "amend") loadAmendBackups().catch(() => {});
  if (tab === "dailyclose") {
    renderDailyCloseScopeHint();
    loadDailyCloseHistory().catch(() => {});
  }
  if (tab === "sellby" && !state.sellByRisk) refreshSellByRisk().catch(() => {});
  if (tab === "counts" && !$("countMonth").value) $("countMonth").value = currentMonthIso();
  if (tab === "pricesync" && !state.priceSyncResult) refreshPriceSync().catch(() => {});
  if (tab === "dqinbox") {
    if (!state.dqResult) loadDqInbox().catch(() => {});
    else renderDqInbox();
  }
  if (tab === "opsledger") initOpsLedger();
  if (tab === "scenariolab") initScenarioLab();
  if (tab === "replenish") initReplenishment();
  if (tab === "analytics" && $("analyticsPanel")) initAnalytics();
}

// ---------------------------------------------------------------------------
// Import
// ---------------------------------------------------------------------------
function slugifyLabel(label) {
  return String(label || "").trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "database";
}
function renderTargetSelect() {
  if (!state.catalog || !$("targetSelect")) return;
  const sel = $("targetSelect");
  const prev = sel.value;
  // Dropdown options follow the databases checked in Scope above. Pick one DB
  // for a single-target import, or Write selected databases for multi-write.
  const dbs = (state.catalog.databases || []).filter((d) => state.selectedDbs.has(d.slug));
  const multiOpt = dbs.length > 1
    ? `<option value="__selected__">Write selected databases (${dbs.length}) — update all checked DBs</option>`
    : "";
  const existing = dbs.map((d) => `<option value="${esc(d.slug)}">${esc(d.label)} (${d.count})</option>`).join("");
  sel.innerHTML = `${multiOpt}${existing}<option value="__new__">+ New database label…</option>`;
  if (prev && [...sel.options].some((o) => o.value === prev)) sel.value = prev;
  else if (state.selectedDbs.size === 1) sel.value = [...state.selectedDbs][0];
  else if (dbs.length) sel.value = dbs[0].slug;
  else sel.value = "__new__";
  if (sel.value === "__selected__" && dbs.length < 2) sel.value = dbs.length ? dbs[0].slug : "__new__";
  updateNewTargetVisibility();
  sel.onchange = () => { updateNewTargetVisibility(); clearPlan(); };
}
function chosenTarget() {
  const sel = $("targetSelect");
  if (!sel) return { slug: "", label: "copos-import", isNew: true, mode: "single", slugs: [] };
  if (sel.value === "__selected__") {
    const dbs = (state.catalog?.databases || []).filter((d) => state.selectedDbs.has(d.slug));
    return {
      slug: "__selected__", label: `Write selected (${dbs.length}): ${dbs.map((d) => d.label).join(", ")}`,
      isNew: false, mode: "selected", slugs: dbs.map((d) => d.slug),
    };
  }
  if (sel.value === "__new__") {
    const label = ($("newTargetInput")?.value || "copos-import").trim() || "copos-import";
    return { slug: slugifyLabel(label), label, isNew: true, mode: "single", slugs: [] };
  }
  const db = (state.catalog?.databases || []).find((d) => d.slug === sel.value);
  const label = db ? db.label : sel.value;
  return { slug: sel.value, label, isNew: false, mode: "single", slugs: [sel.value] };
}
function updateNewTargetVisibility() {
  const wrap = $("newTargetWrap");
  if (!wrap) return;
  wrap.classList.toggle("hidden", $("targetSelect")?.value !== "__new__");
}
function chosenTargetLabel() { return chosenTarget().label; }
function selectedFieldsFromUi() {
  const boxes = [...document.querySelectorAll("#fieldChecks input[data-field]")];
  const sel = boxes.filter((b) => b.checked).map((b) => b.dataset.field);
  if (!sel.length) throw new Error("Select at least one import field (or use All fields).");
  if (sel.length === ALL_IMPORT_FIELDS.length) return null;
  return sel;
}
function setFieldChecks(fields) {
  const all = fields === "all" || fields === null;
  for (const b of document.querySelectorAll("#fieldChecks input[data-field]")) {
    b.checked = all ? true : fields.includes(b.dataset.field);
  }
  clearPlan();
}
function clearPlan() {
  state.importPlan = null;
  $("applyPlanBtn").disabled = true;
  $("planSummary").innerHTML = "";
  $("planWarnings").innerHTML = "";
  $("planTableWrap").innerHTML = "";
  $("planMeta").textContent = "";
  state.countsPreview = null;
  state.countsDbSlugs = null;
  if ($("applyCountsBtn")) $("applyCountsBtn").disabled = true;
  if ($("countsSummary")) $("countsSummary").innerHTML = "";
  if ($("countsTableWrap")) $("countsTableWrap").innerHTML = "";
  if ($("countsMeta")) $("countsMeta").textContent = "";
  state.dailyPreview = null;
  state.dailyDbSlugs = null;
  if ($("applyDailyBtn")) $("applyDailyBtn").disabled = true;
  if ($("dailySummary")) $("dailySummary").innerHTML = "";
  if ($("dailyTopWrap")) $("dailyTopWrap").innerHTML = "";
  if ($("dailyTableWrap")) $("dailyTableWrap").innerHTML = "";
  if ($("dailyMeta")) $("dailyMeta").textContent = "";
}

function clearImportPanels() {
  $("itemsImportOptions").classList.add("hidden");
  $("countsImportOptions").classList.add("hidden");
  if ($("dailyMovementOptions")) $("dailyMovementOptions").classList.add("hidden");
  $("passiveImportInfo").classList.add("hidden");
  $("importFileSummary").innerHTML = "";
  $("passiveInfoBody").innerHTML = "";
  $("importLog").textContent = "";
  clearPlan();
}

async function handleImportFile(file) {
  if (!file) return;
  if (!state.catalog) await loadCatalog(true).catch(() => {});
  clearImportPanels();
  state.importData = null;
  state.selectedFileKey = null;
  $("fileInfo").textContent = `${file.name} · ${(file.size / 1024).toFixed(1)} KB`;
  logLine(`Reading ${file.name}…`);
  try {
    const low = file.name.toLowerCase();
    if (low.endsWith(".xlsx") || low.endsWith(".xlsm")) {
      const parsed = await parseCoposItemXlsx(await file.arrayBuffer());
      const rows = parseCoposItemsFromRows(parsed.rows);
      state.importData = { kind: "items", rows, fileName: file.name, sourceKind: "xlsx", meta: parsed.meta, rawCount: parsed.rows.length };
      logLine(`CoPOS 4.1 XLSX parsed: ${parsed.rows.length} item row(s), sheet ${parsed.meta.sheet}; extras: ${parsed.meta.extra_headers.join(", ") || "none"}; ignored headers: ${parsed.meta.ignored_headers.join(", ") || "none"}.`);
      renderImportFileSummary();
      notice(`XLSX parsed: ${parsed.rows.length} item rows. Nothing written yet — review fields and preview.`);
      return;
    }
    const text = await file.text();
    const kind = detectTextKind(file.name, text);
    logLine(`Detected file kind: ${kind}`);
    if (kind === "items") {
      const rows = parseCoposItemsText(text);
      state.importData = { kind: "items", rows, fileName: file.name, sourceKind: "template", rawCount: rows.length };
      renderImportFileSummary();
      notice(`ITEMS template parsed: ${rows.length} item rows. Review fields and preview.`);
    } else if (kind === "pricing") {
      const pricing = parsePricingText(text);
      const rows = parseCoposItemsFromRows(pricing.map((r) => ({
        code: r.code, description: r.description, unit_cost: r.unit_cost, unit_srp: r.unit_srp,
        qty_case: r.qty_case, case_cost: r.case_cost, case_retail: r.case_retail,
      })));
      state.importData = { kind: "items", rows, fileName: file.name, sourceKind: "pricing", rawCount: rows.length };
      logLine(`Pricing file parsed: ${rows.length} price row(s) — use Price (SRP) field with Preview/Apply.`);
      renderImportFileSummary();
      notice(`IPTMP pricing parsed: ${rows.length} rows. Tick Prices only and preview to update SRPs.`);
    } else if (kind === "counts") {
      const rows = parseCountsText(text);
      const m = /IN(\d{4})(\d{2})/i.exec(file.name);
      const month = m ? `${m[1]}-${m[2]}` : "";
      state.importData = { kind: "counts", rows, month, fileName: file.name, rawCount: rows.length };
      logLine(`Counts parsed: ${rows.length} row(s), month ${month || "(current)"}.`);
      renderImportFileSummary();
      notice(`Counts parsed: ${rows.length} rows. Compare counts before applying.`);
    } else if (kind === "categories") {
      const rows = parseCategoryText(text);
      const ref = {};
      for (const r of rows) {
        const code = cleanText(r.code).toUpperCase();
        if (!code) continue;
        ref[code] = {
          code,
          description: cleanText(r.description),
          food_item: cleanText(r.food_item || "Y"),
          random_weight: cleanText(r.random_weight || "N"),
          margin: parseNumber(r.margin),
        };
      }
      state.categoryReference = ref;
      state.importData = { kind: "categories", rows, fileName: file.name, rawCount: rows.length };
      logLine(`ITMCAT categories loaded as category reference: ${Object.keys(ref).length} code(s). Item preview/apply will resolve category codes using this reference.`);
      renderImportFileSummary();
      notice(`Category reference loaded: ${Object.keys(ref).length} codes. Now choose an ITEMS/pricing file to preview imports.`);
    } else if (kind === "location") {
      const rows = parseLocationText(text);
      state.importData = { kind: "location", rows, fileName: file.name, rawCount: rows.length };
      logLine(`Location file parsed: ${rows.length} location row(s) (reference only in web bridge).`);
      renderImportFileSummary();
    } else if (kind === "sale_file") {
      const rows = parseSaleFileText(text);
      state.importData = { kind: "sale_file", rows, fileName: file.name, rawCount: rows.length };
      logLine(`Sale file parsed: ${rows.length} row(s) (reference summary; sale prices can be exported/imported via item files).`);
      renderImportFileSummary();
      notice(`Sale file parsed: ${rows.length} row(s). Reference summary shown below.`);
    } else if (kind === "daily_movement") {
      const parsed = parseDailyMovementReport(text);
      state.importData = {
        kind: "daily_movement", rows: parsed.rows, metadata: parsed.metadata,
        totals: parsed.totals, fileName: file.name, rawCount: parsed.rows.length,
      };
      logLine(`Daily movement report parsed: ${parsed.rows.length} row(s), period ${parsed.metadata.from_date} → ${parsed.metadata.to_date}, Qty Sold ${parsed.metadata.summary?.qty_sold ?? "?"}, Qty Spoiled ${parsed.rows.reduce((s, r) => s + (Number(r.qty_spoiled) || 0), 0)}.`);
      renderImportFileSummary();
      notice(`Daily movement parsed: ${parsed.rows.length} row(s). Preview daily movement before applying.`);
    } else if (kind === "movement") {
      const rows = parseMovementText(text);
      state.importData = { kind: "movement", rows, fileName: file.name, rawCount: rows.length };
      logLine(`Movement report parsed: ${rows.length} row(s) (reference summary).`);
      renderImportFileSummary();
      notice(`Movement report parsed: ${rows.length} row(s). Reference summary shown below.`);
    } else if (kind === "tlog") {
      const txns = parseTlogText(text);
      const summary = tlogSummary(txns, state.catalog);
      state.importData = { kind: "tlog", rows: txns, fileName: file.name, rawCount: txns.length, summary };
      logLine(`TLOG parsed: ${summary.transactions} transaction(s), ${summary.lines} line(s), net ${summary.net_sale.toFixed(2)}, unmatched codes ${summary.unmatched.length}.`);
      renderImportFileSummary();
      notice(`TLOG parsed: ${summary.transactions} transaction(s) — summary shown below.`);
    } else {
      state.importData = { kind: kind || "unknown", rows: [], fileName: file.name, rawCount: 0 };
      logLine(`File kind ${kind}; no web bridge parser/apply for this file type yet.`);
      renderImportFileSummary();
    }
  } catch (err) {
    logLine(`ERROR: ${err.message || err}`);
    notice(err.message || "Could not parse file.", true);
  }
}

function renderMovementTopTable(top, mode = "daily") {
  const rows = top || [];
  if (!rows.length) return "";
  const num = (v) => (v === null || v === undefined || v === "" ? "" : esc(Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 })));
  if (mode === "daily") {
    return `<div class="panel-title"><h3>Top 10 products by Qty Sold</h3></div>
      <table class="counts-table movement-top-table">
        <thead><tr><th>#</th><th>Code</th><th>Description</th><th>Qty Sold</th><th>On sale</th><th>Qty Spoiled</th><th>Sales $</th><th>Match</th><th>DB</th><th>Stock after</th></tr></thead>
        <tbody>${rows.map((r) => `<tr class="${r.negative ? "row-negative" : ""}">
          <td>${esc(r.rank)}</td><td class="mono">${esc(r.code)}</td>
          <td title="${esc(r.description || "")}">${esc(r.description || "")}</td>
          <td>${num(r.qty_sold ?? r.units)}</td><td>${num(r.qty_sold_on_sale ?? r.secondary)}</td>
          <td>${num(r.qty_spoiled)}</td><td>${num(r.total_srp ?? r.amount)}</td>
          <td>${r.matched ? `<span class="status-pill status-matched">matched</span>` : `<span class="status-pill status-unchanged">not found</span>`}</td>
          <td>${esc(r.local_db || r.db || "—")}</td>
          <td>${r.target_qty !== undefined && r.target_qty !== null ? num(r.target_qty) : "—"}</td>
        </tr>`).join("")}</tbody></table>`;
  }
  return `<div class="panel-title"><h3>Top 10 products by 6-month units sold</h3></div>
    <table class="counts-table movement-top-table">
      <thead><tr><th>#</th><th>Code</th><th>Description</th><th>6-mo units</th><th>3-mo</th><th>30-day</th><th>SRP</th><th>Status</th></tr></thead>
      <tbody>${rows.map((r) => `<tr>
        <td>${esc(r.rank)}</td><td class="mono">${esc(r.code)}</td>
        <td title="${esc(r.description || "")}">${esc(r.description || "")}</td>
        <td>${num(r.sold_6mo ?? r.units)}</td><td>${num(r.sold_3mo ?? r.secondary)}</td>
        <td>${num(r.sold_30d ?? r.tertiary)}</td><td>${r.srp === null || r.srp === undefined || r.srp === "" ? "" : esc(Number(r.srp).toFixed(2))}</td>
        <td>${esc(r.inactive || r.status || "")}</td>
      </tr>`).join("")}</tbody></table>`;
}

function renderImportFileSummary() {
  const d = state.importData;
  if (!d) return;
  $("importFileSummary").innerHTML = [
    ["File kind", d.kind === "items" ? (d.sourceKind === "xlsx" ? "items (XLSX snapshot)" : d.sourceKind === "pricing" ? "pricing → items" : "items template") : d.kind],
    [d.kind === "tlog" ? "Transactions" : "Parsed rows", d.rows.length],
    [d.kind === "tlog" ? "Lines" : "Source rows", d.kind === "tlog" ? d.summary?.lines ?? 0 : (d.rawCount ?? d.rows.length)],
    ["Category reference", Object.keys(state.categoryReference || {}).length],
  ].map(([k, v]) => `<div class="summary-card"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join("");
  if (d.kind === "items") {
    $("itemsImportOptions").classList.remove("hidden");
    renderTargetSelect();
    updateNewTargetVisibility();
    $("planMeta").textContent = `${d.rows.length} row(s) parsed — Target database for new items follows checked databases; choose a single DB or Write selected databases for multi-write.`;
    logLine(`Rows ready for bridge import: ${d.rows.length}.`);
  } else if (d.kind === "counts") {
    $("countsImportOptions").classList.remove("hidden");
    $("countsMeta").textContent = `${d.rows.length} count row(s) · file month ${d.month || "(current)"}`;
  } else if (d.kind === "daily_movement") {
    $("dailyMovementOptions").classList.remove("hidden");
    const spoiled = d.rows.reduce((s, r) => s + (Number(r.qty_spoiled) || 0), 0);
    $("dailyMeta").textContent = `${d.rows.length} row(s) · period ${d.metadata.from_date} → ${d.metadata.to_date} · Qty Sold ${d.metadata.summary?.qty_sold ?? "?"} · Qty Spoiled ${spoiled} · choose database scope above, then Preview daily movement`;
    if (!canWrite()) notice("Daily movement parsed, but your account is read-only — applying is disabled.", true);
  } else if (d.kind === "movement") {
    $("passiveImportInfo").classList.remove("hidden");
    const top = movementTopProducts(d.rows, 10);
    $("passiveInfoBody").innerHTML = `<p class="hint">${esc(d.kind)} file has ${d.rows.length} parsed row(s). Showing the top 10 products by 6-month units sold before any import. This type is shown for reference only in the web bridge; no inventory writes apply.</p>`
      + renderMovementTopTable(top, "movement");
  } else if (d.kind === "tlog") {
    $("passiveImportInfo").classList.remove("hidden");
    const sm = d.summary || {};
    const cards = [
      ["Transactions", sm.transactions], ["Sales", sm.sales_count], ["Returns", sm.return_count],
      ["Gross", (sm.gross_sale ?? 0).toFixed(2)], ["Tax", (sm.sales_tax ?? 0).toFixed(2)],
      ["Net", (sm.net_sale ?? 0).toFixed(2)], ["COGS", (sm.cogs ?? 0).toFixed(2)],
      ["Gross profit", (sm.gross_profit ?? 0).toFixed(2)], ["Line items", sm.lines],
      ["Unmatched codes", (sm.unmatched || []).length],
    ].map(([k, v]) => `<div class="summary-card"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join("");
    const tops = (sm.top_items || []).map((t) => `${t.code || "(unknown)"} — qty ${t.quantity} — sales ${typeof t.extension === "number" ? t.extension.toFixed(2) : t.extension}`).join("\n");
    const unm = (sm.unmatched || []).slice(0, 50);
    $("passiveInfoBody").innerHTML = `<p class="hint">TLOG parsed for reporting/reference in the web bridge. No inventory writes apply from TLOG here; use the desktop bridge CLI for staged sales reports.</p><div class="summary-grid">${cards}</div>`
      + (tops ? `<pre class="file-preview">${esc("Top items:\n" + tops)}</pre>` : "")
      + (unm.length ? `<pre class="file-preview">${esc("Unmatched codes:\n" + unm.join("\n"))}</pre>` : "");
  } else {
    $("passiveImportInfo").classList.remove("hidden");
    const preview = (d.rows || []).slice(0, 120).map((r) => `${r.code || r.location_code || ""} — ${r.description || ""}${r.sale_price !== undefined && r.sale_price !== null ? " — sale $" + r.sale_price : ""}${r.srp !== undefined ? " — SRP " + r.srp : ""}${r.vendor !== undefined ? " — vendor " + r.vendor : ""}${r.quantity !== undefined ? " — qty " + r.quantity : (r.linear_feet !== undefined ? " — " + r.linear_feet + " ft" : "")}`).join("\n");
    $("passiveInfoBody").innerHTML = `<p class="hint">${esc(d.kind)} file has ${d.rows.length} parsed row(s). This type is shown for reference only in the web bridge; no inventory writes apply.</p>`
      + (preview ? `<pre class="file-preview">${esc(preview)}</pre>` : "");
  }
}

function previewPlan() {
  if (!state.importData || state.importData.kind !== "items") return;
  let fields;
  try { fields = selectedFieldsFromUi(); } catch (err) { notice(err.message, true); return; }
  const target = chosenTarget();
  if (target.isNew && !target.label) { notice("Enter a new target database label.", true); return; }
  const multi = target.mode === "selected";
  if (multi && !target.slugs.length) { notice("Check at least one database in Databases to match/update (import scope) for Write selected databases.", true); return; }
  const options = {
    fields,
    overwrite: Boolean($("optOverwrite").checked),
    overwrite_qty: Boolean($("optOverwriteQty").checked),
    apply_new: Boolean($("optCreateNew").checked),
    target_label: target.label,
    target_slug: multi ? "" : target.slug,
    target_only: !multi,
    multi_target: multi,
    write_mode: multi ? "selected" : "single",
    new_target_slugs: multi ? target.slugs : [target.slug],
    mapping: effectiveCategoryMapping(state.catalog, state.mapping),
    db_slugs: multi ? target.slugs : (target.isNew ? null : [target.slug]),
    categories_by_code: state.categoryReference || {},
  };
  try {
    const plan = buildImportPlan(state.importData.rows, state.catalog, options);
    state.importPlan = { plan, options };
    renderPlan(plan, options);
    logLine(`Plan built: matched ${plan.counts.matched}, new ${plan.counts.new}, conflicts ${plan.counts.conflicts}, duplicate CoPOS rows ${plan.counts.duplicate_copos}. Fields: ${fieldSelectionLabel(plan.selected_fields)}.`);
    $("applyPlanBtn").disabled = !canWrite() || !plan.entries.length;
    if (!canWrite()) notice("Plan ready, but your account is read-only — applying is disabled.", true);
    else notice("Plan ready — review below, then Apply import.");
  } catch (err) {
    notice(err.message || "Could not build import plan.", true);
  }
}

function renderPlan(plan, options) {
  const c = plan.counts;
  $("planSummary").innerHTML = [
    ["Matched", c.matched], ["New", c.new], ["Conflicts", c.conflicts],
    ["Duplicate CoPOS", c.duplicate_copos], ["Fields", fieldSelectionLabel(plan.selected_fields)],
    ["Target DB", plan.target_label || options.target_label],
  ].map(([k, v]) => `<div class="summary-card"><div class="k">${esc(k)}</div><div class="v" style="${k === "Fields" || k === "Target DB" ? "font-size:14px" : ""}">${esc(v)}</div></div>`).join("");
  $("planMeta").textContent = `Options: ${options.overwrite ? "overwrite differing fields" : "fill empty only"} · ${options.overwrite_qty ? "overwrite QOH" : "leave existing quantities"} · ${options.apply_new ? "create new items" : "update existing only"}`;
  const warns = [];
  for (const e of plan.entries) {
    if (e.conflicts?.length) warns.push({ level: "warn", text: `${e.item_code}: conflicts — ${e.conflicts.map((x) => `${FIELD_SPECS[x.field]?.gui_label || x.field}: local ${JSON.stringify(x.ours)} vs CoPOS ${JSON.stringify(x.copos)}`).join("; ")}` });
  }
  const shownWarn = warns.slice(0, 60);
  $("planWarnings").innerHTML = shownWarn.map((w) => `<div class="${w.level === "warn" ? "warn-item" : "note-item"}">${esc(w.text)}</div>`).join("")
    + (warns.length > shownWarn.length ? `<div class="wrap-more">… ${warns.length - shownWarn.length} more conflicted item(s)</div>` : "");
  const shown = plan.entries.slice(0, 250);
  const fillKeys = (e) => Object.keys(e.fill || {}).filter((k) => k !== "upc" && k !== "lookup_status" && k !== "lookup_sources").map((k) => `${FIELD_SPECS[k]?.gui_label || k}=${esc(e.fill[k])}`).join(", ");
  const conflictText = (e) => (e.conflicts || []).map((x) => `${FIELD_SPECS[x.field]?.gui_label || x.field}: ${esc(x.ours)}→${esc(x.copos)}`).join("; ");
  $("planTableWrap").innerHTML = shown.length ? `<table class="plan-table">
    <thead><tr><th>Status</th><th>CoPOS code</th><th>CoPOS description</th><th>Match / local</th><th>Fill / change</th><th>Conflicts</th></tr></thead>
    <tbody>${shown.map((e) => {
      const localText = e.local ? `${e.local.db || e.local.db_slug} · ${e.local.upc}` : "—";
      return `<tr class="${e.status === "new" ? "row-new" : ""}">
        <td><span class="status-pill ${e.status === "matched" ? "status-matched" : "status-new"}">${e.status === "new" ? "new" : "matched"}</span>${(e.conflicts || []).length ? `<br><span class="status-pill status-conflict">${e.conflicts.length} conflict(s)</span>` : ""}</td>
        <td class="mono">${esc(e.item_code || "")}</td>
        <td title="${esc(e.copos?.description || "")}">${esc(e.copos?.description || "")}</td>
        <td title="${esc(localText)}">${esc(localText)}</td>
        <td title="${fillKeys(e)}">${fillKeys(e) || "—"}</td>
        <td title="${conflictText(e)}">${conflictText(e) || "—"}</td>
      </tr>`;
    }).join("")}</tbody></table>${plan.entries.length > shown.length ? `<div class="wrap-more">Preview shows first ${shown.length} of ${plan.entries.length} entries; Apply processes all rows in batches.</div>` : ""}`
    : `<div class="wrap-more">No entries — the file had no usable item codes.</div>`;
}

async function applyPlan() {
  if (!state.importPlan || !canWrite() || state.busy) return;
  const { options, plan } = state.importPlan;
  const rows = state.importData.rows;
  if (options.apply_new) {
    const newCodes = Number(plan.counts?.new ?? plan.entries.filter((e) => e.status === "new").length) || 0;
    const targets = options.write_mode === "selected"
      ? (Array.isArray(options.db_slugs) ? options.db_slugs.length : 1)
      : 1;
    const newRows = newCodes * Math.max(1, targets);
    const targetDesc = options.write_mode === "selected"
      ? `${Math.max(1, targets)} selected database(s)`
      : `target database "${options.target_label}"`;
    const msg = `Are you sure you want to write ${newRows} new items?\n\n` +
      `This will create ${newCodes} new CoPOS item(s) × ${Math.max(1, targets)} target(s) = ${newRows} new row(s) in ${targetDesc}.\n` +
      `Tick "Create new items" to create missing products in the target database; leave it unticked to update existing products only.`;
    if (!window.confirm(msg)) {
      logLine("Import cancelled — new items confirmation declined.");
      notice("Import cancelled — no changes applied.");
      return;
    }
    logLine(`Confirmed writing ${newRows} new item row(s).`);
  }
  state.busy = true;
  $("applyPlanBtn").disabled = true;
  let added = 0, updated = 0, skipped = 0, conflicts = 0, createdDb = false, errors = 0;
  try {
    logLine(`Applying import to target "${options.target_label}" in batches…`);
    for (let i = 0; i < rows.length; i += 300) {
      const chunk = rows.slice(i, i + 300);
      const res = await auth.api("/api/copos/bridge/import", {
        method: "POST", body: {
          rows: chunk, fields: options.fields, overwrite: options.overwrite,
          overwrite_qty: options.overwrite_qty, apply_new: options.apply_new,
          target_label: options.target_label, mapping: options.mapping,
          write_mode: options.write_mode || "single",
          db_slugs: options.db_slugs, categories_by_code: options.categories_by_code || {},
        },
      });
      added += res.added || 0; updated += res.updated || 0; skipped += res.skipped || 0;
      conflicts += res.conflicts || 0; errors += (res.items || []).filter((x) => x.status === "missing_local").length;
      createdDb = createdDb || Boolean(res.created_db);
      logLine(`  ${Math.min(i + 300, rows.length)}/${rows.length} — added ${added}, updated ${updated}, skipped ${skipped}${res.created_db ? ", target database created" : ""}`);
    }
    logLine(`DONE — added ${added}, updated ${updated}, skipped ${skipped}, conflicts seen ${conflicts}, created target DB ${createdDb ? "yes" : "no"}.`);
    notice(`Import applied: added ${added}, updated ${updated}, skipped ${skipped}.`);
    state.importPlan = null;
    await loadCatalog(true);
  } catch (err) {
    logLine(`ERROR: ${err.message || err}`);
    notice(err.message || "Import failed.", true);
  } finally {
    state.busy = false;
    $("applyPlanBtn").disabled = true;
  }
}

function isoDateOffset(days = 0) {
  const d = new Date();
  d.setDate(d.getDate() + days);
  const y = d.getFullYear(), m = String(d.getMonth() + 1).padStart(2, "0"), day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}
function initDailyCloseDates() {
  if ($("dailyCloseFrom") && !$("dailyCloseFrom").value) $("dailyCloseFrom").value = isoDateOffset(-1);
  if ($("dailyCloseTo") && !$("dailyCloseTo").value) $("dailyCloseTo").value = isoDateOffset(-1);
  renderDailyCloseScopeHint();
}
function dcLog(line) {
  const el = $("dailyCloseLog");
  if (!el) return;
  el.textContent += (el.textContent ? "\n" : "") + line;
}
function selectedScopeSlugs() {
  const valid = new Set((state.catalog?.databases || []).map((d) => d.slug));
  return [...state.selectedDbs].filter((s) => valid.has(s));
}
function renderDailyCloseScopeHint() {
  const el = $("dailyCloseScopeHint");
  if (!el) return;
  const scope = selectedScopeSlugs();
  const labels = scope.map((s) => state.catalog?.databases?.find((d) => d.slug === s)?.label || s);
  el.textContent = scope.length
    ? `Database scope (from Export/Import checked databases): ${labels.join(", ")}`
    : "No inventory databases are checked — check databases in Export → CoPOS or Import ← CoPOS scope first.";
}
function statusCard(label, value) {
  return `<div class="summary-card"><div class="k">${esc(label)}</div><div class="v">${esc(value)}</div></div>`;
}
function renderReconciliationHtml(rec) {
  if (!rec || !rec.summary || !(rec.summary.items > 0)) {
    return `<div class="hint" style="margin-top:10px">Qty Spoiled reconciliation: no CoPOS spoilage or manual Spoilage Tracker throw-aways in this period${rec && rec.available === false ? " (Spoilage Tracker unavailable)" : ""}.</div>`;
  }
  const s = rec.summary;
  const cards = [
    ["CoPOS Qty Spoiled (units)", s.copos_units || 0],
    ["ST manual throw-aways", s.spoilage_tracker_units || 0],
    ["Matched", s.matched || 0],
    ["CoPOS higher", s.copos_higher || 0],
    ["ST higher", s.spoilage_tracker_higher || 0],
    ["Difference units", s.difference_units || 0],
  ].map(([k, v]) => statusCard(k, v)).join("");
  const rows = (rec.rows || []).slice().sort((a, b) => Math.abs(b.difference || 0) - Math.abs(a.difference || 0)).slice(0, 200);
  const table = rows.length ? `<table class="counts-table"><thead><tr><th>Code</th><th>Description</th><th>CoPOS Qty Spoiled</th><th>ST manual thrown away</th><th>Diff</th><th>Status</th></tr></thead><tbody>${rows.map((r) => {
    const cls = r.status === "matched" ? "status-matched" : (r.status === "copos_higher" ? "status-conflict" : "status-new");
    return `<tr><td class="mono">${esc(r.code)}</td><td title="${esc(r.description || "")}">${esc((r.description || "").slice(0, 70))}</td><td>${esc(r.copos_units)}</td><td>${esc(r.spoilage_tracker_spoiled)}</td><td>${Number(r.difference) > 0 ? "+" : ""}${esc(r.difference)}</td><td><span class="status-pill ${cls}">${esc(r.status.replace("_", " "))}</span></td></tr>`;
  }).join("")}</tbody></table>` : "";
  const note = rec.available === false ? `<div class="warn-item">Spoilage Tracker database unavailable — manual throw-away reconciliation could not be checked.</div>` : "";
  return `<div class="panel-title" style="margin-top:12px"><h2 style="font-size:15px">Qty Spoiled reconciliation · ${esc(rec.period_start || "")} → ${esc(rec.period_end || "")}</h2></div>
    ${note}<div class="summary-grid">${cards}</div>${table}`;
}
function renderDailyEntriesTable(res) {
  const shown = (res.entries || []).slice(0, 300);
  if (!shown.length) return `<div class="wrap-more">No daily movement rows.</div>`;
  return `<table class="counts-table"><thead><tr><th>Code</th><th>Status</th><th>Local product</th><th>Current</th><th>Target</th><th>Sold</th><th>Spoiled</th><th>DB</th></tr></thead><tbody>${shown.map((e) => {
    const status = e.status === "not_found"
      ? (e.default_new ? `<span class="status-pill status-conflict">add to Default</span>` : `<span class="status-pill status-unchanged">not found</span>`)
      : e.status === "unchanged" ? `<span class="status-pill status-matched">unchanged</span>`
        : `<span class="status-pill status-conflict">update</span>`;
    return `<tr><td class="mono">${esc(e.code)}</td><td>${status}</td>
      <td title="${esc(e.title || e.description || "")}">${e.local ? `${esc(e.local.db)} · ${esc(e.local.upc)} — ${esc(e.title || "")}` : (e.default_new ? "— new Default item" : "—")}</td>
      <td>${e.local ? esc(e.current_qty) : "—"}</td><td>${e.local ? esc(e.target_qty) : "—"}</td>
      <td>${esc(e.sold_units)}</td><td>${esc(e.spoiled_units)}</td>
      <td>${e.local ? esc(e.local.db) : (e.default_new ? "Default (new)" : "—")}</td></tr>`;
  }).join("")}</tbody></table>${res.entries_total > shown.length ? `<div class="wrap-more">Showing first ${shown.length} of ${res.entries_total} rows.</div>` : ""}`;
}
function renderDailyClosePreview(res, source, scope) {
  const t = res.totals || {};
  const markerCount = (res.markers || []).filter((m) => Number(m.spoiled_units) > 0).length;
  const rec = res.spoilage_reconciliation || {};
  const rs = rec.summary || {};
  $("dailyCloseSummary").innerHTML = [
    ["Source", res.source === "copos-db" ? "CoPOS simulator DB" : "3.21 file"],
    ["Period", `${res.period_start} → ${res.period_end}`],
    ["Rows", t.rows], ["Matched", t.matched], ["Not found", t.not_found],
    ["New items → Default", t.default_new || 0],
    ["Rows to change", t.updates], ["Already applied", t.unchanged],
    ["Qty Sold", t.qty_sold], ["Qty Spoiled", t.qty_spoiled],
    ["Stock sales −", t.stock_sales_units], ["Stock spoilage −", t.stock_spoiled_units],
    ["Units before → after", `${t.stock_units_before} → ${t.stock_units_after}`],
    ["Negative rows", t.negative_rows || 0], ["Spoilage markers", markerCount],
    ["Spoil reconcile review", rs.needs_review || 0],
  ].map(([k, v]) => statusCard(k, v)).join("");
  const labels = scope.map((s) => state.catalog?.databases?.find((x) => x.slug === s)?.label || s).join(", ");
  const defaultTxt = (t.default_new || 0) ? ` · ${t.default_new} new UPC(s) → Default` : "";
  const recTxt = rs.needs_review ? ` · ${rs.needs_review} spoilage difference(s) need review` : "";
  $("dailyCloseMeta").textContent = `${t.rows} row(s) · ${res.period_start} → ${res.period_end} · databases: ${labels} · ${t.updates} update(s) · ${t.negative_rows || 0} negative row(s)${defaultTxt}${recTxt}`;
  $("dailyCloseTopWrap").innerHTML = renderMovementTopTable(res.top_products || [], "daily");
  $("dailyCloseReconcileWrap").innerHTML = renderReconciliationHtml(rec);
  $("dailyCloseTableWrap").innerHTML = renderDailyEntriesTable(res);
  $("applyDailyCloseBtn").disabled = !canWrite() || (!t.updates && !markerCount && !(t.default_new || 0));
}
async function previewDailyClose() {
  if (!canWrite()) { notice("Preview/apply daily close requires inventory write permission.", true); return; }
  if (state.busy) return;
  const scope = selectedScopeSlugs();
  if (!scope.length) { notice("Check at least one database in Export/Import scope before previewing daily close.", true); return; }
  const from = $("dailyCloseFrom")?.value || "";
  const to = $("dailyCloseTo")?.value || "";
  if (!from || !to) { notice("Choose From and Thru dates for daily close.", true); return; }
  state.busy = true;
  $("applyDailyCloseBtn").disabled = true;
  try {
    dcLog(`Pulling CoPOS simulator sales ${from} → ${to}…`);
    const source = await auth.api(`/api/copos/bridge/daily-close/source?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`);
    state.dailyCloseSource = source;
    dcLog(`Source rows: ${source.rows.length} · Qty Sold ${(source.totals || {}).qty_sold || 0} · period ${source.from_date} → ${source.to_date}`);
    const res = await auth.api("/api/copos/bridge/import/daily-movement/preview", {
      method: "POST",
      body: {
        period_start: source.from_date, period_end: source.to_date,
        metadata: source.metadata, totals: source.totals, source_file: source.source_file,
        rows: source.rows, db_slugs: scope, source: "copos-db",
        add_new_default: $("dailyCloseAddDefault") ? Boolean($("dailyCloseAddDefault").checked) : true,
      },
    });
    state.dailyClosePreview = res;
    state.dailyCloseDbSlugs = scope;
    renderDailyClosePreview(res, source, scope);
    const t = res.totals || {};
    const rec = (res.spoilage_reconciliation || {}).summary || {};
    notice("Daily close previewed — review stock, spoil reconciliation and rows before applying.");
    dcLog(`Preview: matched ${t.matched}, not found ${t.not_found}, updates ${t.updates}, unchanged ${t.unchanged}, default new ${t.default_new || 0}, spoil reconcile review ${rec.needs_review || 0}.`);
  } catch (err) {
    notice(err.message || "Could not preview daily close.", true);
    dcLog(`ERROR: ${err.message || err}`);
  } finally {
    state.busy = false;
  }
}
async function applyDailyClose() {
  const source = state.dailyCloseSource;
  const preview = state.dailyClosePreview;
  if (!source || !preview || !canWrite() || state.busy) return;
  const t = preview.totals || {};
  const rec = (preview.spoilage_reconciliation || {}).summary || {};
  if (!confirm(`Apply daily close ${preview.period_start} → ${preview.period_end}?\n\nSubtract ${t.stock_sales_units || 0} sold units and ${t.stock_spoiled_units || 0} spoiled units from ${t.updates || 0} inventory row(s), add ${t.default_new || 0} unmatched UPC(s) to Default, save spoilage markers and reconcile tracked lots.\n\nSpoil reconciliation review items: ${rec.needs_review || 0}.\n\nBackground activity/backups are saved; re-applying the same period only applies changed quantities.`)) return;
  state.busy = true;
  $("applyDailyCloseBtn").disabled = true;
  const markerSet = (preview.markers || []).map((m) => m.upc);
  const addNewDefault = $("dailyCloseAddDefault") ? Boolean($("dailyCloseAddDefault").checked) : true;
  let updated = 0, added = 0, markers = 0, reconciled = 0, negative = 0;
  try {
    const rows = source.rows || [];
    dcLog(`Applying daily close ${preview.period_start} → ${preview.period_end} in batches…`);
    for (let i = 0; i < rows.length; i += 100) {
      const chunk = rows.slice(i, i + 100);
      const final = i + 100 >= rows.length;
      const res = await auth.api("/api/copos/bridge/import/daily-movement", {
        method: "POST",
        body: {
          period_start: source.from_date, period_end: source.to_date,
          metadata: source.metadata, totals: source.totals, source_file: source.source_file,
          rows: chunk, db_slugs: state.dailyCloseDbSlugs || selectedScopeSlugs(),
          add_new_default: addNewDefault, source: "copos-db",
          final, ...(final ? { marker_set: markerSet } : {}),
        },
      });
      updated += res.updated || 0; added += res.default_added || 0;
      markers += res.spoilage_markers || 0; reconciled += res.spoilage_reconciled || 0;
      negative += res.negative || 0;
      dcLog(`  ${Math.min(i + 100, rows.length)}/${rows.length} — updated ${updated}, Default added ${added}, negative ${negative}, markers ${markers}`);
    }
    dcLog(`DONE — updated ${updated}, Default added ${added}, spoilage markers changed ${markers}, lots reconciled ${reconciled}, negative ${negative}.`);
    notice(`Daily close applied: ${updated} inventory row(s) updated, ${added} new Default item(s), ${markers} spoilage marker change(s), ${reconciled} lot set(s) reconciled, ${negative} negative row(s).`);
    state.dailyClosePreview = null;
    $("applyDailyCloseBtn").disabled = true;
    await loadCatalog(true);
    await loadDailyCloseHistory();
  } catch (err) {
    dcLog(`ERROR: ${err.message || err}`);
    notice(err.message || "Daily close apply failed.", true);
  } finally {
    state.busy = false;
  }
}
async function loadDailyCloseHistory() {
  if (!auth.requireAuth()) return;
  const res = await auth.api("/api/copos/bridge/daily-movement?limit=25");
  const reports = res.reports || [];
  const wrap = $("dailyCloseHistoryWrap");
  if (!wrap) return;
  if (!reports.length) {
    wrap.innerHTML = `<div class="wrap-more">No daily movement/close report staged yet.</div>`;
    return;
  }
  wrap.innerHTML = `<table class="counts-table"><thead><tr><th>Period</th><th>Source</th><th>Items</th><th>Qty Sold</th><th>Qty Spoiled</th><th>Imported</th></tr></thead><tbody>${reports.map((r) => {
    const meta = r.metadata || {};
    const totals = r.totals || {};
    const summary = meta.summary || {};
    const itemsN = summary.items ?? summary.rows ?? totals.rows ?? "";
    const sold = summary.qty_sold ?? totals.qty_sold ?? "";
    const spoiled = summary.qty_spoiled ?? totals.qty_spoiled ?? "";
    return `<tr><td>${esc(r.period_start)} → ${esc(r.period_end)}</td><td title="${esc(r.source_file || "")}">${esc(r.source_file || meta.source_file || meta.source || "—")}</td><td>${esc(itemsN)}</td><td>${esc(sold)}</td><td>${esc(spoiled)}</td><td>${esc((r.imported_at || "").replace("T", " ").slice(0, 19))}</td></tr>`;
  }).join("")}</tbody></table>`;
}
function renderSellByRisk(result) {
  const s = result.summary || {};
  const counts = s.risk_counts || {};
  $("sellBySummary").innerHTML = [
    ["Evaluated", s.items_evaluated ?? 0], ["Critical / expired", counts.critical || 0],
    ["High risk", counts.high || 0], ["Medium", counts.medium || 0],
    ["Expiring in window", s.expiring_items || 0], ["At-risk units", s.at_risk_units || 0],
    ["Value at risk", `$${Number(s.stock_value_at_risk || 0).toFixed(2)}`],
    ["Reorder items", s.reorder_items || 0], ["No-sales stock", s.no_sales_stock_items || 0],
    ["Window days", s.window_days || 14],
  ].map(([k, v]) => statusCard(k, v)).join("");
  $("sellByMeta").textContent = `As of ${s.today || ""} · CoPOS items ${result.sources?.copos_items ?? s.copos_items ?? 0} · spoilage lots ${result.sources?.spoilage_lots ?? s.spoilage_lots ?? 0} · recent daily-sales products ${result.sources?.recent_daily_products ?? 0}`;
  const rows = result.rows || [];
  $("sellByTableWrap").innerHTML = rows.length ? `<table class="counts-table sellby-table"><thead><tr><th>Risk</th><th>Action</th><th>Code</th><th>Description</th><th>Aisle</th><th>On hand</th><th>Shelf/Back</th><th>Lots remaining</th><th>Earliest expiry</th><th>Days left</th><th>Sales/day</th><th>Days supply</th><th>At-risk units</th><th>Value</th></tr></thead><tbody>${rows.map((r) => {
    const risk = String(r.risk || "low");
    const exp = r.expired ? "EXPIRED" : (r.days_left === null || r.days_left === undefined ? "—" : `${r.days_left}d`);
    const supply = r.days_of_supply === null || r.days_of_supply === undefined ? "—" : Number(r.days_of_supply).toFixed(1);
    return `<tr><td><span class="status-pill risk-${esc(risk)}">${esc(risk)}</span></td><td title="${esc(r.action)}">${esc(r.action)}</td><td class="mono">${esc(r.upc)}</td><td title="${esc(r.description || "")}">${esc((r.description || "").slice(0, 60))}</td><td>${esc(r.db || "—")}</td><td>${esc(r.on_hand)}</td><td>${esc(r.shelf_stock)}/${esc(r.back_stock)}</td><td>${esc(r.spoilage_remaining)}${r.spoilage_only ? " (lot only)" : ""}</td><td>${esc(r.earliest_expiry || "—")}</td><td>${esc(exp)}</td><td>${esc(Number(r.daily_rate || 0).toFixed(2))}/d (${esc(r.sales_basis)})</td><td>${esc(supply)}</td><td>${esc(r.risk_units)}</td><td>$${Number(r.stock_value || 0).toFixed(2)}</td></tr>`;
  }).join("")}</tbody></table>${result.summary?.rows > rows.length ? `<div class="wrap-more">Showing ${rows.length} of ${result.summary.rows} risk rows.</div>` : ""}` : `<div class="wrap-more">No sell-by risks found for this window.</div>`;
}
async function refreshSellByRisk() {
  if (!auth.requireAuth() || state.busy) return;
  const days = Math.max(1, Math.min(90, Number.parseInt($("sellByDays")?.value || "14", 10) || 14));
  const limit = Math.max(1, Math.min(500, Number.parseInt($("sellByLimit")?.value || "200", 10) || 200));
  state.busy = true;
  try {
    const res = await auth.api(`/api/copos/bridge/sell-by-risk?days=${days}&limit=${limit}`);
    state.sellByRisk = res;
    renderSellByRisk(res);
    notice(`Sell-by risk refreshed: ${res.summary?.rows || 0} risk row(s) for a ${days}-day expiry window.`);
  } catch (err) {
    notice(err.message || "Could not refresh sell-by risk.", true);
  } finally {
    state.busy = false;
  }
}

function currentMonthIso() {
  const d = new Date();
  return `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, "0")}`;
}
function saveTextFile(filename, text, mime = "text/plain") {
  const blob = new Blob([text], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = filename || "download.txt";
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 500);
}
function crLog(line) {
  const el = $("countsReconcileLog");
  if (!el) return;
  el.textContent += (el.textContent ? "\n" : "") + line;
}
function psLog(line) {
  const el = $("priceSyncLog");
  if (!el) return;
  el.textContent += (el.textContent ? "\n" : "") + line;
}
function updateCountReconcileApplyState() {
  const rec = state.countReconcile;
  const btn = $("applyCountReconcileBtn");
  const meta = $("countsReconcileMeta");
  if (!rec) { if (btn) btn.disabled = true; return; }
  const variance = (rec.entries || []).filter((e) => e.status === "variance" && Number(e.variance || 0) !== 0);
  const missing = variance.filter((e) => !state.countReasons[e.code]).length;
  if (btn) btn.disabled = !canWrite() || !variance.length || missing > 0;
  if (meta) {
    let text = state.countReconcileMetaBase || "";
    if (missing > 0) text += ` · ${missing} variance reason(s) required`;
    else if (variance.length && canWrite()) text += " · ready to apply";
    else if (variance.length) text += " · read-only account";
    meta.textContent = text;
  }
}
function renderCountReconcile(result, sourceLabel = "") {
  state.countReconcile = result;
  const s = result.summary || {};
  const base = [
    ["Month", result.count_month || state.countMonth || "—"],
    ["Source", sourceLabel || "—"],
    ["Matched", s.matched ?? 0], ["Not found", s.not_found ?? 0],
    ["Variance rows", s.variance_rows ?? 0], ["Short", s.variance_short ?? 0],
    ["Over", s.variance_over ?? 0], ["Local qty", s.local_qty ?? 0],
    ["Counted qty", s.counted_qty ?? 0], ["Net variance", s.net_variance ?? 0],
    ["Spoilage parity mismatch", s.spoilage_mismatches ?? 0],
    ["Missing reasons", s.missing_reason ?? 0],
  ];
  $("countsReconcileSummary").innerHTML = base.map(([k, v]) => statusCard(k, v)).join("");
  const scope = selectedScopeSlugs();
  const labels = scope.map((x) => state.catalog?.databases?.find((d) => d.slug === x)?.label || x).join(", ");
  state.countReconcileMetaBase = `${result.count_month || state.countMonth || ""} · ${s.matched || 0} matched, ${s.variance_rows || 0} variance, ${s.spoilage_mismatches || 0} spoilage mismatch · scope: ${labels || "all checked"}`;
  const entries = (result.entries || []).slice().sort((a, b) => {
    const rank = (e) => e.status === "variance" ? 0 : (e.status === "unknown" ? 1 : (e.spoilage_mismatch ? 2 : 3));
    const ra = rank(a), rb = rank(b);
    if (ra !== rb) return ra - rb;
    return String(a.code || "").localeCompare(String(b.code || ""));
  });
  const shown = entries.slice(0, 300);
  const reasonOpts = (result.reasons || []);
  const reasonCell = (e) => {
    if (e.status !== "variance") {
      if (e.status === "unknown") return `<span class="status-pill status-unchanged">not found</span>`;
      return `<span class="status-pill status-matched">${e.spoilage_mismatch ? "spoilage mismatch" : "matched"}</span>`;
    }
    const selected = state.countReasons[e.code] || e.reason || "";
    return `<select class="input count-reason-select" data-count-reason="${esc(e.code)}">
      <option value="">Select reason…</option>
      ${reasonOpts.map((r) => `<option value="${esc(r.code)}" ${selected === r.code ? "selected" : ""}>${esc(r.label)}</option>`).join("")}
    </select>`;
  };
  $("countsReconcileTableWrap").innerHTML = shown.length ? `<table class="counts-table count-reconcile-table"><thead><tr>
    <th>Code</th><th>Description</th><th>DB</th><th>Local qty</th><th>Shelf/Back</th>
    <th>ST lot shelf/back</th><th>Counted</th><th>Variance</th><th>Spoilage Δ</th><th>Reason</th><th>Status</th>
  </tr></thead><tbody>${shown.map((e) => {
    const variance = e.status === "variance" ? `${Number(e.variance) > 0 ? "+" : ""}${esc(e.variance)}` : "—";
    const st = e.spoilage_tracked ? `${esc(e.spoilage_shelf)}/${esc(e.spoilage_back)}` : "—";
    const stDelta = e.spoilage_tracked && e.spoilage_delta !== null && e.spoilage_delta !== undefined
      ? `${Number(e.spoilage_delta) > 0 ? "+" : ""}${esc(e.spoilage_delta)}` : "—";
    return `<tr class="${e.status === "variance" ? "count-variance-row" : ""}">
      <td class="mono">${esc(e.code)}</td>
      <td title="${esc(e.description || e.title || "")}">${esc((e.description || e.title || "").slice(0, 60))}</td>
      <td>${esc(e.local?.db || e.source_db || e.db_slug || "—")}</td>
      <td>${e.matched ? esc(e.current_qty) : "—"}</td>
      <td>${e.matched ? `${esc(e.current_shelf ?? "—")}/${esc(e.current_back ?? "—")}` : "—"}</td>
      <td>${st}</td>
      <td>${esc(e.counted_qty)}</td>
      <td>${variance}</td>
      <td>${stDelta}</td>
      <td>${reasonCell(e)}</td>
      <td>${e.status === "unknown" ? `<span class="status-pill status-unchanged">not found</span>` : (e.status === "variance" ? `<span class="status-pill status-conflict">${e.variance_direction || "variance"}</span>` : `<span class="status-pill status-matched">${e.spoilage_mismatch ? "spoilage mismatch" : "matched"}</span>`)}</td>
    </tr>`;
  }).join("")}</tbody></table>${result.entries?.length > shown.length ? `<div class="wrap-more">Showing first ${shown.length} of ${result.entries.length} rows.</div>` : ""}`
    : `<div class="wrap-more">No count rows loaded — load CoPOS counts or choose an INYYYYMM.TXT file.</div>`;
  for (const sel of document.querySelectorAll("select[data-count-reason]")) {
    sel.addEventListener("change", () => {
      const code = sel.getAttribute("data-count-reason") || "";
      if (sel.value) state.countReasons[code] = sel.value;
      else delete state.countReasons[code];
      updateCountReconcileApplyState();
    });
  }
  updateCountReconcileApplyState();
  $("previewCountReconcileBtn").disabled = !(state.countRows && state.countRows.length);
}
async function previewCountReconcile() {
  if (!auth.requireAuth()) return;
  const rows = state.countRows || [];
  const scope = selectedScopeSlugs();
  if (!rows.length) { notice("Load CoPOS counts or choose an INYYYYMM.TXT count file first.", true); return; }
  if (!scope.length) { notice("Check at least one database in Export/Import scope first.", true); return; }
  const month = $("countMonth")?.value?.trim() || state.countMonth || "";
  state.countMonth = month;
  try {
    const res = await auth.api("/api/copos/bridge/counts/reconcile", {
      method: "POST",
      body: { rows, month, db_slugs: scope, reasons: state.countReasons },
    });
    renderCountReconcile(res, state.countCountSource || "counts");
    const s = res.summary || {};
    notice(`Count reconciliation: ${s.matched || 0} matched, ${s.variance_rows || 0} variance row(s), ${s.spoilage_mismatches || 0} Spoilage parity mismatch.`);
    crLog(`Reconcile ${res.count_month || month}: matched ${s.matched || 0}, not found ${s.not_found || 0}, variance ${s.variance_rows || 0} (short ${s.variance_short || 0}, over ${s.variance_over || 0}), ST mismatch ${s.spoilage_mismatches || 0}, missing reasons ${s.missing_reason || 0}.`);
  } catch (err) {
    notice(err.message || "Could not reconcile counts.", true);
    crLog(`ERROR: ${err.message || err}`);
  }
}
async function loadCountSource() {
  if (!auth.requireAuth()) return;
  const month = $("countMonth")?.value?.trim() || "";
  try {
    const res = await auth.api(`/api/copos/bridge/counts/source${month ? `?month=${encodeURIComponent(month)}` : ""}`);
    if (!res.rows?.length) {
      notice(`No CoPOS simulator counts found${res.month ? ` for ${res.month}` : ""}. Enter counts in the simulator or choose an INYYYYMM.TXT file.`, true);
      return;
    }
    state.countRows = res.rows;
    state.countMonth = res.month || month;
    state.countCountSource = `CoPOS simulator DB (${res.month})`;
    if ($("countMonth")) $("countMonth").value = state.countMonth;
    crLog(`Loaded CoPOS simulator counts ${res.month}: ${res.rows.length} row(s).`);
    await previewCountReconcile();
  } catch (err) {
    notice(err.message || "Could not load CoPOS counts.", true);
    crLog(`ERROR: ${err.message || err}`);
  }
}
async function handleCountFile(file) {
  if (!file) return;
  const text = await file.text();
  const rows = parseCountsText(text);
  const match = /^IN(\d{6})\./i.exec(file.name || "");
  const fallbackMonth = $("countMonth")?.value?.trim() || currentMonthIso();
  state.countRows = rows;
  state.countMonth = match ? match[1] : fallbackMonth;
  state.countCountSource = `file ${file.name}`;
  if ($("countMonth")) $("countMonth").value = state.countMonth;
  crLog(`Parsed ${file.name}: ${rows.length} count row(s), month ${state.countMonth}.`);
  if (!rows.length) { notice("No count rows found in file.", true); return; }
  await previewCountReconcile();
}
async function applyCountReconcile() {
  const rec = state.countReconcile;
  if (!rec || !canWrite() || state.busy) return;
  const variance = (rec.entries || []).filter((e) => e.status === "variance" && Number(e.variance || 0) !== 0);
  const missing = variance.filter((e) => !state.countReasons[e.code]);
  if (missing.length) {
    notice(`${missing.length} variance row(s) still need a reason before applying.`, true);
    return;
  }
  if (!variance.length) { notice("No variance rows to apply — counted quantities already match inventory."); return; }
  if (!confirm(`Apply reconciled counts ${rec.count_month || state.countMonth}?\n\n${variance.length} variance row(s) will update inventory quantities/shelf/back splits and align tracked Spoilage lots (date-preserving); reasons and activity are logged. Rows with matching counts are unchanged.`)) return;
  state.busy = true;
  $("applyCountReconcileBtn").disabled = true;
  const scope = selectedScopeSlugs();
  const rows = state.countRows || [];
  let updated = 0, notFound = 0, skipped = 0, spoilage = 0;
  try {
    crLog(`Applying reconciled counts ${rec.count_month || state.countMonth} in batches…`);
    for (let i = 0; i < rows.length; i += 200) {
      const chunk = rows.slice(i, i + 200);
      const res = await auth.api("/api/copos/bridge/import/counts", {
        method: "POST",
        body: {
          month: state.countMonth || rec.count_month || "",
          rows: chunk, db_slugs: scope,
          reasons: state.countReasons, enforce_reasons: true,
        },
      });
      updated += res.updated || 0; notFound += res.not_found || 0;
      skipped += res.skipped || 0; spoilage += res.spoilage_reconciled || 0;
      crLog(`  ${Math.min(i + 200, rows.length)}/${rows.length} — updated ${updated}, unchanged ${skipped}, not found ${notFound}, spoilage lots ${spoilage}`);
    }
    crLog(`DONE — counts applied: updated ${updated}, not found ${notFound}, unchanged ${skipped}, spoilage lots reconciled ${spoilage}.`);
    notice(`Counts applied: ${updated} inventory row(s) updated, ${spoilage} spoilage lot set(s) reconciled.`);
    await loadCatalog(true);
    await previewCountReconcile();
  } catch (err) {
    crLog(`ERROR: ${err.message || err}`);
    notice(err.message || "Count apply failed.", true);
  } finally {
    state.busy = false;
    updateCountReconcileApplyState();
  }
}
async function exportCounts() {
  if (!auth.requireAuth()) return;
  const scope = selectedScopeSlugs();
  if (!scope.length) { notice("Check at least one database in Export/Import scope before exporting counts.", true); return; }
  const month = $("countMonth")?.value?.trim() || currentMonthIso();
  try {
    const qs = new URLSearchParams({ month });
    for (const slug of scope) qs.append("db_slugs", slug);
    const res = await auth.api(`/api/copos/bridge/counts/export?${qs.toString()}`);
    saveTextFile(res.filename, res.text, "text/plain");
    crLog(`Exported ${res.filename}: ${res.summary?.rows || 0} row(s), ${res.summary?.units || 0} unit(s), ${res.summary?.duplicates_merged || 0} duplicates merged.`);
    notice(`Exported ${res.filename}: ${res.summary?.rows || 0} item(s).`);
  } catch (err) {
    notice(err.message || "Could not export counts.", true);
    crLog(`ERROR: ${err.message || err}`);
  }
}
function renderPriceSync(result) {
  state.priceSyncResult = result;
  const s = result.summary || {};
  $("priceSyncSummary").innerHTML = [
    ["Matched", s.matched ?? 0], ["Clean", s.clean ?? 0],
    ["Price mismatches", s.mismatch_rows ?? 0], ["SRP issues", s.srp_mismatch ?? 0],
    ["Cost issues", s.cost_mismatch ?? 0], ["Missing prices", s.missing_price_rows ?? 0],
    ["Sale expired", s.sale_expired_rows ?? 0], ["Sale active", s.sale_active_rows ?? 0],
    ["Local only", s.local_only ?? 0], ["CoPOS only", s.copos_only ?? 0],
  ].map(([k, v]) => statusCard(k, v)).join("");
  $("priceSyncMeta").textContent = `As of ${s.today || ""} · ${s.matched || 0}/${s.local_items || 0} matched · ${s.copos_items || 0} CoPOS items · tolerance ${s.tolerance ?? 0.005}`;
  const rows = result.rows || [];
  $("priceSyncTableWrap").innerHTML = rows.length ? `<table class="counts-table price-sync-table"><thead><tr>
    <th>Code/UPC</th><th>Description</th><th>DB</th><th>Local SRP</th><th>CoPOS SRP</th><th>Δ SRP</th>
    <th>Local Cost</th><th>CoPOS Cost</th><th>Δ Cost</th><th>Issues</th><th>Sale window</th><th>Action</th>
  </tr></thead><tbody>${rows.map((r) => {
    const money = (v) => v === null || v === undefined ? "—" : `$${Number(v).toFixed(2)}`;
    const delta = (v) => v === null || v === undefined ? "—" : `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(2)}`;
    const saleTxt = r.sale && r.sale.sale_price ? `${money(r.sale.sale_price)} ${r.sale.sale_starts || "…"}→${r.sale.sale_ends || "…"}${r.sale.sale_expired ? " (expired)" : r.sale.sale_active ? " (active)" : ""}` : "—";
    const cls = r.drift ? "status-conflict" : (r.sale_issue === "sale_expired" ? "status-new" : "status-unchanged");
    return `<tr><td class="mono">${esc(r.upc)}</td>
      <td title="${esc(r.description || "")}">${esc((r.description || "").slice(0, 55))}</td>
      <td>${esc(r.local_db || "—")}</td><td>${money(r.srp_local)}</td><td>${money(r.srp_copos)}</td>
      <td>${delta(r.srp_delta)}</td><td>${money(r.cost_local)}</td><td>${money(r.cost_copos)}</td>
      <td>${delta(r.cost_delta)}</td>
      <td><span class="status-pill ${cls}">${esc((r.issues || []).join(", ") || r.sale_issue || "clean")}</span></td>
      <td>${esc(saleTxt)}</td><td title="${esc(r.action || "")}">${esc(r.action || "")}</td></tr>`;
  }).join("")}</tbody></table>${s.rows > rows.length ? `<div class="wrap-more">Showing ${rows.length} of ${s.rows} issue rows.</div>` : ""}` : `<div class="wrap-more">No price drift or sale-window issues found.</div>`;
  const canPull = rows.some((r) => r.can_pull_copos && r.drift);
  const canPush = rows.some((r) => r.can_push_local && r.drift);
  if ($("priceBatchBtn")) $("priceBatchBtn").disabled = !canPull;
  if ($("priceExportBtn")) $("priceExportBtn").disabled = !canPush;
}
async function refreshPriceSync() {
  if (!auth.requireAuth()) return;
  try {
    const res = await auth.api("/api/copos/bridge/price-sync?limit=400");
    renderPriceSync(res);
    const s = res.summary || {};
    notice(`Price sync: ${s.mismatch_rows || 0} mismatch row(s), ${s.sale_expired_rows || 0} expired sale window(s).`);
    psLog(`Audit as of ${s.today || ""}: matched ${s.matched || 0}/${s.local_items || 0}, clean ${s.clean || 0}, mismatches ${s.mismatch_rows || 0} (SRP ${s.srp_mismatch || 0}, cost ${s.cost_mismatch || 0}, missing ${s.missing_price_rows || 0}), sale expired ${s.sale_expired_rows || 0}, local-only ${s.local_only || 0}, CoPOS-only ${s.copos_only || 0}.`);
  } catch (err) {
    notice(err.message || "Could not load price sync.", true);
    psLog(`ERROR: ${err.message || err}`);
  }
}
async function createPriceBatchFromSync() {
  const result = state.priceSyncResult;
  if (!result) return;
  const rows = (result.rows || []).filter((r) => r.can_pull_copos && r.drift && (r.srp_copos !== null || r.cost_copos !== null));
  if (!rows.length) { notice("No CoPOS → inventory price differences to create a batch draft.", true); return; }
  const lines = rows.map((r) => ({
    db_slug: r.db_slug, upc: r.upc, title: r.description,
    note: `CoPOS ${r.srp_copos ?? "—"}/${r.cost_copos ?? "—"} vs inventory ${r.srp_local ?? "—"}/${r.cost_local ?? "—"} (${(r.issues || []).join(",")})`,
    new_srp: r.srp_copos, new_cost: r.cost_copos,
  }));
  try {
    const res = await auth.api("/api/price-batches", {
      method: "POST",
      body: {
        title: `CoPOS price sync ${result.summary?.today || ""}`,
        note: `Draft created from CoPOS Bridge Price Sync (${rows.length} CoPOS → inventory difference row(s)).`,
        effective_date: "",
        lines,
      },
    });
    const id = res.batch?.id;
    psLog(`Created draft price batch #${id} with ${rows.length} line(s) — approve/apply in Barcode Inventory Price batches.`);
    notice(`Draft price batch #${id} created with ${rows.length} line(s). Approve and apply it in Barcode Inventory → Price batches.`);
  } catch (err) {
    psLog(`ERROR creating price batch: ${err.message || err}`);
    notice(err.message || "Could not create price-batch draft.", true);
  }
}
async function downloadPricePushFile() {
  try {
    const res = await auth.api("/api/copos/bridge/price-sync/export?direction=local_to_copos");
    saveTextFile(res.filename, res.text, "text/plain");
    psLog(`Exported ${res.filename}: ${res.summary?.rows || 0} inventory → CoPOS pricing row(s).`);
    notice(`Downloaded ${res.filename}: ${res.summary?.rows || 0} row(s) — apply with Import ← CoPOS or Amend CoPOS DB.`);
  } catch (err) {
    psLog(`ERROR exporting price file: ${err.message || err}`);
    notice(err.message || "Could not export pricing file.", true);
  }
}

function replenishLog(line) {
  const el = $("replenishLog");
  if (!el) return;
  el.textContent += (el.textContent ? "\n" : "") + line;
}
function populateReplenishFacets() {
  const cat = state.catalog;
  const catSel = $("replenishCategory");
  if (catSel && cat) {
    const cur = catSel.value || "";
    const cats = (cat.categories || []).slice().sort((a, b) => a.localeCompare(b));
    catSel.innerHTML = `<option value="">all categories</option>` + cats.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
    if (cur && ![...catSel.options].some((o) => o.value === cur)) catSel.insertAdjacentHTML("beforeend", `<option value="${esc(cur)}">${esc(cur)}</option>`);
    catSel.value = cur;
  }
  const vendSel = $("replenishVendor");
  if (vendSel && cat) {
    const cur = vendSel.value || "";
    const vendors = [...new Set((cat.products || []).map((p) => (p.vendor || "").trim()).filter(Boolean))].slice(0, 800).sort((a, b) => a.localeCompare(b));
    vendSel.innerHTML = `<option value="">all vendors</option>` + vendors.map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join("");
    if (cur && ![...vendSel.options].some((o) => o.value === cur)) vendSel.insertAdjacentHTML("beforeend", `<option value="${esc(cur)}">${esc(cur)}</option>`);
    vendSel.value = cur;
  }
  const aisleSel = $("replenishAisles");
  if (aisleSel && cat) {
    const selected = new Set([...aisleSel.selectedOptions].map((o) => o.value).filter(Boolean));
    aisleSel.innerHTML = `<option value="">all aisles</option>` + (cat.databases || []).map((d) => `<option value="${esc(d.slug)}">${esc(d.label || d.slug)} (${d.count || 0})${d.slug === "default" ? " [staging]" : ""}</option>`).join("");
    for (const opt of aisleSel.options) opt.selected = Boolean(opt.value && selected.has(opt.value));
  }
}
function replenishParamsFromForm() {
  const selected = $("replenishAisles") ? [...$("replenishAisles").selectedOptions].map((o) => o.value).filter(Boolean) : [];
  return {
    lead_days: Number($("replenishLeadDays").value || 3),
    safety_days: Number($("replenishSafetyDays").value || 0),
    par_days: Number($("replenishParDays").value || 10),
    fallback_par_units: Number($("replenishFallbackPar").value || 6),
    fallback_reorder_floor: Number($("replenishFallbackFloor").value || 0),
    category: $("replenishCategory").value || "",
    vendor: $("replenishVendor").value || "",
    db_slugs: selected,
  };
}
function renderReplenishment() {
  const res = state.replenishResult;
  if (!res) return;
  const s = res.summary || {};
  const st = s.by_status || {};
  $("replenishSummary").innerHTML = [
    ["Order lines", s.order_lines ?? 0], ["Order units", s.order_units ?? 0],
    ["Est order cost", scenarioMoney(s.estimated_order_cost)], ["Vendors to order", s.vendors_with_orders ?? 0],
    ["Urgent", s.by_priority?.urgent || 0], ["High", s.by_priority?.high || 0],
    ["Order now", st.order_now || 0], ["Count first", st.count_first || 0],
    ["Watch", st.watch || 0], ["No order/overstock", (st.no_order || 0) + (st.overstock || 0)],
    ["Inventory-only fallback", s.by_velocity_source?.inventory_only_fallback || 0], ["Items in scope", s.items_in_scope ?? 0],
  ].map(([k, v]) => statusCard(k, v)).join("");
  const sources = res.sources || {};
  $("replenishMeta").textContent = `Model ${res.model_version || "par-v1"} · ${res.params_text || ""} · ` +
    `CoPOS items ${sources.copos_items ?? 0} · spoilage lots ${sources.spoilage_lots ?? 0} · recent movement products ${sources.recent_daily_products ?? 0} · today ${res.today || ""}`;
  $("replenishAssumptions").textContent = res.assumptions || "";
  const vendors = (res.vendors || []).filter((v) => v.order_lines > 0);
  $("replenishVendorsWrap").innerHTML = vendors.length ? `<table class="counts-table replenish-vendors-table"><thead><tr>
    <th>Vendor</th><th>Order lines</th><th>Order units</th><th>Est cost</th><th>Items in scope</th></tr></thead><tbody>${vendors.map((v) => `<tr>
      <td><strong>${esc(v.name)}</strong></td><td class="mono">${esc(v.order_lines)}</td>
      <td class="mono">${esc(v.suggested_order)}</td><td class="mono">${scenarioMoney(v.estimated_cost)}</td>
      <td class="mono">${esc(v.items)}</td></tr>`).join("")}</tbody></table>`
    : `<div class="wrap-more">No vendor orders suggested for the current filters.</div>`;
  const statusFilter = $("replenishStatus")?.value || "";
  const hideNo = Boolean($("replenishHideNoOrder")?.checked);
  let rows = (res.rows || []).slice();
  if (statusFilter) rows = rows.filter((r) => r.status === statusFilter);
  if (hideNo) rows = rows.filter((r) => !["no_order", "overstock"].includes(r.status));
  const prioCls = (p) => p === "urgent" || p === "high" ? "risk-high" : (p === "medium" ? "risk-medium" : "risk-low");
  const statusCls = (stx) => stx === "order_now" ? "risk-high" : (stx === "count_first" ? "risk-critical" : (stx === "watch" ? "risk-medium" : "risk-low"));
  $("replenishRowsMeta").textContent = `showing ${rows.length} of ${res.rows_total ?? (res.rows || []).length} item(s) in scope`;
  $("replenishRowsWrap").innerHTML = rows.length ? `<table class="counts-table replenish-rows-table"><thead><tr>
    <th>Status</th><th>Item / vendor</th><th>Aisle / category</th><th>On hand / usable</th>
    <th>Spoilage risk / expiry</th><th>Daily rate · source</th><th>ROP</th><th>Par target</th>
    <th>Projected at delivery</th><th>Suggested order</th><th>Est cost</th><th>Action / reasons</th></tr></thead><tbody>${rows.map((r) => `<tr>
      <td><span class="status-pill ${statusCls(r.status)}">${esc(r.status)}</span>
          <div><span class="status-pill ${prioCls(r.priority)}">${esc(r.priority)}</span></div></td>
      <td><strong>${esc(r.description)}</strong><div class="hint mono">${esc(r.upc)}${r.copos_code ? ` ↔ ${esc(r.copos_code)}` : ""}</div>
          <div class="hint">${esc(r.vendor || "(no vendor)")}${r.brand ? ` · ${esc(r.brand)}` : ""}</div></td>
      <td>${esc(r.db_slug || "—")}<div class="hint">${esc(r.category || "")}</div></td>
      <td class="mono">${esc(r.on_hand)} / ${esc(r.usable_stock)}${r.shelf_stock !== null && r.shelf_stock !== undefined ? `<div class="hint">shelf ${esc(r.shelf_stock)} back ${esc(r.back_stock)}</div>` : ""}</td>
      <td class="mono">${esc(r.spoilage_risk)} u${r.expiring_units ? `<div class="hint">expiring ${esc(r.expiring_units)}</div>` : ""}${r.earliest_expiry ? `<div class="hint">${esc(r.earliest_expiry)}${r.days_left !== null && r.days_left !== undefined ? ` (${esc(r.days_left)}d)` : ""}</div>` : ""}</td>
      <td class="mono">${esc(r.daily_rate)}/d<div class="hint">${esc(r.velocity_source)} · ${esc(r.confidence)}${r.days_of_supply !== null ? ` · ${esc(r.days_of_supply)}d supply` : ""}</div></td>
      <td class="mono">${esc(r.reorder_point)}</td>
      <td class="mono"><strong>${esc(r.par_suggestion)}</strong></td>
      <td class="mono">${esc(r.projected_stock_at_delivery)}</td>
      <td class="mono"><strong>${r.suggested_order > 0 ? `+${esc(r.suggested_order)}` : "0"}</strong>${r.suggested_order > 0 ? ` <span class="hint">${esc(r.estimated_order_cost ? scenarioMoney(r.estimated_order_cost) : "")}</span>` : ""}</td>
      <td class="mono">${scenarioMoney(r.estimated_order_cost)}</td>
      <td>${esc(r.action)}<div class="hint">${esc((r.reasons || []).join(", "))}</div>
          ${r.match_method && r.match_method !== "code" ? `<div class="hint">alias/match: ${esc(r.match_method)}</div>` : ""}</td>
    </tr>`).join("")}</tbody></table>` : `<div class="wrap-more">No items match the current replenishment filters.</div>`;
}
async function refreshReplenishment(showNotice = false) {
  if (state.replenishLoading) return;
  if (!auth.requireAuth()) return;
  state.replenishLoading = true;
  try {
    populateReplenishFacets();
    const p = replenishParamsFromForm();
    const q = new URLSearchParams();
    q.set("lead_days", String(p.lead_days));
    q.set("safety_days", String(p.safety_days));
    q.set("par_days", String(p.par_days));
    q.set("fallback_par_units", String(p.fallback_par_units));
    q.set("fallback_reorder_floor", String(p.fallback_reorder_floor));
    if (p.category) q.set("category", p.category);
    if (p.vendor) q.set("vendor", p.vendor);
    if (p.db_slugs.length) q.set("db_slugs", p.db_slugs.join(","));
    q.set("limit", "500");
    const res = await auth.api(`/api/replenishment?${q.toString()}`);
    state.replenishResult = res;
    if ($("replenishExportCsvBtn")) $("replenishExportCsvBtn").disabled = false;
    if ($("replenishExportJsonBtn")) $("replenishExportJsonBtn").disabled = false;
    renderReplenishment();
    const s = res.summary || {};
    replenishLog(`Suggestions ${res.generated_at || ""} · ${res.params_text || ""}: items ${s.items_in_scope || 0}, order lines ${s.order_lines || 0}, units ${s.order_units || 0}, est cost ${scenarioMoney(s.estimated_order_cost)}, vendors ${s.vendors_with_orders || 0}, inventory-only fallback ${s.by_velocity_source?.inventory_only_fallback || 0}.`);
    if (showNotice) notice(`Replenishment suggestions ready: ${s.order_lines || 0} order line(s), ${s.order_units || 0} unit(s). Read-only — no live data changed.`);
  } catch (err) {
    replenishLog(`ERROR replenishment: ${err.message || err}`);
    notice(err.message || "Could not load replenishment suggestions.", true);
  } finally {
    state.replenishLoading = false;
  }
}
async function initReplenishment() {
  populateReplenishFacets();
  if (!state.replenishResult) await refreshReplenishment(false);
  else renderReplenishment();
}
function exportReplenishmentJson() {
  if (!state.replenishResult) return;
  downloadFile(`replenishment-suggestions-${state.replenishResult.today || "today"}.json`,
    new Blob([JSON.stringify(state.replenishResult, null, 2)], { type: "application/json" }));
  replenishLog("Exported replenishment suggestions JSON.");
  notice("Replenishment suggestions JSON downloaded.");
}
function exportReplenishmentCsv() {
  if (!state.replenishResult) return;
  const cols = ["upc", "description", "brand", "vendor", "category", "db_slug", "copos_code", "match_method",
    "on_hand", "shelf_stock", "back_stock", "usable_stock", "spoilage_risk", "expiring_units",
    "earliest_expiry", "days_left", "daily_rate", "velocity_basis", "velocity_source", "confidence",
    "days_of_supply", "usable_days_supply", "reorder_point", "par_suggestion", "par_days_effective",
    "projected_stock_at_delivery", "suggested_order", "estimated_order_cost", "srp", "cost",
    "status", "priority", "action", "reasons"];
  const escCsv = (v) => {
    let s = Array.isArray(v) ? v.join(";") : (v === null || v === undefined ? "" : String(v));
    if (/^[=+\-@\t\r]/.test(s) && !/^-?\d+(\.\d+)?$/.test(s)) s = "'" + s;
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const lines = [cols.join(",")].concat((state.replenishResult.rows || []).map((r) => cols.map((c) => escCsv(r[c])).join(",")));
  downloadFile(`replenishment-suggestions-${state.replenishResult.today || "today"}.csv`,
    new Blob([lines.join("\r\n") + "\r\n"], { type: "text/csv;charset=utf-8" }));
  replenishLog(`Exported ${(state.replenishResult.rows || []).length} replenishment row(s) CSV.`);
  notice("Replenishment suggestions CSV downloaded.");
}

// ---------------------------------------------------------------------------
// Read-only Analytics dashboard (analytics-v1)
// ---------------------------------------------------------------------------
function analyticsLog(line) {
  const el = $("analyticsLog");
  if (!el) return;
  el.textContent += (el.textContent ? "\n" : "") + line;
}
function populateAnalyticsFacets() {
  if (!$("analyticsPanel")) return;
  const cat = state.catalog;
  const catSel = $("analyticsCategory");
  if (catSel && cat) {
    const cur = catSel.value || "";
    const cats = (cat.categories || []).slice().sort((a, b) => a.localeCompare(b));
    catSel.innerHTML = `<option value="">all categories</option>` + cats.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
    if (cur && ![...catSel.options].some((o) => o.value === cur)) catSel.insertAdjacentHTML("beforeend", `<option value="${esc(cur)}">${esc(cur)}</option>`);
    catSel.value = cur;
  }
  const vendSel = $("analyticsVendor");
  if (vendSel && cat) {
    const cur = vendSel.value || "";
    const vendors = [...new Set((cat.products || []).map((p) => (p.vendor || "").trim()).filter(Boolean))]
      .slice(0, 800).sort((a, b) => a.localeCompare(b));
    vendSel.innerHTML = `<option value="">all vendors</option>` + vendors.map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join("");
    if (cur && ![...vendSel.options].some((o) => o.value === cur)) vendSel.insertAdjacentHTML("beforeend", `<option value="${esc(cur)}">${esc(cur)}</option>`);
    vendSel.value = cur;
  }
  const aisleSel = $("analyticsAisles");
  if (aisleSel && cat) {
    const selected = new Set([...aisleSel.selectedOptions].map((o) => o.value).filter(Boolean));
    aisleSel.innerHTML = `<option value="">all aisles</option>` + (cat.databases || []).map((d) =>
      `<option value="${esc(d.slug)}">${esc(d.label || d.slug)} (${d.count || 0})${d.slug === "default" ? " [staging]" : ""}</option>`).join("");
    for (const opt of aisleSel.options) opt.selected = Boolean(opt.value && selected.has(opt.value));
  }
}
function analyticsParamsFromForm() {
  if (!$("analyticsPanel")) return { days: 30, category: "", vendor: "", db_slugs: [] };
  const selected = $("analyticsAisles") ? [...$("analyticsAisles").selectedOptions].map((o) => o.value).filter(Boolean) : [];
  const daysRaw = Number($("analyticsDays")?.value || 30);
  return {
    days: Number.isFinite(daysRaw) && daysRaw > 0 ? Math.trunc(daysRaw) : 30,
    category: $("analyticsCategory")?.value || "",
    vendor: $("analyticsVendor")?.value || "",
    db_slugs: selected,
  };
}
function renderAnalytics() {
  if (!$("analyticsPanel") || !$("analyticsSummary")) return;
  const setHtml = (id, html) => { const el = $(id); if (el) el.innerHTML = html; };
  const setText = (id, text) => { const el = $(id); if (el) el.textContent = text; };
  const res = state.analyticsResult;
  const emptyIds = ["analyticsCategoryWrap", "analyticsAisleWrap", "analyticsVendorWrap",
    "analyticsTopWrap", "analyticsSpoilageWrap", "analyticsExpiringWrap", "analyticsHealthWrap",
    "analyticsInsightsWrap", "analyticsCompareWrap", "analyticsTrendWrap", "analyticsSpoilageTrendWrap"];
  if (!res) {
    setHtml("analyticsSummary", "");
    setText("analyticsMeta", "Analytics not loaded yet — click ↻ Refresh analytics.");
    setText("analyticsAssumptions", "");
    for (const id of emptyIds) setHtml(id, `<div class="wrap-more">No analytics data loaded yet.</div>`);
    if ($("analyticsExportJsonBtn")) $("analyticsExportJsonBtn").disabled = true;
    if ($("analyticsDailyCsvBtn")) $("analyticsDailyCsvBtn").disabled = true;
    if ($("analyticsTopCsvBtn")) $("analyticsTopCsvBtn").disabled = true;
    return;
  }
  const s = res.summary || {};
  const c = s.current || {}, p = s.previous || {}, d = s.delta || {}, dp = s.delta_pct || {};
  const inv = s.inventory || {};
  setHtml("analyticsSummary", [
    ["Units sold", c.units_sold ?? 0], ["Revenue", scenarioMoney(c.revenue)],
    ["Gross profit", scenarioMoney(c.gross_profit)], ["Margin", `${c.margin_pct ?? 0}%`],
    ["Spoiled units", c.qty_spoiled ?? 0], ["Shrink rate", `${c.shrink_rate_pct ?? 0}%`],
    ["Items sold", c.items_sold ?? 0], ["Days with sales", c.days_with_sales ?? 0],
    ["Avg daily units", c.avg_daily_units ?? 0], ["Avg daily revenue", scenarioMoney(c.avg_daily_revenue)],
    ["Items in scope", inv.items_in_scope ?? 0], ["On-hand units", inv.on_hand_units ?? 0],
    ["Shelf units", inv.shelf_units ?? 0], ["Back units", inv.back_units ?? 0],
    ["Stock cost value", scenarioMoney(inv.stock_value_cost)], ["Stock SRP value", scenarioMoney(inv.stock_value_srp)],
    ["Out of stock", inv.out_of_stock_items ?? 0], ["Negative stock", inv.negative_stock_items ?? 0],
    ["Expiring 7d units", inv.expiring_units_7d ?? 0], ["Expiring 14d units", inv.expiring_units_14d ?? 0],
    ["Expired units", inv.expired_units ?? 0], ["Spoilage at risk", scenarioMoney(inv.spoilage_at_risk_value)],
  ].map(([k, v]) => statusCard(k, v)).join(""));
  const src = res.sources || {};
  setText("analyticsMeta", `Model ${res.model_version || "analytics-v1"} · ${res.params_text || ""} · ` +
    `period ${res.period?.from || ""}..${res.period?.to || ""} · previous ${res.period?.previous_from || ""}..${res.period?.previous_to || ""} · ` +
    `today ${res.today || ""} · inventory products ${src.inventory_products ?? 0} · CoPOS items ${src.copos_items ?? 0} · ` +
    `staged movement rows ${src.daily_movement_rows ?? 0} · spoilage lots ${src.spoilage_lots ?? 0}`);
  setText("analyticsAssumptions", res.assumptions || "");
  if ($("analyticsExportJsonBtn")) $("analyticsExportJsonBtn").disabled = false;
  if ($("analyticsDailyCsvBtn")) $("analyticsDailyCsvBtn").disabled = false;
  if ($("analyticsTopCsvBtn")) $("analyticsTopCsvBtn").disabled = false;

  const metrics = [
    ["units_sold", "Units sold", "num"], ["revenue", "Revenue", "money"], ["cogs", "COGS", "money"],
    ["gross_profit", "Gross profit", "money"], ["margin_pct", "Margin %", "pct"],
    ["items_sold", "Items sold", "num"], ["days_with_sales", "Days with sales", "num"],
    ["avg_daily_units", "Avg daily units", "num"], ["avg_daily_revenue", "Avg daily revenue", "money"],
    ["qty_spoiled", "Spoiled units", "num"], ["shrink_rate_pct", "Shrink rate %", "pct"],
  ];
  const fmtMetric = (kind, v) => kind === "money" ? scenarioMoney(v)
    : (kind === "pct" ? `${Number(v || 0).toFixed(1)}%` : String(v ?? 0));
  const deltaVal = (key) => d[key] !== undefined && d[key] !== null ? d[key] : (Number(c[key] || 0) - Number(p[key] || 0));
  const deltaText = (key, kind) => kind === "money" ? scenarioSigned(deltaVal(key))
    : (kind === "pct" ? `${scenarioSigned(deltaVal(key), 1)} ppt` : scenarioSigned(deltaVal(key)));
  setHtml("analyticsCompareWrap", `<table class="counts-table analytics-table analytics-compare-table"><thead><tr>
    <th>Metric</th><th>Previous</th><th>Current</th><th>Δ</th><th>Δ %</th></tr></thead><tbody>${metrics.map(([key, label, kind]) => {
      const pctVal = dp[key];
      const pctTxt = pctVal === null || pctVal === undefined ? "—" : `${pctVal > 0 ? "+" : ""}${esc(pctVal)}%`;
      return `<tr><td>${esc(label)}</td><td class="mono">${esc(fmtMetric(kind, p[key]))}</td>
        <td class="mono">${esc(fmtMetric(kind, c[key]))}</td><td class="mono">${esc(deltaText(key, kind))}</td>
        <td class="mono">${esc(pctTxt)}</td></tr>`;
    }).join("")}</tbody></table>`);

  const renderBars = (rows, valueKeys, label) => {
    const list = rows || [];
    if (!list.length) return `<div class="wrap-more">No daily rows in this period.</div>`;
    const max = {};
    for (const k of valueKeys) max[k] = Math.max(...list.map((row) => Number(row[k]) || 0), 0);
    const cols = list.map((row) => {
      const bars = valueKeys.map((k) => {
        const val = Number(row[k]) || 0;
        const pct = max[k] > 0 ? Math.max(0, Math.min(100, Math.round((val / max[k]) * 100))) : 0;
        return `<span class="analytics-bar analytics-bar-${esc(k)}" style="height:${pct}%" title="${esc(`${row.date} ${k}: ${val}`)}"></span>`;
      }).join("");
      const title = `${row.date}: ` + valueKeys.map((k) => `${k} ${row[k] ?? 0}`).join(" · ");
      return `<div class="analytics-bar-col" title="${esc(title)}">
        <div class="analytics-bar-pair">${bars}</div>
        <span class="analytics-bar-date">${esc(String(row.date || "").slice(5))}</span>
      </div>`;
    }).join("");
    return `<div class="analytics-bars" role="img" aria-label="${esc(label)}">${cols}</div>` +
      `<div class="analytics-chart-legend">${valueKeys.map((k) =>
        `<span class="analytics-legend analytics-legend-${esc(k)}">${esc(k.replace(/_/g, " "))}</span>`).join("")}</div>`;
  };
  setHtml("analyticsTrendWrap", renderBars(res.daily || [], ["revenue", "units_sold"], "Daily revenue and units sold"));
  setHtml("analyticsSpoilageTrendWrap", renderBars(res.daily || [], ["qty_spoiled"], "Daily spoiled units"));

  const renderBreakdown = (rows, includeSlug, emptyMsg) => {
    if (!(rows || []).length) return `<div class="wrap-more">${esc(emptyMsg)}</div>`;
    return `<table class="counts-table analytics-table"><thead><tr>
      <th>Name</th><th>Items</th><th>Units sold</th><th>Revenue</th><th>COGS</th><th>Gross profit</th>
      <th>Margin %</th><th>Spoiled</th><th>On hand</th><th>Stock cost value</th></tr></thead><tbody>${rows.map((row) => `<tr>
        <td><strong>${esc(row.name)}</strong>${includeSlug && row.slug ? `<div class="hint mono">${esc(row.slug)}</div>` : ""}</td>
        <td class="mono">${esc(row.items)}</td><td class="mono">${esc(row.units_sold)}</td>
        <td class="mono">${esc(scenarioMoney(row.revenue))}</td><td class="mono">${esc(scenarioMoney(row.cogs))}</td>
        <td class="mono">${esc(scenarioMoney(row.gross_profit))}</td><td class="mono">${esc(`${row.margin_pct ?? 0}%`)}</td>
        <td class="mono">${esc(row.qty_spoiled)}</td><td class="mono">${esc(row.on_hand_units)}</td>
        <td class="mono">${esc(scenarioMoney(row.stock_value_cost))}</td></tr>`).join("")}</tbody></table>`;
  };
  setHtml("analyticsCategoryWrap", renderBreakdown(res.by_category || [], false, "No categories in scope."));
  setHtml("analyticsAisleWrap", renderBreakdown(res.by_aisle || [], true, "No aisles in scope."));
  setHtml("analyticsVendorWrap", renderBreakdown(res.by_vendor || [], false, "No vendors in scope."));

  const moneyOrDash = (v) => v === null || v === undefined ? "—" : scenarioMoney(v);
  const topRows = res.top_sellers || [];
  setHtml("analyticsTopWrap", topRows.length ? `<table class="counts-table analytics-table"><thead><tr>
    <th>UPC</th><th>Description</th><th>Category</th><th>Aisle</th><th>Vendor</th><th>Units sold</th>
    <th>Revenue</th><th>COGS</th><th>Gross profit</th><th>Margin %</th><th>Spoiled</th><th>On hand</th>
    <th>SRP</th><th>Cost</th></tr></thead><tbody>${topRows.map((row) => `<tr>
      <td class="mono">${esc(row.upc)}</td><td><strong>${esc(row.description)}</strong></td>
      <td>${esc(row.category)}</td><td>${esc(row.db_slug || "—")}</td><td>${esc(row.vendor || "(no vendor)")}</td>
      <td class="mono">${esc(row.units_sold)}</td><td class="mono">${esc(scenarioMoney(row.revenue))}</td>
      <td class="mono">${esc(scenarioMoney(row.cogs))}</td><td class="mono">${esc(scenarioMoney(row.gross_profit))}</td>
      <td class="mono">${esc(`${row.margin_pct ?? 0}%`)}</td><td class="mono">${esc(row.qty_spoiled)}</td>
      <td class="mono">${esc(row.on_hand)}</td><td class="mono">${esc(moneyOrDash(row.srp))}</td>
      <td class="mono">${esc(moneyOrDash(row.cost))}</td></tr>`).join("")}</tbody></table>
    <div class="wrap-more">Showing ${topRows.length} of ${res.rows_total ?? topRows.length} item(s) · limit ${res.params?.limit ?? 200}.</div>`
    : `<div class="wrap-more">No sales or inventory items match the current filters.</div>`);

  const spoTop = res.spoilage?.top_items || [];
  setHtml("analyticsSpoilageWrap", spoTop.length ? `<table class="counts-table analytics-table"><thead><tr>
    <th>UPC</th><th>Description</th><th>Category</th><th>Aisle</th><th>Spoiled units</th>
    <th>Estimated value</th></tr></thead><tbody>${spoTop.map((row) => `<tr>
      <td class="mono">${esc(row.upc)}</td><td><strong>${esc(row.description)}</strong></td>
      <td>${esc(row.category)}</td><td>${esc(row.db_slug || "—")}</td>
      <td class="mono">${esc(row.qty_spoiled)}</td><td class="mono">${esc(scenarioMoney(row.estimated_value))}</td>
    </tr>`).join("")}</tbody></table>` : `<div class="wrap-more">No spoilage movement rows in this period.</div>`);

  const expiring = res.spoilage?.expiring || [];
  setHtml("analyticsExpiringWrap", expiring.length ? `<table class="counts-table analytics-table"><thead><tr>
    <th>UPC</th><th>Description</th><th>Category</th><th>Aisle</th><th>Expiration</th><th>Days left</th>
    <th>Remaining</th><th>Location</th><th>Estimated value</th></tr></thead><tbody>${expiring.map((row) => `<tr>
      <td class="mono">${esc(row.upc)}</td><td><strong>${esc(row.description)}</strong></td>
      <td>${esc(row.category)}</td><td>${esc(row.db_slug || "—")}</td>
      <td class="mono">${esc(row.expiration_date)}</td>
      <td class="mono">${esc(row.days_left < 0 ? `${row.days_left} (expired)` : row.days_left)}</td>
      <td class="mono">${esc(row.remaining)}</td><td>${esc(row.location)}</td>
      <td class="mono">${esc(scenarioMoney(row.estimated_value))}</td></tr>`).join("")}</tbody></table>`
    : `<div class="wrap-more">No lots expiring within 14 days or expired.</div>`);

  const h = s.health;
  if (!h || typeof h !== "object") {
    setHtml("analyticsHealthWrap", `<div class="wrap-more">No health checks available.</div>`);
  } else {
    const hRows = [];
    if (h.price_sync) {
      const ps = h.price_sync;
      hRows.push(["Price sync", `matched ${ps.matched ?? 0} · clean ${ps.clean ?? 0} · drift ${ps.drift_rows ?? 0}`,
        `local only ${ps.local_only ?? 0} · CoPOS only ${ps.copos_only ?? 0}`]);
    }
    if (h.replenishment) {
      const rp = h.replenishment;
      const st = Object.entries(rp.by_status || {}).map(([k, v]) => `${k}=${v}`).join(", ") || "none";
      hRows.push(["Replenishment", `order lines ${rp.order_lines ?? 0} · units ${rp.order_units ?? 0} · est cost ${scenarioMoney(rp.estimated_order_cost)}`,
        `vendors to order ${rp.vendors_with_orders ?? 0} · status ${st}`]);
    }
    if (h.data_quality) {
      const dq = h.data_quality;
      const sev = Object.entries(dq.by_severity || {}).map(([k, v]) => `${k}=${v}`).join(", ") || "none";
      hRows.push(["Data quality", `findings ${dq.total ?? 0}`, `by severity ${sev}`]);
    }
    setHtml("analyticsHealthWrap", hRows.length ? `<table class="counts-table analytics-table"><thead><tr>
      <th>Check</th><th>Summary</th><th>Detail</th></tr></thead><tbody>${hRows.map(([name, summary, detail]) => `<tr>
        <td><strong>${esc(name)}</strong></td><td>${esc(summary)}</td><td>${esc(detail)}</td></tr>`).join("")}</tbody></table>`
      : `<div class="wrap-more">No health checks available.</div>`);
  }

  const insights = res.insights || [];
  setHtml("analyticsInsightsWrap", insights.length ? `<ul class="analytics-insights">${insights.map((ins) => {
    const sev = ins.severity || "info";
    const cls = sev === "high" || sev === "urgent" ? "risk-high" : (sev === "medium" ? "risk-medium" : "status-matched");
    return `<li class="analytics-insight analytics-sev-${esc(sev)}">
      <span class="status-pill ${cls}">${esc(sev)}</span>
      <strong>${esc(ins.title)}</strong>
      <div class="hint">${esc(ins.detail)}</div>
    </li>`;
  }).join("")}</ul>` : `<div class="wrap-more">No analytics insights for the current filters.</div>`);
}
async function refreshAnalytics(showNotice = false) {
  if (!$("analyticsPanel") || !$("analyticsSummary")) return;
  if (state.analyticsLoading) return;
  if (!auth.requireAuth()) return;
  state.analyticsLoading = true;
  try {
    populateAnalyticsFacets();
    const p = analyticsParamsFromForm();
    const q = new URLSearchParams();
    q.set("days", String(p.days));
    if (p.category) q.set("category", p.category);
    if (p.vendor) q.set("vendor", p.vendor);
    if (p.db_slugs.length) q.set("db_slugs", p.db_slugs.join(","));
    q.set("limit", "200");
    const res = await auth.api(`/api/report-summary?${q.toString()}`);
    state.analyticsResult = res;
    renderAnalytics();
    const s = res.summary || {};
    analyticsLog(`Analytics ${res.generated_at || ""} · ${res.params_text || ""}: revenue ${scenarioMoney(s.current?.revenue)}, ` +
      `gross ${scenarioMoney(s.current?.gross_profit)}, units ${s.current?.units_sold ?? 0}, spoiled ${s.current?.qty_spoiled ?? 0}, ` +
      `items in scope ${s.inventory?.items_in_scope ?? 0}, insights ${(res.insights || []).length}.`);
    if (showNotice) notice(`Analytics ready: ${s.inventory?.items_in_scope ?? 0} item(s) in scope, ${res.sources?.daily_movement_rows ?? 0} movement row(s). Read-only — no live data changed.`);
  } catch (err) {
    analyticsLog(`ERROR analytics: ${err.message || err}`);
    notice(err.message || "Could not load analytics.", true);
  } finally {
    state.analyticsLoading = false;
  }
}
async function initAnalytics() {
  if (!$("analyticsPanel")) return;
  populateAnalyticsFacets();
  if (!state.analyticsResult) await refreshAnalytics(false);
  else renderAnalytics();
}
function exportAnalyticsJson() {
  if (!$("analyticsPanel") || !state.analyticsResult) return;
  downloadFile(`analytics-${state.analyticsResult.today || "today"}.json`,
    new Blob([JSON.stringify(state.analyticsResult, null, 2)], { type: "application/json" }));
  analyticsLog("Exported analytics JSON.");
  notice("Analytics JSON downloaded.");
}
function exportAnalyticsDailyCsv() {
  if (!$("analyticsPanel") || !state.analyticsResult) return;
  const text = analyticsDailyCsv(state.analyticsResult);
  downloadFile(`analytics-daily-${state.analyticsResult.today || "today"}.csv`,
    new Blob([text], { type: "text/csv;charset=utf-8" }));
  analyticsLog(`Exported ${(state.analyticsResult.daily || []).length} daily analytics row(s) CSV.`);
  notice("Analytics daily CSV downloaded.");
}
function exportAnalyticsTopCsv() {
  if (!$("analyticsPanel") || !state.analyticsResult) return;
  const text = analyticsTopCsv(state.analyticsResult);
  downloadFile(`analytics-top-${state.analyticsResult.today || "today"}.csv`,
    new Blob([text], { type: "text/csv;charset=utf-8" }));
  analyticsLog(`Exported ${(state.analyticsResult.top_sellers || []).length} top-seller analytics row(s) CSV.`);
  notice("Analytics top CSV downloaded.");
}

function scenarioLog(line) {
  const el = $("scenarioLog");
  if (!el) return;
  el.textContent += (el.textContent ? "\n" : "") + line;
}
function scenarioMoney(v) { return `$${Number(v || 0).toFixed(2)}`; }
function scenarioSigned(v, digits = 2) {
  const n = Number(v || 0);
  return `${n > 0 ? "+" : ""}${digits === 0 ? Math.round(n) : n.toFixed(digits)}`;
}
function scenarioParamsFromForm() {
  const selectedAisles = $("scenarioAisles") ? [...$("scenarioAisles").selectedOptions].map((o) => o.value).filter(Boolean) : [];
  return {
    horizon_days: Number($("scenarioHorizon").value || 14),
    demand_change_pct: Number($("scenarioDemand").value || 0),
    price_change_pct: Number($("scenarioPrice").value || 0),
    cost_change_pct: Number($("scenarioCost").value || 0),
    shrink_change_pct: Number($("scenarioShrink").value || 0),
    category: $("scenarioCategory").value || "",
    db_slugs: selectedAisles,
  };
}
function applyScenarioParamsToForm(params = {}) {
  const p = params || {};
  if ($("scenarioHorizon")) $("scenarioHorizon").value = p.horizon_days ?? 14;
  if ($("scenarioDemand")) $("scenarioDemand").value = p.demand_change_pct ?? 0;
  if ($("scenarioPrice")) $("scenarioPrice").value = p.price_change_pct ?? 0;
  if ($("scenarioCost")) $("scenarioCost").value = p.cost_change_pct ?? 0;
  if ($("scenarioShrink")) $("scenarioShrink").value = p.shrink_change_pct ?? 0;
  if ($("scenarioCategory")) {
    const val = p.category || "";
    if (val && ![...$("scenarioCategory").options].some((o) => o.value === val)) {
      const opt = document.createElement("option"); opt.value = val; opt.textContent = val; $("scenarioCategory").appendChild(opt);
    }
    $("scenarioCategory").value = val;
  }
  if ($("scenarioAisles")) {
    const wanted = new Set(p.db_slugs || []);
    for (const opt of $("scenarioAisles").options) opt.selected = Boolean(opt.value && wanted.has(opt.value));
  }
}
function populateScenarioFacets(meta) {
  const f = meta.facets || {};
  const catSel = $("scenarioCategory");
  if (catSel) {
    const cur = catSel.value || "";
    catSel.innerHTML = `<option value="">all categories</option>` +
      (f.categories || []).map((c) => `<option value="${esc(c)}">${esc(c)} (${f.category_counts?.[c] || 0})</option>`).join("");
    if (cur && ![...catSel.options].some((o) => o.value === cur)) catSel.insertAdjacentHTML("beforeend", `<option value="${esc(cur)}">${esc(cur)}</option>`);
    catSel.value = cur;
  }
  const aisleSel = $("scenarioAisles");
  if (aisleSel) {
    const selected = new Set([...aisleSel.selectedOptions].map((o) => o.value).filter(Boolean));
    aisleSel.innerHTML = `<option value="">all aisles</option>` +
      (f.databases || []).map((d) => `<option value="${esc(d.slug)}">${esc(d.label || d.slug)} (${d.count || 0})${d.slug === "default" ? " [staging]" : ""}</option>`).join("");
    for (const opt of aisleSel.options) opt.selected = Boolean(opt.value && selected.has(opt.value));
  }
  if (meta.defaults && !state.scenarioResult) {
    // apply defaults only when form is still at initial HTML values (first load)
    if ($("scenarioHorizon")?.value === "14" && $("scenarioDemand")?.value === "0" && $("scenarioPrice")?.value === "0") {
      applyScenarioParamsToForm(meta.defaults);
    }
  }
}
function renderScenarioRuns() {
  const wrap = $("scenarioRunsWrap");
  if (!wrap) return;
  const runs = state.scenarioMeta?.runs || [];
  wrap.innerHTML = runs.length ? `<table class="counts-table scenario-runs-table"><thead><tr>
    <th>Name / params</th><th>Horizon</th><th>Revenue baseline → scenario</th><th>Δ Gross</th><th>Δ Spoilage</th><th>Created</th><th>Actions</th>
  </tr></thead><tbody>${runs.map((r) => `<tr>
    <td><strong>${esc(r.name)}</strong><div class="hint">${esc(r.params_text || "")}</div>${r.note ? `<div class="hint">${esc(r.note)}</div>` : ""}</td>
    <td>${esc(r.params?.horizon_days ?? r.horizon_days ?? "")}d</td>
    <td class="mono">${scenarioMoney(r.baseline?.revenue)} → ${scenarioMoney(r.scenario?.revenue)}</td>
    <td class="mono">${esc(scenarioSigned(r.delta?.gross_profit || 0))}</td>
    <td class="mono">${esc(scenarioSigned(r.delta?.spoilage_units || 0, 0))}</td>
    <td>${esc(String(r.created_at || "").slice(0, 16).replace("T", " "))}<div class="hint">${esc(r.created_by_name || r.created_by_username || "")}</div></td>
    <td><button class="btn" type="button" data-sc-load="${Number(r.id)}">Load</button>
        ${(state.session?.user?.id === r.created_by_id || ["admin", "manager"].includes(state.session?.role) || state.session?.permissions?.canManageTasks)
          ? `<button class="btn" type="button" data-sc-delete="${Number(r.id)}">Delete</button>` : ""}</td>
  </tr>`).join("")}</tbody></table>` : `<div class="wrap-more">No saved scenarios yet. Preview a what-if above and click ★ Save scenario.</div>`;
}
function renderScenario() {
  const proj = state.scenarioResult;
  const meta = state.scenarioMeta;
  if ($("scenarioMeta")) {
    $("scenarioMeta").textContent = meta
      ? `Model ${meta.model?.version || "linear-v1"} · ${meta.facets?.databases?.length || 0} aisle(s), ${meta.facets?.categories?.length || 0} category(ies) · read-only; no live data is changed.` +
        (state.scenarioSavedRun ? ` Loaded saved run #${state.scenarioSavedRun.id} "${state.scenarioSavedRun.name}".` : "")
      : "Scenario Lab metadata not loaded yet.";
  }
  if ($("scenarioSavedBadge")) {
    $("scenarioSavedBadge").textContent = state.scenarioSavedRun
      ? `saved #${state.scenarioSavedRun.id} "${state.scenarioSavedRun.name}"` : (proj ? "live preview (not saved)" : "");
  }
  if ($("scenarioExportJsonBtn")) $("scenarioExportJsonBtn").disabled = !proj;
  if ($("scenarioExportCsvBtn")) $("scenarioExportCsvBtn").disabled = !proj;
  if (!proj) {
    $("scenarioSummary").innerHTML = "";
    $("scenarioCompareWrap").innerHTML = `<div class="wrap-more">Set levers above and click ▶ Preview scenario to see baseline vs what-if projections.</div>`;
    $("scenarioAssumptions").textContent = "";
    $("scenarioHighlights").innerHTML = `<div class="wrap-more">No scenario preview yet.</div>`;
    $("scenarioRowsWrap").innerHTML = "";
    $("scenarioRowsMeta").textContent = "";
    renderScenarioRuns();
    return;
  }
  const b = proj.baseline || {}, s = proj.scenario || {}, d = proj.delta || {};
  $("scenarioSummary").innerHTML = [
    ["Baseline revenue", scenarioMoney(b.revenue)], ["Scenario revenue", scenarioMoney(s.revenue)],
    ["Δ Revenue", scenarioSigned(d.revenue)], ["Baseline gross", scenarioMoney(b.gross_profit)],
    ["Scenario gross", scenarioMoney(s.gross_profit)], ["Δ Gross", scenarioSigned(d.gross_profit)],
    ["Baseline spoilage", `${b.spoilage_units ?? 0} u`], ["Scenario spoilage", `${s.spoilage_units ?? 0} u`],
    ["Δ Spoilage", scenarioSigned(d.spoilage_units || 0, 0) + " u"], ["Stockout (scenario)", `${s.stockout_units ?? 0} u`],
    ["Reorder need", `${s.reorder_units ?? 0} u`], ["Items in scope", proj.rows_total ?? 0],
  ].map(([k, v]) => statusCard(k, v)).join("");
  const metricRows = [
    ["Units", "units", 0], ["Revenue", "revenue", "$"], ["COGS", "cogs", "$"],
    ["Gross profit", "gross_profit", "$"], ["Margin %", "margin_pct", "ppt"],
    ["Spoilage units", "spoilage_units", "u"], ["Spoilage cost value", "spoilage_cost_value", "$"],
    ["Stockout units", "stockout_units", "u"], ["Ending stock", "ending_stock", "u"],
    ["Reorder units", "reorder_units", "u"],
  ];
  const fmt = (key, unit, v) => unit === "$" ? scenarioMoney(v)
    : (unit === "ppt" ? `${Number(v || 0).toFixed(1)}%` : (unit === "u" ? `${Number(v || 0)}` : `${Number(v || 0)}`));
  $("scenarioCompareWrap").innerHTML = `<table class="counts-table scenario-compare-table"><thead><tr>
    <th>Metric</th><th>Baseline</th><th>Scenario</th><th>Δ</th><th>Δ %</th></tr></thead><tbody>${metricRows.map(([label, key, unit]) => {
      const bv = b[key] ?? 0, sv = s[key] ?? 0, dv = d[key] ?? 0;
      const pct = d[`${key}_pct`];
      const deltaTxt = unit === "$" ? scenarioSigned(dv) : (unit === "ppt" ? scenarioSigned(dv, 1) + " ppt" : scenarioSigned(dv, key === "units" ? 1 : 0));
      return `<tr><td>${esc(label)}</td><td class="mono">${esc(fmt(key, unit, bv))}</td>
        <td class="mono">${esc(fmt(key, unit, sv))}</td><td class="mono">${esc(deltaTxt)}</td>
        <td class="mono">${pct === null || pct === undefined ? "—" : esc(`${pct > 0 ? "+" : ""}${pct}%`)}</td></tr>`;
    }).join("")}</tbody></table>`;
  $("scenarioAssumptions").textContent = `${proj.params_text || ""} · ${proj.assumptions || ""}`;
  const h = proj.highlights || {};
  const hRows = [];
  const addH = (label, items, metricFn) => {
    for (const r of items || []) hRows.push([label, r, metricFn(r)]);
  };
  addH("Profit up", h.profit_up, (r) => `Δ GP ${scenarioSigned(r.delta_gross_profit)}`);
  addH("Profit down", h.profit_down, (r) => `Δ GP ${scenarioSigned(r.delta_gross_profit)}`);
  addH("Spoilage risk", h.spoilage_risks, (r) => `${r.scenario_spoilage} u · ${scenarioMoney(r.scenario_spoilage * (r.scenario_cost || 0))}`);
  addH("Stockout risk", h.stockout_risks, (r) => `${r.stockout_units} u short`);
  addH("Reorder", h.reorder, (r) => `order ${r.reorder_qty} u`);
  $("scenarioHighlights").innerHTML = hRows.length ? `<table class="counts-table"><thead><tr><th>Type</th><th>Item</th><th>Aisle</th><th>Signal</th><th>Detail</th></tr></thead><tbody>${hRows.map(([type, r, metric]) => `<tr>
    <td>${esc(type)}</td><td>${esc(r.description)}<div class="hint mono">${esc(r.upc)}</div></td>
    <td>${esc(r.db_slug || "—")}</td><td class="mono">${esc(metric)}</td>
    <td>${esc(`rate ${r.daily_rate}/d (${r.sales_basis}) · on hand ${r.on_hand} · units ${r.baseline_units}→${r.scenario_units} · spoilage ${r.baseline_spoilage}→${r.scenario_spoilage} · expiry ${r.earliest_expiry || "—"}`)}</td>
  </tr>`).join("")}</tbody></table>` : `<div class="wrap-more">No highlighted action candidates for this scenario.</div>`;
  $("scenarioRowsMeta").textContent = `showing top ${proj.rows_returned ?? (proj.rows || []).length} of ${proj.rows_total ?? (proj.rows || []).length} item(s) by impact`;
  $("scenarioRowsWrap").innerHTML = (proj.rows || []).length ? `<table class="counts-table scenario-rows-table"><thead><tr>
    <th>Item</th><th>Aisle / category</th><th>On hand</th><th>Rate / d</th><th>Units B→S</th>
    <th>Revenue B→S</th><th>Gross B→S</th><th>Spoilage B→S</th><th>Stockout</th><th>Reorder</th>
    <th>Ending</th><th>Expiry</th><th>SRP B→S</th></tr></thead><tbody>${(proj.rows || []).map((r) => `<tr>
      <td><strong>${esc(r.description)}</strong><div class="hint mono">${esc(r.upc)}${r.copos_code ? ` ↔ ${esc(r.copos_code)}` : ""}</div></td>
      <td>${esc(r.db_slug || "—")}<div class="hint">${esc(r.category || "")}</div></td>
      <td class="mono">${esc(r.on_hand)}</td>
      <td class="mono">${esc(r.daily_rate)}<div class="hint">${esc(r.sales_basis)}</div></td>
      <td class="mono">${esc(r.baseline_units)} → ${esc(r.scenario_units)}</td>
      <td class="mono">${scenarioMoney(r.baseline_revenue)} → ${scenarioMoney(r.scenario_revenue)}</td>
      <td class="mono">${scenarioMoney(r.baseline_gross_profit)} → ${scenarioMoney(r.scenario_gross_profit)}</td>
      <td class="mono">${esc(r.baseline_spoilage)} → ${esc(r.scenario_spoilage)}</td>
      <td class="mono">${esc(r.stockout_units)}</td>
      <td class="mono">${esc(r.reorder_qty)}</td>
      <td class="mono">${esc(r.ending_stock)}<div class="hint">cov ${esc(r.days_coverage_scenario ?? "—")}d</div></td>
      <td>${esc(r.earliest_expiry || "—")}${r.days_left !== null && r.days_left !== undefined ? `<div class="hint">${esc(r.days_left)}d</div>` : ""}</td>
      <td class="mono">${scenarioMoney(r.srp)} → ${scenarioMoney(r.scenario_srp)}</td>
    </tr>`).join("")}</tbody></table>` : `<div class="wrap-more">No in-scope products found.</div>`;
  renderScenarioRuns();
}
async function loadScenarioMeta(showNotice = false) {
  if (!auth.requireAuth()) return;
  try {
    const meta = await auth.api("/api/scenario-lab");
    state.scenarioMeta = meta;
    populateScenarioFacets(meta);
    renderScenario();
    scenarioLog(`Meta loaded: ${meta.facets?.databases?.length || 0} aisle(s), ${meta.facets?.categories?.length || 0} category(ies), ${meta.runs?.length || 0} saved scenario(s) · model ${meta.model?.version}.`);
    if (showNotice) notice("Scenario Lab metadata refreshed.");
  } catch (err) {
    notice(err.message || "Could not load Scenario Lab metadata.", true);
    scenarioLog(`ERROR loading meta: ${err.message || err}`);
  }
}
async function initScenarioLab() {
  if (!state.scenarioMeta) await loadScenarioMeta();
  else renderScenario();
}
async function previewScenario() {
  if (state.scenarioLoading) return;
  const params = scenarioParamsFromForm();
  const name = ($("scenarioName")?.value || "").trim();
  const note = ($("scenarioNote")?.value || "").trim();
  state.scenarioLoading = true;
  try {
    const res = await auth.api("/api/scenario-lab/preview", { method: "POST", body: { name, note, params, limit: 150 } });
    state.scenarioResult = res.projection;
    state.scenarioSavedRun = null;
    renderScenario();
    const p = res.projection, b = p.baseline || {}, s = p.scenario || {};
    scenarioLog(`Preview ${p.params_text}: revenue ${scenarioMoney(b.revenue)} → ${scenarioMoney(s.revenue)} ` +
      `(Δ ${scenarioSigned(p.delta?.revenue)}), gross ${scenarioMoney(b.gross_profit)} → ${scenarioMoney(s.gross_profit)} ` +
      `(Δ ${scenarioSigned(p.delta?.gross_profit)}), spoilage ${b.spoilage_units} → ${s.spoilage_units}, reorder ${s.reorder_units} u · ${p.rows_total} item(s).`);
    notice(`Scenario preview ready: Δ gross ${scenarioSigned(p.delta?.gross_profit)} · read-only — no live data changed.`);
  } catch (err) {
    scenarioLog(`ERROR preview: ${err.message || err}`);
    notice(err.message || "Scenario preview failed.", true);
  } finally {
    state.scenarioLoading = false;
  }
}
async function saveScenario() {
  if (state.scenarioLoading) return;
  const params = scenarioParamsFromForm();
  const name = ($("scenarioName")?.value || "").trim();
  const note = ($("scenarioNote")?.value || "").trim();
  if (!confirm("Save this scenario to the shared Scenario Lab?\n\nSaving stores the parameters and projection only — no live data is changed.")) return;
  state.scenarioLoading = true;
  try {
    const res = await auth.api("/api/scenario-lab/save", { method: "POST", body: { name, note, params } });
    state.scenarioResult = res.projection;
    state.scenarioSavedRun = res.run || null;
    scenarioLog(`Saved scenario #${res.run_id}: "${res.run?.name || name || "(auto name)"}" — ${res.projection?.params_text || ""}`);
    notice(`Saved scenario #${res.run_id} to Scenario Lab.`);
    await loadScenarioMeta();
    renderScenario();
  } catch (err) {
    scenarioLog(`ERROR save: ${err.message || err}`);
    notice(err.message || "Saving scenario failed.", true);
  } finally {
    state.scenarioLoading = false;
  }
}
async function loadSavedScenario(id) {
  try {
    const res = await auth.api(`/api/scenario-lab/runs?id=${Number(id)}`);
    const run = res.run;
    state.scenarioSavedRun = run;
    state.scenarioResult = run.result;
    if ($("scenarioName")) $("scenarioName").value = run.name || "";
    if ($("scenarioNote")) $("scenarioNote").value = run.note || "";
    applyScenarioParamsToForm(run.params || {});
    renderScenario();
    scenarioLog(`Loaded saved scenario #${run.id} "${run.name}" (created ${String(run.created_at || "").slice(0, 16).replace("T", " ")} by ${run.created_by_name || run.created_by_username || "?"}).`);
    notice(`Loaded saved scenario #${run.id}.`);
  } catch (err) {
    scenarioLog(`ERROR loading saved run: ${err.message || err}`);
    notice(err.message || "Could not load saved scenario.", true);
  }
}
async function deleteSavedScenario(id) {
  if (!confirm(`Delete saved scenario #${id}?\n\nThis soft-deletes the shared scenario run; live data is untouched.`)) return;
  try {
    await auth.api(`/api/scenario-lab/runs?id=${Number(id)}`, { method: "DELETE" });
    if (state.scenarioSavedRun?.id === Number(id)) state.scenarioSavedRun = null;
    scenarioLog(`Deleted saved scenario #${id}.`);
    notice(`Deleted saved scenario #${id}.`);
    await loadScenarioMeta();
    renderScenario();
  } catch (err) {
    scenarioLog(`ERROR deleting saved run: ${err.message || err}`);
    notice(err.message || "Could not delete saved scenario.", true);
  }
}
function exportScenarioJson() {
  if (!state.scenarioResult) return;
  const name = ($("scenarioName")?.value || "scenario").replace(/[^a-z0-9_-]+/gi, "-").replace(/^-+|-+$/g, "").toLowerCase() || "scenario";
  const payload = {
    name: ($("scenarioName")?.value || "").trim(), note: ($("scenarioNote")?.value || "").trim(),
    saved_run: state.scenarioSavedRun || null, projection: state.scenarioResult,
  };
  downloadFile(`scenario-lab-${name}-${state.scenarioResult.today || "preview"}.json`,
    new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" }));
  scenarioLog("Exported scenario projection JSON.");
  notice("Scenario projection JSON downloaded.");
}
function exportScenarioCsv() {
  if (!state.scenarioResult) return;
  const rows = state.scenarioResult.rows || [];
  const cols = ["upc", "description", "brand", "category", "db_slug", "copos_code", "on_hand", "daily_rate",
    "sales_basis", "srp", "cost", "scenario_srp", "scenario_cost", "earliest_expiry", "days_left",
    "expiring_units", "baseline_units", "scenario_units", "baseline_revenue", "scenario_revenue",
    "baseline_gross_profit", "scenario_gross_profit", "baseline_spoilage", "scenario_spoilage",
    "baseline_stockout_units", "stockout_units", "baseline_ending_stock", "ending_stock", "reorder_qty",
    "days_coverage_baseline", "days_coverage_scenario"];
  const escCsv = (v) => {
    let s = v === null || v === undefined ? "" : String(v);
    if (/^[=+\-@\t\r]/.test(s) && !/^-?\d+(\.\d+)?$/.test(s)) s = "'" + s;
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const lines = [cols.join(",")].concat(rows.map((r) => cols.map((c) => escCsv(r[c])).join(",")));
  const name = ($("scenarioName")?.value || "scenario").replace(/[^a-z0-9_-]+/gi, "-").replace(/^-+|-+$/g, "").toLowerCase() || "scenario";
  downloadFile(`scenario-lab-${name}-${state.scenarioResult.today || "preview"}.csv`,
    new Blob([lines.join("\r\n") + "\r\n"], { type: "text/csv;charset=utf-8" }));
  scenarioLog(`Exported ${rows.length} scenario row(s) CSV.`);
  notice("Scenario projection CSV downloaded.");
}

function ledgerLog(line) {
  const el = $("ledgerLog");
  if (!el) return;
  el.textContent += (el.textContent ? "\n" : "") + line;
}
function ledgerTime(at) {
  const s = String(at || "");
  return s.length >= 16 ? s.slice(0, 16).replace("T", " ") : s;
}
function downloadFile(name, blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function ledgerParams(extra = {}) {
  const p = new URLSearchParams();
  const from = ($("ledgerFrom")?.value || "").trim();
  const to = ($("ledgerTo")?.value || "").trim();
  if (from) p.set("from", from);
  if (to) p.set("to", to);
  const category = $("ledgerCategory")?.value || "";
  if (category) p.set("category", category);
  const source = $("ledgerSource")?.value || "";
  if (source) p.set("source", source);
  const aisle = ($("ledgerAisle")?.value || "").trim();
  if (aisle) p.set("db_slug", aisle);
  const outcome = $("ledgerOutcome")?.value || "";
  if (outcome) p.set("outcome", outcome);
  const search = ($("ledgerSearch")?.value || "").trim();
  if (search) p.set("search", search);
  const limit = Number($("ledgerLimit")?.value || 200) || 200;
  p.set("limit", String(extra.limit ?? limit));
  p.set("offset", String(extra.offset ?? state.ledgerOffset ?? 0));
  return p;
}
function renderLedger() {
  const res = state.ledgerResult;
  if (!res) return;
  const s = res.summary || {};
  const ok = s.by_outcome?.ok || 0, err = s.by_outcome?.error || 0;
  $("ledgerSummary").innerHTML = [
    ["Total filtered", s.total ?? 0], ["Ledger all events", s.ledger_total ?? 0],
    ["OK", ok], ["Error", err], ["Skipped/rejected", (s.by_outcome?.skipped || 0) + (s.by_outcome?.rejected || 0)],
    ["Category groups", Object.keys(s.by_category || {}).length],
    ["Source systems", Object.keys(s.by_source || {}).length],
    ["Qty Δ sum", Number(s.qty_delta_sum || 0)], ["Amount Δ sum", Number(s.amount_delta_sum || 0).toFixed(2)],
    ["Earliest", ledgerTime(s.earliest)], ["Latest", ledgerTime(s.latest)],
    ["Last ingested", ledgerTime(s.last_ingested_at)],
  ].map(([k, v]) => statusCard(k, v)).join("");
  const sourceSel = $("ledgerSource");
  if (sourceSel) {
    const cur = sourceSel.value || "";
    const sources = Object.keys(s.by_source || {}).sort();
    const options = [`<option value="">all</option>`].concat(
      sources.map((x) => `<option value="${esc(x)}" ${cur === x ? "selected" : ""}>${esc(x)} (${s.by_source[x]})</option>`)
    );
    if (cur && !sources.includes(cur)) options.push(`<option value="${esc(cur)}" selected>${esc(cur)} (0)</option>`);
    sourceSel.innerHTML = options.join("");
  }
  const pg = res.pagination || { total: 0, offset: 0, limit: 0, returned: 0, has_more: false };
  state.ledgerOffset = Number(pg.offset || 0);
  const total = Number(pg.total || 0);
  $("ledgerMeta").textContent = `Showing ${pg.returned ? state.ledgerOffset + 1 : 0}–${state.ledgerOffset + Number(pg.returned || 0)} of ${total} filtered event(s)` +
    (s.truncated ? ` · (truncated)` : "") +
    (pg.has_more ? " · more available" : "") + ` · generated ${ledgerTime(res.generated_at)}` +
    ` · filters: ${res.filters?.category || "all"}/${res.filters?.source || "all"}/${res.filters?.db_slug || "all"}/${res.filters?.from || "…"}→${res.filters?.to || "…"}`;
  $("ledgerPageLabel").textContent = `Page offset ${state.ledgerOffset} · limit ${pg.limit}`;
  if ($("ledgerPrevBtn")) $("ledgerPrevBtn").disabled = state.ledgerOffset <= 0;
  if ($("ledgerNextBtn")) $("ledgerNextBtn").disabled = !pg.has_more;
  const entries = res.entries || [];
  const outCls = (o) => o === "error" ? "risk-high" : (o === "rejected" ? "risk-critical" : (o === "skipped" ? "risk-low" : "risk-matched"));
  $("ledgerTableWrap").innerHTML = entries.length ? `<table class="counts-table ledger-table"><thead><tr>
    <th>When</th><th>Category / action</th><th>Source</th><th>Actor</th><th>Aisle</th>
    <th>Entity</th><th>Ref</th><th>Outcome</th><th>Δ Qty</th><th>Δ Amount</th><th>Detail</th>
  </tr></thead><tbody>${entries.map((e) => {
    let extra = "";
    if (e.before !== null && e.before !== undefined || e.after !== null && e.after !== undefined) {
      extra = `<details class="hint"><summary>before / after</summary><pre>${esc(JSON.stringify({ before: e.before, after: e.after }, null, 2))}</pre></details>`;
    }
    const metaKeys = Object.keys(e.metadata || {}).filter((k) => e.metadata[k] !== "" && e.metadata[k] !== null && e.metadata[k] !== undefined);
    if (metaKeys.length) extra += `<details class="hint"><summary>metadata</summary><pre>${esc(JSON.stringify(e.metadata, null, 2))}</pre></details>`;
    const qty = e.qty_delta === null || e.qty_delta === undefined ? "—" : `${e.qty_delta > 0 ? "+" : ""}${Number(e.qty_delta)}`;
    const amt = e.amount_delta === null || e.amount_delta === undefined ? "—" : `${e.amount_delta > 0 ? "+" : ""}${Number(e.amount_delta).toFixed(2)}`;
    return `<tr title="${esc(e.event_key)}">
      <td class="mono">${esc(ledgerTime(e.occurred_at))}<div class="hint">${esc(e.store_day || "")}</div></td>
      <td><span class="mono">${esc(e.category)}</span><div>${esc(e.action)}</div></td>
      <td>${esc(e.source_system || "")}<div class="hint">${esc(e.source_app || "")}</div></td>
      <td>${esc(e.actor || "—")}${e.actor_role ? `<div class="hint">${esc(e.actor_role)}</div>` : ""}</td>
      <td>${esc(e.db_slug || "—")}</td>
      <td class="mono">${esc(e.entity_key || "—")}${e.entity_type ? `<div class="hint">${esc(e.entity_type)}</div>` : ""}</td>
      <td class="mono">${esc(e.reference || "—")}</td>
      <td><span class="status-pill ${outCls(e.outcome)}">${esc(e.outcome)}</span></td>
      <td class="mono">${esc(qty)}</td><td class="mono">${esc(amt)}</td>
      <td>${esc(e.detail || "")}${extra}<div class="hint mono">${esc(e.source_ref || "")}</div></td>
    </tr>`;
  }).join("")}</tbody></table>`
    : `<div class="wrap-more">No ledger entries match the current filters. Use “Sync existing logs” after migration 0027 or wait for new operations.</div>`;
}
async function loadOpsLedger(showNotice = false) {
  if (!auth.requireAuth()) return;
  if (state.ledgerLoading) return;
  state.ledgerLoading = true;
  try {
    const res = await auth.api(`/api/ops-ledger?${ledgerParams().toString()}`);
    state.ledgerResult = res;
    renderLedger();
    const s = res.summary || {};
    ledgerLog(`Loaded ${res.pagination?.returned || 0}/${res.pagination?.total || 0} event(s) · all ledger ${s.ledger_total || 0} · ok ${s.by_outcome?.ok || 0} · error ${s.by_outcome?.error || 0} · latest ${s.latest || "—"}`);
    if (showNotice) notice(`Ops Ledger refreshed: ${res.pagination?.total || 0} matching event(s).`);
  } catch (err) {
    notice(err.message || "Could not load operations ledger.", true);
    ledgerLog(`ERROR loading ledger: ${err.message || err}`);
  } finally {
    state.ledgerLoading = false;
  }
}
async function syncOpsLedger(silent = false) {
  if (!auth.requireAuth()) return;
  try {
    const res = await auth.api("/api/ops-ledger/sync", { method: "POST", body: {} });
    const line = `Synced logs: activity scanned ${res.activity_scanned || 0}, inserted ${res.inserted || 0} ` +
      `(activity ${res.activity_inserted || 0}, price ${res.structured_inserted?.price || 0}, ` +
      `movement ${res.structured_inserted?.movement || 0}, amend ${res.structured_inserted?.amend || 0}, ` +
      `provenance ${res.structured_inserted?.provenance || 0}, workflow ${res.structured_inserted?.workflow || 0}) ` +
      `· ledger total ${res.total || 0}`;
    ledgerLog(line); state.ledgerInitialized = true;
    if (!silent) notice(line.replace(/^Synced logs: /, "Ops Ledger sync: "));
    await loadOpsLedger(silent);
  } catch (err) {
    ledgerLog(`ERROR syncing ledger: ${err.message || err}`);
    if (!silent) notice(err.message || "Ops Ledger sync failed.", true);
    if (state.ledgerResult) renderLedger();
    else ledgerLog(err.message || String(err));
  }
}
async function initOpsLedger() {
  if (state.ledgerResult) { renderLedger(); return; }
  if (state.ledgerInitialized) return;
  state.ledgerInitialized = true;
  await syncOpsLedger(true);
}
async function exportLedgerCsv() {
  if (!auth.requireAuth()) return;
  try {
    const res = await fetch(`/api/ops-ledger?${ledgerParams({ limit: 5000, offset: 0 }).toString()}&format=csv`, {
      credentials: "include",
    });
    if (!res.ok) throw new Error((await res.text()).slice(0, 300) || `HTTP ${res.status}`);
    const name = (res.headers.get("content-disposition") || "").match(/filename="([^"]+)"/)?.[1] || "ops-ledger.csv";
    downloadFile(name, await res.blob());
    ledgerLog(`Exported filtered CSV (${name}).`);
    notice("Ops Ledger CSV downloaded.");
  } catch (err) {
    ledgerLog(`ERROR CSV export: ${err.message || err}`);
    notice(err.message || "Could not export ledger CSV.", true);
  }
}
async function exportLedgerJson() {
  if (!auth.requireAuth()) return;
  try {
    const params = ledgerParams({ limit: 2000, offset: 0 });
    const res = await auth.api(`/api/ops-ledger?${params.toString()}`);
    const blob = new Blob([JSON.stringify(res, null, 2)], { type: "application/json" });
    const name = `ops-ledger-${new Date().toISOString().slice(0, 10)}.json`;
    downloadFile(name, blob);
    ledgerLog(`Exported JSON view (${res.entries?.length || 0} entries).`);
    notice("Ops Ledger JSON downloaded.");
  } catch (err) {
    ledgerLog(`ERROR JSON export: ${err.message || err}`);
    notice(err.message || "Could not export ledger JSON.", true);
  }
}

function dqLog(line) {
  const el = $("dqLog");
  if (!el) return;
  el.textContent += (el.textContent ? "\n" : "") + line;
}
function updateDqButtons() {
  const n = state.dqSelected.size;
  if ($("dqSyncSelectedBtn")) $("dqSyncSelectedBtn").disabled = n === 0;
  if ($("dqDismissSelectedBtn")) $("dqDismissSelectedBtn").disabled = n === 0;
  if ($("dqSyncAllBtn")) $("dqSyncAllBtn").disabled = !(state.dqResult?.findings || []).length;
}
function renderDqInbox() {
  const res = state.dqResult;
  if (!res) { updateDqButtons(); return; }
  const s = res.summary || {};
  $("dqSummary").innerHTML = [
    ["Total findings", s.total ?? 0],
    ["Urgent", s.by_severity?.urgent || 0], ["High", s.by_severity?.high || 0],
    ["Medium", s.by_severity?.medium || 0], ["Low", s.by_severity?.low || 0],
    ["Untasked", s.untasked ?? 0], ["Tasked", s.tasked ?? 0],
    ["Open tasks", s.open_tasks ?? 0], ["Done tasks", s.done_tasks ?? 0],
    ["Dismissed active", s.dismissed ?? 0],
  ].map(([k, v]) => statusCard(k, v)).join("");
  $("dqMeta").textContent = `Generated ${res.generated_at || ""} · showing ${(res.findings || []).length} active finding(s)` +
    (s.truncated ? ` (truncated from ${s.total_before_limit})` : "");
  const kindSel = $("dqKind");
  if (kindSel) {
    const cur = state.dqKind;
    const kinds = Object.keys(s.by_kind || {}).sort();
    kindSel.innerHTML = `<option value="">all</option>` + kinds.map((k) => `<option value="${esc(k)}" ${cur === k ? "selected" : ""}>${esc(k)} (${s.by_kind[k]})</option>`).join("");
    if (cur && !kinds.includes(cur)) state.dqKind = "";
  }
  if ($("dqSeverity")) $("dqSeverity").value = state.dqSeverity || "";
  if ($("dqHideTasked")) $("dqHideTasked").checked = Boolean(state.dqHideTasked);
  let rows = (res.findings || []).slice();
  if (state.dqSeverity) rows = rows.filter((f) => f.severity === state.dqSeverity);
  if (state.dqKind) rows = rows.filter((f) => f.kind === state.dqKind);
  if (state.dqHideTasked) rows = rows.filter((f) => !f.existing_task);
  const shown = rows.slice(0, 400);
  const badge = (f) => {
    if (!f.existing_task) return `<span class="status-pill status-new">new</span>`;
    const t = f.existing_task;
    const cls = t.status === "done" ? "status-matched" : t.status === "blocked" ? "status-conflict" : "status-unchanged";
    return `<span class="status-pill ${cls}">#${esc(t.id)} ${esc(t.status)}${t.assignee_name ? ` · ${esc(t.assignee_name)}` : ""}</span>`;
  };
  const sevClass = (sev) => sev === "urgent" || sev === "high" ? "risk-high" : (sev === "medium" ? "risk-medium" : "risk-low");
  $("dqTableWrap").innerHTML = shown.length ? `<table class="counts-table dq-inbox-table"><thead><tr>
    <th><input type="checkbox" id="dqSelectAll" title="Select all visible"></th>
    <th>Severity</th><th>Kind</th><th>Finding</th><th>Aisle</th><th>Code</th><th>Workflow task</th><th>Source</th>
  </tr></thead><tbody>${shown.map((f) => `<tr>
    <td><input type="checkbox" data-dq-key="${esc(f.key)}" ${state.dqSelected.has(f.key) ? "checked" : ""}></td>
    <td><span class="status-pill ${sevClass(f.severity)}">${esc(f.severity)}</span></td>
    <td class="mono">${esc(f.kind)}</td>
    <td><strong>${esc(f.title)}</strong>${f.detail ? `<div class="hint">${esc(f.detail)}</div>` : ""}${f.suggestion ? `<div class="hint"><em>Suggestion:</em> ${esc(f.suggestion)}</div>` : ""}</td>
    <td>${esc(f.db_slug || "—")}</td><td class="mono">${esc(f.upc || f.item_code || "—")}</td>
    <td>${badge(f)}</td><td>${esc(f.source_system || "")}<div class="hint">${esc(f.source_ref || "")}</div></td>
  </tr>`).join("")}</tbody></table>${rows.length > shown.length ? `<div class="wrap-more">Showing first ${shown.length} of ${rows.length} filtered finding(s).</div>` : ""}`
    : `<div class="wrap-more">${(res.findings || []).length ? "No findings match the current filters." : "No data-quality findings — all clean."}</div>`;
  for (const cb of document.querySelectorAll("input[data-dq-key]")) {
    cb.addEventListener("change", () => {
      const key = cb.getAttribute("data-dq-key") || "";
      if (cb.checked) state.dqSelected.add(key); else state.dqSelected.delete(key);
      updateDqButtons();
    });
  }
  const all = $("dqSelectAll");
  if (all) all.addEventListener("change", () => {
    state.dqSelected.clear();
    if (all.checked) for (const f of shown) state.dqSelected.add(f.key);
    renderDqInbox();
  });
  updateDqButtons();
}
async function loadDqInbox(showNotice = false) {
  if (!auth.requireAuth()) return;
  try {
    const res = await auth.api("/api/data-quality/inbox?limit=600");
    state.dqResult = res;
    state.dqSelected.clear();
    renderDqInbox();
    const s = res.summary || {};
    dqLog(`Findings ${res.generated_at || ""}: total ${s.total || 0}, urgent ${s.by_severity?.urgent || 0}, high ${s.by_severity?.high || 0}, untasked ${s.untasked || 0}, tasked ${s.tasked || 0}, dismissed active ${s.dismissed || 0}.`);
    if (showNotice) notice(`Work Inbox refreshed: ${s.total || 0} finding(s), ${s.untasked || 0} untasked.`);
  } catch (err) {
    notice(err.message || "Could not load data-quality findings.", true);
    dqLog(`ERROR: ${err.message || err}`);
  }
}
async function syncDqInbox(selectedOnly) {
  if (!state.dqResult) { notice("Refresh findings first.", true); return; }
  const keys = selectedOnly ? [...state.dqSelected] : null;
  if (selectedOnly && (!keys || !keys.length)) { notice("Select at least one finding to push.", true); return; }
  const assignee = ($("dqAssignee")?.value || "").trim();
  if (!confirm(`Push ${selectedOnly ? `${keys.length} selected` : "all"} finding(s) into the shared workflow inbox?` +
    (assignee ? `\n\nAssignee: ${assignee}` : "") +
    "\n\nExisting open tasks for the same finding are updated; completed tasks are not reopened.")) return;
  try {
    const res = await auth.api("/api/data-quality/inbox/sync", {
      method: "POST",
      body: { ...(keys ? { keys } : {}), ...(assignee ? { assignee_username: assignee } : {}) },
    });
    dqLog(`Pushed to workflow inbox: selected ${res.selected || 0}, created ${res.created || 0}, updated ${res.updated || 0}, skipped done ${res.skipped_done || 0}, unchanged ${res.skipped_unchanged || 0}, inaccessible ${res.skipped_inaccessible || 0}.`);
    notice(`Work Inbox sync: created ${res.created || 0}, updated ${res.updated || 0} task(s). Open the shared Work Inbox/Tasks in Barcode Inventory or Spoilage Tracker.`);
    await loadDqInbox();
  } catch (err) {
    dqLog(`ERROR: ${err.message || err}`);
    notice(err.message || "Work Inbox sync failed.", true);
  }
}
async function dismissDqSelected() {
  const keys = [...state.dqSelected];
  if (!keys.length) { notice("Select at least one finding to dismiss.", true); return; }
  const reason = ($("dqDismissReason")?.value || "").trim();
  if (!confirm(`Dismiss ${keys.length} finding(s)?\n\nThey will stay hidden from the active inbox while dismissed.`)) return;
  try {
    const res = await auth.api("/api/data-quality/inbox/dismiss", {
      method: "POST", body: { keys, reason },
    });
    dqLog(`Dismissed ${res.dismissed || keys.length} finding(s)${reason ? `: ${reason}` : ""}.`);
    notice(`Dismissed ${res.dismissed || keys.length} finding(s).`);
    await loadDqInbox();
  } catch (err) {
    dqLog(`ERROR: ${err.message || err}`);
    notice(err.message || "Could not dismiss findings.", true);
  }
}

async function previewDailyMovement() {
  const d = state.importData;
  if (!d || d.kind !== "daily_movement") return;
  const scope = [...state.selectedDbs];
  if (!scope.length) { notice("Select at least one database in '2. Databases to match/update (import scope)'.", true); return; }
  if (!canWrite()) { notice("Preview/apply daily movement requires inventory write permission.", true); return; }
  try {
    logLine("Previewing daily movement against cloud inventory…");
    const res = await auth.api("/api/copos/bridge/import/daily-movement/preview", {
      method: "POST",
      body: {
        period_start: d.metadata.from_date, period_end: d.metadata.to_date,
        metadata: d.metadata, totals: d.totals, rows: d.rows,
        source_file: d.fileName, db_slugs: scope,
        add_new_default: $("dailyAddDefault") ? Boolean($("dailyAddDefault").checked) : true,
      },
    });
    state.dailyPreview = res;
    state.dailyDbSlugs = scope;
    const t = res.totals || {};
    const markerCount = res.markers.filter((m) => Number(m.spoiled_units) > 0).length;
    $("dailySummary").innerHTML = [
      ["Rows", t.rows], ["Matched", t.matched], ["Not found", t.not_found],
      ["New items → Default", t.default_new || 0],
      ["Rows to change", t.updates], ["Already applied", t.unchanged],
      ["Qty Sold", t.qty_sold], ["Qty Spoiled", t.qty_spoiled],
      ["Stock sales −", t.stock_sales_units], ["Stock spoilage −", t.stock_spoiled_units],
      ["Units before → after", `${t.stock_units_before} → ${t.stock_units_after}`],
      ["Negative rows", t.negative_rows || 0],
      ["Negative units", t.negative_units || 0],
      ["Spoilage markers", markerCount],
    ].map(([k, v]) => `<div class="summary-card"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join("");
    const scopeLabels = scope.map((s) => state.catalog.databases.find((x) => x.slug === s)?.label || s).join(", ");
    const defaultTxt = (t.default_new || 0)
      ? ` · ${t.default_new} new UPC(s) will be added to Default database for manual sorting` : "";
    $("dailyMeta").textContent = `${t.rows} row(s) · ${res.period_start} → ${res.period_end} · databases: ${scopeLabels} · ${t.updates} inventory row(s) to change · ${t.negative_rows || 0} negative row(s) exposed${defaultTxt} · ${markerCount} spoilage thrown-away marker(s)`;
    if ($("dailyTopWrap")) $("dailyTopWrap").innerHTML = renderMovementTopTable(res.top_products || [], "daily");
    if ($("dailyReconcileWrap")) $("dailyReconcileWrap").innerHTML = renderReconciliationHtml(res.spoilage_reconciliation);
    const shown = res.entries.slice(0, 300);
    $("dailyTableWrap").innerHTML = shown.length ? `<table class="counts-table">
      <thead><tr><th>Code</th><th>Status</th><th>Local product</th><th>Current</th><th>Target</th><th>Sold</th><th>Spoiled</th><th>DB</th></tr></thead>
      <tbody>${shown.map((e) => {
        const status = e.status === "not_found"
          ? (e.default_new
            ? `<span class="status-pill status-conflict">add to Default</span>`
            : `<span class="status-pill status-unchanged">not found</span>`)
          : e.status === "unchanged" ? `<span class="status-pill status-matched">unchanged</span>`
            : `<span class="status-pill status-conflict">update</span>`;
        return `<tr>
          <td class="mono">${esc(e.code)}</td><td>${status}</td>
          <td title="${esc(e.title || e.description || "")}">${e.local ? `${esc(e.local.db)} · ${esc(e.local.upc)} — ${esc(e.title || "")}` : (e.default_new ? "— new Default item" : "—")}</td>
          <td>${e.local ? esc(e.current_qty) : "—"}</td>
          <td>${e.local ? esc(e.target_qty) : "—"}</td>
          <td>${esc(e.sold_units)}</td><td>${esc(e.spoiled_units)}</td>
          <td>${e.local ? esc(e.local.db) : (e.default_new ? "Default (new)" : "—")}</td>
        </tr>`;
      }).join("")}</tbody></table>${res.entries_total > shown.length ? `<div class="wrap-more">Showing first ${shown.length} of ${res.entries_total} rows.</div>` : ""}`
      : `<div class="wrap-more">No daily movement rows.</div>`;
    $("applyDailyBtn").disabled = !canWrite() || (!t.updates && !markerCount && !(t.default_new || 0));
    notice("Daily movement previewed — review and apply; stock, Default additions and spoilage update together.");
    logLine(`Daily movement preview: matched ${t.matched}, not found ${t.not_found}, default new ${t.default_new || 0}, updates ${t.updates}, unchanged ${t.unchanged}, negative ${t.negative_rows || 0}, spoilage markers ${markerCount}.`);
  } catch (err) {
    notice(err.message || "Could not preview daily movement.", true);
    logLine(`ERROR: ${err.message || err}`);
  }
}

async function applyDailyMovement() {
  const d = state.importData;
  if (!d || d.kind !== "daily_movement" || !state.dailyPreview || !canWrite() || state.busy) return;
  if (!confirm(`Apply daily movement ${state.dailyPreview.period_start} → ${state.dailyPreview.period_end}?\n\nThis subtracts Qty Sold + Qty Spoiled from matched inventory rows, adds ${(state.dailyPreview.totals || {}).default_new || 0} new unmatched UPC(s) to the Default database for manual sorting, and records Qty Spoiled as thrown away in Spoilage Tracker. Background snapshot/audit trails are saved.`)) return;
  state.busy = true;
  $("applyDailyBtn").disabled = true;
  const rows = d.rows;
  const markerSet = (state.dailyPreview.markers || []).map((m) => m.upc);
  const addNewDefault = $("dailyAddDefault") ? Boolean($("dailyAddDefault").checked) : true;
  let updated = 0, unchanged = 0, notFound = 0, missing = 0, markers = 0, reconciled = 0, negative = 0, defaultAdded = 0;
  try {
    logLine(`Applying daily movement ${state.dailyPreview.period_start} → ${state.dailyPreview.period_end} in batches…`);
    for (let i = 0; i < rows.length; i += 100) {
      const chunk = rows.slice(i, i + 100);
      const final = i + 100 >= rows.length;
      const res = await auth.api("/api/copos/bridge/import/daily-movement", {
        method: "POST",
        body: {
          period_start: d.metadata.from_date, period_end: d.metadata.to_date,
          metadata: d.metadata, totals: d.totals, source_file: d.fileName,
          rows: chunk, db_slugs: state.dailyDbSlugs || [...state.selectedDbs],
          add_new_default: addNewDefault,
          final, ...(final ? { marker_set: markerSet } : {}),
        },
      });
      updated += res.updated || 0; unchanged += res.unchanged || 0;
      notFound += res.not_found || 0; missing += res.missing_local || 0;
      markers += res.spoilage_markers || 0; reconciled += res.spoilage_reconciled || 0;
      negative += res.negative || 0; defaultAdded += res.default_added || 0;
      logLine(`  ${Math.min(i + 100, rows.length)}/${rows.length} — inventory updated ${updated}, unchanged ${unchanged}, not found ${notFound}, added to Default ${defaultAdded}, negative ${negative}, spoilage markers ${markers}`);
    }
    logLine(`DONE — daily movement applied: inventory updated ${updated}, unchanged ${unchanged}, not found ${notFound}, added to Default ${defaultAdded}, missing local ${missing}, negative ${negative}, spoilage markers changed ${markers}, lots reconciled ${reconciled}.`);
    notice(`Daily movement applied: ${updated} inventory row(s) updated, ${defaultAdded} new item(s) added to Default, ${negative} negative stock row(s) exposed, ${markers} spoilage marker change(s), ${reconciled} lot set(s) reconciled.`);
    state.dailyPreview = null;
    await loadCatalog(true);
  } catch (err) {
    logLine(`ERROR: ${err.message || err}`);
    notice(err.message || "Daily movement apply failed.", true);
  } finally {
    state.busy = false;
    $("applyDailyBtn").disabled = true;
  }
}

function previewCounts() {
  if (!state.importData || state.importData.kind !== "counts") return;
  try {
    const scope = [...state.selectedDbs];
    if (!scope.length) { notice("Select at least one database in '2. Databases to match/update (import scope)'.", true); return; }
    const result = compareCounts(state.importData.rows, state.catalog, { db_slugs: scope });
    state.countsPreview = result;
    state.countsDbSlugs = scope;
    const matched = result.entries.filter((e) => e.matched);
    const variance = matched.filter((e) => e.delta !== 0);
    $("countsSummary").innerHTML = [
      ["Total rows", result.counts.total], ["Matched", result.counts.matched],
      ["Not found", result.counts.not_found], ["Variance rows", variance.length],
    ].map(([k, v]) => `<div class="summary-card"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join("");
    $("countsMeta").textContent = `${state.importData.rows.length} row(s) · month ${state.importData.month || "(current)"} · databases: ${scope.map((s) => state.catalog.databases.find((d) => d.slug === s)?.label || s).join(", ")} · updates matched cloud inventory rows and preserves shelf/back split`;
    const shown = result.entries.slice(0, 300);
    $("countsTableWrap").innerHTML = shown.length ? `<table class="counts-table">
      <thead><tr><th>Code</th><th>Status</th><th>Local product</th><th>Current QOH</th><th>Counted</th><th>Variance</th></tr></thead>
      <tbody>${shown.map((e) => `<tr>
        <td class="mono">${esc(e.code)}</td>
        <td>${e.matched ? (e.delta === 0 ? `<span class="status-pill status-matched">match</span>` : `<span class="status-pill status-conflict">variance</span>`) : `<span class="status-pill status-unchanged">not found</span>`}</td>
        <td title="${esc(e.title || "")}">${e.matched ? `${esc(e.source_db)} · ${esc(e.upc)} — ${esc(e.title || "")}` : "—"}</td>
        <td>${e.matched ? esc(e.current_qty) : "—"}</td>
        <td>${esc(e.counted_qty)}</td>
        <td>${e.matched ? esc(e.delta) : "—"}</td>
      </tr>`).join("")}</tbody></table>${result.entries.length > shown.length ? `<div class="wrap-more">Showing first ${shown.length} of ${result.entries.length} rows.</div>` : ""}`
      : `<div class="wrap-more">No count rows parsed.</div>`;
    $("applyCountsBtn").disabled = !canWrite() || !matched.length;
    if (!canWrite()) notice("Counts compared, but your account is read-only — applying is disabled.", true);
    else notice("Counts compared — review and Apply counts.");
    logLine(`Counts comparison: matched ${result.counts.matched}, not found ${result.counts.not_found}, variance ${variance.length}.`);
  } catch (err) { notice(err.message || "Could not compare counts.", true); }
}

async function applyCounts() {
  if (!state.importData || state.importData.kind !== "counts" || !canWrite() || state.busy) return;
  state.busy = true;
  $("applyCountsBtn").disabled = true;
  let updated = 0, notFound = 0, skipped = 0;
  try {
    const rows = state.importData.rows;
    logLine(`Applying counts for month ${state.importData.month || "(current)"} in batches…`);
    for (let i = 0; i < rows.length; i += 300) {
      const chunk = rows.slice(i, i + 300).map((r) => ({ code: r.code, quantity: r.quantity }));
      const res = await auth.api("/api/copos/bridge/import/counts", {
        method: "POST",
        body: {
          rows: chunk, month: state.importData.month || "",
          db_slugs: state.countsDbSlugs || [...state.selectedDbs],
        },
      });
      updated += res.updated || 0; notFound += res.not_found || 0; skipped += res.skipped || 0;
      logLine(`  ${Math.min(i + 300, rows.length)}/${rows.length} — updated ${updated}, not found ${notFound}`);
    }
    logLine(`DONE — updated ${updated}, not found ${notFound}, skipped ${skipped}.`);
    notice(`Counts applied: updated ${updated}, not found ${notFound}.`);
    await loadCatalog(true);
  } catch (err) {
    logLine(`ERROR: ${err.message || err}`);
    notice(err.message || "Counts import failed.", true);
  } finally {
    state.busy = false;
    $("applyCountsBtn").disabled = true;
  }
}

// ---------------------------------------------------------------------------
// Amend CoPOS DB (cloud COPOS_DB: copos-tracker-db)
// ---------------------------------------------------------------------------
function amendLog(line) {
  const el = $("amendLog");
  if (!el) return;
  el.textContent += (el.textContent ? "\n" : "") + line;
}
function selectedAmendGroups() {
  return [...document.querySelectorAll("#amendGroups input[data-amend-group]")]
    .filter((b) => b.checked).map((b) => b.dataset.amendGroup);
}
function amendSignature() {
  const f = state.amendFile;
  return JSON.stringify({
    name: f?.name || "", size: f?.size || 0, lastModified: f?.lastModified || 0,
    groups: selectedAmendGroups(), allow_new: Boolean($("amendAllowNew")?.checked),
  });
}
function clearAmendPlan(message = "Preview reset — click Preview amendment after changing options.") {
  state.amendPlan = null;
  state.amendSig = null;
  if ($("amendSummary")) $("amendSummary").innerHTML = "";
  if ($("amendWarnings")) $("amendWarnings").innerHTML = "";
  if ($("amendTableWrap")) $("amendTableWrap").innerHTML = "";
  if ($("amendAck")) $("amendAck").checked = false;
  if ($("amendStatus")) $("amendStatus").textContent = message;
  updateAmendApplyBtn();
}
function updateAmendApplyBtn() {
  const btn = $("applyAmendBtn");
  if (!btn) return;
  const plan = state.amendPlan;
  const writable = plan && (plan.counts.update > 0 || (plan.counts.new > 0 && plan.allow_new));
  btn.disabled = !(writable && $("amendAck")?.checked && canWrite() && !state.busy);
}
function renderAmendFileSummary() {
  const kind = state.amendKind;
  const rows = state.amendRows;
  $("amendFileInfo").textContent = state.amendFile
    ? `${state.amendFile.name} · ${AMEND_KIND_LABELS[kind] || kind} · ${rows.length} source row(s)`
    : "No file selected.";
  $("amendFileSummary").innerHTML = state.amendFile ? [
    ["File", state.amendFile.name],
    ["Detected kind", AMEND_KIND_LABELS[kind] || kind],
    ["Source rows", rows.length],
    ["Selected fields", selectedAmendGroups().length ? selectedAmendGroups().join(", ") : "(none)"],
  ].map(([k, v]) => `<div class="summary-card"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join("") : "";
  const note = rows.length
    ? "Only non-empty values present in this file are proposed as changes; nothing has been written yet. Click Preview amendment."
    : "No usable amend rows were found in this file.";
  $("amendFileNote").textContent = note;
}
async function loadAmendFile(file) {
  state.amendFile = null;
  state.amendKind = "";
  state.amendRows = [];
  state.amendPlan = null;
  state.amendSig = null;
  $("amendSummary").innerHTML = "";
  $("amendWarnings").innerHTML = "";
  $("amendTableWrap").innerHTML = "";
  $("amendAck").checked = false;
  $("amendFileInfo").textContent = `Reading ${file.name}…`;
  $("amendFileSummary").innerHTML = "";
  $("amendFileNote").textContent = "";
  amendLog(`Reading ${file.name}…`);
  try {
    const low = file.name.toLowerCase();
    let kind = "";
    let rawRows = [];
    if (low.endsWith(".xlsx") || low.endsWith(".xlsm")) {
      const parsed = await parseCoposItemXlsx(await file.arrayBuffer());
      kind = "items";
      rawRows = parsed.rows;
      amendLog(`XLSX parsed: ${parsed.rows.length} item row(s), sheet ${parsed.meta.sheet}; partial details will be shown in the preview.`);
    } else {
      const text = await file.text();
      kind = detectTextKind(file.name, text);
      if (!SUPPORTED_AMEND_KINDS.includes(kind)) {
        throw new Error(`Unsupported CoPOS amend file kind '${kind}'. Supported: CoPOS 4.1 .xlsx or ITEMS###.TXT, IPTMP###.TXT pricing, movement report, SA######.TXT sale file.`);
      }
      if (kind === "items") rawRows = parseTableText(text, ITEM_COLUMNS);
      else if (kind === "pricing") rawRows = parsePricingText(text);
      else if (kind === "movement") rawRows = parseMovementText(text);
      else if (kind === "sale_file") rawRows = parseSaleFileText(text);
      amendLog(`Detected file kind: ${kind} (${rawRows.length} raw row(s)).`);
    }
    let rows = amendSourceRows(kind, rawRows);
    const byCode = new Map();
    let merged = 0;
    for (const r of rows) {
      if (byCode.has(r.code)) {
        merged += 1;
        Object.assign(byCode.get(r.code).fields, r.fields);
      } else {
        byCode.set(r.code, { code: r.code, fields: { ...r.fields } });
      }
    }
    rows = [...byCode.values()];
    if (!rows.length) throw new Error("No usable amend rows found in file.");
    if (merged) amendLog(`Merged ${merged} duplicate source code row(s) (later values win).`);
    state.amendFile = file;
    state.amendKind = kind;
    state.amendRows = rows;
    state.amendSig = null;
    state.amendPlan = null;
    renderAmendFileSummary();
    amendLog(`Ready: ${rows.length} source item row(s) — Preview amendment to see permanent CoPOS changes.`);
    notice(`File parsed: ${rows.length} amend row(s). Nothing written yet — preview first.`);
  } catch (err) {
    amendLog(`ERROR: ${err.message || err}`);
    $("amendFileInfo").textContent = `${file.name} · ${err.message || err}`;
    notice(err.message || "Could not read amend file.", true);
  }
  updateAmendApplyBtn();
}
function renderAmendPlan(plan) {
  const c = plan.counts;
  $("amendSummary").innerHTML = [
    ["Source rows", c.source_rows], ["Will update", c.update],
    ["Unchanged", c.unchanged], ["New items", c.new],
    ["Not found", c.unknown], ["Field changes", c.changed_fields],
  ].map(([k, v]) => `<div class="summary-card"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join("");
  const warnings = [];
  if (c.update) warnings.push(`<div class="warn-item">WARN: ${c.update} existing CoPOS item(s) will be permanently amended (${c.changed_fields} field change(s)). An automatic cloud backup is saved before the first write.</div>`);
  if (c.new) warnings.push(`<div class="warn-item">WARN: ${c.new} new item code(s) are not in the CoPOS database — ${plan.allow_new ? "they will be inserted after confirmation" : "skipped unless 'Allow creating new items' is checked"}.</div>`);
  if (c.unknown) warnings.push(`<div class="warn-item">WARN: ${c.unknown} source code(s) did not match a CoPOS item and will be skipped.</div>`);
  if (c.unchanged) warnings.push(`<div class="note-item">NOTE: ${c.unchanged} matched item(s) already match the selected file values (no changes).</div>`);
  if (!c.update && !(c.new && plan.allow_new)) warnings.push(`<div class="note-item">NOTE: no CoPOS writes are needed for the selected options.</div>`);
  $("amendWarnings").innerHTML = warnings.join("");
  const entries = plan.entries || [];
  const shown = entries.slice(0, 300);
  const changesText = (e) => {
    if ((e.changes || []).length) {
      return e.changes.map((ch) => `${ch.field}: ${ch.old === null || ch.old === undefined || ch.old === "" ? "∅" : String(ch.old)} → ${String(ch.new)}`).join("; ");
    }
    return e.warning || "";
  };
  $("amendTableWrap").innerHTML = shown.length ? `<table class="amend-table">
    <thead><tr><th>Status</th><th>Source code</th><th>CoPOS code</th><th>Description</th><th>Permanent changes (old → new)</th></tr></thead>
    <tbody>${shown.map((e) => `<tr class="row-${e.status}">
      <td><span class="status-pill status-${e.status}">${e.status}</span></td>
      <td class="mono">${esc(e.source_code || "")}</td>
      <td class="mono">${esc(e.target_code || "—")}</td>
      <td title="${esc(e.description || "")}">${esc(e.description || "")}</td>
      <td title="${esc(changesText(e))}">${esc(changesText(e)) || "—"}</td>
    </tr>`).join("")}</tbody></table>${entries.length > shown.length ? `<div class="wrap-more">Preview shows first ${shown.length} of ${entries.length} entries; Apply processes all rows in batches.</div>` : ""}`
    : `<div class="wrap-more">No entries — no usable item codes matched.</div>`;
  $("amendStatus").textContent = `${AMEND_KIND_LABELS[plan.kind] || plan.kind} · ${c.source_rows} row(s) · ${c.update} update · ${c.unchanged} unchanged · ${c.new} new · ${c.unknown} not found`;
  updateAmendApplyBtn();
}
async function previewAmend() {
  if (!state.amendFile || !state.amendRows.length || state.busy) {
    notice("Choose a supported CoPOS export file first.", true);
    return;
  }
  const groups = selectedAmendGroups();
  if (!groups.length) { notice("Select at least one amend field group.", true); return; }
  const allowNew = Boolean($("amendAllowNew")?.checked);
  state.busy = true;
  $("previewAmendBtn").disabled = true;
  $("applyAmendBtn").disabled = true;
  $("amendAck").checked = false;
  $("amendSummary").innerHTML = "";
  $("amendWarnings").innerHTML = "";
  $("amendTableWrap").innerHTML = "";
  const allEntries = [];
  const totals = { source_rows: 0, update: 0, unchanged: 0, new: 0, unknown: 0, errors: 0, changed_fields: 0 };
  try {
    const rows = state.amendRows;
    amendLog(`Previewing ${rows.length} row(s) against the cloud CoPOS database in batches of 500…`);
    const seenSources = new Set();
    for (let i = 0; i < rows.length; i += 500) {
      const chunk = rows.slice(i, i + 500);
      const res = await auth.api("/api/copos/bridge/amend/preview", {
        method: "POST",
        body: { kind: state.amendKind, rows: chunk, groups, allow_new: allowNew },
      });
      for (const e of res.entries || []) {
        if (seenSources.has(e.source_code) && ["update", "new"].includes(e.status)) {
          amendLog(`NOTE: duplicate source code ${e.source_code} across batches — later entry applies last.`);
        }
        seenSources.add(e.source_code);
        allEntries.push(e);
      }
      for (const k of Object.keys(totals)) {
        if (k === "source_rows") totals.source_rows += Number(res.counts?.[k] || 0);
        else totals[k] += Number(res.counts?.[k] || 0);
      }
      amendLog(`  previewed ${Math.min(i + 500, rows.length)}/${rows.length} — ${totals.update} update(s), ${totals.unchanged} unchanged, ${totals.new} new, ${totals.unknown} not found`);
    }
    const plan = {
      kind: state.amendKind, groups, allow_new: allowNew,
      source_file: state.amendFile.name, entries: allEntries, counts: totals,
    };
    state.amendPlan = plan;
    state.amendSig = amendSignature();
    renderAmendPlan(plan);
    amendLog(`Preview ready: ${totals.update} item(s) to update, ${totals.new} new, ${totals.unchanged} unchanged, ${totals.unknown} not found. Nothing has been written.`);
    if (!totals.update && !(totals.new && allowNew)) notice("Preview ready — no CoPOS writes are needed for these options.");
    else notice("Preview ready — review the permanent changes, tick the acknowledgement, then Apply.");
  } catch (err) {
    amendLog(`ERROR: ${err.message || err}`);
    notice(err.message || "Amend preview failed.", true);
  } finally {
    state.busy = false;
    $("previewAmendBtn").disabled = false;
    updateAmendApplyBtn();
  }
}
async function applyAmend() {
  if (!state.amendPlan || state.busy || !canWrite()) return;
  if (!$("amendAck")?.checked) {
    notice("Tick the acknowledgement checkbox after reviewing the preview before applying.", true);
    return;
  }
  if (state.amendSig !== amendSignature()) {
    notice("Options or file changed since preview — run Preview amendment again.", true);
    clearAmendPlan();
    return;
  }
  const plan = state.amendPlan;
  const updateEntries = plan.entries.filter((e) => e.status === "update");
  const newEntries = plan.allow_new ? plan.entries.filter((e) => e.status === "new") : [];
  if (!updateEntries.length && !newEntries.length) {
    notice("Nothing to apply — no CoPOS changes needed.", true);
    return;
  }
  const msg = `PERMANENTLY amend the cloud CoPOS database?\n\n` +
    `Updates: ${updateEntries.length} existing item(s) (${plan.counts.changed_fields} field change(s))\n` +
    `New items: ${newEntries.length}\n` +
    `Skipped/not found: ${plan.counts.unknown}\n\n` +
    `This writes directly to ${state.amendFile?.name || "the CoPOS export"} figures in copos-tracker-db.\n` +
    `An automatic cloud backup of every affected row is saved before the first write; ` +
    `admins can restore it from the Backups list.\n\nContinue?`;
  if (!window.confirm(msg)) {
    amendLog("Amendment cancelled — no changes written.");
    notice("Amendment cancelled — CoPOS database untouched.");
    return;
  }
  state.busy = true;
  $("applyAmendBtn").disabled = true;
  $("previewAmendBtn").disabled = true;
  let backupId = "";
  let updated = 0, added = 0, unchanged = 0, skipped = 0;
  try {
    const backup = await auth.api("/api/copos/bridge/amend/backup", {
      method: "POST",
      body: {
        kind: plan.kind, source_file: state.amendFile?.name || "", groups: plan.groups,
        update_codes: updateEntries.map((e) => e.target_code),
        create_codes: newEntries.map((e) => e.target_code),
      },
    });
    backupId = backup.backup_id;
    amendLog(`Automatic cloud backup saved: ${backupId} (${backup.row_count} row(s): ${backup.update_count} update, ${backup.create_count} new).`);
    const bySource = new Map();
    for (const e of plan.entries) {
      if (e.status === "update" || (e.status === "new" && plan.allow_new)) bySource.set(e.source_code, e);
    }
    const writableRows = state.amendRows.filter((r) => bySource.has(r.code));
    amendLog(`Applying ${writableRows.length} row(s) in batches of 500…`);
    for (let i = 0; i < writableRows.length; i += 500) {
      const chunk = writableRows.slice(i, i + 500);
      const expected = chunk.map((r) => {
        const e = bySource.get(r.code);
        return {
          source_code: r.code, status: e.status, target_code: e.target_code,
          base_rev: e.base_rev ?? null,
        };
      });
      const res = await auth.api("/api/copos/bridge/amend/apply", {
        method: "POST",
        body: {
          backup_id: backupId, kind: plan.kind, rows: chunk, groups: plan.groups,
          allow_new: plan.allow_new, expected,
        },
      });
      updated += Number(res.updated || 0);
      added += Number(res.added || 0);
      unchanged += Number(res.unchanged || 0);
      skipped += Number(res.skipped || 0);
      amendLog(`  applied ${Math.min(i + 500, writableRows.length)}/${writableRows.length} — updated ${updated}, added ${added}`);
    }
    await auth.api("/api/copos/bridge/amend/finalize", {
      method: "POST",
      body: {
        backup_id: backupId,
        summary: {
          updated, added, unchanged, skipped,
          source_file: state.amendFile?.name || "", kind: plan.kind,
          groups: plan.groups, updated_at: new Date().toISOString(),
        },
      },
    });
    amendLog(`DONE — CoPOS database amended: updated ${updated}, added ${added}, unchanged ${unchanged}, skipped ${skipped}. Backup ${backupId}.`);
    notice(`CoPOS database amended: updated ${updated}, added ${added}. Backup saved: ${backupId}`);
    state.amendPlan = null;
    state.amendSig = null;
    $("amendSummary").innerHTML = "";
    $("amendWarnings").innerHTML = "";
    $("amendTableWrap").innerHTML = "";
    $("amendAck").checked = false;
    $("amendStatus").textContent = `Applied: ${updated} updated · ${added} added · backup ${backupId}`;
    await loadAmendBackups();
  } catch (err) {
    amendLog(`ERROR: ${err.message || err}`);
    if (backupId) {
      amendLog(`Backup ${backupId} was kept — you can restore it from the Backups list if needed.`);
      notice(`${err.message || "Amend failed"} — backup ${backupId} kept.`, true);
      await loadAmendBackups().catch(() => {});
    } else {
      notice(err.message || "Amend failed before any backup was created; CoPOS database untouched.", true);
    }
  } finally {
    state.busy = false;
    $("previewAmendBtn").disabled = false;
    updateAmendApplyBtn();
  }
}
async function loadAmendBackups() {
  const wrap = $("amendBackupsWrap");
  if (!wrap || !auth) return;
  const res = await auth.api("/api/copos/bridge/amend/backups");
  const backups = res.backups || [];
  if (!backups.length) {
    wrap.innerHTML = `<div class="wrap-more">No CoPOS amendment backups yet. The first Apply will create one automatically.</div>`;
    return;
  }
  const card = (s) => {
    const v = s?.summary || {};
    const bits = [];
    if (v.updated !== undefined) bits.push(`updated ${v.updated}`);
    if (v.added !== undefined) bits.push(`added ${v.added}`);
    if (v.restore_of) bits.push(`restore of ${v.restore_of}`);
    return bits.join(", ");
  };
  wrap.innerHTML = `<table class="amend-table">
    <thead><tr><th>Created</th><th>Backup ID</th><th>Kind</th><th>Source file</th><th>Status</th><th>Rows / update / new</th><th>Summary</th><th>Action</th></tr></thead>
    <tbody>${backups.map((b) => {
      const canRestore = isAdmin() && b.event === "amend" && b.status !== "restored";
      const statusCls = b.status === "restored" ? "status-restored" : (b.status === "applied" ? "status-applied" : "status-pending");
      return `<tr>
        <td>${esc(b.created_at || "")}</td>
        <td class="mono">${esc(b.id || "")}</td>
        <td>${esc(b.kind || "")}${b.event === "pre-restore" ? " (safety)" : ""}</td>
        <td title="${esc(b.source_file || "")}">${esc(b.source_file || "—")}</td>
        <td><span class="status-pill ${statusCls}">${esc(b.status || "")}</span></td>
        <td>${esc(b.row_count || 0)} / ${esc(b.update_count || 0)} / ${esc(b.create_count || 0)}</td>
        <td title="${esc(card(b))}">${esc(card(b) || "—")}</td>
        <td class="backup-actions">${canRestore
          ? `<button class="btn small" type="button" data-restore-backup="${esc(b.id)}">Restore…</button>`
          : (b.event === "amend" && b.status !== "restored" && !isAdmin() ? "admin only" : "—")}</td>
      </tr>`;
    }).join("")}</tbody></table>`;
}
async function restoreAmendBackup(backupId) {
  if (!backupId || state.busy) return;
  if (!isAdmin()) { notice("Admin permission is required to restore a CoPOS backup.", true); return; }
  const msg = `Restore CoPOS backup ${backupId}?\n\n` +
    "This overwrites the affected current CoPOS item rows with the values saved before that amendment " +
    "(and removes items created by it). A fresh pre-restore safety backup is created first.\n\nContinue?";
  if (!window.confirm(msg)) return;
  state.busy = true;
  try {
    amendLog(`Restoring CoPOS backup ${backupId}…`);
    const res = await auth.api("/api/copos/bridge/amend/restore", {
      method: "POST", body: { backup_id: backupId },
    });
    amendLog(`Restored backup ${backupId}: ${res.restored_rows} row(s) restored, ${res.removed_rows} created row(s) removed; safety backup ${res.safety_backup_id}.`);
    notice(`CoPOS backup restored: ${res.restored_rows} row(s); safety backup ${res.safety_backup_id}.`);
    clearAmendPlan("Backup restored — click Preview amendment to plan again.");
    await loadAmendBackups();
  } catch (err) {
    amendLog(`ERROR restoring backup: ${err.message || err}`);
    notice(err.message || "Restore failed.", true);
  } finally {
    state.busy = false;
    updateAmendApplyBtn();
  }
}

// ---------------------------------------------------------------------------
// Boot / events
// ---------------------------------------------------------------------------
let eventsBound = false;
let refreshStarted = false;

function bindEventsOnce() {
  if (eventsBound) return;
  eventsBound = true;
  $("tabExport").addEventListener("click", () => setTab("export"));
  $("tabImport").addEventListener("click", () => setTab("import"));
  $("tabDailyClose").addEventListener("click", () => setTab("dailyclose"));
  $("tabSellBy").addEventListener("click", () => setTab("sellby"));
  $("tabCounts").addEventListener("click", () => setTab("counts"));
  $("tabPriceSync").addEventListener("click", () => setTab("pricesync"));
  $("tabRegistry").addEventListener("click", () => setTab("registry"));
  $("tabDqInbox").addEventListener("click", () => setTab("dqinbox"));
  $("tabOpsLedger").addEventListener("click", () => setTab("opsledger"));
  $("tabScenarioLab").addEventListener("click", () => setTab("scenariolab"));
  $("tabReplenish").addEventListener("click", () => setTab("replenish"));
  if ($("tabAnalytics")) $("tabAnalytics").addEventListener("click", () => setTab("analytics"));
  $("tabAmend").addEventListener("click", () => setTab("amend"));
  $("refreshCatalogBtn").addEventListener("click", async () => {
    try { await loadCatalog(); notice("Catalog refreshed."); } catch (err) { notice(err.message, true); }
  });
  $("editMappingBtn").addEventListener("click", () => {
    const category = state.selectedMappingCategory;
    if (!category) { notice("Select a category row in the mapping table to edit it.", true); return; }
    const input = document.querySelector(`#mapBody tr[data-cat="${CSS.escape(category)}"] input[data-field="code"]`);
    if (!input) { notice("Category row not editable.", true); return; }
    input.focus();
    input.select();
    notice(`Editing mapping for ${category} — code/description/dept/food/rw/margin cells are editable inline.`);
  });
  $("autoMapNewBtn").addEventListener("click", async () => {
    const entries = mergedMappingEntries();
    let added = 0;
    if (!state.mapping.categories) state.mapping.categories = {};
    for (const [name, entry] of entries) {
      if (!state.mapping.categories[name]) {
        state.mapping.categories[name] = {
          code: entry.code, description: entry.description, department: entry.department,
          food: entry.food, random_weight: entry.random_weight, margin: entry.margin,
        };
        added += 1;
      }
    }
    saveMapping();
    renderMappingTable();
    if (registryReady()) {
      const res = await registryWrite("import", { registry: { categories: state.mapping.categories }, mode: "merge" });
      if (res) notice(`Auto-mapped ${added} new categories; saved to shared registry.`);
    } else {
      invalidateExport();
      notice(`Auto-mapped ${added} new categories; saved locally (registry unavailable).`);
    }
  });
  $("autoMapBtn").addEventListener("click", () => {
    state.mapping = { ...(registryReady() ? registryToMapping(state.registry) : {}), categories: {} };
    saveMapping();
    renderMappingTable();
    invalidateExport();
    notice("Local mapping view reset to deterministic auto codes — shared registry entries remain; remove them in the Registry tab.");
  });
  $("registryRefreshBtn").addEventListener("click", () => loadSharedRegistry(true));
  $("migrateBrowserMappingBtn").addEventListener("click", async () => {
    const legacy = state.legacyBrowserMapping?.categories || {};
    if (!Object.keys(legacy).length) { notice("No legacy browser mapping categories found in this browser.", true); return; }
    const res = await registryWrite("import", { registry: { categories: legacy }, mode: "merge" });
    if (res) {
      state.legacyBrowserMapping = { categories: {} };
      try { localStorage.removeItem(MAPPING_KEY); } catch (_) {}
      notice(`Migrated ${Object.keys(legacy).length} browser mapping categor(ies) into the shared registry.`);
    }
  });
  $("registryExportBtn").addEventListener("click", () => {
    if (!state.registry) { notice("Registry not loaded yet.", true); return; }
    const payload = { version: 1, defaults: state.registry.defaults, categories: state.registry.categories,
      locations: state.registry.locations, plu_aliases: state.registry.plu_aliases,
      field_provenance: state.registry.field_provenance };
    saveTextFile("mapping-registry.json", JSON.stringify(payload, null, 2), "application/json");
    notice("Downloaded mapping-registry.json.");
  });
  $("registryImportFile").addEventListener("change", async (ev) => {
    const f = ev.target.files?.[0];
    if (!f) return;
    try {
      const text = await f.text();
      const parsed = JSON.parse(text);
      const res = await registryWrite("import", { registry: parsed, mode: "merge" });
      if (res) notice(`Imported registry JSON from ${f.name}.`);
    } catch (err) { notice(err.message || "Invalid registry JSON file.", true); }
    finally { ev.target.value = ""; }
  });
  $("addLocationBtn").addEventListener("click", async () => {
    const slug = ($("locSlug")?.value || "").trim();
    if (!slug) { notice("Location db_slug is required.", true); return; }
    const res = await registryWrite("location", {
      db_slug: slug, db_label: $("locLabel")?.value || "", copos_department: $("locDept")?.value || "1",
      copos_location: $("locLocation")?.value || "", note: $("locNote")?.value || "", active: 1,
    });
    if (res) notice(`Saved location mapping for ${slug}.`);
  });
  $("addAliasBtn").addEventListener("click", async () => {
    const canonical = ($("aliasCanonical")?.value || "").trim();
    const alias = ($("aliasCode")?.value || "").trim();
    if (!canonical || !alias) { notice("Canonical key and alias code are required.", true); return; }
    const res = await registryWrite("alias", {
      canonical_key: canonical, alias_code: alias, alias_kind: $("aliasKind")?.value || "plu",
      label: $("aliasLabel")?.value || "", note: $("aliasNote")?.value || "", active: 1,
    });
    if (res) notice(`Saved PLU alias ${canonical} ↔ ${alias}.`);
  });
  $("addProvenanceBtn").addEventListener("click", async () => {
    const key = ($("provKey")?.value || "").trim();
    const field = ($("provField")?.value || "").trim();
    const source = ($("provSource")?.value || "").trim();
    if (!key || !field || !source) { notice("Entity key, field and source system are required.", true); return; }
    const res = await registryWrite("provenance", {
      entity_type: $("provType")?.value || "product", entity_key: key, field_name: field,
      value: $("provValue")?.value || "", source_system: source, source_ref: $("provRef")?.value || "",
      confidence: 1.0,
    });
    if (res) notice(`Saved provenance for ${key}.${field}.`);
  });
  $("provFilter").addEventListener("input", () => {
    state.registryFilter = $("provFilter").value || "";
    renderRegistry();
  });
  $("dqRefreshBtn").addEventListener("click", () => loadDqInbox(true));
  $("dqSyncAllBtn").addEventListener("click", () => syncDqInbox(false));
  $("dqSyncSelectedBtn").addEventListener("click", () => syncDqInbox(true));
  $("dqDismissSelectedBtn").addEventListener("click", dismissDqSelected);
  $("dqSeverity").addEventListener("change", () => { state.dqSeverity = $("dqSeverity").value || ""; renderDqInbox(); });
  $("dqKind").addEventListener("change", () => { state.dqKind = $("dqKind").value || ""; renderDqInbox(); });
  $("dqHideTasked").addEventListener("change", () => { state.dqHideTasked = Boolean($("dqHideTasked").checked); renderDqInbox(); });
  $("ledgerSyncBtn").addEventListener("click", () => syncOpsLedger(false));
  $("ledgerRefreshBtn").addEventListener("click", () => loadOpsLedger(true));
  $("ledgerExportCsvBtn").addEventListener("click", exportLedgerCsv);
  $("ledgerExportJsonBtn").addEventListener("click", exportLedgerJson);
  for (const id of ["ledgerFrom", "ledgerTo", "ledgerCategory", "ledgerSource", "ledgerOutcome", "ledgerLimit"]) {
    $(id).addEventListener("change", () => { state.ledgerOffset = 0; loadOpsLedger(); });
  }
  let ledgerSearchTimer = null;
  $("ledgerSearch").addEventListener("input", () => {
    clearTimeout(ledgerSearchTimer);
    ledgerSearchTimer = setTimeout(() => { state.ledgerOffset = 0; loadOpsLedger(); }, 350);
  });
  $("ledgerAisle").addEventListener("change", () => { state.ledgerOffset = 0; loadOpsLedger(); });
  $("ledgerPrevBtn").addEventListener("click", () => {
    const limit = Number(state.ledgerResult?.pagination?.limit || 200);
    state.ledgerOffset = Math.max(0, state.ledgerOffset - limit);
    loadOpsLedger();
  });
  $("ledgerNextBtn").addEventListener("click", () => {
    const limit = Number(state.ledgerResult?.pagination?.limit || 200);
    if (state.ledgerResult?.pagination?.has_more) { state.ledgerOffset += limit; loadOpsLedger(); }
  });
  $("scenarioRefreshBtn").addEventListener("click", () => loadScenarioMeta(true));
  $("scenarioPreviewBtn").addEventListener("click", previewScenario);
  $("scenarioSaveBtn").addEventListener("click", saveScenario);
  $("scenarioExportJsonBtn").addEventListener("click", exportScenarioJson);
  $("scenarioExportCsvBtn").addEventListener("click", exportScenarioCsv);
  $("scenarioRunsWrap").addEventListener("click", (ev) => {
    const loadBtn = ev.target.closest("[data-sc-load]");
    if (loadBtn) { loadSavedScenario(loadBtn.getAttribute("data-sc-load")); return; }
    const delBtn = ev.target.closest("[data-sc-delete]");
    if (delBtn) deleteSavedScenario(delBtn.getAttribute("data-sc-delete"));
  });
  $("replenishRefreshBtn").addEventListener("click", () => refreshReplenishment(true));
  $("replenishExportCsvBtn").addEventListener("click", exportReplenishmentCsv);
  $("replenishExportJsonBtn").addEventListener("click", exportReplenishmentJson);
  for (const id of ["replenishLeadDays", "replenishSafetyDays", "replenishParDays", "replenishFallbackPar",
    "replenishFallbackFloor", "replenishCategory", "replenishVendor", "replenishAisles", "replenishStatus"]) {
    $(id).addEventListener("change", () => {
      if (id === "replenishStatus") renderReplenishment();
      else refreshReplenishment(false);
    });
  }
  $("replenishHideNoOrder").addEventListener("change", renderReplenishment);
  if ($("analyticsRefreshBtn")) $("analyticsRefreshBtn").addEventListener("click", () => refreshAnalytics(true));
  if ($("analyticsExportJsonBtn")) $("analyticsExportJsonBtn").addEventListener("click", exportAnalyticsJson);
  if ($("analyticsDailyCsvBtn")) $("analyticsDailyCsvBtn").addEventListener("click", exportAnalyticsDailyCsv);
  if ($("analyticsTopCsvBtn")) $("analyticsTopCsvBtn").addEventListener("click", exportAnalyticsTopCsv);
  for (const id of ["analyticsDays", "analyticsCategory", "analyticsVendor", "analyticsAisles"]) {
    const el = $(id);
    if (el) el.addEventListener("change", () => refreshAnalytics(false));
  }
  $("generateBtn").addEventListener("click", generateExport);
  $("downloadZipBtn").addEventListener("click", downloadZip);
  $("prefixInput").addEventListener("change", invalidateExport);
  $("writePricing").addEventListener("change", invalidateExport);
  $("importFile").addEventListener("change", (ev) => {
    const f = ev.target.files?.[0];
    if (f) {
      handleImportFile(f).finally(() => { ev.target.value = ""; });
    }
  });
  $("importDbAllBtn").addEventListener("click", () => {
    for (const d of state.catalog?.databases || []) state.selectedDbs.add(d.slug);
    renderDbPicker(); renderTargetSelect(); invalidateExport(); clearPlan();
  });
  $("importDbNoneBtn").addEventListener("click", () => {
    state.selectedDbs.clear();
    renderDbPicker(); renderTargetSelect(); invalidateExport(); clearPlan();
    notice("All databases deselected in Counts & export scope. Item imports still use the single Target database below.");
  });
  $("fieldsAllBtn").addEventListener("click", () => setFieldChecks("all"));
  $("fieldsVendorsBtn").addEventListener("click", () => setFieldChecks(["vendor"]));
  $("fieldsCostsBtn").addEventListener("click", () => setFieldChecks(["cost"]));
  $("fieldsPricesBtn").addEventListener("click", () => setFieldChecks(["price"]));
  for (const el of document.querySelectorAll("#fieldChecks input[data-field], #optOverwrite, #optOverwriteQty, #optCreateNew, #newTargetInput")) {
    el.addEventListener("change", () => clearPlan());
  }
  $("previewPlanBtn").addEventListener("click", previewPlan);
  $("applyPlanBtn").addEventListener("click", applyPlan);
  $("previewCountsBtn").addEventListener("click", previewCounts);
  $("applyCountsBtn").addEventListener("click", applyCounts);
  if ($("previewDailyBtn")) $("previewDailyBtn").addEventListener("click", previewDailyMovement);
  if ($("applyDailyBtn")) $("applyDailyBtn").addEventListener("click", applyDailyMovement);
  if ($("previewDailyCloseBtn")) $("previewDailyCloseBtn").addEventListener("click", previewDailyClose);
  if ($("applyDailyCloseBtn")) $("applyDailyCloseBtn").addEventListener("click", applyDailyClose);
  if ($("dailyCloseHistoryBtn")) $("dailyCloseHistoryBtn").addEventListener("click", () => loadDailyCloseHistory().catch((err) => notice(err.message || "Could not load history.", true)));
  if ($("dailyCloseAddDefault")) $("dailyCloseAddDefault").addEventListener("change", () => {
    state.dailyClosePreview = null;
    if ($("applyDailyCloseBtn")) $("applyDailyCloseBtn").disabled = true;
    if ($("dailyCloseMeta")) $("dailyCloseMeta").textContent = "Add new UPCs to Default changed — Preview daily close again.";
  });
  for (const id of ["dailyCloseFrom", "dailyCloseTo"]) {
    if ($(id)) $(id).addEventListener("change", () => {
      state.dailyClosePreview = null;
      if ($("applyDailyCloseBtn")) $("applyDailyCloseBtn").disabled = true;
    });
  }
  if ($("refreshSellByBtn")) $("refreshSellByBtn").addEventListener("click", refreshSellByRisk);
  if ($("countSourceBtn")) $("countSourceBtn").addEventListener("click", loadCountSource);
  if ($("countFileInput")) $("countFileInput").addEventListener("change", () => handleCountFile($("countFileInput").files?.[0]));
  if ($("previewCountReconcileBtn")) $("previewCountReconcileBtn").addEventListener("click", previewCountReconcile);
  if ($("applyCountReconcileBtn")) $("applyCountReconcileBtn").addEventListener("click", applyCountReconcile);
  if ($("exportCountsBtn")) $("exportCountsBtn").addEventListener("click", exportCounts);
  if ($("refreshPriceSyncBtn")) $("refreshPriceSyncBtn").addEventListener("click", refreshPriceSync);
  if ($("priceBatchBtn")) $("priceBatchBtn").addEventListener("click", createPriceBatchFromSync);
  if ($("priceExportBtn")) $("priceExportBtn").addEventListener("click", downloadPricePushFile);
  if ($("dailyAddDefault")) $("dailyAddDefault").addEventListener("change", () => {
    state.dailyPreview = null;
    if ($("applyDailyBtn")) $("applyDailyBtn").disabled = true;
    if ($("dailyMeta")) $("dailyMeta").textContent = "Add new UPCs to Default changed — Preview daily movement again.";
  });
  $("amendFile").addEventListener("change", (ev) => {
    const f = ev.target.files?.[0];
    if (f) {
      loadAmendFile(f).finally(() => { ev.target.value = ""; });
    }
  });
  for (const el of document.querySelectorAll("#amendGroups input[data-amend-group], #amendAllowNew")) {
    el.addEventListener("change", () => {
      if (state.amendFile) renderAmendFileSummary();
      clearAmendPlan();
    });
  }
  $("amendAck").addEventListener("change", updateAmendApplyBtn);
  $("previewAmendBtn").addEventListener("click", previewAmend);
  $("applyAmendBtn").addEventListener("click", applyAmend);
  $("amendBackupsRefreshBtn").addEventListener("click", () => loadAmendBackups().catch((err) => notice(err.message || "Could not load backups.", true)));
  $("amendBackupsWrap").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-restore-backup]");
    if (btn) restoreAmendBackup(btn.dataset.restoreBackup);
  });
}

async function boot(session) {
  state.session = session;
  state.legacyBrowserMapping = loadLegacyMapping();
  state.mapping = loadSavedMapping();
  bindEventsOnce();
  initDailyCloseDates();
  if ($("countMonth") && !$("countMonth").value) $("countMonth").value = currentMonthIso();
  await loadSharedRegistry(false);
  try {
    await loadCatalog();
    notice("");
  } catch (err) {
    notice(err.message || "Could not load the inventory catalog.", true);
  }
  loadAmendBackups().catch(() => {});
  if (refreshStarted) return;
  refreshStarted = true;
  setInterval(async () => {
    if (!auth.requireAuth() || state.busy || state.tab !== "export") return;
    if (document.visibilityState === "hidden") return;
    const tag = document.activeElement?.tagName;
    if (["INPUT", "TEXTAREA", "SELECT"].includes(tag)) return;
    try { await loadCatalog(true); } catch (_) { /* quiet */ }
  }, 60000);
}

auth = initAuth({
  title: "CoPOS Bridge",
  subtitle: "Inventory ↔ CoPOS translation · shared Spoilage Tracker login",
  onReady: boot,
});
auth.start();
window.__coPosBridgeBooted = true;
const bootErrEl = document.getElementById("loginError");
if (bootErrEl && window.__coPosBootError) { bootErrEl.textContent = ""; window.__coPosBootError = null; }
