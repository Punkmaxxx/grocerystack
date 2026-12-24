#!/usr/bin/env python3
"""Offline (Qt offscreen) tests for apps/inventory/workflow_tools.py.

Run from pyside6-conversion:
    QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover \
        -s apps/inventory/tests -p 'test_workflow_tools.py' -v
"""
from __future__ import annotations

import copy
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent
REPO = APP_DIR.parent
for _p in (str(APP_DIR), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from suiteqt.theme import apply_theme  # noqa: E402

from bridge import workflow_client as wc  # noqa: E402
import workflow_tools as wt  # noqa: E402
from workflow_tools import (  # noqa: E402
    RESULT_LABELS,
    STATUS_LABELS,
    CategoryChangesWindow,
    PriceBatchesWindow,
    open_category_changes_window,
    open_price_batches_window,
    rpa_user,
)

APP = QApplication.instance() or QApplication([])
apply_theme(APP)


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


class FakeWorkflowClient:
    """No-network WorkflowClient double recording every API call."""

    def __init__(self, identity=None, signed_in=True):
        self.identity = identity
        self.signed_in = bool(signed_in)
        self.last_error = ""
        self.calls = []
        self.errors = {}
        self.list_batches_result = {"batches": [], "can_approve": False}
        self.get_batch_result = {}
        self.create_batch_result = None
        self.update_batch_result = None
        self.action_result = {}
        self.audit_result = {}
        self.category_list_result = {"requests": [], "audit": {}, "can_approve": False}
        self.preview_result = {}
        self.create_request_result = None
        self.category_action_result = {}

    def _resolve(self, value):
        if callable(value):
            value = value()
        return copy.deepcopy(value)

    def _fail(self, key):
        exc = self.errors.get(key)
        if exc is None:
            return
        if callable(exc):
            exc = exc()
        if exc:
            raise exc

    # -- price batches ------------------------------------------------------
    def list_price_batches(self, status=""):
        self.calls.append(("list_price_batches", status))
        self._fail("list_price_batches")
        return self._resolve(self.list_batches_result)

    def get_price_batch(self, batch_id):
        self.calls.append(("get_price_batch", batch_id))
        self._fail("get_price_batch")
        return self._resolve(self.get_batch_result)

    def create_price_batch(self, payload):
        self.calls.append(("create_price_batch", copy.deepcopy(payload)))
        self._fail("create_price_batch")
        return self._resolve(self.create_batch_result)

    def update_price_batch(self, batch_id, payload):
        self.calls.append(("update_price_batch", batch_id, copy.deepcopy(payload)))
        self._fail("update_price_batch")
        return self._resolve(self.update_batch_result)

    def price_batch_action(self, batch_id, action):
        self.calls.append(("price_batch_action", batch_id, action))
        self._fail("price_batch_action")
        return self._resolve(self.action_result)

    # -- category changes ---------------------------------------------------
    def category_audit(self):
        self.calls.append(("category_audit",))
        self._fail("category_audit")
        return self._resolve(self.audit_result)

    def list_category_changes(self):
        self.calls.append(("list_category_changes",))
        self._fail("list_category_changes")
        return self._resolve(self.category_list_result)

    def preview_category_change(self, old_name, new_name):
        self.calls.append(("preview_category_change", old_name, new_name))
        self._fail("preview_category_change")
        return self._resolve(self.preview_result)

    def create_category_change(self, old_name, new_name, note=""):
        self.calls.append(("create_category_change", old_name, new_name, note))
        self._fail("create_category_change")
        return self._resolve(self.create_request_result)

    def category_change_action(self, request_id, action):
        self.calls.append(("category_change_action", request_id, action))
        self._fail("category_change_action")
        return self._resolve(self.category_action_result)

    def names(self):
        return [c[0] for c in self.calls]


class FakeApp:
    def __init__(self, client, identity):
        self.workflow_client = client
        self.workflow_identity = identity
        self.logs = []
        self.refreshes = 0
        self.confirm_calls = []
        self.confirm_result = True

    def _log(self, msg):
        self.logs.append(msg)

    def refresh_list(self, *args, **kwargs):
        self.refreshes += 1

    def ask_confirm(self, title, text):
        self.confirm_calls.append((title, text))
        return self.confirm_result


def batch_detail(batch_id=7, status="draft", title="Winter prices", **extra):
    batch = {
        "id": batch_id,
        "status": status,
        "title": title,
        "effective_date": "2026-01-15",
        "note": "Quarterly update",
        "rev": 4,
        "lines": [],
        "created_by_name": "Mona Manager",
        "updated_at": "2026-12-20T15:04:05Z",
    }
    batch.update(extra)
    return batch


def line_of(line_id=101, **extra):
    line = {
        "id": line_id,
        "db_slug": "dairy",
        "upc": "000000000017",
        "title": "Milk",
        "base_srp": 3.5,
        "base_cost": 2.1,
        "new_srp": 4.0,
        "new_cost": None,
        "result": "pending",
    }
    line.update(extra)
    return line


def category_audit_payload(count=3, pending=0):
    return {
        "categories": [
            {"name": "Dairy", "count": count, "in_registry": True,
             "dbs": [{"label": "Dairy", "count": count}]},
            {"name": "Frozen", "count": 1, "in_registry": True,
             "dbs": [{"label": "Frozen", "count": 1}]},
        ],
        "missing_registry": [],
        "unused_registry": [],
        "near_variants": [],
        "pending_requests": pending,
    }


class WorkflowToolsTest(unittest.TestCase):
    def setUp(self):
        self._widgets = []

    def tearDown(self):
        for w in self._widgets:
            try:
                w.close()
                w.deleteLater()
            except Exception:
                pass
        QApplication.processEvents()

    def track(self, widget):
        self._widgets.append(widget)
        return widget

    def make_pb(self, role="admin", *, identity=None, fake=None, app=None,
                aisles=None, name=None):
        fake = fake or FakeWorkflowClient()
        if identity is None:
            identity = wf_identity(role, display_name=name, aisles=aisles)
        if app is None:
            app = FakeApp(fake, identity)
        win = self.track(PriceBatchesWindow(app=app, client=fake, identity=identity))
        return win, fake, app, identity

    def make_cat(self, role="admin", *, identity=None, fake=None, app=None, name=None):
        fake = fake or FakeWorkflowClient()
        if identity is None:
            identity = wf_identity(role, display_name=name)
        if app is None:
            app = FakeApp(fake, identity)
        win = self.track(CategoryChangesWindow(
            app=app, client=fake, identity=identity))
        return win, fake, app, identity

    # -- price batches: helpers/list ---------------------------------------
    def test_price_list_render_user_status_columns_and_open(self):
        fake = FakeWorkflowClient()
        fake.list_batches_result = {
            "batches": [
                {"id": 7, "status": "draft", "title": "Winter prices",
                 "effective_date": "2026-01-15", "line_count": 2,
                 "created_by_name": "Mona Manager",
                 "updated_at": "2026-12-20T15:04:05Z"},
                {"id": 8, "status": "rolled_back", "title": "",
                 "effective_date": None, "line_count": 0,
                 "created_by_username": "ada",
                 "updated_at": None},
            ],
            "can_approve": True,
            "auto_applied": ["#12"],
        }
        win, fake, app, ident = self.make_pb(
            "manager", fake=fake, name="Mona Manager")
        self.assertEqual(win.windowTitle(), "Price batches — staged SRP/Cost changes")
        self.assertFalse(win.isModal())
        self.assertEqual(win.user_label.text(), "Mona Manager · Manager")
        self.assertEqual(
            win.status_label.text(),
            "Connected · 2 batch(es) · auto-applied ['#12']")
        self.assertEqual(win.list_model.rowCount(), 2)
        headers = [win.list_model.headerData(i, Qt.Orientation.Horizontal)
                   for i in range(win.list_model.columnCount())]
        self.assertEqual(headers, ["#", "Status", "Title", "Effective",
                                   "Lines", "Created by", "Updated"])
        row0 = [win.list_model.data(win.list_model.index(0, c))
                for c in range(7)]
        self.assertEqual(row0, ["7", "Draft", "Winter prices", "2026-01-15",
                                "2", "Mona Manager", "2026-12-20 15:04:05"])
        row1 = [win.list_model.data(win.list_model.index(1, c))
                for c in range(7)]
        self.assertEqual(row1, ["8", "Rolled back", "", "—", "0", "ada", ""])
        # selecting a row + _open_selected switches to the detail view
        fake.get_batch_result = {"batch": batch_detail(8, status="rolled_back"),
                                 "can_approve": True}
        win.list_table.selectRow(1)
        win._open_selected()
        self.assertEqual(win.detail["id"], 8)
        self.assertIs(win.stack.currentWidget(), win.detail_frame)
        self.assertEqual(fake.calls[-1], ("get_price_batch", 8))
        # back reloads list
        count = len(fake.calls)
        win._back()
        self.assertIsNone(win.detail)
        self.assertIs(win.stack.currentWidget(), win.list_frame)
        self.assertEqual(fake.names()[count:], ["list_price_batches"])
        # double click index opens a batch directly
        fake.get_batch_result = {"batch": batch_detail(7), "can_approve": True}
        win._on_list_double_clicked(win.list_model.index(0, 0))
        self.assertEqual(win.detail["id"], 7)
        self.assertEqual(fake.calls[-1], ("get_price_batch", 7))

    def test_price_role_gates_readonly_staff_and_signed_out(self):
        for role in ("readonly", "staff"):
            fake = FakeWorkflowClient()
            win, fake, app, ident = self.make_pb(role, fake=fake)
            self.assertEqual(
                win.status_label.text(),
                "Price batches require a manager or admin account.")
            self.assertEqual(fake.calls, [])
            self.assertEqual(win.list_model.rowCount(), 0)
        # signed out: app identity None + explicit None
        fake = FakeWorkflowClient()
        app = FakeApp(fake, None)
        win = self.track(PriceBatchesWindow(app=app, client=fake, identity=None))
        self.assertEqual(win.user_label.text(), "Not signed in")
        self.assertEqual(win.status_label.text(),
                         "Price batches require a manager or admin account.")
        self.assertEqual(fake.calls, [])
        # app=None with client + identity still works
        fake2 = FakeWorkflowClient()
        fake2.list_batches_result = {"batches": [], "can_approve": False}
        ident = wf_identity("admin", display_name="Ada Admin")
        win2 = self.track(PriceBatchesWindow(
            parent=None, app=None, client=fake2, identity=ident))
        self.assertEqual(win2.user_label.text(), "Ada Admin · Admin")
        self.assertEqual(win2.status_label.text(), "Connected · 0 batch(es)")
        self.assertEqual(fake2.names(), ["list_price_batches"])

    def test_price_list_api_error_status_and_refresh(self):
        fake = FakeWorkflowClient()
        fake.errors["list_price_batches"] = wc.WorkflowError("Server down", 503)
        win, fake, _, _ = self.make_pb("admin", fake=fake)
        self.assertEqual(win.status_label.text(), "Server down")
        # clear error, refresh reloads list
        fake.errors.pop("list_price_batches")
        fake.list_batches_result = {"batches": [{"id": 1, "status": "draft"}],
                                    "can_approve": True}
        win.refresh_all()
        self.assertEqual(win.status_label.text(), "Connected · 1 batch(es)")
        self.assertEqual(win.list_model.rowCount(), 1)

    # -- price batches: detail and action visibility ------------------------
    def test_price_detail_render_fields_lines_and_combo(self):
        fake = FakeWorkflowClient()
        fake.get_batch_result = {
            "batch": batch_detail(7, lines=[
                line_of(101),
                line_of(102, db_slug="frozen", upc="000000000024",
                        title=None, base_srp=None, base_cost=1.25,
                        new_srp=None, new_cost=1.5, result="applied",
                        result_detail="ok"),
            ]),
            "can_approve": True,
        }
        aisles = [
            {"slug": "dairy", "label": "Dairy", "access": "write"},
            {"slug": "frozen", "label": "Frozen", "access": "read"},
            {"slug": "bulk", "label": None, "access": "manage"},
        ]
        win, fake, app, ident = self.make_pb(
            "manager", fake=fake, name="Mona Manager", aisles=aisles)
        win.load_detail(7)
        self.assertIs(win.stack.currentWidget(), win.detail_frame)
        self.assertEqual(win.detail_title_label.text(),
                         "Batch #7 · Winter prices")
        self.assertEqual(win.detail_status_label.text(), "Draft")
        self.assertEqual(win.title_entry.text(), "Winter prices")
        self.assertEqual(win.date_entry.text(), "2026-01-15")
        self.assertEqual(win.note_entry.text(), "Quarterly update")
        self.assertTrue(win.title_entry.isEnabled())
        self.assertTrue(win.date_entry.isEnabled())
        self.assertTrue(win.note_entry.isEnabled())
        self.assertTrue(win.btn_save_header.isEnabled())
        self.assertFalse(win.add_frame.isHidden())
        # manager: only write/manage aisles appear, admin sees all
        combo = [win.aisle_combo.itemText(i)
                 for i in range(win.aisle_combo.count())]
        self.assertEqual(combo, ["Auto-detect aisle (by UPC)",
                                 "Dairy [dairy]", "bulk [bulk]"])
        self.assertEqual(win.aisle_combo.currentText(),
                         "Auto-detect aisle (by UPC)")
        # lines table wording
        self.assertEqual(win.lines_model.rowCount(), 2)
        l0 = [win.lines_model.data(win.lines_model.index(0, c))
              for c in range(6)]
        self.assertEqual(l0, ["dairy", "000000000017", "Milk",
                              "$3.50 / $2.10", "$4.00 / —", "Pending"])
        l1 = [win.lines_model.data(win.lines_model.index(1, c))
              for c in range(6)]
        self.assertEqual(l1, ["frozen", "000000000024", "—",
                              "— / $1.25", "— / $1.50", "Applied — ok"])
        # manager (non-admin) draft: approve hidden, admin hint
        self.assertTrue(win.btn_approve.isHidden())
        self.assertTrue(win.btn_apply.isHidden())
        self.assertTrue(win.btn_rollback.isHidden())
        self.assertEqual(win.action_hint_label.text(),
                         "Admin approval/apply/rollback required.")
        # admin draft shows Approve and all aisles in combo
        fake.get_batch_result["batch"]["status"] = "draft"
        win_admin, _, _, _ = self.make_pb(
            "admin", fake=fake, aisles=aisles, name="Ada Admin")
        win_admin.load_detail(7)
        self.assertFalse(win_admin.btn_approve.isHidden())
        self.assertTrue(win_admin.btn_apply.isHidden())
        self.assertEqual(win_admin.action_hint_label.text(), "")
        combo_admin = [win_admin.aisle_combo.itemText(i)
                       for i in range(win_admin.aisle_combo.count())]
        self.assertEqual(combo_admin, ["Auto-detect aisle (by UPC)",
                                       "Dairy [dairy]", "Frozen [frozen]",
                                       "bulk [bulk]"])

    def test_price_detail_status_action_visibility_rules(self):
        cases = [
            ("scheduled", {"effective_date": "2000-01-01"}, "admin",
             {"approve": False, "apply": True, "rollback": False},
             "Auto-applies on 2000-01-01 when due. Apply now available when due."),
            ("scheduled", {"effective_date": "2999-12-31"}, "admin",
             {"approve": False, "apply": False, "rollback": False},
             "Auto-applies on 2999-12-31 when due. Apply now available when due."),
            ("scheduled", {"effective_date": "2000-01-01"}, "manager",
             {"approve": False, "apply": False, "rollback": False},
             "Auto-applies on 2000-01-01 when due."),
            ("approved", {}, "admin",
             {"approve": False, "apply": True, "rollback": False}, ""),
            ("applied", {}, "admin",
             {"approve": False, "apply": False, "rollback": True},
             "Rollback restores previous SRP/Cost unless changed since apply."),
            ("rolled_back",
             {"rolled_back_by": "Ada Admin", "rolled_back_at": "2026-12-21T10:00:00Z"},
             "admin", {"approve": False, "apply": False, "rollback": False},
             "Rolled back by Ada Admin · 2026-12-21 10:00:00"),
        ]
        for status, extra, role, expected_vis, expected_hint in cases:
            with self.subTest(status=status, role=role, extra=extra):
                fake = FakeWorkflowClient()
                fake.get_batch_result = {
                    "batch": batch_detail(7, status=status, **extra),
                    "can_approve": True,
                }
                win, _, _, _ = self.make_pb(role, fake=fake)
                win.load_detail(7)
                actual = {
                    "approve": not win.btn_approve.isHidden(),
                    "apply": not win.btn_apply.isHidden(),
                    "rollback": not win.btn_rollback.isHidden(),
                }
                self.assertEqual(actual, expected_vis)
                self.assertEqual(win.action_hint_label.text(), expected_hint)
                # non-draft disables header fields and hides add form
                if status != "draft":
                    self.assertFalse(win.title_entry.isEnabled())
                    self.assertFalse(win.note_entry.isEnabled())
                    self.assertFalse(win.btn_save_header.isEnabled())
                    self.assertTrue(win.add_frame.isHidden())

    def test_price_new_batch_draft_create_and_errors(self):
        fake = FakeWorkflowClient()
        fake.create_batch_result = {"id": 9, "title": "Summer"}
        fake.get_batch_result = {
            "batch": batch_detail(9, title="Summer", status="draft", lines=[]),
            "can_approve": True,
        }
        win, fake, app, _ = self.make_pb("manager", fake=fake)
        before = len(fake.calls)
        result = win._new_batch("  Summer  ")
        self.assertEqual(result["id"], 9)
        self.assertIn(("create_price_batch", {"title": "Summer", "lines": []}),
                      fake.calls[before:])
        self.assertIn(("list_price_batches", ""), fake.calls[before:])
        self.assertIn(("get_price_batch", 9), fake.calls[before:])
        self.assertEqual(win.detail["id"], 9)
        self.assertEqual(win.status_label.text(),
                         "Draft #9 created — add price lines below.")
        self.assertTrue(any("Draft #9 created" in m for m in app.logs))
        # blank title does nothing
        n = len(fake.calls)
        self.assertIsNone(win._new_batch("   "))
        self.assertEqual(len(fake.calls), n)
        # client error surfaces in status
        fake.errors["create_price_batch"] = wc.WorkflowError("Bad draft", 400)
        self.assertIsNone(win._new_batch("Broken"))
        self.assertEqual(win.status_label.text(), "Bad draft")

    def test_price_save_header_success_and_409_reload(self):
        fake = FakeWorkflowClient()
        fake.get_batch_result = {"batch": batch_detail(7), "can_approve": True}
        win, fake, app, _ = self.make_pb("manager", fake=fake)
        win.load_detail(7)
        win.title_entry.setText("  Updated title  ")
        win.date_entry.setText("2026-02-01")
        win.note_entry.setText("New note")
        updated = batch_detail(7, title="Updated title", effective_date="2026-02-01",
                               note="New note", rev=5)
        fake.update_batch_result = updated
        before = len(fake.calls)
        batch = win._save_header()
        self.assertEqual(batch["rev"], 5)
        self.assertEqual(fake.calls[before], (
            "update_price_batch", 7,
            {"title": "Updated title", "effective_date": "2026-02-01",
             "note": "New note", "base_rev": 4}))
        self.assertEqual(win.detail["rev"], 5)
        self.assertEqual(win.status_label.text(), "Batch header saved.")
        self.assertTrue(any("Batch header saved." in m for m in app.logs))
        # non-draft save is ignored
        win.detail["status"] = "approved"
        n = len(fake.calls)
        self.assertIsNone(win._save_header())
        self.assertEqual(len(fake.calls), n)
        # 409 conflict reloads batch detail from server and keeps error visible
        win.detail["status"] = "draft"
        win.detail["rev"] = 5
        server = batch_detail(7, title="Server title", rev=6)
        fake.get_batch_result = {"batch": server, "can_approve": True}
        fake.errors["update_price_batch"] = wc.WorkflowError("Revision conflict", 409)
        calls_before = len(fake.calls)
        self.assertIsNone(win._save_header())
        self.assertEqual(fake.calls[calls_before][:2],
                         ("update_price_batch", 7))
        self.assertEqual(fake.calls[calls_before + 1], ("get_price_batch", 7))
        self.assertEqual(win.detail["title"], "Server title")
        self.assertEqual(win.detail["rev"], 6)
        self.assertEqual(win.title_entry.text(), "Server title")
        self.assertIn("Revision conflict", win.status_label.text())

    def test_price_add_line_validation_and_409_reload(self):
        fake = FakeWorkflowClient()
        fake.get_batch_result = {
            "batch": batch_detail(7, rev=6, lines=[line_of(101)]),
            "can_approve": True,
        }
        aisles = [{"slug": "dairy", "label": "Dairy", "access": "manage"}]
        win, fake, app, _ = self.make_pb("manager", fake=fake, aisles=aisles)
        win.load_detail(7)
        # select explicit aisle and fill values
        win.aisle_combo.setCurrentText("Dairy [dairy]")
        win.upc_entry.setText(" 000000000024 ")
        win.srp_entry.setText("4.25")
        win.cost_entry.setText("")
        updated = batch_detail(7, rev=7, lines=[
            line_of(101),
            line_of(102, upc="000000000024", new_srp=4.25, new_cost=None),
        ])
        fake.update_batch_result = updated
        before = len(fake.calls)
        batch = win._add_line()
        self.assertEqual(batch["rev"], 7)
        self.assertEqual(fake.calls[before], (
            "update_price_batch", 7,
            {"base_rev": 6,
             "add_lines": [{"db_slug": "dairy", "upc": "000000000024",
                            "new_srp": 4.25, "new_cost": None}]}))
        self.assertEqual(win.upc_entry.text(), "")
        self.assertEqual(win.srp_entry.text(), "")
        self.assertEqual(win.lines_model.rowCount(), 2)
        self.assertEqual(win.status_label.text(), "Line added.")
        # validation errors do not hit the API
        n = len(fake.calls)
        win.upc_entry.setText("000000000031")
        win.srp_entry.setText("")
        win.cost_entry.setText("")
        self.assertIsNone(win._add_line())
        self.assertEqual(win.status_label.text(), "Set a new SRP and/or new Cost.")
        win.srp_entry.setText("-1")
        self.assertIsNone(win._add_line())
        self.assertEqual(win.status_label.text(), "Prices cannot be negative.")
        win.srp_entry.setText("abc")
        self.assertIsNone(win._add_line())
        self.assertEqual(win.status_label.text(),
                         "New SRP/Cost must be numbers (or blank to leave unchanged).")
        self.assertEqual(len(fake.calls), n)
        # auto-detect sends empty db_slug
        fake.update_batch_result = batch_detail(7, rev=8)
        win.aisle_combo.setCurrentIndex(0)
        win.srp_entry.setText("2")
        win._add_line()
        self.assertEqual(fake.calls[-1][2]["add_lines"][0]["db_slug"], "")
        # 409 conflict reloads detail
        win.detail["rev"] = 8
        server = batch_detail(7, rev=9, title="Server title")
        fake.get_batch_result = {"batch": server, "can_approve": True}
        fake.errors["update_price_batch"] = wc.WorkflowError("Conflict", 409)
        calls_before = len(fake.calls)
        win.srp_entry.setText("3")
        self.assertIsNone(win._add_line())
        self.assertEqual(fake.calls[calls_before + 1], ("get_price_batch", 7))
        self.assertEqual(win.detail["rev"], 9)
        self.assertEqual(win.status_label.text(), "Conflict")

    def test_price_remove_line_selection_and_409(self):
        fake = FakeWorkflowClient()
        fake.get_batch_result = {
            "batch": batch_detail(7, rev=4, lines=[line_of(101), line_of(102)]),
            "can_approve": True,
        }
        win, fake, _, _ = self.make_pb("manager", fake=fake)
        win.load_detail(7)
        # no selection -> no API call
        n = len(fake.calls)
        self.assertIsNone(win._remove_line())
        self.assertEqual(len(fake.calls), n)
        win.lines_table.selectRow(0)
        self.assertEqual(win._selected_line_id(), 101)
        fake.update_batch_result = batch_detail(7, rev=5, lines=[line_of(102)])
        before = len(fake.calls)
        self.assertEqual(win._remove_line()["rev"], 5)
        self.assertEqual(fake.calls[before], (
            "update_price_batch", 7,
            {"base_rev": 4, "remove_line_ids": [101]}))
        self.assertEqual(win.lines_model.rowCount(), 1)
        self.assertEqual(win.status_label.text(), "Line removed.")
        # 409 reloads
        win.detail["rev"] = 5
        server = batch_detail(7, rev=6, lines=[line_of(102)])
        fake.get_batch_result = {"batch": server, "can_approve": True}
        fake.errors["update_price_batch"] = wc.WorkflowError("Conflict", 409)
        win.lines_table.selectRow(0)
        calls_before = len(fake.calls)
        self.assertIsNone(win._remove_line())
        self.assertEqual(fake.calls[calls_before + 1], ("get_price_batch", 7))
        self.assertEqual(win.detail["rev"], 6)
        self.assertEqual(win.status_label.text(), "Conflict")

    def test_price_apply_and_rollback_confirm_accept_cancel(self):
        fake = FakeWorkflowClient()
        fake.get_batch_result = {
            "batch": batch_detail(7, status="approved"),
            "can_approve": True,
        }
        win, fake, app, _ = self.make_pb("admin", fake=fake)
        win.load_detail(7)
        # cancel apply
        prompts = []
        win.confirm = lambda title, text: (prompts.append((title, text)) or False)
        self.assertIsNone(win._action("apply"))
        self.assertEqual(prompts[-1], (
            "Apply price batch",
            "Apply this price batch to inventory products now?"))
        self.assertNotIn("price_batch_action", fake.names())
        self.assertEqual(app.refreshes, 0)
        # accept apply
        applied_batch = batch_detail(7, status="applied")
        fake.action_result = {"batch": applied_batch, "applied": 3, "skipped": 1}
        win.confirm = lambda title, text: True
        data = win._action("apply")
        self.assertEqual(data["applied"], 3)
        self.assertIn(("price_batch_action", 7, "apply"), fake.calls)
        self.assertEqual(win.detail["status"], "applied")
        self.assertEqual(win.detail_status_label.text(), "Applied")
        self.assertEqual(win.status_label.text(),
                         "Applied: 3 line(s) changed, 1 skipped.")
        self.assertEqual(app.refreshes, 1)
        self.assertTrue(win.btn_apply.isHidden())
        self.assertFalse(win.btn_rollback.isHidden())
        # rollback cancel + accept
        prompts.clear()
        win.confirm = lambda title, text: (prompts.append((title, text)) or False)
        self.assertIsNone(win._action("rollback"))
        self.assertEqual(prompts[-1], (
            "Roll back price batch",
            "Roll back this applied batch? Lines changed on products since apply are skipped."))
        rolled = batch_detail(7, status="rolled_back",
                              rolled_back_by="Ada Admin",
                              rolled_back_at="2026-12-22T09:00:00Z")
        fake.action_result = {"batch": rolled, "restored": 2, "skipped": 0}
        win.confirm = lambda title, text: True
        win._action("rollback")
        self.assertIn(("price_batch_action", 7, "rollback"), fake.calls)
        self.assertEqual(win.detail["status"], "rolled_back")
        self.assertEqual(win.status_label.text(),
                         "Rolled back: 2 line(s) restored, 0 skipped.")
        self.assertEqual(app.refreshes, 2)
        self.assertEqual(win.action_hint_label.text(),
                         "Rolled back by Ada Admin · 2026-12-22 09:00:00")

    def test_price_approve_action_status_and_error_reload(self):
        fake = FakeWorkflowClient()
        fake.get_batch_result = {
            "batch": batch_detail(7, status="draft"),
            "can_approve": True,
        }
        win, fake, app, _ = self.make_pb("admin", fake=fake)
        win.load_detail(7)
        # approve has no confirmation, uses app ask_confirm hook only if called
        confirmed = []
        win.confirm = lambda title, text: confirmed.append((title, text)) or True
        fake.action_result = {
            "batch": batch_detail(7, status="approved"),
        }
        win._action("approve")
        self.assertEqual(confirmed, [])
        self.assertEqual(fake.calls[-1], ("price_batch_action", 7, "approve"))
        self.assertEqual(win.status_label.text(), "Approved — Approved — ready.")
        self.assertTrue(win.btn_approve.isHidden())
        self.assertFalse(win.btn_apply.isHidden())
        self.assertEqual(app.refreshes, 0)
        # action error reloads detail and keeps error text visible
        fake.get_batch_result = {
            "batch": batch_detail(7, status="approved", title="Fresh from server"),
            "can_approve": True,
        }
        fake.errors["price_batch_action"] = wc.WorkflowError("Forbidden", 403)
        before = len(fake.calls)
        self.assertIsNone(win._action("apply"))
        self.assertEqual(fake.calls[before], ("price_batch_action", 7, "apply"))
        self.assertEqual(fake.calls[before + 1], ("get_price_batch", 7))
        self.assertEqual(win.detail["title"], "Fresh from server")
        self.assertEqual(win.status_label.text(), "Forbidden")
        # detail load error keeps previous view and shows status
        fake.errors["get_price_batch"] = wc.WorkflowError("Not found", 404)
        self.assertIsNone(win.load_detail(999))
        self.assertEqual(win.status_label.text(), "Not found")

    def test_price_app_confirm_hook_and_helpers(self):
        # app.ask_confirm is the default confirm hook when app provides one
        fake = FakeWorkflowClient()
        fake.get_batch_result = {
            "batch": batch_detail(7, status="approved"),
            "can_approve": True,
        }
        win, fake, app, _ = self.make_pb("admin", fake=fake)
        win.load_detail(7)
        app.confirm_result = False
        fake.action_result = {"batch": batch_detail(7, status="applied")}
        win._action("apply")
        self.assertEqual(app.confirm_calls[-1], (
            "Apply price batch",
            "Apply this price batch to inventory products now?"))
        self.assertNotIn("price_batch_action", fake.names())
        # helper functions / constants
        self.assertEqual(rpa_user({"user": {"role": "admin"}}), {"role": "admin"})
        self.assertEqual(rpa_user(None), {})
        self.assertEqual(rpa_user({"role": "admin"}), {})
        self.assertEqual(STATUS_LABELS["approved"], "Approved — ready")
        self.assertEqual(RESULT_LABELS["conflict"], "Skipped (conflict)")
        self.assertEqual(wt.money(None), "—")
        self.assertEqual(wt.money(3.5), "$3.50")
        self.assertEqual(wt.money("x"), "x")
        self.assertIsNone(wt._parse_price(""))
        self.assertEqual(wt._parse_price(" 2.5 "), 2.5)

    # -- category changes ---------------------------------------------------
    def test_category_role_gates_and_list_load(self):
        for role in ("readonly", "staff"):
            fake = FakeWorkflowClient()
            win, fake, app, _ = self.make_cat(role, fake=fake)
            self.assertEqual(
                win.status_label.text(),
                "Category approval requires a manager or admin account.")
            self.assertEqual(fake.calls, [])
        fake = FakeWorkflowClient()
        app = FakeApp(fake, None)
        win = self.track(CategoryChangesWindow(app=app, client=fake, identity=None))
        self.assertEqual(win.user_label.text(), "Not signed in")
        self.assertEqual(win.status_label.text(),
                         "Category approval requires a manager or admin account.")
        self.assertEqual(fake.calls, [])
        # manager load: tabs, requests table, audit categories
        fake = FakeWorkflowClient()
        fake.category_list_result = {
            "requests": [
                {"id": 12, "old_name": "Dairy", "new_name": "Milk & Dairy",
                 "status": "pending", "requested_by_name": "Mona Manager",
                 "note": "Merge labels",
                 "preview": {"product_count": 4}},
                {"id": 13, "old_name": "Frozen", "new_name": "Freezer",
                 "status": "approved", "requested_by_username": "ada",
                 "note": "", "preview": {}},
            ],
            "audit": category_audit_payload(count=3, pending=1),
            "can_approve": True,
        }
        win, fake, app, _ = self.make_cat(
            "manager", fake=fake, name="Mona Manager")
        self.assertEqual(win.windowTitle(), "Categories — parity & approval")
        self.assertFalse(win.isModal())
        self.assertEqual(win.user_label.text(), "Mona Manager · Manager")
        self.assertEqual(win.status_label.text(), "Connected · 2 request(s)")
        self.assertEqual(win.tabs.count(), 2)
        self.assertEqual(win.tabs.tabText(0), "Approval requests")
        self.assertEqual(win.tabs.tabText(1), "Registry & audit")
        self.assertEqual(win.req_model.rowCount(), 2)
        headers = [win.req_model.headerData(i, Qt.Orientation.Horizontal)
                   for i in range(win.req_model.columnCount())]
        self.assertEqual(headers, ["#", "Old → New", "Status", "Products",
                                   "Requested by", "Note"])
        r0 = [win.req_model.data(win.req_model.index(0, c)) for c in range(6)]
        self.assertEqual(r0, ["12", "Dairy → Milk & Dairy", "pending", "4",
                              "Mona Manager", "Merge labels"])
        r1 = [win.req_model.data(win.req_model.index(1, c)) for c in range(6)]
        self.assertEqual(r1, ["13", "Frozen → Freezer", "approved", "", "ada", ""])
        combo = [win.source_combo.itemText(i)
                 for i in range(win.source_combo.count())]
        self.assertEqual(combo, ["Dairy (3 products)", "Frozen (1 product)"])
        self.assertEqual(win.source_combo.currentText(), "Dairy (3 products)")
        # manager cannot see approve/reject buttons
        self.assertTrue(win.btn_approve.isHidden())
        self.assertTrue(win.btn_reject.isHidden())
        self.assertFalse(win.btn_submit.isEnabled())
        self.assertEqual(win.preview_label.text(),
                         "Choose a source category and target, then Preview. "
                         "Nothing changes until an admin approves.")

    def test_category_request_selection_enables_buttons_for_admin(self):
        fake = FakeWorkflowClient()
        fake.category_list_result = {
            "requests": [
                {"id": 12, "old_name": "Dairy", "new_name": "Milk & Dairy",
                 "status": "pending", "requested_by_name": "Mona",
                 "preview": {"product_count": 4}},
                {"id": 13, "old_name": "Frozen", "new_name": "Freezer",
                 "status": "approved", "requested_by_name": "Ada",
                 "preview": {"product_count": 2}},
            ],
            "audit": category_audit_payload(),
            "can_approve": True,
        }
        win, fake, app, _ = self.make_cat("admin", fake=fake, name="Ada Admin")
        self.assertFalse(win.btn_approve.isHidden())
        self.assertFalse(win.btn_reject.isHidden())
        # nothing selected yet
        self.assertFalse(win.btn_approve.isEnabled())
        self.assertFalse(win.btn_reject.isEnabled())
        win.req_table.selectRow(0)
        QApplication.processEvents()
        self.assertTrue(win.btn_approve.isEnabled())
        self.assertTrue(win.btn_reject.isEnabled())
        win.req_table.selectRow(1)
        QApplication.processEvents()
        self.assertFalse(win.btn_approve.isEnabled())
        self.assertFalse(win.btn_reject.isEnabled())
        # can_approve false gates buttons even for admin
        fake.category_list_result["can_approve"] = False
        win.load()
        win.req_table.selectRow(0)
        QApplication.processEvents()
        self.assertFalse(win.btn_approve.isEnabled())
        self.assertFalse(win.btn_reject.isEnabled())

    def test_category_preview_success_and_error(self):
        fake = FakeWorkflowClient()
        fake.category_list_result = {
            "requests": [], "audit": category_audit_payload(count=7),
            "can_approve": False,
        }
        fake.preview_result = {
            "old_name": "Dairy",
            "new_name": "Milk & Dairy",
            "product_count": 7,
            "by_db": [{"label": "Dairy", "count": 5},
                      {"label": "Frozen", "count": 2}],
            "old_registry_exists": True,
            "old_registry_deleted": False,
            "new_registry_exists": False,
            "new_registry_deleted": True,
            "warnings": ["Target not in registry", "Old label has accents"],
            "sample": [{"db_slug": "dairy", "upc": f"00000000000{i}",
                        "title": f"Item {i}"} for i in range(6)],
        }
        win, fake, app, _ = self.make_cat("manager", fake=fake)
        self.assertEqual(win.source_combo.currentText(), "Dairy (7 products)")
        win.target_entry.setText(" Milk & Dairy ")
        p = win.do_preview()
        self.assertEqual(p["old_name"], "Dairy")
        self.assertEqual(fake.calls[-1],
                         ("preview_category_change", "Dairy", "Milk & Dairy"))
        text = win.preview_label.text()
        self.assertIn("Preview: Dairy → Milk & Dairy", text)
        self.assertIn("7 product(s) across 2 aisle(s) — Dairy: 5, Frozen: 2", text)
        self.assertIn("Registry: old exists; target will be created "
                      "(deleted, will restore)", text)
        self.assertIn("⚠ Target not in registry", text)
        self.assertIn("⚠ Old label has accents", text)
        self.assertIn("Sample: dairy/00000000000", text)
        self.assertIn("Item 4", text)
        self.assertNotIn("Item 5", text)
        self.assertIn("…", text)
        self.assertTrue(text.endswith(
            "Nothing has changed yet — submit the request, then an admin must approve & apply."))
        self.assertTrue(win.btn_submit.isEnabled())
        self.assertEqual(win.status_label.text(), "Preview ready — nothing changed.")
        # missing source/target
        win.target_entry.setText("")
        n = len(fake.calls)
        self.assertIsNone(win.do_preview())
        self.assertEqual(win.status_label.text(),
                         "Choose a source category and enter a target category name.")
        self.assertEqual(len(fake.calls), n)
        # API failure disables submit and shows the error in the preview text
        fake.errors["preview_category_change"] = wc.WorkflowError("Preview failed", 400)
        win.target_entry.setText("Other")
        self.assertIsNone(win.do_preview())
        self.assertIsNone(win.preview)
        self.assertFalse(win.btn_submit.isEnabled())
        self.assertEqual(win.preview_label.text(), "Preview failed")
        self.assertEqual(win.status_label.text(), "Preview failed")

    def test_category_submit_request_success_and_error(self):
        fake = FakeWorkflowClient()
        fake.category_list_result = {
            "requests": [], "audit": category_audit_payload(),
            "can_approve": False,
        }
        win, fake, app, _ = self.make_cat("manager", fake=fake)
        # submit without preview is refused
        self.assertIsNone(win.submit_request())
        self.assertEqual(win.status_label.text(), "Preview the change first.")
        win.preview = {"old_name": "Dairy", "new_name": "Milk & Dairy"}
        win.note_entry.setText(" merge note ")
        fake.create_request_result = {
            "id": 12, "old_name": "Dairy", "new_name": "Milk & Dairy",
            "status": "pending", "requested_by_name": "Mona Manager",
            "note": "merge note", "preview": {"product_count": 7},
        }
        fake.category_list_result = {
            "requests": [fake.create_request_result],
            "audit": category_audit_payload(pending=1),
            "can_approve": False,
        }
        n = len(fake.calls)
        req = win.submit_request()
        self.assertEqual(req["id"], 12)
        self.assertIn(("create_category_change", "Dairy", "Milk & Dairy", "merge note"),
                      fake.calls[n:])
        self.assertIn(("list_category_changes",), fake.calls[n:])
        self.assertEqual(win.status_label.text(),
                         "Request #12 submitted for admin approval.")
        self.assertFalse(win.btn_submit.isEnabled())
        self.assertIsNone(win.preview)
        self.assertEqual(win.req_model.rowCount(), 1)
        self.assertTrue(any("Request #12 submitted" in m for m in app.logs))
        # error leaves preview intact and surfaces status
        win.preview = {"old_name": "Dairy", "new_name": "Milk & Dairy"}
        fake.errors["create_category_change"] = wc.WorkflowError("Not allowed", 403)
        before = len(fake.calls)
        self.assertIsNone(win.submit_request())
        self.assertEqual(fake.calls[before][0], "create_category_change")
        self.assertEqual(win.status_label.text(), "Not allowed")
        self.assertEqual(win.preview["old_name"], "Dairy")

    def test_category_approve_reject_confirm_roles_and_errors(self):
        fake = FakeWorkflowClient()
        fake.category_list_result = {
            "requests": [
                {"id": 12, "old_name": "Dairy", "new_name": "Milk & Dairy",
                 "status": "pending", "requested_by_name": "Mona",
                 "preview": {"product_count": 4}},
                {"id": 13, "old_name": "Frozen", "new_name": "Freezer",
                 "status": "approved", "requested_by_name": "Ada",
                 "preview": {"product_count": 2}},
            ],
            "audit": category_audit_payload(pending=1),
            "can_approve": True,
        }
        win, fake, app, _ = self.make_cat("admin", fake=fake)
        # no selection
        self.assertIsNone(win.act_on_selected("approve"))
        self.assertEqual(win.status_label.text(), "Select a pending request.")
        # non-pending selection
        win.req_table.selectRow(1)
        self.assertIsNone(win.act_on_selected("approve"))
        self.assertEqual(win.status_label.text(), "Select a pending request.")
        self.assertNotIn("category_change_action", fake.names())
        # pending + confirm cancel
        win.req_table.selectRow(0)
        prompts = []
        win.confirm = lambda title, text: (prompts.append((title, text)) or False)
        self.assertIsNone(win.act_on_selected("approve"))
        self.assertEqual(prompts[-1], (
            "Approve category change",
            "Approve and apply #12: Dairy → Milk & Dairy across ALL active products and aisles?"))
        self.assertNotIn("category_change_action", fake.names())
        # confirm accept
        fake.category_action_result = {
            "result": {"updated": 14,
                       "by_db": [{"db_slug": "dairy"}, {"db_slug": "frozen"}]}}
        fake.category_list_result = {
            "requests": [
                {"id": 13, "old_name": "Frozen", "new_name": "Freezer",
                 "status": "pending", "requested_by_name": "Ada",
                 "preview": {"product_count": 2}},
            ],
            "audit": category_audit_payload(pending=1),
            "can_approve": True,
        }
        win.confirm = lambda title, text: True
        before = len(fake.calls)
        data = win.act_on_selected("approve")
        self.assertEqual(data["result"]["updated"], 14)
        self.assertEqual(fake.calls[before][:3],
                         ("category_change_action", 12, "approve"))
        self.assertEqual(win.status_label.text(),
                         "Applied: 14 product(s) updated across 2 aisle(s).")
        self.assertEqual(app.refreshes, 1)
        self.assertIn(("list_category_changes",), fake.calls[before:])
        # reload cleared selection; select new pending row and reject cancel
        self.assertEqual(win.req_model.rowCount(), 1)
        win.req_table.selectRow(0)
        prompts.clear()
        win.confirm = lambda title, text: (prompts.append((title, text)) or False)
        self.assertIsNone(win.act_on_selected("reject"))
        self.assertEqual(prompts[-1], (
            "Reject category change",
            "Reject request #13? Products stay unchanged."))
        self.assertNotIn(("category_change_action", 13, "reject"), fake.calls)
        # reject accept
        fake.category_action_result = {}
        win.confirm = lambda title, text: True
        before = len(fake.calls)
        win.act_on_selected("reject")
        self.assertEqual(fake.calls[before][:3],
                         ("category_change_action", 13, "reject"))
        self.assertEqual(win.status_label.text(),
                         "Request rejected — product categories unchanged.")
        self.assertEqual(app.refreshes, 1)
        # API error surfaces status and does not reload
        win.confirm = lambda title, text: True
        fake.category_list_result["requests"][0]["status"] = "pending"
        win.load()
        win.req_table.selectRow(0)
        fake.errors["category_change_action"] = wc.WorkflowError("Admin only", 403)
        before = len(fake.calls)
        self.assertIsNone(win.act_on_selected("approve"))
        self.assertEqual(fake.names()[before:], ["category_change_action"])
        self.assertEqual(win.status_label.text(), "Admin only")
        # manager cannot approve even if method called directly
        fake_m = FakeWorkflowClient()
        fake_m.category_list_result = {
            "requests": [{"id": 21, "old_name": "A", "new_name": "B",
                          "status": "pending",
                          "preview": {"product_count": 1}}],
            "audit": category_audit_payload(), "can_approve": True,
        }
        win_m, fake_m, _, _ = self.make_cat("manager", fake=fake_m)
        win_m.req_table.selectRow(0)
        self.assertIsNone(win_m.act_on_selected("approve"))
        self.assertEqual(win_m.status_label.text(),
                         "Admin approval is required.")
        self.assertNotIn("category_change_action", fake_m.names())

    def test_category_registry_audit_tab(self):
        fake = FakeWorkflowClient()
        audit = {
            "categories": [
                {"name": "Dairy", "count": 3, "in_registry": True,
                 "dbs": [{"label": "Dairy", "count": 2},
                         {"label": "Default", "count": 1}]},
                {"name": "Mystery", "count": 1, "in_registry": False,
                 "dbs": [{"label": "Frozen", "count": 1}]},
            ],
            "missing_registry": ["Mystery"],
            "unused_registry": ["Legacy", "Seasonal"],
            "near_variants": [{"a": "Dairy", "b": "Dairy Free",
                               "reason": "similar"}],
            "pending_requests": 2,
        }
        fake.category_list_result = {
            "requests": [], "audit": audit, "can_approve": False,
        }
        win, fake, _, _ = self.make_cat("manager", fake=fake)
        self.assertEqual(
            win.audit_label.text(),
            "2 categories used · 1 used but not in registry · "
            "2 unused registry label(s) · 2 pending request(s)")
        self.assertEqual(
            win.audit_notes_label.text(),
            "Not in registry: Mystery\n"
            "Unused registry labels: Legacy, Seasonal\n"
            "Similar names (manual review): Dairy ↔ Dairy Free (similar)")
        headers = [win.cat_model.headerData(i, Qt.Orientation.Horizontal)
                   for i in range(win.cat_model.columnCount())]
        self.assertEqual(headers, ["Category", "Products", "In registry",
                                   "Aisles (counts)"])
        rows = [[win.cat_model.data(win.cat_model.index(r, c)) for c in range(4)]
                for r in range(win.cat_model.rowCount())]
        self.assertEqual(rows, [
            ["Dairy", "3", "yes", "Dairy (2), Default (1)"],
            ["Mystery", "1", "NO", "Frozen (1)"],
        ])
        combo = [win.source_combo.itemText(i)
                 for i in range(win.source_combo.count())]
        self.assertEqual(combo, ["Dairy (3 products)", "Mystery (1 product)"])
        win.tabs.setCurrentIndex(1)
        self.assertEqual(win.tabs.currentWidget(), win.categories_tab)
        # current source selection is preserved when still valid on reload
        win.source_combo.setCurrentIndex(1)
        win.load()
        self.assertEqual(win.source_combo.currentText(), "Mystery (1 product)")
        # audit notes omit empty lines cleanly
        fake.category_list_result["audit"] = {
            "categories": [], "missing_registry": [], "unused_registry": [],
            "near_variants": [], "pending_requests": 0,
        }
        win.load()
        self.assertEqual(win.audit_label.text(),
                         "0 categories used · 0 used but not in registry · "
                         "0 unused registry label(s) · 0 pending request(s)")
        self.assertEqual(win.audit_notes_label.text(), "")
        self.assertEqual(win.cat_model.rowCount(), 0)
        self.assertEqual(win.source_combo.count(), 0)
        self.assertEqual(win.source_combo.currentIndex(), -1)

    def test_category_load_error_and_refresh_all(self):
        fake = FakeWorkflowClient()
        fake.errors["list_category_changes"] = wc.WorkflowError("Offline", 0)
        win, fake, _, _ = self.make_cat("manager", fake=fake)
        self.assertEqual(win.status_label.text(), "Offline")
        self.assertEqual(win.requests, [])
        fake.errors.pop("list_category_changes")
        fake.category_list_result = {
            "requests": [], "audit": category_audit_payload(), "can_approve": False,
        }
        win.refresh_all()
        self.assertEqual(win.status_label.text(), "Connected · 0 request(s)")
        self.assertEqual(win.source_combo.itemText(0), "Dairy (3 products)")

    # -- open helpers -------------------------------------------------------
    def test_open_helpers_with_app_client_and_hook_kwargs(self):
        # app object path
        fake = FakeWorkflowClient()
        fake.list_batches_result = {"batches": [], "can_approve": False}
        ident = wf_identity("admin", display_name="Ada Admin")
        app = FakeApp(fake, ident)
        win = open_price_batches_window(app=app)
        self.track(win)
        self.assertIsInstance(win, PriceBatchesWindow)
        self.assertTrue(win.isVisible())
        self.assertEqual(win.status_label.text(), "Connected · 0 batch(es)")
        # suiteqt.workflow_ui hook kwargs: client/identity/on_identity/window
        fake2 = FakeWorkflowClient()
        fake2.category_list_result = {
            "requests": [], "audit": category_audit_payload(), "can_approve": False,
        }
        parent = QDialog()
        self.track(parent)
        seen = []
        win2 = open_category_changes_window(
            parent=None, app=None, client=fake2, identity=ident,
            on_identity=lambda i: seen.append(i), window=parent)
        self.track(win2)
        self.assertIsInstance(win2, CategoryChangesWindow)
        self.assertTrue(win2.isVisible())
        self.assertEqual(fake2.names(), ["list_category_changes"])
        # category window with explicit app+client and positional parent
        fake3 = FakeWorkflowClient()
        fake3.category_list_result = {
            "requests": [], "audit": category_audit_payload(), "can_approve": False,
        }
        app3 = FakeApp(fake3, ident)
        win3 = open_category_changes_window(
            parent=parent, app=app3, client=fake3, identity=ident)
        self.track(win3)
        self.assertEqual(win3.refresh_all(), [])
        self.assertEqual(fake3.names(),
                         ["list_category_changes", "list_category_changes"])
        # price helper with app=None and extra hook kwargs (window=parent)
        fake4 = FakeWorkflowClient()
        fake4.list_batches_result = {"batches": [{"id": 5, "status": "draft"}],
                                     "can_approve": False}
        win4 = open_price_batches_window(
            client=fake4, identity=wf_identity("manager"), window=parent,
            on_identity=lambda i: None)
        self.track(win4)
        self.assertIsInstance(win4, PriceBatchesWindow)
        self.assertEqual(win4.status_label.text(), "Connected · 1 batch(es)")


if __name__ == "__main__":
    unittest.main()
