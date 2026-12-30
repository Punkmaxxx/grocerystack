#!/usr/bin/env python3
"""PySide6 port of the Barcode Inventory scanner desktop app.

Reuses the upstream data layer from ``barcode-inventory`` (``inventory_db``,
``data_quality``, ``spoilage_bridge``) through :mod:`suiteqt.upstream` and the
shared :mod:`suiteqt` UI kit.  No Tk UI modules are imported.  The CLI uses
the online lookup chain by default (matching the legacy Tk app); pass
``--offline`` to disable network lookups.  The window constructor and tests
default to an injected/offline provider so unit tests never touch the network.

Implemented: labeled database registry dropdown + New/Edit databases, live
stats, scan row (keyboard-wedge via suiteqt.scan.ScannerBurstFilter) with a
pluggable lookup provider, background per-database FIFO lookup queue (persisted
pending markers + resume on startup), search, sortable product table with
lookup/manual/discontinued/stock warnings, activity log, selection-dependent
actions, product details dialog (validation, stock mismatch warning, flags, CAS
base_fields save, delete with confirm, GS1 lookup + optional product image
thumbnail), manual add, undo history, export CSV/JSON, Audit lost tags /
Audit product catalog marks + Anomalies popup, Audit inventory 3-stage override
stock + deep link, a rich data quality dialog, and an All databases read-only
combined view.  Workflow UI (shared ``suiteqt.workflow_ui``) with per-aisle
identity permissions, Sync Data dialog and Live Mode (cloud mirror DB) are
wired through injectable clients/cloud ops; Price batches / category changes /
CoPOS populate / manage categories open real PySide6 dialogs/windows.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import queue
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent

for _path in (str(HERE), str(REPO)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from PySide6.QtCore import Qt, QTimer, QUrl, Signal  # noqa: E402
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from suiteqt.models import (  # noqa: E402
    ListTableModel,
    autosize_columns,
    configure_table_view,
    set_sort_indicator,
)
from suiteqt.preferences import Preferences, SettingsDialog  # noqa: E402
from suiteqt.scan import ScannerBurstFilter  # noqa: E402
from suiteqt.theme import PAL, apply_table_font, apply_theme, font_css  # noqa: E402
from suiteqt.widgets import (  # noqa: E402
    ActivityLog,
    InlineEditDelegate,
    StatusPillDelegate,
    add_menu_action,
    button,
    hline,
    label,
    menu_button,
    table_card,
)
from suiteqt.tableview import (  # noqa: E402
    ColumnController,
    enable_frozen_first_column,
    install_table_copy,
    notify,
)
from suiteqt.layouts import FlowLayout  # noqa: E402
from suiteqt.prefs import WindowState, ui_settings  # noqa: E402
from suiteqt.shortcuts import add_shortcut, install_search_shortcuts, shortcut_help_text  # noqa: E402

from bridge import UPSTREAM_DIR, cloud_agent as ca_mod, cloud_sync, dq, idb, spoilage_bridge  # noqa: E402
from bridge import workflow_client as wf_client  # noqa: E402
import suiteqt.workflow_ui as workflow_ui  # noqa: E402
from category_manage import (  # noqa: E402
    delete_category as _manage_delete_category,
    local_category_usage_counts as _manage_usage_counts,
    open_manage_categories_dialog,
    rename_category as _manage_rename_category,
)
from cloud_ui import (  # noqa: E402
    LiveConflictDialog,
    LiveInventoryDB,
    SyncDataDialog,
)
from copos_populate_qt import open_copos_populate_dialog  # noqa: E402
from dialogs import (  # noqa: E402
    AuditAnomaliesDialog,
    BulkQuantityDialog,
    DiagnosticsDialog,
    EditDatabasesDialog,
    InventoryAuditDialog,
    ManualAddDialog,
    MoveToDatabaseDialog,
    ProductDetailsDialog,
    QuickAddProductDialog,
    TextReportDialog,
    UndoHistoryDialog,
    default_fetch_image,
)
from dq_ui import open_data_quality_dialog  # noqa: E402
from models import (  # noqa: E402
    DEFAULT_SPOILAGE_BASE_URL,
    STATUS_PILL_COLORS,
    build_spoilage_check_link,
    decorate_row,
    needs_lookup_highlight,
    sort_rows,
    spoilage_check_args,
    status_display,
    table_columns,
)
from workflow_tools import (  # noqa: E402
    open_category_changes_window,
    open_price_batches_window,
)

ALL_DATABASES_LABEL = "All databases"


def _alive_dialog(dialog) -> bool:
    try:
        dialog.isHidden()
        return True
    except RuntimeError:
        return False


class InlineCategoryCombo(QComboBox):
    """Read-only category dropdown overlay used by the inline cell editor."""

    escaped = Signal()

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if event.key() == Qt.Key.Key_Escape:
            self.escaped.emit()
            return
        super().keyPressEvent(event)

# Tool identifiers + menu labels (wired to real dialogs/windows in the port).
STUB_TOOLS = (
    ("price_batches", "Price batches…"),
    ("category_changes", "Category changes…"),
    ("copos_populate", "Populate from CoPOS…"),
    ("manage_categories", "Manage categories…"),
)
TOOLS = STUB_TOOLS


def default_spoilage_link_callback(link: str, info: dict):
    """Launch the sibling Spoilage Tracker GUI (Tk parity default)."""
    ok, msg = spoilage_bridge.launch_spoilage_check(
        info.get("code", ""), info.get("shelf", 0),
        info.get("backstock", 0), info.get("total", 0))
    return ok, msg


def offline_lookup_provider(code: str):
    """Default offline lookup stub: never touches the network."""
    return {"lookup_status": "not_found"}, []


def online_lookup_provider(code: str):
    """Optional upstream online lookup chain (only used with --online)."""
    info, hits, had_error = idb.lookup_chain(code)
    return info, hits, had_error


def ensure_demo_databases(databases_dir: Path) -> bool:
    """Seed a safe synthetic demo when the databases folder has no labels."""
    registry = idb.DatabaseRegistry(base_dir=databases_dir)
    if sorted(registry.list_labels(), key=str.casefold):
        return False
    registry.base_dir.mkdir(parents=True, exist_ok=True)
    demo = registry.open("Default")
    try:
        demo.record_scan("000000000017", {
            "title": "Demo Sparkling Water 1 L", "brand": "Demo Brand",
            "vendor": "Demo Vendor", "category": "Beverages", "size": "1 L",
            "srp": 1.49, "cost": 0.75, "lookup_status": "found",
        }, ["demo"], 3)
        demo.record_scan("000000000024", {"lookup_status": "not_found"}, [], 1)
    finally:
        demo.close()
    aisle = registry.open("Demo Aisle")
    try:
        aisle.record_scan("000000000031", {
            "title": "Demo Oat Crackers", "brand": "Demo Brand",
            "vendor": "Demo Vendor", "category": "Crackers", "size": "8 oz",
            "srp": 3.99, "cost": 2.10, "lookup_status": "found",
        }, ["demo"], 2)
    finally:
        aisle.close()
    registry.set_order(["Default", "Demo Aisle"])
    return True


class InventoryMainWindow(QMainWindow):
    """Barcode Inventory main window — PySide6 implementation."""

    def __init__(self, db_path=None, databases_dir=None, label=None,
                 spoilage_db_path=None, lookup_provider=None, offline: bool = True,
                 spoilage_base_url=None, open_link_callback=None,
                 workflow_client=None, workflow_state_path=None,
                 cloud_config_path=None, cloud_api=None,
                 copos_db_path=None, open_url_callback=None, fetch_image=None,
                 lookup_retry_delay: float = 0.8, lookup_sleep=None,
                 sync_background=None, sync_interval=None):
        super().__init__()
        self._prefs = ui_settings()
        self.preferences = Preferences(self._prefs)
        self.offline = bool(offline)
        self.lookup_provider = lookup_provider or offline_lookup_provider
        self.spoilage_db_path = spoilage_db_path
        self.spoilage_base_url = spoilage_base_url or DEFAULT_SPOILAGE_BASE_URL
        self.open_link_callback = open_link_callback
        self.open_url_callback = open_url_callback
        self._fetch_image = fetch_image
        self.copos_db_path = copos_db_path
        self.lookup_retry_delay = float(lookup_retry_delay)
        self._lookup_sleep = lookup_sleep or time.sleep
        self._db_closed = False
        if workflow_state_path is not None:
            self.workflow_state_path = Path(workflow_state_path)
        elif os.environ.get("WORKFLOW_SESSION_PATH"):
            self.workflow_state_path = Path(os.environ["WORKFLOW_SESSION_PATH"]).expanduser()
        else:
            self.workflow_state_path = REPO / "workflow-session.json"
        self.cloud_config_path = (Path(cloud_config_path) if cloud_config_path
                                  else cloud_sync.config_path())
        self.cloud_api = cloud_api if cloud_api is not None else cloud_sync
        self.cloud_agent = None
        self._cloud_interval = sync_interval
        self._cloud_events: queue.Queue = queue.Queue()
        self._cloud_poll_timer = QTimer(self)
        self._cloud_poll_timer.setInterval(200)
        self._cloud_poll_timer.timeout.connect(self._poll_cloud_events)
        self.cloud_status_text = ""
        self._cat_editor = None
        self._cat_editor_index = None
        self._cat_editor_code = None

        base_dir = (Path(databases_dir) if databases_dir
                    else idb.DatabaseRegistry().base_dir)
        self.registry = idb.DatabaseRegistry(base_dir=base_dir)
        self.category_reg = idb.CategoryRegistry(base_dir=base_dir)

        # ── Workflow client + cached identity (offline-safe at startup) ──
        self.workflow_client = workflow_client or wf_client.WorkflowClient(
            state_path=self.workflow_state_path, repo_dir=UPSTREAM_DIR)
        self.workflow_window = None
        self._workflow_switching = False
        try:
            loader = getattr(self.workflow_client, "_load_state", None)
            if callable(loader):
                loader()
        except Exception:
            pass
        self.workflow_identity = getattr(self.workflow_client, "identity", None)

        self._init_cloud_agent(db_path, sync_background)
        if db_path is not None:
            self.label = idb.DatabaseRegistry.label_for_path(db_path)
            self.db = self.registry.open_path(db_path)
        else:
            if label:
                self.label = idb.display_label(idb.slugify(label))
            else:
                labels = sorted(self.registry.list_labels(), key=str.casefold)
                saved_db = None
                if self._prefs is not None:
                    saved_db = self._prefs.value("ui/inventory/database")
                default_aisle = str(self.preferences.get("default_aisle") or "")
                if saved_db and str(saved_db) in labels:
                    self.label = str(saved_db)
                elif default_aisle and default_aisle in labels:
                    self.label = default_aisle
                else:
                    self.label = "Default" if "Default" in labels else (
                        labels[0] if labels else "Default")
            if self.workflow_identity:
                allowed_wf = self._workflow_allowed_labels(sorted(self.registry.list_labels(), key=str.casefold))
                if allowed_wf and self.label not in allowed_wf:
                    self.label = allowed_wf[0]
            self.db = self._open_label_db(self.label)
        self.db_path = self.db.path

        self._buf: list[str] = []
        self._times: list[float] = []
        self._last_scan = (None, 0.0)
        self.audit_lost_mode = False
        self.audit_product_mode = False
        self.inventory_audit_mode = False
        self._all_databases_mode = False
        self._all_rows: list[dict] = []
        self._audit_marks: dict[str, dict[str, set[str]]] = {}
        self._inventory_audit_popup = None
        self._edit_dialog = None
        self._anomalies_dialog = None
        self._undo_dialog = None
        self._data_quality_dialog = None
        self._manual_add_dialog = None
        self._price_batches_window = None
        self._category_changes_window = None
        self._sync_data_dialog = None
        self._sort_col: str | None = None
        self._sort_desc = False
        self._rows: list[dict] = []
        self.stub_log: list[str] = []
        self._last_spoilage_link = None

        # ── Per-database FIFO lookup queue (persisted pending markers) ──
        self._lookup_queue: queue.Queue = queue.Queue()
        self._lookup_results: queue.Queue = queue.Queue()
        self._pending_jobs: dict[str, dict[str, dict]] = {}
        self._lookup_worker: threading.Thread | None = None
        self._lookup_poll_timer = QTimer(self)
        self._lookup_poll_timer.setInterval(120)
        self._lookup_poll_timer.timeout.connect(self._poll_results)

        # ── Live Mode state (mirror DB + conflict/refresh state) ──
        self.live_mode = False
        self._local_registry = self.registry
        self._live_registry = None
        self._live_cfg = None
        self._live_pending = 0
        self._live_resolving = False
        self._live_refreshing = False
        self._live_relookup_codes: set[str] = set()
        self._sync_data_dialog = None
        self._live_refresh_timer = QTimer(self)
        self._live_refresh_timer.setSingleShot(True)
        self._live_refresh_timer.timeout.connect(self._start_live_refresh)
        self._live_paused = threading.Event()
        self._live_paused.set()
        self._live_q: queue.Queue = queue.Queue()
        self._live_results: queue.Queue = queue.Queue()

        self._build_ui()
        self._window_state = WindowState(self, "inventory", settings=self._prefs)
        activity_log = getattr(self, "activity_log", None)
        if activity_log is not None:
            activity_log.collapsedChanged.connect(
                lambda collapsed: self._window_state.set_value(
                    "log_collapsed", bool(collapsed)))
            activity_log.set_collapsed(
                bool(self._window_state.value("log_collapsed", False, type=bool)),
                emit=False)
        saved_sort = self._window_state.value("sort_col")
        if saved_sort and any(c.key == saved_sort for c in self.columns):
            self._sort_col = str(saved_sort)
            self._sort_desc = bool(self._window_state.value(
                "sort_desc", False, type=bool))
            self._update_heading_indicators()
        saved_search = str(self._window_state.value("search", "") or "")
        if saved_search and hasattr(self, "search_entry"):
            self.search_entry.blockSignals(True)
            self.search_entry.setText(saved_search)
            self.search_entry.blockSignals(False)
        saved_filters = str(self._window_state.value("quick_filters", "") or "")
        for key in saved_filters.split(","):
            chip = getattr(self, "filter_chips", {}).get(key)
            if chip is not None:
                chip.blockSignals(True)
                chip.setChecked(True)
                chip.blockSignals(False)
        self._sync_not_found_controls()
        self._refresh_db_choices()
        self._apply_workflow_permissions()
        self.refresh_list()
        if not self.model.rows and self._active_quick_filters():
            # A persisted quick filter (e.g. "Not found") can match nothing in
            # the selected aisle. Never open to a blank table: clear the saved
            # filters and show the database contents instead.
            self._clear_quick_filters()
        self._update_window_title()
        self._remember_recent_database(self.label)
        self._install_shortcuts()

        self.scan_filter = ScannerBurstFilter(
            self._on_burst_scan,
            is_blocked=lambda: QApplication.activeModalWidget() is not None,
            parent=self)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self.scan_filter)

        self._log(f"Ready. Database '{self.label}': {self.db_path}")
        self._log("Scan with the barcode reader, or type/paste a UPC and press Enter.")
        self._log("Shortcuts: Ctrl+F search · Esc clear · F5 refresh · F2 details · "
                  "Delete · Ctrl+Z undo · Ctrl+E export CSV")
        self.scan_entry.setFocus()
        self._lookup_worker = threading.Thread(
            target=self._queue_worker, daemon=True, name="lookup-queue")
        self._lookup_worker.start()
        self._lookup_poll_timer.start()
        self._resume_pending_lookups()
        self._update_queue_status()
        if self.cloud_agent is not None:
            self.cloud_agent.start()
            self._cloud_poll_timer.start()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.setWindowTitle("Barcode Inventory")
        self.resize(1120, 780)
        self.setMinimumSize(860, 600)

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(16, 12, 16, 10)
        layout.setSpacing(6)

        # ── Header: title + actions, with a separate status strip below so
        # long workflow/stats/cloud labels never get squeezed off the edge ──
        header = QHBoxLayout()
        header.addWidget(label("Barcode Inventory", "title"))
        self.header_db_label = label(self.label, "subtitle")
        header.addWidget(self.header_db_label)
        header.addStretch(1)
        self.audit_status_label = label("", "muted")
        header.addWidget(self.audit_status_label)
        self.workflow_btn = button(
            "Workflow…", self._open_workflow_ui,
            tooltip="Sign in, inbox, tasks, users and access log")
        header.addWidget(self.workflow_btn)
        layout.addLayout(header)

        status_row = QHBoxLayout()
        self.workflow_badge = label("", "muted")
        status_row.addWidget(self.workflow_badge)
        self.stats_label = label("0 products", "statPill")
        status_row.addWidget(self.stats_label)
        self.queue_status_label = label("", "muted")
        status_row.addWidget(self.queue_status_label)
        status_row.addStretch(1)
        self.cloud_status_label = label("", "muted")
        status_row.addWidget(self.cloud_status_label)
        layout.addLayout(status_row)

        # ── Tool actions (kept on self for programmatic callers/tests) ──
        self.menu_tool_actions: dict[str, QAction] = {}
        for key, title in STUB_TOOLS:
            act = QAction(title, self)
            act.triggered.connect(lambda checked=False, k=key: self._tool_handler(k)())
            act.setToolTip(self._tool_tooltip(key))
            self.menu_tool_actions[key] = act
        self.tool_actions = self.menu_tool_actions
        self.stub_actions = self.menu_tool_actions
        self.price_batches_btn = self.menu_tool_actions["price_batches"]
        self.category_changes_btn = self.menu_tool_actions["category_changes"]
        self.copos_populate_btn = self.menu_tool_actions["copos_populate"]
        self.manage_cat_btn = self.menu_tool_actions["manage_categories"]

        # ── Compact toolbar: database picker + grouped dropdown buttons ──
        row1 = FlowLayout(spacing=6)
        row1.addWidget(label("Database:", "muted"))
        self.db_combo = QComboBox()
        self.db_combo.setMinimumWidth(170)
        self.db_combo.currentTextChanged.connect(self._on_db_combo_changed)
        row1.addWidget(self.db_combo)

        self.databases_btn, databases_menu = menu_button(
            "Databases ▾",
            tooltip="New / edit databases, recent databases and Move to")
        self.new_db_btn = add_menu_action(
            databases_menu, "+ New database…", self._new_database_ui,
            tooltip="Create a new labeled database and switch to it")
        self.edit_db_btn = add_menu_action(
            databases_menu, "Edit databases…", self._edit_databases_ui,
            tooltip="Reorder, copy, rename, clear or delete labeled databases")
        databases_menu.addSeparator()
        self.move_to_btn = add_menu_action(
            databases_menu, "Move to:…", self._move_selected_database,
            tooltip="Move selected products to another aisle database")
        row1.addWidget(self.databases_btn)

        self.sync_menu_btn, sync_menu = menu_button(
            "Sync ▾", tooltip="Sync the catalog with the cloud and toggle Live Mode")
        self.sync_btn = add_menu_action(
            sync_menu, "Sync Data", self._open_sync_data_ui,
            tooltip="Sync the local catalog copy with the cloud catalog")
        self.live_btn = add_menu_action(
            sync_menu, "Live Mode", self._toggle_live_mode, checkable=True,
            tooltip="Mirror the shared cloud database (Live Mode)")
        row1.addWidget(self.sync_menu_btn)

        self.product_btn, product_menu = menu_button(
            "Product ▾", tooltip="Add, edit, export and bulk product actions")
        self.details_btn = add_menu_action(
            product_menu, "Details…", self.show_selected_details,
            tooltip="Edit the selected product (or double-click a row)")
        self.manual_add_btn = add_menu_action(
            product_menu, "+ Add product…", self._open_manual_add,
            tooltip="Add a product by hand")
        product_menu.addSeparator()
        self.export_csv_action = add_menu_action(
            product_menu, "Export as CSV…", lambda: self._export_ui("csv"))
        self.export_json_action = add_menu_action(
            product_menu, "Export as JSON…", lambda: self._export_ui("json"))
        self.export_selected_csv_action = add_menu_action(
            product_menu, "Export selected as CSV…",
            lambda: self._export_selected_ui("csv"))
        self.export_selected_json_action = add_menu_action(
            product_menu, "Export selected as JSON…",
            lambda: self._export_selected_ui("json"))
        product_menu.addSeparator()
        self.bulk_qty_action = add_menu_action(
            product_menu, "Edit quantity in bulk…",
            self.edit_selected_quantity_bulk,
            tooltip="Set quantity on hand to one number for all selected products")
        self.qty_plus_action = add_menu_action(
            product_menu, "+1 Qty", lambda: self._adjust_qty(1),
            tooltip="Add 1 to quantity on hand for all selected products")
        self.qty_minus_action = add_menu_action(
            product_menu, "−1 Qty", lambda: self._adjust_qty(-1),
            tooltip="Subtract 1 from quantity on hand for all selected products")
        self.archive_discontinued_action = add_menu_action(
            product_menu, "Mark discontinued (selected)",
            self._archive_discontinued_selected)
        self.clear_discontinued_action = add_menu_action(
            product_menu, "Clear discontinued (selected)",
            self._clear_discontinued_selected)
        self.mark_manually_populated_action = add_menu_action(
            product_menu, "Mark manually populated (selected)",
            self._mark_manually_populated_selected,
            tooltip="Mark selected products as manually populated (hide Not found highlighting)")
        self.clear_manually_populated_action = add_menu_action(
            product_menu, "Clear manually populated (selected)",
            self._clear_manually_populated_selected)
        product_menu.addSeparator()
        self.show_not_found_action = add_menu_action(
            product_menu, "Show not found products (0)",
            self._toggle_show_not_found,
            checkable=True,
            tooltip="Products not found by lookup are hidden from the normal "
                    "view; toggle on to show only those unknown products")
        self.export_btn = self.product_btn
        row1.addWidget(self.product_btn)

        self.tools_btn, tools_menu = menu_button(
            "Tools ▾", tooltip="Data quality, CoPOS populate, price batches and undo")
        self.dq_btn = add_menu_action(tools_menu, "Data quality…",
                                      self._show_data_quality)
        tools_menu.addAction(self.copos_populate_btn)
        tools_menu.addAction(self.price_batches_btn)
        tools_menu.addAction(self.category_changes_btn)
        tools_menu.addSeparator()
        self.undo_btn = add_menu_action(tools_menu, "Undo changes…",
                                        self._show_undo_history)
        row1.addWidget(self.tools_btn)

        self.categories_btn, categories_menu = menu_button(
            "Categories ▾", tooltip="Add, manage or rename product categories")
        self.add_cat_btn = add_menu_action(
            categories_menu, "＋ Add category", self._add_category_ui)
        categories_menu.addAction(self.manage_cat_btn)
        row1.addWidget(self.categories_btn)

        self.audit_menu_btn, audit_menu = menu_button(
            "Audit ▾", tooltip="Audit lost tags / Audit product catalog / Audit inventory modes and anomalies")
        self.audit_lost_btn = add_menu_action(
            audit_menu, "Audit lost tags", self.toggle_audit_lost_mode,
            checkable=True,
            tooltip="Audit lost tags: known catalog items are marked seen; unscanned catalog items are missing tags; unknown UPCs are skipped")
        self.audit_product_btn = add_menu_action(
            audit_menu, "Audit product catalog", self.toggle_audit_product_mode,
            checkable=True,
            tooltip="Audit product catalog: existing UPCs ignored; new UPCs added once and queued for lookup (green)")
        self.inventory_audit_btn = add_menu_action(
            audit_menu, "Audit inventory", self.toggle_inventory_audit_mode, checkable=True,
            tooltip="Audit inventory: open Override stock count for scanned items")
        self.anomalies_btn = add_menu_action(
            audit_menu, "Anomalies", self.show_audit_anomalies)
        audit_menu.addSeparator()
        audit_menu.addAction("Reset audit marks", lambda: self._reset_audit_marks())
        row1.addWidget(self.audit_menu_btn)

        self.columns_btn = button("Columns",
                                  tooltip="Show/hide, reorder or reset table columns")
        self.columns_btn.setProperty("hasMenu", True)
        row1.addWidget(self.columns_btn)
        layout.addLayout(row1)

        layout.addWidget(hline())

        # ── Scan row ──
        scan_row = QHBoxLayout()
        scan_row.addWidget(label("Scan or enter UPC/EAN:"))
        self.scan_entry = QLineEdit()
        self.scan_entry.setPlaceholderText("Scan or type UPC/EAN and press Enter")
        self.scan_entry.setMinimumWidth(300)
        self.scan_entry.setStyleSheet(
            f"{font_css(1.08)} padding: 4px 7px;")
        self.scan_entry.returnPressed.connect(self._manual_add)
        scan_row.addWidget(self.scan_entry)
        self.add_btn = button("Add", self._manual_add, "primary")
        scan_row.addWidget(self.add_btn)
        scan_row.addWidget(label("HID scanner works anywhere in the window", "muted"))
        scan_row.addStretch(1)
        layout.addLayout(scan_row)

        # ── Search / category / selected-row actions row ──
        search_row = QHBoxLayout()
        search_row.addWidget(label("Search:", "muted"))
        self.search_entry = QLineEdit()
        self.search_entry.setPlaceholderText("UPC, product, brand, category")
        self.search_entry.setMinimumWidth(180)
        self.search_entry.setToolTip("Ctrl+F focus search · Esc clear · F5 refresh")
        self.search_entry.textChanged.connect(self._on_search_changed)
        search_row.addWidget(self.search_entry, 1)
        self.match_label = label("", "muted")
        self.match_label.setMinimumWidth(84)
        search_row.addWidget(self.match_label)
        search_row.addSpacing(8)
        search_row.addWidget(label("Category:", "muted"))
        self.table_cat_combo = QComboBox()
        self.table_cat_combo.setMinimumWidth(160)
        self.table_cat_combo.setEnabled(False)
        self.table_cat_combo.activated.connect(
            lambda _i: self._apply_category_from_selection())
        search_row.addWidget(self.table_cat_combo)
        self.relookup_btn = button("↻ Re-lookup", self._refresh_selected)
        search_row.addWidget(self.relookup_btn)
        self.delete_btn = button("⌫ Delete", self._delete_selected, "danger")
        search_row.addWidget(self.delete_btn)
        self.action_buttons = [self.relookup_btn, self.delete_btn]
        self.bulk_btn, bulk_menu = menu_button(
            "Bulk ▾", tooltip="Actions apply to every selected row")
        bulk_menu.addSeparator()
        self.bulk_category_menu = bulk_menu.addMenu("Set category")
        self.bulk_category_menu.aboutToShow.connect(self._rebuild_bulk_category_menu)
        bulk_menu.addAction(self.archive_discontinued_action)
        bulk_menu.addAction(self.clear_discontinued_action)
        bulk_menu.addAction(self.mark_manually_populated_action)
        bulk_menu.addAction(self.clear_manually_populated_action)
        bulk_menu.addSeparator()
        bulk_menu.addAction(self.export_selected_csv_action)
        bulk_menu.addAction(self.export_selected_json_action)
        bulk_menu.addAction(self.move_to_btn)
        search_row.addWidget(self.bulk_btn)
        layout.addLayout(search_row)

        # Quick filter chips (persisted in QSettings; styled by shared QSS)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        filter_row.addWidget(label("Quick filters:", "muted"))
        self.filter_chips: dict[str, QPushButton] = {}
        for key, title, tip in (
            ("notfound", "Not found (0)",
             "Show only products not found by lookup; unchecked hides them from the normal view"),
            ("missing", "Missing info",
             "Products missing lookup status, vendor, category, cost or SRP"),
            ("low", "Low stock", "Low or out-of-stock quantities (≤2 units)"),
            ("negative", "Negative (0)",
             "Show only products with negative quantity on hand (over-sold / bad movement)"),
            ("discontinued", "Discontinued", "Products flagged discontinued"),
        ):
            chip = QPushButton(title)
            chip.setObjectName("filterChip")
            chip.setCheckable(True)
            chip.setToolTip(tip)
            chip.toggled.connect(lambda _c, _k=key: self._on_quick_filter_toggled())
            filter_row.addWidget(chip)
            self.filter_chips[key] = chip
        self.clear_filters_btn = button("Clear filters", self._clear_quick_filters)
        filter_row.addWidget(self.clear_filters_btn)
        filter_row.addStretch(1)
        layout.addLayout(filter_row)

        # ── Product table ──
        self.columns = table_columns()
        self.model = ListTableModel(self.columns, [], row_key="upc")
        self.table = QTableView()
        configure_table_view(self.table, self.model, select_rows=True, single=False)
        self.table.setAlternatingRowColors(False)
        self.table.horizontalHeader().setSectionsClickable(True)
        self.table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        self.table.clicked.connect(self._on_table_clicked)
        self.table.doubleClicked.connect(self._on_row_double_clicked)
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        apply_table_font(self.table)
        autosize_columns(self.table, self.columns, caps={
            "upc": 175, "title": 300, "brand": 160, "category": 180,
            "size": 110, "srp": 80, "cost": 80, "qty": 60,
            "status": 100, "database": 140,
        })
        # Movable/hideable columns, consistent interactive resizing for every
        # heading (no Stretch column), persisted per user via QSettings.
        self.column_controller = ColumnController(
            self.table, self.columns, settings_key="inventory", parent=self,
            pinned_key="upc")
        self.table._suite_columns = self.column_controller
        self.columns_btn.setMenu(
            self.column_controller.build_menu(self.columns_btn))
        self.status_col_index = self._column_index("status")
        if self.status_col_index >= 0:
            self.table.setItemDelegateForColumn(
                self.status_col_index,
                StatusPillDelegate(colors=STATUS_PILL_COLORS, width_hint=94,
                                   parent=self.table))
        # Inline single-field editors (double-click SRP, Cost or Qty cell)
        self._inline_delegates: list[InlineEditDelegate] = []
        for key, kind_name, dec in (("srp", "number", 2), ("cost", "number", 2),
                                    ("qty", "int", 0)):
            col_idx = self._column_index(key)
            if col_idx < 0:
                continue
            delegate = InlineEditDelegate(
                on_commit=self._on_inline_edit_commit, kind=kind_name,
                minimum=(-idb.MAX_QUANTITY if key == "qty" else 0),
                maximum=10_000_000, decimals=dec,
                parent=self.table)
            self.table.setItemDelegateForColumn(col_idx, delegate)
            self._inline_delegates.append(delegate)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked)
        install_table_copy(self.table, cell_label="UPC",
                           extra_actions=self._context_menu_actions,
                           select_on_context_menu=True)
        enable_frozen_first_column(self.table, sticky_key="upc")
        layout.addWidget(table_card(self.table), 1)

        # ── Activity log ──
        self.activity_log = ActivityLog("Activity Log", height=96)
        layout.addWidget(self.activity_log)

        # ── Menu bar ──
        menu_bar = self.menuBar()
        file_menu = menu_bar.addMenu("File")
        file_menu.addAction("New database…", self._new_database_ui)
        file_menu.addAction("Edit databases…", self._edit_databases_ui)
        file_menu.addAction("Add product…", self._open_manual_add)
        self.recent_menu = file_menu.addMenu("Recent databases")
        file_menu.addSeparator()
        file_menu.addAction("Export CSV…", lambda: self._export_ui("csv"))
        file_menu.addAction("Export JSON…", lambda: self._export_ui("json"))
        file_menu.addSeparator()
        quit_act = file_menu.addAction("Quit", self.close)
        quit_act.setShortcut(QKeySequence.StandardKey.Quit)

        audit_menu = menu_bar.addMenu("Audit")
        audit_menu.addAction("Audit lost tags", self.toggle_audit_lost_mode)
        audit_menu.addAction("Audit product catalog", self.toggle_audit_product_mode)
        audit_menu.addAction("Audit inventory", self.toggle_inventory_audit_mode)
        audit_menu.addAction("Anomalies", self.show_audit_anomalies)
        audit_menu.addAction("Reset audit marks", lambda: self._reset_audit_marks())

        help_menu = menu_bar.addMenu("Help")
        help_menu.addAction("Settings…", self._open_settings)
        help_menu.addAction("Keyboard shortcuts", self._show_shortcuts_help)
        help_menu.addAction("Health & diagnostics…", self._show_diagnostics)

        self._refresh_category_choices()
        self._style_live_button()
        self._update_action_buttons()

    # ------------------------------------------------------------------
    # Logging / stats
    # ------------------------------------------------------------------
    def _log(self, msg: str) -> None:
        self.activity_log.log(msg)

    def _toast(self, msg: str, kind: str = "info", ms: int = 2600):
        """Non-blocking toast for instant feedback (log keeps audit detail)."""
        try:
            return notify(self, msg, kind=kind, ms=ms)
        except Exception:  # noqa: BLE001 - feedback must never break an action
            return None

    def clear_log(self) -> None:
        self.activity_log.clear()

    def log_text(self) -> str:
        return self.activity_log.text()

    def update_stats(self) -> None:
        if self._is_all_databases():
            rows = self._all_rows or []
            s = {
                "products": len(rows),
                "identified": sum(1 for r in rows
                                  if not needs_lookup_highlight(r)),
                "units": sum(int(r.get("quantity_on_hand") or 0) for r in rows),
            }
        else:
            s = self.db.stats()
        self.stats_label.setText(
            f"{s['products']} products  ·  {s['identified']} identified  ·  "
            f"{s['units']} units on hand")

    # ------------------------------------------------------------------
    # UI preferences, search, shortcuts
    # ------------------------------------------------------------------
    def _set_ui_pref(self, name: str, value) -> None:
        if getattr(self, "_window_state", None) is not None:
            self._window_state.set_value(name, value)
        elif self._prefs is not None:
            self._prefs.setValue(f"ui/inventory/{name}", value)

    def _update_match_label(self, rows: list[dict], query: str) -> None:
        if not hasattr(self, "match_label"):
            return
        q = (query or "").strip()
        if q:
            self.match_label.setText(f"{len(rows)} match(es)")
        else:
            self.match_label.setText(f"{len(rows)} shown")

    def _on_search_changed(self, _text: str = "") -> None:
        if hasattr(self, "search_entry"):
            self._set_ui_pref("search", self.search_entry.text())
        self.refresh_list()

    def _active_quick_filters(self) -> set[str]:
        return {key for key, chip in getattr(self, "filter_chips", {}).items()
                if chip.isChecked()}

    def _on_quick_filter_toggled(self) -> None:
        active = sorted(self._active_quick_filters())
        self._set_ui_pref("quick_filters", ",".join(active))
        self._sync_not_found_controls()
        self.refresh_list()

    def _set_not_found_count(self, count: int) -> None:
        """Update the hidden not-found toggle count and menu/chip labels."""
        self._not_found_count = max(0, int(count))
        chip = getattr(self, "filter_chips", {}).get("notfound")
        if chip is not None:
            chip.setText(f"Not found ({self._not_found_count})")
        act = getattr(self, "show_not_found_action", None)
        if act is not None:
            act.setText(f"Show not found products ({self._not_found_count})")

    def _set_negative_count(self, rows: list[dict]) -> None:
        chip = getattr(self, "filter_chips", {}).get("negative")
        if chip is None:
            return
        count = sum(1 for r in rows
                    if int(r.get("quantity_on_hand") or 0) < 0)
        chip.setText(f"Negative ({count})")

    def _sync_not_found_controls(self) -> None:
        """Keep the Product-menu toggle and quick-filter chip in sync."""
        chip = getattr(self, "filter_chips", {}).get("notfound")
        act = getattr(self, "show_not_found_action", None)
        if chip is None or act is None:
            return
        checked = bool(chip.isChecked())
        if act.isChecked() != checked:
            act.blockSignals(True)
            act.setChecked(checked)
            act.blockSignals(False)

    def _toggle_show_not_found(self) -> None:
        chip = getattr(self, "filter_chips", {}).get("notfound")
        act = getattr(self, "show_not_found_action", None)
        if chip is None or act is None:
            return
        wanted = bool(act.isChecked())
        if chip.isChecked() != wanted:
            chip.blockSignals(True)
            chip.setChecked(wanted)
            chip.blockSignals(False)
        self._on_quick_filter_toggled()

    def _clear_quick_filters(self) -> None:
        for chip in getattr(self, "filter_chips", {}).values():
            chip.blockSignals(True)
            chip.setChecked(False)
            chip.blockSignals(False)
        self._sync_not_found_controls()
        self._set_ui_pref("quick_filters", "")
        self.refresh_list()

    def _row_lookup_pending(self, row: dict) -> bool:
        """True while a queued lookup is still in flight for this row."""
        slug = row.get("_db_slug")
        if not slug and hasattr(self, "_current_slug"):
            slug = self._current_slug()
        jobs = getattr(self, "_pending_jobs", {}).get(slug) or {}
        return bool(row.get("upc")) and row.get("upc") in jobs

    def _passes_quick_filters(self, row: dict) -> bool:
        active = self._active_quick_filters()
        unknown = needs_lookup_highlight(row)
        reveal_key = f"{row.get('db_slug') or self._current_slug()}::{row.get('upc')}"
        revealed = reveal_key in getattr(self, "_quick_add_reveal", set())
        if "notfound" in active:
            if not unknown:
                return False
        elif (unknown and not (getattr(self, "audit_lost_mode", False)
                               or getattr(self, "audit_product_mode", False))
              and not self._row_lookup_pending(row) and not revealed):
            # Unknown (not found, not manually populated) products are hidden
            # from the normal view; audit catalog modes, in-flight scans and
            # quick-added products stay visible so lookup results can be seen.
            return False
        if not active:
            return True
        if "missing" in active:
            complete = (
                not needs_lookup_highlight(row)
                and bool(row.get("brand")) and bool(row.get("vendor"))
                and bool(row.get("category"))
                and row.get("cost") not in (None, "")
                and row.get("srp") not in (None, ""))
            if complete:
                return False
        if "low" in active and status_display(row) not in ("LOW", "OUT"):
            return False
        if "negative" in active:
            try:
                if int(row.get("quantity_on_hand") or 0) >= 0:
                    return False
            except (TypeError, ValueError):
                return False
        if "discontinued" in active and not idb.coerce_flag_safe(
                row.get("discontinued")):
            return False
        return True

    def _recent_databases(self) -> list[str]:
        raw = self._window_state.value("recent_databases", "") if getattr(self, "_window_state", None) else ""
        if not raw:
            return []
        try:
            data = json.loads(str(raw))
        except (TypeError, ValueError):
            data = [x.strip() for x in str(raw).split(",") if x.strip()]
        if not isinstance(data, list):
            return []
        return [str(x) for x in data if str(x).strip()][:8]

    def _remember_recent_database(self, label: str) -> None:
        if not label:
            return
        recent = [x for x in self._recent_databases() if x != label]
        recent.insert(0, label)
        recent = recent[:8]
        self._set_ui_pref("recent_databases", json.dumps(recent))
        self._rebuild_recent_menu()

    def _rebuild_recent_menu(self) -> None:
        menu = getattr(self, "recent_menu", None)
        if menu is None:
            return
        menu.clear()
        recent = self._recent_databases()
        if not recent:
            empty = menu.addAction("No recent databases")
            empty.setEnabled(False)
            return
        try:
            existing = set(sorted(self.registry.list_labels(), key=str.casefold))
        except Exception:  # noqa: BLE001
            existing = set()
        for label in recent:
            missing = label not in existing
            act = menu.addAction(f"{label} (missing)" if missing else label)
            act.setEnabled(not missing)
            if not missing:
                act.triggered.connect(lambda checked=False, l=label: self._switch_db(l))
        menu.addSeparator()
        clear = menu.addAction("Clear recent databases")
        clear.triggered.connect(lambda checked=False: self._clear_recent_databases())

    def _clear_recent_databases(self) -> None:
        self._set_ui_pref("recent_databases", "[]")
        self._rebuild_recent_menu()

    def _show_shortcuts_help(self):
        dlg = TextReportDialog(self, "Keyboard shortcuts",
                               shortcut_help_text(), width=620, height=360)
        dlg.setModal(False)
        dlg.show()
        self._shortcuts_dialog = dlg
        return dlg

    def _diagnostics_text(self) -> str:
        lines = [
            "Barcode Inventory — local health & diagnostics",
            "================================================",
            f"Database: {self.label}",
            f"Database path: {getattr(self, 'db_path', '')}",
            f"All databases view: {self._is_all_databases()}",
            f"Rows loaded: {len(getattr(self.model, 'rows', []))}",
        ]
        try:
            counts = self.db.stats()
            lines.append(
                f"Database totals: {counts.get('products')} products · "
                f"{counts.get('identified')} identified · {counts.get('units')} units")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"Database totals unavailable: {exc}")
        try:
            labels = sorted(self.registry.list_labels(), key=str.casefold)
            lines.append(f"Labeled databases ({len(labels)}): {', '.join(labels)}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"Registry unavailable: {exc}")
        ident = getattr(self, "workflow_identity", None)
        if ident:
            user = ident.get("user") or {}
            lines.append(
                f"Workflow: {ident.get('name') or user.get('name') or 'signed in'} · "
                f"role {ident.get('role') or user.get('role') or 'unknown'}")
        else:
            lines.append("Workflow: not signed in (offline defaults)")
        lines.append(
            f"Cloud sync: {self.cloud_status_text or 'not connected'}"
            f" · Live Mode: {self.live_mode}")
        pending = sum(len(v) for v in getattr(self, "_pending_jobs", {}).values())
        lines.append(f"Pending lookups: {pending} · Lookup offline: {self.offline}")
        try:
            lines.append(f"Spoilage store: {self.spoilage_db_path or spoilage_bridge.default_spoilage_store_path()}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"Spoilage store: unavailable ({exc})")
        lines.append(f"Workflow session: {self.workflow_state_path}")
        lines.append(f"Cloud config: {self.cloud_config_path}")
        lines.append(f"App files: {HERE}")
        return "\n".join(lines)

    def _show_diagnostics(self):
        dlg = DiagnosticsDialog(
            self, "Health & diagnostics — Barcode Inventory", self._diagnostics_text)
        dlg.setModal(False)
        dlg.show()
        self._diagnostics_dialog = dlg
        return dlg

    def _install_shortcuts(self) -> None:
        install_search_shortcuts(
            self, getattr(self, "search_entry", None),
            refresh=lambda: self.refresh_list(prefer_code=self.selected_code()),
        )
        add_shortcut(self, "F2", self.show_selected_details, "edit")
        add_shortcut(self, "Delete", self._delete_selected, "delete")
        add_shortcut(self, "Ctrl+Z", self._show_undo_history, "undo")
        add_shortcut(self, "Ctrl+E", lambda: self._export_ui("csv"), "export",
                     allow_in_text=True)
        add_shortcut(self, "Ctrl+,", self._open_settings, "settings",
                     allow_in_text=True)

    # ------------------------------------------------------------------
    # Preferences dialog + application
    # ------------------------------------------------------------------
    def _open_settings(self):
        try:
            aisles = list(sorted(self.registry.list_labels(), key=str.casefold))
        except Exception:
            aisles = []
        dlg = SettingsDialog(
            self, self.preferences, aisles=aisles, app_name="Barcode Inventory",
            show_sync=True, show_email=False, on_save=self._apply_preferences)
        self._settings_dialog = dlg
        dlg.show()
        return dlg

    def _apply_preferences(self, data=None) -> None:
        self._apply_table_font()
        if hasattr(self, "table"):
            self.table.viewport().update()
        if hasattr(self, "_window_state") and self._window_state is not None:
            # keep WindowState backed by the same QSettings store
            try:
                self._window_state.settings = self.preferences.settings
            except Exception:
                pass
        self._log("Settings saved.")
        self._toast("Settings saved", "success")

    def _apply_table_font(self) -> None:
        if hasattr(self, "table"):
            apply_table_font(self.table)

    def _auto_refresh_ms(self) -> int:
        try:
            seconds = int(self.preferences.get("auto_refresh_seconds") or 30)
        except (TypeError, ValueError):
            seconds = 30
        return max(5, seconds) * 1000

    # ------------------------------------------------------------------
    # Labeled databases
    # ------------------------------------------------------------------
    def _default_databases_dir(self) -> Path:
        return (HERE.parent / "databases").resolve()

    def _open_label_db(self, label: str):
        if getattr(self, "live_mode", False):
            path = self.registry.path_for(label)
            return LiveInventoryDB(str(path), self)
        agent = getattr(self, "cloud_agent", None)
        if agent is not None:
            slug = idb.slugify(label)
            path = cloud_sync.local_db_path(self.registry, slug)
            return ca_mod.SyncedInventoryDB(
                str(path), agent, slug, label,
                audit_getter=lambda: self.audit_product_mode)
        return self.registry.open(label)

    def _current_slug(self) -> str:
        return idb.slugify(self.label)

    def _refresh_db_choices(self) -> None:
        all_labels = list(sorted(self.registry.list_labels(), key=str.casefold))
        labels = self._workflow_allowed_labels(all_labels)
        if not labels and self._workflow_access_label(self.label) != "none":
            labels = [self.label]
        elif self.label not in labels and self._workflow_access_label(self.label) != "none":
            labels = [self.label, *labels]
        items = ([ALL_DATABASES_LABEL] + labels) if labels else []
        self.db_combo.blockSignals(True)
        self.db_combo.clear()
        self.db_combo.addItems(items)
        if self._is_all_databases():
            idx = self.db_combo.findText(ALL_DATABASES_LABEL)
            if idx >= 0:
                self.db_combo.setCurrentIndex(idx)
        else:
            idx = self.db_combo.findText(self.label)
            if idx >= 0:
                self.db_combo.setCurrentIndex(idx)
        self.db_combo.blockSignals(False)

    def refresh_db_choices(self) -> None:
        """Public alias used by dialogs (mirrors upstream name)."""
        self._refresh_db_choices()

    def _on_db_combo_changed(self, text: str) -> None:
        if text == ALL_DATABASES_LABEL:
            self._show_all_databases()
            return
        if not text:
            return
        if self._workflow_access_label(text) == "none":
            self._log(f"Workflow: no access to database '{text}'.")
            self._refresh_db_choices()
            return
        if idb.slugify(text) == idb.slugify(self.label):
            if self._is_all_databases():
                self._switch_db(self.label)
            else:
                self._refresh_db_choices()
            return
        self._switch_db(text)

    def _update_window_title(self) -> None:
        if self._is_all_databases():
            self.setWindowTitle(
                f"Barcode Inventory — {ALL_DATABASES_LABEL} (view only)")
            if hasattr(self, "audit_status_label"):
                self.audit_status_label.setText("")
            return
        title = f"Barcode Inventory — {self.label}"
        if self.live_mode:
            title += "  ·  LIVE MODE"
        if self.audit_lost_mode:
            title += " · Audit lost tags"
        elif self.audit_product_mode:
            title += " · Audit product catalog"
        elif self.inventory_audit_mode:
            title += " · Audit inventory"
        self.setWindowTitle(title)
        status = ""
        if self.audit_lost_mode:
            status = "AUDIT LOST TAGS"
        elif self.audit_product_mode:
            status = "AUDIT PRODUCT CATALOG"
        elif self.inventory_audit_mode:
            status = "AUDIT INVENTORY"
        if hasattr(self, "audit_status_label"):
            self.audit_status_label.setText(status)

    def _switch_db(self, label: str) -> bool:
        new_label = idb.display_label(idb.slugify(label))
        leaving_all = self._is_all_databases()
        if leaving_all:
            self._all_databases_mode = False
            self._all_rows = []
        if idb.slugify(new_label) == idb.slugify(self.label):
            if leaving_all:
                self._set_all_databases_controls(False)
                if hasattr(self, "header_db_label"):
                    self.header_db_label.setText(self.label)
                self._refresh_db_choices()
                self._update_window_title()
                if hasattr(self, "search_entry"):
                    self.search_entry.blockSignals(True)
                    self.search_entry.clear()
                    self.search_entry.blockSignals(False)
                self.refresh_list()
                self._update_queue_status()
                self._log(f"Returned to database '{self.label}' "
                          "(editing enabled).")
                try:
                    self.scan_entry.setFocus()
                except Exception:
                    pass
                return False
            if hasattr(self, "db_combo"):
                self._refresh_db_choices()
            return False
        popup = self._inventory_audit_popup
        if popup is not None:
            try:
                popup.close_for_new_scan()
            except Exception:
                pass
        old_label = self.label
        try:
            self.db.close()
        except Exception:
            pass
        self.db = self._open_label_db(new_label)
        self.label = new_label
        self.db_path = self.db.path
        self._set_ui_pref("database", self.label)
        self._remember_recent_database(self.label)
        self._refresh_db_choices()
        if hasattr(self, "header_db_label"):
            self.header_db_label.setText(self.label)
        self.search_entry.blockSignals(True)
        self.search_entry.clear()
        self.search_entry.blockSignals(False)
        if leaving_all:
            self._set_all_databases_controls(False)
        self.refresh_list()
        self._update_window_title()
        self._update_queue_status()
        self._log(f"Switched from '{old_label}' to '{self.label}': {self.db_path}")
        try:
            self._apply_workflow_permissions(switch=False, update_choices=False)
        except Exception:
            pass
        return True

    def create_database(self, label: str):
        if self._guard_all_databases("manage databases"):
            return False, "All databases is a read-only view — choose one database to manage databases."
        if not self._workflow_guard("manage databases", "canManageDatabases"):
            return False, "Your workflow account cannot manage databases."
        if self.live_mode:
            return False, ("Unavailable in Live Mode — database/category management "
                           "stays local; exit Live Mode or use the web app.")
        raw = (label or "").strip()
        if not raw:
            return False, "Enter a label first."
        new_label = idb.display_label(idb.slugify(raw))
        if idb.slugify(new_label) == idb.slugify(self.label):
            return True, new_label
        self._switch_db(new_label)
        return True, new_label

    def _new_database_ui(self) -> None:
        if self._guard_all_databases("manage databases"):
            return
        if not self._workflow_guard("manage databases", "canManageDatabases"):
            return
        if self.live_mode:
            self._log("Unavailable in Live Mode — database/category management stays "
                      "local; exit Live Mode or use the web app.")
            return
        from suiteqt.dialogs import PromptDialog

        def _require(value):
            if not value.strip():
                raise ValueError("Enter a label first.")
            return value.strip()

        dlg = PromptDialog(self, "New database", "New database label (e.g. an aisle):",
                           ok_text="Create & switch", validate=_require)
        if dlg.exec() and dlg.result:
            self.create_database(dlg.result)

    def _edit_databases_ui(self):
        if self._guard_all_databases("manage databases"):
            return None
        if not self._workflow_guard("manage databases", "canManageDatabases"):
            return None
        if self.live_mode:
            self._log("Unavailable in Live Mode — database/category management stays "
                      "local; exit Live Mode or use the web app.")
            return None
        dlg = EditDatabasesDialog(self, self)
        self._edit_dialog = dlg
        dlg.setModal(True)
        dlg.show()
        return dlg

    def database_stats(self, label: str) -> dict:
        if idb.slugify(label) == slugify(self.label):
            return self.db.stats()
        db = self.registry.open(label)
        try:
            return db.stats()
        finally:
            db.close()

    def delete_database(self, label: str):
        if self._guard_all_databases("manage databases"):
            return False, "All databases is a read-only view — choose one database to manage databases."
        if not self._workflow_guard("manage databases", "canManageDatabases"):
            return False, "Your workflow account cannot manage databases."
        if self.live_mode:
            return False, ("Unavailable in Live Mode — database/category management "
                           "stays local; exit Live Mode or use the web app.")
        db_slug = idb.slugify(label)
        if db_slug == self._current_slug():
            self._switch_db(idb.DEFAULT_DATABASE_LABEL)
        ok, message = self.registry.delete(label)
        if ok:
            self._cancel_pending_database(db_slug)
        self._refresh_db_choices()
        self._update_queue_status()
        self._log(message)
        return ok, message

    def rename_database(self, old_label: str, new_label: str):
        if self._guard_all_databases("manage databases"):
            return False, "All databases is a read-only view — choose one database to manage databases."
        if not self._workflow_guard("manage databases", "canManageDatabases"):
            return False, "Your workflow account cannot manage databases."
        if self.live_mode:
            return False, ("Unavailable in Live Mode — database/category management "
                           "stays local; exit Live Mode or use the web app.")
        old_slug = idb.slugify(old_label)
        new_slug = idb.slugify(new_label)
        was_current = old_slug == self._current_slug()
        if was_current:
            self.db.close()
        ok, message = self.registry.rename(old_label, new_label)
        if not ok:
            if was_current:
                self.db = self._open_label_db(old_label)
            self._log(message)
            return False, message
        self._rename_pending_database(old_slug, new_slug)
        if was_current:
            self.label = idb.display_label(new_slug)
            self.db = self._open_label_db(self.label)
            self.db_path = self.db.path
            if hasattr(self, "header_db_label"):
                self.header_db_label.setText(self.label)
            self._refresh_db_choices()
            self.search_entry.blockSignals(True)
            self.search_entry.clear()
            self.search_entry.blockSignals(False)
            self.refresh_list()
            self._update_window_title()
        else:
            self._refresh_db_choices()
        self._update_queue_status()
        self._log(message)
        return True, message

    def copy_database(self, label: str):
        if self._guard_all_databases("manage databases"):
            return False, "All databases is a read-only view — choose one database to manage databases."
        if not self._workflow_guard("manage databases", "canManageDatabases"):
            return False, "Your workflow account cannot manage databases."
        if self.live_mode:
            return False, ("Unavailable in Live Mode — database/category management "
                           "stays local; exit Live Mode or use the web app.")
        ok, message = self.registry.copy(label)
        self._refresh_db_choices()
        self._log(message)
        return ok, message

    def clear_database(self, label: str):
        if self._guard_all_databases("manage databases"):
            return False, 0
        if not self._workflow_guard("manage databases", "canManageDatabases"):
            return False, 0
        if self.live_mode:
            return False, 0
        if not self.registry.exists(label):
            return False, 0
        db_slug = idb.slugify(label)
        if db_slug == self._current_slug():
            removed = self.db.clear_all()
            self._cancel_pending_database(db_slug)
            self.refresh_list()
        else:
            db = self.registry.open(label)
            try:
                removed = db.clear_all()
            finally:
                db.close()
            self._cancel_pending_database(db_slug)
        self._refresh_db_choices()
        self._update_queue_status()
        self._log(f"Cleared entries in '{idb.display_label(idb.slugify(label))}' "
                  f"({removed} products removed).")
        return True, removed

    # ------------------------------------------------------------------
    # Multi-user workflow identity / per-aisle permissions
    # ------------------------------------------------------------------
    def _workflow_allowed_labels(self, labels):
        ident = getattr(self, "workflow_identity", None)
        if not ident:
            return list(labels)
        return [lbl for lbl in labels if wf_client.access_for_label(ident, lbl) != "none"]

    def _workflow_access_label(self, label=None) -> str:
        ident = getattr(self, "workflow_identity", None)
        if not ident:
            return "manage"
        return wf_client.access_for_label(ident, label or getattr(self, "label", ""))

    def _workflow_perm(self, key: str, default: bool = True) -> bool:
        ident = getattr(self, "workflow_identity", None)
        if not ident:
            return default
        perms = ident.get("permissions") or {}
        if key in perms:
            return bool(perms.get(key))
        role = str((ident.get("user") or {}).get("role") or "readonly")
        defaults = wf_client.default_permissions(role)
        if key in defaults:
            return bool(defaults[key])
        return default

    def _workflow_write_allowed(self, label=None) -> bool:
        return self._workflow_access_label(label) in ("write", "manage")

    def _workflow_write_ok(self, action: str = "", label=None) -> bool:
        access = self._workflow_access_label(label)
        if access in ("write", "manage"):
            return True
        who = (wf_client.display_name_from_identity(
            getattr(self, "workflow_identity", None)) or "Workflow user")
        where = label or getattr(self, "label", "")
        if access == "none":
            self._log(f"Workflow: {who} has no access to '{where}' — "
                      f"{action or 'this action'} blocked.")
        else:
            self._log(f"Workflow: {who} has read-only access to '{where}' — "
                      f"{action or 'this action'} blocked.")
        return False

    def _workflow_guard(self, action: str, perm_key: str | None = None,
                        default: bool = True) -> bool:
        if not self._workflow_write_ok(action):
            return False
        if perm_key and not self._workflow_perm(perm_key, default):
            self._log(f"Workflow: {action} blocked — your account does not have "
                      "permission for this action.")
            return False
        return True

    def _apply_workflow_permissions(self, switch: bool = True,
                                    update_choices: bool = True) -> None:
        if getattr(self, "_workflow_switching", False):
            return
        ident = getattr(self, "workflow_identity", None)
        labels = list(sorted(self.registry.list_labels(), key=str.casefold))
        allowed = self._workflow_allowed_labels(labels)
        if (switch and ident and allowed and self.label not in allowed
                and not self._is_all_databases()):
            self._workflow_switching = True
            try:
                self._switch_db(allowed[0])
            finally:
                self._workflow_switching = False
        if update_choices:
            self._refresh_db_choices()
        access = self._workflow_access_label(self.label)
        read_only = access in ("read", "none")
        write_ok = not read_only
        live = bool(getattr(self, "live_mode", False))
        all_view = self._is_all_databases()
        if hasattr(self, "scan_entry"):
            self.scan_entry.setEnabled(write_ok and not all_view)
            if hasattr(self, "add_btn"):
                self.add_btn.setEnabled(write_ok and not all_view)
        if hasattr(self, "manual_add_btn"):
            self.manual_add_btn.setEnabled(
                write_ok and self._workflow_perm("canCreateProducts", True) and not all_view)
        if hasattr(self, "new_db_btn"):
            self.new_db_btn.setEnabled(
                self._workflow_perm("canManageDatabases", True)
                and not live and not all_view)
        if hasattr(self, "edit_db_btn"):
            self.edit_db_btn.setEnabled(
                self._workflow_perm("canManageDatabases", True)
                and not live and not all_view)
        if hasattr(self, "add_cat_btn"):
            self.add_cat_btn.setEnabled(
                self._workflow_perm("canAddCategory", True)
                and not live and not all_view)
        if hasattr(self, "manage_cat_btn"):
            self.manage_cat_btn.setEnabled(
                self._workflow_perm("canAddCategory", True)
                and not live and not all_view)
        if hasattr(self, "sync_btn"):
            self.sync_btn.setEnabled(
                self._workflow_perm("canSyncWrite", True)
                and not live and not all_view)
        if hasattr(self, "live_btn"):
            self.live_btn.setEnabled(
                write_ok and self._workflow_perm("canWriteInventory", True)
                and not all_view)
        for btn_name in ("audit_lost_btn", "audit_product_btn"):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                btn.setEnabled(
                    self._workflow_perm("canAuditCatalog", True) and not all_view)
        if hasattr(self, "inventory_audit_btn"):
            self.inventory_audit_btn.setEnabled(
                write_ok and self._workflow_perm("canAuditInventory", True)
                and self._workflow_perm("canResetStock", True)
                and not all_view)
        if hasattr(self, "anomalies_btn"):
            self.anomalies_btn.setEnabled(not all_view)
        if hasattr(self, "undo_btn"):
            self.undo_btn.setEnabled(
                write_ok and self._workflow_perm("canWriteInventory", True)
                and not all_view)
        if hasattr(self, "dq_btn"):
            self.dq_btn.setEnabled(not all_view)
        if hasattr(self, "copos_populate_btn"):
            self.copos_populate_btn.setEnabled(
                write_ok and self._workflow_perm("canWriteInventory", True)
                and self._workflow_perm("canImportData", True)
                and not live and not all_view)
        if hasattr(self, "move_to_btn"):
            self.move_to_btn.setEnabled(
                write_ok and self._workflow_perm("canEditProductMetadata", True)
                and not all_view)
        if hasattr(self, "price_batches_btn"):
            self.price_batches_btn.setEnabled(not live and not all_view)
        if hasattr(self, "category_changes_btn"):
            self.category_changes_btn.setEnabled(not live and not all_view)
        self._update_action_buttons()
        if ident:
            user = ident.get("user") or {}
            name = (wf_client.display_name_from_identity(ident)
                    or wf_client.username_from_identity(ident) or "User")
            role = wf_client.ROLE_LABELS.get(
                str(user.get("role") or "readonly"), str(user.get("role") or ""))
            signed_in = bool(getattr(self.workflow_client, "signed_in", False))
            self.workflow_badge.setText(
                f"Workflow: {name} ({role})"
                + (" · offline identity" if not signed_in else "") + " · ")
        elif hasattr(self, "workflow_badge"):
            self.workflow_badge.setText("")

    def _open_workflow_ui(self):
        existing = self.workflow_window
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    existing.refresh_all()
                    return existing
            except Exception:
                pass
        self.workflow_window = workflow_ui.open_workflow_window(
            self, client=self.workflow_client,
            on_identity=self._on_workflow_identity, app_name="Barcode Inventory",
            on_open_price_batches=self._open_price_batches_ui,
            on_open_category_changes=self._open_category_changes_ui)
        return self.workflow_window

    def _on_workflow_identity(self, identity) -> None:
        self.workflow_identity = identity
        self._apply_workflow_permissions(switch=True)
        if self._is_all_databases():
            self._all_rows = self._collect_all_database_rows()
            self.refresh_list()
        else:
            self.refresh_list()
        self._update_queue_status()

    # ------------------------------------------------------------------
    # Sync Data dialog + background hooks
    # ------------------------------------------------------------------
    def _open_sync_data_ui(self):
        if self._guard_all_databases("sync data"):
            return None
        if not self._workflow_guard("sync data", "canSyncWrite"):
            return None
        if self.live_mode:
            self._log("Sync Data is unavailable in Live Mode — Live Mode already "
                      "mirrors the cloud database; exit Live Mode to use manual "
                      "Sync Data.")
            return None
        existing = self._sync_data_dialog
        if existing is not None:
            try:
                existing.raise_()
                existing.activateWindow()
                return existing
            except RuntimeError:
                self._sync_data_dialog = None
        self._sync_data_dialog = SyncDataDialog(self)
        self._sync_data_dialog.show()
        return self._sync_data_dialog

    def _cloud_sync_before_wipe(self) -> None:
        # Cancel every pending lookup first so an in-flight result cannot write
        # back into the freshly wiped database (Tk parity).
        for slug in list(self._pending_jobs):
            self._cancel_pending_database(slug)
        self._pending_jobs.clear()
        try:
            self.db.close()
        except Exception:
            pass

    def _cloud_pause_for_manual(self) -> None:
        agent = getattr(self, "cloud_agent", None)
        if agent is not None:
            agent.pause(wait=True)

    def _cloud_resume_after_manual(self) -> None:
        agent = getattr(self, "cloud_agent", None)
        if agent is not None:
            agent.resume(reload=True)

    # ------------------------------------------------------------------
    # Background cloud sync (local-mode auto-pull + outbox adapter)
    # ------------------------------------------------------------------
    def _init_cloud_agent(self, db_path, sync_background) -> None:
        """Create the background agent when cloud sync is configured.

        Auto-enabled only for the default ``data/databases`` registry (so
        tests, temp registries and ``--db`` single-file mode stay offline
        unless the caller opts in with ``sync_background=True``).
        """
        if db_path is not None and sync_background is None:
            return
        if sync_background is False:
            return
        try:
            is_default = (Path(self.registry.base_dir).resolve()
                          == self._default_databases_dir())
        except Exception:
            is_default = False
        if sync_background is None and not is_default:
            return
        cs = self.cloud_api
        try:
            cfg = cs.load_cloud_config(getattr(self, "cloud_config_path", None))
        except Exception:
            return
        if not getattr(cfg, "configured", False):
            return
        try:
            self.cloud_agent = ca_mod.CloudAgent(
                self.registry, cfg,
                pull_interval=self._cloud_interval,
                emit=self._cloud_events.put)
        except Exception:
            self.cloud_agent = None

    def _poll_cloud_events(self) -> None:
        if getattr(self, "_db_closed", False):
            return
        try:
            while True:
                ev = self._cloud_events.get_nowait()
                self._handle_cloud_event(ev)
        except queue.Empty:
            pass

    def _handle_cloud_event(self, ev) -> None:
        if not isinstance(ev, dict):
            return
        kind = ev.get("type")
        if kind == "log":
            self._log(str(ev.get("text") or ""))
            return
        if kind == "status":
            text = str(ev.get("text") or "")
            self.cloud_status_text = text
            if hasattr(self, "cloud_status_label"):
                self.cloud_status_label.setText(text)
                low = text.lower()
                if any(tok in low for tok in ("synced", "up to date", "connected")):
                    kind = "okPill"
                elif any(tok in low for tok in ("offline", "error", "failed", "conflict")):
                    kind = "badPill"
                elif any(tok in low for tok in ("syncing", "pending", "waiting")):
                    kind = "warnPill"
                else:
                    kind = "statPill"
                self.cloud_status_label.setObjectName(kind)
                st = self.cloud_status_label.style()
                if st is not None:
                    st.unpolish(self.cloud_status_label)
                    st.polish(self.cloud_status_label)
                self.cloud_status_label.update()
                if any(tok in low for tok in ("synced", "sync complete", "up to date")):
                    self._toast(text, "success")
            return
        if kind == "refresh":
            try:
                self._refresh_db_choices()
                self._refresh_category_choices()
                current = self._current_slug()
                slugs = ev.get("slugs") or []
                if ev.get("all") or not slugs or current in slugs:
                    self.refresh_list(prefer_code=self.selected_code())
                else:
                    self.update_stats()
            except Exception:
                pass

    def _stop_cloud_agent(self) -> None:
        try:
            self._cloud_poll_timer.stop()
        except Exception:
            pass
        agent = getattr(self, "cloud_agent", None)
        if agent is not None:
            try:
                agent.stop(timeout=1.5)
            except Exception:
                pass

    def _exit_cloud_merge(self) -> None:
        """Merge local additions into the cloud additively when closing."""
        if getattr(self, "live_mode", False):
            return
        try:
            try:
                is_default = (Path(self.registry.base_dir).resolve()
                              == self._default_databases_dir())
            except Exception:
                is_default = False
            if not is_default:
                return
            cs = self.cloud_api
            cfg = cs.load_cloud_config(getattr(self, "cloud_config_path", None))
            merge_fn = getattr(cs, "merge_catalogs", None)
            if not (getattr(cfg, "configured", False) and callable(merge_fn)):
                return

            def work():
                try:
                    merge_fn(self.registry, cfg)
                except Exception:
                    pass

            t = threading.Thread(target=work, daemon=True, name="exit-cloud-merge")
            t.start()
            t.join(timeout=4.0)
        except Exception:
            pass

    def _reopen_db_after_sync(self, preferred: str | None = None):
        """Close/reopen the active SQLite database after a cloud sync."""
        try:
            self.db.close()
        except Exception:
            pass
        desired = preferred or self.label
        labels = list(sorted(self.registry.list_labels(), key=str.casefold))
        label = None
        if desired in labels:
            label = desired
        else:
            for lbl in labels:
                if idb.slugify(lbl) == idb.slugify(desired):
                    label = lbl
                    break
        if label is None:
            label = "Default" if "Default" in labels else (labels[0] if labels else "Default")
        self.label = label
        self.db = self._open_label_db(label)
        self.db_path = self.db.path
        if hasattr(self, "header_db_label"):
            self.header_db_label.setText(self.label)
        self._refresh_db_choices()
        self._update_window_title()
        if hasattr(self, "search_entry"):
            self.search_entry.blockSignals(True)
            self.search_entry.clear()
            self.search_entry.blockSignals(False)
        self.refresh_list()
        self._update_queue_status()
        try:
            self.scan_entry.setFocus()
        except Exception:
            pass
        return self.label

    # ------------------------------------------------------------------
    # All databases (read-only combined view)
    # ------------------------------------------------------------------
    def _is_all_databases(self) -> bool:
        return bool(getattr(self, "_all_databases_mode", False))

    def _guard_all_databases(self, action: str = "edit products") -> bool:
        if not self._is_all_databases():
            return False
        self._log(f"All databases is a read-only view — choose one database "
                  f"to {action}.")
        return True

    @staticmethod
    def _all_row_matches(row: dict, query: str) -> bool:
        q = str(query or "").strip().lower()
        if not q:
            return True
        return any(q in str(row.get(field) or "").lower() for field in (
            "upc", "title", "brand", "category", "gpc_category",
            "_db_label", "_db_slug",
        ))

    def _collect_all_database_rows(self) -> list[dict]:
        """Load every workflow-allowed database's products into one list."""
        rows: list[dict] = []
        labels = self._workflow_allowed_labels(sorted(self.registry.list_labels(), key=str.casefold))
        if (self.label not in labels
                and self._workflow_access_label(self.label) != "none"):
            labels = [self.label, *labels]
        cur_slug = self._current_slug()
        for label in labels:
            close_after = False
            try:
                if (idb.slugify(label) == cur_slug and not self.live_mode
                        and getattr(self, "db", None) is not None):
                    db = self.db
                else:
                    if not self.registry.exists(label):
                        continue
                    db = self.registry.open(label)
                    close_after = True
                try:
                    products = db.all_products()
                finally:
                    if close_after:
                        db.close()
            except Exception:
                continue
            slug = idb.slugify(label)
            for raw in products:
                row = dict(raw)
                row["_db_label"] = label
                row["_db_slug"] = slug
                row["_row_key"] = f"{slug}::{row.get('upc', '')}"
                rows.append(row)
        return rows

    def _refresh_all_databases_list(self, prefer_code: str | None = None) -> list[dict]:
        query = self.search_entry.text() if hasattr(self, "search_entry") else ""
        rows = [r for r in self._all_rows if self._all_row_matches(r, query)]
        self._set_not_found_count(sum(
            1 for r in rows if needs_lookup_highlight(r)))
        self._set_negative_count(rows)
        rows = [r for r in rows if self._passes_quick_filters(r)]
        if self._sort_col:
            rows = sort_rows(rows, self._sort_col, self._sort_desc)
        decorated = []
        for idx, r in enumerate(rows):
            decorated.append(decorate_row(
                r, idx, audit_mode=False, scanned=frozenset(),
                new_set=frozenset(), db_label=r.get("_db_label") or ""))
        self._rows = decorated
        self.model.row_key = "_row_key"
        self.model.set_rows(decorated)
        self._update_match_label(decorated, query)
        if prefer_code:
            self._select_codes([prefer_code], prefer=prefer_code)
        self.update_stats()
        self._update_action_buttons()
        return decorated

    def show_all_databases(self) -> None:
        if self.live_mode:
            self._log("Exit Live Mode to view all databases — Live Mode edits "
                      "one database at a time.")
            self._refresh_db_choices()
            return
        self._all_databases_mode = True
        self._all_rows = self._collect_all_database_rows()
        if hasattr(self, "db_combo"):
            self.db_combo.blockSignals(True)
            idx = self.db_combo.findText(ALL_DATABASES_LABEL)
            if idx < 0:
                self.db_combo.insertItem(0, ALL_DATABASES_LABEL)
                idx = 0
            self.db_combo.setCurrentIndex(idx)
            self.db_combo.blockSignals(False)
        if hasattr(self, "header_db_label"):
            self.header_db_label.setText(ALL_DATABASES_LABEL)
        self._update_window_title()
        self._set_all_databases_controls(True)
        if hasattr(self, "search_entry"):
            self.search_entry.blockSignals(True)
            self.search_entry.clear()
            self.search_entry.blockSignals(False)
        self.refresh_list()
        self._update_queue_status()
        self._log("Showing all databases (view only) — select a specific "
                  "database to scan or edit.")

    def _show_all_databases(self) -> None:
        self.show_all_databases()

    def _set_all_databases_controls(self, active: bool) -> None:
        if active:
            for name in ("new_db_btn", "edit_db_btn", "sync_btn", "live_btn",
                         "audit_lost_btn", "audit_product_btn",
                         "inventory_audit_btn", "anomalies_btn",
                         "undo_btn", "dq_btn", "copos_populate_btn",
                         "move_to_btn", "add_cat_btn", "manage_cat_btn",
                         "price_batches_btn", "category_changes_btn",
                         "manual_add_btn", "details_btn"):
                widget = getattr(self, name, None)
                if widget is not None:
                    widget.setEnabled(False)
            for btn in getattr(self, "action_buttons", []):
                btn.setEnabled(False)
            for name in ("scan_entry", "add_btn", "table_cat_combo"):
                widget = getattr(self, name, None)
                if widget is not None:
                    widget.setEnabled(False)
        else:
            self._apply_workflow_permissions(switch=False, update_choices=False)
            self._on_selection_changed()

    # ------------------------------------------------------------------
    # Per-database FIFO lookup queue (persisted pending markers)
    # ------------------------------------------------------------------
    def _enqueue_lookup_job(self, db_slug: str, code: str) -> bool:
        jobs = self._pending_jobs.get(db_slug)
        if jobs is None:
            jobs = {}
            self._pending_jobs[db_slug] = jobs
        if code in jobs:
            return False
        job = {
            "db": db_slug, "code": code, "cancelled": False,
            "base_dir": str(self.registry.base_dir),
            "label": (self.label if db_slug == self._current_slug()
                      else idb.display_label(db_slug)),
        }
        jobs[code] = job
        self._lookup_queue.put(job)
        return True

    def _remove_pending_job(self, db_slug: str, code: str, job=None) -> None:
        jobs = self._pending_jobs.get(db_slug)
        if not jobs:
            return
        current = jobs.get(code)
        if current is None:
            return
        if job is not None and current is not job:
            return
        jobs.pop(code, None)
        if not jobs:
            self._pending_jobs.pop(db_slug, None)

    def _cancel_pending_code(self, db_slug: str, code: str) -> None:
        jobs = self._pending_jobs.get(db_slug)
        if not jobs:
            return
        job = jobs.pop(code, None)
        if isinstance(job, dict):
            job["cancelled"] = True
        if not jobs:
            self._pending_jobs.pop(db_slug, None)

    def _cancel_pending_database(self, db_slug: str) -> None:
        jobs = self._pending_jobs.pop(db_slug, None) or {}
        for job in jobs.values():
            if isinstance(job, dict):
                job["cancelled"] = True

    def _rename_pending_database(self, old_slug: str, new_slug: str) -> None:
        if old_slug == new_slug:
            return
        old_jobs = self._pending_jobs.pop(old_slug, None)
        if not old_jobs:
            return
        new_jobs = self._pending_jobs.setdefault(new_slug, {})
        for code, job in old_jobs.items():
            if isinstance(job, dict):
                job["db"] = new_slug
            if code not in new_jobs:
                new_jobs[code] = job

    def _database_label_for_slug(self, db_slug: str) -> str:
        if db_slug == self._current_slug():
            return self.label
        label = idb.display_label(db_slug)
        if self.registry.exists(label):
            return label
        return ""

    def _resume_pending_lookups(self) -> None:
        """Reload unfinished per-database lookup queues from the DB files."""
        resumed = 0
        labels = list(sorted(self.registry.list_labels(), key=str.casefold))
        cur_slug = self._current_slug()
        if cur_slug not in {idb.slugify(lbl) for lbl in labels}:
            labels.append(self.label)
        for label in labels:
            db_slug = idb.slugify(label)
            close_after = False
            if idb.slugify(label) == cur_slug:
                db = self.db
            else:
                if not self.registry.exists(label):
                    continue
                db = self.registry.open(label)
                close_after = True
            try:
                for code in db.pending_lookups():
                    if db.get(code) is None:
                        db.dequeue_lookup(code)
                        continue
                    if self._enqueue_lookup_job(db_slug, code):
                        resumed += 1
            finally:
                if close_after:
                    db.close()
        if resumed:
            self._log(f"Resumed {resumed} pending product lookup"
                      f"{'s' if resumed != 1 else ''} from saved queues.")
        self._update_queue_status()

    def _run_lookup_chain(self, code: str):
        info, hits, had_error, err = self._call_lookup_provider(code)
        return info, hits, had_error, err

    def _queue_worker(self) -> None:
        """Single worker thread: look up queued scans in FIFO order."""
        while True:
            job = self._lookup_queue.get()
            if job is None:
                return
            if isinstance(job, dict) and job.get("cancelled"):
                continue
            code = job["code"] if isinstance(job, dict) else str(job)
            info, hits, had_error, err = self._run_lookup_chain(code)
            attempts = 1
            while (info.get("lookup_status") != "found" and had_error
                   and attempts < 3):
                if isinstance(job, dict) and job.get("cancelled"):
                    break
                attempts += 1
                try:
                    self._lookup_sleep(self.lookup_retry_delay * attempts)
                except Exception:
                    pass
                info, hits, had_error, err = self._run_lookup_chain(code)
            if isinstance(job, dict) and job.get("cancelled"):
                continue
            note = ""
            if info.get("lookup_status") != "found":
                if had_error:
                    note = err or "network trouble during lookup"
                elif self.lookup_provider is offline_lookup_provider:
                    note = "offline lookup stub"
            self._lookup_results.put((job, info, hits, note))

    def _apply_lookup_result(self, job: dict, info: dict, hits: list[str]):
        """Write one result to job['db'] even if switched away/non-current."""
        db_slug = job.get("db") or ""
        code = job.get("code") or ""
        base_dir = Path(str(job.get("base_dir") or self.registry.base_dir))
        same_registry = base_dir.resolve() == Path(self.registry.base_dir).resolve()
        is_current = (same_registry and (not self.live_mode)
                      and db_slug == self._current_slug())
        if is_current:
            db = self.db
            label = self.label
            close_after = False
        else:
            label = job.get("label") or idb.display_label(db_slug)
            reg = (self.registry if same_registry
                   else idb.DatabaseRegistry(base_dir=base_dir))
            if not reg.exists(label):
                match = next((lbl for lbl in sorted(reg.list_labels(), key=str.casefold)
                              if idb.slugify(lbl) == db_slug), None)
                if not match:
                    return None, ""
                label = match
            db = reg.open(label)
            close_after = True
        try:
            row = db.get(code)
            if row is None:
                db.dequeue_lookup(code)
                return None, label
            if info.get("lookup_status") == "found":
                rec = db.record_scan(code, info, hits, 0, history=False)
            else:
                rec = row
            db.dequeue_lookup(code)
            try:
                db.mark_lookup_attempted(code)
            except Exception:
                pass
            agent = getattr(self, "cloud_agent", None)
            if (not self.live_mode and same_registry and agent is not None):
                fn = getattr(agent, "enqueue_lookup", None)
                if callable(fn):
                    try:
                        fn(db_slug, code,
                           info if info.get("lookup_status") == "found" else {},
                           hits or [],
                           status=("found" if info.get("lookup_status") == "found"
                                   else "not_found"))
                    except Exception:
                        pass
            return rec, label
        finally:
            if close_after:
                db.close()

    def _poll_results(self) -> None:
        if getattr(self, "_db_closed", False):
            return
        try:
            while True:
                job, info, hits, note = self._lookup_results.get_nowait()
                if isinstance(job, dict) and job.get("cancelled"):
                    continue
                code = job.get("code") if isinstance(job, dict) else str(job)
                db_slug = job.get("db", "") if isinstance(job, dict) else ""
                self._remove_pending_job(db_slug, code, job=job)
                rec, label = self._apply_lookup_result(job, info, hits)
                if rec is None:
                    if label:
                        self._log(f"[{label}] {code}: lookup finished but the "
                                  "product is no longer in the database — skipped")
                    self._update_queue_status()
                    continue
                is_current = db_slug == self._current_slug()
                prefix = "" if is_current else f"[{label}] "
                if info.get("lookup_status") == "found":
                    bits = [rec.get("title") or "(no title)"]
                    if rec.get("brand"):
                        bits.append(f"brand: {rec['brand']}")
                    if rec.get("size"):
                        bits.append(f"size: {rec['size']}")
                    if rec.get("category"):
                        bits.append(f"category: {rec['category']}")
                    if hits:
                        bits.append(f"via {hits[0]}")
                    self._log(f"{prefix}{code}  " + " · ".join(bits)
                              + f"  [qty {rec.get('quantity_on_hand', 0)}]")
                else:
                    extra = f" ({note})" if note else ""
                    self._log(
                        f"{prefix}{code}: no online match{extra} — saved as "
                        f"unknown [qty {rec.get('quantity_on_hand', 0)}] "
                        f"(re-scan later to retry) · "
                        f"GS1: {idb.gs1_verified_url(code)}")
                if is_current:
                    self.refresh_list(prefer_code=code)
                self._update_queue_status()
        except queue.Empty:
            pass

    def _poll_lookup_results(self) -> None:
        self._poll_results()

    def _process_lookup_queue_until_idle(self, timeout: float = 5.0) -> bool:
        """Test/deterministic helper: apply lookup results until queue idle."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            self._poll_results()
            if not self._pending_jobs and self._lookup_results.empty():
                return True
            if time.monotonic() >= deadline:
                self._poll_results()
                return (not self._pending_jobs
                        and self._lookup_results.empty())
            try:
                QApplication.processEvents()
            except Exception:
                pass
            time.sleep(0.005)

    def _update_queue_status(self) -> None:
        """Show the lookup queue state per database in the header."""
        if not hasattr(self, "queue_status_label"):
            return
        active = False
        if self._is_all_databases():
            text = "All databases — view only"
            self.queue_status_label.setToolTip("")
        elif self.live_mode:
            if self._live_pending:
                text = (f"Live Mode: {self._live_pending} live scan(s) queued — "
                        "saving to cloud…")
                active = True
            else:
                text = "Live Mode: cloud database · refresh every 30s"
            self.queue_status_label.setToolTip("")
        else:
            entries = []
            current = self._current_slug()
            for db_slug, jobs in list(self._pending_jobs.items()):
                if not jobs:
                    continue
                label = (self.label if db_slug == current
                         else idb.display_label(db_slug))
                entries.append((db_slug, label, len(jobs)))
            if not entries:
                text = ""
                self.queue_status_label.setToolTip("")
            else:
                entries.sort(key=lambda item: (item[0] != current, item[1].lower()))
                total = sum(item[2] for item in entries)
                if len(entries) == 1:
                    text = f"Lookup queue: {entries[0][1]} — {total} pending"
                else:
                    detail = " · ".join(f"{label} {count}"
                                        for _slug, label, count in entries)
                    text = f"Lookup queue: {total} pending ({detail})"
                active = True
                self.queue_status_label.setToolTip(
                    "\n".join(f"{label}: {count} pending lookup"
                              f"{'s' if count != 1 else ''}"
                              for _slug, label, count in entries))
        self.queue_status_label.setText(text)
        style = (
            f"background: {PAL['accent']}; color: {PAL['checked_fg']}; "
            "font-weight: 500; padding: 1px 7px; border-radius: 9px;"
            if active else ""
        )
        if self.queue_status_label.styleSheet() != style:
            self.queue_status_label.setStyleSheet(style)

    # ------------------------------------------------------------------
    # Live Mode (desktop as a client of the shared cloud database)
    # ------------------------------------------------------------------
    def _live_op_id(self, prefix: str = "desk") -> str:
        return f"{prefix}_{time.time_ns()}_{int(time.monotonic() * 1000) % 100000}"

    def _schedule_live_refresh(self, delay_ms: int | None = None) -> None:
        if not self.live_mode:
            return
        if delay_ms is None:
            delay_ms = self._auto_refresh_ms()
        if self._live_refresh_timer.isActive():
            self._live_refresh_timer.stop()
        self._live_refresh_timer.start(max(500, int(delay_ms)))

    def _start_live_refresh(self):
        if not self.live_mode or self._live_refreshing:
            return None
        modal_open = (
            QApplication.activeModalWidget() is not None
            or self._inventory_audit_popup is not None
            or self._sync_data_dialog is not None
            or self._live_resolving
        )
        if modal_open:
            self._schedule_live_refresh(5000)
            return None
        self._live_refreshing = True
        cs = self.cloud_api
        try:
            res = cs.live_refresh_mirror(self._live_registry, self._live_cfg)
            err = None
        except Exception as exc:
            res = None
            err = str(exc)
        self._live_refreshing = False
        if not self.live_mode:
            return res
        if err:
            self._log(f"Live refresh failed: {err}")
            self._schedule_live_refresh(15000)
            return None
        self._refresh_db_choices()
        labels = list(sorted(self.registry.list_labels(), key=str.casefold))
        if self.label not in labels:
            old_slug = idb.slugify(self.label)
            pick = next((l for l in labels if idb.slugify(l) == old_slug), None) or (
                "Default" if "Default" in labels
                else (labels[0] if labels else "Default"))
            self._reopen_db_after_sync(preferred=pick)
        else:
            self.category_reg = idb.CategoryRegistry(base_dir=self.registry.base_dir)
            self._refresh_category_choices()
            self.refresh_list()
        self._update_queue_status()
        changed = int((res or {}).get("changed") or 0) if isinstance(res, dict) else 0
        if changed:
            databases = (res or {}).get("databases", 0)
            self._log(f"Live refresh: {changed} cloud row(s) synced "
                      f"({databases} databases)")
            self._toast(f"Synced {changed} cloud row(s)", "success")
        self._schedule_live_refresh()
        return res

    def _style_live_button(self) -> None:
        if not hasattr(self, "live_btn"):
            return
        live_text = "Live Mode: ON" if self.live_mode else "Live Mode"
        try:
            self.live_btn.setText(live_text)
            if self.live_btn.isCheckable():
                self.live_btn.setChecked(bool(self.live_mode))
        except Exception:
            pass
        if hasattr(self.live_btn, "setStyleSheet"):
            if self.live_mode:
                self.live_btn.setStyleSheet(
                    f"background: {PAL['green']}; color: white; font-weight: 500;")
            else:
                self.live_btn.setStyleSheet(
                    f"color: {PAL['green']}; font-weight: 500;")

    def _live_show_conflict(self, data: dict) -> str:
        dlg = LiveConflictDialog(self, data)
        dlg.exec()
        return dlg.choice

    def _mirror_import(self, db_slug: str, rec: dict) -> None:
        if not rec or not rec.get("upc"):
            return
        row = dict(rec)
        try:
            if self.live_mode and idb.slugify(self.label) == str(db_slug):
                try:
                    self.db.import_product(row, overwrite=True)
                except Exception:
                    pass
            else:
                base = (Path(self._live_registry.base_dir)
                        if self._live_registry is not None
                        else Path(self.registry.base_dir))
                path = base / f"{db_slug}.db"
                db = idb.InventoryDB(str(path))
                try:
                    db.import_product(row, overwrite=True)
                finally:
                    db.close()
        except Exception:
            pass

    def _live_update_fields(self, code: str, fields: dict, base_fields=None):
        cs = self.cloud_api
        cfg = self._live_cfg
        slug = self._current_slug()
        row = self.db.get(code) or {}
        payload_fields = dict(fields)
        baseline = dict(base_fields) if isinstance(base_fields, dict) else {
            key: row.get(key) for key in payload_fields}
        base_rev = int(row.get("rev") or 0)
        path = (f"/api/inventory/products/{urllib.parse.quote(str(code), safe='')}"
                f"?db={urllib.parse.quote(slug, safe='')}")
        force = False
        conflict_cls = getattr(cs, "CloudConflictError", None)
        sync_cls = getattr(cs, "CloudSyncError", None)

        def _is_conflict(exc) -> bool:
            return conflict_cls is not None and isinstance(exc, conflict_cls)

        def _is_sync_error(exc) -> bool:
            if conflict_cls is not None and isinstance(exc, conflict_cls):
                return True
            return sync_cls is not None and isinstance(exc, sync_cls)

        for _attempt in range(3):
            payload = dict(payload_fields)
            payload["op_id"] = self._live_op_id("edit")
            payload["base_rev"] = base_rev
            if not force:
                payload["base_fields"] = {
                    key: baseline.get(key) for key in payload_fields
                    if key in baseline}
            if force:
                payload["force"] = True
            try:
                data = cs.live_request(cfg, "PATCH", path, payload, timeout=20)
            except Exception as exc:
                if _is_conflict(exc):
                    data = getattr(exc, "data", None) or {}
                    self._live_resolving = True
                    choice = self._live_show_conflict(data)
                    self._live_resolving = False
                    conflicts = (data.get("conflicts")
                                 if isinstance(data.get("conflicts"), list) else [])
                    first = (conflicts[0] if conflicts
                             and isinstance(conflicts[0], dict) else {})
                    c = data.get("conflict") or {}
                    who = (first.get("updated_by") or c.get("updated_by")
                           or "another device")
                    labels_txt = ", ".join(
                        str(item.get("label")
                            or str(item.get("field") or "").replace("_", " "))
                        for item in conflicts if isinstance(item, dict)
                    ) or "this item"
                    if choice == "force":
                        base_rev = int(c.get("current_rev") or 0)
                        force = True
                        continue
                    if conflicts:
                        conflict_fields = {
                            str(item.get("field")) for item in conflicts
                            if isinstance(item, dict) and item.get("field")
                        }
                        safe = {key: value for key, value in payload_fields.items()
                                if key not in conflict_fields}
                        cloud_prod = data.get("product") or {}
                        if safe:
                            safe_payload = dict(safe)
                            safe_payload["op_id"] = self._live_op_id("edit")
                            safe_payload["base_rev"] = int(c.get("current_rev") or 0)
                            prod = cloud_prod
                            try:
                                retry = cs.live_request(
                                    cfg, "PATCH", path, safe_payload, timeout=20)
                                prod = retry.get("product") or prod
                            except Exception as exc2:
                                if not _is_sync_error(exc2):
                                    raise
                                self._log(
                                    f"Live Mode: {code} — kept existing {labels_txt} "
                                    f"(changed by {who}); other fields not saved: {exc2}")
                                if prod:
                                    self._mirror_import(slug, prod)
                                return self.db.get(code) or prod
                            if prod:
                                self._mirror_import(slug, prod)
                            self._log(
                                f"Live Mode: {code} — kept existing {labels_txt} "
                                f"(changed by {who}); saved other fields")
                            return self.db.get(code) or prod
                        if cloud_prod:
                            self._mirror_import(slug, cloud_prod)
                        self._log(
                            f"Live Mode: kept existing {labels_txt} for {code} "
                            f"(changed by {who})")
                        return self.db.get(code) or cloud_prod
                    prod = data.get("product") or {}
                    if prod:
                        self._mirror_import(slug, prod)
                    self._log(
                        f"Live Mode: kept existing data for {code} (changed by {who})")
                    return self.db.get(code) or prod
                if _is_sync_error(exc):
                    self._log(f"Live Mode edit failed for {code}: {exc}")
                    return row
                raise
            prod = data.get("product") or {}
            if prod:
                self._mirror_import(slug, prod)
            notices = (data.get("notices")
                       if isinstance(data.get("notices"), list) else [])
            extra = ""
            if notices:
                extra = " · also changed elsewhere: " + ", ".join(
                    f"{n.get('label') or n.get('field')}"
                    + (f" by {n.get('updated_by')}" if n.get("updated_by") else "")
                    for n in notices if isinstance(n, dict))
            self._log(
                f"{code}: live edit saved"
                + (f" (by {prod.get('updated_by')})" if prod.get("updated_by") else "")
                + (" [forced]" if force else "") + extra)
            return prod
        return row

    def _live_set_quantity(self, code: str, quantity: int):
        return self._live_update_fields(code, {"quantity_on_hand": int(quantity)})

    def _live_delete_product(self, code: str):
        cs = self.cloud_api
        cfg = self._live_cfg
        slug = self._current_slug()
        row = self.db.get(code) or {}
        base_rev = int(row.get("rev") or 0)
        path = (f"/api/inventory/products/{urllib.parse.quote(str(code), safe='')}"
                f"?db={urllib.parse.quote(slug, safe='')}")
        conflict_cls = getattr(cs, "CloudConflictError", None)
        sync_cls = getattr(cs, "CloudSyncError", None)

        def _is_conflict(exc) -> bool:
            return conflict_cls is not None and isinstance(exc, conflict_cls)

        def _is_sync_error(exc) -> bool:
            if conflict_cls is not None and isinstance(exc, conflict_cls):
                return True
            return sync_cls is not None and isinstance(exc, sync_cls)

        for attempt in range(2):
            payload = {"db": slug, "op_id": self._live_op_id("del"),
                       "base_rev": base_rev}
            if attempt == 1:
                payload["force"] = True
            try:
                cs.live_request(cfg, "DELETE", path, payload, timeout=20)
            except Exception as exc:
                if _is_conflict(exc):
                    data = getattr(exc, "data", None) or {}
                    self._live_resolving = True
                    choice = self._live_show_conflict(data)
                    self._live_resolving = False
                    if choice == "force":
                        base_rev = int((data.get("conflict") or {})
                                       .get("current_rev") or 0)
                        continue
                    prod = data.get("product") or {}
                    if prod:
                        self._mirror_import(slug, prod)
                    self._log(f"Live Mode: delete cancelled for {code} — kept existing data")
                    return False
                if _is_sync_error(exc):
                    self._log(f"Live Mode delete failed for {code}: {exc}")
                    return False
                raise
            try:
                idb.InventoryDB.delete(self.db, code)
            except Exception:
                pass
            self._log(f"{code}: deleted live (cloud)"
                      + (" [forced]" if attempt == 1 else ""))
            return True
        return False

    def _live_relookup(self, code: str):
        cs = self.cloud_api
        slug = self._current_slug()
        sync_cls = getattr(cs, "CloudSyncError", None)
        conflict_cls = getattr(cs, "CloudConflictError", None)
        try:
            data = cs.live_request(self._live_cfg, "POST", "/api/inventory/relookup",
                                   {"db": slug, "upc": code,
                                    "op_id": self._live_op_id("relookup")},
                                   timeout=30)
        except Exception as exc:
            if ((sync_cls is not None and isinstance(exc, sync_cls))
                    or (conflict_cls is not None and isinstance(exc, conflict_cls))):
                self._log(f"{code}: live re-lookup failed: {exc}")
                return None
            raise
        prod = (data or {}).get("product") or {}
        if prod:
            self._mirror_import(slug, prod)
        self.refresh_list(prefer_code=code)
        check = (data or {}).get("lookup") or {}
        if check.get("found"):
            self._log(f"{code}: live re-lookup found via "
                      f"{check.get('source') or 'online'}")
        else:
            self._log(f"{code}: live re-lookup found no new match")
        return data

    def _queue_live_relookup(self, code: str) -> bool:
        if code in self._live_relookup_codes:
            return False
        self._live_relookup_codes.add(code)
        try:
            self._live_relookup(code)
        finally:
            self._live_relookup_codes.discard(code)
        return True

    def _live_process_scan(self, code: str):
        existing = self.db.get(code)
        if self.inventory_audit_mode:
            if existing is None:
                self._log(f"{code}: not in {self.label} — audit inventory "
                          f"skipped (add it with Audit product catalog mode first)")
                return None
            self._open_inventory_audit_popup(code, existing)
            return None
        if self.audit_lost_mode:
            if existing is not None:
                self._mark_audit_scan(code, False)
                self._log(f"{code}: already in {self.label} — audit lost tags "
                          f"marked as seen (qty unchanged: {existing['quantity_on_hand']})")
                self.refresh_list(prefer_code=code)
            else:
                self._log(f"{code}: not in {self.label} — audit lost tags "
                          f"skipped (known catalog only; use Audit product "
                          f"catalog to add new items)")
            return None
        if self.audit_product_mode and existing is not None:
            self._log(f"{code}: already in {self.label} — audit product "
                      f"catalog ignored (qty unchanged: {existing['quantity_on_hand']})")
            return None
        item = {
            "code": code, "db": self._current_slug(),
            "audit": bool(self.audit_product_mode),
            "audit_mode": "product" if self.audit_product_mode else "",
            "base_rev": int(existing.get("rev") or 0) if existing else 0,
            "new_upc": existing is None and not self.audit_product_mode,
            "op_id": self._live_op_id("scan"), "label": self.label,
        }
        return self._live_scan_request(item)

    def _live_scan_request(self, item: dict):
        cs = self.cloud_api
        cfg = self._live_cfg
        payload = {
            "db": item["db"], "upc": item["code"], "quantity_delta": 1,
            "audit": bool(item.get("audit")), "op_id": item["op_id"],
        }
        if item.get("new_upc") or item.get("force"):
            payload["base_rev"] = int(item.get("base_rev") or 0)
        if item.get("force"):
            payload["force"] = True
        conflict_cls = getattr(cs, "CloudConflictError", None)
        sync_cls = getattr(cs, "CloudSyncError", None)

        def _is_conflict(exc) -> bool:
            return conflict_cls is not None and isinstance(exc, conflict_cls)

        def _is_sync_error(exc) -> bool:
            if conflict_cls is not None and isinstance(exc, conflict_cls):
                return True
            return sync_cls is not None and isinstance(exc, sync_cls)

        try:
            data = cs.live_request(cfg, "POST", "/api/inventory/scan",
                                   payload, timeout=20)
        except Exception as exc:
            if _is_conflict(exc):
                data = getattr(exc, "data", None) or {}
                conflict = data.get("conflict") or {}
                self._live_resolving = True
                choice = self._live_show_conflict(data)
                self._live_resolving = False
                if choice == "force":
                    retry = dict(item)
                    retry["base_rev"] = int(conflict.get("current_rev") or 0)
                    retry["force"] = True
                    retry["op_id"] = self._live_op_id("scan")
                    self._log(f"{item['code']}: conflict — forcing live add/edit "
                              f"(rev {conflict.get('current_rev')})")
                    return self._live_scan_request(retry)
                prod = data.get("product") or {}
                if prod:
                    self._mirror_import(item["db"], prod)
                who = conflict.get("updated_by") or "another device"
                self._log(f"{item['code']}: conflict — kept existing/conflicting data "
                          f"from {who}; scan not applied")
                if idb.slugify(self.label) == item["db"]:
                    self.refresh_list(prefer_code=item["code"])
                return None
            if _is_sync_error(exc):
                self._log(f"Live Mode scan failed for {item['code']}: {exc} — not saved!")
                return None
            raise

        is_current = idb.slugify(self.label) == item["db"]
        product = data.get("product") or {}
        audit_info = data.get("audit") or {}
        audit_ignored = bool(audit_info.get("ignored"))
        is_new_audit = bool(item.get("audit") and audit_info.get("added")
                            and not audit_info.get("forced"))
        if is_new_audit:
            self._mark_audit_scan(item["code"], True, item["db"])
        if audit_ignored:
            if product:
                self._mirror_import(item["db"], product)
            self._log(f"{item['code']}: live audit product catalog — already in "
                      f"{item.get('label', item['db'])} (ignored, qty unchanged)")
            if is_current:
                self.refresh_list(prefer_code=item["code"])
        else:
            if product:
                self._mirror_import(item["db"], product)
                self._mirror_spoilage_after_stock_change(item["code"])
            msg = (f"{item['code']}  {product.get('title') or '(no title)'}  "
                   f"[live qty {product.get('quantity_on_hand')}]")
            if data.get("audit") and data["audit"].get("added"):
                msg = "Live audit product catalog: new UPC added — " + msg
            if data.get("audit") and data["audit"].get("forced"):
                msg += " (forced)"
            if (data.get("lookup") or {}).get("queued"):
                msg += " · lookup queued"
                self._schedule_live_refresh(3500)
            self._log(msg)
            if is_current:
                self.refresh_list(prefer_code=item["code"])
        self._update_queue_status()
        return data

    def _toggle_live_mode(self) -> bool:
        if self._guard_all_databases("use Live Mode"):
            return False
        if not self._workflow_guard("use Live Mode", "canWriteInventory"):
            return False
        if not self.live_mode:
            cs = self.cloud_api
            cfg = cs.load_cloud_config(self.cloud_config_path)
            if not getattr(cfg, "configured", False):
                self._log("Live Mode needs cloud settings — open Sync Data, enter "
                          "the URL + token, then try again.")
                return False
            try:
                export = cs.export_cloud_inventory(cfg)
            except Exception as exc:
                self._log(f"Live Mode could not reach the cloud database: {exc}")
                return False
            live_reg = idb.DatabaseRegistry(base_dir=self.registry.base_dir / "live-mirror")
            try:
                cs.live_refresh_mirror(live_reg, cfg, export)
            except Exception as exc:
                self._log(f"Live Mode mirror setup failed: {exc}")
                return False
            old_slug = self._current_slug()
            self._local_registry = self.registry
            self._live_registry = live_reg
            self._live_cfg = cfg
            self.live_mode = True
            agent = getattr(self, "cloud_agent", None)
            if agent is not None:
                try:
                    agent.pause()
                except Exception:
                    pass
            try:
                self.db.close()
            except Exception:
                pass
            self.registry = live_reg
            self.category_reg = idb.CategoryRegistry(base_dir=live_reg.base_dir)
            labels = list(sorted(live_reg.list_labels(), key=str.casefold))
            pick = next((l for l in labels if idb.slugify(l) == old_slug), None) or (
                "Default" if "Default" in labels
                else (labels[0] if labels else "Default"))
            self.label = pick
            self.db = self._open_label_db(pick)
            self.db_path = self.db.path
            if hasattr(self, "header_db_label"):
                self.header_db_label.setText(self.label)
            self._refresh_db_choices()
            self._refresh_category_choices()
            self._update_window_title()
            self.refresh_list()
            self._apply_workflow_permissions(switch=False, update_choices=False)
            self._style_live_button()
            self._schedule_live_refresh()
            self._update_queue_status()
            self._log("Live Mode ON — this desktop is now a client of the shared cloud "
                      "database; scans and edits go straight to cloud and refresh every "
                      "30s. Local databases stay untouched; turn Live Mode off to return "
                      "to them.")
            try:
                self.scan_entry.setFocus()
            except Exception:
                pass
            return True
        if self._live_pending > 0 or self._live_resolving or not self._live_q.empty():
            self._log(f"Live Mode: {self._live_pending} live scan(s) still queued — "
                      "wait for them to finish before exiting.")
            return False
        try:
            self._live_refresh_timer.stop()
        except Exception:
            pass
        old_slug = self._current_slug()
        self.live_mode = False
        try:
            self.db.close()
        except Exception:
            pass
        self.registry = self._local_registry
        self.category_reg = idb.CategoryRegistry(base_dir=self.registry.base_dir)
        labels = list(sorted(self.registry.list_labels(), key=str.casefold))
        pick = next((l for l in labels if idb.slugify(l) == old_slug), None) or (
            "Default" if "Default" in labels
            else (labels[0] if labels else "Default"))
        self.label = pick
        self.db = self.registry.open(pick)
        self.db_path = self.db.path
        if hasattr(self, "header_db_label"):
            self.header_db_label.setText(self.label)
        self._refresh_db_choices()
        self._refresh_category_choices()
        self._update_window_title()
        self.refresh_list()
        self._apply_workflow_permissions(switch=False, update_choices=False)
        self._style_live_button()
        self._update_queue_status()
        agent = getattr(self, "cloud_agent", None)
        if agent is not None:
            try:
                agent.resume()
            except Exception:
                pass
        self._log("Live Mode OFF — returned to the local SQLite databases "
                  "(manually sync with Sync Data or merge safely on app exit).")
        try:
            self.scan_entry.setFocus()
        except Exception:
            pass
        return True

    # ------------------------------------------------------------------
    # Categories
    # ------------------------------------------------------------------
    def _refresh_category_choices(self) -> list[str]:
        cats = self.category_reg.list_categories()
        self.table_cat_combo.blockSignals(True)
        self.table_cat_combo.clear()
        self.table_cat_combo.addItem("")
        self.table_cat_combo.addItems(cats)
        self.table_cat_combo.blockSignals(False)
        return cats

    def local_category_usage_counts(self):
        return _manage_usage_counts(self)

    def rename_category(self, old: str, new: str):
        return _manage_rename_category(self, old, new)

    def delete_category(self, name: str):
        return _manage_delete_category(self, name)

    def queue_category_rename(self, old: str, new: str) -> None:
        agent = getattr(self, "cloud_agent", None)
        fn = getattr(agent, "enqueue_category_rename", None) if agent else None
        if callable(fn):
            fn(old, new)

    def queue_category_delete(self, name: str) -> None:
        agent = getattr(self, "cloud_agent", None)
        fn = getattr(agent, "enqueue_category_delete", None) if agent else None
        if callable(fn):
            fn(name)

    def add_category(self, name: str):
        if self._guard_all_databases("edit categories"):
            return False, ("All databases is a read-only view — choose one "
                           "database to edit categories.")
        if not self._workflow_guard("edit categories", "canAddCategory"):
            return False, "Your workflow account cannot add categories."
        if self.live_mode:
            return False, ("Unavailable in Live Mode — database/category management "
                           "stays local; exit Live Mode or use the web app.")
        ok, message = self.category_reg.add(name)
        if ok:
            self._refresh_category_choices()
            self._log(f"Added category '{message}' to the category dropdown")
        return ok, message

    def _add_category_ui(self) -> None:
        if self._guard_all_databases("edit categories"):
            return
        if not self._workflow_guard("edit categories", "canAddCategory"):
            return
        if self.live_mode:
            self._log("Unavailable in Live Mode — database/category management stays "
                      "local; exit Live Mode or use the web app.")
            return
        from suiteqt.dialogs import PromptDialog

        dlg = PromptDialog(self, "Add category",
                           "New product category (added to the shared dropdown):",
                           ok_text="Add category")
        if dlg.exec() and dlg.result:
            ok, message = self.add_category(dlg.result)
            if not ok:
                self._log(message)

    def _manage_categories_ui(self):
        return open_manage_categories_dialog(self, self)

    # ------------------------------------------------------------------
    # Table refresh / sort / selection
    # ------------------------------------------------------------------
    def refresh_list(self, prefer_code: str | None = None,
                     keep_codes: list[str] | None = None) -> list[dict]:
        self._close_inline_category_editor()
        if self._is_all_databases():
            if not self._all_rows:
                self._all_rows = self._collect_all_database_rows()
            return self._refresh_all_databases_list(prefer_code)
        query = self.search_entry.text() if hasattr(self, "search_entry") else ""
        rows = self.db.search(query, limit=1000)
        self._set_not_found_count(sum(
            1 for r in rows if needs_lookup_highlight(r)))
        self._set_negative_count(rows)
        rows = [r for r in rows if self._passes_quick_filters(r)]
        if self._sort_col:
            rows = sort_rows(rows, self._sort_col, self._sort_desc)
        marks = self._audit_marks_for()
        scanned, new_set = marks["scanned"], marks["new"]
        decorated = []
        mode = ("lost" if self.audit_lost_mode else
                ("product" if self.audit_product_mode else False))
        for idx, r in enumerate(rows):
            decorated.append(decorate_row(
                r, idx, audit_mode=mode, scanned=scanned,
                new_set=new_set, db_label=self.label))
        self._rows = decorated
        self.model.row_key = "upc"
        self.model.set_rows(decorated)
        self._update_match_label(decorated, query)
        if prefer_code and not keep_codes:
            keep_codes = [prefer_code]
        if keep_codes:
            self._select_codes(keep_codes, prefer=prefer_code)
        self.update_stats()
        self._update_action_buttons()
        return decorated

    def _row_key_value(self, row: dict):
        if self._is_all_databases():
            return row.get("_row_key")
        return row.get("upc")

    def _select_codes(self, codes: list[str], prefer: str | None = None) -> None:
        wanted = set(codes)
        sel = self.table.selectionModel()
        if sel is None:
            return
        sel.clearSelection()
        from PySide6.QtCore import QItemSelectionModel
        flags = (QItemSelectionModel.SelectionFlag.Select
                 | QItemSelectionModel.SelectionFlag.Rows)
        target_row = None
        for r_idx, row in enumerate(self.model.rows):
            key = self._row_key_value(row)
            if key in wanted:
                idx = self.model.index(r_idx, 0)
                sel.select(idx, flags)
                if (prefer and key == prefer) or target_row is None:
                    target_row = r_idx
        if target_row is not None:
            first_idx = self.model.index(target_row, 0)
            sel.setCurrentIndex(first_idx, QItemSelectionModel.SelectionFlag.NoUpdate)
            self.table.scrollTo(first_idx)

    def select_row(self, code: str) -> bool:
        for r_idx, row in enumerate(self.model.rows):
            if self._row_key_value(row) == code or (
                    not self._is_all_databases() and row.get("upc") == code):
                self.table.selectRow(r_idx)
                self.table.scrollTo(self.model.index(r_idx, 0))
                self._on_selection_changed()
                return True
        return False

    def selected_codes(self) -> list[str]:
        sel = self.table.selectionModel()
        if sel is None:
            return []
        rows = sorted({idx.row() for idx in sel.selectedRows()})
        codes: list[str] = []
        for r_idx in rows:
            row = self.model.row_at(r_idx)
            key = self._row_key_value(row) if row else None
            if key and key not in codes:
                codes.append(key)
        return codes

    def selected_code(self) -> str | None:
        codes = self.selected_codes()
        return codes[0] if codes else None

    def _on_selection_changed(self, *_args) -> None:
        self._update_action_buttons()
        self._sync_selected_controls()

    def _on_inline_edit_commit(self, row: int, column: int, value) -> None:
        """Commit an inline cell edit (SRP, Cost or Qty) through the DB layer."""
        if self._guard_all_databases("edit products"):
            return
        if not self._workflow_write_ok("edit products"):
            return
        row_data = self.model.row_at(row) if hasattr(self, "model") else None
        if not row_data:
            return
        if not (0 <= column < len(self.columns)):
            return
        key = self.columns[column].key
        code = row_data.get("upc")
        if not code:
            return
        if key == "qty":
            if not self._workflow_perm("canWriteInventory", True):
                self._log("Workflow: edit products blocked — no inventory write permission.")
                return
        elif key in ("srp", "cost"):
            if not self._workflow_perm("canEditProductMetadata", True):
                self._log("Workflow: edit products blocked — your account does not "
                          "have permission to edit product details.")
                self._toast("Your account cannot edit product details", "error")
                return
        try:
            if key == "qty":
                new_qty = int(value)
                old_qty = int((row_data or {}).get("quantity_on_hand") or 0)
                if new_qty < old_qty and not self._workflow_perm("canRemoveStock", True):
                    self._log("Workflow: edit products blocked — no permission to remove stock.")
                    self._toast("Your account cannot remove stock", "error")
                    return
                if new_qty == 0 and old_qty != 0 and not self._workflow_perm("canResetStock", True):
                    self._log("Workflow: edit products blocked — no permission to reset stock.")
                    self._toast("Your account cannot reset stock", "error")
                    return
                self.db.set_quantity(code, new_qty)
                self._mirror_spoilage_after_stock_change(code)
                self._log(f"{code}: quantity set to {new_qty}")
                self._toast(f"Saved quantity: {new_qty}", "success")
            elif key in ("srp", "cost"):
                field_label = "SRP" if key == "srp" else "Cost"
                updated = self.db.update_fields(code, {key: float(value)})
                if updated is None:
                    return
                self._log(f"{code}: {field_label} set to {float(value):.2f}")
                self._toast(f"{field_label} saved: {float(value):.2f}", "success")
            else:
                return
        except (ValueError, TypeError) as exc:
            self._log(f"{code}: {exc}")
            self._toast(f"Could not save {key}: {exc}", "error")
            return
        self._refresh_keep_selection([code], prefer=code)

    def _context_menu_actions(self):
        """Right-click bulk actions for the selected rows."""
        codes = self.selected_codes() if hasattr(self, "table") else []
        all_view = self._is_all_databases() if hasattr(self, "table") else False
        writable = (bool(codes) and self._workflow_write_allowed()
                    and not all_view)
        export_ok = bool(codes) and self._workflow_perm("canExport", True)
        details_ok = (bool(codes) and not all_view and self._workflow_write_allowed()
                      and self._workflow_perm("canRead", True))
        return [
            ("Details…", self.show_selected_details, details_ok),
            ("Mark discontinued", self._archive_discontinued_selected, writable),
            ("Clear discontinued", self._clear_discontinued_selected, writable),
            ("Mark manually populated", self._mark_manually_populated_selected, writable),
            ("Clear manually populated", self._clear_manually_populated_selected, writable),
            ("Export selected as CSV…", lambda: self._export_selected_ui("csv"),
             export_ok),
            ("Export selected as JSON…", lambda: self._export_selected_ui("json"),
             export_ok),
            ("Move to…", self._move_selected_database,
             writable and self._workflow_perm("canEditProductMetadata", True)),
        ]

    def _update_action_buttons(self) -> None:
        codes = self.selected_codes() if hasattr(self, "table") else []
        write_ok = self._workflow_write_allowed() and not self._is_all_databases()
        if hasattr(self, "details_btn"):
            self.details_btn.setEnabled(bool(codes) and write_ok)
        action_perms = (
            ("canRelookup", True), ("canDeleteInventory", True),
        )
        for idx, btn in enumerate(getattr(self, "action_buttons", [])):
            key, default = (action_perms[idx] if idx < len(action_perms)
                            else ("canWriteInventory", True))
            btn.setEnabled(bool(codes) and write_ok
                           and self._workflow_perm(key, default))
        if hasattr(self, "table_cat_combo"):
            self.table_cat_combo.setEnabled(bool(codes) and write_ok)
        if hasattr(self, "move_to_btn"):
            self.move_to_btn.setEnabled(
                bool(codes) and write_ok
                and self._workflow_perm("canEditProductMetadata", True))
        edit_ok = (bool(codes) and write_ok
                   and self._workflow_perm("canEditProductMetadata", True))
        for attr in ("archive_discontinued_action",
                     "clear_discontinued_action",
                     "mark_manually_populated_action",
                     "clear_manually_populated_action"):
            act = getattr(self, attr, None)
            if act is not None:
                act.setEnabled(edit_ok)
        for attr in ("bulk_qty_action", "qty_plus_action", "qty_minus_action"):
            act = getattr(self, attr, None)
            if act is not None:
                act.setEnabled(
                    bool(codes) and write_ok
                    and self._workflow_perm("canWriteInventory", True))
        export_ok = bool(codes) and self._workflow_perm("canExport", True)
        for attr in ("export_selected_csv_action",
                     "export_selected_json_action"):
            act = getattr(self, attr, None)
            if act is not None:
                act.setEnabled(export_ok)

    def _sync_selected_controls(self) -> None:
        if self._is_all_databases():
            self.table_cat_combo.blockSignals(True)
            self.table_cat_combo.setCurrentIndex(0)
            self.table_cat_combo.setEnabled(False)
            self.table_cat_combo.blockSignals(False)
            return
        codes = self.selected_codes()
        if not codes:
            self.table_cat_combo.blockSignals(True)
            self.table_cat_combo.setCurrentIndex(0)
            self.table_cat_combo.blockSignals(False)
            return
        rows = [self.db.get(c) for c in codes]
        rows = [r for r in rows if r]
        if len(rows) == 1:
            self.table_cat_combo.blockSignals(True)
            cat = rows[0].get("category") or ""
            idx = self.table_cat_combo.findText(cat)
            self.table_cat_combo.setCurrentIndex(idx if idx >= 0 else 0)
            self.table_cat_combo.blockSignals(False)

    def _on_header_clicked(self, section: int) -> None:
        if 0 <= section < len(self.columns):
            self._sort_by(self.columns[section].key)

    def _sort_by(self, column: str) -> None:
        if self._sort_col == column:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = column
            self._sort_desc = False
        self._set_ui_pref("sort_col", self._sort_col or "")
        self._set_ui_pref("sort_desc", bool(self._sort_desc))
        self._update_heading_indicators()
        selected = self.selected_code()
        self.refresh_list(prefer_code=selected)
        if not selected:
            self.table.scrollToTop()

    def _update_heading_indicators(self) -> None:
        base_labels = {
            "upc": "UPC/EAN", "title": "Product", "brand": "Brand",
            "category": "Category", "size": "Size", "srp": "SRP",
            "cost": "Cost", "qty": "Qty", "status": "Status",
            "database": "Database",
        }
        for col in self.columns:
            col.label = base_labels.get(col.key, col.label)
        # Native QHeaderView sort indicator only (no duplicate text arrow).
        set_sort_indicator(self.table, self.columns, self._sort_col or "",
                           self._sort_desc)
        self.model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0,
                                          max(0, len(self.columns) - 1))

    def _column_index(self, key: str) -> int:
        for i, col in enumerate(getattr(self, "columns", [])):
            if col.key == key:
                return i
        return -1

    def _on_table_clicked(self, index) -> None:
        """Single click on the Category cell opens the inline dropdown."""
        if index is None or not getattr(index, "isValid", lambda: False)():
            return
        if self._is_all_databases():
            return
        col = index.column()
        if not (0 <= col < len(self.columns)) or self.columns[col].key != "category":
            self._close_inline_category_editor()
            return
        if not self._workflow_write_allowed():
            return
        row = self.model.row_at(index.row())
        code = row.get("upc") if row else None
        if not code:
            return
        self.table.selectRow(index.row())
        self._open_inline_category_editor(code)

    def _on_row_double_clicked(self, index) -> None:
        if index is None or not index.isValid():
            return
        row = self.model.row_at(index.row())
        if not row:
            return
        if self._is_all_databases():
            if row.get("upc"):
                self.show_details(row.get("upc"))
            return
        col = index.column()
        key = self.columns[col].key if 0 <= col < len(self.columns) else ""
        if key == "category":
            if not self._workflow_write_allowed():
                return
            code = row.get("upc")
            if code and self._cat_editor is None:
                self.table.selectRow(index.row())
                self._open_inline_category_editor(code)
            return
        if key in ("srp", "cost", "qty"):
            if self._guard_all_databases("edit products"):
                return
            if not self._workflow_write_ok("edit products"):
                return
            self.table.selectRow(index.row())
            self.table.edit(index)
            return
        if row.get("upc"):
            self.show_details(row["upc"])

    def _close_inline_category_editor(self) -> None:
        editor = getattr(self, "_cat_editor", None)
        if editor is not None:
            self._cat_editor = None
            self._cat_editor_index = None
            self._cat_editor_code = None
            try:
                editor.hide()
                editor.setParent(None)
                editor.deleteLater()
            except Exception:
                pass

    def _open_inline_category_editor(self, code: str):
        """Overlay a category dropdown on the Category cell of a row."""
        if self._guard_all_databases("edit categories"):
            return None
        if not self._workflow_write_ok("edit categories"):
            return None
        self._close_inline_category_editor()
        row = self.db.get(code)
        if not row:
            return None
        col = self._column_index("category")
        if col < 0:
            return None
        r_idx = self.model.index_of_key(code)
        if r_idx is None or r_idx < 0:
            return None
        index = self.model.index(r_idx, col)
        if not index.isValid():
            return None
        self.table.scrollTo(index)
        combo = InlineCategoryCombo(self.table.viewport())
        combo.addItem("")
        combo.addItems(list(self.category_reg.list_categories()))
        cat = row.get("category") or ""
        pos = combo.findText(cat)
        combo.setCurrentIndex(pos if pos >= 0 else 0)
        cell = self.table.visualRect(index)
        combo.setGeometry(cell.x(), cell.y(), max(cell.width(), 240),
                          max(cell.height(), 28))

        def close() -> None:
            if getattr(self, "_cat_editor", None) is combo:
                self._close_inline_category_editor()

        def commit() -> None:
            chosen = combo.currentText().strip()
            close()
            self.set_category_for_code(code, chosen)

        combo.activated.connect(lambda _i: commit())
        combo.escaped.connect(close)
        self._cat_editor = combo
        self._cat_editor_index = index
        self._cat_editor_code = code
        combo.show()
        combo.raise_()
        QTimer.singleShot(0, lambda: combo.setFocus()
                          if getattr(self, "_cat_editor", None) is combo else None)
        return combo

    def _refresh_table_category_choices(self) -> list[str]:
        return self._refresh_category_choices()

    # ------------------------------------------------------------------
    # Scan handling / lookup provider
    # ------------------------------------------------------------------
    def _already_handled(self, code: str) -> bool:
        last_code, last_t = self._last_scan
        return code == last_code and (time.monotonic() - last_t) < 0.5

    def _handle_code(self, code: str) -> None:
        self._last_scan = (code, time.monotonic())
        self.process_scan(code)

    def _manual_add(self) -> None:
        code = idb.normalize_code(self.scan_entry.text())
        if not code:
            return
        self.scan_entry.clear()
        if not self._already_handled(code):
            self._handle_code(code)

    def _on_burst_scan(self, code: str) -> None:
        code = idb.normalize_code(code)
        if not code:
            return
        self.scan_entry.clear()
        if not self._already_handled(code):
            self._handle_code(code)

    def _call_lookup_provider(self, code: str):
        """Call the pluggable provider -> (info, hits, had_error, error_text)."""
        try:
            result = self.lookup_provider(code)
        except Exception as exc:
            return {"lookup_status": "not_found"}, [], True, str(exc)
        info: dict = {}
        hits: list[str] = []
        had_error = False
        if isinstance(result, tuple):
            if len(result) >= 1 and isinstance(result[0], dict):
                info = dict(result[0])
            if len(result) >= 2 and result[1]:
                hits = list(result[1])
            if len(result) >= 3:
                had_error = bool(result[2])
        elif isinstance(result, dict):
            info = dict(result)
        if info.pop("_had_error", False):
            had_error = True
        if not info.get("lookup_status"):
            info["lookup_status"] = "not_found"
        return info, hits, had_error, ""

    def process_scan(self, code: str) -> None:
        """Record one scanned/entered code (GUI thread)."""
        if self._guard_all_databases("scan products"):
            return
        if not self._workflow_write_ok("scan products"):
            return
        if not self._workflow_perm("canWriteInventory", True):
            self._log("Workflow: scan products blocked — your account does not "
                      "have permission to add or count inventory stock.")
            return
        code = idb.normalize_code(code)
        if not code:
            return
        if not code.isdigit():
            self._log(f"Ignored non-numeric input: {code!r}")
            self._toast(f"Invalid UPC/EAN: {code}", "error")
            return
        if not idb.is_valid_gtin(code):
            self._log(f"{code}: warning — GTIN check digit failed "
                      f"(possible mis-scan); recording anyway")
            self._toast(f"Invalid GTIN check digit: {code}", "warning")
        if self.live_mode:
            self._live_process_scan(code)
            return
        existing = self.db.get(code)
        if self.inventory_audit_mode:
            if existing is None:
                self._log(f"{code}: not in {self.label} — audit inventory "
                          f"skipped (add it with Audit product catalog mode first)")
                return
            self._open_inventory_audit_popup(code, existing)
            return
        if self.audit_lost_mode:
            if existing is not None:
                self._mark_audit_scan(code, False)
                self._log(f"{code}: already in {self.label} — audit lost tags "
                          f"marked as seen (qty unchanged: {existing['quantity_on_hand']})")
                self.refresh_list(prefer_code=code)
                return
            self._log(f"{code}: not in {self.label} — audit lost tags skipped "
                      f"(known catalog only; use Audit product catalog to add "
                      f"new items)")
            return
        audit_new = False
        if self.audit_product_mode:
            if existing is not None:
                self._log(f"{code}: already in {self.label} — audit product "
                          f"catalog ignored (qty unchanged: {existing['quantity_on_hand']})")
                return
            audit_new = True
        if existing and existing.get("lookup_status") == "found":
            rec = self.db.record_scan(code, None, [], 1)
            self._log(f"{code}  {rec['title'] or '(no title)'}  "
                      f"[+1 → qty {rec['quantity_on_hand']}] already in database")
            self._toast(f"Saved 1 unit · qty {rec['quantity_on_hand']}", "success")
            self._mirror_spoilage_after_stock_change(code)
            self.refresh_list(prefer_code=code)
            return
        # Unknown/new: write the UPC + quantity into THIS database immediately
        # (so nothing can disappear from the system), then queue the lookup.
        if existing is None and not self._workflow_perm("canCreateProducts", True):
            self._log(f"Workflow: {code} not in {self.label} — scan blocked; "
                      "your account does not have permission to create new products.")
            self._toast("Your account cannot create new products", "error")
            return
        rec = self.db.record_scan(code, {"lookup_status": "not_found"}, [], 1)
        self._mirror_spoilage_after_stock_change(code)
        if audit_new:
            self._mark_audit_scan(code, True)
        db_slug = self._current_slug()
        try:
            self.db.queue_lookup(code)
        except Exception:
            pass
        already = code in self._pending_jobs.get(db_slug, {})
        if already:
            if audit_new:
                self._log(f"{code}: audit product catalog — new UPC added to {self.label} "
                          f"(qty {rec['quantity_on_hand']}) — lookup already queued")
            else:
                self._log(f"{code}: scan recorded ({self.label}, qty "
                          f"{rec['quantity_on_hand']}) — lookup already queued")
        else:
            self._enqueue_lookup_job(db_slug, code)
            if audit_new:
                self._log(f"{code}: audit product catalog — new UPC added to {self.label} "
                          f"(qty {rec['quantity_on_hand']}) — queued for lookup")
            else:
                self._log(f"{code}: scan recorded as unknown in {self.label} "
                          f"(qty {rec['quantity_on_hand']}) — queued for lookup")
        self._toast(f"Saved {code} — lookup queued", "success")
        self.refresh_list(prefer_code=code)
        self._update_queue_status()

    def _queue_refresh(self, code: str, log: bool = True) -> bool:
        """Queue a re-lookup for an existing row (quantity unchanged)."""
        if self.live_mode:
            added = self._queue_live_relookup(code)
            if not added and log:
                self._log(f"{code}: lookup already queued or running")
            if added:
                self._update_queue_status()
            return added
        db_slug = self._current_slug()
        if code in self._pending_jobs.get(db_slug, {}):
            if log:
                self._log(f"{code}: lookup already queued or running")
            return False
        try:
            self.db.queue_lookup(code)
        except Exception:
            pass
        self._enqueue_lookup_job(db_slug, code)
        if log:
            self._log(f"{code}: queued for refreshing product information...")
        self._update_queue_status()
        return True

    # ------------------------------------------------------------------
    # Selected-row actions
    # ------------------------------------------------------------------
    def _adjust_qty(self, delta: int) -> int:
        if self._guard_all_databases("amend quantities"):
            return 0
        if not self._workflow_guard("amend quantities", "canWriteInventory"):
            return 0
        if delta < 0 and not self._workflow_perm("canRemoveStock", True):
            self._log("Workflow: amend quantities blocked — your account does not "
                      "have permission to remove stock.")
            self._toast("Your account cannot remove stock", "error")
            return 0
        codes = self.selected_codes()
        if not codes:
            self._log("Select a product row first.")
            return 0
        if len(codes) == 1:
            code = codes[0]
            row = self.db.get(code)
            new_qty = int((row or {}).get("quantity_on_hand") or 0) + delta
            self.db.set_quantity(code, new_qty)
            self._mirror_spoilage_after_stock_change(code)
            self._log(f"{code}: quantity set to {new_qty}")
            self._toast(f"Saved quantity: {new_qty}", "success")
            self.refresh_list(prefer_code=code)
            return new_qty
        updated = 0
        skipped = 0
        failures: list[tuple[str, str]] = []
        for code in codes:
            row = self.db.get(code)
            if not row:
                continue
            old_qty = int(row.get("quantity_on_hand") or 0)
            new_qty = old_qty + delta
            if new_qty > idb.MAX_QUANTITY or new_qty < -idb.MAX_QUANTITY:
                failures.append((code, "quantity out of range"))
                continue
            try:
                self.db.set_quantity(code, new_qty)
                updated += 1
            except Exception as exc:
                failures.append((code, str(exc)))
        label_txt = "+1" if delta > 0 else "−1"
        if updated:
            noun = "product" if updated == 1 else "products"
            extra = f" ({skipped} skipped)" if skipped else ""
            self._log(f"Adjusted quantity ({label_txt}) for {updated} selected {noun}{extra}.")
            self._toast(f"Saved {updated} {noun}", "success")
            self._reconcile_spoilage_after_stock_changes(codes)
        elif skipped:
            self._log(f"No quantity changes — {skipped} selected product(s) already at 0.")
        if failures:
            detail = ", ".join(f"{c} ({r})" for c, r in failures[:6])
            self._log(f"Quantity update failed for {len(failures)} product(s): {detail}")
            self._toast(f"Could not save {len(failures)} product(s)", "error")
        self.refresh_list(prefer_code=codes[0], keep_codes=codes)
        return updated

    def ask_confirm(self, title: str, text: str) -> bool:
        """Overridable confirmation hook (tests replace this, no modal)."""
        if not self.preferences.get("confirm_before_delete"):
            return True
        res = QMessageBox.question(
            self, title, text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return res == QMessageBox.StandardButton.Yes

    def ask_bulk_quantity_confirm(self, quantity: int, count: int) -> bool:
        """Extra confirmation before overwriting quantities on many rows."""
        noun = "product" if int(count) == 1 else "products"
        res = QMessageBox.question(
            self, "Edit quantity in bulk",
            f"Are you sure you want to change the quantity on hand to "
            f"{int(quantity)} for {int(count)} selected {noun}?\n\n"
            "This overwrites each selected product's current quantity on hand; "
            "back stock is kept up to the new quantity and the rest goes to "
            "shelf stock.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return res == QMessageBox.StandardButton.Yes

    def set_quantity_bulk(self, codes: list[str], quantity: int) -> int:
        """Set every selected product's quantity on hand to one value."""
        if self._guard_all_databases("amend quantities"):
            return 0
        if not self._workflow_guard("amend quantities", "canWriteInventory"):
            return 0
        try:
            qty = int(quantity)
        except (TypeError, ValueError, OverflowError):
            self._log("Quantity must be a whole number.")
            self._toast("Quantity must be a whole number", "error")
            return 0
        if qty > idb.MAX_QUANTITY:
            self._log(f"Quantity is too large (max {idb.MAX_QUANTITY:,}).")
            self._toast("Quantity is too large", "error")
            return 0
        if qty < -idb.MAX_QUANTITY:
            self._log(f"Quantity is too small (min -{idb.MAX_QUANTITY:,}).")
            self._toast("Quantity is too small", "error")
            return 0
        return self._apply_bulk_quantity(codes, qty)

    def _apply_bulk_quantity(self, codes: list[str], qty: int) -> int:
        rows = [self.db.get(code) for code in codes]
        old_qtys = [int(r.get("quantity_on_hand") or 0) for r in rows if r]
        if any(qty < old for old in old_qtys) and not self._workflow_perm("canRemoveStock", True):
            self._log("Workflow: amend quantities blocked — your account does not "
                      "have permission to remove stock.")
            self._toast("Your account cannot remove stock", "error")
            return 0
        if qty == 0 and any(old != 0 for old in old_qtys) and not self._workflow_perm("canResetStock", True):
            self._log("Workflow: amend quantities blocked — your account does not "
                      "have permission to reset stock.")
            self._toast("Your account cannot reset stock", "error")
            return 0
        updated = 0
        skipped = 0
        failures: list[tuple[str, str]] = []
        bulk_setter = getattr(self.db, "set_many_quantities", None)
        if callable(bulk_setter):
            result = bulk_setter(codes, qty)
            updated = int(result.get("updated") or 0)
            skipped = int(result.get("skipped") or 0)
            failures = list(result.get("failures") or [])
        else:
            for code in codes:
                row = self.db.get(code)
                if not row:
                    continue
                old_qty = int(row.get("quantity_on_hand") or 0)
                if old_qty == qty:
                    skipped += 1
                    continue
                try:
                    self.db.set_quantity(code, qty)
                    updated += 1
                except Exception as exc:
                    failures.append((code, str(exc)))
        if updated:
            noun = "product" if updated == 1 else "products"
            self._log(f"Set quantity to {qty} for {updated} selected {noun}.")
            self._toast(f"Saved quantity {qty} for {updated} {noun}", "success")
            self._reconcile_spoilage_after_stock_changes(codes)
        elif skipped and not failures:
            self._log(f"No quantity changes — {skipped} selected product(s) "
                      f"already at {qty}.")
        if failures:
            detail = ", ".join(f"{c} ({r})" for c, r in failures[:6])
            self._log(f"Quantity update failed for {len(failures)} product(s): {detail}")
            self._toast(f"Could not save {len(failures)} product(s)", "error")
        if codes:
            self.refresh_list(prefer_code=codes[0], keep_codes=codes)
        return updated

    def edit_selected_quantity_bulk(self) -> int:
        """Product ▾ → Edit quantity in bulk… (number counter + confirm)."""
        if self._guard_all_databases("amend quantities"):
            return 0
        if not self._workflow_guard("amend quantities", "canWriteInventory"):
            return 0
        codes = self.selected_codes()
        if not codes:
            self._log("Select a product row first.")
            return 0
        rows = [self.db.get(code) for code in codes]
        rows = [r for r in rows if r]
        values = {int(r.get("quantity_on_hand") or 0) for r in rows}
        initial = next(iter(values)) if len(values) == 1 else 0
        dlg = BulkQuantityDialog(self, len(codes), initial, idb.MAX_QUANTITY)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return 0
        qty = dlg.quantity()
        if not self.ask_bulk_quantity_confirm(qty, len(codes)):
            self._log("Bulk quantity change cancelled.")
            return 0
        return self._apply_bulk_quantity(codes, qty)

    def delete_codes(self, codes: list[str]) -> int:
        if self._guard_all_databases("delete products"):
            return 0
        slug = self._current_slug()
        deleted = 0
        failures: list[tuple[str, str]] = []
        for code in codes:
            self._cancel_pending_code(slug, code)
            try:
                ok = self.db.delete(code)
            except Exception as exc:
                failures.append((code, str(exc)))
                continue
            if ok:
                deleted += 1
                self._log(f"{code}: deleted")
            else:
                failures.append((code, "not found"))
        if len(codes) > 1 and deleted:
            self._log(f"Deleted {deleted} of {len(codes)} selected "
                      f"products from {self.label}.")
        if deleted:
            self._toast(f"Deleted {deleted} product(s)", "success")
        if failures:
            detail = ", ".join(f"{code} ({reason})" for code, reason in failures[:6])
            self._log(f"Delete failed for {len(failures)} product(s): {detail}")
            self._toast(f"Delete failed for {len(failures)} product(s)", "error")
        self.refresh_list()
        self._update_queue_status()
        return deleted

    def _delete_selected(self) -> int:
        if self._guard_all_databases("delete products"):
            return 0
        if not self._workflow_guard("delete products", "canDeleteInventory"):
            return 0
        codes = self.selected_codes()
        if not codes:
            self._log("Select a product row first.")
            return 0
        if len(codes) == 1:
            title = "Delete product"
            prompt = f"Delete {codes[0]} from the inventory database?"
        else:
            title = "Delete products"
            preview = ", ".join(codes[:6]) + (" …" if len(codes) > 6 else "")
            prompt = (f"Delete {len(codes)} selected products from "
                      f"'{self.label}'?\n\n{preview}\n\n"
                      "Recent deletions can still be restored from Undo changes.")
        if not self.ask_confirm(title, prompt):
            return 0
        return self.delete_codes(codes)

    def _delete_product_from_dialog(self, upc: str):
        if self._guard_all_databases("delete products"):
            return False, ("All databases is a read-only view — choose one "
                           "database to delete products.")
        if not self._workflow_guard("delete products", "canDeleteInventory"):
            return False, "Your workflow role cannot delete products in this aisle."
        deleted = self.delete_codes([upc])
        if deleted:
            return True, "Deleted"
        return False, "This product is no longer in the database."

    def _refresh_selected(self) -> int:
        if self._guard_all_databases("re-lookup products"):
            return 0
        if not self._workflow_guard("re-lookup products", "canRelookup"):
            return 0
        codes = self.selected_codes()
        if not codes:
            self._log("Select at least one product row first.")
            return 0
        if self.live_mode:
            for code in codes:
                self._live_relookup(code)
            return len(codes)
        queued = 0
        skipped = 0
        for code in codes:
            if self._queue_refresh(code, log=False):
                queued += 1
            else:
                skipped += 1
        if queued:
            noun = "product" if queued == 1 else "products"
            suffix = (f" ({skipped} already queued or running)"
                      if skipped else "")
            self._log(f"Queued {queued} {noun} for re-lookup{suffix}.")
            self._toast(f"Queued {queued} {noun} for re-lookup", "info")
        else:
            self._log(f"All {len(codes)} selected product(s) are already "
                      "queued or running.")
        self._update_queue_status()
        if not queued and skipped == 0:
            return 0
        return queued

    def refresh_code(self, code: str, log: bool = True, refresh: bool = True):
        if self._guard_all_databases("re-lookup products"):
            return None
        if self.live_mode:
            self._live_relookup(code)
            return self.db.get(code)
        before = self.db.get(code)
        if before is None:
            if log:
                self._log(f"{code}: product is no longer in the database.")
            return None
        self._queue_refresh(code, log=log)
        if refresh:
            self.refresh_list(prefer_code=code)
        return self.db.get(code) or before

    def set_category_for_code(self, code: str, category: str) -> bool:
        if self._guard_all_databases("edit categories"):
            return False
        if not self._workflow_guard("edit categories", "canEditProductMetadata"):
            return False
        category = (category or "").strip()
        cats = self.category_reg.list_categories()
        if category and category not in cats:
            self._log(f"{code}: choose a category from the preset list.")
            return False
        try:
            row = self.db.update_fields(code, {"category": category})
        except ValueError as exc:
            self._log(f"{code}: {exc}")
            return False
        if row is None:
            return False
        self._log(f"{code}: category set to '{category or '(none)'}'")
        self._toast(f"Category saved: {category or '(none)'}", "success")
        self.refresh_list(prefer_code=code)
        return True

    def _apply_category_from_selection(self) -> None:
        if self._guard_all_databases("edit categories"):
            return
        codes = self.selected_codes()
        if not codes:
            self._log("Select a product row first.")
            return
        category = self.table_cat_combo.currentText().strip()
        self.set_category_for_codes(codes, category)

    def set_category_for_codes(self, codes: list[str], category: str) -> int:
        """Validate + save a category for one or more selected rows."""
        if self._guard_all_databases("edit categories"):
            return 0
        if not self._workflow_guard("edit categories", "canEditProductMetadata"):
            return 0
        codes = list(codes or [])
        if not codes:
            return 0
        category = (category or "").strip()
        if category:
            match = next((c for c in self.category_reg.list_categories()
                          if c.lower() == category.lower()), None)
            if match is None:
                self._log(f"Invalid category {category!r}; not saved")
                self._sync_selected_controls()
                return 0
            category = match
        changed = 0
        failures: list[tuple[str, str]] = []
        for code in codes:
            row = self.db.get(code)
            if not row:
                continue
            if (row.get("category") or "") == category:
                continue
            try:
                self.db.update_fields(code, {"category": category})
                changed += 1
            except Exception as exc:
                failures.append((code, str(exc)))
        shown = category or "(no category)"
        if changed and len(codes) == 1:
            self._log(f"{codes[0]}: moved to category {shown}")
            self._toast(f"Category saved: {shown}", "success")
        elif changed:
            noun = "product" if changed == 1 else "products"
            self._log(f"Moved {changed} selected {noun} to category {shown}.")
            self._toast(f"Saved category for {changed} {noun}", "success")
        elif len(codes) == 1:
            self._log(f"{codes[0]}: already in category {shown}.")
        if failures:
            detail = ", ".join(f"{c} ({r})" for c, r in failures[:6])
            self._log(f"Category update failed for {len(failures)} product(s): {detail}")
            self._toast(f"Category update failed for {len(failures)} product(s)", "error")
        self._refresh_keep_selection(codes, prefer=codes[0] if codes else None)
        return changed

    def _refresh_keep_selection(self, codes: list[str],
                                prefer: str | None = None) -> None:
        self.refresh_list(prefer_code=prefer or (codes[0] if codes else None),
                          keep_codes=list(codes) if len(codes) > 1 else None)

    def set_discontinued(self, codes: list[str], value) -> int:
        if self._guard_all_databases("edit products"):
            return 0
        if not self._workflow_guard("edit products", "canEditProductMetadata"):
            return 0
        flag = idb.coerce_flag_safe(value, "discontinued") if not isinstance(value, bool) \
            else (1 if value else 0)
        updated = 0
        for code in codes:
            try:
                row = self.db.update_fields(code, {"discontinued": flag})
            except ValueError:
                continue
            if row is not None:
                updated += 1
                self._log(f"{code}: discontinued {'yes' if flag else 'no'}")
        if codes:
            self.refresh_list(prefer_code=codes[0], keep_codes=codes)
        return updated

    # ------------------------------------------------------------------
    # Bulk actions: discontinued archive (clear) + export selected
    # ------------------------------------------------------------------
    def _archive_discontinued_selected(self):
        if self._guard_all_databases("edit products"):
            return 0
        if not self._workflow_guard("edit products", "canEditProductMetadata"):
            return 0
        codes = self.selected_codes()
        if not codes:
            self._log("Select a product row first.")
            return 0
        updated = self.set_discontinued(codes, 1)
        if updated:
            noun = "product" if updated == 1 else "products"
            self._log(f"Marked {updated} selected {noun} discontinued.")
            self._toast(f"Marked {updated} {noun} discontinued", "success")
        return updated

    def _clear_discontinued_selected(self):
        if self._guard_all_databases("edit products"):
            return 0
        if not self._workflow_guard("edit products", "canEditProductMetadata"):
            return 0
        codes = self.selected_codes()
        if not codes:
            self._log("Select a product row first.")
            return 0
        updated = self.set_discontinued(codes, 0)
        if updated:
            noun = "product" if updated == 1 else "products"
            self._log(f"Cleared discontinued on {updated} selected {noun}.")
            self._toast(f"Cleared discontinued on {updated} {noun}", "success")
        return updated

    def set_manually_populated(self, codes: list[str], value) -> int:
        """Set the manually-populated flag on one or more products."""
        if self._guard_all_databases("edit products"):
            return 0
        if not self._workflow_guard("edit products", "canEditProductMetadata"):
            return 0
        flag = 1 if value else 0
        updated = 0
        for code in codes:
            try:
                row = self.db.update_fields(code, {"manually_populated": flag})
            except ValueError:
                continue
            if row is not None:
                updated += 1
                self._log(f"{code}: manually populated {'yes' if flag else 'no'}")
        if codes:
            self.refresh_list(prefer_code=codes[0], keep_codes=codes)
        return updated

    def _mark_manually_populated_selected(self):
        if self._guard_all_databases("edit products"):
            return 0
        if not self._workflow_guard("edit products", "canEditProductMetadata"):
            return 0
        codes = self.selected_codes()
        if not codes:
            self._log("Select a product row first.")
            return 0
        updated = self.set_manually_populated(codes, 1)
        if updated:
            noun = "product" if updated == 1 else "products"
            self._log(f"Marked {updated} selected {noun} manually populated.")
            self._toast(f"Marked {updated} {noun} manually populated", "success")
        return updated

    def _clear_manually_populated_selected(self):
        if self._guard_all_databases("edit products"):
            return 0
        if not self._workflow_guard("edit products", "canEditProductMetadata"):
            return 0
        codes = self.selected_codes()
        if not codes:
            self._log("Select a product row first.")
            return 0
        updated = self.set_manually_populated(codes, 0)
        if updated:
            noun = "product" if updated == 1 else "products"
            self._log(f"Cleared manually populated on {updated} selected {noun}.")
            self._toast(f"Cleared manually populated on {updated} {noun}", "success")
        return updated

    def _rebuild_bulk_category_menu(self):
        menu = getattr(self, "bulk_category_menu", None)
        if menu is None:
            return
        menu.clear()
        none_act = menu.addAction("(no category)")
        none_act.triggered.connect(
            lambda checked=False: self._set_selected_category(""))
        for category in self.category_reg.list_categories():
            act = menu.addAction(category)
            act.triggered.connect(
                lambda checked=False, c=category: self._set_selected_category(c))

    def _set_selected_category(self, category: str):
        if self._guard_all_databases("edit categories"):
            return 0
        codes = self.selected_codes()
        if not codes:
            self._log("Select a product row first.")
            return 0
        return self.set_category_for_codes(codes, category)

    def _selected_export_rows(self) -> list[dict]:
        codes = set(self.selected_codes())
        if not codes:
            return []
        rows: list[dict] = []
        for row in getattr(self, "model", None).rows if hasattr(self, "model") else []:
            key = self._row_key_value(row)
            if key in codes:
                rows.append({k: v for k, v in row.items()
                             if not str(k).startswith("_")
                             and k not in ("db_slug", "db_label")})
        return rows

    def _write_export_rows(self, path, kind: str, rows: list[dict]) -> int:
        kind = (kind or "").lower()
        path = Path(path)
        if kind == "csv":
            with open(path, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(idb.ALL_FIELDS),
                                        extrasaction="ignore")
                writer.writeheader()
                writer.writerows({k: idb.csv_safe(v) for k, v in row.items()}
                                 for row in rows)
        elif kind == "json":
            path.write_text(json.dumps(rows, indent=2, ensure_ascii=False),
                            encoding="utf-8")
        else:
            raise ValueError(f"unknown export kind: {kind}")
        return len(rows)

    def export_selected_to(self, path, kind: str) -> int:
        if not self._workflow_perm("canExport", True):
            self._log("Workflow: export is not allowed for this account.")
            return 0
        rows = self._selected_export_rows()
        if not rows:
            self._log("Nothing to export — select at least one product row.")
            return 0
        count = self._write_export_rows(path, kind, rows)
        self._log(f"Exported {count} selected products to {path}")
        self._toast(f"Exported {count} selected products", "success")
        return count

    def _export_selected_ui(self, kind: str) -> None:
        if not self._workflow_perm("canExport", True):
            self._log("Workflow: export is not allowed for this account.")
            return
        rows = self._selected_export_rows()
        if not rows:
            self._log("Nothing to export — select at least one product row.")
            return
        stem = idb.slugify(self.label) or "inventory"
        initial = str(Path(self.db_path).parent / f"{stem}-selected.{kind}")
        path, _filter = QFileDialog.getSaveFileName(
            self, f"Export selected products as {kind.upper()}", initial,
            f"{kind.upper()} file (*.{kind})")
        if path:
            self.export_selected_to(path, kind)

    # ------------------------------------------------------------------
    # Move to: bulk move selected products to another aisle database
    # ------------------------------------------------------------------
    def _move_selected_database(self):
        if self._guard_all_databases("move products"):
            return None
        if not self._workflow_guard("move products", "canEditProductMetadata"):
            return None
        codes = self.selected_codes()
        if not codes:
            self._log("Select at least one product row first.")
            return None
        current_slug = self._current_slug()
        labels = [lbl for lbl in sorted(self.registry.list_labels(), key=str.casefold)
                  if idb.slugify(lbl) != current_slug]
        if not labels:
            self._log("No other aisle database exists yet — create one with "
                      "Edit databases first.")
            return None
        dlg = MoveToDatabaseDialog(self, self.label, labels, codes)
        if dlg.exec():
            self.move_selected_to_database(dlg.result, codes)
        return dlg

    def move_selected_to_database(self, target_label: str,
                                  codes: list[str] | None = None) -> dict:
        """Move selected rows from the current aisle DB to another aisle DB."""
        if self._guard_all_databases("move products"):
            return {"moved": 0, "failed": 0,
                    "errors": ["All databases is a read-only view"]}
        codes = list(codes if codes is not None else self.selected_codes())
        if not codes:
            self._log("Select at least one product row first.")
            return {"moved": 0, "failed": 0, "errors": ["No products selected"]}
        current_slug = self._current_slug()
        target_slug = idb.slugify(target_label)
        labels = sorted(self.registry.list_labels(), key=str.casefold)
        target_match = next((lbl for lbl in labels
                             if idb.slugify(lbl) == target_slug), None)
        if not target_match or target_slug == current_slug:
            msg = f"Choose another existing aisle database (not '{self.label}')."
            self._log(msg)
            return {"moved": 0, "failed": len(codes), "errors": [msg]}
        moved: list[str] = []
        errors: list[str] = []
        if self.live_mode:
            cfg = getattr(self, "_live_cfg", None)
            if cfg is None:
                msg = "Cloud settings missing for Live Mode move."
                self._log(msg)
                return {"moved": 0, "failed": len(codes), "errors": [msg]}
            cs = self.cloud_api
            for code in codes:
                row = self.db.get(code)
                if row is None:
                    errors.append(f"{code}: not found")
                    continue
                path = (f"/api/inventory/products/"
                        f"{urllib.parse.quote(code, safe='')}/move"
                        f"?db={urllib.parse.quote(current_slug, safe='')}")
                payload = {"from_db": current_slug, "to_db": target_slug,
                           "base_rev": int(row.get("rev") or 0),
                           "op_id": self._live_op_id("move")}
                try:
                    data = cs.live_request(cfg, "POST", path, payload, timeout=20)
                    prod = (data or {}).get("product")
                    if prod:
                        self._mirror_import(target_slug, prod)
                    idb.InventoryDB.delete(self.db, code, history=False)
                    moved.append(code)
                except Exception as exc:
                    errors.append(f"{code}: {exc}")
            if moved:
                self._log(f"Moved {len(moved)} product(s) from '{self.label}' "
                          f"to '{target_match}' (live).")
                self._toast(f"Moved {len(moved)} product(s) to {target_match}", "success")
            for err in errors[:6]:
                self._log(f"Move failed for {err}")
            self.refresh_list(prefer_code=moved[0] if moved else None)
            return {"moved": len(moved), "failed": len(errors), "errors": errors}
        agent = getattr(self, "cloud_agent", None)
        if agent is not None and not self.registry.exists(target_match):
            msg = f"Destination database '{target_match}' is unavailable locally."
            self._log(msg)
            return {"moved": 0, "failed": len(codes), "errors": [msg]}
        dest_db = self.registry.open(target_match)
        try:
            for code in codes:
                row = self.db.get(code)
                if row is None:
                    errors.append(f"{code}: not found")
                    continue
                try:
                    idb.move_product_to_database(self.db, dest_db, code)
                except Exception as exc:
                    errors.append(f"{code}: {exc}")
                    continue
                moved.append(code)
                if agent is not None:
                    try:
                        agent.enqueue_move(
                            current_slug, target_slug, code,
                            base_rev=int(row.get("rev") or 0))
                    except Exception as exc:
                        self._log(f"Queued cloud move failed for {code}: {exc}")
        finally:
            try:
                dest_db.close()
            except Exception:
                pass
        if moved:
            self._log(f"Moved {len(moved)} product(s) from '{self.label}' "
                      f"to '{target_match}'.")
            self._toast(f"Moved {len(moved)} product(s) to {target_match}", "success")
            self.refresh_list(prefer_code=moved[0] if moved else None)
        if errors:
            for err in errors[:6]:
                self._log(f"Move failed for {err}")
            if len(errors) > 6:
                self._log(f"… {len(errors) - 6} more move failure(s).")
        return {"moved": len(moved), "failed": len(errors), "errors": errors}

    # ------------------------------------------------------------------
    # Audit lost tags / Audit product catalog modes
    # ------------------------------------------------------------------
    def _audit_marks_for(self, db_slug: str | None = None) -> dict[str, set[str]]:
        slug = db_slug or self._current_slug()
        return self._audit_marks.setdefault(
            slug, {"scanned": set(), "new": set()})

    def _mark_audit_scan(self, code: str, is_new: bool = False,
                         db_slug: str | None = None) -> None:
        marks = self._audit_marks_for(db_slug)
        if is_new:
            marks["new"].add(code)
        else:
            marks["scanned"].add(code)

    def _audit_rows(self, db_slug: str | None = None) -> tuple[list[dict], list[dict]]:
        slug = db_slug or self._current_slug()
        marks = self._audit_marks_for(slug)
        scanned, new_set = marks["scanned"], marks["new"]
        rows = self.db.search("", limit=100000)
        new_rows = sorted(
            [r for r in rows if r["upc"] in new_set],
            key=lambda r: ((r.get("title") or r["upc"]).lower(), r["upc"]))
        missing_rows = sorted(
            [r for r in rows
             if scanned and r["upc"] not in scanned and r["upc"] not in new_set],
            key=lambda r: ((r.get("title") or r["upc"]).lower(), r["upc"]))
        return new_rows, missing_rows

    def _reset_audit_marks(self, popup=None) -> None:
        if self._guard_all_databases("run audits"):
            return
        slug = self._current_slug()
        self._audit_marks.pop(slug, None)
        selected = self.selected_code()
        self.refresh_list(prefer_code=selected)
        self._log(f"Audit marks cleared for {self.label}.")
        if popup is not None:
            try:
                popup.close()
            except Exception:
                pass

    def _clear_audit_modes(self, *, keep_lost=False, keep_product=False,
                           keep_inventory=False) -> None:
        self.audit_lost_mode = bool(keep_lost)
        self.audit_product_mode = bool(keep_product)
        self.inventory_audit_mode = bool(keep_inventory)
        popup = self._inventory_audit_popup
        if popup is not None and not self.inventory_audit_mode:
            try:
                popup.close_for_new_scan()
            except Exception:
                pass
        self.audit_lost_btn.setChecked(self.audit_lost_mode)
        self.audit_product_btn.setChecked(self.audit_product_mode)
        self.inventory_audit_btn.setChecked(self.inventory_audit_mode)
        self._update_window_title()
        self.refresh_list(prefer_code=self.selected_code())

    def toggle_audit_lost_mode(self) -> None:
        if self._guard_all_databases("run audits"):
            return
        if not self._workflow_perm("canAuditCatalog", True):
            self._log("Workflow: audit lost tags is not allowed for this account.")
            return
        new_state = not self.audit_lost_mode
        self._clear_audit_modes(keep_lost=new_state)
        if new_state:
            self._log("Audit lost tags mode ON — scan items on the shelf; known "
                      "catalog items are marked seen (quantity unchanged), "
                      "unscanned catalog items are missing tags, and unknown "
                      "UPCs are skipped (use Audit product catalog to add new items).")
        else:
            self._log("Audit lost tags mode OFF — normal scanning "
                      "(existing quantities increment).")
        self._toast("Audit lost tags mode " + ("ON" if new_state else "OFF"), "info")

    def toggle_audit_product_mode(self) -> None:
        if self._guard_all_databases("run audits"):
            return
        if not self._workflow_perm("canAuditCatalog", True):
            self._log("Workflow: audit product catalog is not allowed for this account.")
            return
        new_state = not self.audit_product_mode
        self._clear_audit_modes(keep_product=new_state)
        if new_state:
            self._log("Audit product catalog mode ON — UPCs already in the "
                      "current database are ignored (quantity unchanged); new "
                      "UPCs are added and looked up. Green = new catalog item.")
        else:
            self._log("Audit product catalog mode OFF — normal scanning "
                      "(existing quantities increment).")
        self._toast("Audit product catalog mode " + ("ON" if new_state else "OFF"), "info")

    def toggle_inventory_audit_mode(self) -> None:
        if self._guard_all_databases("run audits"):
            return
        if not self._workflow_guard("run audit inventory", "canAuditInventory"):
            return
        if not self._workflow_perm("canResetStock", True):
            self._log("Workflow: run audit inventory blocked — your account does "
                      "not have permission to reset / override stock.")
            return
        new_state = not self.inventory_audit_mode
        self._clear_audit_modes(keep_inventory=new_state)
        if new_state:
            self._log("Audit inventory mode ON — scanning an item in the "
                      "current database opens the Override stock count "
                      "dialog; review the counted total and Confirm override "
                      "(nothing saves on Enter alone or automatically). "
                      "Spoilage Tracker stock reconciles automatically; the "
                      "Spoilage check fallback appears only if the store is unavailable.")
        else:
            self._log("Audit inventory mode OFF — normal scanning.")
        self._toast("Audit inventory mode " + ("ON" if new_state else "OFF"), "info")

    def show_audit_anomalies(self):
        if self._guard_all_databases("run audits"):
            return None
        new_rows, missing_rows = self._audit_rows()
        dlg = AuditAnomaliesDialog(self, self, new_rows, missing_rows)
        self._anomalies_dialog = dlg
        dlg.setModal(True)
        dlg.show()
        return dlg

    # ------------------------------------------------------------------
    # Audit inventory: spoilage dated stock + override dialog
    # ------------------------------------------------------------------
    def _spoilage_stock_for(self, code: str) -> dict:
        out = {"ok": False, "available": False, "upc": str(code or ""),
               "shelf": 0, "backstock": 0, "total": 0, "lots": 0,
               "error": "spoilage database not configured"}
        if not self.spoilage_db_path:
            return out
        try:
            return spoilage_bridge.spoilage_stock_for(code, self.spoilage_db_path)
        except Exception as exc:
            out["error"] = str(exc)
            return out

    def _reconcile_spoilage_stock(self, code: str, shelf=None, backstock=None,
                                  total=None, create: bool = False,
                                  source_db: str | None = None) -> dict:
        """Mirror a Barcode Inventory stock change into local Spoilage lots."""
        out = {"ok": False, "changed": False, "skipped": True,
               "error": "spoilage database not configured"}
        if not self.spoilage_db_path:
            return out
        row = {}
        try:
            row = self.db.get(code) or {}
        except Exception:
            row = {}
        if shelf is None:
            shelf = int(row.get("shelf_stock") or 0)
        if backstock is None:
            backstock = int(row.get("back_stock") or 0)
        if total is None:
            total = int(row.get("quantity_on_hand") or 0)
        try:
            res = spoilage_bridge.apply_inventory_override(
                code, int(shelf or 0), int(backstock or 0),
                source_db=self.label if source_db is None else str(source_db),
                store_path=self.spoilage_db_path,
                create=bool(create))
        except Exception as exc:
            return {"ok": False, "changed": False, "skipped": False,
                    "error": str(exc)}
        if res.get("ok") and res.get("changed"):
            self._log(
                f"{code}: Spoilage Tracker stock synced — Shelf "
                f"{res.get('shelf', 0)} · Backstock {res.get('backstock', 0)} "
                f"· Total {res.get('total', total)} units")
        elif res.get("ok") is False and res.get("error"):
            self._log(f"{code}: could not sync Spoilage Tracker stock: {res['error']}")
        return res

    def _mirror_spoilage_after_stock_change(self, code: str) -> dict:
        """Keep tracked Spoilage lots aligned after an inventory stock edit."""
        return self._reconcile_spoilage_stock(code, create=False)

    def _reconcile_spoilage_after_stock_changes(self, codes: list[str]) -> dict:
        """Mirror a bulk inventory quantity change; skips untracked UPCs."""
        out = {"ok": False, "changed": False, "skipped": True,
               "error": "spoilage database not configured"}
        if not self.spoilage_db_path or not codes:
            return out
        rows = []
        for code in codes:
            try:
                row = self.db.get(code)
            except Exception:
                row = None
            if row:
                rows.append((code, int(row.get("shelf_stock") or 0),
                             int(row.get("back_stock") or 0), self.label))
        if not rows:
            return out
        try:
            res = spoilage_bridge.apply_inventory_overrides_many(
                rows, source_db=self.label, store_path=self.spoilage_db_path,
                create=False)
        except Exception as exc:
            return {"ok": False, "changed": False, "skipped": False,
                    "error": str(exc)}
        if res.get("ok") and res.get("changed"):
            tracked = int(res.get("tracked") or 0)
            self._log(
                f"Spoilage Tracker stock synced for tracked products — "
                f"{int(res.get('updated') or 0) + int(res.get('created') or 0)} "
                f"lot change(s) across {tracked} tracked UPC(s)")
        return res

    def open_spoilage_check(self, code: str, shelf: int, backstock: int,
                            total: int):
        """Build the deep link/args and hand them to the pluggable callback."""
        args = spoilage_check_args(code, shelf, backstock, total)
        link = build_spoilage_check_link(
            self.spoilage_base_url, code, shelf, backstock, total)
        info = {"code": str(code), "shelf": int(shelf), "backstock": int(backstock),
                "total": int(total), "link": link, "args": args}
        if self.open_link_callback is not None:
            try:
                result = self.open_link_callback(link, info)
            except Exception as exc:
                ok, msg = False, str(exc)
            else:
                if isinstance(result, tuple) and len(result) == 2:
                    ok, msg = bool(result[0]), str(result[1])
                elif result is False:
                    ok, msg = False, "Spoilage check was cancelled."
                else:
                    ok, msg = True, f"opened Spoilage check for {code}"
        else:
            ok, msg = True, f"opened Spoilage check for {code} ({link})"
        if ok:
            self._log(f"{code}: opened Spoilage Tracker inventory check "
                      f"(Shelf {shelf} · Backstock {backstock} · Total {total}) "
                      f"— {link}")
        else:
            self._log(f"{code}: could not open Spoilage Tracker check: {msg}")
        self._last_spoilage_link = {"link": link, "info": info, "ok": ok, "message": msg}
        return ok, msg

    def _open_inventory_audit_popup(self, code: str, existing: dict):
        popup = self._inventory_audit_popup
        if popup is not None:
            try:
                popup.close_for_new_scan()
            except Exception:
                pass
            existing = self.db.get(code) or existing
        try:
            spoilage = self._spoilage_stock_for(code)
            dlg = InventoryAuditDialog(self, code, existing, spoilage=spoilage)
            self._inventory_audit_popup = dlg
            dlg.setModal(True)
            dlg.show()
            return dlg
        except Exception as exc:
            self._inventory_audit_popup = None
            self._log(f"{code}: could not open audit inventory popup: {exc}")
            return None

    # ------------------------------------------------------------------
    # Product details / manual add
    # ------------------------------------------------------------------
    def _save_product(self, upc: str, fields: dict, base_fields: dict | None = None):
        if self._guard_all_databases("edit products"):
            return False, ("All databases is a read-only view — choose one "
                           "database to edit products.")
        if not self._workflow_write_ok("edit products"):
            return False, "Your workflow role only has read access to this aisle."
        before = self.db.get(upc)
        if before is None:
            return False, "This product is no longer in the database."
        stock_keys = {"quantity_on_hand", "shelf_stock", "back_stock"}
        meta_fields = [key for key in fields if key not in stock_keys]
        if meta_fields and not self._workflow_perm("canEditProductMetadata", True):
            return False, ("Your account does not have permission to edit product "
                           "details (metadata).")
        if any(key in stock_keys for key in fields):
            if not (self._workflow_perm("canWriteInventory", True)
                    or self._workflow_perm("canAmendInventory", True)
                    or self._workflow_perm("canResetStock", True)):
                return False, "Your account does not have permission to edit inventory stock."
            for key in stock_keys:
                if key not in fields:
                    continue
                old_val = int(before.get(key) or 0)
                new_val = int(fields.get(key) or 0)
                if new_val < old_val and not self._workflow_perm("canRemoveStock", True):
                    return False, "Your account does not have permission to remove stock."
                if key == "quantity_on_hand" and new_val == 0 and old_val != 0 \
                        and not self._workflow_perm("canResetStock", True):
                    return False, "Your account does not have permission to reset stock."
        category = fields.get("category", "")
        if category and category not in self.category_reg.list_categories():
            return False, "Choose a category from the preset list."
        try:
            row = self.db.update_fields(upc, fields, base_fields=base_fields)
        except ValueError as exc:
            return False, str(exc)
        if row is None:
            return False, "This product is no longer in the database."
        changed = [key for key in fields if before.get(key) != row.get(key)]
        if changed:
            self._log(f"Updated product {upc}: {', '.join(changed)}")
            self._toast(f"Saved product {upc}", "success")
            if any(k in changed for k in ("quantity_on_hand", "shelf_stock", "back_stock")):
                self._mirror_spoilage_after_stock_change(upc)
        else:
            self._log(f"Saved product {upc} (no changes)")
        self.refresh_list(prefer_code=upc)
        return True, row

    def build_details_dialog(self, code: str):
        if self._guard_all_databases("edit products"):
            return None
        row = self.db.get(code)
        if not row:
            return None
        return ProductDetailsDialog(
            self, row, on_refresh=self.refresh_code, on_save=self._save_product,
            on_delete=self._delete_product_from_dialog,
            categories=self.category_reg.list_categories(),
            open_url=self._handle_open_url,
            fetch_image=self._fetch_image)

    def show_details(self, code: str):
        if self._guard_all_databases("edit products"):
            return None
        if not self._workflow_write_ok("edit products"):
            return None
        dlg = self.build_details_dialog(code)
        if dlg is None:
            return None
        # Non-modal like Tk's DetailPopover: keep scanning/selecting while open.
        dlg.setModal(False)
        dialogs = [d for d in getattr(self, "_details_dialogs", [])
                   if _alive_dialog(d) and d is not dlg]
        dialogs.append(dlg)
        self._details_dialogs = dialogs

        def _finished(_result=None, d=dlg):
            self._details_dialogs = [x for x in getattr(self, "_details_dialogs", [])
                                     if x is not d and _alive_dialog(x)]

        dlg.finished.connect(_finished)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    def show_selected_details(self) -> None:
        if self._guard_all_databases("edit products"):
            return
        if not self._workflow_write_ok("edit products"):
            return
        code = self.selected_code()
        if code:
            self.show_details(code)

    def manual_add_product(self, rec: dict):
        if self._guard_all_databases("add products"):
            return False, ("All databases is a read-only view — choose one "
                           "database to add products.")
        if not self._workflow_write_ok("add products"):
            return False, "Your workflow role only has read access to this aisle."
        if not self._workflow_perm("canCreateProducts", True):
            return False, "Your account does not have permission to create new products."
        upc = idb.normalize_code(str((rec or {}).get("upc") or ""))
        if not upc:
            return False, "Enter a UPC/EAN first."
        if not upc.isdigit():
            return False, "UPC/EAN must be digits."
        if not idb.is_valid_gtin(upc):
            self._log(f"{upc}: warning — GTIN check digit failed "
                      f"(possible mis-scan); recording anyway")
        if self.db.get(upc) is not None:
            return False, f"UPC {upc} is already in '{self.label}'."
        title = str(rec.get("title") or "").strip()
        info: dict = {"lookup_status": "found" if title else "not_found"}
        for key in ("title", "brand", "vendor", "description", "category", "size"):
            val = str(rec.get(key) or "").strip()
            if val:
                info[key] = val
        for key in ("srp", "cost"):
            val = rec.get(key)
            if val not in (None, ""):
                info[key] = float(val)
        qty = int(rec.get("quantity_on_hand") or 0)
        rec_row = self.db.record_scan(upc, info, [], qty)
        fields: dict = {
            "quantity_on_hand": qty,
            "shelf_stock": qty if rec.get("shelf_stock") is None else int(rec["shelf_stock"]),
            "back_stock": 0 if rec.get("back_stock") is None else int(rec["back_stock"]),
            "discontinued": rec.get("discontinued", 0),
            "manually_populated": rec.get("manually_populated", 0),
        }
        for key in ("vendor", "srp", "cost", "description"):
            if rec.get(key) is not None:
                fields[key] = rec[key]
        try:
            row = self.db.update_fields(upc, fields) or rec_row
        except ValueError as exc:
            return False, str(exc)
        self._mirror_spoilage_after_stock_change(upc)
        self._log(f"Added product {upc} manually in {self.label} (qty {qty})")
        self.refresh_list(prefer_code=upc)
        return True, row

    def _open_manual_add(self, initial_upc=None):
        if self._guard_all_databases("add products"):
            return None
        if not self._workflow_write_ok("add products"):
            return None
        if not self._workflow_perm("canCreateProducts", True):
            self._log("Workflow: add products blocked — your account does not "
                      "have permission to create products.")
            return None
        raw_code = initial_upc if initial_upc is not None else self.scan_entry.text()
        dlg = ManualAddDialog(
            self, categories=self.category_reg.list_categories(),
            initial_upc=idb.normalize_code(raw_code),
            on_submit=self.manual_add_product)
        self._manual_add_dialog = dlg
        dlg.setModal(True)
        dlg.show()
        return dlg

    def quick_add_product_to_label(self, upc, label):
        """Add a placeholder product to one chosen database and queue its online lookup."""
        if self._guard_all_databases("add products"):
            return False, "Choose one database first."
        if not self._workflow_perm("canCreateProducts", True) or not self._workflow_perm("canWriteInventory", True):
            return False, "Your account does not have permission to create new products."
        code = idb.normalize_code(str(upc or ""))
        if not code or not code.isdigit():
            return False, "Invalid UPC/EAN."
        target = idb.display_label(idb.slugify(str(label or "")))
        allowed = self._workflow_allowed_labels(self.registry.list_labels())
        if target not in allowed:
            return False, "Choose an aisle database you can access."
        if self._workflow_access_label(target) not in ("write", "manage"):
            return False, f"You only have read access to '{target}'."
        if idb.slugify(target) != idb.slugify(self.label):
            self._switch_db(target)
        if idb.slugify(target) != idb.slugify(self.label):
            return False, f"Could not switch to '{target}'."
        if not self._workflow_write_ok("add products", target):
            return False, f"You do not have write access to '{target}'."
        existing = self.db.get(code)
        if existing is not None:
            self.refresh_list(prefer_code=code)
            try:
                self.select_row(code)
            except Exception:
                pass
            return False, f"UPC {code} is already in '{self.label}'."
        rec = self.db.record_scan(code, {"lookup_status": "not_found"}, [], 0)
        try:
            self._mirror_spoilage_after_stock_change(code)
        except Exception:
            pass
        reveal = getattr(self, "_quick_add_reveal", None)
        if reveal is None:
            reveal = set()
            self._quick_add_reveal = reveal
        reveal.add(f"{self._current_slug()}::{code}")
        self._queue_refresh(code, log=True)
        self._log(f"Quick add: added product {code} to '{self.label}' — queued for automatic lookup.")
        self._toast(f"Added product {code} to {self.label}", "success")
        self.refresh_list(prefer_code=code)
        try:
            self.select_row(code)
        except Exception:
            pass
        return True, self.db.get(code) or rec

    def open_quick_add_for_upc(self, upc):
        """Unknown-product handoff: choose database -> confirm -> add -> stay on that DB."""
        code = idb.normalize_code(str(upc or ""))
        if not code:
            return None
        if self._guard_all_databases("add products"):
            return None
        if not self._workflow_perm("canCreateProducts", True) or not self._workflow_perm("canWriteInventory", True):
            self._log("Workflow: quick add blocked — your account does not have permission to create products.")
            self._toast("Your account cannot create new products", "error")
            return None
        labels = [lbl for lbl in sorted(self._workflow_allowed_labels(self.registry.list_labels()),
                                        key=str.casefold)
                  if self._workflow_access_label(lbl) in ("write", "manage")]
        if not labels:
            self._log("Workflow: quick add blocked — no writable aisle databases available.")
            return None
        dlg = QuickAddProductDialog(self, code, labels)
        self._quick_add_dialog = dlg
        dlg.setModal(True)
        result = dlg.exec()
        chosen = getattr(dlg, "result", None)
        if not result or not chosen:
            return None
        ok, msg = self.quick_add_product_to_label(code, chosen)
        if not ok:
            self._log(msg)
            self._toast(msg, "error")
            return None
        return msg

    def open_add_product_prefilled(self, upc):
        """Back-compat alias for the unknown-product deep link (now streamlined)."""
        return self.open_quick_add_for_upc(upc)

    # ------------------------------------------------------------------
    # Undo history
    # ------------------------------------------------------------------
    def _show_undo_history(self):
        if self._guard_all_databases("use Undo changes"):
            return None
        if not self._workflow_guard("undo changes", "canWriteInventory"):
            return None
        dlg = UndoHistoryDialog(self, self.db, on_undone=self._after_undo_history)
        self._undo_dialog = dlg
        dlg.setModal(True)
        dlg.show()
        return dlg

    def _after_undo_history(self, ok: bool, message: str) -> None:
        self._log(message)
        if ok:
            self.refresh_list()
            self._update_queue_status()
            if self.spoilage_db_path:
                try:
                    codes = [str(r.get("upc") or "") for r in self.db.all_products()
                             if r.get("upc")]
                    if codes:
                        self._reconcile_spoilage_after_stock_changes(codes)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def _export_rows_and_stem(self, kind: str):
        if self._is_all_databases():
            rows = [{k: v for k, v in r.items() if not k.startswith("_")}
                    for r in (self._all_rows or self._collect_all_database_rows())]
            return rows, "all-databases", "Nothing to export - all databases are empty."
        rows = self.db.all_products()
        stem = idb.slugify(self.label) or "inventory"
        return rows, stem, "Nothing to export - database is empty."

    def _export_ui(self, kind: str) -> None:
        if not self._workflow_perm("canExport", True):
            self._log("Workflow: export is not allowed for this account.")
            return
        rows, stem, empty_msg = self._export_rows_and_stem(kind)
        if not rows:
            self._log(empty_msg)
            return
        initial = str(Path(self.db_path).parent / f"{stem}.{kind}")
        path, _filter = QFileDialog.getSaveFileName(
            self, f"Export inventory as {kind.upper()}", initial,
            f"{kind.upper()} file (*.{kind})")
        if not path:
            return
        self.export_to(path, kind)

    def export_to(self, path, kind: str) -> int:
        if not self._workflow_perm("canExport", True):
            self._log("Workflow: export is not allowed for this account.")
            return 0
        kind = (kind or "").lower()
        rows, _stem, empty_msg = self._export_rows_and_stem(kind)
        if not rows:
            self._log(empty_msg)
            return 0
        count = self._write_export_rows(path, kind, rows)
        self._log(f"Exported {count} products to {path}")
        return count

    # ------------------------------------------------------------------
    # Data quality (minimal functional subset)
    # ------------------------------------------------------------------
    def collect_all_database_rows(self) -> list[dict]:
        rows: list[dict] = []
        labels = {idb.slugify(lbl): lbl for lbl in sorted(self.registry.list_labels(), key=str.casefold)}
        labels.setdefault(self._current_slug(), self.label)
        for label in sorted(self.registry.list_labels(), key=str.casefold):
            slug = idb.slugify(label)
            if slug == self._current_slug():
                db = self.db
                close_after = False
            else:
                db = self.registry.open(label)
                close_after = True
            try:
                for raw in db.all_products():
                    row = dict(raw)
                    row["_db_slug"] = slug
                    row["_db_label"] = label
                    row["db_slug"] = slug
                    row["db_label"] = label
                    rows.append(row)
            finally:
                if close_after:
                    db.close()
        return rows

    def data_quality_report(self) -> dict:
        rows = self.collect_all_database_rows()
        labels = {idb.slugify(lbl): lbl for lbl in sorted(self.registry.list_labels(), key=str.casefold)}
        labels.setdefault(self._current_slug(), self.label)
        return dq.analyze_products(rows, labels)

    def data_quality_cross_aisle_proposals(self) -> list[dict]:
        rows = self.collect_all_database_rows()
        labels = {idb.slugify(lbl): lbl for lbl in sorted(self.registry.list_labels(), key=str.casefold)}
        labels.setdefault(self._current_slug(), self.label)
        return dq.build_cross_aisle_preview(
            rows, labels=labels,
            allowed_categories=self.category_reg.list_categories())

    def apply_data_quality_proposals(self, proposals, allowed_categories=None) -> dict:
        """Fill only still-empty fields on each target row; never overwrites."""
        applied_rows = 0
        applied_fields = 0
        skipped = 0
        errors: list[str] = []
        handles: dict[str, tuple] = {}
        current_slug = self._current_slug()
        current_dirty = False
        try:
            for prop in proposals or []:
                slug = str(prop.get("db_slug") or prop.get("_db_slug") or "").strip()
                upc = str(prop.get("upc") or "").strip()
                if not slug or not upc:
                    skipped += 1
                    continue
                if slug in handles:
                    db, is_current = handles[slug]
                else:
                    if slug == current_slug:
                        db, is_current = self.db, True
                    else:
                        label_txt = next(
                            (lbl for lbl in sorted(self.registry.list_labels(), key=str.casefold)
                             if idb.slugify(lbl) == slug),
                            idb.display_label(slug))
                        if not self.registry.exists(label_txt):
                            errors.append(f"{slug}: database not found")
                            skipped += 1
                            continue
                        db, is_current = self.registry.open(label_txt), False
                    handles[slug] = (db, is_current)
                row = db.get(upc)
                if row is None:
                    skipped += 1
                    continue
                fields = dq.recheck_proposal(
                    row, prop.get("fields") or prop.get("fields_to_fill") or {},
                    allowed_categories)
                if not fields:
                    skipped += 1
                    continue
                before = {k: row.get(k) for k in fields}
                try:
                    updated = db.update_fields(upc, fields)
                    if updated is None:
                        skipped += 1
                        continue
                    if not is_current and getattr(self, "cloud_agent", None) is not None:
                        agent = self.cloud_agent
                        try:
                            agent.enqueue_edit(slug, upc, fields, base_fields=before)
                        except Exception as exc:
                            errors.append(f"{upc}: queued cloud edit failed: {exc}")
                    applied_rows += 1
                    applied_fields += len(fields)
                    if is_current:
                        current_dirty = True
                except Exception as exc:
                    errors.append(f"{upc}: {exc}")
        finally:
            for _slug, (db, is_current) in handles.items():
                if not is_current:
                    try:
                        db.close()
                    except Exception:
                        pass
        if applied_rows:
            self._log(
                f"Data quality enrichment: filled {applied_fields} empty field(s) on "
                f"{applied_rows} product(s); skipped {skipped} existing/stale row(s).")
        if current_dirty:
            self.refresh_list()
        return {"applied_rows": applied_rows, "applied_fields": applied_fields,
                "skipped": skipped, "errors": errors}

    def open_data_quality_product(self, db_slug: str, upc: str):
        if self._is_all_databases():
            self._all_databases_mode = False
            self._all_rows = []
            self._set_all_databases_controls(False)
            if hasattr(self, "header_db_label"):
                self.header_db_label.setText(self.label)
            self._refresh_db_choices()
            self._update_window_title()
            self._update_queue_status()
        target_label = next(
            (lbl for lbl in sorted(self.registry.list_labels(), key=str.casefold)
             if idb.slugify(lbl) == db_slug),
            idb.display_label(db_slug))
        if idb.slugify(self.label) != db_slug and self.registry.exists(target_label):
            self._switch_db(target_label)
        self.refresh_list(prefer_code=upc)
        row = self.db.get(upc)
        if row is not None:
            self._log(f"Opened product {upc} in '{self.label}'.")
        return row

    def _show_data_quality(self):
        if self._guard_all_databases("use Data quality tools"):
            return None
        if self.live_mode:
            self._log("Data quality tools are unavailable in Live Mode — exit "
                      "Live Mode to use them locally (or use the web app).")
            return None
        dlg = open_data_quality_dialog(
            self, self, url_opener=self._handle_open_url)
        self._data_quality_dialog = dlg
        return dlg

    # ------------------------------------------------------------------
    # Wired tools (price batches / category changes / CoPOS / categories)
    # ------------------------------------------------------------------
    def _tool_handler(self, key: str):
        return {
            "price_batches": self._open_price_batches_ui,
            "category_changes": self._open_category_changes_ui,
            "copos_populate": self._open_copos_populate,
            "manage_categories": self._manage_categories_ui,
        }[key]

    @staticmethod
    def _tool_tooltip(key: str) -> str:
        return {
            "price_batches": "Staged SRP/Cost price batches (manager/admin)",
            "category_changes": "Category parity & approval requests",
            "copos_populate": "Preview CoPOS item fields and apply changes",
            "manage_categories": "Rename or delete categories across databases",
        }.get(key, "")

    def _open_price_batches_ui(self, **kwargs):
        existing = self._price_batches_window
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    refresh = getattr(existing, "refresh_all", None)
                    if callable(refresh):
                        refresh()
                    return existing
            except Exception:
                pass
        client = kwargs.get("client") if "client" in kwargs else self.workflow_client
        identity = (kwargs.get("identity") if "identity" in kwargs
                    else self.workflow_identity)
        on_identity = (kwargs.get("on_identity") if "on_identity" in kwargs
                       else self._on_workflow_identity)
        win = open_price_batches_window(
            self, app=self, client=client or self.workflow_client,
            identity=identity, on_identity=on_identity)
        self._price_batches_window = win
        return win

    def _open_category_changes_ui(self, **kwargs):
        existing = self._category_changes_window
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    refresh = getattr(existing, "refresh_all", None)
                    if callable(refresh):
                        refresh()
                    return existing
            except Exception:
                pass
        client = kwargs.get("client") if "client" in kwargs else self.workflow_client
        identity = (kwargs.get("identity") if "identity" in kwargs
                    else self.workflow_identity)
        on_identity = (kwargs.get("on_identity") if "on_identity" in kwargs
                       else self._on_workflow_identity)
        win = open_category_changes_window(
            self, app=self, client=client or self.workflow_client,
            identity=identity, on_identity=on_identity)
        self._category_changes_window = win
        return win

    def _open_copos_populate(self):
        if self._guard_all_databases("use Populate from CoPOS"):
            return None
        if not self._workflow_write_ok("populate from CoPOS"):
            return None
        if not self._workflow_perm("canImportData", True):
            self._log("Workflow: populate from CoPOS blocked — your account does "
                      "not have permission to import/populate data.")
            return None
        return open_copos_populate_dialog(self, copos_db=self.copos_db_path)

    def _handle_open_url(self, url):
        """Open an external URL via injected callback or the system browser.

        Product image / GS1 links and data-quality GS1 Verified links must
        never invoke the spoilage-check deep-link callback; that callback is
        reserved for ``open_spoilage_check``.
        """
        if callable(self.open_url_callback):
            try:
                return self.open_url_callback(url)
            except Exception:
                pass
        return QDesktopServices.openUrl(QUrl(str(url)))

    # Backward-compatible names (delegate to the wired tools; no stub log).
    def stub_price_batches(self):
        return self._open_price_batches_ui()

    def stub_category_changes(self):
        return self._open_category_changes_ui()

    def stub_copos_populate(self):
        return self._open_copos_populate()

    def stub_manage_categories(self):
        return self._manage_categories_ui()

    # ------------------------------------------------------------------
    # Close hooks
    # ------------------------------------------------------------------
    def _shutdown_lookup_queue(self) -> None:
        try:
            self._lookup_poll_timer.stop()
        except Exception:
            pass
        for jobs in list(self._pending_jobs.values()):
            for job in jobs.values():
                if isinstance(job, dict):
                    job["cancelled"] = True
        self._pending_jobs.clear()
        try:
            while True:
                self._lookup_queue.get_nowait()
        except queue.Empty:
            pass
        try:
            self._lookup_queue.put(None)
        except Exception:
            pass
        worker = self._lookup_worker
        if worker is not None:
            try:
                if worker.is_alive():
                    worker.join(timeout=1.0)
            except Exception:
                pass

    def prepare_close(self) -> None:
        if self._db_closed:
            return
        self._db_closed = True
        try:
            self._live_refresh_timer.stop()
        except Exception:
            pass
        self._shutdown_lookup_queue()
        self._stop_cloud_agent()
        try:
            self.db.close()
        except Exception:
            pass
        self._exit_cloud_merge()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        app = QApplication.instance()
        if app is not None and hasattr(self, "scan_filter"):
            try:
                app.removeEventFilter(self.scan_filter)
            except Exception:
                pass
        self.prepare_close()
        super().closeEvent(event)


