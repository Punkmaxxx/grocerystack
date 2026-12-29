"""Add new UPC/PLU codes found in CoPOS movement reports to the Default database.

Any movement code that does not exist in any local inventory database is a
candidate for the catch-all ``default`` database, where it can be sorted into
the proper aisle database/category later.  The functions here are shared by
the daily-movement importer (CoPOS Option 3.21) and the legacy movement file
preview/apply paths so the preview count and the apply step always agree.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone

import normalize as nz

DEFAULT_DB_FILENAME = "default.db"
DEFAULT_DB_SLUG = "default"
DEFAULT_DB_LABEL = "Default"
DEFAULT_LOOKUP_STATUS = "not_found"

# Current barcode-inventory products table.  Used only when default.db has to
# be created from scratch; existing databases keep their own schema and we
# map the fields through the columns they actually have.
DEFAULT_PRODUCT_SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    upc              TEXT PRIMARY KEY,
    title            TEXT DEFAULT '',
    brand            TEXT DEFAULT '',
    vendor           TEXT DEFAULT '',
    description      TEXT DEFAULT '',
    category         TEXT DEFAULT '',
    gpc_category     TEXT DEFAULT '',
    size             TEXT DEFAULT '',
    image_url        TEXT DEFAULT '',
    srp              REAL,
    cost             REAL,
    shelf_stock      INTEGER DEFAULT 0,
    back_stock       INTEGER DEFAULT 0,
    discontinued     INTEGER NOT NULL DEFAULT 0,
    manually_populated INTEGER NOT NULL DEFAULT 0,
    allergens        TEXT DEFAULT '',
    ingredients      TEXT DEFAULT '',
    nutriments       TEXT DEFAULT '',
    lookup_status    TEXT DEFAULT 'not_found',
    lookup_sources   TEXT DEFAULT '',
    lookup_attempted_at TEXT DEFAULT '',
    quantity_on_hand INTEGER DEFAULT 0,
    last_scanned_at  TEXT DEFAULT '',
    created_at       TEXT DEFAULT '',
    updated_at       TEXT DEFAULT '',
    rev              INTEGER DEFAULT 0,
    created_by       TEXT DEFAULT '',
    updated_by       TEXT DEFAULT ''
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def clean_text(value) -> str:
    return str(value if value is not None else "").strip()


def code_key(raw) -> str:
    raw = clean_text(raw).lstrip("'").strip()
    if not raw:
        return ""
    try:
        return nz.canonical_code(raw) or f"RAW:{raw.upper()}"
    except Exception:
        return f"RAW:{raw.upper()}"


def clean_upc(raw) -> str:
    """Normalise a movement code for the barcode-inventory upc column.

    CoPOS exports often quote numeric codes with a leading apostrophe; that is
    spreadsheet formatting, not part of the UPC/PLU.  Only digit codes are
    added to Default (the same rule the browsers/mobile scanners use).
    """
    raw = clean_text(raw).lstrip("'").strip()
    if not raw or not raw.isdigit():
        return ""
    return raw


def _price(value):
    raw = clean_text(value).replace("$", "").replace(",", "")
    if not raw:
        return None
    try:
        return round(float(raw), 4)
    except (TypeError, ValueError):
        return None


def item_from_row(row: dict, source: str = "daily_movement") -> dict | None:
    """Build a Default-database product dict from one CoPOS movement row."""
    if not isinstance(row, dict):
        return None
    code_raw = row.get("item_code") if row.get("item_code") is not None else row.get("code")
    upc = clean_upc(code_raw)
    if not upc:
        return None
    if source == "movement":
        title = clean_text(row.get("description"))
        brand = clean_text(row.get("brand"))
        vendor = clean_text(row.get("vendor"))
        size = ""
        srp = _price(row.get("srp"))
        cost = _price(row.get("cost"))
    else:
        title = clean_text(row.get("description"))
        brand = clean_text(row.get("brand"))
        vendor = clean_text(row.get("vendor") or row.get("vendor_code"))
        size = clean_text(row.get("pack_size"))
        srp = _price(row.get("current_unit_srp") if row.get("current_unit_srp") not in (None, "")
                     else row.get("unit_srp"))
        cost = _price(row.get("current_unit_cost") if row.get("current_unit_cost") not in (None, "")
                      else row.get("unit_cost"))
    return {
        "upc": upc,
        "title": title,
        "brand": brand,
        "vendor": vendor,
        "description": "",
        "category": "",
        "gpc_category": "",
        "size": size,
        "image_url": "",
        "srp": srp,
        "cost": cost,
        "shelf_stock": 0,
        "back_stock": 0,
        "quantity_on_hand": 0,
        "discontinued": 0,
        "manually_populated": 0,
        "allergens": "",
        "ingredients": "",
        "nutriments": "",
        "lookup_status": DEFAULT_LOOKUP_STATUS,
        "lookup_sources": "",
        "lookup_attempted_at": "",
        "last_scanned_at": "",
        "source": source,
    }


def catalog_existing_keys(catalog: dict | None) -> set[str]:
    """Match keys for every product already present in any database scope.

    Includes the scale-style PLU cross-check aliases for existing unmatched
    (empty-title / ``not_found``) zero-padded UPCs so a movement code like
    ``000000506670`` is recognised as already sitting in an aisle database as
    PLU ``50667`` and is never re-created in Default.
    """
    keys: set[str] = set()
    for row in (catalog or {}).get("rows") or []:
        if not isinstance(row, dict):
            continue
        key = clean_text(row.get("canonical_key")) or code_key(row.get("upc"))
        if key:
            keys.add(key)
        raw = clean_text(row.get("upc"))
        if raw:
            keys.add(f"UPC:{raw}")
            if nz.is_zero_padded_plu(raw):
                title_text = clean_text(row.get("title") or row.get("description") or "")
                status_text = clean_text(row.get("lookup_status") or "").lower()
                if not title_text or status_text == "not_found":
                    for alias in nz.plu_crosscheck_plu_keys(raw):
                        if alias:
                            keys.add(alias)
    return keys


def build_new_items(rows, existing_keys: set[str] | None = None,
                    source: str = "daily_movement") -> list[dict]:
    """Deduplicated Default products for movement rows not present anywhere."""
    keys = existing_keys or set()
    seen: set[str] = set()
    items: list[dict] = []
    for row in rows or []:
        item = item_from_row(row, source=source)
        if not item:
            continue
        key = code_key(item["upc"])
        candidate_keys = [key] if key else []
        if key and nz.is_zero_padded_plu(item["upc"]):
            candidate_keys.extend(k for k in nz.plu_crosscheck_plu_keys(item["upc"]) if k)
        if not candidate_keys or any(k in keys or k in seen for k in candidate_keys):
            continue
        seen.update(candidate_keys)
        items.append(item)
    return items


def default_database_path(barcode_dir) -> str:
    """Resolve the Default barcode-inventory SQLite file for a source path.

    A folder source points at ``<folder>/default.db`` (created on apply if it
    does not exist yet).  If the caller pointed directly at a ``default.db``
    file, use it.  A single unrelated database file (e.g. copos-sim.db) has no
    Default sibling to write into.
    """
    path = os.path.abspath(os.path.expanduser(str(barcode_dir or "")))
    if not path:
        return ""
    if os.path.isdir(path) or not os.path.splitext(path)[1]:
        return os.path.join(path, DEFAULT_DB_FILENAME)
    stem = os.path.splitext(os.path.basename(path))[0].lower()
    if stem == "default":
        return path
    return ""


def _connect_default(path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    existing = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='products'").fetchone()
    if existing is None:
        conn.executescript(DEFAULT_PRODUCT_SCHEMA)
        conn.commit()
    return conn


def _insert_fields(item: dict, columns: set[str], now: str, actor: str) -> dict:
    fields: dict = {}
    mapping = {
        "upc": item["upc"],
        "title": item.get("title", ""),
        "brand": item.get("brand", ""),
        "description": item.get("description", ""),
        "category": item.get("category", ""),
        "gpc_category": item.get("gpc_category", ""),
        "size": item.get("size", ""),
        "image_url": item.get("image_url", ""),
        "srp": item.get("srp"),
        "cost": item.get("cost"),
        "shelf_stock": 0,
        "back_stock": 0,
        "discontinued": 0,
        "manually_populated": 0,
        "allergens": "",
        "ingredients": "",
        "nutriments": "",
        "lookup_status": DEFAULT_LOOKUP_STATUS,
        "lookup_sources": "",
        "lookup_attempted_at": "",
        "quantity_on_hand": 0,
        "last_scanned_at": "",
        "created_at": now,
        "updated_at": now,
        "rev": 0,
        "created_by": actor,
        "updated_by": actor,
        "vendor": item.get("vendor", ""),
    }
    # Older barcode-inventory schemas (legacy Tk/CoPOS-friendly) used
    # manufacturer / lowest_price / highest_price instead of vendor/srp.
    vendor = item.get("vendor", "")
    if "vendor" not in columns and "manufacturer" in columns:
        mapping["manufacturer"] = vendor
    if "srp" not in columns:
        if "lowest_price" in columns:
            mapping["lowest_price"] = item.get("srp")
        if "highest_price" in columns:
            mapping["highest_price"] = item.get("srp")
    for key, value in mapping.items():
        if key in columns:
            fields[key] = value
    return fields


def filter_pending_items(items, barcode_dir) -> list[dict]:
    """Drop candidates already present in the target Default DB.

    Preview built from a stale catalog can still list a code that was added by
    an earlier apply; apply uses this against the live SQLite file so a
    no-op re-import does not create a backup or bump applied bookkeeping.
    """
    items = list(items or [])
    path = default_database_path(barcode_dir)
    if not items or not path or not os.path.isfile(path):
        return items
    conn = _connect_default(path)
    try:
        keys = {code_key(r["upc"]) for r in conn.execute("SELECT upc FROM products")}
    finally:
        conn.close()
    return [it for it in items if code_key(it.get("upc")) not in keys]


def apply_new_items(items, barcode_dir, actor: str = "CoPOS Bridge") -> dict:
    """Insert Default products that are still absent, returning counts/UPCS."""
    items = list(items or [])
    path = default_database_path(barcode_dir)
    result = {
        "added": 0, "skipped": 0, "default_db": path, "created_db": False,
        "added_upcs": [], "skipped_upcs": [],
    }
    if not items:
        return result
    if not path:
        result["skipped"] = len(items)
        result["skipped_upcs"] = [it.get("upc", "") for it in items]
        result["error"] = "no Default database target for this source path"
        return result
    created = not os.path.exists(path)
    conn = _connect_default(path)
    try:
        columns = {str(r["name"]) for r in conn.execute("PRAGMA table_info(products)")}
        existing_keys = {code_key(r["upc"]) for r in conn.execute("SELECT upc FROM products")}
        now = _now_iso()
        for item in items:
            key = code_key(item.get("upc"))
            if not key or key in existing_keys:
                result["skipped"] += 1
                result["skipped_upcs"].append(item.get("upc", ""))
                continue
            fields = _insert_fields(item, columns, now, actor)
            cols = list(fields.keys())
            sql = (f"INSERT INTO products({', '.join(cols)}) "
                   f"VALUES({', '.join('?' for _ in cols)})")
            conn.execute(sql, [fields[c] for c in cols])
            existing_keys.add(key)
            result["added"] += 1
            result["added_upcs"].append(item.get("upc", ""))
        conn.commit()
        result["created_db"] = created
    finally:
        conn.close()
    return result
