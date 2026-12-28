#!/usr/bin/env python3
"""Spoilage Tracker — email reports (daily expiring list).

Sends the coming 7-day report (today + next 6 days) by SMTP, with color-coded
HTML tables (today red / tomorrow orange / in 2 days yellow) and red-flag
notices for large quantities expiring in 3-4 days.  Configuration comes from a
git-ignored ``spoilage-mail.json`` next to the scripts (see
``spoilage-mail.example.json``) and/or environment variables:

    SPOILAGE_SMTP_HOST, SPOILAGE_SMTP_PORT (default 465),
    SPOILAGE_SMTP_SECURITY (ssl|starttls|none, default ssl),
    SPOILAGE_SMTP_USER, SPOILAGE_SMTP_PASS,
    SPOILAGE_EMAIL_FROM (default: SMTP user),
    SPOILAGE_EMAIL_TO (comma-separated),
    SPOILAGE_DAILY_TIME (HH:MM local time, default 07:00)
    SPOILAGE_DAILY_AUTO (true/false — GUI automatic daily send; default true)

Used by:
  * GUI "Send email" button + automatic daily check while the app is open
  * CLI ``--email`` (send now) and ``--daemon`` (stay running, send daily)
  * the GitHub Actions workflow in the data repo (env/secrets)
"""

from __future__ import annotations

import html
import json
import os
import re
import smtplib
import ssl
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

from spoilage_db import (BASE_DIR, REPORT_DAYS, daily_report_text,
                         red_flag_items, short_date_items, short_date_lines)

def default_mail_config() -> Path:
    env = os.environ.get("SPOILAGE_MAIL_CONFIG")
    if env and str(env).strip():
        return Path(env).expanduser()
    return BASE_DIR / "spoilage-mail.json"


DEFAULT_MAIL_CONFIG = default_mail_config()
DEFAULT_DAILY_TIME = "07:00"
DEFAULT_FREQUENCY = "daily"
REPORT_FREQUENCY_OPTIONS = (
    ("twice_daily", "2x a day"),
    ("daily", "1x a day"),
    ("every_3_days", "1x 3 days"),
    ("weekly", "1x week"),
)
_FREQUENCY_ALIASES = {
    "twice_daily": "twice_daily", "2x_a_day": "twice_daily",
    "2x_daily": "twice_daily", "twice": "twice_daily", "2x": "twice_daily",
    "daily": "daily", "1x_a_day": "daily", "1x_daily": "daily", "1x": "daily",
    "every_3_days": "every_3_days", "1x_3_days": "every_3_days",
    "3_days": "every_3_days", "every3days": "every_3_days",
    "every_three_days": "every_3_days",
    "weekly": "weekly", "week": "weekly", "1x_week": "weekly",
    "1x_weekly": "weekly", "1x_a_week": "weekly",
}


def normalize_frequency(value) -> str:
    """Validate the report email frequency value."""
    key = re.sub(r"[\s-]+", "_", str(value or "").strip().lower())
    out = _FREQUENCY_ALIASES.get(key)
    if not out:
        raise ValueError(
            "frequency must be twice_daily, daily, every_3_days or weekly.")
    return out


def frequency_label(value) -> str:
    try:
        key = normalize_frequency(value)
    except ValueError:
        return str(value or "")
    return dict(REPORT_FREQUENCY_OPTIONS).get(key, key)


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on", "y")


def split_recipients(value) -> list[str]:
    """Accept a list or a comma/semicolon-separated string -> clean list."""
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        items = [str(v) for v in value]
    else:
        items = re.split(r"[,;\s]+", str(value))
    return [x.strip() for x in items if x and x.strip()]


def parse_daily_time(value) -> tuple[int, int]:
    """Validate 'HH:MM' (24h) and return (hour, minute)."""
    s = str(value or "").strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if not m:
        raise ValueError("daily_time must be HH:MM (24-hour), e.g. '07:00'.")
    hour, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("daily_time must be HH:MM (24-hour), e.g. '07:00'.")
    return hour, minute


