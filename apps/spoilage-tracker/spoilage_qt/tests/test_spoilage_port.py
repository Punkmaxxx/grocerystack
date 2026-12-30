#!/usr/bin/env python3
"""Offline (Qt offscreen) tests for the PySide6 Spoilage Tracker prototype."""
from __future__ import annotations

import csv
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent
REPO_ROOT = APP_DIR.parent
for _p in (str(APP_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QDialog

from tracker_bridge import sd, sm, ss
from models import (
    COL_INDEX,
    COLUMNS,
    ExpiryTableModel,
    display_values,
    format_logged,
    sort_rows,
)
from dialogs import (
    EntryDetailsDialog,
    ExpiryDialog,
    InventoryCheckDialog,
    RecipientsDialog,
    ReportDialog,
    ShortDateWarningDialog,
    StockAuditDialog,
    ThrowawayDialog,
    UndoHistoryDialog,
)
import app as app_module
from app import SpoilageMainWindow
from suiteqt.theme import apply_theme

APP = QApplication.instance() or QApplication([])
apply_theme(APP)
TODAY = date.today()

MILK_UPC = "036000291452"
CHIPS_UPC = "012000161155"


def make_stock_ref_db(path: Path, rows: list[tuple]) -> None:
    """Minimal barcode-inventory-style products DB with stock split fields."""
    con = sqlite3.connect(str(path))
    con.execute(
        """CREATE TABLE products (
               upc TEXT PRIMARY KEY, title TEXT DEFAULT '', brand TEXT DEFAULT '',
               category TEXT DEFAULT '', size TEXT DEFAULT '',
               lookup_status TEXT DEFAULT 'found',
               shelf_stock INTEGER DEFAULT 0, back_stock INTEGER DEFAULT 0,
               quantity_on_hand INTEGER DEFAULT 0,
               updated_at TEXT DEFAULT '', updated_by TEXT DEFAULT '',
               rev INTEGER DEFAULT 0)"""
    )
    con.executemany(
        "INSERT INTO products (upc, title, brand, category, size, lookup_status,"
        " shelf_stock, back_stock, quantity_on_hand) VALUES (?, ?, ?, ?, ?, 'found', 0, 0, 0)",
        rows,
    )
    con.commit()
    con.close()


def ref_stock(db_path: Path, upc: str):
    con = sqlite3.connect(str(db_path))
    try:
        return con.execute(
            "SELECT shelf_stock, back_stock, quantity_on_hand, updated_by "
            "FROM products WHERE upc = ?", (upc,)).fetchone()
    finally:
        con.close()


def product_for(upc: str, title: str = "Whole Milk", source: str = "Dairy") -> dict:
    return {"upc": upc, "title": title, "brand": "Lactaid", "category": "Milk",
            "size": "1 gal", "source": source}


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="spoilage-qt-test-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def make_env(self):
        ref = self.tmp / "databases"
        ref.mkdir(exist_ok=True)
        make_stock_ref_db(ref / "dairy.db", [
            (MILK_UPC, "Whole Milk", "Lactaid", "Milk", "1 gal"),
            (CHIPS_UPC, "Sea Salt Chips", "Kettle", "Chips & Crisps", "5 oz"),
        ])
        (ref / "order.json").write_text(json.dumps(["Dairy"]), encoding="utf-8")
        store_path = self.tmp / "spoilage.db"
        return ref, store_path


# ── model / helpers ──────────────────────────────────────────────────
class ModelTests(unittest.TestCase):
    def _group(self, **over):
        group = {
            "key": f"{MILK_UPC}|2026-12-22", "id": 1, "ids": [1],
            "upc": MILK_UPC, "expiration_date": "2026-12-22", "title": "Whole Milk",
            "brand": "Lactaid", "category": "Milk", "size": "1 gal", "source_db": "Dairy",
            "status": "Today", "level": "today", "days_until": 0,
            "lots": [], "shelf_remaining": 3, "backstock_remaining": 2,
            "quantity": 6, "thrown_away": 1, "remaining_quantity": 5,
            "note": "rotate  first", "recorded_at": "2026-12-20T14:05:00+00:00",
            "updated_at": "2026-12-20T14:05:00+00:00",
        }
        group.update(over)
        return group

    def test_columns_match_tk_app_shape(self):
        self.assertEqual(len(COLUMNS), 11)
        keys = [c[0] for c in COLUMNS]
        self.assertEqual(keys, ["status", "expires", "upc", "title", "brand",
                                "category", "stock", "shelfback", "note",
                                "source", "logged"])

    def test_display_values(self):
        vals = display_values(self._group())
        self.assertEqual(vals[COL_INDEX["status"]], "Today")
        self.assertEqual(vals[COL_INDEX["expires"]], "2026-12-22")
        self.assertEqual(vals[COL_INDEX["title"]], "Whole Milk")
        self.assertEqual(vals[COL_INDEX["stock"]], "5 (-1)")
        self.assertEqual(vals[COL_INDEX["shelfback"]], "S 3 · B 2")
        self.assertEqual(vals[COL_INDEX["note"]], "rotate first")
        self.assertEqual(vals[COL_INDEX["source"]], "Dairy")

    def test_model_roles_colors_and_strikeout(self):
        expired = self._group(
            key="a|1", id=2, ids=[2], expiration_date="2026-12-19",
            status="Expired", level="expired", days_until=-3, thrown_away=0)
        rows = [self._group(), expired]
        model = ExpiryTableModel(rows)
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual(model.columnCount(), 11)
        st_idx = model.index(0, COL_INDEX["status"])
        self.assertEqual(model.data(st_idx, Qt.ItemDataRole.BackgroundRole), QColor("#FFE0E0"))
        self.assertEqual(model.data(st_idx, Qt.ItemDataRole.ForegroundRole), QColor("#991B1B"))
        font = model.data(st_idx, Qt.ItemDataRole.FontRole)
        self.assertTrue(font.strikeOut())
        self.assertEqual(model.data(model.index(0, 0), Qt.ItemDataRole.DisplayRole), "Today")
        exp_idx = model.index(1, COL_INDEX["stock"])
        self.assertEqual(model.data(exp_idx, Qt.ItemDataRole.BackgroundRole), QColor("#FFD6D6"))
        self.assertEqual(model.data(exp_idx, Qt.ItemDataRole.ForegroundRole), QColor("#8B0000"))
        align = model.data(exp_idx, Qt.ItemDataRole.TextAlignmentRole)
        self.assertTrue(int(align) & int(Qt.AlignmentFlag.AlignRight))
        # thrown-away row -> stock text carries the (-n) marker
        self.assertEqual(model.data(model.index(0, COL_INDEX["stock"]),
                                    Qt.ItemDataRole.DisplayRole), "5 (-1)")
        self.assertEqual(model.headerData(0, Qt.Orientation.Horizontal), "Status")

    def test_sort_rows_matches_tk_semantics(self):
        rows = [
            self._group(key="a", expiration_date="2026-12-25", title="Bread"),
            self._group(key="b", expiration_date="2026-12-20", title="apples"),
            self._group(key="c", expiration_date="2026-12-22", title="Milk"),
        ]
        by_exp = [r["key"] for r in sort_rows(rows, "expires")]
        self.assertEqual(by_exp, ["b", "c", "a"])
        by_title = [r["key"] for r in sort_rows(rows, "title")]
        self.assertEqual(by_title, ["b", "a", "c"])  # case-insensitive
        desc = [r["key"] for r in sort_rows(rows, "expires", descending=True)]
        self.assertEqual(desc, ["a", "c", "b"])
        by_stock = [r["key"] for r in sort_rows(rows, "stock")]
        self.assertEqual(len(by_stock), 3)

    def test_format_logged(self):
        self.assertEqual(format_logged(""), "")
        self.assertRegex(format_logged("2026-12-20T14:05:00+00:00"), r"^\d\d-\d\d \d\d:\d\d$")


# ── dialog tests (no modal exec; call the handlers directly) ─────────
class DialogTests(TempDirCase):
    def test_expiry_dialog_parses_and_submits(self):
        calls = []

        def on_save(d, shelf, back):
            calls.append((d, shelf, back))
            return True, {"expiration_date": d, "shelf": shelf, "backstock": back,
                          "upc": MILK_UPC}

        dlg = ExpiryDialog(None, product_for(MILK_UPC), on_save,
                           stock={"total": 5, "shelf": 3, "backstock": 2})
        self.assertFalse(hasattr(dlg, "location_combo"))
        self.assertEqual(dlg.windowTitle().split(" — ")[0], "Log delivery")
        dlg.date_edit.setText("01/15/2027")
        dlg.shelf_edit.setText("4")
        dlg.back_edit.setText("6")
        self.assertIn("after this delivery: Shelf 7 · Backstock 8 · Total 15 units",
                      dlg.stock_hint.text())
        dlg._submit()
        self.assertEqual(calls, [("2027-01-15", 4, 6)])
        self.assertEqual((dlg.result["shelf"], dlg.result["backstock"]), (4, 6))

    def test_expiry_dialog_validation_and_callback_error(self):
        calls = []
        dlg = ExpiryDialog(None, product_for(MILK_UPC),
                           lambda d, s, b: (calls.append((d, s, b)) or (True, {"ok": True})))
        dlg.date_edit.setText("not-a-date")
        dlg.shelf_edit.setText("4")
        dlg.back_edit.setText("6")
        dlg._submit()
        self.assertEqual(calls, [])
        self.assertTrue(dlg.err_label.text())

        dlg.date_edit.setText("2027-01-15")
        dlg.shelf_edit.setText("many")
        dlg._submit()
        self.assertIn("Shelf stock must be a whole number", dlg.err_label.text())
        self.assertEqual(calls, [])
        dlg.shelf_edit.setText("")
        dlg.back_edit.setText("")
        dlg._submit()
        self.assertIn("Enter shelf stock or backstock units", dlg.err_label.text())
        self.assertEqual(calls, [])
        dlg.shelf_edit.setText("0")
        dlg.back_edit.setText("3")
        dlg._submit()
        self.assertEqual(calls, [("2027-01-15", 0, 3)])

        def failing(d, s, b):
            return False, "You already logged this one."

        dlg2 = ExpiryDialog(None, product_for(MILK_UPC), failing)
        dlg2.date_edit.setText("2027-01-15")
        dlg2.shelf_edit.setText("0")
        dlg2.back_edit.setText("3")
        dlg2._submit()
        self.assertEqual(dlg2.err_label.text(), "You already logged this one.")
        self.assertIsNone(dlg2.result)

    def test_short_date_warning_dialog_and_confirm_gate(self):
        from PySide6.QtWidgets import QLabel
        warn = ShortDateWarningDialog()
        labels = [w.text() for w in warn.findChildren(QLabel)]
        self.assertIn(sd.SHORT_DATE_WARNING, labels)
        self.assertIn("#FEE2E2", warn.styleSheet())
        self.assertIn("#DC2626", warn.styleSheet())
        self.assertEqual(warn.windowTitle(), "SHORT-DATED DELIVERY WARNING")
        warn.close()

        calls = []
        short_date = (TODAY + timedelta(days=8)).isoformat()
        dlg = ExpiryDialog(None, product_for(MILK_UPC),
                           lambda d, s, b: (calls.append((d, s, b)) or (True, {"ok": True})))
        dlg.date_edit.setText(short_date)
        dlg.shelf_edit.setText("2")
        dlg.back_edit.setText("1")
        with patch("dialogs.confirm_short_date", return_value=False) as confirm:
            dlg._submit()
            self.assertEqual(confirm.call_count, 1)
            self.assertEqual(calls, [])
            self.assertIsNone(dlg.result)
        with patch("dialogs.confirm_short_date", return_value=True):
            dlg._submit()
            self.assertEqual(calls, [(short_date, 2, 1)])
        # 9 days out does not show the warning
        calls.clear()
        dlg9 = ExpiryDialog(None, product_for(MILK_UPC),
                            lambda d, s, b: (calls.append((d, s, b)) or (True, {"ok": True})))
        dlg9.date_edit.setText((TODAY + timedelta(days=9)).isoformat())
        dlg9.shelf_edit.setText("1")
        dlg9.back_edit.setText("0")
        with patch("dialogs.confirm_short_date") as confirm:
            dlg9._submit()
            confirm.assert_not_called()
            self.assertEqual(len(calls), 1)

    def test_expiry_dialog_edit_keeps_single_qty_location(self):
        calls = []
        entry = {"id": 4, "expiration_date": "2027-01-10", "quantity": 5,
                 "location": "shelf", "upc": MILK_UPC}
        dlg = ExpiryDialog(None, product_for(MILK_UPC),
                           lambda d, q, loc: (calls.append((d, q, loc)) or
                                              (True, {"quantity": q, "location": loc})),
                           entry=entry, stock={"total": 5, "shelf": 5, "backstock": 0})
        self.assertFalse(hasattr(dlg, "shelf_edit"))
        dlg.qty_edit.setText("7")
        dlg.location_combo.setCurrentText("Backstock")
        dlg._submit()
        self.assertEqual(calls, [("2027-01-10", 7, "backstock")])
        self.assertEqual(dlg.result["location"], "backstock")

    def test_throwaway_dialog(self):
        calls = []
        entry = {"id": 4, "upc": MILK_UPC, "quantity": 5, "thrown_away": 0,
                 "expiration_date": "2027-01-10"}
        dlg = ThrowawayDialog(None, product_for(MILK_UPC), entry,
                              lambda units: (calls.append(units) or (True, {"thrown_away": units})))
        self.assertEqual(dlg.qty_spin.maximum(), 5)
        self.assertEqual(dlg.qty_spin.value(), 5)
        dlg.qty_spin.setValue(2)
        dlg._submit()
        self.assertEqual(calls, [2])
        self.assertEqual(dlg.result["thrown_away"], 2)

    def test_stock_audit_dialog(self):
        calls = []
        group = {"upc": MILK_UPC, "expiration_date": "2027-01-10",
                 "shelf_remaining": 2, "backstock_remaining": 1,
                 "title": "Whole Milk"}
        dlg = StockAuditDialog(None, product_for(MILK_UPC), group,
                               lambda s, b: (calls.append((s, b)) or (True, {"ok": True})))
        dlg.shelf_spin.setValue(4)
        dlg.back_spin.setValue(3)
        self.assertIn("Shelf 4 · Backstock 3 · Total 7 units", dlg.result_label.text())
        dlg._submit()
        self.assertEqual(calls, [(4, 3)])
        self.assertEqual(dlg.result, {"ok": True})

    def test_inventory_check_wizard_full_flow(self):
        calls = []

        def on_complete(location, lots):
            calls.append((location, lots))
            return True, [{"upc": MILK_UPC, "location": location}]

        dlg = InventoryCheckDialog(
            None, product_for(MILK_UPC), on_complete,
            stock={"total": 1, "shelf": 0, "backstock": 1})
        self.assertEqual(dlg.step, "location")
        dlg._choose_location("shelf")
        self.assertEqual(dlg.step, "total")
        dlg.total_edit.setText("5")
        dlg._submit_total()
        self.assertEqual(dlg.step, "lots")
        dlg.date_edit.setText("01/05/2027")
        dlg.lot_qty_edit.setText("3")
        dlg._submit_lot()
        self.assertEqual((dlg.assigned, len(dlg.lots)), (3, 1))
        # over-assigning is rejected
        dlg.date_edit.setText("2027-01-08")
        dlg.lot_qty_edit.setText("3")
        dlg._submit_lot()
        self.assertIn("Only 2 unit(s) remain", dlg.err_label.text())
        self.assertEqual(len(dlg.lots), 1)
        dlg.lot_qty_edit.setText("2")
        dlg._submit_lot()
        self.assertEqual(dlg.step, "confirm")
        summary = dlg.confirm_summary.text()
        self.assertIn("Location: Shelf stock", summary)
        self.assertIn("Counted: 5 unit(s) across 2 lot(s)", summary)
        self.assertIn("2027-01-05 — 3 units", summary)
        self.assertIn("Shelf 5 · Backstock 1 · Total 6 units", summary)
        dlg._finish()
        self.assertEqual(calls[0][0], "shelf")
        self.assertEqual(calls[0][1], [
            {"expiration_date": "2027-01-05", "quantity": 3},
            {"expiration_date": "2027-01-08", "quantity": 2},
        ])
        self.assertEqual(dlg.result, [{"upc": MILK_UPC, "location": "shelf"}])

    def test_inventory_check_zero_count_and_back_and_remove(self):
        calls = []
        dlg = InventoryCheckDialog(
            None, product_for(MILK_UPC),
            lambda loc, lots: (calls.append((loc, list(lots))) or (True, "zero")))
        dlg._choose_location("backstock")
        dlg.total_edit.setText("abc")
        dlg._submit_total()
        self.assertIn("whole number", dlg.err_label.text())
        self.assertEqual(dlg.step, "total")
        dlg.total_edit.setText("0")
        dlg._submit_total()
        self.assertEqual(dlg.step, "confirm")
        self.assertIn("No lots — 0 units counted", dlg.confirm_summary.text())
        dlg._back_from_confirm()
        self.assertEqual(dlg.step, "total")
        dlg.total_edit.setText("2")
        dlg._submit_total()
        dlg.date_edit.setText("2027-03-01")
        dlg.lot_qty_edit.setText("2")
        dlg._submit_lot()
        self.assertEqual(dlg.step, "confirm")
        dlg._back_from_confirm()
        self.assertEqual(dlg.step, "lots")
        dlg._remove_last()
        self.assertEqual((dlg.assigned, dlg.lots), (0, []))
        self.assertFalse(dlg.remove_btn.isEnabled())
        dlg._finish()
        self.assertEqual(calls, [("backstock", [])])

    def test_inventory_check_prefill_and_error(self):
        captured = {}
        dlg = InventoryCheckDialog(
            None, product_for(MILK_UPC),
            lambda loc, lots: (False, "conflict on stock"),  # always fails
            prefill={"shelf": 7, "backstock": 2, "total": 9})
        dlg._choose_location("shelf")
        self.assertEqual(dlg.total_edit.text(), "7")
        dlg._submit_total()
        dlg.date_edit.setText("2027-04-01")
        dlg.lot_qty_edit.setText("7")
        dlg._submit_lot()
        self.assertEqual(dlg.step, "confirm")
        dlg._finish()
        self.assertEqual(dlg.err_label.text(), "conflict on stock")
        self.assertIsNone(dlg.result)
        captured["ok"] = True

    def test_entry_details_lot_action_and_note(self):
        group = {
            "key": f"{MILK_UPC}|2027-01-10", "upc": MILK_UPC,
            "expiration_date": "2027-01-10", "title": "Whole Milk",
            "status": "OK", "shelf_remaining": 3, "backstock_remaining": 2,
            "remaining_quantity": 5, "thrown_away": 0, "note": "old note",
            "lots": [
                {"id": 101, "location": "shelf", "quantity": 3, "thrown_away": 0,
                 "remaining_quantity": 3, "entry_mode": "delivery",
                 "recorded_at": "2026-12-20T10:00:00+00:00"},
                {"id": 102, "location": "backstock", "quantity": 2, "thrown_away": 0,
                 "remaining_quantity": 2, "entry_mode": "delivery",
                 "recorded_at": "2026-12-20T10:05:00+00:00"},
            ],
        }

        dlg = EntryDetailsDialog(None, group, product=product_for(MILK_UPC),
                                 on_save_note=lambda note: (True, note))
        self.assertEqual(dlg.lots_table.rowCount(), 2)
        self.assertEqual(dlg._selected_lot_id(), 101)
        dlg.lots_table.selectRow(1)
        self.assertEqual(dlg._selected_lot_id(), 102)
        dlg._save_note()
        self.assertEqual(dlg.note_dirty, True)
        self.assertEqual(group["note"], "old note")  # no edit yet -> unchanged
        self.assertEqual(dlg.note_status.text(), "Note saved ✓")

        # note edit path on a fresh dialog
        group2 = dict(group, note="old note")
        dlg2 = EntryDetailsDialog(None, group2, product=product_for(MILK_UPC),
                                  on_save_note=lambda note: (True, note))
        dlg2.note_edit.setPlainText("  Check date — rotate  ")
        dlg2._save_note()
        self.assertEqual(group2["note"], "Check date — rotate")
        self.assertEqual(dlg2.result, {"note": "Check date — rotate"})

        # lot action closes and reports (action, lot_id)
        dlg3 = EntryDetailsDialog(None, dict(group, note=""), product=product_for(MILK_UPC),
                                  on_save_note=lambda note: (True, note))
        dlg3._choose_lot_action("throw")
        self.assertEqual(dlg3.action, ("throw", 101))

        # read-only / no-delete permissions
        dlg4 = EntryDetailsDialog(None, dict(group, note=""), on_save_note=None,
                                  can_write=False, can_delete=False)
        self.assertTrue(dlg4.note_edit.isReadOnly())
        self.assertFalse(dlg4.save_note_btn.isEnabled())
        self.assertFalse(dlg4.delete_lot_btn.isEnabled())

    def test_undo_history_dialog_undoes_selected(self):
        store = sd.SpoilageStore(self.tmp / "undo.db")
        try:
            rec = store.add_entry(MILK_UPC, "2027-01-10", 3, "Dairy",
                                  today=TODAY, location="shelf")
            store.update_entry(rec["id"], thrown_away=1)
            self.assertEqual(store.get_entry(rec["id"])["thrown_away"], 1)
            seen = []
            dlg = UndoHistoryDialog(None, store,
                                    on_undone=lambda ok, msg: seen.append((ok, msg)))
            self.assertGreaterEqual(dlg.tree.rowCount(), 1)
            dlg.tree.selectRow(0)
            self.assertTrue(dlg.undo_btn.isEnabled())
            dlg._undo_selected()
            self.assertTrue(seen and seen[0][0] is True)
            self.assertTrue(seen[0][1])
            self.assertEqual(seen[0][1], dlg.last_message)
            # latest edit (throw away) reverted
            self.assertEqual(store.get_entry(rec["id"])["thrown_away"], 0)
        finally:
            store.close()

    def test_report_dialog_copy(self):
        text = "Spoilage report\n2 items expiring"
        dlg = ReportDialog(None, text, subtitle="2 items")
        self.assertEqual(dlg.report.toPlainText(), text)
        dlg._copy()
        self.assertEqual(QApplication.clipboard().text(), text)
        self.assertEqual(dlg.copy_status.text(), "Copied ✓")


    def test_recipients_dialog_parse_and_validate(self):
        calls = []

        def on_save(raw, send_time, frequency):
            calls.append((raw, send_time, frequency))
            return True, {"emails": ["a@example.com", "b@example.com"],
                          "send_time": send_time, "frequency": frequency}

        dlg = RecipientsDialog(None, ["a@example.com"], on_save,
                               daily_time="07:00", frequency="daily")
        dlg.emails_edit.setPlainText("a@example.com\nb@example.com")
        dlg.time_edit.setText("6:45")
        dlg.freq_combo.setCurrentText("1x week")
        dlg._submit()
        self.assertEqual(calls, [("a@example.com\nb@example.com", "06:45", "weekly")])
        self.assertEqual(dlg.result["send_time"], "06:45")

        dlg2 = RecipientsDialog(None, [], on_save)
        dlg2.time_edit.setText("25:99")
        dlg2._submit()
        self.assertTrue(dlg2.err_label.text())
        self.assertEqual(len(calls), 1)
        self.assertIsNone(dlg2.result)

        dlg3 = RecipientsDialog(None, [], lambda raw, t, f: (False, "disk full"))
        dlg3.time_edit.setText("08:00")
        dlg3.freq_combo.setCurrentText("1x a day")
        dlg3._submit()
        self.assertEqual(dlg3.err_label.text(), "disk full")
        self.assertIsNone(dlg3.result)

# ── main window tests ────────────────────────────────────────────────
class MainWindowTests(TempDirCase):
    def setUp(self):
        super().setUp()
        self.ref, self.store_path = self.make_env()
        self.win = SpoilageMainWindow(
            store_path=self.store_path, reference_dir=self.ref, parity=True,
            auto_timer=False,
            mail_config_path=self.tmp / "mail.json",
            sync_config_path=self.tmp / "sync.json",
            workflow_session_path=self.tmp / "workflow.json")
        self.prod_milk = self.win.catalog.lookup(MILK_UPC)
        self.prod_chips = self.win.catalog.lookup(CHIPS_UPC)

    def tearDown(self):
        try:
            self.win.close()
        except Exception:
            pass
        super().tearDown()

    def test_save_delivery_entry_dual_split_and_parity(self):
        win = self.win
        ok, saved = win.save_delivery_entry(self.prod_milk, "2027-01-10", 4, 6)
        self.assertTrue(ok)
        self.assertEqual(len(saved["entries"]), 2)
        self.assertEqual(saved["quantity"], 10)
        self.assertEqual((saved["shelf_quantity"], saved["backstock_quantity"]), (4, 6))
        entries = sorted(win.store.list_entries(), key=lambda e: e["location"])
        self.assertEqual([(e["location"], e["quantity"], e["entry_mode"]) for e in entries],
                         [("backstock", 6, "delivery"), ("shelf", 4, "delivery")])
        self.assertEqual(win.store.stock_by_location(MILK_UPC),
                         {"total": 10, "shelf": 4, "backstock": 6})
        res = win._sync_inventory_stock(MILK_UPC, "Dairy", log=True)
        self.assertTrue(res["updated"])
        self.assertEqual(ref_stock(self.ref / "dairy.db", MILK_UPC), (4, 6, 10, "Spoilage Tracker"))
        # zero on one side only creates that location's lot
        ok2, saved2 = win.save_delivery_entry(self.prod_chips, "2027-02-01", 0, 5)
        self.assertTrue(ok2)
        self.assertEqual(len(saved2["entries"]), 1)
        self.assertEqual(saved2["entries"][0]["location"], "backstock")
        rows = [e for e in win.store.list_entries() if e["upc"] == CHIPS_UPC]
        self.assertEqual([(e["location"], e["quantity"]) for e in rows], [("backstock", 5)])
        self.assertFalse(win.save_delivery_entry(self.prod_chips, "2027-02-01", 0, 0)[0])

    def test_short_date_flag_label_and_task_hook(self):
        win = self.win
        short_date = (TODAY + timedelta(days=2)).isoformat()
        ok, saved = win.save_delivery_entry(self.prod_milk, short_date, 2, 1)
        self.assertTrue(ok)
        self.assertTrue(all(int(e.get("short_dated") or 0) for e in saved["entries"]))
        win.refresh_list()
        self.assertFalse(win.short_date_label.isHidden())
        self.assertIn("SHORT-DATED DELIVERY", win.short_date_label.text())
        self.assertIn("CONTACT VENDOR FOR CREDIT", win.short_date_label.text())

        with patch.object(ss, "load_sync_config", return_value=ss.SyncConfig(enabled=False)), \
                patch.object(ss, "create_short_date_task_cloud",
                             return_value={"title": sd.SHORT_DATE_TASK_TITLE, "db_slug": "dairy"}) as create:
            logs = []
            win._log = logs.append
            task = win._create_short_date_task(self.prod_milk, saved)
        self.assertEqual(task["db_slug"], "dairy")
        info = create.call_args.args[0]
        self.assertEqual(info["upc"], MILK_UPC)
        self.assertEqual(info["expiration_date"], short_date)
        self.assertEqual((info["shelf"], info["backstock"], info["quantity"]), (2, 1, 3))
        self.assertEqual(info["source_db"], "Dairy")
        self.assertTrue(any("Urgent short-dated task created" in m for m in logs))

        # _open_entry_dialog triggers the task hook when the saved entry is short-dated.
        called = []

        class FakeExpiry:
            def __init__(self, parent, product, on_save, entry=None, stock=None):
                self.result = {"entries": [{"short_dated": 1}], "id": 99,
                               "upc": MILK_UPC, "source_db": "Dairy",
                               "expiration_date": short_date, "quantity": 3,
                               "shelf_quantity": 2, "backstock_quantity": 1}
            def exec(self):
                return QDialog.DialogCode.Accepted

        orig_task = win._create_short_date_task
        win._create_short_date_task = lambda product, saved_arg: called.append((product, saved_arg))
        with patch.object(app_module, "ExpiryDialog", FakeExpiry):
            try:
                win._open_entry_dialog(self.prod_milk)
            finally:
                win._create_short_date_task = orig_task
        self.assertEqual(len(called), 1)
        self.assertEqual(called[0][1]["expiration_date"], short_date)

    def test_initial_window_and_filtering_sorting(self):
        win = self.win
        self.assertEqual(win.table_model.rowCount(), 0)
        self.assertIn("Reference: 2 products", win.log_edit.toPlainText())
        self.assertIn("Store:", win.log_edit.toPlainText())
        self.assertEqual(win.source_combo.currentText(), "All databases")
        self.assertEqual([win.source_combo.itemText(i) for i in range(win.source_combo.count())],
                         ["All databases", "Dairy"])
        self.assertFalse(win.edit_btn.isEnabled())
        self.assertFalse(win.audit_btn.isEnabled())

        # two lots for Milk same date -> one merged group; Chips another date
        ok1, rec1 = win.save_entry(self.prod_milk, None, "2027-01-10", 3, "shelf")
        ok2, rec2 = win.save_entry(self.prod_milk, None, "2027-01-10", 2, "backstock")
        ok3, rec3 = win.save_entry(self.prod_chips, None, "2027-02-01", 1, "shelf")
        self.assertTrue(ok1 and ok2 and ok3)

        win.refresh_list()
        self.assertEqual(win.table_model.rowCount(), 2)
        groups = win.table_model.rows
        milk_group = next(g for g in groups if g["upc"] == MILK_UPC)
        self.assertEqual((milk_group["shelf_remaining"], milk_group["backstock_remaining"]),
                         (3, 2))
        self.assertEqual(milk_group["remaining_quantity"], 5)
        self.assertEqual(len(milk_group["lots"]), 2)
        self.assertIn("3 entries", win.stats_label.text())
        self.assertIn("6 units", win.stats_label.text())

        # search across title / UPC / brand / note
        win.search_edit.setText("Whole Milk")
        self.assertEqual(win.table_model.rowCount(), 1)
        self.assertEqual(win.table_model.rows[0]["upc"], MILK_UPC)
        win.search_edit.setText(CHIPS_UPC)
        self.assertEqual(win.table_model.rowCount(), 1)
        win.search_edit.setText("no-such-thing")
        self.assertEqual(win.table_model.rowCount(), 0)
        win.search_edit.setText("")
        self.assertEqual(win.table_model.rowCount(), 2)

        # sort by header click: Expires ascending by default, click Title toggles
        win._sort_col = "expires"
        win._sort_desc = False
        win.refresh_list()
        self.assertEqual([g["upc"] for g in win.table_model.rows], [MILK_UPC, CHIPS_UPC])
        win._on_header_click(COL_INDEX["title"])
        self.assertEqual(win._sort_col, "title")
        self.assertEqual([g["title"] for g in win.table_model.rows],
                         ["Sea Salt Chips", "Whole Milk"])
        win._on_header_click(COL_INDEX["title"])
        self.assertEqual([g["title"] for g in win.table_model.rows],
                         ["Whole Milk", "Sea Salt Chips"])
        # source filter keeps both (both Dairy), non-existent aisles -> empty
        win.source_combo.setCurrentText("Dairy")
        self.assertEqual(win.table_model.rowCount(), 2)

    def test_row_levels_thrown_marker_and_selection_buttons(self):
        win = self.win
        ok, expired_rec = win.save_entry(self.prod_milk, None,
                                         (TODAY - timedelta(days=2)).isoformat(), 2, "shelf")
        self.assertTrue(ok)
        ok, _ = win.apply_throwaway(expired_rec["id"], 1)
        self.assertTrue(ok)
        ok, today_rec = win.save_entry(self.prod_chips, None, TODAY.isoformat(), 4, "shelf")
        self.assertTrue(ok)
        win.refresh_list()
        self.assertEqual(win.table_model.rowCount(), 2)
        rows = win.table_model.rows
        exp_idx = next(i for i, g in enumerate(rows) if g["upc"] == MILK_UPC)
        exp_group = rows[exp_idx]
        self.assertEqual(exp_group["level"], "expired")
        self.assertEqual(display_values(exp_group)[COL_INDEX["stock"]], "1 (-1)")
        status_idx = win.table_model.index(exp_idx, COL_INDEX["status"])
        self.assertEqual(win.table_model.data(status_idx, Qt.ItemDataRole.BackgroundRole),
                         QColor("#FFD6D6"))
        self.assertTrue(win.table_model.data(status_idx, Qt.ItemDataRole.FontRole).strikeOut())
        today_idx = next(i for i, g in enumerate(rows) if g["upc"] == CHIPS_UPC)
        self.assertEqual(rows[today_idx]["level"], "today")

        win.table.selectRow(exp_idx)
        APP.processEvents()
        self.assertIsNotNone(win.current_group)
        self.assertEqual(win.current_group["key"], exp_group["key"])
        for btn in (win.edit_btn, win.details_btn, win.delete_btn, win.throw_btn, win.audit_btn):
            self.assertTrue(btn.isEnabled())
        # refreshing with a preferred id keeps selection + buttons enabled
        win.refresh_list(prefer_id=expired_rec["id"])
        self.assertIsNotNone(win.current_group)
        self.assertEqual(win.current_group["upc"], MILK_UPC)
        self.assertTrue(win.edit_btn.isEnabled())
        # filtering everything out clears selection and disables actions
        win.search_edit.setText("no-such-thing")
        self.assertEqual(win.table_model.rowCount(), 0)
        self.assertIsNone(win.current_group)
        self.assertFalse(win.edit_btn.isEnabled())

    def test_stock_parity_inventory_check_audit_and_note(self):
        win = self.win
        upc = MILK_UPC
        ok, rec1 = win.save_entry(self.prod_milk, None, "2027-01-10", 3, "shelf")
        ok2, rec2 = win.save_entry(self.prod_milk, None, "2027-01-10", 2, "backstock")
        self.assertTrue(ok and ok2)

        res = win._sync_inventory_stock(upc, "Dairy", log=True)
        self.assertTrue(res["updated"])
        self.assertEqual((res["shelf_stock"], res["back_stock"], res["quantity_on_hand"]),
                         (3, 2, 5))
        self.assertEqual(ref_stock(self.ref / "dairy.db", upc), (3, 2, 5, "Spoilage Tracker"))
        self.assertIn("Barcode Inventory stock synced", win.log_edit.toPlainText())

        # inventory check replaces the shelf lots and mirrors the new totals
        box = {}
        ok, rows = win.complete_inventory_check(
            self.prod_milk, "shelf",
            [{"expiration_date": "2027-01-12", "quantity": 4}], box)
        self.assertTrue(ok)
        # the store returns all entries for the UPC (new shelf lot + remaining backstock lot)
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(1 for r in rows if (r.get("location") or "") == "shelf"), 1)
        self.assertTrue(box.get("updated"))
        self.assertEqual((box.get("shelf_stock"), box.get("back_stock"), box.get("quantity_on_hand")),
                         (4, 2, 6))
        self.assertEqual(win.store.stock_by_location(upc),
                         {"total": 6, "shelf": 4, "backstock": 2})
        self.assertEqual(ref_stock(self.ref / "dairy.db", upc), (4, 2, 6, "Spoilage Tracker"))

        # quick stock audit replaces the date's shelf/back lots and mirrors too
        ok, payload = win.apply_stock_audit(upc, "2027-01-12", 1, 2, "Dairy")
        self.assertTrue(ok)
        self.assertEqual((payload["shelf"], payload["backstock"]), (1, 2))
        self.assertTrue(payload["inventory"]["updated"])
        # audit replaces only that date's lots: shelf 1 + backstock 2 on 2027-01-12,
        # while the earlier backstock lot (2 units, 2027-01-10) stays on the books
        self.assertEqual(win.store.stock_by_location(upc),
                         {"total": 5, "shelf": 1, "backstock": 4})
        self.assertEqual(ref_stock(self.ref / "dairy.db", upc), (1, 4, 5, "Spoilage Tracker"))

        # note save is collated onto the merged listing row
        ok, note = win.save_note(upc, "2027-01-12", "  Check date — rotate  ")
        self.assertTrue(ok)
        self.assertEqual(note, "Check date — rotate")
        win.refresh_list()
        group = next(g for g in win.table_model.rows
                     if g["upc"] == upc and g["expiration_date"] == "2027-01-12")
        self.assertIn("Check date — rotate", group["note"])

        # thrown away lowers remaining + parity stock
        before_total = win.store.stock_by_location(upc)["total"]
        rec = win.store.list_entries()[0]
        ok, saved = win.apply_throwaway(rec["id"], 1)
        self.assertTrue(ok)
        self.assertEqual(saved["thrown_away"], 1)
        res2 = win._sync_inventory_stock(upc, "Dairy", log=True)
        self.assertTrue(res2["updated"])
        stock_after = win.store.stock_by_location(upc)
        self.assertEqual(stock_after["total"], before_total - 1)
        self.assertEqual(
            ref_stock(self.ref / "dairy.db", upc),
            (stock_after["shelf"], stock_after["backstock"], stock_after["total"],
             "Spoilage Tracker"))

        # parity-disabled window never touches the reference DB
        win2 = SpoilageMainWindow(store_path=self.tmp / "spoilage2.db",
                                  reference_dir=self.ref, parity=False,
                                  auto_timer=False,
                                  mail_config_path=self.tmp / "mail.json",
                                  sync_config_path=self.tmp / "sync.json",
                                  workflow_session_path=self.tmp / "workflow.json")
        try:
            ok, rec = win2.save_entry(win2.catalog.lookup(CHIPS_UPC), None,
                                      "2027-03-01", 5, "shelf")
            skipped = win2._sync_inventory_stock(CHIPS_UPC, "Dairy", log=True)
            self.assertTrue(skipped.get("skipped"))
            self.assertEqual(ref_stock(self.ref / "dairy.db", CHIPS_UPC), (0, 0, 0, ""))
        finally:
            win2.close()

    def test_export_undo_log_and_deeplink(self):
        win = self.win
        ok, rec = win.save_entry(self.prod_milk, None, "2027-01-10", 4, "shelf")
        self.assertTrue(ok)
        win.refresh_list()

        csv_path = self.tmp / "out.csv"
        ok, msg = win.write_export(str(csv_path), "csv")
        self.assertTrue(ok)
        self.assertIn("Exported 1 entries", msg)
        with open(csv_path, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["upc"], MILK_UPC)
        json_path = self.tmp / "out.json"
        ok, _ = win.write_export(str(json_path), "json")
        self.assertTrue(ok)
        data = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["upc"], MILK_UPC)

        # undo callback logs + refreshes without network/cloud calls
        win._after_undo_history(True, "Undone 1 change(s) by tester.")
        self.assertIn("Undone 1 change(s) by tester.", win.log_edit.toPlainText())

        # inventory-check deep link sets mode + prefill and delegates to the dialog
        captured = {}
        orig = win._open_inventory_check_dialog

        def fake_open(product, prefill=None):
            captured["product"] = product
            captured["prefill"] = prefill

        win._open_inventory_check_dialog = fake_open
        try:
            win.open_inventory_check_deeplink(MILK_UPC, shelf=2, backstock=1, total=3)
            self.assertEqual(captured["product"]["upc"], MILK_UPC)
            self.assertEqual(captured["prefill"], {"shelf": 2, "backstock": 1, "total": 3})
            self.assertEqual(win.scan_mode, "inventory")
            self.assertEqual(win.mode_combo.currentText(), "Inventory check")
            win.open_inventory_check_deeplink("999999999999")
            self.assertIn("not found in reference databases", win.log_edit.toPlainText())
        finally:
            win._open_inventory_check_dialog = orig

        # process_scan routes to the right dialog by mode (dialogs patched out)
        with patch.object(win, "_open_entry_dialog") as m_entry:
            win.scan_mode = "delivery"
            win.process_scan(MILK_UPC)
            m_entry.assert_called_once()
            self.assertEqual(m_entry.call_args.args[0]["upc"], MILK_UPC)
            self.assertEqual(m_entry.call_args.args[0]["title"], "Whole Milk")
        with patch.object(win, "_open_inventory_check_dialog") as m_inv:
            win.scan_mode = "inventory"
            win.process_scan(CHIPS_UPC)
            m_inv.assert_called_once()
            self.assertEqual(m_inv.call_args.args[0]["upc"], CHIPS_UPC)
        win.process_scan("999999999999")
        self.assertIn("not found in reference databases", win.log_edit.toPlainText())

        # real workflow/sync/email features are wired; no legacy prototype stub
        self.assertFalse(hasattr(win, "_stub"))
        win._clear_log()
        self.assertEqual(win.log_edit.toPlainText(), "")


    def test_email_recipients_send_worker_and_sync_worker(self):
        tmp = self.tmp
        mail_cfg_path = tmp / "mail.json"
        sync_cfg_path = tmp / "sync.json"
        win = SpoilageMainWindow(
            store_path=tmp / "w2.db", reference_dir=self.ref, parity=True,
            mail_config_path=mail_cfg_path, sync_config_path=sync_cfg_path,
            workflow_session_path=tmp / "workflow.json", auto_timer=False)
        try:
            # — mail not configured yet: logs a clear message, no worker started
            win._load_mail_config = lambda: sm.MailConfig()
            win._send_email_now()
            self.assertIn("Email not configured:", win.log_edit.toPlainText())
            self.assertFalse(win._email_busy)
            self.assertEqual(win._workers, [])

            # — recipients dialog persists to the local config file (patched dialog)
            class FakeRecipientsDialog:
                def __init__(self, parent, current, on_save, daily_time=None, frequency=None):
                    self.current = current
                    self.daily_time = daily_time
                    self.frequency = frequency
                    self.result = None
                    ok, payload = on_save("ops@example.com\nstore@example.com",
                                          "06:45", "weekly")
                    self._ok = ok
                    self.result = payload

                def exec(self):
                    return (QDialog.DialogCode.Accepted if self._ok
                            else QDialog.DialogCode.Rejected)

            win._load_mail_config = lambda: sm.load_mail_config(path=mail_cfg_path, env={})
            with patch.object(app_module, "RecipientsDialog", FakeRecipientsDialog):
                win._edit_recipients()
            cfg = sm.load_mail_config(path=mail_cfg_path, env={})
            self.assertEqual(cfg.to_addrs, ["ops@example.com", "store@example.com"])
            self.assertEqual(cfg.daily_time, "06:45")
            self.assertEqual(cfg.frequency, "weekly")
            self.assertIn("Report recipients saved: ops@example.com, store@example.com",
                          win.log_edit.toPlainText())

            # — valid mail config + injectable sender: worker logs + records meta
            mail_cfg_path.write_text(json.dumps({
                "smtp_host": "smtp.example.invalid", "smtp_port": 465,
                "security": "ssl", "username": "sender@example.invalid",
                "password": "test-only", "from_addr": "sender@example.invalid",
                "to_addrs": ["ops@example.com"], "daily_time": "07:00",
                "frequency": "daily", "daily_auto": True,
                "subject_prefix": "Spoilage report",
            }), encoding="utf-8")
            sent = {}

            def fake_send(cfg_arg, entries, today=None, days_ahead=None):
                sent["addrs"] = list(cfg_arg.to_addrs)
                sent["entries"] = len(entries)
                sent["days_ahead"] = days_ahead
                return {"subject": "Spoilage report — test",
                        "sent_to": "ops@example.com"}

            win._email_send = fake_send
            win.confirm_send_email = lambda summary: True
            win._send_email_now()
            for worker in list(win._workers):
                worker.wait(3000)
            APP.processEvents()
            self.assertEqual(sent["addrs"], ["ops@example.com"])
            self.assertEqual(sent["days_ahead"], sd.REPORT_DAYS)
            self.assertFalse(win._email_busy)
            self.assertIn("Email sent (manual): Spoilage report — test → ops@example.com",
                          win.log_edit.toPlainText())
            self.assertEqual(win.store.get_meta("last_daily_email_date"), TODAY.isoformat())

            # — failing sender path logs the error and clears the busy flag
            win._email_send = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("SMTP down"))
            win.confirm_send_email = lambda summary: True
            win._send_email_now()
            for worker in list(win._workers):
                worker.wait(3000)
            APP.processEvents()
            self.assertIn("Email failed (manual): SMTP down", win.log_edit.toPlainText())
            self.assertFalse(win._email_busy)

            # — sync not configured
            win._load_sync_config = lambda: ss.SyncConfig()
            win._sync_now()
            self.assertIn("Cloud sync not configured:", win.log_edit.toPlainText())
            self.assertFalse(win._sync_busy)

            # — sync worker with fake cloud + github sync results
            class FakeCfg:
                configured = True
                enabled = True

                def problems(self):
                    return []

            win._load_sync_config = lambda: FakeCfg()
            win._cloud_sync_fn = lambda config, store, catalog: {
                "applied": {"created": 0, "updated": 1, "deleted": 0, "conflicts": 0},
                "cloud_entries": 2, "changed_local": True, "changed_upcs": []}
            win._github_sync_fn = lambda config, store, catalog: {
                "files": ["a.json", "b.json"], "repo": "org/repo",
                "uploaded_at": "2026-12-22T00:00:00Z"}
            with patch.object(ss, "cloud_configured", return_value=True):
                win._sync_now()
            for worker in list(win._workers):
                worker.wait(3000)
            APP.processEvents()
            text = win.log_edit.toPlainText()
            self.assertIn("Cloud sync (manual): updated 1 — 2 cloud entries", text)
            self.assertIn("Backup sync (manual): uploaded 2 files to org/repo "
                          "at 2026-12-22T00:00:00Z", text)
            self.assertFalse(win._sync_busy)

            # — cloud failure path
            win._cloud_sync_fn = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline"))
            with patch.object(ss, "cloud_configured", return_value=True):
                win._sync_now()
            for worker in list(win._workers):
                worker.wait(3000)
            APP.processEvents()
            self.assertIn("Cloud sync (manual) unavailable: offline", win.log_edit.toPlainText())
            self.assertFalse(win._sync_busy)
        finally:
            win.close()


