"""Offline (Qt offscreen) tests for the PySide6 CoPOS Bridge port.

Run from the pyside6-conversion repo root:

    QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover \
        -s apps/copos_bridge/tests -v

Everything uses temporary directories and synthetic SQLite databases / CoPOS
files (never the real store data in the upstream repos).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from xml.sax.saxutils import escape as xml_escape

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

APP_DIR = Path(__file__).resolve().parent.parent          # copos_bridge_qt
REPO_ROOT = APP_DIR.parent                                # copos-bridge repo root
for _p in (str(APP_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtWidgets import QApplication, QFileDialog, QPushButton  # noqa: E402

from suiteqt.theme import apply_theme  # noqa: E402

import qt_logic as ql  # noqa: E402
import app as app_module  # noqa: E402
from app import BridgeApp  # noqa: E402
from qt_dialogs import BackupsDialog, MappingDialog  # noqa: E402
from qt_models import AMEND_PLAN_COLUMNS, IMPORT_PLAN_COLUMNS, MAPPING_COLUMNS  # noqa: E402

QT = QApplication.instance() or QApplication([])
apply_theme(QT)


# ---------------------------------------------------------------------------
# Synthetic fixtures (symbolic, valid-GTIN fake products)

def invalid_gtin(prefix: str) -> str:
    body = "".join(c for c in prefix if c.isdigit())[:11].ljust(11, "0")
    good = ql.nz.gtin_check_digit(body)
    return body + str((int(good) + 1) % 10)


A_CODE = ql.nz.make_gtin("012000161")
B_CODE = ql.nz.make_gtin("400123456")
D_CODE = ql.nz.make_gtin("012000162")
G_CODE = ql.nz.make_gtin("012000163")
N_CODE = ql.nz.make_gtin("500000100")
E_CODE = invalid_gtin("12345678901")

PRODUCTS_DDL = """CREATE TABLE products (
    upc TEXT PRIMARY KEY,
    title TEXT DEFAULT '', brand TEXT DEFAULT '', vendor TEXT DEFAULT '',
    manufacturer TEXT DEFAULT '', description TEXT DEFAULT '',
    category TEXT DEFAULT '', gpc_category TEXT DEFAULT '', size TEXT DEFAULT '',
    image_url TEXT DEFAULT '', srp REAL, cost REAL,
    shelf_stock INTEGER DEFAULT 0, back_stock INTEGER DEFAULT 0,
    allergens TEXT DEFAULT '', ingredients TEXT DEFAULT '', nutriments TEXT DEFAULT '',
    lookup_status TEXT DEFAULT 'not_found', lookup_sources TEXT DEFAULT '',
    quantity_on_hand INTEGER DEFAULT 0, last_scanned_at TEXT DEFAULT '',
    created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '',
    rev INTEGER DEFAULT 0, created_by TEXT DEFAULT '', updated_by TEXT DEFAULT '')"""

PRODUCT_COLS = [
    "upc", "title", "brand", "vendor", "manufacturer", "description", "category",
    "size", "srp", "cost", "shelf_stock", "back_stock", "quantity_on_hand",
    "lookup_status", "lookup_sources", "created_at", "updated_at",
]


def make_products_db(path: str, rows: list[dict]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(PRODUCTS_DDL)
    for row in rows:
        data = {
            "title": "", "brand": "", "vendor": "", "manufacturer": "", "description": "",
            "category": "", "size": "", "srp": None, "cost": None,
            "shelf_stock": 0, "back_stock": 0, "quantity_on_hand": 0,
            "lookup_status": "found", "lookup_sources": "test",
            "created_at": "2026-12-15T10:00:00+00:00",
            "updated_at": "2026-12-15T10:00:00+00:00",
        }
        data.update(row)
        qty = int(data.get("quantity_on_hand") or 0)
        data["shelf_stock"] = int(data.get("shelf_stock") or 0)
        data["back_stock"] = int(data.get("back_stock") or 0)
        data["quantity_on_hand"] = qty
        data["manufacturer"] = data.get("vendor") or ""
        conn.execute(
            f"INSERT INTO products({', '.join(PRODUCT_COLS)}) "
            f"VALUES({', '.join('?' * len(PRODUCT_COLS))})",
            [data[col] for col in PRODUCT_COLS])
    conn.commit()
    conn.close()


def build_local_fixture(bdir: str) -> None:
    """Two synthetic barcode-inventory databases with the current schema."""
    make_products_db(os.path.join(bdir, "chips.db"), [
        {"upc": A_CODE, "title": "Coca-Cola 12 Pack Cans 12 oz", "brand": "",
         "vendor": "", "category": "Beverages", "size": "12 oz",
         "srp": 7.99, "cost": 5.35, "quantity_on_hand": 24,
         "shelf_stock": 24, "back_stock": 0},
        {"upc": B_CODE, "title": "Late July Sea Salt Tortilla Chips 8 oz",
         "brand": "Late July", "vendor": "", "category": "Chips & Crisps",
         "size": "8 oz", "srp": 5.29, "cost": None, "quantity_on_hand": 12},
        {"upc": ".1001", "title": "Organic Rolled Oats", "brand": "",
         "vendor": "", "category": "Bulk Foods", "size": "1 lb",
         "srp": None, "cost": None, "quantity_on_hand": 30},
        {"upc": D_CODE, "title": "Duplicate Chips", "brand": "Dup",
         "vendor": "", "category": "Chips & Crisps", "size": "5 oz",
         "srp": 4.49, "cost": 2.10, "quantity_on_hand": 0},
        {"upc": E_CODE, "title": "Weird Check Digit Item", "brand": "Odd",
         "vendor": "", "category": "General", "size": "",
         "srp": 2.50, "cost": 1.10, "quantity_on_hand": 1},
        {"upc": "LOCAL-001", "title": "Store Salsa", "brand": "Store",
         "vendor": "House", "category": "Deli", "size": "16 oz",
         "srp": 5.99, "cost": 3.00, "quantity_on_hand": 4},
        {"upc": G_CODE,
         "title": "A Very Long Product Title That Goes Beyond Forty Characters For Sure",
         "brand": "", "vendor": "", "category": "General", "size": "",
         "srp": None, "cost": None, "quantity_on_hand": 0},
    ])
    make_products_db(os.path.join(bdir, "dairy.db"), [
        {"upc": D_CODE, "title": "Duplicate Chips", "brand": "Dup",
         "vendor": "", "category": "Chips & Crisps", "size": "5 oz",
         "srp": 4.49, "cost": 2.10, "quantity_on_hand": 5},
    ])


def seed_mapping(path: str) -> None:
    mapping = ql.tr.MappingConfig(path)
    mapping.data["categories"] = {
        "Beverages": {"code": "BEV", "description": "Beverages", "department": "1",
                      "food": "Y", "random_weight": "N", "margin": 33.0},
        "Chips & Crisps": {"code": "CHIP", "description": "Chips & Crisps", "department": "1",
                           "food": "Y", "random_weight": "N", "margin": 33.0},
        "Bulk Foods": {"code": "BULK", "description": "Bulk Foods", "department": "1",
                       "food": "Y", "random_weight": "Y", "margin": 35.0},
        "General": {"code": "GEN", "description": "General", "department": "1",
                    "food": "Y", "random_weight": "N", "margin": 33.0},
        "Deli": {"code": "DELI", "description": "Deli", "department": "1",
                 "food": "Y", "random_weight": "Y", "margin": 33.0},
        "Grocery": {"code": "GROC", "description": "Grocery", "department": "1",
                    "food": "Y", "random_weight": "N", "margin": 33.0},
    }
    mapping.save()


def copos_row(**over) -> dict:
    row = {k: "" for k in ql.fmt.ITEM_KEYS}
    row.update({
        "code": "", "description": "", "department": "1", "category_code": "",
        "brand_code": "", "vendor_code": "UNFI", "unit_cost": "", "margin": "",
        "unit_srp": "", "pack_size": "", "item_units": "EA", "food_item": "Y",
        "random_weight": "N", "ebt_eligible": "Y", "discountable": "Y",
        "taxable": "N", "shelf_tags": "Y", "receipt_desc": "", "qty_on_hand": "0",
        "active": "Y", "date_added": "12/16/2026",
    })
    row.update(over)
    return row


def build_dirty_items_file(path: str) -> None:
    rows = [
        copos_row(code="0" + A_CODE, description="Coca-Cola 12 Pack Cans 12 oz",
                  category_code="", brand_code="KOCO", unit_srp="$8.49",
                  unit_cost="$5.00", margin="40", pack_size="12 oz",
                  qty_on_hand="5", active="y", taxable="n", date_added="12/16/2026"),
        copos_row(code=B_CODE, description="Late July Tortilla Chips (CoPOS)",
                  category_code="", brand_code="LATEJ", unit_srp="5.29",
                  unit_cost="2.20", margin="58", pack_size="8 oz", qty_on_hand="40",
                  active="Y"),
        copos_row(code="999000111222", alt_code=".1001",
                  description="Organic Rolled Oats", category_code="",
                  brand_code="", unit_srp="1.49", unit_cost="0.62",
                  pack_size="1 lb", qty_on_hand="30", active="Y"),
        copos_row(code=".1002", description="Local Honey 1lb Jar",
                  category_code="GROC", brand_code="LOCALH", unit_srp="8.99",
                  unit_cost="5.00", margin="44", pack_size="1 lb",
                  qty_on_hand="4", active="Y"),
        copos_row(code=N_CODE, description="Duplicate New A", category_code="GROC",
                  brand_code="DUP", unit_srp="3.99", unit_cost="2.00",
                  qty_on_hand="2", active="Y", item_int="5002"),
        copos_row(code="0" + N_CODE, description="Duplicate New B",
                  category_code="GROC", brand_code="DUP", unit_srp="4.99",
                  unit_cost="2.50", qty_on_hand="1", active="Y", item_int="5001"),
        copos_row(code="LOCAL-777", description="Deli Special",
                  category_code="DELI", brand_code="STORE", unit_srp="6.50",
                  unit_cost="4.00", qty_on_hand="-1", active="Y"),
        copos_row(code="", description="No Code Row", unit_srp="1.00"),
    ]
    rows = [r for r in rows if r["code"]]
    ql.fmt.write_table_file(path, ql.fmt.ITEM_COLUMNS, rows,
                            preamble=ql.fmt.item_preamble())


def write_xlsx_workbook(path: str, rows: list[list], sheet_name: str = "Items") -> None:
    """Write a minimal valid CoPOS-style .xlsx workbook with stdlib only.

    Uses ``zipfile`` + inline-string XML cells (no openpyxl).  Rows are a list
    of cell lists; the sheet has an explicit workbook relationship so the
    upstream ``copos_xlsx`` reader sees the real ``sheet_name``.
    """
    def col_letter(index: int) -> str:
        out = ""
        index += 1
        while index:
            index, rem = divmod(index - 1, 26)
            out = chr(65 + rem) + out
        return out

    xml_rows: list[str] = []
    for r_idx, row in enumerate(rows, 1):
        cells: list[str] = []
        for c_idx, value in enumerate(row):
            if value is None or str(value) == "":
                continue
            cells.append(
                f'<c r="{col_letter(c_idx)}{r_idx}" t="inlineStr"><is><t>'
                f'{xml_escape(str(value))}</t></is></c>')
        xml_rows.append(f'<row r="{r_idx}">' + "".join(cells) + "</row>")
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(xml_rows)}</sheetData></worksheet>'
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{xml_escape(sheet_name)}" sheetId="1" r:id="rId1"/>'
        '</sheets></workbook>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", rels)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)


def make_copos_items_db(path: str, rows: list[dict]) -> None:
    """Minimal CoPOS simulator-style ``items`` table (Amend tab target)."""
    numeric = {"unit_cost", "margin", "unit_srp", "case_cost", "case_retail", "qty_case",
               "single_item_price", "member_price", "sale_price", "sale_cost",
               "member_sale_price", "qty_on_hand", "reorder_level", "ideal_level",
               "sales_6mo"}
    ddl: list[str] = ["code TEXT PRIMARY KEY"]
    seen = {"code"}
    for field in ql.AMEND.ALL_AMEND_FIELDS:
        if field in seen:
            continue
        seen.add(field)
        ddl.append(f"{field} REAL" if field in numeric else f"{field} TEXT DEFAULT ''")
    for name, extra in (("item_int", "item_int INTEGER"),
                        ("created_at", "created_at TEXT DEFAULT ''"),
                        ("updated_at", "updated_at TEXT DEFAULT ''"),
                        ("rev", "rev INTEGER DEFAULT 0")):
        if name not in seen:
            seen.add(name)
            ddl.append(extra)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE items (" + ", ".join(ddl) + ")")
    for row in rows:
        keys = [k for k in row if k in seen]
        conn.execute(f"INSERT INTO items({', '.join(keys)}) "
                     f"VALUES({','.join('?' * len(keys))})",
                     [row[k] for k in keys])
    conn.commit()
    conn.close()


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


def read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def db_rows(path: str, columns: list[str] | None = None) -> list[dict]:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM products ORDER BY upc").fetchall()]
    finally:
        conn.close()
    if columns:
        return [{c: r.get(c) for c in columns} for r in rows]
    return rows


def item_row(db_path: str, code: str) -> dict:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM items WHERE code=?", (code,)).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Base fixture
# ---------------------------------------------------------------------------
class BridgeFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-qt-")
        self.bdir = os.path.join(self.tmp, "databases")
        build_local_fixture(self.bdir)
        self.mapping_path = os.path.join(self.tmp, "mapping.json")
        seed_mapping(self.mapping_path)
        self.store_path = os.path.join(self.tmp, "bridge.db")
        self.copos_db = os.path.join(self.tmp, "copos.db")
        self.data_dir = os.path.join(self.tmp, "data")
        self.win = None
        self.calls = []
        self.export_dir = os.path.join(self.tmp, "copos-out")

    def tearDown(self):
        if self.win is not None:
            try:
                if getattr(self.win, "backups_dialog", None) is not None:
                    self.win.backups_dialog.close()
            except RuntimeError:
                pass
            try:
                self.win.close()
                self.win.deleteLater()
            except RuntimeError:
                pass
            QT.processEvents()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def new_app(self, **overrides) -> BridgeApp:
        if self.win is not None:
            self.win.close()
            self.win.deleteLater()
            QT.processEvents()
        kwargs = {
            "barcode_dir": self.bdir,
            "mapping_path": self.mapping_path,
            "store_path": self.store_path,
            "copos_db": self.copos_db,
            "data_dir": self.data_dir,
        }
        kwargs.update(overrides)
        app = BridgeApp(**kwargs)
        app.yes_answer = True
        app.show_info = lambda title, text: self.calls.append(("info", title, text))
        app.show_warning = lambda title, text: self.calls.append(("warning", title, text))
        app.show_error = lambda title, text: self.calls.append(("error", title, text))
        app.ask_yes_no = lambda title, text: (
            self.calls.append(("yesno", title, text)), bool(app.yes_answer))[1]
        self.win = app
        QT.processEvents()
        return app

    def log_text(self) -> str:
        return self.win.activity.text()

    # shared synthetic CoPOS / amend fixtures --------------------------
    def write_dirty_items(self) -> str:
        path = os.path.join(self.tmp, "ITEMS001.TXT")
        build_dirty_items_file(path)
        return path

    def write_counts(self) -> str:
        path = os.path.join(self.tmp, "IN202612.TXT")
        ql.fmt.write_table_file(path, ql.fmt.COUNT_COLUMNS, [
            {"code": A_CODE, "quantity": "20", "break_pack": "", "description": "Cola",
             "brand": "KO", "location": "1a.1", "department": "1", "category": "BEV"},
            {"code": B_CODE, "quantity": "12", "break_pack": "", "description": "Chips",
             "brand": "Late July", "location": "2b.1", "department": "1", "category": "CHIP"},
            {"code": "999000999999", "quantity": "3", "break_pack": "", "description": "Ghost"},
        ])
        return path

    def make_amend_target(self) -> str:
        make_copos_items_db(self.copos_db, [
            {"code": "012000161001", "description": "Cheerios", "vendor_code": "OLD",
             "unit_cost": 3.25, "unit_srp": 5.99, "qty_on_hand": 10, "active": "Y",
             "taxable": "Y2", "item_int": 101, "rev": 3, "sales_6mo": 42,
             "date_last_sold": "2026-12-01"},
            {"code": "036000291452", "description": "Milk", "unit_cost": 2.5,
             "unit_srp": 4.99, "qty_on_hand": 5, "active": "Y", "item_int": 102,
             "rev": 2},
        ])
        return self.copos_db

    def write_pricing_file(self, name="IPTMP001.TXT", **overrides) -> str:
        row = {"code": "012000161001", "description": "Cheerios", "unit_cost": "3.50",
               "unit_srp": "6.49", "qty_case": "12", "case_cost": "", "case_retail": ""}
        row.update(overrides)
        path = os.path.join(self.tmp, name)
        ql.fmt.write_table_file(path, ql.fmt.PRICING_COLUMNS, [row])
        return path

    def write_movement_file(self) -> str:
        path = os.path.join(self.tmp, "MOVEMENT.TXT")
        ql.fmt.write_table_file(path, ql.fmt.MOVEMENT_COLUMNS, [{
            "code": "012000161001", "description": "Cheerios", "department": "1",
            "category": "", "brand": "", "vendor": "", "cost": "9.99", "srp": "99.99",
            "cogs": "", "gross_profit": "", "achieved_margin": "", "applied_margin": "",
            "date_added": "12/16/2026", "date_last_sold": "12/20/2026", "sold_6mo": "99",
            "sold_3mo": "", "sold_30d": "", "inactive": ""}])
        return path

    def write_sale_file(self) -> str:
        path = os.path.join(self.tmp, "SA121926.TXT")
        ql.fmt.write_table_file(path, ql.fmt.SALE_FILE_COLUMNS, [{
            "code": "012000161001", "vendor_sku": "", "description": "Cheerios",
            "qty_case": "12", "starts_on": "12/19/2026", "ends_on": "12/25/2026",
            "sale_cost": "2.00", "sale_unit": "EA", "sale_price": "4.49"}])
        return path


# ---------------------------------------------------------------------------
# UI smoke + export tab
# ---------------------------------------------------------------------------
class ExportTabTests(BridgeFixture):
    def test_window_smoke_tabs_and_controls(self):
        app = self.new_app()
        self.assertIn("CoPOS Bridge", app.windowTitle())
        self.assertEqual(app.tabs.count(), 13)
        labels = [app.tabs.tabText(i) for i in range(app.tabs.count())]
        self.assertTrue(any("Export" in t for t in labels))
        self.assertTrue(any("Import" in t for t in labels))
        self.assertTrue(any("Daily Close" in t for t in labels))
        self.assertTrue(any("Sell-By Risk" in t for t in labels))
        self.assertTrue(any("Counts" in t for t in labels))
        self.assertTrue(any("Price Sync" in t for t in labels))
        self.assertTrue(any("Work Inbox" in t for t in labels))
        self.assertTrue(any("Ops Ledger" in t for t in labels))
        self.assertTrue(any("Scenario Lab" in t for t in labels))
        self.assertTrue(any("Replenish" in t for t in labels))
        self.assertTrue(any("Analytics" in t for t in labels))
        self.assertTrue(any("Registry" in t for t in labels))
        self.assertTrue(any("Amend CoPOS DB" in t for t in labels))
        # export controls
        tab = app.export_tab
        self.assertEqual(tab.barcode_edit.text(), self.bdir)
        self.assertEqual(tab.mapping_edit.text(), self.mapping_path)
        self.assertEqual(set(tab.scope_boxes.boxes), {"chips", "dairy"})
        self.assertEqual(tab.scope_boxes.boxes["chips"].text(), "Chips (7)")
        self.assertEqual(tab.scope_boxes.boxes["dairy"].text(), "Dairy (1)")
        self.assertEqual(tab.map_model.columnCount(), len(MAPPING_COLUMNS))
        self.assertEqual(tab.map_model.rowCount(), 6)          # seeded categories
        self.assertEqual(tab.preview_model.columnCount(), 9)
        self.assertEqual(tab.preview_model.rowCount(), 7)
        self.assertFalse(tab.zip_btn.isEnabled())
        self.assertIn("7 CoPOS items", tab.summary_label.text())
        # import controls
        itab = app.import_tab
        self.assertEqual(list(itab.field_checks), list(ql.tr.ALL_IMPORT_FIELDS))
        self.assertEqual(itab.import_model.columnCount(), len(IMPORT_PLAN_COLUMNS))
        self.assertEqual(itab.counts_comparison, None)
        # amend controls
        atab = app.amend_tab
        self.assertEqual(set(atab.group_checks), {"product", "pricing", "movement", "stock"})
        self.assertTrue(atab.group_checks["product"].isChecked())
        self.assertFalse(atab.group_checks["stock"].isChecked())
        self.assertFalse(atab.allow_new_cb.isChecked())
        self.assertFalse(atab.apply_btn.isEnabled())
        self.assertEqual(atab.amend_model.columnCount(), len(AMEND_PLAN_COLUMNS))
        self.assertEqual(app.header_status.text(), f"store: {os.path.basename(self.store_path)}")
        self.assertIn("Loaded 8 barcode-inventory products", self.log_text())

    def test_export_preview_matches_upstream_catalog(self):
        before = {name: sha256(os.path.join(self.bdir, name))
                  for name in ("chips.db", "dairy.db")}
        app = self.new_app()
        tab = app.export_tab
        summary = tab.built["summary"]
        self.assertEqual(summary["local_rows"], 8)
        self.assertEqual(summary["items"], 7)
        self.assertEqual(summary["categories"], 5)
        self.assertEqual(summary["pricing_rows"], 5)
        self.assertEqual(summary["duplicates_merged"], 1)
        self.assertEqual(summary["duplicates"][0]["kept_db"], "Dairy")
        self.assertGreaterEqual(summary["warnings"], 1)
        self.assertIn("barcode-inventory products", self.log_text())
        self.assertIn("8 local products across 2 databases", tab.summary_label.text())
        items = {row["code"]: row for row in tab.built["items"]}
        self.assertEqual(len(items), 7)
        a_item = items[A_CODE]
        self.assertEqual(a_item["description"], "Coca-Cola 12 Pack Cans 12 oz")
        self.assertEqual(a_item["unit_srp"], "7.99")
        self.assertEqual(a_item["unit_cost"], "5.35")
        self.assertEqual(a_item["category_code"], "BEV")
        self.assertEqual(a_item["vendor_code"], "UNFI")
        self.assertEqual(a_item["qty_on_hand"], "24")
        self.assertEqual(a_item["item_units"], "EA")
        self.assertEqual(a_item["date_added"], "12/15/2026")
        self.assertEqual(items[D_CODE]["qty_on_hand"], "5")
        oats = items[".1001"]
        self.assertEqual(oats["item_units"], "LBS")
        self.assertEqual(oats["random_weight"], "Y")
        self.assertEqual(oats["unit_srp"], "")
        # scope boxes + target choices
        self.assertIsNone(app.selected_database_slugs())
        target_items = [app.import_tab.target_combo.itemText(i)
                        for i in range(app.import_tab.target_combo.count())]
        self.assertEqual(target_items[:2], ["Chips", "Dairy"])
        self.assertIn("copos-import", target_items)
        # preview is read-only for the local databases
        after = {name: sha256(os.path.join(self.bdir, name))
                 for name in ("chips.db", "dairy.db")}
        self.assertEqual(before, after)
        self.assertFalse(os.path.exists(os.path.join(self.bdir, "backups")))

    def test_export_generation_parity_prefix_and_zip(self):
        app = self.new_app()
        tab = app.export_tab
        before = {name: sha256(os.path.join(self.bdir, name))
                  for name in ("chips.db", "dairy.db")}
        manifest = tab.generate_export(self.export_dir, prefix="555")
        self.assertNotIn("error", manifest)
        for fname in ("ITMCAT.TXT", "ITEMS555.TXT", "IPTMP555.TXT", "manifest.json"):
            self.assertTrue(os.path.isfile(os.path.join(self.export_dir, fname)), fname)
        self.assertTrue(tab.zip_btn.isEnabled())
        # direct upstream translator call into a separate folder
        direct = os.path.join(self.tmp, "direct-out")
        direct_manifest = ql.tr.export_files(
            self.bdir, self.mapping_path, direct, prefix="555")
        for key in ("categories", "items", "pricing"):
            self.assertEqual(read(manifest["files"][key]),
                             read(direct_manifest["files"][key]), key)
        self.assertEqual(manifest["summary"]["items"], direct_manifest["summary"]["items"])
        self.assertEqual(manifest["summary"]["categories"],
                         direct_manifest["summary"]["categories"])
        self.assertEqual(manifest["summary"]["pricing_rows"],
                         direct_manifest["summary"]["pricing_rows"])
        self.assertEqual(ql.fmt.detect_kind(manifest["files"]["items"]), "items")
        # parses back through the upstream parser
        parsed = ql.tr.parse_copos_items_file(manifest["files"]["items"])
        self.assertEqual(len(parsed), 7)
        # zip of generated files
        zip_path = os.path.join(self.tmp, "export.zip")
        self.assertEqual(tab.save_zip(zip_path), zip_path)
        with zipfile.ZipFile(zip_path) as archive:
            names = set(archive.namelist())
            self.assertEqual(names, {"ITMCAT.TXT", "ITEMS555.TXT", "IPTMP555.TXT"})
            self.assertEqual(archive.read("ITEMS555.TXT").decode("utf-8"),
                             read(manifest["files"]["items"]))
        # local databases untouched by export
        after = {name: sha256(os.path.join(self.bdir, name))
                 for name in ("chips.db", "dairy.db")}
        self.assertEqual(before, after)
        self.assertIn("Generated CoPOS files", self.log_text())
        # "Add files to import" stages the generated files into the Import tab
        added = tab.add_files_to_import()
        self.assertEqual(added, 3)
        self.assertEqual(app.tabs.currentWidget(), app.import_tab)
        self.assertEqual({os.path.basename(p) for p in app.import_tab.import_files},
                         {"ITMCAT.TXT", "ITEMS555.TXT", "IPTMP555.TXT"})

    def test_export_bad_paths_and_empty_scope(self):
        missing = os.path.join(self.tmp, "missing-dir")
        app_bad = self.new_app(barcode_dir=missing)
        self.assertIn("Could not read databases",
                      app_bad.export_tab.summary_label.text())
        self.assertIn("ERROR loading", self.log_text())
        gen = app_bad.export_tab.generate_export(self.export_dir, prefix="001")
        self.assertIn("error", gen)
        self.assertFalse(os.path.isfile(os.path.join(self.export_dir, "ITEMS001.TXT")))
        # good source, then deselect every database
        app = self.new_app()
        tab = app.export_tab
        self.assertIsNotNone(tab.built)
        app.set_database_scope("chips", False)
        app.set_database_scope("dairy", False)
        self.assertEqual(app.selected_database_slugs(), [])
        gen2 = tab.generate_export(self.export_dir, prefix="001")
        self.assertEqual(gen2.get("error"), "Select at least one database to export.")
        self.assertFalse(os.path.isfile(os.path.join(self.export_dir, "ITEMS001.TXT")))
        self.assertEqual(tab.preview_model.rowCount(), 0)

    def test_mapping_entry_edit_and_validation_bounds(self):
        app = self.new_app()
        tab = app.export_tab
        tab.set_mapping_entry("Beverages", code="toolongcode9", description="x" * 45,
                              department=" 9 ", random_weight="yes", margin="40",
                              vendor=" ACME ", cost="4.79", price="6.00")
        mapping = app.mapping
        entry = mapping.category("Beverages")
        self.assertEqual(entry["code"], "TOOLONGC")            # upper + max 8
        self.assertEqual(len(entry["description"]), 30)
        self.assertEqual(entry["department"], "9")
        self.assertEqual(entry["random_weight"], "Y")
        self.assertEqual(entry["margin"], 40.0)
        self.assertEqual(entry["vendor"], "ACME")
        self.assertEqual(entry["cost"], 4.79)
        self.assertEqual(entry["price"], 6.0)
        # persisted to the mapping JSON
        on_disk = json.loads(read(self.mapping_path))
        self.assertEqual(on_disk["categories"]["Beverages"]["code"], "TOOLONGC")
        self.assertEqual(on_disk["categories"]["Beverages"]["vendor"], "ACME")
        # invalid margin keeps previous value; bogus Y/N falls back to "N"
        tab.set_mapping_entry("Beverages", random_weight="bogus", margin="not-a-number")
        entry = app.mapping.category("Beverages")
        self.assertEqual(entry["random_weight"], "N")
        self.assertEqual(entry["margin"], 40.0)
        # clearing an override removes the optional key
        tab.set_mapping_entry("Beverages", vendor="", cost="", price="")
        entry = app.mapping.category("Beverages")
        self.assertNotIn("vendor", entry)
        self.assertNotIn("cost", entry)
        self.assertNotIn("price", entry)
        # code edit flows into the converted preview
        tab.set_mapping_entry("Beverages", code="BEV")
        tab.reload_export_preview()
        item = next(r for r in tab.built["items"] if r["code"] == A_CODE)
        self.assertEqual(item["category_code"], "BEV")

    def test_mapping_dialog_edit_updates_preview_and_export(self):
        app = self.new_app()
        tab = app.export_tab
        self.assertTrue(tab.select_mapping_category("Beverages"))
        self.assertEqual(tab.selected_mapping_category(), "Beverages")
        dialog = tab.open_mapping_dialog("Beverages")
        self.assertIsInstance(dialog, MappingDialog)
        QT.processEvents()
        self.assertEqual(dialog.category, "Beverages")
        self.assertEqual(dialog.code_edit.text(), "BEV")
        dialog.code_edit.setText("bev1")
        dialog.description_edit.setText("Beverage Department With Long Name Extra")
        dialog.department_edit.setText("9")
        dialog.random_weight_edit.setText("no")
        dialog.margin_edit.setText("40")
        dialog.vendor_edit.setText("ACME")
        dialog.cost_edit.setText("4.79")
        dialog.price_edit.setText("6.00")
        dialog.accept()                                       # fires accepted -> save + reload
        QT.processEvents()
        entry = app.mapping.category("Beverages")
        self.assertEqual(entry["code"], "BEV1")
        self.assertEqual(len(entry["description"]), 30)
        self.assertEqual(entry["department"], "9")
        self.assertEqual(entry["random_weight"], "N")
        self.assertEqual(entry["margin"], 40.0)
        self.assertEqual(entry["vendor"], "ACME")
        # map table refreshed
        row = next(r for r in tab.map_model.rows if r["category"] == "Beverages")
        self.assertEqual(row["code"], "BEV1")
        self.assertEqual(row["vendor"], "ACME")
        # converted preview uses the new code/department/margin
        item = next(r for r in tab.built["items"] if r["code"] == A_CODE)
        self.assertEqual(item["category_code"], "BEV1")
        self.assertEqual(item["department"], "9")
        self.assertEqual(item["margin"], "40")
        self.assertEqual(item["unit_cost"], "5.35")            # explicit local cost wins
        # overrides applied on generation
        manifest = tab.generate_export(self.export_dir, prefix="001")
        self.assertNotIn("error", manifest)
        rows = ql.fmt.parse_table_file(manifest["files"]["items"], ql.fmt.ITEM_COLUMNS)
        a_row = next(r for r in rows if r["code"] == A_CODE)
        self.assertEqual(a_row["vendor_code"], "ACME")
        self.assertEqual(a_row["unit_cost"], "4.79")
        self.assertEqual(a_row["unit_srp"], "6.00")
        b_row = next(r for r in rows if r["code"] == B_CODE)
        self.assertEqual(b_row["vendor_code"], "UNFI")         # other category untouched
        price_path = manifest["files"]["pricing"]
        price_rows = ql.fmt.parse_pricing_text(read(price_path))
        a_price = next(r for r in price_rows if r["code"] == A_CODE)
        self.assertAlmostEqual(a_price["unit_cost"], 4.79)
        self.assertAlmostEqual(a_price["unit_srp"], 6.00)
        self.assertIn("Updated mapping Beverages", self.log_text())

    def test_automap_categories_and_reset_auto_mapping(self):
        empty_mapping = os.path.join(self.tmp, "empty-mapping.json")
        app = self.new_app(mapping_path=empty_mapping)
        tab = app.export_tab
        # reload populated mapping in memory (auto codes, not yet saved until automap)
        codes_before = {name: app.mapping.category(name)["code"]
                        for name in sorted(app.mapping.data["categories"])}
        self.assertEqual(set(codes_before),
                         {"Beverages", "Bulk Foods", "Chips & Crisps", "Deli", "General"})
        added = tab._automap_categories()
        self.assertEqual(added, [])                            # all already mapped in memory
        self.assertTrue(os.path.isfile(empty_mapping))
        self.assertIn("Auto-mapped 0 new categories", self.log_text())
        # add a new local category to a database and auto-map it
        new_db = os.path.join(self.bdir, "frozen.db")
        make_products_db(new_db, [
            {"upc": ql.nz.make_gtin("012000170"), "title": "Frozen Peas",
             "brand": "Birds", "vendor": "", "category": "Frozen Foods",
             "size": "16 oz", "srp": 2.49, "cost": 1.20, "quantity_on_hand": 3}])
        tab.reload_export_preview()
        # remove Frozen Foods from mapping, save, and auto-map again
        app.mapping.data["categories"].pop("Frozen Foods", None)
        app.mapping.save()
        taken_before = {str(v.get("code", "")).upper()
                        for k, v in app.mapping.data["categories"].items()
                        if k != "Frozen Foods" and v.get("code")}
        added = tab._automap_categories()
        self.assertEqual(added, ["Frozen Foods"])
        self.assertEqual(app.mapping.category("Frozen Foods")["code"],
                         ql.nz.category_code_for("Frozen Foods", taken_before))
        self.assertIn("Auto-mapped 1 new categories", self.log_text())
        on_disk = json.loads(read(empty_mapping))
        self.assertIn("Frozen Foods", on_disk["categories"])
        # reset auto codes: categories cleared then rebuilt deterministically
        tab._reset_auto_mapping()
        self.assertIn("Reset category mapping", self.log_text())
        rebuilt_names = set(app.mapping.data["categories"])
        self.assertEqual(rebuilt_names,
                         {"Beverages", "Bulk Foods", "Chips & Crisps", "Deli",
                          "Frozen Foods", "General"})
        taken: set[str] = set()
        for name in sorted(rebuilt_names):
            expected = ql.nz.category_code_for(name, taken)
            self.assertEqual(app.mapping.category(name)["code"], expected, name)
            taken.add(expected.upper())
        # a manual edit gets overwritten by the reset
        tab.set_mapping_entry("Beverages", code="ZZZ")
        tab._reset_auto_mapping()
        self.assertEqual(app.mapping.category("Beverages")["code"],
                         ql.nz.category_code_for("Beverages"))

    def test_database_scope_toggle_restricts_preview_generation_and_plan(self):
        app = self.new_app()
        tab = app.export_tab
        # existing import plan is invalidated by a scope change
        items_file = self.write_dirty_items()
        app.import_tab.add_import_files([items_file])
        self.assertIsNotNone(app.preview_import())
        self.assertIsNotNone(app.import_tab.plan)
        app.set_database_scope("chips", False)
        self.assertEqual(app.selected_database_slugs(), ["dairy"])
        self.assertIsNone(app.import_tab.plan)
        self.assertIn("Scope changed", app.import_tab.import_status.text())
        self.assertIn("scope changed", app.import_tab.counts_status.text())
        self.assertEqual([d["label"] for d in tab._export_catalog["databases"]], ["Dairy"])
        self.assertEqual(len(tab._export_catalog["rows"]), 1)
        self.assertEqual(tab.built["summary"]["items"], 1)
        self.assertEqual(tab.built["items"][0]["code"], D_CODE)
        self.assertEqual(tab.built["summary"]["databases"][0]["label"], "Dairy")
        # target dropdown only lists checked databases
        targets = [app.import_tab.target_combo.itemText(i)
                   for i in range(app.import_tab.target_combo.count())]
        self.assertEqual(targets, ["Dairy"])
        self.assertEqual(app.import_tab.target_combo.currentText(), "Dairy")
        # generation follows the scope
        manifest = tab.generate_export(self.export_dir, prefix="001")
        rows = ql.fmt.parse_table_file(manifest["files"]["items"], ql.fmt.ITEM_COLUMNS)
        self.assertEqual([r["code"] for r in rows], [D_CODE])
        # re-enable chips only through the wrapper + checkbox API
        app.db_scope_vars["chips"].set(True)
        app.set_database_scope("dairy", False)
        self.assertEqual(app.selected_database_slugs(), ["chips"])
        self.assertEqual(tab.built["summary"]["items"], 7)
        self.assertFalse(tab.scope_boxes.boxes["dairy"].isChecked())
        self.assertFalse(app.import_tab.scope_boxes.boxes["dairy"].isChecked())
        # bad source after a good load -> error surfaced, boxes retained
        app.set_barcode_dir(os.path.join(self.tmp, "nope"))
        self.assertIn("Could not read databases", tab.summary_label.text())
        # empty catalog -> scope boxes cleared with placeholder
        app.catalog = {"databases": [], "rows": [], "categories": []}
        app.refresh_scope_vars()
        self.assertEqual(tab.scope_boxes.boxes, {})


# ---------------------------------------------------------------------------
# Import tab
# ---------------------------------------------------------------------------
class ImportTabTests(BridgeFixture):
    def test_movement_import_adds_new_upcs_to_default_and_previews_count(self):
        app = self.new_app()
        itab = app.import_tab
        path = os.path.join(self.tmp, "MOVEMENT-NEW.TXT")
        base = {
            "department": "1", "category": "", "brand": "", "vendor": "",
            "cogs": "", "gross_profit": "", "achieved_margin": "", "applied_margin": "",
            "date_added": "12/16/2026", "date_last_sold": "12/20/2026",
            "sold_6mo": "99", "sold_3mo": "", "sold_30d": "", "inactive": "",
        }
        ql.fmt.write_table_file(path, ql.fmt.MOVEMENT_COLUMNS, [
            {**base, "code": "012000161001", "description": "Cheerios", "cost": "9.99", "srp": "99.99"},
            {**base, "code": "888888888888", "description": "New Register Item", "cost": "1.25", "srp": "2.99"},
        ])
        itab.add_import_files([path])
        itab.apply_new_cb.setChecked(False)
        plan = itab.preview_import()
        self.assertIsNotNone(plan)
        self.assertTrue(itab.movement_default_cb.isChecked())
        self.assertEqual(plan["movement_default_count"], 1)
        self.assertEqual([it["upc"] for it in plan["movement_default_items"]],
                         ["888888888888"])
        self.assertIn("1 movement new → Default", itab.import_status.text())
        itab.movement_default_cb.setChecked(False)
        itab.plan = None
        off = itab.preview_import()
        self.assertEqual(off["movement_default_count"], 0)
        itab.movement_default_cb.setChecked(True)
        itab.plan = None
        itab.preview_import()
        res = itab.apply_import()
        self.assertEqual(res["default_added"], 1)
        self.assertEqual(res["default_items"], ["888888888888"])
        conn = sqlite3.connect(os.path.join(self.bdir, "default.db"))
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute(
            "SELECT title, brand, vendor, srp, cost, quantity_on_hand, lookup_status "
            "FROM products WHERE upc='888888888888'").fetchone())
        conn.close()
        self.assertEqual(row, {
            "title": "New Register Item", "brand": "", "vendor": "",
            "srp": 2.99, "cost": 1.25, "quantity_on_hand": 0, "lookup_status": "not_found",
        })

    def test_import_add_remove_and_kind_detection(self):
        app = self.new_app()
        itab = app.import_tab
        items = self.write_dirty_items()
        cat = os.path.join(self.tmp, "ITMCAT.TXT")
        ql.fmt.write_table_file(cat, ql.fmt.CATEGORY_COLUMNS, [
            {"code": "BEV", "description": "Beverages", "food_item": "Y",
             "random_weight": "N", "margin": "33"}])
        pricing = self.write_pricing_file()
        counts = self.write_counts()
        legacy = os.path.join(self.tmp, "OLD.xls")
        Path(legacy).write_text("legacy", encoding="utf-8")
        missing = os.path.join(self.tmp, "does-not-exist.txt")
        added = itab.add_import_files([items, cat, pricing, counts, legacy, missing, items])
        self.assertEqual(added, 4)
        self.assertEqual(len(itab.import_files), 4)
        self.assertEqual(itab.file_list.count(), 4)
        self.assertIn("ITEMS001.TXT  —  items", itab.file_list.item(0).text())
        self.assertIn("ITMCAT.TXT  —  categories", itab.file_list.item(1).text())
        self.assertIn("IPTMP001.TXT  —  pricing", itab.file_list.item(2).text())
        self.assertIn("IN202612.TXT  —  counts", itab.file_list.item(3).text())
        self.assertIn("Not a file", self.log_text())
        self.assertIn("Unsupported legacy .xls", self.log_text())
        self.assertEqual(itab.import_log_status.text(), "4 file(s) selected")
        # remove one selected row
        itab.file_list.setCurrentRow(1)
        itab.file_list.item(1).setSelected(True)
        self.assertEqual(itab.remove_selected_files(), 1)
        self.assertEqual(len(itab.import_files), 3)
        self.assertNotIn(os.path.abspath(cat), itab.import_files)
        # programmatic single removal
        self.assertTrue(itab.remove_import_file(pricing))
        self.assertEqual(len(itab.import_files), 2)
        self.assertFalse(itab.remove_import_file(pricing))
        # clear
        itab.clear_import_files()
        self.assertEqual(itab.import_files, [])
        self.assertEqual(itab.file_list.count(), 0)
        self.assertEqual(itab.import_status.text(), "No files selected")
        self.assertEqual(itab.import_log_status.text(), "")

    def test_import_field_selection_presets_and_validation(self):
        app = self.new_app()
        itab = app.import_tab
        # CoPOS QOH is reference-only and unchecked by default (BI owns real stock)
        self.assertEqual(itab.selected_import_fields(),
                         ["brand", "category", "cost", "price", "size", "title", "vendor"])
        self.assertFalse(itab.field_checks["qty_on_hand"].isChecked())
        itab._select_vendors_only()
        self.assertEqual(itab.selected_import_fields(), ["vendor"])
        self.assertEqual([k for k, cb in itab.field_checks.items() if cb.isChecked()],
                         ["vendor"])
        itab._select_costs_only()
        self.assertEqual(itab.selected_import_fields(), ["cost"])
        itab._select_prices_only()
        self.assertEqual(itab.selected_import_fields(), ["price"])
        itab.set_import_fields(["price", "vendor"])
        self.assertEqual(itab.selected_import_fields(), ["price", "vendor"])
        itab.set_import_fields("Unit SRP")                       # heading resolution
        self.assertEqual(itab.selected_import_fields(), ["price"])
        with self.assertRaises(ValueError):
            itab.set_import_fields(["not-a-field"])
        itab._select_all_fields()
        self.assertIsNone(itab.selected_import_fields())
        # untick everything -> ValueError + guarded preview
        for box in itab.field_checks.values():
            box.setChecked(False)
        with self.assertRaises(ValueError):
            itab.selected_import_fields()
        items = self.write_dirty_items()
        itab.add_import_files([items])
        self.assertIsNone(itab.preview_import())
        self.assertIn("Select at least one field", itab.import_log_status.text())
        self.assertEqual(itab.import_model.rowCount(), 0)
        res = itab.apply_import()
        self.assertIn("error", res)
        # preset handlers (buttons) round-trip
        itab._select_prices_only()
        self.assertEqual(itab.selected_import_fields(), ["price"])

    def test_import_preview_parity_no_write_guard_and_apply(self):
        app = self.new_app()
        itab = app.import_tab
        items_file = self.write_dirty_items()
        itab.add_import_files([items_file])
        itab._select_all_fields()  # explicit all-fields parity fixture (includes reference Qty)
        before = {name: sha256(os.path.join(self.bdir, name))
                  for name in ("chips.db", "dairy.db")}
        plan = app.preview_import()
        self.assertIsNotNone(plan)
        counts = plan["counts"]
        self.assertEqual(counts["matched"], 3)
        self.assertEqual(counts["new"], 3)
        self.assertEqual(counts["conflicts"], 3)
        self.assertEqual(counts["duplicate_copos"], 1)
        entries = {e["item_code"]: e for e in plan["entries"]}
        self.assertEqual(len(plan["entries"]), 6)
        a = entries["0" + A_CODE]
        self.assertEqual(a["status"], "matched")
        self.assertEqual(a["match_method"], "gtin")
        self.assertEqual(a["local"]["upc"], A_CODE)
        self.assertEqual(a["local"]["db"], "Chips")
        self.assertEqual(a["fill"], {"brand": "KOCO", "vendor": "UNFI"})
        self.assertEqual({c["field"] for c in a["conflicts"]}, {"price", "cost"})
        b = entries[B_CODE]
        self.assertIn("title", {c["field"] for c in b["conflicts"]})
        alt = entries["999000111222"]
        self.assertEqual(alt["local"]["upc"], ".1001")
        self.assertEqual(alt["fill"], {"price": 1.49, "cost": 0.62, "vendor": "UNFI"})
        new_plu = entries[".1002"]
        self.assertEqual(new_plu["status"], "new")
        self.assertEqual(new_plu["fill"]["title"], "Local Honey 1lb Jar")
        self.assertEqual(new_plu["fill"]["category"], "Grocery")
        self.assertEqual(new_plu["fill"]["lowest_price"], 8.99)
        self.assertEqual(entries[N_CODE]["status"], "new")
        self.assertEqual(len(entries[N_CODE]["duplicates_copos"]), 1)
        self.assertEqual(entries["LOCAL-777"]["fill"]["quantity_on_hand"], 0)
        # UI table populated, counts status shown
        self.assertEqual(itab.import_model.rowCount(), 6)
        self.assertIn("3 matched · 3 new · 3 conflicts · 1 CoPOS duplicates",
                      itab.import_status.text())
        self.assertIn("Fields: all fields", itab.import_log_status.text())
        statuses = [r["status"] for r in itab.import_model.rows]
        self.assertEqual(statuses.count("new"), 3)
        self.assertEqual(statuses.count("matched"), 1)          # alt-code row, clean
        self.assertEqual(statuses.count("conflict"), 2)         # A + B have conflicts
        # preview did not write local DBs or backups
        after_preview = {name: sha256(os.path.join(self.bdir, name))
                         for name in ("chips.db", "dairy.db")}
        self.assertEqual(before, after_preview)
        self.assertFalse(os.path.exists(os.path.join(self.bdir, "backups")))
        self.assertTrue(os.path.isfile(self.store_path))
        # direct upstream plan on a fresh store for parity
        direct_store = ql.BridgeStore(os.path.join(self.tmp, "direct-store.db"))
        try:
            ql.tr.import_items_file(items_file, direct_store)
            cat = ql.tr.load_local_catalog(self.bdir)
            mapping = ql.tr.MappingConfig(self.mapping_path)
            direct_plan = ql.tr.build_import_plan(
                ql.tr.parse_copos_items_file(items_file), cat, mapping, {})
            self.assertEqual(direct_plan["counts"], plan["counts"])
            self.assertEqual([e["status"] for e in direct_plan["entries"]],
                             [e["status"] for e in plan["entries"]])
        finally:
            direct_store.close()
        # apply with defaults (no overwrite, no qty, no new items)
        res = app.apply_import()
        self.assertEqual(res["added"], 0)
        self.assertEqual(res["updated"], 3)
        self.assertEqual(res["skipped"], 3)               # 3 new items not created
        self.assertEqual(res["conflicts"], 3)
        self.assertTrue(os.path.isdir(res["backup_dir"]))
        self.assertTrue(os.listdir(res["backup_dir"]))
        chips = os.path.join(self.bdir, "chips.db")
        conn = sqlite3.connect(chips)
        conn.row_factory = sqlite3.Row
        a_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone())
        b_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (B_CODE,)).fetchone())
        oats = dict(conn.execute("SELECT * FROM products WHERE upc=?", (".1001",)).fetchone())
        conn.close()
        self.assertEqual(a_row["brand"], "KOCO")               # fill-empty
        self.assertEqual(a_row["vendor"], "UNFI")
        self.assertAlmostEqual(a_row["srp"], 7.99)             # conflict preserved
        self.assertAlmostEqual(a_row["cost"], 5.35)
        self.assertEqual(a_row["quantity_on_hand"], 24)        # qty not overwritten
        self.assertEqual(b_row["title"], "Late July Sea Salt Tortilla Chips 8 oz")
        self.assertAlmostEqual(b_row["cost"], 2.20)            # fill on non-conflict field
        self.assertEqual(b_row["vendor"], "UNFI")
        self.assertAlmostEqual(oats["srp"], 1.49)              # price fill
        self.assertAlmostEqual(oats["cost"], 0.62)
        self.assertEqual(oats["quantity_on_hand"], 30)
        self.assertFalse(os.path.exists(os.path.join(self.bdir, "copos-import.db")))
        # backup snapshot holds the pre-import state
        ledger = ql.bk.BackupLedger(self.bdir)
        records = [r for r in ledger.records() if r.get("kind") == "import-items"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], "applied")
        snap = sqlite3.connect(os.path.join(records[0]["backup_dir"], "chips.db"))
        snap_brand = snap.execute("SELECT brand FROM products WHERE upc=?",
                                  (A_CODE,)).fetchone()[0]
        snap.close()
        self.assertEqual(snap_brand, "")
        self.assertIn("Applied import", self.log_text())
        self.assertEqual(itab.plan, None)

    def test_import_apply_with_new_items_confirmation_guard(self):
        app = self.new_app()
        itab = app.import_tab
        items_file = self.write_dirty_items()
        itab.add_import_files([items_file])
        itab.apply_new_var.set(True)
        itab.overwrite_var.set(False)
        itab.overwrite_qty_var.set(False)
        # choose a target label that is a selected existing database
        idx = itab.target_combo.findText("Dairy")
        self.assertGreaterEqual(idx, 0)
        itab.target_combo.setCurrentIndex(idx)
        # declining the confirmation writes nothing
        app.yes_answer = False
        result = itab._apply_clicked()
        self.assertIsNone(result)
        self.assertIn("Import cancelled — new items confirmation declined.",
                      self.log_text())
        yes_calls = [c for c in self.calls if c[0] == "yesno" and "new items" in c[1]]
        self.assertEqual(len(yes_calls), 1)
        self.assertIn("write 3 new items", yes_calls[0][2])
        conn = sqlite3.connect(os.path.join(self.bdir, "dairy.db"))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM products").fetchone()[0], 1)
        conn.close()
        # accepting creates the new items in the target DB + backups
        app.yes_answer = True
        result2 = itab._apply_clicked()
        self.assertIsNotNone(result2)
        self.assertNotIn("error", result2)
        self.assertEqual(result2["added"], 3)
        self.assertTrue(os.path.isdir(result2["backup_dir"]))
        conn = sqlite3.connect(os.path.join(self.bdir, "dairy.db"))
        conn.row_factory = sqlite3.Row
        new_rows = conn.execute(
            "SELECT * FROM products WHERE upc IN (?, ?, ?)",
            (".1002", "LOCAL-777", N_CODE)).fetchall()
        conn.close()
        self.assertEqual(len(new_rows), 3)
        by_upc = {r["upc"]: dict(r) for r in new_rows}
        self.assertEqual(by_upc[".1002"]["title"], "Local Honey 1lb Jar")
        self.assertEqual(by_upc[".1002"]["category"], "Grocery")
        self.assertAlmostEqual(by_upc[".1002"]["srp"], 8.99)
        # CoPOS QOH is not copied by default; Barcode Inventory counts real stock.
        self.assertEqual(by_upc[".1002"]["quantity_on_hand"], 0)
        self.assertAlmostEqual(by_upc[".1002"]["cost"], 5.00)
        self.assertEqual(by_upc["LOCAL-777"]["quantity_on_hand"], 0)
        self.assertEqual(by_upc["LOCAL-777"]["category"], "Deli")
        info = [c for c in self.calls if c[0] == "info" and c[1] == "Import applied"]
        self.assertEqual(len(info), 1)
        self.assertIn("Added 3", info[0][2])
        # dup N pair merged into one new item + Duplicate Chips local row not touched
        self.assertEqual(by_upc[N_CODE]["title"], "Duplicate New A")

    def test_import_overwrite_and_overwrite_qty(self):
        app = self.new_app()
        itab = app.import_tab
        items_file = self.write_dirty_items()
        itab.add_import_files([items_file])
        itab.set_import_fields(None)
        itab.overwrite_var.set(True)
        itab.overwrite_qty_var.set(True)
        itab.apply_new_var.set(False)
        itab.target_combo.setCurrentIndex(itab.target_combo.findText("Chips"))
        plan = app.preview_import()
        self.assertEqual(plan["counts"]["matched"], 3)
        res = app.apply_import()
        self.assertNotIn("error", res)
        self.assertEqual(res["added"], 0)
        self.assertGreaterEqual(res["updated"], 2)
        conn = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
        conn.row_factory = sqlite3.Row
        a_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone())
        b_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (B_CODE,)).fetchone())
        oats = dict(conn.execute("SELECT * FROM products WHERE upc=?", (".1001",)).fetchone())
        conn.close()
        self.assertAlmostEqual(a_row["srp"], 8.49)             # overwritten price
        self.assertAlmostEqual(a_row["cost"], 5.00)
        self.assertEqual(a_row["title"], "Coca-Cola 12 Pack Cans 12 oz")
        self.assertEqual(a_row["quantity_on_hand"], 5)         # overwritten qty
        self.assertEqual(a_row["shelf_stock"], 5)
        self.assertEqual(a_row["back_stock"], 0)
        self.assertEqual(b_row["title"], "Late July Tortilla Chips (CoPOS)")
        self.assertEqual(b_row["vendor"], "UNFI")               # default vendor in file
        self.assertAlmostEqual(b_row["cost"], 2.20)
        self.assertEqual(b_row["quantity_on_hand"], 40)
        self.assertAlmostEqual(oats["cost"], 0.62)

    def test_import_price_only_selection_and_scope(self):
        app = self.new_app()
        itab = app.import_tab
        items_file = self.write_dirty_items()
        itab.add_import_files([items_file])
        itab._select_prices_only()
        plan = app.preview_import()
        self.assertEqual(plan["selected_fields"], ["price"])
        entries = {e["item_code"]: e for e in plan["entries"]}
        a = entries["0" + A_CODE]
        self.assertEqual({c["field"] for c in a["conflicts"]}, {"price"})
        self.assertEqual(a["fill"], {})
        self.assertEqual(entries[B_CODE]["conflicts"], [])     # same price 5.29
        # price-only plan tables show price conflicts
        rows = itab.import_model.rows
        a_row = next(r for r in rows if r["code"] == "0" + A_CODE)
        self.assertEqual(a_row["their_price"], "8.49")
        self.assertEqual(a_row["our_price"], "7.99")
        res = app.apply_import()
        self.assertEqual(res["added"], 0)
        conn = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
        conn.row_factory = sqlite3.Row
        a_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone())
        b_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (B_CODE,)).fetchone())
        oats = dict(conn.execute("SELECT * FROM products WHERE upc=?", (".1001",)).fetchone())
        conn.close()
        self.assertAlmostEqual(oats["srp"], 1.49)              # price filled
        self.assertEqual(a_row["vendor"], "")                  # vendor not in selection
        self.assertEqual(a_row["brand"], "")                   # brand not in selection
        self.assertAlmostEqual(a_row["srp"], 7.99)             # conflict not overwritten
        self.assertIsNone(b_row["cost"])
        # scope restricted preview: only Dairy, D_CODE matches
        app.clear_import_files()
        scope_file = os.path.join(self.tmp, "ITEMS002.TXT")
        ql.fmt.write_table_file(scope_file, ql.fmt.ITEM_COLUMNS, [
            copos_row(code=D_CODE, description="Duplicate Chips", unit_srp="9.99")],
            preamble=ql.fmt.item_preamble())
        app.set_database_scope("chips", False)
        itab.add_import_files([scope_file])
        itab.set_import_fields(["price"])
        plan2 = app.preview_import()
        self.assertIsNotNone(plan2)
        d_entry = next(e for e in plan2["entries"] if e["canonical_key"] ==
                       ql.nz.canonical_code(D_CODE))
        self.assertEqual(d_entry["status"], "matched")
        self.assertEqual(d_entry["local"]["db"], "Dairy")
        self.assertEqual(d_entry["conflicts"][0]["field"], "price")
        result = app.apply_import()
        self.assertNotIn("error", result)
        conn = sqlite3.connect(os.path.join(self.bdir, "dairy.db"))
        conn.row_factory = sqlite3.Row
        d_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (D_CODE,)).fetchone())
        d_chips = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
        d_chips.row_factory = sqlite3.Row
        d_chips_row = dict(d_chips.execute("SELECT * FROM products WHERE upc=?",
                                           (D_CODE,)).fetchone())
        d_chips.close()
        conn.close()
        self.assertAlmostEqual(d_row["srp"], 4.49)             # conflict preserved
        self.assertAlmostEqual(d_chips_row["srp"], 4.49)       # outside scope untouched
        # price-only plan with overwrite flips the Dairy price
        app.clear_import_files()
        itab.add_import_files([scope_file])
        itab.set_import_fields(["price"])
        itab.overwrite_var.set(True)
        app.preview_import()
        res2 = app.apply_import()
        self.assertNotIn("error", res2)
        conn = sqlite3.connect(os.path.join(self.bdir, "dairy.db"))
        self.assertAlmostEqual(conn.execute(
            "SELECT srp FROM products WHERE upc=?", (D_CODE,)).fetchone()[0], 9.99)
        conn.close()

    def test_counts_compare_and_apply_parity(self):
        app = self.new_app()
        itab = app.import_tab
        counts_file = self.write_counts()
        itab.add_import_files([counts_file])
        plan = app.preview_import()                            # stages counts into store
        self.assertIsNotNone(plan)
        before = {name: sha256(os.path.join(self.bdir, name))
                  for name in ("chips.db", "dairy.db")}
        comparison = itab.compare_counts_preview()
        self.assertNotIn("error", comparison)
        self.assertEqual(comparison["count_month"], "2026-12")
        totals = comparison["totals"]
        self.assertEqual(totals["matched"], 2)
        self.assertEqual(totals["unknown"], 1)
        self.assertEqual(totals["variance_rows"], 1)
        self.assertEqual(totals["local_qty"], 36)
        self.assertEqual(totals["copos_qty"], 32)
        entries = {e["item_code"]: e for e in comparison["entries"]}
        self.assertEqual(entries[A_CODE]["status"], "variance")
        self.assertEqual(entries[A_CODE]["delta"], -4.0)
        self.assertEqual(entries[A_CODE]["local"]["db"], "Chips")
        self.assertEqual(entries[B_CODE]["status"], "match")
        self.assertEqual(entries["999000999999"]["status"], "unknown")
        self.assertIsNone(entries["999000999999"]["local"])
        self.assertIn("matched 2, unknown 1, variances 1", itab.counts_status.text())
        self.assertEqual(itab.counts_comparison, comparison)
        # compare preview didn't touch local DBs
        after_preview = {name: sha256(os.path.join(self.bdir, name))
                         for name in ("chips.db", "dairy.db")}
        self.assertEqual(before, after_preview)
        # direct upstream comparison parity
        direct_store = ql.BridgeStore(os.path.join(self.tmp, "counts-store.db"))
        try:
            ql.tr.import_counts_file(counts_file, direct_store)
            cat = ql.tr.load_local_catalog(self.bdir)
            mapping = ql.tr.MappingConfig(self.mapping_path)
            direct = ql.tr.compare_counts(direct_store, cat, mapping)
            self.assertEqual(direct["totals"], comparison["totals"])
            self.assertEqual(direct["count_month"], comparison["count_month"])
        finally:
            direct_store.close()
        res = itab.apply_counts_import()
        self.assertNotIn("error", res)
        self.assertEqual(res["updated"], 2)
        self.assertTrue(os.path.isdir(res["backup_dir"]))
        conn = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
        conn.row_factory = sqlite3.Row
        a_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone())
        b_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (B_CODE,)).fetchone())
        conn.close()
        self.assertEqual(a_row["quantity_on_hand"], 20)
        self.assertEqual(a_row["shelf_stock"], 20)
        self.assertEqual(a_row["back_stock"], 0)
        self.assertEqual(a_row["updated_by"], "copos-bridge")
        self.assertEqual(b_row["quantity_on_hand"], 12)
        self.assertIsNone(itab.counts_comparison)
        ledger = ql.bk.BackupLedger(self.bdir)
        kinds = [r.get("kind") for r in ledger.records()]
        self.assertIn("import-counts", kinds)
        self.assertIn("Applied counts: 2 row(s) updated", self.log_text())
        # applying again with no comparison and no staged file returns an error
        app.clear_import_files()
        app.store_path = os.path.join(self.tmp, "empty-store.db")
        err = itab.apply_counts_import()
        self.assertIn("error", err)

    def test_daily_movement_preview_and_apply_parity(self):
        app = self.new_app()
        itab = app.import_tab
        fixture = os.path.join(str(REPO_ROOT), "fixtures", "pack-daily-movement", "DAILY-MOVEMENT-REPORT.TXT")
        sp = os.path.join(self.tmp, "spoilage.db")
        conn = sqlite3.connect(sp)
        conn.executescript("""
            CREATE TABLE expirations(id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT NOT NULL,
              expiration_date TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0,
              source_db TEXT DEFAULT '', recorded_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              client_key TEXT UNIQUE, location TEXT NOT NULL DEFAULT 'backstock',
              entry_mode TEXT NOT NULL DEFAULT 'delivery', thrown_away INTEGER NOT NULL DEFAULT 0,
              note TEXT NOT NULL DEFAULT '');
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE sync_deleted(client_key TEXT PRIMARY KEY, cloud_id INTEGER,
                                      deleted_at TEXT NOT NULL);
        """)
        conn.executemany(
            """INSERT INTO expirations(upc, expiration_date, quantity, source_db, recorded_at,
                   updated_at, client_key, location, entry_mode, thrown_away, note)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            [(A_CODE, "2026-12-28", 24, "Chips", "2026-12-26T00:00:00Z",
              "2026-12-26T00:00:00Z", "qt-lot-a", "shelf", "inventory", 0, ""),
             (B_CODE, "2027-01-01", 12, "Chips", "2026-12-26T00:00:00Z",
              "2026-12-26T00:00:00Z", "qt-lot-b", "shelf", "inventory", 0, "")])
        conn.commit(); conn.close()
        old_sp = os.environ.get("SPOILAGE_STORE")
        os.environ["SPOILAGE_STORE"] = sp
        try:
            itab.add_import_files([fixture])
            self.assertIn("daily_movement", itab.file_list.item(0).text())
            pv = itab.preview_daily_movement()
            self.assertNotIn("error", pv)
            self.assertEqual(pv["totals"]["matched"], 2)
            self.assertEqual(pv["totals"]["not_found"], 3)
            self.assertEqual(pv["totals"]["default_new"], 3)
            self.assertTrue(itab.daily_add_default_cb.isChecked())
            self.assertIn("3 new UPC(s) will be added to Default database", itab.daily_status.text())
            itab.daily_add_default_cb.setChecked(False)
            pv_off = itab.preview_daily_movement()
            self.assertEqual(pv_off["totals"]["default_new"], 0)
            self.assertEqual(pv_off["default_new_items"], [])
            itab.daily_add_default_cb.setChecked(True)
            pv = itab.preview_daily_movement()
            self.assertEqual(pv["totals"]["default_new"], 3)
            self.assertEqual(pv["totals"]["stock_sales_units"], 4)
            self.assertEqual(pv["totals"]["stock_spoiled_units"], 3)
            self.assertTrue(itab.daily_apply_btn.isEnabled())
            self.assertIn("Daily movement 2026-12-26", itab.daily_status.text())
            self.assertFalse(itab.movement_top_card.isHidden())
            self.assertGreater(itab.movement_top_model.rowCount(), 0)
            self.assertIn("top 10 products", itab.movement_top_label.text().lower())
            res = itab.apply_daily_movement_import(confirm=True)
            self.assertNotIn("error", res)
            self.assertEqual(res["updated"], 2)
            self.assertEqual(res["default_added"], 3)
            self.assertTrue(os.path.isdir(res["backup_dir"]))
            conn = sqlite3.connect(os.path.join(self.bdir, "default.db"))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM products").fetchone()[0], 3)
            conn.close()
            conn = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
            conn.row_factory = sqlite3.Row
            a_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone())
            b_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (B_CODE,)).fetchone())
            conn.close()
            self.assertEqual((a_row["quantity_on_hand"], a_row["shelf_stock"], a_row["back_stock"]),
                             (20, 20, 0))
            self.assertEqual((b_row["quantity_on_hand"], b_row["shelf_stock"], b_row["back_stock"]),
                             (9, 9, 0))
            conn = sqlite3.connect(sp); conn.row_factory = sqlite3.Row
            marker = conn.execute(
                "SELECT quantity, thrown_away, entry_mode FROM expirations "
                "WHERE upc=? AND entry_mode='spoilage'", (A_CODE,)).fetchone()
            self.assertIsNotNone(marker)
            self.assertEqual((marker["quantity"], marker["thrown_away"]), (1, 1))
            conn.close()
            ledger = ql.bk.BackupLedger(self.bdir)
            self.assertIn("import-daily-movement", [r.get("kind") for r in ledger.records()])
            self.assertIsNone(itab.daily_preview)
            self.assertFalse(itab.daily_apply_btn.isEnabled())
        finally:
            if old_sp is None:
                os.environ.pop("SPOILAGE_STORE", None)
            else:
                os.environ["SPOILAGE_STORE"] = old_sp

    def test_import_preview_guards_bad_and_unknown_files(self):
        app = self.new_app()
        itab = app.import_tab
        # no files
        self.assertIsNone(app.preview_import())
        self.assertIn("Add CoPOS files", self.log_text())
        # unsupported/unknown file is staged with an error message, plan is empty
        junk = os.path.join(self.tmp, "NOTES.TXT")
        Path(junk).write_text("just some notes\n", encoding="utf-8")
        itab.add_import_files([junk])
        plan = app.preview_import()
        self.assertIsNotNone(plan)
        self.assertEqual(plan["entries"], [])
        self.assertIn("unsupported file kind", self.log_text())
        # all databases deselected -> preview refuses
        app.clear_import_files()
        items_file = self.write_dirty_items()
        itab.add_import_files([items_file])
        app.set_database_scope("chips", False)
        app.set_database_scope("dairy", False)
        self.assertIsNone(app.preview_import())
        self.assertEqual(itab.import_status.text(), "No databases selected")
        self.assertIn("Select at least one database in the import scope bar", self.log_text())
        # apply import when no files at all
        app.clear_import_files()
        self.assertIsNone(itab._apply_clicked())
        self.assertTrue(any(c[0] == "info" and c[1] == "CoPOS Bridge" for c in self.calls))

    def test_import_xlsx_workbook_preview_apply_parity(self):
        xlsx = os.path.join(self.tmp, "XLSXIMPORT.xlsx")
        new_code = ql.nz.make_gtin("999000301")
        cols = ["UPC/PLU", "Description", "Vendor Code", "Brand Code",
                "Item Category Code", "Pack Size", "Unit Cost", "Unit SRP",
                "Inventory QOH", "Active (Y/N)"]
        rows = [
            ["Source....: Item Database (4.1)"],
            cols,
            [A_CODE, "Coca-Cola 12 Pack Cans 12 oz", "XLSV", "KOCO", "", "12 oz",
             "5.00", "8.49", "9", "Y"],
            [new_code, "Test XLSX Widget", "NEWV", "XB", "GROC", "6 oz",
             "2.50", "4.99", "7", "Y"],
        ]
        write_xlsx_workbook(xlsx, rows, sheet_name="Items")
        parsed_items, meta = ql.tr.parse_copos_items_xlsx_file(xlsx)
        self.assertEqual(len(parsed_items), 2)
        self.assertEqual(meta["sheet"], "Items")
        self.assertTrue(any("Item Database" in p for p in meta["preamble"]))
        self.assertEqual(meta["rows_seen"], 2)
        self.assertEqual(parsed_items[1]["canonical_key"], ql.nz.canonical_code(new_code))
        self.assertEqual(parsed_items[1]["qty_on_hand"], 7.0)

        app = self.new_app()
        itab = app.import_tab
        self.assertEqual(itab.add_import_files([xlsx]), 1)
        itab._select_all_fields()  # explicit all-fields fixture (includes reference Qty)
        self.assertIn("XLSXIMPORT.xlsx  —  items", itab.file_list.item(0).text())
        before = {name: sha256(os.path.join(self.bdir, name))
                  for name in ("chips.db", "dairy.db")}
        # Upstream detect_kind reads the binary workbook as text -> "unknown";
        # simulate that so the .xlsx forced-item path is always exercised.
        with patch.object(ql.fmt, "detect_kind", return_value="unknown"):
            plan = app.preview_import()
        self.assertIsNotNone(plan)
        self.assertIn("CoPOS XLSX parsed=2 sheet=Items", self.log_text())
        counts = plan["counts"]
        self.assertEqual(
            (counts["matched"], counts["new"], counts["conflicts"],
             counts["duplicate_copos"]), (1, 1, 2, 0))
        entries = {e["item_code"]: e for e in plan["entries"]}
        self.assertEqual(len(plan["entries"]), 2)
        matched = entries[A_CODE]
        self.assertEqual(matched["status"], "matched")
        self.assertEqual(matched["fill"], {"brand": "KOCO", "vendor": "XLSV"})
        self.assertEqual({c["field"] for c in matched["conflicts"]}, {"price", "cost"})
        new_entry = entries[new_code]
        self.assertEqual(new_entry["status"], "new")
        self.assertEqual(new_entry["fill"]["title"], "Test XLSX Widget")
        self.assertEqual(new_entry["fill"]["category"], "Grocery")
        self.assertEqual(new_entry["fill"]["lowest_price"], 4.99)
        self.assertEqual(new_entry["fill"]["quantity_on_hand"], 7.0)
        # preview did not write local DBs or backups
        after_preview = {name: sha256(os.path.join(self.bdir, name))
                         for name in ("chips.db", "dairy.db")}
        self.assertEqual(before, after_preview)
        self.assertFalse(os.path.exists(os.path.join(self.bdir, "backups")))
        # direct upstream plan parity on a fresh staging store
        direct_store = ql.BridgeStore(os.path.join(self.tmp, "xlsx-direct.db"))
        try:
            direct_store.upsert_items(parsed_items, source_file="XLSXIMPORT.xlsx")
            catalog = ql.tr.load_local_catalog(self.bdir)
            mapping = ql.tr.MappingConfig(self.mapping_path)
            direct_plan = ql.tr.build_import_plan(parsed_items, catalog, mapping, {})
        finally:
            direct_store.close()
        self.assertEqual(direct_plan["counts"], plan["counts"])
        self.assertEqual([e["status"] for e in direct_plan["entries"]],
                         [e["status"] for e in plan["entries"]])
        self.assertEqual([e.get("fill") for e in direct_plan["entries"]],
                         [e.get("fill") for e in plan["entries"]])
        # apply defaults: fill brand/vendor on A, keep price/cost/qty, skip new
        res = app.apply_import()
        self.assertNotIn("error", res)
        self.assertEqual((res["added"], res["updated"], res["skipped"]), (0, 1, 1))
        conn = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
        conn.row_factory = sqlite3.Row
        a_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone())
        self.assertIsNone(conn.execute("SELECT * FROM products WHERE upc=?",
                                       (new_code,)).fetchone())
        conn.close()
        self.assertEqual((a_row["brand"], a_row["vendor"]), ("KOCO", "XLSV"))
        self.assertAlmostEqual(a_row["srp"], 7.99)
        self.assertAlmostEqual(a_row["cost"], 5.35)
        self.assertEqual(a_row["quantity_on_hand"], 24)
        # second pass: overwrite/qty/new + confirmation creates the XLSX item
        itab.overwrite_var.set(True)
        itab.overwrite_qty_var.set(True)
        itab.apply_new_var.set(True)
        itab.target_combo.setCurrentIndex(itab.target_combo.findText("Chips"))
        with patch.object(ql.fmt, "detect_kind", return_value="unknown"):
            plan2 = app.preview_import()
        self.assertIsNotNone(plan2)
        self.assertEqual((plan2["counts"]["matched"], plan2["counts"]["new"]), (1, 1))
        app.yes_answer = True
        res2 = itab._apply_clicked()
        self.assertNotIn("error", res2)
        self.assertEqual((res2["added"], res2["updated"]), (1, 1))
        confirms = [c for c in self.calls if c[0] == "yesno" and "new items" in c[1]]
        self.assertTrue(confirms)
        self.assertIn("write 1 new items", confirms[-1][2])
        conn = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
        conn.row_factory = sqlite3.Row
        a_row = dict(conn.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone())
        n_row = dict(conn.execute("SELECT * FROM products WHERE upc=?",
                                  (new_code,)).fetchone())
        conn.close()
        self.assertAlmostEqual(a_row["srp"], 8.49)
        self.assertAlmostEqual(a_row["cost"], 5.00)
        self.assertEqual(a_row["quantity_on_hand"], 9)
        self.assertEqual(n_row["title"], "Test XLSX Widget")
        self.assertEqual(n_row["category"], "Grocery")
        self.assertAlmostEqual(n_row["srp"], 4.99)
        self.assertAlmostEqual(n_row["cost"], 2.50)
        self.assertEqual(n_row["quantity_on_hand"], 7)

    def test_import_xlsx_malformed_workbook_logs_error(self):
        broken = os.path.join(self.tmp, "BROKEN.xlsx")
        Path(broken).write_text("not a zip workbook", encoding="utf-8")
        app = self.new_app()
        itab = app.import_tab
        self.assertEqual(itab.add_import_files([broken]), 1)
        self.assertIn("BROKEN.xlsx  —  items", itab.file_list.item(0).text())
        plan = app.preview_import()
        self.assertIsNotNone(plan)
        self.assertEqual(plan["entries"], [])
        self.assertIn("ERROR importing BROKEN.xlsx", self.log_text())
        self.assertFalse(os.path.exists(os.path.join(self.bdir, "backups")))
        # a healthy workbook staged afterwards still previews normally
        healthy = os.path.join(self.tmp, "HEALTHY.xlsx")
        write_xlsx_workbook(healthy, [
            ["UPC/PLU", "Description", "Unit SRP", "Inventory QOH", "Active (Y/N)"],
            [ql.nz.make_gtin("999000302"), "Test XLSX Healthy", "3.99", "2", "Y"],
        ])
        self.assertEqual(itab.add_import_files([healthy]), 1)
        plan2 = app.preview_import()
        self.assertEqual(plan2["counts"]["new"], 1)
        self.assertEqual(len(plan2["entries"]), 1)


