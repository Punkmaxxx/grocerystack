#!/usr/bin/env python3
"""Offline (Qt offscreen) tests for the PySide6 Barcode Inventory port.

Run from pyside6-conversion:
    QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s apps/inventory/tests -v
"""
from __future__ import annotations

import csv
import json
import os
import sqlite3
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

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit  # noqa: E402

from suiteqt.theme import apply_theme  # noqa: E402

from app import (  # noqa: E402
    STUB_TOOLS,
    InventoryMainWindow,
    build_parser,
    ensure_demo_databases,
)
from bridge import dq, idb, spoilage_bridge  # noqa: E402
from bridge import workflow_client as wf_client  # noqa: E402
from cloud_ui import LiveConflictDialog, LiveInventoryDB, SyncDataDialog  # noqa: E402
from dialogs import (  # noqa: E402
    AuditAnomaliesDialog,
    DataQualityDialog,
    EditDatabasesDialog,
    InventoryAuditDialog,
    ManualAddDialog,
    QuickAddProductDialog,
    ProductDetailsDialog,
    UndoHistoryDialog,
)
from models import (  # noqa: E402
    AUDIT_MISSING_BG,
    AUDIT_NEW_BG,
    DEFAULT_SPOILAGE_BASE_URL,
    NOT_FOUND_BG,
    ROW_EVEN_BG,
    ROW_ODD_BG,
    build_spoilage_check_link,
    display_title,
    fmt_price,
    needs_lookup_highlight,
    sort_rows,
    spoilage_check_args,
)

APP = QApplication.instance() or QApplication([])
apply_theme(APP)

# Synthetic valid GTIN-12 codes (check digits computed for test data only).
UPC_A = "000000000017"
UPC_B = "000000000024"
UPC_C = "000000000031"
UPC_D = "000000000048"
UPC_E = "000000000055"
UPC_F = "000000000062"
UPC_BAD = "000000000018"  # check digit mismatch


class FakeWorkflowClient:
    """Minimal WorkflowClient double: no network, identity dict injected."""

    def __init__(self, identity=None, signed_in=True, last_error=""):
        self.identity = identity
        self.signed_in = bool(signed_in)
        self.last_error = last_error
        self.logout_calls = 0

    def logout(self):
        self.logout_calls += 1
        self.identity = None
        self.signed_in = False


class FakeWorkflowWindow:
    """Double returned by patched suiteqt.workflow_ui.open_workflow_window."""

    def __init__(self):
        self.visible = True
        self.refreshed = 0
        self.raised = 0
        self.activated = 0
        self.closed = False

    def isVisible(self):  # noqa: N802
        return self.visible

    def refresh_all(self):
        self.refreshed += 1

    def raise_(self):
        self.raised += 1

    def activateWindow(self):  # noqa: N802
        self.activated += 1

    def close(self):
        self.visible = False
        self.closed = True


