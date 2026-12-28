#!/usr/bin/env python3
"""Spoilage Tracker — cloud backup / sync.

Uploads the local spoilage database plus a snapshot of the reference
catalogue to a (private) GitHub repository using the GitHub Contents REST
API — no git install needed:

    spoilage.db      consistent SQLite snapshot (entries + meta)
    reference.json   product catalogue snapshot (labels + products)
    report.json      coming 7-day week expiring rows (export fields incl. thrown_away)
    report.txt       the same report as plain text (email body)

The app then calls :func:`sync_now` automatically when changes are pending
and a connection is available (and just before exit) — see ``spoilage_app.py``.
The GitHub Actions workflow in the data repo uses those files to send the
daily email and can later serve a web report.

Configuration: a git-ignored ``spoilage-sync.json`` next to the scripts
(see ``spoilage-sync.example.json``) and/or environment variables:

    SPOILAGE_SYNC_ENABLED (true/false)
    SPOILAGE_SYNC_REPO    (owner/name, e.g. YOUR-ORG/spoilage-tracker-data)
    SPOILAGE_SYNC_BRANCH  (default main)
    SPOILAGE_SYNC_TOKEN   (GitHub token; else gh auth token is used)

Token lookup order: env SPOILAGE_SYNC_TOKEN -> env GITHUB_TOKEN -> config
token -> token_file -> ``gh auth token`` (GitHub CLI login).
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from spoilage_db import (BASE_DIR, REPORT_DAYS, ReferenceCatalog,
                         SpoilageStore, daily_report_text, default_store_path,
                         enrich_entry, export_rows)

def default_sync_config() -> Path:
    env = os.environ.get("SPOILAGE_SYNC_CONFIG")
    if env and str(env).strip():
        return Path(env).expanduser()
    return BASE_DIR / "spoilage-sync.json"


DEFAULT_SYNC_CONFIG = default_sync_config()
GITHUB_API = "https://api.github.com"
UPLOAD_FILES = ("reference.json", "spoilage.db", "report.json", "report.txt")


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on", "y")


class SyncError(RuntimeError):
    """Raised when a cloud sync cannot be completed."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


@dataclass
class SyncConfig:
    enabled: bool = False
    provider: str = "github"
    repo: str = ""                  # "owner/name"
    branch: str = "main"
    token: str = ""                 # optional; prefer env/token_file/gh
    token_file: str = ""
    web_url: str = ""               # Cloudflare Worker base, e.g. https://store.example.invalid
    web_token: str = ""             # Worker SYNC_TOKEN (prefer env/token_file)
    web_token_file: str = ""
    actor: str = ""                 # X-Actor label for activity attribution
    device: str = ""                # X-Device label for activity attribution

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.repo and "/" in self.repo)

    def problems(self) -> list[str]:
        out: list[str] = []
        if not self.repo or "/" not in self.repo:
            out.append("missing repo (owner/name) in spoilage-sync.json / "
                       "SPOILAGE_SYNC_REPO")
        if (self.provider or "github").lower() != "github":
            out.append(f"unsupported provider '{self.provider}' "
                       "(only 'github' is supported)")
        return out


