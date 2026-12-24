"""Amend CoPOS DB tab: permanently update a local CoPOS SQLite DB from CoPOS files."""
from __future__ import annotations

import os

from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from suiteqt.models import ListTableModel
from suiteqt.widgets import button, label, table_card
from suiteqt.tableview import notify

import qt_logic as ql
from qt_models import (
    AMEND_PLAN_COLUMNS,
    amend_plan_rows,
    configure_app_table,
)
from qt_widgets import panel


class AmendTab(QWidget):
    WARNING_TEXT = (
        "⚠  PERMANENT CoPOS DATABASE UPDATE — this tab writes directly to the "
        "selected CoPOS database (items / prices / movement figures). "
        "Nothing is written until you Preview and Confirm Apply. "
        "An automatic backup snapshot is saved before every apply; restore it "
        "from 'Amend backups…' (or Backups…) if needed."
    )
    GROUPS = [("product", "Product details"), ("pricing", "Pricing & sale prices"),
              ("movement", "Movement figures"), ("stock", "Stock quantities (QOH/reorder)")]

    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.amend_plan = None
        self._amend_sig = None
        self.available = ql.AMEND is not None
        self._build_ui()
        self.update_availability()

    # -- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        app = self.app
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        warn = QFrame()
        warn.setObjectName("amendWarn")
        warn.setStyleSheet(
            "QFrame#amendWarn { background: #FFF4E5; border: 1px solid #E0A13A; "
            "border-radius: 8px; }")
        wl = QVBoxLayout(warn)
        wl.setContentsMargins(10, 8, 10, 8)
        self.warning_label = label(self.WARNING_TEXT, wrap=True)
        self.warning_label.setStyleSheet("color: #7A4500; font-weight: 600;")
        wl.addWidget(self.warning_label)
        root.addWidget(warn)

        self.body = QWidget()
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(8)
        root.addWidget(self.body, 1)

        # target panel
        target_panel = panel()
        tl = QVBoxLayout(target_panel)
        tl.setContentsMargins(10, 8, 10, 8)
        tl.setSpacing(4)
        tl.addWidget(label(
            "1. Target CoPOS database (local SQLite items DB — backup is saved beside this file):",
            "muted", wrap=True))
        row = QHBoxLayout()
        self.db_edit = QLineEdit(str(app.copos_db or ""))
        row.addWidget(self.db_edit, 1)
        row.addWidget(button("DB file…", self._choose_amend_target))
        row.addWidget(button("Sim DB", self._use_sim_db_amend))
        row.addWidget(button("Backups…", self.show_backups))
        tl.addLayout(row)
        body_layout.addWidget(target_panel)

        # source file panel
        file_panel = panel()
        fl = QVBoxLayout(file_panel)
        fl.setContentsMargins(10, 8, 10, 8)
        fl.setSpacing(4)
        fl.addWidget(label(
            "2. CoPOS export file to apply — supports CoPOS 4.1 item .xlsx, ITEMS###.TXT item "
            "template, IPTMP###.TXT pricing, movement report, SA######.TXT sale file "
            "(one file per preview/apply):", "muted", wrap=True))
        frow = QHBoxLayout()
        self.file_edit = QLineEdit("")
        frow.addWidget(self.file_edit, 1)
        frow.addWidget(button("Choose file…", self._choose_amend_file))
        fl.addLayout(frow)
        self.file_info_label = label("No file selected", "muted", wrap=True)
        fl.addWidget(self.file_info_label)
        body_layout.addWidget(file_panel)

        # options panel
        options = panel()
        ol = QVBoxLayout(options)
        ol.setContentsMargins(8, 8, 8, 8)
        ol.setSpacing(5)
        group_row = QHBoxLayout()
        group_row.addWidget(label("3. Amend only selected field groups:", "muted"))
        self.group_checks: dict[str, QCheckBox] = {}
        self.amend_group_vars = {}
        for key, text in self.GROUPS:
            box = QCheckBox(text)
            box.setChecked(key != "stock")
            box.toggled.connect(self.clear_amend_plan)
            group_row.addWidget(box)
            self.group_checks[key] = box
            self.amend_group_vars[key] = ql.CheckVar(box)
        group_row.addStretch(1)
        self.allow_new_cb = QCheckBox("Allow creating new items (off by default)")
        self.allow_new_cb.setChecked(False)
        self.allow_new_cb.toggled.connect(self.clear_amend_plan)
        self.amend_allow_new_var = ql.CheckVar(self.allow_new_cb)
        group_row.addWidget(self.allow_new_cb)
        ol.addLayout(group_row)
        ol.addWidget(label(
            "Only non-empty values present in the file are applied — blanks never wipe existing "
            "CoPOS values. Pricing files update costs/SRP/case pricing; movement reports update "
            "sales_6mo / last-sold / date-added; stock quantities are off by default to protect "
            "counts. A backup snapshot is created before any write; Restore is available from "
            "Backups…", "muted", wrap=True))

        ack_row = QHBoxLayout()
        self.ack_cb = QCheckBox(
            "I understand this permanently updates the CoPOS database and an automatic backup "
            "is saved first (tick after reviewing the preview to enable Apply)")
        self.ack_cb.setChecked(False)
        self.ack_cb.toggled.connect(self.update_apply_state)
        self.amend_ack_var = ql.CheckVar(self.ack_cb)
        ack_row.addWidget(self.ack_cb, 1)
        self.preview_btn = button("Preview amendment", self.preview_amend)
        ack_row.addWidget(self.preview_btn)
        self.apply_btn = button("Apply amendment to CoPOS DB", self.apply_amend_clicked,
                                "primary")
        self.apply_btn.setEnabled(False)
        ack_row.addWidget(self.apply_btn)
        ol.addLayout(ack_row)
        body_layout.addWidget(options)

        # preview panel
        preview_panel = panel()
        pl = QVBoxLayout(preview_panel)
        pl.setContentsMargins(8, 6, 8, 6)
        pl.setSpacing(4)
        phead = QHBoxLayout()
        phead.addWidget(label(
            "CoPOS amendment preview  (permanent update plan)", "sectionTitle"))
        phead.addStretch(1)
        self.status_label = label(
            "Choose a CoPOS export file, then Preview amendment.", "muted")
        phead.addWidget(self.status_label)
        pl.addLayout(phead)
        self.amend_model = ListTableModel(AMEND_PLAN_COLUMNS, [])
        self.amend_view = QTableView()
        self.amend_view.setMinimumHeight(140)
        configure_app_table(self.amend_view, self.amend_model, AMEND_PLAN_COLUMNS,
                            stretch_key="changes")
        pl.addWidget(table_card(self.amend_view), 1)
        body_layout.addWidget(preview_panel, 1)

    # -- availability ----------------------------------------------------
    def update_availability(self) -> bool:
        self.available = ql.AMEND is not None
        if self.available:
            self.warning_label.setText(self.WARNING_TEXT)
            self.warning_label.setStyleSheet("color: #7A4500; font-weight: 600;")
            self.body.setEnabled(True)
        else:
            detail = ql.AMEND_ERROR or "module not found"
            self.warning_label.setText(
                "⚠  Amend CoPOS DB is unavailable: the optional upstream 'copos_amend' module "
                f"could not be loaded ({detail}). Other tabs still work; place copos_amend.py "
                "in the upstream copos-bridge repo to enable this tab.")
            self.warning_label.setStyleSheet("color: #7A4500; font-weight: 600;")
            self.body.setEnabled(False)
        self.update_apply_state()
        return self.available

    # -- state helpers ---------------------------------------------------
    def current_groups(self) -> list[str]:
        if ql.AMEND is None:
            return []
        return [g for g in ql.AMEND.AMEND_GROUPS if self.group_checks[g].isChecked()]

    def amend_signature(self):
        return (self.file_edit.text().strip(), self.db_edit.text().strip(),
                tuple(self.current_groups()), bool(self.allow_new_cb.isChecked()))

    def clear_amend_plan(self, *_, status: str | None = None):
        self.amend_plan = None
        self._amend_sig = None
        self.amend_model.set_rows([])
        self.ack_cb.setChecked(False)
        self.status_label.setText(
            status if status is not None
            else "Preview reset — click Preview amendment.")
        self.update_apply_state()

    def update_apply_state(self, *_):
        enabled = (self.available and bool(self.amend_plan)
                   and self.ack_cb.isChecked())
        self.apply_btn.setEnabled(enabled)

    # -- file / target pickers -------------------------------------------
    def _choose_amend_target(self):
        current = self.db_edit.text().strip()
        initial = os.path.dirname(current) if current else os.getcwd()
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a CoPOS SQLite database to amend", initial,
            "SQLite databases (*.db *.sqlite *.sqlite3);;All files (*)")
        if path:
            self.db_edit.setText(path)
            self.clear_amend_plan()

    def _use_sim_db_amend(self):
        sim = ql.sim_db_path()
        if not os.path.isfile(sim):
            self.app.log(f"Simulator database not found: {sim}")
            return
        self.db_edit.setText(sim)
        self.clear_amend_plan()

    def show_backups(self):
        return self.app.show_backups_dialog(
            base_dir=self.db_edit.text().strip() or self.app.barcode_dir)

    def _choose_amend_file(self):
        current = self.file_edit.text().strip()
        initial = os.path.dirname(current) if current else os.getcwd()
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a CoPOS export file to apply", initial,
            "CoPOS files (*.TXT *.txt *.TSV *.tsv *.xlsx *.xlsm);;All files (*)")
        if path:
            self.set_amend_file(path)

    def set_amend_file(self, path: str) -> None:
        self.file_edit.setText(path)
        self.clear_amend_plan()
        if ql.AMEND is None:
            self.file_info_label.setText(
                f"{os.path.basename(path)} · amend module unavailable")
            return
        try:
            parsed = ql.AMEND.parse_amend_file(path)
            self.file_info_label.setText(
                f"{os.path.basename(path)} · detected: {parsed['label']} · "
                f"{len(parsed['rows'])} row(s)")
            self.app.log(f"Amend source: {os.path.basename(path)} "
                         f"({parsed['label']}, {len(parsed['rows'])} rows)")
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.file_info_label.setText(f"{os.path.basename(path)} · {exc}")
            self.app.log(f"ERROR reading amend file: {exc}")

    # -- preview / apply -------------------------------------------------
    def preview_amend(self):
        app = self.app
        if not self.available:
            self.status_label.setText(
                "Amend unavailable — the copos_amend module is not loaded.")
            return None
        path = self.file_edit.text().strip()
        db_path = self.db_edit.text().strip()
        if not path:
            self.status_label.setText("Choose a CoPOS export file first.")
            return None
        if not db_path:
            self.status_label.setText("Choose a target CoPOS database first.")
            return None
        try:
            parsed = ql.AMEND.parse_amend_file(path)
            groups = self.current_groups()
            if not groups:
                raise ValueError("Select at least one amend field group.")
            target_rows = ql.AMEND.load_copos_target_items(db_path)
            plan = ql.AMEND.build_amend_plan(
                parsed, target_rows, groups=groups,
                allow_new=bool(self.allow_new_cb.isChecked()))
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.status_label.setText(str(exc))
            app.log(f"ERROR previewing CoPOS amendment: {exc}")
            app.show_error("Amend preview failed", str(exc))
            return None
        self.amend_plan = plan
        self._amend_sig = self.amend_signature()
        self.ack_cb.setChecked(False)
        self.file_info_label.setText(
            f"{os.path.basename(path)} · detected: {parsed['label']} · "
            f"{len(parsed['rows'])} row(s)")
        self.render_plan(plan)
        self.update_apply_state()
        return plan

    def render_plan(self, plan: dict) -> None:
        entries = plan.get("entries") or []
        rows = amend_plan_rows(plan, limit=600)
        self.amend_model.set_rows(rows)
        counts = plan["counts"]
        self.status_label.setText(
            f"{plan.get('kind', '')} · {counts['source_rows']} rows · "
            f"{counts['update']} update · {counts['unchanged']} unchanged · "
            f"{counts['new']} new · {counts['unknown']} unknown")
        notify(self, f"Amend preview: {counts['update']} update · {counts['new']} new · "
                     f"{counts['unknown']} unknown", "info")
        meta = (f"{plan.get('label', '')}: {counts['source_rows']} row(s), "
                f"{counts['update']} update(s), {counts['unchanged']} unchanged, "
                f"{counts['new']} new, {counts['unknown']} unknown, "
                f"{counts['errors']} error(s).")
        if len(entries) > len(rows):
            meta += (f" Showing first {len(rows)} of {len(entries)} entries; "
                     "Apply processes all.")
        self.app.log(meta)
        for warning in plan.get("warnings") or []:
            self.app.log(f"  WARN: {warning}")

    def apply_amend_clicked(self):
        app = self.app
        if not self.available:
            return {"error": "copos_amend module unavailable"}
        if not self.ack_cb.isChecked():
            app.show_warning(
                "Confirm acknowledgement",
                "Tick the acknowledgement checkbox after reviewing the preview before applying.")
            return {"error": "acknowledgement required"}
        if not self.amend_plan or self._amend_sig != self.amend_signature():
            plan = self.preview_amend()
            if not plan:
                return {"error": "no amendment plan"}
            if not self.ack_cb.isChecked():
                app.show_warning(
                    "Confirm acknowledgement",
                    "Tick the acknowledgement checkbox after reviewing the preview "
                    "before applying.")
                return {"error": "acknowledgement required"}
        plan = self.amend_plan
        target = self.db_edit.text().strip()
        counts = plan.get("counts") or {}
        updates = int(counts.get("update", 0) or 0)
        new_count = int(counts.get("new", 0) or 0) if plan.get("allow_new") else 0
        if not updates and not new_count:
            app.show_info("Amend CoPOS DB",
                          "There are no changes to apply (nothing would be written).")
            app.log("Amend: no changes to apply — CoPOS database untouched.")
            return {"updated": 0, "added": 0, "unchanged": counts.get("unchanged", 0)}
        message = (
            "PERMANENTLY amend CoPOS database?\n\n"
            f"Target: {target}\n"
            f"Source file: {os.path.basename(plan.get('source_file') or '')}\n"
            f"Updates: {updates} existing item(s) ({counts.get('changed_fields', 0)} field change(s))\n"
            f"New items: {new_count}\n"
            f"Skipped/unknown: {counts.get('unknown', 0)}\n\n"
            "This writes directly to the CoPOS database. An automatic backup snapshot will be "
            "saved before any row is written; you can restore it from Amend backups… / Backups….\n\n"
            "Continue?")
        if not app.ask_yes_no("Confirm CoPOS database amendment", message):
            app.log("Amend cancelled — no changes written.")
            return {"error": "cancelled"}
        try:
            store = ql.BridgeStore(app.store_path)
            try:
                res = ql.AMEND.apply_copos_amend(plan, target, store=store)
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            app.log(f"ERROR applying CoPOS amendment: {exc}")
            notify(self, f"Amend failed: {exc}", "error")
            app.show_error("Amend failed", str(exc))
            return {"error": str(exc)}
        app.log(f"Amended CoPOS database {os.path.basename(target)}: {res['updated']} updated, "
                f"{res['added']} added, {res['unchanged']} unchanged.")
        if res.get("backup_dir"):
            app.log(f"  Backup saved to {res['backup_dir']}")
            app.log("  Restore via Amend backups… / Backups… if needed.")
        applied_status = (
            f"Applied: {res['updated']} updated · {res['added']} added — backup saved "
            f"{os.path.basename(res.get('backup_dir') or '')} (restore from Backups…)")
        self.clear_amend_plan(status=applied_status)
        notify(self, f"Amend applied: {res['updated']} updated · {res['added']} added", "success")
        app.log(f"  Selected fields: {', '.join(plan.get('selected_fields') or [])}")
        app.show_info(
            "CoPOS database amended",
            f"Updated {res['updated']} item(s), added {res['added']} new item(s), "
            f"{res['unchanged']} unchanged.\n\n"
            f"Automatic backup saved to:\n{res.get('backup_dir') or '(none)'}\n\n"
            "Use Amend backups… / Backups… to restore if needed.")
        try:
            app.reload_export_preview()
        except Exception:
            pass
        return res


__all__ = ["AmendTab"]
