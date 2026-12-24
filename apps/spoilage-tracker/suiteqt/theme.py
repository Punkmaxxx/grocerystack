"""Shared light macOS-inspired theme (palette + QSS + system-font sizing).

Mirrors the ``MAC`` constants used by the shipping Tk apps so the PySide6
ports stay visually consistent.  Typography follows the desktop environment:
on Linux/GNOME the configured font family, point size and text-scaling factor
(e.g. 85%) are read from ``gsettings`` (with a safe fallback to the Qt default
font); all QSS and inline sizes are derived from that effective base size, so
the PySide6 apps match system text instead of imposing a fixed DejaVu Sans size.
CoPOS apps that need the terminal blue-screen look override this with their own
QSS (see apps/copos_sim).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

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
    "not found": ("#92400E", "#FEF3C7"),
    "unknown": ("#92400E", "#FEF3C7"),
    "conflict": ("#92400E", "#FEF3C7"),
    "variance": ("#92400E", "#FEF3C7"),
    "duplicate": ("#92400E", "#FEF3C7"),
    "new": ("#166534", "#DCFCE7"),
    "found": ("#166534", "#DCFCE7"),
    "matched": ("#1E40AF", "#DBEAFE"),
    "update": ("#1E40AF", "#DBEAFE"),
    "unchanged": ("#4B5563", "#E5E7EB"),
    "active": ("#166534", "#DCFCE7"),
    "inactive": ("#4B5563", "#E5E7EB"),
    "today": ("#991B1B", "#FEE2E2"),
    "tomorrow": ("#92400E", "#FEF3C7"),
    "two_days": ("#854D0E", "#FEF9C3"),
    "upcoming": ("#92400E", "#FEF3C7"),
    "discontinued": ("#92400E", "#FEF3C7"),
    "created": ("#166534", "#DCFCE7"),
    "skipped": ("#4B5563", "#E5E7EB"),
    "warning": ("#92400E", "#FEF3C7"),
}

MONO_FONT_FAMILY = "DejaVu Sans Mono"
UI_FONT_FAMILY = "DejaVu Sans"
BASE_FONT_PT = 10.0

# Active theme typography, updated by apply_theme().
_THEME = {
    "ui_family": UI_FONT_FAMILY,
    "mono_family": MONO_FONT_FAMILY,
    "base_pt": BASE_FONT_PT,
    "font_scale": 1.0,
    "source_pt": BASE_FONT_PT,
}


# ---------------------------------------------------------------------------
# System font / GNOME text-scaling detection
# ---------------------------------------------------------------------------

def parse_gsettings_font(raw) -> tuple[str, float] | None:
    """Parse a gsettings font-name like ``'Adwaita Sans 11'`` -> (family, pt)."""
    text = str(raw or "").strip()
    while len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1].strip()
    if not text:
        return None
    match = re.match(r"^(.*?)\s+([0-9]+(?:\.[0-9]+)?)$", text)
    if not match:
        return None
    family = match.group(1).strip()
    try:
        size = float(match.group(2))
    except ValueError:
        return None
    if not family or size <= 0:
        return None
    return family, size


def parse_scaling_factor(raw, default: float = 1.0) -> float:
    """Parse GNOME text-scaling-factor (e.g. 0.85) with sane bounds."""
    text = str(raw or "").strip().strip("'\"")
    try:
        value = float(text)
    except (TypeError, ValueError):
        return default
    if not (0.45 <= value <= 3.0):
        return default
    return value


def _run_gsettings(key: str, runner=None) -> str:
    runner = runner or subprocess.run
    try:
        result = runner(
            ["gsettings", "get", "org.gnome.desktop.interface", key],
            capture_output=True, text=True, timeout=0.5,
        )
    except Exception:
        return ""
    if getattr(result, "returncode", 1) != 0:
        return ""
    return str(getattr(result, "stdout", "") or "")


def resolve_theme_font(app=None, env=None, runner=None) -> dict:
    """Resolve UI/mono family + effective base point size from the desktop.

    Precedence: explicit ``SUITEQT_*`` env overrides > GNOME gsettings
    (font-name + text-scaling-factor + monospace-font-name) > the Qt default
    application font.  ``resolve_theme_font`` never imports Qt widgets and is
    deterministic in tests when passed ``runner``/``env``.
    """
    env = os.environ if env is None else env
    base_font = app.font() if app is not None else QFont()
    family = base_font.family() or UI_FONT_FAMILY
    source_pt = base_font.pointSizeF()
    if source_pt <= 0:
        source_pt = BASE_FONT_PT
    mono_family = MONO_FONT_FAMILY
    scaling = 1.0

    platform = str(env.get("QT_QPA_PLATFORM") or "").strip().lower()
    probe = (
        sys.platform.startswith("linux")
        and platform not in ("offscreen", "minimal")
        and not str(env.get("SUITEQT_DISABLE_SYSTEM_FONT") or "").strip()
    )
    if probe:
        parsed = parse_gsettings_font(_run_gsettings("font-name", runner))
        if parsed:
            family, source_pt = parsed
        parsed_mono = parse_gsettings_font(
            _run_gsettings("monospace-font-name", runner))
        if parsed_mono:
            mono_family = parsed_mono[0]
        scale_raw = _run_gsettings("text-scaling-factor", runner)
        if scale_raw:
            scaling = parse_scaling_factor(scale_raw, default=1.0)

    # Explicit env overrides (also used by tests/screenshot capture).
    ui_override = str(env.get("SUITEQT_UI_FONT") or "").strip()
    if ui_override:
        family = ui_override
    mono_override = str(env.get("SUITEQT_MONO_FONT") or "").strip()
    if mono_override:
        mono_family = mono_override
    pt_override = str(env.get("SUITEQT_FONT_PT") or "").strip()
    if pt_override:
        try:
            candidate = float(pt_override)
            if candidate > 0:
                source_pt = candidate
        except ValueError:
            pass
    scale_override = str(env.get("SUITEQT_FONT_SCALE") or "").strip()
    if scale_override:
        scaling = parse_scaling_factor(scale_override, default=scaling)

    base_pt = max(6.0, min(28.0, source_pt * scaling))
    return {
        "ui_family": family,
        "mono_family": mono_family,
        "base_pt": base_pt,
        "font_scale": scaling,
        "source_pt": source_pt,
    }


def font_px(scale: float = 1.0, base_pt: float | None = None) -> float:
    """Pixel size for a scale factor relative to the active base font size."""
    pt = _THEME["base_pt"] if base_pt is None else base_pt
    return round(max(7.0, pt * 96.0 / 72.0 * float(scale)), 1)


def font_css(scale: float = 1.0) -> str:
    """QSS fragment for a relative font size (follows system scaling)."""
    return f"font-size: {font_px(scale):.1f}px;"


def ui_font(scale: float = 1.0, bold: bool = False) -> QFont:
    font = QFont(_THEME["ui_family"])
    font.setPointSizeF(max(5.0, _THEME["base_pt"] * float(scale)))
    if bold:
        font.setBold(True)
    return font


def mono_font(scale: float = 1.0, bold: bool = False) -> QFont:
    font = QFont(_THEME["mono_family"])
    font.setPointSizeF(max(5.0, _THEME["base_pt"] * float(scale)))
    if bold:
        font.setBold(True)
    return font


# ---------------------------------------------------------------------------
# QSS (built from the effective base font size)
# ---------------------------------------------------------------------------

def build_qss(base_pt: float = BASE_FONT_PT,
              mono_family: str = MONO_FONT_FAMILY) -> str:
    def px(scale: float) -> str:
        return f"{font_px(scale, base_pt):.1f}px"

    mono_stack = (
        f'"{mono_family}", "Ubuntu Sans Mono", "DejaVu Sans Mono", '
        '"Noto Sans Mono", monospace'
    )
    return f"""
