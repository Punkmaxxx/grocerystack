"""Keyboard-wedge barcode scanner burst detection (shared by scanner apps).

A standard HID scanner types the UPC digits very fast and finishes with Enter.
Detecting a rapid numeric burst ending in Return lets a scan be accepted no
matter which widget has focus — matching the Tk apps' global key handlers.
"""
from __future__ import annotations

import time
from typing import Callable

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTextEdit,
    QWidget,
)

def is_rapid_sequence(times: list[float], max_gap: float = 0.08) -> bool:
    """True when every keystroke followed the previous within ``max_gap`` s."""
    if len(times) < 2:
        return False
    return all(b - a <= max_gap for a, b in zip(times, times[1:]))


SKIP_WIDGETS = (QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextEdit)


class ScannerBurstFilter(QObject):
    """App-wide event filter for HID scanner bursts.

    ``on_scan(code)`` is called with the buffered digit string when a rapid
    burst (>=8 digits) ends with Enter/Return. ``is_blocked()`` lets the owner
    suppress bursts while modal dialogs are open.  Typing in editable text
    inputs / combos is ignored because those widgets handle their own input;
    a focused table still receives HID scanner bursts (matching Tk).
    """

    def __init__(self, on_scan: Callable[[str], None], is_blocked: Callable[[], bool] | None = None,
                 skip_types: tuple[type, ...] = SKIP_WIDGETS, parent=None):
        super().__init__(parent)
        self.on_scan = on_scan
        self.is_blocked = is_blocked or (lambda: False)
        self.skip_types = skip_types
        self._buf: list[str] = []
        self._times: list[float] = []

    def reset(self) -> None:
        self._buf, self._times = [], []

    # back-compat attribute names used by some apps/tests
    @property
    def buffer(self) -> list[str]:
        return self._buf

    def eventFilter(self, obj, event) -> bool:
        if event.type() != QEvent.Type.KeyPress:
            return False
        if self.is_blocked():
            return False
        from PySide6.QtWidgets import QApplication

        focus = QApplication.focusWidget()
        # Editable inputs handle their own typing. Check both the focused
        # widget and the event target so a momentarily-None focusWidget()
        # (inactive window / no window manager) can never make the burst
        # filter also record text typed into a line edit.
        if isinstance(focus, self.skip_types) or isinstance(obj, self.skip_types):
            return False
        # Real Qt keyboard input delivers the same key press twice to an
        # app-wide filter: first targeted at the QWindow (native) and then at
        # the focused QWidget (and possibly parent widgets on propagation).
        # Only handle the focused widget's copy, otherwise every scanner
        # digit is appended twice and scans become 24-digit doubled codes.
        # ``obj is None`` is a direct synthetic call used by tests.
        if obj is not None:
            if not isinstance(obj, QWidget):
                return False
            if isinstance(focus, QWidget) and obj is not focus:
                return False
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if len(self._buf) >= 8 and is_rapid_sequence(self._times):
                code = "".join(self._buf)
                self._buf, self._times = [], []
                self.on_scan(code)
            else:
                self._buf, self._times = [], []
            return False
        ch = event.text() or ""
        if ch:
            if ch.isdigit():
                now = time.monotonic()
                if self._times and now - self._times[-1] > 1.0:
                    self._buf, self._times = [], []
                self._buf.append(ch)
                self._times.append(now)
                if len(self._buf) > 24:
                    self._buf = self._buf[-24:]
                    self._times = self._times[-24:]
            elif ch.isalpha():
                self._buf, self._times = [], []
        return False


__all__ = ["is_rapid_sequence", "ScannerBurstFilter", "SKIP_WIDGETS"]
