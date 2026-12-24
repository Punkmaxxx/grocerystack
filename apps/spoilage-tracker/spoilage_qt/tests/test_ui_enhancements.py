"""GUI feature tests for the Spoilage Tracker PySide6 enhancements:
expiry status pills, Columns menu + persisted widths, sticky Status column,
copy helpers, toast feedback, and consistent interactive heading resizing.
"""
from __future__ import annotations

import os
import sys
import tempfile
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

from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QHeaderView

from suiteqt.tableview import copy_cell, copy_selection
from suiteqt.theme import apply_theme
from suiteqt.widgets import StatusPillDelegate
import app as app_module
from app import SpoilageMainWindow
from models import COL_INDEX, COLUMNS, EXPIRY_PILL_COLORS

APP = QApplication.instance() or QApplication([])
apply_theme(APP)
TODAY = date.today()


def _valid_upc(seed: str) -> str:
    total = 0
    for i, ch in enumerate(seed):
        total += int(ch) * (3 if i % 2 == 0 else 1)
    return seed + str((10 - total % 10) % 10)


def _product(upc: str, title: str) -> dict:
    return {"upc": upc, "title": title, "brand": "Test Brand",
            "category": "Test Category", "size": "1 each", "source": "test-db"}


class SpoilageEnhancementTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="spoilage-ui-enh-")
        self.tmp = Path(self._tmp.name)
        self.ref = self.tmp / "ref"
        self.ref.mkdir()
        self.win = SpoilageMainWindow(
            store_path=self.tmp / "spoilage.db", reference_dir=self.ref,
            parity=False, auto_timer=False,
            mail_config_path=self.tmp / "mail.json",
            sync_config_path=self.tmp / "sync.json",
            workflow_session_path=self.tmp / "workflow.json")
        self.win.resize(1120, 760)
        self.win.show()
        QTest.qWait(20)

    def tearDown(self):
        try:
            self.win.close()
        except Exception:
            pass
        self._tmp.cleanup()

    def _seed(self):
        w = self.win
        cases = [
            (_valid_upc("99900026100"), "Expired Milk", TODAY - timedelta(days=2)),
            (_valid_upc("99900026101"), "Today Yogurt", TODAY),
            (_valid_upc("99900026102"), "Tomorrow Eggs", TODAY + timedelta(days=1)),
            (_valid_upc("99900026103"), "In Two Days Juice", TODAY + timedelta(days=2)),
            (_valid_upc("99900026104"), "Upcoming Cheese", TODAY + timedelta(days=5)),
            (_valid_upc("99900026105"), "Fresh Butter", TODAY + timedelta(days=25)),
        ]
        self.upcs = []
        for idx, (upc, title, exp) in enumerate(cases):
            ok, _rec = w.save_entry(_product(upc, title), None,
                                    exp.isoformat(), idx + 1, "shelf")
            self.assertTrue(ok)
            self.upcs.append(upc)
        w.refresh_list()

    def test_expiry_status_pills_columns_copy_and_frozen_column(self):
        w = self.win
        self._seed()
        self.assertEqual(w.table_model.columnCount(), len(COLUMNS))
        self.assertEqual(w.table_model.columnCount(), 11)
        self.assertIsInstance(
            w.table.itemDelegateForColumn(COL_INDEX["status"]),
            StatusPillDelegate)
        delegate = w.table.itemDelegateForColumn(COL_INDEX["status"])
        levels = {r["level"] for r in w.table_model.rows}
        for level in levels:
            self.assertIn(level, EXPIRY_PILL_COLORS)
            self.assertEqual(delegate._pair(level), EXPIRY_PILL_COLORS[level])
        self.assertIn("expired", levels)
        self.assertIn("today", levels)
        self.assertIn("tomorrow", levels)
        self.assertIn("two_days", levels)
        self.assertIn("ok", levels)
        # every heading is interactive & movable (no Stretch column)
        header = w.table.horizontalHeader()
        self.assertTrue(header.sectionsMovable())
        for idx in range(w.table_model.columnCount()):
            self.assertEqual(header.sectionResizeMode(idx),
                             QHeaderView.ResizeMode.Interactive)
        # Columns menu
        menu = w.column_controller.build_menu()
        labels = [a.text() for a in menu.actions()]
        self.assertEqual(labels[:11], [c[1] for c in COLUMNS])
        self.assertIn("Show all columns", labels)
        self.assertIn("Reset column order & widths", labels)
        status_idx = COL_INDEX["status"]
        w.column_controller.action_for("status").setChecked(False)
        self.assertTrue(w.table.isColumnHidden(status_idx))
        w.column_controller.action_for("status").setChecked(True)
        self.assertFalse(w.table.isColumnHidden(status_idx))
        # drag reorder keeps pinned Status column at visual 0
        brand_idx = COL_INDEX["brand"]
        header.moveSection(header.visualIndex(brand_idx), 1)
        self.assertEqual(header.visualIndex(0), 0)
        self.assertEqual(header.logicalIndex(1), brand_idx)
        # manual resize works in the expected direction for every heading
        for idx in (0, 1, brand_idx):
            before = w.table.columnWidth(idx)
            w.table.setColumnWidth(idx, before + 30)
            self.assertEqual(w.table.columnWidth(idx), before + 30)
        # sticky first column overlay is hidden at scroll offset 0 (seam-free)
        frozen = w.table._suite_frozen
        self.assertFalse(frozen.frozen.isVisible())
        w.table.horizontalScrollBar().setValue(60)
        QTest.qWait(10)
        self.assertTrue(frozen.frozen.isVisible())
        self.assertEqual(frozen.frozen.geometry().width(), w.table.columnWidth(0))
        w.column_controller.action_for("status").setChecked(False)
        self.assertFalse(frozen.frozen.isVisible())
        w.column_controller.action_for("status").setChecked(True)
        w.table.horizontalScrollBar().setValue(60)
        QTest.qWait(10)
        self.assertTrue(frozen.frozen.isVisible())
        w.table.horizontalScrollBar().setValue(0)
        QTest.qWait(10)
        self.assertFalse(frozen.frozen.isVisible())
        # copy helpers wired
        w.table.selectRow(0)
        self.assertIn(self.upcs[0], copy_selection(w.table))
        first_row = w.table_model.rows[0]
        self.assertEqual(
            copy_cell(w.table, w.table_model.index(0, COL_INDEX["upc"])),
            first_row["upc"])
        self.assertEqual(w.table.contextMenuPolicy(),
                         Qt.ContextMenuPolicy.CustomContextMenu)
        self.assertTrue(hasattr(w.table, "_suite_copy_shortcut"))

    def test_toast_feedback_on_scan_and_saved_entry(self):
        w = self.win
        w.process_scan("abc")
        self.assertIn("Ignored non-numeric input", w.log_edit.toPlainText())
        self.assertEqual(w._suite_toast_label.text(), "Invalid UPC/EAN: abc")
        self.assertTrue(w._suite_toast_label.isVisible())
        bad_upc = _valid_upc("99900026199")
        bad_upc = bad_upc[:-1] + str((int(bad_upc[-1]) + 1) % 10)
        seen = []
        real_notify = app_module.notify

        def _spy(target, message, kind="info", ms=2600):
            seen.append((message, kind))
            return real_notify(target, message, kind=kind, ms=ms)

        with patch.object(app_module, "notify", _spy):
            w.process_scan(bad_upc)
            w.process_scan(_valid_upc("99900026999"))
        self.assertTrue(any("Invalid GTIN" in m and k == "warning"
                            for m, k in seen), seen)
        self.assertTrue(any("Not found in reference databases" in m
                            for m, _ in seen), seen)
        self.assertIn("Not found in reference databases",
                      w._suite_toast_label.text())
        # Simulate the delivery dialog accepting 3 units -> success toast
        product = _product(_valid_upc("99900026177"), "Saved Toast Milk")

        class _FakeExpiryDialog:
            def __init__(self, parent, prod, on_save, entry=None, stock=0):
                self.result = {
                    "id": 1, "upc": prod["upc"], "expiration_date": "2027-01-01",
                    "quantity": 3, "location": "shelf", "source_db": prod["source"],
                    "quantity_old": 0, "thrown_away": 0,
                }

            def exec(self):
                return QDialog.DialogCode.Accepted

        with patch.object(app_module, "ExpiryDialog", _FakeExpiryDialog):
            w._open_entry_dialog(product, None)
        self.assertEqual(w._suite_toast_label.text(), "Saved 3 units")
        self.assertIn("Logged: Saved Toast Milk", w.log_edit.toPlainText())



    def test_parity_fixes_enter_export_guards_and_copy(self):
        from unittest.mock import patch
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QPushButton, QFileDialog, QLabel
        import app as app_mod
        from dialogs import InventoryCheckDialog, StockAuditDialog, RecipientsDialog
        from tracker_bridge import sd
        w = self.win
        self.assertNotIn("prototype", w.windowTitle().lower())
        self.assertFalse(hasattr(w, "_stub"))
        # Enter on InventoryCheckDialog location page does nothing (no default button)
        calls = []
        dlg = InventoryCheckDialog(
            None, _product(_valid_upc("99900026155"), "Check Milk"),
            lambda loc, lots: calls.append((loc, lots)) or (True, "ok"),
            stock={"total": 1, "shelf": 1, "backstock": 0})
        self.assertEqual(dlg.step, "location")
        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                                    Qt.KeyboardModifier.NoModifier, "\r"))
        self.assertEqual(dlg.step, "location")
        self.assertEqual(dlg.location, "")
        for btn in dlg.findChildren(QPushButton):
            if btn.text() == "Shelf stock":
                self.assertFalse(btn.autoDefault())
                self.assertFalse(btn.isDefault())
        # Stock audit spin boxes accept the full parse_quantity range
        group = {"upc": _valid_upc("99900026155"), "expiration_date": "2027-01-01",
                 "title": "Check Milk", "shelf_remaining": 1,
                 "backstock_remaining": 0, "quantity": 1,
                 "shelf_quantity": 1, "backstock_quantity": 0,
                 "shelf_thrown": 0, "backstock_thrown": 0, "lots": []}
        audit = StockAuditDialog(None, _product(group["upc"], "Check Milk"), group,
                                 lambda s, b: (True, {"ok": True}))
        self.assertGreaterEqual(audit.shelf_spin.maximum(), 10_000_000)
        self.assertGreaterEqual(audit.back_spin.maximum(), 10_000_000)
        # Export on an empty filtered view logs first and never opens a dialog
        other = _valid_upc("99900026188")
        w.search_edit.setText("no-such-product-xyz")
        with patch.object(QFileDialog, "getSaveFileName") as m_save:
            w._export("csv")
        m_save.assert_not_called()
        self.assertIn("Nothing to export", w.log_edit.toPlainText())
        w.search_edit.setText("")
        # Recipients copy mentions the cloud Worker schedule ownership
        rd = RecipientsDialog(None, ["a@example.invalid"], lambda raw, t, f: (True, "ok"))
        texts = " ".join(lab.text() for lab in rd.findChildren(QLabel))
        self.assertIn("cloud Worker", texts)
        rd.close()
        # Sync summary uses Tk's conflict(s) wording
        summary = w._sync_summary(
            "manual", {"applied": {"conflicts": 2}, "cloud_entries": 4})
        self.assertIn("conflict(s) 2", summary)



    def test_search_shortcuts_match_counts_and_unsaved_guards(self):
        from PySide6.QtWidgets import QMessageBox
        from dialogs import ExpiryDialog, StockAuditDialog
        w = self.win
        self._seed()
        self.assertEqual(w.match_label.text(), "6 group(s)")
        w.search_edit.setText(self.upcs[0][-6:])
        self.assertEqual(w.match_label.text(), "1 match(es)")
        for key in ("search", "refresh", "edit", "delete", "undo", "export"):
            self.assertIn(key, w._suite_shortcuts)
        w._suite_shortcuts["refresh"].activated.emit()
        QTest.keyClick(w.search_edit, Qt.Key.Key_Escape)
        self.assertEqual(w.search_edit.text(), "")
        self.assertEqual(w.match_label.text(), "6 group(s)")
        # ExpiryDialog unsaved guard
        upc = self.upcs[0]
        exp = ExpiryDialog(w, _product(upc, "Expired Milk"),
                           lambda d, q, loc: (True, {"date": d, "qty": q}))
        exp.show()
        exp.date_edit.setText((TODAY + timedelta(days=9)).isoformat())
        self.assertTrue(exp.is_dirty())
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.No) as q:
            exp.reject()
            q.assert_called_once()
            self.assertTrue(exp.isVisible())
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes):
            exp.reject()
            self.assertFalse(exp.isVisible())
        # StockAuditDialog unsaved guard
        group = {"upc": upc, "expiration_date": (TODAY - timedelta(days=2)).isoformat(),
                 "title": "Expired Milk", "shelf_remaining": 1,
                 "backstock_remaining": 0, "quantity": 1,
                 "shelf_quantity": 1, "backstock_quantity": 0,
                 "shelf_thrown": 0, "backstock_thrown": 0, "lots": []}
        audit = StockAuditDialog(w, _product(upc, "Expired Milk"), group,
                                 lambda s, b: (True, {"ok": True}))
        audit.show()
        audit.shelf_spin.setValue(3)
        self.assertTrue(audit.is_dirty())
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes) as q:
            audit.reject()
            q.assert_called_once()
            self.assertFalse(audit.isVisible())

    def test_window_state_search_and_sort_persist_with_settings(self):
        ini = self.tmp / "ui-settings.ini"
        env = {"SUITEQT_PERSIST_UI": "1", "SUITEQT_SETTINGS_PATH": str(ini)}
        kw = dict(store_path=self.tmp / "persist.db", reference_dir=self.ref,
                  parity=False, auto_timer=False,
                  mail_config_path=self.tmp / "mail.json",
                  sync_config_path=self.tmp / "sync.json",
                  workflow_session_path=self.tmp / "workflow.json")
        with patch.dict(os.environ, env, clear=False):
            w1 = SpoilageMainWindow(**kw)
            w1.resize(1100, 740)
            w1.show()
            QTest.qWait(20)
            upc = _valid_upc("99900026200")
            ok, _ = w1.save_entry(_product(upc, "Persisted Yogurt"), None,
                                  (TODAY + timedelta(days=3)).isoformat(), 2, "shelf")
            self.assertTrue(ok)
            search_text = upc[-6:]
            w1.search_edit.setText(search_text)
            w1._on_header_click(COL_INDEX["title"])
            self.assertEqual(w1._sort_col, "title")
            w1.close()
            QApplication.processEvents()
            w2 = SpoilageMainWindow(**kw)
            w2.show()
            QTest.qWait(20)
            self.assertEqual(w2.search_edit.text(), search_text)
            self.assertEqual(w2._sort_col, "title")
            self.assertEqual(w2._window_state.value("search"), search_text)
            self.assertEqual(len(w2.display_rows), 1)
            self.assertEqual(w2.display_rows[0]["upc"], upc)
            w2.close()
            QApplication.processEvents()



    def test_quick_filters_diagnostics_and_shortcut_help(self):
        w = self.win
        self._seed()
        for key in ("expiring", "expired", "backstock", "shelf"):
            self.assertIn(key, w.filter_chips)
        w.filter_chips["expiring"].setChecked(True)
        self.assertEqual(len(w.display_rows), 4)  # expired/today/tomorrow/two_days
        w.filter_chips["expired"].setChecked(True)  # AND -> expired only
        self.assertEqual(len(w.display_rows), 1)
        w.clear_filters_btn.click()
        self.assertEqual(len(w.display_rows), 6)
        text = w._diagnostics_text()
        self.assertIn("Spoilage Tracker", text)
        self.assertIn("Store:", text)
        dlg = w._show_diagnostics()
        self.assertTrue(dlg.isVisible())
        self.assertIn("Spoilage Tracker", dlg.text())
        dlg.close()
        help_dlg = w._show_shortcuts_help()
        self.assertTrue(help_dlg.isVisible())
        self.assertIn("Ctrl+F", help_dlg.text)
        help_dlg.close()



    def test_context_menu_delete_throwaway_and_email_confirmation(self):
        from PySide6.QtWidgets import QMenu
        import suiteqt.tableview as tableview_mod
        w = self.win
        self._seed()
        w.resize(1120, 760)
        QTest.qWait(20)
        self.assertTrue(w.table_model.rowCount() >= 2)
        # right-click row 1 selects it and exposes Details/Edit/Thrown away/Delete
        captured = {}
        calls = []
        w._edit_selected = lambda event=None: calls.append("edit")
        w._throw_away_selected = lambda: calls.append("throw")
        w._delete_selected = lambda: calls.append("delete")
        w._show_details_selected = lambda: calls.append("details")

        class FakeAction:
            def __init__(self, text):
                self._text = text
                self._enabled = True

            def text(self):
                return self._text

            def setEnabled(self, value):
                self._enabled = bool(value)

            def isEnabled(self):
                return self._enabled

        class FakeMenu:
            def __init__(self, parent=None):
                self.actions_list = []
                self.return_text = None

            def addAction(self, text):
                act = FakeAction(text)
                self.actions_list.append(act)
                return act

            def addSeparator(self):
                pass

            def exec(self, *args):
                captured["texts"] = [a.text() for a in self.actions_list]
                captured["enabled"] = {a.text(): a.isEnabled()
                                       for a in self.actions_list}
                for act in self.actions_list:
                    if act.text() == captured.get("pick", "Delete entry…"):
                        return act
                return None

        idx = w.table_model.index(1, COL_INDEX["upc"])
        pos = w.table.visualRect(idx).center()
        with patch.object(tableview_mod, "QMenu", FakeMenu):
            w.table._suite_context_handler(pos)
        self.assertEqual(w.table.currentIndex().row(), 1)
        self.assertIn("Thrown away…", captured["texts"])
        self.assertIn("Delete entry…", captured["texts"])
        self.assertTrue(captured["enabled"]["Delete entry…"])
        self.assertIn("delete", calls)
        # Thrown away action also invokes the selected-row action
        calls.clear()
        captured["pick"] = "Thrown away…"
        with patch.object(tableview_mod, "QMenu", FakeMenu):
            w.table._suite_context_handler(pos)
        self.assertEqual(calls, ["throw"])
        # Send email requires confirmation (recipients shown; cancel sends nothing)
        captured_confirm = []
        started = []

        class FakeMailCfg:
            to_addrs = ["ops@example.invalid"]
            def problems(self):
                return []

        w._load_mail_config = lambda: FakeMailCfg()
        w._start_email_worker = lambda trigger="manual": started.append(trigger)
        w.confirm_send_email = lambda summary: (
            captured_confirm.append(summary), False)[1]
        w._clear_log()
        w._send_email_now()
        self.assertFalse(started)
        self.assertIn("ops@example.invalid", captured_confirm[0])
        self.assertIn("cancelled", w.log_edit.toPlainText().lower())
        w.confirm_send_email = lambda summary: True
        w._send_email_now()
        self.assertEqual(started, ["manual"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
