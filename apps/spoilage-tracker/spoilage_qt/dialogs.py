"""Qt dialogs mirroring spoilage_app.py's Tk popups.

Each dialog validates its inputs with the same ``spoilage_db`` helpers as the
Tk app and reports through the same ``on_save``/``on_complete`` callbacks, so
the surrounding store + parity logic is identical.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tracker_bridge import sd, sm
from models import format_logged
from suiteqt.dialogs import BaseDialog, DiagnosticsDialog, TextReportDialog
from suiteqt.theme import PAL, mono_font


# ── small helpers ────────────────────────────────────────────────────
def _label(text: str = "", obj: str | None = None, wrap: bool = False) -> QLabel:
    lab = QLabel(text)
    if obj:
        lab.setObjectName(obj)
    if wrap:
        lab.setWordWrap(True)
    return lab


def _button(text: str, slot=None, primary: bool = False, danger: bool = False, link: bool = False) -> QPushButton:
    btn = QPushButton(text)
    if primary:
        btn.setObjectName("primary")
    elif danger:
        btn.setObjectName("danger")
    elif link:
        btn.setObjectName("link")
    if slot is not None:
        btn.clicked.connect(slot)
    return btn


def _hline() -> QFrame:
    line = QFrame()
    line.setObjectName("hline")
    line.setFrameShape(QFrame.Shape.NoFrame)
    return line


def _box_label(text: str = "") -> QLabel:
    """Mono text block on the light grey inset background."""
    lab = QLabel(text)
    lab.setObjectName("prefillNote")
    lab.setFont(mono_font())
    lab.setWordWrap(True)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    return lab


def _product_bits(product: dict, title: str) -> str:
    bits = [title]
    for key in ("brand", "category", "size", "source"):
        if product.get(key):
            bits.append(str(product[key]))
    return " · ".join(bits)


class _BaseDialog(BaseDialog):
    def __init__(self, parent=None):
        super().__init__(parent)


# ── Delivery / edit expiration dialog ────────────────────────────────
def confirm_short_date(parent=None) -> bool:
    """Show the red short-dated delivery warning; True = continue check-in."""
    dlg = ShortDateWarningDialog(parent)
    return dlg.exec() == QDialog.DialogCode.Accepted


class ShortDateWarningDialog(QDialog):
    """Red warning shown before saving a delivery expiring in <=8 days."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("SHORT-DATED DELIVERY WARNING")
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setStyleSheet(
            "QDialog { background: #FEE2E2; border: 3px solid #DC2626; }"
            "QLabel { color: #7F1D1D; }"
            "QLabel#shortDateTitle { color: #991B1B; font-size: 18px; font-weight: 800; }"
            "QLabel#shortDateMsg { color: #991B1B; font-size: 14px; font-weight: 800; }"
            "QLabel#shortDateSub { color: #7F1D1D; font-size: 12px; font-weight: 600; }"
            "QPushButton#shortDateContinue { background: #B91C1C; color: #FFFFFF;"
            " border: 1px solid #991B1B; border-radius: 6px; padding: 6px 14px; font-weight: 700; }"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(10)
        outer.addWidget(_label("SHORT-DATED DELIVERY WARNING", "shortDateTitle", wrap=True))
        outer.addWidget(_label(sd.SHORT_DATE_WARNING, "shortDateMsg", wrap=True))
        outer.addWidget(_label(
            "YOU CAN STILL CHECK IN THIS INVENTORY. AN URGENT TASK WILL BE CREATED "
            "FOR ADMIN USERS TO CONTACT THE VENDOR FOR CREDIT.",
            "shortDateSub", wrap=True))
        btns = QHBoxLayout()
        btns.addStretch(1)
        self.cancel_btn = _button("Cancel", self.reject)
        self.cancel_btn.setAutoDefault(False)
        self.continue_btn = _button("Continue check-in", self.accept, primary=True)
        self.continue_btn.setObjectName("shortDateContinue")
        self.continue_btn.setDefault(True)
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.continue_btn)
        outer.addLayout(btns)
        QTimer.singleShot(20, self.continue_btn.setFocus)