# ---------------------------------------------------------------------------
# Amend CoPOS DB tab + backups
# ---------------------------------------------------------------------------
@unittest.skipIf(ql.AMEND is None, "optional upstream copos_amend module unavailable")
class AmendTabTests(BridgeFixture):
    def test_amend_preview_parity_ack_guard_and_apply(self):
        app = self.new_app()
        atab = app.amend_tab
        self.assertEqual(atab.db_edit.text(), self.copos_db)
        target = self.make_amend_target()
        source = self.write_pricing_file()
        atab.set_amend_file(source)
        self.assertIn("IPTMP price file", atab.file_info_label.text())
        self.assertIn("1 row(s)", atab.file_info_label.text())
        before = sha256(target)
        plan = atab.preview_amend()
        self.assertIsNotNone(plan)
        self.assertEqual(sha256(target), before)               # preview is read-only
        self.assertFalse(os.path.exists(os.path.join(
            os.path.dirname(target), "backups")))
        # direct upstream plan parity
        parsed = ql.AMEND.parse_amend_file(source)
        target_rows = ql.AMEND.load_copos_target_items(target)
        direct = ql.AMEND.build_amend_plan(
            parsed, target_rows, groups=["product", "pricing", "movement"],
            allow_new=False)
        self.assertEqual(direct["counts"], plan["counts"])
        self.assertEqual(plan["counts"]["update"], 1)
        self.assertEqual(plan["counts"]["changed_fields"], 3)
        self.assertEqual([e["changes"] for e in direct["entries"]],
                         [e["changes"] for e in plan["entries"]])
        self.assertEqual(atab.amend_model.rowCount(), 1)
        self.assertIn("1 update", atab.status_label.text())
        self.assertIn("update(s)", self.log_text())
        self.assertTrue(os.path.isdir(os.path.dirname(target)))  # no backup yet
        self.assertEqual([r for r in ql.bk.BackupLedger(target).records()], [])
        # ack gate
        self.assertFalse(atab.apply_btn.isEnabled())
        res0 = atab.apply_amend_clicked()
        self.assertEqual(res0, {"error": "acknowledgement required"})
        self.assertTrue(any(c[0] == "warning" for c in self.calls))
        self.assertEqual(sha256(target), before)
        # ack enables Apply; declining confirmation cancels
        atab.amend_ack_var.set(True)
        self.assertTrue(atab.apply_btn.isEnabled())
        app.yes_answer = False
        res_cancel = atab.apply_amend_clicked()
        self.assertEqual(res_cancel, {"error": "cancelled"})
        self.assertIn("Amend cancelled — no changes written.", self.log_text())
        self.assertEqual(sha256(target), before)
        # confirm -> applies with backup and updates the DB
        app.yes_answer = True
        res = atab.apply_amend_clicked()
        self.assertNotIn("error", res)
        self.assertEqual((res["updated"], res["added"]), (1, 0))
        self.assertTrue(os.path.isdir(res["backup_dir"]))
        row = item_row(target, "012000161001")
        self.assertAlmostEqual(row["unit_cost"], 3.50)
        self.assertAlmostEqual(row["unit_srp"], 6.49)
        self.assertAlmostEqual(row["qty_case"], 12.0)
        self.assertEqual(row["vendor_code"], "OLD")
        self.assertEqual(row["rev"], 4)
        self.assertFalse(atab.apply_btn.isEnabled())
        self.assertIsNone(atab.amend_plan)
        self.assertIn("Applied: 1 updated", atab.status_label.text())
        ledger = ql.bk.BackupLedger(target)
        rec = ledger.get(res["backup_id"])
        self.assertIsNotNone(rec)
        self.assertEqual((rec["kind"], rec["status"]), ("amend-copos", "applied"))
        infos = [c for c in self.calls if c[0] == "info" and c[1] == "CoPOS database amended"]
        self.assertEqual(len(infos), 1)
        self.assertIn("Updated 1 item(s)", infos[0][2])

    def test_amend_apply_parity_two_dbs_and_movement_sale_files(self):
        target1 = self.make_amend_target()
        target2 = os.path.join(self.tmp, "copos-direct.db")
        shutil.copyfile(target1, target2)
        app = self.new_app()
        atab = app.amend_tab
        movement = self.write_movement_file()
        atab.file_edit.setText(movement)
        atab.preview_amend()
        atab.amend_ack_var.set(True)
        app.yes_answer = True
        res_ui = atab.apply_amend_clicked()
        self.assertNotIn("error", res_ui)
        self.assertEqual(res_ui["updated"], 1)
        # direct upstream apply on the copy
        parsed = ql.AMEND.parse_amend_file(movement)
        plan_d = ql.AMEND.build_amend_plan(
            parsed, ql.AMEND.load_copos_target_items(target2),
            groups=["product", "pricing", "movement"], allow_new=False)
        res_d = ql.AMEND.apply_copos_amend(plan_d, target2)
        self.assertEqual(res_d["updated"], res_ui["updated"])
        row_ui = item_row(target1, "012000161001")
        row_d = item_row(target2, "012000161001")
        for key in ("sales_6mo", "date_last_sold", "date_added", "unit_srp",
                    "unit_cost", "vendor_code", "rev"):
            self.assertEqual(row_ui[key], row_d[key], key)
        self.assertAlmostEqual(row_ui["sales_6mo"], 99.0)
        self.assertEqual(row_ui["date_last_sold"], "2026-12-20")
        self.assertEqual(row_ui["date_added"], "2026-12-16")
        # sale file on the UI target
        sale = self.write_sale_file()
        atab.set_amend_file(sale)
        self.assertIn("Sale file", atab.file_info_label.text())
        plan = atab.preview_amend()
        self.assertIsNotNone(plan)
        # price columns changed by movement are overwritten? sale only touches sale fields
        atab.amend_ack_var.set(True)
        res_sale = atab.apply_amend_clicked()
        self.assertNotIn("error", res_sale)
        row = item_row(target1, "012000161001")
        self.assertAlmostEqual(row["sale_price"], 4.49)
        self.assertAlmostEqual(row["sale_cost"], 2.0)
        self.assertEqual(row["sale_starts"], "2026-12-19")
        self.assertEqual(row["sale_ends"], "2026-12-25")
        ledger = ql.bk.BackupLedger(target1)
        amends = [r for r in ledger.records() if r.get("kind") == "amend-copos"]
        self.assertGreaterEqual(len(amends), 2)

    def test_amend_groups_new_item_guard_and_no_changes(self):
        app = self.new_app()
        atab = app.amend_tab
        target = self.make_amend_target()
        # items file: one existing update + one new item, product+pricing groups
        base = {k: "" for k in ql.AMEND.ALL_AMEND_FIELDS}
        base.update({"code": "012000161001", "description": "Cheerios New",
                     "unit_srp": "6.99", "active": "", "taxable": "",
                     "vendor_code": ""})
        new = dict(base, code="099999999999", description="Brand New Item",
                   unit_srp="7.99", unit_cost="3.00", active="Y", food_item="Y")
        items_path = os.path.join(self.tmp, "ITEMS001.TXT")
        ql.fmt.write_table_file(items_path, ql.fmt.ITEM_COLUMNS, [base, new])
        atab.set_amend_file(items_path)
        plan = atab.preview_amend()
        self.assertEqual((plan["counts"]["update"], plan["counts"]["new"]), (1, 1))
        entry = next(e for e in plan["entries"] if e["status"] == "update")
        for field in ("active", "taxable", "vendor_code"):
            self.assertNotIn(field, entry["fields"])
        # allow-new off: apply updates only the existing row
        atab.amend_ack_var.set(True)
        app.yes_answer = True
        res = atab.apply_amend_clicked()
        self.assertEqual((res["updated"], res["added"]), (1, 0))
        row = item_row(target, "012000161001")
        self.assertEqual((row["active"], row["taxable"]), ("Y", "Y2"))
        self.assertAlmostEqual(row["unit_srp"], 6.99)
        self.assertEqual(item_row(target, "099999999999"), {})
        # allow-new on: toggling clears the plan; preview + ack + apply inserts it
        atab.amend_allow_new_var.set(True)
        self.assertIsNone(atab.amend_plan)
        self.assertIn("Preview reset", atab.status_label.text())
        plan2 = atab.preview_amend()
        self.assertTrue(plan2["allow_new"])
        self.assertEqual(plan2["counts"]["new"], 1)
        atab.amend_ack_var.set(True)
        res2 = atab.apply_amend_clicked()
        self.assertEqual((res2["updated"], res2["added"]), (0, 1))
        created = item_row(target, "099999999999")
        self.assertEqual(created["description"], "Brand New Item")
        self.assertAlmostEqual(created["unit_srp"], 7.99)
        self.assertEqual(created["active"], "Y")
        # no changes to apply: pricing file with identical values
        atab.amend_allow_new_var.set(False)
        same = self.write_pricing_file(
            name="IPTMP-SAME.TXT", unit_cost="3.25", unit_srp="6.99", qty_case="")
        atab.set_amend_file(same)
        plan3 = atab.preview_amend()
        self.assertEqual(plan3["counts"]["update"], 0)
        atab.amend_ack_var.set(True)
        count_before = len(ql.bk.BackupLedger(target).records())
        res3 = atab.apply_amend_clicked()
        self.assertEqual(res3["updated"], 0)
        self.assertEqual(res3["added"], 0)
        self.assertEqual(len(ql.bk.BackupLedger(target).records()), count_before)
        self.assertTrue(any(c[0] == "info" and "no changes to apply" in c[2].lower()
                            for c in self.calls))
        self.assertIn("no changes to apply", self.log_text())

    def test_amend_validation_errors_and_module_unavailable(self):
        app = self.new_app()
        atab = app.amend_tab
        target = self.make_amend_target()
        # missing file / missing target / invalid groups / unsupported file
        atab.file_edit.setText("")
        self.assertIsNone(atab.preview_amend())
        self.assertEqual(atab.status_label.text(), "Choose a CoPOS export file first.")
        atab.file_edit.setText(self.write_pricing_file())
        atab.db_edit.setText("")
        self.assertIsNone(atab.preview_amend())
        self.assertEqual(atab.status_label.text(), "Choose a target CoPOS database first.")
        atab.db_edit.setText(target)
        for box in atab.group_checks.values():
            box.setChecked(False)
        self.assertIsNone(atab.preview_amend())
        self.assertIn("Select at least one amend field group", atab.status_label.text())
        for key, box in atab.group_checks.items():
            box.setChecked(key != "stock")
        junk = os.path.join(self.tmp, "NOTES.TXT")
        Path(junk).write_text("not a copos file\n", encoding="utf-8")
        atab.set_amend_file(junk)
        self.assertIn("Unsupported CoPOS amend file kind", atab.file_info_label.text())
        self.assertIsNone(atab.preview_amend())
        self.assertTrue(any(c[0] == "error" and c[1] == "Amend preview failed"
                            for c in self.calls))
        # missing module -> tab disabled with explanatory message, no crash
        amend_mod = ql.AMEND
        try:
            ql.AMEND = None
            ql.AMEND_ERROR = "simulated missing module"
            self.assertFalse(app.refresh_amend_availability())
            self.assertFalse(atab.available)
            self.assertFalse(atab.body.isEnabled())
            self.assertIn("unavailable", atab.warning_label.text())
            self.assertIn("simulated missing module", atab.warning_label.text())
            self.assertIsNone(atab.preview_amend())
            self.assertIn("unavailable", atab.status_label.text())
            self.assertEqual(atab.apply_amend_clicked(),
                             {"error": "copos_amend module unavailable"})
            # other tabs still work
            self.assertIsNotNone(app.reload_export_preview())
            self.assertIn("Loaded 8 barcode-inventory products", self.log_text())
        finally:
            ql.AMEND = amend_mod
            ql.AMEND_ERROR = ""
        self.assertTrue(app.refresh_amend_availability())
        self.assertTrue(atab.available)
        self.assertTrue(atab.body.isEnabled())
        self.assertEqual(atab.warning_label.text(), atab.WARNING_TEXT)
        self.assertIn("PERMANENT CoPOS DATABASE UPDATE", atab.warning_label.text())


