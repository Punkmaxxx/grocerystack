"""Data-Quality Work Inbox tab for the PySide6 CoPOS Bridge (local preview)."""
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


class WorkInboxTab(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.result = None
        self._build_ui()

    def _build_ui(self):
        app = self.app
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)
        cfg = panel()
        cl = QVBoxLayout(cfg)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.addWidget(label(
            "Data-Quality Work Inbox — findings from the 10.10 App ↔ CoPOS catalog audit, "
            "Barcode Inventory metadata/duplicates/negative stock, Spoilage Tracker parity/expired lots, "
            "Sell-By Risk, expired CoPOS sale windows and shared mapping-registry gaps. "
            "Preview locally here; push findings as idempotent tasks into the shared workflow inbox "
            "from the web CoPOS Bridge Work Inbox tab (assignee, priority, done-state respected). "
            "Barcode Inventory owns real-world counts; CoPOS has no working inventory.", "muted", wrap=True))
        grid = QHBoxLayout()
        grid.addWidget(label("CoPOS SQLite:", "muted"))
        self.copos_edit = QLineEdit(str(getattr(app, "copos_db", "") or ql.dc.default_copos_db_path()))
        grid.addWidget(self.copos_edit, 1)
        grid.addWidget(label("Spoilage DB:", "muted"))
        self.spoilage_edit = QLineEdit(str(ql.dm.default_spoilage_store_path()))
        grid.addWidget(self.spoilage_edit, 1)
        cl.addLayout(grid)
        row = QHBoxLayout()
        row.addWidget(button("Refresh findings", self.refresh, "primary"))
        row.addWidget(label("Severity", "muted"))
        self.severity_combo = QComboBox()
        self.severity_combo.addItems(["all", "urgent", "high", "medium", "low"])
        self.severity_combo.currentTextChanged.connect(self.render)
        row.addWidget(self.severity_combo)
        row.addWidget(label("Kind", "muted"))
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("all")
        self.kind_combo.currentTextChanged.connect(self.render)
        row.addWidget(self.kind_combo)
        row.addStretch(1)
        row.addWidget(button("Export JSON…", self._export_json_dialog))
        row.addWidget(button("Export CSV…", self._export_csv_dialog))
        cl.addLayout(row)
        self.summary = label("Work Inbox: not refreshed yet.", "subtitle", wrap=True)
        cl.addWidget(self.summary)
        self.status = label("", "muted", wrap=True)
        cl.addWidget(self.status)
        root.addWidget(cfg)
        tbl_card = panel()
        tl = QVBoxLayout(tbl_card)
        tl.setContentsMargins(8, 8, 8, 8)
        self.table = QTableWidget()
        self.table.setColumnCount(9)
        self.table.setHorizontalHeaderLabels(
            ["Severity", "Kind", "Title", "Detail", "Suggestion", "Aisle", "Code", "Task type", "Source"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        tl.addWidget(self.table)
        root.addWidget(tbl_card, 1)

    def refresh(self, catalog=None, copos_db=None, spoilage_path=None, mapping=None, today=None):
        app = self.app
        catalog = catalog if catalog is not None else ql.tr.load_local_catalog(app.barcode_dir)
        copos_db = copos_db or self.copos_edit.text().strip() or getattr(app, "copos_db", "")
        spoilage_path = spoilage_path if spoilage_path is not None else self.spoilage_edit.text().strip()
        mapping = mapping if mapping is not None else getattr(app, "mapping", None)
        self.result = ql.dq.build_from_sources(
            catalog, copos_db, spoilage_path or None, today=today, limit=500, mapping=mapping)
        self.status.setText(f"Local preview only — {len(self.result.get('findings') or [])} finding(s) generated. "
                            "Use the web Work Inbox to push tasks into the shared workflow inbox.")
        app.log(f"Work Inbox findings refreshed: {self.result.get('summary', {}).get('total', 0)} finding(s)")
        self._update_kinds()
        self.render()
        return self.result

    def _update_kinds(self):
        cur = self.kind_combo.currentText() or "all"
        kinds = sorted((self.result or {}).get("summary", {}).get("by_kind", {}).keys())
        self.kind_combo.blockSignals(True)
        self.kind_combo.clear()
        self.kind_combo.addItem("all")
        for k in kinds:
            self.kind_combo.addItem(k)
        idx = self.kind_combo.findText(cur)
        self.kind_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.kind_combo.blockSignals(False)

    def filtered_findings(self):
        result = self.result or {"findings": []}
        sev = self.severity_combo.currentText()
        kind = self.kind_combo.currentText()
        rows = result.get("findings") or []
        if sev and sev != "all":
            rows = [f for f in rows if f.get("severity") == sev]
        if kind and kind != "all":
            rows = [f for f in rows if f.get("kind") == kind]
        return rows

    def render(self):
        result = self.result or {"findings": [], "summary": {}}
        s = result.get("summary") or {}
        sev = s.get("by_severity") or {}
        self.summary.setText(
            f"{s.get('total', 0)} finding(s)" + (f" (truncated from {s.get('total_before_limit')})" if s.get("truncated") else "") +
            f" · urgent {sev.get('urgent', 0)} · high {sev.get('high', 0)} · medium {sev.get('medium', 0)} · low {sev.get('low', 0)}"
            f" · generated {result.get('generated_at', '')}")
        rows = self.filtered_findings()
        _set_table(self.table,
                   ["Severity", "Kind", "Title", "Detail", "Suggestion", "Aisle", "Code", "Task type", "Source"],
                   [[f.get("severity"), f.get("kind"), f.get("title"), f.get("detail"), f.get("suggestion"),
                     f.get("db_slug"), f.get("upc") or f.get("item_code"), f.get("task_type"),
                     f"{f.get('source_system', '')} / {f.get('source_ref', '')}"] for f in rows])
        return rows

    def export_json(self, path=None):
        if self.result is None:
            self.refresh()
        out = path or os.path.join(os.getcwd(), "data-quality-work-inbox.json")
        info = ql.dq.export_findings_json(self.result, out)
        self.status.setText(f"Wrote work inbox JSON {info['file']} ({info['findings']} finding(s))")
        self.app.log(self.status.text())
        return info

    def _export_json_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export work inbox JSON",
                                              os.path.join(os.getcwd(), "data-quality-work-inbox.json"),
                                              "JSON files (*.json);;All files (*)")
        if path:
            return self.export_json(path)

    def export_csv(self, path=None):
        if self.result is None:
            self.refresh()
        out = path or os.path.join(os.getcwd(), "data-quality-work-inbox.csv")
        info = ql.dq.export_findings_csv(self.result, out)
        self.status.setText(f"Wrote work inbox CSV {info['file']} ({info['findings']} finding(s))")
        self.app.log(self.status.text())
        return info

    def _export_csv_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export work inbox CSV",
                                              os.path.join(os.getcwd(), "data-quality-work-inbox.csv"),
                                              "CSV files (*.csv);;All files (*)")
        if path:
            return self.export_csv(path)
