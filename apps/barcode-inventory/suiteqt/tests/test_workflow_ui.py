#!/usr/bin/env python3
"""Offscreen tests for the shared PySide6 workflow window (suiteqt.workflow_ui).

Run from pyside6-conversion:
    QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -p 'test_workflow_ui.py' -v

All tests inject a fake WorkflowClient and never touch the network.
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from suiteqt.theme import apply_theme  # noqa: E402
from suiteqt.upstream import add_repo  # noqa: E402

add_repo("inventory")
import workflow_client as wc  # noqa: E402

from suiteqt.workflow_ui import (  # noqa: E402
    TaskEditor,
    UserEditor,
    WorkflowWindow,
    open_workflow_window,
)

APP = QApplication.instance() or QApplication([])
apply_theme(APP)


def make_identity(role="admin", username=None, display_name=None, permissions=None,
                  restricted=False, aisles=None, must_change_password=False):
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
        "must_change_password": bool(must_change_password),
    }


class FakeWorkflowClient:
    """In-memory WorkflowClient double covering every method the UI calls."""

    def __init__(self, identity=None, signed_in=None):
        self.identity = identity
        self.signed_in = bool(identity is not None if signed_in is None else signed_in)
        self.last_error = ""
        self.calls: list[tuple] = []
        self.restore_calls = 0
        self.sign_in_on_restore = False
        self.account_password = "secret"
        self.inbox_error = None
        self.create_task_error = None
        self.create_user_error = None
        self.update_user_error = None

        self.users_accounts = [
            {"username": "admin", "password": "secret"},
            {"username": "manager", "password": "secret"},
            {"username": "staff", "password": "secret"},
            {"username": "readonly", "password": "secret"},
        ]
        self.directory_data = [
            {"id": 2, "username": "staff", "display_name": "Sam Staff", "role": "staff"},
            {"id": 1, "username": "admin", "display_name": "Ada Admin", "role": "admin"},
        ]
        self.notifications = [
            {"id": 1, "kind": "task_assigned", "title": "Task assigned",
             "created_at": "2026-01-02T10:00:00", "actor_name": "Ada Admin",
             "body": "Please count the dairy shelf", "task_id": 5, "read": False,
             "db_slug": "dairy", "upc": "000000000017"},
            {"id": 2, "kind": "mention", "title": "You were mentioned",
             "created_at": "2026-01-02T11:00:00", "actor_name": "Sam Staff",
             "body": "Check this", "read": False},
            {"id": 3, "kind": "task_comment", "title": "Old note",
             "created_at": "2026-01-01T09:00:00", "actor_name": "System",
             "body": "Old", "read": True},
        ]
        self.tasks = [
            {"id": 5, "title": "Do counts", "status": "open", "priority": "high",
             "task_type": "counts", "assignee_username": "staff",
             "assignee_name": "Sam Staff", "db_slug": "dairy",
             "due_date": "2026-01-05", "upc": "000000000017", "rev": 1,
             "description": "Count shelves", "created_by": "admin",
             "created_by_name": "Ada Admin", "created_at": "2026-01-01T08:00:00"},
            {"id": 6, "title": "Price markdowns", "status": "in_progress",
             "priority": "normal", "task_type": "markdowns",
             "assignee_username": "admin", "assignee_name": "Ada Admin",
             "db_slug": "", "due_date": "", "upc": "", "rev": 2,
             "description": "", "created_by": "admin",
             "created_by_name": "Ada Admin", "created_at": "2026-01-01T09:00:00"},
            {"id": 7, "title": "Finished reset", "status": "done",
             "priority": "low", "task_type": "planogram_reset",
             "assignee_username": "admin", "assignee_name": "Ada Admin",
             "db_slug": "dairy", "due_date": "", "upc": "", "rev": 3,
             "description": "", "created_by": "admin", "created_by_name": "Ada Admin",
             "created_at": "2025-12-30T09:00:00", "completed_by": "admin",
             "completed_at": "2026-01-01T12:00:00"},
        ]
        self.notes = [
            {"id": 11, "task_id": 5, "body": "First note",
             "author_username": "admin", "author_name": "Ada Admin",
             "created_at": "2026-01-02T10:30:00"},
        ]
        self.activity_entries = [
            {"at": "2026-01-02T10:00:00", "actor": "Ada Admin", "action": "scan",
             "db_slug": "dairy", "target": "000000000017", "detail": "qty 3"},
            {"at": "2026-01-02T10:05:00", "actor": "System", "action": "sync",
             "db_slug": "", "target": "cloud", "detail": "merged"},
        ]
        self.users_list = [
            {"id": 1, "username": "admin", "display_name": "Ada Admin",
             "role": "admin", "active": True, "aisles_restricted": False,
             "aisles": [], "email": "ada@example.invalid",
             "notify_email": True, "must_change_password": False},
            {"id": 2, "username": "staff", "display_name": "Sam Staff",
             "role": "staff", "active": True, "aisles_restricted": True,
             "aisles": [{"db_slug": "dairy", "access": "write"}],
             "email": "sam@example.invalid", "notify_email": True,
             "must_change_password": True},
        ]
        self.databases = [
            {"slug": "default", "label": "Default"},
            {"slug": "dairy", "label": "Dairy"},
        ]
        self.access_entries = [
            {"at": "2026-01-02T10:00:00", "source": "access", "actor": "admin",
             "actor_role": "admin", "action": "login", "page": "/dairy/",
             "path": "/dairy/", "client_ip": "10.0.0.1", "device": "desk",
             "user_agent": "UA"},
            {"at": "2026-01-02T10:01:00", "source": "access", "actor": "staff",
             "actor_role": "staff", "action": "dairy", "page": "/dairy/?x=1",
             "path": "/dairy/", "client_ip": "10.0.0.2", "device": "",
             "user_agent": "UA"},
            {"at": "2026-01-02T10:02:00", "source": "changes", "actor": "staff",
             "actor_role": "staff", "action": "edit_product", "db_slug": "dairy",
             "target": "000000000017", "detail": "title", "device": "desk"},
        ]
        self._next_task_id = 100
        self._next_note_id = 50
        self._next_user_id = 10

    # -- session -----------------------------------------------------------
    def _load_state(self):
        self.calls.append(("_load_state",))

    def restore(self):
        self.restore_calls += 1
        self.calls.append(("restore",))
        if self.sign_in_on_restore and self.identity:
            self.signed_in = True
            self.last_error = ""
        return self.identity

    def login(self, username, password):
        self.calls.append(("login", username, password))
        if any(a["username"] == username and a["password"] == password
               for a in self.users_accounts):
            role = username if username in ("admin", "manager", "staff", "readonly") else "staff"
            display = {"admin": "Ada Admin", "manager": "Mona Manager",
                       "staff": "Sam Staff", "readonly": "Rita Readonly"}.get(
                           username, username.title())
            self.identity = make_identity(role, username=username,
                                          display_name=display)
            self.signed_in = True
            self.last_error = ""
            return self.identity
        raise wc.WorkflowError("Invalid username or password.", 401)

    def logout(self):
        self.calls.append(("logout",))
        self.identity = None
        self.signed_in = False

    # -- loaders -----------------------------------------------------------
    def directory(self):
        self.calls.append(("directory",))
        return [dict(u) for u in self.directory_data]

    def inbox(self, limit=100, unread_only=False):
        self.calls.append(("inbox", limit, unread_only))
        if self.inbox_error:
            raise self.inbox_error
        items = [dict(n) for n in self.notifications if not unread_only or not n.get("read")]
        return {"notifications": items,
                "unread_count": sum(0 if n.get("read") else 1 for n in self.notifications)}

    def mark_read(self, ids):
        self.calls.append(("mark_read", list(ids)))
        wanted = {int(i) for i in ids}
        for n in self.notifications:
            if int(n["id"]) in wanted:
                n["read"] = True
        return {"ok": True}

    def mark_all_read(self):
        self.calls.append(("mark_all_read",))
        for n in self.notifications:
            n["read"] = True
        return {"ok": True, "updated": len(self.notifications)}

    def activity(self, limit=100):
        self.calls.append(("activity", limit))
        return [dict(e) for e in self.activity_entries]

    def list_tasks(self, status="active", task_type="", db_slug="", assignee="",
                   include_done=False):
        self.calls.append(("list_tasks", status, task_type, include_done))
        rows = []
        for t in self.tasks:
            if include_done or status == "all":
                pass
            elif status == "active":
                if t.get("status") == "done":
                    continue
            elif t.get("status") != status:
                continue
            if task_type and t.get("task_type") != task_type:
                continue
            rows.append(dict(t))
        return {"tasks": rows}

    def get_task(self, task_id):
        self.calls.append(("get_task", int(task_id)))
        task = next((t for t in self.tasks if int(t["id"]) == int(task_id)), None)
        if task is None:
            raise wc.WorkflowError("Task not found.", 404)
        return dict(task)

    def create_task(self, payload):
        self.calls.append(("create_task", dict(payload)))
        if self.create_task_error:
            raise self.create_task_error
        task = {"id": self._next_task_id, "rev": 1, "title": payload.get("title"),
                "status": payload.get("status") or "open",
                "priority": payload.get("priority") or "normal",
                "task_type": payload.get("task_type") or "custom",
                "assignee_username": payload.get("assignee_username") or "",
                "db_slug": payload.get("db_slug") or "",
                "due_date": payload.get("due_date") or "",
                "upc": payload.get("upc") or "",
                "description": payload.get("description") or "",
                "created_by": (self.identity or {}).get("user", {}).get("username", "admin"),
                "created_at": "2026-01-02T12:00:00"}
        self._next_task_id += 1
        self.tasks.append(task)
        return dict(task)

    def update_task(self, task_id, payload):
        self.calls.append(("update_task", int(task_id), dict(payload)))
        task = next((t for t in self.tasks if int(t["id"]) == int(task_id)), None)
        if task is None:
            raise wc.WorkflowError("Task not found.", 404)
        for key, value in payload.items():
            if key == "base_rev":
                continue
            task[key] = value
        task["rev"] = int(task.get("rev") or 0) + 1
        if payload.get("status") == "done":
            task["completed_by"] = "admin"
            task["completed_at"] = "2026-01-02T12:30:00"
        return dict(task)

    def claim_task(self, task_id):
        self.calls.append(("claim_task", int(task_id)))
        task = next(t for t in self.tasks if int(t["id"]) == int(task_id))
        task["assignee_username"] = (self.identity or {}).get("user", {}).get("username", "")
        task["assignee_name"] = task["assignee_username"]
        return dict(task)

    def unclaim_task(self, task_id):
        self.calls.append(("unclaim_task", int(task_id)))
        task = next(t for t in self.tasks if int(t["id"]) == int(task_id))
        task["assignee_username"] = ""
        task["assignee_name"] = ""
        return dict(task)

    def delete_task(self, task_id):
        self.calls.append(("delete_task", int(task_id)))
        self.tasks = [t for t in self.tasks if int(t["id"]) != int(task_id)]
        return {"ok": True}

    def task_notes(self, task_id):
        self.calls.append(("task_notes", int(task_id)))
        return [dict(n) for n in self.notes if int(n.get("task_id") or 0) == int(task_id)]

    def add_note(self, body, task_id=0, db_slug="", upc=""):
        self.calls.append(("add_note", body, int(task_id)))
        note = {"id": self._next_note_id, "task_id": int(task_id), "body": body,
                "author_username": "admin", "author_name": "Ada Admin",
                "created_at": "2026-01-02T12:45:00"}
        self._next_note_id += 1
        self.notes.append(note)
        return {"ok": True, "id": note["id"]}

    def delete_note(self, note_id):
        self.calls.append(("delete_note", int(note_id)))
        self.notes = [n for n in self.notes if int(n["id"]) != int(note_id)]
        return {"ok": True}

    def list_users(self):
        self.calls.append(("list_users",))
        return {"users": [dict(u) for u in self.users_list],
                "databases": [dict(d) for d in self.databases]}

    def update_user(self, user_id, payload):
        self.calls.append(("update_user", int(user_id), dict(payload)))
        if self.update_user_error:
            raise self.update_user_error
        user = next((u for u in self.users_list if int(u["id"]) == int(user_id)), None)
        if user is None:
            raise wc.WorkflowError("User not found.", 404)
        user.update(payload)
        return dict(user)

    def create_user(self, payload):
        self.calls.append(("create_user", dict(payload)))
        if self.create_user_error:
            raise self.create_user_error
        user = {"id": self._next_user_id, "active": True}
        self._next_user_id += 1
        user.update(payload)
        self.users_list.append(user)
        return dict(user)

    def access_log(self, limit=300, kind="all", query=""):
        self.calls.append(("access_log", limit, kind, query))
        entries = []
        for e in self.access_entries:
            if kind == "access" and e.get("source") != "access":
                continue
            if kind == "changes" and e.get("source") == "access":
                continue
            if query:
                hay = " ".join(str(e.get(k) or "") for k in (
                    "actor", "action", "page", "path", "detail", "db_slug", "target")
                ).lower()
                if query.lower() not in hay:
                    continue
            entries.append(dict(e))
        return {"entries": entries,
                "counts": {"access": 2, "changes": 3}, "total": len(entries)}

    # -- helpers for tests ------------------------------------------------
    def calls_of(self, name):
        return [c for c in self.calls if c[0] == name]


class DummyWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.refreshed = 0

    def refresh_all(self):
        self.refreshed += 1


class WorkflowUITestCase(unittest.TestCase):
    def setUp(self):
        self._widgets: list = []

    def tearDown(self):
        for w in reversed(self._widgets):
            try:
                w.close()
            except Exception:
                pass
        self._widgets.clear()

    def make_window(self, fake=None, identity=None, signed_in=None, app_name="Test Store",
                    on_identity=None, **kwargs) -> tuple[WorkflowWindow, FakeWorkflowClient]:
        fake = fake or FakeWorkflowClient(identity=identity, signed_in=signed_in)
        win = open_workflow_window(
            None, client=fake, on_identity=on_identity, app_name=app_name, **kwargs)
        self._widgets.append(win)
        return win, fake

    def make_admin_window(self, **kwargs):
        ident = make_identity("admin", username="admin", display_name="Ada Admin",
                              aisles=[{"slug": "dairy", "label": "Dairy", "access": "write"}])
        return self.make_window(identity=ident, signed_in=True, **kwargs)


class TestLoginAndIdentity(WorkflowUITestCase):
    def test_sign_in_success_error_and_identity_callback(self):
        identities = []
        win, fake = self.make_window(on_identity=identities.append)
        # unsigned startup: login visible, main hidden, callback(None) fired
        self.assertFalse(win.login_container.isHidden())
        self.assertTrue(win.main_container.isHidden())
        self.assertEqual(win.user_label.text(), "Not signed in")
        self.assertTrue(identities and identities[0] is None)
        # empty fields
        win._submit_login()
        self.assertEqual(win.login_error_label.text(), "Enter your username and password.")
        self.assertFalse(fake.calls_of("login"))
        # bad password -> WorkflowError displayed
        win.login_user_edit.setText("admin")
        win.login_pass_edit.setText("wrong")
        self.assertFalse(win._submit_login())
        self.assertEqual(win.login_error_label.text(), "Invalid username or password.")
        self.assertIsNone(win.identity)
        self.assertEqual(len(fake.calls_of("login")), 1)
        # success
        win.login_pass_edit.setText("secret")
        self.assertTrue(win._submit_login())
        self.assertEqual(win.identity["user"]["username"], "admin")
        self.assertTrue(win.main_container.isVisible() or not win.main_container.isHidden())
        self.assertTrue(win.login_container.isHidden())
        self.assertEqual(win.login_pass_edit.text(), "")
        self.assertEqual(win.login_error_label.text(), "")
        self.assertIn("Ada Admin · Admin · all aisles", win.user_label.text())
        self.assertEqual(win.status_label.text(), "Connected")
        self.assertIs(identities[-1], win.identity)
        self.assertIn(("login", "admin", "secret"), fake.calls)

    def test_offline_last_known_identity_and_restore(self):
        ident = make_identity("manager", username="manager", display_name="Mona Manager",
                              restricted=True,
                              aisles=[{"slug": "dairy", "label": "Dairy", "access": "write"}])
        fake = FakeWorkflowClient(identity=ident, signed_in=False)
        fake.last_error = "Offline — using last-known identity and aisle permissions."
        identities = []
        win, _ = self.make_window(fake=fake, on_identity=identities.append)
        # Window init calls restore, then refresh_all retries it while offline.
        self.assertEqual(fake.restore_calls, 2)
        self.assertFalse(win.main_container.isHidden())
        self.assertIn("last-known identity (offline / sign in required)", win.user_label.text())
        self.assertIn("1 assigned aisle(s)", win.user_label.text())
        self.assertEqual(win.status_label.text(), fake.last_error)
        self.assertIs(identities[-1], ident)
        # refresh_all restores online session -> identity callback + Connected label
        fake.sign_in_on_restore = True
        win.refresh_all()
        self.assertEqual(fake.restore_calls, 3)
        self.assertNotIn("offline", win.user_label.text())
        self.assertEqual(win.status_label.text(), "Connected")
        self.assertEqual(identities.count(ident), 2)

    def test_logout_confirm_show_login_and_refresh_without_identity(self):
        win, fake = self.make_admin_window()
        # confirm declined
        win.confirm = lambda title, text: False
        self.assertFalse(win._logout())
        self.assertFalse(fake.calls_of("logout"))
        self.assertIsNotNone(win.identity)
        # confirmed logout
        win.confirm = lambda title, text: True
        self.assertTrue(win._logout())
        self.assertTrue(fake.calls_of("logout"))
        self.assertIsNone(win.identity)
        self.assertTrue(win.identity_cleared)
        self.assertFalse(win.login_container.isHidden())
        self.assertTrue(win.main_container.isHidden())
        self.assertEqual(win.user_label.text(), "Not signed in")
        fake.last_error = "Session expired."
        win._show_login()
        self.assertEqual(win.login_error_label.text(), "Session expired.")
        self.assertFalse(win.login_error_label.isHidden())
        # refresh_all with no identity makes no loader calls
        before = len(fake.calls)
        win.refresh_all()
        self.assertEqual(len(fake.calls), before)


class TestLoadersTabsAndInboxTasks(WorkflowUITestCase):
    def test_tabs_loaders_inbox_detail_mark_read_and_open_task(self):
        win, fake = self.make_admin_window()
        self.assertEqual([win.notebook.isTabVisible(i) for i in range(5)],
                         [True, True, True, True, True])
        self.assertEqual(win.notebook.tabText(0), "Inbox (2)")
        self.assertEqual(win.unread_label.text(), "2 unread")
        self.assertEqual(win.inbox_model.rowCount(), 2)
        self.assertEqual(win.inbox_model.rows[0]["_kind"], "Assignment")
        self.assertEqual(win.inbox_model.rows[0]["_actor"], "Ada Admin")
        self.assertEqual(win.unread_label.text(), "2 unread")
        # all loaders called
        for name in ("directory", "inbox", "list_tasks", "activity", "list_users",
                     "access_log"):
            self.assertTrue(fake.calls_of(name), name)
        # select inbox -> detail text
        self.assertTrue(win.select_inbox(1))
        win._show_inbox_detail()
        detail = win.inbox_detail.toPlainText()
        self.assertIn("Task assigned", detail)
        self.assertIn("Aisle: Dairy", detail)
        self.assertIn("UPC: 000000000017", detail)
        self.assertIn("Please count the dairy shelf", detail)
        # mark selected read -> reload unread_only True, one unread left
        self.assertTrue(win._mark_selected_read())
        self.assertEqual(fake.calls_of("mark_read")[-1], ("mark_read", [1]))
        self.assertEqual(win.notebook.tabText(0), "Inbox (1)")
        self.assertEqual(win.unread_label.text(), "1 unread")
        # mark all read -> none unread
        self.assertTrue(win._mark_all_read())
        self.assertEqual(fake.calls_of("mark_all_read")[-1], ("mark_all_read",))
        self.assertEqual(win.notebook.tabText(0), "Inbox")
        self.assertEqual(win.unread_label.text(), "0 unread")
        self.assertEqual(win.inbox_model.rowCount(), 0)
        # show read -> unread_only False, all three rows
        win.inbox_show_read_check.setChecked(True)
        self.assertEqual(fake.calls_of("inbox")[-1], ("inbox", 100, False))
        self.assertEqual(win.inbox_model.rowCount(), 3)
        # select task-linked inbox item and open task -> Tasks tab + detail
        self.assertTrue(win.select_inbox(1))
        win._open_inbox_task()
        self.assertEqual(win.notebook.currentIndex(), 1)
        self.assertEqual(win.current_task["id"], 5)
        self.assertIn("#5 · Do counts", win.task_detail_label.text())
        self.assertIn("Aisle: Dairy", win.task_detail_label.text())
        self.assertIn("Assignee: Sam Staff", win.task_detail_label.text())
        self.assertIn("Count shelves", win.task_detail_label.text())
        self.assertEqual(win.notes_model.rowCount(), 1)
        self.assertEqual(win.notes_model.rows[0]["_author_label"], "Ada Admin")

    def test_tasks_filters_selection_and_activity(self):
        win, fake = self.make_admin_window()
        self.assertEqual(win.notebook.tabText(1), "Tasks (2)")
        self.assertEqual(win.tasks_model.rowCount(), 2)
        titles = [r["title"] for r in win.tasks_model.rows]
        self.assertEqual(titles, ["Do counts", "Price markdowns"])
        self.assertEqual(win.tasks_model.rows[0]["_status_label"], "Open")
        self.assertEqual(win.tasks_model.rows[0]["_aisle_label"], "Dairy")
        self.assertEqual(win.tasks_model.rows[1]["_aisle_label"], "Store-wide")
        # filter by task type
        win.task_type_combo.setCurrentText("Counts")
        win.load_tasks()
        self.assertEqual(fake.calls_of("list_tasks")[-1],
                         ("list_tasks", "active", "counts", False))
        self.assertEqual([r["title"] for r in win.tasks_model.rows], ["Do counts"])
        # toggle finished tasks -> done filter + include_done True
        win._toggle_finished_tasks()
        self.assertEqual(win.task_status_combo.currentText(), "Finished tasks")
        self.assertEqual(fake.calls_of("list_tasks")[-1],
                         ("list_tasks", "done", "counts", True))
        # reset type to all and toggle back to active
        win.task_type_combo.setCurrentText("All types")
        win._toggle_finished_tasks()
        self.assertEqual(win.task_status_combo.currentText(), "Active tasks (not finished)")
        self.assertEqual(win.tasks_model.rowCount(), 2)
        # select task row -> detail
        self.assertTrue(win.select_task(6))
        self.assertEqual(win.current_task["id"], 6)
        self.assertIn("#6 · Price markdowns", win.task_detail_label.text())
        self.assertEqual(win.task_detail_status_combo.currentText(), "In progress")
        # activity table
        self.assertEqual(win.activity_model.rowCount(), 2)
        first = win.activity_model.rows[0]
        self.assertEqual(first["_actor"], "Ada Admin")
        self.assertEqual(first["_aisle"], "Dairy")
        self.assertEqual(win.activity_model.rows[1]["_aisle"], "Store-wide")
        win.load_activity()
        self.assertEqual(fake.calls_of("activity")[-1], ("activity", 100))


class TestWorkflowPermissionsAndHooks(WorkflowUITestCase):
    def test_readonly_and_staff_gating_in_workflow_window(self):
        # readonly: no manage tasks/users, admin tabs hidden, hooks disabled
        hook_calls = []
        ident = make_identity("readonly", username="readonly")
        win, _ = self.make_window(
            identity=ident, signed_in=True,
            on_open_price_batches=lambda: hook_calls.append("pb"),
            on_open_category_changes=lambda: hook_calls.append("cat"))
        self.assertEqual([win.notebook.isTabVisible(i) for i in range(5)],
                         [True, True, True, False, False])
        for btn in (win.btn_new_task, win.btn_edit_task, win.btn_delete_task,
                    win.btn_price_batches, win.btn_categories):
            self.assertFalse(btn.isEnabled())
        self.assertIsNone(win._new_task())
        self.assertIsNone(win._edit_task())
        self.assertEqual(win._open_price_batches(), None)
        self.assertEqual(win.status_label.text(),
                         "Price batches require a manager or admin account.")
        self.assertEqual(win._open_category_changes(), None)
        self.assertEqual(win.status_label.text(),
                         "Category approval requires a manager or admin account.")
        self.assertEqual(hook_calls, [])
        # staff: role can write inventory but not manage tasks/users by default
        ident2 = make_identity("staff", username="staff")
        win2, _ = self.make_window(identity=ident2, signed_in=True,
                                   on_open_price_batches=lambda: hook_calls.append("pb2"))
        self.assertFalse(win2.btn_new_task.isEnabled())
        self.assertTrue(win2.notebook.isTabVisible(3) is False)
        self.assertFalse(win2.btn_price_batches.isEnabled())
        # explicit permission overrides role defaults (manager with all admin tabs)
        ident3 = make_identity("manager", username="manager",
                               permissions={"canManageTasks": True, "canManageUsers": True})
        win3, _ = self.make_window(identity=ident3, signed_in=True,
                                   on_open_price_batches=lambda: None)
        self.assertTrue(win3.btn_new_task.isEnabled())
        self.assertTrue(win3.btn_edit_task.isEnabled())
        self.assertTrue(win3.btn_delete_task.isEnabled())
        self.assertTrue(win3.notebook.isTabVisible(3))
        self.assertTrue(win3.notebook.isTabVisible(4))
        self.assertTrue(win3.btn_price_batches.isEnabled())
        self.assertFalse(win3.btn_categories.isEnabled())
        # staff explicit permissions enable task/user admin, but not price batches
        ident3b = make_identity("staff", username="staff",
                                permissions={"canManageTasks": True, "canManageUsers": True})
        win3b, _ = self.make_window(identity=ident3b, signed_in=True,
                                    on_open_price_batches=lambda: None)
        self.assertTrue(win3b.btn_new_task.isEnabled())
        self.assertTrue(win3b.notebook.isTabVisible(3))
        self.assertFalse(win3b.btn_price_batches.isEnabled())
        # explicit permission denial overrides manager/admin role
        ident4 = make_identity("admin", username="admin",
                               permissions={"canManageTasks": False, "canManageUsers": False})
        win4, _ = self.make_window(identity=ident4, signed_in=True)
        self.assertFalse(win4.btn_new_task.isEnabled())
        self.assertFalse(win4.notebook.isTabVisible(3))
        # status update permission: assignee can update own task, others cannot
        ident5 = make_identity("staff", username="staff")
        win5, _ = self.make_window(identity=ident5, signed_in=True)
        self.assertTrue(win5._can_update_task_status({"assignee_username": "staff"}))
        self.assertFalse(win5._can_update_task_status({"assignee_username": "someone"}))
        win5.select_task(5)
        self.assertTrue(win5.task_detail_status_combo.isEnabled())
        self.assertTrue(win5.btn_apply_status.isEnabled())
        win5.select_task(6)  # assigned to admin
        self.assertFalse(win5.task_detail_status_combo.isEnabled())
        self.assertFalse(win5.btn_apply_status.isEnabled())

    def test_price_batch_and_category_hooks(self):
        calls = []
        payload = {}

        def pb(client=None, identity=None, on_identity=None):
            calls.append(("pb", client, identity))
            return "pb-result"

        def cat(client=None):
            calls.append(("cat", client))
            return "cat-result"

        ident = make_identity("manager", username="manager", display_name="Mona Manager")
        win, fake = self.make_window(identity=ident, signed_in=True,
                                     on_open_price_batches=pb,
                                     on_open_category_changes=cat)
        self.assertTrue(win.btn_price_batches.isEnabled())
        self.assertTrue(win.btn_categories.isEnabled())
        self.assertEqual(win._open_price_batches(), "pb-result")
        self.assertEqual(calls[-1], ("pb", fake, ident))
        self.assertEqual(win._open_category_changes(), "cat-result")
        self.assertEqual(calls[-1], ("cat", fake))
        # callback returning a refreshable window is reused on the next click
        dummy = DummyWindow()
        self._widgets.append(dummy)
        calls.clear()
        win.on_open_price_batches = lambda: calls.append("pb2") or dummy
        self.assertIs(win._open_price_batches(), dummy)
        self.assertIs(win._open_price_batches(), dummy)
        self.assertEqual(dummy.refreshed, 1)
        self.assertEqual(calls, ["pb2"])
        # no callbacks -> buttons disabled + descriptive status
        win2, _ = self.make_window(identity=ident, signed_in=True)
        self.assertFalse(win2.btn_price_batches.isEnabled())
        self.assertFalse(win2.btn_categories.isEnabled())
        self.assertIsNone(win2._open_price_batches())
        self.assertEqual(win2.status_label.text(),
                         "Price batches are not available in this app.")
        self.assertIsNone(win2._open_category_changes())
        self.assertEqual(win2.status_label.text(),
                         "Category approval is not available in this app.")
        # button click wiring reaches the hook
        win3, _ = self.make_window(
            identity=ident, signed_in=True,
            on_open_price_batches=lambda: calls.append("clicked"))
        win3.btn_price_batches.click()
        self.assertEqual(calls[-1], "clicked")


class TestTaskActionsAndEditors(WorkflowUITestCase):
    def test_task_status_claim_unclaim_delete(self):
        win, fake = self.make_admin_window()
        win.confirm = lambda title, text: True
        # claim / unclaim selected task
        win.select_task(6)
        self.assertTrue(win._claim_task())
        self.assertEqual(fake.calls_of("claim_task")[-1], ("claim_task", 6))
        self.assertEqual(win.current_task["assignee_username"], "admin")
        self.assertTrue(win._unclaim_task())
        self.assertEqual(fake.calls_of("unclaim_task")[-1], ("unclaim_task", 6))
        self.assertEqual(win.current_task["assignee_username"], "")
        # apply status
        win.select_task(5)
        win.task_detail_status_combo.setCurrentText("Finished")
        self.assertTrue(win._apply_task_status())
        call = fake.calls_of("update_task")[-1]
        self.assertEqual(call[0], "update_task")
        self.assertEqual(call[1], 5)
        self.assertEqual(call[2]["status"], "done")
        self.assertEqual(call[2]["base_rev"], 1)
        self.assertEqual(win.status_label.text(),
                         "Task marked finished — use Finished tasks to view completed work.")
        self.assertEqual(win.current_task["status"], "done")
        # non-done status message
        win.current_task["status"] = "open"
        win.task_detail_status_combo.setCurrentText("In progress")
        win._apply_task_status()
        self.assertEqual(win.status_label.text(), "Task status set to In progress.")
        # delete task: confirm false then true
        win.select_task(6)
        win.confirm = lambda title, text: False
        self.assertFalse(win._delete_task())
        self.assertFalse(fake.calls_of("delete_task"))
        win.confirm = lambda title, text: True
        self.assertTrue(win._delete_task())
        self.assertEqual(fake.calls_of("delete_task")[-1], ("delete_task", 6))
        self.assertEqual(win.status_label.text(), "Task deleted.")
        self.assertIsNone(win.current_task)
        self.assertNotIn(6, [t["id"] for t in win.tasks])

    def test_notes_mentions_and_delete(self):
        win, fake = self.make_admin_window()
        self.assertEqual(win.mention_combo.findText("staff") >= 0, True)
        win.select_task(5)
        self.assertEqual(win.notes_model.rowCount(), 1)
        # mention insert
        win.mention_combo.setCurrentText("staff")
        self.assertTrue(win._insert_mention())
        self.assertEqual(win.note_text.toPlainText(), "@staff ")
        win.note_text.setPlainText("@staff check the dates")
        self.assertTrue(win._post_note())
        self.assertEqual(fake.calls_of("add_note")[-1],
                         ("add_note", "@staff check the dates", 5))
        self.assertEqual(win.note_text.toPlainText(), "")
        self.assertEqual(win.status_label.text(), "Note added.")
        self.assertEqual(win.notes_model.rowCount(), 2)
        self.assertIn("check the dates", win.notes_model.rows[-1]["body"])
        # empty note
        win.note_text.setPlainText("   ")
        self.assertFalse(win._post_note())
        self.assertEqual(win.status_label.text(), "Write a note first.")
        # delete note with confirm
        added_id = fake.notes[-1]["id"]
        self.assertTrue(win.select_note(added_id))
        win.confirm = lambda title, text: False
        self.assertFalse(win._delete_note())
        self.assertFalse(fake.calls_of("delete_note"))
        win.confirm = lambda title, text: True
        self.assertTrue(win._delete_note())
        self.assertEqual(fake.calls_of("delete_note")[-1], ("delete_note", added_id))
        self.assertEqual(win.status_label.text(), "Note deleted.")
        self.assertEqual(win.notes_model.rowCount(), 1)
        # no selected note -> no delete
        win.notes_table.clearSelection()
        self.assertFalse(win._delete_note())

    def test_task_editor_create_edit_validation_and_error(self):
        win, fake = self.make_admin_window()
        editor = win._new_task()
        self.assertIsInstance(editor, TaskEditor)
        self.assertIs(win.task_editor, editor)
        self._widgets.append(editor)
        self.assertEqual(editor.windowTitle(), "New task")
        # empty title validation
        self.assertFalse(editor.save())
        self.assertEqual(editor.error_label.text(), "Task title is required.")
        self.assertFalse(fake.calls_of("create_task"))
        editor.set_field("title", "New counts task")
        editor.set_field("task_type", "Counts")
        editor.set_field("status", "Open")
        editor.set_field("priority", "High")
        editor.set_field("assignee_user_id", "Sam Staff (@staff)")
        editor.set_field("db_slug", "Dairy [dairy] (write)")
        editor.set_field("due_date", "2026-02-01")
        editor.set_field("upc", "000000000024")
        editor.set_field("description", "Count everything")
        self.assertTrue(editor.save())
        call = fake.calls_of("create_task")[-1]
        payload = call[1]
        self.assertEqual(payload["title"], "New counts task")
        self.assertEqual(payload["task_type"], "counts")
        self.assertEqual(payload["status"], "open")
        self.assertEqual(payload["priority"], "high")
        self.assertEqual(payload["assignee_user_id"], 2)
        self.assertEqual(payload["assignee_username"], "")
        self.assertEqual(payload["db_slug"], "dairy")
        self.assertEqual(payload["due_date"], "2026-02-01")
        self.assertEqual(payload["upc"], "000000000024")
        self.assertEqual(payload["description"], "Count everything")
        self.assertIsNotNone(editor.created_task)
        # edit task -> base_rev included, Save task button/title
        win.select_task(5)
        editor2 = win._edit_task()
        self.assertIsInstance(editor2, TaskEditor)
        self._widgets.append(editor2)
        self.assertEqual(editor2.windowTitle(), "Edit task")
        self.assertTrue(editor2.editing)
        self.assertEqual(editor2.title_edit.text(), "Do counts")
        self.assertEqual(editor2.db_slug_combo.currentText(), "Dairy [dairy] (write)")
        editor2.set_field("title", "Do counts carefully")
        self.assertTrue(editor2.save())
        call = fake.calls_of("update_task")[-1]
        self.assertEqual(call[1], 5)
        self.assertEqual(call[2]["title"], "Do counts carefully")
        self.assertEqual(call[2]["base_rev"], 1)
        # WorkflowError shows in the editor
        fake.create_task_error = wc.WorkflowError("Task conflict", 409)
        editor3 = TaskEditor(win, fake, fake.directory_data, [
            {"slug": "dairy", "label": "Dairy", "access": "write"}])
        self._widgets.append(editor3)
        editor3.set_field("title", "Will fail")
        self.assertFalse(editor3.save())
        self.assertEqual(editor3.error_label.text(), "Task conflict")
        self.assertIsNone(editor3.created_task)

    def test_user_editor_create_update_access_and_errors(self):
        win, fake = self.make_admin_window()
        editor = win._new_user()
        self.assertIsInstance(editor, UserEditor)
        self.assertIs(win.user_editor, editor)
        self._widgets.append(editor)
        self.assertEqual(editor.windowTitle(), "Create user")
        self.assertTrue(editor.must_change_check.isChecked())
        self.assertTrue(editor.active_check.isHidden())
        self.assertTrue(editor.username_edit.isEnabled())
        self.assertTrue(editor.notify_check.isChecked())
        # new user validation
        editor.set_field("password", "")
        self.assertFalse(editor.save())
        self.assertEqual(editor.error_label.text(),
                         "Username and password are required for a new user.")
        self.assertFalse(fake.calls_of("create_user"))
        editor.set_field("username", "Newbie")
        editor.set_field("password", "pw123")
        editor.set_field("display_name", "New Bee")
        editor.set_field("role", "staff")
        editor.set_field("email", "new@example.invalid")
        self.assertTrue(editor.select_aisle("dairy"))
        self.assertEqual(editor.access_combo.currentText(), "none")
        editor.access_combo.setCurrentText("write")
        editor._apply_access()
        self.assertEqual(editor._assign_map["dairy"], "write")
        dairy_row = next(r for r in range(editor.assign_table.rowCount())
                         if editor.assign_table.item(r, 1).text() == "dairy")
        self.assertEqual(editor.assign_table.item(dairy_row, 2).text(), "write")
        editor.restricted_check.setChecked(True)
        self.assertTrue(editor.save())
        payload = fake.calls_of("create_user")[-1][1]
        self.assertEqual(payload["username"], "newbie")
        self.assertEqual(payload["password"], "pw123")
        self.assertEqual(payload["display_name"], "New Bee")
        self.assertEqual(payload["role"], "staff")
        self.assertEqual(payload["email"], "new@example.invalid")
        self.assertTrue(payload["notify_email"])
        self.assertTrue(payload["aisles_restricted"])
        self.assertTrue(payload["must_change_password"])
        self.assertEqual(payload["aisles"], [{"db_slug": "dairy", "access": "write"}])
        self.assertNotIn("active", payload)
        self.assertEqual(editor.created_user["id"], fake.users_list[-1]["id"])
        self.assertEqual(editor.created_user["username"], "newbie")
        # edit existing user
        self.assertTrue(win.select_user(2))
        editor2 = win._edit_user()
        self._widgets.append(editor2)
        self.assertEqual(editor2.windowTitle(), "Edit staff")
        self.assertFalse(editor2.username_edit.isEnabled())
        self.assertEqual(editor2.username_edit.text(), "staff")
        self.assertEqual(editor2.role_combo.currentText(), "staff")
        self.assertTrue(editor2.restricted_check.isChecked())
        self.assertTrue(editor2.active_check.isChecked())
        self.assertFalse(editor2.active_check.isHidden())
        self.assertTrue(editor2.must_change_check.isChecked())
        self.assertEqual(editor2._assign_map, {"default": "none", "dairy": "write"})
        self.assertTrue(editor2.select_aisle("default"))
        editor2.access_combo.setCurrentText("read")
        editor2._apply_access()
        editor2.set_access("dairy", "manage")
        editor2.set_field("display_name", "Sam Senior")
        editor2.set_field("role", "manager")
        editor2.active_check.setChecked(False)
        self.assertTrue(editor2.save())
        call = fake.calls_of("update_user")[-1]
        self.assertEqual(call[1], 2)
        payload2 = call[2]
        self.assertEqual(payload2["display_name"], "Sam Senior")
        self.assertEqual(payload2["role"], "manager")
        self.assertFalse(payload2["active"])
        self.assertEqual(payload2["aisles"], [
            {"db_slug": "default", "access": "read"},
            {"db_slug": "dairy", "access": "manage"},
        ])
        self.assertNotIn("username", payload2)
        self.assertNotIn("password", payload2)
        # WorkflowError display
        fake.update_user_error = wc.WorkflowError("Cannot update user", 403)
        editor3 = UserEditor(win, fake, fake.databases, user=fake.users_list[1])
        self._widgets.append(editor3)
        self.assertFalse(editor3.save())
        self.assertEqual(editor3.error_label.text(), "Cannot update user")

    def test_user_editor_permission_toggles_and_role_defaults(self):
        win, fake = self.make_admin_window()
        editor = win._new_user()
        self._widgets.append(editor)
        # Staff preset defaults: stock writes yes, metadata edit no.
        self.assertTrue(editor.permission_value("canWriteInventory"))
        self.assertFalse(editor.permission_value("canEditProductMetadata"))
        self.assertEqual(len(editor.permission_checks), len(wc.PERMISSION_KEYS))
        editor.set_permission("canEditProductMetadata", True)
        editor.set_permission("canCreateProducts", False)
        self.assertTrue(editor.permission_value("canEditProductMetadata"))
        # Switching the role resets toggles to that role's presets.
        editor.set_field("role", "manager")
        self.assertTrue(editor.permission_value("canEditProductMetadata"))
        self.assertTrue(editor.permission_value("canCreateProducts"))
        editor.set_permission("canDeleteInventory", False)
        editor.set_field("username", "permsuser")
        editor.set_field("password", "pw123")
        self.assertTrue(editor.save())
        payload = fake.calls_of("create_user")[-1][1]
        self.assertEqual(payload["permissions"]["canDeleteInventory"], False)
        self.assertEqual(payload["permissions"]["canEditProductMetadata"], True)
        self.assertEqual(len(payload["permissions"]), len(wc.PERMISSION_KEYS))
        # Edit existing user: explicit override beats role default.
        wins2, fake2 = self.make_admin_window()
        editor2 = UserEditor(wins2, fake2, fake2.databases, user={
            **fake2.users_list[1],
            "permissions": {**wc.default_permissions("staff"), "canEditProductMetadata": True},
        })
        self._widgets.append(editor2)
        self.assertTrue(editor2.permission_value("canEditProductMetadata"))
        self.assertFalse(editor2.permission_value("canDeleteInventory"))
        self.assertTrue(editor2.save())
        payload2 = fake2.calls_of("update_user")[-1][2]
        self.assertTrue(payload2["permissions"]["canEditProductMetadata"])

    def test_users_tab_and_access_log_filters(self):
        win, fake = self.make_admin_window()
        self.assertEqual(win.users_model.rowCount(), 2)
        row0, row1 = win.users_model.rows
        self.assertEqual(row0["_role_label"], "Admin")
        self.assertEqual(row0["_scope_label"], "Unrestricted")
        self.assertEqual(row0["_aisles_label"], "role defaults")
        self.assertEqual(row0["_active_label"], "Yes")
        self.assertEqual(row1["_role_label"], "Staff")
        self.assertEqual(row1["_scope_label"], "Restricted")
        self.assertEqual(row1["_aisles_label"], "dairy (write)")
        # access log rows: access vs change formatting
        self.assertEqual(win.access_model.rowCount(), 3)
        a0 = win.access_model.rows[0]
        self.assertEqual(a0["_source_label"], "Site access")
        self.assertEqual(a0["_action"], "Sign in")
        self.assertEqual(a0["_target"], "/dairy/")
        self.assertIn("IP 10.0.0.1", a0["_detail"])
        self.assertIn("device desk", a0["_detail"])
        self.assertIn("/dairy/", a0["_detail"])
        a1 = win.access_model.rows[1]
        self.assertEqual(a1["_action"], "Page load (dairy)")
        a2 = win.access_model.rows[2]
        self.assertEqual(a2["_source_label"], "Change")
        self.assertEqual(a2["_action"], "edit_product")
        self.assertEqual(a2["_target"], "000000000017")
        self.assertEqual(a2["_role_label"], "Staff")
        self.assertIn("Dairy", a2["_detail"])
        self.assertIn("title", a2["_detail"])
        self.assertIn("device desk", a2["_detail"])
        self.assertEqual(win.access_status_label.text(), "2 site access · 3 changes")
        # filter by kind
        win.access_kind_combo.setCurrentText("Site access only")
        win.load_access_log()
        self.assertEqual(fake.calls_of("access_log")[-1][2], "access")
        self.assertTrue(all(r["_source_label"] == "Site access"
                            for r in win.access_model.rows))
        win.access_kind_combo.setCurrentText("Changes only")
        win.load_access_log()
        self.assertEqual(fake.calls_of("access_log")[-1][2], "changes")
        self.assertEqual(win.access_model.rowCount(), 1)
        # query filter via entry + Apply
        win.access_kind_combo.setCurrentText("Site access + changes")
        win.access_search_entry.setText("dairy")
        win.access_apply_btn.click()
        self.assertEqual(fake.calls_of("access_log")[-1][3], "dairy")
        self.assertEqual(win.access_status_label.text(),
                         "2 site access · 3 changes · filter: dairy")
        self.assertEqual(win.access_model.rowCount(), 3)
        # non-admin with explicit denial never calls access_log
        ident = make_identity("staff", username="staff",
                              permissions={"canManageUsers": False})
        win2, fake2 = self.make_window(identity=ident, signed_in=True)
        self.assertFalse(any(c[0] == "access_log" for c in fake2.calls))
        win2.access_kind_combo.setCurrentText("Changes only")
        win2.load_access_log()
        self.assertFalse(any(c[0] == "access_log" for c in fake2.calls))
        win2.users_data = None
        win2.load_users()
        self.assertFalse(any(c[0] == "list_users" for c in fake2.calls))

    def test_loader_workflow_error_sets_status(self):
        win, fake = self.make_admin_window()
        fake.inbox_error = wc.WorkflowError("Inbox unavailable", 503)
        win.load_inbox()
        self.assertEqual(win.status_label.text(), "Inbox unavailable")

    def test_window_contract_close_and_import_laziness(self):
        win, _ = self.make_admin_window(app_name="Barcode Inventory")
        self.assertFalse(win.isModal())
        self.assertIn("Barcode Inventory — Workflow, tasks & inbox", win.windowTitle())
        self.assertTrue(callable(win.refresh_all))
        self.assertIsNotNone(win.identity)
        win.close()
        self.assertTrue(win._closed)
        # module source imports workflow_client lazily (no top-level import)
        source = (REPO / "suiteqt" / "workflow_ui.py").read_text(encoding="utf-8")
        top_level = "\n".join(line for line in source.splitlines()
                              if not line.startswith((" ", "\t", "#"))
                              and "import" in line)
        self.assertNotIn("import workflow_client", top_level)
        self.assertNotIn("from workflow_client", top_level)


if __name__ == "__main__":
    unittest.main(verbosity=2)