class BackupsTests(BridgeFixture):
    def test_backups_dialog_list_restore_delete_and_prune(self):
        app = self.new_app()
        db_path = os.path.join(self.bdir, "chips.db")
        ledger = ql.bk.BackupLedger(self.bdir)
        rec = ledger.create("import-items", db_path, [db_path],
                            summary={"added": 1, "updated": 2})
        # modify the database, then restore from the dialog
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE products SET title='Changed Title' WHERE upc=?", (A_CODE,))
        conn.commit()
        conn.close()
        dialog = BackupsDialog(app, self.bdir)
        self.assertIsInstance(dialog, BackupsDialog)
        self.assertEqual(dialog.model.rowCount(), 1)
        self.assertEqual(dialog.model.rows[0]["id"], rec["id"])
        self.assertEqual(dialog.model.rows[0]["kind"], "import-items")
        self.assertIn("1 backup(s)", dialog.status_label.text())
        self.assertEqual(dialog.model.columnCount(), 7)
        # no selection -> info, nothing restored
        self.assertIsNone(dialog.restore_selected(confirm=False))
        self.assertTrue(any(c[0] == "info" and c[1] == "CoPOS Import Backups"
                            for c in self.calls))
        self.assertTrue(dialog.select_backup(rec["id"]))
        self.assertEqual(dialog.selected_record()["id"], rec["id"])
        result = dialog.restore_selected(confirm=False)
        self.assertTrue(result and result["restored"])
        conn = sqlite3.connect(db_path)
        title = conn.execute("SELECT title FROM products WHERE upc=?", (A_CODE,)).fetchone()[0]
        conn.close()
        self.assertEqual(title, "Coca-Cola 12 Pack Cans 12 oz")
        self.assertIn("Restored backup", self.log_text())
        # refresh now lists the pre-restore safety snapshot as well
        records = dialog.refresh()
        self.assertEqual(len(records), 2)
        self.assertEqual(dialog.model.rowCount(), 2)
        # delete selected snapshot (directory removed, ledger row kept as history)
        target_rec = next(r for r in records if r["id"] == rec["id"])
        self.assertTrue(dialog.select_backup(rec["id"]))
        deleted = dialog.delete_selected(confirm=False)
        self.assertTrue(deleted and deleted["ok"])
        self.assertFalse(os.path.isdir(target_rec["backup_dir"]))
        self.assertIsNotNone(ledger.get(rec["id"]).get("deleted_at"))
        dialog.refresh()
        self.assertEqual(dialog.model.rowCount(), 1)
        self.assertIn("Deleted CoPOS import backup", self.log_text())
        # prune: add 22 pre-restore snapshots, keep newest 20 per target
        for index in range(22):
            ledger.create("pre-restore", db_path, [db_path],
                          summary={"index": index}, event="pre-restore")
        before = [r for r in ledger.records(include_pruned=False)
                  if r.get("event") in ("import", "pre-restore")]
        self.assertEqual(len(before), 23)
        pruned = dialog.prune_old(confirm=False)
        self.assertIsNotNone(pruned)
        self.assertEqual(len(pruned), len(before) - 20)
        remaining = [r for r in ledger.records(include_pruned=False)
                     if r.get("event") in ("import", "pre-restore")]
        self.assertEqual(len(remaining), 20)
        # refresh() repopulates the count in the status label (upstream order)
        self.assertIn("20 backup(s)", dialog.status_label.text())
        self.assertIn(f"Pruned {len(pruned)} old CoPOS backup(s)", self.log_text())
        dialog.close()

    def test_backups_dialog_confirm_gating_and_header_shortcut(self):
        app = self.new_app()
        db_path = os.path.join(self.bdir, "chips.db")
        rec = ql.bk.BackupLedger(self.bdir).create(
            "import-items", db_path, [db_path], summary={"updated": 1})
        dialog = app.show_backups_dialog()
        self.assertIsInstance(dialog, BackupsDialog)
        self.assertEqual(dialog.base_dir, self.bdir)
        self.assertTrue(dialog.ledger.ledger_path.startswith(
            os.path.join(self.bdir, "backups")))
        self.assertEqual(dialog.model.rowCount(), 1)
        dialog.select_backup(rec["id"])
        app.yes_answer = False
        self.assertIsNone(dialog.restore_selected(confirm=True))
        self.assertIsNone(dialog.delete_selected(confirm=True))
        self.assertIsNone(dialog.prune_old(confirm=True))
        self.assertTrue(os.path.isdir(rec["backup_dir"]))
        self.assertIsNotNone(dialog.ledger.get(rec["id"]))
        # amend-tab Backups… targets the CoPOS DB directory
        self.make_amend_target()
        dlg2 = app.amend_tab.show_backups()
        self.assertEqual(dlg2.base_dir, self.copos_db)
        self.assertTrue(dlg2.ledger.ledger_path.startswith(
            os.path.join(os.path.dirname(self.copos_db), "backups")))
        dlg2.close()
        dialog.close()

    def test_amend_backup_appears_in_backups_dialog_and_restores(self):
        app = self.new_app()
        atab = app.amend_tab
        target = self.make_amend_target()
        original_cost = 3.25
        source = self.write_pricing_file()
        atab.set_amend_file(source)
        atab.preview_amend()
        atab.amend_ack_var.set(True)
        app.yes_answer = True
        res = atab.apply_amend_clicked()
        self.assertNotIn("error", res)
        dialog = app.show_backups_dialog(base_dir=target)
        self.assertEqual(dialog.model.rowCount(), 1)
        self.assertEqual(dialog.model.rows[0]["id"], res["backup_id"])
        self.assertEqual(dialog.model.rows[0]["kind"], "amend-copos")
        restored = dialog.restore_id(res["backup_id"], confirm=True)
        self.assertTrue(restored and restored["restored"])
        row = item_row(target, "012000161001")
        self.assertAlmostEqual(row["unit_cost"], original_cost)
        self.assertAlmostEqual(row["unit_srp"], 5.99)
        self.assertIsNone(row["qty_case"])
        self.assertTrue(any(c[0] == "yesno" and "Restore CoPOS import backup" in c[1]
                            for c in self.calls))
        dialog.close()


