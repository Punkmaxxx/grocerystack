"""Bridge staging store (SQLite): CoPOS data imported for matching/translation.

Runtime database file is git-ignored.  It keeps a mirror of CoPOS items,
categories, sales/TLOG lines, movement reports and inventory counts so that
re-imports are idempotent and conversions can be previewed/audited.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import sqlite3
from typing import Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS copos_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_code TEXT NOT NULL UNIQUE,
    canonical_key TEXT NOT NULL DEFAULT '',
    alt_canonical_key TEXT NOT NULL DEFAULT '',
    description TEXT DEFAULT '',
    department TEXT DEFAULT '',
    category_code TEXT DEFAULT '',
    brand_code TEXT DEFAULT '',
    vendor_code TEXT DEFAULT '',
    vendor_sku TEXT DEFAULT '',
    unit_cost REAL,
    margin REAL,
    unit_srp REAL,
    case_cost REAL,
    case_retail REAL,
    qty_case REAL,
    break_pack TEXT DEFAULT '',
    single_item_price REAL,
    member_price REAL,
    pack_size TEXT DEFAULT '',
    item_units TEXT DEFAULT '',
    food_item TEXT DEFAULT '',
    random_weight TEXT DEFAULT '',
    ebt_eligible TEXT DEFAULT '',
    discountable TEXT DEFAULT '',
    taxable TEXT DEFAULT '',
    receipt_desc TEXT DEFAULT '',
    location TEXT DEFAULT '',
    qty_on_hand REAL DEFAULT 0,
    reorder_level REAL,
    ideal_level REAL,
    out_of_stock TEXT DEFAULT '',
    active TEXT DEFAULT 'Y',
    date_added TEXT DEFAULT '',
    date_last_sold TEXT DEFAULT '',
    sales_6mo REAL,
    sale_price REAL,
    sale_cost REAL,
    sale_starts TEXT DEFAULT '',
    sale_ends TEXT DEFAULT '',
    member_sale_price REAL,
    item_internal TEXT DEFAULT '',
    alt_code TEXT DEFAULT '',
    expiry_days REAL,
    tare_weight REAL,
    raw_json TEXT DEFAULT '',
    source_file TEXT DEFAULT '',
    imported_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_copos_items_canon ON copos_items(canonical_key);
CREATE INDEX IF NOT EXISTS idx_copos_items_alt ON copos_items(alt_canonical_key);
CREATE TABLE IF NOT EXISTS copos_categories (
    code TEXT PRIMARY KEY,
    description TEXT DEFAULT '',
    food_item TEXT DEFAULT '',
    random_weight TEXT DEFAULT '',
    margin REAL,
    source_file TEXT DEFAULT '',
    imported_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_type TEXT NOT NULL,
    txn_date TEXT NOT NULL,
    txn_no TEXT NOT NULL,
    register_no TEXT DEFAULT '',
    cashier TEXT DEFAULT '',
    member_no TEXT DEFAULT '',
    gross REAL,
    total REAL,
    tax REAL,
    net REAL,
    items_count INTEGER,
    cogs REAL,
    gross_profit REAL,
    void_flag TEXT DEFAULT '',
    time TEXT DEFAULT '',
    raw_json TEXT DEFAULT '',
    source_file TEXT DEFAULT '',
    imported_at TEXT NOT NULL,
    UNIQUE(txn_type, txn_date, txn_no, register_no)
);
CREATE TABLE IF NOT EXISTS sale_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_type TEXT NOT NULL,
    txn_date TEXT NOT NULL,
    txn_no TEXT NOT NULL,
    line_no INTEGER NOT NULL,
    register_no TEXT DEFAULT '',
    item_code TEXT DEFAULT '',
    canonical_key TEXT DEFAULT '',
    item_internal TEXT DEFAULT '',
    description TEXT DEFAULT '',
    department TEXT DEFAULT '',
    category_code TEXT DEFAULT '',
    qty REAL DEFAULT 0,
    price REAL,
    base_price REAL,
    extension REAL,
    sales_tax REAL,
    cogs REAL,
    gross_profit REAL,
    food_item TEXT DEFAULT '',
    random_weight TEXT DEFAULT '',
    raw_json TEXT DEFAULT '',
    imported_at TEXT NOT NULL,
    UNIQUE(txn_type, txn_date, txn_no, register_no, line_no)
);
CREATE INDEX IF NOT EXISTS idx_sale_lines_canon ON sale_lines(canonical_key);
CREATE TABLE IF NOT EXISTS sale_sheet (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_code TEXT NOT NULL,
    canonical_key TEXT NOT NULL DEFAULT '',
    vendor_sku TEXT DEFAULT '',
    description TEXT DEFAULT '',
    qty_case REAL,
    starts_on TEXT DEFAULT '',
    ends_on TEXT DEFAULT '',
    sale_cost REAL,
    sale_unit TEXT DEFAULT '',
    sale_price REAL,
    source_file TEXT DEFAULT '',
    imported_at TEXT NOT NULL,
    UNIQUE(item_code, source_file)
);
CREATE TABLE IF NOT EXISTS movement (
    canonical_key TEXT NOT NULL,
    item_code TEXT NOT NULL,
    description TEXT DEFAULT '',
    department TEXT DEFAULT '',
    category TEXT DEFAULT '',
    brand TEXT DEFAULT '',
    vendor TEXT DEFAULT '',
    cost REAL,
    srp REAL,
    cogs REAL,
    gross_profit REAL,
    achieved_margin REAL,
    applied_margin REAL,
    date_added TEXT DEFAULT '',
    date_last_sold TEXT DEFAULT '',
    sold_6mo REAL,
    sold_3mo REAL,
    sold_30d REAL,
    inactive TEXT DEFAULT '',
    source_file TEXT DEFAULT '',
    imported_at TEXT NOT NULL,
    PRIMARY KEY (canonical_key, item_code)
);
CREATE TABLE IF NOT EXISTS counts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    count_month TEXT NOT NULL DEFAULT '',
    item_code TEXT NOT NULL,
    canonical_key TEXT NOT NULL DEFAULT '',
    description TEXT DEFAULT '',
    quantity REAL DEFAULT 0,
    department TEXT DEFAULT '',
    category TEXT DEFAULT '',
    location TEXT DEFAULT '',
    source_file TEXT DEFAULT '',
    imported_at TEXT NOT NULL,
    UNIQUE(count_month, item_code, source_file)
);
CREATE TABLE IF NOT EXISTS links (
    canonical_key TEXT PRIMARY KEY,
    local_upc TEXT DEFAULT '',
    local_db TEXT DEFAULT '',
    local_title TEXT DEFAULT '',
    match_method TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_movement_reports (
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    totals_json TEXT NOT NULL DEFAULT '{}',
    source_file TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL,
    PRIMARY KEY (period_start, period_end)
);
CREATE TABLE IF NOT EXISTS daily_movement (
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    canonical_key TEXT NOT NULL DEFAULT '',
    item_code TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    brand TEXT NOT NULL DEFAULT '',
    pack_size TEXT NOT NULL DEFAULT '',
    vendor_code TEXT NOT NULL DEFAULT '',
    vendor_sku TEXT NOT NULL DEFAULT '',
    category_code TEXT NOT NULL DEFAULT '',
    department TEXT NOT NULL DEFAULT '',
    item_location TEXT NOT NULL DEFAULT '',
    current_unit_srp REAL,
    current_unit_cost REAL,
    applied_margin REAL,
    avg_srp REAL,
    avg_cost REAL,
    qty_sold REAL NOT NULL DEFAULT 0,
    qty_sold_on_sale REAL NOT NULL DEFAULT 0,
    total_srp REAL,
    total_cogs REAL,
    gross_profit REAL,
    gross_profit_regular REAL,
    gross_profit_on_sale REAL,
    achieved_margin REAL,
    member_avg_srp REAL,
    member_qty_sold REAL,
    member_total_srp REAL,
    member_total_cogs REAL,
    member_gross_profit REAL,
    member_achieved_margin REAL,
    non_member_avg_srp REAL,
    non_member_qty_sold REAL,
    non_member_total_srp REAL,
    non_member_total_cogs REAL,
    non_member_gross_profit REAL,
    non_member_achieved_margin REAL,
    last_sold_on TEXT NOT NULL DEFAULT '',
    gen_sale_price REAL,
    gen_sale_starts TEXT NOT NULL DEFAULT '',
    gen_sale_ends TEXT NOT NULL DEFAULT '',
    mo_sale_price REAL,
    mo_sale_starts TEXT NOT NULL DEFAULT '',
    mo_sale_ends TEXT NOT NULL DEFAULT '',
    qty_low REAL,
    qty_spoiled REAL NOT NULL DEFAULT 0,
    qty_case REAL,
    raw_json TEXT NOT NULL DEFAULT '{}',
    source_file TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL,
    PRIMARY KEY (period_start, period_end, item_code)
);
CREATE INDEX IF NOT EXISTS idx_daily_movement_period ON daily_movement(period_end, period_start);
CREATE TABLE IF NOT EXISTS daily_movement_applied (
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    target_path TEXT NOT NULL,
    upc TEXT NOT NULL,
    qty_sold_applied REAL NOT NULL DEFAULT 0,
    qty_spoiled_applied REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (period_start, period_end, target_path, upc)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    direction TEXT DEFAULT '',
    action TEXT DEFAULT '',
    target TEXT DEFAULT '',
    detail TEXT DEFAULT ''
);
"""


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


