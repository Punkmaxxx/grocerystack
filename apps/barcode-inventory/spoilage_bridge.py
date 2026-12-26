#!/usr/bin/env python3
"""Local bridge from Barcode Inventory's audit override to Spoilage Tracker.

Reads the sibling Spoilage Tracker SQLite store to compare dated lot stock
with a Barcode Inventory recount, and launches the Spoilage Tracker desktop
GUI directly into Inventory check for a UPC when dates need verifying.
"""

from __future__ import annotations

import importlib.util
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def default_spoilage_store_path() -> Path:
    env = os.environ.get("SPOILAGE_STORE")
    if env:
        return Path(env).expanduser()
    tracker = os.environ.get("SPOILAGE_TRACKER_DIR")
    if tracker:
        return Path(tracker).expanduser() / "spoilage.db"
    return BASE_DIR.parent / "spoilage-tracker" / "spoilage.db"


def default_spoilage_app_path() -> Path | None:
    env = os.environ.get("SPOILAGE_APP")
    if env:
        return Path(env).expanduser()
    sibling = BASE_DIR.parent / "spoilage-tracker" / "spoilage_app.py"
    return sibling if sibling.is_file() else None


def spoilage_stock_for(upc: str, store_path=None) -> dict:
    """Return active dated stock for one UPC from the local spoilage store."""
    path = Path(store_path).expanduser() if store_path else default_spoilage_store_path()
    out = {
        "ok": True, "available": False, "path": str(path), "upc": str(upc or ""),
        "shelf": 0, "backstock": 0, "total": 0, "lots": 0,
    }
    if not path.is_file():
        out["ok"] = False
        out["error"] = f"spoilage database not found at {path}"
        return out
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        out["ok"] = False
        out["error"] = str(exc)
        return out
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(expirations)")}
        if "upc" not in cols:
            out["ok"] = False
            out["error"] = "spoilage store has no expirations table"
            return out
        select_cols = ["upc", "quantity"]
        select_cols.append("thrown_away" if "thrown_away" in cols else "0 AS thrown_away")
        select_cols.append("location" if "location" in cols else "'backstock' AS location")
        where = "upc = ?"
        if "deleted" in cols:
            where += " AND deleted = 0"
        rows = con.execute(
            f"SELECT {', '.join(select_cols)} FROM expirations WHERE {where}",
            (str(upc or "").strip(),),
        ).fetchall()
        shelf = back = 0
        for _upc, qty, thrown, loc in rows:
            remaining = max(0, int(qty or 0) - int(thrown or 0))
            if str(loc or "").strip().lower() == "shelf":
                shelf += remaining
            else:
                back += remaining
        out.update({
            "available": True, "shelf": shelf, "backstock": back,
            "total": shelf + back, "lots": len(rows),
        })
        return out
    except sqlite3.Error as exc:
        out["ok"] = False
        out["error"] = str(exc)
        return out
    finally:
        con.close()


def launch_spoilage_check(upc: str, shelf: int, backstock: int, total: int,
                          app_path=None, popen=None) -> tuple[bool, str]:
    """Open the sibling Spoilage Tracker GUI directly in Inventory check."""
    path = Path(app_path).expanduser() if app_path else default_spoilage_app_path()
    if path is None or not path.is_file():
        return False, f"Spoilage Tracker app not found (looked for {path or 'sibling spoilage-tracker/spoilage_app.py'})"
    args = [
        sys.executable, str(path), "--inventory-check", str(upc or ""),
        "--shelf", str(max(0, int(shelf or 0))),
        "--backstock", str(max(0, int(backstock or 0))),
        "--total", str(max(0, int(total or 0))),
    ]
    try:
        launcher = popen or subprocess.Popen
        launcher(args, cwd=str(path.parent), start_new_session=True,
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL)
        return True, f"opened Spoilage Tracker inventory check for {upc}"
    except Exception as exc:
        return False, str(exc)


