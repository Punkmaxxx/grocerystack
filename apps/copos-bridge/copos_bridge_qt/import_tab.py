"""Import ← CoPOS tab: stage CoPOS files, preview plan, apply merge + counts."""
from __future__ import annotations

import os

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from suiteqt.models import ListTableModel
from suiteqt.widgets import button, label, table_card
from suiteqt.tableview import notify

import qt_logic as ql
from qt_models import (
    IMPORT_PLAN_COLUMNS,
    MOVEMENT_TOP_COLUMNS,
    configure_app_table,
    import_plan_rows,
    movement_top_rows,
)
from qt_widgets import ScopeBoxes, panel


class ImportTab(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.import_files: list[str] = []
        self.plan = None
        self._plan_sig = None
        self.counts_comparison = None
        self.daily_preview = None
        self.setAcceptDrops(True)
        self._build_ui()

    # -- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        app = self.app
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # source panel
        source_panel = panel()
        sl = QVBoxLayout(source_panel)
        sl.setContentsMargins(10, 8, 10, 8)
        sl.setSpacing(4)
        sl.addWidget(label(
            "Database / source (aisle databases folder or .db file):", "muted"))
        row = QHBoxLayout()
        self.barcode_edit = QLineEdit(str(app.barcode_dir))
        row.addWidget(self.barcode_edit, 1)
        row.addWidget(button("Folder…", self._browse_barcode_dir))
        row.addWidget(button("DB file…", self._browse_database_file))
        row.addWidget(button("Barcode DBs", self._use_barcode_folder))
        row.addWidget(button("Reload", self._reload_barcode_dir))
        sl.addLayout(row)
        sl.addWidget(label(
            "Choose the barcode-inventory databases folder to select aisle databases below; "
            "choose copos-sim.db only when targeting the simulator store.", "muted", wrap=True))
        root.addWidget(source_panel)

        # files panel
        files_panel = panel()
        fl = QVBoxLayout(files_panel)
        fl.setContentsMargins(8, 6, 8, 6)
        fl.setSpacing(4)
        fhead = QHBoxLayout()
        fhead.addWidget(label(
            "CoPOS files to import  (items, categories, pricing, sale files, movement, counts, TLOG)",
            "sectionTitle"))
        fhead.addStretch(1)
        fhead.addWidget(button("Add files…", self._add_files_clicked))
        fhead.addWidget(button("Remove selected", self._remove_selected_clicked))
        fhead.addWidget(button("Clear", self.clear_import_files))
        fl.addLayout(fhead)
        self.file_list = QListWidget()
        self.file_list.setFixedHeight(78)
        fl.addWidget(self.file_list)
        root.addWidget(files_panel)

        # scope panel
        scope_panel = panel()
        scl = QHBoxLayout(scope_panel)
        scl.setContentsMargins(10, 6, 10, 6)
        scl.addWidget(label("Databases to match/update (import scope):", "muted"))
        self.scope_boxes = ScopeBoxes(app.set_database_scope)
        scl.addWidget(self.scope_boxes, 1)
        root.addWidget(scope_panel)

        # options panel
        options = panel()
        ol = QVBoxLayout(options)
        ol.setContentsMargins(8, 8, 8, 8)
        ol.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.addWidget(label("Target database for new items:", "muted"))
        self.target_combo = QComboBox()
        self.target_combo.setMinimumWidth(170)
        self.target_combo.addItem(app.mapping.data.get("target_label", "copos-import"))
        top_row.addWidget(self.target_combo)
        self.overwrite_cb = QCheckBox("Overwrite existing fields")
        self.overwrite_qty_cb = QCheckBox("Overwrite quantities")
        self.apply_new_cb = QCheckBox("Create new items")
        self.movement_default_cb = QCheckBox("Movement UPCs → Default")
        self.movement_default_cb.setChecked(True)
        self.movement_default_cb.setToolTip(
            "Automatically add unmatched UPCs/PLUs from a movement report to the Default database for manual sorting.")
        self.movement_default_var = ql.CheckVar(self.movement_default_cb)
        self.overwrite_var = ql.CheckVar(self.overwrite_cb)
        self.overwrite_qty_var = ql.CheckVar(self.overwrite_qty_cb)
        self.apply_new_var = ql.CheckVar(self.apply_new_cb)
        top_row.addWidget(self.overwrite_cb)
        top_row.addWidget(self.overwrite_qty_cb)
        top_row.addWidget(self.apply_new_cb)
        top_row.addWidget(self.movement_default_cb)
        top_row.addStretch(1)
        top_row.addWidget(button("Preview import", self.preview_import))
        top_row.addWidget(button("Apply import", self._apply_clicked, "primary"))
        ol.addLayout(top_row)

        fields_head = QHBoxLayout()
        fields_head.addWidget(label("Import only these fields:", "muted"))
        fields_head.addStretch(1)
        fields_head.addWidget(button("Vendors only", self._select_vendors_only))
        fields_head.addWidget(button("Costs only", self._select_costs_only))
        fields_head.addWidget(button("Prices only", self._select_prices_only))
        fields_head.addWidget(button("All fields", self._select_all_fields))
        ol.addLayout(fields_head)

        fields_host = QWidget()
        field_grid = QGridLayout(fields_host)
        field_grid.setContentsMargins(0, 0, 0, 0)
        field_grid.setHorizontalSpacing(16)
        field_grid.setVerticalSpacing(2)
        self.field_checks: dict[str, QCheckBox] = {}
        for index, key in enumerate(ql.tr.ALL_IMPORT_FIELDS):
            spec = ql.tr.FIELD_SPECS[key]
            box = QCheckBox(spec.get("gui_label", spec["label"]))
            # CoPOS has no working inventory: its QOH is a stale reference only.
            # Barcode Inventory owns real-world counts, so Qty stays unchecked by default.
            box.setChecked(key != "qty_on_hand")
            field_grid.addWidget(box, index // 4, index % 4)
            self.field_checks[key] = box
        ol.addWidget(fields_host)

        self.fields_hint = label(
            "CoPOS headings → fields:  Description → Title · Brand Code → Brand · "
            "Vendor Code → Vendor · Item Category Code → Category · Pack Size → Size · "
            "Unit SRP → Price · Unit Cost → Cost · Inventory QOH → Qty (reference only; "
            "CoPOS has no working inventory — Barcode Inventory owns real stock counts, so Qty is off by default). "
            "Untick anything you don't want written; tick 'Overwrite existing fields' to amend "
            "differing vendor/cost/price values. Create new items is off by default; if you turn "
            "it on, Apply asks you to confirm the number of new items.", "muted", wrap=True)
        ol.addWidget(self.fields_hint)

        counts_row = QHBoxLayout()
        counts_row.addWidget(button("Compare counts", self._compare_counts_clicked))
        counts_row.addWidget(button("Apply counts", self._apply_counts_clicked, "primary"))
        self.counts_status = label(
            "Counts: add INYYYYMM.TXT then Compare counts.", "muted", wrap=True)
        counts_row.addWidget(self.counts_status, 1)
        ol.addLayout(counts_row)

        daily_row = QHBoxLayout()
        daily_row.addWidget(button("Preview daily movement", self.preview_daily_movement))
        self.daily_apply_btn = button("Apply daily movement", self._apply_daily_clicked, "primary")
        self.daily_apply_btn.setEnabled(False)
        daily_row.addWidget(self.daily_apply_btn)
        self.daily_add_default_cb = QCheckBox("Add new UPCs to Default")
        self.daily_add_default_cb.setChecked(True)
        self.daily_add_default_cb.setToolTip(
            "Automatically add unmatched UPCs/PLUs from the movement report to the Default database for manual sorting.")
        self.daily_add_default_cb.toggled.connect(self._daily_default_toggled)
        daily_row.addWidget(self.daily_add_default_cb)
        self.daily_status = label(
            "Daily movement: add a CoPOS Option 3.21 report then Preview daily movement.",
            "muted", wrap=True)
        daily_row.addWidget(self.daily_status, 1)
        ol.addLayout(daily_row)
        root.addWidget(options)

        # preview panel
        preview_panel = panel()
        pl = QVBoxLayout(preview_panel)
        pl.setContentsMargins(8, 6, 8, 6)
        pl.setSpacing(4)
        phead = QHBoxLayout()
        phead.addWidget(label(
            "Import preview  (matched / new / conflicts)", "sectionTitle"))
        phead.addStretch(1)
        self.import_status = label("No files selected", "muted")
        phead.addWidget(self.import_status)
        pl.addLayout(phead)
        self.movement_top_label = label(
            "Movement preview — top 10 products", "sectionTitle")
        self.movement_top_label.setVisible(False)
        pl.addWidget(self.movement_top_label)
        self.movement_top_model = ListTableModel(MOVEMENT_TOP_COLUMNS, [])
        self.movement_top_view = QTableView()
        self.movement_top_view.setMinimumHeight(110)
        configure_app_table(self.movement_top_view, self.movement_top_model,
                            MOVEMENT_TOP_COLUMNS)
        self.movement_top_card = table_card(self.movement_top_view)
        self.movement_top_card.setVisible(False)
        pl.addWidget(self.movement_top_card)
        self.import_model = ListTableModel(IMPORT_PLAN_COLUMNS, [])
        self.import_view = QTableView()
        self.import_view.setMinimumHeight(130)
        configure_app_table(self.import_view, self.import_model, IMPORT_PLAN_COLUMNS)
        pl.addWidget(table_card(self.import_view), 1)
        root.addWidget(preview_panel, 1)

        self.import_log_status = label("", "muted", wrap=True)
        root.addWidget(self.import_log_status)

    # -- shared state sync -----------------------------------------------
    def _show_movement_top(self, rows, title: str = "Movement preview — top 10 products"):
        """Render the movement top-10 breakdown above the import plan."""
        normalized = movement_top_rows(list(rows or [])[:10])
        if not normalized:
            self._clear_movement_top()
            return []
        self.movement_top_label.setText(title)
        self.movement_top_label.setVisible(True)
        self.movement_top_model.set_rows(normalized)
        self.movement_top_card.setVisible(True)
        return normalized

    def _clear_movement_top(self):
        self.movement_top_model.set_rows([])
        self.movement_top_card.setVisible(False)
        self.movement_top_label.setVisible(False)

    def _merge_movement_top(self, collected: list[dict], rows) -> list[dict]:
        by_code = {str(r.get("code") or ""): r for r in collected}
        for row in rows or []:
            by_code[str(row.get("code") or "")] = row
        merged = sorted(
            by_code.values(),
            key=lambda r: (
                -float(r.get("units", r.get("qty_sold", r.get("sold_6mo")) or 0)),
                str(r.get("code") or ""),
            ),
        )
        return merged[:10]

    def current_barcode_dir(self) -> str:
        return self.barcode_edit.text().strip() or self.app.barcode_dir

    def set_barcode_dir(self, path) -> None:
        self.barcode_edit.blockSignals(True)
        self.barcode_edit.setText(str(path or ""))
        self.barcode_edit.blockSignals(False)

    def _reload_barcode_dir(self):
        """Reload using this tab's path box, syncing both tabs like Tk."""
        path = self.current_barcode_dir()
        self.app.barcode_dir = path
        self.set_barcode_dir(path)
        self.app.export_tab.set_barcode_dir(path)
        return self.app.reload_export_preview()

    def rebuild_scope_boxes(self, databases: list[dict]) -> None:
        self.scope_boxes.rebuild(databases, self.app.db_scope_state)

    def set_scope_box(self, slug: str, checked: bool, source=None) -> None:
        self.scope_boxes.set_checked(slug, checked, source)

    def update_target_choices(self, catalog: dict) -> None:
        """Mirror upstream reload_export_preview target dropdown logic."""
        app = self.app
        combo = self.target_combo
        current = combo.currentText().strip()
        if catalog.get("backend") == "copos_db":
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("copos-sim")
            combo.setEnabled(False)
            combo.blockSignals(False)
            return
        combo.setEnabled(True)
        selected = app.selected_database_slugs()
        allowed = set(selected) if selected is not None else None
        scope_dbs = [d for d in catalog.get("databases", [])
                     if allowed is None or (d.get("slug") or "") in allowed]
        labels = [d.get("label") or d.get("slug") or "" for d in scope_dbs]
        target_default = app.mapping.data.get("target_label", "copos-import")
        if selected is None:
            if target_default not in labels:
                labels.append(target_default)
            if "copos-import" not in labels and target_default != "copos-import":
                labels.append("copos-import")
            if current not in labels:
                current = target_default if target_default in labels else (
                    labels[0] if labels else "copos-import")
        else:
            if current not in labels:
                current = labels[0] if labels else "copos-import"
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(labels)
        index = combo.findText(current)
        if index < 0:
            combo.addItem(current)
            index = combo.findText(current)
        combo.setCurrentIndex(index)
        combo.blockSignals(False)

    def invalidate_for_scope_change(self) -> None:
        self.plan = None
        self._plan_sig = None
        self.import_model.set_rows([])
        self.import_status.setText("Scope changed — preview import again")
        self.counts_comparison = None
        self.daily_preview = None
        if hasattr(self, "counts_status"):
            self.counts_status.setText("Counts: scope changed — Compare counts again.")
        if hasattr(self, "daily_status"):
            self.daily_status.setText("Daily movement: scope changed — Preview daily movement again.")
        if hasattr(self, "daily_apply_btn"):
            self.daily_apply_btn.setEnabled(False)

    # -- file list -------------------------------------------------------
    # -- drag & drop CoPOS files -----------------------------------------
    @staticmethod
    def _local_url_paths(mime_data) -> list[str]:
        if not mime_data.hasUrls():
            return []
        return [u.toLocalFile() for u in mime_data.urls()
                if u.isLocalFile() and u.toLocalFile()]

    def dragEnterEvent(self, event):  # noqa: N802 - Qt API
        if self._local_url_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):  # noqa: N802 - Qt API
        if self._local_url_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):  # noqa: N802 - Qt API
        paths = self._local_url_paths(event.mimeData())
        if not paths:
            event.ignore()
            return
        added = self.add_import_files(paths)
        if added:
            notify(self, f"Added {added} file(s) to import", "success")
            self.preview_import()
        event.acceptProposedAction()

    def _add_files_clicked(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Choose CoPOS files",
            self.current_barcode_dir() if os.path.isdir(self.current_barcode_dir()) else "",
            "CoPOS files (*.TXT *.txt *.TSV *.tsv *.xlsx *.xlsm);;All files (*)")
        if paths:
            self.add_import_files(list(paths))

    def add_import_files(self, paths) -> int:
        app = self.app
        added = 0
        for path in paths or []:
            path = os.path.abspath(str(path))
            if not path or path in self.import_files:
                continue
            if not os.path.isfile(path):
                app.log(f"Not a file: {path}")
                continue
            low = path.lower()
            if low.endswith(".xls"):
                app.log("Unsupported legacy .xls workbook (convert to .xlsx): "
                        f"{os.path.basename(path)}")
                continue
            kind = "items" if low.endswith((".xlsx", ".xlsm")) else ql.fmt.detect_kind(path)
            self.import_files.append(path)
            self.file_list.addItem(f"{os.path.basename(path)}  —  {kind}")
            app.log(f"Added {os.path.basename(path)} (detected: {kind})")
            added += 1
        self.plan = None
        self._plan_sig = None
        self.import_model.set_rows([])
        self.import_log_status.setText(f"{len(self.import_files)} file(s) selected")
        return added

    def remove_selected_files(self) -> int:
        selected = sorted(
            {self.file_list.row(item) for item in self.file_list.selectedItems()},
            reverse=True)
        removed = 0
        for index in selected:
            self.file_list.takeItem(index)
            if 0 <= index < len(self.import_files):
                self.import_files.pop(index)
                removed += 1
        self.plan = None
        self._plan_sig = None
        self.import_model.set_rows([])
        self.import_log_status.setText(f"{len(self.import_files)} file(s) selected")
        return removed

    def remove_import_file(self, path: str) -> bool:
        target = os.path.abspath(str(path))
        if target not in self.import_files:
            return False
        index = self.import_files.index(target)
        self.import_files.pop(index)
        self.file_list.takeItem(index)
        self.plan = None
        self._plan_sig = None
        self.import_model.set_rows([])
        self.import_log_status.setText(f"{len(self.import_files)} file(s) selected")
        return True

    def _remove_selected_clicked(self):
        self.remove_selected_files()

    def clear_import_files(self) -> None:
        self.import_files = []
        self.file_list.clear()
        self.plan = None
        self._plan_sig = None
        self.import_model.set_rows([])
        self.import_status.setText("No files selected")
        self.import_log_status.setText("")

    # -- field selection -------------------------------------------------
    def selected_import_fields(self):
        selected = sorted(k for k in ql.tr.ALL_IMPORT_FIELDS
                          if self.field_checks[k].isChecked())
        if not selected:
            raise ValueError(
                "Select at least one field to import (or click 'All fields').")
        if len(selected) == len(ql.tr.ALL_IMPORT_FIELDS):
            return None
        return selected

    def set_import_fields(self, keys=None) -> None:
        resolved = ql.tr.resolve_field_selection(keys) if keys is not None else None
        allowed = (set(ql.tr.ALL_IMPORT_FIELDS) if resolved is None
                   else set(resolved))
        for key, box in self.field_checks.items():
            box.setChecked(key in allowed)

    def _select_all_fields(self):
        self.set_import_fields(None)

    def _select_vendors_only(self):
        self.set_import_fields(["vendor"])

    def _select_costs_only(self):
        self.set_import_fields(["cost"])

    def _select_prices_only(self):
        self.set_import_fields(["price"])

    # -- plan signature --------------------------------------------------
    def _plan_signature(self):
        try:
            fields = tuple(self.selected_import_fields() or ())
        except ValueError:
            fields = ()
        return (tuple(self.import_files), fields,
                tuple(self.app.selected_database_slugs() or ()),
                self.target_combo.currentText().strip(), self.current_barcode_dir(),
                bool(self.movement_default_cb.isChecked()))

    # -- preview / apply -------------------------------------------------
    def preview_import(self):
        """Import selected files into the staging store and build the merge plan."""
        app = self.app
        if not self.import_files:
            app.log("Add CoPOS files before previewing an import.")
            return None
        try:
            selected_fields = self.selected_import_fields()
        except ValueError as exc:
            app.log(f"ERROR: {exc}")
            self.import_log_status.setText(str(exc))
            notify(self, str(exc), "error")
            return None
        app.barcode_dir = self.current_barcode_dir()
        self.set_barcode_dir(app.barcode_dir)
        app.export_tab.set_barcode_dir(app.barcode_dir)
        app.export_tab.sync_mapping_config()
        store = ql.BridgeStore(app.store_path)
        try:
            collected_items: list[dict] = []
            movement_rows: list[dict] = []
            movement_top: list[dict] = []
            movement_label = "Movement preview — top 10 products"
            for path in self.import_files:
                base = os.path.basename(path)
                low = path.lower()
                # XLSX workbooks are CoPOS 4.1 Item Database exports.  The
                # upstream add_import_files labels them "items", while
                # copos_formats.detect_kind reads text and classifies a binary
                # .xlsx as "unknown"; force the item kind here (parity fix).
                kind = "items" if low.endswith((".xlsx", ".xlsm")) else ql.fmt.detect_kind(path)
                try:
                    if kind == "items":
                        if low.endswith((".xlsx", ".xlsm")):
                            items, meta = ql.tr.parse_copos_items_xlsx_file(path)
                            app.log(f"{base}: CoPOS XLSX parsed={len(items)} "
                                    f"sheet={meta.get('sheet', '')}")
                        else:
                            items = ql.tr.parse_copos_items_file(path)
                        collected_items.extend(items)
                        res = store.upsert_items(items, source_file=base)
                        app.log(f"{base}: items parsed={len(items)} added={res['added']} "
                                f"updated={res['updated']}")
                    else:
                        res = ql.tr.import_any_file(path, kind, store)
                        if res.get("error"):
                            app.log(f"{base}: {res['error']}")
                        else:
                            bits = ", ".join(
                                f"{k}={v}" for k, v in res.items()
                                if k in ("parsed", "added", "updated", "rows", "headers",
                                         "lines", "parsed_transactions", "count_month"))
                            app.log(f"{base}: {kind} imported ({bits})")
                            if kind == "daily_movement":
                                movement_label = (
                                    "Movement preview — top 10 products by Qty Sold "
                                    f"({res.get('period_start', '')} → {res.get('period_end', '')})")
                                movement_top = self._merge_movement_top(
                                    movement_top, res.get("top_products") or [])
                            elif kind == "movement":
                                movement_label = "Movement preview — top 10 products by 6-month units sold"
                                movement_top = self._merge_movement_top(
                                    movement_top, res.get("top_products") or [])
                                try:
                                    movement_rows.extend(
                                        ql.fmt.parse_movement_text(ql.fmt._read_text(path)))
                                except OSError:
                                    pass
                except Exception as exc:  # noqa: BLE001 - shown in the activity log
                    app.log(f"ERROR importing {base}: {exc}")
            if movement_top:
                self._show_movement_top(movement_top, movement_label)
            if not collected_items and store.items():
                collected_items = [ql.stored_row_to_item(r) for r in store.items()]
                app.log(f"No item file selected; previewing {len(collected_items)} staged "
                        "CoPOS items")
            try:
                catalog = ql.tr.load_local_catalog(app.barcode_dir)
            except Exception as exc:  # noqa: BLE001 - shown in GUI
                app.log(f"ERROR loading local databases: {exc}")
                return None
            app.catalog = catalog
            full_catalog = catalog
            app.refresh_scope_vars()
            scope = app.selected_database_slugs()
            if scope == []:
                app.log("ERROR: Select at least one database in the import scope bar.")
                self.import_status.setText("No databases selected")
                return None
            catalog = ql.tr.filter_catalog(catalog, scope) if scope is not None else catalog
            app.mapping.ensure_categories(app.catalog["categories"])
            cats_by_code = {c["code"]: dict(c) for c in store.categories()}
            plan = ql.tr.build_import_plan(
                collected_items, catalog, app.mapping, cats_by_code,
                fields=selected_fields, db_slugs=scope)
            movement_default_items = []
            if movement_rows and self.movement_default_cb.isChecked():
                movement_default_items = ql.tr.mvd.build_new_items(
                    movement_rows, ql.tr.mvd.catalog_existing_keys(full_catalog),
                    source="movement")
            plan["movement_default_items"] = movement_default_items
            plan["movement_default_count"] = len(movement_default_items)
            if movement_default_items:
                app.log("New movement UPCs → Default database: "
                        f"{len(movement_default_items)} item(s) will be added "
                        f"({', '.join(it['upc'] for it in movement_default_items[:8])}"
                        f"{'…' if len(movement_default_items) > 8 else ''})")
            self.plan = plan
            self._plan_sig = self._plan_signature()
            self.render_plan(plan)
            return plan
        finally:
            store.close()

    def render_plan(self, plan: dict) -> None:
        self.import_model.set_rows(import_plan_rows(plan))
        counts = plan["counts"]
        default_txt = (f" · {plan['movement_default_count']} movement new → Default"
                       if plan.get("movement_default_count") else "")
        self.import_status.setText(
            f"{counts['matched']} matched · {counts['new']} new · "
            f"{counts['conflicts']} conflicts · {counts['duplicate_copos']} CoPOS duplicates{default_txt}")
        notify(self, f"Preview ready: {counts['matched']} matched · "
                     f"{counts['new']} new · {counts['conflicts']} conflicts", "info")
        fields_txt = ql.tr.field_selection_label(plan.get("selected_fields"))
        self.import_log_status.setText(
            f"Fields: {fields_txt} · Preview: {len(plan['entries'])} CoPOS items compared "
            f"against {plan['local_rows']} local rows. Conflict rows list differing fields; "
            "check 'Overwrite existing fields' to replace them.")

    def apply_import(self):
        """Apply the current previewed plan (re-previews if files or fields changed)."""
        app = self.app
        try:
            current_fields = self.selected_import_fields()
        except ValueError as exc:
            app.log(f"ERROR: {exc}")
            self.import_log_status.setText(str(exc))
            notify(self, str(exc), "error")
            return {"error": str(exc)}
        if self.plan is None or self.plan.get("selected_fields") != current_fields:
            plan = self.preview_import()
            if plan is None:
                return {"error": "no import plan"}
        target_label = self.target_combo.currentText().strip() or "copos-import"
        signature = self._plan_signature()
        if getattr(self, "_plan_sig", None) != signature:
            plan = self.preview_import()
            if plan is None:
                return {"error": "no import plan"}
        store = ql.BridgeStore(app.store_path)
        try:
            res = ql.tr.apply_import_plan(
                self.plan, app.barcode_dir, target_label=target_label,
                mapping=app.mapping, overwrite=self.overwrite_cb.isChecked(),
                overwrite_qty=self.overwrite_qty_cb.isChecked(),
                apply_new=self.apply_new_cb.isChecked(), store=store,
                movement_default_items=self.plan.get("movement_default_items") or [])
        finally:
            store.close()
        app.log(f"Applied import → target {os.path.basename(res['target_db'])}: "
                f"{res['added']} added, {res['updated']} updated, {res['skipped']} skipped, "
                f"{res.get('default_added', 0)} movement item(s) added to Default, "
                f"{res['conflicts']} conflicts, {res['duplicates_copos']} CoPOS duplicates")
        app.log(f"  Fields applied: {ql.tr.field_selection_label(res.get('fields'))}")
        app.log(f"  Backup saved to {res['backup_dir']}")
        self.import_status.setText(
            f"Applied: {res['added']} added · {res['updated']} updated · "
            f"{res['skipped']} skipped · +{res.get('default_added', 0)} Default")
        notify(self, f"Import applied: {res['added']} added · {res['updated']} updated", "success")
        self.plan = None
        self._plan_sig = None
        app.reload_export_preview()
        return res

    def _apply_clicked(self):
        app = self.app
        if self.plan is None:
            if not self.import_files:
                app.show_info("CoPOS Bridge", "Add CoPOS files first.")
                return None
            self.preview_import()
        if self.plan is None:
            return None
        if self.apply_new_cb.isChecked():
            new_count = int((self.plan.get("counts") or {}).get("new", 0) or 0)
            target_label = self.target_combo.currentText().strip() or "copos-import"
            if not app.ask_yes_no(
                "Confirm new items",
                f"Are you sure you want to write {new_count} new items?\n\n"
                f"Target database for new items: {target_label}\n"
                "Untick 'Create new items' if you only want to update existing products.",
            ):
                app.log("Import cancelled — new items confirmation declined.")
                return None
        try:
            res = self.apply_import()
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            app.log(f"ERROR applying import: {exc}")
            app.show_error("Import failed", str(exc))
            return None
        if "error" not in res:
            app.show_info(
                "Import applied",
                f"Added {res['added']}, updated {res['updated']}, skipped {res['skipped']}.\n"
                f"Backup: {res['backup_dir']}")
        return res

    # -- counts ----------------------------------------------------------
    def _counts_catalog_scope(self):
        app = self.app
        app.barcode_dir = self.current_barcode_dir()
        catalog = ql.tr.load_local_catalog(app.barcode_dir)
        app.catalog = catalog
        app.refresh_scope_vars()
        scope = app.selected_database_slugs()
        if scope == []:
            raise ValueError("Select at least one database in the import scope bar.")
        return catalog, scope

    def compare_counts_preview(self, month=None):
        """Compare staged CoPOS count files with local QOH for the selected databases."""
        app = self.app
        store = ql.BridgeStore(app.store_path)
        try:
            try:
                catalog, scope = self._counts_catalog_scope()
            except Exception as exc:  # noqa: BLE001 - shown in GUI
                app.log(f"ERROR loading local databases: {exc}")
                self.counts_status.setText(str(exc))
                return {"error": str(exc)}
            scoped = ql.tr.filter_catalog(catalog, scope) if scope is not None else catalog
            comparison = ql.tr.compare_counts(store, scoped, app.mapping,
                                              count_month=month, db_slugs=scope)
            self.counts_comparison = comparison
            totals = comparison["totals"]
            message = (
                f"Counts month {comparison.get('count_month') or '(none)'}: "
                f"matched {totals['matched']}, unknown {totals['unknown']}, "
                f"variances {totals['variance_rows']} "
                f"(local {totals['local_qty']:.0f} / CoPOS {totals['copos_qty']:.0f})")
            app.log(message)
            for entry in comparison["entries"][:40]:
                if entry["status"] == "unknown":
                    app.log(f"  {entry['item_code']}: unknown CoPOS qty={entry['copos_qty']:g}")
                elif entry["status"] == "variance":
                    local = entry.get("local") or {}
                    app.log(f"  {entry['item_code']}: {local.get('db', '')} "
                            f"local={entry['local_qty']:g} CoPOS={entry['copos_qty']:g} "
                            f"delta={entry['delta']:+g}")
            self.counts_status.setText(message)
            return comparison
        finally:
            store.close()

    def _compare_counts_clicked(self):
        self.compare_counts_preview()

    def apply_counts_import(self):
        """Apply the last count comparison to the selected local databases (backed up)."""
        app = self.app
        comparison = self.counts_comparison
        if comparison is None:
            comparison = self.compare_counts_preview()
        if not comparison or comparison.get("error") or not comparison.get("entries"):
            return {"error": "No count comparison available (stage an INYYYYMM.TXT file first)."}
        store = ql.BridgeStore(app.store_path)
        try:
            res = ql.tr.apply_counts(comparison, app.barcode_dir, store)
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            app.log(f"ERROR applying counts: {exc}")
            return {"error": str(exc)}
        finally:
            store.close()
        message = (f"Applied counts: {res['updated']} row(s) updated; "
                   f"backup {os.path.basename(res['backup_dir'])}")
        app.log(message)
        self.counts_status.setText(message)
        self.counts_comparison = None
        app.reload_export_preview()
        return res

    def _apply_counts_clicked(self):
        self.apply_counts_import()

    def _daily_default_toggled(self, checked: bool):
        self.daily_preview = None
        if hasattr(self, "daily_apply_btn"):
            self.daily_apply_btn.setEnabled(False)
        if hasattr(self, "daily_status"):
            self.daily_status.setText(
                "Daily movement: Add new UPCs to Default changed — Preview daily movement again.")

    # -- daily sales / spoilage movement (CoPOS Option 3.21) --------------
    def _spoilage_db_path(self) -> str:
        return ql.dm.default_spoilage_store_path()

    def _stage_daily_movement_files(self, store):
        """Import any selected Option 3.21 reports into the staging store."""
        files = []
        for path in self.import_files:
            try:
                kind = ql.fmt.detect_kind(path)
            except OSError:
                continue
            if kind != "daily_movement":
                continue
            res = ql.tr.import_daily_movement_file(path, store)
            files.append(path)
            self.app.log(
                f"{os.path.basename(path)}: daily movement {res['period_start']} → "
                f"{res['period_end']} ({res['parsed']} row(s), "
                f"Qty Sold {res['qty_sold']:g}, Qty Spoiled {res['qty_spoiled']:g})")
        return files

    def preview_daily_movement(self):
        """Preview Qty Sold / Qty Spoiled effects on local inventory + spoilage."""
        app = self.app
        app.barcode_dir = self.current_barcode_dir()
        self.set_barcode_dir(app.barcode_dir)
        app.export_tab.set_barcode_dir(app.barcode_dir)
        store = ql.BridgeStore(app.store_path)
        try:
            self._stage_daily_movement_files(store)
            try:
                catalog, scope = self._counts_catalog_scope()
            except Exception as exc:  # noqa: BLE001 - shown in GUI
                app.log(f"ERROR loading local databases: {exc}")
                self.daily_status.setText(str(exc))
                self.daily_apply_btn.setEnabled(False)
                return {"error": str(exc)}
            try:
                preview = ql.dm.build_daily_movement_preview(
                    store, catalog, db_slugs=scope,
                    spoilage_path=self._spoilage_db_path(),
                    add_new_default=bool(self.daily_add_default_cb.isChecked()),
                    catalog_all=catalog)
            except Exception as exc:  # noqa: BLE001 - shown in GUI
                app.log(f"ERROR previewing daily movement: {exc}")
                self.daily_status.setText(str(exc))
                self.daily_apply_btn.setEnabled(False)
                return {"error": str(exc)}
            self.daily_preview = preview
            t = preview["totals"]
            neg_txt = (f", {t['negative_rows']} negative row(s) ({t['negative_units']} units)"
                       if t.get("negative_rows") else "")
            default_txt = (f", {t['default_new']} new UPC(s) will be added to Default database"
                           if t.get("default_new") else "")
            message = (
                f"Daily movement {preview['period_start']} → {preview['period_end']}: "
                f"matched {t['matched']}, not found {t['not_found']}, "
                f"{t['updates']} row(s) to change, {t['unchanged']} already applied · "
                f"sales −{t['stock_sales_units']}, spoilage −{t['stock_spoiled_units']}"
                f"{default_txt}{neg_txt}, {len(preview['markers'])} spoilage marker(s) · "
                f"spoilage DB {'found' if preview['spoilage_available'] else 'MISSING'}")
            app.log(message)
            self._show_movement_top(
                preview.get("top_products") or [],
                "Movement preview — top 10 products by Qty Sold "
                f"({preview['period_start']} → {preview['period_end']})")
            for entry in preview["entries"][:50]:
                if entry["status"] == "not_found" or not entry.get("local"):
                    continue
                loc = entry.get("local") or {}
                app.log(
                    f"  {entry['code']}: {loc.get('db', '')} qty "
                    f"{entry['current_qty']} → {entry['target_qty']} "
                    f"(sold {entry['delta_sold_units']:+d}, "
                    f"spoiled {entry['delta_spoiled_units']:+d})"
                    f"{' [unchanged]' if entry['status'] == 'unchanged' else ''}")
            self.daily_status.setText(message)
            self.daily_apply_btn.setEnabled(bool(
                t["updates"] or preview["markers"] or preview.get("default_new_items")))
            return preview
        finally:
            store.close()

    def apply_daily_movement_import(self, confirm: bool = True):
        """Apply the previewed daily movement report (backed up)."""
        app = self.app
        preview = self.daily_preview or self.preview_daily_movement()
        if not preview or preview.get("error"):
            return preview or {"error": "no daily movement preview"}
        t = preview["totals"]
        if confirm and app.ask_yes_no(
            "Confirm daily movement",
            f"Apply daily movement {preview['period_start']} → {preview['period_end']}?\n\n"
            f"Subtract {t['stock_sales_units']} sold units and {t['stock_spoiled_units']} "
            f"spoiled units from {t['updates']} inventory row(s).\n"
            f"Mark {len(preview['markers'])} item(s) with Qty Spoiled as thrown away in "
            "Spoilage Tracker (and reconcile tracked lots).\n\n"
            f"{t.get('default_new', 0)} new unmatched UPC(s) will be added to the Default "
            "database for manual sorting.\n\n"
            "A backup of the touched databases is saved first; re-importing the same "
            "period only applies any changed quantities.",
        ) is False:
            app.log("Daily movement apply cancelled.")
            return {"error": "cancelled"}
        store = ql.BridgeStore(app.store_path)
        try:
            res = ql.dm.apply_daily_movement(
                preview, store, app.barcode_dir,
                spoilage_path=self._spoilage_db_path(),
                source_files=list(self.import_files) or [preview.get("source_file") or ""],
                actor="CoPOS Bridge")
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            app.log(f"ERROR applying daily movement: {exc}")
            self.daily_status.setText(str(exc))
            return {"error": str(exc)}
        finally:
            store.close()
        message = (
            f"Applied daily movement: {res['updated']} inventory row(s) updated, "
            f"{res.get('default_added', 0)} new item(s) added to Default, "
            f"{res['spoilage_reconciled']} spoilage lot set(s) reconciled, "
            f"{res['spoilage_markers']} marker change(s), "
            f"{res.get('negative', 0)} negative stock row(s)")
        app.log(message)
        if hasattr(self, "daily_status"):
            self.daily_status.setText(message)
        self.daily_preview = None
        self.daily_apply_btn.setEnabled(False)
        app.reload_export_preview()
        return res

    def _apply_daily_clicked(self):
        try:
            res = self.apply_daily_movement_import(confirm=True)
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.app.log(f"ERROR applying daily movement: {exc}")
            self.app.show_error("Daily movement import failed", str(exc))
            return None
        if res and "error" not in res:
            self.app.show_info(
                "Daily movement applied",
                f"\nInventory rows updated: {res['updated']}\n"
                f"Spoilage lots reconciled: {res['spoilage_reconciled']}\n"
                f"Spoilage markers changed: {res['spoilage_markers']}\n"
                f"Negative stock rows exposed: {res.get('negative', 0)}\n"
                f"Backup: {res['backup_dir']}")
        return res

    # -- source browse helpers -------------------------------------------
    def _browse_barcode_dir(self):
        current = self.current_barcode_dir()
        initial = current if os.path.isdir(current) else os.path.dirname(current)
        folder = QFileDialog.getExistingDirectory(
            self, "Choose barcode-inventory databases folder", initial)
        if folder:
            self.app.set_barcode_dir(folder)

    def _browse_database_file(self):
        current = self.current_barcode_dir()
        initial = os.path.dirname(current) if os.path.isfile(current) else current
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a CoPOS sim or barcode-inventory SQLite database", initial,
            "SQLite databases (*.db *.sqlite *.sqlite3);;All files (*)")
        if path:
            self.app.set_barcode_dir(path)

    def _use_barcode_folder(self):
        folder = ql.default_barcode_databases_dir()
        if not os.path.isdir(folder):
            self.app.log(f"Barcode-inventory databases folder not found: {folder}")
            return
        self.app.set_barcode_dir(folder)


__all__ = ["ImportTab"]
