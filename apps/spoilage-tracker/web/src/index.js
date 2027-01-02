// Spoilage Tracker — unified Cloudflare Worker router (spoilage + inventory + sync).

import {
  json, apiError, readJson, SESSION_TTL_SECONDS,
  sessionCookieHeader, timingSafeEqual, bearerToken, getAuth, permissionsFor, hasPermission, canAccessAisle,
} from "./util.js";
import * as spoilage from "./spoilage.js";
import * as stockParity from "./stock_parity.js";
import * as coposAmend from "./copos_amend.js";
import * as inv from "./inventory.js";
import * as invprod from "./inventory_products.js";
import * as sync from "./sync.js";
import * as users from "./users.js";
import * as daily from "./daily_email.js";
import * as history from "./history.js";
import * as dataQuality from "./data_quality.js";
import * as coposSim from "./copos_sim.js";
import * as coposBridge from "./copos_bridge.js";
import * as coposDailyMovement from "./copos_daily_movement.js";
import * as coposDailyClose from "./copos_daily_close.js";
import * as coposSellByRisk from "./sell_by_risk.js";
import * as coposCountReconcile from "./count_reconcile.js";
import * as coposPriceSync from "./price_sync.js";
import * as mappingRegistry from "./mapping_registry.js";
import * as dataQualityInbox from "./data_quality_inbox.js";
import * as opsLedger from "./ops_ledger.js";
import * as scenarioLab from "./scenario_lab.js";
import * as replenishment from "./replenishment.js";
import * as analytics from "./analytics.js";
import * as coposLookup from "./copos_lookup.js";
import * as workflow from "./workflow.js";
import * as priceBatches from "./price_batches.js";
import * as categoryChanges from "./category_changes.js";
import { logSiteAccess, pageLabelForPath, handleAccessLog } from "./access_log.js";

async function runScheduledTask(env) {
  // Shared by the native scheduled() trigger and the protected /api/run-cron
  // endpoint used by external schedulers when Cloudflare cron is unavailable.
  const lookupDrain = await invprod.drainLookupQueue(env, { limit: 3 });
  const priceAutoApply = await priceBatches.applyDuePriceBatches(env);
  let dailyEmail = null;
  try {
    dailyEmail = await daily.runScheduledDailyEmail(env);
  } catch (err) {
    dailyEmail = {
      ok: false, sent: false, error: "daily_email_failed",
      message: String(err && err.message ? err.message : err),
    };
  }
  return { lookupDrain, priceAutoApply, dailyEmail };
}

async function handleRunCron(request, env, ctx) {
  if (!env.CRON_SECRET) {
    return apiError("server_not_configured",
      "CRON_SECRET is not set on the Worker.", 503);
  }
  const expected = `Bearer ${env.CRON_SECRET}`;
  const supplied = request.headers.get("Authorization") || "";
  if (!timingSafeEqual(supplied, expected)) {
    return apiError("unauthorized", "Unauthorized.", 401);
  }
  const task = runScheduledTask(env);
  if (ctx && typeof ctx.waitUntil === "function") {
    ctx.waitUntil(task);
    return json({ ok: true, triggered: true, task: "lookup-queue-drain" });
  }
  const result = await task;
  return json({ ok: true, triggered: true, task: "lookup-queue-drain", result });
}