# ── Inventory override -> Spoilage Tracker stock mirror ──────────────────
_MODULE_LOCK = threading.Lock()
_SPOILAGE_MODULES: dict[str, object] = {}
_CLOUD_SYNC_LOCK = threading.Lock()
_CLOUD_SYNC_PENDING = threading.Event()
_CLOUD_SYNC_THREAD: threading.Thread | None = None
_CLOUD_SYNC_LAST: dict = {}


def _spoilage_tracker_dir() -> Path | None:
    candidates = []
    tracker = os.environ.get("SPOILAGE_TRACKER_DIR")
    if tracker:
        candidates.append(Path(tracker).expanduser())
    candidates.append(BASE_DIR.parent / "spoilage-tracker")
    app = default_spoilage_app_path()
    if app is not None:
        candidates.extend([app.parent, app.parent.parent])
    for folder in candidates:
        try:
            if (folder / "spoilage_db.py").is_file():
                return folder
        except OSError:
            continue
    return None


def _load_tracker_module(name: str):
    folder = _spoilage_tracker_dir()
    if folder is None:
        raise RuntimeError("Spoilage Tracker source not found next to Barcode Inventory")
    path = folder / f"{name}.py"
    if not path.is_file():
        raise RuntimeError(f"Spoilage Tracker module not found: {path}")
    with _MODULE_LOCK:
        cached = _SPOILAGE_MODULES.get(name)
        if cached is not None:
            return cached
        # Spoilage modules import each other by bare module name.
        folder_str = str(folder)
        if folder_str not in sys.path:
            sys.path.insert(0, folder_str)
        spec = importlib.util.spec_from_file_location(f"_bridge_{name}", str(path))
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Cannot load Spoilage Tracker module: {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[f"_bridge_{name}"] = module
        spec.loader.exec_module(module)
        _SPOILAGE_MODULES[name] = module
        return module


def _can_trigger_cloud_sync(store_path: Path) -> bool:
    """Only auto-push the real configured store; never temp test stores."""
    try:
        default = default_spoilage_store_path().expanduser().resolve()
        return Path(store_path).expanduser().resolve() == default
    except OSError:
        return False


def _cloud_sync_loop(store_path: str) -> None:
    global _CLOUD_SYNC_THREAD
    while True:
        _CLOUD_SYNC_PENDING.clear()
        try:
            sync_mod = _load_tracker_module("spoilage_sync")
            cfg = sync_mod.load_sync_config()
            if getattr(cfg, "enabled", False):
                result = sync_mod.cloud_sync_now(
                    config=cfg, store_path=store_path,
                    extra_payload={"skip_inventory_mirror": True})
                _CLOUD_SYNC_LAST.clear()
                _CLOUD_SYNC_LAST.update({
                    "ok": True, "at": result.get("server_time") or "",
                    "updated": result.get("updated_local", 0),
                    "inserted": result.get("inserted_local", 0),
                    "conflicts": list(result.get("conflicts") or []),
                })
            else:
                _CLOUD_SYNC_LAST.update({"ok": False, "error": "cloud sync disabled"})
        except Exception as exc:
            _CLOUD_SYNC_LAST.update({"ok": False, "error": str(exc)})
        with _CLOUD_SYNC_LOCK:
            if not _CLOUD_SYNC_PENDING.is_set():
                _CLOUD_SYNC_THREAD = None
                return


def schedule_spoilage_cloud_sync(store_path) -> bool:
    """Push local spoilage stock changes to D1 in the background.

    The sync is skipped for temporary/non-default stores so tests never touch
    the network, and it sends ``skip_inventory_mirror`` because Barcode
    Inventory already writes the inventory product itself.
    """
    global _CLOUD_SYNC_THREAD
    path = Path(store_path).expanduser()
    if not _can_trigger_cloud_sync(path):
        return False
    with _CLOUD_SYNC_LOCK:
        _CLOUD_SYNC_PENDING.set()
        if _CLOUD_SYNC_THREAD is not None and _CLOUD_SYNC_THREAD.is_alive():
            return True
        _CLOUD_SYNC_THREAD = threading.Thread(
            target=_cloud_sync_loop, args=(str(path),),
            name="spoilage-stock-cloud-sync", daemon=True)
        _CLOUD_SYNC_THREAD.start()
        return True


def last_cloud_sync_state() -> dict:
    with _CLOUD_SYNC_LOCK:
        return dict(_CLOUD_SYNC_LAST)


def apply_inventory_override(upc: str, shelf: int, backstock: int,
                             source_db: str = "", store_path=None,
                             create: bool = False,
                             history: bool = True,
                             trigger_cloud_sync: bool = True) -> dict:
    """Sync one product's local Spoilage Tracker lots to an inventory override."""
    path = Path(store_path).expanduser() if store_path else default_spoilage_store_path()
    out = {"ok": False, "changed": False, "skipped": False,
           "path": str(path), "upc": str(upc or ""),
           "shelf": int(shelf or 0), "backstock": int(backstock or 0),
           "total": int(shelf or 0) + int(backstock or 0)}
    if not path.is_file():
        out["error"] = f"spoilage database not found at {path}"
        return out
    store = None
    try:
        db_mod = _load_tracker_module("spoilage_db")
        store = db_mod.SpoilageStore(str(path))
        result = store.apply_inventory_override(
            str(upc or ""), int(shelf or 0), int(backstock or 0),
            source_db=str(source_db or ""), create=bool(create),
            history=bool(history))
        out.update(result or {})
        out["ok"] = bool(out.get("ok", True))
    except Exception as exc:
        out["ok"] = False
        out["error"] = str(exc)
    finally:
        if store is not None:
            try:
                store.close()
            except Exception:
                pass
    if out.get("ok") and out.get("changed") and trigger_cloud_sync:
        out["cloud_sync"] = schedule_spoilage_cloud_sync(path)
    return out


def apply_inventory_overrides_many(rows, source_db: str = "", store_path=None,
                                   create: bool = False,
                                   trigger_cloud_sync: bool = True) -> dict:
    """Sync several inventory quantity changes; only touches tracked UPCs.

    ``rows`` is an iterable of ``(upc, shelf, backstock[, source_db])``.
    Untracked UPCs are skipped unless ``create`` is true, so bulk quantity
    updates do not flood Spoilage Tracker with placeholder lots.  The store is
    opened once and one cloud sync is scheduled if anything changed.
    """
    path = Path(store_path).expanduser() if store_path else default_spoilage_store_path()
    out = {"ok": False, "changed": False, "updated": 0, "created": 0,
           "deleted": 0, "skipped": 0, "tracked": 0, "results": [],
           "path": str(path)}
    if not path.is_file():
        out["error"] = f"spoilage database not found at {path}"
        return out
    store = None
    try:
        db_mod = _load_tracker_module("spoilage_db")
        store = db_mod.SpoilageStore(str(path))
        tracked = {str(r["upc"]) for r in store.conn.execute(
            "SELECT DISTINCT upc FROM expirations").fetchall()}
        for entry in rows or []:
            try:
                code, shelf, back = entry[0], entry[1], entry[2]
                row_source = str(entry[3]) if len(entry) > 3 and entry[3] else source_db
            except Exception:
                continue
            code = str(code or "").strip()
            if not code:
                continue
            if code not in tracked and not create:
                out["skipped"] += 1
                continue
            res = store.apply_inventory_override(
                code, int(shelf or 0), int(back or 0),
                source_db=str(row_source or ""), create=bool(create),
                history=True)
            out["results"].append(res)
            if res.get("ok"):
                out["ok"] = True
            if res.get("changed"):
                out["changed"] = True
                out["updated"] += int(res.get("updated") or 0)
                out["created"] += int(res.get("created") or 0)
                out["deleted"] += int(res.get("deleted") or 0)
        out["tracked"] = len(tracked)
        out["ok"] = True
    except Exception as exc:
        out["ok"] = False
        out["error"] = str(exc)
    finally:
        if store is not None:
            try:
                store.close()
            except Exception:
                pass
    if out.get("ok") and out.get("changed") and trigger_cloud_sync:
        out["cloud_sync"] = schedule_spoilage_cloud_sync(path)
    return out
