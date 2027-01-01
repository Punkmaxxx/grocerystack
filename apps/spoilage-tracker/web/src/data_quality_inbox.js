// Data-quality work inbox API: computes cross-system findings and pushes
// selected/all findings into the shared workflow task inbox idempotently.
import {
  json, apiError, readJson, nowIso, hasPermission, canAccessAisle, canManageTasksForAisle,
} from "./util.js";
import { logActivity } from "./users.js";
import { resolveWorkflowUser, notifyUser } from "./workflow.js";
import { loadBridgeCatalog } from "./copos_bridge.js";
import { loadRegistry } from "./mapping_registry.js";
import { buildDataQualityFindings } from "../public/co-pos/lib/dq_inbox.js";

const clean = (v, max = 200) => String(v === null || v === undefined ? "" : v).trim().slice(0, max);
const INT_TASK_FIELDS = ["title", "description", "task_type", "priority", "status", "assignee_user_id", "assignee_username", "assignee_name", "db_slug", "upc", "due_date", "source_system", "source_ref", "source_key", "finding_kind", "last_seen_at"];

function friendlyMigrationError(err) {
  const msg = String(err?.message || err);
  if (msg.includes("no such column") || msg.includes("no such table")) {
    return apiError("inbox_unavailable", "Data-quality inbox is unavailable until migration 0026 is applied.", 503);
  }
  return null;
}

function todayDate(env) {
  try {
    return new Intl.DateTimeFormat("en-CA", { timeZone: env.STORE_TZ || "America/New_York" }).format(new Date());
  } catch (_) {
    return new Date().toISOString().slice(0, 10);
  }
}

async function loadActiveDismissals(env, today) {
  const map = new Map();
  try {
    const res = await env.DB.prepare("SELECT source_key, reason, dismissed_by, dismissed_at, until FROM data_quality_dismissals").all();
    for (const r of res.results || []) {
      if (r.until && clean(r.until) < today) continue;
      map.set(clean(r.source_key), r);
    }
  } catch (_) { /* migration not yet applied */ }
  return map;
}

async function loadLinkedTasks(env) {
  const map = new Map();
  try {
    const res = await env.DB.prepare(
      `SELECT id, title, status, priority, task_type, assignee_user_id, assignee_username,
              assignee_name, db_slug, upc, due_date, source_system, source_ref, source_key,
              finding_kind, last_seen_at, deleted, rev, created_at, updated_at, completed_at
         FROM workflow_tasks WHERE deleted = 0 AND source_key <> ''`
    ).all();
    for (const r of res.results || []) {
      if (!r.source_key) continue;
      map.set(clean(r.source_key), {
        id: Number(r.id || 0), title: r.title || "", status: r.status || "open",
        priority: r.priority || "normal", task_type: r.task_type || "custom",
        assignee_username: r.assignee_username || "", assignee_name: r.assignee_name || "",
        db_slug: r.db_slug || "", upc: r.upc || "", source_system: r.source_system || "",
        source_ref: r.source_ref || "", source_key: r.source_key || "",
        finding_kind: r.finding_kind || "", last_seen_at: r.last_seen_at || "",
        completed_at: r.completed_at || "", updated_at: r.updated_at || "", rev: Number(r.rev || 0),
      });
    }
  } catch (_) { /* migration not yet applied */ }
  return map;
}

async function computeFindings(env, limit = 600, auth = null) {
  const [catalog, registry] = await Promise.all([
    loadBridgeCatalog(env, auth),
    loadRegistry(env).catch(() => null),
  ]);
  let coposItems = [];
  try {
    const res = await env.COPOS_DB.prepare("SELECT * FROM copos_items ORDER BY code COLLATE NOCASE").all();
    coposItems = res.results || [];
  } catch (_) { coposItems = []; }
  let spoilageRows = [];
  try {
    const res = await env.DB.prepare(
      `SELECT upc, expiration_date, quantity, thrown_away, location, entry_mode
         FROM expirations WHERE COALESCE(deleted, 0) = 0`
    ).all();
    spoilageRows = res.results || [];
  } catch (_) { spoilageRows = []; }
  const today = todayDate(env);
  const result = buildDataQualityFindings({
    products: catalog.products || [], coposItems, spoilageRows,
    databases: catalog.databases || [], registry, today, limit,
  });
  const dismissed = await loadActiveDismissals(env, today);
  const restricted = Boolean(auth && auth.aisles_restricted && auth.role !== "admin" && auth.via !== "token");
  const filtered = result.findings.filter((f) => !dismissed.has(f.key) &&
    (!restricted || !f.db_slug || canAccessAisle(auth, f.db_slug, "read")));
  const summary = { ...(result.summary || {}) };
  summary.total = filtered.length;
  summary.dismissed = result.findings.length - filtered.length;
  summary.by_kind = {}; summary.by_severity = {}; summary.by_task_type = {};
  for (const f of filtered) {
    summary.by_kind[f.kind] = (summary.by_kind[f.kind] || 0) + 1;
    summary.by_severity[f.severity] = (summary.by_severity[f.severity] || 0) + 1;
    summary.by_task_type[f.task_type] = (summary.by_task_type[f.task_type] || 0) + 1;
  }
  return { ...result, findings: filtered, summary, today };
}

