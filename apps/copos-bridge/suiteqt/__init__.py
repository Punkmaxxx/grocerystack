"""SuiteQt — shared PySide6 UI framework for the Grocery Suite desktop ports.

Modules:
    theme    — light macOS-inspired palette + QSS (matches the Tk apps' MAC palette)
    models   — generic ListTableModel, Column spec, sorting + table helpers
    widgets  — labels/buttons/log panel/pill delegate/cards
    scan.py  — keyboard-wedge barcode burst detection
    dialogs  — BaseDialog + shared dialog helpers (PromptDialog, TextReportDialog)
    workers  — FunctionWorker/start_worker QThread helper for background work
    upstream — locate + import the unchanged upstream data/logic repos
"""
from __future__ import annotations

__version__ = "0.1.0"