@dataclass
class MailConfig:
    smtp_host: str = ""
    smtp_port: int = 465
    security: str = "ssl"          # ssl | starttls | none
    username: str = ""
    password: str = ""
    from_addr: str = ""
    to_addrs: list[str] = field(default_factory=list)
    daily_time: str = DEFAULT_DAILY_TIME
    daily_auto: bool = True          # GUI auto-send on the saved schedule
    frequency: str = DEFAULT_FREQUENCY
    subject_prefix: str = "Spoilage report"

    @property
    def configured(self) -> bool:
        return bool(self.smtp_host and self.to_addrs
                    and (self.from_addr or self.username))

    @property
    def from_effective(self) -> str:
        return self.from_addr or self.username or "spoilage-tracker@localhost"

    def problems(self) -> list[str]:
        out: list[str] = []
        if not self.smtp_host:
            out.append("missing SMTP host (smtp_host / SPOILAGE_SMTP_HOST)")
        if not (self.from_addr or self.username):
            out.append("missing sender address (from_addr or username)")
        if not self.to_addrs:
            out.append("missing recipient(s) (to_addrs / SPOILAGE_EMAIL_TO)")
        if self.security not in ("ssl", "starttls", "none"):
            out.append("security must be 'ssl', 'starttls' or 'none'")
        try:
            parse_daily_time(self.daily_time)
        except ValueError as exc:
            out.append(str(exc))
        try:
            normalize_frequency(self.frequency)
        except ValueError as exc:
            out.append(str(exc))
        return out


def load_mail_config(path=None, env=None) -> MailConfig:
    """Load mail settings from spoilage-mail.json then env overrides."""
    env = os.environ if env is None else env
    cfg = MailConfig()
    cfg_path = Path(path) if path else default_mail_config()
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            cfg.smtp_host = str(data.get("smtp_host") or cfg.smtp_host)
            if data.get("smtp_port") not in (None, ""):
                cfg.smtp_port = int(data["smtp_port"])
            cfg.security = str(data.get("security") or cfg.security).lower()
            cfg.username = str(data.get("username") or cfg.username)
            cfg.password = str(data.get("password") or cfg.password)
            cfg.from_addr = str(data.get("from_addr") or cfg.from_addr)
            cfg.to_addrs = split_recipients(data.get("to_addrs"))
            if data.get("daily_time"):
                cfg.daily_time = str(data["daily_time"])
            if data.get("frequency"):
                cfg.frequency = str(data["frequency"])
            if "daily_auto" in data:
                cfg.daily_auto = _truthy(data.get("daily_auto"))
            if data.get("subject_prefix"):
                cfg.subject_prefix = str(data["subject_prefix"])
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError):
        # malformed config: keep defaults; problems()/caller reports missing
        pass

    # environment variables override the file
    if env.get("SPOILAGE_SMTP_HOST"):
        cfg.smtp_host = env["SPOILAGE_SMTP_HOST"].strip()
    if env.get("SPOILAGE_SMTP_PORT"):
        try:
            cfg.smtp_port = int(env["SPOILAGE_SMTP_PORT"])
        except ValueError:
            pass
    if env.get("SPOILAGE_SMTP_SECURITY"):
        cfg.security = env["SPOILAGE_SMTP_SECURITY"].strip().lower()
    if env.get("SPOILAGE_SMTP_USER"):
        cfg.username = env["SPOILAGE_SMTP_USER"]
    if env.get("SPOILAGE_SMTP_PASS"):
        cfg.password = env["SPOILAGE_SMTP_PASS"]
    if env.get("SPOILAGE_EMAIL_FROM"):
        cfg.from_addr = env["SPOILAGE_EMAIL_FROM"].strip()
    if env.get("SPOILAGE_EMAIL_TO"):
        cfg.to_addrs = split_recipients(env["SPOILAGE_EMAIL_TO"])
    if env.get("SPOILAGE_DAILY_TIME"):
        cfg.daily_time = env["SPOILAGE_DAILY_TIME"].strip()
    if env.get("SPOILAGE_EMAIL_FREQUENCY"):
        cfg.frequency = env["SPOILAGE_EMAIL_FREQUENCY"].strip()
    if env.get("SPOILAGE_DAILY_AUTO"):
        cfg.daily_auto = _truthy(env.get("SPOILAGE_DAILY_AUTO"))
    if env.get("SPOILAGE_EMAIL_SUBJECT_PREFIX"):
        cfg.subject_prefix = env["SPOILAGE_EMAIL_SUBJECT_PREFIX"].strip()
    return cfg