export async function handleDataQualityInbox(env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  if (!hasPermission(auth, "canUseWorkflow")) {
    return apiError("forbidden", "Your account does not have workflow inbox access.", 403);
  }
  try {
    try {
      await env.DB.prepare("SELECT source_key FROM data_quality_dismissals LIMIT 1").first();
    } catch (err) {
      const mig = friendlyMigrationError(err);
      if (mig) return mig;
      throw err;
    }
    const limit = Math.max(1, Math.min(1000, Number.parseInt(url.searchParams.get("limit") || "600", 10) || 600));
    const result = await computeFindings(env, limit, auth);
    const linked = await loadLinkedTasks(env);
    const byKey = new Map(result.findings.map((f) => [f.key, f]));
    let openTasks = 0, doneTasks = 0, orphanTasks = 0;
    for (const f of result.findings) {
      const t = linked.get(f.key);
      if (!t) continue;
      f.existing_task = t;
      f.existing_status = t.status;
      if (t.status === "done") doneTasks += 1; else openTasks += 1;
    }
    for (const [k, t] of linked) if (!byKey.has(k)) orphanTasks += 1;
    result.summary.tasked = result.findings.filter((f) => f.existing_task).length;
    result.summary.untasked = result.findings.filter((f) => !f.existing_task).length;
    result.summary.open_tasks = openTasks;
    result.summary.done_tasks = doneTasks;
    result.summary.orphan_tasks = orphanTasks;
    result.summary.by_severity_untasked = {};
    for (const f of result.findings) {
      if (f.existing_task) continue;
      result.summary.by_severity_untasked[f.severity] = (result.summary.by_severity_untasked[f.severity] || 0) + 1;
    }
    return json({ ok: true, ...result });
  } catch (err) {
    return friendlyMigrationError(err) || apiError("dq_inbox_failed", String(err?.message || err), 500);
  }
}

async function resolveAssignee(env, body) {
  const username = clean(body.assignee_username, 80);
  const userId = Number(body.assignee_user_id || 0);
  if (!username && !userId) return { changed: false, id: 0, username: "", name: "" };
  let row = null;
  if (userId > 0) row = await env.DB.prepare("SELECT id, username, display_name FROM users WHERE id = ? AND active = 1").bind(userId).first();
  if (!row && username) row = await env.DB.prepare("SELECT id, username, display_name FROM users WHERE lower(username) = lower(?) AND active = 1").bind(username).first();
  if (!row) return { error: `Assignee not found or inactive: ${username || userId}` };
  return { changed: true, id: Number(row.id || 0), username: clean(row.username, 80), name: clean(row.display_name || row.username, 120) };
}

