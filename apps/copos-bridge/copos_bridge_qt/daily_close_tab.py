"""Daily Close + Sell-By Risk tabs for the PySide6 CoPOS Bridge."""
from __future__ import annotations

import os
from datetime import date, timedelta

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from suiteqt.widgets import button, label
from qt_widgets import panel

import qt_logic as ql


def _yesterday_iso() -> str:
    return (date.today() - timedelta(days=1)).isoformat()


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


def _money(value) -> str:
    try:
        return f"${float(value):.2f}"
    except (TypeError, ValueError):
        return ""


class DailyCloseTab(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.preview = None
        self._build_ui()

    def _build_ui(self) -> None:
        app = self.app
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        cfg = panel()
        cl = QVBoxLayout(cfg)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.setSpacing(4)
        cl.addWidget(label(
            "Daily Close — pull CoPOS simulator sales into Barcode Inventory + Spoilage Tracker "
            "(same idempotent daily movement pipeline as a 3.21 file; backed up before writing).",
            "muted", wrap=True))
        grid = QGridLayout()
        grid.addWidget(label("CoPOS simulator SQLite DB:", "muted"), 0, 0)
        self.copos_edit = QLineEdit(str(getattr(app, "copos_db", "") or ql.dc.default_copos_db_path()))
        self.copos_edit.setToolTip("Clean-room CoPOS simulator database (read-only): items + sales headers/lines.")
        grid.addWidget(self.copos_edit, 0, 1)
        grid.addWidget(button("DB file…", self._browse_copos_db), 0, 2)
        grid.addWidget(label("Spoilage Tracker DB:", "muted"), 1, 0)
        self.spoilage_edit = QLineEdit(str(ql.dm.default_spoilage_store_path()))
        grid.addWidget(self.spoilage_edit, 1, 1)
        grid.addWidget(button("Spoilage DB…", self._browse_spoilage_db), 1, 2)
        grid.addWidget(label("From date (YYYY-MM-DD):", "muted"), 2, 0)
        self.from_edit = QLineEdit(_yesterday_iso())
        grid.addWidget(self.from_edit, 2, 1)
        grid.addWidget(label("Thru date (YYYY-MM-DD):", "muted"), 2, 2)
        self.to_edit = QLineEdit(_yesterday_iso())
        grid.addWidget(self.to_edit, 2, 3)
        grid.setColumnStretch(1, 1)
        cl.addLayout(grid)

        row = QHBoxLayout()
        self.preview_btn = button("Preview daily close", self.preview_daily_close, "primary")
        row.addWidget(self.preview_btn)
        self.apply_btn = button("Apply daily close", self._apply_clicked, "primary")
        self.apply_btn.setEnabled(False)
        row.addWidget(self.apply_btn)
        self.add_default_cb = QCheckBox("Add new UPCs to Default")
        self.add_default_cb.setChecked(True)
        self.add_default_cb.setToolTip(
            "Automatically add unmatched UPCs/PLUs from the period's sales to the Default database for manual sorting.")
        self.add_default_cb.toggled.connect(self._invalidate)
        row.addWidget(self.add_default_cb)
        row.addStretch(1)
        cl.addLayout(row)
        self.scope_hint = label("Uses the databases checked in the Export/Import scope bar.", "muted", wrap=True)
        cl.addWidget(self.scope_hint)
        self.status = label("Daily Close: choose a date range then Preview daily close.", "muted", wrap=True)
        cl.addWidget(self.status)
        root.addWidget(cfg)

        self.summary_label = label("", "subtitle", wrap=True)
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.summary_label)

        self.reconcile_label = label("", "muted", wrap=True)
        root.addWidget(self.reconcile_label)
        rows_head = QHBoxLayout()
        rows_head.addWidget(label("Movement preview — entries", "sectionTitle"))
        rows_head.addStretch(1)
        self.entries_count = label("", "muted")
        rows_head.addWidget(self.entries_count)
        root.addLayout(rows_head)
        self.entries_table = QTableWidget()
        self.entries_table.setColumnCount(10)
        self.entries_table.setHorizontalHeaderLabels([
            "Code", "Status", "DB", "Local UPC", "Title", "Current", "Target", "Sold", "Spoiled", "Default new"])
        self.entries_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.entries_table.setAlternatingRowColors(True)
        root.addWidget(self.entries_table, 1)

        self.reconcile_table = QTableWidget()
        self.reconcile_table.setColumnCount(6)
        self.reconcile_table.setHorizontalHeaderLabels([
            "Code", "Description", "CoPOS Qty Spoiled", "ST manual thrown away", "Diff", "Status"])
        self.reconcile_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.reconcile_table.setAlternatingRowColors(True)
        root.addWidget(self.reconcile_table, 1)

        self.from_edit.textChanged.connect(self._invalidate)
        self.to_edit.textChanged.connect(self._invalidate)
        self.copos_edit.textChanged.connect(self._invalidate)
        self.spoilage_edit.textChanged.connect(self._invalidate)

    def _browse_copos_db(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose CoPOS simulator SQLite database", self.copos_edit.text() or os.getcwd(),
            "SQLite databases (*.db *.sqlite *.sqlite3);;All files (*)")
        if path:
            self.copos_edit.setText(path)

    def _browse_spoilage_db(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose Spoilage Tracker SQLite database", self.spoilage_edit.text() or os.getcwd(),
            "SQLite databases (*.db *.sqlite *.sqlite3);;All files (*)")
        if path:
            self.spoilage_edit.setText(path)

    def _invalidate(self, *_args):
        self.preview = None
        if hasattr(self, "apply_btn"):
            self.apply_btn.setEnabled(False)
        if hasattr(self, "status"):
            self.status.setText("Daily Close: inputs changed — Preview daily close again.")

    def _catalog_scope(self):
        app = self.app
        app.barcode_dir = app.import_tab.current_barcode_dir() if hasattr(app, "import_tab") else app.barcode_dir
        catalog = ql.tr.load_local_catalog(app.barcode_dir)
        app.catalog = catalog
        app.refresh_scope_vars()
        scope = app.selected_database_slugs()
        if scope == []:
            raise ValueError("Select at least one database in the Export/Import scope bar.")
        return catalog, scope

    def preview_daily_close(self):
        app = self.app
        store = ql.BridgeStore(app.store_path)
        try:
            try:
                catalog, scope = self._catalog_scope()
            except Exception as exc:  # noqa: BLE001
                app.log(f"ERROR loading local databases: {exc}")
                self.status.setText(str(exc))
                self.apply_btn.setEnabled(False)
                return {"error": str(exc)}
            try:
                preview = ql.dc.build_daily_close_preview(
                    store, catalog, self.copos_edit.text().strip(),
                    period_start=self.from_edit.text().strip() or None,
                    period_end=self.to_edit.text().strip() or None,
                    db_slugs=scope, spoilage_path=self.spoilage_edit.text().strip(),
                    add_new_default=bool(self.add_default_cb.isChecked()),
                    catalog_all=catalog)
            except Exception as exc:  # noqa: BLE001
                app.log(f"ERROR previewing daily close: {exc}")
                self.status.setText(str(exc))
                self.apply_btn.setEnabled(False)
                return {"error": str(exc)}
            self.preview = preview
            t = preview["totals"]
            rec = (preview.get("spoilage_reconciliation") or {})
            rs = rec.get("summary") or {}
            default_txt = (f", {t.get('default_new', 0)} new UPC(s) → Default"
                           if t.get("default_new") else "")
            neg_txt = (f", {t['negative_rows']} negative row(s) ({t['negative_units']} units)"
                       if t.get("negative_rows") else "")
            msg = (
                f"Daily close [{preview.get('source', 'copos-db')}] "
                f"{preview['period_start']} → {preview['period_end']}: "
                f"rows {t['rows']}, matched {t['matched']}, not found {t['not_found']}, "
                f"{t['updates']} row(s) to change, {t['unchanged']} already applied · "
                f"sales −{t['stock_sales_units']}, spoilage −{t['stock_spoiled_units']}"
                f"{default_txt}{neg_txt}, {len(preview.get('markers') or [])} spoilage marker(s) · "
                f"Qty Spoiled reconcile review {rs.get('needs_review', 0)}")
            app.log(msg)
            self.status.setText(msg)
            self.summary_label.setText(msg)
            self.reconcile_label.setText(
                ql.dc.reconciliation_text(rec).strip() if rec else "Qty Spoiled reconciliation unavailable.")
            entries = preview.get("entries") or []
            shown = entries[:300]
            self.entries_count.setText(
                f"{len(shown)} of {preview.get('entries_total', len(entries))} row(s)")
            _set_table(self.entries_table,
                       ["Code", "Status", "DB", "Local UPC", "Title", "Current", "Target", "Sold", "Spoiled", "Default new"],
                       [[e.get("code", ""), e.get("status", ""),
                         (e.get("local") or {}).get("db", "") if e.get("local") else ("Default (new)" if e.get("default_new") else ""),
                         (e.get("local") or {}).get("upc", "") if e.get("local") else "",
                         e.get("title") or e.get("description") or "",
                         e.get("current_qty", ""), e.get("target_qty", ""),
                         e.get("sold_units", ""), e.get("spoiled_units", ""),
                         "yes" if e.get("default_new") else ""] for e in shown])
            _set_table(self.reconcile_table,
                       ["Code", "Description", "CoPOS Qty Spoiled", "ST manual thrown away", "Diff", "Status"],
                       [[r.get("code", ""), r.get("description", ""),
                         r.get("copos_units", r.get("copos_spoiled", 0)),
                         r.get("spoilage_tracker_spoiled", 0),
                         (f"{r.get('difference', 0):+d}"),
                         r.get("status", "")] for r in (rec.get("rows") or [])[:300]])
            self.apply_btn.setEnabled(bool(
                t["updates"] or preview.get("markers") or preview.get("default_new_items")))
            return preview
        finally:
            store.close()

    def apply_daily_close(self, confirm: bool = True):
        app = self.app
        preview = self.preview or self.preview_daily_close()
        if not preview or preview.get("error"):
            return preview or {"error": "no daily close preview"}
        t = preview["totals"]
        rec = (preview.get("spoilage_reconciliation") or {}).get("summary") or {}
        if confirm and app.ask_yes_no(
            "Confirm daily close",
            f"Apply daily close {preview['period_start']} → {preview['period_end']}?\n\n"
            f"Subtract {t['stock_sales_units']} sold units and {t['stock_spoiled_units']} "
            f"spoiled units from {t['updates']} inventory row(s).\n"
            f"Add {t.get('default_new', 0)} unmatched UPC(s) to the Default database for manual sorting.\n"
            f"Record {len(preview.get('markers') or [])} item(s) with Qty Spoiled as thrown away in "
            "Spoilage Tracker (and reconcile tracked lots).\n\n"
            f"Qty Spoiled reconciliation items needing review: {rec.get('needs_review', 0)}.\n\n"
            "A backup of the touched databases is saved first; re-applying the same period only "
            "applies any changed quantities.",
        ) is False:
            app.log("Daily close apply cancelled.")
            return {"error": "cancelled"}
        store = ql.BridgeStore(app.store_path)
        try:
            res = ql.dc.apply_daily_close(
                preview, store, app.barcode_dir,
                spoilage_path=self.spoilage_edit.text().strip() or None,
                actor="CoPOS Bridge Daily Close")
        except Exception as exc:  # noqa: BLE001
            app.log(f"ERROR applying daily close: {exc}")
            self.status.setText(str(exc))
            return {"error": str(exc)}
        finally:
            store.close()
        msg = (
            f"Applied daily close: {res['updated']} inventory row(s) updated, "
            f"{res.get('default_added', 0)} new item(s) added to Default, "
            f"{res['spoilage_reconciled']} spoilage lot set(s) reconciled, "
            f"{res['spoilage_markers']} marker change(s), "
            f"{res.get('negative', 0)} negative stock row(s)")
        app.log(msg)
        self.status.setText(msg)
        self.preview = None
        self.apply_btn.setEnabled(False)
        app.reload_export_preview()
        return res

    def _apply_clicked(self):
        try:
            res = self.apply_daily_close(confirm=True)
        except Exception as exc:  # noqa: BLE001
            self.app.log(f"ERROR applying daily close: {exc}")
            self.app.show_error("Daily close failed", str(exc))
            return None
        if res and "error" not in res:
            self.app.show_info(
                "Daily close applied",
                f"\nInventory rows updated: {res['updated']}\n"
                f"Spoilage lots reconciled: {res['spoilage_reconciled']}\n"
                f"Spoilage markers changed: {res['spoilage_markers']}\n"
                f"Negative stock rows exposed: {res.get('negative', 0)}\n"
                f"Backup: {res['backup_dir']}")
        return res


