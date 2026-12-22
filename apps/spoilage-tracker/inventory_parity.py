#!/usr/bin/env python3
"""Mirror Spoilage Tracker stock counts onto Barcode Inventory databases.

Spoilage Tracker is an extension of the scanner app's inventory.  Its
inventory-check / delivery / throw-away edits produce shelf + backstock +
total units for a UPC; this helper writes those same three stock fields to the
matching local barcode-inventory SQLite database so both inventories stay in
absolute parity.  The cloud Worker performs the same mirror on D1.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def update_inventory_db_stock(db_path, upc: str, shelf: int, back: int,
                              total: int | None = None,
                              actor: str = "Spoilage Tracker") -> dict:
    """Write shelf/back/total stock for one UPC into a local inventory DB.

    Returns {'updated': bool, ...} and never raises for a missing product or
    an old database schema without the stock-split columns.
    """
    shelf = max(0, int(shelf or 0))
    back = max(0, int(back or 0))
    total = shelf + back if total is None else max(0, int(total or 0))
    out = {
        "updated": False, "found": False, "db_path": str(db_path) if db_path else "",
        "upc": str(upc or ""), "shelf_stock": shelf, "back_stock": back,
        "quantity_on_hand": total, "total": total,
    }
    if not db_path:
        out["reason"] = "no local database path"
        return out
    try:
        con = sqlite3.connect(str(db_path), timeout=8.0)
    except sqlite3.Error as exc:
        out["error"] = str(exc)
        return out
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(products)")}
        if "upc" not in cols:
            out["reason"] = "not an inventory database"
            return out
        if not {"shelf_stock", "back_stock", "quantity_on_hand"} <= cols:
            out["reason"] = "database has no shelf/back stock columns"
            return out
        row = con.execute(
            "SELECT shelf_stock, back_stock, quantity_on_hand FROM products WHERE upc = ?",
            (str(upc or "").strip(),),
        ).fetchone()
        if row is None:
            return out
        out["found"] = True
        old_shelf, old_back, old_total = (int(row[0] or 0), int(row[1] or 0),
                                          int(row[2] or 0))
        out["before"] = {"shelf_stock": old_shelf, "back_stock": old_back,
                         "quantity_on_hand": old_total}
        if (old_shelf, old_back, old_total) == (shelf, back, total):
            out["after"] = dict(out["before"])
            return out
        fields = {
            "shelf_stock": shelf, "back_stock": back,
            "quantity_on_hand": total, "updated_at": _now_iso(),
        }
        if "updated_by" in cols:
            fields["updated_by"] = str(actor or "Spoilage Tracker")
        sets = ", ".join(f"{k} = ?" for k in fields)
        con.execute(
            f"UPDATE products SET {sets} WHERE upc = ?",
            [*fields.values(), str(upc or "").strip()],
        )
        con.commit()
        out["updated"] = True
        out["after"] = {"shelf_stock": shelf, "back_stock": back,
                        "quantity_on_hand": total}
        return out
    except sqlite3.Error as exc:
        out["error"] = str(exc)
        return out
    finally:
        con.close()


def sync_catalog_stock(catalog, upc: str, source_label: str, stock: dict,
                       actor: str = "Spoilage Tracker") -> dict:
    """Update the local scanner DB that corresponds to a reference aisle."""
    shelf = int((stock or {}).get("shelf") or 0)
    back = int((stock or {}).get("backstock") or 0)
    total = int((stock or {}).get("total", shelf + back) or 0)
    label = str(source_label or "").strip()
    if not label:
        try:
            prod = catalog.lookup(str(upc or "").strip()) if catalog else None
            if prod:
                label = str(prod.get("source") or "").strip()
        except Exception:
            label = ""
    path = None
    if catalog is not None and hasattr(catalog, "path_for_label"):
        try:
            path = catalog.path_for_label(label)
        except Exception:
            path = None
    if path is None:
        # Last-resort lookup for an older caller: explicit reference dir.
        ref_dir = Path(getattr(catalog, "reference_dir", "") or "")
        if label and ref_dir.is_dir():
            slug = str(label).strip().lower().replace(" ", "-")
            for cand in ref_dir.glob("*.db"):
                stem = cand.stem.lower().replace("_", "-")
                if stem == slug:
                    path = cand
                    break
    result = update_inventory_db_stock(path, upc, shelf, back, total, actor=actor)
    if label:
        result["source_db"] = label
    return result
