"""CoPOS Option 3.21 daily sales / spoilage movement -> stock & spoilage.

The daily report is the store's authoritative daily movement feed:

* ``Qty Sold`` is deducted from the matched Barcode Inventory product
  (shelf first, then backstock; the shelf/back split always adds up to the new
  quantity).  Stock is **not clamped at zero**: negative on-hand quantities are
  written into the inventory database so over-sold / bad movement numbers stay
  visible and sortable (Spoilage Tracker lots still clamp to zero).
* ``Qty Spoiled`` is also deducted from inventory on-hand (spoiled units are
  no longer stock), and recorded as a **thrown away** ``spoilage`` entry in
  Spoilage Tracker dated to the report's ``Thru Date`` so the daily spoilage
  numbers appear in the spoilage app even for UPCs with no expiry-date lots.
* Tracked spoilage lots are aligned to the new inventory stock (FIFO expiry
  consumption), so the two apps keep absolute stock parity.  Informational
  ``entry_mode='spoilage'`` throw-away markers are excluded from stock math.
* Applying the same report again is idempotent: applied quantities are
  remembered per report period + target row, so a cumulative same-day report
  re-export only deducts the *additional* Qty Sold / Qty Spoiled.  A report
  corrected downwards adds the difference back.

A BackupLedger snapshot of every touched inventory database and the local
spoilage database is written before the first row is changed.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import backups as backups_mod
import movement_defaults as mvd
import normalize as nz

SPOILAGE_MARKER_PREFIX = "copos-dm-"
UNKNOWN_EXPIRY_DATE = "9999-12-31"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def default_spoilage_store_path() -> str:
    """Default local Spoilage Tracker DB: SPOILAGE_STORE or sibling repo."""
    env = os.environ.get("SPOILAGE_STORE")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "spoilage-tracker", "spoilage.db")


def round_units(value) -> int:
    """Round a report quantity to whole stock units (half up, non-negative)."""
    try:
        n = Decimal(str(value if value not in (None, "") else 0))
    except (InvalidOperation, ValueError, TypeError):
        n = Decimal(0)
    if n < 0:
        n = Decimal(0)
    return int(n.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _float(value, default=0.0) -> float:
    try:
        return float(value if value not in (None, "") else default)
    except (TypeError, ValueError):
        return float(default)


def _norm_location(value) -> str:
    return "shelf" if str(value or "").strip().lower() in ("shelf", "shelves") else "backstock"


def _norm_entry_mode(value) -> str:
    s = str(value or "").strip().lower()
    return s if s in ("delivery", "inventory", "spoilage") else "delivery"


def _canonical(code) -> str:
    raw = str(code or "").strip().lstrip("'").strip()
    return nz.canonical_code(raw) if raw else ""


def marker_key(period_start: str, period_end: str, upc: str) -> str:
    return f"{SPOILAGE_MARKER_PREFIX}{period_start}-{period_end}-{upc}"


def _marker_prefix(period_start: str, period_end: str) -> str:
    return f"{SPOILAGE_MARKER_PREFIX}{period_start}-{period_end}-"


def _local_index(catalog: dict, db_slugs=None) -> tuple[dict, dict, dict]:
    allowed = {str(x).lower() for x in db_slugs} if db_slugs else None
    by_key: dict[str, list[dict]] = {}
    by_upc: dict[str, list[dict]] = {}
    by_plu: dict[str, list[dict]] = {}
    for row in (catalog or {}).get("rows", []):
        if allowed is not None and str(row.get("source_slug", "")).lower() not in allowed:
            continue
        upc = str(row.get("upc") or "").strip()
        key = row.get("canonical_key") or _canonical(upc)
        if key:
            by_key.setdefault(key, []).append(row)
        if upc:
            by_upc.setdefault(upc, []).append(row)
        if nz.is_zero_padded_plu(upc):
            title_text = nz.clean_text(row.get("title") or row.get("description") or "")
            status_text = nz.clean_text(row.get("lookup_status") or "").lower()
            if not title_text or status_text == "not_found":
                for plu_key in nz.plu_crosscheck_plu_keys(upc):
                    by_plu.setdefault(plu_key, []).append(row)
    return by_key, by_upc, by_plu


def _pick_local(code: str, by_key: dict, by_upc: dict,
                by_plu: dict | None = None) -> dict | None:
    key = _canonical(code)
    candidates = list(by_key.get(key) or [])
    if not candidates:
        raw = str(code or "").strip().lstrip("'").strip()
        candidates = list(by_upc.get(raw) or [])
    if not candidates and by_plu and str(key).startswith("PLU:"):
        cross_matches = by_plu.get(key) or []
        if cross_matches and len({str(r.get("upc") or "") for r in cross_matches}) <= 1:
            candidates = list(cross_matches)
    if not candidates:
        return None
    return max(candidates, key=lambda r: (
        1 if _float(r.get("qty", r.get("quantity_on_hand"))) > 0 else 0,
        # Prefer the proper aisle database over a stale Default duplicate so
        # movement updates the sorted product and Default stays a staging area.
        1 if str(r.get("source_slug") or "").lower() != "default" else 0,
        1 if r.get("title") else 0,
        _float(r.get("qty", r.get("quantity_on_hand"))),
    ))


def _split_for_target(target: int, old_back: int = 0) -> tuple[int, int]:
    """Return ``(shelf, back)`` for a target total, allowing negative totals.

    A negative total means the movement reported more units leaving than the
    database had on hand.  Expose that as negative shelf stock with zero back
    stock so ``shelf + back == quantity_on_hand`` still holds.
    """
    total = int(target)
    if total < 0:
        return total, 0
    back = min(max(0, int(old_back or 0)), total)
    return total - back, back


def _row_stock(row: dict) -> tuple[int, int, int]:
    total = int(round(_float(row.get("quantity_on_hand", row.get("qty")))))
    has_split = "shelf_stock" in row and "back_stock" in row
    if has_split and total >= 0:
        back = max(0, int(round(_float(row.get("back_stock")))))
        shelf = max(0, int(round(_float(row.get("shelf_stock")))))
        if shelf + back != total:
            shelf, back = _split_for_target(total, back)
    else:
        shelf, back = _split_for_target(total, 0)
    return total, shelf, back


def _spoilage_splits(spoilage_path: str | None) -> dict[str, tuple[int, int]]:
    """Shelf/backstock remaining totals per UPC from tracked spoilage lots.

    Daily movement treats the Spoilage Tracker shelf/back split as current
    when it agrees with the inventory total (Back-stocker moves stock between
    shelf/backstock without changing totals), so sold units always come off
    shelf stock first and then backstock.
    """
    if not spoilage_path or not os.path.isfile(str(spoilage_path)):
        return {}
    try:
        conn = sqlite3.connect(f"file:{os.path.abspath(str(spoilage_path))}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}
    try:
        cols = _table_columns(conn, "expirations")
        if not {"upc", "quantity"} <= cols:
            return {}
        fields = ["upc", "quantity"]
        for extra in ("thrown_away", "location", "entry_mode", "deleted"):
            if extra in cols:
                fields.append(extra)
        where = " WHERE COALESCE(deleted, 0) = 0" if "deleted" in cols else ""
        names = fields
        splits: dict[str, list[int]] = {}
        for raw in conn.execute(f"SELECT {', '.join(fields)} FROM expirations{where}").fetchall():
            row = dict(zip(names, raw))
            if "entry_mode" in cols and _norm_entry_mode(row.get("entry_mode")) == "spoilage":
                continue
            qty = int(_float(row.get("quantity")))
            thrown = int(_float(row.get("thrown_away"))) if "thrown_away" in cols else 0
            rem = max(0, qty - thrown)
            upc = str(row.get("upc") or "").strip()
            if not upc:
                continue
            entry = splits.setdefault(upc, [0, 0])
            loc = _norm_location(row.get("location")) if "location" in cols else "backstock"
            entry[0 if loc == "shelf" else 1] += rem
        return {k: (v[0], v[1]) for k, v in splits.items()}
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def top_daily_movement_products(entries: list[dict], rows: list[dict],
                                limit: int = 10) -> list[dict]:
    """Top N products by Qty Sold for the movement-preview breakdown."""
    by_code = {}
    for row in rows or []:
        code = str(row.get("item_code") or row.get("code") or "").strip().lstrip("'").strip()
        if code:
            by_code.setdefault(code, row)
    ranked = sorted(
        entries,
        key=lambda e: (
            -float(e.get("qty_sold") or 0),
            -float(e.get("qty_spoiled") or 0),
            str(e.get("code") or ""),
        ),
    )
    out = []
    for index, entry in enumerate(ranked[:max(0, int(limit))], 1):
        row = by_code.get(str(entry.get("code") or ""), {}) or {}
        local = entry.get("local") or {}
        out.append({
            "rank": index,
            "code": entry.get("code") or "",
            "description": entry.get("description") or row.get("description") or "",
            "brand": row.get("brand") or "",
            "qty_sold": float(entry.get("qty_sold") or 0),
            "sold_units": int(entry.get("sold_units") or 0),
            "qty_sold_on_sale": _float(row.get("qty_sold_on_sale")),
            "qty_spoiled": float(entry.get("qty_spoiled") or 0),
            "spoiled_units": int(entry.get("spoiled_units") or 0),
            "total_srp": _float(row.get("total_srp")),
            "total_cogs": _float(row.get("total_cogs")),
            "status": entry.get("status") or "",
            "matched": bool(entry.get("status") != "not_found"),
            "local_db": local.get("db") or "",
            "current_qty": entry.get("current_qty"),
            "target_qty": entry.get("target_qty"),
            "negative": (entry.get("target_qty") is not None
                         and int(entry.get("target_qty")) < 0),
            "units": float(entry.get("qty_sold") or 0),
            "secondary": _float(row.get("qty_sold_on_sale")),
            "tertiary": float(entry.get("qty_spoiled") or 0),
            "amount": _float(row.get("total_srp")),
            "db": local.get("db") or "",
            "stock": entry.get("target_qty"),
        })
    return out


def top_daily_products_from_parsed(rows: list[dict], limit: int = 10) -> list[dict]:
    """Report-only top N (for the generic import preview before matching)."""
    entries = []
    for row in rows or []:
        code = str(row.get("item_code") or row.get("code") or "").strip().lstrip("'").strip()
        if not code:
            continue
        entries.append({
            "code": code,
            "description": row.get("description") or "",
            "qty_sold": _float(row.get("qty_sold")),
            "qty_spoiled": _float(row.get("qty_spoiled")),
            "sold_units": round_units(row.get("qty_sold")),
            "spoiled_units": round_units(row.get("qty_spoiled")),
            "status": "report",
            "local": None,
        })
    return top_daily_movement_products(entries, rows, limit)


def build_daily_movement_preview(store, catalog: dict, db_slugs=None,
                                 period_end: str | None = None,
                                 spoilage_path: str | None = None,
                                 add_new_default: bool = True,
                                 catalog_all: dict | None = None) -> dict:
    """Match a staged daily movement report against local inventory rows.

    ``catalog`` may be filtered to the matching scope, but ``catalog_all``
    should be the complete local catalog (all databases) when a scope is in
    use: any UPC absent from every database is a candidate for Default, while
    a code that lives only in an out-of-scope aisle must not be duplicated.
    """
    report = store.daily_movement_report(period_end)
    if not report:
        raise ValueError(
            "No daily movement report staged. Import a CoPOS Option 3.21 report first.")
    period_start = str(report.get("period_start") or "")
    period_end = str(report.get("period_end") or "")
    by_key, by_upc, by_plu = _local_index(catalog, db_slugs)
    applied = store.applied_daily_movement(period_start, period_end)
    spoilage_splits = _spoilage_splits(spoilage_path)
    rows = report.get("rows") or []
    entries: list[dict] = []
    totals = {
        "rows": 0, "matched": 0, "not_found": 0, "updates": 0,
        "unchanged": 0, "qty_sold": 0.0, "qty_spoiled": 0.0,
        "matched_qty_sold": 0.0, "matched_qty_spoiled": 0.0,
        "stock_sales_units": 0, "stock_spoiled_units": 0,
        "stock_units_before": 0, "stock_units_after": 0,
        "negative_rows": 0, "negative_units": 0, "default_new": 0,
    }
    markers: dict[str, dict] = {}
    unmatched_rows: list[dict] = []
    for row in rows:
        code = str(row.get("item_code") or row.get("code") or "").strip().lstrip("'").strip()
        if not code:
            continue
        totals["rows"] += 1
        sold_raw = _float(row.get("qty_sold"))
        spoiled_raw = _float(row.get("qty_spoiled"))
        sold_units = round_units(sold_raw)
        spoiled_units = round_units(spoiled_raw)
        totals["qty_sold"] += sold_raw
        totals["qty_spoiled"] += spoiled_raw
        local = _pick_local(code, by_key, by_upc, by_plu)
        if not local:
            totals["not_found"] += 1
            unmatched_rows.append(row)
            entries.append({
                "status": "not_found", "code": code,
                "canonical_key": _canonical(code),
                "description": row.get("description") or "",
                "qty_sold": sold_raw, "qty_spoiled": spoiled_raw,
                "sold_units": sold_units, "spoiled_units": spoiled_units,
                "local": None, "default_new": False,
            })
        else:
            upc = str(local.get("upc") or code)
            path = os.path.abspath(str(local.get("source_file") or ""))
            prior = applied.get((path, upc)) or {}
            prior_sold = round_units(prior.get("qty_sold_applied", 0))
            prior_spoiled = round_units(prior.get("qty_spoiled_applied", 0))
            delta_sold = sold_units - prior_sold
            delta_spoiled = spoiled_units - prior_spoiled
            total, shelf, back = _row_stock(local)
            sp = spoilage_splits.get(upc)
            if sp is not None and sp[0] + sp[1] == total and total >= 0:
                shelf, back = sp
            target = total - delta_sold - delta_spoiled
            new_shelf, new_back = _split_for_target(target, back)
            changed = (delta_sold != 0 or delta_spoiled != 0)
            totals["matched"] += 1
            totals["matched_qty_sold"] += sold_raw
            totals["matched_qty_spoiled"] += spoiled_raw
            totals["stock_units_before"] += total
            totals["stock_units_after"] += target
            if target < 0:
                totals["negative_rows"] += 1
                totals["negative_units"] += target
            if changed:
                totals["updates"] += 1
                totals["stock_sales_units"] += delta_sold
                totals["stock_spoiled_units"] += delta_spoiled
            else:
                totals["unchanged"] += 1
            entries.append({
                "status": "update" if changed else "unchanged",
                "code": code, "canonical_key": _canonical(code),
                "description": row.get("description") or "",
                "qty_sold": sold_raw, "qty_spoiled": spoiled_raw,
                "sold_units": sold_units, "spoiled_units": spoiled_units,
                "prior_sold_units": prior_sold, "prior_spoiled_units": prior_spoiled,
                "delta_sold_units": delta_sold, "delta_spoiled_units": delta_spoiled,
                "current_qty": total, "current_shelf": shelf, "current_back": back,
                "target_qty": target, "target_shelf": new_shelf,
                "target_back": new_back, "delta_qty": target - total,
                "upc": upc,
                "local": {
                    "upc": upc, "db": local.get("source_db") or local.get("source_slug") or "",
                    "db_slug": local.get("source_slug") or "",
                    "file": path, "title": local.get("title") or "",
                    "source_db": local.get("source_db") or local.get("source_slug") or "",
                },
                "target_path": path,
            })
        # Daily spoilage marker covers every numeric item code (including
        # unmatched deli/service items that are not in the aisle catalog).
        raw_digits = code.lstrip("0") or "0"
        if code.isdigit() and spoiled_units > 0:
            m = markers.setdefault(code, {
                "upc": code, "description": row.get("description") or "",
                "spoiled_units": 0, "source_db": "",
            })
            m["spoiled_units"] += spoiled_units
            if local and not m["source_db"]:
                m["source_db"] = local.get("source_db") or local.get("source_slug") or ""
    default_new_items: list[dict] = []
    if add_new_default and unmatched_rows:
        all_catalog = catalog_all or catalog
        default_new_items = mvd.build_new_items(
            unmatched_rows, mvd.catalog_existing_keys(all_catalog),
            source="daily_movement")
        new_keys = {mvd.code_key(it.get("upc")) for it in default_new_items}
        default_marker_keys = set(new_keys)
        default_marker_upcs = {
            str(it.get("upc") or "").strip().lstrip("'").strip()
            for it in default_new_items if str(it.get("upc") or "").strip()
        }
        for marker in markers.values():
            if str(marker.get("source_db") or "").strip():
                continue
            marker_upc = str(marker.get("upc") or "").strip().lstrip("'").strip()
            if marker_upc in default_marker_upcs or mvd.code_key(marker_upc) in default_marker_keys:
                marker["source_db"] = "Default"
        for entry in entries:
            if entry.get("status") == "not_found":
                entry["default_new"] = (
                    mvd.code_key(entry.get("code")) in new_keys)
        totals["default_new"] = len(default_new_items)
    spoilage_exists = bool(spoilage_path and os.path.isfile(str(spoilage_path)))
    return {
        "period_start": period_start, "period_end": period_end,
        "metadata": report.get("metadata") or {},
        "report_totals": report.get("totals") or {},
        "entries": entries, "markers": list(markers.values()),
        "default_new_items": default_new_items,
        "top_products": top_daily_movement_products(entries, rows, 10),
        "totals": totals,
        "spoilage_path": os.path.abspath(str(spoilage_path)) if spoilage_path else "",
        "spoilage_available": spoilage_exists,
        "source_file": report.get("source_file") or "",
        "staged_at": report.get("imported_at") or "",
    }


# ---------------------------------------------------------------------------
# Local inventory write
# ---------------------------------------------------------------------------
def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _write_inventory(preview: dict, actor: str = "copos-bridge daily movement",
                     spoilage_splits: dict[str, tuple[int, int]] | None = None) -> dict:
    ts = _now_iso()
    conns: dict[str, sqlite3.Connection] = {}
    changed_by_upc: dict[str, dict] = {}
    items: list[dict] = []
    updated = skipped = 0
    try:
        for entry in preview.get("entries") or []:
            if entry.get("status") != "update" or not entry.get("local"):
                continue
            path = os.path.abspath(str((entry.get("local") or {}).get("file") or ""))
            if not path or not os.path.isfile(path):
                skipped += 1
                continue
            if path not in conns:
                conns[path] = sqlite3.connect(path)
            conn = conns[path]
            cols = _table_columns(conn, "products")
            item_cols = _table_columns(conn, "items")
            upc = str(entry["upc"])
            delta_sold = int(entry.get("delta_sold_units") or 0)
            delta_spoiled = int(entry.get("delta_spoiled_units") or 0)
            if cols and "upc" in cols:
                row = conn.execute(
                    "SELECT * FROM products WHERE upc = ?", (upc,)).fetchone()
                if row is None:
                    skipped += 1
                    continue
                names = [d[0] for d in conn.execute(
                    "SELECT * FROM products LIMIT 0").description]
                data = dict(zip(names, row))
                old_total = int(round(_float(data.get("quantity_on_hand"))))
                old_back = max(0, int(round(_float(data.get("back_stock")))))
                if "back_stock" not in cols or "shelf_stock" not in cols:
                    old_back = 0
                sp = (spoilage_splits or {}).get(upc)
                if sp is not None and sp[0] + sp[1] == old_total and old_total >= 0:
                    old_back = sp[1]
                new_total = old_total - delta_sold - delta_spoiled
                new_shelf, new_back = _split_for_target(new_total, old_back)
                sets, vals = [], []
                if "quantity_on_hand" in cols:
                    sets.append("quantity_on_hand=?"); vals.append(new_total)
                if "shelf_stock" in cols:
                    sets.append("shelf_stock=?"); vals.append(new_shelf)
                if "back_stock" in cols:
                    sets.append("back_stock=?"); vals.append(new_back)
                if "updated_at" in cols:
                    sets.append("updated_at=?"); vals.append(ts)
                if "updated_by" in cols:
                    sets.append("updated_by=?"); vals.append(actor)
                if sets:
                    conn.execute(
                        f"UPDATE products SET {', '.join(sets)} WHERE upc=?",
                        [*vals, upc])
                updated += 1
                changed_by_upc[upc] = {
                    "upc": upc, "db": entry["local"].get("db", ""),
                    "source_db": entry["local"].get("db", ""),
                    "file": path, "old_qty": old_total, "new_qty": new_total,
                    "shelf": new_shelf, "backstock": new_back,
                    "delta_sold": delta_sold, "delta_spoiled": delta_spoiled,
                    "code": entry.get("code"), "description": entry.get("description", ""),
                }
                items.append(changed_by_upc[upc])
                continue
            if item_cols and "code" in item_cols:
                qty_col = "qty_on_hand" if "qty_on_hand" in item_cols else None
                if not qty_col:
                    skipped += 1
                    continue
                row = conn.execute(
                    f"SELECT {qty_col} FROM items WHERE code=?", (upc,)).fetchone()
                if row is None:
                    skipped += 1
                    continue
                old_total = int(round(_float(row[0])))
                new_total = old_total - delta_sold - delta_spoiled
                sets, vals = [f"{qty_col}=?"], [new_total]
                if "updated_at" in item_cols:
                    sets.append("updated_at=?"); vals.append(ts)
                conn.execute(f"UPDATE items SET {', '.join(sets)} WHERE code=?", vals + [upc])
                updated += 1
                changed_by_upc[upc] = {
                    "upc": upc, "db": entry["local"].get("db", ""),
                    "source_db": entry["local"].get("db", ""),
                    "file": path, "old_qty": old_total, "new_qty": new_total,
                    "shelf": new_total, "backstock": 0,
                    "delta_sold": delta_sold, "delta_spoiled": delta_spoiled,
                    "code": entry.get("code"), "description": entry.get("description", ""),
                }
                items.append(changed_by_upc[upc])
                continue
            skipped += 1
        for conn in conns.values():
            conn.commit()
    finally:
        for conn in conns.values():
            conn.close()
    return {"updated": updated, "skipped": skipped, "items": items,
            "by_upc": changed_by_upc}


# ---------------------------------------------------------------------------
# Local Spoilage Tracker write
# ---------------------------------------------------------------------------
_REQUIRED_ALTERS = (
    ("location", "TEXT NOT NULL DEFAULT 'backstock'"),
    ("entry_mode", "TEXT NOT NULL DEFAULT 'delivery'"),
    ("thrown_away", "INTEGER NOT NULL DEFAULT 0"),
    ("note", "TEXT NOT NULL DEFAULT ''"),
    ("client_key", "TEXT"),
    ("recorded_at", "TEXT NOT NULL DEFAULT ''"),
    ("updated_at", "TEXT NOT NULL DEFAULT ''"),
)


def _ensure_spoilage_schema(conn: sqlite3.Connection) -> set[str]:
    cols = _table_columns(conn, "expirations")
    if not cols:
        raise ValueError("Spoilage database has no expirations table.")
    if not {"upc", "expiration_date", "quantity"} <= cols:
        raise ValueError("Spoilage database schema is missing upc/expiration_date/quantity.")
    for name, decl in _REQUIRED_ALTERS:
        if name not in cols:
            conn.execute(f"ALTER TABLE expirations ADD COLUMN {name} {decl}")
            cols.add(name)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS meta (
               key TEXT PRIMARY KEY, value TEXT)""")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS sync_deleted (
               client_key TEXT PRIMARY KEY, cloud_id INTEGER, deleted_at TEXT NOT NULL)""")
    return _table_columns(conn, "expirations")


def _spoilage_tombstone(conn, row: dict, deleted_cols: set[str], now: str) -> None:
    key = str(row.get("client_key") or "").strip()
    if not key:
        return
    try:
        scols = _table_columns(conn, "sync_deleted")
        if scols:
            cloud_id = row.get("cloud_id") if "cloud_id" in row else None
            if "cloud_id" in scols:
                conn.execute(
                    "INSERT OR REPLACE INTO sync_deleted(client_key, cloud_id, deleted_at) VALUES(?,?,?)",
                    (key, cloud_id, now))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO sync_deleted(client_key, deleted_at) VALUES(?,?)",
                    (key, now))
    except sqlite3.Error:
        pass


def _spoilage_mark_dirty(conn: sqlite3.Connection) -> None:
    try:
        cols = _table_columns(conn, "meta")
        if not cols:
            return
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('dirty','1') "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        row = conn.execute("SELECT value FROM meta WHERE key='revision'").fetchone()
        try:
            rev = int(row[0]) if row else 0
        except (TypeError, ValueError):
            rev = 0
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('revision',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(rev + 1),))
    except sqlite3.Error:
        pass


def _is_active(row: dict, cols: set[str]) -> bool:
    if "deleted" in cols and int(row.get("deleted") or 0):
        return False
    return True


def _spoilage_stock_rows(conn, upc: str, cols: set[str]) -> list[dict]:
    active = " AND COALESCE(deleted, 0) = 0" if "deleted" in cols else ""
    mode_expr = "COALESCE(entry_mode, '')" if "entry_mode" in cols else "''"
    rows = conn.execute(
        f"SELECT * FROM expirations WHERE upc = ?{active} "
        f"AND {mode_expr} != 'spoilage' ORDER BY expiration_date ASC, id ASC",
        (upc,)).fetchall()
    names = [d[0] for d in conn.execute("SELECT * FROM expirations LIMIT 0").description]
    return [dict(zip(names, r)) for r in rows]


def _reconcile_spoilage_stock(conn, upc: str, shelf_target: int, back_target: int,
                              source_db: str, cols: set[str], now: str) -> dict:
    rows = _spoilage_stock_rows(conn, upc, cols)
    had_rows = bool(rows)
    if not had_rows:
        return {"changed": False, "had_rows": False, "created": 0, "updated": 0,
                "deleted": 0}
    targets = {"shelf": max(0, int(shelf_target)),
               "backstock": max(0, int(back_target))}
    changed = created = updated = deleted = 0
    for loc in ("shelf", "backstock"):
        loc_rows = [r for r in rows
                    if (_norm_location(r.get("location"))
                        if "location" in cols else "backstock") == loc]
        loc_rows.sort(key=lambda r: (str(r.get("expiration_date") or ""), int(r.get("id") or 0)))
        current = sum(max(0, int(r.get("quantity") or 0) - int(r.get("thrown_away") or 0))
                      for r in loc_rows)
        target = targets[loc]
        if current > target:
            delta = current - target
            for row in loc_rows:
                if delta <= 0:
                    break
                qty = int(row.get("quantity") or 0)
                thrown = int(row.get("thrown_away") or 0)
                rem = max(0, qty - thrown)
                take = min(rem, delta)
                if take <= 0:
                    continue
                delta -= take
                new_rem = rem - take
                if new_rem <= 0:
                    _spoilage_tombstone(conn, row, cols, now)
                    conn.execute("DELETE FROM expirations WHERE id = ?",
                                 (int(row.get("id") or 0),))
                    deleted += 1
                else:
                    conn.execute(
                        "UPDATE expirations SET quantity = ?, updated_at = ? WHERE id = ?",
                        (thrown + new_rem, now, int(row.get("id") or 0)))
                    updated += 1
                changed = True
        elif current < target:
            delta = target - current
            if loc_rows:
                pivot = loc_rows[-1]
                qty = int(pivot.get("quantity") or 0)
                conn.execute(
                    "UPDATE expirations SET quantity = ?, updated_at = ? WHERE id = ?",
                    (qty + delta, now, int(pivot.get("id") or 0)))
                updated += 1
            else:
                donor_rows = sorted(rows, key=lambda r: (
                    str(r.get("expiration_date") or ""), int(r.get("id") or 0)), reverse=True)
                donor = donor_rows[0] if donor_rows else None
                exp = str(donor.get("expiration_date") or "") if donor else UNKNOWN_EXPIRY_DATE
                note = (str(donor.get("note") or "") if donor
                        else "CoPOS daily movement correction — verify expiration date")
                src = (str(donor.get("source_db") or "") if donor
                       else str(source_db or "").strip())
                stamp = now
                conn.execute(
                    """INSERT INTO expirations
                       (upc, expiration_date, quantity, source_db, location,
                        entry_mode, thrown_away, note, client_key, recorded_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, 'inventory', 0, ?, ?, ?, ?)""",
                    (upc, exp or UNKNOWN_EXPIRY_DATE, delta, src, loc, note,
                     f"desk-{uuid.uuid4().hex}", stamp, stamp))
                created += 1
            changed = True
    return {"changed": changed, "had_rows": True, "created": created,
            "updated": updated, "deleted": deleted}


def _spoilage_marker_changes_needed(preview: dict, spoilage_path: str) -> bool:
    """True when this preview would add/update/remove a daily spoilage marker."""
    if not spoilage_path or not os.path.isfile(str(spoilage_path)):
        return False
    period_start = str(preview.get("period_start") or "")
    period_end = str(preview.get("period_end") or "")
    desired = {str(m["upc"]): m for m in (preview.get("markers") or [])
               if int(m.get("spoiled_units") or 0) > 0}
    try:
        conn = sqlite3.connect(f"file:{spoilage_path}?mode=ro", uri=True)
    except sqlite3.Error:
        return bool(desired)
    try:
        cols = _table_columns(conn, "expirations")
        if not cols:
            return bool(desired)
        for upc, marker in desired.items():
            key = marker_key(period_start, period_end, upc)
            row = conn.execute(
                "SELECT * FROM expirations WHERE client_key = ?", (key,)).fetchone()
            qty = int(marker.get("spoiled_units") or 0)
            note = _spoilage_marker_note(
                period_start, period_end, str(marker.get("description") or "")).replace(
                    "{qty}", str(qty))
            source = str(marker.get("source_db") or "").strip()
            if row is None:
                return True
            names = [d[0] for d in conn.execute(
                "SELECT * FROM expirations LIMIT 0").description]
            ex = dict(zip(names, row))
            if (int(ex.get("quantity") or 0) != qty
                    or int(ex.get("thrown_away") or 0) != qty
                    or _norm_entry_mode(ex.get("entry_mode")) != "spoilage"
                    or int(ex.get("deleted") or 0)):
                return True
            if source and str(ex.get("source_db") or "") != source:
                return True
            if str(ex.get("note") or "") != note:
                return True
        active = " AND COALESCE(deleted, 0) = 0" if "deleted" in cols else ""
        stale = conn.execute(
            "SELECT upc, client_key FROM expirations WHERE client_key LIKE ?"
            + active + " AND COALESCE(entry_mode, 'delivery') = 'spoilage'",
            (_marker_prefix(period_start, period_end) + "%",)).fetchall()
        for upc, _key in stale:
            if str(upc) not in desired:
                return True
        return False
    except sqlite3.Error:
        return True
    finally:
        conn.close()


def _spoilage_marker_note(period_start: str, period_end: str, description: str) -> str:
    span = period_start if period_start == period_end else f"{period_start} → {period_end}"
    text = f"CoPOS daily movement spoilage · {span} · Qty Spoiled (thrown away): {{qty}}"
    if description:
        text += f" · {description}"
    return text[:1000]


def _write_spoilage(preview: dict, spoilage_path: str, stock_by_upc: dict | None = None) -> dict:
    if not spoilage_path or not os.path.isfile(str(spoilage_path)):
        return {"ok": False, "error": f"spoilage database not found at {spoilage_path}",
                "changed": False, "markers": 0, "reconciled": 0}
    period_start = str(preview.get("period_start") or "")
    period_end = str(preview.get("period_end") or "")
    now = _now_iso()
    conn = sqlite3.connect(str(spoilage_path))
    try:
        cols = _ensure_spoilage_schema(conn)
        stock_by_upc = stock_by_upc or {}
        reconciled = 0
        marker_changes = 0
        # 1) Align pre-existing tracked stock lots to the new inventory counts.
        for entry in preview.get("entries") or []:
            if entry.get("status") != "update":
                continue
            upc = str(entry.get("upc") or "")
            after = stock_by_upc.get(upc)
            if not upc or not after:
                continue
            res = _reconcile_spoilage_stock(
                conn, upc, int(after.get("shelf") or 0), int(after.get("backstock") or 0),
                str(after.get("source_db") or ""), cols, now)
            if res.get("changed"):
                reconciled += 1
        # 2) Upsert one informational thrown-away marker per UPC + period.
        desired_markers = {str(m["upc"]): m for m in (preview.get("markers") or [])}
        for upc, marker in desired_markers.items():
            qty = max(0, int(marker.get("spoiled_units") or 0))
            if qty <= 0:
                continue
            key = marker_key(period_start, period_end, upc)
            existing = conn.execute(
                "SELECT * FROM expirations WHERE client_key = ?", (key,)).fetchone()
            note = _spoilage_marker_note(
                period_start, period_end, str(marker.get("description") or ""))
            note = note.replace("{qty}", str(qty))
            source = str(marker.get("source_db") or "").strip()
            if existing is not None:
                names = [d[0] for d in conn.execute(
                    "SELECT * FROM expirations LIMIT 0").description]
                ex = dict(zip(names, existing))
                before = (int(ex.get("quantity") or 0), int(ex.get("thrown_away") or 0),
                          str(ex.get("note") or ""), str(ex.get("source_db") or ""),
                          str(ex.get("entry_mode") or ""), int(ex.get("deleted") or 0))
                after = (qty, qty, note, source or str(ex.get("source_db") or ""),
                         "spoilage", 0)
                if before != after:
                    sets = ["quantity=?", "thrown_away=?", "note=?", "source_db=?",
                            "entry_mode=?", "updated_at=?"]
                    vals = [qty, qty, note, source or str(ex.get("source_db") or ""),
                            "spoilage", now]
                    if "deleted" in cols:
                        sets.append("deleted=0")
                    conn.execute(
                        f"UPDATE expirations SET {', '.join(sets)} WHERE id=?",
                        vals + [int(ex.get("id") or 0)])
                    marker_changes += 1
            else:
                if "deleted" in cols:
                    conn.execute(
                        """INSERT INTO expirations
                           (upc, expiration_date, quantity, source_db, location,
                            entry_mode, thrown_away, note, client_key, recorded_at,
                            updated_at, deleted)
                           VALUES (?, ?, ?, ?, 'shelf', 'spoilage', ?, ?, ?, ?, ?, 0)""",
                        (upc, period_end, qty, source, qty, note, key, now, now))
                else:
                    conn.execute(
                        """INSERT INTO expirations
                           (upc, expiration_date, quantity, source_db, location,
                            entry_mode, thrown_away, note, client_key, recorded_at,
                            updated_at)
                           VALUES (?, ?, ?, ?, 'shelf', 'spoilage', ?, ?, ?, ?, ?)""",
                        (upc, period_end, qty, source, qty, note, key, now, now))
                marker_changes += 1
        # 3) Remove stale markers for this period whose UPC no longer has spoilage.
        prefix = _marker_prefix(period_start, period_end)
        active = " AND COALESCE(deleted, 0) = 0" if "deleted" in cols else ""
        stale = conn.execute(
            f"SELECT * FROM expirations WHERE client_key LIKE ?{active} "
            "AND COALESCE(entry_mode, '') = 'spoilage'",
            (prefix + "%",)).fetchall()
        names = [d[0] for d in conn.execute(
            "SELECT * FROM expirations LIMIT 0").description]
        for raw in stale:
            row = dict(zip(names, raw))
            upc = str(row.get("upc") or "")
            if upc in desired_markers and int(desired_markers[upc].get("spoiled_units") or 0) > 0:
                continue
            _spoilage_tombstone(conn, row, cols, now)
            conn.execute("DELETE FROM expirations WHERE id=?", (int(row.get("id") or 0),))
            marker_changes += 1
        changed = bool(reconciled or marker_changes)
        if changed:
            _spoilage_mark_dirty(conn)
        conn.commit()
        return {"ok": True, "changed": changed, "reconciled": reconciled,
                "markers": marker_changes,
                "marker_count": sum(1 for m in desired_markers.values()
                                    if int(m.get("spoiled_units") or 0) > 0)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------
def apply_daily_movement(preview: dict, store, barcode_dir: str,
                         spoilage_path: str | None = None,
                         source_files: list[str] | None = None,
                         actor: str = "copos-bridge") -> dict:
    """Apply a previewed daily movement report (backed up + idempotent)."""
    period_start = str(preview.get("period_start") or "")
    period_end = str(preview.get("period_end") or "")
    if not period_start or not period_end:
        raise ValueError("Daily movement preview has no report period.")
    entries = preview.get("entries") or []
    matched_entries = [e for e in entries if e.get("local") and e.get("upc")]
    updates = [e for e in entries if e.get("status") == "update" and e.get("local")]
    markers = preview.get("markers") or []
    spoilage_path = (str(spoilage_path) if spoilage_path else "") or str(
        preview.get("spoilage_path") or "")
    spoilage_exists = bool(spoilage_path and os.path.isfile(spoilage_path))
    if markers and not spoilage_exists:
        # Spoilage markers are part of the movement feed; refuse a partial
        # apply that silently drops Qty Spoiled.
        raise ValueError(
            f"Spoilage database not found at {spoilage_path or '(default)'} — "
            "set --spoilage-db or SPOILAGE_STORE before applying daily movement.")
    touched_inv = sorted({str(e["local"].get("file") or "") for e in updates
                          if e.get("local") and e["local"].get("file")})
    markers_need_change = _spoilage_marker_changes_needed(preview, spoilage_path)
    default_items = preview.get("default_new_items") or []
    default_path = (mvd.default_database_path(barcode_dir)
                    if default_items else "")
    pending_default = (mvd.filter_pending_items(default_items, barcode_dir)
                       if default_items else [])
    needs_apply = bool(updates or markers_need_change or pending_default)
    backup_record = None
    backup_dir = ""
    if needs_apply:
        ledger_target = os.path.abspath(str(barcode_dir or "."))
        ledger = backups_mod.BackupLedger(ledger_target)
        paths = [os.path.abspath(p) for p in touched_inv if os.path.isfile(p)]
        if default_path and pending_default:
            # Keep existed:false metadata when Default is created by this run.
            paths.append(os.path.abspath(default_path))
        if spoilage_exists:
            paths.append(os.path.abspath(spoilage_path))
        backup_record = ledger.create(
            "import-daily-movement", ledger_target, paths,
            source_files=list(source_files or []),
            metadata={"period_start": period_start, "period_end": period_end,
                      "source_file": preview.get("source_file") or ""},
            summary={"updates": len(updates), "markers": len(markers),
                     "default_new": len(pending_default)},
        )
        backup_dir = backup_record["backup_dir"]
    default_res = mvd.apply_new_items(pending_default, barcode_dir, actor=actor)
    if pending_default and default_path and not default_res.get("added"):
        default_res = dict(default_res)
    spoilage_splits = _spoilage_splits(spoilage_path) if spoilage_exists else {}
    inventory = _write_inventory(preview, actor=actor, spoilage_splits=spoilage_splits) if updates else {
        "updated": 0, "skipped": 0, "items": [], "by_upc": {}}
    spoilage = {"ok": True, "changed": False, "reconciled": 0, "markers": 0}
    if spoilage_exists:
        spoilage = _write_spoilage(preview, spoilage_path, inventory.get("by_upc") or {})
        if spoilage.get("error"):
            raise RuntimeError(spoilage["error"])
    # Record absolute applied totals for every matched row so re-import of the
    # same report period computes the remaining delta (idempotent).  Newly
    # added Default rows get their period totals recorded too, so the very
    # next preview matches them at 0 stock instead of re-subtracting this
    # report's sales.
    applied_rows = []
    for e in matched_entries:
        applied_rows.append({
            "target_path": str(e.get("target_path") or ""),
            "upc": str(e.get("upc") or ""),
            "qty_sold_applied": int(e.get("sold_units") or 0),
            "qty_spoiled_applied": int(e.get("spoiled_units") or 0),
        })
    added_upcs = list(default_res.get("added_upcs") or [])
    added_keys = {mvd.code_key(upc) for upc in added_upcs}
    if added_keys and default_path:
        for e in entries:
            if e.get("status") != "not_found":
                continue
            if mvd.code_key(e.get("code")) not in added_keys:
                continue
            applied_rows.append({
                "target_path": os.path.abspath(default_path),
                "upc": mvd.clean_upc(e.get("code")),
                "qty_sold_applied": int(e.get("sold_units") or 0),
                "qty_spoiled_applied": int(e.get("spoiled_units") or 0),
            })
    recorded = store.record_daily_movement_applied(period_start, period_end, applied_rows) if applied_rows else 0
    summary = {
        "ok": True, "period_start": period_start, "period_end": period_end,
        "rows": int((preview.get("totals") or {}).get("rows") or len(entries)),
        "matched": int((preview.get("totals") or {}).get("matched") or len(matched_entries)),
        "not_found": int((preview.get("totals") or {}).get("not_found") or 0),
        "default_new": len(default_items),
        "default_added": int(default_res.get("added") or 0),
        "default_skipped": int(default_res.get("skipped") or 0),
        "default_db": default_res.get("default_db") or "",
        "default_items": default_res.get("added_upcs") or [],
        "updated": int(inventory.get("updated") or 0),
        "unchanged": int((preview.get("totals") or {}).get("unchanged") or 0),
        "stock_sales_units": int((preview.get("totals") or {}).get("stock_sales_units") or 0),
        "stock_spoiled_units": int((preview.get("totals") or {}).get("stock_spoiled_units") or 0),
        "spoilage_reconciled": int(spoilage.get("reconciled") or 0),
        "spoilage_markers": int(spoilage.get("markers") or 0),
        "spoilage_marker_count": int(spoilage.get("marker_count") or len([
            m for m in markers if int(m.get("spoiled_units") or 0) > 0])),
        "negative": len([i for i in (inventory.get("items") or [])
                         if int(i.get("new_qty") or 0) < 0]),
        "negative_items": [
            {"upc": i.get("upc") or "", "code": i.get("code") or "",
             "db": i.get("db") or "", "new_qty": i.get("new_qty"),
             "old_qty": i.get("old_qty"), "description": i.get("description") or ""}
            for i in (inventory.get("items") or [])
            if int(i.get("new_qty") or 0) < 0
        ],
        "applied_recorded": recorded,
        "backup_dir": backup_dir,
        "backup_id": (backup_record or {}).get("id", ""),
        "items": inventory.get("items") or [],
        "markers": markers,
        "source_files": list(source_files or []),
    }
    if backup_record is not None:
        backups_mod.BackupLedger(os.path.abspath(str(barcode_dir or "."))).finalize(
            backup_record["id"],
            summary={"updated": summary["updated"],
                     "default_added": summary.get("default_added", 0),
                     "spoilage_markers": summary["spoilage_markers"],
                     "period_start": period_start, "period_end": period_end},
            status="applied")
    try:
        store.audit("import", "apply-daily-movement", period_start,
                    json.dumps({k: v for k, v in summary.items()
                                if k not in ("items", "markers")}, sort_keys=True))
    except Exception:
        pass
    return summary
