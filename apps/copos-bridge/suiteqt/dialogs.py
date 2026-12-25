"""Base dialog + small shared dialogs (prompt, read-only report) for SuiteQt."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from suiteqt.theme import PAL
from suiteqt.widgets import box_label, button, hline, label


class BaseDialog(QDialog):
    """Modal dialog with a ``result`` attribute (None until accepted).

    Subclasses can implement ``is_dirty() -> bool``; closing/cancelling with
    unsaved edits prompts to confirm discarding them.  Calling ``accept()``
    (a successful save) disables the guard for that dialog.
    """

    def __init__(self, parent: QWidget | None = None, title: str = ""):
        super().__init__(parent)
        self.result = None
        self._dirty_guard_enabled = True
        self.setModal(True)
        if title:
            self.setWindowTitle(title)

    def is_dirty(self) -> bool:
        return False

    def _confirm_discard_if_dirty(self) -> bool:
        if not self._dirty_guard_enabled:
            return True
        try:
            dirty = bool(self.is_dirty()) and self.isVisible()
        except (RuntimeError, AttributeError):
            return True
        if not dirty:
            return True
        answer = QMessageBox.question(
            self,
            "Discard unsaved changes?",
            "You have unsaved changes. Discard them?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def reject(self) -> None:  # noqa: D401 - Qt API
        if self._confirm_discard_if_dirty():
            super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self._confirm_discard_if_dirty():
            super().closeEvent(event)
        else:
            event.ignore()

    def accept(self) -> None:
        self._dirty_guard_enabled = False
        super().accept()


def button_row(*buttons, stretch: bool = True) -> QLayout:
    """Wrapping dialog action row (right-aligned when ``stretch=True``).

    Uses the shared FlowLayout so crowded action rows wrap onto a second line
    instead of squeezing/clipping button labels on narrower dialogs or larger
    system font scales.
    """
    from suiteqt.layouts import FlowLayout

    row = FlowLayout(spacing=6, align="right" if stretch else "left")
    for b in buttons:
        row.addWidget(b)
    return row


def form_grid() -> QGridLayout:
    grid = QGridLayout()
    grid.setHorizontalSpacing(12)
    grid.setVerticalSpacing(8)
    grid.setColumnStretch(1, 1)
    return grid


def add_form_row(grid: QGridLayout, row: int, label_text: str, widget: QWidget,
                 hint: str | None = None) -> None:
    grid.addWidget(label(label_text), row, 0)
    grid.addWidget(widget, row, 1)
    if hint:
        grid.addWidget(label(hint, "muted"), row, 2)


class PromptDialog(BaseDialog):
    """Single-line text prompt (used for new/rename labels, simple inputs)."""

    def __init__(self, parent=None, title: str = "", prompt: str = "",
                 initial: str = "", ok_text: str = "OK", validate=None):
        super().__init__(parent, title)
        self._validate = validate
        self.setMinimumWidth(420)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)
        if prompt:
            outer.addWidget(label(prompt, "bigPrompt", wrap=True))
        self.edit = QLineEdit(initial)
        outer.addWidget(self.edit)
        self.err_label = label("", "error", wrap=True)
        outer.addWidget(self.err_label)
        self.ok_btn = button(ok_text, self._submit, "primary")
        self.ok_btn.setDefault(True)
        cancel = button("Cancel", self.reject)
        cancel.setAutoDefault(False)
        outer.addLayout(button_row(cancel, self.ok_btn, stretch=True))
        self.edit.returnPressed.connect(self._submit)
        QTimer.singleShot(20, lambda: (self.edit.setFocus(), self.edit.selectAll()))

    def _submit(self) -> None:
        value = self.edit.text().strip()
        if self._validate is not None:
            try:
                value = self._validate(value)
            except ValueError as exc:
                self.err_label.setText(str(exc))
                return
        self.result = value
        self.accept()


class TextReportDialog(BaseDialog):
    """Read-only monospace report with Copy + Close."""

    def __init__(self, parent=None, title: str = "Report", text: str = "",
                 subtitle: str = "", width: int = 760, height: int = 560):
        super().__init__(parent, title)
        self.text = text
        self.resize(width, height)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)
        outer.addWidget(label(title, "dialogTitle"))
        if subtitle:
            outer.addWidget(label(subtitle, "muted", wrap=True))
        self.report = QPlainTextEdit()
        self.report.setObjectName("reportBox")
        self.report.setReadOnly(True)
        self.report.setPlainText(text)
        outer.addWidget(self.report, 1)
        self.copy_status = label("", "muted")
        row = QHBoxLayout()
        row.addWidget(self.copy_status)
        row.addStretch(1)
        self.copy_btn = button("Copy", self._copy)
        self.close_btn = button("Close", self.reject)
        row.addWidget(self.copy_btn)
        row.addWidget(self.close_btn)
        outer.addLayout(row)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.text)
        self.copy_status.setText("Copied ✓")
        self.copy_status.setStyleSheet(f"color: {PAL['green']};")


class DiagnosticsDialog(BaseDialog):
    """Read-only local health/diagnostics report with Refresh + Copy.

    ``builder`` is a callable returning the report text (or a plain string).
    Nothing is sent over the network; the report can be copied for support.
    """

    def __init__(self, parent=None, title: str = "Health & diagnostics",
                 builder=None, width: int = 760, height: int = 560):
        super().__init__(parent, title)
        self.builder = builder
        self.setMinimumWidth(620)
        self.resize(width, height)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(8)
        outer.addWidget(label(title, "dialogTitle"))
        outer.addWidget(label(
            "Local diagnostics — no telemetry is sent. Copy this report for "
            "support.", "muted", wrap=True))
        self.report = QPlainTextEdit()
        self.report.setObjectName("reportBox")
        self.report.setReadOnly(True)
        outer.addWidget(self.report, 1)
        self.status_label = label("", "muted")
        row = QHBoxLayout()
        row.addWidget(self.status_label)
        row.addStretch(1)
        self.refresh_btn = button("Refresh", self.refresh)
        self.copy_btn = button("Copy for support", self._copy)
        self.close_btn = button("Close", self.reject)
        row.addWidget(self.refresh_btn)
        row.addWidget(self.copy_btn)
        row.addWidget(self.close_btn)
        outer.addLayout(row)
        self.refresh()

    def refresh(self) -> str:
        try:
            text = self.builder() if callable(self.builder) else (self.builder or "")
        except Exception as exc:  # noqa: BLE001 - diagnostics must never crash
            text = f"Diagnostics error: {exc}"
        text = str(text)
        self.report.setPlainText(text)
        self.status_label.setText("Refreshed")
        return text

    def text(self) -> str:
        return self.report.toPlainText()

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.text())
        self.status_label.setText("Copied ✓")


__all__ = [
    "BaseDialog", "PromptDialog", "TextReportDialog", "DiagnosticsDialog",
    "button_row", "form_grid", "add_form_row", "label", "box_label", "hline",
    "button",
]
