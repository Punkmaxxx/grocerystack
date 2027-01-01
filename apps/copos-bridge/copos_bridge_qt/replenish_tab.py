"""Replenishment & par suggestions desktop tab (read-only local preview + export)."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLineEdit,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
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


class ReplenishTab(QWidget):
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
            "Replenishment & Par Suggestions — read-only recommendations combining Barcode Inventory stock, Spoilage Tracker "
            "lots/expiries, and CoPOS sales/movement velocity and prices (via copos bridge/simulator) plus shared PLU aliases. "
            "When no sales velocity exists it falls back to explicit inventory-only thresholds (par 6u / floor 2u, low confidence). "
            "Suggestions NEVER change stock, orders, prices, CoPOS data or batches; review/export per vendor. Negative stock is "
            "flagged count-first. CoPOS has no working inventory; Barcode Inventory owns real-world counts. Shared multi-user "
            "replenishment UI lives in the web CoPOS Bridge → Replenish tab.", "muted", wrap=True))
        grid = QHBoxLayout()
        grid.addWidget(label("CoPOS SQLite:", "muted"))
        self.copos_edit = QLineEdit(str(getattr(app, "copos_db", "") or ql.dc.default_copos_db_path()))
        grid.addWidget(self.copos_edit, 1)
        grid.addWidget(label("Spoilage DB:", "muted"))
        self.spoilage_edit = QLineEdit(str(ql.dm.default_spoilage_store_path()))
        grid.addWidget(self.spoilage_edit, 1)
        cl.addLayout(grid)
        row = QHBoxLayout()
        def add_field(name, attr, default, width=55):
            row.addWidget(label(name, "muted"))
            e = QLineEdit(str(default))
            e.setMaximumWidth(width)
            setattr(self, attr, e)
            row.addWidget(e)
        add_field("Lead d", "lead_edit", 3)
        add_field("Safety d", "safety_edit", 3)
        add_field("Par days", "par_edit", 10)
        add_field("Fallback par", "fb_par_edit", 6)
        add_field("Fallback floor", "fb_floor_edit", 2)
        row.addWidget(label("Category", "muted"))
        self.category_edit = QLineEdit(); self.category_edit.setPlaceholderText("all"); self.category_edit.setMaximumWidth(100)
        row.addWidget(self.category_edit)
        row.addWidget(label("Vendor", "muted"))
        self.vendor_edit = QLineEdit(); self.vendor_edit.setPlaceholderText("all"); self.vendor_edit.setMaximumWidth(110)
        row.addWidget(self.vendor_edit)
        row.addWidget(label("Aisles", "muted"))
        self.aisles_edit = QLineEdit(); self.aisles_edit.setPlaceholderText("all (comma slugs)"); self.aisles_edit.setMaximumWidth(120)
        row.addWidget(self.aisles_edit)
        row.addStretch(1)
        row.addWidget(button("↻ Suggest replenishment", self._preview_clicked, "primary"))
        row.addWidget(button("Export JSON…", self._export_json_dialog))
        row.addWidget(button("Export CSV…", self._export_csv_dialog))
        cl.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(label("Status", "muted"))
        self.status_combo = QComboBox()
        self.status_combo.addItems(["all", "order_now", "count_first", "watch", "overstock", "no_order"])
        self.status_combo.currentTextChanged.connect(self.render)
        row2.addWidget(self.status_combo)
        self.hide_no_check = QCheckBox("Hide no-order/overstock")
        self.hide_no_check.setChecked(False)
        self.hide_no_check.stateChanged.connect(self.render)
        row2.addWidget(self.hide_no_check)
        row2.addStretch(1)
        cl.addLayout(row2)
        self.summary = label("Replenish: set parameters and click Suggest.", "subtitle", wrap=True)
        cl.addWidget(self.summary)
        self.meta = label("", "muted", wrap=True)
        cl.addWidget(self.meta)
        root.addWidget(cfg)

        vend_card = panel()
        vl = QVBoxLayout(vend_card)
        vl.setContentsMargins(8, 8, 8, 8)
        vl.addWidget(label("Order by vendor", "sectionTitle"))
        self.vendor_table = QTableWidget()
        self.vendor_table.setMaximumHeight(160)
        vl.addWidget(self.vendor_table)
        root.addWidget(vend_card)

        rows_card = panel()
        rl = QVBoxLayout(rows_card)
        rl.setContentsMargins(8, 8, 8, 8)
        rl.addWidget(label("Item replenishment suggestions", "sectionTitle"))
        self.table = QTableWidget()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        rl.addWidget(self.table)
        root.addWidget(rows_card, 1)

    def params_from_fields(self):
        def f(edit, default=0):
            txt = (edit.text() or "").strip()
            try:
                return float(txt) if txt else default
            except ValueError:
                return default
        aisles = [x.strip().lower() for x in (self.aisles_edit.text() or "").split(",") if x.strip()]
        return ql.rp.normalize_params({
            "lead_days": f(self.lead_edit, 3), "safety_days": f(self.safety_edit, 3),
            "par_days": f(self.par_edit, 10), "fallback_par_units": f(self.fb_par_edit, 6),
            "fallback_reorder_floor": f(self.fb_floor_edit, 2),
            "category": (self.category_edit.text() or "").strip(),
            "vendor": (self.vendor_edit.text() or "").strip(), "db_slugs": aisles,
        })

    def preview(self, catalog=None, copos_db=None, spoilage_path=None, mapping=None,
                params=None, today=None, limit=300, store=None):
        app = self.app
        catalog = catalog if catalog is not None else ql.tr.load_local_catalog(app.barcode_dir)
        copos_db = copos_db or self.copos_edit.text().strip() or getattr(app, "copos_db", "")
        spoilage_path = spoilage_path if spoilage_path is not None else self.spoilage_edit.text().strip()
        mapping = mapping if mapping is not None else getattr(app, "mapping", None)
        p = ql.rp.normalize_params(params if params is not None else self.params_from_fields())
        opened = None
        if store is None:
            try:
                if os.path.isfile(getattr(app, "store_path", "")):
                    opened = BridgeStore(app.store_path)
                    store = opened
            except Exception:
                store = None
        try:
            self.result = ql.rp.build_from_sources(
                catalog, copos_db, spoilage_path or None, params=p, today=today,
                limit=limit, mapping=mapping, store=store)
        finally:
            if opened is not None:
                opened.close()
        self.render()
        s = self.result["summary"]
        app.log(f"Replenishment suggestions: {self.result['params_text']} — {s['order_lines']} order line(s), "
                f"{s['order_units']} unit(s), ${s['estimated_order_cost']:.2f} est (read-only)")
        return self.result

    def _preview_clicked(self):
        try:
            self.preview()
        except Exception as exc:  # noqa: BLE001
            self.app.log(f"ERROR replenishment: {exc}")
            self.meta.setText(str(exc))

    def render(self):
        res = self.result or {}
        s = res.get("summary") or {}
        st = s.get("by_status") or {}
        self.summary.setText(
            f"Order lines {s.get('order_lines', 0)} · order units {s.get('order_units', 0)} · "
            f"est cost ${float(s.get('estimated_order_cost', 0)):,.2f} · vendors to order {s.get('vendors_with_orders', 0)} · "
            f"urgent {s.get('by_priority', {}).get('urgent', 0)} / high {s.get('by_priority', {}).get('high', 0)} · "
            f"order now {st.get('order_now', 0)} · count first {st.get('count_first', 0)} · watch {st.get('watch', 0)} · "
            f"no-order/overstock {(st.get('no_order', 0) + st.get('overstock', 0))} · "
            f"inventory-only fallback {(s.get('by_velocity_source') or {}).get('inventory_only_fallback', 0)} · "
            f"items {s.get('items_in_scope', 0)}")
        src = res.get("sources") or {}
        self.meta.setText(f"Model {res.get('model_version', 'par-v1')} · {res.get('params_text', '')} · {res.get('assumptions', '')}")
        vendors = [v for v in (res.get("vendors") or []) if v.get("order_lines")]
        _set_table(self.vendor_table, ["Vendor", "Order lines", "Order units", "Est cost", "Items"],
                   [[v["name"], v["order_lines"], v["suggested_order"], f"${float(v['estimated_cost']):.2f}", v["items"]] for v in vendors])
        status_filter = self.status_combo.currentText()
        rows = (res.get("rows") or [])[:]
        if status_filter and status_filter != "all":
            rows = [r for r in rows if r.get("status") == status_filter]
        if self.hide_no_check.isChecked():
            rows = [r for r in rows if r.get("status") not in ("no_order", "overstock")]
        _set_table(self.table,
                   ["Status", "Priority", "Item", "UPC", "Vendor", "Aisle", "Category", "On hand", "Usable",
                    "Spoilage risk", "Expiry", "Rate/d", "Velocity source", "Confidence", "ROP", "Par target",
                    "Projected at delivery", "Suggested order", "Est cost", "Action", "Reasons"],
                   [[r.get("status"), r.get("priority"), r.get("description"), r.get("upc"), r.get("vendor"),
                     r.get("db_slug"), r.get("category"), r.get("on_hand"), r.get("usable_stock"),
                     r.get("spoilage_risk"), r.get("earliest_expiry") or "", r.get("daily_rate"),
                     r.get("velocity_source"), r.get("confidence"), r.get("reorder_point"), r.get("par_suggestion"),
                     r.get("projected_stock_at_delivery"), r.get("suggested_order"),
                     f"${float(r.get('estimated_order_cost', 0)):.2f}", r.get("action"),
                     ", ".join(r.get("reasons") or [])] for r in rows])
        return rows

    def export_json(self, path=None):
        if self.result is None:
            self.preview()
        out = path or os.path.join(os.getcwd(), "replenishment-suggestions.json")
        info = ql.rp.export_replenishment_json(self.result, out)
        self.app.log(f"Wrote replenishment JSON {info['file']} ({info['rows']} row(s))")
        return info

    def _export_json_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export replenishment JSON",
                                              os.path.join(os.getcwd(), "replenishment-suggestions.json"),
                                              "JSON files (*.json);;All files (*)")
        if path:
            return self.export_json(path)

    def export_csv(self, path=None):
        if self.result is None:
            self.preview()
        out = path or os.path.join(os.getcwd(), "replenishment-suggestions.csv")
        info = ql.rp.export_replenishment_csv(self.result, out)
        self.app.log(f"Wrote replenishment CSV {info['file']} ({info['rows']} row(s))")
        return info

    def _export_csv_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export replenishment CSV",
                                              os.path.join(os.getcwd(), "replenishment-suggestions.csv"),
                                              "CSV files (*.csv);;All files (*)")
        if path:
            return self.export_csv(path)
