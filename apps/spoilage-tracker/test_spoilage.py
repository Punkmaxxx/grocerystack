#!/usr/bin/env python3
"""Offline unit tests for Spoilage Tracker (no network, no GUI needed)."""

import base64
import contextlib
import io
import json
import os
import smtplib
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import spoilage_db as sd
import spoilage_cli
import spoilage_mail as sm
import spoilage_sync as ss
import inventory_parity as ip

TODAY = date(2026, 12, 16)


def make_ref_db(path: Path, rows: list[tuple]) -> None:
    """Create a minimal barcode-inventory-style products DB."""
    con = sqlite3.connect(str(path))
    con.execute(
        """CREATE TABLE products (
               upc TEXT PRIMARY KEY, title TEXT, brand TEXT,
               category TEXT, size TEXT, lookup_status TEXT)""")
    con.executemany(
        "INSERT INTO products (upc, title, brand, category, size, lookup_status)"
        " VALUES (?, ?, ?, ?, ?, 'found')", rows)
    con.commit()
    con.close()


def make_stock_ref_db(path: Path, rows: list[tuple]) -> None:
    """Create a current barcode-inventory products DB with stock split fields."""
    con = sqlite3.connect(str(path))
    con.execute(
        """CREATE TABLE products (
               upc TEXT PRIMARY KEY, title TEXT DEFAULT '', brand TEXT DEFAULT '',
               category TEXT DEFAULT '', size TEXT DEFAULT '',
               lookup_status TEXT DEFAULT 'found',
               shelf_stock INTEGER DEFAULT 0, back_stock INTEGER DEFAULT 0,
               quantity_on_hand INTEGER DEFAULT 0,
               updated_at TEXT DEFAULT '', updated_by TEXT DEFAULT '',
               rev INTEGER DEFAULT 0)""")
    con.executemany(
        "INSERT INTO products (upc, title, brand, category, size, lookup_status,"
        " shelf_stock, back_stock, quantity_on_hand)"
        " VALUES (?, ?, ?, ?, ?, 'found', 0, 0, 0)", rows)
    con.commit()
    con.close()


class TestEnvPathOverrides(unittest.TestCase):
    def test_spoilage_env_overrides_default_paths_and_session(self):
        import workflow_client
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            env = {
                "SPOILAGE_STORE": str(base / "data" / "spoilage.db"),
                "SPOILAGE_REFERENCE_DIR": str(base / "dbs"),
                "SPOILAGE_MAIL_CONFIG": str(base / "cfg" / "mail.json"),
                "SPOILAGE_SYNC_CONFIG": str(base / "cfg" / "sync.json"),
                "WORKFLOW_SESSION_PATH": str(base / "cfg" / "workflow-session.json"),
            }
            with patch.dict(os.environ, env):
                self.assertEqual(sd.default_store_path(), base / "data" / "spoilage.db")
                self.assertEqual(sd.default_reference_dir(), base / "dbs")
                self.assertEqual(sm.default_mail_config(), base / "cfg" / "mail.json")
                self.assertEqual(ss.default_sync_config(), base / "cfg" / "sync.json")
                client = workflow_client.WorkflowClient(
                    base_url="https://store.example.invalid")
                self.assertEqual(client.state_path, base / "cfg" / "workflow-session.json")
        with patch.dict(os.environ, {"SPOILAGE_MAIL_CONFIG": ""}):
            self.assertEqual(sm.default_mail_config(), Path(sm.BASE_DIR) / "spoilage-mail.json")


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="spoilage-test-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class TestReferenceCatalog(TempDirCase):
    def _build(self):
        ref = self.tmp / "databases"
        ref.mkdir()
        make_ref_db(ref / "chips.db", [
            ("012000161155", "Sea Salt Chips", "Kettle", "Chips & Crisps",
             "5 oz"),
            ("000000000001", "BBQ Chips", "Kettle", "Chips & Crisps", "5 oz"),
        ])
        make_ref_db(ref / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal"),
            # duplicate UPC in a later DB: first database wins
            ("012000161155", "Duplicate Chips", "Other", "", "1 oz"),
        ])
        (ref / "order.json").write_text(json.dumps(["Chips", "Dairy"]))
        (ref / "junk.db").write_text("this is not sqlite")
        return ref

    def test_loads_databases_and_looks_up(self):
        ref = self._build()
        cat = sd.ReferenceCatalog(ref)
        self.assertEqual(cat.labels, ["Chips", "Dairy"])
        self.assertEqual(cat.product_count, 3)
        self.assertEqual(set(cat.by_label), {"Chips", "Dairy"})
        self.assertEqual(len(cat.by_label["Chips"]), 2)
        self.assertEqual(len(cat.by_label["Dairy"]), 1)
        p = cat.lookup("036000291452")
        self.assertEqual(p["title"], "Whole Milk")
        self.assertEqual(p["brand"], "Lactaid")
        self.assertEqual(p["category"], "Milk")
        self.assertEqual(p["size"], "1 gal")
        self.assertEqual(p["source"], "Dairy")
        # duplicate UPC: first database in order (Chips) wins, the Dairy
        # copy is skipped (so Dairy's by_label holds only Whole Milk)
        self.assertEqual(cat.lookup("012000161155")["title"], "Sea Salt Chips")
        self.assertEqual(cat.lookup("012000161155")["source"], "Chips")
        self.assertIsNone(cat.lookup("012000161155").get("Duplicate Chips"))
        self.assertIsNone(cat.lookup("999999999999"))
        # junk.db is skipped, with a recorded warning
        self.assertTrue(any("junk.db" in e for e in cat.errors))

    def test_reload_and_missing_dir(self):
        ref = self._build()
        cat = sd.ReferenceCatalog(ref)
        self.assertIsNone(cat.lookup("070617000793"))
        make_ref_db(ref / "snacks.db", [
            ("070617000793", "Cheese Puffs", "Barbara's",
             "Popcorn, Puffs & Pretzels", "6 oz")])
        cat.reload()
        self.assertIn("Snacks", cat.labels)
        self.assertEqual(cat.lookup("070617000793")["title"], "Cheese Puffs")

        empty = sd.ReferenceCatalog(self.tmp / "does-not-exist")
        self.assertEqual(empty.labels, [])
        self.assertEqual(empty.product_count, 0)
        self.assertIsNone(empty.lookup("036000291452"))