class ExpiryDialog(_BaseDialog):
    """Log a delivery (shelf + backstock) or edit one expiration entry."""

    def __init__(self, parent, product: dict, on_save, entry: dict | None = None,
                 stock: dict | None = None):
        super().__init__(parent)
        self.product = product
        self.on_save = on_save
        self.entry = entry
        self.stock = stock or {"total": 0, "shelf": 0, "backstock": 0}
        editing = entry is not None
        title = product.get("title") or "(no title)"
        self.setWindowTitle((("Edit expiration — " if editing else "Log delivery — ") + title[:60]))
        self.setMinimumWidth(640)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(6)

        outer.addWidget(_label("Edit expiration" if editing else "Log delivery", "dialogTitle"))
        meta = _label(_product_bits(product, title), "muted", wrap=True)
        meta.setMaximumWidth(550)
        outer.addWidget(meta)
        outer.addWidget(_label(f"UPC/EAN  {product.get('upc', '')}", "mono"))
        outer.addSpacing(4)
        outer.addWidget(_hline())
        outer.addSpacing(6)

        form = QGridLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        form.setColumnStretch(1, 1)

        self.date_edit = QLineEdit(entry["expiration_date"] if editing else "")
        self.date_edit.setPlaceholderText("YYYY-MM-DD")
        if editing:
            self.qty_edit = QLineEdit(str(entry["quantity"]))
            self.location_combo = QComboBox()
            self.location_combo.addItems(["Backstock", "Shelf"])
            self.location_combo.setCurrentText(((entry or {}).get("location") or "backstock").capitalize())
            rows = [
                ("Expiration date", self.date_edit, "YYYY-MM-DD  (or MM/DD/YYYY)"),
                ("Stock / inventory", self.qty_edit, "units received"),
                ("Location", self.location_combo, "where this stock is kept (shelf / backstock)"),
            ]
        else:
            self.shelf_edit = QLineEdit()
            self.shelf_edit.setPlaceholderText("0")
            self.back_edit = QLineEdit()
            self.back_edit.setPlaceholderText("0")
            rows = [
                ("Expiration date", self.date_edit, "YYYY-MM-DD  (or MM/DD/YYYY)"),
                ("Shelf stock", self.shelf_edit, "units going to the shelf"),
                ("Backstock", self.back_edit, "units going to backstock"),
            ]
        for i, (label, widget, hint) in enumerate(rows):
            form.addWidget(_label(label), i, 0)
            form.addWidget(widget, i, 1)
            form.addWidget(_label(hint, "muted"), i, 2)
        outer.addLayout(form)

        self.stock_hint = _label("", "summary", wrap=True)
        outer.addWidget(self.stock_hint)
        self.err_label = _label("", "error", wrap=True)
        outer.addWidget(self.err_label)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.cancel_btn = _button("Cancel", self.reject)
        self.save_btn = _button("Save entry", self._submit, primary=True)
        self.save_btn.setDefault(True)
        self.cancel_btn.setAutoDefault(False)
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.save_btn)
        outer.addSpacing(8)
        outer.addLayout(btns)

        if editing:
            self.qty_edit.textChanged.connect(lambda _t: self._update_stock_hint())
            self.qty_edit.returnPressed.connect(self._submit)
            self._baseline = (self.date_edit.text(), self.qty_edit.text(),
                              self.location_combo.currentText())
        else:
            self.shelf_edit.textChanged.connect(lambda _t: self._update_stock_hint())
            self.back_edit.textChanged.connect(lambda _t: self._update_stock_hint())
            self.shelf_edit.returnPressed.connect(self._submit)
            self.back_edit.returnPressed.connect(self._submit)
            self._baseline = (self.date_edit.text(), self.shelf_edit.text(),
                              self.back_edit.text())
        self.date_edit.returnPressed.connect(self._submit)
        self._update_stock_hint()
        QTimer.singleShot(20, self.date_edit.setFocus)

    def is_dirty(self) -> bool:
        if self.entry is None:
            return (self.date_edit.text(), self.shelf_edit.text(),
                    self.back_edit.text()) != self._baseline
        return (self.date_edit.text(), self.qty_edit.text(),
                self.location_combo.currentText()) != self._baseline

    def _update_stock_hint(self) -> None:
        total = int(self.stock.get("total") or 0)
        shelf = int(self.stock.get("shelf") or 0)
        back = int(self.stock.get("backstock") or 0)
        base = f"Current stock: {total} units total (Shelf {shelf} · Backstock {back})"
        if self.entry is not None:
            old_qty = int(self.entry.get("quantity") or 0)
            raw = (self.qty_edit.text() or "").strip()
            if raw.isdigit():
                qty = int(raw)
                after = max(0, total - old_qty + qty)
                base += f"  →  after this entry: {after} units"
            else:
                base += "  →  enter units to see the new stock total"
        else:
            raw_s = (self.shelf_edit.text() or "").strip()
            raw_b = (self.back_edit.text() or "").strip()
            if (not raw_s or raw_s.isdigit()) and (not raw_b or raw_b.isdigit()) and (raw_s or raw_b):
                add_s = int(raw_s or 0)
                add_b = int(raw_b or 0)
                base += (f"  →  after this delivery: Shelf {shelf + add_s} · "
                         f"Backstock {back + add_b} · Total {total + add_s + add_b} units")
            else:
                base += "  →  enter shelf / backstock units to see the new stock total"
        self.stock_hint.setText(base)

    def _submit(self):
        try:
            date_iso = sd.parse_date_input(self.date_edit.text())
            if self.entry is None:
                shelf = sd.parse_split_quantity(self.shelf_edit.text(), "Shelf stock")
                back = sd.parse_split_quantity(self.back_edit.text(), "Backstock")
                if shelf + back <= 0:
                    raise ValueError(
                        "Enter shelf stock or backstock units (at least one must be more than 0).")
                if sd.is_short_dated(date_iso) and not confirm_short_date(self):
                    return
                ok, payload = self.on_save(date_iso, shelf, back)
            else:
                qty = sd.parse_quantity(self.qty_edit.text())
                location = sd.normalize_location(self.location_combo.currentText())
                ok, payload = self.on_save(date_iso, qty, location)
        except ValueError as exc:
            self.err_label.setText(str(exc))
            return
        if not ok:
            self.err_label.setText(str(payload))
            return
        self.result = payload
        self.accept()


# ── Thrown-away dialog ───────────────────────────────────────────────
class ThrowawayDialog(_BaseDialog):
    """Ask how many units were thrown away for one entry (0 clears)."""

    def __init__(self, parent, product: dict, entry: dict, on_save):
        super().__init__(parent)
        self.product = product
        self.entry = entry
        self.on_save = on_save
        title = product.get("title") or "(no title)"
        self.setWindowTitle(f"Thrown away — {title[:55]}")
        self.setMinimumWidth(560)

        qty = int(entry.get("quantity") or 0)
        thrown = int(entry.get("thrown_away") or 0)
        remaining = max(0, qty - thrown)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(6)
        outer.addWidget(_label("Mark thrown away", "dialogTitle"))
        outer.addWidget(_label(_product_bits(product, title), "muted", wrap=True))
        outer.addWidget(_label(f"UPC/EAN  {product.get('upc', '')}", "mono"))
        outer.addWidget(_label(
            f"Expires {entry.get('expiration_date', '')} · {qty} unit(s) total · "
            f"{remaining} remaining · {thrown} thrown away", "muted", wrap=True))
        outer.addSpacing(6)
        outer.addWidget(_hline())
        outer.addSpacing(6)
        outer.addWidget(_label("How many units were thrown away?", "bigPrompt"))
        self.qty_spin = QSpinBox()
        self.qty_spin.setRange(0, max(qty, 0))
        self.qty_spin.setValue(thrown if thrown > 0 else qty)
        self.qty_spin.setFixedWidth(120)
        outer.addWidget(self.qty_spin)
        outer.addWidget(_label(
            f"Enter 0–{qty}. Confirm marks this row with strikethrough; enter 0 to clear the mark.",
            "muted", wrap=True))
        self.err_label = _label("", "error", wrap=True)
        outer.addWidget(self.err_label)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.cancel_btn = _button("Cancel", self.reject)
        self.cancel_btn.setAutoDefault(False)
        self.save_btn = _button("Confirm thrown away", self._submit, primary=True)
        self.save_btn.setDefault(True)
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.save_btn)
        outer.addSpacing(8)
        outer.addLayout(btns)
        self._baseline_qty = int(self.qty_spin.value())
        self._initial_spin_value = int(self.qty_spin.value())
        QTimer.singleShot(20, self.qty_spin.setFocus)

    def is_dirty(self) -> bool:
        return int(self.qty_spin.value()) != self._baseline_qty

    def _submit(self):
        units = int(self.qty_spin.value())
        max_units = int(self.entry.get("quantity") or 0)
        if units > max_units:
            self.err_label.setText(
                f"Thrown away units cannot exceed the entry's units ({max_units}).")
            return
        ok, payload = self.on_save(units)
        if not ok:
            self.err_label.setText(str(payload))
            return
        self.result = payload
        self.accept()


