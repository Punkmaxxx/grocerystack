"""Clean-room CoPOS-compatible simulator database.

Implements the documented CoPOS file interfaces against a local SQLite store:

  import: ITMCAT.TXT, ITEMS###.TXT, IPTMP###.TXT (pricing), SA######.TXT
          (sale file), in-store location file, INYYYYMM.TXT (counts)
  export: item template file (generic export), category file, movement report,
          inventory count export, transaction log (txLog spec, txMMDDYY.TXT)

All code is original; it targets the publicly documented tab-delimited file
layouts so the copos-bridge translation layer can be tested end to end.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import sqlite3
import zipfile
from typing import Iterable

import copos_codec as codec

NUMERIC_ITEM_FIELDS = {
    "unit_cost", "margin", "unit_srp", "case_cost", "case_retail", "qty_case",
    "single_item_price", "member_price", "bottle_deposit", "tare_weight",
    "expiry_days", "qty_received", "sale_price", "sale_cost", "member_sale_price",
    "qty_on_hand", "reorder_level", "ideal_level", "sales_6mo",
}
DATE_ITEM_FIELDS = {
    "date_added", "date_last_sold", "sale_starts", "sale_ends",
    "member_sale_starts", "member_sale_ends",
}
INT_ITEM_FIELDS = {"item_int"}
ITEM_DB_KEYS = [k for k in codec.ITEM_KEYS if k not in ("code", "old_code")]
MONEY_FIELDS = {"unit_cost", "unit_srp", "case_cost", "case_retail", "single_item_price",
                "member_price", "bottle_deposit", "sale_price", "sale_cost",
                "member_sale_price", "sales_6mo"}

ITEM_DEFAULTS = {
    "department": "1", "item_units": "EA", "food_item": "Y", "random_weight": "N",
    "ebt_eligible": "Y", "discountable": "Y", "taxable": "N", "shelf_tags": "Y",
    "hotlist": "N", "active": "Y", "qty_on_hand": 0.0, "qty_received": 0.0,
}

# ---------------------------------------------------------------------------
# Small date / code helpers (kept local so the simulator repo stays standalone)
# ---------------------------------------------------------------------------
def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def today_iso() -> str:
    return _dt.date.today().isoformat()


def parse_date_iso(value) -> str:
    s = "" if value is None else str(value).strip()
    if not s:
        return ""
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}" if 1 <= mo <= 12 and 1 <= d <= 31 else ""
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2}|\d{4})(?:[ T].*)?", s)
    if m:
        mo, d, y = int(m.group(1)), int(m.group(2)), m.group(3)
        yr = int(y)
        if len(y) == 2:
            yr = 2000 + yr if yr < 80 else 1900 + yr
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{yr:04d}-{mo:02d}-{d:02d}"
        return ""
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return ""


def us_date(iso: str) -> str:
    s = parse_date_iso(iso)
    if not s:
        return ""
    y, m, d = s.split("-")
    return f"{m}/{d}/{y}"


def parse_number(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s or s in ("-", "--", "N/A", "n/a"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace("$", "").replace(",", "").replace("%", "").strip()
    s = re.sub(r"[^0-9.\-]", "", s)
    if s in ("", "-", ".", "-."):
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def flag_yes(value) -> bool:
    """CoPOS flags: Y/N plus tax class suffixes such as Y1/Y2/Y3."""
    return str("" if value is None else value).strip().upper().startswith("Y")


def yn(value, default: str = "N") -> str:
    s = "" if value is None else str(value).strip().lower()
    if s in ("y", "yes", "true", "t", "1"):
        return "Y"
    if s in ("n", "no", "false", "f", "0"):
        return "N"
    return default


def split_pack_suffix(raw) -> tuple[str, str]:
    s = "" if raw is None else str(raw).strip()
    m = re.match(r"^(\d{8,14})\s*[-/]\s*(\d{1,3})$", s)
    if m:
        return m.group(1), m.group(2)
    return s, ""


def canonical_code(raw) -> str:
    s = "" if raw is None else str(raw).strip()
    if not s:
        return ""
    base, _ = split_pack_suffix(s)
    m = re.match(r"^(?:\.|plu\s*[:#]?\s*)(\d{1,7})$", base, re.I)
    if m:
        return "PLU:" + (m.group(1).lstrip("0") or "0")
    if re.fullmatch(r"\d+", base):
        if 8 <= len(base) <= 14:
            return base.zfill(14)
        if 1 <= len(base) <= 7:
            return "PLU:" + (base.lstrip("0") or "0")
        if len(base) > 14:
            return base[:14].zfill(14)
    return "RAW:" + base.upper()


_ZERO_PADDED_PLU_RE = re.compile(r"^0{5,}\d+$")


def is_zero_padded_plu(raw) -> bool:
    """True for PLU-style UPCs padded with at least five leading zeros."""
    s = "" if raw is None else str(raw).strip().replace("'", "")
    base, _ = split_pack_suffix(s)
    return bool(_ZERO_PADDED_PLU_RE.fullmatch(base))


def plu_crosscheck_candidates(raw) -> list[str]:
    """PLU candidates for a 5+ leading-zero padded UPC.

    Covers trailing suffix forms plus scale-style codes carrying one trailing
    check/sequence digit after the PLU (000000800235 -> 80023,
    000000506670 -> 50667, 000000003032 -> 303).
    """
    s = "" if raw is None else str(raw).strip().replace("'", "")
    base, _ = split_pack_suffix(s)
    if not _ZERO_PADDED_PLU_RE.fullmatch(base):
        return []
    out: list[str] = []

    def add(value: str) -> None:
        value = (value or "").strip()
        if value and value not in out:
            out.append(value)

    stripped = base.lstrip("0")
    if stripped and len(stripped) in (4, 6, 8):
        prefix = stripped[:-1]
        if prefix and 1 <= len(prefix) <= 7:
            add(prefix)
            add("." + prefix)
    for n in (6, 5, 4, 3):
        if len(base) < n:
            continue
        suffix = base[-n:]
        digits = suffix.lstrip("0") or "0"
        for candidate in (digits, suffix, "." + digits, "." + suffix):
            add(candidate)
    if stripped and 1 <= len(stripped) <= 7:
        add(stripped)
        add("." + stripped)
    return out


def gtin_check_digit(body: str) -> str:
    total = 0
    for i, ch in enumerate(reversed(body)):
        total += int(ch) * (3 if i % 2 == 0 else 1)
    return str((10 - total % 10) % 10)


def make_gtin(prefix: str, length: int = 12) -> str:
    body = re.sub(r"\D", "", prefix)[: length - 1].ljust(length - 1, "0")
    return body + gtin_check_digit(body)


def _fmt_money(v) -> str:
    if v is None or v == "":
        return ""
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return ""


def _fmt_num(v) -> str:
    if v is None or v == "":
        return ""
    try:
        f = float(v)
        return f"{f:g}"
    except (TypeError, ValueError):
        return str(v)


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------
def _item_column_sql(key: str) -> str:
    if key in NUMERIC_ITEM_FIELDS:
        return f"{key} REAL"
    if key == "item_int":
        return "item_int INTEGER"
    return f"{key} TEXT DEFAULT ''"


def _schema_sql() -> str:
    item_cols = ",\n    ".join(_item_column_sql(k) for k in ITEM_DB_KEYS)
    return f"""