def wf_identity(role="admin", username=None, display_name=None, permissions=None,
                restricted=False, aisles=None, signed_in=True):
    ident = {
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
    return ident


class FakeCloudSyncError(RuntimeError):
    def __init__(self, message, status=0, data=None):
        super().__init__(message)
        self.status = int(status or 0)
        self.data = data or {}


class FakeCloudConflictError(FakeCloudSyncError):
    def __init__(self, data):
        super().__init__(data.get("message") or "Conflict on another device",
                         409, data)


class FakeCloudConfig:
    def __init__(self, url="", token="", path=None, operator="", device=""):
        self.url = url
        self.token = token
        self.path = path
        self.operator = operator
        self.device = device

    @property
    def configured(self):
        return bool(self.url.strip() and self.token.strip())


class FakeCloud:
    """Injectable cloud_sync double: records operations, never touches network."""

    DEFAULT_CLOUD_URL = "https://cloud.example.invalid"
    CloudSyncError = FakeCloudSyncError
    CloudConflictError = FakeCloudConflictError
    CloudConfig = FakeCloudConfig

    def __init__(self, url="https://cloud.example.invalid", token="tok"):
        self.url = url
        self.token = token
        self.config_paths = []
        self.saved = []
        self.ops = []
        self.raise_on = {}
        self.results = {}
        self.summaries = {}
        self.progress_messages = []
        self.live_calls = []
        self.live_responses = []
        self.live_errors = []
        self.live_handler = None
        self.export_data = {
            "databases": [{"slug": "default", "label": "Default"}],
            "products": [],
            "categories": ["Beverages", "Dairy"],
        }
        self.export_error = None
        self.refresh_calls = []
        self.refresh_error = None
        self.refresh_impl = None
        self.refresh_result = None

    # -- config ------------------------------------------------------------
    def load_cloud_config(self, path=None):
        self.config_paths.append(path)
        return FakeCloudConfig(url=self.url, token=self.token, path=path)

    def save_cloud_config(self, url, token, path=None, operator=None, device=None):
        self.saved.append({"url": url, "token": token, "path": path})
        self.url, self.token = url, token
        return path

    # -- sync modes --------------------------------------------------------
    def _run_op(self, op, registry, cfg, progress):
        self.ops.append({"op": op, "registry": registry, "cfg": cfg})
        if progress:
            progress(f"{op}: syncing…")
            self.progress_messages.append(f"{op}: syncing…")
        if self.raise_on.get(op):
            exc = self.raise_on[op]
            raise exc if isinstance(exc, Exception) else RuntimeError(str(exc))
        result = self.results.get(op, {"op": op, "products_added": 0})
        return result

    def push_local_additions(self, registry, cfg, progress=None):
        return self._run_op("push", registry, cfg, progress)

    def pull_cloud_additions(self, registry, cfg, progress=None):
        return self._run_op("pull", registry, cfg, progress)

    def merge_catalogs(self, registry, cfg, progress=None):
        return self._run_op("merge", registry, cfg, progress)

    def override_cloud_catalog(self, registry, cfg, progress=None):
        return self._run_op("override", registry, cfg, progress)

    def wipe_local_refresh(self, registry, cfg, progress=None):
        return self._run_op("wipe", registry, cfg, progress)

    def summarize_result(self, mode, result):
        if mode in self.summaries:
            return self.summaries[mode]
        return f"{mode.title()} complete: {result.get('products_added', 0)} product(s)."

    # -- live mode ---------------------------------------------------------
    def export_cloud_inventory(self, cfg):
        self.live_calls.append(("export", cfg))
        if self.export_error is not None:
            raise self.export_error
        return self.export_data

    def live_refresh_mirror(self, registry, cfg, export_data=None):
        self.refresh_calls.append({"registry": registry, "cfg": cfg,
                                   "export": export_data})
        if self.refresh_error is not None:
            raise self.refresh_error
        if self.refresh_impl is not None:
            return self.refresh_impl(registry, cfg, export_data)
        if self.refresh_result is not None:
            return self.refresh_result
        data = export_data if export_data is not None else self.export_data
        return self._apply_mirror(registry, data)

    @staticmethod
    def _apply_mirror(registry, export):
        """Pure local mirror fill (no network) used by the fake."""
        registry.base_dir.mkdir(parents=True, exist_ok=True)
        databases = [d for d in (export.get("databases") or []) if d.get("slug")]
        products = [p for p in (export.get("products") or [])
                    if p.get("db_slug") and p.get("upc")]
        by_db = {}
        for p in products:
            by_db.setdefault(str(p["db_slug"]), []).append(p)
        changed = 0
        for d in databases:
            slug = str(d["slug"])
            path = registry.base_dir / f"{slug}.db"
            db = idb.InventoryDB(str(path))
            try:
                changed += db.replace_products(by_db.get(slug, []))
            finally:
                db.close()
        labels = [str(d.get("label") or idb.display_label(str(d["slug"])))
                  for d in databases]
        if labels:
            registry.set_order(labels)
        return {"databases": len(databases), "products": len(products),
                "changed": changed}

    def live_request(self, cfg, method, path, payload=None, timeout=30):
        call = {"cfg": cfg, "method": method, "path": path,
                "payload": dict(payload or {}), "timeout": timeout}
        self.live_calls.append(call)
        if self.live_errors:
            exc = self.live_errors.pop(0)
            if isinstance(exc, Exception):
                raise exc
        if self.live_handler is not None:
            return self.live_handler(cfg, method, path, payload, timeout)
        if self.live_responses:
            nxt = self.live_responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return {}


class QtInventoryCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="inventory-qt-test-")
        self.tmp = Path(self._tmp.name)
        self.dbdir = self.tmp / "databases"
        self._windows: list[InventoryMainWindow] = []

    def tearDown(self):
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

    def make_window(self, **kwargs) -> InventoryMainWindow:
        kwargs.setdefault("databases_dir", self.dbdir)
        kwargs.setdefault("workflow_state_path", self.tmp / "workflow-session.json")
        kwargs.setdefault("cloud_config_path", self.tmp / "cloud-sync.json")
        kwargs.setdefault("workflow_client", FakeWorkflowClient())
        w = InventoryMainWindow(**kwargs)
        self._windows.append(w)
        return w

    def create_aisles(self, *labels: str) -> None:
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        for label in labels:
            db = reg.open(label)
            db.close()

    def seed_rows(self, w: InventoryMainWindow, upc: str = UPC_A,
                  title: str = "Test Product", qty: int = 1, **extra) -> dict:
        return self.seed_found(w, upc, title=title, qty=qty, **extra)

    def wait_until(self, predicate, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            APP.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        APP.processEvents()
        return bool(predicate())

    @staticmethod
    def seed_found(w: InventoryMainWindow, upc: str, title: str = "Test Product",
                   qty: int = 1, history: bool = False, **extra) -> dict:
        info = {
            "title": title, "brand": extra.pop("brand", "Test Brand"),
            "vendor": extra.pop("vendor", "Test Vendor"),
            "category": extra.pop("category", "Beverages"),
            "size": extra.pop("size", "1 L"),
            "srp": extra.pop("srp", 1.0), "cost": extra.pop("cost", 0.5),
            "lookup_status": extra.pop("lookup_status", "found"),
        }
        info.update(extra)
        return w.db.record_scan(upc, info, ["seed"], qty, history=history)

    @staticmethod
    def make_spoilage_db(path: Path) -> None:
        con = sqlite3.connect(str(path))
        con.execute(
            """CREATE TABLE expirations (
                   id INTEGER PRIMARY KEY AUTOINCREMENT, upc TEXT,
                   expiration_date TEXT NOT NULL DEFAULT '2027-01-01',
                   quantity INTEGER, thrown_away INTEGER DEFAULT 0,
                   location TEXT, entry_mode TEXT DEFAULT 'delivery',
                   source_db TEXT DEFAULT '', note TEXT DEFAULT '',
                   client_key TEXT, recorded_at TEXT, updated_at TEXT,
                   rev INTEGER DEFAULT 1, deleted INTEGER DEFAULT 0,
                   created_by TEXT DEFAULT '', updated_by TEXT DEFAULT '',
                   field_updates TEXT DEFAULT '{}')""")
        con.executemany(
            "INSERT INTO expirations (upc, expiration_date, quantity, thrown_away,"
            " location, deleted) VALUES (?, ?, ?, ?, ?, ?)",
            [(UPC_A, "2027-01-10", 8, 2, "shelf", 0),
             (UPC_A, "2027-02-10", 5, 0, "backstock", 0),
             (UPC_A, "2027-03-10", 9, 0, "shelf", 1),
             (UPC_B, "2027-04-10", 3, 0, "", 0)])
        con.commit()
        con.close()


# ── Registry / database operations ───────────────────────────────────
class TestRegistryAndDatabases(QtInventoryCase):
    def test_registry_open_labels_independent_and_stats(self):
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        self.assertEqual(idb.slugify("Canned Goods"), "canned-goods")
        self.assertEqual(idb.display_label("default"), "Default")
        self.assertEqual(idb.display_label("canned-goods"), "Canned goods")
        self.assertEqual(idb.slugify("  Aisle 5 - Dairy!! "), "aisle-5-dairy")
        a = reg.open("Aisle 1")
        a.record_scan(UPC_A, {"title": "Water", "lookup_status": "found"},
                      ["seed"], 2)
        a.close()
        b = reg.open("Aisle 2")
        self.assertIsNone(b.get(UPC_A))
        b.record_scan(UPC_A, {"title": "Water", "lookup_status": "found"}, [], 1)
        b.close()
        self.assertTrue((self.dbdir / "aisle-1.db").is_file())
        self.assertEqual(reg.list_labels(), ["Aisle 1", "Aisle 2"])
        reopened = reg.open("Aisle 1")
        self.assertEqual(reopened.get(UPC_A)["quantity_on_hand"], 2)
        reopened.close()
        totals = dict(reg.total_stats())
        self.assertEqual(totals["Aisle 1"]["products"], 1)
        self.assertEqual(totals["Aisle 2"]["units"], 1)

    def test_registry_legacy_default_and_protection(self):
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        legacy_path = self.dbdir.parent / "inventory.db"
        legacy = idb.InventoryDB(str(legacy_path))
        legacy.record_scan(UPC_A, {"title": "Cereal", "lookup_status": "found"},
                           [], 3)
        legacy.close()
        self.assertTrue(reg.exists("Default"))
        self.assertIn("Default", reg.list_labels())
        db = reg.open(idb.DEFAULT_DATABASE_LABEL)
        self.assertEqual(Path(db.path), legacy_path)
        self.assertEqual(db.get(UPC_A)["quantity_on_hand"], 3)
        db.close()
        ok, message = reg.delete("Default")
        self.assertFalse(ok)
        self.assertIn("protected", message)
        ok, message = reg.rename("Default", "Other")
        self.assertFalse(ok)
        self.assertIn("protected", message)
        ok, message = reg.delete("No Such Aisle")
        self.assertFalse(ok)
        self.assertIn("No database", message)

    def test_registry_order_rename_copy_delete_parity(self):
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        for label in ("Beverages", "Canned Goods", "Chips"):
            db = reg.open(label)
            db.record_scan(UPC_A, {"title": label, "lookup_status": "found"},
                           [], 2)
            db.close()
        self.assertEqual(reg.list_labels(), ["Beverages", "Canned goods", "Chips"])
        reg.set_order(["Chips", "Beverages", "Canned Goods"])
        reg2 = idb.DatabaseRegistry(base_dir=self.dbdir)
        self.assertEqual(reg2.list_labels(), ["Chips", "Beverages", "Canned goods"])
        ok, message = reg.rename("Beverages", "Drinks")
        self.assertTrue(ok, message)
        self.assertTrue((self.dbdir / "drinks.db").is_file())
        self.assertEqual(reg.list_labels(), ["Chips", "Drinks", "Canned goods"])
        db = reg.open("Drinks")
        self.assertEqual(db.get(UPC_A)["quantity_on_hand"], 2)
        db.close()
        # copy -> numbered clone placed after source, edit_history cleared
        db = reg.open("Chips")
        db.record_scan(UPC_A, {"lookup_status": "found"}, [], 1)  # creates history
        db.close()
        ok, message = reg.copy("Chips")
        self.assertTrue(ok, message)
        self.assertIn("Chips 2", reg.list_labels())
        copy_db = reg.open("Chips 2")
        self.assertEqual(copy_db.get(UPC_A)["quantity_on_hand"], 3)
        self.assertEqual(copy_db.recent_edits(10), [])
        copy_db.close()
        self.assertEqual(reg.list_labels().index("Chips 2"),
                         reg.list_labels().index("Chips") + 1)
        # copying a numbered copy continues from the base
        self.assertEqual(reg.copy_target("Chips 2"), "Chips 3")
        ok, message = reg.rename("Chips 2", "Chips")
        self.assertFalse(ok)
        self.assertIn("already exists", message)
        ok, message = reg.delete("Chips 2")
        self.assertTrue(ok, message)
        self.assertNotIn("Chips 2", reg.list_labels())
        self.assertFalse((self.dbdir / "chips-2.db").exists())

    def test_app_switch_new_database_and_combo(self):
        w = self.make_window()
        self.assertEqual(w.label, "Default")
        self.seed_found(w, UPC_A)
        w.refresh_list()
        ok, label = w.create_database("Aisle A")
        self.assertTrue(ok)
        self.assertEqual(label, "Aisle a")
        self.assertEqual(w.label, "Aisle a")
        self.assertEqual(w.header_db_label.text(), "Aisle a")
        self.assertEqual(w.db.stats()["products"], 0)
        self.assertIn("Aisle a", w.registry.list_labels())
        self.assertIn("Aisle a", [w.db_combo.itemText(i)
                                  for i in range(w.db_combo.count())])
        self.assertTrue(w._switch_db("Default"))
        self.assertEqual(w.label, "Default")
        self.assertEqual(w.db.stats()["products"], 1)
        self.assertFalse(w.create_database("   ")[0])
        self.assertFalse(w._switch_db("Default"))  # already current
        self.assertTrue((self.dbdir / "aisle-a.db").is_file())

    def test_database_dropdown_is_sorted_alphabetically(self):
        w = self.make_window()
        for label in ("Zebra", "Alpha", "Middle"):
            ok, _ = w.create_database(label)
            self.assertTrue(ok)
        # Even with a legacy custom saved order, dropdown menus sort A-Z.
        w.registry.set_order(["Middle", "Zebra", "Alpha", "Default"])
        w.refresh_db_choices()
        items = [w.db_combo.itemText(i) for i in range(w.db_combo.count())]
        self.assertEqual(items, ["All databases", "Alpha", "Default", "Middle", "Zebra"])

    def test_edit_databases_dialog_reorder_and_info(self):
        w = self.make_window()
        w.create_database("Alpha")
        w.create_database("Beta")
        self.seed_found(w, UPC_A)
        dlg = w._edit_databases_ui()
        self.assertIsInstance(dlg, EditDatabasesDialog)
        labels = dlg.reload()
        self.assertEqual(labels, w.registry.list_labels())
        self.assertEqual(dlg.list_widget.count(), len(labels))
        # select Beta and move up
        idx = labels.index("Beta")
        dlg.list_widget.setCurrentRow(idx)
        self.assertEqual(dlg.selected_label(), "Beta")
        self.assertTrue(dlg.move_up())
        self.assertEqual(w.registry.list_labels()[idx - 1], "Beta")
        self.assertEqual(dlg.selected_label(), "Beta")
        self.assertTrue(dlg.move_down())
        self.assertEqual(w.registry.list_labels()[idx], "Beta")
        dlg.list_widget.setCurrentRow(w.registry.list_labels().index(w.label))
        dlg.update_info()
        self.assertIn("products", dlg.info_label.text())
        self.assertIn("current", dlg.info_label.text())
        dlg.close()

    def test_edit_databases_dialog_copy_rename_clear_delete(self):
        w = self.make_window()
        w.create_database("Chips")
        w.registry.open("Chips").close()
        db = w.registry.open("Chips")
        db.record_scan(UPC_A, {"title": "Chips", "lookup_status": "found"}, [], 2)
        db.close()
        w._switch_db("Default")
        dlg = w._edit_databases_ui()
        dlg.reload()
        dlg.list_widget.setCurrentRow(
            dlg.reload().index("Chips"))
        ok, _msg = dlg.copy_selected()
        self.assertTrue(ok)
        self.assertIn("Chips 2", w.registry.list_labels())
        copied = w.registry.open("Chips 2")
        self.assertEqual(copied.stats()["products"], 1)
        copied.close()
        # rename copy
        dlg.reload(select="Chips 2")
        ok, msg = dlg.rename_selected("Snacks")
        self.assertTrue(ok, msg)
        self.assertIn("Snacks", w.registry.list_labels())
        self.assertNotIn("Chips 2", w.registry.list_labels())
        self.assertEqual(dlg.selected_label(), "Snacks")
        # Default protected from rename/delete
        dlg.reload(select="Default")
        ok, msg = dlg.rename_selected("Nope")
        self.assertFalse(ok)
        self.assertIn("protected", msg)
        ok, msg = dlg.delete_selected()
        self.assertFalse(ok)
        self.assertIn("protected", msg)
        self.assertTrue(w.registry.exists("Default"))
        # clear entries needs confirmation, keeps database
        dlg.reload(select="Snacks")
        dlg.confirm = lambda title, text: False
        ok, removed = dlg.clear_selected()
        self.assertFalse(ok)
        self.assertEqual(removed, 0)
        self.assertEqual(w.database_stats("Snacks")["products"], 1)
        dlg.confirm = lambda title, text: True
        ok, removed = dlg.clear_selected()
        self.assertTrue(ok)
        self.assertEqual(removed, 1)
        self.assertEqual(w.database_stats("Snacks")["products"], 0)
        self.assertTrue(w.registry.exists("Snacks"))
        # delete refuses when cancelled, removes file when confirmed
        dlg.confirm = lambda title, text: False
        ok, msg = dlg.delete_selected()
        self.assertFalse(ok)
        self.assertTrue(w.registry.exists("Snacks"))
        dlg.confirm = lambda title, text: True
        ok, msg = dlg.delete_selected()
        self.assertTrue(ok, msg)
        self.assertFalse(w.registry.exists("Snacks"))
        self.assertNotIn("Snacks", w.registry.list_labels())
        dlg.close()


# ── Scan / lookup provider ───────────────────────────────────────────
class TestScanningAndLookup(QtInventoryCase):
    def test_scan_new_product_found_via_provider(self):
        calls = []

        def provider(code):
            calls.append(code)
            return ({
                "lookup_status": "found", "title": "Test Water 1 L",
                "brand": "Acme", "vendor": "Acme Inc", "category": "Beverages",
                "size": "1 L", "srp": 0.89, "cost": 0.55,
            }, ["testdb"])

        w = self.make_window(lookup_provider=provider)
        w.scan_entry.setText(UPC_A)
        w._manual_add()
        w._process_lookup_queue_until_idle()
        self.assertEqual(calls, [UPC_A])
        row = w.db.get(UPC_A)
        self.assertEqual(row["title"], "Test Water 1 L")
        self.assertEqual(row["vendor"], "Acme Inc")
        self.assertEqual(row["lookup_status"], "found")
        self.assertEqual(row["lookup_sources"], "testdb")
        self.assertEqual((row["quantity_on_hand"], row["shelf_stock"], row["back_stock"]),
                         (1, 1, 0))
        self.assertAlmostEqual(row["srp"], 0.89)
        self.assertAlmostEqual(row["cost"], 0.55)
        self.assertEqual(w.db.pending_lookups(), [])
        self.assertTrue(row.get("lookup_attempted_at"))
        self.assertIn("Test Water 1 L", w.log_text())
        self.assertIn("via testdb", w.log_text())
        self.assertEqual(w.model.rowCount(), 1)
        self.assertEqual(w.scan_entry.text(), "")
        self.assertIn("1 products", w.stats_label.text())
        self.assertIn("1 identified", w.stats_label.text())
        self.assertIn("1 units on hand", w.stats_label.text())

    def test_scan_existing_found_increments_without_provider(self):
        calls = []

        def provider(code):
            calls.append(code)
            return {"lookup_status": "found", "title": "Should Not Call"}, []

        w = self.make_window(lookup_provider=provider)
        self.seed_found(w, UPC_A, "Known Item", qty=1)
        w.process_scan(UPC_A)
        w.process_scan(UPC_A)
        row = w.db.get(UPC_A)
        self.assertEqual((row["quantity_on_hand"], row["shelf_stock"], row["back_stock"]),
                         (3, 3, 0))
        self.assertEqual(row["title"], "Known Item")
        self.assertEqual(calls, [])
        self.assertIn("already in database", w.log_text())
        self.assertIn("[+1 → qty 2]", w.log_text())

    def test_scan_not_found_offline_default_saves_unknown(self):
        calls = []

        def provider(code):
            calls.append(code)
            return {"lookup_status": "not_found"}, []

        w = self.make_window(lookup_provider=provider)
        with mock.patch("socket.socket", side_effect=AssertionError("network used")):
            w.process_scan(UPC_B)
            w._process_lookup_queue_until_idle()
        self.assertEqual(calls, [UPC_B])
        row = w.db.get(UPC_B)
        self.assertEqual(row["lookup_status"], "not_found")
        self.assertEqual(row["title"], "")
        self.assertEqual(row["quantity_on_hand"], 1)
        self.assertEqual(w.db.pending_lookups(), [])
        log = w.log_text()
        self.assertIn("no online match", log)
        self.assertIn("saved as unknown", log)
        self.assertIn("[qty 1]", log)
        # hidden from the normal view; the Not found toggle isolates it
        w.refresh_list()
        self.assertEqual(w.model.index_of_key(UPC_B), -1)
        self.assertEqual(w.filter_chips["notfound"].text(), "Not found (1)")
        w.filter_chips["notfound"].setChecked(True)
        w.refresh_list()
        idx = w.model.index(w.model.index_of_key(UPC_B), 0)
        bg = w.model.data(idx, Qt.ItemDataRole.BackgroundRole)
        self.assertEqual(bg, QColor(NOT_FOUND_BG))
        # default offline provider produces the same row locally
        w2 = self.make_window(databases_dir=self.tmp / "db2")
        with mock.patch("socket.socket", side_effect=AssertionError("network used")):
            w2.process_scan(UPC_C)
            w2._process_lookup_queue_until_idle()
        self.assertIn("offline lookup stub", w2.log_text())
        self.assertEqual(w2.db.get(UPC_C)["lookup_status"], "not_found")

    def test_scan_non_numeric_invalid_gtin_and_dedupe(self):
        w = self.make_window()
        w.process_scan("not-a-code")
        self.assertIn("Ignored non-numeric", w.log_text())
        self.assertEqual(w.db.stats()["products"], 0)
        w.process_scan(UPC_BAD)
        self.assertIn("GTIN check digit failed", w.log_text())
        self.assertIsNotNone(w.db.get(UPC_BAD))
        # burst handler
        w._on_burst_scan(UPC_C)
        self.assertIsNotNone(w.db.get(UPC_C))
        # rapid duplicate scan is ignored within 0.5s
        w.scan_entry.setText(UPC_D)
        w._manual_add()
        w.scan_entry.setText(UPC_D)
        w._manual_add()
        self.assertEqual(w.db.get(UPC_D)["quantity_on_hand"], 1)
        self.assertEqual(w.db.get(UPC_C)["quantity_on_hand"], 1)

    def test_real_keyboard_bursts_queue_across_databases_fifo(self):
        import time as _time
        calls = []

        def provider(code):
            calls.append(code)
            _time.sleep(0.4)
            return ({"lookup_status": "found", "title": f"Found {code}",
                     "lookup_sources": "burst-probe"}, ["burst-probe"])

        self.create_aisles("Default", "Dairy")
        w = self.make_window(label="Default", lookup_provider=provider,
                             lookup_retry_delay=0)
        w.show()
        APP.processEvents()
        w.table.setFocus()
        APP.processEvents()
        self.assertTrue(w.table.hasFocus())
        # HID-style rapid keystrokes delivered while the table (not a line
        # edit) has focus must queue against the current database.
        QTest.keyClicks(w.table, UPC_A)
        QTest.keyClick(w.table, Qt.Key.Key_Return)
        QTest.keyClicks(w.table, UPC_B)
        QTest.keyClick(w.table, Qt.Key.Key_Return)
        APP.processEvents()
        self.assertEqual(w.db.pending_lookups(), [UPC_A, UPC_B])
        self.assertEqual(sorted(w._pending_jobs.get("default", {})), [UPC_A, UPC_B])
        # Switching aisle mid-queue keeps the first database's jobs and
        # queues the next burst against the newly selected database.
        w._switch_db("Dairy")
        APP.processEvents()
        self.assertEqual(w.label, "Dairy")
        QTest.keyClicks(w.table, UPC_C)
        QTest.keyClick(w.table, Qt.Key.Key_Return)
        APP.processEvents()
        self.assertEqual(w.db.pending_lookups(), [UPC_C])
        self.assertEqual(sorted(w._pending_jobs.keys()), ["dairy", "default"])
        self.assertTrue(w._process_lookup_queue_until_idle(timeout=8.0))
        self.assertEqual(calls, [UPC_A, UPC_B, UPC_C])
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        default_db = reg.open("Default")
        try:
            self.assertEqual(default_db.get(UPC_A)["title"], f"Found {UPC_A}")
            self.assertEqual(default_db.get(UPC_B)["title"], f"Found {UPC_B}")
            self.assertEqual(default_db.pending_lookups(), [])
            self.assertIsNone(default_db.get(UPC_C))
        finally:
            default_db.close()
        self.assertEqual(w.db.get(UPC_C)["title"], f"Found {UPC_C}")
        self.assertEqual(w.db.pending_lookups(), [])
        # Typing into the scan entry and pressing Enter still routes through
        # the manual-add path (not double-recorded by the burst filter).
        w.scan_entry.setFocus()
        APP.processEvents()
        QTest.keyClicks(w.scan_entry, UPC_D)
        QTest.keyClick(w.scan_entry, Qt.Key.Key_Return)
        APP.processEvents()
        self.assertEqual(w.scan_entry.text(), "")
        self.assertTrue(w._process_lookup_queue_until_idle(timeout=8.0))
        self.assertEqual(w.db.get(UPC_D)["title"], f"Found {UPC_D}")
        self.assertEqual(w.db.get(UPC_D)["quantity_on_hand"], 1)

    def test_scan_provider_error_marks_not_found_and_logs_note(self):
        def provider(code):
            raise RuntimeError("provider exploded")

        w = self.make_window(lookup_provider=provider, lookup_retry_delay=0)
        w.process_scan(UPC_E)
        w._process_lookup_queue_until_idle()
        row = w.db.get(UPC_E)
        self.assertEqual(row["lookup_status"], "not_found")
        self.assertEqual(row["quantity_on_hand"], 1)
        self.assertIn("no online match (provider exploded)", w.log_text())
        self.assertEqual(w.db.pending_lookups(), [])


# ── Details / manual add / flags / delete ────────────────────────────
class TestDetailsManualAndDelete(QtInventoryCase):
    def test_details_stock_warning_and_collect_validation(self):
        w = self.make_window()
        self.seed_found(w, UPC_A, "Milk", qty=5, shelf_stock=3, back_stock=2)
        w.db.update_fields(UPC_A, {"shelf_stock": 3, "back_stock": 2,
                                   "quantity_on_hand": 5}, history=False)
        dlg = w.build_details_dialog(UPC_A)
        self.assertIsNotNone(dlg)
        self.assertEqual(dlg.stock_warning_text, "")
        self.assertTrue(dlg.stock_warning_label.isHidden())
        # mismatch warning
        dlg.set_field("quantity_on_hand", "6")
        self.assertIn("Stock needs to be rechecked", dlg.stock_warning_text)
        self.assertIn("shelf stock + back stock (5)", dlg.stock_warning_text)
        self.assertIn("quantity on hand (6)", dlg.stock_warning_text)
        self.assertIn("recount", dlg.stock_warning_text)
        self.assertFalse(dlg.stock_warning_label.isHidden())
        dlg.set_field("quantity_on_hand", "5")
        self.assertEqual(dlg.stock_warning_text, "")
        self.assertTrue(dlg.stock_warning_label.isHidden())
        # negative stock is allowed (exposed for bad movement); non-numeric still warns
        dlg.set_field("shelf_stock", "-1")
        self.assertIn("Stock needs to be rechecked", dlg.stock_warning_text)
        dlg.set_field("shelf_stock", "x")
        self.assertIn("whole numbers", dlg.stock_warning_text)
        dlg.set_field("shelf_stock", "3")
        # field collection validation
        fields, err = dlg._collect_fields()
        self.assertEqual(err, "")
        self.assertEqual(fields["discontinued"], 0)
        self.assertEqual(fields["manually_populated"], 0)
        dlg.set_field("srp", "1,25")
        dlg.set_field("cost", "")
        fields, err = dlg._collect_fields()
        self.assertEqual(err, "")
        self.assertAlmostEqual(fields["srp"], 1.25)
        self.assertIsNone(fields["cost"])
        dlg.set_field("srp", "abc")
        self.assertIn("SRP must be a number", dlg._collect_fields()[1])
        dlg.set_field("srp", "-1")
        self.assertIn("SRP cannot be negative", dlg._collect_fields()[1])
        dlg.set_field("srp", "1.0")
        dlg.set_field("cost", "-2")
        self.assertIn("Cost cannot be negative", dlg._collect_fields()[1])
        dlg.set_field("cost", "0.5")
        # Dialog simplification: legacy long-form fields stay in the schema and
        # exports but are no longer editable in the product dialog.
        self.assertNotIn("allergens", dlg.line_edits)
        self.assertNotIn("ingredients", dlg.text_edits)
        self.assertNotIn("nutriments", dlg.text_edits)
        fields, err = dlg._collect_fields()
        self.assertEqual(err, "")
        for removed in ("allergens", "ingredients", "nutriments"):
            self.assertNotIn(removed, fields)
        # quantity blank is rejected explicitly; negative stock is accepted
        dlg.set_field("quantity_on_hand", "")
        self.assertIn("Quantity on hand must be a whole number", dlg._collect_fields()[1])
        dlg.set_field("quantity_on_hand", "-3")
        self.assertEqual(dlg._collect_fields()[1], "")
        self.assertEqual(dlg._collect_fields()[0]["quantity_on_hand"], -3)
        dlg.set_field("quantity_on_hand", "5")
        # flags + category + text fields
        dlg.discontinued_check.setChecked(True)
        dlg.manually_populated_check.setChecked(True)
        dlg.category_combo.setCurrentText("Milk")
        dlg.set_field("title", "New Milk")
        fields, err = dlg._collect_fields()
        self.assertEqual(err, "")
        self.assertEqual(fields["discontinued"], 1)
        self.assertEqual(fields["manually_populated"], 1)
        self.assertEqual(fields["category"], "Milk")
        self.assertEqual(fields["title"], "New Milk")
        dlg.close()

    def test_details_save_uses_base_fields_and_updates_db(self):
        w = self.make_window()
        self.seed_found(w, UPC_A, "Old Milk", qty=1, srp=0.89, cost=0.55)
        dlg = w.build_details_dialog(UPC_A)
        dlg.set_field("title", "New Milk")
        dlg.set_field("srp", "1.50")
        dlg.set_field("shelf_stock", "2")
        dlg.set_field("back_stock", "1")
        dlg.set_field("quantity_on_hand", "3")
        dlg.category_combo.setCurrentText("Milk")
        dlg.discontinued_check.setChecked(True)
        dlg.manually_populated_check.setChecked(True)
        self.assertTrue(dlg._save())
        self.assertEqual(dlg.status_label.text(), "Saved ✓")
        row = w.db.get(UPC_A)
        self.assertEqual(row["title"], "New Milk")
        self.assertAlmostEqual(row["srp"], 1.5)
        self.assertEqual((row["shelf_stock"], row["back_stock"], row["quantity_on_hand"]),
                         (2, 1, 3))
        self.assertEqual(row["category"], "Milk")
        self.assertEqual((row["discontinued"], row["manually_populated"]), (1, 1))
        edits = w.db.recent_edits(5)
        self.assertTrue(edits)
        self.assertIn("Title Old Milk → New Milk", edits[0]["summary"])
        # changed-only fields + base_fields hold the previous values
        captured = {}

        def on_save(upc, fields, base_fields=None):
            captured["upc"] = upc
            captured["fields"] = dict(fields)
            captured["base"] = dict(base_fields or {})
            ok, row = w._save_product(upc, fields, base_fields=base_fields)
            return ok, row

        dlg2 = ProductDetailsDialog(w, w.db.get(UPC_A), on_save=on_save,
                                    categories=w.category_reg.list_categories())
        dlg2.set_field("brand", "New Brand")
        self.assertTrue(dlg2._save())
        self.assertEqual(captured["upc"], UPC_A)
        self.assertEqual(captured["fields"], {"brand": "New Brand"})
        self.assertEqual(captured["base"], {"brand": "Test Brand"})
        # error path keeps the dialog open and reports inline
        dlg2.set_field("srp", "bad")
        self.assertFalse(dlg2._save())
        self.assertIn("SRP must be a number", dlg2.error_label.text())
        dlg2.set_field("srp", "1.5")  # restore before close (unsaved guard test lives below)
        dlg.close()
        dlg2.close()

    def test_details_highlight_flags_discontinued_title_and_delete_confirm(self):
        w = self.make_window()
        self.seed_found(w, UPC_A, "Mystery Item", qty=1,
                        lookup_status="not_found")
        w.db.update_fields(UPC_A, {"title": ""}, history=False)
        self.seed_found(w, UPC_B, "Known Item", qty=2)
        w.refresh_list()
        idx_b = w.model.index(w.model.index_of_key(UPC_B), 0)
        # Unknown rows are hidden from the normal view and isolated by toggle
        self.assertEqual(w.model.index_of_key(UPC_A), -1)
        self.assertEqual(w.filter_chips["notfound"].text(), "Not found (1)")
        self.assertIn(w.model.data(idx_b, Qt.ItemDataRole.BackgroundRole),
                      (QColor(ROW_EVEN_BG), QColor(ROW_ODD_BG)))
        w.filter_chips["notfound"].setChecked(True)
        idx_a = w.model.index(w.model.index_of_key(UPC_A), 0)
        self.assertEqual(w.model.data(idx_a, Qt.ItemDataRole.BackgroundRole),
                         QColor(NOT_FOUND_BG))
        # flag mismatch highlight assertions
        self.assertEqual(w.model.data(idx_a, Qt.ItemDataRole.DisplayRole), UPC_A)
        title_col = 1
        title_idx = w.model.index(w.model.index_of_key(UPC_A), title_col)
        self.assertEqual(w.model.data(title_idx, Qt.ItemDataRole.DisplayRole),
                         "(unknown)")
        # manual populate hides tint and shows badge in details
        dlg = w.build_details_dialog(UPC_A)
        self.assertIn("Not found online", dlg.badge_label.text())
        dlg.manually_populated_check.setChecked(True)
        dlg.set_field("title", "Manual Item")
        self.assertTrue(dlg._save())
        self.assertIn("Manually populated", dlg.badge_label.text())
        w.filter_chips["notfound"].setChecked(False)
        w.refresh_list()
        idx_a = w.model.index(w.model.index_of_key(UPC_A), 0)
        self.assertNotEqual(w.model.data(idx_a, Qt.ItemDataRole.BackgroundRole),
                            QColor(NOT_FOUND_BG))
        self.assertIn(w.model.data(idx_a, Qt.ItemDataRole.BackgroundRole),
                      (QColor(ROW_EVEN_BG), QColor(ROW_ODD_BG)))
        self.assertTrue(w.db.get(UPC_A)["manually_populated"])
        # unchecking through save path hides it again; view it via the toggle
        ok, _row = w._save_product(UPC_A, {"manually_populated": 0})
        self.assertTrue(ok)
        self.assertEqual(w.model.index_of_key(UPC_A), -1)
        w.filter_chips["notfound"].setChecked(True)
        idx_a = w.model.index(w.model.index_of_key(UPC_A), 0)
        self.assertEqual(w.model.data(idx_a, Qt.ItemDataRole.BackgroundRole),
                         QColor(NOT_FOUND_BG))
        # discontinued keeps the row with a title prefix
        ok, _row = w._save_product(UPC_A, {"discontinued": 1})
        self.assertTrue(ok)
        self.assertIsNotNone(w.db.get(UPC_A))
        idx_a = w.model.index(w.model.index_of_key(UPC_A), 1)
        self.assertIn("DISCONTINUED", w.model.data(idx_a, Qt.ItemDataRole.DisplayRole))
        self.assertEqual(display_title({"title": "X", "discontinued": 1}),
                         "DISCONTINUED · X")
        dlg.close()
        # delete with confirm false leaves row; true removes it
        dlg2 = ProductDetailsDialog(
            w, w.db.get(UPC_A), on_save=w._save_product,
            on_delete=w._delete_product_from_dialog,
            categories=w.category_reg.list_categories())
        dlg2.confirm = lambda title, text: False
        dlg2._delete_clicked()
        self.assertIsNotNone(w.db.get(UPC_A))
        dlg2.confirm = lambda title, text: True
        dlg2._delete_clicked()
        self.assertIsNone(w.db.get(UPC_A))
        dlg2.close()
        # main-window delete respects the confirmation hook too
        w.filter_chips["notfound"].setChecked(False)
        self.seed_found(w, UPC_C, "Third", qty=1)
        w.refresh_list()
        w.select_row(UPC_C)
        w.ask_confirm = lambda title, text: False
        self.assertEqual(w._delete_selected(), 0)
        self.assertIsNotNone(w.db.get(UPC_C))
        w.ask_confirm = lambda title, text: True
        self.assertEqual(w._delete_selected(), 1)
        self.assertIsNone(w.db.get(UPC_C))

    def test_quick_add_requires_database_selection_and_lands_on_chosen_db(self):
        w = self.make_window()
        # Add a second aisle DB so selection can be tested.
        ok, dairy = w.create_database("Dairy")
        self.assertTrue(ok)
        self.assertEqual(w.label, dairy)
        w._switch_db("Default")
        self.assertEqual(w.label, "Default")
        # Dialog requires choosing a database before Add is enabled.
        dlg = QuickAddProductDialog(w, "012000161555", sorted(w.registry.list_labels()))
        self.assertFalse(dlg.add_btn.isEnabled())
        dlg.combo.setCurrentIndex(0)
        self.assertFalse(dlg.add_btn.isEnabled())
        idx = dlg.combo.findText(dairy)
        self.assertGreater(idx, 0)
        dlg.combo.setCurrentIndex(idx)
        self.assertTrue(dlg.add_btn.isEnabled())
        dlg.close()
        # Confirmed quick add switches to chosen DB, adds qty-0 placeholder and queues lookup.
        ok, row = w.quick_add_product_to_label("  012000161555  ", dairy)
        self.assertTrue(ok, row)
        self.assertEqual(w.label, dairy)
        row = w.db.get("012000161555")
        self.assertIsNotNone(row)
        self.assertEqual(int(row["quantity_on_hand"]), 0)
        self.assertEqual(row["lookup_status"], "not_found")
        self.assertIn("012000161555", w._pending_jobs.get(w._current_slug(), {}))
        self.assertIn("quick", w.log_text().lower())

    def test_manual_add_dialog_and_app_duplicate_and_stock_defaults(self):
        w = self.make_window()
        dlg = ManualAddDialog(
            w, categories=w.category_reg.list_categories(),
            on_submit=w.manual_add_product)
        self.assertIn("Enter a UPC", dlg._collect_fields()[1])
        dlg.upc_edit.setText("ABC")
        self.assertIn("must be digits", dlg._collect_fields()[1])
        dlg.upc_edit.setText(UPC_A)
        dlg.line_edits["srp"].setText("bad")
        self.assertIn("SRP must be a number", dlg._collect_fields()[1])
        dlg.line_edits["srp"].setText("2,50")
        dlg.line_edits["cost"].setText("1.10")
        dlg.line_edits["shelf_stock"].setText("x")
        self.assertIn("whole number", dlg._collect_fields()[1])
        dlg.line_edits["shelf_stock"].setText("-1")
        self.assertEqual(dlg._collect_fields()[1], "")
        dlg.line_edits["shelf_stock"].setText("3")
        dlg.line_edits["back_stock"].setText("1")
        dlg.line_edits["quantity_on_hand"].setText("4")
        dlg.line_edits["title"].setText("Hand Added")
        dlg.line_edits["brand"].setText("HB")
        dlg.line_edits["vendor"].setText("HV")
        dlg.line_edits["size"].setText("12 oz")
        dlg.category_combo.setCurrentText("Milk")
        dlg.description_edit.setPlainText("entered by hand")
        dlg.manually_populated_check.setChecked(True)
        self.assertTrue(dlg._submit())
        row = w.db.get(UPC_A)
        self.assertEqual(row["title"], "Hand Added")
        self.assertEqual(row["lookup_status"], "found")
        self.assertAlmostEqual(row["srp"], 2.5)
        self.assertAlmostEqual(row["cost"], 1.1)
        self.assertEqual((row["shelf_stock"], row["back_stock"], row["quantity_on_hand"]),
                         (3, 1, 4))
        self.assertEqual(row["category"], "Milk")
        self.assertEqual(row["description"], "entered by hand")
        self.assertEqual(row["manually_populated"], 1)
        self.assertEqual(row["discontinued"], 0)
        self.assertIn("Added product", w.log_text())
        # duplicate UPC is refused
        ok, msg = w.manual_add_product({"upc": UPC_A, "title": "Dup"})
        self.assertFalse(ok)
        self.assertIn("already in", msg)
        # blank shelf/back derive from quantity
        ok, row2 = w.manual_add_product({
            "upc": UPC_B, "title": "Second Hand", "quantity_on_hand": 2,
            "shelf_stock": None, "back_stock": None, "srp": None, "cost": None})
        self.assertTrue(ok, row2)
        row_b = w.db.get(UPC_B)
        self.assertEqual((row_b["shelf_stock"], row_b["back_stock"],
                          row_b["quantity_on_hand"]), (2, 0, 2))
        dlg.close()

    def test_selection_actions_category_and_discontinued(self):
        w = self.make_window()
        self.seed_found(w, UPC_A, "Alpha", qty=2)
        self.seed_found(w, UPC_B, "Beta", qty=1)
        w.refresh_list()
        self.assertFalse(any(b.isEnabled() for b in w.action_buttons))
        w.select_row(UPC_A)
        self.assertEqual(w.selected_codes(), [UPC_A])
        self.assertTrue(all(b.isEnabled() for b in w.action_buttons))
        self.assertTrue(w.table_cat_combo.isEnabled())
        self.assertFalse(hasattr(w, "discontinued_check"))
        self.assertFalse(hasattr(w, "plus1_btn"))
        self.assertFalse(hasattr(w, "minus1_btn"))
        self.assertEqual(w.table_cat_combo.currentText(), "Beverages")
        self.assertEqual(w._adjust_qty(1), 3)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 3)
        self.assertEqual(w._adjust_qty(-1), 2)
        w.select_row(UPC_A)
        self.assertTrue(w.set_category_for_code(UPC_A, "Milk"))
        self.assertEqual(w.db.get(UPC_A)["category"], "Milk")
        self.assertFalse(w.set_category_for_code(UPC_A, "Not A Preset"))
        self.assertIn("preset list", w.log_text())
        self.assertTrue(w.set_category_for_code(UPC_A, ""))
        self.assertEqual(w.db.get(UPC_A)["category"], "")
        self.assertEqual(w.set_discontinued([UPC_A], 1), 1)
        self.assertEqual(w.db.get(UPC_A)["discontinued"], 1)
        # multi-select adjust
        w._select_codes([UPC_A, UPC_B], prefer=UPC_A)
        self.assertEqual(sorted(w.selected_codes()), sorted([UPC_A, UPC_B]))
        self.assertEqual(w._adjust_qty(1), 2)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 3)
        self.assertEqual(w.db.get(UPC_B)["quantity_on_hand"], 2)
        self.assertEqual(w.table_cat_combo.currentText(), "")  # multi -> no single cat


