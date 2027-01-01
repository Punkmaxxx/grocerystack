"""Offline unit + GUI tests for the clean-room CoPOS simulator.

Run from copos-sim/:  python3 -m unittest test_copos_sim -v
GUI tests need a display; run under xvfb-run on headless boxes.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from xml.sax.saxutils import escape as _xml_escape

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import copos_codec as codec
import copos_sim_cli as cli
from copos_sim_db import (
    CoPOSSim, ITEM_DB_KEYS, canonical_code, gtin_check_digit, make_gtin,
    parse_date_iso, parse_number, us_date, yn,
)


def _make_barcode_db(path, products):
    """Create a barcode-inventory-shaped SQLite DB for AppCatalogSource tests."""
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE products (
                upc TEXT PRIMARY KEY, title TEXT DEFAULT '', brand TEXT DEFAULT '',
                manufacturer TEXT DEFAULT '', description TEXT DEFAULT '',
                category TEXT DEFAULT '', size TEXT DEFAULT '', model TEXT DEFAULT '',
                color TEXT DEFAULT '', image_url TEXT DEFAULT '',
                lowest_price REAL, highest_price REAL, currency TEXT DEFAULT '',
                serving_size TEXT DEFAULT '', allergens TEXT DEFAULT '',
                ingredients TEXT DEFAULT '', nutriments TEXT DEFAULT '',
                lookup_status TEXT DEFAULT 'not_found', lookup_sources TEXT DEFAULT '',
                quantity_on_hand INTEGER DEFAULT 0, last_scanned_at TEXT DEFAULT '',
                created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '',
                gpc_category TEXT DEFAULT ''
            );
            """
        )
        cols = ["upc", "title", "brand", "manufacturer", "description", "category", "size",
                "lowest_price", "highest_price", "quantity_on_hand", "lookup_status",
                "lookup_sources", "created_at"]
        for row in products:
            vals = [row.get(c, "" if c not in ("lowest_price", "highest_price", "quantity_on_hand") else None)
                    for c in cols]
            conn.execute(
                f"INSERT INTO products({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})", vals)
        conn.commit()
    finally:
        conn.close()


def build_app_fixture(dbs_dir):
    """Two labeled barcode-inventory DBs with a duplicate GTIN, PLU, missing prices."""
    os.makedirs(dbs_dir, exist_ok=True)
    c1 = make_gtin("012000161")
    dup = make_gtin("400123457")
    c2 = make_gtin("400123461")
    c3 = make_gtin("400123462")
    chips = [
        {"upc": c1, "title": "Coca-Cola 12 Pack Cans 12 oz", "brand": "KO", "category": "Beverages",
         "size": "12 oz", "lowest_price": 0.0, "highest_price": 7.99, "quantity_on_hand": 1,
         "created_at": "2026-12-15T10:00:00Z", "lookup_status": "found"},
        {"upc": ".1001", "title": "Organic Rolled Oats", "brand": "", "category": "Bulk Foods",
         "size": "1 lb", "lowest_price": 1.49, "highest_price": 1.49, "quantity_on_hand": 30,
         "created_at": "2026-12-16T09:00:00Z", "lookup_status": "found"},
        {"upc": dup, "title": "Duplicate Chips 13 oz", "brand": "Late July",
         "category": "Chips & Snacks", "size": "13 oz", "lowest_price": 4.99, "highest_price": 5.29,
         "quantity_on_hand": 12, "created_at": "2026-12-17T11:00:00Z", "lookup_status": "found"},
    ]
    dairy = [
        {"upc": dup, "title": "OLD DUP", "brand": "", "category": "Dairy", "size": "",
         "lowest_price": None, "highest_price": None, "quantity_on_hand": 0,
         "created_at": "2026-12-01T00:00:00Z", "lookup_status": "not_found"},
        {"upc": c2, "title": "Whole Milk 1 Gallon", "brand": "Horizon", "category": "Dairy",
         "size": "1 gal", "lowest_price": None, "highest_price": 4.99, "quantity_on_hand": 5,
         "created_at": "2026-12-14T08:00:00Z", "lookup_status": "found"},
        {"upc": c3, "title": "Bananas", "brand": "", "category": "Produce", "size": "",
         "lowest_price": None, "highest_price": None, "quantity_on_hand": 40,
         "created_at": "2026-12-13T08:00:00Z", "lookup_status": "not_found"},
    ]
    _make_barcode_db(os.path.join(dbs_dir, "chips.db"), chips)
    _make_barcode_db(os.path.join(dbs_dir, "dairy.db"), dairy)
    return {"c1": c1, "dup": dup, "c2": c2, "c3": c3}


XLSX_ITEM_HEADERS = [
    "UPC/PLU", "Description", "Department #", "Item Category Code", "Brand Code", "Vendor Code",
    "Vendor# (SKU)", "Unit Cost", "Margin", "Unit SRP", "Case Cost", "Case SRP", "Qty/Case",
    "Break Pack", "Single Item Price", "Member Only Price", "Pack Size", "Item Units",
    "Food Flag (Y/N)", "Random Wt Flag (Y/N)", "EBT Eligible (Y/N)", "Discountable Flag (Y/N)",
    "Taxable (Y/N)", "Shelf Tags (Y/N)", "Receipt Desc", "Location", "Hotlisted (Y/N)",
    "Attached Bottle Deposit", "Def Tare Wt", "Def #Expiration Days", "Keyword #1", "Keyword #2",
    "Keyword #3", "Keyword #4", "Keyword #5", "Keyword #6", "Keyword #7", "Shelf Tag Status",
    "Local (Y/N)", "Regional (Y/N)", "Organic (Y/N)", "Free Range (Y/N)", "Fair Trade (Y/N)",
    "P6 Cooperative Principles (Y/N)", "Independent", "Non-GMO", "Basics", "Custom Green Field",
    "Qty Received", "Sale Unit Price", "Sale Unit Cost", "Date Sale Starts", "Date Sale Ends",
    "Use Sale Price w/ Member Discounts (Y/N)", "Restricted to Members Only (Y/N)",
    "Flyer Type", "Member Only Sale Unit Price", "Date Member Only Sale Starts",
    "Date Member Only Sale Ends", "Use M/O Sale Price w/ Member Discounts (Y/N)",
    "Inventory, QOH", "Inventory, Reorder Level", "Inventory, Ideal Level", "Out of Stock",
    "Minimum Age (Y/N)", "Active (Y/N)", "Date Added", "Date Last Sold",
    "Net Sales Last 6 Completed Mos", "Alternate Item Code", "Signage Text", "Old Item Code",
    "Item Int#", "Allergen String", "WIC Status", "Country of Origin", "Inactive",
]


def _xlsx_col_letter(index: int) -> str:
    s = ""
    n = index + 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def build_copos_xlsx(path, rows):
    """Write a minimal CoPOS-like .xlsx workbook (shared strings + numeric cells)."""
    shared = []
    shared_idx = {}

    def sid(text):
        if text not in shared_idx:
            shared_idx[text] = len(shared)
            shared.append(text)
        return shared_idx[text]

    sheet_rows = []
    for ri, row in enumerate(rows, 1):
        cells = []
        for ci, val in enumerate(row):
            if val is None or val == "":
                continue
            ref = f"{_xlsx_col_letter(ci)}{ri}"
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                cells.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                cells.append(f'<c r="{ref}" t="s"><v>{sid(str(val))}</v></c>')
        sheet_rows.append(f'<row r="{ri}">{"".join(cells)}</row>')
    sst = "".join(f"<si><t>{_xml_escape(s)}</t></si>" for s in shared)
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    relns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                   '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
                   '</Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                   '</Relationships>')
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   f'<workbook xmlns="{ns}" xmlns:r="{relns}"><sheets>'
                   '<sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                   '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
                   '</Relationships>')
        z.writestr("xl/sharedStrings.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   f'<sst xmlns="{ns}" count="{len(shared)}" uniqueCount="{len(shared)}">{sst}</sst>')
        z.writestr("xl/worksheets/sheet1.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   f'<worksheet xmlns="{ns}"><sheetData>{"".join(sheet_rows)}</sheetData></worksheet>')


def _xlsx_row(overrides):
    headers = XLSX_ITEM_HEADERS + ["Mystery Column"]
    row = {h: "" for h in headers}
    row.update(overrides)
    return [row[h] for h in headers]


def build_xlsx_fixture(path):
    row1 = _xlsx_row({
        "UPC/PLU": "'012000161001", "Description": "Test XLSX Item One", "Department #": "1",
        "Item Category Code": "BEV", "Brand Code": "KO", "Vendor Code": "UNFI",
        "Vendor# (SKU)": "'00310082", "Unit Cost": 4.5, "Margin": "33.33", "Unit SRP": 7.99,
        "Case Cost": "24", "Case SRP": "39.95", "Qty/Case": "12", "Pack Size": "12 oz",
        "Item Units": "EA", "Food Flag (Y/N)": "Y", "Random Wt Flag (Y/N)": "N",
        "EBT Eligible (Y/N)": "Y", "Discountable Flag (Y/N)": "Y", "Taxable (Y/N)": "Y2",
        "Shelf Tags (Y/N)": "Y", "Receipt Desc": "TEST RECEIPT", "Location": "'13051",
        "Hotlisted (Y/N)": "N", "Keyword #1": "k1", "Shelf Tag Status": "YYNNNNNN",
        "Local (Y/N)": "Y", "Regional (Y/N)": " ", "Organic (Y/N)": " ", "Basics": "Y",
        "Sale Unit Price": "5.99", "Sale Unit Cost": "3.5", "Date Sale Starts": 46340,
        "Date Sale Ends": 46385, "Use Sale Price w/ Member Discounts (Y/N)": "Y",
        "Flyer Type": "COD", "Inventory, QOH": "", "Active (Y/N)": "Y",
        "Date Added": 45169, "Date Last Sold": 46274, "Net Sales Last 6 Completed Mos": 10,
        "Alternate Item Code": "'026938626600", "Item Int#": 9539, "Allergen String": " Y ",
        "Inactive": "N",
    })
    row2 = _xlsx_row({
        "UPC/PLU": "'379", "Description": "NUT MIX DLX SALTED", "Department #": "2",
        "Item Category Code": "PROD", "Unit Cost": "1.84", "Unit SRP": "3.19",
        "Item Units": "LBS", "Random Wt Flag (Y/N)": "Y", "Food Flag (Y/N)": "Y",
        "Taxable (Y/N)": "N", "Shelf Tags (Y/N)": "", "Active (Y/N)": "N", "Inactive": "Y",
        "Inventory, QOH": "-2", "Date Added": 45027, "Date Last Sold": "", "Item Int#": 12,
    })
    row3 = _xlsx_row({
        "UPC/PLU": "ABC123", "Description": "'NDUJA", "Receipt Desc": "'NDUJA",
        "Department #": "15", "Taxable (Y/N)": "Y3", "Random Wt Flag (Y/N)": "UNFI",
        "Food Flag (Y/N)": "N", "Margin": "50", "Unit SRP": "16.4", "Active (Y/N)": "",
        "Inactive": "N", "Date Added": 46371, "Item Int#": 500, "Qty/Case": "1",
        "Item Units": "EA", "Pack Size": "1", "Shelf Tag Status": "NNNNNNNN",
        "Hotlisted (Y/N)": "N", "Discountable Flag (Y/N)": "Y", "EBT Eligible (Y/N)": "N",
    })
    build_copos_xlsx(path, [
        ["Source....: Item Database (4.1)"],
        ["Created On: Tue Dec 15, 2026 at 10:54 AM"],
        XLSX_ITEM_HEADERS + ["Mystery Column"],
        row1, row2, row3,
    ])
    return path


def _item_row(**over):
    row = {k: "" for k in codec.ITEM_KEYS}
    row.update({"code": make_gtin("012345678"), "description": "Test Item",
                "department": "1", "category_code": "GROC", "unit_cost": "2.00",
                "margin": "33", "unit_srp": "2.99", "item_units": "EA", "food_item": "Y",
                "random_weight": "N", "ebt_eligible": "Y", "discountable": "Y",
                "taxable": "N", "shelf_tags": "Y", "qty_on_hand": "5", "active": "Y",
                "date_added": "12/15/2026"})
    row.update(over)
    return row


class TempDBTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="copos-sim-test-")
        self.db_path = os.path.join(self.tmp, "copos.db")
        self.sim = CoPOSSim(self.db_path)

    def tearDown(self):
        try:
            self.sim.close()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)