def load_sync_config(path=None, env=None) -> SyncConfig:
    """Load sync settings from spoilage-sync.json then env overrides."""
    env = os.environ if env is None else env
    cfg = SyncConfig()
    cfg_path = Path(path) if path else default_sync_config()
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            if "enabled" in data:
                cfg.enabled = _truthy(data.get("enabled"))
            cfg.provider = str(data.get("provider") or cfg.provider).lower()
            cfg.repo = str(data.get("repo") or cfg.repo).strip()
            cfg.branch = str(data.get("branch") or cfg.branch).strip() or "main"
            cfg.token = str(data.get("token") or cfg.token)
            cfg.token_file = str(data.get("token_file") or cfg.token_file)
            cfg.web_url = str(data.get("web_url") or cfg.web_url)
            cfg.web_token = str(data.get("web_token") or cfg.web_token)
            cfg.web_token_file = str(data.get("web_token_file") or cfg.web_token_file)
            cfg.actor = str(data.get("actor") or cfg.actor)
            cfg.device = str(data.get("device") or cfg.device)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError):
        pass

    if env.get("SPOILAGE_SYNC_ENABLED") is not None:
        cfg.enabled = _truthy(env.get("SPOILAGE_SYNC_ENABLED"))
    if env.get("SPOILAGE_SYNC_REPO"):
        cfg.repo = env["SPOILAGE_SYNC_REPO"].strip()
    if env.get("SPOILAGE_SYNC_BRANCH"):
        cfg.branch = env["SPOILAGE_SYNC_BRANCH"].strip() or "main"
    if env.get("SPOILAGE_SYNC_TOKEN"):
        cfg.token = str(env["SPOILAGE_SYNC_TOKEN"]).strip()
    if env.get("SPOILAGE_SYNC_TOKEN_FILE"):
        cfg.token_file = env["SPOILAGE_SYNC_TOKEN_FILE"]
    if env.get("SPOILAGE_WEB_URL"):
        cfg.web_url = env["SPOILAGE_WEB_URL"].strip()
    if env.get("SPOILAGE_CLOUD_TOKEN"):
        cfg.web_token = env["SPOILAGE_CLOUD_TOKEN"].strip()
    if env.get("SPOILAGE_CLOUD_TOKEN_FILE"):
        cfg.web_token_file = env["SPOILAGE_CLOUD_TOKEN_FILE"]
    if env.get("SPOILAGE_ACTOR"):
        cfg.actor = env["SPOILAGE_ACTOR"].strip()
    if env.get("SPOILAGE_DEVICE"):
        cfg.device = env["SPOILAGE_DEVICE"].strip()
    return cfg


def resolve_token(cfg: SyncConfig, env=None, allow_gh: bool = True) -> str:
    """Find a GitHub token: env, config, token file, then ``gh auth token``."""
    env = os.environ if env is None else env
    token = (env.get("SPOILAGE_SYNC_TOKEN") or env.get("GITHUB_TOKEN")
             or cfg.token or "").strip()
    if not token and cfg.token_file:
        try:
            token = Path(cfg.token_file).expanduser().read_text(
                encoding="utf-8").strip()
        except OSError:
            token = ""
    if not token and allow_gh:
        try:
            res = subprocess.run(["gh", "auth", "token"], capture_output=True,
                                 text=True, timeout=6)
            if res.returncode == 0:
                token = res.stdout.strip()
        except Exception:
            pass
    return token


# --------------------------------------------------------------------------
# Cloudflare D1 sync (desktop <-> web app parity)
# --------------------------------------------------------------------------

SIBLING_CLOUD_CONFIGS = (
    Path(os.environ.get("SPOILAGE_CLOUD_CONFIG", "")).expanduser()
    if os.environ.get("SPOILAGE_CLOUD_CONFIG") else None,
    BASE_DIR.parent / "barcode-inventory" / "cloud-sync.json",
    BASE_DIR / "cloud-sync.json",
)
SYNC_DATA_FIELDS = ("expiration_date", "quantity", "location", "entry_mode",
                    "thrown_away", "source_db", "note", "short_dated")


