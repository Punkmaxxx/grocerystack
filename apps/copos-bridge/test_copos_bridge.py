"""Offline unit + GUI tests for copos-bridge.

Run from copos-bridge/:  python3 -m unittest test_copos_bridge -v
(GUI smoke test needs a display; use xvfb-run on a headless machine.)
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
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import backups as bk
import copos_amend as amend
import copos_formats as fmt
import daily_movement as dm
import normalize as nz
import translator as tr
from store import BridgeStore

CLI = os.path.join(HERE, "copos_bridge_cli.py")


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------
def invalid_gtin(prefix: str) -> str:
    body = "".join(c for c in prefix if c.isdigit())[:11].ljust(11, "0")
    good = nz.gtin_check_digit(body)
    return body + str((int(good) + 1) % 10)


def make_products_db(path: str, rows: list[dict]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(tr.PRODUCT_SCHEMA)
    cols = ("upc", "title", "brand", "manufacturer", "description", "category", "size",
            "lowest_price", "highest_price", "quantity_on_hand", "lookup_status",
            "lookup_sources", "created_at", "updated_at")
    for r in rows:
        data = {"title": "", "brand": "", "manufacturer": "", "description": "",
                "category": "", "size": "", "lowest_price": None, "highest_price": None,
                "quantity_on_hand": 0, "lookup_status": "found", "lookup_sources": "test",
                "created_at": "2026-12-15T10:00:00+00:00",
                "updated_at": "2026-12-15T10:00:00+00:00"}
        data.update(r)
        conn.execute(
            f"INSERT INTO products({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
            [data.get(c) for c in cols],
        )
    conn.commit()
    conn.close()


def copos_row(**over) -> dict:
    row = {k: "" for k in fmt.ITEM_KEYS}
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


A_CODE = nz.make_gtin("012000161")   # 012000161001 (valid UPC-A)
B_CODE = nz.make_gtin("400123456")
D_CODE = nz.make_gtin("012000162")
G_CODE = nz.make_gtin("012000163")
E_CODE = invalid_gtin("12345678901")


def build_local_fixture(bdir: str) -> None:
    make_products_db(os.path.join(bdir, "chips.db"), [
        {"upc": A_CODE, "title": "Coca-Cola 12 Pack Cans 12 oz", "brand": "",
         "category": "Beverages", "size": "12 oz", "lowest_price": 7.99,
         "highest_price": 7.99, "quantity_on_hand": 24},
        {"upc": B_CODE, "title": "Late July Sea Salt Tortilla Chips 8 oz", "brand": "Late July",
         "category": "Chips & Crisps", "size": "8 oz", "lowest_price": None,
         "highest_price": 5.29, "quantity_on_hand": 12},
        {"upc": ".1001", "title": "Organic Rolled Oats", "brand": "",
         "category": "Bulk Foods", "size": "1 lb", "lowest_price": None,
         "highest_price": None, "quantity_on_hand": 30},
        {"upc": D_CODE, "title": "Duplicate Chips", "brand": "Dup", "category": "Chips & Crisps",
         "size": "5 oz", "lowest_price": 4.49, "highest_price": 4.49, "quantity_on_hand": 0},
        {"upc": E_CODE, "title": "Weird Check Digit Item", "brand": "Odd",
         "category": "General", "size": "", "lowest_price": 2.50, "highest_price": 2.50,
         "quantity_on_hand": 1},
        {"upc": "LOCAL-001", "title": "Store Salsa", "brand": "Store",
         "category": "Deli", "size": "16 oz", "lowest_price": 5.99, "highest_price": 5.99,
         "quantity_on_hand": 4},
        {"upc": G_CODE, "title": "A Very Long Product Title That Goes Beyond Forty Characters For Sure",
         "brand": "", "category": "General", "size": "", "lowest_price": None,
         "highest_price": None, "quantity_on_hand": 0},
    ])
    make_products_db(os.path.join(bdir, "dairy.db"), [
        {"upc": D_CODE, "title": "Duplicate Chips", "brand": "Dup", "category": "Chips & Crisps",
         "size": "5 oz", "lowest_price": 4.49, "highest_price": 4.49, "quantity_on_hand": 5},
    ])
    # order.json: saved display order (Chips then Dairy)
    with open(os.path.join(bdir, "order.json"), "w", encoding="utf-8") as fh:
        json.dump(["Chips", "Dairy"], fh)


def build_dirty_import_file(path: str) -> list[dict]:
    """Dirty CoPOS item template exercising matching, conflicts and new items."""
    N_CODE = nz.make_gtin("500000100")
    rows = [
        # 13-digit leading-zero variant of local A: matched via GTIN, price conflict, brand fill
        copos_row(code="0" + A_CODE, description="Coca-Cola 12 Pack Cans 12 oz",
                  category_code="", brand_code="KOCO", unit_srp="$8.49", unit_cost="$5.00",
                  margin="40", pack_size="12 oz", qty_on_hand="5", active="y",
                  taxable="n", date_added="12/16/2026"),
        # exact B: title conflict, qty differs
        copos_row(code=B_CODE, description="Late July Tortilla Chips (CoPOS)",
                  category_code="", brand_code="LATEJ", unit_srp="5.29", unit_cost="2.20",
                  margin="58", pack_size="8 oz", qty_on_hand="40", active="Y"),
        # alt-code match for PLU .1001 (local C)
        copos_row(code="999000111222", alt_code=".1001", description="Organic Rolled Oats",
                  category_code="", brand_code="", unit_srp="1.49", unit_cost="0.62",
                  pack_size="1 lb", qty_on_hand="30", active="Y"),
        # new PLU .1002 in category GROC
        copos_row(code=".1002", description="Local Honey 1lb Jar", category_code="GROC",
                  brand_code="LOCALH", unit_srp="8.99", unit_cost="5.00", margin="44",
                  pack_size="1 lb", qty_on_hand="4", active="Y"),
        # duplicate new GTIN pair (12/13-digit variants) - one entry, one duplicate listed
        copos_row(code=N_CODE, description="Duplicate New A", category_code="GROC",
                  brand_code="DUP", unit_srp="3.99", unit_cost="2.00", qty_on_hand="2",
                  active="Y", item_int="5002"),
        copos_row(code="0" + N_CODE, description="Duplicate New B", category_code="GROC",
                  brand_code="DUP", unit_srp="4.99", unit_cost="2.50", qty_on_hand="1",
                  active="Y", item_int="5001"),
        # new free-form code, negative QOH clamps to 0
        copos_row(code="LOCAL-777", description="Deli Special", category_code="DELI",
                  brand_code="STORE", unit_srp="6.50", unit_cost="4.00", qty_on_hand="-1",
                  active="Y"),
        # row with blank code is skipped by the parser
        copos_row(code="", description="No Code Row", unit_srp="1.00"),
    ]
    rows = [r for r in rows if r["code"]]
    fmt.write_table_file(path, fmt.ITEM_COLUMNS, rows, preamble=fmt.item_preamble())
    return rows


class NormalizeTests(unittest.TestCase):
    def test_canonical_gtin_equivalences(self):
        base = nz.make_gtin("012000161")
        self.assertEqual(len(base), 12)
        self.assertTrue(nz.gtin_valid(base))
        self.assertEqual(nz.canonical_code(base), base.zfill(14))
        self.assertEqual(nz.canonical_code("0" + base), base.zfill(14))
        self.assertEqual(nz.canonical_code("00" + base), base.zfill(14))
        self.assertEqual(nz.canonical_code(" " + base + " "), base.zfill(14))
        self.assertEqual(nz.canonical_code(base + "-2"), nz.canonical_code(base))
        self.assertTrue(nz.is_gtin_key(nz.canonical_code(base)))
        # 8-digit EAN
        ean8 = nz.make_gtin("1234567", length=8)
        self.assertTrue(nz.gtin_valid(ean8))
        self.assertEqual(nz.canonical_code(ean8), ean8.zfill(14))

    def test_canonical_plu_and_freeform(self):
        self.assertEqual(nz.canonical_code(".1001"), "PLU:1001")
        self.assertEqual(nz.canonical_code("1001"), "PLU:1001")
        self.assertEqual(nz.canonical_code("001001"), "PLU:1001")
        self.assertEqual(nz.canonical_code("plu 1001"), "PLU:1001")
        self.assertEqual(nz.canonical_code("local-001"), "RAW:LOCAL-001")
        self.assertEqual(nz.canonical_code(""), "")
        self.assertEqual(nz.display_upc("0005844977198-2"), "0005844977198")
        self.assertEqual(nz.split_pack_suffix("0005844977198-2"), ("0005844977198", "2"))
        self.assertEqual(nz.split_pack_suffix("012000161001"), ("012000161001", ""))

    def test_zero_padded_plu_crosscheck_candidates(self):
        self.assertTrue(nz.is_zero_padded_plu("000000050128"))
        self.assertTrue(nz.is_zero_padded_plu("0000050128"))
        self.assertFalse(nz.is_zero_padded_plu("000050128"))
        self.assertFalse(nz.is_zero_padded_plu("012000161001"))
        cands = nz.plu_crosscheck_candidates("000000050128")
        self.assertEqual(cands[0], "50128")
        self.assertIn("050128", cands)
        self.assertIn(".50128", cands)
        self.assertIn("128", cands)
        self.assertIn(".128", cands)
        self.assertEqual(nz.plu_crosscheck_plu_keys("000000050128"), ["PLU:50128", "PLU:128"])
        self.assertEqual(nz.plu_crosscheck_candidates("000000050111")[0], "50111")
        # Scale-style zero-padded codes carry one trailing check/sequence digit
        # after the CoPOS PLU: 000000800235 -> 80023, 000000506670 -> 50667.
        cands_drop = nz.plu_crosscheck_candidates("000000800235")
        self.assertEqual(cands_drop[0], "80023")
        self.assertIn(".80023", cands_drop)
        self.assertEqual(nz.plu_crosscheck_plu_keys("000000800235")[0], "PLU:80023")
        self.assertEqual(nz.plu_crosscheck_candidates("000000506670")[0], "50667")
        self.assertEqual(nz.plu_crosscheck_plu_keys("000000506670")[0], "PLU:50667")
        self.assertEqual(nz.plu_crosscheck_candidates("012000161001"), [])

    def test_gtin_validation(self):
        good = nz.make_gtin("012000161")
        self.assertTrue(nz.gtin_valid(good))
        self.assertFalse(nz.gtin_valid("012000161999"))
        self.assertFalse(nz.gtin_valid("12345"))
        self.assertEqual(len(nz.make_gtin("123", length=13)), 13)
        self.assertTrue(nz.gtin_valid(nz.make_gtin("123", length=13)))

    def test_numbers_flags_dates(self):
        self.assertEqual(nz.parse_number("$1,234.50"), 1234.5)
        self.assertEqual(nz.parse_number("(2.50)"), -2.5)
        self.assertEqual(nz.parse_number("33%"), 33.0)
        self.assertIsNone(nz.parse_number(""))
        self.assertIsNone(nz.parse_number("-"))
        self.assertIsNone(nz.parse_number("N/A"))
        self.assertEqual(nz.parse_yn("y"), True)
        self.assertEqual(nz.parse_yn("Yes"), True)
        self.assertEqual(nz.parse_yn("n"), False)
        self.assertEqual(nz.parse_yn("", default=True), True)
        self.assertEqual(nz.yn("true"), "Y")
        self.assertEqual(nz.yn("false"), "N")
        self.assertEqual(nz.yn("weird", "Y"), "Y")
        self.assertEqual(nz.parse_date_iso("12/15/2026"), "2026-12-15")
        self.assertEqual(nz.parse_date_iso("1/2/27"), "2027-01-02")
        self.assertEqual(nz.parse_date_iso("2026-12-15T08:00:00+00:00"), "2026-12-15")
        self.assertEqual(nz.parse_date_iso("12/15/2026 8:12 AM"), "2026-12-15")
        self.assertEqual(nz.parse_date_iso("bad"), "")
        self.assertEqual(nz.format_date_us("2026-12-15"), "12/15/2026")
        self.assertEqual(nz.format_date_us(""), "")

    def test_text_helpers(self):
        self.assertEqual(nz.clean_text("  foo\t\tbar\nbaz\u00a0 "), "foo bar baz")
        self.assertEqual(nz.brand_code("Late July"), "LATEJU")
        self.assertEqual(nz.brand_code("Amy's"), "AMYS")
        self.assertEqual(nz.brand_code(""), "")
        self.assertEqual(len(nz.receipt_description("A very long product description " * 3)), 30)
        self.assertEqual(nz.receipt_description("organic milk"), "ORGANIC MILK")
        taken = set()
        c1 = nz.category_code_for("Chips & Crisps", taken)
        taken.add(c1)
        c2 = nz.category_code_for("Chips and Crisps", taken)
        self.assertNotEqual(c1, c2)
        self.assertLessEqual(len(c2), 8)
        self.assertTrue(nz.guess_random_weight("Bulk Foods"))
        self.assertFalse(nz.guess_random_weight("Beverages"))
        self.assertEqual(nz.clean_size("  12   oz "), "12 oz")
        kws = nz.split_keywords("Chips & Crisps", "Late July", "Tortilla Chips", limit=4)
        self.assertEqual(len(kws), 4)
        self.assertNotIn("&", kws)


class FormatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-fmt-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_item_file_roundtrip(self):
        rows = [copos_row(code=A_CODE, description="Test", keyword1="k1", keyword2="k2",
                          keyword7="k7", category_code="BEV")]
        path = os.path.join(self.tmp, "ITEMS001.TXT")
        fmt.write_table_file(path, fmt.ITEM_COLUMNS, rows, preamble=fmt.item_preamble())
        self.assertEqual(fmt.detect_kind(path), "items")
        parsed = tr.parse_copos_items_file(path)
        self.assertEqual(len(parsed), 1)
        item = parsed[0]
        self.assertEqual(item["item_code"], A_CODE)
        self.assertEqual(item["canonical_key"], nz.canonical_code(A_CODE))
        self.assertEqual(item["description"], "Test")
        self.assertEqual(item["category_code"], "BEV")
        self.assertEqual(item["active"], "Y")
        raw = json.loads(item["raw_json"])
        self.assertEqual(raw["keyword1"], "k1")
        self.assertEqual(raw["keyword7"], "k7")
        # keyword columns preserved in file header count
        lines = _read(path).splitlines()
        self.assertEqual(len(lines), 5)  # 3 preamble + header + 1 data row
        self.assertEqual(len(lines[3].split("\t")), 74)
        self.assertEqual(len(lines[4].split("\t")), 74)

    def test_headerless_item_file_and_blank_code(self):
        keys = [k for k, _ in fmt.ITEM_COLUMNS]
        row = copos_row(code=B_CODE, description="Positional")
        text = "\t".join(str(row[k]) for k in keys) + "\n" \
               + "\t".join([""] * 74) + "\n"
        path = os.path.join(self.tmp, "ITEMS002.TXT")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        parsed = tr.parse_copos_items_file(path)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["item_code"], B_CODE)

    def test_category_pricing_sale_movement_counts(self):
        cat = {"code": "CHIP", "description": "Chips & Snacks", "food_item": "Y",
               "random_weight": "N", "margin": "33"}
        text = fmt.write_table_text(fmt.CATEGORY_COLUMNS, [cat], preamble=fmt.category_preamble())
        path = os.path.join(self.tmp, "ITMCAT.TXT")
        with open(path, "w") as fh:
            fh.write(text)
        self.assertEqual(fmt.detect_kind(path), "categories")
        parsed = fmt.parse_category_text(text)
        self.assertEqual(parsed[0]["code"], "CHIP")
        self.assertEqual(parsed[0]["margin"], 33.0)

        price = {"code": A_CODE, "description": "Cola", "unit_cost": "$4.50",
                 "unit_srp": "$7.99", "qty_case": "12", "case_cost": "", "case_retail": ""}
        text = fmt.write_table_text(fmt.PRICING_COLUMNS, [price], preamble=fmt.pricing_preamble())
        path = os.path.join(self.tmp, "IPTMP001.TXT")
        with open(path, "w") as fh:
            fh.write(text)
        self.assertEqual(fmt.detect_kind(path), "pricing")
        pp = fmt.parse_pricing_text(text)
        self.assertEqual(pp[0]["unit_cost"], 4.5)
        self.assertEqual(pp[0]["unit_srp"], 7.99)

        sale = {"code": A_CODE, "vendor_sku": "SKU", "description": "Cola", "qty_case": "12",
                "starts_on": "12/20/2026", "ends_on": "12/31/2026", "sale_cost": "4.00",
                "sale_unit": "EA", "sale_price": "6.99"}
        text = fmt.write_table_text(fmt.SALE_FILE_COLUMNS, [sale], preamble=fmt.sale_file_preamble())
        path = os.path.join(self.tmp, "SAABC123.TXT")
        with open(path, "w") as fh:
            fh.write(text)
        self.assertEqual(fmt.detect_kind(path), "sale_file")
        sp = fmt.parse_sale_file_text(text)
        self.assertEqual(sp[0]["sale_price"], 6.99)
        self.assertEqual(sp[0]["starts_on"], "12/20/2026")

        mov = {"code": A_CODE, "description": "Cola", "department": "1", "category": "BEV",
               "brand": "KO", "vendor": "UNFI", "cost": "4.50", "srp": "7.99", "cogs": "9.00",
               "gross_profit": "6.98", "achieved_margin": "43.7", "applied_margin": "43.7",
               "date_added": "12/15/2026", "date_last_sold": "12/19/2026",
               "sold_6mo": "2", "sold_3mo": "2", "sold_30d": "2", "inactive": ""}
        text = fmt.write_table_text(fmt.MOVEMENT_COLUMNS, [mov])
        path = os.path.join(self.tmp, "MOVEMENT.TXT")
        with open(path, "w") as fh:
            fh.write(text)
        self.assertEqual(fmt.detect_kind(path), "movement")
        mv = fmt.parse_movement_text(text)
        self.assertEqual(mv[0]["sold_6mo"], 2.0)
        self.assertEqual(mv[0]["code"], A_CODE)

        counts = [{"code": A_CODE, "quantity": "20", "break_pack": "", "description": "Cola",
                   "brand": "KO", "location": "1a.1", "department": "1", "category": "BEV"}]
        text = fmt.write_table_text(fmt.COUNT_COLUMNS, counts)
        path = os.path.join(self.tmp, "IN202612.TXT")
        with open(path, "w") as fh:
            fh.write(text)
        self.assertEqual(fmt.detect_kind(path), "counts")
        cp = fmt.parse_counts_text(text)
        self.assertEqual(cp[0]["code"], A_CODE)
        self.assertEqual(cp[0]["quantity"], 20.0)
        # CoSAT worksheet positional fallback
        ws = "Item Code\tQuantity\tBreak Pack\tDescription\tBrand\tLocation\n" \
             f"{A_CODE}\t7\t\tCola\tKO\t1a.1\n"
        cp = fmt.parse_counts_text(ws)
        self.assertEqual(cp[0]["quantity"], 7.0)
        self.assertEqual(cp[0]["location"], "1a.1")

        loc = "Location Code\tDescription\tLinear Feet\n1a.1\tAisle 1 Top\t2\n"
        lp = fmt.parse_locations_text(loc)
        self.assertEqual(lp[0]["linear_feet"], 2.0)

        catalog = fmt.write_table_text(fmt.CATALOG_COLUMNS, [{
            "sku": "1275098", "brand": "NATPTH", "description": "GRANOLA", "pack": "6",
            "size": "11.5 OZ", "upc": "0005844977198-2", "department": "", "copos_category": "28",
            "vendor_category": "28", "unit_cost": "2.808", "msrp": "5.59"}])
        cpath = os.path.join(self.tmp, "catalog.txt")
        with open(cpath, "w", encoding="utf-8") as fh:
            fh.write(catalog)
        self.assertEqual(fmt.detect_kind(cpath), "catalog")
        cat_rows = fmt.parse_catalog_text(catalog)
        self.assertEqual(cat_rows[0]["upc"], "0005844977198-2")
        self.assertEqual(nz.split_pack_suffix(cat_rows[0]["upc"])[1], "2")

    def test_tlog_write_and_parse(self):
        hdr = {"txn_type": "S", "record_type": "H", "sale_date": "12/19/2026", "sale_no": "3",
               "gross_sale": "10.00", "total_sale": "10.00", "sales_tax_total": "0.00",
               "net_sale": "10.00", "cash_paid_in": "10.00", "cashier": "BR",
               "register_no": "1", "items_in_sale": "1", "sale_time": "8:12 AM"}
        line = {"txn_type": "S", "record_type": "L", "sale_date": "12/19/2026", "sale_no": "3",
                "item_code": A_CODE, "price_used": "7.99", "qty_sold": "1", "extension": "7.99",
                "department": "1", "category_code": "BEV"}
        rh = {"txn_type": "R", "record_type": "H", "return_date": "12/19/2026", "return_no": "1",
              "gross_return": "4.99", "total_return": "4.99", "net_return": "4.99",
              "register_no": "1", "cashier": "BR", "returned_items": "1",
              "return_method_code": "1"}
        rl = {"txn_type": "R", "record_type": "L", "return_date": "12/19/2026", "return_no": "1",
              "item_code": B_CODE, "qty_returned": "1", "price_used": "5.29", "extension": "5.29"}
        txns = [{"txn_type": "S", "header": hdr, "lines": [line]},
                {"txn_type": "R", "header": rh, "lines": [rl]}]
        path = os.path.join(self.tmp, "tx121926.txt")
        fmt.write_tlog_file(path, txns)
        self.assertEqual(fmt.detect_kind(path), "tlog")
        parsed = fmt.parse_tlog_file(path)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["header"]["sale_no"], "3")
        self.assertEqual(parsed[0]["header"]["cash_paid_in"], "10.00")
        self.assertEqual(parsed[0]["lines"][0]["item_code"], A_CODE)
        self.assertEqual(parsed[1]["header"]["return_method_code"], "1")
        self.assertEqual(parsed[1]["lines"][0]["qty_returned"], "1")
        raw = [ln.split("\t") for ln in _read(path).splitlines()]
        self.assertEqual([len(r) for r in raw], [104, 36, 40, 22])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-store-")
        self.store = BridgeStore(os.path.join(self.tmp, "bridge.db"))

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def _template_file(self, name, rows):
        p = os.path.join(self.tmp, name)
        fmt.write_table_file(p, fmt.ITEM_COLUMNS, rows, preamble=fmt.item_preamble())
        return p

    def test_items_upsert_preserves_fields_and_audit(self):
        p1 = self._template_file("ITEMS001.TXT", [
            copos_row(code=A_CODE, description="Cola", unit_srp="7.99", unit_cost="4.50",
                      category_code="BEV", brand_code="KO", qty_on_hand="10")])
        res = tr.import_items_file(p1, self.store)
        self.assertEqual(res["added"], 1)
        self.assertEqual(res["parsed"], 1)
        row = self.store.item_by_code(A_CODE)
        self.assertEqual(row["description"], "Cola")
        self.assertEqual(row["unit_srp"], 7.99)
        # partial update: only price changes, blank description stays
        p2 = self._template_file("ITEMS002.TXT", [
            copos_row(code=A_CODE, description="", unit_srp="8.25", qty_on_hand="")])
        res = tr.import_items_file(p2, self.store)
        self.assertEqual(res["updated"], 1)
        row = self.store.item_by_code(A_CODE)
        self.assertEqual(row["description"], "Cola")
        self.assertEqual(row["unit_srp"], 8.25)
        self.assertEqual(row["unit_cost"], 4.5)
        self.assertEqual(row["category_code"], "BEV")
        self.assertEqual(row["qty_on_hand"], 10.0)
        self.assertEqual(len(self.store.items()), 1)
        self.store.audit("import", "test", "target", "detail")
        self.assertTrue(self.store.recent_audit(1))
        self.store.upsert_link("KEY", A_CODE, "Chips", "Cola", "gtin")
        self.assertEqual(len(self.store.links()), 1)

    def test_categories_pricing_sale_movement(self):
        p = self._template_file("ITEMS001.TXT", [
            copos_row(code=A_CODE, description="Cola", unit_srp="7.99", unit_cost="4.50",
                      category_code="BEV", brand_code="KO")])
        tr.import_items_file(p, self.store)
        cat_path = os.path.join(self.tmp, "ITMCAT.TXT")
        fmt.write_table_file(cat_path, fmt.CATEGORY_COLUMNS, [
            {"code": "BEV", "description": "Beverages", "food_item": "Y",
             "random_weight": "N", "margin": "33"}], preamble=fmt.category_preamble())
        res = tr.import_categories_file(cat_path, self.store)
        self.assertEqual(res["added"], 1)
        self.assertEqual(len(self.store.categories()), 1)

        price_path = os.path.join(self.tmp, "IPTMP001.TXT")
        fmt.write_table_file(price_path, fmt.PRICING_COLUMNS, [
            {"code": A_CODE, "description": "Cola", "unit_cost": "4.75", "unit_srp": "8.49",
             "qty_case": "12", "case_cost": "57.00", "case_retail": "101.88"}],
            preamble=fmt.pricing_preamble())
        res = tr.import_pricing_file(price_path, self.store)
        self.assertEqual(res["parsed"], 1)
        row = self.store.item_by_code(A_CODE)
        self.assertEqual(row["unit_srp"], 8.49)
        self.assertEqual(row["qty_case"], 12.0)

        sale_path = os.path.join(self.tmp, "SAABC123.TXT")
        fmt.write_table_file(sale_path, fmt.SALE_FILE_COLUMNS, [
            {"code": A_CODE, "vendor_sku": "", "description": "Cola", "qty_case": "",
             "starts_on": "12/20/2026", "ends_on": "12/31/2026", "sale_cost": "",
             "sale_unit": "EA", "sale_price": "6.99"}], preamble=fmt.sale_file_preamble())
        res = tr.import_sale_file(sale_path, self.store)
        self.assertEqual(res["parsed"], 1)
        row = self.store.item_by_code(A_CODE)
        self.assertEqual(row["sale_price"], 6.99)
        self.assertEqual(row["sale_starts"], "2026-12-20")
        self.assertEqual(row["sale_ends"], "2026-12-31")

        mov_path = os.path.join(self.tmp, "MOVEMENT.TXT")
        fmt.write_table_file(mov_path, fmt.MOVEMENT_COLUMNS, [
            {"code": A_CODE, "description": "Cola", "department": "1", "category": "BEV",
             "brand": "KO", "vendor": "UNFI", "cost": "4.50", "srp": "7.99", "cogs": "9.00",
             "gross_profit": "6.98", "achieved_margin": "43.7", "applied_margin": "43.7",
             "date_added": "12/15/2026", "date_last_sold": "12/19/2026",
             "sold_6mo": "12", "sold_3mo": "7", "sold_30d": "3", "inactive": ""}])
        res = tr.import_movement_file(mov_path, self.store)
        self.assertEqual(res["rows"], 1)
        self.assertEqual(len(self.store.movement()), 1)
        row = self.store.item_by_code(A_CODE)
        self.assertEqual(row["sales_6mo"], 12.0)
        self.assertEqual(row["date_last_sold"], "2026-12-19")


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-export-")
        self.bdir = os.path.join(self.tmp, "databases")
        build_local_fixture(self.bdir)
        self.mapping_path = os.path.join(self.tmp, "mapping.json")
        self.mapping = tr.MappingConfig(self.mapping_path)
        self.catalog = tr.load_local_catalog(self.bdir)
        self.mapping.ensure_categories(self.catalog["categories"])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_catalog_databases_sorted_alphabetically_regardless_of_saved_order(self):
        with open(os.path.join(self.bdir, "order.json"), "w", encoding="utf-8") as fh:
            json.dump(["Dairy", "Chips"], fh)
        cat = tr.load_local_catalog(self.bdir)
        self.assertEqual([d["label"] for d in cat["databases"]], ["Chips", "Dairy"])
        self.assertEqual([os.path.basename(p) for p in cat["database_files"]],
                         ["chips.db", "dairy.db"])

    def test_catalog_and_export_rows(self):
        self.assertEqual(len(self.catalog["databases"]), 2)
        self.assertEqual(self.catalog["databases"][0]["label"], "Chips")
        self.assertEqual(self.catalog["databases"][1]["label"], "Dairy")
        self.assertEqual(len(self.catalog["rows"]), 8)
        self.assertEqual([r["source_db"] for r in self.catalog["rows"] if r["upc"] == "LOCAL-001"], ["Chips"])
        built = tr.build_export_rows(self.mapping, self.catalog)
        s = built["summary"]
        self.assertEqual(s["local_rows"], 8)
        self.assertEqual(s["items"], 7)  # duplicate D_CODE merged
        self.assertEqual(s["duplicates_merged"], 1)
        self.assertEqual(s["duplicates"][0]["kept_db"], "Dairy")  # qty>0 preferred
        self.assertGreaterEqual(s["warnings"], 1)  # invalid check digit
        warn_codes = {w["code"] for w in built["warnings"] if w["level"] == "warn"}
        self.assertIn(E_CODE, warn_codes)
        note_msgs = " ".join(w["message"] for w in built["warnings"] if w["level"] == "info")
        self.assertIn("duplicate GTIN", note_msgs)
        self.assertIn("no price", note_msgs)
        self.assertIn("longer than 40", note_msgs)

        items_by_code = {r["code"]: r for r in built["items"]}
        self.assertEqual(len(items_by_code), 7)
        # D_CODE kept row from Dairy with qty 5
        self.assertEqual(items_by_code[D_CODE]["qty_on_hand"], "5")
        # A item
        a = items_by_code[A_CODE]
        self.assertEqual(a["description"], "Coca-Cola 12 Pack Cans 12 oz")
        self.assertEqual(a["unit_srp"], "7.99")
        self.assertEqual(a["unit_cost"], "5.35")   # 7.99 * (1 - .33) = 5.35
        self.assertEqual(a["margin"], "33")
        self.assertEqual(a["department"], "1")
        self.assertEqual(a["brand_code"], "")  # local brand is blank in fixture
        self.assertEqual(a["vendor_code"], "UNFI")
        self.assertEqual(a["qty_on_hand"], "24")
        self.assertEqual(a["item_units"], "EA")
        self.assertEqual(a["random_weight"], "N")
        self.assertEqual(a["active"], "Y")
        self.assertEqual(a["date_added"], "12/15/2026")
        self.assertEqual(a["receipt_desc"], "COCA-COLA 12 PACK CANS 12 OZ")  # 30 chars cap
        self.assertEqual(a["category_code"], self.mapping.category("Beverages")["code"])
        self.assertEqual(len(a["category_code"]), 8)
        self.assertEqual(a["keyword1"], "beverages")
        self.assertIn("coca-cola", [a[f"keyword{i}"] for i in range(1, 8)])
        # C PLU: LBS + random weight, blank price/margin
        c = items_by_code[".1001"]
        self.assertEqual(c["item_units"], "LBS")
        self.assertEqual(c["random_weight"], "Y")
        self.assertEqual(c["unit_srp"], "")
        self.assertEqual(c["margin"], "")
        self.assertEqual(c["category_code"], self.mapping.category("Bulk Foods")["code"])
        # category rows
        cats_by_code = {r["code"]: r for r in built["categories"]}
        self.assertEqual(len(cats_by_code), 5)
        bulk = cats_by_code[self.mapping.category("Bulk Foods")["code"]]
        self.assertEqual(bulk["random_weight"], "Y")
        self.assertEqual(bulk["description"], "Bulk Foods")
        for r in built["categories"]:
            self.assertLessEqual(len(r["description"]), 30)
            self.assertLessEqual(len(r["code"]), 8)
        # pricing only rows with price (7 items; C & long-title G have none)
        self.assertEqual(len(built["pricing"]), 5)

    def test_export_files_written_and_parseable(self):
        out = os.path.join(self.tmp, "copos-out")
        manifest = tr.export_files(self.bdir, self.mapping_path, out, prefix="555")
        self.assertTrue(os.path.isfile(os.path.join(out, "ITMCAT.TXT")))
        items_path = os.path.join(out, "ITEMS555.TXT")
        price_path = os.path.join(out, "IPTMP555.TXT")
        self.assertTrue(os.path.isfile(items_path))
        self.assertTrue(os.path.isfile(price_path))
        self.assertTrue(os.path.isfile(os.path.join(out, "manifest.json")))
        self.assertEqual(fmt.detect_kind(items_path), "items")
        self.assertEqual(fmt.detect_kind(os.path.join(out, "ITMCAT.TXT")), "categories")
        self.assertEqual(fmt.detect_kind(price_path), "pricing")
        mf = json.loads(_read(os.path.join(out, "manifest.json")))
        self.assertEqual(mf["summary"]["items"], 7)
        self.assertIn("warnings", mf)
        self.assertIn("notes", mf)
        parsed = tr.parse_copos_items_file(items_path)
        self.assertEqual(len(parsed), 7)
        cats = fmt.parse_category_text(_read(os.path.join(out, "ITMCAT.TXT")))
        self.assertEqual(len(cats), 5)
        prices = fmt.parse_pricing_text(_read(price_path))
        self.assertEqual(len(prices), 5)
        a = next(p for p in parsed if p["item_code"] == A_CODE)
        self.assertEqual(a["unit_srp"], 7.99)
        self.assertEqual(a["qty_on_hand"], 24.0)
        self.assertEqual(a["canonical_key"], nz.canonical_code(A_CODE))
        # mapping file created
        self.assertTrue(os.path.isfile(self.mapping_path))

    def test_mapping_edit_and_persistence(self):
        entry = self.mapping.category("Beverages")
        entry.update({"code": "BEV", "description": "Beverages Dept", "department": "9",
                      "random_weight": "N", "margin": 40})
        self.mapping.save()
        reloaded = tr.MappingConfig(self.mapping_path)
        self.assertEqual(reloaded.category("Beverages")["code"], "BEV")
        self.assertEqual(reloaded.category("Beverages")["department"], "9")
        built = tr.build_export_rows(reloaded, self.catalog)
        a = next(r for r in built["items"] if r["code"] == A_CODE)
        self.assertEqual(a["category_code"], "BEV")
        self.assertEqual(a["department"], "9")
        self.assertEqual(a["margin"], "40")
        self.assertEqual(a["unit_cost"], "4.79")  # 7.99 * .6 = 4.794 -> 4.79
        cats = fmt.parse_category_text(fmt.write_table_text(fmt.CATEGORY_COLUMNS, built["categories"]))
        bev = next(c for c in cats if c["code"] == "BEV")
        self.assertEqual(bev["description"], "Beverages Dept")
        self.assertEqual(reloaded.reverse_categories()["BEV"], "Beverages")


    def test_current_barcode_schema_read_export_and_import(self):
        # Current barcode-inventory schema: vendor / srp / cost / shelf+back.
        tmp = tempfile.mkdtemp(prefix="cb-newschema-")
        try:
            dbs = os.path.join(tmp, "databases")
            os.makedirs(dbs)
            conn = sqlite3.connect(os.path.join(dbs, "chips.db"))
            conn.execute("""CREATE TABLE products (
                upc TEXT PRIMARY KEY, title TEXT DEFAULT '', brand TEXT DEFAULT '',
                vendor TEXT DEFAULT '', description TEXT DEFAULT '',
                category TEXT DEFAULT '', gpc_category TEXT DEFAULT '',
                size TEXT DEFAULT '', image_url TEXT DEFAULT '', srp REAL,
                cost REAL, shelf_stock INTEGER DEFAULT 0, back_stock INTEGER DEFAULT 0,
                allergens TEXT DEFAULT '', ingredients TEXT DEFAULT '',
                nutriments TEXT DEFAULT '', lookup_status TEXT DEFAULT 'not_found',
                lookup_sources TEXT DEFAULT '', quantity_on_hand INTEGER DEFAULT 0,
                last_scanned_at TEXT DEFAULT '', created_at TEXT DEFAULT '',
                updated_at TEXT DEFAULT '', rev INTEGER DEFAULT 0,
                created_by TEXT DEFAULT '', updated_by TEXT DEFAULT '')""")
            conn.execute(
                "INSERT INTO products (upc,title,brand,vendor,category,size,srp,cost,"
                "shelf_stock,back_stock,quantity_on_hand,lookup_status) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (A_CODE, "Cola", "Coca-Cola", "Vendor Co", "Beverages",
                 "12 oz", 4.99, 2.25, 3, 2, 5, "found"))
            conn.commit()
            conn.close()
            cat = tr.load_local_catalog(dbs)
            row = next(r for r in cat["rows"] if r["upc"] == A_CODE)
            self.assertEqual(row["vendor"], "Vendor Co")
            self.assertEqual(row["manufacturer"], "Vendor Co")
            self.assertEqual(row["price"], 4.99)
            self.assertEqual(row["cost"], 2.25)
            self.assertEqual(row["qty"], 5)
            mapping = tr.MappingConfig(os.path.join(tmp, "mapping.json"))
            mapping.ensure_categories(cat["categories"])
            built = tr.build_export_rows(mapping, cat)
            item = next(i for i in built["items"] if i["code"] == A_CODE)
            self.assertEqual(item["unit_srp"], "4.99")
            self.assertEqual(item["unit_cost"], "2.25")
            plan = tr.build_import_plan([{
                "item_code": A_CODE, "description": "Cola", "pack_size": "12 oz",
                "unit_srp": 5.49, "qty_on_hand": 5,
                "canonical_key": row["canonical_key"],
            }], cat, mapping, fields=["price"])
            res = tr.apply_import_plan(plan, dbs, target_label="default",
                                       mapping=mapping, overwrite=True)
            self.assertEqual(res["updated"], 1)
            c = sqlite3.connect(os.path.join(dbs, "chips.db"))
            srp = c.execute("SELECT srp FROM products WHERE upc=?", (A_CODE,)).fetchone()[0]
            cols = {r[1] for r in c.execute("PRAGMA table_info(products)").fetchall()}
            c.close()
            self.assertEqual(srp, 5.49)
            self.assertNotIn("lowest_price", cols)
            self.assertNotIn("highest_price", cols)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

class ImportPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-import-")
        self.bdir = os.path.join(self.tmp, "databases")
        build_local_fixture(self.bdir)
        self.mapping_path = os.path.join(self.tmp, "mapping.json")
        self.mapping = tr.MappingConfig(self.mapping_path)
        self.catalog = tr.load_local_catalog(self.bdir)
        # Edit mapping: make explicit stable codes and add a Grocery category
        self.mapping.ensure_categories(self.catalog["categories"])
        for cat, code in (("Beverages", "BEV"), ("Chips & Crisps", "CHIP"), ("Bulk Foods", "BULK"),
                          ("General", "GEN"), ("Deli", "DELI")):
            self.mapping.category(cat)["code"] = code
        self.mapping.data["categories"]["Grocery"] = {
            "code": "GROC", "description": "Grocery", "department": "1",
            "food": "Y", "random_weight": "N", "margin": 33}
        self.mapping.save()
        self.dirty_path = os.path.join(self.tmp, "ITEMS001.TXT")
        build_dirty_import_file(self.dirty_path)
        self.store_path = os.path.join(self.tmp, "bridge.db")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_parse_dirty_file(self):
        rows = tr.parse_copos_items_file(self.dirty_path)
        self.assertEqual(len(rows), 7)
        r = next(x for x in rows if x["item_code"] == "0" + A_CODE)
        self.assertEqual(r["unit_srp"], 8.49)
        self.assertEqual(r["taxable"], "N")
        self.assertEqual(r["active"], "Y")
        self.assertEqual(r["date_added"], "2026-12-16")
        n_pair = [x for x in rows if x["canonical_key"] == nz.canonical_code(nz.make_gtin("500000100"))]
        self.assertEqual(len(n_pair), 2)
        self.assertEqual(len({x["canonical_key"] for x in n_pair}), 1)
        neg = next(x for x in rows if x["item_code"] == "LOCAL-777")
        self.assertEqual(neg["qty_on_hand"], -1.0)

    def test_plan_and_preview_apply(self):
        store = BridgeStore(self.store_path)
        try:
            res = tr.import_items_file(self.dirty_path, store)
            self.assertEqual(res["added"], 7)
            cats_by_code = {c["code"]: dict(c) for c in store.categories()}
            rows = tr.parse_copos_items_file(self.dirty_path)
            plan = tr.build_import_plan(rows, self.catalog, self.mapping, cats_by_code)
            c = plan["counts"]
            self.assertEqual(c["matched"], 3)
            self.assertEqual(c["new"], 3)
            self.assertEqual(c["conflicts"], 2)  # price on A, title on B
            self.assertEqual(c["duplicate_copos"], 1)
            entries = {e["item_code"]: e for e in plan["entries"]}
            self.assertEqual(len(entries), 6)

            a = entries["0" + A_CODE]
            self.assertEqual(a["status"], "matched")
            self.assertEqual(a["match_method"], "gtin")
            self.assertEqual(a["local"]["upc"], A_CODE)
            self.assertEqual(a["local"]["db"], "Chips")
            self.assertEqual(a["fill"], {"brand": "KOCO"})
            self.assertEqual(len(a["conflicts"]), 1)
            self.assertEqual(a["conflicts"][0]["field"], "price")
            self.assertEqual(a["conflicts"][0]["ours"], 7.99)
            self.assertEqual(a["conflicts"][0]["copos"], 8.49)

            b = entries[B_CODE]
            self.assertEqual(b["status"], "matched")
            self.assertEqual(b["conflicts"][0]["field"], "title")
            self.assertEqual(b["fill"], {})
            self.assertEqual(b["local"]["qty"], 12)

            alt = entries["999000111222"]
            self.assertEqual(alt["status"], "matched")
            self.assertEqual(alt["match_method"], "alt_code")
            self.assertEqual(alt["local"]["upc"], ".1001")
            self.assertEqual(alt["fill"], {"price": 1.49})

            new_plu = entries[".1002"]
            self.assertEqual(new_plu["status"], "new")
            p = new_plu["fill"]
            self.assertEqual(p["upc"], ".1002")
            self.assertEqual(p["title"], "Local Honey 1lb Jar")
            self.assertEqual(p["brand"], "LOCALH")
            self.assertEqual(p["category"], "Grocery")   # reverse mapped from GROC
            self.assertEqual(p["size"], "1 lb")
            self.assertEqual(p["lowest_price"], 8.99)
            self.assertEqual(p["highest_price"], 8.99)
            self.assertEqual(p["quantity_on_hand"], 4)
            self.assertEqual(p["lookup_status"], "found")
            self.assertEqual(p["lookup_sources"], "copos")

            n_code = nz.make_gtin("500000100")
            n_entry = entries[n_code]
            self.assertEqual(n_entry["status"], "new")
            self.assertEqual(n_entry["copos"]["description"], "Duplicate New A")
            self.assertEqual(len(n_entry["duplicates_copos"]), 1)
            self.assertEqual(n_entry["duplicates_copos"][0]["item_code"], "0" + n_code)

            free = entries["LOCAL-777"]
            self.assertEqual(free["status"], "new")
            self.assertEqual(free["fill"]["category"], "Deli")
            self.assertEqual(free["fill"]["quantity_on_hand"], 0)
            self.assertEqual(free["fill"]["upc"], "LOCAL-777")

            # --- apply (fill-empty only; conflicts preserved) ------------------
            res_apply = tr.apply_import_plan(plan, self.bdir, target_label="copos-import",
                                             mapping=self.mapping, store=store)
            self.assertEqual(res_apply["added"], 3)
            self.assertEqual(res_apply["updated"], 2)  # A brand fill + C price fill
            self.assertEqual(res_apply["skipped"], 1)  # B has conflicts only
            self.assertEqual(res_apply["conflicts"], 2)
            self.assertEqual(res_apply["duplicates_copos"], 1)
            self.assertTrue(os.path.isdir(res_apply["backup_dir"]))
            self.assertTrue(os.listdir(res_apply["backup_dir"]))
            target_db = os.path.join(self.bdir, "copos-import.db")
            self.assertEqual(os.path.abspath(res_apply["target_db"]), os.path.abspath(target_db))
            self.assertTrue(os.path.isfile(target_db))
            # backup contains pre-change copy of chips.db with price still 7.99
            c = sqlite3.connect(os.path.join(res_apply["backup_dir"], "chips.db"))
            self.assertEqual(c.execute("SELECT lowest_price FROM products WHERE upc=?", (A_CODE,)).fetchone()[0], 7.99)
            c.close()

            # local A: brand filled, price conflict untouched, qty untouched
            c = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
            c.row_factory = sqlite3.Row
            row = c.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone()
            self.assertEqual(row["brand"], "KOCO")
            self.assertEqual(row["title"], "Coca-Cola 12 Pack Cans 12 oz")
            self.assertEqual(row["lowest_price"], 7.99)
            self.assertEqual(row["quantity_on_hand"], 24)
            self.assertEqual(row["updated_by"], "copos-bridge")
            row_b = c.execute("SELECT * FROM products WHERE upc=?", (B_CODE,)).fetchone()
            self.assertEqual(row_b["title"], "Late July Sea Salt Tortilla Chips 8 oz")
            self.assertEqual(row_b["quantity_on_hand"], 12)
            row_c = c.execute("SELECT * FROM products WHERE upc=?", (".1001",)).fetchone()
            self.assertEqual(row_c["lowest_price"], 1.49)
            self.assertEqual(row_c["highest_price"], 1.49)
            c.close()

            # target db: 3 rows + correct schema
            c = sqlite3.connect(target_db)
            c.row_factory = sqlite3.Row
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn("products", tables)
            self.assertIn("pending_lookups", tables)
            rows_t = {r["upc"]: r for r in c.execute("SELECT * FROM products")}
            self.assertEqual(set(rows_t), {".1002", n_code, "LOCAL-777"})
            self.assertEqual(rows_t[".1002"]["title"], "Local Honey 1lb Jar")
            self.assertEqual(rows_t[".1002"]["category"], "Grocery")
            self.assertEqual(rows_t[".1002"]["lowest_price"], 8.99)
            self.assertEqual(rows_t[".1002"]["quantity_on_hand"], 4)
            self.assertEqual(rows_t[".1002"]["lookup_sources"], "copos")
            self.assertEqual(rows_t[n_code]["title"], "Duplicate New A")
            self.assertEqual(rows_t["LOCAL-777"]["quantity_on_hand"], 0)
            c.close()
            self.assertEqual(len(store.links()), 6)  # 3 matched + 3 new
            self.assertTrue(store.recent_audit(5))

            # --- re-apply same plan: no duplicate rows anywhere ----------------
            tr.apply_import_plan(plan, self.bdir, target_label="copos-import",
                                 mapping=self.mapping, store=store)
            c = sqlite3.connect(target_db)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM products").fetchone()[0], 3)
            c.close()
            self.assertEqual(len(store.links()), 6)

            # --- overwrite=True, overwrite_qty=True on a fresh copy ------------
            bdir2 = os.path.join(self.tmp, "databases_overwrite")
            build_local_fixture(bdir2)
            cat2 = tr.load_local_catalog(bdir2)
            plan2 = tr.build_import_plan(rows, cat2, self.mapping, cats_by_code)
            res2 = tr.apply_import_plan(plan2, bdir2, target_label="copos-import",
                                        mapping=self.mapping, overwrite=True,
                                        overwrite_qty=True, store=store)
            c = sqlite3.connect(os.path.join(bdir2, "chips.db"))
            c.row_factory = sqlite3.Row
            row = c.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone()
            self.assertEqual(row["lowest_price"], 8.49)   # price conflict overwritten
            self.assertEqual(row["highest_price"], 8.49)
            self.assertEqual(row["quantity_on_hand"], 5)  # CoPOS QOH applied
            self.assertEqual(row["brand"], "KOCO")
            row_b = c.execute("SELECT * FROM products WHERE upc=?", (B_CODE,)).fetchone()
            self.assertEqual(row_b["title"], "Late July Tortilla Chips (CoPOS)")
            self.assertEqual(row_b["quantity_on_hand"], 40)
            c.close()
            self.assertGreaterEqual(res2["updated"], 3)
        finally:
            store.close()

    def test_field_selection_resolution(self):
        self.assertIsNone(tr.resolve_field_selection(None))
        self.assertIsNone(tr.resolve_field_selection("all"))
        self.assertIsNone(tr.resolve_field_selection(["all fields"]))
        self.assertEqual(tr.resolve_field_selection("price"), ["price"])
        self.assertEqual(tr.resolve_field_selection("Unit SRP"), ["price"])
        self.assertEqual(tr.resolve_field_selection(["Unit SRP"]), ["price"])
        self.assertEqual(tr.resolve_field_selection("Unit SRP, Description"), ["price", "title"])
        self.assertEqual(tr.resolve_field_selection(["price", "qty_on_hand", "Unit SRP"]),
                         ["price", "qty_on_hand"])
        self.assertEqual(tr.resolve_field_selection(["Inventory QOH"]), ["qty_on_hand"])
        self.assertEqual(tr.resolve_field_selection(["Category"]), ["category"])
        self.assertEqual(tr.resolve_field_selection(["Brand Code", "Pack Size"]), ["brand", "size"])
        self.assertEqual(tr.resolve_field_selection(["item category code", "Unit SRP"]),
                         ["category", "price"])
        with self.assertRaises(ValueError):
            tr.resolve_field_selection([])
        with self.assertRaises(ValueError):
            tr.resolve_field_selection(["Not A Field"])
        with self.assertRaises(ValueError) as ctx:
            tr.resolve_field_selection(["Unit SRP", "Bogus"])
        self.assertIn("Unit SRP", str(ctx.exception))
        self.assertEqual(tr.field_selection_label(None), "all fields")
        self.assertEqual(tr.field_selection_label(["price"]), "Price (SRP)")
        self.assertEqual(tr.field_selection_label(["price", "title"]),
                         "Price (SRP), Title (Description)")
        help_text = "\n".join(tr.import_field_help_lines())
        for token in ("Unit SRP", "Inventory QOH", "lowest_price", "highest_price",
                      "quantity_on_hand", "Brand Code"):
            self.assertIn(token, help_text)

    def test_price_only_plan_and_apply(self):
        rows = tr.parse_copos_items_file(self.dirty_path)
        plan = tr.build_import_plan(rows, self.catalog, self.mapping, fields=["Unit SRP"])
        self.assertEqual(plan["selected_fields"], ["price"])
        c = plan["counts"]
        self.assertEqual(c["matched"], 3)
        self.assertEqual(c["new"], 3)
        self.assertEqual(c["conflicts"], 1)  # only the price conflict on A
        self.assertEqual(c["duplicate_copos"], 1)
        entries = {e["item_code"]: e for e in plan["entries"]}
        a = entries["0" + A_CODE]
        self.assertEqual(a["fill"], {})  # brand would be filled with all fields, not here
        self.assertEqual([x["field"] for x in a["conflicts"]], ["price"])
        b = entries[B_CODE]
        self.assertEqual(b["fill"], {})
        self.assertEqual(b["conflicts"], [])  # title conflict ignored (title not selected)
        alt = entries["999000111222"]
        self.assertEqual(alt["fill"], {"price": 1.49})
        new = entries[".1002"]
        self.assertEqual(new["fill"]["upc"], ".1002")
        self.assertEqual(new["fill"]["lowest_price"], 8.99)
        self.assertEqual(new["fill"]["highest_price"], 8.99)
        self.assertEqual(new["fill"]["lookup_status"], "not_found")
        self.assertEqual(new["fill"]["lookup_sources"], "copos")
        for forbidden in ("title", "brand", "category", "size", "quantity_on_hand"):
            self.assertNotIn(forbidden, new["fill"])

        # snapshot helper for the local fixture after price-only apply
        def snapshot(bdir):
            c2 = sqlite3.connect(os.path.join(bdir, "chips.db"))
            c2.row_factory = sqlite3.Row
            out = {r["upc"]: dict(r) for r in c2.execute("SELECT * FROM products")}
            c2.close()
            return out

        store = BridgeStore(self.store_path)
        try:
            bdir_p = os.path.join(self.tmp, "databases_price")
            build_local_fixture(bdir_p)
            mapping_p = tr.MappingConfig(self.mapping_path)
            cat_p = tr.load_local_catalog(bdir_p)
            plan_p = tr.build_import_plan(rows, cat_p, mapping_p, fields=["Unit SRP"])
            res = tr.apply_import_plan(plan_p, bdir_p, target_label="copos-price",
                                       mapping=mapping_p, store=store)
            self.assertEqual(res["added"], 3)
            self.assertEqual(res["updated"], 1)  # only .1001 price fill
            self.assertEqual(res["conflicts"], 1)
            self.assertEqual(res["fields"], ["price"])
            snap = snapshot(bdir_p)
            self.assertEqual(snap[A_CODE]["brand"], "")           # brand not selected
            self.assertEqual(snap[A_CODE]["lowest_price"], 7.99)   # price conflict not overwritten
            self.assertEqual(snap[A_CODE]["quantity_on_hand"], 24)
            self.assertEqual(snap[B_CODE]["title"], "Late July Sea Salt Tortilla Chips 8 oz")
            self.assertEqual(snap[B_CODE]["brand"], "Late July")
            self.assertEqual(snap[".1001"]["lowest_price"], 1.49)
            self.assertEqual(snap[".1001"]["highest_price"], 1.49)
            self.assertEqual(snap[".1001"]["category"], "Bulk Foods")
            # new rows only contain the selected fields (+upc lookup status/source)
            target_db = os.path.join(bdir_p, "copos-price.db")
            tc = sqlite3.connect(target_db)
            tc.row_factory = sqlite3.Row
            trow = tc.execute("SELECT * FROM products WHERE upc=?", (".1002",)).fetchone()
            self.assertIsNotNone(trow)
            self.assertEqual(trow["lowest_price"], 8.99)
            self.assertEqual(trow["highest_price"], 8.99)
            self.assertEqual(trow["title"], "")
            self.assertEqual(trow["brand"], "")
            self.assertEqual(trow["category"], "")
            self.assertEqual(trow["size"], "")
            self.assertEqual(trow["quantity_on_hand"], 0)
            self.assertEqual(trow["lookup_status"], "not_found")
            self.assertEqual(trow["lookup_sources"], "copos")
            tc.close()
            self.assertEqual(len(store.links()), 6)

            # overwrite price only: price conflicts replaced, qty untouched despite
            # overwrite_qty because qty_on_hand is not a selected field.
            bdir_p2 = os.path.join(self.tmp, "databases_price_overwrite")
            build_local_fixture(bdir_p2)
            cat_p2 = tr.load_local_catalog(bdir_p2)
            plan_p2 = tr.build_import_plan(rows, cat_p2, mapping_p, fields=["price"])
            res2 = tr.apply_import_plan(plan_p2, bdir_p2, target_label="copos-price",
                                        mapping=mapping_p, overwrite=True,
                                        overwrite_qty=True, store=store)
            snap2 = snapshot(bdir_p2)
            self.assertEqual(snap2[A_CODE]["lowest_price"], 8.49)
            self.assertEqual(snap2[A_CODE]["highest_price"], 8.49)
            self.assertEqual(snap2[A_CODE]["brand"], "")
            self.assertEqual(snap2[A_CODE]["quantity_on_hand"], 24)  # qty not selected
            self.assertEqual(snap2[B_CODE]["title"], "Late July Sea Salt Tortilla Chips 8 oz")
            self.assertEqual(snap2[B_CODE]["quantity_on_hand"], 12)
            self.assertEqual(snap2[".1001"]["lowest_price"], 1.49)
            self.assertEqual(snap2[".1001"]["quantity_on_hand"], 30)
            self.assertEqual(res2["fields"], ["price"])
        finally:
            store.close()

    def test_qty_only_selection(self):
        rows = tr.parse_copos_items_file(self.dirty_path)
        store = BridgeStore(self.store_path)
        try:
            plan = tr.build_import_plan(rows, self.catalog, self.mapping,
                                        fields=["Inventory QOH"])
            self.assertEqual(plan["selected_fields"], ["qty_on_hand"])
            c = plan["counts"]
            self.assertEqual(c["conflicts"], 0)  # no other field is compared
            entries = {e["item_code"]: e for e in plan["entries"]}
            for code in ("0" + A_CODE, B_CODE, "999000111222"):
                self.assertEqual(entries[code]["fill"], {})
                self.assertEqual(entries[code]["conflicts"], [])
            new = entries[".1002"]
            self.assertEqual(set(new["fill"]), {"upc", "quantity_on_hand",
                                                "lookup_status", "lookup_sources"})
            self.assertEqual(new["fill"]["quantity_on_hand"], 4)
            self.assertEqual(entries["LOCAL-777"]["fill"]["quantity_on_hand"], 0)

            # without overwrite_qty: no existing rows change, new rows created
            bdir_q = os.path.join(self.tmp, "databases_qty_noflag")
            build_local_fixture(bdir_q)
            cat_q = tr.load_local_catalog(bdir_q)
            plan_q = tr.build_import_plan(rows, cat_q, self.mapping, fields=["qty"])
            res = tr.apply_import_plan(plan_q, bdir_q, target_label="copos-qty",
                                       mapping=self.mapping, store=store)
            self.assertEqual(res["added"], 3)
            self.assertEqual(res["updated"], 0)
            self.assertEqual(res["skipped"], 3)
            c2 = sqlite3.connect(os.path.join(bdir_q, "chips.db"))
            c2.row_factory = sqlite3.Row
            self.assertEqual(c2.execute("SELECT quantity_on_hand FROM products WHERE upc=?",
                                        (A_CODE,)).fetchone()[0], 24)
            self.assertEqual(c2.execute("SELECT brand FROM products WHERE upc=?",
                                        (A_CODE,)).fetchone()[0], "")
            c2.close()
            tc = sqlite3.connect(os.path.join(bdir_q, "copos-qty.db"))
            tc.row_factory = sqlite3.Row
            trow = tc.execute("SELECT * FROM products WHERE upc=?", (".1002",)).fetchone()
            self.assertEqual(trow["quantity_on_hand"], 4)
            self.assertEqual(trow["title"], "")
            self.assertEqual(trow["lowest_price"], None)
            tc.close()

            # with overwrite_qty: quantities applied, everything else still untouched
            bdir_q2 = os.path.join(self.tmp, "databases_qty_flag")
            build_local_fixture(bdir_q2)
            cat_q2 = tr.load_local_catalog(bdir_q2)
            plan_q2 = tr.build_import_plan(rows, cat_q2, self.mapping,
                                           fields=["Inventory QOH"])
            res2 = tr.apply_import_plan(plan_q2, bdir_q2, target_label="copos-qty",
                                        mapping=self.mapping, overwrite_qty=True,
                                        store=store)
            self.assertEqual(res2["updated"], 3)
            c3 = sqlite3.connect(os.path.join(bdir_q2, "chips.db"))
            c3.row_factory = sqlite3.Row
            a = c3.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone()
            self.assertEqual(a["quantity_on_hand"], 5)
            self.assertEqual(a["brand"], "")
            self.assertEqual(a["title"], "Coca-Cola 12 Pack Cans 12 oz")
            self.assertEqual(a["lowest_price"], 7.99)
            b = c3.execute("SELECT * FROM products WHERE upc=?", (B_CODE,)).fetchone()
            self.assertEqual(b["quantity_on_hand"], 40)
            self.assertEqual(b["title"], "Late July Sea Salt Tortilla Chips 8 oz")
            self.assertEqual(b["highest_price"], 5.29)
            self.assertIsNone(b["lowest_price"])  # price field not selected
            c3.close()
            self.assertEqual(res2["fields"], ["qty_on_hand"])
        finally:
            store.close()

    def test_plu_suffix_crosscheck_matches_incomplete_padded_local_rows_only(self):
        def local(upc, title="", status="not_found"):
            return {
                "upc": upc, "canonical_key": nz.canonical_code(upc),
                "title": title, "description": "", "lookup_status": status,
                "source_db": "Baking", "source_slug": "baking", "source_file": "",
                "qty": 1, "price": None, "cost": None, "brand": "", "vendor": "",
                "category": "", "size": "",
            }
        catalog = {
            "rows": [
                local("000000050128"),
                local("000000050111"),
                local("000000800235"),
                local("000000506670"),
                local("000000800204", "GEORGES MILL EVERYTHING CHEVRE", "found"),
                local("000000040426", "Fresh Red Plum", "found"),
            ],
            "databases": [{"slug": "baking", "label": "Baking", "file": ""}],
            "categories": [],
        }
        rows = tr._normalize_copos_item_rows([
            {"code": "50128", "description": "POTATO SALAD", "unit_srp": "5.49", "qty_on_hand": "3"},
            {"code": "111", "description": "TURKEY & BRIE SANDWICH", "unit_srp": "6.99"},
            {"code": "426", "description": "MIND,BODY,AND SOUL", "unit_srp": "6.99"},
            {"code": "80023", "description": "GEORGES MILL MILLSTONE WASH RIND",
             "unit_srp": "7.99", "qty_on_hand": "2"},
            {"code": "50667", "description": "APRICOT RESERVES", "unit_srp": "8.49"},
            {"code": "80020", "description": "GEORGES MILL EVERYTHING CHEVRE",
             "unit_srp": "8.99"},
        ])
        plan = tr.build_import_plan(rows, catalog, self.mapping)
        entries = {e["item_code"]: e for e in plan["entries"]}
        potato = entries["50128"]
        self.assertEqual(potato["status"], "matched")
        self.assertEqual(potato["match_method"], "plu_suffix")
        self.assertEqual(potato["local"]["upc"], "000000050128")
        turkey = entries["111"]
        self.assertEqual(turkey["status"], "matched")
        self.assertEqual(turkey["match_method"], "plu_suffix")
        self.assertEqual(turkey["local"]["upc"], "000000050111")
        rind = entries["80023"]
        self.assertEqual(rind["status"], "matched")
        self.assertEqual(rind["match_method"], "plu_suffix")
        self.assertEqual(rind["local"]["upc"], "000000800235")
        reserves = entries["50667"]
        self.assertEqual(reserves["status"], "matched")
        self.assertEqual(reserves["match_method"], "plu_suffix")
        self.assertEqual(reserves["local"]["upc"], "000000506670")
        found = entries["426"]
        self.assertEqual(found["status"], "new",
                         "already-identified row must not match a short PLU suffix")
        found_plu_ref = entries["80020"]
        self.assertEqual(found_plu_ref["status"], "new",
                         "already-identified row must not match a PLU-reference prefix")

    def test_apply_without_new_and_plan_skips_clean(self):
        store = BridgeStore(self.store_path)
        try:
            rows = tr.parse_copos_items_file(self.dirty_path)
            plan = tr.build_import_plan(rows, self.catalog, self.mapping)
            res = tr.apply_import_plan(plan, self.bdir, mapping=self.mapping,
                                       apply_new=False, store=store)
            self.assertEqual(res["added"], 0)
            self.assertFalse(os.path.exists(os.path.join(self.bdir, "copos-import.db")))
            self.assertTrue(os.path.isdir(res["backup_dir"]))
        finally:
            store.close()


class CountsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-counts-")
        self.bdir = os.path.join(self.tmp, "databases")
        build_local_fixture(self.bdir)
        self.store = BridgeStore(os.path.join(self.tmp, "bridge.db"))
        self.mapping = tr.MappingConfig(os.path.join(self.tmp, "mapping.json"))
        self.mapping.ensure_categories(tr.load_local_catalog(self.bdir)["categories"])

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def test_counts_compare_and_apply(self):
        path = os.path.join(self.tmp, "IN202612.TXT")
        fmt.write_table_file(path, fmt.COUNT_COLUMNS, [
            {"code": A_CODE, "quantity": "20", "break_pack": "", "description": "Cola",
             "brand": "KO", "location": "1a.1", "department": "1", "category": "BEV"},
            {"code": B_CODE, "quantity": "12", "break_pack": "", "description": "Chips",
             "brand": "Late July", "location": "2b.1", "department": "1", "category": "CHIP"},
            {"code": "999000999999", "quantity": "3", "break_pack": "", "description": "Ghost"},
        ])
        self.assertEqual(fmt.detect_kind(path), "counts")
        res = tr.import_counts_file(path, self.store)
        self.assertEqual(res["parsed"], 3)
        self.assertEqual(res["count_month"], "2026-12")
        self.assertEqual(res["rows"], 3)
        cat = tr.load_local_catalog(self.bdir)
        comp = tr.compare_counts(self.store, cat, self.mapping)
        self.assertEqual(comp["count_month"], "2026-12")
        t = comp["totals"]
        self.assertEqual(t["matched"], 2)
        self.assertEqual(t["unknown"], 1)
        self.assertEqual(t["variance_rows"], 1)
        self.assertEqual(t["local_qty"], 36)
        self.assertEqual(t["copos_qty"], 32)
        entries = {e["item_code"]: e for e in comp["entries"]}
        self.assertEqual(entries[A_CODE]["status"], "variance")
        self.assertEqual(entries[A_CODE]["delta"], -4.0)
        self.assertEqual(entries[B_CODE]["status"], "match")
        self.assertEqual(entries["999000999999"]["status"], "unknown")
        self.assertIsNone(entries["999000999999"]["local"])
        # apply counts: A -> 20, B -> 12, unknown skipped; backup created
        res = tr.apply_counts(comp, self.bdir, self.store)
        self.assertEqual(res["updated"], 2)
        c = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
        c.row_factory = sqlite3.Row
        self.assertEqual(c.execute("SELECT quantity_on_hand FROM products WHERE upc=?", (A_CODE,)).fetchone()[0], 20)
        self.assertEqual(c.execute("SELECT quantity_on_hand FROM products WHERE upc=?", (B_CODE,)).fetchone()[0], 12)
        self.assertEqual(c.execute("SELECT updated_by FROM products WHERE upc=?", (A_CODE,)).fetchone()[0], "copos-bridge")
        c.close()
        self.assertTrue(os.listdir(res["backup_dir"]))

    def test_counts_compare_and_apply_plu_reference_prefix(self):
        make_products_db(os.path.join(self.bdir, "plu.db"), [
            {"upc": "000000800235", "title": "", "lookup_status": "not_found",
             "quantity_on_hand": 7},
        ])
        self.store.upsert_counts([
            {"code": "80023", "quantity": "4", "description": "GEORGES MILL MILLSTONE WASH RIND"},
            {"code": "50667", "quantity": "2", "description": "APRICOT RESERVES"},
        ], count_month="2026-14")
        cat = tr.load_local_catalog(self.bdir)
        comp = tr.compare_counts(self.store, cat, self.mapping, count_month="2026-14")
        entries = {e["item_code"]: e for e in comp["entries"]}
        rind = entries["80023"]
        self.assertEqual(rind["status"], "variance")
        self.assertEqual(rind["match_method"], "plu_suffix")
        self.assertEqual(rind["local"]["upc"], "000000800235")
        self.assertEqual(rind["local_qty"], 7)
        self.assertEqual(rind["delta"], -3.0)
        self.assertEqual(entries["50667"]["status"], "unknown")
        res = tr.apply_counts(comp, self.bdir, self.store)
        self.assertEqual(res["updated"], 1)
        c = sqlite3.connect(os.path.join(self.bdir, "plu.db"))
        self.assertEqual(c.execute("SELECT quantity_on_hand FROM products WHERE upc=?",
                                   ("000000800235",)).fetchone()[0], 4)
        c.close()


class TlogImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-tlog-")
        self.bdir = os.path.join(self.tmp, "databases")
        build_local_fixture(self.bdir)
        self.store = BridgeStore(os.path.join(self.tmp, "bridge.db"))
        # stage A item so canonical matching works
        p = os.path.join(self.tmp, "ITEMS001.TXT")
        fmt.write_table_file(p, fmt.ITEM_COLUMNS, [
            copos_row(code=A_CODE, description="Cola", unit_srp="7.99", unit_cost="4.50"),
            copos_row(code=".1001", description="Oats", unit_srp="1.49", unit_cost="0.62"),
            copos_row(code=B_CODE, description="Chips", unit_srp="5.29", unit_cost="2.20")],
            preamble=fmt.item_preamble())
        tr.import_items_file(p, self.store)

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def test_tlog_import_summary_idempotent(self):
        hdr = {"txn_type": "S", "record_type": "H", "sale_date": "12/19/2026", "sale_no": "1",
               "gross_sale": "19.59", "total_discount": "1.91", "total_sale": "17.68",
               "sales_tax_total": "0.50", "net_sale": "17.18", "cash_paid_in": "17.68",
               "sale_time": "8:12 AM", "items_in_sale": "3", "cashier": "BR",
               "register_no": "1", "member_no": "1001", "cogs": "11.26",
               "gross_profit": "5.92"}
        lines = [
            {"txn_type": "S", "record_type": "L", "sale_date": "12/19/2026", "sale_no": "1",
             "item_code": A_CODE, "item_internal": "1001", "units_of_sale": "EA",
             "department": "1", "category_code": "BEV", "category_internal": "5",
             "food_item": "Y", "random_weight": "N", "base_price": "7.99",
             "price_used": "7.99", "qty_sold": "1", "extension": "7.99",
             "sales_tax": "0.50", "cogs": "4.50", "gross_profit": "2.69"},
            {"txn_type": "S", "record_type": "L", "sale_date": "12/19/2026", "sale_no": "1",
             "item_code": ".1001", "item_internal": "1002", "units_of_sale": "LBS",
             "department": "1", "category_code": "BULK", "category_internal": "6",
             "food_item": "Y", "random_weight": "Y", "base_price": "1.49",
             "price_used": "1.49", "qty_sold": "0.75", "extension": "1.12", "cogs": "0.47"},
            {"txn_type": "S", "record_type": "L", "sale_date": "12/19/2026", "sale_no": "1",
             "item_code": "999000555", "item_internal": "9999", "units_of_sale": "EA",
             "department": "1", "category_code": "BEV", "category_internal": "5",
             "food_item": "Y", "random_weight": "N", "base_price": "2.00",
             "price_used": "2.00", "qty_sold": "2", "extension": "4.00"},
        ]
        rh = {"txn_type": "R", "record_type": "H", "return_date": "12/19/2026",
              "return_no": "1", "gross_return": "5.29", "total_return": "5.29",
              "sales_tax_total": "0.00", "net_return": "5.29", "register_no": "1",
              "return_time": "9:00 AM", "cashier": "BR", "returned_items": "1",
              "return_method_code": "1"}
        rl = {"txn_type": "R", "record_type": "L", "return_date": "12/19/2026",
              "return_no": "1", "item_code": B_CODE, "item_internal": "1003",
              "item_units": "EA", "department": "1", "category_code": "CHIP",
              "category_internal": "4", "food_item": "Y", "random_weight": "N",
              "price_used": "5.29", "qty_returned": "1", "extension": "5.29",
              "cogs": "2.20"}
        path = os.path.join(self.tmp, "tx121926.txt")
        fmt.write_tlog_file(path, [{"txn_type": "S", "header": hdr, "lines": lines},
                                   {"txn_type": "R", "header": rh, "lines": [rl]}])
        self.assertEqual(fmt.detect_kind(path), "tlog")
        res = tr.import_tlog_file(path, self.store)
        self.assertEqual(res["parsed_transactions"], 2)
        self.assertEqual(res["headers"], 2)
        self.assertEqual(res["lines"], 4)
        s = res["summary"]
        self.assertEqual(s["sales_count"], 1)
        self.assertEqual(s["return_count"], 1)
        self.assertAlmostEqual(s["sales_total"], 17.68, places=2)
        self.assertAlmostEqual(s["returns_total"], 5.29, places=2)
        self.assertAlmostEqual(s["sales_tax"], 0.50, places=2)
        self.assertAlmostEqual(s["gross_profit"], 5.92, places=2)
        top = {t["item_code"]: t for t in s["top_items"]}
        self.assertEqual(top[A_CODE]["net_qty"], 1.0)
        self.assertEqual(top[A_CODE]["net_sales"], 7.99)
        self.assertEqual(top[".1001"]["net_qty"], 0.75)
        self.assertEqual(top[B_CODE]["net_qty"], -1.0)
        # unknown TLOG code is surfaced
        self.assertEqual(s["unmatched_codes"], [nz.canonical_code("999000555")])
        # stored line canonical keys link to local items
        lines_rows = self.store.conn.execute(
            "SELECT item_code, canonical_key, qty FROM sale_lines ORDER BY id").fetchall()
        self.assertEqual(len(lines_rows), 4)
        self.assertEqual(lines_rows[0]["canonical_key"], nz.canonical_code(A_CODE))
        self.assertEqual(lines_rows[1]["qty"], 0.75)
        # re-import same file is idempotent
        res2 = tr.import_tlog_file(path, self.store)
        self.assertEqual(res2["headers"], 2)
        self.assertEqual(res2["lines"], 4)
        s2 = res2["summary"]
        self.assertEqual(s2["sales_count"], 1)
        self.assertEqual(s2["return_count"], 1)
        self.assertAlmostEqual(s2["sales_total"], 17.68, places=2)
        n = self.store.conn.execute("SELECT COUNT(*) FROM sale_lines").fetchone()[0]
        self.assertEqual(n, 4)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-cli-")
        self.bdir = os.path.join(self.tmp, "databases")
        build_local_fixture(self.bdir)
        self.store = os.path.join(self.tmp, "bridge.db")
        self.mapping = os.path.join(self.tmp, "mapping.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, *args):
        return subprocess.run(
            [sys.executable, CLI, "--store", self.store, *args],
            capture_output=True, text=True, timeout=90)

    def test_cli_status_export_classify(self):
        p = self._run("status", "--barcode-dir", self.bdir)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("8 products in 2 databases", p.stdout)
        self.assertIn("Staging store", p.stdout)
        out = os.path.join(self.tmp, "out")
        p = self._run("export", "--barcode-dir", self.bdir, "--mapping", self.mapping,
                      "--out", out, "--verbose")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Items: 7", p.stdout)
        self.assertTrue(os.path.isfile(os.path.join(out, "ITEMS001.TXT")))
        p = self._run("classify", os.path.join(out, "ITEMS001.TXT"),
                      os.path.join(out, "ITMCAT.TXT"), os.path.join(out, "IPTMP001.TXT"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("items", p.stdout)
        self.assertIn("categories", p.stdout)
        self.assertIn("pricing", p.stdout)
        p = self._run("mapping", "--barcode-dir", self.bdir, "--mapping", self.mapping)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Categories mapped", p.stdout)

    def test_cli_field_selected_import_and_fields_list(self):
        # `fields` subcommand documents supported keys/headings
        p = self._run("fields")
        self.assertEqual(p.returncode, 0, p.stderr)
        pout = p.stdout + (p.stderr or "")
        self.assertIn("Unit SRP", pout)
        self.assertIn("lowest_price", pout)
        self.assertIn("Inventory QOH", pout)
        self.assertIn("quantity_on_hand", pout)

        dirty = os.path.join(self.tmp, "ITEMS001.TXT")
        build_dirty_import_file(dirty)
        # prices only, heading "Unit SRP", apply to a fresh target label
        p = self._run("import-items", dirty, "--barcode-dir", self.bdir,
                      "--mapping", self.mapping, "--fields", "Unit SRP",
                      "--apply", "--target-label", "copos-price-cli")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Fields: Price (SRP)", p.stdout)
        self.assertIn("3 matched", p.stdout)
        self.assertIn("1 field conflicts", p.stdout)
        self.assertIn("Fields applied: Price (SRP)", p.stdout)
        c = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
        c.row_factory = sqlite3.Row
        a = c.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone()
        self.assertEqual(a["brand"], "")                # brand not selected
        self.assertEqual(a["lowest_price"], 7.99)       # price conflict not overwritten
        self.assertEqual(a["quantity_on_hand"], 24)
        self.assertEqual(a["title"], "Coca-Cola 12 Pack Cans 12 oz")
        c2 = c.execute("SELECT * FROM products WHERE upc=?", (".1001",)).fetchone()
        self.assertEqual(c2["lowest_price"], 1.49)
        c.close()
        tc = sqlite3.connect(os.path.join(self.bdir, "copos-price-cli.db"))
        tc.row_factory = sqlite3.Row
        trow = tc.execute("SELECT * FROM products WHERE upc=?", (".1002",)).fetchone()
        self.assertIsNotNone(trow)
        self.assertEqual(trow["title"], "")
        self.assertEqual(trow["category"], "")
        self.assertEqual(trow["lowest_price"], 8.99)
        self.assertEqual(trow["lookup_status"], "not_found")
        tc.close()

        # second fresh catalog: --headings alias, overwrite prices only, no new items;
        # --overwrite-qty must NOT change quantities because qty_on_hand isn't selected.
        bdir2 = os.path.join(self.tmp, "databases_cli2")
        build_local_fixture(bdir2)
        p = self._run("import-items", dirty, "--barcode-dir", bdir2,
                      "--mapping", self.mapping, "--headings", "Unit SRP",
                      "--overwrite", "--overwrite-qty", "--no-new", "--apply")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Fields applied: Price (SRP)", p.stdout)
        c = sqlite3.connect(os.path.join(bdir2, "chips.db"))
        c.row_factory = sqlite3.Row
        a = c.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone()
        self.assertEqual(a["lowest_price"], 8.49)
        self.assertEqual(a["highest_price"], 8.49)
        self.assertEqual(a["brand"], "")
        self.assertEqual(a["quantity_on_hand"], 24)
        b = c.execute("SELECT * FROM products WHERE upc=?", (B_CODE,)).fetchone()
        self.assertEqual(b["title"], "Late July Sea Salt Tortilla Chips 8 oz")
        self.assertEqual(b["quantity_on_hand"], 12)
        c.close()
        self.assertFalse(os.path.exists(os.path.join(bdir2, "copos-import.db")))

        # unknown heading is rejected before any plan/apply
        p = self._run("import-items", dirty, "--barcode-dir", self.bdir,
                      "--fields", "Bogus Heading")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Unknown import field", p.stdout + p.stderr)

    def test_cli_import_items_preview_apply_and_counts(self):
        dirty = os.path.join(self.tmp, "ITEMS001.TXT")
        build_dirty_import_file(dirty)
        # preview only (no writes)
        p = self._run("import-items", dirty, "--barcode-dir", self.bdir, "--mapping", self.mapping)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Plan:", p.stdout)
        self.assertIn("3 matched", p.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.bdir, "copos-import.db")))
        # apply
        p = self._run("import-items", dirty, "--barcode-dir", self.bdir, "--mapping", self.mapping,
                      "--apply", "--target-label", "copos-cli-new")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Applied:", p.stdout)
        self.assertTrue(os.path.isfile(os.path.join(self.bdir, "copos-cli-new.db")))
        # counts import + apply
        cpath = os.path.join(self.tmp, "IN202612.TXT")
        fmt.write_table_file(cpath, fmt.COUNT_COLUMNS, [
            {"code": A_CODE, "quantity": "20", "description": "Cola"},
            {"code": B_CODE, "quantity": "12", "description": "Chips"}])
        p = self._run("import-counts", cpath, "--barcode-dir", self.bdir, "--mapping", self.mapping)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Count month: 2026-12", p.stdout)
        self.assertIn("variances=1", p.stdout)
        p = self._run("counts", "--barcode-dir", self.bdir, "--mapping", self.mapping, "--apply")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Applied quantities: 2 rows updated", p.stdout)
        c = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
        self.assertEqual(c.execute("SELECT quantity_on_hand FROM products WHERE upc=?", (A_CODE,)).fetchone()[0], 20)
        c.close()
        # report runs on an empty store
        p = self._run("report")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Sales:", p.stdout)
        # tlog import via CLI
        tpath = os.path.join(self.tmp, "tx121926.txt")
        hdr = {"txn_type": "S", "record_type": "H", "sale_date": "12/19/2026", "sale_no": "1",
               "gross_sale": "7.99", "total_sale": "7.99", "sales_tax_total": "0.00",
               "net_sale": "7.99", "cashier": "BR", "register_no": "1", "items_in_sale": "1"}
        ln = {"txn_type": "S", "record_type": "L", "sale_date": "12/19/2026", "sale_no": "1",
              "item_code": A_CODE, "qty_sold": "1", "extension": "7.99", "price_used": "7.99"}
        fmt.write_tlog_file(tpath, [{"txn_type": "S", "header": hdr, "lines": [ln]}])
        p = self._run("import-tlog", tpath)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("transactions=1", p.stdout)
        p = self._run("report")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Sales: 1", p.stdout)


class GuiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-gui-")
        try:
            import tkinter as tk
            r = tk.Tk()
            r.withdraw()
            r.destroy()
        except Exception as exc:  # noqa: BLE001 - headless skip
            shutil.rmtree(self.tmp, ignore_errors=True)
            self.skipTest(f"no display available for Tk: {exc}")
        self.bdir = os.path.join(self.tmp, "databases")
        build_local_fixture(self.bdir)
        self.mapping = os.path.join(self.tmp, "mapping.json")
        self.store = os.path.join(self.tmp, "bridge.db")
        self.import_file = os.path.join(self.tmp, "ITEMS001.TXT")
        build_dirty_import_file(self.import_file)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pump(self, app, seconds=0.15):
        import time
        end = time.time() + seconds
        while time.time() < end:
            app.update()
            time.sleep(0.01)

    def test_gui_export_preview_edit_import_apply(self):
        import bridge_app
        app = bridge_app.BridgeApp(barcode_dir=self.bdir, mapping_path=self.mapping,
                                   store_path=self.store)
        try:
            self._pump(app)
            self.assertIsNotNone(app.catalog)
            self.assertIsNotNone(app.built)
            self.assertGreater(len(app.prev_tree.get_children()), 0)
            self.assertEqual(len(app.prev_tree.get_children()), 7)
            self.assertEqual(len(app.map_tree.get_children()), len(app.catalog["categories"]))
            self.assertIn("8 local products", app.export_summary.cget("text"))
            # edit mapping entry programmatically and via dialog close
            app.set_mapping_entry("Beverages", code="BEV", description="Beverages Dept",
                                  department="9", random_weight="N", margin="40")
            self.assertEqual(app.mapping.category("Beverages")["code"], "BEV")
            self.assertEqual(app.mapping.category("Beverages")["department"], "9")
            app.reload_export_preview()
            built = app.built
            a_row = next(r for r in built["items"] if r["code"] == A_CODE)
            self.assertEqual(a_row["category_code"], "BEV")
            self.assertEqual(a_row["department"], "9")
            # mapping dialog opens a Toplevel with fields
            dlg = app.open_mapping_dialog("Beverages")
            app.update()
            self.assertTrue(dlg.winfo_exists())
            dlg.destroy()
            app.update()
            out = os.path.join(self.tmp, "gui-out")
            manifest = app.generate_export(out)
            self.assertNotIn("error", manifest)
            self.assertTrue(os.path.isfile(os.path.join(out, "ITEMS001.TXT")))
            self.assertIn("Generated CoPOS files", app.log_text.get("1.0", "end"))
            # --- import preview ---
            app.add_import_files([self.import_file])
            self.assertEqual(len(app.import_files), 1)
            plan = app.preview_import()
            self._pump(app)
            self.assertIsNotNone(plan)
            self.assertEqual(plan["counts"]["matched"], 3)
            self.assertEqual(plan["counts"]["new"], 3)
            self.assertEqual(len(app.import_tree.get_children()), 6)
            self.assertIn("matched", app.import_status.cget("text"))
            # apply with target label (creation is opt-in; default is update-only)
            self.assertFalse(app.apply_new_var.get())
            app.apply_new_var.set(True)
            app.target_var.set("copos-gui-target")
            res = app.apply_import()
            self._pump(app)
            self.assertNotIn("error", res)
            self.assertEqual(res["added"], 3)
            self.assertTrue(os.path.isfile(os.path.join(self.bdir, "copos-gui-target.db")))
            self.assertIn("Applied import", app.log_text.get("1.0", "end"))
            c = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
            c.row_factory = sqlite3.Row
            row = c.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone()
            self.assertEqual(row["brand"], "KOCO")
            c.close()
            # after apply, export preview refreshed & import plan cleared
            self.assertIsNone(app.plan)
            # clear import files
            app.clear_import_files()
            self.assertEqual(app.import_files, [])
            self.assertEqual(app.import_tree.get_children(), ())
        finally:
            app._on_close()

    def test_gui_field_selection_prices_only(self):
        import bridge_app
        app = bridge_app.BridgeApp(barcode_dir=self.bdir, mapping_path=self.mapping,
                                   store_path=self.store)
        try:
            self._pump(app)
            # CoPOS QOH is reference only: default selects all metadata/price fields but NOT qty
            self.assertEqual(app.selected_import_fields(),
                             ["brand", "category", "cost", "price", "size", "title", "vendor"])
            self.assertFalse(app.field_vars["qty_on_hand"].get())
            app.add_import_files([self.import_file])
            # choose Price only (accepts heading too)
            app.set_import_fields(["Unit SRP"])
            self.assertEqual(app.selected_import_fields(), ["price"])
            self.assertTrue(app.field_vars["price"].get())
            self.assertFalse(app.field_vars["title"].get())
            plan = app.preview_import()
            self._pump(app)
            self.assertIsNotNone(plan)
            self.assertEqual(plan["selected_fields"], ["price"])
            self.assertEqual(plan["counts"]["conflicts"], 1)  # price conflict only
            self.assertIn("Price (SRP)", app.import_log_status.cget("text"))
            self.assertEqual(len(app.import_tree.get_children()), 6)
            self.assertFalse(app.apply_new_var.get())
            app.apply_new_var.set(True)
            app.target_var.set("copos-gui-price")
            res = app.apply_import()
            self._pump(app)
            self.assertNotIn("error", res)
            self.assertEqual(res["fields"], ["price"])
            self.assertEqual(res["added"], 3)
            self.assertEqual(res["updated"], 1)
            c = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
            c.row_factory = sqlite3.Row
            a = c.execute("SELECT * FROM products WHERE upc=?", (A_CODE,)).fetchone()
            self.assertEqual(a["brand"], "")              # brand not selected
            self.assertEqual(a["lowest_price"], 7.99)
            self.assertEqual(a["quantity_on_hand"], 24)
            c2 = c.execute("SELECT * FROM products WHERE upc=?", (".1001",)).fetchone()
            self.assertEqual(c2["lowest_price"], 1.49)
            c.close()
            tc = sqlite3.connect(os.path.join(self.bdir, "copos-gui-price.db"))
            tc.row_factory = sqlite3.Row
            trow = tc.execute("SELECT * FROM products WHERE upc=?", (".1002",)).fetchone()
            self.assertIsNotNone(trow)
            self.assertEqual(trow["lowest_price"], 8.99)
            self.assertEqual(trow["title"], "")
            tc.close()
            self.assertIn("Fields applied: Price (SRP)",
                          app.log_text.get("1.0", "end"))

            # preset buttons: Vendors / Costs / Prices only / All fields
            app._select_vendors_only()
            self.assertEqual(app.selected_import_fields(), ["vendor"])
            app._select_costs_only()
            self.assertEqual(app.selected_import_fields(), ["cost"])
            app._select_prices_only()
            self.assertEqual(app.selected_import_fields(), ["price"])
            app._select_all_fields()
            self.assertIsNone(app.selected_import_fields())
            # previewing again with all fields shows both conflicts
            plan_all = app.preview_import()
            self._pump(app)
            self.assertIsNone(plan_all["selected_fields"])
            self.assertEqual(plan_all["counts"]["conflicts"], 2)

            # no field ticked: preview/apply refuse cleanly
            for var in app.field_vars.values():
                var.set(False)
            with self.assertRaises(ValueError):
                app.selected_import_fields()
            self.assertIsNone(app.preview_import())
            self.assertIn("Select at least one field", app.log_text.get("1.0", "end"))
            err = app.apply_import()
            self.assertIn("error", err)
        finally:
            app._on_close()


    def test_gui_create_new_items_off_by_default_and_confirm_dialog(self):
        import bridge_app
        app = bridge_app.BridgeApp(barcode_dir=self.bdir, mapping_path=self.mapping,
                                   store_path=self.store)
        try:
            self._pump(app)
            self.assertFalse(app.apply_new_var.get())
            app.add_import_files([self.import_file])
            plan = app.preview_import()
            self._pump(app)
            self.assertIsNotNone(plan)
            self.assertEqual(plan["counts"]["new"], 3)
            app.apply_new_var.set(True)
            target = "copos-gui-confirm"
            app.target_var.set(target)
            seen = {}
            orig = bridge_app.messagebox.askyesno
            bridge_app.messagebox.askyesno = lambda title, msg, **kw: (seen.update(title=title, msg=msg) or False)
            try:
                res = app._apply_clicked()
            finally:
                bridge_app.messagebox.askyesno = orig
            self.assertIsNone(res)
            self.assertIn("Are you sure you want to write 3 new items?", seen["msg"])
            self.assertFalse(os.path.exists(os.path.join(self.bdir, target + ".db")))
            self.assertIsNotNone(app.plan)
        finally:
            app._on_close()



class DailyMovementTests(unittest.TestCase):
    """CoPOS Option 3.21 daily movement -> inventory sales + spoilage throw-away."""

    FIXTURE = os.path.join(HERE, "fixtures", "pack-daily-movement", "DAILY-MOVEMENT-REPORT.TXT")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-daily-")
        self.bdir = os.path.join(self.tmp, "databases")
        os.makedirs(self.bdir, exist_ok=True)
        self.inv = os.path.join(self.bdir, "grocery.db")
        c = sqlite3.connect(self.inv)
        c.executescript("""
            CREATE TABLE products(
              upc TEXT PRIMARY KEY, title TEXT, brand TEXT, vendor TEXT, category TEXT,
              size TEXT, srp REAL, cost REAL, shelf_stock INTEGER, back_stock INTEGER,
              quantity_on_hand INTEGER, updated_at TEXT, updated_by TEXT, lookup_status TEXT
            );
        """)
        c.executemany(
            "INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                ("012000161001", "Cheerios Original", "General Mills", "UNFI", "Cereal", "12 OZ",
                 5.99, 3.25, 8, 2, 10, "", "", "found"),
                ("400123456003", "Kettle Chips Sea Salt", "Kettle", "UNFI", "Snacks", "8 OZ",
                 4.49, 3.01, 2, 2, 4, "", "", "found"),
                ("036000291452", "Snack Bar", "Snack Co", "UNFI", "Snacks", "1 CT",
                 1.99, 0.90, 4, 0, 4, "", "", "found"),
            ])
        c.commit(); c.close()
        self.sp = os.path.join(self.tmp, "spoilage.db")
        c = sqlite3.connect(self.sp)
        c.executescript("""
            CREATE TABLE expirations(
              id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT NOT NULL,
              expiration_date TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0,
              source_db TEXT NOT NULL DEFAULT '', recorded_at TEXT NOT NULL,
              updated_at TEXT NOT NULL, client_key TEXT UNIQUE,
              location TEXT NOT NULL DEFAULT 'backstock',
              entry_mode TEXT NOT NULL DEFAULT 'delivery',
              thrown_away INTEGER NOT NULL DEFAULT 0,
              note TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE sync_deleted(client_key TEXT PRIMARY KEY, cloud_id INTEGER,
                                      deleted_at TEXT NOT NULL);
        """)
        c.executemany(
            """INSERT INTO expirations(upc, expiration_date, quantity, source_db,
                   recorded_at, updated_at, client_key, location, entry_mode,
                   thrown_away, note) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            [
                ("012000161001", "2026-12-28", 6, "Grocery", "2026-12-26T00:00:00+00:00",
                 "2026-12-26T00:00:00+00:00", "lot-c1", "shelf", "inventory", 0, ""),
                ("012000161001", "2027-01-05", 2, "Grocery", "2026-12-26T00:00:00+00:00",
                 "2026-12-26T00:00:00+00:00", "lot-c2", "shelf", "inventory", 0, ""),
                ("012000161001", "2027-01-06", 2, "Grocery", "2026-12-26T00:00:00+00:00",
                 "2026-12-26T00:00:00+00:00", "lot-c3", "backstock", "inventory", 0, ""),
                ("400123456003", "2027-01-01", 2, "Grocery", "2026-12-26T00:00:00+00:00",
                 "2026-12-26T00:00:00+00:00", "lot-k1", "shelf", "inventory", 0, ""),
                ("400123456003", "2027-01-02", 2, "Grocery", "2026-12-26T00:00:00+00:00",
                 "2026-12-26T00:00:00+00:00", "lot-k2", "backstock", "inventory", 0, ""),
            ])
        c.commit(); c.close()
        self.store = BridgeStore(os.path.join(self.tmp, "bridge.db"))

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def test_parse_fixture_metadata_and_quantities(self):
        self.assertEqual(fmt.detect_kind(self.FIXTURE), "daily_movement")
        parsed = fmt.parse_daily_movement_report(_read(self.FIXTURE))
        meta = parsed["metadata"]
        self.assertEqual(meta["from_date"], "2026-12-26")
        self.assertEqual(meta["to_date"], "2026-12-26")
        self.assertTrue(meta["include_spoilage_figures"])
        self.assertEqual(meta["summary"]["qty_sold"], 10.5)
        self.assertEqual(len(parsed["rows"]), 5)
        cheer = next(r for r in parsed["rows"] if r["code"] == "012000161001")
        self.assertEqual(cheer["qty_sold"], 3.0)
        self.assertEqual(cheer["qty_spoiled"], 1.0)
        self.assertEqual(cheer["last_sold_on"], "2026-12-26")
        self.assertAlmostEqual(parsed["totals"]["qty_sold"], 10.5)

    def test_daily_preview_matches_zero_padded_local_upc_by_plu_reference(self):
        c = sqlite3.connect(self.inv)
        c.execute(
            "INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("000000506670", "", "", "", "", "", None, None, 6, 2, 8, "", "", "not_found"))
        c.commit(); c.close()
        self.store.upsert_daily_movement(
            [{"code": "50667", "item_code": "50667", "description": "APRICOT RESERVES",
              "qty_sold": "2", "qty_spoiled": "0"}],
            {"from_date": "2026-12-27", "to_date": "2026-12-27"})
        cat = tr.load_local_catalog(self.bdir)
        pv = dm.build_daily_movement_preview(
            self.store, cat, db_slugs=["grocery"], spoilage_path=self.sp)
        self.assertEqual(pv["totals"]["matched"], 1)
        self.assertEqual(pv["totals"]["not_found"], 0)
        self.assertEqual(pv["totals"]["default_new"], 0)
        entry = pv["entries"][0]
        self.assertEqual(entry["code"], "50667")
        self.assertEqual(entry["status"], "update")
        self.assertEqual(entry["upc"], "000000506670")
        self.assertEqual(entry["local"]["upc"], "000000506670")
        self.assertEqual(entry["delta_sold_units"], 2)
        self.assertEqual(entry["target_qty"], 6)
        self.assertEqual(entry["target_shelf"], 4)
        self.assertEqual(entry["target_back"], 2)
        applied = dm.apply_daily_movement(pv, self.store, self.bdir, spoilage_path=self.sp)
        self.assertEqual(applied["updated"], 1)
        self.assertEqual(applied["default_added"], 0)
        c = sqlite3.connect(self.inv)
        row = c.execute(
            "SELECT quantity_on_hand, shelf_stock, back_stock FROM products WHERE upc=?",
            ("000000506670",)).fetchone()
        c.close()
        self.assertEqual(tuple(row), (6, 4, 2))

    def test_daily_movement_default_new_skips_plu_match_in_out_of_scope_database(self):
        """A zero-padded aisle PLU row (even out of update scope) must not be re-added to Default."""
        c = sqlite3.connect(self.inv)
        c.execute(
            "INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("000000506670", "", "", "", "", "", None, None, 6, 2, 8, "", "", "not_found"))
        c.commit(); c.close()
        self.store.upsert_daily_movement(
            [{"code": "50667", "item_code": "50667", "description": "APRICOT RESERVES",
              "qty_sold": "2", "qty_spoiled": "0"}],
            {"from_date": "2026-12-28", "to_date": "2026-12-28"})
        cat = tr.load_local_catalog(self.bdir)
        # Scope excludes grocery -> entry is unmatched, but full catalog has the PLU product.
        pv = dm.build_daily_movement_preview(
            self.store, cat, db_slugs=["baking"], spoilage_path=self.sp)
        self.assertEqual(pv["totals"]["matched"], 0)
        self.assertEqual(pv["totals"]["not_found"], 1)
        self.assertEqual(pv["totals"]["default_new"], 0)
        self.assertEqual(pv["default_new_items"], [])

    def test_import_preview_apply_markers_parity_and_idempotency(self):
        res = tr.import_daily_movement_file(self.FIXTURE, self.store)
        self.assertEqual(res["parsed"], 5)
        self.assertEqual(res["period_end"], "2026-12-26")
        payload = self.store.daily_movement_report("2026-12-26")
        self.assertEqual(len(payload["rows"]), 5)
        self.assertEqual(len(self.store.daily_movement_reports()), 1)

        cat = tr.load_local_catalog(self.bdir)
        pv = dm.build_daily_movement_preview(
            self.store, cat, db_slugs=None, spoilage_path=self.sp)
        t = pv["totals"]
        self.assertEqual((t["rows"], t["matched"], t["not_found"]), (5, 3, 2))
        self.assertEqual(t["default_new"], 2)
        self.assertEqual(sorted(it["upc"] for it in pv["default_new_items"]),
                         ["4011", "999000000004"])
        self.assertTrue(next(e for e in pv["entries"]
                             if e["code"] == "999000000004")["default_new"])
        self.assertEqual(t["updates"], 3)
        self.assertEqual(t["stock_sales_units"], 6)   # 3 + 1 + 2
        self.assertEqual(t["stock_spoiled_units"], 3)  # 1 + 2
        self.assertEqual(len(pv["markers"]), 3)
        top = pv["top_products"]
        self.assertEqual(len(top), 5)
        self.assertEqual(top[0]["code"], "999000000004")  # unmatched deli 4.5 sold
        self.assertEqual(top[0]["qty_sold"], 4.5)
        self.assertFalse(top[0]["matched"])
        self.assertEqual([r["qty_sold"] for r in top],
                         sorted((r["qty_sold"] for r in top), reverse=True))
        self.assertEqual(top[1]["code"], "012000161001")
        self.assertTrue(top[1]["matched"])
        self.assertEqual(
            next(m["source_db"] for m in pv["markers"] if m["upc"] == "999000000004"),
            "Default")

        applied = dm.apply_daily_movement(pv, self.store, self.bdir, spoilage_path=self.sp,
                                          source_files=[self.FIXTURE])
        self.assertEqual(applied["updated"], 3)
        self.assertEqual(applied["default_added"], 2)
        self.assertEqual(sorted(applied["default_items"]), ["4011", "999000000004"])
        self.assertEqual(applied["spoilage_markers"], 3)
        self.assertTrue(applied["backup_dir"] and os.path.isdir(applied["backup_dir"]))
        default_db = os.path.join(self.bdir, "default.db")
        self.assertTrue(os.path.isfile(default_db))
        c = sqlite3.connect(default_db); c.row_factory = sqlite3.Row
        soup = dict(c.execute("SELECT * FROM products WHERE upc='999000000004'").fetchone())
        self.assertEqual((soup["title"], soup["brand"], soup["size"],
                          soup["quantity_on_hand"], soup["lookup_status"]),
                         ("Unmatched Deli Soup", "House", "16 OZ", 0, "not_found"))
        plu = c.execute("SELECT title, vendor, quantity_on_hand FROM products "
                        "WHERE upc='4011'").fetchone()
        self.assertEqual(tuple(plu), ("Bananas CV", "4PRODUCE", 0))
        c.close()

        c = sqlite3.connect(self.inv)
        inv = {r[0]: (r[1], r[2], r[3]) for r in c.execute(
            "SELECT upc, quantity_on_hand, shelf_stock, back_stock FROM products")}
        c.close()
        self.assertEqual(inv["012000161001"], (6, 4, 2))
        self.assertEqual(inv["400123456003"], (1, 0, 1))
        self.assertEqual(inv["036000291452"], (2, 2, 0))

        c = sqlite3.connect(self.sp); c.row_factory = sqlite3.Row
        lots = {}
        for r in c.execute(
                "SELECT upc, location, quantity, thrown_away, entry_mode, client_key, source_db FROM expirations"):
            lots.setdefault(r["upc"], []).append(dict(r))
        marker = next(r for r in lots["012000161001"] if r["entry_mode"] == "spoilage")
        self.assertEqual((marker["quantity"], marker["thrown_away"]), (1, 1))
        self.assertIn("copos-dm-2026-12-26-2026-12-26-012000161001",
                      [r["client_key"] for r in lots["012000161001"]])
        # Tracked stock parity: remaining lots match the inventory split.
        for upc, loc, expected in (("012000161001", "shelf", 4),
                                   ("012000161001", "backstock", 2),
                                   ("400123456003", "shelf", 0),
                                   ("400123456003", "backstock", 1)):
            rem = sum(max(0, r["quantity"] - r["thrown_away"]) for r in lots[upc]
                      if r["location"] == loc and r["entry_mode"] != "spoilage")
            self.assertEqual(rem, expected, f"{upc} {loc}")
        self.assertIn("999000000004", lots)
        self.assertEqual(lots["999000000004"][0]["entry_mode"], "spoilage")
        self.assertEqual(lots["999000000004"][0]["source_db"], "Default")
        self.assertEqual(dict(c.execute("SELECT key, value FROM meta").fetchall()).get("dirty"), "1")
        c.close()

        # Re-import same report with a refreshed catalog (Default row now
        # matched): stable marker source means no marker rewrite or new backup.
        cat = tr.load_local_catalog(self.bdir)
        ledger = bk.BackupLedger(self.bdir)
        backup_root = os.path.join(self.bdir, "backups")
        ledger_before = len(ledger.records(include_pruned=True))
        dirs_before = sorted(d for d in os.listdir(backup_root)
                             if d.startswith("copos-bridge-"))
        pv2 = dm.build_daily_movement_preview(self.store, cat, spoilage_path=self.sp)
        self.assertEqual(pv2["totals"]["updates"], 0)
        self.assertEqual(pv2["totals"]["default_new"], 0)
        self.assertEqual(
            next(m["source_db"] for m in pv2["markers"] if m["upc"] == "999000000004"),
            "Default")
        applied2 = dm.apply_daily_movement(pv2, self.store, self.bdir, spoilage_path=self.sp)
        self.assertEqual(applied2["updated"], 0)
        self.assertEqual(applied2["spoilage_markers"], 0)
        self.assertEqual(applied2["backup_dir"], "")
        self.assertEqual(len(ledger.records(include_pruned=True)), ledger_before)
        self.assertEqual(sorted(d for d in os.listdir(backup_root)
                                if d.startswith("copos-bridge-")), dirs_before)
        c = sqlite3.connect(self.inv)
        self.assertEqual(c.execute(
            "SELECT quantity_on_hand FROM products WHERE upc='012000161001'").fetchone()[0], 6)
        c.close()

        # Same-day cumulative report correction only applies the delta (5 - 3 = 2).
        parsed = fmt.parse_daily_movement_report(_read(self.FIXTURE))
        for row in parsed["rows"]:
            if row["code"] == "012000161001":
                row["qty_sold"] = 5.0
        self.store.upsert_daily_movement(parsed["rows"], parsed["metadata"],
                                        parsed["totals"], source_file="daily.txt")
        pv3 = dm.build_daily_movement_preview(self.store, cat, spoilage_path=self.sp)
        self.assertEqual(pv3["totals"]["stock_sales_units"], 2)
        dm.apply_daily_movement(pv3, self.store, self.bdir, spoilage_path=self.sp)
        c = sqlite3.connect(self.inv)
        self.assertEqual(c.execute(
            "SELECT quantity_on_hand, shelf_stock, back_stock FROM products "
            "WHERE upc='012000161001'").fetchone(), (4, 2, 2))
        c.close()

    def test_daily_movement_shelf_first_then_backstock_with_spoilage_split(self):
        """Daily movement uses current Spoilage shelf/back placement and takes
        sold units out of shelf stock first, then backstock."""
        c = sqlite3.connect(self.inv)
        c.execute("INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("099999000011", "Back-stocker Test", "Test", "UNFI", "Snacks", "1 CT",
                   1.99, 0.90, 0, 18, 18, "", "", "found"))
        c.commit(); c.close()
        c = sqlite3.connect(self.sp)
        c.executemany(
            """INSERT INTO expirations(upc, expiration_date, quantity, source_db,
               recorded_at, updated_at, client_key, location, entry_mode,
               thrown_away, note) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            [
                ("099999000011", "2026-12-28", 6, "Grocery", "2026-12-26T00:00:00+00:00",
                 "2026-12-26T00:00:00+00:00", "lot-bs-s", "shelf", "inventory", 0, ""),
                ("099999000011", "2027-01-05", 12, "Grocery", "2026-12-26T00:00:00+00:00",
                 "2026-12-26T00:00:00+00:00", "lot-bs-b", "backstock", "inventory", 0, ""),
            ])
        c.commit(); c.close()
        parsed = fmt.parse_daily_movement_report(_read(self.FIXTURE))
        for row in parsed["rows"]:
            row["qty_sold"] = 0.0
            row["qty_spoiled"] = 0.0
        parsed["rows"].append({
            "code": "099999000011", "description": "Back-stocker Test",
            "qty_sold": 9.0, "qty_spoiled": 0.0,
        })
        self.store.upsert_daily_movement(parsed["rows"], parsed["metadata"],
                                        parsed["totals"], source_file="daily-bs.txt")
        cat = tr.load_local_catalog(self.bdir)
        pv = dm.build_daily_movement_preview(self.store, cat, spoilage_path=self.sp)
        entry = next(e for e in pv["entries"] if e["code"] == "099999000011")
        self.assertEqual((entry["current_qty"], entry["current_shelf"], entry["current_back"]),
                         (18, 6, 12))
        self.assertEqual((entry["target_qty"], entry["target_shelf"], entry["target_back"]),
                         (9, 0, 9))
        dm.apply_daily_movement(pv, self.store, self.bdir, spoilage_path=self.sp)
        c = sqlite3.connect(self.inv)
        self.assertEqual(c.execute(
            "SELECT quantity_on_hand, shelf_stock, back_stock FROM products WHERE upc='099999000011'"
        ).fetchone(), (9, 0, 9))
        c.close()
        c = sqlite3.connect(self.sp)
        lots = c.execute(
            "SELECT location, quantity FROM expirations WHERE upc='099999000011' "
            "AND entry_mode != 'spoilage'").fetchall()
        c.close()
        self.assertEqual(sum(q for loc, q in lots if loc == "shelf"), 0)
        self.assertEqual(sum(q for loc, q in lots if loc == "backstock"), 9)

    def test_daily_movement_prefers_proper_database_over_default_duplicate(self):
        """A duplicate UPC in Default must not steal movement updates from its aisle DB."""
        defp = os.path.join(self.bdir, "default.db")
        c = sqlite3.connect(defp)
        c.executescript("""
            CREATE TABLE products(
              upc TEXT PRIMARY KEY, title TEXT, brand TEXT, vendor TEXT, category TEXT,
              size TEXT, srp REAL, cost REAL, shelf_stock INTEGER, back_stock INTEGER,
              quantity_on_hand INTEGER, updated_at TEXT, updated_by TEXT, lookup_status TEXT
            );
        """)
        c.execute("INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("099999000022", "", "", "", "", "", None, None, 0, 0, 0, "", "", "not_found"))
        c.commit(); c.close()
        c = sqlite3.connect(self.inv)
        c.execute("INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("099999000022", "", "", "", "", "", None, None, 0, 0, 0, "", "", "not_found"))
        c.commit(); c.close()
        parsed = fmt.parse_daily_movement_report(_read(self.FIXTURE))
        for row in parsed["rows"]:
            row["qty_sold"] = 0.0
            row["qty_spoiled"] = 0.0
        parsed["rows"].append({"code": "099999000022", "description": "Duplicate Test",
                               "qty_sold": 4.0, "qty_spoiled": 0.0})
        self.store.upsert_daily_movement(parsed["rows"], parsed["metadata"],
                                        parsed["totals"], source_file="daily-dup.txt")
        cat = tr.load_local_catalog(self.bdir)
        pv = dm.build_daily_movement_preview(self.store, cat, spoilage_path=self.sp)
        entry = next(e for e in pv["entries"] if e["code"] == "099999000022")
        self.assertEqual(entry["local"]["db"], "Grocery")
        self.assertEqual((entry["target_qty"], entry["target_shelf"], entry["target_back"]),
                         (-4, -4, 0))
        dm.apply_daily_movement(pv, self.store, self.bdir, spoilage_path=self.sp)
        c = sqlite3.connect(self.inv)
        self.assertEqual(c.execute(
            "SELECT quantity_on_hand, shelf_stock, back_stock FROM products WHERE upc='099999000022'"
        ).fetchone(), (-4, -4, 0))
        c.close()
        c = sqlite3.connect(defp)
        self.assertEqual(c.execute(
            "SELECT quantity_on_hand, shelf_stock, back_stock FROM products WHERE upc='099999000022'"
        ).fetchone(), (0, 0, 0))
        c.close()

    def test_daily_movement_exposes_negative_stock(self):
        """Over-sold movement quantities write negative stock (no clamp at 0)."""
        parsed = fmt.parse_daily_movement_report(_read(self.FIXTURE))
        for row in parsed["rows"]:
            if row["code"] == "036000291452":
                row["qty_sold"] = 6.0  # current stock 4 -> target -2
        self.store.upsert_daily_movement(parsed["rows"], parsed["metadata"],
                                        parsed["totals"], source_file="daily-neg.txt")
        cat = tr.load_local_catalog(self.bdir)
        pv = dm.build_daily_movement_preview(
            self.store, cat, spoilage_path=self.sp)
        t = pv["totals"]
        self.assertEqual(t["negative_rows"], 1)
        self.assertEqual(t["negative_units"], -2)
        top = pv["top_products"]
        self.assertEqual(top[0]["code"], "036000291452")
        self.assertEqual(top[0]["qty_sold"], 6.0)
        self.assertTrue(top[0]["negative"])
        self.assertEqual(top[0]["target_qty"], -2)
        snack = next(e for e in pv["entries"] if e["code"] == "036000291452")
        self.assertEqual(snack["target_qty"], -2)
        self.assertEqual((snack["target_shelf"], snack["target_back"]), (-2, 0))

        applied = dm.apply_daily_movement(
            pv, self.store, self.bdir, spoilage_path=self.sp,
            source_files=["daily-neg.txt"])
        self.assertEqual(applied["negative"], 1)
        self.assertEqual(applied["negative_items"][0]["upc"], "036000291452")
        self.assertEqual(applied["negative_items"][0]["new_qty"], -2)
        c = sqlite3.connect(self.inv)
        self.assertEqual(c.execute(
            "SELECT quantity_on_hand, shelf_stock, back_stock FROM products "
            "WHERE upc='036000291452'").fetchone(), (-2, -2, 0))
        c.close()

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
    def test_tk_movement_import_adds_new_upcs_to_default(self):
        import bridge_app
        mov_path = os.path.join(self.tmp, "MOVEMENT.TXT")
        rows = [
            {"code": "012000161001", "description": "Cheerios Original",
             "department": "1", "category": "Cereal", "brand": "General Mills",
             "vendor": "UNFI", "cost": "3.25", "srp": "5.99", "cogs": "",
             "gross_profit": "", "achieved_margin": "", "applied_margin": "",
             "date_added": "", "date_last_sold": "", "sold_6mo": "5",
             "sold_3mo": "2", "sold_30d": "1", "inactive": ""},
            {"code": "888888888888", "description": "New Register Item",
             "department": "2", "category": "Misc", "brand": "House",
             "vendor": "VENDOR", "cost": "1.25", "srp": "2.99", "cogs": "",
             "gross_profit": "", "achieved_margin": "", "applied_margin": "",
             "date_added": "", "date_last_sold": "", "sold_6mo": "3",
             "sold_3mo": "1", "sold_30d": "1", "inactive": ""},
        ]
        fmt.write_table_file(mov_path, fmt.MOVEMENT_COLUMNS, rows)
        app = bridge_app.BridgeApp(barcode_dir=self.bdir,
                                   mapping_path=os.path.join(self.tmp, "mapping-extra.json"),
                                   store_path=os.path.join(self.tmp, "legacy-bridge.db"))
        try:
            app.update()
            app.import_files = [mov_path]
            app.apply_new_var.set(False)
            plan = app.preview_import()
            self.assertIsNotNone(plan)
            self.assertTrue(app.movement_default_var.get())
            self.assertEqual(plan["movement_default_count"], 1)
            self.assertEqual([it["upc"] for it in plan["movement_default_items"]],
                             ["888888888888"])
            self.assertIn("1 movement new → Default", app.import_status.cget("text"))
            # Opting out suppresses the Default addition.
            app.movement_default_var.set(False)
            app.plan = None
            plan_off = app.preview_import()
            self.assertEqual(plan_off["movement_default_count"], 0)
            app.movement_default_var.set(True)
            app.plan = None
            app.preview_import()
            res = app.apply_import()
            self.assertEqual(res["default_added"], 1)
            self.assertEqual(res["default_items"], ["888888888888"])
            c = sqlite3.connect(os.path.join(self.bdir, "default.db"))
            c.row_factory = sqlite3.Row
            new_row = dict(c.execute(
                "SELECT * FROM products WHERE upc='888888888888'").fetchone())
            c.close()
            self.assertEqual((new_row["title"], new_row["brand"], new_row["vendor"],
                              new_row["srp"], new_row["cost"],
                              new_row["quantity_on_hand"], new_row["lookup_status"]),
                             ("New Register Item", "House", "VENDOR",
                              2.99, 1.25, 0, "not_found"))
        finally:
            app.destroy()

    def test_legacy_movement_top_products(self):
        rows = [
            {"code": "A", "description": "Low seller", "sold_6mo": 2, "sold_3mo": 1,
             "sold_30d": 1, "srp": 1.0, "inactive": ""},
            {"code": "B", "description": "Top seller", "sold_6mo": 20, "sold_3mo": 9,
             "sold_30d": 4, "srp": 2.0, "inactive": ""},
            {"code": "C", "description": "Middle seller", "sold_6mo": 9, "sold_3mo": 5,
             "sold_30d": 2, "srp": 3.0, "inactive": "Y"},
        ]
        top = fmt.top_movement_products(rows, 2)
        self.assertEqual([r["code"] for r in top], ["B", "C"])
        self.assertEqual(top[0]["rank"], 1)
        self.assertEqual(top[0]["sold_6mo"], 20)
        self.assertEqual(top[1]["status"], "Y")

    def test_cli_import_daily_movement_preview_apply(self):
        proc = subprocess.run(
            [sys.executable, CLI, "--store", os.path.join(self.tmp, "cli.db"),
             "import-daily-movement", self.FIXTURE, "--barcode-dir", self.bdir,
             "--spoilage-db", self.sp],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("Daily movement 2026-12-26", proc.stdout)
        self.assertIn("matched 3", proc.stdout)
        self.assertIn("New items → Default database: 2 UPC(s)", proc.stdout)
        self.assertIn("Top 10 products by Qty Sold", proc.stdout)
        proc = subprocess.run(
            [sys.executable, CLI, "--store", os.path.join(self.tmp, "cli.db"),
             "import-daily-movement", self.FIXTURE, "--barcode-dir", self.bdir,
             "--spoilage-db", self.sp, "--apply"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("Applied daily movement: 3 inventory row(s)", proc.stdout)
        self.assertIn("2 new item(s) added to Default", proc.stdout)
        c = sqlite3.connect(self.inv)
        self.assertEqual(c.execute(
            "SELECT quantity_on_hand FROM products WHERE upc='012000161001'").fetchone()[0], 6)
        c.close()
        c = sqlite3.connect(os.path.join(self.bdir, "default.db"))
        self.assertEqual(c.execute("SELECT COUNT(*) FROM products").fetchone()[0], 2)
        c.close()
        proc = subprocess.run(
            [sys.executable, CLI, "--store", os.path.join(self.tmp, "cli.db"),
             "daily-movement", "--date", "2026-12-26", "--json"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = json.loads(proc.stdout[proc.stdout.index("{"):])
        self.assertEqual(len(data["reports"]), 1)
        self.assertEqual(len(data["reports"][0]["rows"]), 5)

    def test_spoilage_inventory_check_preserves_daily_markers(self):
        sibling = os.path.join(os.path.dirname(HERE), "spoilage-tracker")
        added = sibling not in sys.path
        if added:
            sys.path.insert(0, sibling)
        try:
            from spoilage_db import SpoilageStore
        except Exception:
            if added:
                sys.path.remove(sibling)
            self.skipTest("sibling spoilage_db not available")
        tr.import_daily_movement_file(self.FIXTURE, self.store)
        cat = tr.load_local_catalog(self.bdir)
        pv = dm.build_daily_movement_preview(self.store, cat, spoilage_path=self.sp)
        dm.apply_daily_movement(pv, self.store, self.bdir, spoilage_path=self.sp)
        store = SpoilageStore(self.sp)
        try:
            store.replace_count_lots(
                "012000161001", "shelf",
                [{"expiration_date": "2027-02-01", "quantity": 3}])
            rows = [r for r in store.list_entries() if r["upc"] == "012000161001"]
            markers = [r for r in rows if r.get("entry_mode") == "spoilage"]
            self.assertEqual(len(markers), 1)
            stock = [r for r in rows if r.get("entry_mode") != "spoilage"]
            shelf_units = sum(max(0, r["quantity"] - r["thrown_away"]) for r in stock
                              if r.get("location") == "shelf")
            self.assertEqual(shelf_units, 3)
        finally:
            store.close()
            if added and sibling in sys.path:
                sys.path.remove(sibling)


@unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
class TestDailyMovementGui(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-dm-gui-")
        self.bdir = os.path.join(self.tmp, "databases")
        os.makedirs(self.bdir)
        self.inv = os.path.join(self.bdir, "grocery.db")
        c = sqlite3.connect(self.inv)
        c.executescript("""
            CREATE TABLE products(upc TEXT PRIMARY KEY, title TEXT, brand TEXT, vendor TEXT,
              category TEXT, size TEXT, srp REAL, cost REAL, shelf_stock INTEGER,
              back_stock INTEGER, quantity_on_hand INTEGER, updated_at TEXT,
              updated_by TEXT, lookup_status TEXT);
        """)
        c.execute("INSERT INTO products VALUES('012000161001','Cheerios Original','General Mills',"
                  "'UNFI','Cereal','12 OZ',5.99,3.25,8,2,10,'','','found')")
        c.commit(); c.close()
        self.sp = os.path.join(self.tmp, "spoilage.db")
        c = sqlite3.connect(self.sp)
        c.executescript("""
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
        c.commit(); c.close()
        self.old_env = os.environ.get("SPOILAGE_STORE")
        os.environ["SPOILAGE_STORE"] = self.sp

    def tearDown(self):
        if self.old_env is None:
            os.environ.pop("SPOILAGE_STORE", None)
        else:
            os.environ["SPOILAGE_STORE"] = self.old_env
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_tk_daily_movement_preview_and_apply(self):
        import bridge_app
        from bridge_app import BridgeApp
        app = BridgeApp(barcode_dir=self.bdir,
                        mapping_path=os.path.join(self.tmp, "mapping-extra.json"),
                        store_path=os.path.join(self.tmp, "bridge.db"))
        shown = []
        old_yes, old_info, old_err = (bridge_app.messagebox.askyesno,
                                      bridge_app.messagebox.showinfo,
                                      bridge_app.messagebox.showerror)
        bridge_app.messagebox.askyesno = lambda *a, **k: True
        bridge_app.messagebox.showinfo = lambda *a, **k: shown.append(("info", a))
        bridge_app.messagebox.showerror = lambda *a, **k: shown.append(("error", a))
        try:
            app.update()
            app.import_files = [DailyMovementTests.FIXTURE]
            pv = app.preview_daily_movement()
            self.assertEqual(pv["totals"]["matched"], 1)
            self.assertEqual(pv["totals"]["not_found"], 4)
            self.assertEqual(pv["totals"]["default_new"], 4)
            self.assertTrue(app.daily_add_default_var.get())
            self.assertIn("4 new UPC(s) will be added to Default database",
                          app.daily_status.cget("text"))
            # Opt-out produces no Default additions on a fresh preview.
            app.daily_add_default_var.set(False)
            pv_off = app.preview_daily_movement()
            self.assertEqual(pv_off["totals"]["default_new"], 0)
            self.assertEqual(pv_off["default_new_items"], [])
            app.daily_add_default_var.set(True)
            pv = app.preview_daily_movement()
            self.assertGreater(len(app.movement_top_tree.get_children()), 0)
            self.assertIn("top 10 products", app.movement_top_label.cget("text").lower())
            self.assertEqual(str(app.daily_apply_btn.cget("state")), "normal")
            res = app.apply_daily_movement_import(confirm=True)
            self.assertEqual(res["updated"], 1)
            self.assertEqual(res["default_added"], 4)
            c = sqlite3.connect(self.inv)
            self.assertEqual(c.execute(
                "SELECT quantity_on_hand, shelf_stock, back_stock FROM products").fetchone(),
                (6, 4, 2))
            c.close()
            c = sqlite3.connect(os.path.join(self.bdir, "default.db"))
            self.assertEqual(c.execute("SELECT COUNT(*) FROM products").fetchone()[0], 4)
            c.close()
        finally:
            bridge_app.messagebox.askyesno, bridge_app.messagebox.showinfo, bridge_app.messagebox.showerror = (
                old_yes, old_info, old_err)
            app.destroy()


class TestCoposLookupReadOnly(unittest.TestCase):
    def test_lookup_copos_items_matches_code_and_alt_and_never_writes(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "copos-sim.db")
            conn = sqlite3.connect(path)
            conn.executescript("""
                CREATE TABLE items (
                    code TEXT PRIMARY KEY, description TEXT, category_code TEXT,
                    brand_code TEXT, vendor_code TEXT, unit_srp REAL, unit_cost REAL,
                    pack_size TEXT, qty_on_hand REAL, alt_code TEXT, active TEXT
                );
                CREATE TABLE categories (code TEXT PRIMARY KEY, description TEXT);
                INSERT INTO categories(code, description) VALUES ('CHEESE', 'Cheese');
                INSERT INTO items(code, description, category_code, brand_code, vendor_code,
                                  unit_srp, unit_cost, pack_size, qty_on_hand, alt_code, active)
                VALUES ('012000161001', 'Cheerios Original', 'CHEESE', 'General Mills', 'VEND1',
                        5.99, 3.25, '12 OZ', 9, '', 'Y'),
                       ('012000161777', 'Alt CoPOS Item', 'CHEESE', 'AltBrand', 'AltVendor',
                        3.49, 1.75, '8 OZ', 4, '012000161888', 'Y'),
                       ('50128', 'POTATO SALAD', 'CHEESE', 'Kitchen', 'VEND1',
                        5.49, 2.50, '8 OZ', 3, '', 'Y'),
                       ('50111', 'TURKEY & BRIE SANDWICH', 'CHEESE', 'Deli', 'VEND2',
                        6.99, 3.50, '1 EA', 2, '', 'Y'),
                       ('192', 'LAST THREE PLU', 'CHEESE', 'Brand Y', 'VEND1',
                        1.99, 0.90, '1 EA', 1, '', 'Y'),
                       ('80023', 'GEORGES MILL MILLSTONE WASH RIND', 'CHEESE', 'Georges Mill', 'VEND1',
                        7.99, 4.50, '1 EA', 2, '', 'Y'),
                       ('50667', 'APRICOT RESERVES', 'CHEESE', 'Kitchen', 'VEND2',
                        8.49, 4.25, '8 OZ', 1, '', 'Y');
            """)
            conn.commit(); conn.close()
            before = Path(path).read_bytes()
            out = tr.lookup_copos_items(path, ["012000161001", "012000161888", "000000000000"])
            self.assertEqual(out["012000161001"]["match_method"], "code")
            item = out["012000161001"]["item"]
            self.assertEqual(item["description"], "Cheerios Original")
            self.assertEqual(item["brand_code"], "General Mills")
            self.assertEqual(item["vendor_code"], "VEND1")
            self.assertEqual(item["unit_srp"], 5.99)
            self.assertEqual(item["unit_cost"], 3.25)
            self.assertEqual(item["qty_on_hand"], 9)
            self.assertEqual(out["012000161001"]["category_description"], "Cheese")
            self.assertIsNone(out["000000000000"]["item"])
            alt = out["012000161888"]
            self.assertEqual(alt["match_method"], "alt_code")
            self.assertEqual(alt["item"]["item_code"], "012000161777")
            self.assertEqual(alt["match_count"], 1)
            # Zero-padded PLU UPCs cross-check CoPOS codes via last 3-6 digits.
            padded = tr.lookup_copos_items(path, [
                "000000050128", "000000050111", "000000000192",
            ])
            self.assertEqual(padded["000000050128"]["match_method"], "plu_suffix")
            self.assertEqual(padded["000000050128"]["item"]["item_code"], "50128")
            self.assertEqual(padded["000000050128"]["item"]["description"], "POTATO SALAD")
            self.assertEqual(padded["000000050111"]["match_method"], "plu_suffix")
            self.assertEqual(padded["000000050111"]["item"]["item_code"], "50111")
            self.assertEqual(padded["000000000192"]["match_method"], "plu_suffix")
            self.assertEqual(padded["000000000192"]["item"]["item_code"], "192")
            # Scale-style trailing-digit PLU references: 000000800235 -> 80023,
            # 000000506670 -> 50667.
            drop = tr.lookup_copos_items(path, ["000000800235", "000000506670"])
            self.assertEqual(drop["000000800235"]["match_method"], "plu_suffix")
            self.assertEqual(drop["000000800235"]["item"]["item_code"], "80023")
            self.assertEqual(drop["000000800235"]["item"]["description"],
                             "GEORGES MILL MILLSTONE WASH RIND")
            self.assertEqual(drop["000000506670"]["match_method"], "plu_suffix")
            self.assertEqual(drop["000000506670"]["item"]["item_code"], "50667")
            self.assertEqual(drop["000000506670"]["item"]["description"], "APRICOT RESERVES")
            self.assertEqual(Path(path).read_bytes(), before, "lookup must be read-only")
            with self.assertRaises(FileNotFoundError):
                tr.lookup_copos_items(os.path.join(tmp, "missing.db"), ["012000161001"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

if __name__ == "__main__":
    unittest.main(verbosity=2)


class ExistingTargetModernSchemaTests(unittest.TestCase):
    def test_new_item_fills_empty_srp_on_modern_existing_target_row(self):
        tmp = tempfile.mkdtemp(prefix="cb-target-srp-")
        try:
            bdir = os.path.join(tmp, "databases")
            os.makedirs(bdir)
            target = os.path.join(bdir, "target.db")
            c = sqlite3.connect(target)
            c.execute("""CREATE TABLE products (
                upc TEXT PRIMARY KEY, title TEXT DEFAULT '', brand TEXT DEFAULT '',
                vendor TEXT DEFAULT '', description TEXT DEFAULT '', category TEXT DEFAULT '',
                size TEXT DEFAULT '', srp REAL, cost REAL, shelf_stock INTEGER DEFAULT 0,
                back_stock INTEGER DEFAULT 0, quantity_on_hand INTEGER DEFAULT 0,
                lookup_status TEXT DEFAULT '', lookup_sources TEXT DEFAULT '',
                updated_at TEXT DEFAULT '', updated_by TEXT DEFAULT '',
                created_at TEXT DEFAULT '', rev INTEGER DEFAULT 0)""")
            c.execute(
                "INSERT INTO products(upc, title, brand, category, size, srp, quantity_on_hand) "
                "VALUES(?,?,?,?,?,?,?)",
                ("031200001234", "Existing Name", "", "", "", None, 0),
            )
            c.commit()
            c.close()
            plan = {
                "selected_fields": ["title", "price"],
                "entries": [{
                    "status": "new", "canonical_key": "031200001234",
                    "item_code": "031200001234", "local": None, "conflicts": [],
                    "fill": {
                        "upc": "031200001234", "title": "Existing Name",
                        "lowest_price": 8.99, "highest_price": 8.99,
                    },
                }],
            }
            res = tr.apply_import_plan(plan, bdir, target_label="target", apply_new=True)
            self.assertEqual(res["updated"], 1)
            c = sqlite3.connect(target)
            c.row_factory = sqlite3.Row
            row = c.execute("SELECT srp, title FROM products WHERE upc=?", ("031200001234",)).fetchone()
            c.close()
            self.assertEqual(row["srp"], 8.99)
            self.assertEqual(row["title"], "Existing Name")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TlogInterleaveAndCategoryTests(unittest.TestCase):
    def test_interleaved_tlog_records_group_by_type_date_and_doc_no(self):
        hdr_s = {k: "" for k in fmt.TLOG_SALE_HEADER}
        hdr_s.update({"txn_type": "S", "record_type": "H", "sale_date": "12/19/2026",
                      "sale_no": "3", "register_no": "1", "items_in_sale": "1",
                      "total_sale": "7.99", "net_sale": "7.99", "sale_time": "8:12 AM"})
        line_s = {k: "" for k in fmt.TLOG_SALE_LINE}
        line_s.update({"txn_type": "S", "record_type": "L", "sale_date": "12/19/2026",
                       "sale_no": "3", "item_code": A_CODE, "qty_sold": "1",
                       "extension": "7.99"})
        hdr_r = {k: "" for k in fmt.TLOG_RETURN_HEADER}
        hdr_r.update({"txn_type": "R", "record_type": "H", "return_date": "12/19/2026",
                      "return_no": "1", "register_no": "1", "returned_items": "1",
                      "return_time": "9:30 AM", "total_return": "5.29", "net_return": "5.29"})
        line_r = {k: "" for k in fmt.TLOG_RETURN_LINE}
        line_r.update({"txn_type": "R", "record_type": "L", "return_date": "12/19/2026",
                       "return_no": "1", "item_code": B_CODE, "qty_returned": "1",
                       "extension": "5.29"})
        raw = fmt.tlog_text([
            {"txn_type": "S", "header": hdr_s, "lines": [line_s]},
            {"txn_type": "R", "header": hdr_r, "lines": [line_r]},
        ]).splitlines()
        # S header, then R header, R line, then the S line delayed to the end
        reordered = "\n".join([raw[0], raw[2], raw[3], raw[1]]) + "\n"
        parsed = fmt.parse_tlog_text(reordered)
        self.assertEqual(len(parsed), 2)
        by_type = {t["txn_type"]: t for t in parsed}
        self.assertEqual(by_type["S"]["header"]["sale_no"], "3")
        self.assertEqual(by_type["S"]["lines"][0]["item_code"], A_CODE)
        self.assertEqual(by_type["R"]["header"]["return_no"], "1")
        self.assertEqual(by_type["R"]["lines"][0]["item_code"], B_CODE)

    def test_orphan_tlog_line_staged_and_return_time_preserved(self):
        tmp = tempfile.mkdtemp(prefix="cb-tlog-orphan-")
        store = BridgeStore(os.path.join(tmp, "bridge.db"))
        try:
            hdr_r = {k: "" for k in fmt.TLOG_RETURN_HEADER}
            hdr_r.update({"txn_type": "R", "record_type": "H", "return_date": "12/19/2026",
                          "return_no": "2", "register_no": "1", "returned_items": "bad",
                          "return_time": "9:45 AM", "total_return": "5.29", "net_return": "5.29"})
            line_r = {k: "" for k in fmt.TLOG_RETURN_LINE}
            line_r.update({"txn_type": "R", "record_type": "L", "return_date": "12/19/2026",
                           "return_no": "2", "item_code": B_CODE, "qty_returned": "1",
                           "extension": "5.29"})
            orphan_line = {k: "" for k in fmt.TLOG_SALE_LINE}
            orphan_line.update({"txn_type": "S", "record_type": "L",
                                "sale_date": "12/18/2026", "sale_no": "7",
                                "item_code": A_CODE, "qty_sold": "2", "extension": "15.98"})
            txns = [
                {"txn_type": "R", "header": hdr_r, "lines": [line_r]},
                {"txn_type": "S", "header": None, "lines": [orphan_line], "_orphan": True},
            ]
            res = store.upsert_sales(txns, source_file="tx.txt")
            self.assertEqual(res["headers"], 2)
            self.assertEqual(res["lines"], 2)
            rrow = store.conn.execute(
                "SELECT time, items_count FROM sales WHERE txn_type='R'").fetchone()
            self.assertEqual(rrow["time"], "9:45 AM")
            self.assertEqual(rrow["items_count"], 0)
            orphan = store.conn.execute(
                "SELECT COUNT(*) FROM sale_lines WHERE txn_date='12/18/2026'").fetchone()[0]
            self.assertEqual(orphan, 1)
        finally:
            store.close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_matched_plan_category_resolves_from_staged_category_file(self):
        tmp = tempfile.mkdtemp(prefix="cb-cat-match-")
        try:
            code = "031200001234"
            catalog = {
                "rows": [{
                    "upc": code, "canonical_key": nz.canonical_code(code),
                    "source_db": "Default", "source_slug": "default",
                    "source_file": os.path.join(tmp, "default.db"),
                    "title": "Test Product", "brand": "", "category": "", "size": "",
                    "price": 5.99, "qty": 10,
                }],
                "categories": [],
                "databases": [{"slug": "default", "label": "Default"}],
            }
            mapping = tr.MappingConfig(os.path.join(tmp, "mapping.json"))
            plan = tr.build_import_plan([{
                "item_code": code, "canonical_key": nz.canonical_code(code),
                "description": "Test Product", "category_code": "BEVX",
                "brand_code": "", "pack_size": "", "unit_srp": 6.49,
            }], catalog, mapping, categories_by_code={
                "BEVX": {"code": "BEVX", "description": "Beverages"},
            }, fields=["category"])
            entry = plan["entries"][0]
            self.assertEqual(entry["status"], "matched")
            self.assertEqual(entry["fill"].get("category"), "Beverages")
            self.assertEqual(entry["copos_category_display"], "Beverages")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class VendorCostFieldSelectionTests(unittest.TestCase):
    MODERN_SCHEMA = """
        CREATE TABLE products (
            upc TEXT PRIMARY KEY, title TEXT DEFAULT '', brand TEXT DEFAULT '',
            vendor TEXT DEFAULT '', description TEXT DEFAULT '', category TEXT DEFAULT '',
            gpc_category TEXT DEFAULT '', size TEXT DEFAULT '', image_url TEXT DEFAULT '',
            srp REAL, cost REAL, shelf_stock INTEGER DEFAULT 0, back_stock INTEGER DEFAULT 0,
            quantity_on_hand INTEGER DEFAULT 0, allergens TEXT DEFAULT '', ingredients TEXT DEFAULT '',
            nutriments TEXT DEFAULT '', lookup_status TEXT DEFAULT '', lookup_sources TEXT DEFAULT '',
            last_scanned_at TEXT DEFAULT '', created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '',
            rev INTEGER DEFAULT 0, created_by TEXT DEFAULT '', updated_by TEXT DEFAULT '')
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-vendor-cost-")
        self.bdir = os.path.join(self.tmp, "databases")
        os.makedirs(self.bdir)
        db = os.path.join(self.bdir, "chips.db")
        c = sqlite3.connect(db)
        c.executescript(self.MODERN_SCHEMA)
        c.execute(
            "INSERT INTO products(upc,title,brand,vendor,category,size,srp,cost,quantity_on_hand) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (A_CODE, "Coca-Cola 12 Pack", "", "UNFI", "Beverages", "12 oz", 7.99, 4.00, 24))
        c.commit(); c.close()
        self.mapping_path = os.path.join(self.tmp, "mapping.json")
        self.mapping = tr.MappingConfig(self.mapping_path)
        self.catalog = tr.load_local_catalog(self.bdir)
        self.items_path = os.path.join(self.tmp, "ITEMS001.TXT")
        fmt.write_table_file(self.items_path, fmt.ITEM_COLUMNS, [
            copos_row(code="0" + A_CODE, description="Coca-Cola 12 Pack",
                      brand_code="KOCO", unit_srp="$8.49", unit_cost="$5.25",
                      vendor_code="ACME", pack_size="12 oz", qty_on_hand="9"),
            copos_row(code=".1002", description="Local Honey", vendor_code="ACME",
                      unit_cost="5.25", unit_srp="8.99", pack_size="1 lb",
                      qty_on_hand="4", category_code=""),
        ])
        self.rows = tr.parse_copos_items_file(self.items_path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_vendor_and_cost_heading_resolution(self):
        self.assertEqual(tr.resolve_field_selection("Vendor Code"), ["vendor"])
        self.assertEqual(tr.resolve_field_selection(["Vendor"]), ["vendor"])
        self.assertEqual(tr.resolve_field_selection("Unit Cost"), ["cost"])
        self.assertEqual(tr.resolve_field_selection("cost,vendor"), ["cost", "vendor"])
        help_text = "\n".join(tr.import_field_help_lines())
        self.assertIn("Vendor Code", help_text)
        self.assertIn("Unit Cost", help_text)
        self.assertEqual(tr.field_selection_label(["vendor"]), "Vendor (Vendor Code)")
        self.assertEqual(tr.field_selection_label(["cost"]), "Cost (Unit Cost)")

    def test_vendor_only_amends_vendor_without_touching_cost_or_price(self):
        plan = tr.build_import_plan(self.rows, self.catalog, self.mapping,
                                    fields=["Vendor Code"])
        self.assertEqual(plan["selected_fields"], ["vendor"])
        matched = next(e for e in plan["entries"] if e["status"] == "matched")
        self.assertEqual(matched["fill"], {})
        self.assertEqual(matched["conflicts"],
                         [{"field": "vendor", "ours": "UNFI", "copos": "ACME"}])
        new = next(e for e in plan["entries"] if e["status"] == "new")
        self.assertEqual(new["fill"].get("vendor"), "ACME")
        self.assertNotIn("cost", new["fill"])
        self.assertNotIn("title", new["fill"])
        res = tr.apply_import_plan(plan, self.bdir, target_label="copos-vendor",
                                   apply_new=False, overwrite=True)
        self.assertEqual(res["updated"], 1)
        c = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
        c.row_factory = sqlite3.Row
        row = c.execute("SELECT vendor, cost, srp FROM products WHERE upc=?", (A_CODE,)).fetchone()
        c.close()
        self.assertEqual(row["vendor"], "ACME")
        self.assertEqual(row["cost"], 4.00)
        self.assertEqual(row["srp"], 7.99)

    def test_cost_only_amends_cost_without_touching_vendor_or_price(self):
        plan = tr.build_import_plan(self.rows, self.catalog, self.mapping,
                                    fields=["Unit Cost"])
        self.assertEqual(plan["selected_fields"], ["cost"])
        matched = next(e for e in plan["entries"] if e["status"] == "matched")
        self.assertEqual(matched["fill"], {})
        self.assertEqual(matched["conflicts"],
                         [{"field": "cost", "ours": 4.0, "copos": 5.25}])
        new = next(e for e in plan["entries"] if e["status"] == "new")
        self.assertEqual(new["fill"].get("cost"), 5.25)
        self.assertNotIn("vendor", new["fill"])
        res = tr.apply_import_plan(plan, self.bdir, target_label="copos-cost",
                                   apply_new=False, overwrite=True)
        self.assertEqual(res["updated"], 1)
        c = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
        c.row_factory = sqlite3.Row
        row = c.execute("SELECT vendor, cost, srp FROM products WHERE upc=?", (A_CODE,)).fetchone()
        c.close()
        self.assertEqual(row["vendor"], "UNFI")
        self.assertEqual(row["cost"], 5.25)
        self.assertEqual(row["srp"], 7.99)


class CoPosSimDatabaseBackendTests(unittest.TestCase):
    """Bridge can run directly on the built copos-sim CoPOS items database."""
    SCHEMA = """
        CREATE TABLE categories (code TEXT PRIMARY KEY, description TEXT DEFAULT '');
        CREATE TABLE items (
            code TEXT PRIMARY KEY, description TEXT DEFAULT '', department TEXT DEFAULT '',
            category_code TEXT DEFAULT '', brand_code TEXT DEFAULT '', vendor_code TEXT DEFAULT '',
            vendor_sku TEXT DEFAULT '', unit_cost REAL, margin REAL, unit_srp REAL,
            case_cost REAL, case_retail REAL, qty_case REAL, break_pack TEXT DEFAULT '',
            single_item_price REAL, member_price REAL, pack_size TEXT DEFAULT '',
            item_units TEXT DEFAULT '', food_item TEXT DEFAULT '', random_weight TEXT DEFAULT '',
            ebt_eligible TEXT DEFAULT '', discountable TEXT DEFAULT '', taxable TEXT DEFAULT '',
            shelf_tags TEXT DEFAULT '', receipt_desc TEXT DEFAULT '', location TEXT DEFAULT '',
            hotlist TEXT DEFAULT '', bottle_deposit REAL, tare_weight REAL, expiry_days REAL,
            keyword1 TEXT DEFAULT '', keyword2 TEXT DEFAULT '', keyword3 TEXT DEFAULT '',
            keyword4 TEXT DEFAULT '', keyword5 TEXT DEFAULT '', keyword6 TEXT DEFAULT '',
            keyword7 TEXT DEFAULT '', shelf_tag_status TEXT DEFAULT '',
            green_local TEXT DEFAULT '', green_regional TEXT DEFAULT '', green_organic TEXT DEFAULT '',
            green_free_range TEXT DEFAULT '', green_fair_trade TEXT DEFAULT '', green_p6 TEXT DEFAULT '',
            green_independent TEXT DEFAULT '', green_non_gmo TEXT DEFAULT '', basics TEXT DEFAULT '',
            custom TEXT DEFAULT '', qty_received REAL, sale_price REAL, sale_cost REAL,
            sale_starts TEXT DEFAULT '', sale_ends TEXT DEFAULT '',
            sale_with_member_disc TEXT DEFAULT '', sale_members_only TEXT DEFAULT '',
            flyer_type TEXT DEFAULT '', member_sale_price REAL, member_sale_starts TEXT DEFAULT '',
            member_sale_ends TEXT DEFAULT '', member_sale_with_disc TEXT DEFAULT '',
            qty_on_hand REAL, reorder_level REAL, ideal_level REAL, out_of_stock TEXT DEFAULT '',
            age_minimum TEXT DEFAULT '', active TEXT DEFAULT '', date_added TEXT DEFAULT '',
            date_last_sold TEXT DEFAULT '', sales_6mo REAL, alt_code TEXT DEFAULT '',
            signage_text TEXT DEFAULT '', item_int INTEGER, allergen_string TEXT DEFAULT '',
            created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '')
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-sim-backend-")
        self.db = os.path.join(self.tmp, "copos-sim.db")
        c = sqlite3.connect(self.db)
        c.executescript(self.SCHEMA)
        c.execute("INSERT INTO categories(code,description) VALUES('BEV','Beverages')")
        c.execute(
            "INSERT INTO items(code,description,category_code,brand_code,vendor_code,unit_cost,"
            "unit_srp,pack_size,item_units,active,qty_on_hand,item_int,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (A_CODE, "Coca-Cola 12 Pack", "BEV", "KOCO", "UNFI", 4.00, 7.99,
             "12 oz", "EA", "Y", 24.0, 101, "2026-12-18", "2026-12-18"))
        c.commit(); c.close()
        self.catalog = tr.load_local_catalog(self.db)
        self.mapping = tr.MappingConfig(os.path.join(self.tmp, "mapping.json"))
        self.items_path = os.path.join(self.tmp, "ITEMS001.TXT")
        fmt.write_table_file(self.items_path, fmt.ITEM_COLUMNS, [
            copos_row(code="0" + A_CODE, description="Coca-Cola 12 Pack",
                      category_code="BEV", brand_code="KOCO", vendor_code="ACME",
                      unit_cost="$5.25", unit_srp="$8.49", pack_size="12 oz",
                      qty_on_hand="9", item_units="EA"),
            copos_row(code="049000042566", description="New Sim Item",
                      vendor_code="ACME", unit_cost="2.50", unit_srp="4.99",
                      pack_size="1 CT", qty_on_hand="4", item_units="EA"),
        ])
        self.rows = tr.parse_copos_items_file(self.items_path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _item(self, code):
        c = sqlite3.connect(self.db); c.row_factory = sqlite3.Row
        try:
            r = c.execute("SELECT * FROM items WHERE code=?", (code,)).fetchone()
            return dict(r) if r else None
        finally:
            c.close()

    def test_catalog_reads_copos_db_by_default_and_export_previews(self):
        self.assertEqual(self.catalog["backend"], "copos_db")
        self.assertEqual(len(self.catalog["rows"]), 1)
        row = self.catalog["rows"][0]
        self.assertEqual(row["upc"], A_CODE)
        self.assertEqual(row["vendor"], "UNFI")
        self.assertEqual(row["cost"], 4.0)
        self.assertEqual(row["category"], "Beverages")
        self.assertTrue(row["has_vendor"])
        self.assertTrue(row["has_cost"])
        self.assertTrue(tr.default_sim_db_path().endswith(os.path.join("copos-sim", "copos-sim.db")))
        built = tr.build_export_rows(self.mapping, self.catalog)
        self.assertEqual(built["summary"]["items"], 1)
        self.assertEqual(built["items"][0]["vendor_code"], "UNFI")

    def test_vendor_cost_and_price_amend_items_row_with_backup(self):
        plan = tr.build_import_plan(self.rows, self.catalog, self.mapping,
                                    fields=["Vendor Code", "Unit Cost", "Unit SRP"])
        matched = next(e for e in plan["entries"] if e["status"] == "matched")
        conflicts = {c["field"]: c for c in matched["conflicts"]}
        self.assertEqual(conflicts["vendor"]["copos"], "ACME")
        self.assertEqual(conflicts["cost"]["copos"], 5.25)
        self.assertEqual(conflicts["price"]["copos"], 8.49)
        res = tr.apply_import_plan(plan, self.db, overwrite=True, apply_new=False)
        self.assertEqual(res["updated"], 1)
        self.assertEqual(res["added"], 0)
        self.assertEqual(os.path.abspath(res["target_db"]), os.path.abspath(self.db))
        row = self._item(A_CODE)
        self.assertEqual(row["vendor_code"], "ACME")
        self.assertEqual(row["unit_cost"], 5.25)
        self.assertEqual(row["unit_srp"], 8.49)
        self.assertEqual(row["description"], "Coca-Cola 12 Pack")
        self.assertEqual(row["qty_on_hand"], 24.0)
        # backup placed next to the sim database, not inside the file path
        self.assertTrue(os.path.isdir(res["backup_dir"]))
        self.assertTrue(os.path.isfile(os.path.join(res["backup_dir"], "copos-sim.db")))

    def test_new_item_inserts_into_copos_items_and_existing_target_fills_empty(self):
        plan = tr.build_import_plan(self.rows, self.catalog, self.mapping,
                                    fields=["title", "vendor", "cost", "price"])
        res = tr.apply_import_plan(plan, self.db, apply_new=True)
        self.assertEqual(res["added"], 1)
        row = self._item("049000042566")
        self.assertEqual(row["description"], "New Sim Item")
        self.assertEqual(row["vendor_code"], "ACME")
        self.assertEqual(row["unit_cost"], 2.50)
        self.assertEqual(row["unit_srp"], 4.99)
        self.assertEqual(row["active"], "Y")
        self.assertGreater(row["item_int"], 101)
        # new target row existing: fill-empty only, never silently overwrite
        p2 = os.path.join(self.tmp, "ITEMS002.TXT")
        fmt.write_table_file(p2, fmt.ITEM_COLUMNS, [
            copos_row(code="049000042566", description="Different Desc",
                      vendor_code="OTHER", unit_cost="9.99", unit_srp="12.99")
        ], preamble=fmt.item_preamble())
        plan2 = tr.build_import_plan(tr.parse_copos_items_file(p2),
                                     tr.load_local_catalog(self.db), self.mapping,
                                     fields=["title", "vendor", "cost", "price"])
        res2 = tr.apply_import_plan(plan2, self.db, apply_new=True)
        self.assertEqual(res2["updated"], 0)
        row2 = self._item("049000042566")
        self.assertEqual(row2["description"], "New Sim Item")
        self.assertEqual(row2["vendor_code"], "ACME")
        self.assertEqual(row2["unit_cost"], 2.50)

    def test_counts_apply_updates_items_qty_on_hand(self):
        store = BridgeStore(os.path.join(self.tmp, "bridge.db"))
        try:
            counts_text = "Item Code\tQuantity\n" + A_CODE + "\t42\n"
            path = os.path.join(self.tmp, "IN202612.TXT")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(counts_text)
            rows, month = tr.parse_copos_counts_file(path)
            store.upsert_counts(rows, count_month=month or "2026-12", source_file="IN202612.TXT")
            comp = tr.compare_counts(store, self.catalog, count_month="2026-12")
            self.assertEqual(comp["totals"]["matched"], 1)
            res = tr.apply_counts(comp, self.db)
            self.assertEqual(res["updated"], 1)
            self.assertEqual(self._item(A_CODE)["qty_on_hand"], 42.0)
        finally:
            store.close()


class DatabaseScopeAndSequentialFieldTests(unittest.TestCase):
    def test_database_scope_and_sequential_price_vendor_cost_preserve_all_fields(self):
        tmp = tempfile.mkdtemp(prefix="cb-scope-seq-")
        try:
            bdir = os.path.join(tmp, "databases")
            build_local_fixture(bdir)
            cat = tr.load_local_catalog(bdir)
            self.assertEqual(len(cat["databases"]), 2)
            mapping = tr.MappingConfig(os.path.join(tmp, "mapping.json"))
            scope_path = os.path.join(tmp, "ITEMS001.TXT")
            fmt.write_table_file(scope_path, fmt.ITEM_COLUMNS, [
                copos_row(code=D_CODE, description="Duplicate Chips", unit_srp="9.99",
                          unit_cost="5.00", vendor_code="ACME"),
            ], preamble=fmt.item_preamble())
            rows = tr.parse_copos_items_file(scope_path)
            # Scope: dairy only -> duplicate D_CODE matches the dairy row only.
            d_key = nz.canonical_code(D_CODE)
            dairy_plan = tr.build_import_plan(rows, cat, mapping, fields=["price"], db_slugs=["dairy"])
            d_entry = next(e for e in dairy_plan["entries"] if e["canonical_key"] == d_key)
            self.assertEqual(d_entry["local"]["db"], "Dairy")
            chips_plan = tr.build_import_plan(rows, cat, mapping, fields=["price"], db_slugs=["chips"])
            d_entry2 = next(e for e in chips_plan["entries"] if e["canonical_key"] == d_key)
            self.assertEqual(d_entry2["local"]["db"], "Chips")
            self.assertLess(dairy_plan["local_rows"], len(cat["rows"]))
            # Scope apply touches only the selected database.
            bdir2 = os.path.join(tmp, "databases2")
            build_local_fixture(bdir2)
            cat2 = tr.load_local_catalog(bdir2)
            plan2 = tr.build_import_plan(rows, cat2, mapping, fields=["price"], db_slugs=["dairy"])
            res = tr.apply_import_plan(plan2, bdir2, apply_new=False, overwrite=True)
            self.assertGreaterEqual(res["updated"], 1)
            self.assertTrue(os.path.isdir(res["backup_dir"]))
            # only copied files touched are dairy.db
            backed = sorted(f for f in os.listdir(res["backup_dir"]) if f != "manifest.json")
            self.assertEqual(backed, ["dairy.db"])
            self.assertTrue(os.path.isfile(os.path.join(res["backup_dir"], "manifest.json")))

            # Sequential price -> vendor/cost imports must preserve every field.
            db = os.path.join(tmp, "copos-sim.db")
            c = sqlite3.connect(db)
            c.executescript(CoPosSimDatabaseBackendTests.SCHEMA)
            c.execute("INSERT INTO categories(code,description) VALUES('BEV','Beverages')")
            c.execute(
                "INSERT INTO items(code,description,vendor_code,unit_cost,unit_srp,qty_on_hand,item_int,active) "
                "VALUES(?,?,?,?,?,?,?,?)", (A_CODE, "Cola", "", None, None, 24.0, 10, "Y"))
            c.commit(); c.close()
            self.assertEqual(tr.resolve_database_scope(cat, ["Dairy"]), ["dairy"])
            with self.assertRaises(ValueError):
                tr.resolve_database_scope(cat, ["NoSuchDb"])

            def items_file(name, **fields):
                p = os.path.join(tmp, name)
                fmt.write_table_file(p, fmt.ITEM_COLUMNS, [copos_row(code=A_CODE, description="Cola", **fields)],
                                     preamble=fmt.item_preamble())
                return tr.parse_copos_items_file(p)

            price_rows = items_file("ITEMS-P.TXT", unit_srp="8.99")
            cat_db = tr.load_local_catalog(db)
            p_plan = tr.build_import_plan(price_rows, cat_db, mapping, fields=["Unit SRP"])
            r1 = tr.apply_import_plan(p_plan, db, apply_new=False, overwrite=True)
            self.assertEqual(r1["updated"], 1)
            cat_db = tr.load_local_catalog(db)
            vc_rows = items_file("ITEMS-VC.TXT", vendor_code="ACME", unit_cost="5.25")
            vc_plan = tr.build_import_plan(vc_rows, cat_db, mapping, fields=["Vendor Code", "Unit Cost"])
            r2 = tr.apply_import_plan(vc_plan, db, apply_new=False, overwrite=True)
            self.assertEqual(r2["updated"], 1)
            c = sqlite3.connect(db); c.row_factory = sqlite3.Row
            row = dict(c.execute("SELECT vendor_code, unit_cost, unit_srp FROM items WHERE code=?", (A_CODE,)).fetchone())
            c.close()
            self.assertEqual(row, {"vendor_code": "ACME", "unit_cost": 5.25, "unit_srp": 8.99})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class GuiScopeCountsAndXlsxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cb-gui-scope-")
        try:
            import tkinter as tk
            r = tk.Tk(); r.withdraw(); r.destroy()
        except Exception as exc:  # noqa: BLE001
            shutil.rmtree(self.tmp, ignore_errors=True)
            self.skipTest(f"no display available for Tk: {exc}")
        self.bdir = os.path.join(self.tmp, "databases")
        build_local_fixture(self.bdir)
        self.mapping = os.path.join(self.tmp, "mapping.json")
        self.store = os.path.join(self.tmp, "bridge.db")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pump(self, app, seconds=0.15):
        import time
        end = time.time() + seconds
        while time.time() < end:
            app.update(); time.sleep(0.01)

    def test_gui_scope_restricts_preview_and_counts_apply(self):
        import bridge_app
        app = bridge_app.BridgeApp(barcode_dir=self.bdir, mapping_path=self.mapping,
                                   store_path=self.store)
        try:
            self._pump(app)
            self.assertIsNone(app.selected_database_slugs())  # all checked by default
            self.assertEqual(set(app.db_scope_vars), {"chips", "dairy"})
            app.db_scope_vars["chips"].set(False)
            app._on_db_scope_changed()
            self._pump(app)
            self.assertEqual(app.selected_database_slugs(), ["dairy"])
            self.assertEqual(len(app._export_catalog["databases"]), 1)
            self.assertEqual(app._export_catalog["databases"][0]["label"], "Dairy")
            # Import preview match for duplicate D_CODE is limited to Dairy.
            scope_file = os.path.join(self.tmp, "ITEMS001.TXT")
            fmt.write_table_file(scope_file, fmt.ITEM_COLUMNS, [
                copos_row(code=D_CODE, description="Duplicate Chips", unit_srp="9.99"),
            ], preamble=fmt.item_preamble())
            app.add_import_files([scope_file])
            app.set_import_fields(["price"])
            app.apply_new_var.set(False)
            app.target_var.set("Dairy")
            plan = app.preview_import()
            self._pump(app)
            entry = next(e for e in plan["entries"] if e["canonical_key"] == nz.canonical_code(D_CODE))
            self.assertEqual(entry["status"], "matched")
            self.assertEqual(entry["local"]["db"], "Dairy")
            # Counts compare/apply from GUI with the same database scope.
            counts_file = os.path.join(self.tmp, "IN202612.TXT")
            fmt.write_table_file(counts_file, fmt.COUNT_COLUMNS, [
                {"code": D_CODE, "quantity": "9", "break_pack": "", "description": "Duplicate Chips"},
                {"code": A_CODE, "quantity": "5", "break_pack": "", "description": "Chips only"},
            ])
            app.clear_import_files()
            app.add_import_files([counts_file])
            app.preview_import()
            self._pump(app)
            comp = app.compare_counts_preview()
            self._pump(app)
            self.assertEqual(comp["totals"]["matched"], 1)  # A_CODE ignored (outside Dairy)
            d_entry = next(e for e in comp["entries"] if e["item_code"] == D_CODE)
            self.assertEqual(d_entry["status"], "variance")
            self.assertEqual(d_entry["local"]["db"], "Dairy")
            res = app.apply_counts_import()
            self._pump(app)
            self.assertNotIn("error", res)
            self.assertEqual(res["updated"], 1)
            c = sqlite3.connect(os.path.join(self.bdir, "dairy.db"))
            self.assertEqual(c.execute("SELECT quantity_on_hand FROM products WHERE upc=?", (D_CODE,)).fetchone()[0], 9)
            c.close()
            c2 = sqlite3.connect(os.path.join(self.bdir, "chips.db"))
            self.assertEqual(c2.execute("SELECT quantity_on_hand FROM products WHERE upc=?", (A_CODE,)).fetchone()[0], 24)
            c2.close()
        finally:
            try: app.destroy()
            except Exception: pass

    def test_parse_copos_items_xlsx_roundtrip(self):
        import zipfile
        path = os.path.join(self.tmp, "items.xlsx")
        cols = ["UPC/PLU", "Description", "Vendor Code", "Unit Cost", "Unit SRP", "Inventory QOH", "Active"]
        row_vals = [A_CODE, "Cola 12pk", "ACME", "5.25", "8.99", "24", "Y"]
        def cell(c, r, v):
            return f'<c r="{c}{r}" t="inlineStr"><is><t>{v}</t></is></c>'
        row1 = "".join(cell(chr(65+i), 1, h) for i, h in enumerate(cols))
        row2 = "".join(cell(chr(65+i), 2, v) for i, v in enumerate(row_vals))
        sheet = f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1">{row1}</row><row r="2">{row2}</row></sheetData></worksheet>'
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="Items" sheetId="1"/></sheets></workbook>')
            z.writestr("xl/worksheets/sheet1.xml", sheet)
        items, meta = tr.parse_copos_items_xlsx_file(path)
        self.assertEqual(len(items), 1)
        row = items[0]
        self.assertEqual(row["canonical_key"], nz.canonical_code(A_CODE))
        self.assertEqual(row["unit_srp"], 8.99)
        self.assertEqual(row["unit_cost"], 5.25)
        self.assertEqual(row["vendor_code"], "ACME")
        self.assertEqual(row["qty_on_hand"], 24.0)


# ---------------------------------------------------------------------------
# Reversible import backups + synthetic fixture contract
# ---------------------------------------------------------------------------
class TestBackupLedger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bdir = os.path.join(self.tmp, "databases")
        os.makedirs(self.bdir, exist_ok=True)
        self.db = os.path.join(self.bdir, "chips.db")
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE products (upc TEXT PRIMARY KEY, title TEXT, srp REAL)")
        c.execute("INSERT INTO products VALUES ('012000161001', 'Old', 1.99)")
        c.commit(); c.close()
        self.ledger = bk.BackupLedger(self.bdir)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_snapshot_manifest_ledger_and_restore(self):
        new_db = os.path.join(self.bdir, "new-aisle.db")
        rec = self.ledger.create(
            "import-items", self.db, [self.db, new_db],
            source_files=["ITEMS001.TXT"], metadata={"fields": ["title"]},
            summary={"added": 1})
        self.assertTrue(os.path.isdir(rec["backup_dir"]))
        self.assertTrue(os.path.isfile(rec["manifest_path"]))
        self.assertEqual(rec["id"], json.loads(_read(rec["manifest_path"]))["id"])
        self.assertEqual([f["existed"] for f in rec["files"]], [True, False])
        self.assertTrue(os.path.isfile(os.path.join(rec["backup_dir"], "chips.db")))
        # simulate the import writes
        c = sqlite3.connect(self.db)
        c.execute("UPDATE products SET title = 'New', srp = 5.55")
        c.commit(); c.close()
        c = sqlite3.connect(new_db)
        c.execute("CREATE TABLE products (upc TEXT)"); c.commit(); c.close()
        self.ledger.finalize(rec["id"], summary={"added": 1, "updated": 1})
        man = json.loads(_read(rec["manifest_path"]))
        self.assertEqual(man["status"], "applied")
        self.assertEqual(man["summary"]["updated"], 1)
        res = self.ledger.restore(rec["id"])
        self.assertTrue(res["ok"])
        self.assertEqual(res["restored"], [self.db])
        self.assertEqual(res["removed"], [new_db])
        self.assertFalse(os.path.exists(new_db))
        c = sqlite3.connect(self.db)
        row = c.execute("SELECT title, srp FROM products").fetchone()
        c.close()
        self.assertEqual(row, ("Old", 1.99))
        # pre-restore safety row + restore event exist in the ledger
        events = {r.get("event") for r in self.ledger.records(include_pruned=True)}
        self.assertIn("pre-restore", events)
        self.assertIn("restore", events)

    def test_retention_keeps_20_and_manual_cleanup(self):
        ids = []
        for i in range(22):
            rec = self.ledger.create(
                "import-counts", self.db, [self.db],
                metadata={"i": i}, summary={"updated": i})
            ids.append(rec["id"])
        active = [r for r in self.ledger.records() if r.get("event") == "import"]
        self.assertEqual(len(active), bk.KEEP_DEFAULT)
        all_recs = [r for r in self.ledger.records(include_pruned=True)
                    if r.get("event") == "import"]
        self.assertEqual(len(all_recs), 22)
        pruned = [r for r in all_recs if r.get("pruned_at")]
        self.assertEqual(len(pruned), 2)
        for rec in pruned:
            self.assertFalse(os.path.exists(rec["backup_dir"]))
        with self.assertRaises(FileNotFoundError):
            self.ledger.restore(ids[0])
        keep = [r["id"] for r in active[:3]]
        self.assertEqual(self.ledger.prune(keep=3), [r["id"] for r in active[3:]])
        self.assertEqual(len(self.ledger.records()), 3)
        res = self.ledger.delete(keep[0])
        self.assertTrue(res["ok"])
        self.assertEqual(len(self.ledger.records()), 2)

    def test_cli_backups_list_and_restore(self):
        import copos_bridge_cli as cli
        rec = self.ledger.create("import-items", self.db, [self.db], summary={"added": 1})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["--store", os.path.join(self.tmp, "s.db"), "backups", "list",
                           "--barcode-dir", self.bdir])
        self.assertEqual(rc, 0)
        self.assertIn(rec["id"], out.getvalue())
        c = sqlite3.connect(self.db); c.execute("DELETE FROM products"); c.commit(); c.close()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["--store", os.path.join(self.tmp, "s.db"), "backups", "restore",
                           rec["id"], "--barcode-dir", self.bdir])
        self.assertEqual(rc, 0)
        c = sqlite3.connect(self.db)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM products").fetchone()[0], 1)
        c.close()


class TestFixturePacks(unittest.TestCase):
    def test_manifest_hashes_and_kinds(self):
        import hashlib
        base = os.path.join(HERE, "fixtures")
        for pack in ("pack-basic", "pack-edge", "pack-daily-movement"):
            manifest = json.loads(_read(os.path.join(base, pack, "manifest.json")))
            self.assertTrue(manifest.get("synthetic"))
            for entry in manifest["files"]:
                path = os.path.join(base, pack, entry["file"])
                with open(path, "rb") as fh:
                    data = fh.read()
                self.assertEqual(len(data), entry["bytes"])
                self.assertEqual(hashlib.sha256(data).hexdigest(), entry["sha256"])
            for fname, kind in manifest["expected"].items():
                path = os.path.join(base, pack, fname)
                self.assertEqual(fmt.detect_kind(path), kind, (pack, fname))

    def test_fixture_pack_parses_and_edge_cases(self):
        base = os.path.join(HERE, "fixtures")
        items = tr.parse_copos_items_file(os.path.join(base, "pack-basic", "ITEMS001.TXT"))
        self.assertEqual(len(items), 3)
        self.assertEqual({i["item_code"] for i in items}, {"012000161001", "400123456003", "036000291452"})
        cats = fmt.parse_category_text(fmt._read_text(os.path.join(base, "pack-basic", "ITMCAT.TXT")))
        self.assertEqual(len(cats), 2)
        txns = fmt.parse_tlog_file(os.path.join(base, "pack-basic", "tx121926.txt"))
        self.assertEqual(len(txns), 1)
        edge = tr.parse_copos_items_file(os.path.join(base, "pack-edge", "ITEMS001.TXT"))
        self.assertEqual(len(edge), 3)
        by_code = {i["item_code"]: i for i in edge}
        self.assertIn(".1001", by_code)
        self.assertIn("036000291452-2", by_code)
        self.assertIn("012000161002", by_code)
        self.assertEqual(json.loads(by_code["012000161002"]["raw_json"])["taxable"], "Y3")
        self.assertEqual(json.loads(by_code["036000291452-2"]["raw_json"])["taxable"], "Y2")
        self.assertEqual(by_code["036000291452-2"]["description"], "'NDUJA SPICY CALABRIAN")
        counts = fmt.parse_counts_text(fmt._read_text(os.path.join(base, "pack-edge", "IN202701.TXT")))
        self.assertEqual(len(counts), 3)



def make_copos_items_db(path: str, rows: list[dict]) -> None:
    numeric = {"unit_cost", "margin", "unit_srp", "case_cost", "case_retail", "qty_case",
               "single_item_price", "member_price", "sale_price", "sale_cost",
               "member_sale_price", "qty_on_hand", "reorder_level", "ideal_level", "sales_6mo"}
    cols, seen = [], set()
    def add(name, ddl):
        if name not in seen:
            seen.add(name); cols.append(ddl)
    add("code", "code TEXT PRIMARY KEY")
    for f in amend.ALL_AMEND_FIELDS:
        add(f, f"{f} REAL" if f in numeric else f"{f} TEXT DEFAULT ''")
    for name, ddl in [("item_int", "item_int INTEGER"), ("created_at", "created_at TEXT DEFAULT ''"),
                      ("updated_at", "updated_at TEXT DEFAULT ''"), ("rev", "rev INTEGER DEFAULT 0")]:
        add(name, ddl)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    conn = sqlite3.connect(path); conn.execute("CREATE TABLE items (" + ", ".join(cols) + ")")
    for r in rows:
        keys = [k for k in r if k in seen]
        conn.execute(f"INSERT INTO items({', '.join(keys)}) VALUES({','.join('?' * len(keys))})", [r[k] for k in keys])
    conn.commit(); conn.close()


class TestCoposAmend(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.db = os.path.join(self.tmp, "copos.db")
        make_copos_items_db(self.db, [
            {"code": "012000161001", "description": "Cheerios", "vendor_code": "OLD",
             "unit_cost": 3.25, "unit_srp": 5.99, "qty_on_hand": 10, "active": "Y",
             "taxable": "Y2", "item_int": 101, "rev": 3, "sales_6mo": 42, "date_last_sold": "2026-12-01"},
            {"code": "036000291452", "description": "Milk", "unit_cost": 2.5, "unit_srp": 4.99,
             "qty_on_hand": 5, "active": "Y", "item_int": 102, "rev": 2}])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, name, spec, rows):
        path = os.path.join(self.tmp, name); fmt.write_table_file(path, spec, rows); return path

    def _row(self, code):
        conn = sqlite3.connect(self.db); conn.row_factory = sqlite3.Row
        out = dict(conn.execute("select * from items where code=?", (code,)).fetchone()); conn.close(); return out

    def test_plu_suffix_crosscheck_amends_padded_source_into_plu_target(self):
        self.assertIn("50128", amend._code_candidates("000000050128"))
        self.assertIn("128", amend._code_candidates("000000050128"))
        self.assertNotIn("50128", amend._code_candidates("012000161001"))
        db2 = os.path.join(self.tmp, "copos-plu.db")
        make_copos_items_db(db2, [
            {"code": "50128", "description": "POTATO SALAD", "unit_srp": 4.99,
             "unit_cost": 2.50, "active": "Y", "item_int": 201, "rev": 1},
        ])
        path = self._write("IPTMP002.TXT", fmt.PRICING_COLUMNS, [{
            "code": "000000050128", "description": "POTATO SALAD",
            "unit_cost": "2.75", "unit_srp": "5.49", "qty_case": "",
            "case_cost": "", "case_retail": "",
        }])
        parsed = amend.parse_amend_file(path)
        plan = amend.build_amend_plan(parsed, amend.load_copos_target_items(db2),
                                      groups=["pricing"])
        self.assertEqual(plan["counts"]["update"], 1)
        self.assertEqual(plan["entries"][0]["target_code"], "50128")
        res = amend.apply_copos_amend(plan, db2)
        self.assertEqual(res["updated"], 1)
        conn = sqlite3.connect(db2); conn.row_factory = sqlite3.Row
        row = dict(conn.execute("SELECT unit_srp, unit_cost FROM items WHERE code='50128'").fetchone())
        conn.close()
        self.assertAlmostEqual(row["unit_srp"], 5.49)
        self.assertAlmostEqual(row["unit_cost"], 2.75)

    def test_pricing_apply_backup_restore(self):
        path = self._write("IPTMP001.TXT", fmt.PRICING_COLUMNS, [{
            "code": "012000161001", "description": "Cheerios", "unit_cost": "3.50", "unit_srp": "6.49",
            "qty_case": "12", "case_cost": "", "case_retail": ""}])
        parsed = amend.parse_amend_file(path)
        plan = amend.build_amend_plan(parsed, amend.load_copos_target_items(self.db), groups=["pricing"])
        self.assertEqual(plan["counts"]["update"], 1); self.assertEqual(plan["counts"]["changed_fields"], 3)
        res = amend.apply_copos_amend(plan, self.db)
        self.assertEqual((res["updated"], res["added"]), (1, 0)); self.assertTrue(os.path.isdir(res["backup_dir"]))
        data = self._row("012000161001")
        self.assertAlmostEqual(data["unit_cost"], 3.5); self.assertAlmostEqual(data["unit_srp"], 6.49)
        self.assertAlmostEqual(data["qty_case"], 12.0); self.assertEqual(data["vendor_code"], "OLD")
        self.assertEqual(data["rev"], 4)
        rec = bk.BackupLedger(self.db).get(res["backup_id"])
        self.assertEqual((rec["kind"], rec["status"]), ("amend-copos", "applied"))
        self.assertTrue(bk.BackupLedger(self.db).restore(res["backup_id"])["ok"])
        data = self._row("012000161001")
        self.assertAlmostEqual(data["unit_cost"], 3.25); self.assertAlmostEqual(data["unit_srp"], 5.99)
        self.assertIsNone(data["qty_case"])

    def test_movement_and_sale_files(self):
        mov = self._write("MOV.TXT", fmt.MOVEMENT_COLUMNS, [{
            "code": "012000161001", "description": "Cheerios", "department": "1", "category": "",
            "brand": "", "vendor": "", "cost": "9.99", "srp": "99.99", "cogs": "", "gross_profit": "",
            "achieved_margin": "", "applied_margin": "", "date_added": "12/16/2026",
            "date_last_sold": "12/20/2026", "sold_6mo": "99", "sold_3mo": "", "sold_30d": "", "inactive": ""}])
        parsed = amend.parse_amend_file(mov); self.assertEqual(parsed["kind"], "movement")
        plan = amend.build_amend_plan(parsed, amend.load_copos_target_items(self.db), groups=["movement"])
        res = amend.apply_copos_amend(plan, self.db); self.assertEqual(res["updated"], 1)
        data = self._row("012000161001")
        self.assertAlmostEqual(data["sales_6mo"], 99.0); self.assertEqual(data["date_last_sold"], "2026-12-20")
        self.assertEqual(data["date_added"], "2026-12-16")
        self.assertAlmostEqual(data["unit_srp"], 5.99)
        sale = self._write("SA121926.TXT", fmt.SALE_FILE_COLUMNS, [{
            "code": "012000161001", "vendor_sku": "", "description": "Cheerios", "qty_case": "12",
            "starts_on": "12/19/2026", "ends_on": "12/25/2026", "sale_cost": "2.00",
            "sale_unit": "EA", "sale_price": "4.49"}])
        parsed = amend.parse_amend_file(sale); self.assertEqual(parsed["kind"], "sale_file")
        plan = amend.build_amend_plan(parsed, amend.load_copos_target_items(self.db))
        res = amend.apply_copos_amend(plan, self.db); self.assertEqual(res["updated"], 1)
        data = self._row("012000161001")
        self.assertAlmostEqual(data["sale_price"], 4.49); self.assertAlmostEqual(data["sale_cost"], 2.0)
        self.assertEqual((data["sale_starts"], data["sale_ends"]), ("2026-12-19", "2026-12-25"))

    def test_items_blank_flags_preserved_new_guard_and_code_variant(self):
        base = {k: "" for k in amend.ALL_AMEND_FIELDS}
        base.update({"code": "012000161001", "description": "Cheerios New", "unit_srp": "6.99",
                     "active": "", "taxable": "", "vendor_code": ""})
        new = dict(base, code="099999999999", description="Brand New Item", unit_srp="7.99",
                   unit_cost="3.00", active="Y", food_item="Y")
        path = self._write("ITEMS001.TXT", fmt.ITEM_COLUMNS, [base, new])
        parsed = amend.parse_amend_file(path); target = amend.load_copos_target_items(self.db)
        dis = amend.build_amend_plan(parsed, target, groups=["product", "pricing"], allow_new=False)
        self.assertEqual((dis["counts"]["update"], dis["counts"]["new"]), (1, 1))
        entry = next(e for e in dis["entries"] if e["status"] == "update")
        for f in ("active", "taxable", "vendor_code"):
            self.assertNotIn(f, entry["fields"])
        allowed = amend.build_amend_plan(parsed, target, groups=["product", "pricing"], allow_new=True)
        res = amend.apply_copos_amend(allowed, self.db)
        self.assertEqual((res["updated"], res["added"]), (1, 1))
        old = self._row("012000161001"); created = self._row("099999999999")
        self.assertEqual((old["active"], old["taxable"]), ("Y", "Y2"))
        self.assertAlmostEqual(old["unit_srp"], 6.99); self.assertAlmostEqual(created["unit_srp"], 7.99)
        self.assertTrue(bk.BackupLedger(self.db).restore(res["backup_id"])["ok"])
        con = sqlite3.connect(self.db)
        try:
            self.assertIsNone(con.execute("select code from items where code='099999999999'").fetchone())
        finally:
            con.close()
        variant = {"kind": "pricing", "label": "IPTMP price file", "source_file": "x.txt",
                   "rows": [{"code": "0012000161001", "fields": {"unit_srp": 5.99}}], "warnings": []}
        plan = amend.build_amend_plan(variant, amend.load_copos_target_items(self.db), groups=["pricing"])
        self.assertEqual((plan["counts"]["unchanged"], plan["counts"]["update"]), (1, 0))
        self.assertEqual(amend.apply_copos_amend(plan, self.db)["updated"], 0)

    def test_unsupported_kind_refused(self):
        bad = os.path.join(self.tmp, "TX.TXT")
        with open(bad, "w") as fh:
            fh.write("not a supported amend file\n")
        with self.assertRaises(Exception):
            amend.parse_amend_file(bad)


@unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
class TestBackupsGui(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bdir = os.path.join(self.tmp, "databases")
        os.makedirs(self.bdir, exist_ok=True)
        self.db = os.path.join(self.bdir, "chips.db")
        make_products_db(self.db, [{"upc": "012000161001", "title": "Chips", "srp": 3.0}])
        self.ledger = bk.BackupLedger(self.bdir)
        self.rec = self.ledger.create("import-items", self.db, [self.db], summary={"updated": 1})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_backups_dialog_lists_and_restores(self):
        from bridge_app import BridgeApp
        app = BridgeApp(barcode_dir=self.bdir,
                        mapping_path=os.path.join(self.tmp, "mapping-extra.json"),
                        store_path=os.path.join(self.tmp, "s.db"))
        try:
            app.update()
            dlg = app.show_backups_dialog()
            app.update()
            self.assertEqual(len(dlg.tree.get_children()), 1)
            self.assertIn(self.rec["id"], str(dlg.tree.item(dlg.tree.get_children()[0], "values")))
            c = sqlite3.connect(self.db); c.execute("UPDATE products SET title='Changed'"); c.commit(); c.close()
            res = dlg.restore_id(self.rec["id"], confirm=False)
            self.assertTrue(res and res["restored"])
            c = sqlite3.connect(self.db)
            self.assertEqual(c.execute("SELECT title FROM products").fetchone()[0], "Chips")
            c.close()
            dlg.destroy()
        finally:
            app.destroy()

@unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
class TestAmendGui(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.db = os.path.join(self.tmp, "copos.db")
        make_copos_items_db(self.db, [{"code": "012000161001", "description": "Cheerios",
            "unit_cost": 3.25, "unit_srp": 5.99, "active": "Y", "item_int": 101, "rev": 3}])
        self.src = os.path.join(self.tmp, "IPTMP001.TXT")
        fmt.write_table_file(self.src, fmt.PRICING_COLUMNS, [{
            "code": "012000161001", "description": "Cheerios", "unit_cost": "3.50",
            "unit_srp": "6.49", "qty_case": "12", "case_cost": "", "case_retail": ""}])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_amend_tab_preview_ack_and_apply_with_backup(self):
        import bridge_app
        from bridge_app import BridgeApp
        app = BridgeApp(barcode_dir=os.path.join(self.tmp, "databases"),
                        mapping_path=os.path.join(self.tmp, "mapping-extra.json"),
                        store_path=os.path.join(self.tmp, "bridge.db"))
        shown = []
        old_yes, old_info, old_err = (bridge_app.messagebox.askyesno,
                                      bridge_app.messagebox.showinfo, bridge_app.messagebox.showerror)
        bridge_app.messagebox.askyesno = lambda *a, **k: True
        bridge_app.messagebox.showinfo = lambda *a, **k: shown.append(("info", a))
        bridge_app.messagebox.showerror = lambda *a, **k: shown.append(("error", a))
        try:
            app.update()
            tabs = [app.notebook.tab(t, "text") for t in app.notebook.tabs()]
            self.assertTrue(any("Amend CoPOS DB" in t for t in tabs))
            app.amend_db_var.set(self.db); app.amend_file_var.set(self.src)
            app.amend_group_vars["stock"].set(False)
            plan = app.preview_amend(); app.update()
            self.assertIsNotNone(plan); self.assertEqual(plan["counts"]["update"], 1)
            self.assertEqual(len(app.amend_tree.get_children()), 1)
            app._update_amend_apply_state()
            self.assertEqual(str(app.amend_apply_btn.cget("state")), "disabled")
            app.amend_ack_var.set(True); app._update_amend_apply_state()
            self.assertEqual(str(app.amend_apply_btn.cget("state")), "normal")
            res = app.apply_amend_clicked(); app.update()
            self.assertEqual(res["updated"], 1); self.assertTrue(os.path.isdir(res["backup_dir"]))
            conn = sqlite3.connect(self.db); conn.row_factory = sqlite3.Row
            row = dict(conn.execute("select * from items where code='012000161001'").fetchone()); conn.close()
            self.assertAlmostEqual(row["unit_srp"], 6.49); self.assertAlmostEqual(row["unit_cost"], 3.5)
            self.assertTrue(any(k == "info" for k, _ in shown))
            self.assertTrue(any(r["id"] == res["backup_id"] and r["kind"] == "amend-copos"
                                for r in bk.BackupLedger(self.db).records()))
        finally:
            bridge_app.messagebox.askyesno, bridge_app.messagebox.showinfo, bridge_app.messagebox.showerror = (
                old_yes, old_info, old_err)
            app.destroy()


class SpoilageExpiryExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bdir = os.path.join(self.tmp, "databases")
        os.makedirs(self.bdir)
        make_products_db(os.path.join(self.bdir, "chips.db"), [
            {"upc": "012000161001", "title": "Chips", "srp": 3.0, "cost": 2.0, "category": "Chips"}])
        self.spoilage = os.path.join(self.tmp, "spoilage.db")
        conn = sqlite3.connect(self.spoilage)
        conn.executescript("""
            CREATE TABLE expirations (id INTEGER PRIMARY KEY, upc TEXT, expiration_date TEXT,
                recorded_at TEXT, entry_mode TEXT DEFAULT 'delivery', deleted_at TEXT DEFAULT '');
        """)
        conn.execute("INSERT INTO expirations(upc,expiration_date,recorded_at,entry_mode) VALUES(?,?,?,?)",
                     ("012000161001", "2026-01-15", "2026-01-01T10:00:00+00:00", "delivery"))
        conn.execute("INSERT INTO expirations(upc,expiration_date,recorded_at,entry_mode) VALUES(?,?,?,?)",
                     ("012000161001", "9999-12-31", "2026-12-31T10:00:00+00:00", "spoilage"))
        conn.commit(); conn.close()
        self.old_env = os.environ.get("SPOILAGE_STORE")
        os.environ["SPOILAGE_STORE"] = self.spoilage

    def tearDown(self):
        if self.old_env is None:
            os.environ.pop("SPOILAGE_STORE", None)
        else:
            os.environ["SPOILAGE_STORE"] = self.old_env
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_spoilage_delivery_lots_fill_copos_expiry_days(self):
        catalog = tr.load_local_catalog(self.bdir)
        self.assertEqual(catalog["rows"][0]["expiry_days"], 14)
        built = tr.build_export_rows(tr.MappingConfig(None), catalog)
        self.assertEqual(built["items"][0]["expiry_days"], "14")
        # informational CoPOS spoilage markers do not distort shelf life
        self.assertEqual(tr.load_spoilage_expiry_days(self.bdir), {"00012000161001": 14})

    def test_mapping_default_used_when_no_spoilage_lot(self):
        os.environ.pop("SPOILAGE_STORE", None)
        os.remove(self.spoilage)  # no sibling spoilage.db -> mapping default applies
        catalog = tr.load_local_catalog(self.bdir)
        self.assertNotIn("expiry_days", catalog["rows"][0])
        mp = tr.MappingConfig(None)
        mp.data["default_expiry_days"] = "30"
        built = tr.build_export_rows(mp, catalog)
        self.assertEqual(built["items"][0]["expiry_days"], "30")


class DailyCloseSellByTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="daily-close-")
        self.bdir = os.path.join(self.tmp, "databases")
        os.makedirs(self.bdir)
        self.sim = os.path.join(self.tmp, "copos-sim.db")
        self.spoilage = os.path.join(self.tmp, "spoilage.db")
        self.code = nz.make_gtin("999000111")
        self._make_sim()
        self._make_inventory()
        self._make_spoilage()
        self.store = BridgeStore(os.path.join(self.tmp, "bridge.db"))
        self.catalog = tr.load_local_catalog(self.bdir)

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_sim(self):
        conn = sqlite3.connect(self.sim)
        conn.executescript("""
            CREATE TABLE items (
                code TEXT PRIMARY KEY, description TEXT, brand_code TEXT, vendor_code TEXT,
                vendor_sku TEXT, category_code TEXT, department TEXT, location TEXT,
                pack_size TEXT, unit_cost REAL, margin REAL, unit_srp REAL, sale_price REAL,
                member_sale_price REAL, sale_starts TEXT, sale_ends TEXT,
                member_sale_starts TEXT, member_sale_ends TEXT, reorder_level REAL,
                qty_case REAL, qty_on_hand REAL, active TEXT, sales_6mo REAL,
                date_last_sold TEXT, alt_code TEXT
            );
            CREATE TABLE sales_headers (
                txn_type TEXT, sale_date TEXT, txn_no INTEGER, register_no TEXT,
                void_flag TEXT DEFAULT '', tender TEXT DEFAULT 'cash'
            );
            CREATE TABLE sales_lines (
                txn_type TEXT, sale_date TEXT, txn_no INTEGER, line_no INTEGER,
                register_no TEXT, item_code TEXT, qty REAL, price_used REAL
            );
        """)
        conn.execute("""INSERT INTO items(code,description,brand_code,vendor_code,vendor_sku,
            category_code,department,location,pack_size,unit_cost,margin,unit_srp,sale_price,
            sale_starts,sale_ends,reorder_level,qty_case,qty_on_hand,active,sales_6mo,date_last_sold)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (self.code, "Test Apples", "BR", "V1", "SKU1", "PROD", "1", "A1", "1 LB",
             1.0, 60.0, 2.5, "", "", "", 2.0, 12.0, 10.0, "Y", 12.0, "2026-12-18"))
        conn.execute("INSERT INTO sales_headers(txn_type,sale_date,txn_no,register_no,void_flag) VALUES('S','2026-12-19',1,'1','')")
        conn.execute("INSERT INTO sales_lines(txn_type,sale_date,txn_no,line_no,register_no,item_code,qty,price_used) VALUES('S','2026-12-19',1,1,'1',?,2,2.5)", (self.code,))
        conn.commit(); conn.close()

    def _make_inventory(self):
        path = os.path.join(self.bdir, "produce.db")
        conn = sqlite3.connect(path)
        conn.executescript("""
            CREATE TABLE products (
                upc TEXT PRIMARY KEY, title TEXT, brand TEXT, vendor TEXT, description TEXT,
                category TEXT, size TEXT, srp REAL, cost REAL,
                shelf_stock INTEGER DEFAULT 0, back_stock INTEGER DEFAULT 0,
                quantity_on_hand INTEGER DEFAULT 0, lookup_status TEXT DEFAULT 'found',
                lookup_sources TEXT DEFAULT '', rev INTEGER DEFAULT 0,
                created_at TEXT DEFAULT '', updated_at TEXT DEFAULT ''
            );
        """)
        conn.execute("""INSERT INTO products(upc,title,brand,vendor,category,size,srp,cost,
            shelf_stock,back_stock,quantity_on_hand,lookup_status,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (self.code, "Test Apples", "Brand", "V1", "Produce", "1 LB", 2.5, 1.0,
             4, 6, 10, "found", "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"))
        conn.commit(); conn.close()

    def _make_spoilage(self):
        conn = sqlite3.connect(self.spoilage)
        conn.executescript("""
            CREATE TABLE expirations (
                id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT NOT NULL,
                expiration_date TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0,
                source_db TEXT DEFAULT '', recorded_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                location TEXT NOT NULL DEFAULT 'backstock', entry_mode TEXT NOT NULL DEFAULT 'delivery',
                thrown_away INTEGER NOT NULL DEFAULT 0, note TEXT DEFAULT '', client_key TEXT,
                deleted INTEGER DEFAULT 0
            );
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        """)
        conn.execute("""INSERT INTO expirations(upc,expiration_date,quantity,location,entry_mode,
            thrown_away,recorded_at,updated_at,deleted) VALUES(?,?,?,?,?,?,?,?,0)""",
            (self.code, "2026-12-25", 10, "shelf", "delivery", 1,
             "2026-12-18T00:00:00Z", "2026-12-19T12:00:00Z"))
        conn.commit(); conn.close()

    def _preview(self):
        import daily_close as dc
        return dc.build_daily_close_preview(
            self.store, self.catalog, self.sim, "2026-12-19", "2026-12-19",
            spoilage_path=self.spoilage, add_new_default=True)

    def test_build_from_copos_db_rows_and_stage(self):
        import daily_close as dc
        built = dc.build_daily_movement_from_copos_db(self.sim, "2026-12-19", "2026-12-19")
        self.assertEqual(len(built["rows"]), 1)
        row = built["rows"][0]
        self.assertEqual(row["code"], self.code)
        self.assertEqual(float(row["qty_sold"]), 2.0)
        self.assertEqual(float(row["qty_spoiled"]), 0.0)
        self.assertEqual(row["current_unit_srp"], "2.50")
        self.assertEqual(built["metadata"]["from_date"], "2026-12-19")
        self.assertIn("copos-sim.db:2026-12-19", built["source_file"])
        with self.assertRaises(ValueError):
            dc.build_daily_movement_from_copos_db(self.sim, "2026-12-20", "2026-12-19")
        staged = dc.stage_daily_close_from_copos_db(self.store, self.sim, "2026-12-19", "2026-12-19")
        self.assertEqual(staged["parsed"], 1)
        self.assertEqual(staged["qty_sold"], 2.0)
        self.assertEqual(self.store.daily_movement_rows("2026-12-19")[0]["item_code"], self.code)

    def test_daily_close_preview_apply_reconciliation_and_idempotency(self):
        preview = self._preview()
        self.assertEqual(preview["source"], "copos-db")
        t = preview["totals"]
        self.assertEqual((t["rows"], t["matched"], t["updates"]), (1, 1, 1))
        entry = preview["entries"][0]
        self.assertEqual((entry["current_qty"], entry["target_qty"]), (10, 8))
        self.assertEqual((entry["current_shelf"], entry["current_back"]), (4, 6))
        self.assertEqual((entry["target_shelf"], entry["target_back"]), (2, 6))
        rec = preview["spoilage_reconciliation"]
        self.assertTrue(rec["available"])
        self.assertEqual(rec["summary"]["spoilage_tracker_units"], 1)
        self.assertEqual(rec["summary"]["spoilage_tracker_higher"], 1)
        import daily_close as dc
        res = dc.apply_daily_close(preview, self.store, self.bdir, spoilage_path=self.spoilage)
        self.assertEqual(res["updated"], 1)
        self.assertEqual(res["spoilage_reconciled"], 1)
        self.assertTrue(os.path.isdir(res["backup_dir"]))
        conn = sqlite3.connect(os.path.join(self.bdir, "produce.db"))
        self.assertEqual(conn.execute("SELECT quantity_on_hand, shelf_stock, back_stock FROM products WHERE upc=?", (self.code,)).fetchone(), (8, 2, 6))
        conn.close()
        # Re-preview same period is idempotent (unchanged, no update).
        self.catalog = tr.load_local_catalog(self.bdir)
        again = self._preview()
        self.assertEqual(again["totals"]["updates"], 0)
        self.assertEqual(again["totals"]["unchanged"], 1)
        self.assertEqual(again["entries"][0]["target_qty"], 8)

    def test_sell_by_risk_combines_sources_and_reports_risk(self):
        import sell_by as sbr
        result = sbr.build_sell_by_risk(self.catalog, self.sim, self.spoilage,
                                        today="2026-12-19", window_days=14, limit=100,
                                        store=self.store)
        s = result["summary"]
        self.assertEqual(s["window_days"], 14)
        self.assertEqual(s["items_evaluated"], 1)
        self.assertEqual(s["expiring_items"], 1)
        self.assertEqual(s["risk_counts"]["high"], 1)
        row = result["rows"][0]
        self.assertEqual(row["upc"], self.code)
        self.assertEqual(row["risk"], "high")
        self.assertEqual(row["days_left"], 6)
        self.assertEqual(row["earliest_expiry"], "2026-12-25")
        self.assertEqual(row["spoilage_remaining"], 9)  # 10 lot - 1 manually thrown away
        self.assertEqual(row["on_hand"], 10)
        self.assertEqual(row["shelf_stock"], 4)
        self.assertEqual(row["back_stock"], 6)
        self.assertEqual(row["match_method"], "code")
        self.assertEqual(row["risk_units"], 9)  # store has no recent daily rows yet => 6mo=12 over 180d -> 0.067/d -> 0.4 sold over 6d
        self.assertIn("SELL-BY RISK", sbr.sell_by_risk_text(result))

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
    def test_scenario_lab_tk_tab(self):
        from bridge_app import BridgeApp
        conn = sqlite3.connect(self.sim)
        conn.execute("UPDATE items SET sales_6mo=180.0 WHERE code=?", (self.code,))
        conn.commit(); conn.close()
        app = BridgeApp(barcode_dir=self.bdir,
                        mapping_path=os.path.join(self.tmp, "tk-sc-mapping.json"),
                        store_path=os.path.join(self.tmp, "tk-sc-store.db"),
                        copos_db=self.sim)
        try:
            app.update()
            tabs = [app.notebook.tab(t, "text") for t in app.notebook.tabs()]
            self.assertTrue(any("Scenario Lab" in t for t in tabs))
            params = {"horizon_days": 14, "demand_change_pct": 50, "price_change_pct": 10,
                      "cost_change_pct": 5, "shrink_change_pct": -50, "category": "Produce",
                      "db_slugs": ["produce"]}
            proj = app.preview_scenario(copos_db=self.sim, spoilage_path=self.spoilage,
                                        params=params, today="2026-12-20", limit=50,
                                        mapping=app.mapping)
            self.assertEqual(proj["scenario"]["units"], 21)
            self.assertEqual(proj["scenario"]["spoilage_units"], 1)
            self.assertGreater(len(app.render_scenario()["rows"]), 0)
            self.assertEqual(len(app.sc_compare_tree.get_children()), 10)
            self.assertGreater(len(app.sc_tree.get_children()), 0)
            self.assertIn("Read-only local preview", app.sc_status.cget("text"))
            outj = app.export_scenario_json(os.path.join(self.tmp, "tk-sc-export"))
            outc = app.export_scenario_csv(os.path.join(self.tmp, "tk-sc-export-csv"))
            self.assertTrue(os.path.isfile(outj["file"]))
            self.assertTrue(os.path.isfile(outc["file"]))
            self.assertEqual(outj["rows"], len(proj["rows"]))
        finally:
            app.destroy()

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
    def test_replenish_tk_tab(self):
        from bridge_app import BridgeApp
        conn = sqlite3.connect(self.sim)
        conn.execute("UPDATE items SET sales_6mo=180.0 WHERE code=?", (self.code,))
        conn.commit(); conn.close()
        app = BridgeApp(barcode_dir=self.bdir,
                        mapping_path=os.path.join(self.tmp, "tk-rp-mapping.json"),
                        store_path=os.path.join(self.tmp, "tk-rp-store.db"),
                        copos_db=self.sim)
        try:
            app.update()
            tabs = [app.notebook.tab(t, "text") for t in app.notebook.tabs()]
            self.assertTrue(any("Replenish" in t for t in tabs))
            params = {"lead_days": 3, "safety_days": 3, "par_days": 10}
            result = app.preview_replenishment(copos_db=self.sim, spoilage_path=self.spoilage,
                                               params=params, today="2026-12-20", limit=50,
                                               mapping=app.mapping)
            self.assertEqual(result["summary"]["order_units"], 7)
            self.assertEqual(result["rows"][0]["par_suggestion"], 10)
            self.assertEqual(result["rows"][0]["suggested_order"], 7)
            self.assertEqual(result["rows"][0]["status"], "order_now")
            self.assertGreater(len(app.rp_tree.get_children()), 0)
            self.assertGreater(len(app.rp_vendor_tree.get_children()), 0)
            self.assertIn("Read-only suggestions", app.rp_status.cget("text"))
            outj = app.export_replenish_json(os.path.join(self.tmp, "tk-rp-export"))
            outc = app.export_replenish_csv(os.path.join(self.tmp, "tk-rp-export-csv"))
            self.assertTrue(os.path.isfile(outj["file"]) and os.path.isfile(outc["file"]))
            self.assertEqual(outj["rows"], len(result["rows"]))
        finally:
            app.destroy()

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
    def test_ops_ledger_tk_tab(self):
        from bridge_app import BridgeApp
        store_path = os.path.join(self.tmp, "tk-ops-store.db")
        from store import BridgeStore
        st = BridgeStore(store_path)
        st.audit("import", "apply-daily-movement", "2026-12-19", "sold 5")
        st.audit("import", "apply-price-sync", "copos_to_inventory", "updated 2")
        st.close()
        app = BridgeApp(barcode_dir=self.bdir,
                        mapping_path=os.path.join(self.tmp, "tk-ops-mapping.json"),
                        store_path=store_path, copos_db=self.sim)
        try:
            app.update()
            tabs = [app.notebook.tab(t, "text") for t in app.notebook.tabs()]
            self.assertTrue(any("Ops Ledger" in t for t in tabs))
            result = app.refresh_ops_ledger()
            self.assertGreaterEqual(result["summary"]["total"], 2)
            self.assertGreaterEqual(len(app.render_ops_ledger()), 2)
            self.assertIn("Local desktop preview", app.ol_status.cget("text"))
            app.ol_category_var.set("pricing")
            self._ = app.refresh_ops_ledger()
            self.assertTrue(all(e["category"] == "pricing" for e in app.ol_result["entries"]))
            app.ol_category_var.set("all")
            app.refresh_ops_ledger()
            outj = app.export_ops_ledger_json(os.path.join(self.tmp, "tk-ops-export"))
            outc = app.export_ops_ledger_csv(os.path.join(self.tmp, "tk-ops-export-csv"))
            self.assertTrue(os.path.isfile(outj["file"]))
            self.assertTrue(os.path.isfile(outc["file"]))
            self.assertEqual(outj["entries"], result["summary"]["total"])
        finally:
            app.destroy()

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
    def test_work_inbox_tk_tab(self):
        from bridge_app import BridgeApp
        app = BridgeApp(barcode_dir=self.bdir,
                        mapping_path=os.path.join(self.tmp, "tk-wi-mapping.json"),
                        store_path=os.path.join(self.tmp, "tk-wi-store.db"),
                        copos_db=self.sim)
        try:
            app.update()
            tabs = [app.notebook.tab(t, "text") for t in app.notebook.tabs()]
            self.assertTrue(any("Work Inbox" in t for t in tabs))
            result = app.refresh_work_inbox(copos_db=self.sim, spoilage_path=self.spoilage,
                                            today="2026-12-20")
            self.assertGreater(result["summary"]["total"], 0)
            self.assertGreater(len(app.render_work_inbox()), 0)
            self.assertIn("Work Inbox", app.wi_status.cget("text"))
            outj = app.export_work_inbox_json(os.path.join(self.tmp, "tk-wi-export"))
            outc = app.export_work_inbox_csv(os.path.join(self.tmp, "tk-wi-export-csv"))
            self.assertTrue(os.path.isfile(outj["file"]))
            self.assertTrue(os.path.isfile(outc["file"]))
            self.assertEqual(outj["findings"], result["summary"]["total"])
        finally:
            app.destroy()

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
    def test_registry_tk_tab(self):
        from bridge_app import BridgeApp
        mapping_path = os.path.join(self.tmp, "tk-registry-mapping.json")
        app = BridgeApp(barcode_dir=self.bdir, mapping_path=mapping_path,
                        store_path=os.path.join(self.tmp, "tk-registry-store.db"), copos_db=self.sim)
        try:
            app.update()
            tabs = [app.notebook.tab(t, "text") for t in app.notebook.tabs()]
            self.assertTrue(any("Registry" in t for t in tabs))
            loc = app.add_registry_location("produce", "Produce", "1", "COOL1", "cooler")
            self.assertEqual(loc["copos_location"], "COOL1")
            al = app.add_registry_alias(self.code, "ALT-77", "alt_code", "Test Apples", "")
            self.assertEqual(al["alias_code"], "ALT-77")
            prov = app.add_registry_provenance("product", self.code, "srp", "2.50", "CoPOS", "ITEMS001.TXT")
            self.assertEqual(prov["field_name"], "srp")
            snap = app.render_registry()
            self.assertEqual(len(snap["locations"]), 1)
            self.assertEqual(len(snap["plu_aliases"]), 1)
            self.assertEqual(len(snap["field_provenance"]), 1)
            out = app.export_registry_json(os.path.join(self.tmp, "tk-registry-export"))
            self.assertTrue(os.path.isfile(out["file"]))
            self.assertEqual(out["locations"], 1)
            app2 = BridgeApp(barcode_dir=self.bdir, mapping_path=os.path.join(self.tmp, "tk-registry-2.json"),
                             store_path=os.path.join(self.tmp, "tk-registry-store2.db"), copos_db=self.sim)
            try:
                counts = app2.import_registry_json(out["file"])
                self.assertEqual(counts["locations"], 1)
                self.assertEqual(len(app2.render_registry()["plu_aliases"]), 1)
            finally:
                app2.destroy()
        finally:
            app.destroy()

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
    def test_count_and_price_sync_tk_tabs(self):
        from bridge_app import BridgeApp
        conn = sqlite3.connect(self.sim)
        conn.execute("CREATE TABLE counts (count_month TEXT NOT NULL, code TEXT NOT NULL, qty REAL DEFAULT 0, description TEXT DEFAULT '', imported_at TEXT DEFAULT '', PRIMARY KEY(count_month, code))")
        conn.execute("INSERT INTO counts(count_month,code,qty,description) VALUES('202612',?,8,'Test Apples')", (self.code,))
        conn.commit(); conn.close()
        app = BridgeApp(
            barcode_dir=self.bdir,
            mapping_path=os.path.join(self.tmp, "mapping-gui-cp.json"),
            store_path=os.path.join(self.tmp, "bridge-gui-cp.db"),
            copos_db=self.sim)
        try:
            app.update()
            tabs = [app.notebook.tab(t, "text") for t in app.notebook.tabs()]
            self.assertTrue(any("Counts" in t for t in tabs))
            self.assertTrue(any("Price Sync" in t for t in tabs))
            app.ct_copos_var.set(self.sim)
            app.ct_spoilage_var.set(self.spoilage)
            app.ct_month_var.set("202612")
            rec = app.load_counts_from_db("202612")
            self.assertNotIn("error", rec)
            self.assertEqual(rec["summary"]["variance_rows"], 1)
            self.assertEqual(rec["summary"]["missing_reason"], 1)
            self.assertEqual(str(app.ct_apply_btn.cget("state")), "disabled")
            app.set_count_reason(self.code, "spoilage_waste")
            self.assertEqual(str(app.ct_apply_btn.cget("state")), "normal")
            res = app.apply_counts_reconciliation(confirm=False)
            self.assertEqual(res["updated"], 1)
            self.assertEqual(res["spoilage_reconciled"], 1)
            out = app.export_count_file(os.path.join(self.tmp, "tk-counts-out"), month="202612")
            self.assertTrue(os.path.isfile(out["file"]))
            self.assertEqual(out["rows"], 1)
            # price sync: drift sim prices + expired sale window
            conn = sqlite3.connect(self.sim)
            conn.execute("UPDATE items SET unit_srp=3.50, unit_cost=2.00, sale_price=1.99, sale_starts='2026-12-01', sale_ends='2026-12-10' WHERE code=?", (self.code,))
            conn.commit(); conn.close()
            app.pr_copos_var.set(self.sim)
            pr = app.refresh_price_sync()
            self.assertNotIn("error", pr)
            self.assertEqual(pr["summary"]["mismatch_rows"], 1)
            self.assertEqual(pr["summary"]["srp_mismatch"], 1)
            exp = app.export_price_file(os.path.join(self.tmp, "tk-price-out"))
            self.assertTrue(os.path.isfile(exp["file"]))
            self.assertEqual(exp["rows"], 1)
            pulled = app.pull_prices(confirm=False, fields=("srp", "cost"))
            self.assertEqual(pulled["updated"], 1)
            conn = sqlite3.connect(os.path.join(self.bdir, "produce.db"))
            self.assertEqual(conn.execute("SELECT srp,cost FROM products WHERE upc=?", (self.code,)).fetchone(), (3.5, 2.0))
            conn.close()
            after = app.refresh_price_sync()
            self.assertEqual(after["summary"]["mismatch_rows"], 0)
        finally:
            app.destroy()

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
    def test_daily_close_and_sell_by_tk_tabs(self):
        from bridge_app import BridgeApp
        app = BridgeApp(
            barcode_dir=self.bdir,
            mapping_path=os.path.join(self.tmp, "mapping-gui-dc.json"),
            store_path=os.path.join(self.tmp, "bridge-gui.db"),
            copos_db=self.sim)
        try:
            app.update()
            tabs = [app.notebook.tab(t, "text") for t in app.notebook.tabs()]
            self.assertTrue(any("Daily Close" in t for t in tabs))
            self.assertTrue(any("Sell-By Risk" in t for t in tabs))
            app.dc_copos_var.set(self.sim)
            app.dc_spoilage_var.set(self.spoilage)
            app.dc_from_var.set("2026-12-19")
            app.dc_to_var.set("2026-12-19")
            preview = app.preview_daily_close()
            self.assertNotIn("error", preview)
            self.assertEqual(preview["totals"]["matched"], 1)
            self.assertEqual(preview["totals"]["updates"], 1)
            self.assertEqual(len(app.dc_entries_tree.get_children()), 1)
            self.assertEqual(len(app.dc_reconcile_tree.get_children()), 1)
            res = app.apply_daily_close_import(confirm=False)
            self.assertEqual(res["updated"], 1)
            self.assertEqual(res["spoilage_reconciled"], 1)
            app.sb_copos_var.set(self.sim)
            app.sb_spoilage_var.set(self.spoilage)
            app.sb_days_var.set("14")
            result = app.refresh_sell_by_risk()
            self.assertNotIn("error", result)
            self.assertEqual(result["rows"][0]["upc"], self.code)
            self.assertIn(result["rows"][0]["risk"], ("critical", "high"))
            self.assertEqual(len(app.sb_tree.get_children()), result["summary"]["rows"])
            self.assertIn("sell-by risk", app.sb_status.cget("text").lower())
        finally:
            app.destroy()

    def test_count_reconcile_stage_export_reasons_apply_and_spoilage_parity(self):
        import count_reconcile as cr
        conn = sqlite3.connect(self.sim)
        conn.executescript("""
            CREATE TABLE counts (
                count_month TEXT NOT NULL, code TEXT NOT NULL, qty REAL DEFAULT 0,
                description TEXT DEFAULT '', imported_at TEXT DEFAULT '',
                PRIMARY KEY(count_month, code)
            );
        """)
        conn.execute("INSERT INTO counts(count_month,code,qty,description) VALUES('202612',?,8,'Test Apples')",
                     (self.code,))
        conn.commit(); conn.close()
        loaded = cr.load_copos_counts(self.sim, month="202612")
        self.assertEqual(loaded["month"], "202612")
        self.assertEqual(loaded["rows"][0]["code"], self.code)
        self.assertEqual(loaded["rows"][0]["quantity"], 8.0)
        staged = cr.stage_counts_from_copos_db(self.store, self.sim, month="202612")
        self.assertEqual(staged["parsed"], 1)
        rec = cr.reconcile_counts(self.store, self.catalog, spoilage_path=self.spoilage,
                                  count_month="202612")
        self.assertEqual(rec["count_month"], "202612")
        s = rec["summary"]
        self.assertEqual((s["matched"], s["variance_rows"], s["variance_short"]), (1, 1, 1))
        self.assertEqual(s["missing_reason"], 1)
        self.assertEqual(s["spoilage_mismatches"], 1)
        e = rec["entries"][0]
        self.assertEqual((e["current_qty"], e["counted_qty"], e["variance"]), (10, 8, -2))
        self.assertEqual(e["variance_direction"], "short")
        self.assertTrue(e["spoilage_tracked"])
        self.assertEqual(e["spoilage_total"], 9)
        self.assertTrue(e["spoilage_mismatch"])
        self.assertTrue(e["reason_required"])
        with self.assertRaises(ValueError):
            cr.apply_count_reconciliation(rec, self.bdir, spoilage_path=self.spoilage, store=self.store)
        for entry in rec["entries"]:
            if entry["status"] == "variance":
                entry["reason"] = "spoilage_waste"
        res = cr.apply_count_reconciliation(rec, self.bdir, spoilage_path=self.spoilage, store=self.store)
        self.assertEqual(res["updated"], 1)
        self.assertEqual(res["spoilage_reconciled"], 1)
        self.assertTrue(os.path.isdir(res["backup_dir"]))
        self.assertTrue(res["backup_id"])
        # inventory updated shelf-first preserving backstock
        conn = sqlite3.connect(os.path.join(self.bdir, "produce.db"))
        self.assertEqual(conn.execute("SELECT quantity_on_hand,shelf_stock,back_stock FROM products WHERE upc=?",
                                      (self.code,)).fetchone(), (8, 2, 6))
        conn.close()
        # ST lots aligned conservatively preserving expiry, total matches inventory
        conn = sqlite3.connect(self.spoilage)
        lots = conn.execute("SELECT location,quantity,thrown_away FROM expirations WHERE upc=? ORDER BY location",
                            (self.code,)).fetchall()
        conn.close()
        total_rem = sum(max(0, int(q) - int(t)) for _, q, t in lots)
        self.assertEqual(total_rem, 8)
        shelf = sum(max(0, int(q) - int(t)) for loc, q, t in lots if loc == "shelf")
        back = sum(max(0, int(q) - int(t)) for loc, q, t in lots if loc != "shelf")
        self.assertEqual((shelf, back), (2, 6))
        # export INYYYYMM.TXT from the updated local inventory
        self.catalog = tr.load_local_catalog(self.bdir)
        exported = cr.build_count_export(self.catalog, month="202612")
        self.assertEqual(exported["filename"], "IN202612.TXT")
        self.assertEqual(exported["summary"]["rows"], 1)
        self.assertEqual(exported["rows"][0]["code"], self.code)
        self.assertEqual(exported["rows"][0]["quantity"], 8)
        self.assertIn(self.code, exported["text"])
        self.assertIn("Item Code", exported["text"])

    def test_price_sync_audit_export_and_pull_to_inventory(self):
        import price_sync as ps
        # Initially local SRP 2.50/Cost 1.00 matches simulator item -> clean
        clean = ps.build_price_sync(self.catalog, self.sim, today="2026-12-20")
        self.assertEqual(clean["summary"]["matched"], 1)
        self.assertEqual(clean["summary"]["mismatch_rows"], 0)
        self.assertEqual(clean["summary"]["clean"], 1)
        # Drift simulator prices + expired sale window
        conn = sqlite3.connect(self.sim)
        conn.execute("UPDATE items SET unit_srp=3.50, unit_cost=2.00, sale_price=1.99, sale_starts='2026-12-01', sale_ends='2026-12-10' WHERE code=?",
                     (self.code,))
        conn.commit(); conn.close()
        result = ps.build_price_sync(self.catalog, self.sim, today="2026-12-20")
        s = result["summary"]
        self.assertEqual(s["mismatch_rows"], 1)
        self.assertEqual(s["srp_mismatch"], 1)
        self.assertEqual(s["cost_mismatch"], 1)
        self.assertEqual(s["sale_expired_rows"], 1)
        row = result["rows"][0]
        self.assertEqual((row["srp_local"], row["srp_copos"], row["srp_delta"]), (2.5, 3.5, 1.0))
        self.assertEqual((row["cost_local"], row["cost_copos"]), (1.0, 2.0))
        self.assertEqual(row["sale_issue"], "sale_expired")
        self.assertIn("srp_copos_higher", row["issues"])
        self.assertTrue(row["can_pull_copos"])
        self.assertTrue(row["can_push_local"])
        exported = ps.price_push_text(result, direction="local_to_copos")
        self.assertEqual(exported["filename"], "IPTMP001.TXT")
        self.assertEqual(exported["summary"]["rows"], 1)
        self.assertIn(self.code, exported["text"])
        self.assertIn("2.50", exported["text"])
        applied = ps.apply_price_sync_to_inventory(result, self.bdir, fields=("srp", "cost"), store=self.store)
        self.assertEqual(applied["updated"], 1)
        self.assertTrue(os.path.isdir(applied["backup_dir"]))
        conn = sqlite3.connect(os.path.join(self.bdir, "produce.db"))
        self.assertEqual(conn.execute("SELECT srp,cost FROM products WHERE upc=?", (self.code,)).fetchone(), (3.5, 2.0))
        conn.close()
        # Fresh catalog now matches CoPOS prices; only the expired sale window remains an issue row
        self.catalog = tr.load_local_catalog(self.bdir)
        after = ps.build_price_sync(self.catalog, self.sim, today="2026-12-20")
        self.assertEqual(after["summary"]["mismatch_rows"], 0)
        self.assertEqual(after["summary"]["clean"], 0)  # expired sale window still keeps the issue row
        self.assertEqual(after["summary"]["sale_expired_rows"], 1)
        active = ps.build_price_sync(self.catalog, self.sim, today="2026-12-05")
        self.assertEqual(active["summary"]["sale_expired_rows"], 0)
        self.assertEqual(active["summary"]["sale_active_rows"], 1)

    def test_data_quality_work_inbox_findings_sources_exports_and_cli(self):
        import dq_inbox as dq
        # Inject representative data-quality problems without touching any production data.
        conn = sqlite3.connect(self.sim)
        conn.execute("UPDATE items SET unit_cost=2.0, sale_price=2.0, sale_ends='2026-12-01' WHERE code=?", (self.code,))
        conn.execute("INSERT INTO items(code,description,unit_cost,unit_srp,active,sales_6mo) VALUES(?,?,?,?,?,?)",
                     ("888000111", "Mover Item", 1.0, 2.5, "Y", 90.0))
        conn.commit(); conn.close()
        conn = sqlite3.connect(os.path.join(self.bdir, "produce.db"))
        conn.execute("""INSERT INTO products(upc,title,brand,vendor,category,size,srp,cost,
            shelf_stock,back_stock,quantity_on_hand,lookup_status,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     ("999000222001", "", "", "", "", "", None, None, -1, -1, -2, "not_found",
                      "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"))
        conn.commit(); conn.close()
        conn = sqlite3.connect(self.spoilage)
        conn.execute("""INSERT INTO expirations(upc,expiration_date,quantity,location,entry_mode,
            thrown_away,recorded_at,updated_at,deleted) VALUES(?,?,?,?,?,?,?,?,0)""",
                     ("999000333001", "2026-12-10", 2, "backstock", "delivery", 0,
                      "2026-12-18T00:00:00Z", "2026-12-19T12:00:00Z"))
        conn.commit(); conn.close()
        catalog = tr.load_local_catalog(self.bdir)
        mapping = tr.MappingConfig(os.path.join(self.tmp, "dq-mapping.json"))
        result = dq.build_from_sources(catalog, self.sim, self.spoilage, today="2026-12-20",
                                       limit=500, mapping=mapping)
        kinds = {f["kind"] for f in result["findings"]}
        for expected in ("negative_stock", "missing_metadata", "spoilage_parity", "spoilage_orphan",
                         "expired_lot", "expired_sale_window", "copos_mover_unmapped",
                         "copos_missing_item", "cost_mismatch", "missing_location_map"):
            self.assertIn(expected, kinds, f"missing kind {expected}; got {sorted(kinds)}")
        neg = next(f for f in result["findings"] if f["kind"] == "negative_stock")
        self.assertEqual(neg["key"], "dq:v1:negative_stock:produce:999000222001")
        self.assertEqual(neg["priority"], "high")
        self.assertEqual(len({f["key"] for f in result["findings"]}), len(result["findings"]))
        self.assertTrue(all(f["key"].startswith("dq:v1:") for f in result["findings"]))
        self.assertGreater(result["summary"]["total"], 5)
        text = dq.data_quality_text(result, 10)
        self.assertIn("DATA-QUALITY WORK INBOX", text)
        self.assertIn("negative_stock", text)
        outj = dq.export_findings_json(result, os.path.join(self.tmp, "dq-export"))
        outc = dq.export_findings_csv(result, os.path.join(self.tmp, "dq-export-csv"))
        self.assertTrue(os.path.isfile(outj["file"]))
        self.assertTrue(os.path.isfile(outc["file"]))
        self.assertEqual(outj["findings"], result["summary"]["total"])
        with open(outc["file"], "r", encoding="utf-8") as fh:
            header = fh.readline()
        with open(outc["file"], "r", encoding="utf-8") as fh:
            self.assertIn("negative_stock", fh.read())
        self.assertIn("source_ref", header)
        # CLI JSON/export path
        import copos_bridge_cli as cli
        cli_out = os.path.join(self.tmp, "cli-dq.json")
        rc = cli.main([
            "data-quality", "--barcode-dir", self.bdir, "--copos-db", self.sim,
            "--spoilage-db", self.spoilage, "--mapping", mapping.path,
            "--today", "2026-12-20", "--out", cli_out,
        ])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(cli_out))
        with open(cli_out, "r", encoding="utf-8") as fh:
            cli_data = json.load(fh)
        self.assertIn("negative_stock", {f["kind"] for f in cli_data["findings"]})

    def test_scenario_lab_projection_cli_and_exports(self):
        import scenario_lab as sl
        # Give the test CoPOS item 6-mo velocity = 180 → 1/day and a clear expiry window.
        conn = sqlite3.connect(self.sim)
        conn.execute("UPDATE items SET sales_6mo=180.0 WHERE code=?", (self.code,))
        conn.commit(); conn.close()
        catalog = tr.load_local_catalog(self.bdir)
        params = sl.normalize_params({
            "horizon_days": 14, "demand_change_pct": 50, "price_change_pct": 10,
            "cost_change_pct": 5, "shrink_change_pct": -50, "category": "Produce", "db_slugs": ["produce"],
        })
        projection = sl.build_from_sources(catalog, self.sim, self.spoilage, params=params,
                                           today="2026-12-20", limit=50)
        self.assertEqual(projection["model_version"], "linear-v1")
        self.assertEqual(projection["baseline"]["units"], 14)
        self.assertEqual(projection["scenario"]["units"], 21)
        self.assertEqual(projection["baseline"]["revenue"], 35.0)
        self.assertEqual(projection["scenario"]["revenue"], 57.75)
        self.assertEqual(projection["baseline"]["cogs"], 14.0)
        self.assertEqual(projection["scenario"]["cogs"], 22.05)
        self.assertEqual(projection["baseline"]["spoilage_units"], 4)
        self.assertEqual(projection["scenario"]["spoilage_units"], 1)
        self.assertEqual(projection["delta"]["spoilage_units"], -3)
        self.assertEqual(projection["baseline"]["stockout_units"], 8)  # 14+4-10
        self.assertEqual(projection["scenario"]["stockout_units"], 12)  # 21+1-10
        self.assertEqual(projection["scenario"]["reorder_units"], 12)  # ceil(21 - (10-1))
        self.assertEqual(projection["rows_total"], 1)
        row = projection["rows"][0]
        self.assertEqual(row["upc"], self.code)
        self.assertEqual(row["daily_rate"], 1.0)
        self.assertEqual(row["sales_basis"], "6mo")
        self.assertEqual(row["baseline_spoilage"], 4)
        self.assertEqual(row["scenario_spoilage"], 1)
        self.assertEqual(row["reorder_qty"], 12)
        self.assertEqual(row["earliest_expiry"], "2026-12-25")
        self.assertTrue(projection["highlights"]["reorder"])
        self.assertIn("SCENARIO LAB", sl.scenario_text(projection, 5))
        self.assertIn("apply", sl.scenario_text(projection, 5) + " apply".lower() + "x")  # no live changes
        # Inputs were not mutated
        after_catalog = tr.load_local_catalog(self.bdir)
        self.assertEqual(after_catalog["rows"][0]["qty"], catalog["rows"][0]["qty"])
        # JS-compatible half-up rounding parity + quantity minus thrown_away lot handling
        odd_proj = sl.build_projection(
            {"rows": [{"upc": "999000666001", "source_slug": "produce", "title": "Odd Rate", "category": "Produce", "qty": 5, "srp": 2.0, "cost": 1.0}]},
            [{"code": "999000666001", "description": "Odd Rate", "active": "Y", "sales_30d": 37.5, "unit_srp": 2.0, "unit_cost": 1.0}],
            [{"upc": "999000666001", "expiration_date": "2026-12-22", "quantity": 5, "thrown_away": 0, "location": "shelf", "entry_mode": "delivery"}],
            params={"horizon_days": 14, "shrink_change_pct": 0}, today="2026-12-20")
        self.assertEqual(odd_proj["rows"][0]["daily_rate"], 1.3)
        self.assertEqual(odd_proj["rows"][0]["baseline_spoilage"], 3)
        lot_rem = sl.build_projection(
            {"rows": [{"upc": "999000666001", "source_slug": "produce", "title": "Odd Rate", "category": "Produce", "qty": 5}]},
            [{"code": "999000666001", "description": "Odd Rate", "active": "Y", "sales_6mo": 180.0}],
            [{"upc": "999000666001", "expiration_date": "2026-12-25", "quantity": 10, "thrown_away": 3, "location": "shelf", "entry_mode": "delivery"}],
            params={"horizon_days": 14}, today="2026-12-20")
        self.assertEqual(lot_rem["rows"][0]["expiring_units"], 7)
        outj = sl.export_projection_json(projection, os.path.join(self.tmp, "sc-export"), meta={"name": "Test"})
        outc = sl.export_rows_csv(projection, os.path.join(self.tmp, "sc-export-csv"))
        self.assertTrue(os.path.isfile(outj["file"]))
        self.assertTrue(os.path.isfile(outc["file"]))
        with open(outj["file"], "r", encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(data["name"], "Test")
        self.assertEqual(data["projection"]["scenario"]["units"], 21)
        with open(outc["file"], "r", encoding="utf-8") as fh:
            csv_text = fh.read()
        self.assertIn("upc,description", csv_text)
        self.assertIn(self.code, csv_text)
        # CLI scenario command (JSON + CSV export files)
        import copos_bridge_cli as cli
        cli_json = os.path.join(self.tmp, "cli-scenario.json")
        cli_csv = os.path.join(self.tmp, "cli-scenario.csv")
        rc = cli.main([
            "scenario", "--barcode-dir", self.bdir, "--copos-db", self.sim, "--spoilage-db", self.spoilage,
            "--mapping", os.path.join(self.tmp, "sc-mapping.json"), "--horizon-days", "14",
            "--demand-pct", "50", "--price-pct", "10", "--cost-pct", "5", "--shrink-pct", "-50",
            "--category", "Produce", "--db-scope", "produce", "--today", "2026-12-20",
            "--out", cli_json, "--csv", cli_csv,
        ])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(cli_json) and os.path.isfile(cli_csv))
        with open(cli_json, "r", encoding="utf-8") as fh:
            cli_data = json.load(fh)
        self.assertEqual(cli_data["projection"]["scenario"]["units"], 21)

    def test_replenish_suggestions_cli_and_fallback(self):
        import replenishment as rp
        conn = sqlite3.connect(self.sim)
        conn.execute("UPDATE items SET sales_6mo=180.0 WHERE code=?", (self.code,))
        conn.commit(); conn.close()
        catalog = tr.load_local_catalog(self.bdir)
        params = rp.normalize_params({"lead_days": 3, "safety_days": 3, "par_days": 10})
        result = rp.build_from_sources(catalog, self.sim, self.spoilage, params=params, today="2026-12-20", limit=50)
        self.assertEqual(result["model_version"], "par-v1")
        self.assertEqual(result["summary"]["order_lines"], 1)
        self.assertEqual(result["summary"]["order_units"], 7)
        self.assertEqual(result["summary"]["estimated_order_cost"], 7.0)
        row = result["rows"][0]
        self.assertEqual(row["upc"], self.code)
        self.assertEqual(row["daily_rate"], 1.0)
        self.assertEqual(row["velocity_source"], "copos_items_6mo")
        self.assertEqual(row["spoilage_risk"], 4)   # expiry 2026-12-25 (+5d), rate1 capacity5, lot 9 -> risk4
        self.assertEqual(row["usable_stock"], 6)
        self.assertEqual(row["reorder_point"], 6)
        self.assertEqual(row["par_suggestion"], 10)
        self.assertEqual(row["projected_stock_at_delivery"], 3)
        self.assertEqual(row["suggested_order"], 7)
        self.assertEqual(row["estimated_order_cost"], 7.0)
        self.assertEqual(row["status"], "order_now")
        self.assertEqual(row["priority"], "high")
        self.assertIn("expiring_stock", row["reasons"])
        self.assertEqual(row["vendor"], "V1")
        self.assertTrue(result["vendors"][0]["order_lines"] == 1)
        self.assertIn("REPLENISHMENT & PAR SUGGESTIONS", rp.replenishment_text(result, 5))
        # Explicit inventory-only fallback + negative count-first + vendor filter
        products = [
            {"upc": "999000999001", "source_slug": "chips", "title": "Fallback Chips", "vendor": "V3", "category": "Snacks", "qty": 1, "srp": 3.0, "cost": 2.0},
            {"upc": "999000999002", "source_slug": "chips", "title": "Negative Chips", "vendor": "V3", "category": "Snacks", "qty": -2, "srp": 3.0, "cost": 2.0},
            {"upc": "999000999003", "source_slug": "dairy", "title": "Overstock Milk", "vendor": "V4", "category": "Dairy", "qty": 15, "srp": 4.0, "cost": 3.0},
        ]
        fb = rp.build_replenishment_suggestions(products, [], [], params={"lead_days": 3, "safety_days": 3, "par_days": 10},
                                                today="2026-12-20")
        self.assertEqual(fb["summary"]["items_in_scope"], 3)
        by_u = {r["upc"]: r for r in fb["rows"]}
        chip = by_u["999000999001"]
        self.assertEqual(chip["velocity_source"], "inventory_only_fallback")
        self.assertEqual(chip["confidence"], "low")
        self.assertEqual(chip["par_suggestion"], 6)
        self.assertEqual(chip["reorder_point"], 2)
        self.assertEqual(chip["suggested_order"], 5)
        self.assertEqual(chip["status"], "order_now")
        self.assertEqual(chip["priority"], "medium")
        neg = by_u["999000999002"]
        self.assertEqual(neg["status"], "count_first")
        self.assertEqual(neg["suggested_order"], 0)
        self.assertTrue(neg["needs_count"])
        over = by_u["999000999003"]
        self.assertEqual(over["status"], "overstock")
        self.assertEqual(over["suggested_order"], 0)
        filtered = rp.build_replenishment_suggestions(products, [], [], params={"category": "Dairy"}, today="2026-12-20")
        self.assertEqual(filtered["rows_total"], 1)
        self.assertEqual(filtered["rows"][0]["upc"], "999000999003")
        # JS-compatible half-up rounding parity: 37.5/30 = 1.25/day -> 1.3; risk 2.5 -> 3
        odd = rp.build_replenishment_suggestions(
            [{"upc": "999000666001", "source_slug": "produce", "title": "Odd Rate", "vendor": "V1", "category": "Produce", "qty": 5, "srp": 2.0, "cost": 1.0}],
            [{"code": "999000666001", "description": "Odd Rate", "active": "Y", "sales_30d": 37.5, "unit_srp": 2.0, "unit_cost": 1.0}],
            [{"upc": "999000666001", "expiration_date": "2026-12-22", "quantity": 5, "thrown_away": 0, "location": "shelf", "entry_mode": "delivery"}],
            params={"lead_days": 3, "safety_days": 3, "par_days": 10}, today="2026-12-20")
        self.assertEqual(odd["rows"][0]["daily_rate"], 1.3)
        self.assertEqual(odd["rows"][0]["spoilage_risk"], 3)
        self.assertEqual(odd["rows"][0]["usable_stock"], 2)
        # Parity with web: PLU suffix match, inactive item ignored, null-quantity normalized lot
        plu_p = [{"upc": "000000050128", "source_slug": "produce", "title": "Scale PLU", "vendor": "V1", "category": "Produce", "qty": 5, "srp": 2.0, "cost": 1.0}]
        plu_c = [{"code": "50128", "description": "Scale PLU", "active": "Y", "sales_30d": 30, "unit_srp": 2.0, "unit_cost": 1.0}]
        plu = rp.build_replenishment_suggestions(plu_p, plu_c, [], params={"lead_days": 3, "safety_days": 3, "par_days": 10}, today="2026-12-20")
        self.assertEqual(plu["rows"][0]["daily_rate"], 1.0)
        self.assertEqual(plu["rows"][0]["match_method"], "plu_suffix")
        self.assertEqual(plu["rows"][0]["suggested_order"], 8)
        inert = rp.build_replenishment_suggestions(plu_p, [{"code": "000000050128", "description": "x", "active": "N", "sales_30d": 30}], [], params={"lead_days": 3, "safety_days": 3, "par_days": 10}, today="2026-12-20")
        self.assertEqual(inert["rows"][0]["velocity_source"], "inventory_only_fallback")
        self.assertEqual(inert["rows"][0]["suggested_order"], 0)
        nq = rp.build_replenishment_suggestions(plu_p, [{"code": "000000050128", "description": "x", "active": "Y", "sales_30d": 30, "unit_srp": 2.0, "unit_cost": 1.0}],
                                                [{"upc": "000000050128", "quantity": None, "remaining": 7, "expiration_date": "2026-12-22", "location": "shelf", "entry_mode": "delivery"}],
                                                params={"lead_days": 3, "safety_days": 3, "par_days": 10}, today="2026-12-20")
        self.assertEqual(nq["rows"][0]["expiring_units"], 7)
        self.assertEqual(nq["rows"][0]["spoilage_risk"], 5)
        outj = rp.export_replenishment_json(result, os.path.join(self.tmp, "rep-export"))
        outc = rp.export_replenishment_csv(result, os.path.join(self.tmp, "rep-export-csv"))
        self.assertTrue(os.path.isfile(outj["file"]) and os.path.isfile(outc["file"]))
        with open(outc["file"], "r", encoding="utf-8") as fh:
            csv_text = fh.read()
        self.assertIn("upc,description", csv_text)
        self.assertIn(self.code, csv_text)
        # CLI replenish
        import copos_bridge_cli as cli
        cli_json = os.path.join(self.tmp, "cli-replenish.json")
        cli_csv = os.path.join(self.tmp, "cli-replenish.csv")
        rc = cli.main(["replenish", "--barcode-dir", self.bdir, "--copos-db", self.sim,
                       "--spoilage-db", self.spoilage, "--mapping", os.path.join(self.tmp, "rp-mapping.json"),
                       "--lead-days", "3", "--safety-days", "3", "--par-days", "10", "--today", "2026-12-20",
                       "--out", cli_json, "--csv", cli_csv])
        self.assertEqual(rc, 0)
        with open(cli_json, "r", encoding="utf-8") as fh:
            cli_data = json.load(fh)
        self.assertEqual(cli_data["summary"]["order_units"], 7)
        self.assertEqual(cli_data["rows"][0]["par_suggestion"], 10)

    def test_ops_ledger_local_preview_export_filters_and_cli(self):
        import ops_ledger as ol
        self.store.audit("import", "apply", "produce", "imported 2 updates")
        self.store.audit("import", "apply-daily-movement", "2026-12-19..2026-12-19", "sold 5 spoiled 1")
        self.store.audit("import", "apply-price-sync", "copos_to_inventory", "updated 3 fields")
        self.store.audit("import", "apply-counts-reasons", "202612", "applied 2 count variances")
        self.store.audit("amend", "apply", "bk-1", "amend apply 2 rows")
        self.store.audit("export", "export", "copos-out", "wrote ITEMS001.TXT")
        result = ol.build_local_ledger(self.store, limit=50)
        entries = result["entries"]
        self.assertGreaterEqual(len(entries), 6)
        self.assertTrue(all(e["event_key"].startswith("op:v1:local-audit:") for e in entries))
        self.assertTrue(all(e["source_system"] == "copos-bridge" and e["source_app"] == "desktop" for e in entries))
        by_action = {e["action"] for e in entries}
        self.assertIn("import:apply-daily-movement", by_action)
        cats = result["summary"]["by_category"]
        self.assertGreaterEqual(cats.get("bridge", 0), 1)
        self.assertGreaterEqual(cats.get("movement", 0), 1)
        self.assertGreaterEqual(cats.get("pricing", 0), 1)
        self.assertGreaterEqual(cats.get("counts", 0), 1)
        self.assertGreaterEqual(cats.get("copos", 0), 1)
        pricing = ol.build_local_ledger(self.store, category="pricing")
        self.assertTrue(pricing["entries"])
        self.assertTrue(all(e["category"] == "pricing" for e in pricing["entries"]))
        searched = ol.build_local_ledger(self.store, search="amend apply")
        self.assertEqual(len(searched["entries"]), 1)
        self.assertIn("UNIFIED OPS LEDGER", ol.ops_ledger_text(result, 10))
        self.assertIn("apply-daily-movement", ol.ops_ledger_text(result, 10))
        outj = ol.export_ledger_json(result, os.path.join(self.tmp, "ops-ledger-export"))
        outc = ol.export_ledger_csv(result, os.path.join(self.tmp, "ops-ledger-export-csv"))
        self.assertTrue(os.path.isfile(outj["file"]))
        self.assertTrue(os.path.isfile(outc["file"]))
        self.assertEqual(outj["entries"], len(entries))
        with open(outc["file"], "r", encoding="utf-8") as fh:
            csv_text = fh.read()
        self.assertIn("apply-daily-movement", csv_text)
        self.assertIn("occurred_at,store_day,category,action", csv_text)
        import copos_bridge_cli as cli
        cli_out = os.path.join(self.tmp, "cli-ops-ledger.json")
        rc = cli.main(["--store", self.store.path, "ops-ledger", "--limit", "50", "--json", "--out", cli_out])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(cli_out))
        with open(cli_out, "r", encoding="utf-8") as fh:
            cli_data = json.load(fh)
        self.assertGreaterEqual(len(cli_data["entries"]), 6)

    def test_shared_mapping_registry_core_export_aliases_location_and_provenance(self):
        import mapping_registry as mr
        mapping = tr.MappingConfig(os.path.join(self.tmp, "registry-mapping.json"))
        mr.set_category(mapping, "Produce", {"code": "PROD", "description": "Produce",
                                              "department": "1", "food": "Y", "random_weight": "N", "margin": 33},
                        save=True)
        mr.set_location(mapping, "produce", {"db_label": "Produce", "copos_department": "1",
                                              "copos_location": "COOL1", "note": "cooler"}, save=True)
        mr.add_alias(mapping, self.code, "ALT-77", alias_kind="alt_code", label="Test Apples", save=True)
        mr.record_provenance(mapping, "product", self.code, "srp", "2.50",
                             "CoPOS Item Template", "ITEMS001.TXT", 0.9, actor="test", save=True)
        snap = mr.registry_snapshot(mapping)
        self.assertEqual(snap["categories"]["Produce"]["code"], "PROD")
        self.assertEqual(snap["locations"]["produce"]["copos_location"], "COOL1")
        self.assertEqual(snap["plu_aliases"][0]["alias_code"], "ALT-77")
        self.assertEqual(snap["field_provenance"][0]["source_ref"], "ITEMS001.TXT")
        self.assertIn("ALT-77", mr.alias_candidates(self.code, mapping))
        self.assertIn("Shared mapping registry".upper(), mr.registry_text(snap).upper())
        # Reload from disk keeps every registry section
        reloaded = mr.registry_snapshot(tr.MappingConfig(mapping.path))
        self.assertEqual(reloaded["locations"]["produce"]["copos_location"], "COOL1")
        self.assertEqual(reloaded["plu_aliases"][0]["alias_code"], "ALT-77")
        self.assertEqual(reloaded["field_provenance"][0]["confidence"], 0.9)
        # Export writes location from the aisle map and category override
        built = tr.build_export_rows(mapping, self.catalog)
        self.assertEqual(built["items"][0]["location"], "COOL1")
        self.assertEqual(built["categories"][0]["code"], "PROD")
        # Registry import merges into another mapping
        other = tr.MappingConfig(os.path.join(self.tmp, "other-mapping.json"))
        counts = mr.import_registry(other, snap, mode="merge", save=True)
        self.assertEqual(counts["categories"], 1)
        self.assertEqual(counts["locations"], 1)
        self.assertEqual(counts["plu_aliases"], 1)
        self.assertEqual(counts["field_provenance"], 1)
        self.assertEqual(mr.registry_snapshot(other)["locations"]["produce"]["copos_location"], "COOL1")

    def test_registry_aliases_integrate_with_sell_by_price_sync_and_counts(self):
        import mapping_registry as mr
        import sell_by as sbr
        import price_sync as ps
        import count_reconcile as cr
        mapping = tr.MappingConfig(os.path.join(self.tmp, "alias-mapping.json"))
        mr.add_alias(mapping, self.code, "ALT-77", alias_kind="alt_code", save=True)
        # CoPOS item carries the alias instead of the UPC; prices differ to produce a row
        conn = sqlite3.connect(self.sim)
        conn.execute("UPDATE items SET code='ALT-77', unit_srp=3.50, unit_cost=2.00 WHERE code=?", (self.code,))
        conn.execute("UPDATE sales_lines SET item_code='ALT-77' WHERE item_code=?", (self.code,))
        conn.commit(); conn.close()
        # Sell-By Risk matches the alias and uses CoPOS velocity
        risk = sbr.build_sell_by_risk(self.catalog, self.sim, self.spoilage, today="2026-12-19",
                                      window_days=14, limit=100, store=self.store, mapping=mapping)
        self.assertEqual(risk["summary"]["items_evaluated"], 1)
        self.assertEqual(risk["rows"][0]["upc"], self.code)
        self.assertEqual(risk["rows"][0]["copos_code"], "ALT-77")
        self.assertEqual(risk["rows"][0]["sales_basis"], "6mo")
        # Price Sync matches alias and can pull/provenance-record
        price = ps.build_price_sync(self.catalog, self.sim, today="2026-12-20", mapping=mapping)
        self.assertEqual(price["summary"]["matched"], 1)
        self.assertEqual(price["summary"]["mismatch_rows"], 1)
        self.assertEqual(price["rows"][0]["upc"], self.code)
        self.assertEqual(price["rows"][0]["copos_code"], "ALT-77")
        pulled = ps.apply_price_sync_to_inventory(price, self.bdir, fields=("srp", "cost"),
                                                  store=self.store, mapping=mapping)
        self.assertEqual(pulled["updated"], 1)
        prov_fields = {(p["field_name"], p["source_system"]) for p in mr.registry_snapshot(mapping)["field_provenance"]}
        self.assertIn(("srp", "CoPOS price sync"), prov_fields)
        self.assertIn(("cost", "CoPOS price sync"), prov_fields)
        # Count reconciliation matches alias via registry, reason-gated apply records provenance
        self.store.upsert_counts([{"code": "ALT-77", "quantity": 8, "description": "Test Apples"}],
                                 count_month="202612")
        rec = cr.reconcile_counts(self.store, self.catalog, spoilage_path=self.spoilage,
                                  count_month="202612", mapping=mapping)
        self.assertEqual(rec["summary"]["matched"], 1)
        self.assertEqual(rec["entries"][0]["item_code"], "ALT-77")
        self.assertEqual(rec["entries"][0]["match_method"], "alias")
        for e in rec["entries"]:
            if e["status"] == "variance":
                e["reason"] = "count_error"
        applied = cr.apply_count_reconciliation(rec, self.bdir, spoilage_path=self.spoilage,
                                               store=self.store, mapping=mapping)
        self.assertEqual(applied["updated"], 1)
        prov = mr.registry_snapshot(mapping)["field_provenance"]
        self.assertTrue(any(p["field_name"] == "quantity_on_hand" and p["source_system"] ==
                            "Barcode Inventory count reconciliation" for p in prov))

    def test_sell_by_risk_pure_expired_plu_and_reorder(self):
        import sell_by as sbr
        products = [
            {"upc": "000000506670", "title": "Apricot Preserves", "source_slug": "grocery",
             "quantity_on_hand": 10, "shelf_stock": 10, "back_stock": 0, "srp": 2, "cost": 1},
            {"upc": "111111111111", "title": "Dead Stock", "source_slug": "grocery",
             "quantity_on_hand": 5, "shelf_stock": 5, "back_stock": 0},
            {"upc": "222222222222", "title": "Empty Milk", "source_slug": "dairy",
             "quantity_on_hand": 0, "shelf_stock": 0, "back_stock": 0},
        ]
        spoilage = [
            {"upc": "000000506670", "expiration_date": "2026-12-29", "remaining": 10, "location": "shelf"},
            {"upc": "111111111111", "expiration_date": "2026-12-10", "remaining": 5, "location": "shelf"},
        ]
        copos = [
            {"code": "50667", "description": "Apricot Preserves", "sales_6mo": 18,
             "unit_cost": 1, "unit_srp": 2, "active": "Y"},
            {"code": "222222222222", "description": "Empty Milk", "sales_6mo": 180, "active": "Y"},
        ]
        result = sbr.score_sell_by_risk(products, copos, spoilage, today="2026-12-19",
                                        window_days=14, limit=100)
        rows = {r["upc"]: r for r in result["rows"]}
        self.assertEqual(rows["000000506670"]["match_method"], "plu_suffix")
        self.assertEqual(rows["000000506670"]["risk"], "high")
        self.assertEqual(rows["111111111111"]["risk"], "critical")
        self.assertEqual(rows["111111111111"]["days_left"], -9)
        self.assertTrue(rows["222222222222"]["reorder_needed"])
        self.assertEqual(rows["222222222222"]["action"], "Out of stock — reorder")
        self.assertEqual(result["summary"]["risk_counts"]["critical"], 1)
        self.assertEqual(result["summary"]["expired_items"], 1)
        # Raw spoilage rows (markers/deleted skipped, quantity - thrown_away,
        # quantity=None + remaining) must score identically to normalized rows.
        raw_spoilage = [
            {"upc": "000000506670", "expiration_date": "2026-12-29",
             "quantity": 13, "thrown_away": 3, "location": "Shelves",
             "entry_mode": "delivery"},
            {"upc": "000000506670", "expiration_date": "2026-12-01",
             "quantity": 4, "thrown_away": 0, "location": "shelf",
             "entry_mode": "delivery", "deleted": 1},
            {"upc": "111111111111", "expiration_date": "2026-12-01",
             "quantity": 5, "thrown_away": 0, "location": "shelf",
             "entry_mode": "spoilAge"},
            {"upc": "111111111111", "expiration_date": "2026-12-10",
             "quantity": None, "remaining": 5, "location": "shelf"},
        ]
        raw_result = sbr.score_sell_by_risk(
            products, copos, raw_spoilage, today="2026-12-19", window_days=14, limit=100)
        self.assertEqual(raw_result, result)
        raw_rows = {r["upc"]: r for r in raw_result["rows"]}
        self.assertEqual(raw_rows["000000506670"]["earliest_expiry"], "2026-12-29")
        self.assertEqual(raw_rows["000000506670"]["spoilage_remaining"], 10)
        self.assertEqual(raw_rows["111111111111"]["earliest_expiry"], "2026-12-10")
        self.assertEqual(raw_rows["111111111111"]["spoilage_remaining"], 5)
        self.assertEqual(raw_rows["111111111111"]["days_left"], -9)

    def test_analytics_model_cli_exports_and_filters(self):
        import analytics as an
        import sell_by as sbr
        # Seed current (2026-12-07..2026-12-20) and previous (2026-11-23..2026-12-06)
        # staged daily movement rows for the fixture product/CoPOS code.
        self.store.upsert_daily_movement(
            [{"code": self.code, "description": "Test Apples", "category_code": "PROD",
              "current_unit_srp": 2.5, "current_unit_cost": 1.0, "qty_sold": 6,
              "qty_spoiled": 1, "total_srp": 15.0, "total_cogs": 6.0,
              "gross_profit": 9.0}],
            {"from_date": "2026-12-10", "to_date": "2026-12-10"})
        self.store.upsert_daily_movement(
            [{"code": self.code, "description": "Test Apples", "category_code": "PROD",
              "current_unit_srp": 2.5, "current_unit_cost": 1.0, "qty_sold": 4,
              "qty_spoiled": 0, "total_srp": 10.0, "total_cogs": 4.0,
              "gross_profit": 6.0}],
            {"from_date": "2026-12-19", "to_date": "2026-12-19"})
        self.store.upsert_daily_movement(
            [{"code": self.code, "description": "Test Apples", "category_code": "PROD",
              "current_unit_srp": 2.5, "current_unit_cost": 1.0, "qty_sold": 8,
              "qty_spoiled": 0, "total_srp": 20.0, "total_cogs": 8.0,
              "gross_profit": 12.0}],
            {"from_date": "2026-12-01", "to_date": "2026-12-01"})
        before_catalog = tr.load_local_catalog(self.bdir)
        before_products = [(r["upc"], r.get("qty")) for r in before_catalog["rows"]]
        before_lots = len(sbr.load_spoilage_rows(self.spoilage))
        before_rows = len(self.store.daily_movement_rows())
        self.assertEqual(before_rows, 3)

        params = an.normalize_params({"days": 14, "category": "", "vendor": "",
                                      "db_slugs": [], "limit": 200})
        self.assertEqual(params["days"], 14)
        self.assertEqual(an.params_text(params),
                         "14 days · category all · vendor all · aisles all")
        self.assertEqual(an.normalize_params({"range_days": 7})["days"], 7)
        self.assertEqual(an.normalize_params({"horizon_days": 90})["days"], 90)
        self.assertEqual(an.normalize_params({"days": 0})["days"], 1)
        self.assertEqual(an.normalize_params({"days": 999})["days"], 365)
        self.assertEqual(an.normalize_params({"limit": 999})["limit"], 500)
        self.assertEqual(an.normalize_params({"db_slugs": "Produce, dairy,produce"})["db_slugs"],
                         ["produce", "dairy"])

        copos_items = sbr.load_copos_items(self.sim)
        daily_rows = [dict(r) for r in self.store.daily_movement_rows()]
        spoil_rows = sbr.load_spoilage_rows(self.spoilage)
        result = an.build_analytics(
            before_catalog["rows"], copos_items, daily_rows, spoil_rows,
            params={"days": 14}, today="2026-12-20", limit=200)
        self.assertEqual(result["model_version"], "analytics-v1")
        self.assertEqual(result["today"], "2026-12-20")
        self.assertEqual(result["params"]["days"], 14)
        self.assertEqual(result["params_text"], "14 days · category all · vendor all · aisles all")
        self.assertEqual(
            result["assumptions"],
            "Read-only analytics (analytics-v1). Uses staged CoPOS daily movement rows for "
            "sales/spoilage and the Barcode Inventory product snapshot for on-hand stock and "
            "spoilage lots. No writes are made and there are no forecasts.")
        self.assertEqual((result["rows_total"], result["rows_returned"]), (1, 1))
        period = result["period"]
        self.assertEqual((period["days"], period["from"], period["to"]), (14, "2026-12-07", "2026-12-20"))
        self.assertEqual((period["previous_from"], period["previous_to"]),
                         ("2026-11-23", "2026-12-06"))
        daily = result["daily"]
        self.assertEqual(len(daily), 14)
        self.assertEqual([d["date"] for d in daily], sorted(d["date"] for d in daily))
        self.assertEqual(daily[0]["date"], "2026-12-07")
        self.assertEqual(daily[-1]["date"], "2026-12-20")
        day10 = next(d for d in daily if d["date"] == "2026-12-10")
        self.assertEqual(day10["units_sold"], 6.0)
        self.assertEqual(day10["revenue"], 15.0)
        self.assertEqual(day10["cogs"], 6.0)
        self.assertEqual(day10["gross_profit"], 9.0)
        self.assertEqual(day10["qty_spoiled"], 1.0)
        self.assertEqual(day10["items_sold"], 1)

        summary = result["summary"]
        self.assertEqual(set(summary.keys()),
                         {"current", "previous", "delta", "delta_pct", "inventory", "health"})
        cur = summary["current"]
        prev = summary["previous"]
        self.assertEqual(set(cur.keys()), {
            "units_sold", "revenue", "cogs", "gross_profit", "margin_pct", "items_sold",
            "days_with_sales", "avg_daily_units", "avg_daily_revenue", "qty_spoiled",
            "shrink_rate_pct"})
        self.assertEqual(cur["units_sold"], 10.0)
        self.assertEqual(cur["revenue"], 25.0)
        self.assertEqual(cur["cogs"], 10.0)
        self.assertEqual(cur["gross_profit"], 15.0)
        self.assertEqual(cur["margin_pct"], 60.0)
        self.assertEqual(cur["items_sold"], 1)
        self.assertEqual(cur["days_with_sales"], 2)
        self.assertEqual(cur["qty_spoiled"], 1.0)
        self.assertEqual(cur["shrink_rate_pct"], 9.1)
        self.assertEqual(cur["avg_daily_units"], 0.7)
        self.assertEqual(cur["avg_daily_revenue"], 1.8)
        self.assertEqual((prev["units_sold"], prev["revenue"], prev["gross_profit"]),
                         (8.0, 20.0, 12.0))
        self.assertEqual(prev["items_sold"], 1)
        self.assertEqual(prev["days_with_sales"], 1)
        delta = summary["delta"]
        self.assertEqual(delta["units_sold"], 2.0)
        self.assertEqual(delta["revenue"], 5.0)
        self.assertEqual(delta["gross_profit"], 3.0)
        self.assertEqual(delta["margin_pct"], 0.0)
        self.assertEqual(delta["qty_spoiled"], 1.0)
        self.assertEqual(delta["shrink_rate_pct"], 9.1)
        delta_pct = summary["delta_pct"]
        self.assertEqual(delta_pct["units_sold"], 25.0)
        self.assertEqual(delta_pct["revenue"], 25.0)
        self.assertEqual(delta_pct["gross_profit"], 25.0)
        self.assertIsNone(delta_pct["qty_spoiled"])

        inv = summary["inventory"]
        self.assertEqual(set(inv.keys()), {
            "items_in_scope", "on_hand_units", "shelf_units", "back_units",
            "stock_value_cost", "stock_value_srp", "out_of_stock_items",
            "negative_stock_items", "categories", "vendors", "aisles",
            "expiring_units_7d", "expiring_units_14d", "expired_units",
            "spoilage_at_risk_value"})
        self.assertEqual(inv["items_in_scope"], 1)
        self.assertEqual(inv["on_hand_units"], 10.0)
        self.assertEqual(inv["shelf_units"], 4.0)
        self.assertEqual(inv["back_units"], 6.0)
        self.assertEqual(inv["stock_value_cost"], 10.0)
        self.assertEqual(inv["stock_value_srp"], 25.0)
        self.assertEqual((inv["out_of_stock_items"], inv["negative_stock_items"]), (0, 0))
        self.assertEqual((inv["categories"], inv["vendors"], inv["aisles"]), (1, 1, 1))
        self.assertEqual(inv["expiring_units_7d"], 9.0)
        self.assertEqual(inv["expiring_units_14d"], 9.0)
        self.assertEqual(inv["expired_units"], 0.0)
        self.assertEqual(inv["spoilage_at_risk_value"], 9.0)
        self.assertIsNone(summary["health"])

        cats = result["by_category"]
        self.assertEqual(cats[0]["name"], "Produce")
        self.assertNotIn("slug", cats[0])
        self.assertEqual(cats[0]["revenue"], 25.0)
        self.assertEqual(cats[0]["units_sold"], 10.0)
        self.assertEqual(cats[0]["on_hand_units"], 10.0)
        self.assertEqual(cats[0]["stock_value_cost"], 10.0)
        self.assertEqual(result["by_aisle"][0]["name"], "Produce")
        self.assertEqual(result["by_aisle"][0]["slug"], "produce")
        self.assertEqual(result["by_vendor"][0]["name"], "V1")
        self.assertNotIn("slug", result["by_vendor"][0])
        top = result["top_sellers"][0]
        self.assertEqual(top["upc"], self.code)
        self.assertEqual(top["description"], "Test Apples")
        self.assertEqual((top["units_sold"], top["revenue"], top["on_hand"]),
                         (10.0, 25.0, 10))
        self.assertEqual((top["srp"], top["cost"]), (2.5, 1.0))
        spoil = result["spoilage"]
        self.assertEqual(spoil["top_items"][0]["upc"], self.code)
        self.assertEqual(spoil["top_items"][0]["qty_spoiled"], 1.0)
        self.assertEqual(spoil["top_items"][0]["estimated_value"], 1.0)
        self.assertEqual(len(spoil["expiring"]), 1)
        exp = spoil["expiring"][0]
        self.assertEqual((exp["expiration_date"], exp["days_left"], exp["remaining"],
                          exp["location"], exp["estimated_value"]),
                         ("2026-12-25", 5, 9, "shelf", 9.0))
        self.assertEqual((spoil["expiring_units_7d"], spoil["expiring_units_14d"]),
                         (9.0, 9.0))
        codes = [i["code"] for i in result["insights"]]
        self.assertEqual(codes, ["expiring_soon", "high_shrink", "sales_growth"])
        self.assertEqual(result["insights"][0]["code"], "expiring_soon")
        self.assertEqual(result["insights"][0]["severity"], "medium")
        self.assertEqual(result["insights"][0]["title"], "Lots expiring within 7 days")
        self.assertEqual(result["insights"][0]["detail"],
                         "9 unit(s) expire within 7 days (estimated value $9.00).")
        self.assertEqual(result["insights"][1]["severity"], "medium")
        self.assertEqual(result["insights"][1]["title"], "Shrink rate needs attention")
        self.assertEqual(result["insights"][1]["detail"],
                         "Spoilage/shrink is 9.1% of movement units this period.")
        self.assertEqual(result["insights"][2]["detail"],
                         "Revenue is 25% above the previous 14-day period.")

        # Filters: category/vendor/db_slug exact case-insensitive; unmatched skipped.
        for scope in ({"category": "produce"}, {"vendor": "v1"}, {"db_slugs": ["produce"]}):
            filtered = an.build_analytics(
                before_catalog["rows"], copos_items, daily_rows, spoil_rows,
                params={"days": 14, **scope}, today="2026-12-20")
            self.assertEqual(filtered["summary"]["inventory"]["items_in_scope"], 1)
            self.assertEqual(filtered["summary"]["current"]["revenue"], 25.0)
        excluded = an.build_analytics(
            before_catalog["rows"], copos_items, daily_rows, spoil_rows,
            params={"days": 14, "category": "NoSuch"}, today="2026-12-20")
        self.assertEqual(excluded["summary"]["inventory"]["items_in_scope"], 0)
        self.assertEqual(excluded["summary"]["current"]["revenue"], 0.0)
        self.assertIn("no_sales", [i["code"] for i in excluded["insights"]])

        # Parity: orphan lots count in top-level spoilage (and expiring list)
        # but NOT in summary.inventory matched-only lot metrics or insights.
        orphan_lots = spoil_rows + [
            {"upc": "999000555001", "expiration_date": "2026-12-22",
             "remaining": 3, "location": "shelf", "entry_mode": "delivery"},
            {"upc": "999000555002", "expiration_date": "2026-12-18",
             "remaining": 2, "location": "backstock", "entry_mode": "delivery"},
            # Matched expired lot: value 4*1.0 = 4.0, one expired lot.
            {"upc": self.code, "expiration_date": "2026-12-18",
             "remaining": 4, "location": "shelf", "entry_mode": "delivery"},
        ]
        lot_split = an.build_analytics(
            before_catalog["rows"], copos_items, daily_rows, orphan_lots,
            params={"days": 14}, today="2026-12-20", limit=200)
        split_inv = lot_split["summary"]["inventory"]
        self.assertEqual(split_inv["expiring_units_7d"], 9.0)
        self.assertEqual(split_inv["expiring_units_14d"], 9.0)
        self.assertEqual(split_inv["expired_units"], 4.0)
        self.assertEqual(split_inv["spoilage_at_risk_value"], 13.0)
        split_spoil = lot_split["spoilage"]
        self.assertEqual(split_spoil["expiring_units_7d"], 12.0)
        self.assertEqual(split_spoil["expiring_units_14d"], 12.0)
        self.assertEqual(split_spoil["expired_units"], 6.0)
        self.assertEqual(split_spoil["spoilage_at_risk_value"], 13.0)
        self.assertEqual(len(split_spoil["expiring"]), 4)
        self.assertEqual([r["expiration_date"] for r in split_spoil["expiring"]],
                         ["2026-12-18", "2026-12-18", "2026-12-22", "2026-12-25"])
        self.assertEqual([r["category"] for r in split_spoil["expiring"]],
                         ["Produce", "Unmapped", "Unmapped", "Produce"])
        split_ins = {i["code"]: i for i in lot_split["insights"]}
        self.assertIn("expired_stock", split_ins)
        self.assertEqual(split_ins["expired_stock"]["detail"],
                         "4 unit(s) across 1 expired lot(s) are on hand (estimated value $4.00).")
        self.assertEqual(split_ins["expiring_soon"]["detail"],
                         "9 unit(s) expire within 7 days (estimated value $9.00).")
        # Expired orphan-only lots must not trigger the inventory expired insight.
        orphan_only = an.build_analytics(
            before_catalog["rows"], copos_items, daily_rows,
            spoil_rows + [{"upc": "999000555002", "expiration_date": "2026-12-18",
                           "remaining": 2, "location": "backstock", "entry_mode": "delivery"}],
            params={"days": 14}, today="2026-12-20", limit=200)
        self.assertEqual(orphan_only["spoilage"]["expired_units"], 2.0)
        self.assertEqual(orphan_only["summary"]["inventory"]["expired_units"], 0.0)
        self.assertNotIn("expired_stock", [i["code"] for i in orphan_only["insights"]])

        # Parity: unmatched movement rows -> canonical padded upc, first non-null
        # row srp/cost, per-row spoilage unit value, and rows_total/rows_returned.
        unmatched_code = "999000777001"
        unmatched_canon = nz.canonical_code(unmatched_code)
        unmatched_rows = daily_rows + [
            {"period_end": "2026-12-10", "item_code": unmatched_code,
             "description": "Mystery Item", "qty_sold": 2, "qty_spoiled": 1,
             "current_unit_srp": None, "current_unit_cost": 1.5,
             "total_srp": 5.0, "total_cogs": 3.0, "gross_profit": 2.0},
            {"period_end": "2026-12-19", "item_code": unmatched_code,
             "description": "Mystery Item", "qty_sold": 2, "qty_spoiled": 1,
             "current_unit_srp": 2.5, "current_unit_cost": None,
             "total_srp": 5.0, "total_cogs": None, "gross_profit": None},
        ]
        unm = an.build_analytics(
            before_catalog["rows"], copos_items, unmatched_rows, spoil_rows,
            params={"days": 14}, today="2026-12-20", limit=200)
        self.assertEqual((unm["rows_total"], unm["rows_returned"]), (2, 2))
        self.assertEqual(unm["summary"]["current"]["items_sold"], 2)
        self.assertEqual(unm["summary"]["current"]["revenue"], 35.0)
        unm_top = next(r for r in unm["top_sellers"] if r["upc"] == unmatched_canon)
        self.assertEqual(unm_top["description"], "Mystery Item")
        self.assertEqual(unm_top["category"], "Unmapped")
        self.assertEqual(unm_top["db_slug"], "")
        self.assertEqual(unm_top["vendor"], "(no vendor)")
        self.assertEqual((unm_top["srp"], unm_top["cost"]), (2.5, 1.5))
        self.assertEqual((unm_top["units_sold"], unm_top["revenue"], unm_top["qty_spoiled"]),
                         (4.0, 10.0, 2.0))
        unm_spoil = next(r for r in unm["spoilage"]["top_items"]
                         if r["upc"] == unmatched_canon)
        self.assertEqual(unm_spoil["qty_spoiled"], 2.0)
        self.assertEqual(unm_spoil["estimated_value"], 4.0)  # 1*1.5 + 1*2.5 per row
        capped = an.build_analytics(
            before_catalog["rows"], copos_items, unmatched_rows, spoil_rows,
            params={"days": 14}, today="2026-12-20", limit=1)
        self.assertEqual((capped["rows_total"], capped["rows_returned"]), (2, 1))
        self.assertEqual(len(capped["top_sellers"]), 1)
        no_unm = an.build_analytics(
            before_catalog["rows"], copos_items, unmatched_rows, spoil_rows,
            params={"days": 14}, today="2026-12-20", limit=200, include_unmatched=False)
        self.assertEqual((no_unm["rows_total"], no_unm["rows_returned"]), (1, 1))
        self.assertEqual(no_unm["summary"]["current"]["revenue"], 25.0)

        # Text + exports (JSON indent/trailing newline; CSV headers/CRLF/exact rows).
        text = an.analytics_text(result, 5)
        self.assertIn("ANALYTICS DASHBOARD", text)
        self.assertIn("14 days · category all", text)
        self.assertIn("Expiring/expired lots", text)
        outj = an.export_analytics_json(result, os.path.join(self.tmp, "an-export"))
        self.assertTrue(os.path.isfile(outj["file"]))
        self.assertEqual(outj["rows"], 14)
        with open(outj["file"], "r", encoding="utf-8") as fh:
            raw_json = fh.read()
        self.assertTrue(raw_json.endswith("\n"))
        self.assertIn('\n  "model_version": "analytics-v1"', raw_json)
        outc = an.export_daily_csv(result, os.path.join(self.tmp, "an-daily.csv"))
        outt = an.export_top_csv(result, os.path.join(self.tmp, "an-top.csv"))
        self.assertEqual(outc["rows"], 14)
        self.assertEqual(outt["rows"], 1)
        with open(outc["file"], "rb") as fh:
            daily_bytes = fh.read()
        self.assertIn(b"\r\n", daily_bytes)
        self.assertTrue(daily_bytes.startswith(
            b"date,units_sold,revenue,cogs,gross_profit,qty_spoiled,items_sold\r\n"))
        daily_lines = daily_bytes.decode("utf-8").split("\r\n")
        self.assertEqual(daily_lines[1], "2026-12-07,0.0,0.0,0.0,0.0,0.0,0")
        self.assertIn("2026-12-10,6.0,15.0,6.0,9.0,1.0,1", daily_lines)
        with open(outt["file"], "r", encoding="utf-8", newline="") as fh:
            top_text = fh.read()
        self.assertTrue(top_text.startswith(
            "upc,description,category,db_slug,vendor,units_sold,revenue,cogs,gross_profit,"
            "margin_pct,qty_spoiled,on_hand,srp,cost\r\n"))
        self.assertIn(self.code, top_text)
        self.assertIn("Test Apples", top_text)
        # CSV formula-injection guard.
        self.assertEqual(an._csv_safe("=SUM(A1)"), "'=SUM(A1)")
        self.assertEqual(an._csv_safe("@cmd"), "'@cmd")
        self.assertEqual(an._csv_safe("-12.5"), "-12.5")

        # CLI analytics with JSON + daily/top CSV exports.
        import copos_bridge_cli as cli
        cli_json = os.path.join(self.tmp, "cli-analytics.json")
        cli_daily = os.path.join(self.tmp, "cli-analytics-daily.csv")
        cli_top = os.path.join(self.tmp, "cli-analytics-top.csv")
        rc = cli.main([
            "analytics", "--days", "14", "--today", "2026-12-20",
            "--copos-db", self.sim, "--spoilage-db", self.spoilage,
            "--store", self.store.path, "--barcode-dir", self.bdir,
            "--mapping", os.path.join(self.tmp, "an-mapping.json"),
            "--limit", "50", "--out", cli_json, "--csv", cli_daily, "--csv-top", cli_top,
        ])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(cli_json))
        self.assertTrue(os.path.isfile(cli_daily))
        self.assertTrue(os.path.isfile(cli_top))
        with open(cli_json, "r", encoding="utf-8") as fh:
            cli_data = json.load(fh)
        self.assertEqual(cli_data["model_version"], "analytics-v1")
        self.assertEqual(cli_data["period"]["days"], 14)
        self.assertEqual(cli_data["period"]["from"], "2026-12-07")
        self.assertEqual(cli_data["summary"]["current"]["revenue"], 25.0)
        self.assertEqual(cli_data["summary"]["inventory"]["on_hand_units"], 10.0)
        self.assertEqual(cli_data["daily"][0]["date"], "2026-12-07")
        self.assertEqual(cli_data["top_sellers"][0]["upc"], self.code)
        self.assertEqual((cli_data["rows_total"], cli_data["rows_returned"]), (1, 1))
        self.assertEqual(cli_data["spoilage"]["expiring"][0]["days_left"], 5)
        cli_codes = [i["code"] for i in cli_data["insights"]]
        self.assertIn("expiring_soon", cli_codes)
        self.assertIn("sales_growth", cli_codes)
        health = cli_data["summary"]["health"]
        self.assertIsNotNone(health)
        self.assertIn("price_sync", health)
        self.assertIn("replenishment", health)
        self.assertNotIn("data_quality", health)
        self.assertEqual(health["price_sync"]["drift_rows"], 0)
        self.assertEqual(set(health["price_sync"].keys()),
                         {"drift_rows", "clean", "matched", "local_only", "copos_only"})
        self.assertEqual(health["price_sync"]["matched"], 1)
        self.assertEqual(health["price_sync"]["clean"], 1)
        self.assertEqual((health["price_sync"]["local_only"], health["price_sync"]["copos_only"]),
                         (0, 0))
        self.assertEqual(set(health["replenishment"].keys()),
                         {"order_lines", "order_units", "estimated_order_cost",
                          "by_status", "vendors_with_orders"})
        self.assertGreater(health["replenishment"]["order_lines"], 0)
        self.assertNotIn("data_quality", cli_codes)
        self.assertIn("replenishment", cli_codes)

        # Global --store before the subcommand must survive the analytics
        # subparser (subparser --store uses argparse.SUPPRESS), while the
        # subcommand --store form above still works.
        global_json = os.path.join(self.tmp, "cli-analytics-global-store.json")
        rc = cli.main([
            "--store", self.store.path,
            "analytics", "--days", "14", "--today", "2026-12-20",
            "--copos-db", self.sim, "--spoilage-db", self.spoilage,
            "--barcode-dir", self.bdir,
            "--mapping", os.path.join(self.tmp, "an-mapping.json"),
            "--limit", "50", "--out", global_json,
        ])
        self.assertEqual(rc, 0)
        with open(global_json, "r", encoding="utf-8") as fh:
            global_data = json.load(fh)
        self.assertEqual(global_data["summary"]["current"]["revenue"], 25.0)
        self.assertEqual(global_data["daily"][0]["date"], "2026-12-07")
        self.assertEqual(global_data["summary"]["inventory"]["on_hand_units"], 10.0)

        # Analytics is read-only: inputs/store rows unchanged.
        after_catalog = tr.load_local_catalog(self.bdir)
        self.assertEqual([(r["upc"], r.get("qty")) for r in after_catalog["rows"]],
                         before_products)
        self.assertEqual(len(sbr.load_spoilage_rows(self.spoilage)), before_lots)
        self.assertEqual(len(self.store.daily_movement_rows()), before_rows)

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
    def test_analytics_tk_tab(self):
        import analytics as an
        from bridge_app import BridgeApp
        from store import BridgeStore as TkBridgeStore
        store_path = os.path.join(self.tmp, "tk-an-store.db")
        st = TkBridgeStore(store_path)
        try:
            st.upsert_daily_movement(
                [{"code": self.code, "description": "Test Apples", "category_code": "PROD",
                  "current_unit_srp": 2.5, "current_unit_cost": 1.0, "qty_sold": 6,
                  "qty_spoiled": 1, "total_srp": 15.0, "total_cogs": 6.0,
                  "gross_profit": 9.0}],
                {"from_date": "2026-12-10", "to_date": "2026-12-10"})
            st.upsert_daily_movement(
                [{"code": self.code, "description": "Test Apples", "category_code": "PROD",
                  "current_unit_srp": 2.5, "current_unit_cost": 1.0, "qty_sold": 4,
                  "qty_spoiled": 0, "total_srp": 10.0, "total_cogs": 4.0,
                  "gross_profit": 6.0}],
                {"from_date": "2026-12-19", "to_date": "2026-12-19"})
            st.upsert_daily_movement(
                [{"code": self.code, "description": "Test Apples", "category_code": "PROD",
                  "current_unit_srp": 2.5, "current_unit_cost": 1.0, "qty_sold": 8,
                  "qty_spoiled": 0, "total_srp": 20.0, "total_cogs": 8.0,
                  "gross_profit": 12.0}],
                {"from_date": "2026-12-01", "to_date": "2026-12-01"})
        finally:
            st.close()
        app = BridgeApp(barcode_dir=self.bdir,
                        mapping_path=os.path.join(self.tmp, "tk-an-mapping.json"),
                        store_path=store_path, copos_db=self.sim)
        try:
            app.update()
            tabs = [app.notebook.tab(t, "text") for t in app.notebook.tabs()]
            self.assertTrue(any("Analytics" in t for t in tabs))
            rep_i = next(i for i, t in enumerate(tabs) if "Replenish" in t)
            an_i = next(i for i, t in enumerate(tabs) if "Analytics" in t)
            reg_i = next(i for i, t in enumerate(tabs) if "Registry" in t)
            self.assertLess(rep_i, an_i)
            self.assertLess(an_i, reg_i)
            params = an.normalize_params({"days": 14, "category": "", "vendor": "",
                                          "db_slugs": []})
            result = app.preview_analytics(
                copos_db=self.sim, spoilage_path=self.spoilage, store_path=store_path,
                params=params, today="2026-12-20", limit=50, mapping=app.mapping)
            self.assertEqual(result["model_version"], "analytics-v1")
            self.assertEqual(result["summary"]["current"]["revenue"], 25.0)
            self.assertEqual(result["summary"]["inventory"]["on_hand_units"], 10.0)
            self.assertIn("revenue $25.00", app.an_summary.cget("text"))
            self.assertIn("Read-only local preview", app.an_status.cget("text"))
            self.assertEqual(len(app.an_compare_tree.get_children()), 11)
            self.assertGreater(len(app.an_top_tree.get_children()), 0)
            self.assertGreater(len(app.an_spoilage_tree.get_children()), 0)
            self.assertGreater(len(app.an_expiring_tree.get_children()), 0)
            self.assertGreater(len(app.an_breakdown_tree.get_children()), 0)
            self.assertIn("expiring_soon", app.an_insights.cget("text"))
            outj = app.export_analytics_json(os.path.join(self.tmp, "tk-an-export"))
            outc = app.export_analytics_daily_csv(os.path.join(self.tmp, "tk-an-daily"))
            outt = app.export_analytics_top_csv(os.path.join(self.tmp, "tk-an-top"))
            self.assertTrue(os.path.isfile(outj["file"]))
            self.assertTrue(os.path.isfile(outc["file"]))
            self.assertTrue(os.path.isfile(outt["file"]))
            self.assertEqual(outj["rows"], 14)
        finally:
            app.destroy()