async function handleApi(request, env, url, ctx) {
  const method = request.method.toUpperCase();
  const path = url.pathname.replace(/\/+$/, "") || "/";
  const forbid = (msg = "Your permission level does not allow this action.") =>
    apiError("forbidden", msg, 403);

  // --- public routes -------------------------------------------------------
  if (path === "/api/health" && method === "GET") {
    return json({ ok: true, service: "spoilage-tracker", time: new Date().toISOString() });
  }
  if (path === "/api/login" && method === "POST") {
    return users.handleLogin(request, env);
  }
  if (path === "/api/logout" && method === "POST") {
    return json({ ok: true }, 200, {
      "Set-Cookie": sessionCookieHeader(request, "", 0),
    });
  }
  if (path === "/api/session" && method === "GET") {
    return users.handleSession(request, env);
  }
  if (path === "/api/run-cron" && (method === "GET" || method === "POST")) {
    return handleRunCron(request, env, ctx);
  }
  if (path === "/api/run-daily-email" && (method === "GET" || method === "POST")) {
    return daily.handleRunDailyEmail(request, env, url);
  }

  // --- everything below needs a session cookie or the machine SYNC_TOKEN ----
  const auth = await getAuth(request, env);
  if (!auth) {
    return apiError("unauthorized", "Login required.", 401);
  }
  if (auth.must_change_password) {
    if (path === "/api/change-password" && method === "POST") {
      return users.handleChangePassword(request, env, auth);
    }
    return apiError("must_change_password",
      "Set a new password before using the tools.", 403);
  }
  if (path === "/api/change-password" && method === "POST") {
    return users.handleChangePassword(request, env, auth);
  }
  if (path === "/api/activity" && method === "GET") {
    return users.handleActivityList(env, url, auth);
  }
  if (path === "/api/admin/access-log" && method === "GET") {
    if (auth.role !== "admin" || auth.via === "token") {
      return forbid("Only signed-in admin accounts can view the site access log.");
    }
    return handleAccessLog(env, url, auth);
  }
  if (path === "/api/users" && method === "GET") {
    if (!auth.permissions.canManageUsers) return forbid();
    return users.handleListUsers(env);
  }
  // --- multi-user workflow (tasks, notes/@mentions, inbox, roles/aisles) ----
  if (path === "/api/workflow/users" && (method === "GET" || method === "POST")) {
    return workflow.handleWorkflowUsers(request, env, auth, url);
  }
  const wfUserMatch = /^\/api\/workflow\/users\/(\d+)$/.exec(path);
  if (wfUserMatch) {
    return workflow.handleWorkflowUsers(request, env, auth, url);
  }
  if (path === "/api/workflow/directory" && method === "GET") {
    return workflow.handleWorkflowDirectory(env);
  }
  if (path === "/api/workflow/tasks" && (method === "GET" || method === "POST")) {
    return workflow.handleWorkflowTasks(request, env, auth, url);
  }
  if (/^\/api\/workflow\/tasks\/\d+$/.test(path)) {
    return workflow.handleWorkflowTasks(request, env, auth, url);
  }
  if (path === "/api/workflow/notes" && (method === "GET" || method === "POST")) {
    return workflow.handleWorkflowNotes(request, env, auth, url);
  }
  if (/^\/api\/workflow\/notes\/\d+$/.test(path)) {
    return workflow.handleWorkflowNotes(request, env, auth, url);
  }
  if (path === "/api/workflow/inbox/read" && method === "POST") {
    return workflow.handleWorkflowInbox(request, env, auth, url);
  }
  if (path === "/api/workflow/inbox" && (method === "GET" || method === "POST")) {
    return workflow.handleWorkflowInbox(request, env, auth, url);
  }
  if (path === "/api/price-batches" && (method === "GET" || method === "POST")) {
    return priceBatches.handlePriceBatches(request, env, auth, url);
  }
  if (/^\/api\/price-batches\/\d+(\/(approve|apply|rollback))?$/.test(path)) {
    return priceBatches.handlePriceBatches(request, env, auth, url);
  }
  if (path === "/api/category-changes" && (method === "GET" || method === "POST")) {
    return categoryChanges.handleCategoryChanges(request, env, auth, url);
  }
  if (path === "/api/category-changes/audit" && method === "GET") {
    return categoryChanges.handleCategoryChanges(request, env, auth, url);
  }
  if (path === "/api/category-changes/preview" && method === "POST") {
    return categoryChanges.handleCategoryChanges(request, env, auth, url);
  }
  if (/^\/api\/category-changes\/\d+\/(approve|reject)$/.test(path)) {
    return categoryChanges.handleCategoryChanges(request, env, auth, url);
  }
  if (path === "/api/history") {
    if (method !== "GET") return apiError("method_not_allowed", "Method not allowed.", 405);
    if (String(url.searchParams.get("app") || "").toLowerCase() === "inventory") {
      const scope = String(url.searchParams.get("scope") || "").trim();
      if (scope && !canAccessAisle(auth, scope, "read")) return forbid("You do not have access to this aisle database.");
    }
    return history.handleHistoryList(env, url, auth);
  }
  if (path === "/api/inventory/undo") {
    if (method !== "POST") return apiError("method_not_allowed", "Method not allowed.", 405);
    if (!auth.permissions.canWriteInventory) return forbid();
    return invprod.handleUndoInventory(request, env, url, auth);
  }
  if (path === "/api/spoilage/undo") {
    if (method !== "POST") return apiError("method_not_allowed", "Method not allowed.", 405);
    if (!auth.permissions.canWriteSpoilage) return forbid();
    return spoilage.handleUndoSpoilage(request, env, auth);
  }

  // --- spoilage -------------------------------------------------------------
  if (path === "/api/meta" && method === "GET") return spoilage.handleMeta(env);
  if (path === "/api/reference/catalog" && method === "GET") return spoilage.handleCatalog(env);
  if (path === "/api/spoilage/stock" && method === "GET") {
    return stockParity.handleSpoilageStock(env, url);
  }
  if (path === "/api/expirations" && method === "GET") {
    return spoilage.handleListEntries(env, url);
  }
  if (path === "/api/expirations/trash" && method === "GET") {
    return spoilage.handleListTrash(env);
  }
  if (path === "/api/expirations/trash/restore" && method === "POST") {
    if (!auth.permissions.canDeleteSpoilage) {
      return forbid("Admin permission is required to restore a deleted entry.");
    }
    return spoilage.handleRestoreTrash(request, env, auth);
  }
  if (path === "/api/expirations" && method === "POST") {
    if (!auth.permissions.canWriteSpoilage) return forbid();
    return spoilage.handleCreateEntry(request, env, auth);
  }
  if (path === "/api/expirations/check" && method === "POST") {
    if (!auth.permissions.canWriteSpoilage) return forbid();
    if (!hasPermission(auth, "canResetStock")) {
      return forbid("Your account does not have permission to reset or override stock counts.");
    }
    return spoilage.handleInventoryCheck(request, env, auth);
  }
  if (path === "/api/expirations/backstock-move" && method === "POST") {
    if (!auth.permissions.canWriteSpoilage) return forbid();
    return spoilage.handleBackstockMove(request, env, auth);
  }
  if (path === "/api/expirations/note" && method === "POST") {
    if (!auth.permissions.canWriteSpoilage) return forbid();
    return spoilage.handleSetEntryNote(request, env, auth);
  }
  if (path === "/api/expirations/audit-stock" && method === "POST") {
    if (!auth.permissions.canAuditStock || !hasPermission(auth, "canResetStock")) {
      return forbid("Your account needs Audit stock and Reset/override stock permissions to audit stock.");
    }
    return spoilage.handleAuditStock(request, env, auth);
  }
  if (path === "/api/sync/spoilage" && method === "POST") {
    if (!auth.permissions.canWriteSpoilage) return forbid();
    return spoilage.handleSyncSpoilage(request, env, auth);
  }
  const expMatch = /^\/api\/expirations\/(\d+)$/.exec(path);
  if (expMatch) {
    const id = Number(expMatch[1]);
    if (method === "PATCH") {
      if (!auth.permissions.canWriteSpoilage) return forbid();
      return spoilage.handleUpdateEntry(request, env, id, auth);
    }
    if (method === "DELETE") {
      if (!auth.permissions.canDeleteSpoilage) return forbid();
      return spoilage.handleDeleteEntry(request, env, id, auth);
    }
    return apiError("method_not_allowed", "Method not allowed.", 405);
  }
  if (path.startsWith("/api/products/") && method === "GET") {
    let upc;
    try { upc = decodeURIComponent(path.slice("/api/products/".length)); }
    catch (_) { return apiError("bad_request", "Invalid URL encoding.", 400); }
    return spoilage.handleProductLookup(env, upc);
  }
  if (path === "/api/report" && method === "GET") return spoilage.handleReport(env, url);
  if (path === "/api/report/recipients") {
    if (!auth.permissions.canManageRecipients) {
      return forbid("Admin permission is required to manage report recipients.");
    }
    return daily.handleReportRecipients(request, env, auth, url);
  }
  if (path === "/api/report/send-email" && method === "POST") {
    if (!auth.permissions.canSendReportEmail) {
      return forbid("Admin permission is required to send the report email.");
    }
    return daily.handleSendReportEmail(request, env, auth, url);
  }
  if (path === "/api/report/mark-sent" && method === "POST") {
    if (!auth.permissions.canSendReportEmail) {
      return forbid("Admin permission is required to send the report email.");
    }
    return daily.handleMarkReportSent(request, env, auth, url);
  }

  // --- inventory -----------------------------------------------------------
  if (path === "/api/inventory/state" && method === "GET") {
    return inv.handleInventoryState(env, url, auth);
  }
  if (path === "/api/inventory/data-quality" && method === "GET") {
    return dataQuality.handleDataQuality(env, auth);
  }
  if (path === "/api/inventory/enrich/preview" && method === "POST") {
    if (!auth.permissions.canWriteInventory) return forbid();
    return dataQuality.handleEnrichPreview(request, env, auth);
  }
  if (path === "/api/inventory/databases" && method === "POST") {
    if (!auth.permissions.canManageDatabases) return forbid();
    return inv.handleCreateDatabase(request, env, auth);
  }
  if (path === "/api/inventory/categories") {
    if (method === "POST") {
      if (!auth.permissions.canAddCategory) return forbid();
      return inv.handleAddCategory(request, env, auth);
    }
    if (method === "PATCH") {
      if (!auth.permissions.canAddCategory) return forbid();
      return inv.handleRenameCategory(request, env, auth);
    }
    if (method === "DELETE") {
      if (!auth.permissions.canAddCategory) return forbid();
      return inv.handleDeleteCategory(request, env, auth);
    }
    return apiError("method_not_allowed", "Method not allowed.", 405);
  }
  if (path === "/api/inventory/scan" && method === "POST") {
    const resp = await invprod.handleScan(request, env, auth);
    if (resp.ok && ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(invprod.drainLookupQueue(env, { limit: 1 }));
    }
    return resp;
  }
  if (path === "/api/inventory/relookup" && method === "POST") {
    if (!auth.permissions.canRelookup) return forbid();
    return invprod.handleRelookup(request, env, auth);
  }
  if (path === "/api/inventory/queue" && method === "GET") {
    return invprod.handleQueueStatus(env, auth);
  }
  if (path === "/api/inventory/queue/drain" && method === "GET") {
    return apiError("method_not_allowed", "Method not allowed.", 405);
  }
  if (path === "/api/inventory/queue/drain") {
    if (method !== "POST") return apiError("method_not_allowed", "Method not allowed.", 405);
    if (!auth.permissions.canWriteInventory) return forbid();
    return invprod.handleDrainQueue(request, env, url, auth);
  }
  const dbMatch = /^\/api\/inventory\/databases\/([^/]+)(?:\/(clear|copy))?$/.exec(path);
  if (dbMatch) {
    let slug;
    try { slug = decodeURIComponent(dbMatch[1]); }
    catch (_) { return apiError("bad_request", "Invalid URL encoding.", 400); }
    const action = dbMatch[2] || "";
    if ((action === "clear" && method === "POST") ||
        (action === "copy" && method === "POST") ||
        (!action && method === "PATCH") ||
        (!action && method === "DELETE")) {
      if (!auth.permissions.canManageDatabases) return forbid();
    }
    if (action === "clear" && method === "POST") return inv.handleClearDatabase(request, env, slug, auth);
    if (action === "copy" && method === "POST") return inv.handleCopyDatabase(request, env, slug, auth);
    if (!action && method === "PATCH") return inv.handleRenameDatabase(request, env, slug, auth);
    if (!action && method === "DELETE") return inv.handleDeleteDatabase(request, env, slug, auth);
    return apiError("method_not_allowed", "Method not allowed.", 405);
  }
  if (path === "/api/inventory/products/quantity-batch" && method === "POST") {
    if (!auth.permissions.canWriteInventory) return forbid();
    return invprod.handleBulkQuantityBatch(request, env, auth);
  }
  if (path === "/api/inventory/products" && method === "POST") {
    if (!auth.permissions.canWriteInventory) return forbid();
    if (!hasPermission(auth, "canCreateProducts")) {
      return forbid("Your account does not have permission to create new products.");
    }
    return invprod.handleCreateProduct(request, env, auth);
  }
  const moveMatch = /^\/api\/inventory\/products\/([^/]+)\/move$/.exec(path);
  if (moveMatch) {
    let upc;
    try { upc = decodeURIComponent(moveMatch[1]); }
    catch (_) { return apiError("bad_request", "Invalid URL encoding.", 400); }
    if (method !== "POST") return apiError("method_not_allowed", "Method not allowed.", 405);
    if (!auth.permissions.canEditProductMetadata) return forbid("Manager or admin permission is required to move products between databases.");
    return invprod.handleMoveProduct(request, env, upc, url, auth);
  }
      const restoreMatch = /^\/api\/inventory\/products\/([^/]+)\/restore$/.exec(path);
  if (restoreMatch) {
    let upc;
    try { upc = decodeURIComponent(restoreMatch[1]); }
    catch (_) { return apiError("bad_request", "Invalid URL encoding.", 400); }
    if (method !== "POST") return apiError("method_not_allowed", "Method not allowed.", 405);
    if (!auth.permissions.canDeleteInventory) return forbid();
    return invprod.handleRestoreProduct(request, env, upc, url, auth);
  }
  const prodMatch = /^\/api\/inventory\/products\/([^/]+)$/.exec(path);
  if (prodMatch) {
    let upc;
    try { upc = decodeURIComponent(prodMatch[1]); }
    catch (_) { return apiError("bad_request", "Invalid URL encoding.", 400); }
    if (method === "PATCH") {
      if (!(auth.permissions.canWriteInventory || auth.permissions.canEditProductMetadata
            || auth.permissions.canAmendInventory)) return forbid();
      return invprod.handleUpdateProduct(request, env, upc, url, auth);
    }
    if (method === "DELETE") {
      if (!auth.permissions.canDeleteInventory) return forbid();
      return invprod.handleDeleteProduct(request, env, upc, url, auth);
    }
    return apiError("method_not_allowed", "Method not allowed.", 405);
  }

  // --- sync (change feed + bulk inventory import) ---------------------------
  if (path === "/api/sync/changes" && method === "GET") {
    if (!auth.permissions.canSyncWrite) return forbid("Admin permission is required to sync data.");
    return sync.handleSyncChanges(env, url);
  }
  if (path === "/api/sync/inventory" && method === "POST") {
    if (!auth.permissions.canSyncWrite) return forbid();
    return sync.handleSyncInventory(request, env, auth);
  }
  if (path === "/api/sync/inventory/export" && method === "GET") {
    if (!auth.permissions.canSyncWrite) return forbid("Admin permission is required to export sync data.");
    return sync.handleSyncInventoryExport(env);
  }
  if (path === "/api/sync/inventory/add" && method === "POST") {
    if (!auth.permissions.canSyncWrite) return forbid();
    return sync.handleSyncInventoryAdd(request, env, auth);
  }
  if (path === "/api/sync/inventory/override" && method === "POST") {
    if (!auth.permissions.canSyncWrite) return forbid();
    return sync.handleSyncInventoryOverride(request, env, auth);
  }
  if (path === "/api/sync/inventory/lookup" && method === "POST") {
    if (!auth.permissions.canSyncWrite) return forbid();
    return sync.handleSyncInventoryLookup(request, env, auth);
  }

  // --- replenishment & par suggestions (/api/replenishment) ---------------------
  if (path === "/api/replenishment" && method === "GET") {
    return replenishment.handleReplenishment(env, url, auth);
  }

  // --- read-only analytics dashboard (/api/analytics + ad-block-safe alias) -----
  if ((path === "/api/analytics" || path === "/api/report-summary") && method === "GET") {
    return analytics.handleAnalytics(env, url, auth);
  }

  // --- scenario lab (/api/scenario-lab) -----------------------------------------
  if (path === "/api/scenario-lab" && method === "GET") {
    return scenarioLab.handleScenarioLabGet(env, auth);
  }
  if (path === "/api/scenario-lab/preview" && method === "POST") {
    return scenarioLab.handleScenarioLabPreview(request, env, auth);
  }
  if (path === "/api/scenario-lab/save" && method === "POST") {
    return scenarioLab.handleScenarioLabSave(request, env, auth);
  }
  if (path === "/api/scenario-lab/runs" && (method === "GET" || method === "DELETE")) {
    return scenarioLab.handleScenarioLabRuns(request, env, url, auth, method);
  }

  // --- unified operations ledger (/api/ops-ledger) -----------------------------
  if (path === "/api/ops-ledger" && method === "GET") {
    return opsLedger.handleOpsLedgerGet(env, url, auth);
  }
  if (path === "/api/ops-ledger/sync" && method === "POST") {
    return opsLedger.handleOpsLedgerSync(env, auth);
  }
  if (path === "/api/ops-ledger/record" && method === "POST") {
    return opsLedger.handleOpsLedgerRecord(request, env, auth);
  }

  // --- data-quality work inbox (/api/data-quality/inbox) ----------------------
  if (path === "/api/data-quality/inbox" && method === "GET") {
    return dataQualityInbox.handleDataQualityInbox(env, url, auth);
  }
  if (path === "/api/data-quality/inbox/sync" && method === "POST") {
    return dataQualityInbox.handleDataQualitySync(request, env, auth);
  }
  if (path === "/api/data-quality/inbox/dismiss" && (method === "POST" || method === "DELETE")) {
    return dataQualityInbox.handleDataQualityDismiss(request, env, auth);
  }

  // --- shared mapping registry (/api/mapping-registry) ------------------------
  if (path === "/api/mapping-registry" && method === "GET") {
    return mappingRegistry.handleRegistryGet(env, url, auth);
  }
  const registryAction = /^\/api\/mapping-registry\/(category|location|alias|provenance|settings|import)$/.exec(path);
  if (registryAction && (method === "POST" || method === "DELETE")) {
    const actionUrl = new URL(url.href);
    actionUrl.searchParams.set("action", registryAction[1]);
    return mappingRegistry.handleRegistryWrite(request, env, actionUrl, auth);
  }
  if (path === "/api/mapping-registry/action" && (method === "POST" || method === "DELETE")) {
    return mappingRegistry.handleRegistryWrite(request, env, url, auth);
  }

  // --- CoPOS simulator + bridge (/co-pos area) ------------------------------
  if (path.startsWith("/api/copos/")) {
    if (path === "/api/copos/sim/state" && method === "GET") {
      return coposSim.handleSimState(env, url);
    }
    if (path === "/api/copos/sim/items") {
      if (method === "GET") return coposSim.handleSimItems(env, url);
      if (method === "POST") return coposSim.handleSimItemSave(request, env, auth);
      return apiError("method_not_allowed", "Method not allowed.", 405);
    }
    const simItemMatch = /^\/api\/copos\/sim\/items\/([^/]+)$/.exec(path);
    if (simItemMatch) {
      let code;
      try { code = decodeURIComponent(simItemMatch[1]); }
      catch (_) { return apiError("bad_request", "Invalid URL encoding.", 400); }
      if (method === "GET") return coposSim.handleSimItemGet(env, url, code);
      if (method === "DELETE") return coposSim.handleSimItemDelete(env, auth, code);
      return apiError("method_not_allowed", "Method not allowed.", 405);
    }
    if (path === "/api/copos/sim/categories") {
      if (method === "GET") return coposSim.handleSimCategories(env, url);
      if (method === "POST") return coposSim.handleSimCategorySave(request, env, auth);
      return apiError("method_not_allowed", "Method not allowed.", 405);
    }
    const simCatMatch = /^\/api\/copos\/sim\/categories\/([^/]+)$/.exec(path);
    if (simCatMatch) {
      if (method !== "DELETE") return apiError("method_not_allowed", "Method not allowed.", 405);
      let code;
      try { code = decodeURIComponent(simCatMatch[1]); }
      catch (_) { return apiError("bad_request", "Invalid URL encoding.", 400); }
      return coposSim.handleSimCategoryDelete(env, auth, code);
    }
    if (path === "/api/copos/sim/locations") {
      if (method === "GET") return coposSim.handleSimLocations(env, url);
      if (method === "POST") return coposSim.handleSimLocationSave(request, env, auth);
      return apiError("method_not_allowed", "Method not allowed.", 405);
    }
    const simLocMatch = /^\/api\/copos\/sim\/locations\/([^/]+)$/.exec(path);
    if (simLocMatch) {
      if (method !== "DELETE") return apiError("method_not_allowed", "Method not allowed.", 405);
      let code;
      try { code = decodeURIComponent(simLocMatch[1]); }
      catch (_) { return apiError("bad_request", "Invalid URL encoding.", 400); }
      return coposSim.handleSimLocationDelete(env, auth, code);
    }
    if (path === "/api/copos/sim/meta") {
      if (method !== "POST") return apiError("method_not_allowed", "Method not allowed.", 405);
      return coposSim.handleSimMetaSave(request, env, auth);
    }
    if (path === "/api/copos/sim/count" && method === "POST") {
      return coposSim.handleSimCount(request, env, auth);
    }
    if (path === "/api/copos/sim/counts" && method === "GET") {
      return coposSim.handleSimCountsList(env, url);
    }
    if (path === "/api/copos/sim/sale" && method === "POST") {
      return coposSim.handleSimSale(request, env, auth);
    }
    if (path === "/api/copos/sim/report" && method === "GET") {
      return coposSim.handleSimReport(env, url);
    }
    if (path === "/api/copos/sim/export" && method === "GET") {
      return coposSim.handleSimExport(request, env, url, auth);
    }
    if (path === "/api/copos/sim/import/rows" && method === "POST") {
      return coposSim.handleSimImportRows(request, env, auth);
    }
    if (path === "/api/copos/sim/import/categories" && method === "POST") {
      return coposSim.handleSimImportCategories(request, env, auth);
    }
    if (path === "/api/copos/sim/import/counts" && method === "POST") {
      return coposSim.handleSimImportCounts(request, env, auth);
    }
    if (path === "/api/copos/sim/import/sale" && method === "POST") {
      return coposSim.handleSimImportSale(request, env, auth);
    }
    if (path === "/api/copos/sim/import/locations" && method === "POST") {
      return coposSim.handleSimImportLocations(request, env, auth);
    }
    if (path === "/api/copos/sim/merge/items" && method === "POST") {
      return coposSim.handleSimMergeItems(request, env, auth);
    }
    if (path === "/api/copos/sim/merge/categories" && method === "POST") {
      return coposSim.handleSimMergeCategories(request, env, auth);
    }
    if (path === "/api/copos/sim/replace-text" && method === "POST") {
      return coposSim.handleSimReplaceText(request, env, auth);
    }
    if (path === "/api/copos/sim/departments" && method === "GET") {
      return coposSim.handleSimDepartments(env, url);
    }
    if (path === "/api/copos/sim/backup" && method === "GET") {
      return coposSim.handleSimBackup(env, auth);
    }
    if (path === "/api/copos/bridge/catalog" && method === "GET") {
      return coposBridge.handleBridgeCatalog(env, auth);
    }
    if (path === "/api/copos/bridge/import" && method === "POST") {
      return coposBridge.handleBridgeImportItems(request, env, auth);
    }
    if (path === "/api/copos/bridge/import/counts" && method === "POST") {
      return coposBridge.handleBridgeImportCounts(request, env, auth);
    }
    if (path === "/api/copos/bridge/import/daily-movement/preview" && method === "POST") {
      return coposDailyMovement.handleDailyMovementPreview(request, env, auth);
    }
    if (path === "/api/copos/bridge/import/daily-movement" && method === "POST") {
      return coposDailyMovement.handleDailyMovementApply(request, env, auth);
    }
    if (path === "/api/copos/bridge/daily-movement" && method === "GET") {
      return coposDailyMovement.handleDailyMovementList(env, url, auth);
    }
    if (path === "/api/copos/bridge/daily-close/source" && method === "GET") {
      return coposDailyClose.handleDailyCloseSource(env, url, auth);
    }
    if (path === "/api/copos/bridge/sell-by-risk" && method === "GET") {
      return coposSellByRisk.handleBridgeSellByRisk(env, url, auth);
    }
    if (path === "/api/copos/bridge/counts/source" && method === "GET") {
      return coposCountReconcile.handleCountsSource(env, url, auth);
    }
    if (path === "/api/copos/bridge/counts/reconcile" && method === "POST") {
      return coposCountReconcile.handleCountsReconcile(request, env, auth);
    }
    if (path === "/api/copos/bridge/counts/export" && method === "GET") {
      return coposCountReconcile.handleCountsExport(env, url, auth);
    }
    if (path === "/api/copos/bridge/price-sync" && method === "GET") {
      return coposPriceSync.handleBridgePriceSync(env, url, auth);
    }
    if (path === "/api/copos/bridge/price-sync/export" && method === "GET") {
      return coposPriceSync.handleBridgePriceSyncExport(env, url, auth);
    }
    if (path === "/api/copos/bridge/amend/preview" && method === "POST") {
      return coposAmend.handleBridgeAmendPreview(request, env, auth);
    }
    if (path === "/api/copos/bridge/amend/backup" && method === "POST") {
      return coposAmend.handleBridgeAmendBackup(request, env, auth);
    }
    if (path === "/api/copos/bridge/amend/apply" && method === "POST") {
      return coposAmend.handleBridgeAmendApply(request, env, auth);
    }
    if (path === "/api/copos/bridge/amend/finalize" && method === "POST") {
      return coposAmend.handleBridgeAmendFinalize(request, env, auth);
    }
    if (path === "/api/copos/bridge/amend/backups" && method === "GET") {
      return coposAmend.handleBridgeAmendBackups(env);
    }
    if (path === "/api/copos/bridge/amend/restore" && method === "POST") {
      return coposAmend.handleBridgeAmendRestore(request, env, auth);
    }
    if (path === "/api/copos/bridge/lookup") {
      if (method !== "GET" && method !== "POST") {
        return apiError("method_not_allowed", "Method not allowed.", 405);
      }
      return coposLookup.handleBridgeLookup(request, env, url, auth, method);
    }
    return apiError("not_found", "CoPOS API route not found.", 404);
  }

  return apiError("not_found", "API route not found.", 404);
}