# ── Search / sort / table columns / audit catalog ────────────────────
class TestTableSearchSortAuditCatalog(QtInventoryCase):
    def test_table_columns_search_filter_and_sort(self):
        w = self.make_window()
        self.seed_found(w, UPC_B, "Zebra Chips", qty=2, srp=3.0, cost=1.5,
                        category="Chips & Crisps")
        self.seed_found(w, UPC_A, "apple juice", qty=10, srp=2.0, cost=1.0,
                        category="Beverages")
        self.seed_found(w, UPC_C, "Milk", qty=1, srp=4.0, cost=2.0,
                        category="Milk")
        w.refresh_list()
        headings = [w.model.headerData(i, Qt.Orientation.Horizontal)
                    for i in range(w.model.columnCount())]
        self.assertEqual(headings, ["UPC/EAN", "Product", "Brand", "Category",
                                    "Size", "SRP", "Cost", "Qty", "Status",
                                    "Database"])
        self.assertEqual(w.model.rowCount(), 3)
        self.assertEqual(w.model.data(w.model.index(w.model.index_of_key(UPC_A), 0),
                                      Qt.ItemDataRole.DisplayRole), UPC_A)
        self.assertEqual(w.model.data(w.model.index(w.model.index_of_key(UPC_A), 9),
                                      Qt.ItemDataRole.DisplayRole), "Default")
        # fmt_price column
        row_b_idx = w.model.index_of_key(UPC_B)
        self.assertEqual(w.model.data(w.model.index(row_b_idx, 5),
                                      Qt.ItemDataRole.DisplayRole), "3.00")
        # title sort ascending / descending (case-insensitive)
        w._sort_by("title")
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_A, UPC_C, UPC_B])
        w._sort_by("title")
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_B, UPC_C, UPC_A])
        self.assertEqual([c.label for c in w.columns if c.key == "title"][0], "Product")
        title_idx = [i for i, c in enumerate(w.columns) if c.key == "title"][0]
        header = w.table.horizontalHeader()
        self.assertEqual(header.sortIndicatorSection(), title_idx)
        self.assertEqual(header.sortIndicatorOrder(), Qt.SortOrder.DescendingOrder)
        # numeric qty sort
        w._sort_by("qty")
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_C, UPC_B, UPC_A])
        # numeric srp sort
        w._sort_by("srp")
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_A, UPC_B, UPC_C])
        # search filter (signal-triggered refresh)
        w.search_entry.setText("milk")
        self.assertEqual(w.model.rowCount(), 1)
        self.assertEqual(w.model.rows[0]["upc"], UPC_C)
        w.search_entry.setText("000000000024")
        self.assertEqual(w.model.rowCount(), 1)
        self.assertEqual(w.model.rows[0]["upc"], UPC_B)
        w.search_entry.setText("")
        self.assertEqual(w.model.rowCount(), 3)
        self.assertIn("3 products", w.stats_label.text())
        # direct helpers parity
        self.assertEqual(fmt_price(None), "")
        self.assertEqual(fmt_price("2.5"), "2.50")
        rows = [{"upc": "b", "title": "B", "quantity_on_hand": 10},
                {"upc": "a", "title": "a", "quantity_on_hand": 2}]
        self.assertEqual([r["upc"] for r in sort_rows(rows, "qty")], ["a", "b"])
        self.assertEqual([r["upc"] for r in sort_rows(rows, "unknown")], ["b", "a"])
        self.assertTrue(needs_lookup_highlight({"lookup_status": "not_found"}))
        self.assertFalse(needs_lookup_highlight({"lookup_status": "found"}))
        self.assertFalse(needs_lookup_highlight(
            {"lookup_status": "not_found", "manually_populated": 1}))
        self.assertTrue(needs_lookup_highlight(
            {"lookup_status": "", "manually_populated": "0"}))

    def test_audit_lost_tags_and_product_catalog_modes_marks_highlights_anomalies_reset(self):
        calls = []

        def provider(code):
            calls.append(code)
            return {"lookup_status": "found", "title": "Gamma New Item",
                    "brand": "GB"}, ["audit"]

        w = self.make_window(lookup_provider=provider)
        self.seed_found(w, UPC_A, "Alpha", qty=3)
        self.seed_found(w, UPC_B, "Beta", qty=2)
        w.refresh_list()

        # Audit lost tags: known items are marked seen; unknown UPCs skipped.
        w.toggle_audit_lost_mode()
        self.assertTrue(w.audit_lost_mode)
        self.assertFalse(w.audit_product_mode)
        self.assertTrue(w.audit_lost_btn.isChecked())
        self.assertFalse(w.audit_product_btn.isChecked())
        self.assertIn("Audit lost tags", w.windowTitle())
        w.process_scan(UPC_A)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 3)
        marks = w._audit_marks_for()
        self.assertIn(UPC_A, marks["scanned"])
        self.assertNotIn(UPC_A, marks["new"])
        self.assertIn("audit lost tags marked as seen", w.log_text())
        w.clear_log()
        w.process_scan(UPC_C)
        self.assertIsNone(w.db.get(UPC_C))
        self.assertEqual(calls, [])
        self.assertIn("audit lost tags skipped", w.log_text())
        new_rows, missing_rows = w._audit_rows()
        self.assertEqual(new_rows, [])
        self.assertEqual([r["upc"] for r in missing_rows], [UPC_B])
        w.refresh_list()
        idx_b = w.model.index(w.model.index_of_key(UPC_B), 0)
        idx_a = w.model.index(w.model.index_of_key(UPC_A), 0)
        self.assertEqual(w.model.data(idx_b, Qt.ItemDataRole.BackgroundRole),
                         QColor(AUDIT_MISSING_BG))
        self.assertNotIn(w.model.data(idx_a, Qt.ItemDataRole.BackgroundRole),
                         (QColor(AUDIT_NEW_BG), QColor(AUDIT_MISSING_BG)))
        dlg = w.show_audit_anomalies()
        self.assertIsInstance(dlg, AuditAnomaliesDialog)
        self.assertIn("Missing tags (1)", dlg.missing_heading.text())
        self.assertIn("New items (0)", dlg.new_heading.text())
        self.assertEqual(dlg.missing_model.rowCount(), 1)
        self.assertEqual(dlg.new_model.rowCount(), 0)
        dlg.close()

        # Audit product catalog: existing ignored; new UPC added and marked.
        w.toggle_audit_product_mode()
        self.assertTrue(w.audit_product_mode)
        self.assertFalse(w.audit_lost_mode)
        self.assertTrue(w.audit_product_btn.isChecked())
        self.assertFalse(w.audit_lost_btn.isChecked())
        self.assertIn("Audit product catalog", w.windowTitle())
        marks = w._audit_marks_for()
        before_scanned = set(marks["scanned"])
        w.clear_log()
        w.process_scan(UPC_A)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 3)
        self.assertIn("audit product catalog ignored", w.log_text())
        self.assertEqual(marks["scanned"], before_scanned)
        self.assertNotIn(UPC_A, marks["new"])
        w.process_scan(UPC_C)
        w._process_lookup_queue_until_idle()
        self.assertEqual(calls, [UPC_C])
        row_c = w.db.get(UPC_C)
        self.assertEqual(row_c["title"], "Gamma New Item")
        self.assertEqual(row_c["quantity_on_hand"], 1)
        self.assertIn("audit product catalog — new UPC added", w.log_text())
        self.assertIn(UPC_C, marks["new"])
        self.assertNotIn(UPC_C, marks["scanned"])
        new_rows, missing_rows = w._audit_rows()
        self.assertEqual([r["upc"] for r in new_rows], [UPC_C])
        self.assertEqual([r["upc"] for r in missing_rows], [UPC_B])
        w.refresh_list()
        idx_c = w.model.index(w.model.index_of_key(UPC_C), 0)
        idx_b = w.model.index(w.model.index_of_key(UPC_B), 0)
        self.assertEqual(w.model.data(idx_c, Qt.ItemDataRole.BackgroundRole),
                         QColor(AUDIT_NEW_BG))
        self.assertNotIn(w.model.data(idx_b, Qt.ItemDataRole.BackgroundRole),
                         (QColor(AUDIT_NEW_BG), QColor(AUDIT_MISSING_BG)))
        dlg = w.show_audit_anomalies()
        self.assertIn("Missing tags (1)", dlg.missing_heading.text())
        self.assertIn("New items (1)", dlg.new_heading.text())
        self.assertEqual(dlg.missing_model.rowCount(), 1)
        self.assertEqual(dlg.new_model.rowCount(), 1)
        self.assertEqual({r["kind"] for r in dlg.rows}, {"New", "Missing"})
        self.assertTrue(dlg.reset_btn.isEnabled())
        dlg.reset_marks()
        self.assertEqual(w._audit_marks_for(), {"scanned": set(), "new": set()})
        self.assertIn("Audit marks cleared", w.log_text())
        self.assertEqual(w._audit_rows(), ([], []))
        idx_c = w.model.index(w.model.index_of_key(UPC_C), 0)
        self.assertNotEqual(w.model.data(idx_c, Qt.ItemDataRole.BackgroundRole),
                            QColor(AUDIT_NEW_BG))
        w2 = self.make_window(databases_dir=self.tmp / "db-anom")
        dlg2 = w2.show_audit_anomalies()
        self.assertFalse(dlg2.reset_btn.isEnabled())
        self.assertEqual(dlg2.rows, [])
        w.toggle_audit_product_mode()
        self.assertFalse(w.audit_product_mode)
        self.assertFalse(w.audit_product_btn.isChecked())
        w.process_scan(UPC_A)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 4)


