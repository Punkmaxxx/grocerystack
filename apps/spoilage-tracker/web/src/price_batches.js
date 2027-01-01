// Price batches: staged SRP/Cost changes with approve -> scheduled/approved ->
// auto-apply when due -> rollback using stored previous values.
import { json, apiError, readJson, nowIso } from "./util.js";
import { aisleAccessFor, hasPermission } from "./util.js";

export const PRICE_BATCH_STATUSES = ["draft", "approved", "scheduled", "applied", "rolled_back"];
const MAX_LINES = 500;
const MAX_PRICE = 1000000;

const clean = (v, max = 200) => String(v === null || v === undefined ? "" : v).trim().slice(0, max);
const numOrNull = (v) => {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : NaN;
};

function isAdmin(auth) {
  return !auth || auth.via === "token"
    || (auth.role === "admin" && hasPermission(auth, "canManagePriceBatches"));
}
function isManager(auth) {
  return isAdmin(auth) || ((auth && auth.role !== "readonly") && hasPermission(auth, "canManagePriceBatches"));
}
function actorOf(auth) {
  return clean(auth && (auth.display_name || auth.username) || (auth && auth.via === "token" ? "API token" : "Price Admin"), 80) || "Price Admin";
}
function actorId(auth) {
  return Number(auth && auth.id || 0) || 0;
}
function canManageAisle(auth, slug) {
  if (isAdmin(auth)) return true;
  if (!auth || auth.role !== "manager") return false;
  return ["write", "manage"].includes(aisleAccessFor(auth, slug));
}
function canViewAisle(auth, slug) {
  if (isManager(auth) && isAdmin(auth)) return true;
  if (!auth || auth.role !== "manager") return false;
  return ["read", "write", "manage"].includes(aisleAccessFor(auth, slug));
}
function todayDate() {
  return new Date().toISOString().slice(0, 10);
}
function validDate(s) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return false;
  const d = new Date(`${s}T00:00:00Z`);
  return !Number.isNaN(d.getTime()) && d.toISOString().slice(0, 10) === s;
}
function parseBatch(row) {
  if (!row) return null;
  return {
    ...row,
    id: Number(row.id),
    line_count: Number(row.line_count || 0),
    rev: Number(row.rev || 0),
    deleted: Number(row.deleted || 0),
    effective_date: row.effective_date || "",
    status: row.status || "draft",
  };
}
function nullableNumber(v) {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}
function parseLine(row) {
  if (!row) return null;
  return {
    ...row,
    id: Number(row.id),
    batch_id: Number(row.batch_id),
    new_srp: nullableNumber(row.new_srp),
    new_cost: nullableNumber(row.new_cost),
    base_srp: nullableNumber(row.base_srp),
    base_cost: nullableNumber(row.base_cost),
    prev_srp: nullableNumber(row.prev_srp),
    prev_cost: nullableNumber(row.prev_cost),
    rev: Number(row.rev || 0),
  };
}
function money(v) {
  const n = nullableNumber(v);
  return n === null ? "—" : `$${n.toFixed(2)}`;
}
async function logPriceActivity(env, auth, action, detail) {
  try {
    const at = nowIso();
    const actor = auth ? actorOf(auth) : "Scheduled auto-apply";
    const role = auth ? clean(auth.role || (auth.via === "token" ? "admin" : ""), 40) : "system";
    await env.DB.prepare(
      "INSERT INTO activity_log (at, actor, actor_role, device, action, db_slug, target, detail) VALUES (?, ?, ?, '', ?, '', ?, ?)"
    ).bind(at, actor, role, action, "", detail).run();
  } catch (_) { /* activity logging must not break price work */ }
}
async function loadProduct(env, dbSlug, upc) {
  return env.DB.prepare(
    `SELECT p.db_slug, p.upc, p.title, p.srp, p.cost, p.updated_at, p.rev
       FROM inventory_products p JOIN inventory_databases d ON d.slug = p.db_slug
      WHERE p.db_slug = ? AND p.upc = ? AND p.deleted = 0 AND d.deleted = 0`
  ).bind(String(dbSlug), String(upc)).first();
}
async function batchLines(env, id) {
  const res = await env.DB.prepare(
    "SELECT * FROM price_batch_lines WHERE batch_id = ? AND deleted = 0 ORDER BY id ASC"
  ).bind(Number(id)).all();
  return (res.results || []).map(parseLine).filter(Boolean);
}
async function getBatch(env, id) {
  const row = await env.DB.prepare(
    `SELECT b.*, (SELECT COUNT(*) FROM price_batch_lines l WHERE l.batch_id = b.id AND l.deleted = 0) AS line_count
       FROM price_batches b WHERE b.id = ? AND b.deleted = 0`
  ).bind(Number(id)).first();
  if (!row) return null;
  const batch = parseBatch(row);
  batch.lines = await batchLines(env, batch.id);
  return batch;
}
async function canViewBatch(auth, batch) {
  if (isAdmin(auth)) return true;
  if (!auth || auth.role !== "manager") return false;
  const slugs = new Set((batch.lines || batch._db_slugs || []).map((l) => l.db_slug || l));
  for (const slug of slugs) if (!canViewAisle(auth, slug)) return false;
  return true;
}
async function validateLine(env, auth, raw) {
  if (!raw || typeof raw !== "object") return { error: "Line must be an object." };
  let dbSlug = clean(raw.db_slug, 120);
  const upc = clean(raw.upc, 80);
  if (!upc) return { error: "Each line needs a UPC." };
  const autoDetect = !dbSlug || ["__auto__", "auto", "auto-detect"].includes(dbSlug.toLowerCase());
  if (autoDetect) {
    const res = await env.DB.prepare(
      `SELECT p.db_slug, p.upc, p.title, p.srp, p.cost
         FROM inventory_products p JOIN inventory_databases d ON d.slug = p.db_slug AND d.deleted = 0
        WHERE p.upc = ? AND p.deleted = 0
        ORDER BY d.sort_order, d.slug, p.upc`
    ).bind(upc).all();
    const candidates = (res.results || []).filter((p) => canManageAisle(auth, p.db_slug));
    if (!candidates.length) {
      return { error: `No active product with UPC ${upc} was found in an aisle you can edit.` };
    }
    const picked = candidates[0];
    dbSlug = String(picked.db_slug || "");
  } else if (!canManageAisle(auth, dbSlug)) {
    return { error: `You do not have write access to aisle ${dbSlug}.` };
  }
  let product = await loadProduct(env, dbSlug, upc);
  if (!product) {
    if (autoDetect) return { error: `No active product with UPC ${upc} was found in an aisle you can edit.` };
    const alt = await env.DB.prepare(
      `SELECT DISTINCT p.db_slug FROM inventory_products p JOIN inventory_databases d ON d.slug = p.db_slug AND d.deleted = 0
        WHERE p.upc = ? AND p.deleted = 0 ORDER BY d.sort_order, p.db_slug`
    ).bind(upc).all();
    const where = (alt.results || []).map((r) => r.db_slug).filter((slug) => canManageAisle(auth, slug));
    return {
      error: where.length
        ? `No active product ${upc} in aisle ${dbSlug} — found in ${where.join(", ")}. Choose that aisle, or use Auto-detect aisle.`
        : `No active product ${upc} in aisle ${dbSlug}.`,
    };
  }
  const newSrp = numOrNull(raw.new_srp);
  const newCost = numOrNull(raw.new_cost);
  if (Number.isNaN(newSrp) || Number.isNaN(newCost)) return { error: "New SRP and Cost must be numbers." };
  if (newSrp !== null && (newSrp < 0 || newSrp > MAX_PRICE)) return { error: "SRP must be between 0 and 1,000,000." };
  if (newCost !== null && (newCost < 0 || newCost > MAX_PRICE)) return { error: "Cost must be between 0 and 1,000,000." };
  if (newSrp === null && newCost === null) return { error: "Set a new SRP and/or new Cost for each line." };
  return {
    line: {
      db_slug: dbSlug, upc, title: product.title || "", note: clean(raw.note, 500),
      new_srp: newSrp, new_cost: newCost, base_srp: nullableNumber(product.srp), base_cost: nullableNumber(product.cost),
    },
  };
}

