"""Tests for the shared SuiteQt framework (theme, models, scan, widgets, dialogs, upstream)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from PySide6.QtCore import QEvent, QObject, QSettings, Qt
from PySide6.QtGui import QColor, QFont, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QSpinBox,
    QTableView,
    QWidget,
)

from suiteqt import theme
from suiteqt import upstream
from suiteqt.dialogs import BaseDialog, DiagnosticsDialog, PromptDialog, TextReportDialog
from suiteqt.preferences import Preferences, SettingsDialog
from suiteqt.prefs import WindowState, ui_settings
from suiteqt.shortcuts import add_shortcut, install_search_shortcuts, shortcut_help_text
from suiteqt.models import (
    Column,
    ListTableModel,
    alternating_background,
    autosize_columns,
    configure_table_view,
    qcolor_between,
    qfont_strikeout,
    set_sort_indicator,
    sort_rows,
)
from suiteqt.scan import ScannerBurstFilter, is_rapid_sequence
from suiteqt.tableview import (
    ColumnController,
    copy_cell,
    copy_row,
    copy_selection,
    enable_frozen_first_column,
    install_table_copy,
    notify,
    row_tsv,
    selection_tsv,
)
from suiteqt.theme import (  # noqa: E402
    BADGE_COLORS,
    LEVEL_COLORS,
    QSS,
    apply_theme,
    build_qss,
    font_css,
    font_px,
    parse_gsettings_font,
    parse_scaling_factor,
    resolve_theme_font,
)
from suiteqt.workers import FunctionWorker, start_worker  # noqa: E402
from suiteqt.widgets import (
    ActivityLog,
    InlineEditDelegate,
    KpiCard,
    StatusPillDelegate,
    add_menu_action,
    button,
    hline,
    label,
    menu_button,
)

APP = QApplication.instance() or QApplication([])
apply_theme(APP)


def _columns() -> list[Column]:
    return [
        Column("name", "Name", 160, "left", tooltip=lambda r: f"tip:{r['name']}",
               sort_value=lambda r: r["name"].lower()),
        Column("qty", "Qty", 80, "right", sort_value=lambda r: int(r.get("qty") or 0),
               background=lambda r, i: "#FFE0E0" if int(r.get("qty") or 0) < 2 else None,
               foreground=lambda r, i: "#991B1B" if int(r.get("qty") or 0) < 2 else None,
               font=lambda r, i: qfont_strikeout(10) if r.get("gone") else None),
        Column("note", "Note", 140),
    ]


def _rows() -> list[dict]:
    return [
        {"key": "a", "name": "Whole Milk", "qty": 4, "note": "front"},
        {"key": "b", "name": "apple", "qty": 1, "note": "", "gone": True},
        {"key": "c", "name": "Bread", "qty": 0, "note": None},
    ]


class UpstreamTests(unittest.TestCase):
    def test_repo_dirs_and_env_resolution(self):
        root = upstream.suite_root()
        self.assertTrue((root / "spoilage-tracker").is_dir())
        spoilage = upstream.repo_dir("spoilage")
        self.assertEqual(spoilage.name, "spoilage-tracker")
        self.assertTrue((spoilage / "spoilage_db.py").is_file())
        # unknown repo key raises KeyError
        with self.assertRaises(KeyError):
            upstream.repo_dir("bogus")
        # missing override path raises a clear RuntimeError
        with self.assertRaises(RuntimeError):
            upstream.repo_dir("spoilage", override="/nonexistent/path/xyz")

    def test_add_repo_and_import_from(self):
        path = upstream.add_repo("spoilage")
        self.assertEqual(sys.path[0], str(path))
        mod = upstream.import_from("spoilage", "spoilage_db")
        self.assertTrue(hasattr(mod, "APP_NAME"))
        self.assertTrue(hasattr(mod, "SpoilageStore"))
        # order is restored to the front on repeat calls
        upstream.add_repo("inventory")
        self.assertEqual(Path(sys.path[0]).name, "barcode-inventory")
        upstream.add_repo("spoilage")
        self.assertEqual(Path(sys.path[0]).name, "spoilage-tracker")


class ThemeTests(unittest.TestCase):
    def test_theme_constants_and_qss(self):
        self.assertEqual(BADGE_COLORS["bad"], ("#991B1B", "#FEE2E2"))
        self.assertIn("expired", LEVEL_COLORS)
        self.assertIn("QPushButton#primary", QSS)
        self.assertIn("QTabBar::tab:selected", QSS)
        self.assertIsNotNone(APP.style())
        self.assertTrue(len(APP.styleSheet()) > 100)
        # System font / GNOME text-scaling parsing (e.g. 11pt * 0.85 = 9.35pt).
        self.assertEqual(parse_gsettings_font("'Adwaita Sans 11'"),
                         ("Adwaita Sans", 11.0))
        self.assertIsNone(parse_gsettings_font(""))
        self.assertAlmostEqual(parse_scaling_factor("0.84999999999999998"), 0.85)
        self.assertEqual(parse_scaling_factor("bogus", default=1.0), 1.0)

        class _Result:
            def __init__(self, stdout):
                self.returncode = 0
                self.stdout = stdout

        answers = {
            "font-name": "'Adwaita Sans 11'",
            "monospace-font-name": "'Ubuntu Sans Mono 11'",
            "text-scaling-factor": "0.84999999999999998\n",
        }

        def fake_runner(cmd, **kwargs):
            return _Result(answers.get(cmd[-1], ""))

        spec = resolve_theme_font(
            app=None,
            env={"QT_QPA_PLATFORM": "xcb", "HOME": "/tmp"},
            runner=fake_runner)
        self.assertEqual(spec["ui_family"], "Adwaita Sans")
        self.assertEqual(spec["mono_family"], "Ubuntu Sans Mono")
        self.assertAlmostEqual(spec["font_scale"], 0.85)
        self.assertAlmostEqual(spec["base_pt"], 11.0 * 0.85)
        # Offscreen/no-gsettings fallback stays deterministic and env overrides work.
        spec2 = resolve_theme_font(
            app=None,
            env={"QT_QPA_PLATFORM": "offscreen", "SUITEQT_FONT_PT": "10",
                 "SUITEQT_FONT_SCALE": "0.85", "SUITEQT_UI_FONT": "Noto Sans"},
            runner=fake_runner)
        self.assertEqual(spec2["ui_family"], "Noto Sans")
        self.assertAlmostEqual(spec2["base_pt"], 8.5)
        # QSS sizes are derived from the base point size, not fixed pixels.
        qss_default = build_qss(10.0, "DejaVu Sans Mono")
        qss_scaled = build_qss(8.5, "DejaVu Sans Mono")
        self.assertIn("QPushButton#primary", qss_scaled)
        self.assertNotEqual(qss_default, qss_scaled)
        self.assertRegex(font_css(1.0), r"^font-size: [0-9.]+px;$")
        self.assertGreater(font_px(1.0), 7.0)


class ModelTests(unittest.TestCase):
    def test_model_roles(self):
        cols = _columns()
        model = ListTableModel(cols, _rows(), row_key="key")
        self.assertEqual(model.rowCount(), 3)
        self.assertEqual(model.columnCount(), 3)
        self.assertEqual(model.headerData(1, Qt.Orientation.Horizontal), "Qty")
        # display / tooltip / user role
        self.assertEqual(model.data(model.index(0, 0)), "Whole Milk")
        self.assertEqual(model.data(model.index(0, 0), Qt.ItemDataRole.ToolTipRole), "tip:Whole Milk")
        self.assertEqual(model.data(model.index(0, 0), Qt.ItemDataRole.UserRole), "a")
        self.assertEqual(model.data(model.index(1, 2)), "")  # empty note
        self.assertEqual(model.data(model.index(2, 2)), "")  # None note
        # alignment
        right = model.data(model.index(0, 1), Qt.ItemDataRole.TextAlignmentRole)
        self.assertTrue(int(right) & int(Qt.AlignmentFlag.AlignRight))
        left = model.data(model.index(0, 0), Qt.ItemDataRole.TextAlignmentRole)
        self.assertTrue(int(left) & int(Qt.AlignmentFlag.AlignLeft))
        # background / foreground / font callbacks
        self.assertEqual(model.data(model.index(1, 1), Qt.ItemDataRole.BackgroundRole), QColor("#FFE0E0"))
        self.assertEqual(model.data(model.index(1, 1), Qt.ItemDataRole.ForegroundRole), QColor("#991B1B"))
        self.assertIsNone(model.data(model.index(0, 1), Qt.ItemDataRole.BackgroundRole))
        font = model.data(model.index(1, 1), Qt.ItemDataRole.FontRole)
        self.assertTrue(font.strikeOut())
        self.assertIsNone(model.data(model.index(0, 1), Qt.ItemDataRole.FontRole))

    def test_row_helpers_and_selection(self):
        model = ListTableModel(_columns(), _rows(), row_key="key")
        model.set_rows(_rows()[:2])
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual(model.row_at(1)["key"], "b")
        self.assertIsNone(model.row_at(5))
        self.assertEqual(model.index_of_key("b"), 1)
        self.assertEqual(model.index_of_key("zz"), -1)

    def test_sort_rows_semantics(self):
        cols = _columns()
        rows = _rows()
        by_name = [r["key"] for r in sort_rows(rows, "name", columns=cols)]
        self.assertEqual(by_name, ["b", "c", "a"])  # apple < Bread < Whole Milk
        by_qty = [r["key"] for r in sort_rows(rows, cols[1])]
        self.assertEqual(by_qty, ["c", "b", "a"])
        desc = [r["key"] for r in sort_rows(rows, "qty", descending=True, columns=cols)]
        self.assertEqual(desc, ["a", "b", "c"])
        self.assertEqual(sort_rows(rows, "unknown", columns=cols), rows)

    def test_table_view_helpers(self):
        cols = _columns()
        model = ListTableModel(cols, _rows())
        view = QTableView()
        configure_table_view(view, model)
        self.assertIs(view.model(), model)
        self.assertFalse(view.verticalHeader().isVisible())
        self.assertFalse(view.isSortingEnabled())
        autosize_columns(view, cols, caps={"note": 120}, stretch_key="name")
        self.assertGreater(view.columnWidth(1), 0)
        self.assertLessEqual(view.columnWidth(2), 120)
        set_sort_indicator(view, cols, "qty", descending=True)
        header = view.horizontalHeader()
        self.assertEqual(header.sortIndicatorSection(), 1)
        self.assertEqual(header.sortIndicatorOrder(), Qt.SortOrder.DescendingOrder)
        view.close()

    def test_misc_helpers(self):
        pair = qcolor_between("today", LEVEL_COLORS)
        self.assertEqual(pair[0], QColor("#FFE0E0"))
        self.assertIsNone(qcolor_between("nope", LEVEL_COLORS))
        self.assertEqual(alternating_background(0), QColor("#FFFFFF"))
        self.assertEqual(alternating_background(1), QColor("#FAFAFA"))
        self.assertTrue(qfont_strikeout().strikeOut())


class ScanTests(unittest.TestCase):
    def test_is_rapid_sequence(self):
        self.assertFalse(is_rapid_sequence([]))
        self.assertFalse(is_rapid_sequence([1.0]))
        self.assertTrue(is_rapid_sequence([1.0, 1.01, 1.05, 1.08]))
        self.assertFalse(is_rapid_sequence([1.0, 1.2]))

    def _key_event(self, key, text=""):
        return QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text)

    def test_scanner_burst_filter_fires_on_rapid_digits(self):
        seen = []
        flt = ScannerBurstFilter(seen.append)
        # deterministic monotonic clock: 5 ms between each key
        clock = iter([0.000 + i * 0.005 for i in range(40)])
        with patch("suiteqt.scan.time.monotonic", side_effect=lambda: next(clock)):
            for ch in "036000291452":
                flt.eventFilter(None, self._key_event(getattr(Qt.Key, f"Key_{ch}"), ch))
            self.assertEqual(seen, [])
            flt.eventFilter(None, self._key_event(Qt.Key.Key_Return, "\r"))
        self.assertEqual(seen, ["036000291452"])
        self.assertEqual(flt.buffer, [])

    def test_scanner_burst_filter_ignores_window_and_nonfocus_duplicates(self):
        """Real Qt input delivers each key twice (QWindow then QWidget).

        The app-wide filter must count it once so scans stay 12-digit; an
        editable target is skipped even when focusWidget() is momentarily
        None (inactive window / no window manager).
        """
        fake_window = QObject()
        table = QTableView()
        seen = []
        flt = ScannerBurstFilter(seen.append)
        clock = iter([i * 0.005 for i in range(40)])

        def key_event(ch):
            return QKeyEvent(QEvent.Type.KeyPress,
                             getattr(Qt.Key, f"Key_{ch}"),
                             Qt.KeyboardModifier.NoModifier, ch)

        with patch.object(QApplication, "focusWidget", return_value=table), \
                patch("suiteqt.scan.time.monotonic", side_effect=lambda: next(clock)):
            for ch in "012000161155":
                ev = key_event(ch)
                flt.eventFilter(fake_window, ev)   # native QWindow copy: ignored
                flt.eventFilter(table, ev)         # focused widget copy: counted
            ret = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                            Qt.KeyboardModifier.NoModifier, "\r")
            flt.eventFilter(fake_window, ret)
            flt.eventFilter(table, ret)
        self.assertEqual(seen, ["012000161155"])

        # Editable widget target is ignored even if focusWidget() returns None.
        line = QLineEdit()
        seen2 = []
        flt2 = ScannerBurstFilter(seen2.append)
        clock2 = iter([i * 0.005 for i in range(40)])
        with patch.object(QApplication, "focusWidget", return_value=None), \
                patch("suiteqt.scan.time.monotonic", side_effect=lambda: next(clock2)):
            for ch in "012000161155":
                flt2.eventFilter(line, key_event(ch))
            ret = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                            Qt.KeyboardModifier.NoModifier, "\r")
            flt2.eventFilter(fake_window, ret)
            flt2.eventFilter(line, ret)
        self.assertEqual(seen2, [])

    def test_scanner_burst_filter_rejects_slow_typing_short_and_blocked(self):
        seen = []
        flt = ScannerBurstFilter(seen.append)
        # slow digits (0.2 s apart)
        clock = iter([i * 0.2 for i in range(12)])
        with patch("suiteqt.scan.time.monotonic", side_effect=lambda: next(clock)):
            for ch in "12345678":
                flt.eventFilter(None, self._key_event(getattr(Qt.Key, f"Key_{ch}"), ch))
            flt.eventFilter(None, self._key_event(Qt.Key.Key_Return))
        self.assertEqual(seen, [])
        # short burst (<8 digits)
        for ch in "1234567":
            flt.eventFilter(None, self._key_event(getattr(Qt.Key, f"Key_{ch}"), ch))
        flt.eventFilter(None, self._key_event(Qt.Key.Key_Return))
        self.assertEqual(seen, [])
        # alpha input resets buffer
        flt.eventFilter(None, self._key_event(Qt.Key.Key_1, "1"))
        flt.eventFilter(None, self._key_event(Qt.Key.Key_A, "a"))
        self.assertEqual(flt.buffer, [])
        # blocked predicate suppresses scan entirely
        blk = ScannerBurstFilter(seen.append, is_blocked=lambda: True)
        for ch in "1234567890":
            blk.eventFilter(None, self._key_event(getattr(Qt.Key, f"Key_{ch}"), ch))
        blk.eventFilter(None, self._key_event(Qt.Key.Key_Return))
        self.assertEqual(seen, [])
        # non-KeyPress events are ignored
        self.assertFalse(flt.eventFilter(None, QEvent(QEvent.Type.KeyRelease)))


class WidgetTests(unittest.TestCase):
    def test_factories_and_kpi(self):
        lab = label("Hi", "muted", wrap=True)
        self.assertEqual(lab.text(), "Hi")
        self.assertTrue(lab.wordWrap())
        btn = button("Go", kind="primary")
        self.assertEqual(btn.objectName(), "primary")
        self.assertEqual(hline().objectName(), "hline")
        card = KpiCard("Total SKUs", "18,000")
        self.assertEqual(card.value_label.text(), "18,000")
        card.set_value("17,999")
        self.assertEqual(card.value_label.text(), "17,999")

    def test_activity_log(self):
        log = ActivityLog(height=60)
        log.log("one")
        log.log("two", timestamp=False)
        text = log.text()
        self.assertIn("] one", text)
        self.assertTrue(text.endswith("two"))
        self.assertEqual(len(text.splitlines()), 2)
        log.clear()
        self.assertEqual(log.text(), "")

    def test_activity_log_collapse_toggle_and_signal(self):
        log = ActivityLog(height=60)
        seen = []
        log.collapsedChanged.connect(seen.append)
        self.assertFalse(log.is_collapsed())
        self.assertFalse(log.edit.isHidden())
        self.assertEqual(log.toggle_btn.text(), "Hide log")
        log.toggle()
        self.assertTrue(log.is_collapsed())
        self.assertTrue(log.edit.isHidden())
        self.assertTrue(log.clear_btn.isHidden())
        self.assertEqual(log.toggle_btn.text(), "Show log")
        log.log("while collapsed", timestamp=False)
        self.assertEqual(log.text(), "while collapsed")
        log.set_collapsed(False)
        self.assertFalse(log.edit.isHidden())
        self.assertEqual(log.toggle_btn.text(), "Hide log")
        self.assertEqual(seen, [True, False])
        log.set_collapsed(False)
        self.assertEqual(seen, [True, False])
        pre = ActivityLog(collapsed=True)
        self.assertTrue(pre.is_collapsed())
        self.assertTrue(pre.edit.isHidden())

    def test_status_pill_delegate(self):
        dlg = StatusPillDelegate()
        self.assertEqual(dlg._pair("OK"), BADGE_COLORS["ok"])
        self.assertEqual(dlg._pair("LOW"), BADGE_COLORS["warn"])
        self.assertEqual(dlg._pair("Not found"), BADGE_COLORS["not found"])
        self.assertEqual(dlg._pair("Discontinued"), BADGE_COLORS["discontinued"])
        self.assertEqual(dlg._pair("Expired"), BADGE_COLORS["expired"])
        self.assertEqual(dlg.sizeHint(None, None).width(), 92)
        custom = StatusPillDelegate(
            colors={"expired": ("#8B0000", "#FFD6D6"), "ok": BADGE_COLORS["ok"]},
            width_hint=80, status_key=lambda idx: idx)
        self.assertEqual(custom.sizeHint(None, None).width(), 80)
        self.assertEqual(custom._pair(custom.status_key("expired")),
                         ("#8B0000", "#FFD6D6"))


class TableEnhancementTests(unittest.TestCase):
    def test_column_controller_hide_reorder_persist_and_reset(self):
        def make_table(pinned="name"):
            table = QTableView()
            configure_table_view(table, ListTableModel(_columns(), _rows(), row_key="key"))
            for idx, width in enumerate((160, 80, 140)):
                table.setColumnWidth(idx, width)
            return table

        table = make_table()
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "settings.ini")
            settings = QSettings(path, QSettings.Format.IniFormat)
            ctl = ColumnController(table, _columns(), settings_key="t1",
                                   settings=settings, pinned_key="name")
            table._suite_columns = ctl
            self.assertTrue(table.horizontalHeader().sectionsMovable())
            from PySide6.QtWidgets import QHeaderView
            for idx in range(3):
                self.assertEqual(table.horizontalHeader().sectionResizeMode(idx),
                                 QHeaderView.ResizeMode.Interactive)
            menu = ctl.build_menu()
            self.assertEqual([a.text() for a in menu.actions()[:3]],
                             ["Name", "Qty", "Note"])
            self.assertTrue(ctl.action_for("name").isChecked())
            ctl.action_for("note").setChecked(False)
            self.assertTrue(table.isColumnHidden(2))
            self.assertFalse(ctl.action_for("note").isChecked())
            ctl.action_for("qty").setChecked(False)
            self.assertTrue(table.isColumnHidden(1))
            # cannot hide the last remaining column
            ctl.action_for("name").setChecked(False)
            self.assertFalse(table.isColumnHidden(0))
            self.assertTrue(ctl.action_for("name").isChecked())
            ctl.action_for("note").setChecked(True)
            ctl.action_for("qty").setChecked(True)
            self.assertFalse(table.isColumnHidden(1))
            self.assertFalse(table.isColumnHidden(2))
            table.setColumnWidth(2, 211)
            table.horizontalHeader().moveSection(
                table.horizontalHeader().visualIndex(2), 1)
            self.assertEqual(table.horizontalHeader().visualIndex(0), 0)
            self.assertEqual(table.horizontalHeader().logicalIndex(1), 2)
            saved = str(settings.value("columns/t1", "")).replace(" ", "")
            self.assertIn('"hidden":[]', saved)
            self.assertIn('"note":211', saved)

            # restore into a fresh table/settings object
            table2 = make_table()
            settings2 = QSettings(path, QSettings.Format.IniFormat)
            ctl2 = ColumnController(table2, _columns(), settings_key="t1",
                                    settings=settings2, pinned_key="name")
            ctl2.build_menu()
            self.assertFalse(table2.isColumnHidden(2))
            self.assertEqual(table2.horizontalHeader().logicalIndex(1), 2)
            self.assertEqual(table2.columnWidth(2), 211)
            self.assertTrue(ctl2.action_for("note").isChecked())
            ctl2.action_for("qty").setChecked(False)
            self.assertTrue(table2.isColumnHidden(1))

            table3 = make_table()
            ctl3 = ColumnController(
                table3, _columns(), settings_key="t1",
                settings=QSettings(path, QSettings.Format.IniFormat),
                pinned_key="name")
            ctl3.build_menu()
            self.assertTrue(table3.isColumnHidden(1))
            self.assertFalse(ctl3.action_for("qty").isChecked())
            ctl3.reset_columns()
            self.assertFalse(table3.isColumnHidden(1))
            self.assertEqual(table3.horizontalHeader().logicalIndex(0), 0)
            self.assertEqual(table3.horizontalHeader().logicalIndex(1), 1)
            self.assertEqual(table3.columnWidth(2), 140)
            self.assertTrue(ctl3.action_for("qty").isChecked())
            table.close(); table2.close(); table3.close()

    def test_frozen_first_column_overlay_sync(self):
        win = QMainWindow()
        table = QTableView()
        configure_table_view(table, ListTableModel(_columns(), _rows() * 30,
                                                   row_key="key"), select_rows=True)
        for idx, width in enumerate((160, 80, 140)):
            table.setColumnWidth(idx, width)
        ctl = ColumnController(table, _columns(), settings_key="frozen",
                               parent=win, pinned_key="name")
        table._suite_columns = ctl
        win.setCentralWidget(table)
        win.resize(360, 220)
        win.show()
        QTest.qWait(20)
        ctl_overlay = enable_frozen_first_column(table, sticky_key="name")
        QTest.qWait(20)
        # no overlay at horizontal offset 0 (avoids seam/split selection)
        self.assertFalse(ctl_overlay.frozen.isVisible())
        self.assertGreater(table.horizontalScrollBar().maximum(), 0)
        table.horizontalScrollBar().setValue(40)
        QTest.qWait(10)
        self.assertTrue(ctl_overlay.frozen.isVisible())
        self.assertEqual(ctl_overlay.frozen.geometry().width(), table.columnWidth(0))
        self.assertGreater(table.verticalScrollBar().maximum(), 0)
        table.verticalScrollBar().setValue(5)
        QTest.qWait(10)
        self.assertEqual(ctl_overlay.frozen.verticalScrollBar().value(), 5)
        ctl.set_column_visible("name", False)
        self.assertFalse(ctl_overlay.frozen.isVisible())
        ctl.set_column_visible("name", True)
        table.horizontalScrollBar().setValue(40)
        QTest.qWait(10)
        self.assertTrue(ctl_overlay.frozen.isVisible())
        table.horizontalScrollBar().setValue(0)
        QTest.qWait(10)
        self.assertFalse(ctl_overlay.frozen.isVisible())
        win.close()
        win.deleteLater()
        QTest.qWait(10)

    def test_copy_cell_row_selection_and_shortcut(self):
        table = QTableView()
        configure_table_view(table, ListTableModel(_columns(), _rows(), row_key="key"),
                             select_rows=True)
        install_table_copy(table, cell_label="name")
        self.assertEqual(table.contextMenuPolicy(), Qt.ContextMenuPolicy.CustomContextMenu)
        self.assertTrue(callable(getattr(table, "_suite_context_handler", None)))
        self.assertEqual(copy_cell(table, table.model().index(1, 0)), "apple")
        self.assertEqual(QApplication.clipboard().text(), "apple")
        self.assertEqual(row_tsv(table, 1), "apple\t1\t")
        table.selectRow(1)
        self.assertEqual(copy_selection(table), "apple\t1\t")
        self.assertEqual(selection_tsv(table, copy=False), "apple\t1\t")
        table.clearSelection()
        table.setCurrentIndex(table.model().index(0, 0))
        table.clearSelection()
        QApplication.clipboard().clear()
        table._suite_copy_shortcut.activated.emit()
        self.assertEqual(QApplication.clipboard().text(), "Whole Milk")
        table.selectRow(1)
        QApplication.clipboard().clear()
        table._suite_copy_shortcut.activated.emit()
        self.assertEqual(QApplication.clipboard().text(), "apple\t1\t")
        ctl = ColumnController(table, _columns(), settings_key="cp")
        ctl.set_column_visible("note", False)
        self.assertEqual(copy_row(table, 0), "Whole Milk\t4")
        table.clearSelection()
        table.selectRow(0)
        self.assertEqual(selection_tsv(table, copy=False), "Whole Milk\t4")

    def test_notify_toast_shows_and_hides(self):
        win = QWidget()
        win.resize(420, 300)
        win.show()
        lab = notify(win, "Saved 3 units", kind="success", ms=40)
        self.assertIsNotNone(lab)
        self.assertTrue(lab.isVisible())
        self.assertEqual(lab.text(), "Saved 3 units")
        self.assertEqual(lab.objectName(), "toast")
        lab2 = notify(win, "Invalid GTIN", kind="error", ms=40)
        self.assertIs(lab2, lab)
        self.assertEqual(lab.text(), "Invalid GTIN")
        QTest.qWait(80)
        self.assertFalse(lab.isVisible())
        win.close()
        win.deleteLater()
        QTest.qWait(10)


class DialogTests(unittest.TestCase):
    def test_prompt_dialog_validate_and_submit(self):
        dlg = PromptDialog(None, "Rename", "New label:", "old",
                           validate=lambda s: s if s else (_ for _ in ()).throw(ValueError("required")))
        dlg.edit.setText("  Produce  ")
        dlg._submit()
        self.assertEqual(dlg.result, "Produce")
        dlg2 = PromptDialog(None, "Rename", "New label:", "",
                            validate=lambda s: s or (_ for _ in ()).throw(ValueError("required")))
        dlg2.edit.setText("   ")
        dlg2._submit()
        self.assertEqual(dlg2.err_label.text(), "required")
        self.assertIsNone(dlg2.result)

    def test_text_report_dialog_copy(self):
        dlg = TextReportDialog(None, "Expiring report", "line1\nline2", subtitle="2 items")
        self.assertEqual(dlg.report.toPlainText(), "line1\nline2")
        self.assertTrue(dlg.report.isReadOnly())
        dlg._copy()
        self.assertEqual(QApplication.clipboard().text(), "line1\nline2")
        self.assertEqual(dlg.copy_status.text(), "Copied ✓")




class WorkerTests(unittest.TestCase):
    def test_function_worker_success_and_failure(self):
        gone = []
        worker = FunctionWorker(lambda a, b=0: a + b, 2, b=3)
        worker.done.connect(gone.append)
        worker.start()
        worker.wait(2000)
        APP.processEvents()
        self.assertEqual(gone, [5])

        errors = []
        bad = FunctionWorker(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        bad.failed.connect(errors.append)
        bad.start()
        bad.wait(2000)
        APP.processEvents()
        self.assertEqual(errors, ["boom"])

    def test_start_worker_keeps_reference_and_cleans_up(self):
        owner = QObject()
        results = []
        worker = start_worker(owner, (lambda a, b: a - b), results.append, None, 10, b=4)
        self.assertIn(worker, owner._workers)
        worker.wait(2000)
        APP.processEvents()
        self.assertEqual(results, [6])
        self.assertNotIn(worker, owner._workers)


class PrefsShortcutsGuardTests(unittest.TestCase):
    def test_window_state_round_trip_and_ui_settings(self):
        with tempfile.TemporaryDirectory(prefix="suiteqt-prefs-") as td:
            path = os.path.join(td, "settings.ini")
            settings = QSettings(path, QSettings.Format.IniFormat)
            w1 = QMainWindow()
            w1.resize(717, 543)
            w1.show()
            QApplication.processEvents()
            saved_size = (w1.width(), w1.height())
            state = WindowState(w1, "inventory", settings=settings, restore=False)
            state.set_value("search", "milk")
            state.set_value("sort_col", "title")
            state.set_value("sort_desc", True)
            w1.close()
            state.save()
            settings.sync()
            w2 = QMainWindow()
            state2 = WindowState(w2, "inventory", settings=settings)
            self.assertEqual(state2.value("search"), "milk")
            self.assertEqual(state2.value("sort_col"), "title")
            self.assertTrue(state2.value("sort_desc", False, type=bool))
            self.assertEqual((w2.width(), w2.height()), saved_size)
        # offscreen test runs skip persistence unless explicitly enabled
        with patch.dict(os.environ, {"SUITEQT_PERSIST_UI": ""}):
            self.assertIsNone(ui_settings())

    def test_search_shortcuts_and_text_input_guard(self):
        win = QMainWindow()
        edit = QLineEdit()
        win.setCentralWidget(edit)
        win.show()
        calls = {"refresh": 0, "clear": 0, "undo": 0}
        install_search_shortcuts(win, edit, refresh=lambda: calls.__setitem__(
            "refresh", calls["refresh"] + 1), clear=lambda: calls.__setitem__(
            "clear", calls["clear"] + 1))
        self.assertIn("search", win._suite_shortcuts)
        self.assertIn("refresh", win._suite_shortcuts)
        win._suite_shortcuts["refresh"].activated.emit()
        self.assertEqual(calls["refresh"], 1)
        edit.setText("apple")
        QTest.keyClick(edit, Qt.Key.Key_Escape)
        self.assertEqual(edit.text(), "")
        self.assertEqual(calls["clear"], 1)
        add_shortcut(win, "Ctrl+Z", lambda: calls.__setitem__(
            "undo", calls["undo"] + 1), "undo")
        with patch.object(QApplication, "focusWidget", return_value=edit):
            win._suite_shortcuts["undo"].activated.emit()
        self.assertEqual(calls["undo"], 0)  # text field keeps its own undo
        with patch.object(QApplication, "focusWidget", return_value=win):
            win._suite_shortcuts["undo"].activated.emit()
        self.assertEqual(calls["undo"], 1)
        win.close()

    def test_base_dialog_unsaved_guard_and_accept_bypass(self):
        class DirtyDialog(BaseDialog):
            def __init__(self):
                super().__init__(None, "Dirty")
                self.dirty = False

            def is_dirty(self):
                return self.dirty

        dlg = DirtyDialog()
        dlg.dirty = True
        dlg.show()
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
        dlg2 = DirtyDialog()
        dlg2.dirty = True
        dlg2.show()
        with patch.object(QMessageBox, "question") as q:
            dlg2.accept()
            q.assert_not_called()
            self.assertFalse(dlg2.isVisible())



    def test_diagnostics_dialog_copy_refresh_and_shortcut_help(self):
        text = shortcut_help_text([("Ctrl+Tab", "Next tab")])
        self.assertIn("Ctrl+F", text)
        self.assertIn("Ctrl+Tab", text)
        state = {"text": "line one\nline two"}
        dlg = DiagnosticsDialog(None, "Health", lambda: state["text"])
        dlg.show()
        self.assertIn("line one", dlg.text())
        dlg._copy()
        self.assertEqual(QApplication.clipboard().text(), dlg.text())
        self.assertIn("Copied", dlg.status_label.text())
        state["text"] = "refreshed report"
        self.assertEqual(dlg.refresh(), "refreshed report")
        self.assertIn("refreshed report", dlg.text())
        self.assertEqual(dlg.refresh_btn.text(), "Refresh")
        dlg.reject()
        self.assertFalse(dlg.isVisible())

    def test_dirty_guard_skips_hidden_dialogs(self):
        class DirtyDialog(BaseDialog):
            def is_dirty(self):
                return True
        dlg = DirtyDialog()
        with patch.object(QMessageBox, "question") as q:
            dlg.close()
            q.assert_not_called()


class ThemePreferencesNewKitTests(unittest.TestCase):
    def tearDown(self):
        apply_theme(APP, mode="light")

    def test_dark_light_theme_switching_palette_and_pal_dict(self):
        self.assertEqual(theme.current_theme_mode(), "light")
        self.assertEqual(theme.PAL["bg"], theme.PAL_LIGHT["bg"])
        apply_theme(APP, mode="dark")
        self.assertEqual(theme.current_theme_mode(), "dark")
        self.assertEqual(theme.PAL["bg"], theme.PAL_DARK["bg"])
        self.assertEqual(theme.PAL["card"], theme.PAL_DARK["card"])
        self.assertEqual(APP.palette().color(APP.palette().ColorRole.Window).name().upper(),
                         theme.PAL_DARK["bg"].upper())
        self.assertIn(theme.PAL_DARK["card"], theme.QSS)
        self.assertIn(theme.PAL_DARK["bg"], theme.QSS)
        # palette dict shared by other modules sees dark colours too
        from suiteqt.theme import PAL
        self.assertEqual(PAL["text"], theme.PAL_DARK["text"])
        apply_theme(APP, mode="light")
        self.assertEqual(theme.current_theme_mode(), "light")
        self.assertEqual(theme.PAL["bg"], theme.PAL_LIGHT["bg"])

    def test_dark_mode_contrast_and_registered_variants(self):
        from PySide6.QtGui import QColor
        from suiteqt.theme import PAL_DARK, register_theme_variants

        def _lum(hex_color):
            c = QColor(hex_color)
            def channel(v):
                v = v / 255.0
                return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
            return (0.2126 * channel(c.red()) + 0.7152 * channel(c.green())
                    + 0.0722 * channel(c.blue()))

        def _contrast(a, b):
            la, lb = sorted((_lum(a), _lum(b)), reverse=True)
            return (la + 0.05) / (lb + 0.05)

        apply_theme(APP, mode="dark")
        self.assertGreaterEqual(_contrast(PAL_DARK["secondary"], PAL_DARK["bg"]), 7.0)
        self.assertGreaterEqual(_contrast(PAL_DARK["secondary"], PAL_DARK["card"]), 7.0)
        self.assertGreaterEqual(_contrast(PAL_DARK["secondary"], PAL_DARK["sidebar"]), 5.0)
        self.assertGreaterEqual(_contrast(PAL_DARK["disabled_fg"], PAL_DARK["disabled_bg"]), 5.0)
        self.assertGreaterEqual(_contrast(PAL_DARK["text"], PAL_DARK["bg"]), 12.0)
        # registered app color dicts swap in place with the active theme
        variants = {}
        register_theme_variants(variants, {"tone": "light"}, {"tone": "dark"})
        self.assertEqual(variants["tone"], "dark")
        apply_theme(APP, mode="light")
        self.assertEqual(variants["tone"], "light")
        apply_theme(APP, mode="dark")
        self.assertEqual(variants["tone"], "dark")

    def test_preferences_coercion_roundtrip_and_reset(self):
        with tempfile.TemporaryDirectory(prefix="suiteqt-prefs2-") as td:
            settings = QSettings(os.path.join(td, "settings.ini"),
                                 QSettings.Format.IniFormat)
            prefs = Preferences(settings)
            # defaults when unset
            self.assertEqual(prefs.get("theme"), "system")
            self.assertEqual(prefs.get("table_font_scale"), 1.0)
            self.assertTrue(prefs.get("confirm_before_delete"))
            self.assertEqual(prefs.get("auto_refresh_seconds"), 30)
            self.assertEqual(prefs.set("table_font_scale", "1.15"), 1.15)
            self.assertEqual(prefs.set("confirm_before_delete", "false"), False)
            self.assertEqual(prefs.set("auto_refresh_seconds", "45"), 45)
            self.assertEqual(prefs.set("theme", "dark"), "dark")
            self.assertEqual(prefs.set("default_aisle", "Dairy"), "Dairy")
            self.assertEqual(prefs.get("table_font_scale"), 1.15)
            self.assertFalse(prefs.get("confirm_before_delete"))
            self.assertEqual(prefs.get("auto_refresh_seconds"), 45)
            self.assertEqual(prefs.get("theme"), "dark")
            self.assertEqual(prefs.get("default_aisle"), "Dairy")
            prefs.reset()
            self.assertEqual(prefs.get("theme"), "system")
            self.assertTrue(prefs.get("confirm_before_delete"))
        # no persistence store -> defaults and set is a safe no-op
        prefs2 = Preferences(None)
        self.assertEqual(prefs2.set("confirm_before_delete", False), False)
        self.assertTrue(prefs2.get("confirm_before_delete"))

    def test_settings_dialog_saves_values_and_applies_theme(self):
        with tempfile.TemporaryDirectory(prefix="suiteqt-dialog-") as td:
            settings = QSettings(os.path.join(td, "settings.ini"),
                                 QSettings.Format.IniFormat)
            prefs = Preferences(settings)
            seen = []
            dlg = SettingsDialog(
                None, prefs, aisles=["Default", "Dairy"], app_name="Test App",
                show_sync=True, show_email=True, on_save=seen.append)
            self.assertEqual(dlg.theme_combo.currentData(), "system")
            self.assertEqual(dlg.font_combo.currentData(), 1.0)
            self.assertGreaterEqual(dlg.default_aisle_combo.findText("Dairy"), 0)
            self.assertEqual(dlg.refresh_spin.value(), 30)
            self.assertTrue(dlg.confirm_check.isChecked())
            # pick non-default values
            dlg._set_combo_data(dlg.theme_combo, "dark")
            dlg._set_combo_data(dlg.font_combo, 1.15)
            dlg._set_combo_data(dlg.default_aisle_combo, "Dairy")
            dlg.refresh_spin.setValue(45)
            dlg.confirm_check.setChecked(False)
            dlg.auto_sync_check.setChecked(False)
            dlg.scheduled_email_check.setChecked(False)
            dlg.save()
            self.assertEqual(prefs.get("theme"), "dark")
            self.assertEqual(prefs.get("table_font_scale"), 1.15)
            self.assertEqual(prefs.get("default_aisle"), "Dairy")
            self.assertEqual(prefs.get("auto_refresh_seconds"), 45)
            self.assertFalse(prefs.get("confirm_before_delete"))
            self.assertFalse(prefs.get("auto_sync"))
            self.assertFalse(prefs.get("scheduled_email"))
            self.assertEqual(theme.current_theme_mode(), "dark")
            self.assertEqual(dlg.result["theme"], "dark")
            self.assertTrue(seen and seen[0]["theme"] == "dark")
            self.assertFalse(dlg.isVisible())
            # reset defaults restores widget values without writing yet
            dlg2 = SettingsDialog(None, prefs, aisles=["Default", "Dairy"])
            dlg2.show()
            dlg2.reset_defaults()
            self.assertEqual(dlg2.theme_combo.currentData(), "system")
            self.assertTrue(dlg2.confirm_check.isChecked())
            self.assertEqual(dlg2.refresh_spin.value(), 30)
            dlg2.reject()
            # restore light for the rest of the suite
            apply_theme(APP, mode="light")

    def test_theme_apply_reads_saved_settings_mode_and_table_font(self):
        with tempfile.TemporaryDirectory(prefix="suiteqt-theme-settings-") as td:
            settings = QSettings(os.path.join(td, "settings.ini"),
                                 QSettings.Format.IniFormat)
            prefs = Preferences(settings)
            prefs.set("theme", "dark")
            prefs.set("table_font_scale", 1.3)
            apply_theme(APP, settings=settings)
            self.assertEqual(theme.current_theme_mode(), "dark")
            self.assertAlmostEqual(theme._THEME["table_font_scale"], 1.3)
            view = QTableView()
            font = theme.apply_table_font(view)
            base = theme._THEME["base_pt"]
            self.assertAlmostEqual(font.pointSizeF(), base * 1.3, places=1)
            self.assertGreater(font.pointSizeF(), theme.ui_font().pointSizeF())
            view.deleteLater()
            apply_theme(APP, mode="light")

    def test_menu_button_add_menu_action_and_bool_argument_guard(self):
        calls = []

        def slot_with_optional(flag=None):
            calls.append(flag)

        btn, menu = menu_button("Tools ▾", tooltip="open tools")
        self.assertIs(btn.menu(), menu)
        self.assertEqual(btn.text(), "Tools")
        self.assertTrue(btn.property("hasMenu"))
        self.assertEqual(btn.toolTip(), "open tools")
        qss = theme.build_qss()
        self.assertIn("QComboBox::down-arrow", qss)
        self.assertIn("QSpinBox::up-arrow", qss)
        self.assertIn("QSpinBox::down-arrow", qss)
        self.assertIn("QPushButton::menu-indicator", qss)
        self.assertIn("QToolButton::menu-indicator", qss)
        self.assertIn('QPushButton[hasMenu="true"]', qss)
        self.assertIn("image: url(", qss)
        assets = Path(theme.__file__).resolve().parent / "assets"
        for name in ("arrow-down-light.png", "arrow-down-dark.png",
                     "arrow-up-light.png", "arrow-up-dark.png"):
            self.assertTrue((assets / name).is_file(), name)
        act = add_menu_action(menu, "Run", slot_with_optional,
                              tooltip="run it")
        act.setCheckable(True)
        act.trigger()
        # Qt would pass checked=False into the optional flag; our wrapper hides it
        self.assertEqual(calls, [None])
        self.assertTrue(act.isCheckable())
        check = add_menu_action(menu, "Disabled", slot_with_optional,
                                enabled=False)
        check.trigger()
        self.assertEqual(len(calls), 1)
        self.assertFalse(check.isEnabled())
        btn.deleteLater()

    def test_inline_edit_delegate_kinds_and_commit_callback(self):
        columns = [
            Column("name", "Name", 120, display=lambda r: r["name"]),
            Column("qty", "Qty", 60, display=lambda r: str(r["qty"])),
            Column("srp", "SRP", 60, display=lambda r: f"{r['srp']:.2f}"),
            Column("note", "Note", 120, display=lambda r: r["note"]),
            Column("cat", "Cat", 90, display=lambda r: r["cat"]),
        ]
        model = ListTableModel(columns, [
            {"key": "a", "name": "Milk", "qty": 8, "srp": 3.5, "note": "hi",
             "cat": "Dairy"}])
        committed = []
        view = QTableView()
        view.setModel(model)

        num = InlineEditDelegate(
            on_commit=lambda row, col, value: committed.append((row, col, value)),
            kind="number")
        idx = model.index(0, 2)
        editor = num.createEditor(view, None, idx)
        self.assertIsInstance(editor, QDoubleSpinBox)
        num.setEditorData(editor, idx)
        self.assertAlmostEqual(editor.value(), 3.5)
        editor.setValue(4.25)
        num.setModelData(editor, model, idx)
        QApplication.processEvents()
        self.assertEqual(committed, [(0, 2, 4.25)])
        num.updateEditorGeometry(editor, type("Opt", (), {"rect": view.rect()})(), idx)
        self.assertEqual(editor.geometry(), view.rect())
        editor.deleteLater()

        integer = InlineEditDelegate(
            on_commit=lambda row, col, value: committed.append((row, col, value)),
            kind="int", maximum=10_000_000)
        idx_qty = model.index(0, 1)
        ed_int = integer.createEditor(view, None, idx_qty)
        self.assertIsInstance(ed_int, QSpinBox)
        integer.setEditorData(ed_int, idx_qty)
        self.assertEqual(ed_int.value(), 8)
        ed_int.setValue(9)
        integer.setModelData(ed_int, model, idx_qty)
        QApplication.processEvents()
        self.assertEqual(committed[-1], (0, 1, 9))
        ed_int.deleteLater()

        text = InlineEditDelegate(
            on_commit=lambda row, col, value: committed.append((row, col, value)),
            kind="text")
        idx_note = model.index(0, 3)
        ed_text = text.createEditor(view, None, idx_note)
        self.assertIsInstance(ed_text, QLineEdit)
        text.setEditorData(ed_text, idx_note)
        self.assertEqual(ed_text.text(), "hi")
        ed_text.setText("  changed  ")
        text.setModelData(ed_text, model, idx_note)
        QApplication.processEvents()
        self.assertEqual(committed[-1], (0, 3, "changed"))
        ed_text.deleteLater()

        combo = InlineEditDelegate(
            on_commit=lambda row, col, value: committed.append((row, col, value)),
            kind="combo", items=["Dairy", "Bakery"])
        idx_cat = model.index(0, 4)
        ed_combo = combo.createEditor(view, None, idx_cat)
        self.assertIsInstance(ed_combo, QComboBox)
        combo.setEditorData(ed_combo, idx_cat)
        self.assertEqual(ed_combo.currentText(), "Dairy")
        ed_combo.setCurrentText("Bakery")
        combo.setModelData(ed_combo, model, idx_cat)
        QApplication.processEvents()
        self.assertEqual(committed[-1], (0, 4, "Bakery"))
        ed_combo.deleteLater()
        view.deleteLater()


if __name__ == "__main__":
    unittest.main(verbosity=2)
