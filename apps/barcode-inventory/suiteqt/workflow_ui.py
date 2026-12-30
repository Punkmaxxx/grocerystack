"""Shared PySide6 workflow window (sign-in, Inbox, Tasks + notes/@mentions,
Activity, Users / aisles, Access log).

Ported from the upstream Tk ``workflow_ui.py`` shared by the Barcode Inventory
and Spoilage Tracker desktop apps.  ``workflow_client`` is imported lazily
inside helpers so importing :mod:`suiteqt.workflow_ui` never requires the
upstream repo to be on ``sys.path`` yet.

Contract::

    open_workflow_window(parent=None, client=None, on_identity=None,
                         app_name="Store", on_open_price_batches=None,
                         on_open_category_changes=None, **kwargs) -> WorkflowWindow

``WorkflowWindow`` is a non-modal dialog with ``refresh_all()``, an
``identity`` property and an ``on_identity(identity)`` callback invoked on
sign-in / logout / switch.  No network access happens unless a real
``WorkflowClient`` is used; tests inject a fake client.
"""
from __future__ import annotations

import importlib
import inspect

from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QTableView,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from suiteqt.dialogs import BaseDialog, add_form_row, button_row, form_grid
from suiteqt.models import (
    Column,
    ListTableModel,
    autosize_columns,
    configure_table_view,
)
from suiteqt.widgets import box_label, button, hline, label, table_card

TYPE_LABELS = {
    "counts": "Counts", "markdowns": "Markdowns", "planogram_reset": "Aisle reset",
    "receiving": "Receiving", "custom": "Custom",
}
STATUS_LABELS = {"open": "Open", "in_progress": "In progress", "blocked": "Blocked",
                 "done": "Finished"}
PRIORITY_LABELS = {"low": "Low", "normal": "Normal", "high": "High", "urgent": "Urgent"}
KIND_LABELS = {
    "task_assigned": "Assignment", "task_updated": "Task update",
    "task_comment": "Task note", "mention": "Mention", "conflict": "Conflict",
    "activity": "Activity",
}

_WC_MODULE = None


def _wc():
    """Lazy import of the upstream ``workflow_client`` module."""
    global _WC_MODULE
    if _WC_MODULE is not None:
        return _WC_MODULE
    try:
        mod = importlib.import_module("workflow_client")
    except ImportError:
        from suiteqt.upstream import add_repo

        add_repo("inventory")
        mod = importlib.import_module("workflow_client")
    _WC_MODULE = mod
    return mod


_LAZY_WC_NAMES = {
    "WorkflowClient", "WorkflowError", "ROLE_LABELS", "TASK_TYPES",
    "TASK_STATUSES", "TASK_PRIORITIES", "ACCESS_LEVELS", "access_for_slug",
    "access_for_label", "display_name_from_identity", "username_from_identity",
    "PERMISSION_CATALOG", "PERMISSION_KEYS", "permission_catalog_groups",
    "default_permissions", "permissions_for",
}