QMainWindow, QDialog {{ background: {PAL['bg']}; }}
QWidget#root {{ background: {PAL['bg']}; }}
QWidget#toolbar {{ background: {PAL['bg']}; }}
QLabel {{ color: {PAL['text']}; background: transparent; }}
QLabel#title {{ font-size: {px(1.55)}; font-weight: 700; }}
QLabel#subtitle, QLabel#muted, QLabel#hint {{ color: {PAL['secondary']}; font-size: {px(0.92)}; }}
QLabel#redFlag {{ color: {PAL['error_text']}; font-weight: 700; font-size: {px(0.92)}; }}
QLabel#error {{ color: {PAL['red']}; font-size: {px(0.92)}; }}
QLabel#okStatus {{ color: {PAL['green']}; font-size: {px(0.92)}; }}
QLabel#dialogTitle {{ font-size: {px(1.25)}; font-weight: 700; }}
QLabel#sectionTitle {{ font-size: {px(0.92)}; font-weight: 700; }}
QLabel#summary {{ font-size: {px(0.92)}; font-weight: 700; }}
QLabel#mono {{ font-family: {mono_stack}; font-size: {px(0.92)}; }}
QLabel#bigPrompt {{ font-size: {px(1.10)}; font-weight: 700; }}
QLabel#prefillNote, QLabel#boxText {{
    background: {PAL['bg']}; color: {PAL['text']}; padding: 5px 8px; border-radius: 6px; font-size: {px(0.85)};
}}
QLabel#kpiCaption {{ color: {PAL['secondary']}; font-size: {px(0.85)}; }}
QLabel#kpiValue {{ font-size: {px(1.50)}; font-weight: 700; }}
QFrame#card, QFrame#tableCard, QFrame#panel {{
    background: {PAL['card']}; border: 1px solid {PAL['border']}; border-radius: 10px;
}}
QFrame#hline {{ background: {PAL['separator']}; max-height: 1px; min-height: 1px; border: 0; }}
QPushButton {{
    background: {PAL['card']}; color: {PAL['text']}; border: 1px solid {PAL['border']};
    border-radius: 6px; padding: 5px 10px; font-weight: 500;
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
QToolButton {{ background: {PAL['card']}; border: 1px solid {PAL['border']}; border-radius: 6px; padding: 5px 8px; }}
QToolButton:hover {{ background: {PAL['sidebar']}; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit, QTableWidget, QTableView, QListWidget, QTreeWidget {{
    background: {PAL['card']}; color: {PAL['text']}; border: 1px solid {PAL['border']};
    border-radius: 6px; padding: 4px 7px; selection-background-color: {PAL['accent']};
    selection-color: #FFFFFF;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1px solid {PAL['accent']};
}}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    color: #A0A0A6; background: #F8F8FA;
}}
QComboBox QAbstractItemView {{ background: {PAL['card']}; selection-background-color: {PAL['accent']}; selection-color: #fff; }}
QPlainTextEdit#noteBox {{ padding: 7px; }}
QPlainTextEdit#logBox {{
    font-family: {mono_stack}; font-size: {px(0.92)}; padding: 7px;
}}
QTextEdit#reportBox, QPlainTextEdit#reportBox {{
    font-family: {mono_stack}; font-size: {px(0.92)}; padding: 9px;
}}
QTableView {{ border: 0; outline: 0; gridline-color: {PAL['separator']}; }}
QTableView::item {{ padding: 3px 5px; border-bottom: 1px solid #F0F0F3; }}
QHeaderView::section {{
    background: {PAL['sidebar']}; color: {PAL['text']}; font-weight: 600; font-size: {px(0.92)};
    border: 0; border-bottom: 1px solid {PAL['border']}; padding: 5px 7px;
}}
QTableCornerButton::section {{ background: {PAL['sidebar']}; border: 0; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {PAL['tertiary']}; border-radius: 4px; min-height: 26px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {PAL['tertiary']}; border-radius: 4px; min-width: 26px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QMenu {{ background: {PAL['card']}; border: 1px solid {PAL['border']}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 5px 20px 5px 10px; border-radius: 5px; }}
QMenu::item:selected {{ background: {PAL['accent']}; color: #FFFFFF; }}
QMenu::separator {{ height: 1px; background: {PAL['separator']}; margin: 4px 8px; }}
QTabWidget::pane {{ border: 1px solid {PAL['border']}; border-radius: 10px; background: {PAL['card']}; top: -1px; }}
QTabBar::tab {{
    background: transparent; color: {PAL['secondary']}; padding: 6px 12px; border: 0;
    border-bottom: 2px solid transparent; font-weight: 600;
}}
QTabBar::tab:selected {{ color: {PAL['accent']}; border-bottom: 2px solid {PAL['accent']}; }}
QTabBar::tab:hover {{ color: {PAL['text']}; }}
QCheckBox, QRadioButton {{ color: {PAL['text']}; }}
QGroupBox {{
    border: 1px solid {PAL['border']}; border-radius: 8px; margin-top: 12px;
    padding: 10px 8px 8px 8px; background: {PAL['card']}; font-weight: 600;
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


QSS = build_qss()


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
    """Apply Fusion style + light palette + system-following typography/QSS."""
    spec = resolve_theme_font(app)
    _THEME.update(spec)
    global QSS
    QSS = build_qss(spec["base_pt"], spec["mono_family"])
    app.setStyle("Fusion")
    app.setPalette(light_palette())
    app.setFont(ui_font())
    app.setStyleSheet(QSS)