def resolve_cloud(cfg: SyncConfig, env=None, allow_sibling: bool = True):
    """Resolve (url, token, actor, device) for the Worker D1 sync endpoint.

    Precedence: env SPOILAGE_WEB_URL / SPOILAGE_CLOUD_TOKEN(_FILE) -> config
    web_url / web_token / web_token_file -> sibling barcode-inventory
    cloud-sync.json (production token lives there) or ./cloud-sync.json.
    """
    env = os.environ if env is None else env
    url = (env.get("SPOILAGE_WEB_URL") or cfg.web_url or "").strip()
    token = (env.get("SPOILAGE_CLOUD_TOKEN") or cfg.web_token or "").strip()
    if not token and cfg.web_token_file:
        try:
            token = Path(cfg.web_token_file).expanduser().read_text(
                encoding="utf-8").strip()
        except OSError:
            token = ""
    actor = (env.get("SPOILAGE_ACTOR") or cfg.actor or "").strip()
    device = (env.get("SPOILAGE_DEVICE") or cfg.device or "").strip()
    if allow_sibling and (not url or not token or not actor):
        for path in SIBLING_CLOUD_CONFIGS:
            if path is None:
                continue
            try:
                if not Path(path).exists():
                    continue
                data = json.loads(Path(path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            if not url:
                url = str(data.get("url") or "").strip()
            if not token:
                token = str(data.get("token") or "").strip()
            if not actor:
                actor = str(data.get("operator") or "").strip()
            if not device:
                device = str(data.get("device") or "").strip()
            if url and token and actor:
                break
    return (url.rstrip("/"), token, actor or "Desktop app",
            device or "Desktop app")


def cloud_configured(cfg: SyncConfig, env=None) -> bool:
    if not cfg.enabled:
        return False
    url, token, _, _ = resolve_cloud(cfg, env=env)
    return bool(url and token)


def _post_cloud_sync(url: str, token: str, payload: dict,
                     actor: str = "Desktop app", device: str = "Desktop app",
                     timeout: float = 30) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url.rstrip("/") + "/api/sync/spoilage", data=data, method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "SpoilageTracker/1.0",
            "X-Actor": actor,
            "X-Device": device,
        })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            parsed = json.loads(exc.read().decode("utf-8", "replace") or "{}")
            detail = parsed.get("message") or parsed.get("error") or ""
        except Exception:
            detail = ""
        finally:
            try:
                exc.close()
            except Exception:
                pass
        raise SyncError(
            f"Cloud sync HTTP {exc.code}" + (f": {detail}" if detail else ""),
            code=exc.code)
    except urllib.error.URLError as exc:
        raise SyncError(f"Cloud sync unavailable: {exc.reason}")
    except Exception as exc:
        raise SyncError(f"Cloud sync failed: {exc}")


SHORT_DATE_TASK_TITLE = "Contact vendor for credit, investigate short-dated products"


def _cloud_workflow_request(url: str, token: str, method: str = "GET",
                            payload: dict | None = None,
                            actor: str = "Desktop app", device: str = "Desktop app",
                            timeout: float = 20) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "SpoilageTracker/1.0",
        "X-Actor": actor,
        "X-Device": device,
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            parsed = json.loads(exc.read().decode("utf-8", "replace") or "{}")
            detail = parsed.get("message") or parsed.get("error") or ""
        except Exception:
            detail = ""
        finally:
            try:
                exc.close()
            except Exception:
                pass
        raise SyncError(f"Workflow task HTTP {exc.code}" + (f": {detail}" if detail else ""),
                        code=exc.code)
    except urllib.error.URLError as exc:
        raise SyncError(f"Workflow task endpoint unavailable: {exc.reason}")
    except Exception as exc:
        raise SyncError(f"Workflow task request failed: {exc}")


def short_date_aisle_slug(source_db: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(source_db or "").strip().lower()).strip("-")
    return s


def build_short_date_task_payload(info: dict, admin_users: list[dict] | None = None) -> dict:
    admins = [u for u in (admin_users or []) if str(u.get("role") or "").lower() == "admin"]
    primary = admins[0] if admins else None
    source = str(info.get("source_db") or "").strip()
    db_slug = short_date_aisle_slug(source)
    qty = int(info.get("quantity") or 0)
    shelf = int(info.get("shelf") or 0)
    backstock = int(info.get("backstock") or 0)
    split_bits = []
    if shelf > 0:
        split_bits.append(f"shelf {shelf}")
    if backstock > 0:
        split_bits.append(f"backstock {backstock}")
    lines = [
        f"Short-dated delivery checked in: {info.get('title') or info.get('upc') or 'product'}"
        + (f" (UPC {info.get('upc')})" if info.get("upc") else ""),
        f"Aisle: {source or 'unknown'}" + (f" ({db_slug})" if db_slug else ""),
        f"Expires {info.get('expiration_date') or ''} · {qty} unit(s)"
        + (f" ({' · '.join(split_bits)})" if split_bits else ""),
    ]
    if info.get("note"):
        lines.append(f"Note: {info.get('note')}")
    if admins:
        lines.append("Admin users included: " + " ".join(f"@{u.get('username')}" for u in admins))
    else:
        lines.append("Admin users included: no active admin accounts found")
    payload = {
        "title": SHORT_DATE_TASK_TITLE,
        "description": "\n".join(lines),
        "task_type": "receiving",
        "priority": "urgent",
        "db_slug": db_slug,
        "upc": str(info.get("upc") or ""),
    }
    if primary:
        payload["assignee_username"] = str(primary.get("username") or "")
    return payload


