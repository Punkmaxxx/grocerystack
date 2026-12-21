// Daily expiring report + Brevo HTTP email delivery, sourced from D1.
//
// Coming 7-day week (today + next 6 days by default), color-coded HTML table
// (today red / tomorrow orange / in 2 days yellow) and red-flag notices for
// large quantities expiring in 3-4 days.
//
// Endpoints:
//   GET/POST /api/run-daily-email   Bearer CRON_SECRET, ?dry=1, ?days=N
//   GET      /api/report/recipients Admin: stored running list + fallback
//   PUT/POST /api/report/recipients Admin: replace running recipient list
//   POST     /api/report/send-email Admin: send the week report now (Brevo)
//
// Env/secrets:
//   BREVO_API_KEY             Brevo v3 API key (xkeysib-...); required to send
//   DAILY_EMAIL_TO            fallback recipient(s), comma/semicolon separated
//   DAILY_EMAIL_FROM          sender, "Name <addr>" or bare address (var)
//   DAILY_EMAIL_SUBJECT_PREFIX  default "Spoilage report"
//   REPORT_DAYS               days ahead (default 6 = 7-day coming week)
//   RED_FLAG_UNITS            units threshold for 3-4 day red flags (default 12)
//   BREVO_API_BASE            optional override (tests), default https://api.brevo.com
//   STORE_TZ                  store timezone (today date)

import { json, apiError, timingSafeEqual, todayInTZ, readJson, nowIso, addDaysIso } from "./util.js";
import {
  queryReport, redFlagItems, redFlagLines, redFlagThreshold, DEFAULT_REPORT_DAYS,
} from "./spoilage.js";
import { logActivity, actorLabel } from "./users.js";

const DEFAULT_PREFIX = "Spoilage report";
const DEFAULT_FROM = "Spoilage Tracker <spoilage@store.example.invalid>";
const MAX_RECIPIENTS = 50;

const ROW_COLORS = {
  0: ["#fee2e2", "#991b1b"], // today — red
  1: ["#ffedd5", "#9a3412"], // tomorrow — orange
  2: ["#fef9c3", "#854d0e"], // in 2 days — yellow
};
const DEFAULT_ROW = ["#ffffff", "#1d1d1f"];

function escHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function dayHeading(offset, iso) {
  if (offset === 0) return `Today — ${iso}`;
  if (offset === 1) return `Tomorrow — ${iso}`;
  return `In ${offset} days — ${iso}`;
}

function itemsForDay(entries, iso) {
  return entries
    .filter((e) => e.expiration_date === iso)
    .sort((a, b) => {
      const at = String(a.title || "").toLowerCase();
      const bt = String(b.title || "").toLowerCase();
      if (at < bt) return -1;
      if (at > bt) return 1;
      const au = String(a.upc || "");
      const bu = String(b.upc || "");
      if (au < bu) return -1;
      if (au > bu) return 1;
      return Number(a.id || 0) - Number(b.id || 0);
    });
}

function dayStatusLabel(offset) {
  if (offset === 0) return "Today";
  if (offset === 1) return "Tomorrow";
  return `In ${offset} days`;
}

export function buildReportText(entries, today, daysAhead, redFlags = null, threshold = null) {
  const flags = redFlags || redFlagItems(entries, today, threshold == null ? undefined : threshold);
  const lines = [`Spoilage report — ${today}`, ""];
  if (flags.length) {
    lines.push(...redFlagLines(flags));
    lines.push("");
  }
  for (let offset = 0; offset <= daysAhead; offset += 1) {
    const iso = addDaysIso(today, offset);
    const items = itemsForDay(entries, iso);
    const plural = items.length === 1 ? "item" : "items";
    lines.push(`${dayHeading(offset, iso)}  (${items.length} ${plural})`);
    if (!items.length) lines.push("  (none)");
    for (const e of items) {
      const extras = [e.brand, e.source_db].filter(Boolean).map(String);
      const qty = Number(e.remaining_quantity != null
        ? e.remaining_quantity : Math.max(0, Number(e.quantity || 0) - Number(e.thrown_away || 0)));
      let line = `  • ${e.title || "(unknown product)"} — ${qty} units — UPC ${e.upc}`;
      if (Number(e.thrown_away || 0) > 0) line += ` (${Number(e.thrown_away)} thrown away)`;
      if (extras.length) line += " · " + extras.join(" · ");
      lines.push(line);
    }
    lines.push("");
  }
  return lines.join("\n").replace(/\s+$/, "") + "\n";
}