class TkParityFeatureMapTests(BridgeFixture):
    """Feature-map tests cross-checked against upstream ``copos-bridge/bridge_app.py``."""

    def test_tab_buttons_match_upstream(self):
        app = self.new_app()

        def texts(widget):
            return [b.text() for b in widget.findChildren(QPushButton)]

        export = texts(app.export_tab)
        for label in ("DB file…", "Folder…", "Sim DB", "Reload", "Browse…",
                      "Auto-map new", "Reset auto codes", "Edit selected mapping…",
                      "Preview conversion", "Generate CoPOS files…", "Save ZIP…",
                      "Add files to import"):
            self.assertIn(label, export)
        imp = texts(app.import_tab)
        for label in ("Folder…", "DB file…", "Barcode DBs", "Reload", "Add files…",
                      "Remove selected", "Clear", "Preview import", "Apply import",
                      "Vendors only", "Costs only", "Prices only", "All fields",
                      "Compare counts", "Apply counts"):
            self.assertIn(label, imp)
        amend = texts(app.amend_tab)
        for label in ("DB file…", "Sim DB", "Backups…", "Choose file…",
                      "Preview amendment", "Apply amendment to CoPOS DB"):
            self.assertIn(label, amend)
        self.assertIn("Backups…", texts(app))

    def test_mapping_double_click_opens_dialog(self):
        app = self.new_app()
        tab = app.export_tab
        idx = tab.map_model.index_of_key("Beverages")
        self.assertGreaterEqual(idx, 0)
        tab.map_view.selectRow(idx)
        tab.map_view.doubleClicked.emit(tab.map_model.index(idx, 0))
        QT.processEvents()
        dialog = tab.mapping_dialog
        self.assertIsNotNone(dialog)
        self.assertIsInstance(dialog, MappingDialog)
        self.assertEqual(dialog.category, "Beverages")
        self.assertEqual(dialog.code_edit.text(), "BEV")
        self.assertEqual(dialog.department_edit.text(), "1")
        dialog.reject()
        # double-click with no selected row only logs the upstream hint
        tab.map_view.clearSelection()
        tab.map_view.setCurrentIndex(tab.map_model.index(-1, -1))
        before = len(self.log_text())
        tab.map_view.doubleClicked.emit(tab.map_model.index(0, 0))
        self.assertIn("Select a category row", self.log_text()[before:])

    def test_browse_buttons_and_shortcuts(self):
        app = self.new_app()
        tab = app.export_tab
        other_dir = os.path.join(self.tmp, "other-databases")
        shutil.copytree(self.bdir, other_dir)
        with patch.object(QFileDialog, "getExistingDirectory", return_value=other_dir):
            tab._browse_barcode_dir()
        self.assertEqual(app.barcode_dir, other_dir)
        self.assertEqual(tab.barcode_edit.text(), other_dir)
        self.assertEqual(app.import_tab.barcode_edit.text(), other_dir)
        db_file = os.path.join(self.bdir, "chips.db")
        with patch.object(QFileDialog, "getOpenFileName", return_value=(db_file, "")):
            tab._browse_database_file()
        self.assertEqual(app.barcode_dir, db_file)
        self.assertEqual(tab.barcode_edit.text(), db_file)
        other_mapping = os.path.join(self.tmp, "other-mapping.json")
        shutil.copyfile(self.mapping_path, other_mapping)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(other_mapping, "")):
            tab._browse_mapping_file()
        self.assertEqual(app.mapping_path, other_mapping)
        self.assertEqual(app.mapping.path, other_mapping)
        self.assertEqual(tab.mapping_edit.text(), other_mapping)
        with patch.object(ql, "sim_db_path", return_value=db_file):
            tab._use_sim_db()
        self.assertEqual(app.barcode_dir, db_file)
        with patch.object(ql, "default_barcode_databases_dir", return_value=self.bdir):
            tab._use_barcode_folder()
        self.assertEqual(app.barcode_dir, self.bdir)
        self.assertEqual(tab.barcode_edit.text(), self.bdir)
        # output folder browse + ZIP save dialog path
        out_dir = os.path.join(self.tmp, "browsed-out")
        os.makedirs(out_dir, exist_ok=True)
        with patch.object(QFileDialog, "getExistingDirectory", return_value=out_dir):
            tab._browse_out_dir()
        self.assertEqual(tab.out_edit.text(), out_dir)
        manifest = tab.generate_export(out_dir, prefix="777")
        self.assertNotIn("error", manifest)
        zip_target = os.path.join(self.tmp, "browsed-export.zip")
        with patch.object(QFileDialog, "getSaveFileName", return_value=(zip_target, "")):
            tab._save_zip_clicked()
        self.assertTrue(os.path.isfile(zip_target))
        with zipfile.ZipFile(zip_target) as archive:
            self.assertIn("ITEMS777.TXT", archive.namelist())
        # import tab source pickers + Add files
        itab = app.import_tab
        import_dir = os.path.join(self.tmp, "import-databases")
        shutil.copytree(self.bdir, import_dir)
        with patch.object(QFileDialog, "getExistingDirectory", return_value=import_dir):
            itab._browse_barcode_dir()
        self.assertEqual(app.barcode_dir, import_dir)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(db_file, "")):
            itab._browse_database_file()
        self.assertEqual(app.barcode_dir, db_file)
        items_file = self.write_dirty_items()
        with patch.object(QFileDialog, "getOpenFileNames",
                          return_value=([items_file], "")):
            itab._add_files_clicked()
        self.assertEqual(itab.import_files, [os.path.abspath(items_file)])
        with patch.object(ql, "default_barcode_databases_dir", return_value=self.bdir):
            itab._use_barcode_folder()
        self.assertEqual(app.barcode_dir, self.bdir)

    def test_amend_pickers_and_sim_db_shortcut(self):
        app = self.new_app()
        atab = app.amend_tab
        target = self.make_amend_target()
        other_db = os.path.join(self.tmp, "other-copos.db")
        shutil.copyfile(target, other_db)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(other_db, "")):
            atab._choose_amend_target()
        self.assertEqual(atab.db_edit.text(), other_db)
        # missing simulator DB -> logged, current target unchanged
        missing = os.path.join(self.tmp, "missing-sim.db")
        before = len(self.log_text())
        with patch.object(ql, "sim_db_path", return_value=missing):
            atab._use_sim_db_amend()
        self.assertEqual(atab.db_edit.text(), other_db)
        self.assertIn("Simulator database not found", self.log_text()[before:])
        with patch.object(ql, "sim_db_path", return_value=other_db):
            atab._use_sim_db_amend()
        self.assertEqual(atab.db_edit.text(), other_db)
        pricing = self.write_pricing_file()
        with patch.object(QFileDialog, "getOpenFileName", return_value=(pricing, "")):
            atab._choose_amend_file()
        self.assertEqual(atab.file_edit.text(), pricing)
        self.assertIn("IPTMP price file", atab.file_info_label.text())
        # cancelling the file dialog keeps the current selection
        with patch.object(QFileDialog, "getOpenFileName", return_value=("", "")):
            atab._choose_amend_file()
        self.assertEqual(atab.file_edit.text(), pricing)

    def test_copos_db_source_disables_target_combo(self):
        app = self.new_app()
        sim_db = os.path.join(self.tmp, "copos-sim.db")
        make_copos_items_db(sim_db, [
            {"code": ql.nz.make_gtin("999000401"), "description": "Test Sim Item",
             "unit_srp": 2.99, "unit_cost": 1.00, "qty_on_hand": 4, "active": "Y"},
        ])
        app.set_barcode_dir(sim_db)
        itab = app.import_tab
        self.assertFalse(itab.target_combo.isEnabled())
        self.assertEqual(itab.target_combo.count(), 1)
        self.assertEqual(itab.target_combo.currentText(), "copos-sim")
        self.assertIn("CoPOS database", app.export_tab.export_status.text())
        # switching back to a barcode-inventory folder re-enables the dropdown
        app.set_barcode_dir(self.bdir)
        self.assertTrue(itab.target_combo.isEnabled())
        targets = [itab.target_combo.itemText(i) for i in range(itab.target_combo.count())]
        self.assertEqual(targets[:2], ["Chips", "Dairy"])
        self.assertIn("copos-import", targets)

    def test_cli_accepts_upstream_flag_aliases(self):
        parser = app_module.build_parser()
        mapping = os.path.join(self.tmp, "m.json")
        store = os.path.join(self.tmp, "s.db")
        args = parser.parse_args(["--barcode-dir", self.bdir, "--mapping", mapping,
                                  "--store", store])
        self.assertEqual(args.barcode_dir, self.bdir)
        self.assertEqual(args.mapping_path, mapping)
        self.assertEqual(args.store_path, store)
        resolved = app_module.resolve_paths(args)
        self.assertEqual(resolved["mapping_path"], mapping)
        self.assertEqual(resolved["store_path"], store)