def __getattr__(name):
    """Expose workflow_client constants/helpers lazily (PEP 562)."""
    if name in _LAZY_WC_NAMES:
        return getattr(_wc(), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _invoke_hook(fn, **context):
    """Call an app-provided hook, passing only the kwargs its signature accepts."""
    if fn is None:
        return None
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn()
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(**context)
    kwargs = {key: value for key, value in context.items() if key in params}
    return fn(**kwargs)


def _short_ts(value) -> str:
    return str(value or "")[:19].replace("T", " ")


def _selected_row(view: QTableView, model: ListTableModel) -> dict | None:
    if view is None or model is None:
        return None
    sel = view.selectionModel()
    if sel is not None:
        rows = sel.selectedRows()
        if rows:
            return model.row_at(rows[0].row())
    idx = view.currentIndex()
    if idx is not None and idx.isValid():
        return model.row_at(idx.row())
    return None


def _select_row_by(view: QTableView, model: ListTableModel, key, value) -> bool:
    for i, row in enumerate(model.rows):
        try:
            if str(row.get(key)) == str(value):
                view.selectRow(i)
                view.scrollTo(model.index(i, 0))
                return True
        except Exception:
            continue
    return False


class LoginMixin:
    """Sign-in controls shared by the main window and the user switch flow."""

    def _build_login_panel(self, parent_widget: QWidget) -> QWidget:
        panel = QWidget(parent_widget)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(8)
        outer.addWidget(label("Sign in with your store workflow account", "dialogTitle"))
        outer.addWidget(label(
            "Your sign-in session is cached locally (never your password) for workflow "
            "actions; if offline, the last-known role and aisle permissions still guard "
            "local editing.", "muted", wrap=True))

        grid = form_grid()
        self.login_user_edit = QLineEdit()
        add_form_row(grid, 0, "Username:", self.login_user_edit)
        self.login_pass_edit = QLineEdit()
        self.login_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        add_form_row(grid, 1, "Password:", self.login_pass_edit)
        outer.addLayout(grid)
        self.login_user_edit.returnPressed.connect(lambda: self.login_pass_edit.setFocus())
        self.login_pass_edit.returnPressed.connect(self._submit_login)

        self.login_error_label = label("", "error", wrap=True)
        outer.addWidget(self.login_error_label)
        self.sign_in_btn = button("Sign in", self._submit_login, "primary")
        outer.addLayout(button_row(self.sign_in_btn, stretch=True))
        outer.addStretch(1)
        return panel

    def _submit_login(self) -> bool:
        username = self.login_user_edit.text().strip()
        password = self.login_pass_edit.text()
        if not username or not password:
            self.login_error_label.setText("Enter your username and password.")
            return False
        try:
            self.client.login(username, password)
        except _wc().WorkflowError as exc:
            self.login_error_label.setText(str(exc))
            return False
        self.login_pass_edit.clear()
        self.login_error_label.setText("")
        self._after_identity_change(refresh=True)
        return True


class TaskEditor(BaseDialog):
    """Create / edit one workflow task (validates + shows WorkflowError)."""

    def __init__(self, parent, client, directory, aisles, task=None, on_done=None):
        super().__init__(parent, "Edit task" if task else "New task")
        self.client = client
        self.directory = directory or []
        self.aisles = aisles or []
        self.task = task or {}
        self.on_done = on_done
        self.editing = bool(task)
        self.setModal(False)
        self.setMinimumWidth(560)
        self.created_task = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(8)
        outer.addWidget(label("Edit task" if self.editing else "New task", "dialogTitle"))

        grid = form_grid()
        self.title_edit = QLineEdit(str(self.task.get("title") or ""))
        add_form_row(grid, 0, "Title:", self.title_edit); r = 1

        self.task_type_combo = QComboBox()
        self.task_type_combo.addItems([TYPE_LABELS[t] for t in _wc().TASK_TYPES])
        self.task_type_combo.setCurrentText(
            TYPE_LABELS.get(self.task.get("task_type") or "custom", "Custom"))
        add_form_row(grid, r, "Type:", self.task_type_combo); r += 1

        self.status_combo = QComboBox()
        self.status_combo.addItems([STATUS_LABELS[s] for s in _wc().TASK_STATUSES])
        self.status_combo.setCurrentText(
            STATUS_LABELS.get(self.task.get("status") or "open", "Open"))
        add_form_row(grid, r, "Status:", self.status_combo); r += 1

        self.priority_combo = QComboBox()
        self.priority_combo.addItems([PRIORITY_LABELS[p] for p in _wc().TASK_PRIORITIES])
        self.priority_combo.setCurrentText(
            PRIORITY_LABELS.get(self.task.get("priority") or "normal", "Normal"))
        add_form_row(grid, r, "Priority:", self.priority_combo); r += 1

        self.assignee_combo = QComboBox()
        self.assignee_combo.addItem("Unassigned")
        cur_name = self.task.get("assignee_username") or ""
        cur_assignee = "Unassigned"
        for u in self.directory:
            text = f"{u.get('display_name') or u.get('username')} (@{u.get('username')})"
            self.assignee_combo.addItem(text)
            if u.get("username") == cur_name:
                cur_assignee = text
        self.assignee_combo.setCurrentText(cur_assignee)
        add_form_row(grid, r, "Assignee:", self.assignee_combo); r += 1

        self.db_slug_combo = QComboBox()
        self.db_slug_combo.addItem("Store-wide / no aisle")
        cur = self.task.get("db_slug") or ""
        cur_aisle = "Store-wide / no aisle"
        for a in self.aisles:
            text = f"{a.get('label') or a.get('slug')} [{a.get('slug')}] ({a.get('access')})"
            self.db_slug_combo.addItem(text)
            if a.get("slug") == cur:
                cur_aisle = text
        self.db_slug_combo.setCurrentText(cur_aisle)
        add_form_row(grid, r, "Aisle:", self.db_slug_combo); r += 1

        self.due_date_edit = QLineEdit(str(self.task.get("due_date") or ""))
        add_form_row(grid, r, "Due date (YYYY-MM-DD):", self.due_date_edit); r += 1

        self.upc_edit = QLineEdit(str(self.task.get("upc") or ""))
        add_form_row(grid, r, "UPC / product (optional):", self.upc_edit); r += 1

        self.description_edit = QPlainTextEdit()
        self.description_edit.setPlainText(str(self.task.get("description") or ""))
        self.description_edit.setFixedHeight(90)
        add_form_row(grid, r, "Description:", self.description_edit); r += 1
        outer.addLayout(grid)

        self.fields: dict[str, QWidget] = {
            "title": self.title_edit, "task_type": self.task_type_combo,
            "status": self.status_combo, "priority": self.priority_combo,
            "assignee_user_id": self.assignee_combo, "db_slug": self.db_slug_combo,
            "due_date": self.due_date_edit, "upc": self.upc_edit,
            "description": self.description_edit,
        }
        self.error_label = label("", "error", wrap=True)
        outer.addWidget(self.error_label)

        self.cancel_btn = button("Cancel", self.reject)
        self.save_btn = button("Save task" if self.editing else "Create task",
                               self.save, "primary")
        outer.addLayout(button_row(self.cancel_btn, self.save_btn, stretch=True))

    def set_field(self, key: str, value) -> None:
        widget = self.fields[key]
        text = "" if value is None else str(value)
        if isinstance(widget, QComboBox):
            widget.setCurrentText(text)
        elif isinstance(widget, QPlainTextEdit):
            widget.setPlainText(text)
        else:
            widget.setText(text)

    def _val(self, key: str) -> str:
        widget = self.fields[key]
        if isinstance(widget, QPlainTextEdit):
            return widget.toPlainText().strip()
        if isinstance(widget, QComboBox):
            return widget.currentText().strip()
        return widget.text().strip()

    def save(self) -> bool:
        title = self._val("title")
        if not title:
            self.error_label.setText("Task title is required.")
            return False
        type_label_to_key = {v: k for k, v in TYPE_LABELS.items()}
        status_label_to_key = {v: k for k, v in STATUS_LABELS.items()}
        priority_label_to_key = {v: k for k, v in PRIORITY_LABELS.items()}
        task_type = type_label_to_key.get(self._val("task_type"),
                                          self._val("task_type") or "custom")
        status = status_label_to_key.get(self._val("status"),
                                         self._val("status") or "open")
        priority = priority_label_to_key.get(self._val("priority"),
                                             self._val("priority") or "normal")
        assignee_text = self._val("assignee_user_id")
        assignee_id = 0
        for u in self.directory:
            text = f"{u.get('display_name') or u.get('username')} (@{u.get('username')})"
            if text == assignee_text:
                assignee_id = int(u.get("id") or 0)
                break
        aisle_text = self._val("db_slug")
        db_slug = ""
        for a in self.aisles:
            text = f"{a.get('label') or a.get('slug')} [{a.get('slug')}] ({a.get('access')})"
            if text == aisle_text:
                db_slug = str(a.get("slug") or "")
                break
        payload = {
            "title": title, "task_type": task_type, "status": status,
            "priority": priority, "assignee_user_id": assignee_id,
            "assignee_username": "", "db_slug": db_slug,
            "due_date": self._val("due_date"), "upc": self._val("upc"),
            "description": self._val("description"),
        }
        wc = _wc()
        try:
            if self.editing:
                payload["base_rev"] = int(self.task.get("rev") or 0)
                task = self.client.update_task(int(self.task["id"]), payload)
            else:
                task = self.client.create_task(payload)
        except wc.WorkflowError as exc:
            self.error_label.setText(str(exc))
            return False
        self.created_task = task
        if self.on_done:
            self.on_done(task)
        self.accept()
        return True


class UserEditor(BaseDialog):
    """Create / edit a workflow user, roles, flags and per-aisle access."""

    def __init__(self, parent, client, databases, user=None, on_done=None):
        editing = bool(user)
        title = f"Edit {user.get('username')}" if editing else "Create user"
        super().__init__(parent, title)
        self.client = client
        self.databases = databases or []
        self.user = user or {}
        self.on_done = on_done
        self.editing = editing
        self.created_user = None
        self.setModal(False)
        self.resize(720, 780)
        self._populating = False
        self.permission_checks: dict[str, QCheckBox] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(8)
        outer.addWidget(label(title, "dialogTitle"))

        grid = form_grid()
        self.username_edit = QLineEdit(str(self.user.get("username") or ""))
        if self.editing:
            self.username_edit.setEnabled(False)
        add_form_row(grid, 0, "Username:", self.username_edit)
        self.display_name_edit = QLineEdit(str(self.user.get("display_name") or ""))
        add_form_row(grid, 1, "Display name:", self.display_name_edit)
        self.role_combo = QComboBox()
        self.role_combo.addItems(["staff", "manager", "admin", "readonly"])
        self.role_combo.setCurrentText(str(self.user.get("role") or "staff"))
        add_form_row(grid, 2, "Role:", self.role_combo)
        self.email_edit = QLineEdit(str(self.user.get("email") or ""))
        add_form_row(grid, 3, "Email:", self.email_edit)
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        if self.editing:
            self.password_edit.setText(str(self.user.get("password") or ""))
        add_form_row(grid, 4, "Password" + (" (blank = keep)" if self.editing else ""),
                     self.password_edit)
        outer.addLayout(grid)

        self.fields = {
            "username": self.username_edit, "display_name": self.display_name_edit,
            "role": self.role_combo, "email": self.email_edit,
            "password": self.password_edit,
        }

        self.notify_check = QCheckBox(
            "Email notifications (assignments, mentions, updates, conflicts)")
        self.notify_check.setChecked(self.user.get("notify_email", True) is not False)
        outer.addWidget(self.notify_check)
        self.restricted_check = QCheckBox(
            "Restrict this user to selected aisles (unchecked = role defaults / all aisles)")
        self.restricted_check.setChecked(bool(self.user.get("aisles_restricted")))
        outer.addWidget(self.restricted_check)
        self.active_check = QCheckBox("Active account")
        self.active_check.setChecked(self.user.get("active", True) is not False)
        self.active_check.setVisible(bool(self.editing))
        outer.addWidget(self.active_check)
        self.must_change_check = QCheckBox("Require password change at next login")
        self.must_change_check.setChecked(
            bool(self.user.get("must_change_password")) if self.editing else True)
        outer.addWidget(self.must_change_check)
        wc = _wc()
        outer.addWidget(label(
            "Individual permissions — toggles override the role defaults for this user "
            "(role presets: Admin all, Staff operational stock/entry tools, Read-only view/export).",
            "muted", wrap=True))
        self.permission_scroll = QScrollArea()
        self.permission_scroll.setWidgetResizable(True)
        self.permission_scroll.setMinimumHeight(210)
        self.permission_scroll.setMaximumHeight(260)
        perm_host = QWidget()
        perm_grid = QGridLayout(perm_host)
        perm_grid.setContentsMargins(6, 4, 6, 4)
        perm_grid.setHorizontalSpacing(14)
        perm_grid.setVerticalSpacing(3)
        effective = dict(self.user.get("permissions") or {})
        role_defaults = wc.default_permissions(str(self.user.get("role") or "staff"))
        r = 0
        for group, items in wc.permission_catalog_groups():
            heading = QLabel(group)
            heading.setStyleSheet("font-weight: 600; margin-top: 4px;")
            perm_grid.addWidget(heading, r, 0, 1, 2)
            r += 1
            for idx, item in enumerate(items):
                key = str(item["key"])
                cb = QCheckBox(str(item["label"]))
                cb.setToolTip(str(item.get("description") or ""))
                checked = effective.get(key)
                if checked is None:
                    checked = bool(role_defaults.get(key, False))
                cb.setChecked(bool(checked))
                cb.setProperty("permission_key", key)
                self.permission_checks[key] = cb
                perm_grid.addWidget(cb, r + (idx // 2), idx % 2)
            r += (len(items) + 1) // 2
        self.permission_scroll.setWidget(perm_host)
        outer.addWidget(self.permission_scroll, 1)
        self.reset_permissions_btn = button(
            "Reset permissions to role defaults", self._reset_permissions_to_role_defaults)
        outer.addWidget(self.reset_permissions_btn)
        self.role_combo.currentTextChanged.connect(self._on_role_changed)
        outer.addWidget(label(
            "Per-aisle access: None hides the aisle, Read allows viewing, Write allows "
            "stock edits, Manage adds task management. Admins always have all aisles; "
            "read-only caps at Read; staff caps at Write.", "muted", wrap=True))

        self.assign_table = QTableWidget(0, 3)
        self.assign_table.setHorizontalHeaderLabels(["Aisle database", "Slug", "Access"])
        self.assign_table.verticalHeader().setVisible(False)
        self.assign_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows)
        self.assign_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.assign_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.assign_table.itemSelectionChanged.connect(self._on_assign_select)
        assign = {str(a.get("db_slug") or a.get("slug") or ""): str(a.get("access") or "read")
                  for a in self.user.get("aisles") or []}
        self._assign_map = {str(d.get("slug")): assign.get(str(d.get("slug")), "none")
                            for d in self.databases}
        self._populating = True
        for d in self.databases:
            slug = str(d.get("slug") or "")
            row = self.assign_table.rowCount()
            self.assign_table.insertRow(row)
            self.assign_table.setItem(row, 0, QTableWidgetItem(
                str(d.get("label") or slug)))
            self.assign_table.setItem(row, 1, QTableWidgetItem(slug))
            self.assign_table.setItem(row, 2, QTableWidgetItem(
                self._assign_map.get(slug, "none")))
        self._populating = False
        outer.addWidget(self.assign_table, 1)

        edit_row = QHBoxLayout()
        edit_row.addWidget(label("Selected aisle access:", "muted"))
        self.access_combo = QComboBox()
        self.access_combo.addItems(list(_wc().ACCESS_LEVELS))
        self.access_combo.setCurrentText("none")
        edit_row.addWidget(self.access_combo)
        self.apply_access_btn = button("Apply to selected aisle", self._apply_access)
        edit_row.addWidget(self.apply_access_btn)
        edit_row.addStretch(1)
        outer.addLayout(edit_row)

        self.error_label = label("", "error", wrap=True)
        outer.addWidget(self.error_label)

        self.cancel_btn = button("Cancel", self.reject)
        self.save_btn = button("Save user" if self.editing else "Create user",
                               self.save, "primary")
        outer.addLayout(button_row(self.cancel_btn, self.save_btn, stretch=True))

    def permission_value(self, key: str) -> bool:
        cb = self.permission_checks.get(str(key))
        return bool(cb is not None and cb.isChecked())

    def set_permission(self, key: str, checked: bool) -> None:
        cb = self.permission_checks.get(str(key))
        if cb is not None:
            cb.setChecked(bool(checked))

    def _permission_payload(self) -> dict:
        return {key: bool(cb.isChecked()) for key, cb in self.permission_checks.items()}

    def _reset_permissions_to_role_defaults(self, role: str | None = None) -> None:
        wc = _wc()
        defaults = wc.default_permissions(str(role or self.role_combo.currentText() or "staff"))
        for key, cb in self.permission_checks.items():
            cb.setChecked(bool(defaults.get(key, False)))

    def _on_role_changed(self, role: str) -> None:
        if self._populating:
            return
        self._populating = True
        try:
            self._reset_permissions_to_role_defaults(role)
        finally:
            self._populating = False

    # -- aisle access helpers -------------------------------------------
    def _selected_slug(self) -> str | None:
        items = self.assign_table.selectedItems()
        if not items:
            return None
        row = items[0].row()
        slug_item = self.assign_table.item(row, 1)
        return slug_item.text() if slug_item is not None else None

    def select_aisle(self, slug: str) -> bool:
        for row in range(self.assign_table.rowCount()):
            item = self.assign_table.item(row, 1)
            if item is not None and item.text() == str(slug):
                self._populating = True
                self.assign_table.selectRow(row)
                self._populating = False
                self._on_assign_select()
                return True
        return False

    def _on_assign_select(self) -> None:
        if self._populating:
            return
        slug = self._selected_slug()
        if slug is None:
            return
        self.access_combo.setCurrentText(self._assign_map.get(slug, "none"))

    def set_access(self, slug: str, level: str) -> None:
        """Set the per-aisle access level in the map + table (no selection needed)."""
        if level not in _wc().ACCESS_LEVELS:
            level = "none"
        self._assign_map[str(slug)] = level
        for row in range(self.assign_table.rowCount()):
            item = self.assign_table.item(row, 1)
            if item is not None and item.text() == str(slug):
                access_item = self.assign_table.item(row, 2)
                if access_item is not None:
                    access_item.setText(level)

    def _apply_access(self) -> None:
        slug = self._selected_slug()
        if slug is None:
            return
        val = self.access_combo.currentText().strip()
        if val not in _wc().ACCESS_LEVELS:
            val = "none"
        self.set_access(slug, val)

    def set_field(self, key: str, value) -> None:
        widget = self.fields[key]
        text = "" if value is None else str(value)
        if isinstance(widget, QComboBox):
            widget.setCurrentText(text)
        else:
            widget.setText(text)

    def _val(self, key: str) -> str:
        widget = self.fields[key]
        if isinstance(widget, QComboBox):
            return widget.currentText().strip()
        return widget.text().strip()

    def save(self) -> bool:
        username = (self.user.get("username") if self.editing
                    else self._val("username")).strip().lower()
        role = self._val("role") or "staff"
        aisles = [{"db_slug": slug, "access": acc}
                  for slug, acc in self._assign_map.items()
                  if acc and acc != "none"]
        payload = {
            "display_name": self._val("display_name"), "role": role,
            "email": self._val("email"),
            "notify_email": bool(self.notify_check.isChecked()),
            "aisles_restricted": bool(self.restricted_check.isChecked()),
            "must_change_password": bool(self.must_change_check.isChecked()),
            "aisles": aisles,
            "permissions": self._permission_payload(),
        }
        if self.editing:
            payload["active"] = bool(self.active_check.isChecked())
        wc = _wc()
        try:
            if self.editing:
                user = self.client.update_user(int(self.user["id"]), payload)
            else:
                password = self._val("password")
                if not username or not password:
                    self.error_label.setText(
                        "Username and password are required for a new user.")
                    return False
                payload["username"] = username
                payload["password"] = password
                user = self.client.create_user(payload)
        except wc.WorkflowError as exc:
            self.error_label.setText(str(exc))
            return False
        self.created_user = user
        if self.on_done:
            self.on_done(user)
        self.accept()
        return True


class WorkflowWindow(QDialog, LoginMixin):
    """Non-modal workflow window attached to a desktop app."""

    def __init__(self, parent=None, client=None, on_identity=None, app_name: str = "Store",
                 on_open_price_batches=None, on_open_category_changes=None, **kwargs):
        super().__init__(parent)
        if client is None:
            client = _wc().WorkflowClient()
        self.client = client
        self.on_identity = on_identity
        self.app_name = app_name
        self.on_open_price_batches = on_open_price_batches
        self.on_open_category_changes = on_open_category_changes
        self._closed = False
        self.setModal(False)
        self.setWindowTitle(f"{app_name} — Workflow, tasks & inbox")
        self.resize(1080, 760)
        self.setMinimumSize(900, 620)

        # Cached session cookies are loaded at app start, but signed_in only
        # becomes true after an online /api/session refresh.  Refresh here so
        # an already-logged-in desktop user doesn't see the offline banner.
        if not getattr(self.client, "signed_in", False):
            restore = getattr(self.client, "restore", None)
            if callable(restore):
                try:
                    restore()
                except Exception as exc:
                    if not getattr(self.client, "last_error", ""):
                        try:
                            self.client.last_error = str(exc)
                        except Exception:
                            pass

        self.directory = []
        self.tasks = []
        self.inbox_data = None
        self.current_task = None
        self.task_notes = []
        self.users_data = None
        self.users_by_id = {}
        self.inbox_task_by_iid = {}
        self.task_editor = None
        self.user_editor = None
        self.price_window = None
        self.category_window = None
        self.identity_cleared = False
        self.confirm = self._default_confirm

        self._build_ui()
        self._after_identity_change(refresh=True)

    # -- UI construction -----------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 10)
        outer.setSpacing(8)

        top = QHBoxLayout()
        self.user_label = label("Not signed in", "summary")
        self.status_label = label("", "muted")
        top.addWidget(self.user_label)
        top.addWidget(self.status_label)
        top.addStretch(1)
        self.btn_switch = button("Switch user / Sign in", self._show_login)
        self.btn_logout = button("Log out", self._logout)
        self.btn_categories = button("Categories…", self._open_category_changes)
        self.btn_categories.setEnabled(False)
        self.btn_price_batches = button("Price batches…", self._open_price_batches)
        self.btn_price_batches.setEnabled(False)
        self.btn_refresh = button("Refresh", self.refresh_all)
        self.btn_close = button("Close", self.close)
        for btn in (self.btn_switch, self.btn_logout, self.btn_categories,
                    self.btn_price_batches, self.btn_refresh, self.btn_close):
            top.addWidget(btn)
        outer.addLayout(top)
        outer.addWidget(hline())

        self.content = QWidget(self)
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        self.login_container = QWidget(self.content)
        login_layout = QVBoxLayout(self.login_container)
        login_layout.setContentsMargins(0, 0, 0, 0)
        self.login_panel = self._build_login_panel(self.login_container)
        login_layout.addWidget(self.login_panel)
        content_layout.addWidget(self.login_container)

        self.main_container = QWidget(self.content)
        main_layout = QVBoxLayout(self.main_container)
        main_layout.setContentsMargins(0, 0, 0, 0)
        self.notebook = QTabWidget()
        main_layout.addWidget(self.notebook)
        content_layout.addWidget(self.main_container)
        outer.addWidget(self.content, 1)

        self._build_inbox_tab()
        self._build_tasks_tab()
        self._build_activity_tab()
        self._build_users_tab()
        self._build_access_tab()
        # Admin-only tabs are hidden until an admin identity signs in.
        self.notebook.setTabVisible(3, False)
        self.notebook.setTabVisible(4, False)
        self.login_container.setVisible(True)
        self.main_container.setVisible(False)

    def _make_table(self, columns: list[Column], key: str = "key") -> tuple[QTableView, ListTableModel]:
        model = ListTableModel(columns, [], row_key=key)
        view = QTableView()
        configure_table_view(view, model, select_rows=True, single=True)
        view.setMinimumHeight(90)
        autosize_columns(view, columns)
        return view, model

    def _build_inbox_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        bar = QHBoxLayout()
        self.inbox_refresh_btn = button("Refresh inbox", self.load_inbox)
        self.inbox_mark_read_btn = button("Mark read", self._mark_selected_read)
        self.inbox_mark_all_read_btn = button("Mark all read", self._mark_all_read)
        self.inbox_open_task_btn = button("Open task", self._open_inbox_task)
        self.inbox_show_read_check = QCheckBox("Show read")
        self.inbox_show_read_check.toggled.connect(lambda _v: self.load_inbox())
        for w in (self.inbox_refresh_btn, self.inbox_mark_read_btn,
                  self.inbox_mark_all_read_btn, self.inbox_open_task_btn,
                  self.inbox_show_read_check):
            bar.addWidget(w)
        bar.addStretch(1)
        self.unread_label = label("", "muted")
        bar.addWidget(self.unread_label)
        layout.addLayout(bar)

        columns = [
            Column("_kind", "Kind", 100),
            Column("_time", "Time", 130),
            Column("_title", "Title", 420),
            Column("_actor", "Actor", 140),
        ]
        self.inbox_table, self.inbox_model = self._make_table(columns, key="id")
        self.inbox_table.selectionModel().selectionChanged.connect(
            lambda *_a: self._show_inbox_detail())
        layout.addWidget(table_card(self.inbox_table), 1)
        self.inbox_detail = QPlainTextEdit()
        self.inbox_detail.setReadOnly(True)
        self.inbox_detail.setFixedHeight(120)
        layout.addWidget(self.inbox_detail)
        self.notebook.addTab(tab, "Inbox")

    def _build_tasks_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        bar = QHBoxLayout()
        bar.addWidget(label("Status:", "muted"))
        self.task_status_combo = QComboBox()
        self.task_status_combo.addItems([
            "Active tasks (not finished)", "Open", "In progress", "Blocked",
            "Finished tasks", "All tasks",
        ])
        self.task_status_combo.setCurrentText("Active tasks (not finished)")
        self.task_status_combo.activated.connect(lambda _i: self.load_tasks())
        bar.addWidget(self.task_status_combo)
        bar.addWidget(label("Type:", "muted"))
        self.task_type_combo = QComboBox()
        self.task_type_combo.addItems(["All types"] + [TYPE_LABELS[t] for t in _wc().TASK_TYPES])
        self.task_type_combo.setCurrentText("All types")
        self.task_type_combo.activated.connect(lambda _i: self.load_tasks())
        bar.addWidget(self.task_type_combo)
        self.tasks_refresh_btn = button("Refresh", self.load_tasks)
        self.btn_finished_tasks = button("Finished tasks", self._toggle_finished_tasks)
        self.btn_new_task = button("New task…", self._new_task)
        self.btn_edit_task = button("Edit…", self._edit_task)
        self.btn_claim_task = button("Claim", self._claim_task)
        self.btn_unclaim_task = button("Unclaim", self._unclaim_task)
        self.btn_delete_task = button("Delete", self._delete_task, "danger")
        for w in (self.tasks_refresh_btn, self.btn_finished_tasks, self.btn_new_task,
                  self.btn_edit_task, self.btn_claim_task, self.btn_unclaim_task,
                  self.btn_delete_task):
            bar.addWidget(w)
        bar.addStretch(1)
        layout.addLayout(bar)

        columns = [
            Column("_status_label", "Status", 95),
            Column("_priority_label", "Priority", 70),
            Column("_type_label", "Type", 120),
            Column("title", "Title", 290),
            Column("_assignee_label", "Assignee", 140),
            Column("_aisle_label", "Aisle", 110),
            Column("due_date", "Due", 95),
            Column("id", "ID", 45),
        ]
        self.tasks_table, self.tasks_model = self._make_table(columns, key="id")
        self.tasks_table.selectionModel().selectionChanged.connect(
            lambda *_a: self._on_task_select())
        layout.addWidget(table_card(self.tasks_table), 1)

        self.task_detail_widget = QWidget()
        detail = QVBoxLayout(self.task_detail_widget)
        detail.setContentsMargins(4, 4, 4, 4)
        detail.setSpacing(4)
        detail.addWidget(label("Selected task", "sectionTitle"))
        self.task_detail_label = label("Select a task to view details and notes.", "muted", wrap=True)
        detail.addWidget(self.task_detail_label)
        status_row = QHBoxLayout()
        status_row.addWidget(label("Set status:", "muted"))
        self.task_detail_status_combo = QComboBox()
        self.task_detail_status_combo.addItems(
            [STATUS_LABELS[s] for s in _wc().TASK_STATUSES])
        self.task_detail_status_combo.setCurrentText("Open")
        status_row.addWidget(self.task_detail_status_combo)
        self.btn_apply_status = button("Apply status", self._apply_task_status)
        status_row.addWidget(self.btn_apply_status)
        status_row.addStretch(1)
        detail.addLayout(status_row)

        note_columns = [
            Column("_author_label", "Author", 130),
            Column("_time", "Time", 140),
            Column("body", "Note", 600),
        ]
        self.notes_table, self.notes_model = self._make_table(note_columns, key="id")
        self.notes_table.setMaximumHeight(140)
        detail.addWidget(table_card(self.notes_table))

        detail.addWidget(label("Note (use @username to mention):", "muted"))
        self.note_text = QPlainTextEdit()
        self.note_text.setFixedHeight(64)
        detail.addWidget(self.note_text)
        note_btns = QHBoxLayout()
        self.btn_post_note = button("Post note", self._post_note, "primary")
        note_btns.addWidget(self.btn_post_note)
        note_btns.addWidget(label("Mention:", "muted"))
        self.mention_combo = QComboBox()
        self.mention_combo.setMinimumWidth(150)
        note_btns.addWidget(self.mention_combo)
        self.btn_insert_mention = button("Insert @", self._insert_mention)
        note_btns.addWidget(self.btn_insert_mention)
        note_btns.addStretch(1)
        self.btn_delete_note = button("Delete selected note", self._delete_note)
        note_btns.addWidget(self.btn_delete_note)
        detail.addLayout(note_btns)
        layout.addWidget(self.task_detail_widget)
        self.notebook.addTab(tab, "Tasks")

    def _build_activity_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        bar = QHBoxLayout()
        self.activity_refresh_btn = button("Refresh activity", self.load_activity)
        bar.addWidget(self.activity_refresh_btn)
        bar.addWidget(label("Relevant to your accessible aisles (latest 100)", "muted"))
        bar.addStretch(1)
        layout.addLayout(bar)
        columns = [
            Column("_time", "Time", 140),
            Column("_actor", "Actor", 130),
            Column("_action", "Action", 130),
            Column("_aisle", "Aisle", 120),
            Column("_target", "Target", 110),
            Column("_detail", "Detail", 380),
        ]
        self.activity_table, self.activity_model = self._make_table(columns)
        layout.addWidget(table_card(self.activity_table), 1)
        self.notebook.addTab(tab, "Activity")

    def _build_users_tab(self) -> None:
        tab = QWidget()
        self._users_tab_frame = tab
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        bar = QHBoxLayout()
        self.users_refresh_btn = button("Refresh users", self.load_users)
        self.users_new_btn = button("New user…", self._new_user)
        self.users_edit_btn = button("Edit user…", self._edit_user)
        bar.addWidget(self.users_refresh_btn)
        bar.addWidget(self.users_new_btn)
        bar.addWidget(self.users_edit_btn)
        bar.addWidget(label(
            "Admin only — roles, per-aisle read/write/manage, email notifications",
            "muted"))
        bar.addStretch(1)
        layout.addLayout(bar)
        columns = [
            Column("username", "Username", 120),
            Column("display_name", "Display name", 150),
            Column("_role_label", "Role", 90),
            Column("_active_label", "Active", 65),
            Column("_scope_label", "Aisle scope", 120),
            Column("email", "Email", 190),
            Column("_aisles_label", "Aisles / access", 330),
        ]
        self.users_table, self.users_model = self._make_table(columns, key="id")
        layout.addWidget(table_card(self.users_table), 1)
        self.notebook.addTab(tab, "Users / aisles")

    def _build_access_tab(self) -> None:
        tab = QWidget()
        self._access_tab_frame = tab
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        bar = QHBoxLayout()
        self.access_refresh_btn = button("Refresh access log", self.load_access_log)
        bar.addWidget(self.access_refresh_btn)
        bar.addWidget(label("Show:", "muted"))
        self.access_kind_combo = QComboBox()
        self.access_kind_combo.addItems(
            ["Site access + changes", "Site access only", "Changes only"])
        self.access_kind_combo.setCurrentText("Site access + changes")
        self.access_kind_combo.activated.connect(lambda _i: self.load_access_log())
        bar.addWidget(self.access_kind_combo)
        bar.addWidget(label("Filter:", "muted"))
        self.access_search_entry = QLineEdit()
        self.access_search_entry.setMinimumWidth(180)
        self.access_search_entry.returnPressed.connect(self.load_access_log)
        bar.addWidget(self.access_search_entry)
        self.access_apply_btn = button("Apply filter", self.load_access_log)
        bar.addWidget(self.access_apply_btn)
        bar.addStretch(1)
        self.access_status_label = label(
            "Admin only — site access + global changes", "muted")
        bar.addWidget(self.access_status_label)
        layout.addLayout(bar)
        columns = [
            Column("_time", "Time", 140),
            Column("_source_label", "Source", 90),
            Column("_actor", "User / actor", 130),
            Column("_role_label", "Role", 80),
            Column("_action", "Action", 160),
            Column("_target", "Page / target", 160),
            Column("_detail", "Details", 380),
        ]
        self.access_table, self.access_model = self._make_table(columns)
        layout.addWidget(table_card(self.access_table), 1)
        self.notebook.addTab(tab, "Access log")

    # -- identity / permission helpers --------------------------------------
    @property
    def identity(self):
        return getattr(self.client, "identity", None) if self.client is not None else None

    def _client_last_error(self) -> str:
        return str(getattr(self.client, "last_error", "") or "")

    def _can_manage_tasks(self) -> bool:
        ident = self.identity or {}
        perms = ident.get("permissions") or {}
        if "canManageTasks" in perms:
            return bool(perms.get("canManageTasks"))
        return str((ident.get("user") or {}).get("role") or "") in ("admin", "manager")

    def _can_manage_users(self) -> bool:
        ident = self.identity or {}
        perms = ident.get("permissions") or {}
        if "canManageUsers" in perms:
            return bool(perms.get("canManageUsers"))
        return str((ident.get("user") or {}).get("role") or "") == "admin"

    def _can_update_task_status(self, task: dict) -> bool:
        if self._can_manage_tasks():
            return True
        u = (self.identity or {}).get("user") or {}
        uname = str(u.get("username") or "").lower()
        return bool(task.get("assignee_username")
                    and str(task.get("assignee_username")).lower() == uname)

    def _set_admin_tabs_visible(self, visible: bool) -> None:
        self.notebook.setTabVisible(3, visible)
        self.notebook.setTabVisible(4, visible)
        if not visible and self.notebook.currentIndex() in (3, 4):
            self.notebook.setCurrentIndex(0)

    def _after_identity_change(self, refresh: bool = True) -> None:
        ident = self.identity
        if not ident:
            self.login_container.setVisible(True)
            self.main_container.setVisible(False)
            self.user_label.setText("Not signed in")
            self.status_label.setText(self._client_last_error())
            if self.on_identity:
                self.on_identity(None)
            return
        user = ident.get("user") or {}
        role = str(user.get("role") or "readonly")
        wc = _wc()
        name = wc.display_name_from_identity(ident) or wc.username_from_identity(ident) or "User"
        signed_in = bool(getattr(self.client, "signed_in", False))
        suffix = " · last-known identity (offline / sign in required)" if not signed_in else ""
        scope = (f"{len(ident.get('aisles') or [])} assigned aisle(s)"
                 if ident.get("aisles_restricted") else "all aisles")
        self.user_label.setText(
            f"{name} · {wc.ROLE_LABELS.get(role, role)} · {scope}{suffix}")
        self.status_label.setText(self._client_last_error() if not signed_in else "Connected")
        self.login_container.setVisible(False)
        self.main_container.setVisible(True)
        can_manage = self._can_manage_tasks()
        self.btn_new_task.setEnabled(can_manage)
        self.btn_edit_task.setEnabled(can_manage)
        self.btn_delete_task.setEnabled(can_manage)
        role_ok = role in ("admin", "manager")
        self.btn_price_batches.setEnabled(
            bool(self.on_open_price_batches is not None and role_ok))
        self.btn_categories.setEnabled(
            bool(self.on_open_category_changes is not None and role_ok))
        self._set_admin_tabs_visible(self._can_manage_users())
        if self.on_identity:
            self.on_identity(ident)
        if refresh:
            self.refresh_all()

    def _open_price_batches(self):
        user = (self.identity or {}).get("user") or {}
        if str(user.get("role") or "readonly") not in ("admin", "manager"):
            self._set_status("Price batches require a manager or admin account.")
            return None
        if self.on_open_price_batches is None:
            self._set_status("Price batches are not available in this app.")
            return None
        if getattr(self, "price_window", None) is not None:
            refresh = getattr(self.price_window, "refresh_all", None)
            if callable(refresh):
                try:
                    refresh()
                    return self.price_window
                except Exception:
                    self.price_window = None
        result = _invoke_hook(
            self.on_open_price_batches, client=self.client, identity=self.identity,
            on_identity=self.on_identity, window=self)
        if result is not None and callable(getattr(result, "refresh_all", None)):
            self.price_window = result
        return result

    def _open_category_changes(self):
        user = (self.identity or {}).get("user") or {}
        if str(user.get("role") or "readonly") not in ("admin", "manager"):
            self._set_status("Category approval requires a manager or admin account.")
            return None
        if self.on_open_category_changes is None:
            self._set_status("Category approval is not available in this app.")
            return None
        if getattr(self, "category_window", None) is not None:
            loader = (getattr(self.category_window, "load", None)
                      or getattr(self.category_window, "refresh_all", None))
            if callable(loader):
                try:
                    loader()
                    return self.category_window
                except Exception:
                    self.category_window = None
        result = _invoke_hook(
            self.on_open_category_changes, client=self.client, identity=self.identity,
            on_identity=self.on_identity, window=self)
        if result is not None and (callable(getattr(result, "load", None))
                                   or callable(getattr(result, "refresh_all", None))):
            self.category_window = result
        return result

    def _default_confirm(self, title: str, text: str) -> bool:
        res = QMessageBox.question(
            self, title, text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return res == QMessageBox.StandardButton.Yes

    def _show_login(self) -> None:
        self.login_container.setVisible(True)
        self.main_container.setVisible(False)
        self.login_error_label.setText(self._client_last_error())

    def _logout(self) -> bool:
        if not self.confirm(
                "Log out", "Log out of the workflow account on this computer?"):
            return False
        self.client.logout()
        self.identity_cleared = True
        self._after_identity_change(refresh=False)
        return True

    # -- data loaders -------------------------------------------------------
    def _aithe(self, slug) -> str:
        if not slug:
            return "Store-wide"
        for a in (self.identity or {}).get("aisles") or []:
            if a.get("slug") == slug:
                return a.get("label") or slug
        return str(slug)

    def _set_status(self, text: str) -> None:
        self.status_label.setText(str(text or ""))

    def refresh_all(self) -> None:
        if not self.identity:
            return
        if not getattr(self.client, "signed_in", False):
            restore = getattr(self.client, "restore", None)
            if callable(restore):
                try:
                    restore()
                except Exception as exc:
                    if not self._client_last_error():
                        try:
                            self.client.last_error = str(exc)
                        except Exception:
                            pass
                if getattr(self.client, "signed_in", False):
                    self._after_identity_change(refresh=False)
        wc = _wc()
        try:
            self.directory = self.client.directory()
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
        self.mention_combo.blockSignals(True)
        self.mention_combo.clear()
        self.mention_combo.addItems([str(u.get("username") or "") for u in self.directory])
        self.mention_combo.blockSignals(False)
        self.load_inbox()
        self.load_tasks()
        self.load_activity()
        if self._can_manage_users():
            self.load_users()
            self.load_access_log()

    def load_inbox(self) -> None:
        if not self.identity:
            return
        wc = _wc()
        try:
            data = self.client.inbox(
                limit=100, unread_only=not bool(self.inbox_show_read_check.isChecked()))
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return
        self.inbox_data = data if isinstance(data, dict) else {}
        rows = []
        self.inbox_task_by_iid = {}
        for n in self.inbox_data.get("notifications") or []:
            item = dict(n)
            kind = str(n.get("kind") or "activity")
            item["_kind"] = KIND_LABELS.get(kind, kind)
            item["_time"] = _short_ts(n.get("created_at"))
            item["_title"] = str(n.get("title") or "")
            item["_actor"] = str(n.get("actor_name") or "System")
            item["key"] = f"n{n.get('id')}"
            rows.append(item)
            if n.get("task_id"):
                self.inbox_task_by_iid[f"n{n.get('id')}"] = n.get("task_id")
        self.inbox_model.set_rows(rows)
        unread = int(self.inbox_data.get("unread_count") or 0)
        self.unread_label.setText(f"{unread} unread")
        self.notebook.setTabText(0, f"Inbox ({unread})" if unread else "Inbox")
        self._set_status("Connected" if getattr(self.client, "signed_in", False)
                         else (self._client_last_error() or "Last-known identity"))

    def load_tasks(self) -> None:
        if not self.identity:
            return
        wc = _wc()
        status_map = {
            "Active tasks (not finished)": "active", "Open": "open",
            "In progress": "in_progress", "Blocked": "blocked",
            "Finished tasks": "done", "All tasks": "all",
        }
        status = status_map.get(self.task_status_combo.currentText(), "active")
        type_label = self.task_type_combo.currentText()
        task_type = "" if type_label == "All types" else next(
            (k for k, v in TYPE_LABELS.items() if v == type_label), "")
        try:
            data = self.client.list_tasks(
                status=status, task_type=task_type,
                include_done=status in ("done", "all"))
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return
        data = data if isinstance(data, dict) else {}
        self.tasks = data.get("tasks") or []
        rows = []
        for t in self.tasks:
            item = dict(t)
            item["_status_label"] = STATUS_LABELS.get(t.get("status"), t.get("status"))
            item["_priority_label"] = PRIORITY_LABELS.get(
                t.get("priority"), t.get("priority"))
            item["_type_label"] = TYPE_LABELS.get(t.get("task_type"), t.get("task_type"))
            item["_assignee_label"] = (t.get("assignee_name") or t.get("assignee_username")
                                       or "Unassigned")
            item["_aisle_label"] = self._aithe(t.get("db_slug"))
            rows.append(item)
        self.tasks_table.blockSignals(True)
        self.tasks_model.set_rows(rows)
        if self.current_task:
            keep = self.current_task.get("id")
            _select_row_by(self.tasks_table, self.tasks_model, "id", keep)
        self.tasks_table.blockSignals(False)
        if not self.current_task:
            self.task_detail_label.setText(
                "Select a task to view details and notes." if self.tasks
                else "No tasks in this filter.")
        self.notebook.setTabText(1, f"Tasks ({len(self.tasks)})" if self.tasks else "Tasks")

    def load_activity(self) -> None:
        if not self.identity:
            return
        wc = _wc()
        try:
            entries = self.client.activity(limit=100)
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return
        rows = []
        for e in entries or []:
            item = dict(e)
            item["_time"] = _short_ts(e.get("at"))
            item["_actor"] = str(e.get("actor") or "System")
            item["_action"] = str(e.get("action") or "")
            item["_aisle"] = self._aithe(e.get("db_slug"))
            item["_target"] = str(e.get("target") or "")
            item["_detail"] = str(e.get("detail") or "")
            rows.append(item)
        self.activity_model.set_rows(rows)

    def load_access_log(self) -> None:
        if not self.identity or not self._can_manage_users():
            return
        wc = _wc()
        kind = {"Site access + changes": "all", "Site access only": "access",
                "Changes only": "changes"}.get(self.access_kind_combo.currentText(), "all")
        query = self.access_search_entry.text().strip()
        loader = getattr(self.client, "access_log", None)
        if not callable(loader):
            return
        try:
            data = loader(limit=300, kind=kind, query=query)
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return
        data = data if isinstance(data, dict) else {}
        rows = []
        for idx, e in enumerate(data.get("entries") or []):
            is_access = e.get("source") == "access"
            action = str(e.get("action") or "")
            if is_access:
                action = "Sign in" if action == "login" else f"Page load ({action})"
            target = str(e.get("page") or e.get("target") or "")
            detail_parts = []
            if not is_access and e.get("db_slug"):
                detail_parts.append(self._aithe(e.get("db_slug")))
            if not is_access and e.get("detail"):
                detail_parts.append(str(e.get("detail")))
            if is_access:
                if e.get("path"):
                    detail_parts.append(str(e.get("path")))
                if e.get("client_ip"):
                    detail_parts.append(f"IP {e.get('client_ip')}")
                if e.get("user_agent"):
                    detail_parts.append(str(e.get("user_agent")))
            if e.get("device"):
                detail_parts.append(f"device {e.get('device')}")
            item = dict(e)
            item["key"] = f"a{idx}"
            item["_time"] = _short_ts(e.get("at"))
            item["_source_label"] = "Site access" if is_access else "Change"
            item["_actor"] = str(e.get("actor") or "unknown")
            item["_role_label"] = wc.ROLE_LABELS.get(
                str(e.get("actor_role") or ""), str(e.get("actor_role") or ""))
            item["_action"] = action
            item["_target"] = target
            item["_detail"] = " · ".join(detail_parts)
            rows.append(item)
        self.access_model.set_rows(rows)
        counts = data.get("counts") or {}
        self.access_status_label.setText(
            f"{int(counts.get('access') or 0)} site access · "
            f"{int(counts.get('changes') or 0)} changes"
            + (f" · filter: {query}" if query else ""))

    def load_users(self) -> None:
        if not self.identity or not self._can_manage_users():
            return
        wc = _wc()
        try:
            data = self.client.list_users()
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return
        data = data if isinstance(data, dict) else {}
        self.users_data = data
        self.users_by_id = {int(u.get("id") or 0): u for u in data.get("users") or []}
        rows = []
        for u in data.get("users") or []:
            item = dict(u)
            if u.get("aisles_restricted"):
                scope = "Restricted"
                aisles = ", ".join(
                    f"{a.get('db_slug')} ({a.get('access')})"
                    for a in u.get("aisles") or []) or "none"
            else:
                scope = "Unrestricted"
                aisles = "role defaults"
            item["_role_label"] = wc.ROLE_LABELS.get(u.get("role"), u.get("role"))
            item["_active_label"] = "Yes" if u.get("active") else "No"
            item["_scope_label"] = scope
            item["_aisles_label"] = aisles
            rows.append(item)
        self.users_model.set_rows(rows)

    # -- inbox actions ------------------------------------------------------
    def _selected_inbox(self) -> dict | None:
        row = _selected_row(self.inbox_table, self.inbox_model)
        if not row or not self.inbox_data:
            return None
        for n in self.inbox_data.get("notifications") or []:
            if str(n.get("id")) == str(row.get("id")):
                return n
        return row if row.get("id") is not None else None

    def select_inbox(self, notification_id) -> bool:
        return _select_row_by(self.inbox_table, self.inbox_model, "id", notification_id)

    def _show_inbox_detail(self) -> None:
        n = self._selected_inbox()
        if not n:
            return
        text = (f"{n.get('title') or ''}\nFrom: {n.get('actor_name') or 'System'} · "
                f"{n.get('created_at') or ''}\n")
        if n.get("db_slug"):
            text += f"Aisle: {self._aithe(n.get('db_slug'))}\n"
        if n.get("upc"):
            text += f"UPC: {n.get('upc')}\n"
        text += f"\n{n.get('body') or ''}"
        self.inbox_detail.setPlainText(text)

    def _mark_selected_read(self) -> bool:
        n = self._selected_inbox()
        if not n:
            return False
        wc = _wc()
        try:
            self.client.mark_read([n.get("id")])
            self.load_inbox()
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return False
        return True

    def _mark_all_read(self) -> bool:
        wc = _wc()
        try:
            self.client.mark_all_read()
            self.load_inbox()
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return False
        return True

    def _open_inbox_task(self) -> None:
        n = self._selected_inbox()
        task_id = n.get("task_id") if n else None
        if not task_id and n:
            task_id = self.inbox_task_by_iid.get(f"n{n.get('id')}")
        if not task_id:
            return
        self.notebook.setCurrentIndex(1)
        self._load_task_detail(int(task_id))

    # -- task actions -------------------------------------------------------
    def _selected_task_id(self):
        row = _selected_row(self.tasks_table, self.tasks_model)
        if row and row.get("id") is not None:
            try:
                return int(row["id"])
            except (TypeError, ValueError):
                return None
        return None

    def select_task(self, task_id) -> bool:
        ok = _select_row_by(self.tasks_table, self.tasks_model, "id", task_id)
        if ok:
            self._load_task_detail(int(task_id))
        return ok

    def _toggle_finished_tasks(self) -> None:
        new_text = ("Active tasks (not finished)"
                    if self.task_status_combo.currentText() == "Finished tasks"
                    else "Finished tasks")
        self.task_status_combo.blockSignals(True)
        self.task_status_combo.setCurrentText(new_text)
        self.task_status_combo.blockSignals(False)
        self.load_tasks()

    def _on_task_select(self) -> None:
        tid = self._selected_task_id()
        if tid:
            self._load_task_detail(tid)

    def _load_task_detail(self, task_id) -> None:
        task = next((t for t in self.tasks
                     if int(t.get("id") or 0) == int(task_id)), None)
        if not task:
            wc = _wc()
            try:
                task = self.client.get_task(int(task_id))
            except wc.WorkflowError as exc:
                self._set_status(str(exc))
                return
        if not task:
            return
        self.current_task = task
        wc = _wc()
        try:
            self.task_notes = self.client.task_notes(int(task_id))
        except wc.WorkflowError as exc:
            self.task_notes = []
            self._set_status(str(exc))
        desc = []
        desc.append(
            f"#{task.get('id')} · {task.get('title')} "
            f"[{STATUS_LABELS.get(task.get('status'), task.get('status'))} · "
            f"{PRIORITY_LABELS.get(task.get('priority'), task.get('priority'))} · "
            f"{TYPE_LABELS.get(task.get('task_type'), task.get('task_type'))}]")
        desc.append(
            f"Aisle: {self._aithe(task.get('db_slug'))} · "
            f"Assignee: {task.get('assignee_name') or task.get('assignee_username') or 'Unassigned'} · "
            f"Due: {task.get('due_date') or '—'} · UPC: {task.get('upc') or '—'}")
        created = (f"Created by {task.get('created_by_name') or task.get('created_by') or 'User'} "
                   f"at {_short_ts(task.get('created_at'))}")
        if task.get("completed_by"):
            created += (f" · Completed by {task.get('completed_by')} at "
                        f"{_short_ts(task.get('completed_at'))}")
        desc.append(created)
        if task.get("description"):
            desc.append(f"\n{task.get('description')}")
        self.task_detail_label.setText("\n".join(desc))
        self.task_detail_status_combo.blockSignals(True)
        self.task_detail_status_combo.setCurrentText(
            STATUS_LABELS.get(task.get("status") or "open", "Open"))
        self.task_detail_status_combo.blockSignals(False)
        can_update = self._can_update_task_status(task)
        self.task_detail_status_combo.setEnabled(can_update)
        self.btn_apply_status.setEnabled(can_update)
        rows = []
        for n in self.task_notes or []:
            item = dict(n)
            item["_author_label"] = (n.get("author_name") or n.get("author_username")
                                     or "User")
            item["_time"] = _short_ts(n.get("created_at"))
            rows.append(item)
        self.notes_model.set_rows(rows)

    def _task_editor_aisles(self):
        wc = _wc()
        return [a for a in ((self.identity or {}).get("aisles") or [])
                if wc.access_for_slug(self.identity, a.get("slug")) != "none"]

    def _new_task(self):
        if not self._can_manage_tasks():
            return None
        dlg = TaskEditor(self, self.client, self.directory, self._task_editor_aisles(),
                         on_done=lambda _t: self.refresh_all())
        self.task_editor = dlg
        dlg.show()
        return dlg

    def _edit_task(self):
        if not self.current_task or not self._can_manage_tasks():
            return None
        dlg = TaskEditor(self, self.client, self.directory, self._task_editor_aisles(),
                         task=self.current_task, on_done=lambda _t: self.refresh_all())
        self.task_editor = dlg
        dlg.show()
        return dlg

    def _claim_task(self) -> bool:
        tid = self._selected_task_id()
        if not tid:
            return False
        wc = _wc()
        try:
            self.client.claim_task(tid)
            self.load_tasks()
            self._load_task_detail(tid)
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return False
        return True

    def _unclaim_task(self) -> bool:
        tid = self._selected_task_id()
        if not tid:
            return False
        wc = _wc()
        try:
            self.client.unclaim_task(tid)
            self.load_tasks()
            self._load_task_detail(tid)
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return False
        return True

    def _delete_task(self) -> bool:
        tid = self._selected_task_id()
        if not tid or not self._can_manage_tasks():
            return False
        if not self.confirm(
                "Delete task", "Delete this task? It will be hidden from the task list."):
            return False
        wc = _wc()
        try:
            self.client.delete_task(tid)
            if self.current_task and int(self.current_task.get("id") or 0) == tid:
                self.current_task = None
            self._set_status("Task deleted.")
            self.load_tasks()
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return False
        return True

    def _apply_task_status(self) -> bool:
        if not self.current_task:
            return False
        label_txt = self.task_detail_status_combo.currentText()
        key = next((k for k, v in STATUS_LABELS.items() if v == label_txt), None)
        if not key:
            return False
        wc = _wc()
        try:
            task = self.client.update_task(
                int(self.current_task["id"]),
                {"status": key, "base_rev": int(self.current_task.get("rev") or 0)})
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return False
        self.current_task = task or self.current_task
        self._set_status(
            "Task marked finished — use Finished tasks to view completed work."
            if key == "done" else f"Task status set to {STATUS_LABELS.get(key, key)}.")
        self.load_tasks()
        self._load_task_detail(int(self.current_task["id"]))
        return True

    def _insert_mention(self) -> bool:
        uname = self.mention_combo.currentText().strip()
        if not uname:
            return False
        self.note_text.moveCursor(QTextCursor.MoveOperation.End)
        self.note_text.insertPlainText(f"@{uname} ")
        self.note_text.setFocus()
        return True

    def _post_note(self) -> bool:
        if not self.current_task:
            return False
        body = self.note_text.toPlainText().strip()
        if not body:
            self._set_status("Write a note first.")
            return False
        wc = _wc()
        try:
            self.client.add_note(body, task_id=int(self.current_task["id"]))
            self.note_text.clear()
            self._set_status("Note added.")
            self._load_task_detail(int(self.current_task["id"]))
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return False
        return True

    def select_note(self, note_id) -> bool:
        return _select_row_by(self.notes_table, self.notes_model, "id", note_id)

    def _delete_note(self) -> bool:
        row = _selected_row(self.notes_table, self.notes_model)
        if not row or row.get("id") is None:
            return False
        if not self.confirm("Delete note", "Delete the selected note?"):
            return False
        wc = _wc()
        try:
            self.client.delete_note(int(row["id"]))
            self._set_status("Note deleted.")
            if self.current_task:
                self._load_task_detail(int(self.current_task["id"]))
        except wc.WorkflowError as exc:
            self._set_status(str(exc))
            return False
        return True

    # -- user admin actions -------------------------------------------------
    def _selected_user_id(self):
        row = _selected_row(self.users_table, self.users_model)
        if row and row.get("id") is not None:
            try:
                return int(row["id"])
            except (TypeError, ValueError):
                return None
        return None

    def select_user(self, user_id) -> bool:
        return _select_row_by(self.users_table, self.users_model, "id", user_id)

    def _new_user(self):
        if not self._can_manage_users():
            return None
        if not self.users_data:
            self.load_users()
        dlg = UserEditor(self, self.client,
                         (self.users_data or {}).get("databases") or [],
                         on_done=lambda _u: self.load_users())
        self.user_editor = dlg
        dlg.show()
        return dlg

    def _edit_user(self):
        uid = self._selected_user_id()
        if not uid or not self._can_manage_users():
            return None
        user = self.users_by_id.get(uid)
        if not user:
            return None
        dlg = UserEditor(self, self.client,
                         (self.users_data or {}).get("databases") or [],
                         user=user, on_done=lambda _u: self.load_users())
        self.user_editor = dlg
        dlg.show()
        return dlg

    # -- close --------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        self._closed = True
        super().closeEvent(event)


def open_workflow_window(parent=None, client=None, on_identity=None, app_name: str = "Store",
                         on_open_price_batches=None, on_open_category_changes=None,
                         **kwargs) -> WorkflowWindow:
    win = WorkflowWindow(
        parent, client=client, on_identity=on_identity, app_name=app_name,
        on_open_price_batches=on_open_price_batches,
        on_open_category_changes=on_open_category_changes, **kwargs)
    win.show()
    return win


__all__ = [
    "WorkflowWindow", "TaskEditor", "UserEditor", "open_workflow_window",
    "TYPE_LABELS", "STATUS_LABELS", "PRIORITY_LABELS", "KIND_LABELS",
    *sorted(_LAZY_WC_NAMES),
]