def save_mail_settings(emails, daily_time=None, frequency=None,
                       daily_auto=None, path=None) -> list[str]:
    """Persist recipient list + schedule to spoilage-mail.json.

    Preserves all other config keys (SMTP server, credentials, time, etc.).
    Returns the cleaned recipient list. Never writes an empty list unless the
    caller explicitly passed one (send then reports missing recipients via
    problems()).
    """
    cfg_path = Path(path) if path else default_mail_config()
    cleaned = split_recipients(emails)
    data: dict = {}
    try:
        existing = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(existing, dict):
            data = existing
    except (FileNotFoundError, OSError, ValueError, TypeError):
        data = {}
    data["to_addrs"] = cleaned
    if daily_time is not None:
        hour, minute = parse_daily_time(daily_time)
        data["daily_time"] = f"{hour:02d}:{minute:02d}"
    if frequency is not None:
        data["frequency"] = normalize_frequency(frequency)
    if daily_auto is not None:
        data["daily_auto"] = bool(daily_auto)
    cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        cfg_path.chmod(0o600)
    except OSError:
        pass
    return cleaned


def save_mail_recipients(emails, path=None) -> list[str]:
    """Backward-compatible recipient-list save (preserves schedule keys)."""
    return save_mail_settings(emails, path=path)


# --------------------------------------------------------------------------
# Message building
# --------------------------------------------------------------------------

# Email-safe inline row colors for days 0 (today), 1 (tomorrow), 2 (in 2 days)
# plus later days in the coming week.  Today = red, tomorrow = orange,
# in 2 days = yellow.
EMAIL_ROW_COLORS = {
    0: ("#fee2e2", "#991b1b"),
    1: ("#ffedd5", "#9a3412"),
    2: ("#fef9c3", "#854d0e"),
}
EMAIL_DEFAULT_ROW = ("#ffffff", "#1d1d1f")


def _day_heading(offset: int, day: date) -> str:
    if offset == 0:
        return f"Today — {day.isoformat()}"
    if offset == 1:
        return f"Tomorrow — {day.isoformat()}"
    return f"In {offset} days — {day.isoformat()}"


def _day_status_label(offset: int) -> str:
    if offset == 0:
        return "Today"
    if offset == 1:
        return "Tomorrow"
    return f"In {offset} days"