# ---------------------------------------------------------------------------
# CLI + demo helpers + cross-cutting no-write guard
# ---------------------------------------------------------------------------
class CliAndHelpersTests(BridgeFixture):
    def test_cli_parser_defaults_and_overrides(self):
        parser = app_module.build_parser()
        args = parser.parse_args([])
        self.assertIsNone(args.data_dir)
        self.assertIsNone(args.barcode_dir)
        # resolve into an explicit temp data dir -> everything writable under it
        tmp_data = os.path.join(self.tmp, "cli-data")
        resolved = app_module.resolve_paths(parser.parse_args(["--data-dir", tmp_data]))
        data_dir = os.path.realpath(tmp_data)
        self.assertTrue(os.path.isdir(data_dir))
        self.assertEqual(resolved["data_dir"], data_dir)
        self.assertEqual(resolved["mapping_path"], os.path.join(data_dir, "copos-mapping.json"))
        self.assertEqual(resolved["store_path"], os.path.join(data_dir, "copos-bridge.db"))
        self.assertEqual(resolved["barcode_dir"], os.path.join(data_dir, "demo-databases"))
        self.assertEqual(resolved["copos_db"],
                         os.path.join(data_dir, "demo-copos", "copos-sim.db"))
        for key in ("mapping_path", "store_path", "barcode_dir", "copos_db"):
            self.assertTrue(resolved[key].startswith(data_dir + os.sep), key)
            self.assertNotIn(str(ql.UPSTREAM), resolved[key])
        # explicit flags win
        explicit = app_module.resolve_paths(parser.parse_args([
            "--data-dir", tmp_data,
            "--barcode-dir", os.path.join(self.tmp, "db"),
            "--mapping-path", os.path.join(self.tmp, "m.json"),
            "--store-path", os.path.join(self.tmp, "s.db"),
            "--copos-db", os.path.join(self.tmp, "c.db"),
        ]))
        self.assertEqual(explicit["barcode_dir"], os.path.join(self.tmp, "db"))
        self.assertEqual(explicit["mapping_path"], os.path.join(self.tmp, "m.json"))
        self.assertEqual(explicit["store_path"], os.path.join(self.tmp, "s.db"))
        self.assertEqual(explicit["copos_db"], os.path.join(self.tmp, "c.db"))

    def test_prepare_demo_helpers_use_sqlite_backup_read_only(self):
        source_dir = os.path.join(self.tmp, "upstream-databases")
        os.makedirs(source_dir, exist_ok=True)
        shutil.copyfile(os.path.join(self.bdir, "chips.db"),
                        os.path.join(source_dir, "chips.db"))
        shutil.copyfile(os.path.join(self.bdir, "dairy.db"),
                        os.path.join(source_dir, "dairy.db"))
        Path(os.path.join(source_dir, "order.json")).write_text(
            json.dumps(["Chips", "Dairy"]), encoding="utf-8")
        source_hashes = {name: sha256(os.path.join(source_dir, name))
                         for name in ("chips.db", "dairy.db")}
        demo_dir = os.path.join(self.tmp, "demo-databases")
        copied = ql.prepare_demo_databases(demo_dir, source_dir=source_dir)
        self.assertEqual(copied, 2)
        self.assertEqual(sorted(os.listdir(demo_dir)),
                         ["chips.db", "dairy.db", "order.json"])
        self.assertEqual(db_rows(os.path.join(demo_dir, "chips.db")),
                         db_rows(os.path.join(source_dir, "chips.db")))
        self.assertEqual(json.loads(read(os.path.join(demo_dir, "order.json"))),
                         ["Chips", "Dairy"])
        after_source = {name: sha256(os.path.join(source_dir, name))
                        for name in ("chips.db", "dairy.db")}
        self.assertEqual(source_hashes, after_source)          # sources untouched
        # mapping seed copy
        dest_mapping = os.path.join(self.tmp, "demo-mapping.json")
        self.assertTrue(ql.prepare_demo_mapping(dest_mapping, source_path=self.mapping_path))
        self.assertEqual(read(dest_mapping), read(self.mapping_path))
        self.assertFalse(ql.prepare_demo_mapping(
            os.path.join(self.tmp, "demo2.json"),
            source_path=os.path.join(self.tmp, "nope.json")))
        # copos DB demo copy via sqlite backup
        dest_copos = os.path.join(self.tmp, "demo-copos", "copos-sim.db")
        self.assertTrue(ql.prepare_demo_copos_db(
            dest_copos, source_path=os.path.join(self.bdir, "chips.db")))
        self.assertEqual(db_rows(dest_copos),
                         db_rows(os.path.join(self.bdir, "chips.db")))
        self.assertEqual(sha256(os.path.join(self.bdir, "chips.db")),
                         source_hashes["chips.db"])
        self.assertFalse(ql.prepare_demo_copos_db(
            os.path.join(self.tmp, "x.db"),
            source_path=os.path.join(self.tmp, "no-such.db")))
        self.assertEqual(ql.prepare_demo_databases(
            os.path.join(self.tmp, "none"),
            source_dir=os.path.join(self.tmp, "missing")), 0)

    def test_previews_never_write_local_dbs_or_amend_target(self):
        app = self.new_app()
        target = self.make_amend_target()
        local_before = {name: sha256(os.path.join(self.bdir, name))
                        for name in ("chips.db", "dairy.db")}
        amend_before = sha256(target)
        mapping_before = read(self.mapping_path)
        # 1. export preview + scope change
        app.reload_export_preview()
        app.set_database_scope("chips", False)
        app.set_database_scope("chips", True)
        # 2. import preview (stages into the staging store only)
        items_file = self.write_dirty_items()
        app.add_import_files([items_file])
        app.preview_import()
        # 3. counts compare preview
        counts_file = self.write_counts()
        app.add_import_files([counts_file])
        app.preview_import()
        app.compare_counts_preview()
        # 4. amend preview
        atab = app.amend_tab
        atab.set_amend_file(self.write_pricing_file())
        self.assertIsNotNone(atab.preview_amend())
        local_after = {name: sha256(os.path.join(self.bdir, name))
                       for name in ("chips.db", "dairy.db")}
        self.assertEqual(local_before, local_after)
        self.assertEqual(amend_before, sha256(target))
        self.assertFalse(os.path.exists(os.path.join(self.bdir, "backups")))
        self.assertFalse(os.path.exists(os.path.join(
            os.path.dirname(target), "backups")))
        self.assertTrue(os.path.isfile(self.store_path))
        self.assertEqual(mapping_before, read(self.mapping_path))  # preview didn't save mapping
        # mapping-only actions do write the mapping JSON, never the databases
        app.set_mapping_entry("Beverages", code="BEVA")
        app.export_tab._automap_categories()
        self.assertNotEqual(mapping_before, read(self.mapping_path))
        local_after2 = {name: sha256(os.path.join(self.bdir, name))
                        for name in ("chips.db", "dairy.db")}
        self.assertEqual(local_before, local_after2)



