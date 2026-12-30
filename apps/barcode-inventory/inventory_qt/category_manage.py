"""Category rename/delete helpers + "Manage categories" dialog (PySide6).

Ported from the upstream Tk ``barcode-inventory/scanner_app.py`` category
management code (``_local_category_usage_counts``, ``rename_category``,
``delete_category`` and the ``_manage_categories_ui`` dialog).  Kept as a
separate module so the inventory window can delegate to it; the pure
functions drive the real databases/registry and the dialog only handles UI.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from suiteqt.dialogs import PromptDialog
from suiteqt.theme import PAL
from suiteqt.widgets import button, label

from bridge import idb

LIVE_MODE_MANAGE_MSG = (
    "Unavailable in Live Mode — database/category management stays local; "
    "exit Live Mode or use the web app."
)
LIVE_MODE_CATEGORY_MSG = (
    "Unavailable in Live Mode — category management stays local; "
    "exit Live Mode or use the web app."
)
MANAGE_DESCRIPTION = (
    "Rename moves every product in all local databases to the new name "
    "(synced to the cloud). Delete is refused while any product still uses "
    "the category — bulk-change those products first."
)


def _app_log(app, msg: str) -> None:
    fn = getattr(app, "_log", None)
    if callable(fn):
        try:
            fn(msg)
        except Exception:
            pass


def _current_slug(app) -> str:
    fn = getattr(app, "_current_slug", None)
    if callable(fn):
        try:
            return fn()
        except Exception:
            pass
    return idb.slugify(getattr(app, "label", ""))


def local_category_usage_counts(app) -> tuple[dict[str, int], list[str]]:
    """Product counts per category across every local labeled DB."""
    totals: dict[str, int] = {}
    details: list[str] = []
    current_slug = _current_slug(app)
    for label_name in sorted(app.registry.list_labels(), key=str.casefold):
        try:
            if idb.slugify(label_name) == current_slug:
                db = app.db
                close = False
            else:
                db = app.registry.open(label_name)
                close = True
            try:
                counts = db.category_counts()
            finally:
                if close:
                    db.close()
        except Exception:
            continue
        total_here = sum(counts.values())
        if total_here:
            details.append(f"{label_name}: {total_here}")
        for cat, count in counts.items():
            key = cat.strip().lower()
            if key:
                totals[key] = totals.get(key, 0) + int(count)
    return totals, details


def _category_names_and_totals(app):
    totals, _details = local_category_usage_counts(app)
    names = list(app.category_reg.list_categories())
    seen = {n.lower() for n in names}
    current_slug = _current_slug(app)
    live = bool(getattr(app, "live_mode", False))
    for label_name in sorted(app.registry.list_labels(), key=str.casefold):
        try:
            if idb.slugify(label_name) == current_slug and not live:
                db = app.db
                close = False
            else:
                db = app.registry.open(label_name)
                close = True
            try:
                counts = db.category_counts()
            finally:
                if close:
                    db.close()
        except Exception:
            continue
        for cat in counts:
            if cat and cat.lower() not in seen:
                names.append(cat)
                seen.add(cat.lower())
    names.sort(key=str.lower)
    return names, totals


def _refresh_ui(app) -> None:
    for name in ("_refresh_table_category_choices", "_refresh_category_choices",
                 "_refresh_category_combo"):
        fn = getattr(app, name, None)
        if callable(fn):
            try:
                fn()
            except Exception as exc:
                _app_log(app, f"Category UI refresh failed ({name}): {exc}")
    fn = getattr(app, "refresh_list", None)
    if callable(fn):
        try:
            fn()
        except Exception as exc:
            _app_log(app, f"Category UI refresh failed (refresh_list): {exc}")
    fn = getattr(app, "_on_tree_selection", None)
    if callable(fn):
        try:
            fn()
        except Exception as exc:
            _app_log(app, f"Category UI refresh failed (_on_tree_selection): {exc}")
    elif callable(getattr(app, "_on_selection_changed", None)):
        try:
            app._on_selection_changed()
        except Exception as exc:
            _app_log(app, f"Category UI refresh failed (_on_selection_changed): {exc}")


def _queue_cloud_rename(app, old: str, new_label: str) -> None:
    hook = getattr(app, "queue_category_rename", None)
    if callable(hook):
        try:
            hook(old, new_label)
        except Exception as exc:
            _app_log(app, f"Queued cloud category rename failed: {exc}")
        return
    for owner_attr in ("cloud_agent", "cloud_api"):
        owner = getattr(app, owner_attr, None)
        fn = getattr(owner, "enqueue_category_rename", None) if owner is not None else None
        if callable(fn):
            try:
                fn(old, new_label)
            except Exception as exc:
                _app_log(app, f"Queued cloud category rename failed: {exc}")
            return


def _queue_cloud_delete(app, name: str) -> None:
    hook = getattr(app, "queue_category_delete", None)
    if callable(hook):
        try:
            hook(name)
        except Exception as exc:
            _app_log(app, f"Queued cloud category delete failed: {exc}")
        return
    for owner_attr in ("cloud_agent", "cloud_api"):
        owner = getattr(app, owner_attr, None)
        fn = getattr(owner, "enqueue_category_delete", None) if owner is not None else None
        if callable(fn):
            try:
                fn(name)
            except Exception as exc:
                _app_log(app, f"Queued cloud category delete failed: {exc}")
            return


def rename_category(app, old: str, new: str) -> tuple[bool, str]:
    """Rename a category across the registry and every local database."""
    if bool(getattr(app, "live_mode", False)):
        return False, LIVE_MODE_CATEGORY_MSG
    totals, _details = local_category_usage_counts(app)
    old_lower = str(old).strip().lower()
    orphan_used = totals.get(old_lower, 0) > 0
    reg_ok, message = app.category_reg.rename(old, new)
    if not reg_ok:
        # A category found only on imported product rows may be missing from
        # the shared registry; allow renaming it by registering the new label
        # and moving those rows.
        if orphan_used and "not found" in str(message).lower():
            add_ok, added = app.category_reg.add(new)
            if not add_ok:
                return False, added
            new_label = added
        else:
            return False, message
    else:
        new_label = message
    updated = 0
    per_db: list[str] = []
    current_slug = _current_slug(app)
    for label_name in sorted(app.registry.list_labels(), key=str.casefold):
        try:
            if idb.slugify(label_name) == current_slug and not getattr(app, "live_mode", False):
                db = app.db
                close = False
            else:
                db = app.registry.open(label_name)
                close = True
            try:
                rows = db.products_in_category(old_lower)
                changed_here = 0
                for row in rows:
                    code = row["upc"]
                    try:
                        # Base-class call: cloud propagation is a single
                        # category-rename op queued below, not N row edits.
                        idb.InventoryDB.update_fields(db, code, {"category": new_label})
                        changed_here += 1
                    except Exception as exc:
                        _app_log(app, f"{code}: category rename failed: {exc}")
                if changed_here:
                    updated += changed_here
                    per_db.append(f"{label_name}: {changed_here}")
            finally:
                if close:
                    try:
                        db.close()
                    except Exception:
                        pass
        except Exception as exc:
            _app_log(app, f"Category rename skipped database '{label_name}': {exc}")
    # Always propagate: an unused custom/default category may still have a
    # cloud row that other clients should rename/remove.
    _queue_cloud_rename(app, old, new_label)
    msg = f"Renamed category '{old}' to '{new_label}'"
    if updated:
        msg += f" ({updated} product(s) updated — " + ", ".join(per_db) + ")."
    else:
        msg += " (no products used it)."
    _refresh_ui(app)
    _app_log(app, msg)
    return True, msg


def delete_category(app, name: str) -> tuple[bool, str]:
    """Delete an unused category from the shared registry."""
    if bool(getattr(app, "live_mode", False)):
        return False, LIVE_MODE_CATEGORY_MSG
    totals, details = local_category_usage_counts(app)
    used = totals.get(str(name).strip().lower(), 0)
    if used:
        detail = ", ".join(details)
        msg = (f"Cannot delete '{name}': {used} product(s) still use it"
               + (f" ({detail})" if detail else "")
               + ". Change their category first in Edit product or the category "
               "cell, or delete/rename only unused categories")
        _app_log(app, msg)
        return False, msg
    ok, removed = app.category_reg.remove(name)
    if not ok:
        return False, removed
    _queue_cloud_delete(app, removed)
    msg = f"Deleted category '{removed}'."
    _refresh_ui(app)
    _app_log(app, msg)
    return True, msg


def _confirm_default(parent, title: str, text: str) -> bool:
    res = QMessageBox.question(
        parent, title, text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No)
    return res == QMessageBox.StandardButton.Yes


def _ask_text_default(parent, title: str, prompt: str, initial: str = "") -> str | None:
    dlg = PromptDialog(parent, title, prompt, initial=initial, ok_text="Rename")
    if dlg.exec() and dlg.result:
        return dlg.result
    return None


class ManageCategoriesDialog(QDialog):
    """List registry + orphan categories with usage counts; rename or delete."""

    def __init__(self, app, parent=None, confirm=None, ask_text=None):
        super().__init__(parent if parent is not None else app)
        self.app = app
        self.confirm = confirm
        self.ask_text = ask_text
        self.category_rows: list[dict] = []
        self._names: list[str] = []
        self.setWindowTitle("Manage categories")
        self.resize(600, 480)
        self.setMinimumSize(480, 360)
        self.setModal(True)
        self._build_ui()
        self.refresh()

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(6)

        outer.addWidget(label("Manage categories", "dialogTitle"))
        desc = label(MANAGE_DESCRIPTION, "muted", wrap=True)
        outer.addWidget(desc)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Category", "Products using it"])
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(1, 130)
        self.table.cellDoubleClicked.connect(self._on_double_click)
        outer.addWidget(self.table, 1)

        self.status_label = label("", "muted", wrap=True)
        outer.addWidget(self.status_label)

        btns = QHBoxLayout()
        self.rename_btn = button("Rename selected…", self.rename_selected, "primary")
        btns.addWidget(self.rename_btn)
        self.delete_btn = button("Delete selected", self.delete_selected, "danger")
        btns.addWidget(self.delete_btn)
        btns.addStretch(1)
        self.close_btn = button("Close", self.reject)
        btns.addWidget(self.close_btn)
        outer.addLayout(btns)

    # -- state -------------------------------------------------------------
    def _set_status(self, message: str, kind: str | None = None):
        self.status_label.setText(str(message or ""))
        colors = {"ok": PAL["green"], "error": PAL["red"], "warn": PAL["orange"]}
        color = colors.get(kind or "")
        self.status_label.setStyleSheet(f"color: {color};" if color else "")

    def refresh(self, keep: str | None = None):
        names, totals = _category_names_and_totals(self.app)
        self._names = list(names)
        self.category_rows = [{"name": name,
                               "count": totals.get(name.strip().lower(), 0)}
                              for name in names]
        self.table.blockSignals(True)
        self.table.clearContents()
        self.table.setRowCount(len(self.category_rows))
        for row, entry in enumerate(self.category_rows):
            self.table.setItem(row, 0, QTableWidgetItem(str(entry["name"])))
            count_item = QTableWidgetItem(str(entry["count"]))
            count_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 1, count_item)
        self.table.blockSignals(False)
        keep_index = None
        if keep:
            keep_lower = str(keep).lower()
            for row, entry in enumerate(self.category_rows):
                if entry["name"].lower() == keep_lower:
                    keep_index = row
                    break
        elif self.category_rows:
            keep_index = 0
        if keep_index is not None:
            self.table.selectRow(keep_index)
            self.table.scrollToItem(self.table.item(keep_index, 0))
        else:
            self.table.clearSelection()
        self._set_status(
            f"{len(names)} categories. Select one, then Rename or Delete.")
        return self.category_rows

    def selected_category(self) -> str | None:
        sel = self.table.selectionModel()
        rows = sel.selectedRows() if sel is not None else []
        row = rows[0].row() if rows else self.table.currentRow()
        if row is None or row < 0 or row >= len(self.category_rows):
            return None
        return self.category_rows[row]["name"]

    def select_category(self, name: str) -> bool:
        target = str(name or "").lower()
        for row, entry in enumerate(self.category_rows):
            if entry["name"].lower() == target:
                self.table.selectRow(row)
                self.table.scrollToItem(self.table.item(row, 0))
                return True
        return False

    def _on_double_click(self, row: int, _col: int):
        if 0 <= row < len(self.category_rows):
            self.table.selectRow(row)
            self.rename_selected()

    # -- actions -----------------------------------------------------------
    def _ask_rename(self, old: str) -> str | None:
        title = "Rename category"
        prompt = f"Rename '{old}' to:"
        if callable(self.ask_text):
            return self.ask_text(self, title, prompt, old)
        return _ask_text_default(self, title, prompt, old)

    def _confirm_delete(self, old: str) -> bool:
        title = "Delete category"
        text = (f"Delete category '{old}'?\n\n"
                "Deletion is refused while any product still uses it.")
        if callable(self.confirm):
            return bool(self.confirm(title, text))
        return _confirm_default(self, title, text)

    def _call_rename(self, old: str, new: str):
        fn = getattr(self.app, "rename_category", None)
        if callable(fn):
            return fn(old, new)
        return rename_category(self.app, old, new)

    def _call_delete(self, name: str):
        fn = getattr(self.app, "delete_category", None)
        if callable(fn):
            return fn(name)
        return delete_category(self.app, name)

    def apply_rename(self, old: str, new: str):
        try:
            ok, msg = self._call_rename(old, new)
        except Exception as exc:
            ok, msg = False, str(exc)
        self.refresh(keep=(new if ok else old))
        self._set_status(msg, "ok" if ok else "error")
        return ok, msg

    def apply_delete(self, name: str):
        try:
            ok, msg = self._call_delete(name)
        except Exception as exc:
            ok, msg = False, str(exc)
        self.refresh(keep=None)
        self._set_status(msg, "ok" if ok else "error")
        return ok, msg

    def rename_selected(self):
        old = self.selected_category()
        if not old:
            msg = "Select a category first."
            self._set_status(msg, "warn")
            return False, msg
        new = self._ask_rename(old)
        if new is None or not str(new).strip() or str(new).strip() == old:
            return False, ""
        new = str(new).strip()
        return self.apply_rename(old, new)

    def delete_selected(self):
        old = self.selected_category()
        if not old:
            msg = "Select a category first."
            self._set_status(msg, "warn")
            return False, msg
        if not self._confirm_delete(old):
            return False, ""
        return self.apply_delete(old)


def open_manage_categories_dialog(app, parent=None):
    guard_all = getattr(app, "_guard_all_databases", None)
    if callable(guard_all):
        try:
            if guard_all("edit categories"):
                return None
        except Exception as exc:
            _app_log(app, f"Category management guard failed: {exc}")
            return None
    if bool(getattr(app, "live_mode", False)):
        _app_log(app, LIVE_MODE_MANAGE_MSG)
        return None
    guard = getattr(app, "_workflow_guard", None)
    if callable(guard):
        try:
            if not guard("edit categories", "canAddCategory"):
                return None
        except Exception as exc:
            _app_log(app, f"Category management guard failed: {exc}")
            return None
    old = getattr(app, "_cat_manage_dialog", None)
    if old is not None:
        try:
            if old.isVisible():
                old.raise_()
                old.activateWindow()
                old.refresh()
                return old
        except RuntimeError:
            pass
    dialog = ManageCategoriesDialog(app, parent=parent)
    app._cat_manage_dialog = dialog
    dialog.show()
    return dialog


__all__ = [
    "LIVE_MODE_MANAGE_MSG", "LIVE_MODE_CATEGORY_MSG", "MANAGE_DESCRIPTION",
    "local_category_usage_counts", "rename_category", "delete_category",
    "ManageCategoriesDialog", "open_manage_categories_dialog",
]