def daily_report_html(entries: list[dict], today: date | None = None,
                      days_ahead: int = REPORT_DAYS,
                      red_flags: list[dict] | None = None,
                      threshold: int | None = None) -> str:
    """Self-contained HTML week report with color-coded rows + red flags."""
    today = today or date.today()
    flags = red_flags if red_flags is not None else red_flag_items(
        entries, today=today, threshold=threshold)
    week_days = days_ahead + 1
    parts = [
        "<!DOCTYPE html><html><head><meta charset='utf-8'>",
        "<style>",
        "body{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;"
        "color:#1d1d1f;background:#f5f5f7;margin:0;padding:24px}",
        ".card{max-width:720px;margin:0 auto;background:#fff;border-radius:12px;"
        "padding:22px 24px;border:1px solid #d2d2d7}",
        "h1{font-size:20px;margin:0 0 4px}",
        ".sub{color:#86868b;font-size:13px;margin:0 0 18px}",
        "h2{font-size:15px;margin:18px 0 6px}",
        "table{width:100%;border-collapse:collapse;font-size:13px}",
        "th{text-align:left;color:#86868b;font-weight:600;padding:6px 8px;"
        "border-bottom:1px solid #e5e5ea}",
        "td{padding:7px 8px;border-bottom:1px solid #f0f0f3;vertical-align:top}",
        ".qty{text-align:right;font-weight:600}",
        ".none{color:#86868b;font-style:italic;padding:6px 8px}",
        ".flag{background:#fee2e2;border:1px solid #ef4444;color:#991b1b;"
        "border-radius:8px;padding:10px 12px;margin:0 0 16px;font-size:13px}",
        ".flag strong{display:block;margin-bottom:4px}",
        ".flag ul{margin:4px 0 0;padding-left:18px}",
        "</style></head><body><div class='card'>",
        "<h1>🛒 Spoilage report</h1>",
        f"<p class='sub'>{html.escape(today.isoformat())} — coming week "
        f"({week_days} days: today through "
        f"{(today + timedelta(days=days_ahead)).isoformat()}). "
        "Remove or put on sale.</p>",
        "<p style='font-size:12px;margin:0 0 14px;color:#6e6e73'>Color key: "
        "<span style='background-color:#fee2e2;color:#991b1b;padding:2px 7px;"
        "border-radius:5px'>Today — red</span> "
        "<span style='background-color:#ffedd5;color:#9a3412;padding:2px 7px;"
        "border-radius:5px'>Tomorrow — orange</span> "
        "<span style='background-color:#fef9c3;color:#854d0e;padding:2px 7px;"
        "border-radius:5px'>In 2 days — yellow</span></p>",
    ]
    if flags:
        parts.append("<div class='flag' style='background-color:#fee2e2;"
                     "border:1px solid #ef4444;color:#991b1b'>"
                     "<strong>🚩 RED FLAG — plan a sale</strong>"
                     "<span>Large quantities expiring in 3–4 days:</span><ul>")
        for f in flags:
            title = html.escape(f.get("title") or "(unknown product)")
            extra = " · ".join(html.escape(str(x)) for x in
                               (f.get("brand"), f.get("source_db")) if x)
            dates = ", ".join(f.get("dates") or [])
            line = (f"{title} — <b>{int(f.get('units') or 0)} units</b> "
                    f"— UPC {html.escape(str(f.get('upc') or ''))}")
            if dates:
                line += f" ({html.escape(dates)})"
            if extra:
                line += f" · {extra}"
            parts.append(f"<li>{line}</li>")
        parts.append("</ul></div>")
    short_items = short_date_items(entries, today=today)
    if short_items:
        parts.append("<div class='flag' style='background-color:#fecaca;"
                     "border:2px solid #dc2626;color:#991b1b'>"
                     "<strong>🚩 SHORT-DATED DELIVERY — contact vendor for credit</strong><ul>")
        for f in short_items:
            title = html.escape(f.get("title") or "(unknown product)")
            dates = ", ".join(f.get("dates") or [])
            days = sorted(f.get("days") or [])
            when = ""
            if days:
                if days[0] < 0:
                    when = f"expired {abs(days[0])} days ago"
                elif days[0] == 0:
                    when = "expires today"
                else:
                    when = f"expires in {days[0]} day(s)"
            line = (f"{title} — <b>{int(f.get('units') or 0)} units</b>"
                    + (f" ({html.escape(when)})" if when else "")
                    + f" — UPC {html.escape(str(f.get('upc') or ''))}")
            if dates:
                line += f" ({html.escape(dates)})"
            parts.append(f"<li>{line}</li>")
        parts.append("</ul></div>")
    for offset in range(0, days_ahead + 1):
        day = today + timedelta(days=offset)
        items = sorted((e for e in entries
                        if e["expiration_date"] == day.isoformat()),
                       key=lambda e: ((e.get("title") or "").lower(),
                                      e["upc"], e["id"]))
        plural = "item" if len(items) == 1 else "items"
        parts.append(f"<h2>{html.escape(_day_heading(offset, day))} "
                     f"({len(items)} {plural})</h2>")
        if not items:
            parts.append("<div class='none'>None</div>")
            continue
        bg, fg = EMAIL_ROW_COLORS.get(offset, EMAIL_DEFAULT_ROW)
        status_label = html.escape(_day_status_label(offset))
        row_style = f" style='background-color:{bg};color:{fg}'"
        cell_style = f" style='color:{fg}'"
        parts.append("<table><tr><th>Status</th><th>Product</th>"
                     "<th>UPC</th><th>Brand / Source</th>"
                     "<th>Location</th><th class='qty'>Stock</th></tr>")
        for e in items:
            title = html.escape(e.get("title") or "(unknown product)")
            upc = html.escape(str(e.get("upc") or ""))
            extra = " · ".join(html.escape(str(x)) for x in
                               (e.get("brand"), e.get("source_db")) if x)
            location = html.escape(str(e.get("location") or "backstock"))
            stock = int(e.get("remaining_quantity", e.get("quantity", 0)))
            parts.append(
                f"<tr{row_style}><td{cell_style}>{status_label}</td>"
                f"<td{cell_style}>{title}</td>"
                f"<td{cell_style}>{upc}</td>"
                f"<td{cell_style}>{extra}</td>"
                f"<td{cell_style}>{location}</td>"
                f"<td class='qty'{cell_style}>{stock}</td></tr>")
        parts.append("</table>")
    parts.append("</div></body></html>")
    return "".join(parts)