class UiEnhancementTests(BridgeFixture):
    def test_status_pills_copy_and_toast_on_tabs(self):
        from PySide6.QtCore import Qt
        from suiteqt.widgets import StatusPillDelegate
        from suiteqt.tableview import copy_selection, notify
        app = self.new_app()
        itab = app.import_tab
        atab = app.amend_tab
        # status columns render as pills and tables have copy helpers
        self.assertIsInstance(itab.import_view.itemDelegateForColumn(0),
                              StatusPillDelegate)
        self.assertIsInstance(atab.amend_view.itemDelegateForColumn(0),
                              StatusPillDelegate)
        for view in (itab.import_view, atab.amend_view,
                     app.export_tab.preview_view, app.export_tab.map_view):
            self.assertTrue(hasattr(view, "_suite_copy_shortcut"))
            self.assertEqual(view.contextMenuPolicy(),
                             Qt.ContextMenuPolicy.CustomContextMenu)
        # context menu copy helper returns TSV for the current row
        itab.import_model.set_rows([
            {"key": "k1", "status": "new", "tag": "new", "code": "999000000001",
             "description": "Test Item", "our_title": "", "their_title": "Test Item",
             "our_vendor": "", "their_vendor": "V1", "our_price": "", "their_price": "1.00",
             "our_cost": "", "their_cost": "0.50", "our_cat": "",
             "their_cat": "CAT", "action": "create in target database"},
        ])
        itab.import_view.selectRow(0)
        tsv = copy_selection(itab.import_view)
        self.assertTrue(tsv.startswith("new\t999000000001"))
        # non-blocking toast works over tab widgets
        lab = notify(itab, "Preview ready: 1 matched", kind="info", ms=100)
        self.assertIsNotNone(lab)
        self.assertEqual(lab.text(), "Preview ready: 1 matched")
        self.assertFalse(lab.isHidden())



    def test_import_reload_uses_import_tab_path_and_syncs_both_tabs(self):
        import shutil
        app = self.new_app()
        itab = app.import_tab
        other_dir = os.path.join(self.tmp, "other-import-databases")
        shutil.copytree(self.bdir, other_dir)
        itab.barcode_edit.setText(other_dir)
        itab._reload_barcode_dir()
        self.assertEqual(app.barcode_dir, other_dir)
        self.assertEqual(itab.barcode_edit.text(), other_dir)
        self.assertEqual(app.export_tab.barcode_edit.text(), other_dir)
        self.assertTrue(itab.scope_boxes.boxes)
        self.assertEqual(itab.target_combo.count() >= 1, True)



    def test_bridge_tables_sort_on_header_click_and_amend_status_override(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QTableView
        from suiteqt.models import ListTableModel
        from qt_models import MAPPING_COLUMNS, configure_app_table
        from amend_tab import AmendTab
        rows = [
            {"key": "zeta", "category": "Zeta", "code": "03",
             "department": "3", "description": "Z", "random_weight": "N",
             "vendor": "", "cost": "10.00", "price": "2.00"},
            {"key": "alpha", "category": "Alpha", "code": "01",
             "department": "1", "description": "A", "random_weight": "N",
             "vendor": "", "cost": "9.50", "price": "1.50"},
            {"key": "beta", "category": "Beta", "code": "02",
             "department": "2", "description": "B", "random_weight": "N",
             "vendor": "", "cost": "100.00", "price": "12.00"},
        ]
        model = ListTableModel(MAPPING_COLUMNS, rows)
        view = QTableView()
        view.show()
        configure_app_table(view, model, MAPPING_COLUMNS)
        header = view.horizontalHeader()
        cat_idx = next(i for i, c in enumerate(MAPPING_COLUMNS) if c.key == "category")
        cost_idx = next(i for i, c in enumerate(MAPPING_COLUMNS) if c.key == "cost")
        header.sectionClicked.emit(cat_idx)
        self.assertEqual([r["category"] for r in model.rows],
                         ["Alpha", "Beta", "Zeta"])
        self.assertEqual(header.sortIndicatorSection(), cat_idx)
        self.assertEqual(header.sortIndicatorOrder(),
                         Qt.SortOrder.AscendingOrder)
        header.sectionClicked.emit(cat_idx)
        self.assertEqual([r["category"] for r in model.rows],
                         ["Zeta", "Beta", "Alpha"])
        self.assertEqual(header.sortIndicatorOrder(),
                         Qt.SortOrder.DescendingOrder)
        # numeric sorting for prices/costs ("9.50" < "10.00" < "100.00")
        header.sectionClicked.emit(cost_idx)
        self.assertEqual([r["cost"] for r in model.rows],
                         ["9.50", "10.00", "100.00"])
        # every bridge app table is click-sortable
        app = self.new_app()
        for v in (app.export_tab.map_view, app.export_tab.preview_view,
                  app.import_tab.import_view, app.amend_tab.amend_view):
            self.assertTrue(v.horizontalHeader().sectionsClickable())
            self.assertTrue(v.horizontalHeader().isSortIndicatorShown())
        # amend status can be set directly by callers (no "Preview reset" flash)
        tab = AmendTab(app)
        applied = "Applied: 1 updated · 0 added — backup saved x"
        tab.clear_amend_plan(status=applied)
        self.assertEqual(tab.status_label.text(), applied)
        tab.clear_amend_plan()
        self.assertIn("Preview reset", tab.status_label.text())



    def test_drag_drop_import_mapping_guard_and_window_state(self):
        from PySide6.QtCore import QMimeData, QUrl
        from PySide6.QtWidgets import QMessageBox
        from qt_dialogs import MappingDialog

        class FakeDrop:
            def __init__(self, mime):
                self._mime = mime
                self.accepted = False
                self.ignored = False

            def mimeData(self):
                return self._mime

            def acceptProposedAction(self):
                self.accepted = True

            def ignore(self):
                self.ignored = True

        app = self.new_app()
        itab = app.import_tab
        p_items = self.write_dirty_items()
        p_pricing = self.write_pricing_file()
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(p_items), QUrl.fromLocalFile(p_pricing)])
        enter = FakeDrop(mime)
        itab.dragEnterEvent(enter)
        self.assertTrue(enter.accepted)
        drop = FakeDrop(mime)
        itab.dropEvent(drop)
        self.assertTrue(drop.accepted)
        self.assertEqual(len(itab.import_files), 2)
        self.assertIn(os.path.basename(p_items), [os.path.basename(x) for x in itab.import_files])
        # dropping on the window switches to Import and adds the file
        app.tabs.setCurrentWidget(app.export_tab)
        p_counts = self.write_counts()
        mime2 = QMimeData()
        mime2.setUrls([QUrl.fromLocalFile(p_counts)])
        drop2 = FakeDrop(mime2)
        app.dropEvent(drop2)
        self.assertTrue(drop2.accepted)
        self.assertIs(app.tabs.currentWidget(), itab)
        self.assertIn(os.path.basename(p_counts), [os.path.basename(x) for x in itab.import_files])
        # invalid mime ignored
        bad = FakeDrop(QMimeData())
        itab.dragEnterEvent(bad)
        self.assertTrue(bad.ignored)
        # MappingDialog dirty guard
        dlg = MappingDialog(app, "Beverages", {
            "code": "BEVA", "description": "Beverages", "department": "3",
            "random_weight": "N", "margin": "", "vendor": "",
            "cost": "", "price": ""})
        dlg.show()
        dlg.code_edit.setText("NEWCODE")
        self.assertTrue(dlg.is_dirty())
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.No) as q:
            dlg.reject()
            q.assert_called_once()
            self.assertTrue(dlg.isVisible())
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes):
            dlg.reject()
            self.assertFalse(dlg.isVisible())
        self.assertIsNotNone(app._window_state)



    def test_bridge_help_diagnostics_and_tab_shortcuts(self):
        app = self.new_app()
        self.assertIn("CoPOS Bridge", app._diagnostics_text())
        self.assertIn("Mapping file:", app._diagnostics_text())
        dlg = app._show_diagnostics()
        self.assertTrue(dlg.isVisible())
        dlg.close()
        help_dlg = app._show_shortcuts_help()
        self.assertTrue(help_dlg.isVisible())
        self.assertIn("Ctrl+Tab", help_dlg.text)
        help_dlg.close()
        start = app.tabs.currentIndex()
        app.tabs.setCurrentIndex(0)
        app._bridge_shortcuts[0].activated.emit()
        self.assertEqual(app.tabs.currentIndex(), 1)
        app._bridge_shortcuts[1].activated.emit()
        self.assertEqual(app.tabs.currentIndex(), 0)

    def test_activity_log_collapsible_and_theme_aware_warning(self):
        app = self.new_app()
        self.assertFalse(app.activity.is_collapsed())
        self.assertFalse(app.activity.edit.isHidden())
        self.assertEqual(app.amend_tab.warning_label.objectName(), "warnText")
        app.activity.toggle()
        self.assertTrue(app.activity.is_collapsed())
        self.assertTrue(app.activity.edit.isHidden())
        self.assertEqual(app.activity.toggle_btn.text(), "Show log")
        app.activity.log("collapsed note", timestamp=False)
        self.assertIn("collapsed note", app.activity.text())
        app.activity.toggle()
        self.assertFalse(app.activity.is_collapsed())
        self.assertFalse(app.activity.edit.isHidden())


