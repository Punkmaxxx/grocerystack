"""Shared light/dark modern-minimal theme (Graphite + Teal): palette + QSS + system-font sizing.

Used by the PySide6 desktop apps (inventory, spoilage, bridge) so they share
a neutral Graphite + Teal design system with restrained accent usage.
Typography follows the desktop environment: on Linux/GNOME the configured
font family, point size and text-scaling factor
(e.g. 85%) are read from ``gsettings`` (with a safe fallback to the Qt default
font); all QSS and inline sizes are derived from that effective base size, so
the PySide6 apps match system text instead of imposing a fixed DejaVu Sans size.
Apps with their own visual identity override this with a dedicated QSS theme
(CoPOS Sim keeps its blue-screen terminal look).

Theme mode (light / dark / system) and table font scale are persisted under
``QSettings`` keys ``settings/theme`` / ``settings/table_font_scale`` (see
:mod:`suiteqt.preferences`) and applied by :func:`apply_theme`.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

PAL_LIGHT = {
    # Graphite + Teal modern-minimal light palette.
    "bg": "#F6F7F8",
    "card": "#FFFFFF",
    "sidebar": "#EEF0F2",
    "accent": "#0F766E",
    "accent_hover": "#0D5F59",
    "green": "#15803D",
    "red": "#B91C1C",
    "orange": "#B45309",
    "yellow": "#A16207",
    "text": "#111827",
    "secondary": "#5B6775",
    "tertiary": "#94A3B8",
    "border": "#DCE2E8",
    "separator": "#E8EDF1",
    "error_text": "#991B1B",
    # QSS detail colours (overridden in dark mode)
    "row_odd": "#FAFAFA",
    "item_border": "#EDF0F3",
    "disabled_bg": "#F1F3F5",
    "disabled_fg": "#6F7B89",
    "disabled_input_fg": "#76828F",
    "primary_disabled_bg": "#8FB8B3",
    "primary_disabled_fg": "#F8FBFA",
    "danger_hover_bg": "#FEE2E2",
    "checked_fg": "#FFFFFF",
    "warning_text": "#92400E",
    "warning_bg": "#FFFBEB",
    "warning_border": "#D97706",
    "ok_pill_bg": "#DCFCE7",
    "ok_pill_fg": "#166534",
    "warn_pill_bg": "#FEF3C7",
    "warn_pill_fg": "#92400E",
    "bad_pill_bg": "#FEE2E2",
    "bad_pill_fg": "#991B1B",
}

PAL_DARK = {
    # Graphite + Teal dark palette (equal contrast tuning).
    "bg": "#0E1114",
    "card": "#15191D",
    "sidebar": "#1C2227",
    "accent": "#2DD4BF",
    "accent_hover": "#5EEAD4",
    "green": "#4ADE80",
    "red": "#F87171",
    "orange": "#FBBF24",
    "yellow": "#FACC15",
    "text": "#E8EDF0",
    # Secondary/disabled text deliberately stay readable against bg/card/sidebar.
    "secondary": "#B9C2CB",
    "tertiary": "#76828E",
    "border": "#29323A",
    "separator": "#222A31",
    "error_text": "#FCA5A5",
    "row_odd": "#12161A",
    "item_border": "#1E252C",
    "disabled_bg": "#191F24",
    "disabled_fg": "#99A5B0",
    "disabled_input_fg": "#9FACB8",
    "primary_disabled_bg": "#124544",
    "primary_disabled_fg": "#A7F3D0",
    "danger_hover_bg": "#3A1D1D",
    "checked_fg": "#042F2B",
    "warning_text": "#FCD34D",
    "warning_bg": "#2D240D",
    "warning_border": "#B45309",
    "ok_pill_bg": "#14532D",
    "ok_pill_fg": "#86EFAC",
    "warn_pill_bg": "#4A3A12",
    "warn_pill_fg": "#FCD34D",
    "bad_pill_bg": "#5B1F1F",
    "bad_pill_fg": "#FCA5A5",
}

# Mutable module-level palette: updated in place by apply_theme() so modules
# that did ``from suiteqt.theme import PAL`` see the active colours.
PAL = dict(PAL_LIGHT)

# (background, foreground) for expiry-level rows — same colors as the Tk tags.
LEVEL_COLORS_LIGHT = {
    "expired": ("#FFD6D6", "#8B0000"),
    "today": ("#FFE0E0", "#991B1B"),
    "tomorrow": ("#FFEDD5", "#9A3412"),
    "two_days": ("#FEF9C3", "#854D0E"),
}
LEVEL_COLORS_DARK = {
    "expired": ("#4A1F1F", "#FFB4AB"),
    "today": ("#442024", "#FFB4AB"),
    "tomorrow": ("#4A2A18", "#FFC49B"),
    "two_days": ("#413C16", "#F5DF7A"),
}
LEVEL_COLORS = dict(LEVEL_COLORS_LIGHT)

# Generic semantic badge colors (text, background) for status pills
_BADGE_BASE = {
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
}

_BADGE_DARK_SWAP = {
    "ok": ("#86EFAC", "#14532D"),
    "good": ("#86EFAC", "#14532D"),
    "warn": ("#FCD34D", "#4A3A12"),
    "warning": ("#FCD34D", "#4A3A12"),
    "bad": ("#FCA5A5", "#5B1F1F"),
    "error": ("#FCA5A5", "#5B1F1F"),
    "info": ("#93C5FD", "#1E3A5F"),
    "muted": ("#D1D5DB", "#374151"),
    "low": ("#FCD34D", "#4A3A12"),
    "out": ("#FCA5A5", "#5B1F1F"),
    "expired": ("#FCA5A5", "#5B1F1F"),
    "missing": ("#FCD34D", "#4A3A12"),
    "not found": ("#FCD34D", "#4A3A12"),
    "unknown": ("#FCD34D", "#4A3A12"),
    "conflict": ("#FCD34D", "#4A3A12"),
    "variance": ("#FCD34D", "#4A3A12"),
    "duplicate": ("#FCD34D", "#4A3A12"),
    "new": ("#86EFAC", "#14532D"),
    "found": ("#86EFAC", "#14532D"),
    "matched": ("#93C5FD", "#1E3A5F"),
    "update": ("#93C5FD", "#1E3A5F"),
    "unchanged": ("#D1D5DB", "#374151"),
    "active": ("#86EFAC", "#14532D"),
    "inactive": ("#D1D5DB", "#374151"),
    "today": ("#FCA5A5", "#5B1F1F"),
    "tomorrow": ("#FCD34D", "#4A3A12"),
    "two_days": ("#F5DF7A", "#4A4316"),
    "upcoming": ("#FCD34D", "#4A3A12"),
    "discontinued": ("#FCD34D", "#4A3A12"),
    "created": ("#86EFAC", "#14532D"),
    "skipped": ("#D1D5DB", "#374151"),
}
BADGE_COLORS_LIGHT = dict(_BADGE_BASE)
BADGE_COLORS_DARK = dict(_BADGE_BASE)
BADGE_COLORS_DARK.update(_BADGE_DARK_SWAP)
BADGE_COLORS = dict(BADGE_COLORS_LIGHT)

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
    "mode": "light",
    "mode_setting": "system",
    "table_font_scale": 1.0,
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


def _apply_weight(font: QFont, bold: bool = False, weight=None) -> QFont:
    if weight is not None:
        try:
            font.setWeight(QFont.Weight(int(weight)))
        except Exception:
            font.setWeight(int(weight))
    elif bold:
        font.setBold(True)
    return font


def ui_font(scale: float = 1.0, bold: bool = False, weight=None) -> QFont:
    font = QFont(_THEME["ui_family"])
    font.setPointSizeF(max(5.0, _THEME["base_pt"] * float(scale)))
    return _apply_weight(font, bold=bold, weight=weight)


def mono_font(scale: float = 1.0, bold: bool = False, weight=None) -> QFont:
    font = QFont(_THEME["mono_family"])
    font.setPointSizeF(max(5.0, _THEME["base_pt"] * float(scale)))
    return _apply_weight(font, bold=bold, weight=weight)


def table_font(scale: float | None = None) -> QFont:
    """Font for table views: base UI font multiplied by the table text scale."""
    if scale is None:
        scale = float(_THEME.get("table_font_scale", 1.0) or 1.0)
    font = QFont(_THEME["ui_family"])
    font.setPointSizeF(max(5.0, _THEME["base_pt"] * float(scale)))
    return font


def apply_table_font(view, scale: float | None = None) -> QFont:
    """Apply the configured table font to a QTableView + its header."""
    font = table_font(scale)
    try:
        view.setFont(font)
        view.horizontalHeader().setFont(font)
        view.verticalHeader().setFont(font)
    except (AttributeError, RuntimeError):
        pass
    return font


# ---------------------------------------------------------------------------
# QSS (built from the effective base font size + active palette)
# ---------------------------------------------------------------------------

def build_qss(base_pt: float = BASE_FONT_PT,
              mono_family: str = MONO_FONT_FAMILY,
              pal: dict | None = None) -> str:
    p = PAL if pal is None else pal

    def px(scale: float) -> str:
        return f"{font_px(scale, base_pt):.1f}px"

    mono_stack = (
        f'"{mono_family}", "Ubuntu Sans Mono", "DejaVu Sans Mono", '
        f'"Noto Sans Mono", monospace'
    )
    arrow_name = ("arrow-down-dark.png"
                  if p.get("bg") == PAL_DARK["bg"] else "arrow-down-light.png")
    arrow_up_name = ("arrow-up-dark.png"
                     if p.get("bg") == PAL_DARK["bg"] else "arrow-up-light.png")
    arrow_url = (Path(__file__).resolve().parent / "assets" / arrow_name).as_posix()
    arrow_up_url = (Path(__file__).resolve().parent / "assets" / arrow_up_name).as_posix()
    return f"""