# ── Audit inventory / spoilage ────────────────────────────────────────
class TestAuditInventory(QtInventoryCase):
    def _seed_milk(self, w):
        row = self.seed_found(w, UPC_A, "Milk", qty=5, brand="Dairy Co",
                              size="1 gal")
        w.db.update_fields(UPC_A, {"shelf_stock": 3, "back_stock": 2,
                                   "quantity_on_hand": 5}, history=False)
        return w.db.get(UPC_A)

    def test_audit_inventory_conflict_stages_and_deeplink(self):
        w = self.make_window()
        row = self._seed_milk(w)
        spoilage = {"ok": True, "available": True, "shelf": 4, "backstock": 2,
                    "total": 6, "lots": 2}
        dlg = InventoryAuditDialog(w, UPC_A, row, spoilage=spoilage)
        self.assertEqual(dlg.stage, "entry")
        self.assertIn("5 units total", dlg.current_label.text())
        self.assertIn("Spoilage Tracker dated stock: 6 units total",
                      dlg.spoilage_label.text())
        # invalid entry keeps entry stage with error
        dlg.qty_edit.setText("abc")
        self.assertFalse(dlg._review("enter"))
        self.assertIn("whole number", dlg.error_label.text())
        self.assertEqual(dlg.stage, "entry")
        dlg.qty_edit.setText("7")
        self.assertTrue(dlg._review("enter"))
        self.assertEqual(dlg.stage, "confirm")
        # nothing saved just by reviewing the count
        row_db = w.db.get(UPC_A)
        self.assertEqual((row_db["shelf_stock"], row_db["back_stock"],
                          row_db["quantity_on_hand"]), (3, 2, 5))
        summary = dlg.confirm_summary_label.text()
        self.assertIn("5 → 7 units total", summary)
        self.assertIn("Shelf 3 → 5 · Backstock 2 → 2", summary)
        self.assertIn("Spoilage Tracker dated stock: 6 units total", summary)
        warning = dlg.confirm_warning_label.text()
        self.assertIn("Count conflict", warning)
        self.assertIn("+1 units", warning)
        self.assertIn("Spoilage Tracker stock", warning)
        self.assertFalse(dlg.confirm_warning_label.isHidden())
        # back returns to entry without saving, then review again
        dlg._back_to_entry()
        self.assertEqual(dlg.stage, "entry")
        self.assertTrue(dlg._review("enter"))
        captured = []

        def callback(link, info):
            captured.append((link, info))
            return True, "opened"

        w.open_link_callback = callback
        dlg._confirm_override()
        row_db = w.db.get(UPC_A)
        self.assertEqual((row_db["shelf_stock"], row_db["back_stock"],
                          row_db["quantity_on_hand"]), (5, 2, 7))
        self.assertEqual(dlg.stage, "spoilage")
        prompt = dlg.spoilage_prompt_label.text()
        self.assertIn("overridden to 7 units", prompt)
        self.assertIn("Shelf 5 · Backstock 2", prompt)
        self.assertIn("6 dated units", prompt)
        self.assertIn("Run a Spoilage check", prompt)
        dlg._open_spoilage_check()
        self.assertTrue(dlg._closed)
        self.assertEqual(len(captured), 1)
        link, info = captured[0]
        self.assertTrue(link.startswith(DEFAULT_SPOILAGE_BASE_URL + "/spoilage/?"))
        self.assertIn("inventory_check=" + UPC_A, link)
        self.assertIn("shelf=5", link)
        self.assertIn("backstock=2", link)
        self.assertIn("total=7", link)
        self.assertEqual(info["args"], spoilage_check_args(UPC_A, 5, 2, 7))
        self.assertEqual(info["args"], ["--inventory-check", UPC_A, "--shelf", "5",
                                        "--backstock", "2", "--total", "7"])
        self.assertIn("opened Spoilage Tracker inventory check", w.log_text())
        self.assertIn("audit inventory override — stock 5 → 7 (confirmed)",
                      w.log_text())

    def test_audit_inventory_matching_unavailable_next_scan_cancel(self):
        w = self.make_window()
        self._seed_milk(w)
        matching = {"ok": True, "available": True, "shelf": 5, "backstock": 2,
                    "total": 7, "lots": 2}
        dlg = InventoryAuditDialog(w, UPC_A, w.db.get(UPC_A), spoilage=matching)
        dlg.qty_edit.setText("7")
        self.assertTrue(dlg._review("enter"))
        self.assertEqual(dlg.confirm_warning_label.text(), "")
        self.assertTrue(dlg.confirm_warning_label.isHidden())
        dlg._confirm_override()
        row_db = w.db.get(UPC_A)
        self.assertEqual((row_db["shelf_stock"], row_db["back_stock"],
                          row_db["quantity_on_hand"]), (5, 2, 7))
        self.assertTrue(dlg._closed)
        self.assertEqual(dlg.stage, "confirm")  # no spoilage prompt shown
        # cancel discards unconfirmed count
        dlg2 = InventoryAuditDialog(w, UPC_A, w.db.get(UPC_A),
                                    spoilage=matching)
        dlg2.qty_edit.setText("9")
        self.assertTrue(dlg2._review("enter"))
        dlg2._cancel_dialog()
        self.assertTrue(dlg2._closed)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 7)
        # unavailable spoilage warns; scan-reason queues next UPC after closing
        unavailable = {"ok": False, "available": False,
                       "error": "no spoilage database", "shelf": 0,
                       "backstock": 0, "total": 0, "lots": 0}
        next_seen = []
        w._handle_code = lambda code: next_seen.append(code)
        dlg3 = InventoryAuditDialog(w, UPC_A, w.db.get(UPC_A),
                                    spoilage=unavailable)
        dlg3.qty_edit.setText("8")
        self.assertTrue(dlg3._review("scan", next_code=UPC_B))
        self.assertEqual(dlg3.stage, "confirm")
        self.assertIn("could not be checked", dlg3.confirm_warning_label.text())
        self.assertIn("no spoilage database", dlg3.confirm_warning_label.text())
        dlg3._confirm_override()
        self.assertEqual(dlg3.stage, "spoilage")
        self.assertIn("could not be checked",
                      dlg3.spoilage_prompt_label.text())
        dlg3._close_spoilage_prompt()
        self.assertEqual(next_seen, [UPC_B])
        self.assertTrue(dlg3._closed)
        # scan-reason with invalid units closes without saving and queues next
        next_seen.clear()
        dlg4 = InventoryAuditDialog(w, UPC_A, w.db.get(UPC_A),
                                    spoilage=unavailable)
        dlg4.qty_edit.setText("xx")
        self.assertFalse(dlg4._review("scan", next_code=UPC_C))
        self.assertTrue(dlg4._closed)
        self.assertEqual(next_seen, [UPC_C])
        self.assertIn("no valid units entered", w.log_text())

    def test_audit_inventory_override_updates_spoilage_store(self):
        store = self.tmp / "spoilage.db"
        self.make_spoilage_db(store)
        w = self.make_window(spoilage_db_path=str(store))
        row = self._seed_milk(w)
        dlg = InventoryAuditDialog(w, UPC_A, row,
                                   spoilage=w._spoilage_stock_for(UPC_A))
        dlg.qty_edit.setText("7")
        self.assertTrue(dlg._review("enter"))
        before = spoilage_bridge.spoilage_stock_for(UPC_A, store)
        self.assertEqual((before["shelf"], before["backstock"], before["total"]),
                         (6, 5, 11))
        dlg._confirm_override()
        self.assertTrue(dlg._closed)
        self.assertEqual(dlg.stage, "confirm")
        row_db = w.db.get(UPC_A)
        self.assertEqual((row_db["shelf_stock"], row_db["back_stock"],
                          row_db["quantity_on_hand"]), (5, 2, 7))
        after = spoilage_bridge.spoilage_stock_for(UPC_A, store)
        self.assertEqual((after["shelf"], after["backstock"], after["total"]),
                         (5, 2, 7))
        self.assertIn("Spoilage Tracker stock synced", w.log_text())
        con = sqlite3.connect(str(store))
        dates = [r[0] for r in con.execute(
            "SELECT DISTINCT expiration_date FROM expirations "
            "WHERE upc = ? AND deleted = 0 ORDER BY expiration_date", (UPC_A,))]
        con.close()
        self.assertEqual(dates, ["2027-01-10", "2027-02-10"])

    def test_audit_inventory_mode_process_scan_popup(self):
        w = self.make_window()
        self._seed_milk(w)
        w.toggle_inventory_audit_mode()
        self.assertTrue(w.inventory_audit_mode)
        self.assertTrue(w.inventory_audit_btn.isChecked())
        self.assertIn("Audit inventory", w.windowTitle())
        # unknown item is skipped
        w.process_scan(UPC_B)
        self.assertIn("audit inventory skipped", w.log_text())
        self.assertIsNone(w.db.get(UPC_B))
        self.assertIsNone(w._inventory_audit_popup)
        # existing item opens the override popup (non-blocking show)
        w.process_scan(UPC_A)
        popup = w._inventory_audit_popup
        self.assertIsInstance(popup, InventoryAuditDialog)
        self.assertEqual(popup.stage, "entry")
        self.assertEqual(popup.qty_edit.text(), "5")
        self.assertFalse(popup.spoilage["ok"])
        # scanning another existing item closes the old unconfirmed popup
        old = popup
        w.process_scan(UPC_A)
        self.assertTrue(old._closed)
        self.assertIsNotNone(w._inventory_audit_popup)
        self.assertIsNot(w._inventory_audit_popup, old)
        # switching to Audit lost tags turns inventory mode off and closes popup
        w.toggle_audit_lost_mode()
        self.assertTrue(w.audit_lost_mode)
        self.assertFalse(w.inventory_audit_mode)
        self.assertIsNone(w._inventory_audit_popup)
        self.assertIn("Audit lost tags mode ON", w.log_text())
        w.toggle_audit_lost_mode()
        w.toggle_inventory_audit_mode()
        self.assertTrue(w.inventory_audit_mode)
        self.assertIn("Audit inventory mode ON", w.log_text())
        w.toggle_inventory_audit_mode()
        self.assertIn("Audit inventory mode OFF", w.log_text())
        self.assertFalse(w.inventory_audit_btn.isChecked())

    def test_spoilage_stock_read_deeplink_and_callbacks(self):
        store = self.tmp / "spoilage.db"
        self.make_spoilage_db(store)
        w = self.make_window(spoilage_db_path=str(store))
        res = w._spoilage_stock_for(UPC_A)
        self.assertTrue(res["ok"])
        self.assertTrue(res["available"])
        self.assertEqual((res["shelf"], res["backstock"], res["total"], res["lots"]),
                         (6, 5, 11, 2))
        legacy = w._spoilage_stock_for(UPC_B)
        self.assertEqual((legacy["shelf"], legacy["backstock"], legacy["total"]),
                         (0, 3, 3))
        zero = w._spoilage_stock_for(UPC_C)
        self.assertTrue(zero["ok"])
        self.assertEqual(zero["total"], 0)
        # missing configured store path reports not found
        w_bad = self.make_window(
            databases_dir=self.tmp / "db-bad",
            spoilage_db_path=str(self.tmp / "missing.db"))
        missing = w_bad._spoilage_stock_for(UPC_A)
        self.assertFalse(missing["ok"])
        self.assertFalse(missing["available"])
        self.assertIn("not found", missing["error"])
        # default (not configured) is unavailable, never points at a real store
        w_none = self.make_window(databases_dir=self.tmp / "db-none")
        none_res = w_none._spoilage_stock_for(UPC_A)
        self.assertFalse(none_res["ok"])
        self.assertIn("not configured", none_res["error"])
        # deep-link + args builders
        link = build_spoilage_check_link("https://example.invalid/", UPC_A, 5, 2, 7)
        self.assertEqual(
            link,
            "https://example.invalid/spoilage/?inventory_check=000000000017"
            "&shelf=5&backstock=2&total=7")
        default_link = build_spoilage_check_link(None, UPC_A, 5, 2, 7)
        self.assertTrue(default_link.startswith(
            DEFAULT_SPOILAGE_BASE_URL + "/spoilage/?"))
        self.assertEqual(spoilage_check_args(UPC_A, 5, 2, 7),
                         ["--inventory-check", UPC_A, "--shelf", "5",
                          "--backstock", "2", "--total", "7"])
        # app callback receives link + info; errors propagate as (False, msg)
        captured = []

        def cb(link, info):
            captured.append((link, info))
            return True, "opened"

        w.open_link_callback = cb
        ok, msg = w.open_spoilage_check(UPC_A, 5, 2, 7)
        self.assertTrue(ok, msg)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][0], default_link)
        self.assertEqual(captured[0][1]["args"], spoilage_check_args(UPC_A, 5, 2, 7))
        w.open_link_callback = lambda link, info: (_ for _ in ()).throw(
            RuntimeError("boom"))
        ok, msg = w.open_spoilage_check(UPC_A, 0, 0, 0)
        self.assertFalse(ok)
        self.assertIn("boom", msg)
        self.assertIn("could not open Spoilage Tracker check", w.log_text())
        w.open_link_callback = lambda link, info: (False, "missing app")
        ok, msg = w.open_spoilage_check(UPC_A, 0, 0, 0)
        self.assertFalse(ok)
        self.assertIn("missing app", msg)
        # default (no callback) logs the link and launches nothing
        w.open_link_callback = None
        ok, msg = w.open_spoilage_check(UPC_A, 5, 2, 7)
        self.assertTrue(ok)
        self.assertIn("opened Spoilage check", msg)
        self.assertEqual(w._last_spoilage_link["link"], default_link)


# ── Undo / export / data quality / stubs / parity ────────────────────
class TestUndoExportDataQualityStubs(QtInventoryCase):
    def test_undo_history_dialog_selective_undo_and_parity(self):
        w = self.make_window()
        w.db.history_user = "tester"
        w.db.history_actor_name = "Tester"
        w.db.record_scan(UPC_A, {"title": "Milk", "lookup_status": "found"}, [], 1)
        w.db.update_fields(UPC_A, {"title": "Whole Milk"})
        w.db.update_fields(UPC_A, {"discontinued": 1})
        w.db.set_quantity(UPC_A, 4)
        w.db.delete(UPC_A)
        edits = w.db.recent_edits(10)
        self.assertEqual([e["action"] for e in edits],
                         ["delete", "quantity", "edit", "edit", "scan"])
        callbacks = []
        dlg = UndoHistoryDialog(w, w.db,
                                on_undone=lambda ok, msg: callbacks.append((ok, msg)))
        self.assertEqual(dlg.table.rowCount(), 5)
        self.assertFalse(dlg.undo_btn.isEnabled())
        # undo the deletion -> restores the full snapshot
        delete_id = edits[0]["id"]
        dlg.select_ids([delete_id])
        self.assertEqual(dlg.selected_ids(), [delete_id])
        self.assertTrue(dlg.undo_btn.isEnabled())
        ok, msg = dlg.undo_selected()
        self.assertTrue(ok, msg)
        row = w.db.get(UPC_A)
        self.assertIsNotNone(row)
        self.assertEqual((row["title"], row["quantity_on_hand"],
                          row["discontinued"]), ("Whole Milk", 4, 1))
        self.assertIn("Undid:", msg)
        self.assertEqual(len(callbacks), 1)
        self.assertTrue(callbacks[0][0])
        # parity: reopen with upstream InventoryDB and compare fields
        up = idb.InventoryDB(w.db_path)
        try:
            up_row = up.get(UPC_A)
            for key in ("title", "brand", "category", "srp", "cost",
                        "shelf_stock", "back_stock", "quantity_on_hand",
                        "lookup_status", "discontinued", "manually_populated"):
                self.assertEqual(up_row[key], row[key], key)
        finally:
            up.close()
        # undo title edit (newer unrelated edits remain but touch other fields)
        title_entry = next(e for e in dlg.entries
                           if e["action"] == "edit"
                           and "Title Milk → Whole Milk" in e["summary"])
        dlg.select_ids([title_entry["id"]])
        ok, _msg = dlg.undo_selected()
        self.assertTrue(ok)
        self.assertEqual(w.db.get(UPC_A)["title"], "Milk")
        # undo quantity edit
        qty_entry = next(e for e in dlg.entries if e["action"] == "quantity")
        dlg.select_ids([qty_entry["id"]])
        ok, _msg = dlg.undo_selected()
        self.assertTrue(ok)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 1)
        # undo discontinued edit
        disc_entry = next(e for e in dlg.entries
                          if e["action"] == "edit" and "Discontinued" in e["summary"])
        dlg.select_ids([disc_entry["id"]])
        ok, _msg = dlg.undo_selected()
        self.assertTrue(ok)
        self.assertEqual(w.db.get(UPC_A)["discontinued"], 0)
        # undo original scan removes the added product
        scan_entry = next(e for e in dlg.entries if e["action"] == "scan")
        dlg.select_ids([scan_entry["id"]])
        ok, _msg = dlg.undo_selected()
        self.assertTrue(ok)
        self.assertIsNone(w.db.get(UPC_A))
        self.assertEqual(dlg.entries, [])
        self.assertEqual(dlg.table.rowCount(), 0)
        self.assertIn("Undid:", dlg.status_label.text())
        dlg.close()
        # callback fires, conflict stops and reports
        w.db.record_scan(UPC_B, {"title": "Milk", "lookup_status": "found"}, [], 1)
        w.db.record_scan(UPC_B, {"title": "Milk", "lookup_status": "found"}, [], 1)
        w.db.record_scan(UPC_B, {"title": "Milk", "lookup_status": "found"}, [], 1)
        recent = w.db.recent_edits(4)
        older, newer = recent[1], recent[0]
        dlg2 = UndoHistoryDialog(w, w.db,
                                 on_undone=lambda ok, msg: callbacks.append((ok, msg)))
        dlg2.select_ids([older["id"]])
        ok, msg = dlg2.undo_selected()
        self.assertFalse(ok)
        self.assertIn("changed later", msg)
        dlg2.select_ids([newer["id"]])
        ok, msg = dlg2.undo_selected()
        self.assertTrue(ok)
        dlg2.select_ids([older["id"]])
        ok, msg = dlg2.undo_selected()
        self.assertTrue(ok)
        self.assertEqual(w.db.get(UPC_B)["quantity_on_hand"], 1)
        self.assertTrue(callbacks)
        dlg2.close()

    def test_export_csv_json_and_logging(self):
        w = self.make_window()
        self.seed_found(w, UPC_A, "=SUM(A1)", qty=2, srp=1.5, cost=0.75)
        self.seed_found(w, UPC_B, "Plain Item", qty=1)
        csv_path = self.tmp / "out.csv"
        count = w.export_to(csv_path, "csv")
        self.assertEqual(count, 2)
        with open(csv_path, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            self.assertEqual(reader.fieldnames, list(idb.ALL_FIELDS))
            rows = list(reader)
        self.assertEqual(len(rows), 2)
        by_upc = {r["upc"]: r for r in rows}
        self.assertEqual(by_upc[UPC_A]["title"], "'=SUM(A1)")  # formula neutralized
        self.assertEqual(by_upc[UPC_B]["title"], "Plain Item")
        self.assertEqual(by_upc[UPC_A]["quantity_on_hand"], "2")
        json_path = self.tmp / "out.json"
        count = w.export_to(json_path, "json")
        self.assertEqual(count, 2)
        data = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(len(data), 2)
        self.assertEqual({r["upc"] for r in data}, {UPC_A, UPC_B})
        self.assertEqual(next(r for r in data if r["upc"] == UPC_A)["title"],
                         "=SUM(A1)")  # JSON keeps the raw value
        self.assertIn("Exported 2 products", w.log_text())
        with self.assertRaises(ValueError):
            w.export_to(self.tmp / "x.txt", "xml")
        # empty database
        w.create_database("Empty Aisle")
        self.assertEqual(w.export_to(self.tmp / "empty.csv", "csv"), 0)
        self.assertIn("Nothing to export", w.log_text())

    def test_data_quality_report_dialog_and_cross_aisle_fill(self):
        w = self.make_window()
        self.seed_found(w, UPC_A, "Milk", qty=2, category="Milk",
                        vendor="", cost=None)
        w.db.update_fields(UPC_A, {"vendor": "", "cost": None}, history=False)
        self.seed_found(w, UPC_BAD, "Bad Code", qty=1)
        # second aisle has the same UPC with the empty fields filled
        dairy = w.registry.open("Dairy")
        try:
            dairy.record_scan(UPC_A, {
                "title": "Milk", "brand": "Test Brand", "vendor": "Dairy Co",
                "category": "Milk", "size": "1 L", "srp": 1.0, "cost": 1.25,
                "lookup_status": "found"}, ["seed"], 3)
        finally:
            dairy.close()
        w.refresh_list()
        report = w.data_quality_report()
        s = report["summary"]
        self.assertEqual(s["products"], 3)
        self.assertEqual(s["databases"], 2)
        self.assertEqual(s["duplicate_groups"], 1)
        self.assertGreaterEqual(s["missing"]["vendor"], 1)
        self.assertGreaterEqual(s["missing"]["cost"], 1)
        self.assertEqual(s["invalid_gtins"], 1)
        dup = report["duplicates"][0]
        self.assertEqual(dup["upc"], UPC_A)
        self.assertEqual(sorted(dup["databases"]), ["Dairy", "Default"])
        dlg = DataQualityDialog(w, w)
        self.assertEqual(len(dlg.issue_rows), len(dlg.model.rows))
        kinds = {r["kind"] for r in dlg.issue_rows}
        self.assertIn("Duplicate", kinds)
        self.assertIn("Missing vendor", kinds)
        self.assertIn("Missing cost", kinds)
        self.assertIn("Invalid GTIN", kinds)
        self.assertIn("duplicate", dlg.summary_label.text().lower())
        self.assertIn("invalid GTIN", dlg.summary_label.text())
        # cross-aisle proposals fill only empty fields and never overwrite
        proposals = w.data_quality_cross_aisle_proposals()
        self.assertTrue(proposals)
        prop = next(p for p in proposals
                    if p["db_slug"] == "default" and p["upc"] == UPC_A)
        self.assertIn("vendor", prop["fields"])
        self.assertIn("cost", prop["fields"])
        self.assertNotIn("title", prop["fields"])
        result = dlg.apply_cross_aisle()
        self.assertGreaterEqual(result["applied_rows"], 1)
        self.assertEqual(result["errors"], [])
        row = w.db.get(UPC_A)
        self.assertEqual(row["vendor"], "Dairy Co")
        self.assertAlmostEqual(row["cost"], 1.25)
        self.assertEqual(row["title"], "Milk")
        # re-applying identical proposals skips (already filled / no overwrite)
        result2 = w.apply_data_quality_proposals(proposals,
                                                 allowed_categories=["Milk", "Beverages"])
        self.assertEqual(result2["applied_rows"], 0)
        self.assertGreaterEqual(result2["skipped"], 1)
        # explicit overwrite attempt against a filled field is refused
        forced = [{"db_slug": "default", "upc": UPC_A,
                   "fields": {"vendor": "SHOULD NOT APPLY"}}]
        result3 = w.apply_data_quality_proposals(forced)
        self.assertEqual(result3["applied_rows"], 0)
        self.assertEqual(w.db.get(UPC_A)["vendor"], "Dairy Co")
        # jump to a product in another aisle
        dlg.refresh()
        target_row = next(i for i, r in enumerate(dlg.model.rows)
                          if r["db_slug"] == "dairy")
        dlg.table.selectRow(target_row)
        product = dlg.open_selected()
        self.assertIsNotNone(product)
        self.assertEqual(w.label, "Dairy")
        self.assertEqual(product["upc"], UPC_A)
        dlg.close()

    def test_tools_wired_no_stubs_and_offline_scan_no_network(self):
        network_calls = []

        def blocked(*args, **kwargs):
            network_calls.append(args)
            raise AssertionError("network access attempted")

        w = self.make_window()
        self.assertEqual(w.stub_log, [])
        self.assertFalse(hasattr(w, "_stub"))
        expected_keys = {k for k, _t in STUB_TOOLS}
        self.assertEqual(set(w.tool_actions), expected_keys)
        self.assertEqual(set(w.menu_tool_actions), expected_keys)
        for act in list(w.tool_actions.values()) + list(w.menu_tool_actions.values()):
            self.assertNotIn("not wired", act.toolTip() or "")
        self.assertEqual(w.copos_populate_btn.text(), "Populate from CoPOS…")
        self.assertEqual(w.manage_cat_btn.text(), "Manage categories…")
        self.assertTrue(w.copos_populate_btn.isEnabled())
        self.assertTrue(w.manage_cat_btn.isEnabled())
        # every tool action maps to a real handler callable
        for key in expected_keys:
            self.assertTrue(callable(w._tool_handler(key)), key)
            self.assertFalse("not wired" in (w._tool_tooltip(key) or ""))
        with mock.patch("socket.socket", side_effect=blocked), \
                mock.patch("urllib.request.urlopen", side_effect=blocked):
            # offline scanning / re-lookup stays local (queued + drained)
            w.process_scan(UPC_A)
            w._process_lookup_queue_until_idle()
            self.assertEqual(w.db.get(UPC_A)["lookup_status"], "not_found")
            w.refresh_code(UPC_A)
            w._process_lookup_queue_until_idle()
            self.assertEqual(network_calls, [])
            self.assertIn("no online match", w.log_text())
            self.assertIn("GS1:", w.log_text())
        self.assertFalse(hasattr(w, "stub_workflow"))
        self.assertFalse(hasattr(w, "stub_sync_data"))
        self.assertTrue(w.workflow_btn.isEnabled())
        self.assertTrue(hasattr(w, "tools_btn"))
        self.assertTrue(hasattr(w, "databases_btn"))
        self.assertTrue(hasattr(w, "bulk_btn"))
        self.assertEqual(w.price_batches_btn.text(), "Price batches…")
        self.assertEqual(w.category_changes_btn.text(), "Category changes…")
        self.assertEqual(len(STUB_TOOLS), 4)

    def test_parity_roundtrip_reopen_upstream_inventorydb(self):
        def provider(code):
            return ({"lookup_status": "found", "title": "Provider Milk",
                     "brand": "Acme", "vendor": "Acme Inc",
                     "category": "Beverages", "size": "1 L",
                     "srp": 0.89, "cost": 0.55}, ["testdb"])

        w = self.make_window(lookup_provider=provider)
        w.process_scan(UPC_A)
        w._process_lookup_queue_until_idle()
        self.assertTrue(w.set_category_for_code(UPC_A, "Milk"))
        dlg = w.build_details_dialog(UPC_A)
        dlg.set_field("title", "Updated Milk")
        dlg.set_field("srp", "1.25")
        dlg.set_field("shelf_stock", "2")
        dlg.set_field("back_stock", "1")
        dlg.set_field("quantity_on_hand", "3")
        dlg.discontinued_check.setChecked(True)
        dlg.manually_populated_check.setChecked(True)
        self.assertTrue(dlg._save())
        ok, _row = w.manual_add_product({
            "upc": UPC_B, "title": "Hand Item", "brand": "HB", "vendor": "HV",
            "category": "Candy", "size": "2 oz", "srp": 3.5, "cost": 1.25,
            "shelf_stock": 1, "back_stock": 1, "quantity_on_hand": 2,
            "description": "note", "discontinued": 0, "manually_populated": 1})
        self.assertTrue(ok)
        w.refresh_list()
        w.select_row(UPC_B)
        w._adjust_qty(1)
        self.assertEqual(w.db.get(UPC_B)["quantity_on_hand"], 3)
        snapshot = {upc: w.db.get(upc) for upc in (UPC_A, UPC_B)}
        db_path = w.db_path
        w.prepare_close()
        # reopen with the upstream InventoryDB and compare stored fields
        up = idb.InventoryDB(db_path)
        try:
            for upc, expected in snapshot.items():
                actual = up.get(upc)
                self.assertIsNotNone(actual, upc)
                for key in ("upc", "title", "brand", "vendor", "category",
                            "size", "description", "srp", "cost",
                            "shelf_stock", "back_stock", "quantity_on_hand",
                            "discontinued", "manually_populated",
                            "lookup_status"):
                    self.assertEqual(actual[key], expected[key], f"{key} {upc}")
            stats = up.stats()
            self.assertEqual(stats["products"], 2)
            self.assertEqual(stats["units"], 6)
        finally:
            up.close()
        # reopen the PySide6 port on the same file: same rows displayed
        w2 = self.make_window(db_path=db_path)
        self.assertEqual(w2.db.stats()["products"], 2)
        self.assertEqual(w2.model.rowCount(), 2)
        self.assertEqual(w2.db.get(UPC_A)["title"], "Updated Milk")

    def test_cli_parser_demo_seed_and_explicit_db_mode(self):
        parser = build_parser()
        args = parser.parse_args([])
        self.assertIsNone(args.db)
        self.assertIsNone(args.databases_dir)
        self.assertIsNone(args.spoilage_db)
        self.assertFalse(args.offline)
        self.assertFalse(args.online)
        self.assertIsNone(args.workflow_session)
        self.assertIsNone(args.cloud_config)
        offline_args = parser.parse_args(["--offline"])
        self.assertTrue(offline_args.offline)
        self.assertFalse(offline_args.online)
        args = parser.parse_args(["--db", "x.db", "--spoilage-db", "s.db", "--online",
                                  "--workflow-session", "wf.json",
                                  "--cloud-config", "cloud.json"])
        self.assertEqual(args.db, "x.db")
        self.assertEqual(args.spoilage_db, "s.db")
        self.assertTrue(args.online)
        self.assertEqual(args.workflow_session, "wf.json")
        self.assertEqual(args.cloud_config, "cloud.json")
        # default paths live under the app's git-ignored data folder
        bare = InventoryMainWindow(databases_dir=self.dbdir,
                                   workflow_client=FakeWorkflowClient())
        self._windows.append(bare)
        self.assertEqual(bare.workflow_state_path, REPO / "workflow-session.json")
        self.assertEqual(bare.cloud_config_path, REPO / "cloud-sync.json")
        # demo seeding only writes inside the given (temp) folder
        demo_dir = self.tmp / "demo-databases"
        self.assertTrue(ensure_demo_databases(demo_dir))
        self.assertFalse(ensure_demo_databases(demo_dir))  # already seeded
        reg = idb.DatabaseRegistry(base_dir=demo_dir)
        self.assertEqual(reg.list_labels(), ["Default", "Demo aisle"])
        default_db = reg.open("Default")
        try:
            self.assertEqual(default_db.stats()["products"], 2)
            self.assertEqual(default_db.stats()["units"], 4)
            self.assertIsNotNone(default_db.get("000000000017"))
        finally:
            default_db.close()
        # explicit single-DB --db mode opens that path and shows its rows
        explicit = self.tmp / "single-aisle.db"
        seed_db = idb.InventoryDB(str(explicit))
        seed_db.record_scan(UPC_A, {"title": "Explicit Row",
                                    "lookup_status": "found"}, [], 2)
        seed_db.close()
        w = self.make_window(db_path=str(explicit))
        self.assertEqual(Path(w.db_path), explicit)
        self.assertEqual(w.label, idb.DatabaseRegistry.label_for_path(explicit))
        self.assertEqual(w.model.rowCount(), 1)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 2)


