// Web inventory "Populate from CoPOS…" modal (single selected product or pasted UPC list).
// Lookup is read-only against the cloud CoPOS source; Apply uses the normal
// inventory PATCH path (optimistic base_rev/base_fields, undo + activity log).
import { coposApplyPlan } from "/co-pos/lib/plan.js";

const $ = (id) => document.getElementById(id);
const els = {};
let ctx = null;
let response = null;
let items = [];
let decisions = [];
let busy = false;
let applying = false;

function esc(value) {
  return String(value === null || value === undefined ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function parseUpcs(text) {
  const out = [];
  const seen = new Set();
  for (const raw of String(text || "").split(/[\s,;]+/)) {
    const upc = raw.trim().replace(/^'/, "");
    if (!upc || seen.has(upc)) continue;
    seen.add(upc);
    out.push(upc);
  }
  return out;
}

function setNotice(message, kind = "") {
  if (!els.notice) return;
  els.notice.textContent = message || "";
  els.notice.className = "copos-notice" + (kind ? " " + kind : "");
}

function canEditMeta() {
  return Boolean(ctx && ctx.permissions && ctx.permissions.canEditProductMetadata !== false);
}

function fillDbSelect(databases, selected) {
  els.targetDb.innerHTML = "";
  const dbs = databases || [];
  if (!dbs.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "(no databases)";
    els.targetDb.appendChild(opt);
    return;
  }
  for (const d of dbs) {
    const opt = document.createElement("option");
    opt.value = d.slug;
    opt.textContent = d.label || d.slug;
    els.targetDb.appendChild(opt);
  }
  if (selected && dbs.some((d) => d.slug === selected)) els.targetDb.value = selected;
  else els.targetDb.value = dbs[0].slug;
}

function updateModeHint() {
  if (!els.modeHint) return;
  if (!canEditMeta()) {
    els.modeHint.textContent = "Staff role: only Qty can be populated from CoPOS.";
  } else if (ctx && ctx.offlineMode) {
    els.modeHint.textContent = "You are offline — Populate from CoPOS needs a connection to the cloud CoPOS source.";
  } else {
    els.modeHint.textContent = "Defaults fill empty fields and keep existing values. Qty is off by default; overwrite is explicit.";
  }
}

function buildDefaults(item, fields) {
  const metaAllowed = canEditMeta();
  const out = {};
  for (const def of fields || []) {
    const key = def.key;
    const cand = item && item.candidates ? item.candidates[key] : null;
    const allowed = metaAllowed || key === "qty_on_hand";
    const has = Boolean(cand && cand.has_copos && allowed);
    if (!has || def.optional_default_off || key === "qty_on_hand") {
      out[key] = { checked: false, mode: "keep" };
    } else if (cand.has_current) {
      out[key] = { checked: true, mode: "keep" };
    } else {
      out[key] = { checked: true, mode: "fill" };
    }
  }
  return out;
}

function statusLabel(item) {
  if (item.applied) return "Applied";
  const labels = {
    matched: "Matched",
    not_in_inventory: "Not in target DB",
    not_in_copos: "Not in CoPOS",
    missing: "Missing",
  };
  return labels[item.status] || item.status || "Unknown";
}

function fmtValue(key, value, opts = {}) {
  if (value === null || value === undefined || value === "") {
    if (opts.unmapped) return `<span class="copos-empty-val">(unmapped code ${esc(opts.unmapped)})</span>`;
    return `<span class="copos-empty-val">—</span>`;
  }
  if (key === "srp" || key === "cost") {
    const n = Number(value);
    if (Number.isFinite(n)) return esc(n.toFixed(2));
  }
  if (key === "qty_on_hand") {
    const n = Number(value);
    if (Number.isFinite(n)) return esc(String(Math.trunc(n)));
  }
  return esc(value);
}

function renderItemCard(item, index) {
  const fields = (response && response.fields) || [];
  const local = item.local;
  const metaAllowed = canEditMeta();
  const applied = Boolean(item.applied);
  const warnings = (item.warnings || []).map((w) => `<li>${esc(w)}</li>`).join("");
  const dbOptions = (ctx.databases || []).map((d) =>
    `<option value="${esc(d.slug)}"${d.slug === item.db_slug ? " selected" : ""}>${esc(d.label || d.slug)}</option>`
  ).join("");
  const matchBits = [];
  if (item.match_method) matchBits.push(`match: ${item.match_method === "alt_code" ? "CoPOS alternate code" : (item.match_method === "code" ? "CoPOS UPC" : (item.match_method === "plu_suffix" ? "PLU suffix cross-check (last 3–6 digits)" : esc(item.match_method)))}`);
  if (item.copos && item.copos.item_code) matchBits.push(`CoPOS code ${esc(item.copos.item_code)}`);
  if (item.copos && item.copos.alt_code) matchBits.push(`alt ${esc(item.copos.alt_code)}`);
  const rows = fields.map((def) => {
    const key = def.key;
    const cand = item.candidates ? item.candidates[key] : null;
    const dec = (decisions[index] && decisions[index][key]) || { checked: false, mode: "keep" };
    const allowed = (metaAllowed || key === "qty_on_hand") && Boolean(cand && cand.has_copos) && !applied;
    const checkDisabled = !allowed;
    const modeDisabled = !allowed || !dec.checked;
    const currentText = fmtValue(key, cand ? cand.current : null);
    let coposText;
    if (cand && cand.has_copos) coposText = fmtValue(key, cand.copos);
    else if (key === "category" && item.category_unmapped) {
      coposText = fmtValue(key, null, { unmapped: item.copos_category_code || "?" });
    } else coposText = fmtValue(key, null);
    const differs = Boolean(cand && cand.differs);
    const modeOptions = ["keep", "fill", "overwrite"].map((mode) => {
      const label = mode === "keep" ? "Keep existing" : (mode === "fill" ? "Fill empty only" : "Overwrite");
      return `<option value="${mode}"${dec.mode === mode ? " selected" : ""}>${label}</option>`;
    }).join("");
    return `<tr>
      <td class="copos-field">${esc(def.label)}</td>
      <td class="copos-val${differs ? " differs" : ""}">${currentText}</td>
      <td class="copos-val${differs ? " differs" : ""}">${coposText}</td>
      <td><input class="copos-check" type="checkbox" data-copos-check data-item-index="${index}" data-field-key="${key}"${dec.checked ? " checked" : ""}${checkDisabled ? " disabled" : ""} title="Include this field"></td>
      <td><select class="copos-mode" data-copos-mode data-item-index="${index}" data-field-key="${key}"${modeDisabled ? " disabled" : ""}>${modeOptions}</select></td>
    </tr>`;
  }).join("");
  const status = statusLabel(item);
  const applyDisabled = !local || applied || applying;
  const overwriteDisabled = !metaAllowed || applied || applying;
  return `<div class="copos-item${applied ? " applied" : ""}" data-copos-item="${index}">
    <div class="copos-item-head">
      <div class="copos-item-title">
        <strong>${esc(item.upc || item.input_upc || "(no UPC)")}</strong>
        <span class="copos-status ${esc(item.applied ? "applied" : (item.status || ""))}">${esc(status)}</span>
        ${local && local.title ? `<span class="copos-title-text">${esc(local.title)}</span>` : `<span class="copos-title-text">${esc((item.copos && item.copos.description) || "")}</span>`}
      </div>
      <div class="copos-item-tools">
        <label>Target DB
          <select data-copos-item-db data-item-index="${index}"${applied || applying ? " disabled" : ""}>${dbOptions}</select>
        </label>
        <button type="button" class="copos-btn-sm" data-copos-card-action="safe" data-item-index="${index}"${!metaAllowed || applied || applying ? " disabled" : ""}>Fill blank fields</button>
        <button type="button" class="copos-btn-sm" data-copos-card-action="overwrite" data-item-index="${index}"${overwriteDisabled ? " disabled" : ""}>Overwrite metadata</button>
      </div>
    </div>
    ${matchBits.length ? `<div class="copos-match-note">${matchBits.join(" · ")}</div>` : ""}
    ${warnings ? `<ul class="copos-warnings">${warnings}</ul>` : ""}
    <div class="copos-table-wrap">
      <table class="copos-table">
        <thead><tr><th>Field</th><th>Current</th><th>CoPOS</th><th>Include</th><th>Mode</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
    <div class="copos-card-actions">
      <button type="button" class="btn primary" data-copos-apply="${index}"${applyDisabled ? " disabled" : ""}${local ? "" : " title=\"UPC is not in the target inventory database\""}>${applied ? "Applied" : "Apply this product"}</button>
      <span class="hint">${!local ? "Not in this database — add it with a scan or bridge import first." : (applied ? "Saved through the normal inventory edit path." : "Apply uses conflict checks, undo and the activity log.")}</span>
    </div>
  </div>`;
}

function planIsReady(item, index) {
  if (!item || !item.local || item.applied) return false;
  const plan = coposApplyPlan(item, decisions[index] || {});
  return plan.ok;
}

function updateApplyAllButton() {
  if (!els.applyAllBtn) return;
  const ready = [];
  items.forEach((item, i) => { if (planIsReady(item, i)) ready.push(i); });
  els.applyAllBtn.disabled = applying || !ready.length;
  els.applyAllBtn.textContent = ready.length ? `Apply all ready (${ready.length})` : "Apply all ready";
}

function renderResults() {
  if (!els.results) return;
  if (!items.length) {
    els.results.innerHTML = `<div class="copos-empty">${response ? "No items returned." : "Enter one or more UPCs, then click <strong>Look up in CoPOS</strong>. Select a product first to prefill its UPC, or paste a UPC list."}</div>`;
    updateApplyAllButton();
    return;
  }
  const counts = (response && response.counts) || {};
  const summary = `CoPOS source: ${(response && response.source) || "copos-tracker-db"} · ${counts.requested || items.length} requested · ${counts.matched || 0} matched · ${counts.not_in_inventory || 0} not in target DB · ${counts.not_in_copos || 0} not in CoPOS · ${counts.missing || 0} missing`;
  els.results.innerHTML = `<div class="copos-summary">${esc(summary)}</div>` +
    items.map((item, index) => renderItemCard(item, index)).join("");
  updateApplyAllButton();
}

function updateCardControlState(index) {
  const card = els.results.querySelector(`[data-copos-item="${index}"]`);
  if (!card) return;
  card.querySelectorAll("[data-copos-check]").forEach((cb) => {
    const key = cb.dataset.fieldKey;
    const dec = decisions[index] && decisions[index][key];
    const modeSel = card.querySelector(`[data-copos-mode][data-field-key="${CSS.escape(key)}"]`);
    if (modeSel) modeSel.disabled = !cb.checked || cb.disabled || !dec;
  });
  updateApplyAllButton();
}

async function lookupNow() {
  if (busy || !ctx) return;
  const upcs = parseUpcs(els.upcs.value);
  if (!upcs.length) {
    setNotice("Enter at least one UPC / EAN, or select a product first.", "error");
    return;
  }
  if (upcs.length > 200) {
    setNotice("Too many UPCs — limit is 200 per lookup. Split the list into batches.", "error");
    return;
  }
  const dbSlug = els.targetDb.value || "";
  busy = true;
  els.lookupBtn.disabled = true;
  els.applyAllBtn.disabled = true;
  setNotice("Looking up CoPOS items…");
  try {
    const data = await window.InventoryApp.api("/api/copos/bridge/lookup", {
      method: "POST",
      body: { upcs, db: dbSlug },
    });
    response = data;
    items = (data.items || []).map((it) => ({ ...it, applied: false }));
    decisions = items.map((it) => buildDefaults(it, data.fields || []));
    renderResults();
    const c = data.counts || {};
    const msg = `Looked up ${c.requested || upcs.length} UPC(s): ${c.matched || 0} matched, ${c.not_in_inventory || 0} not in target DB, ${c.not_in_copos || 0} not in CoPOS.`;
    setNotice(msg, (c.matched || 0) ? "ok" : "");
  } catch (err) {
    response = null;
    items = [];
    decisions = [];
    renderResults();
    const msg = err && err.offline
      ? "Offline — Populate from CoPOS needs a connection to the cloud CoPOS source."
      : ((err && err.message) || "CoPOS lookup failed.");
    setNotice(msg, "error");
  } finally {
    busy = false;
    els.lookupBtn.disabled = false;
  }
}

async function relookupItem(index, newDb) {
  if (busy || applying) return;
  const item = items[index];
  if (!item) return;
  const fields = (response && response.fields) || [];
  busy = true;
  setNotice(`Re-looking up ${item.input_upc || item.upc} in ${newDb}…`);
  try {
    const data = await window.InventoryApp.api("/api/copos/bridge/lookup", {
      method: "POST",
      body: { upcs: [{ upc: item.input_upc || item.upc, db: newDb }], db: newDb },
    });
    const next = (data.items || [])[0];
    if (!next) throw new Error("No lookup result returned.");
    items[index] = { ...next, applied: false };
    if (data.fields) response.fields = data.fields;
    decisions[index] = buildDefaults(items[index], fields);
    renderResults();
    setNotice(`${next.upc}: ${statusLabel(next)} in ${next.db_label || newDb}.`);
  } catch (err) {
    setNotice((err && err.message) || "Could not re-lookup this UPC for the selected database.", "error");
    renderResults();
  } finally {
    busy = false;
  }
}

function applyCardAction(index, action) {
  const item = items[index];
  if (!item || item.applied || applying) return;
  const fields = (response && response.fields) || [];
  if (action === "safe") {
    decisions[index] = buildDefaults(item, fields);
  } else if (action === "overwrite") {
    const next = { ...(decisions[index] || {}) };
    for (const def of fields) {
      const key = def.key;
      if (key === "qty_on_hand") continue; // keep optional Qty explicit/user-controlled
      const cand = item.candidates ? item.candidates[key] : null;
      if (!cand || !cand.has_copos || !canEditMeta()) continue;
      next[key] = { checked: true, mode: "overwrite" };
    }
    decisions[index] = next;
  }
  renderResults();
}

async function applyItem(index, opts = {}) {
  if (applying) return false;
  const item = items[index];
  if (!item) return false;
  const plan = coposApplyPlan(item, decisions[index] || {});
  if (!plan.ok) {
    if (!opts.silent) setNotice(`${item.upc}: ${plan.error}`, "error");
    return false;
  }
  if (!item.local || !item.db_slug) {
    if (!opts.silent) setNotice(`${item.upc}: choose a target database that contains this UPC first.`, "error");
    return false;
  }
  applying = true;
  renderResults();
  if (!opts.silent) setNotice(`Applying ${Object.keys(plan.fields).join(", ")} to ${item.upc}…`);
  try {
    const path = `/api/inventory/products/${encodeURIComponent(item.local.upc)}?db=${encodeURIComponent(item.db_slug)}`;
    const res = await window.InventoryApp.api(path, {
      method: "PATCH",
      body: {
        op_id: window.InventoryApp.opId(),
        base_rev: Number(item.local.rev || 0),
        base_fields: plan.base_fields,
        ...plan.fields,
      },
    });
    item.applied = true;
    item.appliedFields = Object.keys(plan.fields);
    if (res && res.product) item.local = { ...item.local, ...res.product };
    applying = false;
    renderResults();
    if (!opts.silent) setNotice(`${item.upc}: updated ${plan.fields && Object.keys(plan.fields).length ? Object.keys(plan.fields).join(", ") : "fields"} (conflict checks, undo and activity log recorded).`, "ok");
    await window.InventoryApp.refreshAfterCopos();
    return true;
  } catch (err) {
    applying = false;
    renderResults();
    const msg = err && err.conflict
      ? `${item.upc}: ${err.message} — re-lookup before applying again (existing values were kept).`
      : ((err && err.message) || `Could not update ${item.upc}.`);
    if (!opts.silent) setNotice(msg, "error");
    return false;
  }
}

async function applyAllReady() {
  if (applying) return;
  const ready = [];
  items.forEach((item, i) => { if (planIsReady(item, i)) ready.push(i); });
  if (!ready.length) {
    setNotice("No checked fields would change on any product.", "error");
    return;
  }
  const errors = [];
  let applied = 0;
  applying = true;
  renderResults();
  for (const idx of ready) {
    const item = items[idx];
    // Applying renders and clears applying; run one by one with a temporary reset.
    applying = false;
    const ok = await applyItem(idx, { silent: true });
    if (ok) applied += 1;
    else errors.push(item.upc || item.input_upc || String(idx));
    applying = true;
  }
  applying = false;
  renderResults();
  if (errors.length) setNotice(`Applied ${applied} of ${ready.length}; failed/conflicted: ${errors.join(", ")} (kept existing values — re-lookup to retry).`, "error");
  else setNotice(`Applied ${applied} of ${ready.length} product(s) through the normal inventory edit path.`, "ok");
  await window.InventoryApp.refreshAfterCopos();
}

async function onResultsChange(ev) {
  const t = ev.target;
  if (!t) return;
  if (t.matches("[data-copos-check]")) {
    const index = Number(t.dataset.itemIndex);
    const key = t.dataset.fieldKey;
    if (decisions[index] && decisions[index][key]) decisions[index][key].checked = t.checked;
    updateCardControlState(index);
    return;
  }
  if (t.matches("[data-copos-mode]")) {
    const index = Number(t.dataset.itemIndex);
    const key = t.dataset.fieldKey;
    if (decisions[index] && decisions[index][key]) {
      decisions[index][key].mode = t.value || "keep";
      if (t.value !== "keep") {
        decisions[index][key].checked = true;
        const cb = els.results.querySelector(`[data-copos-check][data-item-index="${index}"][data-field-key="${CSS.escape(key)}"]`);
        if (cb) cb.checked = true;
      }
      updateCardControlState(index);
    }
    return;
  }
  if (t.matches("[data-copos-item-db]")) {
    const index = Number(t.dataset.itemIndex);
    await relookupItem(index, t.value);
  }
}

async function onResultsClick(ev) {
  const btn = ev.target && ev.target.closest ? ev.target.closest("[data-copos-card-action], [data-copos-apply]") : null;
  if (!btn) return;
  const action = btn.dataset.coposCardAction;
  if (action) {
    applyCardAction(Number(btn.dataset.itemIndex), action);
    return;
  }
  if (btn.dataset.coposApply !== undefined) {
    await applyItem(Number(btn.dataset.coposApply));
  }
}

function close() {
  if (window.InventoryApp && window.InventoryApp.closeCoposModal) window.InventoryApp.closeCoposModal();
}

function open() {
  if (!window.InventoryApp) return;
  ctx = window.InventoryApp.getCoposContext();
  if (!ctx.dbSlug) {
    window.InventoryApp.notify("Choose one aisle database to populate products from CoPOS.", true);
    return;
  }
  response = null;
  items = [];
  decisions = [];
  busy = false;
  applying = false;
  window.InventoryApp.openCoposModal();
  fillDbSelect(ctx.databases, ctx.dbSlug);
  els.upcs.value = (ctx.selected || []).map((p) => p.upc).join("\n");
  els.notice.textContent = "";
  els.notice.className = "copos-notice";
  updateModeHint();
  renderResults();
  if (els.upcs.value.trim()) lookupNow();
  else setTimeout(() => { try { els.upcs.focus(); } catch (_) {} }, 30);
}

function init() {
  if (!document.getElementById("coposModal")) return;
  for (const [name, id] of Object.entries({
    modal: "coposModal", closeBtn: "coposCloseBtn", closeFooter: "coposCloseFooterBtn",
    targetDb: "coposTargetDb", upcs: "coposUpcs", lookupBtn: "coposLookupBtn",
    modeHint: "coposModeHint", notice: "coposNotice", results: "coposResults",
    applyAllBtn: "coposApplyAllBtn",
  })) els[name] = $(id);
  if (!els.modal) return;
  els.closeBtn.addEventListener("click", close);
  els.closeFooter.addEventListener("click", close);
  els.lookupBtn.addEventListener("click", lookupNow);
  els.applyAllBtn.addEventListener("click", applyAllReady);
  els.results.addEventListener("change", onResultsChange);
  els.results.addEventListener("click", onResultsClick);
  els.targetDb.addEventListener("change", () => {
    if (items.length) setNotice("Target database changed — click Look up in CoPOS to refresh the preview for the new database.");
  });
  els.upcs.addEventListener("keydown", (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") { ev.preventDefault(); lookupNow(); }
  });
  window.CoposPopulate = { open, close };
}

init();
