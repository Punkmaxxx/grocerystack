"""Unified Operations Ledger desktop tab (local bridge audit preview + export)."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLineEdit, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from suiteqt.widgets import button, label
from qt_widgets import panel
import qt_logic as ql
from store import BridgeStore


def _set_table(table: QTableWidget, headers: list[str], rows: list[list]) -> None:
    table.clear()
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setRowCount(len(rows))
    for r, values in enumerate(rows):
        for c, value in enumerate(values):
            item = QTableWidgetItem("" if value is None else str(value))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(r, c, item)
    table.resizeColumnsToContents()


class OpsLedgerTab(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.result = None
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)
        cfg = panel()
        cl = QVBoxLayout(cfg)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.addWidget(label(
            "Unified Operations Ledger — one chronological, idempotent audit trail across the suite. "
            "The full cross-system ledger (inventory/spoilage/bridge/CoPOS/price/movement/workflow/inbox/registry) "
            "is in the web CoPOS Bridge → Ops Ledger tab via /api/ops-ledger (sync existing logs, filter by "
            "date/category/source/aisle/outcome/search, CSV/JSON export, and /api/ops-ledger/record for explicit "
            "desktop/API events). This desktop tab previews the local bridge staging audit_log (export/import apply, "
            "daily movement, counts reconciliation, price sync, amend) with category/search filters and JSON/CSV export. "
            "Barcode Inventory owns real-world counts; CoPOS has no working inventory.", "muted", wrap=True))
        row = QHBoxLayout()
        row.addWidget(label("Category", "muted"))
        self.category_combo = QComboBox()
        self.category_combo.addItems(["all", "bridge", "pricing", "counts", "movement", "copos", "other"])
        self.category_combo.currentTextChanged.connect(self._filter_changed)
        row.addWidget(self.category_combo)
        row.addWidget(label("Search", "muted"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("detail / target / action")
        self.search_edit.setMaximumWidth(240)
        self.search_edit.textChanged.connect(self._filter_changed)
        row.addWidget(self.search_edit)
        row.addWidget(button("Refresh", self.refresh, "primary"))
        row.addStretch(1)
        row.addWidget(button("Export JSON…", self._export_json_dialog))
        row.addWidget(button("Export CSV…", self._export_csv_dialog))
        cl.addLayout(row)
        self.summary = label("Ops Ledger: not refreshed yet.", "subtitle", wrap=True)
        cl.addWidget(self.summary)
        self.status = label("", "muted", wrap=True)
        cl.addWidget(self.status)
        root.addWidget(cfg)
        card = panel()
        tl = QVBoxLayout(card)
        tl.setContentsMargins(8, 8, 8, 8)
        self.table = QTableWidget()
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels(["When", "Category", "Action", "Target / entity", "Detail", "Source ref"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        tl.addWidget(self.table)
        root.addWidget(card, 1)

    def refresh(self, store_path=None, category=None, search=None):
        path = store_path or getattr(self.app, "store_path", "")
        store = BridgeStore(path)
        try:
            result = ql.ol.build_local_ledger(
                store, limit=500,
                category=category if category is not None else self.category_combo.currentText(),
                search=search if search is not None else self.search_edit.text())
        finally:
            store.close()
        self.result = result
        self.status.setText("Local desktop preview — full cross-system ledger is in the web Ops Ledger tab.")
        self.render()
        self.app.log(f"Ops Ledger refreshed: {result['summary']['total']} local event(s)")
        return result

    def _filter_changed(self, *_):
        if self.result is not None:
            self.refresh()

    def render(self):
        result = self.result or {"entries": [], "summary": {}}
        s = result.get("summary") or {}
        self.summary.setText(
            f"{s.get('total', 0)} event(s) · categories: " +
            (", ".join(f"{k}={v}" for k, v in (s.get("by_category") or {}).items()) or "none") +
            f" · earliest {s.get('earliest', '') or '—'} · latest {s.get('latest', '') or '—'}")
        entries = result.get("entries") or []
        _set_table(self.table,
                   ["When", "Category", "Action", "Target / entity", "Detail", "Source ref"],
                   [[e.get("occurred_at"), e.get("category"), e.get("action"), e.get("entity_key"),
                     e.get("detail"), e.get("source_ref")] for e in entries])
        return entries

    def export_json(self, path=None):
        if self.result is None:
            self.refresh()
        out = path or os.path.join(os.getcwd(), "ops-ledger-desktop.json")
        info = ql.ol.export_ledger_json(self.result, out)
        self.status.setText(f"Wrote ops ledger JSON {info['file']} ({info['entries']} event(s))")
        self.app.log(self.status.text())
        return info

    def _export_json_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export ops ledger JSON",
                                              os.path.join(os.getcwd(), "ops-ledger-desktop.json"),
                                              "JSON files (*.json);;All files (*)")
        if path:
            return self.export_json(path)

    def export_csv(self, path=None):
        if self.result is None:
            self.refresh()
        out = path or os.path.join(os.getcwd(), "ops-ledger-desktop.csv")
        info = ql.ol.export_ledger_csv(self.result, out)
        self.status.setText(f"Wrote ops ledger CSV {info['file']} ({info['entries']} event(s))")
        self.app.log(self.status.text())
        return info

    def _export_csv_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export ops ledger CSV",
                                              os.path.join(os.getcwd(), "ops-ledger-desktop.csv"),
                                              "CSV files (*.csv);;All files (*)")
        if path:
            return self.export_csv(path)