# ── Workflow integration (wave 1) ─────────────────────────────────────
class TestWorkflowIntegration(QtInventoryCase):
    def test_workflow_badge_controls_and_role_default_permissions(self):
        staff = wf_identity("staff", "sam", "Sam Staff")
        w = self.make_window(workflow_client=FakeWorkflowClient(staff, True))
        self.assertEqual(w.workflow_badge.text(), "Workflow: Sam Staff (Staff) · ")
        self.assertEqual(w._workflow_access_label(), "write")
        # exact upstream permission keys + role fallbacks
        self.assertTrue(w._workflow_perm("canAuditCatalog"))
        self.assertTrue(w._workflow_perm("canExport"))
        self.assertTrue(w._workflow_perm("canWriteInventory"))
        self.assertTrue(w._workflow_perm("canAmendInventory"))
        self.assertTrue(w._workflow_perm("canAuditInventory"))
        self.assertTrue(w._workflow_perm("canWriteSpoilage"))
        for key in ("canEditProductMetadata", "canDeleteInventory", "canRelookup",
                    "canManageDatabases", "canAddCategory", "canSyncWrite",
                    "canManageUsers"):
            self.assertFalse(w._workflow_perm(key), key)
        self.assertFalse(w.new_db_btn.isEnabled())
        self.assertFalse(w.edit_db_btn.isEnabled())
        self.assertFalse(w.add_cat_btn.isEnabled())
        self.assertFalse(w.sync_btn.isEnabled())
        self.assertTrue(w.live_btn.isEnabled())
        self.assertTrue(w.audit_lost_btn.isEnabled())
        self.assertTrue(w.audit_product_btn.isEnabled())
        self.assertTrue(w.inventory_audit_btn.isEnabled())
        self.assertTrue(w.undo_btn.isEnabled())
        self.assertTrue(w.anomalies_btn.isEnabled())
        self.assertTrue(w.dq_btn.isEnabled())
        self.assertTrue(w.scan_entry.isEnabled())
        self.assertTrue(w.add_btn.isEnabled())
        self.seed_found(w, UPC_A, title="Row", qty=2)
        w.refresh_list()
        w.select_row(UPC_A)
        self.assertTrue(w.details_btn.isEnabled())
        self.assertFalse(w.relookup_btn.isEnabled())
        self.assertFalse(w.delete_btn.isEnabled())
        self.assertTrue(w.table_cat_combo.isEnabled())
        self.assertFalse(hasattr(w, "discontinued_check"))
        self.assertFalse(hasattr(w, "plus1_btn"))
        self.assertFalse(hasattr(w, "minus1_btn"))

        # readonly: read access, only audit catalog / export remain
        rita = wf_identity("readonly", "rita", "Rita Readonly")
        w2 = self.make_window(workflow_client=FakeWorkflowClient(rita, True))
        self.assertEqual(w2._workflow_access_label(), "read")
        self.assertEqual(w2.workflow_badge.text(), "Workflow: Rita Readonly (Read-only) · ")
        self.assertTrue(w2._workflow_perm("canAuditCatalog"))
        self.assertTrue(w2._workflow_perm("canExport"))
        for key in ("canWriteInventory", "canAmendInventory", "canAuditInventory",
                    "canEditProductMetadata", "canDeleteInventory", "canRelookup",
                    "canManageDatabases", "canAddCategory", "canSyncWrite"):
            self.assertFalse(w2._workflow_perm(key), key)
        for btn in (w2.new_db_btn, w2.edit_db_btn, w2.add_cat_btn, w2.sync_btn,
                    w2.live_btn, w2.inventory_audit_btn, w2.undo_btn):
            self.assertFalse(btn.isEnabled(), btn.text())
        self.assertTrue(w2.audit_lost_btn.isEnabled())
        self.assertTrue(w2.audit_product_btn.isEnabled())
        self.assertTrue(w2.anomalies_btn.isEnabled())
        self.assertTrue(w2.dq_btn.isEnabled())
        self.assertFalse(w2.scan_entry.isEnabled())
        self.assertFalse(w2.add_btn.isEnabled())
        self.seed_found(w2, UPC_A, title="Row", qty=2)
        w2.refresh_list()
        w2.select_row(UPC_A)
        for btn in w2.action_buttons + [w2.details_btn]:
            self.assertFalse(btn.isEnabled(), btn.text())
        self.assertFalse(w2.table_cat_combo.isEnabled())
        self.assertFalse(hasattr(w2, "discontinued_check"))

        # manager: metadata / delete / relookup yes, admin-only no
        mona = wf_identity("manager", "mona", "Mona Manager")
        w3 = self.make_window(workflow_client=FakeWorkflowClient(mona, True))
        self.assertEqual(w3._workflow_access_label(), "manage")
        self.assertEqual(w3.workflow_badge.text(), "Workflow: Mona Manager (Manager) · ")
        for key in ("canEditProductMetadata", "canDeleteInventory", "canRelookup",
                    "canWriteInventory", "canAmendInventory", "canAuditInventory",
                    "canAuditCatalog"):
            self.assertTrue(w3._workflow_perm(key), key)
        for key in ("canManageDatabases", "canAddCategory", "canSyncWrite",
                    "canManageUsers"):
            self.assertFalse(w3._workflow_perm(key), key)
        self.assertFalse(w3.new_db_btn.isEnabled())
        self.assertFalse(w3.add_cat_btn.isEnabled())
        self.assertFalse(w3.sync_btn.isEnabled())
        self.assertTrue(w3.live_btn.isEnabled())
        self.seed_found(w3, UPC_A, title="Row", qty=2)
        w3.refresh_list()
        w3.select_row(UPC_A)
        for btn in w3.action_buttons + [w3.details_btn]:
            self.assertTrue(btn.isEnabled(), btn.text())

        # admin: everything enabled
        ada = wf_identity("admin", "ada", "Ada Admin")
        w4 = self.make_window(workflow_client=FakeWorkflowClient(ada, True))
        self.assertEqual(w4._workflow_access_label(), "manage")
        for key in ("canManageDatabases", "canAddCategory", "canSyncWrite",
                    "canManageUsers", "canEditProductMetadata", "canDeleteInventory",
                    "canRelookup", "canWriteInventory", "canAuditInventory",
                    "canAuditCatalog", "canExport"):
            self.assertTrue(w4._workflow_perm(key), key)
        for btn in (w4.new_db_btn, w4.edit_db_btn, w4.add_cat_btn, w4.sync_btn,
                    w4.live_btn, w4.audit_lost_btn, w4.audit_product_btn,
                    w4.inventory_audit_btn, w4.undo_btn):
            self.assertTrue(btn.isEnabled(), btn.text())

        # explicit permissions override role defaults both ways
        custom = wf_identity("manager", "mona", "Mona Manager", permissions={
            "canManageDatabases": True, "canAddCategory": True, "canSyncWrite": True,
            "canWriteInventory": False, "canDeleteInventory": False,
            "canRelookup": False, "canAuditCatalog": False, "canAuditInventory": False,
            "canEditProductMetadata": False, "canManageUsers": False,
            "canExport": False,
        })
        w5 = self.make_window(workflow_client=FakeWorkflowClient(custom, True))
        self.assertTrue(w5.new_db_btn.isEnabled())
        self.assertTrue(w5.edit_db_btn.isEnabled())
        self.assertTrue(w5.add_cat_btn.isEnabled())
        self.assertTrue(w5.sync_btn.isEnabled())
        self.assertFalse(w5.live_btn.isEnabled())
        self.assertFalse(w5.audit_lost_btn.isEnabled())
        self.assertFalse(w5.audit_product_btn.isEnabled())
        self.assertFalse(w5.inventory_audit_btn.isEnabled())
        self.assertFalse(w5.undo_btn.isEnabled())

        # offline identity suffix on the badge; no identity clears the badge
        offline = wf_identity("admin", "ada", "Ada Admin")
        w6 = self.make_window(workflow_client=FakeWorkflowClient(offline, False))
        self.assertEqual(w6.workflow_badge.text(),
                         "Workflow: Ada Admin (Admin) · offline identity · ")
        w7 = self.make_window()
        self.assertEqual(w7.workflow_badge.text(), "")
        self.assertEqual(w7._workflow_access_label(), "manage")

    def test_blocked_actions_logs_readonly_no_access_and_perm_denials(self):
        rita = wf_identity("readonly", "rita", "Rita Readonly")
        w = self.make_window(workflow_client=FakeWorkflowClient(rita, True))
        self.seed_found(w, UPC_A, title="Row", qty=2)
        w.refresh_list()
        w.select_row(UPC_A)
        w.ask_confirm = lambda title, text: True
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 2)

        w.clear_log()
        w.process_scan(UPC_B)
        self.assertIn("Workflow: Rita Readonly has read-only access to 'Default' — "
                      "scan products blocked.", w.log_text())
        self.assertIsNone(w.db.get(UPC_B))

        w.clear_log()
        self.assertEqual(w._adjust_qty(1), 0)
        self.assertIn("amend quantities blocked.", w.log_text())
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 2)

        w.clear_log()
        self.assertEqual(w._delete_selected(), 0)
        self.assertIn("delete products blocked.", w.log_text())
        self.assertIsNotNone(w.db.get(UPC_A))

        w.clear_log()
        self.assertEqual(w._refresh_selected(), 0)
        self.assertIn("re-lookup products blocked.", w.log_text())

        w.clear_log()
        self.assertIsNone(w.show_details(UPC_A))
        self.assertIn("edit products blocked.", w.log_text())

        w.clear_log()
        ok, empty = w._save_product(UPC_A, {"brand": "Nope"})
        self.assertFalse(ok)
        self.assertEqual(empty, "Your workflow role only has read access to this aisle.")
        self.assertIn("edit products blocked.", w.log_text())
        self.assertEqual(w.db.get(UPC_A)["brand"], "Test Brand")

        w.clear_log()
        ok, msg = w.manual_add_product({"upc": UPC_B, "title": "Nope"})
        self.assertFalse(ok)
        self.assertIn("read access", msg)
        self.assertIn("add products blocked.", w.log_text())
        w.clear_log()
        self.assertIsNone(w._open_manual_add())
        self.assertIn("add products blocked.", w.log_text())

        w.clear_log()
        self.assertFalse(w.set_category_for_code(UPC_A, "Milk"))
        self.assertIn("edit categories blocked.", w.log_text())
        self.assertEqual(w.db.get(UPC_A)["category"], "Beverages")
        w.clear_log()
        self.assertEqual(w.set_discontinued([UPC_A], 1), 0)
        self.assertIn("edit products blocked.", w.log_text())

        w.clear_log()
        self.assertIsNone(w._show_undo_history())
        self.assertIn("undo changes blocked.", w.log_text())
        w.clear_log()
        self.assertIsNone(w._open_sync_data_ui())
        self.assertIn("sync data blocked.", w.log_text())
        w.clear_log()
        self.assertFalse(w._toggle_live_mode())
        self.assertIn("use Live Mode blocked.", w.log_text())
        w.clear_log()
        w.toggle_inventory_audit_mode()
        self.assertFalse(w.inventory_audit_mode)
        self.assertIn("run audit inventory blocked.", w.log_text())

        w.clear_log()
        ok, msg = w.create_database("Blocked Aisle")
        self.assertFalse(ok)
        self.assertIn("manage databases blocked.", w.log_text())
        w.clear_log()
        w._new_database_ui()
        self.assertIn("manage databases blocked.", w.log_text())
        w.clear_log()
        self.assertIsNone(w._edit_databases_ui())
        self.assertIn("manage databases blocked.", w.log_text())
        w.clear_log()
        ok, msg = w.add_category("Blocked Category")
        self.assertFalse(ok)
        self.assertIn("edit categories blocked.", w.log_text())
        w.clear_log()
        w._add_category_ui()
        self.assertIn("edit categories blocked.", w.log_text())
        w.clear_log()
        ok, msg = w._delete_product_from_dialog(UPC_A)
        self.assertFalse(ok)
        self.assertIn("delete products blocked.", w.log_text())

        # permission denial (write access but perm false) logs a blocked message
        sam = wf_identity("staff", "sam", "Sam Staff")
        ws = self.make_window(workflow_client=FakeWorkflowClient(sam, True))
        self.seed_found(ws, UPC_A, title="Row", qty=2)
        ws.refresh_list()
        ws.select_row(UPC_A)
        ws.ask_confirm = lambda title, text: True
        ws.clear_log()
        self.assertEqual(ws._delete_selected(), 0)
        self.assertIn("Workflow: delete products blocked — your account does not "
                      "have permission for this action.", ws.log_text())
        ws.clear_log()
        self.assertEqual(ws._refresh_selected(), 0)
        self.assertIn("re-lookup products blocked", ws.log_text())
        ws.clear_log()
        ok, msg = ws.create_database("Nope")
        self.assertFalse(ok)
        self.assertIn("manage databases blocked", ws.log_text())
        ws.clear_log()
        ok, msg = ws.add_category("Nope")
        self.assertFalse(ok)
        self.assertIn("edit categories blocked", ws.log_text())
        ws.clear_log()
        self.assertIsNone(ws._open_sync_data_ui())
        self.assertIn("sync data blocked", ws.log_text())

        # restricted identity with no aisle access -> "has no access" message
        other = wf_identity("staff", "sam", "Sam Staff", restricted=True,
                            aisles=[{"slug": "other", "label": "Other", "access": "write"}])
        wn = self.make_window(databases_dir=self.tmp / "noaccess-dbs",
                              workflow_client=FakeWorkflowClient(other, True))
        self.assertEqual(wn._workflow_access_label(), "none")
        wn.clear_log()
        wn.process_scan(UPC_A)
        self.assertIn("Workflow: Sam Staff has no access to 'Default' — "
                      "scan products blocked.", wn.log_text())
        self.assertIsNone(wn.db.get(UPC_A))
        self.assertEqual(wn._workflow_allowed_labels(["Default", "Other"]), ["Other"])

        # explicit canAuditCatalog / canExport denials
        noaudit = wf_identity("admin", "ada", "Ada Admin",
                              permissions={"canAuditCatalog": False, "canExport": False})
        wa = self.make_window(workflow_client=FakeWorkflowClient(noaudit, True))
        wa.clear_log()
        wa.toggle_audit_lost_mode()
        self.assertFalse(wa.audit_lost_mode)
        self.assertIn("Workflow: audit lost tags is not allowed for this account.",
                      wa.log_text())
        wa.clear_log()
        wa.toggle_audit_product_mode()
        self.assertFalse(wa.audit_product_mode)
        self.assertIn("Workflow: audit product catalog is not allowed for this account.",
                      wa.log_text())
        out = self.tmp / "blocked.json"
        wa.clear_log()
        self.assertEqual(wa.export_to(out, "json"), 0)
        self.assertIn("Workflow: export is not allowed for this account.", wa.log_text())
        wa.clear_log()
        wa._export_ui("csv")
        self.assertIn("Workflow: export is not allowed for this account.", wa.log_text())
        self.assertFalse(out.exists())

    def test_allowed_actions_staff_manager_and_admin(self):
        # staff: write actions allowed, delete/relookup/admin tools blocked
        sam = wf_identity("staff", "sam", "Sam Staff")
        w = self.make_window(workflow_client=FakeWorkflowClient(sam, True))
        self.seed_found(w, UPC_A, title="Staff Row", qty=2)
        w.refresh_list()
        w.process_scan(UPC_A)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 3)
        w.select_row(UPC_A)
        self.assertEqual(w._adjust_qty(1), 4)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 4)
        # Staff preset cannot edit product metadata (individual toggle can grant it).
        self.assertFalse(w.set_category_for_code(UPC_A, "Milk"))
        self.assertNotEqual(w.db.get(UPC_A)["category"], "Milk")
        self.assertEqual(w.set_discontinued([UPC_A], 1), 0)
        self.assertEqual(int(w.db.get(UPC_A)["discontinued"] or 0), 0)
        ok, msg = w._save_product(UPC_A, {"brand": "Updated Brand"})
        self.assertFalse(ok)
        self.assertIn("permission", str(msg).lower())
        self.assertNotEqual(w.db.get(UPC_A)["brand"], "Updated Brand")
        ok, added = w.manual_add_product({
            "upc": UPC_B, "title": "Staff Added", "quantity_on_hand": 1,
            "shelf_stock": 1, "back_stock": 0})
        self.assertTrue(ok)
        self.assertEqual(w.db.get(UPC_B)["title"], "Staff Added")
        manual_dlg = w._open_manual_add()
        self.assertIsNotNone(manual_dlg)
        manual_dlg.close()
        self.assertTrue(w.toggle_audit_product_mode.__self__ is w)
        w.toggle_audit_product_mode()
        self.assertTrue(w.audit_product_mode)
        w.toggle_audit_product_mode()
        self.assertFalse(w.audit_product_mode)
        w.toggle_audit_lost_mode()
        self.assertTrue(w.audit_lost_mode)
        w.toggle_audit_lost_mode()
        self.assertFalse(w.audit_lost_mode)

        # manager: relookup + delete + undo + audit inventory allowed
        def provider(code):
            return ({"lookup_status": "found", "title": "Refreshed Row",
                     "brand": "Provider Brand", "vendor": "V",
                     "category": "Beverages", "size": "1 L",
                     "srp": 1.0, "cost": 0.5}, ["testdb"])

        mona = wf_identity("manager", "mona", "Mona Manager")
        wm = self.make_window(workflow_client=FakeWorkflowClient(mona, True),
                              lookup_provider=provider)
        self.seed_found(wm, UPC_A, title="Manager Row", qty=2)
        wm.refresh_list()
        wm.select_row(UPC_A)
        self.assertTrue(wm.set_category_for_code(UPC_A, "Milk"))
        self.assertEqual(wm.db.get(UPC_A)["category"], "Milk")
        self.assertEqual(wm.set_discontinued([UPC_A], 1), 1)
        self.assertEqual(int(wm.db.get(UPC_A)["discontinued"] or 0), 1)
        ok, row = wm._save_product(UPC_A, {"brand": "Updated Brand"})
        self.assertTrue(ok)
        self.assertEqual(row["brand"], "Updated Brand")
        self.assertEqual(wm._refresh_selected(), 1)
        wm._process_lookup_queue_until_idle()
        self.assertEqual(wm.db.get(UPC_A)["title"], "Refreshed Row")
        undo_dlg = wm._show_undo_history()
        self.assertIsNotNone(undo_dlg)
        undo_dlg.close()
        wm.toggle_inventory_audit_mode()
        self.assertTrue(wm.inventory_audit_mode)
        wm.toggle_inventory_audit_mode()
        self.assertFalse(wm.inventory_audit_mode)
        wm.select_row(UPC_A)
        wm.ask_confirm = lambda title, text: True
        self.assertEqual(wm._delete_selected(), 1)
        self.assertIsNone(wm.db.get(UPC_A))

        # admin: databases, categories, edit databases dialog, sync dialog
        ada = wf_identity("admin", "ada", "Ada Admin")
        cloud = FakeCloud()
        wa = self.make_window(workflow_client=FakeWorkflowClient(ada, True),
                              cloud_api=cloud)
        ok, label = wa.create_database("Aisle X")
        self.assertTrue(ok)
        self.assertEqual(label, "Aisle x")
        self.assertEqual(wa.label, "Aisle x")
        ok, msg = wa.add_category("Test Cat")
        self.assertTrue(ok)
        self.assertIn("Test Cat", wa.category_reg.list_categories())
        edit_dlg = wa._edit_databases_ui()
        self.assertIsNotNone(edit_dlg)
        edit_dlg.close()
        copied_label = idb.DatabaseRegistry(base_dir=self.dbdir).copy_target("Aisle x")
        self.assertTrue(wa.copy_database("Aisle x")[0])
        ok, msg = wa.delete_database(copied_label)
        self.assertTrue(ok)
        with mock.patch("suiteqt.dialogs.PromptDialog.exec", return_value=0):
            wa._new_database_ui()
            wa._add_category_ui()
        sync_dlg = wa._open_sync_data_ui()
        self.assertIsInstance(sync_dlg, SyncDataDialog)
        sync_dlg.close()
        export_path = self.tmp / "admin-export.json"
        self.seed_found(wa, UPC_A, title="Admin Row", qty=1)
        self.assertEqual(wa.export_to(export_path, "json"), 1)
        self.assertTrue(export_path.exists())

    def test_identity_callback_switches_db_updates_controls_and_badge(self):
        self.create_aisles("Default", "Dairy")
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        reg.set_order(["Default", "Dairy"])
        ada = wf_identity("admin", "ada", "Ada Admin")
        w = self.make_window(workflow_client=FakeWorkflowClient(ada, True))
        self.assertEqual(w.label, "Default")
        self.assertEqual(w.db_combo.currentText(), "Default")
        self.assertEqual(list(w.db_combo.itemText(i)
                              for i in range(w.db_combo.count())),
                              ["All databases", "Dairy", "Default"])
        self.assertTrue(w.new_db_btn.isEnabled())

        sam = wf_identity("staff", "sam", "Sam Staff", restricted=True,
                          aisles=[{"slug": "dairy", "label": "Dairy", "access": "read"}])
        w._on_workflow_identity(sam)
        self.assertIs(w.workflow_identity, sam)
        self.assertEqual(w.label, "Dairy")
        self.assertEqual(w._current_slug(), "dairy")
        self.assertTrue(Path(w.db_path).name.startswith("dairy"))
        self.assertEqual(w._workflow_access_label(), "read")
        self.assertEqual(w.workflow_badge.text(), "Workflow: Sam Staff (Staff) · ")
        self.assertEqual(list(w.db_combo.itemText(i)
                              for i in range(w.db_combo.count())),
                              ["All databases", "Dairy"])
        self.assertFalse(w.new_db_btn.isEnabled())
        self.assertFalse(w.scan_entry.isEnabled())
        self.assertFalse(w.live_btn.isEnabled())
        self.assertIn("Switched from 'Default' to 'Dairy'", w.log_text())
        # a combo switch to a forbidden/missing aisle is blocked before switching
        w.clear_log()
        w._on_db_combo_changed("Default")
        self.assertEqual(w.label, "Dairy")
        self.assertIn("Workflow: no access to database 'Default'.", w.log_text())

        # callback(None) clears identity -> defaults restore controls + badge
        w._on_workflow_identity(None)
        self.assertIsNone(w.workflow_identity)
        self.assertEqual(w.workflow_badge.text(), "")
        self.assertEqual(w._workflow_access_label(), "manage")
        self.assertTrue(w.scan_entry.isEnabled())
        self.assertTrue(w.new_db_btn.isEnabled())
        self.assertTrue(w.live_btn.isEnabled())
        self.assertEqual(list(w.db_combo.itemText(i)
                              for i in range(w.db_combo.count())),
                              ["All databases", "Dairy", "Default"])

    def test_open_workflow_ui_passes_contract_and_reuses_window(self):
        ada = wf_identity("admin", "ada", "Ada Admin")
        fake_wf = FakeWorkflowClient(ada, True)
        w = self.make_window(workflow_client=fake_wf)
        self.seed_found(w, UPC_A, title="Row", qty=1)
        opened = []
        win = FakeWorkflowWindow()

        def opener(parent=None, **kwargs):
            opened.append((parent, kwargs))
            return win

        with mock.patch("suiteqt.workflow_ui.open_workflow_window",
                        side_effect=opener) as patched:
            result = w._open_workflow_ui()
            self.assertIs(result, win)
            self.assertIs(w.workflow_window, win)
            self.assertEqual(patched.call_count, 1)
            parent, kwargs = opened[0]
            self.assertIs(parent, w)
            self.assertIs(kwargs["client"], fake_wf)
            self.assertEqual(kwargs["app_name"], "Barcode Inventory")
            self.assertEqual(kwargs["on_identity"], w._on_workflow_identity)
            self.assertEqual(kwargs["on_open_price_batches"],
                             w._open_price_batches_ui)
            self.assertEqual(kwargs["on_open_category_changes"],
                             w._open_category_changes_ui)
            # visible existing window is raised/refreshed, not opened twice
            again = w._open_workflow_ui()
            self.assertIs(again, win)
            self.assertEqual(patched.call_count, 1)
            self.assertEqual(win.refreshed, 1)
            self.assertEqual(win.raised, 1)
            self.assertEqual(win.activated, 1)
            # hidden window is reopened
            win.visible = False
            w._open_workflow_ui()
            self.assertEqual(patched.call_count, 2)
            # the window's on_identity callback drives the app permissions
            callback = kwargs["on_identity"]
            staff = wf_identity("staff", "sam", "Sam Staff")
            callback(staff)
            self.assertIs(w.workflow_identity, staff)
            self.assertEqual(w.workflow_badge.text(), "Workflow: Sam Staff (Staff) · ")
            self.assertFalse(w.new_db_btn.isEnabled())
            self.assertTrue(w.live_btn.isEnabled())
            callback(None)
            self.assertEqual(w.workflow_badge.text(), "")
            self.assertTrue(w.new_db_btn.isEnabled())
        # hooks are the real tool openers (not stubs); no 'not wired' advertising
        self.assertTrue(callable(w._open_price_batches_ui))
        self.assertTrue(callable(w._open_category_changes_ui))
        for act in w.tool_actions.values():
            self.assertNotIn("not wired", act.toolTip() or "")

    def test_cached_identity_restored_from_temp_state_file_without_network(self):
        state_path = self.tmp / "workflow-session.json"
        ada = wf_identity("admin", "ada", "Ada Admin")
        state_path.write_text(json.dumps({
            "base_url": "https://workflow.example.invalid",
            "cookies": [], "identity": ada}), encoding="utf-8")
        client = wf_client.WorkflowClient(
            base_url="https://workflow.example.invalid", state_path=state_path)

        def blocked(*args, **kwargs):
            raise AssertionError("network access attempted")

        with mock.patch("socket.socket", side_effect=blocked), \
                mock.patch("urllib.request.urlopen", side_effect=blocked):
            w = self.make_window(workflow_client=client)
            self.assertEqual(w.workflow_identity["user"]["username"], "ada")
            self.assertFalse(client.signed_in)
            self.assertEqual(w.workflow_badge.text(),
                             "Workflow: Ada Admin (Admin) · offline identity · ")
            self.assertTrue(w.new_db_btn.isEnabled())
            self.assertEqual(w._workflow_access_label(), "manage")

            # restricted cached identity switches to its first allowed aisle
            self.create_aisles("Default", "Dairy")
            reg = idb.DatabaseRegistry(base_dir=self.dbdir)
            reg.set_order(["Default", "Dairy"])
            state2 = self.tmp / "workflow-session-2.json"
            sam = wf_identity("staff", "sam", "Sam Staff", restricted=True,
                              aisles=[{"slug": "dairy", "label": "Dairy",
                                       "access": "read"}])
            state2.write_text(json.dumps({
                "base_url": "https://workflow.example.invalid",
                "cookies": [], "identity": sam}), encoding="utf-8")
            client2 = wf_client.WorkflowClient(
                base_url="https://workflow.example.invalid", state_path=state2)
            w2 = self.make_window(workflow_client=client2)
            self.assertEqual(w2.label, "Dairy")
            self.assertEqual(w2._workflow_access_label(), "read")
            self.assertEqual(w2.workflow_badge.text(),
                             "Workflow: Sam Staff (Staff) · offline identity · ")
            self.assertFalse(w2.scan_entry.isEnabled())
            self.assertEqual(list(w2.db_combo.itemText(i)
                                  for i in range(w2.db_combo.count())),
                             ["All databases", "Dairy"])