class TestDatesAndQuantities(unittest.TestCase):
    def test_parse_date_input(self):
        p = sd.parse_date_input
        self.assertEqual(p("2026-12-25"), "2026-12-25")
        self.assertEqual(p(" 2026-12-25 "), "2026-12-25")
        self.assertEqual(p("12/25/2026"), "2026-12-25")
        self.assertEqual(p("12-25-2026"), "2026-12-25")
        self.assertEqual(p("12/25/26"), "2026-12-25")
        self.assertEqual(p("Dec 25, 2026"), "2026-12-25")
        # bare MM/DD uses the current year, rolling to next year if long past
        self.assertEqual(p("12/25", today=TODAY), "2026-12-25")
        self.assertEqual(p("01/05", today=TODAY), "2027-01-05")
        for bad in ("", "   ", "abc", "2026-13-01", "13/40/2026",
                    "2026-02-30", "12/40"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    p(bad)

    def test_parse_quantity(self):
        self.assertEqual(sd.parse_quantity("12"), 12)
        self.assertEqual(sd.parse_quantity(" 3 "), 3)
        self.assertEqual(sd.parse_quantity("0"), 0)
        self.assertEqual(sd.parse_quantity(7), 7)
        for bad in ("", "abc", "1.5", "-2", "3 units", "12\n34"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    sd.parse_quantity(bad)

    def test_expiry_status_labels_and_levels(self):
        cases = [
            (TODAY - timedelta(days=3), ("Expired 3d", "expired")),
            (TODAY - timedelta(days=1), ("Expired 1d", "expired")),
            (TODAY, ("Today", "today")),
            (TODAY + timedelta(days=1), ("Tomorrow", "tomorrow")),
            (TODAY + timedelta(days=2), ("In 2 days", "two_days")),
            (TODAY + timedelta(days=5), ("In 5 days", "upcoming")),
            (TODAY + timedelta(days=30), ("In 30 days", "ok")),
        ]
        for day, expected in cases:
            with self.subTest(day=day):
                self.assertEqual(
                    sd.expiry_status(day.isoformat(), today=TODAY), expected)
                self.assertEqual(sd.days_until(day.isoformat(), today=TODAY),
                                 (day - TODAY).days)


class TestSpoilageStore(TempDirCase):
    def _store(self):
        return sd.SpoilageStore(self.tmp / "spoilage.db")

    def test_add_get_list_update_delete(self):
        store = self._store()
        a = store.add_entry("036000291452", "2026-12-25", 12, "Dairy",
                            today=TODAY)
        self.assertGreater(a["id"], 0)
        self.assertEqual(a["upc"], "036000291452")
        self.assertEqual(a["expiration_date"], "2026-12-25")
        self.assertEqual(a["quantity"], 12)
        self.assertEqual(a["source_db"], "Dairy")
        self.assertTrue(a["recorded_at"])
        self.assertTrue(a["updated_at"])

        b = store.add_entry("012000161155", "2026-12-20", 4, "Chips",
                            today=TODAY)
        rows = store.list_entries()
        self.assertEqual([r["id"] for r in rows], [b["id"], a["id"]])
        self.assertEqual(store.get_entry(a["id"])["quantity"], 12)
        self.assertIsNone(store.get_entry(9999))

        updated = store.update_entry(a["id"], "2026-12-28", 9, today=TODAY)
        self.assertEqual(updated["expiration_date"], "2026-12-28")
        self.assertEqual(updated["quantity"], 9)
        only_qty = store.update_entry(a["id"], quantity=15, today=TODAY)
        self.assertEqual(only_qty["expiration_date"], "2026-12-28")
        self.assertEqual(only_qty["quantity"], 15)
        only_date = store.update_entry(a["id"], expiration_date="2026-12-29",
                                       today=TODAY)
        self.assertEqual(only_date["expiration_date"], "2026-12-29")
        self.assertEqual(only_date["quantity"], 15)
        self.assertIsNone(store.update_entry(9999, "2026-12-25", 1,
                                             today=TODAY))

        self.assertTrue(store.delete_entry(b["id"]))
        self.assertFalse(store.delete_entry(b["id"]))
        self.assertIsNone(store.get_entry(b["id"]))
        store.close()

    def test_add_delivery_entry_splits_shelf_and_backstock(self):
        store = self._store()
        recs = store.add_delivery_entry("036000291452", "2027-01-10", 4, 6,
                                        "Dairy", today=TODAY)
        self.assertEqual(len(recs), 2)
        self.assertEqual([(r["location"], r["quantity"], r["entry_mode"]) for r in recs],
                         [("shelf", 4, "delivery"), ("backstock", 6, "delivery")])
        self.assertEqual(store.stock_by_location("036000291452"),
                         {"total": 10, "shelf": 4, "backstock": 6})
        before = len(store.recent_edits(20))
        recs2 = store.add_delivery_entry("036000291452", "2027-01-10", 0, 5,
                                         "Dairy", today=TODAY)
        self.assertEqual([(r["location"], r["quantity"]) for r in recs2],
                         [("backstock", 5)])
        recs3 = store.add_delivery_entry("036000291452", "2027-01-11", 3, 0,
                                         "Dairy", today=TODAY)
        self.assertEqual([(r["location"], r["quantity"]) for r in recs3],
                         [("shelf", 3)])
        self.assertEqual(len(store.recent_edits(20)), before + 2)
        with self.assertRaises(ValueError):
            store.add_delivery_entry("036000291452", "2027-01-10", 0, 0)
        with self.assertRaises(ValueError):
            store.add_delivery_entry("036000291452", "2027-01-10", "many", 1)
        with self.assertRaises(ValueError):
            store.add_delivery_entry("036000291452", "not-a-date", 1, 1)
        store.close()

    def test_short_date_flags_and_report_line(self):
        self.assertEqual(
            sd.SHORT_DATE_WARNING,
            "YOU MAY HAVE BEEN SHORT-DATED BY THE VENDOR. PLEASE CONTACT YOUR MANAGER "
            "AND APPROPRIATE VENDOR, TO REPORT THIS INCIDENT AND RECIEVE CREDIT.")
        self.assertTrue(sd.is_short_dated((TODAY + timedelta(days=8)).isoformat(), today=TODAY))
        self.assertFalse(sd.is_short_dated((TODAY + timedelta(days=9)).isoformat(), today=TODAY))
        self.assertTrue(sd.is_short_dated((TODAY - timedelta(days=2)).isoformat(), today=TODAY))
        store = self._store()
        early = store.add_delivery_entry("036000291452", (TODAY + timedelta(days=8)).isoformat(),
                                         2, 3, "Dairy", today=TODAY)
        self.assertTrue(all(int(r["short_dated"]) == 1 for r in early))
        later = store.add_delivery_entry("036000291452", (TODAY + timedelta(days=9)).isoformat(),
                                         1, 0, "Dairy", today=TODAY)
        self.assertTrue(all(int(r["short_dated"]) == 0 for r in later))
        rows = [sd.enrich_entry(r, None, TODAY) for r in store.list_entries()]
        grouped = sd.group_entries(rows)
        items = sd.short_date_items(grouped, today=TODAY)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["upc"], "036000291452")
        self.assertEqual(items[0]["units"], 5)
        lines = sd.short_date_lines(items)
        self.assertIn("SHORT-DATED DELIVERY", lines[0])
        self.assertIn("contact vendor for credit", lines[0])
        report = sd.daily_report_text(rows, today=TODAY)
        self.assertIn("🚩 SHORT-DATED DELIVERY", report)
        store.close()

    def test_thrown_away_units_remaining_and_reports(self):
        store = self._store()
        a = store.add_entry("036000291452", TODAY.isoformat(), 10, "Dairy",
                            today=TODAY)
        self.assertEqual(a["thrown_away"], 0)
        rec = store.update_entry(a["id"], thrown_away=4, today=TODAY)
        self.assertEqual(rec["quantity"], 10)
        self.assertEqual(rec["thrown_away"], 4)
        enriched = sd.enrich_entry(rec, None, TODAY)
        self.assertEqual(enriched["quantity"], 10)
        self.assertEqual(enriched["thrown_away"], 4)
        self.assertEqual(enriched["remaining_quantity"], 6)
        # remaining stock excludes thrown units
        self.assertEqual(store.current_stock("036000291452"), 6)
        self.assertEqual(store.stock_by_location("036000291452"),
                         {"total": 6, "shelf": 0, "backstock": 6})
        # exports and reports carry thrown_away + remaining_quantity, use remaining
        exported = sd.export_rows([enriched])
        self.assertEqual(exported[0]["thrown_away"], 4)
        self.assertEqual(exported[0]["remaining_quantity"], 6)
        self.assertIn("thrown_away", exported[0])
        items = sd.expiring_entries(store, None, today=TODAY)
        self.assertEqual(len(items), 1)
        text = sd.daily_report_text(items, today=TODAY)
        self.assertIn("6 units", text)
        self.assertIn("(4 thrown away)", text)
        self.assertNotIn("10 units", text)

        # partial/full/cleared thrown amounts and red-flag remaining math
        f = store.add_entry("036000291452",
                            (TODAY + timedelta(days=3)).isoformat(), 15,
                            "Dairy", today=TODAY)
        flags = sd.red_flag_items(
            sd.expiring_entries(store, None, today=TODAY), TODAY, 12)
        self.assertEqual([x["units"] for x in flags], [15])
        store.update_entry(f["id"], thrown_away=3, today=TODAY)
        flags = sd.red_flag_items(
            sd.expiring_entries(store, None, today=TODAY), TODAY, 12)
        self.assertEqual([x["units"] for x in flags], [12])
        store.update_entry(f["id"], thrown_away=15, today=TODAY)
        flags = sd.red_flag_items(
            sd.expiring_entries(store, None, today=TODAY), TODAY, 12)
        self.assertEqual(flags, [])
        self.assertEqual(len(sd.expiring_entries(store, None, today=TODAY)), 1)
        # clearing the mark restores stock/report visibility
        cleared = store.update_entry(f["id"], thrown_away=0, today=TODAY)
        self.assertEqual(cleared["thrown_away"], 0)
        self.assertEqual(len(sd.expiring_entries(store, None, today=TODAY)), 2)

        # validation: cannot exceed entry units, or lower quantity below thrown
        store.update_entry(f["id"], thrown_away=9, today=TODAY)
        with self.assertRaises(ValueError):
            store.update_entry(f["id"], thrown_away=16, today=TODAY)
        with self.assertRaises(ValueError):
            store.update_entry(f["id"], thrown_away=-1, today=TODAY)
        with self.assertRaises(ValueError):
            store.update_entry(f["id"], thrown_away="many", today=TODAY)
        with self.assertRaises(ValueError):
            store.update_entry(f["id"], quantity=5, today=TODAY)
        self.assertEqual(store.get_entry(f["id"])["quantity"], 15)
        store.close()

    def test_validation_rejects_bad_input(self):
        store = self._store()
        with self.assertRaises(ValueError):
            store.add_entry("abc", "2026-12-25", 1)
        with self.assertRaises(ValueError):
            store.add_entry("", "2026-12-25", 1)
        with self.assertRaises(ValueError):
            store.add_entry("036000291452", "not-a-date", 1)
        with self.assertRaises(ValueError):
            store.add_entry("036000291452", "2026-12-25", "many")
        self.assertEqual(store.list_entries(), [])
        rec = store.add_entry("036000291452", "12/25/2026", "3", today=TODAY)
        self.assertEqual(rec["expiration_date"], "2026-12-25")
        self.assertEqual(rec["quantity"], 3)
        with self.assertRaises(ValueError):
            store.update_entry(rec["id"], "bad", 1, today=TODAY)
        with self.assertRaises(ValueError):
            store.update_entry(rec["id"], quantity=-1, today=TODAY)
        self.assertEqual(store.get_entry(rec["id"])["quantity"], 3)
        store.close()

    def test_stats_and_source_filter(self):
        store = self._store()
        offsets = [(-1, 2, "Dairy"), (0, 3, "Dairy"), (1, 1, "Chips"),
                   (2, 5, "Chips"), (3, 7, "Dairy")]
        for off, qty, src in offsets:
            day = (TODAY + timedelta(days=off)).isoformat()
            store.add_entry("036000291452", day, qty, src, today=TODAY)
        s = store.stats(today=TODAY, days_ahead=2)
        self.assertEqual(s["entries"], 5)
        self.assertEqual(s["units"], 18)
        self.assertEqual(s["expired"], 1)
        self.assertEqual(s["today"], 1)
        self.assertEqual(s["expiring"], 3)  # 0, +1, +2
        self.assertEqual(len(store.list_entries(source_db="Chips")), 2)
        self.assertTrue(all(r["source_db"] == "Dairy"
                            for r in store.list_entries(source_db="Dairy")))
        store.close()


class TestEnrichedViewsAndReport(TempDirCase):
    def setUp(self):
        super().setUp()
        ref = self.tmp / "ref"
        ref.mkdir()
        make_ref_db(ref / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal")])
        self.catalog = sd.ReferenceCatalog(ref)
        self.store = sd.SpoilageStore(self.tmp / "spoilage.db")
        # entries: overdue, today, tomorrow, +2, +3
        for off, qty in ((-1, 1), (0, 2), (1, 3), (2, 4), (3, 5)):
            self.store.add_entry(
                "036000291452", (TODAY + timedelta(days=off)).isoformat(),
                qty, "Dairy", today=TODAY)

    def tearDown(self):
        self.store.close()
        super().tearDown()

    def test_enrich_and_filter(self):
        entry = self.store.list_entries()[1]  # today (offset 0)
        enriched = sd.enrich_entry(entry, self.catalog, today=TODAY)
        self.assertEqual(enriched["title"], "Whole Milk")
        self.assertEqual(enriched["brand"], "Lactaid")
        self.assertEqual(enriched["category"], "Milk")
        self.assertEqual(enriched["source_db"], "Dairy")
        self.assertEqual(enriched["status"], "Today")
        self.assertEqual(enriched["level"], "today")
        self.assertEqual(enriched["days_until"], 0)
        # product missing from reference -> blank product fields, still listed
        store2 = sd.SpoilageStore(self.tmp / "spoilage2.db")
        rec = store2.add_entry("999999999999", TODAY.isoformat(), 1)
        enriched2 = sd.enrich_entry(rec, self.catalog, today=TODAY)
        self.assertEqual(enriched2["title"], "")
        self.assertEqual(enriched2["status"], "Today")
        store2.close()

        rows = sd.build_entries(self.store, self.catalog, today=TODAY)
        self.assertEqual(len(sd.filter_entries(rows, "lactaid")), 5)
        self.assertEqual(len(sd.filter_entries(rows, "milk")), 5)
        self.assertEqual(len(sd.filter_entries(rows, "dairy")), 5)
        self.assertEqual(len(sd.filter_entries(rows, "0360")), 5)
        self.assertEqual(len(sd.filter_entries(rows, "zzz")), 0)
        self.assertEqual(len(sd.filter_entries(rows, "")), 5)

    def test_expiring_window_and_daily_report(self):
        entries = sd.expiring_entries(self.store, self.catalog, today=TODAY,
                                      days_ahead=2)
        self.assertEqual([e["quantity"] for e in entries], [2, 3, 4])
        self.assertEqual([e["expiration_date"] for e in entries],
                         [TODAY.isoformat(),
                          (TODAY + timedelta(days=1)).isoformat(),
                          (TODAY + timedelta(days=2)).isoformat()])
        text = sd.daily_report_text(entries, today=TODAY, days_ahead=2)
        self.assertIn("Spoilage report — 2026-12-16", text)
        self.assertIn("Today — 2026-12-16  (1 item)", text)
        self.assertIn("Tomorrow — 2026-12-17  (1 item)", text)
        self.assertIn("In 2 days — 2026-12-18  (1 item)", text)
        self.assertIn("• Whole Milk — 2 units — UPC 036000291452 · Lactaid · Dairy",
                      text)
        self.assertIn("• Whole Milk — 3 units", text)
        self.assertIn("• Whole Milk — 4 units", text)
        self.assertNotIn("5 units", text)   # +3 days not in the window
        self.assertNotIn("1 units", text)   # overdue not in the window

    def test_daily_report_empty_days(self):
        empty_store = sd.SpoilageStore(self.tmp / "empty.db")
        entries = sd.expiring_entries(empty_store, self.catalog, today=TODAY)
        self.assertEqual(entries, [])
        text = sd.daily_report_text(entries, today=TODAY, days_ahead=2)
        self.assertIn("Today — 2026-12-16  (0 items)", text)
        self.assertIn("  (none)", text)
        empty_store.close()

    def test_export_rows_fields(self):
        entries = sd.build_entries(self.store, self.catalog, today=TODAY)
        rows = sd.export_rows(entries)
        self.assertEqual(len(rows), 5)
        self.assertEqual(tuple(rows[0].keys()), sd.EXPORT_FIELDS)
        self.assertIn("expiration_date", rows[0])
        self.assertIn("quantity", rows[0])
        self.assertIn("status", rows[0])
        self.assertIn("location", rows[0])
        self.assertIn("entry_mode", rows[0])
        self.assertEqual(rows[1]["title"], "Whole Milk")
        self.assertEqual(rows[1]["location"], "backstock")
        self.assertEqual(rows[1]["entry_mode"], "delivery")

    def test_red_flags_three_to_four_days_and_default_week(self):
        self.assertEqual(sd.REPORT_DAYS, 6)
        entries = sd.build_entries(self.store, self.catalog, today=TODAY)
        # existing +3 qty 5 is below threshold
        self.assertEqual(sd.red_flag_items(entries, today=TODAY,
                                           threshold=12), [])
        self.assertEqual(sd.red_flag_items(entries, today=TODAY,
                                           threshold=5)[0]["units"], 5)
        store = sd.SpoilageStore(self.tmp / "flags.db")
        for off, qty in ((2, 50), (3, 8), (4, 5), (5, 40), (3, 2), (6, 7)):
            store.add_entry("036000291452", (TODAY + timedelta(days=off)).isoformat(),
                            qty, "Dairy", today=TODAY)
        # another product qty 11 at +4 stays below threshold
        store.add_entry("012000161155", (TODAY + timedelta(days=4)).isoformat(),
                        11, "Chips", today=TODAY)
        rows = sd.build_entries(store, self.catalog, today=TODAY)
        flags = sd.red_flag_items(rows, today=TODAY, threshold=12)
        self.assertEqual(len(flags), 1)
        self.assertEqual(flags[0]["upc"], "036000291452")
        self.assertEqual(flags[0]["units"], 15)
        self.assertEqual(flags[0]["dates"],
                         [(TODAY + timedelta(days=3)).isoformat(),
                          (TODAY + timedelta(days=4)).isoformat()])
        text = sd.daily_report_text(rows, today=TODAY, days_ahead=6)
        self.assertIn("🚩 RED FLAG — plan a sale: Whole Milk — 15 units", text)
        self.assertIn("expiring in 3–4 days", text)
        no_flags = sd.daily_report_text(rows, today=TODAY, days_ahead=6,
                                        threshold=100)
        self.assertNotIn("RED FLAG", no_flags)
        # default expiring window is the coming week (today through +6)
        window = sd.expiring_entries(store, self.catalog, today=TODAY)
        self.assertTrue(any(e["days_until"] == 6 for e in window))
        self.assertTrue(all(0 <= e["days_until"] <= 6 for e in window))
        store.close()

    def test_email_html_week_colors_red_flags_and_recipient_save(self):
        entries = sd.build_entries(self.store, self.catalog, today=TODAY)
        html = sm.daily_report_html(entries, today=TODAY, days_ahead=6,
                                    threshold=5)
        self.assertIn("background-color:#fee2e2", html)  # today red
        self.assertIn("background-color:#ffedd5", html)  # tomorrow orange
        self.assertIn("background-color:#fef9c3", html)  # in 2 days yellow
        self.assertIn("RED FLAG — plan a sale", html)
        self.assertIn("<th>Location</th>", html)
        self.assertIn("backstock", html)
        self.assertIn("In 6 days — 2026-12-22", html)
        cfg = sm.MailConfig(smtp_host="h", from_addr="from@x.com",
                            to_addrs=["to@x.com"], subject_prefix="Spoilage report")
        msg = sm.build_email(cfg, entries, today=TODAY, days_ahead=6)
        part = msg.get_body(preferencelist=("html",)).get_content()
        self.assertIn("#fee2e2", part)
        self.assertIn("coming week (7 days", part)
        with tempfile.TemporaryDirectory(prefix="spoilage-mail-") as td:
            path = Path(td) / "mail.json"
            path.write_text(json.dumps({
                "smtp_host": "smtp.example.com", "password": "secret",
                "to_addrs": ["old@example.com"],
            }), encoding="utf-8")
            saved = sm.save_mail_recipients(
                "a@example.com, b@example.com\nc@example.com", path=path)
            self.assertEqual(saved,
                             ["a@example.com", "b@example.com", "c@example.com"])
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["smtp_host"], "smtp.example.com")
            self.assertEqual(data["password"], "secret")
            self.assertEqual(data["to_addrs"], saved)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class TestMergedListingsNotesAudit(TempDirCase):
    def setUp(self):
        super().setUp()
        self.store = sd.SpoilageStore(self.tmp / "merged.db")
        self.upc = "036000291452"

    def tearDown(self):
        try:
            self.store.close()
        finally:
            super().tearDown()

    def test_group_entries_merges_shelf_backstock_same_date_and_keeps_date_lots(self):
        a = self.store.add_entry(self.upc, "2027-01-10", 4, "Dairy",
                                 today=TODAY, location="shelf")
        b = self.store.add_entry(self.upc, "2027-01-10", 3, "Dairy",
                                 today=TODAY, location="backstock")
        self.store.add_entry(self.upc, "2027-01-10", 2, "Dairy",
                             today=TODAY, location="shelf")
        self.store.add_entry(self.upc, "2027-02-10", 5, "Dairy",
                             today=TODAY, location="backstock")
        self.store.update_entry(b["id"], thrown_away=1)
        self.store.set_entry_note(self.upc, "2027-01-10", "  Check dates  ")
        groups = sd.group_entries(
            sd.build_entries(self.store, None, today=TODAY))
        self.assertEqual(len(groups), 2)
        first = groups[0]
        self.assertEqual(first["key"], f"{self.upc}|2027-01-10")
        self.assertEqual(first["expiration_date"], "2027-01-10")
        self.assertEqual(first["shelf_quantity"], 6)
        self.assertEqual(first["shelf_remaining"], 6)
        self.assertEqual(first["backstock_quantity"], 3)
        self.assertEqual(first["backstock_remaining"], 2)
        self.assertEqual(first["quantity"], 9)
        self.assertEqual(first["remaining_quantity"], 8)
        self.assertEqual(first["thrown_away"], 1)
        self.assertEqual(first["note"], "Check dates")
        self.assertEqual([r["location"] for r in first["lots"]],
                         ["shelf", "shelf", "backstock"])
        second = groups[1]
        self.assertEqual(second["expiration_date"], "2027-02-10")
        self.assertEqual(second["remaining_quantity"], 5)
        self.assertEqual(second["shelf_remaining"], 0)
        self.assertEqual(second["backstock_remaining"], 5)
        # Export rows now include the shared note.
        exported = sd.export_rows(sd.build_entries(self.store, None, today=TODAY))
        self.assertIn("note", exported[0])
        self.assertTrue(any(r["note"] == "Check dates" for r in exported))

    def test_set_entry_note_updates_all_group_lots_and_undoes(self):
        a = self.store.add_entry(self.upc, "2027-01-10", 4, "Dairy",
                                 today=TODAY, location="shelf")
        b = self.store.add_entry(self.upc, "2027-01-10", 3, "Dairy",
                                 today=TODAY, location="backstock")
        other = self.store.add_entry(self.upc, "2027-02-10", 2, "Dairy",
                                     today=TODAY, location="shelf")
        rows = self.store.set_entry_note(self.upc, "2027-01-10", " Rotate first ")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["note"] == "Rotate first" for r in rows))
        self.assertEqual(self.store.get_entry(other["id"])["note"], "")
        edit = self.store.recent_edits(4)[0]
        self.assertEqual(edit["action"], "note-edit")
        self.assertIn("Note edited", edit["summary"])
        self.store.set_entry_note(self.upc, "2027-01-10", "Second note")
        second_edit = self.store.recent_edits(4)[0]
        ok, msg = self.store.undo_history_entry(second_edit["id"])
        self.assertTrue(ok, msg)
        self.assertEqual(self.store.get_entry(a["id"])["note"], "Rotate first")
        self.assertEqual(self.store.get_entry(b["id"])["note"], "Rotate first")
        self.assertEqual(self.store.set_entry_note(self.upc, "2027-09-09", "x"), [])
        with self.assertRaises(ValueError):
            self.store.set_entry_note(self.upc, "2027-01-10", "x" * (sd.NOTE_MAX_LEN + 1))

    def test_audit_stock_replaces_date_lots_preserves_note_and_undoes(self):
        a = self.store.add_entry(self.upc, "2027-01-10", 5, "Dairy",
                                 today=TODAY, location="shelf")
        b = self.store.add_entry(self.upc, "2027-01-10", 3, "Dairy",
                                 today=TODAY, location="backstock")
        other = self.store.add_entry(self.upc, "2027-02-10", 4, "Dairy",
                                     today=TODAY, location="shelf")
        self.store.update_entry(a["id"], thrown_away=1)
        self.store.set_entry_note(self.upc, "2027-01-10", "Rotate")
        after = self.store.audit_stock(self.upc, "2027-01-10", 2, 6,
                                       source_db="Dairy", today=TODAY)
        self.assertEqual(
            [(r["location"], r["quantity"], r["thrown_away"], r["note"],
              r["entry_mode"]) for r in after],
            [("shelf", 2, 0, "Rotate", "inventory"),
             ("backstock", 6, 0, "Rotate", "inventory")])
        untouched = self.store.get_entry(other["id"])
        self.assertEqual((untouched["quantity"], untouched["note"]), (4, ""))
        edit = self.store.recent_edits(4)[0]
        self.assertEqual(edit["action"], "audit-stock")
        self.assertIn("Shelf 4 → 2", edit["summary"])
        self.assertIn("Backstock 3 → 6", edit["summary"])
        ok, msg = self.store.undo_history_entry(edit["id"])
        self.assertTrue(ok, msg)
        restored = sorted(
            (r["location"], r["quantity"], r["thrown_away"], r["note"])
            for r in self.store.list_entries()
            if r["upc"] == self.upc and r["expiration_date"] == "2027-01-10")
        self.assertEqual(restored, [
            ("backstock", 3, 0, "Rotate"),
            ("shelf", 5, 1, "Rotate"),
        ])
        # A zero audit clears that date's lots.
        self.store.audit_stock(self.upc, "2027-01-10", 0, 0,
                               source_db="Dairy", today=TODAY)
        gone = [r for r in self.store.list_entries()
                if r["upc"] == self.upc and r["expiration_date"] == "2027-01-10"]
        self.assertEqual(gone, [])
        with self.assertRaises(ValueError):
            self.store.audit_stock(self.upc, "2027-01-10", "many", 2)

    def test_cloud_sync_carries_shared_note_both_ways(self):
        entry = self.store.add_entry(self.upc, "2027-01-10", 3, "Dairy",
                                     today=TODAY, location="shelf")
        self.store.set_entry_note(self.upc, "2027-01-10", "First note")
        cfg = ss.SyncConfig(enabled=True, repo="o/r",
                            web_url="https://example.test", web_token="tok",
                            actor="Desktop", device="Front PC")
        seen = []

        def cloud_from(row, rev=5, updated_at="2026-12-18T06:00:00Z", **over):
            data = {
                "id": 1, "client_key": row["client_key"], "upc": row["upc"],
                "expiration_date": row["expiration_date"],
                "quantity": int(row["quantity"]), "source_db": row["source_db"],
                "location": row["location"], "entry_mode": row["entry_mode"],
                "thrown_away": int(row.get("thrown_away") or 0),
                "note": str(row.get("note") or ""),
                "remaining_quantity": int(row["quantity"]) - int(row.get("thrown_away") or 0),
                "recorded_at": row["recorded_at"], "updated_at": updated_at,
                "rev": rev, "title": "x", "brand": "", "category": "",
                "size": "", "field_updates": {},
            }
            data.update(over)
            return data

        def poster(url, token, payload, actor, device):
            seen.append(payload)
            row = payload["entries"][0]
            return {"ok": True, "server_time": "2026-12-18T06:00:00Z",
                    "entries": [cloud_from(row)], "deleted": [],
                    "applied": {"created": 0, "updated": 0, "unchanged": 1,
                                "deleted": 0, "conflicts": 0},
                    "conflicts": [], "errors": []}

        res = ss.cloud_sync_now(config=cfg, store=self.store, poster=poster)
        self.assertEqual(res["errors"], [])
        sent = seen[0]["entries"][0]
        self.assertEqual(sent["note"], "First note")
        row = self.store.get_entry(entry["id"])
        self.assertEqual(row["note"], "First note")
        self.assertIn("note", json.loads(row["cloud_base_json"]))

        self.store.set_entry_note(self.upc, "2027-01-10", "Local note")

        def poster2(url, token, payload, actor, device):
            seen.append(payload)
            local = payload["entries"][0]
            self.assertEqual(local["base_fields"]["note"], "First note")
            self.assertEqual(local["note"], "Local note")
            return {"ok": True, "server_time": "2026-12-18T06:05:00Z",
                    "entries": [cloud_from(local, rev=9,
                                           updated_at="2026-12-18T06:05:00Z",
                                           note="Cloud note")],
                    "deleted": [],
                    "applied": {"created": 0, "updated": 0, "unchanged": 1,
                                "deleted": 0, "conflicts": 1},
                    "conflicts": [{"field": "note", "label": "Note",
                                   "local_value": "Local note",
                                   "cloud_value": "Cloud note"}],
                    "errors": []}

        res2 = ss.cloud_sync_now(config=cfg, store=self.store, poster=poster2)
        self.assertEqual(res2["conflicts"][0]["field"], "note")
        self.assertEqual(self.store.get_entry(entry["id"])["note"], "Cloud note")


