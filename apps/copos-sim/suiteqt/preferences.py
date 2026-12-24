"""Shared user preferences + Preferences dialog for SuiteQt applications.

Prefs live in the shared ``QSettings`` store under ``settings/<name>`` (see
:func:`suiteqt.prefs.ui_settings`, which auto-disables persistence under
offscreen/minimal Qt backends unless a test opts in).

Keys:
  * ``theme`` — ``light`` | ``dark`` | ``system``
  * ``table_font_scale`` — table text multiplier (0.9 / 1.0 / 1.15 / 1.3)
  * ``default_aisle`` — aisle label opened when no explicit database is given
  * ``auto_refresh_seconds`` — background refresh interval (5–600 s)
  * ``confirm_before_delete`` — ask before destructive deletes
  * ``auto_sync`` — auto-sync/pull after local changes (spoilage cloud/GitHub)
  * ``scheduled_email`` — scheduled spoilage report email checks
"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
)

from suiteqt.dialogs import BaseDialog, add_form_row, button_row, form_grid
from suiteqt.prefs import ui_settings
from suiteqt.widgets import button, label

DEFAULTS = {
    "theme": "system",
    "table_font_scale": 1.0,
    "default_aisle": "",
    "auto_refresh_seconds": 30,
    "confirm_before_delete": True,
    "auto_sync": True,
    "scheduled_email": True,
}

THEME_CHOICES = [
    ("System default", "system"),
    ("Light", "light"),
    ("Dark", "dark"),
]

FONT_SCALE_CHOICES = [
    ("Small (90%)", 0.9),
    ("Normal (100%)", 1.0),
    ("Large (115%)", 1.15),
    ("Extra large (130%)", 1.3),
]

_BOOL_KEYS = {"confirm_before_delete", "auto_sync", "scheduled_email"}
_FLOAT_KEYS = {"table_font_scale"}
_INT_KEYS = {"auto_refresh_seconds"}


def _coerce(name: str, value):
    default = DEFAULTS.get(name)
    if name in _BOOL_KEYS:
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value) if value is not None else bool(default)
    if name in _FLOAT_KEYS:
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(default)
    if name in _INT_KEYS:
        try:
            return int(value)
        except (TypeError, ValueError):
            return int(default)
    text = "" if value is None else str(value)
    if name == "theme" and text.strip().lower() not in ("light", "dark", "system"):
        return str(default)
    return text


def pref_key(name: str) -> str:
    return f"settings/{name}"


class Preferences:
    """Thin typed view over the shared QSettings preference keys."""

    def __init__(self, settings=None):
        self.settings = settings if settings is not None else ui_settings()

    def get(self, name: str, default=None):
        if name not in DEFAULTS:
            return default
        base = DEFAULTS.get(name) if default is None else default
        if self.settings is None:
            return _coerce(name, base)
        try:
            value = self.settings.value(pref_key(name), base)
        except Exception:
            value = base
        return _coerce(name, value)

    def set(self, name: str, value) -> None:
        if name not in DEFAULTS:
            raise KeyError(f"unknown preference: {name}")
        coerced = _coerce(name, value)
        if self.settings is not None:
            try:
                self.settings.setValue(pref_key(name), coerced)
                self.settings.sync()
            except Exception:
                pass
        return coerced

    def reset(self) -> None:
        if self.settings is None:
            return
        for name in DEFAULTS:
            try:
                self.settings.remove(pref_key(name))
            except Exception:
                pass
        try:
            self.settings.sync()
        except Exception:
            pass

    def all(self) -> dict:
        return {name: self.get(name) for name in DEFAULTS}


class SettingsDialog(BaseDialog):
    """Shared Preferences dialog (theme, table font, aisle, refresh, toggles).

    ``aisles`` populates the Default aisle combo.  ``on_save(prefs_dict)`` is
    called after persisting; the theme is also applied live.
    """

    def __init__(self, parent=None, preferences: Preferences | None = None,
                 aisles=None, app_name: str = "", show_sync: bool = True,
                 show_email: bool = True, on_save=None):
        title = f"{app_name} settings" if app_name else "Settings"
        super().__init__(parent, title)
        self.preferences = preferences or Preferences()
        self.on_save = on_save
        self._show_sync = bool(show_sync)
        self._show_email = bool(show_email)
        self.setMinimumWidth(520)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(10)
        outer.addWidget(label(title, "dialogTitle"))
        outer.addWidget(label(
            "Applies to this app on this computer. Settings save immediately "
            "when you press Save.", "muted", wrap=True))

        grid = form_grid()
        self.theme_combo = QComboBox()
        for text, value in THEME_CHOICES:
            self.theme_combo.addItem(text, value)
        add_form_row(grid, 0, "Theme:", self.theme_combo,
                     "System follows the desktop light/dark setting")

        self.font_combo = QComboBox()
        for text, value in FONT_SCALE_CHOICES:
            self.font_combo.addItem(text, value)
        add_form_row(grid, 1, "Table font size:", self.font_combo,
                     "Scales table rows without changing the whole UI")

        self.default_aisle_combo = QComboBox()
        self.default_aisle_combo.addItem("(use last opened)", "")
        for aisle in aisles or []:
            name = str(aisle)
            if name:
                self.default_aisle_combo.addItem(name, name)
        add_form_row(grid, 2, "Default aisle:", self.default_aisle_combo,
                     "Opened first when no database is chosen")

        self.refresh_spin = QSpinBox()
        self.refresh_spin.setRange(5, 600)
        self.refresh_spin.setSingleStep(5)
        self.refresh_spin.setSuffix(" sec")
        add_form_row(grid, 3, "Auto-refresh:", self.refresh_spin,
                     "Background sync / live refresh interval")

        self.confirm_check = QCheckBox("Ask before deleting entries or products")
        grid.addWidget(self.confirm_check, 4, 0, 1, 3)

        self.auto_sync_check = QCheckBox(
            "Automatically sync / pull changes after local edits")
        if self._show_sync:
            grid.addWidget(self.auto_sync_check, 5, 0, 1, 3)
        else:
            self.auto_sync_check.hide()

        self.scheduled_email_check = QCheckBox(
            "Run scheduled report email checks")
        if self._show_email:
            grid.addWidget(self.scheduled_email_check, 6, 0, 1, 3)
        else:
            self.scheduled_email_check.hide()
        outer.addLayout(grid)

        self.status_label = label("", "muted")
        outer.addWidget(self.status_label)

        self.reset_btn = button("Reset defaults", self.reset_defaults)
        self.cancel_btn = button("Cancel", self.reject)
        self.save_btn = button("Save", self.save, "primary")
        self.save_btn.setDefault(True)
        for b in (self.reset_btn, self.cancel_btn, self.save_btn):
            b.setAutoDefault(False)
        self.save_btn.setAutoDefault(True)
        row = QHBoxLayout()
        row.addWidget(self.reset_btn)
        row.addStretch(1)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.save_btn)
        outer.addLayout(row)
        self._load()

    # -- values ---------------------------------------------------------
    def _load(self) -> None:
        prefs = self.preferences
        self._set_combo_data(self.theme_combo, prefs.get("theme"))
        self._set_combo_data(self.font_combo, float(prefs.get("table_font_scale") or 1.0))
        self._set_combo_data(self.default_aisle_combo,
                             str(prefs.get("default_aisle") or ""))
        self.refresh_spin.setValue(int(prefs.get("auto_refresh_seconds") or 30))
        self.confirm_check.setChecked(bool(prefs.get("confirm_before_delete")))
        self.auto_sync_check.setChecked(bool(prefs.get("auto_sync")))
        self.scheduled_email_check.setChecked(bool(prefs.get("scheduled_email")))
        self.status_label.setText("")

    @staticmethod
    def _set_combo_data(combo: QComboBox, value) -> None:
        idx = combo.findData(value)
        if idx < 0 and isinstance(value, float):
            # tolerate 1 vs 1.0 round-trips
            for i in range(combo.count()):
                try:
                    if abs(float(combo.itemData(i)) - value) < 1e-6:
                        idx = i
                        break
                except (TypeError, ValueError):
                    continue
        if idx < 0 and combo is not None and combo.count():
            idx = 0
        combo.setCurrentIndex(max(0, idx))

    def values(self) -> dict:
        return {
            "theme": self.theme_combo.currentData() or "system",
            "table_font_scale": float(self.font_combo.currentData() or 1.0),
            "default_aisle": str(self.default_aisle_combo.currentData() or ""),
            "auto_refresh_seconds": int(self.refresh_spin.value()),
            "confirm_before_delete": bool(self.confirm_check.isChecked()),
            "auto_sync": bool(self.auto_sync_check.isChecked()),
            "scheduled_email": bool(self.scheduled_email_check.isChecked()),
        }

    def reset_defaults(self) -> None:
        self._set_combo_data(self.theme_combo, DEFAULTS["theme"])
        self._set_combo_data(self.font_combo, DEFAULTS["table_font_scale"])
        self._set_combo_data(self.default_aisle_combo, DEFAULTS["default_aisle"])
        self.refresh_spin.setValue(int(DEFAULTS["auto_refresh_seconds"]))
        self.confirm_check.setChecked(bool(DEFAULTS["confirm_before_delete"]))
        self.auto_sync_check.setChecked(bool(DEFAULTS["auto_sync"]))
        self.scheduled_email_check.setChecked(bool(DEFAULTS["scheduled_email"]))
        self.status_label.setText("Defaults restored — press Save to apply.")

    def save(self) -> None:  # noqa: D401 - also used directly by tests
        data = self.values()
        for name, value in data.items():
            self.preferences.set(name, value)
        self._apply_theme(data["theme"])
        if callable(self.on_save):
            try:
                self.on_save(data)
            except Exception:
                pass
        self.result = data
        self.accept()

    def _apply_theme(self, mode: str) -> None:
        app = QApplication.instance()
        if app is None:
            return
        try:
            from suiteqt.theme import apply_theme
            apply_theme(app, mode=mode, settings=self.preferences.settings)
        except Exception:
            pass


__all__ = [
    "DEFAULTS", "THEME_CHOICES", "FONT_SCALE_CHOICES", "Preferences",
    "SettingsDialog", "pref_key",
]