# ── Sync Data dialog (wave 1) ─────────────────────────────────────────
class FakeCloudAgent:
    def __init__(self):
        self.pause_calls = []
        self.resume_calls = []
        self.stop_calls = []

    def pause(self, *args, **kwargs):
        self.pause_calls.append((args, kwargs))

    def resume(self, *args, **kwargs):
        self.resume_calls.append((args, kwargs))

    def stop(self, *args, **kwargs):
        self.stop_calls.append((args, kwargs))


class TestSyncData(QtInventoryCase):
    def test_sync_dialog_modes_labels_config_prefill_and_validation(self):
        cloud = FakeCloud(url="https://cloud.example.invalid", token="secret-token")
        w = self.make_window(cloud_api=cloud)
        dlg = w._open_sync_data_ui()
        self.assertIsInstance(dlg, SyncDataDialog)
        self.assertIs(w._sync_data_dialog, dlg)
        self.assertEqual(dlg.windowTitle(), "Sync Data")
        self.assertEqual(cloud.config_paths, [w.cloud_config_path])
        self.assertEqual([m[0] for m in SyncDataDialog.MODES],
                         ["merge", "override", "push", "pull", "wipe"])
        self.assertEqual(set(dlg.mode_buttons),
                         {"merge", "override", "push", "pull", "wipe"})
        for value, title, desc in SyncDataDialog.MODES:
            self.assertEqual(dlg.mode_buttons[value].text(), title)
            self.assertEqual(dlg.mode_descriptions[value].text(), desc)
        self.assertEqual(dlg.current_mode(), "merge")
        self.assertTrue(dlg.mode_buttons["merge"].isChecked())
        for other in ("override", "push", "pull", "wipe"):
            self.assertFalse(dlg.mode_buttons[other].isChecked())
        self.assertTrue(dlg.set_mode("wipe"))
        self.assertEqual(dlg.current_mode(), "wipe")
        self.assertTrue(dlg.mode_buttons["wipe"].isChecked())
        self.assertFalse(dlg.mode_buttons["merge"].isChecked())
        self.assertTrue(dlg.set_mode("merge"))
        self.assertFalse(dlg.set_mode("nope"))
        self.assertEqual(dlg.url_edit.text(), "https://cloud.example.invalid")
        self.assertEqual(dlg.token_edit.text(), "secret-token")
        self.assertEqual(dlg.token_edit.echoMode(), QLineEdit.EchoMode.Password)
        self.assertEqual(dlg.status_label.text(), "Ready.")
        self.assertEqual(dlg.error_label.text(), "")
        # validation: token / URL required before saving config
        dlg.token_edit.setText("")
        self.assertFalse(dlg._run())
        self.assertEqual(dlg.error_label.text(),
                         "Enter the cloud URL and sync token first.")
        self.assertEqual(cloud.saved, [])
        dlg.url_edit.setText("   ")
        dlg.token_edit.setText("tok")
        self.assertFalse(dlg._run())
        self.assertEqual(dlg.error_label.text(),
                         "Enter the cloud URL and sync token first.")
        self.assertEqual(cloud.saved, [])
        self.assertTrue(dlg.run_btn.isEnabled())
        # closing clears the app's dialog reference and stops polling
        dlg.close()
        self.assertTrue(dlg._closed)
        self.assertIsNone(w._sync_data_dialog)
        self.assertFalse(dlg._poll_timer.isActive())

    def test_sync_merge_worker_saves_config_logs_and_reopens_db(self):
        cloud = FakeCloud()
        cloud.summaries["merge"] = "Merge complete: 2 new product(s)."
        cloud.results["merge"] = {"products_added": 2}
        w = self.make_window(cloud_api=cloud)
        self.seed_found(w, UPC_A, title="Keep Row", qty=2)
        old_db = w.db
        w.search_entry.setText("Keep")
        dlg = w._open_sync_data_ui()
        dlg.url_edit.setText("https://cloud.example.invalid/")
        dlg.token_edit.setText("new-token")
        self.assertTrue(dlg._run())
        self.assertTrue(dlg._running)
        self.assertFalse(dlg.run_btn.isEnabled())
        self.assertFalse(dlg.close_btn.isEnabled())
        self.assertEqual(dlg.status_label.text(), "Starting sync…")
        self.assertTrue(self.wait_until(lambda: dlg.completed))
        self.assertTrue(dlg.finished_ok)
        self.assertFalse(dlg._running)
        self.assertEqual(dlg.last_summary, "Merge complete: 2 new product(s).")
        self.assertEqual(dlg.status_label.text(), "Merge complete: 2 new product(s).")
        self.assertTrue(dlg.run_btn.isEnabled())
        self.assertTrue(dlg.close_btn.isEnabled())
        self.assertEqual(cloud.saved, [{
            "url": "https://cloud.example.invalid", "token": "new-token",
            "path": w.cloud_config_path}])
        self.assertEqual(len(cloud.ops), 1)
        self.assertEqual(cloud.ops[0]["op"], "merge")
        self.assertTrue(Path(cloud.ops[0]["registry"].base_dir) == self.dbdir)
        self.assertEqual(cloud.ops[0]["cfg"].url, "https://cloud.example.invalid")
        self.assertEqual(cloud.ops[0]["cfg"].token, "new-token")
        self.assertEqual(cloud.progress_messages, ["merge: syncing…"])
        self.assertIn("Sync Data — Merge complete: 2 new product(s).", w.log_text())
        # database file reopened after sync, search cleared, row preserved
        self.assertIsNot(w.db, old_db)
        self.assertEqual(w.db.get(UPC_A)["title"], "Keep Row")
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 2)
        self.assertEqual(w.label, "Default")
        self.assertEqual(w.header_db_label.text(), "Default")
        self.assertEqual(w.db_combo.currentText(), "Default")
        self.assertEqual(w.search_entry.text(), "")
        self.assertEqual(w.model.rowCount(), 1)
        dlg.close()

    def test_sync_override_confirm_and_dispatch(self):
        cloud = FakeCloud()
        cloud.summaries["override"] = "Override cloud complete: local catalog pushed."
        cloud.results["override"] = {"products_written": 5, "products_deleted": 2}
        w = self.make_window(cloud_api=cloud)
        dlg = w._open_sync_data_ui()
        self.assertTrue(dlg.set_mode("override"))
        confirms = []
        dlg.confirm = lambda title, text: confirms.append((title, text)) or False
        self.assertFalse(dlg._run())
        self.assertEqual(confirms[0][0], "Override cloud with local")
        self.assertIn("cloud products missing locally are deleted", confirms[0][1].lower())
        self.assertEqual(cloud.ops, [])
        dlg.confirm = lambda title, text: True
        self.assertTrue(dlg._run())
        self.assertTrue(self.wait_until(lambda: dlg.completed))
        self.assertTrue(dlg.finished_ok)
        self.assertEqual(cloud.ops[-1]["op"], "override")
        self.assertEqual(dlg.last_summary, cloud.summaries["override"])
        self.assertIn("Sync Data — Override cloud complete", w.log_text())
        dlg.close()

    def test_sync_pull_push_dispatch_and_failure_reporting(self):
        cloud = FakeCloud()
        cloud.summaries["pull"] = "Pull complete: 1 new product."
        cloud.summaries["push"] = "Push complete: 3 new products."
        w = self.make_window(cloud_api=cloud)
        for mode in ("pull", "push"):
            dlg = w._open_sync_data_ui()
            dlg.set_mode(mode)
            self.assertTrue(dlg._run())
            self.assertTrue(self.wait_until(lambda d=dlg: d.completed))
            self.assertTrue(dlg.finished_ok)
            self.assertEqual(dlg.last_summary, cloud.summaries[mode])
            self.assertEqual(cloud.ops[-1]["op"], mode)
            self.assertIn(f"Sync Data — {cloud.summaries[mode]}", w.log_text())
            dlg.close()
        # failure path: worker raises -> error label/status/log + db reopened
        cloud.raise_on["push"] = "network down"
        old_db = w.db
        dlg = w._open_sync_data_ui()
        dlg.set_mode("push")
        self.assertTrue(dlg._run())
        self.assertTrue(self.wait_until(lambda: dlg.completed))
        self.assertFalse(dlg.finished_ok)
        self.assertEqual(dlg.failed_error, "network down")
        self.assertEqual(dlg.error_label.text(), "Sync failed: network down")
        self.assertEqual(dlg.status_label.text(), "Sync did not complete.")
        self.assertEqual(dlg.last_summary, "")
        self.assertIn("Sync Data (push) failed: network down", w.log_text())
        self.assertTrue(dlg.run_btn.isEnabled())
        self.assertTrue(dlg.close_btn.isEnabled())
        # non-wipe failures keep the current DB open (upstream parity)
        self.assertIs(w.db, old_db)
        self.assertEqual(w.db.stats()["products"], 0)
        dlg.close()

    def test_sync_wipe_confirm_hooks_agent_and_failure_reopen(self):
        cloud = FakeCloud()
        cloud.summaries["wipe"] = "Wipe local & refresh complete: 1 database."
        cloud.results["wipe"] = {"databases_replaced": 1}
        w = self.make_window(cloud_api=cloud)
        agent = FakeCloudAgent()
        w.cloud_agent = agent
        hook_calls = []
        orig_before = w._cloud_sync_before_wipe

        def before():
            hook_calls.append("before")
            orig_before()
        w._cloud_sync_before_wipe = before
        orig_resume = w._cloud_resume_after_manual

        def resume():
            hook_calls.append("resume")
            orig_resume()
        w._cloud_resume_after_manual = resume

        dlg = w._open_sync_data_ui()
        dlg.set_mode("wipe")
        confirms = []
        dlg.confirm = lambda title, text: confirms.append((title, text)) or False
        self.assertFalse(dlg._run())
        self.assertEqual(confirms[0][0], "Wipe local & refresh")
        self.assertIn("Back up all local databases", confirms[0][1])
        self.assertIn("Cloud data is not affected.", confirms[0][1])
        self.assertEqual(cloud.saved, [])
        self.assertEqual(cloud.ops, [])
        self.assertEqual(hook_calls, [])
        # confirmed wipe runs before_wipe, worker, pause/resume agent hooks
        dlg.confirm = lambda title, text: True
        self.assertTrue(dlg._run())
        self.assertIn("before", hook_calls)
        self.assertTrue(self.wait_until(lambda: dlg.completed))
        self.assertTrue(dlg.finished_ok)
        self.assertEqual(cloud.ops[-1]["op"], "wipe")
        self.assertEqual(cloud.ops[-1]["cfg"].url, "https://cloud.example.invalid")
        self.assertIn("resume", hook_calls)
        self.assertEqual(len(agent.pause_calls), 1)
        self.assertEqual(agent.pause_calls[0][1], {"wait": True})
        self.assertEqual(agent.resume_calls, [((), {"reload": True})])
        self.assertIn("Sync Data — Wipe local & refresh complete: 1 database.",
                      w.log_text())
        dlg.close()
        # wipe failure still reopens the DB and logs the mode + error
        cloud.raise_on["wipe"] = "wipe boom"
        old_db = w.db
        dlg2 = w._open_sync_data_ui()
        dlg2.set_mode("wipe")
        dlg2.confirm = lambda title, text: True
        self.assertTrue(dlg2._run())
        self.assertTrue(self.wait_until(lambda: dlg2.completed))
        self.assertFalse(dlg2.finished_ok)
        self.assertEqual(dlg2.failed_error, "wipe boom")
        self.assertIn("Sync Data (wipe) failed: wipe boom", w.log_text())
        self.assertIsNot(w.db, old_db)
        self.assertEqual(w.db.stats()["products"], 0)
        dlg2.close()

    def test_sync_unavailable_live_mode_existing_dialog_and_reopen_db(self):
        cloud = FakeCloud()
        w = self.make_window(cloud_api=cloud)
        self.seed_found(w, UPC_A, title="Default Row", qty=1)
        w.create_database("Dairy")
        self.seed_found(w, UPC_B, title="Dairy Row", qty=3)
        w._switch_db("Default")
        # unavailable while Live Mode is active
        w.live_mode = True
        w.clear_log()
        self.assertIsNone(w._open_sync_data_ui())
        self.assertIn("Sync Data is unavailable in Live Mode — Live Mode already "
                      "mirrors the cloud database; exit Live Mode to use manual "
                      "Sync Data.", w.log_text())
        w.live_mode = False
        # single dialog is reused while open, replaced after close
        d1 = w._open_sync_data_ui()
        d2 = w._open_sync_data_ui()
        self.assertIs(d1, d2)
        d1.close()
        self.assertIsNone(w._sync_data_dialog)
        d3 = w._open_sync_data_ui()
        self.assertIsNot(d3, d1)
        d3.close()
        # reopen with explicit label / slug match / unknown fallback
        w.search_entry.setText("Default")
        self.assertEqual(w._reopen_db_after_sync("Dairy"), "Dairy")
        self.assertEqual(w.label, "Dairy")
        self.assertTrue(Path(w.db_path).name.startswith("dairy"))
        self.assertEqual(w.header_db_label.text(), "Dairy")
        self.assertEqual(w.db_combo.currentText(), "Dairy")
        self.assertEqual(w.search_entry.text(), "")
        self.assertEqual(w.db.get(UPC_B)["title"], "Dairy Row")
        self.assertEqual(w._reopen_db_after_sync("dairy"), "Dairy")
        self.assertEqual(w._reopen_db_after_sync("No Such Aisle"), "Default")
        self.assertEqual(w.db.get(UPC_A)["title"], "Default Row")
        self.assertEqual(w._reopen_db_after_sync(), "Default")
        # sync blocked for a role without canSyncWrite (manager default)
        mona = wf_identity("manager", "mona", "Mona Manager")
        wm = self.make_window(workflow_client=FakeWorkflowClient(mona, True),
                              cloud_api=FakeCloud())
        wm.clear_log()
        self.assertIsNone(wm._open_sync_data_ui())
        self.assertIn("sync data blocked", wm.log_text())


