"""Base dialog + small shared dialogs (prompt, read-only report) for SuiteQt."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from suiteqt.widgets import box_label, button, hline, label


class BaseDialog(QDialog):
    """Modal dialog with a ``result`` attribute (None until accepted)."""

    def __init__(self, parent: QWidget | None = None, title: str = ""):
        super().__init__(parent)
        self.result = None
        self.setModal(True)
        if title:
            self.setWindowTitle(title)


def button_row(*buttons, stretch: bool = True) -> QHBoxLayout:
    row = QHBoxLayout()
    if stretch:
        row.addStretch(1)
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
        self.copy_status.setStyleSheet("color: #34C759;")


__all__ = [
    "BaseDialog", "PromptDialog", "TextReportDialog", "button_row", "form_grid",
    "add_form_row", "label", "box_label", "hline", "button",
]
