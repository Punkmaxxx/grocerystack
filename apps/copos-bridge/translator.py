"""Reciprocal CoPOS <-> local inventory translation layer.

Export direction (local barcode-inventory -> CoPOS):
    products from every aisle SQLite DB are mapped onto the 74-column CoPOS
    item template, the 5-column category file and the 7-column price file.

Import direction (CoPOS -> local):
    CoPOS item files, category files, pricing files, sale files, movement
    reports, inventory counts and transaction logs (TLOG) are parsed and
    normalised, matched against local rows by canonical GTIN, previewed as a
    change plan and (optionally) applied to the local SQLite databases with a
    backup first.
"""

from __future__ import annotations

import datetime as _dt
import glob
import json
import os
import re
import shutil
import sqlite3
import time
import urllib.parse
from dataclasses import dataclass, field

import backups as backups_mod
import movement_defaults as mvd
import mapping_registry as mr
import copos_formats as fmt
import normalize as nz
from store import BridgeStore, now_iso

DEFAULT_MAPPING = {
    "default_department": "1",
    "default_vendor": "UNFI",
    "default_margin": 33.0,
    "default_food": "Y",
    "default_ebt": "Y",
    "default_discountable": "Y",
    "default_taxable": "N",
    "default_shelf_tags": "Y",
    "default_expiry_days": "",
    "default_units": "EA",
    "random_weight_categories": ["Produce", "Bulk", "Meat & Seafood", "Deli", "Bakery"],
    "target_label": "copos-import",
    "categories": {},
    "brand_codes": {},
    "category_departments": {},
}

