(() => {
  "use strict";

  const COLUMNS = [
    { key: "status", label: "Status" },
    { key: "expires", label: "Expires" },
    { key: "upc", label: "UPC/EAN" },
    { key: "title", label: "Product" },
    { key: "brand", label: "Brand" },
    { key: "category", label: "Category" },
    { key: "stock", label: "Stock", numeric: true },
    { key: "shelfback", label: "Shelf / Back" },
    { key: "note", label: "Note" },
    { key: "source", label: "Source" },
    { key: "logged", label: "Logged" },
  ];
  const EXPORT_FIELDS = ["upc", "title", "brand", "category", "size",
    "location", "entry_mode", "thrown_away", "remaining_quantity",
    "expiration_date", "days_until", "status",
    "quantity", "source_db", "note", "recorded_at", "updated_at", "id"];

  const state = {
    authed: false,
    meta: { today: "", tz: "", labels: [], product_count: 0, report_days: 6,
      red_flag_units: 12, red_flag_days: [3, 4] },
    entries: [],
    today: "",
    source: "",
    query: "",
    sortCol: "expires",
    sortDesc: false,
    selectedId: null,
    selectedIds: new Set(),
    selectionAnchor: null,
    columnOrder: COLUMNS.map((c) => c.key),
    hiddenColumns: new Set(),
    quickFilters: new Set(),
    dashboardDayFilter: null,
    dashboardRedFlagOnly: false,
    modal: null,
    editing: null,
    product: null,
    lookingUp: false,
    lastScan: { code: "", t: 0 },
    reportText: "",
    offlineMode: false,
    user: null,
    permissions: null,
    role: "readonly",
    scanMode: (() => {
      try {
        const saved = localStorage.getItem("spoilage_scan_mode");
        return saved === "inventory" || saved === "backstock" ? saved : "delivery";
      } catch (_) { return "delivery"; }
    })(),
    check: null,
    backstock: null,
    details: null,
    audit: null,
    recipients: [],
    unknownUpc: "",
    trashEntries: [],
    trashSelected: new Set(),
    trashBusy: false,
    trashActor: "",
  };
  const el = {};
  let noticeTimer = null;
  let pendingConflict = null;
  let activityTimer = null;
  let undoEntries = [];
  let undoSelectedIds = new Set();
  let undoBusy = false;
  let undoActor = "";
  let shortDateResolver = null;

  function $(id) { return document.getElementById(id); }

  async function api(path, options = {}) {
    const opts = { credentials: "same-origin", ...options };
    opts.headers = {
      "content-type": "application/json",
      "x-device": SpoiledOutbox.deviceLabel(),
      ...(options.headers || {}),
    };
    if (opts.body && typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
    let res;
    try {
      res = await fetch(path, opts);
    } catch (_) {
      const netErr = new Error("Offline — using local backup copy.");
      netErr.offline = true;
      throw netErr;
    }
    let data = null;
    try { data = await res.json(); } catch (_) { /* non-json */ }
    if (!res.ok) {
      const msg = (data && (data.message || data.error)) || `Request failed (${res.status})`;
      const err = new Error(msg);
      err.status = res.status;
      err.data = data;
      if (data && data.error === "conflict") err.conflict = data;
      if (res.status === 401 && path !== "/api/login") showLoginView();
      if (res.status === 403 && data && data.error === "must_change_password" && path !== "/api/login") {
        showChangePasswordView({ must_change_password: true, user: state.user || {}, permissions: state.permissions });
      }
      throw err;
    }
    return data;
  }

  function defaultPermissions(role) {
    const r = ["admin", "manager", "staff", "readonly"].includes(role) ? role : "readonly";
    const w = r === "admin" || r === "manager" || r === "staff";
    return {
      role: r, canRead: true, canExport: true,
      canManageDatabases: r === "admin", canAddCategory: r === "admin",
      canEditProductMetadata: r === "admin" || r === "manager",
      canDeleteInventory: r === "admin" || r === "manager",
      canRelookup: r === "admin" || r === "manager", canSyncWrite: r === "admin",
      canManageUsers: r === "admin", canManageAisles: r === "admin",
      canCreateProducts: w, canWriteInventory: w, canAmendInventory: w,
      canRemoveStock: w, canResetStock: w,
      canAuditCatalog: true, canAuditInventory: w,
      canWriteSpoilage: w, canDeleteSpoilage: r === "admin" || r === "manager",
      canAuditStock: r === "admin",
      canManageRecipients: r === "admin", canSendReportEmail: r === "admin",
      canManageTasks: r === "admin" || r === "manager", canUseWorkflow: true,
      canImportData: w, canManagePriceBatches: r === "admin" || r === "manager",
      canManageCategoryChanges: r === "admin" || r === "manager",
    };
  }

  function roleLabel(role) {
    return role === "admin" ? "Admin (read/write)" : (role === "manager" ? "Manager" : (role === "staff" ? "Staff (stock)" : "Read-only"));
  }

  function applyIdentity(data) {
    const u = (data && data.user) || {};
    state.user = u;
    state.role = u.role || (data && data.permissions && data.permissions.role) || "readonly";
    state.permissions = (data && data.permissions) || defaultPermissions(state.role);
    try {
      localStorage.setItem("spoilage_identity_v1", JSON.stringify({ user: state.user, permissions: state.permissions }));
    } catch (_) {}
    if (el.userBadge) el.userBadge.textContent = `${u.display_name || u.username || "User"} · ${roleLabel(state.role)}`;
    applyPermissions();
  }

function effectivePermissions() {
    const base = state.permissions || defaultPermissions(state.role);
    if (!state.role || state.role === "admin") return base;
    const wf = window.StoreWorkflow;
    const s = wf && wf.getSession ? wf.getSession() : null;
    if (!s || !s.aisles_restricted) return base;
    const slug = state.dbSlug;
    if (!slug || slug === (typeof ALL_DB_SLUG !== "undefined" ? ALL_DB_SLUG : "__all__")) return base;
    const found = (s.aisles || []).find((a) => a.slug === slug);
    const access = found ? found.access : "none";
    if (access === "read" || access === "none") {
      return { ...base, canCreateProducts: false, canWriteInventory: false, canAmendInventory: false,
        canRemoveStock: false, canResetStock: false, canEditProductMetadata: false,
        canDeleteInventory: false, canRelookup: false, canAuditInventory: false,
        canImportData: false, canWriteSpoilage: false, canDeleteSpoilage: false, canAuditStock: false };
    }
    return base;
  }

  function applyPermissions() {
    const p = effectivePermissions();
    if (el.scanInput) {
      el.scanInput.disabled = !p.canWriteSpoilage;
      el.scanInput.placeholder = p.canWriteSpoilage
        ? "Scan barcode or type digits + Enter"
        : "Read-only account — export/read only";
    }
    if (el.scanBtn) el.scanBtn.disabled = !p.canWriteSpoilage;
    if (el.editBtn) el.editBtn.disabled = !p.canWriteSpoilage || !state.entries.some((e) => e.id === state.selectedId);
    if (el.deleteBtn) el.deleteBtn.disabled = !p.canDeleteSpoilage || !state.entries.some((e) => e.id === state.selectedId);
    if (el.throwBtn) el.throwBtn.disabled = !p.canWriteSpoilage || p.canRemoveStock === false || !state.entries.some((e) => e.id === state.selectedId);
    if (el.trashBtn) {
      el.trashBtn.disabled = !p.canDeleteSpoilage;
      el.trashBtn.title = p.canDeleteSpoilage
        ? "Deleted entries stay for 14 days — restore an entry before it is permanently removed"
        : "Admin permission required to open the Trash can";
    }
    if (el.reportBtn) el.reportBtn.disabled = false;
    if (el.refreshBtn) el.refreshBtn.disabled = false;
    if (el.recipientsBtn) {
      el.recipientsBtn.disabled = !p.canManageRecipients;
      el.recipientsBtn.title = p.canManageRecipients ? "" : "Admin permission required to manage report recipients";
    }
    if (el.sendEmailBtn) {
      el.sendEmailBtn.disabled = !p.canSendReportEmail;
      el.sendEmailBtn.title = p.canSendReportEmail ? "" : "Admin permission required to send the report email";
    }
    if (el.undoBtn) {
      el.undoBtn.disabled = !p.canWriteSpoilage;
      el.undoBtn.title = p.canWriteSpoilage
        ? "List your last 10 spoilage edits and selectively undo one"
        : "Your permission level cannot undo spoilage changes";
    }
    if (el.auditBtn) {
      el.auditBtn.disabled = !p.canAuditStock || p.canResetStock === false || !selectedGroupForState();
      el.auditBtn.title = p.canAuditStock
        ? "Quick admin shelf/backstock recount (no wizard)"
        : "Admin permission is required to audit stock";
    }
    updateModeButtons();
    if (el.editBtn) updateActionButtons();
  }

  function updateModeButtons() {
    const p = effectivePermissions();
    const inv = state.scanMode === "inventory";
    const back = state.scanMode === "backstock";
    if (el.modeDeliveryBtn) {
      el.modeDeliveryBtn.disabled = !p.canWriteSpoilage;
      el.modeDeliveryBtn.classList.toggle("active", !inv && !back);
    }
    if (el.modeInventoryBtn) {
      el.modeInventoryBtn.disabled = !p.canWriteSpoilage;
      el.modeInventoryBtn.classList.toggle("active", inv);
    }
    if (el.modeBackstockBtn) {
      el.modeBackstockBtn.disabled = !p.canWriteSpoilage;
      el.modeBackstockBtn.classList.toggle("active", back);
    }
    if (el.scanModeHint) {
      el.scanModeHint.textContent = back
        ? "Back-stocker: scan → move backstock → shelf (total unchanged)"
        : (inv
          ? "Inventory check: shelf/backstock → total → date lots"
          : "Delivery: date + units (adds to stock)");
    }
    applyBackstockView();
  }

  function applyBackstockView() {
    const on = state.scanMode === "backstock";
    if (el.appView) el.appView.classList.toggle("backstock-mode", on);
    if (el.backstockPanel) el.backstockPanel.classList.toggle("hidden", !on);
    if (on && el.bsEmpty && el.bsBody) {
      const hasProduct = Boolean(state.backstock);
      el.bsEmpty.classList.toggle("hidden", hasProduct);
      el.bsBody.classList.toggle("hidden", !hasProduct);
    }
  }

  function setScanMode(mode, announce = true) {
    state.scanMode = mode === "inventory" ? "inventory" : (mode === "backstock" ? "backstock" : "delivery");
    try { localStorage.setItem("spoilage_scan_mode", state.scanMode); } catch (_) {}
    if (state.scanMode !== "backstock" && state.backstock) {
      state.backstock = null;
    }
    updateModeButtons();
    if (announce) {
      notice(state.scanMode === "backstock"
        ? "Mode: Back-stocker — scan a UPC, then move stock from backstock to the shelf (totals never change)."
        : (state.scanMode === "inventory"
          ? "Mode: Inventory check — scan UPC, choose shelf/backstock, enter total units, then add expiration date + unit count lots."
          : "Mode: Delivery check-in — scan UPC, enter expiration date + units; stock is added automatically."));
    }
    if (state.scanMode === "backstock") {
      setTimeout(() => {
        if (state.authed && el.scanInput && !el.scanInput.disabled) focusScanInput(20);
      }, 20);
    }
  }

  async function loadActivity() {
    if (!state.authed || !el.activityList) return;
    try {
      const data = await api("/api/activity?limit=30");
      const entries = data.entries || [];
      el.activityList.textContent = "";
      if (!entries.length) {
        const d = document.createElement("div"); d.className = "hint"; d.textContent = "No activity recorded yet.";
        el.activityList.appendChild(d); return;
      }
      for (const e of entries) {
        const div = document.createElement("div");
        div.className = "activity-entry";
        const when = e.at ? new Date(e.at).toLocaleString() : "";
        const where = e.db_slug ? ` [${e.db_slug}]` : "";
        const target = e.target ? ` ${e.target}` : "";
        const device = e.device ? ` on ${e.device}` : "";
        div.textContent = `${when} · ${e.actor || "unknown"}${device} (${roleLabel(e.actor_role)}) · ${e.action}${where}${target} — ${e.detail || ""}`;
        el.activityList.appendChild(div);
      }
    } catch (_) {}
  }

  function scheduleActivityRefresh() {
    clearTimeout(activityTimer);
    activityTimer = setTimeout(loadActivity, 1000);
  }

  function renderConflictPrompt(data) {
    const c = data.conflict || {};
    const ent = data.entry || {};
    el.conflictMessage.textContent = data.message || "This entry is being edited elsewhere.";
    const bits = [];
    if (ent.title) bits.push(ent.title);
    if (ent.upc) bits.push(`UPC ${ent.upc}`);
    if (ent.id) bits.push(`entry #${ent.id}`);
    if (ent.expiration_date) bits.push(`expires ${ent.expiration_date} · qty ${ent.quantity}`);
    if (c.updated_by) bits.push(`last changed by ${c.updated_by}`);
    if (c.current_rev !== undefined && c.expected_rev !== undefined) bits.push(`rev ${c.expected_rev} → ${c.current_rev}`);
    el.conflictMeta.textContent = bits.join(" · ");
    if (el.conflictFields) {
      el.conflictFields.textContent = "";
      const list = Array.isArray(data.conflicts) ? data.conflicts : [];
      for (const item of list) {
        const row = document.createElement("div");
        row.className = "conflict-field";
        const fmt = (v) => (v === null || v === undefined ? "—" : String(v));
        const who = item.updated_by ? ` · ${item.updated_by}` : "";
        const when = item.updated_at ? ` (${new Date(item.updated_at).toLocaleString()})` : "";
        row.textContent = `${item.label || item.field}: yours “${fmt(item.base_value)}” · theirs “${fmt(item.current_value)}”${who}${when}`;
        el.conflictFields.appendChild(row);
      }
    }
    el.conflictError.textContent = "";
  }

  function resolveConflict(data, handlers) {
    pendingConflict = { data, onForce: handlers.onForce, onKeep: handlers.onKeep };
    state.modal = "conflict";
    renderConflictPrompt(data);
    el.conflictKeepBtn.disabled = false;
    el.conflictForceBtn.disabled = false;
    el.conflictForceBtn.classList.toggle("hidden", state.role === "readonly");
    showModal(el.conflictModal);
  }

  async function chooseConflict(choice) {
    if (!pendingConflict) return;
    const ctx = pendingConflict;
    el.conflictError.textContent = "";
    el.conflictKeepBtn.disabled = true;
    el.conflictForceBtn.disabled = true;
    try {
      if (choice === "force") await ctx.onForce(ctx.data);
      else await ctx.onKeep(ctx.data);
      pendingConflict = null;
      el.conflictModal.classList.add("hidden");
      if (state.modal === "conflict") {
        state.modal = null; state.editing = null; state.product = null;
        document.body.classList.remove("modal-open");
      }
      if (state.authed && el.scanInput && state.permissions && state.permissions.canWriteSpoilage) {
        focusScanInput(20);
      }
      scheduleActivityRefresh();
    } catch (err) {
      if (err && err.status === 409 && err.conflict) {
        ctx.data = err.conflict;
        renderConflictPrompt(err.conflict);
        el.conflictError.textContent = "Changed again on another device — choose again.";
      } else {
        el.conflictError.textContent = (err && err.message) || "Conflict action failed.";
      }
      el.conflictKeepBtn.disabled = false;
      el.conflictForceBtn.disabled = false;
    }
  }

  function notice(message, isError = false) {
    el.notice.textContent = message || "";
    el.notice.className = "notice" + (isError ? " error" : "");
    clearTimeout(noticeTimer);
    if (message) noticeTimer = setTimeout(() => {
      el.notice.textContent = "";
      el.notice.className = "notice";
    }, 8000);
  }

  const CACHE_KEY = "spoilage_local_cache_v1";
  const CATALOG_KEY = "spoilage_catalog_v1";
  const OUTBOX_KEY = "spoilage_outbox_v1";
  const QUICK_FILTERS_KEY = "spoilage_quick_filters_v1";
  const COLUMN_PREFS_KEY = "spoilage_column_prefs_v1";

  function readLocal(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch (_) {
      return fallback;
    }
  }

  function writeLocal(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
      return true;
    } catch (_) {
      return false;
    }
  }

  function opId() {
    return `op_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
  }

  const outboxStore = SpoiledOutbox.create({ storageKey: OUTBOX_KEY, makeOpId: opId });

  function outbox() {
    return outboxStore.list();
  }

  function saveOutbox(q) {
    outboxStore.save(q);
  }

  function queueOp(method, path, body) {
    return outboxStore.queue(method, path, body);
  }

  function setOffline(flag) {
    state.offlineMode = Boolean(flag);
    if (el.offlineBanner) {
      el.offlineBanner.classList.toggle("hidden", !(flag || !navigator.onLine));
    }
  }

  function cacheState() {
    writeLocal(CACHE_KEY, {
      meta: state.meta,
      entries: state.entries,
      today: state.today,
      ts: Date.now(),
    });
  }

  async function refreshCatalogCache() {
    try {
      const data = await api("/api/reference/catalog");
      if (data && Array.isArray(data.products)) {
        writeLocal(CATALOG_KEY, { products: data.products, ts: Date.now() });
      }
    } catch (_) { /* cache is best effort */ }
  }

  async function flushOutbox() {
    if (!outbox().length) return;
    const res = await outboxStore.flush((path, opts) => api(path, opts));
    if (res.skipped) return;
    if (res.synced) {
      notice(`Synced ${res.synced} offline change${res.synced === 1 ? "" : "s"}.`);
      await loadData({ quiet: true });
      refreshCatalogCache();
    }
    if (!res.remaining.length) setOffline(false);
  }

  function daysUntil(exp, today) {
    if (!exp || !today) return 0;
    const a = today.split("-").map(Number);
    const b = exp.split("-").map(Number);
    const ms = Date.UTC(b[0], b[1] - 1, b[2]) - Date.UTC(a[0], a[1] - 1, a[2]);
    return Math.round(ms / 86400000);
  }

  function addDays(iso, n) {
    const p = iso.split("-").map(Number);
    const d = new Date(Date.UTC(p[0], p[1] - 1, p[2] + Number(n)));
    return d.toISOString().slice(0, 10);
  }

  function statusInfo(days, reportDays) {
    if (days < 0) return { label: `Expired ${Math.abs(days)}d`, level: "expired" };
    if (days === 0) return { label: "Today", level: "today" };
    if (days === 1) return { label: "Tomorrow", level: "tomorrow" };
    if (days === 2) return { label: "In 2 days", level: "two_days" };
    if (days <= reportDays) return { label: `In ${days} days`, level: "soon" };
    if (days <= 7) return { label: `In ${days} days`, level: "upcoming" };
    return { label: `In ${days} days`, level: "ok" };
  }

  function redFlagThreshold() {
    const n = Number(state.meta && state.meta.red_flag_units);
    return Number.isFinite(n) && n > 0 ? n : 12;
  }

  function redFlagItems(entries, today, threshold) {
    const min = Number(threshold) > 0 ? Number(threshold) : redFlagThreshold();
    const grouped = new Map();
    for (const e of entries || []) {
      const thrown = Number(e.thrown_away || 0);
      const qty = Math.max(0, Number(e.quantity || 0) - thrown);
      if (qty <= 0) continue;
      const offset = daysUntil(e.expiration_date, today);
      if (offset !== 3 && offset !== 4) continue;
      const upc = String(e.upc || "");
      if (!upc) continue;
      let item = grouped.get(upc);
      if (!item) {
        item = { upc, title: e.title || "", brand: e.brand || "", source_db: e.source_db || "",
          units: 0, dates: new Set(), days: new Set() };
        grouped.set(upc, item);
      }
      if (!item.title && e.title) item.title = e.title;
      if (!item.brand && e.brand) item.brand = e.brand;
      if (!item.source_db && e.source_db) item.source_db = e.source_db;
      item.units += qty;
      if (e.expiration_date) item.dates.add(e.expiration_date);
      item.days.add(offset);
    }
    const out = [];
    for (const item of grouped.values()) {
      if (item.units < min) continue;
      out.push({ ...item, dates: [...item.dates].sort(), days: [...item.days].sort((a, b) => a - b) });
    }
    out.sort((a, b) => b.units - a.units
      || String(a.title || "").toLowerCase().localeCompare(String(b.title || "").toLowerCase())
      || a.upc.localeCompare(b.upc));
    return out;
  }

  function shortDateItems(entries, today) {
    const t = today || state.today || new Date().toISOString().slice(0, 10);
    const grouped = new Map();
    for (const e of entries || []) {
      if (!Number(e.short_dated || 0)) continue;
      if (String(e.entry_mode || "") === "spoilage") continue;
      const qty = Math.max(0, Number(e.quantity || 0) - Number(e.thrown_away || 0));
      if (qty <= 0) continue;
      const upc = String(e.upc || "");
      if (!upc) continue;
      const offset = daysUntil(e.expiration_date, t);
      let item = grouped.get(upc);
      if (!item) {
        item = { upc, title: e.title || "", brand: e.brand || "", source_db: e.source_db || "",
          units: 0, dates: new Set(), days: new Set() };
        grouped.set(upc, item);
      }
      if (!item.title && e.title) item.title = e.title;
      if (!item.brand && e.brand) item.brand = e.brand;
      if (!item.source_db && e.source_db) item.source_db = e.source_db;
      item.units += qty;
      if (e.expiration_date) item.dates.add(e.expiration_date);
      item.days.add(offset);
    }
    const out = [];
    for (const item of grouped.values()) {
      out.push({ ...item, dates: [...item.dates].sort(), days: [...item.days].sort((a, b) => a - b) });
    }
    out.sort((a, b) => String(a.dates[0] || "").localeCompare(String(b.dates[0] || ""))
      || String(a.title || "").toLowerCase().localeCompare(String(b.title || "").toLowerCase())
      || a.upc.localeCompare(b.upc));
    return out;
  }

  function shortDateDescription(f) {
    const dates = (f.dates || []).join(", ");
    const days = f.days || [];
    let when = "";
    if (days.length) {
      if (days[0] < 0) when = `expired ${Math.abs(days[0])} days ago`;
      else if (days[0] === 0) when = "expires today";
      else when = `expires in ${days[0]} day(s)`;
    }
    const extra = [f.brand, f.source_db].filter(Boolean).join(" · ");
    let line = `${f.title || "(unknown product)"} — ${f.units} units${when ? ` (${when})` : ""} — UPC ${f.upc}`;
    if (dates) line += ` (${dates})`;
    if (extra) line += ` · ${extra}`;
    return line;
  }

  function isShortDatedDate(date) {
    const exp = String(date || "").trim();
    const today = state.today || new Date().toISOString().slice(0, 10);
    if (!exp) return false;
    return exp <= addDays(today, 8);
  }

  function promptShortDateWarning() {
    if (!el.shortDateModal) return Promise.resolve(true);
    showModal(el.shortDateModal);
    if (el.shortDateContinueBtn) setTimeout(() => el.shortDateContinueBtn.focus(), 20);
    return new Promise((resolve) => { shortDateResolver = resolve; });
  }

  function resolveShortDateWarning(ok) {
    if (el.shortDateModal) el.shortDateModal.classList.add("hidden");
    if (!document.querySelector(".modal:not(.hidden)")) {
      document.body.classList.remove("modal-open");
    }
    const fn = shortDateResolver;
    shortDateResolver = null;
    if (fn) fn(Boolean(ok));
  }

  function redFlagDescription(f) {
    const extra = [f.brand, f.source_db].filter(Boolean).join(" · ");
    const dates = (f.dates || []).join(", ");
    let line = `${f.title || "(unknown product)"} — ${f.units} units expiring in 3–4 days — UPC ${f.upc}`;
    if (dates) line += ` (${dates})`;
    if (extra) line += ` · ${extra}`;
    return line;
  }

  function formatLogged(ts) {
    if (!ts) return "";
    const d = new Date(ts);
    if (isNaN(d.getTime())) return String(ts).slice(0, 16);
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function computeEntry(e) {
    const days = daysUntil(e.expiration_date, state.today);
    const info = statusInfo(days, state.meta.report_days);
    const thrown = Math.max(0, Number(e.thrown_away || 0));
    const remaining = Math.max(0, Number(e.quantity || 0) - thrown);
    return { ...e, _days: days, _status: info.label, _level: info.level,
      _thrown: thrown, _remaining: remaining };
  }

  function groupEntries(rows) {
    const groups = new Map();
    for (const row of rows || []) {
      const upc = String(row.upc ?? "");
      const exp = String(row.expiration_date ?? "");
      const key = `${upc}|${exp}`;
      let g = groups.get(key);
      if (!g) {
        g = {
          ...row, key, id: Number(row.id ?? 0), ids: [],
          upc, expiration_date: exp,
          title: row.title || "", brand: row.brand || "",
          category: row.category || "", size: row.size || "",
          source_db: row.source_db || "",
          lots: [], shelf_rows: [], backstock_rows: [],
          shelf_quantity: 0, shelf_thrown: 0, shelf_remaining: 0,
          backstock_quantity: 0, backstock_thrown: 0, backstock_remaining: 0,
          quantity: 0, thrown_away: 0, remaining_quantity: 0,
          recorded_at: "", updated_at: "", _notes: [],
        };
        groups.set(key, g);
      }
      for (const field of ["title", "brand", "category", "size", "source_db"]) {
        if (!g[field] && row[field]) g[field] = row[field];
      }
      if (row.recorded_at && String(row.recorded_at) > String(g.recorded_at || "")) {
        g.recorded_at = row.recorded_at;
      }
      if (row.updated_at && String(row.updated_at) > String(g.updated_at || "")) {
        g.updated_at = row.updated_at;
      }
      const qty = Number(row.quantity || 0);
      const thrown = Number(row._thrown != null ? row._thrown : row.thrown_away || 0) || 0;
      const remaining = Math.max(0, Number(row._remaining != null
        ? row._remaining : qty - thrown) || 0);
      const loc = (row.location || "backstock") === "shelf" ? "shelf" : "backstock";
      g.ids.push(Number(row.id ?? 0));
      g.lots.push(row);
      g[`${loc}_rows`].push(row);
      g[`${loc}_quantity`] += qty;
      g[`${loc}_thrown`] += thrown;
      g[`${loc}_remaining`] += remaining;
      g.quantity += qty;
      g.thrown_away += thrown;
      g.remaining_quantity += remaining;
      const noteText = String(row.note || "").replace(/\r\n/g, "\n").trim();
      if (noteText && !g._notes.includes(noteText)) g._notes.push(noteText);
    }
    const out = [];
    for (const g of groups.values()) {
      g.notes = g._notes;
      delete g._notes;
      g.note = g.notes.join(" · ");
      g.locations = ["shelf", "backstock"].filter((loc) => g[`${loc}_rows`].length > 0);
      g.lots.sort((a, b) => (a.location === "shelf" ? 0 : 1)
        - (b.location === "shelf" ? 0 : 1) || Number(a.id || 0) - Number(b.id || 0));
      g._remaining = g.remaining_quantity;
      g._thrown = g.thrown_away;
      g._quantity = g.quantity;
      out.push(g);
    }
    return out;
  }

  function matchesQuery(e, q) {
    if (!q) return true;
    const hay = [e.upc, e.title, e.brand, e.category, e.source_db, e.note]
      .map((x) => String(x || "").toLowerCase());
    return hay.some((x) => x.includes(q));
  }

  const SORT_KEYS = {
    status: (e) => e._days,
    expires: (e) => e.expiration_date || "",
    upc: (e) => (e.upc || "").toLowerCase(),
    title: (e) => (e.title || "").toLowerCase(),
    brand: (e) => (e.brand || "").toLowerCase(),
    category: (e) => (e.category || "").toLowerCase(),
    stock: (e) => e._remaining != null ? e._remaining : Number(e.quantity || 0),
    shelfback: (e) => (Number(e.shelf_remaining || 0) * 1000000000)
      + Number(e.backstock_remaining || 0),
    location: (e) => (e.location || "backstock").toLowerCase(),
    note: (e) => (e.note || "").toLowerCase(),
    source: (e) => (e.source_db || "").toLowerCase(),
    logged: (e) => e.recorded_at || "",
  };

  function baseFilteredEntries() {
    const q = state.query.trim().toLowerCase();
    return state.entries
      .map(computeEntry)
      .filter((e) => !state.source || e.source_db === state.source)
      .filter((e) => matchesQuery(e, q));
  }

  function sortDisplayRows(rows) {
    const keyFn = SORT_KEYS[state.sortCol] || SORT_KEYS.expires;
    rows.sort((a, b) => {
      const ka = keyFn(a);
      const kb = keyFn(b);
      let cmp;
      if (typeof ka === "number" && typeof kb === "number") cmp = ka - kb;
      else cmp = String(ka).localeCompare(String(kb));
      if (cmp !== 0) return state.sortDesc ? -cmp : cmp;
      if (a.key || b.key) return String(a.key || "").localeCompare(String(b.key || ""));
      return a.id - b.id;
    });
    return rows;
  }

  function isThrownAwayGroup(g) {
    const remaining = Number(g.remaining_quantity != null
      ? g.remaining_quantity : (g._remaining != null ? g._remaining : 0)) || 0;
    if (remaining > 0) return false;
    if (Number(g.thrown_away || 0) > 0) return true;
    return (g.lots || []).some((lot) =>
      String((lot && lot.entry_mode) || "").toLowerCase() === "spoilage");
  }

  function setThrownFilterCount(count) {
    if (!el.chipThrownBtn) return;
    el.chipThrownBtn.textContent = `Thrown away (${Math.max(0, Number(count) || 0)})`;
  }

  function groupMatchesFilters(g) {
    const active = state.quickFilters;
    if (active && active.has("thrown") && !isThrownAwayGroup(g)) return false;
    if (active && active.size) {
      const level = g._level || statusInfo(daysUntil(g.expiration_date, state.today), state.meta.report_days).level;
      if (active.has("expiring") && !["expired", "today", "tomorrow", "two_days"].includes(level)) {
        return false;
      }
      if (active.has("expired") && level !== "expired") return false;
      if (active.has("backstock") && !(Number(g.backstock_remaining || 0) > 0 && Number(g.shelf_remaining || 0) === 0)) {
        return false;
      }
      if (active.has("shelf") && !(Number(g.shelf_remaining || 0) > 0 && Number(g.backstock_remaining || 0) === 0)) {
        return false;
      }
    }
    if (state.dashboardDayFilter && g.expiration_date !== state.dashboardDayFilter) return false;
    if (state.dashboardRedFlagOnly) {
      const flags = redFlagItems(state.entries, state.today, redFlagThreshold());
      if (!flags.some((f) => String(f.upc) === String(g.upc))) return false;
    }
    return true;
  }

  function filteredRows() {
    const rows = [];
    for (const g of filteredGroups()) {
      for (const lot of g.lots || []) rows.push(computeEntry(lot));
    }
    return rows;
  }

  function filteredGroups() {
    const base = sortDisplayRows(groupEntries(baseFilteredEntries()));
    setThrownFilterCount(base.filter(isThrownAwayGroup).length);
    const showingThrown = Boolean(state.quickFilters && state.quickFilters.has("thrown"));
    return base
      .filter((g) => (showingThrown ? isThrownAwayGroup(g) : !isThrownAwayGroup(g)))
      .filter(groupMatchesFilters);
  }

  function selectedGroupForState() {
    if (state.selectedId == null) return null;
    const groups = groupEntries(state.entries.map(computeEntry));
    return groups.find((g) => (g.ids || []).includes(Number(state.selectedId))) || null;
  }

  function selectedGroupsForState() {
    const ids = new Set([...state.selectedIds].map(Number));
    if (state.selectedId != null) ids.add(Number(state.selectedId));
    if (!ids.size) return [];
    const groups = groupEntries(state.entries.map(computeEntry));
    return groups.filter((g) => (g.ids || []).some((id) => ids.has(Number(id))));
  }

  function clearSelectionState() {
    state.selectedIds.clear();
    state.selectedId = null;
    state.selectionAnchor = null;
  }

  function syncQuickFilterChips() {
    const map = {
      expiring: el.chipExpiringBtn,
      expired: el.chipExpiredBtn,
      backstock: el.chipBackstockBtn,
      shelf: el.chipShelfBtn,
      thrown: el.chipThrownBtn,
    };
    for (const [key, btn] of Object.entries(map)) {
      if (btn) btn.setAttribute("aria-pressed", String(state.quickFilters.has(key)));
    }
    if (el.showThrownBtn) {
      const active = state.quickFilters.has("thrown");
      const count = groupEntries(state.entries.map(computeEntry))
        .filter(isThrownAwayGroup).length;
      el.showThrownBtn.textContent = active
        ? "Showing thrown away only — click to restore"
        : `Show thrown away (${Math.max(0, Number(count) || 0)})`;
      el.showThrownBtn.setAttribute("aria-pressed", String(active));
      el.showThrownBtn.classList.toggle("active-filter", active);
    }
    if (el.clearFiltersBtn) {
      el.clearFiltersBtn.disabled = !state.quickFilters.size &&
        !state.dashboardDayFilter && !state.dashboardRedFlagOnly && !state.query.trim();
    }
  }

  function toggleQuickFilter(key) {
    if (state.quickFilters.has(key)) state.quickFilters.delete(key);
    else state.quickFilters.add(key);
    writeLocal(QUICK_FILTERS_KEY, [...state.quickFilters]);
    render();
  }

  function clearAllFilters() {
    state.quickFilters.clear();
    state.dashboardDayFilter = null;
    state.dashboardRedFlagOnly = false;
    state.query = "";
    if (el.searchInput) el.searchInput.value = "";
    writeLocal(QUICK_FILTERS_KEY, []);
    render();
  }

  function groupFromState(upc, expirationDate) {
    const groups = groupEntries(state.entries.map(computeEntry));
    return groups.find((g) => g.upc === upc && g.expiration_date === expirationDate) || null;
  }

  function columnVisible(key) {
    return !(state.hiddenColumns && state.hiddenColumns.has(key));
  }

  function orderedColumns() {
    const byKey = new Map(COLUMNS.map((c) => [c.key, c]));
    const out = [];
    for (const key of state.columnOrder || []) {
      const col = byKey.get(key);
      if (col) { out.push(col); byKey.delete(key); }
    }
    for (const col of COLUMNS) {
      if (byKey.has(col.key)) out.push(col);
    }
    return out;
  }

  function visibleOrderedColumns() {
    return orderedColumns().filter((col) => columnVisible(col.key));
  }

  function saveColumnPrefs() {
    writeLocal(COLUMN_PREFS_KEY, {
      order: orderedColumns().map((c) => c.key),
      hidden: [...(state.hiddenColumns || [])],
    });
  }

  function restoreColumnPrefs() {
    const saved = readLocal(COLUMN_PREFS_KEY, null);
    const valid = new Set(COLUMNS.map((c) => c.key));
    let order = COLUMNS.map((c) => c.key);
    let hidden = new Set();
    if (saved && typeof saved === "object" && !Array.isArray(saved)) {
      if (Array.isArray(saved.order)) {
        order = saved.order.filter((k) => valid.has(k));
        for (const k of COLUMNS.map((c) => c.key)) if (!order.includes(k)) order.push(k);
      }
      if (Array.isArray(saved.hidden)) {
        hidden = new Set(saved.hidden.filter((k) => valid.has(k)));
      }
    }
    state.columnOrder = order;
    state.hiddenColumns = hidden;
  }

  function buildColumnsMenu() {
    if (!el.columnsPanel) return;
    el.columnsPanel.textContent = "";
    for (const col of orderedColumns()) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn menu-item";
      btn.dataset.columnToggle = col.key;
      const visible = columnVisible(col.key);
      btn.setAttribute("aria-pressed", String(visible));
      btn.textContent = `${visible ? "✓ " : "  "}${col.label}`;
      btn.title = visible ? `Hide ${col.label} column` : `Show ${col.label} column`;
      el.columnsPanel.appendChild(btn);
    }
    const sep = document.createElement("div");
    sep.className = "menu-sep";
    el.columnsPanel.appendChild(sep);
    const showAll = document.createElement("button");
    showAll.type = "button";
    showAll.id = "showAllColsBtn";
    showAll.className = "btn menu-item";
    showAll.textContent = "Show all columns";
    el.columnsPanel.appendChild(showAll);
    const reset = document.createElement("button");
    reset.type = "button";
    reset.id = "resetColsBtn";
    reset.className = "btn menu-item";
    reset.textContent = "Reset column order & widths";
    el.columnsPanel.appendChild(reset);
  }

  function setColumnHidden(key, hidden) {
    if (!COLUMNS.some((c) => c.key === key)) return;
    if (hidden) {
      const visible = visibleOrderedColumns().filter((c) => c.key !== key);
      if (!visible.length) {
        notice("Keep at least one column visible.", true);
        return;
      }
      state.hiddenColumns.add(key);
    } else {
      state.hiddenColumns.delete(key);
    }
    saveColumnPrefs();
    buildHeader();
    updateHeader();
    buildColumnsMenu();
    render();
  }

  function showAllColumns() {
    state.hiddenColumns.clear();
    saveColumnPrefs();
    buildHeader();
    updateHeader();
    buildColumnsMenu();
    render();
  }

  function resetColumns() {
    state.columnOrder = COLUMNS.map((c) => c.key);
    state.hiddenColumns.clear();
    saveColumnPrefs();
    buildHeader();
    updateHeader();
    buildColumnsMenu();
    render();
  }

  function buildHeader() {
    el.headRow.textContent = "";
    for (const col of visibleOrderedColumns()) {
      const th = document.createElement("th");
      th.dataset.col = col.key;
      if (col.numeric) th.classList.add("stock");
      th.addEventListener("click", () => {
        if (state.sortCol === col.key) state.sortDesc = !state.sortDesc;
        else { state.sortCol = col.key; state.sortDesc = false; }
        render();
      });
      el.headRow.appendChild(th);
    }
  }

  function updateHeader() {
    for (const th of el.headRow.children) {
      const col = COLUMNS.find((c) => c.key === th.dataset.col);
      th.textContent = col ? col.label : th.dataset.col;
      if (th.dataset.col === state.sortCol) {
        th.classList.add("sorted");
        const arrow = document.createElement("span");
        arrow.className = "arrow";
        arrow.textContent = state.sortDesc ? "▼" : "▲";
        th.appendChild(arrow);
      } else {
        th.classList.remove("sorted");
      }
    }
    updateMobileSort();
  }

  function populateMobileSort() {
    if (!el.mobileSortSelect) return;
    el.mobileSortSelect.textContent = "";
    for (const col of COLUMNS) {
      const opt = document.createElement("option");
      opt.value = col.key;
      opt.textContent = col.label;
      el.mobileSortSelect.appendChild(opt);
    }
    updateMobileSort();
  }

  function updateMobileSort() {
    if (!el.mobileSortSelect) return;
    el.mobileSortSelect.value = state.sortCol;
    if (el.mobileSortDirBtn) {
      el.mobileSortDirBtn.textContent = state.sortDesc ? "↓" : "↑";
      el.mobileSortDirBtn.setAttribute("aria-label",
        state.sortDesc ? "Sorted descending — tap for ascending" : "Sorted ascending — tap for descending");
      el.mobileSortDirBtn.title = state.sortDesc ? "Descending" : "Ascending";
    }
  }

  function updateStats() {
    let units = 0, expiring = 0, expired = 0;
    const reportDays = state.meta.report_days ?? 6;
    const groups = groupEntries(state.entries.map(computeEntry));
    for (const g of groups) {
      const d = daysUntil(g.expiration_date, state.today);
      units += Math.max(0, Number(g.remaining_quantity || 0));
      if (d < 0) expired += 1;
      if (d >= 0 && d <= reportDays) expiring += 1;
    }
    const n = groups.length;
    el.stats.textContent =
      `${n} ${n === 1 ? "entry" : "entries"} · ${units} ${units === 1 ? "unit" : "units"} · ` +
      `${expiring} expiring in next ${reportDays + 1} days · ${expired} expired`;
    if (el.matchCount) {
      const shown = filteredGroups().length;
      el.matchCount.textContent = shown === n
        ? `${shown} shown`
        : `${shown} of ${n} shown`;
    }
  }

  // ---------------------------------------------------------------------
  // Expiration dashboard cards (desktop #14 parity)
  // ---------------------------------------------------------------------
  function buildDashboardData() {
    const groups = groupEntries(state.entries.map(computeEntry));
    const today = state.today || new Date().toISOString().slice(0, 10);
    const dayMap = new Map();
    const days = [];
    for (let offset = 0; offset < 7; offset += 1) {
      const iso = addDays(today, offset);
      const p = iso.split("-").map(Number);
      const d = new Date(Date.UTC(p[0], p[1] - 1, p[2]));
      const label = offset === 0 ? "Today"
        : (["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][d.getUTCDay()]);
      const level = offset === 0 ? "today" : offset === 1 ? "tomorrow"
        : offset === 2 ? "two_days" : "upcoming";
      const item = { date: iso, label, units: 0, level };
      dayMap.set(iso, item);
      days.push(item);
    }
    for (const g of groups) {
      const item = dayMap.get(g.expiration_date);
      if (!item) continue;
      const units = Math.max(0, Number(g.remaining_quantity || 0));
      if (units <= 0) continue;
      item.units += units;
    }
    const flags = redFlagItems(state.entries, state.today, redFlagThreshold());
    let wasteRecent = 0, wastePrior = 0;
    for (const e of state.entries) {
      const thrown = Math.max(0, Number(e.thrown_away || 0));
      if (!thrown) continue;
      const stamp = String(e.updated_at || e.recorded_at || "").slice(0, 10);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(stamp)) continue;
      const daysAgo = daysUntil(state.today, stamp);
      if (daysAgo >= 0 && daysAgo <= 6) wasteRecent += thrown;
      else if (daysAgo >= 7 && daysAgo <= 13) wastePrior += thrown;
    }
    return {
      days,
      redFlagCount: flags.length,
      redFlagUnits: flags.reduce((sum, f) => sum + Number(f.units || 0), 0),
      wasteRecent,
      wastePrior,
      dayFilter: state.dashboardDayFilter,
      redFlagActive: state.dashboardRedFlagOnly,
    };
  }

  function renderDashboard() {
    if (!el.dashboard) return;
    const data = buildDashboardData();
    const bars = el.dashboardBars;
    if (bars) {
      bars.textContent = "";
      const max = Math.max(1, ...data.days.map((d) => Number(d.units || 0)));
      for (const day of data.days) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `dash-bar level-${day.level}` +
          (state.dashboardDayFilter === day.date ? " active" : "");
        btn.dataset.date = day.date;
        btn.setAttribute("aria-pressed",
          String(state.dashboardDayFilter === day.date));
        btn.title = `${day.date} — ${day.units} unit(s) expiring` +
          (state.dashboardDayFilter === day.date ? " (click to clear filter)" : " (click to filter)");
        const count = document.createElement("span");
        count.className = "dash-bar-count";
        count.textContent = String(day.units);
        const fill = document.createElement("span");
        fill.className = "dash-bar-fill";
        fill.style.height = `${Math.max(4, Math.round((Number(day.units || 0) / max) * 34))}px`;
        const label = document.createElement("span");
        label.className = "dash-bar-label";
        label.textContent = day.label;
        btn.append(count, fill, label);
        btn.addEventListener("click", () => {
          state.dashboardDayFilter = state.dashboardDayFilter === day.date ? null : day.date;
          render();
        });
        bars.appendChild(btn);
      }
    }
    if (el.dashboardRedValue) {
      el.dashboardRedValue.textContent = String(data.redFlagCount);
      el.dashboardRedValue.className = "dash-value " +
        (data.redFlagCount ? "bad" : "good");
    }
    if (el.dashboardRedSub) {
      el.dashboardRedSub.textContent = data.redFlagCount
        ? `${data.redFlagUnits} units flagged · click to filter`
        : "none";
    }
    if (el.dashboardRedCard) {
      el.dashboardRedCard.setAttribute("aria-pressed", String(state.dashboardRedFlagOnly));
    }
    if (el.dashboardWasteValue) {
      el.dashboardWasteValue.textContent =
        `${data.wasteRecent} ${data.wasteRecent === 1 ? "unit" : "units"}`;
    }
    if (el.dashboardWasteDelta) {
      const delta = data.wasteRecent - data.wastePrior;
      let text = "→ same as prior 7d";
      let cls = "";
      if (delta > 0) { text = `▲ +${delta} vs prior 7d`; cls = "bad"; }
      else if (delta < 0) { text = `▼ ${delta} vs prior 7d`; cls = "good"; }
      el.dashboardWasteDelta.textContent = text;
      el.dashboardWasteDelta.className = "dash-sub" + (cls ? ` ${cls}` : "");
    }
    if (el.dashboardFilterHint) {
      const parts = [];
      if (state.dashboardDayFilter) parts.push(`Date filter: ${state.dashboardDayFilter}`);
      if (state.dashboardRedFlagOnly) parts.push("Red-flag UPCs only");
      el.dashboardFilterHint.textContent = parts.length
        ? `${parts.join(" · ")} — click again or Clear filters`
        : "";
    }
  }

  function updateRedFlags() {
    if (!el.redFlagBanner) return;
    const flags = redFlagItems(state.entries, state.today, redFlagThreshold());
    if (!flags.length) {
      el.redFlagBanner.classList.add("hidden");
      el.redFlagBanner.textContent = "";
      return;
    }
    el.redFlagBanner.textContent = "";
    const head = document.createElement("strong");
    head.textContent = "🚩 RED FLAG — plan a sale: large quantities expiring in 3–4 days";
    el.redFlagBanner.appendChild(head);
    const list = document.createElement("ul");
    for (const f of flags) {
      const li = document.createElement("li");
      li.textContent = redFlagDescription(f);
      list.appendChild(li);
    }
    el.redFlagBanner.appendChild(list);
    el.redFlagBanner.classList.remove("hidden");
  }

  function updateShortDateBanner() {
    if (!el.shortDateBanner) return;
    const items = shortDateItems(state.entries, state.today);
    if (!items.length) {
      el.shortDateBanner.classList.add("hidden");
      el.shortDateBanner.textContent = "";
      return;
    }
    el.shortDateBanner.textContent = "";
    const head = document.createElement("strong");
    head.textContent = "🚩 SHORT-DATED DELIVERIES — CONTACT VENDOR FOR CREDIT";
    el.shortDateBanner.appendChild(head);
    const list = document.createElement("ul");
    for (const f of items) {
      const li = document.createElement("li");
      li.textContent = shortDateDescription(f);
      list.appendChild(li);
    }
    el.shortDateBanner.appendChild(list);
    el.shortDateBanner.classList.remove("hidden");
  }

  function applySelectionClasses() {
    const selected = new Set([...state.selectedIds].map(Number));
    if (state.selectedId != null) selected.add(Number(state.selectedId));
    for (const tr of el.entriesBody.querySelectorAll("tr")) {
      const ids = String(tr.dataset.ids || tr.dataset.id || "")
        .split(",").map((x) => Number(x));
      tr.classList.toggle("selected", ids.some((id) => selected.has(id)));
    }
  }

  function selectEntry(id, ev) {
    const numId = Number(id);
    const group = groupEntries(state.entries.map(computeEntry))
      .find((g) => (g.ids || []).includes(numId)) || null;
    const rowId = group ? Number(group.id) : numId;
    const additive = Boolean(ev && (ev.ctrlKey || ev.metaKey));
    const range = Boolean(ev && ev.shiftKey);
    if (range && state.selectionAnchor != null) {
      const ordered = filteredGroups().map((g) => Number(g.id));
      const a = ordered.indexOf(Number(state.selectionAnchor));
      const b = ordered.indexOf(rowId);
      if (a >= 0 && b >= 0) {
        if (!additive) {
          state.selectedIds.clear();
        }
        for (let i = Math.min(a, b); i <= Math.max(a, b); i += 1) {
          state.selectedIds.add(ordered[i]);
        }
        state.selectedId = rowId;
      } else {
        state.selectedIds.add(rowId);
        state.selectedId = rowId;
      }
    } else if (additive) {
      if (state.selectedIds.has(rowId)) {
        state.selectedIds.delete(rowId);
        if (Number(state.selectedId) === rowId) {
          state.selectedId = state.selectedIds.size ? [...state.selectedIds].pop() : null;
        }
      } else {
        state.selectedIds.add(rowId);
        state.selectedId = rowId;
      }
      state.selectionAnchor = rowId;
    } else {
      state.selectedIds.clear();
      state.selectedIds.add(rowId);
      state.selectedId = rowId;
      state.selectionAnchor = rowId;
    }
    // Update the selected class in place instead of rebuilding the table:
    // replacing the row on the first click makes the browser drop dblclick.
    applySelectionClasses();
    updateActionButtons();
    if (state.authed) scheduleActivityRefresh();
  }

  function renderTable(rows) {
    el.entriesBody.textContent = "";
    for (const e of rows) {
      const tr = document.createElement("tr");
      tr.dataset.id = String(e.id);
      tr.dataset.key = e.key;
      tr.dataset.ids = (e.ids || [e.id]).join(",");
      const thrown = Number(e._thrown || 0);
      const selectedIds = new Set([...state.selectedIds].map(Number));
      if (state.selectedId != null) selectedIds.add(Number(state.selectedId));
      const isSelected = (e.ids || [e.id]).some((id) => selectedIds.has(Number(id)));
      tr.className = `level-${e._level}`
        + (isSelected ? " selected" : "")
        + (thrown > 0 ? " thrown" : "");
      const remaining = Number(e._remaining != null
        ? e._remaining : Math.max(0, Number(e.quantity || 0) - thrown));
      const stockText = thrown > 0
        ? `${remaining} (${thrown} thrown)` : String(e.quantity ?? 0);
      const shelf = Number(e.shelf_remaining || 0);
      const back = Number(e.backstock_remaining || 0);
      const cells = {
        status: { text: e._status, className: "status-cell", label: "" },
        expires: { text: e.expiration_date, label: "" },
        upc: { text: e.upc, label: "" },
        title: { text: e.title || "(unknown product)", className: e.title ? "" : "empty-title", label: "" },
        brand: { text: e.brand || "", label: "" },
        category: { text: e.category || "", label: "" },
        stock: { text: stockText, className: "stock", label: "Stock" },
        shelfback: { text: `S ${shelf} · B ${back}`, className: "shelfback", label: "Shelf / Back" },
        note: { text: e.note || "", className: "note-cell", label: "Note" },
        source: { text: e.source_db || "", label: "Source" },
        logged: { text: formatLogged(e.recorded_at), label: "Logged" },
      };
      for (const col of visibleOrderedColumns()) {
        const c = cells[col.key];
        if (!c) continue;
        const td = document.createElement("td");
        if (c.className) td.className = c.className;
        td.dataset.label = c.label || "";
        td.textContent = c.text;
        tr.appendChild(td);
      }
      tr.addEventListener("click", (ev) => selectEntry(e.id, ev));
      tr.addEventListener("dblclick", () => openEntryDetails(e));
      el.entriesBody.appendChild(tr);
    }
    el.emptyState.classList.toggle("hidden", rows.length > 0);
  }

  function updateActionButtons() {
    const groups = selectedGroupsForState();
    const group = groups.length === 1 ? groups[0] : selectedGroupForState();
    const exists = Boolean(group) && groups.length <= 1;
    const anySelected = groups.length > 0;
    const p = effectivePermissions();
    el.editBtn.disabled = !exists || !p.canWriteSpoilage;
    if (el.detailsBtn) el.detailsBtn.disabled = !exists;
    el.deleteBtn.disabled = !anySelected || !p.canDeleteSpoilage;
    el.deleteBtn.textContent = groups.length > 1 ? `Delete (${groups.length})` : "Delete";
    if (el.throwBtn) {
      el.throwBtn.disabled = !anySelected || !p.canWriteSpoilage || p.canRemoveStock === false;
      el.throwBtn.textContent = groups.length > 1
        ? `Thrown away selected (${groups.length})…` : "Thrown away…";
    }
    el.editBtn.title = p.canWriteSpoilage
      ? (groups.length > 1 ? "Edit one entry at a time — select a single row" : "")
      : "Your permission level cannot edit entries";
    if (el.detailsBtn) el.detailsBtn.title = exists
      ? "Show shelf / backstock lots and the shared note"
      : (groups.length > 1 ? "Select a single entry for Details" : "Select an entry first");
    el.deleteBtn.title = p.canDeleteSpoilage ? "" : "Admin permission required to delete";
    if (el.throwBtn) el.throwBtn.title = p.canWriteSpoilage
      ? (groups.length > 1
        ? "Mark every remaining unit in all selected entries as thrown away (asks once)"
        : "Mark selected entry thrown away (asks how many units)")
      : "Your permission level cannot mark entries thrown away";
    if (el.auditBtn) {
      el.auditBtn.disabled = !exists || !p.canAuditStock || p.canResetStock === false;
      el.auditBtn.title = p.canAuditStock
        ? "Quick admin shelf/backstock recount (no wizard)"
        : "Admin permission is required to audit stock";
    }
    const canExport = groups.length > 0;
    for (const btn of [el.exportSelCsvBtn, el.exportSelJsonBtn]) {
      if (!btn) continue;
      btn.disabled = !canExport;
      btn.title = canExport
        ? `Export ${groups.length} selected entry(ies)`
        : "Select one or more entries to export";
    }
  }

  function render() {
    updateHeader();
    renderTable(filteredGroups());
    updateStats();
    updateRedFlags();
    updateShortDateBanner();
    renderDashboard();
    syncQuickFilterChips();
    updateActionButtons();
    if (state.authed) scheduleActivityRefresh();
  }

  function updateSourceOptions() {
    const opts = [{ value: "", label: "All databases" }];
    for (const l of state.meta.labels || []) {
      opts.push({ value: l.label, label: `${l.label} (${l.count})` });
    }
    el.sourceFilter.textContent = "";
    for (const o of opts) {
      const opt = document.createElement("option");
      opt.value = o.value;
      opt.textContent = o.label;
      el.sourceFilter.appendChild(opt);
    }
    if (!opts.some((o) => o.value === state.source)) state.source = "";
    el.sourceFilter.value = state.source;
  }

  async function loadData(opts = {}) {
    try {
      const [meta, list] = await Promise.all([api("/api/meta"), api("/api/expirations")]);
      state.meta = meta;
      state.entries = list.entries || [];
      state.today = list.today || meta.today || "";
      if (!state.entries.some((e) => e.id === state.selectedId)) state.selectedId = null;
      for (const id of [...state.selectedIds]) {
        if (!state.entries.some((e) => Number(e.id) === Number(id))) state.selectedIds.delete(id);
      }
      updateSourceOptions();
      render();
      cacheState();
      setOffline(false);
      return true;
    } catch (err) {
      if (err && err.offline) {
        const cached = readLocal(CACHE_KEY, null);
        setOffline(true);
        if (cached) {
          state.meta = cached.meta || state.meta;
          state.entries = cached.entries || [];
          state.today = cached.today || state.today || "";
          if (!state.entries.some((e) => e.id === state.selectedId)) state.selectedId = null;
          updateSourceOptions();
          render();
          if (!opts.quiet) notice("Offline — showing local backup copy.");
          return true;
        }
        throw err;
      }
      throw err;
    }
  }

  // -----------------------------------------------------------------------
  // Login / logout / views
  // -----------------------------------------------------------------------
  function showLoginView() {
    state.authed = false;
    pendingConflict = null;
    closeModal();
    el.appView.classList.add("hidden");
    el.loginView.classList.remove("hidden");
    el.loginForm.classList.remove("hidden");
    el.changePwForm.classList.add("hidden");
    el.loginError.textContent = "";
    el.loginPassword.value = "";
    setTimeout(() => (el.loginUsername.value ? el.loginPassword : el.loginUsername).focus(), 30);
  }

  function showChangePasswordView(data) {
    state.authed = false;
    closeModal();
    el.appView.classList.add("hidden");
    el.loginView.classList.remove("hidden");
    el.loginForm.classList.add("hidden");
    el.changePwForm.classList.remove("hidden");
    el.loginUsername.value = (data && data.user && data.user.username) || el.loginUsername.value || "";
    el.newPassword.value = "";
    el.newPasswordConfirm.value = "";
    el.changePwError.textContent = "";
    el.changePwSub.textContent = (data && data.user && data.user.display_name)
      ? `${data.user.display_name}, set a new password before using the tools.`
      : "Temporary password accepted. Choose your own password to continue.";
    setTimeout(() => el.newPassword.focus(), 30);
  }

  function openPasswordModal() {
    state.modal = "password";
    el.passwordWho.textContent = state.user
      ? `${state.user.display_name || state.user.username} (username: ${state.user.username}; passwords are case-sensitive)`
      : "";
    el.pmNewPassword.value = "";
    el.pmConfirmPassword.value = "";
    el.pmError.textContent = "";
    showModal(el.passwordModal);
    setTimeout(() => el.pmNewPassword.focus(), 30);
  }

  async function savePasswordModal() {
    const np = el.pmNewPassword.value;
    const confirm = el.pmConfirmPassword.value;
    if (np.length < 6) { el.pmError.textContent = "Password must be at least 6 characters."; return; }
    if (np !== confirm) { el.pmError.textContent = "Passwords do not match."; return; }
    el.pmSave.disabled = true;
    el.pmError.textContent = "";
    try {
      const res = await api("/api/change-password", { method: "POST", body: { new_password: np, confirm_password: confirm } });
      applyIdentity(res);
      closeModal();
      notice("Password updated.");
    } catch (err) {
      el.pmError.textContent = err.message || "Could not update password.";
    } finally {
      el.pmSave.disabled = false;
    }
  }

  async function enterApp() {
    state.authed = true;
    el.loginView.classList.add("hidden");
    el.appView.classList.remove("hidden");
    applyPermissions();
    const ok = await loadData().then(() => true).catch(() => false);
    if (ok) {
      refreshCatalogCache();
      flushOutbox();
      loadActivity();
      maybeOpenInventoryCheckDeepLink();
    }
    if (state.permissions && state.permissions.canWriteSpoilage) focusScanInput(20);
  }

  let deepLinkBusy = false;

  async function maybeOpenInventoryCheckDeepLink() {
    if (deepLinkBusy) return;
    let params;
    try { params = new URLSearchParams(window.location.search); } catch (_) { return; }
    const upc = String(params.get("inventory_check") || "").trim();
    if (!upc) return;
    deepLinkBusy = true;
    try {
      if (!/^\d+$/.test(upc)) {
        notice("Inventory check link: invalid UPC/EAN.", true);
        return;
      }
      const intParam = (key) => {
        const raw = params.get(key);
        if (raw === null || raw === "") return null;
        const n = Number(raw);
        return Number.isSafeInteger(n) && n >= 0 ? n : null;
      };
      const total = intParam("total");
      let shelf = intParam("shelf");
      let backstock = intParam("backstock");
      if (shelf === null || backstock === null) {
        if (total !== null) {
          if (shelf === null) shelf = total;
          if (backstock === null) backstock = 0;
        } else {
          shelf = shelf ?? 0;
          backstock = backstock ?? 0;
        }
      }
      const prefill = { shelf, backstock, total: total ?? (shelf + backstock) };
      setScanMode("inventory", false);
      const data = await api(`/api/products/${encodeURIComponent(upc)}`);
      try {
        if (window.history && history.replaceState) {
          history.replaceState(null, "", window.location.pathname + window.location.hash);
        }
      } catch (_) { /* URL cleanup is best effort */ }
      openInventoryCheck(data.product, prefill);
      notice(`Spoilage check for ${data.product.title || upc} [${data.product.source || ""}] — verify expiration dates for the Barcode Inventory override total (${prefill.total} units).`);
    } catch (err) {
      if (err && err.status === 404) {
        notice(`${upc}: not found in reference databases — inventory check link could not open.`, true);
      } else {
        notice(`Inventory check link failed: ${(err && err.message) || "lookup failed"}`, true);
      }
    } finally {
      deepLinkBusy = false;
    }
  }

  function enterOfflineFromCache(cached) {
    state.authed = true;
    let ident = null;
    try { ident = JSON.parse(localStorage.getItem("spoilage_identity_v1") || "null"); } catch (_) {}
    if (ident && ident.user) applyIdentity({ user: ident.user, permissions: ident.permissions });
    else applyIdentity({ user: { username: "offline", display_name: "Offline user", role: "readonly" }, permissions: defaultPermissions("readonly") });
    el.loginView.classList.add("hidden");
    el.appView.classList.remove("hidden");
    if (cached) {
      state.meta = cached.meta || state.meta;
      state.entries = cached.entries || [];
      state.today = cached.today || "";
    }
    updateSourceOptions();
    render();
    setOffline(true);
    notice("Offline — using local backup copy.");
  }

  // -----------------------------------------------------------------------
  // Modals
  // -----------------------------------------------------------------------
  function showModal(modalEl) {
    modalEl.classList.remove("hidden");
    document.body.classList.add("modal-open");
  }

  function closeModal() {
    if (shortDateResolver) resolveShortDateWarning(false);
    [el.entryModal, el.reportModal, el.passwordModal, el.checkModal,
      el.recipientsModal, el.throwModal, el.undoModal, el.detailsModal,
      el.auditModal, el.shortDateModal, el.trashModal, el.unknownProductModal].forEach((modal) => {
      if (modal) modal.classList.add("hidden");
    });
    undoBusy = false;
    state.trashBusy = false;
    state.modal = null;
    state.editing = null;
    state.product = null;
    state.check = null;
    state.details = null;
    state.audit = null;
    state.unknownUpc = "";
    document.body.classList.remove("modal-open");
  }

  function formatUndoTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString();
  }

  function updateUndoApplyState() {
    if (!el.undoApplyBtn) return;
    const count = undoSelectedIds.size;
    el.undoApplyBtn.disabled = undoBusy || count === 0;
    el.undoApplyBtn.textContent = count > 1
      ? `Undo selected changes (${count})`
      : "Undo selected change(s)";
  }

  function renderUndoEntries() {
    if (!el.undoList) return;
    el.undoList.textContent = "";
    el.undoError.textContent = "";
    if (!undoEntries.length) {
      el.undoEmpty.textContent = `No recent edits by ${undoActor || "you"} in spoilage.`;
      el.undoEmpty.classList.remove("hidden");
    } else {
      el.undoEmpty.classList.add("hidden");
      for (const entry of undoEntries) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "undo-item" + (undoSelectedIds.has(Number(entry.id)) ? " selected" : "");
        btn.dataset.id = String(entry.id);
        btn.setAttribute("aria-pressed", undoSelectedIds.has(Number(entry.id)) ? "true" : "false");
        const when = document.createElement("span");
        when.className = "undo-time";
        when.textContent = formatUndoTime(entry.created_at);
        const summary = document.createElement("span");
        summary.className = "undo-summary";
        summary.textContent = entry.summary || entry.action || "Edit";
        btn.append(when, summary);
        btn.addEventListener("click", () => {
          const id = Number(entry.id);
          if (undoSelectedIds.has(id)) undoSelectedIds.delete(id);
          else undoSelectedIds.add(id);
          renderUndoEntries();
        });
        el.undoList.appendChild(btn);
      }
    }
    updateUndoApplyState();
  }

  async function loadUndoEntries() {
    try {
      const data = await api("/api/history?app=spoilage");
      if (state.modal !== "undo") return;
      undoEntries = Array.isArray(data.entries) ? data.entries : [];
      undoSelectedIds = new Set();
      const user = data.user || {};
      undoActor = user.actor || user.username || "you";
      el.undoWho.textContent = `Showing the last ${data.limit || 10} edits by ${undoActor}. Select one or more changes to undo.`;
      renderUndoEntries();
    } catch (err) {
      if (state.modal !== "undo") return;
      el.undoWho.textContent = "Recent spoilage edits";
      el.undoError.textContent = (err && err.offline)
        ? "Undo history needs a connection." : (err.message || "Could not load your recent edits.");
    }
  }

  async function openUndoModal() {
    if (!state.authed) return;
    const perms = effectivePermissions();
    if (!perms.canWriteSpoilage) {
      notice("Your permission level cannot undo spoilage changes.", true);
      return;
    }
    undoEntries = [];
    undoSelectedIds = new Set();
    undoBusy = false;
    undoActor = "";
    state.modal = "undo";
    el.undoWho.textContent = "Loading your recent edits…";
    el.undoList.textContent = "";
    el.undoEmpty.classList.add("hidden");
    el.undoError.textContent = "";
    updateUndoApplyState();
    showModal(el.undoModal);
    await loadUndoEntries();
  }

  async function applyUndoSelected() {
    if (!undoSelectedIds.size || undoBusy) return;
    undoBusy = true;
    updateUndoApplyState();
    el.undoError.textContent = "";
    const slug = state.dbSlug;
    const ids = [...undoSelectedIds].sort((a, b) => b - a);
    const summaries = [];
    let failure = null;
    try {
      for (const historyId of ids) {
        try {
          const res = await api("/api/spoilage/undo", {
            method: "POST",
            body: { id: historyId, op_id: opId() },
          });
          summaries.push((res && res.summary) || "");
        } catch (err) {
          failure = err;
          break;
        }
      }
      if (!failure) {
        undoBusy = false;
        closeModal();
        if (ids.length === 1) {
          notice(`Undone${summaries[0] ? `: ${summaries[0]}` : " recent change"}.`);
        } else {
          notice(`Undone ${ids.length} changes.`);
        }
        scheduleActivityRefresh();
        try {
          await loadData({ quiet: true });
        } catch (_) { /* undo already applied; next refresh will pick it up */ }
        return;
      }
      undoBusy = false;
      if (summaries.length) {
        try {
          await loadData({ quiet: true });
        } catch (_) { /* undo already applied; next refresh will pick it up */ }
      }
      let message = (failure && failure.offline)
        ? "Undo needs a connection." : (failure.message || "Could not undo that edit.");
      if (summaries.length) {
        message = `Undid ${summaries.length} of ${ids.length} changes. ${message}`;
      }
      if (summaries.length || (failure && failure.status === 404)) {
        await loadUndoEntries();
        el.undoError.textContent = message;
      } else {
        renderUndoEntries();
        el.undoError.textContent = message;
      }
      updateUndoApplyState();
    } finally {
      if (undoBusy) {
        undoBusy = false;
        updateUndoApplyState();
      }
    }
  }

  function updateTrashRestoreState() {
    if (!el.trashRestoreBtn) return;
    const count = state.trashSelected.size;
    el.trashRestoreBtn.disabled = state.trashBusy || count === 0;
    el.trashRestoreBtn.textContent = count > 1
      ? `Restore selected entries (${count})`
      : "Restore selected entry";
  }

  function renderTrashEntries() {
    if (!el.trashList) return;
    el.trashList.textContent = "";
    el.trashError.textContent = "";
    if (!state.trashEntries.length) {
      el.trashEmpty.textContent = "Trash is empty. Deleted entries stay here for 14 days before they are permanently removed.";
      el.trashEmpty.classList.remove("hidden");
    } else {
      el.trashEmpty.classList.add("hidden");
      for (const entry of state.trashEntries) {
        const tid = Number(entry.trash_id || entry.id);
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "undo-item trash-item" + (state.trashSelected.has(tid) ? " selected" : "");
        btn.dataset.id = String(tid);
        btn.setAttribute("aria-pressed", state.trashSelected.has(tid) ? "true" : "false");
        const when = document.createElement("span");
        when.className = "undo-time";
        const left = entry.days_left != null ? `${Number(entry.days_left)} day(s) left` : "14 days";
        when.textContent = `Deleted ${formatUndoTime(entry.deleted_at)} · ${left}`;
        const summary = document.createElement("span");
        summary.className = "undo-summary";
        const title = entry.title || "(unknown product)";
        const remaining = Math.max(0, Number(entry.remaining_quantity != null
          ? entry.remaining_quantity : (Number(entry.quantity || 0) - Number(entry.thrown_away || 0))));
        const bits = [title, `expires ${entry.expiration_date || ""}`
          + ` · ${remaining} unit(s)`, `UPC ${entry.upc || ""}`];
        if (entry.source_db) bits.push(String(entry.source_db));
        summary.textContent = bits.join(" — ");
        btn.append(when, summary);
        btn.addEventListener("click", () => {
          if (state.trashSelected.has(tid)) state.trashSelected.delete(tid);
          else state.trashSelected.add(tid);
          renderTrashEntries();
        });
        el.trashList.appendChild(btn);
      }
    }
    updateTrashRestoreState();
  }

  async function loadTrashEntries() {
    el.trashSummary.textContent = "Loading Trash…";
    try {
      const data = await api("/api/expirations/trash");
      if (state.modal !== "trash") return;
      state.trashEntries = Array.isArray(data.entries) ? data.entries : [];
      state.trashSelected = new Set();
      const keep = Number(data.retention_days || 14);
      const purged = Number(data.purged || 0);
      el.trashSummary.textContent =
        `Deleted entries stay in Trash for ${keep} days, then are deleted permanently.` +
        (purged ? ` ${purged} expired entr${purged === 1 ? "y was" : "ies were"} just removed.` : "") +
        " Select an entry to restore it to the inventory.";
      renderTrashEntries();
    } catch (err) {
      if (state.modal !== "trash") return;
      state.trashEntries = [];
      state.trashSelected = new Set();
      el.trashSummary.textContent = "Trash can";
      el.trashError.textContent = (err && err.offline)
        ? "Trash needs a connection." : (err && err.message) || "Could not load Trash.";
      renderTrashEntries();
    }
  }

  async function openTrashModal() {
    if (!state.authed) return;
    const perms = effectivePermissions();
    if (!perms.canDeleteSpoilage) {
      notice("Admin permission is required to open the Trash can.", true);
      return;
    }
    state.modal = "trash";
    state.trashEntries = [];
    state.trashSelected = new Set();
    state.trashBusy = false;
    el.trashSummary.textContent = "Loading Trash…";
    el.trashList.textContent = "";
    el.trashEmpty.classList.add("hidden");
    el.trashError.textContent = "";
    updateTrashRestoreState();
    showModal(el.trashModal);
    await loadTrashEntries();
  }

  async function applyTrashRestore() {
    if (!state.trashSelected.size || state.trashBusy) return;
    state.trashBusy = true;
    updateTrashRestoreState();
    el.trashError.textContent = "";
    const ids = [...state.trashSelected].sort((a, b) => a - b);
    let restored = 0;
    let lastError = null;
    for (const tid of ids) {
      try {
        await api("/api/expirations/trash/restore", {
          method: "POST",
          body: { id: tid, op_id: opId() },
        });
        restored += 1;
      } catch (err) {
        lastError = err;
        if (!err || !err.offline) break;
      }
    }
    state.trashBusy = false;
    if (restored > 0) {
      closeModal();
      notice(`Restored ${restored} deleted entr${restored === 1 ? "y" : "ies"} from Trash.`);
      scheduleActivityRefresh();
      try { await loadData({ quiet: true }); } catch (_) { /* next refresh will pick it up */ }
      return;
    }
    const message = (lastError && lastError.offline)
      ? "Restoring from Trash needs a connection."
      : (lastError && lastError.message) || "Could not restore that deleted entry.";
    el.trashError.textContent = message;
    if (lastError && lastError.status === 404) await loadTrashEntries();
    else updateTrashRestoreState();
  }

  function stockSummary(upc) {
    const out = { total: 0, shelf: 0, backstock: 0 };
    for (const e of state.entries) {
      if (e.upc !== upc) continue;
      const qty = Math.max(0, Number(e.quantity || 0) - Number(e.thrown_away || 0));
      const loc = (e.location || "backstock") === "shelf" ? "shelf" : "backstock";
      out[loc] += qty;
      out.total += qty;
    }
    return out;
  }

  function parseDeliveryQuantity(value, label) {
    const raw = String(value == null ? "" : value).trim();
    if (raw === "") return 0;
    if (!/^\d+$/.test(raw)) throw new Error(`${label} must be a whole number (0 or more).`);
    const n = Number(raw);
    if (!Number.isSafeInteger(n) || n > 10000000) throw new Error(`${label} is too large.`);
    return n;
  }

  function updateEntryStockInfo() {
    if (!state.product || !el.entryStockInfo) return;
    const st = stockSummary(state.product.upc);
    if (state.editing) {
      const oldQty = Number(state.editing.quantity || 0);
      const raw = el.entryQty ? String(el.entryQty.value || "").trim() : "";
      let hint = "  →  enter units to see the new stock total";
      if (/^\d+$/.test(raw)) {
        const after = Math.max(0, st.total - oldQty + Number(raw));
        hint = `  →  after this entry: ${after} units`;
      }
      el.entryStockInfo.textContent = `Current stock: ${st.total} units total (Shelf ${st.shelf} · Backstock ${st.backstock})${hint}`;
      return;
    }
    const rawS = el.entryShelfQty ? String(el.entryShelfQty.value || "").trim() : "";
    const rawB = el.entryBackQty ? String(el.entryBackQty.value || "").trim() : "";
    let hint = "  →  enter shelf / backstock units to see the new stock total";
    if ((!rawS || /^\d+$/.test(rawS)) && (!rawB || /^\d+$/.test(rawB)) && (rawS || rawB)) {
      const addS = Number(rawS || 0);
      const addB = Number(rawB || 0);
      hint = `  →  after this delivery: Shelf ${st.shelf + addS} · Backstock ${st.backstock + addB} · Total ${st.total + addS + addB} units`;
    }
    el.entryStockInfo.textContent = `Current stock: ${st.total} units total (Shelf ${st.shelf} · Backstock ${st.backstock})${hint}`;
  }

  function renderEntryDetails(group) {
    if (!el.detailsModal || !group) return;
    const bits = [group.title || "(unknown product)", group.brand, group.category,
      group.size, group.source_db].filter(Boolean);
    el.detailsTitle.textContent = "Entry details";
    el.detailsProduct.textContent = bits.join(" · ");
    el.detailsUpc.textContent =
      `UPC/EAN  ${group.upc}  ·  Expires ${group.expiration_date}  ·  ${group._status || ""}`;
    const thrown = Number(group.thrown_away || 0);
    el.detailsSummary.textContent =
      `Total remaining: ${Number(group.remaining_quantity || 0)} unit(s) · ` +
      `Shelf ${Number(group.shelf_remaining || 0)} · ` +
      `Backstock ${Number(group.backstock_remaining || 0)} · ` +
      `Total qty ${Number(group.quantity || 0)} unit(s)` +
      (thrown ? ` · ${thrown} thrown away` : "");
    el.detailsLots.textContent = "";
    const perms = effectivePermissions();
    for (const lot of group.lots || []) {
      const wrap = document.createElement("div");
      wrap.className = "details-lot";
      const info = document.createElement("div");
      info.className = "details-lot-info";
      const loc = (lot.location || "backstock") === "shelf" ? "Shelf" : "Backstock";
      const parts = [
        loc, `entry #${lot.id}`,
        `${Number(lot.quantity || 0)} unit(s)`,
        `${Number(lot._remaining != null ? lot._remaining : lot.remaining_quantity || 0)} remaining`,
      ];
      if (Number(lot.thrown_away || 0) > 0) parts.push(`${Number(lot.thrown_away)} thrown away`);
      parts.push(lot.entry_mode || "delivery");
      parts.push(`logged ${formatLogged(lot.recorded_at)}`);
      info.textContent = parts.join(" · ");
      wrap.appendChild(info);
      const buttons = document.createElement("div");
      buttons.className = "details-lot-buttons";
      const addBtn = (label, handler, disabled) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn";
        btn.textContent = label;
        btn.disabled = Boolean(disabled);
        btn.addEventListener("click", handler);
        buttons.appendChild(btn);
      };
      addBtn("Edit lot…", () => {
        state.selectedId = lot.id;
        closeModal();
        editEntry(lot.id);
      }, !perms.canWriteSpoilage);
      addBtn("Throw away…", () => {
        state.selectedId = lot.id;
        closeModal();
        openThrowForEntry(lot.id);
      }, !perms.canWriteSpoilage);
      addBtn("Delete lot", () => {
        state.selectedId = lot.id;
        closeModal();
        deleteEntryById(lot.id);
      }, !perms.canDeleteSpoilage);
      wrap.appendChild(buttons);
      el.detailsLots.appendChild(wrap);
    }
  }

  function openEntryDetails(group) {
    if (!group) return;
    const perms = effectivePermissions();
    state.modal = "details";
    state.details = { upc: group.upc, expiration_date: group.expiration_date, key: group.key };
    el.detailsNote.value = group.note || "";
    el.detailsNote.disabled = !perms.canWriteSpoilage;
    el.detailsNoteSaveBtn.disabled = !perms.canWriteSpoilage;
    el.detailsNoteStatus.textContent = "";
    el.detailsNote.setAttribute("maxlength", "1000");
    renderEntryDetails(group);
    showModal(el.detailsModal);
  }

  function openDetailsSelected() {
    const group = selectedGroupForState();
    if (!group) {
      notice("Select an expiration entry first to see its details.", true);
      return;
    }
    openEntryDetails(group);
  }

  async function saveDetailsNote() {
    const d = state.details;
    if (!d) return;
    const perms = effectivePermissions();
    if (!perms.canWriteSpoilage) {
      el.detailsNoteStatus.textContent = "Your permission level cannot edit notes.";
      return;
    }
    const note = String(el.detailsNote.value || "").replace(/\r\n/g, "\n").trim();
    if (note.length > 1000) {
      el.detailsNoteStatus.textContent = "Note is too long (max 1000 characters).";
      return;
    }
    const group = groupFromState(d.upc, d.expiration_date);
    if (!group) {
      el.detailsNoteStatus.textContent = "This entry no longer exists.";
      return;
    }
    if ((group.note || "") === note) {
      el.detailsNoteStatus.textContent = "No changes to save.";
      return;
    }
    el.detailsNoteSaveBtn.disabled = true;
    const applyLocalNote = (savedNote) => {
      for (const e of state.entries) {
        if (e.upc === d.upc && e.expiration_date === d.expiration_date) e.note = savedNote;
      }
      cacheState();
      const refreshed = groupFromState(d.upc, d.expiration_date);
      if (refreshed) renderEntryDetails(refreshed);
      el.detailsNote.value = savedNote;
      render();
    };
    try {
      const res = await api("/api/expirations/note", {
        method: "POST",
        body: { upc: d.upc, expiration_date: d.expiration_date, note, op_id: opId() },
      });
      const savedNote = res && res.note != null ? String(res.note) : note;
      applyLocalNote(savedNote);
      el.detailsNoteStatus.textContent = res && res.updated === false
        ? "No changes to save." : "Note saved ✓";
      notice(`Note saved: ${(group.title || d.upc)} — expires ${d.expiration_date}.`);
      scheduleActivityRefresh();
    } catch (err) {
      if (err && err.offline) {
        applyLocalNote(note);
        queueOp("POST", "/api/expirations/note", {
          upc: d.upc, expiration_date: d.expiration_date, note,
        });
        el.detailsNoteStatus.textContent = "Saved offline — will sync.";
        notice("Note saved offline — queued for sync.");
      } else {
        el.detailsNoteStatus.textContent = (err && err.message) || "Could not save the note.";
      }
    } finally {
      el.detailsNoteSaveBtn.disabled = !perms.canWriteSpoilage;
    }
  }

  function updateAuditResult() {
    if (!el.auditResult) return;
    const s = String(el.auditShelfInput.value || "").trim();
    const b = String(el.auditBackstockInput.value || "").trim();
    if (/^\d+$/.test(s) && /^\d+$/.test(b)) {
      el.auditResult.textContent =
        `Barcode Inventory stock will update to match: Shelf ${Number(s)} · ` +
        `Backstock ${Number(b)} · Total ${Number(s) + Number(b)} units`;
    } else {
      el.auditResult.textContent = "Enter whole-number counts for shelf and backstock.";
    }
  }

  function openAuditStock() {
    const perms = effectivePermissions();
    if (!perms.canAuditStock) {
      notice("Admin permission is required to audit stock.", true);
      return;
    }
    const group = selectedGroupForState();
    if (!group) {
      notice("Select an expiration entry first, then use Audit stock.", true);
      return;
    }
    if (state.offlineMode || navigator.onLine === false) {
      notice("Audit stock requires a connection.", true);
      return;
    }
    state.modal = "audit";
    state.audit = {
      upc: group.upc, expiration_date: group.expiration_date,
      title: group.title || "", key: group.key,
    };
    const bits = [group.title || "(unknown product)", group.brand, group.category,
      group.size, group.source_db].filter(Boolean);
    el.auditTitle.textContent = "Audit stock";
    el.auditProduct.textContent = bits.join(" · ");
    el.auditUpc.textContent = `UPC/EAN  ${group.upc}  ·  Expires ${group.expiration_date}`;
    el.auditCurrent.textContent =
      `On record for this date: Shelf ${Number(group.shelf_remaining || 0)} · ` +
      `Backstock ${Number(group.backstock_remaining || 0)} · ` +
      `Total ${Number(group.remaining_quantity || 0)} unit(s).`;
    el.auditShelfInput.value = String(Number(group.shelf_remaining || 0));
    el.auditBackstockInput.value = String(Number(group.backstock_remaining || 0));
    el.auditError.textContent = "";
    updateAuditResult();
    showModal(el.auditModal);
    setTimeout(() => el.auditShelfInput.focus(), 30);
  }

  async function submitAuditStock() {
    if (state.modal !== "audit" || !state.audit) return;
    const audit = state.audit;
    el.auditError.textContent = "";
    const sRaw = String(el.auditShelfInput.value || "").trim();
    const bRaw = String(el.auditBackstockInput.value || "").trim();
    if (!/^\d+$/.test(sRaw) || !/^\d+$/.test(bRaw)) {
      el.auditError.textContent = "Shelf and backstock counts must be whole numbers (0 or more).";
      return;
    }
    const shelf = Number(sRaw);
    const backstock = Number(bRaw);
    if (!Number.isSafeInteger(shelf) || !Number.isSafeInteger(backstock)) {
      el.auditError.textContent = "Stock / inventory is too large.";
      return;
    }
    el.auditSaveBtn.disabled = true;
    try {
      const res = await api("/api/expirations/audit-stock", {
        method: "POST",
        body: {
          upc: audit.upc, expiration_date: audit.expiration_date,
          shelf, backstock, op_id: opId(),
        },
      });
      let stockMsg = "";
      if (res.inventory) {
        const inv = res.inventory;
        if (inv.error) {
          stockMsg = ` Barcode Inventory stock update failed: ${inv.error}`;
        } else if (inv.found === false) {
          stockMsg = " Barcode Inventory row not found — stock was not updated.";
        } else {
          stockMsg = ` Barcode Inventory stock ${inv.updated ? "updated" : "in sync"}:` +
            ` Shelf ${inv.shelf_stock} · Backstock ${inv.back_stock} · Total ${inv.quantity_on_hand}.`;
        }
      }
      closeModal();
      await loadData();
      notice(`Stock audit saved: ${audit.title || audit.upc} — expires ${audit.expiration_date} · ` +
        `Shelf ${shelf} · Backstock ${backstock} · Total ${shelf + backstock} unit(s).${stockMsg}`);
      scheduleActivityRefresh();
    } catch (err) {
      if (err && err.offline) {
        el.auditError.textContent = "Audit stock requires a connection.";
        return;
      }
      el.auditError.textContent = (err && err.message) || "Could not save the stock audit.";
    } finally {
      el.auditSaveBtn.disabled = false;
    }
  }

  function openEntryModal(product, entry) {
    const perms = effectivePermissions();
    if (!perms.canWriteSpoilage) {
      notice("Read-only accounts cannot add or edit spoilage entries.", true);
      return;
    }
    state.modal = "entry";
    state.product = product;
    state.editing = entry || null;
    el.entrySaveBtn.disabled = false;
    el.entryModalTitle.textContent = entry ? "Edit expiration" : "Log delivery";
    if (el.entryDeliveryFields) el.entryDeliveryFields.classList.toggle("hidden", Boolean(entry));
    if (el.entryEditFields) el.entryEditFields.classList.toggle("hidden", !entry);
    const bits = [product.title || "(no title)"];
    for (const k of ["brand", "category", "size", "source"]) {
      if (product[k]) bits.push(String(product[k]));
    }
    el.entryProduct.textContent = bits.join(" · ");
    el.entryUpc.textContent = `UPC/EAN  ${product.upc || ""}`;
    el.entryDate.value = entry ? entry.expiration_date : "";
    if (el.entryShelfQty) el.entryShelfQty.value = "";
    if (el.entryBackQty) el.entryBackQty.value = "";
    if (el.entryQty) el.entryQty.value = entry ? String(entry.quantity) : "";
    if (el.entryLocation) el.entryLocation.value = entry ? (entry.location || "backstock") : "backstock";
    el.entryError.textContent = "";
    updateEntryStockInfo();
    showModal(el.entryModal);
    setTimeout(() => el.entryDate.focus(), 30);
  }

  // ---------------------------------------------------------------------
  // Inventory check mode: location -> total -> expiration-date/unit lots
  // ---------------------------------------------------------------------
  function openInventoryCheck(product, prefill = null) {
    const perms = effectivePermissions();
    if (!perms.canWriteSpoilage) {
      notice("Read-only accounts cannot perform inventory checks.", true);
      return;
    }
    if (state.offlineMode || navigator.onLine === false) {
      notice("Inventory check requires a connection (offline backup only supports delivery check-in).", true);
      return;
    }
    const st = stockSummary(product.upc);
    const pre = prefill && typeof prefill === "object" ? {
      shelf: Math.max(0, Number(prefill.shelf ?? 0) || 0),
      backstock: Math.max(0, Number(prefill.backstock ?? 0) || 0),
      total: Math.max(0, Number(prefill.total ?? (Number(prefill.shelf ?? 0) + Number(prefill.backstock ?? 0))) || 0),
    } : null;
    state.modal = "check";
    state.check = {
      product, location: "", total: 0, lots: [], assigned: 0, step: "location",
      stock: { ...st }, prefill: pre,
    };
    if (el.checkPrefillNote) {
      if (pre) {
        el.checkPrefillNote.textContent =
          `Barcode Inventory audit override set stock to Shelf ${pre.shelf} · Backstock ${pre.backstock} · Total ${pre.total} units. ` +
          "Verify expiration dates for this total (the chosen location's total is prefilled).";
        el.checkPrefillNote.classList.remove("hidden");
      } else {
        el.checkPrefillNote.textContent = "";
        el.checkPrefillNote.classList.add("hidden");
      }
    }
    const bits = [product.title || "(no title)"];
    for (const k of ["brand", "category", "size", "source"]) {
      if (product[k]) bits.push(String(product[k]));
    }
    el.checkProduct.textContent = bits.join(" · ");
    el.checkUpc.textContent = `UPC/EAN  ${product.upc || ""}`;
    el.checkStockInfo.textContent = `Stock on record: ${st.total} units (Shelf ${st.shelf} · Backstock ${st.backstock})`;
    el.checkTotalInput.value = "";
    el.checkDate.value = "";
    el.checkQty.value = "";
    el.checkError.textContent = "";
    checkShowStep("location");
    showModal(el.checkModal);
  }

  function checkShowStep(step) {
    if (!state.check) return;
    state.check.step = step;
    el.checkModal.dataset.step = step;
    el.checkStepLocation.classList.toggle("hidden", step !== "location");
    el.checkStepTotal.classList.toggle("hidden", step !== "total");
    el.checkStepLots.classList.toggle("hidden", step !== "lots");
    el.checkStepConfirm.classList.toggle("hidden", step !== "confirm");
    if (step === "total") {
      const loc = state.check.location === "shelf" ? "Shelf" : "Backstock";
      el.checkTotalLabel.textContent = `How many total units did you count? (${loc})`;
      setTimeout(() => el.checkTotalInput.focus(), 20);
    } else if (step === "lots") {
      const loc = state.check.location === "shelf" ? "Shelf" : "Backstock";
      el.checkLotsHeading.textContent = `Expiration date + unit count (${loc})`;
      setTimeout(() => el.checkDate.focus(), 20);
    } else if (step === "confirm") {
      renderCheckConfirmSummary();
      setTimeout(() => el.checkConfirmSaveBtn.focus(), 20);
    }
  }

  function checkPlannedStock() {
    if (!state.check) return { shelf: 0, backstock: 0, total: 0 };
    const old = state.check.stock || { shelf: 0, backstock: 0, total: 0 };
    const counted = Number(state.check.assigned || 0);
    const shelf = state.check.location === "shelf"
      ? counted : Number(old.shelf || 0);
    const backstock = state.check.location === "backstock"
      ? counted : Number(old.backstock || 0);
    return { shelf, backstock, total: shelf + backstock };
  }

  function renderCheckConfirmSummary() {
    if (!state.check || !el.checkConfirmSummary) return;
    const chk = state.check;
    const loc = chk.location === "shelf" ? "Shelf stock" : "Backstock";
    const old = chk.stock || { shelf: 0, backstock: 0, total: 0 };
    const next = checkPlannedStock();
    const lotLines = chk.lots.length
      ? chk.lots.map((lot, i) => `${i + 1}. ${lot.expiration_date} — ${lot.quantity} units`).join("\n")
      : "No lots — 0 units counted for this location (clears its stored lots).";
    el.checkConfirmSummary.textContent = [
      `Product: ${chk.product.title || chk.product.upc}`,
      `UPC/EAN: ${chk.product.upc || ""}`,
      `Location: ${loc}`,
      `Counted: ${chk.assigned} unit(s) across ${chk.lots.length} lot(s)`,
      "Lots:",
      lotLines,
      `Stock on record: ${old.total} units (Shelf ${old.shelf} · Backstock ${old.backstock})`,
      `Barcode Inventory stock will update to match: Shelf ${next.shelf} · Backstock ${next.backstock} · Total ${next.total} units`,
    ].join("\n");
  }

  function checkGoConfirm() {
    if (!state.check) return;
    el.checkError.textContent = "";
    el.checkDate.value = "";
    el.checkQty.value = "";
    checkUpdateLots();
    checkShowStep("confirm");
  }

  function checkConfirmBack() {
    if (!state.check) return;
    el.checkError.textContent = "";
    checkUpdateLots();
    checkShowStep(state.check.total > 0 ? "lots" : "total");
  }

  function checkChooseLocation(loc) {
    if (!state.check) return;
    state.check.location = loc;
    state.check.total = 0;
    state.check.lots = [];
    state.check.assigned = 0;
    const pre = state.check.prefill;
    el.checkTotalInput.value = pre
      ? String(loc === "shelf" ? pre.shelf : pre.backstock) : "";
    el.checkError.textContent = "";
    checkShowStep("total");
  }

  function checkTotalBack() {
    el.checkError.textContent = "";
    checkShowStep("location");
  }

  function checkUpdateLots() {
    if (!state.check) return;
    const { total, assigned, lots } = state.check;
    const remaining = Math.max(0, total - assigned);
    el.checkProgress.textContent = remaining
      ? `${assigned} of ${total} units assigned · ${remaining} remaining — add a date and unit count`
      : `${assigned} of ${total} units assigned`;
    if (lots.length) {
      el.checkLotsList.textContent = "Lots added:\n" + lots
        .map((lot, i) => `${i + 1}. ${lot.expiration_date} — ${lot.quantity} units`).join("\n");
    } else {
      el.checkLotsList.textContent = "";
    }
    el.checkRemoveBtn.disabled = !lots.length;
  }

  async function submitInventoryCheck() {
    if (!state.check) return;
    const chk = state.check;
    el.checkError.textContent = "";
    el.checkAddBtn.disabled = true;
    el.checkConfirmSaveBtn.disabled = true;
    try {
      const res = await api("/api/expirations/check", {
        method: "POST",
        body: {
          upc: chk.product.upc,
          location: chk.location,
          lots: chk.lots,
          op_id: opId(),
        },
      });
      const title = chk.product.title || chk.product.upc;
      let stockMsg = "";
      if (res.inventory) {
        const inv = res.inventory;
        if (inv.error) {
          stockMsg = ` Barcode Inventory stock update failed: ${inv.error}`;
        } else if (inv.found === false) {
          stockMsg = " Barcode Inventory row not found — stock was not updated.";
        } else {
          stockMsg = ` Barcode Inventory stock ${inv.updated ? "updated" : "in sync"}:` +
            ` Shelf ${inv.shelf_stock} · Backstock ${inv.back_stock} · Total ${inv.quantity_on_hand}.`;
        }
      }
      closeModal();
      await loadData();
      notice(`Inventory check saved: ${title} — ${chk.location} ${res.units} unit(s) across ${res.lots} lot(s).${stockMsg}`);
    } catch (err) {
      if (err && err.offline) {
        el.checkError.textContent = "Inventory check needs a connection — nothing changed. Reconnect and try again.";
      } else {
        el.checkError.textContent = (err && err.message) || "Could not save inventory check.";
      }
    } finally {
      el.checkAddBtn.disabled = false;
      el.checkConfirmSaveBtn.disabled = false;
    }
  }

  function checkSubmitTotal() {
    if (!state.check) return;
    const raw = String(el.checkTotalInput.value || "").trim();
    if (!/^\d+$/.test(raw)) {
      el.checkError.textContent = "Total units must be a whole number (0 or more).";
      return;
    }
    const total = Number(raw);
    if (!Number.isSafeInteger(total)) {
      el.checkError.textContent = "Total units is too large.";
      return;
    }
    el.checkError.textContent = "";
    state.check.total = total;
    state.check.lots = [];
    state.check.assigned = 0;
    if (total === 0) {
      checkGoConfirm();
      return;
    }
    el.checkDate.value = "";
    el.checkQty.value = "";
    checkUpdateLots();
    checkShowStep("lots");
  }

  function checkAddLot() {
    if (!state.check) return;
    const date = el.checkDate.value;
    const qtyRaw = String(el.checkQty.value || "").trim();
    if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) {
      el.checkError.textContent = "Enter the expiration date (YYYY-MM-DD).";
      return;
    }
    if (!/^\d+$/.test(qtyRaw) || Number(qtyRaw) < 1) {
      el.checkError.textContent = "Unit count must be a whole number (1 or more).";
      return;
    }
    const qty = Number(qtyRaw);
    if (!Number.isSafeInteger(qty)) {
      el.checkError.textContent = "Unit count is too large.";
      return;
    }
    const remaining = state.check.total - state.check.assigned;
    if (qty > remaining) {
      el.checkError.textContent = `Only ${remaining} unit(s) remain to assign to dates.`;
      return;
    }
    state.check.lots.push({ expiration_date: date, quantity: qty });
    state.check.assigned += qty;
    el.checkError.textContent = "";
    if (state.check.assigned >= state.check.total) {
      checkGoConfirm();
      return;
    }
    el.checkDate.value = "";
    el.checkQty.value = "";
    checkUpdateLots();
    setTimeout(() => el.checkDate.focus(), 20);
  }

  function checkRemoveLast() {
    if (!state.check || !state.check.lots.length) return;
    const popped = state.check.lots.pop();
    state.check.assigned = Math.max(0, state.check.assigned - Number(popped.quantity || 0));
    el.checkError.textContent = "";
    checkUpdateLots();
  }

  function openThrowModal() {
    const perms = effectivePermissions();
    if (!perms.canWriteSpoilage) {
      notice("Read-only accounts cannot mark entries thrown away.", true);
      return;
    }
    const groups = selectedGroupsForState();
    if (groups.length > 1) {
      bulkThrowAwayGroups(groups);
      return;
    }
    const group = groups[0] || selectedGroupForState();
    if (!group) {
      notice("Select an expiration entry first, then mark it thrown away.", true);
      return;
    }
    if ((group.lots || []).length > 1) {
      notice("This entry has multiple shelf/backstock lots — choose a lot in Details to mark thrown away.");
      openEntryDetails(group);
      return;
    }
    openThrowForEntry(group.id);
  }

  async function bulkThrowAwayGroups(groups) {
    const perms = effectivePermissions();
    if (!perms.canWriteSpoilage) {
      notice("Read-only accounts cannot mark entries thrown away.", true);
      return;
    }
    const preview = groups.slice(0, 6).map((g) =>
      `${g.title || g.upc} — ${Number(g.remaining_quantity || 0)} unit(s) · expires ${g.expiration_date}`
    ).join("\n") + (groups.length > 6 ? "\n…" : "");
    if (!window.confirm(
      `Mark all remaining units in ${groups.length} selected entry(ies) as thrown away?\n\n` +
      `${preview}\n\nBarcode Inventory stock will be updated to match.`)) {
      notice("Thrown away cancelled — nothing changed.");
      return;
    }
    let changed = 0;
    let offline = false;
    let failed = 0;
    for (const g of groups) {
      for (const lot of g.lots || []) {
        const id = Number(lot.id || 0);
        const entry = state.entries.find((x) => Number(x.id) === id);
        if (!entry) continue;
        const qty = Number(entry.quantity || 0);
        const current = Math.max(0, Number(entry.thrown_away || 0));
        if (qty <= current) continue;
        const body = {
          thrown_away: qty, op_id: opId(), base_rev: Number(entry.rev || 0),
          base_fields: { thrown_away: current },
        };
        try {
          const res = await api(`/api/expirations/${id}`, { method: "PATCH", body });
          if (res && res.entry) Object.assign(entry, res.entry);
          changed += 1;
        } catch (err) {
          if (err && err.offline) {
            queueOp("PATCH", `/api/expirations/${id}`, { thrown_away: qty });
            entry.thrown_away = qty;
            changed += 1;
            offline = true;
          } else if (err && err.status === 409 && err.conflict) {
            failed += 1;
            notice(`Bulk throw away stopped at entry #${id}: ${err.message || "changed elsewhere"}.`, true);
            break;
          } else {
            failed += 1;
          }
        }
      }
      if (failed && !offline) break;
    }
    clearSelectionState();
    cacheState();
    await loadData().catch(() => {});
    if (offline) {
      render();
      notice(`Marked ${changed} lot(s) thrown away offline — will sync.`);
    } else {
      notice(`Marked ${changed} lot(s) thrown away across ${groups.length} selected entries` +
        (failed ? ` (${failed} failed)` : "") + ".");
    }
  }

  function openThrowForEntry(entryId) {
    const perms = effectivePermissions();
    if (!perms.canWriteSpoilage) {
      notice("Read-only accounts cannot mark entries thrown away.", true);
      return;
    }
    const e = state.entries.find((x) => x.id === entryId);
    if (!e) { render(); return; }
    const qty = Number(e.quantity || 0);
    const thrown = Math.max(0, Number(e.thrown_away || 0));
    const remaining = Math.max(0, qty - thrown);
    state.selectedId = entryId;
    state.modal = "throw";
    el.throwEntryInfo.textContent =
      `${e.title || "(unknown product)"} · UPC ${e.upc} · Expires ${e.expiration_date} · ` +
      `${qty} unit(s) total · ${remaining} remaining · ${thrown} thrown away`;
    el.throwInput.value = String(thrown > 0 ? thrown : qty);
    el.throwHint.textContent =
      `Enter 0–${qty}. Confirming marks this row with strikethrough; enter 0 to clear the mark.`;
    el.throwError.textContent = "";
    el.throwSaveBtn.disabled = false;
    showModal(el.throwModal);
    setTimeout(() => { el.throwInput.focus(); el.throwInput.select(); }, 30);
  }

  function offlineThrowSave(entry, units) {
    const qty = Number(entry.quantity || 0);
    if (entry.id < 0) {
      const q = outbox();
      const pending = q.find((op) => op.method === "POST" &&
        op.path === "/api/expirations" && op.body && op.body.temp_id === entry.id);
      if (pending) {
        pending.body.thrown_away = units;
        saveOutbox(q);
      }
    } else {
      queueOp("PATCH", `/api/expirations/${entry.id}`, { thrown_away: units });
    }
    entry.thrown_away = units;
    entry.remaining_quantity = Math.max(0, qty - units);
    entry.updated_at = new Date().toISOString();
    state.selectedId = entry.id;
    closeModal();
    cacheState();
    render();
    notice(units > 0
      ? `Marked thrown away offline — ${entry.title || entry.upc}: ${units} of ${qty} unit(s) thrown away (${Math.max(0, qty - units)} remaining).`
      : `Cleared thrown-away mark offline — ${entry.title || entry.upc}.`);
  }

  async function submitThrowaway() {
    if (state.modal !== "throw") return;
    const entry = state.entries.find((x) => x.id === state.selectedId);
    if (!entry) { closeModal(); return; }
    const qty = Number(entry.quantity || 0);
    const currentThrown = Math.max(0, Number(entry.thrown_away || 0));
    const raw = String(el.throwInput.value || "").trim();
    if (!/^\d+$/.test(raw)) {
      el.throwError.textContent = "Units thrown away must be a whole number (0 or more).";
      return;
    }
    const units = Number(raw);
    if (!Number.isSafeInteger(units)) {
      el.throwError.textContent = "Units thrown away is too large.";
      return;
    }
    if (units > qty) {
      el.throwError.textContent = `Thrown away units cannot exceed the entry's units (${qty}).`;
      return;
    }
    if (units === currentThrown) {
      closeModal();
      notice("No changes to thrown away.");
      return;
    }
    el.throwError.textContent = "";
    el.throwSaveBtn.disabled = true;
    const body = {
      thrown_away: units,
      op_id: opId(),
      base_rev: Number(entry.rev || 0),
      base_fields: { thrown_away: currentThrown },
    };
    const applySaved = async (savedEntry, message) => {
      state.selectedId = savedEntry ? savedEntry.id : entry.id;
      closeModal();
      await loadData();
      notice(message);
      scheduleActivityRefresh();
    };
    const noticesSuffix = (data) => {
      const ns = Array.isArray(data && data.notices) ? data.notices : [];
      if (!ns.length) return "";
      return " Also changed elsewhere: " +
        ns.map((n) => `${n.label || n.field}${n.updated_by ? ` by ${n.updated_by}` : ""}`).join(", ") + ".";
    };
    try {
      const res = await api(`/api/expirations/${entry.id}`, { method: "PATCH", body });
      const title = entry.title || entry.upc;
      const message = units > 0
        ? `Marked thrown away: ${title} — ${units} of ${qty} unit(s) thrown away (${Math.max(0, qty - units)} remaining).`
        : `Cleared thrown-away mark: ${title} — ${qty} unit(s) remaining.`;
      await applySaved(res.entry, message + noticesSuffix(res));
    } catch (err) {
      if (err && err.offline) { offlineThrowSave(entry, units); return; }
      if (err && err.status === 409 && err.conflict) {
        resolveConflict(err.conflict, {
          onForce: async (cd) => {
            const retry = await api(`/api/expirations/${entry.id}`, {
              method: "PATCH",
              body: {
                ...body,
                op_id: opId(),
                base_rev: Number((cd.entry && cd.entry.rev) || cd.conflict.current_rev || 0),
                force: true,
              },
            });
            const title = entry.title || entry.upc;
            const msg = units > 0
              ? `Marked thrown away (forced): ${title} — ${units} of ${qty} unit(s) thrown away.`
              : `Cleared thrown-away mark (forced): ${title}.`;
            await applySaved(retry.entry, msg + noticesSuffix(retry));
          },
          onKeep: async (cd) => {
            const kept = (cd.entry && Number(cd.entry.thrown_away || 0)) || "existing";
            closeModal();
            await loadData();
            notice(`Kept existing thrown-away amount (${kept}) for ${entry.title || entry.upc} — changed by ${cd.conflict.updated_by || "another device"}.`, true);
          },
        });
        return;
      }
      el.throwError.textContent = (err && err.message) || "Could not save thrown away.";
    } finally {
      el.throwSaveBtn.disabled = false;
    }
  }

  function editEntry(id) {
    const perms = effectivePermissions();
    if (!perms.canWriteSpoilage) {
      notice("Read-only accounts cannot edit entries.", true);
      return;
    }
    const e = state.entries.find((x) => x.id === id);
    if (!e) return;
    const product = {
      upc: e.upc, title: e.title, brand: e.brand,
      category: e.category, size: e.size, source: e.source_db,
    };
    openEntryModal(product, e);
  }

  function editSelected() {
    const group = selectedGroupForState();
    if (!group) { notice("Select an expiration entry first (or double-click a row).", true); return; }
    if ((group.lots || []).length > 1) {
      notice("This entry has multiple shelf/backstock lots — choose a lot in Details to edit.");
      openEntryDetails(group);
      return;
    }
    editEntry(group.id);
  }

  function offlineEntrySave(date, qty, location) {
    const loc = location === "shelf" ? "shelf" : "backstock";
    const now = new Date().toISOString();
    if (state.editing) {
      const id = state.editing.id;
      const entry = state.entries.find((x) => x.id === id);
      if (id < 0) {
        const q = outbox();
        const pending = q.find((op) => op.method === "POST" && op.path === "/api/expirations" &&
          op.body && op.body.temp_id === id);
        if (pending) {
          pending.body.expiration_date = date;
          pending.body.quantity = qty;
          pending.body.location = loc;
          saveOutbox(q);
        } else {
          queueOp("PATCH", `/api/expirations/${id}`, { expiration_date: date, quantity: qty, location: loc });
        }
      } else {
        queueOp("PATCH", `/api/expirations/${id}`, { expiration_date: date, quantity: qty, location: loc });
      }
      if (entry) {
        entry.expiration_date = date;
        entry.quantity = qty;
        entry.location = loc;
        entry.updated_at = now;
      }
      state.selectedId = id;
      closeModal();
      cacheState();
      render();
      notice(`Saved offline — entry #${id} queued for sync.`);
      return;
    }
    const product = state.product;
    const tempId = -(Math.floor(Math.random() * 900000000) + 1000);
    const entry = {
      id: tempId, upc: product.upc,
      title: product.title || "", brand: product.brand || "",
      category: product.category || "", size: product.size || "",
      source_db: product.source || "",
      location: loc, entry_mode: "delivery",
      expiration_date: date, quantity: qty, note: "",
      short_dated: isShortDatedDate(date) ? 1 : 0,
      recorded_at: now, updated_at: now,
    };
    queueOp("POST", "/api/expirations", {
      upc: product.upc, expiration_date: date, quantity: qty,
      location: loc, temp_id: tempId,
    });
    state.entries.push(entry);
    state.selectedId = tempId;
    closeModal();
    cacheState();
    render();
    notice(`Saved offline — ${product.title || product.upc} queued for sync.`);
  }

  function offlineDeliverySave(date, shelf, backstock) {
    const product = state.product;
    const now = new Date().toISOString();
    const parts = [];
    if (shelf > 0) parts.push({ location: "shelf", quantity: shelf });
    if (backstock > 0) parts.push({ location: "backstock", quantity: backstock });
    const tempIds = [];
    for (const part of parts) {
      const tempId = -(Math.floor(Math.random() * 900000000) + 1000);
      queueOp("POST", "/api/expirations", {
        upc: product.upc, expiration_date: date, quantity: part.quantity,
        location: part.location, temp_id: tempId,
      });
      state.entries.push({
        id: tempId, upc: product.upc,
        title: product.title || "", brand: product.brand || "",
        category: product.category || "", size: product.size || "",
        source_db: product.source || "",
        location: part.location, entry_mode: "delivery",
        expiration_date: date, quantity: part.quantity, note: "",
        short_dated: isShortDatedDate(date) ? 1 : 0,
        recorded_at: now, updated_at: now,
      });
      tempIds.push(tempId);
    }
    state.selectedId = tempIds[0] || null;
    closeModal();
    cacheState();
    render();
    notice(`Saved offline — ${product.title || product.upc} ` +
      `(Shelf ${shelf} · Backstock ${backstock}) queued for sync.`);
  }

  async function onSubmitEntry(ev) {
    ev.preventDefault();
    const perms = effectivePermissions();
    if (!perms.canWriteSpoilage) {
      el.entryError.textContent = "Read-only accounts cannot save entries.";
      return;
    }
    const date = el.entryDate.value;
    if (!date) { el.entryError.textContent = "Enter the expiration date."; return; }
    let qty = 0;
    let location = "backstock";
    let shelf = 0;
    let backstock = 0;
    if (state.editing) {
      const qtyStr = el.entryQty.value.trim();
      if (!/^\d+$/.test(qtyStr)) {
        el.entryError.textContent = "Stock / inventory must be a whole number (0 or more).";
        return;
      }
      qty = Number(qtyStr);
      if (!Number.isSafeInteger(qty) || qty > 10000000) {
        el.entryError.textContent = "Stock / inventory is too large.";
        return;
      }
      location = el.entryLocation && el.entryLocation.value === "shelf" ? "shelf" : "backstock";
    } else {
      try {
        shelf = parseDeliveryQuantity(el.entryShelfQty && el.entryShelfQty.value, "Shelf stock");
        backstock = parseDeliveryQuantity(el.entryBackQty && el.entryBackQty.value, "Backstock");
      } catch (err) {
        el.entryError.textContent = (err && err.message) || "Invalid shelf / backstock units.";
        return;
      }
      if (shelf + backstock <= 0) {
        el.entryError.textContent =
          "Enter shelf stock or backstock units (at least one must be more than 0).";
        return;
      }
    }
    if (!state.editing && isShortDatedDate(date)) {
      const proceed = await promptShortDateWarning();
      if (!proceed) return;
    }
    el.entrySaveBtn.disabled = true;
    const applySaved = async (entry, message) => {
      state.selectedId = entry ? entry.id : null;
      closeModal();
      await loadData();
      notice(message);
    };
    const noticesSuffix = (data) => {
      const ns = Array.isArray(data && data.notices) ? data.notices : [];
      if (!ns.length) return "";
      return " Also changed elsewhere: " +
        ns.map((n) => `${n.label || n.field}${n.updated_by ? ` by ${n.updated_by}` : ""}`).join(", ") + ".";
    };
    try {
      if (state.editing) {
        const id = state.editing.id;
        const desired = { expiration_date: date, quantity: qty, location };
        const originals = {
          expiration_date: state.editing.expiration_date,
          quantity: Number(state.editing.quantity),
          location: state.editing.location || "backstock",
        };
        const changedKeys = ["expiration_date", "quantity", "location"].filter((k) =>
          k === "quantity"
            ? Number(desired.quantity) !== Number(originals.quantity)
            : String(desired[k]) !== String(originals[k]));
        if (!changedKeys.length) {
          closeModal();
          notice("No changes to save.");
          return;
        }
        const baseFields = {};
        const body = {
          op_id: opId(), base_rev: Number(state.editing.rev || 0),
          base_fields: baseFields,
        };
        for (const k of changedKeys) {
          body[k] = desired[k];
          baseFields[k] = originals[k];
        }
        try {
          const res = await api(`/api/expirations/${id}`, { method: "PATCH", body });
          await applySaved(res.entry, `Updated entry #${id} — expires ${date} · stock ${qty} · ${location}` + noticesSuffix(res));
        } catch (err) {
          if (err && err.offline) { offlineEntrySave(date, qty, location); return; }
          if (err && err.status === 409 && err.conflict) {
            const conflict = err.conflict;
            resolveConflict(conflict, {
              onForce: async (cd) => {
                const retry = await api(`/api/expirations/${id}`, { method: "PATCH", body: {
                  ...body, op_id: opId(),
                  base_rev: Number((cd.entry && cd.entry.rev) || cd.conflict.current_rev || 0), force: true,
                }});
                await applySaved(retry.entry, `Updated entry #${id} (forced) — expires ${date} · stock ${qty} · ${location}` + noticesSuffix(retry));
              },
              onKeep: async (cd) => {
                const conflicts = Array.isArray(cd.conflicts) ? cd.conflicts : [];
                const conflicted = new Set(conflicts.map((c) => c.field));
                const safeKeys = changedKeys.filter((k) => !conflicted.has(k));
                const keptLabels = conflicts.length
                  ? conflicts.map((c) => c.label || c.field).join(", ") : "this entry";
                if (!safeKeys.length) {
                  state.selectedId = cd.entry ? cd.entry.id : id;
                  closeModal();
                  await loadData();
                  notice(`Kept existing ${keptLabels} for entry #${id} (changed by ${cd.conflict.updated_by || "another device"}).`, true);
                  return;
                }
                const safeBody = {
                  op_id: opId(),
                  base_rev: Number((cd.entry && cd.entry.rev) || cd.conflict.current_rev || 0),
                  base_fields: {},
                };
                for (const k of safeKeys) {
                  safeBody[k] = body[k];
                  safeBody.base_fields[k] = baseFields[k];
                }
                const retry = await api(`/api/expirations/${id}`, { method: "PATCH", body: safeBody });
                state.selectedId = retry.entry ? retry.entry.id : id;
                closeModal();
                await loadData();
                notice(`Saved other changes for entry #${id}; kept existing ${keptLabels}.` + noticesSuffix(retry));
              },
            });
            return;
          }
          el.entryError.textContent = err.message || "Could not save the entry.";
          return;
        }
      } else {
        const product = state.product;
        const res = await api("/api/expirations", {
          method: "POST",
          body: {
            upc: product.upc, expiration_date: date,
            shelf, backstock, op_id: opId(),
          },
        });
        const entries = Array.isArray(res.entries)
          ? res.entries : (res.entry ? [res.entry] : []);
        const primary = entries[0] || res.entry || null;
        const title = product.title || product.upc;
        const splitBits = [];
        if (shelf > 0) splitBits.push(`Shelf ${shelf}`);
        if (backstock > 0) splitBits.push(`Backstock ${backstock}`);
        await applySaved(primary, `Logged: ${title} — expires ${date} · ` +
          `${splitBits.join(" · ")} [${product.source || ""}]`);
      }
    } catch (err) {
      if (err && err.offline) {
        if (state.editing) offlineEntrySave(date, qty, location);
        else offlineDeliverySave(date, shelf, backstock);
        return;
      }
      el.entryError.textContent = err.message || "Could not save the entry.";
    } finally {
      el.entrySaveBtn.disabled = false;
    }
  }

  async function deleteEntryById(entryId) {
    const perms = effectivePermissions();
    if (!perms.canDeleteSpoilage) {
      notice("Admin permission is required to delete expiration entries.", true);
      return;
    }
    const e = state.entries.find((x) => x.id === entryId);
    if (!e) { render(); return; }
    const title = e.title || "(unknown product)";
    if (!window.confirm(`Delete this entry?\n\n${title}\nExpires ${e.expiration_date} · stock ${e.quantity}\nUPC ${e.upc}`)) {
      return;
    }
    try {
      await api(`/api/expirations/${e.id}`, { method: "DELETE", body: {
        op_id: opId(), base_rev: Number(e.rev || 0),
      }});
      state.selectedId = null;
      await loadData();
      notice(`Deleted entry #${e.id}: ${title} — expires ${e.expiration_date} · stock ${e.quantity}`);
    } catch (err) {
      if (err && err.offline) {
        if (e.id < 0) {
          let q = outbox();
          const before = q.length;
          q = q.filter((op) => !(op.method === "POST" && op.path === "/api/expirations" && op.body && op.body.temp_id === e.id));
          if (q.length === before) queueOp("DELETE", `/api/expirations/${e.id}`, {});
          saveOutbox(q);
        } else {
          queueOp("DELETE", `/api/expirations/${e.id}`, {});
        }
        state.entries = state.entries.filter((x) => x.id !== e.id);
        state.selectedId = null;
        cacheState();
        render();
        notice(`Deleted entry #${e.id} offline — will sync.`);
        return;
      }
      if (err && err.status === 409 && err.conflict) {
        resolveConflict(err.conflict, {
          onForce: async (cd) => {
            await api(`/api/expirations/${e.id}`, { method: "DELETE", body: {
              op_id: opId(), base_rev: Number(cd.conflict.current_rev || 0), force: true,
            }});
            state.selectedId = null;
            await loadData();
            notice(`Deleted entry #${e.id} (forced): ${title}.`);
          },
          onKeep: async (cd) => {
            await loadData();
            notice(`Delete cancelled — kept existing entry #${e.id} changed by ${cd.conflict.updated_by || "another device"}.`, true);
          },
        });
        return;
      }
      notice(`Delete failed: ${err.message}`, true);
    }
  }

  async function deleteGroups(groups) {
    const perms = effectivePermissions();
    if (!perms.canDeleteSpoilage) {
      notice("Admin permission is required to delete expiration entries.", true);
      return;
    }
    const lots = [];
    for (const g of groups) for (const lot of g.lots || []) lots.push(lot);
    const preview = groups.slice(0, 6).map((g) =>
      `${g.title || g.upc} — expires ${g.expiration_date} · stock ${Number(g.remaining_quantity || 0)}`
    ).join("\n") + (groups.length > 6 ? "\n…" : "");
    if (!window.confirm(
      `Delete ${groups.length} selected entries (${lots.length} lot(s))?\n\n${preview}`)) {
      return;
    }
    let deleted = 0;
    let offline = false;
    for (const lot of lots) {
      try {
        await api(`/api/expirations/${lot.id}`, {
          method: "DELETE",
          body: { op_id: opId(), base_rev: Number(lot.rev || 0) },
        });
        deleted += 1;
      } catch (err) {
        if (err && err.offline) {
          queueOp("DELETE", `/api/expirations/${lot.id}`, {});
          deleted += 1;
          offline = true;
        } else {
          notice(`Bulk delete stopped at entry #${lot.id}: ${err.message || "changed elsewhere"}.`, true);
          break;
        }
      }
    }
    if (offline) {
      const ids = new Set(lots.map((lot) => Number(lot.id)));
      state.entries = state.entries.filter((x) => !ids.has(Number(x.id)));
      clearSelectionState();
      cacheState();
      render();
      notice(`Deleted ${deleted} lot(s) offline — will sync.`);
      return;
    }
    clearSelectionState();
    await loadData().catch(() => {});
    notice(`Deleted ${groups.length} selected entr${groups.length === 1 ? "y" : "ies"} (${deleted} lot(s)).`);
  }

  async function deleteSelected() {
    const perms = effectivePermissions();
    if (!perms.canDeleteSpoilage) {
      notice("Admin permission is required to delete expiration entries.", true);
      return;
    }
    const groups = selectedGroupsForState();
    if (!groups.length) { notice("Select an expiration entry to delete.", true); return; }
    if (groups.length > 1) {
      await deleteGroups(groups);
      return;
    }
    const group = groups[0] || selectedGroupForState();
    if (!group) { notice("Select an expiration entry to delete.", true); return; }
    const lots = group.lots || [];
    if (lots.length <= 1) {
      await deleteEntryById(group.id);
      return;
    }
    const title = group.title || "(unknown product)";
    const shelf = Number(group.shelf_remaining || 0);
    const back = Number(group.backstock_remaining || 0);
    if (!window.confirm(
      `Delete this entry?\n\n${title}\nExpires ${group.expiration_date} · stock ${shelf + back} ` +
      `(Shelf ${shelf} · Backstock ${back})\n${lots.length} lot(s)\nUPC ${group.upc}`)) {
      return;
    }
    const ids = new Set(lots.map((lot) => lot.id));
    try {
      for (const lot of lots) {
        await api(`/api/expirations/${lot.id}`, {
          method: "DELETE",
          body: { op_id: opId(), base_rev: Number(lot.rev || 0) },
        });
      }
      state.selectedId = null;
      await loadData();
      notice(`Deleted entry: ${title} — expires ${group.expiration_date} · ` +
        `${lots.length} lot(s) removed (Shelf ${shelf} · Backstock ${back}).`);
    } catch (err) {
      if (err && err.offline) {
        for (const lot of lots) queueOp("DELETE", `/api/expirations/${lot.id}`, {});
        state.entries = state.entries.filter((x) => !ids.has(x.id));
        state.selectedId = null;
        cacheState();
        render();
        notice(`Deleted ${lots.length} lot(s) offline — will sync.`);
        return;
      }
      await loadData().catch(() => {});
      if (err && err.status === 409 && err.conflict) {
        notice(`Delete stopped: ${err.message}`, true);
        return;
      }
      notice(`Delete failed: ${err.message}`, true);
    }
  }

  // -----------------------------------------------------------------------
  // Back-stocker (web-only third mode): move backstock units to the shelf
  // without changing the total stock or Barcode Inventory numbers.
  // -----------------------------------------------------------------------
  function backstockStockTotals(upc) {
    const out = { shelf: 0, backstock: 0, total: 0 };
    for (const e of state.entries) {
      if (e.upc !== upc) continue;
      if (String(e.entry_mode || "").toLowerCase() === "spoilage") continue;
      const qty = Math.max(0, Number(e.quantity || 0) - Number(e.thrown_away || 0));
      const loc = String(e.location || "backstock").toLowerCase() === "shelf" ? "shelf" : "backstock";
      out[loc] += qty;
      out.total += qty;
    }
    return out;
  }

  function renderBackstockCurrent() {
    const bs = state.backstock;
    if (!bs) return;
    const cur = bs.current;
    if (el.bsShelfNow) el.bsShelfNow.textContent = String(cur.shelf);
    if (el.bsBackNow) el.bsBackNow.textContent = String(cur.backstock);
    if (el.bsTotalNow) el.bsTotalNow.textContent = String(cur.total);
  }

  function parseBackstockCount(value) {
    const raw = String(value == null ? "" : value).trim();
    if (!/^\d+$/.test(raw)) return null;
    const n = Number(raw);
    if (!Number.isSafeInteger(n) || n > 10000000) return null;
    return n;
  }

  function backstockResetAction() {
    const bs = state.backstock;
    if (bs) bs.pending = null;
    if (el.bsSaveBtn) {
      el.bsSaveBtn.disabled = true;
      el.bsSaveBtn.textContent = "Stock on shelf";
    }
  }

  function updateBackstockPreview() {
    const bs = state.backstock;
    if (!bs) return;
    if (el.bsError) el.bsError.textContent = "";
    backstockResetAction();
    const cur = bs.current;
    const fail = (msg) => {
      if (el.bsError) el.bsError.textContent = msg;
    };
    if (cur.total <= 0) {
      if (el.bsPreview) el.bsPreview.textContent = "No stock on record in Spoilage Tracker for this product — nothing in backstock to move.";
      return;
    }
    if (cur.backstock <= 0) {
      if (el.bsPreview) el.bsPreview.textContent = "No backstock remaining — nothing to move to the shelf.";
      return;
    }
    const raw = String(el.bsMoveInput ? el.bsMoveInput.value : "").trim();
    if (raw === "") {
      if (el.bsPreview) el.bsPreview.textContent = `How many units did you stock on the shelf? (1–${cur.backstock} available in backstock)`;
      return;
    }
    const moved = parseBackstockCount(raw);
    if (moved === null) return fail(`Enter a whole number of units stocked on the shelf (1–${cur.backstock}).`);
    if (moved <= 0) return fail("Enter at least 1 unit stocked on the shelf.");
    if (moved > cur.backstock) return fail(`Only ${cur.backstock} unit(s) in backstock — you cannot stock more than that.`);
    const nextShelf = cur.shelf + moved;
    const nextBack = cur.backstock - moved;
    bs.pending = { shelf: nextShelf, backstock: nextBack, moved };
    if (el.bsPreview) {
      el.bsPreview.textContent = `Stocking ${moved} on the shelf: Shelf ${cur.shelf} → ${nextShelf} · Backstock ${cur.backstock} → ${nextBack} (total ${cur.total} unchanged — Barcode Inventory not changed)`;
    }
    if (el.bsSaveBtn) {
      el.bsSaveBtn.disabled = false;
      el.bsSaveBtn.textContent = `Stock ${moved} on shelf`;
    }
  }

  function openBackstockPanel(product) {
    const perms = effectivePermissions();
    if (!perms.canWriteSpoilage) {
      notice("Read-only accounts cannot move backstock.", true);
      return;
    }
    const totals = backstockStockTotals(product.upc);
    state.backstock = { upc: product.upc, product, current: totals, pending: null };
    const bits = [product.title || "(no title)"];
    for (const k of ["brand", "category", "size", "source"]) {
      if (product[k]) bits.push(String(product[k]));
    }
    if (el.bsProduct) el.bsProduct.textContent = bits.join(" · ");
    if (el.bsUpc) el.bsUpc.textContent = `UPC/EAN  ${product.upc || ""}`;
    renderBackstockCurrent();
    if (el.bsMoveInput) el.bsMoveInput.value = "";
    if (el.bsError) el.bsError.textContent = "";
    if (el.bsPreview) {
      el.bsPreview.textContent = totals.backstock > 0
        ? `How many units did you stock on the shelf? (1–${totals.backstock} available in backstock; total stays ${totals.total})`
        : "No backstock remaining — nothing to move to the shelf.";
    }
    backstockResetAction();
    applyBackstockView();
    setTimeout(() => {
      if (el.bsMoveInput) {
        el.bsMoveInput.focus();
        try { el.bsMoveInput.select(); } catch (_) {}
      }
    }, 40);
  }

  function clearBackstockPanel(returnFocus = true) {
    state.backstock = null;
    if (el.bsProduct) el.bsProduct.textContent = "";
    if (el.bsUpc) el.bsUpc.textContent = "";
    if (el.bsMoveInput) el.bsMoveInput.value = "";
    if (el.bsPreview) el.bsPreview.textContent = "";
    if (el.bsError) el.bsError.textContent = "";
    backstockResetAction();
    applyBackstockView();
    if (returnFocus && state.scanMode === "backstock") {
      setTimeout(() => {
        if (state.authed && el.scanInput && !el.scanInput.disabled) focusScanInput(20);
      }, 20);
    }
  }

  async function submitBackstockMove() {
    const bs = state.backstock;
    if (!bs) return;
    if (state.offlineMode || navigator.onLine === false) {
      if (el.bsError) el.bsError.textContent = "Back-stocker needs a connection — nothing changed. Reconnect and try again.";
      return;
    }
    if (!bs.pending) return;
    const move = bs.pending;
    if (el.bsSaveBtn) el.bsSaveBtn.disabled = true;
    if (el.bsError) el.bsError.textContent = "";
    try {
      const res = await api("/api/expirations/backstock-move", {
        method: "POST",
        body: {
          upc: bs.upc, move: move.moved,
          base_shelf: bs.current.shelf, base_backstock: bs.current.backstock,
          op_id: opId(),
        },
      });
      if (Array.isArray(res.entries)) {
        state.entries = state.entries.filter((e) => e.upc !== bs.upc).concat(res.entries);
      }
      bs.current = {
        shelf: Number(res.shelf), backstock: Number(res.backstock), total: Number(res.total),
      };
      bs.pending = null;
      renderBackstockCurrent();
      if (el.bsMoveInput) el.bsMoveInput.value = "";
      cacheState();
      render();
      if (el.bsPreview) {
        el.bsPreview.textContent = `Stocked ${Number(res.moved)} on the shelf — Shelf ${bs.current.shelf} · Backstock ${bs.current.backstock} (total ${bs.current.total} unchanged).`;
      }
      notice(`Back-stocker: ${bs.product.title || bs.upc} — stocked ${Number(res.moved)} on the shelf · Shelf ${bs.current.shelf} · Backstock ${bs.current.backstock} (total unchanged).`);
      scheduleActivityRefresh();
      setTimeout(() => {
        if (state.authed && state.scanMode === "backstock" && el.scanInput && !el.scanInput.disabled) focusScanInput(20);
      }, 30);
    } catch (err) {
      if (err && err.offline) {
        if (el.bsError) el.bsError.textContent = "Back-stocker needs a connection — nothing changed. Reconnect and try again.";
      } else {
        if (el.bsError) el.bsError.textContent = (err && err.message) || "Could not move stock.";
        if (err && err.status === 409) {
          await loadData({ quiet: true }).catch(() => {});
        }
      }
    } finally {
      if (el.bsSaveBtn) {
        el.bsSaveBtn.disabled = !(state.backstock && state.backstock.pending);
        el.bsSaveBtn.textContent = state.backstock && state.backstock.pending
          ? `Stock ${state.backstock.pending.moved} on shelf` : "Stock on shelf";
      }
    }
  }

  // -----------------------------------------------------------------------
  // Scanner / manual code entry
  // -----------------------------------------------------------------------
  const UNKNOWN_PRODUCT_MESSAGE = "This product isn't in the database, please add this item with the Barcode Inventory App. Make sure you're in the right aisle/database when adding new items.";

  function showUnknownProductDialog(upc) {
    const code = String(upc || "").trim();
    state.unknownUpc = code;
    const perms = effectivePermissions();
    const canCreate = perms.canCreateProducts !== false;
    if (el.unknownProductMessage) el.unknownProductMessage.textContent = UNKNOWN_PRODUCT_MESSAGE;
    if (el.unknownProductUpc) el.unknownProductUpc.textContent = code ? `UPC/EAN  ${code}` : "";
    if (el.unknownOpenInventoryBtn) {
      el.unknownOpenInventoryBtn.disabled = !canCreate;
      el.unknownOpenInventoryBtn.title = canCreate
        ? "Open Barcode Inventory to add this product"
        : "Your account does not have permission to create products";
    }
    if (el.unknownProductNote) {
      if (canCreate) {
        el.unknownProductNote.textContent = "";
        el.unknownProductNote.classList.add("hidden");
      } else {
        el.unknownProductNote.textContent = "Your account does not have permission to create new products — ask an admin.";
        el.unknownProductNote.classList.remove("hidden");
      }
    }
    state.modal = "unknownProduct";
    showModal(el.unknownProductModal);
    setTimeout(() => {
      const target = canCreate ? el.unknownOpenInventoryBtn : el.unknownCancelBtn;
      if (target && !target.disabled) target.focus();
    }, 20);
  }

  function openInventoryForScannedProduct() {
    const upc = String(state.unknownUpc || "").trim();
    closeModal();
    if (!upc) return;
    window.location.href = `/inventory/?add=${encodeURIComponent(upc)}`;
  }

  async function handleCode(raw) {
    const perms = effectivePermissions();
    if (!perms.canWriteSpoilage) {
      notice("Read-only accounts cannot add spoilage entries.", true);
      return;
    }
    const upc = String(raw || "").trim();
    if (!upc) return;
    if (!/^\d+$/.test(upc)) {
      notice("Ignored non-numeric input: " + JSON.stringify(upc), true);
      return;
    }
    const now = performance.now();
    if (state.lastScan.code === upc && now - state.lastScan.t < 500) return;
    state.lastScan = { code: upc, t: now };
    if (state.lookingUp) return;
    state.lookingUp = true;
    try {
      const data = await api(`/api/products/${encodeURIComponent(upc)}`);
      if (state.scanMode === "backstock") {
        if (state.offlineMode || navigator.onLine === false) {
          notice("Back-stocker needs a connection — reconnect, then scan again.", true);
          return;
        }
        openBackstockPanel(data.product);
        notice(`${upc}  ${data.product.title || "(no title)"}  [${data.product.source || ""}] — back-stocker: move backstock → shelf`);
      } else if (state.scanMode === "inventory") {
        openInventoryCheck(data.product);
        notice(`${upc}  ${data.product.title || "(no title)"}  [${data.product.source || ""}] — inventory check: choose shelf or backstock`);
      } else {
        openEntryModal(data.product, null);
        notice(`${upc}  ${data.product.title || "(no title)"}  [${data.product.source || ""}] — enter date + stock`);
      }
    } catch (err) {
      if (err.status === 404) {
        showUnknownProductDialog(upc);
        try { if (navigator.vibrate) navigator.vibrate(80); } catch (_) {}
      } else if (err.offline) {
        if (state.scanMode === "backstock") {
          notice("Back-stocker needs a connection — reconnect, then scan again.", true);
          return;
        }
        if (state.scanMode === "inventory") {
          notice("Inventory check needs a connection — reconnect, then scan again (offline backup supports delivery only).", true);
          return;
        }
        const cat = readLocal(CATALOG_KEY, { products: [] });
        const product = (cat.products || []).find((p) => p.upc === upc);
        if (product) {
          openEntryModal(product, null);
          notice(`Offline — ${product.title || upc} [${product.source || ""}] — enter date + stock (local backup)`);
        } else {
          notice(`${upc}: not in local backup catalogue — connect once to refresh it`, true);
        }
      } else {
        notice(`Lookup failed: ${err.message}`, true);
      }
    } finally {
      state.lookingUp = false;
    }
  }

  function onScanSubmit() {
    const raw = el.scanInput.value.trim();
    el.scanInput.value = "";
    if (raw) handleCode(raw);
  }

  function isRapid(times) {
    if (times.length < 2) return false;
    for (let i = 1; i < times.length; i++) {
      if (times[i] - times[i - 1] > 80) return false;
    }
    return true;
  }

  // -----------------------------------------------------------------------
  // Expiring report
  // -----------------------------------------------------------------------
  function buildReportText(entries, today, daysAhead, redFlags, shortFlags) {
    const flags = Array.isArray(redFlags) ? redFlags : redFlagItems(entries, today, redFlagThreshold());
    const shortItems = Array.isArray(shortFlags) ? shortFlags : shortDateItems(entries, today);
    const lines = [`Spoilage report — ${today}`, ""];
    if (flags.length) {
      lines.push("🚩 RED FLAG — plan a sale: large quantities expiring in 3–4 days");
      for (const f of flags) lines.push(`  🚩 ${redFlagDescription(f)}`);
      lines.push("");
    }
    if (shortItems.length) {
      lines.push("🚩 SHORT-DATED DELIVERY — contact vendor for credit");
      for (const f of shortItems) lines.push(`  🚩 ${shortDateDescription(f)}`);
      lines.push("");
    }
    for (let offset = 0; offset <= daysAhead; offset++) {
      const day = addDays(today, offset);
      let heading;
      if (offset === 0) heading = `Today — ${day}`;
      else if (offset === 1) heading = `Tomorrow — ${day}`;
      else heading = `In ${offset} days — ${day}`;
      const items = entries
        .filter((e) => e.expiration_date === day)
        .sort((a, b) => (a.title || "").localeCompare(b.title || "") ||
          a.upc.localeCompare(b.upc) || a.id - b.id);
      lines.push(`${heading}  (${items.length} ${items.length === 1 ? "item" : "items"})`);
      if (!items.length) lines.push("  (none)");
      for (const e of items) {
        const thrown = Number(e.thrown_away || 0);
        const qty = Math.max(0, Number(e.quantity || 0) - thrown);
        let line = `  • ${e.title || "(unknown product)"} — ${qty} units — UPC ${e.upc}`;
        if (thrown > 0) line += ` (${thrown} thrown away)`;
        const extra = [e.brand, e.source_db].filter(Boolean);
        if (extra.length) line += " · " + extra.join(" · ");
        lines.push(line);
      }
      lines.push("");
    }
    return lines.join("\n").trimEnd() + "\n";
  }

  function renderReportFlags(flags, shortFlags) {
    if (!el.reportFlags) return;
    el.reportFlags.textContent = "";
    const shortItems = Array.isArray(shortFlags) ? shortFlags : [];
    if ((!flags || !flags.length) && !shortItems.length) {
      el.reportFlags.classList.add("hidden");
      return;
    }
    if (flags && flags.length) {
      const head = document.createElement("strong");
      head.textContent = "🚩 RED FLAG — plan a sale (large quantities expiring in 3–4 days)";
      el.reportFlags.appendChild(head);
      const list = document.createElement("ul");
      for (const f of flags) {
        const li = document.createElement("li");
        li.textContent = redFlagDescription(f);
        list.appendChild(li);
      }
      el.reportFlags.appendChild(list);
    }
    if (shortItems.length) {
      const head2 = document.createElement("strong");
      head2.style.marginTop = "8px";
      head2.textContent = "🚩 SHORT-DATED DELIVERY — contact vendor for credit";
      el.reportFlags.appendChild(head2);
      const list2 = document.createElement("ul");
      for (const f of shortItems) {
        const li = document.createElement("li");
        li.textContent = shortDateDescription(f);
        list2.appendChild(li);
      }
      el.reportFlags.appendChild(list2);
    }
    el.reportFlags.classList.remove("hidden");
  }

  async function openReport() {
    try {
      const days = state.meta.report_days ?? 6;
      const data = await api(`/api/report?days=${encodeURIComponent(days)}`);
      const entries = data.entries || [];
      const flags = Array.isArray(data.red_flags)
        ? data.red_flags
        : redFlagItems(entries, data.today, data.red_flag_units ?? redFlagThreshold());
      const shortFlags = Array.isArray(data.short_date_flags)
        ? data.short_date_flags
        : shortDateItems(entries, data.today);
      state.reportText = buildReportText(entries, data.today, data.days ?? days, flags, shortFlags);
      el.reportSubtitle.textContent =
        `${data.count ?? entries.length} item(s) expiring in the coming week ` +
        `(${(data.days ?? days) + 1} days) — ${data.today}`;
      el.reportText.textContent = state.reportText;
      renderReportFlags(flags, shortFlags);
      state.modal = "report";
      showModal(el.reportModal);
      el.reportCopyBtn.focus();
    } catch (err) {
      if (err && err.offline) {
        const days = state.meta.report_days ?? 6;
        const entries = state.entries.filter((e) => {
          const d = daysUntil(e.expiration_date, state.today);
          const remaining = Number(e.quantity || 0) - Number(e.thrown_away || 0);
          return d >= 0 && d <= days && remaining > 0;
        });
        const flags = redFlagItems(entries, state.today, redFlagThreshold());
        const shortFlags = shortDateItems(entries, state.today);
        state.reportText = buildReportText(entries, state.today, days, flags, shortFlags);
        el.reportSubtitle.textContent =
          `${entries.length} item(s) expiring in the coming week (${days + 1} days) — ${state.today} (local backup)`;
        el.reportText.textContent = state.reportText;
        renderReportFlags(flags, shortFlags);
        state.modal = "report";
        showModal(el.reportModal);
        el.reportCopyBtn.focus();
        return;
      }
      notice(`Report failed: ${err.message}`, true);
    }
  }

  // ---------------------------------------------------------------------
  // Admin report recipients + send email
  // ---------------------------------------------------------------------
  function parseRecipientText(text) {
    const out = [];
    const seen = new Set();
    for (const item of String(text || "").split(/[,;\n]+/)) {
      const raw = item.trim();
      if (!raw) continue;
      const m = /<([^<>]+)>/.exec(raw);
      const email = (m ? m[1] : raw).trim().toLowerCase();
      if (!email || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) continue;
      if (seen.has(email)) continue;
      seen.add(email);
      out.push(email);
    }
    return out;
  }

  const REPORT_FREQUENCY_LABELS = {
    twice_daily: "2x a day",
    daily: "1x a day",
    every_3_days: "1x 3 days",
    weekly: "1x week",
  };

  function reportScheduleText(schedule) {
    const sch = schedule || {};
    const time = String(sch.send_time || "07:00").slice(0, 5);
    const freq = REPORT_FREQUENCY_LABELS[sch.frequency] || sch.frequency || "1x a day";
    const tz = sch.timezone || "store time";
    let text = `${freq} at ${time} (${tz})`;
    if (sch.last_sent_at || sch.last_sent_date) {
      const lastDate = sch.last_sent_date || String(sch.last_sent_at || "").slice(0, 10);
      text += ` · last sent ${lastDate}`;
    } else {
      text += " · not sent yet";
    }
    return text;
  }

  async function openRecipientsModal() {
    const p = effectivePermissions();
    if (!p.canManageRecipients) {
      notice("Admin permission is required to manage report recipients.", true);
      return;
    }
    state.modal = "recipients";
    el.recipientsError.textContent = "";
    el.recipientsSource.textContent = "Loading current list…";
    el.recipientsList.value = "";
    el.reportScheduleInfo.textContent = "";
    el.recipientsSaveBtn.disabled = true;
    showModal(el.recipientsModal);
    try {
      const data = await api("/api/report/recipients");
      state.recipients = data.recipients || [];
      const effective = state.recipients.length ? state.recipients : (data.effective || data.fallback || []);
      el.recipientsList.value = effective.join("\n");
      const fallback = (data.fallback || []).join(", ");
      el.recipientsSource.textContent = data.source === "list" || state.recipients.length
        ? "Using the saved admin list below. Saving replaces the list; leave empty to fall back to the configured default."
        : `No saved admin list yet — showing configured fallback${fallback ? ` (${fallback})` : ""}. Saving these addresses creates the admin list.`;
      const sch = data.schedule || {};
      el.reportTimeInput.value = String(sch.send_time || "07:00").slice(0, 5);
      el.reportFrequencySelect.value = REPORT_FREQUENCY_LABELS[sch.frequency] ? sch.frequency : "daily";
      el.reportScheduleInfo.textContent = "Schedule: " + reportScheduleText(sch);
    } catch (err) {
      el.recipientsSource.textContent = "";
      el.recipientsList.value = (state.recipients || []).join("\n");
      el.recipientsError.textContent = (err && err.message) || "Could not load recipients.";
    } finally {
      el.recipientsSaveBtn.disabled = false;
    }
  }

  async function saveRecipients() {
    if (state.modal !== "recipients") return;
    const raw = el.recipientsList.value || "";
    const tokens = raw.split(/[,;\n]+/).map((s) => s.trim()).filter(Boolean);
    const rawTime = String(el.reportTimeInput.value || "").trim();
    const m = /^(\d{1,2}):(\d{2})$/.exec(rawTime);
    if (!m) {
      el.recipientsError.textContent = "Choose a send time (HH:MM).";
      return;
    }
    const sendTime = `${String(Number(m[1])).padStart(2, "0")}:${String(Number(m[2])).padStart(2, "0")}`;
    const frequency = el.reportFrequencySelect.value || "daily";
    el.recipientsSaveBtn.disabled = true;
    el.recipientsError.textContent = "";
    try {
      const res = await api("/api/report/recipients", {
        method: "PUT",
        body: { emails: tokens, send_time: sendTime, frequency },
      });
      state.recipients = res.recipients || [];
      const sch = res.schedule || {};
      closeModal();
      notice(`Report recipients saved: ${state.recipients.length} address(es)` +
        (state.recipients.length ? ` — ${state.recipients.join(", ")}` : " (using configured fallback)") +
        ` · ${reportScheduleText(sch)}`);
      scheduleActivityRefresh();
    } catch (err) {
      el.recipientsError.textContent = (err && err.message) || "Could not save recipients.";
    } finally {
      el.recipientsSaveBtn.disabled = false;
    }
  }

  async function sendReportEmail() {
    const p = effectivePermissions();
    if (!p.canSendReportEmail) {
      notice("Admin permission is required to send the report email.", true);
      return;
    }
    el.sendEmailBtn.disabled = true;
    try {
      const res = await api("/api/report/send-email", {
        method: "POST",
        body: { days: state.meta.report_days ?? 6 },
      });
      notice(`Report email sent to ${res.sent_to || 0} recipient(s) — ${res.subject}`);
      scheduleActivityRefresh();
    } catch (err) {
      if (err && err.offline) notice("Send email needs a connection.", true);
      else notice(`Send email failed: ${(err && err.message) || "unknown error"}`, true);
    } finally {
      applyPermissions();
    }
  }

  async function copyReport() {
    try {
      await navigator.clipboard.writeText(state.reportText);
      el.reportCopyBtn.textContent = "Copied!";
      setTimeout(() => { el.reportCopyBtn.textContent = "Copy text"; }, 1600);
    } catch (_) {
      notice("Copy failed — select the text manually.", true);
    }
  }

  // -----------------------------------------------------------------------
  // Export
  // -----------------------------------------------------------------------
  function csvCell(value) {
    let s = String(value ?? "");
    // Neutralize spreadsheet formulas (CSV injection) before quoting.
    if (/^[=+\-@\t\r]/.test(s) || /^\s*[=+\-@]/.test(s)) s = "'" + s;
    if (/[",\n\r]/.test(s)) s = '"' + s.replace(/"/g, '""') + '"';
    return s;
  }

  function exportRows(fmt, rows, selected = false) {
    rows = rows.slice().sort((a, b) =>
      (a.expiration_date || "").localeCompare(b.expiration_date || "") || a.id - b.id);
    if (!rows.length) {
      notice(selected ? "Nothing to export — no entries selected." : "Nothing to export — no expiration entries match.", true);
      return;
    }
    const out = rows.map((e) => ({
      upc: e.upc,
      title: e.title || "",
      brand: e.brand || "",
      category: e.category || "",
      size: e.size || "",
      location: e.location || "backstock",
      entry_mode: e.entry_mode || "delivery",
      thrown_away: Number(e.thrown_away || 0),
      remaining_quantity: Math.max(0, Number(e.quantity || 0) - Number(e.thrown_away || 0)),
      expiration_date: e.expiration_date,
      days_until: e._days,
      status: e._status,
      quantity: Number(e.quantity || 0),
      source_db: e.source_db || "",
      note: e.note || "",
      recorded_at: e.recorded_at || "",
      updated_at: e.updated_at || "",
      id: e.id,
    }));
    const stamp = (state.today || new Date().toISOString().slice(0, 10)).replace(/-/g, "");
    let content, filename, mime;
    if (fmt === "json") {
      content = JSON.stringify(out, null, 2);
      filename = selected ? `spoilage-selected-${stamp}.json` : `spoilage-${stamp}.json`;
      mime = "application/json";
    } else {
      const cols = EXPORT_FIELDS;
      const lines = [cols.join(",")];
      for (const r of out) lines.push(cols.map((c) => csvCell(r[c])).join(","));
      content = lines.join("\n") + "\n";
      filename = selected ? `spoilage-selected-${stamp}.csv` : `spoilage-${stamp}.csv`;
      mime = "text/csv";
    }
    const blob = new Blob([content], { type: `${mime};charset=utf-8` });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    notice(`Exported ${out.length} ${selected ? "selected " : ""}entries to ${filename}`);
  }

  function exportData(fmt) {
    exportRows(fmt, filteredRows());
  }

  function exportSelectedData(fmt) {
    const rows = [];
    for (const g of selectedGroupsForState()) {
      for (const lot of g.lots || []) rows.push(computeEntry(lot));
    }
    exportRows(fmt, rows, true);
  }

  // -----------------------------------------------------------------------
  // Event wiring / init
  // -----------------------------------------------------------------------
  function bindEvents() {
    el.loginForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      el.loginError.textContent = "";
      try {
        const res = await api("/api/login", { method: "POST", body: {
          username: el.loginUsername.value.trim(),
          password: el.loginPassword.value,
        }});
        el.loginPassword.value = "";
        if (res.must_change_password) {
          applyIdentity(res);
          showChangePasswordView(res);
          return;
        }
        applyIdentity(res);
        await enterApp();
      } catch (err) {
        el.loginError.textContent = err.message || "Login failed.";
      }
    });

    el.changePwForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      el.changePwError.textContent = "";
      const np = el.newPassword.value;
      const confirm = el.newPasswordConfirm.value;
      if (np.length < 6) { el.changePwError.textContent = "Password must be at least 6 characters."; return; }
      if (np !== confirm) { el.changePwError.textContent = "Passwords do not match."; return; }
      try {
        const res = await api("/api/change-password", { method: "POST", body: {
          new_password: np, confirm_password: confirm,
        }});
        applyIdentity(res);
        el.newPassword.value = "";
        el.newPasswordConfirm.value = "";
        await enterApp();
      } catch (err) {
        el.changePwError.textContent = err.message || "Could not set password.";
      }
    });

    el.logoutBtn.addEventListener("click", async () => {
      try { await api("/api/logout", { method: "POST" }); } catch (_) {}
      localStorage.removeItem(CACHE_KEY);
      localStorage.removeItem(CATALOG_KEY);
      localStorage.removeItem(OUTBOX_KEY);
      localStorage.removeItem("spoilage_identity_v1");
      state.user = null;
      state.permissions = null;
      state.role = "readonly";
      showLoginView();
    });

    el.changePwBtn.addEventListener("click", openPasswordModal);
    el.pmCancel.addEventListener("click", closeModal);
    if (el.unknownCancelBtn) el.unknownCancelBtn.addEventListener("click", () => { closeModal(); focusScanInput(20); });
    if (el.unknownOpenInventoryBtn) el.unknownOpenInventoryBtn.addEventListener("click", openInventoryForScannedProduct);
    el.pmSave.addEventListener("click", savePasswordModal);
    el.conflictKeepBtn.addEventListener("click", () => chooseConflict("keep"));
    el.conflictForceBtn.addEventListener("click", () => chooseConflict("force"));

    el.sourceFilter.addEventListener("change", () => {
      state.source = el.sourceFilter.value;
      render();
    });
    el.searchInput.addEventListener("input", () => {
      state.query = el.searchInput.value;
      render();
    });
    el.scanBtn.addEventListener("click", onScanSubmit);
    el.scanInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); onScanSubmit(); }
      if (document.body.classList.contains("is-mobile")) {
        el.scanInput.setAttribute("enterkeyhint", "search");
      }
    });
    if (el.cameraScanBtn) el.cameraScanBtn.addEventListener("click", openCameraScanner);
    if (el.mobileSortSelect) {
      el.mobileSortSelect.addEventListener("change", () => {
        state.sortCol = el.mobileSortSelect.value;
        state.sortDesc = false;
        render();
      });
    }
    if (el.mobileSortDirBtn) {
      el.mobileSortDirBtn.addEventListener("click", () => {
        state.sortDesc = !state.sortDesc;
        render();
      });
    }

    el.editBtn.addEventListener("click", editSelected);
    if (el.detailsBtn) el.detailsBtn.addEventListener("click", openDetailsSelected);
    el.deleteBtn.addEventListener("click", deleteSelected);
    el.throwBtn.addEventListener("click", openThrowModal);
    if (el.auditBtn) el.auditBtn.addEventListener("click", openAuditStock);
    if (el.detailsCloseBtn) el.detailsCloseBtn.addEventListener("click", closeModal);
    if (el.detailsNoteSaveBtn) el.detailsNoteSaveBtn.addEventListener("click", saveDetailsNote);
    if (el.auditCancelBtn) el.auditCancelBtn.addEventListener("click", closeModal);
    if (el.auditSaveBtn) el.auditSaveBtn.addEventListener("click", submitAuditStock);
    if (el.auditShelfInput) el.auditShelfInput.addEventListener("input", updateAuditResult);
    if (el.auditBackstockInput) el.auditBackstockInput.addEventListener("input", updateAuditResult);
    if (el.undoBtn) el.undoBtn.addEventListener("click", openUndoModal);
    if (el.undoCancelBtn) el.undoCancelBtn.addEventListener("click", closeModal);
    if (el.undoApplyBtn) el.undoApplyBtn.addEventListener("click", applyUndoSelected);
    if (el.trashBtn) el.trashBtn.addEventListener("click", openTrashModal);
    if (el.trashCloseBtn) el.trashCloseBtn.addEventListener("click", closeModal);
    if (el.trashRestoreBtn) el.trashRestoreBtn.addEventListener("click", applyTrashRestore);
    el.throwCancelBtn.addEventListener("click", closeModal);
    el.throwSaveBtn.addEventListener("click", submitThrowaway);
    el.throwInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); submitThrowaway(); }
    });
    el.reportBtn.addEventListener("click", openReport);
    el.sendEmailBtn.addEventListener("click", sendReportEmail);
    el.recipientsBtn.addEventListener("click", openRecipientsModal);
    el.modeDeliveryBtn.addEventListener("click", () => setScanMode("delivery"));
    el.modeInventoryBtn.addEventListener("click", () => setScanMode("inventory"));
    if (el.modeBackstockBtn) el.modeBackstockBtn.addEventListener("click", () => setScanMode("backstock"));
    if (el.bsMoveInput) {
      el.bsMoveInput.addEventListener("input", () => updateBackstockPreview());
      el.bsMoveInput.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") { ev.preventDefault(); submitBackstockMove(); }
      });
    }
    if (el.bsSaveBtn) el.bsSaveBtn.addEventListener("click", submitBackstockMove);
    if (el.bsClearBtn) el.bsClearBtn.addEventListener("click", () => clearBackstockPanel());
    if (el.entryQty) el.entryQty.addEventListener("input", updateEntryStockInfo);
    if (el.entryShelfQty) el.entryShelfQty.addEventListener("input", updateEntryStockInfo);
    if (el.entryBackQty) el.entryBackQty.addEventListener("input", updateEntryStockInfo);

    el.checkShelfBtn.addEventListener("click", () => checkChooseLocation("shelf"));
    el.checkBackBtn.addEventListener("click", () => checkChooseLocation("backstock"));
    el.checkTotalBackBtn.addEventListener("click", checkTotalBack);
    el.checkTotalNextBtn.addEventListener("click", checkSubmitTotal);
    if (el.checkCancelMobileBtn) el.checkCancelMobileBtn.addEventListener("click", closeModal);
    if (el.checkCancelLotsBtn) el.checkCancelLotsBtn.addEventListener("click", closeModal);
    el.checkTotalInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); checkSubmitTotal(); }
    });
    el.checkAddBtn.addEventListener("click", checkAddLot);
    el.checkRemoveBtn.addEventListener("click", checkRemoveLast);
    el.checkDate.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); checkAddLot(); }
    });
    el.checkQty.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); checkAddLot(); }
    });
    el.checkConfirmBackBtn.addEventListener("click", checkConfirmBack);
    el.checkConfirmSaveBtn.addEventListener("click", submitInventoryCheck);
    el.checkCancelBtn.addEventListener("click", closeModal);
    el.recipientsCancelBtn.addEventListener("click", closeModal);
    el.recipientsSaveBtn.addEventListener("click", saveRecipients);
    el.refreshBtn.addEventListener("click", async () => {
      try { await loadData(); notice("Reloaded."); }
      catch (err) { notice(`Reload failed: ${err.message}`, true); }
    });
    if (el.columnsPanel) {
      el.columnsPanel.addEventListener("click", (ev) => {
        const toggle = ev.target && ev.target.closest ? ev.target.closest("[data-column-toggle]") : null;
        if (toggle) {
          ev.preventDefault();
          const key = toggle.getAttribute("data-column-toggle");
          setColumnHidden(key, !state.hiddenColumns.has(key));
          return;
        }
        if (ev.target && ev.target.closest && ev.target.closest("#showAllColsBtn")) {
          ev.preventDefault();
          showAllColumns();
          return;
        }
        if (ev.target && ev.target.closest && ev.target.closest("#resetColsBtn")) {
          ev.preventDefault();
          resetColumns();
        }
      });
    }
    if (el.syncNowBtn) el.syncNowBtn.addEventListener("click", async () => {
      try {
        await flushOutbox();
        await refreshCatalogCache();
        await loadData({ quiet: true });
        notice("Synced.");
      } catch (err) {
        notice(`Sync failed: ${err.message}`, true);
      }
    });
    if (el.showThrownBtn) el.showThrownBtn.addEventListener("click", () => toggleQuickFilter("thrown"));
    el.exportCsvBtn.addEventListener("click", () => exportData("csv"));
    el.exportJsonBtn.addEventListener("click", () => exportData("json"));
    if (el.exportSelCsvBtn) el.exportSelCsvBtn.addEventListener("click", () => exportSelectedData("csv"));
    if (el.exportSelJsonBtn) el.exportSelJsonBtn.addEventListener("click", () => exportSelectedData("json"));
    if (el.chipExpiringBtn) el.chipExpiringBtn.addEventListener("click", () => toggleQuickFilter("expiring"));
    if (el.chipExpiredBtn) el.chipExpiredBtn.addEventListener("click", () => toggleQuickFilter("expired"));
    if (el.chipBackstockBtn) el.chipBackstockBtn.addEventListener("click", () => toggleQuickFilter("backstock"));
    if (el.chipShelfBtn) el.chipShelfBtn.addEventListener("click", () => toggleQuickFilter("shelf"));
    if (el.chipThrownBtn) el.chipThrownBtn.addEventListener("click", () => toggleQuickFilter("thrown"));
    if (el.clearFiltersBtn) el.clearFiltersBtn.addEventListener("click", clearAllFilters);
    if (el.dashboardRedCard) el.dashboardRedCard.addEventListener("click", () => {
      state.dashboardRedFlagOnly = !state.dashboardRedFlagOnly;
      render();
    });

    el.entryForm.addEventListener("submit", onSubmitEntry);
    el.entryCancelBtn.addEventListener("click", closeModal);
    if (el.shortDateCancelBtn) {
      el.shortDateCancelBtn.addEventListener("click", () => resolveShortDateWarning(false));
    }
    if (el.shortDateContinueBtn) {
      el.shortDateContinueBtn.addEventListener("click", () => resolveShortDateWarning(true));
    }
    if (el.shortDateModal) {
      el.shortDateModal.addEventListener("click", (ev) => {
        if (ev.target === el.shortDateModal) resolveShortDateWarning(false);
      });
    }
    el.reportCloseBtn.addEventListener("click", closeModal);
    el.reportCopyBtn.addEventListener("click", copyReport);

    for (const m of [el.entryModal, el.reportModal, el.passwordModal,
      el.checkModal, el.recipientsModal, el.throwModal, el.undoModal,
      el.detailsModal, el.auditModal, el.trashModal]) {
      m.addEventListener("click", (ev) => { if (ev.target === m) closeModal(); });
    }

    let keyBuf = [];
    let keyTimes = [];
    document.addEventListener("keydown", (ev) => {
      if (shortDateResolver) {
        if (ev.key === "Escape") resolveShortDateWarning(false);
        return;
      }
      if (state.modal) {
        if (ev.key === "Escape") {
          if (state.modal === "conflict") { /* must choose keep or force */ }
          else closeModal();
        }
        return;
      }
      if (document.body.classList.contains("camera-open")) return;
      const tgt = ev.target;
      if (tgt === el.scanInput) {
        if (ev.key === "Enter") { ev.preventDefault(); onScanSubmit(); }
        return;
      }
      if (tgt === el.searchInput || tgt === el.sourceFilter) return;
      if (ev.key === "Enter") {
        if (keyBuf.length >= 8 && isRapid(keyTimes)) {
          const code = keyBuf.join("");
          keyBuf = [];
          keyTimes = [];
          ev.preventDefault();
          handleCode(code);
        } else {
          keyBuf = [];
          keyTimes = [];
        }
        return;
      }
      if (/^[0-9]$/.test(ev.key)) {
        const now = performance.now();
        if (keyTimes.length && now - keyTimes[keyTimes.length - 1] > 1000) {
          keyBuf = [];
          keyTimes = [];
        }
        keyBuf.push(ev.key);
        keyTimes.push(now);
        if (keyBuf.length > 24) {
          keyBuf = keyBuf.slice(-24);
          keyTimes = keyTimes.slice(-24);
        }
      } else if (ev.key.length === 1 && /[a-zA-Z]/.test(ev.key)) {
        keyBuf = [];
        keyTimes = [];
      }
    });
  }

  function cacheElements() {
    const ids = [
      "loginView", "loginForm", "loginUsername", "loginPassword", "loginError",
      "changePwForm", "newPassword", "newPasswordConfirm", "changePwError", "changePwSub",
      "appView", "stats", "logoutBtn", "sourceFilter",
      "userBadge", "changePwBtn", "activityPanel", "activityList",
      "passwordModal", "passwordWho", "pmNewPassword", "pmConfirmPassword", "pmError", "pmCancel", "pmSave",
      "conflictModal", "conflictMessage", "conflictMeta", "conflictFields", "conflictError", "conflictKeepBtn", "conflictForceBtn",
      "editBtn", "detailsBtn", "deleteBtn", "trashBtn", "throwBtn", "auditBtn", "undoBtn", "reportBtn", "refreshBtn",
      "detailsModal", "detailsTitle", "detailsProduct", "detailsUpc", "detailsSummary",
      "detailsLots", "detailsNote", "detailsNoteStatus", "detailsNoteSaveBtn", "detailsCloseBtn",
      "auditModal", "auditTitle", "auditProduct", "auditUpc", "auditCurrent",
      "auditShelfInput", "auditBackstockInput", "auditResult", "auditError",
      "auditCancelBtn", "auditSaveBtn",
      "undoModal", "undoWho", "undoList", "undoEmpty", "undoError", "undoCancelBtn", "undoApplyBtn",
      "trashModal", "trashSummary", "trashList", "trashEmpty", "trashError", "trashCloseBtn", "trashRestoreBtn",
      "sendEmailBtn", "recipientsBtn", "modeDeliveryBtn", "modeInventoryBtn", "modeBackstockBtn", "scanModeHint", "showThrownBtn", "syncNowBtn",
      "backstockPanel", "bsEmpty", "bsBody", "bsProduct", "bsUpc",
      "bsShelfNow", "bsBackNow", "bsTotalNow", "bsMoveInput", "bsPreview", "bsError", "bsSaveBtn", "bsClearBtn",
      "columnsMenu", "columnsPanel",
      "redFlagBanner", "exportCsvBtn", "exportJsonBtn", "exportSelCsvBtn", "exportSelJsonBtn",
      "chipExpiringBtn", "chipExpiredBtn", "chipBackstockBtn", "chipShelfBtn", "chipThrownBtn",
      "clearFiltersBtn", "matchCount", "dashboardFilterHint",
      "spoilageDashboard", "dashboardBars", "dashboardRedCard", "dashboardRedValue",
      "dashboardRedSub", "dashboardWasteValue", "dashboardWasteDelta",
      "scanInput", "scanBtn",
      "cameraScanBtn", "mobileSortSelect", "mobileSortDirBtn",
      "searchInput", "notice", "entriesTable", "headRow",
      "entriesBody", "emptyState", "entryModal", "entryModalTitle",
      "entryProduct", "entryUpc", "entryForm", "entryDate", "entryQty",
      "entryLocation", "entryStockInfo", "entryShelfQty", "entryBackQty",
      "entryDeliveryFields", "entryEditFields",
      "entryError", "entryCancelBtn", "entrySaveBtn",
      "shortDateBanner", "shortDateModal", "shortDateTitle", "shortDateText",
      "shortDateCancelBtn", "shortDateContinueBtn",
      "throwModal", "throwTitle", "throwEntryInfo", "throwInput", "throwHint",
      "throwError", "throwCancelBtn", "throwSaveBtn", "reportModal",
      "reportTitle", "reportSubtitle", "reportFlags", "reportText", "reportCopyBtn",
      "reportCloseBtn", "offlineBanner",
      "checkModal", "checkPrefillNote", "checkProduct", "checkUpc", "checkStockInfo",
      "checkStepLocation", "checkStepTotal", "checkStepLots", "checkStepConfirm",
      "checkConfirmSummary", "checkConfirmBackBtn", "checkConfirmSaveBtn",
      "checkShelfBtn", "checkBackBtn", "checkTotalLabel", "checkTotalInput",
      "checkTotalBackBtn", "checkTotalNextBtn", "checkCancelMobileBtn", "checkCancelLotsBtn", "checkLotsHeading",
      "checkProgress", "checkDate", "checkQty", "checkRemoveBtn", "checkAddBtn",
      "checkLotsList", "checkError", "checkCancelBtn",
      "recipientsModal", "recipientsSource", "recipientsList",
      "reportTimeInput", "reportFrequencySelect", "reportScheduleInfo",
      "recipientsError", "recipientsCancelBtn", "recipientsSaveBtn",
      "unknownProductModal", "unknownProductMessage", "unknownProductUpc", "unknownProductNote",
      "unknownCancelBtn", "unknownOpenInventoryBtn",
    ];
    for (const id of ids) el[id] = $(id);
    el.dashboard = $("spoilageDashboard");
    el.headRow = $("headRow");
    el.entriesBody = $("entriesBody");
    el.entryModal = $("entryModal");
    el.reportModal = $("reportModal");
  }

  function isMobileUI() {
    return document.body.classList.contains("is-mobile");
  }

  function focusScanInput(delay = 20) {
    if (isMobileUI()) return; // phones use the big camera button; don't pop the keyboard
    if (state.modal) return; // keep focus inside an open modal / deep-linked check
    setTimeout(() => {
      if (state.authed && el.scanInput && !el.scanInput.disabled) el.scanInput.focus();
    }, delay);
  }

  function initMobileCamera() {
    const CS = window.CameraScanner;
    const mobile = Boolean(CS && typeof CS.isMobileDevice === "function" && CS.isMobileDevice());
    if (mobile) {
      document.documentElement.classList.add("is-mobile");
      document.body.classList.add("is-mobile");
      if (el.cameraScanBtn) {
        el.cameraScanBtn.hidden = false;
        el.cameraScanBtn.setAttribute("aria-label", "Open camera barcode scanner");
      }
      if (el.scanInput) {
        el.scanInput.removeAttribute("autofocus");
        if (document.activeElement === el.scanInput) el.scanInput.blur();
      }
    } else {
      // Desktop: the camera-scan button must not exist at all.
      document.documentElement.classList.remove("is-mobile");
      document.body.classList.remove("is-mobile");
      if (el.cameraScanBtn) {
        el.cameraScanBtn.remove();
        el.cameraScanBtn = null;
      }
    }
  }

  function openCameraScanner() {
    if (!state.authed) return;
    const perms = effectivePermissions();
    if (!perms.canWriteSpoilage) {
      notice("Read-only accounts cannot add spoilage entries.", true);
      return;
    }
    if (state.lookingUp) {
      notice("Still looking up the previous scan…", true);
      return;
    }
    if (!window.CameraScanner || typeof window.CameraScanner.open !== "function") {
      notice("Camera scanning is not available in this browser.", true);
      return;
    }
    const inventoryMode = state.scanMode === "inventory";
    const backstockMode = state.scanMode === "backstock";
    window.CameraScanner.open({
      title: backstockMode ? "Scan for back-stocker" : (inventoryMode ? "Scan for inventory check" : "Scan to add spoilage"),
      hint: backstockMode
        ? "Hold barcode in frame — next: move backstock → shelf"
        : (inventoryMode
          ? "Hold barcode in frame — next: shelf / backstock count"
          : "Hold barcode in frame — next: date + units"),
      mode: "single",
      onDetect: (code) => { handleCode(code); },
      onClose: (reason) => {
        if (reason !== "detected" && state.authed && !state.modal && el.scanInput) {
          focusScanInput(30);
        }
      },
    });
  }

  async function init() {
    cacheElements();
    restoreColumnPrefs();
    const savedQuick = readLocal(QUICK_FILTERS_KEY, []);
    state.quickFilters = new Set(
      Array.isArray(savedQuick)
        ? savedQuick.filter((k) => ["expiring", "expired", "backstock", "shelf", "thrown"].includes(k))
        : []);
    buildHeader();
    buildColumnsMenu();
    initMobileCamera();
    populateMobileSort();
    bindEvents();
    updateModeButtons();
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
    const cached = readLocal(CACHE_KEY, null);
    try {
      const s = await api("/api/session");
      if (s.authenticated) {
        if (s.must_change_password) {
          applyIdentity(s);
          showChangePasswordView(s);
        } else {
          applyIdentity(s);
          await enterApp();
        }
      }
      else if (cached) enterOfflineFromCache(cached);
      else showLoginView();
    } catch (err) {
      if (err && err.offline && cached) {
        enterOfflineFromCache(cached);
      } else {
        setOffline(Boolean(navigator.onLine === false));
        showLoginView();
        el.loginError.textContent = err.message || "Could not reach the server.";
      }
    }
    window.addEventListener("wf-session", () => applyPermissions());
    window.addEventListener("online", () => {
      setOffline(false);
      flushOutbox().then(() => loadData({ quiet: true })).catch(() => {});
    });
    window.addEventListener("offline", () => setOffline(true));
    setInterval(async () => {
      if (!state.authed || state.modal || document.hidden) return;
      try { await loadData({ quiet: true }); } catch (_) { /* keep old data */ }
      loadActivity();
    }, 30000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
