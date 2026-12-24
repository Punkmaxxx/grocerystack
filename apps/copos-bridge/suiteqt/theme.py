"""Shared light macOS-inspired theme (palette + QSS + palette builder).

Mirrors the ``MAC`` constants used by the shipping Tk apps so the PySide6
ports stay visually consistent.  CoPOS apps that need the terminal blue-screen
look override this with their own QSS (see apps/copos_sim).
"""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

PAL = {
    "bg": "#F5F5F7",
    "card": "#FFFFFF",
    "sidebar": "#E8E8ED",
    "accent": "#007AFF",
    "accent_hover": "#0066D6",
    "green": "#34C759",
    "red": "#FF3B30",
    "orange": "#FF9500",
    "yellow": "#FFCC00",
    "text": "#1D1D1F",
    "secondary": "#86868B",
    "tertiary": "#C7C7CC",
    "border": "#D2D2D7",
    "separator": "#E5E5EA",
    "error_text": "#991B1B",
}

# (background, foreground) for expiry-level rows — same colors as the Tk tags.
LEVEL_COLORS = {
    "expired": ("#FFD6D6", "#8B0000"),
    "today": ("#FFE0E0", "#991B1B"),
    "tomorrow": ("#FFEDD5", "#9A3412"),
    "two_days": ("#FEF9C3", "#854D0E"),
}

# Generic semantic badge colors (text, background) for status pills
BADGE_COLORS = {
    "ok": ("#166534", "#DCFCE7"),
    "good": ("#166534", "#DCFCE7"),
    "warn": ("#92400E", "#FEF3C7"),
    "warning": ("#92400E", "#FEF3C7"),
    "bad": ("#991B1B", "#FEE2E2"),
    "error": ("#991B1B", "#FEE2E2"),
    "info": ("#1E40AF", "#DBEAFE"),
    "muted": ("#4B5563", "#E5E7EB"),
    # common domain synonyms
    "low": ("#92400E", "#FEF3C7"),
    "out": ("#991B1B", "#FEE2E2"),
    "expired": ("#991B1B", "#FEE2E2"),
    "missing": ("#92400E", "#FEF3C7"),
    "new": ("#166534", "#DCFCE7"),
    "found": ("#166534", "#DCFCE7"),
}

MONO_FONT_FAMILY = "DejaVu Sans Mono"
UI_FONT_FAMILY = "DejaVu Sans"