def build_email(cfg: MailConfig, entries: list[dict],
                today: date | None = None,
                days_ahead: int = REPORT_DAYS) -> EmailMessage:
    """Build the report EmailMessage (plain text + HTML alternative)."""
    today = today or date.today()
    count = len(entries)
    plural = "item" if count == 1 else "items"
    subject = (f"{cfg.subject_prefix} — {today.isoformat()}"
               + (f" ({count} {plural} expiring)" if count else " (none expiring)"))
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg.from_effective
    msg["To"] = ", ".join(cfg.to_addrs)
    msg.set_content(daily_report_text(entries, today=today,
                                      days_ahead=days_ahead))
    msg.add_alternative(daily_report_html(entries, today=today,
                                          days_ahead=days_ahead),
                        subtype="html")
    return msg


# --------------------------------------------------------------------------
# Sending
# --------------------------------------------------------------------------


def _open_smtp(cfg: MailConfig, timeout: float = 20):
    context = ssl.create_default_context()
    if cfg.security == "ssl":
        return smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port,
                                timeout=timeout, context=context)
    server = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=timeout)
    if cfg.security == "starttls":
        server.starttls(context=context)
    return server


def _smtp_detail(exc) -> str:
    raw = getattr(exc, "smtp_error", "") or ""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    return (str(raw or exc)).strip()[:300]


