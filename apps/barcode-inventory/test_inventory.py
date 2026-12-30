"""Offline unit tests: python3 -m unittest test_inventory -v
(or plain: python3 test_inventory.py)"""

import io
import json
import os
import queue
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

import cloud_agent
import cloud_sync
import data_quality as dq
import spoilage_bridge
import inventory_db
from inventory_db import (DEFAULT_DATABASE_LABEL, DatabaseRegistry,
                          InventoryDB, display_label, is_valid_gtin,
                          normalize_code, repair_doubled_upcs, slugify)
from scanner_app import (DetailPopover, InventoryAuditDialog, ScannerApp,
                          is_rapid_sequence, needs_lookup_highlight, sort_rows)


class TestEnvPathOverrides(unittest.TestCase):
    def test_barcode_db_dir_and_workflow_session_env_overrides(self):
        import workflow_client
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "shared-db"
            session = Path(td) / "cfg" / "workflow-session.json"
            with mock.patch.dict(os.environ, {
                    "BARCODE_DB_DIR": str(target),
                    "WORKFLOW_SESSION_PATH": str(session)}):
                reg = DatabaseRegistry()
                self.assertEqual(reg.base_dir, target)
                self.assertEqual(reg.legacy_path, target.parent / "inventory.db")
                cat = inventory_db.CategoryRegistry()
                self.assertEqual(cat.base_dir, target)
                client = workflow_client.WorkflowClient(
                    base_url="https://store.example.invalid")
                self.assertEqual(client.state_path, session)
            with mock.patch.dict(os.environ, {"BARCODE_DB_DIR": ""}):
                fallback = DatabaseRegistry()
                self.assertEqual(
                    fallback.base_dir,
                    Path(inventory_db.__file__).resolve().parent / "databases")


class TestGtinValidation(unittest.TestCase):
    def test_valid_codes(self):
        for code in ("012000161155",     # UPC-A (LIFEWTR example)
                     "036000291452",     # UPC-A (example 2)
                     "5449000000996",    # EAN-13 (Coca-Cola)
                     "0012000161155",    # GTIN-14 form of the same UPC
                     "73513537"):        # EAN-8
            self.assertTrue(is_valid_gtin(code), code)

    def test_invalid_codes(self):
        for code in ("012000161156",     # check digit flipped
                     "123456789013",     # checksum fails
                     "01200016115",      # too short
                     "012000161155000",  # too long
                     "01200A161155",     # non-numeric
                     ""):
            self.assertFalse(is_valid_gtin(code), code)

    def test_normalize_strips_whitespace(self):
        self.assertEqual(normalize_code("  012000161155\r\n"), "012000161155")

    def test_normalize_collapses_doubled_scanner_digits(self):
        # Regression: a doubled keyboard-wedge burst stored 24-digit codes
        # (every digit twice). Collapse only when the result is a valid GTIN.
        self.assertEqual(normalize_code("001122000000116611115555"),
                         "012000161155")
        self.assertEqual(normalize_code("664400886644998855110077"),
                         "640864985107")
        self.assertEqual(normalize_code("000000000000668800226644"),
                         "000000680264")
        # Valid codes (including 13/14-digit and leading zeros) are untouched.
        for code in ("012000161155", "5449000000996", "0012000161155", "73513537"):
            self.assertEqual(normalize_code(code), code)
        # Any exact doubled 12-digit scan collapses (even non-standard check
        # digit shelf labels); unrelated 24-char strings are untouched.
        self.assertEqual(normalize_code("001122000000116611115566"),
                         "012000161156")
        self.assertEqual(normalize_code("333300000000555555556666"),
                         "330000555566")
        self.assertEqual(normalize_code("012000161155012000161155"),
                         "012000161155012000161155")


class TestDoubledScanRepair(unittest.TestCase):
    def test_collapse_doubled_scans_renames_and_merges_quantities(self):
        import tempfile as _tf
        td = _tf.mkdtemp()
        try:
            path = Path(td) / "register.db"
            db = InventoryDB(str(path))
            try:
                # existing correctly-scanned product + its doubled twin
                db.record_scan("012000161155", {"lookup_status": "found", "title": "Known"}, ["test"], 1)
                db.record_scan("001122000000116611115555", {"lookup_status": "not_found"}, [], 2)
                # doubled shelf-label code with no existing target
                db.record_scan("333300000000555555556666", {"lookup_status": "not_found"}, [], 1)
                dry = repair_doubled_upcs(db, apply=False)
                self.assertEqual((dry["found"], dry["renamed"], dry["merged"]), (2, 0, 0))
                self.assertEqual(len(db.all_products()), 3)
                res = repair_doubled_upcs(db, apply=True)
                self.assertEqual((res["found"], res["renamed"], res["merged"], res["failed"]), (2, 1, 1, 0))
                self.assertEqual(res["rows_after"], 2)
                upcs = sorted(r["upc"] for r in db.all_products())
                self.assertEqual(upcs, ["012000161155", "330000555566"])
                known = db.get("012000161155")
                self.assertEqual(known["quantity_on_hand"], 3)
                self.assertEqual(known["lookup_status"], "found")
            finally:
                db.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)


class TestRapidSequence(unittest.TestCase):
    def test_scanner_burst(self):
        times = [0.0, 0.003, 0.006, 0.009, 0.012, 0.015]
        self.assertTrue(is_rapid_sequence(times))

    def test_human_typing_rejected(self):
        times = [0.0, 0.15, 0.3, 0.45, 0.6]
        self.assertFalse(is_rapid_sequence(times))

    def test_empty_and_single(self):
        self.assertFalse(is_rapid_sequence([]))
        self.assertFalse(is_rapid_sequence([1.0]))


class DbTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.db = InventoryDB(self.path)

    def tearDown(self):
        self.db.close()
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(self.path + suffix)
            except FileNotFoundError:
                pass


class TestInventoryDB(DbTestCase):
    SAMPLE = {
        "title": "Test Water 1L", "brand": "Acme", "vendor": "Acme Inc",
        "description": "Still water", "category": "Water", "size": "1 L",
        "image_url": "https://example.com/img.jpg", "srp": 0.89,
        "cost": 0.55, "lookup_status": "found",
    }

    def test_first_scan_inserts_and_counts(self):
        rec = self.db.record_scan("012000161155", dict(self.SAMPLE),
                                  ["upcitemdb"], 1)
        self.assertEqual(rec["quantity_on_hand"], 1)
        self.assertEqual(rec["shelf_stock"], 1)
        self.assertEqual(rec["back_stock"], 0)
        self.assertEqual(rec["title"], "Test Water 1L")
        self.assertEqual(rec["vendor"], "Acme Inc")
        self.assertEqual(rec["lookup_sources"], "upcitemdb")
        self.assertAlmostEqual(rec["srp"], 0.89)
        self.assertAlmostEqual(rec["cost"], 0.55)

    def test_rescan_only_increments_quantity(self):
        self.db.record_scan("012000161155", dict(self.SAMPLE), ["upcitemdb"], 1)
        rec = self.db.record_scan("012000161155", None, [], 1)
        self.assertEqual(rec["quantity_on_hand"], 2)
        self.assertEqual(rec["shelf_stock"], 2)
        self.assertEqual(rec["back_stock"], 0)
        self.assertEqual(rec["title"], "Test Water 1L")  # data preserved

    def test_unknown_scan_stored_for_later_retry(self):
        rec = self.db.record_scan("5449000000996", {"lookup_status": "not_found"},
                                  [], 1)
        self.assertEqual(rec["lookup_status"], "not_found")
        self.assertEqual(rec["title"], "")
        self.assertEqual(rec["quantity_on_hand"], 1)

    def test_late_lookup_fills_in_without_resetting_qty(self):
        self.db.record_scan("5449000000996", {"lookup_status": "not_found"}, [], 1)
        self.db.record_scan("5449000000996", None, [], 1)
        rec = self.db.record_scan("5449000000996", dict(self.SAMPLE),
                                  ["openfoodfacts"], 1)
        self.assertEqual(rec["lookup_status"], "found")
        self.assertEqual(rec["title"], "Test Water 1L")
        self.assertEqual(rec["quantity_on_hand"], 3)

    def test_empty_lookup_values_do_not_overwrite(self):
        self.db.record_scan("012000161155", dict(self.SAMPLE), ["upcitemdb"], 1)
        rec = self.db.record_scan("012000161155",
                                  {"title": "", "brand": "",
                                   "lookup_status": "not_found"}, [], 0)
        self.assertEqual(rec["title"], "Test Water 1L")
        self.assertEqual(rec["brand"], "Acme")

    def test_search_and_stats(self):
        self.db.record_scan("012000161155", dict(self.SAMPLE), ["upcitemdb"], 2)
        self.db.record_scan("5449000000996",
                            {"title": "Cola 330ml", "brand": "ColaCo",
                             "lookup_status": "found"}, ["openfoodfacts"], 3)
        self.assertEqual(len(self.db.search("water")), 1)
        self.assertEqual(len(self.db.search("ColaCo")), 1)
        self.assertEqual(len(self.db.search("54490")), 1)
        self.assertEqual(len(self.db.search("")), 2)
        s = self.db.stats()
        self.assertEqual((s["products"], s["identified"], s["units"]), (2, 2, 5))

    def test_quantity_and_delete(self):
        self.db.record_scan("012000161155", dict(self.SAMPLE), ["upcitemdb"], 1)
        self.db.set_quantity("012000161155", 7)
        self.assertEqual(self.db.get("012000161155")["quantity_on_hand"], 7)
        self.db.set_quantity("012000161155", -3)  # negative stock is exposed, not clamped
        rec = self.db.get("012000161155")
        self.assertEqual(rec["quantity_on_hand"], -3)
        self.assertEqual(rec["shelf_stock"], -3)
        self.assertEqual(rec["back_stock"], 0)
        self.assertTrue(self.db.delete("012000161155"))
        self.assertIsNone(self.db.get("012000161155"))
        self.assertFalse(self.db.delete("012000161155"))

    def test_category_lookup_helpers(self):
        self.db.record_scan("012000161155", {**self.SAMPLE, "category": "Chips & Crisps"},
                            ["upcitemdb"], 2)
        self.db.record_scan("036000291452", {**self.SAMPLE, "title": "Pretzels",
                                             "category": "chips & crisps"}, [], 1)
        self.db.record_scan("5449000000996", {"lookup_status": "found", "title": "Other",
                                              "category": "Yogurt"}, [], 1)
        self.db.record_scan("5449000000997", {"lookup_status": "not_found"}, [], 1)
        self.assertEqual(self.db.category_counts(),
                         {"Chips & Crisps": 1, "chips & crisps": 1, "Yogurt": 1})
        rows = self.db.products_in_category("CHIPS & CRISPS")
        self.assertEqual(sorted(r["upc"] for r in rows),
                         ["012000161155", "036000291452"])
        self.assertEqual(self.db.products_in_category("missing"), [])

    def test_discontinued_flag_keeps_row_and_validates(self):
        self.db.record_scan("012000161155", dict(self.SAMPLE), ["upcitemdb"], 2)
        self.assertEqual(self.db.get("012000161155")["discontinued"], 0)
        rec = self.db.update_fields("012000161155", {"discontinued": 1})
        self.assertEqual(rec["discontinued"], 1)
        self.assertEqual(rec["quantity_on_hand"], 2)
        self.assertIsNotNone(self.db.get("012000161155"))
        self.assertEqual(self.db.search("")[0]["discontinued"], 1)
        rec = self.db.update_fields("012000161155", {"discontinued": "false"})
        self.assertEqual(rec["discontinued"], 0)
        rec = self.db.update_fields("012000161155", {"discontinued": True})
        self.assertEqual(rec["discontinued"], 1)
        with self.assertRaises(ValueError):
            self.db.update_fields("012000161155", {"discontinued": "maybe"})
        restored = self.db.import_product(
            {"upc": "012000161155", "discontinued": 1, "quantity_on_hand": 2,
             "shelf_stock": 2, "back_stock": 0}, overwrite=True)
        self.assertEqual(restored, "updated")
        self.assertEqual(self.db.get("012000161155")["discontinued"], 1)

    def test_manually_populated_flag_keeps_lookup_status_and_validates(self):
        self.db.record_scan("012000161155", {"lookup_status": "not_found", "title": "Unknown"}, [], 1)
        row = self.db.get("012000161155")
        self.assertEqual(row["manually_populated"], 0)
        self.assertEqual(row["lookup_status"], "not_found")
        rec = self.db.update_fields("012000161155", {"manually_populated": "yes"})
        self.assertEqual(rec["manually_populated"], 1)
        self.assertEqual(rec["lookup_status"], "not_found")
        edit = self.db.recent_edits(2)[0]
        self.assertIn("Manually populated no → yes", edit["summary"])
        rec = self.db.update_fields("012000161155", {"manually_populated": False})
        self.assertEqual(rec["manually_populated"], 0)
        rec = self.db.update_fields("012000161155", {"manually_populated": True})
        self.assertEqual(rec["manually_populated"], 1)
        with self.assertRaisesRegex(ValueError, "Manually populated must be yes or no"):
            self.db.update_fields("012000161155", {"manually_populated": "maybe"})
        imported = self.db.import_product(
            {"upc": "012000161155", "manually_populated": 1, "quantity_on_hand": 1,
             "shelf_stock": 1, "back_stock": 0}, overwrite=True)
        self.assertEqual(imported, "updated")
        self.assertEqual(self.db.get("012000161155")["manually_populated"], 1)

    def test_clear_all_removes_entries_but_keeps_database(self):
        self.db.record_scan("012000161155", dict(self.SAMPLE), ["upcitemdb"], 2)
        self.db.record_scan("036000291452", {"lookup_status": "found"}, [], 1)
        self.assertEqual(self.db.stats()["products"], 2)
        self.assertEqual(self.db.clear_all(), 2)
        self.assertEqual(self.db.stats()["products"], 0)
        self.assertEqual(self.db.all_products(), [])
        self.assertEqual(self.db.clear_all(), 0)  # already empty
        # database is still usable afterwards
        rec = self.db.record_scan("012000161155", {"lookup_status": "found"}, [], 1)
        self.assertEqual(rec["quantity_on_hand"], 1)

    def test_update_fields_edits_and_clears(self):
        self.db.record_scan("012000161155", dict(self.SAMPLE), ["upcitemdb"], 2)
        rec = self.db.update_fields("012000161155", {
            "title": "Edited Water", "brand": "", "srp": "1.25",
            "cost": "0.75", "shelf_stock": "4", "back_stock": "3",
            "quantity_on_hand": "7", "description": "Changed",
            "unknown_col": "x",
            "lookup_status": "not_found",  # read-only: must be ignored
        })
        self.assertEqual(rec["title"], "Edited Water")
        self.assertEqual(rec["brand"], "")           # explicit clear works
        self.assertAlmostEqual(rec["srp"], 1.25)
        self.assertAlmostEqual(rec["cost"], 0.75)
        self.assertEqual(rec["shelf_stock"], 4)
        self.assertEqual(rec["back_stock"], 3)
        self.assertEqual(rec["quantity_on_hand"], 7)
        self.assertEqual(rec["description"], "Changed")
        self.assertEqual(rec["lookup_status"], "found")      # untouched
        self.assertEqual(rec["vendor"], "Acme Inc")          # untouched
        rec = self.db.update_fields("012000161155", {"srp": "", "cost": ""})
        self.assertIsNone(rec["srp"])       # blank price -> NULL
        self.assertIsNone(rec["cost"])

    def test_stock_split_mismatch_kept_for_recount_warning(self):
        self.db.record_scan("012000161155", dict(self.SAMPLE), ["upcitemdb"], 2)
        rec = self.db.update_fields("012000161155", {
            "shelf_stock": 1, "back_stock": 0, "quantity_on_hand": 2})
        self.assertEqual((rec["shelf_stock"], rec["back_stock"],
                          rec["quantity_on_hand"]), (1, 0, 2))
        self.db.set_quantity("012000161155", 5)
        rec = self.db.get("012000161155")
        self.assertEqual((rec["shelf_stock"], rec["back_stock"],
                          rec["quantity_on_hand"]), (5, 0, 5))
        self.db.set_quantity("012000161155", 2)
        rec = self.db.get("012000161155")
        self.assertEqual(rec["shelf_stock"] + rec["back_stock"],
                         rec["quantity_on_hand"])

    def test_update_fields_validation(self):
        self.db.record_scan("012000161155", dict(self.SAMPLE), ["upcitemdb"], 2)
        with self.assertRaises(ValueError):
            self.db.update_fields("012000161155", {"srp": "abc"})
        with self.assertRaises(ValueError):
            self.db.update_fields("012000161155", {"cost": "-1"})
        with self.assertRaises(ValueError):
            self.db.update_fields("012000161155", {"quantity_on_hand": "two"})
        with self.assertRaises(ValueError):
            self.db.update_fields("012000161155", {"back_stock": "1.5"})
        with self.assertRaises(ValueError):
            self.db.update_fields("012000161155", {"quantity_on_hand": str(10**15)})
        rec = self.db.get("012000161155")
        self.assertEqual(rec["quantity_on_hand"], 2)
        self.assertEqual(rec["title"], "Test Water 1L")  # nothing changed
        # Negative stock values are accepted so bad movement can be exposed.
        self.db.update_fields("012000161155", {"quantity_on_hand": -5})
        self.assertEqual(self.db.get("012000161155")["quantity_on_hand"], -5)
        self.db.update_fields("012000161155", {"shelf_stock": "-5", "back_stock": "0"})
        self.assertEqual(self.db.get("012000161155")["shelf_stock"], -5)
        self.assertEqual(self.db.get("012000161155")["back_stock"], 0)

    def test_set_quantity_rejects_invalid_and_huge_values(self):
        self.db.record_scan("012000161155", dict(self.SAMPLE), ["upcitemdb"], 2)
        with self.assertRaises(ValueError):
            self.db.set_quantity("012000161155", "abc")
        with self.assertRaises(ValueError):
            self.db.set_quantity("012000161155", 10**15)
        self.assertEqual(self.db.get("012000161155")["quantity_on_hand"], 2)
        self.db.set_quantity("012000161155", -3)  # negative is exposed for bad movement
        self.assertEqual(self.db.get("012000161155")["quantity_on_hand"], -3)
        self.assertEqual(self.db.get("012000161155")["shelf_stock"], -3)
        self.assertEqual(self.db.get("012000161155")["back_stock"], 0)

    def test_update_fields_missing_code(self):
        self.assertIsNone(self.db.update_fields("000000000000",
                                                {"title": "X"}))
        self.assertIsNone(self.db.get("000000000000"))  # must not insert

    def test_legacy_schema_migrates_to_vendor_srp_cost_and_stock_split(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            path = Path(tmp.name) / "legacy.db"
            conn = sqlite3.connect(path)
            conn.execute("""CREATE TABLE products (
                upc TEXT PRIMARY KEY, title TEXT DEFAULT '', brand TEXT DEFAULT '',
                manufacturer TEXT DEFAULT '', description TEXT DEFAULT '',
                category TEXT DEFAULT '', gpc_category TEXT DEFAULT '',
                size TEXT DEFAULT '', model TEXT DEFAULT '', color TEXT DEFAULT '',
                image_url TEXT DEFAULT '', lowest_price REAL, highest_price REAL,
                currency TEXT DEFAULT '', serving_size TEXT DEFAULT '',
                allergens TEXT DEFAULT '', ingredients TEXT DEFAULT '',
                nutriments TEXT DEFAULT '', lookup_status TEXT DEFAULT 'not_found',
                lookup_sources TEXT DEFAULT '', quantity_on_hand INTEGER DEFAULT 0,
                last_scanned_at TEXT DEFAULT '', created_at TEXT DEFAULT '',
                updated_at TEXT DEFAULT '', rev INTEGER DEFAULT 0,
                created_by TEXT DEFAULT '', updated_by TEXT DEFAULT '')""")
            conn.execute(
                "INSERT INTO products (upc, title, manufacturer, model, color, "
                "currency, lowest_price, highest_price, serving_size, "
                "quantity_on_hand) VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("012000161155", "Legacy Water", "Old Vendor", "M1", "Red",
                 "USD", 4.50, 5.25, "8 fl oz", 9))
            conn.commit()
            conn.close()
            db = InventoryDB(str(path))
            try:
                row = db.get("012000161155")
                self.assertEqual(row["vendor"], "Old Vendor")
                self.assertEqual(row["title"], "Legacy Water")
                self.assertAlmostEqual(row["srp"], 5.25)
                self.assertIsNone(row["cost"])
                self.assertEqual(row["shelf_stock"], 9)
                self.assertEqual(row["back_stock"], 0)
                self.assertEqual(row["quantity_on_hand"], 9)
                self.assertEqual(row["discontinued"], 0)
                for gone in ("manufacturer", "model", "color", "currency",
                             "lowest_price", "highest_price", "serving_size"):
                    self.assertNotIn(gone, row)
                cols = {r["name"] for r in db.conn.execute(
                    "PRAGMA table_info(products)")}
                self.assertNotIn("manufacturer", cols)
                self.assertIn("discontinued", cols)
                self.assertIn("manually_populated", cols)
                self.assertFalse({"model", "color", "currency", "lowest_price",
                                  "highest_price", "serving_size"} & cols)
                backup = Path(tmp.name) / "backups" / "legacy-pre-fields.db"
                self.assertTrue(backup.exists())
            finally:
                db.close()
        finally:
            tmp.cleanup()


class TestLabeledDatabases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "databases"
        self.reg = DatabaseRegistry(base_dir=self.base)
        self.legacy = self.base.parent / "inventory.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_slugify(self):
        self.assertEqual(slugify("Canned Goods"), "canned-goods")
        self.assertEqual(slugify("  Aisle 5 - Dairy!! "), "aisle-5-dairy")
        self.assertEqual(slugify(""), "database")
        self.assertEqual(slugify("---"), "database")

    def test_display_label(self):
        self.assertEqual(display_label("canned-goods"), "Canned goods")
        self.assertEqual(display_label("default"), "Default")

    def test_open_creates_labeled_file(self):
        db = self.reg.open("Beverages")
        db.record_scan("012000161155", {"title": "Water",
                                        "lookup_status": "found"},
                       ["upcitemdb"], 1)
        db.close()
        self.assertTrue((self.base / "beverages.db").is_file())

    def test_labels_are_independent(self):
        a = self.reg.open("Aisle 1")
        a.record_scan("012000161155", {"title": "Water",
                                       "lookup_status": "found"},
                      ["upcitemdb"], 2)
        a.close()
        b = self.reg.open("Aisle 2")
        self.assertIsNone(b.get("012000161155"))
        b.record_scan("012000161155", {"title": "Water",
                                       "lookup_status": "found"},
                      ["upcitemdb"], 1)
        b.close()
        reopened = self.reg.open("Aisle 1")
        self.assertEqual(reopened.get("012000161155")["quantity_on_hand"], 2)
        reopened.close()

    def test_list_labels_and_stats(self):
        for label in ("Beverages", "Canned Goods"):
            db = self.reg.open(label)
            db.record_scan("012000161155", {"lookup_status": "found"}, [], 1)
            db.close()
        labels = self.reg.list_labels()
        self.assertIn("Beverages", labels)
        self.assertIn("Canned goods", labels)
        totals = dict(self.reg.total_stats())
        self.assertEqual(totals["Beverages"]["products"], 1)

    def test_legacy_inventory_db_is_default(self):
        legacy = InventoryDB(str(self.legacy))
        legacy.record_scan("036000291452", {"title": "Cereal",
                                            "lookup_status": "found"}, [], 3)
        legacy.close()
        self.assertTrue(self.reg.exists(DEFAULT_DATABASE_LABEL))
        self.assertIn("Default", self.reg.list_labels())
        db = self.reg.open(DEFAULT_DATABASE_LABEL)
        self.assertEqual(db.path, str(self.legacy))
        self.assertEqual(db.get("036000291452")["quantity_on_hand"], 3)
        db.close()

    def test_default_created_when_no_legacy_file(self):
        db = self.reg.default_db()
        db.close()
        self.assertTrue((self.base / "default.db").is_file())

    def test_delete_labeled_database(self):
        db = self.reg.open("Chips")
        db.record_scan("012000161155", {"title": "Chips",
                                        "lookup_status": "found"}, [], 2)
        db.close()
        self.assertTrue(self.reg.exists("Chips"))
        ok, message = self.reg.delete("Chips")
        self.assertTrue(ok)
        self.assertIn("Chips", message)
        self.assertFalse(self.reg.exists("Chips"))
        self.assertFalse((self.base / "chips.db").exists())
        self.assertNotIn("Chips", self.reg.list_labels())
        # recreating the label after deletion gives a fresh empty database
        fresh = self.reg.open("Chips")
        self.assertEqual(fresh.stats()["products"], 0)
        fresh.close()

    def test_delete_default_database_refused(self):
        db = self.reg.default_db()
        db.record_scan("012000161155", {"lookup_status": "found"}, [], 1)
        db.close()
        ok, message = self.reg.delete(DEFAULT_DATABASE_LABEL)
        self.assertFalse(ok)
        self.assertIn("protected", message)
        self.assertTrue(self.reg.exists(DEFAULT_DATABASE_LABEL))
        db = self.reg.open(DEFAULT_DATABASE_LABEL)
        self.assertEqual(db.stats()["products"], 1)
        db.close()

    def test_delete_missing_database_refused(self):
        ok, message = self.reg.delete("No Such Aisle")
        self.assertFalse(ok)
        self.assertIn("No database", message)

    def test_delete_removes_sqlite_sidecars(self):
        db = self.reg.open("Chips")
        db.record_scan("012000161155", {"lookup_status": "found"}, [], 1)
        db.close()
        base = self.base / "chips.db"
        sidecars = [Path(str(base) + "-wal"), Path(str(base) + "-shm")]
        for p in sidecars:
            p.write_bytes(b"stub")
        ok, _ = self.reg.delete("Chips")
        self.assertTrue(ok)
        self.assertFalse(base.exists())
        for p in sidecars:
            self.assertFalse(p.exists())

    def test_order_defaults_to_alphabetical(self):
        for label in ("Produce", "Chips", "Beverages"):
            db = self.reg.open(label)
            db.close()
        self.assertEqual(self.reg.list_labels(),
                         ["Beverages", "Chips", "Produce"])

    def test_set_order_persists_across_registry_instances(self):
        for label in ("Produce", "Chips", "Beverages"):
            db = self.reg.open(label)
            db.close()
        self.reg.set_order(["Produce", "Beverages", "Chips"])
        self.assertEqual(self.reg.list_labels(),
                         ["Produce", "Beverages", "Chips"])
        reopened = DatabaseRegistry(base_dir=self.base)
        self.assertEqual(reopened.list_labels(),
                         ["Produce", "Beverages", "Chips"])

    def test_order_skips_missing_and_appends_new_labels(self):
        for label in ("Produce", "Chips"):
            db = self.reg.open(label)
            db.close()
        self.reg.set_order(["Vanished", "Produce"])
        self.assertEqual(self.reg.list_labels(), ["Produce", "Chips"])
        db = self.reg.open("Beverages")
        db.close()
        self.assertEqual(self.reg.list_labels(),
                         ["Produce", "Beverages", "Chips"])

    def test_rename_database_moves_file_and_keeps_data(self):
        db = self.reg.open("Chips")
        db.record_scan("012000161155", {"title": "Chips",
                                        "lookup_status": "found"}, [], 2)
        db.close()
        self.assertTrue(self.reg.exists("Chips"))
        ok, message = self.reg.rename("Chips", "Snack Aisle")
        self.assertTrue(ok)
        self.assertIn("Snack aisle", message)
        self.assertFalse((self.base / "chips.db").exists())
        self.assertTrue((self.base / "snack-aisle.db").is_file())
        self.assertEqual(self.reg.list_labels(), ["Snack aisle"])
        db = self.reg.open("Snack Aisle")
        self.assertEqual(db.stats()["products"], 1)
        self.assertEqual(db.get("012000161155")["quantity_on_hand"], 2)
        db.close()

    def test_rename_keeps_position_in_saved_order(self):
        for label in ("Produce", "Chips", "Beverages"):
            db = self.reg.open(label)
            db.close()
        self.reg.set_order(["Produce", "Chips", "Beverages"])
        ok, _ = self.reg.rename("Chips", "Snacks")
        self.assertTrue(ok)
        self.assertEqual(self.reg.list_labels(),
                         ["Produce", "Snacks", "Beverages"])

    def test_rename_refusals(self):
        for label in ("Chips", "Produce"):
            db = self.reg.open(label)
            db.close()
        self.assertFalse(self.reg.rename("Chips", "")[0])
        self.assertFalse(self.reg.rename("Chips", "Produce")[0])    # collision
        self.assertFalse(self.reg.rename("Missing", "X")[0])
        self.assertFalse(self.reg.rename(DEFAULT_DATABASE_LABEL, "X")[0])
        self.assertFalse(self.reg.rename("Chips", "Chips")[0])      # unchanged
        self.assertTrue((self.base / "chips.db").is_file())         # untouched
        self.assertTrue((self.base / "produce.db").is_file())

    def test_delete_prunes_saved_order(self):
        for label in ("Produce", "Chips"):
            db = self.reg.open(label)
            db.close()
        self.reg.set_order(["Chips", "Produce"])
        ok, _ = self.reg.delete("Chips")
        self.assertTrue(ok)
        self.assertEqual(self.reg.list_labels(), ["Produce"])
        db = self.reg.open("Chips")   # recreated labels land after ordered ones
        db.close()
        self.assertEqual(self.reg.list_labels(), ["Produce", "Chips"])

    def test_copy_creates_numbered_clone(self):
        db = self.reg.open("Chips")
        db.record_scan("012000161155", {"title": "Chips",
                                        "lookup_status": "found"}, [], 2)
        db.close()
        self.assertEqual(self.reg.copy_target("Chips"), "Chips 2")
        ok, message = self.reg.copy("Chips")
        self.assertTrue(ok)
        self.assertIn("Chips 2", message)
        self.assertTrue((self.base / "chips-2.db").is_file())
        clone = self.reg.open("Chips 2")
        self.assertEqual(clone.stats()["products"], 1)
        self.assertEqual(clone.stats()["units"], 2)
        self.assertEqual(clone.get("012000161155")["quantity_on_hand"], 2)
        # the clone is independent from the original
        clone.record_scan("036000291452", {"lookup_status": "found"}, [], 1)
        clone.close()
        orig = self.reg.open("Chips")
        self.assertEqual(orig.stats()["products"], 1)
        orig.close()
        # next copy increments the number
        self.assertEqual(self.reg.copy_target("Chips"), "Chips 3")
        self.assertTrue(self.reg.copy("Chips")[0])
        self.assertTrue((self.base / "chips-3.db").is_file())

    def test_copy_numbered_source_continues_numbering(self):
        for label in ("Chips", "Chips 2"):
            db = self.reg.open(label)
            db.close()
        self.assertEqual(self.reg.copy_target("Chips 2"), "Chips 3")

    def test_copy_default_and_order_placement(self):
        db = self.reg.default_db()
        db.record_scan("012000161155", {"lookup_status": "found"}, [], 1)
        db.close()
        db = self.reg.open("Produce")
        db.close()
        self.reg.set_order(["Default", "Produce"])
        ok, message = self.reg.copy("Default")
        self.assertTrue(ok)
        self.assertIn("Default 2", message)
        self.assertTrue(self.reg.exists("Default 2"))
        # placed right after its source in the saved order
        self.assertEqual(self.reg.list_labels(),
                         ["Default", "Default 2", "Produce"])
        clone = self.reg.open("Default 2")
        self.assertEqual(clone.stats()["products"], 1)
        clone.close()

    def test_copy_missing_database_refused(self):
        ok, message = self.reg.copy("Ghost")
        self.assertFalse(ok)
        self.assertIn("No database", message)


