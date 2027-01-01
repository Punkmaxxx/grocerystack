// Shared mapping of activity_log actions and generic ledger row insertion.
// Kept dependency-free so users.js logActivity can record into ops_ledger
// without importing the HTTP ledger module (avoids import cycles).
const clean = (v, max = 500) => String(v === null || v === undefined ? "" : v).trim().slice(0, max);
const nowIso = () => new Date().toISOString().replace(/\.\d{3}Z$/, "Z");

export function mapLedgerAction(action) {
  const a = clean(action, 100);
  if (/^dq-inbox/i.test(a)) return { category: "inbox", source_system: "data-quality-inbox", source_app: "web" };
  if (/^mapping-registry/i.test(a)) return { category: "registry", source_system: "mapping-registry", source_app: "web" };
  if (/daily-movement|daily_close|daily-close/i.test(a)) return { category: "movement", source_system: "copos-bridge", source_app: "web" };
  if (/^copos-bridge-counts|count-reconcile|^apply-counts/i.test(a)) return { category: "counts", source_system: "copos-bridge", source_app: "web" };
  if (/^copos-import-counts|^copos-count/i.test(a)) return { category: "counts", source_system: "copos-sim", source_app: "web" };
  if (/^price-batch/i.test(a)) return { category: "pricing", source_system: "price-batches", source_app: "web" };
  if (/price-sync|^price-/i.test(a)) return { category: "pricing", source_system: "copos-bridge", source_app: "web" };
  if (/^copos-amend|^amend/i.test(a)) return { category: "copos", source_system: "copos-bridge", source_app: "web" };
  if (/^copos-bridge/i.test(a)) return { category: "bridge", source_system: "copos-bridge", source_app: "web" };
  if (/^copos-/i.test(a)) return { category: "copos", source_system: "copos-sim", source_app: "web" };
  if (/^task-|^note-|^user-|^mention|^category-change/i.test(a)) return { category: "workflow", source_system: "workflow", source_app: "web" };
  if (/^add-checkin|^inventory-check|^backstock-move|^audit-stock|^sync-spoilage|^throw|^spoilage|^markdown|^restore-checkin|^delete-checkin|^expiry/i.test(a)) {
    return { category: "spoilage", source_system: "spoilage-tracker", source_app: "web" };
  }
  if (/^scan|^manual-add|^edit-|^delete-product|^restore-product|^move-product|^audit-scan|^create-database|^rename-database|^clear-database|^delete-database|^copy-database|^add-category|^rename-category|^delete-category|^inventory-override/i.test(a)) {
    return { category: "inventory", source_system: "barcode-inventory", source_app: "web" };
  }
  if (/^sync-|^sync$/i.test(a)) return { category: "sync", source_system: "barcode-inventory", source_app: "web" };
  if (/report|email/i.test(a)) return { category: "email", source_system: "spoilage-tracker", source_app: "web" };
  if (/^password|^login|^logout/i.test(a)) return { category: "admin", source_system: "users", source_app: "web" };
  return { category: "other", source_system: "web", source_app: "web" };
}

export function inferLedgerOutcome(detail) {
  const text = clean(detail, 500);
  if (/\b(error|failed|failure|exception)\b/i.test(text)) return "error";
  if (/\b(unchanged|skipped|no changes?)\b/i.test(text)) return "skipped";
  return "ok";
}

export function normalizeOccurredAt(value) {
  const raw = clean(value, 40);
  if (!raw) return nowIso();
  if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) return `${raw}T00:00:00Z`;
  if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(raw)) {
    const iso = raw.replace(" ", "T");
    return /[zZ]|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`;
  }
  const d = new Date(raw);
  return Number.isNaN(d.getTime()) ? nowIso() : d.toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function ledgerRowFromActivity(activity) {
  const action = clean(activity.action || "mutation", 100);
  const mapped = mapLedgerAction(action);
  const occurred = normalizeOccurredAt(activity.at);
  const target = clean(activity.target, 200);
  const detail = clean(activity.detail, 1200);
  return {
    event_key: `op:v1:activity:${Number(activity.id || 0)}`,
    occurred_at: occurred,
    ingested_at: nowIso(),
    store_day: occurred.slice(0, 10),
    source_system: mapped.source_system,
    source_app: mapped.source_app || "web",
    category: mapped.category,
    action,
    outcome: inferLedgerOutcome(detail),
    actor: clean(activity.actor, 80),
    actor_role: clean(activity.actor_role, 30),
    actor_id: 0,
    db_slug: clean(activity.db_slug, 120).toLowerCase(),
    entity_type: target ? "activity_target" : "",
    entity_key: target,
    reference: `activity:${Number(activity.id || 0)}`,
    detail: detail || target,
    qty_delta: null,
    amount_delta: null,
    before_json: "",
    after_json: "",
    correlation_id: "",
    source_ref: `activity_log:${Number(activity.id || 0)}`,
    source_table: "activity_log",
    source_row_id: String(Number(activity.id || 0)),
    device: clean(activity.device, 48),
    metadata_json: JSON.stringify({ actor_role: clean(activity.actor_role, 30), target, action }),
  };
}

export function ledgerInsertStatement(env, e) {
  return env.DB.prepare(
    `INSERT OR IGNORE INTO ops_ledger
      (event_key, occurred_at, ingested_at, store_day, source_system, source_app, category, action,
       outcome, actor, actor_role, actor_id, db_slug, entity_type, entity_key, reference, detail,
       qty_delta, amount_delta, before_json, after_json, correlation_id, source_ref,
       source_table, source_row_id, device, metadata_json)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
  ).bind(
      clean(e.event_key, 200), normalizeOccurredAt(e.occurred_at), clean(e.ingested_at, 40) || nowIso(),
      clean(e.store_day, 10) || normalizeOccurredAt(e.occurred_at).slice(0, 10),
      clean(e.source_system, 80), clean(e.source_app, 60), clean(e.category, 40) || "other",
      clean(e.action, 100), clean(e.outcome, 20) || "ok", clean(e.actor, 80), clean(e.actor_role, 30),
      Number(e.actor_id || 0), clean(e.db_slug, 120).toLowerCase(), clean(e.entity_type, 60),
      clean(e.entity_key, 200), clean(e.reference, 200), clean(e.detail, 4000),
      e.qty_delta === null || e.qty_delta === undefined || e.qty_delta === "" ? null : Number(e.qty_delta),
      e.amount_delta === null || e.amount_delta === undefined || e.amount_delta === "" ? null : Number(e.amount_delta),
      clean(e.before_json, 8000), clean(e.after_json, 8000), clean(e.correlation_id, 160),
      clean(e.source_ref, 200), clean(e.source_table, 80), clean(e.source_row_id, 120),
      clean(e.device, 48), typeof e.metadata_json === "string" ? e.metadata_json : JSON.stringify(e.metadata_json || {})
  );
}

export async function insertLedgerEntry(env, e) {
  if (!env || !env.DB || !e || !e.event_key || !e.occurred_at) return false;
  try {
    const res = await ledgerInsertStatement(env, e).run();
    return Number(res?.meta?.changes || 0) > 0;
  } catch (_) {
    return false; // ledger must never break the primary operation
  }
}

export async function insertActivityLedgerEntry(env, activity) {
  try {
    return await insertLedgerEntry(env, ledgerRowFromActivity(activity));
  } catch (_) {
    return false;
  }
}
