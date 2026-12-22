// Web CoPOS DB amendment API: safe preview + chunked apply to copos-tracker-db
// (env.COPOS_DB), with automatic cloud backups before every manual update and
// restore support. Mirrors desktop copos-bridge/copos_amend.py.
import { json, apiError, readJson, nowIso, todayInTZ } from "./util.js";
import { logActivity, actorLabel } from "./users.js";
import { SIM_ITEM_COLS, nextCoposRev, normalizeItemData } from "./copos_sim.js";
import { cleanText, ITEM_DEFAULTS } from "../public/co-pos/lib/format.js";
import {
  SUPPORTED_AMEND_KINDS, AMEND_KIND_LABELS, AMEND_GROUPS,
  sanitizeAmendRows, buildAmendEntries, amendCodeCandidates,
} from "../public/co-pos/lib/amend.js";

const BATCH = 80;
const MAX_BATCH_ROWS = 500;
const SIM_COL_SET = new Set(SIM_ITEM_COLS);
const ALL_ITEM_COLS = new Set(["code", ...SIM_ITEM_COLS, "created_at", "updated_at", "rev"]);

function canWrite(auth) { return Boolean(auth && auth.permissions && auth.permissions.canWriteInventory); }
function canAdmin(auth) { return Boolean(auth && auth.permissions && (auth.permissions.canManageDatabases || auth.permissions.canDeleteInventory)); }
function cleanJsonObject(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  try { return JSON.parse(JSON.stringify(raw)); } catch (_) { return {}; }
}
function parseJson(raw, fallback) {
  try { const v = JSON.parse(raw ?? ""); return v ?? fallback; } catch (_) { return fallback; }
}

function validateKind(kind) {
  if (!SUPPORTED_AMEND_KINDS.includes(kind)) {
    throw new Error(`Unsupported CoPOS amend file kind: ${kind}. Supported: ${SUPPORTED_AMEND_KINDS.join(", ")}.`);
  }
  return kind;
}

async function fetchTargetRows(env, sourceRows) {
  const candidates = new Set();
  for (const src of sourceRows || []) {
    for (const c of amendCodeCandidates(src.code)) {
      candidates.add(c);
      if (c.toLowerCase() !== c) candidates.add(c.toLowerCase());
    }
  }
  const list = [...candidates];
  const rows = new Map();
  for (let i = 0; i < list.length; i += BATCH) {
    const chunk = list.slice(i, i + BATCH);
    const ph = chunk.map(() => "?").join(",");
    const byCode = await env.COPOS_DB.prepare(
      `SELECT * FROM copos_items WHERE code IN (${ph})`
    ).bind(...chunk).all();
    for (const r of byCode.results || []) rows.set(r.code, r);
    const byAlt = await env.COPOS_DB.prepare(
      `SELECT * FROM copos_items WHERE alt_code IN (${ph})`
    ).bind(...chunk).all();
    for (const r of byAlt.results || []) rows.set(r.code, r);
  }
  return [...rows.values()];
}

export async function handleBridgeAmendPreview(request, env, auth) {
  const body = await readJson(request);
  if (!body || typeof body !== "object" || !Array.isArray(body.rows)) {
    return apiError("bad_request", "Invalid preview body (rows required).", 400);
  }
  if (body.rows.length > MAX_BATCH_ROWS) {
    return apiError("bad_input", `Too many rows in one preview batch (max ${MAX_BATCH_ROWS}).`, 400);
  }
  let kind;
  let sourceRows;
  try {
    kind = validateKind(cleanText(body.kind));
    sourceRows = sanitizeAmendRows(kind, body.rows);
  } catch (err) {
    return apiError("bad_input", err.message, 400);
  }
  const targetRows = await fetchTargetRows(env, sourceRows);
  let plan;
  try {
    plan = buildAmendEntries(kind, sourceRows, targetRows, {
      groups: body.groups ?? null,
      allow_new: body.allow_new === true,
    });
  } catch (err) {
    return apiError("bad_input", err.message, 400);
  }
  return json({
    ok: true, kind, label: AMEND_KIND_LABELS[kind] || kind,
    entries: plan.entries, counts: plan.counts,
  });
}