# ── Live Mode / LiveInventoryDB (wave 1) ──────────────────────────────
class TestLiveMode(QtInventoryCase):
    @staticmethod
    def cloud_row(upc, title="Cloud Item", qty=5, rev=3, **extra):
        row = {
            "upc": upc, "title": title, "brand": "Cloud Brand",
            "vendor": "Cloud Vendor", "category": "Beverages", "size": "1 L",
            "srp": 2.0, "cost": 1.0, "shelf_stock": qty, "back_stock": 0,
            "quantity_on_hand": qty, "lookup_status": "found", "rev": rev,
            "updated_by": "desk",
        }
        row.update(extra)
        return row

    def default_export(self):
        return {
            "databases": [{"slug": "default", "label": "Default"}],
            "products": [
                dict({"db_slug": "default"},
                     **self.cloud_row(UPC_A, "Cloud Item", 5, rev=3)),
                dict({"db_slug": "default"},
                     **self.cloud_row(UPC_B, "Cloud Two", 2, rev=1)),
            ],
            "categories": ["Beverages", "Dairy"],
        }

    def live_setup(self, cloud=None, seed_local=True):
        cloud = cloud or FakeCloud()
        cloud.export_data = self.default_export()
        w = self.make_window(cloud_api=cloud)
        if seed_local:
            self.seed_found(w, UPC_C, title="Local Only", qty=7)
            w.refresh_list()
        self.assertTrue(w._toggle_live_mode())
        return w, cloud

    def test_live_toggle_on_mirror_indicator_buttons_and_off_restore(self):
        cloud = FakeCloud()
        cloud.export_data = self.default_export()
        w = self.make_window(cloud_api=cloud)
        self.seed_found(w, UPC_C, title="Local Only", qty=7)
        w.refresh_list()
        local_reg = w.registry
        local_path = Path(w.db_path)
        agent = FakeCloudAgent()
        w.cloud_agent = agent

        self.assertTrue(w._toggle_live_mode())
        self.assertTrue(w.live_mode)
        self.assertIs(w._local_registry, local_reg)
        self.assertIsNot(w.registry, local_reg)
        self.assertEqual(Path(w.registry.base_dir), self.dbdir / "live-mirror")
        self.assertIs(w._live_registry, w.registry)
        self.assertIsNotNone(w._live_cfg)
        self.assertIsInstance(w.db, LiveInventoryDB)
        self.assertEqual(Path(w.db_path).parent, self.dbdir / "live-mirror")
        self.assertEqual(w.label, "Default")
        self.assertEqual(w.live_btn.text(), "Live Mode: ON")
        self.assertIn("LIVE MODE", w.windowTitle())
        self.assertIn("Live Mode ON —", w.log_text())
        # export -> mirror setup call
        self.assertEqual(cloud.live_calls[0][0], "export")
        self.assertEqual(len(cloud.refresh_calls), 1)
        self.assertIs(cloud.refresh_calls[0]["registry"], w.registry)
        self.assertIsNotNone(cloud.refresh_calls[0]["export"])
        self.assertEqual(agent.pause_calls, [((), {})])
        # buttons disabled in Live Mode except the Live Mode toggle itself
        for btn in (w.new_db_btn, w.edit_db_btn, w.sync_btn, w.add_cat_btn):
            self.assertFalse(btn.isEnabled(), btn.text())
        self.assertTrue(w.live_btn.isEnabled())
        self.assertTrue(w.scan_entry.isEnabled())
        self.assertTrue(w._live_refresh_timer.isActive())
        # mirror contains cloud rows and not the local-only row
        self.assertEqual(w.db.get(UPC_A)["title"], "Cloud Item")
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 5)
        self.assertEqual(w.db.get(UPC_B)["title"], "Cloud Two")
        self.assertIsNone(w.db.get(UPC_C))
        w.refresh_list()
        self.assertEqual(w.model.rowCount(), 2)
        # local database file was never modified by Live Mode
        local_db = idb.InventoryDB(str(local_path))
        try:
            self.assertEqual(local_db.get(UPC_C)["title"], "Local Only")
            self.assertEqual(local_db.get(UPC_C)["quantity_on_hand"], 7)
            self.assertIsNone(local_db.get(UPC_A))
        finally:
            local_db.close()

        # toggle off restores local registry + DB + controls + title
        w.clear_log()
        self.assertTrue(w._toggle_live_mode())
        self.assertFalse(w.live_mode)
        self.assertIs(w.registry, local_reg)
        self.assertNotIsInstance(w.db, LiveInventoryDB)
        self.assertEqual(Path(w.db_path), local_path)
        self.assertEqual(w.db.get(UPC_C)["quantity_on_hand"], 7)
        self.assertIsNone(w.db.get(UPC_A))
        self.assertEqual(w.live_btn.text(), "Live Mode")
        self.assertNotIn("LIVE MODE", w.windowTitle())
        self.assertFalse(w._live_refresh_timer.isActive())
        for btn in (w.new_db_btn, w.edit_db_btn, w.sync_btn, w.add_cat_btn,
                    w.live_btn):
            self.assertTrue(btn.isEnabled(), btn.text())
        self.assertIn("Live Mode OFF —", w.log_text())
        self.assertEqual(agent.resume_calls, [((), {})])

    def test_live_toggle_requires_configured_cloud_and_reports_setup_errors(self):
        cloud = FakeCloud(url="", token="")
        w = self.make_window(cloud_api=cloud)
        local_reg = w.registry
        self.assertFalse(w._toggle_live_mode())
        self.assertFalse(w.live_mode)
        self.assertIs(w.registry, local_reg)
        self.assertIn("Live Mode needs cloud settings — open Sync Data, enter the "
                      "URL + token, then try again.", w.log_text())
        self.assertEqual(cloud.config_paths, [w.cloud_config_path])
        self.assertEqual(cloud.live_calls, [])

        cloud2 = FakeCloud()
        cloud2.export_error = RuntimeError("cloud down")
        w2 = self.make_window(cloud_api=cloud2)
        self.assertFalse(w2._toggle_live_mode())
        self.assertFalse(w2.live_mode)
        self.assertIn("Live Mode could not reach the cloud database: cloud down",
                      w2.log_text())
        self.assertEqual(cloud2.live_calls[0][0], "export")

        cloud3 = FakeCloud()
        cloud3.refresh_error = RuntimeError("mirror broke")
        w3 = self.make_window(cloud_api=cloud3)
        local3 = w3.registry
        self.assertFalse(w3._toggle_live_mode())
        self.assertFalse(w3.live_mode)
        self.assertIs(w3.registry, local3)
        self.assertIn("Live Mode mirror setup failed: mirror broke", w3.log_text())

    def test_live_process_scan_success_audit_ignored_and_new_audit(self):
        cloud = FakeCloud()
        w, cloud = self.live_setup(cloud)
        new_row = self.cloud_row(UPC_D, "Cloud Scanned", 1, rev=1)
        cloud.live_responses.append({
            "product": new_row, "audit": {"added": False},
            "lookup": {"queued": False}})
        w.clear_log()
        w.process_scan(UPC_D)
        call = cloud.live_calls[-1]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["path"], "/api/inventory/scan")
        self.assertEqual(call["timeout"], 20)
        payload = call["payload"]
        self.assertEqual(payload["db"], "default")
        self.assertEqual(payload["upc"], UPC_D)
        self.assertEqual(payload["quantity_delta"], 1)
        self.assertIs(payload["audit"], False)
        self.assertTrue(payload["op_id"].startswith("scan_"))
        self.assertEqual(payload["base_rev"], 0)
        self.assertNotIn("force", payload)
        self.assertEqual(w.db.get(UPC_D)["title"], "Cloud Scanned")
        self.assertEqual(w.db.get(UPC_D)["quantity_on_hand"], 1)
        w.refresh_list()
        self.assertEqual(w.model.rowCount(), 3)
        self.assertIn(f"{UPC_D}  Cloud Scanned  [live qty 1]", w.log_text())

        # Audit lost tags: existing local mirror item is marked seen without a cloud call
        w.audit_lost_mode = True
        before = len(cloud.live_calls)
        w.clear_log()
        w.process_scan(UPC_A)
        self.assertEqual(len(cloud.live_calls), before)
        self.assertIn(f"{UPC_A}: already in Default — audit lost tags marked as seen "
                      f"(qty unchanged: 5)", w.log_text())
        self.assertIn(UPC_A, w._audit_marks_for()["scanned"])
        self.assertNotIn(UPC_A, w._audit_marks_for()["new"])
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 5)
        # Audit lost tags skips unknown UPCs without a cloud call
        w.clear_log()
        w.process_scan(UPC_E)
        self.assertEqual(len(cloud.live_calls), before)
        self.assertIn(f"{UPC_E}: not in Default — audit lost tags skipped", w.log_text())
        self.assertIsNone(w.db.get(UPC_E))
        w.audit_lost_mode = False

        # Audit product catalog: existing local item ignored without a cloud call
        w.audit_product_mode = True
        before = len(cloud.live_calls)
        scans_before = set(w._audit_marks_for()["scanned"])
        w.clear_log()
        w.process_scan(UPC_A)
        self.assertEqual(len(cloud.live_calls), before)
        self.assertIn(f"{UPC_A}: already in Default — audit product catalog ignored "
                      f"(qty unchanged: 5)", w.log_text())
        self.assertEqual(w._audit_marks_for()["scanned"], scans_before)
        self.assertNotIn(UPC_A, w._audit_marks_for()["new"])
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 5)

        # New UPC -> cloud add; stale-mirror "ignored" response does not mark new
        response_row = self.cloud_row(UPC_E, "Stale Cloud", 4, rev=2)
        cloud.live_responses.append({
            "product": response_row, "audit": {"ignored": True}})
        w.clear_log()
        w.process_scan(UPC_E)
        self.assertIs(cloud.live_calls[-1]["payload"]["audit"], True)
        self.assertIn(f"{UPC_E}: live audit product catalog — already in Default "
                      "(ignored, qty unchanged)", w.log_text())
        self.assertNotIn(UPC_E, w._audit_marks_for()["new"])
        self.assertEqual(w.db.get(UPC_E)["title"], "Stale Cloud")

        cloud.live_responses.append({
            "product": self.cloud_row(UPC_F, "Audit New", 2, rev=0),
            "audit": {"added": True, "forced": False},
            "lookup": {"queued": True}})
        w.clear_log()
        w.process_scan(UPC_F)
        self.assertIn("Live audit product catalog: new UPC added —", w.log_text())
        self.assertIn(f"{UPC_F}  Audit New  [live qty 2] · lookup queued",
                      w.log_text())
        self.assertIn(UPC_F, w._audit_marks_for()["new"])
        self.assertNotIn(UPC_F, w._audit_marks_for()["scanned"])
        self.assertEqual(w.db.get(UPC_F)["title"], "Audit New")
        self.assertTrue(w._live_refresh_timer.isActive())

    def test_live_scan_conflict_keep_force_and_error(self):
        cloud = FakeCloud()
        w, cloud = self.live_setup(cloud)
        conflict_data = {
            "message": "Changed elsewhere",
            "conflict": {"current_rev": 4, "updated_by": "Other Desk"},
            "product": self.cloud_row(UPC_A, "Other Edit", 9, rev=4),
        }
        cloud.live_responses = [FakeCloudConflictError(conflict_data)]
        w._live_show_conflict = lambda data: "keep"
        w.clear_log()
        w.process_scan(UPC_A)
        self.assertIn(f"{UPC_A}: conflict — kept existing/conflicting data from "
                      "Other Desk; scan not applied", w.log_text())
        self.assertEqual(w.db.get(UPC_A)["title"], "Other Edit")
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 9)

        cloud.live_responses = [
            FakeCloudConflictError({"message": "Changed",
                                    "conflict": {"current_rev": 4,
                                                 "updated_by": "Other Desk"}}),
            {"product": self.cloud_row(UPC_A, "Forced Scan", 10, rev=5)},
        ]
        w._live_show_conflict = lambda data: "force"
        w.clear_log()
        before = len(cloud.live_calls)
        w.process_scan(UPC_A)
        self.assertEqual(len(cloud.live_calls), before + 2)
        retry = cloud.live_calls[before + 1]["payload"]
        self.assertIs(retry["force"], True)
        self.assertEqual(retry["base_rev"], 4)
        self.assertEqual(retry["upc"], UPC_A)
        self.assertIn(f"{UPC_A}: conflict — forcing live add/edit (rev 4)",
                      w.log_text())
        self.assertEqual(w.db.get(UPC_A)["title"], "Forced Scan")
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 10)
        self.assertIn(f"{UPC_A}  Forced Scan  [live qty 10]", w.log_text())

        cloud.live_responses = [FakeCloudSyncError("server down")]
        w.clear_log()
        w.process_scan(UPC_A)
        self.assertIn(f"Live Mode scan failed for {UPC_A}: server down — not saved!",
                      w.log_text())
        self.assertEqual(w.db.get(UPC_A)["title"], "Forced Scan")
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 10)

    def test_live_update_set_quantity_notices_and_sync_error(self):
        cloud = FakeCloud()
        w, cloud = self.live_setup(cloud)
        cloud.live_responses.append({
            "product": self.cloud_row(UPC_A, "Live Edited", 5, rev=4,
                                      updated_by="desk"),
            "notices": [{"label": "brand", "field": "brand",
                         "updated_by": "Other Desk"}],
        })
        result = w.db.update_fields(UPC_A, {"title": "Live Edited"})
        call = cloud.live_calls[-1]
        self.assertEqual(call["method"], "PATCH")
        self.assertEqual(call["path"],
                         f"/api/inventory/products/{UPC_A}?db=default")
        self.assertEqual(call["timeout"], 20)
        payload = call["payload"]
        self.assertEqual(payload["title"], "Live Edited")
        self.assertTrue(payload["op_id"].startswith("edit_"))
        self.assertEqual(payload["base_rev"], 3)
        self.assertEqual(payload["base_fields"], {"title": "Cloud Item"})
        self.assertNotIn("force", payload)
        self.assertEqual(result["title"], "Live Edited")
        self.assertEqual(w.db.get(UPC_A)["title"], "Live Edited")
        self.assertEqual(w.db.get(UPC_A)["rev"], 4)
        self.assertIn(f"{UPC_A}: live edit saved (by desk) · also changed elsewhere: "
                      "brand by Other Desk", w.log_text())

        cloud.live_responses.append({
            "product": self.cloud_row(UPC_A, "Live Edited", 9, rev=5)})
        w.db.set_quantity(UPC_A, 9)
        payload = cloud.live_calls[-1]["payload"]
        self.assertEqual(payload["quantity_on_hand"], 9)
        self.assertEqual(payload["base_rev"], 4)
        self.assertEqual(payload["base_fields"], {"quantity_on_hand": 5})
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 9)

        cloud.live_responses = [FakeCloudSyncError("offline")]
        w.clear_log()
        row = w.db.update_fields(UPC_A, {"title": "Nope"})
        self.assertIn(f"Live Mode edit failed for {UPC_A}: offline", w.log_text())
        self.assertEqual(row["title"], "Live Edited")
        self.assertEqual(w.db.get(UPC_A)["title"], "Live Edited")
        self.assertEqual(cloud.live_calls[-1]["payload"]["base_rev"], 5)

    def test_live_update_conflict_keep_safe_all_force_and_retry_error(self):
        cloud = FakeCloud()
        w, cloud = self.live_setup(cloud)
        conflict_data = {
            "message": "Changed",
            "conflict": {"current_rev": 4, "updated_by": "Other Desk"},
            "product": self.cloud_row(UPC_A, "Their Title", 5, rev=4),
            "conflicts": [{"field": "title", "label": "title",
                           "base_value": "Other Title",
                           "current_value": "Their Title",
                           "updated_by": "Other Desk"}],
        }
        # keep: conflicting title kept, safe brand saved via retry PATCH
        cloud.live_responses = [
            FakeCloudConflictError(conflict_data),
            {"product": self.cloud_row(UPC_A, "Their Title", 5, rev=5,
                                       brand="My Brand")},
        ]
        w._live_show_conflict = lambda data: "keep"
        w.clear_log()
        before = len(cloud.live_calls)
        row = w._live_update_fields(UPC_A, {"title": "Mine", "brand": "My Brand"})
        self.assertEqual(len(cloud.live_calls), before + 2)
        first = cloud.live_calls[before]["payload"]
        self.assertEqual(first["title"], "Mine")
        self.assertEqual(first["brand"], "My Brand")
        self.assertEqual(first["base_rev"], 3)
        self.assertEqual(first["base_fields"],
                         {"title": "Cloud Item", "brand": "Cloud Brand"})
        retry = cloud.live_calls[before + 1]["payload"]
        self.assertEqual(retry["brand"], "My Brand")
        self.assertEqual(retry["base_rev"], 4)
        self.assertTrue(retry["op_id"].startswith("edit_"))
        self.assertNotIn("title", retry)
        self.assertEqual(row["title"], "Their Title")
        self.assertEqual(row["brand"], "My Brand")
        self.assertEqual(w.db.get(UPC_A)["title"], "Their Title")
        self.assertEqual(w.db.get(UPC_A)["brand"], "My Brand")
        self.assertIn(f"Live Mode: {UPC_A} — kept existing title (changed by Other "
                      "Desk); saved other fields", w.log_text())

        # keep all-conflicting: only cloud product is mirrored, no retry PATCH
        cloud.live_responses = [FakeCloudConflictError({
            "message": "Changed",
            "conflict": {"current_rev": 6, "updated_by": "Other Desk"},
            "product": self.cloud_row(UPC_A, "Another Title", 5, rev=6),
            "conflicts": [{"field": "title", "label": "title",
                           "base_value": "Mine", "current_value": "Another Title",
                           "updated_by": "Other Desk"}],
        })]
        w.clear_log()
        before = len(cloud.live_calls)
        row = w._live_update_fields(UPC_A, {"title": "Mine"})
        self.assertEqual(len(cloud.live_calls), before + 1)
        self.assertEqual(row["title"], "Another Title")
        self.assertEqual(w.db.get(UPC_A)["title"], "Another Title")
        self.assertIn(f"Live Mode: kept existing title for {UPC_A} "
                      "(changed by Other Desk)", w.log_text())

        # keep with no conflicts list: cloud product replaced local
        cloud.live_responses = [FakeCloudConflictError({
            "message": "Changed",
            "conflict": {"current_rev": 7, "updated_by": "Other Desk"},
            "product": self.cloud_row(UPC_A, "No List Title", 5, rev=7),
        })]
        w.clear_log()
        before = len(cloud.live_calls)
        row = w._live_update_fields(UPC_A, {"title": "Mine"})
        self.assertEqual(len(cloud.live_calls), before + 1)
        self.assertEqual(row["title"], "No List Title")
        self.assertEqual(w.db.get(UPC_A)["title"], "No List Title")
        self.assertIn(f"Live Mode: kept existing data for {UPC_A} "
                      "(changed by Other Desk)", w.log_text())

        # safe retry fails with CloudSyncError -> "other fields not saved"
        cloud.live_responses = [
            FakeCloudConflictError({
                "message": "Changed",
                "conflict": {"current_rev": 8, "updated_by": "Other Desk"},
                "product": self.cloud_row(UPC_A, "Cloud Winner", 5, rev=8),
                "conflicts": [{"field": "title", "label": "title",
                               "base_value": "Mine",
                               "current_value": "Cloud Winner",
                               "updated_by": "Other Desk"}],
            }),
            FakeCloudSyncError("retry failed"),
        ]
        w._live_show_conflict = lambda data: "keep"
        w.clear_log()
        row = w._live_update_fields(UPC_A, {"title": "Mine", "brand": "Brand X"})
        self.assertEqual(row["title"], "Cloud Winner")
        self.assertEqual(w.db.get(UPC_A)["title"], "Cloud Winner")
        self.assertIn("other fields not saved: retry failed", w.log_text())

        # force: retries with force=True + current_rev and logs [forced]
        cloud.live_responses = [
            FakeCloudConflictError({
                "message": "Changed",
                "conflict": {"current_rev": 9, "updated_by": "Other Desk"},
                "product": self.cloud_row(UPC_A, "Conflict Prod", 5, rev=9),
            }),
            {"product": self.cloud_row(UPC_A, "Forced Title", 5, rev=10)},
        ]
        w._live_show_conflict = lambda data: "force"
        w.clear_log()
        before = len(cloud.live_calls)
        row = w._live_update_fields(UPC_A, {"title": "Forced Title"})
        self.assertEqual(len(cloud.live_calls), before + 2)
        forced = cloud.live_calls[before + 1]["payload"]
        self.assertIs(forced["force"], True)
        self.assertEqual(forced["base_rev"], 9)
        self.assertEqual(forced["title"], "Forced Title")
        self.assertNotIn("base_fields", forced)
        self.assertEqual(row["title"], "Forced Title")
        self.assertEqual(w.db.get(UPC_A)["title"], "Forced Title")
        self.assertIn(f"{UPC_A}: live edit saved (by desk) [forced]", w.log_text())

    def test_live_delete_conflict_keep_force_success_and_error(self):
        cloud = FakeCloud()
        w, cloud = self.live_setup(cloud)
        # keep cancels delete and mirrors the other device's product
        cloud.live_responses = [FakeCloudConflictError({
            "message": "Changed",
            "conflict": {"current_rev": 4, "updated_by": "Other Desk"},
            "product": self.cloud_row(UPC_A, "Other Title", 7, rev=4),
        })]
        w._live_show_conflict = lambda data: "keep"
        w.clear_log()
        before = len(cloud.live_calls)
        self.assertFalse(w.db.delete(UPC_A))
        self.assertEqual(len(cloud.live_calls), before + 1)
        call = cloud.live_calls[before]
        self.assertEqual(call["method"], "DELETE")
        self.assertEqual(call["path"],
                         f"/api/inventory/products/{UPC_A}?db=default")
        self.assertEqual(call["payload"]["db"], "default")
        self.assertTrue(call["payload"]["op_id"].startswith("del_"))
        self.assertEqual(call["payload"]["base_rev"], 3)
        self.assertIn(f"Live Mode: delete cancelled for {UPC_A} — kept existing data",
                      w.log_text())
        self.assertEqual(w.db.get(UPC_A)["title"], "Other Title")
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 7)

        # force retries with force=True + current_rev, deletes mirror row
        cloud.live_responses = [
            FakeCloudConflictError({"message": "Changed",
                                    "conflict": {"current_rev": 9,
                                                 "updated_by": "Other Desk"}}),
            {},
        ]
        w._live_show_conflict = lambda data: "force"
        w.clear_log()
        before = len(cloud.live_calls)
        self.assertTrue(w.db.delete(UPC_A))
        self.assertEqual(len(cloud.live_calls), before + 2)
        forced = cloud.live_calls[before + 1]["payload"]
        self.assertIs(forced["force"], True)
        self.assertEqual(forced["base_rev"], 9)
        self.assertIn(f"{UPC_A}: deleted live (cloud) [forced]", w.log_text())
        self.assertIsNone(w.db.get(UPC_A))

        # sync error leaves row intact
        cloud.live_responses = [FakeCloudSyncError("offline")]
        w.clear_log()
        self.assertFalse(w.db.delete(UPC_B))
        self.assertIn(f"Live Mode delete failed for {UPC_B}: offline", w.log_text())
        self.assertIsNotNone(w.db.get(UPC_B))

        # success deletes cloud + mirror
        cloud.live_responses = [{}]
        w.clear_log()
        before = len(cloud.live_calls)
        self.assertTrue(w.db.delete(UPC_B))
        self.assertEqual(len(cloud.live_calls), before + 1)
        call = cloud.live_calls[before]
        self.assertEqual(call["method"], "DELETE")
        self.assertEqual(call["payload"]["base_rev"], 1)
        self.assertNotIn("force", call["payload"])
        self.assertIn(f"{UPC_B}: deleted live (cloud)", w.log_text())
        self.assertIsNone(w.db.get(UPC_B))

    def test_live_relookup_refresh_code_and_refresh_polling(self):
        cloud = FakeCloud()
        w, cloud = self.live_setup(cloud)
        cloud.live_responses = [{
            "product": self.cloud_row(UPC_A, "Relooked", 5, rev=4),
            "lookup": {"found": True, "source": "testdb"}}]
        w.clear_log()
        data = w._live_relookup(UPC_A)
        call = cloud.live_calls[-1]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["path"], "/api/inventory/relookup")
        self.assertEqual(call["timeout"], 30)
        self.assertEqual(call["payload"]["db"], "default")
        self.assertEqual(call["payload"]["upc"], UPC_A)
        self.assertTrue(call["payload"]["op_id"].startswith("relookup_"))
        self.assertIsNotNone(data)
        self.assertIn(f"{UPC_A}: live re-lookup found via testdb", w.log_text())
        self.assertEqual(w.db.get(UPC_A)["title"], "Relooked")

        cloud.live_responses = [{
            "product": self.cloud_row(UPC_A, "Relooked", 5, rev=4),
            "lookup": {"found": False}}]
        w.clear_log()
        w._live_relookup(UPC_A)
        self.assertIn(f"{UPC_A}: live re-lookup found no new match", w.log_text())

        cloud.live_responses = [FakeCloudSyncError("offline")]
        w.clear_log()
        self.assertIsNone(w._live_relookup(UPC_A))
        self.assertIn(f"{UPC_A}: live re-lookup failed: offline", w.log_text())

        # refresh_code + _refresh_selected live branches use the cloud relookup
        cloud.live_responses = [{
            "product": self.cloud_row(UPC_A, "Relooked 2", 6, rev=5),
            "lookup": {"found": True, "source": "chain"}}]
        w.clear_log()
        row = w.refresh_code(UPC_A)
        self.assertEqual(row["title"], "Relooked 2")
        self.assertEqual(row["quantity_on_hand"], 6)
        self.assertIn(f"{UPC_A}: live re-lookup found via chain", w.log_text())

        w.refresh_list()
        w.select_row(UPC_A)
        cloud.live_responses = [{
            "product": self.cloud_row(UPC_A, "Relooked 3", 7, rev=6),
            "lookup": {"found": True, "source": "chain"}}]
        before = len(cloud.live_calls)
        self.assertEqual(w._refresh_selected(), 1)
        self.assertEqual(len(cloud.live_calls), before + 1)
        self.assertEqual(cloud.live_calls[-1]["path"], "/api/inventory/relookup")
        self.assertEqual(w.db.get(UPC_A)["title"], "Relooked 3")

        # polling refresh: live_refresh_mirror result + log + timer reschedule
        cloud.refresh_impl = lambda registry, cfg, export: {
            "changed": 4, "databases": 2}
        w.clear_log()
        before = len(cloud.refresh_calls)
        result = w._start_live_refresh()
        self.assertEqual(result, {"changed": 4, "databases": 2})
        self.assertEqual(len(cloud.refresh_calls), before + 1)
        self.assertIs(cloud.refresh_calls[-1]["registry"], w._live_registry)
        self.assertIs(cloud.refresh_calls[-1]["cfg"], w._live_cfg)
        self.assertIn("Live refresh: 4 cloud row(s) synced (2 databases)",
                      w.log_text())
        self.assertTrue(w._live_refresh_timer.isActive())

        # a resolving conflict / modal pauses polling (no refresh call)
        w._live_resolving = True
        before = len(cloud.refresh_calls)
        self.assertIsNone(w._start_live_refresh())
        self.assertEqual(len(cloud.refresh_calls), before)
        w._live_resolving = False
        self.assertTrue(w._live_refresh_timer.isActive())

        cloud.refresh_error = RuntimeError("refresh boom")
        w.clear_log()
        before = len(cloud.refresh_calls)
        self.assertIsNone(w._start_live_refresh())
        self.assertEqual(len(cloud.refresh_calls), before + 1)
        self.assertIn("Live refresh failed: refresh boom", w.log_text())
        self.assertTrue(w._live_refresh_timer.isActive())

    def test_live_pending_exit_block_agent_stop_and_close_leaves_local_intact(self):
        cloud = FakeCloud()
        w, cloud = self.live_setup(cloud)
        w._live_pending = 2
        w.clear_log()
        self.assertFalse(w._toggle_live_mode())
        self.assertTrue(w.live_mode)
        self.assertIn("Live Mode: 2 live scan(s) still queued — wait for them to "
                      "finish before exiting.", w.log_text())
        w._live_pending = 0
        self.assertTrue(w._toggle_live_mode())
        self.assertFalse(w.live_mode)

        cloud2 = FakeCloud()
        cloud2.export_data = self.default_export()
        close_dir = self.tmp / "live-close-dbs"
        w2 = self.make_window(databases_dir=close_dir, cloud_api=cloud2)
        self.seed_found(w2, UPC_C, title="Local Only", qty=7)
        w2.refresh_list()
        agent = FakeCloudAgent()
        w2.cloud_agent = agent
        self.assertTrue(w2._toggle_live_mode())
        self.assertTrue(w2._live_refresh_timer.isActive())
        w2.prepare_close()
        self.assertFalse(w2._live_refresh_timer.isActive())
        self.assertTrue(w2._db_closed)
        self.assertEqual(agent.stop_calls, [((), {"timeout": 1.5})])
        local_db = idb.InventoryDB(str(close_dir / "default.db"))
        try:
            self.assertEqual(local_db.get(UPC_C)["quantity_on_hand"], 7)
            self.assertIsNone(local_db.get(UPC_A))
        finally:
            local_db.close()

    def test_live_conflict_dialog_contents_and_choices(self):
        data = {
            "message": "Changed on another device",
            "product": {"title": "Milk", "upc": UPC_A, "quantity_on_hand": 7},
            "conflict": {"updated_by": "Other Desk", "expected_rev": 2,
                         "current_rev": 4},
            "conflicts": [{"field": "title", "label": "title",
                           "base_value": "Mine", "current_value": "Theirs",
                           "updated_by": "Other Desk"}],
        }
        dlg = LiveConflictDialog(None, data)
        self.assertEqual(dlg.windowTitle(), "Item changed elsewhere")
        self.assertEqual(dlg.choice, "keep")
        self.assertEqual(dlg.message_label.text(), "Changed on another device")
        bits = dlg.bits_label.text()
        self.assertIn("Milk", bits)
        self.assertIn(f"UPC {UPC_A}", bits)
        self.assertIn("current qty 7", bits)
        self.assertIn("last changed by Other Desk", bits)
        self.assertIn("rev 2 → 4", bits)
        self.assertIsNotNone(dlg.conflicts_label)
        self.assertIn("• title: yours “Mine” · theirs “Theirs” · Other Desk",
                      dlg.conflicts_label.text())
        self.assertEqual(dlg.keep_btn.text(), "Keep existing data")
        self.assertEqual(dlg.force_btn.text(), "Force this add/edit")
        dlg.force_btn.click()
        self.assertEqual(dlg.choice, "force")
        self.assertTrue(dlg._closed)

        dlg2 = LiveConflictDialog(None, {})
        self.assertEqual(dlg2.message_label.text(),
                         "This item was changed on another device.")
        self.assertEqual(dlg2.bits_label.text(), "")
        self.assertIsNone(dlg2.conflicts_label)
        dlg2.keep_btn.click()
        self.assertEqual(dlg2.choice, "keep")
        self.assertTrue(dlg2._closed)

        dlg3 = LiveConflictDialog(None, data)
        dlg3.reject()
        self.assertEqual(dlg3.choice, "keep")
        self.assertTrue(dlg3._closed)
        dlg4 = LiveConflictDialog(None, data)
        dlg4.close()
        self.assertEqual(dlg4.choice, "keep")
        self.assertTrue(dlg4._closed)