# ── workflow identity / permissions / badge / source filtering ──────
READONLY_IDENT = {
    "user": {"id": 4, "username": "read1", "display_name": "Read Only", "role": "readonly"},
    "permissions": {"canWriteSpoilage": False, "canDeleteSpoilage": False,
                    "canManageRecipients": False, "canSendReportEmail": False,
                    "canSyncWrite": False},
    "aisles_restricted": True, "aisles": [], "must_change_password": False,
}
STAFF_IDENT = {
    "user": {"id": 3, "username": "staff1", "display_name": "Staff One", "role": "staff"},
    "permissions": {"canWriteSpoilage": True, "canDeleteSpoilage": False,
                    "canManageRecipients": False, "canSendReportEmail": False,
                    "canSyncWrite": False},
    "aisles_restricted": False, "aisles": [], "must_change_password": False,
}
MANAGER_IDENT = {
    "user": {"id": 2, "username": "mgr1", "display_name": "Manager One", "role": "manager"},
    "permissions": {"canWriteSpoilage": True, "canDeleteSpoilage": True,
                    "canManageRecipients": False, "canSendReportEmail": False,
                    "canSyncWrite": False},
    "aisles_restricted": True,
    "aisles": [{"slug": "dairy", "label": "Dairy", "access": "write"}],
    "must_change_password": False,
}


