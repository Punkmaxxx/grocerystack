"""Shared QSettings helpers for window geometry and lightweight UI state.

Persistence is skipped under ``offscreen``/``minimal`` Qt platforms unless
``SUITEQT_PERSIST_UI=1`` so tests never touch the real user's settings.
Pass an explicit ``QSettings`` instance in tests, or point
``SUITEQT_SETTINGS_PATH`` at a temporary INI file.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QEvent, QObject, QSettings
from PySide6.QtWidgets import QApplication, QMainWindow


def ui_settings(settings: QSettings | None = None) -> QSettings | None:
    """Return shared UI QSettings, or ``None`` when persistence is disabled."""
    if settings is not None:
        return settings
    backend = QApplication.platformName() if QApplication.instance() else ""
    persist_ok = (os.environ.get("SUITEQT_PERSIST_UI") == "1"
                  or backend not in ("offscreen", "minimal", ""))
    if not persist_ok:
        return None
    path = os.environ.get("SUITEQT_SETTINGS_PATH")
    if path:
        return QSettings(path, QSettings.Format.IniFormat)
    return QSettings("GrocerySuite", "GrocerySuite")


class WindowState(QObject):
    """Save/restore a window's geometry and state plus arbitrary UI prefs.

    Usage::

        self.ui_state = WindowState(self, "inventory")
        saved_sort = self.ui_state.value("sort_col")
        self.ui_state.set_value("sort_col", "title")
    """

    def __init__(self, window, key: str, settings: QSettings | None = None,
                 restore: bool = True):
        super().__init__(window)
        self.window = window
        self.key = str(key)
        self.settings = ui_settings(settings)
        self._restored = False
        if self.settings is not None and restore:
            self._restored = self.restore()
        window.installEventFilter(self)

    def _storage_key(self, name: str = "") -> str:
        suffix = f"/{name}" if name else ""
        return f"ui/{self.key}{suffix}"

    def restore(self) -> bool:
        if self.settings is None:
            return False
        restored = False
        geo = self.settings.value(self._storage_key("geometry"))
        if geo is not None:
            try:
                restored = bool(self.window.restoreGeometry(geo)) or restored
            except (TypeError, RuntimeError):
                pass
        if isinstance(self.window, QMainWindow):
            state = self.settings.value(self._storage_key("windowState"))
            if state is not None:
                try:
                    restored = bool(self.window.restoreState(state)) or restored
                except (TypeError, RuntimeError):
                    pass
        return restored

    def save(self) -> None:
        if self.settings is None:
            return
        try:
            self.settings.setValue(self._storage_key("geometry"),
                                   self.window.saveGeometry())
            if isinstance(self.window, QMainWindow):
                self.settings.setValue(self._storage_key("windowState"),
                                       self.window.saveState())
            self.settings.sync()
        except (RuntimeError, TypeError):
            pass

    def value(self, name: str, default=None, type=None):
        if self.settings is None:
            return default
        try:
            if type is not None:
                return self.settings.value(self._storage_key(name), default,
                                           type=type)
            return self.settings.value(self._storage_key(name), default)
        except (TypeError, ValueError):
            return default

    def set_value(self, name: str, value) -> None:
        if self.settings is None:
            return
        try:
            self.settings.setValue(self._storage_key(name), value)
        except (RuntimeError, TypeError):
            pass

    def clear(self) -> None:
        if self.settings is None:
            return
        for name in ("geometry", "windowState"):
            try:
                self.settings.remove(self._storage_key(name))
            except RuntimeError:
                pass
        self.settings.sync()

    def eventFilter(self, obj, event):  # noqa: N802 - Qt API
        try:
            if obj is getattr(self, "window", None) and event.type() == QEvent.Type.Close:
                self.save()
        except (RuntimeError, AttributeError):
            pass
        return super().eventFilter(obj, event)


__all__ = ["ui_settings", "WindowState"]