def create_short_date_task_cloud(info: dict, config: SyncConfig | None = None,
                                 poster=None, timeout: float = 20) -> dict | None:
    """Create the urgent short-dated task with all active admin users included."""
    cfg = config or load_sync_config()
    if not cloud_configured(cfg):
        raise SyncError("Cloud sync is not configured for workflow tasks.")
    web_url, token, actor, device = resolve_cloud(cfg)
    base = web_url.rstrip("/")

    def call(url, method="GET", payload=None):
        if poster is not None:
            return poster(url, method, payload, token, actor, device, timeout)
        return _cloud_workflow_request(url, token, method, payload, actor, device, timeout)

    directory = call(base + "/api/workflow/directory", "GET", None)
    users = directory.get("users") if isinstance(directory, dict) else []
    admins = [u for u in (users or []) if str(u.get("role") or "").lower() == "admin"]
    payload = build_short_date_task_payload(info, admins)
    resp = call(base + "/api/workflow/tasks", "POST", payload)
    if isinstance(resp, dict):
        return resp.get("task") or resp
    return resp


def _cloud_report_request(url: str, token: str, method: str = "GET",
                          payload: dict | None = None,
                          actor: str = "Desktop app", device: str = "Desktop app",
                          timeout: float = 20) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "SpoilageTracker/1.0",
        "X-Actor": actor,
        "X-Device": device,
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            parsed = json.loads(exc.read().decode("utf-8", "replace") or "{}")
            detail = parsed.get("message") or parsed.get("error") or ""
        except Exception:
            detail = ""
        finally:
            try:
                exc.close()
            except Exception:
                pass
        raise SyncError(
            f"Cloud report settings HTTP {exc.code}"
            + (f": {detail}" if detail else ""), code=exc.code)
    except urllib.error.URLError as exc:
        raise SyncError(f"Cloud report settings unavailable: {exc.reason}")
    except Exception as exc:
        raise SyncError(f"Cloud report settings failed: {exc}")


def fetch_report_settings_cloud(config: SyncConfig | None = None,
                                timeout: float = 20) -> dict | None:
    """Read cloud recipient list + schedule when cloud sync is configured."""
    cfg = config or load_sync_config()
    if not cloud_configured(cfg):
        return None
    web_url, token, actor, device = resolve_cloud(cfg)
    data = _cloud_report_request(
        web_url.rstrip("/") + "/api/report/recipients", token, "GET",
        None, actor, device, timeout)
    return data if isinstance(data, dict) else None


def save_report_settings_cloud(emails, send_time: str, frequency: str,
                               config: SyncConfig | None = None,
                               timeout: float = 25) -> dict | None:
    """Persist recipient list + schedule to the shared cloud Worker."""
    cfg = config or load_sync_config()
    if not cloud_configured(cfg):
        return None
    web_url, token, actor, device = resolve_cloud(cfg)
    payload = {
        "emails": list(emails or []),
        "send_time": send_time,
        "frequency": frequency,
    }
    data = _cloud_report_request(
        web_url.rstrip("/") + "/api/report/recipients", token, "PUT",
        payload, actor, device, timeout)
    return data if isinstance(data, dict) else None


def mark_report_sent_cloud(config: SyncConfig | None = None,
                           timeout: float = 20) -> dict | None:
    """Record a desktop/CLI SMTP send in the cloud schedule (best effort)."""
    cfg = config or load_sync_config()
    if not cloud_configured(cfg):
        return None
    web_url, token, actor, device = resolve_cloud(cfg)
    data = _cloud_report_request(
        web_url.rstrip("/") + "/api/report/mark-sent", token, "POST",
        {}, actor, device, timeout)
    return data if isinstance(data, dict) else None


def _cloud_base_fields(row: dict) -> dict | None:
    raw = row.get("cloud_base_json") or ""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return {k: data[k] for k in SYNC_DATA_FIELDS if k in data}