async function applyDueBatches(env) {
  let rows;
  try {
    const res = await env.DB.prepare(
      `SELECT id FROM price_batches
        WHERE deleted = 0 AND status = 'scheduled' AND effective_date != '' AND effective_date <= ?
        ORDER BY effective_date ASC, id ASC LIMIT 25`
    ).bind(todayDate()).all();
    rows = res.results || [];
  } catch (_) { return []; }
  const applied = [];
  for (const row of rows) {
    try {
      const out = await applyBatchInternal(env, Number(row.id), null);
      if (out && !out.conflict) applied.push(Number(row.id));
    } catch (err) {
      console.error("price batch auto-apply failed:", err && err.stack ? err.stack : err);
    }
  }
  return applied;
}

async function applyBatchInternal(env, batchId, auth) {
  const before = await getBatch(env, batchId);
  if (!before) return { error: apiError("not_found", "Price batch not found.", 404) };
  if (!["approved", "scheduled"].includes(before.status)) {
    return { error: apiError("bad_input", `Only approved or scheduled batches can be applied (this one is ${before.status}).`, 400) };
  }
  if (before.status === "scheduled" && before.effective_date && before.effective_date > todayDate()) {
    return { error: apiError("bad_input", `This batch is not due until ${before.effective_date}.`, 400) };
  }
  const now = nowIso();
  const claim = await env.DB.prepare(
    "UPDATE price_batches SET status = 'applying', updated_at = ?, rev = rev + 1 WHERE id = ? AND status IN ('approved','scheduled') AND rev = ? AND deleted = 0"
  ).bind(now, batchId, before.rev).run();
  if (Number(claim.meta?.changes || 0) === 0) {
    return { conflict: true, error: apiError("conflict", "Price batch changed on another device — reload and try again.", 409) };
  }
  const actorName = auth ? actorOf(auth) : "Scheduled auto-apply";
  let appliedCount = 0, skippedCount = 0;
  try {
    const lines = await batchLines(env, batchId);
    for (const line of lines) {
      const product = await loadProduct(env, line.db_slug, line.upc);
      let result = "applied", detail = "";
      if (!product) {
        result = "missing";
        detail = "Product no longer exists in this aisle.";
      } else if (line.new_srp === null && line.new_cost === null) {
        result = "noop";
        detail = "No price fields set.";
      } else {
        const curSrp = nullableNumber(product.srp);
        const curCost = nullableNumber(product.cost);
        const srpChanged = line.new_srp !== null && (curSrp === null || Math.abs(curSrp - line.new_srp) > 1e-6);
        const costChanged = line.new_cost !== null && (curCost === null || Math.abs(curCost - line.new_cost) > 1e-6);
        if (!srpChanged && !costChanged) {
          result = "noop";
          detail = "Product already has the target price values.";
        } else {
          const sets = [], vals = [];
          const bits = [];
          if (line.new_srp !== null) { sets.push("srp = ?"); vals.push(line.new_srp); bits.push(`SRP ${money(curSrp)} → ${money(line.new_srp)}`); }
          if (line.new_cost !== null) { sets.push("cost = ?"); vals.push(line.new_cost); bits.push(`Cost ${money(curCost)} → ${money(line.new_cost)}`); }
          await env.DB.prepare(
            `UPDATE inventory_products SET ${sets.join(", ")}, rev = rev + 1, updated_at = ?
              WHERE db_slug = ? AND upc = ? AND deleted = 0`
          ).bind(...vals, now, line.db_slug, line.upc).run();
          try {
            const prov = [];
            if (line.new_srp !== null) prov.push({
              entity_type: "product", entity_key: line.upc, field_name: "srp",
              value: String(line.new_srp), source_system: "Price batch",
              source_ref: `#${batchId}`, confidence: 1.0, updated_by: actorName,
            });
            if (line.new_cost !== null) prov.push({
              entity_type: "product", entity_key: line.upc, field_name: "cost",
              value: String(line.new_cost), source_system: "Price batch",
              source_ref: `#${batchId}`, confidence: 1.0, updated_by: actorName,
            });
            if (prov.length) {
              const mod = await import("./mapping_registry.js");
              if (mod && mod.recordProvenance) await mod.recordProvenance(env, auth, prov);
            }
          } catch (_) { /* provenance best-effort */ }
          detail = bits.join(", ");
          // Previous values are snapshotted at apply time for rollback.
          await env.DB.prepare(
            `UPDATE price_batch_lines SET prev_srp = ?, prev_cost = ?, result = 'applied', result_detail = ?,
               applied_at = ?, updated_at = ?, rev = rev + 1 WHERE id = ?`
          ).bind(curSrp, curCost, detail, now, now, line.id).run();
          appliedCount += 1;
          continue;
        }
      }
      if (result !== "applied") skippedCount += 1;
      await env.DB.prepare(
        "UPDATE price_batch_lines SET result = ?, result_detail = ?, updated_at = ?, rev = rev + 1 WHERE id = ?"
      ).bind(result, detail, now, line.id).run();
    }
    await env.DB.prepare(
      `UPDATE price_batches SET status = 'applied', applied_at = ?, applied_by = ?, updated_at = ?, rev = rev + 1
        WHERE id = ? AND status = 'applying'`
    ).bind(now, actorName, now, batchId).run();
    await logPriceActivity(env, auth, "price-batch-apply",
      `applied batch #${batchId} "${before.title}" (${appliedCount} lines changed${skippedCount ? `, ${skippedCount} skipped` : ""})`);
    return { batch: await getBatch(env, batchId), applied: appliedCount, skipped: skippedCount };
  } catch (err) {
    await env.DB.prepare(
      "UPDATE price_batches SET status = ?, updated_at = ?, rev = rev + 1 WHERE id = ? AND status = 'applying'"
    ).bind(before.status, nowIso(), batchId).run().catch(() => {});
    throw err;
  }
}

