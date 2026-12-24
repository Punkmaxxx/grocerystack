#!/usr/bin/env python3
"""Offline (Qt offscreen) tests for the final inventory parity gaps:

- Move to: bulk move of selected products to another aisle database
  (dialog, service method, Live Mode path, guards, cloud enqueue)
- Inline Category cell editor (single click, double click, Escape,
  commit, multi-select quick category combo)
- Local-mode CloudAgent wiring (start/poll events/status/refresh,
  SyncedInventoryDB wrapper, exit-time additive merge, Data quality
  cloud enqueue parity)

Run from pyside6-conversion:
    QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s apps/inventory/tests -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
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

from PySide6.QtWidgets import QApplication  # noqa: E402

from suiteqt.theme import apply_theme  # noqa: E402

import app as app_mod  # noqa: E402
from app import ALL_DATABASES_LABEL, InventoryMainWindow  # noqa: E402
from bridge import idb  # noqa: E402
from dialogs import MoveToDatabaseDialog  # noqa: E402

APP = QApplication.instance() or QApplication([])
apply_theme(APP)

UPC_A = "999000000001"
UPC_B = "999000000002"
UPC_C = "999000000003"


class FakeCloudConfig:
    def __init__(self, url="https://cloud.example.invalid", token="tok", path=None):
        self.url = url
        self.token = token
        self.path = path

    @property
    def configured(self):
        return bool(self.url.strip() and self.token.strip())


class FakeCloud:
    DEFAULT_CLOUD_URL = "https://cloud.example.invalid"
    CloudConfig = FakeCloudConfig

    def __init__(self, url="https://cloud.example.invalid", token="tok",
                 merged=None):
        self.url = url
        self.token = token
        self.merged = merged if merged is not None else []
        self.config_paths = []
        self.live_calls = []
        self.live_handler = None

    def load_cloud_config(self, path=None):
        self.config_paths.append(path)
        return FakeCloudConfig(self.url, self.token, path)

    def merge_catalogs(self, registry, cfg, progress=None):
        self.merged.append((registry, cfg))
        return {"op": "merge", "products_added": 0}

    def live_request(self, cfg, method, path, payload=None, timeout=30):
        self.live_calls.append({"method": method, "path": path,
                                "payload": dict(payload or {}), "timeout": timeout})
        if self.live_handler is not None:
            return self.live_handler(cfg, method, path, payload, timeout)
        return {}


class FakeAgent:
    """Injectable SyncedInventoryDB / cloud agent double."""

    def __init__(self):
        self.lock = threading.RLock()
        self.moves = []
        self.edits = []
        self.starts = 0
        self.stops = []
        self.pauses = []
        self.resumes = []

    def start(self):
        self.starts += 1

    def stop(self, timeout=1.5):
        self.stops.append(timeout)

    def pause(self, *args, **kwargs):
        self.pauses.append((args, kwargs))

    def resume(self, *args, **kwargs):
        self.resumes.append((args, kwargs))

    def enqueue_move(self, *args, **kwargs):
        self.moves.append((args, kwargs))

    def enqueue_edit(self, *args, **kwargs):
        self.edits.append((args, kwargs))


class GapsCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="inventory-gaps-test-")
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
        w = InventoryMainWindow(**kwargs)
        self._windows.append(w)
        return w

    def ensure_db(self, *labels: str) -> None:
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        for label in labels:
            reg.open(label).close()

    def seed(self, db_label: str, upc: str, title: str = "Product",
             category: str = "Beverages", qty: int = 1, **extra) -> None:
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        db = reg.open(db_label)
        try:
            info = {"title": title, "brand": "Test Brand", "vendor": "Test Vendor",
                    "category": category, "size": "1 L", "srp": 1.0, "cost": 0.5,
                    "lookup_status": "found"}
            info.update(extra)
            db.record_scan(upc, info, ["seed"], qty, history=False)
        finally:
            db.close()

    def index_for(self, w: InventoryMainWindow, code: str, key: str):
        r_idx = w.model.index_of_key(code)
        c_idx = w._column_index(key)
        self.assertGreaterEqual(r_idx, 0)
        self.assertGreaterEqual(c_idx, 0)
        return w.model.index(r_idx, c_idx)


class TestMoveToDatabase(GapsCase):
    def test_move_selected_to_database_moves_row_and_queues_cloud_move(self):
        self.ensure_db("Default", "Chips")
        self.seed("Default", UPC_A, "Yogurt", category="Dairy", qty=5,
                  shelf_stock=2, back_stock=3)
        w = self.make_window()
        agent = FakeAgent()
        w.cloud_agent = agent
        w.refresh_list()
        before = w.db.get(UPC_A)
        result = w.move_selected_to_database("Chips", codes=[UPC_A])
        self.assertEqual(result, {"moved": 1, "failed": 0, "errors": []})
        self.assertIsNone(w.db.get(UPC_A))
        dest = idb.DatabaseRegistry(base_dir=self.dbdir).open("Chips")
        try:
            row = dest.get(UPC_A)
        finally:
            dest.close()
        self.assertEqual(row["title"], "Yogurt")
        self.assertEqual(row["quantity_on_hand"], 5)
        self.assertEqual(row["shelf_stock"], before["shelf_stock"])
        self.assertEqual(row["back_stock"], before["back_stock"])
        self.assertEqual(row["category"], "Dairy")
        self.assertIn("Moved 1 product(s) from 'Default' to 'Chips'.", w.log_text())
        self.assertEqual(len(agent.moves), 1)
        args, kwargs = agent.moves[0]
        self.assertEqual(args[:3], ("default", "chips", UPC_A))
        self.assertEqual(kwargs["base_rev"], int(before["rev"]))

    def test_move_selected_to_database_refuses_same_unknown_and_all_view(self):
        self.ensure_db("Default", "Chips")
        self.seed("Default", UPC_A, "Yogurt")
        w = self.make_window()
        w.refresh_list()
        for target in ("Default", "Unknown"):
            result = w.move_selected_to_database(target, codes=[UPC_A])
            self.assertEqual(result["moved"], 0)
            self.assertGreaterEqual(result["failed"], 1)
            self.assertIsNotNone(w.db.get(UPC_A))
        w.show_all_databases()
        result = w.move_selected_to_database("Chips", codes=[UPC_A])
        self.assertEqual(result["moved"], 0)
        self.assertIn("All databases is a read-only view — choose one database "
                      "to move products.", w.log_text())

    def test_move_selected_to_database_duplicate_in_destination_keeps_source(self):
        self.ensure_db("Default", "Chips")
        self.seed("Default", UPC_A, "Yogurt")
        self.seed("Chips", UPC_A, "Already Here")
        w = self.make_window()
        w.refresh_list()
        result = w.move_selected_to_database("Chips", codes=[UPC_A])
        self.assertEqual(result["moved"], 0)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(w.db.get(UPC_A)["title"], "Yogurt")
        dest = idb.DatabaseRegistry(base_dir=self.dbdir).open("Chips")
        try:
            self.assertEqual(dest.get(UPC_A)["title"], "Already Here")
        finally:
            dest.close()

    def test_move_selected_to_database_live_mode_posts_move_request(self):
        self.ensure_db("Default", "Chips")
        self.seed("Default", UPC_A, "Yogurt")
        cloud = FakeCloud()
        cloud.live_handler = lambda cfg, method, path, payload, timeout: {
            "product": {"upc": UPC_A, "title": "Yogurt", "lookup_status": "found",
                        "quantity_on_hand": 5, "shelf_stock": 5, "back_stock": 0}}
        w = self.make_window(cloud_api=cloud)
        w.refresh_list()
        w.live_mode = True
        w._live_cfg = FakeCloudConfig()
        w._live_registry = idb.DatabaseRegistry(base_dir=self.tmp / "live-mirror")
        result = w.move_selected_to_database("Chips", codes=[UPC_A])
        self.assertEqual(result["moved"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(len(cloud.live_calls), 1)
        call = cloud.live_calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["path"],
                         f"/api/inventory/products/{UPC_A}/move?db=default")
        self.assertEqual(call["payload"]["from_db"], "default")
        self.assertEqual(call["payload"]["to_db"], "chips")
        self.assertIn("(live).", w.log_text())
        self.assertIsNone(w.db.get(UPC_A))

    def test_move_to_dialog_ui_guards_and_submit(self):
        self.ensure_db("Default", "Chips")
        self.seed("Default", UPC_A, "Yogurt")
        w = self.make_window()
        w.refresh_list()
        w.select_row(UPC_A)
        fake_dlg = mock.MagicMock()
        fake_dlg.exec.return_value = True
        fake_dlg.result = "Chips"

        with mock.patch.object(app_mod, "MoveToDatabaseDialog",
                               return_value=fake_dlg) as cls:
            # route through the service so no real modal loop runs
            with mock.patch.object(w, "move_selected_to_database") as svc:
                dlg = w._move_selected_database()
            self.assertIs(dlg, fake_dlg)
            self.assertEqual(cls.call_args.args[1:], ("Default", ["Chips"], [UPC_A]))
            svc.assert_called_once_with("Chips", [UPC_A])
        # dialog construction and validation
        dlg = MoveToDatabaseDialog(w, "Default", ["Chips", "Dairy"], [UPC_A, UPC_B])
        self.assertEqual(dlg.combo.count(), 2)
        dlg.combo.setCurrentText("Dairy")
        dlg._submit()
        self.assertEqual(dlg.result, "Dairy")
        # no selection logs and returns None
        w.table.clearSelection()
        self.assertIsNone(w._move_selected_database())
        self.assertIn("Select at least one product row first.", w.log_text())


class TestInlineCategoryEditor(GapsCase):
    def test_open_commit_and_escape_inline_editor(self):
        self.seed("Default", UPC_A, "Cola", category="Beverages")
        w = self.make_window()
        w.refresh_list()
        w.select_row(UPC_A)
        combo = w._open_inline_category_editor(UPC_A)
        self.assertIsNotNone(combo)
        self.assertIs(w._cat_editor, combo)
        self.assertEqual(combo.currentText(), "Beverages")
        self.assertGreaterEqual(combo.findText("Milk"), 0)
        combo.setCurrentText("Milk")
        combo.activated.emit(combo.currentIndex())
        self.assertIsNone(w._cat_editor)
        self.assertEqual(w.db.get(UPC_A)["category"], "Milk")
        self.assertIn(f"{UPC_A}: category set to 'Milk'", w.log_text())
        # Escape closes without saving; committing blank clears the category
        combo2 = w._open_inline_category_editor(UPC_A)
        combo2.setCurrentText("Beverages")
        combo2.escaped.emit()
        self.assertIsNone(w._cat_editor)
        self.assertEqual(w.db.get(UPC_A)["category"], "Milk")
        combo3 = w._open_inline_category_editor(UPC_A)
        combo3.setCurrentIndex(0)
        combo3.activated.emit(0)
        self.assertEqual(w.db.get(UPC_A)["category"], "")

    def test_click_and_double_click_routing_on_category_cell(self):
        self.seed("Default", UPC_A, "Cola", category="Beverages")
        w = self.make_window()
        w.refresh_list()
        w.select_row(UPC_A)
        cat_index = self.index_for(w, UPC_A, "category")
        title_index = self.index_for(w, UPC_A, "title")
        # single click on category opens the dropdown
        w._on_table_clicked(cat_index)
        self.assertIsNotNone(w._cat_editor)
        self.assertEqual(w._cat_editor_code, UPC_A)
        # single click elsewhere closes it
        w._on_table_clicked(title_index)
        self.assertIsNone(w._cat_editor)
        # double click category opens the editor (not details)
        with mock.patch.object(w, "show_details") as sd:
            w._on_row_double_clicked(cat_index)
            sd.assert_not_called()
        self.assertIsNotNone(w._cat_editor)
        w._close_inline_category_editor()
        # double click elsewhere still opens product details
        with mock.patch.object(w, "show_details") as sd:
            w._on_row_double_clicked(title_index)
            sd.assert_called_once_with(UPC_A)
        self.assertIsNone(w._cat_editor)
        # refresh closes any open editor
        w._open_inline_category_editor(UPC_A)
        w.refresh_list()
        self.assertIsNone(w._cat_editor)

    def test_inline_editor_blocked_in_all_databases_view(self):
        self.ensure_db("Default", "Dairy")
        self.seed("Default", UPC_A, "Cola")
        self.seed("Dairy", UPC_C, "Milk")
        w = self.make_window()
        w.show_all_databases()
        w.select_row(f"default::{UPC_A}")
        cat_index = w.model.index(0, w._column_index("category"))
        w._on_table_clicked(cat_index)
        self.assertIsNone(w._cat_editor)
        self.assertIsNone(w._open_inline_category_editor(UPC_A))
        self.assertIn("choose one database to edit categories", w.log_text())

    def test_apply_category_combo_updates_all_selected_rows(self):
        self.seed("Default", UPC_A, "Cola", category="Beverages")
        self.seed("Default", UPC_B, "Water", category="Beverages")
        w = self.make_window()
        w.refresh_list()
        w._select_codes([UPC_A, UPC_B], prefer=UPC_A)
        w.table_cat_combo.setCurrentText("Milk")
        w._apply_category_from_selection()
        self.assertEqual(w.db.get(UPC_A)["category"], "Milk")
        self.assertEqual(w.db.get(UPC_B)["category"], "Milk")
        self.assertIn("Moved 2 selected products to category Milk.", w.log_text())
        self.assertEqual(sorted(w.selected_codes()), sorted([UPC_A, UPC_B]))
        invalid = w.set_category_for_codes([UPC_A], "Not A Preset")
        self.assertEqual(invalid, 0)
        self.assertIn("Invalid category 'Not A Preset'; not saved", w.log_text())


class TestCloudAgentWiring(GapsCase):
    def test_init_cloud_agent_wraps_db_starts_and_stops_agent(self):
        self.seed("Default", UPC_A, "Cola")
        cloud = FakeCloud()
        agent = FakeAgent()
        with mock.patch.object(app_mod.ca_mod, "CloudAgent",
                               return_value=agent) as agent_cls:
            w = self.make_window(cloud_api=cloud, sync_background=True,
                                 sync_interval=12.5)
        agent_cls.assert_called_once()
        self.assertIs(w.cloud_agent, agent)
        self.assertEqual(agent_cls.call_args.kwargs["pull_interval"], 12.5)
        self.assertIsInstance(w.db, app_mod.ca_mod.SyncedInventoryDB)
        self.assertEqual(agent.starts, 1)
        self.assertTrue(w._cloud_poll_timer.isActive())
        w.prepare_close()
        self.assertEqual(len(agent.stops), 1)
        self.assertFalse(w._cloud_poll_timer.isActive())

    def test_cloud_events_log_status_refresh_and_poll(self):
        self.seed("Default", UPC_A, "Cola")
        w = self.make_window()
        w._handle_cloud_event({"type": "log", "text": "Cloud sync test log"})
        self.assertIn("Cloud sync test log", w.log_text())
        w._handle_cloud_event({"type": "status", "text": "Cloud sync: on"})
        self.assertEqual(w.cloud_status_text, "Cloud sync: on")
        self.assertEqual(w.cloud_status_label.text(), "Cloud sync: on")
        w._handle_cloud_event({"type": "refresh", "all": True})
        self.assertEqual(w.model.rowCount(), 1)
        w._cloud_events.put({"type": "log", "text": "queued event"})
        w._cloud_events.put({"type": "status", "text": "Cloud sync: synced"})
        w._poll_cloud_events()
        self.assertIn("queued event", w.log_text())
        self.assertEqual(w.cloud_status_label.text(), "Cloud sync: synced")

    def test_exit_cloud_merge_runs_only_for_default_registry(self):
        cloud = FakeCloud()
        # non-default temp registry: prepare_close must not call merge
        w = self.make_window(cloud_api=cloud)
        w.prepare_close()
        self.assertEqual(cloud.merged, [])
        self.assertEqual(cloud.config_paths, [])
        # default registry location under the (patched) app package HERE: merge runs
        fake_repo = self.tmp / "app"
        fake_here = fake_repo / "inventory_qt"
        default_dir = fake_repo / "databases"
        cloud2 = FakeCloud()
        with mock.patch.object(app_mod, "HERE", fake_here):
            w2 = self.make_window(cloud_api=cloud2, databases_dir=default_dir)
            w2.prepare_close()
        self.assertEqual(len(cloud2.merged), 1)
        self.assertIs(cloud2.merged[0][0], w2.registry)

    def test_apply_data_quality_proposals_enqueues_cloud_edit_for_other_db(self):
        self.ensure_db("Default", "Dairy")
        self.seed("Dairy", UPC_C, "Yogurt", category="Dairy", size="")
        w = self.make_window()
        agent = FakeAgent()
        w.cloud_agent = agent
        result = w.apply_data_quality_proposals([{
            "db_slug": "dairy", "upc": UPC_C,
            "fields": {"size": "32 oz"},
        }])
        self.assertEqual(result["applied_rows"], 1)
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(agent.edits), 1)
        args, kwargs = agent.edits[0]
        self.assertEqual(args[:3], ("dairy", UPC_C, {"size": "32 oz"}))
        self.assertEqual(kwargs["base_fields"], {"size": ""})
        dairy = idb.DatabaseRegistry(base_dir=self.dbdir).open("Dairy")
        try:
            self.assertEqual(dairy.get(UPC_C)["size"], "32 oz")
        finally:
            dairy.close()


if __name__ == "__main__":
    unittest.main()
