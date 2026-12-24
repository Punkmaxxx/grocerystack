#!/usr/bin/env python3
"""Offline (Qt offscreen) tests for the PySide6 CoPOS populate port.

Run from pyside6-conversion:
    QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover \
        -s apps/inventory/tests -p 'test_copos_populate_port.py' -v
"""
from __future__ import annotations

import os
import sys
import tempfile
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
from suiteqt.upstream import import_from  # noqa: E402

# Import the local port module BEFORE app/bridge puts the upstream
# barcode-inventory folder first on sys.path (its file has the same name).
from copos_populate_qt import (  # noqa: E402
    ITEM_STATUS_LABELS,
    LOOKUP_FIELDS,
    LOOKUP_FIELD_TO_COLUMN,
    MODE_KEYS,
    MODE_LABELS,
    CoposPopulateDialog,
    _fmt_value,
    _mapped_category,
    _upc_candidates,
)
import copos_populate_qt as cp  # noqa: E402

from app import InventoryMainWindow  # noqa: E402
from bridge import idb  # noqa: E402

APP = QApplication.instance() or QApplication([])
apply_theme(APP)

# Synthetic 999-prefixed GTIN-style codes for tests only.
UPC_A = "999000000001"
UPC_B = "999000000002"
UPC_C = "999000000003"
UPC_D = "999000000004"
UPC_E = "999000000005"
UPC_F = "999000000006"

COP = import_from("copos_sim", "copos_sim_db")


class FakeWorkflowClient:
    """Minimal WorkflowClient double: no network, optional identity."""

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


class PopulateCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="copos-populate-test-")
        self.tmp = Path(self._tmp.name)
        self.dbdir = self.tmp / "databases"
        self._windows: list[InventoryMainWindow] = []
        self._dialogs: list[CoposPopulateDialog] = []
        self.sim_path = self.make_copos_db()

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

    def ensure_db(self, w: InventoryMainWindow, label: str):
        if label == w.label:
            return w.db, False
        reg = idb.DatabaseRegistry(base_dir=self.dbdir)
        db = reg.open(label)
        return db, True

    def seed(self, w: InventoryMainWindow, label: str, upc: str, title="Local Product",
             qty=1, **extra):
        db, close = self.ensure_db(w, label)
        info = {
            "title": title,
            "brand": extra.pop("brand", ""),
            "vendor": extra.pop("vendor", ""),
            "category": extra.pop("category", ""),
            "size": extra.pop("size", ""),
            "srp": extra.pop("srp", None),
            "cost": extra.pop("cost", None),
            "lookup_status": extra.pop("lookup_status", "found"),
        }
        info.update(extra)
        try:
            db.record_scan(upc, info, ["seed"], qty)
        finally:
            if close:
                db.close()

    def make_copos_db(self) -> Path:
        path = self.tmp / "copos-sim-test.db"
        sim = COP.CoPOSSim(str(path))
        try:
            sim.save_category({"code": "BEV", "description": "Beverages"})
            sim.save_category({"code": "SNK", "description": "Snacks"})
            sim.save_category({"code": "GST", "description": "Ghost Aisle"})
            sim.save_item({
                "code": UPC_A, "description": "Cola 2 L", "brand_code": "ColaCo",
                "vendor_code": "BevDist", "category_code": "BEV", "pack_size": "2 L",
                "unit_srp": "2.99", "unit_cost": "1.25", "qty_on_hand": "12"})
            sim.save_item({
                "code": UPC_B, "description": "Chips Bag", "brand_code": "Crunch",
                "vendor_code": "SnackCo", "category_code": "SNK", "pack_size": "8 oz",
                "unit_srp": "3.49", "unit_cost": "1.80", "qty_on_hand": "5"})
            sim.save_item({
                "code": UPC_C, "description": "CoPOS Only Item", "brand_code": "OnlyCo",
                "vendor_code": "OnlyVendor", "category_code": "SNK", "pack_size": "1 ea",
                "unit_srp": "$4.00", "unit_cost": "2.00", "qty_on_hand": "3"})
            sim.save_item({
                "code": UPC_D, "description": "Ghost Category Item", "brand_code": "GhostCo",
                "vendor_code": "GhostVendor", "category_code": "GST", "pack_size": "1 lb",
                "unit_srp": "5.00", "unit_cost": "2.50", "qty_on_hand": "4"})
        finally:
            sim.close()
        return path

    def open_dialog(self, w: InventoryMainWindow, **kwargs) -> CoposPopulateDialog:
        kwargs.setdefault("copos_db", str(self.sim_path))
        dlg = CoposPopulateDialog(w, **kwargs)
        self._dialogs.append(dlg)
        return dlg


