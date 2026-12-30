// Shared multi-user workflow UI for /inventory/ and /spoilage/.
// Injects Inbox / Tasks / Users buttons into the header and manages tasks,
// @mention notes, activity/conflict inbox, roles and per-aisle permissions.
(function () {
  "use strict";
  const state = {
    session: null,
    tab: "inbox",
    notice: "",
    noticeIsError: false,
    inbox: null,
    inboxShowRead: false,
    tasks: [],
    filters: { status: "active", task_type: "", db_slug: "", assignee: "" },
    directory: [],
    directoryLoaded: false,
    taskForm: null,
    taskView: null,
    notes: [],
    usersData: null,
    userForm: null,
    accessLog: null,
    accessKind: "all",
    accessQuery: "",
    loading: false,
  };
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
  const esc = (v) => String(v === null || v === undefined ? "" : v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const TYPE_LABELS = { counts: "Counts", markdowns: "Markdowns", planogram_reset: "Aisle reset", receiving: "Receiving", custom: "Custom" };
  const STATUS_LABELS = { open: "Open", in_progress: "In progress", blocked: "Blocked", done: "Finished" };
  const PRIORITY_LABELS = { low: "Low", normal: "Normal", high: "High", urgent: "Urgent" };
  const KIND_LABELS = { task_assigned: "Assignment", task_updated: "Task update", task_comment: "Task note", mention: "Mention", conflict: "Conflict", activity: "Activity" };
  const ROLE_LABELS = { admin: "Admin", manager: "Manager", staff: "Staff", readonly: "Read-only" };

  function setNotice(msg, isError = false) {
    state.notice = msg || "";
    state.noticeIsError = Boolean(isError);
  }

  async function api(url, opts = {}) {
    const init = { method: opts.method || "GET", credentials: "same-origin", headers: { ...(opts.headers || {}) } };
    if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    let resp;
    try { resp = await fetch(url, init); }
    catch (err) {
      const e = new Error("Network error — check your connection."); e.offline = true; throw e;
    }
    let data = null;
    try { data = await resp.json(); } catch (_) { data = null; }
    if (!resp.ok) {
      const e = new Error((data && (data.message || data.error)) || `Request failed (${resp.status})`);
      e.status = resp.status; e.data = data || {};
      throw e;
    }
    return data || {};
  }

  function currentUser() {
    return state.session && state.session.user ? state.session.user : {};
  }
  function canManageTasks() {
    return Boolean(state.session && state.session.permissions && state.session.permissions.canManageTasks);
  }
  function canManageUsers() {
    return Boolean(state.session && state.session.permissions && state.session.permissions.canManageUsers);
  }
  function isAdmin() {
    return currentUser().role === "admin" || currentUser().via_token === true;
  }
  function aisleAccess(slug) {
    const s = state.session;
    if (!s) return "manage";
    const u = s.user || {};
    if (u.role === "admin" || u.via_token) return "manage";
    if (!s.aisles_restricted) return u.role === "manager" ? "manage" : (u.role === "staff" ? "write" : "read");
    const found = (s.aisles || []).find((a) => a.slug === slug);
    return found ? found.access : "none";
  }
  function aisleLabel(slug) {
    if (!slug) return "Store-wide";
    const found = state.session && (state.session.aisles || []).find((a) => a.slug === slug);
    return found ? found.label || slug : slug;
  }
  function isAssignee(task) {
    const u = currentUser();
    return Boolean((task.assignee_user_id && Number(task.assignee_user_id) === Number(u.id || 0)) ||
      (task.assignee_username && String(task.assignee_username).toLowerCase() === String(u.username || "").toLowerCase()));
  }
  function canStatus(task) {
    if (canManageTasks()) return true;
    return isAssignee(task);
  }
  function unreadCount() {
    return state.inbox ? Number(state.inbox.unread_count || 0) : 0;
  }
  function updateBadge() {
    const badge = $("#wfUnreadBadge");
    if (!badge) return;
    const n = unreadCount();
    badge.textContent = n > 99 ? "99+" : String(n);
    badge.classList.toggle("hidden", n <= 0);
  }
  function timeLabel(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  const sessionListeners = [];
  function emitSession() {
    try { window.dispatchEvent(new CustomEvent("wf-session", { detail: state.session })); } catch (_) { /* ignore */ }
  }

  // ---------------------------------------------------------------------------
  // Header buttons + modal shell
  // ---------------------------------------------------------------------------
  function ensureHeaderButtons() {
    const right = $(".header-right");
    if (!right || !state.session) return;
    if ($("#wfHeaderActions")) return;
    const wrap = document.createElement("div");
    wrap.id = "wfHeaderActions";
    wrap.className = "wf-header-actions";
    wrap.innerHTML =
      `<button class="btn wf-btn" type="button" data-wf-open="inbox">Inbox<span id="wfUnreadBadge" class="wf-badge hidden">0</span></button>` +
      `<button class="btn wf-btn" type="button" data-wf-open="tasks">Tasks</button>` +
      (canManageUsers() ? `<button class="btn wf-btn" type="button" data-wf-open="access">Access log</button>` : "") +
      (canManageUsers() ? `<button class="btn wf-btn" type="button" data-wf-open="users">Users</button>` : "");
    wrap.addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-wf-open]");
      if (!btn) return;
      ev.preventDefault();
      openModal(btn.getAttribute("data-wf-open"));
    });
    const logout = $("#logoutBtn", right);
    if (logout) right.insertBefore(wrap, logout); else right.appendChild(wrap);
    updateBadge();
  }

  function removeHeaderButtons() {
    const el = $("#wfHeaderActions");
    if (el) el.remove();
  }

  function ensureModal() {
    if ($("#wfModal")) return;
    const modal = document.createElement("div");
    modal.id = "wfModal";
    modal.className = "modal hidden";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "wfModalTitle");
    modal.innerHTML =
      `<div class="modal-card wf-card">
        <div class="wf-head">
          <div>
            <h2 id="wfModalTitle">Store workflow</h2>
            <div id="wfUserHint" class="hint"></div>
          </div>
          <button class="btn" type="button" data-wf-close>Close</button>
        </div>
        <div class="wf-tabs" id="wfTabs"></div>
        <div id="wfNotice" class="wf-notice"></div>
        <div class="wf-body" id="wfBody"></div>
      </div>`;
    document.body.appendChild(modal);
    modal.addEventListener("click", (ev) => {
      if (ev.target === modal) { closeModal(); return; }
      const close = ev.target.closest("[data-wf-close]");
      if (close) { closeModal(); return; }
      const tabBtn = ev.target.closest("[data-wf-tab]");
      if (tabBtn) {
        state.tab = tabBtn.getAttribute("data-wf-tab");
        state.notice = "";
        state.taskForm = null;
        state.userForm = null;
        renderTabs();
        loadActiveTab();
        return;
      }
      handleBodyClick(ev);
    });
    modal.addEventListener("change", handleBodyChange);
    modal.addEventListener("submit", handleBodySubmit);
    modal.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && ev.target && ev.target.matches && ev.target.matches("[data-wf-access-search]")) {
        ev.preventDefault();
        state.accessQuery = String(ev.target.value || "");
        if (state.tab === "access") loadActiveTab();
      }
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && !modal.classList.contains("hidden") && !$("#productModal")?.classList.contains("open")) closeModal();
    });
  }

  function renderTabs() {
    const tabs = $("#wfTabs");
    if (!tabs) return;
    const defs = [
      ["inbox", "Inbox", unreadCount()],
      ["tasks", "Tasks", null],
      ["activity", "Activity", null],
    ];
    if (canManageUsers()) defs.push(["access", "Access log", null]);
    if (canManageUsers()) defs.push(["users", "Admin / Users", null]);
    tabs.innerHTML = defs.map(([id, label, count]) =>
      `<button type="button" class="wf-tab${state.tab === id ? " active" : ""}" data-wf-tab="${id}">${esc(label)}${count ? `<span class="wf-tab-count">(${count})</span>` : ""}</button>`
    ).join("");
    const hint = $("#wfUserHint");
    if (hint && state.session) {
      const u = currentUser();
      hint.textContent = `${u.display_name || u.username || "User"} · ${ROLE_LABELS[u.role] || u.role || ""}` +
        (state.session.aisles_restricted ? ` · ${(state.session.aisles || []).length} aisle(s) assigned` : " · all aisles");
    }
    const notice = $("#wfNotice");
    if (notice) {
      notice.textContent = state.notice || "";
      notice.className = "wf-notice" + (state.noticeIsError ? " wf-error" : "");
    }
  }

  function openModal(tab = "inbox") {
    ensureModal();
    state.tab = tab;
    state.notice = "";
    state.taskForm = null;
    state.userForm = null;
    const modal = $("#wfModal");
    modal.classList.remove("hidden");
    modal.style.display = "";
    renderTabs();
    loadActiveTab();
  }
  function closeModal(silent = false) {
    const modal = $("#wfModal");
    if (!modal) return;
    modal.classList.add("hidden");
    modal.style.display = "none";
    state.taskForm = null;
    state.taskView = null;
    state.userForm = null;
    if (!silent) state.notice = "";
  }

  function render() {
    renderTabs();
    const body = $("#wfBody");
    if (!body) return;
    if (state.loading) { body.innerHTML = `<div class="wf-empty">Loading…</div>`; return; }
    if (state.tab === "inbox") body.innerHTML = inboxHtml();
    else if (state.tab === "tasks") body.innerHTML = tasksHtml();
    else if (state.tab === "activity") body.innerHTML = activityHtml();
    else if (state.tab === "access") body.innerHTML = accessHtml();
    else if (state.tab === "users") body.innerHTML = usersHtml();
    else body.innerHTML = `<div class="wf-empty">Nothing here.</div>`;
  }

  function renderLoading() {
    state.loading = true;
    render();
  }
  function renderLoaded() {
    state.loading = false;
    render();
  }

  async function loadActiveTab() {
    if (!state.session) return;
    renderLoading();
    try {
      if (state.tab === "inbox") await loadInbox();
      else if (state.tab === "tasks") await loadTasks();
      else if (state.tab === "activity") await loadActivity();
      else if (state.tab === "access") await loadAccessLog();
      else if (state.tab === "users") await loadUsers();
    } catch (err) {
      setNotice(err.message || "Could not load workflow data.", true);
      if (err.status === 401) { refreshSession(); }
    } finally {
      renderLoaded();
    }
  }

  // ---------------------------------------------------------------------------
  // Inbox + Activity
  // ---------------------------------------------------------------------------
  async function loadInbox() {
    const suffix = state.inboxShowRead ? "" : "&unread_only=1";
    state.inbox = await api(`/api/workflow/inbox?limit=100${suffix}`);
    updateBadge();
  }
  async function refreshUnread() {
    if (!state.session) return;
    try {
      const data = await api("/api/workflow/inbox?limit=1");
      state.inbox = data;
      updateBadge();
    } catch (_) { /* ignore */ }
  }
  function notificationHtml(n) {
    const kind = n.kind || "activity";
    const unread = !n.read_at;
    return `<div class="wf-item ${esc(kind)} ${unread ? "unread" : ""}">
      <div class="wf-item-head">
        <div>
          <div class="wf-title">${esc(n.title)}</div>
          <div class="wf-meta"><span class="wf-pill ${esc(kind)}">${esc(KIND_LABELS[kind] || kind)}</span> · ${esc(n.actor_name || "System")} · ${esc(timeLabel(n.created_at))}${n.queue_note ? "" : ""}${n.emailed_at ? " · emailed" : ""}</div>
        </div>
        <div class="wf-actions-row">
          ${n.task_id ? `<button type="button" class="btn wf-btn" data-wf-open-task="${n.task_id}">Open task</button>` : ""}
          ${unread ? `<button type="button" class="btn wf-btn" data-wf-mark-read="${n.id}">Mark read</button>` : ""}
        </div>
      </div>
      ${n.body ? `<div class="wf-body-text">${esc(n.body)}</div>` : ""}
    </div>`;
  }
  function inboxHtml() {
    const data = state.inbox || { notifications: [], activity: [], unread_count: 0 };
    const notifs = data.notifications || [];
    return `<div class="wf-toolbar">
        <button type="button" class="btn wf-btn" data-wf-mark-all ${data.unread_count ? "" : "disabled"}>Mark all read</button>
        <button type="button" class="btn wf-btn" data-wf-toggle-read>${state.inboxShowRead ? "Show unread only" : "Show read"}</button>
        <button type="button" class="btn wf-btn" data-wf-refresh>Refresh</button>
        <span class="hint wf-grow">${esc(data.unread_count || 0)} unread · ${state.inboxShowRead ? "all notifications" : "unread notifications"} · finished-task notifications clear automatically</span>
      </div>
      <div class="wf-list">${notifs.length ? notifs.map(notificationHtml).join("") : `<div class="wf-empty">${state.inboxShowRead ? "No notifications yet." : "Inbox is clear — unread assignments, @mentions, task notes and edit conflicts will appear here."}</div>`}</div>`;
  }

  async function loadActivity() {
    const data = await api("/api/activity?limit=100");
    state.activity = data.entries || [];
  }
  function activityHtml() {
    const entries = state.activity || [];
    if (!entries.length) return `<div class="wf-empty">No recent activity visible to your aisles.</div>`;
    return `<div class="wf-toolbar"><button type="button" class="btn wf-btn" data-wf-refresh>Refresh</button><span class="hint wf-grow">Activity relevant to your aisle access (latest 100)</span></div>
      <div class="wf-list">${entries.map((e) => `<div class="wf-item">
        <div class="wf-item-head"><div><div class="wf-title">${esc(e.action || "activity")}${e.target ? ` · ${esc(e.target)}` : ""}</div>
        <div class="wf-meta">${esc(e.actor || "System")}${e.actor_role ? ` (${esc(ROLE_LABELS[e.actor_role] || e.actor_role)})` : ""} · ${esc(timeLabel(e.at))}${e.db_slug ? ` · ${esc(aisleLabel(e.db_slug))}` : ""}</div></div></div>
        ${e.detail ? `<div class="wf-body-text">${esc(e.detail)}</div>` : ""}
      </div>`).join("")}</div>`;
  }

  // ---------------------------------------------------------------------------
  // Admin-only site access log (page loads + global changes)
  // ---------------------------------------------------------------------------
  async function loadAccessLog() {
    const params = new URLSearchParams({ limit: "300" });
    if (state.accessKind && state.accessKind !== "all") params.set("kind", state.accessKind);
    if (state.accessQuery && state.accessQuery.trim()) params.set("q", state.accessQuery.trim());
    state.accessLog = await api("/api/admin/access-log?" + params.toString());
  }
  function accessEventTitle(e) {
    if (e.source === "access") {
      const label = e.action === "login" ? "Sign in" : "Page load";
      return `${label} \u00b7 ${e.page || e.path || "page"}`;
    }
    return `${e.action || "Activity"}${e.target ? ` \u00b7 ${e.target}` : ""}`;
  }
  function accessHtml() {
    const data = state.accessLog || { entries: [], counts: {} };
    const entries = data.entries || [];
    const counts = data.counts || {};
    const rows = entries.map((e) => {
      const isAccess = e.source === "access";
      const meta = [
        e.actor || "Unknown",
        ROLE_LABELS[e.actor_role] || e.actor_role || "",
        timeLabel(e.at),
      ].filter(Boolean);
      if (e.device) meta.push(`device: ${e.device}`);
      if (!isAccess && e.db_slug) meta.push(aisleLabel(e.db_slug));
      if (isAccess && e.path) meta.push(e.path);
      const detail = [];
      if (!isAccess && e.detail) detail.push(e.detail);
      if (isAccess && e.client_ip) detail.push(`IP ${e.client_ip}`);
      if (isAccess && e.user_agent) detail.push(e.user_agent);
      return `<div class="wf-item">
        <div class="wf-item-head"><div><div class="wf-title"><span class="wf-access-tag${isAccess ? "" : " changes"}">${isAccess ? "Site access" : "Change"}</span>${esc(accessEventTitle(e))}</div>
        <div class="wf-meta">${meta.map((x) => esc(x)).join(" \u00b7 ")}</div></div></div>
        ${detail.length ? `<div class="wf-body-text">${detail.map((x) => esc(x)).join(" \u00b7 ")}</div>` : ""}
      </div>`;
    }).join("");
    return `<div class="wf-toolbar wf-access-filters">
      <button type="button" class="btn wf-btn" data-wf-refresh>Refresh</button>
      <label>Show <select data-wf-access-kind>
        <option value="all"${state.accessKind === "all" ? " selected" : ""}>Site access + changes</option>
        <option value="access"${state.accessKind === "access" ? " selected" : ""}>Site access only</option>
        <option value="changes"${state.accessKind === "changes" ? " selected" : ""}>Changes only</option>
      </select></label>
      <input type="search" data-wf-access-search value="${esc(state.accessQuery)}" placeholder="Filter user, action, target, details… (Enter)">
      <span class="hint wf-grow">Admin only · ${Number(counts.access || 0)} access · ${Number(counts.changes || 0)} changes</span>
    </div>
    <div class="wf-list">${rows || `<div class="wf-empty">No site access or change log entries yet.</div>`}</div>`;
  }

  // ---------------------------------------------------------------------------
  // Tasks + notes/@mentions
  // ---------------------------------------------------------------------------
  async function ensureDirectory() {
    if (state.directoryLoaded) return;
    try {
      const data = await api("/api/workflow/directory");
      state.directory = data.users || [];
      state.directoryLoaded = true;
    } catch (_) { state.directory = []; }
  }
  async function loadTasks() {
    await ensureDirectory();
    const f = state.filters;
    const params = new URLSearchParams();
    if (f.status === "all") params.set("include_done", "1");
    else if (f.status && f.status !== "active") params.set("status", f.status);
    if (f.task_type) params.set("task_type", f.task_type);
    if (f.db_slug) params.set("db_slug", f.db_slug);
    if (f.assignee) params.set("assignee", f.assignee);
    params.set("limit", "300");
    const data = await api(`/api/workflow/tasks?${params.toString()}`);
    state.tasks = data.tasks || [];
    if (state.taskForm && state.taskForm.mode === "edit") {
      const fresh = state.tasks.find((t) => t.id === state.taskForm.task.id);
      if (fresh) state.taskForm.task = fresh;
    }
    if (state.taskView) {
      const fresh = state.tasks.find((t) => t.id === state.taskView.id);
      if (fresh) state.taskView = fresh;
      await loadTaskNotes(state.taskView.id);
    }
  }
  async function loadTaskNotes(taskId) {
    const data = await api(`/api/workflow/notes?task_id=${Number(taskId)}&limit=100`);
    state.notes = data.notes || [];
  }

  function assigneeOptions(selectedId, includeBlank = true) {
    const opts = includeBlank ? [`<option value="">Unassigned</option>`] : [];
    for (const u of state.directory) {
      opts.push(`<option value="${Number(u.id)}" ${Number(selectedId) === Number(u.id) ? "selected" : ""}>${esc(u.display_name || u.username)} (@${esc(u.username)})</option>`);
    }
    return opts.join("");
  }
  function aisleOptions(selected, includeBlank = true) {
    const opts = includeBlank ? [`<option value="">Store-wide / no aisle</option>`] : [];
    for (const a of (state.session?.aisles || [])) {
      opts.push(`<option value="${esc(a.slug)}" ${selected === a.slug ? "selected" : ""}>${esc(a.label || a.slug)}</option>`);
    }
    return opts.join("");
  }
  function taskFormHtml() {
    if (!state.taskForm) return "";
    const editing = state.taskForm.mode === "edit";
    const t = editing ? state.taskForm.task : {};
    return `<form class="wf-form" id="wfTaskForm" data-task-id="${editing ? Number(t.id) : ""}">
      <h3>${editing ? "Edit task" : "New task"}</h3>
      <div class="wf-form-grid">
        <label class="wf-full">Title
          <input type="text" name="title" maxlength="200" required value="${esc(t.title || "")}" placeholder="e.g. Count Dairy shelf/backstock">
        </label>
        <label>Type
          <select name="task_type">${Object.entries(TYPE_LABELS).map(([k, v]) => `<option value="${k}" ${((t.task_type || "custom") === k) ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
        </label>
        <label>Status
          <select name="status">${Object.entries(STATUS_LABELS).map(([k, v]) => `<option value="${k}" ${((t.status || "open") === k) ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
        </label>
        <label>Priority
          <select name="priority">${Object.entries(PRIORITY_LABELS).map(([k, v]) => `<option value="${k}" ${((t.priority || "normal") === k) ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
        </label>
        <label>Assignee
          <select name="assignee_user_id">${assigneeOptions(t.assignee_user_id || 0)}</select>
        </label>
        <label>Aisle
          <select name="db_slug">${aisleOptions(t.db_slug || "")}</select>
        </label>
        <label>Due date
          <input type="date" name="due_date" value="${esc(t.due_date || "")}">
        </label>
        <label>UPC / product (optional)
          <input type="text" name="upc" maxlength="80" value="${esc(t.upc || "")}" placeholder="0123456789012">
        </label>
        <label class="wf-full">Description
          <textarea name="description" maxlength="4000" placeholder="What needs doing, where, and any notes">${esc(t.description || "")}</textarea>
        </label>
      </div>
      <div class="wf-actions-row">
        <button type="submit" class="btn primary" ${state.taskForm.busy ? "disabled" : ""}>${editing ? "Save task" : "Create task"}</button>
        <button type="button" class="btn" data-wf-cancel-task-form>Cancel</button>
      </div>
    </form>`;
  }

  function notesHtml(task) {
    const notes = state.notes || [];
    const current = currentUser();
    const chips = state.directory.filter((u) => Number(u.id) !== Number(current.id || 0)).slice(0, 40);
    return `<div class="wf-form" id="wfNotesPanel">
      <h3>Notes &amp; @mentions</h3>
      <div class="wf-list" id="wfNotesList">
        ${notes.length ? notes.map((n) => `<div class="wf-note">
          <div class="wf-item-head"><div><strong>${esc(n.author_name || n.author_username || "User")}</strong><span class="wf-meta"> · ${esc(timeLabel(n.created_at))}</span></div>
            ${(Number(n.author_id) === Number(current.id || 0) || canManageTasks()) ? `<button type="button" class="btn wf-btn" data-wf-del-note="${n.id}">Delete</button>` : ""}
          </div>
          <div class="wf-body-text">${esc(n.body)}</div>
          ${(n.mentions || []).length ? `<div class="wf-meta">Mentions: ${(n.mentions || []).map((m) => `@${esc(m.username)}`).join(", ")}</div>` : ""}
        </div>`).join("") : `<div class="wf-empty">No notes yet. Add a note and use @username to notify someone.</div>`}
      </div>
      <form id="wfNoteForm" class="wf-full">
        <label class="wf-full">Add note
          <textarea id="wfNoteBody" name="body" maxlength="4000" placeholder="Add an update… use @username to mention a teammate"></textarea>
        </label>
        ${chips.length ? `<div class="wf-actions-row"><span class="hint">Mention:</span>${chips.map((u) => `<button type="button" class="wf-mention-chip" data-wf-mention="${esc(u.username)}">@${esc(u.username)}</button>`).join("")}</div>` : ""}
        <div class="wf-actions-row"><button type="submit" class="btn primary">Post note</button></div>
      </form>
    </div>`;
  }

  function taskCardHtml(t, compact = false) {
    const canEdit = canManageTasks();
    const mine = isAssignee(t);
    const canToggle = canStatus(t);
    const actions = [];
    if (!compact) {
      if (t.status !== "done" && !t.assignee_user_id) actions.push(`<button type="button" class="btn wf-btn" data-wf-claim="${t.id}">Claim</button>`);
      if (t.status !== "done" && t.assignee_user_id && (mine || canEdit)) actions.push(`<button type="button" class="btn wf-btn" data-wf-unclaim="${t.id}">Unclaim</button>`);
      if (canEdit) actions.push(`<button type="button" class="btn wf-btn" data-wf-edit-task="${t.id}">Edit</button>`);
      if (canEdit) actions.push(`<button type="button" class="btn wf-btn" data-wf-delete-task="${t.id}">Delete</button>`);
      actions.push(`<button type="button" class="btn wf-btn" data-wf-open-task="${t.id}">${state.taskView && state.taskView.id === t.id ? "Close notes" : (canToggle ? "Notes / details" : "Details")}</button>`);
    }
    const statusSelect = canToggle
      ? `<select data-wf-task-status="${t.id}" data-wf-rev="${Number(t.rev || 0)}" ${state.taskFormBusy ? "disabled" : ""}>${Object.entries(STATUS_LABELS).map(([k, v]) => `<option value="${k}" ${t.status === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>`
      : `<span class="wf-pill ${esc(t.status)}">${esc(STATUS_LABELS[t.status] || t.status)}</span>`;
    return `<div class="wf-item">
      <div class="wf-item-head">
        <div>
          <div class="wf-title">${esc(t.title)}</div>
          <div class="wf-meta">
            <span class="wf-pill ${esc(t.status)}">${esc(STATUS_LABELS[t.status] || t.status)}</span>
            <span class="wf-pill">${esc(TYPE_LABELS[t.task_type] || t.task_type)}</span>
            <span class="wf-pill ${esc(t.priority)}">${esc(PRIORITY_LABELS[t.priority] || t.priority)}</span>
            ${esc(aisleLabel(t.db_slug))}${t.assignee_name || t.assignee_username ? ` · ${esc(t.assignee_name || t.assignee_username)}` : " · unassigned"}${t.due_date ? ` · due ${esc(t.due_date)}` : ""}${t.upc ? ` · UPC ${esc(t.upc)}` : ""}
          </div>
          <div class="wf-meta">Created by ${esc(t.created_by_name || t.created_by || "User")} · ${esc(timeLabel(t.created_at))}${t.completed_by ? ` · completed by ${esc(t.completed_by)} (${esc(timeLabel(t.completed_at))})` : ""}</div>
        </div>
        <div class="wf-actions-row">${statusSelect}</div>
      </div>
      ${t.description ? `<div class="wf-body-text">${esc(t.description)}</div>` : ""}
      ${!compact && actions.length ? `<div class="wf-actions-row">${actions.join("")}</div>` : ""}
    </div>`;
  }

  function tasksHtml() {
    const f = state.filters;
    const statuses = [["active", "Active tasks (not finished)"], ["open", "Open"], ["in_progress", "In progress"], ["blocked", "Blocked"], ["done", "Finished tasks"], ["all", "All tasks"]];
    const types = [["", "All types"], ...Object.entries(TYPE_LABELS)];
    const realAssigneeOpts = [`<option value="">All assignees</option>`, ...state.directory.map((u) => `<option value="${esc(u.username)}" ${f.assignee === u.username ? "selected" : ""}>${esc(u.display_name || u.username)}</option>`)];
    const aisleOpts = [`<option value="">All accessible aisles</option>`, ...(state.session?.aisles || []).map((a) => `<option value="${esc(a.slug)}" ${f.db_slug === a.slug ? "selected" : ""}>${esc(a.label || a.slug)}</option>`)];
    return `<div class="wf-toolbar">
        <select data-wf-filter="status">${statuses.map(([k, v]) => `<option value="${k}" ${f.status === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
        <select data-wf-filter="task_type">${types.map(([k, v]) => `<option value="${k}" ${f.task_type === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
        <select data-wf-filter="assignee">${realAssigneeOpts.join("")}</select>
        <select data-wf-filter="db_slug">${aisleOpts.join("")}</select>
        <span class="wf-grow"></span>
        <button type="button" class="btn wf-btn${f.status === "done" ? " primary" : ""}" data-wf-show-finished>${f.status === "done" ? "Back to active tasks" : "Finished tasks"}</button>
        ${canManageTasks() ? `<button type="button" class="btn primary wf-btn" data-wf-new-task>New task</button>` : ""}
        <button type="button" class="btn wf-btn" data-wf-refresh>Refresh</button>
      </div>
      ${taskFormHtml()}
      ${state.taskView ? `<div class="wf-form">
        <div class="wf-item-head"><h3 style="margin:0">${esc(state.taskView.title)}</h3><button type="button" class="btn wf-btn" data-wf-close-task>Close details</button></div>
        ${taskCardHtml(state.taskView, true)}
        ${notesHtml(state.taskView)}
      </div>` : ""}
      <div class="wf-list">
        ${state.tasks.length ? state.tasks.map((t) => taskCardHtml(t)).join("") : `<div class="wf-empty">No tasks${f.status === "active" ? " — finished tasks are hidden; choose Finished tasks (or All tasks) to see them" : ""}${f.status === "done" ? " marked finished yet" : ""}.${canManageTasks() ? " Use New task to assign counts, markdowns, aisle resets or receiving." : " Tasks assigned to your aisles will appear here."}</div>`}
      </div>`;
  }

  async function patchTask(task, body) {
    const payload = { ...body };
    if (task && payload.base_rev === undefined) payload.base_rev = task.rev;
    try {
      const res = await api(`/api/workflow/tasks/${Number(task.id)}`, { method: "PATCH", body: payload });
      return res;
    } catch (err) {
      if (err.status === 409 && err.data && err.data.task) {
        throw new Error(err.data.message || "Task changed on another device — reload and try again.");
      }
      throw err;
    }
  }

  // ---------------------------------------------------------------------------
  // Admin users + per-aisle permissions
  // ---------------------------------------------------------------------------
  async function loadUsers() {
    state.usersData = await api("/api/workflow/users");
  }
  function userPermissionsHtml(u) {
    const catalog = (state.usersData && state.usersData.permission_catalog) || [];
    const defaults = (state.usersData && state.usersData.permission_defaults) || {};
    const role = (u && u.role) || "staff";
    const roleDefaults = defaults[role] || {};
    const effective = (u && u.permissions) || {};
    let html = `<div class="wf-full" style="margin:10px 0 2px;font-weight:600">Individual permissions <span class="hint">(toggles override the role defaults for this user)</span></div>`;
    html += `<div class="wf-full wf-perm-grid" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:3px 16px;max-height:280px;overflow:auto;border:1px solid var(--border,#d9d9d9);border-radius:8px;padding:8px 10px;background:rgba(127,127,127,0.04)">`;
    let currentGroup = "";
    for (const item of catalog) {
      if (item.group !== currentGroup) {
        currentGroup = item.group;
        html += `<div class="hint" style="grid-column:1/-1;font-weight:600;margin-top:6px">${esc(currentGroup)}</div>`;
      }
      const checked = Object.prototype.hasOwnProperty.call(effective, item.key)
        ? effective[item.key] : roleDefaults[item.key];
      html += `<label class="wf-check" title="${esc(item.description || "")}" style="margin:0;font-weight:400"><input type="checkbox" name="perm_${esc(item.key)}" data-perm-key="${esc(item.key)}" ${checked ? "checked" : ""}> ${esc(item.label)}</label>`;
    }
    html += `</div>`;
    return html;
  }

  function userFormHtml() {
    if (!state.userForm) return "";
    const editing = state.userForm.mode === "edit";
    const u = editing ? state.userForm.user : {};
    const dbs = state.usersData?.databases || [];
    const assigns = editing ? Object.fromEntries((u.aisles || []).map((a) => [a.db_slug, a.access])) : {};
    const accessOpts = (sel) => ["none", "read", "write", "manage"].map((a) =>
      `<option value="${a}" ${((sel || "none") === a) ? "selected" : ""}>${a === "none" ? "No access" : esc(a[0].toUpperCase() + a.slice(1))}</option>`).join("");
    return `<form class="wf-form" id="wfUserForm" data-user-id="${editing ? Number(u.id) : ""}">
      <h3>${editing ? `Edit ${esc(u.username || "user")}` : "Create user"}</h3>
      <div class="wf-form-grid">
        ${editing ? "" : `<label>Username
          <input type="text" name="username" maxlength="100" required autocomplete="off" placeholder="e.g. jsmith">
        </label>`}
        <label>Display name
          <input type="text" name="display_name" maxlength="80" value="${esc(u.display_name || "")}" placeholder="Name shown on tasks/notes">
        </label>
        ${editing ? `<label>Role
          <select name="role" data-wf-role-select>${Object.entries(ROLE_LABELS).map(([k, v]) => `<option value="${k}" ${((u.role || "staff") === k) ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
        </label>` : `<label>Role
          <select name="role" data-wf-role-select>${["staff", "manager", "admin", "readonly"].map((k) => `<option value="${k}" ${k === "staff" ? "selected" : ""}>${esc(ROLE_LABELS[k])}</option>`).join("")}</select>
        </label>
        <label>Password ${editing ? "(leave blank to keep current)" : ""}
          <input type="password" name="password" minlength="6" maxlength="200" autocomplete="new-password" ${editing ? "" : "required"} placeholder="At least 6 characters">
        </label>`}
        <label>Email for optional notifications
          <input type="email" name="email" maxlength="200" value="${esc(u.email || "")}" placeholder="name@example.com">
        </label>
        <label class="wf-check"><input type="checkbox" name="notify_email" ${u.notify_email !== false ? "checked" : ""}> Email notifications (assignments, mentions, updates, conflicts)</label>
        ${editing ? `<label class="wf-check"><input type="checkbox" name="active" ${u.active ? "checked" : ""}> Active account</label>
          <label class="wf-check"><input type="checkbox" name="must_change_password" ${u.must_change_password ? "checked" : ""}> Require password change at next login</label>` : `<label class="wf-check"><input type="checkbox" name="must_change_password" checked> Require password change at next login</label>`}
        <label class="wf-check wf-full"><input type="checkbox" name="aisles_restricted" ${u.aisles_restricted ? "checked" : ""}> Restrict this user to selected aisles (unchecked = historical role defaults / all aisles)</label>
      </div>
      ${userPermissionsHtml(u)}
      <div class="hint" style="margin:8px 0 4px">Per-aisle access: <strong>None</strong> hides the aisle, <strong>Read</strong> allows viewing, <strong>Write</strong> allows stock edits, <strong>Manage</strong> allows write + task management. Admins always have all aisles; read-only accounts cap at Read; staff cap at Write.</div>
      <div style="overflow:auto"><table class="wf-assign-table">
        <thead><tr><th>Inventory aisle database</th><th>Access</th></tr></thead>
        <tbody>${dbs.map((d) => `<tr><td>${esc(d.label || d.slug)} <span class="hint mono">${esc(d.slug)}</span></td><td><select name="aisle_${esc(d.slug)}">${accessOpts(assigns[d.slug] || "none")}</select></td></tr>`).join("")}</tbody>
      </table></div>
      <div class="wf-actions-row">
        <button type="submit" class="btn primary">${editing ? "Save user" : "Create user"}</button>
        <button type="button" class="btn" data-wf-cancel-user-form>Cancel</button>
      </div>
    </form>`;
  }
  function usersHtml() {
    const data = state.usersData || { users: [], databases: [] };
    return `<div class="wf-toolbar">
        <button type="button" class="btn primary wf-btn" data-wf-new-user>Create user</button>
        <button type="button" class="btn wf-btn" data-wf-refresh>Refresh</button>
        <span class="hint wf-grow">Admin: roles, per-aisle read/write/manage, email notifications. At least one active admin is kept.</span>
      </div>
      ${userFormHtml()}
      <div class="wf-list">${(data.users || []).map((u) => `<div class="wf-item">
        <div class="wf-item-head">
          <div>
            <div class="wf-title">${esc(u.display_name || u.username)} <span class="hint">@${esc(u.username)}</span>${u.active ? "" : ` <span class="wf-pill blocked">Inactive</span>`}</div>
            <div class="wf-meta"><span class="wf-pill">${esc(ROLE_LABELS[u.role] || u.role)}</span> · ${esc(u.email || "no email")} · ${u.notify_email ? "email on" : "email off"} · ${u.aisles_restricted ? `${(u.aisles || []).length} aisle(s): ${(u.aisles || []).map((a) => `${a.db_slug} (${a.access})`).join(", ") || "none"}` : "unrestricted aisles"}</div>
          </div>
          <div class="wf-actions-row"><button type="button" class="btn wf-btn" data-wf-edit-user="${Number(u.id)}">Edit</button></div>
        </div>
      </div>`).join("") || `<div class="wf-empty">No users.</div>`}</div>`;
  }

  // ---------------------------------------------------------------------------
  // Event delegation
  // ---------------------------------------------------------------------------
  async function handleBodyClick(ev) {
    const t = ev.target;
    const clickAttr = (name) => {
      const el = t.closest(`[${name}]`);
      return el ? el.getAttribute(name) : null;
    };
    if (t.closest("[data-wf-refresh]")) { loadActiveTab(); return; }
    if (t.closest("[data-wf-show-finished]")) {
      state.filters.status = state.filters.status === "done" ? "active" : "done";
      state.taskView = null;
      state.notes = [];
      try { renderLoading(); await loadTasks(); } catch (err) { setNotice(err.message, true); }
      renderLoaded();
      return;
    }
    if (t.closest("[data-wf-new-task]")) {
      state.taskForm = { mode: "new", busy: false }; state.taskView = null; state.notes = []; render();
      return;
    }
    const editTaskId = clickAttr("data-wf-edit-task");
    if (editTaskId) {
      await ensureDirectory();
      const task = state.tasks.find((x) => x.id === Number(editTaskId)) || state.taskView;
      if (task) { state.taskForm = { mode: "edit", task, busy: false }; render(); }
      return;
    }
    if (t.closest("[data-wf-cancel-task-form]")) { state.taskForm = null; state.notice = ""; render(); return; }
    if (t.closest("[data-wf-close-task]")) { state.taskView = null; state.notes = []; state.taskForm = null; render(); return; }
    const openTaskId = clickAttr("data-wf-open-task");
    if (openTaskId) {
      const id = Number(openTaskId);
      if (state.taskView && state.taskView.id === id && state.tab === "tasks") {
        state.taskView = null; state.notes = []; render(); return;
      }
      state.tab = "tasks";
      state.taskForm = null;
      renderLoading();
      try {
        if (state.tab === "tasks" && !state.tasks.length) await loadTasks();
        let found = state.tasks.find((x) => x.id === id) || null;
        if (!found) {
          try {
            const res = await api(`/api/workflow/tasks/${id}`);
            found = res.task;
          } catch (_) { /* fall through */ }
        }
        if (found) {
          state.taskView = found;
          await loadTaskNotes(id);
        } else {
          setNotice("That task is no longer available to your account.", true);
        }
      } catch (err) { setNotice(err.message, true); }
      state.loading = false;
      render();
      return;
    }
    const claimId = clickAttr("data-wf-claim");
    if (claimId) {
      const task = state.tasks.find((x) => x.id === Number(claimId));
      if (!task) return;
      try { await patchTask(task, { action: "claim" }); setNotice("Task claimed."); await loadTasks(); }
      catch (err) { setNotice(err.message, true); }
      render(); return;
    }
    const unclaimId = clickAttr("data-wf-unclaim");
    if (unclaimId) {
      const task = state.tasks.find((x) => x.id === Number(unclaimId));
      if (!task) return;
      try { await patchTask(task, { action: "unclaim" }); setNotice("Task released back to Open."); await loadTasks(); }
      catch (err) { setNotice(err.message, true); }
      render(); return;
    }
    const delTaskId = clickAttr("data-wf-delete-task");
    if (delTaskId) {
      if (!window.confirm("Delete this task? This hides it from the task list.")) return;
      try {
        renderLoading();
        await api(`/api/workflow/tasks/${Number(delTaskId)}`, { method: "DELETE" });
        if (state.taskView && state.taskView.id === Number(delTaskId)) state.taskView = null;
        setNotice("Task deleted.");
        await loadTasks();
      } catch (err) { setNotice(err.message, true); }
      state.loading = false;
      render(); return;
    }
    const delNoteId = clickAttr("data-wf-del-note");
    if (delNoteId) {
      if (!window.confirm("Delete this note?")) return;
      try {
        renderLoading();
        await api(`/api/workflow/notes/${Number(delNoteId)}`, { method: "DELETE" });
        if (state.taskView) await loadTaskNotes(state.taskView.id);
        setNotice("Note deleted.");
      } catch (err) { setNotice(err.message, true); }
      state.loading = false;
      render(); return;
    }
    const mention = clickAttr("data-wf-mention");
    if (mention) {
      const ta = $("#wfNoteBody");
      if (ta) {
        const start = ta.selectionStart ?? ta.value.length;
        const end = ta.selectionEnd ?? ta.value.length;
        const insert = `@${mention} `;
        const next = ta.value.slice(0, start) + insert + ta.value.slice(end);
        ta.value = next;
        ta.focus();
        const pos = start + insert.length;
        try { ta.setSelectionRange(pos, pos); } catch (_) { /* ignore */ }
      }
      return;
    }
    const markId = clickAttr("data-wf-mark-read");
    if (markId) {
      try { await api("/api/workflow/inbox/read", { method: "POST", body: { ids: [Number(markId)] } }); await loadInbox(); setNotice("Marked read."); }
      catch (err) { setNotice(err.message, true); }
      render(); return;
    }
    if (t.closest("[data-wf-mark-all]")) {
      try { await api("/api/workflow/inbox/read", { method: "POST", body: { all: true } }); await loadInbox(); setNotice("All notifications marked read."); }
      catch (err) { setNotice(err.message, true); }
      render(); return;
    }
    if (t.closest("[data-wf-toggle-read]")) {
      state.inboxShowRead = !state.inboxShowRead;
      try { await loadInbox(); } catch (err) { setNotice(err.message, true); }
      render(); return;
    }
    if (t.closest("[data-wf-new-user]")) {
      state.userForm = { mode: "new" }; render(); return;
    }
    if (t.closest("[data-wf-cancel-user-form]")) { state.userForm = null; render(); return; }
    const editUserId = clickAttr("data-wf-edit-user");
    if (editUserId) {
      const u = (state.usersData?.users || []).find((x) => Number(x.id) === Number(editUserId));
      if (u) { state.userForm = { mode: "edit", user: u }; render(); }
      return;
    }
  }

  async function handleBodyChange(ev) {
    const t = ev.target;
    const filterName = t.getAttribute && t.getAttribute("data-wf-filter");
    if (filterName) {
      let val = t.value;
      if (filterName === "db_slug" && val === "__global") val = "";
      state.filters[filterName] = val;
      try {
        renderLoading();
        await loadTasks();
      } catch (err) { setNotice(err.message, true); }
      renderLoaded();
      return;
    }
    if (t.hasAttribute && t.hasAttribute("data-wf-access-kind")) {
      state.accessKind = String(t.value || "all");
      try {
        renderLoading();
        await loadAccessLog();
      } catch (err) { setNotice(err.message, true); }
      renderLoaded();
      return;
    }
    if (t.hasAttribute && t.hasAttribute("data-wf-access-search")) {
      state.accessQuery = String(t.value || "");
      try {
        renderLoading();
        await loadAccessLog();
      } catch (err) { setNotice(err.message, true); }
      renderLoaded();
      return;
    }
    if (t.hasAttribute && t.hasAttribute("data-wf-role-select")) {
      const form = t.closest("form");
      if (form && form.id === "wfUserForm") {
        const defaults = ((state.usersData && state.usersData.permission_defaults) || {})[t.value] || {};
        for (const cb of form.querySelectorAll("input[data-perm-key]")) {
          const key = cb.getAttribute("data-perm-key");
          cb.checked = Boolean(defaults[key]);
        }
      }
      return;
    }
    const statusId = t.getAttribute && t.getAttribute("data-wf-task-status");
    if (statusId) {
      const task = state.tasks.find((x) => x.id === Number(statusId)) || (state.taskView && state.taskView.id === Number(statusId) ? state.taskView : null);
      if (!task) return;
      try {
        await patchTask(task, { status: t.value });
        setNotice(t.value === "done"
          ? "Task marked finished — use Finished tasks to view completed work."
          : `Task status changed to ${STATUS_LABELS[t.value] || t.value}.`);
        await loadTasks();
      } catch (err) { setNotice(err.message, true); }
      render();
    }
  }

  function formValues(form) {
    const out = {};
    for (const el of [...form.elements]) {
      if (!el.name) continue;
      if (el.type === "checkbox") out[el.name] = el.checked;
      else out[el.name] = el.value;
    }
    return out;
  }

  async function handleBodySubmit(ev) {
    ev.preventDefault();
    const form = ev.target;
    if (!form || !form.id) return;
    if (form.id === "wfTaskForm") {
      const v = formValues(form);
      const editingId = Number(form.getAttribute("data-task-id") || 0);
      const body = {
        title: (v.title || "").trim(),
        task_type: v.task_type || "custom",
        status: v.status || "open",
        priority: v.priority || "normal",
        assignee_user_id: Number(v.assignee_user_id || 0),
        db_slug: v.db_slug || "",
        due_date: v.due_date || "",
        upc: (v.upc || "").trim(),
        description: v.description || "",
      };
      try {
        if (state.taskForm) state.taskForm.busy = true;
        render();
        let res;
        if (editingId) {
          const task = state.taskForm?.task || state.tasks.find((x) => x.id === editingId);
          res = await api(`/api/workflow/tasks/${editingId}`, { method: "PATCH", body: { ...body, base_rev: task ? task.rev : undefined } });
          setNotice("Task saved.");
        } else {
          res = await api("/api/workflow/tasks", { method: "POST", body });
          setNotice("Task created.");
        }
        state.taskForm = null;
        state.taskView = res && res.task ? res.task : state.taskView;
        if (state.taskView) { await loadTaskNotes(state.taskView.id); }
        await loadTasks();
      } catch (err) {
        if (state.taskForm) state.taskForm.busy = false;
        setNotice(err.message || "Could not save task.", true);
        if (err.status === 409) { try { await loadTasks(); } catch (_) { /* ignore */ } }
      }
      state.loading = false;
      render(); return;
    }
    if (form.id === "wfNoteForm") {
      if (!state.taskView) return;
      const bodyText = String(form.elements.body?.value || "").trim();
      if (!bodyText) { setNotice("Write a note first.", true); render(); return; }
      try {
        renderLoading();
        await api("/api/workflow/notes", { method: "POST", body: { task_id: state.taskView.id, body: bodyText } });
        setNotice("Note added.");
        await loadTaskNotes(state.taskView.id);
        refreshUnread();
      } catch (err) { setNotice(err.message, true); }
      state.loading = false;
      render(); return;
    }
    if (form.id === "wfUserForm") {
      const v = formValues(form);
      const editingId = Number(form.getAttribute("data-user-id") || 0);
      const aisles = [];
      for (const [key, val] of Object.entries(v)) {
        if (!key.startsWith("aisle_")) continue;
        const slug = key.slice("aisle_".length);
        if (val && val !== "none") aisles.push({ db_slug: slug, access: val });
      }
      const permissions = {};
      for (const [key, val] of Object.entries(v)) {
        if (key.startsWith("perm_")) permissions[key.slice(5)] = Boolean(val);
      }
      const body = {
        display_name: (v.display_name || "").trim(),
        role: v.role || "staff",
        email: (v.email || "").trim(),
        notify_email: Boolean(v.notify_email),
        aisles_restricted: Boolean(v.aisles_restricted),
        must_change_password: Boolean(v.must_change_password),
        aisles,
        permissions,
      };
      if (editingId) body.active = Boolean(v.active);
      try {
        renderLoading();
        if (editingId) {
          await api(`/api/workflow/users/${editingId}`, { method: "PATCH", body });
          setNotice("User saved.");
        } else {
          body.username = (v.username || "").trim();
          body.password = v.password || "";
          await api("/api/workflow/users", { method: "POST", body });
          setNotice("User created. Share the temporary password with them securely.");
        }
        state.userForm = null;
        state.directoryLoaded = false;
        state.inbox = null;
        await loadUsers();
        await refreshSession();
      } catch (err) { setNotice(err.message || "Could not save user.", true); }
      state.loading = false;
      render(); return;
    }
  }

  // ---------------------------------------------------------------------------
  // Session lifecycle
  // ---------------------------------------------------------------------------
  async function refreshSession() {
    try {
      const s = await api("/api/session");
      if (s && s.authenticated && !s.must_change_password) {
        state.session = s;
        ensureHeaderButtons();
        updateBadge();
        emitSession();
        if (!s.permissions?.canManageUsers && (state.tab === "users" || state.tab === "access")) state.tab = "inbox";
        return true;
      }
      state.session = null;
      removeHeaderButtons();
      closeModal(true);
      emitSession();
      return false;
    } catch (_) { return false; }
  }

  function init() {
    ensureModal();
    const appView = $("#appView");
    refreshSession();
    setInterval(() => {
      if (!state.session) {
        if (appView && !appView.classList.contains("hidden") && !$("#wfModal")) return;
        refreshSession();
      }
    }, 1200);
    setInterval(() => {
      if (state.session && !document.hidden) refreshUnread();
    }, 45000);
    const logout = $("#logoutBtn");
    if (logout) logout.addEventListener("click", () => { state.session = null; removeHeaderButtons(); closeModal(true); });
    window.addEventListener("focus", () => { if (state.session && appView && !appView.classList.contains("hidden")) refreshUnread(); });
    window.addEventListener("online", () => { if (state.session) refreshUnread(); });
  }

  window.StoreWorkflow = {
    getSession: () => state.session,
    refreshSession,
    open: openModal,
    aisleAccessFor: aisleAccess,
    canManageTasks,
  };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