export async function applyDuePriceBatches(env) { return await applyDueBatches(env); }

export async function handlePriceBatches(request, env, auth, url) {
  const method = String(request.method || "GET").toUpperCase();
  const path = url.pathname.replace(/\/+$/, "") || "/";
  if (!env || !env.DB) return apiError("server_error", "Database unavailable.", 503);
  if (!isManager(auth)) return apiError("forbidden", "Manager or admin permission is required for price batches.", 403);
  // --- collection ---------------------------------------------------------
  if (path === "/api/price-batches") {
    if (method === "GET") {
      const autoApplied = await applyDueBatches(env);
      let rows;
      try {
        rows = await env.DB.prepare(
          `SELECT b.*, (SELECT COUNT(*) FROM price_batch_lines l WHERE l.batch_id = b.id AND l.deleted = 0) AS line_count
             FROM price_batches b WHERE b.deleted = 0 ORDER BY b.id DESC LIMIT 100`
        ).all();
      } catch (err) {
        return apiError("server_error", "Price batches are not available until migration 0014 is applied.", 503);
      }
      const items = [];
      for (const row of rows.results || []) {
        const batch = parseBatch(row);
        if (!isAdmin(auth)) {
          const slugsRes = await env.DB.prepare(
            "SELECT DISTINCT db_slug FROM price_batch_lines WHERE batch_id = ? AND deleted = 0"
          ).bind(batch.id).all();
          const slugs = (slugsRes.results || []).map((x) => x.db_slug);
          if (slugs.some((s) => !canViewAisle(auth, s))) continue;
        }
        items.push({ ...batch, lines: undefined });
      }
      const status = clean(url.searchParams.get("status"), 30);
      return json({
        batches: items.filter((b) => (!status || status === "all" ? true : b.status === status)),
        statuses: PRICE_BATCH_STATUSES, auto_applied: autoApplied,
        can_approve: isAdmin(auth), can_edit: isManager(auth),
      });
    }
    if (method === "POST") {
      const body = await readJson(request);
      if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
      const title = clean(body.title, 200);
      if (!title) return apiError("bad_input", "Batch title is required.", 400);
      const effective = clean(body.effective_date, 20);
      if (effective && !validDate(effective)) return apiError("bad_input", "Effective date must be YYYY-MM-DD.", 400);
      const rawLines = Array.isArray(body.lines) ? body.lines : [];
      if (rawLines.length > MAX_LINES) return apiError("bad_input", `At most ${MAX_LINES} lines per batch.`, 400);
      const seen = new Set();
      const prepared = [];
      for (const raw of rawLines) {
        const checked = await validateLine(env, auth, raw);
        if (checked.error) return apiError("bad_input", checked.error, 400);
        const key = `${checked.line.db_slug}\u0000${checked.line.upc}`;
        if (seen.has(key)) return apiError("bad_input", `Duplicate line for ${checked.line.upc} in ${checked.line.db_slug}.`, 400);
        seen.add(key);
        prepared.push(checked.line);
      }
      const now = nowIso();
      const actorName = actorOf(auth);
      const res = await env.DB.prepare(
        `INSERT INTO price_batches (title, note, status, effective_date, created_by_id, created_by_username, created_by_name, created_at, updated_at, rev)
         VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, ?, 1)`
      ).bind(title, clean(body.note, 1000), effective, actorId(auth), clean(auth && auth.username, 80), actorName, now, now).run();
      const batchId = Number(res.meta?.last_row_id || 0);
      for (const line of prepared) {
        await env.DB.prepare(
          `INSERT INTO price_batch_lines (batch_id, db_slug, upc, title, note, new_srp, new_cost, base_srp, base_cost, created_at, updated_at, rev)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)`
        ).bind(batchId, line.db_slug, line.upc, line.title, line.note, line.new_srp, line.new_cost, line.base_srp, line.base_cost, now, now).run();
      }
      await logPriceActivity(env, auth, "price-batch-create", `created draft price batch #${batchId} "${title}" (${prepared.length} lines)`);
      return json({ ok: true, batch: await getBatch(env, batchId) }, 201);
    }
    return apiError("method_not_allowed", "Method not allowed.", 405);
  }

  // --- action routes ------------------------------------------------------
  const actionMatch = /^\/api\/price-batches\/(\d+)\/(approve|apply|rollback)$/.exec(path);
  if (actionMatch) {
    if (method !== "POST") return apiError("method_not_allowed", "Method not allowed.", 405);
    const batchId = Number(actionMatch[1]);
    const action = actionMatch[2];
    if (!isAdmin(auth)) return apiError("forbidden", "Admin permission is required to approve, apply or roll back price batches.", 403);
    const batch = await getBatch(env, batchId);
    if (!batch) return apiError("not_found", "Price batch not found.", 404);
    const now = nowIso();
    if (action === "approve") {
      if (batch.status !== "draft") return apiError("bad_input", `Only draft batches can be approved (this one is ${batch.status}).`, 400);
      if (!batch.lines.length) return apiError("bad_input", "Add at least one price line before approving.", 400);
      if (batch.effective_date && !validDate(batch.effective_date)) return apiError("bad_input", "Effective date must be YYYY-MM-DD.", 400);
      const next = batch.effective_date ? "scheduled" : "approved";
      const res = await env.DB.prepare(
        "UPDATE price_batches SET status = ?, approved_at = ?, approved_by = ?, updated_at = ?, rev = rev + 1 WHERE id = ? AND status = 'draft' AND rev = ?"
      ).bind(next, now, actorOf(auth), now, batchId, batch.rev).run();
      if (Number(res.meta?.changes || 0) === 0) return apiError("conflict", "Batch changed on another device — reload and try again.", 409);
      await logPriceActivity(env, auth, "price-batch-approve",
        `approved price batch #${batchId} "${batch.title}" → ${next}${batch.effective_date ? ` (effective ${batch.effective_date})` : ""}`);
      return json({ ok: true, batch: await getBatch(env, batchId) });
    }
    if (action === "apply") {
      const out = await applyBatchInternal(env, batchId, auth);
      if (out.error) return out.error;
      return json({ ok: true, ...out, batch: await getBatch(env, batchId) });
    }
    if (action === "rollback") {
      if (batch.status !== "applied") return apiError("bad_input", `Only applied batches can be rolled back (this one is ${batch.status}).`, 400);
      const lines = batch.lines || [];
      let restored = 0, skipped = 0;
      for (const line of lines) {
        if (line.result !== "applied" || !line.applied_at) continue;
        const product = await loadProduct(env, line.db_slug, line.upc);
        let conflictMessage = "";
        if (!product) conflictMessage = "Product no longer exists; cannot roll back.";
        else {
          const curSrp = nullableNumber(product.srp), curCost = nullableNumber(product.cost);
          if (line.new_srp !== null && (curSrp === null || Math.abs(curSrp - line.new_srp) > 1e-6)) {
            conflictMessage = `SRP changed since apply (now ${money(curSrp)}); not overwriting.`;
          } else if (line.new_cost !== null && (curCost === null || Math.abs(curCost - line.new_cost) > 1e-6)) {
            conflictMessage = `Cost changed since apply (now ${money(curCost)}); not overwriting.`;
          }
        }
        if (conflictMessage) {
          skipped += 1;
          await env.DB.prepare(
            "UPDATE price_batch_lines SET result = 'conflict', result_detail = ?, updated_at = ?, rev = rev + 1 WHERE id = ?"
          ).bind(conflictMessage, now, line.id).run();
          continue;
        }
        const sets = [], vals = [];
        if (line.new_srp !== null) { sets.push("srp = ?"); vals.push(line.prev_srp); }
        if (line.new_cost !== null) { sets.push("cost = ?"); vals.push(line.prev_cost); }
        if (sets.length) {
          await env.DB.prepare(
            `UPDATE inventory_products SET ${sets.join(", ")}, rev = rev + 1, updated_at = ?
              WHERE db_slug = ? AND upc = ? AND deleted = 0`
          ).bind(...vals, now, line.db_slug, line.upc).run();
        }
        restored += 1;
        const bits = [];
        if (line.new_srp !== null) bits.push(`SRP ${money(line.new_srp)} → ${money(line.prev_srp)}`);
        if (line.new_cost !== null) bits.push(`Cost ${money(line.new_cost)} → ${money(line.prev_cost)}`);
        await env.DB.prepare(
          `UPDATE price_batch_lines SET result = 'rolled_back', result_detail = ?, rolled_back_at = ?, updated_at = ?, rev = rev + 1 WHERE id = ?`
        ).bind(bits.join(", "), now, now, line.id).run();
      }
      await env.DB.prepare(
        "UPDATE price_batches SET status = 'rolled_back', rolled_back_at = ?, rolled_back_by = ?, updated_at = ?, rev = rev + 1 WHERE id = ?"
      ).bind(now, actorOf(auth), now, batchId).run();
      await logPriceActivity(env, auth, "price-batch-rollback",
        `rolled back price batch #${batchId} "${batch.title}" (${restored} lines restored${skipped ? `, ${skipped} conflicts skipped` : ""})`);
      return json({ ok: true, restored, skipped, batch: await getBatch(env, batchId) });
    }
  }

  // --- item detail / edit -------------------------------------------------
  const idMatch = /^\/api\/price-batches\/(\d+)$/.exec(path);
  if (!idMatch) return apiError("not_found", "Price batch route not found.", 404);
  const batchId = Number(idMatch[1]);
  if (method === "GET") {
    await applyDueBatches(env);
    const batch = await getBatch(env, batchId);
    if (!batch) return apiError("not_found", "Price batch not found.", 404);
    if (!(await canViewBatch(auth, batch))) return apiError("forbidden", "You cannot view this batch’s aisles.", 403);
    return json({ batch, statuses: PRICE_BATCH_STATUSES, can_approve: isAdmin(auth), can_edit: isManager(auth) });
  }
  if (method === "PATCH") {
    const batch = await getBatch(env, batchId);
    if (!batch) return apiError("not_found", "Price batch not found.", 404);
    if (!(await canViewBatch(auth, batch)) || !isManager(auth)) return apiError("forbidden", "You cannot edit this price batch.", 403);
    if (batch.status !== "draft") return apiError("bad_input", "Only draft price batches can be edited. Create a new batch for further changes.", 400);
    const body = await readJson(request);
    if (!body) return apiError("bad_request", "Invalid JSON body.", 400);
    if (body.base_rev !== undefined && body.base_rev !== null && body.base_rev !== "" && Number(body.base_rev) !== batch.rev) {
      return json({ error: "conflict", message: "Batch changed on another device — reload and try again.", batch }, 409);
    }
    const sets = [], vals = [];
    if (body.title !== undefined) {
      const title = clean(body.title, 200);
      if (!title) return apiError("bad_input", "Batch title is required.", 400);
      sets.push("title = ?"); vals.push(title);
    }
    if (body.note !== undefined) { sets.push("note = ?"); vals.push(clean(body.note, 1000)); }
    if (body.effective_date !== undefined) {
      const effective = clean(body.effective_date, 20);
      if (effective && !validDate(effective)) return apiError("bad_input", "Effective date must be YYYY-MM-DD.", 400);
      sets.push("effective_date = ?"); vals.push(effective);
    }
    const removeIds = Array.isArray(body.remove_line_ids)
      ? [...new Set(body.remove_line_ids.map((x) => Number(x)).filter((x) => Number.isInteger(x) && x > 0))]
      : [];
    if (removeIds.length) {
      const placeholders = removeIds.map(() => "?").join(",");
      await env.DB.prepare(`DELETE FROM price_batch_lines WHERE batch_id = ? AND id IN (${placeholders})`)
        .bind(batchId, ...removeIds).run();
    }
    const addRaw = Array.isArray(body.add_lines) ? body.add_lines : [];
    if (addRaw.length > MAX_LINES) return apiError("bad_input", `At most ${MAX_LINES} lines per batch.`, 400);
    if (addRaw.length) {
      const existing = await batchLines(env, batchId);
      if (existing.length + addRaw.length > MAX_LINES) return apiError("bad_input", `At most ${MAX_LINES} lines per batch.`, 400);
      const seen = new Set(existing.map((l) => `${l.db_slug}\u0000${l.upc}`));
      const prepared = [];
      for (const raw of addRaw) {
        const checked = await validateLine(env, auth, raw);
        if (checked.error) return apiError("bad_input", checked.error, 400);
        const key = `${checked.line.db_slug}\u0000${checked.line.upc}`;
        if (seen.has(key)) return apiError("bad_input", `Duplicate line for ${checked.line.upc} in ${checked.line.db_slug}.`, 400);
        seen.add(key); prepared.push(checked.line);
      }
      const now = nowIso();
      for (const line of prepared) {
        await env.DB.prepare(
          `INSERT INTO price_batch_lines (batch_id, db_slug, upc, title, note, new_srp, new_cost, base_srp, base_cost, created_at, updated_at, rev)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)`
        ).bind(batchId, line.db_slug, line.upc, line.title, line.note, line.new_srp, line.new_cost, line.base_srp, line.base_cost, now, now).run();
      }
    }
    if (sets.length || addRaw.length || removeIds.length) {
      const now = nowIso();
      const allSets = [...sets, "updated_at = ?", "rev = rev + 1"];
      await env.DB.prepare(
        `UPDATE price_batches SET ${allSets.join(", ")} WHERE id = ? AND status = 'draft' AND rev = ?`
      ).bind(...vals, now, batchId, batch.rev).run();
      const updated = await getBatch(env, batchId);
      await logPriceActivity(env, auth, "price-batch-update",
        `updated draft price batch #${batchId} "${updated.title}" (${updated.lines.length} lines)`);
      return json({ ok: true, batch: updated });
    }
    return json({ ok: true, batch });
  }
  return apiError("method_not_allowed", "Method not allowed.", 405);
}
