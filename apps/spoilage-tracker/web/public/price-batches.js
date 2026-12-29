// Price batches UI: staged SRP/Cost changes, approval, scheduled effective
// dates (auto-apply when due) and rollback. Shared by /inventory/ and /spoilage/.
(function () {
  "use strict";
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
  const esc = (v) => String(v === null || v === undefined ? "" : v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const STATUS_LABELS = { draft: "Draft", approved: "Approved — ready", scheduled: "Scheduled", applied: "Applied", rolled_back: "Rolled back", applying: "Applying…" };
  const RESULT_LABELS = { pending: "Pending", applied: "Applied", noop: "No change", missing: "Missing", conflict: "Skipped (conflict)", rolled_back: "Rolled back" };
  const money = (v) => v === null || v === undefined || v === "" ? "—" : `$${Number(v).toFixed(2)}`;
  const state = { session: null, batches: [], status: "all", detail: null, notice: "", noticeErr: false, loading: false, creating: false, lineDraft: null, refreshTimer: null };
  let attached = null;

  async function api(path, opts = {}) {
    const res = await apiRaw(path, opts);
    return res.data;
  }
  async function apiRaw(path, opts = {}) {
    const init = { credentials: "same-origin", ...opts, headers: { ...(opts.headers || {}) } };
    if (init.body && typeof init.body !== "string") { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(init.body); }
    const res = await fetch(path, init);
    let data = null;
    try { data = await res.json(); } catch (_) { data = {}; }
    if (!res.ok) {
      const err = new Error((data && (data.message || data.error)) || `Request failed (${res.status})`);
      err.status = res.status; err.data = data; throw err;
    }
    return { res, data };
  }
  function sessionRole() {
    const s = state.session || {};
    return String((s.user && s.user.role) || s.role || "");
  }
  function canUse() {
    const role = sessionRole();
    return role === "admin" || role === "manager";
  }
  function aisleAccess(slug) {
    try {
      if (window.StoreWorkflow && typeof window.StoreWorkflow.aisleAccessFor === "function") {
        return window.StoreWorkflow.aisleAccessFor(slug);
      }
    } catch (_) { /* ignore */ }
    const s = state.session || {};
    const role = sessionRole();
    if (role === "admin") return "manage";
    if (!s.aisles_restricted) return role === "manager" ? "manage" : "write";
    const found = (s.aisles || []).find((a) => (a.slug || a.db_slug) === slug);
    return found ? (found.access || "none") : "none";
  }
  function setNotice(msg, isErr = false) { state.notice = msg || ""; state.noticeErr = Boolean(isErr); }
  function headerContainer() { return $("#pbHeaderActions"); }
  function syncHeader() {
    const right = $(".header-right");
    if (!right) return;
    const show = Boolean(state.session && canUse());
    let wrap = headerContainer();
    const menuBtn = $("#pbMenuBtn");
    if (!show) {
      if (wrap) wrap.remove();
      if (menuBtn) menuBtn.remove();
      return;
    }
    const panel = document.querySelector("#toolsMenuPanel, #spoilToolsMenuPanel");
    if (panel) {
      if (wrap) wrap.remove();
      if (menuBtn) return;
      const btn = document.createElement("button");
      btn.id = "pbMenuBtn";
      btn.type = "button";
      btn.className = "btn menu-item wf-btn";
      btn.dataset.pbOpen = "1";
      btn.textContent = "Price batches…";
      btn.addEventListener("click", (ev) => { ev.preventDefault(); openModal(); });
      const sep = panel.querySelector(".menu-sep");
      if (sep) panel.insertBefore(btn, sep); else panel.appendChild(btn);
      return;
    }
    if (wrap) return;
    wrap = document.createElement("div");
    wrap.id = "pbHeaderActions";
    wrap.className = "wf-header-actions";
    wrap.innerHTML = `<button class="btn wf-btn" type="button" data-pb-open>Price batches</button>`;
    wrap.addEventListener("click", (ev) => {
      if (ev.target.closest("[data-pb-open]")) { ev.preventDefault(); openModal(); }
    });
    const logout = $("#logoutBtn", right);
    if (logout) right.insertBefore(wrap, logout); else right.appendChild(wrap);
  }
  function ensureModal() {
    if ($("#pbModal")) return;
    const modal = document.createElement("div");
    modal.id = "pbModal";
    modal.className = "modal hidden";
    modal.setAttribute("role", "dialog"); modal.setAttribute("aria-modal", "true"); modal.setAttribute("aria-labelledby", "pbModalTitle");
    modal.innerHTML = `<div class="modal-card wf-card pb-card">
      <div class="wf-head"><div><h2 id="pbModalTitle">Price batches</h2><div id="pbHint" class="hint"></div></div>
      <button class="btn" type="button" data-pb-close>Close</button></div>
      <div id="pbNotice" class="wf-notice"></div><div class="wf-body" id="pbBody"></div>
    </div>`;
    document.body.appendChild(modal);
    modal.addEventListener("click", async (ev) => {
      if (ev.target === modal || ev.target.closest("[data-pb-close]")) { closeModal(); return; }
      if (ev.target.closest("[data-pb-refresh-list]")) { await loadList(); render(); return; }
      if (ev.target.closest("[data-pb-new]")) { state.creating = true; state.detail = null; setNotice(""); render(); return; }
      if (ev.target.closest("[data-pb-cancel-new]")) { state.creating = false; setNotice(""); render(); return; }
      const openId = ev.target.closest("[data-pb-open-batch]")?.getAttribute("data-pb-open-batch");
      if (openId) { await loadDetail(openId); render(); return; }
      if (ev.target.closest("[data-pb-back]")) { state.detail = null; setNotice(""); await loadList(); render(); return; }
      const removeId = ev.target.closest("[data-pb-remove-line]")?.getAttribute("data-pb-remove-line");
      if (removeId) { await patchDetail({ remove_line_ids: [Number(removeId)] }); return; }
      const act = ev.target.closest("[data-pb-action]")?.getAttribute("data-pb-action");
      if (act) { await runAction(act); return; }
    });
    modal.addEventListener("change", async (ev) => {
      if (ev.target.matches("[data-pb-status]")) { state.status = ev.target.value; await loadList(); render(); }
    });
    modal.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (ev.target.id === "pbNewForm") { await createBatch(ev.target); return; }
      if (ev.target.id === "pbHeaderForm") { await saveHeader(ev.target); return; }
      if (ev.target.id === "pbAddLineForm") { await addLine(ev.target); return; }
    });
  }
  function closeModal() { const m = $("#pbModal"); if (m) m.classList.add("hidden"); }
  async function openModal() {
    ensureModal();
    const m = $("#pbModal"); if (!m) return;
    m.classList.remove("hidden");
    state.creating = false; state.detail = null; state.status = "all"; setNotice("");
    await loadList(); render();
  }
  async function refreshSession() {
    try {
      const s = await api("/api/session");
      state.session = s && s.authenticated && !s.must_change_password ? s : null;
    } catch (_) { state.session = null; }
    syncHeader();
  }
  async function loadList() {
    if (!canUse()) return;
    state.loading = true;
    try {
      const q = state.status && state.status !== "all" ? `?status=${encodeURIComponent(state.status)}` : "";
      const data = await api(`/api/price-batches${q}`);
      state.batches = data.batches || [];
      state.canApprove = Boolean(data.can_approve);
      if (data.auto_applied && data.auto_applied.length) setNotice(`Auto-applied due batch${data.auto_applied.length > 1 ? "es" : ""}: ${data.auto_applied.map((id) => `#${id}`).join(", ")}.`);
    } catch (err) { setNotice(err.message || "Could not load price batches.", true); }
    state.loading = false;
  }
  async function loadDetail(id) {
    state.loading = true; state.creating = false; state.lineDraft = null;
    try {
      const data = await api(`/api/price-batches/${Number(id)}`);
      state.detail = data.batch;
      state.canApprove = Boolean(data.can_approve);
    } catch (err) { setNotice(err.message || "Could not load price batch.", true); state.detail = null; }
    state.loading = false;
  }
  async function createBatch(form) {
    const v = Object.fromEntries(new FormData(form).entries());
    try {
      setNotice(""); state.loading = true; render();
      const data = await api("/api/price-batches", { method: "POST", body: { title: v.title, effective_date: v.effective_date, note: v.note, lines: [] } });
      state.creating = false; state.detail = data.batch; setNotice(`Draft batch #${data.batch.id} created — add price lines below.`);
    } catch (err) { setNotice(err.message, true); }
    state.loading = false; render();
  }
  async function saveHeader(form) {
    if (!state.detail) return;
    const v = Object.fromEntries(new FormData(form).entries());
    try {
      state.loading = true; render();
      const data = await api(`/api/price-batches/${state.detail.id}`, { method: "PATCH", body: { title: v.title, effective_date: v.effective_date, note: v.note, base_rev: state.detail.rev } });
      state.detail = data.batch; setNotice("Batch header saved.");
    } catch (err) { setNotice(err.message, true); if (err.status === 409) await loadDetail(state.detail.id); }
    state.loading = false; render();
  }
  async function patchDetail(payload) {
    if (!state.detail) return;
    try {
      state.loading = true; render();
      const data = await api(`/api/price-batches/${state.detail.id}`, { method: "PATCH", body: { ...payload, base_rev: state.detail.rev } });
      state.detail = data.batch; setNotice("Draft updated.");
    } catch (err) { setNotice(err.message, true); if (err.status === 409) await loadDetail(state.detail.id); }
    state.loading = false; render();
  }
  async function addLine(form) {
    const v = Object.fromEntries(new FormData(form).entries());
    const dbSlug = (v.db_slug || "").trim();
    const upc = (v.upc || "").trim();
    // Preserve the entered values on error (including wrong-aisle messages) so they can be corrected without re-typing.
    state.lineDraft = { db_slug: dbSlug, upc, new_srp: v.new_srp || "", new_cost: v.new_cost || "", note: v.note || "" };
    const line = { db_slug: dbSlug, upc, note: state.lineDraft.note.trim() };
    line.new_srp = v.new_srp === "" ? null : Number(v.new_srp);
    line.new_cost = v.new_cost === "" ? null : Number(v.new_cost);
    if (!upc) { setNotice("Enter a UPC.", true); render(); return; }
    try {
      state.loading = true; setNotice(""); render();
      const data = await api(`/api/price-batches/${state.detail.id}`, { method: "PATCH", body: { base_rev: state.detail.rev, add_lines: [line] } });
      state.detail = data.batch;
      state.lineDraft = null;
      setNotice(`Line added${line.db_slug ? "" : " (aisle auto-detected)"}.`);
    } catch (err) {
      setNotice(err.message, true);
      if (err.status === 409 && state.detail) await loadDetail(state.detail.id);
    }
    state.loading = false; render();
  }
  async function runAction(action) {
    if (!state.detail) return;
    if (action === "apply" && !window.confirm("Apply this price batch to the inventory products now?")) return;
    if (action === "rollback" && !window.confirm("Roll back this applied batch? Lines changed on products since apply will be skipped.")) return;
    try {
      state.loading = true; render();
      const data = await api(`/api/price-batches/${state.detail.id}/${action}`, { method: "POST" });
      state.detail = data.batch;
      if (action === "approve") setNotice(data.batch.status === "scheduled" ? `Approved and scheduled for ${data.batch.effective_date}.` : "Approved — ready to apply.");
      else if (action === "apply") setNotice(`Applied: ${data.applied || 0} line(s) changed, ${data.skipped || 0} skipped.`);
      else if (action === "rollback") setNotice(`Rolled back: ${data.restored || 0} line(s) restored, ${data.skipped || 0} skipped.`);
    } catch (err) { setNotice(err.message, true); if (state.detail) await loadDetail(state.detail.id); }
    state.loading = false; render();
  }
  function statusPill(b) {
    const s = b.status || "draft";
    const cls = s === "applied" ? "open" : s === "rolled_back" ? "blocked" : s === "scheduled" ? "in_progress" : s === "approved" ? "task_assigned" : "";
    return `<span class="wf-pill ${cls}">${esc(STATUS_LABELS[s] || s)}</span>`;
  }
  function listHtml() {
    const statuses = ["all", "draft", "approved", "scheduled", "applied", "rolled_back"];
    const rows = state.batches.map((b) => `<div class="wf-item">
      <div class="wf-item-head"><div>
        <div class="wf-title">#${b.id} · ${esc(b.title)} ${statusPill(b)}</div>
        <div class="wf-meta">${b.line_count} line(s) · effective ${esc(b.effective_date || "no date")} · by ${esc(b.created_by_name || b.created_by_username || "—")} · updated ${esc(String(b.updated_at || "").slice(0, 16).replace("T", " "))}</div>
        ${b.status === "applied" ? `<div class="wf-meta">Applied ${esc(String(b.applied_at || "").slice(0, 16).replace("T", " "))} by ${esc(b.applied_by || "—")}</div>` : ""}
        ${b.status === "rolled_back" ? `<div class="wf-meta">Rolled back ${esc(String(b.rolled_back_at || "").slice(0, 16).replace("T", " "))} by ${esc(b.rolled_back_by || "—")}</div>` : ""}
      </div><div class="wf-actions-row"><button type="button" class="btn wf-btn" data-pb-open-batch="${b.id}">Open</button></div></div>
    </div>`).join("");
    return `<div class="wf-toolbar">
      <button type="button" class="btn primary wf-btn" data-pb-new>New batch</button>
      <label class="hint">Status: <select data-pb-status>${statuses.map((s) => `<option value="${s}" ${state.status === s ? "selected" : ""}>${s === "all" ? "All" : esc(STATUS_LABELS[s])}</option>`).join("")}</select></label>
      <button type="button" class="btn wf-btn" data-pb-refresh-list>Refresh</button>
      <span class="hint wf-grow">Draft → approve → scheduled/approved → auto-apply when due → rollback. ${state.canApprove === false ? "Admin approval required." : ""}</span>
    </div>
    <div class="wf-list">${rows || `<div class="wf-empty">${state.loading ? "Loading price batches…" : "No price batches yet. Create a draft, add price lines, then approve."}</div>`}</div>`;
  }
  function newFormHtml() {
    return `<form id="pbNewForm" class="pb-form">
      <h3>New price batch draft</h3>
      <label>Title <input name="title" required maxlength="200" placeholder="e.g. Week of Jan 5 dairy prices"></label>
      <label>Effective date (optional) <input name="effective_date" type="date"></label>
      <label>Note <textarea name="note" rows="2" maxlength="1000"></textarea></label>
      <div class="wf-actions-row"><button type="submit" class="btn primary">Create draft</button><button type="button" class="btn" data-pb-cancel-new>Cancel</button></div>
      <div class="hint">Create an empty draft, then add product price lines on the batch screen.</div>
    </form>`;
  }
  function lineRow(b, l, editable) {
    return `<tr>
      <td>${esc(l.db_slug)}<div class="hint">${esc(l.upc)}</div></td>
      <td>${esc(l.title || "—")}${l.note ? `<div class="hint">${esc(l.note)}</div>` : ""}</td>
      <td>${money(l.base_srp)} / ${money(l.base_cost)}</td>
      <td><strong>${money(l.new_srp)}</strong> / <strong>${money(l.new_cost)}</strong></td>
      <td>${esc(RESULT_LABELS[l.result] || l.result || "Pending")}${l.result_detail ? `<div class="hint">${esc(l.result_detail)}</div>` : ""}</td>
      ${editable ? `<td><button type="button" class="btn wf-btn" data-pb-remove-line="${l.id}">Remove</button></td>` : ""}
    </tr>`;
  }
  function detailHtml() {
    const b = state.detail;
    if (!b) return "";
    const editable = b.status === "draft";
    const admin = sessionRole() === "admin";
    const aisles = (state.session?.aisles || []).filter((a) => ["write", "manage"].includes(aisleAccess(a.slug || a.db_slug)) || sessionRole() === "admin");
    const draft = state.lineDraft || {};
    const actions = [];
    if (b.status === "draft") actions.push(`<button type="button" class="btn primary wf-btn" data-pb-action="approve" ${admin ? "" : "disabled title=\"Admin approval required\""}>Approve</button>`);
    if (b.status === "approved" || (b.status === "scheduled" && b.effective_date && b.effective_date <= new Date().toISOString().slice(0, 10))) actions.push(`<button type="button" class="btn primary wf-btn" data-pb-action="apply" ${admin ? "" : "disabled"}>Apply now</button>`);
    if (b.status === "applied") actions.push(`<button type="button" class="btn wf-btn" data-pb-action="rollback" ${admin ? "" : "disabled"}>Roll back</button>`);
    return `<div class="wf-toolbar"><button type="button" class="btn wf-btn" data-pb-back>← All batches</button><span class="wf-grow"></span>${statusPill(b)}</div>
      <form id="pbHeaderForm" class="pb-form">
        <label>Title <input name="title" value="${esc(b.title)}" ${editable ? "" : "disabled"} required maxlength="200"></label>
        <label>Effective date <input name="effective_date" type="date" value="${esc(b.effective_date)}" ${editable ? "" : "disabled"}></label>
        <label>Note <textarea name="note" rows="2" ${editable ? "" : "disabled"}>${esc(b.note)}</textarea></label>
        <div class="wf-meta">Created by ${esc(b.created_by_name || b.created_by_username || "—")} · ${esc(String(b.created_at || "").slice(0, 16).replace("T", " "))}${b.approved_by ? ` · Approved by ${esc(b.approved_by)}` : ""}${b.applied_by ? ` · Applied by ${esc(b.applied_by)}` : ""}${b.rolled_back_by ? ` · Rolled back by ${esc(b.rolled_back_by)}` : ""}</div>
        ${editable ? `<div class="wf-actions-row"><button type="submit" class="btn">Save header</button></div>` : ""}
      </form>
      <div class="wf-actions-row pb-actions">${actions.join("")}${b.status === "scheduled" ? `<span class="hint">Auto-applies on ${esc(b.effective_date)} when due.</span>` : ""}${b.status === "applied" ? `<span class="hint">Rollback restores previous SRP/Cost unless changed since apply.</span>` : ""}</div>
      <div class="pb-table-wrap"><table class="wf-assign-table pb-lines"><thead><tr><th>Aisle / UPC</th><th>Product</th><th>Base SRP / Cost</th><th>New SRP / Cost</th><th>Result</th>${editable ? "<th></th>" : ""}</tr></thead>
      <tbody>${(b.lines || []).map((l) => lineRow(b, l, editable)).join("") || `<tr><td colspan="${editable ? 6 : 5}" class="hint">No lines yet. Add a product below.</td></tr>`}</tbody></table></div>
      ${editable ? `<form id="pbAddLineForm" class="pb-form pb-add-line">
        <h3>Add price line</h3>
        <div class="pb-grid">
          <label>Aisle <select name="db_slug">
            <option value="" ${draft.db_slug === undefined || draft.db_slug === "" ? "selected" : ""}>Auto-detect aisle (by UPC)</option>
            ${aisles.map((a) => `<option value="${esc(a.slug || a.db_slug)}" ${draft.db_slug === (a.slug || a.db_slug) ? "selected" : ""}>${esc(a.label || a.slug)} [${esc(a.slug || a.db_slug)}]</option>`).join("")}
          </select></label>
          <label>UPC <input name="upc" required value="${esc(draft.upc || "")}" placeholder="e.g. 012000161001"></label>
          <label>New SRP <input name="new_srp" inputmode="decimal" value="${esc(draft.new_srp || "")}" placeholder="leave blank = unchanged"></label>
          <label>New Cost <input name="new_cost" inputmode="decimal" value="${esc(draft.new_cost || "")}" placeholder="leave blank = unchanged"></label>
        </div>
        <label>Line note <input name="note" maxlength="500" value="${esc(draft.note || "")}"></label>
        <div class="wf-actions-row"><button type="submit" class="btn primary">Add line</button></div>
        <div class="hint">Product is looked up by UPC in the selected aisle — leave Aisle on Auto-detect to find it automatically. Only entered price fields are changed; all other product fields are preserved. Failed entries stay in the form so you can correct them.</div>
      </form>` : ""}`;
  }
  function render() {
    if (!$("#pbModal")) return;
    const hint = $("#pbHint"); if (hint) hint.textContent = state.detail ? `Batch #${state.detail.id}` : "Staged SRP/Cost changes with approval, scheduling and rollback";
    const notice = $("#pbNotice");
    if (notice) {
      notice.textContent = state.loading && !state.notice ? "Working…" : state.notice;
      notice.className = "wf-notice" + (state.noticeErr ? " error" : "") + (state.notice ? " show" : "");
    }
    const body = $("#pbBody");
    if (body) body.innerHTML = state.loading && !state.detail && !state.batches.length ? `<div class="wf-empty">Loading price batches…</div>` : state.detail ? detailHtml() : state.creating ? newFormHtml() : listHtml();
  }

  async function syncSessionAndHeader() {
    await refreshSession();
  }
  function init() {
    ensureModal();
    window.addEventListener("wf-session", (ev) => { state.session = (ev.detail && ev.detail.authenticated) ? ev.detail : null; syncHeader(); });
    document.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && $("#pbModal") && !$("#pbModal").classList.contains("hidden")) closeModal(); });
    syncSessionAndHeader();
    setInterval(() => { if (!state.session) syncSessionAndHeader(); else syncHeader(); }, 2500);
  }
  window.StorePriceBatches = { open: openModal, refresh: loadList, getSession: () => state.session };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