PRODUCT_SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    upc              TEXT PRIMARY KEY,
    title            TEXT DEFAULT '',
    brand            TEXT DEFAULT '',
    manufacturer     TEXT DEFAULT '',
    description      TEXT DEFAULT '',
    category         TEXT DEFAULT '',
    gpc_category     TEXT DEFAULT '',
    size             TEXT DEFAULT '',
    model            TEXT DEFAULT '',
    color            TEXT DEFAULT '',
    image_url        TEXT DEFAULT '',
    lowest_price     REAL,
    highest_price    REAL,
    currency         TEXT DEFAULT '',
    serving_size     TEXT DEFAULT '',
    allergens         TEXT DEFAULT '',
    ingredients      TEXT DEFAULT '',
    nutriments       TEXT DEFAULT '',
    lookup_status    TEXT DEFAULT 'not_found',
    lookup_sources   TEXT DEFAULT '',
    quantity_on_hand INTEGER DEFAULT 0,
    last_scanned_at  TEXT DEFAULT '',
    created_at       TEXT DEFAULT '',
    updated_at       TEXT DEFAULT '',
    rev              INTEGER DEFAULT 0,
    created_by       TEXT DEFAULT '',
    updated_by       TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS pending_lookups (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    upc       TEXT NOT NULL UNIQUE,
    queued_at TEXT NOT NULL
);
"""


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (label or "").lower()).strip("-") or "default"


def display_label(stem: str) -> str:
    words = [w for w in (stem or "").replace("-", " ").split() if w]
    if not words:
        return "Default"
    text = " ".join(words)
    return text[:1].upper() + text[1:]


# ---------------------------------------------------------------------------
# Mapping configuration (git-ignored JSON)
# ---------------------------------------------------------------------------
class MappingConfig:
    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "copos-mapping.json")
        self.data = dict(DEFAULT_MAPPING)
        self.data["categories"] = {}
        self.data["brand_codes"] = {}
        self.data["category_departments"] = {}
        self.data["locations"] = {}
        self.data["plu_aliases"] = []
        self.data["field_provenance"] = []
        self.load()

    def load(self) -> None:
        if self.path and os.path.isfile(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict):
                    base = dict(DEFAULT_MAPPING)
                    base.update({k: v for k, v in loaded.items() if k in DEFAULT_MAPPING})
                    base["categories"] = loaded.get("categories") or {}
                    base["brand_codes"] = loaded.get("brand_codes") or {}
                    base["category_departments"] = loaded.get("category_departments") or {}
                    base["locations"] = loaded.get("locations") or {}
                    base["plu_aliases"] = loaded.get("plu_aliases") or []
                    base["field_provenance"] = loaded.get("field_provenance") or []
                    self.data = base
            except (OSError, ValueError):
                pass

    def save(self) -> None:
        if not self.path:
            return
        os.makedirs(os.path.dirname(os.path.abspath(self.path)) or ".", exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=2, sort_keys=False)
            fh.write("\n")

    def category(self, name: str) -> dict:
        c = self.data["categories"].get(name)
        if c is None:
            c = {}
            self.data["categories"][name] = c
        return c

    def ensure_categories(self, names: list[str]) -> list[str]:
        """Create default mapping entries for unseen local categories.

        Returns the list of categories that were newly added.
        """
        added = []
        taken = {v.get("code", "").upper() for v in self.data["categories"].values() if v.get("code")}
        rw_cats = {c.lower() for c in self.data.get("random_weight_categories", [])}
        for name in sorted(set(names)):
            if name in self.data["categories"]:
                entry = self.data["categories"][name]
                if not entry.get("code"):
                    entry["code"] = nz.category_code_for(name, taken)
                    taken.add(entry["code"].upper())
                for k, v in self._defaults_for(name, rw_cats).items():
                    entry.setdefault(k, v)
                continue
            entry = {"code": nz.category_code_for(name, taken),
                     "description": nz.category_description(name)}
            entry.update(self._defaults_for(name, rw_cats))
            self.data["categories"][name] = entry
            taken.add(entry["code"].upper())
            added.append(name)
        return added

    def _defaults_for(self, name: str, rw_cats: set[str]) -> dict:
        lname = name.lower()
        rw = "Y" if (lname in rw_cats or nz.guess_random_weight(name)) else "N"
        dept = str(self.data.get("category_departments", {}).get(name)
                   or self.data.get("default_department", "1"))
        return {
            "department": dept,
            "food": self.data.get("default_food", "Y"),
            "random_weight": rw,
            "margin": self.data.get("default_margin", 33.0),
        }

    def reverse_categories(self) -> dict[str, str]:
        """CoPOS category code -> local category name."""
        out = {}
        for local, entry in self.data["categories"].items():
            code = (entry.get("code") or "").upper()
            if code:
                out[code] = local
        return out


# ---------------------------------------------------------------------------
# Local catalog
# ---------------------------------------------------------------------------
def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _path_table_columns(path: str, table: str) -> set[str]:
    try:
        uri = "file:" + urllib.parse.quote(os.path.abspath(path)) + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            return _table_columns(conn, table)
        finally:
            conn.close()
    except sqlite3.Error:
        return set()


def _path_is_copos_items_db(path: str) -> bool:
    if not os.path.isfile(path):
        return False
    cols = _path_table_columns(path, "items")
    return bool(cols and "code" in cols and "description" in cols)


def _load_copos_items_catalog(path: str) -> dict:
    """Read the copos-sim CoPOS SQLite ``items`` table as a bridge catalog."""
    path = os.path.abspath(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    label = "CoPOS Simulator" if stem.lower() == "copos-sim" else display_label(stem)
    uri = "file:" + urllib.parse.quote(path) + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        item_cols = _table_columns(conn, "items")
        cat_cols = _table_columns(conn, "categories")
        cat_desc: dict[str, str] = {}
        if cat_cols:
            try:
                for cr in conn.execute("SELECT code, description FROM categories").fetchall():
                    code = nz.clean_text(cr["code"])
                    desc = nz.clean_text(cr["description"])
                    if code and desc:
                        cat_desc[code] = desc
            except sqlite3.Error:
                cat_desc = {}
        rows: list[dict] = []
        categories: set[str] = set()
        for r in conn.execute("SELECT * FROM items ORDER BY code").fetchall():
            d = dict(r)
            code = nz.clean_text(d.get("code"))
            if not code:
                continue
            alt = nz.clean_text(d.get("alt_code"))
            cat_code = nz.clean_text(d.get("category_code"))
            cat_name = cat_desc.get(cat_code) or cat_code
            title = nz.clean_description(d.get("description") or "")
            brand = nz.clean_text(d.get("brand_code"))
            vendor = nz.clean_text(d.get("vendor_code"))
            size = nz.clean_size(nz.clean_text(d.get("pack_size")))
            srp = nz.parse_number(d.get("unit_srp"))
            price = srp if srp is not None and srp > 0 else None
            cost = nz.parse_number(d.get("unit_cost"))
            qty = nz.parse_number(d.get("qty_on_hand"))
            out = {
                **d,
                "code": code, "upc": code,
                "title": title, "brand": brand, "vendor": vendor,
                "manufacturer": vendor, "description": "",
                "category": cat_name, "category_code": cat_code,
                "size": size, "price": price,
                "cost": cost if cost is not None and cost >= 0 else None,
                "qty": int(qty) if qty is not None else 0,
                "alt_code": alt,
                "alt_canonical_key": nz.canonical_code(alt) if alt else "",
                "canonical_key": nz.canonical_code(code),
                "source_db": label, "source_slug": stem, "source_file": path,
                "has_vendor": "vendor_code" in item_cols,
                "has_cost": "unit_cost" in item_cols,
                "lookup_status": "found" if title else "not_found",
                "lookup_sources": "copos",
                "rev": 0,
                "local_backend": "copos_items",
            }
            rows.append(out)
            if cat_name:
                categories.add(cat_name)
    finally:
        conn.close()
    databases = [{"label": label, "file": path, "slug": stem,
                  "count": len(rows), "backend": "copos_db"}]
    return {"backend": "copos_db", "database_files": [path],
            "databases": databases, "rows": rows,
            "categories": sorted(categories)}


def _load_single_products_catalog(path: str) -> dict:
    """Read one barcode-inventory products SQLite DB as a bridge catalog."""
    path = os.path.abspath(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    label = display_label(stem)
    uri = "file:" + urllib.parse.quote(path) + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    rows: list[dict] = []
    categories: set[str] = set()
    try:
        cols = _table_columns(conn, "products")
        if not cols:
            raise ValueError(f"SQLite database has no products table: {path}")
        for r in conn.execute("SELECT * FROM products").fetchall():
            d = dict(r)
            d["has_vendor"] = "vendor" in cols
            d["has_cost"] = "cost" in cols
            vendor = nz.clean_text(d.get("vendor") or d.get("manufacturer") or "")
            if "title" in d:
                d["title"] = nz.clean_text(d.get("title", ""))
            if "brand" in d:
                d["brand"] = nz.clean_text(d.get("brand", ""))
            d["manufacturer"] = vendor
            d["vendor"] = vendor
            for k in ("description", "category", "size", "lookup_status",
                      "lookup_sources", "created_at", "updated_at", "created_by", "updated_by"):
                d[k] = nz.clean_text(d.get(k, ""))
            upc = nz.clean_text(d.get("upc", ""))
            if not upc:
                continue
            d["upc"] = upc
            d["canonical_key"] = nz.canonical_code(upc)
            d["source_db"] = label
            d["source_slug"] = stem
            d["source_file"] = path
            price = None
            srp = nz.parse_number(d.get("srp"))
            if srp is not None and srp > 0:
                price = srp
            else:
                for pk in ("lowest_price", "highest_price"):
                    pv = nz.parse_number(d.get(pk))
                    if pv is not None and pv > 0:
                        price = pv
                        break
            d["price"] = price
            cost = nz.parse_number(d.get("cost"))
            d["cost"] = cost if cost is not None and cost >= 0 else None
            qty = nz.parse_number(d.get("quantity_on_hand"))
            d["qty"] = int(qty) if qty is not None else 0
            d["local_backend"] = "barcode_products"
            if d["category"]:
                categories.add(d["category"])
            rows.append(d)
    finally:
        conn.close()
    databases = [{"label": label, "file": path, "slug": stem, "count": len(rows),
                  "backend": "barcode_inventory"}]
    return {"backend": "barcode_inventory", "database_files": [path],
            "databases": databases, "rows": rows, "categories": sorted(categories)}


def spoilage_store_path(barcode_dir: str) -> str | None:
    """Find the sibling/local Spoilage Tracker store for expiry-days mapping."""
    env = os.environ.get("SPOILAGE_STORE")
    if env:
        return os.path.abspath(os.path.expanduser(env)) if os.path.exists(os.path.expanduser(env)) else None
    bdir = os.path.abspath(barcode_dir)
    app_root = os.path.dirname(bdir) if os.path.isdir(bdir) else os.path.dirname(os.path.dirname(bdir))
    sandbox = os.path.dirname(app_root)
    for cand in (
        os.path.join(app_root, "spoilage.db"),
        os.path.join(sandbox, "spoilage-tracker", "spoilage.db"),
        os.path.join(app_root, "spoilage-tracker", "spoilage.db"),
    ):
        if os.path.isfile(cand):
            return cand
    return None


def load_spoilage_expiry_days(barcode_dir: str) -> dict[str, int]:
    """Expected shelf-life days per UPC from Spoilage Tracker delivery lots.

    Uses expiration_date - recorded_at date for real tracked lots (excluding
    informational CoPOS daily spoilage markers). Returns a canonical-code map
    so zero-padded UPCs and plain GTINs resolve the same.
    """
    path = spoilage_store_path(barcode_dir)
    if not path:
        return {}
    out: dict[str, int] = {}
    try:
        conn = sqlite3.connect("file:" + urllib.parse.quote(path) + "?mode=ro", uri=True)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(expirations)").fetchall()}
            where = "TRIM(COALESCE(upc,'')) <> '' AND COALESCE(expiration_date,'') <> '' AND COALESCE(recorded_at,'') <> ''"
            if "entry_mode" in cols:
                where += " AND COALESCE(entry_mode,'') <> 'spoilage'"
            if "deleted_at" in cols:
                where += " AND COALESCE(deleted_at,'') = ''"
            rows = conn.execute(
                "SELECT upc, AVG(julianday(date(expiration_date)) - julianday(date(recorded_at))) AS days, COUNT(*) AS n "
                f"FROM expirations WHERE {where} GROUP BY upc"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    for upc, days, _n in rows:
        if days is None:
            continue
        try:
            value = int(round(float(days)))
        except (TypeError, ValueError):
            continue
        if 1 <= value <= 3650:
            out[nz.canonical_code(str(upc))] = value
    return out


def load_local_catalog(barcode_dir: str) -> dict:
    """Read all labeled products DBs under ``barcode_dir``.

    Returns ``{"databases": [...], "rows": [...], "categories": [...]}``.
    Each row keeps its original DB label, file and product columns.
    """
    barcode_dir = os.path.abspath(barcode_dir)
    if os.path.isfile(barcode_dir):
        if _path_is_copos_items_db(barcode_dir):
            return _load_copos_items_catalog(barcode_dir)
        if _path_table_columns(barcode_dir, "products"):
            return _load_single_products_catalog(barcode_dir)
        raise ValueError(f"Unsupported SQLite database (no CoPOS items or products table): {barcode_dir}")
    if not os.path.isdir(barcode_dir):
        raise FileNotFoundError(f"database path not found: {barcode_dir}")
    db_files = sorted(glob.glob(os.path.join(barcode_dir, "*.db")))
    # Database dropdowns/scopes are alphabetical (case-insensitive); legacy
    # order.json saved ordering is ignored.
    ordered_paths = sorted(
        db_files,
        key=lambda path: (
            display_label(os.path.splitext(os.path.basename(path))[0]).casefold(),
            os.path.basename(path).casefold(),
        ),
    )

    rows: list[dict] = []
    databases: list[dict] = []
    categories: set[str] = set()
    for path in ordered_paths:
        stem = os.path.splitext(os.path.basename(path))[0]
        label = display_label(stem)
        try:
            uri = "file:" + urllib.parse.quote(path) + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True)
            conn.row_factory = sqlite3.Row
            try:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
                if not cols:
                    continue
                cur = conn.execute("SELECT * FROM products")
                count = 0
                for r in cur.fetchall():
                    d = dict(r)
                    d["has_vendor"] = "vendor" in cols
                    d["has_cost"] = "cost" in cols
                    vendor = nz.clean_text(d.get("vendor") or d.get("manufacturer") or "")
                    if "title" in d:
                        d["title"] = nz.clean_text(d.get("title", ""))
                    if "brand" in d:
                        d["brand"] = nz.clean_text(d.get("brand", ""))
                    d["manufacturer"] = vendor
                    d["vendor"] = vendor
                    for k in ("description", "category", "size", "lookup_status",
                              "lookup_sources", "created_at", "updated_at",
                              "created_by", "updated_by"):
                        d[k] = nz.clean_text(d.get(k, ""))
                    upc = nz.clean_text(d.get("upc", ""))
                    if not upc:
                        continue
                    d["upc"] = upc
                    d["canonical_key"] = nz.canonical_code(upc)
                    d["source_db"] = label
                    d["source_slug"] = stem
                    d["source_file"] = path
                    # New schema: numeric srp (fallback to the legacy price
                    # columns for pre-migration databases).
                    price = None
                    srp = nz.parse_number(d.get("srp"))
                    if srp is not None and srp > 0:
                        price = srp
                    else:
                        for pk in ("lowest_price", "highest_price"):
                            pv = nz.parse_number(d.get(pk))
                            if pv is not None and pv > 0:
                                price = pv
                                break
                    d["price"] = price
                    cost = nz.parse_number(d.get("cost"))
                    d["cost"] = cost if cost is not None and cost >= 0 else None
                    qty = nz.parse_number(d.get("quantity_on_hand"))
                    d["qty"] = int(qty) if qty is not None else 0
                    if d["category"]:
                        categories.add(d["category"])
                    rows.append(d)
                    count += 1
            finally:
                conn.close()
        except sqlite3.Error as exc:
            databases.append({"label": label, "file": path, "error": str(exc), "count": 0})
            continue
        databases.append({"label": label, "file": path, "slug": stem, "count": count})
    expiry = load_spoilage_expiry_days(barcode_dir)
    if expiry:
        for row in rows:
            days = expiry.get(row.get("canonical_key") or "")
            if days:
                row["expiry_days"] = days
    return {"backend": "barcode_inventory", "database_files": ordered_paths,
            "databases": databases, "rows": rows, "categories": sorted(categories)}


# ---------------------------------------------------------------------------
# Export: local -> CoPOS files
# ---------------------------------------------------------------------------
def dedupe_catalog(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """One CoPOS item per canonical code.

    Preference: a row with stock > 0, then a row with a price, then first in
    database order.  Returns ``(kept, duplicates)`` where duplicates carry
    ``chosen`` referencing the kept row.
    """
    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for r in rows:
        key = r["canonical_key"] or ("RAW:" + r["upc"].upper())
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(r)
    kept, dupes = [], []
    for key in order:
        group = groups[key]
        best = max(group, key=lambda r: (
            r.get("qty", 0) > 0, r.get("price") is not None, bool(r.get("title")),
            -group.index(r)))
        kept.append(best)
        for r in group:
            if r is not best:
                dupes.append({**r, "chosen": best})
    return kept, dupes


def build_export_rows(mapping: MappingConfig, catalog: dict) -> dict:
    """Build CoPOS item / category / pricing rows plus warnings and summary."""
    cat_names = catalog["categories"]
    mapping.ensure_categories(cat_names)
    kept, duplicates = dedupe_catalog(catalog["rows"])
    warnings: list[dict] = []

    # category file rows: only categories actually used by exported products
    used_categories = sorted({r["category"] for r in kept if r["category"]})
    cat_rows: list[dict] = []
    seen_codes: set[str] = set()
    for name in used_categories:
        entry = mapping.category(name)
        code = (entry.get("code") or nz.category_code_for(name)).strip()
        entry["code"] = code
        desc = nz.clean_text(entry.get("description") or nz.category_description(name))
        if len(desc) > 30:
            warnings.append({"level": "warn", "code": code,
                             "message": f"category description truncated to 30 chars: {name!r}"})
            desc = desc[:30].strip()
        rw = nz.yn(entry.get("random_weight", "N"), "N")
        cat_rows.append({
            "code": code[:8],
            "description": desc,
            "food_item": nz.yn(entry.get("food", "Y"), "Y"),
            "random_weight": rw,
            "margin": entry.get("margin", mapping.data.get("default_margin", 33.0)),
        })
        seen_codes.add(code)
        for bad in (code,):
            if len(bad) > 8:
                warnings.append({"level": "warn", "code": bad,
                                 "message": f"category code {bad!r} longer than 8 chars; CoPOS allows 8"})

    item_rows: list[dict] = []
    pricing_rows: list[dict] = []
    seen_upc: set[str] = set()
    for r in kept:
        upc = nz.display_upc(r["upc"])
        if not upc:
            continue
        canonical = r["canonical_key"]
        code_out = upc
        if upc in seen_upc:
            # Another canonical code maps to the same CoPOS-facing code
            warnings.append({"level": "warn", "code": upc,
                             "message": "duplicate UPC/PLU after cleanup; keeping first row"})
            continue
        seen_upc.add(upc)
        if nz.is_gtin_key(canonical) and not nz.gtin_valid(canonical):
            warnings.append({"level": "warn", "code": upc,
                             "message": "UPC/EAN check digit invalid (recorded anyway)"})
        desc = nz.clean_text(r.get("title") or r.get("description") or r.get("brand") or upc)
        if len(desc) > 40:
            warnings.append({"level": "info", "code": upc,
                             "message": "description longer than 40 chars; not truncated"})
        catname = r.get("category") or ""
        entry = mapping.category(catname) if catname else {}
        if not catname:
            warnings.append({"level": "warn", "code": upc,
                             "message": "no category; using Uncategorized defaults"})
        cat_code = (entry.get("code") or "UNCAT").strip()[:8]
        dept = str(entry.get("department") or mapping.data.get("default_department", "1"))
        rw = nz.yn(entry.get("random_weight", "N"), "N")
        margin = entry.get("margin", mapping.data.get("default_margin", 33.0))
        try:
            margin = float(margin) if margin not in (None, "") else None
        except (TypeError, ValueError):
            margin = None
        price = r.get("price")
        local_cost = nz.parse_number(r.get("cost"))
        if price is not None and price > 0 and local_cost is not None and local_cost >= 0:
            unit_srp = round(price, 2)
            unit_cost = round(local_cost, 2)
        elif price is not None and price > 0 and margin is not None:
            unit_srp = round(price, 2)
            unit_cost = round(price * (1 - margin / 100.0), 2)
        elif price is not None and price > 0:
            unit_srp = round(price, 2)
            unit_cost = None
        else:
            unit_srp = None
            unit_cost = None
            warnings.append({"level": "info", "code": upc,
                             "message": "no price; SRP/cost left blank"})
        brand = r.get("brand") or ""
        brand_code = (mapping.data.get("brand_codes", {}).get(brand)
                      or nz.brand_code(brand))
        vendor_code = mapping.data.get("default_vendor", "") or ""
        keywords = nz.split_keywords(brand, catname, desc)[:7]
        row = {k: "" for k in fmt.ITEM_KEYS}
        row.update({
            "code": code_out,
            "description": desc,
            "department": dept,
            "category_code": cat_code,
            "brand_code": brand_code,
            "vendor_code": vendor_code,
            "unit_cost": f"{unit_cost:.2f}" if unit_cost is not None else "",
            "margin": f"{margin:g}" if (margin is not None and unit_srp is not None) else "",
            "unit_srp": f"{unit_srp:.2f}" if unit_srp is not None else "",
            "pack_size": nz.clean_size(r.get("size", "")),
            "item_units": "LBS" if rw == "Y" else (
                mapping.data.get("default_units") or "EA"),
            "food_item": nz.yn(entry.get("food", mapping.data.get("default_food", "Y")), "Y"),
            "random_weight": rw,
            "ebt_eligible": nz.yn(mapping.data.get("default_ebt", "Y"), "Y"),
            "discountable": nz.yn(mapping.data.get("default_discountable", "Y"), "Y"),
            "taxable": nz.yn(mapping.data.get("default_taxable", "N"), "N"),
            "shelf_tags": nz.yn(mapping.data.get("default_shelf_tags", "Y"), "Y"),
            "receipt_desc": nz.receipt_description(desc),
            "expiry_days": (str(int(r["expiry_days"])) if nz.parse_number(r.get("expiry_days")) not in (None, 0) else str(mapping.data.get("default_expiry_days", "") or "")),
            "qty_on_hand": str(int(r.get("qty", 0)) if (r.get("qty") or 0) >= 0 else 0),
            "active": "Y",
            "date_added": nz.format_date_us((r.get("created_at") or "")[:10]),
            "location": (mr.location_for(r, mapping) or {}).get("copos_location", "") or "",
        })
        for i, kw in enumerate(keywords, 1):
            row[f"keyword{i}"] = kw
        item_rows.append(row)
        if unit_srp is not None or unit_cost is not None:
            pricing_rows.append({
                "code": code_out,
                "description": desc,
                "unit_cost": f"{unit_cost:.2f}" if unit_cost is not None else "",
                "unit_srp": f"{unit_srp:.2f}" if unit_srp is not None else "",
                "qty_case": "", "case_cost": "", "case_retail": "",
            })

    for d in duplicates:
        warnings.append({
            "level": "info", "code": nz.display_upc(d["upc"]),
            "message": (f"duplicate GTIN in {d['source_db']} merged into "
                        f"{d['chosen']['source_db']} row"),
        })
    summary = {
        "databases": catalog["databases"],
        "local_rows": len(catalog["rows"]),
        "items": len(item_rows),
        "categories": len(cat_rows),
        "pricing_rows": len(pricing_rows),
        "duplicates_merged": len(duplicates),
        "warnings": sum(1 for w in warnings if w["level"] == "warn"),
        "notes": sum(1 for w in warnings if w["level"] != "warn"),
        "duplicates": [
            {"upc": d["upc"], "source_db": d["source_db"],
             "kept_db": d["chosen"]["source_db"], "title": d.get("title", "")}
            for d in duplicates
        ],
    }
    return {"items": item_rows, "categories": cat_rows, "pricing": pricing_rows,
            "warnings": warnings, "summary": summary}


def export_files(barcode_dir: str, mapping_path: str | None, out_dir: str,
                 catalog: dict | None = None, mapping: MappingConfig | None = None,
                 prefix: str = "001", write_pricing: bool = True) -> dict:
    """Write ITMCAT.TXT, ITEMS###.TXT and IPTMP###.TXT into ``out_dir``."""
    mapping = mapping or MappingConfig(mapping_path)
    if catalog is None:
        catalog = load_local_catalog(barcode_dir)
    built = build_export_rows(mapping, catalog)
    os.makedirs(out_dir, exist_ok=True)
    prefix = re.sub(r"[^A-Za-z0-9]", "", str(prefix or "001")) or "001"
    files = {}
    cat_path = os.path.join(out_dir, "ITMCAT.TXT")
    fmt.write_table_file(cat_path, fmt.CATEGORY_COLUMNS, built["categories"],
                         preamble=fmt.category_preamble())
    files["categories"] = cat_path
    items_path = os.path.join(out_dir, f"ITEMS{prefix}.TXT")
    fmt.write_table_file(items_path, fmt.ITEM_COLUMNS, built["items"],
                         preamble=fmt.item_preamble())
    files["items"] = items_path
    if write_pricing and built["pricing"]:
        price_path = os.path.join(out_dir, f"IPTMP{prefix}.TXT")
        fmt.write_table_file(price_path, fmt.PRICING_COLUMNS, built["pricing"],
                             preamble=fmt.pricing_preamble())
        files["pricing"] = price_path
    mapping.save()
    manifest = {
        "generated_at": now_iso(),
        "barcode_dir": os.path.abspath(barcode_dir),
        "mapping_file": os.path.abspath(mapping.path) if mapping.path else "",
        "files": files,
        "summary": built["summary"],
        "warnings": [w for w in built["warnings"] if w["level"] == "warn"],
        "notes": [w for w in built["warnings"] if w["level"] != "warn"],
    }
    manifest_path = os.path.join(out_dir, "manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
        fh.write("\n")
    manifest["manifest_path"] = manifest_path
    return manifest


# ---------------------------------------------------------------------------
# Import: CoPOS files -> normalised staging rows
# ---------------------------------------------------------------------------
BOOL_ITEM_FIELDS = ("food_item", "random_weight", "ebt_eligible", "discountable",
                    "taxable", "shelf_tags", "active")


def _normalize_copos_item_rows(raw_rows: list[dict]) -> list[dict]:
    rows: list[dict] = []
    for raw in raw_rows:
        code = nz.clean_text(raw.get("code", ""))
        if not code:
            continue
        base, pack_suffix = nz.split_pack_suffix(code)
        canonical = nz.canonical_code(code)
        alt = nz.clean_text(raw.get("alt_code", ""))
        d = {
            "item_code": code,
            "canonical_key": canonical,
            "pack_hint": pack_suffix,
            "alt_code": alt,
            "alt_canonical_key": nz.canonical_code(alt) if alt else "",
            "description": nz.clean_description(raw.get("description", "")),
            "department": nz.clean_text(raw.get("department", "")),
            "category_code": nz.clean_text(raw.get("category_code", "")),
            "brand_code": nz.clean_text(raw.get("brand_code", "")),
            "vendor_code": nz.clean_text(raw.get("vendor_code", "")),
            "vendor_sku": nz.clean_text(raw.get("vendor_sku", "")),
            "unit_cost": nz.parse_number(raw.get("unit_cost")),
            "margin": nz.parse_number(raw.get("margin")),
            "unit_srp": nz.parse_number(raw.get("unit_srp")),
            "case_cost": nz.parse_number(raw.get("case_cost")),
            "case_retail": nz.parse_number(raw.get("case_retail")),
            "qty_case": nz.parse_number(raw.get("qty_case")),
            "break_pack": nz.clean_text(raw.get("break_pack", "")),
            "single_item_price": nz.parse_number(raw.get("single_item_price")),
            "member_price": nz.parse_number(raw.get("member_price")),
            "pack_size": nz.clean_text(raw.get("pack_size", "")),
            "item_units": nz.clean_text(raw.get("item_units", "")),
            "receipt_desc": nz.clean_text(raw.get("receipt_desc", "")),
            "location": nz.clean_text(raw.get("location", "")),
            "qty_on_hand": nz.parse_number(raw.get("qty_on_hand")),
            "reorder_level": nz.parse_number(raw.get("reorder_level")),
            "ideal_level": nz.parse_number(raw.get("ideal_level")),
            "out_of_stock": nz.clean_text(raw.get("out_of_stock", "")),
            "date_added": nz.parse_date_iso(raw.get("date_added", "")),
            "date_last_sold": nz.parse_date_iso(raw.get("date_last_sold", "")),
            "sales_6mo": nz.parse_number(raw.get("sales_6mo")),
            "sale_price": nz.parse_number(raw.get("sale_price")),
            "sale_cost": nz.parse_number(raw.get("sale_cost")),
            "sale_starts": nz.parse_date_iso(raw.get("sale_starts", "")),
            "sale_ends": nz.parse_date_iso(raw.get("sale_ends", "")),
            "member_sale_price": nz.parse_number(raw.get("member_sale_price")),
            "item_internal": nz.clean_text(raw.get("item_int", "")),
            "expiry_days": nz.parse_number(raw.get("expiry_days")),
            "tare_weight": nz.parse_number(raw.get("tare_weight")),
            "raw_json": json.dumps({k: raw.get(k, "") for k in fmt.ITEM_KEYS}, sort_keys=True),
        }
        for f in BOOL_ITEM_FIELDS:
            d[f] = nz.yn(raw.get(f, ""), "Y" if f in ("food_item", "active") else "N")
        rows.append(d)
    return rows


def parse_copos_items_file(path: str) -> list[dict]:
    return _normalize_copos_item_rows(fmt.parse_table_file(path, fmt.ITEM_COLUMNS))


def parse_copos_items_xlsx_file(path: str) -> tuple[list[dict], dict]:
    """Parse a CoPOS 4.1 Item Database XLSX into normalised staging rows."""
    import copos_xlsx
    meta, raw_rows = copos_xlsx.read_copos_item_xlsx(path)
    return _normalize_copos_item_rows(raw_rows), meta


def _count_month_from_path(path: str) -> str:
    m = re.search(r"IN(\d{4})(\d{2})", os.path.basename(path), re.I)
    return f"{m.group(1)}-{m.group(2)}" if m else ""


def parse_copos_counts_file(path: str) -> tuple[list[dict], str]:
    rows = fmt.parse_counts_text(fmt._read_text(path))
    month = _count_month_from_path(path)
    return rows, month


# ---------------------------------------------------------------------------
# Import planning against local catalog
# ---------------------------------------------------------------------------
# Importable local fields, the CoPOS column headings that feed them, and the
# local SQLite columns they write.  Used for heading/field-only imports
# (`--fields "Unit SRP"` / GUI checkboxes) so a user can, for example, populate
# only prices and leave every other column alone.
FIELD_SPECS = {
    "title": {
        "label": "Title (Description)",
        "gui_label": "Title",
        "headings": ["Description", "Item Description"],
        "aliases": ["title", "description", "name", "product name"],
        "columns": ["title"],
    },
    "brand": {
        "label": "Brand (Brand Code)",
        "gui_label": "Brand",
        "headings": ["Brand Code", "Brand", "Brand Name"],
        "aliases": ["brand", "brand code", "brand name"],
        "columns": ["brand"],
    },
    "vendor": {
        "label": "Vendor (Vendor Code)",
        "gui_label": "Vendor",
        "headings": ["Vendor Code", "Vendor", "Vendor Name"],
        "aliases": ["vendor", "vendor code", "vendor name", "supplier"],
        "columns": ["vendor"],
    },
    "category": {
        "label": "Category (Item Category Code)",
        "gui_label": "Category",
        "headings": ["Item Category Code", "Category", "CoPOS Category", "Vendor's Category"],
        "aliases": ["category", "item category code", "item category", "copos category",
                    "vendor category", "vendor's category"],
        "columns": ["category"],
    },
    "size": {
        "label": "Size (Pack Size)",
        "gui_label": "Size",
        "headings": ["Pack Size", "Size", "Pack"],
        "aliases": ["size", "pack size", "pack"],
        "columns": ["size"],
    },
    "price": {
        "label": "Price (SRP)",
        "gui_label": "Price",
        "headings": ["Unit SRP", "SRP", "MSRP", "Retail Price", "Unit Price", "Price"],
        "aliases": ["price", "prices", "srp", "unit srp", "msrp", "retail", "retail price",
                    "unit price"],
        "columns": ["lowest_price", "highest_price"],
    },
    "cost": {
        "label": "Cost (Unit Cost)",
        "gui_label": "Cost",
        "headings": ["Unit Cost", "Cost"],
        "aliases": ["cost", "costs", "unit cost", "item cost"],
        "columns": ["cost"],
    },
    "qty_on_hand": {
        "label": "Quantity on hand (QOH)",
        "gui_label": "Qty",
        "headings": ["Inventory QOH", "QOH", "Quantity on Hand", "Quantity"],
        "aliases": ["qty", "qty_on_hand", "quantity", "quantity_on_hand", "on hand",
                    "qoh", "inventory qoh", "quantity on hand"],
        "columns": ["quantity_on_hand"],
    },
}
ALL_IMPORT_FIELDS = list(FIELD_SPECS)


def _norm_field_token(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def resolve_field_selection(values) -> list[str] | None:
    """Resolve local field names or CoPOS column headings to canonical keys.

    ``None`` or ``"all"`` means every field (returns ``None``).  Accepts a
    string (comma-separated), a list/tuple/set, or repeated values; matching is
    case-insensitive over field keys, labels, aliases and CoPOS headings
    (e.g. ``"Unit SRP"`` -> ``"price"``).  Raises ``ValueError`` for unknown
    tokens or an explicitly empty selection.
    """
    if values is None:
        return None
    raw_items: list[str] = []
    if isinstance(values, str):
        values = [values]
    for v in values:
        if v is None:
            continue
        for part in str(v).split(","):
            part = part.strip()
            if part:
                raw_items.append(part)
    if not raw_items:
        raise ValueError("No import fields selected — choose at least one field "
                         "(or 'all').")
    lookup: dict[str, str] = {}
    for key, spec in FIELD_SPECS.items():
        tokens = [key, spec["label"], spec.get("gui_label", ""),
                  *spec.get("headings", []), *spec.get("aliases", [])]
        for tok in tokens:
            n = _norm_field_token(tok)
            if n:
                lookup.setdefault(n, key)
    if any(_norm_field_token(x) in ("all", "all fields", "*") for x in raw_items):
        return None
    selected: set[str] = set()
    unknown: list[str] = []
    for raw in raw_items:
        key = lookup.get(_norm_field_token(raw))
        if key:
            selected.add(key)
        else:
            unknown.append(raw)
    if unknown:
        valid = "; ".join(
            f"{k} = {', '.join(FIELD_SPECS[k]['headings'])}" for k in ALL_IMPORT_FIELDS)
        raise ValueError(
            f"Unknown import field(s): {', '.join(unknown)}. Valid fields/headings: {valid}")
    return sorted(selected)


def field_selection_label(selection) -> str:
    if selection is None:
        return "all fields"
    return ", ".join(FIELD_SPECS.get(k, {}).get("label", k) for k in selection)


def import_field_help_lines() -> list[str]:
    return [
        f"{k:<12} -> local {', '.join(spec['columns']):<28} CoPOS headings: "
        f"{', '.join(spec['headings'])}"
        for k, spec in FIELD_SPECS.items()
    ]


def _comparable_price(v) -> float | None:
    n = nz.parse_number(v)
    if n is None:
        return None
    return round(n, 2)


def filter_catalog(catalog: dict, source_slugs=None, labels=None) -> dict:
    """Return a catalog view restricted to selected databases (slugs or labels)."""
    if source_slugs is None and labels is None:
        return catalog
    wanted = {str(x).strip().lower() for x in (source_slugs or []) if str(x).strip()}
    wanted_labels = {str(x).strip().lower() for x in (labels or []) if str(x).strip()}
    if not wanted and not wanted_labels:
        return {**catalog, "databases": [], "rows": [], "categories": []}
    def _norm(x): return re.sub(r"[^a-z0-9]+", "-", str(x).lower()).strip("-")
    def _row_match(r: dict) -> bool:
        slug = str(r.get("source_slug") or "").lower()
        label = str(r.get("source_db") or "").lower()
        return (slug in wanted or label in wanted_labels or
                any(slug == _norm(w) for w in wanted) or
                any(_norm(label) == _norm(x) for x in wanted_labels))
    rows = [r for r in catalog.get("rows", []) if _row_match(r)]
    dbs = []
    for d in catalog.get("databases", []):
        slug = str(d.get("slug") or os.path.splitext(os.path.basename(d.get("file", "")))[0])
        label = str(d.get("label") or "")
        if (slug.lower() in wanted or label.lower() in wanted_labels or
                any(slug.lower() == _norm(w) for w in wanted) or
                any(_norm(label) == _norm(x) for x in wanted_labels)):
            dbs.append(d)
    cats = sorted({r.get("category") for r in rows if r.get("category")})
    return {**catalog, "databases": dbs, "rows": rows, "categories": cats}


def resolve_database_scope(catalog: dict, values) -> list[str] | None:
    """Resolve database labels/slugs/indices to source slugs (None = all)."""
    if values is None:
        return None
    if isinstance(values, str):
        values = [values]
    tokens = []
    for v in values:
        for part in str(v).split(","):
            if part.strip():
                tokens.append(part.strip())
    if not tokens:
        return None
    def _norm(x): return re.sub(r"[^a-z0-9]+", "-", str(x).lower()).strip("-")
    dbs = catalog.get("databases", [])
    slugs, unknown = [], []
    for tok in tokens:
        if _norm(tok) in ("all", "all-databases", "all databases", "*"):
            return None
        found = None
        for idx, d in enumerate(dbs):
            slug = d.get("slug") or os.path.splitext(os.path.basename(d.get("file", "")))[0]
            if tok == str(idx + 1) or _norm(tok) in (_norm(slug), _norm(d.get("label", ""))):
                found = slug
                break
        if found is None:
            unknown.append(tok)
        elif found not in slugs:
            slugs.append(found)
    if unknown:
        valid = ", ".join(str(d.get("label", d.get("slug", ""))) for d in dbs)
        raise ValueError(f"Unknown database(s): {', '.join(unknown)}. Valid: {valid or '(none)'}")
    return slugs


def build_import_plan(copos_items: list[dict], catalog: dict, mapping: MappingConfig,
                      categories_by_code: dict | None = None,
                      fields=None, db_slugs=None) -> dict:
    """Match CoPOS items to local rows and compute a previewable change plan.

    Statuses per canonical key:
      matched      - local row found; changes = fill-empty / conflicts
      new          - no local row; would be created in the target database
      duplicate_copos - extra CoPOS rows sharing the same canonical GTIN

    ``fields`` (field keys or CoPOS headings, e.g. ``["price"]`` or
    ``["Unit SRP"]``) restricts the plan to those fields only; ``None`` means
    all fields.  Matching still uses UPC/alt codes regardless of selection.
    """
    selected_fields = resolve_field_selection(fields)
    mapping.ensure_categories(catalog["categories"])
    categories_by_code = categories_by_code or {}
    rev_cats = mapping.reverse_categories()

    local_by_key: dict[str, list[dict]] = {}
    local_by_alt_form: dict[str, list[dict]] = {}
    local_by_plu_suffix: dict[str, list[dict]] = {}
    alias_keys: set[str] = set()
    allowed_slugs = {str(x).lower() for x in db_slugs} if db_slugs else None
    local_rows = catalog["rows"]
    if allowed_slugs is not None:
        local_rows = [r for r in catalog["rows"]
                      if str(r.get("source_slug", "")).lower() in allowed_slugs]
    for r in local_rows:
        key = r["canonical_key"]
        if not key:
            continue
        local_by_key.setdefault(key, []).append(r)
        # alternate lookup for CoPOS alt code matching later
        local_by_alt_form.setdefault(r["upc"].upper(), []).append(r)
        for alias in mr.alias_candidates(r["upc"], mapping):
            akey = nz.canonical_code(alias)
            if akey and akey != key:
                alias_keys.add(akey)
                bucket = local_by_key.setdefault(akey, [])
                if r not in bucket:
                    bucket.append(r)
        # Cross-check PLU-style local UPCs padded with 5+ leading zeros: a
        # CoPOS item code/alt such as 50128 (PLU:50128) may correspond to a
        # local UPC 000000050128.  Only incomplete local rows participate, so
        # an already-identified product is not overwritten by a short suffix.
        upc_text = nz.clean_text(r.get("upc"))
        if nz.is_zero_padded_plu(upc_text):
            title_text = nz.clean_text(r.get("title") or r.get("description") or "")
            status_text = nz.clean_text(r.get("lookup_status") or "").lower()
            if not title_text or status_text == "not_found":
                for suffix_key in nz.plu_crosscheck_plu_keys(upc_text):
                    local_by_plu_suffix.setdefault(suffix_key, []).append(r)

    # index alt canonical keys too
    alt_index: dict[str, list[dict]] = {}

    # De-duplicate CoPOS items by canonical key first (keep representative)
    grouped: dict[str, list[dict]] = {}
    order: list[str] = []
    for it in copos_items:
        key = it["canonical_key"] or ("RAW:" + it["item_code"].upper())
        it = {**it, "canonical_key": key}
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(it)

    entries: list[dict] = []
    for key in order:
        group = grouped[key]
        def rank(it):
            internal = nz.parse_number(it.get("item_internal"))
            return (it.get("active") == "Y",
                    bool(it.get("description")),
                    it.get("unit_srp") is not None,
                    internal if internal is not None else 0.0,
                    (it.get("item_internal") or "0"))
        # stable: prefer active, described, priced, latest internal number
        try:
            best = max(reversed(group), key=rank)
        except Exception:
            best = group[-1]
        duplicates = [it for it in group if it is not best]
        best = dict(best)

        matches = local_by_key.get(key, [])
        match_method = "alias" if (key in alias_keys and matches) else "gtin"
        if not matches and best.get("alt_canonical_key"):
            matches = local_by_key.get(best["alt_canonical_key"], [])
            match_method = "alt_code"
        if not matches:
            # try exact code string for non-GTIN codes (PLUs etc.)
            matches = local_by_alt_form.get(best["item_code"].strip().upper(), [])
            match_method = "code"
        if not matches:
            # PLU suffix cross-check fallback for zero-padded local UPCs:
            # CoPOS code 50128 (canonical PLU:50128) can match a local
            # 000000050128 by last-3..6 digits; only incomplete local rows
            # participate and ambiguous suffix collisions are skipped.
            plu_keys: list[str] = []
            if str(key).startswith("PLU:"):
                plu_keys.append(str(key))
            alt_key = str(best.get("alt_canonical_key") or "")
            if alt_key.startswith("PLU:") and alt_key not in plu_keys:
                plu_keys.append(alt_key)
            cross_matches: list[dict] = []
            for plu_key in plu_keys:
                for candidate_row in local_by_plu_suffix.get(plu_key, []):
                    if candidate_row not in cross_matches:
                        cross_matches.append(candidate_row)
            if cross_matches and len({m.get("upc") for m in cross_matches}) <= 1:
                matches = cross_matches
                match_method = "plu_suffix"
        if matches:
            matches = sorted(matches, key=lambda r: (
                r.get("qty", 0) > 0, bool(r.get("title")), r["source_db"] == mapping.data.get("target_label")))
            primary = matches[0]
            entry = _plan_matched(best, primary, matches[1:], rev_cats, mapping,
                                  match_method, selected_fields, categories_by_code)
            entry["status"] = "matched"
        else:
            entry = _plan_new(best, rev_cats, mapping, categories_by_code,
                              selected_fields)
            entry["status"] = "new"
        if duplicates:
            entry["duplicates_copos"] = [
                {"item_code": d["item_code"], "description": d.get("description", ""),
                 "active": d.get("active", ""), "qty_on_hand": d.get("qty_on_hand", 0),
                 "alt_code": d.get("alt_code", "")}
                for d in duplicates
            ]
        entry["copos"] = best
        entry["copos_category_display"] = _copos_category_local(
            best.get("category_code", ""), {}, categories_by_code or {})[0] or best.get("category_code", "") or ""
        entries.append(entry)

    counts = {"matched": 0, "new": 0, "conflicts": 0, "duplicate_copos": 0, "skipped": 0}
    for e in entries:
        counts[e["status"]] = counts.get(e["status"], 0) + 1
        if e.get("conflicts"):
            counts["conflicts"] += len(e["conflicts"])
        counts["duplicate_copos"] += len(e.get("duplicates_copos", []))
    return {"entries": entries, "counts": counts,
            "local_rows": len(local_rows),
            "local_categories": catalog["categories"],
            "selected_fields": selected_fields,
            "db_slugs": list(db_slugs) if db_slugs else None}


def _copos_category_local(code: str, rev_cats: dict[str, str],
                          categories_by_code: dict) -> tuple[str, bool]:
    c = (code or "").strip().upper()
    if not c:
        return "", False
    if c in rev_cats:
        return rev_cats[c], True
    cat = categories_by_code.get(c) or categories_by_code.get((code or "").strip())
    if cat and cat.get("description"):
        return nz.category_description(cat["description"]), False
    return "", False


def _plan_matched(it: dict, local: dict, other_matches: list[dict],
                  rev_cats: dict[str, str], mapping: MappingConfig,
                  match_method: str, fields: list[str] | None = None,
                  categories_by_code: dict | None = None) -> dict:
    selected = set(fields) if fields is not None else set(ALL_IMPORT_FIELDS)
    cat_local, cat_mapped = _copos_category_local(it.get("category_code", ""), rev_cats,
                                                 categories_by_code or {})
    copos_brand = nz.clean_text(it.get("brand_code", ""))
    copos_price = _comparable_price(it.get("unit_srp"))
    local_price = _comparable_price(local.get("price"))
    copos_vendor = nz.clean_text(it.get("vendor_code", "") or it.get("vendor", ""))
    local_vendor = nz.clean_text(local.get("vendor") or local.get("manufacturer") or "")
    copos_cost = nz.parse_number(it.get("unit_cost"))
    local_cost = nz.parse_number(local.get("cost"))
    local_title = nz.clean_text(local.get("title", ""))
    copos_title = nz.clean_text(it.get("description", ""))
    copos_size = nz.clean_size(it.get("pack_size", ""))
    local_brand = nz.clean_text(local.get("brand", ""))
    local_category = nz.clean_text(local.get("category", ""))
    local_size = nz.clean_size(local.get("size", ""))
    has_vendor = local.get("has_vendor", True)
    has_cost = local.get("has_cost", True)

    # candidate fields: our logical field -> (local_value, copos_value)
    candidates = {}
    if "title" in selected:
        candidates["title"] = (local_title, copos_title)
    if "vendor" in selected and has_vendor:
        candidates["vendor"] = (local_vendor, copos_vendor)
    if "category" in selected:
        candidates["category"] = (local_category, cat_local)
    if "size" in selected:
        candidates["size"] = (local_size, copos_size)
    if "price" in selected:
        candidates["price"] = (local_price, copos_price)
    if "cost" in selected and has_cost:
        candidates["cost"] = (local_cost, copos_cost)
    fill: dict = {}
    conflicts: list[dict] = []
    if "brand" in selected and not local_brand and copos_brand:
        fill["brand"] = copos_brand
    for fieldname, (ours, theirs) in candidates.items():
        theirs_norm = nz.clean_text(theirs) if isinstance(theirs, str) else theirs
        ours_norm = ours
        if fieldname in ("price", "cost"):
            ours_norm = _comparable_price(ours)
            theirs_norm = _comparable_price(theirs)
        if theirs_norm in (None, "", 0, 0.0):
            continue
        if ours_norm in (None, "", 0, 0.0):
            fill[fieldname] = theirs_norm
        elif ours_norm != theirs_norm:
            conflicts.append({"field": fieldname, "ours": ours_norm, "copos": theirs_norm})
    # category mismatch when CoPOS had a code but no reverse mapping: informational
    copos_cat_desc = it.get("category_code", "")
    return {
        "canonical_key": it["canonical_key"],
        "item_code": it["item_code"],
        "match_method": match_method,
        "local": {
            "upc": local["upc"], "db": local["source_db"], "slug": local["source_slug"],
            "file": local["source_file"], "title": local_title,
            "brand": local_brand, "vendor": local_vendor,
            "category": local_category, "size": local_size,
            "price": local_price, "cost": local_cost, "qty": local.get("qty", 0),
        },
        "other_local_matches": [
            {"upc": m["upc"], "db": m["source_db"], "title": m.get("title", "")}
            for m in other_matches
        ],
        "fill": fill,
        "conflicts": conflicts,
        "copos_category_mapped": cat_mapped,
    }


def _plan_new(it: dict, rev_cats: dict[str, str], mapping: MappingConfig,
              categories_by_code: dict | None = None,
              fields: list[str] | None = None) -> dict:
    selected = set(fields) if fields is not None else set(ALL_IMPORT_FIELDS)
    cat_local, cat_mapped = _copos_category_local(
        it.get("category_code", ""), rev_cats, categories_by_code or {})
    title = nz.clean_text(it.get("description", ""))
    price = _comparable_price(it.get("unit_srp"))
    qty = it.get("qty_on_hand") or 0
    # New-product UPC: strip pack suffix; keep PLU notation for non-GTIN codes.
    upc = nz.display_upc(it["item_code"])
    product: dict = {"upc": upc}
    if "title" in selected:
        product["title"] = title
    if "brand" in selected:
        product["brand"] = nz.clean_text(it.get("brand_code", ""))
    if "vendor" in selected:
        product["vendor"] = nz.clean_text(it.get("vendor_code", "") or it.get("vendor", ""))
    if "category" in selected:
        product["category"] = cat_local
    if "size" in selected:
        product["size"] = nz.clean_size(it.get("pack_size", ""))
    if "price" in selected:
        product["lowest_price"] = price
        product["highest_price"] = price
    if "cost" in selected:
        product["cost"] = nz.parse_number(it.get("unit_cost"))
    if "qty_on_hand" in selected:
        product["quantity_on_hand"] = int(qty) if qty and qty > 0 else 0
    product["lookup_status"] = "found" if ("title" in selected and title) else "not_found"
    product["lookup_sources"] = "copos"
    return {
        "canonical_key": it["canonical_key"],
        "item_code": it["item_code"],
        "match_method": "",
        "local": None,
        "other_local_matches": [],
        "fill": product,
        "conflicts": [],
        "copos_category_mapped": cat_mapped,
    }


# ---------------------------------------------------------------------------
# Applying an import plan to local barcode-inventory SQLite DBs
# ---------------------------------------------------------------------------
def _backup_dir(barcode_dir: str) -> str:
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.abspath(barcode_dir)
    if os.path.isfile(path) or path.lower().endswith((".db", ".sqlite", ".sqlite3")):
        base = os.path.dirname(path)
    else:
        base = path
    dest = os.path.join(base, "backups", f"copos-bridge-{stamp}")
    os.makedirs(dest, exist_ok=True)
    return dest


def _backup_db_files(barcode_dir: str, paths: list[str], dest: str) -> None:
    """Consistent SQLite backups (safe with WAL) of the touched databases."""
    for p in sorted(set(paths)):
        if not os.path.isfile(p):
            continue
        target = os.path.join(dest, os.path.basename(p))
        try:
            src = sqlite3.connect(p)
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
        except sqlite3.Error:
            shutil.copy2(p, target)
            for suffix in ("-wal", "-shm"):
                if os.path.isfile(p + suffix):
                    shutil.copy2(p + suffix, target + suffix)


def ensure_products_db(path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(PRODUCT_SCHEMA)
        conn.commit()
    finally:
        conn.close()


def apply_import_plan(plan: dict, barcode_dir: str,
                      target_label: str | None = None,
                      mapping: MappingConfig | None = None,
                      overwrite: bool = False, overwrite_qty: bool = False,
                      apply_new: bool = True, store: BridgeStore | None = None,
                      movement_default_items: list[dict] | None = None) -> dict:
    """Apply a previewed plan.  Local DBs are backed up before any write.

    * matched rows: only empty local fields are filled by default; with
      ``overwrite`` differing title/brand/vendor/category/size/price/cost
      fields are replaced with CoPOS values.
    * quantities are never changed unless ``overwrite_qty`` is set (and even
      then only when CoPOS supplied a QOH value and ``qty_on_hand`` is in the
      plan's selected fields — ``plan['selected_fields']`` is ``None`` when
      all fields were selected).
    * field-restricted plans (built with ``fields=``/CoPOS headings) only ever
      touch the selected fields, for matched rows and for created new rows.
    * new items are inserted into the target labeled database (created on
      demand, matching the barcode-inventory schema); an existing target row
      is only filled-empty for fields present in the plan.
    """
    mapping = mapping or MappingConfig()
    barcode_dir = os.path.abspath(barcode_dir)
    copos_target = _path_is_copos_items_db(barcode_dir)
    target_label = target_label or mapping.data.get("target_label") or "copos-import"
    if copos_target:
        target_path = barcode_dir
    else:
        target_path = os.path.join(barcode_dir, _slug(target_label) + ".db")
        plan_scope = plan.get("db_slugs")
        if (apply_new and plan_scope and os.path.exists(target_path)
                and _slug(target_label) not in {_slug(x) for x in plan_scope}):
            raise ValueError(
                f"Target database {target_label!r} is outside the selected import scope "
                f"({', '.join(plan_scope)}). Pick a selected database or a new label.")
    ts = now_iso()
    today = ts[:10]
    local_target_label = ("CoPOS Simulator" if copos_target else display_label(_slug(target_label)))
    selected_fields = plan.get("selected_fields")  # None => all fields
    qty_allowed = selected_fields is None or "qty_on_hand" in selected_fields

    def _would_change_matched(e: dict) -> bool:
        if e["status"] != "matched":
            return False
        if e.get("fill"):
            return True
        if overwrite and e.get("conflicts"):
            return True
        if (overwrite_qty and qty_allowed and e.get("copos")
                and e["copos"].get("qty_on_hand") is not None):
            return True
        return False

    movement_default_items = list(movement_default_items or [])
    default_path = (mvd.default_database_path(barcode_dir)
                    if movement_default_items else "")
    pending_default = (mvd.filter_pending_items(movement_default_items, barcode_dir)
                       if movement_default_items else [])
    touched_files = set()
    for e in plan["entries"]:
        if _would_change_matched(e):
            touched_files.add(e["local"]["file"])
        elif e["status"] == "new" and apply_new and e.get("fill", {}).get("upc"):
            touched_files.add(target_path)
    if default_path and pending_default:
        touched_files.add(default_path)
    ledger = backups_mod.BackupLedger(barcode_dir)
    backup_record = ledger.create(
        "import-items", target_path, list(touched_files),
        source_files=[os.path.basename(p) for p in (plan.get("source_files") or [])] if isinstance(plan.get("source_files"), list) else [],
        metadata={"target_label": target_label, "fields": selected_fields,
                  "overwrite": bool(overwrite), "overwrite_qty": bool(overwrite_qty),
                  "copos_target": bool(copos_target)},
        summary={"added": 0, "updated": 0, "skipped": 0,
                 "default_new": len(pending_default)},
    )
    backup = backup_record["backup_dir"]
    if target_path in touched_files and not copos_target:
        ensure_products_db(target_path)

    summary = {"added": 0, "updated": 0, "skipped": 0,
               "default_new": len(pending_default), "default_added": 0,
               "default_db": default_path,
               "default_items": [],
               "conflicts": sum(len(e.get("conflicts", [])) for e in plan["entries"]
                                if e["status"] == "matched"),
               "duplicates_copos": 0, "backup_dir": backup,
               "backup_id": backup_record["id"], "target_db": target_path,
               "fields": selected_fields, "items": []}
    conns: dict[str, sqlite3.Connection] = {}

    def conn_for(path: str) -> sqlite3.Connection:
        if path not in conns:
            c = sqlite3.connect(path)
            c.row_factory = sqlite3.Row
            conns[path] = c
        return conns[path]

    def _items_cols(conn: sqlite3.Connection) -> set[str]:
        return _table_columns(conn, "items")

    def _next_item_int(conn: sqlite3.Connection) -> int:
        try:
            row = conn.execute("SELECT COALESCE(MAX(item_int), 0) + 1 FROM items").fetchone()
            return int(row[0] or 1)
        except (sqlite3.Error, TypeError, ValueError):
            return 1

    try:
        for e in plan["entries"]:
            copos = e.get("copos", {})
            if e["status"] == "matched":
                local = e["local"]
                fields = dict(e.get("fill", {}))
                c = conn_for(local["file"])
                conn = c
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
                if overwrite:
                    for conflict in e.get("conflicts", []):
                        fields[conflict["field"]] = conflict["copos"]
                if overwrite_qty and qty_allowed and copos and copos.get("qty_on_hand") is not None:
                    fields["quantity_on_hand"] = int(copos.get("qty_on_hand") or 0)
                item_cols = _items_cols(c)
                if item_cols and not cols:
                    # CoPOS simulator items table backend
                    field_map = {
                        "title": "description", "brand": "brand_code",
                        "vendor": "vendor_code", "category": "category_code",
                        "size": "pack_size", "price": "unit_srp",
                        "cost": "unit_cost", "quantity_on_hand": "qty_on_hand",
                    }
                    mapped: dict = {}
                    for k, v in fields.items():
                        col = field_map.get(k)
                        if not col:
                            continue
                        if k == "category":
                            v = nz.clean_text(copos.get("category_code") or v)
                        if k in ("price", "cost", "quantity_on_hand"):
                            num = nz.parse_number(v)
                            if num is None:
                                continue
                            v = int(num) if k == "quantity_on_hand" else num
                        mapped[col] = v
                    mapped = {k: v for k, v in mapped.items() if k in item_cols}
                    if not mapped:
                        summary["skipped"] += 1
                        summary["items"].append({"upc": local["upc"], "status": "unchanged"})
                        if store is not None:
                            store.upsert_link(e["canonical_key"], local["upc"], local["db"],
                                              local["title"], e.get("match_method", "gtin"))
                        continue
                    sets = [f"{k}=?" for k in mapped]
                    vals = list(mapped.values())
                    if "updated_at" in item_cols:
                        sets.append("updated_at=?"); vals.append(ts)
                    c.execute(f"UPDATE items SET {', '.join(sets)} WHERE code=?",
                              vals + [local["upc"]])
                    summary["updated"] += 1
                    summary["items"].append({"upc": local["upc"], "status": "updated",
                                             "fields": sorted(mapped.keys())})
                    if store is not None:
                        store.upsert_link(e["canonical_key"], local["upc"], local["db"],
                                          local["title"], e.get("match_method", "gtin"))
                    continue
                if "price" in fields:
                    price_val = fields.pop("price")
                    if "srp" in cols or "lowest_price" not in cols:
                        fields["srp"] = price_val
                    else:
                        fields["lowest_price"] = price_val
                        fields["highest_price"] = price_val
                if "lowest_price" in fields and "lowest_price" not in cols:
                    price_val = fields.pop("lowest_price")
                    fields.pop("highest_price", None)
                    fields["srp"] = price_val
                if "manufacturer" in fields and "manufacturer" not in cols and "vendor" in cols:
                    fields["vendor"] = fields.pop("manufacturer")
                if "vendor" in fields and "vendor" not in cols and "manufacturer" in cols:
                    fields["manufacturer"] = fields.pop("vendor")
                if "quantity_on_hand" in fields and ("shelf_stock" in cols or "back_stock" in cols):
                    target_qty = max(0, int(fields["quantity_on_hand"] or 0))
                    old_back = 0
                    if "back_stock" in cols:
                        br = conn.execute("SELECT back_stock FROM products WHERE upc=?",
                                          (local["upc"],)).fetchone()
                        old_back = max(0, int((br[0] if br else 0) or 0))
                    fields["quantity_on_hand"] = target_qty
                    if "shelf_stock" in cols:
                        fields["shelf_stock"] = target_qty - min(old_back, target_qty)
                    if "back_stock" in cols:
                        fields["back_stock"] = min(old_back, target_qty)
                if not fields:
                    summary["skipped"] += 1
                    summary["items"].append({"upc": local["upc"], "status": "unchanged"})
                    if store is not None:
                        store.upsert_link(e["canonical_key"], local["upc"], local["db"],
                                          local["title"], e.get("match_method", "gtin"))
                    continue
                if "srp" in cols:
                    if "lowest_price" in fields:
                        fields_pop = fields.pop("lowest_price")
                        fields.pop("highest_price", None)
                        fields["srp"] = fields_pop
                    if "manufacturer" in fields and "vendor" in cols:
                        fields["vendor"] = fields.pop("manufacturer")
                sets = []
                vals = []
                for k, v in fields.items():
                    if k not in cols:
                        continue
                    sets.append(f"{k}=?")
                    vals.append(v)
                if not sets:
                    summary["skipped"] += 1
                    summary["items"].append({"upc": local["upc"], "status": "unchanged"})
                    continue
                if "updated_at" in cols:
                    sets.append("updated_at=?")
                    vals.append(ts)
                if "updated_by" in cols:
                    sets.append("updated_by=?")
                    vals.append("copos-bridge")
                conn.execute(f"UPDATE products SET {', '.join(sets)} WHERE upc=?", vals + [local["upc"]])
                summary["updated"] += 1
                summary["items"].append({"upc": local["upc"], "status": "updated",
                                         "fields": sorted(fields.keys())})
                if store is not None:
                    store.upsert_link(e["canonical_key"], local["upc"], local["db"],
                                      local["title"], e.get("match_method", "gtin"))
            elif e["status"] == "new":
                if not apply_new:
                    summary["skipped"] += 1
                    summary["items"].append({"upc": e["fill"].get("upc", ""), "status": "skipped_new"})
                    continue
                p = dict(e["fill"])
                upc = p.get("upc", "")
                if not upc:
                    summary["skipped"] += 1
                    continue
                c = conn_for(target_path)
                if copos_target:
                    item_cols = _items_cols(c)
                    field_map = {
                        "title": "description", "brand": "brand_code",
                        "vendor": "vendor_code", "category": "category_code",
                        "size": "pack_size", "price": "unit_srp",
                        "cost": "unit_cost", "quantity_on_hand": "qty_on_hand",
                    }
                    mapped = {}
                    for k, v in p.items():
                        if k in ("price", "lowest_price", "highest_price"):
                            col = "unit_srp"
                        else:
                            col = field_map.get(k)
                        if not col:
                            continue
                        if k == "category":
                            v = nz.clean_text((e.get("copos") or {}).get("category_code") or v)
                        if k in ("price", "lowest_price", "highest_price", "cost", "quantity_on_hand"):
                            num = nz.parse_number(v)
                            if num is None:
                                continue
                            if k in ("price", "lowest_price", "highest_price"):
                                if "unit_srp" in mapped:
                                    continue
                                v = num
                            elif k == "quantity_on_hand":
                                v = int(num)
                            else:
                                v = num
                        mapped[col] = v
                    mapped = {k: v for k, v in mapped.items() if k in item_cols}
                    existing = c.execute("SELECT * FROM items WHERE code=?", (upc,)).fetchone()
                    if existing:
                        sets, vals, changed = [], [], []
                        for k, v in mapped.items():
                            if v in (None, "", 0, 0.0):
                                continue
                            oldv = existing[k] if k in existing.keys() else None
                            if oldv in (None, "", 0, 0.0):
                                sets.append(f"{k}=?"); vals.append(v); changed.append(k)
                        if changed:
                            if "updated_at" in item_cols:
                                sets.append("updated_at=?"); vals.append(ts)
                            c.execute(f"UPDATE items SET {', '.join(sets)} WHERE code=?",
                                      vals + [upc])
                            summary["updated"] += 1
                            summary["items"].append({"upc": upc, "status": "updated_existing_target",
                                                     "fields": sorted(changed)})
                        else:
                            summary["skipped"] += 1
                            summary["items"].append({"upc": upc, "status": "exists_in_target"})
                        continue
                    insert_vals = dict(mapped)
                    insert_vals["code"] = upc
                    insert_vals.setdefault("active", "Y")
                    insert_vals.setdefault("item_units", "EA")
                    if "item_int" in item_cols:
                        insert_vals.setdefault("item_int", _next_item_int(c))
                    if "created_at" in item_cols:
                        insert_vals.setdefault("created_at", ts)
                    if "updated_at" in item_cols:
                        insert_vals["updated_at"] = ts
                    keys = [k for k in insert_vals if k in item_cols]
                    c.execute(f"INSERT INTO items({', '.join(keys)}) VALUES({', '.join('?' * len(keys))})",
                              [insert_vals[k] for k in keys])
                    summary["added"] += 1
                    summary["items"].append({"upc": upc, "status": "added"})
                    if store is not None:
                        store.upsert_link(e["canonical_key"], upc, local_target_label,
                                          p.get("title", ""), "new")
                    continue
                cols = {r["name"] for r in c.execute("PRAGMA table_info(products)").fetchall()}
                if "srp" in cols and "lowest_price" not in cols and "lowest_price" in p:
                    price_val = p.pop("lowest_price")
                    p.pop("highest_price", None)
                    p["srp"] = price_val
                if "vendor" in cols and "manufacturer" not in cols and "manufacturer" in p:
                    p["vendor"] = p.pop("manufacturer")
                if "manufacturer" in cols and "vendor" not in cols and "vendor" in p:
                    p["manufacturer"] = p.pop("vendor")
                existing = c.execute("SELECT * FROM products WHERE upc=?", (upc,)).fetchone()
                if existing:
                    # never clobber an existing target row silently: fill-empty
                    # only, and only for fields present in this plan selection.
                    sets, vals, changed = [], [], []
                    for k, v in p.items():
                        if k in ("upc", "lookup_status", "lookup_sources") or k not in cols:
                            continue
                        if v in (None, "", 0, 0.0):
                            continue
                        oldv = existing[k] if k in existing.keys() else None
                        if oldv in (None, "", 0, 0.0):
                            sets.append(f"{k}=?"); vals.append(v); changed.append(k)
                    if changed:
                        if "updated_at" in cols:
                            sets.append("updated_at=?"); vals.append(ts)
                        if "updated_by" in cols:
                            sets.append("updated_by=?"); vals.append("copos-bridge")
                        c.execute(f"UPDATE products SET {', '.join(sets)} WHERE upc=?", vals + [upc])
                        summary["updated"] += 1
                        summary["items"].append({"upc": upc, "status": "updated_existing_target",
                                                 "fields": sorted(set(changed))})
                    else:
                        summary["skipped"] += 1
                        summary["items"].append({"upc": upc, "status": "exists_in_target"})
                    continue
                p.setdefault("created_at", ts)
                p["updated_at"] = ts
                p["created_by"] = "copos-bridge"
                p["updated_by"] = "copos-bridge"
                if ("shelf_stock" in cols or "back_stock" in cols) and "quantity_on_hand" in p:
                    qty = max(0, int(p.get("quantity_on_hand") or 0))
                    if "shelf_stock" in cols:
                        p["shelf_stock"] = qty
                    if "back_stock" in cols:
                        p["back_stock"] = 0
                if "rev" in cols:
                    p["rev"] = 0
                keys = [k for k in p if k in cols]
                c.execute(
                    f"INSERT INTO products({', '.join(keys)}) VALUES({', '.join('?' * len(keys))})",
                    [p[k] for k in keys],
                )
                summary["added"] += 1
                summary["items"].append({"upc": upc, "status": "added"})
                if store is not None:
                    store.upsert_link(e["canonical_key"], upc, display_label(_slug(target_label)),
                                      p.get("title", ""), "new")
            if e.get("duplicates_copos"):
                summary["duplicates_copos"] += len(e["duplicates_copos"])
        for c in conns.values():
            c.commit()
    finally:
        for c in conns.values():
            c.close()

    # Legacy movement files: unmatched UPC/PLU codes go into the Default
    # database (same policy as the daily movement import) instead of the
    # generic item target/database switch.
    if pending_default:
        default_res = mvd.apply_new_items(pending_default, barcode_dir, actor="CoPOS Bridge")
        summary["default_added"] = int(default_res.get("added") or 0)
        summary["default_items"] = list(default_res.get("added_upcs") or [])
        summary["default_db"] = default_res.get("default_db") or default_path

    ledger.finalize(backup_record["id"], summary={
        "added": summary["added"], "updated": summary["updated"],
        "skipped": summary["skipped"], "conflicts": summary["conflicts"],
        "duplicates_copos": summary["duplicates_copos"],
        "default_added": summary.get("default_added", 0),
        "target_db": summary["target_db"],
    }, status="applied")
    if store is not None:
        summary["entries"] = len(plan["entries"])
        summary["source"] = "copos"
        store.audit("import", "apply", summary["target_db"],
                    json.dumps({"fields": summary.get("fields"),
                                "default_added": summary.get("default_added", 0),
                                **{k: summary[k] for k in ("added", "updated", "skipped",
                                                           "conflicts", "duplicates_copos")}}))
    return summary


# ---------------------------------------------------------------------------
# Other CoPOS file imports into the staging store
# ---------------------------------------------------------------------------
def import_items_file(path: str, store: BridgeStore) -> dict:
    rows = parse_copos_items_file(path)
    res = store.upsert_items(rows, source_file=os.path.basename(path))
    res["parsed"] = len(rows)
    return res


def import_categories_file(path: str, store: BridgeStore) -> dict:
    rows = fmt.parse_category_text(fmt._read_text(path))
    res = store.upsert_categories(rows, source_file=os.path.basename(path))
    res["parsed"] = len(rows)
    return res


def import_pricing_file(path: str, store: BridgeStore, update_items: bool = True) -> dict:
    rows = fmt.parse_pricing_text(fmt._read_text(path))
    if update_items and rows:
        by_code = {r["code"]: r for r in rows}
        parsed = [p for p in parse_copos_items_file_from_pricing(path)]
        res = store.upsert_items(parsed, source_file=os.path.basename(path))
        return {"parsed": len(rows), **res}
    return {"parsed": len(rows), "stored": 0}


def parse_copos_items_file_from_pricing(path: str) -> list[dict]:
    """Convert price-file rows into partial item rows to patch staged items."""
    out = []
    for r in fmt.parse_pricing_text(fmt._read_text(path)):
        code = nz.clean_text(r.get("code", ""))
        if not code:
            continue
        out.append({
            "item_code": code,
            "canonical_key": nz.canonical_code(code),
            "description": nz.clean_description(r.get("description", "")),
            "unit_cost": r.get("unit_cost"),
            "unit_srp": r.get("unit_srp"),
            "qty_case": r.get("qty_case"),
            "case_cost": r.get("case_cost"),
            "case_retail": r.get("case_retail"),
            "raw_json": json.dumps(r, sort_keys=True),
        })
    return out


def import_sale_file(path: str, store: BridgeStore) -> dict:
    rows = fmt.parse_sale_file_text(fmt._read_text(path))
    for r in rows:
        r["starts_on"] = nz.parse_date_iso(r.get("starts_on", ""))
        r["ends_on"] = nz.parse_date_iso(r.get("ends_on", ""))
    res = store.upsert_sale_sheet(rows, source_file=os.path.basename(path))
    # Patch staged items with sale fields so previews can surface them.
    patches = []
    for r in rows:
        code = nz.clean_text(r.get("code", ""))
        if not code:
            continue
        patches.append({
            "item_code": code, "canonical_key": nz.canonical_code(code),
            "description": nz.clean_description(r.get("description", "")),
            "sale_price": r.get("sale_price"), "sale_cost": r.get("sale_cost"),
            "sale_starts": r.get("starts_on", ""), "sale_ends": r.get("ends_on", ""),
        })
    if patches:
        store.upsert_items(patches, source_file=os.path.basename(path))
    res["parsed"] = len(rows)
    return res


def import_movement_file(path: str, store: BridgeStore) -> dict:
    rows = fmt.parse_movement_text(fmt._read_text(path))
    res = store.upsert_movement(rows, source_file=os.path.basename(path))
    # also patch staged items sales_6mo / last sold where code matches
    patches = []
    for r in rows:
        code = nz.clean_text(r.get("code", ""))
        if not code:
            continue
        patches.append({
            "item_code": code, "canonical_key": nz.canonical_code(code),
            "description": r.get("description", ""),
            "sales_6mo": r.get("sold_6mo"),
            "date_last_sold": nz.parse_date_iso(r.get("date_last_sold", "")),
            "date_added": nz.parse_date_iso(r.get("date_added", "")),
        })
    if patches:
        store.upsert_items(patches, source_file=os.path.basename(path))
    res["parsed"] = len(rows)
    res["top_products"] = fmt.top_movement_products(rows, 10)
    return res


def import_daily_movement_file(path: str, store: BridgeStore) -> dict:
    """Parse + store the CoPOS Option 3.21 daily sales/spoilage report."""
    parsed = fmt.parse_daily_movement_report(fmt._read_text(path))
    res = store.upsert_daily_movement(
        parsed["rows"], parsed["metadata"], parsed.get("totals") or {},
        source_file=os.path.basename(path))
    rows = parsed["rows"]
    return {
        **res,
        "parsed": len(rows),
        "qty_sold": sum(float(r.get("qty_sold") or 0) for r in rows),
        "qty_spoiled": sum(float(r.get("qty_spoiled") or 0) for r in rows),
        "from_date": res.get("period_start"),
        "to_date": res.get("period_end"),
        "summary": parsed["metadata"].get("summary") or {},
        "totals": parsed.get("totals") or {},
        "top_products": _daily_top_products(rows, 10),
    }


def _daily_top_products(rows, limit=10):
    import daily_movement as dm
    return dm.top_daily_products_from_parsed(rows, limit)


def import_tlog_file(path: str, store: BridgeStore) -> dict:
    txns = fmt.parse_tlog_file(path)
    res = store.upsert_sales(txns, source_file=os.path.basename(path))
    res["parsed_transactions"] = len(txns)
    res["summary"] = store.sales_summary()
    return res


def import_counts_file(path: str, store: BridgeStore) -> dict:
    rows, month = parse_copos_counts_file(path)
    res = store.upsert_counts(rows, count_month=month, source_file=os.path.basename(path))
    res["parsed"] = len(rows)
    res["count_month"] = month
    return res


def import_location_file(path: str, store: BridgeStore) -> dict:
    rows = fmt.parse_locations_text(fmt._read_text(path))
    for r in rows:
        store.set_meta(f"location:{r['code']}", json.dumps(r, sort_keys=True))
    return {"parsed": len(rows)}


IMPORT_HANDLERS = {
    "items": lambda path, store: import_items_file(path, store),
    "categories": import_categories_file,
    "pricing": lambda path, store: import_pricing_file(path, store),
    "sale_file": import_sale_file,
    "movement": import_movement_file,
    "daily_movement": import_daily_movement_file,
    "tlog": import_tlog_file,
    "counts": import_counts_file,
    "location": import_location_file,
}


# ---------------------------------------------------------------------------
# Inventory count comparison (CoPOS counts vs local QOH)
# ---------------------------------------------------------------------------
def compare_counts(store: BridgeStore, catalog: dict, mapping: MappingConfig | None = None,
                   count_month: str | None = None, db_slugs=None) -> dict:
    rows = store.counts(count_month or None)
    if count_month:
        rows = [r for r in rows if r["count_month"] == count_month]
    local_by_key: dict[str, list[dict]] = {}
    local_by_plu_suffix: dict[str, list[dict]] = {}
    alias_keys: set[str] = set()
    allowed_slugs = {str(x).lower() for x in db_slugs} if db_slugs else None
    local_rows = catalog["rows"]
    if allowed_slugs is not None:
        local_rows = [r for r in catalog["rows"]
                      if str(r.get("source_slug", "")).lower() in allowed_slugs]
    for r in local_rows:
        if r["canonical_key"]:
            local_by_key.setdefault(r["canonical_key"], []).append(r)
        upc_text = nz.clean_text(r.get("upc"))
        for alias in mr.alias_candidates(upc_text, mapping):
            akey = nz.canonical_code(alias)
            if akey and akey != r.get("canonical_key"):
                alias_keys.add(akey)
                bucket = local_by_key.setdefault(akey, [])
                if r not in bucket:
                    bucket.append(r)
        if nz.is_zero_padded_plu(upc_text):
            title_text = nz.clean_text(r.get("title") or r.get("description") or "")
            status_text = nz.clean_text(r.get("lookup_status") or "").lower()
            if not title_text or status_text == "not_found":
                for suffix_key in nz.plu_crosscheck_plu_keys(upc_text):
                    local_by_plu_suffix.setdefault(suffix_key, []).append(r)
    entries = []
    dates_seen = sorted({r["count_month"] for r in rows if r["count_month"]})
    latest_month = count_month or (dates_seen[-1] if dates_seen else "")
    if dates_seen and not count_month:
        rows = [r for r in rows if r["count_month"] == latest_month]
    totals = {"matched": 0, "unknown": 0, "variance_rows": 0,
              "local_qty": 0, "copos_qty": 0}
    for r in rows:
        key = r["canonical_key"]
        matches = local_by_key.get(key, [])
        plu_matched = False
        if not matches and str(key).startswith("PLU:"):
            cross_matches = local_by_plu_suffix.get(key, [])
            if cross_matches and len({m.get("upc") for m in cross_matches}) <= 1:
                matches = cross_matches
                plu_matched = True
        copos_qty = nz.parse_number(r["quantity"]) or 0.0
        if not matches:
            totals["unknown"] += 1
            entries.append({"status": "unknown", "item_code": r["item_code"],
                            "description": r["description"], "copos_qty": copos_qty,
                            "local_qty": None, "delta": None, "local": None,
                            "match_method": ""})
            continue
        totals["copos_qty"] += copos_qty
        primary = max(matches, key=lambda x: (
            x.get("qty", 0) > 0, bool(x.get("title")), x.get("qty", 0)))
        local_qty = primary.get("qty") or 0
        totals["matched"] += 1
        totals["local_qty"] += local_qty
        delta = copos_qty - local_qty
        if delta:
            totals["variance_rows"] += 1
        entries.append({
            "status": "match" if delta == 0 else "variance",
            "item_code": r["item_code"], "description": r["description"] or primary.get("title", ""),
            "copos_qty": copos_qty, "local_qty": local_qty, "delta": delta,
            "match_method": "plu_suffix" if plu_matched else ("alias" if key in alias_keys else "code"),
            "local": {"upc": primary["upc"], "db": primary["source_db"],
                      "file": primary["source_file"], "title": primary.get("title", ""),
                      "qty": local_qty},
            "other_local_matches": [
                {"upc": m["upc"], "db": m["source_db"]} for m in matches[1:]
            ],
        })
    return {"count_month": latest_month, "entries": entries, "totals": totals,
            "local_catalog_rows": len(local_rows)}


def apply_counts(comparison: dict, barcode_dir: str,
                 store: BridgeStore | None = None,
                 extra_files: list[str] | None = None) -> dict:
    """Set matched local rows' quantity_on_hand to the CoPOS counted quantity."""
    barcode_dir = os.path.abspath(barcode_dir)
    ts = now_iso()
    touched = {e["local"]["file"] for e in comparison["entries"]
               if e["status"] in ("match", "variance") and e.get("local")}
    for extra in extra_files or []:
        extra = os.path.abspath(str(extra or ""))
        if extra and os.path.exists(extra):
            touched.add(extra)
    ledger = backups_mod.BackupLedger(barcode_dir)
    backup_record = ledger.create(
        "import-counts", barcode_dir, list(touched),
        metadata={"count_month": comparison.get("count_month", "")},
        summary={"updated": 0},
    )
    backup = backup_record["backup_dir"]
    updated = 0
    items = []
    conns: dict[str, sqlite3.Connection] = {}
    try:
        for e in comparison["entries"]:
            if e["status"] not in ("match", "variance") or not e.get("local"):
                continue
            local = e["local"]
            target_qty = int(round(e["copos_qty"] or 0))
            path = local["file"]
            if path not in conns:
                conns[path] = sqlite3.connect(path)
            c = conns[path]
            cols = {r[1] for r in c.execute("PRAGMA table_info(products)").fetchall()}
            item_cols = _table_columns(c, "items")
            if item_cols and not cols:
                sets, vals = ["qty_on_hand=?"], [target_qty]
                if "updated_at" in item_cols:
                    sets.append("updated_at=?"); vals.append(ts)
                c.execute(f"UPDATE items SET {', '.join(sets)} WHERE code=?",
                          vals + [local["upc"]])
                updated += 1
                items.append({"upc": local["upc"], "db": local["db"],
                              "old_qty": e["local_qty"], "new_qty": target_qty})
                continue
            sets, vals = ["quantity_on_hand=?"], [target_qty]
            if "shelf_stock" in cols or "back_stock" in cols:
                old_back = 0
                if "back_stock" in cols:
                    br = c.execute("SELECT back_stock FROM products WHERE upc=?",
                                   (local["upc"],)).fetchone()
                    old_back = max(0, int((br[0] if br else 0) or 0))
                new_back = min(old_back, max(0, target_qty))
                new_shelf = max(0, target_qty) - new_back
                if "shelf_stock" in cols:
                    sets.append("shelf_stock=?"); vals.append(new_shelf)
                if "back_stock" in cols:
                    sets.append("back_stock=?"); vals.append(new_back)
            if "updated_at" in cols:
                sets.append("updated_at=?"); vals.append(ts)
            if "updated_by" in cols:
                sets.append("updated_by=?"); vals.append("copos-bridge")
            c.execute(f"UPDATE products SET {', '.join(sets)} WHERE upc=?",
                      vals + [local["upc"]])
            updated += 1
            items.append({"upc": local["upc"], "db": local["db"],
                          "old_qty": e["local_qty"], "new_qty": target_qty})
        for c in conns.values():
            c.commit()
    finally:
        for c in conns.values():
            c.close()
    ledger.finalize(backup_record["id"], summary={
        "updated": updated,
        "count_month": comparison.get("count_month", ""),
    }, status="applied")
    if store is not None:
        store.audit("import", "apply-counts", comparison.get("count_month", ""),
                    json.dumps({"updated": updated}))
    return {"updated": updated, "backup_dir": backup,
            "backup_id": backup_record["id"], "items": items,
            "count_month": comparison.get("count_month", "")}


# ---------------------------------------------------------------------------
# Read-only per-UPC lookup (desktop offline fallback for inventory populate)
# ---------------------------------------------------------------------------
def _lookup_standard_candidates(raw_code) -> list[str]:
    raw = nz.clean_text(raw_code).replace("'", "")
    if not raw:
        return []
    candidates: list[str] = []
    def add(c):
        c = nz.clean_text(c)
        if c and c not in candidates:
            candidates.append(c)
    add(raw)
    if raw.isdigit():
        stripped = raw.lstrip("0")
        for n in (8, 12, 13, 14):
            if len(raw) >= n:
                add(raw[-n:])
        if len(raw) == 12:
            add("0" + raw)
        if len(raw) == 13 and raw.startswith("0"):
            add(raw[1:])
        if stripped and 1 <= len(stripped) <= 7:
            add("." + stripped)
    return candidates


def _lookup_code_candidates(raw_code) -> list[str]:
    candidates = _lookup_standard_candidates(raw_code)
    for c in nz.plu_crosscheck_candidates(raw_code):
        if c not in candidates:
            candidates.append(c)
    return candidates


def lookup_copos_items(copos_db_path: str, raw_upcs) -> dict:
    """Read-only CoPOS item lookup against a local copos-sim SQLite database.

    Mirrors the web lookup's UPC candidates (raw, 12/13/14/8-digit suffixes,
    leading-zero 12/13 forms, PLU) and matches item code or alternate code.
    Returns {raw_upc: {item, match_method, match_count, category_description,
    alt_code, source_database}}; never writes to the CoPOS database.
    """
    path = os.path.abspath(str(copos_db_path or ""))
    if not path or not os.path.isfile(path):
        raise FileNotFoundError(f"CoPOS SQLite database not found: {copos_db_path}")
    wanted: list[str] = []
    for raw in (raw_upcs or []):
        clean = nz.clean_text(raw).replace("'", "")
        if clean and clean not in wanted:
            wanted.append(clean)
    if not wanted:
        return {}
    cand_by_raw = {raw: _lookup_code_candidates(raw) for raw in wanted}
    cross_by_raw = {}
    for raw in wanted:
        standard = set(_lookup_standard_candidates(raw))
        cross_by_raw[raw] = {
            c for c in nz.plu_crosscheck_candidates(raw) if c not in standard
        }
    all_candidates = sorted({c for values in cand_by_raw.values() for c in values})
    uri = "file:" + urllib.parse.quote(path) + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        table = "items" if _table_columns(conn, "items") else ("copos_items" if _table_columns(conn, "copos_items") else "")
        if not table:
            raise ValueError("Not a CoPOS items database (missing items table).")
        item_cols = _table_columns(conn, table)
        code_col = "code" if "code" in item_cols else "item_code"
        alt_col = "alt_code" if "alt_code" in item_cols else ""
        cat_table = "categories" if _table_columns(conn, "categories") else (
            "copos_categories" if _table_columns(conn, "copos_categories") else "")
        category_desc: dict[str, str] = {}
        if cat_table:
            try:
                cat_code_col = "code" if "code" in _table_columns(conn, cat_table) else "category_code"
                for cr in conn.execute(f"SELECT * FROM {cat_table}").fetchall():
                    cd = dict(cr)
                    code = nz.clean_text(cd.get(cat_code_col) or cd.get("code"))
                    desc = nz.clean_text(cd.get("description"))
                    if code and desc:
                        category_desc[code] = desc
            except sqlite3.Error:
                category_desc = {}
        rows_by_code: dict[str, sqlite3.Row] = {}
        rows_by_alt: dict[str, sqlite3.Row] = {}
        for i in range(0, len(all_candidates), 80):
            chunk = all_candidates[i:i + 80]
            marks = ",".join("?" for _ in chunk)
            sql = f"SELECT * FROM {table} WHERE {code_col} IN ({marks})"
            params: list = list(chunk)
            if alt_col:
                sql += f" OR {alt_col} IN ({marks})"
                params.extend(chunk)
            for row in conn.execute(sql, params).fetchall():
                code = nz.clean_text(row[code_col])
                if code:
                    rows_by_code[code] = row
                if alt_col:
                    alt = nz.clean_text(row[alt_col])
                    if alt:
                        rows_by_alt[alt] = row
        fallback: dict[str, sqlite3.Row] = {}
        for raw in wanted:
            sql = f"SELECT * FROM {table} WHERE {code_col} = ? COLLATE NOCASE"
            if alt_col:
                sql += f" OR {alt_col} = ? COLLATE NOCASE"
            row = conn.execute(sql, (raw, raw) if alt_col else (raw,)).fetchone()
            if row is not None:
                fallback[raw] = row
    finally:
        conn.close()
    cache_norm: dict[str, dict] = {}
    def normalized_for(row: sqlite3.Row) -> dict:
        code = nz.clean_text(row[code_col])
        if code not in cache_norm:
            raw_dict = dict(row)
            raw_dict["code"] = code
            if "category_code" not in raw_dict:
                raw_dict["category_code"] = ""
            if "alt_code" not in raw_dict:
                raw_dict["alt_code"] = ""
            norm = _normalize_copos_item_rows([raw_dict])
            cache_norm[code] = norm[0] if norm else {}
        return cache_norm[code]
    resolved: dict[str, dict] = {}
    for raw in wanted:
        candidates = cand_by_raw.get(raw) or []
        matched_codes: set[str] = set()
        for c in candidates:
            if c in rows_by_code:
                matched_codes.add(nz.clean_text(rows_by_code[c][code_col]))
            if c in rows_by_alt:
                matched_codes.add(nz.clean_text(rows_by_alt[c][code_col]))
        row = None
        method = ""
        cross = cross_by_raw.get(raw) or set()
        for c in candidates:
            if c in rows_by_code:
                row = rows_by_code[c]
                method = "plu_suffix" if c in cross else "code"
                break
            if c in rows_by_alt:
                row = rows_by_alt[c]
                method = "plu_suffix" if c in cross else "alt_code"
                break
        if row is None and raw in fallback:
            row = fallback[raw]; method = "fallback"
            matched_codes.add(nz.clean_text(row[code_col]))
        if row is None:
            resolved[raw] = {"item": None, "match_method": "", "match_count": 0,
                             "category_description": "", "alt_code": "", "source_database": path}
            continue
        item = normalized_for(row)
        cat = nz.clean_text(item.get("category_code"))
        resolved[raw] = {
            "item": item,
            "match_method": method,
            "match_count": len(matched_codes),
            "category_description": category_desc.get(cat, ""),
            "alt_code": nz.clean_text(item.get("alt_code")),
            "source_database": path,
        }
    return resolved


# ---------------------------------------------------------------------------
# Misc helpers
# ---------------------------------------------------------------------------
def default_sim_db_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "copos-sim", "copos-sim.db")


def default_barcode_dir() -> str:
    """Prefer the barcode-inventory aisle databases folder (multi-database
    selection), falling back to the built copos-sim database only when the
    aisle folder is absent/empty."""
    here = os.path.dirname(os.path.abspath(__file__))
    candidate = os.path.join(os.path.dirname(here), "barcode-inventory", "databases")
    if os.path.isdir(candidate) and any(
        f.lower().endswith((".db", ".sqlite", ".sqlite3")) for f in os.listdir(candidate)
    ):
        return candidate
    sim_db = default_sim_db_path()
    if _path_is_copos_items_db(sim_db):
        return sim_db
    if os.path.isdir(candidate):
        return candidate
    return os.path.join(here, "barcode-inventory-databases")


def default_store_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "copos-bridge.db")


def default_mapping_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "copos-mapping.json")


def import_any_file(path: str, kind: str | None, store: BridgeStore) -> dict:
    """Import one file of an auto/known kind into the staging store."""
    k = kind or fmt.detect_kind(path)
    handler = IMPORT_HANDLERS.get(k)
    if not handler:
        return {"kind": k, "error": f"unsupported file kind: {k}", "file": path}
    res = handler(path, store)
    res["kind"] = k
    res["file"] = os.path.basename(path)
    return res
