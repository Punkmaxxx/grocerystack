// Category parity audit + category change approval modal (manager/admin).
(function () {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s);
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const state = { session: null, requests: [], audit: null, preview: null, notice: "", err: false, loading: false, form: { old: "", new: "", note: "" } };
  async function api(path, opts = {}) {
    const init = { credentials: "same-origin", ...opts, headers: { ...(opts.headers || {}) } };
    if (init.body && typeof init.body !== "string") { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(init.body); }
    const res = await fetch(path, init);
    let data = {}; try { data = await res.json(); } catch (_) {}
    if (!res.ok) { const e = new Error(data.message || `Request failed (${res.status})`); e.status = res.status; throw e; }
    return data;
  }
  function role() { const s = state.session || {}; return String((s.user && s.user.role) || s.role || ""); }
  function canUse() { return ["admin", "manager"].includes(role()); }
  function isAdmin() { return role() === "admin"; }
  function setNotice(msg, err = false) { state.notice = msg || ""; state.err = err; }
  function syncHeader() {
    const right = $(".header-right"); if (!right) return;
    let wrap = $("#ccHeaderActions");
    const menuBtn = $("#ccMenuBtn");
    if (!canUse()) {
      if (wrap) wrap.remove();
      if (menuBtn) menuBtn.remove();
      return;
    }
    const panel = document.querySelector("#toolsMenuPanel, #spoilToolsMenuPanel");
    if (panel) {
      if (wrap) wrap.remove();
      if (menuBtn) return;
      const btn = document.createElement("button");
      btn.id = "ccMenuBtn";
      btn.type = "button";
      btn.className = "btn menu-item wf-btn";
      btn.dataset.ccOpen = "1";
      btn.textContent = "Category changes…";
      btn.addEventListener("click", (ev) => { ev.preventDefault(); openModal(); });
      const sep = panel.querySelector(".menu-sep");
      if (sep) panel.insertBefore(btn, sep); else panel.appendChild(btn);
      return;
    }
    if (wrap) return;
    wrap = document.createElement("div"); wrap.id = "ccHeaderActions"; wrap.className = "wf-header-actions";
    wrap.innerHTML = `<button class="btn wf-btn" type="button" data-cc-open>Categories</button>`;
    wrap.addEventListener("click", (ev) => { if (ev.target.closest("[data-cc-open]")) { ev.preventDefault(); openModal(); } });
    const logout = $("#logoutBtn", right); if (logout) right.insertBefore(wrap, logout); else right.appendChild(wrap);
  }
  function ensureModal() {
    if ($("#ccModal")) return;
    const m = document.createElement("div"); m.id = "ccModal"; m.className = "modal hidden";
    m.setAttribute("role", "dialog"); m.setAttribute("aria-modal", "true"); m.setAttribute("aria-labelledby", "ccTitle");
    m.innerHTML = `<div class="modal-card wf-card"><div class="wf-head"><div><h2 id="ccTitle">Categories — parity &amp; approval</h2>
      <div id="ccHint" class="hint">Audit category labels, preview a merge/rename, and require admin approval for major catalog changes.</div></div>
      <button class="btn" type="button" data-cc-close>Close</button></div>
      <div id="ccNotice" class="wf-notice"></div><div class="wf-body" id="ccBody"></div></div>`;
    document.body.appendChild(m);
    m.addEventListener("input", (ev) => {
      if (ev.target.id === "ccOld") state.form.old = ev.target.value;
      if (ev.target.id === "ccNew") state.form.new = ev.target.value;
      if (ev.target.id === "ccNote") state.form.note = ev.target.value;
    });
    m.addEventListener("click", async (ev) => {
      if (ev.target === m || ev.target.closest("[data-cc-close]")) { closeModal(); return; }
      if (ev.target.closest("[data-cc-refresh]")) { await load(); render(); return; }
      if (ev.target.closest("[data-cc-preview-btn]")) { await doPreview(); return; }
      if (ev.target.closest("[data-cc-create]")) { await createRequest(); return; }
      const approve = ev.target.closest("[data-cc-approve]")?.getAttribute("data-cc-approve");
      if (approve) { await act(approve, "approve"); return; }
      const reject = ev.target.closest("[data-cc-reject]")?.getAttribute("data-cc-reject");
      if (reject) { await act(reject, "reject"); return; }
    });
  }
  function closeModal() { const m = $("#ccModal"); if (m) m.classList.add("hidden"); }
  async function load() {
    state.loading = true;
    try {
      const data = await api("/api/category-changes");
      state.requests = data.requests || []; state.audit = data.audit || null;
    } catch (err) { setNotice(err.message, true); }
    state.loading = false;
  }
  async function openModal() {
    ensureModal(); $("#ccModal").classList.remove("hidden"); state.preview = null; setNotice("");
    if (!state.form.old && state.audit) state.form.old = state.audit.categories?.[0]?.name || "";
    await load(); render();
  }
  async function doPreview() {
    state.form.old = $("#ccOld")?.value || state.form.old; state.form.new = ($("#ccNew")?.value || "").trim(); state.form.note = ($("#ccNote")?.value || "").trim();
    const oldName = state.form.old || "", newName = state.form.new;
    if (!oldName || !newName) { setNotice("Choose a source category and enter a target category.", true); render(); return; }
    try {
      state.loading = true; setNotice(""); render();
      const data = await api("/api/category-changes/preview", { method: "POST", body: { old_name: oldName, new_name: newName } });
      state.preview = data.preview; setNotice("Preview ready — nothing changed yet.");
    } catch (err) { setNotice(err.message, true); state.preview = null; }
    state.loading = false; render();
  }
  async function createRequest() {
    const oldName = $("#ccOld")?.value || "", newName = ($("#ccNew")?.value || "").trim(), note = ($("#ccNote")?.value || "").trim();
    inlineError("");
    try {
      state.loading = true; render();
      const data = await api("/api/category-changes", { method: "POST", body: { old_name: oldName, new_name: newName, note } });
      state.preview = null;
      state.form = { old: "", new: "", note: "" };
      setNotice(`Request #${data.request.id} submitted for admin approval.`);
      await load();
    } catch (err) { setNotice(err.message, true); }
    state.loading = false; render();
  }
  function inlineError(msg) { const el = $("#ccFormErr"); if (el) el.textContent = msg || ""; if (msg) setNotice(msg, true); }
  async function act(id, action) {
    if (action === "approve" && !window.confirm("Approve and apply this category change to ALL active products across aisles?")) return;
    if (action === "reject" && !window.confirm("Reject this category change request?")) return;
    try {
      state.loading = true; setNotice(action === "approve" ? "Applying category change…" : "Rejecting…"); render();
      const data = await api(`/api/category-changes/${Number(id)}/${action}`, { method: "POST" });
      if (action === "approve") {
        setNotice(`Applied: ${data.result.updated} product(s) updated across ${data.result.by_db.length} aisle(s).`);
        if (data.audit) state.audit = data.audit;
      } else setNotice("Request rejected — product categories unchanged.");
      await load();
    } catch (err) { setNotice(err.message, true); }
    state.loading = false; render();
  }
  function previewHtml() {
    const p = state.preview; if (!p) return "";
    return `<section class="cc-panel cc-preview" id="ccPreview">
      <div class="cc-section-title">Preview: ${esc(p.old_name)} → ${esc(p.new_name)} <span class="wf-pill task_assigned">Nothing changed yet</span></div>
      <div class="cc-kv"><strong>${p.product_count}</strong> product(s) across <strong>${p.by_db.length}</strong> aisle(s)</div>
      <div class="wf-meta">Registry: old ${p.old_registry_exists ? "exists" : "missing"}${p.old_registry_deleted ? " (deleted)" : ""} · target ${p.new_registry_exists ? "exists" : "will be created"}${p.new_registry_deleted ? " (deleted, will restore)" : ""}</div>
      <div class="cc-pill-grid">${(p.by_db || []).map((d) => `<span class="wf-pill">${esc(d.label)} <strong>${d.count}</strong></span>`).join("")}</div>
      ${(p.warnings || []).map((w) => `<div class="cc-warning">⚠ ${esc(w)}</div>`).join("")}
      ${(p.sample || []).length ? `<div class="cc-sample"><div class="wf-meta"><strong>Sample:</strong></div>${(p.sample || []).map((s) => `<div class="cc-sample-row"><span class="mono">${esc(s.db_slug)}/${esc(s.upc)}</span> ${esc(s.title)}</div>`).join("")}${p.product_count > (p.sample || []).length ? `<div class="wf-meta">…and ${p.product_count - (p.sample || []).length} more</div>` : ""}</div>` : ""}
      <div class="wf-actions-row cc-preview-actions"><button type="button" class="btn primary wf-btn" data-cc-create>Submit for approval</button></div>
    </section>`;
  }
  function render() {
    const modal = $("#ccModal"); if (!modal) return;
    const n = $("#ccNotice"); if (n) { n.textContent = state.notice; n.className = "wf-notice" + (state.err ? " error" : "") + (state.notice ? " show" : ""); }
    const a = state.audit;
    if (!a) { if ($("#ccBody")) $("#ccBody").innerHTML = `<div class="wf-empty">${state.loading ? "Loading category audit…" : "No category audit loaded."}</div>`; return; }
    const cats = a.categories || [];
    if (!state.form.old && cats.length) state.form.old = cats[0].name;
    const rows = cats.map((c) => `<tr>
      <td><div class="cc-cat-name">${esc(c.name)}</div>${c.in_registry ? "" : `<span class="wf-pill blocked">Not in registry</span>`}</td>
      <td class="cc-num">${c.count}</td>
      <td><div class="cc-aisles">${(c.dbs || []).map((d) => `<span class="cc-aisle-chip">${esc(d.label)} <strong>${d.count}</strong></span>`).join("")}</div></td>
    </tr>`).join("");
    const reqs = state.requests.map((r) => `<div class="wf-item cc-request"><div class="wf-item-head"><div>
      <div class="wf-title">#${r.id} · ${esc(r.old_name)} → ${esc(r.new_name)} <span class="wf-pill ${r.status === "pending" ? "task_assigned" : r.status === "applied" ? "open" : "blocked"}">${esc(r.status)}</span></div>
      <div class="wf-meta">Requested by ${esc(r.requested_by_name || r.requested_by_username || "—")}${r.note ? ` · ${esc(r.note)}` : ""}${r.preview ? ` · ${r.preview.product_count || 0} product(s)` : ""}${r.result ? ` · updated ${r.result.updated || 0}` : ""}${r.approved_by ? ` · approved by ${esc(r.approved_by)}` : ""}</div>
      </div>${r.status === "pending" && isAdmin() ? `<div class="wf-actions-row"><button type="button" class="btn primary wf-btn" data-cc-approve="${r.id}">Approve &amp; apply</button><button type="button" class="btn wf-btn" data-cc-reject="${r.id}">Reject</button></div>` : ""}</div></div>`).join("");
    const variants = (a.near_variants || []).slice(0, 12);
    const variantsHtml = variants.length ? `<section class="cc-panel"><div class="cc-section-title">Similar category names <span class="hint">(manual review — real spelling variants, not automatic)</span></div>
      <div class="cc-variant-list">${variants.map((v) => `<div class="cc-variant"><span>${esc(v.a)}</span><span class="cc-variant-arrow">↔</span><span>${esc(v.b)}</span><span class="wf-pill blocked">${esc(v.reason)}</span></div>`).join("")}</div></section>` : "";
    $("#ccBody").innerHTML = `<div class="cc-stack">
      <div class="wf-toolbar cc-toolbar"><button type="button" class="btn wf-btn" data-cc-refresh>Refresh</button>
        <span class="cc-summary"><span class="cc-stat"><strong>${a.pending_requests || 0}</strong> pending</span><span class="cc-stat"><strong>${a.missing_registry.length}</strong> missing from registry</span><span class="cc-stat"><strong>${a.unused_registry.length}</strong> unused registry labels</span></span></div>
      <section class="cc-panel"><div class="cc-section-title">Propose category merge / rename</div>
        <div class="cc-form-grid">
          <label class="cc-field"><span>Source category (old)</span><select id="ccOld">${cats.map((c) => `<option value="${esc(c.name)}" ${state.form.old === c.name ? "selected" : ""}>${esc(c.name)} (${c.count} product${c.count === 1 ? "" : "s"})</option>`).join("")}</select></label>
          <label class="cc-field"><span>Target category (existing or new)</span><input id="ccNew" value="${esc(state.form.new)}" placeholder="e.g. Bread or Desserts"></label>
          <label class="cc-field cc-field-wide"><span>Note (why)</span><input id="ccNote" maxlength="1000" value="${esc(state.form.note)}" placeholder="Explain why this change is needed"></label>
        </div>
        <div class="wf-actions-row"><button type="button" class="btn primary wf-btn" data-cc-preview-btn>Preview change</button><span class="hint">Manager/admin can submit; an admin must approve before products change.</span></div>
        <div id="ccFormErr" class="hint"></div></section>
      ${previewHtml()}
      ${variantsHtml}
      <section class="cc-panel"><div class="cc-section-title">Categories in active products <span class="hint">(${cats.length})</span></div>
        <div class="cc-table-wrap"><table class="wf-assign-table cc-table"><thead><tr><th>Category</th><th class="cc-num">Products</th><th>Aisles &amp; counts</th></tr></thead><tbody>${rows || `<tr><td colspan="3" class="hint">No categories.</td></tr>`}</tbody></table></div></section>
      <section class="cc-panel"><div class="cc-section-title">Approval requests <span class="hint">(${state.requests.length})</span></div>
        <div class="wf-list">${reqs || `<div class="wf-empty">No category change requests yet.</div>`}</div></section>
    </div>`;
  }
  async function syncSession() {
    try { const s = await api("/api/session"); state.session = s && s.authenticated && !s.must_change_password ? s : null; } catch (_) { state.session = null; }
    syncHeader();
  }
  function init() {
    ensureModal();
    window.addEventListener("wf-session", (ev) => { state.session = ev.detail && ev.detail.authenticated ? ev.detail : null; syncHeader(); });
    document.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && $("#ccModal") && !$("#ccModal").classList.contains("hidden")) closeModal(); });
    syncSession(); setInterval(() => { if (!state.session) syncSession(); else syncHeader(); }, 2500);
  }
  window.StoreCategoryChanges = { open: openModal, refresh: load };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