# ── Quick admin stock audit dialog ───────────────────────────────────
class StockAuditDialog(_BaseDialog):
    """Recount shelf/backstock for one product + expiration date."""

    def __init__(self, parent, product: dict, group: dict, on_save):
        super().__init__(parent)
        self.product = product
        self.group = group
        self.on_save = on_save
        title = product.get("title") or group.get("title") or "(no title)"
        self.setWindowTitle(f"Audit stock — {title[:55]}")
        self.setMinimumWidth(580)

        shelf_now = int(group.get("shelf_remaining") or 0)
        back_now = int(group.get("backstock_remaining") or 0)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(6)
        outer.addWidget(_label("Audit stock", "dialogTitle"))
        outer.addWidget(_label(_product_bits(product, title), "muted", wrap=True))
        outer.addWidget(_label(
            f"UPC/EAN  {product.get('upc') or group.get('upc', '')}  ·  "
            f"Expires {group.get('expiration_date', '')}", "mono"))
        outer.addWidget(_label(
            f"On record for this date: Shelf {shelf_now} · Backstock {back_now} · "
            f"Total {shelf_now + back_now} unit(s).", "muted", wrap=True))
        outer.addWidget(_label(
            "Quick recount without the wizard. Replaces this date's shelf/backstock "
            "lots and updates Barcode Inventory stock.", "muted", wrap=True))
        outer.addSpacing(6)
        outer.addWidget(_hline())
        outer.addSpacing(6)

        form = QGridLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        form.setColumnStretch(1, 1)
        max_qty = int(getattr(sd, "MAX_QUANTITY", 10_000_000))
        self.shelf_spin = QSpinBox()
        self.shelf_spin.setRange(0, max_qty)
        self.shelf_spin.setValue(shelf_now)
        self.shelf_spin.setFixedWidth(120)
        self.back_spin = QSpinBox()
        self.back_spin.setRange(0, max_qty)
        self.back_spin.setValue(back_now)
        self.back_spin.setFixedWidth(120)
        form.addWidget(_label("Shelf stock count"), 0, 0)
        form.addWidget(self.shelf_spin, 0, 1, alignment=Qt.AlignmentFlag.AlignLeft)
        form.addWidget(_label("Backstock count"), 1, 0)
        form.addWidget(self.back_spin, 1, 1, alignment=Qt.AlignmentFlag.AlignLeft)
        outer.addLayout(form)

        self.result_label = _label("", "muted", wrap=True)
        outer.addWidget(self.result_label)
        self.err_label = _label("", "error", wrap=True)
        outer.addWidget(self.err_label)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.cancel_btn = _button("Cancel", self.reject)
        self.cancel_btn.setAutoDefault(False)
        self.save_btn = _button("Save audit", self._submit, primary=True)
        self.save_btn.setDefault(True)
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.save_btn)
        outer.addSpacing(8)
        outer.addLayout(btns)

        self.shelf_spin.valueChanged.connect(lambda _v: self._update_result())
        self.back_spin.valueChanged.connect(lambda _v: self._update_result())
        self._update_result()
        self._baseline_counts = (int(self.shelf_spin.value()),
                                 int(self.back_spin.value()))
        QTimer.singleShot(20, self.shelf_spin.setFocus)

    def is_dirty(self) -> bool:
        return (int(self.shelf_spin.value()),
                int(self.back_spin.value())) != self._baseline_counts

    def _update_result(self) -> None:
        s, b = int(self.shelf_spin.value()), int(self.back_spin.value())
        self.result_label.setText(
            f"Barcode Inventory stock will update to match: Shelf {s} · "
            f"Backstock {b} · Total {s + b} units")

    def _submit(self):
        try:
            shelf = sd.parse_quantity(self.shelf_spin.value())
            back = sd.parse_quantity(self.back_spin.value())
        except ValueError as exc:
            self.err_label.setText(str(exc))
            return
        ok, payload = self.on_save(shelf, back)
        if not ok:
            self.err_label.setText(str(payload))
            return
        self.result = payload
        self.accept()


