"""Reusable widgets + small factory helpers for SuiteQt applications."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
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


def menu_button(text: str, tooltip: str | None = None, kind: str = "",
                parent=None) -> tuple[QPushButton, QMenu]:
    """Compact toolbar dropdown: returns (button, menu) with menu attached.

    The QSS paints one consistent dropdown arrow via ``::menu-indicator``;
    literal trailing arrows in ``text`` are stripped so Qt never renders a
    duplicate native indicator + text caret.
    """
    clean = " ".join(str(text or "").replace("▾", "").replace("▼", "").split())
    btn = QPushButton(clean, parent)
    btn.setProperty("hasMenu", True)
    if kind:
        btn.setObjectName(kind)
    if tooltip:
        btn.setToolTip(tooltip)
    menu = QMenu(btn)
    btn.setMenu(menu)
    return btn, menu


def add_menu_action(menu: QMenu, text: str, slot=None, *, checkable: bool = False,
                    enabled: bool = True, tooltip: str | None = None):
    """Add a QAction whose callback never receives Qt's checked bool.

    Slots with optional positional arguments break when connected directly to
    ``QAction.triggered`` (Qt passes ``checked=False``); wrapping in a lambda
    with a throwaway argument keeps the slot signature safe.
    """
    act = menu.addAction(text)
    if checkable:
        act.setCheckable(True)
    if slot is not None:
        act.triggered.connect(lambda _checked=False, _s=slot: _s())
    if tooltip:
        act.setToolTip(tooltip)
    act.setEnabled(bool(enabled))
    return act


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
    """Titled, timestamped, read-only activity log with Clear + collapse.

    ``toggle_btn`` collapses the log to its one-line header so the table above
    gets the freed vertical space; apps persist the state in ``WindowState``
    through ``collapsedChanged``.
    """

    collapsedChanged = Signal(bool)

    def __init__(self, title: str = "Activity Log", height: int = 120,
                 parent=None, collapsed: bool = False):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(label(title, "sectionTitle"))
        head.addStretch(1)
        self.toggle_btn = button(
            "Hide log", self.toggle, "link",
            tooltip="Collapse the activity log to free table space")
        self.toggle_btn.setAccessibleName("Collapse activity log")
        head.addWidget(self.toggle_btn)
        self.clear_btn = button("Clear", self.clear, "link")
        head.addWidget(self.clear_btn)
        layout.addLayout(head)
        self.edit = QPlainTextEdit()
        self.edit.setObjectName("logBox")
        self.edit.setReadOnly(True)
        self.edit.setFixedHeight(height)
        layout.addWidget(self.edit)
        self._collapsed = False
        self.set_collapsed(collapsed, emit=False)

    def log(self, message: str, timestamp: bool = True) -> None:
        if timestamp:
            message = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
        self.edit.appendPlainText(message)

    def clear(self) -> None:
        self.edit.clear()

    def text(self) -> str:
        return self.edit.toPlainText()

    def is_collapsed(self) -> bool:
        return self._collapsed

    def set_collapsed(self, collapsed: bool, emit: bool = True) -> None:
        collapsed = bool(collapsed)
        changed = collapsed != self._collapsed
        self._collapsed = collapsed
        self.edit.setVisible(not collapsed)
        self.clear_btn.setVisible(not collapsed)
        self.toggle_btn.setText("Show log" if collapsed else "Hide log")
        if collapsed:
            self.toggle_btn.setToolTip("Expand the activity log")
            self.toggle_btn.setAccessibleName("Expand activity log")
        else:
            self.toggle_btn.setToolTip("Collapse the activity log to free table space")
            self.toggle_btn.setAccessibleName("Collapse activity log")
        if changed and emit:
            self.collapsedChanged.emit(collapsed)

    def toggle(self) -> None:
        self.set_collapsed(not self._collapsed)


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
            painter.fillRect(option.rect, QColor(PAL["accent"]))
        pill = option.rect.adjusted(6, 5, -6, -5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(pill, 6, 6)
        painter.setPen(QColor(fg))
        font = theme.ui_font(0.85, weight=500)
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


class InlineEditDelegate(QStyledItemDelegate):
    """Edit one table cell in place and commit through a callback.

    ``on_commit(row, column, value)`` is invoked after the editor commits
    (scheduled with a 0 ms timer so the view can safely reset its model inside
    the handler).  Kinds: ``"number"`` (QDoubleSpinBox), ``"int"`` (QSpinBox),
    ``"combo"`` (QComboBox over ``items``) or ``"text"`` (QLineEdit).

    The model itself is never modified by the delegate; the owning window
    validates and writes through its service layer, then refreshes the list.
    """

    def __init__(self, on_commit=None, kind: str = "number",
                 minimum: float = 0.0, maximum: float = 10_000_000.0,
                 decimals: int = 2, prefix: str = "", items=None, parent=None):
        super().__init__(parent)
        self.on_commit = on_commit
        self.kind = kind
        self.minimum = float(minimum)
        self.maximum = float(maximum)
        self.decimals = int(decimals)
        self.prefix = prefix
        self.items = list(items or [])

    # -- editor lifecycle ----------------------------------------------
    def createEditor(self, parent, option, index):  # noqa: N802 - Qt API
        if self.kind == "int":
            editor = QSpinBox(parent)
            editor.setRange(int(self.minimum), int(self.maximum))
            editor.setSingleStep(1)
            return editor
        if self.kind in ("number", "float"):
            editor = QDoubleSpinBox(parent)
            editor.setRange(self.minimum, self.maximum)
            editor.setDecimals(self.decimals)
            if self.prefix:
                editor.setPrefix(self.prefix)
            return editor
        if self.kind == "combo":
            editor = QComboBox(parent)
            editor.addItems([str(item) for item in self.items])
            return editor
        editor = QLineEdit(parent)
        return editor

    def setEditorData(self, editor, index):  # noqa: N802 - Qt API
        raw = index.data(Qt.ItemDataRole.EditRole)
        if raw is None:
            raw = index.data(Qt.ItemDataRole.DisplayRole)
        text = "" if raw is None else str(raw)
        if self.kind == "int":
            value = _parse_int(text)
            editor.setValue(value if value is not None else int(self.minimum))
        elif self.kind in ("number", "float"):
            value = _parse_number(text)
            editor.setValue(value if value is not None else self.minimum)
            try:
                editor.setSpecialValueText("")
            except Exception:
                pass
        elif self.kind == "combo":
            idx = editor.findText(text.strip())
            if idx >= 0:
                editor.setCurrentIndex(idx)
            else:
                editor.setCurrentIndex(0)
        else:
            editor.setText(text)

    def setModelData(self, editor, model, index):  # noqa: N802 - Qt API
        value = self.editor_value(editor)
        row, col = int(index.row()), int(index.column())
        if self.on_commit is not None:
            # Defer so a model reset inside the handler never runs while Qt is
            # still closing the editor for this index.
            QTimer.singleShot(0, lambda: self._fire(row, col, value))

    def _fire(self, row: int, col: int, value) -> None:
        try:
            self.on_commit(row, col, value)
        except RuntimeError:
            pass

    def editor_value(self, editor):
        if self.kind == "int":
            return int(editor.value())
        if self.kind in ("number", "float"):
            return round(float(editor.value()), max(0, self.decimals))
        if self.kind == "combo":
            return editor.currentText().strip()
        return editor.text().strip()

    def updateEditorGeometry(self, editor, option, index):  # noqa: N802 - Qt API
        editor.setGeometry(option.rect)


def _parse_number(text: str):
    cleaned = str(text or "").strip().replace("$", "").replace(",", "")
    cleaned = cleaned.lstrip("£€¥").strip()
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_int(text: str):
    value = _parse_number(text)
    if value is None:
        return None
    try:
        return int(round(value))
    except (TypeError, ValueError):
        return None


__all__ = [
    "label", "button", "hline", "box_label", "mono_label", "table_card",
    "ActivityLog", "KpiCard", "StatusPillDelegate", "MONO_FONT",
    "menu_button", "add_menu_action", "InlineEditDelegate",
]
