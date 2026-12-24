"""Export → CoPOS tab: local barcode databases to ITMCAT / ITEMS### / IPTMP###."""
from __future__ import annotations

import os
import zipfile

from PySide6.QtWidgets import (
    QFileDialog,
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
from qt_dialogs import MappingDialog
from qt_models import (
    MAPPING_COLUMNS,
    PREVIEW_COLUMNS,
    configure_app_table,
    export_preview_rows,
    mapping_rows,
)
from qt_widgets import ScopeBoxes, panel


class ExportTab(QWidget):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.built = None
        self.last_export_manifest = None
        self._export_catalog = None
        self.mapping_dialog = None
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
        sl.addWidget(label("Database / source", "muted"))
        row = QHBoxLayout()
        self.barcode_edit = QLineEdit(str(app.barcode_dir))
        row.addWidget(self.barcode_edit, 1)
        row.addWidget(button("DB file…", self._browse_database_file, tooltip="Choose a SQLite DB file"))
        row.addWidget(button("Folder…", self._browse_barcode_dir, tooltip="Choose a databases folder"))
        row.addWidget(button("Sim DB", self._use_sim_db, tooltip="Use the copos-sim SQLite DB"))
        row.addWidget(button("Reload", self.reload_export_preview))
        sl.addLayout(row)
        sl.addWidget(label("Mapping file", "muted"))
        mrow = QHBoxLayout()
        self.mapping_edit = QLineEdit(str(app.mapping_path))
        mrow.addWidget(self.mapping_edit, 1)
        mrow.addWidget(button("Browse…", self._browse_mapping_file))
        sl.addLayout(mrow)
        root.addWidget(source_panel)

        # database scope panel
        scope_panel = panel()
        scl = QHBoxLayout(scope_panel)
        scl.setContentsMargins(10, 6, 10, 6)
        scl.addWidget(label("Databases included in export:", "muted"))
        self.scope_boxes = ScopeBoxes(app.set_database_scope)
        scl.addWidget(self.scope_boxes, 1)
        root.addWidget(scope_panel)

        self.summary_label = label("Loading local databases…", "summary", wrap=True)
        root.addWidget(self.summary_label)

        # category mapping panel
        map_panel = panel()
        ml = QVBoxLayout(map_panel)
        ml.setContentsMargins(8, 6, 8, 6)
        ml.setSpacing(4)
        mhead = QHBoxLayout()
        mhead.addWidget(label(
            "Category mapping  (local category → CoPOS code / department)", "sectionTitle"))
        mhead.addStretch(1)
        mhead.addWidget(button("Auto-map new", self._automap_categories))
        mhead.addWidget(button("Reset auto codes", self._reset_auto_mapping))
        mhead.addWidget(button("Edit selected mapping…", self._edit_selected_mapping))
        ml.addLayout(mhead)
        self.map_model = ListTableModel(MAPPING_COLUMNS, [])
        self.map_view = QTableView()
        self.map_view.setMinimumHeight(110)
        configure_app_table(self.map_view, self.map_model, MAPPING_COLUMNS,
                            stretch_key="category")
        self.map_view.doubleClicked.connect(lambda *_: self._edit_selected_mapping())
        ml.addWidget(table_card(self.map_view), 1)
        root.addWidget(map_panel, 1)

        # converted preview panel
        preview_panel = panel()
        pl = QVBoxLayout(preview_panel)
        pl.setContentsMargins(8, 6, 8, 6)
        pl.setSpacing(4)
        phead = QHBoxLayout()
        phead.addWidget(label(
            "Converted item preview  (CoPOS ITEMS###.TXT columns)", "sectionTitle"))
        phead.addStretch(1)
        self.export_status = label("", "muted")
        phead.addWidget(self.export_status)
        pl.addLayout(phead)
        self.preview_model = ListTableModel(PREVIEW_COLUMNS, [])
        self.preview_view = QTableView()
        self.preview_view.setMinimumHeight(120)
        configure_app_table(self.preview_view, self.preview_model, PREVIEW_COLUMNS,
                            stretch_key="description")
        pl.addWidget(table_card(self.preview_view), 1)
        root.addWidget(preview_panel, 1)

        # actions row
        actions = QHBoxLayout()
        actions.addWidget(button("Preview conversion", self.reload_export_preview))
        actions.addWidget(button("Generate CoPOS files…", self._generate_clicked, "primary"))
        self.zip_btn = button("Save ZIP…", self._save_zip_clicked)
        self.zip_btn.setEnabled(False)
        actions.addWidget(self.zip_btn)
        actions.addWidget(button("Add files to import", self._add_to_import_clicked))
        actions.addStretch(1)
        actions.addWidget(label("Prefix", "muted"))
        self.prefix_edit = QLineEdit("001")
        self.prefix_edit.setFixedWidth(60)
        actions.addWidget(self.prefix_edit)
        actions.addWidget(label("Output folder", "muted"))
        self.out_edit = QLineEdit(str(app.data_dir / "copos-out"))
        self.out_edit.setMinimumWidth(200)
        actions.addWidget(self.out_edit)
        actions.addWidget(button("Folder…", self._browse_out_dir))
        root.addLayout(actions)

    # -- edits / state helpers -------------------------------------------
    def current_barcode_dir(self) -> str:
        return self.barcode_edit.text().strip() or self.app.barcode_dir

    def set_barcode_dir(self, path) -> None:
        self.barcode_edit.blockSignals(True)
        self.barcode_edit.setText(str(path or ""))
        self.barcode_edit.blockSignals(False)

    def rebuild_scope_boxes(self, databases: list[dict]) -> None:
        self.scope_boxes.rebuild(databases, self.app.db_scope_state)

    def set_scope_box(self, slug: str, checked: bool, source=None) -> None:
        self.scope_boxes.set_checked(slug, checked, source)

    def sync_mapping_config(self):
        app = self.app
        mapping_path = self.mapping_edit.text().strip() or app.mapping_path
        if mapping_path != app.mapping.path:
            app.mapping = ql.tr.MappingConfig(mapping_path)
            app.mapping_path = mapping_path
        return app.mapping

    # -- preview ---------------------------------------------------------
    def reload_export_preview(self):
        """Re-read local databases, rebuild mapping + converted preview rows."""
        app = self.app
        app.barcode_dir = self.current_barcode_dir()
        self.set_barcode_dir(app.barcode_dir)
        app.import_tab.set_barcode_dir(app.barcode_dir)
        self.sync_mapping_config()
        try:
            catalog = ql.tr.load_local_catalog(app.barcode_dir)
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.summary_label.setText(f"Could not read databases: {exc}")
            app.log(f"ERROR loading {app.barcode_dir}: {exc}")
            return None
        app.catalog = catalog
        app.refresh_scope_vars()
        scope = app.selected_database_slugs()
        scoped = ql.tr.filter_catalog(catalog, scope)
        self._export_catalog = scoped
        app.mapping.ensure_categories(catalog["categories"])
        built = ql.tr.build_export_rows(app.mapping, scoped)
        self.built = built
        app.built = built

        self.map_model.set_rows(mapping_rows(app.mapping))
        self.preview_model.set_rows(export_preview_rows(built, limit=400))

        summary = built["summary"]
        self.summary_label.setText(
            f"{summary['local_rows']} local products across {len(summary['databases'])} databases → "
            f"{summary['items']} CoPOS items · {summary['categories']} categories · "
            f"{summary['pricing_rows']} price rows · {summary['duplicates_merged']} duplicate GTINs "
            f"merged · {summary['warnings']} warnings · {summary['notes']} notes")
        backend = catalog.get("backend")
        self.export_status.setText(
            f"{len(built['items'])} items prepared"
            + (" · CoPOS database" if backend == "copos_db" else ""))
        backend_note = ("CoPOS database items" if backend == "copos_db"
                        else "barcode-inventory products")
        app.log(
            f"Loaded {summary['local_rows']} {backend_note} from {app.barcode_dir} → "
            f"{summary['items']} CoPOS items ({summary['duplicates_merged']} duplicates merged, "
            f"{summary['warnings']} warnings, {summary['notes']} notes)")
        ordered = sorted(built["warnings"], key=lambda w: 0 if w["level"] == "warn" else 1)
        for warning in ordered[:12]:
            app.log(f"  [{warning['level']}] {warning['code']}: {warning['message']}")
        app.import_tab.update_target_choices(catalog)
        return built

    # -- mapping ---------------------------------------------------------
    def selected_mapping_row(self) -> dict | None:
        index = self.map_view.currentIndex()
        selection = self.map_view.selectionModel()
        if selection is not None:
            rows = selection.selectedRows()
            if rows:
                index = rows[0]
        if index is None or not index.isValid():
            return None
        return self.map_model.row_at(index.row())

    def selected_mapping_category(self):
        row = self.selected_mapping_row()
        return row.get("category") if row else None

    def select_mapping_category(self, category: str) -> bool:
        index = self.map_model.index_of_key(category)
        if index < 0:
            return False
        self.map_view.selectRow(index)
        return True

    def set_mapping_entry(self, category, *, code=None, description=None, department=None,
                          random_weight=None, margin=None, vendor=None, cost=None,
                          price=None) -> None:
        """Programmatic mapping update (used by the dialog and tests)."""
        mapping = self.app.mapping
        entry = mapping.category(category)
        if code is not None:
            entry["code"] = str(code).strip().upper()[:8]
        if description is not None:
            entry["description"] = str(description)[:30]
        if department is not None:
            entry["department"] = str(department).strip()
        if random_weight is not None:
            entry["random_weight"] = ql.nz_yn(random_weight)
        if margin is not None:
            try:
                entry["margin"] = float(margin)
            except (TypeError, ValueError):
                pass
        if vendor is not None:
            value = str(vendor).strip()
            if value:
                entry["vendor"] = value
            else:
                entry.pop("vendor", None)
        for key, raw in (("cost", cost), ("price", price)):
            if raw is None:
                continue
            parsed = ql.parse_opt_float(raw)
            if parsed is not None:
                entry[key] = parsed
            elif str(raw).strip() == "":
                entry.pop(key, None)
        mapping.save()

    def _edit_selected_mapping(self):
        category = self.selected_mapping_category()
        if not category:
            self.app.log("Select a category row in the mapping table to edit it.")
            return None
        return self.open_mapping_dialog(category)

    def open_mapping_dialog(self, category: str) -> MappingDialog:
        entry = self.app.mapping.category(category)
        dialog = MappingDialog(self, category, entry)
        dialog.accepted.connect(lambda: self._mapping_dialog_saved(category, dialog))
        self.mapping_dialog = dialog
        dialog.open()
        return dialog

    def _mapping_dialog_saved(self, category: str, dialog: MappingDialog) -> None:
        self.set_mapping_entry(category, **dialog.values())
        entry = self.app.mapping.category(category)
        self.app.log(f"Updated mapping {category} → {entry.get('code')}")
        self.reload_export_preview()

    def _automap_categories(self):
        app = self.app
        app.barcode_dir = self.current_barcode_dir()
        self.set_barcode_dir(app.barcode_dir)
        app.import_tab.set_barcode_dir(app.barcode_dir)
        if app.catalog is None:
            self.reload_export_preview()
        added = app.mapping.ensure_categories(
            app.catalog["categories"] if app.catalog else [])
        app.mapping.save()
        app.log(f"Auto-mapped {len(added)} new categories; mapping saved to {app.mapping.path}")
        self.reload_export_preview()
        return added

    def _reset_auto_mapping(self):
        app = self.app
        app.mapping.data["categories"] = {}
        app.mapping.save()
        app.log("Reset category mapping to deterministic auto codes.")
        return self.reload_export_preview()

    # -- generate / zip --------------------------------------------------
    def generate_export(self, out_dir=None, prefix=None):
        """Write ITMCAT/ITEMS/IPTMP files (no dialogs)."""
        app = self.app
        app.barcode_dir = self.current_barcode_dir()
        out_dir = out_dir or self.out_edit.text().strip() or str(app.data_dir / "copos-out")
        prefix = prefix if prefix is not None else (self.prefix_edit.text().strip() or "001")
        try:
            scope = app.selected_database_slugs()
            if scope == []:
                raise ValueError("Select at least one database to export.")
            catalog = (ql.tr.filter_catalog(app.catalog, scope)
                       if (scope is not None and app.catalog is not None) else app.catalog)
            manifest = ql.export_files(app.barcode_dir, app.mapping.path, out_dir,
                                       catalog=catalog, mapping=app.mapping, prefix=prefix)
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            app.log(f"ERROR generating CoPOS files: {exc}")
            notify(self, f"Export failed: {exc}", "error")
            return {"error": str(exc)}
        summary = manifest["summary"]
        self.out_edit.setText(out_dir)
        self.prefix_edit.setText(prefix)
        self.last_export_manifest = manifest
        app.last_export_manifest = manifest
        self.zip_btn.setEnabled(True)
        files_txt = ", ".join(
            f"{k}={os.path.basename(p)}" for k, p in manifest["files"].items())
        self.export_status.setText(f"Generated {len(manifest['files'])} files")
        notify(self, f"Generated {len(manifest['files'])} CoPOS file(s)", "success")
        app.log(f"Generated CoPOS files in {out_dir}: {files_txt}")
        app.log(f"  {summary['items']} items · {summary['categories']} categories · "
                f"{summary['duplicates_merged']} duplicate GTINs merged · "
                f"{summary['warnings']} warnings · {summary['notes']} notes")
        return manifest

    def _generate_clicked(self):
        out_dir = self.out_edit.text().strip() or str(self.app.data_dir / "copos-out")
        os.makedirs(out_dir, exist_ok=True)
        manifest = self.generate_export(out_dir)
        if "error" not in manifest:
            self.app.show_info("CoPOS files generated", f"Files written to:\n{out_dir}")
        return manifest

    def save_zip(self, target: str):
        manifest = self.last_export_manifest
        if not manifest or not manifest.get("files"):
            self.app.show_info("No export yet", "Generate CoPOS files first.")
            return None
        try:
            with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for path in manifest["files"].values():
                    archive.write(path, arcname=os.path.basename(path))
        except OSError as exc:
            self.app.log(f"ERROR saving ZIP: {exc}")
            self.app.show_error("ZIP failed", str(exc))
            return None
        self.app.log(f"Saved ZIP {target} ({len(manifest['files'])} files)")
        return target

    def _save_zip_clicked(self):
        manifest = self.last_export_manifest
        if not manifest or not manifest.get("files"):
            self.app.show_info("No export yet", "Generate CoPOS files first.")
            return
        out_dir = os.path.dirname(next(iter(manifest["files"].values())))
        target, _ = QFileDialog.getSaveFileName(
            self, "Save CoPOS export ZIP", os.path.join(out_dir, "copos-export.zip"),
            "ZIP archive (*.zip);;All files (*)")
        if not target:
            return
        if not target.lower().endswith(".zip"):
            target += ".zip"
        if self.save_zip(target):
            self.app.show_info("ZIP saved", target)

    def add_files_to_import(self) -> int:
        manifest = self.last_export_manifest
        if not manifest or not manifest.get("files"):
            self.app.show_info("No export yet", "Generate CoPOS files first.")
            return 0
        paths = list(manifest["files"].values())
        added = self.app.import_tab.add_import_files(paths)
        self.app.tabs.setCurrentWidget(self.app.import_tab)
        return added

    def _add_to_import_clicked(self):
        self.add_files_to_import()

    # -- browse helpers --------------------------------------------------
    def _browse_database_file(self):
        current = self.current_barcode_dir()
        initial = os.path.dirname(current) if os.path.isfile(current) else current
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a CoPOS sim or barcode-inventory SQLite database", initial,
            "SQLite databases (*.db *.sqlite *.sqlite3);;All files (*)")
        if path:
            self.app.set_barcode_dir(path)

    def _browse_barcode_dir(self):
        current = self.current_barcode_dir()
        initial = current if os.path.isdir(current) else os.path.dirname(current)
        folder = QFileDialog.getExistingDirectory(
            self, "Choose barcode-inventory databases folder", initial)
        if folder:
            self.app.set_barcode_dir(folder)

    def _browse_mapping_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose mapping JSON", os.path.dirname(self.app.mapping_path or ""),
            "JSON files (*.json);;All files (*)")
        if path:
            self.mapping_edit.setText(path)
            self.sync_mapping_config()
            self.reload_export_preview()

    def _browse_out_dir(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Choose output folder",
            self.out_edit.text().strip() or str(self.app.data_dir))
        if folder:
            self.out_edit.setText(folder)

    def _use_sim_db(self):
        sim = ql.sim_db_path()
        if not os.path.isfile(sim):
            self.app.log(f"Simulator database not found: {sim}")
            return
        self.app.set_barcode_dir(sim)

    def _use_barcode_folder(self):
        folder = ql.default_barcode_databases_dir()
        if not os.path.isdir(folder):
            self.app.log(f"Barcode-inventory databases folder not found: {folder}")
            return
        self.app.set_barcode_dir(folder)


__all__ = ["ExportTab"]