def drain_workers(win):
    for worker in list(win._workers):
        worker.wait(3000)
    APP.processEvents()
    APP.processEvents()


class CloudWindowCase(TempDirCase):
    """Window fixtures with temp configs/session and no background timer."""

    def setUp(self):
        super().setUp()
        self.ref = self.make_env()[0]
        self.mail_cfg = self.tmp / "mail.json"
        self.sync_cfg = self.tmp / "sync.json"
        self.session_path = self.tmp / "workflow-session.json"
        self._windows = []

    def make_window(self, store_name="spoilage.db", **overrides):
        opts = dict(
            store_path=self.tmp / store_name, reference_dir=self.ref, parity=True,
            mail_config_path=self.mail_cfg, sync_config_path=self.sync_cfg,
            workflow_session_path=self.session_path, auto_timer=False,
        )
        opts.update(overrides)
        win = SpoilageMainWindow(**opts)
        self._windows.append(win)
        return win

    def tearDown(self):
        for win in self._windows:
            try:
                win._load_sync_config = lambda: ss.SyncConfig(enabled=False)
                win.close()
            except Exception:
                pass
        super().tearDown()


class WorkflowDesktopTests(CloudWindowCase):
    def test_cached_identity_restore_and_badge(self):
        # Add a second reference DB so source filtering is observable.
        make_stock_ref_db(self.ref / "produce.db", [
            ("4011", "Bananas", "Dole", "Produce", "1 lb"),
        ])
        (self.ref / "order.json").write_text(json.dumps(["Produce", "Dairy"]),
                                             encoding="utf-8")
        self.session_path.write_text(json.dumps({
            "base_url": "https://workflow.example.invalid",
            "cookies": [],
            "identity": MANAGER_IDENT,
        }), encoding="utf-8")
        win = self.make_window()
        self.assertEqual(win.workflow_identity, MANAGER_IDENT)
        self.assertIn("Manager One", win.workflow_badge.text())
        self.assertIn("Manager", win.workflow_badge.text())
        self.assertIn("last-known identity", win.workflow_badge.text())
        self.assertEqual(
            [win.source_combo.itemText(i) for i in range(win.source_combo.count())],
            ["All databases", "Dairy"])
        self.assertTrue(win.workflow_btn.isEnabled())
        self.assertTrue(win.scan_edit.isEnabled())
        self.assertFalse(win.recipients_btn.isEnabled())
        self.assertFalse(win.email_btn.isEnabled())
        self.assertFalse(win.sync_btn.isEnabled())
        self.assertFalse(win.audit_btn.isEnabled())

    def test_workflow_perm_role_defaults_and_overrides(self):
        win = self.make_window()
        self.assertTrue(win._workflow_perm("canWriteSpoilage", True))
        self.assertFalse(win._workflow_perm("canWriteSpoilage", False))
        win.workflow_identity = {
            "user": {"role": "readonly"}, "permissions": {}}
        self.assertFalse(win._workflow_perm("canWriteSpoilage"))
        self.assertFalse(win._workflow_perm("canDeleteSpoilage"))
        self.assertFalse(win._workflow_perm("canAuditStock"))
        self.assertFalse(win._workflow_perm("canManageRecipients"))
        self.assertFalse(win._workflow_perm("canSendReportEmail"))
        self.assertFalse(win._workflow_perm("canSyncWrite"))
        self.assertFalse(win._workflow_perm("canManageDatabases"))
        self.assertFalse(win._workflow_perm("canAddCategory"))
        self.assertFalse(win._workflow_perm("canManageUsers"))
        self.assertTrue(win._workflow_perm("canRead"))
        self.assertTrue(win._workflow_perm("canExport"))
        self.assertTrue(win._workflow_perm("canAuditCatalog"))
        win.workflow_identity = {"user": {"role": "staff"}, "permissions": {}}
        self.assertTrue(win._workflow_perm("canWriteSpoilage"))
        self.assertTrue(win._workflow_perm("canAmendInventory"))
        self.assertTrue(win._workflow_perm("canWriteInventory"))
        self.assertFalse(win._workflow_perm("canDeleteSpoilage"))
        self.assertFalse(win._workflow_perm("canAuditStock"))
        win.workflow_identity = {"user": {"role": "manager"}, "permissions": {}}
        self.assertTrue(win._workflow_perm("canDeleteSpoilage"))
        self.assertTrue(win._workflow_perm("canWriteSpoilage"))
        self.assertFalse(win._workflow_perm("canAuditStock"))
        win.workflow_identity = {"user": {"role": "admin"}, "permissions": {}}
        self.assertTrue(win._workflow_perm("canAuditStock"))
        self.assertTrue(win._workflow_perm("canManageRecipients"))
        self.assertTrue(win._workflow_perm("canSendReportEmail"))
        self.assertTrue(win._workflow_perm("canSyncWrite"))
        self.assertTrue(win._workflow_perm("canManageDatabases"))
        # explicit permission entries override role defaults
        win.workflow_identity = {
            "user": {"role": "readonly"},
            "permissions": {"canWriteSpoilage": True, "canDeleteSpoilage": False},
        }
        self.assertTrue(win._workflow_perm("canWriteSpoilage"))
        win.workflow_identity = {
            "user": {"role": "manager"},
            "permissions": {"canDeleteSpoilage": False},
        }
        self.assertFalse(win._workflow_perm("canDeleteSpoilage"))

    def test_readonly_disables_writes_and_guards_log(self):
        win = self.make_window()
        win._on_workflow_identity(READONLY_IDENT)
        for widget in (win.scan_edit, win.enter_btn, win.edit_btn, win.throw_btn,
                       win.delete_btn, win.undo_btn, win.sync_btn,
                       win.recipients_btn, win.email_btn, win.audit_btn,
                       win.mode_combo):
            self.assertFalse(widget.isEnabled(), widget)
        self.assertFalse(win._workflow_write_ok("scan entries"))
        self.assertIn("Read Only is read-only on this account — scan entries is disabled.",
                      win.log_edit.toPlainText())
        win._clear_log()
        with patch.object(win, "_open_entry_dialog") as m_entry:
            win.process_scan(MILK_UPC)
            m_entry.assert_not_called()
        self.assertIn("Read Only is read-only on this account — scan entries is disabled.",
                      win.log_edit.toPlainText())
        win._clear_log()
        for call, action in ((win._edit_selected, "edit entries"),
                             (win._throw_away_selected, "throw away units"),
                             (win._delete_selected, "delete entries"),
                             (win._show_undo_history, "undo changes"),
                             (win._audit_stock_selected, "audit stock")):
            win._clear_log()
            call()
            self.assertIn(
                f"Read Only is read-only on this account — {action} is disabled.",
                win.log_edit.toPlainText())
        # audit-override deep links work even with a read-only identity (Tk parity)
        with patch.object(win, "_open_inventory_check_dialog") as m_deep:
            win.open_inventory_check_deeplink(MILK_UPC, shelf=1, backstock=0, total=1)
            m_deep.assert_called_once()
            self.assertEqual(m_deep.call_args.kwargs["prefill"],
                             {"shelf": 1, "backstock": 0, "total": 1})
        # permission-gated entry points refuse without opening dialogs/workers
        with patch.object(app_module, "RecipientsDialog") as m_recip, \
                patch.object(app_module, "UndoHistoryDialog") as m_undo, \
                patch.object(app_module, "StockAuditDialog") as m_audit:
            win._clear_log()
            win._edit_recipients()
            self.assertNotIn("Report recipients", win.log_edit.toPlainText())
            self.assertFalse(m_recip.called)
            win._send_email_now()
            win._sync_now()
            self.assertEqual(win._workers, [])
            self.assertFalse(win._email_busy)
            self.assertFalse(win._sync_busy)
            self.assertFalse(m_undo.called)
            self.assertFalse(m_audit.called)

    def test_staff_allows_edit_but_not_delete_or_audit(self):
        win = self.make_window()
        ok, rec = win.save_entry(win.catalog.lookup(MILK_UPC), None, "2027-01-10", 3, "shelf")
        self.assertTrue(ok)
        win.refresh_list(prefer_id=rec["id"])
        win._on_workflow_identity(STAFF_IDENT)
        self.assertIsNotNone(win.current_group)
        self.assertTrue(win.edit_btn.isEnabled())
        self.assertTrue(win.throw_btn.isEnabled())
        self.assertFalse(win.delete_btn.isEnabled())
        self.assertFalse(win.audit_btn.isEnabled())
        self.assertFalse(win.recipients_btn.isEnabled())
        self.assertTrue(win.scan_edit.isEnabled())
        with patch.object(win, "_open_entry_dialog") as m_entry:
            win._edit_selected()
            m_entry.assert_called_once()
        win._clear_log()
        win._delete_selected()
        self.assertIsNotNone(win.store.get_entry(rec["id"]))
        self.assertNotIn("Deleted entry", win.log_edit.toPlainText())
        win._audit_stock_selected()
        self.assertIn("only admin accounts can use Audit stock.",
                      win.log_edit.toPlainText())
        # Details dialog gets write/delete flags and per-lot delete is refused.
        captured = {}

        class FakeDetails:
            def __init__(self, parent, group, product=None, on_save_note=None,
                         can_write=True, can_delete=True):
                captured["can_write"] = can_write
                captured["can_delete"] = can_delete
                self.action = ("delete", rec["id"])
                self.note_dirty = False

            def exec(self):
                return QDialog.DialogCode.Accepted

        with patch.object(app_module, "EntryDetailsDialog", FakeDetails), \
                patch.object(win, "_delete_single_row") as m_delete:
            win._show_details_group(win.current_group)
            self.assertTrue(captured["can_write"])
            self.assertFalse(captured["can_delete"])
            self.assertFalse(m_delete.called)
        self.assertIsNotNone(win.store.get_entry(rec["id"]))

    def test_workflow_identity_callback_updates_badge_buttons_and_filters(self):
        make_stock_ref_db(self.ref / "produce.db", [
            ("4011", "Bananas", "Dole", "Produce", "1 lb"),
        ])
        (self.ref / "order.json").write_text(json.dumps(["Dairy", "Produce"]),
                                             encoding="utf-8")
        win = self.make_window()
        milk_product = win.catalog.lookup(MILK_UPC)
        banana_product = win.catalog.lookup("4011")
        self.assertEqual(banana_product["source"], "Produce")
        ok1, _ = win.save_entry(milk_product, None, "2027-01-10", 2, "shelf")
        ok2, _ = win.save_entry(banana_product, None, "2027-01-11", 1, "shelf")
        self.assertTrue(ok1 and ok2)
        win.refresh_list()
        self.assertEqual(win.table_model.rowCount(), 2)

        win._on_workflow_identity(MANAGER_IDENT)
        self.assertIn("Manager One", win.workflow_badge.text())
        self.assertIn("Manager", win.workflow_badge.text())
        self.assertEqual(
            [win.source_combo.itemText(i) for i in range(win.source_combo.count())],
            ["All databases", "Dairy"])
        self.assertEqual([g["source_db"] for g in win.table_model.rows], ["Dairy"])
        self.assertFalse(win.recipients_btn.isEnabled())
        self.assertTrue(win.scan_edit.isEnabled())

        win._on_workflow_identity(None)
        self.assertEqual(win.workflow_badge.text(), "")
        self.assertEqual(
            [win.source_combo.itemText(i) for i in range(win.source_combo.count())],
            ["All databases", "Dairy", "Produce"])
        self.assertEqual(win.table_model.rowCount(), 2)
        self.assertTrue(win.recipients_btn.isEnabled())
        self.assertTrue(win.sync_btn.isEnabled())

    def test_workflow_button_opens_shared_window(self):
        win = self.make_window()
        captured = {}

        class FakeWorkflowWindow:
            def __init__(self):
                self.visible = True
                self.refreshes = 0

            def isVisible(self):
                return self.visible

            def raise_(self):
                pass

            def activateWindow(self):
                pass

            def refresh_all(self):
                self.refreshes += 1

        fake_win = FakeWorkflowWindow()

        def fake_open(parent=None, client=None, on_identity=None, app_name="Store", **kw):
            captured["parent"] = parent
            captured["client"] = client
            captured["on_identity"] = on_identity
            captured["app_name"] = app_name
            captured["calls"] = captured.get("calls", 0) + 1
            return fake_win

        with patch.object(app_module, "open_workflow_window", side_effect=fake_open):
            win._open_workflow_ui()
            self.assertIs(win.workflow_window, fake_win)
            self.assertIs(captured["parent"], win)
            self.assertIs(captured["client"], win.workflow_client)
            self.assertEqual(captured["on_identity"], win._on_workflow_identity)
            self.assertEqual(captured["app_name"], "Spoilage Tracker")
            win._open_workflow_ui()
            self.assertEqual(captured["calls"], 1)
            self.assertEqual(fake_win.refreshes, 1)
            fake_win.visible = False
            win._open_workflow_ui()
            self.assertEqual(captured["calls"], 2)


