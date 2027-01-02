"""Analytics dashboard desktop tab (read-only local preview + export)."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QHeaderView, QLineEdit, QTableWidget,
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


class AnalyticsTab(QWidget):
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
            "Analytics Dashboard — read-only analytics-v1 mirror combining Barcode Inventory on-hand snapshot, "
            "Spoilage Tracker shelf/back lots and staged CoPOS daily movement rows (current vs previous period), "
            "with category/aisle/vendor breakdowns, top sellers, spoilage/expiring lots, insights and optional health "
            "signals (price sync, data-quality inbox, replenishment). Analytics NEVER writes inventory, spoilage, CoPOS, "
            "price batches, workflow or ledger data; no schema/migration. Barcode Inventory owns real-world counts; "
            "CoPOS has no working inventory. Shared multi-user Analytics UI lives in the web CoPOS Bridge → Analytics tab.",
            "muted", wrap=True))
        grid = QHBoxLayout()
        grid.addWidget(label("CoPOS SQLite:", "muted"))
        self.copos_edit = QLineEdit(str(getattr(app, "copos_db", "") or ql.dc.default_copos_db_path()))
        grid.addWidget(self.copos_edit, 1)
        grid.addWidget(label("Spoilage DB:", "muted"))
        self.spoilage_edit = QLineEdit(str(ql.dm.default_spoilage_store_path()))
        grid.addWidget(self.spoilage_edit, 1)
        grid.addWidget(label("Store DB:", "muted"))
        self.store_edit = QLineEdit(str(getattr(app, "store_path", "") or ""))
        grid.addWidget(self.store_edit, 1)
        cl.addLayout(grid)
        row = QHBoxLayout()
        def add_field(name, attr, default, width=55):
            row.addWidget(label(name, "muted"))
            edit = QLineEdit(str(default))
            edit.setMaximumWidth(width)
            setattr(self, attr, edit)
            row.addWidget(edit)
        add_field("Days", "days_edit", 30)
        row.addWidget(label("Category", "muted"))
        self.category_edit = QLineEdit()
        self.category_edit.setPlaceholderText("all")
        self.category_edit.setMaximumWidth(100)
        row.addWidget(self.category_edit)
        row.addWidget(label("Vendor", "muted"))
        self.vendor_edit = QLineEdit()
        self.vendor_edit.setPlaceholderText("all")
        self.vendor_edit.setMaximumWidth(110)
        row.addWidget(self.vendor_edit)
        row.addWidget(label("Aisles", "muted"))
        self.aisles_edit = QLineEdit()
        self.aisles_edit.setPlaceholderText("all (comma slugs)")
        self.aisles_edit.setMaximumWidth(140)
        row.addWidget(self.aisles_edit)
        row.addStretch(1)
        row.addWidget(button("↻ Refresh Analytics", self._preview_clicked, "primary"))
        row.addWidget(button("Export JSON…", self._export_json_dialog))
        row.addWidget(button("Daily CSV…", self._export_daily_csv_dialog))
        row.addWidget(button("Top CSV…", self._export_top_csv_dialog))
        cl.addLayout(row)
        self.summary = label("Analytics: set parameters and click Refresh.", "subtitle", wrap=True)
        cl.addWidget(self.summary)
        self.meta = label("", "muted", wrap=True)
        cl.addWidget(self.meta)
        self.assumptions = label("", "muted", wrap=True)
        cl.addWidget(self.assumptions)
        self.hint = label(
            "Read-only local preview/export — no live data changed; shared web Analytics tab matches this model.",
            "muted", wrap=True)
        cl.addWidget(self.hint)
        root.addWidget(cfg)

        cmp_card = panel()
        cml = QVBoxLayout(cmp_card)
        cml.setContentsMargins(8, 8, 8, 8)
        cml.addWidget(label("Current vs previous period (compare)", "sectionTitle"))
        self.compare_table = QTableWidget()
        self.compare_table.setMaximumHeight(190)
        self.compare_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        cml.addWidget(self.compare_table)
        root.addWidget(cmp_card)

        bd_card = panel()
        bhl = QHBoxLayout(bd_card)
        bhl.setContentsMargins(8, 8, 8, 8)
        bhl.setSpacing(8)
        def breakdown_panel(title, attr):
            box = panel()
            bl = QVBoxLayout(box)
            bl.setContentsMargins(6, 6, 6, 6)
            bl.addWidget(label(title, "sectionTitle"))
            table = QTableWidget()
            table.setMaximumHeight(150)
            table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            setattr(self, attr, table)
            bl.addWidget(table)
            return box
        bhl.addWidget(breakdown_panel("By category", "category_table"))
        bhl.addWidget(breakdown_panel("By aisle", "aisle_table"))
        bhl.addWidget(breakdown_panel("By vendor", "vendor_table"))
        root.addWidget(bd_card)

        top_card = panel()
        tl = QVBoxLayout(top_card)
        tl.setContentsMargins(8, 8, 8, 8)
        tl.addWidget(label("Top sellers (current period + inventory)", "sectionTitle"))
        self.top_table = QTableWidget()
        self.top_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.top_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        tl.addWidget(self.top_table)
        root.addWidget(top_card, 1)

        spoil_card = panel()
        shl = QHBoxLayout(spoil_card)
        shl.setContentsMargins(8, 8, 8, 8)
        shl.setSpacing(8)
        spoil_box = panel()
        sbl = QVBoxLayout(spoil_box)
        sbl.setContentsMargins(6, 6, 6, 6)
        sbl.addWidget(label("Spoilage top items", "sectionTitle"))
        self.spoilage_table = QTableWidget()
        self.spoilage_table.setMaximumHeight(150)
        self.spoilage_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        sbl.addWidget(self.spoilage_table)
        shl.addWidget(spoil_box)
        exp_box = panel()
        ebl = QVBoxLayout(exp_box)
        ebl.setContentsMargins(6, 6, 6, 6)
        ebl.addWidget(label("Expiring / expired lots (<=14d)", "sectionTitle"))
        self.expiring_table = QTableWidget()
        self.expiring_table.setMaximumHeight(150)
        self.expiring_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        ebl.addWidget(self.expiring_table)
        shl.addWidget(exp_box)
        root.addWidget(spoil_card)

        ins_card = panel()
        il = QVBoxLayout(ins_card)
        il.setContentsMargins(8, 8, 8, 8)
        il.addWidget(label("Insights", "sectionTitle"))
        self.insights = label("", "muted", wrap=True)
        self.insights.setWordWrap(True)
        il.addWidget(self.insights)
        root.addWidget(ins_card)

    def params_from_fields(self):
        txt = (self.days_edit.text() or "").strip()
        try:
            days = int(float(txt)) if txt else 30
        except ValueError:
            days = 30
        aisles = [x.strip().lower() for x in (self.aisles_edit.text() or "").split(",") if x.strip()]
        return ql.an.normalize_params({
            "days": days,
            "category": (self.category_edit.text() or "").strip(),
            "vendor": (self.vendor_edit.text() or "").strip(),
            "db_slugs": aisles,
        })

    def preview(self, catalog=None, copos_db=None, spoilage_path=None, store_path=None,
                mapping=None, params=None, today=None, limit=200):
        app = self.app
        catalog = catalog if catalog is not None else ql.tr.load_local_catalog(app.barcode_dir)
        copos_db = copos_db or self.copos_edit.text().strip() or getattr(app, "copos_db", "")
        spoilage_path = spoilage_path if spoilage_path is not None else self.spoilage_edit.text().strip()
        if store_path is None:
            store_path = self.store_edit.text().strip() or getattr(app, "store_path", "") or ""
        mapping = mapping if mapping is not None else getattr(app, "mapping", None)
        p = ql.an.normalize_params(params if params is not None else self.params_from_fields())
        store = None
        opened = None
        if store_path and os.path.isfile(str(store_path)):
            try:
                opened = BridgeStore(str(store_path))
                store = opened
            except Exception:
                store = None
        try:
            self.result = ql.an.build_from_sources(
                catalog, copos_db, spoilage_path or None, store=store, params=p,
                today=today, limit=limit, mapping=mapping, health=True)
        finally:
            if opened is not None:
                opened.close()
        self.render()
        c = self.result["summary"]["current"]
        app.log(f"Analytics preview: {self.result['params_text']} — units {c['units_sold']}, "
                f"revenue ${c['revenue']:.2f} (read-only)")
        return self.result

    def _preview_clicked(self):
        try:
            self.preview()
        except Exception as exc:  # noqa: BLE001
            self.app.log(f"ERROR analytics preview: {exc}")
            self.meta.setText(str(exc))

    def render(self):
        res = self.result or {}
        summary = res.get("summary") or {}
        cur = summary.get("current") or {}
        prev = summary.get("previous") or {}
        delta = summary.get("delta") or {}
        delta_pct = summary.get("delta_pct") or {}
        inv = summary.get("inventory") or {}
        period = res.get("period") or {}
        self.summary.setText(
            f"Units {cur.get('units_sold', 0)} · revenue ${float(cur.get('revenue', 0)):,.2f} · "
            f"COGS ${float(cur.get('cogs', 0)):,.2f} · gross ${float(cur.get('gross_profit', 0)):,.2f} "
            f"({cur.get('margin_pct', 0)}%) · shrink {cur.get('shrink_rate_pct', 0)}% "
            f"({cur.get('qty_spoiled', 0)} u) · items {cur.get('items_sold', 0)} · "
            f"days with sales {cur.get('days_with_sales', 0)} · "
            f"inventory on-hand {inv.get('on_hand_units', 0)} "
            f"(cost ${float(inv.get('stock_value_cost', 0)):,.2f} / SRP ${float(inv.get('stock_value_srp', 0)):,.2f}) · "
            f"out-of-stock {inv.get('out_of_stock_items', 0)} · negative {inv.get('negative_stock_items', 0)} · "
            f"expiring 14d {inv.get('expiring_units_14d', 0)} · expired {inv.get('expired_units', 0)} · "
            f"at-risk ${float(inv.get('spoilage_at_risk_value', 0)):,.2f}")
        self.meta.setText(
            f"Model {res.get('model_version', 'analytics-v1')} · {res.get('today', '')} · "
            f"{period.get('from', '')}..{period.get('to', '')} ({period.get('days', 0)} days) · "
            f"previous {period.get('previous_from', '')}..{period.get('previous_to', '')} · "
            f"{res.get('params_text', '')}")
        self.assumptions.setText(str(res.get("assumptions", "")))

        def money(v):
            return f"${float(v or 0):,.2f}"

        metrics = [
            ("Units sold", "units_sold", "u"),
            ("Revenue", "revenue", "$"),
            ("COGS", "cogs", "$"),
            ("Gross profit", "gross_profit", "$"),
            ("Margin %", "margin_pct", "ppt"),
            ("Qty spoiled", "qty_spoiled", "u"),
            ("Shrink rate %", "shrink_rate_pct", "ppt"),
            ("Items sold", "items_sold", ""),
            ("Days with sales", "days_with_sales", ""),
            ("Avg daily units", "avg_daily_units", "u"),
            ("Avg daily revenue", "avg_daily_revenue", "$"),
        ]
        compare_rows = []
        for label_, key, unit in metrics:
            cv = cur.get(key, 0) or 0
            pv = prev.get(key, 0) or 0
            dv = delta.get(key, 0) or 0
            if unit == "$":
                cv_s, pv_s, dv_s = money(cv), money(pv), f"{float(dv):+,.2f}"
            elif unit == "ppt":
                cv_s, pv_s, dv_s = f"{float(cv):g}%", f"{float(pv):g}%", f"{float(dv):+g}ppt"
            else:
                cv_s, pv_s, dv_s = f"{float(cv):g}", f"{float(pv):g}", f"{float(dv):+g}"
            pct = delta_pct.get(key)
            compare_rows.append([label_, cv_s, pv_s, dv_s,
                                 "—" if pct is None else f"{float(pct):+g}%"])
        _set_table(self.compare_table, ["Metric", "Current", "Previous", "Δ", "Δ %"], compare_rows)

        cat_cols = ["Category", "Items", "Units", "Revenue", "COGS", "Gross", "Margin %",
                    "Spoiled", "On hand", "Stock cost"]
        _set_table(self.category_table, cat_cols, [[
            r.get("name"), r.get("items"), r.get("units_sold"), money(r.get("revenue")),
            money(r.get("cogs")), money(r.get("gross_profit")), r.get("margin_pct"),
            r.get("qty_spoiled"), r.get("on_hand_units"), money(r.get("stock_value_cost")),
        ] for r in (res.get("by_category") or [])])
        aisle_cols = ["Aisle", "Slug", "Items", "Units", "Revenue", "COGS", "Gross", "Margin %",
                      "Spoiled", "On hand", "Stock cost"]
        _set_table(self.aisle_table, aisle_cols, [[
            r.get("name"), r.get("slug"), r.get("items"), r.get("units_sold"), money(r.get("revenue")),
            money(r.get("cogs")), money(r.get("gross_profit")), r.get("margin_pct"),
            r.get("qty_spoiled"), r.get("on_hand_units"), money(r.get("stock_value_cost")),
        ] for r in (res.get("by_aisle") or [])])
        vendor_cols = ["Vendor", "Items", "Units", "Revenue", "COGS", "Gross", "Margin %",
                       "Spoiled", "On hand", "Stock cost"]
        _set_table(self.vendor_table, vendor_cols, [[
            r.get("name"), r.get("items"), r.get("units_sold"), money(r.get("revenue")),
            money(r.get("cogs")), money(r.get("gross_profit")), r.get("margin_pct"),
            r.get("qty_spoiled"), r.get("on_hand_units"), money(r.get("stock_value_cost")),
        ] for r in (res.get("by_vendor") or [])])

        top_cols = ["UPC", "Item", "Category", "Aisle", "Vendor", "Units", "Revenue", "COGS",
                    "Gross", "Margin %", "Spoiled", "On hand", "SRP", "Cost"]
        _set_table(self.top_table, top_cols, [[
            r.get("upc"), r.get("description"), r.get("category"), r.get("db_slug"),
            r.get("vendor"), r.get("units_sold"), money(r.get("revenue")), money(r.get("cogs")),
            money(r.get("gross_profit")), r.get("margin_pct"), r.get("qty_spoiled"),
            r.get("on_hand"), "" if r.get("srp") is None else money(r.get("srp")),
            "" if r.get("cost") is None else money(r.get("cost")),
        ] for r in (res.get("top_sellers") or [])])

        spoil = res.get("spoilage") or {}
        _set_table(self.spoilage_table,
                   ["UPC", "Item", "Category", "Aisle", "Qty spoiled", "Est value"],
                   [[r.get("upc"), r.get("description"), r.get("category"), r.get("db_slug"),
                     r.get("qty_spoiled"), money(r.get("estimated_value"))]
                    for r in (spoil.get("top_items") or [])])
        _set_table(self.expiring_table,
                   ["UPC", "Item", "Category", "Aisle", "Expiry", "Days left", "Remaining",
                    "Location", "Est value"],
                   [[r.get("upc"), r.get("description"), r.get("category"), r.get("db_slug"),
                     r.get("expiration_date"), r.get("days_left"), r.get("remaining"),
                     r.get("location"), money(r.get("estimated_value"))]
                    for r in (spoil.get("expiring") or [])])
        ins = res.get("insights") or []
        if ins:
            self.insights.setText("\n".join(
                f"[{str(i.get('severity', '')).upper()}] {i.get('code', '')} — "
                f"{i.get('title', '')}: {i.get('detail', '')}" for i in ins))
        else:
            self.insights.setText("No analytics insights for this period.")
        return res

    def export_json(self, path=None):
        if self.result is None:
            self.preview()
        out = path or os.path.join(os.getcwd(), "analytics.json")
        info = ql.an.export_analytics_json(self.result, out)
        self.app.log(f"Wrote analytics JSON {info['file']} ({info['rows']} row(s))")
        return info

    def _export_json_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export analytics JSON",
                                              os.path.join(os.getcwd(), "analytics.json"),
                                              "JSON files (*.json);;All files (*)")
        if path:
            return self.export_json(path)

    def export_daily_csv(self, path=None):
        if self.result is None:
            self.preview()
        out = path or os.path.join(os.getcwd(), "analytics-daily.csv")
        info = ql.an.export_daily_csv(self.result, out)
        self.app.log(f"Wrote analytics daily CSV {info['file']} ({info['rows']} row(s))")
        return info

    def _export_daily_csv_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export analytics daily trend CSV",
                                              os.path.join(os.getcwd(), "analytics-daily.csv"),
                                              "CSV files (*.csv);;All files (*)")
        if path:
            return self.export_daily_csv(path)

    def export_top_csv(self, path=None):
        if self.result is None:
            self.preview()
        out = path or os.path.join(os.getcwd(), "analytics-top.csv")
        info = ql.an.export_top_csv(self.result, out)
        self.app.log(f"Wrote analytics top sellers CSV {info['file']} ({info['rows']} row(s))")
        return info

    def _export_top_csv_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export analytics top sellers CSV",
                                              os.path.join(os.getcwd(), "analytics-top.csv"),
                                              "CSV files (*.csv);;All files (*)")
        if path:
            return self.export_top_csv(path)
