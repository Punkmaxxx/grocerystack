"""PySide6 dialogs for the Barcode Inventory port.

Mirrors the Tk app's ``DetailPopover``, ``EditDatabasesDialog``,
``InventoryAuditDialog``, ``UndoHistoryDialog`` plus manual-add, audit
anomalies and data-quality dialogs.  All dialogs keep their stage/validation
logic in plain methods so tests can drive them without modal ``exec()``.
"""
from __future__ import annotations

import inspect
import queue
import threading
import time
import urllib.parse
import urllib.request

from PySide6.QtCore import QEvent, QItemSelectionModel, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from suiteqt.dialogs import (
    BaseDialog,
    DiagnosticsDialog,
    PromptDialog,
    TextReportDialog,
    add_form_row,
    button_row,
    form_grid,
)
from suiteqt.layouts import FlowLayout
from suiteqt.models import (
    Column,
    ListTableModel,
    autosize_columns,
    configure_table_view,
)
from suiteqt.theme import PAL, font_css
from suiteqt.widgets import box_label, button, hline, label, mono_label, table_card

from bridge import idb
from models import (
    anomaly_columns,
    anomaly_rows,
    dq_issue_columns,
    dq_issue_rows,
    fmt_price,
)


# ── Product details dialog (DetailPopover equivalent) ────────────────
def default_fetch_image(url: str, timeout: float = 10.0) -> bytes:
    """Fetch image bytes with the upstream User-Agent (opt-in only).

    Never called unless explicitly supplied as ``fetch_image`` (e.g. via
    ``--online`` in the CLI or an injected test double).  Raises on failure.
    """
    req = urllib.request.Request(
        str(url), headers={"User-Agent": "BarcodeInventoryApp/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def valid_image_url(value) -> str:
    """Return the normalized http(s) URL, or '' when invalid/malformed."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    return parts.geturl()


class ProductDetailsDialog(BaseDialog):
    """Editable product-details dialog (opened by double-clicking a row).

    Every editable database field is shown prefilled; ``Save changes``
    validates and calls ``on_save(upc, fields, base_fields=...)``.
    """

    PRICE_FIELDS = ("srp", "cost")
    INTEGER_FIELDS = ("shelf_stock", "back_stock", "quantity_on_hand")
    FLAG_FIELDS = ("discontinued", "manually_populated")

    def __init__(self, parent, row: dict, on_refresh=None, on_save=None,
                 on_delete=None, categories=None, open_url=None,
                 fetch_image=None):
        super().__init__(parent, f"{row.get('upc', '')} — Product Details")
        self.row = dict(row)
        self.on_refresh = on_refresh
        self.on_save = on_save
        self.on_delete = on_delete
        self.open_url = open_url
        self.fetch_image = fetch_image
        self.image_url = valid_image_url(row.get("image_url"))
        self.thumbnail_label = None
        self.thumbnail_pixmap = None
        self._thumb_queue: queue.Queue = queue.Queue()
        self._thumb_done = False
        self._thumb_timer = QTimer(self)
        self._thumb_timer.setInterval(30)
        self._thumb_timer.timeout.connect(self._poll_thumbnail)
        self.categories = list(categories) if categories else list(idb.DEFAULT_CATEGORIES)
        self.confirm = self._default_confirm
        self.setMinimumSize(660, 620)
        self.resize(720, 820)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)

        meta = QHBoxLayout()
        meta.addWidget(label(str(row.get("upc") or ""), "mono"))
        self.badge_label = label("", "muted")
        meta.addWidget(self.badge_label)
        meta.addSpacing(10)
        self.discontinued_badge = label("Discontinued", "redFlag")
        self.discontinued_badge.setStyleSheet(
            f"color: {PAL['orange']}; font-weight: 500; {font_css(0.88)}")
        meta.addWidget(self.discontinued_badge)
        meta.addStretch(1)
        self.status_label = label("", "okStatus")
        meta.addWidget(self.status_label)
        outer.addLayout(meta)
        outer.addWidget(hline())

        grid = form_grid()
        self.line_edits: dict[str, QLineEdit] = {}
        self.text_edits: dict[str, QPlainTextEdit] = {}

        def text_value(key):
            val = row.get(key)
            return "" if val is None else str(val)

        def price_value(key):
            val = row.get(key)
            if val is None or val == "":
                return ""
            try:
                return f"{float(val):g}"
            except (TypeError, ValueError):
                return str(val)

        def make_entry(key, initial):
            edit = QLineEdit(initial)
            edit.textEdited.connect(lambda _t: self.status_label.setText(""))
            self.line_edits[key] = edit
            return edit

        def make_text(key, initial, height):
            widget = QPlainTextEdit()
            widget.setPlainText(initial)
            widget.setMinimumHeight(height)
            widget.textChanged.connect(lambda: self.status_label.setText(""))
            self.text_edits[key] = widget
            return widget

        r = 0
        add_form_row(grid, r, "Product name", make_entry("title", text_value("title"))); r += 1
        add_form_row(grid, r, "Brand", make_entry("brand", text_value("brand"))); r += 1
        add_form_row(grid, r, "Vendor", make_entry("vendor", text_value("vendor"))); r += 1

        self.category_combo = QComboBox()
        self.category_combo.addItems(["", *self.categories])
        initial_category = text_value("category")
        if initial_category and self.category_combo.findText(initial_category) < 0:
            self.category_combo.insertItem(0, initial_category)
        self.category_combo.setCurrentText(initial_category)
        add_form_row(grid, r, "Category", self.category_combo); r += 1

        for key, text, is_price in (
            ("size", "Size", False),
            ("gpc_category", "GS1 category (GPC)", False),
            ("image_url", "Image URL", False),
            ("srp", "SRP", True),
            ("cost", "Cost", True),
            ("shelf_stock", "Shelf stock", False),
            ("back_stock", "Back stock", False),
            ("quantity_on_hand", "Quantity on hand", False),
        ):
            initial = price_value(key) if is_price else text_value(key)
            add_form_row(grid, r, text, make_entry(key, initial)); r += 1

        for key in self.INTEGER_FIELDS:
            self.line_edits[key].textChanged.connect(
                lambda *_a: self.update_stock_warning())

        self.discontinued_check = QCheckBox(
            "Discontinued / no longer available (keep in database for reference)")
        self.discontinued_check.setChecked(
            bool(idb.coerce_flag_safe(row.get("discontinued"))))
        self.discontinued_check.toggled.connect(
            lambda _v: self.status_label.setText(""))
        grid.addWidget(self.discontinued_check, r, 0, 1, 2); r += 1

        self.manually_populated_check = QCheckBox(
            "Manually populated — hide the Found / Not found highlight in the main table")
        self.manually_populated_check.setChecked(
            bool(idb.coerce_flag_safe(row.get("manually_populated"), "manually_populated")))
        self.manually_populated_check.toggled.connect(
            lambda _v: self.status_label.setText(""))
        grid.addWidget(self.manually_populated_check, r, 0, 1, 2); r += 1

        self.stock_warning_label = QLabel("")
        self.stock_warning_label.setWordWrap(True)
        self.stock_warning_label.setObjectName("stockWarning")
        self.stock_warning_label.setVisible(False)
        grid.addWidget(self.stock_warning_label, r, 0, 1, 2); r += 1

        for key, title_text, height, mono in (
            ("description", "Description", 52, False),
        ):
            widget = make_text(key, text_value(key), height)
            if mono:
                widget.setObjectName("noteBox")
            add_form_row(grid, r, title_text, widget); r += 1

        outer.addLayout(grid)
        self.info_label = label("", "muted", wrap=True)
        outer.addWidget(self.info_label)

        self.error_label = label("", "error", wrap=True)
        outer.addWidget(self.error_label)

        # Grouped action rows: secondary tools + destructive on top, primary
        # save actions right-aligned below; the lower row wraps via FlowLayout.
        self.save_close_btn = button(
            "Save && close", lambda: self._save(close_after=True), "primary")
        self.save_btn = button("Save changes", lambda: self._save())
        tools_row = QHBoxLayout()
        tools_row.setSpacing(6)
        if self.on_refresh is not None:
            self.refresh_btn = button("Re-lookup", self._do_refresh)
            tools_row.addWidget(self.refresh_btn)
        self.image_btn = button("Image", self._open_product_image,
                                tooltip=self.image_url or "No valid image URL")
        self.image_btn.setVisible(bool(self.image_url))
        tools_row.addWidget(self.image_btn)
        self.gs1_btn = button("GS1 lookup ↗", self._open_gs1_lookup,
                              tooltip="Open the GS1 Verified page for this UPC")
        tools_row.addWidget(self.gs1_btn)
        tools_row.addStretch(1)
        if self.on_delete is not None:
            self.delete_btn = button("Delete product", self._delete_clicked, "danger")
            tools_row.addWidget(self.delete_btn)
        outer.addLayout(tools_row)
        self.close_btn = button("Close", self.reject)
        actions = FlowLayout(spacing=6, align="right")
        actions.addWidget(self.close_btn)
        actions.addWidget(self.save_btn)
        actions.addWidget(self.save_close_btn)
        outer.addLayout(actions)

        if self.image_url:
            self.thumbnail_label = QLabel()
            self.thumbnail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.thumbnail_label.setVisible(False)
            outer.addWidget(self.thumbnail_label)
            if callable(self.fetch_image):
                self._start_thumbnail_fetch()

        self.update_stock_warning()
        self.refresh_info()
        # Non-modal like Tk's DetailPopover; Enter in single-line fields /
        # category / checkboxes saves & closes, Ctrl+Enter in multiline saves.
        self.setModal(False)
        for widget in (list(self.line_edits.values())
                       + list(self.text_edits.values())
                       + [self.category_combo, self.discontinued_check,
                          self.manually_populated_check]):
            widget.installEventFilter(self)
        self._baseline = self._form_snapshot()

    def _form_snapshot(self):
        return (
            tuple(self.line_edits[k].text() for k in sorted(self.line_edits)),
            tuple(self.text_edits[k].toPlainText() for k in sorted(self.text_edits)),
            self.category_combo.currentText(),
            bool(self.discontinued_check.isChecked()),
            bool(self.manually_populated_check.isChecked()),
        )

    def is_dirty(self) -> bool:
        return self._form_snapshot() != self._baseline

    def eventFilter(self, obj, event):  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if obj in self.text_edits.values():
                    if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                        self._save(close_after=True)
                        return True
                    return super().eventFilter(obj, event)
                if isinstance(obj, (QLineEdit, QComboBox, QCheckBox)):
                    self._save(close_after=True)
                    return True
        return super().eventFilter(obj, event)

    # -- editing -----------------------------------------------------------
    @staticmethod
    def _short_ts(value) -> str:
        if not value:
            return "—"
        return str(value).replace("T", " ")[:19]

    def _field_text(self, key: str) -> str:
        if key == "category":
            return self.category_combo.currentText()
        if key in self.line_edits:
            return self.line_edits[key].text()
        if key in self.text_edits:
            return self.text_edits[key].toPlainText()
        return ""

    def set_field(self, key: str, value) -> None:
        """Small helper used by tests / prefills to set a field value."""
        text = "" if value is None else str(value)
        if key == "category":
            self.category_combo.setCurrentText(text)
        elif key in self.line_edits:
            self.line_edits[key].setText(text)
        elif key in self.text_edits:
            self.text_edits[key].setPlainText(text)

    def update_stock_warning(self) -> None:
        """Warn when shelf_stock + back_stock != quantity_on_hand."""
        def parse(key):
            raw = self._field_text(key).strip()
            return int(raw) if raw != "" else 0

        try:
            shelf = parse("shelf_stock")
            back = parse("back_stock")
            qty = parse("quantity_on_hand")
        except (TypeError, ValueError):
            self._set_stock_warning(
                "Shelf stock, back stock, and quantity on hand must be whole numbers.")
            return
        if shelf + back != qty:
            self._set_stock_warning(
                f"⚠ Stock needs to be rechecked: shelf stock + back stock "
                f"({shelf + back}) does not match quantity on hand ({qty}). "
                f"Do a product recount.")
            return
        self._set_stock_warning("")

    def _set_stock_warning(self, text: str) -> None:
        self.stock_warning_text = text
        self.stock_warning_label.setText(text)
        self.stock_warning_label.setVisible(bool(text))

    def refresh_info(self) -> None:
        r = self.row
        self.info_label.setText(
            f"Added {self._short_ts(r.get('created_at'))}   ·   "
            f"Last scanned {self._short_ts(r.get('last_scanned_at'))}   ·   "
            f"Updated {self._short_ts(r.get('updated_at'))}")
        if idb.coerce_flag_safe(r.get("manually_populated"), "manually_populated"):
            self.badge_label.setText("✎ Manually populated")
            self.badge_label.setStyleSheet(f"color: {PAL['secondary']};")
        elif r.get("lookup_status") == "found":
            self.badge_label.setText("✓ Identified online")
            self.badge_label.setStyleSheet(f"color: {PAL['green']};")
        else:
            self.badge_label.setText("? Not found online")
            self.badge_label.setStyleSheet(f"color: {PAL['orange']};")
        self.discontinued_badge.setVisible(
            bool(idb.coerce_flag_safe(r.get("discontinued"))))

    def _collect_fields(self) -> tuple[dict | None, str]:
        """Read form widgets into a fields dict: (fields, error)."""
        fields = {}
        for key, widget in self.line_edits.items():
            if key == "category":
                continue
            fields[key] = widget.text()
        for key, widget in self.text_edits.items():
            fields[key] = widget.toPlainText()
        fields["category"] = self.category_combo.currentText()
        for key in self.PRICE_FIELDS:
            raw = str(fields.get(key, "")).strip()
            if raw == "":
                fields[key] = None
            else:
                try:
                    val = float(raw.replace(",", "."))
                except ValueError:
                    return None, (f"{'SRP' if key == 'srp' else 'Cost'} "
                                  "must be a number (or left blank).")
                if val < 0:
                    return None, (f"{'SRP' if key == 'srp' else 'Cost'} "
                                  "cannot be negative.")
                fields[key] = val
        labels = {"quantity_on_hand": "Quantity on hand",
                  "shelf_stock": "Shelf stock", "back_stock": "Back stock"}
        for key in ("shelf_stock", "back_stock", "quantity_on_hand"):
            raw = str(fields.get(key, "")).strip()
            if raw == "" and key == "quantity_on_hand":
                return None, f"{labels[key]} must be a whole number."
            try:
                n = int(raw) if raw != "" else 0
            except (ValueError, OverflowError):
                return None, f"{labels[key]} must be a whole number."
            if n < -idb.MAX_QUANTITY:
                return None, f"{labels[key]} is too small."
            if n > idb.MAX_QUANTITY:
                return None, f"{labels[key]} is too large."
            fields[key] = n
        fields["discontinued"] = 1 if self.discontinued_check.isChecked() else 0
        fields["manually_populated"] = (
            1 if self.manually_populated_check.isChecked() else 0)
        return fields, ""

    @classmethod
    def _values_differ(cls, key: str, first, second) -> bool:
        if key in cls.FLAG_FIELDS:
            return (bool(idb.coerce_flag_safe(first, key))
                    != bool(idb.coerce_flag_safe(second, key)))
        if key in cls.PRICE_FIELDS:
            def norm(v):
                if v is None or str(v).strip() == "":
                    return None
                try:
                    return round(float(v), 6)
                except (TypeError, ValueError):
                    return str(v)
            x, y = norm(first), norm(second)
            if x is None or y is None:
                return x != y
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                return abs(x - y) >= 1e-9
            return x != y
        if key == "quantity_on_hand" or key in cls.INTEGER_FIELDS:
            def inorm(v):
                if v is None or str(v).strip() == "":
                    return 0
                try:
                    return int(float(v))
                except (TypeError, ValueError):
                    return str(v).strip()
            return inorm(first) != inorm(second)
        return (str(first if first is not None else "").strip()
                != str(second if second is not None else "").strip())

    def _call_on_save(self, fields: dict, base_fields: dict):
        try:
            params = inspect.signature(self.on_save).parameters
        except (TypeError, ValueError):
            params = {}
        supports = "base_fields" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if supports:
            result = self.on_save(self.row["upc"], fields, base_fields=base_fields)
        else:
            result = self.on_save(self.row["upc"], fields)
        if isinstance(result, tuple) and len(result) == 2:
            return bool(result[0]), result[1]
        return bool(result), result

    def _save(self, close_after: bool = False) -> bool:
        fields, error = self._collect_fields()
        if error:
            self.error_label.setText(error)
            return False
        self.error_label.setText("")
        if self.on_save is None:
            return False
        changed = {}
        base_fields = {}
        for key, value in fields.items():
            old = self.row.get(key)
            if self._values_differ(key, value, old):
                changed[key] = value
                base_fields[key] = old
        if not changed:
            self.status_label.setText("No changes to save.")
            if close_after:
                self.accept()
            return True
        ok, result = self._call_on_save(changed, base_fields)
        if not ok:
            self.error_label.setText(str(result))
            return False
        self.row.update(result)
        self.refresh_info()
        self._baseline = self._form_snapshot()
        self.status_label.setText("Saved ✓")
        if close_after:
            self.accept()
        return True

    def _do_refresh(self):
        if self.on_refresh:
            self.on_refresh(self.row["upc"])
            self.accept()

    def _invoke_open_url(self, url: str):
        if callable(self.open_url):
            try:
                return self.open_url(url)
            except Exception:
                return None
        return QDesktopServices.openUrl(QUrl(str(url)))

    def _open_gs1_lookup(self):
        url = idb.gs1_verified_url(self.row.get("upc") or "")
        self._invoke_open_url(url)
        return url

    def _open_product_image(self):
        if not self.image_url:
            return None
        self._invoke_open_url(self.image_url)
        return self.image_url

    # -- optional thumbnail (fetch_image is injectable; opt-in only) ----
    def _start_thumbnail_fetch(self):
        fetch = self.fetch_image
        url = self.image_url

        def worker():
            try:
                data = fetch(url)
            except Exception:
                data = None
            self._thumb_queue.put(data)
            self._thumb_queue.put(None)

        self._thumb_done = False
        self._thumb_timer.start()
        threading.Thread(target=worker, daemon=True,
                         name="details-thumbnail").start()

    def _poll_thumbnail(self):
        try:
            while True:
                data = self._thumb_queue.get_nowait()
                if data is None:
                    self._thumb_done = True
                    continue
                self._apply_thumbnail(data)
        except queue.Empty:
            pass
        if self._thumb_done:
            self._thumb_timer.stop()

    def _apply_thumbnail(self, data) -> bool:
        """Apply fetched bytes or a QPixmap to the thumbnail label."""
        if data is None:
            return False
        if isinstance(data, QPixmap):
            pm = data
        else:
            try:
                raw = bytes(data)
            except Exception:
                return False
            if not raw:
                return False
            pm = QPixmap()
            if not pm.loadFromData(raw):
                return False
        if pm.isNull():
            return False
        scaled = pm.scaled(180, 180, Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        if not scaled.isNull():
            pm = scaled
        self.thumbnail_pixmap = pm
        if self.thumbnail_label is not None:
            self.thumbnail_label.setPixmap(pm)
            self.thumbnail_label.setVisible(True)
        return True

    def wait_for_thumbnail(self, timeout: float = 2.0):
        """Deterministic helper for tests: poll until fetch completes."""
        import time
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            self._poll_thumbnail()
            if self.thumbnail_pixmap is not None or self._thumb_done:
                return self.thumbnail_pixmap
            time.sleep(0.005)
        self._poll_thumbnail()
        return self.thumbnail_pixmap

    def _default_confirm(self, title: str, text: str) -> bool:
        res = QMessageBox.question(
            self, title, text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return res == QMessageBox.StandardButton.Yes

    def _delete_clicked(self):
        if self.on_delete is None:
            return
        if not self.confirm(
                "Delete product",
                f"Delete {self.row['upc']} from the inventory database?"):
            return
        result = self.on_delete(self.row["upc"])
        ok, msg = result if isinstance(result, tuple) and len(result) == 2 else (bool(result), "")
        if not ok:
            self.error_label.setText(str(msg))
            return
        self.accept()


# ── Edit databases dialog ─────────────────────────────────────────────
class EditDatabasesDialog(BaseDialog):
    """Manage labeled databases: reorder, copy, clear, rename, delete.

    The 'Default' database is protected from rename/delete (mirrors upstream
    ``EditDatabasesDialog`` + ``DatabaseRegistry``).
    """

    def __init__(self, parent, app):
        super().__init__(parent, "Edit databases")
        self.app = app
        self.confirm = self._default_confirm
        self.setMinimumSize(460, 430)
        self.resize(500, 480)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)
        outer.addWidget(label("Edit databases", "dialogTitle"))
        outer.addWidget(label(
            "Reorder with the arrows, copy a database, or select one to rename, "
            "clear, or delete it. This order is the Database dropdown order.",
            "muted", wrap=True))

        self.list_widget = QListWidget()
        self.listbox = self.list_widget  # upstream attribute name
        self.list_widget.currentRowChanged.connect(lambda _r: self.update_info())
        self.list_widget.itemDoubleClicked.connect(lambda _i: self._rename_ui())
        outer.addWidget(self.list_widget, 1)

        self.info_label = label("", "muted")
        outer.addWidget(self.info_label)
        self.status_label = label("", "muted", wrap=True)
        outer.addWidget(self.status_label)

        row1 = QHBoxLayout()
        self.move_up_btn = button("↑ Move up", self.move_up)
        self.move_down_btn = button("↓ Move down", self.move_down)
        self.rename_btn = button("Rename…", self._rename_ui)
        self.copy_btn = button("Copy database", self.copy_selected)
        row1.addWidget(self.move_up_btn)
        row1.addWidget(self.move_down_btn)
        row1.addWidget(self.rename_btn)
        row1.addWidget(self.copy_btn)
        row1.addStretch(1)
        row1.addWidget(button("Done", self.accept, "primary"))
        outer.addLayout(row1)

        row2 = QHBoxLayout()
        self.clear_btn = button("Clear entries", self.clear_selected)
        self.delete_btn = button("Delete…", self.delete_selected, "danger")
        row2.addWidget(self.clear_btn)
        row2.addWidget(self.delete_btn)
        row2.addStretch(1)
        outer.addLayout(row2)

        self.reload()

    @staticmethod
    def _default_confirm(title: str, text: str) -> bool:
        res = QMessageBox.question(
            None, title, text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return res == QMessageBox.StandardButton.Yes

    def selected_label(self) -> str | None:
        item = self.list_widget.currentItem()
        return item.text() if item is not None else None

    _selected_label = selected_label

    def reload(self, select: str | None = None) -> list[str]:
        labels = self.app.registry.list_labels()
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for lbl in labels:
            self.list_widget.addItem(lbl)
        self.list_widget.blockSignals(False)
        if labels:
            target = 0
            if select:
                for i, lbl in enumerate(labels):
                    if idb.slugify(lbl) == idb.slugify(select):
                        target = i
                        break
            self.list_widget.setCurrentRow(target)
        self.update_info()
        return labels

    def update_info(self) -> None:
        label_text = self.selected_label()
        if not label_text:
            self.info_label.setText("")
            return
        s = self.app.database_stats(label_text)
        current = ("  ·  current"
                   if idb.slugify(label_text) == idb.slugify(self.app.label) else "")
        self.info_label.setText(
            f"{s['products']} products  ·  {s['units']} units on hand{current}")

    def _move(self, delta: int) -> bool:
        row = self.list_widget.currentRow()
        if row < 0:
            return False
        labels = list(self.app.registry.list_labels())
        j = row + delta
        if j < 0 or j >= len(labels):
            return False
        labels[row], labels[j] = labels[j], labels[row]
        self.app.registry.set_order(labels)
        self.reload(select=labels[j])
        self.app.refresh_db_choices()
        self.app._log(f"Database order: {', '.join(labels)}")
        return True

    def move_up(self) -> bool:
        return self._move(-1)

    def move_down(self) -> bool:
        return self._move(1)

    def copy_selected(self):
        label_text = self.selected_label()
        if not label_text:
            return False, ""
        target = self.app.registry.copy_target(label_text)
        ok, message = self.app.copy_database(label_text)
        self.reload(select=target if ok else label_text)
        self.status_label.setText(message)
        return ok, message

    def clear_selected(self):
        label_text = self.selected_label()
        if not label_text:
            return False, 0
        s = self.app.database_stats(label_text)
        if s["products"] == 0:
            msg = f"Database '{label_text}' has no entries to clear."
            self.status_label.setText(msg)
            return False, 0
        msg = (f"Clear all entries from database '{label_text}'?\n\n"
               f"{s['products']} products and {s['units']} units on hand will be "
               f"removed. The database itself is kept.\n\n"
               "This cannot be undone.")
        if not self.confirm("Clear entries", msg):
            self.app._log(f"Clear entries in '{label_text}' cancelled.")
            return False, 0
        ok, removed = self.app.clear_database(label_text)
        self.reload(select=label_text)
        if not ok:
            self.status_label.setText(f"Could not clear '{label_text}'.")
        return ok, removed

    def rename_selected(self, new_label: str):
        old = self.selected_label()
        if not old:
            return False, ""
        if idb.slugify(old) == idb.DEFAULT_DATABASE_LABEL:
            msg = "The Default database is protected and cannot be renamed."
            self.status_label.setText(msg)
            self.app._log(msg)
            return False, msg
        new = (new_label or "").strip()
        if not new or idb.slugify(new) == idb.slugify(old):
            return False, ""
        ok, message = self.app.rename_database(old, new)
        self.reload(select=new if ok else old)
        self.status_label.setText(message)
        return ok, message

    def _rename_ui(self):
        old = self.selected_label()
        if not old:
            return
        if idb.slugify(old) == idb.DEFAULT_DATABASE_LABEL:
            self.rename_selected("")
            return
        def _require_label(value):
            if not (value or "").strip():
                raise ValueError("Enter a label first.")
            return value.strip()

        dlg = PromptDialog(self, "Rename database", f"New label for '{old}':",
                           initial=old, validate=_require_label)
        if dlg.exec() and dlg.result:
            self.rename_selected(dlg.result)

    def delete_selected(self):
        label_text = self.selected_label()
        if not label_text:
            return False, ""
        if idb.slugify(label_text) == idb.DEFAULT_DATABASE_LABEL:
            msg = "The Default database is protected and cannot be deleted."
            self.status_label.setText(msg)
            self.app._log(msg)
            return False, msg
        s = self.app.database_stats(label_text)
        msg = (f"Delete database '{label_text}'?\n\n"
               f"{s['products']} products and {s['units']} units on hand will be "
               f"permanently removed.\n\n"
               f"File: {self.app.registry.path_for(label_text)}\n\n"
               "This cannot be undone.")
        if not self.confirm("Delete database", msg):
            self.app._log(f"Delete database '{label_text}' cancelled.")
            return False, "cancelled"
        ok, message = self.app.delete_database(label_text)
        self.reload(select=None)
        if not ok:
            self.status_label.setText(message)
        return ok, message


# ── Audit inventory override dialog (3 stages) ───────────────────────
class InventoryAuditDialog(BaseDialog):
    """Override stock count dialog for Audit inventory mode.

    Step 1 entry -> Step 2 confirm (old → new split + spoilage dated stock) ->
    Step 3 spoilage check prompt when conflict/unknown.  Nothing is saved
    until Confirm override; Cancel/Escape/close discard the count.
    """

    def __init__(self, app, code: str, row: dict, spoilage: dict | None = None):
        super().__init__(app if isinstance(app, QWidget) else None,
                         "Audit inventory — Override stock count")
        self.app = app
        self.code = code
        self.row = dict(row)
        self.spoilage = (spoilage if isinstance(spoilage, dict)
                         else app._spoilage_stock_for(code))
        self._closed = False
        self._saving = False
        self._value: int | None = None
        self._reason = "enter"
        self._next_code: str | None = None
        self.stage = "entry"
        self._last_digit_t: float | None = None
        self._run_digits: list[str] = []
        self._run_start_value = str(self.row.get("quantity_on_hand") or 0)
        self._scanner_active = False
        self._scanner_digits: list[str] = []
        self.setMinimumWidth(520)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)

        outer.addWidget(label("AUDIT INVENTORY · OVERRIDE STOCK COUNT", "sectionTitle"))
        outer.addWidget(label(self.row.get("title") or "(unknown product)", "dialogTitle", wrap=True))
        meta_parts = [str(self.code)]
        for key in ("brand", "size", "category"):
            val = self.row.get(key)
            if val:
                meta_parts.append(str(val))
        outer.addWidget(label(" · ".join(meta_parts), "muted", wrap=True))

        old_qty = int(self.row.get("quantity_on_hand") or 0)
        old_shelf = int(self.row.get("shelf_stock") or 0)
        old_back = int(self.row.get("back_stock") or 0)
        self.current_label = label(
            f"Barcode Inventory stock: {old_qty} units total "
            f"(Shelf {old_shelf} · Backstock {old_back})")
        outer.addWidget(self.current_label)
        self.spoilage_label = label(self._spoilage_text(), "muted", wrap=True)
        outer.addWidget(self.spoilage_label)
        outer.addWidget(hline())

        body = QVBoxLayout()
        outer.addLayout(body)

        # ── Stage 1: entry
        self.entry_frame = QWidget()
        e = QVBoxLayout(self.entry_frame)
        e.setContentsMargins(0, 0, 0, 0)
        e.addWidget(label("New overall units on hand", "summary"))
        self.qty_edit = QLineEdit(str(old_qty))
        self.qty_edit.setMaximumWidth(140)
        self.qty_edit.setStyleSheet(f"{font_css(1.55)} padding: 5px;")
        self.qty_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e.addWidget(self.qty_edit)
        e.addWidget(label(
            "Enter reviews the override · nothing saves until Confirm override · "
            "Cancel/Escape discard · scanning next UPC queues it after confirmation",
            "muted", wrap=True))
        self.error_label = label("", "error", wrap=True)
        e.addWidget(self.error_label)
        entry_btns = QHBoxLayout()
        entry_btns.addStretch(1)
        self.cancel_btn = button("Cancel", lambda: self._cancel_dialog())
        entry_btns.addWidget(self.cancel_btn)
        self.save_btn = button("Review override (Enter)", lambda: self._review("enter"), "primary")
        entry_btns.addWidget(self.save_btn)
        e.addLayout(entry_btns)
        body.addWidget(self.entry_frame)

        # ── Stage 2: confirm override
        self.confirm_frame = QWidget()
        c = QVBoxLayout(self.confirm_frame)
        c.setContentsMargins(0, 0, 0, 0)
        c.addWidget(label("Confirm override stock count", "dialogTitle"))
        self.confirm_summary_label = box_label("")
        c.addWidget(self.confirm_summary_label)
        self.confirm_warning_label = label("", "stockWarning", wrap=True)
        self.confirm_warning_label.setVisible(False)
        c.addWidget(self.confirm_warning_label)
        self.confirm_error_label = label("", "error", wrap=True)
        c.addWidget(self.confirm_error_label)
        confirm_btns = QHBoxLayout()
        confirm_btns.addStretch(1)
        self.back_btn = button("Back", self._back_to_entry)
        self.confirm_cancel_btn = button("Cancel", lambda: self._cancel_dialog())
        self.confirm_btn = button("Confirm override", lambda: self._confirm_override(), "primary")
        confirm_btns.addWidget(self.back_btn)
        confirm_btns.addWidget(self.confirm_cancel_btn)
        confirm_btns.addWidget(self.confirm_btn)
        c.addLayout(confirm_btns)
        body.addWidget(self.confirm_frame)

        # ── Stage 3: spoilage check needed
        self.spoilage_frame = QWidget()
        s = QVBoxLayout(self.spoilage_frame)
        s.setContentsMargins(0, 0, 0, 0)
        spoilage_title = label("Spoilage check needed", "dialogTitle")
        spoilage_title.setStyleSheet(f"color: {PAL['orange']};")
        s.addWidget(spoilage_title)
        self.spoilage_prompt_label = box_label("")
        s.addWidget(self.spoilage_prompt_label)
        self.spoilage_error_label = label("", "error", wrap=True)
        s.addWidget(self.spoilage_error_label)
        spoilage_btns = QHBoxLayout()
        spoilage_btns.addStretch(1)
        self.close_spoilage_btn = button("Close", lambda: self._close_spoilage_prompt())
        self.open_spoilage_btn = button(
            "Open Spoilage check ↗", lambda: self._open_spoilage_check(), "primary")
        spoilage_btns.addWidget(self.close_spoilage_btn)
        spoilage_btns.addWidget(self.open_spoilage_btn)
        s.addLayout(spoilage_btns)
        body.addWidget(self.spoilage_frame)

        for btn in (self.cancel_btn, self.save_btn, self.back_btn,
                    self.confirm_cancel_btn, self.confirm_btn,
                    self.close_spoilage_btn, self.open_spoilage_btn):
            btn.setAutoDefault(False)
            btn.setDefault(False)
        self.qty_edit.returnPressed.connect(self._on_return)
        self.qty_edit.installEventFilter(self)
        self._show_stage("entry")

    def _spoilage_ok(self) -> bool:
        return bool(isinstance(self.spoilage, dict) and self.spoilage.get("ok"))

    def _spoilage_text(self) -> str:
        sp = self.spoilage
        if not isinstance(sp, dict):
            return "Spoilage Tracker dated stock: unavailable."
        if not sp.get("ok"):
            return ("Spoilage Tracker dated stock unavailable"
                    + (f" ({sp.get('error')})" if sp.get("error") else "") + ".")
        return (f"Spoilage Tracker dated stock: {int(sp.get('total') or 0)} units total "
                f"(Shelf {int(sp.get('shelf') or 0)} · Backstock {int(sp.get('backstock') or 0)})")

    def _planned_split(self, value: int) -> dict:
        old_back = max(0, int(self.row.get("back_stock") or 0))
        old_shelf = max(0, int(self.row.get("shelf_stock") or 0))
        old_qty = int(self.row.get("quantity_on_hand") or 0)
        if int(value) < 0:
            back, shelf = 0, int(value)
        else:
            back = max(0, min(old_back, int(value)))
            shelf = max(0, int(value) - back)
        return {"prev_qty": old_qty, "prev_shelf": old_shelf,
                "prev_back": old_back, "shelf": shelf, "back": back,
                "total": int(value)}

    def _conflict(self, value: int) -> bool:
        if not self._spoilage_ok():
            return True
        return int(self.spoilage.get("total") or 0) != value

    def _confirm_summary_text(self) -> str:
        value = int(self._value or 0)
        split = self._planned_split(value)
        return (
            f"Product: {self.row.get('title') or '(unknown product)'}\n"
            f"UPC/EAN: {self.code}\n"
            f"Barcode Inventory stock: {split['prev_qty']} → {value} units total\n"
            f"Shelf {split['prev_shelf']} → {split['shelf']} · "
            f"Backstock {split['prev_back']} → {split['back']}\n"
            f"{self._spoilage_text()}"
        )

    def _confirm_warning_text(self) -> str:
        value = int(self._value or 0)
        sp = self.spoilage if isinstance(self.spoilage, dict) else {}
        if not sp.get("ok"):
            return ("Spoilage Tracker dated stock could not be checked"
                    + (f" ({sp.get('error')})" if sp.get("error") else "")
                    + ". Confirming still saves the Barcode Inventory override; "
                      "if Spoilage Tracker cannot be updated automatically, a "
                      "Spoilage check is offered to verify expiration dates.")
        dated = int(sp.get("total") or 0)
        if dated != value:
            diff = value - dated
            return (f"Count conflict: the new total ({value} units) differs "
                    f"from Spoilage Tracker dated stock by "
                    f"{'+' if diff > 0 else ''}{diff} units (Spoilage total "
                    f"{dated}). Confirming will update Spoilage Tracker stock "
                    "to the new total and preserve existing expiration dates "
                    "(earliest lots are reduced first when decreasing).")
        return ""

    def _spoilage_prompt_text(self) -> str:
        value = int(self._value or 0)
        split = self._planned_split(value)
        sp = self.spoilage if isinstance(self.spoilage, dict) else {}
        if sp.get("ok"):
            dated = (f" Spoilage Tracker currently has "
                     f"{int(sp.get('total') or 0)} dated units "
                     f"(Shelf {int(sp.get('shelf') or 0)} · "
                     f"Backstock {int(sp.get('backstock') or 0)}).")
        else:
            dated = (" Spoilage Tracker dated stock could not be checked"
                     + (f" ({sp.get('error')})" if sp.get("error") else "") + ".")
        return (
            f"Barcode Inventory stock for {self.row.get('title') or self.code} "
            f"was overridden to {value} units (Shelf {split['shelf']} · "
            f"Backstock {split['back']}).{dated} Spoilage Tracker could not "
            "be synced automatically. Run a Spoilage check for this item to "
            "verify expiration dates for the new total."
        )

    def _show_stage(self, stage: str) -> None:
        self.stage = stage
        self.entry_frame.setVisible(False)
        self.confirm_frame.setVisible(False)
        self.spoilage_frame.setVisible(False)
        if stage == "entry":
            self.entry_frame.setVisible(True)
            QTimer.singleShot(20, self._focus_entry)
        elif stage == "confirm":
            self.confirm_summary_label.setText(self._confirm_summary_text())
            warn = self._confirm_warning_text()
            self.confirm_warning_label.setText(warn)
            self.confirm_warning_label.setVisible(bool(warn))
            self.confirm_error_label.setText("")
            self.confirm_frame.setVisible(True)
        else:
            self.spoilage_prompt_label.setText(self._spoilage_prompt_text())
            self.spoilage_error_label.setText("")
            self.spoilage_frame.setVisible(True)

    def _focus_entry(self) -> None:
        if self._closed:
            return
        self.qty_edit.setFocus()
        self.qty_edit.selectAll()

    def _reset_run(self) -> None:
        self._last_digit_t = None
        self._run_digits = []

    def eventFilter(self, obj, event):  # noqa: N802 - Qt API
        """Detect a scanner burst typed into the qty field (Tk parity).

        A rapid run of >=8 digits is treated as the next UPC scan: the qty
        field is restored to its pre-burst value and Enter then reviews that
        count and queues the scanned code after confirmation.
        """
        if obj is self.qty_edit and event.type() == QEvent.Type.KeyPress:
            ch = event.text() or ""
            if not (len(ch) == 1 and ch.isdigit()):
                self._reset_run()
                return super().eventFilter(obj, event)
            now = time.monotonic()
            if self._scanner_active:
                self._scanner_digits.append(ch)
                self._last_digit_t = now
                return True
            if self._last_digit_t is not None and now - self._last_digit_t <= 0.08:
                self._run_digits.append(ch)
                if len(self._run_digits) >= 8:
                    self.qty_edit.setText(self._run_start_value)
                    self._scanner_active = True
                    self._scanner_digits = list(self._run_digits)
                    self._last_digit_t = now
                    try:
                        self.app.scan_filter.reset()
                    except Exception:
                        pass
                    return True
                self._last_digit_t = now
                return False
            self._run_start_value = self.qty_edit.text()
            self._run_digits = [ch]
            self._last_digit_t = now
            return False
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):  # noqa: N802 - Qt API
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._on_return()
            return
        super().keyPressEvent(event)

    def _on_return(self, event=None):
        if self._closed:
            return
        if self.stage == "entry":
            if self._scanner_active:
                next_code = "".join(self._scanner_digits)
                self._scanner_active = False
                self._scanner_digits = []
                self._reset_run()
                self._review("scan", next_code if len(next_code) >= 8 else None)
            else:
                self._review("enter")
        elif self.stage == "confirm":
            self._confirm_override()
        elif self.stage == "spoilage":
            self._close_spoilage_prompt()

    def _review(self, reason: str = "enter", next_code: str | None = None) -> bool:
        if self._closed or self._saving:
            return False
        raw = self.qty_edit.text().strip()
        valid = bool(raw) and raw.isdigit()
        if not valid:
            if reason == "scan":
                self.app._log(f"{self.code}: audit inventory — no valid units "
                              f"entered; stock unchanged.")
                self._close_dialog()
                if next_code:
                    self.app._handle_code(next_code)
                return False
            self.error_label.setText("Enter units on hand as a whole number (0 or more).")
            return False
        value = int(raw)
        if value > idb.MAX_QUANTITY:
            self.error_label.setText("Units on hand is too large (max 100,000,000).")
            return False
        self.error_label.setText("")
        self._value = value
        self._reason = reason
        self._next_code = next_code
        self._show_stage("confirm")
        return True

    def _back_to_entry(self) -> None:
        if self._closed or self._saving:
            return
        self._show_stage("entry")

    def _confirm_override(self, event=None):
        if self._closed or self._saving or self.stage != "confirm":
            return
        if self._value is None:
            return
        value = int(self._value)
        old = int(self.row.get("quantity_on_hand") or 0)
        self._saving = True
        try:
            self.app.db.set_quantity(self.code, value)
        except Exception as exc:
            self._saving = False
            self.confirm_error_label.setText(f"Override failed: {exc}")
            self.app._log(f"{self.code}: audit inventory override failed: {exc}")
            return
        self._saving = False
        try:
            self.row = self.app.db.get(self.code) or self.row
        except Exception:
            pass
        self.app._log(
            f"{self.code}  {self.row.get('title') or '(unknown product)'}  "
            f"audit inventory override — stock {old} → {value} (confirmed)")
        try:
            self.app.refresh_list(prefer_code=self.code)
        except Exception:
            pass
        # Mirror the override into Spoilage Tracker lots automatically.  Only
        # fall back to the manual Spoilage check prompt when the local store is
        # unavailable or could not be updated.
        split = self._planned_split(value)
        mirror_res = None
        mirror_fn = getattr(self.app, "_reconcile_spoilage_stock", None)
        if callable(mirror_fn):
            try:
                mirror_res = mirror_fn(
                    self.code, split["shelf"], split["back"], value, create=True)
            except Exception as exc:
                mirror_res = {"ok": False, "error": str(exc)}
        if isinstance(mirror_res, dict) and mirror_res.get("ok"):
            self.spoilage = {
                **(self.spoilage if isinstance(self.spoilage, dict) else {}),
                "ok": True, "available": True,
                "shelf": int(mirror_res.get("shelf", split["shelf"]) or 0),
                "backstock": int(mirror_res.get("backstock", split["back"]) or 0),
                "total": int(mirror_res.get("total", value) or 0),
            }
        if self._conflict(value):
            self._show_stage("spoilage")
            return
        next_code = self._next_code
        self._close_dialog()
        if next_code:
            self.app._handle_code(next_code)

    def _open_spoilage_check(self, event=None):
        if self._closed or self._value is None:
            return
        value = int(self._value)
        split = self._planned_split(value)
        ok, msg = self.app.open_spoilage_check(
            self.code, split["shelf"], split["back"], value)
        if not ok:
            self.spoilage_error_label.setText(str(msg))
            return
        self._close_dialog()

    def _close_spoilage_prompt(self, event=None):
        if self._closed:
            return
        next_code = self._next_code
        self._close_dialog()
        if next_code:
            self.app._handle_code(next_code)

    def _cancel_dialog(self, event=None):
        if self._closed:
            return
        self._close_dialog()

    def close_for_new_scan(self) -> None:
        self._cancel_dialog()

    def _close_dialog(self, focus: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        if getattr(self.app, "_inventory_audit_popup", None) is self:
            self.app._inventory_audit_popup = None
        self.close()


# ── Undo history dialog ───────────────────────────────────────────────
class UndoHistoryDialog(BaseDialog):
    """Lists the last edits for this desktop user and undoes selected ones."""

    def __init__(self, parent, db, on_undone=None, limit: int = 10):
        super().__init__(parent, "Undo recent changes")
        self.db = db
        self.on_undone = on_undone
        self.limit = limit
        self.entries: list[dict] = []
        self._row_ids: list[int] = []
        self.resize(840, 380)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(8)
        outer.addWidget(label("Undo a recent database change", "dialogTitle"))
        self.subtitle_label = label(
            f"Showing the last {limit} edits by {db.history_actor()} in this database. "
            "Select one or more changes (Ctrl/Shift-click) to undo.", "muted", wrap=True)
        outer.addWidget(self.subtitle_label)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["When", "Change"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 160)
        self.table.itemSelectionChanged.connect(self._on_select)
        outer.addWidget(table_card(self.table), 1)

        self.status_label = label("", "muted", wrap=True)
        outer.addWidget(self.status_label)

        btns = QHBoxLayout()
        self.undo_btn = button("Undo selected change(s)", self.undo_selected, "primary")
        self.undo_btn.setEnabled(False)
        btns.addWidget(self.undo_btn)
        btns.addStretch(1)
        self.close_btn = button("Close", self.reject)
        btns.addWidget(self.close_btn)
        outer.addLayout(btns)
        self.refresh()

    def refresh(self) -> list[dict]:
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self._row_ids = []
        self.entries = self.db.recent_edits(limit=self.limit)
        if not self.entries:
            self.status_label.setText(
                f"No recent edits by {self.db.history_actor()} in this database.")
            self.undo_btn.setEnabled(False)
            self.table.blockSignals(False)
            return self.entries
        self.table.setRowCount(len(self.entries))
        for idx, entry in enumerate(self.entries):
            when = str(entry.get("created_at") or "").replace("T", " ")[:19]
            summary = entry.get("summary") or entry.get("action") or ""
            self.table.setItem(idx, 0, QTableWidgetItem(when))
            self.table.setItem(idx, 1, QTableWidgetItem(summary))
            self._row_ids.append(int(entry["id"]))
        self.table.blockSignals(False)
        self.status_label.setText(
            f"{len(self.entries)} recent edit(s). Select one or more "
            "(Ctrl/Shift-click) and press Undo selected change(s).")
        self.undo_btn.setEnabled(False)
        return self.entries

    def select_ids(self, ids) -> None:
        wanted = {int(i) for i in ids}
        self.table.clearSelection()
        flags = (QItemSelectionModel.SelectionFlag.Select
                 | QItemSelectionModel.SelectionFlag.Rows)
        for row, hid in enumerate(self._row_ids):
            if hid in wanted:
                self.table.selectionModel().select(
                    self.table.model().index(row, 0), flags)
        self._on_select()

    def selected_ids(self) -> list[int]:
        rows = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        return [self._row_ids[r] for r in rows if 0 <= r < len(self._row_ids)]

    def _on_select(self) -> None:
        self.undo_btn.setEnabled(bool(self.table.selectionModel().selectedRows()))

    def undo_selected(self):
        ids = self.selected_ids()
        if not ids:
            return False, "Select at least one edit to undo."
        self.undo_btn.setEnabled(False)
        ok, message = self.db.undo_history_entries(ids)
        if self.on_undone is not None:
            try:
                self.on_undone(ok, message)
            except Exception:
                pass
        self.refresh()
        self.status_label.setText(message)
        self.status_label.setStyleSheet(
            f"color: {PAL['green'] if ok else PAL['red']};")
        return ok, message


# ── Audit anomalies popup ─────────────────────────────────────────────
class AuditAnomaliesDialog(BaseDialog):
    """Two-part audit anomalies: missing tags and new catalog items."""

    def __init__(self, parent, app, new_rows: list[dict], missing_rows: list[dict]):
        super().__init__(parent, f"Audit anomalies — {app.label}")
        self.app = app
        self.new_rows = list(new_rows)
        self.missing_rows = list(missing_rows)
        self.resize(940, 700)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(6)
        summary = (f"{len(self.missing_rows)} missing tag(s)  ·  "
                   f"{len(self.new_rows)} new item(s)")
        outer.addWidget(label(summary, "summary"))
        outer.addWidget(label(
            "Missing tags = existing catalog items not scanned during Audit "
            "lost tags (orange). New items = UPCs added during Audit product "
            "catalog (green).", "muted", wrap=True))

        marks = app._audit_marks_for()
        if not marks["scanned"] and not marks["new"]:
            outer.addWidget(label(
                "No audit scans recorded for this database yet — turn on "
                "Audit lost tags or Audit product catalog and scan the aisle.",
                "muted", wrap=True))

        self.rows = anomaly_rows(self.new_rows, self.missing_rows)
        self.columns = anomaly_columns()

        self.missing_heading = label(
            f"Missing tags ({len(self.missing_rows)})", "summary")
        outer.addWidget(self.missing_heading)
        if not marks["scanned"]:
            self.missing_hint = label(
                "No Audit lost tags scan recorded yet.", "muted", wrap=True)
        elif not self.missing_rows:
            self.missing_hint = label(
                "No missing tags — every existing catalog item was scanned.",
                "muted", wrap=True)
        else:
            self.missing_hint = label(
                "In the catalog but not scanned in this Audit lost tags run.",
                "muted", wrap=True)
        outer.addWidget(self.missing_hint)
        self.missing_model = ListTableModel(
            self.columns, anomaly_rows([], self.missing_rows), row_key="upc")
        self.missing_table = QTableView()
        configure_table_view(self.missing_table, self.missing_model,
                             select_rows=True, single=True)
        autosize_columns(self.missing_table, self.columns, stretch_key="title")
        outer.addWidget(table_card(self.missing_table), 1)

        self.new_heading = label(f"New items ({len(self.new_rows)})", "summary")
        outer.addWidget(self.new_heading)
        if not self.new_rows:
            self.new_hint = label(
                "No new items — turn on Audit product catalog and scan unknown "
                "UPCs.", "muted", wrap=True)
        else:
            self.new_hint = label(
                "Added to this catalog in this Audit product catalog run.",
                "muted", wrap=True)
        outer.addWidget(self.new_hint)
        self.new_model = ListTableModel(
            self.columns, anomaly_rows(self.new_rows, []), row_key="upc")
        self.new_table = QTableView()
        configure_table_view(self.new_table, self.new_model,
                             select_rows=True, single=True)
        autosize_columns(self.new_table, self.columns, stretch_key="title")
        outer.addWidget(table_card(self.new_table), 1)

        self.status_label = label("", "muted", wrap=True)
        outer.addWidget(self.status_label)

        btns = QHBoxLayout()
        self.reset_btn = button("Reset audit marks", self.reset_marks)
        self.reset_btn.setEnabled(bool(marks["scanned"] or marks["new"]))
        btns.addWidget(self.reset_btn)
        btns.addStretch(1)
        self.close_btn = button("Close", self.reject, "primary")
        btns.addWidget(self.close_btn)
        outer.addLayout(btns)

    def reset_marks(self) -> bool:
        self.app._reset_audit_marks()
        self.reset_btn.setEnabled(False)
        self.status_label.setText("Audit marks cleared.")
        self.accept()
        return True


# ── Manual add product dialog ─────────────────────────────────────────
class ManualAddDialog(BaseDialog):
    """Create a product row by hand (UPC + fields + stock split)."""

    def __init__(self, parent, categories=None, initial_upc: str = "",
                 on_submit=None):
        super().__init__(parent, "Add product manually")
        self.categories = list(categories) if categories else list(idb.DEFAULT_CATEGORIES)
        self.on_submit = on_submit
        self.setMinimumWidth(520)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)
        outer.addWidget(label("Add product manually", "dialogTitle"))

        grid = form_grid()
        self.line_edits: dict[str, QLineEdit] = {}
        self.upc_edit = QLineEdit(initial_upc)
        self.line_edits["upc"] = self.upc_edit
        add_form_row(grid, 0, "UPC/EAN", self.upc_edit)
        rows = [
            ("title", "Product name"),
            ("brand", "Brand"),
            ("vendor", "Vendor"),
            ("size", "Size"),
            ("srp", "SRP"),
            ("cost", "Cost"),
            ("shelf_stock", "Shelf stock"),
            ("back_stock", "Back stock"),
            ("quantity_on_hand", "Quantity on hand"),
        ]
        r = 1
        for key, text in rows:
            edit = QLineEdit()
            self.line_edits[key] = edit
            add_form_row(grid, r, text, edit); r += 1
        self.category_combo = QComboBox()
        self.category_combo.addItems(["", *self.categories])
        add_form_row(grid, r, "Category", self.category_combo); r += 1
        self.description_edit = QPlainTextEdit()
        self.description_edit.setFixedHeight(54)
        add_form_row(grid, r, "Description", self.description_edit); r += 1
        self.discontinued_check = QCheckBox("Discontinued / no longer available")
        grid.addWidget(self.discontinued_check, r, 0, 1, 2); r += 1
        self.manually_populated_check = QCheckBox(
            "Manually populated — hide the Found / Not found highlight in the main table")
        grid.addWidget(self.manually_populated_check, r, 0, 1, 2); r += 1
        outer.addLayout(grid)

        self.error_label = label("", "error", wrap=True)
        outer.addWidget(self.error_label)
        btns = QHBoxLayout()
        btns.addStretch(1)
        self.cancel_btn = button("Cancel", self.reject)
        self.add_btn = button("Add product", self._submit, "primary")
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.add_btn)
        outer.addLayout(btns)

    def _collect_fields(self):
        upc = idb.normalize_code(self.upc_edit.text())
        if not upc:
            return None, "Enter a UPC/EAN first."
        if not upc.isdigit():
            return None, "UPC/EAN must be digits."
        rec: dict = {"upc": upc}
        for key in ("title", "brand", "vendor", "size"):
            rec[key] = self.line_edits[key].text().strip()
        rec["description"] = self.description_edit.toPlainText().strip()
        rec["category"] = self.category_combo.currentText().strip()
        for key, name in (("srp", "SRP"), ("cost", "Cost")):
            raw = self.line_edits[key].text().strip()
            if raw == "":
                rec[key] = None
            else:
                try:
                    val = float(raw.replace(",", "."))
                except ValueError:
                    return None, f"{name} must be a number (or left blank)."
                if val < 0:
                    return None, f"{name} cannot be negative."
                rec[key] = val
        stock_labels = {"quantity_on_hand": "Quantity on hand",
                        "shelf_stock": "Shelf stock", "back_stock": "Back stock"}
        for key in ("quantity_on_hand", "shelf_stock", "back_stock"):
            raw = self.line_edits[key].text().strip()
            if raw == "":
                rec[key] = 0 if key == "quantity_on_hand" else None
                continue
            try:
                n = int(raw)
            except (ValueError, OverflowError):
                return None, f"{stock_labels[key]} must be a whole number."
            if n < -idb.MAX_QUANTITY:
                return None, f"{stock_labels[key]} is too small."
            if n > idb.MAX_QUANTITY:
                return None, f"{stock_labels[key]} is too large."
            rec[key] = n
        rec["discontinued"] = 1 if self.discontinued_check.isChecked() else 0
        rec["manually_populated"] = (
            1 if self.manually_populated_check.isChecked() else 0)
        return rec, ""

    def _submit(self) -> bool:
        rec, error = self._collect_fields()
        if error:
            self.error_label.setText(error)
            return False
        if self.on_submit is not None:
            result = self.on_submit(rec)
            ok, payload = (result if isinstance(result, tuple) and len(result) == 2
                           else (bool(result), result))
            if not ok:
                self.error_label.setText(str(payload))
                return False
        self.accept()
        return True


# ── Data quality dialog (minimal functional subset) ───────────────────
class DataQualityDialog(BaseDialog):
    """Functional data-quality report: duplicates / missing / invalid GTINs,
    cross-aisle fill of empty fields (never overwrites), jump to a product."""

    def __init__(self, parent, app):
        super().__init__(parent, "Data quality")
        self.app = app
        self.resize(920, 620)
        self.report: dict = {}
        self.issue_rows: list[dict] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(8)
        outer.addWidget(label("Data quality — all local databases", "dialogTitle"))
        self.summary_label = label("", "summary", wrap=True)
        outer.addWidget(self.summary_label)
        outer.addWidget(label(
            "Read-only report built with upstream data_quality.analyze_products. "
            "Cross-aisle fill only fills still-empty fields and never overwrites; "
            "online enrichment and duplicate removal stay in the Tk app.",
            "muted", wrap=True))

        self.columns = dq_issue_columns()
        self.model = ListTableModel(self.columns, [], row_key="upc")
        self.table = QTableView()
        configure_table_view(self.table, self.model, select_rows=True, single=True)
        autosize_columns(self.table, self.columns, stretch_key="title")
        outer.addWidget(table_card(self.table), 1)

        self.status_label = label("", "muted", wrap=True)
        outer.addWidget(self.status_label)

        btns = QHBoxLayout()
        self.fill_btn = button("Fill empty fields from other aisles", self.apply_cross_aisle)
        btns.addWidget(self.fill_btn)
        self.open_btn = button("Open selected product", self.open_selected)
        btns.addWidget(self.open_btn)
        self.refresh_btn = button("Refresh", self.refresh)
        btns.addWidget(self.refresh_btn)
        btns.addStretch(1)
        self.close_btn = button("Close", self.reject, "primary")
        btns.addWidget(self.close_btn)
        outer.addLayout(btns)
        self.refresh()

    def refresh(self) -> dict:
        self.report = self.app.data_quality_report()
        self.issue_rows = dq_issue_rows(self.report)
        self.model.set_rows(self.issue_rows)
        s = self.report.get("summary") or {}
        missing = s.get("missing") or {}
        self.summary_label.setText(
            f"{s.get('products', 0)} products across {s.get('databases', 0)} database(s)  ·  "
            f"{s.get('duplicate_groups', 0)} duplicate group(s)  ·  "
            f"missing vendor {missing.get('vendor', 0)}, cost {missing.get('cost', 0)}, "
            f"category {missing.get('category', 0)}  ·  "
            f"{s.get('invalid_gtins', 0)} invalid GTIN(s)")
        return self.report

    def selected_row(self) -> dict | None:
        sel = self.table.selectionModel()
        if sel is not None and sel.selectedRows():
            return self.model.row_at(sel.selectedRows()[0].row())
        idx = self.table.currentIndex()
        if not idx.isValid():
            return None
        return self.model.row_at(idx.row())

    def apply_cross_aisle(self) -> dict:
        proposals = self.app.data_quality_cross_aisle_proposals()
        if not proposals:
            result = {"applied_rows": 0, "applied_fields": 0, "skipped": 0, "errors": []}
            self.status_label.setText("No cross-aisle fills available.")
            return result
        result = self.app.apply_data_quality_proposals(
            proposals, allowed_categories=self.app.category_reg.list_categories())
        self.refresh()
        self.status_label.setText(
            f"Filled {result['applied_fields']} empty field(s) on "
            f"{result['applied_rows']} product(s); skipped {result['skipped']}.")
        return result

    def open_selected(self):
        row = self.selected_row()
        if not row:
            self.status_label.setText("Select an issue row first.")
            return None
        product = self.app.open_data_quality_product(
            row.get("db_slug") or "", row.get("upc") or "")
        if product is None:
            self.status_label.setText(
                f"Product {row.get('upc')} was not found.")
            return None
        self.status_label.setText(
            f"Opened {row.get('upc')} in '{self.app.label}'.")
        return product


class BulkQuantityDialog(BaseDialog):
    """Set quantity on hand for all selected products to one number."""

    def __init__(self, parent, count: int, initial: int = 0,
                 maximum: int = idb.MAX_QUANTITY):
        super().__init__(parent, "Edit quantity in bulk")
        self.count = max(1, int(count))
        self.maximum = max(0, int(maximum))
        self.setMinimumWidth(460)
        noun = "product" if self.count == 1 else "products"
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)
        outer.addWidget(label(
            f"Set quantity on hand for {self.count} selected {noun}:",
            "bigPrompt", wrap=True))
        self.spin = QSpinBox()
        self.spin.setRange(-self.maximum, self.maximum)
        self.spin.setSingleStep(1)
        self.spin.setValue(max(-self.maximum, min(int(initial), self.maximum)))
        self.spin.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.spin.setToolTip(
            "Quantity on hand to assign to every selected product (use the "
            "up/down counter or type a whole number)")
        outer.addWidget(self.spin)
        outer.addWidget(label(
            "This replaces quantity on hand for every selected product. Back "
            "stock is preserved up to the new quantity; any remaining units go "
            "to shelf stock so Shelf + Back = Qty.", "muted", wrap=True))
        outer.addWidget(label(
            "You will be asked to confirm the bulk quantity change before it "
            "is applied.", "muted", wrap=True))
        self.apply_btn = button("Apply", self.accept, "primary")
        cancel = button("Cancel", self.reject)
        outer.addLayout(button_row(cancel, self.apply_btn, stretch=True))

    def quantity(self) -> int:
        return int(self.spin.value())


class MoveToDatabaseDialog(BaseDialog):
    """Move the selected products from the current aisle database to another."""

    def __init__(self, parent, source_label: str, labels, codes):
        super().__init__(parent, "Move to another aisle database")
        self.source_label = source_label
        self.labels = list(labels)
        self.codes = list(codes)
        self.setMinimumWidth(540)
        noun = "product" if len(self.codes) == 1 else "products"
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)
        outer.addWidget(label(
            f"Move {len(self.codes)} selected {noun} from '{source_label}' "
            "to another aisle database:", "bigPrompt", wrap=True))
        self.combo = QComboBox()
        self.combo.addItems(self.labels)
        outer.addWidget(self.combo)
        preview = ", ".join(self.codes[:6]) + (" …" if len(self.codes) > 6 else "")
        outer.addWidget(label(f"Selected: {preview}", "muted", wrap=True))
        outer.addWidget(label(
            "Moves the selected products out of this database and into the chosen "
            "aisle database; existing categories/prices/stock are preserved. "
            "A UPC already active in the destination is refused.", "muted", wrap=True))
        self.err_label = label("", "error", wrap=True)
        outer.addWidget(self.err_label)
        self.move_btn = button("Move selected", self._submit, "primary")
        cancel = button("Cancel", self.reject)
        outer.addLayout(button_row(cancel, self.move_btn, stretch=True))

    def _submit(self) -> None:
        chosen = self.combo.currentText().strip()
        if not chosen:
            self.err_label.setText("Choose a destination aisle database.")
            return
        self.result = chosen
        self.accept()


class QuickAddProductDialog(BaseDialog):
    """Streamlined unknown-product handoff: pick database, confirm, add (no details)."""

    def __init__(self, parent, upc: str, labels):
        super().__init__(parent, "Add product to Barcode Inventory")
        self.upc = str(upc or "")
        self.labels = list(labels or [])
        self.result = None
        self.setMinimumWidth(520)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)
        outer.addWidget(label(f"UPC/EAN {self.upc}", "bigPrompt", wrap=True))
        outer.addWidget(label(
            "Choose the aisle/database this item belongs in. The item is added "
            "with quantity 0 and no product details; the online lookup runs "
            "automatically so you can see whether it was found.", "muted", wrap=True))
        outer.addWidget(label("Database to add this item to", "muted"))
        self.combo = QComboBox()
        self.combo.addItem("Select database…")
        for name in self.labels:
            self.combo.addItem(str(name))
        self.combo.currentIndexChanged.connect(self._refresh_add)
        outer.addWidget(self.combo)
        self.err_label = label("", "error", wrap=True)
        outer.addWidget(self.err_label)
        self.add_btn = button("Add product", self._submit, "primary")
        self.add_btn.setEnabled(False)
        cancel = button("Cancel", self.reject)
        outer.addLayout(button_row(cancel, self.add_btn, stretch=True))

    def _refresh_add(self, *_args) -> None:
        self.add_btn.setEnabled(self.combo.currentIndex() > 0)

    def selected_label(self) -> str:
        if self.combo.currentIndex() <= 0:
            return ""
        return self.combo.currentText().strip()

    def _submit(self) -> None:
        chosen = self.selected_label()
        if not chosen:
            self.err_label.setText("Select the database to add this item to.")
            return
        answer = QMessageBox.question(
            self, "Confirm add product",
            f"Add product {self.upc} to database '{chosen}'?\n\n"
            "It will be added with quantity 0 and no product details; the "
            "online lookup runs automatically.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.result = chosen
        self.accept()


__all__ = [
    "ProductDetailsDialog", "EditDatabasesDialog", "BulkQuantityDialog",
    "MoveToDatabaseDialog", "InventoryAuditDialog", "UndoHistoryDialog",
    "AuditAnomaliesDialog", "ManualAddDialog", "DataQualityDialog",
    "QuickAddProductDialog",
]