ITEM_FIELDS = [
    "item_code", "canonical_key", "alt_canonical_key", "description", "department",
    "category_code", "brand_code", "vendor_code", "vendor_sku", "unit_cost", "margin",
    "unit_srp", "case_cost", "case_retail", "qty_case", "break_pack", "single_item_price",
    "member_price", "pack_size", "item_units", "food_item", "random_weight",
    "ebt_eligible", "discountable", "taxable", "receipt_desc", "location",
    "qty_on_hand", "reorder_level", "ideal_level", "out_of_stock", "active",
    "date_added", "date_last_sold", "sales_6mo", "sale_price", "sale_cost",
    "sale_starts", "sale_ends", "member_sale_price", "item_internal", "alt_code",
    "expiry_days", "tare_weight", "raw_json", "source_file",
]


class BridgeStore:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.commit()
        finally:
            self.conn.close()

    # -- audit ------------------------------------------------------------
    def audit(self, direction: str, action: str, target: str, detail: str = "") -> None:
        self.conn.execute(
            "INSERT INTO audit_log(at, direction, action, target, detail) VALUES(?,?,?,?,?)",
            (now_iso(), direction, action, target, detail),
        )
        self.conn.commit()

    def recent_audit(self, limit: int = 20) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()

    # -- categories -------------------------------------------------------
    def upsert_categories(self, rows: Iterable[dict], source_file: str = "") -> dict:
        added = updated = 0
        ts = now_iso()
        for r in rows:
            code = (r.get("code") or "").strip()
            if not code:
                continue
            exists = self.conn.execute(
                "SELECT code FROM copos_categories WHERE code=?", (code,)
            ).fetchone()
            if exists:
                self.conn.execute(
                    """UPDATE copos_categories SET description=?, food_item=?, random_weight=?,
                       margin=?, source_file=?, imported_at=? WHERE code=?""",
                    (r.get("description", ""), r.get("food_item", ""), r.get("random_weight", ""),
                     r.get("margin"), source_file, ts, code),
                )
                updated += 1
            else:
                self.conn.execute(
                    """INSERT INTO copos_categories(code, description, food_item, random_weight,
                       margin, source_file, imported_at) VALUES(?,?,?,?,?,?,?)""",
                    (code, r.get("description", ""), r.get("food_item", ""),
                     r.get("random_weight", ""), r.get("margin"), source_file, ts),
                )
                added += 1
        self.conn.commit()
        return {"added": added, "updated": updated}

    def categories(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM copos_categories ORDER BY code").fetchall()

    # -- items ------------------------------------------------------------
    def upsert_items(self, rows: Iterable[dict], source_file: str = "") -> dict:
        """Upsert by CoPOS item code (latest import wins for the same code)."""
        added = updated = 0
        ts = now_iso()
        for r in rows:
            code = (r.get("item_code") or "").strip()
            if not code:
                continue
            data = {k: r.get(k) for k in ITEM_FIELDS}
            data["item_code"] = code
            for required_text in ("canonical_key", "alt_canonical_key"):
                if data.get(required_text) is None:
                    data[required_text] = ""
            data["source_file"] = source_file or r.get("source_file", "")
            data["imported_at"] = ts
            exists = self.conn.execute(
                "SELECT id FROM copos_items WHERE item_code=?", (code,)
            ).fetchone()
            if exists:
                cols = [k for k in ITEM_FIELDS if k not in ("item_code", "source_file")]
                sets = ", ".join(f"{c}=?" for c in cols)
                vals = [data.get(c) for c in cols]
                # Preserve previously imported fields that the update doesn't supply
                # (template imports may only carry some columns).
                cur = self.conn.execute(
                    "SELECT * FROM copos_items WHERE id=?", (exists["id"],)
                ).fetchone()
                for c in cols:
                    v = data.get(c)
                    if (v is None or v == "") and cur[c] not in (None, ""):
                        data[c] = cur[c]
                        vals[cols.index(c)] = cur[c]
                self.conn.execute(
                    f"UPDATE copos_items SET {sets}, source_file=?, imported_at=? WHERE id=?",
                    vals + [data["source_file"], ts, exists["id"]],
                )
                updated += 1
            else:
                # Blank QOH in the source file means "not supplied" for staging
                # but new rows start at zero.
                if data.get("qty_on_hand") is None:
                    data["qty_on_hand"] = 0.0
                cols = ITEM_FIELDS + ["imported_at"]
                vals = [data.get(c) for c in ITEM_FIELDS] + [ts]
                self.conn.execute(
                    f"INSERT INTO copos_items({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
                    vals,
                )
                added += 1
        self.conn.commit()
        return {"added": added, "updated": updated}

    def items(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM copos_items ORDER BY item_code").fetchall()

    def item_by_code(self, code: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM copos_items WHERE item_code=?", (code,)
        ).fetchone()

    def find_items_by_canonical(self, canonical_key: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM copos_items WHERE canonical_key=? OR alt_canonical_key=?",
            (canonical_key, canonical_key),
        ).fetchall()

    # -- sales / TLOG -----------------------------------------------------
    def upsert_sales(self, txns: Iterable[dict], source_file: str = "") -> dict:
        """Store parsed TLOG transactions.  ``txns`` items use parsed field
        names from copos_formats.TLOG_* (strings).  Re-import replaces the
        transaction atomically."""
        ts = now_iso()
        headers = lines = 0
        for txn in txns:
            ttype = txn.get("txn_type", "S")
            header = txn.get("header") or {}
            raw_lines = txn.get("lines") or []
            is_sale = ttype == "S"
            date_key = "sale_date" if is_sale else "return_date"
            no_key = "sale_no" if is_sale else "return_no"
            def f(key, src=None):
                try:
                    v = (header if src is None else src).get(key, "")
                    return float(v) if str(v).strip() not in ("", "-") else None
                except (TypeError, ValueError):
                    return None
            def s(key, src=None):
                v = (header if src is None else src).get(key, "")
                return "" if v is None else str(v).strip()
            def intval(value):
                n = _numf(value)
                return int(n) if n is not None else 0
            if not header:
                # Stage true orphan lines under a synthetic header derived from
                # the first line's date/doc number instead of discarding them.
                if not raw_lines:
                    continue
                sample = raw_lines[0]
                txn_date = s(date_key, sample)
                txn_no = s(no_key, sample)
                register_no = s("register_no", sample)
                if not txn_date and not txn_no:
                    continue
            else:
                txn_date = s(date_key)
                txn_no = s(no_key)
                register_no = s("register_no")
            if not txn_date and not txn_no:
                continue
            if is_sale:
                gross, total, tax, net = f("gross_sale"), f("total_sale"), f("sales_tax_total"), f("net_sale")
                cogs, gp = f("cogs"), f("gross_profit")
                items_count = intval(header.get("items_in_sale"))
            else:
                gross, total, tax, net = f("gross_return"), f("total_return"), f("sales_tax_total"), f("net_return")
                cogs = sum((_numf(l.get("cogs")) or 0.0) for l in raw_lines)
                gp = None
                items_count = intval(header.get("returned_items"))
            time_value = s("sale_time" if is_sale else "return_time")
            # Replace this document's header + lines for idempotent re-import.
            self.conn.execute(
                "DELETE FROM sales WHERE txn_type=? AND txn_date=? AND txn_no=? AND register_no=?",
                (ttype, txn_date, txn_no, register_no),
            )
            self.conn.execute(
                "DELETE FROM sale_lines WHERE txn_type=? AND txn_date=? AND txn_no=? AND register_no=?",
                (ttype, txn_date, txn_no, register_no),
            )
            self.conn.execute(
                """INSERT INTO sales(txn_type, txn_date, txn_no, register_no, cashier, member_no,
                   gross, total, tax, net, items_count, cogs, gross_profit, void_flag, time,
                   raw_json, source_file, imported_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (ttype, txn_date, txn_no, register_no, s("cashier"), s("member_no"),
                 gross, total, tax, net, items_count, cogs, gp, s("void_flag"), time_value,
                 json.dumps(header or {"_orphan": True, "synthetic": True}, sort_keys=True, default=str), source_file, ts),
            )
            headers += 1
            for idx, line in enumerate(txn.get("lines", []), 1):
                code = _s(line.get("item_code"))
                from normalize import canonical_code
                self.conn.execute(
                    """INSERT OR REPLACE INTO sale_lines(txn_type, txn_date, txn_no, line_no,
                       register_no, item_code, canonical_key, item_internal, department,
                       category_code, qty, price, base_price, extension, sales_tax, cogs,
                       gross_profit, food_item, random_weight, raw_json, imported_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (ttype, txn_date, txn_no, idx, register_no, code, canonical_code(code),
                     _s(line.get("item_internal")),
                     _s(line.get("department") or line.get("department#")),
                     _s(line.get("category_code")),
                     _numf(line.get("qty_sold") if is_sale else line.get("qty_returned")) or 0.0,
                     _numf(line.get("price_used") or line.get("base_price")),
                     _numf(line.get("base_price") or line.get("price_used")),
                     _numf(line.get("extension")), _numf(line.get("sales_tax")),
                     _numf(line.get("cogs")), _numf(line.get("gross_profit")),
                     _s(line.get("food_item")), _s(line.get("random_weight")),
                     json.dumps(line, sort_keys=True, default=str), ts),
                )
                lines += 1
        self.conn.commit()
        return {"headers": headers, "lines": lines}

    def sales_summary(self) -> dict:
        row = self.conn.execute(
            """SELECT
                 SUM(CASE WHEN txn_type='S' THEN 1 ELSE 0 END) AS sales_count,
                 SUM(CASE WHEN txn_type='R' THEN 1 ELSE 0 END) AS return_count,
                 SUM(CASE WHEN txn_type='S' THEN total ELSE 0 END) AS sales_total,
                 SUM(CASE WHEN txn_type='R' THEN total ELSE 0 END) AS returns_total,
                 SUM(CASE WHEN txn_type='S' THEN tax ELSE 0 END) AS sales_tax,
                 SUM(CASE WHEN txn_type='S' THEN gross_profit ELSE 0 END) AS gross_profit
               FROM sales"""
        ).fetchone()
        out = {k: (row[k] or 0) for k in row.keys()}
        out["top_items"] = [
            dict(r) for r in self.conn.execute(
                """SELECT canonical_key,
                          MAX(item_code) AS item_code,
                          SUM(CASE WHEN txn_type='S' THEN qty ELSE -qty END) AS net_qty,
                          SUM(CASE WHEN txn_type='S' THEN extension ELSE -extension END) AS net_sales
                   FROM sale_lines GROUP BY canonical_key
                   ORDER BY net_qty DESC LIMIT 10"""
            ).fetchall()
        ]
        out["unmatched_codes"] = [
            r["canonical_key"] for r in self.conn.execute(
                """SELECT DISTINCT canonical_key FROM sale_lines
                   WHERE canonical_key NOT IN (SELECT canonical_key FROM copos_items)
                     AND canonical_key NOT IN (SELECT alt_canonical_key FROM copos_items)
                   ORDER BY canonical_key"""
            ).fetchall()
        ]
        return out

    # -- sale sheet (SA######.TXT) ---------------------------------------
    def upsert_sale_sheet(self, rows: Iterable[dict], source_file: str = "") -> dict:
        ts = now_iso()
        n = 0
        for r in rows:
            code = (r.get("code") or "").strip()
            if not code:
                continue
            from normalize import canonical_code
            self.conn.execute(
                """INSERT OR REPLACE INTO sale_sheet(item_code, canonical_key, vendor_sku,
                   description, qty_case, starts_on, ends_on, sale_cost, sale_unit,
                   sale_price, source_file, imported_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (code, canonical_code(code), r.get("vendor_sku", ""), r.get("description", ""),
                 r.get("qty_case"), r.get("starts_on", ""), r.get("ends_on", ""),
                 r.get("sale_cost"), r.get("sale_unit", ""), r.get("sale_price"),
                 source_file, ts),
            )
            n += 1
        self.conn.commit()
        return {"rows": n}

    # -- movement ---------------------------------------------------------
    def upsert_movement(self, rows: Iterable[dict], source_file: str = "") -> dict:
        ts = now_iso()
        n = 0
        for r in rows:
            code = (r.get("code") or "").strip()
            if not code:
                continue
            from normalize import canonical_code, parse_date_iso
            key = canonical_code(code)
            self.conn.execute(
                """INSERT OR REPLACE INTO movement(canonical_key, item_code, description,
                   department, category, brand, vendor, cost, srp, cogs, gross_profit,
                   achieved_margin, applied_margin, date_added, date_last_sold, sold_6mo,
                   sold_3mo, sold_30d, inactive, source_file, imported_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (key, code, r.get("description", ""), r.get("department", ""),
                 r.get("category", ""), r.get("brand", ""), r.get("vendor", ""),
                 r.get("cost"), r.get("srp"), r.get("cogs"), r.get("gross_profit"),
                 r.get("achieved_margin"), r.get("applied_margin"),
                 parse_date_iso(r.get("date_added", "")),
                 parse_date_iso(r.get("date_last_sold", "")),
                 r.get("sold_6mo"), r.get("sold_3mo"), r.get("sold_30d"),
                 r.get("inactive", ""), source_file, ts),
            )
            n += 1
        self.conn.commit()
        return {"rows": n}

    def movement(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM movement ORDER BY COALESCE(sold_6mo, 0) DESC, item_code"
        ).fetchall()

    # -- daily movement (CoPOS Option 3.21) --------------------------------
    _DAILY_STRING_FIELDS = (
        "description", "brand", "pack_size", "vendor_code", "vendor_sku",
        "category_code", "department", "item_location", "last_sold_on",
        "gen_sale_starts", "gen_sale_ends", "mo_sale_starts", "mo_sale_ends",
    )
    _DAILY_NUMERIC_FIELDS = (
        "current_unit_srp", "current_unit_cost", "applied_margin", "avg_srp",
        "avg_cost", "qty_sold", "qty_sold_on_sale", "total_srp", "total_cogs",
        "gross_profit", "gross_profit_regular", "gross_profit_on_sale",
        "achieved_margin", "member_avg_srp", "member_qty_sold",
        "member_total_srp", "member_total_cogs", "member_gross_profit",
        "member_achieved_margin", "non_member_avg_srp", "non_member_qty_sold",
        "non_member_total_srp", "non_member_total_cogs",
        "non_member_gross_profit", "non_member_achieved_margin",
        "gen_sale_price", "mo_sale_price", "qty_low", "qty_spoiled", "qty_case",
    )

    def upsert_daily_movement(self, rows: Iterable[dict], metadata: dict,
                              totals: dict | None = None,
                              source_file: str = "") -> dict:
        """Store one parsed daily sales/spoilage report period atomically."""
        from normalize import canonical_code

        period_start = str((metadata or {}).get("from_date") or "").strip()
        period_end = str((metadata or {}).get("to_date") or "").strip()
        if not period_start or not period_end:
            raise ValueError("Daily movement report metadata needs from_date and to_date.")
        ts = now_iso()
        row_list = list(rows or [])
        with self.conn:
            self.conn.execute(
                """INSERT INTO daily_movement_reports(
                       period_start, period_end, metadata_json, totals_json,
                       source_file, imported_at)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(period_start, period_end) DO UPDATE SET
                       metadata_json=excluded.metadata_json,
                       totals_json=excluded.totals_json,
                       source_file=excluded.source_file,
                       imported_at=excluded.imported_at""",
                (period_start, period_end, json.dumps(metadata or {}, sort_keys=True),
                 json.dumps(totals or {}, sort_keys=True), source_file, ts),
            )
            # A re-exported report for the same period replaces the whole batch.
            self.conn.execute(
                "DELETE FROM daily_movement WHERE period_start=? AND period_end=?",
                (period_start, period_end),
            )
            seen: set[str] = set()
            inserted = 0
            for r in row_list:
                code = str(r.get("code") or r.get("item_code") or "").strip().lstrip("'").strip()
                if not code or code in seen:
                    continue
                seen.add(code)
                key = canonical_code(code)
                vals = [period_start, period_end, key, code]
                for f in self._DAILY_STRING_FIELDS:
                    vals.append(str(r.get(f) or "").strip())
                for f in self._DAILY_NUMERIC_FIELDS:
                    v = r.get(f)
                    try:
                        num = float(v) if v not in (None, "") else None
                    except (TypeError, ValueError):
                        num = None
                    if f in ("qty_sold", "qty_sold_on_sale", "qty_spoiled") and num is None:
                        num = 0.0
                    vals.append(num)
                # defaults for qty columns: numeric keys above already carry 0/NULL
                raw = dict(r)
                vals.extend([json.dumps(raw, sort_keys=True, default=str), source_file, ts])
                cols = (
                    ["period_start", "period_end", "canonical_key", "item_code"]
                    + list(self._DAILY_STRING_FIELDS)
                    + list(self._DAILY_NUMERIC_FIELDS)
                    + ["raw_json", "source_file", "imported_at"]
                )
                self.conn.execute(
                    f"INSERT INTO daily_movement({', '.join(cols)}) "
                    f"VALUES({', '.join('?' for _ in cols)})", vals)
                inserted += 1
        return {"rows": inserted, "period_start": period_start,
                "period_end": period_end, "source_file": source_file}

    def daily_movement_reports(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM daily_movement_reports ORDER BY period_end DESC, imported_at DESC"
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["metadata"] = json.loads(d.pop("metadata_json") or "{}")
            except ValueError:
                d["metadata"] = {}
            try:
                d["totals"] = json.loads(d.pop("totals_json") or "{}")
            except ValueError:
                d["totals"] = {}
            out.append(d)
        return out

    def daily_movement_report(self, period_end: str | None = None) -> dict | None:
        if period_end:
            rec = self.conn.execute(
                "SELECT * FROM daily_movement_reports WHERE period_end=? "
                "ORDER BY imported_at DESC LIMIT 1", (str(period_end).strip(),)).fetchone()
        else:
            rec = self.conn.execute(
                "SELECT * FROM daily_movement_reports "
                "ORDER BY period_end DESC, imported_at DESC LIMIT 1").fetchone()
        if rec is None:
            return None
        return self._daily_report_payload(str(rec["period_start"]), str(rec["period_end"]))

    def _daily_report_payload(self, period_start: str, period_end: str) -> dict | None:
        rec = self.conn.execute(
            "SELECT * FROM daily_movement_reports WHERE period_start=? AND period_end=?",
            (period_start, period_end)).fetchone()
        if rec is None:
            return None
        d = dict(rec)
        meta = json.loads(d.get("metadata_json") or "{}")
        totals = json.loads(d.get("totals_json") or "{}")
        rows = [dict(r) for r in self.conn.execute(
            "SELECT * FROM daily_movement WHERE period_start=? AND period_end=? "
            "ORDER BY description COLLATE NOCASE, item_code",
            (period_start, period_end)).fetchall()]
        return {"period_start": period_start, "period_end": period_end,
                "metadata": meta, "totals": totals, "rows": rows,
                "source_file": d.get("source_file", ""),
                "imported_at": d.get("imported_at", "")}

    def daily_movement_rows(self, period_end: str | None = None) -> list[sqlite3.Row]:
        if period_end:
            return self.conn.execute(
                "SELECT * FROM daily_movement WHERE period_end=? ORDER BY description COLLATE NOCASE, item_code",
                (str(period_end).strip(),)).fetchall()
        return self.conn.execute(
            "SELECT * FROM daily_movement ORDER BY period_end DESC, description COLLATE NOCASE, item_code"
        ).fetchall()

    def applied_daily_movement(self, period_start: str, period_end: str) -> dict[tuple[str, str], dict]:
        rows = self.conn.execute(
            "SELECT * FROM daily_movement_applied WHERE period_start=? AND period_end=?",
            (period_start, period_end)).fetchall()
        return {(str(r["target_path"]), str(r["upc"])): dict(r) for r in rows}

    def record_daily_movement_applied(self, period_start: str, period_end: str,
                                      rows: Iterable[dict]) -> int:
        ts = now_iso()
        n = 0
        with self.conn:
            for r in rows or []:
                path = str(r.get("target_path") or "")
                upc = str(r.get("upc") or "")
                if not path or not upc:
                    continue
                self.conn.execute(
                    """INSERT INTO daily_movement_applied(
                           period_start, period_end, target_path, upc,
                           qty_sold_applied, qty_spoiled_applied, updated_at)
                       VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(period_start, period_end, target_path, upc) DO UPDATE SET
                           qty_sold_applied=excluded.qty_sold_applied,
                           qty_spoiled_applied=excluded.qty_spoiled_applied,
                           updated_at=excluded.updated_at""",
                    (period_start, period_end, path, upc,
                     float(r.get("qty_sold_applied") or 0),
                     float(r.get("qty_spoiled_applied") or 0), ts))
                n += 1
        return n

    # -- counts -----------------------------------------------------------
    def upsert_counts(self, rows: Iterable[dict], count_month: str = "",
                      source_file: str = "") -> dict:
        ts = now_iso()
        n = 0
        for r in rows:
            code = (r.get("code") or "").strip()
            if not code:
                continue
            from normalize import canonical_code
            self.conn.execute(
                """INSERT OR REPLACE INTO counts(count_month, item_code, canonical_key,
                   description, quantity, department, category, location, source_file,
                   imported_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (count_month, code, canonical_code(code), r.get("description", ""),
                 r.get("quantity") or 0.0, r.get("department", ""), r.get("category", ""),
                 r.get("location", ""), source_file, ts),
            )
            n += 1
        self.conn.commit()
        return {"rows": n}

    def counts(self, count_month: str | None = None) -> list[sqlite3.Row]:
        if count_month:
            return self.conn.execute(
                "SELECT * FROM counts WHERE count_month=? ORDER BY item_code",
                (count_month,),
            ).fetchall()
        return self.conn.execute(
            "SELECT * FROM counts ORDER BY count_month DESC, item_code"
        ).fetchall()

    # -- links ------------------------------------------------------------
    def upsert_link(self, canonical_key: str, local_upc: str, local_db: str,
                    local_title: str, match_method: str) -> None:
        self.conn.execute(
            """INSERT INTO links(canonical_key, local_upc, local_db, local_title,
               match_method, updated_at) VALUES(?,?,?,?,?,?)
               ON CONFLICT(canonical_key) DO UPDATE SET local_upc=excluded.local_upc,
               local_db=excluded.local_db, local_title=excluded.local_title,
               match_method=excluded.match_method, updated_at=excluded.updated_at""",
            (canonical_key, local_upc, local_db, local_title, match_method, now_iso()),
        )
        self.conn.commit()

    def links(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM links ORDER BY local_db, local_upc").fetchall()

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default


def _s(v) -> str:
    return "" if v is None else str(v).strip()


def _numf(v) -> float | None:
    if v is None:
        return None
    s = str(v).strip().replace("$", "").replace(",", "")
    if s in ("", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None
