#!/usr/bin/env python3
"""Offline (Qt offscreen) tests for the PySide6 category management port.

Run from pyside6-conversion:
    QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover \
        -s apps/inventory/tests -p 'test_category_manage_port.py' -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent
REPO = APP_DIR.parent
for _p in (str(APP_DIR), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtWidgets import QApplication  # noqa: E402

from suiteqt.theme import PAL, apply_theme  # noqa: E402

from app import InventoryMainWindow  # noqa: E402
from bridge import idb  # noqa: E402
from category_manage import (  # noqa: E402
    LIVE_MODE_CATEGORY_MSG,
    LIVE_MODE_MANAGE_MSG,
    ManageCategoriesDialog,
    delete_category,
    local_category_usage_counts,
    open_manage_categories_dialog,
    rename_category,
)

APP = QApplication.instance() or QApplication([])
apply_theme(APP)

UPC_A = "999000000001"
UPC_B = "999000000002"
UPC_C = "999000000003"
UPC_D = "999000000004"


class FakeWorkflowClient:
    def __init__(self, identity=None, signed_in=True):
        self.identity = identity
        self.signed_in = bool(signed_in)
        self.last_error = ""


def wf_identity(role="admin", username=None, display_name=None, permissions=None,
                restricted=False, aisles=None):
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


class CategoryCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="category-manage-test-")
        self.tmp = Path(self._tmp.name)
        self.dbdir = self.tmp / "databases"
        self._windows: list[InventoryMainWindow] = []
        self._dialogs: list[ManageCategoriesDialog] = []

    def tearDown(self):
        for dlg in self._dialogs:
            try:
                dlg.close()
            except Exception:
                pass
        for w in self._windows:
            try:
                w.live_mode = False
                w.prepare_close()
                app = QApplication.instance()
                if app is not None and hasattr(w, "scan_filter"):
                    app.removeEventFilter(w.scan_filter)
                w.close()
            except Exception:
                pass
        self._tmp.cleanup()

    def make_window(self, identity=None, **kwargs) -> InventoryMainWindow:
        kwargs.setdefault("databases_dir", self.dbdir)
        kwargs.setdefault("label", "Default")
        kwargs.setdefault("workflow_state_path", self.tmp / "workflow-session.json")
        kwargs.setdefault("cloud_config_path", self.tmp / "cloud-sync.json")
        kwargs.setdefault("workflow_client", FakeWorkflowClient(identity))
        kwargs.setdefault("offline", True)
        w = InventoryMainWindow(**kwargs)
        self._windows.append(w)
        return w

    def seed(self, w: InventoryMainWindow, label: str, upc: str, category: str,
             title: str = "Product", qty: int = 1):
        if label == w.label:
            db, close = w.db, False
        else:
            db = idb.DatabaseRegistry(base_dir=self.dbdir).open(label)
            close = True
        try:
            db.record_scan(upc, {
                "title": title, "brand": "Brand", "vendor": "Vendor",
                "category": category, "size": "1 ea", "srp": 1.0, "cost": 0.5,
                "lookup_status": "found",
            }, ["seed"], qty)
        finally:
            if close:
                db.close()

    def make_dialog(self, w, **kwargs) -> ManageCategoriesDialog:
        dlg = ManageCategoriesDialog(w, **kwargs)
        self._dialogs.append(dlg)
        return dlg


# ── Pure helper functions ───────────────────────────────────────────────
class TestCategoryFunctions(CategoryCase):
    def test_usage_counts_across_multiple_dbs_case_insensitive(self):
        w = self.make_window()
        self.seed(w, "Default", UPC_A, "Beverages", title="Cola")
        self.seed(w, "Default", UPC_B, "beverages", title="Water")
        self.seed(w, "Default", UPC_C, "Milk", title="Whole Milk")
        self.seed(w, "Default", UPC_D, "", title="Uncategorized")
        self.seed(w, "Snacks", UPC_A, "Beverages", title="Snack Cola")
        self.seed(w, "Snacks", UPC_B, "Imported Orphan", title="Orphan Snack")
        totals, details = local_category_usage_counts(w)
        self.assertEqual(totals, {
            "beverages": 3, "milk": 1, "imported orphan": 1})
        self.assertEqual(details, ["Default: 3", "Snacks: 2"])
        # Stored keys are normalized lower-case, blank categories ignored.
        self.assertNotIn("", totals)
        self.assertNotIn("Beverages", totals)

    def test_rename_across_multiple_dbs_parity_and_refresh_hooks(self):
        w = self.make_window()
        self.seed(w, "Default", UPC_A, "Beverages", title="Cola")
        self.seed(w, "Default", UPC_B, "beverages", title="Water")
        self.seed(w, "Snacks", UPC_C, "Beverages", title="Snack")
        self.seed(w, "Default", UPC_D, "Milk", title="Milk")
        w.refresh_list()
        with mock_wrap(w, "_refresh_category_choices") as choice_spy, \
                mock_wrap(w, "refresh_list") as list_spy, \
                mock_wrap(w, "_on_selection_changed") as sel_spy:
            ok, msg = rename_category(w, "Beverages", "Drinks")
        self.assertTrue(ok)
        self.assertEqual(
            msg,
            "Renamed category 'Beverages' to 'Drinks' (3 product(s) updated — "
            "Default: 2, Snacks: 1).")
        self.assertIn("Drinks", w.category_reg.list_categories())
        self.assertNotIn("Beverages", w.category_reg.list_categories())
        self.assertIn("Milk", w.category_reg.list_categories())
        # Direct upstream InventoryDB parity across every labeled database.
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        for label in ("Default", "Snacks"):
            db = reg.open(label)
            try:
                if label == "Default":
                    self.assertEqual(db.products_in_category("beverages"), [])
                    self.assertEqual(db.get(UPC_A)["category"], "Drinks")
                    self.assertEqual(db.get(UPC_B)["category"], "Drinks")
                    self.assertEqual(db.get(UPC_D)["category"], "Milk")
                else:
                    self.assertEqual(db.get(UPC_C)["category"], "Drinks")
            finally:
                db.close()
        self.assertTrue(choice_spy.called)
        self.assertTrue(list_spy.called)
        self.assertTrue(sel_spy.called)
        self.assertIn(msg, w.log_text())
        combo_items = [w.table_cat_combo.itemText(i)
                       for i in range(w.table_cat_combo.count())]
        self.assertIn("Drinks", combo_items)
        self.assertNotIn("Beverages", combo_items)

    def test_rename_unused_category_and_message(self):
        w = self.make_window()
        ok, added = w.category_reg.add("Snacks")
        self.assertTrue(ok, added)
        ok, msg = rename_category(w, "Snacks", "Snack Aisle")
        self.assertTrue(ok)
        self.assertEqual(
            msg, "Renamed category 'Snacks' to 'Snack Aisle' (no products used it).")
        self.assertIn("Snack Aisle", w.category_reg.list_categories())
        self.assertNotIn("Snacks", w.category_reg.list_categories())

    def test_rename_orphan_category_registry_fallback_and_failures(self):
        w = self.make_window()
        self.seed(w, "Default", UPC_A, "Imported Orphan", title="Orphan")
        # Category is only on product rows, not in the shared registry.
        self.assertNotIn("Imported Orphan", w.category_reg.list_categories())
        ok, msg = rename_category(w, "Imported Orphan", "orphan renamed")
        self.assertTrue(ok, msg)
        self.assertEqual(
            msg,
            "Renamed category 'Imported Orphan' to 'Orphan Renamed' "
            "(1 product(s) updated — Default: 1).")
        self.assertIn("Orphan Renamed", w.category_reg.list_categories())
        self.assertEqual(w.db.get(UPC_A)["category"], "Orphan Renamed")
        # Unknown unused category -> registry error passthrough, no changes.
        ok, msg = rename_category(w, "Ghost Category", "Whatever")
        self.assertFalse(ok)
        self.assertEqual(msg, "Category 'Ghost Category' was not found.")
        self.assertNotIn("Whatever", w.category_reg.list_categories())
        # Orphan rename to an existing label -> add error passthrough.
        self.seed(w, "Default", UPC_B, "Another Orphan", title="Orphan 2")
        ok, msg = rename_category(w, "Another Orphan", "Milk")
        self.assertFalse(ok)
        self.assertIn("already a category", msg)
        self.assertEqual(w.db.get(UPC_B)["category"], "Another Orphan")

    def test_rename_and_delete_refuse_live_mode(self):
        w = self.make_window()
        self.seed(w, "Default", UPC_A, "Beverages", title="Cola")
        self.assertTrue(w.category_reg.add("Unused Category")[0])
        before_cats = list(w.category_reg.list_categories())
        w.live_mode = True
        ok, msg = rename_category(w, "Beverages", "Drinks")
        self.assertFalse(ok)
        self.assertEqual(msg, LIVE_MODE_CATEGORY_MSG)
        ok, msg = delete_category(w, "Unused Category")
        self.assertFalse(ok)
        self.assertEqual(msg, LIVE_MODE_CATEGORY_MSG)
        self.assertEqual(w.category_reg.list_categories(), before_cats)
        self.assertEqual(w.db.get(UPC_A)["category"], "Beverages")
        # Open dialog is also refused in live mode with its own log message.
        w.clear_log()
        self.assertIsNone(open_manage_categories_dialog(w))
        self.assertIn(LIVE_MODE_MANAGE_MSG, w.log_text())
        self.assertFalse(hasattr(w, "_cat_manage_dialog"))
        w.live_mode = False

    def test_delete_refused_when_used_exact_message_and_details(self):
        w = self.make_window()
        self.seed(w, "Default", UPC_A, "Beverages", title="Cola")
        self.seed(w, "Snacks", UPC_B, "Beverages", title="Snack Cola")
        w.clear_log()
        ok, msg = delete_category(w, "Beverages")
        self.assertFalse(ok)
        self.assertEqual(
            msg,
            "Cannot delete 'Beverages': 2 product(s) still use it "
            "(Default: 1, Snacks: 1). Change their category first in Edit product "
            "or the category cell, or delete/rename only unused categories")
        self.assertIn("Beverages", w.category_reg.list_categories())
        self.assertEqual(w.db.get(UPC_A)["category"], "Beverages")
        self.assertIn(msg, w.log_text())
        # Lookup is case-insensitive; message keeps the requested spelling.
        ok2, msg2 = delete_category(w, "beverages")
        self.assertFalse(ok2)
        self.assertTrue(msg2.startswith(
            "Cannot delete 'beverages': 2 product(s) still use it"))

    def test_delete_unused_succeeds_registry_cloud_and_missing(self):
        w = self.make_window()
        self.assertTrue(w.category_reg.add("Temp Category")[0])
        calls = []
        w.queue_category_delete = lambda name: calls.append(name)
        w.refresh_list()
        ok, msg = delete_category(w, "Temp Category")
        self.assertTrue(ok, msg)
        self.assertEqual(msg, "Deleted category 'Temp Category'.")
        self.assertEqual(calls, ["Temp Category"])
        self.assertNotIn("Temp Category", w.category_reg.list_categories())
        self.assertIn(msg, w.log_text())
        combo_items = [w.table_cat_combo.itemText(i)
                       for i in range(w.table_cat_combo.count())]
        self.assertNotIn("Temp Category", combo_items)
        ok, msg = delete_category(w, "Does Not Exist")
        self.assertFalse(ok)
        self.assertEqual(msg, "Category 'Does Not Exist' was not found.")

    def test_cloud_hook_variants_and_failure_logging(self):
        w = self.make_window()
        self.assertTrue(w.category_reg.add("Renamed Cloud")[0])
        self.assertTrue(w.category_reg.add("Deleted Cloud")[0])

        def bad_rename(old, new):
            raise RuntimeError("boom rename")

        def bad_delete(name):
            raise RuntimeError("boom delete")

        w.queue_category_rename = bad_rename
        w.queue_category_delete = bad_delete
        ok, msg = rename_category(w, "Renamed Cloud", "Renamed Cloud 2")
        self.assertTrue(ok)
        self.assertIn("Queued cloud category rename failed: boom rename",
                      w.log_text())
        ok, msg = delete_category(w, "Deleted Cloud")
        self.assertTrue(ok)
        self.assertIn("Queued cloud category delete failed: boom delete",
                      w.log_text())

        # cloud_agent.enqueue_* fallback when no app-level queue hook exists.
        calls = []

        class FakeAgent:
            def enqueue_category_rename(self, old, new):
                calls.append(("rename", old, new))

            def enqueue_category_delete(self, name):
                calls.append(("delete", name))

        self.assertTrue(w.category_reg.add("Agent Cat")[0])
        w.queue_category_rename = None
        w.queue_category_delete = None
        w.cloud_agent = FakeAgent()
        ok, msg = rename_category(w, "Agent Cat", "Agent Cat 2")
        self.assertTrue(ok)
        self.assertEqual(calls[-1], ("rename", "Agent Cat", "Agent Cat 2"))
        ok, msg = delete_category(w, "Agent Cat 2")
        self.assertTrue(ok)
        self.assertEqual(calls[-1], ("delete", "Agent Cat 2"))

    def test_refresh_hook_failures_do_not_break_rename(self):
        w = self.make_window()
        self.seed(w, "Default", UPC_A, "Beverages", title="Cola")
        self.assertIsNotNone(w)
        w._refresh_category_choices = lambda: (_ for _ in ()).throw(
            RuntimeError("hook boom"))
        w.refresh_list = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("list boom"))
        ok, msg = rename_category(w, "Beverages", "Drinks")
        self.assertTrue(ok, msg)
        # Row update happened before UI refresh hooks threw.
        self.assertEqual(w.db.get(UPC_A)["category"], "Drinks")
        self.assertIn("Category UI refresh failed", w.log_text())


class TestManageCategoriesDialog(CategoryCase):
    def test_dialog_table_names_counts_orphans_and_selection(self):
        w = self.make_window()
        self.assertTrue(w.category_reg.add("Snacks")[0])
        self.seed(w, "Default", UPC_A, "Beverages", title="Cola")
        self.seed(w, "Default", UPC_B, "Beverages", title="Water")
        self.seed(w, "Default", UPC_C, "Orphan Category", title="Orphan")
        self.seed(w, "Snacks", UPC_D, "Beverages", title="Snack")
        dlg = self.make_dialog(w)
        self.assertEqual(dlg.windowTitle(), "Manage categories")
        self.assertEqual(dlg.table.columnCount(), 2)
        self.assertEqual(dlg.table.horizontalHeaderItem(0).text(), "Category")
        self.assertEqual(dlg.table.horizontalHeaderItem(1).text(), "Products using it")
        names = [row["name"] for row in dlg.category_rows]
        self.assertIn("Beverages", names)
        self.assertIn("Snacks", names)
        self.assertIn("Orphan Category", names)  # on rows but not in registry
        self.assertEqual(names, sorted(names, key=str.lower))
        self.assertEqual(len({n.lower() for n in names}), len(names))
        counts = {row["name"]: row["count"] for row in dlg.category_rows}
        self.assertEqual(counts["Beverages"], 3)
        self.assertEqual(counts["Orphan Category"], 1)
        self.assertEqual(counts["Snacks"], 0)
        self.assertEqual(dlg.table.rowCount(), len(names))
        self.assertEqual(dlg.table.item(names.index("Beverages"), 0).text(), "Beverages")
        self.assertEqual(dlg.table.item(names.index("Beverages"), 1).text(), "3")
        self.assertEqual(
            dlg.status_label.text(),
            f"{len(names)} categories. Select one, then Rename or Delete.")
        self.assertEqual(dlg.selected_category(), names[0])
        self.assertTrue(dlg.select_category("orphan category"))
        self.assertEqual(dlg.selected_category(), "Orphan Category")
        self.assertFalse(dlg.select_category("No Such Category"))

    def test_dialog_rename_delete_confirm_and_double_click(self):
        w = self.make_window()
        self.assertTrue(w.category_reg.add("Snacks")[0])
        self.assertTrue(w.category_reg.add("Delete Me")[0])
        self.seed(w, "Default", UPC_A, "Beverages", title="Cola")
        self.seed(w, "Snacks", UPC_B, "Beverages", title="Snack")
        prompts = []
        confirms = []

        def ask(parent, title, prompt, initial=""):
            prompts.append((title, prompt, initial))
            return "Drinks"

        def confirm(title, text):
            confirms.append((title, text))
            return True

        dlg = self.make_dialog(w, ask_text=ask, confirm=confirm)
        self.assertTrue(dlg.select_category("Beverages"))
        # Double-click triggers rename with the injected prompt.
        row = [i for i, r in enumerate(dlg.category_rows)
               if r["name"] == "Beverages"][0]
        dlg._on_double_click(row, 0)
        self.assertEqual(prompts[-1],
                         ("Rename category", "Rename 'Beverages' to:", "Beverages"))
        self.assertIn("Drinks", [r["name"] for r in dlg.category_rows])
        self.assertNotIn("Beverages", [r["name"] for r in dlg.category_rows])
        self.assertEqual(dlg.selected_category(), "Drinks")
        self.assertEqual(dlg.status_label.text(),
                         "Renamed category 'Beverages' to 'Drinks' "
                         "(2 product(s) updated — Default: 1, Snacks: 1).")
        self.assertIn(PAL["green"], dlg.status_label.styleSheet())

        # Delete an unused category with injected confirmation.
        self.assertTrue(dlg.select_category("Delete Me"))
        ok, msg = dlg.delete_selected()
        self.assertTrue(ok, msg)
        self.assertEqual(msg, "Deleted category 'Delete Me'.")
        self.assertEqual(confirms[-1][0], "Delete category")
        self.assertIn("Delete category 'Delete Me'?", confirms[-1][1])
        self.assertNotIn("Delete Me", [r["name"] for r in dlg.category_rows])
        self.assertIn(PAL["green"], dlg.status_label.styleSheet())

        # Delete a used category -> refused with red status and exact message.
        self.assertTrue(dlg.select_category("Drinks"))
        ok, msg = dlg.delete_selected()
        self.assertFalse(ok)
        self.assertTrue(msg.startswith(
            "Cannot delete 'Drinks': 2 product(s) still use it"))
        self.assertIn("Drinks", [r["name"] for r in dlg.category_rows])
        self.assertIn(PAL["red"], dlg.status_label.styleSheet())

        # Cancelled confirm leaves the category alone.
        self.assertTrue(w.category_reg.add("Keep Me")[0])
        dlg.refresh()
        dlg.confirm = lambda title, text: False
        self.assertTrue(dlg.select_category("Keep Me"))
        ok, msg = dlg.delete_selected()
        self.assertFalse(ok)
        self.assertIn("Keep Me", w.category_reg.list_categories())

        # No-op rename (blank or same name) does nothing.
        dlg.ask_text = lambda parent, title, prompt, initial="": "Drinks"
        self.assertTrue(dlg.select_category("Drinks"))
        ok, msg = dlg.rename_selected()
        self.assertFalse(ok)
        self.assertEqual(msg, "")

    def test_dialog_select_none_warns_and_app_callbacks_used(self):
        w = self.make_window()
        calls = []

        def app_rename(old, new):
            calls.append(("rename", old, new))
            return True, f"callback renamed {old}->{new}"

        def app_delete(name):
            calls.append(("delete", name))
            return True, f"callback deleted {name}"

        w.rename_category = app_rename
        w.delete_category = app_delete
        dlg = self.make_dialog(w, confirm=lambda title, text: True)
        real_selected = dlg.selected_category
        dlg.selected_category = lambda: None
        ok, msg = dlg.rename_selected()
        self.assertFalse(ok)
        self.assertEqual(msg, "Select a category first.")
        self.assertIn(PAL["orange"], dlg.status_label.styleSheet())
        ok, msg = dlg.delete_selected()
        self.assertFalse(ok)
        self.assertEqual(msg, "Select a category first.")
        dlg.selected_category = real_selected
        # With a row selected, callbacks are preferred over module functions.
        self.assertTrue(dlg.select_category("Beverages"))
        dlg.ask_text = lambda parent, title, prompt, initial="": "Drinks"
        ok, msg = dlg.rename_selected()
        self.assertTrue(ok)
        self.assertEqual(calls[-1], ("rename", "Beverages", "Drinks"))
        self.assertEqual(msg, "callback renamed Beverages->Drinks")
        self.assertEqual(dlg.status_label.text(), msg)
        self.assertTrue(w.category_reg.add("Unused Callback")[0])
        dlg.refresh()
        self.assertTrue(dlg.select_category("Unused Callback"))
        ok, msg = dlg.delete_selected()
        self.assertTrue(ok)
        self.assertEqual(calls[-1], ("delete", "Unused Callback"))
        self.assertEqual(dlg.status_label.text(), "callback deleted Unused Callback")

    def test_large_usage_count_display(self):
        w = self.make_window()
        for i in range(105):
            code = f"9990001{i:05d}"
            w.db.record_scan(code, {
                "title": f"Bulk {i}", "category": "Beverages",
                "lookup_status": "found"}, ["seed"], 1)
        dlg = self.make_dialog(w)
        row = [r for r in dlg.category_rows if r["name"] == "Beverages"][0]
        self.assertEqual(row["count"], 105)
        index = dlg.category_rows.index(row)
        self.assertEqual(dlg.table.item(index, 1).text(), "105")
        ok, msg = delete_category(w, "Beverages")
        self.assertFalse(ok)
        self.assertIn("Cannot delete 'Beverages': 105 product(s) still use it",
                      msg)

    def test_dialog_refresh_includes_new_orphan_and_keeps_selection(self):
        w = self.make_window()
        dlg = self.make_dialog(w)
        self.assertNotIn("Fresh Orphan", [r["name"] for r in dlg.category_rows])
        self.seed(w, "Default", UPC_A, "Fresh Orphan", title="Fresh")
        dlg.refresh(keep="Milk")
        self.assertIn("Fresh Orphan", [r["name"] for r in dlg.category_rows])
        self.assertEqual(dlg.selected_category(), "Milk")
        row = [r for r in dlg.category_rows if r["name"] == "Fresh Orphan"][0]
        self.assertEqual(row["count"], 1)


class TestOpenManageDialog(CategoryCase):
    def test_open_reuses_visible_dialog_and_recreates_after_close(self):
        w = self.make_window()
        dlg = open_manage_categories_dialog(w)
        self._dialogs.append(dlg)
        self.assertIsNotNone(dlg)
        self.assertIs(getattr(w, "_cat_manage_dialog"), dlg)
        self.assertTrue(dlg.isVisible())
        again = open_manage_categories_dialog(w)
        self.assertIs(again, dlg)
        dlg.close()
        APP.processEvents()
        fresh = open_manage_categories_dialog(w)
        self._dialogs.append(fresh)
        self.assertIsNot(fresh, dlg)
        self.assertTrue(fresh.isVisible())

    def test_workflow_permission_guard_blocks_and_defensive_guard(self):
        staff = wf_identity("staff", "sam", "Sam Staff")
        w = self.make_window(identity=staff)
        w.clear_log()
        self.assertIsNone(open_manage_categories_dialog(w))
        self.assertFalse(dlg_exists(w))
        self.assertIn("edit categories", w.log_text())
        self.assertIn("blocked", w.log_text())
        # Also test the happy path with admin identity.
        admin = wf_identity("admin", "ada", "Ada Admin")
        wa = self.make_window(identity=admin)
        dlg = open_manage_categories_dialog(wa)
        self._dialogs.append(dlg)
        self.assertIsNotNone(dlg)

        # Minimal fake app: guard hooks are optional/defensive.
        logs = []

        class FakeApp:
            live_mode = False

            def _log(self, msg):
                logs.append(msg)

            def _guard_all_databases(self, action):
                return False

            def _workflow_guard(self, action, perm):
                raise RuntimeError("guard boom")

        fake = FakeApp()
        self.assertIsNone(open_manage_categories_dialog(fake))
        self.assertTrue(any("Category management guard failed: guard boom" in m
                            for m in logs))

        class BlockedApp(FakeApp):
            def _guard_all_databases(self, action):
                return True

            def _workflow_guard(self, action, perm):
                raise AssertionError("guard should not be reached")

        self.assertIsNone(open_manage_categories_dialog(BlockedApp()))


# Small helper: unittest.mock.patch.object without importing mock at top.
from unittest import mock  # noqa: E402


def mock_wrap(obj, name):
    return mock.patch.object(obj, name, wraps=getattr(obj, name))


def dlg_exists(app) -> bool:
    dlg = getattr(app, "_cat_manage_dialog", None)
    if dlg is None:
        return False
    try:
        return dlg.isVisible()
    except RuntimeError:
        return False


if __name__ == "__main__":
    unittest.main()
