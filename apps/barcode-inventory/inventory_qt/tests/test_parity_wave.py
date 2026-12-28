#!/usr/bin/env python3
"""Offline (Qt offscreen) tests for inventory parity wave:
wired tools, All databases read-only view, background lookup queue,
and product details image/GS1 actions.

Run from pyside6-conversion:
    QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s apps/inventory/tests -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent
REPO = APP_DIR.parent
for _p in (str(APP_DIR), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt  # noqa: E402
from PySide6.QtGui import QImage, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from suiteqt.theme import apply_theme  # noqa: E402

import app as app_mod  # noqa: E402
from app import (  # noqa: E402
    ALL_DATABASES_LABEL,
    STUB_TOOLS,
    InventoryMainWindow,
    build_parser,
)
from bridge import dq, idb  # noqa: E402
from dialogs import ProductDetailsDialog, default_fetch_image  # noqa: E402
from dq_ui import DataQualityDialog as RichDataQualityDialog  # noqa: E402
from workflow_tools import (  # noqa: E402
    CategoryChangesWindow,
    PriceBatchesWindow,
)

APP = QApplication.instance() or QApplication([])
apply_theme(APP)

# Synthetic valid GTIN-12 codes (999 prefix, computed check digits).
UPC_A = "999000000001"
UPC_B = "999000000002"
UPC_C = "999000000003"
UPC_D = "999000000004"
UPC_E = "999000000005"

def make_png_bytes() -> bytes:
    """Build a deterministic valid 2x2 PNG via Qt (no external fixtures)."""
    img = QImage(2, 2, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.blue)
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(ba)


def wf_identity(role="admin", username=None, display_name=None, permissions=None,
                restricted=False, aisles=None, signed_in=True):
    return {
        "user": {
            "username": username or role,
            "display_name": display_name or f"{role.title()} User",
            "role": role,
            "via_token": False,
        },
        "permissions": dict(permissions or {}),
        "aisles_restricted": bool(restricted),
        "aisles": list(aisles or []),
        "must_change_password": False,
    }


class FakeWorkflowClient:
    def __init__(self, identity=None, signed_in=True):
        self.identity = identity
        self.signed_in = bool(signed_in)
        self.last_error = ""
        self.calls = []
        self.batches_result = {"batches": [], "can_approve": False}
        self.category_result = {"requests": [], "audit": {}, "can_approve": False}

    def logout(self):
        self.identity = None
        self.signed_in = False

    def list_price_batches(self, status=""):
        self.calls.append(("list_price_batches", status))
        return self.batches_result

    def get_price_batch(self, batch_id):
        return {}

    def list_category_changes(self):
        self.calls.append(("list_category_changes",))
        return self.category_result


class FakeAgent:
    def __init__(self):
        self.lookups = []
        self.renames = []
        self.deletes = []

    def enqueue_lookup(self, db_slug, code, info, hits, status="not_found"):
        self.lookups.append((db_slug, code, dict(info), list(hits), status))

    def enqueue_category_rename(self, old, new):
        self.renames.append((old, new))

    def enqueue_category_delete(self, name):
        self.deletes.append(name)


class WaveCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="inventory-wave-test-")
        self.tmp = Path(self._tmp.name)
        self.dbdir = self.tmp / "databases"
        self._windows = []
        self._dialogs = []

    def tearDown(self):
        for dlg in self._dialogs:
            try:
                dlg.close()
            except Exception:
                pass
        for w in self._windows:
            try:
                w.prepare_close()
                app = QApplication.instance()
                if app is not None and hasattr(w, "scan_filter"):
                    app.removeEventFilter(w.scan_filter)
                w.close()
            except Exception:
                pass
        self._tmp.cleanup()

    def make_window(self, **kwargs):
        kwargs.setdefault("databases_dir", self.dbdir)
        kwargs.setdefault("workflow_state_path", self.tmp / "workflow-session.json")
        kwargs.setdefault("cloud_config_path", self.tmp / "cloud-sync.json")
        kwargs.setdefault("workflow_client", FakeWorkflowClient())
        w = InventoryMainWindow(**kwargs)
        self._windows.append(w)
        return w

    def seed(self, w, label, upc, title="Product", qty=1, **extra):
        if label == w.label:
            db, close = w.db, False
        else:
            base = Path(w.registry.base_dir)
            db = idb.DatabaseRegistry(base_dir=base).open(label)
            close = True
        info = {
            "title": title, "brand": extra.pop("brand", "Brand"),
            "vendor": extra.pop("vendor", "Vendor"),
            "category": extra.pop("category", "Beverages"),
            "size": extra.pop("size", "1 ea"),
            "srp": extra.pop("srp", 1.0), "cost": extra.pop("cost", 0.5),
            "lookup_status": extra.pop("lookup_status", "found"),
        }
        info.update(extra)
        try:
            db.record_scan(upc, info, ["seed"], qty)
        finally:
            if close:
                db.close()

    def add_dialog(self, dlg):
        self._dialogs.append(dlg)
        return dlg


# ── Tools wiring ──────────────────────────────────────────────────────
class TestToolsWiring(WaveCase):
    def test_menu_actions_buttons_and_action_triggers_call_real_handlers(self):
        w = self.make_window()
        keys = {k for k, _t in STUB_TOOLS}
        self.assertEqual(set(w.tool_actions), keys)
        self.assertEqual(set(w.menu_tool_actions), keys)
        self.assertTrue(w.copos_populate_btn.isEnabled())
        self.assertTrue(w.manage_cat_btn.isEnabled())
        calls = []
        fake_win = mock.Mock()
        fake_win.isVisible.return_value = False
        with mock.patch.object(app_mod, "open_price_batches_window",
                               side_effect=lambda *a, **k: calls.append(("price", a, k)) or fake_win), \
                mock.patch.object(app_mod, "open_category_changes_window",
                                  side_effect=lambda *a, **k: calls.append(("cat", a, k)) or fake_win), \
                mock.patch.object(app_mod, "open_copos_populate_dialog",
                                  side_effect=lambda *a, **k: calls.append(("pop", a, k)) or fake_win), \
                mock.patch.object(app_mod, "open_manage_categories_dialog",
                                  side_effect=lambda *a, **k: calls.append(("mc", a, k)) or fake_win):
            for key in keys:
                w.tool_actions[key].trigger()
                w.menu_tool_actions[key].trigger()
        names = [c[0] for c in calls]
        for kind in ("price", "cat", "pop", "mc"):
            self.assertEqual(names.count(kind), 2, names)
        price_call = next(c for c in calls if c[0] == "price")
        self.assertEqual(price_call[1][0], w)
        self.assertIs(price_call[2]["app"], w)
        self.assertIs(price_call[2]["client"], w.workflow_client)
        self.assertEqual(price_call[2]["identity"], w.workflow_identity)
        pop_call = next(c for c in calls if c[0] == "pop")
        self.assertEqual(pop_call[2].get("copos_db"), None)
        mc_call = next(c for c in calls if c[0] == "mc")
        self.assertEqual(mc_call[1][0], w)
        # tooltips / labels no longer advertise stubs
        for act in list(w.tool_actions.values()) + list(w.menu_tool_actions.values()):
            self.assertNotIn("not wired", act.toolTip() or "")

    def test_price_and_category_windows_reuse_and_refresh(self):
        w = self.make_window()
        fake = mock.Mock()
        fake.isVisible.return_value = True
        fake.raise_.return_value = None
        with mock.patch.object(app_mod, "open_price_batches_window",
                               return_value=fake) as opener:
            first = w._open_price_batches_ui()
            second = w._open_price_batches_ui()
        self.assertIs(first, fake)
        self.assertIs(second, fake)
        self.assertEqual(opener.call_count, 1)
        self.assertEqual(fake.refresh_all.call_count, 1)
        self.assertGreaterEqual(fake.raise_.call_count, 1)
        # hidden window reopens
        fake.isVisible.return_value = False
        with mock.patch.object(app_mod, "open_price_batches_window",
                               return_value=mock.Mock()) as opener2:
            w._open_price_batches_ui()
        self.assertEqual(opener2.call_count, 1)

        fake2 = mock.Mock()
        fake2.isVisible.return_value = True
        with mock.patch.object(app_mod, "open_category_changes_window",
                               return_value=fake2) as copener:
            a = w._open_category_changes_ui(client=w.workflow_client,
                                            identity=w.workflow_identity,
                                            on_identity=w._on_workflow_identity)
            b = w._open_category_changes_ui()
        self.assertIs(a, fake2)
        self.assertIs(b, fake2)
        self.assertEqual(copener.call_count, 1)
        self.assertEqual(fake2.refresh_all.call_count, 1)

    def test_workflow_hooks_open_real_windows_with_app(self):
        ident = wf_identity("admin", "ada", "Ada Admin")
        client = FakeWorkflowClient(ident, True)
        w = self.make_window(workflow_client=client)
        price = w._open_price_batches_ui()
        self.assertIsInstance(price, PriceBatchesWindow)
        self.assertIs(price.app, w)
        self.add_dialog(price)
        price.close()

        cat = w._open_category_changes_ui(client=client, identity=ident,
                                          on_identity=w._on_workflow_identity)
        self.assertIsInstance(cat, CategoryChangesWindow)
        self.assertIs(cat.app, w)
        self.add_dialog(cat)
        cat.close()

    def test_copos_populate_button_guard_and_copos_db_path(self):
        w = self.make_window(copos_db_path="synthetic/copos-sim.db")
        fake = mock.Mock()
        with mock.patch.object(app_mod, "open_copos_populate_dialog",
                               return_value=fake) as opener:
            dlg = w._open_copos_populate()
        self.assertIs(dlg, fake)
        self.assertEqual(opener.call_args.args[0], w)
        self.assertEqual(opener.call_args.kwargs["copos_db"], "synthetic/copos-sim.db")
        # all-databases guard
        w.enter = None
        w._all_databases_mode = True
        w.clear_log()
        self.assertIsNone(w._open_copos_populate())
        self.assertIn("choose one database to use Populate from CoPOS", w.log_text())
        w._all_databases_mode = False
        # Live Mode allowed now (Tk parity: read-only lookup + live apply)
        w.live_mode = True
        w.clear_log()
        dlg_live = w._open_copos_populate()
        self.assertIsNotNone(dlg_live)
        self.add_dialog(dlg_live)
        dlg_live.close()
        w.live_mode = False
        # workflow write guard (readonly identity)
        rita = wf_identity("readonly", "rita", "Rita Readonly")
        wr = self.make_window(databases_dir=self.tmp / "ro-dbs",
                              workflow_client=FakeWorkflowClient(rita, True))
        wr.clear_log()
        self.assertIsNone(wr._open_copos_populate())
        self.assertIn("populate from CoPOS blocked", wr.log_text())

    def test_manage_categories_button_and_guards(self):
        w = self.make_window()
        dlg = w._manage_categories_ui()
        self.add_dialog(dlg)
        self.assertEqual(type(dlg).__name__, "ManageCategoriesDialog")
        self.assertTrue(dlg.isVisible())
        again = w._manage_categories_ui()
        self.assertIs(again, dlg)
        dlg.close()
        w.live_mode = True
        w.clear_log()
        self.assertIsNone(w._manage_categories_ui())
        self.assertIn("Live Mode", w.log_text())
        w.live_mode = False
        w._all_databases_mode = True
        w.clear_log()
        self.assertIsNone(w._manage_categories_ui())
        self.assertIn("choose one database to edit categories", w.log_text())
        w._all_databases_mode = False
        staff = wf_identity("staff", "sam", "Sam Staff")
        ws = self.make_window(databases_dir=self.tmp / "staff-dbs",
                              workflow_client=FakeWorkflowClient(staff, True))
        ws.clear_log()
        self.assertIsNone(ws._manage_categories_ui())
        self.assertIn("edit categories blocked", ws.log_text())

    def test_data_quality_app_uses_dq_ui_opener_and_guards(self):
        w = self.make_window()
        opened = []
        w.open_url_callback = opened.append
        fake = mock.Mock()
        with mock.patch.object(app_mod, "open_data_quality_dialog",
                               return_value=fake) as opener:
            dlg = w._show_data_quality()
        self.assertIs(dlg, fake)
        self.assertIs(w._data_quality_dialog, fake)
        self.assertTrue(callable(opener.call_args.kwargs["url_opener"]))
        self.assertEqual(opener.call_args.args[0], w)
        # default wiring uses the rich dq_ui dialog
        w2 = self.make_window(databases_dir=self.tmp / "dq-dbs")
        real = w2._show_data_quality()
        self.add_dialog(real)
        self.assertIsInstance(real, RichDataQualityDialog)
        self.assertFalse(real.isModal())
        real.close()
        # guards
        w2.live_mode = True
        w2.clear_log()
        self.assertIsNone(w2._show_data_quality())
        self.assertIn("Data quality tools are unavailable in Live Mode", w2.log_text())
        w2.live_mode = False
        w2._all_databases_mode = True
        w2.clear_log()
        self.assertIsNone(w2._show_data_quality())
        self.assertIn("choose one database to use Data quality tools", w2.log_text())
        w2._all_databases_mode = False
        rita = wf_identity("readonly", "rita", "Rita Readonly")
        wr = self.make_window(databases_dir=self.tmp / "dq-ro",
                              workflow_client=FakeWorkflowClient(rita, True))
        wr.clear_log()
        ro_dlg = wr._show_data_quality()
        self.assertIsNotNone(ro_dlg)  # read-only users can view DQ (Tk parity)
        self.add_dialog(ro_dlg)
        ro_dlg.close()

    def test_app_category_methods_delegate_and_queue_cloud_agent(self):
        w = self.make_window()
        self.seed(w, "Default", UPC_A, title="Cola", category="Beverages")
        totals, details = w.local_category_usage_counts()
        self.assertEqual(totals.get("beverages"), 1)
        self.assertEqual(details, ["Default: 1"])
        ok, msg = w.rename_category("Beverages", "Drinks")
        self.assertTrue(ok, msg)
        self.assertEqual(w.db.get(UPC_A)["category"], "Drinks")
        ok, msg = w.delete_category("Drinks")
        self.assertFalse(ok)
        self.assertIn("still use it", msg)
        agent = FakeAgent()
        w.cloud_agent = agent
        w.queue_category_rename("Old", "New")
        w.queue_category_delete("Gone")
        self.assertEqual(agent.renames, [("Old", "New")])
        self.assertEqual(agent.deletes, ["Gone"])

    def test_cli_parser_includes_copos_db(self):
        parser = build_parser()
        args = parser.parse_args(["--copos-db", "synthetic-copos.db"])
        self.assertEqual(args.copos_db, "synthetic-copos.db")
        w = self.make_window(copos_db_path=args.copos_db)
        self.assertEqual(w.copos_db_path, "synthetic-copos.db")


# ── All databases read-only view ──────────────────────────────────────
class TestAllDatabasesView(WaveCase):
    def _setup_two_dbs(self, w):
        self.seed(w, "Default", UPC_A, title="Cola", category="Beverages", qty=2)
        self.seed(w, "Default", UPC_B, title="Chips", category="Snacks", qty=1)
        w.refresh_list()
        self.seed(w, "Dairy", UPC_A, title="Milk", category="Dairy", qty=5,
                  gpc_category="Milk gpc")
        self.seed(w, "Dairy", UPC_C, title="Yogurt", category="Dairy", qty=3)
        w._refresh_db_choices()

    def test_combo_rows_row_keys_title_log_and_exit(self):
        w = self.make_window()
        self._setup_two_dbs(w)
        combo = [w.db_combo.itemText(i) for i in range(w.db_combo.count())]
        self.assertEqual(combo[0], ALL_DATABASES_LABEL)
        self.assertIn("Default", combo)
        self.assertIn("Dairy", combo)
        w.db_combo.setCurrentText(ALL_DATABASES_LABEL)
        self.assertTrue(w._is_all_databases())
        self.assertEqual(w.header_db_label.text(), ALL_DATABASES_LABEL)
        self.assertIn("All databases (view only)", w.windowTitle())
        self.assertEqual(w.queue_status_label.text(), "All databases — view only")
        self.assertEqual(w.model.rowCount(), 4)
        rows = w.model.rows
        keys = {r["_row_key"] for r in rows}
        self.assertEqual(keys, {
            f"default::{UPC_A}", f"default::{UPC_B}",
            f"dairy::{UPC_A}", f"dairy::{UPC_C}"})
        self.assertEqual({r["_db_label"] for r in rows}, {"Default", "Dairy"})
        # database column shows label
        idx = w.model.index(0, 9)
        self.assertIn(w.model.data(idx, Qt.ItemDataRole.DisplayRole),
                      {"Default", "Dairy"})
        self.assertEqual(w.stats_label.text(),
                         "4 products  ·  4 identified  ·  11 units on hand")
        self.assertIn("Showing all databases (view only)", w.log_text())
        # model row key works safely in all-view
        self.assertEqual(w.model.index_of_key(f"dairy::{UPC_C}") >= 0, True)
        # exiting via combo selecting a specific label
        w.db_combo.setCurrentText("Default")
        self.assertFalse(w._is_all_databases())
        self.assertEqual(w.label, "Default")
        self.assertEqual(w.windowTitle(), "Barcode Inventory — Default")
        self.assertEqual(w.queue_status_label.text(), "")
        self.assertEqual(w.model.rowCount(), 2)
        self.assertEqual(w.header_db_label.text(), "Default")

    def test_all_view_search_sort_filters_rows_and_stats_combine(self):
        w = self.make_window()
        self._setup_two_dbs(w)
        w._show_all_databases()
        # search matches title
        w.search_entry.setText("yogurt")
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_C])
        # search matches gpc_category on Dairy product
        w.search_entry.setText("gpc")
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_A])
        self.assertEqual(w.model.rows[0]["_db_label"], "Dairy")
        # search matches db label and slug
        w.search_entry.setText("dairy")
        self.assertEqual({r["_db_label"] for r in w.model.rows}, {"Dairy"})
        self.assertEqual(len(w.model.rows), 2)
        w.search_entry.setText("default")
        self.assertEqual({r["_db_label"] for r in w.model.rows}, {"Default"})
        w.search_entry.setText("")
        # sort by qty descending
        w._sort_by("qty")
        w._sort_by("qty")  # descending
        self.assertEqual([r["quantity_on_hand"] for r in w.model.rows],
                         [5, 3, 2, 1])
        # sort by database label
        w._sort_by("database")
        labels = [r["_db_label"] for r in w.model.rows]
        self.assertEqual(labels, ["Dairy", "Dairy", "Default", "Default"])
        # stats still reflect all combined rows regardless of search filter
        w.search_entry.setText("nothing-matches")
        self.assertEqual(w.model.rowCount(), 0)
        self.assertEqual(w.stats_label.text(),
                         "4 products  ·  4 identified  ·  11 units on hand")

    def test_all_view_guards_log_and_block_mutations(self):
        w = self.make_window()
        self._setup_two_dbs(w)
        w._show_all_databases()
        expect = [
            (lambda: w.process_scan(UPC_D), "scan products"),
            (lambda: w._adjust_qty(1), "amend quantities"),
            (lambda: w._delete_selected(), "delete products"),
            (lambda: w.show_details(UPC_A), "edit products"),
            (lambda: w.show_selected_details(), "edit products"),
            (lambda: w.build_details_dialog(UPC_A), "edit products"),
            (lambda: w.set_category_for_code(UPC_A, "Dairy"), "edit categories"),
            (lambda: w.set_discontinued([UPC_A], 1), "edit products"),
            (lambda: w.toggle_audit_lost_mode(), "run audits"),
            (lambda: w.toggle_audit_product_mode(), "run audits"),
            (lambda: w.toggle_inventory_audit_mode(), "run audits"),
            (lambda: w.show_audit_anomalies(), "run audits"),
            (lambda: w._show_undo_history(), "use Undo changes"),
            (lambda: w._show_data_quality(), "use Data quality tools"),
            (lambda: w._open_copos_populate(), "use Populate from CoPOS"),
            (lambda: w._manage_categories_ui(), "edit categories"),
            (lambda: w.add_category("Nope"), "edit categories"),
            (lambda: w._add_category_ui(), "edit categories"),
            (lambda: w._open_manual_add(), "add products"),
            (lambda: w.manual_add_product({"upc": UPC_D, "title": "X"}), "add products"),
            (lambda: w._toggle_live_mode(), "use Live Mode"),
            (lambda: w._open_sync_data_ui(), "sync data"),
            (lambda: w.create_database("New"), "manage databases"),
            (lambda: w.delete_database("Dairy"), "manage databases"),
            (lambda: w.rename_database("Dairy", "Other"), "manage databases"),
            (lambda: w.copy_database("Dairy"), "manage databases"),
            (lambda: w.clear_database("Dairy"), "manage databases"),
            (lambda: w.refresh_code(UPC_A), "re-lookup products"),
            (lambda: w._refresh_selected(), "re-lookup products"),
        ]
        for fn, action in expect:
            w.clear_log()
            result = fn()
            if result not in (None, False, 0) and not isinstance(result, tuple):
                self.fail(f"expected blocked result, got {result!r}")
            expected = (f"All databases is a read-only view — choose one database "
                        f"to {action}.")
            self.assertIn(expected, w.log_text(), action)
        # nothing mutated in either database
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        for label, upc, title in (("Default", UPC_A, "Cola"),
                                  ("Dairy", UPC_A, "Milk")):
            db = reg.open(label)
            try:
                row = db.get(upc)
                self.assertEqual(row["title"], title)
                if upc == UPC_A and label == "Default":
                    self.assertEqual(row["quantity_on_hand"], 2)
                    self.assertEqual(row["category"], "Beverages")
            finally:
                db.close()
        self.assertFalse(w.audit_lost_mode)
        self.assertFalse(w.audit_product_mode)
        self.assertFalse(w.inventory_audit_mode)
        self.assertFalse(w.live_mode)

    def test_all_view_controls_disabled_and_restored(self):
        w = self.make_window()
        self._setup_two_dbs(w)
        w._show_all_databases()
        disabled_btns = [
            w.new_db_btn, w.edit_db_btn, w.sync_btn, w.live_btn,
            w.audit_lost_btn, w.audit_product_btn,
            w.inventory_audit_btn, w.anomalies_btn, w.undo_btn,
            w.dq_btn, w.copos_populate_btn, w.add_cat_btn, w.manage_cat_btn,
            w.manual_add_btn, w.details_btn, *w.action_buttons,
        ]
        for btn in disabled_btns:
            self.assertFalse(btn.isEnabled(), btn.text())
        self.assertFalse(w.scan_entry.isEnabled())
        self.assertFalse(w.add_btn.isEnabled())
        self.assertFalse(w.table_cat_combo.isEnabled())
        self.assertFalse(hasattr(w, "discontinued_check"))
        self.assertFalse(hasattr(w, "plus1_btn"))
        self.assertFalse(hasattr(w, "minus1_btn"))
        # selecting row in all-view does not re-enable mutating controls
        w.select_row(f"default::{UPC_A}")
        self.assertFalse(w.table_cat_combo.isEnabled())
        self.assertFalse(hasattr(w, "discontinued_check"))
        self.assertFalse(w.details_btn.isEnabled())
        self.assertEqual(w.selected_codes(), [f"default::{UPC_A}"])
        # exit back to current database
        w._switch_db(w.label)
        self.assertFalse(w._is_all_databases())
        self.assertEqual(w.header_db_label.text(), "Default")
        self.assertEqual(w.windowTitle(), "Barcode Inventory — Default")
        self.assertTrue(w.new_db_btn.isEnabled())
        self.assertTrue(w.edit_db_btn.isEnabled())
        self.assertTrue(w.sync_btn.isEnabled())
        self.assertTrue(w.live_btn.isEnabled())
        self.assertTrue(w.audit_lost_btn.isEnabled())
        self.assertTrue(w.audit_product_btn.isEnabled())
        self.assertTrue(w.inventory_audit_btn.isEnabled())
        self.assertTrue(w.anomalies_btn.isEnabled())
        self.assertTrue(w.undo_btn.isEnabled())
        self.assertTrue(w.dq_btn.isEnabled())
        self.assertTrue(w.copos_populate_btn.isEnabled())
        self.assertTrue(w.add_cat_btn.isEnabled())
        self.assertTrue(w.manage_cat_btn.isEnabled())
        self.assertTrue(w.scan_entry.isEnabled())
        self.assertTrue(w.add_btn.isEnabled())
        self.assertTrue(w.manual_add_btn.isEnabled())
        self.assertIn("Returned to database 'Default' (editing enabled).", w.log_text())

    def test_all_view_export_all_rows_and_empty_message(self):
        w = self.make_window()
        self._setup_two_dbs(w)
        w._show_all_databases()
        out_json = self.tmp / "all.json"
        self.assertEqual(w.export_to(out_json, "json"), 4)
        import json as _json
        rows = _json.loads(out_json.read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(not k.startswith("_") for k in rows[0]))
        self.assertEqual({r["upc"] for r in rows}, {UPC_A, UPC_B, UPC_C})
        out_csv = self.tmp / "all.csv"
        self.assertEqual(w.export_to(out_csv, "csv"), 4)
        self.assertIn("Exported 4 products", w.log_text())
        # empty all-view message
        w2 = self.make_window(databases_dir=self.tmp / "empty-dbs")
        w2._show_all_databases()
        self.assertEqual(w2.export_to(self.tmp / "empty.json", "json"), 0)
        self.assertIn("Nothing to export - all databases are empty.", w2.log_text())

    def test_all_view_workflow_label_filter_live_refusal_and_identity_recollect(self):
        # restricted identity sees only Dairy
        sam = wf_identity("staff", "sam", "Sam Staff", restricted=True,
                          aisles=[{"slug": "dairy", "label": "Dairy", "access": "read"}])
        w = self.make_window()
        w.prepare_close()
        w2 = self.make_window(
            databases_dir=self.dbdir,
            workflow_client=FakeWorkflowClient(sam, True),
            label="Dairy")
        # create rows in both DBs via registry
        self.seed(w2, "Default", UPC_A, title="Hidden Cola")
        self.seed(w2, "Dairy", UPC_C, title="Visible Yogurt")
        w2.refresh_list()
        w2._show_all_databases()
        self.assertEqual([r["_db_label"] for r in w2.model.rows], ["Dairy"])
        self.assertEqual([r["upc"] for r in w2.model.rows], [UPC_C])
        # live mode refuses all-databases view and keeps current label
        w3 = self.make_window(databases_dir=self.tmp / "live-view")
        self.seed(w3, "Default", UPC_A, title="Local")
        w3.live_mode = True
        w3.clear_log()
        w3._show_all_databases()
        self.assertFalse(w3._is_all_databases())
        self.assertIn("Exit Live Mode to view all databases", w3.log_text())
        w3.live_mode = False
        # identity callback while in all-view recollects visible rows
        w4 = self.make_window(databases_dir=self.tmp / "wf-view")
        self.seed(w4, "Default", UPC_A, title="Cola")
        self.seed(w4, "Dairy", UPC_C, title="Yogurt")
        w4._show_all_databases()
        self.assertEqual(w4.model.rowCount(), 2)
        w4._on_workflow_identity(sam)
        # restricted to Dairy (current label switched to Dairy if allowed)
        self.assertEqual({r["_db_label"] for r in w4.model.rows}, {"Dairy"})

    def test_all_view_double_click_and_dq_jump_exit(self):
        w = self.make_window()
        self._setup_two_dbs(w)
        w._show_all_databases()
        # double-clickish guard
        w.clear_log()
        self.assertIsNone(w.show_details(UPC_A))
        self.assertIn("choose one database to edit products", w.log_text())
        # data-quality jump exits all-view and opens target DB/product
        row = w.open_data_quality_product("dairy", UPC_C)
        self.assertIsNotNone(row)
        self.assertFalse(w._is_all_databases())
        self.assertEqual(w.label, "Dairy")
        self.assertEqual(w.windowTitle(), "Barcode Inventory — Dairy")



    def test_all_view_combo_select_other_label_and_reenter(self):
        w = self.make_window()
        self._setup_two_dbs(w)
        w.db_combo.setCurrentText(ALL_DATABASES_LABEL)
        self.assertTrue(w._is_all_databases())
        w.db_combo.setCurrentText("Dairy")
        self.assertFalse(w._is_all_databases())
        self.assertEqual(w.label, "Dairy")
        self.assertEqual(w.header_db_label.text(), "Dairy")
        self.assertEqual(w.model.rowCount(), 2)
        self.assertEqual(w.db_combo.currentText(), "Dairy")
        # re-enter all view from Dairy via the public helper
        w.show_all_databases()
        self.assertTrue(w._is_all_databases())
        self.assertEqual(w.model.rowCount(), 4)
        self.assertEqual(w.db_combo.currentText(), ALL_DATABASES_LABEL)

    def test_all_view_export_ui_allowed_for_readonly_and_empty(self):
        rita = wf_identity("readonly", "rita", "Rita Readonly")
        w = self.make_window(workflow_client=FakeWorkflowClient(rita, True))
        self.seed(w, "Default", UPC_A, title="Cola")
        self.seed(w, "Dairy", UPC_C, title="Milk")
        w.refresh_list()
        # readonly can enter the read-only combined view
        w.show_all_databases()
        self.assertTrue(w._is_all_databases())
        out = self.tmp / "exported-all.json"
        with mock.patch("app.QFileDialog.getSaveFileName",
                        return_value=(str(out), "JSON")) as fd:
            w._export_ui("json")
        self.assertEqual(fd.call_count, 1)
        self.assertIn("all-databases.json", fd.call_args.args[2])
        self.assertTrue(out.exists())
        self.assertIn("Exported 2 products", w.log_text())
        # empty combined view logs the all-databases empty message
        w2 = self.make_window(databases_dir=self.tmp / "empty-export-ui")
        w2.show_all_databases()
        w2.clear_log()
        with mock.patch("app.QFileDialog.getSaveFileName",
                        return_value=(str(self.tmp / "never.json"), "JSON")):
            w2._export_ui("json")
        self.assertIn("Nothing to export - all databases are empty.", w2.log_text())


# ── Background per-database lookup queue ──────────────────────────────
class TestLookupQueue(WaveCase):
    def test_queue_status_single_multi_live_and_all_view(self):
        w = self.make_window(lookup_retry_delay=0)
        self.seed(w, "Default", UPC_A, title="A")
        self.seed(w, "Dairy", UPC_A, title="D")
        w._refresh_db_choices()
        w._enqueue_lookup_job("default", UPC_A)
        w._update_queue_status()
        self.assertEqual(w.queue_status_label.text(),
                         "Lookup queue: Default — 1 pending")
        self.assertIn("background:", w.queue_status_label.styleSheet())
        # switch to Dairy so current-first sorting puts Dairy first
        w._switch_db("Dairy")
        w._enqueue_lookup_job("default", UPC_B)
        w._enqueue_lookup_job("dairy", UPC_A)
        w._update_queue_status()
        self.assertEqual(w.queue_status_label.text(),
                         "Lookup queue: 3 pending (Dairy 1 · Default 2)")
        w.live_mode = True
        w._live_pending = 0
        w._update_queue_status()
        self.assertEqual(w.queue_status_label.text(),
                         "Live Mode: cloud database · refresh every 30s")
        w._live_pending = 2
        w._update_queue_status()
        self.assertEqual(w.queue_status_label.text(),
                         "Live Mode: 2 live scan(s) queued — saving to cloud…")
        w._live_pending = 0
        w.live_mode = False
        w._all_databases_mode = True
        w._update_queue_status()
        self.assertEqual(w.queue_status_label.text(), "All databases — view only")
        self.assertEqual(w.queue_status_label.styleSheet(), "")
        w._all_databases_mode = False
        u = self.make_window(databases_dir=self.tmp / "empty-q")
        self.assertEqual(u.queue_status_label.text(), "")

    def test_enqueue_dedupe_and_scan_already_queued_logs(self):
        provider_calls = []

        def provider(code):
            provider_calls.append(code)
            return {"lookup_status": "found", "title": "Water"}, ["db"]

        w = self.make_window(lookup_provider=provider, lookup_retry_delay=0)
        w.process_scan(UPC_A)
        self.assertIn("queued for lookup", w.log_text())
        self.assertEqual(w.queue_status_label.text(),
                         "Lookup queue: Default — 1 pending")
        self.assertFalse(w._enqueue_lookup_job("default", UPC_A))
        # scanning same code again records qty but notes lookup already queued
        w.clear_log()
        w.process_scan(UPC_A)
        self.assertIn("lookup already queued", w.log_text())
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 2)
        self.assertEqual(len(w._pending_jobs["default"]), 1)
        w._process_lookup_queue_until_idle()
        self.assertEqual(provider_calls, [UPC_A])
        self.assertEqual(w.db.get(UPC_A)["title"], "Water")
        self.assertEqual(w.queue_status_label.text(), "")

    def test_persisted_pending_resume_cleanup_and_plural_log(self):
        w = self.make_window()
        self.seed(w, "Default", UPC_A, title="", lookup_status="not_found")
        self.seed(w, "Dairy", UPC_B, title="", lookup_status="not_found")
        w.db.queue_lookup(UPC_A)
        w.db.queue_lookup(UPC_C)  # owns no product row -> cleaned up
        dairy = idb.DatabaseRegistry(base_dir=self.dbdir).open("Dairy")
        try:
            dairy.queue_lookup(UPC_B)
        finally:
            dairy.close()
        w.prepare_close()

        found = []
        def provider(code):
            found.append(code)
            return {"lookup_status": "found", "title": f"Found {code}"}, ["resume"]

        w2 = self.make_window(lookup_provider=provider, lookup_retry_delay=0)
        self.assertIn("Resumed 2 pending product lookups from saved queues.",
                      w2.log_text())
        self.assertEqual(w2.queue_status_label.text(),
                         "Lookup queue: 2 pending (Default 1 · Dairy 1)")
        w2._process_lookup_queue_until_idle()
        self.assertEqual(sorted(found), sorted([UPC_A, UPC_B]))
        self.assertEqual(w2.db.pending_lookups(), [])
        dairy2 = idb.DatabaseRegistry(base_dir=self.dbdir).open("Dairy")
        try:
            self.assertEqual(dairy2.pending_lookups(), [])
            self.assertEqual(dairy2.get(UPC_B)["title"], f"Found {UPC_B}")
            self.assertTrue(dairy2.get(UPC_B).get("lookup_attempted_at"))
        finally:
            dairy2.close()
        self.assertEqual(w2.db.get(UPC_A)["title"], f"Found {UPC_A}")
        self.assertEqual(w2.db.pending_lookups(), [])

    def test_worker_fifo_provider_found_error_gs1_and_retry_backoff(self):
        calls = []
        sleeps = []
        def provider(code):
            calls.append(code)
            if code == UPC_E:
                raise RuntimeError("provider boom")
            return {"lookup_status": "found", "title": f"Found {code}",
                    "brand": "BrandX", "size": "1 ea", "category": "Beverages"}, ["src1"]

        w = self.make_window(lookup_provider=provider, lookup_retry_delay=0.5,
                             lookup_sleep=lambda s: sleeps.append(s))
        w.process_scan(UPC_E)
        w.process_scan(UPC_A)
        w._process_lookup_queue_until_idle(timeout=5.0)
        self.assertEqual(calls, [UPC_E, UPC_E, UPC_E, UPC_A])
        self.assertEqual(sleeps, [1.0, 1.5])
        log = w.log_text()
        self.assertIn(f"{UPC_E}: no online match (provider boom)", log)
        self.assertIn("saved as unknown [qty 1]", log)
        self.assertIn("(re-scan later to retry)", log)
        self.assertIn(f"GS1: {idb.gs1_verified_url(UPC_E)}", log)
        self.assertIn(f"{UPC_A}  Found {UPC_A}", log)
        self.assertIn("brand: BrandX", log)
        self.assertIn("via src1", log)
        self.assertIn("[qty 1]", log)
        # retry that succeeds on 3rd attempt finds the product
        seq = []
        def flaky(code):
            seq.append(code)
            if len(seq) < 3:
                return ({"lookup_status": "not_found"}, [], True)
            return ({"lookup_status": "found", "title": "Retried"}, ["src2"])
        w2 = self.make_window(databases_dir=self.tmp / "retry-dbs",
                              lookup_provider=flaky, lookup_retry_delay=0,
                              lookup_sleep=lambda s: None)
        w2.process_scan(UPC_B)
        w2._process_lookup_queue_until_idle()
        self.assertEqual(seq, [UPC_B, UPC_B, UPC_B])
        self.assertEqual(w2.db.get(UPC_B)["title"], "Retried")
        self.assertTrue(w2.db.get(UPC_B).get("lookup_attempted_at"))
        self.assertEqual(w2.db.pending_lookups(), [])

    def test_cross_db_result_applied_while_switched_away_with_prefix(self):
        def provider(code):
            return {"lookup_status": "found", "title": "Found Away",
                    "brand": "B", "category": "Beverages"}, ["away"]

        w = self.make_window(lookup_provider=provider, lookup_retry_delay=0)
        self.seed(w, "Dairy", UPC_C, title="Dairy Item")
        w._refresh_db_choices()
        w.process_scan(UPC_A)  # queued in Default
        self.assertEqual(w._current_slug(), "default")
        w._switch_db("Dairy")
        self.assertEqual(w.label, "Dairy")
        w.clear_log()
        w._process_lookup_queue_until_idle()
        self.assertIn(f"[Default] {UPC_A}  Found Away", w.log_text())
        self.assertIn("via away", w.log_text())
        # Default file updated, current Dairy list unaffected
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        db = reg.open("Default")
        try:
            self.assertEqual(db.get(UPC_A)["title"], "Found Away")
            self.assertEqual(db.pending_lookups(), [])
            self.assertTrue(db.get(UPC_A).get("lookup_attempted_at"))
        finally:
            db.close()
        self.assertIsNone(w.db.get(UPC_A))
        self.assertEqual(w.queue_status_label.text(), "")
        w._switch_db("Default")
        self.assertEqual(w.db.get(UPC_A)["title"], "Found Away")

    def test_delete_code_cancels_pending_and_skips_result(self):
        calls = []
        def provider(code):
            calls.append(code)
            return {"lookup_status": "found", "title": "Deleted Found"}, []

        w = self.make_window(lookup_provider=provider, lookup_retry_delay=0)
        w.process_scan(UPC_A)
        self.assertEqual(w.queue_status_label.text(),
                         "Lookup queue: Default — 1 pending")
        w.ask_confirm = lambda title, text: True
        w.refresh_list()
        w.select_row(UPC_A)
        self.assertEqual(w._delete_selected(), 1)
        self.assertEqual(w.queue_status_label.text(), "")
        self.assertEqual(w._pending_jobs, {})
        w._process_lookup_queue_until_idle()
        log = w.log_text()
        self.assertNotIn("Deleted Found", log)
        self.assertIsNone(w.db.get(UPC_A))

    def test_clear_and_delete_database_cancel_pending_jobs(self):
        w = self.make_window()
        self.seed(w, "Default", UPC_A, title="A")
        w.process_scan(UPC_B)
        self.assertEqual(w._pending_jobs.get("default", {}).get(UPC_B) is not None, True)
        ok, removed = w.clear_database("Default")
        self.assertTrue(ok)
        self.assertGreaterEqual(removed, 1)
        self.assertEqual(w._pending_jobs, {})
        self.assertEqual(w.queue_status_label.text(), "")
        w.clear_log()
        w._process_lookup_queue_until_idle()
        self.assertNotIn("no online match", w.log_text())
        # delete database cancels pending
        w2 = self.make_window(databases_dir=self.tmp / "delete-db")
        w2.create_database("Produce")
        w2.process_scan(UPC_C)
        self.assertIn("produce", w2._pending_jobs)
        ok, msg = w2.delete_database("Produce")
        self.assertTrue(ok, msg)
        self.assertNotIn("produce", w2._pending_jobs)
        self.assertEqual(w2.queue_status_label.text(), "")
        w2._process_lookup_queue_until_idle()

    def test_rename_database_moves_pending_jobs_and_applies(self):
        def provider(code):
            return {"lookup_status": "found", "title": "Renamed Found"}, ["ren"]

        w = self.make_window(lookup_provider=provider, lookup_retry_delay=0)
        w.create_database("Produce")
        w.process_scan(UPC_A)
        self.assertIn("produce", w._pending_jobs)
        self.assertEqual(w.queue_status_label.text(),
                         "Lookup queue: Produce — 1 pending")
        ok, msg = w.rename_database("Produce", "Fresh")
        self.assertTrue(ok, msg)
        self.assertIn("fresh", w._pending_jobs)
        self.assertNotIn("produce", w._pending_jobs)
        self.assertEqual(w.queue_status_label.text(),
                         "Lookup queue: Fresh — 1 pending")
        w._process_lookup_queue_until_idle()
        row = w.db.get(UPC_A)
        self.assertEqual(row["title"], "Renamed Found")
        self.assertEqual(w.queue_status_label.text(), "")

    def test_refresh_selected_queues_marks_pending_and_cloud_agent_enqueue(self):
        calls = []
        def provider(code):
            calls.append(code)
            return {"lookup_status": "found", "title": "Refreshed Row",
                    "brand": "PB"}, ["testdb"]

        w = self.make_window(lookup_provider=provider, lookup_retry_delay=0)
        self.seed(w, "Default", UPC_A, title="Old Row")
        agent = FakeAgent()
        w.cloud_agent = agent
        w.refresh_list()
        w.select_row(UPC_A)
        self.assertEqual(w._refresh_selected(), 1)
        self.assertIn("Queued 1 product for re-lookup.", w.log_text())
        self.assertEqual(w.queue_status_label.text(),
                         "Lookup queue: Default — 1 pending")
        self.assertEqual(w.db.pending_lookups(), [UPC_A])
        # second click: already queued/running
        w.clear_log()
        self.assertEqual(w._refresh_selected(), 0)
        self.assertIn("already queued or running", w.log_text())
        w._process_lookup_queue_until_idle()
        self.assertEqual(calls, [UPC_A])
        row = w.db.get(UPC_A)
        self.assertEqual(row["title"], "Refreshed Row")
        self.assertEqual(w.db.pending_lookups(), [])
        self.assertTrue(row.get("lookup_attempted_at"))
        self.assertEqual(agent.lookups[-1][0:2], ("default", UPC_A))
        self.assertEqual(agent.lookups[-1][4], "found")
        self.assertIn("Refreshed Row", w.log_text())

    def test_refresh_code_is_queued_async_and_guarded_dedupe(self):
        def provider(code):
            return {"lookup_status": "found", "title": "Async Found"}, ["x"]

        w = self.make_window(lookup_provider=provider, lookup_retry_delay=0)
        self.seed(w, "Default", UPC_A, title="Old")
        row = w.refresh_code(UPC_A)
        self.assertEqual(row["title"], "Old")
        self.assertEqual(w.db.pending_lookups(), [UPC_A])
        self.assertEqual(w.queue_status_label.text(),
                         "Lookup queue: Default — 1 pending")
        # dedupe log when called again
        w.clear_log()
        w.refresh_code(UPC_A)
        self.assertIn("lookup already queued or running", w.log_text())
        w._process_lookup_queue_until_idle()
        self.assertEqual(w.db.get(UPC_A)["title"], "Async Found")

    def test_audit_catalog_queued_log_and_pending_cleanup(self):
        def provider(code):
            return {"lookup_status": "found", "title": "Audit Found"}, ["a"]

        w = self.make_window(lookup_provider=provider, lookup_retry_delay=0)
        w.toggle_audit_product_mode()
        w.process_scan(UPC_A)
        self.assertIn("audit product catalog — new UPC added to Default (qty 1) — "
                      "queued for lookup", w.log_text())
        w._process_lookup_queue_until_idle()
        self.assertEqual(w.db.get(UPC_A)["title"], "Audit Found")
        self.assertEqual(w.db.pending_lookups(), [])

    def test_close_stops_worker_thread_and_timer_without_dangling(self):
        w = self.make_window()
        self.seed(w, "Default", UPC_A, title="A")
        w.process_scan(UPC_B)
        worker = w._lookup_worker
        self.assertIsNotNone(worker)
        self.assertTrue(worker.is_alive())
        self.assertTrue(w._lookup_poll_timer.isActive())
        w.prepare_close()
        self.assertTrue(w._db_closed)
        self.assertFalse(w._lookup_poll_timer.isActive())
        self.assertFalse(worker.is_alive())
        self.assertTrue(worker.daemon)
        self.assertEqual(w._pending_jobs, {})
        # pending marker remains persisted for the next launch
        db = idb.InventoryDB(str(self.dbdir / "default.db"))
        try:
            self.assertIn(UPC_B, db.pending_lookups())
        finally:
            db.close()



    def test_error_tuple_without_text_logs_network_trouble_note(self):
        seq = []
        def provider(code):
            seq.append(code)
            return ({"lookup_status": "not_found"}, [], True)

        w = self.make_window(lookup_provider=provider, lookup_retry_delay=0,
                             lookup_sleep=lambda s: None)
        w.process_scan(UPC_D)
        w._process_lookup_queue_until_idle()
        self.assertEqual(len(seq), 3)
        log = w.log_text()
        self.assertIn("no online match (network trouble during lookup)", log)
        self.assertIn(f"GS1: {idb.gs1_verified_url(UPC_D)}", log)
        self.assertIn("[qty 1]", log)
        self.assertEqual(w.db.get(UPC_D)["lookup_status"], "not_found")
        self.assertEqual(w.db.pending_lookups(), [])

    def test_queue_status_on_new_database_and_live_toggle(self):
        w = self.make_window()
        w.create_database("Produce")
        self.assertEqual(w.queue_status_label.text(), "")
        w.process_scan(UPC_A)
        self.assertEqual(w.queue_status_label.text(),
                         "Lookup queue: Produce — 1 pending")
        cloud = mock.Mock()
        cfg = mock.Mock(configured=True)
        cloud.load_cloud_config.return_value = cfg
        cloud.export_cloud_inventory.return_value = {
            "databases": [{"slug": "default", "label": "Default"}],
            "products": [], "categories": []}
        cloud.live_refresh_mirror.side_effect = self._mirror_noop
        w.cloud_api = cloud
        self.assertTrue(w._toggle_live_mode())
        self.assertEqual(w.queue_status_label.text(),
                         "Live Mode: cloud database · refresh every 30s")
        self.assertTrue(w._toggle_live_mode())
        self.assertFalse(w.live_mode)
        self.assertEqual(w.queue_status_label.text(),
                         "Lookup queue: Produce — 1 pending")
        w._process_lookup_queue_until_idle()

    @staticmethod
    def _mirror_noop(registry, cfg, export=None):
        return {"databases": 1, "products": 0, "changed": 0}


# ── Product details image / GS1 actions ───────────────────────────────
class TestDetailsImageGS1(WaveCase):
    def _dialog(self, row, **kwargs):
        dlg = ProductDetailsDialog(None, row, **kwargs)
        self._dialogs.append(dlg)
        return dlg

    def test_gs1_button_present_and_opener_gets_verified_url(self):
        opened = []
        dlg = self._dialog({"upc": UPC_A}, open_url=opened.append)
        self.assertTrue(hasattr(dlg, "gs1_btn"))
        self.assertFalse(dlg.gs1_btn.isHidden())
        url = dlg._open_gs1_lookup()
        self.assertEqual(url, idb.gs1_verified_url(UPC_A))
        self.assertEqual(opened, [idb.gs1_verified_url(UPC_A)])
        dlg.gs1_btn.click()
        self.assertEqual(opened[-1], idb.gs1_verified_url(UPC_A))

    def test_image_button_valid_http_only(self):
        valid = "https://images.example.invalid/p.jpg"
        opened = []
        dlg = self._dialog({"upc": UPC_A, "image_url": valid},
                           open_url=opened.append)
        self.assertEqual(dlg.image_url, valid)
        self.assertFalse(dlg.image_btn.isHidden())
        self.assertEqual(dlg.image_btn.text(), "Image")
        self.assertEqual(dlg._open_product_image(), valid)
        opened.clear()
        dlg.image_btn.click()
        self.assertEqual(opened, [valid])
        for bad in ("javascript:alert(1)", "file:///synthetic.png",
                    "ftp://example.invalid/a.jpg", "http://",
                    "not a url", "", None):
            d = self._dialog({"upc": UPC_A, "image_url": bad},
                             open_url=opened.append)
            self.assertEqual(d.image_url, "", bad)
            self.assertTrue(d.image_btn.isHidden(), bad)
            opened.clear()
            self.assertIsNone(d._open_product_image())
            self.assertEqual(opened, [])
            self.assertIsNone(d.thumbnail_pixmap)

    def test_thumbnail_injected_bytes_pixmap_and_failure_offline(self):
        valid = "https://images.example.invalid/p.png"
        fetched = []
        dlg = self._dialog(
            {"upc": UPC_A, "image_url": valid},
            fetch_image=lambda url: (fetched.append(url), make_png_bytes())[1])
        pix = dlg.wait_for_thumbnail(2.0)
        self.assertEqual(fetched, [valid])
        self.assertIsInstance(pix, QPixmap)
        self.assertFalse(pix.isNull())
        self.assertIs(dlg.thumbnail_pixmap, pix)
        self.assertFalse(dlg.thumbnail_label.isHidden())

        # QPixmap return value accepted
        src = QPixmap(2, 2)
        src.fill(Qt.GlobalColor.red)
        dlg2 = self._dialog({"upc": UPC_A, "image_url": valid},
                            fetch_image=lambda url: src)
        pix2 = dlg2.wait_for_thumbnail(2.0)
        self.assertIsInstance(pix2, QPixmap)
        self.assertFalse(pix2.isNull())

        # fetch failure falls back silently (no crash, label stays hidden)
        def boom(url):
            raise RuntimeError("no image")
        dlg3 = self._dialog({"upc": UPC_A, "image_url": valid},
                            fetch_image=boom)
        self.assertIsNone(dlg3.wait_for_thumbnail(2.0))
        self.assertTrue(dlg3.thumbnail_label.isHidden())

        # no fetch_image -> no fetch, no network, no thumbnail thread work
        with mock.patch("urllib.request.urlopen",
                        side_effect=AssertionError("network used")), \
                mock.patch("socket.socket",
                           side_effect=AssertionError("network used")):
            dlg4 = self._dialog({"upc": UPC_A, "image_url": valid},
                                open_url=lambda u: None)
            self.assertIsNone(dlg4.thumbnail_pixmap)
            self.assertFalse(dlg4._thumb_timer.isActive())

    def test_app_build_details_wires_open_url_and_fetch_image(self):
        w = self.make_window()
        opened = []
        w.open_url_callback = opened.append
        w._fetch_image = lambda url: make_png_bytes()
        self.seed(w, "Default", UPC_A, title="Image Row",
                  image_url="https://images.example.invalid/x.png")
        dlg = w.build_details_dialog(UPC_A)
        self.add_dialog(dlg)
        self.assertEqual(dlg.image_url,
                         "https://images.example.invalid/x.png")
        dlg._open_gs1_lookup()
        self.assertEqual(opened[-1], idb.gs1_verified_url(UPC_A))
        dlg._open_product_image()
        self.assertEqual(opened[-1],
                         "https://images.example.invalid/x.png")
        pix = dlg.wait_for_thumbnail(2.0)
        self.assertIsNotNone(pix)
        self.assertFalse(pix.isNull())

    def test_default_fetch_image_is_opt_in_and_cli_online_only(self):
        import inspect
        src = inspect.getsource(default_fetch_image)
        self.assertIn("BarcodeInventoryApp/1.0", src)
        # existing dialogs with no image_url never start timer/thread
        dlg = self._dialog({"upc": UPC_A, "title": "Plain"})
        self.assertEqual(dlg.image_url, "")
        self.assertTrue(dlg.image_btn.isHidden())
        self.assertFalse(dlg._thumb_timer.isActive())

    def test_legacy_open_link_callback_is_not_used_for_details_urls(self):
        w = self.make_window()
        opened = []
        spoilage_calls = []
        w.open_url_callback = opened.append
        w.open_link_callback = lambda link, info: (spoilage_calls.append((link, info)), True)[1]
        self.seed(w, "Default", UPC_A, title="Legacy Link",
                  image_url="https://images.example.invalid/a.png")
        dlg = w.build_details_dialog(UPC_A)
        self.add_dialog(dlg)
        dlg._open_gs1_lookup()
        self.assertEqual(opened[-1], idb.gs1_verified_url(UPC_A))
        dlg._open_product_image()
        self.assertEqual(opened[-1],
                         "https://images.example.invalid/a.png")
        # External product/GS1 URLs must never launch the Spoilage check.
        self.assertEqual(spoilage_calls, [])
        # Spoilage deep links still use the injected link callback.
        w.open_spoilage_check(UPC_A, 1, 2, 3)
        self.assertEqual(len(spoilage_calls), 1)
        self.assertEqual(spoilage_calls[0][1]["code"], UPC_A)

    def test_app_thumbnail_injection_via_constructor_and_no_network(self):
        valid = "https://images.example.invalid/model.png"
        w = self.make_window(
            fetch_image=lambda url: make_png_bytes(),
            open_url_callback=lambda url: None)
        self.seed(w, "Default", UPC_A, title="Injected", image_url=valid)
        with mock.patch("urllib.request.urlopen",
                        side_effect=AssertionError("network used")), \
                mock.patch("socket.socket",
                           side_effect=AssertionError("network used")):
            dlg = w.build_details_dialog(UPC_A)
            self.add_dialog(dlg)
            pix = dlg.wait_for_thumbnail(2.0)
            self.assertIsNotNone(pix)
            self.assertFalse(pix.isNull())
            # malformed row image URL: button hidden, no fetch started
            dlg2 = self._dialog({"upc": UPC_B, "image_url": "javascript:x"},
                                fetch_image=lambda url: (_ for _ in ()).throw(
                                    AssertionError("should not fetch")))
            self.assertTrue(dlg2.image_btn.isHidden())
            self.assertIsNone(dlg2.wait_for_thumbnail(0.05))


class TestNotFoundVisibility(WaveCase):
    def test_unknowns_hidden_by_default_toggled_manual_and_sorted_last(self):
        from models import sort_rows
        w = self.make_window()
        self.seed(w, "Default", UPC_A, title="Z Known", lookup_status="found", qty=5)
        self.seed(w, "Default", UPC_B, title="", lookup_status="not_found", qty=3)
        w.refresh_list()
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_A])
        self.assertEqual(w.filter_chips["notfound"].text(), "Not found (1)")
        self.assertEqual(w.show_not_found_action.text(),
                         "Show not found products (1)")
        self.assertFalse(w.show_not_found_action.isChecked())
        # Product-menu toggle and quick-filter chip stay in sync and isolate
        w.show_not_found_action.trigger()
        self.assertTrue(w.filter_chips["notfound"].isChecked())
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_B])
        self.assertEqual(w.match_label.text(), "1 shown")
        w.clear_filters_btn.click()
        self.assertFalse(w.show_not_found_action.isChecked())
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_A])
        self.assertFalse(w._passes_quick_filters({
            "upc": UPC_B, "lookup_status": "not_found",
            "manually_populated": 0}))
        # Audit catalog modes still display unknowns so new scans keep marks
        w.audit_product_mode = True
        w.refresh_list()
        self.assertEqual({r["upc"] for r in w.model.rows}, {UPC_A, UPC_B})
        w.audit_product_mode = False
        # Manual populate removes the unknown state; clearing hides it again
        w.db.update_fields(UPC_B, {"manually_populated": 1}, history=False)
        w.refresh_list()
        self.assertIn(UPC_B, [r["upc"] for r in w.model.rows])
        self.assertEqual(w.filter_chips["notfound"].text(), "Not found (0)")
        w.db.update_fields(UPC_B, {"manually_populated": 0}, history=False)
        w.refresh_list()
        self.assertEqual(w.model.index_of_key(UPC_B), -1)
        # Sorting keeps unknown/no-info rows after identified rows in both dirs,
        # even when an empty title would normally sort first.
        rows = [{"upc": "b", "title": "", "lookup_status": "not_found"},
                {"upc": "a", "title": "Z", "lookup_status": "found"}]
        self.assertEqual([r["upc"] for r in sort_rows(rows, "title")],
                         ["a", "b"])
        self.assertEqual([r["upc"] for r in sort_rows(rows, "title", True)],
                         ["a", "b"])

    def test_bulk_quantity_spinbox_confirmation_and_apply(self):
        from PySide6.QtWidgets import QDialog
        from dialogs import BulkQuantityDialog
        w = self.make_window()
        dlg = BulkQuantityDialog(w, 2, initial=4, maximum=99)
        self.assertEqual(dlg.windowTitle(), "Edit quantity in bulk")
        self.assertEqual(dlg.spin.value(), 4)
        self.assertEqual((dlg.spin.minimum(), dlg.spin.maximum(),
                          dlg.spin.singleStep()), (-99, 99, 1))
        dlg.spin.setValue(12)
        self.assertEqual(dlg.quantity(), 12)
        dlg.close()

        self.seed(w, "Default", UPC_A, title="A", lookup_status="found", qty=2)
        self.seed(w, "Default", UPC_B, title="B", lookup_status="found", qty=2)
        w.refresh_list()
        w._select_codes([UPC_A, UPC_B], prefer=UPC_A)
        self.assertEqual(w.bulk_qty_action.text(), "Edit quantity in bulk…")
        self.assertTrue(w.bulk_qty_action.isEnabled())

        class FakeDlg:
            def __init__(self, parent, count, initial, maximum):
                self.count, self.initial, self.maximum = count, initial, maximum

            def exec(self):
                return QDialog.DialogCode.Accepted

            def quantity(self):
                return 9

        seen = []
        seen_initial = []

        def fake_init(parent, count, initial, maximum):
            seen_initial.append((count, initial, maximum))
            return FakeDlg(parent, count, initial, maximum)

        w.ask_bulk_quantity_confirm = lambda q, c: (seen.append((q, c)) or False)
        with mock.patch.object(app_mod, "BulkQuantityDialog", fake_init):
            self.assertEqual(w.edit_selected_quantity_bulk(), 0)
            self.assertEqual(seen[-1], (9, 2))
            self.assertEqual(seen_initial[-1][:2], (2, 2))
            self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 2)
            self.assertEqual(w.db.get(UPC_B)["quantity_on_hand"], 2)
            w.ask_bulk_quantity_confirm = lambda q, c: True
            self.assertEqual(w.edit_selected_quantity_bulk(), 2)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 9)
        self.assertEqual(w.db.get(UPC_B)["quantity_on_hand"], 9)
        for upc in (UPC_A, UPC_B):
            row = w.db.get(upc)
            self.assertEqual(row["shelf_stock"] + row["back_stock"], 9)
        self.assertEqual(w.set_quantity_bulk([UPC_A], 4), 1)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 4)

    def test_manually_populated_counts_as_identified_in_stats(self):
        w = self.make_window()
        self.seed(w, "Default", UPC_A, title="Online", lookup_status="found", qty=2)
        self.seed(w, "Default", UPC_B, title="Manual", lookup_status="not_found", qty=1)
        w.db.update_fields(UPC_B, {"manually_populated": 1}, history=False)
        self.seed(w, "Dairy", UPC_C, title="Unknown", lookup_status="not_found",
                  manually_populated=0, qty=1)
        w._refresh_db_choices()
        w.db_combo.setCurrentText("Default")
        w.refresh_list()
        self.assertEqual(w.db.stats()["identified"], 2)
        self.assertIn("2 products  ·  2 identified", w.stats_label.text())
        w.db_combo.setCurrentText(ALL_DATABASES_LABEL)
        self.assertIn("3 products  ·  2 identified", w.stats_label.text())


if __name__ == "__main__":
    unittest.main()
