// Daily expiring report + Brevo HTTP email delivery, sourced from D1.
//
// Coming 7-day week (today + next 6 days by default), color-coded HTML table
// (today red / tomorrow orange / in 2 days yellow) and red-flag notices for
// large quantities expiring in 3-4 days.
//
// Endpoints:
//   GET/POST /api/run-daily-email   Bearer CRON_SECRET, ?dry=1, ?force=1, ?days=N
//   GET      /api/report/recipients Admin: stored running list + fallback + schedule
//   PUT/POST /api/report/recipients Admin: replace running recipient list + schedule
//   POST     /api/report/send-email Admin: send the week report now to every recipient (Brevo)
//   POST     /api/report/mark-sent  Admin: record a send from the desktop SMTP path for scheduling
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
  shortDateFlagItems,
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
const DEFAULT_SEND_TIME = "07:00";
const DEFAULT_FREQUENCY = "daily";
export const REPORT_FREQUENCY_OPTIONS = [
  { value: "twice_daily", label: "2x a day" },
  { value: "daily", label: "1x a day" },
  { value: "every_3_days", label: "1x 3 days" },
  { value: "weekly", label: "1x week" },
];
const FREQUENCY_ALIASES = {
  twice_daily: "twice_daily", "2x_a_day": "twice_daily", "2x_daily": "twice_daily",
  twice: "twice_daily", "2x": "twice_daily",
  daily: "daily", "1x_a_day": "daily", "1x_daily": "daily", "1x": "daily",
  every_3_days: "every_3_days", "1x_3_days": "every_3_days",
  "3_days": "every_3_days", every3days: "every_3_days",
  every_three_days: "every_3_days",
  weekly: "weekly", week: "weekly", "1x_week": "weekly",
  "1x_weekly": "weekly", "1x_a_week": "weekly",
};