def send_email(cfg: MailConfig, msg: EmailMessage,
               server_factory=None, timeout: float = 20) -> str:
    """Send one EmailMessage; returns a short result string.

    Common auth failures are translated into actionable messages (Gmail
    closes the connection or returns 535 when a normal password is used
    instead of a 16-character App Password).
    """
    problems = cfg.problems()
    if problems:
        raise ValueError("Email not configured: " + "; ".join(problems))
    factory = server_factory or _open_smtp
    try:
        server = factory(cfg, timeout)
        try:
            if hasattr(server, "__enter__"):
                with server as smtp:
                    if cfg.username:
                        smtp.login(cfg.username, cfg.password)
                    smtp.send_message(msg)
            else:
                if cfg.username:
                    server.login(cfg.username, cfg.password)
                server.send_message(msg)
        finally:
            if hasattr(server, "quit") and not hasattr(server, "__enter__"):
                try:
                    server.quit()
                except Exception:
                    pass
    except smtplib.SMTPAuthenticationError as exc:
        raise RuntimeError(
            "SMTP login was rejected — check the username + password/key for "
            "this provider. Gmail: use a 16-character App Password (not the "
            "normal account password). Brevo: use the SMTP Login shown on "
            "SMTP & API > SMTP (often xxxx@smtp-brevo.com) plus the SMTP key "
            "(xsmtpsib-...); if the detail says 'Unauthorized IP address', go "
            "to Settings > Security > Authorized IPs "
            "(app.brevo.com/security/authorised_ips) and Deactivate blocking "
            "for SMTP keys (or authorize the IP). Details: "
            + _smtp_detail(exc)) from None
    except smtplib.SMTPServerDisconnected as exc:
        raise RuntimeError(
            "SMTP server closed the connection during login — check username/"
            "password and security/port (ssl+465 or starttls+587). For Gmail "
            "this usually means a normal password was used instead of a "
            "16-char App Password. Details: " + _smtp_detail(exc)) from None
    except smtplib.SMTPException as exc:
        raise RuntimeError("SMTP error: " + _smtp_detail(exc)) from None
    return ", ".join(cfg.to_addrs)


def send_report_email(cfg: MailConfig, entries: list[dict],
                      today: date | None = None,
                      days_ahead: int = REPORT_DAYS,
                      server_factory=None) -> dict:
    """Build + send the daily report; returns {'sent_to', 'subject', 'count'}."""
    today = today or date.today()
    msg = build_email(cfg, entries, today=today, days_ahead=days_ahead)
    sent_to = send_email(cfg, msg, server_factory=server_factory)
    return {"sent_to": sent_to, "subject": msg["Subject"],
            "count": len(entries)}


# --------------------------------------------------------------------------
# Daily scheduling helpers
# --------------------------------------------------------------------------


def daily_email_due(now: datetime, daily_time: str,
                    last_sent_date: str | None) -> bool:
    """True when today's HH:MM has passed and today's email isn't sent yet."""
    hour, minute = parse_daily_time(daily_time)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return now >= target and last_sent_date != now.date().isoformat()


def _coerce_local_datetime(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    try:
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            day = date.fromisoformat(text)
            return datetime(day.year, day.month, day.day, 0, 0)
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone().replace(tzinfo=None)
        return parsed
    except ValueError:
        return None


def schedule_due(now: datetime, daily_time: str, frequency: str = DEFAULT_FREQUENCY,
                 last_sent_at=None) -> bool:
    """True when the schedule (time + frequency) is due at local time ``now``."""
    frequency = normalize_frequency(frequency)
    hour, minute = parse_daily_time(daily_time)
    last = _coerce_local_datetime(last_sent_at)
    target_minutes = hour * 60 + minute
    now_minutes = now.hour * 60 + now.minute
    if frequency == "twice_daily":
        slots = sorted((target_minutes, (target_minutes + 720) % 1440))
        passed = [m for m in slots if m <= now_minutes]
        if passed:
            slot_dt = now.replace(hour=passed[-1] // 60, minute=passed[-1] % 60,
                                  second=0, microsecond=0)
        else:
            prev_day = now.date() - timedelta(days=1)
            slot_dt = datetime(prev_day.year, prev_day.month, prev_day.day,
                               slots[-1] // 60, slots[-1] % 60)
        if last is None:
            return bool(passed)
        return last < slot_dt
    if now_minutes < target_minutes:
        return False
    if last is None:
        return True
    days = (now.date() - last.date()).days
    interval = {"daily": 1, "every_3_days": 3, "weekly": 7}.get(frequency, 1)
    return days >= interval
