#!/usr/bin/env python3
"""Offline (Qt offscreen) tests for the PySide6 Data quality & enrichment UI.

Run from pyside6-conversion:
    QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover \\
        -s apps/inventory/tests -p 'test_dq_ui.py' -v

Synthetic temp SQLite databases only; synthetic 999-prefixed GTINs; no network
and no modal ``exec()`` loops (prompts/lookups are injected).
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent
REPO = APP_DIR.parent
for _p in (str(APP_DIR), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtCore import QItemSelectionModel  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from suiteqt.theme import apply_theme  # noqa: E402

from app import InventoryMainWindow  # noqa: E402
from bridge import dq, idb  # noqa: E402
from dq_ui import (  # noqa: E402
    DataQualityDialog,
    EnrichPreviewDialog,
    apply_proposals_fallback,
    gs1_verified_url,
    normalize_lookup_result,
    open_data_quality_dialog,
)

APP = QApplication.instance() or QApplication([])
apply_theme(APP)


def make_gtin(seq8: str) -> str:
    """Valid 12-digit GTIN-12 with synthetic ``999`` prefix + check digit."""
    base11 = ("999" + str(seq8))[:11].ljust(11, "0")
    total = sum(int(ch) * (3 if i % 2 == 0 else 1)
                for i, ch in enumerate(reversed(base11)))
    return base11 + str((10 - total % 10) % 10)


def invalid_gtin(seq8: str) -> str:
    good = make_gtin(seq8)
    return good[:-1] + str((int(good[-1]) + 1) % 10)


UPC_A = make_gtin("00000001")
UPC_B = make_gtin("00000002")
UPC_C = make_gtin("00000003")
UPC_D = make_gtin("00000004")
UPC_E = make_gtin("00000005")
UPC_F = make_gtin("00000006")
UPC_G = make_gtin("00000007")
UPC_BAD = invalid_gtin("00000008")
UPC_BAD2 = invalid_gtin("00000009")


class FakeWorkflowClient:
    """No-network workflow client double (no identity -> unrestricted local)."""

    def __init__(self):
        self.identity = None
        self.signed_in = False
        self.last_error = ""

    def logout(self):
        self.identity = None
        self.signed_in = False


class FakeCloudAgent:
    def __init__(self):
        self.deletes = []
        self.moves = []
        self.edits = []

    def enqueue_delete(self, slug, upc):
        self.deletes.append((slug, upc))

    def enqueue_move(self, src_slug, dest_slug, upc, base_rev=0):
        self.moves.append((src_slug, dest_slug, upc, base_rev))

    def enqueue_edit(self, slug, upc, fields, base_fields=None):
        self.edits.append((slug, upc, dict(fields), dict(base_fields or {})))


class DqUiCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="dq-ui-test-")
        self.tmp = Path(self._tmp.name)
        self.dbdir = self.tmp / "databases"
        self._windows: list[InventoryMainWindow] = []
        self._dialogs = []

    def tearDown(self):
        for d in self._dialogs:
            try:
                d.close()
                d.deleteLater()
            except Exception:
                pass
        for w in self._windows:
            dlg = getattr(w, "_data_quality_dialog", None)
            if dlg is not None:
                try:
                    dlg.close()
                    dlg.deleteLater()
                except Exception:
                    pass
            try:
                w.prepare_close()
                APP.removeEventFilter(w.scan_filter)
                w.close()
            except Exception:
                pass
        APP.processEvents()
        self._tmp.cleanup()

    # -- helpers ----------------------------------------------------------
    def make_window(self, **kwargs) -> InventoryMainWindow:
        kwargs.setdefault("databases_dir", self.dbdir)
        kwargs.setdefault("workflow_state_path", self.tmp / "workflow-session.json")
        kwargs.setdefault("cloud_config_path", self.tmp / "cloud-sync.json")
        kwargs.setdefault("workflow_client", FakeWorkflowClient())
        kwargs.setdefault("offline", True)
        w = InventoryMainWindow(**kwargs)
        self._windows.append(w)
        return w

    def track(self, dlg):
        self._dialogs.append(dlg)
        return dlg

    def open_dialog(self, w: InventoryMainWindow, **kwargs) -> DataQualityDialog:
        dlg = DataQualityDialog(w, w, **kwargs)
        return self.track(dlg)

    def open_aisle(self, label: str):
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        return reg.open(label)

    def create_aisle(self, label: str) -> None:
        db = self.open_aisle(label)
        db.close()

    def seed_in(self, label: str, upc: str, title: str = "Test Product",
                qty: int = 1, **info) -> dict:
        base = {
            "title": title, "brand": "Test Brand", "vendor": "Test Vendor",
            "category": "Beverages", "size": "1 L", "srp": 1.0,
            "cost": 0.5, "lookup_status": "found",
        }
        base.update(info)
        db = self.open_aisle(label)
        try:
            return db.record_scan(upc, base, ["seed"], qty, history=False)
        finally:
            db.close()

    @staticmethod
    def seed_current(w: InventoryMainWindow, upc: str, title: str = "Test Product",
                     qty: int = 1, **info) -> dict:
        base = {
            "title": title, "brand": "Test Brand", "vendor": "Test Vendor",
            "category": "Beverages", "size": "1 L", "srp": 1.0,
            "cost": 0.5, "lookup_status": "found",
        }
        base.update(info)
        return w.db.record_scan(upc, base, ["seed"], qty, history=False)

    @staticmethod
    def select_rows(table, rows: list[int]) -> None:
        sel = table.selectionModel()
        sel.clearSelection()
        for r in rows:
            sel.select(table.model().index(r, 0),
                       QItemSelectionModel.SelectionFlag.Select
                       | QItemSelectionModel.SelectionFlag.Rows)

    @staticmethod
    def select_row(table, row: int) -> None:
        table.selectRow(row)

    @staticmethod
    def dup_index(dlg: DataQualityDialog, upc: str, slug: str) -> int:
        return next(i for i, e in enumerate(dlg._dup_rows)
                    if e["row"]["upc"] == upc and e["row"]["db_slug"] == slug)

    @staticmethod
    def missing_index(dlg: DataQualityDialog, upc: str, slug: str) -> int:
        return next(i for i, e in enumerate(dlg._missing_rows)
                    if e["row"]["upc"] == upc and e["row"]["db_slug"] == slug)

    def wait_until(self, predicate, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            APP.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        APP.processEvents()
        return bool(predicate())


# ── Report summary / tabs / search ────────────────────────────────────
class TestReportTabs(DqUiCase):
    def _seed_report(self, w):
        # Default: duplicate Milk with empty vendor/cost, invalid GTIN, missing category.
        self.seed_current(w, UPC_A, "Milk", qty=2, vendor="", cost=None)
        self.seed_current(w, UPC_BAD, "Bad Code", vendor="Vendor X")
        self.seed_current(w, UPC_C, "Cereal", category="")
        # Dairy aisle: same UPC with full data.
        self.seed_in("Dairy", UPC_A, "Milk", qty=3, vendor="Dairy Co",
                     cost=1.25, category="Milk")
        w.refresh_list()

    def test_report_summary_tabs_and_tables_populate(self):
        w = self.make_window()
        self._seed_report(w)
        dlg = self.open_dialog(w)
        self.assertFalse(dlg.isModal())
        self.assertEqual(dlg.tabs.count(), 3)
        self.assertEqual([dlg.tabs.tabText(i) for i in range(3)],
                         ["Duplicates", "Missing fields", "GS1 validation"])
        summary = dlg.summary_label.text()
        self.assertIn("4 products in 2 databases", summary)
        self.assertIn("1 duplicate UPC group(s) (2 rows)", summary)
        # Counts directly from analysis for exactness.
        s = dlg.analysis["summary"]
        self.assertEqual(s["duplicate_groups"], 1)
        self.assertEqual(s["duplicate_rows"], 2)
        self.assertEqual(s["invalid_gtins"], 1)
        self.assertIn(
            f"missing vendor {s['missing']['vendor']}, cost {s['missing']['cost']}, "
            f"category {s['missing']['category']}", summary)
        self.assertIn("invalid GS1 1", summary)

        self.assertEqual(dlg.dup_model.rowCount(), 2)
        self.assertEqual(len(dlg._dup_rows), 2)
        # Rows sorted by database label: Dairy (keeper default) then Default.
        self.assertEqual([e["row"]["db_slug"] for e in dlg._dup_rows],
                         ["dairy", "default"])
        self.assertTrue(dlg._dup_rows[0]["is_keeper"])
        self.assertEqual(dlg.dup_model.rows[0]["keeper_text"], "★ keeper")
        self.assertEqual(dlg.dup_model.rows[1]["keeper_text"], "")
        self.assertIn("duplicate group(s)", dlg.dup_status.text())

        # Missing tab: Milk(default) has vendor+cost; Cereal(default) category.
        missing = {(e["row"]["db_slug"], e["row"]["upc"]): e["missing"]
                   for e in dlg._missing_rows}
        self.assertEqual(missing[("default", UPC_A)], ["vendor", "cost"])
        self.assertEqual(missing[("default", UPC_C)], ["category"])
        self.assertEqual(dlg.missing_model.rowCount(), len(dlg._missing_rows))
        milk_row = dlg.missing_model.rows[
            self.missing_index(dlg, UPC_A, "default")]
        self.assertEqual(milk_row["missing_text"], "Vendor, Cost")
        self.assertIn("product(s)", dlg.missing_status.text())

        # GS1 tab: invalid check digit.
        self.assertEqual(dlg.gs1_model.rowCount(), 1)
        self.assertEqual(dlg._invalid_rows[0]["row"]["upc"], UPC_BAD)
        gs1_row = dlg.gs1_model.rows[0]
        self.assertIn("check digit mismatch", gs1_row["issue_text"])
        self.assertTrue(gs1_row["expected_text"].isdigit())
        self.assertIn("1 invalid GS1 code(s)", dlg.gs1_status.text())

    def test_search_filters_all_tabs_and_reload(self):
        w = self.make_window()
        self._seed_report(w)
        dlg = self.open_dialog(w)
        dlg.set_search_query("milk")
        self.assertEqual(dlg.dup_model.rowCount(), 2)  # group title Milk
        self.assertEqual([e["row"]["upc"] for e in dlg._missing_rows], [UPC_A])
        self.assertEqual(dlg.gs1_model.rowCount(), 0)

        dlg.set_search_query("dairy")
        self.assertEqual(dlg.dup_model.rowCount(), 1)
        self.assertEqual(dlg._dup_rows[0]["row"]["db_slug"], "dairy")
        self.assertEqual(dlg.missing_model.rowCount(), 0)
        self.assertEqual(dlg.gs1_model.rowCount(), 0)

        dlg.set_search_query("bad")
        self.assertEqual(dlg.dup_model.rowCount(), 0)
        self.assertEqual(dlg.missing_model.rowCount(), 0)
        self.assertEqual(dlg.gs1_model.rowCount(), 1)

        dlg.set_search_query("")
        self.assertEqual(dlg.dup_model.rowCount(), 2)
        self.assertEqual(dlg.missing_model.rowCount(), 2)
        self.assertEqual(dlg.gs1_model.rowCount(), 1)

        # External DB change picked up by reload_report (Refresh report).
        self.seed_current(w, UPC_D, "New Product")
        report = dlg.reload_report()
        self.assertEqual(report["summary"]["products"], 5)
        self.assertIn("5 products", dlg.summary_label.text())

    def test_open_data_quality_dialog_reuses_and_raises(self):
        w = self.make_window()
        d1 = open_data_quality_dialog(w)
        self.assertIsInstance(d1, DataQualityDialog)
        self.assertIs(w._data_quality_dialog, d1)
        self.assertFalse(d1.isModal())
        self.assertTrue(d1.isVisible())
        d2 = open_data_quality_dialog(w)
        self.assertIs(d2, d1)
        d1.hide()
        d3 = open_data_quality_dialog(w, parent=w)
        self.assertIs(d3, d1)
        self.assertTrue(d1.isVisible())


# ── Duplicates tab ────────────────────────────────────────────────────
class TestDuplicates(DqUiCase):
    def test_keeper_default_and_set_selected_keeper(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk", vendor="", cost=None)
        self.seed_in("Dairy", UPC_A, "Milk")
        w.refresh_list()
        dlg = self.open_dialog(w)
        # Buttons disabled with no selection.
        for btn in (dlg.dup_open_btn, dlg.dup_keeper_btn, dlg.dup_fill_btn,
                    dlg.dup_move_btn, dlg.dup_delete_btn):
            self.assertFalse(btn.isEnabled())
        idx = self.dup_index(dlg, UPC_A, "default")
        dlg.dup_table.selectRow(idx)
        self.assertTrue(dlg.dup_fill_btn.isEnabled())
        keeper = dlg.set_selected_keeper()
        self.assertEqual(keeper, "default")
        self.assertEqual(dlg.keepers[UPC_A], "default")
        marks = {e["row"]["db_slug"]: e["is_keeper"] for e in dlg._dup_rows}
        self.assertTrue(marks["default"])
        self.assertFalse(marks["dairy"])
        self.assertIn(f"Keeper for {UPC_A} = Default", dlg.dup_status.text())
        # Selection follows the same row after repopulating.
        self.assertEqual(dlg._selected_dup_entry()["row"]["db_slug"], "default")

    def test_keeper_default_prefers_aisle_over_default(self):
        w = self.make_window()
        # Default has the richer row and sorts before Produce, but Produce is the aisle.
        self.seed_current(w, UPC_A, "Rich Default", qty=9)
        self.seed_in("Produce", UPC_A, title="", qty=0, brand="", vendor="",
                     category="", size="", srp=None, cost=None, lookup_status="not_found")
        w.refresh_list()
        dlg = self.open_dialog(w)
        marks = {e["row"]["db_slug"]: e["is_keeper"] for e in dlg._dup_rows}
        self.assertTrue(marks["produce"])
        self.assertFalse(marks["default"])
        produce_row = next(r for r in dlg.dup_model.rows if r["db_label"] == "Produce")
        default_row = next(r for r in dlg.dup_model.rows if r["db_label"] == "Default")
        self.assertEqual(produce_row["keeper_text"], "★ keeper")
        self.assertEqual(default_row["keeper_text"], "")

    def test_remove_selected_duplicates_deletes_multiple_rows_at_once(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk")
        self.seed_in("Dairy", UPC_A, "Dairy Milk")
        self.seed_current(w, UPC_B, "Bread")
        self.seed_in("Baking", UPC_B, "Baking Bread")
        w.refresh_list()
        prompts = []
        dlg = self.open_dialog(w)
        dlg.confirm_fn = lambda title, text: (prompts.append((title, text)) or True)
        rows = [self.dup_index(dlg, UPC_A, "default"),
                self.dup_index(dlg, UPC_B, "default")]
        self.select_rows(dlg.dup_table, rows)
        APP.processEvents()
        self.assertTrue(dlg.dup_delete_btn.isEnabled())
        self.assertFalse(dlg.dup_keeper_btn.isEnabled())
        self.assertFalse(dlg.dup_open_btn.isEnabled())
        res = dlg.remove_selected_duplicate()
        self.assertEqual(res["count"], 2)
        self.assertEqual(set(res["removed"]), {UPC_A, UPC_B})
        self.assertEqual(set(res["db_slugs"]), {"default"})
        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0][0], "Remove duplicate products")
        self.assertIn("2 selected duplicate", prompts[0][1])
        self.assertIsNone(w.db.get(UPC_A))
        self.assertIsNone(w.db.get(UPC_B))
        for label, upc in (("Dairy", UPC_A), ("Baking", UPC_B)):
            aisle = self.open_aisle(label)
            try:
                self.assertIsNotNone(aisle.get(upc))
            finally:
                aisle.close()
        self.assertEqual(len(dlg.analysis["duplicates"]), 0)
        self.assertFalse(dlg.dup_delete_btn.isEnabled())

    def test_fill_from_keeper_writes_only_empty_fields_and_logs_history(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk", vendor="", cost=None, category="",
                          brand="Keep Brand", srp=1.5, size="")
        self.seed_in("Dairy", UPC_A, "Dairy Milk", vendor="Dairy Co", cost=1.25,
                     category="Milk", brand="Dairy Brand", size="1 L", srp=2.0)
        w.refresh_list()
        dlg = self.open_dialog(w)
        self.assertEqual(dlg.keepers.get(UPC_A), None)  # default keeper unused until needed
        idx = self.dup_index(dlg, UPC_A, "default")
        dlg.dup_table.selectRow(idx)
        preview = dlg.fill_from_keeper()
        self.assertIsInstance(preview, EnrichPreviewDialog)
        self.assertFalse(preview.isModal())
        self.assertIs(dlg._enrich_dialog, preview)
        self.assertIn(f"Fill from keeper — {UPC_A}", preview.windowTitle())
        self.assertEqual(preview.source_combo.currentText(), "cross-aisle")
        self.assertEqual(preview.source_slug, "dairy")
        self.assertEqual(preview.target_keys, {("default", UPC_A)})
        self.assertTrue(preview.proposals)
        prop = preview.proposals[0]
        self.assertEqual(prop["db_slug"], "default")
        self.assertEqual(prop["upc"], UPC_A)
        # Milk's existing title/brand/srp are not proposed; empty fields are.
        self.assertNotIn("title", prop["fields"])
        self.assertNotIn("brand", prop["fields"])
        self.assertNotIn("srp", prop["fields"])
        self.assertEqual(prop["fields"]["vendor"], "Dairy Co")
        self.assertEqual(prop["fields"]["cost"], 1.25)
        self.assertEqual(prop["fields"]["category"], "Milk")
        self.assertEqual(prop["fields"]["size"], "1 L")
        self.assertEqual(preview.apply_btn.text(), "Apply selected (1)")
        res = preview.apply_selected()
        self.assertEqual(res["applied_rows"], 1)
        self.assertEqual(res["applied_fields"], 4)
        self.assertEqual(res["errors"], [])
        row = w.db.get(UPC_A)
        self.assertEqual(row["vendor"], "Dairy Co")
        self.assertAlmostEqual(row["cost"], 1.25)
        self.assertEqual(row["category"], "Milk")
        self.assertEqual(row["size"], "1 L")
        # Existing values preserved.
        self.assertEqual(row["title"], "Milk")
        self.assertEqual(row["brand"], "Keep Brand")
        self.assertAlmostEqual(row["srp"], 1.5)
        # Edit history preserved (Undo).
        edits = w.db.recent_edits(limit=5)
        self.assertTrue(any(e["target"] == UPC_A and e["action"] == "edit"
                            for e in edits))
        # Parent report refreshed after apply: Default no longer missing vendor/cost.
        self.assertIn("missing vendor 0, cost 0, category 0",
                      dlg.summary_label.text())
        # Re-running fill from keeper finds nothing left to fill.
        dlg.dup_table.selectRow(self.dup_index(dlg, UPC_A, "default"))
        self.assertIsNone(dlg.fill_from_keeper())
        self.assertEqual(dlg.last_message["text"],
                         "No empty fields can be filled from the selected keeper.")

    def test_fill_from_keeper_recheck_skips_stale_values(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk", vendor="", cost=None)
        self.seed_in("Dairy", UPC_A, "Milk", vendor="Dairy Co", cost=1.25)
        w.refresh_list()
        dlg = self.open_dialog(w)
        dlg.dup_table.selectRow(self.dup_index(dlg, UPC_A, "default"))
        preview = dlg.fill_from_keeper()
        self.assertEqual(len(preview.proposals), 1)
        # Another employee fills vendor before Apply: recheck must skip it.
        w.db.update_fields(UPC_A, {"vendor": "Late Vendor"}, history=False)
        res = preview.apply_selected()
        self.assertEqual(res["applied_rows"], 1)
        self.assertEqual(res["applied_fields"], 1)  # only cost still empty
        row = w.db.get(UPC_A)
        self.assertEqual(row["vendor"], "Late Vendor")  # never overwritten
        self.assertAlmostEqual(row["cost"], 1.25)
        # Applying the same stale proposal again skips everything.
        res2 = w.apply_data_quality_proposals(preview.proposals,
                                             allowed_categories=[])
        self.assertEqual(res2["applied_rows"], 0)
        self.assertGreaterEqual(res2["skipped"], 1)

    def test_move_duplicate_to_aisle_success_and_same_aisle_guard(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk")
        self.seed_in("Spice", UPC_A, "Milk Spice", qty=4)
        self.create_aisle("Freezer")
        w.refresh_list()
        dlg = self.open_dialog(w)
        dlg.dup_table.selectRow(self.dup_index(dlg, UPC_A, "spice"))
        # Same-database move is rejected with no DB changes.
        self.assertIsNone(dlg.move_duplicate_to("Spice"))
        self.assertEqual(dlg.last_message["kind"], "error")
        self.assertIn("different destination", dlg.last_message["text"].lower())
        res = dlg.move_duplicate_to("Freezer")
        self.assertEqual(res, {"ok": True, "upc": UPC_A, "from": "spice",
                               "to": "freezer"})
        spice = self.open_aisle("Spice")
        try:
            self.assertIsNone(spice.get(UPC_A))
        finally:
            spice.close()
        freezer = self.open_aisle("Freezer")
        try:
            moved = freezer.get(UPC_A)
            self.assertIsNotNone(moved)
            self.assertEqual(moved["title"], "Milk Spice")
            self.assertEqual(moved["quantity_on_hand"], 4)
        finally:
            freezer.close()
        self.assertIn(f"Data quality: moved {UPC_A} from 'Spice' to 'Freezer'.",
                      w.log_text())
        # Report refreshed and now lists the Freezer copy in the duplicate group.
        slugs = {e["row"]["db_slug"] for e in dlg._dup_rows}
        self.assertEqual(slugs, {"default", "freezer"})

    def test_move_duplicate_destination_conflict_is_safe(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk")
        self.seed_in("Spice", UPC_A, "Spice Milk")
        self.seed_in("Freezer", UPC_A, "Freezer Milk")
        w.refresh_list()
        dlg = self.open_dialog(w)
        dlg.dup_table.selectRow(self.dup_index(dlg, UPC_A, "spice"))
        res = dlg.move_duplicate_to("Freezer")
        self.assertIsNone(res)
        self.assertEqual(dlg.last_message["kind"], "error")
        self.assertIn("already exists in destination database",
                      dlg.last_message["text"])
        spice = self.open_aisle("Spice")
        freezer = self.open_aisle("Freezer")
        try:
            self.assertIsNotNone(spice.get(UPC_A))  # source untouched
            self.assertEqual(freezer.get(UPC_A)["title"], "Freezer Milk")
        finally:
            spice.close()
            freezer.close()
        self.assertIn(f"Data quality move failed for {UPC_A}:", w.log_text())

    def test_move_selected_ui_injected_choose_and_cloud_queue(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk")
        self.seed_in("Dairy", UPC_A, "Dairy Milk")
        self.create_aisle("Spice")
        w.refresh_list()
        agent = FakeCloudAgent()
        w.cloud_agent = agent
        calls = []

        def fake_choose(prompt, items):
            calls.append((prompt, list(items)))
            return "Spice"

        dlg = self.open_dialog(w, choose=fake_choose)
        dlg.dup_table.selectRow(self.dup_index(dlg, UPC_A, "default"))
        res = dlg.move_selected_duplicate_ui()
        self.assertEqual(res["to"], "spice")
        self.assertEqual(len(calls), 1)
        prompt, items = calls[0]
        self.assertIn(UPC_A, prompt)
        self.assertIn("Dairy", items)
        self.assertIn("Spice", items)
        self.assertNotIn("Default", items)
        self.assertEqual(agent.moves, [("default", "spice", UPC_A, 0)])
        self.assertEqual(w.db.get(UPC_A), None)
        # Cancelled choice does nothing.
        dlg.choose_fn = lambda prompt, items: None
        self.assertIsNone(dlg.move_selected_duplicate_ui())

    def test_remove_duplicate_confirm_cancel_accept_and_log(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk")
        self.seed_in("Dairy", UPC_A, "Dairy Milk")
        w.refresh_list()
        prompts = []
        dlg = self.open_dialog(w)
        dlg.confirm_fn = lambda title, text: (prompts.append((title, text)) or False)
        dlg.dup_table.selectRow(self.dup_index(dlg, UPC_A, "default"))
        self.assertIsNone(dlg.remove_selected_duplicate())
        self.assertEqual(prompts[0][0], "Remove duplicate product")
        self.assertIn("Default", prompts[0][1])
        self.assertIsNotNone(w.db.get(UPC_A))  # cancelled -> kept
        self.assertNotIn("removed duplicate", w.log_text())
        # Accept: only the selected duplicate row is removed.
        dlg.confirm_fn = lambda title, text: True
        res = dlg.remove_selected_duplicate()
        self.assertEqual(res, {"ok": True, "removed": UPC_A, "db_slug": "default"})
        self.assertIsNone(w.db.get(UPC_A))
        dairy = self.open_aisle("Dairy")
        try:
            self.assertIsNotNone(dairy.get(UPC_A))  # other copy untouched
        finally:
            dairy.close()
        self.assertIn(f"Data quality: removed duplicate {UPC_A} from 'Default'.",
                      w.log_text())
        self.assertEqual(len(dlg.analysis["duplicates"]), 0)
        self.assertEqual(dlg.dup_model.rowCount(), 0)
        self.assertFalse(dlg.dup_delete_btn.isEnabled())
        # Removing a stale entry (already gone) returns None and reloads cleanly.
        stale = {"row": {"db_slug": "default", "upc": UPC_A, "db_label": "Default",
                         "title": "Milk"}}
        self.assertIsNone(dlg.remove_duplicate(entry=stale, confirm=False))

    def test_remove_non_current_duplicate_queues_cloud_delete(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk")
        self.seed_in("Dairy", UPC_A, "Dairy Milk")
        w.refresh_list()
        agent = FakeCloudAgent()
        w.cloud_agent = agent
        dlg = self.open_dialog(w)
        dlg.dup_table.selectRow(self.dup_index(dlg, UPC_A, "dairy"))
        res = dlg.remove_duplicate(confirm=False)
        self.assertEqual(res["db_slug"], "dairy")
        self.assertEqual(agent.deletes, [("dairy", UPC_A)])
        self.assertIn(f"Data quality: removed duplicate {UPC_A} from 'Dairy'.",
                      w.log_text())
        self.assertIsNotNone(w.db.get(UPC_A))  # current DB copy remains
        dairy = self.open_aisle("Dairy")
        try:
            self.assertIsNone(dairy.get(UPC_A))
            edits = dairy.recent_edits(limit=5)
            self.assertTrue(any(e["action"] == "delete" and e["target"] == UPC_A
                                for e in edits))
        finally:
            dairy.close()


# ── Missing fields tab ────────────────────────────────────────────────
class TestMissingTab(DqUiCase):
    def test_missing_filter_selection_open_and_enrich_selected(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk", vendor="", cost=None)
        self.seed_current(w, UPC_B, "Crackers", category="")
        self.seed_in("Dairy", UPC_C, "Cheese", cost=None)
        w.refresh_list()
        dlg = self.open_dialog(w)
        self.assertEqual(dlg.missing_model.rowCount(), 3)
        # Field filter.
        dlg.set_missing_field("cost")
        self.assertEqual({e["row"]["upc"] for e in dlg._missing_rows},
                         {UPC_A, UPC_C})
        dlg.set_missing_field("category")
        self.assertEqual([e["row"]["upc"] for e in dlg._missing_rows], [UPC_B])
        dlg.set_missing_field("All")
        self.assertEqual(dlg.missing_model.rowCount(), 3)
        # Select two rows and open the bulk-enrich preview for just those.
        i_milk = self.missing_index(dlg, UPC_A, "default")
        i_crack = self.missing_index(dlg, UPC_B, "default")
        self.select_rows(dlg.missing_table, [i_milk, i_crack])
        self.assertEqual(len(dlg._selected_missing_entries()), 2)
        preview = dlg.enrich_selected_missing()
        self.assertIsNotNone(preview)
        self.assertEqual(preview.target_keys,
                         {("default", UPC_A), ("default", UPC_B)})
        self.assertIn("2 selected product(s)", preview.windowTitle())
        # Fields chosen = union of missing fields of the selection.
        self.assertTrue(preview.field_checks["vendor"].isChecked())
        self.assertTrue(preview.field_checks["cost"].isChecked())
        self.assertTrue(preview.field_checks["category"].isChecked())
        self.assertFalse(preview.field_checks["srp"].isChecked())
        # Open product switches to the row's aisle.
        i_dairy = self.missing_index(dlg, UPC_C, "dairy")
        self.select_rows(dlg.missing_table, [i_dairy])
        product = dlg.open_selected_missing()
        self.assertIsNotNone(product)
        self.assertEqual(product["upc"], UPC_C)
        self.assertEqual(w.label, "Dairy")
        self.assertIn(f"Opened product {UPC_C} in 'Dairy'.", w.log_text())
        # No selection -> notice, no preview.
        self.select_rows(dlg.missing_table, [])
        self.assertIsNone(dlg.enrich_selected_missing())
        self.assertEqual(dlg.last_message["text"],
                         "Select one or more rows to enrich first.")

    def test_bulk_enrich_all_opens_preview_with_target_rows(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk", vendor="", cost=None)
        self.seed_in("Dairy", UPC_C, "Cheese", category="")
        w.refresh_list()
        dlg = self.open_dialog(w)
        dlg.missing_enrich_all_btn.click()
        preview = dlg._enrich_dialog
        self.assertIsInstance(preview, EnrichPreviewDialog)
        self.assertEqual(preview.windowTitle(), "Bulk enrichment preview")
        self.assertEqual(preview.target_keys,
                         {("default", UPC_A), ("dairy", UPC_C)})
        self.assertEqual(preview._selected_fields(), list(dq.MISSING_FIELDS))
        self.assertEqual(preview._selected_scope_slugs(), None)
        # Header "Bulk enrichment…" with no target rows keeps every row in scope.
        preview.close()
        preview2 = dlg.open_enrichment()
        self.assertIsNone(preview2.target_keys)
        self.assertEqual(preview2._selected_fields(), list(dq.MISSING_FIELDS))
        self.assertEqual(preview2.status_label.text(),
                         "Choose source/fields/scope, then Preview.")


# ── Enrichment preview ────────────────────────────────────────────────
class TestEnrichPreview(DqUiCase):
    def _cross_aisle_setup(self, w):
        self.seed_current(w, UPC_A, "Milk", vendor="", cost=None, category="")
        self.seed_in("Dairy", UPC_A, "Milk", vendor="Dairy Co", cost=1.25,
                     category="Milk")
        w.refresh_list()

    def test_cross_aisle_preview_apply_only_empty_scope_and_selection(self):
        w = self.make_window()
        self._cross_aisle_setup(w)
        dlg = self.open_dialog(w)
        preview = self.track(EnrichPreviewDialog(
            dlg, w, dlg.rows, source="cross-aisle", fields=["vendor", "cost"],
            target_keys={("default", UPC_A)}))
        self.assertFalse(preview.isModal())
        self.assertEqual(preview._selected_fields(), ["vendor", "cost"])
        proposals = preview.run_preview(background=False)
        self.assertEqual(len(proposals), 1)
        prop = proposals[0]
        self.assertEqual(prop["db_slug"], "default")
        self.assertEqual(set(prop["fields"]), {"vendor", "cost"})
        self.assertNotIn("category", prop["fields"])  # not selected
        self.assertIn("Would fill", preview.preview_model.columns[3].label)
        self.assertIn("Vendor", preview.preview_model.rows[0]["fills"])
        self.assertEqual(preview.apply_btn.text(), "Apply selected (1)")
        # Clear selection disables apply; selecting all re-enables.
        preview.clear_selection()
        self.assertEqual(preview.apply_btn.text(), "Apply selected (0)")
        self.assertFalse(preview.apply_btn.isEnabled())
        self.assertIsNone(preview.apply_selected())
        preview.select_all()
        self.assertEqual(preview.apply_btn.text(), "Apply selected (1)")
        res = preview.apply_selected()
        self.assertEqual(res["applied_rows"], 1)
        self.assertEqual(res["applied_fields"], 2)
        row = w.db.get(UPC_A)
        self.assertEqual(row["vendor"], "Dairy Co")
        self.assertAlmostEqual(row["cost"], 1.25)
        self.assertEqual(row["category"], "")  # untouched (field not selected)
        self.assertIn("Applied 1 row(s), 2 empty field(s) filled",
                      preview.status_label.text())
        # Parent report refreshed: missing vendor/cost counts drop to 0.
        self.assertIn("missing vendor 0, cost 0, category 1",
                      dlg.summary_label.text())
        # Re-preview on the same (stale snapshot) dialog still proposes; a fresh
        # preview rebuilt from the owner's refreshed report finds nothing left.
        proposals2 = preview.run_preview(background=False)
        self.assertEqual(len(proposals2), 1)
        fresh = self.track(EnrichPreviewDialog(
            dlg, w, dlg.rows, source="cross-aisle", fields=["vendor", "cost"],
            target_keys={("default", UPC_A)}))
        proposals3 = fresh.run_preview(background=False)
        self.assertEqual(proposals3, [])
        self.assertIn("0 cross-aisle proposal(s) ready.", fresh.notice_label.text())
        # Stale proposals cannot overwrite the now-filled values.
        res2 = w.apply_data_quality_proposals(proposals)
        self.assertEqual(res2["applied_rows"], 0)
        self.assertGreaterEqual(res2["skipped"], 1)
        self.assertEqual(w.db.get(UPC_A)["vendor"], "Dairy Co")

    def test_preview_scope_fields_target_and_fallback_apply(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk", vendor="")
        self.seed_current(w, UPC_B, "Bread", vendor="")
        # Dairy carries duplicate copies so cross-aisle previews have sources.
        self.seed_in("Dairy", UPC_A, "Milk", vendor="Dairy Co")
        self.seed_in("Dairy", UPC_B, "Bread", vendor="Dairy Bread")
        w.refresh_list()
        dlg = self.open_dialog(w)
        preview = self.track(EnrichPreviewDialog(
            dlg, w, dlg.rows, fields=["vendor"]))
        # Scope restricted to Default only.
        preview.set_scope({"default"})
        proposals = preview.run_preview(background=False)
        self.assertEqual({p["upc"] for p in proposals}, {UPC_A, UPC_B})
        # No scope selected -> empty-target notice.
        preview.set_scope(set())
        self.assertEqual(preview.run_preview(background=False), [])
        self.assertEqual(preview.notice_label.text(),
                         "No target rows match the selected database scope.")
        # No fields selected -> notice, no preview.
        preview.set_scope(None)
        preview.set_fields([])
        self.assertIsNone(preview.run_preview(background=False))
        self.assertEqual(preview.notice_label.text(),
                         "Choose at least one field before previewing.")
        preview2 = self.track(EnrichPreviewDialog(
            dlg, w, dlg.rows, fields=["vendor"],
            target_keys={("default", UPC_A)}))
        props = preview2.run_preview(background=False)
        self.assertEqual(len(props), 1)
        # Apply via fallback helper directly (verifies recheck + history path).
        res = apply_proposals_fallback(w, props, allowed_categories=[])
        self.assertEqual(res["applied_rows"], 1)
        self.assertEqual(w.db.get(UPC_A)["vendor"], "Dairy Co")
        edits = w.db.recent_edits(limit=5)
        self.assertTrue(any(e["target"] == UPC_A for e in edits))

    def test_external_preview_injected_lookup_apply_and_error_counting(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk", vendor="", cost=None, srp=1.0)
        self.seed_current(w, UPC_F, "Failure", vendor="")
        self.seed_current(w, UPC_G, "Quiet", vendor="")
        w.refresh_list()
        calls = []

        def fake_lookup(code):
            calls.append(code)
            if code == UPC_A:
                return ({"lookup_status": "found", "vendor": "Online Co",
                         "cost": 2.5, "title": "Should Not Replace", "srp": 9.9},
                        ["fake-provider"], False)
            if code == UPC_F:
                return ({"lookup_status": "not_found"}, [], True)
            if code == UPC_G:
                return ({"lookup_status": "not_found"}, [])  # 2-tuple form
            raise AssertionError(f"unexpected lookup {code}")

        dlg = self.open_dialog(w)
        preview = self.track(EnrichPreviewDialog(
            dlg, w, dlg.rows, source="external",
            fields=["vendor", "cost", "title", "srp"],
            external_lookup=fake_lookup))
        self.assertEqual(preview.source_combo.currentText(), "external")
        self.assertIsNone(preview.target_keys)
        proposals = preview.run_preview(background=False)
        self.assertEqual(set(calls), {UPC_A, UPC_F, UPC_G})
        # Only the found row with empty fields produces a proposal.
        self.assertEqual(len(proposals), 1)
        prop = proposals[0]
        self.assertEqual(prop["upc"], UPC_A)
        self.assertEqual(prop["source_kind"], "external")
        self.assertEqual(prop["source"], "fake-provider")
        self.assertEqual(set(prop["fields"]), {"vendor", "cost"})  # not title/srp
        notice = preview.notice_label.text()
        self.assertIn("1 external proposal(s) from 3 UPC lookup(s).", notice)
        self.assertIn("1 lookup error(s).", notice)
        self.assertTrue(preview.preview_btn.isEnabled())
        self.assertEqual(preview.apply_btn.text(), "Apply selected (1)")
        res = preview.apply_selected()
        self.assertEqual(res["applied_rows"], 1)
        self.assertEqual(res["applied_fields"], 2)
        row = w.db.get(UPC_A)
        self.assertEqual(row["vendor"], "Online Co")
        self.assertAlmostEqual(row["cost"], 2.5)
        self.assertEqual(row["title"], "Milk")       # never overwritten
        self.assertAlmostEqual(row["srp"], 1.0)      # never overwritten
        # Parent report reloaded after apply.
        self.assertIn("missing vendor 2, cost 0, category 0",
                      dlg.summary_label.text())

    def test_external_lookup_truncates_to_50_and_normalizes_results(self):
        # Unit-check normalize_lookup_result variants.
        info, hits, had, err = normalize_lookup_result(
            {"lookup_status": "found", "vendor": "V", "hits": ["p1"]})
        # dict without "info" wrapper keeps the dict as info and drops helper keys.
        self.assertEqual(info.get("vendor"), "V")
        info, hits, had, err = normalize_lookup_result(
            {"info": {"lookup_status": "found"}, "hits": ["s"], "error": "oops"})
        self.assertEqual(info, {"lookup_status": "found"})
        self.assertEqual(hits, ["s"])
        self.assertTrue(had)
        self.assertEqual(err, "oops")
        info, hits, had, err = normalize_lookup_result(
            ({"lookup_status": "found"}, ["s"], "timeout"))
        self.assertTrue(had)
        self.assertEqual(err, "timeout")
        info, hits, had, err = normalize_lookup_result(({}, []))
        self.assertFalse(had)
        _, _, had, _ = normalize_lookup_result(123)
        self.assertTrue(had)

        w = self.make_window()
        rows = []
        for i in range(55):
            upc = ("999" + f"{i:08d}")
            base11 = upc[:11]
            total = sum(int(ch) * (3 if j % 2 == 0 else 1)
                        for j, ch in enumerate(reversed(base11)))
            upc = base11 + str((10 - total % 10) % 10)
            rows.append({"upc": upc, "db_slug": "default", "db_label": "Default",
                         "title": f"Item {i}", "brand": "", "vendor": "",
                         "category": "Beverages", "size": "", "srp": 1.0,
                         "cost": 0.5, "quantity_on_hand": 1, "shelf_stock": 1,
                         "back_stock": 0, "lookup_status": "found", "rev": 0,
                         "updated_at": ""})
        calls = []

        def fake_lookup(code):
            calls.append(code)
            return ({"lookup_status": "not_found"}, [], False)

        preview = self.track(EnrichPreviewDialog(
            None, w, rows, source="external", fields=["vendor"],
            external_lookup=fake_lookup))
        res = preview.run_preview(background=False)
        self.assertEqual(len(calls), 50)
        self.assertEqual(res, [])
        self.assertIn("first 50", preview.notice_label.text())
        self.assertIn("Limited to first 50", preview.notice_label.text())

    def test_external_async_worker_path_uses_suiteqt_worker(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk", vendor="")
        w.refresh_list()
        calls = []

        def fake_lookup(code):
            calls.append(code)
            return ({"lookup_status": "found", "vendor": "Async Co"},
                    ["async-provider"], False)

        dlg = self.open_dialog(w)
        preview = self.track(EnrichPreviewDialog(
            dlg, w, dlg.rows, source="external", fields=["vendor"],
            external_lookup=fake_lookup, background=True))
        self.assertIsNone(preview.run_preview(background=True))
        self.assertTrue(self.wait_until(lambda: bool(preview.proposals), timeout=5.0))
        self.assertEqual(calls, [UPC_A])
        self.assertEqual(len(preview.proposals), 1)
        self.assertEqual(preview.proposals[0]["source"], "async-provider")
        self.assertTrue(preview.preview_btn.isEnabled())
        self.assertIn("1 external proposal(s) from 1 UPC lookup(s).",
                      preview.notice_label.text())
        # Apply works on the async result too.
        preview.select_all()
        res = preview.apply_selected()
        self.assertEqual(res["applied_rows"], 1)
        self.assertEqual(w.db.get(UPC_A)["vendor"], "Async Co")


# ── GS1 tab / product jump callbacks ──────────────────────────────────
class TestGs1AndOpen(DqUiCase):
    def test_gs1_invalid_rows_open_product_and_verified_url(self):
        w = self.make_window()
        self.seed_current(w, UPC_BAD, "Bad Code", vendor="Vendor X")
        self.seed_in("Dairy", UPC_BAD2, "Dairy Bad", vendor="Vendor Y")
        w.refresh_list()
        dlg = self.open_dialog(w)
        self.assertEqual(dlg.gs1_model.rowCount(), 2)
        index = next(i for i, e in enumerate(dlg._invalid_rows)
                     if e["row"]["upc"] == UPC_BAD)
        dlg.gs1_table.selectRow(index)
        product = dlg.open_selected_invalid()
        self.assertIsNotNone(product)
        self.assertEqual(product["upc"], UPC_BAD)
        self.assertEqual(w.label, "Default")
        self.assertIn(f"Opened product {UPC_BAD} in 'Default'.", w.log_text())
        # Validated URL helper (injectable opener; no browser launched).
        opened = []
        dlg.url_opener = lambda url: opened.append(url)
        url = dlg.open_gs1_verified()
        self.assertEqual(url, gs1_verified_url(UPC_BAD))
        self.assertEqual(url, idb.gs1_verified_url(UPC_BAD))
        self.assertIn(f"gtin={idb.gtin14(UPC_BAD)}", url)
        self.assertEqual(opened, [url])
        # Open a Dairy row switches database.
        d_index = next(i for i, e in enumerate(dlg._invalid_rows)
                       if e["row"]["upc"] == UPC_BAD2)
        dlg.gs1_table.selectRow(d_index)
        product2 = dlg.open_selected_invalid()
        self.assertEqual(product2["upc"], UPC_BAD2)
        self.assertEqual(w.label, "Dairy")
        # App-level injected URL callback is honored when no opener is
        # injected; the spoilage deep-link callback must not be used for GS1.
        w.open_url_callback = opened.append
        spoilage_calls = []
        w.open_link_callback = lambda link, info: spoilage_calls.append((link, info))
        dlg.url_opener = None
        dlg.gs1_table.selectRow(d_index)
        url2 = dlg.open_gs1_verified()
        self.assertEqual(url2, idb.gs1_verified_url(UPC_BAD2))
        self.assertEqual(opened[-1], url2)
        self.assertEqual(spoilage_calls, [])
        # No selection -> no URL.
        dlg.gs1_table.clearSelection()
        self.assertIsNone(dlg.open_gs1_verified())

    def test_open_product_callbacks_from_dup_and_missing_tabs(self):
        w = self.make_window()
        self.seed_current(w, UPC_A, "Milk", vendor="")
        self.seed_in("Dairy", UPC_A, "Milk", vendor="Dairy Co")
        w.refresh_list()
        dlg = self.open_dialog(w)
        calls = []
        w.open_data_quality_product = lambda db_slug, upc: (
            calls.append((db_slug, upc)) or {"upc": upc, "db_slug": db_slug})

        dlg.dup_table.selectRow(self.dup_index(dlg, UPC_A, "default"))
        result = dlg.open_selected_duplicate()
        self.assertEqual(result["upc"], UPC_A)
        self.assertEqual(calls[-1], ("default", UPC_A))

        dlg.missing_table.selectRow(self.missing_index(dlg, UPC_A, "default"))
        result2 = dlg.open_selected_missing()
        self.assertEqual(result2["upc"], UPC_A)
        self.assertEqual(calls[-1], ("default", UPC_A))

        # Double-click signal also routes to the open callback.
        self.select_rows(dlg.missing_table, [self.missing_index(dlg, UPC_A, "default")])
        idx = dlg.missing_model.index(
            self.missing_index(dlg, UPC_A, "default"), 0)
        dlg.missing_table.doubleClicked.emit(idx)
        self.assertEqual(calls[-1], ("default", UPC_A))
        # No selection returns None for all open actions.
        dlg.dup_table.clearSelection()
        dlg.missing_table.clearSelection()
        self.assertIsNone(dlg.open_selected_duplicate())
        self.assertIsNone(dlg.open_selected_missing())


if __name__ == "__main__":
    unittest.main(verbosity=2)
