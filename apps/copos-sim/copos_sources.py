"""Data sources for the CoPOS simulator.

Two modes share one UI/CLI surface:

* ``CoPOSSim`` (copos_sim_db.py) — the simulator's own CoPOS database
  (read/write).  Import store CoPOS exports here, ring sales, edit items.
* ``AppCatalogSource`` — a read-only CoPOS-style view of the user's
  ``barcode-inventory`` labeled SQLite databases (``databases/*.db``).  Switch
  to this source to see the app catalog in the CoPOS screens ("conversely"),
  without the simulator ever writing to the app databases.

App catalog mapping (documented approximation, no app data is modified):

  code          <- product.upc
  description   <- title / description / brand / upc
  category_code <- derived unique <=8 char code per distinct local category
  brand_code    <- derived <=6 char code; brand_display <- raw brand text
  unit_srp      <- positive product.srp (fallback lowest_price, then highest_price)
  unit_cost     <- product.cost when present
  qty_on_hand   <- quantity_on_hand
  pack_size     <- size
  item_units    <- LBS for random-weight-style categories (Produce/Bulk/Deli/…)
  department    <- "1" (the app database has no department column)
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import sqlite3
import unicodedata
import urllib.parse

import copos_codec as codec
from copos_sim_db import (
    canonical_code, parse_date_iso, today_iso, us_date,
)


class SourceUnavailable(RuntimeError):
    """Raised when an operation is not supported by the active source."""


def default_app_db_dir() -> str:
    """Sibling ``barcode-inventory/databases`` folder (or ``BARCODE_DB_DIR``)."""
    env = os.environ.get("BARCODE_DB_DIR")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.abspath(os.path.join(os.path.dirname(here), "barcode-inventory", "databases"))


def _slugify(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (label or "").lower()).strip("-") or "default"


def _display_label(stem: str) -> str:
    """Display label matching barcode-inventory / copos-bridge: 'chips' -> 'Chips'."""
    words = [w for w in (stem or "").replace("-", " ").split() if w]
    if not words:
        return "Default"
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def _clean_text(value) -> str:
    s = "" if value is None else str(value)
    s = s.replace("\u00a0", " ").replace("\u200b", "")
    s = unicodedata.normalize("NFKC", s)
    s = re.sub(r"[\t\r\n]+", " ", s)
    return re.sub(r"\s{2,}", " ", s).strip()


def _to_float(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace("$", "").replace(",", "")
    if s in ("", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _category_code_for(name: str, taken: set[str], maxlen: int = 8) -> str:
    s = _clean_text(name).upper()
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    words = [w for w in re.split(r"[^A-Z0-9]+", s) if w and w not in {"AND", "THE", "OF", "A"}]
    if not words:
        base = "CAT"
    elif len(words) == 1:
        base = words[0][:maxlen]
    else:
        base = "".join(words)[:maxlen]
    base = base[:maxlen] or "CAT"
    code = base
    n = 2
    while code in taken:
        suffix = str(n)
        code = base[: maxlen - len(suffix)] + suffix
        n += 1
    return code


def _category_description(name: str, maxlen: int = 30) -> str:
    s = _clean_text(name)
    if s and s == s.upper() and any(c.isalpha() for c in s):
        s = s.title()
    return s[:maxlen].strip()


def _brand_code(brand: str) -> str:
    s = _clean_text(brand).upper()
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Z0-9]", "", s)[:6]


_RW_HINTS = ("produce", "bulk", "meat", "seafood", "deli", "bakery", "floral")


def _guess_random_weight(category: str) -> bool:
    c = _clean_text(category).lower()
    return any(h in c for h in _RW_HINTS)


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
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return str(v)


def _is_gtin_digits(s: str) -> bool:
    return bool(s) and s.isdigit() and 8 <= len(s) <= 14


class AppCatalogSource:
    """Read-only CoPOS-style view over barcode-inventory SQLite databases."""

    kind = "app"
    read_only = True
    label = "App database"

    def __init__(self, databases_dir: str | None = None):
        self.databases_dir = os.path.abspath(databases_dir or default_app_db_dir())
        self.path = self.databases_dir
        if not os.path.isdir(self.databases_dir):
            raise FileNotFoundError(
                f"App databases folder not found: {self.databases_dir} "
                f"(pass --app-db DIR or set BARCODE_DB_DIR)")
        self.databases: list[dict] = []
        self.items: list[dict] = []
        self.categories: list[dict] = []
        self._by_code: dict[str, dict] = {}
        self._by_canonical: dict[str, dict] = {}
        self._category_by_name: dict[str, dict] = {}
        self._category_by_code: dict[str, dict] = {}
        self._load()

    # ------------------------------------------------------------------ load
    def _ordered_db_paths(self) -> list[tuple[str, str]]:
        db_files = []
        for name in sorted(os.listdir(self.databases_dir)):
            if name.lower().endswith(".db") and os.path.isfile(os.path.join(self.databases_dir, name)):
                db_files.append(name)
        labels = {_slugify(_display_label(os.path.splitext(n)[0])): n for n in db_files}
        ordered_slugs: list[str] = []
        order_path = os.path.join(self.databases_dir, "order.json")
        if os.path.isfile(order_path):
            try:
                with open(order_path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, list):
                    for label in data:
                        if isinstance(label, str):
                            slug = _slugify(label)
                            if slug in labels and slug not in ordered_slugs:
                                ordered_slugs.append(slug)
            except (OSError, ValueError):
                pass
        for name in db_files:
            slug = _slugify(_display_label(os.path.splitext(name)[0]))
            if slug not in ordered_slugs:
                ordered_slugs.append(slug)
        return [(slug, labels[slug]) for slug in ordered_slugs if slug in labels]

    def _load(self) -> None:
        self.databases = []
        raw_rows: list[dict] = []
        for slug, filename in self._ordered_db_paths():
            path = os.path.join(self.databases_dir, filename)
            label = _display_label(os.path.splitext(filename)[0])
            try:
                uri = "file:" + urllib.parse.quote(path) + "?mode=ro"
                conn = sqlite3.connect(uri, uri=True)
                conn.row_factory = sqlite3.Row
                try:
                    tables = {r[0] for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                    if "products" not in tables:
                        self.databases.append({"label": label, "file": path, "error": "no products table", "count": 0})
                        continue
                    cols = {r[1] for r in conn.execute("PRAGMA table_info(products)").fetchall()}
                    wanted = ("upc", "title", "brand", "manufacturer", "description", "category",
                              "size", "lowest_price", "highest_price", "quantity_on_hand",
                              "lookup_status", "created_at", "updated_at")
                    if "upc" not in cols:
                        self.databases.append({"label": label, "file": path, "error": "no upc column", "count": 0})
                        continue
                    cur = conn.execute("SELECT * FROM products")
                    count = 0
                    for row in cur.fetchall():
                        d = {k: _clean_text(row[k]) if isinstance(row[k], (str, type(None))) else row[k]
                             for k in row.keys()}
                        upc = _clean_text(d.get("upc", ""))
                        if not upc:
                            continue
                        d["upc"] = upc
                        vendor = _clean_text(d.get("vendor") or d.get("manufacturer") or "")
                        d["manufacturer"] = vendor
                        d["vendor"] = vendor
                        d["source_db"] = label
                        d["source_slug"] = slug
                        raw_rows.append(d)
                        count += 1
                finally:
                    conn.close()
                self.databases.append({"label": label, "file": path, "count": count})
            except sqlite3.Error as exc:
                self.databases.append({"label": label, "file": path, "error": str(exc), "count": 0})
        self.raw_product_count = len(raw_rows)

        # Categories derived from distinct local category names (deterministic
        # code assignment, unique <= 8 chars, descriptions <= 30 chars).
        cat_names = sorted({_clean_text(r.get("category", "")) for r in raw_rows if _clean_text(r.get("category", ""))})
        taken: set[str] = set()
        self.categories = []
        self._category_by_name = {}
        self._category_by_code = {}
        for i, name in enumerate(cat_names, 1):
            code = _category_code_for(name, taken)
            taken.add(code.upper())
            rec = {
                "code": code,
                "description": _category_description(name),
                "food_item": "Y",
                "random_weight": "Y" if _guess_random_weight(name) else "N",
                "margin": 33.0,
                "category_int": i,
                "updated_at": "",
                "source_name": name,
            }
            self.categories.append(rec)
            self._category_by_name[name] = rec
            self._category_by_code[code] = rec

        # Deduplicate products per canonical GTIN/PLU/code (choose the row with
        # stock > 0, then with a usable price, then with a title, then first in
        # database order — matching the bridge export preference).
        groups: dict[str, list[dict]] = {}
        order: list[str] = []
        for r in raw_rows:
            key = canonical_code(r["upc"]) or ("RAW:" + r["upc"].upper())
            r["_canonical_key"] = key
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(r)

        def price_of(r: dict):
            srp = _to_float(r.get("srp"))
            if srp is not None and srp > 0:
                return round(srp, 2)
            lp = _to_float(r.get("lowest_price"))
            hp = _to_float(r.get("highest_price"))
            if lp is not None and lp > 0:
                return round(lp, 2)
            if hp is not None and hp > 0:
                return round(hp, 2)
            return None

        def cost_of(r: dict):
            cost = _to_float(r.get("cost"))
            if cost is not None and cost >= 0:
                return round(cost, 2)
            return None

        chosen: list[tuple[dict, int]] = []
        for key in order:
            group = groups[key]
            best_idx = None
            best_score = None
            for idx, r in enumerate(group):
                score = (price_of(r) is not None, bool(_clean_text(r.get("title") or r.get("description"))),
                         r.get("source_db") == group[0].get("source_db"))
                qty = _to_float(r.get("quantity_on_hand")) or 0.0
                score = (qty > 0,) + score + (-idx,)
                if best_score is None or score > best_score:
                    best_score, best_idx = score, idx
            chosen.append((group[best_idx], len(group)))
        chosen.sort(key=lambda pair: _clean_text(pair[0]["upc"]).upper())

        self.items = []
        self._by_code = {}
        self._by_canonical = {}
        for idx, (r, group_size) in enumerate(chosen):
            cat_name = _clean_text(r.get("category", ""))
            cat_rec = self._category_by_name.get(cat_name)
            cat_code = cat_rec["code"] if cat_rec else ""
            rw = cat_rec["random_weight"] if cat_rec else "N"
            title = _clean_text(r.get("title") or r.get("description") or r.get("brand") or r.get("upc"))
            brand_raw = _clean_text(r.get("brand", ""))
            price = price_of(r)
            qty = _to_float(r.get("quantity_on_hand"))
            created = parse_date_iso(_clean_text(r.get("created_at", ""))[:10]) or ""
            item = {
                "code": r["upc"],
                "item_int": 1001 + idx,
                "description": title,
                "department": "1",
                "category_code": cat_code,
                "category_display": cat_name,
                "brand_code": _brand_code(brand_raw),
                "brand_display": brand_raw,
                "vendor_code": "",
                "vendor_sku": "",
                "unit_cost": cost_of(r),
                "margin": None,
                "unit_srp": price,
                "case_cost": None,
                "case_retail": None,
                "qty_case": None,
                "break_pack": "",
                "single_item_price": None,
                "member_price": None,
                "pack_size": _clean_text(r.get("size", ""))[:20],
                "item_units": "LBS" if rw == "Y" else "EA",
                "food_item": "Y",
                "random_weight": rw,
                "ebt_eligible": "Y",
                "discountable": "Y",
                "taxable": "N",
                "shelf_tags": "Y",
                "receipt_desc": title.upper()[:30],
                "location": "",
                "hotlist": "N",
                "bottle_deposit": None,
                "tare_weight": None,
                "expiry_days": None,
                "shelf_tag_status": "",
                "basics": "",
                "custom": "",
                "qty_received": None,
                "sale_price": None,
                "sale_cost": None,
                "sale_starts": "",
                "sale_ends": "",
                "sale_with_member_disc": "",
                "sale_members_only": "",
                "flyer_type": "",
                "member_sale_price": None,
                "member_sale_starts": "",
                "member_sale_ends": "",
                "member_sale_with_disc": "",
                "qty_on_hand": float(qty) if qty is not None else 0.0,
                "reorder_level": None,
                "ideal_level": None,
                "out_of_stock": "",
                "age_minimum": "N",
                "active": "Y",
                "date_added": created,
                "date_last_sold": "",
                "sales_6mo": None,
                "alt_code": "",
                "signage_text": "",
                "old_code": "",
                "allergen_string": "",
                "source_db": r["source_db"],
                "source_duplicates": group_size,
                "lookup_status": r.get("lookup_status", "") or "found",
                "lookup_sources": "barcode-inventory",
            }
            for k in ("keyword1", "keyword2", "keyword3", "keyword4", "keyword5", "keyword6", "keyword7"):
                item[k] = ""
            self.items.append(item)
            self._by_code[item["code"]] = item
            self._by_canonical.setdefault(r["_canonical_key"], item)
        self.categories.sort(key=lambda c: c["code"])

    def reload(self) -> None:
        self._load()

    # --------------------------------------------------------------- queries
    def item_count(self) -> int:
        return len(self.items)

    def category_count(self) -> int:
        return len(self.categories)

    def ready(self) -> bool:  # read-only marker: write operations are refused
        return False

    def list_items(self, search: str = "", limit: int | None = None) -> list[dict]:
        s = (search or "").strip().lower()
        if not s:
            rows = list(self.items)
        else:
            def hit(r):
                hay = " ".join(str(r.get(k, "") or "") for k in
                               ("code", "description", "brand_code", "brand_display",
                                "category_code", "category_display", "source_db"))
                return s in hay.lower()
            rows = [r for r in self.items if hit(r)]
        if limit is not None:
            return rows[:int(limit)]
        return rows

    def get_item(self, code: str) -> dict | None:
        return self._by_code.get((code or "").strip())

    def find_item(self, raw_code: str, include_inactive: bool = False) -> dict | None:
        code = (raw_code or "").strip()
        if not code:
            return None
        exact = self._by_code.get(code)
        if exact is not None:
            return exact
        key = canonical_code(code)
        if key in self._by_canonical:
            return self._by_canonical[key]
        if key.startswith("PLU:"):
            base = code.lstrip(".") if code.startswith(".") else code
            for cand in (base, "." + base, base.zfill(4)):
                if cand in self._by_code:
                    return self._by_code[cand]
                if canonical_code(cand) in self._by_canonical:
                    return self._by_canonical[canonical_code(cand)]
        return None

    def list_categories(self) -> list[dict]:
        return list(self.categories)

    def category_int(self, code: str) -> int:
        rec = self._category_by_code.get((code or "").strip())
        if rec is None:
            rec = self._category_by_code.get((code or "").strip().upper())
        return int(rec["category_int"]) if rec else 0

    def counts_summary(self, month: str | None = None) -> dict:
        units = sum(float(i.get("qty_on_hand") or 0.0) for i in self.items)
        return {"rows": len(self.items), "units": units}

    def sales_summary(self, sale_date: str | None = None) -> dict:
        return {"sales_count": 0, "return_count": 0, "sales_total": 0.0,
                "returns_total": 0.0, "sales_tax": 0.0, "items_sold": 0}

    def sales_since(self, cutoff_iso: str, item_code: str | None = None):
        return 0.0, ""

    def latest_sale_date(self) -> str:
        return today_iso()

    def get_meta(self, key: str, default: str = "") -> str:
        return {"store_name": "App Database", "tax_rate": "7.0",
                "member_discount_rate": "10.0"}.get(key, default)

    def active_sale_price(self, item, on_date: str):
        price = item.get("unit_srp") if isinstance(item, dict) else None
        return (float(price) if price is not None else None, False)

    def list_locations(self) -> list[dict]:
        return []

    def summary_line(self) -> str:
        ds = [d for d in self.databases if not d.get("error")]
        return (f"{len(self.items)} items from {len(ds)} database(s) "
                f"({self.raw_product_count} rows, {len(self.categories)} categories, read-only)")

    # --------------------------------------------------------------- reports (read-only view)
    def _no_sales_text(self, title: str) -> str:
        return (f"APP DATABASE (READ-ONLY) — {title}\n"
                "No sales transactions are stored in the barcode-inventory databases.\n"
                "Switch to CoPOS database mode to report on sales.\n")

    def sales_recap_text(self, date_from=None, date_to=None) -> str:
        return self._no_sales_text("Sales Recap")

    def department_sales_text(self, date_from=None, date_to=None) -> str:
        return self._no_sales_text("Department Sales")

    def returns_report_text(self, date_from=None, date_to=None) -> str:
        return self._no_sales_text("Returns")

    def top_items_report_text(self, limit=15, date_from=None, date_to=None) -> str:
        return self._no_sales_text("Top Items")

    def inventory_valuation_text(self) -> str:
        units = val_retail = 0.0
        missing_cost = missing_price = 0
        lines = ["APP DATABASE VIEW (READ-ONLY)",
                 "INVENTORY VALUATION / STATUS", "",
                 f"{'Code':<15} {'Description':<32} {'QOH':>8} {'SRP':>8} {'Retail':>9} {'DB':<12}"]
        for it in self.items:
            qty = float(it.get("qty_on_hand") or 0)
            srp = it.get("unit_srp")
            units += qty
            if srp not in (None, ""):
                val_retail += qty * float(srp)
            else:
                missing_price += 1
            missing_cost += 1
            srp_s = f"{float(srp):8.2f}" if srp not in (None, "") else f"{'-':>8}"
            lines.append(f"{it['code']:<15} {(it['description'] or '')[:32]:<32} {qty:>8g} "
                         f"{srp_s} {qty * float(srp or 0):>9.2f} {(it.get('source_db') or '')[:12]:<12}")
        lines += ["-" * 78,
                  f"Items: {len(self.items)}   Units on hand: {units:g}",
                  f"Retail value: ${val_retail:.2f}",
                  f"Items without cost (app databases have no cost column): {missing_cost}",
                  f"Items without price: {missing_price}"]
        return "\n".join(lines) + "\n"

    def items_missing_cost_text(self) -> str:
        return ("APP DATABASE VIEW (READ-ONLY)\n"
                "The barcode-inventory databases have no cost column, so every app item\n"
                "appears without a cost. Switch to CoPOS database mode for cost data.\n")

    def items_on_sale_text(self, on_date=None) -> str:
        return ("APP DATABASE VIEW (READ-ONLY)\n"
                "The barcode-inventory databases have no sale price/date columns.\n")

    def backup_database(self, target_path: str) -> str:
        self._readonly()

    # ---------------------------------------------------------------- exports
    def _item_row_for_export(self, it: dict) -> dict:
        row = {k: "" for k in codec.ITEM_KEYS}
        row.update({
            "code": it["code"],
            "description": it["description"],
            "department": it.get("department") or "1",
            "category_code": it.get("category_code") or "",
            "brand_code": it.get("brand_code") or "",
            "vendor_code": "",
            "unit_cost": "",
            "margin": "",
            "unit_srp": _fmt_money(it.get("unit_srp")),
            "pack_size": it.get("pack_size") or "",
            "item_units": it.get("item_units") or "EA",
            "food_item": it.get("food_item") or "Y",
            "random_weight": it.get("random_weight") or "N",
            "ebt_eligible": it.get("ebt_eligible") or "Y",
            "discountable": it.get("discountable") or "Y",
            "taxable": it.get("taxable") or "N",
            "shelf_tags": it.get("shelf_tags") or "Y",
            "receipt_desc": it.get("receipt_desc") or "",
            "qty_on_hand": _fmt_num(it.get("qty_on_hand")),
            "active": it.get("active") or "Y",
            "date_added": us_date(it.get("date_added") or ""),
            "item_int": str(it.get("item_int") or ""),
        })
        words = [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9'&.\-]+", it.get("description") or "")
                 if len(w) >= 3]
        for i, w in enumerate(words[:3], 1):
            row[f"keyword{i}"] = w.lower()
        return row

    def export_items_text(self) -> str:
        rows = [self._item_row_for_export(i) for i in self.items]
        return codec.write_table_text(codec.ITEM_COLUMNS, rows, preamble=codec.item_preamble())

    def export_categories_text(self) -> str:
        rows = [{
            "code": c["code"], "description": c["description"],
            "food_item": c.get("food_item", "Y"), "random_weight": c.get("random_weight", "N"),
            "margin": _fmt_num(c.get("margin")),
        } for c in self.categories]
        return codec.write_table_text(codec.CATEGORY_COLUMNS, rows, preamble=codec.category_preamble())

    def export_pricing_text(self) -> str:
        rows = []
        for it in self.items:
            if it.get("unit_srp") is None:
                continue
            rows.append({
                "code": it["code"], "description": it["description"],
                "unit_cost": "", "unit_srp": _fmt_money(it.get("unit_srp")),
                "qty_case": "", "case_cost": "", "case_retail": "",
            })
        return codec.write_table_text(codec.PRICING_COLUMNS, rows, preamble=codec.pricing_preamble())

    def export_movement_text(self, today: str | None = None) -> str:
        rows = []
        for it in self.items:
            rows.append({
                "code": it["code"], "description": it["description"],
                "department": it.get("department") or "",
                "category": it.get("category_code") or "",
                "brand": it.get("brand_code") or "", "vendor": "",
                "cost": "", "srp": _fmt_money(it.get("unit_srp")),
                "cogs": "", "gross_profit": "", "achieved_margin": "",
                "applied_margin": "", "date_added": us_date(it.get("date_added") or ""),
                "date_last_sold": "", "sold_6mo": "0", "sold_3mo": "0", "sold_30d": "0",
                "inactive": "",
            })
        return codec.write_table_text(codec.MOVEMENT_COLUMNS, rows, header=True)

    def export_counts_text(self, month: str | None = None, snapshot: bool = True) -> str:
        rows = []
        for it in self.items:
            rows.append({
                "code": it["code"], "quantity": _fmt_num(it.get("qty_on_hand")),
                "break_pack": "", "description": it["description"],
                "brand": it.get("brand_code") or "", "location": "",
                "department": it.get("department") or "",
                "category": it.get("category_code") or "",
            })
        return codec.write_table_text(codec.COUNT_COLUMNS, rows, header=True)

    def export_tlog_text(self, sale_date: str | None = None) -> str:
        raise SourceUnavailable(
            "Transaction log export is not available in App database mode "
            "(the app databases have no sales transactions).")

    # ---------------------------------------------------------- write guards
    def _readonly(self):
        raise SourceUnavailable(
            "App database mode is read-only — switch to CoPOS database mode for this action.")

    def register_sale(self, *a, **k): self._readonly()
    def register_return(self, *a, **k): self._readonly()
    def import_file(self, *a, **k): self._readonly()
    def import_items_text(self, *a, **k): self._readonly()
    def import_categories_text(self, *a, **k): self._readonly()
    def import_pricing_text(self, *a, **k): self._readonly()
    def import_sale_file_text(self, *a, **k): self._readonly()
    def import_counts_text(self, *a, **k): self._readonly()
    def import_locations_text(self, *a, **k): self._readonly()
    def reset(self, *a, **k): self._readonly()
    def seed_dirty_demo(self, *a, **k): self._readonly()
    def save_item(self, *a, **k): self._readonly()
    def delete_item(self, *a, **k): self._readonly()
    def merge_items(self, *a, **k): self._readonly()
    def save_category(self, *a, **k): self._readonly()
    def delete_category(self, *a, **k): self._readonly()
    def merge_categories(self, *a, **k): self._readonly()
    def record_count(self, *a, **k): self._readonly()
    def update_item_fields(self, *a, **k): self._readonly()
    def set_meta(self, *a, **k): self._readonly()
    def replace_item_text(self, *a, **k): self._readonly()

    def close(self) -> None:
        pass
