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
from PySide6.QtWidgets import QApplication, QHeaderView

from suiteqt.tableview import (
    ColumnController,
    copy_cell,
    copy_selection,
    enable_frozen_first_column,
    install_table_copy,
)
from suiteqt.theme import apply_theme
from suiteqt.widgets import StatusPillDelegate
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
        self.assertEqual(status_display(rows[UPC_LOW]), "LOW")
        self.assertEqual(status_display(rows[UPC_OUT]), "OUT")
        self.assertEqual(status_display(rows[UPC_MISSING]), "Not found")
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
        self.assertEqual(w.match_label.text(), "4 shown")
        w.search_entry.setText("Apple")
        self.assertEqual(w.match_label.text(), "1 match(es)")
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_OK])
        # search shortcut map + F5 refresh + Esc clears search
        for key in ("search", "refresh", "edit", "delete", "undo", "export"):
            self.assertIn(key, w._suite_shortcuts)
        w._suite_shortcuts["refresh"].activated.emit()
        QTest.keyClick(w.search_entry, Qt.Key.Key_Escape)
        self.assertEqual(w.search_entry.text(), "")
        self.assertEqual(w.match_label.text(), "4 shown")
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
            w2.prepare_close()
            w2.close()
            QApplication.processEvents()



    def test_quick_filters_diagnostics_and_shortcut_help(self):
        w = self.win
        self._seed()
        w.db.update_fields(UPC_OK, {"discontinued": 1}, history=False)
        w.refresh_list()
        for key in ("missing", "low", "discontinued"):
            self.assertIn(key, w.filter_chips)
        w.filter_chips["discontinued"].setChecked(True)
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_OK])
        w.filter_chips["low"].setChecked(True)  # AND: discontinued + low = none
        self.assertEqual(w.model.rows, [])
        w.clear_filters_btn.click()
        self.assertEqual(len(w.model.rows), 4)
        self.assertFalse(any(c.isChecked() for c in w.filter_chips.values()))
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