class TestLookupChain(unittest.TestCase):
    """Offline tests for the linear provider chain (providers are faked)."""

    def setUp(self):
        self._saved = inventory_db.PROVIDERS

    def tearDown(self):
        inventory_db.PROVIDERS = self._saved

    def _fake(self, *outcomes):
        """Install fake providers; returns the list of (name, code) calls."""
        calls = []

        def make(name, outcome):
            def provider(code):
                calls.append((name, code))
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            return provider

        inventory_db.PROVIDERS = [
            (f"p{i + 1}", make(f"p{i + 1}", outcome))
            for i, outcome in enumerate(outcomes)]
        return calls

    def test_linear_fallback_first_hit_wins(self):
        calls = self._fake(
            ("not_found", {}),
            ("found", {"title": "Widget", "brand": "Acme"}),
            ("found", {"title": "MUST NOT BE CALLED"}),
        )
        info, hits, had_error = inventory_db.lookup_chain("012000161155")
        self.assertEqual(info["lookup_status"], "found")
        self.assertEqual(info["title"], "Widget")
        self.assertEqual(hits, ["p2"])
        self.assertFalse(had_error)
        self.assertEqual([c[0] for c in calls], ["p1", "p2"])  # p3 skipped

    def test_network_error_skips_on_to_next_provider(self):
        calls = self._fake(
            OSError("offline"),
            ("found", {"title": "Recovered"}),
        )
        info, hits, had_error = inventory_db.lookup_chain("012000161155")
        self.assertEqual(info["lookup_status"], "found")
        self.assertEqual(hits, ["p2"])
        self.assertTrue(had_error)   # tells the queue worker retries happened
        self.assertEqual([c[0] for c in calls], ["p1", "p2"])

    def test_all_not_found_is_clean(self):
        calls = self._fake(("not_found", {}), ("not_found", {}),
                           ("not_found", {}))
        info, hits, had_error = inventory_db.lookup_chain("012000161155")
        self.assertEqual(info, {"lookup_status": "not_found"})
        self.assertEqual(hits, [])
        self.assertFalse(had_error)
        self.assertEqual(len(calls), 3)

    def test_chain_stops_early_when_connection_is_down(self):
        calls = self._fake(OSError("dns"), OSError("dns"),
                           ("found", {"title": "Never reached"}))
        info, hits, had_error = inventory_db.lookup_chain("012000161155")
        self.assertEqual(info["lookup_status"], "not_found")
        self.assertEqual(hits, [])
        self.assertTrue(had_error)
        self.assertEqual(len(calls), 2)   # stopped after two straight errors

    def test_error_then_clean_answer_resets_error_streak(self):
        calls = self._fake(OSError("flaky"), ("not_found", {}),
                           ("found", {"title": "Third"}))
        info, hits, had_error = inventory_db.lookup_chain("012000161155")
        self.assertEqual(info["title"], "Third")
        self.assertEqual(hits, ["p3"])
        self.assertTrue(had_error)
        self.assertEqual(len(calls), 3)

    def test_real_provider_order_and_names(self):
        inventory_db.PROVIDERS = self._saved
        names = [name for name, _ in inventory_db.PROVIDERS]
        self.assertEqual(names, [
            "openfoodfacts", "openbeautyfacts", "openpetfoodfacts",
            "openproductsfacts", "upcitemdb", "opengtindb", "openlibrary"])
        self.assertEqual(len(names), len(set(names)))

    def test_parse_opengtindb(self):
        ok_text = ("\nerror=0\n---\nname=Test Water\n"
                   "detailname=Test Water 1L\nvendor=Acme\n"
                   "maincat=Beverages\nsubcat=Water\ndescr=Tasty\n")
        parsed = inventory_db.parse_opengtindb(ok_text)
        self.assertEqual(parsed["title"], "Test Water 1L")
        self.assertEqual(parsed["brand"], "Acme")
        self.assertEqual(parsed["category"], "Beverages > Water")
        self.assertIsNone(inventory_db.parse_opengtindb("\nerror=5\n---\n"))
        self.assertIsNone(inventory_db.parse_opengtindb("\nerror=0\n---\n"))


class _FakeResponse:
    def __init__(self, body: str):
        self._body = body.encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeUrlOpen:
    """Mock urllib.request.urlopen backed by a URL -> (status, body) handler."""

    def __init__(self, handler):
        self.handler = handler
        self.urls: list[str] = []

    def __call__(self, req, timeout=None):
        url = getattr(req, "full_url", None) or str(req)
        self.urls.append(url)
        result = self.handler(url)
        status, body = result if isinstance(result, tuple) else (200, result)
        if status == "network":
            raise urllib.error.URLError("connection refused")
        if status == 404:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))
        if status >= 500:
            raise urllib.error.HTTPError(url, status, "Server Error", {}, io.BytesIO(b""))
        text = body if isinstance(body, str) else json.dumps(body)
        return _FakeResponse(text)


class TestLookupHttpMocked(unittest.TestCase):
    """Provider mapping + merging through lookup_chain with mocked HTTP."""

    def _run(self, handler, code="036000291452", attempts=1):
        opener = _FakeUrlOpen(handler)
        with mock.patch("urllib.request.urlopen", opener):
            for _ in range(attempts - 1):
                inventory_db.lookup_chain(code)
            return inventory_db.lookup_chain(code), opener

    def test_off_json_mapping_merges_and_normalizes(self):
        payload = {
            "status": 1,
            "product": {
                "product_name": "Potato Chips Sea Salt",
                "product_name_en": "Potato Chips Sea Salt",
                "brands": "KETTLE BRAND,Other Co",
                "manufacturing_places": "USA",
                "generic_name": "Crispy chips",
                "categories": "Snacks > Chips",
                "quantity": "368 g",
                "serving_size": "28 g",
                "serving_quantity": 28,
                "image_front_url": "https://img.example/front.jpg",
                "allergens": "milk",
                "ingredients_text": "Potatoes, oil",
                "nutriments": {"energy_100g": 500},
            },
        }

        def handler(url):
            if "world.openfoodfacts.org" in url:
                return 200, payload
            raise AssertionError(f"unexpected provider request: {url}")

        (info, hits, had_error), opener = self._run(handler)
        self.assertEqual(hits, ["openfoodfacts"])
        self.assertFalse(had_error)
        self.assertEqual(len(opener.urls), 1)
        self.assertIn("world.openfoodfacts.org/api/v2/product/036000291452.json",
                      opener.urls[0])
        self.assertEqual(info["lookup_status"], "found")
        self.assertEqual(info["title"], "Potato Chips Sea Salt")
        self.assertEqual(info["brand"], "Kettle Brand")
        self.assertEqual(info["vendor"], "USA")
        self.assertEqual(info["description"], "Crispy chips")
        self.assertEqual(info["size"], "13 oz")
        self.assertNotIn("serving_size", info)
        self.assertNotIn("lowest_price", info)
        self.assertNotIn("highest_price", info)
        self.assertEqual(info["category"], "Chips & Crisps")
        self.assertEqual(info["image_url"], "https://img.example/front.jpg")
        self.assertEqual(info["allergens"], "milk")
        self.assertEqual(info["ingredients"], "Potatoes, oil")
        self.assertEqual(json.loads(info["nutriments"]), {"energy_100g": 500})

    def test_first_hit_beauty_facts_skips_later_providers(self):
        def handler(url):
            if "world.openfoodfacts.org" in url:
                return 200, {"status": 0}
            if "world.openbeautyfacts.org" in url:
                return 200, {
                    "status": 1,
                    "product": {
                        "product_name": "Vanishing Cream",
                        "brands": "nivea,Beiersdorf",
                        "categories": "Skin Care",
                        "quantity": "200 ml",
                    },
                }
            raise AssertionError(f"unexpected provider request: {url}")

        (info, hits, had_error), opener = self._run(handler)
        self.assertEqual(hits, ["openbeautyfacts"])
        self.assertFalse(had_error)
        self.assertEqual(info["title"], "Vanishing Cream")
        self.assertEqual(info["brand"], "Nivea")
        self.assertEqual(info["size"], "6.8 fl oz")
        # 404/not-found responses do not set had_error and stop after a hit.
        self.assertEqual(len(opener.urls), 2)
        self.assertIn("world.openbeautyfacts.org", opener.urls[1])
        self.assertFalse(any("openpetfoodfacts" in u for u in opener.urls))

    def test_404s_fall_through_to_upcitemdb_mapping(self):
        def handler(url):
            if "/api/v2/product/" in url:
                return 404, ""
            if "api.upcitemdb.com" in url:
                return 200, {
                    "items": [{
                        "title": "Cola 12 fl oz",
                        "brand": "coca-cola",
                        "manufacturer": "Coca-Cola Company",
                        "description": "Classic cola",
                        "category": "Beverages",
                        "size": "12 fl oz",
                        "model": "MK-01",
                        "color": "Red",
                        "images": ["https://img.example/cola.jpg"],
                        "offers": [
                            {"price": 1.99, "currency": "USD"},
                            {"price": 2.49, "currency": "USD"},
                        ],
                    }],
                }
            raise AssertionError(f"unexpected provider request: {url}")

        (info, hits, had_error), opener = self._run(handler)
        self.assertEqual(hits, ["upcitemdb"])
        self.assertFalse(had_error)
        self.assertEqual(len(opener.urls), 5)
        self.assertEqual(info["title"], "Cola 12 fl oz")
        self.assertEqual(info["brand"], "Coca-Cola")
        self.assertEqual(info["vendor"], "Coca-Cola Company")
        self.assertEqual(info["size"], "12 fl oz")
        self.assertEqual(info["category"], "Beverages")
        self.assertNotIn("lowest_price", info)
        self.assertNotIn("highest_price", info)
        self.assertNotIn("currency", info)
        self.assertNotIn("model", info)
        self.assertNotIn("color", info)
        self.assertEqual(info["image_url"], "https://img.example/cola.jpg")

    def test_opengtindb_text_mapping(self):
        body = "\n".join([
            "---", "error=0", "detailname=Test Cola", "vendor=ACME CORP",
            "maincat=Getränke", "subcat=Cola", "descr=Sparkling", "---", "",
        ])

        def handler(url):
            if "/api/v2/product/" in url:
                return 404, ""
            if "api.upcitemdb.com" in url:
                return 200, {"items": []}
            if "opengtindb.org" in url:
                return 200, body
            raise AssertionError(f"unexpected provider request: {url}")

        (info, hits, had_error), opener = self._run(handler)
        self.assertEqual(hits, ["opengtindb"])
        self.assertFalse(had_error)
        self.assertEqual(len(opener.urls), 6)
        self.assertEqual(info["title"], "Test Cola")
        self.assertEqual(info["brand"], "Acme Corp")
        self.assertEqual(info["description"], "Sparkling")
        self.assertEqual(info["category"], "Beverages")

    def test_opengtindb_demo_rate_limit_is_not_found(self):
        def handler(url):
            if "/api/v2/product/" in url:
                return 404, ""
            if "api.upcitemdb.com" in url:
                return 200, {"items": []}
            if "opengtindb.org" in url:
                return 200, "error=5\n---\n"
            raise AssertionError(f"unexpected provider request: {url}")

        (info, hits, had_error), opener = self._run(handler, code="012345678905")
        self.assertEqual(info, {"lookup_status": "not_found"})
        self.assertEqual(hits, [])
        self.assertFalse(had_error)
        self.assertFalse(any("openlibrary.org" in u for u in opener.urls))

    def test_openlibrary_isbn_mapping_and_gate(self):
        def handler(url):
            if "/api/v2/product/" in url:
                return 404, ""
            if "api.upcitemdb.com" in url:
                return 200, {"items": []}
            if "opengtindb.org" in url:
                return 200, "error=5\n"
            if "openlibrary.org" in url:
                return 200, {
                    "title": "The Pragmatic Programmer",
                    "publishers": ["Addison-Wesley Professional"],
                    "covers": [12345],
                    "number_of_pages": 352,
                }
            raise AssertionError(f"unexpected provider request: {url}")

        (info, hits, had_error), opener = self._run(handler, code="9780132350884")
        self.assertEqual(hits, ["openlibrary"])
        self.assertFalse(had_error)
        self.assertEqual(info["title"], "The Pragmatic Programmer")
        self.assertEqual(info["brand"], "Addison-Wesley Professional")
        self.assertEqual(info["size"], "352 pages")
        self.assertEqual(info["category"], "")
        self.assertEqual(info["image_url"],
                         "https://covers.openlibrary.org/b/id/12345-L.jpg")
        self.assertIn("openlibrary.org/isbn/9780132350884.json", opener.urls[-1])

        # Non-ISBN barcodes never hit Open Library.
        (info2, hits2, had_error2), opener2 = self._run(
            handler, code="012345678905")
        self.assertEqual(info2, {"lookup_status": "not_found"})
        self.assertEqual(hits2, [])
        self.assertFalse(had_error2)
        self.assertFalse(any("openlibrary.org" in u for u in opener2.urls))

    def test_two_consecutive_provider_errors_stop_the_chain(self):
        def handler(url):
            return "network", ""

        (info, hits, had_error), opener = self._run(handler)
        self.assertEqual(info, {"lookup_status": "not_found"})
        self.assertEqual(hits, [])
        self.assertTrue(had_error)
        self.assertEqual(len(opener.urls), 2)
        self.assertIn("world.openfoodfacts.org", opener.urls[0])
        self.assertIn("world.openbeautyfacts.org", opener.urls[1])

    def test_error_then_success_reports_had_error(self):
        def handler(url):
            if "world.openfoodfacts.org" in url:
                return "network", ""
            if "world.openbeautyfacts.org" in url:
                return 200, {
                    "status": 1,
                    "product": {
                        "product_name": "Hand Soap",
                        "brands": "soft soap",
                        "quantity": "12 fl oz",
                    },
                }
            raise AssertionError(f"unexpected provider request: {url}")

        (info, hits, had_error), opener = self._run(handler)
        self.assertEqual(hits, ["openbeautyfacts"])
        self.assertTrue(had_error)
        self.assertEqual(info["title"], "Hand Soap")
        self.assertEqual(len(opener.urls), 2)


class TestTableSorting(unittest.TestCase):
    ROWS = [
        {"upc": "012000161155", "title": "water", "brand": "Acme",
         "category": "Drinks", "size": "1 L", "quantity_on_hand": 3,
         "lookup_status": "found"},
        {"upc": "036000291452", "title": "Apple Juice", "brand": "beta",
         "category": "Drinks", "size": "2 L", "quantity_on_hand": 10,
         "lookup_status": "not_found"},
        {"upc": "5449000000996", "title": "COLA", "brand": "", "category": "",
         "size": "330 ml", "quantity_on_hand": 2, "lookup_status": "found"},
    ]

    def test_title_sort_asc_and_desc_is_case_insensitive(self):
        asc = sort_rows(self.ROWS, "title", descending=False)
        self.assertEqual([r["title"] for r in asc],
                         ["Apple Juice", "COLA", "water"])
        desc = sort_rows(self.ROWS, "title", descending=True)
        self.assertEqual([r["title"] for r in desc],
                         ["water", "COLA", "Apple Juice"])

    def test_qty_sort_is_numeric_not_lexicographic(self):
        asc = sort_rows(self.ROWS, "qty")
        self.assertEqual([r["quantity_on_hand"] for r in asc], [2, 3, 10])
        desc = sort_rows(self.ROWS, "qty", descending=True)
        self.assertEqual([r["quantity_on_hand"] for r in desc], [10, 3, 2])

    def test_brand_upc_status_sort_and_unknown_column(self):
        self.assertEqual([r["brand"] for r in sort_rows(self.ROWS, "brand")],
                         ["", "Acme", "beta"])
        self.assertEqual([r["upc"] for r in sort_rows(self.ROWS, "upc")],
                         ["012000161155", "036000291452", "5449000000996"])
        self.assertEqual(
            [r["lookup_status"] for r in sort_rows(self.ROWS, "status")],
            ["found", "found", "not_found"])
        unchanged = sort_rows(self.ROWS, "no-such-column", descending=True)
        self.assertEqual(unchanged, self.ROWS)
        self.assertIsNot(unchanged, self.ROWS)   # returns a copy


class _FakeVar:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class _FakeLabel:
    def __init__(self):
        self.visible = False

    def grid(self):
        self.visible = True

    def grid_remove(self):
        self.visible = False


class TestStockWarning(unittest.TestCase):
    def _dialog(self, shelf, back, qty):
        dlg = DetailPopover.__new__(DetailPopover)
        dlg.vars = {"shelf_stock": _FakeVar(str(shelf)),
                    "back_stock": _FakeVar(str(back)),
                    "quantity_on_hand": _FakeVar(str(qty))}
        dlg.stock_warning_var = _FakeVar("")
        dlg.stock_warning_label = _FakeLabel()
        return dlg

    def test_mismatch_shows_recount_warning_and_match_hides_it(self):
        dlg = self._dialog(3, 2, 6)
        dlg._update_stock_warning()
        self.assertTrue(dlg.stock_warning_label.visible)
        text = dlg.stock_warning_var.get()
        self.assertIn("Stock needs to be rechecked", text)
        self.assertIn("shelf stock + back stock (5)", text)
        self.assertIn("quantity on hand (6)", text)
        self.assertIn("recount", text)
        dlg.vars["quantity_on_hand"].set("5")
        dlg._update_stock_warning()
        self.assertFalse(dlg.stock_warning_label.visible)
        self.assertEqual(dlg.stock_warning_var.get(), "")

    def test_invalid_or_negative_stock_shows_warning(self):
        dlg = self._dialog(1, -1, 2)
        dlg._update_stock_warning()
        self.assertTrue(dlg.stock_warning_label.visible)
        self.assertIn("Stock needs to be rechecked", dlg.stock_warning_var.get())
        dlg = self._dialog("", "1", "2")
        dlg.vars["shelf_stock"] = _FakeVar("x")
        dlg._update_stock_warning()
        self.assertTrue(dlg.stock_warning_label.visible)
        self.assertIn("whole numbers", dlg.stock_warning_var.get())
        dlg = self._dialog("-3", "0", "-3")
        dlg._update_stock_warning()
        self.assertFalse(dlg.stock_warning_label.visible)
        self.assertEqual(dlg.stock_warning_var.get(), "")


class _FakeSelectionTree:
    """Minimal Treeview stand-in: display children + selection tuple."""
    def __init__(self, children, selected=()):
        self._children = list(children)
        self._selection = tuple(selected)

    def get_children(self):
        return tuple(self._children)

    def selection(self):
        return self._selection


class TestBulkRelookup(unittest.TestCase):
    def _app(self, children, selected):
        app = ScannerApp.__new__(ScannerApp)
        app.tree = _FakeSelectionTree(children, selected)  # type: ignore[assignment]
        app.live_mode = False
        return app

    def test_selected_codes_returns_all_selected_in_screen_order(self):
        app = self._app(["a", "b", "c", "d"], ("c", "a", "d"))
        self.assertEqual(app._selected_codes(), ["a", "c", "d"])
        self.assertEqual(app._selected_code(), "a")

    def test_refresh_selected_queues_every_selected_row(self):
        app = self._app(["a", "b", "c"], ("c", "a", "b"))
        queued, logs = [], []
        app._queue_refresh = lambda code, log=True: (queued.append(code) or True)
        app._log = logs.append
        app._update_queue_status = lambda: None
        app._refresh_selected()
        self.assertEqual(queued, ["a", "b", "c"])
        self.assertIn("Queued 3 products for re-lookup.", logs[-1])

    def test_refresh_selected_reports_already_queued_without_dropping_others(self):
        app = self._app(["a", "b", "c"], ("a", "c"))
        queued = []
        def fake_queue(code, log=True):
            if code == "a":
                return False
            queued.append(code)
            return True
        app._queue_refresh = fake_queue
        logs = []
        app._log = logs.append
        app._update_queue_status = lambda: None
        app._refresh_selected()
        self.assertEqual(queued, ["c"])
        self.assertIn("Queued 1 product for re-lookup (1 already queued or running).", logs[-1])

    def test_refresh_selected_with_no_selection_logs_hint(self):
        app = self._app(["a", "b"], ())
        logs = []
        app._log = logs.append
        app._update_queue_status = lambda: None
        app._refresh_selected()
        self.assertEqual(logs, ["Select at least one product row first."])

    def test_refresh_selected_live_mode_queues_all_selected_jobs(self):
        app = self._app(["a", "b", "c"], ("c", "a", "b"))
        app.live_mode = True
        app.label = "Dairy"
        app._live_q = queue.Queue()
        app._live_relookup_codes = set()
        app._live_pending = 0
        app._live_cfg = {"url": "http://example.invalid", "token": "test"}
        app._log = lambda msg: None
        app._update_queue_status = lambda: None
        app._refresh_selected()
        items = []
        while not app._live_q.empty():
            items.append(app._live_q.get_nowait())
        self.assertEqual([item["code"] for item in items], ["a", "b", "c"])
        self.assertTrue(all(item["action"] == "relookup" for item in items))
        self.assertEqual({item["db"] for item in items}, {"dairy"})
        self.assertEqual(app._live_pending, 3)
        self.assertEqual(app._live_relookup_codes, {"a", "b", "c"})


class TestBulkDelete(unittest.TestCase):
    class _FakeDb:
        def __init__(self, codes):
            self.codes = set(codes)
            self.deleted = []
        def delete(self, code):
            self.deleted.append(code)
            if code not in self.codes:
                return False
            self.codes.remove(code)
            return True

    def _app(self, children, selected):
        app = ScannerApp.__new__(ScannerApp)
        app.tree = _FakeSelectionTree(children, selected)  # type: ignore[assignment]
        app.label = "Dairy"
        app.live_mode = False
        app.db = self._FakeDb(children)
        app._current_slug = lambda: "dairy"
        app._cancelled = []
        app._cancel_pending_code = lambda slug, code: app._cancelled.append((slug, code))
        app.logs = []
        app._log = app.logs.append
        app._update_queue_status = lambda: None
        app.refreshed = 0
        app.refresh_list = lambda prefer_code=None: setattr(app, "refreshed", app.refreshed + 1)
        return app

    def test_delete_selected_removes_all_multi_selected_rows_in_order(self):
        app = self._app(["a", "b", "c", "d"], ("d", "b", "a"))
        with mock.patch("scanner_app.messagebox.askyesno", return_value=True) as ask:
            app._delete_selected()
        self.assertEqual(app.db.deleted, ["a", "b", "d"])
        self.assertEqual(app._cancelled, [("dairy", "a"), ("dairy", "b"), ("dairy", "d")])
        self.assertIn("3 selected products", ask.call_args.args[1])
        self.assertIn("Deleted 3 of 3 selected products from Dairy.", app.logs)
        self.assertEqual(app.refreshed, 1)

    def test_delete_selected_cancel_leaves_rows(self):
        app = self._app(["a", "b"], ("a", "b"))
        with mock.patch("scanner_app.messagebox.askyesno", return_value=False):
            app._delete_selected()
        self.assertEqual(app.db.deleted, [])
        self.assertEqual(app.refreshed, 0)

    def test_delete_selected_single_uses_single_delete_prompt(self):
        app = self._app(["a", "b"], ("b",))
        with mock.patch("scanner_app.messagebox.askyesno", return_value=True) as ask:
            app._delete_selected()
        self.assertEqual(app.db.deleted, ["b"])
        self.assertEqual(ask.call_args.args[0], "Delete product")
        self.assertEqual(app.logs, ["b: deleted"])


class TestUnitConversion(unittest.TestCase):
    """Imported weights/measures are converted metric -> English units."""

    def test_grams_to_imperial(self):
        g2o = inventory_db.grams_to_imperial
        cases = {14.175: "0.5 oz", 28: "1 oz", 28.349: "1 oz", 30: "1.1 oz",
                 141: "5 oz", 142: "5 oz", 170: "6 oz", 204: "7.2 oz",
                 209: "7.4 oz", 212: "7.5 oz", 226.8: "8 oz", 286: "10 oz",
                 368: "13 oz", 453.59237: "1 lb", 3000: "6.6 lb"}
        for grams, expected in cases.items():
            self.assertEqual(g2o(grams), expected, grams)

    def test_ml_to_floz(self):
        m2f = inventory_db.ml_to_floz
        self.assertEqual(m2f(330), "11.2 fl oz")
        self.assertEqual(m2f(355), "12 fl oz")
        self.assertEqual(m2f(500), "16.9 fl oz")
        self.assertEqual(m2f(1000), "33.8 fl oz")
        self.assertEqual(m2f(2000), "67.6 fl oz")

    def test_size_strings(self):
        f = inventory_db.to_english_measures
        cases = {
            "28 g": "1 oz", "368g": "13 oz", "226.8 g": "8 oz",
            "170 g / 6 Oz": "6 oz", "5 Oz / 140 g": "5 oz",
            "5 oz (142 g)": "5 oz", "7 oz (198 g)": "7 oz",
            "4.6oz (130g)": "4.6 oz", "7oz Bag": "7 oz Bag",
            "Case of 8 X 5.6 Oz": "Case of 8 X 5.6 oz",
            "8 Ounce": "8 oz", "12oz": "12 oz", "5oz.": "5 oz",
            "8.00 oz": "8 oz", "16.9 fl oz": "16.9 fl oz",
            "330 ml": "11.2 fl oz", "2 L": "67.6 fl oz",
            "2 L (67.6 fl oz)": "67.6 fl oz",
            "5XL": "5XL", "Pack of 1": "Pack of 1",
        }
        for src_text, expected in cases.items():
            self.assertEqual(f(src_text), expected, src_text)

    def test_bare_grams_only_when_requested(self):
        f = inventory_db.to_english_measures
        self.assertEqual(f("28", bare_grams=True), "1 oz")
        self.assertEqual(f("28.349523125", bare_grams=True), "1 oz")
        self.assertEqual(f("30", bare_grams=True), "1.1 oz")
        self.assertEqual(f("1", bare_grams=True), "1")       # not a weight
        self.assertEqual(f("28"), "28")                       # serving default

    def test_serving_strings(self):
        f = inventory_db.to_english_measures
        cases = {
            "1 portion (30 g)": "1 portion (1.1 oz)",
            "8 chips (28 g)": "8 chips (1 oz)",
            "1 serving (28 g) - 10 chips": "1 serving (1 oz) - 10 chips",
            "1 ONZ (28 g)": "1 oz", "0.50 ONZ (14 g)": "0.5 oz",
            "1/2 oz (14 g)": "1/2 oz", "1 oz about (28 g)": "1 oz",
            "1oz (28g/about 8 chips)": "1 oz (about 8 chips)",
            "28 g (28 g)": "1 oz",
            "0.667 CUP | ABOUT (28 g)": "0.667 CUP | ABOUT (1 oz)",
            "1 bottle (3000 g)": "1 bottle (6.6 lb)",
        }
        for src_text, expected in cases.items():
            self.assertEqual(f(src_text), expected, src_text)

    def test_conversion_is_idempotent(self):
        f = inventory_db.to_english_measures
        for s in ("1 oz", "7.2 oz", "1 portion (1 oz)", "6.6 lb",
                  "16.9 fl oz", "7 oz Bag", "Case of 8 X 5.6 oz",
                  "0.667 CUP | ABOUT (1 oz)", "1 oz (about 8 chips)"):
            self.assertEqual(f(f(s)), s, s)

    def test_lookup_chain_converts_imported_measures(self):
        """Provider output with metric units is stored in English units."""
        saved = inventory_db.PROVIDERS
        inventory_db.PROVIDERS = [("p1", lambda code: ("found", {
            "title": "Test Drink", "size": "2 L", "vendor": "Test Co"}))]
        try:
            info, hits, had_error = inventory_db.lookup_chain("5449000000996")
        finally:
            inventory_db.PROVIDERS = saved
        self.assertEqual(info["lookup_status"], "found")
        self.assertEqual(info["size"], "67.6 fl oz")
        self.assertEqual(info["vendor"], "Test Co")
        self.assertNotIn("serving_size", info)

    def test_lookup_chain_converts_bare_serving_quantity_size(self):
        saved = inventory_db.PROVIDERS
        inventory_db.PROVIDERS = [("p1", lambda code: ("found", {
            "title": "Chips", "size": "28"}))]
        try:
            info, hits, had_error = inventory_db.lookup_chain("012000161155")
        finally:
            inventory_db.PROVIDERS = saved
        self.assertEqual(info["size"], "1 oz")


class TestGS1AndGpc(unittest.TestCase):
    """GTIN-14 zero-padding, GS1 lookup URL and the GPC category field."""

    def test_gtin14_zero_pads_upc_a(self):
        self.assertEqual(inventory_db.gtin14("850077328084"), "00850077328084")
        self.assertEqual(inventory_db.gtin14("0850077328084"), "00850077328084")
        self.assertEqual(inventory_db.gtin14("00850077328084"), "00850077328084")
        self.assertEqual(inventory_db.gtin14(" 850077328084 "), "00850077328084")
        self.assertEqual(inventory_db.gtin14(""), "")

    def test_gs1_verified_url_uses_gtin14(self):
        self.assertEqual(
            inventory_db.gs1_verified_url("850077328084"),
            "https://www.gs1.org/services/verified-by-gs1/results"
            "?gtin=00850077328084")

    def test_gpc_category_stored_edited_and_searchable(self):
        self.assertIn("gpc_category", inventory_db.ALL_FIELDS)
        self.assertIn("gpc_category", inventory_db.EDITABLE_FIELDS)
        with tempfile.TemporaryDirectory() as tmp:
            db = InventoryDB(os.path.join(tmp, "test.db"))
            try:
                db.record_scan("850077328084", {
                    "title": "Test Chips",
                    "gpc_category": "Chips/Crisps/Snack Fries",
                    "lookup_status": "found"}, ["test"], 1)
                row = db.get("850077328084")
                self.assertEqual(row["gpc_category"],
                                 "Chips/Crisps/Snack Fries")
                self.assertEqual(
                    [r["upc"] for r in db.search("Snack Fries")],
                    ["850077328084"])
                db.update_fields("850077328084",
                                 {"gpc_category": "Salty Snacks"})
                self.assertEqual(db.get("850077328084")["gpc_category"],
                                 "Salty Snacks")
                self.assertIsNone(db.update_fields("missing",
                                                   {"gpc_category": "x"}))
            finally:
                db.close()

    def test_old_database_gains_gpc_category_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            con = sqlite3.connect(path)
            con.execute("CREATE TABLE products (upc TEXT PRIMARY KEY, "
                        "title TEXT DEFAULT '', quantity_on_hand INTEGER "
                        "DEFAULT 0, last_scanned_at TEXT DEFAULT '', "
                        "created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '')")
            con.execute("INSERT INTO products (upc, title, quantity_on_hand) "
                        "VALUES ('012000161155', 'Old product', 1)")
            con.commit()
            con.close()
            db = InventoryDB(path)
            try:
                row = db.get("012000161155")
                self.assertIn("gpc_category", row)
                self.assertEqual(row["gpc_category"], "")
                db.update_fields("012000161155",
                                 {"gpc_category": "Chips/Crisps/Snack Fries"})
                self.assertEqual(db.get("012000161155")["gpc_category"],
                                 "Chips/Crisps/Snack Fries")
            finally:
                db.close()


