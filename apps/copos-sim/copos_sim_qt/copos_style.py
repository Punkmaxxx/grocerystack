"""CoPOS terminal look: deep-blue palette, QSS and tiny widget factories.

Mirrors the palette in ``copos-sim/sim_app.py`` (deep royal-blue background,
white monospaced text, cyan active input fields, light ``You Can:`` bar with
gray buttons and red selected buttons).  The shared SuiteQt light theme is not
used here because the CoPOS simulator needs its own terminal look.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
)

# Authentic CoPOS terminal palette (same values as the Tk simulator)
BG = "#0000A8"
FG = "#FFFFFF"
FG_DIM = "#B4CCFF"
MUTED = "#8FB4FF"
INPUT_BG = "#00AAAA"
INPUT_FG = "#000000"
BAR_BG = "#C0C0C0"
BAR_FG = "#000000"
SELECT_BG = "#AA0000"
SELECT_FG = "#FFFFFF"
WARN = "#FFFF66"
RED = "#FF5555"
GREEN = "#66FF99"

PAL = {
    "bg": BG, "fg": FG, "fg_dim": FG_DIM, "muted": MUTED,
    "input_bg": INPUT_BG, "input_fg": INPUT_FG,
    "bar_bg": BAR_BG, "bar_fg": BAR_FG,
    "select_bg": SELECT_BG, "select_fg": SELECT_FG,
    "warn": WARN, "red": RED, "green": GREEN,
}

MONO_FAMILY = "DejaVu Sans Mono"

QSS = f"""
QMainWindow, QDialog {{ background: {BG}; }}
QWidget#coposRoot, QWidget#coposContent {{ background: {BG}; }}
QFrame#choiceBar {{ background: {BAR_BG}; }}
QLabel {{ color: {FG}; background: transparent; }}
QLabel#headerCenter {{ font-weight: bold; }}
QLabel#dim {{ color: {FG_DIM}; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#status {{ color: {FG}; }}
QLabel#choiceBarLabel {{ color: {BAR_FG}; font-weight: bold; }}
QLineEdit {{
    background: {INPUT_BG}; color: {INPUT_FG}; border: 1px solid {FG};
    padding: 2px 5px; selection-background-color: {SELECT_BG};
    selection-color: {SELECT_FG};
}}
QLineEdit:focus {{ border: 2px solid {WARN}; padding: 1px 4px; }}
QLineEdit:disabled {{ background: #6FA8A8; color: #204040; }}
QPushButton {{
    background: {BAR_BG}; color: {BAR_FG}; border: 0; border-radius: 0;
    padding: 4px 9px; font-weight: bold;
}}
QPushButton:hover {{ background: #D8D8D8; }}
QPushButton:pressed {{ background: {SELECT_BG}; color: {SELECT_FG}; }}
QPushButton#barButton {{ background: {BAR_BG}; color: {BAR_FG}; }}
QPushButton#barButton:hover {{ background: #D8D8D8; }}
QPushButton#barButtonSelected {{ background: {SELECT_BG}; color: {SELECT_FG}; }}
QPushButton#barButton:disabled, QPushButton#barButtonSelected:disabled {{
    background: #8A8A8A; color: #4A4A4A;
}}
QPushButton#menuItem {{
    background: transparent; color: {FG}; border: 0;
    text-align: left; padding: 3px 18px; font-weight: bold;
}}
QPushButton#menuItem:hover {{ background: #0000C8; color: {FG}; }}
QPushButton:disabled {{ background: #8A8A8A; color: #4A4A4A; }}
QTableView {{
    background: {BG}; alternate-background-color: #0000A0; color: {FG};
    gridline-color: {BG}; border: 0; outline: 0;
    selection-background-color: {INPUT_BG}; selection-color: {INPUT_FG};
}}
QTableView::item {{ padding: 1px 4px; }}
QHeaderView {{ background: {BG}; }}
QHeaderView::section {{
    background: {BAR_BG}; color: {BAR_FG}; border: 1px solid {BG};
    padding: 3px 6px; font-weight: bold;
}}
QTableCornerButton::section {{ background: {BAR_BG}; border: 0; }}
QListWidget {{
    background: {BG}; color: {FG}; border: 0;
    selection-background-color: {INPUT_BG}; selection-color: {INPUT_FG};
}}
QPlainTextEdit, QTextEdit {{
    background: {BG}; color: {FG}; border: 0;
    selection-background-color: {INPUT_BG}; selection-color: {INPUT_FG};
}}
QScrollBar:vertical {{ background: {BG}; width: 12px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {BAR_BG}; min-height: 20px; }}
QScrollBar:horizontal {{ background: {BG}; height: 12px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {BAR_BG}; min-width: 20px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QCheckBox {{ color: {FG}; spacing: 6px; }}
QMessageBox, QFileDialog, QInputDialog {{ background: {BG}; }}
QMessageBox QLabel, QFileDialog QLabel, QInputDialog QLabel {{ color: {FG}; }}
QMenu {{ background: {BG}; color: {FG}; border: 1px solid {FG}; }}
QMenu::item:selected {{ background: {INPUT_BG}; color: {INPUT_FG}; }}
QToolTip {{ background: {BAR_BG}; color: {BAR_FG}; border: 0; padding: 3px; }}
"""


def copos_palette() -> QPalette:
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(BG))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(FG))
    pal.setColor(QPalette.ColorRole.Base, QColor(BG))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#0000A0"))
    pal.setColor(QPalette.ColorRole.Text, QColor(FG))
    pal.setColor(QPalette.ColorRole.Button, QColor(BAR_BG))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(BAR_FG))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(INPUT_BG))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(INPUT_FG))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(MUTED))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(BAR_BG))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(BAR_FG))
    return pal


def mono_font(size: int = 10, bold: bool = False) -> QFont:
    font = QFont(MONO_FAMILY, size)
    font.setBold(bold)
    return font


def apply_copos_theme(app: QApplication) -> None:
    """Apply Fusion + the CoPOS blue terminal palette/font/QSS."""
    app.setStyle("Fusion")
    app.setPalette(copos_palette())
    app.setFont(mono_font(10))
    app.setStyleSheet(QSS)


# ── tiny widget factories ────────────────────────────────────────────
def label(text: str = "", fg: str | None = None, size: int = 11, bold: bool = False,
          wrap: bool = False, obj: str | None = None, align=None) -> QLabel:
    lab = QLabel(text)
    lab.setFont(mono_font(size, bold))
    if fg:
        lab.setStyleSheet(f"color: {fg};")
    if wrap:
        lab.setWordWrap(True)
    if obj:
        lab.setObjectName(obj)
    if align is not None:
        lab.setAlignment(align)
    return lab


def entry(width: int = 20, text: str = "", size: int = 10) -> QLineEdit:
    """Cyan CoPOS input field sized for ``width`` monospace characters."""
    edit = QLineEdit(text)
    edit.setFont(mono_font(size))
    metrics = QFontMetrics(edit.font())
    edit.setFixedWidth(max(48, metrics.horizontalAdvance("0") * width + 16))
    return edit


def bar_button(text: str, slot=None, selected: bool = False, enabled: bool = True) -> QPushButton:
    btn = QPushButton(text)
    btn.setObjectName("barButtonSelected" if selected else "barButton")
    btn.setFont(mono_font(9, True))
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if slot is not None:
        # QPushButton.clicked carries a checked bool; call slots with no args
        # so methods with optional parameters keep their defaults.
        btn.clicked.connect(lambda _checked=False, fn=slot: fn())
    btn.setEnabled(enabled)
    return btn


def set_selected(btn: QPushButton, selected: bool) -> None:
    """Toggle the red selected bar-button look (like the Tk ``selected`` state)."""
    btn.setObjectName("barButtonSelected" if selected else "barButton")
    btn.style().unpolish(btn)
    btn.style().polish(btn)
    btn.update()


def menu_button(text: str, slot) -> QPushButton:
    btn = QPushButton(text)
    btn.setObjectName("menuItem")
    btn.setFont(mono_font(12, True))
    btn.setFlat(True)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    btn.clicked.connect(lambda _checked=False, fn=slot: fn())
    return btn


def text_view(text: str = "", wrap: bool = True, size: int = 10,
              readonly: bool = True) -> QPlainTextEdit:
    view = QPlainTextEdit()
    view.setObjectName("coposText")
    view.setFont(mono_font(size))
    view.setReadOnly(readonly)
    view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth if wrap
                         else QPlainTextEdit.LineWrapMode.NoWrap)
    if text:
        view.setPlainText(text)
    return view


__all__ = [
    "BG", "FG", "FG_DIM", "MUTED", "INPUT_BG", "INPUT_FG", "BAR_BG", "BAR_FG",
    "SELECT_BG", "SELECT_FG", "WARN", "RED", "GREEN", "PAL", "QSS",
    "copos_palette", "mono_font", "apply_copos_theme", "label", "entry",
    "bar_button", "set_selected", "menu_button", "text_view",
]