export async function handleDataQualitySync(request, env, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  if (!hasPermission(auth, "canManageTasks")) {
    return apiError("forbidden", "Manager or admin permission is required to sync inbox findings into tasks.", 403);
  }
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  try {
    const computed = await computeFindings(env, 1000, auth);
    const keys = Array.isArray(body.keys) ? new Set(body.keys.map((k) => clean(k, 240)).filter(Boolean)) : null;
    const kinds = Array.isArray(body.kinds) && body.kinds.length ? new Set(body.kinds.map((k) => clean(k, 80))) : null;
    const dbSlugs = Array.isArray(body.db_slugs) && body.db_slugs.length ? new Set(body.db_slugs.map((k) => clean(k, 120).toLowerCase())) : null;
    const severities = Array.isArray(body.severities) && body.severities.length ? new Set(body.severities.map((k) => clean(k, 20))) : null;
    let selected = computed.findings.slice();
    if (keys) selected = selected.filter((f) => keys.has(f.key));
    if (kinds) selected = selected.filter((f) => kinds.has(f.kind));
    if (dbSlugs) selected = selected.filter((f) => dbSlugs.has(clean(f.db_slug).toLowerCase()));
    if (severities) selected = selected.filter((f) => severities.has(f.severity));
    if (!selected.length) {
      return json({ ok: true, created: 0, updated: 0, skipped_done: 0, skipped_inaccessible: 0,
        selected: 0, findings: computed.summary });
    }
    const assignee = await resolveAssignee(env, body);
    if (assignee.error) return apiError("bad_input", assignee.error, 400);
    const priorityOverride = ["low", "normal", "high", "urgent"].includes(clean(body.priority, 20)) ? clean(body.priority, 20) : "";
    const dueDate = clean(body.due_date, 20);
    const me = await resolveWorkflowUser(env, auth) || {
      id: Number(auth.id || 0), username: clean(auth.username || "system", 80),
      display_name: clean(auth.display_name || auth.username || "System", 120),
    };
    const now = nowIso();
    let created = 0, updated = 0, skippedDone = 0, skippedInaccessible = 0, skippedExisting = 0;
    const taskIds = [];
    for (const f of selected) {
      if (f.db_slug && !canAccessAisle(auth, f.db_slug, "read")) { skippedInaccessible += 1; continue; }
      if (f.db_slug && !canManageTasksForAisle(auth, f.db_slug)) { skippedInaccessible += 1; continue; }
      let existing = null;
      try {
        existing = await env.DB.prepare("SELECT * FROM workflow_tasks WHERE source_key = ? LIMIT 1").bind(f.key).first();
      } catch (err) {
        const mig = friendlyMigrationError(err);
        if (mig) return mig;
        throw err;
      }
      if (existing) {
        if (Number(existing.deleted || 0) === 0 && existing.status === "done") {
          skippedDone += 1;
          continue;
        }
        const nextStatus = Number(existing.deleted || 0) === 1 ? "open" : (existing.status || "open");
        const nextAssigneeId = assignee.changed ? assignee.id : Number(existing.assignee_user_id || 0);
        const nextAssigneeUsername = assignee.changed ? assignee.username : clean(existing.assignee_username);
        const nextAssigneeName = assignee.changed ? assignee.name : clean(existing.assignee_name);
        const nextTitle = f.title;
        const nextDescription = f.detail;
        const nextTaskType = f.task_type;
        const nextPriority = priorityOverride || f.priority;
        const nextDbSlug = f.db_slug || clean(existing.db_slug);
        const nextUpc = f.upc || clean(existing.upc);
        const changed = (Number(existing.deleted || 0) === 1) || (existing.status || "open") !== nextStatus ||
          clean(existing.title) !== nextTitle || clean(existing.description) !== nextDescription ||
          clean(existing.task_type) !== nextTaskType || clean(existing.priority) !== nextPriority ||
          clean(existing.assignee_user_id) !== String(nextAssigneeId) ||
          clean(existing.assignee_username) !== nextAssigneeUsername ||
          clean(existing.db_slug) !== nextDbSlug || clean(existing.upc) !== nextUpc;
        if (changed) {
          await env.DB.prepare(
            `UPDATE workflow_tasks SET title=?, description=?, task_type=?, priority=?,
               assignee_user_id=?, assignee_username=?, assignee_name=?, status=?, db_slug=?, upc=?,
               source_system='data-quality', source_ref=?, source_key=?, finding_kind=?, last_seen_at=?,
               deleted=0, updated_at=?, rev = rev + 1 WHERE id = ?`
          ).bind(nextTitle, nextDescription, nextTaskType, nextPriority, nextAssigneeId, nextAssigneeUsername,
            nextAssigneeName, nextStatus, nextDbSlug, nextUpc, f.source_ref, f.key, f.kind, now,
            now, Number(existing.id)).run();
          updated += 1;
          taskIds.push(Number(existing.id));
          if (assignee.changed && nextAssigneeId && Number(existing.assignee_user_id || 0) !== nextAssigneeId) {
            await notifyUser(env, {
              userId: nextAssigneeId, kind: "task_assigned",
              title: `Data-quality task: ${nextTitle}`,
              body: `${f.detail || ""}\n\nSource: ${f.source_system} (${f.source_ref || f.kind})`.trim(),
              taskId: Number(existing.id), dbSlug: nextDbSlug, upc: nextUpc,
              actorName: me.display_name || me.username, dedupeKey: `dq-task:${existing.id}:${nextAssigneeId}:${now}`, sendEmail: false,
            });
          }
        } else {
          skippedExisting += 1;
        }
      } else {
        let res;
        try {
          res = await env.DB.prepare(
            `INSERT INTO workflow_tasks
               (title, description, task_type, status, priority, assignee_user_id, assignee_username,
                assignee_name, db_slug, upc, due_date, created_by_id, created_by, created_by_name,
                created_at, updated_at, rev, source_system, source_ref, source_key, finding_kind, last_seen_at)
             VALUES (?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1,
                     'data-quality', ?, ?, ?, ?)`
          ).bind(f.title, f.detail, f.task_type, priorityOverride || f.priority,
            assignee.changed ? assignee.id : 0, assignee.changed ? assignee.username : "",
            assignee.changed ? assignee.name : "", f.db_slug, f.upc, dueDate,
            Number(me.id || 0), me.username || "", me.display_name || me.username || "",
            now, now, f.source_ref, f.key, f.kind, now).run();
        } catch (err) {
          const mig = friendlyMigrationError(err);
          if (mig) return mig;
          if (/UNIQUE constraint failed/i.test(String(err?.message || err))) {
            skippedExisting += 1;
            continue;
          }
          throw err;
        }
        const taskId = Number(res.meta?.last_row_id || 0);
        created += 1;
        if (taskId) {
          taskIds.push(taskId);
          if (assignee.changed && assignee.id) {
            await notifyUser(env, {
              userId: assignee.id, kind: "task_assigned",
              title: `Data-quality task: ${f.title}`,
              body: `${f.detail || ""}\n\nSource: ${f.source_system} (${f.source_ref || f.kind})`.trim(),
              taskId, dbSlug: f.db_slug, upc: f.upc, actorName: me.display_name || me.username,
              dedupeKey: `dq-task:${taskId}:${assignee.id}`, sendEmail: false,
            });
          }
        }
      }
    }
    try {
      await logActivity(env, auth, "dq-inbox-sync", {
        target: "data-quality",
        detail: `sync ${selected.length} finding(s): created ${created}, updated ${updated}, skipped done ${skippedDone}, unchanged ${skippedExisting}, inaccessible ${skippedInaccessible}`,
      });
    } catch (_) {}
    return json({
      ok: true, selected: selected.length, created, updated, skipped_done: skippedDone,
      skipped_inaccessible: skippedInaccessible, skipped_unchanged: skippedExisting,
      task_ids: taskIds.slice(0, 100), findings: computed.summary,
    });
  } catch (err) {
    return friendlyMigrationError(err) || apiError("dq_sync_failed", String(err?.message || err), 500);
  }
}