CREATE TABLE IF NOT EXISTS items (
    code TEXT PRIMARY KEY,
    {item_cols},
    created_at TEXT DEFAULT '',
    updated_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS categories (
    code TEXT PRIMARY KEY,
    description TEXT DEFAULT '',
    food_item TEXT DEFAULT 'Y',
    random_weight TEXT DEFAULT 'N',
    margin REAL,
    category_int INTEGER DEFAULT 0,
    updated_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS locations (
    location_code TEXT PRIMARY KEY,
    description TEXT DEFAULT '',
    linear_feet REAL
);
CREATE TABLE IF NOT EXISTS sales_headers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_type TEXT NOT NULL DEFAULT 'S',
    sale_date TEXT NOT NULL,
    txn_no INTEGER NOT NULL,
    register_no TEXT DEFAULT '1',
    cashier TEXT DEFAULT '',
    member_no TEXT DEFAULT '',
    member_internal TEXT DEFAULT '',
    gross_sale REAL DEFAULT 0,
    total_discount REAL DEFAULT 0,
    total_sale REAL DEFAULT 0,
    sales_tax REAL DEFAULT 0,
    net_sale REAL DEFAULT 0,
    items_count INTEGER DEFAULT 0,
    cogs REAL DEFAULT 0,
    gross_profit REAL DEFAULT 0,
    void_flag TEXT DEFAULT '',
    tender TEXT DEFAULT 'cash',
    sale_time TEXT DEFAULT '',
    return_method INTEGER,
    seconds_to_ring INTEGER DEFAULT 0,
    created_at TEXT DEFAULT '',
    UNIQUE(txn_type, sale_date, txn_no, register_no)
);
CREATE TABLE IF NOT EXISTS sales_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_type TEXT NOT NULL DEFAULT 'S',
    sale_date TEXT NOT NULL,
    txn_no INTEGER NOT NULL,
    line_no INTEGER NOT NULL,
    register_no TEXT DEFAULT '1',
    item_code TEXT DEFAULT '',
    item_int INTEGER,
    qty REAL DEFAULT 0,
    price_used REAL,
    base_price REAL,
    extension REAL DEFAULT 0,
    sales_tax REAL DEFAULT 0,
    cogs REAL DEFAULT 0,
    gross_profit REAL DEFAULT 0,
    discount REAL DEFAULT 0,
    sale_indicator TEXT DEFAULT '',
    department TEXT DEFAULT '',
    category_code TEXT DEFAULT '',
    food_item TEXT DEFAULT '',
    random_weight TEXT DEFAULT '',
    units_of_sale TEXT DEFAULT '',
    UNIQUE(txn_type, sale_date, txn_no, line_no, register_no)
);
CREATE TABLE IF NOT EXISTS counts (
    count_month TEXT NOT NULL,
    code TEXT NOT NULL,
    qty REAL DEFAULT 0,
    description TEXT DEFAULT '',
    imported_at TEXT DEFAULT '',
    PRIMARY KEY (count_month, code)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS import_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    kind TEXT DEFAULT '',
    source TEXT DEFAULT '',
    detail TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_sales_lines_item_date ON sales_lines(item_code, sale_date);
CREATE INDEX IF NOT EXISTS idx_sales_lines_date ON sales_lines(sale_date);
CREATE INDEX IF NOT EXISTS idx_items_category ON items(category_code);
"""


class CoPOSSim:
    """SQLite-backed CoPOS test double."""

    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(_schema_sql())
        self.conn.commit()
        self._ensure_meta()

    def close(self) -> None:
        try:
            self.conn.commit()
        finally:
            self.conn.close()

    def _ensure_meta(self) -> None:
        defaults = {
            "store_name": "CoPOS Sim Store",
            "tax_rate": "7.0",
            "member_discount_rate": "10.0",
            "next_category_int": "1",
        }
        for k, v in defaults.items():
            row = self.conn.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()
            if row is None:
                self.conn.execute("INSERT INTO meta(key, value) VALUES(?, ?)", (k, v))
        self.conn.commit()

    def _move_item_references(self, old_code: str, new_code: str) -> None:
        """Move sales history and merge count snapshots when an item is renamed."""
        if old_code == new_code:
            return
        self.conn.execute(
            "UPDATE sales_lines SET item_code=? WHERE item_code=?", (new_code, old_code))
        for row in self.conn.execute(
                "SELECT count_month, qty FROM counts WHERE code=?", (old_code,)).fetchall():
            ex = self.conn.execute(
                "SELECT 1 FROM counts WHERE count_month=? AND code=?",
                (row["count_month"], new_code)).fetchone()
            if ex:
                self.conn.execute(
                    "UPDATE counts SET qty=qty+? WHERE count_month=? AND code=?",
                    (row["qty"] or 0, row["count_month"], new_code))
                self.conn.execute(
                    "DELETE FROM counts WHERE count_month=? AND code=?",
                    (row["count_month"], old_code))
            else:
                self.conn.execute(
                    "UPDATE counts SET code=? WHERE count_month=? AND code=?",
                    (new_code, row["count_month"], old_code))

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        self.conn.commit()

    def log_import(self, kind: str, source: str, detail: dict) -> None:
        self.conn.execute(
            "INSERT INTO import_log(at, kind, source, detail) VALUES(?,?,?,?)",
            (now_iso(), kind, source, json.dumps(detail, default=str)),
        )
        self.conn.commit()

    # ------------------------------------------------------------------ queries
    def item_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]

    def category_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]

    def get_item(self, code: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM items WHERE code=?", (code,)).fetchone()

    def find_item(self, raw_code: str, include_inactive: bool = False) -> sqlite3.Row | None:
        """CoPOS-ish lookup: exact item code, then alternate code, then a
        zero-padded/13-digit equivalent of the same GTIN (dirty-data tolerance)."""
        code = "" if raw_code is None else str(raw_code).strip()
        if not code:
            return None
        row = self.get_item(code)
        if row is not None and (include_inactive or row["active"] != "N"):
            return row
        row = self.conn.execute(
            "SELECT * FROM items WHERE alt_code=?", (code,)
        ).fetchone()
        if row is not None and (include_inactive or row["active"] != "N"):
            return row
        key = canonical_code(code)
        if key.startswith(("PLU:", "RAW:")):
            base = code.lstrip(".") if code.startswith(".") else code
            for cand in {base, "." + base.lstrip("0"), base.zfill(4)}:
                if cand != code:
                    row = self.get_item(cand)
                    if row is not None and (include_inactive or row["active"] != "N"):
                        return row
            return None
        if is_zero_padded_plu(code):
            for cand in plu_crosscheck_candidates(code):
                row = self.get_item(cand)
                if row is not None and (include_inactive or row["active"] != "N"):
                    return row
                row = self.conn.execute(
                    "SELECT * FROM items WHERE alt_code=?", (cand,)
                ).fetchone()
                if row is not None and (include_inactive or row["active"] != "N"):
                    return row
        for row in self.conn.execute(
            "SELECT * FROM items WHERE code LIKE ? OR alt_code LIKE ?",
            (f"%{code[-7:]}", f"%{code[-7:]}"),
        ).fetchall():
            if canonical_code(row["code"]) == key or (
                    row["alt_code"] and canonical_code(row["alt_code"]) == key):
                if include_inactive or row["active"] != "N":
                    return row
        return None

    def list_items(self, search: str = "", limit: int | None = None) -> list[sqlite3.Row]:
        s = (search or "").strip().lower()
        rows = self.conn.execute("SELECT * FROM items ORDER BY code").fetchall()
        if not s:
            result = rows
        else:
            def hay(r):
                return " ".join(str(r[k] or "") for k in
                                ("code", "description", "brand_code", "category_code", "vendor_sku")).lower()
            result = [r for r in rows if s in hay(r)]
        if limit is not None:
            return result[:int(limit)]
        return result

    def list_categories(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM categories ORDER BY code").fetchall()

    def category_int(self, code: str) -> int:
        row = self.conn.execute(
            "SELECT category_int FROM categories WHERE code=?", (code,)
        ).fetchone()
        return int(row["category_int"]) if row and row["category_int"] is not None else 0

    def _next_category_int(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(category_int), 0) AS m FROM categories").fetchone()
        return int(row["m"] or 0) + 1

    def _next_item_int(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(CAST(item_int AS INTEGER)), 0) AS m FROM items").fetchone()
        return int(row["m"] or 0) + 1

    # ------------------------------------------------------------------ coercion
    def _coerce_item(self, raw: dict) -> dict:
        out: dict = {}
        for k in ITEM_DB_KEYS:
            v = raw.get(k, "")
            if k in NUMERIC_ITEM_FIELDS:
                out[k] = parse_number(v)
            elif k in DATE_ITEM_FIELDS:
                out[k] = parse_date_iso(v)
            elif k == "item_int":
                try:
                    out[k] = int(str(v).strip()) if str(v).strip() else None
                except ValueError:
                    out[k] = None
            elif k == "taxable":
                s = "" if v is None else str(v).strip()
                up = s.upper()
                if up == "Y":
                    out[k] = "Y"
                elif up == "N":
                    out[k] = "N"
                elif re.fullmatch(r"Y\d+", up):
                    out[k] = up  # CoPOS tax class code (Y1/Y2/Y3) — preserved
                else:
                    out[k] = yn(s, "") if s else ""
            elif k in ("food_item", "random_weight", "ebt_eligible", "discountable",
                       "shelf_tags", "hotlist", "out_of_stock", "age_minimum",
                       "active", "sale_members_only", "sale_with_member_disc",
                       "member_sale_with_disc"):
                s = "" if v is None else str(v).strip()
                out[k] = yn(s, "") if s else ""
            else:
                out[k] = "" if v is None else str(v).strip()
        return out

    # ------------------------------------------------------------------ imports
    def import_categories_text(self, text: str, source: str = "") -> dict:
        rows = codec.parse_category_text(text)
        added = updated = skipped = 0
        ts = now_iso()
        for r in rows:
            code_raw = (r.get("code") or "").strip()
            if not code_raw or not (r.get("description") or "").strip():
                skipped += 1
                continue
            code = code_raw[:8]
            desc = (r.get("description") or "").strip()[:30]
            food = yn(r.get("food_item"), "Y")
            rw = yn(r.get("random_weight"), "N")
            margin = parse_number(r.get("margin"))
            existing = self.conn.execute("SELECT code FROM categories WHERE code=?", (code,)).fetchone()
            if existing:
                self.conn.execute(
                    "UPDATE categories SET description=?, food_item=?, random_weight=?, margin=?, updated_at=? WHERE code=?",
                    (desc, food, rw, margin, ts, code),
                )
                updated += 1
            else:
                self.conn.execute(
                    """INSERT INTO categories(code, description, food_item, random_weight, margin,
                       category_int, updated_at) VALUES(?,?,?,?,?,?,?)""",
                    (code, desc, food, rw, margin, self._next_category_int(), ts),
                )
                added += 1
        self.conn.commit()
        res = {"kind": "categories", "parsed": len(rows), "added": added, "updated": updated, "skipped": skipped}
        if source:
            self.log_import("categories", source, res)
        return res

    def import_items_text(self, text: str, source: str = "") -> dict:
        rows = codec.parse_table_text(text, codec.ITEM_COLUMNS)
        added = updated = skipped = 0
        errors: list[str] = []
        ts = now_iso()
        today = today_iso()
        next_int = self._next_item_int()
        for idx, raw in enumerate(rows, 1):
            code = (raw.get("code") or "").strip()
            if not code:
                continue
            old_code = (raw.get("old_code") or "").strip()
            if old_code and old_code != code:
                old_row = self.conn.execute("SELECT code FROM items WHERE code=?", (old_code,)).fetchone()
                if old_row and not self.conn.execute("SELECT 1 FROM items WHERE code=?", (code,)).fetchone():
                    self.conn.execute("UPDATE items SET code=?, updated_at=? WHERE code=?",
                                      (code, ts, old_code))
                    self._move_item_references(old_code, code)
                    # continue treating this row as an update of the renamed item
                    old_code = ""
                elif old_row:
                    errors.append(f"row {idx}: cannot rename {old_code} -> {code} (new code exists)")
                    skipped += 1
                    continue
            coerced = self._coerce_item(raw)
            existing = self.conn.execute("SELECT * FROM items WHERE code=?", (code,)).fetchone()
            if existing:
                updates = {}
                for k, v in coerced.items():
                    if k in ("item_int",):
                        continue
                    if v is None or v == "":
                        continue
                    cur = existing[k]
                    # empty cells in a template import leave existing values alone
                    updates[k] = v
                if updates:
                    sets = ", ".join(f"{k}=?" for k in updates)
                    self.conn.execute(
                        f"UPDATE items SET {sets}, updated_at=? WHERE code=?",
                        list(updates.values()) + [ts, code],
                    )
                    updated += 1
                else:
                    skipped += 1
            else:
                vals = dict(ITEM_DEFAULTS)
                for k, v in coerced.items():
                    if v is None or v == "":
                        continue
                    vals[k] = v
                vals["description"] = (raw.get("description") or "").strip()
                if not vals["description"]:
                    errors.append(f"row {idx}: item {code} has no description (imported with blank description)")
                # Every text column defaults to '' when not supplied.
                for k in ITEM_DB_KEYS:
                    if k not in vals:
                        vals[k] = None if k in NUMERIC_ITEM_FIELDS else ""
                vals["item_int"] = next_int
                next_int += 1
                vals["date_added"] = vals.get("date_added") or today
                cols = ["code"] + list(ITEM_DB_KEYS) + ["created_at", "updated_at"]
                data = [code] + [vals.get(k) for k in ITEM_DB_KEYS] + [ts, ts]
                self.conn.execute(
                    f"INSERT INTO items({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
                    data,
                )
                added += 1
        self.conn.commit()
        res = {"kind": "items", "parsed": len(rows), "added": added, "updated": updated,
               "skipped": skipped, "errors": errors}
        if source:
            self.log_import("items", source, res)
        return res

    def import_pricing_text(self, text: str, source: str = "") -> dict:
        rows = codec.parse_pricing_text(text)
        matched = 0
        unknown: list[str] = []
        ts = now_iso()
        for r in rows:
            code = (r.get("code") or "").strip()
            if not code:
                continue
            item = self.find_item(code, include_inactive=True)
            if item is None:
                unknown.append(code)
                continue
            updates = {}
            for k in ("unit_cost", "unit_srp", "qty_case", "case_cost", "case_retail"):
                v = r.get(k)
                if v is not None:
                    updates[k] = v
            if r.get("description"):
                updates["description"] = r["description"].strip()
            if updates:
                sets = ", ".join(f"{k}=?" for k in updates)
                self.conn.execute(f"UPDATE items SET {sets}, updated_at=? WHERE code=?",
                                  list(updates.values()) + [ts, item["code"]])
            matched += 1
        self.conn.commit()
        res = {"kind": "pricing", "parsed": len(rows), "matched": matched, "unknown": unknown}
        if source:
            self.log_import("pricing", source, res)
        return res

    def import_sale_file_text(self, text: str, source: str = "") -> dict:
        rows = codec.parse_sale_file_text(text)
        matched = 0
        unknown: list[str] = []
        ts = now_iso()
        for r in rows:
            code = (r.get("code") or "").strip()
            sku = (r.get("vendor_sku") or "").strip()
            item = None
            if code:
                item = self.find_item(code, include_inactive=True)
            if item is None and sku:
                item = self.conn.execute("SELECT * FROM items WHERE vendor_sku=?", (sku,)).fetchone()
            if item is None:
                unknown.append(code or sku)
                continue
            updates = {}
            if r.get("sale_price") is not None:
                updates["sale_price"] = r["sale_price"]
            if r.get("sale_cost") is not None:
                updates["sale_cost"] = r["sale_cost"]
            starts = parse_date_iso(r.get("starts_on", ""))
            ends = parse_date_iso(r.get("ends_on", ""))
            updates["sale_starts"] = starts
            updates["sale_ends"] = ends
            if r.get("qty_case") is not None:
                updates["qty_case"] = r["qty_case"]
            if updates:
                sets = ", ".join(f"{k}=?" for k in updates)
                self.conn.execute(f"UPDATE items SET {sets}, updated_at=? WHERE code=?",
                                  list(updates.values()) + [ts, item["code"]])
            matched += 1
        self.conn.commit()
        res = {"kind": "sale_file", "parsed": len(rows), "matched": matched, "unknown": unknown}
        if source:
            self.log_import("sale_file", source, res)
        return res

    def import_locations_text(self, text: str, source: str = "") -> dict:
        rows = codec.parse_locations_text(text)
        n = 0
        for r in rows:
            code = (r.get("code") or "").strip()
            if not code:
                continue
            self.conn.execute(
                """INSERT INTO locations(location_code, description, linear_feet) VALUES(?,?,?)
                   ON CONFLICT(location_code) DO UPDATE SET description=excluded.description,
                   linear_feet=excluded.linear_feet""",
                (code, r.get("description", ""), r.get("linear_feet")),
            )
            n += 1
        self.conn.commit()
        res = {"kind": "location", "parsed": len(rows), "stored": n}
        if source:
            self.log_import("location", source, res)
        return res

    def import_counts_text(self, text: str, month: str = "", source: str = "") -> dict:
        rows = codec.parse_counts_text(text)
        month = month or today_iso()[:7]
        ts = now_iso()
        updated = 0
        unknown: list[str] = []
        invalid: list[str] = []
        for r in rows:
            code = (r.get("code") or "").strip()
            if not code:
                continue
            item = self.find_item(code, include_inactive=True)
            if item is None:
                unknown.append(code)
                continue
            raw_qty = parse_number(r.get("quantity"))
            if raw_qty is not None and raw_qty < 0:
                invalid.append(code)
                continue
            qty = raw_qty or 0.0
            self.conn.execute(
                "UPDATE items SET qty_on_hand=?, updated_at=? WHERE code=?",
                (qty, ts, item["code"]),
            )
            self.conn.execute(
                """INSERT INTO counts(count_month, code, qty, description, imported_at)
                   VALUES(?,?,?,?,?) ON CONFLICT(count_month, code) DO UPDATE SET
                   qty=excluded.qty, description=excluded.description, imported_at=excluded.imported_at""",
                (month, item["code"], qty, item["description"] or r.get("description", ""), ts),
            )
            updated += 1
        self.conn.commit()
        res = {"kind": "counts", "parsed": len(rows), "month": month, "matched": updated,
               "unknown": unknown, "invalid": invalid}
        if source:
            self.log_import("counts", source, res)
        return res

    def import_items_xlsx(self, path: str, source: str = "") -> dict:
        """Import a CoPOS 4.1 Item Database .xlsx spreadsheet export.

        Unlike template imports (blank cells = leave alone), a spreadsheet
        export is a full snapshot of the item database, so blank cells are
        applied as blanks/NULLs. Excel serial dates are converted to ISO and
        dirty store values (taxable Y1/Y2/Y3, random_weight anomalies, etc.)
        are preserved as exported. Categories found in ``Item Category Code``
        are created when missing (descriptions are not in this export, so they
        start blank for later editing).
        """
        from copos_xlsx import iter_copos_item_xlsx
        base = os.path.basename(path)
        meta: dict = {}
        ts = now_iso()
        added = updated = skipped = 0
        errors: list[str] = []
        cat_added = 0
        parsed = 0
        existing_codes = {r[0] for r in self.conn.execute("SELECT code FROM items").fetchall()}
        used_ints = set()
        current_ints: dict[str, int] = {}
        for r in self.conn.execute(
                "SELECT code, item_int FROM items WHERE item_int IS NOT NULL AND item_int != ''").fetchall():
            try:
                iv = int(float(r["item_int"]))
            except (TypeError, ValueError):
                continue
            used_ints.add(iv)
            current_ints[r["code"]] = iv
        next_int = self._next_item_int()
        existing_cats = {r[0] for r in self.conn.execute("SELECT code FROM categories").fetchall()}
        next_cat_int = self._next_category_int()
        seen_in_file: set[str] = set()
        try:
            for rec in iter_copos_item_xlsx(path, meta):
                parsed += 1
                code = (rec.get("code") or "").strip()
                desc = (rec.get("description") or "").strip()
                if not code or not desc:
                    skipped += 1
                    errors.append(f"row {parsed}: missing item code or description (skipped)")
                    continue
                if code in seen_in_file:
                    skipped += 1
                    errors.append(f"row {parsed}: duplicate code {code} in workbook (skipped)")
                    continue
                seen_in_file.add(code)
                if code in existing_codes:
                    updates = {k: rec[k] for k in ITEM_DB_KEYS if k in rec}
                    updates["description"] = desc
                    if "active" in updates and updates["active"] in ("", None):
                        updates["active"] = ITEM_DEFAULTS["active"]
                    if "item_int" in updates and updates["item_int"] not in (None, ""):
                        try:
                            new_int = int(float(updates["item_int"]))
                        except (TypeError, ValueError):
                            new_int = None
                        own_int = current_ints.get(code)
                        if new_int is not None and new_int in used_ints and new_int != own_int:
                            while next_int in used_ints:
                                next_int += 1
                            new_int = next_int
                            next_int += 1
                        if new_int is not None:
                            updates["item_int"] = new_int
                            used_ints.add(new_int)
                            current_ints[code] = new_int
                    if updates:
                        sets = ", ".join(f"{k}=?" for k in updates)
                        self.conn.execute(
                            f"UPDATE items SET {sets}, updated_at=? WHERE code=?",
                            list(updates.values()) + [ts, code])
                        updated += 1
                else:
                    vals = {}
                    for k in ITEM_DB_KEYS:
                        if k in rec:
                            vals[k] = rec[k]
                        elif k in ITEM_DEFAULTS:
                            vals[k] = ITEM_DEFAULTS[k]
                        else:
                            vals[k] = None if k in NUMERIC_ITEM_FIELDS else ""
                    vals["description"] = desc
                    if vals.get("active") in ("", None):
                        vals["active"] = ITEM_DEFAULTS["active"]
                    it_int = rec.get("item_int")
                    if isinstance(it_int, int) and it_int not in used_ints:
                        vals["item_int"] = it_int
                        used_ints.add(it_int)
                    else:
                        while next_int in used_ints:
                            next_int += 1
                        vals["item_int"] = next_int
                        used_ints.add(next_int)
                        next_int += 1
                    cols = ["code"] + list(ITEM_DB_KEYS) + ["created_at", "updated_at"]
                    data = [code] + [vals.get(k) for k in ITEM_DB_KEYS] + [ts, ts]
                    self.conn.execute(
                        f"INSERT INTO items({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
                        data)
                    existing_codes.add(code)
                    added += 1
                cat = (rec.get("category_code") or "").strip()
                if cat and cat not in existing_cats:
                    existing_cats.add(cat)
                    self.conn.execute(
                        """INSERT INTO categories(code, description, food_item, random_weight,
                           margin, category_int, updated_at) VALUES(?,?,?,?,?,?,?)""",
                        (cat, "", "Y", "N", None, next_cat_int, ts))
                    next_cat_int += 1
                    cat_added += 1
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        res = {
            "kind": "xlsx_items", "parsed": parsed, "added": added, "updated": updated,
            "skipped": skipped, "categories_added": cat_added, "errors": errors,
            "sheet": meta.get("sheet", ""), "preamble": meta.get("preamble", []),
            "ignored_headers": meta.get("ignored_headers", []),
            "extra_headers": meta.get("extra_headers", []),
        }
        if source:
            self.log_import("xlsx_items", source,
                            {k: v for k, v in res.items() if k != "preamble"})
        return res

    def import_file(self, path: str) -> dict:
        """Detect the CoPOS kind by filename/content and import it."""
        base = os.path.basename(path)
        low = base.lower()
        if low.endswith(".xlsx") or low.endswith(".xlsm"):
            try:
                return self.import_items_xlsx(path, base)
            except (ValueError, zipfile.BadZipFile, OSError) as exc:
                return {"kind": "xlsx_items", "error": str(exc)}
        if low.endswith(".xls"):
            return {"kind": "xlsx_items",
                    "error": f"legacy .xls not supported; save {base} as .xlsx"}
        kind = codec.detect_kind(path)
        text = codec._read_text(path)
        if kind == "categories":
            return self.import_categories_text(text, base)
        if kind == "items":
            return self.import_items_text(text, base)
        if kind == "pricing":
            return self.import_pricing_text(text, base)
        if kind == "sale_file":
            return self.import_sale_file_text(text, base)
        if kind == "location":
            return self.import_locations_text(text, base)
        if kind == "counts":
            m = re.search(r"IN(\d{4})(\d{2})", base, re.I)
            month = f"{m.group(1)}-{m.group(2)}" if m else ""
            return self.import_counts_text(text, month, base)
        return {"kind": kind, "error": f"unsupported import kind: {kind} (file {base})"}

    # ------------------------------------------------------------------ exports
    def _item_template_row(self, r: sqlite3.Row) -> dict:
        out = {}
        for k in codec.ITEM_KEYS:
            if k == "code":
                out[k] = r["code"]
            elif k == "old_code":
                out[k] = ""
            else:
                v = r[k] if k in r.keys() else ""
                if k in MONEY_FIELDS:
                    out[k] = _fmt_money(v)
                elif k in NUMERIC_ITEM_FIELDS:
                    out[k] = _fmt_num(v)
                elif k in DATE_ITEM_FIELDS:
                    out[k] = us_date(v or "")
                elif k == "item_int":
                    out[k] = str(v) if v not in (None, "") else ""
                else:
                    out[k] = "" if v is None else str(v)
        return out

    def export_items_text(self) -> str:
        rows = [self._item_template_row(r) for r in
                self.conn.execute("SELECT * FROM items ORDER BY code").fetchall()]
        return codec.write_table_text(codec.ITEM_COLUMNS, rows, preamble=codec.item_preamble())

    def export_categories_text(self) -> str:
        rows = []
        for r in self.list_categories():
            rows.append({
                "code": r["code"], "description": r["description"],
                "food_item": r["food_item"] or "Y", "random_weight": r["random_weight"] or "N",
                "margin": _fmt_num(r["margin"]),
            })
        return codec.write_table_text(codec.CATEGORY_COLUMNS, rows, preamble=codec.category_preamble())

    def export_pricing_text(self) -> str:
        rows = []
        for r in self.conn.execute("SELECT * FROM items ORDER BY code").fetchall():
            if r["unit_cost"] is None and r["unit_srp"] is None:
                continue
            rows.append({
                "code": r["code"], "description": r["description"] or "",
                "unit_cost": _fmt_money(r["unit_cost"]), "unit_srp": _fmt_money(r["unit_srp"]),
                "qty_case": _fmt_num(r["qty_case"]), "case_cost": _fmt_money(r["case_cost"]),
                "case_retail": _fmt_money(r["case_retail"]),
            })
        return codec.write_table_text(codec.PRICING_COLUMNS, rows, preamble=codec.pricing_preamble())

    def sales_since(self, cutoff_iso: str, item_code: str | None = None) -> tuple[float, str]:
        """Net quantity sold (sales minus returns) since cutoff, plus last date."""
        sql = """SELECT COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END), 0) AS qty,
                        COALESCE(MAX(l.sale_date), '') AS last_date
                 FROM sales_lines l
                 JOIN sales_headers h
                   ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date
                  AND h.txn_no=l.txn_no AND h.register_no=l.register_no
                WHERE l.sale_date >= ? AND COALESCE(h.void_flag,'') != 'Y'"""
        params: list = [cutoff_iso]
        if item_code is not None:
            sql += " AND l.item_code=?"
            params.append(item_code)
        row = self.conn.execute(sql, params).fetchone()
        return float(row["qty"] or 0), row["last_date"] or ""

    def export_movement_text(self, today: str | None = None) -> str:
        today = today or today_iso()
        t = _dt.date.fromisoformat(today)
        cut180 = (t - _dt.timedelta(days=183)).isoformat()
        cut90 = (t - _dt.timedelta(days=92)).isoformat()
        cut30 = (t - _dt.timedelta(days=30)).isoformat()
        # One grouped pass for all items instead of four queries per item.
        stats_rows = self.conn.execute(
            """SELECT l.item_code,
                      COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END), 0) AS all_qty,
                      COALESCE(MAX(l.sale_date), '') AS all_last,
                      COALESCE(SUM(CASE WHEN l.sale_date >= ? THEN
                          CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END ELSE 0 END), 0) AS s6,
                      COALESCE(SUM(CASE WHEN l.sale_date >= ? THEN
                          CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END ELSE 0 END), 0) AS s3,
                      COALESCE(SUM(CASE WHEN l.sale_date >= ? THEN
                          CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END ELSE 0 END), 0) AS s30,
                      COALESCE(MAX(CASE WHEN l.sale_date >= ? THEN l.sale_date ELSE '' END), '') AS last6
                 FROM sales_lines l
                 JOIN sales_headers h
                   ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date
                  AND h.txn_no=l.txn_no AND h.register_no=l.register_no
                WHERE COALESCE(h.void_flag,'') != 'Y'
                GROUP BY l.item_code""",
            (cut180, cut90, cut30, cut180)).fetchall()
        stats = {r["item_code"]: r for r in stats_rows}
        rows = []
        for r in self.conn.execute("SELECT * FROM items ORDER BY code").fetchall():
            st = stats.get(r["code"])
            s6 = float(st["s6"] or 0) if st else 0.0
            s3 = float(st["s3"] or 0) if st else 0.0
            s30 = float(st["s30"] or 0) if st else 0.0
            last = (st["last6"] or st["all_last"] or "") if st else ""
            cost = r["unit_cost"] or 0.0
            srp = r["unit_srp"] or 0.0
            revenue = s6 * srp
            cogs = s6 * cost
            gp = revenue - cogs
            achieved = (gp / revenue * 100) if revenue else 0.0
            applied = r["margin"]
            if applied is None and srp:
                applied = (srp - cost) / srp * 100
            rows.append({
                "code": r["code"], "description": r["description"] or "",
                "department": r["department"] or "", "category": r["category_code"] or "",
                "brand": r["brand_code"] or "", "vendor": r["vendor_code"] or "",
                "cost": _fmt_money(r["unit_cost"]), "srp": _fmt_money(r["unit_srp"]),
                "cogs": f"{cogs:.2f}", "gross_profit": f"{gp:.2f}",
                "achieved_margin": f"{achieved:.1f}", "applied_margin": _fmt_num(applied),
                "date_added": us_date(r["date_added"] or ""),
                "date_last_sold": us_date(last or ""),
                "sold_6mo": _fmt_num(s6), "sold_3mo": _fmt_num(s3), "sold_30d": _fmt_num(s30),
                "inactive": "Y" if (r["active"] or "").upper() == "N" else "",
            })
        return codec.write_table_text(codec.MOVEMENT_COLUMNS, rows, header=True)

    def export_daily_movement_text(self, date_from: str | None = None,
                                   date_to: str | None = None) -> str:
        """Export CoPOS Option 3.21 Daily Sales (Movement) By Item text.

        Clean-room simulator report: Qty Sold comes from net non-voided sales
        lines in the period; the simulator has no markdown/waste stream so Qty
        Spoiled is 0. The layout is intentionally parseable by
        ``copos-bridge/copos_formats.parse_daily_movement_report`` so the
        bridge daily stock/spoilage deduction can be exercised end to end.
        """
        to = parse_date_iso(date_to) or parse_date_iso(date_from) or today_iso()
        frm = parse_date_iso(date_from) or to
        if frm > to:
            raise ValueError("Daily movement From Date is after Thru Date.")
        stats_rows = self.conn.execute(
            """SELECT l.item_code,
                      COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END), 0) AS qty,
                      COALESCE(MAX(l.sale_date), '') AS last_date
                 FROM sales_lines l
                 JOIN sales_headers h
                   ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date
                  AND h.txn_no=l.txn_no AND h.register_no=l.register_no
                WHERE l.sale_date >= ? AND l.sale_date <= ?
                  AND COALESCE(h.void_flag,'') NOT IN ('Y','V')
                GROUP BY l.item_code""", (frm, to)).fetchall()
        stats = {r["item_code"]: r for r in stats_rows}
        items = {r["code"]: r for r in self.conn.execute("SELECT * FROM items ORDER BY code").fetchall()}
        rows = []
        total_qty = 0.0
        total_sales = 0.0
        total_cogs = 0.0
        for code in sorted(set(stats) | set(items)):
            st = stats.get(code)
            qty = float(st["qty"] or 0) if st else 0.0
            if abs(qty) < 1e-9:
                continue
            item = items.get(code)
            if item is None:
                continue
            cost = float(item["unit_cost"] or 0)
            srp = float(item["unit_srp"] or 0)
            revenue = qty * srp
            cogs = qty * cost
            gp = revenue - cogs
            achieved = (gp / revenue * 100) if revenue else 0.0
            applied = item["margin"]
            if applied is None and srp:
                applied = (srp - cost) / srp * 100
            row = {k: "" for k, _ in codec.DAILY_MOVEMENT_COLUMNS}
            row.update({
                "code": code,
                "description": item["description"] or "",
                "brand": item["brand_code"] or "",
                "pack_size": item["pack_size"] or "",
                "vendor_code": item["vendor_code"] or "",
                "vendor_sku": item["vendor_sku"] or "",
                "category_code": item["category_code"] or "",
                "department": item["department"] or "",
                "item_location": item["location"] or "",
                "current_unit_srp": _fmt_money(item["unit_srp"]),
                "current_unit_cost": _fmt_money(item["unit_cost"]),
                "applied_margin": _fmt_num(applied),
                "avg_srp": _fmt_money(srp if abs(qty) > 0 else None),
                "avg_cost": _fmt_money(cost if abs(qty) > 0 else None),
                "qty_sold": _fmt_num(qty),
                "qty_sold_on_sale": "",
                "total_srp": f"{revenue:.2f}",
                "total_cogs": f"{cogs:.2f}",
                "gross_profit": f"{gp:.2f}",
                "gross_profit_regular": f"{gp:.2f}",
                "gross_profit_on_sale": "0.00",
                "achieved_margin": f"{achieved:.1f}",
                "member_avg_srp": "", "member_qty_sold": "", "member_total_srp": "",
                "member_total_cogs": "", "member_gross_profit": "", "member_achieved_margin": "",
                "non_member_avg_srp": "", "non_member_qty_sold": "", "non_member_total_srp": "",
                "non_member_total_cogs": "", "non_member_gross_profit": "", "non_member_achieved_margin": "",
                "last_sold_on": us_date((st["last_date"] if st else "") or ""),
                "gen_sale_price": _fmt_money(item["sale_price"]),
                "gen_sale_starts": us_date(item["sale_starts"] or ""),
                "gen_sale_ends": us_date(item["sale_ends"] or ""),
                "mo_sale_price": _fmt_money(item["member_sale_price"]),
                "mo_sale_starts": us_date(item["member_sale_starts"] or ""),
                "mo_sale_ends": us_date(item["member_sale_ends"] or ""),
                "qty_low": _fmt_num(item["reorder_level"]),
                "qty_spoiled": "0",
                "qty_case": _fmt_num(item["qty_case"]),
            })
            rows.append(row)
            total_qty += qty
            total_sales += revenue
            total_cogs += cogs
        preamble = [
            "CoPOS Option 3.21 — Daily Sales (Movement) By Item (clean-room simulator export)",
            "Source Daily Sales (Movement) By Item",
            f"Created On {us_date(today_iso())} 12:00:00 PM",
            "Sorted By Item Code",
            f"From Date {us_date(frm)}",
            f"Thru Date {us_date(to)}",
            "Use: Units",
            f"#Sold {_fmt_num(total_qty)}",
            f"$Sold {total_sales:.2f}",
            f"$Cost {total_cogs:.2f}",
        ]
        return codec.write_table_text(codec.DAILY_MOVEMENT_COLUMNS, rows, preamble=preamble, header=True)

    def export_counts_text(self, month: str | None = None, snapshot: bool = True) -> str:
        month = month or today_iso()[:7]
        ts = now_iso()
        rows = []
        for r in self.conn.execute("SELECT * FROM items ORDER BY code").fetchall():
            qty = r["qty_on_hand"] if r["qty_on_hand"] is not None else 0.0
            rows.append({
                "code": r["code"], "quantity": _fmt_num(qty),
                "break_pack": r["break_pack"] or "", "description": r["description"] or "",
                "brand": r["brand_code"] or "", "location": r["location"] or "",
                "department": r["department"] or "", "category": r["category_code"] or "",
            })
            if snapshot:
                self.conn.execute(
                    """INSERT INTO counts(count_month, code, qty, description, imported_at)
                       VALUES(?,?,?,?,?) ON CONFLICT(count_month, code) DO UPDATE SET
                       qty=excluded.qty, description=excluded.description, imported_at=excluded.imported_at""",
                    (month, r["code"], qty, r["description"] or "", ts),
                )
        if snapshot:
            self.conn.commit()
        return codec.write_table_text(codec.COUNT_COLUMNS, rows, header=True)

    # ------------------------------------------------------------------ TLOG
    def _tlog_txns(self, sale_date: str) -> list[dict]:
        txns: list[dict] = []
        headers = self.conn.execute(
            "SELECT * FROM sales_headers WHERE sale_date=? ORDER BY txn_type, txn_no, register_no",
            (sale_date,),
        ).fetchall()
        for h in headers:
            is_sale = h["txn_type"] == "S"
            lines = self.conn.execute(
                """SELECT * FROM sales_lines WHERE txn_type=? AND sale_date=? AND txn_no=?
                   AND register_no=? ORDER BY line_no""",
                (h["txn_type"], sale_date, h["txn_no"], h["register_no"]),
            ).fetchall()
            if is_sale:
                header = {
                    "txn_type": "S", "record_type": "H",
                    "sale_date": us_date(sale_date), "sale_no": str(h["txn_no"]),
                    "gross_sale": _fmt_money(h["gross_sale"]),
                    "total_discount": _fmt_money(h["total_discount"]) if h["total_discount"] else "",
                    "total_sale": _fmt_money(h["total_sale"]),
                    "sales_tax_total": _fmt_money(h["sales_tax"]),
                    "net_sale": _fmt_money(h["net_sale"]),
                    "cash_paid_in": _fmt_money(h["total_sale"]) if (h["tender"] or "cash") == "cash" else "",
                    "credit_card_paid_in": _fmt_money(h["total_sale"]) if h["tender"] == "card" else "",
                    "check_paid_in": _fmt_money(h["total_sale"]) if h["tender"] == "check" else "",
                    "sale_time": h["sale_time"] or "",
                    "items_in_sale": str(h["items_count"] if h["items_count"] is not None else 0),
                    "seconds_to_ring": str(h["seconds_to_ring"] or 0),
                    "register_session": "1",
                    "cashier": h["cashier"] or "",
                    "register_no": str(h["register_no"] or "1"),
                    "member_no": h["member_no"] or "",
                    "member_internal": h["member_internal"] or "",
                    "cogs": _fmt_money(h["cogs"]),
                    "gross_profit": _fmt_money(h["gross_profit"]),
                    "void_flag": h["void_flag"] or "",
                }
                lnames = codec.TLOG_SALE_LINE
                line_dicts = []
                for idx, l in enumerate(lines, 1):
                    line_dict = {
                        "txn_type": "S", "record_type": "L", "sale_date": us_date(sale_date),
                        "sale_no": str(h["txn_no"]), "item_code": l["item_code"],
                        "item_internal": str(l["item_int"] if l["item_int"] not in (None, "") else ""),
                        "units_of_sale": l["units_of_sale"] or "EA",
                        "department": l["department"] or "",
                        "category_code": l["category_code"] or "",
                        "category_internal": str(self.category_int(l["category_code"] or "")),
                        "food_item": l["food_item"] or "Y",
                        "random_weight": l["random_weight"] or "N",
                        "base_price": _fmt_money(l["base_price"]),
                        "price_used": _fmt_money(l["price_used"]),
                        "sale_indicator": l["sale_indicator"] or "",
                        "qty_sold": _fmt_num(l["qty"]),
                        "extension": _fmt_money(l["extension"]),
                        "sales_tax": _fmt_money(l["sales_tax"]),
                        "cogs": _fmt_money(l["cogs"]),
                        "gross_profit": _fmt_money(l["gross_profit"]),
                    }
                    line_dicts.append(line_dict)
                txns.append({"txn_type": "S", "header": header, "lines": line_dicts})
            else:
                header = {
                    "txn_type": "R", "record_type": "H",
                    "return_date": us_date(sale_date), "return_no": str(h["txn_no"]),
                    "gross_return": _fmt_money(h["gross_sale"]),
                    "total_return": _fmt_money(h["total_sale"]),
                    "sales_tax_total": _fmt_money(h["sales_tax"]),
                    "net_return": _fmt_money(h["net_sale"]),
                    "register_no": str(h["register_no"] or "1"),
                    "return_time": h["sale_time"] or "",
                    "cashier": h["cashier"] or "",
                    "returned_items": str(h["items_count"] or 0),
                    "basic_member_discount": _fmt_money(h["total_discount"]) if h["total_discount"] else "",
                    "member_no": h["member_no"] or "",
                    "member_internal": h["member_internal"] or "",
                    "return_method_code": str(h["return_method"] or 1),
                }
                line_dicts = []
                for l in lines:
                    line_dict = {
                        "txn_type": "R", "record_type": "L", "return_date": us_date(sale_date),
                        "return_no": str(h["txn_no"]), "item_code": l["item_code"],
                        "item_internal": str(l["item_int"] if l["item_int"] not in (None, "") else ""),
                        "item_units": l["units_of_sale"] or "EA",
                        "department": l["department"] or "",
                        "category_code": l["category_code"] or "",
                        "category_internal": str(self.category_int(l["category_code"] or "")),
                        "food_item": l["food_item"] or "Y",
                        "random_weight": l["random_weight"] or "N",
                        "price_used": _fmt_money(l["price_used"]),
                        "sale_indicator": l["sale_indicator"] or "",
                        "qty_returned": _fmt_num(l["qty"]),
                        "extension": _fmt_money(l["extension"]),
                        "sales_tax": _fmt_money(l["sales_tax"]),
                        "gross_return": _fmt_money(l["gross_sale"] if "gross_sale" in l.keys() else (l["extension"] or 0)),
                        "cogs": _fmt_money(l["cogs"]),
                    }
                    line_dicts.append(line_dict)
                txns.append({"txn_type": "R", "header": header, "lines": line_dicts})
        return txns

    def export_tlog_text(self, sale_date: str | None = None) -> str:
        sale_date = parse_date_iso(sale_date) if sale_date else self.latest_sale_date()
        txns = self._tlog_txns(sale_date)
        return codec.tlog_text(txns)

    def latest_sale_date(self) -> str:
        row = self.conn.execute("SELECT COALESCE(MAX(sale_date), '') AS d FROM sales_headers").fetchone()
        return row["d"] or today_iso()

    # ------------------------------------------------------------------ register
    def _sale_time(self) -> str:
        now = _dt.datetime.now()
        return now.strftime("%I:%M %p").lstrip("0")

    def active_sale_price(self, item: sqlite3.Row, on_date: str) -> tuple[float | None, bool]:
        """Return (effective retail, used_sale_price)."""
        srp = item["unit_srp"]
        sp = item["sale_price"]
        if sp is None or sp == 0:
            return (float(srp) if srp is not None else None), False
        starts = parse_date_iso(item["sale_starts"] or "")
        ends = parse_date_iso(item["sale_ends"] or "")
        in_window = (not starts or on_date >= starts) and (not ends or on_date <= ends)
        if in_window:
            return float(sp), True
        return (float(srp) if srp is not None else None), False

    def _next_txn_no(self, txn_type: str, sale_date: str) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(MAX(txn_no), 0) AS m FROM sales_headers WHERE txn_type=? AND sale_date=?",
            (txn_type, sale_date),
        ).fetchone()
        return int(row["m"] or 0) + 1

    def register_sale(self, lines: Iterable[dict], cashier: str = "BR",
                      member_no: str = "", member_internal: str = "",
                      tender: str = "cash", register_no: str = "1",
                      sale_date: str | None = None, sale_time: str | None = None,
                      apply_member_discount: bool = True) -> dict:
        """Ring a sale using current item prices (sale price if in window),
        compute tax / member discount / COGS, and persist header + lines."""
        sale_date = parse_date_iso(sale_date) if sale_date else today_iso()
        sale_time = sale_time or self._sale_time()
        tax_rate = float(self.get_meta("tax_rate", "7.0") or 0.0) / 100.0
        member_rate = float(self.get_meta("member_discount_rate", "10.0") or 0.0) / 100.0
        ts = now_iso()
        parsed_lines = []
        for raw in lines:
            if isinstance(raw, (tuple, list)):
                raw = {"code": raw[0], "qty": raw[1] if len(raw) > 1 else 1}
            code = str(raw.get("code", "")).strip()
            qty = parse_number(raw.get("qty", 1))
            if not code:
                raise ValueError("sale line missing item code")
            if qty is None or qty <= 0:
                raise ValueError(f"invalid quantity for {code}: {raw.get('qty')}")
            item = self.find_item(code)
            if item is None:
                raise KeyError(f"unknown or inactive item code: {code}")
            override = parse_number(raw.get("price"))
            base_price, used_sale = self.active_sale_price(item, sale_date)
            price = override if override is not None else base_price
            if price is None or price <= 0:
                raise ValueError(f"item {item['code']} has no sellable price")
            parsed_lines.append({"item": item, "qty": float(qty), "price": float(price),
                                 "base_price": float(base_price if base_price is not None else price),
                                 "used_sale": used_sale and override is None})
        if not parsed_lines:
            raise ValueError("cannot ring an empty sale")
        txn_no = self._next_txn_no("S", sale_date)

        computed = []
        gross_pre_tax = 0.0
        total_discount = 0.0
        total_tax = 0.0
        total_cogs = 0.0
        units = 0.0
        for idx, pl in enumerate(parsed_lines, 1):
            item = pl["item"]
            ext = round(pl["price"] * pl["qty"], 2)
            discount = 0.0
            if (member_no and apply_member_discount and member_rate > 0
                    and (item["discountable"] or "").upper() == "Y"):
                discount = round(ext * member_rate, 2)
            taxable = flag_yes(item["taxable"])
            tax = round((ext - discount) * tax_rate, 2) if taxable else 0.0
            cost = float(item["unit_cost"] or 0.0)
            cogs = round(cost * pl["qty"], 2)
            gp = round(ext - discount - cogs, 2)
            gross_pre_tax += ext
            total_discount += discount
            total_tax += tax
            total_cogs += cogs
            units += pl["qty"]
            computed.append({
                "line_no": idx, "item": item, "qty": pl["qty"], "price": pl["price"],
                "base_price": pl["base_price"], "ext": ext, "discount": discount,
                "tax": tax, "cogs": cogs, "gp": gp, "used_sale": pl["used_sale"],
            })
        gross_sale = round(gross_pre_tax + total_tax, 2)
        total_sale = round(gross_sale - total_discount, 2)
        net_sale = round(total_sale - total_tax, 2)
        gross_profit = round(net_sale - total_cogs, 2)
        items_count = int(round(units))
        cur = self.conn.execute(
            """INSERT INTO sales_headers(txn_type, sale_date, txn_no, register_no, cashier,
               member_no, member_internal, gross_sale, total_discount, total_sale, sales_tax,
               net_sale, items_count, cogs, gross_profit, void_flag, tender, sale_time,
               seconds_to_ring, created_at)
               VALUES('S',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (sale_date, txn_no, str(register_no), cashier, member_no, member_internal,
             gross_sale, total_discount, total_sale, total_tax, net_sale, items_count,
             total_cogs, gross_profit, "", tender, sale_time, 0, ts),
        )
        for c in computed:
            item = c["item"]
            self.conn.execute(
                """INSERT INTO sales_lines(txn_type, sale_date, txn_no, line_no, register_no,
                   item_code, item_int, qty, price_used, base_price, extension, sales_tax,
                   cogs, gross_profit, discount, sale_indicator, department, category_code,
                   food_item, random_weight, units_of_sale)
                   VALUES('S',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (sale_date, txn_no, c["line_no"], str(register_no), item["code"],
                 item["item_int"], c["qty"], c["price"], c["base_price"], c["ext"], c["tax"],
                 c["cogs"], c["gp"], c["discount"], "Y" if c["used_sale"] else "",
                 item["department"] or "", item["category_code"] or "",
                 item["food_item"] or "Y", item["random_weight"] or "N",
                 item["item_units"] or "EA"),
            )
        self.conn.commit()
        return {
            "txn_type": "S", "sale_date": sale_date, "sale_no": txn_no,
            "register_no": str(register_no), "cashier": cashier,
            "gross_sale": gross_sale, "total_discount": total_discount,
            "total_sale": total_sale, "sales_tax": round(total_tax, 2),
            "net_sale": net_sale, "cogs": round(total_cogs, 2),
            "gross_profit": gross_profit, "items_count": items_count,
            "lines": [
                {"item_code": c["item"]["code"], "description": c["item"]["description"],
                 "qty": c["qty"], "price": c["price"], "extension": c["ext"],
                 "discount": c["discount"], "tax": c["tax"]}
                for c in computed
            ],
        }

    def register_return(self, lines: Iterable[dict], cashier: str = "BR",
                        register_no: str = "1", return_date: str | None = None,
                        return_time: str | None = None, method: int = 1,
                        member_no: str = "", member_internal: str = "") -> dict:
        """Ring a return (refund) for existing items at their current SRP."""
        return_date = parse_date_iso(return_date) if return_date else today_iso()
        return_time = return_time or self._sale_time()
        tax_rate = float(self.get_meta("tax_rate", "7.0") or 0.0) / 100.0
        ts = now_iso()
        txn_no = self._next_txn_no("R", return_date)
        computed = []
        gross = tax_total = cogs_total = 0.0
        units = 0.0
        line_no = 0
        for raw in lines:
            if isinstance(raw, (tuple, list)):
                raw = {"code": raw[0], "qty": raw[1] if len(raw) > 1 else 1}
            code = str(raw.get("code", "")).strip()
            qty = parse_number(raw.get("qty", 1))
            if not code or qty is None or qty <= 0:
                raise ValueError(f"invalid return line: {raw}")
            item = self.find_item(code, include_inactive=True)
            if item is None:
                raise KeyError(f"unknown item code: {code}")
            price = parse_number(raw.get("price"))
            if price is None:
                price = float(item["unit_srp"] or 0.0)
            if price <= 0:
                raise ValueError(f"item {item['code']} has no return price")
            ext = round(price * qty, 2)
            tax = round(ext * tax_rate, 2) if flag_yes(item["taxable"]) else 0.0
            cogs = round(float(item["unit_cost"] or 0.0) * qty, 2)
            line_no += 1
            computed.append((line_no, item, qty, price, ext, tax, cogs))
            gross += ext + tax
            tax_total += tax
            cogs_total += cogs
            units += qty
        if not computed:
            raise ValueError("cannot ring an empty return")
        gross_return = round(gross, 2)
        total_return = gross_return
        net_return = round(total_return - tax_total, 2)
        gp = round(net_return - cogs_total, 2)
        items_count = int(round(units))
        self.conn.execute(
            """INSERT INTO sales_headers(txn_type, sale_date, txn_no, register_no, cashier,
               member_no, member_internal, gross_sale, total_discount, total_sale, sales_tax,
               net_sale, items_count, cogs, gross_profit, void_flag, tender, sale_time,
               return_method, seconds_to_ring, created_at)
               VALUES('R',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (return_date, txn_no, str(register_no), cashier, member_no, member_internal,
             gross_return, 0.0, total_return, round(tax_total, 2), net_return,
             items_count, round(cogs_total, 2), gp, "", "refund", return_time,
             int(method), 0, ts),
        )
        for line_no, item, qty, price, ext, tax, cogs in computed:
            self.conn.execute(
                """INSERT INTO sales_lines(txn_type, sale_date, txn_no, line_no, register_no,
                   item_code, item_int, qty, price_used, base_price, extension, sales_tax,
                   cogs, gross_profit, discount, sale_indicator, department, category_code,
                   food_item, random_weight, units_of_sale)
                   VALUES('R',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (return_date, txn_no, line_no, str(register_no), item["code"],
                 item["item_int"], float(qty), float(price), float(price), ext, tax,
                 cogs, round(ext - cogs, 2), 0.0, "",
                 item["department"] or "", item["category_code"] or "",
                 item["food_item"] or "Y", item["random_weight"] or "N",
                 item["item_units"] or "EA"),
            )
        self.conn.commit()
        return {
            "txn_type": "R", "return_date": return_date, "return_no": txn_no,
            "register_no": str(register_no), "cashier": cashier,
            "gross_return": gross_return, "total_return": total_return,
            "sales_tax": round(tax_total, 2), "net_return": net_return,
            "items_count": items_count, "return_method": int(method),
            "lines": [{"item_code": item["code"], "description": item["description"],
                       "qty": qty, "price": price, "extension": ext} for
                      (_ln, item, qty, price, ext, _tax, _cogs) in computed],
        }

    def sales_summary(self, sale_date: str | None = None) -> dict:
        where = " WHERE COALESCE(void_flag,'') != 'Y'"
        params: list = []
        if sale_date:
            where += " AND sale_date=?"
            params.append(sale_date)
        rows = self.conn.execute(
            f"SELECT txn_type, COUNT(*) AS n, COALESCE(SUM(total_sale), 0) AS total, "
            f"COALESCE(SUM(sales_tax), 0) AS tax, COALESCE(SUM(items_count), 0) AS items "
            f"FROM sales_headers{where} GROUP BY txn_type", params).fetchall()
        out = {"sales_count": 0, "return_count": 0, "sales_total": 0.0,
               "returns_total": 0.0, "sales_tax": 0.0, "items_sold": 0}
        for r in rows:
            if r["txn_type"] == "S":
                out.update(sales_count=r["n"], sales_total=r["total"],
                           sales_tax=r["tax"], items_sold=r["items"])
            else:
                out["return_count"] = r["n"]
                out["returns_total"] = r["total"]
        return out

    # ------------------------------------------------------------------ demo data
    def reset(self) -> None:
        for table in ("sales_lines", "sales_headers", "counts", "locations",
                      "categories", "items", "import_log"):
            self.conn.execute(f"DELETE FROM {table}")
        self.conn.execute("DELETE FROM meta WHERE key NOT IN ('store_name','tax_rate','member_discount_rate','next_category_int')")
        self.set_meta("tax_rate", "7.0")
        self.set_meta("member_discount_rate", "10.0")
        self.conn.commit()

    def seed_dirty_demo(self, today: str | None = None) -> dict:
        """Populate deliberately messy, realistic test data.

        Includes duplicate GTIN variants (12-digit vs 13-digit), PLUs, an
        alt-code alias, missing category references, an inactive item, a
        negative quantity, blank costs/brands, inconsistent casing and a few
        sales/return transactions to exercise TLOG and movement exports.
        """
        today = today or today_iso()
        self.reset()
        ts = now_iso()
        cats = [
            ("GROC", "Grocery", "Y", "N", 33.0),
            ("PROD", "Produce", "Y", "Y", 35.0),
            ("DAIRY", "Dairy", "Y", "N", 30.0),
            ("CHIP", "Chips & Snacks", "Y", "N", 33.0),
            ("BEV", "Beverages", "Y", "N", 33.0),
            ("BULK", "Bulk Foods", "Y", "Y", 35.0),
            ("dairy ", "Dairy Department", "Y", "N", 30.0),  # dirty code/space
            ("LONGCODE", "A category description that is longer than thirty chars", "Y", "N", 33.0),
        ]
        for i, (code, desc, food, rw, margin) in enumerate(cats, 1):
            self.conn.execute(
                """INSERT INTO categories(code, description, food_item, random_weight, margin,
                   category_int, updated_at) VALUES(?,?,?,?,?,?,?)""",
                (code, desc[:30], food, rw, margin, i, ts),
            )
        locs = [("1a.1", "Aisle 1 Top Shelf", 2), ("1a.2", "Aisle 1 Middle Shelf", 2),
                ("COOL1", "Walk-in Cooler", 4)]
        for code, desc, feet in locs:
            self.conn.execute(
                "INSERT INTO locations(location_code, description, linear_feet) VALUES(?,?,?)",
                (code, desc, feet),
            )

        c1 = make_gtin("012000161")          # UPC-A (12 digits), valid check digit
        c1_13 = "0" + c1                      # same GTIN as 13-digit EAN variant (dirty duplicate)
        c_alt = make_gtin("400123458")
        items = [
            # code, description, dept, cat, brand, vendor, cost, srp, qty, units, rw, active, alt, extras
            (c1, "Coca-Cola 12 Pack Cans 12 oz", "1", "BEV", "KO", "UNFI", 4.50, 7.99, 24, "EA", "N", "Y", "", {"pack_size": "12 PACK", "taxable": "Y"}),
            (c1_13, "COKE 12PK CANS", "1", "BEV", "K", "UNFI", 4.10, 8.49, 6, "EA", "N", "Y", "", {"pack_size": "12 oz", "taxable": "Y"}),
            (".1001", "Organic Rolled Oats", "1", "BULK", "", "LOCAL", 0.62, 1.49, 30, "LBS", "Y", "Y", "", {"tare_weight": 0.05, "taxable": "N"}),
            ("1002", "local honey 1lb jar", "1", "GROC", "", "", None, 8.99, 0, "EA", "N", "Y", "", {}),
            (make_gtin("400123456"), "MYSTERY CAN", "1", "DAIR", "", "", None, 1.99, 0, "EA", "N", "Y", "", {}),
            (make_gtin("400123457"), "Tortilla Chips 13 oz", "1", "CHIP", "LATEJ", "UNFI", 2.10, 4.99, 12, "EA", "N", "Y", "", {}),
            (c_alt, "Late July Sea Salt Tortilla Chips 13 oz", "1", "chip ", "LATEJ", "UNFI", 2.20, 5.29, 16, "EA", "N", "Y", "ALT778899", {}),
            (make_gtin("400123459"), "Discontinued Old Chips", "1", "CHIP", "", "", None, 2.99, 3, "EA", "N", "N", "", {}),
            (make_gtin("400123460"), "Kettle Chips Sea Salt 8 oz", "1", "CHIP", "KETTLE", "UNFI", 1.85, 4.49, 8, "EA", "N", "Y", "", {}),
            (make_gtin("400123461"), "Whole Milk 1 Gallon", "1", "DAIRY", "HORIZ", "UNFI", 3.15, 4.99, 5, "EA", "N", "Y", "", {"taxable": "N", "food_item": "Y"}),
            (make_gtin("400123462"), "Bananas", "1", "PROD", "", "LOCAL", 0.35, 0.79, 40, "LBS", "Y", "Y", "", {"taxable": "N"}),
            (make_gtin("400123463"), "Extra Sharp Cheddar 8 oz", "1", "DAIRY", "", "UNFI", 3.40, 6.49, -2, "EA", "N", "Y", "", {}),
            (make_gtin("400123464"), "Sparkling Water Grapefruit 12 oz can", "1", "BEV", "", "", None, 1.69, 0, "EA", "N", "Y", "", {"taxable": "Y", "ebt_eligible": "N"}),
            (make_gtin("400123465"), "Organic Apples 3 lb bag", "1", "PROD", "", "UNFI", 3.20, 5.49, 9, "EA", "N", "Y", "", {"taxable": "N"}),
            (make_gtin("400123466"), "Store Made Salsa 16 oz", "1", "GROC", "", "LOCAL", 2.00, 5.99, 4, "EA", "N", "Y", "", {"taxable": "Y"}),
            (make_gtin("400123467"), "Bulk Almonds", "1", "BULK", "", "LOCAL", 6.00, 9.99, 12, "LBS", "Y", "Y", "", {"tare_weight": 0.10}),
            (make_gtin("400123468"), "Gift Card $25", "1", "GROC", "", "", 25.00, 25.00, 0, "EA", "N", "Y", "", {"taxable": "N"}),
            (make_gtin("400123469"), "Dented Can Special", "1", "GROC", "", "", 0.50, 0.99, 1, "EA", "N", "Y", "", {}),
        ]
        next_int = 1001
        for (code, desc, dept, cat, brand, vendor, cost, srp, qty, units, rw,
             active, alt, extras) in items:
            vals = dict(ITEM_DEFAULTS)
            vals.update({
                "description": desc, "department": dept, "category_code": cat,
                "brand_code": brand, "vendor_code": vendor, "unit_cost": cost,
                "unit_srp": srp, "quantity": qty, "qty_on_hand": float(qty),
                "margin": round((srp - cost) / srp * 100, 1) if (cost is not None and srp) else None,
                "item_units": units, "random_weight": rw, "active": active,
                "alt_code": alt, "item_int": next_int,
                "date_added": today, "expiry_days": None,
                "food_item": "Y", "ebt_eligible": "Y", "discountable": "Y",
                "shelf_tags": "Y", "taxable": "N", "pack_size": "", "receipt_desc": desc[:30],
                "sale_price": None, "sale_starts": "", "sale_ends": "",
            })
            vals.update(extras)
            vals.pop("quantity", None)
            cols = ["code"] + list(ITEM_DB_KEYS) + ["created_at", "updated_at"]
            data = [code] + [vals.get(k) for k in ITEM_DB_KEYS] + [ts, ts]
            self.conn.execute(
                f"INSERT INTO items({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
                data,
            )
            next_int += 1
        self.conn.commit()
        seed = {"items": len(items), "categories": len(cats), "locations": len(locs),
                "item_codes": [it[0] for it in items]}

        # Demo transactions: today (with member discount + a weighted item),
        # 10 days ago, 45 days ago, and a return today.
        d_today = _dt.date.fromisoformat(today)
        d40 = (d_today - _dt.timedelta(days=40)).isoformat()
        d10 = (d_today - _dt.timedelta(days=10)).isoformat()
        try:
            s1 = self.register_sale(
                [{"code": c1, "qty": 1}, {"code": ".1001", "qty": 0.75},
                 {"code": make_gtin("400123461"), "qty": 2}],
                cashier="BR", member_no="1001", member_internal="1",
                sale_date=today, sale_time="8:12 AM")
            s2 = self.register_sale(
                [{"code": make_gtin("400123460"), "qty": 2},
                 {"code": "ALT778899", "qty": 1}],
                cashier="AL", sale_date=d10, sale_time="10:05 AM")
            s3 = self.register_sale(
                [{"code": make_gtin("400123466"), "qty": 3}],
                cashier="AL", sale_date=d40, sale_time="2:40 PM")
            r1 = self.register_return(
                [{"code": make_gtin("400123461"), "qty": 1}],
                cashier="BR", return_date=today, return_time="9:00 AM", method=1)
            seed["sales"] = [s1, s2, s3]
            seed["returns"] = [r1]
        except Exception as exc:  # pragma: no cover - seed should not fail
            seed["sale_error"] = str(exc)
        self.log_import("seed", "dirty demo", seed)
        return seed

    def counts_summary(self, month: str | None = None) -> dict:
        if month:
            row = self.conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(qty), 0) AS units FROM counts WHERE count_month=?",
                (month,)).fetchone()
        else:
            row = self.conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(qty), 0) AS units FROM counts").fetchone()
        return {"rows": row["n"], "units": row["units"]}

    # ------------------------------------------------------------------ records (4.1 item CRUD)
    def next_plu(self) -> str:
        """Next available 4-digit PLU (CoPOS '.PLU' helper, starts at 1001)."""
        used: set[int] = set()
        for r in self.conn.execute("SELECT code FROM items").fetchall():
            c = str(r["code"] or "").strip()
            m = re.match(r"^\.?(\d{4})$", c)
            if m and not c.startswith("0"):
                used.add(int(m.group(1)))
        n = 1001
        while n in used or self.get_item(str(n)) is not None or self.get_item(f".{n}") is not None:
            n += 1
        return str(n)

    def save_item(self, data: dict, original_code: str | None = None) -> dict:
        """Add or edit one item from the 4.1.1 item screen.

        Unlike template imports (where blank cells leave existing values alone),
        an explicit form edit writes every supplied field — so clearing a field
        in the UI clears it on the item.
        """
        raw_code = str(data.get("code", "") or "").strip()
        if raw_code in (".PLU", ".plu", "PLU", "plu"):
            raw_code = self.next_plu()
        if not raw_code:
            raise ValueError("item code is required")
        code = raw_code
        desc = str(data.get("description", "") or "").strip()
        if not desc:
            raise ValueError("description is required")
        original = (original_code or "").strip() or None
        old = self.get_item(original) if original else None
        if original and old is None:
            raise KeyError(f"item not found: {original}")
        existing = self.get_item(code)
        if existing is not None and (old is None or code != old["code"]):
            raise ValueError(f"item code already exists: {code}")
        coerced = self._coerce_item(data)
        ts = now_iso()
        if old is None:
            base = {k: (None if k in NUMERIC_ITEM_FIELDS else "") for k in ITEM_DB_KEYS}
            base.update(ITEM_DEFAULTS)
            for k in ITEM_DB_KEYS:
                if k in data:
                    base[k] = coerced[k]
            base["item_int"] = self._next_item_int()
            base["date_added"] = base.get("date_added") or today_iso()
            cols = ["code"] + list(ITEM_DB_KEYS) + ["created_at", "updated_at"]
            vals = [code] + [base.get(k) for k in ITEM_DB_KEYS] + [ts, ts]
            self.conn.execute(
                f"INSERT INTO items({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})", vals)
            self.conn.commit()
            return {"action": "added", "code": code, "item": self.get_item(code)}
        # edit (possibly rename)
        if code != old["code"]:
            self.conn.execute("UPDATE items SET code=? WHERE code=?", (code, old["code"]))
            self._move_item_references(old["code"], code)
        base = {k: old[k] for k in ITEM_DB_KEYS}
        for k in ITEM_DB_KEYS:
            if k in data:
                base[k] = coerced[k]
        if not str(base.get("description") or "").strip():
            raise ValueError("description is required")
        base["item_int"] = old["item_int"] if old["item_int"] not in (None, "") else self._next_item_int()
        sets = ", ".join(f"{k}=?" for k in ITEM_DB_KEYS)
        self.conn.execute(
            f"UPDATE items SET {sets}, updated_at=? WHERE code=?",
            [base.get(k) for k in ITEM_DB_KEYS] + [ts, code],
        )
        self.conn.commit()
        return {"action": "updated", "code": code, "item": self.get_item(code)}

    def update_item_fields(self, code: str, updates: dict) -> sqlite3.Row:
        """Update only the supplied fields of an existing item."""
        item = self.get_item(code)
        if item is None:
            raise KeyError(f"item not found: {code}")
        coerced = self._coerce_item(updates)
        sets = {}
        for k in updates:
            if k in ITEM_DB_KEYS and k not in ("item_int",):
                sets[k] = coerced[k]
        if not sets:
            return item
        ts = now_iso()
        sql = ", ".join(f"{k}=?" for k in sets)
        self.conn.execute(f"UPDATE items SET {sql}, updated_at=? WHERE code=?",
                          list(sets.values()) + [ts, code])
        self.conn.commit()
        return self.get_item(code)

    def delete_item(self, code: str) -> bool:
        item = self.get_item(code)
        if item is None:
            raise KeyError(f"item not found: {code}")
        n = self.conn.execute(
            "SELECT COUNT(*) FROM sales_lines WHERE item_code=?", (code,)).fetchone()[0]
        if n:
            raise ValueError(
                f"item {code} has sales history ({n} line(s)) and cannot be deleted; "
                "inactivate it or merge it into another item instead")
        self.conn.execute("DELETE FROM items WHERE code=?", (code,))
        self.conn.execute("DELETE FROM counts WHERE code=?", (code,))
        self.conn.commit()
        return True

    def merge_items(self, source_code: str, target_code: str) -> dict:
        """Merge source item into target: move sales history, counts, then delete source."""
        source = self.get_item(source_code)
        target = self.get_item(target_code)
        if source is None:
            raise KeyError(f"item not found: {source_code}")
        if target is None:
            raise KeyError(f"item not found: {target_code}")
        if source["code"] == target["code"]:
            raise ValueError("cannot merge an item into itself")
        moved = self.conn.execute(
            "SELECT COUNT(*) FROM sales_lines WHERE item_code=?", (source["code"],)).fetchone()[0]
        self.conn.execute(
            "UPDATE sales_lines SET item_code=?, item_int=?, department=?, category_code=? WHERE item_code=?",
            (target["code"], target["item_int"], target["department"],
             target["category_code"], source["code"]),
        )
        for row in self.conn.execute(
                "SELECT count_month, qty FROM counts WHERE code=?", (source["code"],)).fetchall():
            ex = self.conn.execute(
                "SELECT 1 FROM counts WHERE count_month=? AND code=?",
                (row["count_month"], target["code"])).fetchone()
            if ex:
                self.conn.execute(
                    "UPDATE counts SET qty=qty+? WHERE count_month=? AND code=?",
                    (row["qty"] or 0, row["count_month"], target["code"]))
            else:
                self.conn.execute(
                    "UPDATE counts SET code=? WHERE count_month=? AND code=?",
                    (target["code"], row["count_month"], source["code"]))
        self.conn.execute("DELETE FROM items WHERE code=?", (source["code"],))
        self.conn.commit()
        return {"source": source["code"], "target": target["code"], "sales_lines_moved": moved}

    def replace_item_text(self, search: str, replace: str,
                          fields: tuple[str, ...] = ("description", "pack_size", "receipt_desc"),
                          include_inactive: bool = True) -> dict:
        """Case-insensitive find/replace on item text (menu 6.9 / path 6.22)."""
        if not search:
            raise ValueError("search text is required")
        allowed = [f for f in fields if f in ITEM_DB_KEYS]
        if not allowed:
            raise ValueError("no valid text fields selected")
        rows = self.list_items()
        changed = 0
        ts = now_iso()
        for r in rows:
            if not include_inactive and (r["active"] or "").upper() == "N":
                continue
            updates = {}
            for f in allowed:
                val = str(r[f] or "")
                if search.lower() in val.lower():
                    new = re.sub(re.escape(search), lambda _m: replace, val, flags=re.I)
                    if new != val:
                        updates[f] = new
            if updates:
                sets = ", ".join(f"{k}=?" for k in updates)
                self.conn.execute(f"UPDATE items SET {sets}, updated_at=? WHERE code=?",
                                  list(updates.values()) + [ts, r["code"]])
                changed += 1
        self.conn.commit()
        return {"changed": changed, "search": search, "replace": replace, "fields": allowed}

    # ------------------------------------------------------------------ records (4.2 categories)
    def save_category(self, data: dict, original_code: str | None = None) -> dict:
        raw_code = str(data.get("code", "") or "").strip()[:8]
        if not raw_code:
            raise ValueError("category code is required (max 8 characters)")
        desc = str(data.get("description", "") or "").strip()[:30]
        if not desc:
            raise ValueError("category description is required (max 30 characters)")
        original = (original_code or "").strip() or None
        old = None
        if original:
            old = self.conn.execute("SELECT * FROM categories WHERE code=?", (original,)).fetchone()
            if old is None:
                raise KeyError(f"category not found: {original}")
        existing = self.conn.execute("SELECT code FROM categories WHERE code=?", (raw_code,)).fetchone()
        if existing is not None and (old is None or raw_code != old["code"]):
            raise ValueError(f"category code already exists: {raw_code}")
        food = yn(data.get("food_item"), "Y")
        rw = yn(data.get("random_weight"), "N")
        margin = parse_number(data.get("margin"))
        ts = now_iso()
        if old is None:
            self.conn.execute(
                """INSERT INTO categories(code, description, food_item, random_weight, margin,
                   category_int, updated_at) VALUES(?,?,?,?,?,?,?)""",
                (raw_code, desc, food, rw, margin, self._next_category_int(), ts),
            )
            action = "added"
        else:
            if raw_code != old["code"]:
                self.conn.execute("UPDATE items SET category_code=? WHERE category_code=?",
                                  (raw_code, old["code"]))
            self.conn.execute(
                """UPDATE categories SET code=?, description=?, food_item=?, random_weight=?,
                   margin=?, updated_at=? WHERE code=?""",
                (raw_code, desc, food, rw, margin, ts, old["code"]),
            )
            action = "updated"
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM categories WHERE code=?", (raw_code,)).fetchone()
        return {"action": action, "code": raw_code, "category": row}

    def delete_category(self, code: str) -> bool:
        row = self.conn.execute("SELECT * FROM categories WHERE code=?", (code,)).fetchone()
        if row is None:
            raise KeyError(f"category not found: {code}")
        n = self.conn.execute(
            "SELECT COUNT(*) FROM items WHERE category_code=?", (code,)).fetchone()[0]
        if n:
            raise ValueError(f"category {code} is used by {n} item(s); merge it or reassign items first")
        self.conn.execute("DELETE FROM categories WHERE code=?", (code,))
        self.conn.commit()
        return True

    def merge_categories(self, source_code: str, target_code: str) -> dict:
        source = self.conn.execute("SELECT * FROM categories WHERE code=?", (source_code,)).fetchone()
        target = self.conn.execute("SELECT * FROM categories WHERE code=?", (target_code,)).fetchone()
        if source is None:
            raise KeyError(f"category not found: {source_code}")
        if target is None:
            raise KeyError(f"category not found: {target_code}")
        if source["code"] == target["code"]:
            raise ValueError("cannot merge a category into itself")
        moved = self.conn.execute(
            "UPDATE items SET category_code=? WHERE category_code=?",
            (target["code"], source["code"]),).rowcount
        self.conn.execute("DELETE FROM categories WHERE code=?", (source["code"],))
        self.conn.commit()
        return {"source": source["code"], "target": target["code"], "items_moved": moved}

    # ------------------------------------------------------------------ records (6 inventory / locations)
    def record_count(self, raw_code: str, qty, month: str | None = None) -> dict:
        """6.1.2 periodic count: store counted qty for the month and set item QOH."""
        item = self.find_item(raw_code, include_inactive=True)
        if item is None:
            raise KeyError(f"unknown item code: {raw_code}")
        q = parse_number(qty)
        if q is None or q < 0:
            raise ValueError(f"invalid counted quantity: {qty}")
        month = month or today_iso()[:7]
        ts = now_iso()
        self.conn.execute("UPDATE items SET qty_on_hand=?, updated_at=? WHERE code=?",
                          (q, ts, item["code"]))
        self.conn.execute(
            """INSERT INTO counts(count_month, code, qty, description, imported_at)
               VALUES(?,?,?,?,?) ON CONFLICT(count_month, code) DO UPDATE SET
               qty=excluded.qty, description=excluded.description, imported_at=excluded.imported_at""",
            (month, item["code"], q, item["description"] or "", ts),
        )
        self.conn.commit()
        return {"code": item["code"], "description": item["description"], "qty": q, "month": month}

    def list_locations(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM locations ORDER BY location_code").fetchall()

    def save_location(self, code: str, description: str = "", linear_feet=None) -> dict:
        c = str(code or "").strip()
        if not c:
            raise ValueError("location code is required")
        feet = parse_number(linear_feet)
        self.conn.execute(
            """INSERT INTO locations(location_code, description, linear_feet) VALUES(?,?,?)
               ON CONFLICT(location_code) DO UPDATE SET description=excluded.description,
               linear_feet=excluded.linear_feet""",
            (c, str(description or "").strip(), feet),
        )
        self.conn.commit()
        return {"code": c, "description": str(description or "").strip(), "linear_feet": feet}

    def delete_location(self, code: str) -> bool:
        cur = self.conn.execute("DELETE FROM locations WHERE location_code=?", (code,))
        if cur.rowcount == 0:
            raise KeyError(f"location not found: {code}")
        self.conn.commit()
        return True

    # ------------------------------------------------------------------ pricing helpers / system
    @staticmethod
    def price_from_margin(cost, margin_pct):
        if cost is None or margin_pct is None:
            return None
        m = float(margin_pct)
        if m >= 100:
            raise ValueError("margin must be less than 100%")
        return round(float(cost) / (1 - m / 100.0), 2)

    @staticmethod
    def margin_from_price(cost, srp):
        if cost is None or srp in (None, 0):
            return None
        return round((float(srp) - float(cost)) / float(srp) * 100.0, 2)

    def backup_database(self, target_path: str) -> str:
        """Backup the simulator database with SQLite's consistent backup API."""
        target_path = os.path.abspath(target_path)
        if target_path == os.path.abspath(self.path):
            raise ValueError("backup target cannot be the live simulator database file")
        os.makedirs(os.path.dirname(target_path) or ".", exist_ok=True)
        self.conn.commit()
        dst = sqlite3.connect(target_path)
        try:
            self.conn.backup(dst)
        finally:
            dst.close()
        return target_path

    def void_sale(self, sale_date: str | None = None, txn_no: int | None = None,
                  txn_type: str = "S", register_no: str = "1") -> dict:
        """Flag a sale/return as voided (menu 1.2)."""
        sale_date = parse_date_iso(sale_date) if sale_date else today_iso()
        if txn_no is None:
            row = self.conn.execute(
                "SELECT MAX(txn_no) AS m FROM sales_headers WHERE txn_type=? AND sale_date=?",
                (txn_type, sale_date)).fetchone()
            txn_no = row["m"]
        if not txn_no:
            raise KeyError("no sale to void")
        cur = self.conn.execute(
            """UPDATE sales_headers SET void_flag='Y' WHERE txn_type=? AND sale_date=?
               AND txn_no=? AND register_no=?""",
            (txn_type, sale_date, int(txn_no), str(register_no)),
        )
        if cur.rowcount == 0:
            raise KeyError(f"sale #{txn_no} not found on {sale_date}")
        self.conn.commit()
        return {"sale_date": sale_date, "txn_no": int(txn_no), "void_flag": "Y"}

    # ------------------------------------------------------------------ reports (menu 3 & 8.10 & 6)
    def _date_range(self, date_from: str | None, date_to: str | None) -> tuple[str, str]:
        df = parse_date_iso(date_from) if date_from else ""
        dt = parse_date_iso(date_to) if date_to else ""
        if not df and not dt:
            d = self.latest_sale_date()
            return d, d
        df = df or dt
        dt = dt or df
        return df, dt

    def sales_recap_text(self, date_from: str | None = None, date_to: str | None = None) -> str:
        df, dt = self._date_range(date_from, date_to)
        hrows = self.conn.execute(
            """SELECT txn_type, tender, COUNT(*) AS n, COALESCE(SUM(gross_sale),0) AS gross,
               COALESCE(SUM(total_discount),0) AS disc, COALESCE(SUM(total_sale),0) AS total,
               COALESCE(SUM(sales_tax),0) AS tax, COALESCE(SUM(net_sale),0) AS net,
               COALESCE(SUM(cogs),0) AS cogs, COALESCE(SUM(gross_profit),0) AS gp,
               COALESCE(SUM(items_count),0) AS items
               FROM sales_headers WHERE sale_date BETWEEN ? AND ? AND COALESCE(void_flag,'') != 'Y'
               GROUP BY txn_type, tender""", (df, dt)).fetchall()
        sale = {"n": 0, "gross": 0.0, "disc": 0.0, "total": 0.0, "tax": 0.0,
                "net": 0.0, "cogs": 0.0, "gp": 0.0, "items": 0}
        ret = {"n": 0, "gross": 0.0, "disc": 0.0, "total": 0.0, "tax": 0.0,
               "net": 0.0, "cogs": 0.0, "gp": 0.0, "items": 0}
        tenders: dict[str, float] = {}
        for r in hrows:
            target = sale if r["txn_type"] == "S" else ret
            target["n"] += r["n"]
            for k in ("gross", "disc", "total", "tax", "net", "cogs", "gp"):
                target[k] += float(r[k] or 0)
            if r["txn_type"] == "S":
                target["items"] += int(r["items"] or 0)
                tenders[r["tender"] or "cash"] = tenders.get(r["tender"] or "cash", 0.0) + float(r["total"] or 0)
        lines = [
            self.get_meta("store_name", "CoPOS Sim Store"),
            "CoPOS SALES RECAP",
            f"From {df} to {dt}",
            "",
            "SALES",
            f"  Transactions : {sale['n']}",
            f"  Gross Sales  : ${sale['gross']:.2f}",
            f"  Discounts    : ${sale['disc']:.2f}",
            f"  Sales Tax    : ${sale['tax']:.2f}",
            f"  Net Sales    : ${sale['net']:.2f}",
            f"  Cost of Goods: ${sale['cogs']:.2f}",
            f"  Gross Profit : ${sale['gp']:.2f}",
            f"  Items Sold   : {sale['items']}",
            "",
            "RETURNS",
            f"  Returns      : {ret['n']}",
            f"  Return Total : ${ret['net']:.2f}",
            f"  Return Tax   : ${ret['tax']:.2f}",
            "",
            "TENDERS (sales)",
        ]
        for k in sorted(tenders):
            lines.append(f"  {k:<12} : ${tenders[k]:.2f}")
        if not tenders:
            lines.append("  (none)")
        lines += ["",
                  f"NET SALES LESS RETURNS: ${sale['net'] - ret['net']:.2f}",
                  f"GROSS PROFIT LESS RETURNS: ${sale['gp'] - ret['gp']:.2f}"]
        return "\n".join(lines) + "\n"

    def department_sales_text(self, date_from: str | None = None,
                              date_to: str | None = None) -> str:
        df, dt = self._date_range(date_from, date_to)
        rows = self.conn.execute(
            """SELECT COALESCE(NULLIF(l.department,''), '?') AS dept,
               COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.extension - l.discount ELSE -(l.extension - l.discount) END),0) AS net,
               COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END),0) AS qty,
               COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.cogs ELSE -l.cogs END),0) AS cogs,
               COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.gross_profit ELSE -l.gross_profit END),0) AS gp
               FROM sales_lines l JOIN sales_headers h
                 ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date AND h.txn_no=l.txn_no
                 AND h.register_no=l.register_no
               WHERE l.sale_date BETWEEN ? AND ? AND COALESCE(h.void_flag,'') != 'Y'
               GROUP BY dept ORDER BY dept""", (df, dt)).fetchall()
        lines = [self.get_meta("store_name", "CoPOS Sim Store"),
                 f"CoPOS DEPARTMENT SALES  {df} .. {dt}", "",
                 f"{'Dept':<6} {'Qty':>9} {'Net Sales':>12} {'COGS':>10} {'Gross Profit':>14}"]
        tot = [0.0, 0.0, 0.0, 0.0]
        for r in rows:
            lines.append(f"{r['dept']:<6} {r['qty']:>9g} {r['net']:>12.2f} {r['cogs']:>10.2f} {r['gp']:>14.2f}")
            tot[0] += r["qty"]; tot[1] += r["net"]; tot[2] += r["cogs"]; tot[3] += r["gp"]
        lines.append("-" * 56)
        lines.append(f"{'TOTAL':<6} {tot[0]:>9g} {tot[1]:>12.2f} {tot[2]:>10.2f} {tot[3]:>14.2f}")
        return "\n".join(lines) + "\n"

    def returns_report_text(self, date_from: str | None = None,
                            date_to: str | None = None) -> str:
        df, dt = self._date_range(date_from, date_to)
        rows = self.conn.execute(
            """SELECT l.sale_date, l.txn_no, l.item_code, COALESCE(i.description, '') AS description,
               l.qty, l.price_used, l.extension
               FROM sales_lines l LEFT JOIN items i ON i.code = l.item_code
               WHERE l.txn_type='R' AND l.sale_date BETWEEN ? AND ? ORDER BY l.sale_date, l.txn_no, l.line_no""",
            (df, dt)).fetchall()
        lines = [self.get_meta("store_name", "CoPOS Sim Store"),
                 f"CoPOS RETURNS  {df} .. {dt}", ""]
        if not rows:
            lines.append("No returns in date range.")
        else:
            lines.append(f"{'Date':<11} {'Ret#':>5} {'Item Code':<15} {'Description':<30} {'Qty':>7} {'Price':>8} {'Ext':>9}")
            for r in rows:
                lines.append(f"{r['sale_date']:<11} {r['txn_no']:>5} {r['item_code']:<15} "
                             f"{(r['description'] or '')[:30]:<30} {r['qty']:>7g} "
                             f"{r['price_used'] or 0:>8.2f} {r['extension'] or 0:>9.2f}")
        return "\n".join(lines) + "\n"

    def top_items_report_text(self, limit: int = 15, date_from: str | None = None,
                              date_to: str | None = None) -> str:
        df, dt = self._date_range(date_from, date_to)
        rows = self.conn.execute(
            """SELECT l.item_code AS code, i.description AS description,
               COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.qty ELSE -l.qty END),0) AS qty,
               COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.extension - l.discount
                                 ELSE -(l.extension - l.discount) END),0) AS net,
               COALESCE(SUM(CASE WHEN l.txn_type='S' THEN l.cogs ELSE -l.cogs END),0) AS cogs
               FROM sales_lines l
               LEFT JOIN items i ON i.code = l.item_code
               JOIN sales_headers h ON h.txn_type=l.txn_type AND h.sale_date=l.sale_date
                 AND h.txn_no=l.txn_no AND h.register_no=l.register_no
               WHERE l.sale_date BETWEEN ? AND ? AND COALESCE(h.void_flag,'') != 'Y'
               GROUP BY l.item_code ORDER BY net DESC, qty DESC LIMIT ?""",
            (df, dt, int(limit))).fetchall()
        lines = [self.get_meta("store_name", "CoPOS Sim Store"),
                 f"CoPOS TOP ITEMS  {df} .. {dt}", "",
                 f"{'Code':<15} {'Description':<32} {'Qty':>7} {'Net':>9} {'COGS':>8} {'GP':>8}"]
        for r in rows:
            net = float(r["net"] or 0)
            cogs = float(r["cogs"] or 0)
            desc = (r["description"] or "")[:32]
            lines.append(f"{r['code']:<15} {desc:<32} {r['qty']:>7g} {net:>9.2f} {cogs:>8.2f} {net - cogs:>8.2f}")
        if not rows:
            lines.append("No sales in date range.")
        return "\n".join(lines) + "\n"

    def inventory_valuation_text(self) -> str:
        rows = self.conn.execute("SELECT * FROM items WHERE COALESCE(active,'Y') != 'N' ORDER BY code").fetchall()
        units = value_cost = value_retail = 0.0
        missing_cost = missing_price = 0
        lines = [self.get_meta("store_name", "CoPOS Sim Store"),
                 "CoPOS INVENTORY VALUATION / STATUS", "",
                 f"{'Code':<15} {'Description':<32} {'QOH':>8} {'Cost':>8} {'SRP':>8} {'Retail':>9}"]
        for r in rows:
            qty = float(r["qty_on_hand"] or 0)
            cost = r["unit_cost"]
            srp = r["unit_srp"]
            units += qty
            if cost not in (None, ""):
                value_cost += qty * float(cost)
            else:
                missing_cost += 1
            if srp not in (None, ""):
                value_retail += qty * float(srp)
            else:
                missing_price += 1
            cost_s = f"{float(cost):8.2f}" if cost not in (None, "") else f"{'-':>8}"
            srp_s = f"{float(srp):8.2f}" if srp not in (None, "") else f"{'-':>8}"
            lines.append(f"{r['code']:<15} {(r['description'] or '')[:32]:<32} {qty:>8g} "
                         f"{cost_s} {srp_s} {qty * float(srp or 0):>9.2f}")
        lines += ["-" * 82,
                  f"Active items: {len(rows)}   Units on hand: {units:g}",
                  f"Cost value  : ${value_cost:.2f}",
                  f"Retail value: ${value_retail:.2f}",
                  f"Potential margin: {((value_retail - value_cost) / value_retail * 100) if value_retail else 0:.1f}%",
                  f"Items missing cost: {missing_cost}   Items missing price: {missing_price}"]
        return "\n".join(lines) + "\n"

    def items_missing_cost_text(self) -> str:
        rows = self.conn.execute(
            """SELECT code, description, category_code, unit_srp FROM items
               WHERE COALESCE(active,'Y') != 'N' AND (unit_cost IS NULL OR unit_cost <= 0)
               ORDER BY code""").fetchall()
        lines = [self.get_meta("store_name", "CoPOS Sim Store"),
                 "CoPOS ITEMS MISSING COST (8.10.7)", ""]
        if not rows:
            lines.append("All active items have a unit cost.")
        for r in rows:
            srp = r["unit_srp"]
            lines.append(f"{r['code']:<15} {(r['description'] or '')[:32]:<32} "
                         f"cat {r['category_code'] or '-':<8} SRP {float(srp) if srp not in (None, '') else 0:.2f}")
        lines.append(f"\n{len(rows)} active item(s) missing cost.")
        return "\n".join(lines) + "\n"

    def items_on_sale_text(self, on_date: str | None = None) -> str:
        on_date = parse_date_iso(on_date) if on_date else today_iso()
        rows = self.conn.execute(
            """SELECT * FROM items WHERE COALESCE(active,'Y') != 'N'
               AND sale_price IS NOT NULL AND sale_price > 0 ORDER BY code""").fetchall()
        lines = [self.get_meta("store_name", "CoPOS Sim Store"),
                 f"CoPOS ITEMS ON SALE  ({on_date})", "",
                 f"{'Code':<15} {'Description':<30} {'SRP':>7} {'Sale':>7} {'Starts':<11} {'Ends':<11} Active?"]
        n = 0
        for r in rows:
            starts = parse_date_iso(r["sale_starts"] or "")
            ends = parse_date_iso(r["sale_ends"] or "")
            in_window = (not starts or on_date >= starts) and (not ends or on_date <= ends)
            n += 1 if in_window else 0
            lines.append(f"{r['code']:<15} {(r['description'] or '')[:30]:<30} {float(r['unit_srp'] or 0):>7.2f} "
                         f"{float(r['sale_price'] or 0):>7.2f} {starts or '-':<11} {ends or '-':<11} "
                         f"{'YES' if in_window else 'no'}")
        if not rows:
            lines.append("No items have a sale price assigned.")
        else:
            lines.append(f"\n{n} sale price(s) active on {on_date}.")
        return "\n".join(lines) + "\n"
