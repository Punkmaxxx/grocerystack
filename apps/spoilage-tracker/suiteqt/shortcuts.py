"""Shared keyboard helpers: search focus/refresh/clear and power shortcuts."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QPlainTextEdit, QTextEdit


def _text_input_focused() -> bool:
    widget = QApplication.focusWidget() if QApplication.instance() else None
    return isinstance(widget, (QLineEdit, QComboBox, QPlainTextEdit, QTextEdit))


def add_shortcut(window, sequence: str, callback, name: str | None = None,
                 allow_in_text: bool = False):
    """Register a window-scoped QShortcut and keep it on the window.

    Single-key / undo shortcuts ignore presses while a text field has focus so
    typing, scanning and inline editing keep normal editing behaviour.
    """
    def run():
        if not allow_in_text and _text_input_focused():
            return
        callback()

    sc = QShortcut(QKeySequence(sequence), window)
    sc.setContext(Qt.ShortcutContext.WindowShortcut)
    sc.activated.connect(run)
    key = name or sequence
    bucket = getattr(window, "_suite_shortcuts", None)
    if bucket is None:
        bucket = {}
        window._suite_shortcuts = bucket
    old = bucket.get(key)
    if old is not None:
        try:
            old.setEnabled(False)
            old.deleteLater()
        except RuntimeError:
            pass
    bucket[key] = sc
    return sc


class _EscClearSearch(QObject):
    def __init__(self, search_edit, clear=None):
        super().__init__(search_edit)
        self.search_edit = search_edit
        self.clear = clear

    def eventFilter(self, obj, event):  # noqa: N802 - Qt API
        if (obj is self.search_edit
                and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape):
            if self.search_edit.text():
                self.search_edit.clear()
            if callable(self.clear):
                self.clear()
            return True
        return False


def install_search_shortcuts(window, search_edit, refresh=None, clear=None,
                             add_keys: bool = True):
    """Ctrl+F focus/select search, F5 refresh, Esc clears while search focused.

    Pass ``add_keys=False`` to only install the Esc-clear filter when the
    window already owns persistent Ctrl+F/F5 shortcuts.
    """
    def focus_search():
        if search_edit is None:
            return
        try:
            search_edit.setFocus()
            search_edit.selectAll()
        except RuntimeError:
            pass

    shortcuts = []
    if window is not None and add_keys:
        shortcuts.append(add_shortcut(window, "Ctrl+F", focus_search, "search", allow_in_text=True))
        if refresh is not None:
            shortcuts.append(add_shortcut(window, "F5", refresh, "refresh", allow_in_text=True))
        window._focus_search = focus_search
    if search_edit is not None:
        esc_filter = _EscClearSearch(search_edit, clear=clear)
        search_edit.installEventFilter(esc_filter)
        if window is not None:
            window._search_esc_filter = esc_filter
    return shortcuts


DEFAULT_SHORTCUTS = [
    ("Ctrl+F", "Focus search"),
    ("Esc", "Clear the focused search box"),
    ("F5", "Refresh list"),
    ("F2", "Edit / details selected row"),
    ("Delete", "Delete selected row(s) (confirms)"),
    ("Ctrl+Z", "Undo history"),
    ("Ctrl+E", "Export CSV"),
    ("Ctrl+,", "Open Settings"),
]


def shortcut_help_text(extra: list[tuple[str, str]] | None = None) -> str:
    """Plain-text keyboard cheat sheet for Help → Keyboard shortcuts."""
    rows = list(DEFAULT_SHORTCUTS) + list(extra or [])
    width = max((len(k) for k, _ in rows), default=8) + 3
    lines = ["Keyboard shortcuts", "=" * 18, ""]
    lines += [f"{key:<{width}}{desc}" for key, desc in rows]
    lines.append("")
    lines.append("Single-key shortcuts and Ctrl+Z are ignored while a text "
                 "field has focus so typing and scanning stay normal.")
    return "\n".join(lines)


__all__ = ["DEFAULT_SHORTCUTS", "add_shortcut", "install_search_shortcuts",
           "shortcut_help_text"]