def cloud_sync_now(config: SyncConfig | None = None,
                   store: SpoilageStore | None = None, store_path=None,
                   catalog: ReferenceCatalog | None = None,
                   token: str | None = None, url: str | None = None,
                   actor: str | None = None, device: str | None = None,
                   poster=None, env=None, extra_payload: dict | None = None) -> dict:
    """Push local changes to D1 and pull cloud changes back into SQLite.

    Each desktop row carries a stable ``client_key``; unchanged rows send
    their last synced ``base_fields`` so the Worker merges per-field changes
    safely (fields also changed on the web keep the cloud value and are
    reported as conflicts).  Local edits during the HTTP request are protected
    by a per-row guard; local deletions were queued in ``sync_deleted`` and are
    sent as tombstones.  Fully transactional per row via SQLite.
    """
    cfg = config or load_sync_config()
    if not cfg.enabled:
        raise SyncError("Cloud sync is disabled (enabled=false).")
    r_url, r_token, r_actor, r_device = resolve_cloud(cfg, env=env)
    url = (url or r_url).rstrip("/")
    token = token or r_token
    actor = actor or r_actor
    device = device or r_device
    if not url or not token:
        raise SyncError(
            "Cloud sync not configured: set web_url in spoilage-sync.json / "
            "SPOILAGE_WEB_URL and cloud token (SPOILAGE_CLOUD_TOKEN(_FILE) "
            "or sibling barcode-inventory/cloud-sync.json).")

    own_store = store is None
    store_obj = store
    if store_obj is None:
        store_obj = SpoilageStore(store_path or default_store_path())
    try:
        store_obj.ensure_sync_keys()
        rows = store_obj.list_entries()
        entries = []
        guard: dict[int, tuple[str, int]] = {}
        for row in rows:
            local_id = int(row["id"])
            cloud_id = int(row.get("cloud_id") or 0)
            cloud_rev = int(row.get("cloud_rev") or 0)
            guard[local_id] = (str(row.get("updated_at") or ""), cloud_rev)
            entry = {
                "client_key": str(row.get("client_key") or ""),
                "cloud_id": cloud_id,
                "legacy_id": 0 if cloud_id else local_id,
                "base_rev": cloud_rev,
                "upc": str(row.get("upc") or ""),
                "expiration_date": str(row.get("expiration_date") or ""),
                "quantity": int(row.get("quantity") or 0),
                "location": str(row.get("location") or "backstock"),
                "entry_mode": str(row.get("entry_mode") or "delivery"),
                "thrown_away": int(row.get("thrown_away") or 0),
                "source_db": str(row.get("source_db") or ""),
                "note": str(row.get("note") or ""),
                "short_dated": int(row.get("short_dated") or 0),
                "recorded_at": str(row.get("recorded_at") or ""),
                "updated_at": str(row.get("updated_at") or ""),
            }
            base = _cloud_base_fields(row)
            if base is not None:
                entry["base_fields"] = base
            if row.get("cloud_restore_pending"):
                entry["restore"] = True
            entries.append(entry)
        deleted = [{
            "client_key": str(d.get("client_key") or ""),
            "cloud_id": int(d.get("cloud_id") or 0),
            "deleted_at": store_obj.trash_deleted_at(
                client_key=d.get("client_key"), cloud_id=d.get("cloud_id")),
        } for d in store_obj.list_sync_deleted()]
        payload = {"entries": entries, "deleted": deleted, "device": device}
        if isinstance(extra_payload, dict) and extra_payload:
            payload.update(extra_payload)

        post = poster or _post_cloud_sync
        data = post(url, token, payload, actor, device)
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            raise SyncError("Cloud sync returned an invalid response.")

        inserted_local = updated_local = synced_local = skipped_local = 0
        changed_upcs: list[str] = []

        def _note_upc(value) -> None:
            code = str(value or "").strip()
            if code and code not in changed_upcs:
                changed_upcs.append(code)

        for ce in data.get("entries") or []:
            res = store_obj.apply_cloud_entry(ce, guard=guard)
            status = res.get("status")
            if status == "inserted":
                inserted_local += 1
                _note_upc(ce.get("upc"))
            elif status == "updated":
                updated_local += 1
                _note_upc(ce.get("upc"))
            elif status == "synced":
                synced_local += 1
            elif status == "skipped":
                skipped_local += 1

        removed_local = 0
        for tomb in data.get("deleted") or []:
            if not isinstance(tomb, dict):
                continue
            removed_upc = ""
            try:
                row = store_obj.conn.execute(
                    "SELECT upc FROM expirations WHERE cloud_id = ? OR client_key = ? LIMIT 1",
                    (int(tomb.get("id") or 0), str(tomb.get("client_key") or "")),
                ).fetchone()
                if row is not None:
                    removed_upc = str(row["upc"] or "")
            except Exception:
                removed_upc = ""
            if store_obj.remove_cloud_deleted(
                    cloud_id=tomb.get("id"), client_key=tomb.get("client_key"),
                    deleted_at=tomb.get("deleted_at")):
                removed_local += 1
                _note_upc(removed_upc)

        errors = data.get("errors") if isinstance(data.get("errors"), list) else []
        delete_errors = any("delete" in str(e.get("error") or "").lower()
                            for e in errors if isinstance(e, dict))
        if deleted and not delete_errors:
            store_obj.clear_sync_deleted()

        applied = data.get("applied") if isinstance(data.get("applied"), dict) else {}
        conflicts = data.get("conflicts") if isinstance(data.get("conflicts"), list) else []
        changed_local = bool(inserted_local or updated_local or removed_local)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        result = {
            "url": url,
            "uploaded_at": data.get("server_time") or now,
            "server_time": data.get("server_time") or now,
            "applied": applied,
            "conflicts": conflicts,
            "errors": errors,
            "inserted_local": inserted_local,
            "updated_local": updated_local,
            "synced_local": synced_local,
            "skipped_local": skipped_local,
            "removed_local": removed_local,
            "deleted_sent": len(deleted),
            "changed_local": changed_local,
            "local_entries": len(rows),
            "cloud_entries": len(data.get("entries") or []),
            "changed_upcs": changed_upcs,
        }
        store_obj.set_meta("last_cloud_sync_at", now)
        store_obj.set_meta("last_cloud_sync_result", json.dumps({
            k: result[k] for k in ("url", "server_time", "applied", "conflicts",
                                   "errors", "inserted_local", "updated_local",
                                   "synced_local", "removed_local",
                                   "changed_local", "cloud_entries")
        }, ensure_ascii=False))
        return result
    finally:
        if own_store and store_obj is not None:
            store_obj.close()