export async function handleDataQualityDismiss(request, env, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  if (!hasPermission(auth, "canUseWorkflow")) {
    return apiError("forbidden", "Your account does not have workflow inbox access.", 403);
  }
  if (!hasPermission(auth, "canManageTasks")) {
    return apiError("forbidden", "Manager or admin permission is required to dismiss or restore inbox findings.", 403);
  }
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const keys = Array.isArray(body.keys) ? body.keys.map((k) => clean(k, 240)).filter(Boolean)
    : (body.key ? [clean(body.key, 240)] : []);
  if (!keys.length) return apiError("bad_input", "Finding key(s) are required.", 400);
  if (keys.some((k) => !k.startsWith("dq:"))) return apiError("bad_input", "Invalid finding key.", 400);
  try {
    if (request.method === "DELETE") {
      let removed = 0;
      for (const key of keys) {
        const res = await env.DB.prepare("DELETE FROM data_quality_dismissals WHERE source_key = ?").bind(key).run();
        removed += Number(res.meta?.changes || 0);
      }
      return json({ ok: true, restored: removed, keys });
    }
    const now = nowIso();
    const actor = clean(auth.display_name || auth.username || "Workflow", 80);
    const reason = clean(body.reason, 300);
    const until = clean(body.until, 20);
    if (until && !/^\d{4}-\d{2}-\d{2}$/.test(until)) return apiError("bad_input", "until must be YYYY-MM-DD.", 400);
    for (const key of keys) {
      await env.DB.prepare(
        `INSERT INTO data_quality_dismissals (source_key, reason, dismissed_by, dismissed_at, until)
         VALUES (?, ?, ?, ?, ?)
         ON CONFLICT(source_key) DO UPDATE SET reason=excluded.reason, dismissed_by=excluded.dismissed_by,
           dismissed_at=excluded.dismissed_at, until=excluded.until`
      ).bind(key, reason, actor, now, until).run();
    }
    try {
      await logActivity(env, auth, "dq-inbox-dismiss", {
        target: "data-quality", detail: `dismissed ${keys.length} finding(s)${until ? ` until ${until}` : ""}${reason ? `: ${reason}` : ""}`,
      });
    } catch (_) {}
    return json({ ok: true, dismissed: keys.length, keys, until, reason });
  } catch (err) {
    return friendlyMigrationError(err) || apiError("dq_dismiss_failed", String(err?.message || err), 500);
  }
}
