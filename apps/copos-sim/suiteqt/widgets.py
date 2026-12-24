"""Reusable widgets + small factory helpers for SuiteQt applications."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from suiteqt import theme
from suiteqt.theme import BADGE_COLORS, PAL

MONO_FONT = theme.mono_font()


# ── tiny factories ────────────────────────────────────────────────────
def label(text: str = "", obj: str | None = None, wrap: bool = False) -> QLabel:
    lab = QLabel(text)
    if obj:
        lab.setObjectName(obj)
    if wrap:
        lab.setWordWrap(True)
    return lab


def button(text: str, slot=None, kind: str = "", tooltip: str | None = None) -> QPushButton:
    """kind: "" (default), "primary", "danger", "link"."""
    btn = QPushButton(text)
    if kind:
        btn.setObjectName(kind)
    if slot is not None:
        btn.clicked.connect(slot)
    if tooltip:
        btn.setToolTip(tooltip)
    return btn


def hline() -> QFrame:
    line = QFrame()
    line.setObjectName("hline")
    line.setFrameShape(QFrame.Shape.NoFrame)
    return line


def box_label(text: str = "", obj: str = "prefillNote") -> QLabel:
    """Monospace plain-text block on the light inset background."""
    lab = QLabel(text)
    lab.setObjectName(obj)
    lab.setFont(theme.mono_font())
    lab.setWordWrap(True)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    return lab


def mono_label(text: str = "", obj: str = "mono", wrap: bool = False) -> QLabel:
    lab = label(text, obj, wrap=wrap)
    lab.setFont(theme.mono_font())
    return lab


def table_card(content: QWidget) -> QFrame:
    """QFrame#tableCard wrapper around a QTableView/QTableWidget."""
    card = QFrame()
    card.setObjectName("tableCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(1, 1, 1, 1)
    layout.setSpacing(0)
    layout.addWidget(content)
    return card


# ── activity log panel ───────────────────────────────────────────────
class ActivityLog(QWidget):
    """Titled, timestamped, read-only activity log with a Clear link."""

    def __init__(self, title: str = "Activity Log", height: int = 120, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        head = QHBoxLayout()
        head.addWidget(label(title, "sectionTitle"))
        head.addStretch(1)
        self.clear_btn = button("Clear", self.clear, "link")
        head.addWidget(self.clear_btn)
        layout.addLayout(head)
        self.edit = QPlainTextEdit()
        self.edit.setObjectName("logBox")
        self.edit.setReadOnly(True)
        self.edit.setFixedHeight(height)
        layout.addWidget(self.edit)

    def log(self, message: str, timestamp: bool = True) -> None:
        if timestamp:
            message = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
        self.edit.appendPlainText(message)

    def clear(self) -> None:
        self.edit.clear()

    def text(self) -> str:
        return self.edit.toPlainText()


# ── KPI card ─────────────────────────────────────────────────────────
class KpiCard(QFrame):
    def __init__(self, caption: str, value: str = "—", parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(2)
        layout.addWidget(label(caption, "kpiCaption"))
        self.value_label = label(value, "kpiValue")
        layout.addWidget(self.value_label)

    def set_value(self, value: str) -> None:
        self.value_label.setText(value)


# ── status pill delegate ─────────────────────────────────────────────
class StatusPillDelegate(QAbstractItemDelegate):
    """Rounded colored status pill for a single column.

    ``colors`` maps a display string to ``(foreground, background)`` hex pairs
    (defaults to :data:`suiteqt.theme.BADGE_COLORS`).  Unknown values fall back
    to ``(muted fg, surface2 bg)`` and plain text still renders readably.
    """

    def __init__(self, colors: dict[str, tuple[str, str]] | None = None,
                 width_hint: int = 92, parent=None, status_key=None):
        super().__init__(parent)
        self.colors = colors or BADGE_COLORS
        self.width_hint = width_hint
        # Optional callback: index -> semantic key (e.g. row's expiry level).
        self.status_key = status_key

    def _pair(self, status: str) -> tuple[str, str]:
        key = str(status or "").strip().lower()
        if key in self.colors:
            return self.colors[key]
        for token, pair in self.colors.items():
            if token in key:
                return pair
        return PAL["secondary"], PAL["sidebar"]

    def paint(self, painter, option, index):
        status = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        try:
            key = str(self.status_key(index) or status) if self.status_key else status
        except Exception:  # noqa: BLE001 - cosmetic delegate fallback
            key = status
        fg, bg = self._pair(key)
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect, QColor("#007AFF"))
        pill = option.rect.adjusted(6, 5, -6, -5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(pill, 9, 9)
        painter.setPen(QColor(fg))
        font = theme.ui_font(0.85, bold=True)
        painter.setFont(font)
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(font)
        text = fm.elidedText(status, Qt.TextElideMode.ElideRight,
                             max(8, pill.width() - 8))
        painter.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), text)
        painter.restore()

    def sizeHint(self, option, index):
        from PySide6.QtCore import QSize

        return QSize(self.width_hint, 30)


__all__ = [
    "label", "button", "hline", "box_label", "mono_label", "table_card",
    "ActivityLog", "KpiCard", "StatusPillDelegate", "MONO_FONT",
]