# ── Pure helpers ────────────────────────────────────────────────────────
class TestPureHelpers(unittest.TestCase):
    def test_constants_and_parse_upc_list(self):
        self.assertEqual(LOOKUP_FIELDS, [
            {"key": "title", "label": "Title", "optional_default_off": False},
            {"key": "brand", "label": "Brand", "optional_default_off": False},
            {"key": "vendor", "label": "Vendor", "optional_default_off": False},
            {"key": "category", "label": "Category", "optional_default_off": False},
            {"key": "size", "label": "Size", "optional_default_off": False},
            {"key": "srp", "label": "SRP", "optional_default_off": False},
            {"key": "cost", "label": "Cost", "optional_default_off": False},
            {"key": "qty_on_hand", "label": "Qty", "optional_default_off": True},
        ])
        self.assertEqual(LOOKUP_FIELD_TO_COLUMN, {
            "title": "title", "brand": "brand", "vendor": "vendor",
            "category": "category", "size": "size", "srp": "srp", "cost": "cost",
            "qty_on_hand": "quantity_on_hand",
        })
        self.assertEqual(MODE_LABELS, {"keep": "Keep", "fill": "Fill empty",
                                       "overwrite": "Overwrite"})
        self.assertEqual(MODE_KEYS, {"Keep": "keep", "Fill empty": "fill",
                                     "Overwrite": "overwrite"})
        self.assertEqual(ITEM_STATUS_LABELS["matched"], "Matched")
        self.assertEqual(ITEM_STATUS_LABELS["not_in_inventory"], "Not in DB")
        fields = cp.copos_lookup_fields()
        self.assertEqual(fields, LOOKUP_FIELDS)
        fields[0]["label"] = "Changed"
        self.assertEqual(cp.copos_lookup_fields()[0]["label"], "Title")
        self.assertEqual(
            cp.parse_upc_list(f" '{UPC_A}, {UPC_B};{UPC_A}\n  {UPC_C}\t{UPC_D}  "),
            [UPC_A, UPC_B, UPC_C, UPC_D])
        self.assertEqual(cp.parse_upc_list(""), [])
        self.assertEqual(cp.parse_upc_list(None), [])
        self.assertEqual(cp.parse_upc_list(",,,, ;;"), [])

    def test_candidate_fields_prices_quantity_and_diff(self):
        item = {
            "description": "  New   Title  ",
            "brand_code": "",
            "vendor_code": "Same Vendor",
            "category_code": "BEV",
            "pack_size": "  1234567890123456789012345  ",
            "unit_srp": "$1,234.5",
            "unit_cost": "not-a-price",
            "qty_on_hand": "3.9",
        }
        local = {
            "title": "Old Title", "brand": "", "vendor": "same vendor",
            "category": "Milk", "size": "1 L", "srp": 0, "cost": 2.5,
            "quantity_on_hand": 5, "shelf_stock": 3, "back_stock": 2,
            "rev": 7, "updated_at": "2026-01-01", "updated_by": "tester",
        }
        cand = cp.copos_lookup_candidate(
            item, local, categories=["Beverages"], reverse_categories={"BEV": "Beverages"})
        self.assertTrue(cand["copos_category_mapped"])
        self.assertFalse(cand["category_unmapped"])
        self.assertEqual(cand["copos_category_code"], "BEV")
        cos = cand["copos"]
        self.assertEqual(cos["description"], "New Title")
        self.assertEqual(cos["category_code"], "BEV")
        self.assertEqual(cos["brand_code"], "")
        self.assertEqual(cos["vendor_code"], "Same Vendor")
        self.assertEqual(cos["pack_size"], "1234567890123456789012345")
        self.assertEqual(cos["unit_srp"], 1234.5)
        self.assertIsNone(cos["unit_cost"])
        self.assertEqual(cos["qty_on_hand"], 3)
        self.assertEqual(cos["item_code"], "")
        f = cand["candidates"]
        self.assertEqual(f["title"]["current"], "Old Title")
        self.assertEqual(f["title"]["copos"], "New Title")
        self.assertTrue(f["title"]["has_copos"] and f["title"]["has_current"])
        self.assertTrue(f["title"]["differs"])
        self.assertFalse(f["brand"]["has_copos"])
        self.assertFalse(f["brand"]["has_current"])
        self.assertFalse(f["brand"]["differs"])
        self.assertEqual(f["vendor"]["current"], "same vendor")
        self.assertEqual(f["vendor"]["copos"], "Same Vendor")
        self.assertTrue(f["vendor"]["has_copos"] and f["vendor"]["has_current"])
        self.assertFalse(f["vendor"]["differs"])  # case-insensitive text compare
        self.assertEqual(f["category"]["copos"], "Beverages")
        self.assertTrue(f["category"]["differs"])
        self.assertEqual(f["size"]["copos"], "12345678901234567890")
        self.assertEqual(f["size"]["copos"], cp._clean_size("1234567890123456789012345"))
        self.assertEqual(f["srp"]["copos"], 1234.5)
        # local srp 0 normalizes to 0.0 (a numeric value, not None)
        self.assertEqual(f["srp"]["current"], 0.0)
        self.assertFalse(f["srp"]["has_current"])
        self.assertTrue(f["srp"]["has_copos"] and f["srp"]["differs"])
        self.assertFalse(f["cost"]["has_copos"])
        self.assertTrue(f["cost"]["has_current"])
        self.assertEqual(f["cost"]["current"], 2.5)
        self.assertFalse(f["cost"]["differs"])
        self.assertEqual(f["qty_on_hand"]["copos"], 3)
        self.assertEqual(f["qty_on_hand"]["current"], 5)
        self.assertTrue(f["qty_on_hand"]["has_copos"])
        self.assertTrue(f["qty_on_hand"]["has_current"])
        self.assertTrue(f["qty_on_hand"]["differs"])
        self.assertTrue(f["qty_on_hand"]["optional_default_off"])

        # Missing local row -> has_current false; missing item -> all empty.
        none_local = cp.copos_lookup_candidate(item, None, categories=["Beverages"],
                                               reverse_categories={"BEV": "Beverages"})
        self.assertFalse(none_local["candidates"]["title"]["has_current"])
        self.assertTrue(none_local["candidates"]["title"]["differs"])
        self.assertEqual(none_local["candidates"]["title"]["current"], "")
        self.assertEqual(none_local["candidates"]["qty_on_hand"]["current"], None)
        empty = cp.copos_lookup_candidate(None, None)
        self.assertEqual(empty["copos"]["description"], "")
        for key, entry in empty["candidates"].items():
            self.assertFalse(entry["has_copos"], key)
            self.assertFalse(entry["differs"], key)
            self.assertEqual(entry["current"], "" if key not in ("srp", "cost", "qty_on_hand") else None)

    def test_candidate_category_mapping_matrix(self):
        self.assertEqual(
            _mapped_category("bev", ["Beverages", "Snacks"],
                             {"BEV": "Beverages"}, ""),
            ("Beverages", False, True))
        self.assertEqual(
            _mapped_category("ZZZ", ["Beverages", "Snacks"],
                             {"ZZZ": "Not Preset"}, ""),
            ("", True, True))
        self.assertEqual(
            _mapped_category("ZZZ", ["Beverages", "Snacks"], {},
                             "Snacks"),
            ("Snacks", False, False))
        self.assertEqual(
            _mapped_category("ZZZ", ["Beverages"], {}, "Ghost Aisle"),
            ("", True, False))
        self.assertEqual(_mapped_category("", ["Beverages"], {"X": "Y"}, "Desc"),
                         ("", False, False))
        self.assertEqual(_mapped_category("X", [], {"X": "Custom"}, ""),
                         ("Custom", False, True))
        self.assertEqual(_mapped_category("X", [], {}, "Custom"),
                         ("Custom", False, False))
        self.assertEqual(_mapped_category("BEV", ["beverages"], {"BEV": "Beverages"}, ""),
                         ("beverages", False, True))
        cand = cp.copos_lookup_candidate(
            {"category_code": "GST", "description": "Ghost"},
            None, categories=["Beverages"], reverse_categories={},
            category_description="Ghost Aisle")
        self.assertTrue(cand["category_unmapped"])
        self.assertFalse(cand["copos_category_mapped"])
        self.assertEqual(cand["copos_category_code"], "GST")
        self.assertFalse(cand["candidates"]["category"]["has_copos"])
        direct = cp.copos_lookup_candidate(
            {"category_code": "GST"}, None, categories=["Beverages"],
            reverse_categories={}, category_description="Ghost Aisle")
        self.assertFalse(direct["copos_category_mapped"])
        self.assertTrue(direct["category_unmapped"])

    def test_apply_plan_validation_fill_and_overwrite(self):
        missing = cp.copos_apply_plan({"local": None, "candidates": {}}, {})
        self.assertEqual(missing, {
            "ok": False, "error": "UPC is not in the target inventory database.",
            "fields": {}, "base_fields": {}, "skipped": []})
        local = {
            "title": "", "brand": "Existing", "vendor": "Same",
            "category": "Milk", "size": "", "srp": 1.0, "cost": None,
            "quantity_on_hand": 0, "shelf_stock": 0, "back_stock": 0,
        }
        item_in = {
            "description": "New Title", "brand_code": "BrandCo",
            "vendor_code": "Same", "category_code": "BEV", "pack_size": "1 L",
            "unit_srp": "1.0004", "unit_cost": "2.50", "qty_on_hand": "0",
        }
        cand = cp.copos_lookup_candidate(item_in, local, categories=["Beverages"],
                                         reverse_categories={"BEV": "Beverages"})
        item = {"local": local, "candidates": cand["candidates"]}
        empty_plan = cp.copos_apply_plan(item, {})
        self.assertFalse(empty_plan["ok"])
        self.assertEqual(empty_plan["error"], "No checked fields would change.")
        decisions = {
            "title": {"checked": True, "mode": "fill"},
            "brand": {"checked": True, "mode": "fill"},
            "vendor": {"checked": True, "mode": "overwrite"},
            "category": {"checked": True, "mode": "overwrite"},
            "size": {"checked": True, "mode": "fill"},
            "srp": {"checked": True, "mode": "overwrite"},
            "cost": {"checked": True, "mode": "overwrite"},
            "qty_on_hand": {"checked": True, "mode": "overwrite"},
        }
        plan = cp.copos_apply_plan(item, decisions)
        self.assertTrue(plan["ok"], plan)
        self.assertEqual(plan["error"], "")
        self.assertEqual(plan["fields"], {
            "title": "New Title", "category": "Beverages", "size": "1 L",
            "cost": 2.5,
        })
        self.assertEqual(plan["base_fields"], {
            "title": "", "category": "Milk", "size": "", "cost": None,
        })
        # brand fill skipped (has current); vendor same value skipped;
        # srp within 0.0005 tolerance skipped; qty unchanged skipped.
        self.assertEqual(plan["skipped"],
                         ["brand", "vendor", "srp", "qty_on_hand"])

        # overwrite does change a field whose current differs
        decisions2 = {
            "title": {"checked": True, "mode": "overwrite"},
            "brand": {"checked": True, "mode": "fill"},
        }
        plan2 = cp.copos_apply_plan(item, decisions2)
        self.assertEqual(plan2["fields"], {"title": "New Title"})
        self.assertEqual(plan2["base_fields"], {"title": ""})
        self.assertEqual(plan2["skipped"], ["brand"])
        # unchecked fields never appear
        plan3 = cp.copos_apply_plan(item, {"title": {"checked": False, "mode": "fill"}})
        self.assertFalse(plan3["ok"])
        self.assertEqual(plan3["error"], "No checked fields would change.")
        self.assertEqual(plan3["skipped"], [])
        # field marked checked with mode keep is skipped silently by design
        plan4 = cp.copos_apply_plan(item, {"title": {"checked": True, "mode": "keep"}})
        self.assertFalse(plan4["ok"])
        self.assertEqual(plan4["skipped"], [])

    def test_apply_plan_quantity_shelf_back_split_and_cas_base(self):
        local = {"quantity_on_hand": 10, "shelf_stock": 6, "back_stock": 4, "title": ""}
        cand = {
            "qty_on_hand": {"key": "qty_on_hand", "has_copos": True, "copos": 7,
                            "current": 10, "has_current": True, "differs": True},
        }
        item = {"local": local, "candidates": cand}
        plan = cp.copos_apply_plan(item, {"qty_on_hand": {"checked": True, "mode": "overwrite"}})
        self.assertTrue(plan["ok"])
        self.assertEqual(plan["fields"], {
            "quantity_on_hand": 7, "shelf_stock": 3, "back_stock": 4})
        self.assertEqual(plan["base_fields"], {
            "quantity_on_hand": 10, "shelf_stock": 6, "back_stock": 4})
        # new qty smaller than back stock -> back capped, shelf 0
        cand["qty_on_hand"]["copos"] = 2
        plan2 = cp.copos_apply_plan(item, {"qty_on_hand": {"checked": True, "mode": "overwrite"}})
        self.assertTrue(plan2["ok"])
        self.assertEqual(plan2["fields"], {
            "quantity_on_hand": 2, "shelf_stock": 0, "back_stock": 2})
        self.assertEqual(plan2["base_fields"]["shelf_stock"], 6)
        self.assertEqual(plan2["base_fields"]["back_stock"], 4)
        # same quantity skips qty field
        cand["qty_on_hand"]["copos"] = 10
        plan3 = cp.copos_apply_plan(item, {"qty_on_hand": {"checked": True, "mode": "overwrite"}})
        self.assertFalse(plan3["ok"])
        self.assertEqual(plan3["skipped"], ["qty_on_hand"])

    def test_default_decisions_admin_and_staff(self):
        candidates = {
            "title": {"has_copos": True, "has_current": True},
            "brand": {"has_copos": True, "has_current": False},
            "vendor": {"has_copos": False, "has_current": False},
            "category": {"has_copos": True, "has_current": True},
            "size": {"has_copos": True, "has_current": False},
            "srp": {"has_copos": True, "has_current": True},
            "cost": {"has_copos": True, "has_current": False},
            "qty_on_hand": {"has_copos": True, "has_current": True},
        }
        item = {"candidates": candidates}
        decs = cp.default_decisions(item, cp.copos_lookup_fields(), can_edit_meta=True)
        self.assertEqual(decs, {
            "title": {"checked": True, "mode": "keep"},
            "brand": {"checked": True, "mode": "fill"},
            "vendor": {"checked": False, "mode": "keep"},
            "category": {"checked": True, "mode": "keep"},
            "size": {"checked": True, "mode": "fill"},
            "srp": {"checked": True, "mode": "keep"},
            "cost": {"checked": True, "mode": "fill"},
            "qty_on_hand": {"checked": False, "mode": "keep"},
        })
        staff = cp.default_decisions(item, cp.copos_lookup_fields(), can_edit_meta=False)
        self.assertTrue(all(not v["checked"] and v["mode"] == "keep"
                            for v in staff.values()))
        # custom subset of fields is honored
        subset = cp.default_decisions(item, [{"key": "brand", "label": "Brand"}])
        self.assertEqual(subset, {"brand": {"checked": True, "mode": "fill"}})

    def test_build_lookup_item_statuses_warnings_and_local_shape(self):
        entry = {
            "item": {"item_code": UPC_A, "description": "Cola", "category_code": "GST",
                     "brand_code": "B", "vendor_code": "V", "pack_size": "2 L",
                     "unit_srp": "2.5", "unit_cost": "1.1", "qty_on_hand": "9"},
            "match_method": "alt_code", "match_count": 2,
            "category_description": "Ghost Aisle",
        }
        local_row = {
            "title": "Local Cola", "brand": "B", "vendor": "V", "category": "Beverages",
            "size": "2 L", "srp": "2.50", "cost": "1.10", "quantity_on_hand": "9",
            "shelf_stock": "6", "back_stock": "3", "rev": "4",
            "updated_at": "2026-01-02", "updated_by": "me",
        }
        matched = cp.build_lookup_item(
            UPC_A, "Default", "default", local_row, entry,
            categories=["Beverages"], reverse_categories={})
        self.assertEqual(matched["status"], "matched")
        self.assertEqual(matched["upc"], UPC_A)
        self.assertEqual(matched["match_method"], "alt_code")
        self.assertEqual(matched["match_count"], 2)
        self.assertEqual(matched["local"], {
            "upc": UPC_A, "db_slug": "default", "title": "Local Cola",
            "brand": "B", "vendor": "V", "category": "Beverages", "size": "2 L",
            "srp": 2.5, "cost": 1.1, "quantity_on_hand": 9,
            "shelf_stock": 6, "back_stock": 3, "rev": 4,
            "updated_at": "2026-01-02", "updated_by": "me",
        })
        self.assertEqual(matched["copos"]["description"], "Cola")
        self.assertTrue(matched["category_unmapped"])
        self.assertFalse(matched["copos_category_mapped"])
        self.assertEqual(matched["copos_category_code"], "GST")
        self.assertEqual(matched["warnings"], [
            "CoPOS category code GST is not mapped to a preset inventory category.",
            "Multiple CoPOS rows matched this UPC (2); showing the first match.",
        ])

        only_copos = cp.build_lookup_item(
            UPC_A, "Default", "default", None, entry,
            categories=["Beverages"], reverse_categories={})
        self.assertEqual(only_copos["status"], "not_in_inventory")
        self.assertIsNone(only_copos["local"])
        self.assertIn("UPC not found in Default — add it with a scan first.",
                      only_copos["warnings"])
        only_local = cp.build_lookup_item(
            UPC_A, "Default", "default", local_row, None,
            categories=["Beverages"], reverse_categories={})
        self.assertEqual(only_local["status"], "not_in_copos")
        self.assertEqual(only_local["warnings"],
                         ["UPC not found in the CoPOS source database."])
        missing = cp.build_lookup_item(
            UPC_A, "", "default", None, None,
            categories=[], reverse_categories={})
        self.assertEqual(missing["status"], "missing")
        self.assertEqual(missing["upc"], UPC_A)
        self.assertEqual(missing["warnings"], [
            "UPC not found in the target database — add it with a scan first.",
            "UPC not found in the CoPOS source database.",
        ])

    def test_upc_candidates_and_fmt_value(self):
        self.assertEqual(_upc_candidates(f"'{UPC_A}"),
                         [UPC_A, "00000001", "0999000000001"])
        self.assertEqual(_upc_candidates("012345678905"),
                         ["012345678905", "45678905", "0012345678905"])
        self.assertEqual(_upc_candidates("0123456789012"),
                         ["0123456789012", "56789012", "123456789012"])
        self.assertEqual(_upc_candidates("12345"), ["12345", ".12345"])
        self.assertEqual(_upc_candidates(""), [])
        self.assertEqual(_upc_candidates("abc"), ["abc"])
        self.assertEqual(_fmt_value("title", " Cola "), " Cola ")
        self.assertEqual(_fmt_value("srp", 2.5), "2.50")
        self.assertEqual(_fmt_value("cost", None), "—")
        self.assertEqual(_fmt_value("qty_on_hand", "12.0"), "12")
        self.assertEqual(_fmt_value("srp", "bad"), "bad")