# ── Inventory check wizard (location → total → lots → confirm) ───────
class InventoryCheckDialog(_BaseDialog):
    """Physical inventory check wizard; confirms before replacing lots."""

    def __init__(self, parent, product: dict, on_complete,
                 stock: dict | None = None, prefill: dict | None = None):
        super().__init__(parent)
        self.product = product
        self.on_complete = on_complete
        self.stock = stock or {"total": 0, "shelf": 0, "backstock": 0}
        self.prefill = None
        if isinstance(prefill, dict):
            try:
                self.prefill = {
                    "shelf": max(0, int(prefill.get("shelf") or 0)),
                    "backstock": max(0, int(prefill.get("backstock") or 0)),
                    "total": max(0, int(prefill.get("total") or 0)),
                }
            except (TypeError, ValueError):
                self.prefill = None
        self.location = ""
        self.total = 0
        self.lots: list[dict] = []
        self.assigned = 0
        self.step = "location"

        title = product.get("title") or "(no title)"
        self.setWindowTitle(f"Inventory check — {title[:60]}")
        self.setMinimumSize(620, 560)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(6)
        outer.addWidget(_label("Inventory check", "dialogTitle"))
        outer.addWidget(_label(_product_bits(product, title), "muted", wrap=True))
        outer.addWidget(_label(f"UPC/EAN  {product.get('upc', '')}", "mono"))
        st = self.stock
        outer.addWidget(_label(
            f"Stock on record: {st.get('total', 0)} units (Shelf {st.get('shelf', 0)} · "
            f"Backstock {st.get('backstock', 0)})", "muted", wrap=True))
        if self.prefill:
            prefill_text = (
                f"Barcode Inventory audit override set stock to Shelf {self.prefill.get('shelf', 0)} · "
                f"Backstock {self.prefill.get('backstock', 0)} · Total {self.prefill.get('total', 0)} units. "
                "Verify expiration dates for this total (the chosen location's total is prefilled).")
            outer.addWidget(_label(prefill_text, "prefillNote", wrap=True))
        outer.addSpacing(4)
        outer.addWidget(_hline())
        outer.addSpacing(6)

        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)

        # Page 1 — location
        self.loc_page = QWidget()
        lp = QVBoxLayout(self.loc_page)
        lp.setContentsMargins(0, 4, 0, 4)
        lp.setSpacing(8)
        lp.addWidget(_label("Is this shelf stock or backstock?", "bigPrompt"))
        loc_row = QHBoxLayout()
        btn_shelf = _button("Shelf stock", lambda: self._choose_location("shelf"), primary=True)
        btn_shelf.setAutoDefault(False)
        btn_shelf.setDefault(False)
        btn_back = _button("Backstock", lambda: self._choose_location("backstock"), primary=True)
        btn_back.setAutoDefault(False)
        loc_row.addWidget(btn_shelf)
        loc_row.addWidget(btn_back)
        loc_row.addStretch(1)
        lp.addLayout(loc_row)
        lp.addWidget(_label("Shelf = out on the sales floor · Backstock = storage/back room.", "muted", wrap=True))
        lp.addStretch(1)
        self.stack.addWidget(self.loc_page)

        # Page 2 — total units counted
        self.total_page = QWidget()
        tp = QVBoxLayout(self.total_page)
        tp.setContentsMargins(0, 4, 0, 4)
        tp.setSpacing(8)
        self.total_heading = _label("How many total units did you count?", "bigPrompt")
        tp.addWidget(self.total_heading)
        total_row = QHBoxLayout()
        self.total_edit = QLineEdit()
        self.total_edit.setFixedWidth(120)
        total_row.addWidget(self.total_edit)
        total_row.addWidget(_label("total units", "muted"))
        total_row.addStretch(1)
        tp.addLayout(total_row)
        tp.addWidget(_label(
            "Enter the full physical count for this location (0 clears the location's stored lots).",
            "muted", wrap=True))
        total_btns = QHBoxLayout()
        total_btns.addWidget(_button("Continue", lambda: self._submit_total(), primary=True))
        total_btns.addWidget(_button("Back", self._back_to_location))
        total_btns.addStretch(1)
        tp.addLayout(total_btns)
        tp.addStretch(1)
        self.stack.addWidget(self.total_page)

        # Page 3 — expiration date + unit lots
        self.lots_page = QWidget()
        sp = QVBoxLayout(self.lots_page)
        sp.setContentsMargins(0, 4, 0, 4)
        sp.setSpacing(8)
        self.lots_heading = _label("Expiration date + unit count", "bigPrompt")
        sp.addWidget(self.lots_heading)
        self.progress_label = _label("", "summary", wrap=True)
        sp.addWidget(self.progress_label)
        lot_form = QGridLayout()
        lot_form.setHorizontalSpacing(8)
        lot_form.setVerticalSpacing(6)
        self.date_edit = QLineEdit()
        self.date_edit.setFixedWidth(150)
        self.date_edit.setPlaceholderText("YYYY-MM-DD")
        self.lot_qty_edit = QLineEdit()
        self.lot_qty_edit.setFixedWidth(90)
        lot_form.addWidget(_label("Date"), 0, 0)
        lot_form.addWidget(self.date_edit, 0, 1)
        lot_form.addWidget(_label("YYYY-MM-DD", "muted"), 0, 2)
        lot_form.addWidget(_label("Units"), 0, 3)
        lot_form.addWidget(self.lot_qty_edit, 0, 4)
        lot_form.setColumnStretch(5, 1)
        sp.addLayout(lot_form)
        lot_btns = QHBoxLayout()
        lot_btns.addWidget(_button("Add lot", lambda: self._submit_lot(), primary=True))
        self.remove_btn = _button("Remove last", self._remove_last)
        lot_btns.addWidget(self.remove_btn)
        lot_btns.addStretch(1)
        sp.addLayout(lot_btns)
        self.lots_label = _box_label("No lots added yet.")
        sp.addWidget(self.lots_label)
        sp.addStretch(1)
        self.stack.addWidget(self.lots_page)

        # Page 4 — final confirmation
        self.confirm_page = QWidget()
        cp = QVBoxLayout(self.confirm_page)
        cp.setContentsMargins(0, 4, 0, 4)
        cp.setSpacing(8)
        cp.addWidget(_label("Confirm this is all the stock", "bigPrompt"))
        cp.addWidget(_label(
            "Review the counted lots and the Barcode Inventory stock that will be updated to match.",
            "muted", wrap=True))
        self.confirm_summary = _box_label("")
        cp.addWidget(self.confirm_summary)
        confirm_btns = QHBoxLayout()
        self.confirm_btn = _button("Confirm — this is all the stock", lambda: self._finish(), primary=True)
        confirm_btns.addWidget(self.confirm_btn)
        confirm_btns.addWidget(_button("Back", self._back_from_confirm))
        confirm_btns.addStretch(1)
        cp.addLayout(confirm_btns)
        cp.addStretch(1)
        self.stack.addWidget(self.confirm_page)

        self.err_label = _label("", "error", wrap=True)
        outer.addWidget(self.err_label)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.cancel_btn = _button("Cancel check", self.reject)
        bottom.addWidget(self.cancel_btn)
        outer.addLayout(bottom)

        self.total_edit.returnPressed.connect(self._submit_total)
        self.date_edit.returnPressed.connect(self._on_return)
        self.lot_qty_edit.returnPressed.connect(self._on_return)
        self._show_step("location")

    # ---- state helpers ----
    def _planned_stock(self) -> dict:
        old = self.stock or {"total": 0, "shelf": 0, "backstock": 0}
        counted = int(self.assigned or 0)
        shelf = counted if self.location == "shelf" else int(old.get("shelf") or 0)
        back = counted if self.location == "backstock" else int(old.get("backstock") or 0)
        return {"shelf": shelf, "backstock": back, "total": shelf + back}

    def _confirm_summary_text(self) -> str:
        loc = "Shelf stock" if self.location == "shelf" else "Backstock"
        old = self.stock or {"total": 0, "shelf": 0, "backstock": 0}
        nxt = self._planned_stock()
        if self.lots:
            lot_lines = "\n".join(
                f"{i + 1}. {lot['expiration_date']} — {lot['quantity']} units"
                for i, lot in enumerate(self.lots))
            lots_block = "Lots:\n" + lot_lines
        else:
            lots_block = "No lots — 0 units counted for this location (clears its stored lots)."
        title = self.product.get("title") or self.product.get("upc") or "(no title)"
        return (
            f"Product: {title}\n"
            f"UPC/EAN: {self.product.get('upc', '')}\n"
            f"Location: {loc}\n"
            f"Counted: {self.assigned} unit(s) across {len(self.lots)} lot(s)\n"
            f"{lots_block}\n"
            f"Stock on record: {old.get('total', 0)} units "
            f"(Shelf {old.get('shelf', 0)} · Backstock {old.get('backstock', 0)})\n"
            f"Barcode Inventory stock will update to match: "
            f"Shelf {nxt['shelf']} · Backstock {nxt['backstock']} · Total {nxt['total']} units"
        )

    # ---- step navigation ----
    def _show_step(self, step: str) -> None:
        self.step = step
        if step == "location":
            self.stack.setCurrentWidget(self.loc_page)
        elif step == "total":
            self.total_heading.setText(
                f"How many total units did you count? ({self.location.capitalize()})")
            self.stack.setCurrentWidget(self.total_page)
            QTimer.singleShot(20, self.total_edit.setFocus)
        elif step == "confirm":
            self.confirm_summary.setText(self._confirm_summary_text())
            self.stack.setCurrentWidget(self.confirm_page)
            QTimer.singleShot(20, self.confirm_btn.setFocus)
        else:
            self.lots_heading.setText(
                f"Expiration date + unit count ({self.location.capitalize()})")
            self.stack.setCurrentWidget(self.lots_page)
            QTimer.singleShot(20, self.date_edit.setFocus)

    def _choose_location(self, location: str) -> None:
        self.location = location
        self.err_label.setText("")
        if self.prefill:
            self.total_edit.setText(str(self.prefill.get(location, 0)))
        else:
            self.total_edit.setText("")
        self._show_step("total")

    def _back_to_location(self) -> None:
        self.err_label.setText("")
        self._show_step("location")

    def _back_from_confirm(self) -> None:
        self.err_label.setText("")
        self._show_step("lots" if self.total > 0 else "total")

    # ---- step submissions ----
    def _submit_total(self, event=None):
        raw = (self.total_edit.text() or "").strip()
        if not raw.isdigit():
            self.err_label.setText("Total units must be a whole number (0 or more).")
            return
        self.err_label.setText("")
        self.total = int(raw)
        self.lots = []
        self.assigned = 0
        if self.total == 0:
            self._show_step("confirm")
            return
        self.lot_qty_edit.setText("")
        self.date_edit.setText("")
        self._update_lots()
        self._show_step("lots")

    def _submit_lot(self, event=None):
        if self.step != "lots":
            return self._on_return(event)
        try:
            date_iso = sd.parse_date_input(self.date_edit.text())
        except ValueError as exc:
            self.err_label.setText(str(exc))
            return
        qty_raw = (self.lot_qty_edit.text() or "").strip()
        if not qty_raw.isdigit():
            self.err_label.setText("Unit count must be a whole number (1 or more).")
            return
        qty = int(qty_raw)
        if qty <= 0:
            self.err_label.setText("Unit count must be at least 1.")
            return
        remaining = self.total - self.assigned
        if qty > remaining:
            self.err_label.setText(f"Only {remaining} unit(s) remain to assign to dates.")
            return
        self.lots.append({"expiration_date": date_iso, "quantity": qty})
        self.assigned += qty
        self.err_label.setText("")
        if self.assigned >= self.total:
            self.date_edit.setText("")
            self.lot_qty_edit.setText("")
            self._update_lots()
            self._show_step("confirm")
            return
        self.date_edit.setText("")
        self.lot_qty_edit.setText("")
        self._update_lots()
        QTimer.singleShot(10, self.date_edit.setFocus)

    def _remove_last(self) -> None:
        if not self.lots:
            return
        popped = self.lots.pop()
        self.assigned = max(0, self.assigned - int(popped.get("quantity") or 0))
        self.err_label.setText("")
        self._update_lots()

    def _update_lots(self) -> None:
        remaining = max(0, self.total - self.assigned)
        self.progress_label.setText(
            f"{self.assigned} of {self.total} units assigned · {remaining} remaining — "
            f"add a date and unit count" if remaining else
            f"{self.assigned} of {self.total} units assigned")
        if self.lots:
            lines = [f"{i + 1}. {lot['expiration_date']} — {lot['quantity']} units"
                     for i, lot in enumerate(self.lots)]
            self.lots_label.setText("Lots added:\n" + "\n".join(lines))
        else:
            self.lots_label.setText("No lots added yet.")
        self.remove_btn.setEnabled(bool(self.lots))

    def _finish(self, event=None):
        ok, payload = self.on_complete(self.location, list(self.lots))
        if not ok:
            self.err_label.setText(str(payload))
            return
        self.result = payload
        self.accept()

    def _on_return(self, event=None):
        if self.step == "total":
            self._submit_total(event)
        elif self.step == "lots":
            self._submit_lot(event)
        elif self.step == "confirm":
            self._finish()
        return None

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.step in ("total", "lots", "confirm"):
                self._on_return()
            # On the location step Enter does nothing (matches Tk); consume it
            # so QDialog never activates the first auto-default button.
            return
        super().keyPressEvent(event)


