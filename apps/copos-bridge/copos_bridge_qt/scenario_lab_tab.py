"""Scenario Lab desktop tab (read-only local what-if projection + export)."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QHeaderView, QLineEdit, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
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


class ScenarioLabTab(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.projection = None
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
            "Scenario Lab — read-only what-if projections combining Barcode Inventory stock, Spoilage Tracker lots/expiries, "
            "CoPOS sales velocity/prices and shared PLU aliases. Preview/export NEVER changes inventory quantities, Spoilage lots, "
            "CoPOS items, prices, movement or batches. This desktop tab previews/exports locally; saved shared scenarios and team "
            "compare live in the web CoPOS Bridge → Scenario Lab tab (migration 0028). CoPOS has no working inventory — it supplies "
            "sales velocity/prices only.", "muted", wrap=True))
        grid = QHBoxLayout()
        grid.addWidget(label("CoPOS SQLite:", "muted"))
        self.copos_edit = QLineEdit(str(getattr(app, "copos_db", "") or ql.dc.default_copos_db_path()))
        grid.addWidget(self.copos_edit, 1)
        grid.addWidget(label("Spoilage DB:", "muted"))
        self.spoilage_edit = QLineEdit(str(ql.dm.default_spoilage_store_path()))
        grid.addWidget(self.spoilage_edit, 1)
        cl.addLayout(grid)
        row = QHBoxLayout()
        def add_field(name, attr, default, width=60):
            row.addWidget(label(name, "muted"))
            edit = QLineEdit(str(default))
            edit.setMaximumWidth(width)
            setattr(self, attr, edit)
            row.addWidget(edit)
        add_field("Horizon days", "horizon_edit", 14)
        add_field("Demand %", "demand_edit", 0)
        add_field("SRP %", "price_edit", 0)
        add_field("Cost %", "cost_edit", 0)
        add_field("Shrink %", "shrink_edit", 0)
        row.addWidget(label("Category", "muted"))
        self.category_edit = QLineEdit()
        self.category_edit.setPlaceholderText("all")
        self.category_edit.setMaximumWidth(110)
        row.addWidget(self.category_edit)
        row.addWidget(label("Aisles", "muted"))
        self.aisles_edit = QLineEdit()
        self.aisles_edit.setPlaceholderText("all (comma slugs)")
        self.aisles_edit.setMaximumWidth(140)
        row.addWidget(self.aisles_edit)
        row.addStretch(1)
        row.addWidget(button("▶ Preview scenario", self._preview_clicked, "primary"))
        row.addWidget(button("Export JSON…", self._export_json_dialog))
        row.addWidget(button("Export CSV…", self._export_csv_dialog))
        cl.addLayout(row)
        self.summary = label("Scenario Lab: set levers and click Preview.", "subtitle", wrap=True)
        cl.addWidget(self.summary)
        self.meta = label("", "muted", wrap=True)
        cl.addWidget(self.meta)
        root.addWidget(cfg)

        cmp_card = panel()
        cml = QVBoxLayout(cmp_card)
        cml.setContentsMargins(8, 8, 8, 8)
        cml.addWidget(label("Baseline vs Scenario", "sectionTitle"))
        self.compare_table = QTableWidget()
        self.compare_table.setMaximumHeight(250)
        self.compare_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        cml.addWidget(self.compare_table)
        self.assumptions = label("", "muted", wrap=True)
        cml.addWidget(self.assumptions)
        root.addWidget(cmp_card)

        hi_card = panel()
        hl = QVBoxLayout(hi_card)
        hl.setContentsMargins(8, 8, 8, 8)
        hl.addWidget(label("Highlights & action candidates", "sectionTitle"))
        self.highlights = label("", "muted", wrap=True)
        self.highlights.setWordWrap(True)
        hl.addWidget(self.highlights)
        root.addWidget(hi_card)

        rows_card = panel()
        rl = QVBoxLayout(rows_card)
        rl.setContentsMargins(8, 8, 8, 8)
        rl.addWidget(label("Item projections", "sectionTitle"))
        self.table = QTableWidget()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        rl.addWidget(self.table)
        root.addWidget(rows_card, 1)

    def params_from_fields(self):
        def f(edit, default=0):
            txt = (edit.text() or "").strip()
            if not txt:
                return default
            try:
                return float(txt)
            except ValueError:
                return default
        aisles = [x.strip().lower() for x in (self.aisles_edit.text() or "").split(",") if x.strip()]
        return ql.sl.normalize_params({
            "horizon_days": f(self.horizon_edit, 14),
            "demand_change_pct": f(self.demand_edit, 0),
            "price_change_pct": f(self.price_edit, 0),
            "cost_change_pct": f(self.cost_edit, 0),
            "shrink_change_pct": f(self.shrink_edit, 0),
            "category": (self.category_edit.text() or "").strip(),
            "db_slugs": aisles,
        })

    def preview(self, catalog=None, copos_db=None, spoilage_path=None, mapping=None,
                params=None, today=None, limit=120):
        app = self.app
        catalog = catalog if catalog is not None else ql.tr.load_local_catalog(app.barcode_dir)
        copos_db = copos_db or self.copos_edit.text().strip() or getattr(app, "copos_db", "")
        spoilage_path = spoilage_path if spoilage_path is not None else self.spoilage_edit.text().strip()
        mapping = mapping if mapping is not None else getattr(app, "mapping", None)
        p = ql.sl.normalize_params(params if params is not None else self.params_from_fields())
        self.projection = ql.sl.build_from_sources(
            catalog, copos_db, spoilage_path or None, params=p, today=today, limit=limit, mapping=mapping)
        self.render()
        app.log(f"Scenario Lab preview: {self.projection['params_text']} — Δ gross ${self.projection['delta']['gross_profit']:+.2f} (read-only)")
        return self.projection

    def _preview_clicked(self):
        try:
            self.preview()
        except Exception as exc:  # noqa: BLE001
            self.app.log(f"ERROR Scenario Lab preview: {exc}")
            self.meta.setText(str(exc))

    def render(self):
        p = self.projection or {}
        b = p.get("baseline") or {}
        s = p.get("scenario") or {}
        d = p.get("delta") or {}
        self.meta.setText(f"{p.get('params_text', '')} · {p.get('assumptions', '')}")
        self.summary.setText(
            f"Baseline: rev ${b.get('revenue', 0):,.2f} · gross ${b.get('gross_profit', 0):,.2f} ({b.get('margin_pct', 0)}%) · "
            f"spoilage {b.get('spoilage_units', 0)} u · stockout {b.get('stockout_units', 0)} u   →   "
            f"Scenario: rev ${s.get('revenue', 0):,.2f} · gross ${s.get('gross_profit', 0):,.2f} ({s.get('margin_pct', 0)}%) · "
            f"spoilage {s.get('spoilage_units', 0)} u · stockout {s.get('stockout_units', 0)} u · reorder {s.get('reorder_units', 0)} u   "
            f"| Δ gross ${d.get('gross_profit', 0):+,.2f} · Δ rev ${d.get('revenue', 0):+,.2f} · Δ spoilage {d.get('spoilage_units', 0):+g} u"
            f"   ({p.get('rows_total', 0)} item(s))")
        metrics = [
            ("Units", "units", ""), ("Revenue", "revenue", "$"), ("COGS", "cogs", "$"),
            ("Gross profit", "gross_profit", "$"), ("Margin %", "margin_pct", "ppt"),
            ("Spoilage units", "spoilage_units", "u"), ("Spoilage cost value", "spoilage_cost_value", "$"),
            ("Stockout units", "stockout_units", "u"), ("Ending stock", "ending_stock", "u"),
            ("Reorder units", "reorder_units", "u"),
        ]
        rows = []
        for label_, key, unit in metrics:
            bv, sv, dv = b.get(key, 0) or 0, s.get(key, 0) or 0, d.get(key, 0) or 0
            fmt = (lambda v: f"${float(v):.2f}") if unit == "$" else ((lambda v: f"{float(v):.1f}%") if unit == "ppt" else (lambda v: f"{float(v):g}"))
            pct = d.get(f"{key}_pct")
            rows.append([label_, fmt(bv), fmt(sv), f"{float(dv):+g}", "—" if pct is None else f"{float(pct):+g}%"])
        _set_table(self.compare_table, ["Metric", "Baseline", "Scenario", "Δ", "Δ %"], rows)
        h = p.get("highlights") or {}
        lines = []
        for title, key, metric in (
            ("Profit up", "profit_up", lambda r: f"ΔGP ${r['delta_gross_profit']:+.2f}"),
            ("Profit down", "profit_down", lambda r: f"ΔGP ${r['delta_gross_profit']:+.2f}"),
            ("Spoilage risk", "spoilage_risks", lambda r: f"{r['scenario_spoilage']} u / ${r['scenario_spoilage'] * r['scenario_cost']:.2f}"),
            ("Stockout risk", "stockout_risks", lambda r: f"{r['stockout_units']} u short"),
            ("Reorder", "reorder", lambda r: f"order {r['reorder_qty']} u"),
        ):
            for r in (h.get(key) or [])[:5]:
                lines.append(f"{title}: {r['description'][:60]} · {r.get('db_slug') or '—'} · {metric(r)}")
        self.highlights.setText("\n".join(lines) if lines else "No highlighted action candidates for this scenario.")
        rowlist = []
        for r in p.get("rows") or []:
            rowlist.append([
                r.get("description", ""), r.get("upc", ""), r.get("db_slug", ""), r.get("category", ""),
                r.get("on_hand"), r.get("daily_rate"), f"{r.get('baseline_units')} → {r.get('scenario_units')}",
                f"${r.get('baseline_revenue', 0):.2f} → ${r.get('scenario_revenue', 0):.2f}",
                f"${r.get('baseline_gross_profit', 0):.2f} → ${r.get('scenario_gross_profit', 0):.2f}",
                f"{r.get('baseline_spoilage')} → {r.get('scenario_spoilage')}",
                r.get("stockout_units"), r.get("reorder_qty"), r.get("ending_stock"),
                f"${r.get('srp', 0):.2f} → ${r.get('scenario_srp', 0):.2f}",
                r.get("earliest_expiry", ""),
            ])
        _set_table(self.table,
                   ["Item", "UPC", "Aisle", "Category", "On hand", "Rate/d", "Units B→S", "Revenue B→S",
                    "Gross B→S", "Spoilage B→S", "Stockout", "Reorder", "Ending", "SRP B→S", "Expiry"],
                   rowlist)
        return p

    def export_json(self, path=None):
        if self.projection is None:
            self.preview()
        out = path or os.path.join(os.getcwd(), "scenario-lab-projection.json")
        info = ql.sl.export_projection_json(self.projection, out)
        self.app.log(f"Wrote scenario projection JSON {info['file']} ({info['rows']} row(s))")
        return info

    def _export_json_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export scenario projection JSON",
                                              os.path.join(os.getcwd(), "scenario-lab-projection.json"),
                                              "JSON files (*.json);;All files (*)")
        if path:
            return self.export_json(path)

    def export_csv(self, path=None):
        if self.projection is None:
            self.preview()
        out = path or os.path.join(os.getcwd(), "scenario-lab-rows.csv")
        info = ql.sl.export_rows_csv(self.projection, out)
        self.app.log(f"Wrote scenario rows CSV {info['file']} ({info['rows']} row(s))")
        return info

    def _export_csv_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export scenario rows CSV",
                                              os.path.join(os.getcwd(), "scenario-lab-rows.csv"),
                                              "CSV files (*.csv);;All files (*)")
        if path:
            return self.export_csv(path)
