// Unified Operations Ledger API: one chronological cross-system audit trail.
// Ingests existing activity_log + structured bridge/workflow/registry tables
// idempotently, and accepts explicit ledger records from clients/desktop.
import { json, apiError, readJson, nowIso, hasPermission } from "./util.js";
import {
  mapLedgerAction, inferLedgerOutcome, normalizeOccurredAt, ledgerRowFromActivity,
  insertLedgerEntry, ledgerInsertStatement,
} from "./ops_ledger_core.js";

const clean = (v, max = 200) => String(v === null || v === undefined ? "" : v).trim().slice(0, max);
const num = (v) => (v === null || v === undefined || v === "" ? null : Number(v));
const LEDGER_CATEGORIES = ["inventory", "spoilage", "bridge", "copos", "movement", "counts", "pricing",
  "workflow", "inbox", "registry", "email", "admin", "sync", "backup", "other"];

function migrationGuard(err) {
  const msg = String(err?.message || err);
  if (msg.includes("no such table") || msg.includes("no such column")) {
    return apiError("ledger_unavailable", "Operations ledger is unavailable until migration 0027 is applied.", 503);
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

async function batchInsert(env, entries, chunkSize = 20) {
  let inserted = 0;
  const list = entries.filter((e) => e && e.event_key && e.occurred_at);
  for (let i = 0; i < list.length; i += chunkSize) {
    const chunk = list.slice(i, i + chunkSize);
    try {
      if (typeof env.DB.batch === "function") {
        const results = await env.DB.batch(chunk.map((e) => ledgerInsertStatement(env, e)));
        for (const r of results || []) inserted += Number(r?.meta?.changes || 0);
      } else {
        for (const e of chunk) if (await insertLedgerEntry(env, e)) inserted += 1;
      }
    } catch (err) {
      const mig = migrationGuard(err);
      if (mig) throw err;
      for (const e of chunk) if (await insertLedgerEntry(env, e)) inserted += 1;
    }
  }
  return inserted;
}

async function ingestActivity(env) {
  let inserted = 0, scanned = 0;
  const maxRow = await env.DB.prepare(
    "SELECT MAX(CAST(source_row_id AS INTEGER)) AS m FROM ops_ledger WHERE source_table = 'activity_log'"
  ).first();
  let after = Number(maxRow?.m || 0);
  for (let pass = 0; pass < 6; pass += 1) {
    let rows;
    try {
      rows = (await env.DB.prepare(
        `SELECT id, at, actor, actor_role, device, action, db_slug, target, detail
           FROM activity_log WHERE id > ? ORDER BY id LIMIT 1000`
      ).bind(after).all()).results || [];
    } catch (_) { return { scanned, inserted }; }
    if (!rows.length) break;
    scanned += rows.length;
    const entries = rows.map(ledgerRowFromActivity);
    inserted += await batchInsert(env, entries);
    after = Number(rows[rows.length - 1].id || after);
    if (rows.length < 1000) break;
  }
  return { scanned, inserted };
}

async function safeQuery(env, db, sql, params = []) {
  try {
    const stmt = db || env.DB;
    const p = stmt.prepare(sql);
    const bound = params.length && typeof p.bind === "function" ? p.bind(...params) : p;
    const res = await bound.all();
    return res.results || [];
  } catch (_) { return []; }
}

async function ingestStructured(env) {
  const counts = {};
  const now = nowIso();
  const entries = [];

  // 1) Price batches + lines
  const batches = await safeQuery(env, env.DB,
    `SELECT id, title, note, status, effective_date, created_by_id, created_by_username, created_by_name,
            approved_at, approved_by, applied_at, applied_by, rolled_back_at, rolled_back_by,
            created_at, updated_at, deleted
       FROM price_batches ORDER BY id`);
  for (const b of batches) {
    const id = Number(b.id || 0);
    const title = clean(b.title || `Price batch #${id}`, 160);
    const base = {
      source_system: "price-batches", source_app: "web", category: "pricing",
      entity_type: "price_batch", entity_key: String(id), reference: `batch:${id}`,
      source_table: "price_batches", source_row_id: String(id),
      metadata_json: { batch_id: id, title, status: b.status || "", effective_date: b.effective_date || "", note: clean(b.note, 300) },
    };
    if (b.created_at) entries.push({
      ...base, event_key: `op:v1:price-batch:${id}:created`, occurred_at: b.created_at,
      action: "price_batch_created", outcome: "ok", actor: b.created_by_name || b.created_by_username || "",
      detail: `Created price batch #${id} "${title}" — ${clean(b.status || "draft", 30)}${b.effective_date ? ` effective ${b.effective_date}` : ""}`,
    });
    if (b.approved_at) entries.push({
      ...base, event_key: `op:v1:price-batch:${id}:approved`, occurred_at: b.approved_at,
      action: "price_batch_approved", outcome: "ok", actor: b.approved_by || "",
      detail: `Approved price batch #${id} "${title}"${b.effective_date ? ` for ${b.effective_date}` : ""}`,
    });
    if (b.applied_at) entries.push({
      ...base, event_key: `op:v1:price-batch:${id}:applied`, occurred_at: b.applied_at,
      action: "price_batch_applied", outcome: "ok", actor: b.applied_by || "",
      detail: `Applied price batch #${id} "${title}"`,
    });
    if (b.rolled_back_at) entries.push({
      ...base, event_key: `op:v1:price-batch:${id}:rolled_back`, occurred_at: b.rolled_back_at,
      action: "price_batch_rolled_back", outcome: "ok", actor: b.rolled_back_by || "",
      detail: `Rolled back price batch #${id} "${title}"`,
    });
  }
  const lines = await safeQuery(env, env.DB,
    `SELECT id, batch_id, db_slug, upc, title, new_srp, new_cost, base_srp, base_cost, prev_srp, prev_cost,
            result, result_detail, applied_at, rolled_back_at, deleted
       FROM price_batch_lines ORDER BY id`);
  for (const l of lines) {
    const id = Number(l.id || 0);
    const batchId = Number(l.batch_id || 0);
    const before = { srp: num(l.base_srp), cost: num(l.base_cost), prev_srp: num(l.prev_srp), prev_cost: num(l.prev_cost) };
    const after = { srp: num(l.new_srp), cost: num(l.new_cost) };
    const common = {
      source_system: "price-batches", source_app: "web", category: "pricing",
      db_slug: l.db_slug || "", entity_type: "product", entity_key: clean(l.upc, 80),
      reference: `batch:${batchId}`, source_table: "price_batch_lines", source_row_id: String(id),
      before_json: JSON.stringify(before), after_json: JSON.stringify(after),
      metadata_json: { batch_id: batchId, upc: l.upc || "", result: l.result || "", result_detail: clean(l.result_detail, 300), title: clean(l.title, 120) },
    };
    if (l.applied_at) entries.push({
      ...common, event_key: `op:v1:price-line:${id}:applied`, occurred_at: l.applied_at,
      action: "price_line_applied", outcome: l.result === "applied" || !l.result ? "ok" : clean(l.result, 20),
      actor: "", detail: `Price applied for ${clean(l.title || l.upc, 90)}: SRP ${l.base_srp ?? "—"} → ${l.new_srp ?? "—"}, cost ${l.base_cost ?? "—"} → ${l.new_cost ?? "—"}${l.result_detail ? ` (${clean(l.result_detail, 160)})` : ""}`,
    });
    if (l.rolled_back_at) entries.push({
      ...common, event_key: `op:v1:price-line:${id}:rolled_back`, occurred_at: l.rolled_back_at,
      action: "price_line_rolled_back", outcome: "ok", actor: "",
      detail: `Price rollback restored ${clean(l.title || l.upc, 90)} to SRP ${l.prev_srp ?? l.base_srp ?? "—"}, cost ${l.prev_cost ?? l.base_cost ?? "—"}`,
    });
  }

  // 2) CoPOS daily movement reports + applied lines
  const reports = await safeQuery(env, env.DB,
    `SELECT period_start, period_end, totals_json, source_file, imported_at, imported_by FROM copos_daily_movement_reports`);
  for (const r of reports) {
    let totals = {};
    try { totals = JSON.parse(r.totals_json || "{}"); } catch (_) {}
    const ref = `${r.period_start}..${r.period_end}`;
    entries.push({
      event_key: `op:v1:daily-report:${r.period_start}:${r.period_end}`, occurred_at: r.imported_at || `${r.period_end}T23:59:59Z`,
      source_system: "copos-bridge", source_app: "web", category: "movement",
      action: "daily_report_imported", outcome: "ok", actor: r.imported_by || "", db_slug: "",
      entity_type: "movement_report", entity_key: ref, reference: ref,
      detail: `Imported CoPOS daily movement ${ref}${r.source_file ? ` from ${clean(r.source_file, 80)}` : ""}`,
      qty_delta: null, metadata_json: { period_start: r.period_start, period_end: r.period_end, totals, source_file: clean(r.source_file, 120) },
      source_table: "copos_daily_movement_reports", source_row_id: ref,
    });
  }
  const applied = await safeQuery(env, env.DB,
    `SELECT period_start, period_end, db_slug, upc, qty_sold_applied, qty_spoiled_applied, updated_at, updated_by
       FROM copos_daily_movement_applied`);
  for (const m of applied) {
    const sold = Number(m.qty_sold_applied || 0);
    const spoiled = Number(m.qty_spoiled_applied || 0);
    const ref = `${m.period_start}..${m.period_end}`;
    const occurred = m.updated_at || `${m.period_end}T23:59:59Z`;
    entries.push({
      event_key: `op:v1:daily-movement:${m.period_start}:${m.period_end}:${m.db_slug}:${m.upc}`, occurred_at: occurred,
      source_system: "copos-bridge", source_app: "web", category: "movement",
      action: "daily_movement_applied", outcome: "ok", actor: m.updated_by || "",
      db_slug: clean(m.db_slug, 120).toLowerCase(), entity_type: "product", entity_key: clean(m.upc, 80),
      reference: ref, detail: `Daily movement ${ref} applied to ${clean(m.db_slug, 80) || "aisle"} ${clean(m.upc, 80)}: sold ${sold}, spoiled ${spoiled}`,
      qty_delta: -(sold + spoiled), amount_delta: null,
      metadata_json: { period_start: m.period_start, period_end: m.period_end, qty_sold: sold, qty_spoiled: spoiled },
      source_table: "copos_daily_movement_applied", source_row_id: `${m.period_start}:${m.period_end}:${m.db_slug}:${m.upc}`,
    });
  }

  // 3) CoPOS amend backups (dedicated COPOS_DB if present)
  if (env.COPOS_DB) {
    const backups = await safeQuery(env, env.COPOS_DB,
      `SELECT id, created_at, actor, kind, source_file, target, status, row_count, update_count, create_count,
              summary, restored_at, restored_by, safety_backup_id, event FROM copos_amend_backups ORDER BY created_at`);
    for (const b of backups) {
      const id = clean(b.id, 120);
      const base = {
        source_system: "copos-bridge", source_app: "web", category: "copos",
        entity_type: "copos_amend_backup", entity_key: id, reference: id,
        source_table: "copos_amend_backups", source_row_id: id,
        metadata_json: { backup_id: id, kind: b.kind || "", source_file: clean(b.source_file, 160), status: b.status || "", rows: Number(b.row_count || 0), updates: Number(b.update_count || 0), creates: Number(b.create_count || 0) },
      };
      if (b.created_at) entries.push({
        ...base, event_key: `op:v1:amend:${id}:created`, occurred_at: b.created_at,
        action: "amend_backup_created", outcome: "ok", actor: b.actor || "",
        detail: `CoPOS amendment backup ${id} (${clean(b.kind || "amend", 30)}) target ${clean(b.target || "copos_items", 60)}: ${Number(b.update_count || 0)} update(s), ${Number(b.create_count || 0)} create(s), status ${clean(b.status, 20)}`,
      });
      if (b.restored_at) entries.push({
        ...base, event_key: `op:v1:amend:${id}:restored`, occurred_at: b.restored_at,
        action: "amend_backup_restored", outcome: "ok", actor: b.restored_by || "",
        detail: `Restored CoPOS amendment backup ${id}${b.safety_backup_id ? ` (safety backup ${b.safety_backup_id})` : ""}`,
      });
    }
  }

  // 4) Mapping registry field provenance
  const prov = await safeQuery(env, env.DB,
    `SELECT id, entity_type, entity_key, field_name, value, source_system, source_ref, confidence,
            seen_at, updated_at, updated_by FROM mapping_registry_provenance ORDER BY id`);
  for (const p of prov) {
    const occurred = p.updated_at || p.seen_at || now;
    entries.push({
      event_key: `op:v1:provenance:${Number(p.id || 0)}`, occurred_at: occurred,
      source_system: "mapping-registry", source_app: "web", category: "registry",
      action: "field_provenance", outcome: "ok", actor: p.updated_by || "",
      db_slug: "", entity_type: clean(p.entity_type, 60) || "product",
      entity_key: clean(p.entity_key, 200), reference: String(Number(p.id || 0)),
      detail: `Provenance ${clean(p.entity_type, 30)} ${clean(p.entity_key, 80)} ${clean(p.field_name, 60)}=${clean(p.value, 120)} from ${clean(p.source_system, 80)}${p.source_ref ? ` (${clean(p.source_ref, 80)})` : ""}`,
      qty_delta: null, after_json: JSON.stringify({ [clean(p.field_name, 60)]: p.value ?? "" }),
      metadata_json: { confidence: num(p.confidence), provenance_source_system: p.source_system || "", provenance_source_ref: p.source_ref || "", field: p.field_name || "" },
      source_table: "mapping_registry_provenance", source_row_id: String(Number(p.id || 0)),
    });
  }

  // 5) Workflow tasks (created + completed) and notes
  const tasks = await safeQuery(env, env.DB,
    `SELECT id, title, description, task_type, status, priority, assignee_user_id, assignee_username,
            assignee_name, db_slug, upc, due_date, created_by_id, created_by, created_by_name,
            claimed_at, claimed_by, completed_at, completed_by, created_at, updated_at, deleted,
            source_system, source_ref, source_key, finding_kind
       FROM workflow_tasks ORDER BY id`);
  for (const t of tasks) {
    const id = Number(t.id || 0);
    const isDq = clean(t.source_system) === "data-quality";
    const base = {
      source_system: isDq ? "data-quality-inbox" : "workflow", source_app: "web",
      category: isDq ? "inbox" : "workflow", db_slug: clean(t.db_slug, 120).toLowerCase(),
      entity_type: "task", entity_key: String(id), reference: `task:${id}`,
      source_table: "workflow_tasks", source_row_id: String(id),
      metadata_json: { task_id: id, task_type: t.task_type || "custom", priority: t.priority || "normal", assignee: t.assignee_name || t.assignee_username || "", due_date: t.due_date || "", finding_kind: t.finding_kind || "", source_key: t.source_key || "" },
    };
    if (t.created_at) entries.push({
      ...base, event_key: `op:v1:workflow-task:${id}:created`, occurred_at: t.created_at,
      action: isDq ? "dq_task_created" : "task_created", outcome: "ok",
      actor: t.created_by_name || t.created_by || "",
      entity_key: String(id),
      detail: `${isDq ? "Data-quality task" : "Task"} #${id} "${clean(t.title, 140)}"${t.assignee_name ? ` → ${clean(t.assignee_name, 60)}` : ""}${t.db_slug ? ` · aisle ${t.db_slug}` : ""}` +
        (t.upc ? ` · UPC ${t.upc}` : "") + (t.description ? ` — ${clean(t.description, 240)}` : ""),
      metadata_json: { ...base.metadata_json, source_system: t.source_system || "", source_ref: t.source_ref || "" },
    });
    if (t.completed_at) entries.push({
      ...base, event_key: `op:v1:workflow-task:${id}:completed`, occurred_at: t.completed_at,
      action: isDq ? "dq_task_completed" : "task_completed", outcome: "ok",
      actor: t.completed_by || t.assignee_name || "",
      detail: `Completed ${isDq ? "data-quality task" : "task"} #${id} "${clean(t.title, 140)}"`,
    });
  }
  const notes = await safeQuery(env, env.DB,
    `SELECT id, task_id, body, author_id, author_username, author_name, db_slug, upc,
            created_at, updated_at, deleted FROM workflow_notes ORDER BY id`);
  for (const n of notes) {
    const id = Number(n.id || 0);
    entries.push({
      event_key: `op:v1:workflow-note:${id}:created`, occurred_at: n.created_at || now,
      source_system: "workflow", source_app: "web", category: "workflow",
      action: "note_created", outcome: "ok", actor: n.author_name || n.author_username || "",
      db_slug: clean(n.db_slug, 120).toLowerCase(), entity_type: "note", entity_key: String(id),
      reference: n.task_id ? `task:${Number(n.task_id)}` : `note:${id}`,
      detail: `Note #${id}${n.task_id ? ` on task #${Number(n.task_id)}` : ""}: ${clean(n.body, 300)}`,
      metadata_json: { note_id: id, task_id: Number(n.task_id || 0) },
      source_table: "workflow_notes", source_row_id: String(id),
    });
  }

  // 6) Category change requests (if table present)
  const catChanges = await safeQuery(env, env.DB,
    `SELECT id, kind, old_name, new_name, note, status, requested_by_username, requested_by_name,
            approved_by, rejected_by, applied_at, created_at, updated_at
       FROM category_change_requests ORDER BY id`);
  for (const c of catChanges) {
    const id = Number(c.id || 0);
    const base = {
      source_system: "workflow", source_app: "web", category: "workflow",
      entity_type: "category_change", entity_key: String(id), reference: `category-change:${id}`,
      source_table: "category_change_requests", source_row_id: String(id),
      metadata_json: { kind: c.kind || "merge", old_name: c.old_name || "", new_name: c.new_name || "", status: c.status || "", note: clean(c.note, 300) },
    };
    if (c.created_at) entries.push({
      ...base, event_key: `op:v1:category-change:${id}:requested`, occurred_at: c.created_at,
      action: "category_change_requested", outcome: "ok", actor: c.requested_by_name || c.requested_by_username || "",
      detail: `Category change #${id}: "${clean(c.old_name, 80)}" → "${clean(c.new_name, 80)}" requested (${clean(c.kind || "merge", 20)})`,
    });
    if (c.applied_at && clean(c.status) === "applied") entries.push({
      ...base, event_key: `op:v1:category-change:${id}:applied`, occurred_at: c.applied_at,
      action: "category_change_applied", outcome: "ok", actor: c.approved_by || c.requested_by_name || "",
      detail: `Applied category change #${id} "${clean(c.old_name, 80)}" → "${clean(c.new_name, 80)}"`,
    });
    if (clean(c.status) === "rejected" && (c.rejected_by || c.updated_at)) entries.push({
      ...base, event_key: `op:v1:category-change:${id}:rejected`, occurred_at: c.updated_at || now,
      action: "category_change_rejected", outcome: "rejected", actor: c.rejected_by || "",
      detail: `Rejected category change #${id} "${clean(c.old_name, 80)}" → "${clean(c.new_name, 80)}"`,
    });
  }

  // Insert each source group separately for clear per-source inserted counts.
  const groups = [
    ["price", entries.filter((e) => e.source_table === "price_batches" || e.source_table === "price_batch_lines")],
    ["movement", entries.filter((e) => e.source_table === "copos_daily_movement_reports" || e.source_table === "copos_daily_movement_applied")],
    ["amend", entries.filter((e) => e.source_table === "copos_amend_backups")],
    ["provenance", entries.filter((e) => e.source_table === "mapping_registry_provenance")],
    ["workflow", entries.filter((e) => e.source_table === "workflow_tasks" || e.source_table === "workflow_notes" || e.source_table === "category_change_requests")],
  ];
  for (const [name, list] of groups) {
    counts[name] = await batchInsert(env, list);
  }
  return counts;
}

async function ensureMigrated(env) {
  try {
    await env.DB.prepare("SELECT id FROM ops_ledger LIMIT 1").first();
    return true;
  } catch (err) {
    throw Object.assign(new Error(String(err?.message || err)), { code: "ledger_unavailable" });
  }
}

function canSeeAllAisles(auth) {
  return Boolean(auth && (auth.role === "admin" || auth.via === "token" || !auth.aisles_restricted));
}

export async function handleOpsLedgerSync(env, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  if (!hasPermission(auth, "canUseWorkflow")) {
    return apiError("forbidden", "Your account does not have ledger access.", 403);
  }
  if (!canSeeAllAisles(auth)) {
    return apiError("forbidden", "Operations ledger is a cross-aisle view; restricted accounts need all-aisle access.", 403);
  }
  if (!hasPermission(auth, "canManageTasks")) {
    return apiError("forbidden", "Manager or admin permission is required to sync the operations ledger.", 403);
  }
  try {
    await ensureMigrated(env);
    const activity = await ingestActivity(env);
    const structured = await ingestStructured(env);
    const structuredInserted = Object.values(structured).reduce((s, n) => s + Number(n || 0), 0);
    const totalInserted = structuredInserted + Number(activity.inserted || 0);
    const total = await env.DB.prepare("SELECT COUNT(*) AS n FROM ops_ledger").first();
    return json({
      ok: true, generated_at: nowIso(), activity_scanned: activity.scanned, activity_inserted: activity.inserted,
      structured_inserted: structured, inserted: totalInserted,
      total: Number(total?.n || 0),
    });
  } catch (err) {
    return migrationGuard(err) || (err?.code === "ledger_unavailable"
      ? apiError("ledger_unavailable", "Operations ledger is unavailable until migration 0027 is applied.", 503)
      : apiError("ledger_sync_failed", String(err?.message || err), 500));
  }
}

function parseRow(r) {
  const parse = (s) => {
    if (!s) return null;
    try { return JSON.parse(s); } catch (_) { return s; }
  };
  return {
    id: Number(r.id || 0),
    event_key: r.event_key || "",
    occurred_at: r.occurred_at || "",
    ingested_at: r.ingested_at || "",
    store_day: r.store_day || "",
    source_system: r.source_system || "",
    source_app: r.source_app || "",
    category: r.category || "other",
    action: r.action || "",
    outcome: r.outcome || "ok",
    actor: r.actor || "",
    actor_role: r.actor_role || "",
    actor_id: Number(r.actor_id || 0),
    db_slug: r.db_slug || "",
    entity_type: r.entity_type || "",
    entity_key: r.entity_key || "",
    reference: r.reference || "",
    detail: r.detail || "",
    qty_delta: r.qty_delta === null || r.qty_delta === undefined ? null : Number(r.qty_delta),
    amount_delta: r.amount_delta === null || r.amount_delta === undefined ? null : Number(r.amount_delta),
    before: parse(r.before_json),
    after: parse(r.after_json),
    correlation_id: r.correlation_id || "",
    source_ref: r.source_ref || "",
    source_table: r.source_table || "",
    source_row_id: r.source_row_id || "",
    device: r.device || "",
    metadata: parse(r.metadata_json) || {},
  };
}

function csvEscape(v) {
  let s = v === null || v === undefined ? "" : String(v);
  if (/^[=+\-@\t\r]/.test(s) && !/^-?\d+(\.\d+)?$/.test(s)) s = "'" + s;
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function escapeLike(v) {
  return String(v ?? "").replace(/[\\%_]/g, (c) => "\\" + c);
}

function buildFilters(url) {
  const where = [];
  const params = [];
  const add = (sql, val) => { where.push(sql); params.push(val); };
  const from = clean(url.searchParams.get("from") || "", 10);
  const to = clean(url.searchParams.get("to") || "", 10);
  if (/^\d{4}-\d{2}-\d{2}$/.test(from)) add("store_day >= ?", from);
  if (/^\d{4}-\d{2}-\d{2}$/.test(to)) add("store_day <= ?", to);
  const category = clean(url.searchParams.get("category") || "", 40).toLowerCase();
  if (category && category !== "all") add("category = ?", category);
  const source = clean(url.searchParams.get("source") || url.searchParams.get("source_system") || "", 80);
  if (source && source !== "all") add("source_system = ?", source);
  const outcome = clean(url.searchParams.get("outcome") || "", 20);
  if (outcome && outcome !== "all") add("outcome = ?", outcome);
  const dbSlug = clean(url.searchParams.get("db_slug") || "", 120).toLowerCase();
  if (dbSlug && dbSlug !== "all") add("db_slug = ?", dbSlug);
  const actor = clean(url.searchParams.get("actor") || "", 80);
  if (actor) {
    const pat = `%${escapeLike(actor)}%`;
    where.push("(actor LIKE ? ESCAPE '\\' OR actor_role LIKE ? ESCAPE '\\')");
    params.push(pat, pat);
  }
  const entityKey = clean(url.searchParams.get("entity_key") || "", 200);
  if (entityKey) add("entity_key = ?", entityKey);
  const reference = clean(url.searchParams.get("reference") || "", 160);
  if (reference) add("reference LIKE ? ESCAPE '\\'", `%${escapeLike(reference)}%`);
  const search = clean(url.searchParams.get("search") || url.searchParams.get("q") || "", 120);
  if (search) {
    const like = `%${escapeLike(search)}%`;
    where.push("(detail LIKE ? ESCAPE '\\' OR entity_key LIKE ? ESCAPE '\\' OR reference LIKE ? ESCAPE '\\' OR action LIKE ? ESCAPE '\\' OR actor LIKE ? ESCAPE '\\' OR source_system LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\')");
    params.push(like, like, like, like, like, like, like);
  }
  const correlation = clean(url.searchParams.get("correlation_id") || "", 160);
  if (correlation) add("correlation_id = ?", correlation);
  return { whereSql: where.length ? `WHERE ${where.join(" AND ")}` : "", params };
}

export async function handleOpsLedgerGet(env, url, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  if (!hasPermission(auth, "canUseWorkflow")) {
    return apiError("forbidden", "Your account does not have ledger access.", 403);
  }
  if (!canSeeAllAisles(auth)) {
    return apiError("forbidden", "Operations ledger is a cross-aisle view; restricted accounts need all-aisle access.", 403);
  }
  try {
    await ensureMigrated(env);
    const format = clean(url.searchParams.get("format") || "json", 10).toLowerCase();
    const maxLimit = format === "csv" ? 5000 : 500;
    const limit = Math.max(1, Math.min(maxLimit, Number.parseInt(url.searchParams.get("limit") || (format === "csv" ? "2000" : "200"), 10) || 200));
    const offset = Math.max(0, Number.parseInt(url.searchParams.get("offset") || "0", 10) || 0);
    const { whereSql, params } = buildFilters(url);
    const baseFrom = `FROM ops_ledger ${whereSql}`;
    const totalRow = await env.DB.prepare(`SELECT COUNT(*) AS n, MIN(occurred_at) AS first_at, MAX(occurred_at) AS last_at,
      COALESCE(SUM(qty_delta), 0) AS qty_sum, COALESCE(SUM(amount_delta), 0) AS amount_sum ${baseFrom}`)
      .bind(...params).first();
    const entriesRes = await env.DB.prepare(
      `SELECT * ${baseFrom} ORDER BY occurred_at DESC, id DESC LIMIT ? OFFSET ?`
    ).bind(...params, limit, offset).all();
    const entries = (entriesRes.results || []).map(parseRow);
    const total = Number(totalRow?.n || 0);
    if (format === "csv") {
      const headers = ["occurred_at", "store_day", "category", "action", "source_system", "source_app", "outcome",
        "actor", "actor_role", "db_slug", "entity_type", "entity_key", "reference", "detail",
        "qty_delta", "amount_delta", "source_ref", "correlation_id"];
      const lines = [headers.join(",")];
      for (const e of entries) {
        lines.push([
          e.occurred_at, e.store_day, e.category, e.action, e.source_system, e.source_app, e.outcome,
          e.actor, e.actor_role, e.db_slug, e.entity_type, e.entity_key, e.reference, e.detail,
          e.qty_delta ?? "", e.amount_delta ?? "", e.source_ref, e.correlation_id,
        ].map(csvEscape).join(","));
      }
      return new Response(lines.join("\r\n") + "\r\n", {
        status: 200,
        headers: {
          "content-type": "text/csv; charset=utf-8",
          "content-disposition": `attachment; filename="ops-ledger-${todayDate(env)}.csv"`,
          "cache-control": "no-store",
        },
      });
    }
    const catRows = await env.DB.prepare(`SELECT category AS name, COUNT(*) AS n, COALESCE(SUM(qty_delta), 0) AS qty, COALESCE(SUM(amount_delta), 0) AS amount ${baseFrom} GROUP BY category ORDER BY n DESC, category`).bind(...params).all();
    const srcRows = await env.DB.prepare(`SELECT source_system AS name, COUNT(*) AS n ${baseFrom} GROUP BY source_system ORDER BY n DESC, source_system`).bind(...params).all();
    const outRows = await env.DB.prepare(`SELECT outcome AS name, COUNT(*) AS n ${baseFrom} GROUP BY outcome ORDER BY n DESC, outcome`).bind(...params).all();
    const aisleClause = `${baseFrom}${whereSql ? " AND " : " WHERE "}db_slug <> ''`;
    const aisleRows = await env.DB.prepare(`SELECT db_slug AS name, COUNT(*) AS n ${aisleClause} GROUP BY db_slug ORDER BY n DESC, db_slug LIMIT 100`).bind(...params).all();
    const by_category = {};
    for (const r of catRows.results || []) by_category[r.name] = Number(r.n || 0);
    const by_source = {};
    for (const r of srcRows.results || []) by_source[r.name] = Number(r.n || 0);
    const by_outcome = {};
    for (const r of outRows.results || []) by_outcome[r.name] = Number(r.n || 0);
    const by_aisle = {};
    for (const r of aisleRows.results || []) by_aisle[r.name] = Number(r.n || 0);
    const globalTotal = await env.DB.prepare("SELECT COUNT(*) AS n, MAX(ingested_at) AS last_ingested FROM ops_ledger").first();
    return json({
      ok: true, generated_at: nowIso(), today: todayDate(env),
      entries, pagination: { total, limit, offset, returned: entries.length, has_more: offset + entries.length < total },
      summary: {
        total: Number(totalRow?.n || 0),
        ledger_total: Number(globalTotal?.n || 0),
        earliest: totalRow?.first_at || "", latest: totalRow?.last_at || "",
        qty_delta_sum: Number(totalRow?.qty_sum || 0), amount_delta_sum: Number(totalRow?.amount_sum || 0),
        by_category, by_source, by_outcome, by_aisle,
        last_ingested_at: globalTotal?.last_ingested || "",
      },
      filters: { category: url.searchParams.get("category") || "", source: url.searchParams.get("source") || "",
        db_slug: url.searchParams.get("db_slug") || "", outcome: url.searchParams.get("outcome") || "",
        from: url.searchParams.get("from") || "", to: url.searchParams.get("to") || "" },
    });
  } catch (err) {
    return migrationGuard(err) || apiError("ledger_failed", String(err?.message || err), 500);
  }
}

function stableHash(str) {
  let h = 2166136261;
  for (let i = 0; i < str.length; i += 1) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return (h >>> 0).toString(16).padStart(8, "0");
}

export async function handleOpsLedgerRecord(request, env, auth) {
  if (!auth) return apiError("unauthorized", "Login required.", 401);
  if (!hasPermission(auth, "canUseWorkflow")) {
    return apiError("forbidden", "Your account does not have ledger access.", 403);
  }
  if (!canSeeAllAisles(auth)) {
    return apiError("forbidden", "Operations ledger is a cross-aisle view; restricted accounts need all-aisle access.", 403);
  }
  if (!hasPermission(auth, "canManageTasks")) {
    return apiError("forbidden", "Manager or admin permission is required to record operations ledger events.", 403);
  }
  const body = await readJson(request);
  if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
  const rawEvents = Array.isArray(body.events) ? body.events : (Array.isArray(body.entries) ? body.entries : (body.event ? [body.event] : []));
  if (!rawEvents.length) return apiError("bad_input", "events array is required.", 400);
  if (rawEvents.length > 200) return apiError("bad_input", "At most 200 events per request.", 400);
  try {
    await ensureMigrated(env);
    const actorName = clean(auth.display_name || auth.username || "api", 80);
    const actorRole = clean(auth.role || (auth.via === "token" ? "token" : ""), 30);
    const entries = [];
    let invalid = 0;
    for (const raw of rawEvents) {
      if (!raw || typeof raw !== "object") { invalid += 1; continue; }
      const action = clean(raw.action, 100);
      if (!action) { invalid += 1; continue; }
      const occurred = raw.occurred_at ? normalizeOccurredAt(raw.occurred_at) : nowIso();
      const source = clean(raw.source_system || raw.source || "external", 80);
      const category = clean(raw.category, 40).toLowerCase() || "other";
      const eventKey = clean(raw.event_key, 200) || `op:v1:record:${source}:${action}:${stableHash(JSON.stringify({
        occurred, db: raw.db_slug || "", entity: raw.entity_key || "", ref: raw.reference || "",
        detail: raw.detail || "", actor: raw.actor || actorName, qty: raw.qty_delta ?? "", amount: raw.amount_delta ?? "",
      }))}`;
      entries.push({
        event_key: eventKey, occurred_at: occurred, store_day: occurred.slice(0, 10),
        source_system: source, source_app: clean(raw.source_app || "api", 60), category, action,
        outcome: clean(raw.outcome || "ok", 20), actor: clean(raw.actor || actorName, 80),
        actor_role: clean(raw.actor_role || actorRole, 30), actor_id: Number(raw.actor_id || auth.id || 0),
        db_slug: clean(raw.db_slug, 120), entity_type: clean(raw.entity_type, 60),
        entity_key: clean(raw.entity_key, 200), reference: clean(raw.reference, 200),
        detail: clean(raw.detail, 4000), qty_delta: num(raw.qty_delta), amount_delta: num(raw.amount_delta),
        before_json: raw.before !== undefined ? JSON.stringify(raw.before) : clean(raw.before_json, 8000),
        after_json: raw.after !== undefined ? JSON.stringify(raw.after) : clean(raw.after_json, 8000),
        correlation_id: clean(raw.correlation_id, 160), source_ref: clean(raw.source_ref || "api", 200),
        source_table: "api_record", source_row_id: clean(raw.source_row_id, 120),
        device: clean(raw.device || auth.device || "", 48),
        metadata_json: raw.metadata && typeof raw.metadata === "object" ? raw.metadata : {},
      });
    }
    let inserted = 0;
    const chunkSize = 20;
    for (let i = 0; i < entries.length; i += chunkSize) {
      const chunk = entries.slice(i, i + chunkSize);
      if (typeof env.DB.batch === "function") {
        const results = await env.DB.batch(chunk.map((e) => ledgerInsertStatement(env, e)));
        for (const r of results || []) inserted += Number(r?.meta?.changes || 0);
      } else {
        for (const e of chunk) if (await insertLedgerEntry(env, e)) inserted += 1;
      }
    }
    return json({ ok: true, received: rawEvents.length, valid: entries.length, inserted,
      skipped: entries.length - inserted, invalid });
  } catch (err) {
    return migrationGuard(err) || apiError("ledger_record_failed", String(err?.message || err), 500);
  }
}

// Exposed for tests / callers needing category list.
export { LEDGER_CATEGORIES };
