#!/usr/bin/env python3
"""Local bridge from Barcode Inventory's audit override to Spoilage Tracker.

Reads the sibling Spoilage Tracker SQLite store to compare dated lot stock
with a Barcode Inventory recount, and launches the Spoilage Tracker desktop
GUI directly into Inventory check for a UPC when dates need verifying.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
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