QSS = f"""
* {{ font-family: "DejaVu Sans", "SF Pro Text", "Segoe UI", sans-serif; }}
QMainWindow, QDialog {{ background: {PAL['bg']}; }}
QWidget#root {{ background: {PAL['bg']}; }}
QWidget#toolbar {{ background: {PAL['bg']}; }}
QLabel {{ color: {PAL['text']}; background: transparent; }}
QLabel#title {{ font-size: 22px; font-weight: 700; }}
QLabel#subtitle, QLabel#muted, QLabel#hint {{ color: {PAL['secondary']}; font-size: 12px; }}
QLabel#redFlag {{ color: {PAL['error_text']}; font-weight: 700; font-size: 12px; }}
QLabel#error {{ color: {PAL['red']}; font-size: 12px; }}
QLabel#okStatus {{ color: {PAL['green']}; font-size: 12px; }}
QLabel#dialogTitle {{ font-size: 17px; font-weight: 700; }}
QLabel#sectionTitle {{ font-size: 12px; font-weight: 700; }}
QLabel#summary {{ font-size: 12px; font-weight: 700; }}
QLabel#mono {{ font-family: "DejaVu Sans Mono", "Menlo", monospace; font-size: 12px; }}
QLabel#bigPrompt {{ font-size: 14px; font-weight: 700; }}
QLabel#prefillNote, QLabel#boxText {{
    background: {PAL['bg']}; color: {PAL['text']}; padding: 6px 8px; border-radius: 6px; font-size: 11px;
}}
QLabel#kpiCaption {{ color: {PAL['secondary']}; font-size: 11px; }}
QLabel#kpiValue {{ font-size: 20px; font-weight: 700; }}
QFrame#card, QFrame#tableCard, QFrame#panel {{
    background: {PAL['card']}; border: 1px solid {PAL['border']}; border-radius: 10px;
}}
QFrame#hline {{ background: {PAL['separator']}; max-height: 1px; min-height: 1px; border: 0; }}
QPushButton {{
    background: {PAL['card']}; color: {PAL['text']}; border: 1px solid {PAL['border']};
    border-radius: 7px; padding: 7px 13px; font-weight: 500;
}}
QPushButton:hover {{ background: {PAL['sidebar']}; }}
QPushButton:pressed {{ background: {PAL['border']}; }}
QPushButton#primary {{ background: {PAL['accent']}; border-color: {PAL['accent']}; color: #FFFFFF; font-weight: 600; }}
QPushButton#primary:hover {{ background: {PAL['accent_hover']}; border-color: {PAL['accent_hover']}; }}
QPushButton#primary:disabled {{ background: #A9CBF8; border-color: #A9CBF8; color: #F4F8FF; }}
QPushButton#link {{ background: transparent; border: 0; color: {PAL['accent']}; padding: 2px 6px; }}
QPushButton#link:hover {{ text-decoration: underline; }}
QPushButton#danger {{ color: {PAL['red']}; }}
QPushButton#danger:hover {{ background: #FFE5E3; border-color: {PAL['red']}; }}
QPushButton#danger:disabled {{ color: #B3B3B8; }}
QPushButton:disabled {{ color: #B3B3B8; background: #F8F8FA; border-color: {PAL['separator']}; }}
QToolButton {{ background: {PAL['card']}; border: 1px solid {PAL['border']}; border-radius: 7px; padding: 6px 10px; }}
QToolButton:hover {{ background: {PAL['sidebar']}; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit, QTableWidget, QTableView, QListWidget, QTreeWidget {{
    background: {PAL['card']}; color: {PAL['text']}; border: 1px solid {PAL['border']};
    border-radius: 7px; padding: 5px 8px; selection-background-color: {PAL['accent']};
    selection-color: #FFFFFF;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1px solid {PAL['accent']};
}}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    color: #A0A0A6; background: #F8F8FA;
}}
QComboBox QAbstractItemView {{ background: {PAL['card']}; selection-background-color: {PAL['accent']}; selection-color: #fff; }}
QPlainTextEdit#noteBox {{ padding: 8px; }}
QPlainTextEdit#logBox {{
    font-family: "DejaVu Sans Mono", "Menlo", monospace; font-size: 12px; padding: 8px;
}}
QTextEdit#reportBox, QPlainTextEdit#reportBox {{
    font-family: "DejaVu Sans Mono", "Menlo", monospace; font-size: 12px; padding: 10px;
}}
QTableView {{ border: 0; outline: 0; gridline-color: {PAL['separator']}; }}
QTableView::item {{ padding: 4px 6px; border-bottom: 1px solid #F0F0F3; }}
QHeaderView::section {{
    background: {PAL['sidebar']}; color: {PAL['text']}; font-weight: 600; font-size: 12px;
    border: 0; border-bottom: 1px solid {PAL['border']}; padding: 7px 8px;
}}
QTableCornerButton::section {{ background: {PAL['sidebar']}; border: 0; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {PAL['tertiary']}; border-radius: 4px; min-height: 26px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {PAL['tertiary']}; border-radius: 4px; min-width: 26px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QMenu {{ background: {PAL['card']}; border: 1px solid {PAL['border']}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: 5px; }}
QMenu::item:selected {{ background: {PAL['accent']}; color: #FFFFFF; }}
QMenu::separator {{ height: 1px; background: {PAL['separator']}; margin: 4px 8px; }}
QTabWidget::pane {{ border: 1px solid {PAL['border']}; border-radius: 10px; background: {PAL['card']}; top: -1px; }}
QTabBar::tab {{
    background: transparent; color: {PAL['secondary']}; padding: 8px 16px; border: 0;
    border-bottom: 2px solid transparent; font-weight: 600;
}}
QTabBar::tab:selected {{ color: {PAL['accent']}; border-bottom: 2px solid {PAL['accent']}; }}
QTabBar::tab:hover {{ color: {PAL['text']}; }}
QCheckBox, QRadioButton {{ color: {PAL['text']}; }}
QGroupBox {{
    border: 1px solid {PAL['border']}; border-radius: 8px; margin-top: 12px;
    padding: 12px 8px 8px 8px; background: {PAL['card']}; font-weight: 600;
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {PAL['text']}; }}
QMessageBox {{ background: {PAL['bg']}; }}
QMessageBox QLabel {{ color: {PAL['text']}; }}
QToolTip {{
    background: {PAL['card']}; color: {PAL['text']}; border: 1px solid {PAL['border']};
    padding: 4px 6px;
}}
QStatusBar {{ background: {PAL['bg']}; color: {PAL['secondary']}; }}
QStatusBar::item {{ border: 0; }}
QSplitter::handle {{ background: {PAL['separator']}; }}
"""


def light_palette() -> QPalette:
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(PAL["bg"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(PAL["text"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(PAL["card"]))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#FAFAFA"))
    pal.setColor(QPalette.ColorRole.Text, QColor(PAL["text"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(PAL["card"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(PAL["text"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(PAL["accent"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(PAL["secondary"]))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(PAL["card"]))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(PAL["text"]))
    return pal


def apply_theme(app: QApplication) -> None:
    """Apply Fusion style + light macOS-inspired palette + suite QSS."""
    app.setStyle("Fusion")
    app.setPalette(light_palette())
    app.setFont(QFont(UI_FONT_FAMILY, 10))
    app.setStyleSheet(QSS)