# ── RecipientsDialog cloud schedule sync ─────────────────────────────
class RecipientsCloudTests(CloudWindowCase):
    def _mail_cfg(self):
        return sm.MailConfig(
            smtp_host="smtp.example.invalid", smtp_port=465, security="ssl",
            username="sender@example.com", from_addr="sender@example.com",
            to_addrs=["local@example.com"], daily_time="07:00",
            frequency="daily", daily_auto=True)

    def _sync_cfg(self):
        return ss.SyncConfig(
            enabled=True, repo="org/repo", branch="main",
            web_url="https://cloud.example.invalid", web_token="test-token",
            actor="Tester", device="TestDevice")

    def test_recipients_cloud_prefill_and_save_success(self):
        win = self.make_window()
        cfg = self._sync_cfg()
        win._load_mail_config = self._mail_cfg
        win._load_sync_config = lambda: cfg
        seen = {}

        def fake_fetch(config=None, timeout=None):
            seen["fetch"] = (config, timeout)
            return {"effective": ["cloud@example.com"],
                    "schedule": {"send_time": "05:30", "frequency": "weekly"}}

        def fake_save(emails, send_time, frequency, config=None, timeout=None):
            seen["save"] = (emails, send_time, frequency, config, timeout)
            return {"schedule": {"send_time": "05:55", "frequency": "weekly"}}

        win._fetch_report_settings_cloud = fake_fetch
        win._save_report_settings_cloud = fake_save
        dialog_args = {}

        class CaptureDialog:
            def __init__(self, parent, current, on_save, daily_time=None, frequency=None):
                dialog_args.update(current=list(current), daily_time=daily_time,
                                   frequency=frequency)
                self.result = None
                ok, payload = on_save("cloud@example.com", "06:30", "weekly")
                self.ok = ok
                self.result = payload

            def exec(self):
                return (QDialog.DialogCode.Accepted if self.ok
                        else QDialog.DialogCode.Rejected)

        with patch.object(ss, "cloud_configured", return_value=True), \
                patch.object(app_module, "RecipientsDialog", CaptureDialog):
            win._edit_recipients()
        self.assertEqual(dialog_args["current"], ["cloud@example.com"])
        self.assertEqual(dialog_args["daily_time"], "05:30")
        self.assertEqual(dialog_args["frequency"], "weekly")
        self.assertIs(seen["fetch"][0], cfg)
        self.assertEqual(seen["fetch"][1], 10)
        self.assertEqual(seen["save"][0], ["cloud@example.com"])
        self.assertEqual(seen["save"][1:3], ("06:30", "weekly"))
        self.assertIs(seen["save"][3], cfg)
        self.assertEqual(seen["save"][4], 10)
        text = win.log_edit.toPlainText()
        self.assertIn(
            f"Cloud report schedule saved: {sm.frequency_label('weekly')} at 05:55 — 1 recipient(s)",
            text)
        self.assertIn("Report recipients saved: cloud@example.com", text)
        local = sm.load_mail_config(path=self.mail_cfg, env={})
        self.assertEqual(local.to_addrs, ["cloud@example.com"])
        self.assertEqual(local.daily_time, "06:30")
        self.assertEqual(local.frequency, "weekly")
        self.assertTrue(local.daily_auto)

    def test_recipients_cloud_prefill_fallback_and_fetch_error(self):
        win = self.make_window()
        cfg = self._sync_cfg()
        win._load_mail_config = self._mail_cfg
        win._load_sync_config = lambda: cfg
        cases = [
            ({"fallback": ["fb@example.com"]},
             (["fb@example.com"], "07:00", "daily")),
            ({"recipients": ["rc@example.com"], "fallback": ["fb@example.com"]},
             (["rc@example.com"], "07:00", "daily")),
        ]
        for payload, expected in cases:
            win._fetch_report_settings_cloud = (
                lambda config=None, timeout=None, p=payload: p)
            seen = {}

            class CaptureDialog:
                def __init__(self, parent, current, on_save, daily_time=None, frequency=None):
                    seen.update(current=list(current), daily_time=daily_time,
                                frequency=frequency)
                    self.result = None

                def exec(self):
                    return QDialog.DialogCode.Rejected

            with patch.object(ss, "cloud_configured", return_value=True), \
                    patch.object(app_module, "RecipientsDialog", CaptureDialog):
                win._edit_recipients()
            self.assertEqual(seen["current"], expected[0])
            self.assertEqual(seen["daily_time"], expected[1])
            self.assertEqual(seen["frequency"], expected[2])

        # fetch failure logs and keeps the local config
        win._clear_log()
        def boom(config=None, timeout=None):
            raise RuntimeError("cloud fetch boom")
        win._fetch_report_settings_cloud = boom
        seen = {}

        class CaptureDialog2:
            def __init__(self, parent, current, on_save, daily_time=None, frequency=None):
                seen.update(current=list(current), daily_time=daily_time,
                            frequency=frequency)
                self.result = None

            def exec(self):
                return QDialog.DialogCode.Rejected

        with patch.object(ss, "cloud_configured", return_value=True), \
                patch.object(app_module, "RecipientsDialog", CaptureDialog2):
            win._edit_recipients()
        self.assertEqual(seen["current"], ["local@example.com"])
        self.assertEqual(seen["daily_time"], "07:00")
        self.assertEqual(seen["frequency"], "daily")
        self.assertIn("Could not load cloud report schedule (using local config): "
                      "cloud fetch boom", win.log_edit.toPlainText())

    def test_recipients_cloud_save_failure_and_permission_guard(self):
        win = self.make_window()
        cfg = self._sync_cfg()
        win._load_mail_config = self._mail_cfg
        win._load_sync_config = lambda: cfg
        win._fetch_report_settings_cloud = (
            lambda config=None, timeout=None: {"effective": ["cloud@example.com"]})

        def fail_save(*args, **kwargs):
            raise RuntimeError("cloud down")

        win._save_report_settings_cloud = fail_save
        outcome = {}

        class CaptureDialog:
            def __init__(self, parent, current, on_save, daily_time=None, frequency=None):
                ok, payload = on_save("new@example.com", "09:00", "every_3_days")
                outcome["ok"] = ok
                outcome["payload"] = payload
                self.result = payload

            def exec(self):
                return QDialog.DialogCode.Rejected

        with patch.object(ss, "cloud_configured", return_value=True), \
                patch.object(app_module, "RecipientsDialog", CaptureDialog):
            win._edit_recipients()
        self.assertFalse(outcome["ok"])
        self.assertEqual(outcome["payload"],
                         "Saved locally, but cloud schedule update failed: cloud down")
        self.assertNotIn("Report recipients saved", win.log_edit.toPlainText())
        # local config was still saved before the cloud failure
        local = sm.load_mail_config(path=self.mail_cfg, env={})
        self.assertEqual(local.to_addrs, ["new@example.com"])
        self.assertEqual(local.daily_time, "09:00")
        self.assertEqual(local.frequency, "every_3_days")

        # save returning no schedule info falls back to requested values in log
        win._save_report_settings_cloud = lambda *a, **k: None

        class OkDialog:
            def __init__(self, parent, current, on_save, daily_time=None, frequency=None):
                self.ok, self.result = on_save("ok@example.com", "08:15", "twice_daily")

            def exec(self):
                return QDialog.DialogCode.Accepted

        with patch.object(ss, "cloud_configured", return_value=True), \
                patch.object(app_module, "RecipientsDialog", OkDialog):
            win._edit_recipients()
        self.assertIn(
            f"Cloud report schedule saved: {sm.frequency_label('twice_daily')} at 08:15 — 1 recipient(s)",
            win.log_edit.toPlainText())

        # canManageRecipients false refuses without opening the dialog
        win._on_workflow_identity({
            "user": {"username": "staff2", "display_name": "Staff Two", "role": "staff"},
            "permissions": {"canWriteSpoilage": True, "canManageRecipients": False},
            "aisles_restricted": False, "aisles": [], "must_change_password": False,
        })
        self.assertFalse(win._workflow_perm("canManageRecipients", True))
        with patch.object(app_module, "RecipientsDialog",
                          side_effect=AssertionError("dialog should not open")):
            win._edit_recipients()