class AmendError extends Error {
  constructor(status, message, extra = {}) { super(message); this.status = status; this.extra = extra; }
}

async function createBackupHeader(env, auth, { kind, source_file, groups, event = "amend" }) {
  const now = nowIso();
  const id = `amend-${now.replace(/[-:TZ]/g, "").slice(0, 14)}-${crypto.randomUUID().slice(0, 8)}`;
  await env.COPOS_DB.prepare(
    `INSERT INTO copos_amend_backups(id, created_at, actor, kind, source_file, target, groups, status, event)
     VALUES(?,?,?,?,?,?,?,?,?)`
  ).bind(id, now, actorLabel(auth), kind || "", cleanText(source_file).slice(0, 240),
         "copos_items", JSON.stringify(Array.isArray(groups) ? groups : (groups ?? null)),
         "pending", event).run();
  return { id, created_at: now };
}

async function insertBackupRows(env, backupId, rows) {
  const statements = [];
  for (const r of rows) {
    statements.push(env.COPOS_DB.prepare(
      `INSERT OR REPLACE INTO copos_amend_backup_rows(backup_id, code, action, before_json)
       VALUES(?,?,?,?)`
    ).bind(backupId, r.code, r.action, r.before_json ?? null));
  }
  for (let i = 0; i < statements.length; i += BATCH) {
    await env.COPOS_DB.batch(statements.slice(i, i + BATCH));
  }
}

async function cleanupBackup(env, backupId) {
  try {
    await env.COPOS_DB.batch([
      env.COPOS_DB.prepare("DELETE FROM copos_amend_backup_rows WHERE backup_id = ?").bind(backupId),
      env.COPOS_DB.prepare("DELETE FROM copos_amend_backups WHERE id = ?").bind(backupId),
    ]);
  } catch (_) { /* best effort */ }
}

