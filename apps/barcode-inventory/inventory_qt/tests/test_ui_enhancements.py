"""GUI feature tests for the Barcode Inventory PySide6 enhancements:
Status pills, Columns menu/persistence, sticky first column, copy helpers,
toast feedback, and consistent interactive heading resize modes.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent
REPO_ROOT = APP_DIR.parent
for _p in (str(APP_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtCore import QEvent, QSettings, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QApplication, QHeaderView, QMessageBox

from suiteqt.tableview import (
    ColumnController,
    copy_cell,
    copy_selection,
    enable_frozen_first_column,
    install_table_copy,
)
from suiteqt.preferences import Preferences, SettingsDialog
from suiteqt.theme import apply_theme
from suiteqt.widgets import InlineEditDelegate, StatusPillDelegate
from inventory_qt.app import InventoryMainWindow
from inventory_qt.models import STATUS_PILL_COLORS, status_display, table_columns

APP = QApplication.instance() or QApplication([])
apply_theme(APP)

def _valid_upc(seed: str) -> str:
    """Build a valid 12-digit UPC-A from an 11-digit prefix."""
    total = 0
    for i, ch in enumerate(seed):
        total += int(ch) * (3 if i % 2 == 0 else 1)
    return seed + str((10 - total % 10) % 10)


UPC_OK = _valid_upc("99900016100")
UPC_LOW = _valid_upc("99900016101")
UPC_OUT = _valid_upc("99900016102")
UPC_MISSING = _valid_upc("99900016103")


class InventoryEnhancementTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="inventory-ui-enh-")
        self.tmp = Path(self._tmp.name)
        self.dbdir = self.tmp / "databases"
        self.win = InventoryMainWindow(
            databases_dir=self.dbdir, offline=True,
            workflow_state_path=self.tmp / "workflow-session.json",
            cloud_config_path=self.tmp / "cloud-sync.json")
        self.win.show()
        QTest.qWait(15)

    def tearDown(self):
        try:
            self.win.prepare_close()
            self.win.close()
        except Exception:
            pass
        self._tmp.cleanup()

    def _seed(self):
        w = self.win
        w.db.record_scan(UPC_OK, {
            "title": "Apple Juice", "brand": "Test", "category": "Beverages",
            "size": "1 L", "srp": 3.5, "cost": 2.0, "lookup_status": "found"},
            [], 8)
        w.db.record_scan(UPC_LOW, {
            "title": "Low Chips", "brand": "Bravo", "category": "Snacks",
            "size": "200 g", "srp": 2.25, "cost": 1.1, "lookup_status": "found"},
            [], 1)
        w.db.record_scan(UPC_OUT, {
            "title": "Out Item", "brand": "C", "category": "Misc",
            "size": "", "srp": 0, "cost": 0, "lookup_status": "found"}, [], 0)
        w.db.record_scan(UPC_MISSING, {
            "title": "Unknown Item", "brand": "", "category": "Misc",
            "size": "", "srp": 0, "cost": 0, "lookup_status": "not_found"},
            [], 0)
        w.refresh_list()

    def test_status_pills_columns_menu_copy_and_frozen_column(self):
        w = self.win
        self._seed()
        self.assertEqual(w.model.columnCount(), 10)
        headings = [w.model.headerData(i, Qt.Orientation.Horizontal)
                    for i in range(w.model.columnCount())]
        self.assertIn("Status", headings)
        self.assertEqual(headings[-1], "Database")
        status_idx = w.column_controller.key_to_index["status"]
        self.assertEqual(w.model.data(w.model.index(w.model.index_of_key(UPC_OK),
                                                     status_idx),
                                      Qt.ItemDataRole.DisplayRole), "OK")
        rows = {r["upc"]: r for r in w.model.rows}
        self.assertNotIn(UPC_MISSING, rows)
        self.assertEqual(status_display(rows[UPC_LOW]), "LOW")
        self.assertEqual(status_display(rows[UPC_OUT]), "OUT")
        # Not-found rows are isolated behind the Product-menu/quick-filter toggle
        self.assertEqual(w.filter_chips["notfound"].text(), "Not found (1)")
        self.assertEqual(w.show_not_found_action.text(), "Show not found products (1)")
        w.show_not_found_action.trigger()
        self.assertTrue(w.filter_chips["notfound"].isChecked())
        rows = {r["upc"]: r for r in w.model.rows}
        self.assertEqual(list(rows), [UPC_MISSING])
        self.assertEqual(status_display(rows[UPC_MISSING]), "Not found")
        w.show_not_found_action.trigger()
        self.assertFalse(w.filter_chips["notfound"].isChecked())
        self.assertIn(UPC_OK, [r["upc"] for r in w.model.rows])
        self.assertIsInstance(w.table.itemDelegateForColumn(status_idx),
                              StatusPillDelegate)
        # every heading is interactive & movable (no Stretch column)
        header = w.table.horizontalHeader()
        self.assertTrue(header.sectionsMovable())
        for idx in range(w.model.columnCount()):
            self.assertEqual(header.sectionResizeMode(idx),
                             QHeaderView.ResizeMode.Interactive)
        # Columns menu exposes checkable actions + show all / reset
        menu = w.column_controller.build_menu()
        labels = [a.text() for a in menu.actions()]
        self.assertEqual(labels[:10], headings)
        self.assertIn("Show all columns", labels)
        self.assertIn("Reset column order & widths", labels)
        # hide + show status column
        w.column_controller.action_for("status").setChecked(False)
        self.assertTrue(w.table.isColumnHidden(status_idx))
        w.column_controller.action_for("status").setChecked(True)
        self.assertFalse(w.table.isColumnHidden(status_idx))
        # drag reordering keeps the pinned UPC column at visual 0
        brand_idx = w.column_controller.key_to_index["brand"]
        header.moveSection(header.visualIndex(brand_idx), 1)
        self.assertEqual(header.visualIndex(0), 0)
        self.assertEqual(header.logicalIndex(1), brand_idx)
        # manual width edits work forward for every column (no reverse/stretch)
        for idx in (0, 1, status_idx):
            before = w.table.columnWidth(idx)
            w.table.setColumnWidth(idx, before + 25)
            self.assertEqual(w.table.columnWidth(idx), before + 25)
        # sticky left column overlay is hidden at scroll offset 0 (seam-free)
        frozen = w.table._suite_frozen
        self.assertFalse(frozen.frozen.isVisible())
        w.resize(880, 650)
        QTest.qWait(25)
        self.assertGreater(w.table.horizontalScrollBar().maximum(), 0)
        w.table.horizontalScrollBar().setValue(60)
        QTest.qWait(10)
        self.assertTrue(frozen.frozen.isVisible())
        self.assertEqual(frozen.frozen.geometry().width(), w.table.columnWidth(0))
        w.column_controller.action_for("upc").setChecked(False)
        self.assertFalse(frozen.frozen.isVisible())
        w.column_controller.action_for("upc").setChecked(True)
        w.table.horizontalScrollBar().setValue(60)
        QTest.qWait(10)
        self.assertTrue(frozen.frozen.isVisible())
        w.table.horizontalScrollBar().setValue(0)
        QTest.qWait(10)
        self.assertFalse(frozen.frozen.isVisible())
        # copy helpers + context menu/Ctrl+C wiring
        w.select_row(UPC_OK)
        self.assertEqual(copy_selection(w.table).split("\t")[0], UPC_OK)
        self.assertEqual(copy_cell(w.table, w.model.index(0, 0)),
                         w.model.rows[0]["upc"])
        self.assertEqual(w.table.contextMenuPolicy(),
                         Qt.ContextMenuPolicy.CustomContextMenu)
        self.assertTrue(callable(getattr(w.table, "_suite_context_handler", None)))
        self.assertTrue(hasattr(w.table, "_suite_copy_shortcut"))

    def test_toast_feedback_for_invalid_and_saved_actions(self):
        w = self.win
        self._seed()
        # invalid input -> error toast (activity log still records detail)
        w.process_scan("abc")
        self.assertIn("Ignored non-numeric input", w.log_text())
        self.assertEqual(w._suite_toast_label.text(), "Invalid UPC/EAN: abc")
        self.assertTrue(w._suite_toast_label.isVisible())
        # bad check digit -> warning toast + still logs (later success toast
        # replaces the visible message, so spy on the calls)
        bad = UPC_OK[:-1] + str((int(UPC_OK[-1]) + 1) % 10)  # invalid check digit
        seen = []
        real_toast = w._toast

        def _spy(msg, kind="info", ms=2600):
            seen.append((msg, kind))
            return real_toast(msg, kind, ms)

        w._toast = _spy
        w.process_scan(bad)
        w._toast = real_toast
        self.assertTrue(any("Invalid GTIN" in m and k == "warning"
                            for m, k in seen), seen)
        self.assertIn("GTIN check digit failed", w.log_text())
        # save a category -> success toast, log retains detail
        w.select_row(UPC_OK)
        target_cat = w.category_reg.list_categories()[0]
        self.assertTrue(w.set_category_for_code(UPC_OK, target_cat))
        self.assertIn("Category saved", w._suite_toast_label.text())
        self.assertIn(f"category set to '{target_cat}'", w.log_text())
        # scanning an existing found product gives a Saved toast
        w.process_scan(UPC_OK)
        self.assertIn("Saved 1 unit", w._suite_toast_label.text())
        self.assertGreater(
            int(w.db.get(UPC_OK)["quantity_on_hand"]), 8)



    def test_audit_dialog_qty_burst_and_confirm_enter(self):
        import dialogs as dialogs_mod
        from dialogs import InventoryAuditDialog
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent
        w = self.win
        w.db.record_scan(UPC_OK, {
            "title": "Audit Milk", "brand": "Test", "category": "Beverages",
            "size": "1 L", "srp": 3.5, "cost": 2.0, "lookup_status": "found"}, [], 5)
        w.refresh_list()
        row = w.db.get(UPC_OK)
        dlg = InventoryAuditDialog(
            w, UPC_OK, row,
            spoilage={"ok": True, "shelf": 5, "backstock": 0, "total": 5, "lots": 1})
        self.assertEqual(dlg.stage, "entry")
        # burst of 12 digits typed into qty restores pre-burst qty and stores next UPC
        next_code = "999000161088"
        clock = iter([0.0 + i * 0.005 for i in range(60)])

        def _key(ch):
            return QKeyEvent(QEvent.Type.KeyPress,
                             getattr(Qt.Key, f"Key_{ch}"), Qt.KeyboardModifier.NoModifier, ch)

        with patch.object(dialogs_mod.time, "monotonic", side_effect=lambda: next(clock)):
            for ch in next_code:
                QApplication.sendEvent(dlg.qty_edit, _key(ch))
        self.assertEqual(dlg.qty_edit.text(), "5")
        self.assertTrue(dlg._scanner_active)
        self.assertEqual("".join(dlg._scanner_digits), next_code)
        # Enter reviews the restored count then moves to the confirm stage
        handled = []
        w._handle_code = handled.append
        dlg._on_return()
        self.assertEqual(dlg.stage, "confirm")
        self.assertEqual(dlg._value, 5)
        self.assertEqual(dlg._next_code, next_code)
        # Enter at the confirm stage confirms (dialog-wide Return behavior)
        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                                    Qt.KeyboardModifier.NoModifier, "\r"))
        self.assertEqual(handled, [next_code])
        self.assertEqual(w.db.get(UPC_OK)["quantity_on_hand"], 5)

    def test_scanner_table_focus_wipe_cancel_and_default_spoilage_callback(self):
        import suiteqt.scan as scan_mod
        from PySide6.QtWidgets import QTableView
        from unittest.mock import patch
        import app as app_mod
        self.assertNotIn(QTableView, scan_mod.SKIP_WIDGETS)
        table = QTableView()
        seen = []
        flt = scan_mod.ScannerBurstFilter(seen.append)
        clock = iter([0.0 + i * 0.005 for i in range(30)])
        keys = [QKeyEvent(QEvent.Type.KeyPress, getattr(Qt.Key, f"Key_{ch}"),
                          Qt.KeyboardModifier.NoModifier, ch)
                for ch in "999000161001"]
        keys.append(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                              Qt.KeyboardModifier.NoModifier, "\r"))
        with patch.object(QApplication, "focusWidget", return_value=table), \
                patch.object(scan_mod.time, "monotonic", side_effect=lambda: next(clock)):
            for ev in keys:
                flt.eventFilter(table, ev)
        self.assertEqual(seen, ["999000161001"])
        # wipe-and-refresh cancels pending lookup jobs first
        w = self.win
        job = {"db": "default", "code": UPC_OK, "cancelled": False}
        w._pending_jobs["default"] = {UPC_OK: job}
        with patch.object(w.db, "close"):
            w._cloud_sync_before_wipe()
        self.assertTrue(job["cancelled"])
        self.assertEqual(w._pending_jobs, {})
        # default spoilage launcher calls the upstream sibling launcher
        calls = []
        with patch.object(app_mod.spoilage_bridge, "launch_spoilage_check",
                          side_effect=lambda *a: (calls.append(a), (True, "ok"))[1]):
            ok, msg = app_mod.default_spoilage_link_callback(
                "https://example.invalid/x", {"code": UPC_OK, "shelf": 1,
                                              "backstock": 2, "total": 3})
        self.assertTrue(ok)
        self.assertEqual(calls, [(UPC_OK, 1, 2, 3)])

    def test_details_dialog_nonmodal_keyboard_enter_and_ctrl_enter(self):
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent
        w = self.win
        self._seed()
        dlg = w.show_details(UPC_OK)
        self.assertIsNotNone(dlg)
        self.assertFalse(dlg.isModal())
        self.assertTrue(dlg.isVisible())
        dlg.line_edits["brand"].setText("Keyboard Brand")
        QApplication.sendEvent(
            dlg.line_edits["brand"],
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                      Qt.KeyboardModifier.NoModifier, "\r"))
        QApplication.processEvents()
        self.assertFalse(dlg.isVisible())
        self.assertEqual(w.db.get(UPC_OK)["brand"], "Keyboard Brand")
        # Ctrl+Enter saves & closes from a multiline field
        dlg2 = w.show_details(UPC_OK)
        self.assertTrue(dlg2.isVisible())
        dlg2.text_edits["description"].setPlainText("Saved via Ctrl+Enter")
        QApplication.sendEvent(
            dlg2.text_edits["description"],
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                      Qt.KeyboardModifier.ControlModifier, "\r"))
        QApplication.processEvents()
        self.assertEqual(w.db.get(UPC_OK)["description"], "Saved via Ctrl+Enter")
        self.assertFalse(dlg2.isVisible())
        # inline category overlay is wider than the narrow table cell
        w.select_row(UPC_OK)
        combo = w._open_inline_category_editor(UPC_OK)
        self.assertIsNotNone(combo)
        self.assertGreaterEqual(combo.width(), 240)
        self.assertIs(combo.parent(), w.table.viewport())
        w._close_inline_category_editor()



    def test_search_shortcut_match_count_edit_and_unsaved_guard(self):
        from PySide6.QtWidgets import QMessageBox
        w = self.win
        self._seed()
        self.assertEqual(w.match_label.text(), "3 shown")
        w.search_entry.setText("Apple")
        self.assertEqual(w.match_label.text(), "1 match(es)")
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_OK])
        # search shortcut map + F5 refresh + Esc clears search
        for key in ("search", "refresh", "edit", "delete", "undo", "export"):
            self.assertIn(key, w._suite_shortcuts)
        w._suite_shortcuts["refresh"].activated.emit()
        QTest.keyClick(w.search_entry, Qt.Key.Key_Escape)
        self.assertEqual(w.search_entry.text(), "")
        self.assertEqual(w.match_label.text(), "3 shown")
        # F2 opens the non-modal product details dialog
        w.select_row(UPC_OK)
        with patch.object(QApplication, "focusWidget", return_value=w.table):
            w._suite_shortcuts["edit"].activated.emit()
        self.assertTrue(w._details_dialogs)
        dlg = w._details_dialogs[-1]
        self.assertTrue(dlg.isVisible())
        # editing + closing prompts to discard; cancelling keeps it open
        dlg.set_field("brand", "Dirty Brand")
        self.assertTrue(dlg.is_dirty())
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.No) as q:
            dlg.reject()
            q.assert_called_once()
            self.assertTrue(dlg.isVisible())
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes) as q:
            dlg.reject()
            q.assert_called_once()
            self.assertFalse(dlg.isVisible())
        self.assertEqual(w.db.get(UPC_OK)["brand"], "Test")

    def test_window_state_search_and_sort_persist_with_settings(self):
        ini = self.tmp / "ui-settings.ini"
        env = {"SUITEQT_PERSIST_UI": "1", "SUITEQT_SETTINGS_PATH": str(ini)}
        with patch.dict(os.environ, env, clear=False):
            w1 = InventoryMainWindow(
                databases_dir=self.dbdir, offline=True,
                workflow_state_path=self.tmp / "workflow-session.json",
                cloud_config_path=self.tmp / "cloud-sync.json")
            w1.show()
            QTest.qWait(15)
            w1._seed() if hasattr(w1, "_seed") else None
            w1.db.record_scan(UPC_OK, {
                "title": "Persisted Juice", "brand": "Test", "category": "Beverages",
                "size": "1 L", "srp": 3.5, "cost": 2.0,
                "lookup_status": "found"}, [], 8)
            w1.refresh_list()
            w1.search_entry.setText("Persisted")
            w1._sort_by("title")
            self.assertEqual(w1._sort_col, "title")
            w1.prepare_close()
            w1.close()
            QApplication.processEvents()
            w2 = InventoryMainWindow(
                databases_dir=self.dbdir, offline=True,
                workflow_state_path=self.tmp / "workflow-session.json",
                cloud_config_path=self.tmp / "cloud-sync.json")
            w2.show()
            QTest.qWait(15)
            self.assertEqual(w2.search_entry.text(), "Persisted")
            self.assertEqual(w2._sort_col, "title")
            self.assertEqual(w2._window_state.value("search"), "Persisted")
            self.assertEqual([r["upc"] for r in w2.model.rows], [UPC_OK])
            # A persisted quick filter that matches nothing must not open the
            # app to an empty table; it is cleared on startup.
            w2.filter_chips["discontinued"].setChecked(True)
            self.assertEqual(w2.model.rows, [])
            self.assertEqual(w2._window_state.value("quick_filters"),
                             "discontinued")
            w2.prepare_close()
            w2.close()
            QApplication.processEvents()
            w3 = InventoryMainWindow(
                databases_dir=self.dbdir, offline=True,
                workflow_state_path=self.tmp / "workflow-session.json",
                cloud_config_path=self.tmp / "cloud-sync.json")
            w3.show()
            QTest.qWait(15)
            self.assertFalse(w3.filter_chips["discontinued"].isChecked())
            self.assertEqual(w3._window_state.value("quick_filters"), "")
            self.assertEqual([r["upc"] for r in w3.model.rows], [UPC_OK])
            self.assertEqual(w3.match_label.text(), "1 match(es)")
            w3.prepare_close()
            w3.close()
            QApplication.processEvents()



    def test_quick_filters_diagnostics_and_shortcut_help(self):
        w = self.win
        self._seed()
        w.db.update_fields(UPC_OK, {"discontinued": 1}, history=False)
        w.refresh_list()
        for key in ("notfound", "missing", "low", "discontinued"):
            self.assertIn(key, w.filter_chips)
        w.filter_chips["discontinued"].setChecked(True)
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_OK])
        w.filter_chips["low"].setChecked(True)  # AND: discontinued + low = none
        self.assertEqual(w.model.rows, [])
        w.clear_filters_btn.click()
        self.assertEqual(len(w.model.rows), 3)
        self.assertFalse(any(c.isChecked() for c in w.filter_chips.values()))
        self.assertEqual(w.match_label.text(), "3 shown")
        # isolate unknown products; Product-menu toggle and chip stay in sync
        w.show_not_found_action.trigger()
        self.assertTrue(w.filter_chips["notfound"].isChecked())
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_MISSING])
        self.assertEqual(w.match_label.text(), "1 shown")
        w.show_not_found_action.trigger()
        self.assertFalse(w.filter_chips["notfound"].isChecked())
        self.assertEqual(w.match_label.text(), "3 shown")
        # diagnostics + shortcuts help dialogs
        text = w._diagnostics_text()
        self.assertIn("Barcode Inventory", text)
        self.assertIn("Database path:", text)
        dlg = w._show_diagnostics()
        self.assertTrue(dlg.isVisible())
        self.assertIn("Barcode Inventory", dlg.text())
        dlg.close()
        help_dlg = w._show_shortcuts_help()
        self.assertTrue(help_dlg.isVisible())
        self.assertIn("Ctrl+F", help_dlg.text)
        help_dlg.close()



    def test_recent_databases_menu_persists_and_clears(self):
        ini = self.tmp / "recent-settings.ini"
        env = {"SUITEQT_PERSIST_UI": "1", "SUITEQT_SETTINGS_PATH": str(ini)}
        with patch.dict(os.environ, env, clear=False):
            w = InventoryMainWindow(
                databases_dir=self.dbdir, offline=True,
                workflow_state_path=self.tmp / "workflow-session.json",
                cloud_config_path=self.tmp / "cloud-sync.json")
            w.show()
            QTest.qWait(15)
            ok, label = w.create_database("Dairy")
            self.assertTrue(ok, label)
            self.assertEqual(w.label, "Dairy")
            w._switch_db("Default")
            recent = w._recent_databases()
            self.assertEqual(recent[:2], ["Default", "Dairy"])
            texts = [a.text() for a in w.recent_menu.actions()]
            self.assertIn("Default", texts)
            self.assertIn("Dairy", texts)
            # triggering the recent action switches back to that database
            act = next(a for a in w.recent_menu.actions() if a.text() == "Dairy")
            act.trigger()
            self.assertEqual(w.label, "Dairy")
            self.assertEqual(w._recent_databases()[0], "Dairy")
            w._clear_recent_databases()
            self.assertEqual(w._recent_databases(), [])
            w.prepare_close()
            w.close()
            QApplication.processEvents()


class InventoryNewWaveTests(unittest.TestCase):
    """GUI features #11 bulk actions, #16 inline editing, #16a compact menus, #20 settings."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="inventory-new-wave-")
        self.tmp = Path(self._tmp.name)
        self.dbdir = self.tmp / "databases"
        self.win = InventoryMainWindow(
            databases_dir=self.dbdir, offline=True,
            workflow_state_path=self.tmp / "workflow-session.json",
            cloud_config_path=self.tmp / "cloud-sync.json")
        self.win.show()
        QTest.qWait(15)

    def tearDown(self):
        try:
            self.win.prepare_close()
            self.win.close()
        except Exception:
            pass
        apply_theme(APP, mode="light")
        self._tmp.cleanup()

    def _seed(self):
        w = self.win
        w.db.record_scan(UPC_OK, {
            "title": "Apple Juice", "brand": "Test", "category": "Beverages",
            "size": "1 L", "srp": 3.5, "cost": 2.0, "lookup_status": "found"},
            [], 8)
        w.db.record_scan(UPC_LOW, {
            "title": "Low Chips", "brand": "Bravo", "category": "Snacks",
            "size": "200 g", "srp": 2.25, "cost": 1.1, "lookup_status": "found"},
            [], 1)
        w.db.record_scan(UPC_OUT, {
            "title": "Out Item", "brand": "C", "category": "Misc",
            "size": "", "srp": 0, "cost": 0, "lookup_status": "found"}, [], 0)
        w.refresh_list()

    def test_compact_dropdown_menus_and_multi_select_bulk_actions(self):
        from PySide6.QtGui import QAction
        w = self.win
        self._seed()
        for attr in ("databases_btn", "sync_menu_btn", "product_btn", "tools_btn",
                     "categories_btn", "audit_menu_btn", "bulk_btn", "columns_btn"):
            btn = getattr(w, attr)
            self.assertIsNotNone(btn.menu(), attr)
            self.assertTrue(bool(btn.property("hasMenu")), attr)
            self.assertNotIn("▾", btn.text())
        from PySide6.QtWidgets import QComboBox
        self.assertIsInstance(w.db_combo, QComboBox)
        self.assertIsInstance(w.table_cat_combo, QComboBox)
        # grouped actions kept compatibility attributes as QActions on menus
        self.assertIsInstance(w.live_btn, QAction)
        self.assertTrue(w.live_btn.isCheckable())
        self.assertIsInstance(w.audit_lost_btn, QAction)
        self.assertTrue(w.audit_lost_btn.isCheckable())
        self.assertEqual(w.audit_lost_btn.text(), "Audit lost tags")
        self.assertIsInstance(w.audit_product_btn, QAction)
        self.assertTrue(w.audit_product_btn.isCheckable())
        self.assertEqual(w.audit_product_btn.text(), "Audit product catalog")
        self.assertIsInstance(w.details_btn, QAction)
        self.assertEqual(w.details_btn.text(), "Details…")
        menus = [a.menu() for a in w.menuBar().actions() if a.menu() is not None]
        self.assertTrue(any("Settings…" in [b.text() for b in m.actions()]
                            for m in menus))
        self.assertIn("settings", w._suite_shortcuts)

        # multi-select two rows → archive/clear discontinued
        w._select_codes([UPC_OK, UPC_LOW])
        self.assertEqual(set(w.selected_codes()), {UPC_OK, UPC_LOW})
        self.assertTrue(w.archive_discontinued_action.isEnabled())
        self.assertTrue(w.clear_discontinued_action.isEnabled())
        self.assertEqual(w._archive_discontinued_selected(), 2)
        self.assertTrue(w.db.get(UPC_OK)["discontinued"])
        self.assertTrue(w.db.get(UPC_LOW)["discontinued"])
        w._select_codes([UPC_OK, UPC_LOW])
        self.assertEqual(w._clear_discontinued_selected(), 2)
        self.assertFalse(w.db.get(UPC_OK)["discontinued"])
        self.assertFalse(w.db.get(UPC_LOW)["discontinued"])

        # bulk manually-populated context/menu actions (mark + clear)
        self.assertIsInstance(w.mark_manually_populated_action, QAction)
        self.assertIsInstance(w.clear_manually_populated_action, QAction)
        w._select_codes([UPC_OK, UPC_LOW])
        self.assertTrue(w.mark_manually_populated_action.isEnabled())
        self.assertTrue(w.clear_manually_populated_action.isEnabled())
        self.assertEqual(w._mark_manually_populated_selected(), 2)
        self.assertEqual(w.db.get(UPC_OK)["manually_populated"], 1)
        self.assertEqual(w.db.get(UPC_LOW)["manually_populated"], 1)
        w._select_codes([UPC_OK, UPC_LOW])
        self.assertEqual(w._clear_manually_populated_selected(), 2)
        self.assertEqual(w.db.get(UPC_OK)["manually_populated"], 0)
        self.assertEqual(w.db.get(UPC_LOW)["manually_populated"], 0)
        # right-click context actions advertise manual populate mark/clear
        w._select_codes([UPC_OK])
        ctx = {label: (fn, enabled) for label, fn, enabled in w._context_menu_actions()}
        self.assertIn("Mark manually populated", ctx)
        self.assertIn("Clear manually populated", ctx)
        self.assertTrue(ctx["Mark manually populated"][1])
        ctx["Mark manually populated"][0]()
        self.assertEqual(w.db.get(UPC_OK)["manually_populated"], 1)
        w._select_codes([UPC_OK])
        ctx = {label: (fn, enabled) for label, fn, enabled in w._context_menu_actions()}
        ctx["Clear manually populated"][0]()
        self.assertEqual(w.db.get(UPC_OK)["manually_populated"], 0)

        # bulk set category via dynamic submenu
        if not w.category_reg.list_categories():
            w.add_category("Snacks")
        categories = w.category_reg.list_categories()
        self.assertTrue(categories)
        target_cat = categories[0]
        w._select_codes([UPC_OK, UPC_LOW])
        w._rebuild_bulk_category_menu()
        menu_texts = [a.text() for a in w.bulk_category_menu.actions()]
        self.assertIn(target_cat, menu_texts)
        self.assertEqual(w._set_selected_category(target_cat), 2)
        self.assertEqual(w.db.get(UPC_OK)["category"], target_cat)
        self.assertEqual(w.db.get(UPC_LOW)["category"], target_cat)

        # export selected CSV + JSON
        w._select_codes([UPC_OK, UPC_LOW])
        csv_path = self.tmp / "selected.csv"
        self.assertEqual(w.export_selected_to(csv_path, "csv"), 2)
        csv_lines = csv_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(csv_lines), 3)
        self.assertIn(UPC_OK, csv_lines[1] + csv_lines[2])
        json_path = self.tmp / "selected.json"
        self.assertEqual(w.export_selected_to(json_path, "json"), 2)
        import json as _json
        exported = _json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual({r["upc"] for r in exported}, {UPC_OK, UPC_LOW})
        # context menu advertises the new bulk actions
        labels = [item[0] for item in w._context_menu_actions()]
        self.assertIn("Mark discontinued", labels)
        self.assertIn("Export selected as CSV…", labels)
        self.assertIn("Move to…", labels)

    def test_inline_edit_price_and_quantity_commit(self):
        w = self.win
        self._seed()
        srp_col = w._column_index("srp")
        cost_col = w._column_index("cost")
        qty_col = w._column_index("qty")
        delegate = w.table.itemDelegateForColumn(srp_col)
        self.assertIsInstance(delegate, InlineEditDelegate)
        self.assertTrue(w.table.editTriggers() & QAbstractItemView.EditTrigger.DoubleClicked)
        row = w.model.index_of_key(UPC_OK)
        w._on_inline_edit_commit(row, srp_col, 4.25)
        self.assertAlmostEqual(w.db.get(UPC_OK)["srp"], 4.25)
        row = w.model.index_of_key(UPC_OK)
        w._on_inline_edit_commit(row, cost_col, 2.75)
        self.assertAlmostEqual(w.db.get(UPC_OK)["cost"], 2.75)
        row = w.model.index_of_key(UPC_OK)
        w._on_inline_edit_commit(row, qty_col, 12)
        self.assertEqual(w.db.get(UPC_OK)["quantity_on_hand"], 12)
        self.assertIn("SRP set to 4.25", w.log_text())
        self.assertIn("quantity set to 12", w.log_text())
        # double-clicking a price cell starts inline editing instead of the dialog
        w._refresh_keep_selection([UPC_OK], prefer=UPC_OK)
        row = w.model.index_of_key(UPC_OK)
        idx = w.model.index(row, srp_col)
        before_dialogs = len(getattr(w, "_details_dialogs", []))
        w._on_row_double_clicked(idx)
        QApplication.processEvents()
        # no modal details dialog opened for inline-editable columns
        self.assertFalse(w._details_dialogs[before_dialogs:]
                         if hasattr(w, "_details_dialogs") else [])

    def test_settings_dialog_saves_prefs_confirm_table_font_and_theme(self):
        from PySide6.QtCore import QSettings
        from suiteqt import theme
        w = self.win
        self._seed()
        settings = QSettings(str(self.tmp / "settings.ini"), QSettings.Format.IniFormat)
        w.preferences = Preferences(settings)
        base_pt = w.table.font().pointSizeF()
        dlg = w._open_settings()
        self.assertIsInstance(dlg, SettingsDialog)
        self.assertTrue(dlg.isVisible())
        dlg._set_combo_data(dlg.theme_combo, "dark")
        dlg._set_combo_data(dlg.font_combo, 1.15)
        dlg.refresh_spin.setValue(45)
        dlg.confirm_check.setChecked(False)
        self.assertGreaterEqual(dlg.default_aisle_combo.findText("Default"), 0)
        dlg._set_combo_data(dlg.default_aisle_combo, "Default")
        dlg.save()
        QApplication.processEvents()
        self.assertEqual(w.preferences.get("theme"), "dark")
        self.assertEqual(w.preferences.get("table_font_scale"), 1.15)
        self.assertEqual(w.preferences.get("auto_refresh_seconds"), 45)
        self.assertFalse(w.preferences.get("confirm_before_delete"))
        self.assertEqual(w.preferences.get("default_aisle"), "Default")
        self.assertEqual(theme.current_theme_mode(), "dark")
        self.assertAlmostEqual(w.table.font().pointSizeF(), base_pt * 1.15, places=1)
        self.assertEqual(w._auto_refresh_ms(), 45_000)
        # confirm-before-delete off skips the blocking prompt
        with patch.object(QMessageBox, "question", side_effect=AssertionError("prompted")):
            self.assertTrue(w.ask_confirm("Delete", "Really?"))
        # restore defaults / light theme for later tests
        w.preferences.set("confirm_before_delete", True)
        apply_theme(APP, mode="light")
        self.assertEqual(theme.current_theme_mode(), "light")

    def test_dark_mode_row_tints_and_pills_swap_live(self):
        from PySide6.QtGui import QColor
        from suiteqt.theme import apply_theme
        from inventory_qt.models import (
            NOT_FOUND_BG, STATUS_PILL_COLORS, TAG_COLORS,
        )
        w = self.win
        self._seed()
        w.db.record_scan(UPC_MISSING, {
            "title": "Unknown Item", "brand": "", "category": "Misc",
            "size": "", "srp": 0, "cost": 0, "lookup_status": "not_found"},
            [], 1)
        w.filter_chips["notfound"].setChecked(True)
        w.refresh_list()  # rows decorated while light
        apply_theme(APP, mode="dark")
        self.assertEqual(STATUS_PILL_COLORS["ok"], ("#86EFAC", "#14532D"))
        self.assertEqual(STATUS_PILL_COLORS["low"], ("#FCD34D", "#4A3A12"))
        self.assertEqual(TAG_COLORS["not-found"], ("#4A3A12", "#FCD34D"))
        w.refresh_list()
        row = w.model.index_of_key(UPC_MISSING)
        idx = w.model.index(row, 0)
        self.assertEqual(w.model.data(idx, Qt.ItemDataRole.BackgroundRole),
                         QColor("#4A3A12"))
        self.assertEqual(w.model.data(idx, Qt.ItemDataRole.ForegroundRole),
                         QColor("#FCD34D"))
        apply_theme(APP, mode="light")
        self.assertEqual(STATUS_PILL_COLORS["ok"], ("#166534", "#DCFCE7"))
        self.assertEqual(TAG_COLORS["not-found"], (NOT_FOUND_BG, "#5C4A00"))
        row = w.model.index_of_key(UPC_MISSING)
        idx = w.model.index(row, 0)
        self.assertEqual(w.model.data(idx, Qt.ItemDataRole.BackgroundRole),
                         QColor(NOT_FOUND_BG))

    def test_activity_log_collapse_hides_log_and_persists(self):
        from PySide6.QtCore import QSettings
        w = self.win
        self._seed()
        settings = QSettings(str(self.tmp / "settings.ini"),
                             QSettings.Format.IniFormat)
        w._window_state.settings = settings
        self.assertFalse(w.activity_log.is_collapsed())
        self.assertFalse(w.activity_log.edit.isHidden())
        w.activity_log.toggle_btn.click()
        QTest.qWait(10)
        self.assertTrue(w.activity_log.is_collapsed())
        self.assertTrue(w.activity_log.edit.isHidden())
        self.assertEqual(w.activity_log.toggle_btn.text(), "Show log")
        w._log("collapsed note still stored")
        self.assertIn("collapsed note still stored", w.log_text())
        self.assertTrue(settings.value("ui/inventory/log_collapsed",
                                       False, type=bool))
        w.activity_log.toggle_btn.click()
        QTest.qWait(10)
        self.assertFalse(w.activity_log.is_collapsed())
        self.assertFalse(w.activity_log.edit.isHidden())
        self.assertFalse(settings.value("ui/inventory/log_collapsed",
                                        False, type=bool))


if __name__ == "__main__":
    unittest.main(verbosity=2)
