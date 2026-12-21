#!/usr/bin/env python3
"""Desktop <-> Cloudflare D1 catalog sync for the barcode-inventory app.

Sync Data modes:
  push  - add local new items/databases/categories to cloud (never overwrites)
  pull  - add cloud new items/databases/categories to local (never overwrites)
  merge - push local additions, then pull cloud additions (two-way additive)
  wipe  - back up local databases, then replace local catalog with cloud copy

Stdlib only. The sync token is read from BARCODE_SYNC_TOKEN,
BARCODE_SYNC_CONFIG, or the git-ignored cloud-sync.json next to this file.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from inventory_db import (
    ALL_FIELDS, CategoryRegistry, DEFAULT_CATEGORIES, DatabaseRegistry,
    InventoryDB, PRICE_FIELDS, TEXT_FIELDS, display_label, slugify,
)

DEFAULT_CLOUD_URL = "https://store.example.invalid"
CONFIG_NAME = "cloud-sync.json"
SYNC_STATE_NAME = "cloud-sync-state.json"
OUTBOX_NAME = "cloud-outbox.json"
USER_AGENT = "barcode-inventory-cloud-sync/1.0"


class CloudSyncError(RuntimeError):
    def __init__(self, message, status: int = 0, data=None):
        super().__init__(message)
        self.status = int(status or 0)
        self.data = data or {}


class CloudConflictError(CloudSyncError):
    def __init__(self, data: dict):
        super().__init__(data.get("message") or "Conflict on another device", 409, data)


@dataclass
class CloudConfig:
    url: str = DEFAULT_CLOUD_URL
    token: str = ""
    path: Path | None = None
    operator: str = ""
    device: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.url.strip() and self.token.strip())


def _clean_device(raw) -> str:
    """Sanitize the X-Device label accepted by the Worker (48 chars max)."""
    text = str(raw or "").strip()[:48]
    return text if re.fullmatch(r"[A-Za-z0-9 _.()\-/]{1,48}", text) else ""


def config_path(path=None) -> Path:
    if path:
        return Path(path).expanduser()
    env_path = os.environ.get("BARCODE_SYNC_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    return Path(__file__).resolve().parent / CONFIG_NAME


def load_cloud_config(path=None, env=None) -> CloudConfig:
    env = os.environ if env is None else env
    cfg_file = config_path(path)
    url = str(env.get("BARCODE_SYNC_URL") or DEFAULT_CLOUD_URL).strip()
    token = str(env.get("BARCODE_SYNC_TOKEN") or "").strip()
    operator = str(env.get("BARCODE_SYNC_ACTOR") or "").strip()
    device = str(env.get("BARCODE_SYNC_DEVICE") or "").strip()
    token_file = ""
    if cfg_file.is_file():
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict):
            if not env.get("BARCODE_SYNC_URL") and data.get("url"):
                url = str(data.get("url")).strip()
            if not token and data.get("token"):
                token = str(data.get("token")).strip()
            if not operator and data.get("operator"):
                operator = str(data.get("operator")).strip()
            if not device and data.get("device"):
                device = str(data.get("device")).strip()
            if data.get("token_file"):
                token_file = str(data.get("token_file"))
    if not token and token_file:
        try:
            token = Path(token_file).expanduser().read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
    if not device:
        try:
            device = socket.gethostname()
        except OSError:
            device = ""
    return CloudConfig(url=url.rstrip("/"), token=token, path=cfg_file,
                       operator=operator[:40], device=_clean_device(device))


def save_cloud_config(url: str, token: str, path=None, operator: str | None = None,
                      device: str | None = None) -> Path:
    cfg_file = config_path(path)
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    old = {}
    if (operator is None or device is None) and cfg_file.is_file():
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
            old = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            old = {}
    if operator is None:
        operator = str(old.get("operator") or "")
    if device is None:
        device = str(old.get("device") or "")
    data_out = {"url": url.strip().rstrip("/"), "token": token.strip()}
    if operator:
        data_out["operator"] = str(operator).strip()[:40]
    if device:
        data_out["device"] = _clean_device(device)
    tmp = cfg_file.with_name(cfg_file.name + ".tmp")
    tmp.write_text(json.dumps(data_out, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, cfg_file)
    try:
        os.chmod(cfg_file, 0o600)
    except OSError:
        pass
    return cfg_file


def _request_json(cfg: CloudConfig, path: str, method: str = "GET",
                  payload=None, timeout: int = 180) -> dict:
    if not cfg.configured:
        raise CloudSyncError("Cloud sync is not configured (URL + sync token required).")
    url = cfg.url.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + cfg.token,
            "User-Agent": USER_AGENT,
            **({"X-Actor": cfg.operator} if getattr(cfg, "operator", "") else {}),
            **({"X-Device": cfg.device} if getattr(cfg, "device", "") else {}),
        })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        parsed = None
        try:
            body = exc.read().decode("utf-8", "replace")
            parsed = json.loads(body)
            detail = parsed.get("message") or parsed.get("error") or ""
        except Exception:
            pass
        finally:
            try:
                exc.close()
            except Exception:
                pass
        err = CloudSyncError(f"Cloud request failed (HTTP {exc.code})"
                             + (f": {detail}" if detail else ""), exc.code, parsed)
        if exc.code == 409 and isinstance(err.data, dict) and err.data.get("error") == "conflict":
            raise CloudConflictError(err.data) from None
        raise err from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise CloudSyncError(f"Cloud connection failed: {reason}") from None
    except (TimeoutError, OSError) as exc:
        raise CloudSyncError(f"Cloud connection failed: {exc}") from None
    except ValueError as exc:
        raise CloudSyncError("Cloud returned invalid JSON.") from exc


def local_db_path(registry: DatabaseRegistry, slug: str) -> Path:
    if slug == "default" and registry.legacy_path.is_file():
        return registry.legacy_path
    return registry.base_dir / f"{slug}.db"


def collect_local_catalog(registry: DatabaseRegistry) -> dict:
    """Read every local database + categories for additive cloud push."""
    databases: list[dict] = []
    products: list[dict] = []
    for idx, label in enumerate(registry.list_labels()):
        slug = slugify(label)
        if slug == "default" and registry.legacy_path.is_file():
            path = registry.legacy_path
        else:
            path = registry.path_for(label)
        if not path.is_file():
            continue
        databases.append({"slug": slug, "label": label, "sort_order": idx})
        conn = sqlite3.connect("file:" + urllib.parse.quote(str(path)) + "?mode=ro",
                               uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM products").fetchall()
        except sqlite3.Error:
            rows = []
        finally:
            conn.close()
        for row in rows:
            rec = dict(row)
            rec["db_slug"] = slug
            products.append(rec)
    categories = CategoryRegistry(base_dir=registry.base_dir).list_categories()
    return {"databases": databases, "categories": categories, "products": products}


def push_lookup_results(registry: DatabaseRegistry, cfg: CloudConfig,
                        batch_size: int = 80, progress=None) -> dict:
    """Propagate completed desktop lookups so cloud rows + queue match local.

    Sends enrichment for found rows and queue-clearing signals for rows whose
    lookup already finished locally (found or completed not-found; rows still
    in the local pending_lookups queue are left alone). The Worker fills only
    empty cloud fields and never downgrades an already-found cloud row.
    """
    local = collect_local_catalog(registry)
    pending_by_slug: dict[str, set[str]] = {}
    for label in registry.list_labels():
        slug = slugify(label)
        path = (registry.legacy_path if slug == "default" and registry.legacy_path.is_file()
                else registry.path_for(label))
        if not path.is_file():
            continue
        conn = sqlite3.connect("file:" + urllib.parse.quote(str(path)) + "?mode=ro",
                               uri=True)
        try:
            rows = conn.execute("SELECT upc FROM pending_lookups").fetchall()
            pending_by_slug[slug] = {str(r[0]) for r in rows}
        except sqlite3.Error:
            pending_by_slug[slug] = set()
        finally:
            conn.close()
    items: list[dict] = []
    for rec in local["products"]:
        slug = str(rec.get("db_slug") or "")
        upc = str(rec.get("upc") or "").strip()
        if not slug or not upc:
            continue
        if upc in pending_by_slug.get(slug, set()):
            continue
        found = rec.get("lookup_status") == "found"
        attempted = str(rec.get("lookup_attempted_at") or "").strip()
        if not found and not attempted:
            continue
        info: dict = {}
        if found:
            for field in TEXT_FIELDS:
                val = rec.get(field)
                if val not in (None, ""):
                    info[field] = str(val)
            for field in PRICE_FIELDS:
                val = rec.get(field)
                if val not in (None, ""):
                    info[field] = val
        sources = [s.strip() for s in str(rec.get("lookup_sources") or "").split(",")
                   if s.strip()]
        items.append({
            "db_slug": slug, "upc": upc,
            "status": "found" if found else "not_found",
            "info": info, "sources": sources, "clear_queue": True,
        })
    totals = {"lookups_checked": len(items), "lookups_updated": 0,
              "lookup_queues_cleared": 0, "lookups_skipped": 0}
    batches = [items[i:i + batch_size] for i in range(0, len(items), batch_size)]
    sent = 0
    for chunk in batches:
        res = _request_json(cfg, "/api/sync/inventory/lookup", "POST",
                            {"items": chunk})
        totals["lookups_updated"] += int(res.get("updated") or 0)
        totals["lookup_queues_cleared"] += int(res.get("cleared") or 0)
        totals["lookups_skipped"] += int(res.get("skipped") or 0)
        sent += len(chunk)
        if progress:
            progress(f"Pushing lookup results {sent}/{len(items)}…")
    return totals


def push_local_additions(registry: DatabaseRegistry, cfg: CloudConfig,
                         batch_size: int = 80, progress=None) -> dict:
    local = collect_local_catalog(registry)
    databases = local["databases"]
    categories = local["categories"]
    products = local["products"]
    totals = {"databases_added": 0, "databases_skipped": 0,
              "categories_added": 0, "products_added": 0, "products_skipped": 0}
    batches = [products[i:i + batch_size] for i in range(0, len(products), batch_size)] or [[]]
    total_pushed = 0
    for idx, chunk in enumerate(batches, start=1):
        payload = {
            "databases": databases if idx == 1 else [],
            "categories": categories if idx == 1 else [],
            "products": chunk,
        }
        res = _request_json(cfg, "/api/sync/inventory/add", "POST", payload)
        for key in totals:
            totals[key] += int(res.get(key) or 0)
        total_pushed += len(chunk)
        if progress:
            progress(f"Pushing local additions {total_pushed}/{len(products)}…")
    try:
        lookups = push_lookup_results(registry, cfg, batch_size=batch_size,
                                      progress=progress)
        totals["lookups_checked"] = lookups["lookups_checked"]
        totals["lookups_updated"] = lookups["lookups_updated"]
        totals["lookup_queues_cleared"] = lookups["lookup_queues_cleared"]
        totals["lookups_skipped"] = lookups["lookups_skipped"]
    except Exception as exc:  # keep additive push success if lookup sync unavailable
        totals["lookup_sync_error"] = str(exc)
    return totals


def export_cloud_inventory(cfg: CloudConfig) -> dict:
    return _request_json(cfg, "/api/sync/inventory/export", "GET")


def _merge_categories(registry: DatabaseRegistry, names) -> int:
    cat_reg = CategoryRegistry(base_dir=registry.base_dir)
    added = 0
    for raw in names or []:
        name = str(raw or "").strip()
        if not name:
            continue
        ok, _msg = cat_reg.add(name)
        if ok:
            added += 1
    return added


def pull_cloud_additions(registry: DatabaseRegistry, cfg: CloudConfig,
                         export_data: dict | None = None, progress=None) -> dict:
    export = export_data if export_data is not None else export_cloud_inventory(cfg)
    databases = [d for d in (export.get("databases") or []) if d.get("slug")]
    products = [p for p in (export.get("products") or [])
                if p.get("db_slug") and p.get("upc")]
    if progress:
        progress("Merging cloud categories…")
    cats_added = _merge_categories(registry, export.get("categories") or [])
    by_db: dict[str, list[dict]] = {}
    for p in products:
        by_db.setdefault(str(p["db_slug"]), []).append(p)
    dbs_added = 0
    prod_added = 0
    prod_skipped = 0
    if progress:
        progress("Bringing cloud new items into local…")
    registry.base_dir.mkdir(parents=True, exist_ok=True)
    for d in databases:
        slug = str(d["slug"]).strip()
        if not slug:
            continue
        path = local_db_path(registry, slug)
        existed = path.is_file()
        db = InventoryDB(str(path))
        try:
            for row in by_db.get(slug, []):
                result = db.import_product(row, overwrite=False)
                if row.get("lookup_status") == "found":
                    try:
                        db.dequeue_lookup(str(row.get("upc") or ""))
                    except sqlite3.Error:
                        pass
                if result == "added":
                    prod_added += 1
                else:
                    prod_skipped += 1
        finally:
            db.close()
        if not existed:
            dbs_added += 1
    # preserve cloud order for databases now locally present
    labels = [str(d.get("label") or display_label(str(d["slug"])))
              for d in databases]
    if labels:
        registry.set_order(labels)
    return {"databases_added": dbs_added, "databases_seen": len(databases),
            "categories_added": cats_added, "products_added": prod_added,
            "products_skipped": prod_skipped}


def merge_catalogs(registry: DatabaseRegistry, cfg: CloudConfig,
                   progress=None) -> dict:
    push = push_local_additions(registry, cfg, progress=progress)
    if progress:
        progress("Reading cloud catalog additions…")
    export = export_cloud_inventory(cfg)
    pull = pull_cloud_additions(registry, cfg, export_data=export, progress=progress)
    return {"mode": "merge", "push": push, "pull": pull}


def _backup_local_files(registry: DatabaseRegistry) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = registry.base_dir / "backups" / f"sync-refresh-{stamp}"
    backup.mkdir(parents=True, exist_ok=True)
    if registry.base_dir.is_dir():
        for p in registry.base_dir.iterdir():
            if p.is_file() and (p.suffix == ".db" or p.name in
                                ("order.json", "categories.json")):
                shutil.copy2(p, backup / p.name)
    if registry.legacy_path.is_file():
        shutil.copy2(registry.legacy_path, backup / registry.legacy_path.name)
    return backup


def wipe_local_refresh(registry: DatabaseRegistry, cfg: CloudConfig,
                       progress=None) -> dict:
    """Back up local DB files, then replace the local catalog with cloud's."""
    export = export_cloud_inventory(cfg)
    databases = [d for d in (export.get("databases") or []) if d.get("slug")]
    products = [p for p in (export.get("products") or [])
                if p.get("db_slug") and p.get("upc")]
    backup = _backup_local_files(registry)
    if progress:
        progress(f"Local backup saved to {backup.name}; replacing local databases…")
    by_db: dict[str, list[dict]] = {}
    for p in products:
        by_db.setdefault(str(p["db_slug"]), []).append(p)
    registry.base_dir.mkdir(parents=True, exist_ok=True)
    active_slugs = {str(d["slug"]) for d in databases}
    # Write fresh temp DBs and swap them in.
    replaced = 0
    imported = 0
    for d in databases:
        slug = str(d["slug"])
        target = local_db_path(registry, slug)
        tmp = registry.base_dir / f".sync-{slug}-{time.time_ns()}.tmp"
        db = InventoryDB(str(tmp))
        try:
            for row in by_db.get(slug, []):
                db.import_product(row, overwrite=True)
                imported += 1
        finally:
            db.close()
        for suffix in ("", "-wal", "-shm"):
            try:
                Path(str(target) + suffix).unlink()
            except FileNotFoundError:
                pass
        os.replace(tmp, target)
        for suffix in ("-wal", "-shm"):
            try:
                Path(str(tmp) + suffix).unlink()
            except FileNotFoundError:
                pass
        replaced += 1
    # Remove local DBs that no longer exist in the cloud catalog.
    removed = 0
    if registry.base_dir.is_dir():
        for p in list(registry.base_dir.glob("*.db")):
            if p.stem not in active_slugs and p.stem != "default":
                for suffix in ("", "-wal", "-shm"):
                    try:
                        Path(str(p) + suffix).unlink()
                    except FileNotFoundError:
                        pass
                removed += 1
    if registry.legacy_path.is_file() and "default" not in active_slugs:
        try:
            registry.legacy_path.unlink()
            removed += 1
        except OSError:
            pass
    # Replace categories with cloud list (plus defaults)
    cat_names = sorted(
        {str(n).strip() for n in (export.get("categories") or []) if str(n).strip()}
        | {str(n).strip() for n in DEFAULT_CATEGORIES}, key=str.lower)
    cat_reg = CategoryRegistry(base_dir=registry.base_dir)
    cat_reg.base_dir.mkdir(parents=True, exist_ok=True)
    cat_reg.path.write_text(json.dumps(cat_names, indent=1, ensure_ascii=False),
                            encoding="utf-8")
    labels = [str(d.get("label") or display_label(str(d["slug"])))
              for d in databases]
    if labels:
        registry.set_order(labels)
    reset_sync_state_after_wipe(registry, export)
    return {"mode": "wipe", "backup_dir": str(backup),
            "databases_replaced": replaced, "products_imported": imported,
            "local_dbs_removed": removed, "categories_loaded": len(cat_names)}