class TestCLI(TempDirCase):
    def test_report_json_and_list(self):
        ref = self.tmp / "ref"
        ref.mkdir()
        make_ref_db(ref / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal")])
        store_path = self.tmp / "cli.db"
        store = sd.SpoilageStore(store_path)
        today = date.today()
        store.add_entry("036000291452", today.isoformat(), 2, "Dairy")
        store.add_entry("036000291452",
                        (today + timedelta(days=5)).isoformat(), 9, "Dairy")
        store.add_entry("999999999999", today.isoformat(), 1)
        store.close()

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = spoilage_cli.main(["--store", str(store_path),
                                    "--reference-dir", str(ref),
                                    "--report", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out.getvalue())
        self.assertEqual(len(data), 3)  # 7-day coming week default: today..+6
        self.assertEqual({r["title"] for r in data}, {"Whole Milk", ""})
        self.assertEqual({r["expiration_date"] for r in data},
                         {today.isoformat(),
                          (today + timedelta(days=5)).isoformat()})

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = spoilage_cli.main(["--store", str(store_path),
                                    "--reference-dir", str(ref), "--list"])
        self.assertEqual(rc, 0)
        listing = out.getvalue()
        self.assertIn("Whole Milk", listing)
        self.assertIn("Today", listing)
        self.assertIn("In 5 days", listing)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = spoilage_cli.main(["--store", str(store_path),
                                    "--reference-dir", str(ref),
                                    "--report"])
        self.assertEqual(rc, 0)
        self.assertIn("Spoilage report", out.getvalue())


    def test_email_and_sync_unconfigured(self):
        ref = self.tmp / "ref"
        ref.mkdir()
        make_ref_db(ref / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal")])
        store_path = self.tmp / "cli2.db"
        env_clear = {k: "" for k in list(os.environ) if k.startswith("SPOILAGE_")}
        with patch.dict(os.environ, env_clear, clear=False):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = spoilage_cli.main([
                    "--store", str(store_path),
                    "--reference-dir", str(ref),
                    "--email",
                    "--mail-config", str(self.tmp / "no-mail.json")])
            self.assertEqual(rc, 1)
            self.assertIn("Email not configured", out.getvalue())

        sync_cfg = self.tmp / "sync.json"
        sync_cfg.write_text(json.dumps({"enabled": False,
                                        "repo": "owner/data"}), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = spoilage_cli.main([
                "--store", str(store_path),
                "--reference-dir", str(ref),
                "--sync", "--sync-config", str(sync_cfg)])
        self.assertEqual(rc, 1)
        self.assertIn("Sync failed", out.getvalue())
        self.assertIn("disabled", out.getvalue())


class TestMail(unittest.TestCase):
    def test_config_from_json_and_env(self):
        with tempfile.TemporaryDirectory(prefix="spoilage-mail-") as td:
            tmp = Path(td)
            cfg_path = tmp / "mail.json"
            cfg_path.write_text(json.dumps({
                "smtp_host": "smtp.example.com",
                "smtp_port": 587,
                "security": "starttls",
                "username": "u@example.com",
                "password": "secret",
                "from_addr": "from@example.com",
                "to_addrs": ["a@example.com", "b@example.com"],
                "daily_time": "06:30",
                "daily_auto": False,
                "subject_prefix": "Expiry",
            }), encoding="utf-8")
            cfg = sm.load_mail_config(cfg_path, env={})
            self.assertTrue(cfg.configured)
            self.assertFalse(cfg.daily_auto)
            self.assertTrue(sm.load_mail_config(cfg_path, env={
                "SPOILAGE_DAILY_AUTO": "true"}).daily_auto)
            self.assertEqual(cfg.smtp_host, "smtp.example.com")
            self.assertEqual(cfg.smtp_port, 587)
            self.assertEqual(cfg.security, "starttls")
            self.assertEqual(cfg.to_addrs, ["a@example.com", "b@example.com"])
            self.assertEqual(cfg.daily_time, "06:30")
            self.assertEqual(cfg.problems(), [])

            env = {
                "SPOILAGE_SMTP_HOST": "smtp.other.com",
                "SPOILAGE_SMTP_PORT": "2525",
                "SPOILAGE_SMTP_SECURITY": "none",
                "SPOILAGE_SMTP_USER": "uu",
                "SPOILAGE_SMTP_PASS": "pp",
                "SPOILAGE_EMAIL_FROM": "o@example.com",
                "SPOILAGE_EMAIL_TO": "x@y.com; z@w.com",
                "SPOILAGE_DAILY_TIME": "08:15",
            }
            cfg2 = sm.load_mail_config(cfg_path, env=env)
            self.assertEqual(cfg2.smtp_host, "smtp.other.com")
            self.assertEqual(cfg2.smtp_port, 2525)
            self.assertEqual(cfg2.security, "none")
            self.assertEqual(cfg2.username, "uu")
            self.assertEqual(cfg2.password, "pp")
            self.assertEqual(cfg2.from_addr, "o@example.com")
            self.assertEqual(cfg2.to_addrs, ["x@y.com", "z@w.com"])
            self.assertEqual(cfg2.daily_time, "08:15")

            missing = sm.load_mail_config(tmp / "missing.json", env={})
            self.assertFalse(missing.configured)
            probs = " ".join(missing.problems())
            self.assertIn("SMTP host", probs)
            self.assertIn("recipient", probs)

            bad = tmp / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            self.assertFalse(sm.load_mail_config(bad, env={}).configured)

            badcfg = sm.MailConfig(smtp_host="h", from_addr="f@x.com",
                                   to_addrs=["t@x.com"], security="weird",
                                   daily_time="25:99")
            probs = " ".join(badcfg.problems())
            self.assertIn("security", probs)
            self.assertIn("daily_time", probs)

            self.assertEqual(sm.split_recipients("a@x.com, b@x.com; c@x.com  d@x.com"),
                             ["a@x.com", "b@x.com", "c@x.com", "d@x.com"])

    def test_daily_schedule(self):
        self.assertEqual(sm.parse_daily_time("7:05"), (7, 5))
        self.assertEqual(sm.parse_daily_time("23:59"), (23, 59))
        for bad in ("24:00", "7", "07:60", "", "abc"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    sm.parse_daily_time(bad)
        due = sm.daily_email_due
        self.assertTrue(due(datetime(2026, 12, 16, 7, 0), "07:00", ""))
        self.assertTrue(due(datetime(2026, 12, 16, 7, 1), "7:00", "2026-12-15"))
        self.assertFalse(due(datetime(2026, 12, 16, 6, 59), "07:00", ""))
        self.assertFalse(due(datetime(2026, 12, 16, 7, 30), "07:00",
                             "2026-12-16"))

    def test_frequency_schedule_and_save_settings(self):
        self.assertEqual(sm.normalize_frequency("2x a day"), "twice_daily")
        self.assertEqual(sm.normalize_frequency("1x a day"), "daily")
        self.assertEqual(sm.normalize_frequency("1x 3 days"), "every_3_days")
        self.assertEqual(sm.normalize_frequency("1x week"), "weekly")
        self.assertEqual(sm.frequency_label("every_3_days"), "1x 3 days")
        with self.assertRaises(ValueError):
            sm.normalize_frequency("hourly")

        due = sm.schedule_due
        self.assertFalse(due(datetime(2026, 12, 16, 6, 59), "07:00", "daily", ""))
        self.assertTrue(due(datetime(2026, 12, 16, 7, 0), "07:00", "daily", ""))
        self.assertFalse(due(datetime(2026, 12, 16, 19, 0), "07:00", "daily",
                             "2026-12-16T07:05:00"))
        self.assertFalse(due(datetime(2026, 12, 16, 7, 0), "07:00",
                             "every_3_days", "2026-12-14T08:00:00"))
        self.assertTrue(due(datetime(2026, 12, 16, 7, 0), "07:00",
                            "every_3_days", "2026-12-13T08:00:00"))
        self.assertFalse(due(datetime(2026, 12, 16, 7, 0), "07:00",
                             "weekly", "2026-12-10T08:00:00"))
        self.assertTrue(due(datetime(2026, 12, 16, 7, 0), "07:00",
                            "weekly", "2026-12-09T08:00:00"))
        # 2x a day uses the chosen time and +12h (07:00 and 19:00).
        self.assertFalse(due(datetime(2026, 12, 16, 6, 59), "07:00",
                             "twice_daily", ""))
        self.assertTrue(due(datetime(2026, 12, 16, 7, 0), "07:00",
                            "twice_daily", ""))
        self.assertFalse(due(datetime(2026, 12, 16, 18, 59), "07:00",
                             "twice_daily", "2026-12-16T07:01:00"))
        self.assertTrue(due(datetime(2026, 12, 16, 19, 0), "07:00",
                            "twice_daily", "2026-12-16T07:01:00"))
        self.assertFalse(due(datetime(2026, 12, 16, 20, 0), "07:00",
                             "twice_daily", "2026-12-16T19:05:00"))

        with tempfile.TemporaryDirectory(prefix="spoilage-mail-") as td:
            path = Path(td) / "mail.json"
            path.write_text(json.dumps({
                "smtp_host": "smtp.example.com",
                "smtp_port": 587,
                "security": "starttls",
                "username": "u@example.com",
                "password": "secret",
                "from_addr": "from@example.com",
                "to_addrs": ["old@example.com"],
                "daily_time": "07:00",
                "daily_auto": False,
                "subject_prefix": "Expiry",
            }), encoding="utf-8")
            emails = sm.save_mail_settings(
                "a@example.com, b@example.com", daily_time="8:15",
                frequency="1x 3 days", daily_auto=True, path=path)
            self.assertEqual(emails, ["a@example.com", "b@example.com"])
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["smtp_host"], "smtp.example.com")
            self.assertEqual(data["password"], "secret")
            self.assertEqual(data["to_addrs"], ["a@example.com", "b@example.com"])
            self.assertEqual(data["daily_time"], "08:15")
            self.assertEqual(data["frequency"], "every_3_days")
            self.assertTrue(data["daily_auto"])
            cfg = sm.load_mail_config(path, env={})
            self.assertEqual(cfg.frequency, "every_3_days")
            self.assertEqual(cfg.daily_time, "08:15")
            self.assertTrue(cfg.daily_auto)
            cfg_env = sm.load_mail_config(path, env={
                "SPOILAGE_EMAIL_FREQUENCY": "weekly"})
            self.assertEqual(cfg_env.frequency, "weekly")
            self.assertEqual(cfg_env.daily_time, "08:15")

    def test_build_email_plain_and_html(self):
        cfg = sm.MailConfig(smtp_host="h", from_addr="from@x.com",
                            to_addrs=["to@x.com"], subject_prefix="Spoilage report")
        entries = [{
            "id": 1, "upc": "036000291452", "title": "Whole <Milk> & Co",
            "brand": "Lactaid", "category": "Milk", "size": "1 gal",
            "source_db": "Dairy", "expiration_date": "2026-12-16",
            "quantity": 2, "days_until": 0, "status": "Today",
            "level": "today", "recorded_at": "", "updated_at": "",
        }]
        msg = sm.build_email(cfg, entries, today=TODAY, days_ahead=2)
        self.assertEqual(msg["Subject"],
                         "Spoilage report — 2026-12-16 (1 item expiring)")
        self.assertEqual(msg["From"], "from@x.com")
        self.assertEqual(msg["To"], "to@x.com")
        plain = msg.get_body(preferencelist=("plain",)).get_content()
        self.assertIn("Spoilage report — 2026-12-16", plain)
        self.assertIn("Whole <Milk> & Co — 2 units — UPC 036000291452", plain)
        html_part = msg.get_body(preferencelist=("html",)).get_content()
        self.assertIn("Spoilage report", html_part)
        self.assertIn("Whole &lt;Milk&gt; &amp; Co", html_part)
        self.assertNotIn("Whole <Milk>", html_part)
        self.assertIn("Today — 2026-12-16", html_part)
        self.assertIn("In 2 days — 2026-12-18", html_part)

        empty = sm.build_email(cfg, [], today=TODAY, days_ahead=2)
        self.assertEqual(empty["Subject"],
                         "Spoilage report — 2026-12-16 (none expiring)")

    def test_send_email_with_fake_server(self):
        cfg = sm.MailConfig(smtp_host="h", username="user", password="pass",
                            from_addr="from@x.com", to_addrs=["to@x.com"])
        entries = [{
            "id": 1, "upc": "036000291452", "title": "Whole Milk",
            "brand": "Lactaid", "category": "Milk", "size": "",
            "source_db": "Dairy", "expiration_date": "2026-12-16",
            "quantity": 2, "days_until": 0, "status": "Today",
            "level": "today", "recorded_at": "", "updated_at": "",
        }]

        class FakeSMTP:
            def __init__(self):
                self.logged = None
                self.sent = []
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def login(self, u, p):
                self.logged = (u, p)
            def send_message(self, msg):
                self.sent.append(msg)
            def quit(self):
                pass

        srv = FakeSMTP()
        res = sm.send_report_email(cfg, entries, today=TODAY,
                                   server_factory=lambda c, timeout: srv)
        self.assertEqual(srv.logged, ("user", "pass"))
        self.assertEqual(len(srv.sent), 1)
        self.assertEqual(res["sent_to"], "to@x.com")
        self.assertEqual(res["count"], 1)
        self.assertIn("(1 item expiring)", res["subject"])

        unconfigured = sm.MailConfig()
        with self.assertRaises(ValueError):
            sm.send_report_email(unconfigured, [], today=TODAY)

        def boom(c, timeout):
            raise RuntimeError("smtp down")
        with self.assertRaises(RuntimeError):
            sm.send_report_email(cfg, [], today=TODAY, server_factory=boom)

    def test_smtp_failure_messages_mention_app_password(self):
        cfg = sm.MailConfig(smtp_host="h", username="user", password="pw",
                            from_addr="from@x.com", to_addrs=["to@x.com"])

        class DisconnectServer:
            def login(self, u, p):
                raise smtplib.SMTPServerDisconnected(
                    "Connection unexpectedly closed")
            def quit(self):
                pass

        with self.assertRaises(RuntimeError) as cm:
            sm.send_report_email(cfg, [], today=TODAY,
                                 server_factory=lambda c, t: DisconnectServer())
        self.assertIn("App Password", str(cm.exception))

        class AuthFailServer:
            def login(self, u, p):
                raise smtplib.SMTPAuthenticationError(535,
                                                      b"5.7.8 bad credentials")
            def quit(self):
                pass

        with self.assertRaises(RuntimeError) as cm:
            sm.send_report_email(cfg, [], today=TODAY,
                                 server_factory=lambda c, t: AuthFailServer())
        msg = str(cm.exception)
        self.assertIn("App Password", msg)
        self.assertIn("rejected", msg)
        self.assertNotIn("pw", msg)   # never leak the password


class TestSync(TempDirCase):
    def _ref(self):
        ref = self.tmp / "ref"
        ref.mkdir()
        make_ref_db(ref / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal")])
        return ref, sd.ReferenceCatalog(ref)

    def test_catalog_json_roundtrip(self):
        ref, cat = self._ref()
        json_path = self.tmp / "reference.json"
        sd.save_catalog_json(cat, json_path)
        cat2 = sd.ReferenceCatalog(json_path)
        self.assertEqual(cat2.labels, cat.labels)
        self.assertEqual(cat2.product_count, cat.product_count)
        self.assertEqual(cat2.lookup("036000291452"), cat.lookup("036000291452"))
        self.assertEqual(cat2.errors, [])
        self.assertEqual(sd.catalog_to_dict(cat)["labels"], cat.labels)

    def test_meta_dirty_and_revision(self):
        store = sd.SpoilageStore(self.tmp / "spoilage.db")
        self.assertEqual(store.get_meta("dirty", "0"), "0")
        self.assertEqual(store.get_meta("revision", "0"), "0")
        a = store.add_entry("036000291452", TODAY.isoformat(), 2, "Dairy",
                            today=TODAY)
        self.assertEqual(store.get_meta("dirty"), "1")
        self.assertEqual(store.get_meta("revision"), "1")
        store.set_meta("dirty", "0")
        b = store.add_entry("036000291452", (TODAY + timedelta(days=1)).isoformat(),
                            3, "Dairy", today=TODAY)
        self.assertEqual(store.get_meta("dirty"), "1")
        self.assertEqual(store.get_meta("revision"), "2")
        store.update_entry(a["id"], quantity=5, today=TODAY)
        self.assertEqual(store.get_meta("revision"), "3")
        store.set_meta("dirty", "0")
        self.assertTrue(store.delete_entry(b["id"]))
        self.assertEqual(store.get_meta("revision"), "4")
        self.assertEqual(store.get_meta("dirty"), "1")
        store.set_meta("dirty", "0")
        self.assertFalse(store.delete_entry(9999))
        self.assertEqual(store.get_meta("revision"), "4")
        self.assertEqual(store.get_meta("dirty"), "0")
        self.assertEqual(store.all_meta()["revision"], "4")
        store.close()

    def test_locations_delivery_stock_and_inventory_check(self):
        store = sd.SpoilageStore(self.tmp / "spoilage-locations.db")
        a = store.add_entry("036000291452", (TODAY + timedelta(days=2)).isoformat(),
                            5, "Dairy", today=TODAY)
        self.assertEqual(a["location"], "backstock")
        self.assertEqual(a["entry_mode"], "delivery")
        self.assertEqual(store.current_stock("036000291452"), 5)
        self.assertEqual(store.stock_by_location("036000291452"),
                         {"total": 5, "shelf": 0, "backstock": 5})
        # delivery adds automatically to stock; shelf entry tracked separately
        store.add_entry("036000291452", (TODAY + timedelta(days=3)).isoformat(),
                        7, "Dairy", today=TODAY, location="shelf")
        self.assertEqual(store.current_stock("036000291452"), 12)
        self.assertEqual(store.stock_by_location("036000291452"),
                         {"total": 12, "shelf": 7, "backstock": 5})
        # inventory check replaces only the counted location's lots
        rows = store.replace_count_lots("036000291452", "backstock", [
            {"expiration_date": (TODAY + timedelta(days=4)).isoformat(), "quantity": 9},
            {"expiration_date": (TODAY + timedelta(days=1)).isoformat(), "quantity": 3},
        ], "Dairy", today=TODAY)
        self.assertEqual(len(rows), 3)
        back = [r for r in rows if r["location"] == "backstock"]
        shelf = [r for r in rows if r["location"] == "shelf"]
        self.assertEqual(sum(r["quantity"] for r in back), 12)
        self.assertEqual([r["expiration_date"] for r in back],
                         [(TODAY + timedelta(days=1)).isoformat(),
                          (TODAY + timedelta(days=4)).isoformat()])
        self.assertTrue(all(r["entry_mode"] == "inventory" for r in back))
        self.assertEqual(len(shelf), 1)
        self.assertEqual(shelf[0]["quantity"], 7)
        self.assertEqual(store.current_stock("036000291452"), 19)
        # update_entry can move location; zero-unit count clears one location
        store.update_entry(back[0]["id"], location="shelf", today=TODAY)
        self.assertEqual(store.stock_by_location("036000291452")["shelf"], 10)
        store.replace_count_lots("036000291452", "shelf", [], "Dairy", today=TODAY)
        self.assertEqual(store.stock_by_location("036000291452")["shelf"], 0)
        self.assertEqual(store.current_stock("036000291452"), 9)
        self.assertEqual(store.current_stock("036000291452", "backstock"), 9)
        with self.assertRaises(ValueError):
            store.replace_count_lots("036000291452", "freezer", [], today=TODAY)
        with self.assertRaises(ValueError):
            store.add_entry("036000291452", TODAY.isoformat(), 1,
                            today=TODAY, location="freezer")
        store.close()

    def test_old_schema_migrates_stage_one_columns(self):
        import sqlite3
        path = self.tmp / "old.db"
        conn = sqlite3.connect(path)
        conn.executescript("""
            CREATE TABLE expirations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                upc TEXT NOT NULL, expiration_date TEXT NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 0, source_db TEXT DEFAULT '',
                recorded_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO expirations (upc, expiration_date, quantity, source_db,
                recorded_at, updated_at)
            VALUES ('036000291452', '2026-12-20', 4, 'Dairy', '2026-12-16', '2026-12-16');
        """)
        conn.commit()
        conn.close()
        store = sd.SpoilageStore(path)
        row = store.list_entries()[0]
        self.assertEqual(row["location"], "backstock")
        self.assertEqual(row["entry_mode"], "delivery")
        self.assertEqual(row["thrown_away"], 0)
        self.assertEqual(store.current_stock("036000291452"), 4)
        marked = store.update_entry(row["id"], thrown_away=1, today=TODAY)
        self.assertEqual(marked["thrown_away"], 1)
        self.assertEqual(store.current_stock("036000291452"), 3)
        store.close()

    def test_cloud_sync_push_pull_conflict_delete_and_guard(self):
        store = sd.SpoilageStore(self.tmp / "spoilage-cloud.db")
        a = store.add_entry("036000291452", (TODAY + timedelta(days=1)).isoformat(),
                            10, "Dairy", today=TODAY)
        b = store.add_entry("012000161155", (TODAY + timedelta(days=3)).isoformat(),
                            5, "Chips", today=TODAY)
        cfg = ss.SyncConfig(enabled=True, repo="o/r", web_url="https://example.test",
                            web_token="tok", actor="Desktop", device="Front PC")
        seen = []

        def cloud_entry(cid, key, row, **over):
            e = {
                "id": cid, "client_key": key, "upc": row["upc"],
                "expiration_date": row["expiration_date"],
                "quantity": int(row["quantity"]), "source_db": row["source_db"],
                "location": row["location"], "entry_mode": row["entry_mode"],
                "thrown_away": int(row.get("thrown_away") or 0),
                "short_dated": int(row.get("short_dated") or 0),
                "remaining_quantity": int(row["quantity"]) - int(row.get("thrown_away") or 0),
                "recorded_at": row["recorded_at"], "updated_at": "2026-12-18T06:00:00Z",
                "rev": 5, "title": "x", "brand": "", "category": "", "size": "",
                "field_updates": {},
            }
            e.update(over)
            return e

        web_cloud = {"id": 3, "client_key": "web-3", "upc": "860003435687",
                     "expiration_date": (TODAY + timedelta(days=2)).isoformat(),
                     "quantity": 7, "source_db": "Dairy", "location": "shelf",
                     "entry_mode": "delivery", "thrown_away": 0,
                     "short_dated": 0,
                     "remaining_quantity": 7, "recorded_at": "2026-12-18T01:00:00Z",
                     "updated_at": "2026-12-18T01:00:00Z", "rev": 8,
                     "title": "Eggs", "brand": "", "category": "", "size": "",
                     "field_updates": {}}

        def poster1(url, token, payload, actor, device):
            seen.append((url, token, actor, device, payload))
            entries = [
                cloud_entry(1, payload["entries"][0]["client_key"], a, thrown_away=4),
                cloud_entry(2, payload["entries"][1]["client_key"], b),
                # web-only row not present on desktop
                web_cloud,
            ]
            return {"ok": True, "server_time": "2026-12-18T06:00:00Z",
                    "entries": entries, "deleted": [],
                    "applied": {"created": 0, "updated": 1, "unchanged": 1,
                                "deleted": 0, "conflicts": 0},
                    "conflicts": [], "errors": []}

        res = ss.cloud_sync_now(config=cfg, store=store, poster=poster1)
        self.assertEqual(seen[0][0], "https://example.test")
        self.assertEqual(seen[0][1], "tok")
        self.assertEqual(seen[0][2:4], ("Desktop", "Front PC"))
        # legacy rows sent client_key + legacy_id with no base_fields
        p_a = seen[0][4]["entries"][0]
        self.assertTrue(p_a["client_key"].startswith("desk-"))
        self.assertEqual(p_a["legacy_id"], a["id"])
        self.assertNotIn("base_fields", p_a)
        self.assertEqual(res["inserted_local"], 1)
        self.assertEqual(res["updated_local"], 1)
        self.assertEqual(res["synced_local"], 1)
        self.assertTrue(res["changed_local"])
        row_a = store.get_entry(a["id"])
        self.assertEqual(row_a["cloud_id"], 1)
        self.assertEqual(row_a["cloud_rev"], 5)
        self.assertEqual(row_a["thrown_away"], 4)
        self.assertIn("thrown_away", json.loads(row_a["cloud_base_json"]))
        rows = store.list_entries()
        web_row = [r for r in rows if r["upc"] == "860003435687"][0]
        self.assertEqual(web_row["cloud_id"], 3)
        self.assertEqual(web_row["client_key"], "web-3")
        self.assertEqual(web_row["location"], "shelf")
        self.assertIn("last_cloud_sync_at", store.all_meta())

        # Second sync: local thrown edit sends base_fields; cloud conflict wins
        store.update_entry(a["id"], thrown_away=8, today=TODAY)
        store.delete_entry(b["id"])

        def poster2(url, token, payload, actor, device):
            entry_a = payload["entries"][0]
            self.assertEqual(entry_a["cloud_id"], 1)
            self.assertEqual(entry_a["base_fields"]["thrown_away"], 4)
            self.assertEqual(entry_a["thrown_away"], 8)
            self.assertEqual(payload["entries"][1]["cloud_id"], 3)
            self.assertEqual(payload["deleted"][0]["cloud_id"], b["id"])
            cloud_a = cloud_entry(1, entry_a["client_key"], row_a,
                                  thrown_away=5, updated_at="2026-12-18T06:05:00Z", rev=9)
            return {"ok": True, "server_time": "2026-12-18T06:05:00Z",
                    "entries": [cloud_a, web_cloud],
                    "deleted": [{"id": b["id"], "client_key": payload["deleted"][0]["client_key"],
                                 "rev": 9, "updated_at": "2026-12-18T06:05:00Z"}],
                    "applied": {"created": 0, "updated": 1, "unchanged": 1,
                                "deleted": 1, "conflicts": 1},
                    "conflicts": [{"field": "thrown_away", "label": "Thrown away",
                                   "local_value": 8, "cloud_value": 5}],
                    "errors": []}

        res2 = ss.cloud_sync_now(config=cfg, store=store, poster=poster2)
        self.assertEqual(res2["conflicts"][0]["field"], "thrown_away")
        self.assertEqual(store.get_entry(a["id"])["thrown_away"], 5)
        self.assertEqual(store.get_entry(a["id"])["cloud_rev"], 9)
        self.assertEqual(store.list_sync_deleted(), [])  # tombstone acknowledged
        self.assertIsNone(store.get_entry(b["id"]))       # deleted locally + cloud

        # In-flight local edit guard: poster mutates local row after payload built;
        # apply_cloud_entry must skip overwriting it.
        def poster3(url, token, payload, actor, device):
            store.update_entry(a["id"], thrown_away=2, today=TODAY)
            return {"ok": True, "server_time": "2026-12-18T06:06:00Z",
                    "entries": [cloud_entry(1, payload["entries"][0]["client_key"],
                                            {**row_a, "thrown_away": 5},
                                            thrown_away=5, rev=10,
                                            updated_at="2026-12-18T06:06:00Z"),
                                web_cloud],
                    "deleted": [],
                    "applied": {"created": 0, "updated": 0, "unchanged": 2,
                                "deleted": 0, "conflicts": 0},
                    "conflicts": [], "errors": []}

        res3 = ss.cloud_sync_now(config=cfg, store=store, poster=poster3)
        self.assertEqual(res3["skipped_local"], 1)
        self.assertEqual(store.get_entry(a["id"])["thrown_away"], 2)
        store.close()

    def test_cloud_config_resolution(self):
        cfg = ss.SyncConfig(enabled=True, web_url="https://w.example/",
                            web_token="tok", actor="Desk", device="PC")
        self.assertTrue(ss.cloud_configured(cfg, env={}))
        self.assertEqual(
            ss.resolve_cloud(cfg, env={}, allow_sibling=False),
            ("https://w.example", "tok", "Desk", "PC"))
        tokf = self.tmp / "cloud.token"
        tokf.write_text("filetok\n", encoding="utf-8")
        cfg2 = ss.SyncConfig(enabled=True, web_url="https://w.example",
                             web_token_file=str(tokf), device="PC")
        self.assertEqual(ss.resolve_cloud(cfg2, env={}, allow_sibling=False)[:2],
                         ("https://w.example", "filetok"))
        self.assertEqual(
            ss.resolve_cloud(cfg2, env={"SPOILAGE_WEB_URL": "https://env.example",
                                        "SPOILAGE_CLOUD_TOKEN": "envtok",
                                        "SPOILAGE_ACTOR": "Env Desk"},
                             allow_sibling=False),
            ("https://env.example", "envtok", "Env Desk", "PC"))
        self.assertFalse(ss.cloud_configured(ss.SyncConfig(enabled=False), env={}))

    def test_build_bundle(self):
        ref, cat = self._ref()
        store = sd.SpoilageStore(self.tmp / "spoilage.db")
        for off, qty in ((0, 2), (2, 4), (5, 9)):
            store.add_entry("036000291452",
                            (TODAY + timedelta(days=off)).isoformat(), qty,
                            "Dairy", today=TODAY)
        out = self.tmp / "bundle"
        bundle = ss.build_bundle(store.path, cat, out, today=TODAY)
        store.close()
        for name in ("spoilage.db", "reference.json", "report.json",
                     "report.txt"):
            self.assertIn(name, bundle)
            self.assertTrue(bundle[name].exists(), name)
        # db snapshot is a working spoilage store with all rows
        copied = sd.SpoilageStore(bundle["spoilage.db"])
        self.assertEqual(len(copied.list_entries()), 3)
        copied.close()
        # reference snapshot loads standalone
        cat2 = sd.ReferenceCatalog(bundle["reference.json"])
        self.assertEqual(cat2.lookup("036000291452")["title"], "Whole Milk")
        # report covers the coming 7-day week by default (today + next 6)
        rows = json.loads(bundle["report.json"].read_text(encoding="utf-8"))
        self.assertEqual([r["quantity"] for r in rows], [2, 4, 9])
        self.assertEqual(tuple(rows[0].keys()), sd.EXPORT_FIELDS)
        txt = bundle["report.txt"].read_text(encoding="utf-8")
        self.assertIn("Spoilage report — 2026-12-16", txt)
        self.assertIn("9 units", txt)
        self.assertIn("Today — 2026-12-16", txt)
        self.assertIn("In 6 days — 2026-12-22", txt)

    def test_sync_config_and_token(self):
        with tempfile.TemporaryDirectory(prefix="spoilage-sync-") as td:
            tmp = Path(td)
            p = tmp / "sync.json"
            p.write_text(json.dumps({"enabled": True, "repo": "owner/data",
                                     "branch": "dev"}), encoding="utf-8")
            cfg = ss.load_sync_config(p, env={})
            self.assertTrue(cfg.enabled)
            self.assertEqual(cfg.repo, "owner/data")
            self.assertEqual(cfg.branch, "dev")
            self.assertTrue(cfg.configured)
            self.assertEqual(cfg.problems(), [])

            cfg2 = ss.load_sync_config(p, env={
                "SPOILAGE_SYNC_ENABLED": "false",
                "SPOILAGE_SYNC_REPO": "o2/r2",
                "SPOILAGE_SYNC_BRANCH": "main",
                "SPOILAGE_SYNC_TOKEN": "tok123",
            })
            self.assertFalse(cfg2.enabled)
            self.assertEqual(cfg2.repo, "o2/r2")
            self.assertEqual(cfg2.token, "tok123")

            missing = ss.load_sync_config(tmp / "none.json", env={})
            self.assertFalse(missing.configured)
            self.assertIn("repo", " ".join(missing.problems()))

            tokfile = tmp / "t.token"
            tokfile.write_text("filetok\n", encoding="utf-8")
            self.assertEqual(ss.resolve_token(ss.SyncConfig(token="cfgtok"),
                                              env={}, allow_gh=False), "cfgtok")
            self.assertEqual(ss.resolve_token(ss.SyncConfig(token="cfgtok"),
                                              env={"SPOILAGE_SYNC_TOKEN": "envtok"},
                                              allow_gh=False), "envtok")
            self.assertEqual(ss.resolve_token(
                ss.SyncConfig(token_file=str(tokfile)), env={}, allow_gh=False),
                "filetok")
            self.assertEqual(ss.resolve_token(ss.SyncConfig(), env={},
                                              allow_gh=False), "")

    def test_upload_file_sha_and_404(self):
        calls = []
        def api(url, token, method="GET", payload=None, timeout=25):
            calls.append((url, token, method, payload))
            if method == "GET":
                return {"sha": "oldsha"}
            return {"content": {"sha": "newsha"}}
        res = ss.upload_file("owner/data", "main", "spoilage.db", b"hello db",
                             "tok", "sync msg", api=api)
        self.assertEqual(res["content"]["sha"], "newsha")
        self.assertEqual([c[2] for c in calls], ["GET", "PUT"])
        self.assertIn("?ref=main", calls[0][0])
        payload = calls[1][3]
        self.assertEqual(base64.b64decode(payload["content"]), b"hello db")
        self.assertEqual(payload["sha"], "oldsha")
        self.assertEqual(payload["branch"], "main")
        self.assertEqual(payload["message"], "sync msg")

        calls2 = []
        def api404(url, token, method="GET", payload=None, timeout=25):
            calls2.append((url, token, method, payload))
            if method == "GET":
                raise ss.SyncError("not found", code=404)
            return {}
        ss.upload_file("owner/data", "main", "new.txt", b"abc", "tok", "m",
                       api=api404)
        self.assertEqual([c[2] for c in calls2], ["GET", "PUT"])
        self.assertNotIn("sha", calls2[1][3])

        def api500(url, token, method="GET", payload=None, timeout=25):
            raise ss.SyncError("boom", code=500)
        with self.assertRaises(ss.SyncError):
            ss.upload_file("owner/data", "main", "x", b"a", "tok", "m",
                           api=api500)

    def test_sync_now_flow_and_revision_race(self):
        ref, cat = self._ref()
        store = sd.SpoilageStore(self.tmp / "spoilage.db")
        store.add_entry("036000291452", TODAY.isoformat(), 2, "Dairy",
                        today=TODAY)
        cfg = ss.SyncConfig(enabled=True, repo="owner/data", branch="main",
                            token="tok")
        puts = []
        def fake_api(url, token, method="GET", payload=None, timeout=25):
            if method == "PUT":
                puts.append((url, payload))
                return {"content": {"sha": "new"}}
            if "/contents/" in url:
                raise ss.SyncError("not found", code=404)
            return {"full_name": "owner/data"}
        res = ss.sync_now(cfg, store=store, catalog=cat, token="tok",
                          uploader=fake_api, today=TODAY)
        self.assertEqual(res["repo"], "owner/data")
        self.assertEqual(set(res["files"]), set(ss.UPLOAD_FILES))
        self.assertEqual(res["report_count"], 1)
        self.assertEqual(len(puts), 4)
        paths = [p["message"].split("— ")[-1] for _, p in puts]
        self.assertEqual(set(paths), set(ss.UPLOAD_FILES))
        by_path = {p["message"].split("— ")[-1]: p for _, p in puts}
        self.assertEqual(base64.b64decode(
            by_path["report.json"]["content"]).decode("utf-8").count("\"upc\""), 1)
        self.assertTrue(base64.b64decode(
            by_path["spoilage.db"]["content"]).startswith(b"SQLite format 3"))
        self.assertEqual(store.get_meta("dirty"), "0")
        self.assertTrue(store.get_meta("last_sync_at"))
        self.assertEqual(store.get_meta("last_sync_repo"), "owner/data")
        self.assertEqual(store.get_meta("revision"), "1")
        store.close()

        # race: a new entry is added while the upload is in flight -> keep dirty
        store2 = sd.SpoilageStore(self.tmp / "spoilage2.db")
        store2.add_entry("036000291452", TODAY.isoformat(), 2, "Dairy",
                         today=TODAY)
        def racing_api(url, token, method="GET", payload=None, timeout=25):
            if method == "PUT":
                if "spoilage.db" in url and store2.get_meta("dirty") == "1":
                    # simulate a scan landing during upload, only once
                    store2.add_entry("036000291452",
                                     (TODAY + timedelta(days=1)).isoformat(),
                                     1, "Dairy", today=TODAY)
                return {"content": {"sha": "new"}}
            if "/contents/" in url:
                raise ss.SyncError("not found", code=404)
            return {"full_name": "owner/data"}
        ss.sync_now(cfg, store=store2, catalog=cat, token="tok",
                    uploader=racing_api, today=TODAY)
        self.assertEqual(store2.get_meta("dirty"), "1")
        self.assertTrue(store2.get_meta("last_sync_at"))
        self.assertEqual(store2.get_meta("revision"), "2")
        store2.close()

        # disabled / unconfigured / missing token
        with self.assertRaises(ss.SyncError):
            ss.sync_now(ss.SyncConfig(enabled=False, repo="o/r"), store=None,
                        catalog=cat, token="tok", uploader=fake_api)
        with self.assertRaises(ss.SyncError):
            ss.sync_now(ss.SyncConfig(enabled=True, repo="bad"), store=None,
                        catalog=cat, token="tok", uploader=fake_api)
        no_tok = ss.SyncConfig(enabled=True, repo="owner/data",
                               branch="main", token="")
        with self.assertRaises(ss.SyncError):
            ss.sync_now(no_tok, store=None, catalog=cat, token=None,
                        uploader=fake_api, allow_gh_token=False)


class TestUndoHistory(TempDirCase):
    def setUp(self):
        super().setUp()
        self.store = sd.SpoilageStore(self.tmp / "undo.db")
        self.store.history_user = "alice"
        self.store.history_actor_name = "Alice"
        self.upc = "012000161155"

    def tearDown(self):
        self.store.close()
        super().tearDown()

    def test_selective_undo_add_edit_throw_delete_and_check(self):
        e = self.store.add_entry(self.upc, "2027-02-15", 5, location="shelf")
        eid = e["id"]
        self.store.update_entry(eid, quantity=4)
        self.store.update_entry(eid, thrown_away=1)
        edits = self.store.recent_edits(4)
        self.assertEqual([x["action"] for x in edits],
                         ["throw-away", "edit", "add"])
        # Undo throw and quantity edit selectively.
        self.assertTrue(self.store.undo_history_entry(edits[0]["id"])[0])
        self.assertEqual(self.store.get_entry(eid)["thrown_away"], 0)
        edit = next(x for x in self.store.recent_edits(4) if x["action"] == "edit")
        self.assertTrue(self.store.undo_history_entry(edit["id"])[0])
        self.assertEqual(self.store.get_entry(eid)["quantity"], 5)
        # Undo the add removes the entry.
        add = next(x for x in self.store.recent_edits(4) if x["action"] == "add")
        self.assertTrue(self.store.undo_history_entry(add["id"])[0])
        self.assertIsNone(self.store.get_entry(eid))

        # Delete undo restores snapshot and clears its tombstone.
        e2 = self.store.add_entry("036000291452", "2027-03-01", 2,
                                  location="backstock")
        eid2 = e2["id"]
        self.store.delete_entry(eid2)
        delete = next(x for x in self.store.recent_edits(4)
                      if x["action"] == "delete")
        ok, msg = self.store.undo_history_entry(delete["id"])
        self.assertTrue(ok, msg)
        restored = self.store.get_entry(eid2)
        self.assertEqual((restored["quantity"], restored["location"]),
                         (2, "backstock"))
        self.assertFalse(any(d["client_key"] == restored["client_key"]
                             for d in self.store.list_sync_deleted()))

        # Inventory check undo restores the prior lots with original ids.
        self.store.add_entry(self.upc, "2027-04-01", 2, location="shelf")
        self.store.add_entry(self.upc, "2027-04-10", 3, location="shelf")
        before = sorted((r["id"], r["expiration_date"], r["quantity"])
                        for r in self.store.list_entries()
                        if r["upc"] == self.upc and r["location"] == "shelf")
        self.store.replace_count_lots(
            self.upc, "shelf", [{"expiration_date": "2027-05-01", "quantity": 7}])
        check = next(x for x in self.store.recent_edits(4)
                     if x["action"] == "inventory-check")
        ok, msg = self.store.undo_history_entry(check["id"])
        self.assertTrue(ok, msg)
        after = sorted((r["id"], r["expiration_date"], r["quantity"])
                       for r in self.store.list_entries()
                       if r["upc"] == self.upc and r["location"] == "shelf")
        self.assertEqual(after, before)

    def test_multi_entry_undo_newest_first(self):
        e = self.store.add_entry(self.upc, "2027-02-15", 5, location="shelf")
        eid = e["id"]
        self.store.update_entry(eid, quantity=4)
        self.store.update_entry(eid, quantity=3)
        edits = self.store.recent_edits(10)
        ok, msg = self.store.undo_history_entries([x["id"] for x in edits])
        self.assertTrue(ok, msg)
        self.assertIn("Undid 3 selected change(s)", msg)
        self.assertIsNone(self.store.get_entry(eid))

    def test_undo_conflict_and_per_user_list(self):
        e = self.store.add_entry(self.upc, "2027-02-15", 5, location="shelf")
        eid = e["id"]
        self.store.update_entry(eid, quantity=4)
        self.store.update_entry(eid, quantity=3)
        edits = self.store.recent_edits(4)
        older, newer = [x for x in edits if x["action"] == "edit"][1], \
                       [x for x in edits if x["action"] == "edit"][0]
        ok, msg = self.store.undo_history_entry(older["id"])
        self.assertFalse(ok)
        self.assertIn("changed later", msg)
        self.assertTrue(self.store.undo_history_entry(newer["id"])[0])
        self.assertTrue(self.store.undo_history_entry(older["id"])[0])
        self.assertEqual(self.store.get_entry(eid)["quantity"], 5)

        self.store.history_user = "bob"
        self.store.history_actor_name = "Bob"
        self.assertEqual(self.store.recent_edits(4), [])
        self.store.update_entry(eid, quantity=8)
        bob_edit = self.store.recent_edits(4)[0]
        self.store.history_user = "alice"
        self.assertFalse(self.store.undo_history_entry(bob_edit["id"])[0])

    def test_delete_undo_sends_restore_flag_and_clears_pending_on_sync(self):
        e = self.store.add_entry(self.upc, "2027-02-15", 4, location="backstock")
        eid = e["id"]
        # Pretend the row was synced before deletion.
        self.store.conn.execute(
            "UPDATE expirations SET cloud_id = 42, cloud_rev = 3, cloud_base_json = '{}' WHERE id = ?",
            (eid,))
        self.store.conn.commit()
        self.store.delete_entry(eid)
        delete = self.store.recent_edits(4)[0]
        self.assertEqual(delete["action"], "delete")
        self.assertTrue(self.store.undo_history_entry(delete["id"])[0])
        restored = self.store.get_entry(eid)
        self.assertEqual(restored["cloud_restore_pending"], 1)
        # Pending restore rows must not be removed by cloud tombstone list.
        self.assertFalse(self.store.remove_cloud_deleted(
            cloud_id=42, client_key=restored["client_key"]))
        self.assertIsNotNone(self.store.get_entry(eid))

        cfg = ss.SyncConfig(enabled=True, repo="o/r",
                            web_url="https://example.test", web_token="tok",
                            actor="Desktop", device="Front PC")
        captured = {}
        def poster(url, token, payload, actor, device):
            captured["payload"] = payload
            entries = [{
                "id": 42, "client_key": restored["client_key"], "upc": self.upc,
                "expiration_date": "2027-02-15", "quantity": 4,
                "source_db": "", "location": "backstock",
                "entry_mode": "delivery", "thrown_away": 0,
                "remaining_quantity": 4, "recorded_at": restored["recorded_at"],
                "updated_at": "2026-12-19T00:00:00Z", "rev": 5,
                "title": "", "brand": "", "category": "", "size": "",
                "field_updates": {},
            }]
            return {"ok": True, "server_time": "2026-12-19T00:00:00Z",
                    "entries": entries, "deleted": [],
                    "applied": {"created": 0, "updated": 1, "unchanged": 0,
                                "deleted": 0, "conflicts": 0},
                    "conflicts": [], "errors": []}
        res = ss.cloud_sync_now(config=cfg, store=self.store, poster=poster)
        sent = next(x for x in captured["payload"]["entries"]
                    if x["client_key"] == restored["client_key"])
        self.assertTrue(sent.get("restore"))
        self.assertEqual(res["errors"], [])
        self.assertEqual(self.store.get_entry(eid)["cloud_restore_pending"], 0)


    def test_create_short_date_task_cloud_payload_uses_all_admins_and_aisle(self):
        cfg = ss.SyncConfig(enabled=True, repo="o/r", web_url="https://example.test",
                            web_token="tok", actor="Desktop", device="Front PC")
        calls = []

        def poster(url, method, payload, token, actor, device, timeout):
            calls.append((url, method, payload, token, actor, device, timeout))
            if url.endswith("/api/workflow/directory"):
                return {"users": [
                    {"id": 1, "username": "alice", "display_name": "Alice", "role": "admin"},
                    {"id": 2, "username": "bob", "display_name": "Bob", "role": "admin"},
                    {"id": 3, "username": "staff", "display_name": "Staff", "role": "staff"},
                ]}
            return {"ok": True, "task": {"id": 9, "title": payload["title"],
                                         "db_slug": payload["db_slug"], "priority": payload["priority"]}}

        task = ss.create_short_date_task_cloud({
            "upc": "036000291452", "title": "Whole Milk",
            "expiration_date": "2026-12-20", "quantity": 5,
            "shelf": 2, "backstock": 3, "source_db": "Dairy", "note": "",
        }, config=cfg, poster=poster)
        self.assertEqual(task["id"], 9)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0][0].endswith("/api/workflow/directory"))
        self.assertEqual(calls[0][1], "GET")
        self.assertTrue(calls[1][0].endswith("/api/workflow/tasks"))
        self.assertEqual(calls[1][1], "POST")
        self.assertEqual(calls[1][3], "tok")
        payload = calls[1][2]
        self.assertEqual(payload["title"],
                         "Contact vendor for credit, investigate short-dated products")
        self.assertEqual(payload["task_type"], "receiving")
        self.assertEqual(payload["priority"], "urgent")
        self.assertEqual(payload["db_slug"], "dairy")
        self.assertEqual(payload["upc"], "036000291452")
        self.assertEqual(payload["assignee_username"], "alice")
        self.assertIn("Aisle: Dairy (dairy)", payload["description"])
        self.assertIn("@alice", payload["description"])
        self.assertIn("@bob", payload["description"])
        self.assertNotIn("@staff", payload["description"])


class _FakeWorkflowClient:
    def __init__(self, identity=None):
        self.identity = identity
        self.signed_in = bool(identity)
        self.offline = False
        self.last_error = ""
        self.calls = []
    def login(self, u, p):
        return self.identity
    def logout(self): pass
    def directory(self): return []
    def inbox(self, limit=100, unread_only=False): return {"notifications": [], "unread_count": 0, "activity": []}
    def mark_all_read(self): return {"ok": True}
    def mark_read(self, ids): return {"ok": True}
    def activity(self, limit=100): return []
    def list_tasks(self, **kwargs): return {"tasks": []}
    def task_notes(self, task_id): return []
    def list_users(self): return {"users": [], "databases": []}


class TestInventoryParity(TempDirCase):
    def _setup(self):
        ref = self.tmp / "databases"
        ref.mkdir(exist_ok=True)
        make_stock_ref_db(ref / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal"),
            ("012000161155", "Sea Salt Chips", "Kettle", "Chips & Crisps", "5 oz"),
        ])
        cat = sd.ReferenceCatalog(ref)
        store = sd.SpoilageStore(self.tmp / "spoilage-parity.db")
        return ref, cat, store

    def test_reference_catalog_resolves_label_to_db_path(self):
        ref, cat, store = self._setup()
        try:
            self.assertEqual(cat.path_for_label("Dairy"), ref / "dairy.db")
            self.assertEqual(cat.path_for_label("dairy"), ref / "dairy.db")
            self.assertEqual(cat.path_for_label("Produce"), None)
        finally:
            store.close()

    def test_inventory_parity_updates_local_barcode_db_only_when_changed(self):
        ref, cat, store = self._setup()
        upc = "036000291452"
        try:
            store.replace_count_lots(upc, "shelf", [
                {"expiration_date": "2027-01-10", "quantity": 3},
            ], "Dairy", today=TODAY)
            store.replace_count_lots(upc, "backstock", [
                {"expiration_date": "2027-02-10", "quantity": 2},
            ], "Dairy", today=TODAY)
            stock = store.stock_by_location(upc)
            self.assertEqual(stock, {"total": 5, "shelf": 3, "backstock": 2})
            res = ip.sync_catalog_stock(cat, upc, "Dairy", stock)
            self.assertTrue(res["updated"])
            self.assertTrue(res["found"])
            self.assertEqual((res["shelf_stock"], res["back_stock"], res["quantity_on_hand"]),
                             (3, 2, 5))
            con = sqlite3.connect(ref / "dairy.db")
            row = con.execute(
                "SELECT shelf_stock, back_stock, quantity_on_hand, updated_by "
                "FROM products WHERE upc = ?", (upc,)).fetchone()
            con.close()
            self.assertEqual(row[:3], (3, 2, 5))
            self.assertEqual(row[3], "Spoilage Tracker")
            # Same stock again -> no write; product missing -> no write.
            again = ip.sync_catalog_stock(cat, upc, "Dairy", stock)
            self.assertFalse(again["updated"])
            self.assertTrue(again["found"])
            missing = ip.sync_catalog_stock(cat, "999999999999", "Dairy", stock)
            self.assertFalse(missing["updated"])
            self.assertFalse(missing["found"])
            # A minimal legacy reference DB without stock columns is skipped cleanly.
            ref2 = self.tmp / "legacy"
            ref2.mkdir()
            make_ref_db(ref2 / "chips.db", [("012000161155", "Sea Salt Chips", "Kettle", "Chips & Crisps", "5 oz")])
            cat2 = sd.ReferenceCatalog(ref2)
            legacy = ip.sync_catalog_stock(cat2, "012000161155", "Chips",
                                           {"total": 4, "shelf": 4, "backstock": 0})
            self.assertFalse(legacy["updated"])
            self.assertIn("shelf/back stock columns", legacy.get("reason", ""))
        finally:
            store.close()

    def test_inventory_check_removes_thrown_units_from_parity_stock(self):
        ref, cat, store = self._setup()
        upc = "036000291452"
        try:
            a = store.add_entry(upc, "2027-01-10", 4, "Dairy", today=TODAY,
                                location="shelf")
            store.update_entry(a["id"], thrown_away=1)
            row = store.add_entry(upc, "2027-02-10", 2, "Dairy", today=TODAY,
                                  location="shelf")
            stock = store.stock_by_location(upc)
            self.assertEqual(stock, {"total": 5, "shelf": 5, "backstock": 0})
            res = ip.sync_catalog_stock(cat, upc, "Dairy", stock)
            self.assertTrue(res["updated"])
            self.assertEqual(res["quantity_on_hand"], 5)
        finally:
            store.close()


class TestDesktopWorkflow(TempDirCase):
    def setUp(self):
        super().setUp()
        if not os.environ.get("DISPLAY"):
            self.skipTest("GUI test needs a display")
        import tkinter as tk
        import spoilage_app
        self.tk = tk
        self.spoilage_app = spoilage_app
        # Never let GUI tests read the real spoilage-sync.json / sibling cloud
        # token and push test rows to production or the backup repo.
        self._sync_cfg_patch = patch.object(
            spoilage_app, "load_sync_config",
            return_value=ss.SyncConfig(enabled=False))
        self._sync_cfg_patch.start()
        self.root = tk.Tk()
        self.ref_dir = os.path.join(self.tmp, "refs")
        os.makedirs(self.ref_dir, exist_ok=True)
        self.app = spoilage_app.SpoilageApp(self.root, store_path=os.path.join(self.tmp, "spoilage.db"),
                                            reference_dir=self.ref_dir)
        self.root.update()

    def tearDown(self):
        try:
            self.app._shutting_down = True
            if getattr(self.app, "_tick_after_id", None):
                self.root.after_cancel(self.app._tick_after_id)
            if getattr(self.app, "workflow_window", None) is not None:
                self.app.workflow_window.destroy()
            self.root.destroy()
        except Exception:
            pass
        try:
            self._sync_cfg_patch.stop()
        except Exception:
            pass
        super().tearDown()

    def test_unknown_product_dialog_has_inventory_and_cancel_buttons(self):
        import inventory_link
        win = self.app._show_unknown_product_dialog("999000000001")
        self.root.update()
        self.assertEqual(win.title(), "Product not in the database")
        texts = []
        def walk(w):
            for child in w.winfo_children():
                try:
                    t = child.cget("text")
                except Exception:
                    t = ""
                if t:
                    texts.append(str(t))
                walk(child)
        walk(win)
        self.assertTrue(any("This product isn't in the database" in t and "Barcode Inventory App" in t
                            and "right aisle/database" in t for t in texts), texts)
        self.assertIn("Open Barcode Inventory", texts)
        self.assertIn("Cancel", texts)
        self.assertEqual(inventory_link.UNKNOWN_PRODUCT_MESSAGE,
                         "This product isn't in the database, please add this item with the "
                         "Barcode Inventory App. Make sure you're in the right aisle/database "
                         "when adding new items.")
        win.destroy()

    def test_delivery_dialog_two_fields_and_scan_wiring(self):
        make_stock_ref_db(Path(self.ref_dir) / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal"),
        ])
        make_stock_ref_db(Path(self.ref_dir) / "chips.db", [
            ("012000161155", "Chips", "Lay's", "Snacks", "8 oz"),
        ])
        self.app.catalog.reload()
        self.app.refresh_list()
        product = self.app.catalog.lookup("036000291452")

        calls = []

        def on_save(d, shelf, back):
            calls.append((d, shelf, back))
            return True, {"shelf": shelf, "backstock": back}

        dlg = self.spoilage_app.ExpiryDialog(
            self.root, product, on_save,
            stock={"total": 5, "shelf": 3, "backstock": 2})
        try:
            self.root.update()
            self.assertFalse(hasattr(dlg, "location_combo"))
            dlg.date_var.set("01/15/2027")
            dlg.shelf_var.set("4")
            dlg.back_var.set("6")
            self.assertIn("after this delivery: Shelf 7 · Backstock 8 · Total 15 units",
                          dlg.stock_var.get())
            self.assertEqual(dlg._submit(), "break")
            self.assertEqual(calls, [("2027-01-15", 4, 6)])
            self.assertEqual(dlg.result, {"shelf": 4, "backstock": 6})
        finally:
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass

        bad = self.spoilage_app.ExpiryDialog(self.root, product, on_save)
        try:
            self.root.update()
            bad.date_var.set("2027-01-15")
            bad.shelf_var.set("many")
            self.assertEqual(bad._submit(), "break")
            self.assertIn("Shelf stock must be a whole number", bad.err_var.get())
            bad.shelf_var.set("")
            bad.back_var.set("")
            self.assertEqual(bad._submit(), "break")
            self.assertIn("Enter shelf stock or backstock units", bad.err_var.get())
            self.assertEqual(len(calls), 1)
        finally:
            try:
                if bad.winfo_exists():
                    bad.destroy()
            except Exception:
                pass

        captured = {}
        original = self.spoilage_app.ExpiryDialog

        class StubExpiryDialog:
            def __init__(self, parent, product_arg, on_save_arg, entry=None, stock=None):
                captured["on_save"] = on_save_arg
                captured["stock"] = stock
                self.result = None

            def update_idletasks(self):
                pass

            def winfo_width(self):
                return 600

            def winfo_height(self):
                return 430

            def winfo_rootx(self):
                return 0

            def winfo_rooty(self):
                return 0

            def geometry(self, *args, **kwargs):
                pass

            def grab_set(self):
                pass

            def wait_window(self):
                ok, payload = captured["on_save"]("2027-01-10", 4, 6)
                self.result = payload if ok else None

        self.spoilage_app.ExpiryDialog = StubExpiryDialog
        try:
            self.app._open_entry_dialog(product)
        finally:
            self.spoilage_app.ExpiryDialog = original
        self.assertEqual(self.app.store.stock_by_location("036000291452"),
                         {"total": 10, "shelf": 4, "backstock": 6})
        con = sqlite3.connect(Path(self.ref_dir) / "dairy.db")
        try:
            row = con.execute(
                "SELECT shelf_stock, back_stock, quantity_on_hand FROM products WHERE upc = ?",
                ("036000291452",)).fetchone()
        finally:
            con.close()
        self.assertEqual(row, (4, 6, 10))

    def test_short_date_warning_dialog_and_delivery_hook(self):
        make_stock_ref_db(Path(self.ref_dir) / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal"),
        ])
        self.app.catalog.reload()
        self.app.refresh_list()
        product = self.app.catalog.lookup("036000291452")
        short_date = (date.today() + timedelta(days=2)).isoformat()

        # dialog shows the exact all-CAPS red warning text and can continue
        warn = self.spoilage_app.ShortDateWarningDialog(self.root)
        try:
            self.root.update()
            labels = [w.cget("text") for w in warn.winfo_children()[0].winfo_children()
                      if isinstance(w, self.tk.Label)]
            self.assertIn(sd.SHORT_DATE_WARNING, labels)
            self.assertEqual(warn.cget("highlightbackground"), "#DC2626")
            warn._continue()
            self.assertTrue(warn.result)
        except Exception:
            try:
                warn.destroy()
            except Exception:
                pass
            raise

        calls = []

        def on_save(d, shelf, back):
            calls.append((d, shelf, back))
            return True, {"entries": [{"short_dated": 1}], "id": 1}

        dlg = self.spoilage_app.ExpiryDialog(self.root, product, on_save)
        try:
            self.root.update()
            dlg.date_var.set(short_date)
            dlg.shelf_var.set("1")
            dlg.back_var.set("0")
            with patch.object(self.spoilage_app, "confirm_short_date", return_value=False) as confirm:
                self.assertEqual(dlg._submit(), "break")
                self.assertEqual(confirm.call_count, 1)
                self.assertEqual(calls, [])
                self.assertIsNone(dlg.result)
            with patch.object(self.spoilage_app, "confirm_short_date", return_value=True):
                self.assertEqual(dlg._submit(), "break")
                self.assertEqual(calls, [(short_date, 1, 0)])
        finally:
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass

        # Saving a short-dated delivery creates the admin task hook and shows
        # the separate short-date red-flag section.
        captured_task = []
        original = self.spoilage_app.ExpiryDialog

        class StubExpiryDialog:
            def __init__(self, parent, product_arg, on_save_arg, entry=None, stock=None):
                self.on_save = on_save_arg
                self.result = None
            def winfo_width(self): return 600
            def winfo_height(self): return 430
            def winfo_rootx(self): return 0
            def winfo_rooty(self): return 0
            def geometry(self, *args, **kwargs): pass
            def grab_set(self): pass
            def wait_window(self):
                ok, payload = self.on_save(short_date, 2, 1)
                self.result = payload if ok else None

        orig_task = self.app._create_short_date_task
        self.app._create_short_date_task = lambda prod, saved: captured_task.append((prod, saved))
        self.spoilage_app.ExpiryDialog = StubExpiryDialog
        try:
            self.app._open_entry_dialog(product)
        finally:
            self.spoilage_app.ExpiryDialog = original
            self.app._create_short_date_task = orig_task
        self.root.update()
        self.assertEqual(len(captured_task), 1)
        self.assertEqual(captured_task[0][1]["expiration_date"], short_date)
        rows = [sd.enrich_entry(r, self.app.catalog, date.today())
                for r in self.app.store.list_entries()]
        self.assertEqual(len(sd.short_date_items(sd.group_entries(rows), today=date.today())), 1)
        self.assertIn("SHORT-DATED DELIVERY", self.app.short_date_var.get())
        self.assertIn("CONTACT VENDOR FOR CREDIT", self.app.short_date_var.get())

    def test_workflow_button_opens_shared_window(self):
        self.assertTrue(hasattr(self.app, "workflow_btn"))
        self.app.workflow_window = None
        self.app._open_workflow_ui()
        self.root.update()
        self.assertIsNotNone(self.app.workflow_window)
        self.assertTrue(self.app.workflow_window.winfo_exists())
        self.assertTrue(self.app.workflow_window.login_container.winfo_manager())
        self.app.workflow_window.destroy()

    def test_readonly_identity_disables_spoilage_writes(self):
        self.app.workflow_identity = {
            "user": {"id": 4, "username": "read1", "display_name": "Read Only", "role": "readonly"},
            "permissions": {"canWriteSpoilage": False, "canDeleteSpoilage": False, "canManageRecipients": False,
                            "canSendReportEmail": False, "canSyncWrite": False},
            "aisles_restricted": True, "aisles": [], "must_change_password": False,
        }
        self.app._apply_workflow_permissions()
        self.root.update()
        self.assertEqual(str(self.app.scan_entry.cget("state")), "disabled")
        self.assertEqual(str(self.app.edit_btn.cget("state")), "disabled")
        self.assertEqual(str(self.app.delete_btn.cget("state")), "disabled")
        self.assertEqual(str(self.app.undo_btn.cget("state")), "disabled")
        self.assertEqual(str(self.app.sync_btn.cget("state")), "disabled")
        self.assertFalse(self.app._workflow_write_ok("scan entries"))
        logs = []
        self.app._log = logs.append
        self.app.process_scan("012000161001")
        self.assertTrue(any("read-only" in m for m in logs))
        # Staff identity re-enables write controls.
        self.app.workflow_identity = {
            "user": {"id": 3, "username": "staff1", "display_name": "Staff One", "role": "staff"},
            "permissions": {"canWriteSpoilage": True, "canDeleteSpoilage": False, "canManageRecipients": False,
                            "canSendReportEmail": False, "canSyncWrite": False},
            "aisles_restricted": False, "aisles": [], "must_change_password": False,
        }
        self.app._apply_workflow_permissions()
        self.root.update()
        self.assertEqual(str(self.app.scan_entry.cget("state")), "normal")
        self.assertEqual(str(self.app.edit_btn.cget("state")), "normal")
        self.assertEqual(str(self.app.delete_btn.cget("state")), "disabled")
        self.assertTrue(self.app._workflow_write_ok("scan entries"))

    def test_workflow_identity_callback_refreshes_badge_and_controls(self):
        ident = {
            "user": {"id": 2, "username": "mgr1", "display_name": "Manager One", "role": "manager"},
            "permissions": {"canWriteSpoilage": True, "canDeleteSpoilage": True, "canManageRecipients": False,
                            "canSendReportEmail": False, "canSyncWrite": False},
            "aisles_restricted": True, "aisles": [{"slug": "dairy", "label": "Dairy", "access": "write"}],
            "must_change_password": False,
        }
        self.app._on_workflow_identity(ident)
        self.root.update()
        self.assertIn("Manager One", self.app.workflow_badge_var.get())
        self.assertIn("Manager", self.app.workflow_badge_var.get())
        self.assertEqual(str(self.app.edit_btn.cget("state")), "normal")
        self.assertEqual(str(self.app.recipients_btn.cget("state")), "disabled")

    def test_inventory_check_dialog_requires_confirm_this_is_all_stock(self):
        calls = []
        product = {
            "upc": "036000291452", "title": "Whole Milk", "brand": "Lactaid",
            "category": "Milk", "size": "1 gal", "source": "Dairy",
        }
        stock = {"total": 9, "shelf": 9, "backstock": 0}

        def on_complete(location, lots):
            calls.append((location, list(lots)))
            return True, {"location": location, "lots": list(lots)}

        dlg = self.spoilage_app.InventoryCheckDialog(
            self.root, product, on_complete, stock=stock)
        try:
            self.root.update()
            self.assertEqual(dlg.step, "location")
            dlg._choose_location("shelf")
            self.assertEqual(dlg.step, "total")
            dlg.total_var.set("4")
            self.assertEqual(dlg._submit_total(), "break")
            self.assertEqual(dlg.step, "lots")
            dlg.date_var.set("2027-01-10")
            dlg.lot_qty_var.set("2")
            self.assertEqual(dlg._submit_lot(), "break")
            self.assertEqual(dlg.step, "lots")
            self.assertEqual(calls, [])
            dlg.date_var.set("2027-02-10")
            dlg.lot_qty_var.set("2")
            self.assertEqual(dlg._submit_lot(), "break")
            self.assertEqual(dlg.step, "confirm")
            self.assertEqual(calls, [])  # not saved until confirmation
            self.assertEqual(len(dlg.lots), 2)
            summary = dlg.confirm_summary_var.get()
            heading_texts = [str(w.cget("text")) for w in dlg.confirm_frame.winfo_children()
                             if isinstance(w, self.tk.Label)]
            self.assertIn("Confirm this is all the stock", heading_texts)
            self.assertIn("Barcode Inventory stock will update to match: Shelf 4", summary)
            self.assertIn("Backstock 0 · Total 4 units", summary)
            # Back returns to the lots step without saving.
            dlg._back_from_confirm()
            self.assertEqual(dlg.step, "lots")
            self.assertEqual(calls, [])
            dlg._show_step("confirm")
            # Confirm/Enter saves exactly once.
            self.assertEqual(dlg._on_return(), None)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "shelf")
            self.assertEqual([lot["quantity"] for lot in calls[0][1]], [2, 2])
        finally:
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass

    def test_inventory_check_dialog_zero_count_also_confirms(self):
        calls = []
        product = {"upc": "036000291452", "title": "Whole Milk", "source": "Dairy"}
        stock = {"total": 2, "shelf": 2, "backstock": 0}

        def on_complete(location, lots):
            calls.append((location, list(lots)))
            return True, []

        dlg = self.spoilage_app.InventoryCheckDialog(
            self.root, product, on_complete, stock=stock)
        try:
            self.root.update()
            dlg._choose_location("shelf")
            dlg.total_var.set("0")
            dlg._submit_total()
            self.assertEqual(dlg.step, "confirm")
            self.assertEqual(calls, [])
            summary = dlg.confirm_summary_var.get()
            self.assertIn("Counted: 0 unit(s) across 0 lot(s)", summary)
            self.assertIn("Shelf 0 · Backstock 0 · Total 0 units", summary)
            dlg._back_from_confirm()
            self.assertEqual(dlg.step, "total")
            self.assertEqual(calls, [])
            dlg._show_step("confirm")
            dlg._finish()
            self.assertEqual(calls, [("shelf", [])])
        finally:
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass

    def test_desktop_inventory_check_syncs_local_barcode_inventory_stock(self):
        make_stock_ref_db(Path(self.ref_dir) / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal"),
        ])
        self.app.catalog.reload()
        self.app.refresh_list()
        upc = "036000291452"
        self.app.store.replace_count_lots(upc, "shelf", [
            {"expiration_date": "2027-01-10", "quantity": 3},
        ], "Dairy", today=date.today())
        res = self.app._sync_inventory_stock(upc, "Dairy", log=False)
        self.assertTrue(res["updated"])
        con = sqlite3.connect(Path(self.ref_dir) / "dairy.db")
        try:
            row = con.execute(
                "SELECT shelf_stock, back_stock, quantity_on_hand FROM products WHERE upc = ?",
                (upc,)).fetchone()
        finally:
            con.close()
        self.assertEqual(row, (3, 0, 3))
        self.app.store.replace_count_lots(upc, "backstock", [
            {"expiration_date": "2027-02-10", "quantity": 2},
        ], "Dairy", today=date.today())
        res = self.app._sync_inventory_stock(upc, "Dairy", log=False)
        self.assertTrue(res["updated"])
        con = sqlite3.connect(Path(self.ref_dir) / "dairy.db")
        try:
            row = con.execute(
                "SELECT shelf_stock, back_stock, quantity_on_hand FROM products WHERE upc = ?",
                (upc,)).fetchone()
        finally:
            con.close()
        self.assertEqual(row, (3, 2, 5))

    def test_inventory_check_deeplink_prefills_from_barcode_override(self):
        make_stock_ref_db(Path(self.ref_dir) / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal"),
        ])
        self.app.catalog.reload()
        self.app.refresh_list()
        upc = "036000291452"
        captured = {}
        orig_dialog = self.spoilage_app.InventoryCheckDialog

        class StubDialog:
            def __init__(self, parent, product_arg, on_complete, stock=None, prefill=None):
                captured["product"] = product_arg
                captured["prefill"] = prefill
                captured["stock"] = stock
                self.product = product_arg
                self.location = "location"
                self.result = None

            def update_idletasks(self): pass
            def winfo_width(self): return 600
            def winfo_height(self): return 560
            def winfo_rootx(self): return 0
            def winfo_rooty(self): return 0
            def geometry(self, *a, **k): pass
            def grab_set(self): pass
            def wait_window(self): pass

        self.spoilage_app.InventoryCheckDialog = StubDialog
        try:
            self.app.open_inventory_check_deeplink(
                upc, shelf=7, backstock=2, total=9)
        finally:
            self.spoilage_app.InventoryCheckDialog = orig_dialog
        self.assertEqual(self.app.scan_mode, "inventory")
        self.assertEqual(captured["product"]["upc"], upc)
        self.assertEqual(captured["prefill"],
                         {"shelf": 7, "backstock": 2, "total": 9})
        # The real dialog prefills each location's total from the prefill.
        product = self.app.catalog.lookup(upc)
        stock = {"total": 0, "shelf": 0, "backstock": 0}
        dlg = self.spoilage_app.InventoryCheckDialog(
            self.root, product, lambda loc, lots: (True, {}), stock=stock,
            prefill={"shelf": 7, "backstock": 2, "total": 9})
        try:
            self.root.update()
            dlg._choose_location("shelf")
            self.assertEqual(dlg.total_var.get(), "7")
            dlg._back_to_location()
            dlg._choose_location("backstock")
            self.assertEqual(dlg.total_var.get(), "2")
            # Confirm summary advertises the prefill origin via its note.
            self.assertIn("Barcode Inventory audit override set stock to",
                          dlg.prefill_label.cget("text"))
            self.assertIn("Shelf 7 · Backstock 2 · Total 9 units",
                          dlg.prefill_label.cget("text"))
        finally:
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass

    def test_desktop_inventory_check_dialog_wiring_updates_barcode_db(self):
        make_stock_ref_db(Path(self.ref_dir) / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal"),
        ])
        self.app.catalog.reload()
        self.app.refresh_list()
        upc = "036000291452"
        product = self.app.catalog.lookup(upc)
        captured = {}
        orig_dialog = self.spoilage_app.InventoryCheckDialog

        class StubDialog:
            def __init__(self, parent, product_arg, on_complete, stock=None, prefill=None):
                captured["stock"] = stock
                captured["prefill"] = prefill
                captured["on_complete"] = on_complete
                self.product = product_arg
                self.location = "shelf"
                self.result = None

            def update_idletasks(self): pass
            def winfo_width(self): return 600
            def winfo_height(self): return 560
            def winfo_rootx(self): return 0
            def winfo_rooty(self): return 0
            def geometry(self, *a, **k): pass
            def grab_set(self): pass

            def wait_window(self):
                ok, payload = captured["on_complete"](
                    "shelf", [{"expiration_date": "2027-01-10", "quantity": 5}])
                self.result = payload if ok else None

        self.spoilage_app.InventoryCheckDialog = StubDialog
        try:
            self.app._open_inventory_check_dialog(product)
        finally:
            self.spoilage_app.InventoryCheckDialog = orig_dialog
        self.assertEqual(self.app.store.stock_by_location(upc),
                         {"total": 5, "shelf": 5, "backstock": 0})
        con = sqlite3.connect(Path(self.ref_dir) / "dairy.db")
        try:
            row = con.execute(
                "SELECT shelf_stock, back_stock, quantity_on_hand FROM products WHERE upc = ?",
                (upc,)).fetchone()
        finally:
            con.close()
        self.assertEqual(row, (5, 0, 5))

    def test_desktop_grouped_list_merges_shelf_backstock_same_date(self):
        make_stock_ref_db(Path(self.ref_dir) / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal"),
        ])
        self.app.catalog.reload()
        self.app._refresh_source_choices()
        upc = "036000291452"
        self.app.store.add_entry(upc, "2027-01-10", 4, "Dairy", location="shelf")
        back = self.app.store.add_entry(upc, "2027-01-10", 3, "Dairy",
                                        location="backstock")
        self.app.store.update_entry(back["id"], thrown_away=1)
        self.app.store.add_entry(upc, "2027-02-10", 2, "Dairy", location="shelf")
        self.app.store.set_entry_note(upc, "2027-01-10", "Rotate now")
        self.app.refresh_list()
        self.root.update()
        children = self.app.tree.get_children()
        self.assertEqual(len(children), 2)
        by_exp = {self.app.tree.item(k, "values")[1]: k for k in children}
        first = self.app.tree.item(by_exp["2027-01-10"], "values")
        self.assertEqual(first[2], upc)
        self.assertEqual(first[3], "Whole Milk")
        self.assertEqual(first[6], "6 (-1)")
        self.assertEqual(first[7], "S 4 · B 2")
        self.assertEqual(first[8], "Rotate now")
        second = self.app.tree.item(by_exp["2027-02-10"], "values")
        self.assertEqual(second[6], "2")
        self.assertEqual(second[7], "S 2 · B 0")
        # Selecting the merged row gives the group with both underlying lots.
        self.app.tree.selection_set(by_exp["2027-01-10"])
        self.root.update()
        group = self.app._selected_group()
        self.assertEqual(group["expiration_date"], "2027-01-10")
        self.assertEqual(len(group["lots"]), 2)

    def test_entry_details_dialog_lists_lots_and_saves_shared_note(self):
        make_stock_ref_db(Path(self.ref_dir) / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal"),
        ])
        self.app.catalog.reload()
        self.app._refresh_source_choices()
        upc = "036000291452"
        self.app.store.add_entry(upc, "2027-01-10", 4, "Dairy", location="shelf")
        self.app.store.add_entry(upc, "2027-01-10", 3, "Dairy", location="backstock")
        self.app.refresh_list()
        self.root.update()
        group = self.app._filtered_rows()[0]
        product = self.app.catalog.lookup(upc)
        calls = []

        def on_note(note):
            calls.append(note)
            return True, note

        dlg = self.spoilage_app.EntryDetailsDialog(
            self.root, group, product=product, on_save_note=on_note,
            can_write=True, can_delete=True)
        try:
            self.root.update()
            kids = dlg.lots_tree.get_children()
            self.assertEqual(len(kids), 2)
            locations = [dlg.lots_tree.item(k, "values")[0] for k in kids]
            self.assertEqual(locations, ["Shelf", "Backstock"])
            dlg.note_text.delete("1.0", "end")
            dlg.note_text.insert("1.0", "  Check dates  ")
            dlg._save_note()
            self.assertEqual(calls, ["Check dates"])
            self.assertTrue(dlg.note_dirty)
            self.assertIn("saved", dlg.note_status_var.get().lower())
            dlg.lots_tree.selection_set(kids[1])
            dlg._update_lot_buttons()
            self.assertEqual(str(dlg.edit_lot_btn.cget("state")), "normal")
            target_id = int(group["lots"][1]["id"])
            dlg._choose_lot_action("throw")
            self.assertEqual(dlg.action, ("throw", target_id))
        finally:
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass

        readonly = self.spoilage_app.EntryDetailsDialog(
            self.root, group, product=product, on_save_note=None,
            can_write=False, can_delete=False)
        try:
            self.root.update()
            self.assertEqual(str(readonly.note_text.cget("state")), "disabled")
            self.assertEqual(str(readonly.save_note_btn.cget("state")), "disabled")
            self.assertEqual(str(readonly.edit_lot_btn.cget("state")), "disabled")
            self.assertEqual(str(readonly.throw_lot_btn.cget("state")), "disabled")
            self.assertEqual(str(readonly.delete_lot_btn.cget("state")), "disabled")
        finally:
            try:
                if readonly.winfo_exists():
                    readonly.destroy()
            except Exception:
                pass

    def test_audit_stock_dialog_fields_and_validation(self):
        make_stock_ref_db(Path(self.ref_dir) / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal"),
        ])
        self.app.catalog.reload()
        upc = "036000291452"
        self.app.store.add_entry(upc, "2027-01-10", 4, "Dairy", location="shelf")
        self.app.store.add_entry(upc, "2027-01-10", 3, "Dairy", location="backstock")
        self.app.refresh_list()
        self.root.update()
        group = self.app._filtered_rows()[0]
        product = self.app.catalog.lookup(upc)
        calls = []

        def on_save(shelf, back):
            calls.append((shelf, back))
            return True, {"shelf": shelf, "backstock": back}

        dlg = self.spoilage_app.StockAuditDialog(self.root, product, group, on_save)
        try:
            self.root.update()
            self.assertEqual(dlg.shelf_var.get(), "4")
            self.assertEqual(dlg.back_var.get(), "3")
            dlg.shelf_var.set("many")
            self.assertEqual(dlg._submit(), "break")
            self.assertTrue(dlg.err_var.get())
            self.assertEqual(calls, [])
            dlg.shelf_var.set("2")
            dlg.back_var.set("6")
            self.assertEqual(dlg._submit(), "break")
            self.assertEqual(calls, [(2, 6)])
            self.assertEqual(dlg.result, {"shelf": 2, "backstock": 6})
        finally:
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass

    def test_desktop_audit_stock_admin_only_and_updates_local_inventory(self):
        make_stock_ref_db(Path(self.ref_dir) / "dairy.db", [
            ("036000291452", "Whole Milk", "Lactaid", "Milk", "1 gal"),
        ])
        self.app.catalog.reload()
        self.app._refresh_source_choices()
        upc = "036000291452"
        self.app.store.add_entry(upc, "2027-01-10", 4, "Dairy", location="shelf")
        self.app.store.add_entry(upc, "2027-01-10", 3, "Dairy", location="backstock")
        self.app.refresh_list()
        self.root.update()
        key = self.app.tree.get_children()[0]
        self.app.tree.selection_set(key)
        self.root.update()

        self.app.workflow_identity = {
            "user": {"id": 2, "username": "mgr1", "display_name": "Manager One", "role": "manager"},
            "permissions": {"canWriteSpoilage": True, "canDeleteSpoilage": True,
                            "canManageRecipients": False, "canSendReportEmail": False,
                            "canSyncWrite": False},
            "aisles_restricted": False, "aisles": [], "must_change_password": False,
        }
        self.app._apply_workflow_permissions()
        self.root.update()
        self.assertEqual(str(self.app.audit_btn.cget("state")), "disabled")
        orig_log = self.app._log
        logs = []
        self.app._log = logs.append
        try:
            self.app._audit_stock_selected()
        finally:
            self.app._log = orig_log
        self.assertTrue(any("only admin" in m for m in logs))
        self.assertEqual(self.app.store.list_entries()[0]["quantity"], 4)

        self.app.workflow_identity = {
            "user": {"id": 1, "username": "admin", "display_name": "Admin", "role": "admin"},
            "permissions": {"canWriteSpoilage": True, "canDeleteSpoilage": True,
                            "canManageRecipients": True, "canSendReportEmail": True,
                            "canSyncWrite": True},
            "aisles_restricted": False, "aisles": [], "must_change_password": False,
        }
        self.app._apply_workflow_permissions()
        self.root.update()
        self.assertEqual(str(self.app.audit_btn.cget("state")), "normal")

        captured = {}
        orig_dialog = self.spoilage_app.StockAuditDialog

        class StubDialog:
            def __init__(self, parent, product, group, on_save):
                captured["product"] = product
                captured["group"] = group
                captured["on_save"] = on_save
                self.result = None

            def update_idletasks(self): pass
            def winfo_width(self): return 560
            def winfo_height(self): return 390
            def winfo_rootx(self): return 0
            def winfo_rooty(self): return 0
            def geometry(self, *a, **k): pass
            def grab_set(self): pass

            def wait_window(self):
                ok, payload = captured["on_save"](2, 6)
                self.result = payload if ok else None

        self.spoilage_app.StockAuditDialog = StubDialog
        try:
            self.app._audit_stock_selected()
        finally:
            self.spoilage_app.StockAuditDialog = orig_dialog
        self.root.update()
        rows = sorted(
            (r["location"], r["quantity"], r["entry_mode"])
            for r in self.app.store.list_entries()
            if r["upc"] == upc and r["expiration_date"] == "2027-01-10")
        self.assertEqual(rows, [("backstock", 6, "inventory"),
                                ("shelf", 2, "inventory")])
        self.assertEqual(self.app.store.recent_edits(4)[0]["action"], "audit-stock")
        con = sqlite3.connect(Path(self.ref_dir) / "dairy.db")
        try:
            stock_row = con.execute(
                "SELECT shelf_stock, back_stock, quantity_on_hand FROM products WHERE upc = ?",
                (upc,)).fetchone()
        finally:
            con.close()
        self.assertEqual(stock_row, (2, 6, 8))

    def test_recipients_dialog_edits_time_and_frequency(self):
        captured = []

        def on_save(raw, send_time, frequency):
            captured.append((raw, send_time, frequency))
            return True, {"emails": raw.split(), "send_time": send_time,
                          "frequency": frequency}

        dlg = self.spoilage_app.RecipientsDialog(
            self.root, ["a@example.com", "b@example.com"], on_save,
            daily_time="06:30", frequency="every_3_days")
        try:
            self.assertEqual(dlg.time_var.get(), "06:30")
            self.assertEqual(dlg.freq_var.get(), "1x 3 days")
            dlg.text.delete("1.0", "end")
            dlg.text.insert("1.0", "one@example.com\ntwo@example.com")
            dlg.time_var.set("9:15")
            dlg.freq_var.set("2x a day")
            self.assertEqual(dlg._submit(), "break")
            self.assertEqual(captured,
                             [("one@example.com\ntwo@example.com", "09:15", "twice_daily")])
            self.assertEqual(dlg.result["frequency"], "twice_daily")
        finally:
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass

        bad = self.spoilage_app.RecipientsDialog(
            self.root, [], on_save, daily_time="07:00", frequency="daily")
        try:
            bad.time_var.set("25:00")
            self.assertEqual(bad._submit(), "break")
            self.assertTrue(bad.err_var.get())
            self.assertEqual(len(captured), 1)
        finally:
            try:
                if bad.winfo_exists():
                    bad.destroy()
            except Exception:
                pass


    def test_thrown_away_hidden_filter_and_trash_dialog_restore(self):
        app = self.app
        upc = "036000291452"
        entry = app.store.add_entry(upc, "2027-01-15", 3, "Dairy", location="shelf")
        app.refresh_list()
        self.assertTrue(app.tree.get_children())
        app.store.update_entry(entry["id"], thrown_away=3)
        app.refresh_list()
        self.assertEqual(app.tree.get_children(), ())
        self.assertIn("Show thrown away (1)", str(app.show_thrown_btn.cget("text")))
        self.assertFalse(app.show_thrown_var.get())
        app.show_thrown_var.set(True)
        app.refresh_list()
        self.assertEqual(len(app.tree.get_children()), 1)
        app.show_thrown_var.set(False)
        app.refresh_list()
        self.assertEqual(app.tree.get_children(), ())

        # Delete -> Trash button badge updates and dialog restores snapshot.
        self.assertTrue(app.store.delete_entry(entry["id"]))
        app.refresh_list()
        self.assertIn("(1)", str(app.trash_btn.cget("text")))
        restored = []
        dlg = self.spoilage_app.TrashDialog(
            self.root, app.store, app.catalog,
            on_restored=restored.append, can_restore=True)
        try:
            self.root.update()
            children = dlg.tree.get_children()
            self.assertEqual(len(children), 1)
            dlg.tree.selection_set(children[0])
            dlg._on_select()
            self.assertEqual(str(dlg.restore_btn.cget("state")), "normal")
            dlg._restore_selected()
            self.assertEqual(len(restored), 1)
            self.assertIn("Restored 1 entry", dlg.last_message)
            self.assertEqual(len(app.store.list_entries()), 1)
            self.assertEqual(app.store.trash_count(), 0)
            self.assertEqual(len(dlg.tree.get_children()), 0)
        finally:
            try:
                dlg.destroy()
            except Exception:
                pass
        app._after_trash_restored(restored[0])
        app.refresh_list()
        self.assertIn("Restored from Trash", app.log_text.get("1.0", "end"))
        self.assertNotIn("(1)", str(app.trash_btn.cget("text")))