class SellByRiskTab(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.result = None
        self._build_ui()

    def _build_ui(self) -> None:
        app = self.app
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)
        cfg = panel()
        cl = QVBoxLayout(cfg)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.setSpacing(4)
        cl.addWidget(label(
            "Sell-By Risk & Replenishment — combines CoPOS sales velocity, Barcode Inventory stock "
            "and Spoilage Tracker lots. Read-only: no stock is changed.", "muted", wrap=True))
        grid = QGridLayout()
        grid.addWidget(label("CoPOS simulator SQLite DB:", "muted"), 0, 0)
        self.copos_edit = QLineEdit(str(getattr(app, "copos_db", "") or ql.dc.default_copos_db_path()))
        grid.addWidget(self.copos_edit, 0, 1)
        grid.addWidget(button("DB file…", self._browse_copos_db), 0, 2)
        grid.addWidget(label("Spoilage Tracker DB:", "muted"), 1, 0)
        self.spoilage_edit = QLineEdit(str(ql.dm.default_spoilage_store_path()))
        grid.addWidget(self.spoilage_edit, 1, 1)
        grid.addWidget(button("Spoilage DB…", self._browse_spoilage_db), 1, 2)
        grid.addWidget(label("Expiry risk window (days):", "muted"), 2, 0)
        self.days_spin = QSpinBox()
        self.days_spin.setRange(1, 90)
        self.days_spin.setValue(14)
        grid.addWidget(self.days_spin, 2, 1)
        grid.addWidget(label("Max rows:", "muted"), 2, 2)
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(1, 500)
        self.limit_spin.setValue(200)
        grid.addWidget(self.limit_spin, 2, 3)
        grid.setColumnStretch(1, 1)
        cl.addLayout(grid)
        row = QHBoxLayout()
        row.addWidget(button("Refresh risk list", self.refresh_sell_by_risk, "primary"))
        row.addStretch(1)
        cl.addLayout(row)
        self.status = label("Sell-By Risk: click Refresh risk list.", "muted", wrap=True)
        cl.addWidget(self.status)
        root.addWidget(cfg)
        self.summary_label = label("", "subtitle", wrap=True)
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.summary_label)
        self.table = QTableWidget()
        headers = ["Risk", "Action", "Code/UPC", "Description", "Aisle", "On hand", "Shelf/Back",
                   "Lots remaining", "Earliest expiry", "Days left", "Sales/day (basis)",
                   "Days supply", "At-risk units", "Value"]
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setAlternatingRowColors(True)
        root.addWidget(self.table, 1)

    def _browse_copos_db(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose CoPOS simulator SQLite database", self.copos_edit.text() or os.getcwd(),
            "SQLite databases (*.db *.sqlite *.sqlite3);;All files (*)")
        if path:
            self.copos_edit.setText(path)

    def _browse_spoilage_db(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose Spoilage Tracker SQLite database", self.spoilage_edit.text() or os.getcwd(),
            "SQLite databases (*.db *.sqlite *.sqlite3);;All files (*)")
        if path:
            self.spoilage_edit.setText(path)

    def refresh_sell_by_risk(self):
        app = self.app
        app.barcode_dir = app.import_tab.current_barcode_dir() if hasattr(app, "import_tab") else app.barcode_dir
        store = ql.BridgeStore(app.store_path)
        try:
            try:
                catalog = ql.tr.load_local_catalog(app.barcode_dir)
                app.catalog = catalog
            except Exception as exc:  # noqa: BLE001
                app.log(f"ERROR loading local databases: {exc}")
                self.status.setText(str(exc))
                return {"error": str(exc)}
            try:
                result = ql.sbr.build_sell_by_risk(
                    catalog, self.copos_edit.text().strip(), self.spoilage_edit.text().strip(),
                    today=None, window_days=int(self.days_spin.value()),
                    limit=int(self.limit_spin.value()), store=store, mapping=getattr(app, "mapping", None))
            except Exception as exc:  # noqa: BLE001
                app.log(f"ERROR building sell-by risk: {exc}")
                self.status.setText(str(exc))
                return {"error": str(exc)}
            self.result = result
            s = result["summary"]
            msg = (
                f"Sell-by risk as of {s['today']} · window {s['window_days']}d · "
                f"evaluated {s['items_evaluated']} item(s): critical {s['risk_counts']['critical']}, "
                f"high {s['risk_counts']['high']}, medium {s['risk_counts']['medium']}, "
                f"reorder {s['reorder_items']}, at-risk units {s['at_risk_units']}, "
                f"value at risk ${s['stock_value_at_risk']:.2f}")
            app.log(msg)
            self.status.setText(msg)
            self.summary_label.setText(msg)
            rows = result.get("rows") or []
            _set_table(self.table, [
                "Risk", "Action", "Code/UPC", "Description", "Aisle", "On hand", "Shelf/Back",
                "Lots remaining", "Earliest expiry", "Days left", "Sales/day (basis)",
                "Days supply", "At-risk units", "Value"],
                [[r.get("risk", ""), r.get("action", ""), r.get("upc", ""),
                  r.get("description", ""), r.get("db", ""),
                  r.get("on_hand", 0), f"{r.get('shelf_stock', 0)}/{r.get('back_stock', 0)}",
                  r.get("spoilage_remaining", 0), r.get("earliest_expiry", "") or "—",
                  "EXPIRED" if r.get("expired") else (r.get("days_left") if r.get("days_left") is not None else "—"),
                  f"{r.get('daily_rate', 0):g}/d ({r.get('sales_basis', '')})",
                  "—" if r.get("days_of_supply") is None else f"{r['days_of_supply']:.1f}",
                  r.get("risk_units", 0), _money(r.get("stock_value", 0))] for r in rows])
            return result
        finally:
            store.close()