QMainWindow, QDialog {{ background: {p['bg']}; }}
QWidget#root {{ background: {p['bg']}; }}
QWidget#toolbar {{ background: {p['bg']}; }}
QLabel {{ color: {p['text']}; background: transparent; }}
QLabel#title {{ font-size: {px(1.42)}; font-weight: 600; }}
QLabel#subtitle, QLabel#muted, QLabel#hint {{ color: {p['secondary']}; font-size: {px(0.90)}; }}
QLabel#statPill {{
    background: {p['sidebar']}; color: {p['text']}; padding: 2px 8px;
    border-radius: 6px; font-size: {px(0.82)}; font-weight: 500;
}}
QLabel#okPill, QLabel#warnPill, QLabel#badPill {{
    padding: 2px 8px; border-radius: 6px; font-size: {px(0.80)}; font-weight: 500;
}}
QLabel#okPill {{ background: {p['ok_pill_bg']}; color: {p['ok_pill_fg']}; }}
QLabel#warnPill {{ background: {p['warn_pill_bg']}; color: {p['warn_pill_fg']}; }}
QLabel#badPill {{ background: {p['bad_pill_bg']}; color: {p['bad_pill_fg']}; }}
QLabel#warnText {{ color: {p['warning_text']}; font-weight: 500; }}
QLabel#stockWarning {{
    background: {p['warning_bg']}; color: {p['warning_text']};
    border: 1px solid {p['warning_border']}; border-radius: 6px;
    padding: 5px 8px; font-size: {px(0.90)}; font-weight: 500;
}}
QFrame#amendWarn {{
    background: {p['warning_bg']}; border: 1px solid {p['warning_border']}; border-radius: 8px;
}}
QLabel#redFlag {{ color: {p['error_text']}; font-weight: 600; font-size: {px(0.90)}; }}
QLabel#error {{ color: {p['red']}; font-size: {px(0.90)}; }}
QLabel#okStatus {{ color: {p['green']}; font-size: {px(0.90)}; }}
QLabel#dialogTitle {{ font-size: {px(1.18)}; font-weight: 600; }}
QLabel#sectionTitle {{ font-size: {px(0.90)}; font-weight: 600; }}
QLabel#summary {{ font-size: {px(0.92)}; font-weight: 500; }}
QLabel#mono {{ font-family: {mono_stack}; font-size: {px(0.92)}; }}
QLabel#bigPrompt {{ font-size: {px(1.05)}; font-weight: 600; }}
QLabel#prefillNote, QLabel#boxText {{
    background: {p['bg']}; color: {p['text']}; border: 1px solid {p['separator']}; padding: 5px 8px; border-radius: 6px; font-size: {px(0.85)};
}}
QLabel#kpiCaption {{ color: {p['secondary']}; font-size: {px(0.85)}; }}
QLabel#kpiValue {{ font-size: {px(1.42)}; font-weight: 600; }}
QFrame#card, QFrame#tableCard, QFrame#panel {{
    background: {p['card']}; border: 1px solid {p['border']}; border-radius: 8px;
}}
QFrame#hline {{ background: {p['separator']}; max-height: 1px; min-height: 1px; border: 0; }}
QPushButton, QToolButton {{
    background: {p['card']}; color: {p['text']}; border: 1px solid {p['border']};
    border-radius: 6px; padding: 4px 9px; font-size: {px(0.84)}; font-weight: 400;
}}
QPushButton:hover, QToolButton:hover {{ background: {p['sidebar']}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {p['border']}; }}
QPushButton#primary {{ background: {p['accent']}; border-color: {p['accent']}; color: {p['checked_fg']}; font-weight: 500; }}
QPushButton#primary:hover {{ background: {p['accent_hover']}; border-color: {p['accent_hover']}; }}
QPushButton#primary:disabled {{ background: {p['primary_disabled_bg']}; border-color: {p['primary_disabled_bg']}; color: {p['primary_disabled_fg']}; }}
QPushButton#link {{ background: transparent; border: 0; color: {p['accent']}; padding: 2px 6px; }}
QPushButton#link:hover {{ text-decoration: underline; }}
QPushButton#danger {{ color: {p['red']}; }}
QPushButton#danger:hover {{ background: {p['danger_hover_bg']}; border-color: {p['red']}; }}
QPushButton#danger:disabled {{ color: {p['disabled_fg']}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {p['disabled_fg']}; background: {p['disabled_bg']}; border-color: {p['separator']}; }}
QPushButton#filterChip {{ padding: 3px 9px; border-radius: 6px; font-size: {px(0.82)}; }}
QPushButton#filterChip:checked {{ background: {p['accent']}; color: {p['checked_fg']}; border-color: {p['accent']}; font-weight: 500; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit, QTableWidget, QTableView, QListWidget, QTreeWidget {{
    background: {p['card']}; color: {p['text']}; border: 1px solid {p['border']};
    border-radius: 6px; padding: 5px 8px; selection-background-color: {p['accent']};
    selection-color: {p['checked_fg']};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1px solid {p['accent']};
}}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    color: {p['disabled_input_fg']}; background: {p['disabled_bg']};
}}
QComboBox QAbstractItemView {{ background: {p['card']}; selection-background-color: {p['accent']}; selection-color: {p['checked_fg']}; }}
QComboBox {{ padding-right: 24px; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right;
    width: 22px; border: 0; background: transparent; }}