# slugify is used in database_stats; alias imported upstream helper
slugify = idb.slugify


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Barcode Inventory scanner (PySide6 port)")
    parser.add_argument("--db", default=None,
                        help="single aisle SQLite database file path")
    parser.add_argument("--databases-dir", default=None,
                        help="labeled database registry directory "
                             "(default: databases/ next to the scripts)")
    parser.add_argument("--label", default=None,
                        help="labeled database to open (e.g. an aisle)")
    parser.add_argument("--add-upc", default=None, metavar="UPC",
                        help="deep-link: open the manual add-product dialog "
                             "prefilled with this UPC/EAN")
    parser.add_argument("--spoilage-db", default=None,
                        help="optional local Spoilage Tracker SQLite store for "
                             "audit inventory dated-stock comparison")
    parser.add_argument("--copos-db", default=None,
                        help="optional CoPOS sim SQLite store for Populate from CoPOS")
    parser.add_argument("--offline", dest="offline", action="store_true",
                        default=False,
                        help="force offline mode (no network lookups); "
                             "online lookup is the default")
    parser.add_argument("--online", dest="online", action="store_true",
                        default=False,
                        help="use the upstream online lookup chain "
                             "(default; kept for compatibility)")
    parser.add_argument("--workflow-session", default=None,
                        help="workflow session cache file path "
                             "(default: workflow-session.json next to the scripts)")
    parser.add_argument("--cloud-config", default=None,
                        help="cloud sync config file path "
                             "(default: cloud-sync.json next to the scripts)")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    apply_theme(app)

    offline = bool(args.offline) and not args.online
    provider = offline_lookup_provider if offline else online_lookup_provider

    default_dir = idb.DatabaseRegistry().base_dir
    databases_dir = Path(args.databases_dir) if args.databases_dir else default_dir

    window = InventoryMainWindow(
        db_path=args.db,
        databases_dir=databases_dir,
        label=args.label,
        spoilage_db_path=(args.spoilage_db or str(
            spoilage_bridge.default_spoilage_store_path())),
        lookup_provider=provider,
        offline=offline,
        open_link_callback=default_spoilage_link_callback,
        copos_db_path=args.copos_db,
        fetch_image=(None if offline else default_fetch_image),
        workflow_state_path=args.workflow_session,
        cloud_config_path=args.cloud_config,
    )
    window.show()
    if args.add_upc:
        QTimer.singleShot(200, lambda: window.open_add_product_prefilled(args.add_upc))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