if __name__ == "__main__":
    unittest.main()


class DailyCloseSellByTabTests(BridgeFixture):
    def _make_sources(self):
        from datetime import date, timedelta
        self.daily_bdir = os.path.join(self.tmp, "daily-dbs")
        make_products_db(os.path.join(self.daily_bdir, "produce.db"), [
            {"upc": A_CODE, "title": "Test Apples", "brand": "Brand", "vendor": "V1",
             "category": "Produce", "size": "1 LB", "srp": 2.50, "cost": 1.00,
             "shelf_stock": 4, "back_stock": 6, "quantity_on_hand": 10},
        ])
        sim_path = os.path.join(self.tmp, "daily-sim.db")
        conn = sqlite3.connect(sim_path)
        conn.executescript("""
            CREATE TABLE items (code TEXT PRIMARY KEY, description TEXT, brand_code TEXT,
                vendor_code TEXT, vendor_sku TEXT, category_code TEXT, department TEXT,
                location TEXT, pack_size TEXT, unit_cost REAL, margin REAL, unit_srp REAL,
                sale_price REAL, member_sale_price REAL, sale_starts TEXT, sale_ends TEXT,
                member_sale_starts TEXT, member_sale_ends TEXT, reorder_level REAL,
                qty_case REAL, qty_on_hand REAL, active TEXT, sales_6mo REAL,
                date_last_sold TEXT, alt_code TEXT);
            CREATE TABLE sales_headers (txn_type TEXT, sale_date TEXT, txn_no INTEGER,
                register_no TEXT, void_flag TEXT DEFAULT '', tender TEXT DEFAULT 'cash');
            CREATE TABLE sales_lines (txn_type TEXT, sale_date TEXT, txn_no INTEGER,
                line_no INTEGER, register_no TEXT, item_code TEXT, qty REAL, price_used REAL);
        """)
        conn.execute("""INSERT INTO items(code,description,brand_code,vendor_code,vendor_sku,
            category_code,department,location,pack_size,unit_cost,margin,unit_srp,sale_price,
            sale_starts,sale_ends,reorder_level,qty_case,qty_on_hand,active,sales_6mo,date_last_sold)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (A_CODE, "Test Apples", "BR", "V1", "SKU1", "PROD", "1", "A1", "1 LB",
             1.0, 60.0, 2.5, "", "", "", 2.0, 12.0, 10.0, "Y", 180.0, "2026-12-18"))
        conn.execute("INSERT INTO sales_headers(txn_type,sale_date,txn_no,register_no,void_flag) VALUES('S','2026-12-19',1,'1','')")
        conn.execute("INSERT INTO sales_lines(txn_type,sale_date,txn_no,line_no,register_no,item_code,qty,price_used) VALUES('S','2026-12-19',1,1,'1',?,2,2.5)", (A_CODE,))
        conn.commit(); conn.close()
        sp = os.path.join(self.tmp, "daily-spoilage.db")
        expiry = (date.today() + timedelta(days=5)).isoformat()
        conn = sqlite3.connect(sp)
        conn.executescript("""
            CREATE TABLE expirations (id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT NOT NULL,
                expiration_date TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0,
                source_db TEXT DEFAULT '', recorded_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                location TEXT NOT NULL DEFAULT 'backstock', entry_mode TEXT NOT NULL DEFAULT 'delivery',
                thrown_away INTEGER NOT NULL DEFAULT 0, note TEXT DEFAULT '', client_key TEXT,
                deleted INTEGER DEFAULT 0);
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        """)
        conn.execute("""INSERT INTO expirations(upc,expiration_date,quantity,location,entry_mode,
            thrown_away,recorded_at,updated_at,deleted) VALUES(?,?,10,'shelf','delivery',1,
            '2026-12-18T00:00:00Z','2026-12-19T12:00:00Z',0)""", (A_CODE, expiry))
        conn.commit(); conn.close()
        self.sim_path = sim_path
        self.spoilage_path = sp

    def test_daily_close_tab_preview_reconcile_and_apply(self):
        self._make_sources()
        app = self.new_app(barcode_dir=self.daily_bdir, copos_db=self.sim_path)
        tab = app.daily_close_tab
        tab.copos_edit.setText(self.sim_path)
        tab.spoilage_edit.setText(self.spoilage_path)
        tab.from_edit.setText("2026-12-19")
        tab.to_edit.setText("2026-12-19")
        preview = tab.preview_daily_close()
        self.assertNotIn("error", preview)
        self.assertEqual(preview["source"], "copos-db")
        self.assertEqual(preview["totals"]["matched"], 1)
        self.assertEqual(preview["totals"]["updates"], 1)
        self.assertEqual(preview["entries"][0]["target_qty"], 8)
        self.assertEqual(tab.reconcile_table.rowCount(), 1)
        self.assertEqual(tab.entries_table.rowCount(), 1)
        self.assertTrue(tab.apply_btn.isEnabled())
        self.assertTrue(self.log_text().lower().find("daily close") >= 0)
        res = tab.apply_daily_close(confirm=False)
        self.assertEqual(res["updated"], 1)
        self.assertEqual(res["spoilage_reconciled"], 1)
        conn = sqlite3.connect(os.path.join(self.daily_bdir, "produce.db"))
        self.assertEqual(conn.execute("SELECT quantity_on_hand,shelf_stock,back_stock FROM products WHERE upc=?", (A_CODE,)).fetchone(), (8, 2, 6))
        conn.close()
        again = tab.preview_daily_close()
        self.assertEqual(again["totals"]["updates"], 0)
        self.assertEqual(again["totals"]["unchanged"], 1)

    def test_sell_by_risk_tab_refreshes_and_sorts_rows(self):
        self._make_sources()
        app = self.new_app(barcode_dir=self.daily_bdir, copos_db=self.sim_path)
        tab = app.sell_by_risk_tab
        tab.copos_edit.setText(self.sim_path)
        tab.spoilage_edit.setText(self.spoilage_path)
        tab.days_spin.setValue(14)
        result = tab.refresh_sell_by_risk()
        self.assertNotIn("error", result)
        self.assertEqual(result["summary"]["items_evaluated"], 1)
        self.assertEqual(result["rows"][0]["upc"], A_CODE)
        self.assertIn(result["rows"][0]["risk"], ("critical", "high"))
        self.assertEqual(tab.table.rowCount(), result["summary"]["rows"])
        self.assertIn("sell-by risk", self.log_text().lower())


class CountPriceTabTests(BridgeFixture):
    def _make_sources(self):
        DailyCloseSellByTabTests._make_sources(self)

    def test_count_reconcile_tab_reasons_apply_spoilage_and_export(self):
        self._make_sources()
        conn = sqlite3.connect(self.sim_path)
        conn.execute("CREATE TABLE counts (count_month TEXT NOT NULL, code TEXT NOT NULL, qty REAL DEFAULT 0, description TEXT DEFAULT '', imported_at TEXT DEFAULT '', PRIMARY KEY(count_month, code))")
        conn.execute("INSERT INTO counts(count_month,code,qty,description) VALUES('202612',?,8,'Test Apples')", (A_CODE,))
        conn.commit(); conn.close()
        app = self.new_app(barcode_dir=self.daily_bdir, copos_db=self.sim_path)
        tab = app.count_reconcile_tab
        tab.copos_edit.setText(self.sim_path)
        tab.spoilage_edit.setText(self.spoilage_path)
        tab.month_edit.setText("202612")
        rec = tab.load_copos_counts("202612")
        self.assertNotIn("error", rec)
        self.assertEqual(rec["summary"]["variance_rows"], 1)
        self.assertEqual(rec["summary"]["missing_reason"], 1)
        self.assertEqual(rec["summary"]["spoilage_mismatches"], 1)
        self.assertFalse(tab.apply_btn.isEnabled())
        tab.set_reason(A_CODE, "spoilage_waste")
        self.assertTrue(tab.apply_btn.isEnabled())
        res = tab.apply_reconciliation(confirm=False)
        self.assertEqual(res["updated"], 1)
        self.assertEqual(res["spoilage_reconciled"], 1)
        conn = sqlite3.connect(os.path.join(self.daily_bdir, "produce.db"))
        self.assertEqual(conn.execute("SELECT quantity_on_hand,shelf_stock,back_stock FROM products WHERE upc=?", (A_CODE,)).fetchone(), (8, 2, 6))
        conn.close()
        out = tab.export_count_file(os.path.join(self.tmp, "exported-counts"), month="202612")
        self.assertTrue(os.path.isfile(out["file"]))
        self.assertEqual(out["rows"], 1)
        self.assertTrue(out["file"].endswith("IN202612.TXT"))
        again = tab.reconcile_current(month="202612")
        self.assertEqual(again["summary"]["variance_rows"], 0)

    def test_price_sync_tab_audit_pull_and_export(self):
        self._make_sources()
        conn = sqlite3.connect(self.sim_path)
        conn.execute("UPDATE items SET unit_srp=3.50, unit_cost=2.00, sale_price=1.99, sale_starts='2026-12-01', sale_ends='2026-12-10' WHERE code=?", (A_CODE,))
        conn.commit(); conn.close()
        app = self.new_app(barcode_dir=self.daily_bdir, copos_db=self.sim_path)
        tab = app.price_sync_tab
        tab.copos_edit.setText(self.sim_path)
        result = tab.refresh_price_sync()
        self.assertNotIn("error", result)
        s = result["summary"]
        self.assertEqual(s["mismatch_rows"], 1)
        self.assertEqual(s["srp_mismatch"], 1)
        self.assertEqual(s["cost_mismatch"], 1)
        self.assertGreaterEqual(s["sale_expired_rows"] + s["sale_active_rows"], 0)
        self.assertEqual(tab.table.rowCount(), s["rows"])
        self.assertTrue(tab.export_btn.isEnabled())
        exp = tab.export_price_file(os.path.join(self.tmp, "pricing-out"))
        self.assertTrue(os.path.isfile(exp["file"]))
        self.assertEqual(exp["rows"], 1)
        self.assertTrue(exp["file"].endswith("IPTMP001.TXT"))
        res = tab.pull_prices(confirm=False, fields=("srp", "cost"))
        self.assertEqual(res["updated"], 1)
        conn = sqlite3.connect(os.path.join(self.daily_bdir, "produce.db"))
        self.assertEqual(conn.execute("SELECT srp,cost FROM products WHERE upc=?", (A_CODE,)).fetchone(), (3.5, 2.0))
        conn.close()
        after = tab.refresh_price_sync()
        self.assertEqual(after["summary"]["mismatch_rows"], 0)


class RegistryTabTests(BridgeFixture):
    def test_registry_tab_locations_aliases_provenance_import_export(self):
        app = self.new_app()
        tab = app.registry_tab
        tab.render()
        loc = tab.add_location("chips", "Chips", "1", "COOL1", "cooler")
        self.assertEqual(loc["copos_location"], "COOL1")
        alias = tab.add_alias("999000111001", "ALT-77", "alt_code", "Test Apples", "")
        self.assertEqual(alias["alias_code"], "ALT-77")
        prov = tab.add_provenance("product", "999000111001", "srp", "2.50", "CoPOS", "ITEMS001.TXT")
        self.assertEqual(prov["field_name"], "srp")
        snap = tab.render()
        self.assertEqual(snap["locations"]["chips"]["copos_location"], "COOL1")
        self.assertEqual(snap["plu_aliases"][0]["alias_code"], "ALT-77")
        self.assertEqual(snap["field_provenance"][0]["source_ref"], "ITEMS001.TXT")
        self.assertEqual(tab.loc_table.rowCount(), 1)
        self.assertEqual(tab.alias_table.rowCount(), 1)
        self.assertEqual(tab.prov_table.rowCount(), 1)
        out = tab.export_registry(os.path.join(self.tmp, "registry-export"))
        self.assertTrue(os.path.isfile(out["file"]))
        self.assertEqual(out["locations"], 1)
        self.assertEqual(out["plu_aliases"], 1)
        new_mapping = os.path.join(self.tmp, "registry-import-mapping.json")
        app2 = self.new_app(mapping_path=new_mapping)
        counts = app2.registry_tab.import_registry(out["file"])
        self.assertEqual(counts["locations"], 1)
        self.assertEqual(counts["plu_aliases"], 1)
        self.assertEqual(len(app2.registry_tab.render()["locations"]), 1)
        # export from the imported registry carries the location on the CoPOS item
        built = ql.tr.build_export_rows(app2.mapping, ql.tr.load_local_catalog(self.bdir))
        self.assertTrue(any(i.get("location") == "COOL1" for i in built["items"]))


class WorkInboxTabTests(BridgeFixture):
    def _make_sim_db(self):
        import sqlite3
        conn = sqlite3.connect(self.copos_db)
        conn.executescript("""
            CREATE TABLE items (code TEXT PRIMARY KEY, alt_code TEXT, description TEXT,
              category_code TEXT, department TEXT, location TEXT, unit_cost REAL,
              unit_srp REAL, sale_price REAL, sale_starts TEXT, sale_ends TEXT,
              member_sale_price REAL, member_sale_starts TEXT, member_sale_ends TEXT,
              qty_on_hand REAL, reorder_level REAL, expiry_days REAL, active TEXT,
              sales_6mo REAL, sales_3mo REAL, sales_30d REAL, date_last_sold TEXT);
        """)
        conn.commit()
        conn.close()

    def test_work_inbox_tab_findings_filters_and_exports(self):
        self._make_sim_db()
        app = self.new_app()
        tab = app.work_inbox_tab
        result = tab.refresh(copos_db=self.copos_db, spoilage_path="", mapping=app.mapping,
                             today="2026-12-20")
        self.assertIsNotNone(result)
        self.assertGreater(result["summary"]["total"], 0)
        self.assertEqual(tab.table.rowCount(), len(tab.filtered_findings()))
        self.assertGreater(tab.table.rowCount(), 0)
        kinds = {f["kind"] for f in result["findings"]}
        self.assertIn("copos_missing_item", kinds)
        self.assertTrue(any(f["key"].startswith("dq:v1:") for f in result["findings"]))
        # filter by severity
        tab.severity_combo.setCurrentText("high")
        rows_high = tab.render()
        self.assertTrue(all(f["severity"] == "high" for f in rows_high))
        self.assertEqual(tab.table.rowCount(), len(rows_high))
        tab.severity_combo.setCurrentText("all")
        outj = tab.export_json(os.path.join(self.tmp, "wi-export"))
        outc = tab.export_csv(os.path.join(self.tmp, "wi-export-csv"))
        self.assertTrue(os.path.isfile(outj["file"]))
        self.assertTrue(os.path.isfile(outc["file"]))
        self.assertEqual(outj["findings"], tab.result["summary"]["total"])
        with open(outc["file"], "r", encoding="utf-8") as fh:
            content = fh.read()
        self.assertIn("copos_missing_item", content)
        self.assertIn("source_ref", content.splitlines()[0])


class OpsLedgerTabTests(BridgeFixture):
    def test_ops_ledger_tab_preview_filter_export(self):
        from store import BridgeStore
        st = BridgeStore(self.store_path)
        st.audit("import", "apply-daily-movement", "2026-12-19..2026-12-19", "sold 5 spoiled 1")
        st.audit("import", "apply-price-sync", "copos_to_inventory", "updated 2 prices")
        st.audit("amend", "apply", "bk-1", "amend apply 1 row")
        st.close()
        app = self.new_app()
        tab = app.ops_ledger_tab
        result = tab.refresh()
        self.assertGreaterEqual(result["summary"]["total"], 3)
        self.assertTrue(all(e["event_key"].startswith("op:v1:local-audit:") for e in result["entries"]))
        self.assertEqual(tab.table.rowCount(), result["summary"]["total"])
        self.assertIn("movement", result["summary"]["by_category"])
        self.assertIn("pricing", result["summary"]["by_category"])
        tab.category_combo.setCurrentText("pricing")
        self.assertTrue(all(e["category"] == "pricing" for e in tab.result["entries"]))
        self.assertEqual(tab.table.rowCount(), len(tab.result["entries"]))
        tab.category_combo.setCurrentText("all")
        tab.search_edit.setText("amend apply")
        self.assertEqual(len(tab.result["entries"]), 1)
        self.assertIn("amend apply", tab.result["entries"][0]["detail"])
        tab.search_edit.setText("")
        outj = tab.export_json(os.path.join(self.tmp, "ops-export"))
        outc = tab.export_csv(os.path.join(self.tmp, "ops-export-csv"))
        self.assertTrue(os.path.isfile(outj["file"]))
        self.assertTrue(os.path.isfile(outc["file"]))
        self.assertGreaterEqual(outj["entries"], 3)
        with open(outc["file"], "r", encoding="utf-8") as fh:
            csv_text = fh.read()
        self.assertIn("apply-daily-movement", csv_text)
        self.assertIn("occurred_at,store_day,category,action", csv_text)


class ScenarioLabTabTests(BridgeFixture):
    def _make_sim_db(self, local_row):
        import sqlite3
        conn = sqlite3.connect(self.copos_db)
        conn.executescript("""
            CREATE TABLE items (code TEXT PRIMARY KEY, alt_code TEXT, description TEXT,
              category_code TEXT, department TEXT, location TEXT, unit_cost REAL,
              unit_srp REAL, sale_price REAL, sale_starts TEXT, sale_ends TEXT,
              member_sale_price REAL, member_sale_starts TEXT, member_sale_ends TEXT,
              qty_on_hand REAL, reorder_level REAL, expiry_days REAL, active TEXT,
              sales_6mo REAL, sales_3mo REAL, sales_30d REAL, date_last_sold TEXT);
        """)
        conn.execute("""INSERT INTO items(code, description, unit_cost, unit_srp, active, sales_30d, sales_6mo)
            VALUES (?,?,?,?,?,?,?)""",
            (local_row.get("upc"), local_row.get("title") or "Test Item",
             float(local_row.get("cost") or 1.0), float(local_row.get("srp") or 2.0),
             "Y", 30.0, 180.0))
        conn.commit(); conn.close()

    def test_scenario_lab_tab_preview_readonly_and_export(self):
        catalog = ql.tr.load_local_catalog(self.bdir)
        local_row = next((r for r in catalog["rows"] if (r.get("title") or "").strip()), catalog["rows"][0])
        self._make_sim_db(local_row)
        before = ql.tr.load_local_catalog(self.bdir)
        app = self.new_app()
        tab = app.scenario_lab_tab
        params = ql.sl.normalize_params({"horizon_days": 14, "demand_change_pct": 50,
                                         "price_change_pct": 10, "shrink_change_pct": 0})
        proj = tab.preview(copos_db=self.copos_db, spoilage_path="", mapping=app.mapping,
                           params=params, today="2026-12-20", limit=50)
        self.assertEqual(proj["model_version"], "linear-v1")
        self.assertGreater(proj["rows_total"], 0)
        self.assertEqual(tab.compare_table.rowCount(), 10)
        self.assertGreater(tab.table.rowCount(), 0)
        self.assertIn("Scenario:", tab.summary.text())
        self.assertIn("Δ gross", tab.summary.text())
        target = next((r for r in proj["rows"] if r["upc"] == local_row.get("upc")), None)
        self.assertIsNotNone(target)
        self.assertEqual(target["daily_rate"], 1.0)
        self.assertEqual(target["baseline_units"], 14.0)
        self.assertEqual(target["scenario_units"], 21.0)
        self.assertGreater(target["scenario_revenue"], target["baseline_revenue"])
        # read-only: inventory catalog files unchanged
        after = ql.tr.load_local_catalog(self.bdir)
        self.assertEqual([r.get("upc") for r in after["rows"]], [r.get("upc") for r in before["rows"]])
        self.assertEqual(after["rows"][0].get("qty"), before["rows"][0].get("qty"))
        outj = tab.export_json(os.path.join(self.tmp, "sc-export"))
        outc = tab.export_csv(os.path.join(self.tmp, "sc-export-csv"))
        self.assertTrue(os.path.isfile(outj["file"]))
        self.assertTrue(os.path.isfile(outc["file"]))
        self.assertEqual(outj["rows"], len(proj["rows"]))
        with open(outc["file"], "r", encoding="utf-8") as fh:
            csv_text = fh.read()
        self.assertIn("upc,description", csv_text)
        self.assertIn(str(local_row.get("upc")), csv_text)


class ReplenishTabTests(BridgeFixture):
    def _make_sim_db(self, local_row):
        import sqlite3
        conn = sqlite3.connect(self.copos_db)
        conn.executescript("""
            CREATE TABLE items (code TEXT PRIMARY KEY, alt_code TEXT, description TEXT,
              category_code TEXT, department TEXT, location TEXT, unit_cost REAL,
              unit_srp REAL, sale_price REAL, sale_starts TEXT, sale_ends TEXT,
              member_sale_price REAL, member_sale_starts TEXT, member_sale_ends TEXT,
              qty_on_hand REAL, reorder_level REAL, expiry_days REAL, active TEXT,
              sales_6mo REAL, sales_3mo REAL, sales_30d REAL, date_last_sold TEXT);
        """)
        conn.execute("""INSERT INTO items(code, description, unit_cost, unit_srp, active, sales_30d, sales_6mo)
            VALUES (?,?,?,?,?,?,?)""",
            (local_row.get("upc"), local_row.get("title") or "Test Item",
             float(local_row.get("cost") or 1.0), float(local_row.get("srp") or 2.0),
             "Y", 30.0, 180.0))
        conn.commit(); conn.close()

    def test_replenish_tab_preview_readonly_and_export(self):
        catalog = ql.tr.load_local_catalog(self.bdir)
        local_row = next((r for r in catalog["rows"] if (r.get("title") or "").strip()), catalog["rows"][0])
        self._make_sim_db(local_row)
        app = self.new_app()
        tab = app.replenish_tab
        params = ql.rp.normalize_params({"lead_days": 3, "safety_days": 3, "par_days": 10})
        res = tab.preview(copos_db=self.copos_db, spoilage_path="", mapping=app.mapping,
                          params=params, today="2026-12-20", limit=50)
        self.assertEqual(res["model_version"], "par-v1")
        self.assertGreater(res["rows_total"], 0)
        self.assertGreater(tab.table.rowCount(), 0)
        self.assertGreaterEqual(tab.vendor_table.rowCount(), 0)
        target = next((r for r in res["rows"] if r["upc"] == local_row.get("upc")), None)
        self.assertIsNotNone(target)
        self.assertEqual(target["daily_rate"], 1.0)
        self.assertEqual(target["velocity_source"], "copos_items_30d")
        self.assertEqual(target["confidence"], "high")
        self.assertEqual(target["reorder_point"], 6)
        self.assertEqual(target["par_suggestion"], 10)
        self.assertIn("Order lines", tab.summary.text())
        self.assertIn("Model par-v1", tab.meta.text())
        outj = tab.export_json(os.path.join(self.tmp, "rp-export"))
        outc = tab.export_csv(os.path.join(self.tmp, "rp-export-csv"))
        self.assertTrue(os.path.isfile(outj["file"]) and os.path.isfile(outc["file"]))
        with open(outc["file"], "r", encoding="utf-8") as fh:
            csv_text = fh.read()
        self.assertIn("upc,description", csv_text)
        self.assertIn(str(local_row.get("upc")), csv_text)


class AnalyticsTabTests(BridgeFixture):
    def _make_sim_db(self, local_row):
        import sqlite3
        conn = sqlite3.connect(self.copos_db)
        conn.executescript("""
            CREATE TABLE items (code TEXT PRIMARY KEY, alt_code TEXT, description TEXT,
              category_code TEXT, department TEXT, location TEXT, unit_cost REAL,
              unit_srp REAL, sale_price REAL, sale_starts TEXT, sale_ends TEXT,
              member_sale_price REAL, member_sale_starts TEXT, member_sale_ends TEXT,
              qty_on_hand REAL, reorder_level REAL, expiry_days REAL, active TEXT,
              sales_6mo REAL, sales_3mo REAL, sales_30d REAL, date_last_sold TEXT);
        """)
        conn.execute("""INSERT INTO items(code, description, unit_cost, unit_srp, active, sales_30d, sales_6mo)
            VALUES (?,?,?,?,?,?,?)""",
            (local_row.get("upc"), local_row.get("title") or "Test Item",
             float(local_row.get("cost") or 1.0), float(local_row.get("srp") or 2.0),
             "Y", 30.0, 180.0))
        conn.commit(); conn.close()

    def test_analytics_tab_preview_readonly_and_export(self):
        catalog = ql.tr.load_local_catalog(self.bdir)
        local_row = next((r for r in catalog["rows"] if (r.get("title") or "").strip()),
                         catalog["rows"][0])
        self._make_sim_db(local_row)
        before = ql.tr.load_local_catalog(self.bdir)
        app = self.new_app()
        tab = app.analytics_tab
        params = ql.an.normalize_params({"days": 14, "category": "", "vendor": "",
                                         "db_slugs": []})
        res = tab.preview(copos_db=self.copos_db, spoilage_path="", store_path="",
                          mapping=app.mapping, params=params, today="2026-12-20",
                          limit=50)
        self.assertEqual(res["model_version"], "analytics-v1")
        self.assertEqual(res["period"]["days"], 14)
        self.assertEqual(len(res["daily"]), 14)
        self.assertGreater(res["summary"]["inventory"]["items_in_scope"], 0)
        self.assertGreater(res["summary"]["inventory"]["on_hand_units"], 0)
        self.assertEqual(res["summary"]["current"]["units_sold"], 0.0)
        self.assertIn("no_sales", [i["code"] for i in res["insights"]])
        self.assertIn("Units 0", tab.summary.text())
        self.assertIn("inventory on-hand", tab.summary.text())
        self.assertIn("Model analytics-v1", tab.meta.text())
        self.assertIn("Read-only local preview", tab.hint.text())
        self.assertEqual(tab.compare_table.rowCount(), 11)
        self.assertGreater(tab.category_table.rowCount(), 0)
        self.assertGreater(tab.aisle_table.rowCount(), 0)
        self.assertGreater(tab.vendor_table.rowCount(), 0)
        self.assertGreater(tab.top_table.rowCount(), 0)
        self.assertGreaterEqual(tab.spoilage_table.rowCount(), 0)
        self.assertGreaterEqual(tab.expiring_table.rowCount(), 0)
        self.assertIn("no_sales", tab.insights.text())
        self.assertIn("Analytics preview", self.log_text())
        outj = tab.export_json(os.path.join(self.tmp, "an-qt-export"))
        outc = tab.export_daily_csv(os.path.join(self.tmp, "an-qt-daily"))
        outt = tab.export_top_csv(os.path.join(self.tmp, "an-qt-top"))
        self.assertTrue(os.path.isfile(outj["file"]))
        self.assertTrue(os.path.isfile(outc["file"]))
        self.assertTrue(os.path.isfile(outt["file"]))
        self.assertEqual(outj["rows"], 14)
        self.assertEqual(outc["rows"], 14)
        self.assertGreater(outt["rows"], 0)
        with open(outj["file"], "r", encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(data["model_version"], "analytics-v1")
        self.assertEqual(data["summary"]["inventory"]["on_hand_units"],
                         res["summary"]["inventory"]["on_hand_units"])
        with open(outc["file"], "r", encoding="utf-8", newline="") as fh:
            daily_text = fh.read()
        self.assertTrue(daily_text.startswith(
            "date,units_sold,revenue,cogs,gross_profit,qty_spoiled,items_sold\r\n"))
        with open(outt["file"], "r", encoding="utf-8", newline="") as fh:
            top_text = fh.read()
        self.assertTrue(top_text.startswith(
            "upc,description,category,db_slug,vendor,units_sold,revenue,cogs,gross_profit,"
            "margin_pct,qty_spoiled,on_hand,srp,cost\r\n"))
        self.assertIn(str(local_row.get("upc")), top_text)
        # Read-only: inventory catalog rows unchanged.
        after = ql.tr.load_local_catalog(self.bdir)
        self.assertEqual([r.get("upc") for r in after["rows"]],
                         [r.get("upc") for r in before["rows"]])
        self.assertEqual(after["rows"][0].get("qty"), before["rows"][0].get("qty"))