export function buildReportHtml(entries, today, daysAhead, redFlags = null, threshold = null) {
  const flags = redFlags || redFlagItems(entries, today, threshold == null ? undefined : threshold);
  const weekDays = daysAhead + 1;
  const lastDay = addDaysIso(today, daysAhead);
  const parts = [
    "<!DOCTYPE html><html><head><meta charset='utf-8'>",
    "<style>",
    "body{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;",
    "color:#1d1d1f;background:#f5f5f7;margin:0;padding:24px}",
    ".card{max-width:720px;margin:0 auto;background:#fff;border-radius:12px;",
    "padding:22px 24px;border:1px solid #d2d2d7}",
    "h1{font-size:20px;margin:0 0 4px}",
    ".sub{color:#86868b;font-size:13px;margin:0 0 18px}",
    "h2{font-size:15px;margin:18px 0 6px}",
    "table{width:100%;border-collapse:collapse;font-size:13px}",
    "th{text-align:left;color:#86868b;font-weight:600;padding:6px 8px;",
    "border-bottom:1px solid #e5e5ea}",
    "td{padding:7px 8px;border-bottom:1px solid #f0f0f3;vertical-align:top}",
    ".qty{text-align:right;font-weight:600}",
    ".none{color:#86868b;font-style:italic;padding:6px 8px}",
    ".flag{background:#fee2e2;border:1px solid #ef4444;color:#991b1b;",
    "border-radius:8px;padding:10px 12px;margin:0 0 16px;font-size:13px}",
    "</style></head><body><div class='card'>",
    "<h1>🛒 Spoilage report</h1>",
    `<p class='sub'>${escHtml(today)} — coming week (${weekDays} days: today through ${escHtml(lastDay)}). Remove or put on sale.</p>`,
    "<p style='font-size:12px;margin:0 0 14px;color:#6e6e73'>Color key: "
      + "<span style='background-color:#fee2e2;color:#991b1b;padding:2px 7px;border-radius:5px'>Today — red</span> "
      + "<span style='background-color:#ffedd5;color:#9a3412;padding:2px 7px;border-radius:5px'>Tomorrow — orange</span> "
      + "<span style='background-color:#fef9c3;color:#854d0e;padding:2px 7px;border-radius:5px'>In 2 days — yellow</span></p>",
  ];
  if (flags.length) {
    parts.push("<div class='flag' style='background-color:#fee2e2;border:1px solid #ef4444;color:#991b1b'>"
      + "<strong>🚩 RED FLAG — plan a sale</strong>"
      + "<span>Large quantities expiring in 3–4 days:</span><ul>");
    for (const f of flags) {
      const extra = [f.brand, f.source_db].filter(Boolean).map(escHtml).join(" · ");
      const dates = (f.dates || []).join(", ");
      let line = `${escHtml(f.title || "(unknown product)")} — <b>${Number(f.units || 0)} units</b> — UPC ${escHtml(f.upc || "")}`;
      if (dates) line += ` (${escHtml(dates)})`;
      if (extra) line += ` · ${extra}`;
      parts.push(`<li>${line}</li>`);
    }
    parts.push("</ul></div>");
  }
  for (let offset = 0; offset <= daysAhead; offset += 1) {
    const iso = addDaysIso(today, offset);
    const items = itemsForDay(entries, iso);
    const plural = items.length === 1 ? "item" : "items";
    parts.push(`<h2>${escHtml(dayHeading(offset, iso))} (${items.length} ${plural})</h2>`);
    if (!items.length) {
      parts.push("<div class='none'>None</div>");
      continue;
    }
    const [bg, fg] = ROW_COLORS[offset] || DEFAULT_ROW;
    const rowStyle = ` style='background-color:${bg};color:${fg}'`;
    const cellStyle = ` style='color:${fg}'`;
    const statusLabel = escHtml(dayStatusLabel(offset));
    parts.push("<table><tr><th>Status</th><th>Product</th><th>UPC</th>"
      + "<th>Brand / Source</th><th>Location</th><th class='qty'>Stock</th></tr>");
    for (const e of items) {
      const title = escHtml(e.title || "(unknown product)");
      const upc = escHtml(e.upc || "");
      const extra = [e.brand, e.source_db].filter(Boolean).map(escHtml).join(" · ");
      const location = escHtml(e.location || "backstock");
      const stock = Number(e.remaining_quantity != null
        ? e.remaining_quantity : Math.max(0, Number(e.quantity || 0) - Number(e.thrown_away || 0)));
      parts.push(`<tr${rowStyle}><td${cellStyle}>${statusLabel}</td>`
        + `<td${cellStyle}>${title}</td><td${cellStyle}>${upc}</td>`
        + `<td${cellStyle}>${extra}</td><td${cellStyle}>${location}</td>`
        + `<td class='qty'${cellStyle}>${stock}</td></tr>`);
    }
    parts.push("</table>");
  }
  parts.push("</div></body></html>");
  return parts.join("");
}