const SECURITY_HEADERS = {
  "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "Permissions-Policy": "camera=(self), microphone=(), geolocation=()",
  "Content-Security-Policy": [
    "default-src 'self'",
    "base-uri 'self'",
    "object-src 'none'",
    "frame-ancestors 'none'",
    "form-action 'self'",
    "script-src 'self' 'wasm-unsafe-eval'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob: https:",
    "font-src 'self' data:",
    "connect-src 'self'",
    "media-src 'self' blob: data:",
    "worker-src 'self'",
    "manifest-src 'self'",
  ].join("; "),
};

// Apply hardening headers to every Worker response (API + static assets).
function withSecurityHeaders(response) {
  if (!response) return response;
  const headers = new Headers(response.headers);
  for (const [name, value] of Object.entries(SECURITY_HEADERS)) {
    if (!headers.has(name)) headers.set(name, value);
  }
  if (response.status === 204 || response.status === 304) {
    return new Response(null, {
      status: response.status,
      statusText: response.statusText,
      headers,
    });
  }
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

export default {
  async scheduled(event, env, ctx) {
    // Keep per-database lookup backlogs draining even when no client is open.
    ctx.waitUntil(runScheduledTask(env));
  },
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.pathname.startsWith("/api/")) {
      try {
        return withSecurityHeaders(await handleApi(request, env, url, ctx));
      } catch (err) {
        console.error("API error:", err && err.stack ? err.stack : err);
        return withSecurityHeaders(apiError("server_error", "Internal server error.", 500));
      }
    }
    if (env.ASSETS) {
      // Site access log: record authenticated app page loads (admin-only log).
      const pageLabel = pageLabelForPath(url.pathname);
      if (pageLabel && request.method === "GET") {
        try {
          const auth = await getAuth(request, env);
          if (auth && auth.via === "session" && auth.id) {
            await logSiteAccess(env, auth, {
              event: "page-load", page: pageLabel, path: url.pathname, request,
            });
          }
        } catch (_) { /* never block page delivery */ }
      }
      try { return withSecurityHeaders(await env.ASSETS.fetch(request)); }
      catch (_) { /* fall through */ }
    }
    return withSecurityHeaders(new Response("Not found", { status: 404 }));
  },
};