# ── background scheduler, auto/pull sync + shutdown ──────────────────
class FakeSyncCfg:
    def __init__(self, configured=True, enabled=True, problems=None):
        self.configured = configured
        self.enabled = enabled
        self._problems = list(problems or [])

    def problems(self):
        return list(self._problems)


class BackgroundSyncTests(CloudWindowCase):
    def _mail_cfg(self, **over):
        base = dict(
            smtp_host="smtp.example.invalid", smtp_port=465, security="ssl",
            username="sender@example.com", from_addr="sender@example.com",
            to_addrs=["ops@example.com"], daily_time="00:00",
            frequency="daily", daily_auto=True)
        base.update(over)
        return sm.MailConfig(**base)

    def test_log_config_state_off_and_on(self):
        win = self.make_window()
        text = win.log_edit.toPlainText()
        self.assertIn("Daily email: off — create spoilage-mail.json", text)
        self.assertIn("Cloud sync: off — create spoilage-sync.json", text)

        # configured mail + cloud/github backup
        self.mail_cfg.write_text(json.dumps({
            "smtp_host": "smtp.example.invalid", "smtp_port": 465,
            "security": "ssl", "username": "sender@example.com",
            "from_addr": "sender@example.com", "to_addrs": ["ops@example.com"],
            "daily_time": "07:00", "frequency": "daily", "daily_auto": True,
        }), encoding="utf-8")
        self.sync_cfg.write_text(json.dumps({
            "enabled": True, "provider": "github", "repo": "org/repo",
            "branch": "main", "web_url": "https://cloud.example.invalid",
            "web_token": "test-token", "actor": "Tester", "device": "TestDevice",
        }), encoding="utf-8")
        with patch.object(ss, "cloud_configured", return_value=True), \
                patch.object(ss, "resolve_cloud",
                             return_value=("https://cloud.example.invalid",
                                           "tok", "Tester", "TestDevice")):
            win2 = self.make_window("spoilage2.db")
        text2 = win2.log_edit.toPlainText()
        self.assertIn("Daily email: on — 1x a day at 07:00 → ops@example.com", text2)
        self.assertIn("Cloud sync: on → D1 https://cloud.example.invalid "
                      "+ backup org/repo", text2)
        win2._clear_log()

        # github-only backup
        self.sync_cfg.write_text(json.dumps({
            "enabled": True, "provider": "github", "repo": "org/repo",
            "branch": "main",
        }), encoding="utf-8")
        with patch.object(ss, "cloud_configured", return_value=False):
            win3 = self.make_window("spoilage3.db")
        self.assertIn("Cloud sync: on → backup org/repo "
                      "(auto-upload when online and before exit)",
                      win3.log_edit.toPlainText())

    def test_background_timer_scheduling_and_stop(self):
        win = self.make_window("timer.db", auto_timer=True)
        self.assertIsNotNone(win._tick_timer)
        self.assertTrue(win._tick_timer.isActive())
        self.assertEqual(win._tick_timer.interval(), 15000)
        win.shutdown()
        self.assertFalse(win._tick_timer.isActive())
        # disabled timer stays off
        win2 = self.make_window("timer2.db", auto_timer=False)
        self.assertIsNone(win2._tick_timer)

    def test_background_tick_runs_scheduled_email_and_auto_sync(self):
        win = self.make_window()
        calls = []
        with patch.object(win, "_check_scheduled_email",
                          side_effect=lambda: calls.append("email")), \
                patch.object(win, "_maybe_sync_auto",
                             side_effect=lambda: calls.append("sync")):
            win._background_tick()
        self.assertEqual(calls, ["email", "sync"])
        self.assertIsNone(win._tick_timer)  # auto timer disabled in tests
        calls.clear()
        win._shutting_down = True
        with patch.object(win, "_check_scheduled_email",
                          side_effect=lambda: calls.append("email")), \
                patch.object(win, "_maybe_sync_auto",
                             side_effect=lambda: calls.append("sync")):
            win._background_tick()
        self.assertEqual(calls, [])

    def test_check_scheduled_email_due_skip_and_retry_backoff(self):
        win = self.make_window()
        cfg = self._mail_cfg()
        win._load_mail_config = lambda: cfg
        win._load_sync_config = lambda: ss.SyncConfig(enabled=False)
        started = []
        win._start_email_worker = lambda trigger="manual": started.append(trigger)

        win._clear_log()
        win._check_scheduled_email()
        self.assertEqual(started, ["scheduled"])
        self.assertIn(
            f"Scheduled email due ({sm.frequency_label('daily')} at 00:00) — sending report…",
            win.log_edit.toPlainText())

        # already sent today -> not due
        started.clear()
        win.store.set_meta("last_daily_email_date", TODAY.isoformat())
        win._last_email_attempt = 0.0
        win._check_scheduled_email()
        self.assertEqual(started, [])

        # due again but inside 300 s retry backoff -> skipped
        win.store.set_meta("last_daily_email_date", "")
        win.store.set_meta("last_daily_email_at", "")
        win._last_email_attempt = time.monotonic()
        win._check_scheduled_email()
        self.assertEqual(started, [])

        # busy -> skipped
        win._last_email_attempt = 0.0
        win._email_busy = True
        win._check_scheduled_email()
        self.assertEqual(started, [])
        win._email_busy = False

        # daily_auto off -> skipped
        win._load_mail_config = lambda: self._mail_cfg(daily_auto=False)
        win._check_scheduled_email()
        self.assertEqual(started, [])

        # cloud connected owns the scheduler -> skipped
        win._load_mail_config = lambda: cfg
        win._load_sync_config = lambda: FakeSyncCfg(configured=True, enabled=True)
        with patch.object(ss, "cloud_configured", return_value=True):
            win._check_scheduled_email()
        self.assertEqual(started, [])

    def test_email_worker_cloud_recipients_mark_sent_and_fallback(self):
        win = self.make_window()
        cfg = self._mail_cfg()
        sync_cfg = FakeSyncCfg(configured=True, enabled=True)
        win._load_mail_config = lambda: cfg
        win._load_sync_config = lambda: sync_cfg
        sent = []
        win._email_send = lambda send_cfg, entries, today=None, days_ahead=None: (
            sent.append({"addrs": list(send_cfg.to_addrs),
                         "days": days_ahead, "count": len(entries)})
            or {"subject": "Spoilage report", "sent_to": "cloud@example.com"})
        marks = []
        win._mark_report_sent_cloud = lambda config=None, timeout=None: marks.append(
            (config, timeout))
        win._fetch_report_settings_cloud = (
            lambda config=None, timeout=None: {"effective": ["cloud@example.com"]})

        with patch.object(ss, "cloud_configured", return_value=True):
            win._start_email_worker(trigger="scheduled")
            drain_workers(win)
        self.assertEqual(sent[-1]["addrs"], ["cloud@example.com"])
        self.assertEqual(sent[-1]["days"], sd.REPORT_DAYS)
        self.assertEqual(len(marks), 1)
        self.assertIs(marks[0][0], sync_cfg)
        self.assertEqual(marks[0][1], 8)
        self.assertEqual(win.store.get_meta("last_daily_email_date"),
                         TODAY.isoformat())
        self.assertTrue(win.store.get_meta("last_daily_email_at"))
        self.assertIn("Email sent (scheduled): Spoilage report → cloud@example.com",
                      win.log_edit.toPlainText())
        self.assertFalse(win._email_busy)

        # cloud recipients unavailable -> logs warning and uses local config
        win._clear_log()
        sent.clear()
        marks.clear()

        def fail_fetch(config=None, timeout=None):
            raise RuntimeError("fetch failed")

        win._fetch_report_settings_cloud = fail_fetch
        with patch.object(ss, "cloud_configured", return_value=True):
            win._start_email_worker(trigger="manual")
            drain_workers(win)
        self.assertEqual(sent[-1]["addrs"], ["ops@example.com"])
        self.assertEqual(len(marks), 1)  # still marks sent after successful send
        text = win.log_edit.toPlainText()
        self.assertIn("Cloud recipient list unavailable, using local mail config: "
                      "fetch failed", text)
        self.assertIn("Email sent (manual): Spoilage report → cloud@example.com", text)

        # busy handling: manual logs, scheduled stays quiet
        win._clear_log()
        workers_before = len(win._workers)
        win._email_busy = True
        win._start_email_worker(trigger="manual")
        self.assertEqual(len(win._workers), workers_before)
        self.assertIn("Email is already being sent…", win.log_edit.toPlainText())
        win._clear_log()
        win._start_email_worker(trigger="scheduled")
        self.assertNotIn("Email is already being sent…", win.log_edit.toPlainText())
        win._email_busy = False

    def test_maybe_sync_auto_dirty_throttle_and_pull_throttle(self):
        win = self.make_window()
        cfg = FakeSyncCfg(configured=True, enabled=True)
        win._load_sync_config = lambda: cfg
        calls = []
        win._start_sync_worker = lambda trigger="manual", cfg=None: calls.append(
            (trigger, cfg))
        with patch.object(ss, "cloud_configured", return_value=True):
            win.store.set_meta("dirty", "1")
            win._last_sync_attempt = 0.0
            win._maybe_sync_auto()
            self.assertEqual(calls, [("auto", cfg)])
            # 5 s dirty throttle
            calls.clear()
            win._last_sync_attempt = time.monotonic()
            win._maybe_sync_auto()
            self.assertEqual(calls, [])
            # clean -> periodic pull, then 15 s pull throttle
            win.store.set_meta("dirty", "0")
            win._last_cloud_pull_attempt = 0.0
            win._maybe_sync_auto()
            self.assertEqual(calls, [("pull", cfg)])
            calls.clear()
            win._maybe_sync_auto()
            self.assertEqual(calls, [])
            # busy / shutting down skip
            win._sync_busy = True
            win._maybe_sync_auto()
            self.assertEqual(calls, [])
            win._sync_busy = False
            win._shutting_down = True
            win._maybe_sync_auto()
            self.assertEqual(calls, [])
            win._shutting_down = False
            # not configured -> no call
            win._load_sync_config = lambda: ss.SyncConfig(enabled=False)
            with patch.object(ss, "cloud_configured", return_value=False):
                win._maybe_sync_auto()
            self.assertEqual(calls, [])

    def test_sync_worker_cloud_only_dirty_clear_and_changed_upcs(self):
        win = self.make_window()
        cfg = FakeSyncCfg(configured=False, enabled=True, problems=["no repo"])
        win._load_sync_config = lambda: cfg
        mirrored = []
        win._sync_changed_inventory_stocks = (
            lambda upcs, log=False: mirrored.append((list(upcs), log)))
        cloud_results = [{
            "changed_local": True, "changed_upcs": [MILK_UPC],
            "applied": {"created": 1}, "cloud_entries": 3,
        }]
        win._cloud_sync_fn = lambda config, store, catalog: cloud_results.pop(0)
        win.store.set_meta("dirty", "1")
        win._clear_log()
        with patch.object(ss, "cloud_configured", return_value=True):
            win._start_sync_worker(trigger="manual", cfg=cfg)
            drain_workers(win)
        self.assertEqual(mirrored, [([MILK_UPC], False)])
        self.assertEqual(win.store.get_meta("dirty"), "0")
        self.assertIn("Cloud sync (manual): created 1 — 3 cloud entries",
                      win.log_edit.toPlainText())

        # revision changed during cloud request -> dirty is preserved
        win.store.set_meta("dirty", "1")
        def cloud_bumps_rev(config, store, catalog):
            store.set_meta("revision", "777")
            return {"cloud_entries": 0}
        win._cloud_sync_fn = cloud_bumps_rev
        win._clear_log()
        with patch.object(ss, "cloud_configured", return_value=True):
            win._start_sync_worker(trigger="manual", cfg=cfg)
            drain_workers(win)
        self.assertEqual(win.store.get_meta("dirty"), "1")
        self.assertIn("Cloud sync (manual): up to date (0 entries)",
                      win.log_edit.toPlainText())

    def test_github_backup_decision(self):
        win = self.make_window()
        cfg = FakeSyncCfg(configured=True, enabled=True)
        win._load_sync_config = lambda: cfg
        calls = []
        win._github_sync_fn = lambda config, store, catalog: (
            calls.append("github") or {
                "files": ["a.json"], "repo": "org/repo",
                "uploaded_at": "2026-12-22T00:00:00Z", "report_count": 2})
        win._cloud_sync_fn = lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("cloud should not run"))
        with patch.object(ss, "cloud_configured", return_value=False):
            # auto with clean store -> no backup
            win.store.set_meta("dirty", "0")
            win._start_sync_worker(trigger="auto", cfg=cfg)
            drain_workers(win)
            self.assertEqual(calls, [])
            # pull -> no backup
            win._start_sync_worker(trigger="pull", cfg=cfg)
            drain_workers(win)
            self.assertEqual(calls, [])
            # manual -> backup even when clean
            win._clear_log()
            win._start_sync_worker(trigger="manual", cfg=cfg)
            drain_workers(win)
            self.assertEqual(calls, ["github"])
            self.assertIn(
                "Backup sync (manual): uploaded 1 files to org/repo "
                "(2 expiring items) at 2026-12-22T00:00:00Z",
                win.log_edit.toPlainText())
            # auto with dirty store -> backup
            win.store.set_meta("dirty", "1")
            calls.clear()
            win._clear_log()
            win._start_sync_worker(trigger="auto", cfg=cfg)
            drain_workers(win)
            self.assertEqual(calls, ["github"])
            self.assertIn("Backup sync (auto): uploaded 1 files to org/repo",
                          win.log_edit.toPlainText())

    def test_sync_failure_logging_suppression_and_backup_errors(self):
        win = self.make_window()
        # cloud only (github disabled) -> failure logs with retry suffix
        cfg = FakeSyncCfg(configured=False, enabled=True, problems=["no repo"])
        win._load_sync_config = lambda: cfg
        win._cloud_sync_fn = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("offline"))
        with patch.object(ss, "cloud_configured", return_value=True):
            win._clear_log()
            win._start_sync_worker(trigger="auto", cfg=cfg)
            drain_workers(win)
            text = win.log_edit.toPlainText()
            self.assertIn(
                "Cloud sync (auto) unavailable: offline — will retry automatically when online.",
                text)
            self.assertTrue(win._sync_fail_logged)
            win._clear_log()
            win._start_sync_worker(trigger="auto", cfg=cfg)
            drain_workers(win)
            self.assertNotIn("Cloud sync (auto) unavailable",
                             win.log_edit.toPlainText())
            win._clear_log()
            win._start_sync_worker(trigger="manual", cfg=cfg)
            drain_workers(win)
            self.assertIn("Cloud sync (manual) unavailable: offline",
                          win.log_edit.toPlainText())
            self.assertNotIn("will retry automatically",
                             win.log_edit.toPlainText())

        # cloud success + github failure
        both = FakeSyncCfg(configured=True, enabled=True)
        win._load_sync_config = lambda: both
        win._cloud_sync_fn = lambda config, store, catalog: {
            "cloud_entries": 0, "applied": {}}
        win._github_sync_fn = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("gh down"))
        win._sync_fail_logged = False
        win.store.set_meta("dirty", "0")
        with patch.object(ss, "cloud_configured", return_value=True):
            win._clear_log()
            win._start_sync_worker(trigger="manual", cfg=both)
            drain_workers(win)
            text = win.log_edit.toPlainText()
            self.assertIn("Cloud sync (manual): up to date (0 entries)", text)
            self.assertIn(
                "Backup sync (manual) unavailable: gh down — D1 sync still "
                "succeeded; will retry automatically.", text)
            # auto backup failure logs once, then suppressed
            win._sync_fail_logged = False
            win.store.set_meta("dirty", "1")
            win._clear_log()
            win._start_sync_worker(trigger="auto", cfg=both)
            drain_workers(win)
            text = win.log_edit.toPlainText()
            self.assertIn("Backup sync (auto) unavailable: gh down",
                          text)
            self.assertIn("Cloud sync (auto): up to date (0 entries)", text)
            win._clear_log()
            win._start_sync_worker(trigger="auto", cfg=both)
            drain_workers(win)
            self.assertNotIn("Backup sync (auto) unavailable",
                             win.log_edit.toPlainText())
            self.assertIn("Cloud sync (auto): up to date (0 entries)",
                          win.log_edit.toPlainText())

    def test_sync_pull_quiet_and_conflict_field_detail(self):
        win = self.make_window()
        cfg = FakeSyncCfg(configured=False, enabled=True, problems=["no repo"])
        win._load_sync_config = lambda: cfg
        results = [
            {"changed_local": False, "applied": {}, "cloud_entries": 4,
             "conflicts": []},
            {"changed_local": True, "applied": {"updated": 1},
             "cloud_entries": 4, "changed_upcs": [],
             "conflicts": [{"field": "quantity"}, {"field": "note", "label": "Note"}]},
        ]
        win._cloud_sync_fn = lambda config, store, catalog: results.pop(0)
        with patch.object(ss, "cloud_configured", return_value=True):
            win._clear_log()
            win._start_sync_worker(trigger="pull", cfg=cfg)
            drain_workers(win)
            self.assertEqual(win.log_edit.toPlainText(), "")
            win._clear_log()
            win._start_sync_worker(trigger="pull", cfg=cfg)
            drain_workers(win)
            text = win.log_edit.toPlainText()
            self.assertIn("Cloud sync (pull): updated 1 — 4 cloud entries", text)
            self.assertIn(
                "Cloud sync kept cloud value(s) for conflicting field(s): Note, quantity",
                text)

    def test_shutdown_final_sync_and_clean_skip(self):
        win = self.make_window("shutdown.db")
        cfg = FakeSyncCfg(configured=True, enabled=True)
        win._load_sync_config = lambda: cfg
        cloud_calls = []
        gh_calls = []
        win._cloud_sync_fn = lambda config, store, catalog: (
            cloud_calls.append(config) or {"cloud_entries": 0})
        win._github_sync_fn = lambda config, store, catalog: (
            gh_calls.append(config) or {"files": [], "repo": "org/repo",
                                        "uploaded_at": "t", "report_count": 0})
        win.store.set_meta("dirty", "1")
        win._clear_log()
        with patch.object(ss, "cloud_configured", return_value=True):
            win.shutdown()
        self.assertIn("Shutting down — final cloud sync…", win.log_edit.toPlainText())
        self.assertEqual(len(cloud_calls), 1)
        self.assertEqual(len(gh_calls), 1)
        with self.assertRaises(Exception):
            win.store.get_meta("dirty")
        # second shutdown is a no-op
        win.shutdown()
        self.assertEqual(len(cloud_calls), 1)
        self.assertEqual(len(gh_calls), 1)

        # clean cloud-connected store with no pending deletions -> no sync
        win2 = self.make_window("shutdown2.db")
        cloud_only = FakeSyncCfg(configured=False, enabled=True, problems=["no repo"])
        win2._load_sync_config = lambda: cloud_only
        win2._cloud_sync_fn = lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("cloud should not run"))
        win2._github_sync_fn = lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("github should not run"))
        win2._clear_log()
        with patch.object(ss, "cloud_configured", return_value=True):
            win2.shutdown()
        self.assertNotIn("Shutting down — final cloud sync…",
                         win2.log_edit.toPlainText())

    def test_close_event_stops_timer_and_shuts_down(self):
        win = self.make_window("close.db", auto_timer=True)
        self.assertTrue(win._tick_timer.isActive())
        win.close()
        self.assertTrue(win._shutting_down)
        self.assertFalse(win._tick_timer.isActive())


if __name__ == "__main__":
    unittest.main(verbosity=2)