class TestBrandNormalization(unittest.TestCase):
    """Imported brand names share one spacing/capitalization style."""

    def test_case_normalization(self):
        nb = inventory_db.normalize_brand
        cases = {
            "KETTLE BRAND": "Kettle Brand",
            "BOULDER CANYON": "Boulder Canyon",
            "BOOM CHICKA POP": "Boom Chicka Pop",
            "HIPPEAS": "Hippeas",
            "EPIC": "Epic",
            "Late JULY": "Late July",
            "living intentions": "Living Intentions",
            "The good crisp company": "The Good Crisp Company",
            "The GOOD Crisp Company": "The Good Crisp Company",
            "UNIQUE SNACKS": "Unique Snacks",
            "NOBRAND": "Nobrand",
            "QUESt": "Quest",
            "bare": "Bare",
            "COCA-COLA SERVICES SA/NV": "Coca-Cola Services SA/NV",
        }
        for src_text, expected in cases.items():
            self.assertEqual(nb(src_text), expected, src_text)

    def test_preserves_stylized_names_and_acronyms(self):
        nb = inventory_db.normalize_brand
        for s in ("LesserEvil", "PopCorners", "Mi Niña", "Zacks Mighty",
                  "iPhone", "McDonald's", "Stacy's", "4505", "USA Snacks",
                  "P&G", "Ben & Jerry's", "Snyder's of Hanover"):
            self.assertEqual(nb(s), s, s)

    def test_spacing_and_apostrophes(self):
        nb = inventory_db.normalize_brand
        self.assertEqual(nb("  My Dad's Chips  "), "My Dad's Chips")
        self.assertEqual(nb("Popcorn  Indiana"), "Popcorn Indiana")
        self.assertEqual(nb("My\u00a0Dad\u2019s Chips"), "My Dad's Chips")
        self.assertEqual(nb("Barbara s"), "Barbara's")
        self.assertEqual(nb("Mark\u2019s"), "Mark's")
        self.assertEqual(nb("ANGIE'S "), "Angie's")

    def test_connectors_lowercased_except_first_word(self):
        nb = inventory_db.normalize_brand
        self.assertEqual(nb("Party Of"), "Party of")
        self.assertEqual(nb("OF The People"), "Of the People")
        self.assertEqual(nb("The Good Crisp Company"),
                         "The Good Crisp Company")
        self.assertEqual(nb(""), "")

    def test_lookup_chain_normalizes_imported_brand(self):
        saved = inventory_db.PROVIDERS
        inventory_db.PROVIDERS = [("p1", lambda code: ("found", {
            "title": "Chips", "brand": "KETTLE  BRAND"}))]
        try:
            info, hits, had_error = inventory_db.lookup_chain("012000161155")
        finally:
            inventory_db.PROVIDERS = saved
        self.assertEqual(info["brand"], "Kettle Brand")


class TestCategories(unittest.TestCase):
    """Preset grocery categories + persistent CategoryRegistry."""

    def test_default_list_is_60_alphabetical_and_unique(self):
        cats = list(inventory_db.DEFAULT_CATEGORIES)
        self.assertEqual(len(cats), 60)
        self.assertEqual(cats, sorted(cats, key=str.lower))
        self.assertEqual(len({c.lower() for c in cats}), 60)
        for name in ("Baby & Toddler", "Chips & Crisps",
                     "Popcorn, Puffs & Pretzels", "Other Dairy",
                     "General Merchandise", "Yogurt"):
            self.assertIn(name, cats)
        for gone in ("Dairy & Eggs", "Auto & Hardware", "Electronics",
                     "Deli & Prepared Foods", "Spreads, Jams & Nut Butters",
                     "Snacks & Chips"):
            self.assertNotIn(gone, cats)

    def test_registry_defaults_and_add_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = inventory_db.CategoryRegistry(base_dir=tmp)
            self.assertEqual(reg.list_categories(),
                             list(inventory_db.DEFAULT_CATEGORIES))
            ok, msg = reg.add("  frozen   waffles ")
            self.assertTrue(ok)
            self.assertEqual(msg, "Frozen Waffles")
            cats = reg.list_categories()
            self.assertIn("Frozen Waffles", cats)
            self.assertEqual(cats, sorted(cats, key=str.lower))
            self.assertEqual(len(cats), 61)
            self.assertTrue(reg.path.is_file())
            reg2 = inventory_db.CategoryRegistry(base_dir=tmp)
            self.assertIn("Frozen Waffles", reg2.list_categories())
            # duplicates (case-insensitive, incl. defaults) are refused
            self.assertFalse(reg.add("frozen waffles")[0])
            self.assertFalse(reg.add("chips & crisps")[0])
            self.assertFalse(reg.add("   ")[0])
            self.assertEqual(len(reg.list_categories()), 61)

    def test_corrupt_categories_file_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "categories.json"), "w") as fh:
                fh.write("{not json")
            reg = inventory_db.CategoryRegistry(base_dir=tmp)
            self.assertEqual(reg.list_categories(),
                             list(inventory_db.DEFAULT_CATEGORIES))

    def test_registry_rename_and_remove_any_category(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = inventory_db.CategoryRegistry(base_dir=tmp)
            # Built-in defaults can be renamed like custom categories.
            ok, msg = reg.rename("chips & crisps", "  chips   and crisps ")
            self.assertTrue(ok, msg)
            self.assertEqual(msg, "Chips and Crisps")
            cats = reg.list_categories()
            self.assertNotIn("Chips & Crisps", cats)
            self.assertIn("Chips and Crisps", cats)
            self.assertEqual(len(cats), 60)
            self.assertEqual(CategoryRegistry := reg.list_categories(),
                             sorted(CategoryRegistry, key=str.lower))
            # Duplicate and unchanged names refused.
            self.assertFalse(reg.rename("Chips and Crisps", "yogurt")[0])
            self.assertFalse(reg.rename("Chips and Crisps", "chips and crisps")[0])
            # Persisted.
            reg2 = inventory_db.CategoryRegistry(base_dir=tmp)
            self.assertIn("Chips and Crisps", reg2.list_categories())
            # Delete a built-in; it does not reappear from defaults.
            ok, msg = reg2.remove("yogurt")
            self.assertTrue(ok, msg)
            self.assertEqual(msg, "Yogurt")
            cats2 = reg2.list_categories()
            self.assertNotIn("Yogurt", cats2)
            self.assertEqual(len(cats2), 59)
            self.assertEqual(inventory_db.CategoryRegistry(base_dir=tmp)
                             .list_categories(), cats2)
            # Unknown/missing names fail cleanly.
            self.assertFalse(reg2.remove("Does Not Exist")[0])
            self.assertFalse(reg2.remove("  ")[0])
            self.assertFalse(reg2.rename("", "New")[0])
            self.assertFalse(reg2.rename("Does Not Exist", "New")[0])

    def test_resolve_preset_category(self):
        r = inventory_db.resolve_preset_category
        self.assertEqual(r("chips & crisps"), "Chips & Crisps")
        self.assertEqual(r("  CHIPS & CRISPS "), "Chips & Crisps")
        self.assertEqual(r("frozen_meat_&_seafood"),
                         "Frozen Meat & Seafood")
        self.assertEqual(r("Corn chips"), "")
        self.assertEqual(r(""), "")
        self.assertEqual(r(None), "")

    def test_lookup_chain_conforms_or_infers_category(self):
        saved = inventory_db.PROVIDERS
        try:
            inventory_db.PROVIDERS = [("p1", lambda code: ("found", {
                "title": "Tortilla Chips", "category": "Corn chips"}))]
            info, _, _ = inventory_db.lookup_chain("012000161155")
            self.assertEqual(info["category"], "Chips & Crisps")

            inventory_db.PROVIDERS = [("p1", lambda code: ("found", {
                "title": "Something", "category": "chips & crisps"}))]
            info, _, _ = inventory_db.lookup_chain("012000161155")
            self.assertEqual(info["category"], "Chips & Crisps")

            inventory_db.PROVIDERS = [("p1", lambda code: ("found", {
                "title": "Whole Milk 1 Gallon", "brand": "Lactaid"}))]
            info, _, _ = inventory_db.lookup_chain("012000161155")
            self.assertEqual(info["category"], "Milk")

            inventory_db.PROVIDERS = [("p1", lambda code: ("found", {
                "title": "Movie Theater Popcorn",
                "category": "Food > Snack Foods > Popcorn"}))]
            info, _, _ = inventory_db.lookup_chain("012000161155")
            self.assertEqual(info["category"], "Popcorn, Puffs & Pretzels")

            inventory_db.PROVIDERS = [("p1", lambda code: ("found", {
                "title": "Mystery Widget", "brand": "Acme"}))]
            info, _, _ = inventory_db.lookup_chain("012000161155")
            self.assertEqual(info["category"], "")
        finally:
            inventory_db.PROVIDERS = saved


class TestCategoryInference(unittest.TestCase):
    """Auto-assign preset categories to imported products."""

    def test_title_inference_groceries(self):
        ic = inventory_db.infer_category
        cases = [
            ("", "Whole Milk 1 Gallon", "Lactaid", "Milk"),
            ("", "Greek Yogurt Plain", "Chobani", "Yogurt"),
            ("", "Large Eggs 12 Count", "Eggland's Best", "Other Dairy"),
            ("", "Cheddar Cheese Block", "Tillamook", "Cheese"),
            ("", "Orange Juice", "Tropicana", "Beverages"),
            ("", "Apple Juice", "Mott's", "Beverages"),
            ("", "Ginger Ale", "", "Beverages"),
            ("", "Dr Pepper Soda", "", "Beverages"),
            ("", "Dark Roast Ground Coffee", "Folgers", "Coffee"),
            ("", "Iced Tea Lemon", "Lipton", "Tea"),
            ("", "All Purpose Flour", "King Arthur", "Baking Supplies"),
            ("", "Spaghetti", "Barilla", "Pasta & Noodles"),
            ("", "Jasmine Rice", "Lundberg", "Rice & Grains"),
            ("", "Tomato Ketchup", "Heinz", "Condiments"),
            ("", "BBQ Sauce Original", "Sweet Baby Ray's",
             "Sauces & Marinades"),
            ("", "Salsa Medium", "Tostitos", "Salsa"),
            ("", "Peanut Butter Creamy", "Jif", "Nut Butters"),
            ("", "Strawberry Jam", "Smucker's", "Jams & Preserves"),
            ("", "White Bread", "Wonder", "Bakery & Bread"),
            ("", "Flour Tortillas", "", "Bakery & Bread"),
            ("", "Cooked Ham Slices", "Oscar Mayer", "Meat"),
            ("", "Potato Chips Sea Salt", "Kettle", "Chips & Crisps"),
            ("", "Microwave Popcorn Butter", "Orville",
             "Popcorn, Puffs & Pretzels"),
            ("", "Pretzel Crisps", "", "Popcorn, Puffs & Pretzels"),
            ("", "Frozen Blueberries", "", "Frozen Fruit"),
            ("", "Frozen Broccoli Florets", "", "Frozen Vegetables"),
            ("", "Frozen Cheese Pizza", "DiGiorno", "Frozen Pizza"),
            ("", "Vanilla Ice Cream", "Ben & Jerry's",
             "Ice Cream & Frozen Desserts"),
            ("", "Baby Diapers Size 3", "Pampers", "Baby & Toddler"),
            ("", "Dry Dog Food Chicken", "Purina", "Pet Food & Supplies"),
            ("", "Paper Towels 6 Rolls", "Bounty", "Household Essentials"),
            ("", "Laundry Detergent", "Tide", "Laundry Care"),
            ("", "Vitamin D3 1000 IU", "Nature Made", "Health & Wellness"),
            ("", "Toothpaste Whitening", "Crest", "Personal Care"),
            ("", "Shaving Cream", "", "Personal Care"),
            ("", "Spaghetti Squash", "", "Produce"),
            ("", "Baby Carrots", "", "Produce"),
            ("", "Green Beans Fresh", "", "Produce"),
            ("", "Canned Tomatoes", "", "Canned Goods"),
            ("", "Holiday Cookies", "", "Cookies"),
            ("", "Party Size Potato Chips", "", "Chips & Crisps"),
            ("", "Cinnamon Rolls", "", "Bakery & Bread"),
        ]
        for raw, title, brand, expected in cases:
            self.assertEqual(ic(raw, title, brand), expected, title)

    def test_provider_category_conformance(self):
        ic = inventory_db.infer_category
        cases = {  # raw provider category (no title clues) -> preset
            "Corn chips": "Chips & Crisps",
            "Potato crisps": "Chips & Crisps",
            "Dairy Products > Cheese": "Cheese",
            "Cream cheeses": "Cheese",
            "Food, Beverages & Tobacco > Food Items > Snack Foods > Popcorn":
                "Popcorn, Puffs & Pretzels",
            "Crackers (Appetizers)": "Crackers",
            "Food, Beverages & Tobacco > Food Items > Fruits & Vegetables > "
            "Fresh & Frozen Vegetables > Potatoes": "Produce",
            "Chips & Crisps": "Chips & Crisps",
        }
        for raw, expected in cases.items():
            self.assertEqual(ic(raw, "", ""), expected, raw)

    def test_description_and_brand_fallback(self):
        ic = inventory_db.infer_category
        self.assertEqual(
            ic("", "Mystery", "Acme", "Frozen Chicken Nuggets"),
            "Frozen Appetizers & Snacks")
        self.assertEqual(ic("", "Mystery", "My Dad's Chips"),
                         "Chips & Crisps")
        # brand wins over a weak description hint only when nothing else hit
        self.assertEqual(
            ic("", "Mystery", "My Dad's Chips", "great for a dip"),
            "Chips & Crisps")

    def test_unresolved_left_blank_and_only_presets(self):
        ic = inventory_db.infer_category
        presets = set(inventory_db.DEFAULT_CATEGORIES)
        self.assertEqual(ic("", "Mystery Widget", "Acme"), "")
        self.assertEqual(ic("Miscellaneous", "Widget", "Acme"), "")
        self.assertEqual(ic(None, None, None, None), "")
        for title in ("Mystery Widget", "Potato Chips", "Frozen Pizza",
                      "Tomato Ketchup", "Orange Juice", "Peanut Butter"):
            self.assertIn(ic("", title, ""), presets | {""})


class TestPendingLookupQueue(DbTestCase):
    def test_pending_lookup_queue_persists_and_cleans_up(self):
        c1, c2 = "012000161155", "036000291452"
        self.assertTrue(self.db.queue_lookup(c1))
        self.assertFalse(self.db.queue_lookup(c1))  # idempotent
        self.assertTrue(self.db.queue_lookup(c2))
        self.assertEqual(self.db.pending_lookups(), [c1, c2])

        # Survives closing/reopening the database file.
        self.db.close()
        self.db = InventoryDB(self.path)
        self.assertEqual(self.db.pending_lookups(), [c1, c2])

        self.assertTrue(self.db.dequeue_lookup(c1))
        self.assertEqual(self.db.pending_lookups(), [c2])

        # Deleting a product also removes its pending lookup marker.
        self.db.record_scan(c2, {"lookup_status": "not_found"}, [], 1)
        self.assertTrue(self.db.delete(c2))
        self.assertEqual(self.db.pending_lookups(), [])

        # clear_all wipes pending markers too.
        self.db.queue_lookup(c1)
        self.db.clear_all()
        self.assertEqual(self.db.pending_lookups(), [])


class TestCloudDeviceConfig(unittest.TestCase):
    """Device label config + X-Device header for the Worker activity log."""

    def test_device_config_roundtrip_env_and_header(self):
        td = tempfile.mkdtemp()
        try:
            path = Path(td) / "cloud-sync.json"
            cloud_sync.save_cloud_config(
                "https://example.test/", " tok ", path=path,
                operator="Zack", device="Front Counter PC")
            cfg = cloud_sync.load_cloud_config(path=path, env={})
            self.assertEqual(cfg.operator, "Zack")
            self.assertEqual(cfg.device, "Front Counter PC")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            # Resaving credentials preserves operator/device labels.
            cloud_sync.save_cloud_config("https://example.test", "tok2", path=path)
            cfg2 = cloud_sync.load_cloud_config(path=path, env={})
            self.assertEqual((cfg2.operator, cfg2.device),
                             ("Zack", "Front Counter PC"))
            cfg_env = cloud_sync.load_cloud_config(
                path=path, env={"BARCODE_SYNC_DEVICE": "Stockroom PC"})
            self.assertEqual(cfg_env.device, "Stockroom PC")
            self.assertEqual(cloud_sync._clean_device("Bad <label>*"), "")
            self.assertEqual(cloud_sync._clean_device("Front Counter PC"),
                             "Front Counter PC")
            # _request_json sends both X-Actor (employee/operator) and
            # X-Device (machine) headers on every call.
            captured = {}

            def fake_urlopen(req, timeout=None):
                captured.update(req.headers)
                return _FakeResponse("{}")

            with mock.patch("urllib.request.urlopen", fake_urlopen):
                cloud_sync._request_json(cfg, "/api/activity")
            headers = {k.lower(): v for k, v in captured.items()}
            self.assertEqual(headers.get("x-actor"), "Zack")
            self.assertEqual(headers.get("x-device"), "Front Counter PC")
        finally:
            shutil.rmtree(td, ignore_errors=True)


class TestCloudImportAndConfig(unittest.TestCase):
    def test_import_product_additive_then_overwrite(self):
        td = tempfile.mkdtemp()
        try:
            db = InventoryDB(str(Path(td) / "import.db"))
            row = {"upc": "111111111111", "title": "Cloud Item", "brand": "CloudBrand",
                   "quantity_on_hand": 7, "lookup_status": "found",
                   "lookup_sources": "seed", "created_at": "2026-01-01T00:00:00Z",
                   "updated_at": "2026-01-01T00:00:00Z"}
            self.assertEqual(db.import_product(row, overwrite=False), "added")
            self.assertEqual(db.get("111111111111")["title"], "Cloud Item")
            self.assertEqual(db.get("111111111111")["quantity_on_hand"], 7)
            row2 = dict(row, title="Local Stale", quantity_on_hand=1)
            self.assertEqual(db.import_product(row2, overwrite=False), "skipped")
            self.assertEqual(db.get("111111111111")["title"], "Cloud Item")
            self.assertEqual(db.get("111111111111")["quantity_on_hand"], 7)
            self.assertEqual(db.import_product(row2, overwrite=True), "updated")
            self.assertEqual(db.get("111111111111")["title"], "Local Stale")
            self.assertEqual(db.get("111111111111")["quantity_on_hand"], 1)
            db.close()
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_cloud_config_roundtrip_and_env_overrides(self):
        import cloud_sync
        td = tempfile.mkdtemp()
        try:
            path = Path(td) / "cloud-sync.json"
            cloud_sync.save_cloud_config("https://example.test/", " tok-secret ", path=path)
            cfg = cloud_sync.load_cloud_config(path=path, env={})
            self.assertEqual(cfg.url, "https://example.test")
            self.assertEqual(cfg.token, "tok-secret")
            self.assertTrue(cfg.configured)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            cfg2 = cloud_sync.load_cloud_config(
                path=path, env={"BARCODE_SYNC_URL": "https://env.test",
                                "BARCODE_SYNC_TOKEN": "env-tok"})
            self.assertEqual((cfg2.url, cfg2.token), ("https://env.test", "env-tok"))
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_replace_products_keeps_rev_and_attribution(self):
        td = tempfile.mkdtemp()
        try:
            db = InventoryDB(str(Path(td) / "mirror.db"))
            row = {"upc": "121212121212", "title": "Mirror One", "quantity_on_hand": 3,
                   "lookup_status": "found", "rev": 7, "created_by": "Zack",
                   "updated_by": "Boone"}
            self.assertEqual(db.import_product(row, overwrite=True), "added")
            got = db.get("121212121212")
            self.assertEqual(got["rev"], 7)
            self.assertEqual(got["created_by"], "Zack")
            self.assertEqual(got["updated_by"], "Boone")
            db.queue_lookup("121212121212")
            n = db.replace_products([
                {"upc": "343434343434", "title": "Mirror Two", "quantity_on_hand": 9,
                 "lookup_status": "found", "rev": 11, "created_by": "Ira",
                 "updated_by": "Ira"},
            ])
            self.assertEqual(n, 1)
            self.assertIsNone(db.get("121212121212"))
            self.assertEqual(db.pending_lookups(), [])
            got2 = db.get("343434343434")
            self.assertEqual(got2["rev"], 11)
            self.assertEqual(got2["quantity_on_hand"], 9)
            self.assertEqual(got2["created_by"], "Ira")
            db.close()
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_fresh_base_dir_created_for_cloud_import(self):
        td = tempfile.mkdtemp()
        try:
            db_path = Path(td) / "newdir" / "fresh.db"
            db = InventoryDB(str(db_path))
            db.close()
            self.assertTrue(db_path.is_file())
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)


