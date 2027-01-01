"""Count Reconciliation + Price Sync tabs for the PySide6 CoPOS Bridge."""
from __future__ import annotations

import os
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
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


def _money(v) -> str:
    return "—" if v is None else f"${float(v):.2f}"


def _delta(v) -> str:
    return "—" if v is None else f"{float(v):+.2f}"


def _current_month() -> str:
    return datetime.now().strftime("%Y%m")


class CountReconcileTab(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.result = None
        self.reasons: dict[str, str] = {}
        self.reason_combos: dict[str, QComboBox] = {}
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
            "Count Reconciliation — Barcode Inventory is the real-world count source of truth; "
            "CoPOS has no working inventory (only sales/spoilage movement), so CoPOS count snapshots "
            "are reference checks. Variance rows require a reason before Apply; apply updates inventory "
            "shelf/back and reconciles tracked Spoilage lots (date-preserving) with a BackupLedger snapshot.",
            "muted", wrap=True))
        grid = QGridLayout()
        grid.addWidget(label("CoPOS simulator SQLite DB:", "muted"), 0, 0)
        self.copos_edit = QLineEdit(str(getattr(app, "copos_db", "") or ql.dc.default_copos_db_path()))
        grid.addWidget(self.copos_edit, 0, 1)
        grid.addWidget(button("DB file…", self._browse_copos_db), 0, 2)
        grid.addWidget(label("Spoilage Tracker DB:", "muted"), 1, 0)
        self.spoilage_edit = QLineEdit(str(ql.dm.default_spoilage_store_path()))
        grid.addWidget(self.spoilage_edit, 1, 1)
        grid.addWidget(button("Spoilage DB…", self._browse_spoilage_db), 1, 2)
        grid.addWidget(label("Count month (YYYYMM):", "muted"), 2, 0)
        self.month_edit = QLineEdit(_current_month())
        self.month_edit.setMaximumWidth(100)
        grid.addWidget(self.month_edit, 2, 1)
        grid.setColumnStretch(1, 1)
        cl.addLayout(grid)

        row = QHBoxLayout()
        self.load_db_btn = button("Load CoPOS counts", self.load_copos_counts, "primary")
        row.addWidget(self.load_db_btn)
        self.import_btn = button("Import INYYYYMM file…", self._import_dialog)
        row.addWidget(self.import_btn)
        self.reconcile_btn = button("Reconcile", self.reconcile_staged)
        row.addWidget(self.reconcile_btn)
        self.apply_btn = button("Apply reconciled counts", self._apply_clicked, "primary")
        self.apply_btn.setEnabled(False)
        row.addWidget(self.apply_btn)
        self.export_btn = button("Export INYYYYMM.TXT…", self._export_dialog)
        row.addWidget(self.export_btn)
        row.addStretch(1)
        cl.addLayout(row)
        self.scope_hint = label("Uses the databases checked in the Export/Import scope bar.", "muted", wrap=True)
        cl.addWidget(self.scope_hint)
        self.status = label("Counts: load CoPOS simulator counts or import an INYYYYMM.TXT file.", "muted", wrap=True)
        cl.addWidget(self.status)
        root.addWidget(cfg)

        self.summary_label = label("", "subtitle", wrap=True)
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.summary_label)
        self.table = QTableWidget()
        headers = ["Code", "Description", "DB", "Local qty", "Shelf/Back", "ST lot shelf/back",
                   "Counted", "Variance", "Spoilage Δ", "Reason", "Status"]
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setAlternatingRowColors(True)
        root.addWidget(self.table, 1)
        self.month_edit.textChanged.connect(self._invalidate)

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
        self.result = None
        if hasattr(self, "apply_btn"):
            self.apply_btn.setEnabled(False)
        if hasattr(self, "status"):
            self.status.setText("Counts: month changed — reconcile again.")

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

    def _render_result(self, rec, source_label):
        self.result = rec
        s = rec.get("summary") or {}
        msg = (
            f"Count reconciliation [{source_label}] {rec.get('count_month', '')}: "
            f"matched {s.get('matched', 0)}, not found {s.get('not_found', 0)}, "
            f"variance {s.get('variance_rows', 0)} (short {s.get('variance_short', 0)}, "
            f"over {s.get('variance_over', 0)}), Spoilage parity mismatch {s.get('spoilage_mismatches', 0)}, "
            f"missing reasons {s.get('missing_reason', 0)}")
        self.app.log(msg)
        self.status.setText(msg)
        self.summary_label.setText(msg)
        entries = rec.get("entries") or []
        entries = sorted(entries, key=lambda e: (
            0 if e.get("status") == "variance" else (1 if e.get("status") == "unknown" else 2),
            str(e.get("code") or "")))
        entries = entries[:400]
        self.table.clearContents()
        self.table.setRowCount(len(entries))
        self.table.setColumnCount(11)
        self.table.setHorizontalHeaderLabels([
            "Code", "Description", "DB", "Local qty", "Shelf/Back", "ST lot shelf/back",
            "Counted", "Variance", "Spoilage Δ", "Reason", "Status"])
        self.reason_combos = {}
        self.reasons = {}
        reasons_spec = rec.get("reasons") or ql.cr.VARIANCE_REASONS
        for row_idx, e in enumerate(entries):
            local = e.get("local") or {}
            variance = (f"{float(e.get('variance')):+g}" if e.get("status") == "variance"
                        else "—")
            st = ((f"{e.get('spoilage_shelf', 0)}/{e.get('spoilage_back', 0)}")
                  if e.get("spoilage_tracked") else "—")
            st_delta = (f"{float(e.get('spoilage_delta')):+g}"
                        if e.get("spoilage_tracked") and e.get("spoilage_delta") is not None else "—")
            values = [
                e.get("code", ""), e.get("description") or e.get("title") or "",
                local.get("db") or e.get("source_db") or "—",
                e.get("current_qty") if e.get("matched") else "—",
                (f"{e.get('current_shelf', '—')}/{e.get('current_back', '—')}" if e.get("matched") else "—"),
                st, e.get("counted_qty", ""), variance, st_delta,
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem("" if value is None else str(value))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row_idx, col, item)
            code = str(e.get("code") or "")
            if e.get("status") == "variance":
                combo = QComboBox()
                combo.addItem("Select reason…", "")
                for r in reasons_spec:
                    combo.addItem(r.get("label") or r.get("code"), r.get("code"))
                combo.currentIndexChanged.connect(
                    lambda _i, c=code, box=combo: self._reason_changed(c, box))
                self.table.setCellWidget(row_idx, 9, combo)
                self.reason_combos[code] = combo
            else:
                status = ("not found" if e.get("status") == "unknown"
                          else ("spoilage mismatch" if e.get("spoilage_mismatch") else "matched"))
                item = QTableWidgetItem(status)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row_idx, 9, item)
            item = QTableWidgetItem(str(e.get("status", "")))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row_idx, 10, item)
        self.table.resizeColumnsToContents()
        self._update_apply_state()

    def _reason_changed(self, code, combo):
        value = combo.currentData() or ""
        if value:
            self.reasons[code] = value
        else:
            self.reasons.pop(code, None)
        self._update_apply_state()

    def set_reason(self, code, reason):
        code = str(code or "")
        self.reasons[code] = reason
        box = self.reason_combos.get(code)
        if box is not None:
            idx = box.findData(reason)
            if idx >= 0:
                box.blockSignals(True)
                box.setCurrentIndex(idx)
                box.blockSignals(False)
        self._update_apply_state()

    def _update_apply_state(self):
        rec = self.result
        if not rec:
            self.apply_btn.setEnabled(False)
            return
        variance = [e for e in rec.get("entries") or []
                    if e.get("status") == "variance" and abs(float(e.get("variance") or 0)) > 0]
        missing = [e for e in variance if not self.reasons.get(str(e.get("code") or ""))]
        self.apply_btn.setEnabled(bool(variance and not missing))
        base = self.status.text().split(" · ")[0]
        if variance and missing:
            self.status.setText(f"{base} · {len(missing)} variance reason(s) required")
        elif variance and not missing:
            self.status.setText(f"{base} · ready to apply")

    def reconcile_current(self, month=None):
        app = self.app
        store = ql.BridgeStore(app.store_path)
        try:
            try:
                catalog, scope = self._catalog_scope()
            except Exception as exc:  # noqa: BLE001
                self.app.log(f"ERROR loading local databases: {exc}")
                self.status.setText(str(exc))
                return {"error": str(exc)}
            try:
                rec = ql.cr.reconcile_counts(
                    store, catalog, spoilage_path=self.spoilage_edit.text().strip() or None,
                    count_month=month if month is not None else (self.month_edit.text().strip() or None),
                    db_slugs=scope, mapping=getattr(app, "mapping", None))
            except Exception as exc:  # noqa: BLE001
                self.app.log(f"ERROR reconciling counts: {exc}")
                self.status.setText(str(exc))
                return {"error": str(exc)}
            self._render_result(rec, "staged/simulator counts")
            return rec
        finally:
            store.close()

    def load_copos_counts(self, month=None):
        app = self.app
        store = ql.BridgeStore(app.store_path)
        try:
            try:
                staged = ql.cr.stage_counts_from_copos_db(
                    store, self.copos_edit.text().strip(),
                    month=month if month is not None else (self.month_edit.text().strip() or None))
            except Exception as exc:  # noqa: BLE001
                app.log(f"ERROR loading CoPOS counts: {exc}")
                self.status.setText(str(exc))
                return {"error": str(exc)}
            self.month_edit.blockSignals(True)
            self.month_edit.setText(staged["count_month"])
            self.month_edit.blockSignals(False)
            app.log(f"CoPOS simulator counts {staged['count_month']}: {staged['parsed']} row(s)")
        finally:
            store.close()
        return self.reconcile_current(month=staged["count_month"])

    def import_count_file(self, path, month=None):
        app = self.app
        store = ql.BridgeStore(app.store_path)
        try:
            res = ql.tr.import_counts_file(path, store)
        except Exception as exc:  # noqa: BLE001
            app.log(f"ERROR importing count file: {exc}")
            self.status.setText(str(exc))
            return {"error": str(exc)}
        finally:
            store.close()
        m = month or res.get("count_month") or (self.month_edit.text().strip() or None)
        self.month_edit.blockSignals(True)
        self.month_edit.setText(str(m or ""))
        self.month_edit.blockSignals(False)
        app.log(f"Imported {os.path.basename(path)}: {res.get('parsed', 0)} count row(s), month {m}")
        return self.reconcile_current(month=m)

    def _import_dialog(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose CoPOS count file (INYYYYMM.TXT)", os.getcwd(),
            "CoPOS count files (IN*.txt *.txt);;All files (*)")
        if path:
            return self.import_count_file(path)
        return None

    def reconcile_staged(self):
        return self.reconcile_current()

    def apply_reconciliation(self, confirm=True):
        app = self.app
        rec = self.result or self.reconcile_current()
        if not rec or rec.get("error"):
            return rec or {"error": "no reconciliation"}
        variance = [e for e in rec.get("entries") or []
                    if e.get("status") == "variance" and abs(float(e.get("variance") or 0)) > 0]
        missing = [e for e in variance if not self.reasons.get(str(e.get("code") or ""))]
        if missing:
            msg = f"Variance reason required before applying: {len(missing)} row(s)"
            app.log(f"ERROR: {msg}")
            self.status.setText(msg)
            return {"error": msg}
        for e in rec.get("entries") or []:
            code = str(e.get("code") or "")
            if code in self.reasons:
                e["reason"] = self.reasons[code]
                e["reason_label"] = ql.cr.REASON_LABELS.get(e["reason"], e["reason"])
        if not variance:
            self.status.setText("No variance rows to apply — counted quantities match inventory.")
            return {"error": "no variance rows"}
        if confirm and app.ask_yes_no(
            "Confirm count reconciliation",
            f"Apply reconciled counts {rec.get('count_month', '')}?\n\n"
            f"{len(variance)} variance row(s) will update inventory quantity/shelf/back and align "
            "tracked Spoilage lots (date-preserving). Reasons are logged with the activity trail.\n\n"
            "A backup of the touched databases is saved first.",
        ) is False:
            app.log("Count reconciliation apply cancelled.")
            return {"error": "cancelled"}
        store = ql.BridgeStore(app.store_path)
        try:
            try:
                res = ql.cr.apply_count_reconciliation(
                    rec, app.barcode_dir, spoilage_path=self.spoilage_edit.text().strip() or None,
                    store=store, actor="CoPOS Bridge Count Reconciliation",
                    mapping=getattr(app, "mapping", None))
            except Exception as exc:  # noqa: BLE001
                app.log(f"ERROR applying counts: {exc}")
                self.status.setText(str(exc))
                return {"error": str(exc)}
        finally:
            store.close()
        msg = (f"Applied counts: {res['updated']} inventory row(s) updated, "
               f"{res['spoilage_reconciled']} spoilage lot set(s) reconciled; "
               f"backup {os.path.basename(res.get('backup_dir') or '')}")
        app.log(msg)
        self.status.setText(msg)
        self.reload_after = True
        app.reload_export_preview()
        self.reconcile_current()
        return res

    def _apply_clicked(self):
        try:
            res = self.apply_reconciliation(confirm=True)
        except Exception as exc:  # noqa: BLE001
            self.app.log(f"ERROR applying counts: {exc}")
            self.app.show_error("Count reconciliation failed", str(exc))
            return None
        if res and "error" not in res:
            self.app.show_info(
                "Counts applied",
                f"Inventory rows updated: {res['updated']}\n"
                f"Spoilage lots reconciled: {res['spoilage_reconciled']}\n"
                f"Backup: {res['backup_dir']}")
        return res

    def export_count_file(self, path, month=None):
        app = self.app
        try:
            catalog = ql.tr.load_local_catalog(app.barcode_dir)
            scope = app.selected_database_slugs()
            built = ql.cr.build_count_export(
                catalog, db_slugs=scope,
                month=month or self.month_edit.text().strip() or None)
            out = path if str(path).lower().endswith(".txt") else os.path.join(path, built["filename"])
            os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
            with open(out, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(built["text"])
        except Exception as exc:  # noqa: BLE001
            app.log(f"ERROR exporting counts: {exc}")
            self.status.setText(str(exc))
            return {"error": str(exc)}
        msg = (f"Wrote {out}: {built['summary']['rows']} item(s), "
               f"{built['summary']['units']} unit(s), month {built['month']}")
        app.log(msg)
        self.status.setText(msg)
        return {"file": os.path.abspath(out), **built["summary"], "month": built["month"]}

    def _export_dialog(self):
        default = os.path.join(os.getcwd(), f"IN{self.month_edit.text().strip() or _current_month()}.TXT")
        path, _ = QFileDialog.getSaveFileName(
            self, "Export CoPOS count file (INYYYYMM.TXT)", default,
            "CoPOS count files (IN*.txt);;All files (*)")
        if path:
            return self.export_count_file(path)
        return None


class PriceSyncTab(QWidget):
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
            "Price Sync / Drift Audit — compares Barcode Inventory SRP/Cost with CoPOS simulator "
            "items and sale windows. Pull updates local inventory (backed up); export writes "
            "IPTMP001.TXT for local → CoPOS differences. Read-only audit.", "muted", wrap=True))
        grid = QGridLayout()
        grid.addWidget(label("CoPOS simulator SQLite DB:", "muted"), 0, 0)
        self.copos_edit = QLineEdit(str(getattr(app, "copos_db", "") or ql.dc.default_copos_db_path()))
        grid.addWidget(self.copos_edit, 0, 1)
        grid.addWidget(button("DB file…", self._browse_copos_db), 0, 2)
        grid.setColumnStretch(1, 1)
        cl.addLayout(grid)
        row = QHBoxLayout()
        self.refresh_btn = button("Refresh price audit", self.refresh_price_sync, "primary")
        row.addWidget(self.refresh_btn)
        self.pull_btn = button("Pull CoPOS → inventory", self._pull_clicked, "primary")
        self.pull_btn.setEnabled(False)
        row.addWidget(self.pull_btn)
        self.export_btn = button("Export IPTMP001.TXT (inventory → CoPOS)…", self._export_dialog)
        self.export_btn.setEnabled(False)
        row.addWidget(self.export_btn)
        row.addStretch(1)
        cl.addLayout(row)
        self.status = label("Price Sync: click Refresh price audit.", "muted", wrap=True)
        cl.addWidget(self.status)
        root.addWidget(cfg)
        self.summary_label = label("", "subtitle", wrap=True)
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.summary_label)
        self.table = QTableWidget()
        headers = ["Code/UPC", "Description", "DB", "Local SRP", "CoPOS SRP", "Δ SRP",
                   "Local Cost", "CoPOS Cost", "Δ Cost", "Issues", "Sale window", "Action"]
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

    def refresh_price_sync(self):
        app = self.app
        try:
            catalog = ql.tr.load_local_catalog(app.barcode_dir)
            result = ql.ps.build_price_sync(catalog, self.copos_edit.text().strip(),
                                          mapping=getattr(app, "mapping", None))
        except Exception as exc:  # noqa: BLE001
            app.log(f"ERROR price sync: {exc}")
            self.status.setText(str(exc))
            return {"error": str(exc)}
        self.result = result
        s = result["summary"]
        msg = (
            f"Price sync as of {s['today']}: matched {s['matched']}/{s['local_items']}, "
            f"clean {s['clean']}, mismatches {s['mismatch_rows']} "
            f"(SRP {s['srp_mismatch']}, cost {s['cost_mismatch']}, missing {s['missing_price_rows']}), "
            f"sale expired {s['sale_expired_rows']}, active {s['sale_active_rows']}, "
            f"local-only {s['local_only']}, CoPOS-only {s['copos_only']}")
        app.log(msg)
        self.status.setText(msg)
        self.summary_label.setText(msg)
        rows = result.get("rows") or []
        _set_table(self.table, [
            "Code/UPC", "Description", "DB", "Local SRP", "CoPOS SRP", "Δ SRP",
            "Local Cost", "CoPOS Cost", "Δ Cost", "Issues", "Sale window", "Action"],
            [[r.get("upc", ""), r.get("description", ""), r.get("local_db", "") or "—",
              _money(r.get("srp_local")), _money(r.get("srp_copos")), _delta(r.get("srp_delta")),
              _money(r.get("cost_local")), _money(r.get("cost_copos")), _delta(r.get("cost_delta")),
              ", ".join(r.get("issues") or []) or (r.get("sale_issue") or ""),
              (f"{_money(r.get('sale', {}).get('sale_price'))} {r.get('sale', {}).get('sale_starts', '')}→"
               f"{r.get('sale', {}).get('sale_ends', '')}{' (expired)' if r.get('sale', {}).get('sale_expired') else ''}"
               if r.get("sale", {}).get("sale_price") else "—"),
              r.get("action", "")] for r in rows])
        self.pull_btn.setEnabled(any(r.get("can_pull_copos") and r.get("drift") for r in rows))
        self.export_btn.setEnabled(any(r.get("can_push_local") and r.get("drift") for r in rows))
        return result

    def pull_prices(self, confirm=True, fields=("srp", "cost")):
        app = self.app
        result = self.result or self.refresh_price_sync()
        if not result or result.get("error"):
            return result or {"error": "no price audit"}
        if confirm and app.ask_yes_no(
            "Confirm price pull from CoPOS",
            "Update local Barcode Inventory SRP/Cost from CoPOS for difference rows "
            f"({', '.join(fields)})?\n\nA backup of touched databases is saved first; "
            "only rows with CoPOS price differences are updated.",
        ) is False:
            app.log("Price pull cancelled.")
            return {"error": "cancelled"}
        store = ql.BridgeStore(app.store_path)
        try:
            res = ql.ps.apply_price_sync_to_inventory(
                result, app.barcode_dir, direction="copos_to_inventory",
                fields=fields, store=store, actor="CoPOS Bridge Price Sync",
                mapping=getattr(app, "mapping", None))
        except Exception as exc:  # noqa: BLE001
            app.log(f"ERROR pulling prices: {exc}")
            self.status.setText(str(exc))
            return {"error": str(exc)}
        finally:
            store.close()
        msg = (f"Applied price sync: {res['updated']} inventory row(s) updated "
               f"({', '.join(res['fields'])}), backup {os.path.basename(res.get('backup_dir') or '')}")
        app.log(msg)
        self.status.setText(msg)
        app.reload_export_preview()
        self.refresh_price_sync()
        return res

    def _pull_clicked(self):
        try:
            res = self.pull_prices(confirm=True)
        except Exception as exc:  # noqa: BLE001
            self.app.log(f"ERROR pulling prices: {exc}")
            self.app.show_error("Price sync failed", str(exc))
            return None
        if res and "error" not in res:
            self.app.show_info(
                "Price sync applied",
                f"Inventory rows updated: {res['updated']}\n"
                f"Fields: {', '.join(res['fields'])}\n"
                f"Backup: {res.get('backup_dir') or '—'}")
        return res

    def export_price_file(self, path=None, direction="local_to_copos"):
        app = self.app
        result = self.result or self.refresh_price_sync()
        if not result or result.get("error"):
            return result or {"error": "no price audit"}
        try:
            built = ql.ps.price_push_text(result, direction=direction)
            out = path or os.path.join(os.getcwd(), built["filename"])
            if os.path.isdir(out) or not str(out).lower().endswith(".txt"):
                out = os.path.join(str(out), built["filename"])
            os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
            with open(out, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(built["text"])
        except Exception as exc:  # noqa: BLE001
            app.log(f"ERROR exporting pricing file: {exc}")
            self.status.setText(str(exc))
            return {"error": str(exc)}
        msg = f"Wrote {out}: {built['summary']['rows']} pricing row(s) ({direction})"
        app.log(msg)
        self.status.setText(msg)
        return {"file": os.path.abspath(out), **built["summary"]}

    def _export_dialog(self):
        result = self.result or self.refresh_price_sync()
        if not result or result.get("error"):
            return None
        default = os.path.join(os.getcwd(), "IPTMP001.TXT")
        path, _ = QFileDialog.getSaveFileName(
            self, "Export CoPOS pricing file (IPTMP###.TXT)", default,
            "CoPOS pricing files (IPTMP*.TXT);;All files (*)")
        if path:
            return self.export_price_file(path)
        return None