# ── Entry details dialog (lots + shared note + per-lot actions) ──────
class EntryDetailsDialog(_BaseDialog):
    """Details for one merged product/expiration listing row."""

    LOT_COLS = [("Location", 104), ("Entry #", 72), ("Qty", 62), ("Thrown", 78),
                ("Remaining", 102), ("Mode", 96), ("Logged", 132)]

    def __init__(self, parent, group: dict, product: dict | None = None,
                 on_save_note=None, can_write: bool = True, can_delete: bool = True):
        super().__init__(parent)
        self.group = group
        self.product = product or {
            "upc": group.get("upc") or "",
            "title": group.get("title") or "",
            "brand": group.get("brand") or "",
            "category": group.get("category") or "",
            "size": group.get("size") or "",
            "source": group.get("source_db") or "",
        }
        self.on_save_note = on_save_note
        self.can_write = bool(can_write)
        self.can_delete = bool(can_delete)
        self.action: tuple[str, int] | None = None
        self.note_dirty = False

        title = self.product.get("title") or group.get("title") or "(unknown product)"
        self.setWindowTitle(f"Entry details — {title[:60]}")
        self.resize(740, 600)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(6)
        outer.addWidget(_label("Entry details", "dialogTitle"))
        outer.addWidget(_label(_product_bits(self.product, title), "muted", wrap=True))
        outer.addWidget(_label(
            f"UPC/EAN  {group.get('upc', '')}  ·  Expires {group.get('expiration_date', '')}  ·  "
            f"{group.get('status', '')}", "mono", wrap=True))
        shelf_rem = int(group.get("shelf_remaining") or 0)
        back_rem = int(group.get("backstock_remaining") or 0)
        total_rem = int(group.get("remaining_quantity") or 0)
        thrown = int(group.get("thrown_away") or 0)
        summary = f"Total remaining: {total_rem} unit(s)  ·  Shelf {shelf_rem}  ·  Backstock {back_rem}"
        if thrown:
            summary += f"  ·  {thrown} thrown away"
        outer.addWidget(_label(summary, "summary", wrap=True))
        outer.addSpacing(4)
        outer.addWidget(_hline())
        outer.addSpacing(6)

        outer.addWidget(_label("Shelf / backstock lots", "sectionTitle"))
        self.lots_table = QTableWidget(0, len(self.LOT_COLS))
        self.lots_table.setHorizontalHeaderLabels([c[0] for c in self.LOT_COLS])
        self.lots_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.lots_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lots_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.lots_table.verticalHeader().setVisible(False)
        header = self.lots_table.horizontalHeader()
        header.setHighlightSections(False)
        for i, (_name, width) in enumerate(self.LOT_COLS):
            self.lots_table.setColumnWidth(i, width)
            header.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(len(self.LOT_COLS) - 1, QHeaderView.ResizeMode.Stretch)

        lots = group.get("lots") or []
        self.lots_table.setRowCount(len(lots))
        for r, row in enumerate(lots):
            qty = int(row.get("quantity") or 0)
            thrown_row = int(row.get("thrown_away") or 0)
            remaining = max(0, int(row.get("remaining_quantity", qty - thrown_row) or 0))
            values = [
                str(row.get("location") or "backstock").capitalize(),
                f"#{row.get('id')}",
                str(qty),
                str(thrown_row),
                str(remaining),
                str(row.get("entry_mode") or "delivery"),
                format_logged(row.get("recorded_at") or ""),
            ]
            for c, value in enumerate(values):
                item = QTableWidgetItem(value)
                if c == 0:
                    item.setData(Qt.ItemDataRole.UserRole, int(row.get("id") or 0))
                if c in (2, 3, 4):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.lots_table.setItem(r, c, item)
        if lots:
            self.lots_table.selectRow(0)
        self.lots_table.itemSelectionChanged.connect(self._update_lot_buttons)
        outer.addWidget(self.lots_table)

        lot_btns = QHBoxLayout()
        self.edit_lot_btn = _button("Edit selected lot…", lambda: self._choose_lot_action("edit"))
        self.throw_lot_btn = _button("Throw away selected lot…", lambda: self._choose_lot_action("throw"))
        self.delete_lot_btn = _button("Delete selected lot", lambda: self._choose_lot_action("delete"), danger=True)
        lot_btns.addWidget(self.edit_lot_btn)
        lot_btns.addWidget(self.throw_lot_btn)
        lot_btns.addWidget(self.delete_lot_btn)
        lot_btns.addStretch(1)
        outer.addLayout(lot_btns)
        outer.addSpacing(4)
        outer.addWidget(_hline())
        outer.addSpacing(6)

        outer.addWidget(_label("Note for workers / managers (action needed)", "sectionTitle"))
        self.note_edit = QPlainTextEdit()
        self.note_edit.setObjectName("noteBox")
        self.note_edit.setFixedHeight(92)
        self.note_edit.setPlainText(group.get("note") or "")
        editable = bool(self.can_write and on_save_note)
        self.note_edit.setReadOnly(not editable)
        outer.addWidget(self.note_edit)

        note_row = QHBoxLayout()
        self.note_status = _label("", "muted")
        note_row.addWidget(self.note_status)
        note_row.addStretch(1)
        self.save_note_btn = _button("Save note", self._save_note, primary=True)
        self.save_note_btn.setEnabled(editable)
        note_row.addWidget(self.save_note_btn)
        outer.addLayout(note_row)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        bottom.addWidget(_button("Close", self.reject))
        outer.addSpacing(8)
        outer.addLayout(bottom)

        self._update_lot_buttons()
        QTimer.singleShot(20, (self.note_edit if editable else self.lots_table).setFocus)

    def _selected_lot_id(self) -> int | None:
        r = self.lots_table.currentRow()
        if r < 0:
            selected = self.lots_table.selectionModel().selectedRows()
            if not selected:
                return None
            r = selected[0].row()
        item = self.lots_table.item(r, 0)
        if item is None:
            return None
        try:
            return int(item.data(Qt.ItemDataRole.UserRole) or 0) or None
        except (TypeError, ValueError):
            return None

    def _update_lot_buttons(self) -> None:
        has_lot = self._selected_lot_id() is not None
        self.edit_lot_btn.setEnabled(has_lot and self.can_write)
        self.throw_lot_btn.setEnabled(has_lot and self.can_write)
        self.delete_lot_btn.setEnabled(has_lot and self.can_delete)

    def _choose_lot_action(self, action: str) -> None:
        lot_id = self._selected_lot_id()
        if lot_id is None:
            return
        self.action = (action, lot_id)
        self.accept()

    def _save_note(self) -> None:
        if not self.on_save_note:
            return
        raw = self.note_edit.toPlainText()
        try:
            clean = sd.normalize_note(raw)
        except ValueError as exc:
            self.note_status.setText(str(exc))
            self.note_status.setStyleSheet(f"color: {PAL['red']};")
            return
        ok, payload = self.on_save_note(clean)
        if not ok:
            self.note_status.setText(str(payload))
            self.note_status.setStyleSheet(f"color: {PAL['red']};")
            return
        self.note_dirty = True
        self.group["note"] = payload if isinstance(payload, str) else clean
        self.note_status.setText("Note saved ✓")
        self.note_status.setStyleSheet(f"color: {PAL['green']};")
        self.result = {"note": self.group["note"]}