class CodecTests(unittest.TestCase):
    def test_item_columns_and_roundtrip(self):
        self.assertEqual(len(codec.ITEM_COLUMNS), 74)
        self.assertEqual(codec.ITEM_COLUMNS[0], ("code", "UPC/PLU"))
        self.assertEqual(codec.ITEM_COLUMNS[-1][0], "allergen_string")
        row = _item_row()
        for i in range(1, 8):
            row[f"keyword{i}"] = f"kw{i}"
        row["description"] = "Tab\tinside\nnewline"
        text = codec.write_table_text(codec.ITEM_COLUMNS, [row], preamble=codec.item_preamble())
        lines = text.splitlines()
        self.assertEqual(len(lines), 3 + 1 + 1)  # preamble + header + data
        self.assertIn("UPC/PLU", lines[3])
        parsed = codec.parse_table_text(text, codec.ITEM_COLUMNS)
        self.assertEqual(len(parsed), 1)
        p = parsed[0]
        self.assertEqual(p["code"], row["code"])
        self.assertEqual(p["description"], "Tab inside newline")  # tabs/newlines sanitised
        # all seven keyword columns stay distinct through the duplicate header
        self.assertEqual([p[f"keyword{i}"] for i in range(1, 8)], [f"kw{i}" for i in range(1, 8)])

    def test_headerless_positional_fallback(self):
        row = _item_row(code="012000161001", description="Positional Row")
        keys = [k for k, _ in codec.ITEM_COLUMNS]
        line = "\t".join(str(row[k]) for k in keys)
        parsed = codec.parse_table_text(line + "\n", codec.ITEM_COLUMNS)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["code"], "012000161001")
        self.assertEqual(parsed[0]["description"], "Positional Row")
        self.assertEqual(parsed[0]["keyword1"], "")

    def test_other_table_roundtrips(self):
        cat = {"code": "CHIP", "description": "Chips & Snacks", "food_item": "Y",
               "random_weight": "N", "margin": "33"}
        parsed = codec.parse_category_text(codec.write_table_text(
            codec.CATEGORY_COLUMNS, [cat], preamble=codec.category_preamble()))
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["code"], "CHIP")
        self.assertEqual(parsed[0]["margin"], 33.0)

        price = {"code": "012000161001", "description": "Cola", "unit_cost": "4.50",
                 "unit_srp": "7.99", "qty_case": "12", "case_cost": "$54.00", "case_retail": ""}
        parsed = codec.parse_pricing_text(codec.write_table_text(
            codec.PRICING_COLUMNS, [price], preamble=codec.pricing_preamble()))
        self.assertEqual(parsed[0]["unit_cost"], 4.5)
        self.assertEqual(parsed[0]["case_cost"], 54.0)

        sale = {"code": "012000161001", "vendor_sku": "SKU1", "description": "Cola",
                "qty_case": "12", "starts_on": "12/20/2026", "ends_on": "12/31/2026",
                "sale_cost": "4.00", "sale_unit": "EA", "sale_price": "6.99"}
        parsed = codec.parse_sale_file_text(codec.write_table_text(
            codec.SALE_FILE_COLUMNS, [sale], preamble=codec.sale_file_preamble()))
        self.assertEqual(parsed[0]["sale_price"], 6.99)

        mov = {"code": "012000161001", "description": "Cola", "department": "1",
               "category": "BEV", "brand": "KO", "vendor": "UNFI", "cost": "4.50",
               "srp": "7.99", "cogs": "9.00", "gross_profit": "6.98",
               "achieved_margin": "43.7", "applied_margin": "43.7",
               "date_added": "12/15/2026", "date_last_sold": "12/19/2026",
               "sold_6mo": "2", "sold_3mo": "2", "sold_30d": "2", "inactive": ""}
        parsed = codec.parse_movement_text(codec.write_table_text(codec.MOVEMENT_COLUMNS, [mov]))
        self.assertEqual(parsed[0]["sold_6mo"], 2.0)
        self.assertEqual(parsed[0]["category"], "BEV")

        loc = {"code": "1a.1", "description": "Aisle 1 Top", "linear_feet": "2"}
        parsed = codec.parse_locations_text(codec.write_table_text(codec.LOCATION_COLUMNS, [loc]))
        self.assertEqual(parsed[0]["code"], "1a.1")

    def test_counts_reader_header_and_worksheet_fallback(self):
        rows = [{"code": "012000161001", "quantity": "7", "break_pack": "", "description": "Cola",
                 "brand": "KO", "location": "1a.1", "department": "1", "category": "BEV"}]
        text = codec.write_table_text(codec.COUNT_COLUMNS, rows)
        parsed = codec.parse_counts_text(text)
        self.assertEqual(parsed[0]["code"], "012000161001")
        self.assertEqual(parsed[0]["quantity"], 7.0)
        # CoSAT worksheet positional layout: Code, Quantity, Break Pack, Description, Brand, Location
        ws = "Item Code\tQuantity\tBreak Pack\tDescription\tBrand\tLocation\n" \
             "012000161001\t4\t\tCola\tKO\t1a.1\n"
        parsed = codec.parse_counts_text(ws)
        self.assertEqual(parsed[0]["quantity"], 4.0)
        self.assertEqual(parsed[0]["description"], "Cola")

    def test_tlog_roundtrip_and_widths(self):
        self.assertEqual(len(codec.TLOG_SALE_HEADER), 104)
        self.assertEqual(len(codec.TLOG_SALE_LINE), 36)
        self.assertEqual(len(codec.TLOG_RETURN_HEADER), 40)
        self.assertEqual(len(codec.TLOG_RETURN_LINE), 22)
        hdr = {"txn_type": "S", "record_type": "H", "sale_date": "12/19/2026", "sale_no": "7",
               "gross_sale": "19.59", "total_sale": "17.68", "sales_tax_total": "0.50",
               "net_sale": "17.18", "cash_paid_in": "17.68", "sale_time": "8:12 AM",
               "items_in_sale": "4", "cashier": "BR", "register_no": "1",
               "cogs": "11.26", "gross_profit": "5.92"}
        line = {"txn_type": "S", "record_type": "L", "sale_date": "12/19/2026", "sale_no": "7",
                "item_code": "012000161001", "item_internal": "1001", "units_of_sale": "EA",
                "department": "1", "category_code": "BEV", "category_internal": "5",
                "food_item": "Y", "random_weight": "N", "base_price": "7.99",
                "price_used": "7.99", "qty_sold": "1", "extension": "7.99",
                "sales_tax": "0.50", "cogs": "4.50", "gross_profit": "2.69"}
        rh = {"txn_type": "R", "record_type": "H", "return_date": "12/19/2026", "return_no": "1",
              "gross_return": "4.99", "total_return": "4.99", "sales_tax_total": "0.00",
              "net_return": "4.99", "register_no": "1", "cashier": "BR",
              "returned_items": "1", "return_method_code": "1"}
        rl = {"txn_type": "R", "record_type": "L", "return_date": "12/19/2026", "return_no": "1",
              "item_code": "400123461007", "item_internal": "1010", "item_units": "EA",
              "department": "1", "category_code": "DAIRY", "category_internal": "3",
              "food_item": "Y", "random_weight": "N", "price_used": "4.99",
              "qty_returned": "1", "extension": "4.99", "cogs": "3.15"}
        txns = [{"txn_type": "S", "header": hdr, "lines": [line]},
                {"txn_type": "R", "header": rh, "lines": [rl]}]
        text = codec.tlog_text(txns)
        raw_rows = [ln.split("\t") for ln in text.splitlines()]
        self.assertTrue(all(len(r) in (104, 36, 40, 22) for r in raw_rows))
        parsed = codec.parse_tlog_text(text)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["txn_type"], "S")
        self.assertEqual(parsed[0]["header"]["sale_no"], "7")
        self.assertEqual(parsed[0]["header"]["cash_paid_in"], "17.68")
        self.assertEqual(parsed[0]["lines"][0]["item_code"], "012000161001")
        self.assertEqual(parsed[0]["lines"][0]["price_used"], "7.99")
        self.assertEqual(parsed[1]["header"]["return_no"], "1")
        self.assertEqual(parsed[1]["lines"][0]["qty_returned"], "1")

    def test_detect_kind(self):
        self.assertEqual(codec.detect_kind("ITEMS001.TXT"), "items")
        self.assertEqual(codec.detect_kind("ITMCAT.TXT"), "categories")
        self.assertEqual(codec.detect_kind("IPTMP002.TXT"), "pricing")
        self.assertEqual(codec.detect_kind("SAABCD12.TXT"), "sale_file")
        self.assertEqual(codec.detect_kind("IN202612.TXT"), "counts")
        self.assertEqual(codec.detect_kind("tx121926.txt"), "tlog")
        # content-based detection with odd names
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "weird.txt")
            with open(p, "w") as fh:
                fh.write(codec.write_table_text(codec.CATEGORY_COLUMNS, [
                    {"code": "GROC", "description": "Grocery", "food_item": "Y",
                     "random_weight": "N", "margin": "33"}], preamble=codec.category_preamble()))
            self.assertEqual(codec.detect_kind(p), "categories")
            with open(p, "w") as fh:
                fh.write(codec.write_table_text(codec.ITEM_COLUMNS, [_item_row()],
                                                preamble=codec.item_preamble()))
            self.assertEqual(codec.detect_kind(p), "items")
            with open(p, "w") as fh:
                fh.write(codec.write_table_text(codec.COUNT_COLUMNS, [
                    {"code": "012000161001", "quantity": "3", "description": "x"}]))
            self.assertEqual(codec.detect_kind(p), "counts")
            with open(p, "w") as fh:
                fh.write("\t".join(["S", "H"] + ["x"] * 102) + "\n")
            self.assertEqual(codec.detect_kind(p), "tlog")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class SeedAndLookupTests(TempDBTestCase):
    def test_seed_dirty_demo_contents(self):
        seed = self.sim.seed_dirty_demo(today="2026-12-19")
        self.assertEqual(seed["items"], 18)
        self.assertEqual(seed["categories"], 8)
        self.assertEqual(self.sim.item_count(), 18)
        self.assertEqual(self.sim.category_count(), 8)
        self.assertEqual(len(seed["sales"]), 3)
        self.assertEqual(len(seed["returns"]), 1)
        # duplicate GTIN pair (12-digit UPC and 13-digit EAN variant)
        base = make_gtin("012000161")
        self.assertIsNotNone(self.sim.get_item(base))
        self.assertIsNotNone(self.sim.get_item("0" + base))
        self.assertEqual(canonical_code(base), canonical_code("0" + base))
        # PLU item
        oats = self.sim.get_item(".1001")
        self.assertIsNotNone(oats)
        self.assertEqual(oats["random_weight"], "Y")
        self.assertEqual(oats["item_units"], "LBS")
        # dirty category reference (DAIR is not in categories table)
        mystery = self.sim.find_item(make_gtin("400123456"))
        self.assertEqual(mystery["category_code"], "DAIR")
        cats = {r["code"] for r in self.sim.list_categories()}
        self.assertNotIn("DAIR", cats)
        self.assertIn("dairy ", cats)
        # inactive and negative qty
        old = self.sim.find_item(make_gtin("400123459"), include_inactive=True)
        self.assertEqual(old["active"], "N")
        self.assertIsNone(self.sim.find_item(make_gtin("400123459")))  # inactive hidden
        cheddar = self.sim.find_item(make_gtin("400123463"))
        self.assertEqual(cheddar["qty_on_hand"], -2)
        # alt code lookup
        alt_item = self.sim.find_item("ALT778899")
        self.assertIsNotNone(alt_item)
        self.assertEqual(alt_item["code"], make_gtin("400123458"))
        # 13-digit variant resolves exactly to itself (exact-first rule)
        self.assertEqual(self.sim.find_item("0" + base)["code"], "0" + base)

    def test_zero_padded_plu_find_item_crosscheck(self):
        for code, desc in (("50128", "POTATO SALAD"), ("50111", "TURKEY & BRIE SANDWICH"),
                           ("192", "LAST THREE PLU"), ("80023", "GEORGES MILL MILLSTONE WASH RIND"),
                           ("50667", "APRICOT RESERVES")):
            self.sim.save_item({"code": code, "description": desc, "active": "Y"})
        self.assertEqual(self.sim.find_item("000000050128")["code"], "50128")
        self.assertEqual(self.sim.find_item("000000050111")["code"], "50111")
        self.assertEqual(self.sim.find_item("000000000192")["code"], "192")
        self.assertEqual(self.sim.find_item("000000800235")["code"], "80023")
        self.assertEqual(self.sim.find_item("000000506670")["code"], "50667")
        self.assertIsNone(self.sim.find_item("000050128"), "fewer than 5 leading zeros is not PLU-padded")

    def test_seed_sales_totals(self):
        self.sim.seed_dirty_demo(today="2026-12-19")
        s = self.sim.sales_summary()
        self.assertEqual(s["sales_count"], 3)
        self.assertEqual(s["return_count"], 1)
        self.assertGreater(s["sales_total"], 0)
        # TLOG for today should contain 1 sale header + lines and 1 return
        text = self.sim.export_tlog_text("2026-12-19")
        parsed = codec.parse_tlog_text(text)
        self.assertTrue(any(t["txn_type"] == "S" for t in parsed))
        self.assertTrue(any(t["txn_type"] == "R" for t in parsed))