export function normalizeSendTime(value) {
  const s = String(value ?? "").trim();
  const m = /^(\d{1,2}):(\d{2})$/.exec(s);
  if (!m) throw new Error("Send time must be HH:MM (24-hour), e.g. 07:00.");
  const hour = Number(m[1]);
  const minute = Number(m[2]);
  if (!(hour >= 0 && hour <= 23 && minute >= 0 && minute <= 59)) {
    throw new Error("Send time must be HH:MM (24-hour), e.g. 07:00.");
  }
  return `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
}

export function normalizeFrequency(value) {
  const key = String(value ?? "").trim().toLowerCase().replace(/[\s-]+/g, "_");
  const out = FREQUENCY_ALIASES[key];
  if (!out) {
    throw new Error("Frequency must be twice_daily, daily, every_3_days or weekly.");
  }
  return out;
}

export function frequencyLabel(value) {
  try {
    const key = normalizeFrequency(value);
    const found = REPORT_FREQUENCY_OPTIONS.find((o) => o.value === key);
    return found ? found.label : key;
  } catch (_) {
    return String(value || "");
  }
}

function toDate(value) {
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value;
  if (value == null || value === "") return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

function dateKeyMs(dateKey) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dateKey || ""));
  if (!m) return NaN;
  return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
}

function shiftDateKey(dateKey, days) {
  const ms = dateKeyMs(dateKey);
  if (!Number.isFinite(ms)) return dateKey;
  return new Date(ms + days * 86400000).toISOString().slice(0, 10);
}

function minutesToHHMM(totalMinutes) {
  const m = ((Math.round(totalMinutes) % 1440) + 1440) % 1440;
  return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
}

export function localParts(value, tz = "UTC") {
  const d = toDate(value);
  if (!d) return null;
  const zone = String(tz || "UTC").trim() || "UTC";
  let parts;
  try {
    parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    }).formatToParts(d);
  } catch (_) {
    parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "UTC", year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    }).formatToParts(d);
  }
  const map = {};
  for (const p of parts) map[p.type] = p.value;
  const dateKey = `${map.year}-${map.month}-${map.day}`;
  const hour = Number(map.hour) % 24;
  const minute = Number(map.minute) % 60;
  return {
    dateKey,
    dateMs: dateKeyMs(dateKey),
    hour, minute,
    minutes: hour * 60 + minute,
    stamp: `${dateKey}T${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`,
  };
}

function latestTwiceDailySlot(nowParts, targetMinutes) {
  const slotMinutes = [targetMinutes, (targetMinutes + 720) % 1440].sort((a, b) => a - b);
  let chosen = null;
  for (const m of slotMinutes) if (m <= nowParts.minutes) chosen = m;
  if (chosen == null) {
    return {
      dateKey: shiftDateKey(nowParts.dateKey, -1),
      minutes: slotMinutes[slotMinutes.length - 1],
      today: false,
    };
  }
  return { dateKey: nowParts.dateKey, minutes: chosen, today: true };
}

/** True when the saved schedule is due at `now` for the store timezone. */
export function scheduleDue(now, sendTime, frequency, lastSentAt, tz = "UTC") {
  const time = normalizeSendTime(sendTime);
  const freq = normalizeFrequency(frequency);
  const [hour, minute] = time.split(":").map(Number);
  const target = hour * 60 + minute;
  const nowParts = localParts(now, tz);
  if (!nowParts) return false;
  const lastParts = lastSentAt ? localParts(lastSentAt, tz) : null;
  if (freq === "twice_daily") {
    const slot = latestTwiceDailySlot(nowParts, target);
    if (!lastParts) return slot.today;
    const slotStamp = `${slot.dateKey}T${minutesToHHMM(slot.minutes)}`;
    return lastParts.stamp < slotStamp;
  }
  if (nowParts.minutes < target) return false;
  if (!lastParts) return true;
  const days = Math.floor((nowParts.dateMs - lastParts.dateMs) / 86400000);
  if (freq === "daily") return days >= 1;
  if (freq === "every_3_days") return days >= 3;
  if (freq === "weekly") return days >= 7;
  return false;
}

export function schedulePayload(settings, env = {}) {
  const st = settings || {};
  return {
    send_time: st.send_time || DEFAULT_SEND_TIME,
    frequency: st.frequency || DEFAULT_FREQUENCY,
    frequency_label: frequencyLabel(st.frequency || DEFAULT_FREQUENCY),
    timezone: String(env.STORE_TZ || "UTC"),
    last_sent_at: String(st.last_sent_at || ""),
    last_sent_date: String(st.last_sent_date || ""),
    updated_at: String(st.updated_at || ""),
    updated_by: String(st.updated_by || ""),
  };
}

export async function readReportSettings(env) {
  const defaults = {
    send_time: DEFAULT_SEND_TIME, frequency: DEFAULT_FREQUENCY,
    last_sent_at: "", last_sent_date: "", updated_at: "", updated_by: "",
  };
  try {
    const row = await env.DB.prepare(
      `SELECT send_time, frequency, last_sent_at, last_sent_date, updated_at, updated_by
         FROM report_settings WHERE id = 1`
    ).first();
    if (!row) return defaults;
    let sendTime = DEFAULT_SEND_TIME;
    let frequency = DEFAULT_FREQUENCY;
    try { sendTime = normalizeSendTime(row.send_time); } catch (_) {}
    try { frequency = normalizeFrequency(row.frequency); } catch (_) {}
    return {
      send_time: sendTime, frequency,
      last_sent_at: String(row.last_sent_at || ""),
      last_sent_date: String(row.last_sent_date || ""),
      updated_at: String(row.updated_at || ""),
      updated_by: String(row.updated_by || ""),
    };
  } catch (_) {
    return defaults;
  }
}

export async function writeReportSettings(env, schedule, auth = null) {
  const sendTime = normalizeSendTime(schedule && schedule.send_time);
  const frequency = normalizeFrequency(schedule && schedule.frequency);
  const now = nowIso();
  const actor = actorLabel(auth);
  await env.DB.prepare(
    `INSERT INTO report_settings (id, send_time, frequency, updated_at, updated_by)
     VALUES (1, ?, ?, ?, ?)
     ON CONFLICT(id) DO UPDATE SET send_time = excluded.send_time,
       frequency = excluded.frequency, updated_at = excluded.updated_at,
       updated_by = excluded.updated_by`
  ).bind(sendTime, frequency, now, actor).run();
  return readReportSettings(env);
}

export async function recordReportSent(env, whenIso = nowIso(), tz = env.STORE_TZ) {
  const sentAt = toDate(whenIso) ? toDate(whenIso).toISOString() : nowIso();
  const local = localParts(sentAt, tz);
  const sentDate = local ? local.dateKey : "";
  try {
    await env.DB.prepare(
      `INSERT INTO report_settings (id, send_time, frequency, last_sent_at, last_sent_date)
       VALUES (1, ?, ?, ?, ?)
       ON CONFLICT(id) DO UPDATE SET last_sent_at = excluded.last_sent_at,
         last_sent_date = excluded.last_sent_date`
    ).bind(DEFAULT_SEND_TIME, DEFAULT_FREQUENCY, sentAt, sentDate).run();
  } catch (_) { /* report_settings may be absent on older local DBs */ }
  return { last_sent_at: sentAt, last_sent_date: sentDate };
}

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

function shortDateLines(flags) {
  return (flags || []).map((f) => {
    const title = f.title || "(unknown product)";
    const dates = (f.dates || []).join(", ");
    const days = (f.days || []).slice().sort((a, b) => a - b);
    let when = "";
    if (days.length) {
      if (days[0] < 0) when = `expired ${Math.abs(days[0])} days ago`;
      else if (days[0] === 0) when = "expires today";
      else when = `expires in ${days[0]} day(s)`;
    }
    let line = `🚩 SHORT-DATED DELIVERY — contact vendor for credit: ${title} — ${f.units} units`
      + (when ? ` (${when})` : "") + ` — UPC ${f.upc}`;
    if (dates) line += ` (${dates})`;
    return line;
  });
}

export function buildReportText(entries, today, daysAhead, redFlags = null, threshold = null,
                                shortFlags = null) {
  const flags = redFlags || redFlagItems(entries, today, threshold == null ? undefined : threshold);
  const shortItems = shortFlags || shortDateFlagItems(entries, today);
  const lines = [`Spoilage report — ${today}`, ""];
  if (flags.length) {
    lines.push(...redFlagLines(flags));
    lines.push("");
  }
  if (shortItems.length) {
    lines.push(...shortDateLines(shortItems));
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

export function buildReportHtml(entries, today, daysAhead, redFlags = null, threshold = null,
                                shortFlags = null) {
  const flags = redFlags || redFlagItems(entries, today, threshold == null ? undefined : threshold);
  const shortItems = shortFlags || shortDateFlagItems(entries, today);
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
  if (shortItems.length) {
    parts.push("<div class='flag' style='background-color:#fecaca;border:2px solid #dc2626;color:#991b1b'>"
      + "<strong>🚩 SHORT-DATED DELIVERY — contact vendor for credit</strong><ul>");
    for (const f of shortItems) {
      parts.push(`<li>${escHtml(shortDateLines([f])[0].replace(/^🚩 SHORT-DATED DELIVERY — contact vendor for credit: /, ""))}</li>`);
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
  const shortFlags = shortDateFlagItems(entries, today);
  return {
    subject: buildReportSubject(prefix, today, entries.length),
    text: buildReportText(entries, today, daysAhead, redFlags, null, shortFlags),
    html: buildReportHtml(entries, today, daysAhead, redFlags, null, shortFlags),
    count: entries.length,
    red_flags: redFlags,
    short_date_flags: shortFlags,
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
    const settings = await readReportSettings(env);
    return json({
      ok: true, recipients: stored, fallback, effective,
      source: stored.length ? "list" : "env",
      schedule: schedulePayload(settings, env),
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
  const current = await readReportSettings(env);
  const schedInput = (body.schedule && typeof body.schedule === "object" && !Array.isArray(body.schedule))
    ? body.schedule : body;
  let sendTime = current.send_time;
  let frequency = current.frequency;
  if (schedInput.send_time !== undefined) {
    try { sendTime = normalizeSendTime(schedInput.send_time); }
    catch (err) { return apiError("bad_input", err.message, 400); }
  }
  if (schedInput.frequency !== undefined) {
    try { frequency = normalizeFrequency(schedInput.frequency); }
    catch (err) { return apiError("bad_input", err.message, 400); }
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
  const settings = await writeReportSettings(env, { send_time: sendTime, frequency }, auth);
  await logActivity(env, auth, "update-report-recipients", {
    target: "report",
    detail: `saved report recipient list (${list.length} address${list.length === 1 ? "" : "es"}), schedule ${settings.send_time} ${frequencyLabel(settings.frequency)}`,
  });
  const fallback = parseRecipients(env.DAILY_EMAIL_TO);
  const effective = list.length ? list : fallback;
  return json({
    ok: true, recipients: list, fallback, effective,
    source: list.length ? "list" : "env",
    schedule: schedulePayload(settings, env),
  });
}

export async function handleSendReportEmail(request, env, auth, url, now = null) {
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
    const settings = await readReportSettings(env);
    return json({
      ok: true, dry: true, sent: false, today, days, count: entries.length,
      subject: message.subject, text: message.text, html: message.html,
      recipients: rinfo.recipients, recipients_source: rinfo.source,
      red_flags: message.red_flags,
      schedule: schedulePayload(settings, env),
    });
  }
  const sender = parseSender(env.DAILY_EMAIL_FROM || DEFAULT_FROM);
  const sent = await sendWithBrevo(env, message, sender, rinfo.recipients);
  if (!sent.ok) return apiError("email_failed", sent.detail, sent.status);
  const nowDate = toDate(now) || new Date();
  await recordReportSent(env, nowDate.toISOString(), env.STORE_TZ);
  const settings = await readReportSettings(env);
  await logActivity(env, auth, "send-report-email", {
    target: "report",
    detail: `sent week report to ${rinfo.recipients.length} recipient(s): ${message.subject}`,
  });
  return json({
    ok: true, dry: false, sent: true, today, days, count: entries.length,
    subject: message.subject, sent_to: rinfo.recipients.length,
    recipients: rinfo.recipients, recipients_source: rinfo.source,
    red_flags: message.red_flags, messageId: sent.messageId || "",
    schedule: schedulePayload(settings, env),
  });
}

export async function handleMarkReportSent(request, env, auth, url, now = null) {
  if (!canSendReportEmail(auth)) {
    return apiError("forbidden", "Admin permission is required to send the report email.", 403);
  }
  const nowDate = toDate(now) || new Date();
  await recordReportSent(env, nowDate.toISOString(), env.STORE_TZ);
  const settings = await readReportSettings(env);
  await logActivity(env, auth, "mark-report-sent", {
    target: "report",
    detail: "recorded a desktop/CLI report email send for the shared schedule",
  });
  return json({ ok: true, schedule: schedulePayload(settings, env) });
}

async function runDailyEmail(env, { dry = false, force = false, daysRaw = null, now = null } = {}) {
  const nowDate = toDate(now) || new Date();
  const localNow = localParts(nowDate, env.STORE_TZ);
  const today = localNow ? localNow.dateKey : todayInTZ(env.STORE_TZ);
  const days = resolveReportDays(env, daysRaw);
  const settings = await readReportSettings(env);
  const due = scheduleDue(nowDate, settings.send_time, settings.frequency, settings.last_sent_at, env.STORE_TZ);
  const scheduleInfo = { ...schedulePayload(settings, env), due };
  const rinfo = await resolveReportRecipients(env);

  if (dry) {
    const entries = await queryReport(env, today, days);
    const message = renderDailyReport(env, entries, today, days);
    return json({
      ok: true, dry: true, sent: false, today, days, count: entries.length,
      subject: message.subject, text: message.text, html: message.html,
      recipients: rinfo.recipients, recipients_source: rinfo.source,
      red_flags: message.red_flags, schedule: scheduleInfo,
      config: {
        brevo_key_configured: !!env.BREVO_API_KEY,
        from: String(env.DAILY_EMAIL_FROM || DEFAULT_FROM),
        to_count: rinfo.recipients.length,
        recipients_source: rinfo.source,
        report_days: days,
        red_flag_units: message.red_flag_units,
        schedule: scheduleInfo,
      },
    });
  }

  if (!force && !due) {
    return json({
      ok: true, dry: false, sent: false, skipped: "not_due",
      today, days, schedule: scheduleInfo,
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
  const entries = await queryReport(env, today, days);
  const message = renderDailyReport(env, entries, today, days);
  const sender = parseSender(env.DAILY_EMAIL_FROM || DEFAULT_FROM);
  const sent = await sendWithBrevo(env, message, sender, rinfo.recipients);
  if (!sent.ok) return apiError("email_failed", sent.detail, sent.status);
  await recordReportSent(env, nowDate.toISOString(), env.STORE_TZ);
  const updated = await readReportSettings(env);
  const schedulerAuth = {
    username: "daily-email-scheduler", display_name: "Daily email scheduler",
    role: "system", device: "worker",
  };
  await logActivity(env, schedulerAuth, "send-report-email", {
    target: "report",
    detail: `daily scheduled report sent to ${rinfo.recipients.length} recipient(s): ${message.subject}`,
  });
  return json({
    ok: true, dry: false, sent: true, today, days, count: entries.length,
    subject: message.subject, sent_to: rinfo.recipients.length,
    recipients: rinfo.recipients, recipients_source: rinfo.source,
    messageId: sent.messageId || "", schedule: schedulePayload(updated, env),
  });
}

export async function handleRunDailyEmail(request, env, url, now = null) {
  if (!env.CRON_SECRET) {
    return apiError("server_not_configured", "CRON_SECRET is not set on the Worker.", 503);
  }
  const supplied = request.headers.get("Authorization") || "";
  if (!timingSafeEqual(supplied, `Bearer ${env.CRON_SECRET}`)) {
    return apiError("unauthorized", "Unauthorized.", 401);
  }
  return runDailyEmail(env, {
    dry: url.searchParams.get("dry") === "1",
    force: url.searchParams.get("force") === "1",
    daysRaw: url.searchParams.get("days"),
    now,
  });
}

export async function runScheduledDailyEmail(env, now = null) {
  try {
    const res = await runDailyEmail(env, { dry: false, force: false, now });
    return await res.json();
  } catch (err) {
    return { ok: false, sent: false, error: "daily_email_failed", message: String(err && err.message ? err.message : err) };
  }
}