# ── Undo history dialog ──────────────────────────────────────────────
class UndoHistoryDialog(_BaseDialog):
    """List the last 10 edits by this desktop user; undo selected ones."""

    def __init__(self, parent, store, on_undone=None):
        super().__init__(parent)
        self.store = store
        self.on_undone = on_undone
        self.last_message = ""
        self.setWindowTitle("Undo recent changes")
        self.resize(860, 400)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(8)
        outer.addWidget(_label("Undo a recent spoilage change", "dialogTitle"))
        actor = store.history_actor()
        outer.addWidget(_label(
            f"Showing the last 10 edits by {actor} in this store. "
            "Select one or more changes (Ctrl/Shift-click) to undo.", "muted", wrap=True))

        self.tree = QTableWidget(0, 2)
        self.tree.setHorizontalHeaderLabels(["When", "Change"])
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.verticalHeader().setVisible(False)
        header = self.tree.horizontalHeader()
        header.setHighlightSections(False)
        self.tree.setColumnWidth(0, 170)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        outer.addWidget(self.tree, 1)

        self.status_label = _label("", "muted", wrap=True)
        outer.addWidget(self.status_label)

        buttons = QHBoxLayout()
        self.undo_btn = _button("Undo selected change(s)", self._undo_selected, primary=True)
        self.undo_btn.setEnabled(False)
        buttons.addWidget(self.undo_btn)
        buttons.addStretch(1)
        buttons.addWidget(_button("Close", self.reject))
        outer.addLayout(buttons)

        self.tree.itemSelectionChanged.connect(self._on_select)
        self.refresh()
        QTimer.singleShot(30, self.tree.setFocus)

    def refresh(self) -> None:
        self.tree.setRowCount(0)
        entries = self.store.recent_edits(limit=10)
        if not entries:
            self.status_label.setText(
                f"No recent edits by {self.store.history_actor()} in this store.")
            self.status_label.setStyleSheet(f"color: {PAL['secondary']};")
            self.undo_btn.setEnabled(False)
            return
        self.tree.setRowCount(len(entries))
        for r, entry in enumerate(entries):
            when = str(entry.get("created_at") or "").replace("T", " ")[:19]
            summary = entry.get("summary") or entry.get("action") or ""
            item_when = QTableWidgetItem(when)
            item_when.setData(Qt.ItemDataRole.UserRole, int(entry["id"]))
            self.tree.setItem(r, 0, item_when)
            self.tree.setItem(r, 1, QTableWidgetItem(summary))
        self.status_label.setText(
            f"{len(entries)} recent edit(s). Select one or more (Ctrl/Shift-click) "
            "and press Undo selected change(s).")
        self.status_label.setStyleSheet(f"color: {PAL['secondary']};")
        self.undo_btn.setEnabled(False)

    def _selected_ids(self) -> list[int]:
        rows = sorted({idx.row() for idx in self.tree.selectionModel().selectedRows()})
        ids = []
        for r in rows:
            item = self.tree.item(r, 0)
            if item is not None:
                ids.append(int(item.data(Qt.ItemDataRole.UserRole) or 0))
        return ids

    def _on_select(self) -> None:
        self.undo_btn.setEnabled(bool(self._selected_ids()))

    def _undo_selected(self) -> None:
        ids = self._selected_ids()
        if not ids:
            return
        self.undo_btn.setEnabled(False)
        ok, message = self.store.undo_history_entries(ids)
        self.last_message = message
        self.status_label.setText(message)
        self.status_label.setStyleSheet(
            f"color: {PAL['green'] if ok else PAL['red']};")
        if self.on_undone is not None:
            try:
                self.on_undone(ok, message)
            except Exception:
                pass
        self.refresh()
        self.status_label.setText(message)
        self.status_label.setStyleSheet(
            f"color: {PAL['green'] if ok else PAL['red']};")