# ---------------------------------------------------------------------------
# Background sync state + persistent outbox (used by cloud_agent.py)
# ---------------------------------------------------------------------------

def _atomic_json_write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False),
                   encoding="utf-8")
    os.replace(tmp, path)


def sync_state_path(registry: DatabaseRegistry) -> Path:
    return Path(registry.base_dir) / SYNC_STATE_NAME


def outbox_path(registry: DatabaseRegistry) -> Path:
    return Path(registry.base_dir) / OUTBOX_NAME


def default_sync_state() -> dict:
    return {"rev": 0, "cloud_keys": [], "cloud_dbs": [],
            "cloud_deleted_dbs": [], "cloud_categories": [],
            "updated_at": ""}


def load_sync_state(registry: DatabaseRegistry) -> dict:
    """Read the persisted change-feed cursor + cloud key index (tolerant)."""
    state = default_sync_state()
    try:
        raw = json.loads(sync_state_path(registry).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return state
    if not isinstance(raw, dict):
        return state
    try:
        state["rev"] = max(0, int(raw.get("rev") or 0))
    except (TypeError, ValueError):
        state["rev"] = 0
    for key in ("cloud_keys", "cloud_dbs", "cloud_deleted_dbs",
                "cloud_categories"):
        val = raw.get(key)
        if isinstance(val, list):
            state[key] = [str(item) for item in val if str(item).strip()]
    if raw.get("updated_at"):
        state["updated_at"] = str(raw.get("updated_at"))
    return state


def save_sync_state(registry: DatabaseRegistry, state: dict) -> None:
    _atomic_json_write(sync_state_path(registry), state)


def load_outbox(registry: DatabaseRegistry) -> list[dict]:
    """Read the persistent queue of pending local mutations (tolerant)."""
    try:
        raw = json.loads(outbox_path(registry).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    ops: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        if not (item.get("method") and item.get("path") and item.get("op_id")):
            continue
        ops.append(item)
    return ops


def save_outbox(registry: DatabaseRegistry, ops: list[dict]) -> None:
    _atomic_json_write(outbox_path(registry), list(ops))


def reset_sync_state_after_wipe(registry: DatabaseRegistry, export: dict) -> None:
    """After a wipe-refresh local == cloud: reset cursor, outbox and key index."""
    old = load_sync_state(registry)
    active_slugs = {str(d.get("slug")) for d in (export.get("databases") or [])
                    if d.get("slug")}
    deleted_dbs = sorted(set(old.get("cloud_deleted_dbs") or []) - active_slugs)
    keys = sorted({
        f"{p.get('db_slug')}:{p.get('upc')}"
        for p in (export.get("products") or [])
        if p.get("db_slug") and p.get("upc") and not int(p.get("deleted") or 0)
    })
    cats = sorted({
        str(name).strip()
        for name in (export.get("categories") or []) if str(name).strip()
    })
    state = {
        "rev": int(export.get("rev") or 0),
        "cloud_keys": keys,
        "cloud_dbs": sorted(active_slugs),
        "cloud_deleted_dbs": deleted_dbs,
        "cloud_categories": cats,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    save_sync_state(registry, state)
    save_outbox(registry, [])


def summarize_result(mode: str, result: dict) -> str:
    if mode == "push":
        return (f"Push complete: {result.get('products_added', 0)} new product(s) added to cloud, "
                f"{result.get('products_skipped', 0)} already present/skipped; "
                f"{result.get('databases_added', 0)} new database(s), "
                f"{result.get('categories_added', 0)} category(ies) added; "
                f"{result.get('databases_skipped', 0)} database(s) already existed.")
    if mode == "pull":
        return (f"Pull complete: {result.get('products_added', 0)} cloud product(s) added locally, "
                f"{result.get('products_skipped', 0)} already present/skipped; "
                f"{result.get('databases_added', 0)} new database(s), "
                f"{result.get('categories_added', 0)} category(ies) added.")
    if mode == "merge":
        push = result.get("push", {})
        pull = result.get("pull", {})
        return (f"Merge complete: pushed {push.get('products_added', 0)} local new product(s) to cloud "
                f"({push.get('products_skipped', 0)} skipped), pulled "
                f"{pull.get('products_added', 0)} cloud new product(s) locally "
                f"({pull.get('products_skipped', 0)} skipped); "
                f"databases added: cloud +{push.get('databases_added', 0)}, "
                f"local +{pull.get('databases_added', 0)}; "
                f"categories added: cloud +{push.get('categories_added', 0)}, "
                f"local +{pull.get('categories_added', 0)}.")
    if mode == "wipe":
        backup_name = Path(str(result.get("backup_dir") or "")).name
        return (f"Wipe local & refresh complete: {result.get('databases_replaced', 0)} database(s) and "
                f"{result.get('products_imported', 0)} product(s) loaded from cloud; "
                f"categories: {result.get('categories_loaded', 0)}; "
                f"{result.get('local_dbs_removed', 0)} local extra DB(s) removed. "
                f"Backup: databases/backups/{backup_name}.")
    return "Sync complete."


# ---------------------------------------------------------------------------
# Live Mode helpers (desktop acts as a cloud client)
# ---------------------------------------------------------------------------

def live_request(cfg: CloudConfig, method: str, path: str, payload=None,
                 timeout: int = 30) -> dict:
    return _request_json(cfg, path, method, payload, timeout=timeout)


def live_refresh_mirror(registry: DatabaseRegistry, cfg: CloudConfig,
                        export_data: dict | None = None) -> dict:
    """Refresh the live-mirror local SQLite files from the cloud export."""
    export = export_data if export_data is not None else export_cloud_inventory(cfg)
    databases = [d for d in (export.get("databases") or []) if d.get("slug")]
    products = [p for p in (export.get("products") or [])
                if p.get("db_slug") and p.get("upc")]
    by_db: dict[str, list[dict]] = {}
    for p in products:
        by_db.setdefault(str(p["db_slug"]), []).append(p)
    registry.base_dir.mkdir(parents=True, exist_ok=True)
    active_slugs = {str(d["slug"]) for d in databases}
    changed = 0
    for d in databases:
        slug = str(d["slug"])
        path = registry.base_dir / f"{slug}.db"
        db = InventoryDB(str(path))
        try:
            changed += db.replace_products(by_db.get(slug, []))
        finally:
            db.close()
    # remove mirror DBs no longer in cloud
    for f in list(registry.base_dir.glob("*.db")):
        if f.stem not in active_slugs:
            for suffix in ("", "-wal", "-shm"):
                try:
                    Path(str(f) + suffix).unlink()
                except FileNotFoundError:
                    pass
    # mirror categories
    cat_names = sorted(
        {str(n).strip() for n in (export.get("categories") or []) if str(n).strip()}
        | {str(n).strip() for n in DEFAULT_CATEGORIES}, key=str.lower)
    cat_reg = CategoryRegistry(base_dir=registry.base_dir)
    cat_reg.path.write_text(json.dumps(cat_names, indent=1, ensure_ascii=False),
                            encoding="utf-8")
    labels = [str(d.get("label") or display_label(str(d["slug"])))
              for d in databases]
    if labels:
        registry.set_order(labels)
    return {"databases": len(databases), "products": len(products),
            "changed": changed}