class FakeCloud:
    """In-memory stand-in for the Worker inventory/sync API (no sockets)."""

    def __init__(self):
        self.lock = threading.RLock()
        self.rev = 1
        self.databases = {}
        self.categories = {}
        self.products = {}
        self.ops = {}
        self.lookup_queue = {}
        self.calls = []
        self.mutation_log = []
        self.audit_ignored = 0
        self.offline = False
        self.apply_then_fail = 0
        self.force_error_status = 0

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def _next_rev(self) -> int:
        self.rev += 1
        return self.rev

    def _blank_row(self, slug: str, upc: str) -> dict:
        row = {field: "" for field in cloud_agent.TEXT_FIELDS}
        row.update({
            "db_slug": slug, "upc": upc, "srp": None, "cost": None,
            "shelf_stock": 0, "back_stock": 0, "discontinued": 0,
            "lookup_status": "not_found",
            "lookup_sources": "", "quantity_on_hand": 0,
            "last_scanned_at": "", "created_at": self._now(),
            "updated_at": self._now(), "rev": 0, "deleted": 0,
            "created_by": "", "updated_by": "",
        })
        return row

    def add_database(self, slug: str, label: str | None = None,
                     sort_order: int = 0) -> dict:
        row = {"slug": slug, "label": label or display_label(slug),
               "sort_order": sort_order, "created_at": self._now(),
               "updated_at": self._now(), "rev": self._next_rev(),
               "deleted": 0}
        self.databases[slug] = row
        return row

    def add_category(self, name: str) -> dict:
        row = {"name": name, "rev": self._next_rev(), "deleted": 0}
        self.categories[name] = row
        return row

    def seed_from_local(self, slug: str, row: dict) -> dict:
        cloud_row = self._blank_row(slug, row["upc"])
        for field in cloud_agent.ALL_FIELDS:
            if field == "upc":
                continue
            cloud_row[field] = row.get(field)
        cloud_row["lookup_status"] = row.get("lookup_status") or "not_found"
        cloud_row["created_at"] = row.get("created_at") or self._now()
        cloud_row["updated_at"] = row.get("updated_at") or self._now()
        cloud_row["rev"] = self._next_rev()
        cloud_row["created_by"] = "seed"
        cloud_row["updated_by"] = "seed"
        self.products[f"{slug}:{row['upc']}"] = cloud_row
        return cloud_row

    def product(self, slug: str, upc: str) -> dict | None:
        row = self.products.get(f"{slug}:{upc}")
        if not row or int(row.get("deleted") or 0):
            return None
        return row

    def remote_scan(self, slug: str, upc: str, delta: int = 1) -> dict:
        """Simulate another employee scanning on the web."""
        row = self.products[f"{slug}:{upc}"]
        row["quantity_on_hand"] = int(row.get("quantity_on_hand") or 0) + delta
        row["rev"] = self._next_rev()
        row["updated_at"] = self._now()
        row["updated_by"] = "Other Employee"
        return row

    def remote_delete(self, slug: str, upc: str) -> None:
        row = self.products[f"{slug}:{upc}"]
        row["deleted"] = 1
        row["rev"] = self._next_rev()
        row["updated_at"] = self._now()
        row["updated_by"] = "Other Employee"

    def _maybe_fail(self) -> None:
        if self.apply_then_fail > 0:
            self.apply_then_fail -= 1
            raise cloud_sync.CloudSyncError("Cloud connection failed: timed out")

    # -- request dispatch ------------------------------------------------
    def __call__(self, method: str, path: str, payload=None, timeout: int = 20):
        with self.lock:
            self.calls.append((method, path, json.loads(json.dumps(payload))
                               if payload is not None else None))
            if self.offline:
                raise cloud_sync.CloudSyncError(
                    "Cloud connection failed: offline")
            if self.force_error_status:
                raise cloud_sync.CloudSyncError(
                    "Cloud request failed", self.force_error_status)
            parsed = urllib.parse.urlsplit(path)
            route = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            if method == "GET" and route == "/api/sync/changes":
                return self._changes(int((qs.get("since") or ["0"])[0]))
            if method == "GET" and route == "/api/sync/inventory/export":
                return self._export()
            if method == "POST" and route == "/api/sync/inventory/add":
                return self._add(payload or {})
            if method == "POST" and route == "/api/sync/inventory/override":
                return self._override(payload or {})
            if method == "POST" and route == "/api/sync/inventory/lookup":
                return self._sync_lookup(payload or {})
            if method == "POST" and route == "/api/inventory/scan":
                return self._scan(payload or {})
            if method == "POST" and route == cloud_agent.BULK_QTY_PATH:
                return self._bulk_qty(payload or {})
            if route == "/api/inventory/categories":
                if method == "PATCH":
                    return self._rename_category(payload or {})
                if method == "DELETE":
                    return self._delete_category(payload or {})
            if route.endswith("/move") and method == "POST":
                match = re.match(r"^/api/inventory/products/([^/]+)/move$", route)
                if match:
                    upc = urllib.parse.unquote(match.group(1))
                    return self._move(upc, payload or {})
            match = re.match(r"^/api/inventory/products/([^/]+)$", route)
            if match:
                upc = urllib.parse.unquote(match.group(1))
                slug = (qs.get("db") or [""])[0]
                if method == "PATCH":
                    return self._patch(slug, upc, payload or {})
                if method == "DELETE":
                    return self._delete(slug, upc, payload or {})
            raise cloud_sync.CloudSyncError(
                f"Unexpected fake request: {method} {path}", 404)

    def _changes(self, since: int) -> dict:
        def newer(table):
            return [dict(r) for r in table.values()
                    if int(r.get("rev") or 0) > since]
        return {"since": since, "rev": self.rev,
                "inventory_databases": newer(self.databases),
                "inventory_categories": newer(self.categories),
                "inventory_products": newer(self.products),
                "expirations": []}

    def _rename_category(self, payload: dict) -> dict:
        old = str(payload.get("name") or "").strip()
        new = str(payload.get("new_name") or "").strip()
        old_row = next((c for c in self.categories.values()
                        if str(c.get("name") or "").lower() == old.lower()
                        and not int(c.get("deleted") or 0)), None)
        used = [p for p in self.products.values()
                if not int(p.get("deleted") or 0)
                and str(p.get("category") or "").lower() == old.lower()]
        if old_row is None and not used:
            raise cloud_sync.CloudSyncError("Category not found.", 404)
        updated = 0
        for prod in used:
            prod["category"] = new
            prod["rev"] = self._next_rev()
            prod["updated_at"] = self._now()
            updated += 1
        if old_row is not None:
            old_row["deleted"] = 1
            old_row["rev"] = self._next_rev()
        else:
            self.categories[old] = {"name": old, "deleted": 1,
                                    "rev": self._next_rev()}
        new_row = next((c for c in self.categories.values()
                        if str(c.get("name") or "").lower() == new.lower()), None)
        if new_row is not None:
            new_row["name"] = new
            new_row["deleted"] = 0
            new_row["rev"] = self._next_rev()
        else:
            self.categories[new] = {"name": new, "deleted": 0,
                                    "rev": self._next_rev()}
        return {"ok": True, "old_name": old, "name": new, "updated": updated}

    def _delete_category(self, payload: dict) -> dict:
        name = str(payload.get("name") or "").strip()
        used = sum(1 for p in self.products.values()
                   if not int(p.get("deleted") or 0)
                   and str(p.get("category") or "").lower() == name.lower())
        if used:
            raise cloud_sync.CloudSyncError(
                f"{used} product(s) still use \"{name}\".", 409)
        row = next((c for c in self.categories.values()
                    if str(c.get("name") or "").lower() == name.lower()
                    and not int(c.get("deleted") or 0)), None)
        if row is None:
            raise cloud_sync.CloudSyncError("Category not found.", 404)
        row["deleted"] = 1
        row["rev"] = self._next_rev()
        return {"ok": True, "deleted": row["name"]}

    def _export(self) -> dict:
        dbs = sorted((d for d in self.databases.values()
                      if not int(d.get("deleted") or 0)),
                     key=lambda d: (int(d.get("sort_order") or 0),
                                    str(d.get("label") or "").lower()))
        cats = sorted((c["name"] for c in self.categories.values()
                       if not int(c.get("deleted") or 0)), key=str.lower)
        prods = [dict(p) for p in self.products.values()
                 if not int(p.get("deleted") or 0)]
        return {"ok": True, "rev": self.rev, "databases": [dict(d) for d in dbs],
                "categories": cats, "products": prods}

    def _add(self, payload: dict) -> dict:
        out = {"ok": True, "databases_added": 0, "databases_skipped": 0,
               "categories_added": 0, "products_added": 0,
               "products_skipped": 0}
        for d in payload.get("databases") or []:
            slug = str(d.get("slug") or "").strip()
            label = str(d.get("label") or slug).strip()
            if not slug or slug in self.databases:
                out["databases_skipped"] += 1
                continue
            self.databases[slug] = {
                "slug": slug, "label": label,
                "sort_order": int(d.get("sort_order") or 0),
                "created_at": self._now(), "updated_at": self._now(),
                "rev": self._next_rev(), "deleted": 0}
            out["databases_added"] += 1
        for raw in payload.get("categories") or []:
            name = str(raw or "").replace("\t", " ").strip()
            if not name or name in self.categories:
                continue
            self.categories[name] = {"name": name,
                                     "rev": self._next_rev(), "deleted": 0}
            out["categories_added"] += 1
        active = {s for s, d in self.databases.items()
                  if not int(d.get("deleted") or 0)}
        for p in payload.get("products") or []:
            slug = str(p.get("db_slug") or "").strip()
            upc = str(p.get("upc") or "").strip()
            key = f"{slug}:{upc}"
            if (not slug or not upc.isdigit() or slug not in active
                    or key in self.products):
                out["products_skipped"] += 1
                continue
            row = self._blank_row(slug, upc)
            for field in cloud_agent.ALL_FIELDS:
                if field in ("upc", *cloud_agent.PRICE_FIELDS,
                             *cloud_agent.INTEGER_FIELDS, *cloud_agent.FLAG_FIELDS,
                             "lookup_status"):
                    continue
                val = p.get(field)
                if val is not None:
                    row[field] = str(val)
            for field in cloud_agent.FLAG_FIELDS:
                val = p.get(field)
                if val is not None:
                    row[field] = inventory_db.coerce_flag_safe(val, field)
            for field in cloud_agent.PRICE_FIELDS:
                val = p.get(field)
                if val is not None and val != "":
                    try:
                        row[field] = float(val)
                    except (TypeError, ValueError):
                        row[field] = None
            qty = max(0, int(p.get("quantity_on_hand") or 0))
            row["quantity_on_hand"] = qty
            row["shelf_stock"] = (max(0, int(p.get("shelf_stock") or 0))
                                  if p.get("shelf_stock") is not None else qty)
            row["back_stock"] = (max(0, int(p.get("back_stock") or 0))
                                 if p.get("back_stock") is not None else 0)
            row["lookup_status"] = ("found" if p.get("lookup_status") == "found"
                                    else "not_found")
            row["created_at"] = str(p.get("created_at") or self._now())
            row["updated_at"] = str(p.get("updated_at") or self._now())
            row["last_scanned_at"] = str(p.get("last_scanned_at") or "")
            row["rev"] = self._next_rev()
            row["deleted"] = 0
            row["created_by"] = ""
            row["updated_by"] = ""
            self.products[key] = row
            out["products_added"] += 1
        return out

    def _override(self, payload: dict) -> dict:
        now = self._now()
        out = {"ok": True, "databases": 0, "categories": 0, "products": 0,
               "products_deleted": 0, "databases_deleted": 0}
        keep_db: set[str] = set()
        for d in payload.get("databases") or []:
            slug = str(d.get("slug") or "").strip()
            label = str(d.get("label") or slug).strip()
            if not slug or not label:
                continue
            keep_db.add(slug)
            row = self.databases.get(slug)
            if row is None:
                row = {"slug": slug, "label": label, "created_at": now,
                       "deleted": 0}
                self.databases[slug] = row
            row["label"] = label
            row["sort_order"] = int(d.get("sort_order") or 0)
            row["deleted"] = 0
            row["rev"] = self._next_rev()
            row["updated_at"] = now
            out["databases"] += 1
        for raw in payload.get("categories") or []:
            name = str(raw or "").replace("\t", " ").strip()
            if not name:
                continue
            row = self.categories.get(name)
            if row is not None:
                row["deleted"] = 0
                row["rev"] = self._next_rev()
            else:
                self.categories[name] = {"name": name, "deleted": 0,
                                         "rev": self._next_rev()}
            out["categories"] += 1
        written: set[str] = set()
        for p in payload.get("products") or []:
            slug = str(p.get("db_slug") or "").strip()
            upc = str(p.get("upc") or "").strip()
            if not slug or not upc.isdigit():
                continue
            key = f"{slug}:{upc}"
            row = self.products.get(key)
            if row is None:
                row = self._blank_row(slug, upc)
                row["created_by"] = ""
                self.products[key] = row
            for field in cloud_agent.ALL_FIELDS:
                if field in ("upc", *cloud_agent.PRICE_FIELDS,
                             *cloud_agent.INTEGER_FIELDS, *cloud_agent.FLAG_FIELDS,
                             "lookup_status"):
                    continue
                val = p.get(field)
                if val is not None:
                    row[field] = str(val)
            for field in cloud_agent.FLAG_FIELDS:
                if p.get(field) is not None:
                    row[field] = inventory_db.coerce_flag_safe(p.get(field), field)
            for field in cloud_agent.PRICE_FIELDS:
                val = p.get(field)
                if val is None or val == "":
                    row[field] = None
                else:
                    try:
                        row[field] = float(val)
                    except (TypeError, ValueError):
                        row[field] = None
            qty = int(p.get("quantity_on_hand") or 0)
            row["quantity_on_hand"] = qty
            if qty < 0:
                row["shelf_stock"] = qty
                row["back_stock"] = 0
            else:
                row["shelf_stock"] = (max(0, int(p.get("shelf_stock") or 0))
                                      if p.get("shelf_stock") is not None else qty)
                row["back_stock"] = (max(0, int(p.get("back_stock") or 0))
                                     if p.get("back_stock") is not None else 0)
            row["lookup_status"] = ("found" if p.get("lookup_status") == "found"
                                    else "not_found")
            row["created_at"] = str(p.get("created_at") or now)
            row["updated_at"] = str(p.get("updated_at") or now)
            row["last_scanned_at"] = str(p.get("last_scanned_at") or "")
            row["rev"] = self._next_rev()
            row["deleted"] = 0
            written.add(key)
            out["products"] += 1
        for raw in payload.get("delete_keys") or []:
            if isinstance(raw, str) and ":" in raw:
                slug, upc = raw.split(":", 1)
            elif isinstance(raw, dict):
                slug = str(raw.get("db_slug") or raw.get("slug") or "")
                upc = str(raw.get("upc") or "")
            else:
                continue
            key = f"{slug.strip()}:{upc.strip()}"
            if key in written:
                continue
            row = self.products.get(key)
            if row is not None and not int(row.get("deleted") or 0):
                row["deleted"] = 1
                row["rev"] = self._next_rev()
                row["updated_at"] = now
                out["products_deleted"] += 1
        for raw in payload.get("delete_databases") or []:
            slug = str(raw or "").strip()
            if not slug or slug in keep_db:
                continue
            db = self.databases.get(slug)
            if db is not None and not int(db.get("deleted") or 0):
                db["deleted"] = 1
                db["rev"] = self._next_rev()
                out["databases_deleted"] += 1
            for key, row in self.products.items():
                if key.startswith(slug + ":") and not int(row.get("deleted") or 0):
                    row["deleted"] = 1
                    row["rev"] = self._next_rev()
                    row["updated_at"] = now
                    out["products_deleted"] += 1
        return {**out, "rev": self.rev}

    def _scan(self, payload: dict) -> dict:
        oid = str(payload.get("op_id") or "")
        if oid and oid in self.ops:
            return json.loads(json.dumps(self.ops[oid]))
        slug = str(payload.get("db") or "").strip()
        upc = str(payload.get("upc") or "").strip()
        db = self.databases.get(slug)
        if not db or int(db.get("deleted") or 0):
            raise cloud_sync.CloudSyncError("Database not found.", 404)
        if not upc.isdigit() or not (4 <= len(upc) <= 24):
            raise cloud_sync.CloudSyncError("UPC/EAN must be 4-24 digits.", 400)
        delta = int(payload.get("quantity_delta", 1) or 1)
        if delta < 1:
            raise cloud_sync.CloudSyncError("Invalid quantity delta.", 400)
        audit = bool(payload.get("audit"))
        force = bool(payload.get("force"))
        has_base = ("base_rev" in payload
                    and payload.get("base_rev") not in (None, ""))
        base = int(payload["base_rev"]) if has_base else 0
        key = f"{slug}:{upc}"
        existing = self.products.get(key)
        active = existing and not int(existing.get("deleted") or 0)
        if has_base and not force and active \
                and int(existing.get("rev") or 0) != base:
            raise cloud_sync.CloudConflictError({"error": "conflict",
                                                 "product": dict(existing)})
        now = self._now()
        actor = "Main Desktop"
        if audit and not force and active:
            self.audit_ignored += 1
            resp = {
                "product": dict(existing),
                "lookup": {"queued": False, "attempted": False,
                           "found": existing.get("lookup_status") == "found",
                           "source": "", "had_error": False},
                "audit": {"ignored": True, "added": False},
            }
            if oid:
                self.ops[oid] = json.loads(json.dumps(resp))
            return resp
        rev = self._next_rev()
        if existing is None:
            row = self._blank_row(slug, upc)
            row.update({
                "quantity_on_hand": delta, "shelf_stock": delta,
                "back_stock": 0, "lookup_status": "not_found",
                "last_scanned_at": now, "created_at": now, "updated_at": now,
                "rev": rev, "deleted": 0, "created_by": actor,
                "updated_by": actor,
            })
            self.products[key] = row
        elif int(existing.get("deleted") or 0):
            existing.update({
                "quantity_on_hand": delta, "shelf_stock": delta,
                "back_stock": 0, "deleted": 0, "rev": rev,
                "last_scanned_at": now, "updated_at": now,
                "created_by": actor, "updated_by": actor,
            })
        else:
            existing["quantity_on_hand"] = (
                max(0, int(existing.get("quantity_on_hand") or 0)) + delta)
            existing["shelf_stock"] = (
                max(0, int(existing.get("shelf_stock") or 0)) + delta)
            existing["last_scanned_at"] = now
            existing["updated_at"] = now
            existing["updated_by"] = actor
            existing["rev"] = rev
        final = self.products[key]
        queued = final.get("lookup_status") != "found"
        if queued:
            self.lookup_queue[key] = True
        self.mutation_log.append((oid, "scan"))
        resp = {"product": dict(final),
                "lookup": {"queued": queued, "attempted": False,
                           "found": final.get("lookup_status") == "found",
                           "source": "", "had_error": False}}
        if audit:
            resp["audit"] = {"ignored": False, "added": True, "forced": force}
        if oid:
            self.ops[oid] = json.loads(json.dumps(resp))
        self._maybe_fail()
        return resp

    def _patch(self, slug: str, upc: str, payload: dict) -> dict:
        oid = str(payload.get("op_id") or "")
        if oid and oid in self.ops:
            return json.loads(json.dumps(self.ops[oid]))
        row = self.products.get(f"{slug}:{upc}")
        if not row or int(row.get("deleted") or 0):
            raise cloud_sync.CloudSyncError("Product not found.", 404)
        base_fields = payload.get("base_fields")
        if isinstance(base_fields, dict) and not payload.get("force"):
            labels = {"title": "Product name", "brand": "Brand",
                      "quantity_on_hand": "Quantity on hand"}
            conflicts = []
            for field in cloud_agent.EDITABLE_FIELDS:
                if field not in payload or field not in base_fields:
                    continue
                if not cloud_agent._field_equal(field, row.get(field),
                                                base_fields.get(field)):
                    conflicts.append({
                        "field": field,
                        "label": labels.get(field, field.replace("_", " ").title()),
                        "base_value": base_fields.get(field),
                        "current_value": row.get(field) if row.get(field) is not None else "",
                        "updated_by": row.get("updated_by") or "",
                        "updated_at": row.get("updated_at") or "",
                    })
            if conflicts:
                raise cloud_sync.CloudConflictError({
                    "error": "conflict",
                    "message": "conflict",
                    "product": dict(row),
                    "conflicts": conflicts,
                    "conflict": {
                        "db_slug": slug, "upc": upc,
                        "current_rev": int(row.get("rev") or 0),
                        "updated_by": row.get("updated_by") or "",
                        "updated_at": row.get("updated_at") or "",
                    },
                })
        for field in cloud_agent.EDITABLE_FIELDS:
            if field not in payload:
                continue
            val = payload[field]
            if field in cloud_agent.PRICE_FIELDS:
                row[field] = None if val in (None, "") else float(val)
            elif field in cloud_agent.FLAG_FIELDS:
                row[field] = inventory_db.coerce_flag_safe(val, field)
            elif field in cloud_agent.INTEGER_FIELDS:
                row[field] = max(0, int(val or 0))
            else:
                row[field] = "" if val is None else str(val)
        row["rev"] = self._next_rev()
        row["updated_at"] = self._now()
        row["updated_by"] = "Main Desktop"
        self.mutation_log.append((oid, "patch"))
        resp = {"product": dict(row)}
        if oid:
            self.ops[oid] = json.loads(json.dumps(resp))
        self._maybe_fail()
        return resp

    def _bulk_qty(self, payload: dict) -> dict:
        oid = str(payload.get("op_id") or "")
        if oid and oid in self.ops:
            return json.loads(json.dumps(self.ops[oid]))
        labels = {"quantity_on_hand": "Quantity on hand",
                  "shelf_stock": "Shelf stock", "back_stock": "Back stock"}
        results = []
        for raw in payload.get("items") or []:
            slug = str((raw or {}).get("db_slug") or "")
            upc = str((raw or {}).get("upc") or "")
            row = self.products.get(f"{slug}:{upc}")
            if not row or int(row.get("deleted") or 0):
                results.append({"db_slug": slug, "upc": upc,
                                "status": "not_found",
                                "message": "Product not found."})
                continue
            updates = {k: raw[k] for k in
                       ("quantity_on_hand", "shelf_stock", "back_stock")
                       if k in raw}
            base = raw.get("base_fields")
            conflicts = []
            if isinstance(base, dict) and base and not payload.get("force"):
                for field, value in updates.items():
                    if field not in base:
                        continue
                    if not cloud_agent._field_equal(field, row.get(field),
                                                    base.get(field)):
                        conflicts.append({
                            "field": field, "label": labels.get(field, field),
                            "base_value": base.get(field),
                            "current_value": row.get(field),
                            "updated_by": row.get("updated_by") or "",
                            "updated_at": row.get("updated_at") or "",
                        })
            if conflicts:
                results.append({
                    "db_slug": slug, "upc": upc, "status": "conflict",
                    "message": "conflict", "product": dict(row),
                    "conflicts": conflicts,
                    "conflict": {
                        "db_slug": slug, "upc": upc,
                        "current_rev": int(row.get("rev") or 0),
                        "updated_by": row.get("updated_by") or "",
                        "updated_at": row.get("updated_at") or "",
                    },
                })
                continue
            changed = False
            for field, value in updates.items():
                row[field] = max(0, int(value or 0))
                changed = True
            if not changed:
                results.append({"db_slug": slug, "upc": upc,
                                "status": "unchanged",
                                "product": dict(row)})
                continue
            row["rev"] = self._next_rev()
            row["updated_at"] = self._now()
            row["updated_by"] = "Main Desktop"
            results.append({"db_slug": slug, "upc": upc, "status": "updated",
                            "product": dict(row)})
            self.mutation_log.append((str(raw.get("op_id") or ""),
                                      "bulk-qty"))
        resp = {"ok": True, "results": results}
        if oid:
            self.ops[oid] = json.loads(json.dumps(resp))
        self._maybe_fail()
        return resp

    def _delete(self, slug: str, upc: str, payload: dict) -> dict:
        oid = str(payload.get("op_id") or "")
        if oid and oid in self.ops:
            return json.loads(json.dumps(self.ops[oid]))
        row = self.products.get(f"{slug}:{upc}")
        if not row or int(row.get("deleted") or 0):
            raise cloud_sync.CloudSyncError("Product not found.", 404)
        row["deleted"] = 1
        row["rev"] = self._next_rev()
        row["updated_at"] = self._now()
        row["updated_by"] = "Main Desktop"
        self.lookup_queue.pop(f"{slug}:{upc}", None)
        self.mutation_log.append((oid, "delete"))
        resp = {"ok": True, "db_slug": slug, "upc": upc}
        if oid:
            self.ops[oid] = json.loads(json.dumps(resp))
        self._maybe_fail()
        return resp


    def _sync_lookup(self, payload: dict) -> dict:
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            items = [payload]
        out = {"ok": True, "processed": 0, "updated": 0, "cleared": 0,
               "skipped": 0, "results": []}
        for raw in items:
            slug = str((raw or {}).get("db_slug") or "")
            upc = str((raw or {}).get("upc") or "")
            row = self.product(slug, upc)
            if row is None:
                out["skipped"] += 1
                out["results"].append({"db_slug": slug, "upc": upc,
                                       "status": "missing", "updated": False,
                                       "cleared": False, "product": None})
                continue
            out["processed"] += 1
            status = str(raw.get("status") or "not_found")
            info = raw.get("info") or {}
            changed = []
            if status == "found":
                for field in cloud_agent.TEXT_FIELDS:
                    val = str(info.get(field) or "").strip()
                    if val and not str(row.get(field) or "").strip():
                        row[field] = val
                        changed.append(field)
                for field in cloud_agent.PRICE_FIELDS:
                    val = info.get(field)
                    if val in (None, ""):
                        continue
                    try:
                        num = float(val)
                    except (TypeError, ValueError):
                        continue
                    if row.get(field) in (None, ""):
                        row[field] = num
                        changed.append(field)
                if row.get("lookup_status") != "found":
                    row["lookup_status"] = "found"
                sources = [str(x).strip() for x in (raw.get("sources") or [])
                           if str(x).strip()]
                cur = [x.strip() for x in str(row.get("lookup_sources") or "").split(",")
                       if x.strip()]
                merged = cur + [x for x in sources if x not in cur]
                if merged and ",".join(merged) != str(row.get("lookup_sources") or ""):
                    row["lookup_sources"] = ",".join(merged)
            if changed:
                row["rev"] = self._next_rev()
                row["updated_at"] = self._now()
                row["updated_by"] = "Online lookup"
                out["updated"] += 1
            cleared = False
            key = f"{slug}:{upc}"
            if (status == "found" or raw.get("clear_queue")) and key in self.lookup_queue:
                self.lookup_queue.pop(key, None)
                cleared = True
                out["cleared"] += 1
            out["results"].append({
                "db_slug": slug, "upc": upc, "status": status,
                "updated": bool(changed), "cleared": cleared,
                "product": dict(row),
            })
        self.mutation_log.append(("", "sync-lookup"))
        return out

    def _move(self, upc: str, payload: dict) -> dict:
        from_slug = str(payload.get("from_db") or "")
        to_slug = str(payload.get("to_db") or "")
        source = self.product(from_slug, upc)
        if source is None:
            raise cloud_sync.CloudSyncError("Product not found.", 404)
        if to_slug not in self.databases or int(self.databases[to_slug].get("deleted") or 0):
            raise cloud_sync.CloudSyncError("Destination database not found.", 404)
        if payload.get("base_rev") not in (None, "") and not payload.get("force"):
            if int(source.get("rev") or 0) != int(payload.get("base_rev") or 0):
                raise cloud_sync.CloudConflictError({
                    "error": "conflict",
                    "message": "Product changed elsewhere.",
                    "product": dict(source),
                    "conflict": {
                        "db_slug": from_slug, "upc": upc,
                        "current_rev": int(source.get("rev") or 0),
                    },
                })
        dest = self.products.get(f"{to_slug}:{upc}")
        if dest and not int(dest.get("deleted") or 0):
            raise cloud_sync.CloudConflictError({
                "error": "conflict",
                "message": f"UPC {upc} already exists in destination.",
                "product": dict(dest),
                "conflict": {
                    "db_slug": to_slug, "upc": upc,
                    "current_rev": int(dest.get("rev") or 0),
                    "existing_in_destination": True,
                },
            })
        now = self._now()
        if dest is not None:
            for field in cloud_agent.ALL_FIELDS:
                if field == "upc":
                    continue
                dest[field] = source.get(field)
            dest["db_slug"] = to_slug
            dest["deleted"] = 0
            dest["rev"] = self._next_rev()
            dest["updated_at"] = now
            dest["updated_by"] = "Main Desktop"
            if payload.get("discontinued") not in (None, ""):
                dest["discontinued"] = inventory_db.coerce_flag_safe(
                    payload.get("discontinued"), "discontinued")
        else:
            dest = dict(source)
            dest["db_slug"] = to_slug
            dest["rev"] = self._next_rev()
            dest["updated_at"] = now
            dest["updated_by"] = "Main Desktop"
            if payload.get("discontinued") not in (None, ""):
                dest["discontinued"] = inventory_db.coerce_flag_safe(
                    payload.get("discontinued"), "discontinued")
            self.products[f"{to_slug}:{upc}"] = dest
        snap = payload.get("product")
        if isinstance(snap, dict):
            for field in cloud_agent.ALL_FIELDS:
                if field == "upc" or field not in snap:
                    continue
                val = snap.get(field)
                if field in cloud_agent.FLAG_FIELDS:
                    dest[field] = inventory_db.coerce_flag_safe(val, field)
                elif field in cloud_agent.INTEGER_FIELDS:
                    dest[field] = int(val or 0)
                elif field in cloud_agent.PRICE_FIELDS:
                    dest[field] = None if val in (None, "") else float(val)
                elif field == "lookup_status":
                    dest[field] = "found" if val == "found" else "not_found"
                else:
                    dest[field] = "" if val is None else str(val)
        source["deleted"] = 1
        source["rev"] = self._next_rev()
        source["updated_at"] = now
        source["updated_by"] = "Main Desktop"
        self.lookup_queue.pop(f"{from_slug}:{upc}", None)
        self.mutation_log.append(("", "move"))
        oid = str(payload.get("op_id") or "")
        resp = {"ok": True, "product": dict(dest), "from_db": from_slug, "to_db": to_slug}
        if oid:
            self.ops[oid] = json.loads(json.dumps(resp))
        return resp