# ── Trash can dialog ─────────────────────────────────────────────────
class TrashDialog(_BaseDialog):
    """Deleted entries kept for 14 days; restore selected snapshots."""

    def __init__(self, parent, store, catalog=None, on_restored=None,
                 can_restore: bool = True):
        super().__init__(parent)
        self.store = store
        self.catalog = catalog
        self.on_restored = on_restored
        self.can_restore = bool(can_restore)
        self.last_message = ""
        self.entries: list[dict] = []
        self.setWindowTitle("Trash can")
        self.resize(960, 420)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(8)
        outer.addWidget(_label("Trash can", "dialogTitle"))
        outer.addWidget(_label(
            "Deleted entries stay in Trash for 14 days, then are deleted permanently. "
            "Select one or more deleted entries (Ctrl/Shift-click) to restore them "
            "to the inventory.", "muted", wrap=True))

        self.tree = QTableWidget(0, 7)
        self.tree.setHorizontalHeaderLabels(
            ["Deleted", "Kept for", "Product", "UPC", "Expires", "Units", "Source"])
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.verticalHeader().setVisible(False)
        header = self.tree.horizontalHeader()
        header.setHighlightSections(False)
        for col, width in ((0, 150), (1, 95), (2, 230), (3, 120), (4, 95), (5, 80)):
            self.tree.setColumnWidth(col, width)
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        outer.addWidget(self.tree, 1)

        self.status_label = _label("", "muted", wrap=True)
        outer.addWidget(self.status_label)

        buttons = QHBoxLayout()
        self.restore_btn = _button("Restore selected entry", self._restore_selected, primary=True)
        self.restore_btn.setEnabled(False)
        buttons.addWidget(self.restore_btn)
        buttons.addStretch(1)
        buttons.addWidget(_button("Close", self.reject))
        outer.addLayout(buttons)

        self.tree.itemSelectionChanged.connect(self._on_select)
        self.refresh()
        QTimer.singleShot(30, self.tree.setFocus)

    def refresh(self) -> None:
        self.tree.setRowCount(0)
        self.entries = sd.trash_entries(self.store, self.catalog)
        if not self.entries:
            self.status_label.setText(
                "Trash is empty. Deleted entries stay here for 14 days before they are permanently removed.")
            self.status_label.setStyleSheet(f"color: {PAL['secondary']};")
            self.restore_btn.setEnabled(False)
            return
        self.tree.setRowCount(len(self.entries))
        for r, entry in enumerate(self.entries):
            when = str(entry.get("deleted_at") or "").replace("T", " ")[:19]
            days = int(entry.get("days_left") or 0)
            kept = f"{days} day(s) left" if days else "<1 day left"
            remaining = int(entry.get("remaining_quantity") or 0)
            quantity = int(entry.get("quantity") or 0)
            thrown = int(entry.get("thrown_away") or 0)
            units = f"{remaining} left"
            if thrown > 0:
                units += f" (-{thrown})"
            elif quantity and remaining == quantity:
                units = f"{remaining} left"
            values = [when, kept, entry.get("title") or "(unknown product)",
                      str(entry.get("upc") or ""), str(entry.get("expiration_date") or ""),
                      units, str(entry.get("source_db") or "")]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, int(entry.get("trash_id") or 0))
                self.tree.setItem(r, col, item)
        if self.can_restore:
            self.status_label.setText(
                f"{len(self.entries)} deleted entr{'y' if len(self.entries) == 1 else 'ies'} in Trash. "
                "Select one or more and press Restore selected entry.")
        else:
            self.status_label.setText(
                f"{len(self.entries)} deleted entr{'y' if len(self.entries) == 1 else 'ies'} in Trash. "
                "Admin or manager permission is required to restore entries.")
        self.status_label.setStyleSheet(f"color: {PAL['secondary']};")
        self.restore_btn.setEnabled(False)

    def _selected_ids(self) -> list[int]:
        rows = sorted({idx.row() for idx in self.tree.selectionModel().selectedRows()})
        ids: list[int] = []
        for r in rows:
            item = self.tree.item(r, 0)
            if item is not None:
                tid = int(item.data(Qt.ItemDataRole.UserRole) or 0)
                if tid > 0:
                    ids.append(tid)
        return ids

    def _on_select(self) -> None:
        self.restore_btn.setEnabled(self.can_restore and bool(self._selected_ids()))

    def _restore_selected(self) -> None:
        if not self.can_restore:
            return
        ids = self._selected_ids()
        if not ids:
            return
        self.restore_btn.setEnabled(False)
        restored: list[dict] = []
        errors: list[str] = []
        for tid in ids:
            entry, message = self.store.restore_trash(tid)
            if entry is not None:
                restored.append(entry)
            elif message:
                errors.append(message)
        parts = []
        if restored:
            parts.append(f"Restored {len(restored)} entr{'y' if len(restored) == 1 else 'ies'} from Trash.")
        if errors:
            parts.extend(errors)
        message = " ".join(parts).strip() or "Nothing was restored."
        self.last_message = message
        if restored and self.on_restored is not None:
            try:
                self.on_restored(restored)
            except Exception:
                pass
        self.refresh()
        self.status_label.setText(message)
        self.status_label.setStyleSheet(
            f"color: {PAL['green'] if restored and not errors else PAL['red']};")