QComboBox::down-arrow {{ image: url({arrow_url}); width: 10px; height: 6px; }}
QSpinBox, QDoubleSpinBox {{ padding-right: 28px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border; subcontrol-position: top right;
    width: 22px; border-left: 1px solid {p['border']};
    border-bottom: 1px solid {p['border']};
    border-top-right-radius: 6px; background: {p['card']};
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border; subcontrol-position: bottom right;
    width: 22px; border-left: 1px solid {p['border']};
    border-top-right-radius: 0px; border-bottom-right-radius: 6px;
    background: {p['card']};
}}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {p['sidebar']};
}}
QSpinBox::up-button:pressed, QSpinBox::down-button:pressed,
QDoubleSpinBox::up-button:pressed, QDoubleSpinBox::down-button:pressed {{
    background: {p['border']};
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url({arrow_up_url}); width: 10px; height: 6px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url({arrow_url}); width: 10px; height: 6px;
}}
QPushButton[hasMenu="true"], QToolButton[hasMenu="true"] {{ padding-right: 24px; }}
QPushButton::menu-indicator, QToolButton::menu-indicator {{
    image: url({arrow_url}); width: 10px; height: 6px;
    subcontrol-origin: padding; subcontrol-position: center right; right: 8px;
}}
QPlainTextEdit#noteBox {{ padding: 8px; }}
QPlainTextEdit#logBox {{
    font-family: {mono_stack}; font-size: {px(0.92)}; padding: 7px;
}}
QTextEdit#reportBox, QPlainTextEdit#reportBox {{
    font-family: {mono_stack}; font-size: {px(0.92)}; padding: 9px;
}}
QTableView {{ border: 0; outline: 0; gridline-color: {p['separator']}; }}
QTableView::item {{ padding: 4px 6px; border-bottom: 1px solid {p['item_border']}; }}
QHeaderView::section {{
    background: {p['sidebar']}; color: {p['text']}; font-weight: 500; font-size: {px(0.86)};
    border: 0; border-bottom: 1px solid {p['border']}; padding: 6px 7px;
}}
QTableCornerButton::section {{ background: {p['sidebar']}; border: 0; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {p['tertiary']}; border-radius: 4px; min-height: 26px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {p['tertiary']}; border-radius: 4px; min-width: 26px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QMenu {{ background: {p['card']}; border: 1px solid {p['border']}; border-radius: 6px; padding: 4px; }}
QMenu::item {{ padding: 5px 20px 5px 10px; border-radius: 4px; }}
QMenu::item:selected {{ background: {p['accent']}; color: {p['checked_fg']}; }}
QMenu::item:disabled {{ color: {p['disabled_fg']}; }}
QMenu::separator {{ height: 1px; background: {p['separator']}; margin: 4px 8px; }}
QTabWidget::pane {{ border: 1px solid {p['border']}; border-radius: 8px; background: {p['card']}; top: -1px; }}
QTabBar::tab {{
    background: transparent; color: {p['secondary']}; padding: 6px 12px; border: 0;
    border-bottom: 2px solid transparent; font-weight: 500;
}}
QTabBar::tab:selected {{ color: {p['accent']}; border-bottom: 2px solid {p['accent']}; }}
QTabBar::tab:hover {{ color: {p['text']}; }}
QCheckBox, QRadioButton {{ color: {p['text']}; }}
QGroupBox {{
    border: 1px solid {p['border']}; border-radius: 8px; margin-top: 12px;
    padding: 10px 8px 8px 8px; background: {p['card']}; font-weight: 500;
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {p['text']}; }}
QMessageBox {{ background: {p['bg']}; }}
QMessageBox QLabel {{ color: {p['text']}; }}
QToolTip {{
    background: {p['card']}; color: {p['text']}; border: 1px solid {p['border']};
    border-radius: 6px; padding: 4px 6px;
}}
QStatusBar {{ background: {p['bg']}; color: {p['secondary']}; }}
QStatusBar::item {{ border: 0; }}
QSplitter::handle {{ background: {p['separator']}; }}
"""


QSS = build_qss()


def light_palette() -> QPalette:
    return _palette_from(PAL_LIGHT)


def dark_palette() -> QPalette:
    return _palette_from(PAL_DARK)


def _palette_from(src: dict) -> QPalette:
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(src["bg"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(src["text"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(src["card"]))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(src["row_odd"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(src["text"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(src["card"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(src["text"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(src["accent"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(src["checked_fg"]))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(src["secondary"]))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(src["card"]))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(src["text"]))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
                 QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(src["disabled_fg"]))
    return pal


# Additional mutable dicts registered by app models (e.g. status pill / row
# tint tables) so they swap together with PAL/LEVEL_COLORS/BADGE_COLORS when
# the theme changes, even after they were imported.
_THEME_VARIANT_DICTS: list[tuple[dict, dict, dict]] = []


def register_theme_variants(mapping: dict, light: dict, dark: dict) -> None:
    """Register a color dict to be swapped in place on future theme changes.

    Modules that hold module-level color dicts passed to delegates (which keep
    a reference) can call this once at import; the dict is populated for the
    currently active theme immediately and updated on every ``apply_theme``.
    """
    light_copy = dict(light)
    dark_copy = dict(dark)
    _THEME_VARIANT_DICTS.append((mapping, light_copy, dark_copy))
    mode = current_theme_mode()
    mapping.clear()
    mapping.update(dark_copy if mode == "dark" else light_copy)


def _apply_palette(mode: str) -> None:
    """Swap the shared PAL / LEVEL_COLORS / BADGE_COLORS dicts in place."""
    if mode == "dark":
        PAL.clear(); PAL.update(PAL_DARK)
        LEVEL_COLORS.clear(); LEVEL_COLORS.update(LEVEL_COLORS_DARK)
        BADGE_COLORS.clear(); BADGE_COLORS.update(BADGE_COLORS_DARK)
    else:
        PAL.clear(); PAL.update(PAL_LIGHT)
        LEVEL_COLORS.clear(); LEVEL_COLORS.update(LEVEL_COLORS_LIGHT)
        BADGE_COLORS.clear(); BADGE_COLORS.update(BADGE_COLORS_LIGHT)
    for mapping, light, dark in list(_THEME_VARIANT_DICTS):
        mapping.clear()
        mapping.update(dark if mode == "dark" else light)


def current_theme_mode() -> str:
    """Active concrete mode: ``"light"`` or ``"dark"``."""
    return str(_THEME.get("mode") or "light")


def resolve_theme_mode(app=None, mode: str | None = None, settings=None,
                       env=None) -> str:
    """Resolve the concrete light/dark mode from setting, env or OS."""
    env = os.environ if env is None else env
    requested = mode
    if requested is None:
        requested = str(env.get("SUITEQT_THEME") or "").strip().lower()
    if requested not in ("light", "dark", "system"):
        requested = ""
    if not requested:
        try:
            if settings is None:
                from suiteqt.prefs import ui_settings
                settings = ui_settings()
            if settings is not None:
                requested = str(settings.value("settings/theme", "system") or "system").strip().lower()
        except Exception:
            requested = ""
    if requested not in ("light", "dark", "system"):
        requested = "system"
    if requested == "system":
        detected = "light"
        try:
            from PySide6.QtCore import Qt
            if app is not None:
                hints = app.styleHints()
                if hints.colorScheme() == Qt.ColorScheme.Dark:
                    detected = "dark"
        except Exception:
            detected = "light"
        return detected
    return requested


def apply_theme(app: QApplication, mode: str | None = None,
                settings=None) -> None:
    """Apply Fusion style + active palette (light/dark/system) + typography."""
    spec = resolve_theme_font(app)
    _THEME.update(spec)
    setting_value = None
    try:
        if settings is None:
            from suiteqt.prefs import ui_settings
            settings = ui_settings()
        if settings is not None:
            setting_value = str(settings.value("settings/theme", "system") or "system")
            scale_raw = settings.value("settings/table_font_scale", 1.0)
            try:
                scale = float(scale_raw)
            except (TypeError, ValueError):
                scale = 1.0
            _THEME["table_font_scale"] = max(0.75, min(1.6, scale))
    except Exception:
        pass
    concrete = resolve_theme_mode(app, mode=mode, settings=settings,
                                  env=os.environ if mode is None else {})
    if mode is not None:
        # Explicit mode wins even over env/settings.
        concrete = "dark" if str(mode).lower() == "dark" else (
            "light" if str(mode).lower() == "light" else concrete)
    _THEME["mode"] = concrete
    _THEME["mode_setting"] = setting_value or (mode or "system")
    try:
        from PySide6.QtCore import Qt as _Qt
        app.styleHints().setColorScheme(
            _Qt.ColorScheme.Dark if concrete == "dark" else _Qt.ColorScheme.Light)
    except Exception:
        pass
    _apply_palette(concrete)
    global QSS
    QSS = build_qss(spec["base_pt"], spec["mono_family"], pal=PAL)
    app.setStyle("Fusion")
    app.setPalette(dark_palette() if concrete == "dark" else light_palette())
    app.setFont(ui_font())
    app.setStyleSheet(QSS)
