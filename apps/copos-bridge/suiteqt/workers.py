"""Tiny QThread helper for background work (email/sync/export) with UI-safe signals."""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QThread, Signal


class FunctionWorker(QThread):
    """Run ``fn(*args, **kwargs)`` off the UI thread; emit done(result) or failed(msg)."""

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable[..., Any], *args, parent=None, **kwargs):
        super().__init__(parent)
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self):  # noqa: D401 - QThread entry
        try:
            result = self._fn(*self._args, **self._kwargs)
        except Exception as exc:  # deliver the message to the UI thread
            self.failed.emit(str(exc))
            return
        self.done.emit(result)


def start_worker(owner: Any, fn: Callable[..., Any], on_done=None, on_error=None,
                 *args, **kwargs) -> FunctionWorker:
    """Start a :class:`FunctionWorker` parented/kept on ``owner``.

    ``owner._workers`` keeps a reference until the thread finishes so Qt does
    not garbage-collect it mid-run.  Callbacks run on the owner's thread via
    queued signals (delivered when the event loop spins / processEvents runs).
    """
    worker = FunctionWorker(fn, *args, parent=owner, **kwargs)
    if on_done is not None:
        worker.done.connect(on_done)
    if on_error is not None:
        worker.failed.connect(on_error)
    workers = getattr(owner, "_workers", None)
    if workers is None:
        workers = []
        setattr(owner, "_workers", workers)
    workers.append(worker)

    def _cleanup():
        try:
            workers.remove(worker)
        except ValueError:
            pass

    worker.finished.connect(_cleanup)
    worker.start()
    return worker


__all__ = ["FunctionWorker", "start_worker"]