class CloudAgentTestCase(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.registry = DatabaseRegistry(
            base_dir=Path(self.td) / "databases")
        self.cloud = FakeCloud()
        self.events: list[dict] = []

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    # -- helpers ---------------------------------------------------------
    def agent(self, cloud=None, registry=None):
        cfg = cloud_sync.CloudConfig(url="https://fake.test", token="tok")
        return cloud_agent.CloudAgent(
            registry or self.registry, cfg, pull_interval=30.0,
            emit=self.events.append, request=cloud or self.cloud,
            reload_config=False)

    def local_db(self, label: str) -> InventoryDB:
        path = cloud_sync.local_db_path(self.registry, slugify(label))
        return InventoryDB(str(path))

    def seed_local(self, label: str, upc: str, qty: int = 1, **info) -> dict:
        db = self.local_db(label)
        payload = {"lookup_status": "found", "title": f"Product {upc}", **info}
        db.record_scan(upc, payload, ["seed"], qty)
        row = db.get(upc)
        db.close()
        return row


class TestCloudAgent(CloudAgentTestCase):
    def test_pull_adds_and_refreshes_cloud_rows(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        self.cloud.add_category("Test Category")

        # Local row identical to cloud -> linked (becomes cloud-tracked).
        local_a = self.seed_local("Chips", "111111111111", qty=3,
                                  title="Linked Chips")
        self.cloud.seed_from_local(slug, local_a)
        # Local row that differs from cloud (local-owned) -> never overwritten.
        local_d = self.seed_local("Chips", "444444444444", qty=2,
                                  title="My Local Title")
        cloud_d = self.cloud.seed_from_local(slug, local_d)
        cloud_d["title"] = "Their Cloud Title"
        cloud_d["rev"] = self.cloud._next_rev()
        # Cloud-only row + category + whole database.
        cloud_only = {
            **self.cloud._blank_row(slug, "222222222222"),
            "title": "Cloud Item", "quantity_on_hand": 7,
            "lookup_status": "found", "rev": self.cloud._next_rev(),
            "created_at": self.cloud._now(), "updated_at": self.cloud._now(),
        }
        self.cloud.products[f"{slug}:222222222222"] = cloud_only
        self.cloud.add_database("extra-aisle", "Extra Aisle", 1)
        self.cloud.products[f"extra-aisle:333333333333"] = {
            **self.cloud._blank_row("extra-aisle", "333333333333"),
            "title": "Extra Thing", "quantity_on_hand": 4,
            "lookup_status": "found", "rev": self.cloud._next_rev(),
        }

        agent = self.agent()
        # Local Extra Aisle doesn't exist yet; seed local Chips db exists.
        res = agent.tick()
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["pulled"]["products_added"], 2)
        self.assertEqual(res["pulled"]["databases_added"], 1)
        self.assertEqual(res["pulled"]["categories_added"], 1)
        self.assertEqual(agent._state["cloud_keys"].count(
            f"{slug}:111111111111"), 1)

        db = self.local_db("Chips")
        try:
            got_a = db.get("111111111111")
            self.assertEqual(int(got_a["rev"]), int(
                self.cloud.products[f"{slug}:111111111111"]["rev"]))
            self.assertEqual(db.get("222222222222")["title"], "Cloud Item")
            self.assertEqual(db.get("222222222222")["quantity_on_hand"], 7)
            self.assertEqual(db.get("444444444444")["title"], "My Local Title")
            self.assertEqual(int(db.get("444444444444")["rev"]), 0)
        finally:
            db.close()
        extra_path = cloud_sync.local_db_path(self.registry, "extra-aisle")
        self.assertTrue(extra_path.is_file())
        extra_db = InventoryDB(str(extra_path))
        try:
            self.assertEqual(extra_db.get("333333333333")["title"],
                             "Extra Thing")
        finally:
            extra_db.close()
        cats = cloud_agent.CategoryRegistry(
            base_dir=self.registry.base_dir).list_categories()
        self.assertIn("Test Category", cats)

        # A remote change to the cloud-tracked row refreshes locally.
        target = self.cloud.products[f"{slug}:111111111111"]
        target["title"] = "Renamed On Web"
        target["quantity_on_hand"] = 12
        target["rev"] = self.cloud._next_rev()
        res2 = agent.tick()
        self.assertEqual(res2["pulled"]["products_updated"], 1)
        db = self.local_db("Chips")
        try:
            got = db.get("111111111111")
            self.assertEqual(got["title"], "Renamed On Web")
            self.assertEqual(got["quantity_on_hand"], 12)
        finally:
            db.close()

    def test_outbox_scan_edit_qty_delete_replay(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        local_a = self.seed_local("Chips", "111111111111", qty=3,
                                  title="Original")
        self.cloud.seed_from_local(slug, local_a)

        agent = self.agent()
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, "Chips")
        try:
            wrapped.record_scan("111111111111", None, [], 1)  # qty 4
            wrapped.record_scan("999999999999", None, [], 1)  # new UPC
            self.assertEqual(len(agent.pending_ops()), 2)
            self.assertEqual(wrapped.get("111111111111")["quantity_on_hand"], 4)
        finally:
            wrapped.close()

        res = agent.tick()
        self.assertTrue(res["ok"], res)
        self.assertEqual(agent.pending_ops(), [])
        self.assertEqual(
            self.cloud.products[f"{slug}:111111111111"]["quantity_on_hand"], 4)
        new_row = self.cloud.products[f"{slug}:999999999999"]
        self.assertEqual(new_row["quantity_on_hand"], 1)
        self.assertEqual(new_row["lookup_status"], "not_found")
        self.assertIn(f"{slug}:999999999999", self.cloud.lookup_queue)

        # Real lookup enrichment on cloud + local scan should not lose data.
        new_row["title"] = "Enriched Item"
        new_row["lookup_status"] = "found"
        new_row["rev"] = self.cloud._next_rev()

        # Edit metadata + absolute quantity + delete through the wrapper.
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, "Chips")
        try:
            wrapped.update_fields("111111111111", {"title": "Edited Name"})
            wrapped.set_quantity("111111111111", 9)
            agent.tick()
            cloud_a = self.cloud.products[f"{slug}:111111111111"]
            self.assertEqual(cloud_a["title"], "Edited Name")
            self.assertEqual(cloud_a["quantity_on_hand"], 9)
            self.assertEqual(cloud_a["shelf_stock"], 9)
            self.assertEqual(cloud_a["back_stock"], 0)
            self.assertEqual(
                cloud_a["shelf_stock"] + cloud_a["back_stock"],
                cloud_a["quantity_on_hand"])
            self.assertEqual(wrapped.get("111111111111")["quantity_on_hand"], 9)

            wrapped.delete("111111111111")
            agent.tick()
            self.assertEqual(int(
                self.cloud.products[f"{slug}:111111111111"]["deleted"]), 1)
            self.assertIsNone(wrapped.get("111111111111"))
            self.assertEqual(agent.pending_ops(), [])
        finally:
            wrapped.close()

    def test_discontinued_flag_syncs_to_cloud_and_back(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        local_a = self.seed_local("Chips", "111111111111", qty=3,
                                  title="Linked Chips")
        cloud_a = self.cloud.seed_from_local(slug, local_a)
        agent = self.agent()
        self.assertTrue(agent.tick()["ok"])
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, "Chips")
        try:
            wrapped.update_fields("111111111111", {"discontinued": 1})
            self.assertEqual(wrapped.get("111111111111")["discontinued"], 1)
            self.assertTrue(agent.tick()["ok"])
            self.assertEqual(cloud_a["discontinued"], 1)
            self.assertEqual(agent.pending_ops(), [])
            # Remote uncheck refreshes local tracked row.
            cloud_a["discontinued"] = 0
            cloud_a["rev"] = self.cloud._next_rev()
            cloud_a["updated_by"] = "Other Employee"
            self.assertTrue(agent.tick()["ok"])
            self.assertEqual(wrapped.get("111111111111")["discontinued"], 0)
        finally:
            wrapped.close()

    def test_manually_populated_flag_syncs_to_cloud_and_back(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        local_a = self.seed_local("Chips", "111111111111", qty=3,
                                  title="Unknown Manual Chips")
        cloud_a = self.cloud.seed_from_local(slug, local_a)
        cloud_a["lookup_status"] = "not_found"
        agent = self.agent()
        self.assertTrue(agent.tick()["ok"])
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, "Chips")
        try:
            wrapped.update_fields("111111111111", {"manually_populated": 1})
            self.assertEqual(wrapped.get("111111111111")["manually_populated"], 1)
            self.assertTrue(agent.tick()["ok"])
            self.assertEqual(cloud_a["manually_populated"], 1)
            self.assertEqual(cloud_a["lookup_status"], "not_found")
            # Remote uncheck refreshes the local tracked row.
            cloud_a["manually_populated"] = 0
            cloud_a["rev"] = self.cloud._next_rev()
            cloud_a["updated_by"] = "Other Employee"
            self.assertTrue(agent.tick()["ok"])
            self.assertEqual(wrapped.get("111111111111")["manually_populated"], 0)
        finally:
            wrapped.close()

    def test_category_rename_and_remove_sync_with_cloud(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        self.cloud.add_category("Snack")
        local_a = self.seed_local("Chips", "111111111111", qty=2,
                                  title="Linked Chips", category="Snack")
        cloud_a = self.cloud.seed_from_local(slug, local_a)
        agent = self.agent()
        self.assertTrue(agent.tick()["ok"])
        cats = inventory_db.CategoryRegistry(base_dir=self.registry.base_dir)
        self.assertIn("Snack", cats.list_categories())
        # Desktop category management renames the local registry + rows, then
        # queues one cloud category rename op (not per-row product edits).
        ok, new_name = cats.rename("Snack", "Crispy Snacks")
        self.assertTrue(ok, new_name)
        agent.enqueue_category_rename("Snack", new_name)
        self.assertTrue(agent.tick()["ok"])
        self.assertEqual(cloud_a["category"], "Crispy Snacks")
        old_row = self.cloud.categories.get("Snack")
        if old_row is None:
            old_row = next(c for c in self.cloud.categories.values()
                           if c["name"].lower() == "snack")
        self.assertEqual(old_row["deleted"], 1)
        new_row = next(c for c in self.cloud.categories.values()
                       if c["name"].lower() == new_name.lower())
        self.assertEqual(new_row["deleted"], 0)
        self.assertEqual(agent.pending_ops(), [])
        self.assertIn(new_name, cats.list_categories())
        self.assertNotIn("Snack", cats.list_categories())
        # Cloud tombstones remove categories from the desktop registry on pull.
        self.cloud.categories["Legacy"] = {"name": "Legacy", "deleted": 0,
                                           "rev": self.cloud._next_rev()}
        self.assertTrue(agent.tick()["ok"])
        self.assertIn("Legacy", cats.list_categories())
        self.cloud.categories["Legacy"]["deleted"] = 1
        self.cloud.categories["Legacy"]["rev"] = self.cloud._next_rev()
        self.assertTrue(agent.tick()["ok"])
        self.assertNotIn("Legacy", cats.list_categories())
        # Delete refused while products still use the category.
        agent.enqueue_category_delete(new_name)
        res = agent.tick()
        self.assertTrue(res["ok"])
        self.assertTrue(res["flush"]["warnings"], res["flush"])
        self.assertEqual(new_row["deleted"], 0)

    def test_pending_scan_delta_not_double_counted_on_additive_push(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        # Local-only product with existing stock, then a local scan.
        self.seed_local("Chips", "555555555555", qty=5, title="Local Only",
                        lookup_status="not_found")
        agent = self.agent()
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, "Chips")
        try:
            wrapped.record_scan("555555555555", None, [], 1)  # local qty 6
            self.assertEqual(wrapped.get("555555555555")["quantity_on_hand"], 6)
        finally:
            wrapped.close()
        res = agent.tick()
        self.assertTrue(res["ok"], res)
        cloud_row = self.cloud.products[f"{slug}:555555555555"]
        self.assertEqual(cloud_row["quantity_on_hand"], 6)
        self.assertEqual(cloud_row["title"], "Local Only")
        self.assertIn(f"{slug}:555555555555", self.cloud.lookup_queue)
        # Local scan queue emptied; local qty matches cloud.
        self.assertEqual(agent.pending_ops(), [])
        db = self.local_db("Chips")
        try:
            self.assertEqual(db.get("555555555555")["quantity_on_hand"], 6)
        finally:
            db.close()

    def test_offline_outbox_persists_across_restart_and_dedupes(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        self.cloud.seed_from_local(
            slug, self.seed_local("Chips", "111111111111", qty=2))
        agent = self.agent()
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, "Chips")
        try:
            self.cloud.offline = True
            wrapped.record_scan("111111111111", None, [], 1)
            wrapped.record_scan("111111111111", None, [], 1)
            wrapped.record_scan("777777777777", None, [], 1)
        finally:
            wrapped.close()
        # Two scans of the same UPC coalesce into one queued op (delta 2).
        ops = agent.pending_ops()
        self.assertEqual(len(ops), 2)
        self.assertEqual(sum(int(op["body"].get("quantity_delta") or 0)
                             for op in ops if op["upc"] == "111111111111"), 2)
        res = agent.tick()
        self.assertFalse(res["ok"])
        self.assertTrue(res["network_error"])
        self.assertEqual(len(agent.pending_ops()), 2)
        outbox_file = cloud_sync.outbox_path(self.registry)
        self.assertTrue(outbox_file.is_file())
        saved = json.loads(outbox_file.read_text(encoding="utf-8"))
        self.assertEqual(len(saved), 2)

        # New process/agent resumes the persisted outbox.  Simulate a lost
        # response after the server applied the mutation: the op retries with
        # the same op_id and is deduped (no double quantity).
        self.cloud.offline = False
        self.cloud.apply_then_fail = 1
        agent2 = self.agent()
        self.assertEqual(len(agent2.pending_ops()), 2)
        res2 = agent2.tick()
        self.assertFalse(res2["ok"])
        self.assertTrue(res2["network_error"])
        # First op applied server-side but its response was lost: both ops
        # are still queued and will retry with their original op_ids.
        self.assertEqual(len(agent2.pending_ops()), 2)
        op_ids = {op["op_id"] for op in agent2.pending_ops()}
        res3 = agent2.tick()
        self.assertTrue(res3["ok"], res3)
        self.assertEqual(agent2.pending_ops(), [])
        # 111111111111: cloud qty 2 + 2 = 4; 777777777777 created with qty 1.
        self.assertEqual(
            self.cloud.products[f"{slug}:111111111111"]["quantity_on_hand"], 4)
        self.assertEqual(
            self.cloud.products[f"{slug}:777777777777"]["quantity_on_hand"], 1)
        # The retried op reused its original op_id and was not re-applied.
        scans_applied = [oid for oid, action in self.cloud.mutation_log
                         if action == "scan"]
        self.assertEqual(len(scans_applied), len(set(scans_applied)))
        self.assertTrue(op_ids & set(scans_applied))

    def test_two_employees_scan_same_new_upc_converge(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        # Two desktop copies (separate registries), same cloud.
        td_a = tempfile.mkdtemp()
        td_b = tempfile.mkdtemp()
        try:
            reg_a = DatabaseRegistry(base_dir=Path(td_a) / "databases")
            reg_b = DatabaseRegistry(base_dir=Path(td_b) / "databases")
            for reg in (reg_a, reg_b):
                db = InventoryDB(str(cloud_sync.local_db_path(reg, slug)))
                db.close()
            agent_a = self.agent(registry=reg_a)
            agent_b = self.agent(registry=reg_b)
            db_a = cloud_agent.SyncedInventoryDB(
                str(cloud_sync.local_db_path(reg_a, slug)), agent_a, slug,
                "Chips")
            db_b = cloud_agent.SyncedInventoryDB(
                str(cloud_sync.local_db_path(reg_b, slug)), agent_b, slug,
                "Chips")
            try:
                db_a.record_scan("888888888888", None, [], 1)
                db_b.record_scan("888888888888", None, [], 1)
            finally:
                db_a.close()
                db_b.close()
            # Run both adapters (threads prove the lock/serialization holds).
            threads = [
                threading.Thread(target=agent_a.tick),
                threading.Thread(target=agent_b.tick),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            # Converge with another pull pass on both sides.
            agent_a.tick()
            agent_b.tick()
            row = self.cloud.products[f"{slug}:888888888888"]
            self.assertEqual(row["quantity_on_hand"], 2)
            for agent, reg in ((agent_a, reg_a), (agent_b, reg_b)):
                check = InventoryDB(str(cloud_sync.local_db_path(reg, slug)))
                try:
                    self.assertEqual(
                        check.get("888888888888")["quantity_on_hand"], 2)
                finally:
                    check.close()
        finally:
            shutil.rmtree(td_a, ignore_errors=True)
            shutil.rmtree(td_b, ignore_errors=True)

    def test_audit_catalog_race_one_added_one_ignored(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        td_a = tempfile.mkdtemp()
        td_b = tempfile.mkdtemp()
        try:
            reg_a = DatabaseRegistry(base_dir=Path(td_a) / "databases")
            reg_b = DatabaseRegistry(base_dir=Path(td_b) / "databases")
            for reg in (reg_a, reg_b):
                db = InventoryDB(str(cloud_sync.local_db_path(reg, slug)))
                db.close()
            agent_a = self.agent(registry=reg_a)
            agent_b = self.agent(registry=reg_b)
            db_a = cloud_agent.SyncedInventoryDB(
                str(cloud_sync.local_db_path(reg_a, slug)), agent_a, slug,
                "Chips", audit_getter=lambda: True)
            db_b = cloud_agent.SyncedInventoryDB(
                str(cloud_sync.local_db_path(reg_b, slug)), agent_b, slug,
                "Chips", audit_getter=lambda: True)
            try:
                db_a.record_scan("121212121212", {"lookup_status": "not_found"},
                                 [], 1)
                db_b.record_scan("121212121212", {"lookup_status": "not_found"},
                                 [], 1)
            finally:
                db_a.close()
                db_b.close()
            self.assertTrue(agent_a.pending_ops()[0]["body"].get("audit"))
            self.assertTrue(agent_b.pending_ops()[0]["body"].get("audit"))
            agent_a.tick()
            agent_b.tick()
            row = self.cloud.products[f"{slug}:121212121212"]
            self.assertEqual(row["quantity_on_hand"], 1)
            self.assertEqual(self.cloud.audit_ignored, 1)
            self.assertEqual(agent_a.pending_ops(), [])
            self.assertEqual(agent_b.pending_ops(), [])
        finally:
            shutil.rmtree(td_a, ignore_errors=True)
            shutil.rmtree(td_b, ignore_errors=True)

    def test_cloud_tombstone_only_deletes_cloud_tracked_rows(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        tracked = self.seed_local("Chips", "111111111111", qty=2)
        self.cloud.seed_from_local(slug, tracked)
        local_only = self.seed_local("Chips", "222222222222", qty=3)
        self.cloud.seed_from_local(slug, local_only)  # differ from local?
        # Make the second row differ locally so it stays local-owned:
        db = self.local_db("Chips")
        try:
            db.update_fields("222222222222", {"title": "Edited Locally"})
        finally:
            db.close()
        agent = self.agent()
        agent.tick()  # links row 1; keeps row 2 local-owned
        self.cloud.remote_delete(slug, "111111111111")
        self.cloud.remote_delete(slug, "222222222222")
        res = agent.tick()
        self.assertEqual(res["pulled"]["products_deleted"], 1)
        db = self.local_db("Chips")
        try:
            self.assertIsNone(db.get("111111111111"))
            self.assertIsNotNone(db.get("222222222222"))
            self.assertEqual(db.get("222222222222")["title"], "Edited Locally")
        finally:
            db.close()

    def test_delete_op_supersedes_pending_scans_and_edits(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        self.cloud.seed_from_local(
            slug, self.seed_local("Chips", "111111111111", qty=1))
        agent = self.agent()
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, "Chips")
        try:
            wrapped.record_scan("111111111111", None, [], 1)
            wrapped.update_fields("111111111111", {"brand": "Queued Brand"})
            self.assertEqual(len(agent.pending_ops()), 2)
            wrapped.delete("111111111111")
            ops = agent.pending_ops()
            self.assertEqual([op["kind"] for op in ops], ["delete"])
        finally:
            wrapped.close()
        res = agent.tick()
        self.assertTrue(res["ok"], res)
        self.assertEqual(int(
            self.cloud.products[f"{slug}:111111111111"]["deleted"]), 1)
        # The DELETE op did not get resurrected by stale scan/edit ops.
        self.assertEqual(agent.pending_ops(), [])

    def test_pause_blocks_ticks_and_auth_error_keeps_outbox(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        self.cloud.seed_from_local(
            slug, self.seed_local("Chips", "111111111111", qty=1))
        agent = self.agent()
        with agent.lock:
            agent.enqueue_scan(slug, "111111111111", 1)
        # Paused agent must not contact the cloud until resumed.
        agent.pause(wait=True)
        calls_before = len(self.cloud.calls)
        res = agent.tick()
        self.assertTrue(res["ok"])
        self.assertEqual(len(self.cloud.calls), calls_before)
        self.assertEqual(len(agent.pending_ops()), 1)
        agent.resume(reload=False)

        # A 401/403 keeps queued ops (so a fixed token can replay them).
        self.cloud.force_error_status = 401
        res2 = agent.tick()
        self.assertFalse(res2["ok"])
        self.assertTrue(res2["auth_error"])
        self.assertEqual(len(agent.pending_ops()), 1)
        self.assertIn("auth error", agent._last_status)

        self.cloud.force_error_status = 0
        res3 = agent.tick()
        self.assertTrue(res3["ok"], res3)
        self.assertEqual(agent.pending_ops(), [])
        self.assertEqual(
            self.cloud.products[f"{slug}:111111111111"]["quantity_on_hand"], 2)

    def test_bulk_quantity_edits_flush_in_one_batch_request(self):
        label = "Bulk Qty"
        slug = "bulk-qty"
        self.cloud.add_database(slug, label, 0)
        upcs = ["111111111111", "222222222222", "333333333333",
                "444444444444", "555555555555"]
        for upc in upcs:
            self.cloud.seed_from_local(
                slug, self.seed_local(label, upc, qty=1, title=f"Item {upc}"))
        agent = self.agent()
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, label)
        try:
            result = wrapped.set_many_quantities(upcs, 9)
            self.assertEqual(result["updated"], 5)
            self.assertEqual(result["skipped"], 0)
            self.assertEqual(result["failures"], [])
            self.assertEqual(len(agent.pending_ops()), 5)
        finally:
            wrapped.close()
        out = agent.flush_outbox()
        self.assertFalse(out["network_error"])
        self.assertEqual(out["flushed"], 5)
        self.assertEqual(out["network_error"], False)
        self.assertEqual(agent.pending_ops(), [])
        batch_calls = [c for c in self.cloud.calls
                       if c[0] == "POST" and c[1] == cloud_agent.BULK_QTY_PATH]
        self.assertEqual(len(batch_calls), 1)
        self.assertEqual(len(batch_calls[0][2].get("items") or []), 5)
        individual_patches = [c for c in self.cloud.calls if c[0] == "PATCH"
                              and c[1].startswith("/api/inventory/products/")]
        self.assertEqual(individual_patches, [])
        for upc in upcs:
            row = self.cloud.products[f"{slug}:{upc}"]
            self.assertEqual(row["quantity_on_hand"], 9)
            self.assertEqual(row["shelf_stock"] + row["back_stock"], 9)
        db = self.local_db(label)
        try:
            for upc in upcs:
                self.assertEqual(db.get(upc)["quantity_on_hand"], 9)
        finally:
            db.close()
        # Re-applying the same quantity queues nothing.
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, label)
        try:
            again = wrapped.set_many_quantities(upcs, 9)
            self.assertEqual(again["updated"], 0)
            self.assertEqual(again["skipped"], 5)
            self.assertEqual(agent.pending_ops(), [])
        finally:
            wrapped.close()

    def test_pause_interrupts_bulk_outbox_flush_between_batches(self):
        label = "Bulk Pause"
        slug = "bulk-pause"
        self.cloud.add_database(slug, label, 0)
        total = cloud_agent.BULK_QTY_BATCH_SIZE + 5
        upcs = [f"99{i:010d}" for i in range(1, total + 1)]
        for upc in upcs:
            self.cloud.seed_from_local(
                slug, self.seed_local(label, upc, qty=1, title=f"Item {upc}"))
        agent = self.agent()
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, label)
        try:
            result = wrapped.set_many_quantities(upcs, 7)
            self.assertEqual(result["updated"], total)
            self.assertEqual(len(agent.pending_ops()), total)
        finally:
            wrapped.close()
        original = self.cloud
        paused = []

        def request(method, path, payload=None, timeout=20):
            res = original(method, path, payload, timeout=timeout)
            if (method == "POST" and path == cloud_agent.BULK_QTY_PATH
                    and not paused):
                paused.append(path)
                agent.pause()  # simulate Sync Data's pause(wait=True)
            return res
        agent._request_fn = request
        first = agent.flush_outbox()
        self.assertTrue(first["paused"], first)
        self.assertEqual(first["flushed"], cloud_agent.BULK_QTY_BATCH_SIZE)
        self.assertEqual(len(agent.pending_ops()), 5)
        batch_calls = [c for c in self.cloud.calls
                       if c[1] == cloud_agent.BULK_QTY_PATH]
        self.assertEqual(len(batch_calls), 1)
        # Resume drains the rest in a second batch instead of stalling.
        agent.resume(reload=False)
        second = agent.flush_outbox()
        self.assertFalse(second["paused"])
        self.assertEqual(second["flushed"], 5)
        self.assertEqual(agent.pending_ops(), [])
        batch_calls = [c for c in self.cloud.calls
                       if c[1] == cloud_agent.BULK_QTY_PATH]
        self.assertEqual(len(batch_calls), 2)
        for upc in upcs:
            self.assertEqual(
                self.cloud.products[f"{slug}:{upc}"]["quantity_on_hand"], 7)

    def test_bulk_quantity_conflict_adopts_cloud_and_keeps_other_items(self):
        label = "Bulk Conflict"
        slug = "bulk-conflict"
        self.cloud.add_database(slug, label, 0)
        upcs = ["111111111111", "222222222222"]
        for upc in upcs:
            self.cloud.seed_from_local(
                slug, self.seed_local(label, upc, qty=1, title=f"Item {upc}"))
        agent = self.agent()
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, label)
        try:
            result = wrapped.set_many_quantities(upcs, 5)
            self.assertEqual(result["updated"], 2)
        finally:
            wrapped.close()
        # Another employee changes the first product's count on the web.
        self.cloud.remote_scan(slug, upcs[0], 19)
        out = agent.flush_outbox()
        # First product conflicts on quantity, keeps the cloud count, and
        # retries the non-conflicting shelf_stock field as its own op; the
        # second product applies in the original batch.
        self.assertEqual(out["flushed"], 2)
        self.assertEqual(out["dropped"], 1)
        self.assertTrue(any("Cloud conflict for 111111111111" in w
                            for w in out["warnings"]), out["warnings"])
        self.assertTrue(any("saving other fields" in w
                            for w in out["warnings"]), out["warnings"])
        self.assertEqual(agent.pending_ops(), [])
        self.assertEqual(
            self.cloud.products[f"{slug}:{upcs[0]}"]["quantity_on_hand"], 20)
        self.assertEqual(
            self.cloud.products[f"{slug}:{upcs[0]}"]["shelf_stock"], 5)
        self.assertEqual(
            self.cloud.products[f"{slug}:{upcs[1]}"]["quantity_on_hand"], 5)
        db = self.local_db(label)
        try:
            self.assertEqual(db.get(upcs[0])["quantity_on_hand"], 20)
            self.assertEqual(db.get(upcs[1])["quantity_on_hand"], 5)
        finally:
            db.close()

    def test_wipe_refresh_resets_state_and_clears_outbox(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        self.cloud.add_category("Cloud Category")
        local = self.seed_local("Chips", "111111111111", qty=4)
        self.cloud.seed_from_local(slug, local)
        export = self.cloud._export()
        # Pending local op + stale state exist before the wipe.
        agent = self.agent()
        with agent.lock:
            agent.enqueue_scan(slug, "999999999999", 1)
        cloud_sync.save_sync_state(self.registry, {
            "rev": 1, "cloud_keys": [], "cloud_dbs": [],
            "cloud_deleted_dbs": [], "cloud_categories": [], "updated_at": ""})
        from unittest import mock
        with mock.patch.object(cloud_sync, "export_cloud_inventory",
                               return_value=export):
            cloud_sync.wipe_local_refresh(
                self.registry,
                cloud_sync.CloudConfig(url="https://fake.test", token="tok"))
        state = cloud_sync.load_sync_state(self.registry)
        self.assertEqual(state["rev"], export["rev"])
        self.assertIn(f"{slug}:111111111111", state["cloud_keys"])
        self.assertIn("Cloud Category", state["cloud_categories"])
        self.assertEqual(cloud_sync.load_outbox(self.registry), [])
        db = self.local_db("Chips")
        try:
            self.assertEqual(db.get("111111111111")["quantity_on_hand"], 4)
        finally:
            db.close()


    def test_background_edit_conflict_keeps_cloud_field_and_saves_safe_fields(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        seeded = self.seed_local("Chips", "111111111111", qty=2,
                                 title="Cloud Title", brand="Cloud Brand")
        self.cloud.seed_from_local(slug, seeded)
        agent = self.agent()
        res0 = agent.tick()
        self.assertTrue(res0["ok"], res0)
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, "Chips")
        try:
            wrapped.update_fields("111111111111",
                                  {"title": "Local Title", "brand": "Local Brand"})
            ops = agent.pending_ops()
            self.assertEqual(len(ops), 1)
            self.assertEqual(ops[0]["body"].get("base_fields"),
                             {"title": "Cloud Title", "brand": "Cloud Brand"})
            # Another employee changes the title in the cloud first.
            key = f"{slug}:111111111111"
            self.cloud.products[key]["title"] = "Boone Title"
            self.cloud.products[key]["updated_by"] = "Boone"
            self.cloud.products[key]["rev"] = self.cloud._next_rev()
            res = agent.tick()
            self.assertTrue(res["ok"], res)
            self.assertEqual(agent.pending_ops(), [])
            self.assertEqual(self.cloud.products[key]["title"], "Boone Title")
            self.assertEqual(self.cloud.products[key]["brand"], "Local Brand")
            warnings = " ".join(res["flush"]["warnings"])
            self.assertIn("kept existing Product name (changed by Boone)", warnings)
            self.assertIn("saving other fields", warnings)
        finally:
            wrapped.close()
        db = self.local_db("Chips")
        try:
            local = db.get("111111111111")
            self.assertEqual(local["title"], "Boone Title")
            self.assertEqual(local["brand"], "Local Brand")
        finally:
            db.close()

    def test_background_edit_conflict_on_only_field_skips_op(self):
        slug = "chips"
        self.cloud.add_database(slug, "Chips", 0)
        seeded = self.seed_local("Chips", "111111111111", qty=2,
                                 title="Cloud Title", brand="Cloud Brand")
        self.cloud.seed_from_local(slug, seeded)
        agent = self.agent()
        self.assertTrue(agent.tick()["ok"])
        wrapped = cloud_agent.SyncedInventoryDB(
            str(cloud_sync.local_db_path(self.registry, slug)), agent,
            slug, "Chips")
        try:
            wrapped.update_fields("111111111111", {"title": "Local Title"})
            self.assertEqual(agent.pending_ops()[0]["body"].get("base_fields"),
                             {"title": "Cloud Title"})
            key = f"{slug}:111111111111"
            self.cloud.products[key]["title"] = "Boone Title"
            self.cloud.products[key]["updated_by"] = "Boone"
            self.cloud.products[key]["rev"] = self.cloud._next_rev()
            res = agent.tick()
            self.assertTrue(res["ok"], res)
            self.assertEqual(agent.pending_ops(), [])
            self.assertEqual(self.cloud.products[key]["title"], "Boone Title")
            warnings = " ".join(res["flush"]["warnings"])
            self.assertIn("edit skipped", warnings)
        finally:
            wrapped.close()
        db = self.local_db("Chips")
        try:
            self.assertEqual(db.get("111111111111")["title"], "Boone Title")
        finally:
            db.close()


    def test_pull_found_row_clears_desktop_pending_lookup_queue(self):
        slug = "lookup-pull"
        self.cloud.add_database(slug, "Lookup Pull", 0)
        upc = "5449000000996"
        row = self.seed_local("Lookup Pull", upc, qty=1, title="Lookup Item",
                              lookup_status="found")
        self.cloud.seed_from_local(slug, row)
        agent = self.agent()
        agent.tick()  # first pull links the identical local row
        db = self.local_db("Lookup Pull")
        try:
            db.record_scan(upc, {"lookup_status": "not_found", "title": ""}, [], 0)
            db.queue_lookup(upc)
            self.assertEqual(db.pending_lookups(), [upc])
        finally:
            db.close()
        with self.cloud.lock:
            cprod = self.cloud.products[f"{slug}:{upc}"]
            cprod["rev"] = self.cloud._next_rev()
            cprod["lookup_status"] = "found"
            cprod["title"] = "Lookup Item"
        agent.tick()
        db = self.local_db("Lookup Pull")
        try:
            self.assertEqual(db.pending_lookups(), [])
            self.assertEqual(db.get(upc)["lookup_status"], "found")
            self.assertEqual(db.get(upc)["title"], "Lookup Item")
        finally:
            db.close()

    def test_lookup_result_pushed_to_cloud_clears_both_queues(self):
        slug = "lookup-push"
        self.cloud.add_database(slug, "Lookup Push", 0)
        upc = "036000291452"
        row = self.seed_local("Lookup Push", upc, qty=1, title="",
                              brand="", lookup_status="not_found")
        self.cloud.seed_from_local(slug, row)
        with self.cloud.lock:
            cprod = self.cloud.products[f"{slug}:{upc}"]
            cprod.update({"title": "", "brand": "", "lookup_status": "not_found"})
            self.cloud.lookup_queue[f"{slug}:{upc}"] = {
                "db_slug": slug, "upc": upc, "state": "queued"}
        db = self.local_db("Lookup Push")
        try:
            self.assertTrue(db.queue_lookup(upc))
        finally:
            db.close()
        agent = self.agent()
        agent.enqueue_lookup(slug, upc, {"title": "Desktop Lookup",
                                         "brand": "ACME", "srp": 4.25},
                             ["upcitemdb"])
        result = agent.flush_outbox()
        self.assertEqual(result["flushed"], 1)
        self.assertEqual(result["network_error"], False)
        with self.cloud.lock:
            cp = self.cloud.products[f"{slug}:{upc}"]
            self.assertEqual(cp["title"], "Desktop Lookup")
            self.assertEqual(cp["brand"], "ACME")
            self.assertEqual(cp["lookup_status"], "found")
            self.assertIn("upcitemdb", cp.get("lookup_sources", ""))
            self.assertNotIn(f"{slug}:{upc}", self.cloud.lookup_queue)
        db = self.local_db("Lookup Push")
        try:
            self.assertEqual(db.pending_lookups(), [])
            got = db.get(upc)
            self.assertEqual(got["lookup_status"], "found")
            self.assertEqual(got["title"], "Desktop Lookup")
        finally:
            db.close()

    def test_move_queued_to_cloud_moves_row_and_transfers_key(self):
        slug, to_slug = "move-from", "move-to"
        self.cloud.add_database(slug, "Move From", 0)
        self.cloud.add_database(to_slug, "Move To", 0)
        upc = "012000161155"
        row = self.seed_local("Move From", upc, qty=5, title="Movable",
                              category="Dairy", srp=2.5, cost=1.25)
        self.cloud.seed_from_local(slug, row)
        with self.cloud.lock:
            base_rev = int(self.cloud.products[f"{slug}:{upc}"].get("rev") or 0)
        raw = self.local_db("Move From")
        dest_raw = InventoryDB(str(cloud_sync.local_db_path(self.registry, to_slug)))
        try:
            self.assertEqual(inventory_db.move_product_to_database(
                raw, dest_raw, upc)["title"], "Movable")
            self.assertIsNone(raw.get(upc))
        finally:
            raw.close()
            dest_raw.close()
        dest_check = self.local_db("Move To")
        try:
            self.assertEqual(dest_check.get(upc)["quantity_on_hand"], 5)
            self.assertEqual(dest_check.get(upc)["category"], "Dairy")
        finally:
            dest_check.close()
        agent = self.agent()
        agent.enqueue_move(slug, to_slug, upc, base_rev=base_rev)
        out = agent.flush_outbox()
        self.assertEqual(out["flushed"], 1)
        self.assertEqual(out["network_error"], False)
        with self.cloud.lock:
            src = self.cloud.products[f"{slug}:{upc}"]
            dst = self.cloud.products[f"{to_slug}:{upc}"]
            self.assertEqual(int(src["deleted"]), 1)
            self.assertEqual(int(dst["deleted"]), 0)
            self.assertEqual(dst["title"], "Movable")
            self.assertEqual(dst["quantity_on_hand"], 5)
        st = cloud_sync.load_sync_state(self.registry)
        keys = set(st.get("cloud_keys") or [])
        self.assertNotIn(f"{slug}:{upc}", keys)
        self.assertIn(f"{to_slug}:{upc}", keys)
        dest = self.local_db("Move To")
        try:
            self.assertEqual(dest.get(upc)["title"], "Movable")
        finally:
            dest.close()

    def test_move_zero_base_rev_and_snapshot_reach_cloud(self):
        slug, to_slug = "move-from", "move-to"
        self.cloud.add_database(slug, "Move From", 0)
        self.cloud.add_database(to_slug, "Move To", 1)
        upc = "012000161155"
        row = self.seed_local("Move From", upc, qty=4, title="Cloud Old")
        self.cloud.seed_from_local(slug, row)
        # Local row is not cloud tracked (rev 0) and carries a local edit.
        src = self.local_db("Move From")
        dest = self.local_db("Move To")
        try:
            src.update_fields(upc, {"title": "Local Edited"}, history=False)
            before = src.get(upc)
            self.assertEqual(int(before.get("rev") or 0), 0)
            inventory_db.move_product_to_database(src, dest, upc)
        finally:
            src.close()
            dest.close()
        agent = self.agent()
        agent.enqueue_move(slug, to_slug, upc, base_rev=0)
        sent = agent.pending_ops()[0]["body"]
        self.assertNotIn("base_rev", sent)
        self.assertEqual(sent["product"]["title"], "Local Edited")
        out = agent.flush_outbox()
        self.assertEqual(out["flushed"], 1, out)
        self.assertEqual(agent.pending_ops(), [])
        src_row = self.cloud.products[f"{slug}:{upc}"]
        dst_row = self.cloud.products[f"{to_slug}:{upc}"]
        self.assertEqual(int(src_row["deleted"]), 1)
        self.assertEqual(int(dst_row["deleted"]), 0)
        self.assertEqual(dst_row["title"], "Local Edited")
        self.assertEqual(dst_row["quantity_on_hand"], 4)

    def test_move_conflict_retries_with_force(self):
        slug, to_slug = "move-retry-from", "move-retry-to"
        self.cloud.add_database(slug, "Move Retry From", 0)
        self.cloud.add_database(to_slug, "Move Retry To", 1)
        upc = "012000161156"
        row = self.seed_local("Move Retry From", upc, qty=2, title="Retry Item")
        cloud_row = self.cloud.seed_from_local(slug, row)
        src = self.local_db("Move Retry From")
        dest = self.local_db("Move Retry To")
        try:
            inventory_db.move_product_to_database(src, dest, upc)
        finally:
            src.close()
            dest.close()
        agent = self.agent()
        stale_rev = max(1, int(cloud_row.get("rev") or 1) - 1)
        agent.enqueue_move(slug, to_slug, upc, base_rev=stale_rev)
        out = agent.flush_outbox()
        self.assertEqual(out["flushed"], 1, out)
        self.assertEqual(agent.pending_ops(), [])
        self.assertTrue(any("retrying with local snapshot" in w
                            for w in out["warnings"]))
        self.assertEqual(int(self.cloud.products[f"{slug}:{upc}"]["deleted"]), 1)
        self.assertEqual(int(self.cloud.products[f"{to_slug}:{upc}"]["deleted"]), 0)

    def test_override_cloud_catalog_replaces_cloud_with_local(self):
        self.seed_local("Default", "111111111111", qty=6,
                        title="Local Kept", category="Dairy")
        self.seed_local("Chips", "222222222222", qty=3,
                        title="Moved Locally")
        self.cloud.add_database("default", "Default", 0)
        self.cloud.add_database("chips", "Chips", 1)
        self.cloud.add_database("old-aisle", "Old Aisle", 2)
        cloud_keep = self.cloud._blank_row("default", "111111111111")
        cloud_keep.update({"title": "Cloud Stale", "quantity_on_hand": 1,
                           "rev": self.cloud._next_rev()})
        self.cloud.products["default:111111111111"] = cloud_keep
        moved_src = self.cloud._blank_row("default", "222222222222")
        moved_src.update({"title": "Moved Locally", "quantity_on_hand": 3,
                          "rev": self.cloud._next_rev()})
        self.cloud.products["default:222222222222"] = moved_src
        old_row = self.cloud._blank_row("old-aisle", "333333333333")
        old_row.update({"title": "Old Item", "quantity_on_hand": 1,
                        "rev": self.cloud._next_rev()})
        self.cloud.products["old-aisle:333333333333"] = old_row
        cloud_sync.save_outbox(self.registry, [{
            "op_id": "desk_pending", "kind": "delete", "method": "DELETE",
            "path": "/api/inventory/products/111111111111?db=default",
            "body": {}, "db_slug": "default", "upc": "111111111111",
            "created_at": cloud_sync._now_iso() if hasattr(cloud_sync, "_now_iso") else "",
        }])
        cfg = cloud_sync.CloudConfig(url="https://fake.test", token="tok")
        responses = []

        def fake_request(c, path, method="GET", payload=None, timeout=180):
            self.assertEqual(c.token, "tok")
            responses.append((method, path, payload))
            return self.cloud(method, path, payload, timeout=timeout)

        with mock.patch.object(cloud_sync, "_request_json", fake_request):
            result = cloud_sync.override_cloud_catalog(self.registry, cfg)
        self.assertEqual(result["products_written"], 2)
        self.assertEqual(result["products_deleted"], 2)
        self.assertEqual(result["databases_deleted"], 1)
        self.assertTrue(Path(result["cloud_backup"]).is_file())
        backup = json.loads(Path(result["cloud_backup"]).read_text())
        self.assertTrue(any(p["upc"] == "222222222222"
                            for p in backup["products"]))
        # Cloud mirrors local: edited title + quantity, moved source removed.
        kept = self.cloud.products["default:111111111111"]
        self.assertEqual(kept["title"], "Local Kept")
        self.assertEqual(kept["quantity_on_hand"], 6)
        self.assertEqual(int(self.cloud.products["default:222222222222"]["deleted"]), 1)
        moved = self.cloud.products["chips:222222222222"]
        self.assertEqual(int(moved["deleted"]), 0)
        self.assertEqual(moved["quantity_on_hand"], 3)
        self.assertEqual(int(self.cloud.products["old-aisle:333333333333"]["deleted"]), 1)
        self.assertEqual(int(self.cloud.databases["old-aisle"]["deleted"]), 1)
        # Outbox is cleared and the local rows now carry cloud revisions.
        self.assertEqual(cloud_sync.load_outbox(self.registry), [])
        state = cloud_sync.load_sync_state(self.registry)
        self.assertIn("default:111111111111", state["cloud_keys"])
        self.assertIn("chips:222222222222", state["cloud_keys"])
        self.assertNotIn("default:222222222222", state["cloud_keys"])
        chips = self.local_db("Chips")
        try:
            self.assertGreater(int(chips.get("222222222222").get("rev") or 0), 0)
        finally:
            chips.close()
        self.assertEqual(
            cloud_sync.summarize_result("override", result).split(":")[0],
            "Override cloud complete")

    def test_merge_pull_skips_pending_delete_and_move_source(self):
        self.seed_local("Default", "111111111111", qty=1, title="Keep")
        export = {
            "databases": [{"slug": "default", "label": "Default"}],
            "categories": [],
            "products": [
                {"upc": "111111111111", "db_slug": "default", "title": "Keep",
                 "quantity_on_hand": 1, "lookup_status": "found"},
                {"upc": "222222222222", "db_slug": "default",
                 "title": "Deleted Locally", "quantity_on_hand": 2,
                 "lookup_status": "found"},
                {"upc": "333333333333", "db_slug": "default",
                 "title": "Moved Locally", "quantity_on_hand": 2,
                 "lookup_status": "found"},
            ],
        }
        cloud_sync.save_outbox(self.registry, [
            {"op_id": "a", "kind": "delete", "method": "DELETE",
             "path": "/x", "body": {}, "db_slug": "default",
             "upc": "222222222222", "created_at": ""},
            {"op_id": "b", "kind": "move", "method": "POST",
             "path": "/x", "body": {}, "db_slug": "default",
             "upc": "333333333333", "created_at": ""},
        ])
        cfg = cloud_sync.CloudConfig(url="https://fake.test", token="tok")
        out = cloud_sync.pull_cloud_additions(self.registry, cfg,
                                              export_data=export)
        self.assertEqual(out["products_added"], 0)
        self.assertEqual(out["products_skipped"], 3)
        db = self.local_db("Default")
        try:
            self.assertIsNone(db.get("222222222222"))
            self.assertIsNone(db.get("333333333333"))
        finally:
            db.close()

    def test_local_move_helpers_refuse_active_duplicate(self):
        t1, t2 = tempfile.mkstemp(suffix=".db"), tempfile.mkstemp(suffix=".db")
        os.close(t1[0]); os.close(t2[0])
        src, dst = InventoryDB(t1[1]), InventoryDB(t2[1])
        try:
            src.record_scan("012000161155", {"title": "Source", "shelf_stock": 3,
                                             "back_stock": 2}, [], 5)
            dst.record_scan("012000161155", {"title": "Duplicate"}, [], 1)
            with self.assertRaises(ValueError):
                inventory_db.move_product_to_database(src, dst, "012000161155")
            self.assertIsNotNone(src.get("012000161155"))
            self.assertEqual(dst.get("012000161155")["title"], "Duplicate")
        finally:
            src.close(); dst.close()
            for _, path in (t1, t2):
                for suffix in ("", "-wal", "-shm"):
                    try:
                        os.remove(path + suffix)
                    except FileNotFoundError:
                        pass


class TestMoveToDatabaseAction(unittest.TestCase):
    class _FakeTree:
        def __init__(self, children, selected):
            self._children = list(children)
            self._selected = set(selected)
        def get_children(self, _item=""):
            return tuple(self._children)
        def selection(self):
            return tuple(c for c in self._children if c in self._selected)

    class _FakeRegistry:
        def __init__(self, labels, dest):
            self._labels = list(labels)
            self._dest = dest
            self.opened = []
        def list_labels(self):
            return list(self._labels)
        def exists(self, label):
            return label in self._labels
        def open(self, label):
            self.opened.append(label)
            return self._dest

    class _FakeAgent:
        def __init__(self):
            self.moves = []
        def enqueue_move(self, *args, **kwargs):
            self.moves.append((args, kwargs))

    def setUp(self):
        td = tempfile.mkdtemp()
        self.src_path = str(Path(td) / "source.db")
        self.dest_path = str(Path(td) / "dest.db")
        self.src = InventoryDB(self.src_path)
        self.dest = InventoryDB(self.dest_path)
        self.agent = self._FakeAgent()
        self.registry = self._FakeRegistry(["Dairy", "Chips"], self.dest)
        self.app = ScannerApp.__new__(ScannerApp)
        self.app.db = self.src
        self.app.label = "Dairy"
        self.app.live_mode = False
        self.app.registry = self.registry
        self.app.cloud_agent = self.agent
        self.app.tree = self._FakeTree(["012000161155"], {"012000161155"})
        self.app._current_slug = lambda: "dairy"
        self.app.logs = []
        self.app._log = self.app.logs.append
        self.app.refresh_list = lambda prefer_code=None: None
        self.app._on_tree_selection = lambda: None
        self.app._update_queue_status = lambda: None
        self.app._cancelled = []

    def tearDown(self):
        try:
            self.src.close()
        except Exception:
            pass
        try:
            self.dest.close()
        except Exception:
            pass
        shutil.rmtree(Path(self.src_path).parent, ignore_errors=True)

    def test_moves_selected_product_to_destination_and_queues_cloud_move(self):
        self.src.record_scan("012000161155", {"title": "Yogurt", "brand": "ACME",
                                               "srp": 2.5, "cost": 1.1,
                                               "category": "Dairy",
                                               "shelf_stock": 2, "back_stock": 3}, [], 5)
        before = self.src.get("012000161155")
        result = self.app.move_selected_to_database("Chips")
        self.assertEqual(result["moved"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertIsNone(self.src.get("012000161155"))
        reopened = InventoryDB(self.dest_path)
        try:
            row = reopened.get("012000161155")
        finally:
            reopened.close()
        self.assertEqual(row["title"], "Yogurt")
        self.assertEqual(row["quantity_on_hand"], 5)
        self.assertEqual(row["shelf_stock"], before["shelf_stock"])
        self.assertEqual(row["back_stock"], before["back_stock"])
        self.assertEqual(row["category"], "Dairy")
        self.assertEqual(self.registry.opened, ["Chips"])
        self.assertEqual(len(self.agent.moves), 1)
        args = self.agent.moves[0][0]
        self.assertEqual(args[0], "dairy")
        self.assertEqual(args[1], "chips")
        self.assertEqual(args[2], "012000161155")
        self.assertIn("Moved 1 product(s) from 'Dairy' to 'Chips'.", self.app.logs[-1])

    def test_refuses_same_or_unknown_destination(self):
        self.src.record_scan("012000161155", {"title": "Yogurt"}, [], 1)
        for target in ("Dairy", "Unknown"):
            result = self.app.move_selected_to_database(target)
            self.assertEqual(result["moved"], 0)
            self.assertGreaterEqual(result["failed"], 1)
            self.assertIsNotNone(self.src.get("012000161155"))
        self.assertEqual(self.agent.moves, [])

    def test_duplicate_in_destination_fails_and_keeps_source(self):
        self.src.record_scan("012000161155", {"title": "Yogurt"}, [], 1)
        self.dest.record_scan("012000161155", {"title": "Already Here"}, [], 1)
        result = self.app.move_selected_to_database("Chips")
        self.assertEqual(result["moved"], 0)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(self.src.get("012000161155")["title"], "Yogurt")
        reopened = InventoryDB(self.dest_path)
        try:
            self.assertEqual(reopened.get("012000161155")["title"], "Already Here")
        finally:
            reopened.close()


class TestAllDatabasesView(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.registry = DatabaseRegistry(base_dir=Path(self.td) / "databases")
        for label, rows in (("Dairy", [
            ("012000161155", {"title": "Milk", "brand": "ACME", "category": "Dairy"}, 3),
            ("036000291452", {"title": "Cheese", "brand": "ACME", "category": "Dairy"}, 2),
        ]), ("Chips", [
            ("012000161155", {"title": "Milk", "brand": "ACME", "category": "Chips"}, 1),
            ("5449000000996", {"title": "Chips", "brand": "Kettle", "category": "Chips"}, 4),
        ])):
            db = self.registry.open(label)
            try:
                for upc, info, qty in rows:
                    db.record_scan(upc, {"lookup_status": "found", **info}, ["seed"], qty)
            finally:
                db.close()
        self.app = ScannerApp.__new__(ScannerApp)
        self.app.registry = self.registry
        self.app.label = "Dairy"
        self.app.db = self.registry.open("Dairy")
        self.app._all_rows = []
        self.app._all_databases_mode = False

    def tearDown(self):
        try:
            self.app.db.close()
        except Exception:
            pass
        shutil.rmtree(self.td, ignore_errors=True)

    def test_collects_all_databases_with_unique_row_keys_and_duplicate_upcs(self):
        rows = self.app._collect_all_database_rows()
        self.assertEqual(len(rows), 4)
        self.assertEqual({r["_db_label"] for r in rows}, {"Dairy", "Chips"})
        self.assertEqual(len({r["_row_key"] for r in rows}), 4)
        milk_rows = [r for r in rows if r["upc"] == "012000161155"]
        self.assertEqual({r["_db_label"] for r in milk_rows}, {"Dairy", "Chips"})
        self.assertEqual({r["_db_slug"] for r in milk_rows}, {"dairy", "chips"})

    def test_filter_matches_product_and_database_fields(self):
        rows = self.app._collect_all_database_rows()
        self.assertEqual(len([r for r in rows if self.app._all_row_matches(r, "")]), 4)
        self.assertEqual(len([r for r in rows if self.app._all_row_matches(r, "kettle")]), 1)
        self.assertEqual(len([r for r in rows if self.app._all_row_matches(r, "dairy")]), 2)
        self.assertEqual(len([r for r in rows if self.app._all_row_matches(r, "036000")]), 1)

    def test_all_databases_view_blocks_mutations(self):
        self.app._all_databases_mode = True
        logs = []
        self.app._log = logs.append
        self.app.process_scan("999999999999")
        self.assertIn("read-only", logs[-1].lower())
        self.assertTrue(self.app._guard_all_databases("edit products"))
        self.assertIn("read-only", logs[-1].lower())
        # Leaving all-databases mode re-enables mutations.
        self.app._all_databases_mode = False
        self.assertFalse(self.app._guard_all_databases("edit products"))


class TestUndoHistory(DbTestCase):
    def setUp(self):
        super().setUp()
        self.db.history_user = "alice"
        self.db.history_actor_name = "Alice"
        self.upc = "036000291452"

    def test_selective_undo_scan_edit_delete_and_conflict(self):
        self.db.record_scan(self.upc, {"title": "Milk"}, [], 1)
        self.db.update_fields(self.upc, {"title": "Whole Milk"})
        self.db.set_quantity(self.upc, 4)
        self.db.delete(self.upc)
        edits = self.db.recent_edits(limit=4)
        self.assertEqual([e["action"] for e in edits],
                         ["delete", "quantity", "edit", "scan"])
        # Undo the older title edit while newer quantity/delete exist: blocked
        # because the row is currently deleted (undo newer deletion first).
        title_edit = next(e for e in edits if e["action"] == "edit")
        ok, _msg = self.db.undo_history_entry(title_edit["id"])
        self.assertFalse(ok)
        # Undo the deletion restores the full snapshot (title Whole Milk, qty 4).
        delete_edit = edits[0]
        ok, _msg = self.db.undo_history_entry(delete_edit["id"])
        self.assertTrue(ok)
        row = self.db.get(self.upc)
        self.assertEqual((row["title"], row["quantity_on_hand"]), ("Whole Milk", 4))
        # Now undo the title edit selectively while quantity edit remains newer
        # but touches different fields.
        title_edit = next(e for e in self.db.recent_edits(4) if e["action"] == "edit")
        ok, _msg = self.db.undo_history_entry(title_edit["id"])
        self.assertTrue(ok)
        row = self.db.get(self.upc)
        self.assertEqual((row["title"], row["quantity_on_hand"]), ("Milk", 4))
        # Undo quantity edit, then the original scan removes the new product.
        qty_edit = next(e for e in self.db.recent_edits(4) if e["action"] == "quantity")
        self.assertTrue(self.db.undo_history_entry(qty_edit["id"])[0])
        self.assertEqual(self.db.get(self.upc)["quantity_on_hand"], 1)
        scan_edit = next(e for e in self.db.recent_edits(4) if e["action"] == "scan")
        self.assertTrue(self.db.undo_history_entry(scan_edit["id"])[0])
        self.assertIsNone(self.db.get(self.upc))
        self.assertEqual(self.db.recent_edits(4), [])

    def test_multi_entry_undo_newest_first_and_conflict_stops(self):
        self.db.record_scan(self.upc, {"title": "Milk"}, [], 1)
        self.db.set_quantity(self.upc, 5)
        self.db.update_fields(self.upc, {"brand": "ACME"})
        edits = self.db.recent_edits(10)
        ids = [e["id"] for e in edits]
        ok, msg = self.db.undo_history_entries(ids)
        self.assertTrue(ok, msg)
        self.assertIn("Undid 3 selected change(s)", msg)
        self.assertIsNone(self.db.get(self.upc))

        # Partial failure: newer unrelated edit is selected and succeeds,
        # older edit to a field with a newer unselected edit must stop.
        upc = "036000291452"
        self.db.record_scan(upc, {"lookup_status": "not_found"}, [], 1)
        self.db.update_fields(upc, {"title": "First"})
        old_title = next(e for e in self.db.recent_edits(10)
                         if e["action"] == "edit" and e["target"] == upc)
        self.db.update_fields(upc, {"title": "Second"})
        self.db.update_fields(upc, {"brand": "Brand Co"})
        current = self.db.recent_edits(10)
        # choose the newest brand edit + old title edit; title has a newer unselected edit
        brand_id = max(e["id"] for e in current if e["target"] == upc)
        ok, msg = self.db.undo_history_entries([old_title["id"], brand_id])
        self.assertFalse(ok)
        self.assertIn("Undid 1 of 2 selected change(s)", msg)
        self.assertTrue(any(e["id"] == old_title["id"]
                            for e in self.db.recent_edits(10)))

    def test_undo_discontinued_flag_edit_keeps_product_in_database(self):
        self.db.record_scan(self.upc, {"title": "Milk"}, [], 1)
        self.db.update_fields(self.upc, {"discontinued": 1})
        edit = self.db.recent_edits(4)[0]
        self.assertEqual(edit["action"], "edit")
        self.assertIn("Discontinued no → yes", edit["summary"])
        ok, msg = self.db.undo_history_entry(edit["id"])
        self.assertTrue(ok, msg)
        row = self.db.get(self.upc)
        self.assertIsNotNone(row)
        self.assertEqual(row["discontinued"], 0)
        self.assertEqual(row["title"], "Milk")

    def test_undo_manually_populated_flag_edit_restores_highlight_state(self):
        self.db.record_scan(self.upc, {"title": "Unknown", "lookup_status": "not_found"}, [], 1)
        self.db.update_fields(self.upc, {"manually_populated": 1})
        edit = self.db.recent_edits(4)[0]
        self.assertEqual(edit["action"], "edit")
        self.assertIn("Manually populated no → yes", edit["summary"])
        ok, msg = self.db.undo_history_entry(edit["id"])
        self.assertTrue(ok, msg)
        row = self.db.get(self.upc)
        self.assertIsNotNone(row)
        self.assertEqual(row["manually_populated"], 0)
        self.assertEqual(row["lookup_status"], "not_found")

    def test_undo_blocks_same_field_after_newer_edit(self):
        self.db.record_scan(self.upc, {"title": "Milk"}, [], 1)
        self.db.record_scan(self.upc, {"title": "Milk"}, [], 1)
        self.db.record_scan(self.upc, {"title": "Milk"}, [], 1)
        edits = self.db.recent_edits(4)
        older, newer = edits[1], edits[0]
        ok, msg = self.db.undo_history_entry(older["id"])
        self.assertFalse(ok)
        self.assertIn("changed later", msg)
        self.assertTrue(self.db.undo_history_entry(newer["id"])[0])
        self.assertTrue(self.db.undo_history_entry(older["id"])[0])
        self.assertEqual(self.db.get(self.upc)["quantity_on_hand"], 1)

    def test_undo_is_per_user_and_lists_only_ten_recent(self):
        for _ in range(12):
            self.db.record_scan(self.upc, {"title": "Milk"}, [], 1)
        self.assertEqual(len(self.db.recent_edits()), 10)
        self.assertEqual(len(self.db.recent_edits(limit=10)), 10)
        self.db.history_user = "bob"
        self.db.history_actor_name = "Bob"
        self.assertEqual(self.db.recent_edits(4), [])
        self.db.update_fields(self.upc, {"title": "Bob Milk"})
        bob_edit = self.db.recent_edits(4)[0]
        self.db.history_user = "alice"
        ok, _msg = self.db.undo_history_entry(bob_edit["id"])
        self.assertFalse(ok)
        self.assertTrue(self.db.get(self.upc)["title"] == "Bob Milk")

    def test_synced_restore_queues_restore_op_and_restores_local_row(self):
        import cloud_agent
        import threading

        class FakeAgent:
            def __init__(self):
                self.lock = threading.RLock()
                self.calls = []
            def enqueue_scan(self, *a, **k): self.calls.append(("scan", a))
            def enqueue_edit(self, *a, **k): self.calls.append(("edit", a))
            def enqueue_delete(self, *a, **k): self.calls.append(("delete", a))
            def enqueue_restore(self, *a, **k):
                self.calls.append(("restore", a))
                return {}

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        agent = FakeAgent()
        db = cloud_agent.SyncedInventoryDB(path, agent, "dairy", "Dairy")
        try:
            db.history_user = "alice"
            db.history_actor_name = "Alice"
            db.record_scan(self.upc, {"title": "Milk"}, [], 1)
            db.delete(self.upc)
            edits = db.recent_edits(4)
            self.assertEqual(edits[0]["action"], "delete")
            ok, msg = db.undo_history_entry(edits[0]["id"])
            self.assertTrue(ok, msg)
            self.assertEqual(db.get(self.upc)["title"], "Milk")
            restores = [call for call in agent.calls if call[0] == "restore"]
            self.assertEqual(len(restores), 1)
            self.assertEqual(restores[0][1][0], "dairy")
            self.assertEqual(restores[0][1][1], self.upc)
        finally:
            db.close()
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(path + suffix)
                except FileNotFoundError:
                    pass


class TestDataQualityCore(unittest.TestCase):
    @staticmethod
    def row(**over):
        base = {"db_slug": "dairy", "db_label": "Dairy", "upc": "012000161001",
                "title": "Milk", "brand": "ACME", "vendor": "", "category": "Dairy",
                "size": "1 gal", "description": "", "srp": None, "cost": None,
                "quantity_on_hand": 3, "shelf_stock": 3, "back_stock": 0,
                "lookup_status": "found", "rev": 1, "updated_at": ""}
        base.update(over)
        return base

    def test_gs1_validation_matches_js_rules(self):
        self.assertEqual(dq.gs1_check("012000161001"), {
            "valid": True, "reason": "", "format": "UPC-A",
            "gtin14": "00012000161001", "expected": 1})
        self.assertTrue(dq.gs1_check("400123456003")["valid"])
        self.assertTrue(dq.gs1_check("036000291452")["valid"])
        bad = dq.gs1_check("012000161002")
        self.assertFalse(bad["valid"])
        self.assertIn("check digit mismatch (expected 1)", bad["reason"])
        self.assertEqual(dq.gs1_check(".1001")["reason"], "non-numeric code (PLU or text)")
        self.assertEqual(dq.gs1_check("1234")["reason"], "length must be 8-14 digits")
        self.assertEqual(dq.gs1_check("")["reason"], "empty code")
        self.assertTrue(dq.gtin_valid("012000161001"))
        self.assertFalse(dq.gtin_valid("012000161002"))

    def test_reports_duplicates_missing_and_invalid_codes(self):
        rows = [
            self.row(vendor="", cost=None, category=""),
            self.row(db_slug="chips", db_label="Chips", title="Milk duplicate",
                     vendor="ACME", cost=2, category="Dairy"),
            self.row(db_slug="baking", db_label="Baking", upc="012000161002", title="Bad code"),
            self.row(db_slug="baking", db_label="Baking", upc=".1001", title="PLU item", category=""),
        ]
        rep = dq.analyze_products(rows)
        self.assertEqual(rep["summary"]["products"], 4)
        self.assertEqual(rep["summary"]["databases"], 3)
        self.assertEqual(rep["summary"]["duplicate_groups"], 1)
        self.assertEqual(rep["summary"]["duplicate_rows"], 2)
        self.assertEqual(rep["summary"]["missing"]["vendor"], 3)
        self.assertEqual(rep["summary"]["missing"]["cost"], 3)
        self.assertEqual(rep["summary"]["missing"]["category"], 2)
        self.assertEqual(rep["summary"]["invalid_gtins"], 2)
        self.assertEqual(rep["duplicates"][0]["upc"], "012000161001")
        self.assertEqual([r["db_slug"] for r in rep["duplicates"][0]["rows"]], ["chips", "dairy"])
        self.assertFalse(rep["invalid_gtins"][0]["gs1"]["valid"])

    def test_duplicate_keeper_prefers_aisle_over_default_even_when_default_has_more_data(self):
        """Keeper default must not assume Default is correct."""
        rows = [
            self.row(db_slug="default", db_label="Default", upc="012000161001",
                     title="Rich Default", brand="Brand", vendor="Vendor", category="Dairy",
                     size="1 gal", srp=5.0, cost=2.0, quantity_on_hand=9),
            self.row(db_slug="produce", db_label="Produce", upc="012000161001",
                     title="", brand="", vendor="", category="", size="", srp=None, cost=None,
                     quantity_on_hand=0, lookup_status="not_found"),
        ]
        rep = dq.analyze_products(rows)
        self.assertEqual(rep["summary"]["duplicate_groups"], 1)
        self.assertEqual(rep["duplicates"][0]["keeper_slug"], "produce")
        # Two non-Default aisles still prefer the more complete / stocked row.
        rows2 = [
            self.row(db_slug="dairy", db_label="Dairy", upc="012000161001",
                     title="", brand="", vendor="", category="", size="", srp=None, cost=None,
                     quantity_on_hand=0, lookup_status="not_found"),
            self.row(db_slug="chips", db_label="Chips", upc="012000161001",
                     title="Milk duplicate", vendor="ACME", cost=2.0, quantity_on_hand=4),
        ]
        rep2 = dq.analyze_products(rows2)
        self.assertEqual(rep2["duplicates"][0]["keeper_slug"], "chips")

    def test_cross_aisle_preview_never_overwrites_and_uses_sources(self):
        rows = [
            self.row(vendor="", cost=None, category="", title="Milk A", srp=4.5),
            self.row(db_slug="chips", db_label="Chips", vendor="ACME", cost=2.1,
                     category="Dairy", title="Milk B", srp=9.9),
        ]
        preview = dq.build_cross_aisle_preview(rows, fields=["vendor", "cost", "category"])
        self.assertEqual(len(preview), 1)
        p = preview[0]
        self.assertEqual(p["db_slug"], "dairy")
        self.assertEqual(p["fields"], {"vendor": "ACME", "cost": 2.1, "category": "Dairy"})
        self.assertEqual(p["source"], "Chips")
        self.assertEqual([c["field"] for c in p["changes"]], ["vendor", "cost", "category"])
        self.assertNotIn("title", p["fields"])
        self.assertNotIn("srp", p["fields"])
        self.assertEqual(dq.build_cross_aisle_preview(rows, source_slug="dairy"), [])
        no_cat = dq.build_cross_aisle_preview(rows, allowed_categories=["Chips"])
        self.assertNotIn("category", no_cat[0]["fields"])

    def test_external_preview_and_recheck(self):
        rows = [
            self.row(vendor="", cost=None, category="", title=""),
            self.row(db_slug="chips", db_label="Chips", vendor="Existing"),
        ]
        lookups = {"012000161001": {
            "found": True, "source": "openfoodfacts",
            "info": {"title": "Looked Up Milk", "brand": "ACME", "vendor": "ACME",
                     "category": "Dairy", "size": "1 gal", "description": "Fresh"},
        }}
        preview = dq.build_external_preview(
            rows, lookups, fields=["vendor", "category", "title", "brand", "cost"])
        self.assertEqual(len(preview), 1)
        self.assertEqual(preview[0]["db_slug"], "dairy")
        self.assertEqual(preview[0]["fields"], {
            "vendor": "ACME", "category": "Dairy", "title": "Looked Up Milk"})
        self.assertEqual(preview[0]["source"], "openfoodfacts")
        self.assertNotIn("chips", [p["db_slug"] for p in preview])
        self.assertEqual(
            dq.build_external_preview([rows[1]], lookups, fields=["vendor"]), [])
        target = self.row(vendor="Filled Elsewhere", cost=None, category="")
        self.assertEqual(dq.recheck_proposal(target, {"vendor": "ACME", "cost": 2.5, "category": "Dairy"}),
                         {"cost": 2.5, "category": "Dairy"})
        self.assertEqual(dq.recheck_proposal(self.row(vendor="x"), {"vendor": "ACME"}), {})
        self.assertEqual(dq.recheck_proposal(self.row(), {"unknown": "x"}), {})


@unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test needs a display (use xvfb-run)")
class TestDataQualityGui(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.td = tempfile.mkdtemp()
        self.registry = DatabaseRegistry(base_dir=Path(self.td) / "databases")
        d = self.registry.open("Dairy")
        try:
            d.record_scan("012000161001", {"lookup_status": "found", "title": "Milk A", "brand": "ACME",
                                           "vendor": "", "category": "", "srp": 4.5}, ["seed"], 3)
            d.update_fields("012000161001", {"vendor": "", "cost": None, "category": ""}, history=False)
            d.record_scan("012000161002", {"lookup_status": "found", "title": "Bad code", "brand": "BAD",
                                           "vendor": "", "category": "", "cost": None}, ["seed"], 1)
        finally:
            d.close()
        c = self.registry.open("Chips")
        try:
            c.record_scan("012000161001", {"lookup_status": "found", "title": "Milk B", "brand": "ACME",
                                           "vendor": "ACME", "cost": 2.1, "category": "Milk", "srp": 9.9}, ["seed"], 2)
        finally:
            c.close()
        t = self.registry.open("New Aisle")
        try:
            t.record_scan("5449000000996", {"lookup_status": "found", "title": "Other"}, ["seed"], 1)
        finally:
            t.close()
        self.root = tk.Tk()
        self.app = ScannerApp(self.root, registry=self.registry, label="Dairy")
        self.root.update()

    def tearDown(self):
        try:
            dlg = getattr(self.app, "_data_quality_dialog", None)
            if dlg is not None and dlg.winfo_exists():
                dlg.destroy()
            self.root.destroy()
        except Exception:
            pass
        shutil.rmtree(self.td, ignore_errors=True)

    def test_data_quality_button_fits_and_reports(self):
        self.assertTrue(hasattr(self.app, "data_quality_btn"))
        self.assertIn("Data quality", self.app.data_quality_btn.cget("text"))
        self.root.update_idletasks()
        row = self.app.audit_row
        self.assertLessEqual(self.app.data_quality_btn.winfo_x() + self.app.data_quality_btn.winfo_width(),
                             row.winfo_width() + 2)
        dlg = self.app._show_data_quality()
        self.root.update()
        self.assertTrue(dlg.winfo_exists())
        self.assertIn("duplicate UPC group", dlg.summary_label.cget("text"))
        self.assertEqual(len(dlg.dup_tree.get_children()), 2)
        self.assertGreaterEqual(len(dlg.gs1_tree.get_children()), 1)
        self.assertGreaterEqual(len(dlg.missing_tree.get_children()), 2)

    def test_duplicate_keeper_preview_and_non_overwriting_enrichment(self):
        self.registry.open("Chips").close()
        dlg = self.app._show_data_quality()
        self.root.update()
        chips_entry = next(e for e in dlg._dup_rows
                           if e["row"]["upc"] == "012000161001" and e["row"]["db_slug"] == "chips")
        dlg.dup_tree.selection_set(chips_entry["iid"])
        dlg.set_selected_keeper()
        self.assertEqual(dlg.keepers["012000161001"], "chips")
        dairy_entry = next(e for e in dlg._dup_rows
                           if e["row"]["upc"] == "012000161001" and e["row"]["db_slug"] == "dairy")
        dlg.dup_tree.selection_set(dairy_entry["iid"])
        preview = dlg.fill_from_keeper()
        self.root.update()
        self.assertIsNotNone(preview)
        proposals = preview.proposals
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0]["db_slug"], "dairy")
        self.assertEqual(proposals[0]["fields"], {"vendor": "ACME", "cost": 2.1, "category": "Milk"})
        rotated = preview.apply_selected()
        self.root.update()
        self.assertEqual(rotated["applied_rows"], 1)
        self.assertEqual(rotated["applied_fields"], 3)
        d = self.registry.open("Dairy")
        try:
            row = d.get("012000161001")
            self.assertEqual((row["vendor"], row["cost"], row["category"], row["title"], row["srp"]),
                             ("ACME", 2.1, "Milk", "Milk A", 4.5))
            # Existing fields are never overwritten; only empty fields are filled.
            before_title = row["title"]
            res = self.app.apply_data_quality_proposals([{
                "db_slug": "dairy", "upc": "012000161001",
                "fields": {"title": "SHOULD NOT APPLY", "brand": "SHOULD NOT",
                           "description": "Filled size only", "gpc_category": "IGNORED"},
            }], allowed_categories=["Milk"])
            self.assertEqual(res["applied_rows"], 1)
            self.assertEqual(res["applied_fields"], 1)
            row = d.get("012000161001")
            self.assertEqual(row["title"], before_title)
            self.assertEqual(row["description"], "Filled size only")
        finally:
            d.close()

    def test_duplicate_removal_requires_explicit_confirmation(self):
        dlg = self.app._show_data_quality()
        self.root.update()
        entry = next(e for e in dlg._dup_rows
                     if e["row"]["upc"] == "012000161001" and e["row"]["db_slug"] == "chips")
        with mock.patch("data_quality_ui.messagebox.askyesno", return_value=False):
            res = dlg.remove_duplicate(entry=entry, confirm=True)
        self.assertIsNone(res)
        c = self.registry.open("Chips")
        try:
            self.assertIsNotNone(c.get("012000161001"))
        finally:
            c.close()
        # New aisle move action works on a non-current duplicate row.
        moved = dlg.move_duplicate_to("New Aisle", entry=entry)
        self.assertTrue(moved and moved["ok"])
        c = self.registry.open("Chips")
        try:
            self.assertIsNone(c.get("012000161001"))
        finally:
            c.close()
        t = self.registry.open("New Aisle")
        try:
            self.assertIsNotNone(t.get("012000161001"))
            self.assertEqual(t.get("5449000000996")["title"], "Other")
        finally:
            t.close()

    def test_all_databases_view_blocks_data_quality(self):
        self.app._all_databases_mode = True
        logs = []
        self.app._log = logs.append
        self.assertIsNone(self.app._show_data_quality())
        self.assertIn("read-only", logs[-1].lower())


class FakeWorkflowClient:
    """In-memory stand-in for WorkflowClient used by desktop GUI tests."""
    def __init__(self, identity=None):
        self.identity = identity
        self.signed_in = bool(identity)
        self.offline = False
        self.last_error = ""
        self.base_url = "https://example.test"
        self.calls = []
        self._next = 100
        self.inbox_data = {"unread_count": 1, "notifications": [
            {"id": 1, "kind": "task_assigned", "title": "Task assigned: Count dairy", "body": "Please count",
             "task_id": 10, "created_at": "2026-12-20T10:00:00.000Z", "actor_name": "Manager One",
             "db_slug": "dairy", "upc": ""},
        ], "activity": []}
        self.tasks = [{
            "id": 10, "title": "Count dairy", "description": "Shelf + back", "task_type": "counts",
            "status": "open", "priority": "high", "assignee_user_id": 3, "assignee_username": "staff1",
            "assignee_name": "Staff One", "db_slug": "dairy", "upc": "", "due_date": "2026-12-22",
            "created_by_id": 2, "created_by": "mgr1", "created_by_name": "Manager One",
            "claimed_at": "", "claimed_by": "", "completed_at": "", "completed_by": "",
            "created_at": "2026-12-20T09:00:00.000Z", "updated_at": "2026-12-20T09:00:00.000Z", "rev": 1,
        }]
        self.notes = {10: [{"id": 5, "task_id": 10, "body": "Note @mgr1", "author_id": 3,
                            "author_username": "staff1", "author_name": "Staff One",
                            "mentions": [{"username": "mgr1"}], "created_at": "2026-12-20T09:30:00.000Z"}]}
        self.users_data = {"users": [
            {"id": 1, "username": "admin1", "display_name": "Admin One", "role": "admin", "active": True,
             "email": "a@example.test", "notify_email": True, "aisles_restricted": False, "aisles": []},
            {"id": 3, "username": "staff1", "display_name": "Staff One", "role": "staff", "active": True,
             "email": "s@example.test", "notify_email": True, "aisles_restricted": True,
             "aisles": [{"db_slug": "dairy", "access": "write"}]},
        ], "databases": [{"slug": "dairy", "label": "Dairy"}, {"slug": "chips", "label": "Chips"}]}

    def login(self, username, password):
        self.calls.append(("login", username))
        if password != "workflow123":
            from workflow_client import WorkflowError
            raise WorkflowError("Invalid username or password.", 401)
        role = "admin" if username == "admin1" else "manager"
        self.identity = {
            "user": {"id": 1 if role == "admin" else 2, "username": username, "display_name": username,
                     "role": role, "must_change_password": False},
            "permissions": {"canManageTasks": True, "canManageUsers": role == "admin",
                            "canWriteInventory": True, "canWriteSpoilage": True},
            "aisles_restricted": role == "manager",
            "aisles": [{"slug": "dairy", "label": "Dairy", "access": "write"}] if role == "manager" else [
                {"slug": "dairy", "label": "Dairy", "access": "manage"},
                {"slug": "chips", "label": "Chips", "access": "manage"}],
        }
        self.signed_in = True
        return self.identity

    def logout(self):
        self.calls.append(("logout",))
        self.identity = None
        self.signed_in = False

    def directory(self):
        return [{"id": 1, "username": "admin1", "display_name": "Admin One", "role": "admin"},
                {"id": 2, "username": "mgr1", "display_name": "Manager One", "role": "manager"},
                {"id": 3, "username": "staff1", "display_name": "Staff One", "role": "staff"}]

    def inbox(self, limit=100, unread_only=False):
        return self.inbox_data

    def mark_read(self, ids):
        self.calls.append(("mark_read", list(ids)))
        return {"ok": True}

    def mark_all_read(self):
        self.calls.append(("mark_all_read",))
        self.inbox_data["unread_count"] = 0
        return {"ok": True}

    def activity(self, limit=100):
        return [{"id": 1, "at": "2026-12-20T10:00:00.000Z", "actor": "Manager One", "action": "task-create",
                 "db_slug": "dairy", "target": "10", "detail": "created task"}]

    def access_log(self, limit=300, kind="all", query=""):
        self.calls.append(("access_log", kind, query))
        entries = [
            {"source": "access", "id": "access:2", "at": "2026-12-21T05:00:00.000Z", "actor": "Admin One",
             "username": "admin1", "actor_role": "admin", "action": "page-load", "page": "Barcode Inventory",
             "path": "/inventory/", "device": "desk", "client_ip": "203.0.113.1", "user_agent": "TestBrowser/1.0"},
            {"source": "changes", "id": "change:1", "at": "2026-12-21T04:59:00.000Z", "actor": "Manager One",
             "actor_role": "manager", "action": "task-create", "db_slug": "dairy", "target": "10",
             "detail": "created task", "device": "browser"},
        ]
        if kind and kind != "all":
            entries = [e for e in entries if e["source"] == kind]
        if query:
            q = query.lower()
            entries = [e for e in entries if q in " ".join(str(v) for v in e.values()).lower()]
        return {"entries": entries, "counts": {
            "access": sum(1 for e in entries if e["source"] == "access"),
            "changes": sum(1 for e in entries if e["source"] == "changes"),
        }}

    def list_tasks(self, status="active", task_type="", db_slug="", assignee="", include_done=False):
        self.calls.append(("list_tasks", status, task_type, db_slug, assignee))
        return {"tasks": [dict(t) for t in self.tasks]}

    def get_task(self, task_id):
        return next((dict(t) for t in self.tasks if t["id"] == int(task_id)), None)

    def create_task(self, payload):
        self._next += 1
        t = {"id": self._next, "title": payload.get("title") or "", "description": payload.get("description") or "",
             "task_type": payload.get("task_type") or "custom", "status": payload.get("status") or "open",
             "priority": payload.get("priority") or "normal", "assignee_user_id": int(payload.get("assignee_user_id") or 0),
             "assignee_username": "", "assignee_name": "", "db_slug": payload.get("db_slug") or "",
             "upc": payload.get("upc") or "", "due_date": payload.get("due_date") or "", "created_by_id": 2,
             "created_by": "mgr1", "created_by_name": "Manager One", "created_at": "2026-12-20T11:00:00.000Z",
             "updated_at": "2026-12-20T11:00:00.000Z", "rev": 1, "completed_at": "", "completed_by": ""}
        self.tasks.append(t)
        self.calls.append(("create_task", t["title"]))
        return t

    def update_task(self, task_id, payload):
        t = next((x for x in self.tasks if x["id"] == int(task_id)), None)
        if t:
            t.update({k: v for k, v in payload.items() if k != "base_rev"})
            t["rev"] = int(t.get("rev") or 0) + 1
            if payload.get("status") == "done":
                t["completed_by"] = "Staff One"
            self.calls.append(("update_task", task_id, payload))
            return t
        return None

    def claim_task(self, task_id):
        return self.update_task(task_id, {"action": "claim", "status": "in_progress"})

    def unclaim_task(self, task_id):
        return self.update_task(task_id, {"action": "unclaim", "status": "open"})

    def delete_task(self, task_id):
        self.tasks = [t for t in self.tasks if t["id"] != int(task_id)]
        self.calls.append(("delete_task", task_id))
        return {"ok": True}

    def task_notes(self, task_id):
        return list(self.notes.get(int(task_id), []))

    def add_note(self, body, task_id=0, db_slug="", upc=""):
        self._next += 1
        n = {"id": self._next, "task_id": int(task_id), "body": body, "author_id": 2,
             "author_username": "mgr1", "author_name": "Manager One", "mentions": [], "created_at": "2026-12-20T11:10:00.000Z"}
        self.notes.setdefault(int(task_id), []).append(n)
        self.calls.append(("add_note", body))
        return {"note": n, "mentions": []}

    def delete_note(self, note_id):
        for lst in self.notes.values():
            lst[:] = [n for n in lst if n["id"] != int(note_id)]
        return {"ok": True}

    def list_users(self):
        return self.users_data

    def update_user(self, user_id, payload):
        u = next((x for x in self.users_data["users"] if x["id"] == int(user_id)), None)
        if u:
            u.update({k: v for k, v in payload.items() if k != "aisles"})
            u["aisles"] = payload.get("aisles") or []
            self.calls.append(("update_user", user_id, payload))
        return u

    def create_user(self, payload):
        self._next += 1
        u = {"id": self._next, "username": payload.get("username"), "display_name": payload.get("display_name") or "",
             "role": payload.get("role") or "staff", "active": True, "email": payload.get("email") or "",
             "notify_email": payload.get("notify_email", True), "aisles_restricted": bool(payload.get("aisles_restricted")),
             "aisles": payload.get("aisles") or []}
        self.users_data["users"].append(u)
        return u


def workflow_identity(role="manager", aisles=None, restricted=True):
    perms = {
        "canManageTasks": role in ("admin", "manager"),
        "canManageUsers": role == "admin",
        "canWriteInventory": role in ("admin", "manager", "staff"),
        "canWriteSpoilage": role in ("admin", "manager", "staff"),
        "canDeleteInventory": role in ("admin", "manager"),
        "canDeleteSpoilage": role in ("admin", "manager"),
        "canEditProductMetadata": role in ("admin", "manager"),
        "canAddCategory": role == "admin",
        "canManageDatabases": role == "admin",
        "canSyncWrite": role == "admin",
    }
    return {
        "user": {"id": 2, "username": f"{role}1", "display_name": f"{role.title()} One", "role": role},
        "permissions": perms, "aisles_restricted": restricted,
        "aisles": aisles if aisles is not None else [{"slug": "dairy", "label": "Dairy", "access": "write"}],
    }


class TestWorkflowClientRules(unittest.TestCase):
    def test_access_for_label_and_slug_options(self):
        import workflow_client as wf
        ident = workflow_identity("staff", [{"slug": "dairy", "label": "Dairy", "access": "manage"},
                                           {"slug": "chips", "label": "Chips", "access": "read"}], True)
        self.assertEqual(wf.access_for_label(ident, "Dairy"), "write")
        self.assertEqual(wf.access_for_label(ident, "Chips"), "read")
        self.assertEqual(wf.access_for_label(ident, "Frozen"), "none")
        self.assertEqual(wf.access_for_slug(ident, "dairy"), "write")
        ro = workflow_identity("readonly", [{"slug": "dairy", "label": "Dairy", "access": "manage"}], True)
        self.assertEqual(wf.access_for_slug(ro, "dairy"), "read")
        admin = workflow_identity("admin", [], False)
        self.assertEqual(wf.access_for_label(admin, "Anything"), "manage")
        legacy = workflow_identity("staff", [], False)
        self.assertEqual(wf.access_for_label(legacy, "Anything"), "write")
        self.assertEqual(wf.load_workflow_base_url("/nonexistent").rstrip("/"), "https://store.example.invalid")

    def test_session_state_roundtrip_and_password_not_saved(self):
        import workflow_client as wf
        td = tempfile.mkdtemp()
        try:
            path = Path(td) / "workflow-session.json"
            client = wf.WorkflowClient(base_url="https://example.test", state_path=path)
            client.identity = workflow_identity("manager", [{"slug": "dairy", "label": "Dairy", "access": "write"}], True)
            client.signed_in = True
            client._save_state()
            raw = path.read_text()
            self.assertNotIn("workflow123", raw)
            self.assertNotIn("password", raw.lower())
            self.assertEqual(oct(path.stat().st_mode)[-3:], "600")
            other = wf.WorkflowClient(base_url="https://example.test", state_path=path)
            other._load_state()
            self.assertEqual(wf.username_from_identity(other.identity), "manager1")
            self.assertTrue(other.identity["aisles_restricted"])
        finally:
            shutil.rmtree(td, ignore_errors=True)


class TestWorkflowGui(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.root = tk.Tk()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass

    def test_login_flow_opens_tabs_inbox_tasks_notes_and_activity(self):
        import workflow_ui
        client = FakeWorkflowClient(identity=None)
        seen = []
        win = workflow_ui.WorkflowWindow(self.root, client=client, on_identity=seen.append, app_name="Test")
        self.root.update()
        self.assertEqual(str(win.main_container.winfo_manager()), "")
        self.assertTrue(win.login_container.winfo_manager())
        win.login_user_var.set("mgr1")
        win.login_pass_var.set("workflow123")
        # Find and invoke the Sign in button.
        def buttons(w):
            out = []
            for child in w.winfo_children():
                if child.winfo_class() in ("TButton", "Button"):
                    out.append(child)
                out.extend(buttons(child))
            return out
        sign_in = next(b for b in buttons(win.login_panel) if "Sign in" in str(b.cget("text")))
        sign_in.invoke()
        self.root.update()
        self.assertTrue(win.main_container.winfo_manager())
        self.assertEqual(seen[-1]["user"]["username"], "mgr1")
        self.assertIn("mgr1", win.user_var.get())
        self.assertEqual(len(win.tasks_tree.get_children()), 1)
        self.assertEqual(len(win.inbox_tree.get_children()), 1)
        self.assertFalse(win.inbox_show_read_var.get())
        win.inbox_show_read_var.set(True); win.load_inbox()
        self.assertTrue(win.inbox_show_read_var.get())
        win.inbox_show_read_var.set(False); win.load_inbox()
        self.assertEqual(len(win.activity_tree.get_children()), 1)
        # Users and Access log tabs hidden for manager (admin-only).
        self.assertNotIn(str(win._users_tab_frame), [str(t) for t in win.notebook.tabs()])
        self.assertNotIn(str(win._access_tab_frame), [str(t) for t in win.notebook.tabs()])
        # Select task, load notes, post a note.
        win.tasks_tree.selection_set("10")
        win._on_task_select()
        self.root.update()
        self.assertEqual(len(win.notes_tree.get_children()), 1)
        self.assertIn("Shelf + back", win.task_detail_var.get())
        win.note_text.insert("1.0", "Checking now @admin1")
        win._post_note()
        self.root.update()
        self.assertTrue(any(c[0] == "add_note" and "Checking now" in c[1] for c in client.calls))
        self.assertEqual(len(win.notes_tree.get_children()), 2)
        # Inbox mark all read + open inbox task switches to Tasks.
        win._mark_all_read()
        self.assertEqual(client.inbox_data["unread_count"], 0)
        win.inbox_tree.selection_set("n1")
        win._open_inbox_task()
        self.root.update()
        self.assertTrue(win.current_task and win.current_task["id"] == 10)
        # Status update through the task detail combo -> Finished tasks remain viewable.
        win.task_detail_status_combo.set("Finished")
        win._apply_task_status()
        self.assertIn("Finished tasks", win.status_var.get())
        self.assertIn("Finished tasks", win.task_status_combo.cget("values"))
        win.task_status_var.set("Finished tasks")
        win.load_tasks()
        self.assertEqual(len(win.tasks_tree.get_children()), 1)
        win._toggle_finished_tasks()
        self.assertEqual(win.task_status_var.get(), "Active tasks (not finished)")
        win.destroy()

    def test_new_task_editor_and_admin_users_editor(self):
        import workflow_ui
        client = FakeWorkflowClient(identity=workflow_identity("admin", [
            {"slug": "dairy", "label": "Dairy", "access": "manage"},
            {"slug": "chips", "label": "Chips", "access": "manage"}], False))
        win = workflow_ui.WorkflowWindow(self.root, client=client, app_name="Test")
        self.root.update()
        self.assertIn(str(win._users_tab_frame), [str(t) for t in win.notebook.tabs()])
        self.assertIn(str(win._access_tab_frame), [str(t) for t in win.notebook.tabs()])
        self.assertEqual(len(win.users_tree.get_children()), 2)
        self.assertEqual(len(win.access_tree.get_children()), 2)
        self.assertIn("1 site access", win.access_status_var.get())
        self.assertIn("1 changes", win.access_status_var.get())
        win.access_kind_var.set("Site access only")
        win.access_search_var.set("admin")
        win.load_access_log()
        self.assertEqual(len(win.access_tree.get_children()), 1)
        self.assertTrue(any(c[0] == "access_log" and c[2] == "admin" for c in client.calls))
        # Task editor creates a task.
        editor = workflow_ui.TaskEditor(win, client, client.directory(), win.identity["aisles"], on_done=lambda _t: win.refresh_all())
        self.root.update()
        editor.vars["title"].insert(0, "New task from desktop")
        editor.vars["task_type"].set("Receiving")
        editor.vars["priority"].set("Urgent")
        editor.save()
        self.root.update()
        self.assertTrue(any(c[0] == "create_task" and c[1] == "New task from desktop" for c in client.calls))
        # User editor updates role/email and per-aisle assignments.
        staff = next(u for u in client.users_data["users"] if u["username"] == "staff1")
        ue = workflow_ui.UserEditor(win, client, client.users_data["databases"], user=staff, on_done=lambda _u: win.load_users())
        self.root.update()
        ue.vars["email"].delete(0, "end")
        ue.vars["email"].insert(0, "changed@example.test")
        ue.assign_tree.selection_set("dairy")
        ue.access_var.set("read")
        ue._apply_access()
        ue.restricted_var.set(True)
        self.assertTrue(ue.permission_value("canWriteSpoilage"))
        self.assertFalse(ue.permission_value("canEditProductMetadata"))
        ue.set_permission("canEditProductMetadata", True)
        self.assertTrue(ue.permission_value("canEditProductMetadata"))
        ue._on_role_changed()
        self.assertFalse(ue.permission_value("canEditProductMetadata"))
        ue.save()
        self.root.update()
        call = next(c for c in client.calls if c[0] == "update_user" and c[1] == 3)
        self.assertEqual(call[2]["email"], "changed@example.test")
        self.assertEqual(call[2]["aisles"], [{"db_slug": "dairy", "access": "read"}])
        self.assertIn("permissions", call[2])
        self.assertFalse(call[2]["permissions"]["canEditProductMetadata"])
        self.assertTrue(call[2]["permissions"]["canRemoveStock"])
        win.destroy()


class TestWorkflowWindowSessionRestore(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.root = tk.Tk()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass

    def test_cached_session_refreshes_signed_in_and_avoids_signin_required_banner(self):
        import workflow_ui
        ident = workflow_identity("admin", [], False)
        class CachedClient(FakeWorkflowClient):
            def __init__(self):
                super().__init__(identity=ident)
                self.signed_in = False
                self.restored = False
            def restore(self):
                self.restored = True
                self.signed_in = True
                self.last_error = ""
                return self.identity
        client = CachedClient()
        seen = []
        win = workflow_ui.WorkflowWindow(self.root, client=client, on_identity=seen.append, app_name="Test")
        self.root.update()
        self.assertTrue(client.restored)
        self.assertTrue(client.signed_in)
        self.assertTrue(win.main_container.winfo_manager())
        self.assertFalse(win.login_container.winfo_manager())
        self.assertNotIn("sign in required", win.user_var.get())
        self.assertEqual(win.status_var.get(), "Connected")
        self.assertEqual(seen[-1]["user"]["username"], "admin1")
        win.destroy()


class TestScannerWorkflowPermissions(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.td = tempfile.mkdtemp()
        self.registry = DatabaseRegistry(base_dir=Path(self.td) / "databases")
        for label, upc, title in [("Dairy", "012000161001", "Milk"), ("Chips", "036000291452", "Chips"),
                                  ("Frozen", "400123456003", "Peas")]:
            d = self.registry.open(label)
            try:
                d.record_scan(upc, {"lookup_status": "found", "title": title}, ["seed"], 2)
            finally:
                d.close()
        self.root = tk.Tk()
        self.app = ScannerApp(self.root, registry=self.registry, label="Dairy")
        self.root.update()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass
        shutil.rmtree(self.td, ignore_errors=True)

    def test_restricted_identity_filters_database_choices_and_blocks_read_aisle_edits(self):
        self.app.workflow_identity = workflow_identity("staff", [
            {"slug": "dairy", "label": "Dairy", "access": "write"},
            {"slug": "chips", "label": "Chips", "access": "read"},
        ], True)
        self.app._apply_workflow_permissions()
        self.root.update()
        choices = list(self.app.db_combo.cget("values"))
        self.assertIn("All databases", choices)
        self.assertIn("Dairy", choices)
        self.assertIn("Chips", choices)
        self.assertNotIn("Frozen", choices)
        logs = []
        self.app._log = logs.append
        # Switch to read-only Chips: scanning/editing is blocked and controls disabled.
        self.app._switch_db("Chips")
        self.root.update()
        self.assertEqual(self.app._workflow_access_label("Chips"), "read")
        self.assertEqual(str(self.app.scan_entry.cget("state")), "disabled")
        self.app.process_scan("036000291452")
        self.assertTrue(any("read-only access" in m for m in logs))
        self.app.requested_code_edit = True
        self.assertFalse(self.app._workflow_write_ok("scan products"))
        # All databases view only includes accessible aisles.
        self.app._switch_db("Dairy")
        self.app._all_databases_mode = True
        rows = self.app._collect_all_database_rows()
        self.assertEqual({r["_db_label"] for r in rows}, {"Dairy", "Chips"})
        # Readonly role has no write access anywhere and hides write buttons.
        self.app._all_databases_mode = False
        self.app.workflow_identity = workflow_identity("readonly", [
            {"slug": "dairy", "label": "Dairy", "access": "manage"}], True)
        self.app._apply_workflow_permissions()
        self.root.update()
        self.assertFalse(self.app._workflow_write_ok("edit"))
        self.assertFalse(self.app.process_scan("012000161001"))
        self.assertTrue(self.app._workflow_perm("canAuditCatalog"))

    def test_quick_add_requires_database_selection_and_lands_on_chosen_aisle(self):
        import tkinter as tk
        # Helper adds placeholder qty 0 to chosen DB (switching DB) and queues lookup.
        ok, res = self.app.quick_add_product_to_label("999000269901", "Frozen")
        self.assertTrue(ok, res)
        self.assertEqual(self.app.label, "Frozen")
        row = self.app.db.get("999000269901")
        self.assertIsNotNone(row)
        self.assertEqual(int(row["quantity_on_hand"]), 0)
        self.assertEqual(row["lookup_status"], "not_found")
        self.assertIn("999000269901", self.app._pending_jobs.get(self.app._current_slug(), {}))
        self.assertIn("quick", self.app.log_text.get("1.0", "end").lower())
        # Dialog starts with placeholder and Add disabled until a DB is selected.
        win = self.app.open_quick_add_for_upc("999000269902")
        self.assertIsNotNone(win)
        self.root.update()
        combo = None
        add_btn = None
        def walk(w):
            nonlocal combo, add_btn
            for c in w.winfo_children():
                if c.winfo_class() == "TCombobox":
                    combo = c
                if isinstance(c, tk.Button) and c.cget("text") == "Add product":
                    add_btn = c
                walk(c)
        walk(win)
        self.assertIsNotNone(combo)
        self.assertIsNotNone(add_btn)
        self.assertEqual(combo.current(), 0)
        self.assertEqual(str(add_btn.cget("state")), "disabled")
        combo.current(1)
        combo.event_generate("<<ComboboxSelected>>")
        self.root.update()
        self.assertEqual(str(add_btn.cget("state")), "normal")
        win.destroy()

    def test_workflow_button_fits_header_and_opens_dialog(self):
        self.assertTrue(hasattr(self.app, "workflow_btn"))
        self.app.workflow_window = None
        self.app._open_workflow_ui()
        self.root.update()
        self.assertIsNotNone(self.app.workflow_window)
        self.assertTrue(self.app.workflow_window.winfo_exists())
        self.app.workflow_window.destroy()



class TestDetailPopoverPaste(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.root = tk.Tk()
        self.root.withdraw()
        self.row = {"upc": "729943853626", "title": "HELLO WORLD",
                    "brand": "", "vendor": "", "category": "", "size": "",
                    "gpc_category": "", "image_url": "", "srp": None, "cost": None,
                    "shelf_stock": 0, "back_stock": 0, "quantity_on_hand": 0,
                    "description": "hello world", "allergens": "", "ingredients": "",
                    "nutriments": "{}", "discontinued": 0, "manually_populated": 0,
                    "lookup_status": "found", "lookup_sources": "",
                    "created_at": "", "updated_at": ""}
        self.dlg = DetailPopover(self.root, self.row, on_save=lambda *a, **k: (True, self.row))
        self.root.update()

    def tearDown(self):
        try:
            self.dlg.destroy()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def _entry_for(self, key):
        import tkinter as tk
        target = str(self.dlg.vars[key])
        def walk(w):
            for child in w.winfo_children():
                if isinstance(child, tk.Entry) and str(child.cget("textvariable")) == target:
                    return child
                found = walk(child)
                if found is not None:
                    return found
            return None
        return walk(self.dlg)

    def test_paste_replaces_selected_entry_and_text(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("PASTED")
        self.root.update()
        entry = self._entry_for("title")
        self.assertIsNotNone(entry)
        entry.select_range(2, 7)
        entry.icursor(7)
        entry.event_generate("<<Paste>>")
        self.root.update()
        self.assertEqual(self.dlg.vars["title"].get(), "HEPASTEDORLD")
        # Paste with no selection still inserts at the cursor.
        entry.selection_clear()
        entry.icursor("end")
        entry.event_generate("<<Paste>>")
        self.root.update()
        self.assertEqual(self.dlg.vars["title"].get(), "HEPASTEDORLD" + "PASTED")
        # Multi-line Text widgets also replace the selected range.
        desc = self.dlg.text_widgets["description"]
        self.assertEqual(desc.get("1.0", "end-1c"), "hello world")
        desc.tag_add("sel", "1.3", "1.8")
        desc.mark_set("insert", "1.8")
        desc.event_generate("<<Paste>>")
        self.root.update()
        self.assertEqual(desc.get("1.0", "end-1c"), "helPASTEDrld")

    def test_details_form_omits_legacy_long_fields_and_uses_image_label(self):
        for removed in ("allergens", "ingredients", "nutriments"):
            self.assertNotIn(removed, self.dlg.vars)
            self.assertNotIn(removed, self.dlg.text_widgets)
        fields, err = self.dlg._collect_fields()
        self.assertEqual(err, "")
        for removed in ("allergens", "ingredients", "nutriments"):
            self.assertNotIn(removed, fields)
        row = dict(self.row, image_url="https://images.example.invalid/x.png")
        dlg = DetailPopover(self.root, row, on_save=lambda *a, **k: (True, row))
        self.root.update()
        try:
            self.assertEqual(dlg.image_btn.cget("text"), "Image")
        finally:
            dlg.destroy()


class TestDetailPopoverEnterSave(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.root = tk.Tk()
        self.root.geometry("700x820")
        self.row = {"upc": "729943853626", "title": "HELLO WORLD",
                    "brand": "", "vendor": "", "category": "", "size": "",
                    "gpc_category": "", "image_url": "", "srp": None, "cost": None,
                    "shelf_stock": 0, "back_stock": 0, "quantity_on_hand": 0,
                    "description": "hello world", "allergens": "", "ingredients": "",
                    "nutriments": "{}", "discontinued": 0, "manually_populated": 0,
                    "lookup_status": "found", "lookup_sources": "",
                    "created_at": "", "updated_at": ""}

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass

    def _make(self, saved):
        def on_save(upc, fields, base_fields=None):
            saved.append((upc, fields, base_fields))
            merged = dict(self.row)
            merged.update(fields)
            return True, merged
        dlg = DetailPopover(self.root, self.row, on_save=on_save)
        self.root.update()
        return dlg

    def _entry_for(self, dlg, key):
        import tkinter as tk
        target = str(dlg.vars[key])
        def walk(w):
            for child in w.winfo_children():
                if isinstance(child, tk.Entry) and str(child.cget("textvariable")) == target:
                    return child
                found = walk(child)
                if found is not None:
                    return found
            return None
        return walk(dlg)

    def test_enter_and_keypad_enter_save_and_close(self):
        saved = []
        dlg = self._make(saved)
        entry = self._entry_for(dlg, "title")
        dlg.vars["title"].set("NEW TITLE")
        entry.focus_force(); self.root.update()
        entry.event_generate("<Return>")
        self.root.update()
        self.assertEqual(saved[0][1], {"title": "NEW TITLE"})
        self.assertFalse(dlg.winfo_exists(), "Enter should save and close")
        # Numpad Enter too.
        saved2 = []
        dlg2 = self._make(saved2)
        e2 = self._entry_for(dlg2, "brand")
        dlg2.vars["brand"].set("NEW BRAND")
        e2.focus_force(); self.root.update()
        e2.event_generate("<KP_Enter>")
        self.root.update()
        self.assertEqual(saved2[0][1], {"brand": "NEW BRAND"})
        self.assertFalse(dlg2.winfo_exists(), "KP_Enter should save and close")

    def test_multiline_enter_adds_newline_and_ctrl_enter_saves(self):
        saved = []
        dlg = self._make(saved)
        desc = dlg.text_widgets["description"]
        desc.focus_force(); self.root.update()
        desc.mark_set("insert", "end-1c")
        desc.event_generate("<Return>")
        self.root.update()
        self.assertTrue(dlg.winfo_exists(), "plain Enter in multiline Text stays open")
        self.assertIn("\n", desc.get("1.0", "end-1c"))
        desc.insert("end-1c", "changed")
        desc.event_generate("<Control-Return>")
        self.root.update()
        self.assertFalse(dlg.winfo_exists(), "Ctrl+Enter saves and closes from Text")
        self.assertIn("description", saved[0][1])
        self.assertIn("changed", saved[0][1]["description"])


class TestNotFoundHighlight(unittest.TestCase):
    """Desktop table highlight matches the web `.level-notfound` rule."""

    def test_not_found_rows_highlight(self):
        self.assertTrue(needs_lookup_highlight({"lookup_status": "not_found"}))
        self.assertTrue(needs_lookup_highlight({"lookup_status": ""}))
        self.assertTrue(needs_lookup_highlight({}))

    def test_found_rows_do_not_highlight(self):
        self.assertFalse(needs_lookup_highlight({"lookup_status": "found"}))
        self.assertFalse(needs_lookup_highlight({"lookup_status": "FOUND"}))

    def test_manual_populate_unhighlights(self):
        self.assertFalse(needs_lookup_highlight(
            {"lookup_status": "not_found", "manually_populated": 1}))
        self.assertFalse(needs_lookup_highlight(
            {"lookup_status": "not_found", "manually_populated": "1"}))
        self.assertFalse(needs_lookup_highlight(
            {"lookup_status": "", "manually_populated": True}))
        # Unchecked / missing flag keeps the highlight.
        self.assertTrue(needs_lookup_highlight(
            {"lookup_status": "not_found", "manually_populated": 0}))
        self.assertTrue(needs_lookup_highlight(
            {"lookup_status": "not_found", "manually_populated": "0"}))


class TestManualPopulatedGui(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.td = tempfile.mkdtemp()
        self.registry = DatabaseRegistry(base_dir=Path(self.td) / "databases")
        d = self.registry.open("Dairy")
        try:
            d.record_scan("012000161001", {"lookup_status": "not_found", "title": "Mystery Item"}, [], 1)
            d.update_fields("012000161001", {"manually_populated": 1}, history=False)
            d.record_scan("012000161002", {"lookup_status": "found", "title": "Identified Item"}, ["seed"], 2)
        finally:
            d.close()
        self.root = tk.Tk()
        self.app = ScannerApp(self.root, registry=self.registry, label="Dairy")
        self.root.update()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass
        shutil.rmtree(self.td, ignore_errors=True)

    def test_main_table_omits_lookup_column_and_details_show_manual(self):
        self.app.refresh_list()
        self.root.update()
        item = self.app.tree.item("012000161001")
        self.assertEqual(len(item["values"]), 9)
        self.assertEqual(item["values"][8], "Dairy")
        headings = [str(self.app.tree.heading(c)["text"]) for c in self.app.tree["columns"]]
        self.assertNotIn("Lookup", headings)
        self.assertEqual(headings, ["UPC/EAN", "Product", "Brand", "Category",
                                    "Size", "SRP", "Cost", "Qty", "Database"])
        row = self.app.db.get("012000161001")
        dlg = DetailPopover(self.root, row,
                            on_save=lambda upc, fields, base_fields=None: (True, row))
        self.root.update()
        self.assertTrue(dlg.manually_populated_var.get())
        self.assertIn("Manually populated", dlg.manually_populated_check.cget("text"))
        self.assertIn("Manually populated", dlg.badge_label.cget("text"))
        fields, err = dlg._collect_fields()
        self.assertEqual(err, "")
        self.assertEqual(fields["manually_populated"], 1)
        dlg.manually_populated_var.set(False)
        fields, err = dlg._collect_fields()
        self.assertEqual(fields["manually_populated"], 0)
        dlg.destroy()
        # Unchecking still leaves the table clean (no Lookup column).
        self.app.db.update_fields("012000161001", {"manually_populated": 0}, history=False)
        self.app.refresh_list()
        self.root.update()
        item2 = self.app.tree.item("012000161001")
        self.assertEqual(len(item2["values"]), 9)
        self.assertEqual(item2["values"][8], "Dairy")
        # ... and restores the Not found row highlight (web parity).
        self.assertIn("not-found", item2["tags"])

    def test_not_found_row_tags_follow_manual_populate_checkbox(self):
        self.app.refresh_list()
        self.root.update()
        # Manual flag ticked: not highlighted; found row also normal (even/odd).
        self.assertNotIn("not-found", self.app.tree.item("012000161001")["tags"])
        self.assertNotIn("not-found", self.app.tree.item("012000161002")["tags"])
        self.assertIn(self.app.tree.item("012000161002")["tags"][0], ("even", "odd"))
        # Uncheck via the real save path -> row picks up the warning tint.
        ok, row = self.app._save_product("012000161001", {"manually_populated": 0})
        self.assertTrue(ok)
        self.root.update()
        self.assertIn("not-found", self.app.tree.item("012000161001")["tags"])
        self.assertNotIn("not-found", self.app.tree.item("012000161002")["tags"])
        # Re-tick via the real save path -> highlight removed again.
        ok, row = self.app._save_product("012000161001", {"manually_populated": 1})
        self.assertTrue(ok)
        self.root.update()
        self.assertNotIn("not-found", self.app.tree.item("012000161001")["tags"])

    def test_tree_context_menu_marks_and_clears_manually_populated_in_bulk(self):
        self.app.refresh_list()
        self.app.tree.selection_set(("012000161001", "012000161002"))
        self.app._on_tree_selection()
        self.root.update()
        self.assertNotEqual(self.app.tree.bind("<Button-3>"), "")
        entries = {label: (cb, enabled)
                   for label, cb, enabled in self.app._tree_context_menu_entries()}
        self.assertIn("Mark manually populated", entries)
        self.assertIn("Clear manually populated", entries)
        self.assertTrue(entries["Mark manually populated"][1])
        # Clear first (item 1001 starts manually populated), then mark both.
        entries["Clear manually populated"][0]()
        self.assertEqual(self.app.db.get("012000161001")["manually_populated"], 0)
        self.assertIn("not-found", self.app.tree.item("012000161001")["tags"])
        self.app.tree.selection_set(("012000161001", "012000161002"))
        self.app._on_tree_selection()
        entries = {label: (cb, enabled)
                   for label, cb, enabled in self.app._tree_context_menu_entries()}
        entries["Mark manually populated"][0]()
        self.assertEqual(self.app.db.get("012000161001")["manually_populated"], 1)
        self.assertEqual(self.app.db.get("012000161002")["manually_populated"], 1)
        self.assertNotIn("not-found", self.app.tree.item("012000161001")["tags"])
        row = self.app.db.get("012000161002")
        self.assertEqual(row["lookup_status"], "found")
        self.assertEqual(row["title"], "Identified Item")


class TestTreeHeaderInteractions(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.td = tempfile.mkdtemp()
        self.registry = DatabaseRegistry(base_dir=Path(self.td) / "databases")
        d = self.registry.open("Dairy")
        try:
            d.record_scan("012000161001", {"lookup_status": "found", "title": "Zebra Milk", "category": "Snacks"}, [], 1)
            d.record_scan("012000161002", {"lookup_status": "found", "title": "Apple Juice", "category": "Beverages"}, [], 1)
            d.record_scan("012000161003", {"lookup_status": "found", "title": "Milk", "category": "Cheese"}, [], 1)
        finally:
            d.close()
        self.root = tk.Tk()
        self.root.geometry("1200x820")
        self.app = ScannerApp(self.root, registry=self.registry, label="Dairy")
        self.root.update()
        self.root.update_idletasks()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass
        shutil.rmtree(self.td, ignore_errors=True)

    def _col_geometry(self, col):
        x = 0
        for c in self.app.tree["columns"]:
            w = int(self.app.tree.column(c, "width"))
            if c == col:
                return x, w
            x += w
        raise AssertionError(col)

    def test_category_header_sorts_and_separator_resizes_without_opening_editor(self):
        tree = self.app.tree
        x, w = self._col_geometry("category")
        cx, sep = x + w // 2, x + w
        tree.event_generate("<Button-1>", x=cx, y=8)
        tree.event_generate("<ButtonRelease-1>", x=cx, y=8)
        self.root.update()
        self.assertEqual(self.app._sort_col, "category")
        self.assertEqual(self.app._sort_desc, False)
        self.assertIn("▲", tree.heading("category")["text"])
        tree.event_generate("<Button-1>", x=cx, y=8)
        tree.event_generate("<ButtonRelease-1>", x=cx, y=8)
        self.root.update()
        self.assertEqual(self.app._sort_col, "category")
        self.assertTrue(self.app._sort_desc)
        self.assertIn("▼", tree.heading("category")["text"])
        # Second click sorts by category descending (Snacks, Cheese, Beverages).
        vals = [tree.item(i, "values")[3] for i in tree.get_children()]
        self.assertEqual(vals, ["Snacks", "Cheese", "Beverages"])
        # Drag the Category column separator: width changes, no category editor opens.
        w0 = int(tree.column("category", "width"))
        tree.event_generate("<Button-1>", x=sep - 1, y=8)
        tree.event_generate("<B1-Motion>", x=sep + 55, y=8)
        tree.event_generate("<ButtonRelease-1>", x=sep + 55, y=8)
        self.root.update()
        self.root.after(60, lambda: None)
        self.root.update()
        self.assertGreater(int(tree.column("category", "width")), w0)
        self.assertIsNone(getattr(self.app, "_cat_editor", None))
        # Clicking a real data-row category cell still opens the inline editor.
        first = tree.get_children()[0]
        bbox = tree.bbox(first, "category")
        self.assertTrue(bbox)
        bx, by, bw, bh = bbox
        tree.event_generate("<Button-1>", x=bx + bw // 2, y=by + bh // 2)
        tree.event_generate("<ButtonRelease-1>", x=bx + bw // 2, y=by + bh // 2)
        self.root.update()
        import time as _time
        _time.sleep(0.1)
        self.root.update()
        self.assertIsNotNone(getattr(self.app, "_cat_editor", None))
        self.app._close_inline_category_editor()


class TestCoposPopulate(unittest.TestCase):
    """Populate from CoPOS candidate mapping, apply payload, client payload and dialog flow."""

    @staticmethod
    def _norm_item(**kw):
        base = {
            "item_code": "012000161001", "description": "Cheerios Original",
            "brand_code": "General Mills", "vendor_code": "VEND1",
            "category_code": "CHEESE", "pack_size": "12 OZ",
            "unit_srp": 5.99, "unit_cost": 3.25, "qty_on_hand": 9,
            "alt_code": "",
        }
        base.update(kw)
        return base

    def test_candidate_and_apply_plan_parity(self):
        import copos_populate_ui as cp
        local = {
            "upc": "012000161002", "title": "Existing Cookies", "brand": "OldBrand",
            "vendor": "", "category": "", "size": "6 OZ", "srp": 3.99, "cost": None,
            "quantity_on_hand": 5, "shelf_stock": 3, "back_stock": 2, "rev": 7,
        }
        item = self._norm_item(description="Cookies Deluxe", brand_code="NewBrand",
                               vendor_code="NewVendor", category_code="SNACKS",
                               pack_size="10 OZ", unit_srp=4.49, unit_cost=2.5, qty_on_hand=8)
        cand = cp.copos_lookup_candidate(item, local, categories=["Cheese", "Snacks"],
                                        reverse_categories={"SNACKS": "Snacks"})
        self.assertTrue(cand["candidates"]["title"]["has_current"])
        self.assertTrue(cand["candidates"]["title"]["differs"])
        self.assertFalse(cand["candidates"]["vendor"]["has_current"])
        self.assertTrue(cand["candidates"]["vendor"]["has_copos"])
        self.assertEqual(cand["candidates"]["category"]["copos"], "Snacks")
        filled = cp.copos_apply_plan({"local": local, "candidates": cand["candidates"]}, {
            "title": {"checked": True, "mode": "fill"},
            "vendor": {"checked": True, "mode": "fill"},
            "category": {"checked": True, "mode": "fill"},
            "brand": {"checked": True, "mode": "keep"},
            "qty_on_hand": {"checked": True, "mode": "overwrite"},
            "srp": {"checked": False, "mode": "overwrite"},
        })
        self.assertTrue(filled["ok"])
        self.assertNotIn("title", filled["fields"], "fill keeps existing title")
        self.assertEqual(filled["fields"]["vendor"], "NewVendor")
        self.assertEqual(filled["fields"]["category"], "Snacks")
        self.assertEqual(filled["fields"]["quantity_on_hand"], 8)
        self.assertEqual(filled["fields"]["shelf_stock"], 6)
        self.assertEqual(filled["fields"]["back_stock"], 2)
        self.assertEqual(filled["base_fields"]["quantity_on_hand"], 5)
        self.assertEqual(filled["base_fields"]["back_stock"], 2)
        over = cp.copos_apply_plan({"local": local, "candidates": cand["candidates"]}, {
            "title": {"checked": True, "mode": "overwrite"},
            "srp": {"checked": True, "mode": "overwrite"},
        })
        self.assertTrue(over["ok"])
        self.assertEqual(over["fields"]["title"], "Cookies Deluxe")
        self.assertEqual(over["fields"]["srp"], 4.49)
        self.assertEqual(over["base_fields"]["title"], "Existing Cookies")
        none = cp.copos_apply_plan({"local": local, "candidates": cand["candidates"]}, {
            "title": {"checked": True, "mode": "fill"},
            "brand": {"checked": True, "mode": "fill"},
        })
        self.assertFalse(none["ok"])
        self.assertIn("No checked fields would change", none["error"])
        # Unmapped CoPOS category is never offered.
        bad = cp.copos_lookup_candidate(self._norm_item(category_code="19"), local,
                                        categories=["Cheese"], reverse_categories={},
                                        category_description="Seasonal Produce")
        self.assertTrue(bad["category_unmapped"])
        self.assertFalse(bad["candidates"]["category"]["has_copos"])
        self.assertEqual(bad["copos_category_code"], "19")

    def test_workflow_client_copos_lookup_payload(self):
        import workflow_client as wf
        td = tempfile.mkdtemp()
        try:
            client = wf.WorkflowClient(base_url="https://example.test", state_path=Path(td) / "wf.json")
            calls = []
            def fake_request(path, method="GET", body=None):
                calls.append((path, method, body))
                return {"ok": True, "items": []}
            client._request = fake_request
            client.copos_lookup("0123, 456\n789", db="dairy")
            self.assertEqual(calls[-1], ("/api/copos/bridge/lookup", "POST",
                                         {"upcs": ["0123", "456", "789"], "db": "dairy"}))
            client.copos_lookup(items=[{"upc": "111", "db": "chips"}], db="dairy")
            self.assertEqual(calls[-1][2], {"items": [{"upc": "111", "db": "chips"}], "db": "dairy"})
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_dialog_cloud_lookup_apply_fill_overwrite_qty_and_staff(self):
        import tkinter as tk
        import copy
        import copos_populate_ui as cp
        td = tempfile.mkdtemp()
        root = None
        app = None
        dlg = None
        try:
            registry = DatabaseRegistry(base_dir=Path(td) / "databases")
            d = registry.open("Dairy")
            try:
                d.record_scan("012000161001", {"lookup_status": "found", "title": "Cheerios Old", "brand": "",
                                               "vendor": "", "category": "", "size": "", "srp": None,
                                               "cost": None}, ["seed"], 0)
                d.update_fields("012000161001", {"brand": "", "vendor": "", "category": "", "size": "",
                                                 "srp": None, "cost": None}, history=False)
                d.record_scan("012000161002", {"lookup_status": "found", "title": "Existing Cookies",
                                               "brand": "OldBrand", "vendor": "", "category": "SNACKS",
                                               "size": "6 OZ", "srp": 3.99, "cost": 2.1}, ["seed"], 5)
                d.update_fields("012000161002", {"shelf_stock": 3, "back_stock": 2}, history=False)
            finally:
                d.close()
            ch = registry.open("Chips")
            try:
                ch.record_scan("5449000000996", {"lookup_status": "found", "title": "Other"}, ["seed"], 1)
            finally:
                ch.close()
            root = tk.Tk()
            app = ScannerApp(root, registry=registry, label="Dairy")
            root.update()
            local1 = dict(app.db.get("012000161001") or {})
            local2 = dict(app.db.get("012000161002") or {})
            item1 = cp.build_lookup_item("012000161001", "Dairy", "dairy", local1,
                                         {"item": self._norm_item(), "match_method": "code", "match_count": 1},
                                         categories=["Cheese", "Snacks"], reverse_categories={"CHEESE": "Cheese"})
            item2 = cp.build_lookup_item("012000161002", "Dairy", "dairy", local2,
                                         {"item": self._norm_item(
                                             item_code="012000161002", description="Cookies Deluxe",
                                             brand_code="NewBrand", vendor_code="NewVendor", category_code="SNACKS",
                                             pack_size="10 OZ", unit_srp=4.49, unit_cost=2.5, qty_on_hand=8),
                                          "match_method": "code", "match_count": 1},
                                         categories=["Cheese", "Snacks"], reverse_categories={"SNACKS": "Snacks"})
            class FakeCoposClient:
                signed_in = True
                def __init__(self, rows):
                    self.rows = rows; self.calls = []
                def copos_lookup(self, upcs=None, db="", items=None):
                    self.calls.append((upcs, db, items))
                    return {"items": copy.deepcopy(self.rows), "fields": cp.copos_lookup_fields(),
                            "counts": {"requested": len(self.rows), "matched": len(self.rows),
                                       "not_in_inventory": 0, "not_in_copos": 0, "missing": 0},
                            "source": "copos-tracker-db"}
            fake = FakeCoposClient([item1, item2])
            app.workflow_client = fake
            app.workflow_identity = workflow_identity("admin", [], False)
            app._apply_workflow_permissions()
            root.update()
            dlg = app._open_copos_populate()
            root.update()
            self.assertTrue(dlg.winfo_exists())
            dlg.upc_text.delete("1.0", "end")
            dlg.upc_text.insert("1.0", "012000161001\n012000161002")
            dlg.lookup()
            root.update()
            self.assertEqual(fake.calls[-1][1], "dairy")
            self.assertEqual(len(dlg.items), 2)
            self.assertEqual(len(dlg.items_tree.get_children()), 2)
            self.assertIn("CoPOS cloud database", dlg.source_var.get())
            # Item 1 defaults: title existing => keep; blank fields => fill; qty unchecked.
            self.assertEqual(dlg.decisions[0]["title"], {"checked": True, "mode": "keep"})
            self.assertEqual(dlg.decisions[0]["brand"], {"checked": True, "mode": "fill"})
            self.assertEqual(dlg.decisions[0]["qty_on_hand"], {"checked": False, "mode": "keep"})
            dlg.items_tree.selection_set("0"); dlg._on_item_select(); root.update()
            self.assertEqual(len(dlg._field_widgets), 8)
            # Compact dialog layout: smaller window, short tree, field grid fits without clipping.
            self.assertEqual(dlg.minsize(), (860, 460))
            self.assertLessEqual(dlg.winfo_width(), 980)
            self.assertLessEqual(dlg.winfo_height(), 540)
            self.assertLessEqual(int(dlg.items_tree.cget("height")), 5)
            cols_w = sum(int(dlg.items_tree.column(c, "width"))
                         for c in dlg.items_tree["columns"])
            self.assertLessEqual(cols_w, dlg.items_tree.winfo_width(),
                                 "item table columns should fit compact left pane")
            frame_w = dlg.fields_frame.winfo_width()
            for _key, _w in dlg._field_widgets.items():
                for _widget in (_w["check_widget"], _w["mode_widget"]):
                    self.assertGreater(_widget.winfo_width(), 0)
                    self.assertLessEqual(_widget.winfo_x() + _widget.winfo_width(),
                                         frame_w + 2,
                                         f"{_key} widget clipped outside fields frame")
            self.assertTrue(dlg.apply_current(), dlg.status_var.get())
            root.update()
            row1 = app.db.get("012000161001")
            self.assertEqual(row1["title"], "Cheerios Old")
            self.assertEqual(row1["brand"], "General Mills")
            self.assertEqual(row1["vendor"], "VEND1")
            self.assertEqual(row1["category"], "Cheese")
            self.assertEqual(row1["srp"], 5.99)
            self.assertEqual(row1["cost"], 3.25)
            self.assertEqual(row1["quantity_on_hand"], 0, "qty off by default")
            self.assertTrue(dlg.items[0]["applied"])
            # Item 2: overwrite title + srp, qty overwrite with shelf/back split preserved.
            dlg.items_tree.selection_set("1"); dlg._on_item_select(); root.update()
            dec2 = dlg.decisions[1]
            for k in list(dec2):
                dec2[k] = {"checked": False, "mode": "keep"}
            dec2["title"] = {"checked": True, "mode": "overwrite"}
            dec2["srp"] = {"checked": True, "mode": "overwrite"}
            dec2["qty_on_hand"] = {"checked": True, "mode": "overwrite"}
            dlg._render_fields(1); root.update()
            self.assertTrue(dlg.apply_current())
            root.update()
            row2 = app.db.get("012000161002")
            self.assertEqual(row2["title"], "Cookies Deluxe")
            self.assertEqual(row2["srp"], 4.49)
            self.assertEqual(row2["quantity_on_hand"], 8)
            self.assertEqual(row2["shelf_stock"], 6)
            self.assertEqual(row2["back_stock"], 2)
            # Local fallback path uses translator module + local read-only db (no cloud call).
            norm_item = self._norm_item
            class FakeTranslator:
                def default_sim_db_path(self):
                    return "/tmp/copos-sim.db"
                def lookup_copos_items(self, path, upcs):
                    return {"012000161001": {"item": norm_item(), "match_method": "code",
                                              "match_count": 1, "category_description": "Cheese"}}
                def MappingConfig(self):
                    class M:
                        def reverse_categories(inner):
                            return {"CHEESE": "Cheese"}
                    return M()
            dlg._close()
            app._copos_populate_dialog = None
            with mock.patch.object(cp, "load_translator_module", lambda app=None: FakeTranslator()):
                dlg2 = app._open_copos_populate()
                root.update()
                dlg2.local_only_var.set(True)
                dlg2.upc_text.delete("1.0", "end")
                dlg2.upc_text.insert("1.0", "012000161001")
                dlg2.lookup()
                root.update()
                self.assertIn("Local copos-sim.db", dlg2.source_var.get())
                self.assertEqual(dlg2.items[0]["status"], "matched")
                self.assertEqual(dlg2.items[0]["candidates"]["brand"]["copos"], "General Mills")
                dlg2.destroy()
                app._copos_populate_dialog = None
            # Staff: metadata controls cannot be applied (only Qty allowed).
            app.workflow_identity = workflow_identity("staff", [
                {"slug": "dairy", "label": "Dairy", "access": "write"}], True)
            app._apply_workflow_permissions()
            app._copos_populate_dialog = None
            dlg3 = app._open_copos_populate()
            root.update()
            self.assertFalse(dlg3.can_edit_meta)
            dlg3.workflow_client = fake
            dlg3.upc_text.delete("1.0", "end")
            dlg3.upc_text.insert("1.0", "012000161001")
            dlg3.lookup()
            root.update()
            self.assertEqual(dlg3.decisions[0]["brand"], {"checked": False, "mode": "keep"})
            self.assertFalse(dlg3.decisions[0]["qty_on_hand"]["checked"])
            dlg3.destroy()
        finally:
            try:
                if dlg is not None and dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass
            try:
                if root is not None:
                    root.destroy()
            except Exception:
                pass
            shutil.rmtree(td, ignore_errors=True)


class TestSpoilageBridge(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.store = Path(self.td) / "spoilage.db"
        con = sqlite3.connect(str(self.store))
        con.execute(
            """CREATE TABLE expirations (
                   id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT,
                   quantity INTEGER, thrown_away INTEGER DEFAULT 0,
                   location TEXT, deleted INTEGER DEFAULT 0)""")
        con.executemany(
            "INSERT INTO expirations (upc, quantity, thrown_away, location, deleted)"
            " VALUES (?, ?, ?, ?, ?)",
            [("036000291452", 8, 2, "shelf", 0),
             ("036000291452", 5, 0, "backstock", 0),
             ("036000291452", 9, 0, "shelf", 1),
             ("012000161155", 3, 0, "", 0)])
        con.commit()
        con.close()

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    def test_reads_active_dated_stock_split(self):
        res = spoilage_bridge.spoilage_stock_for("036000291452", self.store)
        self.assertTrue(res["ok"])
        self.assertTrue(res["available"])
        self.assertEqual((res["shelf"], res["backstock"], res["total"], res["lots"]),
                         (6, 5, 11, 2))
        legacy = spoilage_bridge.spoilage_stock_for("012000161155", self.store)
        self.assertEqual((legacy["shelf"], legacy["backstock"], legacy["total"]),
                         (0, 3, 3))
        zero = spoilage_bridge.spoilage_stock_for("999999999999", self.store)
        self.assertTrue(zero["ok"])
        self.assertTrue(zero["available"])
        self.assertEqual(zero["total"], 0)
        missing = spoilage_bridge.spoilage_stock_for(
            "036000291452", Path(self.td) / "missing.db")
        self.assertFalse(missing["ok"])
        self.assertFalse(missing["available"])
        self.assertIn("not found", missing["error"])

    def test_launch_spoilage_check_uses_inventory_check_args(self):
        app = Path(self.td) / "spoilage_app.py"
        app.write_text("# stub\n")
        calls = []

        def fake_popen(args, **kwargs):
            calls.append((args, kwargs))
            return object()

        ok, msg = spoilage_bridge.launch_spoilage_check(
            "036000291452", 5, 2, 7, app_path=app, popen=fake_popen)
        self.assertTrue(ok, msg)
        self.assertEqual(len(calls), 1)
        args, kwargs = calls[0]
        self.assertEqual(args[1], str(app))
        self.assertIn("--inventory-check", args)
        self.assertEqual(args[args.index("--inventory-check") + 1], "036000291452")
        self.assertEqual(args[args.index("--shelf") + 1], "5")
        self.assertEqual(args[args.index("--backstock") + 1], "2")
        self.assertEqual(args[args.index("--total") + 1], "7")
        self.assertTrue(kwargs.get("start_new_session"))
        missing = Path(self.td) / "no-such-app.py"
        ok2, msg2 = spoilage_bridge.launch_spoilage_check(
            "036000291452", 0, 0, 0, app_path=missing, popen=fake_popen)
        self.assertFalse(ok2)
        self.assertIn("not found", msg2)


class TestInventoryAuditOverrideGui(unittest.TestCase):
    UPC = "036000291452"

    def setUp(self):
        import tkinter as tk
        self.tk = tk
        self.td = tempfile.mkdtemp()
        self.registry = DatabaseRegistry(base_dir=Path(self.td) / "databases")
        d = self.registry.open("Dairy")
        try:
            d.record_scan(self.UPC, {"lookup_status": "found", "title": "Milk",
                                     "brand": "Dairy Co", "size": "1 gal"}, [], 1)
            d.update_fields(self.UPC, {"shelf_stock": 3, "back_stock": 2,
                                       "quantity_on_hand": 5}, history=False)
        finally:
            d.close()
        self.root = tk.Tk()
        self.app = ScannerApp(self.root, registry=self.registry, label="Dairy")
        self.root.update()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass
        shutil.rmtree(self.td, ignore_errors=True)

    def _dialog(self, spoilage, next_code=None):
        row = self.app.db.get(self.UPC)
        dlg = InventoryAuditDialog(self.app, self.UPC, row, spoilage=spoilage)
        self.root.update()
        self.assertEqual(dlg.stage, "entry")
        dlg.qty_var.set("7")
        if next_code:
            self.assertTrue(dlg._review("scan", next_code))
        else:
            self.assertTrue(dlg._review("enter"))
        return dlg

    def test_override_requires_confirm_and_conflict_prompts_spoilage_check(self):
        spoilage = {"ok": True, "available": True, "shelf": 4, "backstock": 2,
                    "total": 6, "lots": 2}
        dlg = self._dialog(spoilage)
        try:
            self.assertEqual(dlg.stage, "confirm")
            # Nothing saved just by reviewing the count.
            row = self.app.db.get(self.UPC)
            self.assertEqual((row["shelf_stock"], row["back_stock"],
                              row["quantity_on_hand"]), (3, 2, 5))
            summary = dlg.confirm_summary_var.get()
            self.assertIn("5 → 7 units total", summary)
            self.assertIn("Shelf 3 → 5 · Backstock 2 → 2", summary)
            self.assertIn("Spoilage Tracker dated stock: 6 units total", summary)
            warning = dlg.confirm_warning_var.get()
            self.assertIn("Count conflict", warning)
            self.assertIn("+1 units", warning)
            self.assertIn("Spoilage Tracker stock", warning)
            # Back returns to entry without saving; targeting works after reload.
            dlg._back_to_entry()
            self.assertEqual(dlg.stage, "entry")
            self.assertTrue(dlg._review("enter"))
            # Confirm applies the override and opens the spoilage-check stage.
            dlg._confirm_override()
            row = self.app.db.get(self.UPC)
            self.assertEqual((row["shelf_stock"], row["back_stock"],
                              row["quantity_on_hand"]), (5, 2, 7))
            self.assertEqual(dlg.stage, "spoilage")
            prompt = dlg.spoilage_prompt_var.get()
            self.assertIn("overridden to 7 units", prompt)
            self.assertIn("Shelf 5 · Backstock 2", prompt)
            self.assertIn("6 dated units", prompt)
            self.assertIn("Run a Spoilage check", prompt)
            launched = []
            self.app._open_spoilage_check = lambda code, sh, bk, tt: (
                launched.append((code, sh, bk, tt)) or (True, "opened"))
            dlg._open_spoilage_check()
            self.assertEqual(launched, [(self.UPC, 5, 2, 7)])
            self.assertTrue(dlg._closed)
        finally:
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass

    def test_matching_spoilage_closes_without_prompt_and_cancel_discards(self):
        spoilage = {"ok": True, "available": True, "shelf": 5, "backstock": 2,
                    "total": 7, "lots": 2}
        dlg = self._dialog(spoilage)
        dlg._cancel_dialog()
        self.assertTrue(dlg._closed)
        row = self.app.db.get(self.UPC)
        self.assertEqual(row["quantity_on_hand"], 5)
        dlg2 = self._dialog(spoilage)
        try:
            self.assertEqual(dlg2.confirm_warning_var.get(), "")
            dlg2._confirm_override()
            row = self.app.db.get(self.UPC)
            self.assertEqual((row["shelf_stock"], row["back_stock"],
                              row["quantity_on_hand"]), (5, 2, 7))
            self.assertTrue(dlg2._closed)
        finally:
            try:
                if dlg2.winfo_exists():
                    dlg2.destroy()
            except Exception:
                pass

    def test_app_open_spoilage_check_uses_bridge(self):
        with mock.patch.object(spoilage_bridge, "launch_spoilage_check",
                               return_value=(True, "opened")) as launched:
            ok, msg = self.app._open_spoilage_check(self.UPC, 5, 2, 7)
        self.assertTrue(ok, msg)
        launched.assert_called_once_with(self.UPC, 5, 2, 7)
        with mock.patch.object(spoilage_bridge, "launch_spoilage_check",
                               return_value=(False, "missing app")):
            ok2, msg2 = self.app._open_spoilage_check(self.UPC, 0, 0, 0)
        self.assertFalse(ok2)
        self.assertIn("missing", msg2)

    def test_unavailable_spoilage_and_next_scan_queue(self):
        spoilage = {"ok": False, "available": False, "error": "no spoilage database",
                    "shelf": 0, "backstock": 0, "total": 0, "lots": 0}
        next_seen = []
        self.app._handle_code = lambda code: next_seen.append(code)
        dlg = self._dialog(spoilage, next_code="012000161155")
        try:
            self.assertEqual(dlg.stage, "confirm")
            self.assertIn("could not be checked", dlg.confirm_warning_var.get())
            self.assertIn("no spoilage database", dlg.confirm_warning_var.get())
            dlg._confirm_override()
            self.assertEqual(dlg.stage, "spoilage")
            dlg._close_spoilage_prompt()
            self.assertEqual(next_seen, ["012000161155"])
            self.assertTrue(dlg._closed)
        finally:
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