# ── Expiring report dialog ───────────────────────────────────────────
class ReportDialog(_BaseDialog):
    def __init__(self, parent, text: str, subtitle: str = ""):
        super().__init__(parent)
        self.text = text
        self.setWindowTitle("Expiring report")
        self.resize(760, 560)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)
        outer.addWidget(_label("Expiring report", "dialogTitle"))
        if subtitle:
            outer.addWidget(_label(subtitle, "muted", wrap=True))
        self.report = QPlainTextEdit()
        self.report.setObjectName("reportBox")
        self.report.setReadOnly(True)
        self.report.setPlainText(text)
        outer.addWidget(self.report, 1)
        row = QHBoxLayout()
        self.copy_status = _label("", "muted")
        row.addWidget(self.copy_status)
        row.addStretch(1)
        row.addWidget(_button("Copy", self._copy))
        row.addWidget(_button("Close", self.reject))
        outer.addLayout(row)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.text)
        self.copy_status.setText("Copied ✓")
        self.copy_status.setStyleSheet(f"color: {PAL['green']};")


# ── Report email recipients & schedule dialog ────────────────────────
class RecipientsDialog(_BaseDialog):
    """Edit the desktop SMTP report recipient list + schedule (local config)."""

    def __init__(self, parent, emails: list[str], on_save,
                 daily_time: str | None = None, frequency: str | None = None):
        super().__init__(parent)
        self.on_save = on_save
        daily_time = daily_time or sm.DEFAULT_DAILY_TIME
        frequency = frequency or sm.DEFAULT_FREQUENCY
        self.setWindowTitle("Report email recipients & schedule")
        self.setMinimumSize(640, 540)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(6)
        outer.addWidget(_label("Report email recipients & schedule", "dialogTitle"))
        outer.addWidget(_label(
            "Running list for the coming-week spoilage report (saved in the local "
            "mail config). Every address on this list receives both scheduled emails "
            "and manual Send email messages. One address per line or separated by "
            "commas. When cloud sync is connected, this schedule is saved to the "
            "cloud Worker so daily emails keep sending even when the desktop app "
            "is closed.", "muted", wrap=True))

        self.emails_edit = QPlainTextEdit()
        self.emails_edit.setObjectName("noteBox")
        self.emails_edit.setPlainText("\n".join(emails or []))
        outer.addWidget(self.emails_edit, 1)

        sched = QHBoxLayout()
        sched.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(4)
        left.addWidget(_label("Send time (24h, store time)", "summary"))
        self.time_edit = QLineEdit(daily_time)
        self.time_edit.setFixedWidth(110)
        self.time_edit.setFont(mono_font())
        left.addWidget(self.time_edit)
        right = QVBoxLayout()
        right.setSpacing(4)
        right.addWidget(_label("Frequency", "summary"))
        self.freq_combo = QComboBox()
        self.freq_combo.addItems([label for _key, label in sm.REPORT_FREQUENCY_OPTIONS])
        self.freq_combo.setCurrentText(sm.frequency_label(frequency))
        right.addWidget(self.freq_combo)
        sched.addLayout(left)
        sched.addLayout(right, 1)
        outer.addLayout(sched)

        self.err_label = _label("", "error", wrap=True)
        outer.addWidget(self.err_label)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.cancel_btn = _button("Cancel", self.reject)
        self.cancel_btn.setAutoDefault(False)
        self.save_btn = _button("Save recipients & schedule", self._submit, primary=True)
        self.save_btn.setDefault(True)
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.save_btn)
        outer.addSpacing(8)
        outer.addLayout(btns)
        QTimer.singleShot(20, self.emails_edit.setFocus)

    def _submit(self) -> None:
        raw = self.emails_edit.toPlainText().strip()
        try:
            hour, minute = sm.parse_daily_time(self.time_edit.text())
        except ValueError as exc:
            self.err_label.setText(str(exc))
            return
        labels = {label: key for key, label in sm.REPORT_FREQUENCY_OPTIONS}
        frequency = labels.get(self.freq_combo.currentText().strip(),
                               self.freq_combo.currentText().strip())
        try:
            frequency = sm.normalize_frequency(frequency)
        except ValueError as exc:
            self.err_label.setText(str(exc))
            return
        send_time = f"{hour:02d}:{minute:02d}"
        ok, payload = self.on_save(raw, send_time, frequency)
        if not ok:
            self.err_label.setText(str(payload))
            return
        self.result = payload
        self.accept()
