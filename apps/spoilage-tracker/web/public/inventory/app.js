(() => {
  "use strict";

  const COLUMNS = [
    { key: "status", label: "Status" },
    { key: "upc", label: "UPC/EAN" },
    { key: "title", label: "Product" },
    { key: "brand", label: "Brand" },
    { key: "category", label: "Category" },
    { key: "size", label: "Size" },
    { key: "srp", label: "SRP", numeric: true },
    { key: "cost", label: "Cost", numeric: true },
    { key: "vendor", label: "Vendor" },
    { key: "stock", label: "Qty", numeric: true },
    { key: "last_scanned", label: "Last scanned" },
    { key: "database", label: "Database" },
  ];
  const ALL_DB_SLUG = "__all__";
  const DQ_FIELDS = ["vendor", "cost", "category", "srp", "title", "brand", "size", "description"];
  const DQ_MISSING = ["vendor", "cost", "category"];
  const DQ_LABELS = {
    vendor: "Vendor", cost: "Cost", category: "Category", srp: "SRP",
    title: "Title", brand: "Brand", size: "Size", description: "Description",
  };
  const EXPORT_FIELDS = [
    "db_slug", "upc", "title", "brand", "vendor", "description",
    "category", "gpc_category", "size", "image_url", "srp", "cost",
    "shelf_stock", "back_stock", "discontinued", "manually_populated", "allergens", "ingredients",
    "nutriments", "lookup_status", "lookup_sources", "quantity_on_hand",
    "last_scanned_at", "created_at", "updated_at", "updated_by",
  ];
  const FORM_FIELDS = [
    ["title", "pfTitle"], ["brand", "pfBrand"], ["vendor", "pfVendor"],
    ["gpc_category", "pfGpc"], ["size", "pfSize"],
    ["image_url", "pfImage"], ["description", "pfDescription"],
  ];
  const PRICE_FIELDS = new Set(["srp", "cost"]);
  const STOCK_FIELDS = new Set(["shelf_stock", "back_stock", "quantity_on_hand"]);
  const FLAG_FIELDS = new Set(["discontinued", "manually_populated"]);

  const state = {
    authed: false,
    databases: [],
    categories: [],
    dbSlug: "",
    products: [],
    stats: { products: 0, identified: 0, units: 0 },
    query: "",
    sortCol: "last_scanned",
    sortDesc: true,
    selectedUpc: null,
    selectedUpcs: new Set(),
    quickAddUpc: "",
    revealUnknown: new Set(),
    selectionAnchor: null,
    visibleRows: [],
    relookupBusy: false,
    bulkBusy: false,
    modal: null,
    editing: null,
    scanQueue: [],
    scanning: false,
    lastScan: { code: "", t: 0 },
    serverQueue: { total: 0, pending: [], counts: {} },
    queuedCurrent: false,
    auditMode: null,
    inventoryAuditMode: false,
    auditMarks: {},
    mobileView: "cards",
    offlineMode: false,
    user: null,
    permissions: null,
    role: "readonly",
    columnWidths: {},
    columnOrder: COLUMNS.map((c) => c.key),
    hiddenColumns: new Set(),
    quickFilters: new Set(),
  };
  const el = {};
  let noticeTimer = null;
  let queuePollTimer = null;
  let queuePollBusy = false;
  let inventoryAudit = null;
  let auditKeyRun = { lastT: 0, digits: [], startValue: "", scanner: false, scannerDigits: [] };
  let syncBusy = false;
  let pendingConflict = null;
  let activityTimer = null;
  let undoEntries = [];
  let undoSelectedIds = new Set();
  let undoBusy = false;
  let undoActor = "";
  let dqReport = null;
  let dqTab = "duplicates";
  let dqKeepers = {};
  let dqMissingFilter = "All";
  let dqLoading = false;
  let dqPreview = { proposals: [], selected: new Set(), targets: null, sourceSlug: null };
  let columnResizeClickGuardUntil = 0;
  let bulkCategorySig = "";
  const METADATA_FIELD_IDS = ["pfTitle", "pfBrand", "pfVendor", "pfCategory",
    "pfGpc", "pfSize", "pfImage", "pfSrp", "pfCost",
    "pfDescription", "pfDiscontinued",
    "pfManuallyPopulated"];

  function $(id) { return document.getElementById(id); }
  function opId() {
    return `op_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
  }

  function isAllDatabasesView() {
    return state.dbSlug === ALL_DB_SLUG;
  }

  function dbLabel(slug) {
    const rec = state.databases.find((d) => d.slug === slug);
    return (rec && (rec.label || rec.slug)) || slug || "";
  }
  function quickAddRowKey(dbSlug, upc) {
    return `${String(dbSlug || "")}::${String(upc || "")}`;
  }


  function rowKeyFor(product) {
    if (!product) return "";
    return isAllDatabasesView()
      ? `${product.db_slug || ""}::${product.upc || ""}`
      : (product.upc || "");
  }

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
    if (el.userBadge) {
      el.userBadge.textContent = `${u.display_name || u.username || "User"} · ${roleLabel(state.role)}`;
    }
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
        canImportData: false, canWriteSpoilage: false, canDeleteSpoilage: false };
    }
    return base;
  }

  function applyPermissions() {
    const p = effectivePermissions();
    const allView = isAllDatabasesView();
    if (el.newDbBtn) el.newDbBtn.disabled = !p.canManageDatabases || allView;
    if (el.manageDbBtn) el.manageDbBtn.disabled = !p.canManageDatabases || allView;
    if (el.addCatBtn) {
      el.addCatBtn.disabled = !p.canAddCategory || allView;
      el.addCatBtn.title = allView ? "Choose one database to edit categories" : "";
    }
    if (el.manageCatBtn) {
      el.manageCatBtn.disabled = !p.canAddCategory || allView;
      el.manageCatBtn.title = allView ? "Choose one database to edit categories"
        : (p.canAddCategory
          ? "Rename or delete product categories"
          : "Admin permission required to manage categories");
    }
    if (el.anomaliesBtn) {
      el.anomaliesBtn.disabled = allView;
      el.anomaliesBtn.title = allView ? "Choose one database to view audit anomalies" : "";
    }
    if (el.syncDataBtn) {
      el.syncDataBtn.disabled = !p.canSyncWrite || allView;
      el.syncDataBtn.title = allView ? "Choose one database to sync data"
        : (p.canSyncWrite ? "Sync local catalog copy with the cloud catalog" : "Admin permission required");
    }
    if (el.inventoryAuditBtn) {
      el.inventoryAuditBtn.disabled = !p.canAuditInventory || p.canResetStock === false || allView;
      el.inventoryAuditBtn.title = allView ? "Choose one database to start an audit" : "";
    }
    if (el.auditLostBtn) {
      el.auditLostBtn.disabled = !p.canAuditCatalog || allView;
      el.auditLostBtn.title = allView ? "All databases view is read-only — choose one database to start an audit" : "Audit lost tags: mark known catalog items seen and find missing tags";
    }
    if (el.auditProductBtn) {
      el.auditProductBtn.disabled = !p.canAuditCatalog || allView;
      el.auditProductBtn.title = allView ? "All databases view is read-only — choose one database to start an audit" : "Audit product catalog: scan existing UPCs (ignored) and add new catalog items";
    }
    if (el.undoBtn) {
      el.undoBtn.disabled = !p.canWriteInventory || allView;
      el.undoBtn.title = allView ? "Choose one database to use Undo changes"
        : (p.canWriteInventory
          ? "List your last 10 edits in this database and selectively undo one or more"
          : "Your permission level cannot undo inventory changes");
    }
    if (el.dataQualityBtn) {
      el.dataQualityBtn.disabled = allView;
      el.dataQualityBtn.title = allView
        ? "All databases view is read-only — choose one database to use Data quality tools"
        : "Data quality reports: duplicate UPCs across aisles, missing vendor/cost/category, GS1 validation, bulk enrichment preview";
    }
    if (el.coposPopulateBtn) {
      el.coposPopulateBtn.disabled = !p.canWriteInventory || allView;
      el.coposPopulateBtn.title = allView
        ? "Choose one aisle database to populate products from CoPOS"
        : (!p.canWriteInventory ? "Your role cannot write inventory"
          : "Look up UPCs in CoPOS and selectively populate fields (single product or pasted list)");
    }
    if (el.manualAddBtn) {
      el.manualAddBtn.disabled = !p.canWriteInventory || p.canCreateProducts === false || allView;
      el.manualAddBtn.title = allView
        ? "All databases view is read-only — choose one database to add products"
        : (!p.canWriteInventory || p.canCreateProducts === false ? "Your role cannot add products"
          : "Add a product by hand");
    }
    if (el.scanInput) {
      el.scanInput.disabled = allView;
      el.scanInput.placeholder = allView
        ? "All databases view is read-only — choose one database to scan or edit"
        : (p.canWriteInventory
          ? "Scan barcode or type digits + Enter"
          : "Read-only: enable Audit lost tags or Audit product catalog mode to scan a shelf");
    }
    updateActionButtons();
  }

  function upsertLocalProduct(product, select = false) {
    if (!product || isAllDatabasesView()) return;
    if (product.db_slug && product.db_slug !== state.dbSlug) return;
    const idx = state.products.findIndex((p) => p.upc === product.upc);
    if (idx >= 0) state.products[idx] = product;
    else state.products.unshift(product);
    if (select) selectOnly(rowKeyFor(product));
    recomputeStats();
    render();
    cacheState(state.dbSlug);
  }

  async function loadActivity() {
    if (!state.authed || !el.activityList) return;
    try {
      const data = await api("/api/activity?limit=30");
      const entries = data.entries || [];
      el.activityList.textContent = "";
      if (!entries.length) {
        const div = document.createElement("div");
        div.className = "hint";
        div.textContent = "No activity recorded yet.";
        el.activityList.appendChild(div);
        return;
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
    } catch (_) { /* activity log is non-critical */ }
  }

  function scheduleActivityRefresh() {
    clearTimeout(activityTimer);
    activityTimer = setTimeout(loadActivity, 1000);
  }

  function renderConflictPrompt(data) {
    const c = data.conflict || {};
    const prod = data.product || data.entry || {};
    el.conflictMessage.textContent = data.message || "This item is being edited/added elsewhere.";
    const bits = [];
    if (prod.title) bits.push(prod.title);
    if (prod.upc || c.upc) bits.push(`UPC ${prod.upc || c.upc}`);
    if (c.updated_by) bits.push(`last changed by ${c.updated_by}`);
    if (c.current_rev !== undefined && c.expected_rev !== undefined) {
      bits.push(`rev ${c.expected_rev} → ${c.current_rev}`);
    }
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
        state.modal = null;
        state.editing = null;
        document.body.classList.remove("modal-open");
      }
      if (state.authed && el.scanInput) focusScanInput(20);
      scheduleActivityRefresh();
      if (state.scanQueue.length && !state.scanning) processQueue();
      else if (state.authed && navigator.onLine && !state.offlineMode && !state.modal) {
        loadState(state.dbSlug).catch(() => {});
      }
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

  function renderActivityEntry(entry) { return entry || ""; }

  function notice(message, isError = false) {
    el.notice.textContent = message || "";
    el.notice.className = "notice" + (isError ? " error" : "");
    clearTimeout(noticeTimer);
    if (message && window.CameraScanner && CameraScanner.isOpen && CameraScanner.isOpen()) {
      CameraScanner.setFeedback(message, isError);
    }
    if (message) noticeTimer = setTimeout(() => {
      el.notice.textContent = "";
      el.notice.className = "notice";
    }, 9000);
  }

  function noticesSuffix(data) {
    const ns = Array.isArray(data && data.notices) ? data.notices : [];
    if (!ns.length) return "";
    return " Also changed elsewhere: " +
      ns.map((n) => `${n.label || n.field}${n.updated_by ? ` by ${n.updated_by}` : ""}`).join(", ") + ".";
  }

  const CACHE_KEY = "inventory_local_cache_v1";
  const OUTBOX_KEY = "inventory_outbox_v1";
  const AUDIT_MARKS_KEY = "inventory_audit_marks_v1";
  const MOBILE_VIEW_KEY = "inventory_mobile_view_v1";
  const QUICK_FILTERS_KEY = "inventory_quick_filters_v1";
  const COLUMN_WIDTHS_KEY = "inventory_column_widths_v1";
  const COLUMN_PREFS_KEY = "inventory_column_prefs_v1";
  const MIN_COL_WIDTHS = {
    status: 64, upc: 92, title: 140, brand: 70, category: 88, size: 64,
    srp: 48, cost: 48, vendor: 58, stock: 42, last_scanned: 82, database: 72,
  };
  const DEFAULT_COL_WIDTHS = {
    status: 84, upc: 118, brand: 100, category: 138, size: 92,
    srp: 52, cost: 52, vendor: 76, stock: 44, last_scanned: 104, database: 90,
  };
  const outboxStore = SpoiledOutbox.create({ storageKey: OUTBOX_KEY, makeOpId: opId });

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

  function cacheState(slug) {
    if (slug === ALL_DB_SLUG || state.dbSlug === ALL_DB_SLUG) return;
    const map = readLocal(CACHE_KEY, {});
    const key = slug || state.dbSlug;
    if (!key) return;
    const data = {
      databases: state.databases,
      categories: state.categories,
      db_slug: state.dbSlug,
      products: state.products,
      stats: state.stats,
      ts: Date.now(),
    };
    map[key] = data;
    if (!writeLocal(CACHE_KEY, map)) {
      const trimmed = {
        ...data,
        products: state.products.map((p) => {
          const q = { ...p };
          q.description = "";
          q.ingredients = "";
          q.nutriments = "";
          return q;
        }),
      };
      map[key] = trimmed;
      writeLocal(CACHE_KEY, map);
    }
  }

  async function flushOutbox() {
    if (!outbox().length) return;
    let syncedScan = false;
    const res = await outboxStore.flush((path, opts) => api(path, opts), {
      onSynced: (op) => {
        if (op.path === "/api/inventory/scan" && op.body && op.body.db === state.dbSlug) {
          syncedScan = true;
        }
      },
    });
    if (res.skipped) return;
    if (res.synced) {
      notice(`Synced ${res.synced} offline change${res.synced === 1 ? "" : "s"}.`);
      await loadState(state.dbSlug);
      if (syncedScan) {
        state.queuedCurrent = true;
        scheduleQueuePoll(300);
      }
    }
    if (!res.remaining.length) setOffline(false);
  }

  function gtinValid(code) {
    const s = String(code || "").trim();
    if (!/^\d{8,14}$/.test(s)) return false;
    const digits = s.split("").map(Number);
    const check = digits.pop();
    let sum = 0;
    for (let i = digits.length - 1, pos = 0; i >= 0; i--, pos++) {
      sum += digits[i] * (pos % 2 === 0 ? 3 : 1);
    }
    return (10 - (sum % 10)) % 10 === check;
  }

  function formatLogged(ts) {
    if (!ts) return "";
    const d = new Date(ts);
    if (isNaN(d.getTime())) return String(ts).slice(0, 16);
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function recomputeStats() {
    state.stats = {
      products: state.products.length,
      identified: state.products.filter((p) => !productIsNotFound(p)).length,
      units: state.products.reduce((a, p) => a + Number(p.quantity_on_hand || 0), 0),
    };
  }

  const SORT_KEYS = {
    status: (p) => p.lookup_status || "",
    upc: (p) => (p.upc || "").toLowerCase(),
    title: (p) => (p.title || "").toLowerCase(),
    brand: (p) => (p.brand || "").toLowerCase(),
    category: (p) => (p.category || "").toLowerCase(),
    size: (p) => (p.size || "").toLowerCase(),
    srp: (p) => Number(p.srp || 0),
    cost: (p) => Number(p.cost || 0),
    vendor: (p) => (p.vendor || "").toLowerCase(),
    stock: (p) => Number(p.quantity_on_hand || 0),
    last_scanned: (p) => p.last_scanned_at || "",
    database: (p) => dbLabel(p.db_slug).toLowerCase(),
  };

  function formatPrice(value) {
    if (value === null || value === undefined || value === "") return "";
    const n = Number(value);
    return Number.isFinite(n) ? n.toFixed(2) : String(value);
  }

  function productIsNotFound(p) {
    if (Number(p.manually_populated || 0)) return false;
    return String(p.lookup_status || "").trim().toLowerCase() !== "found";
  }

  function productMissingInfo(p) {
    const found = !productIsNotFound(p);
    if (!found) return true;
    if (!String(p.vendor || "").trim()) return true;
    if (!String(p.category || "").trim()) return true;
    if (p.cost === null || p.cost === undefined || p.cost === "" || Number(p.cost) <= 0) return true;
    if (p.srp === null || p.srp === undefined || p.srp === "" || Number(p.srp) <= 0) return true;
    return false;
  }

  function productMatchesQuickFilters(p) {
    const active = state.quickFilters;
    const unknown = productIsNotFound(p);
    const revealKey = quickAddRowKey(p.db_slug || state.dbSlug || "", p.upc || "");
    const revealed = state.revealUnknown && state.revealUnknown.has(revealKey);
    if (active && active.has("notfound")) {
      if (!unknown) return false;
    } else if (unknown && !state.auditMode && !revealed) {
      // Unknown rows stay hidden from the normal view; audit catalog modes
      // still show everything so newly scanned UPCs keep their highlights.
      // Quick-added unknown products stay visible so their lookup result shows.
      return false;
    }
    if (!active || !active.size) return true;
    if (active.has("missing") && !productMissingInfo(p)) return false;
    if (active.has("low") && Number(p.quantity_on_hand || 0) > 2) return false;
    if (active.has("negative") && Number(p.quantity_on_hand || 0) >= 0) return false;
    if (active.has("discontinued") && !Number(p.discontinued || 0)) return false;
    return true;
  }

  function syncQuickFilterChips() {
    const chips = {
      notfound: el.chipNotFoundBtn,
      missing: el.chipMissingBtn,
      low: el.chipLowBtn,
      negative: el.chipNegativeBtn,
      discontinued: el.chipDiscontinuedBtn,
    };
    const unknownCount = (state.products || []).filter(productIsNotFound).length;
    const negativeCount = (state.products || [])
      .filter((p) => Number(p.quantity_on_hand || 0) < 0).length;
    if (el.chipNotFoundBtn) el.chipNotFoundBtn.textContent = `Not found (${unknownCount})`;
    if (el.chipNegativeBtn) el.chipNegativeBtn.textContent = `Negative (${negativeCount})`;
    if (el.showNotFoundBtn) {
      const active = state.quickFilters.has("notfound");
      el.showNotFoundBtn.textContent = active
        ? "Showing not found only — click to restore"
        : `Show not found products (${unknownCount})`;
      el.showNotFoundBtn.setAttribute("aria-pressed", String(active));
      el.showNotFoundBtn.classList.toggle("active-filter", active);
    }
    for (const [key, btn] of Object.entries(chips)) {
      if (btn) btn.setAttribute("aria-pressed", String(state.quickFilters.has(key)));
    }
    if (el.clearFiltersBtn) {
      el.clearFiltersBtn.disabled = !state.quickFilters.size && !state.query.trim();
    }
  }

  function toggleQuickFilter(key) {
    if (state.quickFilters.has(key)) state.quickFilters.delete(key);
    else state.quickFilters.add(key);
    writeLocal(QUICK_FILTERS_KEY, [...state.quickFilters]);
    render();
  }

  function clearQuickFilters() {
    state.quickFilters.clear();
    writeLocal(QUICK_FILTERS_KEY, []);
    render();
  }

  function filteredProducts() {
    const q = state.query.trim().toLowerCase();
    const rows = state.products.filter((p) => {
      if (!productMatchesQuickFilters(p)) return false;
      if (!q) return true;
      return [p.upc, p.title, p.brand, p.vendor, p.category, p.size,
        p.gpc_category, p.db_slug, dbLabel(p.db_slug)]
        .some((v) => String(v || "").toLowerCase().includes(q));
    });
    const keyFn = SORT_KEYS[state.sortCol] || SORT_KEYS.last_scanned;
    rows.sort((a, b) => {
      // Unknown/no-info rows always group after identified/manual rows, even
      // descending on a column whose blank values would sort them to the top.
      const ua = productIsNotFound(a) ? 1 : 0;
      const ub = productIsNotFound(b) ? 1 : 0;
      if (ua !== ub) return ua - ub;
      const ka = keyFn(a);
      const kb = keyFn(b);
      let cmp = (typeof ka === "number" && typeof kb === "number")
        ? ka - kb : String(ka).localeCompare(String(kb));
      if (cmp !== 0) return state.sortDesc ? -cmp : cmp;
      return (a.upc || "").localeCompare(b.upc || "")
        || String(a.db_slug || "").localeCompare(String(b.db_slug || ""));
    });
    return rows;
  }

  // -----------------------------------------------------------------------
  // Table column widths (drag a header edge; double-click resets that column)
  // -----------------------------------------------------------------------
  function columnVisible(key) {
    if (state.hiddenColumns && state.hiddenColumns.has(key)) return false;
    return key !== "database" || isAllDatabasesView();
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
      btn.title = columnVisible(col.key)
        ? (col.key === "database" ? "Database column is only shown in All databases view" : `Hide ${col.label} column`)
        : `Show ${col.label} column`;
      if (col.key === "database" && !isAllDatabasesView()) {
        btn.disabled = true;
      }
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
    if (key === "database" && !isAllDatabasesView()) {
      state.hiddenColumns.delete(key);
      return;
    }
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
    state.columnWidths = {};
    saveColumnPrefs();
    saveColumnWidths();
    buildHeader();
    updateHeader();
    buildColumnsMenu();
    render();
  }

  function savedColumnWidthsValid() {
    const widths = state.columnWidths;
    return Boolean(widths && typeof widths === "object" && !Array.isArray(widths));
  }

  function saveColumnWidths() {
    writeLocal(COLUMN_WIDTHS_KEY, state.columnWidths);
  }

  function applyColumnWidths() {
    if (!el.headRow || !el.entriesTable) return;
    const hasAny = COLUMNS.some((col) => Number.isFinite(state.columnWidths[col.key]));
    if (!hasAny) {
      el.entriesTable.style.removeProperty("width");
      el.entriesTable.style.removeProperty("min-width");
      for (const th of el.headRow.children) th.style.removeProperty("width");
      return;
    }
    let sum = 0;
    let allVisibleSet = true;
    for (const th of el.headRow.children) {
      const key = th.dataset.col;
      const width = state.columnWidths[key];
      if (Number.isFinite(width)) {
        th.style.width = `${width}px`;
        if (columnVisible(key)) sum += width;
      } else {
        th.style.removeProperty("width");
        if (columnVisible(key)) allVisibleSet = false;
      }
    }
    if (allVisibleSet && sum > 0) {
      // Exact pixel widths while custom sizing is active so dragging a header
      // changes only its intended column and the neighbouring Product column.
      el.entriesTable.style.width = `${sum}px`;
      el.entriesTable.style.minWidth = "0px";
    } else {
      el.entriesTable.style.removeProperty("width");
      el.entriesTable.style.removeProperty("min-width");
    }
  }

  function freezeVisibleColumnWidths() {
    if (!el.headRow) return;
    for (const th of el.headRow.children) {
      const key = th.dataset.col;
      if (!columnVisible(key)) continue;
      if (!Number.isFinite(state.columnWidths[key])) {
        const min = MIN_COL_WIDTHS[key] || 48;
        const current = Math.max(min, Math.round(th.getBoundingClientRect().width));
        state.columnWidths[key] = current;
      }
      th.style.width = `${state.columnWidths[key]}px`;
    }
    applyColumnWidths();
  }

  function setColumnWidth(key, width) {
    const min = MIN_COL_WIDTHS[key] || 48;
    const next = Math.max(min, Math.round(width));
    const previous = state.columnWidths[key];
    if (!Number.isFinite(previous)) return;
    const delta = next - previous;
    state.columnWidths[key] = next;
    // Keep the Product column as the flexible remainder so resizing a compact
    // column doesn't leave an empty gap or move unrelated columns.
    if (key !== "title" && delta !== 0) {
      const titleWidth = state.columnWidths.title;
      if (Number.isFinite(titleWidth)) {
        const nextTitle = titleWidth - delta;
        if (nextTitle >= MIN_COL_WIDTHS.title) state.columnWidths.title = nextTitle;
      }
    }
    applyColumnWidths();
  }

  function resetColumnWidth(key) {
    if (key === "title") {
      delete state.columnWidths.title;
    } else if (Number.isFinite(DEFAULT_COL_WIDTHS[key])) {
      state.columnWidths[key] = DEFAULT_COL_WIDTHS[key];
    } else {
      delete state.columnWidths[key];
    }
    applyColumnWidths();
    saveColumnWidths();
  }

  function bindColumnResizer(handle, th, col) {
    handle.addEventListener("click", (ev) => ev.stopPropagation());
    handle.addEventListener("dblclick", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      resetColumnWidth(col.key);
    });
    handle.addEventListener("pointerdown", (ev) => {
      if (ev.button !== undefined && ev.button !== 0) return;
      ev.stopPropagation();
      columnResizeClickGuardUntil = Date.now() + 600;
      freezeVisibleColumnWidths();
      const startX = ev.clientX;
      const startWidth = state.columnWidths[col.key];
      if (!Number.isFinite(startWidth)) return;
      handle.classList.add("dragging");
      document.body.classList.add("col-resizing");
      let moved = false;
      const onMove = (moveEv) => {
        const delta = moveEv.clientX - startX;
        if (Math.abs(delta) >= 1) moved = true;
        columnResizeClickGuardUntil = Date.now() + 600;
        setColumnWidth(col.key, startWidth + delta);
      };
      const finish = () => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", finish);
        window.removeEventListener("pointercancel", finish);
        handle.classList.remove("dragging");
        document.body.classList.remove("col-resizing");
        columnResizeClickGuardUntil = Date.now() + 250;
        if (moved) saveColumnWidths();
      };
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", finish);
      window.addEventListener("pointercancel", finish);
    });
  }

  // -----------------------------------------------------------------------
  // Rendering
  // -----------------------------------------------------------------------
  function buildHeader() {
    el.headRow.textContent = "";
    for (const col of visibleOrderedColumns()) {
      const th = document.createElement("th");
      th.dataset.col = col.key;
      if (col.numeric) th.classList.add("stock");
      if (col.key === "database") th.classList.add("database-col");
      if (col.key === "status") {
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.id = "selectAllRows";
        cb.className = "row-select row-select-all";
        cb.setAttribute("aria-label", "Select all visible products");
        cb.title = "Select all visible products";
        cb.addEventListener("click", (ev) => ev.stopPropagation());
        cb.addEventListener("change", () => { selectAllVisible(cb.checked); render(); });
        th.appendChild(cb);
      }
      const label = document.createElement("span");
      label.className = "th-label";
      th.appendChild(label);
      const handle = document.createElement("span");
      handle.className = "col-resizer";
      handle.dataset.col = col.key;
      handle.setAttribute("role", "separator");
      handle.setAttribute("aria-orientation", "vertical");
      handle.setAttribute("aria-label", `Resize ${col.label} column`);
      handle.title = "Drag to resize column; double-click to reset";
      bindColumnResizer(handle, th, col);
      th.appendChild(handle);
      th.addEventListener("click", () => {
        if (Date.now() < columnResizeClickGuardUntil) return;
        if (state.sortCol === col.key) state.sortDesc = !state.sortDesc;
        else { state.sortCol = col.key; state.sortDesc = false; }
        render();
      });
      el.headRow.appendChild(th);
    }
    applyColumnWidths();
  }

  function updateHeader() {
    for (const th of el.headRow.children) {
      const col = COLUMNS.find((c) => c.key === th.dataset.col);
      const oldArrow = th.querySelector(".arrow");
      if (oldArrow) oldArrow.remove();
      const labelHost = th.querySelector(".th-label");
      const labelText = col ? col.label : th.dataset.col;
      if (labelHost) labelHost.textContent = labelText;
      else th.textContent = labelText;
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
    applyColumnWidths();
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

  function updateDbSelect() {
    el.dbSelect.textContent = "";
    const total = state.databases.reduce((sum, d) => sum + Number(d.count || 0), 0);
    const allOpt = document.createElement("option");
    allOpt.value = ALL_DB_SLUG;
    allOpt.textContent = `All databases (${total})`;
    el.dbSelect.appendChild(allOpt);
    for (const d of state.databases) {
      const opt = document.createElement("option");
      opt.value = d.slug;
      opt.textContent = `${d.label} (${d.count})`;
      el.dbSelect.appendChild(opt);
    }
    if (state.dbSlug === ALL_DB_SLUG) {
      el.dbSelect.value = ALL_DB_SLUG;
    } else if (state.databases.some((d) => d.slug === state.dbSlug)) {
      el.dbSelect.value = state.dbSlug;
    }
  }

  function updateStats() {
    const label = isAllDatabasesView()
      ? "All databases (view only)"
      : ((state.databases.find((d) => d.slug === state.dbSlug) || {}).label || "—");
    el.stats.textContent =
      `${label} · ${state.stats.products} ${state.stats.products === 1 ? "product" : "products"} · ` +
      `${state.stats.units} ${state.stats.units === 1 ? "unit" : "units"} · ${state.stats.identified} identified`;
  }

  function updateActionButtons() {
    pruneSelection();
    syncBulkCategoryControls();
    if (isAllDatabasesView()) {
      el.editBtn.disabled = true;
      el.editBtn.title = "All databases view is read-only — choose one database to edit";
      el.deleteBtn.disabled = true;
      el.deleteBtn.textContent = "⌫ Delete";
      el.deleteBtn.title = "All databases view is read-only — choose one database to delete";
      if (el.manualAddBtn) {
        el.manualAddBtn.disabled = true;
        el.manualAddBtn.title = "All databases view is read-only — choose one database to add products";
      }
      if (el.qtyPlusBtn) {
        el.qtyPlusBtn.disabled = true;
        el.qtyPlusBtn.title = "All databases view is read-only — choose one database to amend quantities";
      }
      if (el.qtyMinusBtn) {
        el.qtyMinusBtn.disabled = true;
        el.qtyMinusBtn.title = "All databases view is read-only — choose one database to amend quantities";
      }
      if (el.bulkQtyBtn) {
        el.bulkQtyBtn.disabled = true;
        el.bulkQtyBtn.title = "All databases view is read-only — choose one database to amend quantities";
      }
      if (el.bulkCatBtn) {
        el.bulkCatBtn.disabled = true;
        el.bulkCatBtn.textContent = "Move to:…";
        el.bulkCatBtn.title = "All databases view is read-only — choose one database to move products";
      }
      if (el.moveToBulkBtn) {
        el.moveToBulkBtn.disabled = true;
        el.moveToBulkBtn.title = "All databases view is read-only — choose one database to move products";
      }
      for (const btn of [el.markDiscontinuedBtn, el.clearDiscontinuedBtn,
        el.markManualBtn, el.clearManualBtn, el.bulkMarkDiscontinuedBtn,
        el.bulkClearDiscontinuedBtn, el.bulkMarkManualBtn, el.bulkClearManualBtn]) {
        if (!btn) continue;
        btn.disabled = true;
        btn.title = "All databases view is read-only — choose one database to edit product flags";
      }
      if (el.relookupBtn) {
        el.relookupBtn.disabled = true;
        el.relookupBtn.classList.toggle("hidden", !(effectivePermissions()).canRelookup);
        el.relookupBtn.textContent = "↻ Re-lookup";
        el.relookupBtn.title = "All databases view is read-only — choose one database to re-lookup";
      }
      for (const btn of [el.exportSelCsvBtn, el.exportSelJsonBtn, el.exportSelCsvBulkBtn, el.exportSelJsonBulkBtn]) {
        if (!btn) continue;
        btn.disabled = true;
        btn.title = "Choose one database to export products";
      }
      return;
    }
    const selected = selectedProducts();
    const count = selected.length;
    const p = effectivePermissions();
    const canEdit = p.canEditProductMetadata || p.canAmendInventory;
    const canMeta = !!p.canEditProductMetadata;
    el.editBtn.disabled = count !== 1 || !canEdit;
    el.editBtn.title = !canEdit ? "Your permission level cannot edit products"
      : (count > 1 ? "Select a single product to edit" : "");
    el.deleteBtn.disabled = count === 0 || !p.canDeleteInventory;
    el.deleteBtn.textContent = "⌫ Delete";
    el.deleteBtn.title = p.canDeleteInventory
      ? (count > 1 ? `Delete all ${count} selected products` : "Delete the selected product")
      : "Admin permission required to delete";
    const canQty = !!p.canAmendInventory;
    if (el.qtyPlusBtn) {
      el.qtyPlusBtn.disabled = count === 0 || !canQty || state.bulkBusy;
      el.qtyPlusBtn.title = !canQty ? "Your permission level cannot amend inventory quantities"
        : (count > 1 ? `Add 1 to quantity on hand for all ${count} selected products`
          : "Add 1 to quantity on hand for the selected product");
    }
    if (el.qtyMinusBtn) {
      el.qtyMinusBtn.disabled = count === 0 || !canQty || p.canRemoveStock === false || state.bulkBusy;
      el.qtyMinusBtn.title = p.canRemoveStock === false ? "Your permission level cannot remove stock"
        : (!canQty ? "Your permission level cannot amend inventory quantities"
          : (count > 1 ? `Subtract 1 from quantity on hand for all ${count} selected products`
            : "Subtract 1 from quantity on hand for the selected product"));
    }
    if (el.bulkQtyBtn) {
      el.bulkQtyBtn.disabled = count === 0 || !canQty || state.bulkBusy;
      el.bulkQtyBtn.title = !canQty ? "Your permission level cannot amend inventory quantities"
        : (count > 1 ? `Set the same quantity on hand for all ${count} selected products`
          : "Set quantity on hand for the selected product");
    }
    if (el.bulkCatBtn) {
      el.bulkCatBtn.disabled = count === 0 || !canMeta || state.bulkBusy;
      el.bulkCatBtn.textContent = "Move to:…";
      el.bulkCatBtn.title = !canMeta ? "Admin permission required to move products between aisle databases"
        : (count ? "Move selected products to another aisle database (and optionally change discontinued status)"
          : "Select one or more products first");
    }
    if (el.moveToBulkBtn) {
      el.moveToBulkBtn.disabled = count === 0 || !canMeta || state.bulkBusy;
      el.moveToBulkBtn.title = el.bulkCatBtn ? el.bulkCatBtn.title : "";
    }
    for (const btn of [el.markDiscontinuedBtn, el.clearDiscontinuedBtn,
      el.markManualBtn, el.clearManualBtn, el.bulkMarkDiscontinuedBtn,
      el.bulkClearDiscontinuedBtn, el.bulkMarkManualBtn, el.bulkClearManualBtn]) {
      if (!btn) continue;
      btn.disabled = count === 0 || !canMeta || state.bulkBusy;
      btn.title = !canMeta ? "Your permission level cannot edit product flags"
        : (count === 0 ? "Select one or more products first" : "");
    }
    if (el.relookupBtn) {
      const show = Boolean(p.canRelookup);
      el.relookupBtn.classList.toggle("hidden", !show);
      el.relookupBtn.disabled = !show || count === 0 || state.relookupBusy;
      el.relookupBtn.textContent = state.relookupBusy ? "Re-lookup running…" : "↻ Re-lookup";
      el.relookupBtn.title = !show ? "Admin permission required for re-lookup"
        : (count ? `Re-lookup ${count} selected product${count === 1 ? "" : "s"} online (queued one at a time)` : "Select one or more products to re-lookup");
    }
    for (const btn of [el.exportSelCsvBtn, el.exportSelJsonBtn, el.exportSelCsvBulkBtn, el.exportSelJsonBulkBtn]) {
      if (!btn) continue;
      btn.disabled = count === 0 || state.bulkBusy;
      btn.title = count ? `Export ${count} selected product${count === 1 ? "" : "s"}` : "Select one or more products to export";
    }
  }

  function categoryOptionsFor(product) {
    const cats = state.categories.slice();
    if (product.category && !cats.includes(product.category)) cats.push(product.category);
    return cats;
  }

  async function applyInlineCategory(product, selectEl) {
    const p = effectivePermissions();
    const newCategory = selectEl.value;
    const oldCategory = product.category || "";
    if (newCategory === oldCategory) return;
    if (!p.canEditProductMetadata) {
      selectEl.value = oldCategory;
      notice("Your permission level cannot edit product categories.", true);
      return;
    }
    selectEl.disabled = true;
    const path = `/api/inventory/products/${encodeURIComponent(product.upc)}?db=${encodeURIComponent(product.db_slug)}`;
    const body = {
      category: newCategory, op_id: opId(), base_rev: Number(product.rev || 0),
      base_fields: { category: oldCategory },
    };
    try {
      const data = await api(path, { method: "PATCH", body });
      replaceProduct(data.product);
      cacheState(state.dbSlug);
      notice(`Category for ${product.title || product.upc}: ${data.product.category || "(none)"}` + noticesSuffix(data));
    } catch (err) {
      if (err && err.offline) {
        queueOp("PATCH", path, { category: newCategory, op_id: opId() });
        const updated = { ...product, category: newCategory, updated_at: new Date().toISOString() };
        replaceProduct(updated);
        cacheState(state.dbSlug);
        notice(`Category saved offline for ${product.title || product.upc}; will sync.`);
        return;
      }
      if (err && err.status === 409 && err.conflict) {
        const conflict = err.conflict;
        resolveConflict(conflict, {
          onForce: async (cd) => {
            const retry = await api(path, { method: "PATCH", body: {
              category: newCategory, op_id: opId(),
              base_rev: cd.conflict.current_rev, force: true,
            }});
            replaceProduct(retry.product);
            cacheState(state.dbSlug);
            notice(`Category updated (forced) for ${product.title || product.upc}: ${retry.product.category || "(none)"}`);
          },
          onKeep: async (cd) => {
            replaceProduct(cd.product);
            cacheState(state.dbSlug);
            notice(`Kept existing data for ${product.upc} — category “${cd.product.category || "(none)"}” kept.`, true);
          },
        });
        selectEl.disabled = false;
        selectEl.value = (conflict.product && conflict.product.category) || oldCategory;
        return;
      }
      selectEl.disabled = false;
      selectEl.value = oldCategory;
      notice(`Category update failed: ${err.message}`, true);
    }
  }

  function clearSelection() {
    state.selectedUpcs.clear();
    state.selectedUpc = null;
    state.selectionAnchor = null;
  }

  function pruneSelection() {
    const available = new Set(state.products.map(rowKeyFor));
    for (const upc of [...state.selectedUpcs]) {
      if (!available.has(upc)) state.selectedUpcs.delete(upc);
    }
    if (state.selectionAnchor && !available.has(state.selectionAnchor)) state.selectionAnchor = null;
    if (state.selectedUpc && !available.has(state.selectedUpc)) {
      state.selectedUpc = state.selectedUpcs.size ? [...state.selectedUpcs].pop() : null;
    }
  }

  // Clicking/tapping the main row/card bubble highlights one product only;
  // it never checks the selection checkbox. Checkboxes are the sole path for
  // multi-select bulk actions.
  function focusOnly(upc) {
    // Main-bubble click/tap: switch to individual highlight mode and clear
    // any checkbox multi-selection without touching the DOM table/rows.
    state.selectedUpcs.clear();
    state.selectionAnchor = upc || null;
    state.selectedUpc = upc || null;
    if (el.entriesBody) {
      for (const tr of el.entriesBody.querySelectorAll("tr[data-row-key]")) {
        const on = tr.dataset.rowKey === state.selectedUpc;
        tr.classList.toggle("focused", on);
        tr.classList.remove("selected");
        const cb = tr.querySelector("input.row-select");
        if (cb) {
          cb.checked = false;
          cb.indeterminate = false;
        }
      }
    }
    const allCb = el.headRow ? el.headRow.querySelector("#selectAllRows") : null;
    if (allCb) {
      allCb.checked = false;
      allCb.indeterminate = false;
    }
  }

  // Legacy programmatic highlight helper (scanner/undo flows): highlight only.
  function selectOnly(upc) {
    focusOnly(upc);
  }

  function focusRow(upc) {
    focusOnly(upc);
    if (el.entriesBody) {
      for (const tr of el.entriesBody.querySelectorAll("tr[data-row-key]")) {
        tr.classList.toggle("focused", tr.dataset.rowKey === state.selectedUpc);
      }
    }
    updateActionButtons();
  }

  function toggleSelected(upc, force) {
    if (!upc) return;
    const on = force === undefined ? !state.selectedUpcs.has(upc) : Boolean(force);
    if (on) {
      state.selectedUpcs.add(upc);
      state.selectedUpc = upc;
    } else {
      state.selectedUpcs.delete(upc);
      if (state.selectedUpc === upc) {
        state.selectedUpc = state.selectedUpcs.size ? [...state.selectedUpcs].pop() : null;
      }
    }
    state.selectionAnchor = upc;
  }

  function selectRange(rows, upc, additive) {
    if (!additive) state.selectedUpcs.clear();
    let anchorIdx = rows.findIndex((p) => rowKeyFor(p) === state.selectionAnchor);
    if (anchorIdx < 0) anchorIdx = rows.findIndex((p) => rowKeyFor(p) === upc);
    const targetIdx = rows.findIndex((p) => rowKeyFor(p) === upc);
    if (anchorIdx < 0 || targetIdx < 0) { focusOnly(upc); return; }
    const lo = Math.min(anchorIdx, targetIdx);
    const hi = Math.max(anchorIdx, targetIdx);
    for (let i = lo; i <= hi; i++) state.selectedUpcs.add(rowKeyFor(rows[i]));
    state.selectedUpc = upc;
  }

  function selectAllVisible(on) {
    const rows = state.visibleRows || [];
    if (on) {
      for (const p of rows) state.selectedUpcs.add(rowKeyFor(p));
      if (rows.length) {
        state.selectedUpc = rowKeyFor(rows[rows.length - 1]);
        if (!state.selectionAnchor) state.selectionAnchor = rowKeyFor(rows[0]);
      }
    } else {
      for (const p of rows) state.selectedUpcs.delete(rowKeyFor(p));
      if (!state.selectedUpcs.has(state.selectedUpc)) {
        state.selectedUpc = state.selectedUpcs.size ? [...state.selectedUpcs].pop() : null;
      }
    }
  }

  function selectedProducts() {
    const out = [];
    const seen = new Set();
    if (state.selectedUpcs.size) {
      for (const p of filteredProducts()) {
        const key = rowKeyFor(p);
        if (state.selectedUpcs.has(key)) { out.push(p); seen.add(key); }
      }
      for (const p of state.products) {
        const key = rowKeyFor(p);
        if (state.selectedUpcs.has(key) && !seen.has(key)) out.push(p);
      }
      return out;
    }
    if (state.selectedUpc) {
      const focused = state.products.find((p) => rowKeyFor(p) === state.selectedUpc);
      if (focused) return [focused];
    }
    return out;
  }

  function auditSets(slug) {
    const raw = (state.auditMarks && state.auditMarks[slug]) || {};
    return {
      scanned: new Set(Array.isArray(raw.scanned) ? raw.scanned : []),
      new: new Set(Array.isArray(raw.new) ? raw.new : []),
    };
  }

  function markAuditScan(slug, upc, kind = "lost", isNew = false) {
    if (!slug || !upc) return;
    const sets = auditSets(slug);
    if (kind === "product") {
      if (isNew) sets.new.add(upc);
    } else {
      sets.scanned.add(upc);
    }
    state.auditMarks = { ...(state.auditMarks || {}), [slug]: {
      scanned: [...sets.scanned], new: [...sets.new],
    } };
    writeLocal(AUDIT_MARKS_KEY, state.auditMarks);
  }

  function resetAuditMarks(slug) {
    if (state.auditMarks && state.auditMarks[slug]) {
      state.auditMarks = { ...state.auditMarks };
      delete state.auditMarks[slug];
      writeLocal(AUDIT_MARKS_KEY, state.auditMarks);
    }
  }

  function auditAnomalies(slug, products) {
    const sets = auditSets(slug);
    const rows = products || [];
    const newRows = rows.filter((p) => sets.new.has(p.upc));
    const missingRows = sets.scanned.size
      ? rows.filter((p) => !sets.scanned.has(p.upc) && !sets.new.has(p.upc))
      : [];
    return { newRows, missingRows, scannedCount: sets.scanned.size,
      newCount: sets.new.size };
  }

  function updateAuditLegend() {
    if (!el.auditLegend) return;
    const mode = state.auditMode;
    el.auditLegend.classList.toggle("hidden", !mode);
    if (!mode) return;
    if (el.auditMissingLegend) {
      el.auditMissingLegend.classList.toggle("hidden", mode !== "lost");
    }
    if (el.auditNewLegend) {
      el.auditNewLegend.classList.toggle("hidden", mode !== "product");
    }
    const an = auditAnomalies(state.dbSlug, state.products);
    if (el.auditLegendCounts) {
      if (mode === "lost") {
        el.auditLegendCounts.textContent = an.scannedCount
          ? `${an.missingRows.length} missing tag(s)`
          : "Scan items to start marking missing tags";
      } else {
        el.auditLegendCounts.textContent = an.newCount
          ? `${an.newRows.length} new item(s)`
          : "Scan unknown UPCs to add catalog items";
      }
    }
    if (el.anomaliesBtn) {
      const total = an.newRows.length + an.missingRows.length;
      el.anomaliesBtn.title = total
        ? `${total} audit anomal${total === 1 ? "y" : "ies"}: ${an.missingRows.length} missing tag(s), ${an.newRows.length} new item(s)`
        : "Show audit anomalies (missing tags and new items)";
    }
  }

  function renderAnomaliesModal() {
    if (!el.anomaliesSummary) return;
    const an = auditAnomalies(state.dbSlug, state.products);
    el.anomaliesSummary.textContent = `${state.dbSlug || "(no database)"} · ${an.missingRows.length} missing tag(s) · ${an.newRows.length} new item(s)`;
    const renderSection = (key, label, rows, rowClass, emptyText) => {
      const title = el[`anomalies${key}Title`];
      const body = el[`anomalies${key}Body`];
      const empty = el[`anomalies${key}Empty`];
      const wrap = el[`anomalies${key}Wrap`];
      if (title) title.textContent = `${label} (${rows.length})`;
      if (!body || !empty || !wrap) return;
      body.textContent = "";
      for (const p of rows) {
        const tr = document.createElement("tr");
        tr.className = rowClass;
        const vals = [p.upc, p.title || "(no title)", p.brand || "",
          p.category || "", p.size || "", String(p.quantity_on_hand ?? 0)];
        vals.forEach((val) => {
          const td = document.createElement("td");
          td.textContent = val;
          tr.appendChild(td);
        });
        body.appendChild(tr);
      }
      if (!rows.length) {
        empty.textContent = emptyText;
        empty.classList.remove("hidden");
        wrap.classList.add("hidden");
      } else {
        empty.classList.add("hidden");
        wrap.classList.remove("hidden");
      }
    };
    const missingEmpty = !an.scannedCount
      ? "No Audit lost tags scan recorded yet — turn on Audit lost tags and scan the aisle."
      : "No missing tags — every existing catalog item was scanned.";
    renderSection("Missing", "Missing tags", an.missingRows,
      "anomaly-row-missing", missingEmpty);
    renderSection("New", "New items", an.newRows,
      "anomaly-row-new",
      "No new items — turn on Audit product catalog and scan unknown UPCs.");
    if (el.anomaliesResetBtn) {
      el.anomaliesResetBtn.disabled = !(an.scannedCount || an.newCount);
    }
  }

  function openAnomaliesModal() {
    state.modal = "anomalies";
    renderAnomaliesModal();
    showModal(el.anomaliesModal);
  }

  function mobileTableMode() {
    return state.mobileView === "table" && isMobileUI();
  }

  function applyMobileView() {
    const tableMode = mobileTableMode();
    document.body.classList.toggle("mobile-table-mode", tableMode);
    if (el.mobileCardsBtn) el.mobileCardsBtn.setAttribute("aria-pressed", String(!tableMode));
    if (el.mobileTableBtn) el.mobileTableBtn.setAttribute("aria-pressed", String(tableMode));
    if (tableMode) clearSelection();
  }

  function setMobileView(view) {
    state.mobileView = view === "table" ? "table" : "cards";
    writeLocal(MOBILE_VIEW_KEY, state.mobileView);
    applyMobileView();
    updateActionButtons();
    render();
  }

  function renderTable(rows) {
    state.visibleRows = rows;
    el.entriesBody.textContent = "";
    const selSet = state.selectedUpcs;
    const tableMode = mobileTableMode();
    const allView = isAllDatabasesView();
    const marks = auditSets(state.dbSlug);
    for (const p of rows) {
      const found = p.lookup_status === "found";
      const manual = Boolean(Number(p.manually_populated || 0));
      const statusLabel = manual ? "Manual" : (found ? "Found" : "Not found");
      const key = rowKeyFor(p);
      const tr = document.createElement("tr");
      tr.dataset.upc = p.upc;
      tr.dataset.rowKey = key;
      const selected = selSet.has(key);
      const focused = state.selectedUpc === key;
      let trClass = ((manual || found) ? "level-ok" : "level-notfound")
        + (selected ? " selected" : "") + (focused ? " focused" : "");
      if (Number(p.discontinued || 0)) trClass += " discontinued-row";
      if (!allView) {
        if (state.auditMode === "product" && marks.new.has(p.upc)) {
          trClass += " audit-new-row";
        } else if (state.auditMode === "lost" && marks.scanned.size
                   && !marks.scanned.has(p.upc) && !marks.new.has(p.upc)) {
          trClass += " audit-missing-row";
        }
      }
      tr.className = trClass;
      if (!tableMode) {
        tr.addEventListener("click", (ev) => {
          if (ev.target && ev.target.closest
              && ev.target.closest("input, select, button, a, textarea")) return;
          focusRow(key);
        });
        if (!allView) {
          tr.addEventListener("dblclick", (ev) => {
            if (ev.target && ev.target.closest
                && ev.target.closest("select, input, button, a, textarea")) return;
            focusRow(key);
            editProduct(p.upc);
          });
        } else {
          tr.addEventListener("dblclick", (ev) => {
            if (ev.target && ev.target.closest
                && ev.target.closest("input, select, button, a, textarea")) return;
            focusRow(key);
            notice("All databases view is read-only — choose one database to edit this product.", true);
          });
        }
      }

      const statusTd = document.createElement("td");
      statusTd.className = "status-cell " + (manual ? "manual" : (found ? "found" : "missing"));
      if (tableMode || allView) {
        statusTd.textContent = statusLabel;
      } else {
        const statusWrap = document.createElement("span");
        statusWrap.className = "row-select-wrap";
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.className = "row-select";
        cb.checked = selected;
        cb.setAttribute("aria-label", `Select ${p.title || p.upc}`);
        cb.title = "Select for bulk actions";
        cb.addEventListener("click", (ev) => ev.stopPropagation());
        cb.addEventListener("mousedown", (ev) => ev.stopPropagation());
        cb.addEventListener("dblclick", (ev) => ev.stopPropagation());
        cb.addEventListener("change", (ev) => {
          ev.stopPropagation();
          toggleSelected(key, cb.checked);
          render();
        });
        const statusText = document.createElement("span");
        statusText.className = "status-text";
        statusText.textContent = statusLabel;
        statusWrap.append(cb, statusText);
        statusTd.appendChild(statusWrap);
      }
      const upcTd = document.createElement("td");
      upcTd.textContent = p.upc;

      const titleTd = document.createElement("td");
      if (!p.title) titleTd.className = "empty-title";
      titleTd.textContent = p.title || "(no title)";
      if (Number(p.discontinued || 0)) {
        const badge = document.createElement("span");
        badge.className = "discontinued-badge";
        badge.textContent = "Discontinued";
        badge.title = "Kept in the database; no longer carried. Uncheck in product details if available again.";
        titleTd.append(" ", badge);
      }

      const brandTd = document.createElement("td");
      brandTd.textContent = allView && isMobileUI() && !tableMode
        ? [p.brand, dbLabel(p.db_slug)].filter(Boolean).join(" · ")
        : (p.brand || "");

      const catTd = document.createElement("td");
      catTd.className = "cat-cell";
      if (tableMode || isMobileUI() || allView) {
        // Phone compact cards / read-only Table mode show the category as
        // plain text so tapping the card bubble highlights the item instead
        // of opening a category selector. Edit the category from the item
        // details pane on phones; laptops keep the inline selector.
        catTd.textContent = p.category || "";
      } else {
        const sel = document.createElement("select");
        sel.className = "inline-category";
        sel.title = p.category || "";
        sel.setAttribute("aria-label", `Category for ${p.title || p.upc}`);
        const blankOpt = document.createElement("option");
        blankOpt.value = "";
        blankOpt.textContent = "—";
        sel.appendChild(blankOpt);
        for (const c of categoryOptionsFor(p)) {
          const opt = document.createElement("option");
          opt.value = c;
          opt.textContent = c;
          sel.appendChild(opt);
        }
        sel.value = p.category || "";
        const perms = effectivePermissions();
        sel.disabled = !perms.canEditProductMetadata;
        if (sel.disabled) sel.title = "Admin permission required to edit categories";
        sel.addEventListener("click", (ev) => ev.stopPropagation());
        sel.addEventListener("mousedown", (ev) => ev.stopPropagation());
        sel.addEventListener("dblclick", (ev) => ev.stopPropagation());
        sel.addEventListener("change", (ev) => {
          ev.stopPropagation();
          applyInlineCategory(p, sel);
        });
        catTd.appendChild(sel);
      }

      const sizeTd = document.createElement("td");
      sizeTd.textContent = p.size || "";

      const srpTd = document.createElement("td");
      srpTd.className = "stock";
      srpTd.textContent = formatPrice(p.srp);

      const costTd = document.createElement("td");
      costTd.className = "stock";
      costTd.textContent = formatPrice(p.cost);

      const vendorTd = document.createElement("td");
      vendorTd.className = "vendor-col";
      vendorTd.textContent = p.vendor || "";
      if (p.vendor) vendorTd.title = p.vendor;

      const qtyTd = document.createElement("td");
      qtyTd.className = "stock";
      const qtyVal = Number(p.quantity_on_hand ?? 0);
      if (qtyVal < 0) {
        qtyTd.classList.add("stock-negative");
        qtyTd.title = "Negative quantity on hand — over-sold / bad movement";
      }
      qtyTd.textContent = String(p.quantity_on_hand ?? 0);

      const lastTd = document.createElement("td");
      lastTd.textContent = formatLogged(p.last_scanned_at);

      const dbTd = document.createElement("td");
      dbTd.className = "database-col";
      dbTd.textContent = p.db_slug ? dbLabel(p.db_slug) : "";

      const cellsByKey = {
        status: statusTd, upc: upcTd, title: titleTd, brand: brandTd,
        category: catTd, size: sizeTd, srp: srpTd, cost: costTd,
        vendor: vendorTd, stock: qtyTd, last_scanned: lastTd, database: dbTd,
      };
      for (const col of visibleOrderedColumns()) {
        const cell = cellsByKey[col.key];
        if (cell) tr.appendChild(cell);
      }
      el.entriesBody.appendChild(tr);
    }
    const allCb = el.headRow.querySelector("#selectAllRows");
    if (allCb) {
      let visibleSelected = 0;
      for (const p of rows) if (selSet.has(rowKeyFor(p))) visibleSelected++;
      allCb.checked = rows.length > 0 && visibleSelected === rows.length;
      allCb.indeterminate = visibleSelected > 0 && visibleSelected < rows.length;
      allCb.disabled = rows.length === 0 || tableMode || allView;
    }
    el.emptyState.classList.toggle("hidden", rows.length > 0);
  }

  function render() {
    document.body.classList.toggle("all-databases-view", isAllDatabasesView());
    updateHeader();
    const rows = filteredProducts();
    renderTable(rows);
    if (el.matchCount) {
      const total = state.products.length;
      el.matchCount.textContent = rows.length === total
        ? `${rows.length} shown`
        : `${rows.length} of ${total} shown`;
    }
    syncQuickFilterChips();
    updateStats();
    updateActionButtons();
    updateAuditLegend();
    if (state.authed) scheduleActivityRefresh();
  }

  async function loadState(wantedSlug) {
    const requested = wantedSlug !== undefined ? wantedSlug
      : (state.dbSlug || localStorage.getItem("inv_db_slug") || "");
    const q = requested ? `?db=${encodeURIComponent(requested)}` : "";
    try {
      const data = await api("/api/inventory/state" + q);
      state.databases = data.databases || [];
      state.categories = data.categories || [];
      state.dbSlug = data.db_slug || "";
      state.products = data.products || [];
      state.stats = data.stats || { products: 0, identified: 0, units: 0 };
      if (state.dbSlug && state.dbSlug !== ALL_DB_SLUG) {
        localStorage.setItem("inv_db_slug", state.dbSlug);
      }
      pruneSelection();
      updateDbSelect();
      applyPermissions();
      render();
      cacheState(state.dbSlug);
      setOffline(false);
      return true;
    } catch (err) {
      if (err && err.status === 403 && requested && requested !== ALL_DB_SLUG) {
        try { localStorage.removeItem("inv_db_slug"); } catch (_) {}
        return loadState("");
      }
      if (err && err.offline) {
        if (requested === ALL_DB_SLUG) {
          setOffline(true);
          notice("All databases view needs a connection — choose one database for offline backups.", true);
          return false;
        }
        setOffline(true);
        const map = readLocal(CACHE_KEY, {});
        let key = "";
        if (requested && map[requested]) key = requested;
        else if (map[state.dbSlug]) key = state.dbSlug;
        else key = Object.keys(map)[0] || "";
        const cached = key ? map[key] : null;
        if (cached) {
          state.databases = cached.databases || state.databases;
          state.categories = cached.categories || state.categories;
          state.dbSlug = cached.db_slug || key;
          state.products = cached.products || [];
          state.stats = cached.stats || { products: 0, identified: 0, units: 0 };
          if (state.dbSlug) localStorage.setItem("inv_db_slug", state.dbSlug);
          pruneSelection();
          updateDbSelect();
          render();
          notice(`Offline — showing local backup for "${state.dbSlug}".`);
          return true;
        }
        notice("Offline — no local backup for that database yet. Connect once to download it.", true);
        return false;
      }
      throw err;
    }
  }

  // -----------------------------------------------------------------------
  // Modals
  // -----------------------------------------------------------------------
  function showModal(modalEl) {
    modalEl.classList.remove("hidden");
    document.body.classList.add("modal-open");
  }

  function closeModal() {
    if (inventoryAudit) {
      clearTimeout(inventoryAudit.timer);
      inventoryAudit = null;
    }
    resetAuditKeyRun();
    for (const m of [el.productModal, el.manualAddModal, el.quickAddModal, el.newDbModal, el.manageDbModal, el.catModal, el.manageCatModal, el.bulkQtyModal, el.bulkCatModal, el.inventoryAuditModal, el.syncDataModal, el.passwordModal, el.anomaliesModal, el.undoModal, el.dqModal, el.dqPreviewModal, el.coposModal]) {
      if (m) m.classList.add("hidden");
    }
    undoBusy = false;
    state.modal = null;
    state.editing = null;
    document.body.classList.remove("modal-open");
    if (state.authed && state.queuedCurrent) scheduleQueuePoll(150);
    if (state.authed && el.scanInput) focusScanInput(20);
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
      el.undoEmpty.textContent = `No recent edits by ${undoActor || "you"} in this database.`;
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
    const slug = state.dbSlug;
    if (!slug) return;
    try {
      const data = await api(`/api/history?app=inventory&scope=${encodeURIComponent(slug)}`);
      if (state.modal !== "undo" || state.dbSlug !== slug) return;
      undoEntries = Array.isArray(data.entries) ? data.entries : [];
      undoSelectedIds = new Set();
      const user = data.user || {};
      undoActor = user.actor || user.username || "you";
      el.undoWho.textContent = `Showing the last ${data.limit || 10} edits by ${undoActor} for database "${slug}". Select one or more changes to undo.`;
      renderUndoEntries();
    } catch (err) {
      if (state.modal !== "undo") return;
      el.undoWho.textContent = `Recent edits for database "${slug}"`;
      el.undoError.textContent = (err && err.offline)
        ? "Undo history needs a connection." : (err.message || "Could not load your recent edits.");
    }
  }

  async function openUndoModal() {
    if (!state.authed) return;
    if (isAllDatabasesView()) {
      notice("Choose one database to use Undo changes.", true);
      return;
    }
    const perms = effectivePermissions();
    if (!perms.canWriteInventory) {
      notice("Your permission level cannot undo inventory changes.", true);
      return;
    }
    if (!state.dbSlug) {
      notice("Select an inventory database first.", true);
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
          const res = await api("/api/inventory/undo", {
            method: "POST",
            body: { db: slug, id: historyId, op_id: opId() },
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
        try { await loadState(slug); } catch (_) { /* undo already applied */ }
        return;
      }
      undoBusy = false;
      if (summaries.length) {
        try { await loadState(slug); } catch (_) { /* undo already applied */ }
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

  function fillCategorySelect(selectEl, category) {
    if (!selectEl) return;
    selectEl.textContent = "";
    const blank = document.createElement("option");
    blank.value = "";
    blank.textContent = "(no category)";
    selectEl.appendChild(blank);
    for (const c of state.categories) {
      const opt = document.createElement("option");
      opt.value = c;
      opt.textContent = c;
      selectEl.appendChild(opt);
    }
    if (category && !state.categories.includes(category)) {
      const opt = document.createElement("option");
      opt.value = category;
      opt.textContent = category;
      selectEl.appendChild(opt);
    }
    selectEl.value = category || "";
  }

  function categorySelectValue(category) {
    fillCategorySelect(el.pfCategory, category);
  }

  function updateStockWarning() {
    if (!el.pfStockWarning) return;
    const parse = (input) => {
      const raw = input ? String(input.value).trim() : "";
      if (raw === "") return 0;
      if (!/^-?\d+$/.test(raw)) return null;
      const n = Number(raw);
      return Number.isSafeInteger(n) && Math.abs(n) <= 100000000 ? n : null;
    };
    const shelf = parse(el.pfShelf);
    const back = parse(el.pfBack);
    const qty = parse(el.pfQuantity);
    if (shelf === null || back === null || qty === null) {
      el.pfStockWarning.textContent =
        "Shelf stock, back stock, and quantity on hand must be whole numbers.";
      el.pfStockWarning.classList.remove("hidden");
      return;
    }
    if (shelf + back !== qty) {
      el.pfStockWarning.textContent =
        `⚠ Stock needs to be rechecked: shelf stock + back stock (${shelf + back}) ` +
        `does not match quantity on hand (${qty}). Do a product recount.`;
      el.pfStockWarning.classList.remove("hidden");
    } else {
      el.pfStockWarning.textContent = "";
      el.pfStockWarning.classList.add("hidden");
    }
  }

  function updateProductModalMeta(product) {
    el.productModalMeta.textContent =
      `Lookup: ${product.lookup_status || "not_found"}` +
      (product.lookup_sources ? ` (${product.lookup_sources})` : "") +
      (Boolean(Number(product.manually_populated || 0)) ? " · manually populated" : "") +
      ` · DB: ${product.db_slug}` +
      (product.updated_by ? ` · last edited by ${product.updated_by}` : "") +
      ` · rev ${product.rev ?? 0}`;
  }

  // -----------------------------------------------------------------------
  // Data quality reports + bulk enrichment preview (web parity with desktop)
  // -----------------------------------------------------------------------
  function dqEl(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function showDqNotice(message, isError = false) {
    if (!el.dqNotice) return;
    el.dqNotice.textContent = message || "";
    el.dqNotice.className = "dq-notice" + (isError ? " error" : "");
  }

  function openDataQualityModal() {
    if (!state.authed) return;
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to use Data quality tools.", true);
      return;
    }
    dqTab = "duplicates";
    dqKeepers = {};
    dqMissingFilter = "All";
    if (el.dqSearch) el.dqSearch.value = "";
    showDqNotice("");
    state.modal = "dq";
    el.dqSummary.textContent = "Loading data quality report…";
    el.dqBody.textContent = "";
    showModal(el.dqModal);
    refreshDataQuality();
  }

  async function refreshDataQuality() {
    if (dqLoading) return;
    dqLoading = true;
    if (el.dqRefreshBtn) el.dqRefreshBtn.disabled = true;
    try {
      dqReport = await api("/api/inventory/data-quality");
    } catch (err) {
      el.dqSummary.textContent = "Could not load data quality report.";
      showDqNotice((err && err.message) || "Could not load data quality report.", true);
      dqLoading = false;
      if (el.dqRefreshBtn) el.dqRefreshBtn.disabled = false;
      return;
    }
    dqLoading = false;
    if (el.dqRefreshBtn) el.dqRefreshBtn.disabled = false;
    if (!dqReport) return;
    const s = dqReport.summary || {};
    const miss = s.missing || {};
    el.dqSummary.textContent = `${s.products || 0} products in ${s.databases || 0} databases · ` +
      `${s.duplicate_groups || 0} duplicate UPC group(s) (${s.duplicate_rows || 0} rows) · ` +
      `missing vendor ${miss.vendor || 0}, cost ${miss.cost || 0}, category ${miss.category || 0} · ` +
      `invalid GS1 ${s.invalid_gtins || 0}`;
    renderDataQuality();
  }

  function dqRowMatches(row, q) {
    if (!q) return true;
    return [row.db_label, row.upc, row.title, row.brand, row.vendor, row.category, row.size]
      .some((v) => String(v || "").toLowerCase().includes(q));
  }

  function renderDataQuality() {
    if (!dqReport) return;
    if (!el.dqBody) return;
    for (const [tab, btn] of [["duplicates", el.dqTabDuplicates], ["missing", el.dqTabMissing], ["gs1", el.dqTabGs1]]) {
      if (btn) btn.setAttribute("aria-pressed", dqTab === tab ? "true" : "false");
    }
    const s = dqReport.summary || {};
    if (el.dqTabCounts) {
      el.dqTabCounts.textContent = `${s.duplicate_groups || 0} duplicate groups · ` +
        `${(s.missing || {}).vendor || 0} missing vendor · ${(s.missing || {}).cost || 0} missing cost · ` +
        `${(s.missing || {}).category || 0} missing category · ${s.invalid_gtins || 0} invalid GS1`;
    }
    el.dqBody.textContent = "";
    if (dqTab === "missing") renderDqMissing();
    else if (dqTab === "gs1") renderDqGs1();
    else renderDqDuplicates();
  }

  function renderDqDuplicates() {
    const q = (el.dqSearch && el.dqSearch.value ? el.dqSearch.value : "").trim().toLowerCase();
    const perms = effectivePermissions();
    const canMeta = Boolean(perms.canEditProductMetadata);
    const groups = (dqReport.duplicates || []).filter((g) => {
      if (!q) return true;
      return String(g.upc || "").toLowerCase().includes(q) ||
        g.rows.some((r) => dqRowMatches(r, q));
    });
    if (!groups.length) {
      el.dqBody.appendChild(dqEl("div", "empty", q ? "No duplicate UPCs match the filter." : "No duplicate UPCs across aisle databases."));
      return;
    }
    const allDbs = (state.databases || []).slice().sort((a, b) => String(a.label || a.slug).localeCompare(String(b.label || b.slug)));
    groups.forEach((group, gi) => {
      const card = dqEl("div", "dq-group");
      const head = dqEl("div", "dq-group-head");
      head.appendChild(dqEl("strong", "", `Duplicate UPC ${group.upc}`));
      head.appendChild(dqEl("span", "hint", ` — ${group.rows.length} rows across ${group.databases.join(", ")}`));
      const fillBtn = dqEl("button", "btn", "Fill blank fields from keeper…");
      fillBtn.type = "button";
      fillBtn.dataset.dqFillGroup = group.upc;
      fillBtn.disabled = !canMeta;
      fillBtn.title = canMeta ? "Preview filling empty fields on the other duplicate rows from the chosen keeper" : "Admin permission required";
      head.appendChild(fillBtn);
      card.appendChild(head);
      const wrap = dqEl("div", "dq-table-wrap");
      const table = dqEl("table", "dq-table");
      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      for (const h of ["Keeper", "Database", "Product", "Qty", "Vendor", "Cost", "Category", "Actions"]) {
        hr.appendChild(dqEl("th", "", h));
      }
      thead.appendChild(hr);
      table.appendChild(thead);
      const tbody = document.createElement("tbody");
      const keeper = dqKeepers[group.upc] || group.keeper_slug || group.rows[0].db_slug;
      group.rows.forEach((row) => {
        if (q && !dqRowMatches(row, q) && !String(group.upc || "").toLowerCase().includes(q)) return;
        const tr = document.createElement("tr");
        const keeperTd = dqEl("td", "dq-keeper-cell");
        const radio = document.createElement("input");
        radio.type = "radio";
        radio.name = `dqkeep-${gi}`;
        radio.value = row.db_slug;
        radio.checked = row.db_slug === keeper;
        radio.dataset.dqKeeper = group.upc;
        radio.title = "Choose this row as the keeper source";
        keeperTd.appendChild(radio);
        keeperTd.appendChild(dqEl("span", "", row.db_slug === keeper ? " ★ keeper" : ""));
        tr.appendChild(keeperTd);
        tr.appendChild(dqEl("td", "", row.db_label || row.db_slug));
        tr.appendChild(dqEl("td", "", row.title || "(no title)"));
        tr.appendChild(dqEl("td", "", String(row.quantity_on_hand ?? 0)));
        tr.appendChild(dqEl("td", "", row.vendor || ""));
        tr.appendChild(dqEl("td", "", row.cost === null || row.cost === undefined ? "" : String(row.cost)));
        tr.appendChild(dqEl("td", "", row.category || ""));
        const act = dqEl("td", "dq-row-actions");
        const openBtn = dqEl("button", "btn tiny", "Open");
        openBtn.type = "button";
        openBtn.dataset.dqOpen = "1";
        openBtn.dataset.dqDb = row.db_slug;
        openBtn.dataset.dqUpc = row.upc;
        act.appendChild(openBtn);
        const destinations = allDbs.filter((d) => d.slug !== row.db_slug);
        const selects = destinationSelect(row.upc, group, row.db_slug, destinations);
        if (selects) act.appendChild(selects);
        const moveBtn = dqEl("button", "btn tiny", "Move");
        moveBtn.type = "button";
        moveBtn.dataset.dqMove = "1";
        moveBtn.dataset.dqDb = row.db_slug;
        moveBtn.dataset.dqUpc = row.upc;
        moveBtn.dataset.dqRev = String(row.rev || 0);
        moveBtn.disabled = !canMeta || !selects || !selects.dataset.hasDest;
        moveBtn.title = canMeta ? "Move this duplicate row to another aisle database" : "Admin permission required";
        act.appendChild(moveBtn);
        const removeBtn = dqEl("button", "btn tiny danger", "Remove…");
        removeBtn.type = "button";
        removeBtn.dataset.dqRemove = "1";
        removeBtn.dataset.dqDb = row.db_slug;
        removeBtn.dataset.dqUpc = row.upc;
        removeBtn.dataset.dqRev = String(row.rev || 0);
        removeBtn.dataset.dqLabel = row.db_label || row.db_slug;
        removeBtn.dataset.dqTitle = row.title || "";
        removeBtn.disabled = !perms.canDeleteInventory;
        removeBtn.title = perms.canDeleteInventory
          ? "Explicitly remove this duplicate row (asks for confirmation; recorded in Undo history)"
          : "Admin permission required to delete products";
        act.appendChild(removeBtn);
        tr.appendChild(act);
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      wrap.appendChild(table);
      card.appendChild(wrap);
      el.dqBody.appendChild(card);
    });
  }

  function destinationSelect(upc, group, fromSlug, destinations) {
    const avail = destinations.filter((d) => !group.rows.some((r) => r.db_slug === d.slug));
    const sel = document.createElement("select");
    sel.className = "dq-move-select";
    sel.title = avail.length ? "Destination aisle database" : "No other aisle without this UPC";
    if (!avail.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "No other aisle";
      sel.appendChild(opt);
      sel.disabled = true;
      sel.dataset.hasDest = "";
      return sel;
    }
    for (const d of destinations) {
      const opt = document.createElement("option");
      opt.value = d.slug;
      const hasDup = group.rows.some((r) => r.db_slug === d.slug);
      opt.textContent = `${d.label || d.slug}${hasDup ? " (has same UPC)" : ""}`;
      opt.disabled = hasDup;
      sel.appendChild(opt);
    }
    const firstOk = avail[0];
    sel.value = firstOk.slug;
    sel.dataset.hasDest = "1";
    return sel;
  }

  function dqMissingEntries() {
    const fields = dqMissingFilter === "All" ? DQ_MISSING : [dqMissingFilter];
    const map = new Map();
    for (const f of fields) {
      for (const row of ((dqReport.missing || {})[f] || [])) {
        const key = `${row.db_slug}::${row.upc}`;
        if (!map.has(key)) map.set(key, { key, row, missing: new Set() });
        map.get(key).missing.add(f);
      }
    }
    const q = (el.dqSearch && el.dqSearch.value ? el.dqSearch.value : "").trim().toLowerCase();
    return [...map.values()]
      .filter((e) => !q || dqRowMatches(e.row, q))
      .sort((a, b) => (String(a.row.db_label).toLowerCase().localeCompare(String(b.row.db_label).toLowerCase()))
        || String(a.row.upc).localeCompare(String(b.row.upc)));
  }

  function renderDqMissing() {
    const perms = effectivePermissions();
    const canMeta = Boolean(perms.canEditProductMetadata);
    const top = dqEl("div", "dq-toolbar dq-missing-toolbar");
    const label = dqEl("label", "", "Missing field: ");
    const sel = document.createElement("select");
    sel.dataset.dqMissingFilter = "1";
    for (const f of ["All", ...DQ_MISSING]) {
      const opt = document.createElement("option");
      opt.value = f;
      opt.textContent = f === "All" ? "All (vendor, cost, category)" : DQ_LABELS[f] || f;
      sel.appendChild(opt);
    }
    sel.value = dqMissingFilter;
    label.appendChild(sel);
    top.appendChild(label);
    const bulkBtn = dqEl("button", "btn", "Bulk enrich selected…");
    bulkBtn.type = "button";
    bulkBtn.dataset.dqMissingBulk = "1";
    bulkBtn.disabled = !canMeta;
    bulkBtn.title = canMeta ? "Preview filling empty fields on checked rows" : "Admin permission required";
    top.appendChild(bulkBtn);
    top.appendChild(dqEl("span", "hint", "Enrichment previews only fill empty fields — existing values are never overwritten."));
    el.dqBody.appendChild(top);
    const entries = dqMissingEntries();
    if (!entries.length) {
      el.dqBody.appendChild(dqEl("div", "empty", "No missing vendor/cost/category rows match the filter."));
      return;
    }
    const wrap = dqEl("div", "dq-table-wrap");
    const table = dqEl("table", "dq-table");
    const thead = document.createElement("thead");
    const hr = document.createElement("tr");
    const allTh = document.createElement("th");
    const allCb = document.createElement("input");
    allCb.type = "checkbox";
    allCb.dataset.dqMissingAll = "1";
    allCb.title = "Select all visible rows";
    allTh.appendChild(allCb);
    hr.appendChild(allTh);
    for (const h of ["Database", "UPC", "Product", "Missing", "Vendor", "Cost", "Category", "Qty", "Open"]) {
      hr.appendChild(dqEl("th", "", h));
    }
    thead.appendChild(hr);
    table.appendChild(thead);
    const tbody = document.createElement("tbody");
    for (const entry of entries) {
      const row = entry.row;
      const tr = document.createElement("tr");
      const cbTd = document.createElement("td");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "dq-missing-check";
      cb.dataset.key = entry.key;
      cbTd.appendChild(cb);
      tr.appendChild(cbTd);
      tr.appendChild(dqEl("td", "", row.db_label || row.db_slug));
      tr.appendChild(dqEl("td", "", row.upc));
      tr.appendChild(dqEl("td", "", row.title || "(no title)"));
      tr.appendChild(dqEl("td", "", [...entry.missing].map((f) => DQ_LABELS[f] || f).join(", ")));
      tr.appendChild(dqEl("td", "", row.vendor || ""));
      tr.appendChild(dqEl("td", "", row.cost === null || row.cost === undefined ? "" : String(row.cost)));
      tr.appendChild(dqEl("td", "", row.category || ""));
      tr.appendChild(dqEl("td", "", String(row.quantity_on_hand ?? 0)));
      const openTd = dqEl("td");
      const openBtn = dqEl("button", "btn tiny", "Open");
      openBtn.type = "button";
      openBtn.dataset.dqOpen = "1";
      openBtn.dataset.dqDb = row.db_slug;
      openBtn.dataset.dqUpc = row.upc;
      openTd.appendChild(openBtn);
      tr.appendChild(openTd);
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    wrap.appendChild(table);
    el.dqBody.appendChild(wrap);
  }

  function renderDqGs1() {
    const q = (el.dqSearch && el.dqSearch.value ? el.dqSearch.value : "").trim().toLowerCase();
    const rows = (dqReport.invalid_gtins || []).filter((r) => !q || dqRowMatches(r, q));
    el.dqBody.appendChild(dqEl("p", "hint",
      "GS1 check digit / length validation — reported only; scans and imports are not blocked. Open a product to correct its code manually."));
    if (!rows.length) {
      el.dqBody.appendChild(dqEl("div", "empty", "No invalid GS1 codes match the filter."));
      return;
    }
    const wrap = dqEl("div", "dq-table-wrap");
    const table = dqEl("table", "dq-table");
    const thead = document.createElement("thead");
    const hr = document.createElement("tr");
    for (const h of ["Database", "UPC / PLU", "Product", "Issue", "Expected", "Open"]) {
      hr.appendChild(dqEl("th", "", h));
    }
    thead.appendChild(hr);
    table.appendChild(thead);
    const tbody = document.createElement("tbody");
    for (const rec of rows) {
      const tr = document.createElement("tr");
      tr.appendChild(dqEl("td", "", rec.db_label || rec.db_slug));
      tr.appendChild(dqEl("td", "", rec.upc));
      tr.appendChild(dqEl("td", "", rec.title || "(no title)"));
      tr.appendChild(dqEl("td", "", (rec.gs1 && rec.gs1.reason) || ""));
      const expTd = dqEl("td", "", rec.gs1 && rec.gs1.expected !== null && rec.gs1.expected !== undefined ? String(rec.gs1.expected) : "");
      tr.appendChild(expTd);
      const openTd = dqEl("td");
      const openBtn = dqEl("button", "btn tiny", "Open");
      openBtn.type = "button";
      openBtn.dataset.dqOpen = "1";
      openBtn.dataset.dqDb = rec.db_slug;
      openBtn.dataset.dqUpc = rec.upc;
      openTd.appendChild(openBtn);
      tr.appendChild(openTd);
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    wrap.appendChild(table);
    el.dqBody.appendChild(wrap);
  }

  async function onDqBodyClick(ev) {
    const btn = ev.target && ev.target.closest ? ev.target.closest("button") : null;
    if (!btn) return;
    if (btn.dataset.dqTab) {
      dqTab = btn.dataset.dqTab;
      renderDataQuality();
      return;
    }
    if (btn.dataset.dqOpen) {
      ev.preventDefault();
      dqOpenProduct(btn.dataset.dqDb, btn.dataset.dqUpc);
      return;
    }
    if (btn.dataset.dqFillGroup) {
      const group = (dqReport.duplicates || []).find((g) => g.upc === btn.dataset.dqFillGroup);
      if (!group) return;
      const perms = effectivePermissions();
      if (!perms.canEditProductMetadata) {
        showDqNotice("Admin permission is required for bulk enrichment.", true);
        return;
      }
      const card = btn.closest(".dq-group");
      const checkedRadio = card ? card.querySelector("input[data-dq-keeper]:checked") : null;
      const keeper = (checkedRadio && checkedRadio.value) || dqKeepers[group.upc] || group.rows[0].db_slug;
      const targets = group.rows.filter((r) => r.db_slug !== keeper)
        .map((r) => ({ db_slug: r.db_slug, upc: r.upc }));
      if (!targets.length) {
        showDqNotice("Choose a keeper and make sure there is a non-keeper duplicate row to fill.", true);
        return;
      }
      openDqPreview({ source: "cross-aisle", fields: DQ_FIELDS.slice(), targets, sourceSlug: keeper });
      return;
    }
    if (btn.dataset.dqMove) {
      const tr = btn.closest("tr");
      const sel = tr ? tr.querySelector("select.dq-move-select") : null;
      const toDb = sel ? sel.value : "";
      if (!toDb) {
        showDqNotice("No destination aisle database without this UPC is available.", true);
        return;
      }
      const fromDb = btn.dataset.dqDb;
      const upc = btn.dataset.dqUpc;
      btn.disabled = true;
      try {
        await api(`/api/inventory/products/${encodeURIComponent(upc)}/move?db=${encodeURIComponent(fromDb)}`, {
          method: "POST",
          body: {
            from_db: fromDb, to_db: toDb, base_rev: Number(btn.dataset.dqRev || 0), op_id: opId(),
          },
        });
        const destLabel = (state.databases.find((d) => d.slug === toDb) || {}).label || toDb;
        showDqNotice(`Moved ${upc} to aisle database "${destLabel}".`);
        await refreshDataQuality();
        if (!isAllDatabasesView() && (state.dbSlug === fromDb || state.dbSlug === toDb)) {
          try { await loadState(state.dbSlug); } catch (_) { /* report refreshed */ }
        }
      } catch (err) {
        showDqNotice(`Move failed: ${(err && err.message) || "unknown error"}`, true);
        btn.disabled = false;
      }
      return;
    }
    if (btn.dataset.dqRemove) {
      const perms = effectivePermissions();
      if (!perms.canDeleteInventory) {
        showDqNotice("Admin permission is required to remove duplicate products.", true);
        return;
      }
      const dbSlug = btn.dataset.dqDb;
      const upc = btn.dataset.dqUpc;
      const title = btn.dataset.dqTitle || "";
      const label = btn.dataset.dqLabel || dbSlug;
      if (!window.confirm(`Remove duplicate ${upc}${title ? ` (${title})` : ""} from database "${label}"?\n\nThis is recorded in Undo history and never removes the other duplicate rows.`)) return;
      btn.disabled = true;
      try {
        await api(`/api/inventory/products/${encodeURIComponent(upc)}?db=${encodeURIComponent(dbSlug)}`, {
          method: "DELETE",
          body: { db: dbSlug, op_id: opId(), base_rev: Number(btn.dataset.dqRev || 0) },
        });
        showDqNotice(`Removed duplicate ${upc} from "${label}".`);
        await refreshDataQuality();
        if (!isAllDatabasesView() && state.dbSlug === dbSlug) {
          try { await loadState(state.dbSlug); } catch (_) { /* report refreshed */ }
        }
      } catch (err) {
        showDqNotice(`Remove failed: ${(err && err.message) || "unknown error"}`, true);
        btn.disabled = false;
      }
      return;
    }
    if (btn.dataset.dqMissingBulk) {
      const perms = effectivePermissions();
      if (!perms.canEditProductMetadata) {
        showDqNotice("Admin permission is required for bulk enrichment.", true);
        return;
      }
      const entries = dqMissingEntries();
      const checkedKeys = new Set([...el.dqBody.querySelectorAll("input.dq-missing-check:checked")].map((cb) => cb.dataset.key));
      const chosen = entries.filter((e) => checkedKeys.has(e.key));
      if (!chosen.length) {
        showDqNotice("Check one or more missing-field rows first.", true);
        return;
      }
      const fields = new Set();
      for (const e of chosen) for (const f of e.missing) fields.add(f);
      const ordered = DQ_FIELDS.filter((f) => fields.has(f));
      openDqPreview({
        source: "cross-aisle",
        fields: ordered.length ? ordered : DQ_MISSING.slice(),
        targets: chosen.map((e) => ({ db_slug: e.row.db_slug, upc: e.row.upc })),
        sourceSlug: null,
      });
    }
  }

  function onDqBodyChange(ev) {
    const t = ev.target;
    if (!t) return;
    if (t.matches && t.matches("[data-dq-missing-filter]")) {
      dqMissingFilter = t.value;
      renderDataQuality();
      return;
    }
    if (t.matches && t.matches("input[data-dq-missing-all]")) {
      for (const cb of el.dqBody.querySelectorAll("input.dq-missing-check")) cb.checked = t.checked;
      return;
    }
    if (t.matches && t.matches("input[data-dq-keeper]")) {
      dqKeepers[t.dataset.dqKeeper] = t.value;
      renderDataQuality();
    }
  }

  async function dqOpenProduct(dbSlug, upc) {
    if (!dbSlug || !upc) return;
    closeModal();
    try {
      if (state.dbSlug !== dbSlug) {
        const ok = await loadState(dbSlug);
        if (!ok) return;
        updateDbSelect();
        applyPermissions();
        render();
      }
      if (isAllDatabasesView()) {
        notice("Choose a specific database to open a product.", true);
        return;
      }
      const product = state.products.find((p) => p.upc === upc);
      if (!product) {
        notice(`Product ${upc} was not found in database "${dbSlug}".`, true);
        return;
      }
      selectOnly(rowKeyFor(product));
      render();
      openProductModal(product);
    } catch (err) {
      notice(`Could not open product ${upc}: ${(err && err.message) || "unknown error"}`, true);
    }
  }

  function closeDqPreview() {
    if (el.dqPreviewModal) el.dqPreviewModal.classList.add("hidden");
    if (el.dqModal && !el.dqModal.classList.contains("hidden")) {
      state.modal = "dq";
    } else {
      state.modal = null;
      document.body.classList.remove("modal-open");
    }
  }

  function openDqPreview(opts = {}) {
    const perms = effectivePermissions();
    if (!perms.canEditProductMetadata) {
      showDqNotice("Admin permission is required for bulk enrichment.", true);
      return;
    }
    dqPreview = {
      proposals: [],
      selected: new Set(),
      targets: Array.isArray(opts.targets) && opts.targets.length ? opts.targets : null,
      sourceSlug: opts.sourceSlug || null,
    };
    const source = opts.source || "cross-aisle";
    const fields = Array.isArray(opts.fields) && opts.fields.length ? opts.fields : DQ_MISSING.slice();
    el.dqPreviewSource.value = source;
    el.dqPreviewFields.textContent = "";
    for (const f of DQ_FIELDS) {
      const label = document.createElement("label");
      label.className = "dq-pick";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "dq-field-pick";
      cb.value = f;
      cb.checked = fields.includes(f);
      label.appendChild(cb);
      label.appendChild(document.createTextNode(` ${DQ_LABELS[f] || f}`));
      el.dqPreviewFields.appendChild(label);
    }
    el.dqPreviewScopes.textContent = "";
    const scopeTitle = dqEl("span", "hint", "Database scope (targets):");
    el.dqPreviewScopes.appendChild(scopeTitle);
    const dbs = (state.databases || []).slice().sort((a, b) => String(a.label || a.slug).localeCompare(String(b.label || b.slug)));
    const targetDbs = dqPreview.targets ? new Set(dqPreview.targets.map((t) => t.db_slug)) : null;
    for (const d of dbs) {
      const label = document.createElement("label");
      label.className = "dq-pick";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "dq-scope-pick";
      cb.value = d.slug;
      cb.checked = targetDbs ? targetDbs.has(d.slug) : true;
      label.appendChild(cb);
      label.appendChild(document.createTextNode(` ${d.label || d.slug}`));
      el.dqPreviewScopes.appendChild(label);
    }
    if (dqPreview.sourceSlug) {
      const keeperLabel = (state.databases.find((d) => d.slug === dqPreview.sourceSlug) || {}).label || dqPreview.sourceSlug;
      el.dqPreviewNotice.textContent = `Keeper source: ${keeperLabel} (cross-aisle preview fills empty fields on the other rows).`;
    } else {
      el.dqPreviewNotice.textContent = "";
    }
    el.dqPreviewBody.textContent = "";
    el.dqPreviewApplyBtn.disabled = true;
    el.dqPreviewApplyBtn.textContent = "Apply selected (0)";
    state.modal = "dqPreview";
    showModal(el.dqPreviewModal);
    runDqPreview();
  }

  async function runDqPreview() {
    const perms = effectivePermissions();
    if (!perms.canEditProductMetadata) {
      el.dqPreviewNotice.textContent = "Admin permission is required for bulk enrichment.";
      return;
    }
    const source = el.dqPreviewSource.value === "external" ? "external" : "cross-aisle";
    const fields = [...el.dqPreviewFields.querySelectorAll("input.dq-field-pick:checked")].map((cb) => cb.value);
    if (!fields.length) {
      el.dqPreviewNotice.textContent = "Choose at least one field to fill before previewing.";
      return;
    }
    const scopes = [...el.dqPreviewScopes.querySelectorAll("input.dq-scope-pick:checked")].map((cb) => cb.value);
    if (!scopes.length) {
      el.dqPreviewNotice.textContent = "Check at least one target database in the scope.";
      return;
    }
    let targets = dqPreview.targets ? dqPreview.targets.filter((t) => scopes.includes(t.db_slug)) : null;
    if (dqPreview.targets && !targets.length) {
      dqPreview.proposals = [];
      dqPreview.selected = new Set();
      el.dqPreviewBody.textContent = "";
      updateDqPreviewApply();
      el.dqPreviewNotice.textContent = "No selected target rows are inside the checked database scope.";
      return;
    }
    const body = { source, fields, db_slugs: scopes };
    if (targets) body.targets = targets;
    if (source === "cross-aisle" && dqPreview.sourceSlug) body.source_slug = dqPreview.sourceSlug;
    el.dqPreviewRunBtn.disabled = true;
    el.dqPreviewApplyBtn.disabled = true;
    el.dqPreviewNotice.textContent = source === "external"
      ? "Looking up target UPCs online — this may take a moment…" : "Building cross-aisle preview…";
    let data;
    try {
      data = await api("/api/inventory/enrich/preview", { method: "POST", body });
    } catch (err) {
      el.dqPreviewNotice.textContent = `Preview failed: ${(err && err.message) || "unknown error"}`;
      el.dqPreviewRunBtn.disabled = false;
      updateDqPreviewApply();
      return;
    }
    el.dqPreviewRunBtn.disabled = false;
    dqPreview.proposals = data.proposals || [];
    dqPreview.selected = new Set(dqPreview.proposals.map((_, i) => i));
    el.dqPreviewBody.textContent = "";
    if (!dqPreview.proposals.length) {
      el.dqPreviewBody.appendChild(dqEl("tr")).appendChild(dqEl("td", "empty",
        "No empty selected fields can be filled from this source/scope."));
      el.dqPreviewBody.lastChild.firstChild.colSpan = 6;
      updateDqPreviewApply();
      let note = "No proposals to apply — existing values are kept.";
      if (data.truncated) note += " External lookup was limited to the first 50 UPCs; narrow the scope/targets for more.";
      if ((data.errors || []).length) note += ` ${data.errors.length} lookup error(s).`;
      el.dqPreviewNotice.textContent = note;
      return;
    }
    dqPreview.proposals.forEach((prop, idx) => {
      const tr = document.createElement("tr");
      const cbTd = document.createElement("td");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "dq-p-select";
      cb.dataset.index = String(idx);
      cb.checked = true;
      cbTd.appendChild(cb);
      tr.appendChild(cbTd);
      tr.appendChild(dqEl("td", "", prop.db_label || prop.db_slug));
      tr.appendChild(dqEl("td", "", prop.upc));
      tr.appendChild(dqEl("td", "", prop.title || "(no title)"));
      const fillTd = dqEl("td", "dq-fills");
      for (const ch of (prop.changes || [])) {
        fillTd.appendChild(dqEl("div", "", `${ch.label || ch.field}: ${ch.after}`));
      }
      tr.appendChild(fillTd);
      tr.appendChild(dqEl("td", "", prop.source || ""));
      el.dqPreviewBody.appendChild(tr);
    });
    updateDqPreviewApply();
    let note = `${dqPreview.proposals.length} proposal(s) previewed — nothing has been written yet.`;
    if (data.truncated) note += " External lookup limited to the first 50 UPCs; narrow the scope/targets for more.";
    if ((data.errors || []).length) note += ` ${data.errors.length} lookup error(s).`;
    el.dqPreviewNotice.textContent = note;
  }

  function updateDqPreviewApply() {
    if (!el.dqPreviewApplyBtn) return;
    const count = dqPreview.selected.size;
    el.dqPreviewApplyBtn.disabled = count === 0;
    el.dqPreviewApplyBtn.textContent = `Apply selected (${count})`;
  }

  function dqPreviewSelectAll() {
    dqPreview.selected = new Set(dqPreview.proposals.map((_, i) => i));
    for (const cb of el.dqPreviewBody.querySelectorAll("input.dq-p-select")) cb.checked = true;
    updateDqPreviewApply();
  }

  function dqPreviewClear() {
    dqPreview.selected = new Set();
    for (const cb of el.dqPreviewBody.querySelectorAll("input.dq-p-select")) cb.checked = false;
    updateDqPreviewApply();
  }

  async function applyDqPreview() {
    const perms = effectivePermissions();
    if (!perms.canEditProductMetadata) {
      el.dqPreviewNotice.textContent = "Admin permission is required for bulk enrichment.";
      return;
    }
    const idxs = [...dqPreview.selected].sort((a, b) => a - b);
    if (!idxs.length) return;
    el.dqPreviewApplyBtn.disabled = true;
    el.dqPreviewRunBtn.disabled = true;
    el.dqPreviewNotice.textContent = "Applying selected enrichment proposals…";
    let applied = 0, skipped = 0, failed = 0, conflicts = 0;
    const errors = [];
    const touchedDbs = new Set();
    for (const idx of idxs) {
      const prop = dqPreview.proposals[idx];
      if (!prop) continue;
      const baseFields = {};
      for (const key of Object.keys(prop.fields || {})) {
        baseFields[key] = (key === "srp" || key === "cost") ? null : "";
      }
      const path = `/api/inventory/products/${encodeURIComponent(prop.upc)}?db=${encodeURIComponent(prop.db_slug)}`;
      try {
        await api(path, {
          method: "PATCH",
          body: {
            ...prop.fields,
            db: prop.db_slug,
            base_rev: Number(prop.rev || 0),
            base_fields: baseFields,
            op_id: opId(),
          },
        });
        applied += 1;
        touchedDbs.add(prop.db_slug);
      } catch (err) {
        if (err && err.offline) {
          failed += 1;
          errors.push(`${prop.upc}: offline — enrichment needs a connection`);
          break;
        }
        if (err && err.status === 409) {
          conflicts += 1;
          skipped += 1;
          errors.push(`${prop.upc}: kept existing data (${err.message || "field changed elsewhere"})`);
          continue;
        }
        failed += 1;
        errors.push(`${prop.upc}: ${(err && err.message) || "unknown error"}`);
      }
    }
    el.dqPreviewRunBtn.disabled = false;
    const msg = `Applied ${applied} row(s); skipped ${skipped}` +
      (conflicts ? ` (${conflicts} changed elsewhere — existing values kept)` : "") +
      `; failed ${failed}` + (errors.length ? ` — ${errors.slice(0, 3).join("; ")}` : "");
    el.dqPreviewNotice.textContent = msg;
    showDqNotice(msg, failed > 0);
    dqPreview.proposals = [];
    dqPreview.selected = new Set();
    el.dqPreviewBody.textContent = "";
    updateDqPreviewApply();
    try { await refreshDataQuality(); } catch (_) { /* report may be mid-render */ }
    if (!isAllDatabasesView() && state.dbSlug && touchedDbs.has(state.dbSlug)) {
      try { await loadState(state.dbSlug); } catch (_) { /* state refresh failed */ }
    }
  }

  function openProductModal(product) {
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to edit this product.", true);
      return;
    }
    const perms = effectivePermissions();
    if (!(perms.canEditProductMetadata || perms.canAmendInventory)) {
      notice("Your permission level cannot edit products.", true);
      return;
    }
    const canStock = perms.canEditProductMetadata || perms.canAmendInventory;
    state.modal = "product";
    state.editing = product;
    el.productModalTitle.textContent = perms.canEditProductMetadata ? "Product details" : "Amend stock";
    el.productModalUpc.textContent = `UPC/EAN  ${product.upc}`;
    updateProductModalMeta(product);
    for (const [key, id] of FORM_FIELDS) el[id].value = product[key] || "";
    el.pfSrp.value = product.srp === null || product.srp === undefined ? "" : String(product.srp);
    el.pfCost.value = product.cost === null || product.cost === undefined ? "" : String(product.cost);
    el.pfShelf.value = String(product.shelf_stock ?? 0);
    el.pfBack.value = String(product.back_stock ?? 0);
    el.pfQuantity.value = String(product.quantity_on_hand ?? 0);
    el.pfDiscontinued.checked = Boolean(Number(product.discontinued || 0));
    el.pfManuallyPopulated.checked = Boolean(Number(product.manually_populated || 0));
    categorySelectValue(product.category || "");
    for (const id of METADATA_FIELD_IDS) el[id].disabled = !perms.canEditProductMetadata;
    el.pfShelf.disabled = !canStock;
    el.pfBack.disabled = !canStock;
    el.pfQuantity.disabled = !canStock;
    el.pfRelookupBtn.classList.toggle("hidden", !perms.canRelookup);
    const canSave = perms.canEditProductMetadata || perms.canAmendInventory;
    el.pfSaveBtn.disabled = !canSave;
    if (el.pfSaveCloseBtn) el.pfSaveCloseBtn.disabled = !canSave;
    el.pfError.textContent = "";
    updateStockWarning();
    showModal(el.productModal);
    setTimeout(() => (perms.canEditProductMetadata ? el.pfTitle : el.pfQuantity).focus(), 30);
  }

  function editProduct(upc) {
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to edit this product.", true);
      return;
    }
    const product = state.products.find((p) => p.upc === upc);
    if (product) openProductModal(product);
  }

  function editSelected() {
    const selected = selectedProducts();
    if (selected.length !== 1) {
      notice(selected.length > 1
        ? "Select a single product to edit."
        : "Select a product first (or double-click a row).", true);
      return;
    }
    state.selectedUpc = rowKeyFor(selected[0]);
    editProduct(selected[0].upc);
  }

  function replaceProductInState(updated) {
    if (!updated) return;
    const idx = state.products.findIndex((p) => p.upc === updated.upc);
    if (idx >= 0) state.products[idx] = updated;
    else if (updated.db_slug === state.dbSlug) state.products.unshift(updated);
  }

  function replaceProduct(updated) {
    if (!updated) return;
    replaceProductInState(updated);
    recomputeStats();
    render();
  }

  function normFormValue(key, value) {
    if (PRICE_FIELDS.has(key)) {
      if (value === null || value === undefined) return null;
      const s = String(value).trim();
      if (s === "") return null;
      const n = Number(s);
      return Number.isFinite(n) ? Math.round(n * 1e6) / 1e6 : s;
    }
    if (STOCK_FIELDS.has(key)) {
      const raw = String(value ?? "").trim();
      if (raw === "") return 0;
      const n = Number(raw);
      return Number.isFinite(n) ? Math.trunc(n) : raw;
    }
    if (FLAG_FIELDS.has(key)) {
      const s = String(value ?? "").trim().toLowerCase();
      return (value === true || s === "1" || s === "true" || s === "yes" || s === "on") ? 1 : 0;
    }
    return String(value ?? "").trim();
  }

  function sameFormValue(key, a, b) {
    const x = normFormValue(key, a);
    const y = normFormValue(key, b);
    if (FLAG_FIELDS.has(key) || PRICE_FIELDS.has(key) || STOCK_FIELDS.has(key)) {
      if (x === null || y === null) return x === y;
      if (typeof x === "number" && typeof y === "number") return Math.abs(x - y) < 1e-9;
      return x === y;
    }
    return String(x) === String(y);
  }

  async function submitProductForm(ev, closeAfter = true) {
    if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
    if (isAllDatabasesView()) { notice("All databases view is read-only.", true); return; }
    const product = state.editing;
    if (!product) return;
    const perms = effectivePermissions();
    if (!(perms.canEditProductMetadata || perms.canAmendInventory)) {
      el.pfError.textContent = "Your permission level cannot edit products.";
      return;
    }
    // Build the desired values, then send only the fields the user actually
    // changed together with their baseline values (per-field concurrency).
    const desired = {};
    if (perms.canEditProductMetadata) {
      for (const [key, id] of FORM_FIELDS) desired[key] = el[id].value;
      desired.category = el.pfCategory.value;
      desired.discontinued = el.pfDiscontinued.checked ? 1 : 0;
      desired.manually_populated = el.pfManuallyPopulated.checked ? 1 : 0;
      for (const [key, inputEl, label] of [["srp", el.pfSrp, "SRP"], ["cost", el.pfCost, "Cost"]]) {
        const raw = inputEl.value.trim();
        if (raw === "") {
          desired[key] = null;
        } else {
          const n = Number(raw);
          if (!Number.isFinite(n)) {
            el.pfError.textContent = `${label} must be a number.`;
            return;
          }
          if (n < 0) {
            el.pfError.textContent = `${label} cannot be negative.`;
            return;
          }
          desired[key] = n;
        }
      }
    }
    if (perms.canAmendInventory || perms.canEditProductMetadata) {
      for (const [key, inputEl, label] of [
        ["shelf_stock", el.pfShelf, "Shelf stock"],
        ["back_stock", el.pfBack, "Back stock"],
        ["quantity_on_hand", el.pfQuantity, "Quantity on hand"],
      ]) {
        let raw = inputEl.value.trim();
        if (raw === "" && key !== "quantity_on_hand") raw = "0";
        if (!/^-?\d+$/.test(raw)) {
          el.pfError.textContent = `${label} must be a whole number.`;
          return;
        }
        const n = Number(raw);
        if (!Number.isSafeInteger(n) || Math.abs(n) > 100000000) {
          el.pfError.textContent = `${label} is out of range.`;
          return;
        }
        desired[key] = n;
      }
    }
    const changedKeys = Object.keys(desired).filter((k) => !sameFormValue(k, desired[k], product[k]));
    if (!changedKeys.length) {
      if (closeAfter) closeModal();
      notice("No changes to save.");
      return;
    }
    const baseFields = {};
    const body = { op_id: opId(), base_rev: Number(product.rev || 0), base_fields: baseFields };
    for (const k of changedKeys) {
      body[k] = desired[k];
      baseFields[k] = product[k] === undefined
        ? (PRICE_FIELDS.has(k) ? null : (STOCK_FIELDS.has(k) || FLAG_FIELDS.has(k) ? 0 : ""))
        : product[k];
    }
    const path = `/api/inventory/products/${encodeURIComponent(product.upc)}?db=${encodeURIComponent(product.db_slug)}`;
    const applySaved = (data, message) => {
      replaceProduct(data.product);
      cacheState(state.dbSlug);
      state.editing = data.product;
      updateProductModalMeta(data.product);
      if (closeAfter) closeModal();
      else el.pfError.textContent = "";
      const defMsg = `Saved ${data.product.title || data.product.upc} (qty ${data.product.quantity_on_hand})` +
        (data.product.updated_by ? ` by ${data.product.updated_by}.` : ".");
      notice(message || (defMsg + noticesSuffix(data)));
    };
    const setSaving = (busy) => {
      el.pfSaveBtn.disabled = busy;
      if (el.pfSaveCloseBtn) el.pfSaveCloseBtn.disabled = busy;
    };
    setSaving(true);
    try {
      const data = await api(path, { method: "PATCH", body });
      applySaved(data);
    } catch (err) {
      if (err && err.offline) {
        const offlineBody = { ...body, op_id: opId() };
        delete offlineBody.base_rev;
        delete offlineBody.base_fields;
        delete offlineBody.force;
        queueOp("PATCH", path, offlineBody);
        const updated = { ...product };
        for (const k of changedKeys) updated[k] = desired[k];
        updated.updated_at = new Date().toISOString();
        replaceProduct(updated);
        state.editing = updated;
        updateProductModalMeta(updated);
        if (closeAfter) closeModal();
        else el.pfError.textContent = "";
        cacheState(state.dbSlug);
        notice("Saved offline — product update queued for sync.");
        return;
      }
      if (err && err.status === 409 && err.conflict) {
        const conflict = err.conflict;
        resolveConflict(conflict, {
          onForce: async (cd) => {
            const retryBody = {
              ...body, op_id: opId(),
              base_rev: Number((cd.product && cd.product.rev) || cd.conflict.current_rev || 0),
              force: true,
            };
            const retry = await api(path, { method: "PATCH", body: retryBody });
            applySaved(retry);
          },
          onKeep: async (cd) => {
            const conflicts = Array.isArray(cd.conflicts) ? cd.conflicts : [];
            const conflicted = new Set(conflicts.map((c) => c.field));
            const safeKeys = changedKeys.filter((k) => !conflicted.has(k));
            const keptLabels = conflicts.length
              ? conflicts.map((c) => c.label || c.field).join(", ") : "this item";
            if (!safeKeys.length) {
              replaceProduct(cd.product);
              cacheState(state.dbSlug);
              state.editing = cd.product;
              updateProductModalMeta(cd.product);
              if (closeAfter) closeModal();
              notice(`Kept existing ${keptLabels} for ${product.upc} (changed by ${cd.conflict.updated_by || "another device"}).`, true);
              return;
            }
            const safeBody = {
              op_id: opId(),
              base_rev: Number((cd.product && cd.product.rev) || cd.conflict.current_rev || 0),
              base_fields: {},
            };
            for (const k of safeKeys) {
              safeBody[k] = body[k];
              safeBody.base_fields[k] = baseFields[k];
            }
            const retry = await api(path, { method: "PATCH", body: safeBody });
            applySaved(retry, `Saved other changes for ${retry.product.upc}; kept existing ${keptLabels}.` + noticesSuffix(retry));
          },
        });
        return;
      }
      el.pfError.textContent = err.message || "Could not save the product.";
    } finally {
      setSaving(false);
    }
  }

  async function relookupOne(product) {
    const data = await api("/api/inventory/relookup", {
      method: "POST",
      body: { db: product.db_slug, upc: product.upc, op_id: opId() },
    });
    replaceProduct(data.product);
    return data;
  }

  async function relookupCurrent() {
    const product = state.editing;
    if (!product) return;
    const perms = effectivePermissions();
    if (!perms.canRelookup) {
      el.pfError.textContent = "Admin permission required for re-lookup.";
      return;
    }
    el.pfError.textContent = "";
    el.pfRelookupBtn.disabled = true;
    try {
      const data = await relookupOne(product);
      const updated = data.product;
      for (const [key, id] of FORM_FIELDS) el[id].value = updated[key] || "";
      el.pfSrp.value = updated.srp === null || updated.srp === undefined ? "" : String(updated.srp);
      el.pfCost.value = updated.cost === null || updated.cost === undefined ? "" : String(updated.cost);
      el.pfShelf.value = String(updated.shelf_stock ?? 0);
      el.pfBack.value = String(updated.back_stock ?? 0);
      el.pfQuantity.value = String(updated.quantity_on_hand ?? 0);
      el.pfDiscontinued.checked = Boolean(Number(updated.discontinued || 0));
      el.pfManuallyPopulated.checked = Boolean(Number(updated.manually_populated || 0));
      categorySelectValue(updated.category || "");
      updateStockWarning();
      el.productModalMeta.textContent =
        `Lookup: ${updated.lookup_status || "not_found"}` +
        (updated.lookup_sources ? ` (${updated.lookup_sources})` : "") +
        (Boolean(Number(updated.manually_populated || 0)) ? " · manually populated" : "") +
        ` · DB: ${updated.db_slug}`;
      el.productModalTitle.textContent = "Product details";
      state.editing = updated;
      if (data.lookup && data.lookup.found) notice(`Re-lookup found via ${data.lookup.source}.`);
      else if (data.lookup && data.lookup.had_error) el.pfError.textContent = "Lookup services unavailable — kept existing data.";
      else el.pfError.textContent = "No online match found — kept existing data.";
    } catch (err) {
      el.pfError.textContent = (err && err.offline) ? "Re-lookup needs a connection." : (err.message || "Re-lookup failed.");
    } finally {
      el.pfRelookupBtn.disabled = false;
    }
  }

  async function relookupSelected() {
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to re-lookup.", true);
      return;
    }
    const perms = effectivePermissions();
    if (!perms.canRelookup) {
      notice("Admin permission required for re-lookup.", true);
      return;
    }
    const products = selectedProducts();
    if (!products.length) {
      notice("Select at least one product to re-lookup.", true);
      return;
    }
    if (state.relookupBusy) return;
    state.relookupBusy = true;
    updateActionButtons();
    let found = 0, noMatch = 0, errors = 0, done = 0, offlineStopped = false;
    try {
      for (const product of products) {
        notice(`Re-looking up ${done + 1}/${products.length}: ${product.upc}…`);
        try {
          const data = await relookupOne(product);
          if (data.lookup && data.lookup.found) found++;
          else if (data.lookup && data.lookup.had_error) errors++;
          else noMatch++;
        } catch (err) {
          errors++;
          if (err && err.offline) {
            offlineStopped = true;
            notice(`Re-lookup needs a connection — stopped after ${done} of ${products.length}.`, true);
            break;
          }
        }
        done++;
      }
    } finally {
      state.relookupBusy = false;
    }
    updateActionButtons();
    if (!offlineStopped) {
      notice(`Re-lookup finished: ${found} found, ${noMatch} no match, ${errors} error${errors === 1 ? "" : "s"} (${products.length} selected).`);
    }
  }

  async function deleteSelected() {
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to delete products.", true);
      return;
    }
    const perms = effectivePermissions();
    if (!perms.canDeleteInventory) {
      notice("Admin permission is required to delete products.", true);
      return;
    }
    const products = selectedProducts();
    if (!products.length) {
      notice("Select a product to delete.", true);
      return;
    }
    const labelFor = (p) => `${p.title || "(no title)"} — UPC ${p.upc} (qty ${p.quantity_on_hand})`;
    if (products.length === 1) {
      const p = products[0];
      if (!window.confirm(`Delete this product from "${state.dbSlug}"?\n\n${labelFor(p)}`)) return;
      const path = `/api/inventory/products/${encodeURIComponent(p.upc)}?db=${encodeURIComponent(state.dbSlug)}`;
      const body = { db: state.dbSlug, op_id: opId(), base_rev: Number(p.rev || 0) };
      const applyDeleted = () => {
        state.products = state.products.filter((x) => x.upc !== p.upc);
        state.selectedUpcs.delete(p.upc);
        if (state.selectedUpc === p.upc) {
          state.selectedUpc = state.selectedUpcs.size ? [...state.selectedUpcs].pop() : null;
        }
        if (state.selectionAnchor === p.upc) {
          state.selectionAnchor = state.selectedUpcs.size ? [...state.selectedUpcs][0] : null;
        }
        recomputeStats();
        render();
        cacheState(state.dbSlug);
        notice(`Deleted ${p.title || p.upc} from ${state.dbSlug}.`);
      };
      try {
        await api(path, { method: "DELETE", body });
        applyDeleted();
      } catch (err) {
        if (err && err.offline) {
          queueOp("DELETE", path, { db: state.dbSlug, op_id: opId() });
          applyDeleted();
          notice(`Deleted ${p.title || p.upc} offline — will sync.`);
          return;
        }
        if (err && err.status === 409 && err.conflict) {
          const conflict = err.conflict;
          resolveConflict(conflict, {
            onForce: async (cd) => {
              await api(path, { method: "DELETE", body: {
                db: state.dbSlug, op_id: opId(),
                base_rev: Number(cd.conflict.current_rev || 0), force: true,
              }});
              applyDeleted();
            },
            onKeep: async (cd) => {
              replaceProduct(cd.product);
              cacheState(state.dbSlug);
              notice(`Delete cancelled — kept data edited by ${cd.conflict.updated_by || "another device"}.`, true);
            },
          });
          return;
        }
        notice(`Delete failed: ${err.message}`, true);
      }
      return;
    }
    const preview = products.slice(0, 6).map(labelFor).join("\n") +
      (products.length > 6 ? `\n…and ${products.length - 6} more` : "");
    if (!window.confirm(`Delete ${products.length} selected products from "${state.dbSlug}"?\n\n${preview}`)) return;
    let deleted = 0, failed = 0, offlineStopped = false;
    for (const p of products) {
      const path = `/api/inventory/products/${encodeURIComponent(p.upc)}?db=${encodeURIComponent(state.dbSlug)}`;
      const body = { db: state.dbSlug, op_id: opId(), base_rev: Number(p.rev || 0) };
      try {
        await api(path, { method: "DELETE", body });
      } catch (err) {
        if (err && err.offline) {
          queueOp("DELETE", path, { db: state.dbSlug, op_id: opId() });
          offlineStopped = true;
        } else if (err && err.status === 409 && err.conflict) {
          notice(`Bulk delete stopped at ${p.upc}: ${err.message || "changed elsewhere"}.`, true);
          failed++;
          break;
        } else {
          notice(`Delete failed for ${p.upc}: ${err.message}`, true);
          failed++;
          continue;
        }
      }
      state.products = state.products.filter((x) => x.upc !== p.upc);
      state.selectedUpcs.delete(p.upc);
      deleted++;
      if (offlineStopped) break;
      if (deleted % 10 === 0) notice(`Deleting selected products… ${deleted}/${products.length}`);
    }
    state.selectedUpc = state.selectedUpcs.size ? [...state.selectedUpcs].pop() : null;
    state.selectionAnchor = state.selectedUpcs.size ? [...state.selectedUpcs][0] : null;
    recomputeStats();
    render();
    cacheState(state.dbSlug);
    if (offlineStopped) {
      notice(`Deleted ${deleted} offline — remaining selected products were not deleted because the connection dropped.`, true);
    } else {
      notice(`Deleted ${deleted} of ${products.length} selected products${failed ? ` (${failed} failed)` : ""}.`);
    }
  }

  // -----------------------------------------------------------------------
  // Bulk quantity / category / discontinued operations
  // -----------------------------------------------------------------------
  function closeOpenMenus() {
    document.querySelectorAll("details.menu-btn[open], details.menu-sub[open]").forEach((d) => {
      d.open = false;
    });
  }

  function syncBulkCategoryControls() {
    const cats = Array.from(new Set(state.categories || [])).sort((a, b) => a.localeCompare(b));
    const sig = JSON.stringify(cats);
    if (bulkCategorySig !== sig) {
      if (el.bulkCategorySelect) {
        el.bulkCategorySelect.textContent = "";
        const mixed = document.createElement("option");
        mixed.value = "__mixed__";
        mixed.textContent = "—";
        mixed.disabled = true;
        el.bulkCategorySelect.appendChild(mixed);
        const blank = document.createElement("option");
        blank.value = "";
        blank.textContent = "(no category)";
        el.bulkCategorySelect.appendChild(blank);
        for (const c of cats) {
          const opt = document.createElement("option");
          opt.value = c;
          opt.textContent = c;
          el.bulkCategorySelect.appendChild(opt);
        }
      }
      if (el.bulkCategoryList) {
        el.bulkCategoryList.textContent = "";
        const mk = (value, label) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "btn menu-item";
          btn.dataset.category = value;
          btn.textContent = label;
          el.bulkCategoryList.appendChild(btn);
        };
        mk("", "(no category)");
        for (const c of cats) mk(c, c);
      }
      bulkCategorySig = sig;
    }
    const allView = isAllDatabasesView();
    const perms = effectivePermissions();
    const canMeta = allView ? false : Boolean(perms.canEditProductMetadata);
    const products = allView ? [] : selectedProducts();
    const count = products.length;
    if (el.bulkCategorySelect) {
      const values = [...new Set(products.map((p) => String(p.category || "")))];
      const value = count === 0 ? "__mixed__" : (values.length === 1 ? values[0] : "__mixed__");
      if (value && value !== "__mixed__"
          && ![...el.bulkCategorySelect.options].some((o) => o.value === value)) {
        const opt = document.createElement("option");
        opt.value = value;
        opt.textContent = value;
        el.bulkCategorySelect.appendChild(opt);
      }
      el.bulkCategorySelect.value = value;
      el.bulkCategorySelect.disabled = allView || count === 0 || !canMeta || state.bulkBusy;
      el.bulkCategorySelect.title = allView
        ? "All databases view is read-only — choose one database to change categories"
        : (!canMeta ? "Admin permission required to change product categories"
          : (!count ? "Select one or more products first" : "Set the category for all selected products"));
    }
    if (el.bulkCategoryList) {
      for (const btn of el.bulkCategoryList.querySelectorAll("button[data-category]")) {
        btn.disabled = allView || count === 0 || !canMeta || state.bulkBusy;
        btn.title = allView ? "All databases view is read-only — choose one database to change categories"
          : (!canMeta ? "Admin permission required to change product categories"
            : (count ? `Set category for ${count} selected product${count === 1 ? "" : "s"}` : "Select one or more products first"));
      }
    }
  }

  async function setSelectedCategory(rawCategory) {
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to change categories.", true);
      return;
    }
    const perms = effectivePermissions();
    if (!perms.canEditProductMetadata) {
      notice("Admin permission required to change product categories.", true);
      return;
    }
    if (state.bulkBusy) return;
    const target = String(rawCategory || "").trim();
    if (target && !state.categories.includes(target)) {
      notice("Choose a category from the preset list.", true);
      return;
    }
    const products = selectedProducts();
    if (!products.length) {
      notice("Select at least one product first.", true);
      return;
    }
    const changes = products.filter((p) => String(p.category || "") !== target);
    if (!changes.length) {
      notice(`No category changes (${products.length} selected product(s) already set).`);
      return;
    }
    state.bulkBusy = true;
    updateActionButtons();
    let updated = 0, failed = 0, offlineQueued = 0;
    try {
      for (const p of changes) {
        const oldCategory = p.category || "";
        const path = `/api/inventory/products/${encodeURIComponent(p.upc)}?db=${encodeURIComponent(p.db_slug || state.dbSlug)}`;
        const body = {
          category: target, op_id: opId(), base_rev: Number(p.rev || 0),
          base_fields: { category: oldCategory },
        };
        try {
          const data = await api(path, { method: "PATCH", body });
          replaceProductInState(data.product);
          updated += 1;
        } catch (err) {
          if (err && err.offline) {
            queueOp("PATCH", path, { category: target, op_id: opId() });
            replaceProductInState({
              ...p, category: target, updated_at: new Date().toISOString(),
            });
            updated += 1;
            offlineQueued += 1;
            continue;
          }
          if (err && err.status === 409 && err.conflict) {
            notice(`Bulk category change stopped at ${p.upc}: ${err.message || "changed elsewhere"}.`, true);
            failed += 1;
            break;
          }
          notice(`Category update failed for ${p.upc}: ${err.message}`, true);
          failed += 1;
        }
        if ((updated + failed) > 0 && (updated + failed) % 10 === 0) {
          notice(`Updating categories… ${updated + failed}/${changes.length}`);
        }
      }
    } finally {
      state.bulkBusy = false;
    }
    recomputeStats();
    render();
    cacheState(state.dbSlug);
    updateActionButtons();
    if (updated) {
      let msg = `Updated category to "${target || "(no category)"}" for ${updated} selected product(s)`;
      if (failed) msg += ` (${failed} failed)`;
      notice(msg + ".");
    }
    if (offlineQueued) {
      notice(`Updated ${offlineQueued} product(s) offline — queued for sync.`);
    }
  }

  async function runBulkFlagChange(field, value, label) {
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to edit product flags.", true);
      return;
    }
    const perms = effectivePermissions();
    if (!perms.canEditProductMetadata) {
      notice("Admin permission required to edit product flags.", true);
      return;
    }
    if (state.bulkBusy) return;
    const products = selectedProducts();
    if (!products.length) {
      notice("Select at least one product first.", true);
      return;
    }
    const target = value ? 1 : 0;
    const changes = products.filter((p) => Number(p[field] || 0) !== target);
    if (!changes.length) {
      notice(`No changes — ${products.length} selected product(s) already ${target ? "marked" : "cleared"} ${label}.`);
      return;
    }
    state.bulkBusy = true;
    updateActionButtons();
    let updated = 0, failed = 0, offlineQueued = 0;
    try {
      for (const p of changes) {
        const oldValue = Number(p[field] || 0) ? 1 : 0;
        const path = `/api/inventory/products/${encodeURIComponent(p.upc)}?db=${encodeURIComponent(p.db_slug || state.dbSlug)}`;
        const body = {
          [field]: target, op_id: opId(), base_rev: Number(p.rev || 0),
          base_fields: { [field]: oldValue },
        };
        try {
          const data = await api(path, { method: "PATCH", body });
          replaceProductInState(data.product);
          updated += 1;
        } catch (err) {
          if (err && err.offline) {
            queueOp("PATCH", path, { [field]: target, op_id: opId() });
            replaceProductInState({
              ...p, [field]: target, updated_at: new Date().toISOString(),
            });
            updated += 1;
            offlineQueued += 1;
            continue;
          }
          if (err && err.status === 409 && err.conflict) {
            notice(`Bulk ${label} change stopped at ${p.upc}: ${err.message || "changed elsewhere"}.`, true);
            failed += 1;
            break;
          }
          notice(`Failed to update ${label} for ${p.upc}: ${err.message}`, true);
          failed += 1;
        }
        if ((updated + failed) > 0 && (updated + failed) % 10 === 0) {
          notice(`Updating ${label}… ${updated + failed}/${changes.length}`);
        }
      }
    } finally {
      state.bulkBusy = false;
    }
    recomputeStats();
    render();
    cacheState(state.dbSlug);
    updateActionButtons();
    if (updated) {
      let msg = target
        ? `Marked ${updated} selected product(s) ${label}`
        : `Cleared ${label} flag for ${updated} selected product(s)`;
      if (failed) msg += ` (${failed} failed)`;
      notice(msg + ".");
    }
    if (offlineQueued) {
      notice(`Updated ${offlineQueued} product(s) offline — queued for sync.`);
    }
  }

  function openManualAddModal(prefillUpc = "") {
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to add products.", true);
      return;
    }
    const perms = effectivePermissions();
    if (!perms.canWriteInventory || perms.canCreateProducts === false) {
      notice("Your role cannot add products.", true);
      return;
    }
    state.modal = "manualAdd";
    el.maError.textContent = "";
    el.maUpc.value = String(prefillUpc || (el.scanInput ? el.scanInput.value : "")).trim();
    el.maTitle.value = "";
    el.maBrand.value = "";
    el.maVendor.value = "";
    el.maSize.value = "";
    el.maSrp.value = "";
    el.maCost.value = "";
    el.maShelf.value = "";
    el.maBack.value = "";
    el.maQuantity.value = "0";
    el.maDescription.value = "";
    el.maDiscontinued.checked = false;
    el.maManuallyPopulated.checked = false;
    fillCategorySelect(el.maCategory, "");
    showModal(el.manualAddModal);
    setTimeout(() => el.maUpc.focus(), 30);
  }

  async function submitManualAdd(ev) {
    if (ev) ev.preventDefault();
    if (isAllDatabasesView()) {
      el.maError.textContent = "All databases view is read-only — choose one database to add products.";
      return;
    }
    const perms = effectivePermissions();
    if (!perms.canWriteInventory) {
      el.maError.textContent = "Your role cannot add products.";
      return;
    }
    const upc = String(el.maUpc.value || "").trim();
    if (!upc) {
      el.maError.textContent = "Enter a UPC/EAN first.";
      return;
    }
    if (!/^\d{4,24}$/.test(upc)) {
      el.maError.textContent = "UPC/EAN must be 4-24 digits.";
      return;
    }
    if (state.products.some((p) => p.upc === upc)) {
      el.maError.textContent = `UPC ${upc} is already in '${dbLabel(state.dbSlug)}'.`;
      return;
    }
    const parsePrice = (raw, name) => {
      const s = String(raw || "").trim();
      if (s === "") return { value: null };
      if (!/^-?\d+(?:[.,]\d+)?$/.test(s)) {
        return { error: `${name} must be a number (or left blank).` };
      }
      const n = Number(s.replace(",", "."));
      if (!Number.isFinite(n)) return { error: `${name} must be a number (or left blank).` };
      if (n < 0) return { error: `${name} cannot be negative.` };
      return { value: Math.round(n * 1e6) / 1e6 };
    };
    const parseStock = (raw, name, blankValue) => {
      const s = String(raw || "").trim();
      if (s === "") return { value: blankValue };
      if (!/^-?\d+$/.test(s)) return { error: `${name} must be a whole number.` };
      const n = Number(s);
      if (!Number.isSafeInteger(n) || n < -100000000 || n > 100000000) {
        return { error: `${name} is out of range.` };
      }
      return { value: n };
    };
    const srp = parsePrice(el.maSrp.value, "SRP");
    if (srp.error) { el.maError.textContent = srp.error; return; }
    const cost = parsePrice(el.maCost.value, "Cost");
    if (cost.error) { el.maError.textContent = cost.error; return; }
    const qty = parseStock(el.maQuantity.value, "Quantity on hand", 0);
    if (qty.error) { el.maError.textContent = qty.error; return; }
    const shelf = parseStock(el.maShelf.value, "Shelf stock", null);
    if (shelf.error) { el.maError.textContent = shelf.error; return; }
    const back = parseStock(el.maBack.value, "Back stock", null);
    if (back.error) { el.maError.textContent = back.error; return; }
    el.maError.textContent = "";
    el.maSave.disabled = true;
    const body = {
      db: state.dbSlug, upc,
      title: String(el.maTitle.value || "").trim(),
      brand: String(el.maBrand.value || "").trim(),
      vendor: String(el.maVendor.value || "").trim(),
      category: String(el.maCategory.value || ""),
      size: String(el.maSize.value || "").trim(),
      description: String(el.maDescription.value || "").trim(),
      srp: srp.value, cost: cost.value,
      quantity_on_hand: qty.value,
      shelf_stock: shelf.value,
      back_stock: back.value,
      discontinued: el.maDiscontinued.checked ? 1 : 0,
      manually_populated: el.maManuallyPopulated.checked ? 1 : 0,
      op_id: opId(),
    };
    try {
      const data = await api("/api/inventory/products", { method: "POST", body });
      if (!data || !data.product) throw new Error("Product was not returned.");
      closeModal();
      upsertLocalProduct(data.product, true);
      notice(`Added product ${upc} manually in ${dbLabel(state.dbSlug)} (qty ${data.product.quantity_on_hand ?? qty.value}).`);
      if (el.scanInput) el.scanInput.value = "";
    } catch (err) {
      el.maError.textContent = err && err.offline
        ? "Adding a product manually needs a connection."
        : (err.message || "Could not add product.");
    } finally {
      el.maSave.disabled = false;
    }
  }

  async function runBulkQuantityChange(products, targetQtyFor, label) {
    state.bulkBusy = true;
    updateActionButtons();
    let updated = 0, skipped = 0, failed = 0, offlineQueued = 0;
    try {
      for (let i = 0; i < products.length; i += 1) {
        const p = products[i];
        const oldQty = Number(p.quantity_on_hand || 0);
        const oldShelf = Number(p.shelf_stock || 0);
        const oldBack = Number(p.back_stock || 0);
        const newQty = Number(targetQtyFor(p, oldQty) || 0);
        let newBack;
        let newShelf;
        if (newQty < 0) {
          newBack = 0;
          newShelf = newQty;
        } else {
          newBack = Math.min(Math.max(0, oldBack), newQty);
          newShelf = newQty - newBack;
        }
        if (newQty === oldQty && newShelf === oldShelf && newBack === oldBack) {
          skipped += 1;
          continue;
        }
        const path = `/api/inventory/products/${encodeURIComponent(p.upc)}?db=${encodeURIComponent(p.db_slug || state.dbSlug)}`;
        const body = {
          quantity_on_hand: newQty, shelf_stock: newShelf, back_stock: newBack,
          op_id: opId(), base_rev: Number(p.rev || 0),
          base_fields: {
            quantity_on_hand: oldQty, shelf_stock: oldShelf, back_stock: oldBack,
          },
        };
        try {
          const data = await api(path, { method: "PATCH", body });
          replaceProductInState(data.product);
          updated += 1;
        } catch (err) {
          if (err && err.offline) {
            queueOp("PATCH", path, {
              quantity_on_hand: newQty, shelf_stock: newShelf, back_stock: newBack,
              op_id: opId(),
            });
            replaceProductInState({
              ...p, quantity_on_hand: newQty, shelf_stock: newShelf,
              back_stock: newBack, updated_at: new Date().toISOString(),
            });
            updated += 1;
            offlineQueued += 1;
            continue;
          }
          if (err && err.status === 409 && err.conflict) {
            notice(`Bulk quantity change stopped at ${p.upc}: ${err.message || "changed elsewhere"}.`, true);
            failed += 1;
            break;
          }
          notice(`Quantity update failed for ${p.upc}: ${err.message}`, true);
          failed += 1;
        }
        if ((updated + failed) > 0 && (updated + failed) % 10 === 0) {
          notice(`Updating quantities… ${updated + failed}/${products.length}`);
        }
      }
    } finally {
      state.bulkBusy = false;
    }
    recomputeStats();
    render();
    cacheState(state.dbSlug);
    updateActionButtons();
    if (updated) {
      let msg = `Updated quantity (${label}) for ${updated} selected product(s)`;
      if (failed) msg += ` (${failed} failed)`;
      msg += ".";
      notice(msg);
    } else if (!failed && skipped) {
      notice(`No quantity changes (${skipped} already at ${label}).`);
    }
    if (offlineQueued) {
      notice(`Updated ${offlineQueued} product(s) offline — queued for sync.`);
    }
  }

  async function adjustSelectedQty(delta) {
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to amend quantities.", true);
      return;
    }
    const perms = effectivePermissions();
    if (!perms.canAmendInventory) {
      notice("Your permission level cannot amend inventory quantities.", true);
      return;
    }
    if (state.bulkBusy) return;
    const products = selectedProducts();
    if (!products.length) {
      notice("Select at least one product first.", true);
      return;
    }
    await runBulkQuantityChange(products, (_p, oldQty) => oldQty + delta,
      delta > 0 ? "+1" : "−1");
  }

  function openBulkQtyModal() {
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to amend quantities.", true);
      return;
    }
    const perms = effectivePermissions();
    if (!perms.canAmendInventory) {
      notice("Your permission level cannot amend inventory quantities.", true);
      return;
    }
    if (state.bulkBusy) return;
    const products = selectedProducts();
    if (!products.length) {
      notice("Select at least one product first.", true);
      return;
    }
    const current = products.map((p) => Number(p.quantity_on_hand || 0));
    const unique = [...new Set(current)];
    const initial = unique.length === 1 ? unique[0] : 0;
    const preview = products.slice(0, 6)
      .map((p) => `${p.upc} ${p.title || "(no title)"} (qty ${p.quantity_on_hand ?? 0})`)
      .join("\n") + (products.length > 6 ? `\n…and ${products.length - 6} more` : "");
    el.bulkQtyInfo.textContent = `Set quantity on hand for ${products.length} selected product(s):`;
    el.bulkQtyInput.value = String(initial);
    el.bulkQtyInput.min = String(-100000000);
    el.bulkQtyInput.max = String(100000000);
    el.bulkQtyInput.title = preview;
    el.bulkQtyError.textContent = "";
    showModal(el.bulkQtyModal);
    el.bulkQtyInput.focus();
    if (el.bulkQtyInput.select) el.bulkQtyInput.select();
  }

  async function applyBulkQuantity() {
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to amend quantities.", true);
      return;
    }
    const perms = effectivePermissions();
    if (!perms.canAmendInventory) {
      el.bulkQtyError.textContent = "Your permission level cannot amend inventory quantities.";
      return;
    }
    if (state.bulkBusy) return;
    const products = selectedProducts();
    if (!products.length) {
      el.bulkQtyError.textContent = "Select at least one product first.";
      return;
    }
    const raw = String(el.bulkQtyInput.value || "").trim();
    if (!/^-?\d+$/.test(raw)) {
      el.bulkQtyError.textContent = "Quantity on hand must be a whole number.";
      return;
    }
    const qty = Number(raw);
    if (!Number.isSafeInteger(qty) || qty < -100000000 || qty > 100000000) {
      el.bulkQtyError.textContent = "Quantity on hand must be a whole number from -100,000,000 to 100,000,000.";
      return;
    }
    const noun = products.length === 1 ? "product" : "products";
    const preview = products.slice(0, 6)
      .map((p) => `${p.upc} ${p.title || "(no title)"} — ${p.quantity_on_hand ?? 0} → ${qty}`)
      .join("\n") + (products.length > 6 ? `\n…and ${products.length - 6} more` : "");
    if (!window.confirm(
      `Are you sure you want to change the quantity on hand to ${qty} for ${products.length} selected ${noun}?\n\n` +
      "This overwrites each selected product's current quantity on hand; back stock is kept up to the new quantity and the rest goes to shelf stock." +
      (preview ? `\n\n${preview}` : ""))) {
      return;
    }
    el.bulkQtyError.textContent = "";
    closeModal();
    await runBulkQuantityChange(products, () => qty, String(qty));
  }

  function moveDestinationOptions() {
    return state.databases
      .filter((d) => d.slug && d.slug !== state.dbSlug)
      .slice()
      .sort((a, b) => String(a.label || a.slug).localeCompare(String(b.label || b.slug)));
  }

  function openBulkCatModal() {
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to move products.", true);
      return;
    }
    const perms = effectivePermissions();
    if (!perms.canEditProductMetadata) {
      notice("Admin permission is required to move products between aisle databases.", true);
      return;
    }
    if (state.bulkBusy) return;
    const products = selectedProducts();
    if (!products.length) {
      notice("Select at least one product first.", true);
      return;
    }
    const destinations = moveDestinationOptions();
    if (!destinations.length) {
      notice("Create another aisle database first (Manage databases…) — there is nowhere to move these products yet.", true);
      return;
    }
    el.bulkCatSelect.textContent = "";
    for (const d of destinations) {
      const opt = document.createElement("option");
      opt.value = d.slug;
      const countText = d.count === undefined || d.count === null
        ? "" : ` (${d.count} ${Number(d.count) === 1 ? "item" : "items"})`;
      opt.textContent = `${d.label || d.slug}${countText}`;
      el.bulkCatSelect.appendChild(opt);
    }
    el.bulkCatSelect.value = destinations[0].slug;
    el.bulkCatDiscSelect.value = "keep";
    const currentLabel = (state.databases.find((d) => d.slug === state.dbSlug) || {}).label || state.dbSlug;
    const preview = products.slice(0, 6).map((p) => `${p.title || p.upc} (qty ${p.quantity_on_hand})`)
      .join(", ") + (products.length > 6 ? ` …and ${products.length - 6} more` : "");
    el.bulkCatInfo.textContent = `Move ${products.length} selected product(s) from "${currentLabel}" to another aisle database: ${preview}`;
    el.bulkCatError.textContent = "";
    state.modal = "bulkCat";
    showModal(el.bulkCatModal);
  }

  async function applyBulkCategory() {
    const perms = effectivePermissions();
    if (!perms.canEditProductMetadata) {
      el.bulkCatError.textContent = "Admin permission is required to move products between aisle databases.";
      return;
    }
    if (state.bulkBusy) return;
    const products = selectedProducts();
    if (!products.length) {
      el.bulkCatError.textContent = "Select at least one product first.";
      return;
    }
    const toDb = el.bulkCatSelect.value;
    const destinations = moveDestinationOptions();
    const dest = destinations.find((d) => d.slug === toDb);
    if (!dest) {
      el.bulkCatError.textContent = "Choose a destination aisle database from the list.";
      return;
    }
    const discMode = el.bulkCatDiscSelect.value;
    const discValue = discMode === "keep" ? null : Number(discMode);
    const changes = products.filter((p) =>
      (p.db_slug || state.dbSlug) !== toDb ||
      (discValue !== null && Number(p.discontinued || 0) !== discValue));
    if (!changes.length) {
      closeModal();
      notice("No changes to apply.");
      return;
    }
    el.bulkCatError.textContent = "";
    closeModal();
    state.bulkBusy = true;
    updateActionButtons();
    let updated = 0, failed = 0, offlineQueued = 0;
    try {
      for (let i = 0; i < changes.length; i += 1) {
        const p = changes[i];
        const fromDb = p.db_slug || state.dbSlug;
        const path = `/api/inventory/products/${encodeURIComponent(p.upc)}/move`;
        const body = { from_db: fromDb, to_db: toDb, op_id: opId(), base_rev: Number(p.rev || 0) };
        if (discValue !== null && Number(p.discontinued || 0) !== discValue) {
          body.discontinued = discValue;
        }
        const trackMoved = (fromDb, p) => {
          const qty = Math.max(0, Number(p.quantity_on_hand || 0));
          const fromRec = state.databases.find((d) => d.slug === fromDb);
          if (fromRec) {
            if (fromRec.count !== undefined) fromRec.count = Math.max(0, Number(fromRec.count || 0) - 1);
            if (fromRec.units !== undefined) fromRec.units = Math.max(0, Number(fromRec.units || 0) - qty);
          }
          if (dest) {
            if (dest.count !== undefined) dest.count = Number(dest.count || 0) + 1;
            if (dest.units !== undefined) dest.units = Number(dest.units || 0) + qty;
          }
        };
        try {
          await api(path, { method: "POST", body });
          state.selectedUpcs.delete(p.upc);
          if (state.selectedUpc === p.upc) {
            state.selectedUpc = state.selectedUpcs.size ? [...state.selectedUpcs].pop() : null;
          }
          state.products = state.products.filter((x) => x.upc !== p.upc);
          trackMoved(fromDb, p);
          updated += 1;
        } catch (err) {
          if (err && err.offline) {
            const offlineBody = { from_db: fromDb, to_db: toDb };
            if (discValue !== null) offlineBody.discontinued = discValue;
            queueOp("POST", path, offlineBody);
            state.selectedUpcs.delete(p.upc);
            if (state.selectedUpc === p.upc) {
              state.selectedUpc = state.selectedUpcs.size ? [...state.selectedUpcs].pop() : null;
            }
            state.products = state.products.filter((x) => x.upc !== p.upc);
            trackMoved(fromDb, p);
            updated += 1;
            offlineQueued += 1;
            continue;
          }
          if (err && err.status === 409 && err.conflict) {
            notice(`Move to: stopped at ${p.upc}: ${err.message || "changed elsewhere"}.`, true);
            failed += 1;
            break;
          }
          notice(`Move to: failed for ${p.upc}: ${err.message}`, true);
          failed += 1;
        }
        if ((updated + failed) > 0 && (updated + failed) % 10 === 0) {
          notice(`Moving selected products… ${updated + failed}/${changes.length}`);
        }
      }
    } finally {
      state.bulkBusy = false;
    }
    pruneSelection();
    recomputeStats();
    render();
    cacheState(state.dbSlug);
    updateActionButtons();
    if (updated) {
      let msg = `Moved ${updated} of ${products.length} selected product(s) to database "${dest.label || toDb}"`;
      if (discValue !== null) {
        msg += discValue ? " and marked discontinued" : " and marked active";
      }
      if (failed) msg += `; ${failed} failed`;
      notice(msg + ".");
    }
    if (offlineQueued) {
      notice(`Moved ${offlineQueued} product(s) offline — queued for sync.`);
    }
  }

  // -----------------------------------------------------------------------
  // Category management
  // -----------------------------------------------------------------------
  function normalizeCategoryNameForCompare(value) {
    return String(value || "").trim().toLowerCase();
  }

  function updateCachedCategoryRename(oldName, newName) {
    const oldLower = normalizeCategoryNameForCompare(oldName);
    const map = readLocal(CACHE_KEY, {});
    for (const key of Object.keys(map)) {
      const snap = map[key];
      if (!snap || typeof snap !== "object") continue;
      snap.categories = Array.from(new Set((snap.categories || []).map((c) =>
        normalizeCategoryNameForCompare(c) === oldLower ? newName : c)))
        .sort((a, b) => a.localeCompare(b));
      for (const p of snap.products || []) {
        if (normalizeCategoryNameForCompare(p.category) === oldLower) p.category = newName;
      }
    }
    writeLocal(CACHE_KEY, map);
    state.categories = Array.from(new Set((state.categories || []).map((c) =>
      normalizeCategoryNameForCompare(c) === oldLower ? newName : c)))
      .sort((a, b) => a.localeCompare(b));
    for (const p of state.products) {
      if (normalizeCategoryNameForCompare(p.category) === oldLower) p.category = newName;
    }
  }

  function updateCachedCategoryDelete(name) {
    const lower = normalizeCategoryNameForCompare(name);
    const map = readLocal(CACHE_KEY, {});
    for (const key of Object.keys(map)) {
      const snap = map[key];
      if (!snap || typeof snap !== "object") continue;
      snap.categories = (snap.categories || []).filter((c) =>
        normalizeCategoryNameForCompare(c) !== lower);
    }
    writeLocal(CACHE_KEY, map);
    state.categories = (state.categories || []).filter((c) =>
      normalizeCategoryNameForCompare(c) !== lower);
  }

  function renderManageCatList() {
    if (!el.manageCatList) return;
    el.manageCatList.textContent = "";
    const cats = (state.categories || []).slice().sort((a, b) => a.localeCompare(b));
    if (!cats.length) {
      const empty = document.createElement("p");
      empty.className = "hint";
      empty.textContent = "No categories yet. Add one with + Add category or assign one in a product.";
      el.manageCatList.appendChild(empty);
      return;
    }
    for (const name of cats) {
      const lower = normalizeCategoryNameForCompare(name);
      const count = state.products.filter((p) =>
        normalizeCategoryNameForCompare(p.category) === lower).length;
      const row = document.createElement("div");
      row.className = "db-row";
      const info = document.createElement("div");
      info.className = "db-info";
      const strong = document.createElement("strong");
      strong.textContent = name;
      const meta = document.createElement("span");
      meta.className = "hint";
      meta.textContent = `${count} product${count === 1 ? "" : "s"} in this database`;
      info.append(strong, meta);
      row.appendChild(info);
      const actions = document.createElement("div");
      actions.className = "db-actions";
      const renameBtn = document.createElement("button");
      renameBtn.type = "button";
      renameBtn.className = "btn";
      renameBtn.textContent = "Rename";
      renameBtn.addEventListener("click", () => categoryAction("rename", name));
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", () => categoryAction("delete", name));
      actions.append(renameBtn, delBtn);
      row.appendChild(actions);
      el.manageCatList.appendChild(row);
    }
  }

  function openManageCatModal() {
    const perms = effectivePermissions();
    if (!perms.canAddCategory) {
      notice("Admin permission is required to manage categories.", true);
      return;
    }
    state.modal = "manageCat";
    el.manageCatError.textContent = "";
    renderManageCatList();
    showModal(el.manageCatModal);
  }

  async function categoryAction(action, name) {
    el.manageCatError.textContent = "";
    if (action === "rename") {
      const entered = window.prompt(`Rename category "${name}" to:`, name);
      if (entered === null) return;
      const next = entered.trim();
      if (!next || next === name) return;
      try {
        const res = await api("/api/inventory/categories", {
          method: "PATCH",
          body: { name, new_name: next, op_id: opId() },
        });
        updateCachedCategoryRename(res.old_name || name, res.name);
        await loadState(state.dbSlug);
        renderManageCatList();
        notice(`Renamed category "${res.old_name || name}" to "${res.name}"` +
          (res.updated ? ` (${res.updated} product(s) updated)` : "") + ".");
        scheduleActivityRefresh();
      } catch (err) {
        el.manageCatError.textContent = (err && err.offline)
          ? "Managing categories needs a connection."
          : (err.message || "Could not rename category.");
      }
      return;
    }
    if (action === "delete") {
      if (!window.confirm(
        `Delete category "${name}"?\n\n` +
        "Products must be reassigned to another category first; deletion is refused while any product still uses it.")) {
        return;
      }
      try {
        const res = await api("/api/inventory/categories", {
          method: "DELETE",
          body: { name, op_id: opId() },
        });
        updateCachedCategoryDelete(res.deleted || name);
        await loadState(state.dbSlug);
        renderManageCatList();
        notice(`Deleted category "${res.deleted || name}".`);
        scheduleActivityRefresh();
      } catch (err) {
        el.manageCatError.textContent = (err && err.offline)
          ? "Managing categories needs a connection."
          : (err.message || "Could not delete category.");
      }
    }
  }

  // -----------------------------------------------------------------------
  // Database management modals
  // -----------------------------------------------------------------------
  function openManageModal() {
    if (isAllDatabasesView()) {
      notice("Choose one database to manage databases.", true);
      return;
    }
    state.modal = "manage";
    el.manageDbError.textContent = "";
    renderManageList();
    showModal(el.manageDbModal);
  }

  function renderManageList() {
    el.manageDbList.textContent = "";
    for (const d of state.databases) {
      const row = document.createElement("div");
      row.className = "db-row";
      const info = document.createElement("div");
      info.className = "db-info";
      const name = document.createElement("strong");
      name.textContent = d.label;
      const meta = document.createElement("span");
      meta.className = "hint";
      meta.textContent = `${d.count} products · ${d.units} units · slug ${d.slug}`;
      info.appendChild(name);
      info.appendChild(meta);
      row.appendChild(info);
      const actions = document.createElement("div");
      actions.className = "db-actions";
      const addBtn = (text, action, disabled) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "btn";
        b.textContent = text;
        if (disabled) b.disabled = true;
        b.addEventListener("click", () => databaseAction(action, d));
        actions.appendChild(b);
      };
      addBtn("Rename", "rename", d.slug === "default");
      addBtn("Copy", "copy", false);
      addBtn("Clear", "clear", false);
      addBtn("Delete", "delete", d.slug === "default");
      row.appendChild(actions);
      el.manageDbList.appendChild(row);
    }
  }

  async function databaseAction(action, db) {
    el.manageDbError.textContent = "";
    try {
      if (action === "rename") {
        const label = window.prompt("Rename database", db.label);
        if (label === null) return;
        await api(`/api/inventory/databases/${encodeURIComponent(db.slug)}`, {
          method: "PATCH", body: { label, op_id: opId() },
        });
        notice(`Renamed "${db.label}" to "${label.trim()}".`);
      } else if (action === "copy") {
        const label = window.prompt("Copy to new database label", `${db.label} Copy`);
        if (label === null) return;
        const res = await api(`/api/inventory/databases/${encodeURIComponent(db.slug)}/copy`, {
          method: "POST", body: { label, op_id: opId() },
        });
        notice(`Copied "${db.label}" to "${res.database.label}".`);
        await loadState(res.database.slug);
        renderManageList();
        return;
      } else if (action === "clear") {
        if (!window.confirm(`Clear all ${db.count} products from "${db.label}"?\nThe database stays; products are removed.`)) return;
        const res = await api(`/api/inventory/databases/${encodeURIComponent(db.slug)}/clear`, {
          method: "POST", body: { op_id: opId() },
        });
        notice(`Cleared ${res.cleared} products from "${db.label}".`);
      } else if (action === "delete") {
        if (!window.confirm(`Delete database "${db.label}" and its ${db.count} products?`)) return;
        await api(`/api/inventory/databases/${encodeURIComponent(db.slug)}`, {
          method: "DELETE", body: { op_id: opId() },
        });
        notice(`Deleted database "${db.label}".`);
        if (state.dbSlug === db.slug) {
          await loadState("");
          clearSelection();
        }
      }
      await loadState(state.dbSlug);
      renderManageList();
    } catch (err) {
      el.manageDbError.textContent = err.message || "Action failed.";
    }
  }

  // -----------------------------------------------------------------------
  // Scan queue / scanner bursts
  // -----------------------------------------------------------------------
  function updateQueueHint() {
    const localCount = state.scanQueue.length + (state.scanning ? 1 : 0);
    if (localCount > 0) {
      el.queueHint.textContent = `${localCount} scan${localCount === 1 ? "" : "s"} queued — saving…`;
      el.queueHint.classList.add("queue-busy");
      return;
    }
    const serverTotal = Number(state.serverQueue.total || 0);
    if (serverTotal > 0) {
      const parts = (state.serverQueue.pending || [])
        .filter((p) => Number(p.count) > 0)
        .map((p) => ({ label: p.label || p.db_slug, count: Number(p.count) }));
      let detail;
      if (parts.length === 1) detail = `${parts[0].label} — ${serverTotal} pending`;
      else detail = `${serverTotal} pending (${parts.map((p) => `${p.label} ${p.count}`).join(" · ")})`;
      el.queueHint.textContent = `Lookup queue: ${detail}`;
      el.queueHint.classList.add("queue-busy");
    } else {
      el.queueHint.textContent = "Scanner bursts work while this page is focused";
      el.queueHint.classList.remove("queue-busy");
    }
  }

  function scheduleQueuePoll(delay = 1200) {
    clearTimeout(queuePollTimer);
    queuePollTimer = setTimeout(() => { pollLookupQueue(); }, delay);
  }

  async function pollLookupQueue() {
    clearTimeout(queuePollTimer);
    if (!state.authed || state.offlineMode || !navigator.onLine || queuePollBusy) return;
    queuePollBusy = true;
    const prev = state.serverQueue;
    const perms = effectivePermissions();
    try {
      try {
        if (perms.canWriteInventory) {
          await api("/api/inventory/queue/drain", { method: "POST", body: { limit: 2 } });
        }
      } catch (err) {
        if (err && err.status === 401) return;
      }
      if (state.offlineMode || !navigator.onLine) return;
      const status = await api("/api/inventory/queue");
      state.serverQueue = {
        total: Number(status.total || 0),
        pending: status.pending || [],
        counts: status.counts || {},
      };
      updateQueueHint();
      const nowCur = state.serverQueue.counts[state.dbSlug] || 0;
      const prevCur = prev && prev.counts ? (prev.counts[state.dbSlug] || 0) : 0;
      const canRefresh = state.dbSlug && !state.modal && !state.scanning && !state.scanQueue.length;
      if (canRefresh && ((state.queuedCurrent && nowCur === 0) || prevCur > nowCur)) {
        if (nowCur === 0) state.queuedCurrent = false;
        try { await loadState(state.dbSlug); } catch (_) { /* keep local */ }
      }
      if (state.serverQueue.total > 0 || state.queuedCurrent) {
        scheduleQueuePoll(1200);
      }
    } catch (err) {
      if (!err || err.status !== 401) scheduleQueuePoll(3000);
    } finally {
      queuePollBusy = false;
    }
  }

  function updateAuditButtons() {
    if (el.auditLostBtn) {
      const lostOn = state.auditMode === "lost";
      el.auditLostBtn.classList.toggle("audit-active", lostOn);
      el.auditLostBtn.setAttribute("aria-pressed", String(lostOn));
      el.auditLostBtn.textContent = lostOn ? "Audit lost tags: ON" : "Audit lost tags";
    }
    if (el.auditProductBtn) {
      const productOn = state.auditMode === "product";
      el.auditProductBtn.classList.toggle("audit-active", productOn);
      el.auditProductBtn.setAttribute("aria-pressed", String(productOn));
      el.auditProductBtn.textContent = productOn
        ? "Audit product catalog: ON" : "Audit product catalog";
    }
    if (el.inventoryAuditBtn) {
      el.inventoryAuditBtn.classList.toggle("audit-inventory-active", state.inventoryAuditMode);
      el.inventoryAuditBtn.setAttribute("aria-pressed", String(state.inventoryAuditMode));
      el.inventoryAuditBtn.textContent = state.inventoryAuditMode ? "Audit inventory: ON" : "Audit inventory";
    }
  }

  function setAuditMode(mode, announce = true) {
    const normalized = (mode === "lost" || mode === "product") ? mode : null;
    if (normalized && isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to start an audit.", true);
      return;
    }
    state.auditMode = normalized;
    if (state.auditMode) state.inventoryAuditMode = false;
    updateAuditButtons();
    updateAuditLegend();
    if (state.authed) render();
    if (announce && state.authed) {
      if (state.auditMode === "lost") {
        notice("Audit lost tags mode ON — known catalog items are marked seen; unknown UPCs skipped.");
      } else if (state.auditMode === "product") {
        notice("Audit product catalog mode ON — new UPCs are added once; existing ignored.");
      } else {
        notice("Audit catalog modes OFF — normal scanning (existing quantities increment).");
      }
    }
    if (state.authed && el.scanInput) focusScanInput(20);
  }

  function setInventoryAuditMode(flag, announce = true) {
    if (flag && isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to start an audit.", true);
      return;
    }
    state.inventoryAuditMode = Boolean(flag);
    if (state.inventoryAuditMode) state.auditMode = null;
    else if (inventoryAudit) closeInventoryAuditPopup(false);
    updateAuditButtons();
    updateAuditLegend();
    if (state.authed) render();
    if (announce && state.authed) {
      notice(state.inventoryAuditMode
        ? "Audit inventory mode ON — scanning an item opens the Override stock count dialog; review the overall count, confirm the override, and you'll be prompted to run a Spoilage check if it conflicts with the Spoilage Tracker dated total."
        : "Audit inventory mode OFF — normal scanning.");
    }
    if (state.authed && el.scanInput) focusScanInput(20);
  }

  function resetAuditKeyRun() {
    auditKeyRun = { lastT: 0, digits: [], startValue: "", scanner: false, scannerDigits: [] };
  }

  function closeInventoryAuditPopup(focus = true) {
    if (inventoryAudit) {
      clearTimeout(inventoryAudit.timer);
      inventoryAudit = null;
    }
    resetAuditKeyRun();
    if (el.inventoryAuditModal) el.inventoryAuditModal.classList.add("hidden");
    if (state.modal === "inventoryAudit") {
      state.modal = null;
      state.editing = null;
      document.body.classList.remove("modal-open");
    }
    if (focus && state.authed && el.scanInput) focusScanInput(20);
  }

  function cancelInventoryAudit(nextCode = null) {
    closeInventoryAuditPopup(true);
    if (nextCode) enqueueScan(nextCode);
  }

  function auditStockSplit(item, value) {
    const target = state.dbSlug === item.dbSlug
      ? state.products.find((p) => p.upc === item.upc) : null;
    const prevQty = target ? Number(target.quantity_on_hand ?? 0) : Number(item.base_quantity ?? 0);
    const prevShelf = target ? Number(target.shelf_stock ?? 0) : Number(item.base_shelf ?? 0);
    const prevBack = target ? Number(target.back_stock ?? 0) : Number(item.base_back ?? 0);
    const back = Math.max(0, Math.min(prevBack, value));
    const shelf = Math.max(0, value - back);
    return { prevQty, prevShelf, prevBack, shelf, back, total: value };
  }

  function auditSpoilageText(result) {
    if (!result) return "Spoilage Tracker dated stock: checking…";
    if (!result.ok) {
      return `Spoilage Tracker dated stock unavailable${result.error ? ` (${result.error})` : ""}.`;
    }
    return `Spoilage Tracker dated stock: ${Number(result.quantity_on_hand || 0)} units total` +
      ` (Shelf ${Number(result.shelf_stock || 0)} · Backstock ${Number(result.back_stock || 0)})`;
  }

  function inventoryAuditShowStep(step) {
    if (!inventoryAudit) return;
    inventoryAudit.step = step;
    el.inventoryAuditStepEntry.classList.toggle("hidden", step !== "entry");
    el.inventoryAuditStepConfirm.classList.toggle("hidden", step !== "confirm");
    el.inventoryAuditStepSpoilage.classList.toggle("hidden", step !== "spoilage");
    if (step === "entry") {
      el.inventoryAuditError.textContent = "";
      setTimeout(() => { el.inventoryAuditQty.focus(); el.inventoryAuditQty.select(); }, 20);
    } else if (step === "confirm") {
      renderInventoryAuditConfirm();
      setTimeout(() => el.inventoryAuditConfirmSave.focus(), 20);
    } else if (step === "spoilage") {
      renderInventoryAuditSpoilagePrompt();
      setTimeout(() => el.inventoryAuditSpoilageLink.focus(), 20);
    }
  }

  function loadInventoryAuditSpoilage(item) {
    item.spoilageLoading = true;
    item.spoilagePromise = api(`/api/spoilage/stock?upc=${encodeURIComponent(item.upc)}`)
      .then((data) => {
        item.spoilage = { ok: true, ...data };
        item.spoilageLoading = false;
        if (inventoryAudit === item) {
          if (item.step === "entry") {
            el.inventoryAuditSpoilageStock.textContent = auditSpoilageText(item.spoilage);
          } else if (item.step === "confirm") {
            renderInventoryAuditConfirm();
          }
        }
        return item.spoilage;
      })
      .catch((err) => {
        item.spoilage = { ok: false, error: (err && err.message) || "lookup failed" };
        item.spoilageLoading = false;
        if (inventoryAudit === item) {
          if (item.step === "entry") {
            el.inventoryAuditSpoilageStock.textContent = auditSpoilageText(item.spoilage);
          } else if (item.step === "confirm") {
            renderInventoryAuditConfirm();
          }
        }
        return item.spoilage;
      });
    return item.spoilagePromise;
  }

  function openInventoryAuditPopup(product) {
    if (inventoryAudit) closeInventoryAuditPopup(false);
    const parts = [product.upc];
    for (const key of ["brand", "size", "category"]) {
      if (product[key]) parts.push(product[key]);
    }
    const title = product.title || "(unknown product)";
    el.inventoryAuditMeta.textContent = `${title} · ${parts.join(" · ")}`;
    el.inventoryAuditError.textContent = "";
    const prevQty = Number(product.quantity_on_hand ?? 0);
    const prevShelf = Number(product.shelf_stock ?? 0);
    const prevBack = Number(product.back_stock ?? 0);
    el.inventoryAuditCurrent.textContent =
      `Barcode Inventory stock: ${prevQty} units total (Shelf ${prevShelf} · Backstock ${prevBack})`;
    el.inventoryAuditSpoilageStock.textContent = "Spoilage Tracker dated stock: checking…";
    el.inventoryAuditQty.value = String(prevQty);
    el.inventoryAuditConfirmError.textContent = "";
    el.inventoryAuditConfirmWarning.classList.add("hidden");
    inventoryAudit = {
      upc: product.upc, dbSlug: state.dbSlug, title,
      base_rev: Number(product.rev || 0),
      base_quantity: prevQty, base_shelf: prevShelf, base_back: prevBack,
      step: "entry", value: null, reason: "enter", nextCode: null,
      spoilage: null, spoilageLoading: true, spoilagePromise: null,
      saving: false, timer: null,
    };
    resetAuditKeyRun();
    state.modal = "inventoryAudit";
    showModal(el.inventoryAuditModal);
    inventoryAuditShowStep("entry");
    loadInventoryAuditSpoilage(inventoryAudit);
  }

  function renderInventoryAuditConfirm() {
    if (!inventoryAudit || inventoryAudit.step !== "confirm") return;
    const item = inventoryAudit;
    const value = Number(item.value || 0);
    const split = auditStockSplit(item, value);
    const sp = item.spoilage;
    el.inventoryAuditConfirmSummary.textContent = [
      `Product: ${item.title}`,
      `UPC/EAN: ${item.upc}`,
      `Barcode Inventory stock: ${split.prevQty} → ${value} units total`,
      `Shelf ${split.prevShelf} → ${split.shelf} · Backstock ${split.prevBack} → ${split.back}`,
      auditSpoilageText(sp),
    ].join("\n");
    const warn = el.inventoryAuditConfirmWarning;
    if (!sp || !sp.ok) {
      warn.classList.remove("hidden");
      warn.textContent = `Spoilage Tracker dated stock could not be checked${sp && sp.error ? ` (${sp.error})` : ""}. After confirming, you'll be asked to run a Spoilage check on this item to verify expiration dates for the new total.`;
    } else if (Number(sp.quantity_on_hand || 0) !== value) {
      const diff = value - Number(sp.quantity_on_hand || 0);
      warn.classList.remove("hidden");
      warn.textContent = `Count conflict: the new total (${value} units) differs from Spoilage Tracker dated stock by ${diff > 0 ? "+" : ""}${diff} units (Spoilage total ${Number(sp.quantity_on_hand || 0)}). After confirming, you'll be asked to run a Spoilage check on this item to verify expiration dates for the new total.`;
    } else {
      warn.classList.add("hidden");
      warn.textContent = "";
    }
  }

  function renderInventoryAuditSpoilagePrompt() {
    if (!inventoryAudit) return;
    const item = inventoryAudit;
    const value = Number(item.value || 0);
    const split = auditStockSplit(item, value);
    const sp = item.spoilage;
    const dated = sp && sp.ok
      ? ` Spoilage Tracker currently has ${Number(sp.quantity_on_hand || 0)} dated units (Shelf ${Number(sp.shelf_stock || 0)} · Backstock ${Number(sp.back_stock || 0)}).`
      : ` Spoilage Tracker dated stock could not be checked${sp && sp.error ? ` (${sp.error})` : ""}.`;
    el.inventoryAuditSpoilageMessage.textContent =
      `Barcode Inventory stock for ${item.title} was overridden to ${value} units (Shelf ${split.shelf} · Backstock ${split.back}).${dated} ` +
      "Run a Spoilage check for this item to verify expiration dates for the new total.";
    const qs = new URLSearchParams({
      inventory_check: item.upc,
      shelf: String(split.shelf),
      backstock: String(split.back),
      total: String(value),
    });
    el.inventoryAuditSpoilageLink.href = `/spoilage/?${qs.toString()}`;
    el.inventoryAuditSpoilageLink.target = document.body.classList.contains("is-mobile") ? "_self" : "_blank";
  }

  async function saveInventoryAuditStock(item, value, reason) {
    const target = state.dbSlug === item.dbSlug
      ? state.products.find((p) => p.upc === item.upc) : null;
    const prevQty = target ? target.quantity_on_hand : null;
    const split = auditStockSplit(item, value);
    const prevShelf = split.prevShelf;
    const prevBack = split.prevBack;
    const nextShelf = split.shelf;
    const nextBack = split.back;
    const label = (target && target.title) || item.upc;
    if (target) {
      target.quantity_on_hand = value;
      target.shelf_stock = nextShelf;
      target.back_stock = nextBack;
      recomputeStats();
      render();
      cacheState(state.dbSlug);
    }
    const path = `/api/inventory/products/${encodeURIComponent(item.upc)}?db=${encodeURIComponent(item.dbSlug)}`;
    return await new Promise((resolve) => {
      let settled = false;
      const finish = (ok) => { if (!settled) { settled = true; resolve(ok); } };
      const applyProduct = (product) => {
        if (product && state.dbSlug === item.dbSlug) {
          const idx = state.products.findIndex((p) => p.upc === item.upc);
          if (idx >= 0) state.products[idx] = product;
          recomputeStats();
          render();
          cacheState(state.dbSlug);
        }
      };
      const suffixFor = () => reason === "scan" ? " (saved before next scan)" : "";
      api(path, {
        method: "PATCH",
        body: {
          quantity_on_hand: value, shelf_stock: nextShelf, back_stock: nextBack,
          reconcile_spoilage: true, inventory_audit: true,
          op_id: opId(), base_rev: Number(item.base_rev || 0),
          base_fields: {
            quantity_on_hand: item.base_quantity,
            shelf_stock: item.base_shelf,
            back_stock: item.base_back,
          },
        },
      }).then((data) => {
        applyProduct(data && data.product);
        if (data && data.spoilage) {
          item.spoilage = {
            ...(item.spoilage || {}), ...data.spoilage,
            ok: data.spoilage.ok === true,
            available: data.spoilage.ok === true,
          };
        }
        notice(`Audit inventory: ${label} — stock overridden to ${value} units${suffixFor()}.` + noticesSuffix(data));
        finish(true);
      }).catch((err) => {
        if (err && err.offline) {
          queueOp("PATCH", path, { quantity_on_hand: value, shelf_stock: nextShelf, back_stock: nextBack, reconcile_spoilage: true, op_id: opId() });
          notice(`Offline — audit inventory: ${label} stock ${value} saved locally; will sync.`, true);
          finish(true);
        } else if (err && err.status === 409 && err.conflict) {
          const conflict = err.conflict;
          resolveConflict(conflict, {
            onForce: async (cd) => {
              try {
                const retry = await api(path, { method: "PATCH", body: {
                  quantity_on_hand: value, shelf_stock: nextShelf, back_stock: nextBack,
                  reconcile_spoilage: true, inventory_audit: true,
                  op_id: opId(), base_rev: Number(cd.conflict.current_rev || 0), force: true,
                }});
                applyProduct(retry && retry.product);
                if (retry && retry.spoilage) {
                  item.spoilage = {
                    ...(item.spoilage || {}), ...retry.spoilage,
                    ok: retry.spoilage.ok === true,
                    available: retry.spoilage.ok === true,
                  };
                }
                notice(`Audit inventory (forced): ${label} — stock overridden to ${value} units${suffixFor()}.`);
                finish(true);
              } catch (retryErr) {
                finish(false);
                throw retryErr;
              }
            },
            onKeep: async (cd) => {
              if (cd.product && state.dbSlug === item.dbSlug) {
                replaceProduct(cd.product);
                cacheState(state.dbSlug);
              }
              notice(`Kept existing stock for ${item.upc}: ${cd.product ? cd.product.quantity_on_hand : prevQty} units (changed by ${cd.conflict.updated_by || "another device"}).`, true);
              finish(false);
            },
          });
        } else {
          if (target && state.dbSlug === item.dbSlug) {
            const cur = state.products.find((p) => p.upc === item.upc);
            if (cur && prevQty !== null) {
              cur.quantity_on_hand = prevQty;
              cur.shelf_stock = prevShelf;
              cur.back_stock = prevBack;
            }
            recomputeStats();
            render();
            cacheState(state.dbSlug);
          }
          notice(`Audit inventory save failed for ${item.upc}: ${err.message}`, true);
          finish(false);
        }
      });
    });
  }

  async function commitInventoryAudit(reason, nextCode = null) {
    if (!inventoryAudit || inventoryAudit.saving) return false;
    const item = inventoryAudit;
    const raw = el.inventoryAuditQty.value.trim();
    const value = Number(raw);
    const valid = /^\d+$/.test(raw) && Number.isSafeInteger(value) && value <= 100000000;
    if (!valid) {
      if (reason === "scan") {
        notice(`Audit inventory: ${item.upc} — no valid units entered; stock unchanged.`, true);
        closeInventoryAuditPopup(true);
        if (nextCode) enqueueScan(nextCode);
        return false;
      }
      el.inventoryAuditError.textContent = "Enter units on hand (0 or more).";
      return false;
    }
    el.inventoryAuditError.textContent = "";
    item.value = value;
    item.reason = reason === "scan" ? "scan" : "enter";
    item.nextCode = nextCode || null;
    if (item.spoilagePromise) {
      try { await item.spoilagePromise; } catch (_) { /* recorded on item */ }
    }
    if (inventoryAudit !== item) return false;
    inventoryAuditShowStep("confirm");
    return true;
  }

  async function confirmInventoryAuditOverride() {
    if (!inventoryAudit || inventoryAudit.step !== "confirm" || inventoryAudit.saving) return;
    const item = inventoryAudit;
    const value = Number(item.value || 0);
    item.saving = true;
    el.inventoryAuditConfirmError.textContent = "";
    el.inventoryAuditConfirmSave.disabled = true;
    const saved = await saveInventoryAuditStock(item, value, item.reason || "enter");
    item.saving = false;
    el.inventoryAuditConfirmSave.disabled = false;
    if (inventoryAudit !== item) return;
    if (!saved) {
      state.modal = "inventoryAudit";
      document.body.classList.add("modal-open");
      showModal(el.inventoryAuditModal);
      return;
    }
    const sp = item.spoilage;
    const conflict = !sp || !sp.ok || Number(sp.quantity_on_hand || 0) !== value;
    if (conflict) {
      state.modal = "inventoryAudit";
      document.body.classList.add("modal-open");
      showModal(el.inventoryAuditModal);
      inventoryAuditShowStep("spoilage");
      return;
    }
    const nextCode = item.nextCode;
    closeInventoryAuditPopup(true);
    if (nextCode) enqueueScan(nextCode);
  }

  function inventoryAuditBack() {
    if (!inventoryAudit) return;
    inventoryAuditShowStep("entry");
  }

  function inventoryAuditSpoilageClose() {
    if (!inventoryAudit) return;
    const nextCode = inventoryAudit.nextCode;
    closeInventoryAuditPopup(true);
    if (nextCode) enqueueScan(nextCode);
  }

  function enqueueScan(raw) {
    const upc = String(raw || "").trim();
    if (!upc) return;
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to scan.", true);
      return;
    }
    if (!/^\d+$/.test(upc)) {
      notice("Ignored non-numeric input: " + JSON.stringify(upc), true);
      return;
    }
    const now = performance.now();
    if (state.lastScan.code === upc && now - state.lastScan.t < 500) return;
    state.lastScan = { code: upc, t: now };
    if (!state.dbSlug) {
      notice("Create or select a database first.", true);
      return;
    }
    const perms = effectivePermissions();
    if (state.role === "readonly" && !state.auditMode) {
      notice("Read-only accounts can only scan in Audit lost tags / Audit product catalog mode (shelf audit).", true);
      return;
    }
    const dbLabel = ((state.databases.find((d) => d.slug === state.dbSlug) || {}).label) || state.dbSlug;
    const known = state.products.find((p) => p.upc === upc);
    if (state.inventoryAuditMode) {
      if (!perms.canAuditInventory) {
        notice("Your permission level cannot use Audit inventory mode.", true);
        return;
      }
      if (!known) {
        notice(`Audit inventory: ${upc} not in ${dbLabel} — add it with Audit product catalog mode first.`, true);
        return;
      }
      openInventoryAuditPopup(known);
      return;
    }
    if (state.auditMode === "lost") {
      if (!known) {
        notice(`Audit lost tags: ${upc} not in ${dbLabel} — use Audit product catalog to add new items.`, true);
        return;
      }
      markAuditScan(state.dbSlug, upc, "lost");
      updateAuditLegend();
      render();
      notice(`Audit lost tags: ${upc} marked as seen.`);
      focusScanInput(20);
      return;
    }
    if (state.auditMode === "product" && known) {
      notice(`Audit product catalog: ${upc} already in ${dbLabel} — ignored (qty unchanged).`);
      focusScanInput(20);
      return;
    }
    state.scanQueue.push({
      upc, db: state.dbSlug, audit: state.auditMode === "product",
      auditMode: state.auditMode === "product" ? "product" : "",
      // Known products increment atomically (no conflict); only a brand-new
      // UPC sends base_rev 0 so a concurrent first-add still prompts.
      new_upc: !known && !state.auditMode,
    });
    updateQueueHint();
    if (!state.scanning) processQueue();
  }

  function applyScanSuccess(item, data) {
    const product = data.product;
    const auditIgnored = Boolean(data.audit && data.audit.ignored);
    if (item.audit && !auditIgnored && data.audit && data.audit.added
        && !data.audit.forced) {
      markAuditScan(item.db, item.upc, "product", true);
    }
    if (auditIgnored) {
      if (product) upsertLocalProduct(product, false);
      if (item.db === state.dbSlug) {
        render();
        cacheState(state.dbSlug);
      }
      notice(`Audit product catalog: ${item.upc} already in ${item.db} — ignored (qty unchanged).`);
      return;
    }
    if (item.db === state.dbSlug) {
      const idx = state.products.findIndex((p) => p.upc === item.upc);
      if (idx >= 0) state.products[idx] = product;
      else state.products.unshift(product);
      selectOnly(item.upc);
      recomputeStats();
      render();
      cacheState(state.dbSlug);
    }
    let msg = `${item.upc} — ${product.title || "(unknown)"} · qty ${product.quantity_on_hand}`;
    if (data.audit && data.audit.added) msg = "Audit product catalog: new UPC added — " + msg;
    if (data.audit && data.audit.forced) msg += " (forced)";
    if (data.lookup && data.lookup.queued) {
      if (item.db === state.dbSlug) state.queuedCurrent = true;
      msg += " · lookup queued";
      scheduleQueuePoll(250);
    } else if (data.lookup && data.lookup.attempted) {
      msg += data.lookup.found
        ? ` · found via ${data.lookup.source}`
        : (data.lookup.had_error
          ? " · lookup unavailable — saved as not found"
          : " · not found online — saved");
    }
    const warnCheck = !gtinValid(item.upc) && item.upc.length >= 8 && item.upc.length <= 14;
    notice((warnCheck ? "⚠ check digit invalid — " : "") + msg,
      Boolean(warnCheck) || Boolean(product.lookup_status !== "found" && data.lookup && data.lookup.attempted));
  }

  function scanBody(item, extra = {}) {
    const body = {
      db: item.db, upc: item.upc, op_id: opId(),
      audit: Boolean(item.audit), ...extra,
    };
    if (item.new_upc && body.base_rev === undefined) body.base_rev = 0;
    return body;
  }

  async function processQueue() {
    if (state.scanning) return;
    state.scanning = true;
    try {
      while (state.scanQueue.length) {
        const item = state.scanQueue.shift();
        updateQueueHint();
        try {
          const body = scanBody(item);
          const data = await api("/api/inventory/scan", { method: "POST", body });
          applyScanSuccess(item, data);
        } catch (err) {
          if (err && err.status === 409 && err.conflict) {
            const conflict = err.conflict;
            resolveConflict(conflict, {
              onForce: async (cd) => {
                const retry = await api("/api/inventory/scan", { method: "POST", body:
                  scanBody(item, {
                    base_rev: Number(cd.conflict.current_rev || 0), force: true,
                  }),
                });
                applyScanSuccess(item, retry);
              },
              onKeep: async (cd) => {
                if (cd.product) upsertLocalProduct(cd.product, true);
                notice(`Kept existing data for ${item.upc} (changed by ${cd.conflict.updated_by || "another device"}); your scan was not applied.`, true);
              },
            });
            return;
          }
          if (err && err.offline) {
            const map = readLocal(CACHE_KEY, {});
            const cachedData = map[item.db];
            const now = new Date().toISOString();
            let product = null;
            if (item.db === state.dbSlug) {
              product = state.products.find((p) => p.upc === item.upc) || null;
            } else if (cachedData) {
              product = (cachedData.products || []).find((p) => p.upc === item.upc) || null;
            }
            const audit = Boolean(item.audit);
            if (audit && product) {
              if (item.db === state.dbSlug) {
                render();
                cacheState(state.dbSlug);
              }
              notice(`Offline — audit product catalog: ${item.upc} already in ${item.db} — ignored.`);
            } else {
              queueOp("POST", "/api/inventory/scan",
                { db: item.db, upc: item.upc, quantity_delta: 1, ...(audit ? { audit: true } : {}) });
              if (product) {
                if (!audit) {
                  product.quantity_on_hand = Number(product.quantity_on_hand || 0) + 1;
                  product.shelf_stock = Number(product.shelf_stock || 0) + 1;
                  product.last_scanned_at = now;
                  product.updated_at = now;
                }
              } else {
                product = {
                  db_slug: item.db, upc: item.upc, title: "", brand: "", vendor: "",
                  description: "", category: "", gpc_category: "", size: "",
                  image_url: "", srp: null, cost: null, shelf_stock: 1, back_stock: 0,
                  allergens: "", ingredients: "", nutriments: "",
                  lookup_status: "not_found", lookup_sources: "", quantity_on_hand: 1,
                  last_scanned_at: now, created_at: now, updated_at: now, rev: 0,
                };
                if (item.db === state.dbSlug) state.products.unshift(product);
                else if (cachedData) {
                  cachedData.products = cachedData.products || [];
                  cachedData.products.unshift(product);
                }
                if (audit) markAuditScan(item.db, item.upc, "product", true);
              }
              if (item.db === state.dbSlug) {
                selectOnly(item.upc);
                recomputeStats();
                cacheState(state.dbSlug);
                render();
              } else if (cachedData) {
                map[item.db] = cachedData;
                writeLocal(CACHE_KEY, map);
              }
              notice(audit
                ? `Offline — audit product catalog: new UPC ${item.upc} (${item.db}) saved locally; will sync.`
                : `Offline — scanned ${item.upc} (${item.db}) saved locally; will sync.`, true);
            }
          } else {
            notice(`Scan ${item.upc} failed: ${err.message}`, true);
          }
        }
        updateQueueHint();
      }
    } finally {
      state.scanning = false;
      updateQueueHint();
    }
    if (state.dbSlug && navigator.onLine && !state.offlineMode) {
      try { await loadState(state.dbSlug); } catch (_) { /* keep local */ }
    }
  }

  function onScanSubmit() {
    const raw = el.scanInput.value.trim();
    el.scanInput.value = "";
    if (isAllDatabasesView()) {
      notice("All databases view is read-only — choose one database to scan.", true);
      return;
    }
    if (raw) enqueueScan(raw);
  }

  function isRapid(times) {
    if (times.length < 2) return false;
    for (let i = 1; i < times.length; i++) {
      if (times[i] - times[i - 1] > 80) return false;
    }
    return true;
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
      (a.last_scanned_at || "").localeCompare(b.last_scanned_at || "") || a.upc.localeCompare(b.upc));
    if (!rows.length) {
      notice(selected ? "Nothing to export — no products selected." : "Nothing to export — no products match.", true);
      return;
    }
    const stamp = new Date().toISOString().slice(0, 10).replace(/-/g, "");
    const base = selected
      ? `inventory-selected-${stamp}`
      : `inventory-${state.dbSlug || "all"}-${stamp}`;
    let content, filename, mime;
    if (fmt === "json") {
      content = JSON.stringify(rows, null, 2);
      filename = base + ".json";
      mime = "application/json";
    } else {
      const lines = [EXPORT_FIELDS.join(",")];
      for (const r of rows) lines.push(EXPORT_FIELDS.map((f) => csvCell(r[f])).join(","));
      content = lines.join("\n") + "\n";
      filename = base + ".csv";
      mime = "text/csv";
    }
    const blob = new Blob([content], { type: mime + ";charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    notice(`Exported ${rows.length} ${selected ? "selected " : ""}products to ${filename}`);
  }

  function exportData(fmt) {
    exportRows(fmt, filteredProducts());
  }

  function exportSelectedData(fmt) {
    const products = selectedProducts();
    exportRows(fmt, products, true);
  }

  // -----------------------------------------------------------------------
  // Views / events / init
  // -----------------------------------------------------------------------
  function showLoginView() {
    state.authed = false;
    setAuditMode(false, false);
    setInventoryAuditMode(false, false);
    clearTimeout(queuePollTimer);
    state.serverQueue = { total: 0, pending: [], counts: {} };
    state.queuedCurrent = false;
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
    if (data && data.user && data.user.display_name) {
      el.changePwSub.textContent = `${data.user.display_name}, set a new password before using the tools.`;
    } else {
      el.changePwSub.textContent = "Temporary password accepted. Choose your own password to continue.";
    }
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

  let quickAddBusy = false;

  function updateQuickAddControls() {
    if (!el.quickAddSaveBtn) return;
    el.quickAddSaveBtn.disabled = quickAddBusy || !el.quickAddDb.value;
  }

  function openQuickAddModal(upc) {
    const code = String(upc || "").trim();
    if (!/^\d{4,24}$/.test(code)) {
      notice("Add-product link: invalid UPC/EAN.", true);
      return;
    }
    const perms = effectivePermissions();
    if (!perms.canWriteInventory || perms.canCreateProducts === false) {
      notice(`Your role cannot add products (${code}). Ask an admin for the Create products permission.`, true);
      return;
    }
    state.quickAddUpc = code;
    el.quickAddError.textContent = "";
    el.quickAddMessage.textContent = `UPC/EAN ${code} — select the aisle/database to add this item to.`;
    el.quickAddDb.textContent = "";
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Select database…";
    el.quickAddDb.appendChild(placeholder);
    for (const d of state.databases || []) {
      if (!d || !d.slug) continue;
      const opt = document.createElement("option");
      opt.value = d.slug;
      opt.textContent = d.label || d.slug;
      el.quickAddDb.appendChild(opt);
    }
    el.quickAddDb.value = "";
    quickAddBusy = false;
    updateQuickAddControls();
    state.modal = "quickAdd";
    showModal(el.quickAddModal);
    setTimeout(() => el.quickAddDb.focus(), 30);
  }

  async function submitQuickAdd() {
    if (quickAddBusy) return;
    const upc = String(state.quickAddUpc || "").trim();
    const dbSlug = String(el.quickAddDb.value || "").trim();
    el.quickAddError.textContent = "";
    if (!/^\d{4,24}$/.test(upc)) {
      el.quickAddError.textContent = "Invalid UPC/EAN.";
      return;
    }
    if (!dbSlug) {
      el.quickAddError.textContent = "Select the database to add this item to.";
      updateQuickAddControls();
      return;
    }
    const db = (state.databases || []).find((d) => d.slug === dbSlug);
    const label = (db && db.label) || dbSlug;
    if (!window.confirm(`Add product ${upc} to database "${label}"?\n\nIt will be added with quantity 0 and no product details; the online lookup will run automatically.`)) {
      return;
    }
    quickAddBusy = true;
    updateQuickAddControls();
    try {
      const data = await api("/api/inventory/products", { method: "POST", body: {
        db: dbSlug, upc,
        title: "", brand: "", vendor: "", category: "", size: "", description: "",
        srp: null, cost: null, quantity_on_hand: 0, shelf_stock: 0, back_stock: 0,
        discontinued: 0, manually_populated: 0, op_id: opId(),
      }});
      if (!data || !data.product) throw new Error("Product was not returned.");
      state.revealUnknown.add(quickAddRowKey(dbSlug, upc));
      closeModal();
      if (state.dbSlug !== dbSlug) {
        state.dbSlug = dbSlug;
        try { localStorage.setItem("inv_db_slug", dbSlug); } catch (_) {}
      }
      await loadState(dbSlug);
      state.queuedCurrent = true;
      scheduleQueuePoll(150);
      notice(`Added product ${upc} to "${label}" — online lookup is running; you can see its status in the table.`);
      if (el.scanInput) el.scanInput.value = "";
    } catch (err) {
      el.quickAddError.textContent = err && err.offline
        ? "Adding a product needs a connection."
        : (err.message || "Could not add product.");
    } finally {
      quickAddBusy = false;
      if (el.quickAddModal && !el.quickAddModal.classList.contains("hidden")) updateQuickAddControls();
    }
  }

  let addDeepLinkBusy = false;

  function maybeOpenAddDeepLink() {
    if (addDeepLinkBusy || !state.authed) return;
    let params;
    try { params = new URLSearchParams(window.location.search); } catch (_) { return; }
    const raw = String(params.get("add") || "").trim();
    if (!raw) return;
    addDeepLinkBusy = true;
    try {
      try {
        if (window.history && history.replaceState) {
          history.replaceState(null, "", window.location.pathname + window.location.hash);
        }
      } catch (_) { /* URL cleanup is best effort */ }
      const upc = raw.replace(/[^0-9]/g, "");
      if (!upc || upc.length < 4 || upc.length > 24) {
        notice("Add-product link: invalid UPC/EAN.", true);
        return;
      }
      const perms = effectivePermissions();
      if (!perms.canWriteInventory || perms.canCreateProducts === false) {
        notice(`Your role cannot add products (${upc}). Ask an admin for the Create products permission.`, true);
        return;
      }
      if (el.scanInput) el.scanInput.value = upc;
      openQuickAddModal(upc);
    } finally {
      addDeepLinkBusy = false;
    }
  }

  async function enterApp() {
    state.authed = true;
    el.loginView.classList.add("hidden");
    el.appView.classList.remove("hidden");
    applyPermissions();
    await loadState();
    flushOutbox();
    loadActivity();
    maybeOpenAddDeepLink();
    focusScanInput(20);
    scheduleQueuePoll(80);
  }

  function enterOfflineFromMap(map) {
    state.authed = true;
    let ident = null;
    try { ident = JSON.parse(localStorage.getItem("spoilage_identity_v1") || "null"); } catch (_) {}
    if (ident && ident.user) applyIdentity({ user: ident.user, permissions: ident.permissions });
    else applyIdentity({ user: { username: "offline", display_name: "Offline user", role: "readonly" }, permissions: defaultPermissions("readonly") });
    el.loginView.classList.add("hidden");
    el.appView.classList.remove("hidden");
    let key = map[state.dbSlug] ? state.dbSlug : (localStorage.getItem("inv_db_slug") || "");
    if (!key || !map[key]) key = Object.keys(map)[0] || "";
    const cached = key ? map[key] : null;
    if (cached) {
      state.databases = cached.databases || [];
      state.categories = cached.categories || [];
      state.dbSlug = cached.db_slug || key;
      state.products = cached.products || [];
      state.stats = cached.stats || { products: 0, identified: 0, units: 0 };
      if (state.dbSlug) localStorage.setItem("inv_db_slug", state.dbSlug);
      pruneSelection();
      updateDbSelect();
      render();
    }
    setOffline(true);
    notice("Offline — using local backup copy.");
  }

  // -----------------------------------------------------------------------
  // Sync Data (local copy <-> cloud catalog; additive safe merges)
  // -----------------------------------------------------------------------
  function calcSyncStats(products) {
    let identified = 0;
    let units = 0;
    for (const p of products || []) {
      if (!productIsNotFound(p)) identified += 1;
      units += Number(p.quantity_on_hand || 0);
    }
    return { products: (products || []).length, identified, units };
  }

  function normalizeCloudProduct(p) {
    const qty = Number(p.quantity_on_hand || 0);
    const priceOrNull = (value) => (value === null || value === undefined || value === "" ? null : Number(value));
    const srpRaw = p.srp !== undefined ? p.srp
      : (p.highest_price !== undefined ? p.highest_price : p.lowest_price);
    const out = {
      db_slug: p.db_slug,
      upc: String(p.upc),
      quantity_on_hand: qty,
      shelf_stock: p.shelf_stock === null || p.shelf_stock === undefined
        ? qty : Number(p.shelf_stock || 0),
      back_stock: p.back_stock === null || p.back_stock === undefined
        ? 0 : Number(p.back_stock || 0),
      srp: priceOrNull(srpRaw),
      cost: priceOrNull(p.cost),
      manually_populated: Number(p.manually_populated || 0) ? 1 : 0,
      lookup_status: p.lookup_status === "found" ? "found" : "not_found",
      lookup_sources: p.lookup_sources || "",
      last_scanned_at: p.last_scanned_at || "",
      created_at: p.created_at || "",
      updated_at: p.updated_at || "",
      rev: Number(p.rev || 0),
    };
    for (const f of ["title", "brand", "vendor", "description", "category",
      "gpc_category", "size", "image_url", "allergens", "ingredients", "nutriments"]) {
      const raw = f === "vendor" && (p[f] === null || p[f] === undefined)
        ? p.manufacturer : p[f];
      out[f] = raw === null || raw === undefined ? "" : String(raw);
    }
    return out;
  }

  function collectLocalSyncPayload() {
    if (state.dbSlug) cacheState(state.dbSlug);
    const map = readLocal(CACHE_KEY, {});
    const dbMap = new Map();
    const prodMap = new Map();
    const cats = new Set();
    for (const [slug, snap] of Object.entries(map)) {
      if (!snap || typeof snap !== "object") continue;
      for (const d of snap.databases || []) {
        if (d && d.slug) dbMap.set(d.slug, { slug: d.slug, label: d.label || d.slug, sort_order: d.sort_order || 0 });
      }
      for (const c of snap.categories || []) if (c) cats.add(String(c));
      for (const p of snap.products || []) {
        if (!p || !p.upc) continue;
        const db = p.db_slug || snap.db_slug || slug;
        if (!db) continue;
        prodMap.set(`${db}|${p.upc}`, { ...p, db_slug: db, upc: String(p.upc) });
      }
    }
    if (state.dbSlug) {
      for (const d of state.databases || []) {
        if (d && d.slug) dbMap.set(d.slug, { slug: d.slug, label: d.label || d.slug, sort_order: d.sort_order || 0 });
      }
      for (const c of state.categories || []) if (c) cats.add(String(c));
      for (const p of state.products || []) {
        if (!p || !p.upc) continue;
        prodMap.set(`${state.dbSlug}|${p.upc}`, { ...p, db_slug: state.dbSlug, upc: String(p.upc) });
      }
    }
    return {
      databases: [...dbMap.values()],
      categories: [...cats],
      products: [...prodMap.values()],
    };
  }

  async function postLocalAdditions(payload) {
    const products = payload.products || [];
    const chunks = [];
    for (let i = 0; i < products.length; i += 80) chunks.push(products.slice(i, i + 80));
    if (!chunks.length) chunks.push([]);
    const totals = { databases_added: 0, databases_skipped: 0, categories_added: 0, products_added: 0, products_skipped: 0 };
    for (let i = 0; i < chunks.length; i += 1) {
      const res = await api("/api/sync/inventory/add", {
        method: "POST",
        body: {
          databases: i === 0 ? payload.databases : [],
          categories: i === 0 ? payload.categories : [],
          products: chunks[i],
        },
      });
      for (const key of Object.keys(totals)) totals[key] += Number(res[key] || 0);
    }
    return totals;
  }

  async function syncPushLocal() {
    const payload = collectLocalSyncPayload();
    return postLocalAdditions(payload);
  }

  function mergeCloudIntoCache(cloud) {
    const dbs = cloud.databases || [];
    const cats = cloud.categories || [];
    const cloudProducts = cloud.products || [];
    if (state.dbSlug) cacheState(state.dbSlug);
    const map = readLocal(CACHE_KEY, {});
    const bySlug = {};
    for (const cp of cloudProducts) {
      if (!cp || !cp.db_slug || !cp.upc) continue;
      (bySlug[cp.db_slug] = bySlug[cp.db_slug] || []).push(cp);
    }
    let addedProducts = 0;
    let addedDbs = 0;
    let addedCats = 0;
    for (const d of dbs) {
      const slug = d.slug;
      if (!slug) continue;
      let snap = map[slug];
      if (!snap) {
        snap = { databases: [], categories: [], db_slug: slug, products: [], stats: { products: 0, identified: 0, units: 0 }, ts: Date.now() };
        map[slug] = snap;
        addedDbs += 1;
      }
      if (!Array.isArray(snap.products)) snap.products = [];
      const have = new Set(snap.products.map((p) => p.upc));
      for (const cp of bySlug[slug] || []) {
        const prod = normalizeCloudProduct(cp);
        if (!have.has(prod.upc)) {
          snap.products.push(prod);
          have.add(prod.upc);
          addedProducts += 1;
        }
      }
      snap.databases = dbs;
      snap.categories = cats;
      snap.db_slug = slug;
      snap.stats = calcSyncStats(snap.products);
      snap.ts = Date.now();
    }
    writeLocal(CACHE_KEY, map);
    if (state.dbSlug && map[state.dbSlug]) {
      const snap = map[state.dbSlug];
      const have = new Set(state.products.map((p) => p.upc));
      for (const p of snap.products) {
        if (!have.has(p.upc)) {
          state.products.push(p);
          have.add(p.upc);
        }
      }
      const dbBySlug = new Map((state.databases || []).map((d) => [d.slug, d]));
      for (const d of dbs) {
        if (d && d.slug && !dbBySlug.has(d.slug)) {
          state.databases.push(d);
          dbBySlug.set(d.slug, d);
        }
      }
      const catSet = new Set(state.categories || []);
      for (const c of cats) {
        if (c && !catSet.has(c)) {
          state.categories.push(c);
          catSet.add(c);
          addedCats += 1;
        }
      }
      recomputeStats();
      updateDbSelect();
      render();
      cacheState(state.dbSlug);
    }
    return {
      databases_seen: dbs.length,
      databases_added: addedDbs,
      categories_added: addedCats,
      products_added: addedProducts,
      products_skipped: Math.max(0, cloudProducts.length - addedProducts),
    };
  }

  async function syncPullLocal(cloud) {
    const data = cloud || await api("/api/sync/inventory/export");
    return mergeCloudIntoCache(data);
  }

  async function syncWipeRefresh() {
    const cloud = await api("/api/sync/inventory/export");
    const dbs = cloud.databases || [];
    const cats = cloud.categories || [];
    const cloudProducts = cloud.products || [];
    const oldMap = readLocal(CACHE_KEY, {});
    const oldSlugs = new Set(Object.keys(oldMap));
    const bySlug = {};
    for (const cp of cloudProducts) {
      if (!cp || !cp.db_slug || !cp.upc) continue;
      (bySlug[cp.db_slug] = bySlug[cp.db_slug] || []).push(cp);
    }
    const map = {};
    const active = new Set();
    for (const d of dbs) {
      if (!d.slug) continue;
      active.add(d.slug);
      const products = (bySlug[d.slug] || []).map(normalizeCloudProduct);
      map[d.slug] = {
        databases: dbs, categories: cats, db_slug: d.slug,
        products, stats: calcSyncStats(products), ts: Date.now(),
      };
    }
    writeLocal(CACHE_KEY, map);
    saveOutbox([]);
    setOffline(false);
    state.databases = dbs;
    state.categories = cats;
    const wanted = dbs.some((d) => d.slug === state.dbSlug) ? state.dbSlug : ((dbs[0] && dbs[0].slug) || "");
    state.dbSlug = wanted;
    if (wanted) localStorage.setItem("inv_db_slug", wanted);
    let removed = 0;
    for (const slug of oldSlugs) if (!active.has(slug)) removed += 1;
    if (wanted) {
      if (!(await loadState(wanted))) {
        state.products = [];
        updateDbSelect();
        render();
      }
    } else {
      state.products = [];
      recomputeStats();
      updateDbSelect();
      render();
    }
    return {
      databases_replaced: dbs.length,
      products_imported: cloudProducts.length,
      categories_loaded: cats.length,
      local_dbs_removed: removed,
    };
  }

  async function prepareLocalForSync() {
    if (!navigator.onLine) throw new Error("Sync Data needs an internet connection.");
    await flushOutbox();
    if (outbox().length) throw new Error("Some offline changes are still pending; reconnect and try again before syncing.");
    if (state.dbSlug) cacheState(state.dbSlug);
  }

  function summarizeSyncResult(mode, res) {
    if (mode === "push") {
      return `Push complete: ${res.products_added || 0} new product(s) added to cloud, ${res.products_skipped || 0} already present/skipped; ${res.databases_added || 0} new database(s), ${res.categories_added || 0} category(ies) added; ${res.databases_skipped || 0} database(s) already existed.`;
    }
    if (mode === "pull") {
      return `Pull complete: ${res.products_added || 0} cloud product(s) added locally, ${res.products_skipped || 0} already present/skipped; ${res.databases_added || 0} new database(s), ${res.categories_added || 0} category(ies) added.`;
    }
    if (mode === "merge") {
      const p = res.push || {};
      const l = res.pull || {};
      return `Merge complete: pushed ${p.products_added || 0} local new product(s) to cloud (${p.products_skipped || 0} skipped), pulled ${l.products_added || 0} cloud new product(s) locally (${l.products_skipped || 0} skipped); databases added: cloud +${p.databases_added || 0}, local +${l.databases_added || 0}; categories added: cloud +${p.categories_added || 0}, local +${l.categories_added || 0}.`;
    }
    return `Wipe local & refresh complete: ${res.databases_replaced || 0} database(s) and ${res.products_imported || 0} product(s) loaded from cloud; categories: ${res.categories_loaded || 0}; ${res.local_dbs_removed || 0} extra local cached DB(s) removed.`;
  }

  function updateSyncDataInfo() {
    if (!el.syncDataInfo) return;
    const map = readLocal(CACHE_KEY, {});
    const slugs = new Set(Object.keys(map));
    if (state.dbSlug) slugs.add(state.dbSlug);
    let cachedProducts = 0;
    for (const snap of Object.values(map)) cachedProducts += (snap.products || []).length;
    const pending = outbox().length;
    const net = navigator.onLine ? "online" : "offline";
    el.syncDataInfo.textContent = `Cloud: ${net} · local backup: ${slugs.size} database(s), ${cachedProducts} cached product(s) · pending offline ops: ${pending}`;
  }

  function openSyncDataModal() {
    if (isAllDatabasesView()) {
      notice("Choose one database to sync data.", true);
      return;
    }
    state.modal = "syncData";
    el.syncDataError.textContent = "";
    el.syncDataStatus.textContent = "";
    const mergeRadio = document.querySelector('input[name="syncMode"][value="merge"]');
    if (mergeRadio) mergeRadio.checked = true;
    updateSyncDataInfo();
    showModal(el.syncDataModal);
  }

  async function runSyncData() {
    if (syncBusy) return;
    const picked = document.querySelector('input[name="syncMode"]:checked');
    const mode = picked ? picked.value : "merge";
    if (mode === "wipe" && !window.confirm("Wipe this browser's local backup and unsynced changes, then completely replace the local copy with the cloud catalog? Cloud data is not affected.")) {
      return;
    }
    syncBusy = true;
    el.syncDataRun.disabled = true;
    el.syncDataError.textContent = "";
    el.syncDataStatus.textContent = "Syncing…";
    try {
      let res;
      if (mode === "push") {
        await prepareLocalForSync();
        res = await syncPushLocal();
      } else if (mode === "pull") {
        res = await syncPullLocal();
      } else if (mode === "merge") {
        await prepareLocalForSync();
        const push = await syncPushLocal();
        const pull = await syncPullLocal();
        res = { push, pull };
      } else {
        res = await syncWipeRefresh();
      }
      const summary = summarizeSyncResult(mode, res);
      el.syncDataStatus.textContent = summary;
      updateSyncDataInfo();
      notice("Sync Data — " + summary);
    } catch (err) {
      const msg = (err && err.message) ? err.message : String(err);
      el.syncDataError.textContent = msg;
      el.syncDataStatus.textContent = "";
      notice(`Sync Data failed: ${msg}`, true);
    } finally {
      syncBusy = false;
      el.syncDataRun.disabled = false;
    }
  }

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
      localStorage.removeItem(OUTBOX_KEY);
      localStorage.removeItem("spoilage_identity_v1");
      localStorage.removeItem(AUDIT_MARKS_KEY);
      state.auditMarks = {};
      state.user = null;
      state.permissions = null;
      state.role = "readonly";
      clearSelection();
      showLoginView();
    });

    el.changePwBtn.addEventListener("click", openPasswordModal);
    el.pmCancel.addEventListener("click", closeModal);
    el.pmSave.addEventListener("click", savePasswordModal);
    el.conflictKeepBtn.addEventListener("click", () => chooseConflict("keep"));
    el.conflictForceBtn.addEventListener("click", () => chooseConflict("force"));

    el.dbSelect.addEventListener("change", async () => {
      const previous = state.dbSlug;
      state.dbSlug = el.dbSelect.value;
      clearSelection();
      if (state.dbSlug === ALL_DB_SLUG) {
        setAuditMode(false, false);
        setInventoryAuditMode(false, false);
      } else {
        localStorage.setItem("inv_db_slug", state.dbSlug);
      }
      try {
        const ok = await loadState(state.dbSlug);
        if (!ok && state.dbSlug === ALL_DB_SLUG) {
          state.dbSlug = localStorage.getItem("inv_db_slug") || previous || "";
          updateDbSelect();
          applyPermissions();
          render();
        }
        focusScanInput(20);
      }
      catch (err) { notice(`Could not load database: ${err.message}`, true); }
    });

    el.newDbBtn.addEventListener("click", () => {
      state.modal = "newDb";
      el.newDbLabel.value = "";
      el.newDbError.textContent = "";
      showModal(el.newDbModal);
      setTimeout(() => el.newDbLabel.focus(), 30);
    });
    el.manageDbBtn.addEventListener("click", openManageModal);
    el.syncDataBtn.addEventListener("click", openSyncDataModal);
    el.syncDataCancel.addEventListener("click", closeModal);
    el.syncDataRun.addEventListener("click", runSyncData);

    el.auditLostBtn.addEventListener("click", () => setAuditMode(state.auditMode === "lost" ? null : "lost"));
    el.auditProductBtn.addEventListener("click", () => setAuditMode(state.auditMode === "product" ? null : "product"));
    el.inventoryAuditBtn.addEventListener("click", () => setInventoryAuditMode(!state.inventoryAuditMode));
    if (el.anomaliesBtn) el.anomaliesBtn.addEventListener("click", openAnomaliesModal);
    if (el.anomaliesCloseBtn) el.anomaliesCloseBtn.addEventListener("click", closeModal);
    if (el.resetAuditBtn) el.resetAuditBtn.addEventListener("click", () => {
      if (isAllDatabasesView()) {
        notice("All databases view is read-only — choose one database to reset audit marks.", true);
        return;
      }
      resetAuditMarks(state.dbSlug);
      updateAuditLegend();
      render();
      notice(`Audit marks cleared for ${dbLabel(state.dbSlug)}.`);
    });
    if (el.undoBtn) el.undoBtn.addEventListener("click", openUndoModal);
    if (el.undoCancelBtn) el.undoCancelBtn.addEventListener("click", closeModal);
    if (el.undoApplyBtn) el.undoApplyBtn.addEventListener("click", applyUndoSelected);
    if (el.dataQualityBtn) el.dataQualityBtn.addEventListener("click", openDataQualityModal);
    if (el.dqCloseBtn) el.dqCloseBtn.addEventListener("click", closeModal);
    for (const [btn, tab] of [[el.dqTabDuplicates, "duplicates"], [el.dqTabMissing, "missing"], [el.dqTabGs1, "gs1"]]) {
      if (btn) btn.addEventListener("click", () => { dqTab = tab; renderDataQuality(); });
    }
    if (el.dqRefreshBtn) el.dqRefreshBtn.addEventListener("click", refreshDataQuality);
    if (el.dqBulkBtn) el.dqBulkBtn.addEventListener("click", () => openDqPreview({}));
    if (el.dqSearch) el.dqSearch.addEventListener("input", () => { if (el.dqModal && !el.dqModal.classList.contains("hidden")) renderDataQuality(); });
    if (el.dqBody) el.dqBody.addEventListener("click", onDqBodyClick);
    if (el.dqBody) el.dqBody.addEventListener("change", onDqBodyChange);
    if (el.dqPreviewCloseBtn) el.dqPreviewCloseBtn.addEventListener("click", closeDqPreview);
    if (el.dqPreviewRunBtn) el.dqPreviewRunBtn.addEventListener("click", runDqPreview);
    if (el.dqPreviewSelectAll) el.dqPreviewSelectAll.addEventListener("click", dqPreviewSelectAll);
    if (el.dqPreviewClear) el.dqPreviewClear.addEventListener("click", dqPreviewClear);
    if (el.dqPreviewApplyBtn) el.dqPreviewApplyBtn.addEventListener("click", applyDqPreview);
    if (el.dqPreviewBody) el.dqPreviewBody.addEventListener("change", (ev) => {
      const cb = ev.target.closest && ev.target.closest("input.dq-p-select");
      if (!cb) return;
      const idx = Number(cb.dataset.index);
      if (cb.checked) dqPreview.selected.add(idx); else dqPreview.selected.delete(idx);
      updateDqPreviewApply();
    });
    if (el.anomaliesResetBtn) {
      el.anomaliesResetBtn.addEventListener("click", () => {
        resetAuditMarks(state.dbSlug);
        renderAnomaliesModal();
        render();
        notice("Audit marks cleared for this database.");
      });
    }
    if (el.mobileCardsBtn) el.mobileCardsBtn.addEventListener("click", () => setMobileView("cards"));
    if (el.mobileTableBtn) el.mobileTableBtn.addEventListener("click", () => setMobileView("table"));
    for (const inputEl of [el.pfShelf, el.pfBack, el.pfQuantity]) {
      if (inputEl) inputEl.addEventListener("input", updateStockWarning);
    }
    el.inventoryAuditSave.addEventListener("click", () => commitInventoryAudit("button"));
    el.inventoryAuditCancelEntryBtn.addEventListener("click", () => cancelInventoryAudit());
    el.inventoryAuditBack.addEventListener("click", inventoryAuditBack);
    el.inventoryAuditConfirmCancelBtn.addEventListener("click", () => cancelInventoryAudit());
    el.inventoryAuditConfirmSave.addEventListener("click", confirmInventoryAuditOverride);
    el.inventoryAuditSpoilageClose.addEventListener("click", inventoryAuditSpoilageClose);
    el.inventoryAuditQty.addEventListener("keydown", (ev) => {
      if (!inventoryAudit) return;
      if (ev.key === "Enter") {
        ev.preventDefault();
        ev.stopPropagation();
        if (auditKeyRun.scanner) {
          const next = auditKeyRun.scannerDigits.join("");
          resetAuditKeyRun();
          commitInventoryAudit("scan", next);
        } else {
          commitInventoryAudit("enter");
        }
        return;
      }
      if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        cancelInventoryAudit();
        return;
      }
      if (!/^[0-9]$/.test(ev.key)) {
        resetAuditKeyRun();
        return;
      }
      const now = performance.now();
      if (auditKeyRun.scanner) {
        ev.preventDefault();
        auditKeyRun.scannerDigits.push(ev.key);
        return;
      }
      if (auditKeyRun.lastT && now - auditKeyRun.lastT <= 80) {
        auditKeyRun.digits.push(ev.key);
        if (auditKeyRun.digits.length >= 8) {
          ev.preventDefault();
          el.inventoryAuditQty.value = auditKeyRun.startValue;
          auditKeyRun.scanner = true;
          auditKeyRun.scannerDigits = [...auditKeyRun.digits];
          auditKeyRun.lastT = now;
          return;
        }
        auditKeyRun.lastT = now;
      } else {
        auditKeyRun.startValue = el.inventoryAuditQty.value;
        auditKeyRun.digits = [ev.key];
        auditKeyRun.lastT = now;
      }
    });
    el.inventoryAuditModal.addEventListener("click", (ev) => {
      if (ev.target === el.inventoryAuditModal) cancelInventoryAudit();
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
    el.searchInput.addEventListener("input", () => { state.query = el.searchInput.value; render(); });
    if (el.bulkCategorySelect) {
      el.bulkCategorySelect.addEventListener("change", () => {
        const value = el.bulkCategorySelect.value;
        if (value === "__mixed__") return;
        closeOpenMenus();
        setSelectedCategory(value);
      });
    }
    if (el.bulkCategoryList) {
      el.bulkCategoryList.addEventListener("click", (ev) => {
        const btn = ev.target && ev.target.closest ? ev.target.closest("button[data-category]") : null;
        if (!btn) return;
        ev.preventDefault();
        const category = btn.dataset.category || "";
        closeOpenMenus();
        setSelectedCategory(category);
      });
    }
    if (el.manualAddBtn) el.manualAddBtn.addEventListener("click", openManualAddModal);
    if (el.manualAddForm) {
      el.manualAddForm.addEventListener("submit", submitManualAdd);
    if (el.quickAddDb) el.quickAddDb.addEventListener("change", updateQuickAddControls);
    if (el.quickAddCancelBtn) el.quickAddCancelBtn.addEventListener("click", closeModal);
    if (el.quickAddSaveBtn) el.quickAddSaveBtn.addEventListener("click", submitQuickAdd);
    }
    if (el.maCancel) el.maCancel.addEventListener("click", closeModal);
    const attachBulkFlag = (buttons, field, value, label) => {
      for (const btn of buttons) {
        if (!btn) continue;
        btn.addEventListener("click", () => {
          closeOpenMenus();
          runBulkFlagChange(field, value, label);
        });
      }
    };
    attachBulkFlag([el.markDiscontinuedBtn, el.bulkMarkDiscontinuedBtn], "discontinued", 1, "discontinued");
    attachBulkFlag([el.clearDiscontinuedBtn, el.bulkClearDiscontinuedBtn], "discontinued", 0, "discontinued");
    attachBulkFlag([el.markManualBtn, el.bulkMarkManualBtn], "manually_populated", 1, "manually populated");
    attachBulkFlag([el.clearManualBtn, el.bulkClearManualBtn], "manually_populated", 0, "manually populated");
    if (el.moveToBulkBtn) el.moveToBulkBtn.addEventListener("click", () => { closeOpenMenus(); openBulkCatModal(); });
    if (el.exportSelCsvBulkBtn) el.exportSelCsvBulkBtn.addEventListener("click", () => { closeOpenMenus(); exportSelectedData("csv"); });
    if (el.exportSelJsonBulkBtn) el.exportSelJsonBulkBtn.addEventListener("click", () => { closeOpenMenus(); exportSelectedData("json"); });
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

    if (el.qtyPlusBtn) el.qtyPlusBtn.addEventListener("click", () => adjustSelectedQty(1));
    if (el.qtyMinusBtn) el.qtyMinusBtn.addEventListener("click", () => adjustSelectedQty(-1));
    if (el.bulkQtyBtn) el.bulkQtyBtn.addEventListener("click", openBulkQtyModal);
    if (el.bulkQtyCancel) el.bulkQtyCancel.addEventListener("click", closeModal);
    if (el.bulkQtyApply) el.bulkQtyApply.addEventListener("click", applyBulkQuantity);
    if (el.bulkQtyInput) el.bulkQtyInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); applyBulkQuantity(); }
    });
    if (el.bulkCatBtn) el.bulkCatBtn.addEventListener("click", openBulkCatModal);
    if (el.manageCatBtn) el.manageCatBtn.addEventListener("click", openManageCatModal);
    if (el.bulkCatCancel) el.bulkCatCancel.addEventListener("click", closeModal);
    if (el.bulkCatApply) el.bulkCatApply.addEventListener("click", applyBulkCategory);
    if (el.manageCatClose) el.manageCatClose.addEventListener("click", closeModal);
    if (el.coposPopulateBtn) el.coposPopulateBtn.addEventListener("click", () => {
      if (isAllDatabasesView()) {
        notice("All databases view is read-only — choose one aisle database to populate products from CoPOS.", true);
        return;
      }
      if (!window.CoposPopulate || !window.CoposPopulate.open) {
        notice("Populate from CoPOS is still loading — try again in a moment.", true);
        return;
      }
      window.CoposPopulate.open();
    });
    el.editBtn.addEventListener("click", editSelected);
    el.deleteBtn.addEventListener("click", deleteSelected);
    el.relookupBtn.addEventListener("click", relookupSelected);
    el.refreshBtn.addEventListener("click", async () => {
      try { await loadState(state.dbSlug); notice("Refreshed."); }
      catch (err) { notice(`Refresh failed: ${err.message}`, true); }
    });
    el.exportCsvBtn.addEventListener("click", () => exportData("csv"));
    el.exportJsonBtn.addEventListener("click", () => exportData("json"));
    if (el.exportSelCsvBtn) el.exportSelCsvBtn.addEventListener("click", () => exportSelectedData("csv"));
    if (el.exportSelJsonBtn) el.exportSelJsonBtn.addEventListener("click", () => exportSelectedData("json"));
    if (el.chipNotFoundBtn) el.chipNotFoundBtn.addEventListener("click", () => toggleQuickFilter("notfound"));
    if (el.showNotFoundBtn) el.showNotFoundBtn.addEventListener("click", () => toggleQuickFilter("notfound"));
    if (el.chipMissingBtn) el.chipMissingBtn.addEventListener("click", () => toggleQuickFilter("missing"));
    if (el.chipLowBtn) el.chipLowBtn.addEventListener("click", () => toggleQuickFilter("low"));
    if (el.chipNegativeBtn) el.chipNegativeBtn.addEventListener("click", () => toggleQuickFilter("negative"));
    if (el.chipDiscontinuedBtn) el.chipDiscontinuedBtn.addEventListener("click", () => toggleQuickFilter("discontinued"));
    if (el.clearFiltersBtn) el.clearFiltersBtn.addEventListener("click", () => {
      state.quickFilters.clear();
      writeLocal(QUICK_FILTERS_KEY, []);
      state.query = "";
      if (el.searchInput) el.searchInput.value = "";
      render();
    });

    el.addCatBtn.addEventListener("click", () => {
      state.modal = "cat";
      el.catName.value = "";
      el.catError.textContent = "";
      showModal(el.catModal);
      setTimeout(() => el.catName.focus(), 30);
    });

    el.newDbForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const label = el.newDbLabel.value.trim();
      if (!label) { el.newDbError.textContent = "Enter a database label."; return; }
      el.newDbError.textContent = "";
      try {
        const res = await api("/api/inventory/databases", {
          method: "POST", body: { label, op_id: opId() },
        });
        closeModal();
        await loadState(res.database.slug);
        notice(`Created database "${res.database.label}".`);
        focusScanInput(20);
      } catch (err) {
        el.newDbError.textContent = (err && err.offline)
          ? "Creating a database needs a connection."
          : (err.message || "Could not create database.");
      }
    });
    el.newDbCancel.addEventListener("click", closeModal);

    el.catForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const name = el.catName.value.trim();
      if (!name) { el.catError.textContent = "Enter a category name."; return; }
      el.catError.textContent = "";
      try {
        const res = await api("/api/inventory/categories", {
          method: "POST", body: { name, op_id: opId() },
        });
        if (!state.categories.some((c) => c.toLowerCase() === res.name.toLowerCase())) {
          state.categories.push(res.name);
          state.categories.sort((a, b) => a.localeCompare(b));
          render();
        }
        closeModal();
        notice(`Added category "${res.name}".`);
      } catch (err) {
        el.catError.textContent = (err && err.offline)
          ? "Adding a category needs a connection."
          : (err.message || "Could not add category.");
      }
    });
    el.catCancel.addEventListener("click", closeModal);

    el.productForm.addEventListener("submit", submitProductForm);
    el.pfSaveBtn.addEventListener("click", (ev) => submitProductForm(ev, false));
    el.pfCancelBtn.addEventListener("click", closeModal);
    el.pfRelookupBtn.addEventListener("click", relookupCurrent);
    el.manageDbClose.addEventListener("click", closeModal);

    for (const m of [el.productModal, el.manualAddModal, el.quickAddModal, el.newDbModal, el.manageDbModal, el.catModal, el.manageCatModal, el.bulkQtyModal, el.bulkCatModal, el.syncDataModal, el.passwordModal, el.anomaliesModal, el.undoModal, el.dqModal, el.dqPreviewModal, el.coposModal]) {
      if (m) m.addEventListener("click", (ev) => { if (ev.target === m) closeModal(); });
    }

    let keyBuf = [];
    let keyTimes = [];
    document.addEventListener("keydown", (ev) => {
      if (state.modal) {
        if (ev.key === "Escape") {
          if (state.modal === "inventoryAudit") cancelInventoryAudit();
          else if (state.modal === "conflict") { /* must choose keep or force */ }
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
      if (tgt === el.searchInput || tgt === el.dbSelect) return;
      if (tgt && /^(INPUT|TEXTAREA|SELECT)$/.test(tgt.tagName)) return;
      if (ev.key === "Enter") {
        if (keyBuf.length >= 8 && isRapid(keyTimes)) {
          const code = keyBuf.join("");
          keyBuf = [];
          keyTimes = [];
          ev.preventDefault();
          enqueueScan(code);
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

  function isMobileUI() {
    return document.body.classList.contains("is-mobile");
  }

  function focusScanInput(delay = 20) {
    if (isMobileUI()) return; // phones use the camera button; don't pop the keyboard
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
    applyMobileView();
  }

  function openCameraScanner() {
    if (!state.authed) return;
    if (!state.dbSlug) {
      notice("Create or select a database first.", true);
      return;
    }
    if (!window.CameraScanner || typeof window.CameraScanner.open !== "function") {
      notice("Camera scanning is not available in this browser.", true);
      return;
    }
    const perms = effectivePermissions();
    if (state.inventoryAuditMode && !perms.canAuditInventory) {
      notice("Your permission level cannot use Audit inventory mode.", true);
      return;
    }
    if (state.role === "readonly" && !state.auditMode && !state.inventoryAuditMode) {
      notice("Read-only accounts can only scan in Audit lost tags / Audit product catalog mode (shelf audit).", true);
      return;
    }
    if (!state.auditMode && !state.inventoryAuditMode && !perms.canWriteInventory) {
      notice("Your permission level cannot add inventory — turn on Audit product catalog mode to scan.", true);
      return;
    }
    const single = state.inventoryAuditMode;
    const auditMode = state.auditMode;
    const hint = single
      ? "Hold barcode in frame — next: units on hand"
      : (auditMode === "lost"
        ? "Audit lost tags: scan known catalog items; unknown UPCs skipped"
        : (auditMode === "product"
          ? "Audit product catalog: new UPCs added once; existing ignored"
          : "Hold barcode in frame; scans add up — tap Done"));
    const title = single
      ? "Audit units on hand"
      : (auditMode === "lost"
        ? "Audit lost tags"
        : (auditMode === "product" ? "Audit product catalog" : "Scan for inventory"));
    window.CameraScanner.open({
      title,
      hint,
      mode: single ? "single" : "continuous",
      onDetect: (code) => { enqueueScan(code); },
      onClose: (reason) => {
        if (reason !== "detected" && state.authed) focusScanInput(30);
      },
    });
  }

  function cacheElements() {
    const ids = [
      "loginView", "loginForm", "loginUsername", "loginPassword", "loginError",
      "changePwForm", "newPassword", "newPasswordConfirm", "changePwError", "changePwSub",
      "appView", "stats", "logoutBtn", "dbSelect", "newDbBtn", "manageDbBtn", "syncDataBtn",
      "userBadge", "changePwBtn", "activityPanel", "activityList",
      "passwordModal", "passwordWho", "pmNewPassword", "pmConfirmPassword", "pmError", "pmCancel", "pmSave",
      "conflictModal", "conflictMessage", "conflictMeta", "conflictFields", "conflictError", "conflictKeepBtn", "conflictForceBtn",
      "auditLostBtn", "auditProductBtn", "inventoryAuditBtn", "anomaliesBtn", "resetAuditBtn", "undoBtn", "editBtn", "manualAddBtn", "qtyPlusBtn", "qtyMinusBtn",
      "markDiscontinuedBtn", "clearDiscontinuedBtn", "markManualBtn", "clearManualBtn",
      "bulkMenu", "bulkCategoryMenu", "bulkCategorySelect", "bulkCategoryList",
      "bulkMarkDiscontinuedBtn", "bulkClearDiscontinuedBtn", "bulkMarkManualBtn", "bulkClearManualBtn",
      "moveToBulkBtn", "exportSelCsvBulkBtn", "exportSelJsonBulkBtn",
      "manualAddModal", "manualAddForm", "maUpc", "maTitle", "maBrand", "maVendor", "maCategory", "maSize",
      "quickAddModal", "quickAddMessage", "quickAddDb", "quickAddError", "quickAddSaveBtn", "quickAddCancelBtn",
      "maSrp", "maCost", "maShelf", "maBack", "maQuantity", "maDiscontinued", "maManuallyPopulated",
      "maDescription", "maError", "maCancel", "maSave",
      "columnsMenu", "columnsPanel",
      "bulkQtyBtn", "deleteBtn", "relookupBtn", "coposPopulateBtn", "coposModal", "bulkCatBtn", "manageCatBtn", "addCatBtn", "refreshBtn", "exportCsvBtn", "exportJsonBtn",
      "exportSelCsvBtn", "exportSelJsonBtn", "chipNotFoundBtn", "showNotFoundBtn", "chipMissingBtn", "chipLowBtn", "chipNegativeBtn", "chipDiscontinuedBtn", "clearFiltersBtn", "matchCount",
      "bulkQtyModal", "bulkQtyInfo", "bulkQtyInput", "bulkQtyError", "bulkQtyCancel", "bulkQtyApply",
      "bulkCatModal", "bulkCatInfo", "bulkCatSelect", "bulkCatDiscSelect", "bulkCatError", "bulkCatCancel", "bulkCatApply",
      "manageCatModal", "manageCatList", "manageCatError", "manageCatClose",
      "undoModal", "undoWho", "undoList", "undoEmpty", "undoError", "undoCancelBtn", "undoApplyBtn",
      "dataQualityBtn", "dqModal", "dqSummary", "dqSearch", "dqBulkBtn", "dqRefreshBtn", "dqCloseBtn",
      "dqTabDuplicates", "dqTabMissing", "dqTabGs1", "dqTabCounts", "dqBody", "dqNotice",
      "dqPreviewModal", "dqPreviewTitle", "dqPreviewCloseBtn", "dqPreviewSource", "dqPreviewFields",
      "dqPreviewScopes", "dqPreviewRunBtn", "dqPreviewNotice", "dqPreviewTable", "dqPreviewBody",
      "dqPreviewSelectAll", "dqPreviewClear", "dqPreviewApplyBtn",
      "auditLegend", "auditMissingLegend", "auditNewLegend", "auditLegendCounts",
      "anomaliesModal", "anomaliesSummary",
      "anomaliesMissingTitle", "anomaliesMissingBody", "anomaliesMissingEmpty", "anomaliesMissingWrap",
      "anomaliesNewTitle", "anomaliesNewBody", "anomaliesNewEmpty", "anomaliesNewWrap",
      "anomaliesResetBtn", "anomaliesCloseBtn",
      "cameraScanBtn", "mobileSortSelect", "mobileSortDirBtn", "mobileViewToggle", "mobileCardsBtn", "mobileTableBtn",
      "syncDataModal", "syncDataInfo", "syncDataError", "syncDataStatus", "syncDataRun", "syncDataCancel",
      "scanInput", "scanBtn", "queueHint", "searchInput", "notice",
      "headRow", "entriesTable", "entriesBody", "emptyState",
      "productModal", "productModalTitle", "productModalUpc", "productModalMeta",
      "productForm", "pfTitle", "pfBrand", "pfVendor", "pfCategory",
      "pfGpc", "pfSize", "pfImage", "pfSrp", "pfCost", "pfShelf", "pfBack",
      "pfQuantity", "pfDiscontinued", "pfManuallyPopulated", "pfStockWarning",
      "pfDescription", "pfError",
      "pfRelookupBtn", "pfCancelBtn", "pfSaveBtn", "pfSaveCloseBtn",
      "newDbModal", "newDbForm", "newDbLabel", "newDbError", "newDbCancel",
      "manageDbModal", "manageDbList", "manageDbError", "manageDbClose",
      "catModal", "catForm", "catName", "catError", "catCancel",
      "inventoryAuditModal", "inventoryAuditMeta", "inventoryAuditQty",
      "inventoryAuditError", "inventoryAuditSave", "inventoryAuditCurrent",
      "inventoryAuditSpoilageStock", "inventoryAuditStepEntry",
      "inventoryAuditStepConfirm", "inventoryAuditStepSpoilage",
      "inventoryAuditCancelEntryBtn", "inventoryAuditConfirmSummary",
      "inventoryAuditConfirmWarning", "inventoryAuditConfirmError",
      "inventoryAuditBack", "inventoryAuditConfirmCancelBtn",
      "inventoryAuditConfirmSave", "inventoryAuditSpoilageMessage",
      "inventoryAuditSpoilageLink", "inventoryAuditSpoilageClose",
      "offlineBanner",
    ];
    for (const id of ids) el[id] = $(id);
    el.manageDbModal = $("manageDbModal");
    el.productModal = $("productModal");
    el.entriesBody = $("entriesBody");
    el.headRow = $("headRow");
  }

  async function init() {
    cacheElements();
    state.auditMarks = readLocal(AUDIT_MARKS_KEY, {});
    if (!state.auditMarks || typeof state.auditMarks !== "object" || Array.isArray(state.auditMarks)) {
      state.auditMarks = {};
    }
    state.mobileView = readLocal(MOBILE_VIEW_KEY, "cards") === "table" ? "table" : "cards";
    const savedQuick = readLocal(QUICK_FILTERS_KEY, []);
    state.quickFilters = new Set(
      Array.isArray(savedQuick)
        ? savedQuick.filter((k) => ["notfound", "missing", "low", "negative", "discontinued"].includes(k))
        : []);
    const savedWidths = readLocal(COLUMN_WIDTHS_KEY, {});
    state.columnWidths = savedWidths && typeof savedWidths === "object" && !Array.isArray(savedWidths)
      ? savedWidths : {};
    restoreColumnPrefs();
    buildHeader();
    buildColumnsMenu();
    initMobileCamera();
    populateMobileSort();
    applyMobileView();
    bindEvents();
    setAuditMode(false, false);
    setInventoryAuditMode(false, false);
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
    const map = readLocal(CACHE_KEY, {});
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
      else if (Object.keys(map).length) enterOfflineFromMap(map);
      else showLoginView();
    } catch (err) {
      if (err && err.offline && Object.keys(map).length) {
        enterOfflineFromMap(map);
      } else {
        setOffline(Boolean(navigator.onLine === false));
        showLoginView();
        el.loginError.textContent = err.message || "Could not reach the server.";
      }
    }
    window.addEventListener("wf-session", () => applyPermissions());
    window.addEventListener("online", () => {
      setOffline(false);
      flushOutbox().then(() => loadState(state.dbSlug)).catch(() => {});
      scheduleQueuePoll(400);
    });
    window.addEventListener("offline", () => setOffline(true));
    setInterval(async () => {
      if (!state.authed || state.modal || document.hidden || state.scanning || state.scanQueue.length) return;
      try { await loadState(state.dbSlug); } catch (_) { /* keep local */ }
      loadActivity();
    }, 30000);
  }

  // Hooks for module-based tools (Populate from CoPOS).
  window.InventoryApp = {
    api,
    opId,
    notify: notice,
    getCoposContext() {
      const p = effectivePermissions();
      const allView = isAllDatabasesView();
      const selected = [];
      if (!allView && state.dbSlug) {
        for (const product of state.products || []) {
          if (!product || !product.upc) continue;
          if (state.selectedUpcs.has(product.upc)) {
            selected.push({ upc: product.upc, db_slug: state.dbSlug, title: product.title || "" });
          }
        }
      }
      return {
        dbSlug: allView ? "" : (state.dbSlug || ""),
        dbLabel: allView ? "" : dbLabel(state.dbSlug),
        databases: (state.databases || [])
          .filter((d) => d && d.slug && !d.deleted)
          .map((d) => ({ slug: d.slug, label: d.label || d.slug })),
        selected,
        categories: (state.categories || []).slice(),
        permissions: p,
        role: state.role,
        offlineMode: Boolean(state.offlineMode),
      };
    },
    openCoposModal() {
      state.modal = "copos";
      showModal(el.coposModal);
    },
    closeCoposModal() {
      if (state.modal === "copos") closeModal();
      else if (el.coposModal) el.coposModal.classList.add("hidden");
    },
    async refreshAfterCopos() {
      if (!state.authed) return;
      try { await loadState(state.dbSlug); } catch (_) { /* keep current */ }
    },
  };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