class SaleTests(TempDBTestCase):
    def _load_basic_items(self):
        rows = [
            _item_row(code=make_gtin("500000001"), description="Taxable Cola", unit_cost="4.50",
                      unit_srp="7.99", taxable="Y", qty_on_hand="10", category_code="BEV"),
            _item_row(code=make_gtin("500000002"), description="Milk", unit_cost="3.00",
                      unit_srp="4.99", taxable="N", qty_on_hand="5", category_code="DAIRY"),
            _item_row(code=make_gtin("500000003"), description="Old Item", active="N"),
        ]
        cat_rows = [
            {"code": "BEV", "description": "Beverages", "food_item": "Y", "random_weight": "N", "margin": "33"},
            {"code": "DAIRY", "description": "Dairy", "food_item": "Y", "random_weight": "N", "margin": "30"},
        ]
        self.sim.import_categories_text(codec.write_table_text(codec.CATEGORY_COLUMNS, cat_rows))
        res = self.sim.import_items_text(codec.write_table_text(codec.ITEM_COLUMNS, rows))
        self.assertEqual(res["added"], 3)
        return [r["code"] for r in rows[:2]]

    def test_register_sale_math_and_tlog(self):
        cola, milk = self._load_basic_items()
        res = self.sim.register_sale(
            [{"code": cola, "qty": 1}, {"code": milk, "qty": 2}],
            cashier="BR", member_no="1001", sale_date="2026-12-19", sale_time="8:12 AM")
        # ext: 7.99 + 9.98 = 17.97; member discount 10% on both discountable: .80 + 1.00 = 1.80
        # tax 7% on discounted cola: (7.99-.80)*.07 = .50 ; milk non-taxable
        self.assertAlmostEqual(res["total_discount"], 1.80, places=2)
        self.assertAlmostEqual(res["sales_tax"], 0.50, places=2)
        self.assertAlmostEqual(res["gross_sale"], 18.47, places=2)
        self.assertAlmostEqual(res["total_sale"], 16.67, places=2)
        self.assertAlmostEqual(res["net_sale"], 16.17, places=2)
        self.assertAlmostEqual(res["cogs"], 4.50 + 6.00, places=2)
        self.assertAlmostEqual(res["gross_profit"], res["net_sale"] - res["cogs"], places=2)
        self.assertEqual(res["items_count"], 3)
        # TLOG fields
        text = self.sim.export_tlog_text("2026-12-19")
        raw = [ln.split("\t") for ln in text.splitlines()]
        self.assertEqual(len(raw), 3)
        self.assertEqual(len(raw[0]), 104)
        self.assertEqual(len(raw[1]), 36)
        parsed = codec.parse_tlog_text(text)
        hdr = parsed[0]["header"]
        self.assertEqual(hdr["sale_date"], "12/19/2026")
        self.assertEqual(hdr["sale_no"], "1")
        self.assertEqual(hdr["gross_sale"], "18.47")
        self.assertEqual(hdr["total_sale"], "16.67")
        self.assertEqual(hdr["sales_tax_total"], "0.50")
        self.assertEqual(hdr["net_sale"], "16.17")
        self.assertEqual(hdr["cash_paid_in"], "16.67")
        self.assertEqual(hdr["cashier"], "BR")
        self.assertEqual(hdr["member_no"], "1001")
        self.assertEqual(hdr["items_in_sale"], "3")
        self.assertEqual(parsed[0]["lines"][0]["item_code"], cola)
        self.assertEqual(parsed[0]["lines"][1]["qty_sold"], "2")
        # second sale same day increments sale_no
        res2 = self.sim.register_sale([{"code": milk, "qty": 1}], sale_date="2026-12-19")
        self.assertEqual(res2["sale_no"], 2)
        self.assertAlmostEqual(res2["total_sale"], 4.99, places=2)

    def test_sale_price_window_and_overrides(self):
        cola, milk = self._load_basic_items()
        sale_rows = [{"code": cola, "vendor_sku": "", "description": "Taxable Cola", "qty_case": "",
                      "starts_on": "12/20/2026", "ends_on": "12/31/2026", "sale_cost": "",
                      "sale_unit": "EA", "sale_price": "6.99"}]
        res = self.sim.import_sale_file_text(codec.write_table_text(
            codec.SALE_FILE_COLUMNS, sale_rows, preamble=codec.sale_file_preamble()))
        self.assertEqual(res["matched"], 1)
        # on sale date -> 6.99
        s1 = self.sim.register_sale([{"code": cola, "qty": 1}], sale_date="2026-12-21")
        self.assertEqual(s1["lines"][0]["price"], 6.99)
        # outside window -> 7.99
        s2 = self.sim.register_sale([{"code": cola, "qty": 1}], sale_date="2027-01-02")
        self.assertEqual(s2["lines"][0]["price"], 7.99)
        # manual price override wins even during sale
        s3 = self.sim.register_sale([{"code": cola, "qty": 1, "price": 5.00}],
                                    sale_date="2026-12-21")
        self.assertEqual(s3["lines"][0]["price"], 5.00)
        text = self.sim.export_tlog_text("2026-12-21")
        parsed = codec.parse_tlog_text(text)
        self.assertEqual(parsed[0]["lines"][0]["sale_indicator"], "Y")

    def test_sale_errors(self):
        cola, milk = self._load_basic_items()
        with self.assertRaises(KeyError):
            self.sim.register_sale([{"code": "nope", "qty": 1}])
        with self.assertRaises(KeyError):
            self.sim.register_sale([{"code": make_gtin("500000003"), "qty": 1}])  # inactive
        with self.assertRaises(ValueError):
            self.sim.register_sale([])
        with self.assertRaises(ValueError):
            self.sim.register_sale([{"code": cola, "qty": 0}])

    def test_return_and_tlog(self):
        cola, milk = self._load_basic_items()
        self.sim.register_sale([{"code": cola, "qty": 2}], sale_date="2026-12-19")
        res = self.sim.register_return([{"code": cola, "qty": 1}], return_date="2026-12-19",
                                       method=4)
        self.assertEqual(res["txn_type"], "R")
        self.assertEqual(res["return_no"], 1)
        self.assertEqual(res["return_method"], 4)
        self.assertAlmostEqual(res["extension"] if "extension" in res else res["gross_return"], 8.55, places=2)
        text = self.sim.export_tlog_text("2026-12-19")
        raw = [ln.split("\t") for ln in text.splitlines()]
        widths = sorted(len(r) for r in raw)
        self.assertEqual(widths, [22, 36, 40, 104])
        parsed = codec.parse_tlog_text(text)
        rtx = [t for t in parsed if t["txn_type"] == "R"]
        self.assertEqual(len(rtx), 1)
        self.assertEqual(rtx[0]["header"]["return_method_code"], "4")
        self.assertEqual(rtx[0]["header"]["returned_items"], "1")
        self.assertEqual(rtx[0]["lines"][0]["item_code"], cola)
        # remaining net qty after return = 1
        qty, _ = self.sim.sales_since("0000-00-00", cola)
        self.assertEqual(qty, 1.0)


class ImportExportTests(TempDBTestCase):
    def test_categories_import(self):
        text = "CoPOS Generic Item Category Import,,,\n\n" \
               "Category Code\tDescription\tFood Item\tRandom Weight\tCategory Default Margin\n" \
               "GROC\tGrocery\tY\tN\t33.5\n" \
               "PROD\tProduce\tY\tY\t35\n" \
               "\tNo Code Skipped\tY\tN\t33\n"
        res = self.sim.import_categories_text(text)
        self.assertEqual(res["added"], 2)
        self.assertEqual(res["skipped"], 1)
        self.assertEqual(self.sim.category_count(), 2)
        cats = {r["code"]: r for r in self.sim.list_categories()}
        self.assertEqual(cats["PROD"]["random_weight"], "Y")
        self.assertEqual(cats["GROC"]["margin"], 33.5)
        self.assertEqual(self.sim.category_int("GROC"), 1)
        # update existing
        res = self.sim.import_categories_text(
            "Category Code\tDescription\tFood Item\tRandom Weight\tCategory Default Margin\n"
            "GROC\tGrocery Updated\tY\tN\t32\n")
        self.assertEqual(res["updated"], 1)
        cats = {r["code"]: r for r in self.sim.list_categories()}
        self.assertEqual(cats["GROC"]["description"], "Grocery Updated")

    def test_items_import_defaults_updates_and_rename(self):
        cat_rows = [{"code": "GROC", "description": "Grocery", "food_item": "Y",
                     "random_weight": "N", "margin": "33"}]
        self.sim.import_categories_text(codec.write_table_text(codec.CATEGORY_COLUMNS, cat_rows))
        code = make_gtin("600000001")
        rows = [_item_row(code=code, description="First Name", unit_cost="1.50",
                          unit_srp="2.99", qty_on_hand="4", date_added="12/15/2026")]
        res = self.sim.import_items_text(codec.write_table_text(
            codec.ITEM_COLUMNS, rows, preamble=codec.item_preamble()))
        self.assertEqual(res["added"], 1)
        item = self.sim.get_item(code)
        self.assertEqual(item["description"], "First Name")
        self.assertEqual(item["unit_cost"], 1.5)
        self.assertEqual(item["date_added"], "2026-12-15")
        first_int = item["item_int"]
        # template with blank cells must not erase existing values
        upd = _item_row(code=code, description="", unit_cost="", unit_srp="3.49",
                        qty_on_hand="", brand_code="NEWBR", item_units="")
        res = self.sim.import_items_text(codec.write_table_text(codec.ITEM_COLUMNS, [upd]))
        self.assertEqual(res["updated"], 1)
        item = self.sim.get_item(code)
        self.assertEqual(item["description"], "First Name")
        self.assertEqual(item["unit_cost"], 1.5)
        self.assertEqual(item["unit_srp"], 3.49)
        self.assertEqual(item["brand_code"], "NEWBR")
        self.assertEqual(item["item_int"], first_int)
        self.assertEqual(item["department"], "1")
        # old_code rename
        new_code = make_gtin("600000002")
        ren = _item_row(code=new_code, description="Renamed", old_code=code)
        res = self.sim.import_items_text(codec.write_table_text(codec.ITEM_COLUMNS, [ren]))
        self.assertEqual(res["updated"], 1)
        self.assertIsNone(self.sim.get_item(code))
        renamed = self.sim.get_item(new_code)
        self.assertIsNotNone(renamed)
        self.assertEqual(renamed["description"], "Renamed")

    def test_pricing_import_and_unknown(self):
        code = make_gtin("600000010")
        self.sim.import_items_text(codec.write_table_text(codec.ITEM_COLUMNS, [
            _item_row(code=code, description="Pricing Item", unit_cost="2", unit_srp="3")]))
        rows = [
            {"code": code, "description": "Pricing Item", "unit_cost": "$2.50", "unit_srp": "$4.49",
             "qty_case": "12", "case_cost": "$27.00", "case_retail": "$53.88"},
            {"code": "999999999999", "description": "Ghost", "unit_cost": "1", "unit_srp": "2",
             "qty_case": "", "case_cost": "", "case_retail": ""},
        ]
        res = self.sim.import_pricing_text(codec.write_table_text(
            codec.PRICING_COLUMNS, rows, preamble=codec.pricing_preamble()))
        self.assertEqual(res["matched"], 1)
        self.assertEqual(res["unknown"], ["999999999999"])
        item = self.sim.get_item(code)
        self.assertEqual(item["unit_cost"], 2.5)
        self.assertEqual(item["unit_srp"], 4.49)
        self.assertEqual(item["qty_case"], 12.0)
        self.assertEqual(item["case_cost"], 27.0)

    def test_counts_and_locations_import(self):
        code = make_gtin("600000020")
        self.sim.import_items_text(codec.write_table_text(codec.ITEM_COLUMNS, [
            _item_row(code=code, description="Count Item", qty_on_hand="9")]))
        text = codec.write_table_text(codec.COUNT_COLUMNS, [
            {"code": code, "quantity": "4", "description": "Count Item"},
            {"code": "999999999999", "quantity": "1", "description": "Unknown"},
        ])
        res = self.sim.import_counts_text(text, month="2026-12")
        self.assertEqual(res["matched"], 1)
        self.assertEqual(res["unknown"], ["999999999999"])
        self.assertEqual(self.sim.get_item(code)["qty_on_hand"], 4.0)
        self.assertEqual(self.sim.counts_summary("2026-12")["units"], 4.0)
        loc_text = "Location Code\tDescription\tLinear Feet\n1a.1\tAisle 1\t2\nCOOL\tCooler\t4\n"
        res = self.sim.import_locations_text(loc_text)
        self.assertEqual(res["stored"], 2)
        n = self.sim.conn.execute("SELECT COUNT(*) FROM locations").fetchone()[0]
        self.assertEqual(n, 2)

    def test_exports_roundtrip_and_movement(self):
        seed = self.sim.seed_dirty_demo(today="2026-12-19")
        items_text = self.sim.export_items_text()
        parsed_items = codec.parse_table_text(items_text, codec.ITEM_COLUMNS)
        self.assertEqual(len(parsed_items), 18)
        self.assertEqual({p["code"] for p in parsed_items},
                         {p["code"] for p in self.sim.list_items()})
        # round-trip item file into a fresh simulator
        db2_path = os.path.join(self.tmp, "copy.db")
        sim2 = CoPOSSim(db2_path)
        try:
            cat_parsed = codec.parse_category_text(self.sim.export_categories_text())
            sim2.import_categories_text(self.sim.export_categories_text())
            res = sim2.import_items_text(items_text)
            self.assertEqual(res["added"], 18)
            self.assertEqual(len(cat_parsed), 8)
            # prices preserved
            src = self.sim.find_item(make_gtin("400123461"))
            dst = sim2.find_item(make_gtin("400123461"))
            self.assertEqual(dst["unit_srp"], src["unit_srp"])
            self.assertEqual(dst["qty_on_hand"], src["qty_on_hand"])
            self.assertEqual(dst["date_added"], src["date_added"])
            self.assertEqual(dst["sale_starts"], src["sale_starts"])
        finally:
            sim2.close()
        # movement: Kettle chips sold 2 ten days ago; 30d/3mo/6mo all >= 2
        mov_text = self.sim.export_movement_text(today="2026-12-19")
        mov = {r["code"]: r for r in codec.parse_movement_text(mov_text)}
        self.assertGreaterEqual(mov[make_gtin("400123460")]["sold_30d"], 2.0)
        self.assertGreaterEqual(mov[make_gtin("400123460")]["sold_6mo"], 2.0)
        self.assertEqual(mov[make_gtin("400123459")]["inactive"], "Y")
        # alt-code sale counted under the item's own code
        self.assertEqual(mov[make_gtin("400123458")]["sold_6mo"], 1.0)
        # counts export: snapshot rows = item count; IN-name content parses
        counts_text = self.sim.export_counts_text("2026-12")
        crows = codec.parse_counts_text(counts_text)
        self.assertEqual(len(crows), 18)
        self.assertEqual(self.sim.counts_summary("2026-12")["rows"], 18)
        # pricing export only rows with a price (all demo items have srp)
        price_parsed = codec.parse_pricing_text(self.sim.export_pricing_text())
        self.assertGreater(len(price_parsed), 0)

    def test_export_files_detected_by_name(self):
        self.sim.seed_dirty_demo(today="2026-12-19")
        paths = {
            "items": os.path.join(self.tmp, "ITEMS001.TXT"),
            "categories": os.path.join(self.tmp, "ITMCAT.TXT"),
            "pricing": os.path.join(self.tmp, "IPTMP001.TXT"),
            "counts": os.path.join(self.tmp, "IN202612.TXT"),
            "tlog": os.path.join(self.tmp, "tx121926.txt"),
        }
        with open(paths["items"], "w") as fh:
            fh.write(self.sim.export_items_text())
        with open(paths["categories"], "w") as fh:
            fh.write(self.sim.export_categories_text())
        with open(paths["pricing"], "w") as fh:
            fh.write(self.sim.export_pricing_text())
        with open(paths["counts"], "w") as fh:
            fh.write(self.sim.export_counts_text("2026-12"))
        with open(paths["tlog"], "w") as fh:
            fh.write(self.sim.export_tlog_text("2026-12-19"))
        self.assertEqual(codec.detect_kind(paths["items"]), "items")
        self.assertEqual(codec.detect_kind(paths["categories"]), "categories")
        self.assertEqual(codec.detect_kind(paths["pricing"]), "pricing")
        self.assertEqual(codec.detect_kind(paths["counts"]), "counts")
        self.assertEqual(codec.detect_kind(paths["tlog"]), "tlog")

    def test_import_file_by_detection(self):
        self.sim.seed_dirty_demo(today="2026-12-19")
        items_path = os.path.join(self.tmp, "ITEMS111.TXT")
        existing = self.sim.find_item(make_gtin("400123460"))
        new_code = make_gtin("700000001")
        rows = [
            _item_row(code=existing["code"], description=existing["description"],
                      unit_cost="1.85", unit_srp="4.99", category_code="CHIP"),
            _item_row(code=new_code, description="Brand New Item", unit_srp="3.99",
                      unit_cost="2.00", category_code="GROC"),
        ]
        with open(items_path, "w") as fh:
            fh.write(codec.write_table_text(codec.ITEM_COLUMNS, rows, preamble=codec.item_preamble()))
        res = self.sim.import_file(items_path)
        self.assertEqual(res["kind"], "items")
        self.assertEqual(res["updated"], 1)
        self.assertEqual(res["added"], 1)
        self.assertEqual(self.sim.item_count(), 19)
        self.assertEqual(self.sim.get_item(new_code)["description"], "Brand New Item")
        # unknown extension falls back on content
        odd_path = os.path.join(self.tmp, "mystery.dat")
        with open(odd_path, "w") as fh:
            fh.write(codec.write_table_text(codec.CATEGORY_COLUMNS, [
                {"code": "BULK", "description": "Bulk Foods", "food_item": "Y",
                 "random_weight": "Y", "margin": "35"}], preamble=codec.category_preamble()))
        res = self.sim.import_file(odd_path)
        self.assertEqual(res["kind"], "categories")
        self.assertEqual(res["updated"], 1)  # BULK exists in demo -> update


class AppSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="copos-appsrc-")
        self.dbs = os.path.join(self.tmp, "databases")
        self.ids = build_app_fixture(self.dbs)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_app_source_reads_current_barcode_fields(self):
        from copos_sources import AppCatalogSource
        tmp = tempfile.mkdtemp(prefix="copos-appsrc-new-")
        try:
            dbs = os.path.join(tmp, "databases")
            os.makedirs(dbs)
            conn = sqlite3.connect(os.path.join(dbs, "chips.db"))
            conn.execute("""CREATE TABLE products (
                upc TEXT PRIMARY KEY, title TEXT DEFAULT '', brand TEXT DEFAULT '',
                vendor TEXT DEFAULT '', category TEXT DEFAULT '', size TEXT DEFAULT '',
                srp REAL, cost REAL, shelf_stock INTEGER DEFAULT 0,
                back_stock INTEGER DEFAULT 0, quantity_on_hand INTEGER DEFAULT 0,
                lookup_status TEXT DEFAULT 'found')""")
            conn.execute(
                "INSERT INTO products (upc,title,brand,vendor,category,size,srp,cost,"
                "shelf_stock,back_stock,quantity_on_hand) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("012000161155", "Test Chips", "Acme", "Vendor Co", "Chips",
                 "8 oz", 4.99, 2.25, 3, 2, 5))
            conn.commit()
            conn.close()
            src = AppCatalogSource(dbs)
            src.reload()
            it = src.get_item("012000161155")
            self.assertEqual(it["unit_srp"], 4.99)
            self.assertEqual(it["unit_cost"], 2.25)
            self.assertEqual(it["qty_on_hand"], 5.0)
            self.assertEqual(it["description"], "Test Chips")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_app_source_database_labels_are_sorted_alphabetically(self):
        import json
        from copos_sources import AppCatalogSource
        with open(os.path.join(self.dbs, "order.json"), "w", encoding="utf-8") as fh:
            json.dump(["Dairy", "Chips"], fh)
        app = AppCatalogSource(self.dbs)
        self.assertEqual([d["label"] for d in app.databases], ["Chips", "Dairy"])

    def test_app_source_loads_dedupes_and_maps_fields(self):
        from copos_sources import AppCatalogSource, SourceUnavailable
        app = AppCatalogSource(self.dbs)
        self.assertEqual(app.kind, "app")
        self.assertTrue(app.read_only)
        self.assertEqual(app.item_count(), 5)
        self.assertEqual(app.raw_product_count, 6)
        self.assertEqual(app.category_count(), 5)
        labels = {d["label"] for d in app.databases}
        self.assertEqual(labels, {"Chips", "Dairy"})
        self.assertTrue(all(not d.get("error") for d in app.databases))
        # duplicate GTIN chooses the row with stock > 0 (Chips), not the 0-qty Dairy copy
        dup = app.get_item(self.ids["dup"])
        self.assertEqual(dup["source_db"], "Chips")
        self.assertEqual(dup["description"], "Duplicate Chips 13 oz")
        self.assertEqual(dup["brand_display"], "Late July")
        self.assertTrue(dup["brand_code"].startswith("LATEJU"))
        self.assertLessEqual(len(dup["brand_code"]), 6)
        # price = lowest_price if positive, else highest_price
        c1 = app.get_item(self.ids["c1"])
        self.assertEqual(c1["unit_srp"], 7.99)
        self.assertEqual(c1["qty_on_hand"], 1.0)
        self.assertEqual(c1["item_units"], "EA")
        self.assertEqual(c1["description"], "Coca-Cola 12 Pack Cans 12 oz")
        c2 = app.find_item(self.ids["c2"])
        self.assertEqual(c2["unit_srp"], 4.99)
        self.assertEqual(c2["brand_display"], "Horizon")
        # random-weight-style category -> LBS, missing price stays None
        c3 = app.find_item(self.ids["c3"])
        self.assertEqual(c3["unit_units"] if "unit_units" in c3 else c3["item_units"], "LBS")
        self.assertEqual(c3["random_weight"], "Y")
        self.assertIsNone(c3["unit_srp"])
        plu = app.find_item(".1001")
        self.assertIsNotNone(plu)
        self.assertEqual(plu["description"], "Organic Rolled Oats")
        self.assertEqual(plu["item_units"], "LBS")
        self.assertEqual(plu["unit_srp"], 1.49)
        self.assertEqual(app.find_item("1001")["code"], ".1001")  # PLU canonical alias
        self.assertEqual(app.find_item("0" + self.ids["c1"])["code"], self.ids["c1"])
        # categories: unique <= 8 char codes, title-case descriptions
        cats = app.list_categories()
        codes = [c["code"] for c in cats]
        self.assertEqual(len(set(codes)), len(codes))
        self.assertTrue(all(0 < len(c) <= 8 and c == c.upper() for c in codes))
        descs = {c["description"] for c in cats}
        self.assertTrue({"Beverages", "Bulk Foods", "Chips & Snacks", "Dairy", "Produce"} <= descs)
        by_desc = {c["description"]: c for c in cats}
        self.assertEqual(by_desc["Produce"]["random_weight"], "Y")
        self.assertEqual(by_desc["Dairy"]["random_weight"], "N")
        self.assertEqual(c3["category_code"], by_desc["Produce"]["code"])
        self.assertGreater(app.category_int(c3["category_code"]), 0)
        # search + counts + summary
        self.assertEqual(app.list_items("milk")[0]["code"], self.ids["c2"])
        self.assertIn(self.ids["dup"], {r["code"] for r in app.list_items("chips")})
        self.assertEqual(len(app.list_items(limit=2)), 2)
        cs = app.counts_summary("2026-12")
        self.assertEqual(cs["rows"], 5)
        self.assertAlmostEqual(cs["units"], 88.0)
        self.assertEqual(app.sales_summary()["sales_count"], 0)
        self.assertIn("read-only", app.summary_line())
        self.assertEqual(app.get_meta("tax_rate", "x"), "7.0")
        self.assertEqual(app.active_sale_price(c1, "2026-12-19"), (7.99, False))
        # reload picks up a newly added product
        conn = sqlite3.connect(os.path.join(self.dbs, "dairy.db"))
        try:
            c4 = make_gtin("400123469")
            conn.execute(
                "INSERT INTO products(upc,title,brand,category,size,lowest_price,highest_price,"
                "quantity_on_hand,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (c4, "Reloaded Yogurt", "TestBrand", "Dairy", "6 oz", 2.50, 2.50, 3, "2026-12-18T00:00:00Z"))
            conn.commit()
        finally:
            conn.close()
        self.assertIsNone(app.get_item(c4))
        app.reload()
        self.assertEqual(app.item_count(), 6)
        self.assertEqual(app.get_item(c4)["description"], "Reloaded Yogurt")
        # write operations are refused loudly
        with self.assertRaises(SourceUnavailable):
            app.register_sale([{"code": self.ids["c1"], "qty": 1}])
        with self.assertRaises(SourceUnavailable):
            app.save_item({"code": "x", "description": "y"})
        with self.assertRaises(SourceUnavailable):
            app.backup_database(os.path.join(self.tmp, "x.db"))

    def test_app_source_exports_and_reports(self):
        from copos_sources import AppCatalogSource, SourceUnavailable
        app = AppCatalogSource(self.dbs)
        items_text = app.export_items_text()
        parsed = codec.parse_table_text(items_text, codec.ITEM_COLUMNS)
        self.assertEqual(len(parsed), 5)
        self.assertEqual({p["code"] for p in parsed},
                         {self.ids["c1"], self.ids["dup"], self.ids["c2"], self.ids["c3"], ".1001"})
        cats_text = app.export_categories_text()
        self.assertEqual(len(codec.parse_category_text(cats_text)), 5)
        pricing = codec.parse_pricing_text(app.export_pricing_text())
        self.assertEqual(len(pricing), 4)  # Bananas has no price
        counts = codec.parse_counts_text(app.export_counts_text("2026-12"))
        self.assertEqual(len(counts), 5)
        self.assertAlmostEqual(sum(c["quantity"] for c in counts), 88.0)
        movement = codec.parse_movement_text(app.export_movement_text(today="2026-12-19"))
        self.assertEqual(len(movement), 5)
        with self.assertRaises(SourceUnavailable):
            app.export_tlog_text("2026-12-19")
        val = app.inventory_valuation_text()
        self.assertIn("APP DATABASE VIEW", val)
        self.assertIn("Items: 5", val)
        self.assertIn("Items without cost", val)
        recap = app.sales_recap_text()
        self.assertIn("No sales transactions", recap)
        self.assertIn("APP DATABASE", app.items_missing_cost_text())


class EditingAndReportTests(TempDBTestCase):
    def test_item_crud_plu_merge_delete_and_fields(self):
        # .PLU auto-assign and duplicate/validation rules
        res = self.sim.save_item({"code": ".PLU", "description": "First New Item",
                                  "department": "1", "unit_cost": "1.00", "margin": "33",
                                  "unit_srp": "1.49", "qty_on_hand": "4", "item_units": "EA"})
        self.assertEqual(res["action"], "added")
        self.assertEqual(res["code"], "1001")
        self.assertIsNotNone(self.sim.get_item("1001"))
        self.assertEqual(self.sim.get_item("1001")["item_int"], 1)
        res2 = self.sim.save_item({"code": ".PLU", "description": "Second New Item"})
        self.assertEqual(res2["code"], "1002")
        with self.assertRaises(ValueError):
            self.sim.save_item({"code": "1001", "description": "Duplicate"})
        with self.assertRaises(ValueError):
            self.sim.save_item({"code": "9000", "description": ""})
        # explicit edit clears fields that are blank
        self.sim.save_item({"code": "1001", "description": "Renamed Item", "brand_code": "",
                            "unit_srp": "", "active": "Y"}, original_code="1001")
        edited = self.sim.get_item("1001")
        self.assertEqual(edited["description"], "Renamed Item")
        self.assertIsNone(edited["unit_srp"])
        # partial update touches only supplied fields
        updated = self.sim.update_item_fields("1001", {"brand_code": "NEWBR", "unit_srp": "2.49"})
        self.assertEqual(updated["brand_code"], "NEWBR")
        self.assertEqual(updated["unit_srp"], 2.49)
        self.assertEqual(updated["description"], "Renamed Item")
        # rename moves item and sales references
        self.sim.save_item({"code": "9001", "description": "Chips For Merge", "unit_srp": "3.99",
                            "qty_on_hand": "5"})
        self.sim.save_item({"code": "9002", "description": "Chips Target", "unit_srp": "4.49"})
        self.sim.register_sale([{"code": "9001", "qty": 1}], sale_date="2026-12-19")
        # delete blocked by sales history
        with self.assertRaises(ValueError):
            self.sim.delete_item("9001")
        merged = self.sim.merge_items("9001", "9002")
        self.assertEqual(merged["sales_lines_moved"], 1)
        self.assertIsNone(self.sim.get_item("9001"))
        self.assertIsNotNone(self.sim.get_item("9002"))
        lines = self.sim.conn.execute(
            "SELECT COUNT(*) FROM sales_lines WHERE item_code='9002'").fetchone()[0]
        self.assertEqual(lines, 1)
        # item without sales can be deleted
        self.assertIsNotNone(self.sim.get_item("1002"))
        self.assertTrue(self.sim.delete_item("1002"))
        self.assertIsNone(self.sim.get_item("1002"))
        # rename on edit moves sales references
        self.sim.save_item({"code": "9003", "description": "Chips Target Renamed"},
                           original_code="9002")
        self.assertIsNone(self.sim.get_item("9002"))
        self.assertEqual(self.sim.get_item("9003")["description"], "Chips Target Renamed")
        n = self.sim.conn.execute("SELECT COUNT(*) FROM sales_lines WHERE item_code='9003'").fetchone()[0]
        self.assertEqual(n, 1)
        # find_item resolves canonical variants
        self.assertIsNotNone(self.sim.find_item("9003"))
        # 1002 was deleted above, so the next free PLU is 1002 again
        self.assertEqual(self.sim.next_plu(), "1002")

    def test_replace_text_categories_locations_counts(self):
        self.sim.import_items_text(codec.write_table_text(codec.ITEM_COLUMNS, [
            _item_row(code="800000001", description="Old CHIP Bag", pack_size="8 oz",
                      receipt_desc="OLD CHIP BAG", category_code="GROC")]))
        res = self.sim.replace_item_text("chip", "Crisp")
        self.assertEqual(res["changed"], 1)
        item = self.sim.get_item("800000001")
        self.assertEqual(item["description"], "Old Crisp Bag")
        self.assertEqual(item["receipt_desc"], "OLD Crisp BAG")
        # categories CRUD
        c = self.sim.save_category({"code": "NEWCAT", "description": "New Category",
                                    "food_item": "Y", "random_weight": "N", "margin": "35"})
        self.assertEqual(c["action"], "added")
        self.assertEqual(self.sim.category_int("NEWCAT"), 1)
        long_res = self.sim.save_category({"code": "LONGCODE123", "description": "Too long code"})
        self.assertEqual(long_res["code"], "LONGCODE")
        self.assertEqual(self.sim.conn.execute(
            "SELECT COUNT(*) FROM categories WHERE code='LONGCODE'").fetchone()[0], 1)  # truncated to 8
        with self.assertRaises(ValueError):
            self.sim.save_category({"code": "NEWCAT", "description": "Dup"})
        self.sim.update_item_fields("800000001", {"category_code": "NEWCAT"})
        with self.assertRaises(ValueError):
            self.sim.delete_category("NEWCAT")  # in use
        renamed = self.sim.save_category({"code": "RENAMED", "description": "Renamed Cat",
                                          "food_item": "N", "random_weight": "Y", "margin": "30"},
                                         original_code="NEWCAT")
        self.assertEqual(renamed["action"], "updated")
        self.assertEqual(self.sim.get_item("800000001")["category_code"], "RENAMED")
        self.sim.save_category({"code": "OTHER", "description": "Other Cat"})
        moved = self.sim.merge_categories("RENAMED", "OTHER")
        self.assertEqual(moved["items_moved"], 1)
        self.assertEqual(self.sim.get_item("800000001")["category_code"], "OTHER")
        self.assertIsNone(self.sim.conn.execute(
            "SELECT 1 FROM categories WHERE code='RENAMED'").fetchone())
        # locations
        self.sim.save_location("1a.1", "Aisle 1 Top", "2")
        self.sim.save_location("COOL", "Cooler", "4")
        self.assertEqual(len(self.sim.list_locations()), 2)
        self.sim.delete_location("1a.1")
        self.assertEqual(len(self.sim.list_locations()), 1)
        # periodic count sets QOH and stores snapshot
        cnt = self.sim.record_count("800000001", "7", month="2026-12")
        self.assertEqual(cnt["qty"], 7.0)
        self.assertEqual(self.sim.get_item("800000001")["qty_on_hand"], 7.0)
        self.assertEqual(self.sim.counts_summary("2026-12")["rows"], 1)
        with self.assertRaises(ValueError):
            self.sim.record_count("800000001", "-1")

    def test_pricing_helpers_reports_backup_void(self):
        self.assertEqual(CoPOSSim.price_from_margin(1.0, 40), 1.67)
        self.assertEqual(CoPOSSim.price_from_margin(4.50, 33), 6.72)
        self.assertEqual(CoPOSSim.margin_from_price(1.0, 2.0), 50.0)
        with self.assertRaises(ValueError):
            CoPOSSim.price_from_margin(1.0, 100)
        seed = self.sim.seed_dirty_demo(today="2026-12-19")
        self.assertEqual(seed["items"], 18)
        recap = self.sim.sales_recap_text("2026-12-19", "2026-12-19")
        self.assertIn("CoPOS SALES RECAP", recap)
        self.assertIn("Transactions : 1", recap)
        self.assertIn("Returns      : 1", recap)
        self.assertIn("TENDERS (sales)", recap)
        dept = self.sim.department_sales_text("2026-12-19", "2026-12-19")
        self.assertIn("CoPOS DEPARTMENT SALES", dept)
        self.assertIn("TOTAL", dept)
        rets = self.sim.returns_report_text("2026-12-19", "2026-12-19")
        self.assertIn("CoPOS RETURNS", rets)
        self.assertIn("Whole Milk 1 Gallon", rets)
        top = self.sim.top_items_report_text(limit=5, date_from="2026-11-01", date_to="2026-12-19")
        self.assertIn("CoPOS TOP ITEMS", top)
        self.assertIn("Coca-Cola", top)
        val = self.sim.inventory_valuation_text()
        self.assertIn("CoPOS INVENTORY VALUATION", val)
        self.assertIn("Cost value", val)
        self.assertIn("Items missing cost: 3", val)  # active items only
        missing = self.sim.items_missing_cost_text()
        self.assertIn("ITEMS MISSING COST", missing)
        self.assertIn("local honey 1lb jar", missing)
        # sale price report after assigning a sale price in a window
        code = make_gtin("400123460")
        self.sim.update_item_fields(code, {"sale_price": "3.99", "sale_starts": "12/18/2026",
                                           "sale_ends": "12/24/2026"})
        on_sale = self.sim.items_on_sale_text("2026-12-19")
        self.assertIn("Kettle Chips Sea Salt 8 oz", on_sale)
        self.assertIn("1 sale price(s) active", on_sale)
        # void excludes the sale from recap
        v = self.sim.void_sale("2026-12-19", txn_no=1)
        self.assertEqual(v["void_flag"], "Y")
        recap2 = self.sim.sales_recap_text("2026-12-19", "2026-12-19")
        self.assertIn("Transactions : 0", recap2)
        # backup produces a readable SQLite copy
        bpath = os.path.join(self.tmp, "backup.db")
        self.sim.backup_database(bpath)
        self.assertTrue(os.path.isfile(bpath) and os.path.getsize(bpath) > 0)
        bconn = sqlite3.connect(bpath)
        try:
            self.assertEqual(bconn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 18)
        finally:
            bconn.close()

    def test_large_dataset_import_is_linear(self):
        n = 4000
        rows = []
        for i in range(n):
            row = {k: "" for k in codec.ITEM_KEYS}
            row.update({
                "code": f"{i:011d}" + "0", "description": f"Bulk Item {i}", "department": "1",
                "category_code": "GROC", "brand_code": "BR", "vendor_code": "UNFI",
                "unit_cost": "1.00", "margin": "33", "unit_srp": "1.99", "item_units": "EA",
                "food_item": "Y", "random_weight": "N", "ebt_eligible": "Y",
                "discountable": "Y", "taxable": "N", "qty_on_hand": "5", "active": "Y",
                "date_added": "12/15/2026",
            })
            rows.append(row)
        text = codec.write_table_text(codec.ITEM_COLUMNS, rows, preamble=codec.item_preamble())
        t0 = time.time()
        res = self.sim.import_items_text(text, "ITEMS001.TXT")
        elapsed = time.time() - t0
        self.assertEqual(res["added"], n)
        self.assertEqual(self.sim.item_count(), n)
        self.assertLess(elapsed, 10.0)  # previously quadratic; now ~0.5s for 5000
        ints = [r[0] for r in self.sim.conn.execute("SELECT item_int FROM items").fetchall()]
        self.assertEqual(len(set(ints)), n)
        self.assertEqual(min(ints), 1)
        self.assertEqual(max(ints), n)


class XlsxImportTests(TempDBTestCase):
    def test_xlsx_parse_and_import_roundtrip(self):
        import copos_xlsx
        from copos_sim_db import flag_yes
        ITEM_KEYS = codec.ITEM_KEYS
        path = build_xlsx_fixture(os.path.join(self.tmp, "itemdb.xlsx"))
        meta, rows = copos_xlsx.read_copos_item_xlsx(path)
        self.assertEqual(len(rows), 3)
        self.assertEqual(meta["sheet"], "Sheet1")
        self.assertEqual(len(meta["preamble"]), 2)
        self.assertIn("Item Database (4.1)", meta["preamble"][0])
        self.assertEqual(meta["ignored_headers"], ["Mystery Column"])
        self.assertEqual(meta["extra_headers"], ["WIC Status", "Country of Origin", "Inactive"])
        # Every header in the real 77-column export maps to an item key or an extra
        mapped = {copos_xlsx.HEADER_MAP[copos_xlsx._nh(h)] for h in XLSX_ITEM_HEADERS}
        self.assertTrue(set(ITEM_KEYS) <= mapped, set(ITEM_KEYS) - mapped)
        self.assertTrue({"wic_status", "country_of_origin", "inactive"} <= mapped)

        res = self.sim.import_file(path)
        self.assertEqual(res["kind"], "xlsx_items")
        self.assertEqual(res["parsed"], 3)
        self.assertEqual(res["added"], 3)
        self.assertEqual(res["updated"], 0)
        self.assertEqual(res["skipped"], 0)
        self.assertEqual(res["categories_added"], 2)
        self.assertEqual(res["errors"], [])
        self.assertIn("WIC Status", res["extra_headers"])
        self.assertEqual(self.sim.item_count(), 3)
        self.assertEqual(self.sim.category_count(), 2)
        self.assertEqual({r["code"] for r in self.sim.list_categories()}, {"BEV", "PROD"})
        self.assertTrue(all(r["description"] == "" for r in self.sim.list_categories()))

        item = self.sim.get_item("012000161001")  # apostrophe stripped
        self.assertIsNotNone(item)
        self.assertEqual(item["description"], "Test XLSX Item One")
        self.assertEqual(item["vendor_sku"], "00310082")  # apostrophe stripped
        self.assertEqual(item["alt_code"], "026938626600")
        self.assertEqual(item["location"], "13051")
        self.assertEqual(item["category_code"], "BEV")
        self.assertEqual(item["taxable"], "Y2")  # dirty tax class preserved
        self.assertTrue(flag_yes(item["taxable"]))
        self.assertEqual(item["unit_cost"], 4.5)
        self.assertEqual(item["unit_srp"], 7.99)
        self.assertEqual(item["margin"], 33.33)
        self.assertEqual(item["case_retail"], 39.95)
        self.assertEqual(item["qty_case"], 12)
        self.assertEqual(item["pack_size"], "12 oz")
        self.assertEqual(item["keyword1"], "k1")
        self.assertEqual(item["shelf_tag_status"], "YYNNNNNN")
        self.assertEqual(item["green_local"], "Y")
        self.assertEqual(item["green_regional"], "")  # whitespace-only -> blank
        self.assertEqual(item["basics"], "Y")
        self.assertEqual(item["sale_price"], 5.99)
        self.assertEqual(item["sale_starts"], "2026-11-14")  # Excel serial converted
        self.assertEqual(item["sale_ends"], "2026-12-29")
        self.assertEqual(item["sale_with_member_disc"], "Y")
        self.assertEqual(item["flyer_type"], "COD")
        self.assertIsNone(item["qty_on_hand"])  # blank QOH stays NULL, not 0
        self.assertEqual(item["date_added"], "2023-08-31")  # serial 45169
        self.assertEqual(item["date_last_sold"], "2026-09-09")
        self.assertEqual(item["sales_6mo"], 10.0)
        self.assertEqual(item["item_int"], 9539)
        self.assertEqual(item["allergen_string"], "Y")
        self.assertEqual(item["active"], "Y")

        item2 = self.sim.get_item("379")  # code apostrophe stripped
        self.assertIsNotNone(item2)
        self.assertEqual(item2["description"], "NUT MIX DLX SALTED")
        self.assertEqual(item2["active"], "N")
        self.assertEqual(item2["taxable"], "N")
        self.assertEqual(item2["qty_on_hand"], -2.0)
        self.assertEqual(item2["item_units"], "LBS")
        self.assertEqual(item2["random_weight"], "Y")
        self.assertEqual(item2["shelf_tags"], "")  # blank preserved (not default Y)
        self.assertEqual(item2["date_added"], "2023-04-11")
        self.assertEqual(item2["item_int"], 12)
        self.assertEqual(item2["category_code"], "PROD")
        self.assertIsNone(self.sim.find_item("379"))
        self.assertIsNotNone(self.sim.find_item("379", include_inactive=True))

        item3 = self.sim.get_item("ABC123")
        self.assertIsNotNone(item3)
        self.assertEqual(item3["description"], "'NDUJA")  # apostrophe kept in names
        self.assertEqual(item3["receipt_desc"], "'NDUJA")
        self.assertEqual(item3["active"], "Y")  # fallback from Inactive=N
        self.assertEqual(item3["taxable"], "Y3")
        self.assertEqual(item3["random_weight"], "UNFI")  # dirty value preserved
        self.assertIsNone(item3["qty_on_hand"])
        self.assertEqual(item3["item_int"], 500)
        self.assertEqual(item3["category_code"], "")
        self.assertEqual(self.sim._next_item_int(), 9540)

        # Tax codes Y1/Y2/Y3 count as taxable at the register; the item's sale
        # window (2026-11-14..2026-12-29) applies on 2026-12-19 -> $5.99 + 7% tax
        sale = self.sim.register_sale([{"code": "012000161001", "qty": 1}],
                                      sale_date="2026-12-19")
        self.assertAlmostEqual(sale["lines"][0]["price"], 5.99, places=2)
        self.assertAlmostEqual(sale["sales_tax"], 0.42, places=2)
        self.assertAlmostEqual(sale["total_sale"], 6.41, places=2)
        sale3 = self.sim.register_sale([{"code": "ABC123", "qty": 1}],
                                       sale_date="2026-12-19")
        self.assertAlmostEqual(sale3["sales_tax"], 1.15, places=2)

        # export preserves the dirty tax code
        exported = codec.parse_table_text(self.sim.export_items_text(), codec.ITEM_COLUMNS)
        self.assertEqual(len(exported), 3)
        row = [r for r in exported if r["code"] == "012000161001"][0]
        self.assertEqual(row["taxable"], "Y2")

        # idempotent re-import: full snapshot updates, no duplicates
        res2 = self.sim.import_file(path)
        self.assertEqual(res2["added"], 0)
        self.assertEqual(res2["updated"], 3)
        self.assertEqual(res2["skipped"], 0)
        self.assertEqual(res2["categories_added"], 0)
        self.assertEqual(self.sim.item_count(), 3)
        self.assertEqual(self.sim.category_count(), 2)

        # detection + rejected legacy/broken files
        self.assertEqual(codec.detect_kind(path), "xlsx_items")
        bad = os.path.join(self.tmp, "broken.xlsx")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write("not a zip workbook")
        err = self.sim.import_file(bad)
        self.assertEqual(err["kind"], "xlsx_items")
        self.assertIn("error", err)
        self.assertIn("Not an XLSX", err["error"])
        legacy = os.path.join(self.tmp, "old.xls")
        with open(legacy, "wb") as fh:
            fh.write(b"legacy")
        err2 = self.sim.import_file(legacy)
        self.assertIn("legacy .xls not supported", err2["error"])
        self.assertEqual(codec.detect_kind(legacy), "xls_items")
        self.assertEqual(self.sim.item_count(), 3)

    def test_xlsx_bad_header_rejected(self):
        path = os.path.join(self.tmp, "other.xlsx")
        build_copos_xlsx(path, [["Hello"], ["World"], ["Foo", "Bar"], ["1", "2"]])
        with self.assertRaises(ValueError) as ctx:
            list(__import__("copos_xlsx").iter_copos_item_xlsx(path, {}))
        self.assertIn("Not a CoPOS Item Database export", str(ctx.exception))
        res = self.sim.import_file(path)
        self.assertIn("error", res)
        self.assertEqual(self.sim.item_count(), 0)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="copos-sim-cli-")
        self.db = os.path.join(self.tmp, "copos.db")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, *args):
        proc = subprocess.run([sys.executable, os.path.join(HERE, "copos_sim_cli.py"),
                               "--db", self.db, *args],
                              capture_output=True, text=True, timeout=60)
        return proc

    def test_cli_init_sale_export_flow(self):
        p = self._run("init", "--demo", "--today", "2026-12-19")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Seeded dirty demo data", p.stdout)
        p = self._run("list-items", "--search", "chips")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("chip", p.stdout.lower())
        p = self._run("sale", "012000161001:1", ".1001:0.5", "--date", "2026-12-19")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Sale #", p.stdout)
        p = self._run("summary")
        self.assertIn("Sales: 4", p.stdout)
        out_items = os.path.join(self.tmp, "out", "ITEMS001.TXT")
        p = self._run("export", "items", out_items)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(os.path.isfile(out_items))
        out_tlog = os.path.join(self.tmp, "out", "tx121926.txt")
        p = self._run("export", "tlog", out_tlog, "--date", "2026-12-19")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Wrote tlog", p.stdout)
        p = self._run("detect", out_items, out_tlog)
        self.assertIn("items", p.stdout)
        self.assertIn("tlog", p.stdout)
        # fresh empty DB
        self.db = os.path.join(self.tmp, "empty.db")
        p = self._run("init")
        self.assertIn("Initialised empty", p.stdout)

    def test_cli_xlsx_import_and_detect(self):
        path = build_xlsx_fixture(os.path.join(self.tmp, "itemdb.xlsx"))
        p = self._run("init")
        self.assertEqual(p.returncode, 0, p.stderr)
        p = self._run("detect", path)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("xlsx_items", p.stdout)
        p = self._run("import", path)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("xlsx_items imported", p.stdout)
        self.assertIn("parsed=3", p.stdout)
        self.assertIn("added=3", p.stdout)
        self.assertIn("categories_added=2", p.stdout)
        p = self._run("list-items", "--search", "NUT MIX")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("379", p.stdout)
        self.assertIn("NUT MIX DLX SALTED", p.stdout)
        p = self._run("summary")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Items: 3", p.stdout)
        self.assertIn("Categories: 2", p.stdout)
        p = self._run("import", path)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("updated=3", p.stdout)

    def test_cli_app_source_mode_and_sources(self):
        app_dir = os.path.join(self.tmp, "databases")
        ids = build_app_fixture(app_dir)
        p = self._run("--source", "app", "--app-db", app_dir, "list-items", "--search", "milk")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("1 item(s):", p.stdout)
        self.assertIn("Whole Milk 1 Gallon", p.stdout)
        self.assertIn("src=Dairy", p.stdout)
        p = self._run("--source", "app", "--app-db", app_dir, "list-items", "--limit", "2")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("2 item(s):", p.stdout)
        p = self._run("--source", "app", "--app-db", app_dir, "show-item", ids["c1"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Coca-Cola 12 Pack Cans 12 oz", p.stdout)
        self.assertIn("brand_display", p.stdout)
        self.assertIn("source_db", p.stdout)
        p = self._run("--source", "app", "--app-db", app_dir, "categories")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("5 categories:", p.stdout)
        self.assertIn("Produce", p.stdout)
        p = self._run("--source", "app", "--app-db", app_dir, "summary")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Items: 5", p.stdout)
        self.assertIn("Source: App database (READ-ONLY)", p.stdout)
        # export items from the app catalog view
        out_items = os.path.join(self.tmp, "app-items.TXT")
        p = self._run("--source", "app", "--app-db", app_dir, "export", "items", out_items)
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(out_items, "r", encoding="utf-8") as fh:
            parsed = codec.parse_table_text(fh.read(), codec.ITEM_COLUMNS)
        self.assertEqual(len(parsed), 5)
        # TLOG needs sales; refused cleanly in app mode
        p = self._run("--source", "app", "--app-db", app_dir, "export", "tlog",
                      os.path.join(self.tmp, "tx.txt"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("Transaction log export is not available", p.stdout)
        # writes refused in app mode
        for args in (("sale", "foo:1"), ("return", "foo:1"), ("reset",),
                     ("count", "foo", "1")):
            p = self._run("--source", "app", "--app-db", app_dir, *args)
            self.assertEqual(p.returncode, 1, (args, p.stdout, p.stderr))
            self.assertIn("requires CoPOS database mode", p.stdout)
        # missing app dir rejected cleanly
        p = self._run("--source", "app", "--app-db", os.path.join(self.tmp, "nope"), "list-items")
        self.assertEqual(p.returncode, 1)
        self.assertIn("ERROR:", p.stdout)
        # sources shows both sources and the active one
        p = self._run("init")
        self.assertEqual(p.returncode, 0, p.stderr)
        p = self._run("--source", "app", "--app-db", app_dir, "sources")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Active source : app", p.stdout)
        self.assertIn("CoPOS database:", p.stdout)
        self.assertIn("App databases :", p.stdout)
        self.assertIn("5 view items", p.stdout)
        self.assertIn("read-only", p.stdout)
        # reports work in app mode (catalog valuation; sales note)
        p = self._run("--source", "app", "--app-db", app_dir, "report", "valuation")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("APP DATABASE VIEW", p.stdout)
        p = self._run("--source", "app", "--app-db", app_dir, "report", "recap")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("No sales transactions", p.stdout)

    def test_cli_import_bad_file(self):
        self._run("init")
        p = self._run("import", os.path.join(HERE, "README.md"))
        # non-existent files error normally; create a junk file
        junk = os.path.join(self.tmp, "junk.txt")
        with open(junk, "w") as fh:
            fh.write("hello world\n")
        p = self._run("import", junk)
        self.assertEqual(p.returncode, 1)
        self.assertIn("ERROR", p.stdout)


class GuiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="copos-sim-gui-")
        self.db_path = os.path.join(self.tmp, "copos-gui.db")
        try:
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            root.destroy()
        except Exception as exc:  # noqa: BLE001 - headless skip
            shutil.rmtree(self.tmp, ignore_errors=True)
            self.skipTest(f"no display available for Tk: {exc}")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pump(self, app, seconds=0.15):
        import time
        end = time.time() + seconds
        while time.time() < end:
            app.update()
            time.sleep(0.01)

    def test_gui_register_and_screens(self):
        import sim_app
        app = sim_app.SimApp(db_path=self.db_path, demo=True, today="2026-12-19")
        try:
            self._pump(app)
            self.assertEqual(app.screen, "main_menu")
            # navigate menus by invoking real buttons
            app.show_register()
            self._pump(app)
            self.assertEqual(app.screen, "register")
            app.code_var.set("012000161001")
            app.qty_var.set("2")
            app.member_var.set("")
            line = app.ring_item()
            self._pump(app)
            self.assertIsNotNone(line)
            self.assertEqual(app.sale_list.size(), 1)
            receipt = app.tender_sale("cash")
            self._pump(app)
            self.assertIsNotNone(receipt)
            self.assertEqual(receipt["sale_no"], 2)  # one demo sale exists today; other sales are on earlier dates
            self.assertIn("SALE #2", app._last_receipt)
            self.assertEqual(app.sale_list.size(), 0)
            # unknown item does not crash
            app.code_var.set("NOPE-123")
            self.assertIsNone(app.ring_item())
            self.assertIn("UNKNOWN", app.status_var.get())
            # items screen + search
            app.show_items()
            self._pump(app)
            rows = app.refresh_items("chips")
            self.assertGreater(len(rows), 0)
            self.assertGreater(len(app.items_tree.get_children()), 0)
            # categories
            app.show_categories()
            self._pump(app)
            self.assertEqual(len(app.cats_tree.get_children()), 8)
            # inventory + counts export
            app.show_inventory()
            self._pump(app)
            self.assertEqual(len(app.inv_tree.get_children()), 18)
            out_counts = os.path.join(self.tmp, "IN202612.TXT")
            res = app.do_export("counts", out_counts, month="2026-12")
            self.assertEqual(res["kind"], "counts")
            self.assertTrue(os.path.isfile(out_counts))
            # exports
            out_items = os.path.join(self.tmp, "ITEMS001.TXT")
            app.do_export("items", out_items)
            out_tlog = os.path.join(self.tmp, "tx121926.txt")
            app.do_export("tlog", out_tlog)
            out_move = os.path.join(self.tmp, "MOVEMENT.TXT")
            app.do_export("movement", out_move)
            for p in (out_items, out_tlog, out_move):
                self.assertTrue(os.path.isfile(p) and os.path.getsize(p) > 0)
            # import round-trip: counts file from our own export
            app.show_import()
            self._pump(app)
            res = app.do_import_file(out_counts)
            self.assertEqual(res["kind"], "counts")
            # The demo has one negative-QOH item; file counts skip/report negative quantities.
            self.assertEqual(app._last_import_result["matched"], 17)
            self.assertEqual(len(app._last_import_result["invalid"]), 1)
            # import a modified item file (new item)
            modified = os.path.join(self.tmp, "ITEMS002.TXT")
            with open(out_items, "r", encoding="utf-8") as fh:
                text = fh.read()
            text += "\t".join(["777777770007", "GUI Imported Item", "1", "GROC", "", "",
                               "", "1.00", "33", "2.99", "", "", "", "", "", "", "8 oz",
                               "EA", "Y", "N", "Y", "Y", "N", "Y", "GUI IMPORTED ITEM"] +
                              [""] * (74 - 25)) + "\n"
            with open(modified, "w", encoding="utf-8") as fh:
                fh.write(text)
            res = app.do_import_file(modified)
            self.assertEqual(res["kind"], "items")
            self.assertEqual(res["added"], 1)
            self.assertGreaterEqual(res["updated"], 18)
            self.assertIsNotNone(app.db.get_item("777777770007"))
            # pricing screen
            app.show_pricing()
            self._pump(app)
            self.assertEqual(app.screen, "pricing")
            # back to main menu
            app.show_main_menu()
            self._pump(app)
            self.assertEqual(app.screen, "main_menu")
        finally:
            app._on_close()


    def test_gui_dual_source_switch_and_readonly(self):
        import sim_app
        app_dir = os.path.join(self.tmp, "databases")
        ids = build_app_fixture(app_dir)
        app = sim_app.SimApp(db_path=self.db_path, demo=True, today="2026-12-19",
                             app_db_dir=app_dir)
        try:
            self._pump(app)
            self.assertEqual(app.screen, "main_menu")
            self.assertEqual(app.source_mode, "copos")
            self.assertFalse(app.is_readonly())
            # command-prompt navigation works (numeric path)
            self.assertTrue(app.execute_menu_command("4.1"))
            self._pump(app)
            self.assertEqual(app.screen, "items")
            self.assertEqual(len(app.refresh_items()), 18)
            # switch to App database mode (read-only) in place
            self.assertTrue(app.switch_source("app"))
            self._pump(app)
            self.assertEqual(app.source_mode, "app")
            self.assertTrue(app.is_readonly())
            self.assertEqual(app.screen, "items")  # current screen re-rendered in app mode
            self.assertIn("APP DATABASE (READ-ONLY)", app.source_info.cget("text"))
            rows = app.refresh_items("milk")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["code"], ids["c2"])
            rows_all = app.refresh_items("")
            self.assertEqual(len(rows_all), 5)
            self.assertEqual(len(app.items_tree.get_children()), 5)
            first_vals = app.items_tree.item(app.items_tree.get_children()[0], "values")
            self.assertEqual(first_vals[10], "Chips")  # Source DB column
            self.assertIn("5 item(s)", app.items_count_label.cget("text"))
            # item edit screen shows app data, Save is refused
            app.show_item_editor(ids["c1"])
            self._pump(app)
            self.assertEqual(app.item_vars["description"].get(), "Coca-Cola 12 Pack Cans 12 oz")
            self.assertEqual(app.item_vars["unit_srp"].get(), "7.99")
            self.assertIsNone(app.save_item_form())
            self.assertIn("READ-ONLY", app.status_var.get())
            # categories + inventory + register adapt to app source
            app.show_categories()
            self._pump(app)
            self.assertEqual(len(app.cats_tree.get_children()), 5)
            app.show_inventory()
            self._pump(app)
            self.assertEqual(len(app.inv_tree.get_children()), 5)
            app.count_code_var.set(ids["c1"])
            app.count_qty_var.set("3")
            self.assertIsNone(app.save_count_entry())
            self.assertIn("READ-ONLY", app.status_var.get())
            app.show_register()
            self._pump(app)
            self.assertEqual(app.screen, "register")
            app.code_var.set(ids["c1"])
            app.qty_var.set("1")
            self.assertIsNone(app.ring_item())
            self.assertIn("READ-ONLY", app.status_var.get())
            # price check works read-only
            pc = app.price_check()
            self.assertIsNotNone(pc)
            self.assertEqual(pc["price"], 7.99)
            # exports work from app source; TLOG errors cleanly
            app.show_export()
            out = os.path.join(self.tmp, "app-gui-items.TXT")
            res = app.do_export("items", out)
            self.assertEqual(res["kind"], "items")
            self.assertTrue(os.path.isfile(out))
            with open(out, "r", encoding="utf-8") as fh:
                self.assertEqual(len(codec.parse_table_text(fh.read(), codec.ITEM_COLUMNS)), 5)
            err = app.do_export("tlog", os.path.join(self.tmp, "tx.txt"))
            self.assertIn("error", err)
            self.assertIn("not available", err["error"])
            app.show_import()
            res_imp = app.do_import_file(out)
            self.assertIn("error", res_imp)
            # reports work; sales report explains no sales in app mode
            app.show_reports("valuation")
            self._pump(app)
            val = app.generate_report("valuation")
            self.assertIn("APP DATABASE VIEW", val)
            self.assertIn("APP DATABASE VIEW", app.report_text.get("1.0", "end"))
            app.show_reports("recap")
            self._pump(app)
            self.assertIn("No sales transactions", app.report_text.get("1.0", "end"))
            # switch back to CoPOS source
            self.assertTrue(app.switch_source("copos"))
            self._pump(app)
            self.assertEqual(app.source_mode, "copos")
            self.assertFalse(app.is_readonly())
            app.show_items()
            self._pump(app)
            self.assertEqual(len(app.refresh_items()), 18)
            app.show_register()
            self._pump(app)
            app.code_var.set(ids["c1"])
            app.qty_var.set("1")
            self.assertIsNotNone(app.ring_item())
            # missing app dir refused cleanly and keeps CoPOS mode
            bad = sim_app.SimApp(db_path=os.path.join(self.tmp, "bad.db"), demo=True,
                                 today="2026-12-19", app_db_dir=os.path.join(self.tmp, "missing"))
            try:
                self._pump(bad)
                self.assertFalse(bad.switch_source("app"))
                self.assertEqual(bad.source_mode, "copos")
                self.assertIn("UNAVAILABLE", bad.status_var.get())
            finally:
                bad._on_close()
        finally:
            app._on_close()

    def test_gui_xlsx_import(self):
        import sim_app
        path = build_xlsx_fixture(os.path.join(self.tmp, "itemdb.xlsx"))
        # Pre-populate the DB so SimApp doesn't seed demo data
        sim = CoPOSSim(self.db_path)
        try:
            sim.import_file(path)
        finally:
            sim.close()
        app = sim_app.SimApp(db_path=self.db_path, demo=False, today="2026-12-19",
                             app_db_dir=os.path.join(self.tmp, "missing"))
        try:
            self._pump(app)
            app.show_import()
            self._pump(app)
            res = app.do_import_file(path)
            self.assertEqual(res["kind"], "xlsx_items")
            self.assertEqual(res["updated"], 3)
            log = app.import_log.get("1.0", "end")
            self.assertIn("IMPORTED itemdb.xlsx as xlsx_items", log)
            app.show_items()
            self._pump(app)
            rows = app.refresh_items()
            self.assertEqual(len(rows), 3)
            self.assertEqual(len(app.items_tree.get_children()), 3)
            app.show_categories()
            self._pump(app)
            self.assertEqual(len(app.cats_tree.get_children()), 2)
            app.show_inventory()
            self._pump(app)
            self.assertEqual(len(app.inv_tree.get_children()), 3)
            app.show_price_editor("012000161001")
            self._pump(app)
            self.assertEqual(app.price_desc_var.get().startswith("Test XLSX Item One"), True)
        finally:
            app._on_close()

    def test_gui_column_heading_sorting(self):
        import sim_app
        app = sim_app.SimApp(db_path=self.db_path, demo=True, today="2026-12-19",
                             app_db_dir=os.path.join(self.tmp, "missing"))
        try:
            self._pump(app)
            app.show_items()
            self._pump(app)
            for col in ("code", "description", "dept", "category", "brand", "cost",
                        "srp", "qoh", "active", "item_int", "src"):
                self.assertTrue(app.items_tree.heading(col, "command"))

            # Clicking a heading via its real Tk command: asc first, desc second
            app.items_tree.tk.call(app.items_tree.heading("description", "command"))
            self._pump(app)
            self.assertEqual(app.items_tree.heading("description", "text"), "Description ▲")
            rows = app.refresh_items()
            descs = [r["description"].casefold() for r in rows]
            self.assertEqual(descs, sorted(descs))
            app.items_tree.tk.call(app.items_tree.heading("description", "command"))
            self._pump(app)
            self.assertEqual(app.items_tree.heading("description", "text"), "Description ▼")
            rows = app.refresh_items()
            descs = [r["description"].casefold() for r in rows]
            self.assertEqual(descs, sorted(descs, reverse=True))

            # Numeric cost sort: numbers, blank costs always last; arrow moves
            app.items_tree.tk.call(app.items_tree.heading("cost", "command"))
            self._pump(app)
            self.assertEqual(app.items_tree.heading("cost", "text"), "Cost ▲")
            self.assertEqual(app.items_tree.heading("description", "text"), "Description")
            rows = app.refresh_items()
            vals = [r["unit_cost"] for r in rows]
            non = [v for v in vals if v is not None]
            self.assertEqual(non, sorted(non))
            self.assertTrue(all(v is None for v in vals[len(non):]))
            app.items_tree.tk.call(app.items_tree.heading("cost", "command"))
            self._pump(app)
            self.assertEqual(app.items_tree.heading("cost", "text"), "Cost ▼")
            rows = app.refresh_items()
            vals = [r["unit_cost"] for r in rows]
            non = [v for v in vals if v is not None]
            self.assertEqual(non, sorted(non, reverse=True))
            self.assertTrue(all(v is None for v in vals[len(non):]))

            # Search keeps the active sort column/direction
            rows = app.refresh_items("Chips")
            self.assertEqual(app.items_tree.heading("cost", "text"), "Cost ▼")
            vals = [r["unit_cost"] for r in rows]
            non = [v for v in vals if v is not None]
            self.assertEqual(non, sorted(non, reverse=True))
            app.refresh_items("")

            # Categories: description text + numeric margin sorting
            app.show_categories()
            self._pump(app)
            app.cats_tree.tk.call(app.cats_tree.heading("description", "command"))
            self._pump(app)
            cats = app.refresh_categories()
            names = [r["description"].casefold() for r in cats if r["description"]]
            self.assertEqual(names, sorted(names))
            self.assertEqual(app.cats_tree.heading("description", "text"), "Description ▲")
            app.cats_tree.tk.call(app.cats_tree.heading("description", "command"))
            self._pump(app)
            cats = app.refresh_categories()
            names = [r["description"].casefold() for r in cats if r["description"]]
            self.assertEqual(names, sorted(names, reverse=True))
            self.assertEqual(app.cats_tree.heading("description", "text"), "Description ▼")
            app.cats_tree.tk.call(app.cats_tree.heading("margin", "command"))
            self._pump(app)
            cats = app.refresh_categories()
            margins = [m for m in (r["margin"] for r in cats) if m is not None]
            self.assertEqual(margins, sorted(margins))
            self.assertEqual(app.cats_tree.heading("margin", "text"), "Margin ▲")
            self.assertEqual(app.cats_tree.heading("description", "text"), "Description")

            # Inventory: numeric QOH ascending/descending
            app.show_inventory()
            self._pump(app)
            app.inv_tree.tk.call(app.inv_tree.heading("qty", "command"))
            self._pump(app)
            rows = app.refresh_inventory()
            qvals = [r["qty_on_hand"] for r in rows if r["qty_on_hand"] is not None]
            self.assertEqual(qvals, sorted(qvals))
            self.assertEqual(app.inv_tree.heading("qty", "text"), "QOH ▲")
            app.inv_tree.tk.call(app.inv_tree.heading("qty", "command"))
            self._pump(app)
            rows = app.refresh_inventory()
            qvals = [r["qty_on_hand"] for r in rows if r["qty_on_hand"] is not None]
            self.assertEqual(qvals, sorted(qvals, reverse=True))
            self.assertEqual(app.inv_tree.heading("qty", "text"), "QOH ▼")

            # Locations: code text ascending/descending
            app.show_locations()
            self._pump(app)
            app.locations_tree.tk.call(app.locations_tree.heading("code", "command"))
            self._pump(app)
            locs = app.refresh_locations()
            codes = [r["location_code"] for r in locs]
            self.assertEqual(codes, sorted(codes))
            self.assertEqual(app.locations_tree.heading("code", "text"), "Location Code ▲")
            app.locations_tree.tk.call(app.locations_tree.heading("code", "command"))
            self._pump(app)
            locs = app.refresh_locations()
            codes = [r["location_code"] for r in locs]
            self.assertEqual(codes, sorted(codes, reverse=True))
            self.assertEqual(app.locations_tree.heading("code", "text"), "Location Code ▼")

            # Large table: sort ALL rows first, then cap display at 3000
            app.show_items()
            self._pump(app)
            orig_list = app.db.list_items
            fake = []
            for i in range(3505):
                fake.append({
                    "code": f"T{i:04d}", "description": f"Item {i}", "department": "1",
                    "category_code": "C", "brand_code": "B", "unit_cost": None,
                    "unit_srp": None if i == 0 else float(3505 - i),
                    "qty_on_hand": i, "active": "Y", "item_int": i, "source_db": "CoPOS",
                })
            app.db.list_items = lambda search="": list(fake)
            try:
                app._sort_states["items"] = {"col": None, "desc": False}
                app._sort_items_by_heading("srp")
                self._pump(app)
                rows = app.refresh_items()
                self.assertEqual(len(rows), 3505)
                vals = [r["unit_srp"] for r in rows]
                self.assertIsNone(vals[-1])
                non = [v for v in vals if v is not None]
                self.assertEqual(non, sorted(non))
                children = app.items_tree.get_children()
                self.assertEqual(len(children), 3000)
                first_vals = app.items_tree.item(children[0], "values")
                last_vals = app.items_tree.item(children[-1], "values")
                self.assertEqual(first_vals[6], sim_app._money(rows[0]["unit_srp"]))
                self.assertEqual(last_vals[6], sim_app._money(rows[2999]["unit_srp"]))
                self.assertIn("3505 item(s) found (showing first 3000)",
                              app.items_count_label.cget("text"))
            finally:
                app.db.list_items = orig_list
                app._sort_states["items"] = {"col": None, "desc": False}
        finally:
            app._on_close()

    def test_gui_keyboard_escape_and_keypad_enter(self):
        import sim_app
        app_dir = os.path.join(self.tmp, "databases")
        build_app_fixture(app_dir)
        app = sim_app.SimApp(db_path=self.db_path, demo=True, today="2026-12-19",
                             app_db_dir=app_dir)
        try:
            self._pump(app)

            def press(seq):
                app.focus_force()
                self._pump(app, 0.05)
                app.event_generate(seq)
                self._pump(app, 0.2)

            # numpad Enter (KP_Enter) works at the main-menu command prompt
            self.assertTrue(app.menu_entry.bind("<KP_Enter>"))
            app.menu_command_var.set("4.1")
            app.menu_entry.focus_force()
            self._pump(app, 0.1)
            app.menu_entry.event_generate("<KP_Enter>")
            self._pump(app, 0.2)
            self.assertEqual(app.screen, "items")
            # Esc walks back up the menu hierarchy: items -> database menu -> main menu
            press("<Escape>")
            self.assertEqual(app.screen, "database_menu")
            press("<Escape>")
            self.assertEqual(app.screen, "main_menu")
            press("<Escape>")  # at main menu Esc stays put
            self.assertEqual(app.screen, "main_menu")
            self.assertIn("Main Menu", app.status_var.get())
            # deeper screen: item editor Esc -> items
            app.execute_menu_command("4.1")
            self._pump(app)
            app.show_item_editor("012000161001")
            self._pump(app)
            press("<Escape>")
            self.assertEqual(app.screen, "items")
            # scope/info page Esc returns to its parent (system menu)
            app.show_system_menu()
            self._pump(app)
            app.show_disk_usage()
            self._pump(app)
            press("<Escape>")
            self.assertEqual(app.screen, "system_menu")
            # help screen Esc -> main menu
            app.show_help()
            self._pump(app)
            press("<Escape>")
            self.assertEqual(app.screen, "main_menu")

            # numpad Enter rings on both register entries
            app.show_register()
            self._pump(app)
            self.assertTrue(app.code_entry.bind("<KP_Enter>"))
            self.assertTrue(app.qty_entry.bind("<KP_Enter>"))
            app.code_var.set("012000161001")
            app.qty_var.set("2")
            app.code_entry.focus_force()
            self._pump(app, 0.1)
            app.code_entry.event_generate("<KP_Enter>")
            self._pump(app, 0.2)
            self.assertEqual(len(app._cart), 1)
            self.assertIn("RANG", app.status_var.get())
            app.code_var.set(".1001")
            app.qty_var.set("0.5")
            app.qty_entry.focus_force()
            self._pump(app, 0.1)
            app.qty_entry.event_generate("<KP_Enter>")
            self._pump(app, 0.2)
            self.assertEqual(len(app._cart), 2)
            # Esc from Register returns to main menu
            press("<Escape>")
            self.assertEqual(app.screen, "main_menu")
            # remaining Return bindings also have KP_Enter counterparts
            app.show_items()
            self._pump(app)
            # count entry and calculator
            app.show_inventory()
            self._pump(app)
            self.assertTrue(app.count_code_entry.bind("<KP_Enter>"))
            self.assertTrue(app.count_qty_entry.bind("<KP_Enter>"))
            app.show_calculator()
            self._pump(app)
            entries = [w for w in app.content.winfo_children() if w.winfo_class() == "Frame"]
            self.assertTrue(entries)
            # price editor entry
            app.show_price_editor("012000161001")
            self._pump(app)
        finally:
            app._on_close()

    def test_gui_menus_forms_reports_and_extras(self):
        import sim_app
        app_dir = os.path.join(self.tmp, "databases")
        build_app_fixture(app_dir)
        app = sim_app.SimApp(db_path=self.db_path, demo=True, today="2026-12-19",
                             app_db_dir=app_dir)
        try:
            self._pump(app)
            # menu path navigation from the main menu prompt
            for cmd, expected in (("4", "database_menu"), ("4.2", "categories"),
                                  ("4.6", "locations"), ("6", "inventory_menu"),
                                  ("6.1.2", "inventory"), ("8", "pricing_menu"),
                                  ("8.1", "price_editor"), ("9", "system_menu"),
                                  ("9.1", "constants"), ("10", "other_menu"),
                                  ("10.6.1", "import"), ("10.6.2", "export"),
                                  ("11", "help")):
                app.show_main_menu()
                self.assertTrue(app.execute_menu_command(cmd), cmd)
                self.assertEqual(app.screen, expected, cmd)
            app.show_main_menu()
            app.execute_menu_command("3.1")
            self.assertEqual(app.screen, "reports")
            self.assertIn("CoPOS SALES RECAP", app._current_report)
            # invalid menu option doesn't change screen
            self.assertFalse(app.execute_menu_command("99.9"))
            self.assertIn("Invalid option", app.status_var.get())

            # 4.1.1 item add with .PLU auto-number, then edit rename
            app.show_item_editor(None)
            self._pump(app)
            app.item_vars["code"].set(".PLU")
            app.item_vars["description"].set("GUI Test Item")
            app.item_vars["qty_on_hand"].set("3")
            app.item_vars["unit_cost"].set("1.00")
            app.item_vars["margin"].set("33")
            app.item_vars["unit_srp"].set("1.49")
            app.item_vars["item_units"].set("EA")
            added = app.save_item_form()
            self.assertEqual(added["action"], "added")
            code = added["code"]
            self.assertEqual(code, "1003")
            self.assertEqual(app.screen, "items")
            self.assertIsNotNone(app.db.get_item(code))
            app.show_item_editor(code)
            self._pump(app)
            app.item_vars["description"].set("GUI Test Item Edited")
            app.item_vars["unit_srp"].set("2.49")
            edited = app.save_item_form()
            self.assertEqual(edited["action"], "updated")
            self.assertEqual(app.db.get_item(code)["description"], "GUI Test Item Edited")
            # invalid save shows status error and stays on editor
            app.show_item_editor(None)
            app.item_vars["description"].set("")
            self.assertIsNone(app.save_item_form())
            self.assertIn("SAVE FAILED", app.status_var.get())
            # merge screen (seed PLU .1001 has sales history; move it into our new item)
            app.show_merge_items(".1001", code)
            self._pump(app)
            merged = app.merge_item_form()
            self.assertIsNotNone(merged)
            self.assertIsNone(app.db.get_item(".1001"))
            self.assertIsNotNone(app.db.get_item(code))
            # category editor
            app.show_category_editor(None)
            self._pump(app)
            app.category_vars["code"].set("ZTEST")
            app.category_vars["description"].set("Z Test Category")
            app.category_vars["food_item"].set("Y")
            app.category_vars["random_weight"].set("N")
            app.category_vars["margin"].set("30")
            cat_res = app.save_category_form()
            self.assertEqual(cat_res["action"], "added")
            self.assertEqual(app.screen, "categories")
            self.assertTrue(app.delete_category_code("ZTEST", confirm=False))
            # location save/delete
            app.show_locations()
            self._pump(app)
            app.loc_code_var.set("ZLOC")
            app.loc_desc_var.set("Zone Location")
            app.loc_feet_var.set("3")
            self.assertEqual(app.save_location_form()["code"], "ZLOC")
            # count entry 6.1.2
            app.show_inventory()
            self._pump(app)
            app.count_code_var.set("012000161001")
            app.count_qty_var.set("7")
            app.count_month_var.set("2026-12")
            cnt = app.save_count_entry()
            self.assertEqual(cnt["qty"], 7.0)
            self.assertEqual(app.db.get_item("012000161001")["qty_on_hand"], 7.0)
            self.assertEqual(app.db.counts_summary("2026-12")["rows"], 1)
            # price editor + calculator buttons
            app.show_price_editor("012000161001")
            self._pump(app)
            self.assertEqual(app._price_code, "012000161001")
            app.price_cost_var.set("4.00")
            app.price_margin_var.set("50")
            self.assertEqual(app.calc_srp_from_margin(), 8.0)
            self.assertEqual(app.price_srp_var.get(), "8.00")
            app.price_cost_var.set("4.00")
            app.price_srp_var.set("8.00")
            self.assertEqual(app.calc_margin_from_price(), 50.0)
            app.price_sale_var.set("6.00")
            app.price_sale_starts_var.set("12/18/2026")
            app.price_sale_ends_var.set("12/24/2026")
            saved = app.save_price_form()
            self.assertEqual(saved["unit_srp"], 8.0)
            self.assertEqual(saved["unit_cost"], 4.0)
            self.assertEqual(saved["margin"], 50.0)
            self.assertEqual(saved["sale_price"], 6.0)
            self.assertEqual(saved["sale_starts"], "2026-12-18")
            # replace text
            app.show_replace_text()
            app.replace_search_var.set("Coca")
            app.replace_with_var.set("Cola")
            rres = app.replace_text_form()
            self.assertGreaterEqual(rres["changed"], 1)
            self.assertIn("Cola", app.db.get_item("012000161001")["description"])
            # reports screen buttons and generators
            app.show_reports("recap", "2026-12-19", "2026-12-19")
            self._pump(app)
            for kind in ("recap", "dept", "movement", "returns", "top", "valuation",
                         "missing-cost", "on-sale"):
                text = app.generate_report(kind, "2026-12-19", "2026-12-19")
                self.assertGreater(len(text), 10, kind)
                self.assertEqual(app.report_text.get("1.0", "end").strip(), text.strip())
            # constants + backup
            app.show_constants()
            self._pump(app)
            app.const_vars["store_name"].set("Test Store")
            app.const_vars["tax_rate"].set("8.0")
            app.const_vars["member_discount_rate"].set("12.0")
            saved_c = app.save_constants_form()
            self.assertEqual(saved_c["tax_rate"], 8.0)
            self.assertEqual(app.db.get_meta("store_name"), "Test Store")
            bpath = os.path.join(self.tmp, "gui-backup.db")
            self.assertEqual(app.backup_database(bpath), os.path.abspath(bpath))
            self.assertTrue(os.path.isfile(bpath))
            # margin calculator
            app.show_calculator()
            self._pump(app)
            app.calc_cost_var.set("1.00")
            app.calc_price_var.set("2.00")
            calc = app.calculate_margin()
            self.assertAlmostEqual(calc["margin"], 50.0, places=2)
            self.assertAlmostEqual(calc["markup"], 100.0, places=2)
            # register extras: return, void, price check
            app.show_register()
            self._pump(app)
            app.code_var.set("012000161001")
            app.qty_var.set("1")
            app.ring_item()
            ret = app.tender_return()
            self.assertIsNotNone(ret)
            self.assertEqual(ret["txn_type"], "R")
            app.code_var.set("012000161001")
            pc = app.price_check()
            self.assertIsNotNone(pc)
        finally:
            app._on_close()



class AuditHardeningTests(TempDBTestCase):
    def test_template_rename_moves_sales_and_merges_counts(self):
        code = make_gtin("610000001")
        new_code = make_gtin("610000002")
        self.sim.import_items_text(codec.write_table_text(
            codec.ITEM_COLUMNS, [_item_row(code=code, description="Before", unit_srp="2.99")]))
        self.sim.register_sale([{"code": code, "qty": 1}], sale_date="2026-12-19")
        self.sim.record_count(code, 3, month="2026-12")
        self.sim.conn.execute(
            "INSERT INTO counts(count_month, code, qty, description, imported_at) VALUES(?,?,?,?,?)",
            ("2026-12", new_code, 2.0, "orphan", "x"))
        self.sim.conn.commit()
        res = self.sim.import_items_text(codec.write_table_text(
            codec.ITEM_COLUMNS, [_item_row(code=new_code, description="Renamed", old_code=code)]))
        self.assertEqual(res["updated"], 1)
        self.assertIsNone(self.sim.get_item(code))
        self.assertIsNotNone(self.sim.get_item(new_code))
        moved = self.sim.conn.execute(
            "SELECT COUNT(*) FROM sales_lines WHERE item_code=?", (new_code,)).fetchone()[0]
        self.assertEqual(moved, 1)
        self.assertEqual(self.sim.conn.execute(
            "SELECT COUNT(*) FROM sales_lines WHERE item_code=?", (code,)).fetchone()[0], 0)
        crows = self.sim.conn.execute(
            "SELECT qty FROM counts WHERE count_month='2026-12' AND code=?", (new_code,)).fetchall()
        self.assertEqual(len(crows), 1)
        self.assertEqual(crows[0][0], 5.0)
        self.assertEqual(self.sim.conn.execute(
            "SELECT COUNT(*) FROM counts WHERE code=?", (code,)).fetchone()[0], 0)
        # voided sales disappear from all sales summaries/movement/sales_since
        self.sim.void_sale("2026-12-19", txn_no=1)
        self.assertEqual(self.sim.sales_summary()["sales_count"], 0)
        self.assertEqual(self.sim.sales_since("0000-00-00", new_code)[0], 0.0)
        mov = {r["code"]: r for r in codec.parse_movement_text(
            self.sim.export_movement_text(today="2026-12-19"))}
        self.assertEqual(mov[new_code]["sold_6mo"], 0.0)

    def test_negative_counts_are_skipped_and_reported(self):
        code = make_gtin("610000003")
        self.sim.import_items_text(codec.write_table_text(
            codec.ITEM_COLUMNS, [_item_row(code=code, description="Count Item", qty_on_hand="9")]))
        text = codec.write_table_text(codec.COUNT_COLUMNS, [
            {"code": code, "quantity": "-5", "description": "Count Item"},
            {"code": code, "quantity": "4", "description": "Count Item"},
        ])
        res = self.sim.import_counts_text(text, month="2026-12")
        self.assertEqual(res["matched"], 1)
        self.assertEqual(res["invalid"], [code])
        self.assertEqual(self.sim.get_item(code)["qty_on_hand"], 4.0)

    def test_backup_rejects_live_database_target(self):
        with self.assertRaises(ValueError):
            self.sim.backup_database(self.db_path)

    def test_sales_line_indexes_created(self):
        names = {r[1] for r in self.sim.conn.execute("PRAGMA index_list('sales_lines')").fetchall()}
        self.assertIn("idx_sales_lines_item_date", names)
        self.assertIn("idx_sales_lines_date", names)



class CoPOSFidelityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="copos-fidelity-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.sim = CoPOSSim(os.path.join(self.tmp, "sim.db"))
        self.addCleanup(self.sim.close)
        self.sim.seed_dirty_demo(today="2026-12-19")

    def test_daily_movement_export_321_contains_sold_and_spoiled_columns(self):
        item = self.sim.list_items()[0]
        self.sim.register_sale([(item["code"], 1.5)], tender="cash", sale_date="2026-12-19")
        text = self.sim.export_daily_movement_text("2026-12-19", "2026-12-19")
        self.assertIn("Daily Sales (Movement) By Item", text)
        self.assertIn("From Date 12/19/2026", text)
        self.assertIn("Thru Date 12/19/2026", text)
        self.assertIn("Qty Sold", text)
        self.assertIn("Qty Spoiled", text)
        self.assertIn(item["code"], text)
        with self.assertRaises(ValueError):
            self.sim.export_daily_movement_text("2026-12-20", "2026-12-19")

    def test_reference_screens_version_controller_and_signed_on(self):
        import copos_reference as ref
        for code in ("9.4", "9.5", "9.8", "9.15", "9.16", "9.20", "9.22", "9.24",
                     "10.5", "10.14", "10.17", "10.20", "10.28", "10.30", "10.31",
                     "13.1", "13.2", "13.3", "13.4", "13.5", "13.6",
                     "4.11", "6.21", "6.26", "8.8.1", "8.8.2", "8.9.8", "8.9.9", "11.10"):
            title, body = ref.reference_screen(code)
            self.assertTrue(title and body, code)
        self.assertIn("4.4", ref.version_text())
        self.assertIn("N2", ref.controller_status_text("Test Store", 12, 3))
        self.assertIn("100-114", ref.controller_status_text("Test Store"))
        self.assertIn("device #115", ref.controller_status_text("Test Store"))
        signed = ref.signed_on_text("Test Store")
        self.assertIn("Login name: ON", signed)
        self.assertIn("100-114", signed)
        self.assertTrue(any(k == ".v" for k, _ in ref.GLOBAL_COMMANDS))
        self.assertTrue(any(k == ".O" for k, _ in ref.GLOBAL_COMMANDS))

    def test_reconcile_plu_alias_and_value_mismatches(self):
        import copos_reconcile as rec
        app = [
            {"code": "000000506670", "description": "Apricot Preserves", "unit_cost": 1.0, "unit_srp": 2.0},
            {"code": "111111111111", "description": "Only App", "unit_cost": 1.0, "unit_srp": 2.0},
        ]
        copos = [
            {"code": "50667", "description": "Apricot Preserves", "unit_cost": 1.5, "unit_srp": 2.2,
             "active": "Y", "sales_6mo": 5},
            {"code": "999", "description": "Only CoPOS", "active": "Y", "sales_6mo": 12},
        ]
        result = rec.reconcile_catalogs(app, copos)
        s = result["summary"]
        self.assertEqual(s["matched"], 1)
        self.assertEqual(s["plu_matches"], 1)
        self.assertEqual(s["cost_mismatch"], 1)
        self.assertEqual(s["srp_mismatch"], 1)
        self.assertEqual(s["app_only"], 1)
        self.assertEqual(s["copos_only"], 1)
        self.assertEqual(s["copos_movers_only"], 1)
        text = rec.reconcile_text(result)
        self.assertIn("CLEAN-ROOM APP INVENTORY", text)
        self.assertIn("APP ITEMS MISSING FROM CoPOS", text)
        self.assertIn("CoPOS MOVERS MISSING FROM APP", text)

if __name__ == "__main__":
    unittest.main(verbosity=2)