class InventoryOverrideStockSyncTests(unittest.TestCase):
    def test_apply_inventory_override_preserves_dates_and_undoes(self):
        with tempfile.TemporaryDirectory() as td:
            store = sd.SpoilageStore(str(Path(td) / "spoilage.db"))
            try:
                upc = "000000000017"
                row = store.add_entry(
                    upc=upc, expiration_date="2027-01-10",
                    quantity=8, location="shelf", source_db="Dairy")
                store.conn.execute(
                    "UPDATE expirations SET thrown_away = 2 WHERE id = ?",
                    (int(row["id"]),))
                store.conn.commit()
                store.add_entry(upc=upc, expiration_date="2027-01-20",
                                quantity=1, location="shelf", source_db="Dairy")
                store.add_entry(upc=upc, expiration_date="2027-02-10",
                                quantity=5, location="backstock", source_db="Dairy")
                rows_before = [r for r in store.list_entries() if r["upc"] == upc]
                self.assertEqual(len(rows_before), 3)
                res = store.apply_inventory_override(upc, 5, 2, source_db="Dairy")
                self.assertTrue(res["changed"])
                self.assertEqual((res["shelf"], res["backstock"], res["total"]),
                                 (5, 2, 7))
                rows = [r for r in store.list_entries() if r["upc"] == upc]
                shelf = sum(r["quantity"] - r["thrown_away"] for r in rows
                            if r["location"] == "shelf")
                back = sum(r["quantity"] - r["thrown_away"] for r in rows
                           if r["location"] == "backstock")
                self.assertEqual((shelf, back, shelf + back), (5, 2, 7))
                self.assertEqual({r["expiration_date"] for r in rows},
                                 {"2027-01-10", "2027-01-20", "2027-02-10"})
                edits = store.recent_edits(limit=5)
                entry = next(e for e in edits if e["action"] == "inventory-override")
                ok, _msg = store.undo_history_entries([entry["id"]])
                self.assertTrue(ok)
                rows_restored = [r for r in store.list_entries() if r["upc"] == upc]
                self.assertEqual(
                    sum(r["quantity"] - r["thrown_away"] for r in rows_restored
                        if r["location"] == "shelf"), 7)
                self.assertEqual(
                    sum(r["quantity"] - r["thrown_away"] for r in rows_restored
                        if r["location"] == "backstock"), 5)
            finally:
                store.close()

    def test_apply_inventory_override_creates_placeholder_only_when_asked(self):
        with tempfile.TemporaryDirectory() as td:
            store = sd.SpoilageStore(str(Path(td) / "spoilage.db"))
            try:
                upc = "000000000024"
                skipped = store.apply_inventory_override(upc, 2, 1, create=False)
                self.assertTrue(skipped["skipped"])
                self.assertFalse(skipped["changed"])
                self.assertEqual([r for r in store.list_entries() if r["upc"] == upc], [])
                created = store.apply_inventory_override(
                    upc, 2, 1, source_db="Baking", create=True)
                self.assertTrue(created["changed"])
                rows = [r for r in store.list_entries() if r["upc"] == upc]
                self.assertEqual(len(rows), 2)
                self.assertEqual({r["expiration_date"] for r in rows},
                                 {sd.UNKNOWN_EXPIRY_DATE})
                self.assertEqual({r["note"] for r in rows},
                                 {sd.INVENTORY_OVERRIDE_NOTE})
                self.assertEqual(sum(r["quantity"] for r in rows), 3)
            finally:
                store.close()


    def test_daily_spoilage_marker_excluded_from_stock_override_and_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            store = sd.SpoilageStore(str(Path(td) / "spoilage.db"))
            try:
                upc = "000000000024"
                now = "2026-12-27T00:00:00+00:00"
                with store.conn:
                    store.conn.execute(
                        """INSERT INTO expirations(upc, expiration_date, quantity,
                               source_db, recorded_at, updated_at, location, entry_mode,
                               thrown_away, note, client_key)
                           VALUES(?, '2026-12-28', 2, 'Grocery', ?, ?, 'shelf',
                                  'delivery', 0, '', 'stock-lot-1')""",
                        (upc, now, now))
                    store.conn.execute(
                        """INSERT INTO expirations(upc, expiration_date, quantity,
                               source_db, recorded_at, updated_at, location, entry_mode,
                               thrown_away, note, client_key)
                           VALUES(?, '2026-12-26', 4, 'Grocery', ?, ?, 'shelf',
                                  'spoilage', 4, 'CoPOS daily movement spoilage', 'copos-dm-x')""",
                        (upc, now, now))
                rows = [r for r in store.list_entries() if r["upc"] == upc]
                self.assertEqual(len(rows), 2)
                res = store.apply_inventory_override(upc, 5, 0)
                self.assertTrue(res["changed"])
                rows = [r for r in store.list_entries() if r["upc"] == upc]
                marker = [r for r in rows if r.get("entry_mode") == "spoilage"]
                stock = [r for r in rows if r.get("entry_mode") != "spoilage"]
                self.assertEqual(len(marker), 1)
                self.assertEqual((marker[0]["quantity"], marker[0]["thrown_away"]), (4, 4))
                self.assertEqual(len(stock), 1)
                self.assertEqual(stock[0]["quantity"], 5)
                # Inventory-check location replacement also keeps the marker.
                store.replace_count_lots(upc, "shelf",
                                         [{"expiration_date": "2027-01-02", "quantity": 3}])
                rows = [r for r in store.list_entries() if r["upc"] == upc]
                self.assertEqual(len([r for r in rows if r.get("entry_mode") == "spoilage"]), 1)
                self.assertEqual(
                    sum(r["quantity"] - r["thrown_away"] for r in rows
                        if r.get("entry_mode") != "spoilage"), 3)
            finally:
                store.close()