export async function handleBridgeAmendBackup(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot amend the CoPOS database.", 403);
  const body = await readJson(request);
  if (!body || typeof body !== "object") return apiError("bad_request", "Invalid backup body.", 400);
  let kind;
  try { kind = validateKind(cleanText(body.kind)); }
  catch (err) { return apiError("bad_input", err.message, 400); }
  const updates = [...new Set((Array.isArray(body.update_codes) ? body.update_codes : [])
    .map((c) => cleanText(c).replace(/^'/, "").trim()).filter(Boolean))];
  const creates = [...new Set((Array.isArray(body.create_codes) ? body.create_codes : [])
    .map((c) => cleanText(c).replace(/^'/, "").trim()).filter(Boolean))]
    .filter((c) => !updates.includes(c));
  if (!updates.length && !creates.length) return apiError("bad_input", "No items to back up.", 400);
  if (updates.length + creates.length > 30000) return apiError("bad_input", "Backup exceeds 30,000 rows.", 400);
  const now = nowIso();
  const actor = actorLabel(auth);
  let backup;
  try {
    backup = await createBackupHeader(env, auth, {
      kind, source_file: body.source_file || "", groups: body.groups || [],
    });
  } catch (err) {
    return apiError("server_error", `Could not create backup: ${err.message}`, 500);
  }
  try {
    const beforeRows = new Map();
    for (let i = 0; i < updates.length; i += BATCH) {
      const chunk = updates.slice(i, i + BATCH);
      const res = await env.COPOS_DB.prepare(
        `SELECT * FROM copos_items WHERE code IN (${chunk.map(() => "?").join(",")})`
      ).bind(...chunk).all();
      for (const r of res.results || []) beforeRows.set(r.code, r);
    }
    const missing = updates.filter((c) => !beforeRows.has(c));
    if (missing.length) {
      await cleanupBackup(env, backup.id);
      return apiError("not_found", `CoPOS item(s) not found for backup: ${missing.slice(0, 10).join(", ")}`, 404);
    }
    const existingCreates = [];
    for (let i = 0; i < creates.length; i += BATCH) {
      const chunk = creates.slice(i, i + BATCH);
      const res = await env.COPOS_DB.prepare(
        `SELECT code FROM copos_items WHERE code IN (${chunk.map(() => "?").join(",")})`
      ).bind(...chunk).all();
      for (const r of res.results || []) existingCreates.push(r.code);
    }
    if (existingCreates.length) {
      await cleanupBackup(env, backup.id);
      return apiError("conflict", `CoPOS item(s) already exist for new-item backup: ${existingCreates.slice(0, 10).join(", ")}`, 409);
    }
    const rows = [];
    for (const code of updates) rows.push({ code, action: "update", before_json: JSON.stringify(beforeRows.get(code)) });
    for (const code of creates) rows.push({ code, action: "create", before_json: null });
    await insertBackupRows(env, backup.id, rows);
    await env.COPOS_DB.prepare(
      `UPDATE copos_amend_backups SET row_count=?, update_count=?, create_count=? WHERE id=?`
    ).bind(rows.length, updates.length, creates.length, backup.id).run();
    return json({
      ok: true, backup_id: backup.id, created_at: backup.created_at,
      row_count: rows.length, update_count: updates.length, create_count: creates.length,
    });
  } catch (err) {
    await cleanupBackup(env, backup.id);
    return apiError("server_error", `Could not save backup: ${err.message}`, 500);
  }
}

export async function handleBridgeAmendApply(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot amend the CoPOS database.", 403);
  const body = await readJson(request);
  if (!body || typeof body !== "object" || !Array.isArray(body.rows)) {
    return apiError("bad_request", "Invalid apply body (rows required).", 400);
  }
  if (body.rows.length > MAX_BATCH_ROWS) {
    return apiError("bad_input", `Too many rows in one apply batch (max ${MAX_BATCH_ROWS}).`, 400);
  }
  const backupId = cleanText(body.backup_id);
  if (!backupId) return apiError("bad_input", "backup_id is required — preview/backup must run before apply.", 400);
  let kind;
  let sourceRows;
  try {
    kind = validateKind(cleanText(body.kind));
    sourceRows = sanitizeAmendRows(kind, body.rows);
  } catch (err) {
    return apiError("bad_input", err.message, 400);
  }
  const backup = await env.COPOS_DB.prepare(
    "SELECT * FROM copos_amend_backups WHERE id = ?"
  ).bind(backupId).first();
  if (!backup) return apiError("not_found", "Amendment backup not found.", 404);
  if (backup.event !== "amend" || backup.kind !== kind) {
    return apiError("bad_input", "Backup does not match this amendment kind.", 400);
  }
  const targetRows = await fetchTargetRows(env, sourceRows);
  let plan;
  try {
    plan = buildAmendEntries(kind, sourceRows, targetRows, {
      groups: body.groups ?? parseJson(backup.groups, null),
      allow_new: body.allow_new === true,
    });
  } catch (err) {
    return apiError("bad_input", err.message, 400);
  }
  const expected = new Map();
  for (const exp of Array.isArray(body.expected) ? body.expected : []) {
    if (exp && exp.source_code) expected.set(cleanText(exp.source_code), exp);
  }
  const conflicts = [];
  for (const e of plan.entries) {
    if (!["update", "new"].includes(e.status)) continue;
    if (!expected.size) continue;
    const exp = expected.get(e.source_code);
    if (!exp || exp.status !== e.status || cleanText(exp.target_code) !== cleanText(e.target_code)
        || (e.status === "update" && Number(exp.base_rev ?? e.base_rev) !== Number(e.base_rev))) {
      conflicts.push({ source_code: e.source_code, expected: exp || null,
                       current_status: e.status, target_code: e.target_code, base_rev: e.base_rev });
    }
  }
  if (conflicts.length) {
    return apiError("conflict",
      `CoPOS items changed since preview (${conflicts.slice(0, 5).map((c) => c.source_code).join(", ")}). Re-run Preview before applying. Backup ${backupId} is kept.`, 409);
  }
  const updateEntries = plan.entries.filter((e) => e.status === "update");
  const newEntries = plan.entries.filter((e) => e.status === "new" && plan_allow_new(body));
  if (!updateEntries.length && !newEntries.length) {
    return json({ ok: true, updated: 0, added: 0, unchanged: plan.counts.unchanged,
                  skipped: plan.counts.new + plan.counts.unknown, backup_id: backupId });
  }
  const now = nowIso();
  const rev = await nextCoposRev(env);
  let nextInt = 0;
  if (newEntries.length) {
    const m = await env.COPOS_DB.prepare("SELECT COALESCE(MAX(item_int), 0) AS m FROM copos_items").first();
    nextInt = Number(m?.m || 0) + 1;
  }
  const statements = [];
  let updated = 0, added = 0;
  const today = todayInTZ(env.STORE_TZ || "America/New_York");
  for (const e of updateEntries) {
    const data = {};
    for (const [k, v] of Object.entries(e.fields || {})) if (SIM_COL_SET.has(k)) data[k] = v;
    const rec = normalizeItemData(data, { templateOnly: true });
    if (rec.description !== undefined) rec.description = cleanText(rec.description);
    const keys = Object.keys(rec);
    if (!keys.length) continue;
    const sets = keys.map((k) => `${k} = ?`);
    const vals = keys.map((k) => rec[k]);
    let where = "code = ?";
    const params = [...vals, now, rev, e.target_code];
    if (e.base_rev !== null && e.base_rev !== undefined) {
      where += " AND rev = ?";
      params.push(e.base_rev);
    }
    statements.push(env.COPOS_DB.prepare(
      `UPDATE copos_items SET ${sets.join(", ")}, updated_at = ?, rev = ? WHERE ${where}`
    ).bind(...params));
    updated += 1;
  }
  for (const e of newEntries) {
    const rec = {};
    for (const [k, v] of Object.entries(e.fields || {})) if (SIM_COL_SET.has(k)) rec[k] = v;
    const norm = normalizeItemData(rec, { templateOnly: true });
    const vals = {};
    for (const key of SIM_ITEM_COLS) {
      if (key in norm) vals[key] = norm[key];
      else if (key in ITEM_DEFAULTS) vals[key] = ITEM_DEFAULTS[key];
      else if (["unit_cost", "margin", "unit_srp", "case_cost", "case_retail", "qty_case",
                "single_item_price", "member_price", "bottle_deposit", "tare_weight", "expiry_days",
                "qty_received", "sale_price", "sale_cost", "member_sale_price", "qty_on_hand",
                "reorder_level", "ideal_level", "sales_6mo"].includes(key)) vals[key] = null;
      else vals[key] = "";
      vals[key] = vals[key] ?? (typeof ITEM_DEFAULTS[key] === "number" ? null : "");
    }
    vals.code = e.target_code;
    if (!vals.description) vals.description = cleanText(e.fields.description || "");
    if (!vals.active) vals.active = "Y";
    if (!vals.food_item) vals.food_item = "Y";
    if (!vals.item_units) vals.item_units = "EA";
    if (!vals.department) vals.department = "1";
    if (!vals.date_added) vals.date_added = today;
    vals.item_int = nextInt;
    nextInt += 1;
    vals.created_at = now;
    vals.updated_at = now;
    const cols = [...SIM_ITEM_COLS, "created_at", "updated_at", "rev"];
    const params = [...SIM_ITEM_COLS.map((k) => (k === "code" ? e.target_code : vals[k])), now, now, rev];
    statements.push(env.COPOS_DB.prepare(
      `INSERT INTO copos_items(${cols.map((c) => `"${c}"`).join(", ")}) VALUES(${cols.map(() => "?").join(", ")})`
    ).bind(...params));
    added += 1;
  }
  try {
    for (let i = 0; i < statements.length; i += BATCH) {
      await env.COPOS_DB.batch(statements.slice(i, i + BATCH));
    }
  } catch (err) {
    return apiError("server_error", `CoPOS amendment batch failed: ${err.message} (backup ${backupId} kept)`, 500);
  }
  return json({
    ok: true, updated, added, unchanged: plan.counts.unchanged,
    skipped: plan.counts.new + plan.counts.unknown, backup_id: backupId, rev,
  });
}

function plan_allow_new(body) {
  return body.allow_new === true;
}

export async function handleBridgeAmendFinalize(request, env, auth) {
  if (!canWrite(auth)) return apiError("forbidden", "Your account cannot amend the CoPOS database.", 403);
  const body = await readJson(request);
  if (!body || typeof body !== "object") return apiError("bad_request", "Invalid finalize body.", 400);
  const backupId = cleanText(body.backup_id);
  const backup = await env.COPOS_DB.prepare(
    "SELECT * FROM copos_amend_backups WHERE id = ?"
  ).bind(backupId).first();
  if (!backup) return apiError("not_found", "Amendment backup not found.", 404);
  const summary = cleanJsonObject(body.summary);
  await env.COPOS_DB.prepare(
    "UPDATE copos_amend_backups SET status = 'applied', summary = ? WHERE id = ?"
  ).bind(JSON.stringify(summary), backupId).run();
  await logActivity(env, auth, "copos-amend", {
    target: "copos_items",
    detail: `CoPOS amendment applied (${backup.kind} · ${backup.source_file || "file"}) — `
      + `updated ${summary.updated ?? 0}, added ${summary.added ?? 0}, backup ${backupId}`,
  });
  // Retention: keep newest 20 amend backups (pre-restore snapshots are kept separately count-limited).
  try {
    const old = await env.COPOS_DB.prepare(
      "SELECT id FROM copos_amend_backups WHERE event = 'amend' AND status != 'pending' ORDER BY created_at DESC"
    ).all();
    const drop = (old.results || []).slice(20).map((r) => r.id);
    if (drop.length) {
      const stmts = [];
      for (const id of drop) {
        stmts.push(env.COPOS_DB.prepare("DELETE FROM copos_amend_backup_rows WHERE backup_id = ?").bind(id));
        stmts.push(env.COPOS_DB.prepare("DELETE FROM copos_amend_backups WHERE id = ?").bind(id));
      }
      for (let i = 0; i < stmts.length; i += BATCH) await env.COPOS_DB.batch(stmts.slice(i, i + BATCH));
    }
  } catch (_) { /* retention best effort */ }
  return json({ ok: true, backup_id: backupId });
}

export async function handleBridgeAmendBackups(env) {
  const res = await env.COPOS_DB.prepare(
    `SELECT id, created_at, actor, kind, source_file, status, row_count, update_count,
            create_count, summary, restored_at, restored_by, safety_backup_id, event
       FROM copos_amend_backups ORDER BY created_at DESC LIMIT 30`
  ).all();
  const backups = (res.results || []).map((r) => ({
    ...r, summary: parseJson(r.summary, {}),
  }));
  return json({ ok: true, backups });
}

export async function handleBridgeAmendRestore(request, env, auth) {
  if (!canAdmin(auth)) return apiError("forbidden", "Admin permission is required to restore a CoPOS backup change.", 403);
  const body = await readJson(request);
  if (!body || typeof body !== "object") return apiError("bad_request", "Invalid restore body.", 400);
  const backupId = cleanText(body.backup_id);
  const backup = await env.COPOS_DB.prepare(
    "SELECT * FROM copos_amend_backups WHERE id = ?"
  ).bind(backupId).first();
  if (!backup) return apiError("not_found", "Amendment backup not found.", 404);
  if (backup.event === "pre-restore") return apiError("bad_input", "That entry is a safety snapshot, not an amendment backup.", 400);
  if (backup.status === "restored") return apiError("bad_input", "That backup was already restored.", 400);
  const rowsRes = await env.COPOS_DB.prepare(
    "SELECT code, action, before_json FROM copos_amend_backup_rows WHERE backup_id = ?"
  ).bind(backupId).all();
  const rows = rowsRes.results || [];
  if (!rows.length) return apiError("bad_input", "Backup has no item rows.", 400);
  // Safety snapshot of the CURRENT rows first (same as desktop BackupLedger restore).
  const updateCodes = [];
  for (const r of rows) {
    let current = null;
    try {
      current = await env.COPOS_DB.prepare("SELECT * FROM copos_items WHERE code = ?").bind(r.code).first();
    } catch (_) { current = null; }
    if (current) updateCodes.push(r.code);
  }
  let safety = null;
  try {
    safety = await createBackupHeader(env, auth, {
      kind: backup.kind, source_file: backup.source_file,
      groups: parseJson(backup.groups, []), event: "pre-restore",
    });
    const sRows = [];
    for (const code of updateCodes) {
      const cur = await env.COPOS_DB.prepare("SELECT * FROM copos_items WHERE code = ?").bind(code).first();
      if (cur) sRows.push({ code, action: "update", before_json: JSON.stringify(cur) });
    }
    await insertBackupRows(env, safety.id, sRows);
    await env.COPOS_DB.prepare(
      "UPDATE copos_amend_backups SET row_count=?, update_count=?, create_count=0, status='applied', summary=? WHERE id=?"
    ).bind(sRows.length, sRows.length, JSON.stringify({ restore_of: backupId }), safety.id).run();
  } catch (err) {
    return apiError("server_error", `Could not create pre-restore safety backup: ${err.message}`, 500);
  }
  const statements = [];
  let restoredRows = 0, removedRows = 0;
  for (const r of rows) {
    if (r.action === "create") {
      statements.push(env.COPOS_DB.prepare("DELETE FROM copos_items WHERE code = ?").bind(r.code));
      removedRows += 1;
      continue;
    }
    const before = parseJson(r.before_json, null);
    if (!before || typeof before !== "object") continue;
    const cols = Object.keys(before).filter((c) => ALL_ITEM_COLS.has(c));
    if (!cols.length) continue;
    statements.push(env.COPOS_DB.prepare(
      `INSERT OR REPLACE INTO copos_items(${cols.map((c) => `"${c}"`).join(", ")}) VALUES(${cols.map(() => "?").join(", ")})`
    ).bind(...cols.map((c) => before[c])));
    restoredRows += 1;
  }
  try {
    for (let i = 0; i < statements.length; i += BATCH) {
      await env.COPOS_DB.batch(statements.slice(i, i + BATCH));
    }
    await env.COPOS_DB.prepare(
      "UPDATE copos_amend_backups SET restored_at = ?, restored_by = ?, safety_backup_id = ?, status = 'restored' WHERE id = ?"
    ).bind(nowIso(), actorLabel(auth), safety.id, backupId).run();
  } catch (err) {
    return apiError("server_error", `Restore failed: ${err.message} (safety backup ${safety.id})`, 500);
  }
  await logActivity(env, auth, "copos-amend-restore", {
    target: "copos_items",
    detail: `Restored CoPOS amendment backup ${backupId}: ${restoredRows} row(s), ${removedRows} created row(s) removed; safety backup ${safety.id}`,
  });
  return json({
    ok: true, restored_rows: restoredRows, removed_rows: removedRows,
    safety_backup_id: safety.id, restored_from: backupId,
  });
}