# ── Dialog integration ──────────────────────────────────────────────────
class TestCoposPopulateDialog(PopulateCase):
    def test_lookup_fallback_statuses_table_and_prefill(self):
        w = self.make_window()
        self.seed(w, w.label, UPC_A, title="Local Cola", qty=2)
        self.seed(w, w.label, UPC_E, title="No CoPOS Product", qty=1)
        self.seed(w, "Snacks", UPC_B, title="Snacks Chips", qty=1)
        w.refresh_list()
        self.assertTrue(w.select_row(UPC_A))
        dlg = self.open_dialog(w)
        self.assertEqual(dlg.target_combo.currentText(), "Default")
        self.assertEqual(dlg.labels, ["Default", "Snacks"])
        self.assertTrue(dlg.can_edit_meta)
        self.assertIn("Selected 1 product(s) prefilled", dlg.status_label.text())
        self.assertEqual(dlg.upc_text.toPlainText(), UPC_A)

        # Force local-only and look up all statuses.
        dlg.local_only_check.setChecked(True)
        items = dlg.lookup(
            query_text=f"{UPC_A}, {UPC_C}, {UPC_E}, {UPC_F}", target_label="Default")
        self.assertEqual(len(items), 4)
        by_upc = {i["upc"]: i for i in items}
        self.assertEqual(by_upc[UPC_A]["status"], "matched")
        self.assertEqual(by_upc[UPC_C]["status"], "not_in_inventory")
        self.assertEqual(by_upc[UPC_E]["status"], "not_in_copos")
        self.assertEqual(by_upc[UPC_F]["status"], "missing")
        self.assertTrue(dlg.source_label.text().startswith(
            "Local copos-sim.db copy (read-only fallback): "))
        self.assertIn("copos-sim-test.db", dlg.source_label.text())
        self.assertEqual(
            dlg.status_label.text(),
            "Looked up 4 UPC(s): 1 matched, 1 not in target DB, 1 not in CoPOS, "
            "1 missing (not found in target DB or CoPOS).")
        self.assertEqual(dlg.items_table.rowCount(), 4)
        self.assertEqual(dlg.items_table.item(0, 0).text(), UPC_A)
        self.assertEqual(dlg.items_table.item(0, 1).text(), "Matched")
        self.assertEqual(dlg.items_table.item(0, 2).text(), "Default")
        self.assertEqual(dlg.items_table.item(0, 3).text(), "Local Cola")
        self.assertEqual(dlg.items_table.item(1, 1).text(), "Not in DB")
        self.assertEqual(dlg.items_table.item(1, 3).text(), "CoPOS Only Item")
        self.assertEqual(dlg.items_table.item(2, 1).text(), "No CoPOS")
        self.assertEqual(dlg.items_table.item(3, 1).text(), "Missing")
        self.assertEqual(dlg.items_table.item(3, 3).text(), "")
        self.assertEqual(dlg.current_index, 0)
        self.assertEqual(dlg.fields_table.rowCount(), 8)
        self.assertEqual(dlg.fields_table.item(0, 0).text(), "Title")

        # Cloud attempt fails on the fake client, then local fallback is used.
        dlg.local_only_check.setChecked(False)
        items2 = dlg.lookup(query_text=UPC_A, target_label="Default")
        self.assertEqual(len(items2), 1)
        self.assertIn("Local copos-sim.db copy (read-only fallback): ",
                      dlg.source_label.text())
        self.assertIn("cloud lookup failed:", dlg.source_label.text())
        # Empty / oversized input validation
        dlg.lookup(query_text="   ", target_label="Default")
        self.assertEqual(dlg.status_label.text(), "Enter at least one UPC / EAN.")
        dlg.lookup(query_text=" ".join(str(1000 + i) for i in range(201)),
                   target_label="Default")
        self.assertEqual(dlg.status_label.text(),
                         "Too many UPCs — limit is 200 per lookup.")

        # Regression: clicking the button must not pass Qt's checked=False as
        # the UPC list (which replaced typed UPCs with the literal "False").
        dlg.local_only_check.setChecked(True)
        dlg.upc_text.setPlainText(UPC_A)
        dlg.lookup_btn.click()
        self.assertEqual(dlg.upc_text.toPlainText(), UPC_A)
        self.assertEqual(len(dlg.items), 1)
        self.assertEqual(dlg.items[0]["upc"], UPC_A)
        self.assertEqual(dlg.items[0]["status"], "matched")

    def test_unmapped_category_warning_and_failure_path(self):
        w = self.make_window()
        self.seed(w, w.label, UPC_D, title="Ghost Local", qty=2,
                  category="Beverages")
        dlg = self.open_dialog(w)
        dlg.local_only_check.setChecked(True)
        items = dlg.lookup(query_text=UPC_D, target_label="Default")
        item = items[0]
        self.assertEqual(item["status"], "matched")
        self.assertTrue(item["category_unmapped"])
        self.assertEqual(item["copos_category_code"], "GST")
        self.assertIn("CoPOS category code GST is not mapped to a preset inventory category.",
                      item["warnings"])
        dlg.select_item(0)
        self.assertIn("not mapped to a preset inventory category",
                      dlg.item_note_label.text())
        cat_row = [i for i, f in enumerate(dlg.fields_meta)
                   if f["key"] == "category"][0]
        self.assertEqual(dlg.fields_table.item(cat_row, 2).text(),
                         "(unmapped code GST)")
        # Unmapped fields have no CoPOS value, so the decision stays disabled.
        self.assertFalse(dlg.set_decision("category", mode="overwrite", checked=True))
        # A stale/forced unmapped candidate reaching apply must fail safely.
        dlg.items[0]["candidates"]["category"] = {
            "has_copos": True, "copos": "Ghost Aisle", "has_current": True,
            "current": "Beverages", "differs": True,
        }
        dlg.decisions[0]["category"] = {"checked": True, "mode": "overwrite"}
        self.assertFalse(dlg.apply_item(0))
        self.assertIn("Choose a category from the preset list.", dlg.status_label.text())
        self.assertEqual(w.db.get(UPC_D)["category"], "Beverages")
        self.assertFalse(dlg.items[0]["applied"])

    def test_defaults_decisions_widgets_and_apply_current_cas(self):
        w = self.make_window()
        self.seed(w, w.label, UPC_A, title="Local Cola", qty=2,
                  shelf_stock=2, back_stock=0)
        w.refresh_list()
        dlg = self.open_dialog(w)
        dlg.local_only_check.setChecked(True)
        items = dlg.lookup(query_text=UPC_A, target_label="Default")
        self.assertEqual(len(items), 1)
        self.assertEqual(dlg.decisions[0], {
            "title": {"checked": True, "mode": "keep"},
            "brand": {"checked": True, "mode": "fill"},
            "vendor": {"checked": True, "mode": "fill"},
            "category": {"checked": True, "mode": "fill"},
            "size": {"checked": True, "mode": "fill"},
            "srp": {"checked": True, "mode": "fill"},
            "cost": {"checked": True, "mode": "fill"},
            "qty_on_hand": {"checked": False, "mode": "keep"},
        })
        # Widgets reflect defaults: title checked+keep enabled, qty unchecked disabled.
        title_row = 0
        qty_row = 7
        title_cb = dlg.fields_table.cellWidget(title_row, 3)
        title_mode = dlg.fields_table.cellWidget(title_row, 4)
        qty_cb = dlg.fields_table.cellWidget(qty_row, 3)
        self.assertTrue(title_cb.isChecked())
        self.assertTrue(title_cb.isEnabled())
        self.assertEqual(title_mode.currentText(), "Keep")
        self.assertFalse(qty_cb.isChecked())
        self.assertFalse(qty_cb.isEnabled())

        self.assertTrue(dlg.set_decision("title", mode="overwrite", checked=True))
        self.assertTrue(dlg.set_decision("qty_on_hand", mode="overwrite", checked=True))
        self.assertTrue(dlg.set_decision("brand", checked=False, mode="keep"))
        self.assertFalse(dlg.set_decision("title", checked=True, mode="bogus"))
        self.assertEqual(dlg.decisions[0]["title"], {"checked": True, "mode": "overwrite"})
        self.assertEqual(dlg.decisions[0]["qty_on_hand"],
                         {"checked": True, "mode": "overwrite"})
        self.assertEqual(dlg.decisions[0]["brand"], {"checked": False, "mode": "keep"})
        self.assertTrue(title_mode.isEnabled())
        self.assertEqual(title_mode.currentText(), "Overwrite")
        self.assertTrue(dlg.ready_indices() == [0])
        self.assertEqual(dlg.apply_all_btn.text(), "Apply all ready (1)")
        self.assertTrue(dlg.apply_all_btn.isEnabled())

        real_save = w._save_product
        with mock.patch.object(w, "_save_product", wraps=real_save) as spy:
            self.assertTrue(dlg.apply_current())
            self.assertEqual(spy.call_count, 1)
            args, kwargs = spy.call_args
            self.assertEqual(args[0], UPC_A)
            self.assertEqual(args[1], {
                "title": "Cola 2 L", "vendor": "BevDist",
                "category": "Beverages", "size": "2 L", "srp": 2.99,
                "cost": 1.25, "quantity_on_hand": 12, "shelf_stock": 12,
                "back_stock": 0,
            })
            self.assertEqual(kwargs["base_fields"], {
                "title": "Local Cola", "vendor": "", "category": "",
                "size": "", "srp": None, "cost": None,
                "quantity_on_hand": 2, "shelf_stock": 2, "back_stock": 0,
            })
        row = w.db.get(UPC_A)
        self.assertEqual(row["title"], "Cola 2 L")
        self.assertEqual(row["brand"], "")  # unchecked brand kept
        self.assertEqual(row["vendor"], "BevDist")
        self.assertEqual(row["category"], "Beverages")
        self.assertEqual(row["size"], "2 L")
        self.assertAlmostEqual(row["srp"], 2.99)
        self.assertAlmostEqual(row["cost"], 1.25)
        self.assertEqual(row["quantity_on_hand"], 12)
        self.assertEqual(row["shelf_stock"], 12)
        self.assertEqual(row["back_stock"], 0)
        self.assertTrue(dlg.items[0]["applied"])
        self.assertEqual(dlg.items[0]["applied_fields"][0], "title")
        self.assertIn("updated", dlg.status_label.text())
        self.assertIn("undo and activity log recorded", dlg.status_label.text())
        self.assertEqual(dlg.items_table.item(0, 1).text(), "Applied")
        # Applying again is a no-op.
        self.assertFalse(dlg.apply_item(0))
        # Activity history was recorded by the normal update path.
        self.assertTrue(w.db.recent_edits(10))

    def test_apply_to_other_db_logs_and_target_change_relookup(self):
        w = self.make_window()
        self.seed(w, w.label, UPC_A, title="Local Cola", qty=2)
        self.seed(w, "Snacks", UPC_B, title="Old Chips", qty=2)
        self.seed(w, "Snacks", UPC_A, title="Snacks Cola", qty=1)
        w.refresh_list()
        dlg = self.open_dialog(w)
        dlg.local_only_check.setChecked(True)
        items = dlg.lookup(query_text=UPC_B, target_label="Snacks")
        self.assertEqual(items[0]["target_label"], "Snacks")
        self.assertEqual(items[0]["status"], "matched")
        dlg.select_item(0)
        # target change re-looks up the item against another database
        dlg.upc_text.setPlainText(UPC_A)
        dlg.lookup(query_text=UPC_A, target_label="Default")
        self.assertEqual(dlg.items[0]["local"]["title"], "Local Cola")
        self.assertTrue(dlg.set_item_target("Snacks"))
        self.assertEqual(dlg.items[0]["target_label"], "Snacks")
        self.assertEqual(dlg.items[0]["local"]["title"], "Snacks Cola")
        self.assertEqual(dlg.item_target_combo.currentText(), "Snacks")
        self.assertEqual(dlg.status_label.text(), f"{UPC_A}: matched in Snacks.")
        # Apply to Snacks via registry.open + db.update_fields
        self.assertTrue(dlg.set_decision("title", mode="overwrite", checked=True))
        self.assertTrue(dlg.set_decision("qty_on_hand", mode="overwrite", checked=True))
        self.assertTrue(dlg.apply_current())
        db = idb.DatabaseRegistry(base_dir=self.dbdir).open("Snacks")
        try:
            row = db.get(UPC_A)
            self.assertIsNotNone(row)
            self.assertEqual(row["title"], "Cola 2 L")
            self.assertEqual(row["category"], "Beverages")
            self.assertEqual(row["quantity_on_hand"], 12)
            self.assertEqual(row["back_stock"], 0)
            self.assertEqual(row["shelf_stock"], 12)
        finally:
            db.close()
        # Current (Default) database row must be untouched.
        self.assertEqual(w.db.get(UPC_A)["title"], "Local Cola")
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 2)
        self.assertIn(
            f"Populated product {UPC_A} in Snacks from CoPOS: title, brand, "
            "vendor, category, size, srp, cost, quantity_on_hand, shelf_stock, back_stock",
            w.log_text())

    def test_staff_role_quantity_only_and_write_guard(self):
        staff = wf_identity("staff", "sam", "Sam Staff")
        w = self.make_window(identity=staff)
        self.seed(w, w.label, UPC_A, title="Local Cola", qty=2,
                  shelf_stock=2, back_stock=0)
        w.refresh_list()
        dlg = self.open_dialog(w)
        self.assertFalse(dlg.can_edit_meta)
        dlg.local_only_check.setChecked(True)
        dlg.lookup(query_text=UPC_A, target_label="Default")
        self.assertTrue(all(not d["checked"] for d in dlg.decisions[0].values()))
        # Staff cannot check metadata fields, can check qty.
        self.assertFalse(dlg.set_decision("title", checked=True, mode="overwrite"))
        self.assertTrue(dlg.set_decision("qty_on_hand", checked=True, mode="overwrite"))
        self.assertTrue(dlg.apply_current())
        row = w.db.get(UPC_A)
        self.assertEqual(row["title"], "Local Cola")
        self.assertEqual(row["quantity_on_hand"], 12)

    def test_staff_forced_metadata_apply_refused(self):
        staff = wf_identity("staff", "sam", "Sam Staff")
        w = self.make_window(identity=staff)
        self.seed(w, w.label, UPC_A, title="Local Cola", qty=2)
        w.refresh_list()
        dlg = self.open_dialog(w)
        dlg.local_only_check.setChecked(True)
        dlg.lookup(query_text=UPC_A, target_label="Default")
        dlg.decisions[0]["title"] = {"checked": True, "mode": "overwrite"}
        self.assertFalse(dlg.apply_item(0))
        self.assertEqual(dlg.status_label.text(),
                         "Staff role can only amend quantities from CoPOS.")
        self.assertEqual(w.db.get(UPC_A)["title"], "Local Cola")

    def test_read_only_workflow_role_write_blocked(self):
        manager_read = wf_identity(
            "manager", "mia", "Mia Manager", restricted=True,
            aisles=[{"slug": "default", "label": "Default", "access": "read"}])
        w = self.make_window(identity=manager_read)
        self.seed(w, w.label, UPC_A, title="Local Cola", qty=2)
        w.refresh_list()
        dlg = self.open_dialog(w)
        self.assertEqual(dlg.labels, ["Default"])
        dlg.local_only_check.setChecked(True)
        dlg.lookup(query_text=UPC_A, target_label="Default")
        self.assertTrue(dlg.set_decision("qty_on_hand", checked=True, mode="overwrite"))
        self.assertFalse(dlg.apply_current())
        self.assertEqual(dlg.status_label.text(),
                         "Your workflow role cannot write to 'Default'.")
        self.assertEqual(w.db.get(UPC_A)["quantity_on_hand"], 2)

    def test_apply_all_ready_success_and_failure_reporting(self):
        w = self.make_window()
        self.seed(w, w.label, UPC_A, title="Local Cola", qty=2)
        self.seed(w, w.label, UPC_D, title="Ghost Local", qty=2,
                  category="Beverages")
        w.refresh_list()
        dlg = self.open_dialog(w)
        dlg.local_only_check.setChecked(True)
        dlg.lookup(query_text=f"{UPC_A} {UPC_D}", target_label="Default")
        self.assertEqual(len(dlg.ready_indices()), 2)
        # Make UPC_D fail because its CoPOS category is unmapped/not preset.
        # (unmapped candidates have has_copos=False; simulate a stale forced
        # category value that reaches apply and fails validation.)
        dlg.select_item(1)
        dlg.items[1]["candidates"]["category"] = {
            "has_copos": True, "copos": "Ghost Aisle", "has_current": True,
            "current": "Beverages", "differs": True,
        }
        dlg.decisions[1]["category"] = {"checked": True, "mode": "overwrite"}
        dlg.current_index = None
        applied = dlg.apply_all_ready()
        self.assertEqual(applied, 1)
        self.assertEqual(
            dlg.status_label.text(),
            f"Applied 1 of 2; failed: {UPC_D} (existing values kept).")
        # Default title decision is Keep (local value already present).
        self.assertEqual(w.db.get(UPC_A)["title"], "Local Cola")
        self.assertEqual(w.db.get(UPC_A)["vendor"], "BevDist")
        self.assertEqual(w.db.get(UPC_D)["title"], "Ghost Local")
        self.assertEqual(w.db.get(UPC_D)["category"], "Beverages")
        self.assertTrue(dlg.items[0]["applied"])
        self.assertFalse(dlg.items[1]["applied"])
        self.assertEqual(dlg.items_table.item(0, 1).text(), "Applied")
        # Nothing left ready -> no-op message.
        dlg.items[1]["applied"] = True
        self.assertEqual(dlg.apply_all_ready(), 0)
        self.assertEqual(dlg.status_label.text(),
                         "No checked fields would change on any product.")

    def test_apply_all_ready_success_path_and_refresh(self):
        w = self.make_window()
        self.seed(w, w.label, UPC_A, title="Local Cola", qty=2)
        self.seed(w, "Snacks", UPC_B, title="Old Chips", qty=1)
        w.refresh_list()
        dlg = self.open_dialog(w)
        dlg.local_only_check.setChecked(True)
        dlg.lookup(query_text=f"{UPC_A} {UPC_B}", target_label="Default")
        # UPC_B is not in Default -> only UPC_A ready.
        self.assertEqual(dlg.ready_indices(), [0])
        with mock.patch.object(w, "refresh_list", wraps=w.refresh_list) as spy:
            applied = dlg.apply_all_ready()
            self.assertGreaterEqual(spy.call_count, 1)
        self.assertEqual(applied, 1)
        self.assertEqual(
            dlg.status_label.text(),
            "Applied 1 of 1 product(s) through the normal inventory edit path.")
        self.assertEqual(w.db.get(UPC_A)["title"], "Local Cola")
        self.assertEqual(w.db.get(UPC_A)["vendor"], "BevDist")
        self.assertEqual(dlg.items[0]["applied"], True)
        # Explicit target of Snacks makes UPC_B ready too.
        dlg.lookup(query_text=UPC_B, target_label="Snacks")
        self.assertEqual(dlg.ready_indices(), [0])
        self.assertEqual(dlg.apply_all_ready(), 1)
        db = idb.DatabaseRegistry(base_dir=self.dbdir).open("Snacks")
        try:
            self.assertEqual(db.get(UPC_B)["title"], "Old Chips")
            self.assertEqual(db.get(UPC_B)["vendor"], "SnackCo")
        finally:
            db.close()

    def test_open_dialog_reuses_visible_window_and_close(self):
        w = self.make_window()
        w.refresh_list()
        dlg = cp.open_copos_populate_dialog(w, copos_db=str(self.sim_path))
        self._dialogs.append(dlg)
        self.assertIs(dlg, getattr(w, "_copos_populate_dialog"))
        self.assertTrue(dlg.isVisible())
        again = cp.open_copos_populate_dialog(w, copos_db=str(self.sim_path))
        self.assertIs(again, dlg)
        dlg.close()
        APP.processEvents()
        fresh = cp.open_copos_populate_dialog(w, copos_db=str(self.sim_path))
        self._dialogs.append(fresh)
        self.assertIsNot(fresh, dlg)
        self.assertTrue(fresh.isVisible())
        # Explicit app.copos_db_path is picked up when no argument is passed.
        w.copos_db_path = str(self.sim_path)
        fresh.close()
        APP.processEvents()
        third = cp.open_copos_populate_dialog(w)
        self._dialogs.append(third)
        third.local_only_check.setChecked(True)
        items = third.lookup(query_text=UPC_A, target_label="Default")
        self.assertEqual(items[0]["status"], "not_in_inventory")


if __name__ == "__main__":
    unittest.main()