class TestTrashCan(TempDirCase):
    def _store(self):
        return sd.SpoilageStore(self.tmp / "trash.db")

    def test_delete_moves_snapshot_to_trash_and_restore_revives_entry(self):
        store = self._store()
        try:
            entry = store.add_entry("036000291452", "2027-01-15", 5, "Dairy",
                                    location="shelf", today=date(2026, 12, 28))
            self.assertTrue(store.delete_entry(entry["id"]))
            self.assertIsNone(store.get_entry(entry["id"]))
            self.assertEqual(store.list_entries(), [])
            rows = store.list_trash()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["upc"], "036000291452")
            self.assertEqual(rows[0]["quantity"], 5)
            self.assertTrue(rows[0]["deleted_at"])
            self.assertEqual(rows[0]["days_left"], 14)
            self.assertEqual(store.trash_count(), 1)
            # Undo-style tombstone still exists while the entry is in Trash.
            key = rows[0]["client_key"]
            self.assertTrue(any(d["client_key"] == key
                                for d in store.list_sync_deleted()))
            restored, message = store.restore_trash(rows[0]["trash_id"])
            self.assertIsNotNone(restored, message)
            self.assertEqual(restored["id"], entry["id"])
            self.assertEqual(restored["quantity"], 5)
            self.assertEqual(store.list_trash(), [])
            self.assertIsNotNone(store.get_entry(entry["id"]))
            self.assertEqual(int(store.get_entry(entry["id"])["cloud_restore_pending"]), 1)
            self.assertFalse(any(d["client_key"] == key
                                 for d in store.list_sync_deleted()))
        finally:
            store.close()

    def test_trash_keeps_entries_13_days_and_purges_after_14(self):
        store = self._store()
        try:
            old = store.add_entry("036000291452", "2027-01-20", 2, "Dairy")
            recent = store.add_entry("012000161155", "2027-01-21", 3, "Chips")
            store.delete_entry(old["id"])
            store.delete_entry(recent["id"])
            now = datetime.now(timezone.utc)
            rows = store.list_trash()
            self.assertEqual(len(rows), 2)
            by_id = {int(r["id"]): r for r in rows}
            # 15 days old -> purged automatically by list_trash / app open.
            store.conn.execute(
                "UPDATE trash SET deleted_at = ? WHERE id = ?",
                ((now - timedelta(days=15)).isoformat(timespec="seconds"),
                 by_id[old["id"]]["trash_id"]))
            # 13 days old -> still restorable with a day left.
            store.conn.execute(
                "UPDATE trash SET deleted_at = ? WHERE id = ?",
                ((now - timedelta(days=13)).isoformat(timespec="seconds"),
                 by_id[recent["id"]]["trash_id"]))
            store.conn.commit()
            remaining = store.list_trash()
            self.assertEqual([int(r["id"]) for r in remaining], [recent["id"]])
            self.assertEqual(remaining[0]["days_left"], 1)
            self.assertIsNone(store.get_entry(old["id"]))
            restored, msg = store.restore_trash(remaining[0]["trash_id"])
            self.assertIsNotNone(restored, msg)
            self.assertEqual(restored["id"], recent["id"])
            self.assertEqual(store.trash_count(), 0)
        finally:
            store.close()

    def test_trash_restore_refuses_expired_or_already_active_snapshot(self):
        store = self._store()
        try:
            entry = store.add_entry("036000291452", "2027-01-25", 4, "Dairy")
            store.delete_entry(entry["id"])
            row = store.list_trash()[0]
            store.conn.execute(
                "UPDATE trash SET deleted_at = ? WHERE id = ?",
                ((datetime.now(timezone.utc) - timedelta(days=14, minutes=1)
                  ).isoformat(timespec="seconds"), row["trash_id"]))
            store.conn.commit()
            restored, msg = store.restore_trash(row["trash_id"])
            self.assertIsNone(restored)
            self.assertIn("14 days", msg or "")
            self.assertEqual(store.list_trash(), [])
            self.assertIsNone(store.get_entry(entry["id"]))

            entry2 = store.add_entry("012000161155", "2027-02-01", 1, "Chips")
            store.delete_entry(entry2["id"])
            row2 = store.list_trash()[0]
            # Re-add an active row with the same original id -> refuse overwrite.
            store.conn.execute(
                """INSERT INTO expirations(upc, expiration_date, quantity,
                       source_db, recorded_at, updated_at, location, client_key)
                   VALUES (?, ?, ?, ?, ?, ?, 'shelf', 'manual-active')""",
                (entry2["upc"], entry2["expiration_date"], 1, entry2["source_db"],
                 sd.now_iso(), sd.now_iso()))
            store.conn.execute("UPDATE expirations SET id = ? WHERE client_key = 'manual-active'",
                               (entry2["id"],))
            store.conn.commit()
            self.assertIsNotNone(store.get_entry(entry2["id"]))
            restored2, msg2 = store.restore_trash(row2["trash_id"])
            self.assertIsNone(restored2)
            self.assertIn("already active", msg2 or "")
            self.assertEqual(len(store.list_trash()), 1)
        finally:
            store.close()

    def test_cloud_tombstone_captures_local_row_in_trash_and_excludes_non_trash(self):
        store = self._store()
        try:
            entry = store.add_entry("036000291452", "2027-02-10", 6, "Dairy",
                                    location="shelf")
            stamp = "2026-12-27T10:00:00+00:00"
            store.conn.execute(
                "UPDATE expirations SET cloud_id = 777 WHERE id = ?", (entry["id"],))
            store.conn.commit()
            self.assertTrue(store.remove_cloud_deleted(
                cloud_id=777, client_key=entry["client_key"], deleted_at=stamp))
            self.assertIsNone(store.get_entry(entry["id"]))
            rows = store.list_trash()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["deleted_at"], stamp)
            self.assertEqual(rows[0]["quantity"], 6)
            self.assertEqual(rows[0]["cloud_id"], 777)
            restored, msg = store.restore_trash(rows[0]["trash_id"])
            self.assertIsNotNone(restored, msg)
            self.assertEqual(int(restored["cloud_restore_pending"]), 1)

            # A tombstone without deleted_at (audit/lot replacement) is not Trash.
            entry2 = store.add_entry("012000161155", "2027-02-11", 3, "Chips",
                                     location="shelf")
            store.replace_count_lots("012000161155", "shelf",
                                     [{"expiration_date": "2027-03-01", "quantity": 2}])
            tombstones = [d for d in store.list_sync_deleted()
                          if d["client_key"] == entry2["client_key"]]
            self.assertEqual(len(tombstones), 1)
            self.assertEqual(store.trash_deleted_at(
                client_key=entry2["client_key"]), "")
            self.assertEqual(len(store.list_trash()), 0)
        finally:
            store.close()

    def test_undo_delete_clears_matching_trash_snapshot(self):
        store = self._store()
        try:
            entry = store.add_entry("036000291452", "2027-02-15", 4, "Dairy")
            store.delete_entry(entry["id"])
            self.assertEqual(len(store.list_trash()), 1)
            delete = next(x for x in store.recent_edits(10) if x["action"] == "delete")
            ok, msg = store.undo_history_entry(delete["id"])
            self.assertTrue(ok, msg)
            self.assertIsNotNone(store.get_entry(entry["id"]))
            self.assertEqual(len(store.list_trash()), 0)
        finally:
            store.close()


class InventoryLinkTests(unittest.TestCase):
    def test_launch_inventory_add_builds_prefilled_command(self):
        import inventory_link
        with tempfile.TemporaryDirectory(prefix="invlink-") as tmp:
            app = Path(tmp) / "scanner_app.py"
            app.write_text("# stub", encoding="utf-8")
            calls = []
            def fake_popen(args, **kwargs):
                calls.append((args, kwargs))
                return object()
            ok, msg = inventory_link.launch_inventory_add("012000161555", app_path=app, popen=fake_popen)
            self.assertTrue(ok, msg)
            self.assertEqual(calls[0][0][1:], [str(app), "--add-upc", "012000161555"])
            self.assertTrue(calls[0][1]["start_new_session"])
            ok, msg = inventory_link.launch_inventory_add("abc", app_path=app, popen=fake_popen)
            self.assertFalse(ok)
            ok, msg = inventory_link.launch_inventory_add("012000161555", app_path=Path(tmp) / "missing.py",
                                                           popen=fake_popen)
            self.assertFalse(ok)
            self.assertIn("not found", msg)


if __name__ == "__main__":
    unittest.main()
