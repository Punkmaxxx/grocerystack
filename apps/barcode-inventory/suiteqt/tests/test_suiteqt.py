"""Tests for the shared SuiteQt framework (theme, models, scan, widgets, dialogs, upstream)."""
from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QFont, QKeyEvent
from PySide6.QtWidgets import QApplication, QTableView

from suiteqt import upstream
from suiteqt.dialogs import PromptDialog, TextReportDialog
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
from suiteqt.widgets import ActivityLog, KpiCard, StatusPillDelegate, button, hline, label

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

    def test_status_pill_delegate(self):
        dlg = StatusPillDelegate()
        self.assertEqual(dlg._pair("OK"), BADGE_COLORS["ok"])
        self.assertEqual(dlg._pair("LOW"), BADGE_COLORS["warn"])
        self.assertEqual(dlg.sizeHint(None, None).width(), 92)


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

if __name__ == "__main__":
    unittest.main(verbosity=2)