export function buildReportSubject(prefix, today, count) {
  const plural = count === 1 ? "item" : "items";
  return `${prefix} — ${today}` + (count ? ` (${count} ${plural} expiring)` : " (none expiring)");
}

function parseSender(raw) {
  const s = String(raw || "").trim() || DEFAULT_FROM;
  const m = /^(.*?)\s*<([^<>]+)>$/.exec(s);
  if (m) {
    const name = m[1].trim().replace(/^["']|["']$/g, "");
    const email = m[2].trim();
    return name ? { name, email } : { email };
  }
  return { email: s };
}

export function isValidRecipient(email) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(String(email || "").trim());
}

export function parseRecipients(raw) {
  const list = Array.isArray(raw) ? raw : String(raw ?? "").split(/[,;\n]+/);
  const out = [];
  const seen = new Set();
  for (const item of list) {
    const s = String(item ?? "").trim();
    if (!s) continue;
    const m = /<([^<>]+)>/.exec(s);
    const email = (m ? m[1] : s).trim();
    const key = email.toLowerCase();
    if (email && isValidRecipient(email) && !seen.has(key)) {
      seen.add(key);
      out.push(email);
    }
  }
  return out;
}

export function resolveReportDays(env, rawDays) {
  const defaultDays = Number.parseInt(env && env.REPORT_DAYS != null ? env.REPORT_DAYS : "", 10);
  const fallback = Number.isFinite(defaultDays) ? defaultDays : DEFAULT_REPORT_DAYS;
  const parsed = rawDays == null || rawDays === "" ? fallback : Number.parseInt(rawDays, 10);
  return Math.max(0, Math.min(30, Number.isFinite(parsed) ? parsed : fallback));
}

export async function readStoredRecipients(env) {
  try {
    const res = await env.DB.prepare(
      "SELECT email FROM report_recipients ORDER BY email COLLATE NOCASE"
    ).all();
    return (res.results || []).map((r) => String(r.email || "").trim()).filter(Boolean);
  } catch (_) {
    return [];
  }
}

export async function resolveReportRecipients(env) {
  const stored = await readStoredRecipients(env);
  const fallback = parseRecipients(env.DAILY_EMAIL_TO);
  if (stored.length) {
    return { recipients: stored, stored, fallback, source: "list" };
  }
  return { recipients: fallback, stored, fallback, source: "env" };
}

export function renderDailyReport(env, entries, today, daysAhead) {
  const prefix = String(env.DAILY_EMAIL_SUBJECT_PREFIX || DEFAULT_PREFIX).trim() || DEFAULT_PREFIX;
  const threshold = redFlagThreshold(env);
  const redFlags = redFlagItems(entries, today, threshold);
  return {
    subject: buildReportSubject(prefix, today, entries.length),
    text: buildReportText(entries, today, daysAhead, redFlags),
    html: buildReportHtml(entries, today, daysAhead, redFlags),
    count: entries.length,
    red_flags: redFlags,
    red_flag_units: threshold,
  };
}

async function sendWithBrevo(env, message, sender, recipients) {
  const base = String(env.BREVO_API_BASE || "https://api.brevo.com").trim().replace(/\/+$/, "");
  const payload = {
    sender,
    to: recipients.map((email) => ({ email })),
    subject: message.subject,
    htmlContent: message.html,
    textContent: message.text,
  };
  let resp;
  try {
    resp = await fetch(`${base}/v3/smtp/email`, {
      method: "POST",
      headers: {
        "api-key": String(env.BREVO_API_KEY || ""),
        "content-type": "application/json",
        "accept": "application/json",
        "user-agent": "spoilage-tracker-daily-email/1.0",
      },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    return { ok: false, status: 502, detail: `Brevo request failed: ${err && err.message ? err.message : err}` };
  }
  let body = {};
  try { body = await resp.json(); } catch (_) { /* non-JSON response */ }
  if (!resp.ok) {
    const detail = body && (body.message || body.error) ? String(body.message || body.error) : "";
    return {
      ok: false, status: 502,
      detail: `Brevo send failed (HTTP ${resp.status})${detail ? `: ${detail}` : ""}`,
    };
  }
  return { ok: true, messageId: body.messageId || body.message_id || "", response: body };
}

function canManageRecipients(auth) {
  return !!(auth && ((auth.permissions && auth.permissions.canManageRecipients) || auth.role === "admin"));
}

function canSendReportEmail(auth) {
  return !!(auth && ((auth.permissions && auth.permissions.canSendReportEmail) || auth.role === "admin"));
}

export async function handleReportRecipients(request, env, auth, url) {
  if (!canManageRecipients(auth)) {
    return apiError("forbidden", "Admin permission is required to manage report recipients.", 403);
  }
  const method = String(request.method || "GET").toUpperCase();
  if (method === "GET") {
    const stored = await readStoredRecipients(env);
    const fallback = parseRecipients(env.DAILY_EMAIL_TO);
    const effective = stored.length ? stored : fallback;
    return json({
      ok: true, recipients: stored, fallback, effective,
      source: stored.length ? "list" : "env",
    });
  }
  if (method !== "PUT" && method !== "POST") {
    return apiError("method_not_allowed", "Use GET, PUT or POST.", 405);
  }
  const body = await readJson(request);
  if (!body || typeof body !== "object" || Array.isArray(body)) {
    return apiError("bad_request", "Invalid JSON body.", 400);
  }
  const raw = body.emails !== undefined ? body.emails : body.recipients;
  if (raw === undefined || raw === null) {
    return apiError("bad_input", "Provide an emails array (or newline/comma-separated text).", 400);
  }
  const items = Array.isArray(raw) ? raw : String(raw).split(/[,;\n]+/);
  const list = [];
  const invalid = [];
  const seen = new Set();
  for (const item of items) {
    const s = String(item ?? "").trim();
    if (!s) continue;
    const m = /<([^<>]+)>/.exec(s);
    const email = (m ? m[1] : s).trim().toLowerCase();
    if (!isValidRecipient(email)) {
      invalid.push(String(item).trim());
      continue;
    }
    if (seen.has(email)) continue;
    seen.add(email);
    list.push(email);
  }
  if (invalid.length) {
    return apiError("bad_input", `Invalid email address(es): ${invalid.join(", ")}`, 400);
  }
  if (list.length > MAX_RECIPIENTS) {
    return apiError("bad_input", `Too many recipients (max ${MAX_RECIPIENTS}).`, 400);
  }
  const now = nowIso();
  const actor = actorLabel(auth);
  const stmts = [env.DB.prepare("DELETE FROM report_recipients")];
  for (const email of list) {
    stmts.push(
      env.DB.prepare(
        "INSERT INTO report_recipients (email, created_at, created_by) VALUES (?, ?, ?)"
      ).bind(email, now, actor),
    );
  }
  await env.DB.batch(stmts);
  await logActivity(env, auth, "update-report-recipients", {
    target: "report",
    detail: `saved report recipient list (${list.length} address${list.length === 1 ? "" : "es"})`,
  });
  const fallback = parseRecipients(env.DAILY_EMAIL_TO);
  const effective = list.length ? list : fallback;
  return json({
    ok: true, recipients: list, fallback, effective,
    source: list.length ? "list" : "env",
  });
}

export async function handleSendReportEmail(request, env, auth, url) {
  if (!canSendReportEmail(auth)) {
    return apiError("forbidden", "Admin permission is required to send the report email.", 403);
  }
  let body = {};
  try {
    body = (await readJson(request)) || {};
  } catch (_) {
    body = {};
  }
  const rawDays = url.searchParams.get("days")
    ?? (body && body.days !== undefined && body.days !== null ? body.days : null);
  const today = todayInTZ(env.STORE_TZ);
  const days = resolveReportDays(env, rawDays);
  const entries = await queryReport(env, today, days);
  const message = renderDailyReport(env, entries, today, days);
  const rinfo = await resolveReportRecipients(env);
  if (!env.BREVO_API_KEY) {
    return apiError("server_not_configured",
      "BREVO_API_KEY is not set on the Worker; cannot send the report email.", 503);
  }
  if (!rinfo.recipients.length) {
    return apiError("server_not_configured",
      "No report recipients are configured — add addresses to the admin recipient list or set DAILY_EMAIL_TO.", 503);
  }
  if (url.searchParams.get("dry") === "1") {
    return json({
      ok: true, dry: true, sent: false, today, days, count: entries.length,
      subject: message.subject, text: message.text, html: message.html,
      recipients: rinfo.recipients, recipients_source: rinfo.source,
      red_flags: message.red_flags,
    });
  }
  const sender = parseSender(env.DAILY_EMAIL_FROM || DEFAULT_FROM);
  const sent = await sendWithBrevo(env, message, sender, rinfo.recipients);
  if (!sent.ok) return apiError("email_failed", sent.detail, sent.status);
  await logActivity(env, auth, "send-report-email", {
    target: "report",
    detail: `sent week report to ${rinfo.recipients.length} recipient(s): ${message.subject}`,
  });
  return json({
    ok: true, dry: false, sent: true, today, days, count: entries.length,
    subject: message.subject, sent_to: rinfo.recipients.length,
    recipients: rinfo.recipients, recipients_source: rinfo.source,
    red_flags: message.red_flags, messageId: sent.messageId || "",
  });
}

export async function handleRunDailyEmail(request, env, url) {
  if (!env.CRON_SECRET) {
    return apiError("server_not_configured", "CRON_SECRET is not set on the Worker.", 503);
  }
  const supplied = request.headers.get("Authorization") || "";
  if (!timingSafeEqual(supplied, `Bearer ${env.CRON_SECRET}`)) {
    return apiError("unauthorized", "Unauthorized.", 401);
  }

  const today = todayInTZ(env.STORE_TZ);
  const days = resolveReportDays(env, url.searchParams.get("days"));
  const entries = await queryReport(env, today, days);
  const message = renderDailyReport(env, entries, today, days);
  const rinfo = await resolveReportRecipients(env);

  if (url.searchParams.get("dry") === "1") {
    return json({
      ok: true, dry: true, sent: false, today, days, count: entries.length,
      subject: message.subject, text: message.text, html: message.html,
      red_flags: message.red_flags,
      config: {
        brevo_key_configured: !!env.BREVO_API_KEY,
        from: String(env.DAILY_EMAIL_FROM || DEFAULT_FROM),
        to_count: rinfo.recipients.length,
        recipients_source: rinfo.source,
        report_days: days,
        red_flag_units: message.red_flag_units,
      },
    });
  }

  if (!env.BREVO_API_KEY) {
    return apiError("server_not_configured",
      "BREVO_API_KEY is not set on the Worker; cannot send the D1 daily email yet.", 503);
  }
  if (!rinfo.recipients.length) {
    return apiError("server_not_configured",
      "No report recipients are configured (admin list is empty and DAILY_EMAIL_TO is not set).", 503);
  }
  const sender = parseSender(env.DAILY_EMAIL_FROM || DEFAULT_FROM);
  const sent = await sendWithBrevo(env, message, sender, rinfo.recipients);
  if (!sent.ok) return apiError("email_failed", sent.detail, sent.status);
  return json({
    ok: true, dry: false, sent: true, today, days, count: entries.length,
    subject: message.subject, sent_to: rinfo.recipients.length,
    recipients_source: rinfo.source, messageId: sent.messageId || "",
  });
}