class TestNegativeStockFilter(QtInventoryCase):
    def test_negative_stock_status_filter_and_scan_from_negative(self):
        from inventory_qt.models import status_display
        w = self.make_window()
        self.seed_found(w, UPC_A, "Over-sold Snack", qty=2)
        self.seed_found(w, UPC_B, "Normal Snack", qty=4)
        w.db.set_quantity(UPC_A, -3)
        w.refresh_list()
        self.assertEqual(w.filter_chips["negative"].text(), "Negative (1)")
        self.assertEqual(status_display(w.db.get(UPC_A)), "NEGATIVE")
        w.filter_chips["negative"].setChecked(True)
        self.assertEqual([r["upc"] for r in w.model.rows], [UPC_A])
        self.assertEqual(w.model.rows[0]["quantity_on_hand"], -3)
        w.filter_chips["negative"].setChecked(False)
        w.refresh_list()
        self.assertEqual(w.model.rowCount(), 2)
        # +1 from -3 goes to -2 (no jump back to zero)
        w._select_codes([UPC_A])
        self.assertEqual(w._adjust_qty(1), -2)
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], -2)
        # bulk quantity dialog accepts negative values too
        from dialogs import BulkQuantityDialog
        dlg = BulkQuantityDialog(w, 1, initial=-3)
        dlg.spin.setValue(-5)
        self.assertEqual(dlg.quantity(), -5)
        dlg.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
