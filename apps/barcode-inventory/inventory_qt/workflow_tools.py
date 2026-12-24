"""PySide6 workflow tools: price batches + category changes windows.

Ports the upstream Tk ``price_batches_ui.py`` and ``category_changes_ui.py``
windows to the shared SuiteQt widgets/theme while reusing the upstream
pure-Python ``workflow_client`` module (imported lazily through ``bridge`` /
``suiteqt.upstream``).  Both windows are non-modal and expose service methods
(``load_list``, ``load_detail``, ``_new_batch``, ``_save_header``, ``_add_line``,
``_remove_line``, ``_action``, ``load``, ``do_preview``, ``submit_request``,
``act_on_selected``, ``refresh_all``) that tests and callers can invoke directly
without blocking on ``exec()``.
"""
from __future__ import annotations

import datetime as _dt
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for _p in (str(HERE), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QComboBox,
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QStackedWidget,
    QTableView,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from suiteqt.models import (  # noqa: E402
    Column,
    ListTableModel,
    configure_table_view,
)
from suiteqt.widgets import button, label, table_card  # noqa: E402

STATUS_LABELS = {"draft": "Draft", "approved": "Approved — ready", "scheduled": "Scheduled",
                 "applied": "Applied", "rolled_back": "Rolled back", "applying": "Applying…"}
RESULT_LABELS = {"pending": "Pending", "applied": "Applied", "noop": "No change", "missing": "Missing",
                 "conflict": "Skipped (conflict)", "rolled_back": "Rolled back"}


def money(v):
    if v is None or v == "":
        return "—"
    try:
        return f"${float(v):.2f}"
    except (TypeError, ValueError):
        return str(v)


def _parse_price(raw):
    text = str(raw or "").strip()
    if text == "":
        return None
    try:
        val = float(text)
    except ValueError:
        raise ValueError("New SRP/Cost must be numbers (or blank to leave unchanged).")
    if val < 0:
        raise ValueError("Prices cannot be negative.")
    return val


def rpa_user(identity):
    return (identity or {}).get("user") or {}


_WC_MODULE = None


def _wc():
    """Lazy import of the upstream ``workflow_client`` module."""
    global _WC_MODULE
    if _WC_MODULE is not None:
        return _WC_MODULE
    mod = None
    try:
        from bridge import workflow_client as mod  # type: ignore
    except Exception:
        mod = None
    if mod is None:
        try:
            import workflow_client as mod  # type: ignore
        except ImportError:
            from suiteqt.upstream import add_repo
            add_repo("inventory")
            import workflow_client as mod  # type: ignore
    _WC_MODULE = mod
    return mod


def _confirm_default(parent, title: str, text: str) -> bool:
    res = QMessageBox.question(
        parent, title, text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No)
    return res == QMessageBox.StandardButton.Yes


def _selected_row(view):
    if view is None:
        return None
    model = view.model()
    if model is None or not hasattr(model, "row_at"):
        return None
    row = -1
    sm = view.selectionModel()
    if sm is not None:
        rows = sm.selectedRows()
        if rows:
            row = rows[0].row()
    if row < 0:
        idx = view.currentIndex()
        if idx.isValid():
            row = idx.row()
    if row < 0:
        return None
    return model.row_at(row)


def _batch_status(b):
    st = b.get("status")
    return STATUS_LABELS.get(str(st), str(st or ""))


def _line_result(l):
    val = l.get("result")
    text = RESULT_LABELS.get(str(val), str(val or ""))
    detail = l.get("result_detail")
    return text + (f" — {detail}" if detail else "")


PRICE_BATCH_COLUMNS = [
    Column("id", "#", 55, display=lambda b: "" if b.get("id") is None else str(b.get("id"))),
    Column("status", "Status", 130, display=_batch_status),
    Column("title", "Title", 300, display=lambda b: b.get("title") or ""),
    Column("effective", "Effective", 105, display=lambda b: b.get("effective_date") or "—"),
    Column("lines", "Lines", 60,
           display=lambda b: "" if b.get("line_count", 0) is None else str(b.get("line_count", 0))),
    Column("by", "Created by", 130,
           display=lambda b: b.get("created_by_name") or b.get("created_by_username") or "—"),
    Column("updated", "Updated", 150,
           display=lambda b: str(b.get("updated_at") or "")[:19].replace("T", " ")),
]

PRICE_LINE_COLUMNS = [
    Column("aisle", "Aisle", 90, display=lambda l: l.get("db_slug") or ""),
    Column("upc", "UPC", 120, display=lambda l: l.get("upc") or ""),
    Column("title", "Product", 220, display=lambda l: l.get("title") or "—"),
    Column("base", "Base SRP / Cost", 130,
           display=lambda l: f"{money(l.get('base_srp'))} / {money(l.get('base_cost'))}"),
    Column("new", "New SRP / Cost", 130,
           display=lambda l: f"{money(l.get('new_srp'))} / {money(l.get('new_cost'))}"),
    Column("result", "Result", 230, display=_line_result),
]

CATEGORY_REQUEST_COLUMNS = [
    Column("id", "#", 55, display=lambda r: "" if r.get("id") is None else str(r.get("id"))),
    Column("change", "Old → New", 320,
           display=lambda r: f"{r.get('old_name') or ''} → {r.get('new_name') or ''}"),
    Column("status", "Status", 100, display=lambda r: r.get("status") or ""),
    Column("products", "Products", 75, display=lambda r: str(r.get("product_count", ""))),
    Column("by", "Requested by", 140, display=lambda r: r.get("requested_by") or ""),
    Column("note", "Note", 300, display=lambda r: r.get("note") or ""),
]

CATEGORY_AUDIT_COLUMNS = [
    Column("name", "Category", 260, display=lambda c: c.get("name") or ""),
    Column("count", "Products", 80, display=lambda c: str(c.get("count", 0))),
    Column("registry", "In registry", 100, display=lambda c: c.get("registry_text") or ""),
    Column("aisles", "Aisles (counts)", 520, display=lambda c: c.get("aisles") or ""),
]


class PriceBatchesWindow(QDialog):
    """Non-modal window for staged SRP/Cost batches (upstream price_batches_ui)."""

    def __init__(self, parent=None, app=None, client=None, identity=None, on_identity=None):
        super().__init__(parent)
        if app is None and hasattr(parent, "workflow_client"):
            app = parent
        self.app = app
        self.api = client or getattr(app, "workflow_client", None) or _wc().WorkflowClient()
        self.identity = identity if identity is not None else getattr(app, "workflow_identity", None)
        self.on_identity = on_identity
        self.batches = []
        self.detail = None
        self.can_approve = False
        app_confirm = getattr(app, "ask_confirm", None) if app is not None else None
        if callable(app_confirm):
            self.confirm = app_confirm
        else:
            self.confirm = lambda title, text: _confirm_default(self, title, text)
        self._closed = False
        self.setModal(False)
        self.setWindowTitle("Price batches — staged SRP/Cost changes")
        self.resize(1120, 760)
        self.setMinimumSize(950, 640)
        self._build_ui()
        self.load_list()

    # -- helpers ------------------------------------------------------------
    def _role(self):
        return str(rpa_user(self.identity).get("role") or "readonly")

    def _can_manage(self):
        return self._role() in ("admin", "manager")

    def _is_admin(self):
        return self._role() == "admin"

    def _user_text(self):
        user = rpa_user(self.identity)
        wc = _wc()
        name = (wc.display_name_from_identity(self.identity)
                or wc.username_from_identity(self.identity) or "Not signed in")
        role = wc.ROLE_LABELS.get(str(user.get("role") or ""),
                                   str(user.get("role") or ""))
        return f"{name} · {role}" if user else name

    def _set_status(self, msg):
        self.status_label.setText(str(msg or ""))

    def _log(self, msg):
        log = getattr(self.app, "_log", None)
        if callable(log):
            try:
                log(msg)
            except Exception:
                pass

    def _notify_refresh(self):
        refresh = getattr(self.app, "refresh_list", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass

    # -- UI -----------------------------------------------------------------
    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 10)
        outer.setSpacing(6)

        top = QHBoxLayout()
        self.user_label = label(self._user_text(), "summary")
        self.status_label = label("", "muted")
        top.addWidget(self.user_label)
        top.addWidget(self.status_label)
        top.addStretch(1)
        self.btn_refresh = button("Refresh", self.refresh_all)
        self.btn_close = button("Close", self.close)
        top.addWidget(self.btn_refresh)
        top.addWidget(self.btn_close)
        outer.addLayout(top)

        self.content = QWidget(self)
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        self.stack = QStackedWidget(self.content)
        self.list_frame = QWidget()
        self.detail_frame = QWidget()
        self.stack.addWidget(self.list_frame)
        self.stack.addWidget(self.detail_frame)
        content_layout.addWidget(self.stack)
        outer.addWidget(self.content, 1)
        self._build_list()
        self._build_detail()
        self.stack.setCurrentWidget(self.list_frame)

    def _build_list(self):
        layout = QVBoxLayout(self.list_frame)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        bar = QHBoxLayout()
        self.btn_new_batch = button("New batch draft…", lambda: self._new_batch())
        self.btn_list_refresh = button("Refresh", self.load_list)
        bar.addWidget(self.btn_new_batch)
        bar.addWidget(self.btn_list_refresh)
        bar.addWidget(label(
            "Draft → approve → scheduled/approved → auto-apply when due → rollback",
            "muted"))
        bar.addStretch(1)
        layout.addLayout(bar)

        self.list_model = ListTableModel(PRICE_BATCH_COLUMNS, [], row_key="id", parent=self)
        self.list_table = QTableView()
        self.list_tree = self.list_table
        configure_table_view(self.list_table, self.list_model)
        self.list_table.doubleClicked.connect(self._on_list_double_clicked)
        layout.addWidget(table_card(self.list_table), 1)

    def _build_detail(self):
        layout = QVBoxLayout(self.detail_frame)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        bar = QHBoxLayout()
        self.btn_back = button("← All batches", self._back)
        self.detail_title_label = label("Batch", "summary")
        self.detail_status_label = label("", "muted")
        bar.addWidget(self.btn_back)
        bar.addWidget(self.detail_title_label)
        bar.addWidget(self.detail_status_label)
        bar.addStretch(1)
        layout.addLayout(bar)

        action_bar = QHBoxLayout()
        self.btn_approve = button("Approve", lambda: self._action("approve"))
        self.btn_apply = button("Apply now", lambda: self._action("apply"))
        self.btn_rollback = button("Roll back", lambda: self._action("rollback"))
        for btn in (self.btn_approve, self.btn_apply, self.btn_rollback):
            btn.setVisible(False)
            action_bar.addWidget(btn)
        self.action_hint_label = label("", "muted")
        action_bar.addWidget(self.action_hint_label)
        action_bar.addStretch(1)
        layout.addLayout(action_bar)

        form = QGridLayout()
        form.setHorizontalSpacing(6)
        form.setVerticalSpacing(3)
        self.title_entry = QLineEdit()
        self.date_entry = QLineEdit()
        self.date_entry.setMaximumWidth(180)
        self.note_entry = QLineEdit()
        form.addWidget(label("Title"), 0, 0)
        form.addWidget(self.title_entry, 0, 1)
        form.addWidget(label("Effective date (YYYY-MM-DD)"), 1, 0)
        form.addWidget(self.date_entry, 1, 1)
        form.addWidget(label("Note"), 2, 0)
        form.addWidget(self.note_entry, 2, 1)
        self.btn_save_header = button("Save header", self._save_header)
        form.addWidget(self.btn_save_header, 3, 1, 1, 1, Qt.AlignmentFlag.AlignLeft)
        form.setColumnStretch(1, 1)
        layout.addLayout(form)

        self.lines_model = ListTableModel(PRICE_LINE_COLUMNS, [], row_key="id", parent=self)
        self.lines_table = QTableView()
        self.lines_tree = self.lines_table
        configure_table_view(self.lines_table, self.lines_model)
        self.lines_table.setMinimumHeight(150)
        layout.addWidget(table_card(self.lines_table), 1)

        self.add_frame = QWidget()
        add_layout = QHBoxLayout(self.add_frame)
        add_layout.setContentsMargins(0, 0, 0, 0)
        add_layout.setSpacing(4)
        add_layout.addWidget(label("Add line:"))
        self.aisle_combo = QComboBox()
        self.aisle_combo.setEditable(False)
        self.aisle_combo.setMinimumWidth(190)
        add_layout.addWidget(self.aisle_combo)
        add_layout.addWidget(label("UPC"))
        self.upc_entry = QLineEdit()
        self.upc_entry.setMaximumWidth(150)
        add_layout.addWidget(self.upc_entry)
        add_layout.addWidget(label("New SRP"))
        self.srp_entry = QLineEdit()
        self.srp_entry.setMaximumWidth(90)
        add_layout.addWidget(self.srp_entry)
        add_layout.addWidget(label("New Cost"))
        self.cost_entry = QLineEdit()
        self.cost_entry.setMaximumWidth(90)
        add_layout.addWidget(self.cost_entry)
        self.btn_add_line = button("Add line", self._add_line)
        add_layout.addWidget(self.btn_add_line)
        self.btn_remove_line = button("Remove selected", self._remove_line)
        add_layout.addWidget(self.btn_remove_line)
        add_layout.addStretch(1)
        self.add_frame.setVisible(False)
        layout.addWidget(self.add_frame)

    # -- data ---------------------------------------------------------------
    def load_list(self):
        if not self._can_manage():
            self._set_status("Price batches require a manager or admin account.")
            return None
        try:
            data = self.api.list_price_batches()
        except _wc().WorkflowError as exc:
            self._set_status(str(exc))
            return None
        data = data if isinstance(data, dict) else {}
        self.batches = data.get("batches") or []
        self.can_approve = bool(data.get("can_approve"))
        rows = [dict(b) if isinstance(b, dict) else {} for b in self.batches]
        self.list_model.set_rows(rows)
        auto = data.get("auto_applied") or []
        self._set_status(
            f"Connected · {len(self.batches)} batch(es)"
            + (f" · auto-applied {auto}" if auto else ""))
        return self.batches

    def refresh_all(self):
        self.load_list()
        if self.detail and self.detail.get("id"):
            self.load_detail(self.detail.get("id"))
        return self.detail

    def _on_list_double_clicked(self, index):
        if not getattr(index, "isValid", lambda: False)():
            return None
        row = self.list_model.row_at(index.row())
        if row and row.get("id") is not None:
            return self.load_detail(int(row["id"]))
        return None

    def _open_selected(self):
        row = _selected_row(self.list_table)
        if not row or row.get("id") is None:
            return None
        return self.load_detail(int(row["id"]))

    def _back(self):
        self.detail = None
        self.stack.setCurrentWidget(self.list_frame)
        self.load_list()
        return None

    def load_detail(self, batch_id):
        try:
            data = self.api.get_price_batch(int(batch_id))
        except _wc().WorkflowError as exc:
            self._set_status(str(exc))
            return None
        data = data if isinstance(data, dict) else {}
        self.detail = data.get("batch") or None
        if not self.detail:
            return None
        self.can_approve = bool(data.get("can_approve"))
        self.stack.setCurrentWidget(self.detail_frame)
        self._render_detail()
        return self.detail

    def _draft(self):
        return bool(self.detail and self.detail.get("status") == "draft")

    def _render_detail(self):
        b = self.detail
        self.detail_title_label.setText(f"Batch #{b.get('id')} · {b.get('title') or ''}")
        st = b.get("status")
        self.detail_status_label.setText(STATUS_LABELS.get(str(st), str(st or "")))
        self.title_entry.setText(b.get("title") or "")
        self.date_entry.setText(b.get("effective_date") or "")
        self.note_entry.setText(b.get("note") or "")
        editable = self._draft()
        for w in (self.title_entry, self.date_entry, self.note_entry, self.btn_save_header):
            w.setEnabled(editable)
        line_rows = [dict(l) if isinstance(l, dict) else {} for l in (b.get("lines") or [])]
        self.lines_model.set_rows(line_rows)

        for w in (self.btn_approve, self.btn_apply, self.btn_rollback):
            w.setVisible(False)
        if st == "draft" and self._is_admin():
            self.btn_approve.setVisible(True)
        if st == "approved" and self._is_admin():
            self.btn_apply.setVisible(True)
        if st == "applied" and self._is_admin():
            self.btn_rollback.setVisible(True)
        if st == "scheduled":
            hint = f"Auto-applies on {b.get('effective_date')} when due."
            if self._is_admin():
                hint += " Apply now available when due."
            self.action_hint_label.setText(hint)
            if self._is_admin() and str(b.get("effective_date") or "") <= _dt.date.today().isoformat():
                self.btn_apply.setVisible(True)
        elif st == "applied":
            self.action_hint_label.setText(
                "Rollback restores previous SRP/Cost unless changed since apply.")
        elif st == "rolled_back":
            self.action_hint_label.setText(
                f"Rolled back by {b.get('rolled_back_by') or '—'} · "
                f"{str(b.get('rolled_back_at') or '')[:19].replace('T', ' ')}")
        elif not self._is_admin():
            self.action_hint_label.setText("Admin approval/apply/rollback required.")
        else:
            self.action_hint_label.setText("")

        self.add_frame.setVisible(editable)
        if editable:
            aisles = [a for a in ((self.identity or {}).get("aisles") or [])
                      if isinstance(a, dict)]
            labels = []
            role = self._role()
            for a in aisles:
                access = str(a.get("access") or "")
                if role != "admin" and access not in ("write", "manage"):
                    continue
                labels.append(f"{a.get('label') or a.get('slug')} [{a.get('slug')}]")
            combo_labels = ["Auto-detect aisle (by UPC)"] + labels
            current = self.aisle_combo.currentText()
            self.aisle_combo.clear()
            self.aisle_combo.addItems(combo_labels)
            if current in combo_labels:
                self.aisle_combo.setCurrentIndex(combo_labels.index(current))
            else:
                self.aisle_combo.setCurrentIndex(0)
        self._set_status("Connected")

    def _selected_line_id(self):
        row = _selected_row(self.lines_table)
        if not row:
            return None
        try:
            return int(row.get("id"))
        except (TypeError, ValueError):
            return None

    # -- actions ------------------------------------------------------------
    def _new_batch(self, title=None):
        if title is None:
            title, ok = QInputDialog.getText(self, "New price batch", "Batch title:")
            if not ok:
                return None
        if not title or not str(title).strip():
            return None
        try:
            batch = self.api.create_price_batch({"title": str(title).strip(), "lines": []})
        except (_wc().WorkflowError, ValueError) as exc:
            self._set_status(str(exc))
            return None
        if isinstance(batch, dict) and batch.get("id"):
            self.load_list()
            self.load_detail(int(batch["id"]))
            msg = f"Draft #{batch['id']} created — add price lines below."
            self._set_status(msg)
            self._log(msg)
            return batch
        return batch if isinstance(batch, dict) else None

    def _save_header(self):
        if not self.detail or not self._draft():
            return None
        batch_id = self.detail["id"]
        payload = {
            "title": self.title_entry.text().strip(),
            "effective_date": self.date_entry.text().strip(),
            "note": self.note_entry.text().strip(),
            "base_rev": self.detail.get("rev"),
        }
        try:
            batch = self.api.update_price_batch(batch_id, payload)
        except _wc().WorkflowError as exc:
            msg = str(exc)
            self._set_status(msg)
            if getattr(exc, "status", 0) == 409 and self.detail:
                self.load_detail(self.detail["id"])
                self._set_status(msg)
            return None
        if batch:
            self.detail = batch
            self._render_detail()
            self._set_status("Batch header saved.")
            self._log("Batch header saved.")
            return batch
        return None

    def _add_line(self):
        if not self.detail or not self._draft():
            return None
        label_text = self.aisle_combo.currentText().strip()
        slug = ""
        if label_text and not label_text.startswith("Auto-detect"):
            if "[" in label_text and "]" in label_text:
                slug = label_text.split("[", 1)[1].rstrip("]")
            else:
                slug = label_text
        try:
            new_srp = _parse_price(self.srp_entry.text())
            new_cost = _parse_price(self.cost_entry.text())
            if new_srp is None and new_cost is None:
                raise ValueError("Set a new SRP and/or new Cost.")
            payload = {
                "base_rev": self.detail.get("rev"),
                "add_lines": [{
                    "db_slug": slug,
                    "upc": self.upc_entry.text().strip(),
                    "new_srp": new_srp,
                    "new_cost": new_cost,
                }],
            }
            batch = self.api.update_price_batch(self.detail["id"], payload)
        except (_wc().WorkflowError, ValueError) as exc:
            msg = str(exc)
            self._set_status(msg)
            if getattr(exc, "status", 0) == 409 and self.detail:
                self.load_detail(self.detail["id"])
                self._set_status(msg)
            return None
        if batch:
            self.detail = batch
            self.upc_entry.clear()
            self.srp_entry.clear()
            self.cost_entry.clear()
            self._render_detail()
            self._set_status("Line added.")
            self._log("Line added.")
            return batch
        return None

    def _remove_line(self):
        line_id = self._selected_line_id()
        if not line_id or not self.detail:
            return None
        try:
            batch = self.api.update_price_batch(
                self.detail["id"],
                {"base_rev": self.detail.get("rev"), "remove_line_ids": [line_id]})
        except _wc().WorkflowError as exc:
            msg = str(exc)
            self._set_status(msg)
            if getattr(exc, "status", 0) == 409 and self.detail:
                self.load_detail(self.detail["id"])
                self._set_status(msg)
            return None
        if batch:
            self.detail = batch
            self._render_detail()
            self._set_status("Line removed.")
            self._log("Line removed.")
            return batch
        return None

    def _action(self, action):
        if not self.detail:
            return None
        batch_id = self.detail["id"]
        if action == "apply" and not self.confirm(
                "Apply price batch",
                "Apply this price batch to inventory products now?"):
            return None
        if action == "rollback" and not self.confirm(
                "Roll back price batch",
                "Roll back this applied batch? Lines changed on products since apply are skipped."):
            return None
        try:
            data = self.api.price_batch_action(batch_id, action)
        except _wc().WorkflowError as exc:
            msg = str(exc)
            self._set_status(msg)
            self.load_detail(batch_id)
            self._set_status(msg)
            return None
        data = data if isinstance(data, dict) else {}
        if data.get("batch"):
            self.detail = data["batch"]
            self._render_detail()
        if action == "approve":
            st = self.detail.get("status") if self.detail else None
            msg = f"Approved — {STATUS_LABELS.get(str(st), str(st))}."
        elif action == "apply":
            msg = (f"Applied: {data.get('applied', 0)} line(s) changed, "
                   f"{data.get('skipped', 0)} skipped.")
        elif action == "rollback":
            msg = (f"Rolled back: {data.get('restored', 0)} line(s) restored, "
                   f"{data.get('skipped', 0)} skipped.")
        else:
            msg = ""
        if msg:
            self._set_status(msg)
            self._log(msg)
        if action in ("apply", "rollback"):
            self._notify_refresh()
        return data


class CategoryChangesWindow(QDialog):
    """Non-modal window for category parity, preview and approval."""

    def __init__(self, parent=None, app=None, client=None, identity=None, on_identity=None):
        super().__init__(parent)
        if app is None and hasattr(parent, "workflow_client"):
            app = parent
        self.app = app
        self.api = client or getattr(app, "workflow_client", None) or _wc().WorkflowClient()
        self.identity = identity if identity is not None else getattr(app, "workflow_identity", None)
        self.on_identity = on_identity
        self.requests = []
        self.audit = {}
        self.preview = None
        self.can_approve = False
        app_confirm = getattr(app, "ask_confirm", None) if app is not None else None
        if callable(app_confirm):
            self.confirm = app_confirm
        else:
            self.confirm = lambda title, text: _confirm_default(self, title, text)
        self._closed = False
        self.setModal(False)
        self.setWindowTitle("Categories — parity & approval")
        self.resize(1120, 760)
        self.setMinimumSize(950, 640)
        self._build_ui()
        self.load()

    # -- helpers ------------------------------------------------------------
    def _role(self):
        return str(rpa_user(self.identity).get("role") or "readonly")

    def _is_admin(self):
        return self._role() == "admin"

    def _can_use(self):
        return self._role() in ("admin", "manager")

    def _user_text(self):
        user = rpa_user(self.identity)
        wc = _wc()
        name = (wc.display_name_from_identity(self.identity)
                or wc.username_from_identity(self.identity) or "Not signed in")
        role = wc.ROLE_LABELS.get(str(user.get("role") or ""),
                                   str(user.get("role") or ""))
        return f"{name} · {role}" if user else name

    def _set_status(self, msg):
        self.status_label.setText(str(msg or ""))

    def _log(self, msg):
        log = getattr(self.app, "_log", None)
        if callable(log):
            try:
                log(msg)
            except Exception:
                pass

    def _notify_refresh(self):
        refresh = getattr(self.app, "refresh_list", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass

    # -- UI -----------------------------------------------------------------
    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 10)
        outer.setSpacing(6)

        top = QHBoxLayout()
        self.user_label = label(self._user_text(), "summary")
        self.status_label = label("", "muted")
        top.addWidget(self.user_label)
        top.addWidget(self.status_label)
        top.addStretch(1)
        self.btn_refresh = button("Refresh", self.refresh_all)
        self.btn_close = button("Close", self.close)
        top.addWidget(self.btn_refresh)
        top.addWidget(self.btn_close)
        outer.addLayout(top)

        self.tabs = QTabWidget(self)
        self.notebook = self.tabs
        outer.addWidget(self.tabs, 1)
        self.requests_tab = QWidget()
        self.categories_tab = QWidget()
        self.tabs.addTab(self.requests_tab, "Approval requests")
        self.tabs.addTab(self.categories_tab, "Registry & audit")
        self._build_requests_tab()
        self._build_categories_tab()
        if not self._can_use():
            self._set_status("Category approval requires a manager or admin account.")

    def _build_requests_tab(self):
        layout = QVBoxLayout(self.requests_tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        form_box = QGroupBox("Propose category merge / rename")
        form_layout = QVBoxLayout(form_box)
        form_layout.setSpacing(6)
        row = QHBoxLayout()
        row.addWidget(label("Source category"))
        self.source_combo = QComboBox()
        self.source_combo.setEditable(False)
        self.source_combo.setMinimumWidth(260)
        row.addWidget(self.source_combo)
        row.addWidget(label("Target category"))
        self.target_entry = QLineEdit()
        self.target_entry.setMinimumWidth(180)
        row.addWidget(self.target_entry)
        row.addWidget(label("Note"))
        self.note_entry = QLineEdit()
        row.addWidget(self.note_entry, 1)
        form_layout.addLayout(row)

        btns = QHBoxLayout()
        self.btn_preview = button("Preview change", self.do_preview)
        self.btn_submit = button("Submit for approval", self.submit_request)
        self.btn_submit.setEnabled(False)
        btns.addWidget(self.btn_preview)
        btns.addWidget(self.btn_submit)
        btns.addStretch(1)
        form_layout.addLayout(btns)

        self.preview_label = label(
            "Choose a source category and target, then Preview. "
            "Nothing changes until an admin approves.",
            "muted", wrap=True)
        self.preview_label.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.preview_label.setMinimumHeight(54)
        self.preview_text = self.preview_label
        form_layout.addWidget(self.preview_label)
        layout.addWidget(form_box)

        bar = QHBoxLayout()
        bar.addWidget(label("Requests", "sectionTitle"))
        bar.addStretch(1)
        self.btn_approve = button(
            "Approve & apply", lambda: self.act_on_selected("approve"))
        self.btn_reject = button("Reject", lambda: self.act_on_selected("reject"))
        self.btn_approve.setEnabled(False)
        self.btn_reject.setEnabled(False)
        admin_visible = self._is_admin()
        self.btn_approve.setVisible(admin_visible)
        self.btn_reject.setVisible(admin_visible)
        bar.addWidget(self.btn_reject)
        bar.addWidget(self.btn_approve)
        layout.addLayout(bar)

        self.req_model = ListTableModel(
            CATEGORY_REQUEST_COLUMNS, [], row_key="id", parent=self)
        self.req_table = QTableView()
        self.req_tree = self.req_table
        configure_table_view(self.req_table, self.req_model)
        self.req_table.selectionModel().selectionChanged.connect(
            lambda *_: self._on_request_select())
        layout.addWidget(table_card(self.req_table), 1)

    def _build_categories_tab(self):
        layout = QVBoxLayout(self.categories_tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        self.audit_label = label("", "muted", wrap=True)
        self.audit_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.audit_label)
        self.cat_model = ListTableModel(
            CATEGORY_AUDIT_COLUMNS, [], row_key="id", parent=self)
        self.cat_table = QTableView()
        self.cat_tree = self.cat_table
        configure_table_view(self.cat_table, self.cat_model)
        layout.addWidget(table_card(self.cat_table), 1)
        self.audit_notes_label = label("", "muted", wrap=True)
        self.audit_notes_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.audit_notes_label)

    # -- data ---------------------------------------------------------------
    def load(self):
        if not self._can_use():
            self._set_status("Category approval requires a manager or admin account.")
            return None
        try:
            data = self.api.list_category_changes()
        except _wc().WorkflowError as exc:
            self._set_status(str(exc))
            return None
        data = data if isinstance(data, dict) else {}
        self.requests = data.get("requests") or []
        self.audit = data.get("audit") or {}
        self.can_approve = bool(data.get("can_approve"))

        req_rows = []
        for r in self.requests:
            if not isinstance(r, dict):
                continue
            preview = r.get("preview") or {}
            count = preview.get("product_count", "")
            req_rows.append({
                "id": r.get("id"),
                "old_name": r.get("old_name") or "",
                "new_name": r.get("new_name") or "",
                "status": r.get("status") or "",
                "product_count": "" if count is None else count,
                "requested_by": (r.get("requested_by_name")
                                 or r.get("requested_by_username") or ""),
                "note": r.get("note") or "",
            })
        self.req_model.set_rows(req_rows)

        cats = self.audit.get("categories") or []
        labels = []
        for c in cats:
            if not isinstance(c, dict):
                continue
            count = c.get("count", 0)
            labels.append(
                f"{c.get('name')} ({count} product{'s' if count != 1 else ''})")
        current = self.source_combo.currentText()
        self.source_combo.blockSignals(True)
        self.source_combo.clear()
        self.source_combo.addItems(labels)
        if labels:
            if current in labels:
                self.source_combo.setCurrentIndex(labels.index(current))
            else:
                self.source_combo.setCurrentIndex(0)
        else:
            self.source_combo.setCurrentIndex(-1)
        self.source_combo.blockSignals(False)

        cat_rows = []
        for i, c in enumerate(cats):
            if not isinstance(c, dict):
                continue
            aisles = ", ".join(
                f"{d.get('label')} ({d.get('count')})"
                for d in (c.get("dbs") or []) if isinstance(d, dict))
            cat_rows.append({
                "id": c.get("name", i),
                "name": c.get("name") or "",
                "count": c.get("count", 0),
                "registry_text": "yes" if c.get("in_registry") else "NO",
                "aisles": aisles,
            })
        self.cat_model.set_rows(cat_rows)

        missing = self.audit.get("missing_registry") or []
        unused = self.audit.get("unused_registry") or []
        near = self.audit.get("near_variants") or []
        self.audit_label.setText(
            f"{len(cats)} categories used · {len(missing)} used but not in registry · "
            f"{len(unused)} unused registry label(s) · "
            f"{self.audit.get('pending_requests', 0)} pending request(s)")
        self.audit_notes_label.setText(
            ("Not in registry: " + ", ".join(missing) + "\n" if missing else "")
            + ("Unused registry labels: " + ", ".join(unused) + "\n" if unused else "")
            + ("Similar names (manual review): "
               + "; ".join(
                   f"{v.get('a')} ↔ {v.get('b')} ({v.get('reason')})"
                   for v in near if isinstance(v, dict))
               if near else ""))
        self._on_request_select()
        self._set_status(f"Connected · {len(self.requests)} request(s)")
        return self.requests

    def refresh_all(self):
        return self.load()

    def _selected_request(self):
        row = _selected_row(self.req_table)
        if not row:
            return None
        try:
            rid = int(row.get("id"))
        except (TypeError, ValueError):
            return None
        return next(
            (r for r in self.requests
             if isinstance(r, dict) and int(r.get("id") or 0) == rid), None)

    def _on_request_select(self):
        req = self._selected_request()
        admin_ok = bool(self.can_approve and req is not None
                        and req.get("status") == "pending" and self._is_admin())
        self.btn_approve.setEnabled(admin_ok)
        self.btn_reject.setEnabled(admin_ok)
        return admin_ok

    def _source_name(self):
        label_text = self.source_combo.currentText().strip()
        return label_text.rsplit(" (", 1)[0] if " (" in label_text else label_text

    def do_preview(self):
        old_name = self._source_name()
        new_name = self.target_entry.text().strip()
        if not old_name or not new_name:
            self._set_status("Choose a source category and enter a target category name.")
            return None
        try:
            self.preview = self.api.preview_category_change(old_name, new_name)
        except _wc().WorkflowError as exc:
            self.preview = None
            self.btn_submit.setEnabled(False)
            self.preview_label.setText(str(exc))
            self._set_status(str(exc))
            return None
        p = self.preview if isinstance(self.preview, dict) else {}
        self.preview = p
        aisles = ", ".join(
            f"{d.get('label')}: {d.get('count')}"
            for d in (p.get("by_db") or []) if isinstance(d, dict))
        sample = ", ".join(
            f"{s.get('db_slug')}/{s.get('upc')} {s.get('title')}"
            for s in (p.get("sample") or [])[:5] if isinstance(s, dict))
        lines = [
            f"Preview: {p.get('old_name')} → {p.get('new_name')}",
            (f"{p.get('product_count', 0)} product(s) across "
             f"{len(p.get('by_db') or [])} aisle(s)")
            + (f" — {aisles}" if aisles else ""),
            f"Registry: old {'exists' if p.get('old_registry_exists') else 'missing'}"
            + (f" (deleted)" if p.get('old_registry_deleted') else "")
            + f"; target {'exists' if p.get('new_registry_exists') else 'will be created'}"
            + (f" (deleted, will restore)" if p.get('new_registry_deleted') else ""),
        ]
        lines += [f"⚠ {w}" for w in (p.get("warnings") or [])]
        if sample:
            lines.append(f"Sample: {sample}"
                         + (" …" if p.get("product_count", 0) > 5 else ""))
        lines.append(
            "Nothing has changed yet — submit the request, then an admin must approve & apply.")
        self.preview_label.setText("\n".join(lines))
        self.btn_submit.setEnabled(True)
        self._set_status("Preview ready — nothing changed.")
        return p

    def submit_request(self):
        if not self.preview:
            self._set_status("Preview the change first.")
            return None
        old_name = self.preview.get("old_name") or self._source_name()
        new_name = self.preview.get("new_name") or self.target_entry.text().strip()
        try:
            req = self.api.create_category_change(
                old_name, new_name, self.note_entry.text().strip())
        except _wc().WorkflowError as exc:
            self._set_status(str(exc))
            return None
        if isinstance(req, dict) and req:
            msg = f"Request #{req.get('id')} submitted for admin approval."
            self.btn_submit.setEnabled(False)
            self.preview = None
            self.load()
            self._set_status(msg)
            self._log(msg)
            return req
        return None

    def act_on_selected(self, action):
        req = self._selected_request()
        if not req or req.get("status") != "pending":
            self._set_status("Select a pending request.")
            return None
        if not self._is_admin():
            self._set_status("Admin approval is required.")
            return None
        if action == "approve":
            if not self.confirm(
                    "Approve category change",
                    f"Approve and apply #{req.get('id')}: {req.get('old_name')} → "
                    f"{req.get('new_name')} across ALL active products and aisles?"):
                return None
        elif not self.confirm(
                "Reject category change",
                f"Reject request #{req.get('id')}? Products stay unchanged."):
            return None
        try:
            data = self.api.category_change_action(int(req["id"]), action)
        except _wc().WorkflowError as exc:
            self._set_status(str(exc))
            return None
        data = data if isinstance(data, dict) else {}
        if action == "approve":
            result = data.get("result") or {}
            msg = (f"Applied: {result.get('updated', 0)} product(s) updated across "
                   f"{len(result.get('by_db') or [])} aisle(s).")
        else:
            msg = "Request rejected — product categories unchanged."
        self.load()
        self._set_status(msg)
        self._log(msg)
        if action == "approve":
            self._notify_refresh()
        return data


def open_price_batches_window(parent=None, app=None, client=None, identity=None,
                              on_identity=None, **kwargs):
    if app is None:
        app = kwargs.get("app")
    if parent is None and kwargs.get("window") is not None:
        parent = kwargs.get("window")
    win = PriceBatchesWindow(
        parent=parent, app=app, client=client, identity=identity,
        on_identity=on_identity)
    if kwargs.get("show", True):
        win.show()
    return win


def open_category_changes_window(parent=None, app=None, client=None, identity=None,
                                 on_identity=None, **kwargs):
    if app is None:
        app = kwargs.get("app")
    if parent is None and kwargs.get("window") is not None:
        parent = kwargs.get("window")
    win = CategoryChangesWindow(
        parent=parent, app=app, client=client, identity=identity,
        on_identity=on_identity)
    if kwargs.get("show", True):
        win.show()
    return win


__all__ = [
    "PriceBatchesWindow", "CategoryChangesWindow",
    "open_price_batches_window", "open_category_changes_window",
    "rpa_user", "money", "STATUS_LABELS", "RESULT_LABELS",
    "PRICE_BATCH_COLUMNS", "PRICE_LINE_COLUMNS",
    "CATEGORY_REQUEST_COLUMNS", "CATEGORY_AUDIT_COLUMNS",
]
