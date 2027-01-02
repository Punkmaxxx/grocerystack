#!/usr/bin/env python3
"""PySide6 port of the CoPOS Bridge desktop app.

Three tabs, all data logic reused from the untouched upstream ``copos-bridge``
repo via :mod:`qt_logic`:

  * **Export → CoPOS** — local barcode-inventory databases (folder or DB file)
    → category mapping editor (code / description / department / random weight /
    margin + optional vendor / cost / price overrides) → converted item preview
    → ITMCAT.TXT / ITEMS###.TXT / IPTMP###.TXT generation, ZIP export, and
    "Add files to import".
  * **Import ← CoPOS** — stage CoPOS items / categories / pricing / sale /
    movement / counts / TLOG files, field-selective preview plan
    (matched / new / conflicts), apply with automatic backups, plus inventory
    counts compare/apply.
  * **Amend CoPOS DB** — permanently update a local CoPOS SQLite database from
    a CoPOS export file with preview, explicit acknowledgement + confirmation,
    automatic BackupLedger snapshot, and a Backups dialog (list / restore /
    delete / prune).  The optional ``copos_amend`` upstream WIP module is
    imported in a try/except; when absent the tab is disabled with a note.

No network calls.  Writable mapping/store/export data defaults to
``apps/copos_bridge/data/`` (git-ignored); pass CLI flags to use other paths.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent            # copos_bridge_qt package
REPO = HERE.parent                                # copos-bridge repo root
for _p in (str(HERE), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QFrame,
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from suiteqt.dialogs import DiagnosticsDialog, TextReportDialog  # noqa: E402
from suiteqt.preferences import Preferences, SettingsDialog  # noqa: E402
from suiteqt.prefs import WindowState, ui_settings  # noqa: E402
from suiteqt.shortcuts import add_shortcut, shortcut_help_text  # noqa: E402
from suiteqt.tableview import notify  # noqa: E402
from suiteqt.theme import apply_table_font, apply_theme  # noqa: E402
from suiteqt.widgets import ActivityLog, button, label  # noqa: E402

import qt_logic as ql  # noqa: E402
from amend_tab import AmendTab  # noqa: E402
from export_tab import ExportTab  # noqa: E402
from import_tab import ImportTab  # noqa: E402
from daily_close_tab import DailyCloseTab, SellByRiskTab  # noqa: E402
from count_price_tabs import CountReconcileTab, PriceSyncTab  # noqa: E402
from registry_tab import RegistryTab  # noqa: E402
from work_inbox_tab import WorkInboxTab  # noqa: E402
from ops_ledger_tab import OpsLedgerTab  # noqa: E402
from scenario_lab_tab import ScenarioLabTab  # noqa: E402
from replenish_tab import ReplenishTab  # noqa: E402
from analytics_tab import AnalyticsTab  # noqa: E402
from qt_dialogs import BackupsDialog  # noqa: E402


class ScopeVar:
    """Upstream-style ``BooleanVar`` view over the app-owned database scope."""

    def __init__(self, app: "BridgeApp", slug: str):
        self._app = app
        self._slug = slug

    def get(self) -> bool:
        return self._app.db_scope_state.get(self._slug, True)

    def set(self, value) -> None:
        self._app.set_database_scope(self._slug, bool(value))


class BridgeApp(QMainWindow):
    def __init__(self, barcode_dir=None, mapping_path=None, store_path=None,
                 copos_db=None, data_dir=None, parent=None):
        super().__init__(parent)
        self._prefs = ui_settings()
        self.preferences = Preferences(self._prefs)
        self.setWindowTitle("CoPOS Bridge — Data Table Converter")
        self.resize(1200, 820)
        self.setMinimumSize(980, 660)

        self.data_dir = Path(data_dir).expanduser() if data_dir else REPO
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.mapping_path = (str(mapping_path) if mapping_path
                             else ql.tr.default_mapping_path())
        self.store_path = (str(store_path) if store_path
                           else ql.tr.default_store_path())
        self.barcode_dir = (str(barcode_dir) if barcode_dir
                            else ql.tr.default_barcode_dir())
        self.copos_db = (str(copos_db) if copos_db
                         else ql.tr.default_sim_db_path())

        self.mapping = ql.tr.MappingConfig(self.mapping_path)
        self.catalog = None
        self.built = None
        self.last_export_manifest = None
        self.db_scope_state: dict[str, bool] = {}
        self.db_scope_vars: dict[str, ScopeVar] = {}
        self.backups_dialog = None

        self._build_ui()
        self._window_state = WindowState(self, "copos_bridge", settings=self._prefs)
        self.activity.collapsedChanged.connect(
            lambda collapsed: self._window_state.set_value(
                "log_collapsed", bool(collapsed)))
        self.activity.set_collapsed(
            bool(self._window_state.value("log_collapsed", False, type=bool)),
            emit=False)
        saved_tab = self._window_state.value("tab_index", 0, type=int)
        if 0 <= int(saved_tab or 0) < self.tabs.count():
            self.tabs.setCurrentIndex(int(saved_tab))
        self.tabs.currentChanged.connect(
            lambda i: self._window_state.set_value("tab_index", int(i)))
        self.setAcceptDrops(True)
        self._install_bridge_shortcuts()
        self._initial_load()

    # -- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("root")
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(8)

        header = QFrame()
        header.setObjectName("panel")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(16, 8, 12, 8)
        hl.setSpacing(10)
        hl.addWidget(label("CoPOS Bridge", "title"))
        hl.addWidget(label("Barcode-inventory ⇄ CoPOS data conversion", "subtitle"))
        hl.addStretch(1)
        self.header_status = label("", "muted")
        hl.addWidget(self.header_status)
        self.backups_btn = button("Backups…", lambda: self.show_backups_dialog())
        hl.addWidget(self.backups_btn)
        root.addWidget(header)

        self.tabs = QTabWidget()
        self.export_tab = ExportTab(self)
        self.import_tab = ImportTab(self)
        self.daily_close_tab = DailyCloseTab(self)
        self.sell_by_risk_tab = SellByRiskTab(self)
        self.count_reconcile_tab = CountReconcileTab(self)
        self.price_sync_tab = PriceSyncTab(self)
        self.work_inbox_tab = WorkInboxTab(self)
        self.ops_ledger_tab = OpsLedgerTab(self)
        self.scenario_lab_tab = ScenarioLabTab(self)
        self.replenish_tab = ReplenishTab(self)
        self.analytics_tab = AnalyticsTab(self)
        self.registry_tab = RegistryTab(self)
        self.amend_tab = AmendTab(self)
        self.tabs.addTab(self.export_tab, "  Export → CoPOS  ")
        self.tabs.addTab(self.import_tab, "  Import ← CoPOS  ")
        self.tabs.addTab(self.daily_close_tab, "  Daily Close  ")
        self.tabs.addTab(self.sell_by_risk_tab, "  Sell-By Risk  ")
        self.tabs.addTab(self.count_reconcile_tab, "  Counts  ")
        self.tabs.addTab(self.price_sync_tab, "  Price Sync  ")
        self.tabs.addTab(self.work_inbox_tab, "  Work Inbox  ")
        self.tabs.addTab(self.ops_ledger_tab, "  Ops Ledger  ")
        self.tabs.addTab(self.scenario_lab_tab, "  Scenario Lab  ")
        self.tabs.addTab(self.replenish_tab, "  Replenish  ")
        self.tabs.addTab(self.analytics_tab, "  Analytics  ")
        self.tabs.addTab(self.registry_tab, "  Registry  ")
        self.tabs.addTab(self.amend_tab, "  Amend CoPOS DB  ")
        root.addWidget(self.tabs, 1)

        self.activity = ActivityLog("Activity Log", height=110)
        root.addWidget(self.activity)

        self.setCentralWidget(central)
        help_menu = self.menuBar().addMenu("Help")
        help_menu.addAction("Settings…", self._open_settings)
        help_menu.addAction("Keyboard shortcuts", self._show_shortcuts_help)
        help_menu.addAction("Health & diagnostics…", self._show_diagnostics)

    def _initial_load(self) -> None:
        self.header_status.setText(f"store: {os.path.basename(self.store_path)}")
        self.reload_export_preview()

    # -- help / keyboard / diagnostics ------------------------------------
    def _install_bridge_shortcuts(self) -> None:
        self._bridge_shortcuts = []
        self._bridge_shortcuts.append(add_shortcut(
            self, "Ctrl+Tab", self._next_tab, "next_tab", allow_in_text=True))
        self._bridge_shortcuts.append(add_shortcut(
            self, "Ctrl+Shift+Tab", self._prev_tab, "prev_tab", allow_in_text=True))
        self._bridge_shortcuts.append(add_shortcut(
            self, "F5", self._refresh_current_tab, "refresh", allow_in_text=True))
        self._bridge_shortcuts.append(add_shortcut(
            self, "Ctrl+,", self._open_settings, "settings", allow_in_text=True))

    def _open_settings(self):
        dlg = SettingsDialog(
            self, self.preferences, app_name="CoPOS Bridge",
            show_sync=False, show_email=False, on_save=self._apply_preferences)
        self._settings_dialog = dlg
        dlg.show()
        return dlg

    def _apply_preferences(self, data=None) -> None:
        from PySide6.QtWidgets import QTableView
        for view in self.findChildren(QTableView):
            apply_table_font(view)
        self.log("Settings saved.")

    def _next_tab(self) -> None:
        count = self.tabs.count()
        if count:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + 1) % count)

    def _prev_tab(self) -> None:
        count = self.tabs.count()
        if count:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() - 1) % count)

    def _refresh_current_tab(self) -> None:
        current = self.tabs.currentWidget()
        if current is self.export_tab:
            self.reload_export_preview()
        elif current is self.import_tab:
            if self.import_tab.import_files:
                self.import_tab.preview_import()
        elif current is self.amend_tab:
            if self.amend_tab.amend_plan:
                self.amend_tab.preview_amend()

    def _show_shortcuts_help(self):
        extra = [("Ctrl+Tab", "Next tab"), ("Ctrl+Shift+Tab", "Previous tab"),
                 ("F5", "Refresh current tab")]
        dlg = TextReportDialog(self, "Keyboard shortcuts",
                               shortcut_help_text(extra), width=640, height=400)
        dlg.setModal(False)
        dlg.show()
        self._shortcuts_dialog = dlg
        return dlg

    def _diagnostics_text(self) -> str:
        catalog = self.catalog or {}
        lines = [
            "CoPOS Bridge — local health & diagnostics",
            "==========================================",
            f"Barcode databases: {self.barcode_dir}",
            f"Mapping file: {self.mapping_path}",
            f"Bridge store: {self.store_path}",
            f"CoPOS database: {self.copos_db}",
            f"Data dir: {self.data_dir}",
            f"Catalog databases: {len(catalog.get('databases') or [])}",
            f"Selected scope: {self.selected_database_slugs() or 'all databases'}",
            f"Amend module available: {self.amend_tab.available}",
            f"Import files staged: {len(self.import_tab.import_files)}",
        ]
        try:
            ledger = ql.bk.BackupLedger(self.barcode_dir)
            records = [r for r in ledger.records(include_pruned=False)
                       if r.get('event') in ('import', 'pre-restore')]
            lines.append(f"Import backups kept: {len(records)} · ledger {ledger.ledger_path}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"Backup ledger unavailable: {exc}")
        return "\n".join(lines)

    def _show_diagnostics(self):
        dlg = DiagnosticsDialog(
            self, "Health & diagnostics — CoPOS Bridge", self._diagnostics_text)
        dlg.setModal(False)
        dlg.show()
        self._diagnostics_dialog = dlg
        return dlg

    # -- drag & drop CoPOS files anywhere on the window -------------------
    @staticmethod
    def _drop_local_paths(mime_data) -> list[str]:
        if not mime_data.hasUrls():
            return []
        return [u.toLocalFile() for u in mime_data.urls()
                if u.isLocalFile() and u.toLocalFile()]

    def dragEnterEvent(self, event):  # noqa: N802 - Qt API
        if self._drop_local_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):  # noqa: N802 - Qt API
        if self._drop_local_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):  # noqa: N802 - Qt API
        paths = self._drop_local_paths(event.mimeData())
        if not paths:
            event.ignore()
            return
        self.tabs.setCurrentWidget(self.import_tab)
        added = self.import_tab.add_import_files(paths)
        if added:
            notify(self, f"Added {added} file(s) to Import", "success")
            self.import_tab.preview_import()
        event.acceptProposedAction()

    # -- logging / message helpers (patchable in tests) -------------------
    def log(self, message: str) -> None:
        self.activity.log(message)

    def ask_yes_no(self, title: str, text: str) -> bool:
        if not self.preferences.get("confirm_before_delete"):
            return True
        result = QMessageBox.question(
            self, title, text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return result == QMessageBox.StandardButton.Yes

    def show_info(self, title: str, text: str) -> None:
        QMessageBox.information(self, title, text)

    def show_warning(self, title: str, text: str) -> None:
        QMessageBox.warning(self, title, text)

    def show_error(self, title: str, text: str) -> None:
        QMessageBox.critical(self, title, text)

    # -- shared database scope -------------------------------------------
    def refresh_scope_vars(self) -> None:
        databases = list(self.catalog.get("databases", [])) if self.catalog else []
        old = dict(self.db_scope_state)
        state: dict[str, bool] = {}
        for db in databases:
            slug = (db.get("slug")
                    or os.path.splitext(os.path.basename(db.get("file", "")))[0])
            state[slug] = bool(old.get(slug, True))
        self.db_scope_state = state
        self.db_scope_vars = {slug: ScopeVar(self, slug) for slug in state}
        if hasattr(self, "export_tab"):
            self.export_tab.rebuild_scope_boxes(databases)
        if hasattr(self, "import_tab"):
            self.import_tab.rebuild_scope_boxes(databases)

    def selected_database_slugs(self):
        """Checked database slugs; None = all, [] = none."""
        if not self.db_scope_state:
            return None
        values = dict(self.db_scope_state)
        if all(values.values()):
            return None
        return [slug for slug, checked in values.items() if checked]

    def set_database_scope(self, slug: str, checked: bool, source=None) -> None:
        if slug not in self.db_scope_state:
            self.db_scope_state[slug] = bool(checked)
        else:
            self.db_scope_state[slug] = bool(checked)
        self.export_tab.set_scope_box(slug, checked, source=source)
        self.import_tab.set_scope_box(slug, checked, source=source)
        self.import_tab.invalidate_for_scope_change()
        self.export_tab.reload_export_preview()

    def set_barcode_dir(self, path) -> None:
        self.barcode_dir = str(path or "")
        self.export_tab.set_barcode_dir(self.barcode_dir)
        self.import_tab.set_barcode_dir(self.barcode_dir)
        return self.reload_export_preview()

    # -- backups ---------------------------------------------------------
    def show_backups_dialog(self, base_dir=None):
        existing = getattr(self, "backups_dialog", None)
        if existing is not None:
            try:
                existing.close()
                existing.deleteLater()
            except RuntimeError:
                pass
        base = base_dir if base_dir is not None else (
            self.export_tab.barcode_edit.text().strip() or self.barcode_dir)
        dialog = BackupsDialog(self, base, parent=self)
        self.backups_dialog = dialog
        dialog.open()
        return dialog

    def refresh_amend_availability(self) -> bool:
        return self.amend_tab.update_availability()

    # -- upstream-compatible delegates ------------------------------------
    def reload_export_preview(self):
        return self.export_tab.reload_export_preview()

    def set_mapping_entry(self, category, **kwargs):
        return self.export_tab.set_mapping_entry(category, **kwargs)

    def open_mapping_dialog(self, category):
        return self.export_tab.open_mapping_dialog(category)

    def generate_export(self, out_dir=None, prefix="001"):
        return self.export_tab.generate_export(out_dir, prefix)

    def add_import_files(self, paths):
        return self.import_tab.add_import_files(paths)

    def clear_import_files(self):
        return self.import_tab.clear_import_files()

    def preview_import(self):
        return self.import_tab.preview_import()

    def apply_import(self):
        return self.import_tab.apply_import()

    def compare_counts_preview(self, month=None):
        return self.import_tab.compare_counts_preview(month)

    def apply_counts_import(self):
        return self.import_tab.apply_counts_import()

    def preview_amend(self):
        return self.amend_tab.preview_amend()

    def apply_amend_clicked(self):
        return self.amend_tab.apply_amend_clicked()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="copos-bridge-qt", description="CoPOS Bridge — PySide6 desktop UI")
    parser.add_argument("--barcode-dir",
                        help="barcode-inventory databases folder or .db file")
    parser.add_argument("--mapping-path", "--mapping", dest="mapping_path",
                        help="mapping JSON path (also accepts upstream --mapping)")
    parser.add_argument("--store-path", "--store", dest="store_path",
                        help="staging store SQLite path (also accepts upstream --store)")
    parser.add_argument("--copos-db", help="CoPOS SQLite items DB for the Amend tab")
    parser.add_argument("--data-dir", default=None,
                        help="optional writable data dir; when set and other paths "
                             "are omitted, subpaths under it are used "
                             "(default: paths next to the scripts)")
    return parser


def resolve_paths(args) -> dict:
    """Resolve CLI args into app paths (upstream-compatible defaults)."""
    base = Path(args.data_dir).expanduser().resolve() if args.data_dir else None
    if base is not None:
        base.mkdir(parents=True, exist_ok=True)
        data_dir = base
        default_barcode = str(base / "demo-databases")
        default_mapping = str(base / "copos-mapping.json")
        default_store = str(base / "copos-bridge.db")
        default_copos = str(base / "demo-copos" / "copos-sim.db")
    else:
        data_dir = REPO
        default_barcode = ql.tr.default_barcode_dir()
        default_mapping = ql.tr.default_mapping_path()
        default_store = ql.tr.default_store_path()
        default_copos = ql.tr.default_sim_db_path()
    return {
        "data_dir": str(data_dir),
        "barcode_dir": args.barcode_dir or default_barcode,
        "mapping_path": args.mapping_path or default_mapping,
        "store_path": args.store_path or default_store,
        "copos_db": args.copos_db or default_copos,
    }


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    paths = resolve_paths(args)

    qt_app = QApplication.instance() or QApplication(sys.argv[:1])
    apply_theme(qt_app)
    window = BridgeApp(**paths)
    window.show()
    return qt_app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