# --------------------------------------------------------------------------
# Local bundle (snapshot to upload)
# --------------------------------------------------------------------------


def snapshot_sqlite(source_path, dest_path) -> None:
    """Consistent SQLite backup (includes WAL content) to dest_path."""
    src = sqlite3.connect(str(source_path))
    try:
        dest = sqlite3.connect(str(dest_path))
        try:
            src.backup(dest)
        finally:
            dest.close()
    finally:
        src.close()


def build_bundle(store_path, catalog: ReferenceCatalog, out_dir,
                 today: date | None = None) -> dict[str, Path]:
    """Write spoilage.db + reference.json + report.json + report.txt."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    today = today or date.today()
    store_path = Path(store_path)

    # report snapshot from the live entries (before copying)
    temp_store = SpoilageStore(store_path)
    try:
        entries = [enrich_entry(r, catalog, today) for r in temp_store.list_entries()]
        entries = [e for e in entries if 0 <= e["days_until"] <= REPORT_DAYS]
        entries.sort(key=lambda e: (e["expiration_date"], e["upc"], e["id"]))
        report_text = daily_report_text(entries, today=today,
                                        days_ahead=REPORT_DAYS)
    finally:
        temp_store.close()

    db_out = out / "spoilage.db"
    snapshot_sqlite(store_path, db_out)
    ref_out = out / "reference.json"
    ref_out.write_text(json.dumps(catalog.to_dict(), ensure_ascii=False,
                                  indent=1), encoding="utf-8")
    rep_json = out / "report.json"
    rep_json.write_text(json.dumps(export_rows(entries), ensure_ascii=False,
                                   indent=2), encoding="utf-8")
    rep_txt = out / "report.txt"
    rep_txt.write_text(report_text, encoding="utf-8")
    return {"spoilage.db": db_out, "reference.json": ref_out,
            "report.json": rep_json, "report.txt": rep_txt}


# --------------------------------------------------------------------------
# GitHub Contents API
# --------------------------------------------------------------------------


def _http_json(url: str, token: str, method: str = "GET",
               payload: dict | None = None, timeout: float = 25) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "SpoilageTracker/1.0",
            "Content-Type": "application/json",
        })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        finally:
            try:
                exc.close()
            except Exception:
                pass
        message = f"GitHub API {exc.code}: {detail or exc.reason}"
        raise SyncError(message, code=exc.code) from None
    except Exception as exc:
        raise SyncError(str(exc)) from None


def upload_file(repo: str, branch: str, path: str, content: bytes,
                token: str, message: str, api=None) -> dict:
    """Create or update one file in the repo via the Contents API."""
    api = api or _http_json
    quoted = urllib.parse.quote(path)
    url = f"{GITHUB_API}/repos/{repo}/contents/{quoted}"
    existing_sha = None
    try:
        data = api(f"{url}?ref={urllib.parse.quote(branch)}", token,
                   "GET", None, 25)
        if isinstance(data, dict):
            existing_sha = data.get("sha")
    except SyncError as exc:
        if exc.code != 404:
            raise
    payload = {
        "message": message,
        "content": base64.b64encode(content).decode("ascii"),
        "branch": branch,
    }
    if existing_sha:
        payload["sha"] = existing_sha
    result = api(url, token, "PUT", payload, 30)
    return result if isinstance(result, dict) else {}


def sync_now(config: SyncConfig | None = None, store: SpoilageStore | None = None,
             store_path=None, catalog: ReferenceCatalog | None = None,
             bundle_dir=None, token: str | None = None, uploader=None,
             today: date | None = None, keep_bundle: bool = False,
             allow_gh_token: bool = True) -> dict:
    """Upload the spoilage DB + reference snapshot to the configured repo.

    Returns {'repo', 'branch', 'files', 'uploaded_at', 'report_count'}.
    Raises SyncError on configuration / network / API problems.
    """
    cfg = config or load_sync_config()
    problems = cfg.problems()
    if problems:
        raise SyncError("Cloud sync not configured: " + "; ".join(problems))
    if not cfg.enabled:
        raise SyncError("Cloud sync is disabled (enabled=false).")
    token = token or resolve_token(cfg, allow_gh=allow_gh_token)
    if not token:
        raise SyncError(
            "No GitHub token: set SPOILAGE_SYNC_TOKEN, put a token in "
            "spoilage-sync.json, or log in with `gh auth login`.")
    api = uploader or _http_json

    own_store = store is None
    store_obj = store
    if store_obj is None:
        store_obj = SpoilageStore(store_path or default_store_path())
    created_tmp: Path | None = None
    try:
        store_path = Path(store_obj.path)
        catalog = catalog or ReferenceCatalog()
        rev_before = str(store_obj.get_meta("revision", "0") or "0")

        if bundle_dir:
            tmp_dir = Path(bundle_dir)
        else:
            tmp_dir = Path(tempfile.mkdtemp(prefix="spoilage-sync-"))
            created_tmp = tmp_dir
        bundle = build_bundle(store_path, catalog, tmp_dir, today=today)

        report_count = 0
        try:
            report_count = len(json.loads(
                bundle["report.json"].read_text(encoding="utf-8")))
        except Exception:
            report_count = 0

        # Access check + upload files (reference.json first, DB last).
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        uploaded: list[str] = []
        api(f"{GITHUB_API}/repos/{cfg.repo}", token, "GET", None, 20)
        for name in UPLOAD_FILES:
            fpath = bundle.get(name)
            if fpath is None or not fpath.exists():
                continue
            message = f"Spoilage sync {stamp} — {name}"
            upload_file(cfg.repo, cfg.branch, name, fpath.read_bytes(),
                        token, message, api=api)
            uploaded.append(name)

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        # Clear dirty only if nothing changed locally while uploading.
        if str(store_obj.get_meta("revision", "0") or "0") == rev_before:
            store_obj.set_meta("dirty", "0")
        store_obj.set_meta("last_sync_at", now)
        store_obj.set_meta("last_sync_repo", cfg.repo)
        result = {"repo": cfg.repo, "branch": cfg.branch,
                  "uploaded_at": now, "files": uploaded,
                  "report_count": report_count}
        return result
    finally:
        if own_store and store_obj is not None:
            store_obj.close()
        if created_tmp is not None and not keep_bundle:
            shutil.rmtree(created_tmp, ignore_errors=True)
