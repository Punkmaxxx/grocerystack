#!/usr/bin/env python3
"""PySide6 desktop application for the Spoilage Tracker.

Reuses the real data layer from ``../spoilage-tracker`` (``spoilage_db``,
``inventory_parity``) and mirrors the shipping Tk app's dialogs/workflows:

    • Delivery check-in (scan UPC → date + shelf stock + backstock → save)
    • Inventory check wizard (location → total → date lots → confirm)
    • Throw away, edit, delete, details (merged shelf/backstock lots + note)
    • Quick admin stock audit, undo history (last edits), expiring report
    • Export CSV / JSON, reference database filter, search, sortable table
    • Absolute stock parity mirror onto the reference Barcode Inventory DB
    • Cloud sync (D1/GitHub), scheduled report email (Brevo/SMTP) and shared
      multi-user workflow UI (identity, inbox, tasks, activity, users, log)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import threading
import time
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
for _p in (str(HERE), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from tracker_bridge import TRACKER_DIR, ip, sd, sm, ss, wc

import inventory_link

from dialogs import (
    DiagnosticsDialog,
    EntryDetailsDialog,
    ExpiryDialog,
    InventoryCheckDialog,
    RecipientsDialog,
    ReportDialog,
    StockAuditDialog,
    TextReportDialog,
    ThrowawayDialog,
    TrashDialog,
    UndoHistoryDialog,
)
from dashboard import SpoilageDashboard, build_dashboard_data
from suiteqt.preferences import Preferences, SettingsDialog
from suiteqt.widgets import (
    ActivityLog,
    StatusPillDelegate,
    add_menu_action,
    button,
    menu_button,
)
from suiteqt.workers import start_worker
from suiteqt.tableview import (
    ColumnController,
    enable_frozen_first_column,
    install_table_copy,
    notify,
)
from suiteqt.widgets import StatusPillDelegate
from models import (
    COL_INDEX,
    COLUMNS,
    EXPIRY_PILL_COLORS,
    ExpiryTableModel,
    format_logged,
    shelfback_text,
    sort_rows,
)
from suiteqt.scan import ScannerBurstFilter
from suiteqt.prefs import WindowState, ui_settings
from suiteqt.shortcuts import add_shortcut, install_search_shortcuts, shortcut_help_text
from suiteqt.theme import PAL, apply_table_font, apply_theme
from suiteqt.workflow_ui import open_workflow_window


class SpoilageMainWindow(QMainWindow):
    """Expiration-date & incoming-stock log — PySide6 implementation."""

    def __init__(self, store_path=None, reference_dir=None, parity: bool = True,
                 deeplink: dict | None = None, mail_config_path=None,
                 sync_config_path=None, workflow_session_path=None,
                 auto_timer: bool = True):
        super().__init__()
        self._prefs = ui_settings()
        self.preferences = Preferences(self._prefs)
        self.store = sd.SpoilageStore(store_path)
        self.catalog = sd.ReferenceCatalog(reference_dir)
        self.parity_enabled = bool(parity)
        if mail_config_path is not None:
            self.mail_config_path = Path(mail_config_path)
        elif os.environ.get("SPOILAGE_MAIL_CONFIG"):
            self.mail_config_path = Path(os.environ["SPOILAGE_MAIL_CONFIG"]).expanduser()
        else:
            self.mail_config_path = Path(sm.DEFAULT_MAIL_CONFIG)
        if sync_config_path is not None:
            self.sync_config_path = Path(sync_config_path)
        elif os.environ.get("SPOILAGE_SYNC_CONFIG"):
            self.sync_config_path = Path(os.environ["SPOILAGE_SYNC_CONFIG"]).expanduser()
        else:
            self.sync_config_path = Path(ss.DEFAULT_SYNC_CONFIG)
        if workflow_session_path is not None:
            self.workflow_session_path = Path(workflow_session_path)
        elif os.environ.get("WORKFLOW_SESSION_PATH"):
            self.workflow_session_path = Path(os.environ["WORKFLOW_SESSION_PATH"]).expanduser()
        else:
            self.workflow_session_path = Path(TRACKER_DIR) / "workflow-session.json"
        self._workers: list = []
        self._email_busy = False
        self._sync_busy = False
        self._shutting_down = False
        self._last_email_attempt = 0.0
        self._last_sync_attempt = 0.0
        self._last_cloud_pull_attempt = 0.0
        self._sync_fail_logged = False
        self._auto_timer_enabled = bool(auto_timer)
        self._tick_timer = None
        # injectable for tests (real upstream helpers by default)
        self._email_send = sm.send_report_email
        self._cloud_sync_fn = ss.cloud_sync_now
        self._github_sync_fn = ss.sync_now
        self._load_mail_config = lambda: sm.load_mail_config(path=self.mail_config_path)
        self._load_sync_config = lambda: ss.load_sync_config(path=self.sync_config_path)
        self._fetch_report_settings_cloud = lambda config=None, timeout=10: (
            ss.fetch_report_settings_cloud(config=config, timeout=timeout))
        self._save_report_settings_cloud = lambda emails, send_time, frequency, config=None, timeout=10: (
            ss.save_report_settings_cloud(emails, send_time, frequency,
                                          config=config, timeout=timeout))
        self._mark_report_sent_cloud = lambda config=None, timeout=8: (
            ss.mark_report_sent_cloud(config=config, timeout=timeout))

        self.workflow_client = wc.WorkflowClient(repo_dir=TRACKER_DIR,
                                                 state_path=self.workflow_session_path)
        self.workflow_window = None
        self.workflow_identity = None
        try:
            self.workflow_client._load_state()
            self.workflow_identity = self.workflow_client.identity
        except Exception:
            self.workflow_identity = None

        self._buf: list[str] = []
        self._times: list[float] = []
        self._last_scan = ("", 0.0)
        self.modal_open = False
        self.scan_mode = "delivery"
        self._sort_col = "expires"
        self._sort_desc = False
        self.display_rows: list[dict] = []
        self.current_group: dict | None = None
        self._columns_sized = False
        self._dashboard_day_filter: str | None = None
        self._dashboard_red_flag_only = False

        self.setWindowTitle(f"{sd.APP_NAME} — Expiration log")
        self.resize(1200, 860)
        self.setMinimumSize(1020, 700)

        self._build_ui()
        self._window_state = WindowState(self, "spoilage", settings=self._prefs)
        activity_log = getattr(self, "activity_log", None)
        if activity_log is not None:
            activity_log.collapsedChanged.connect(
                lambda collapsed: self._window_state.set_value(
                    "log_collapsed", bool(collapsed)))
            activity_log.set_collapsed(
                bool(self._window_state.value("log_collapsed", False, type=bool)),
                emit=False)
        self._refresh_source_choices()
        saved_source = self._window_state.value("source")
        if saved_source and self.source_combo.findText(str(saved_source)) >= 0:
            self.source_combo.blockSignals(True)
            self.source_combo.setCurrentText(str(saved_source))
            self.source_combo.blockSignals(False)
        else:
            default_aisle = str(self.preferences.get("default_aisle") or "")
            if default_aisle and self.source_combo.findText(default_aisle) >= 0:
                self.source_combo.blockSignals(True)
                self.source_combo.setCurrentText(default_aisle)
                self.source_combo.blockSignals(False)
        saved_search = str(self._window_state.value("search", "") or "")
        if saved_search:
            self.search_edit.blockSignals(True)
            self.search_edit.setText(saved_search)
            self.search_edit.blockSignals(False)
        saved_filters = str(self._window_state.value("quick_filters", "") or "")
        for key in saved_filters.split(","):
            chip = self.filter_chips.get(key)
            if chip is not None:
                chip.blockSignals(True)
                chip.setChecked(True)
                chip.blockSignals(False)
        self._sync_thrown_controls()
        saved_sort = self._window_state.value("sort_col")
        if saved_sort and str(saved_sort) in COL_INDEX:
            self._sort_col = str(saved_sort)
            self._sort_desc = bool(self._window_state.value(
                "sort_desc", False, type=bool))
        self._apply_workflow_permissions()
        self.refresh_list()
        self._install_shortcuts()

        self.key_filter = ScannerBurstFilter(
            on_scan=lambda code: (self._handle_code(code)
                                  if not self._already_handled(code) else None),
            is_blocked=lambda: self.modal_open,
            parent=self,
        )
        QApplication.instance().installEventFilter(self.key_filter)
        self._buf, self._times = [], []  # legacy attrs referenced by dialog cleanup blocks

        labels = ", ".join(self.catalog.labels) or "none"
        self._log(
            f"Reference: {self.catalog.product_count} products in "
            f"{len(self.catalog.labels)} database(s) [{labels}] — "
            f"{self.catalog.reference_dir}")
        for err in self.catalog.errors:
            self._log(f"Reference warning: {err}")
        self._log(f"Store: {self.store.path}")
        self._log_config_state()
        self._log("Scan a UPC/EAN to log an expiration date and incoming stock.")
        self._log("Shortcuts: Ctrl+F search · Esc clear · F5 refresh · F2 edit · "
                  "Delete · Ctrl+Z undo · Ctrl+E export CSV")
        self._log(
            "PySide6 port: data layer + stock parity reuse the shipping "
            "spoilage_db / inventory_parity / spoilage_mail / spoilage_sync modules; "
            "email + sync use the local config paths above.")
        self._log(f"Mail config: {self.mail_config_path}  ·  Sync config: {self.sync_config_path}")
        if self._auto_timer_enabled:
            self._schedule_background_tick()

        if deeplink:
            QTimer.singleShot(250, lambda: self.open_inventory_check_deeplink(
                deeplink.get("upc", ""),
                shelf=deeplink.get("shelf"),
                backstock=deeplink.get("backstock"),
                total=deeplink.get("total"),
            ))

    # ── UI construction ──────────────────────────────────────────────
    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(16, 12, 16, 10)
        outer.setSpacing(6)
        help_menu = self.menuBar().addMenu("Help")
        help_menu.addAction("Settings…", self._open_settings)
        help_menu.addAction("Keyboard shortcuts", self._show_shortcuts_help)
        help_menu.addAction("Health & diagnostics…", self._show_diagnostics)

        # Header row: title + subtitle share one line; workflow badge/button
        # sit on the right. Status summary + red flag share the strip below
        # (same compact two-line header as Barcode Inventory).
        header = QWidget()
        hl = QHBoxLayout(header)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(10)
        title = QLabel(sd.APP_NAME)
        title.setObjectName("title")
        subtitle = QLabel("Expiration-date & incoming-stock log")
        subtitle.setObjectName("subtitle")
        hl.addWidget(title)
        hl.addWidget(subtitle)
        hl.addStretch(1)
        self.workflow_badge = QLabel("")
        self.workflow_badge.setObjectName("muted")
        hl.addWidget(self.workflow_badge)
        self.workflow_btn = QPushButton("Workflow…")
        self.workflow_btn.setToolTip("Open the shared workflow window (login, inbox, tasks, permissions)")
        self.workflow_btn.setFixedWidth(120)
        self.workflow_btn.clicked.connect(self._open_workflow_ui)
        hl.addWidget(self.workflow_btn)
        outer.addWidget(header)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(8)
        self.stats_label = QLabel("")
        self.stats_label.setObjectName("statPill")
        status_row.addWidget(self.stats_label)
        self.red_flag_label = QLabel("")
        self.red_flag_label.setObjectName("redFlag")
        status_row.addWidget(self.red_flag_label)
        status_row.addStretch(1)
        outer.addLayout(status_row)
        short_row = QHBoxLayout()
        short_row.setContentsMargins(0, 0, 0, 0)
        short_row.setSpacing(8)
        self.short_date_label = QLabel("")
        self.short_date_label.setStyleSheet(
            "color: #991B1B; background: #FEE2E2; border: 1px solid #DC2626;"
            " border-radius: 6px; padding: 3px 8px; font-weight: 700;")
        self.short_date_label.setVisible(False)
        short_row.addWidget(self.short_date_label)
        short_row.addStretch(1)
        outer.addLayout(short_row)

        # Compact toolbar: reference picker + grouped dropdown actions
        bar1 = QWidget()
        b1 = QHBoxLayout(bar1)
        b1.setContentsMargins(0, 0, 0, 0)
        b1.setSpacing(6)
        ref_label = QLabel("Reference database:")
        ref_label.setObjectName("muted")
        self.source_combo = QComboBox()
        self.source_combo.setFixedWidth(190)
        self.source_combo.addItem("All databases")
        self.source_combo.currentTextChanged.connect(self._on_source_changed)
        b1.addWidget(ref_label)
        b1.addWidget(self.source_combo)

        self.entries_btn, entries_menu = menu_button(
            "Entries ▾", tooltip="Entry actions: details, edit, throw away, delete, trash, audit, undo")
        self.details_btn = add_menu_action(entries_menu, "Details…",
                                           self._show_details_selected)
        self.edit_btn = add_menu_action(entries_menu, "Edit entry…", self._edit_selected)
        self.throw_btn = add_menu_action(entries_menu, "Thrown away…",
                                        self._throw_away_selected)
        self.delete_btn = add_menu_action(entries_menu, "Delete",
                                         self._delete_selected)
        self.trash_btn = add_menu_action(
            entries_menu, "Trash can…", self._show_trash_dialog,
            tooltip="Deleted entries stay restorable for 14 days, then are deleted permanently")
        self.show_thrown_action = add_menu_action(
            entries_menu, "Show thrown away (0)", self._toggle_show_thrown,
            checkable=True,
            tooltip="Off by default — fully thrown-away entries are hidden; turn on to show only those entries")
        entries_menu.addSeparator()
        self.audit_btn = add_menu_action(entries_menu, "Audit stock…",
                                        self._audit_stock_selected)
        self.undo_btn = add_menu_action(entries_menu, "Undo changes…",
                                       self._show_undo_history)
        b1.addWidget(self.entries_btn)

        self.email_menu_btn, email_menu = menu_button(
            "Email ▾", tooltip="Send the report email or edit recipients")
        self.email_btn = add_menu_action(
            email_menu, "Send email", self._send_email_now,
            tooltip="Send the coming-week spoilage report by email")
        self.recipients_btn = add_menu_action(
            email_menu, "Email recipients…", self._edit_recipients,
            tooltip="Edit report email recipients + schedule")
        b1.addWidget(self.email_menu_btn)

        self.data_menu_btn, data_menu = menu_button(
            "Data ▾", tooltip="Sync, reload reference, report and exports")
        self.sync_btn = add_menu_action(
            data_menu, "Sync now", self._sync_now,
            tooltip="Push/pull via configured cloud or GitHub backup sync")
        self.reload_btn = add_menu_action(data_menu, "↻ Reload", self._reload_reference)
        data_menu.addSeparator()
        self.report_btn = add_menu_action(data_menu, "Expiring report…",
                                         self._show_report)
        self.export_csv_action = add_menu_action(
            data_menu, "Export CSV…", lambda: self._export("csv"))
        self.export_json_action = add_menu_action(
            data_menu, "Export JSON…", lambda: self._export("json"))
        self.export_selected_csv_action = add_menu_action(
            data_menu, "Export selected as CSV…", lambda: self._export_selected("csv"))
        self.export_selected_json_action = add_menu_action(
            data_menu, "Export selected as JSON…", lambda: self._export_selected("json"))
        self.export_btn = self.data_menu_btn
        b1.addWidget(self.data_menu_btn)

        self.columns_btn = QPushButton("Columns")
        self.columns_btn.setProperty("hasMenu", True)
        self.columns_btn.setToolTip("Show/hide, reorder or reset table columns")
        b1.addWidget(self.columns_btn)
        b1.addStretch(1)
        outer.addWidget(bar1)

        line = QFrame()
        line.setObjectName("hline")
        line.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(line)

        # Scan row
        scan_row = QWidget()
        sr = QHBoxLayout(scan_row)
        sr.setContentsMargins(0, 0, 0, 0)
        sr.setSpacing(8)
        mode_label = QLabel("Mode:")
        mode_label.setObjectName("muted")
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["Delivery check-in", "Inventory check"])
        self.mode_combo.setFixedWidth(180)
        self.mode_combo.currentTextChanged.connect(self._on_mode_change)
        scan_label = QLabel("Scan or enter UPC/EAN:")
        self.scan_edit = QLineEdit()
        self.scan_edit.setFixedWidth(230)
        self.scan_edit.returnPressed.connect(self._manual_add)
        self.enter_btn = QPushButton("Enter")
        self.enter_btn.setObjectName("primary")
        self.enter_btn.clicked.connect(self._manual_add)
        self.scan_hint = QLabel("Delivery: date + shelf / backstock (adds to stock)")
        self.scan_hint.setObjectName("hint")
        for w in (mode_label, self.mode_combo, scan_label, self.scan_edit, self.enter_btn, self.scan_hint):
            sr.addWidget(w)
        sr.addStretch(1)
        outer.addWidget(scan_row)

        # Search row
        search_row = QWidget()
        shr = QHBoxLayout(search_row)
        shr.setContentsMargins(0, 0, 0, 0)
        shr.setSpacing(8)
        search_label = QLabel("Search:")
        self.search_edit = QLineEdit()
        self.search_edit.setFixedWidth(380)
        self.search_edit.setToolTip("Ctrl+F focus search · Esc clear · F5 refresh")
        self.search_edit.textChanged.connect(self._on_search_changed)
        search_hint = QLabel("product, brand, UPC, category, source")
        search_hint.setObjectName("hint")
        self.match_label = QLabel("")
        self.match_label.setObjectName("hint")
        shr.addWidget(search_label)
        shr.addWidget(self.search_edit)
        shr.addWidget(search_hint)
        shr.addWidget(self.match_label)
        shr.addStretch(1)
        outer.addWidget(search_row)

        # Quick filter chips (persisted in QSettings)
        chip_row = QWidget()
        cr = QHBoxLayout(chip_row)
        cr.setContentsMargins(0, 0, 0, 0)
        cr.setSpacing(6)
        chip_label = QLabel("Quick filters:")
        chip_label.setObjectName("muted")
        cr.addWidget(chip_label)
        self.filter_chips: dict[str, QPushButton] = {}
        for key, title, tip in (
            ("expiring", "Expiring ≤3d", "Expired, today, tomorrow or in two days"),
            ("expired", "Expired", "Already expired lots only"),
            ("backstock", "Backstock only", "Rows with remaining backstock and no shelf stock"),
            ("shelf", "Shelf only", "Rows with remaining shelf stock and no backstock"),
            ("thrown", "Thrown away (0)",
             "Disabled by default — full thrown-away entries are hidden; turn on to show only those entries"),
        ):
            chip = QPushButton(title)
            chip.setObjectName("filterChip")
            chip.setCheckable(True)
            chip.setToolTip(tip)
            chip.toggled.connect(lambda _c: self._on_quick_filter_toggled())
            cr.addWidget(chip)
            self.filter_chips[key] = chip
        self.clear_filters_btn = QPushButton("Clear filters")
        self.clear_filters_btn.clicked.connect(self._clear_quick_filters)
        cr.addWidget(self.clear_filters_btn)
        self.dashboard_filter_label = QLabel("")
        self.dashboard_filter_label.setObjectName("hint")
        cr.addWidget(self.dashboard_filter_label)
        cr.addStretch(1)
        outer.addWidget(chip_row)

        # Expiration dashboard cards (painted locally; clicks filter the list)
        self.dashboard = SpoilageDashboard()
        self.dashboard.day_clicked.connect(self._on_dashboard_day_clicked)
        self.dashboard.red_flag_clicked.connect(self._on_dashboard_red_flag_clicked)
        outer.addWidget(self.dashboard)

        # Expiration table card
        table_card = QFrame()
        table_card.setObjectName("tableCard")
        tl = QVBoxLayout(table_card)
        tl.setContentsMargins(1, 1, 1, 1)
        tl.setSpacing(0)
        self.table = QTableView()
        self.table_model = ExpiryTableModel([])
        self.table.setModel(self.table_model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        self.table.setSortingEnabled(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header_view = self.table.horizontalHeader()
        header_view.setHighlightSections(False)
        header_view.setSortIndicatorShown(True)
        header_view.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for i, (_key, _label, width) in enumerate(COLUMNS):
            self.table.setColumnWidth(i, width)
        header_view.setSortIndicator(COL_INDEX[self._sort_col], Qt.SortOrder.AscendingOrder)
        header_view.sectionClicked.connect(self._on_header_click)
        self.table.doubleClicked.connect(lambda _idx: self._edit_selected())
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        apply_table_font(self.table)
        self.table.setItemDelegateForColumn(
            COL_INDEX["status"],
            StatusPillDelegate(
                colors=EXPIRY_PILL_COLORS, width_hint=90, parent=self.table,
                status_key=lambda idx: (
                    (self.table_model.group_at(idx.row()) or {}).get("level") or "ok")))
        self.column_controller = ColumnController(
            self.table, COLUMNS, settings_key="spoilage", parent=self,
            pinned_key="status")
        self.table._suite_columns = self.column_controller
        self.columns_btn.setMenu(
            self.column_controller.build_menu(self.columns_btn))
        install_table_copy(self.table, cell_label="UPC",
                           extra_actions=self._context_menu_actions,
                           select_on_context_menu=True)
        enable_frozen_first_column(self.table, sticky_key="status")
        tl.addWidget(self.table)
        outer.addWidget(table_card, 1)

        # Activity log (collapsible via its header toggle to free table space)
        self.activity_log = ActivityLog("Activity Log", height=120)
        self.log_edit = self.activity_log.edit
        outer.addWidget(self.activity_log)

        self._update_action_buttons()

    # ── workflow identity / permissions ──────────────────────────────
    def _workflow_perm(self, key: str, default: bool = True) -> bool:
        ident = getattr(self, "workflow_identity", None)
        if not ident:
            return default
        perms = ident.get("permissions") or {}
        if key in perms:
            return bool(perms.get(key))
        role = str((ident.get("user") or {}).get("role") or "readonly")
        defaults = wc.default_permissions(role)
        if key in defaults:
            return bool(defaults[key])
        return default

    def _workflow_write_ok(self, action: str = "") -> bool:
        if not getattr(self, "workflow_identity", None):
            return True
        if self._workflow_perm("canWriteSpoilage", True):
            return True
        who = wc.display_name_from_identity(self.workflow_identity) or "Workflow user"
        self._log(
            f"Workflow: {who} is read-only on this account — "
            f"{action or 'this action'} is disabled.")
        return False

    def _workflow_control_allowed(self, key: str) -> bool:
        ident = getattr(self, "workflow_identity", None)
        if not ident:
            return True
        can_write = self._workflow_perm("canWriteSpoilage", True)
        if not self._workflow_perm(key, True):
            return False
        return can_write or key in ("canSendReportEmail", "canManageRecipients",
                                    "canSyncWrite", "canDeleteSpoilage", "canAuditStock")

    def _apply_workflow_permissions(self) -> None:
        ident = getattr(self, "workflow_identity", None)
        can_write = bool(not ident or self._workflow_perm("canWriteSpoilage", True))
        for attr, key in (("scan_edit", "canWriteSpoilage"), ("enter_btn", "canWriteSpoilage"),
                          ("edit_btn", "canWriteSpoilage"), ("throw_btn", "canWriteSpoilage"),
                          ("undo_btn", "canWriteSpoilage"), ("delete_btn", "canDeleteSpoilage"),
                          ("trash_btn", "canDeleteSpoilage"),
                          ("email_btn", "canSendReportEmail"),
                          ("recipients_btn", "canManageRecipients"),
                          ("sync_btn", "canSyncWrite"), ("audit_btn", "canAuditStock")):
            widget = getattr(self, attr, None)
            if widget is None:
                continue
            widget.setEnabled(self._workflow_control_allowed(key))
        if hasattr(self, "mode_combo"):
            self.mode_combo.setEnabled(can_write)
        if hasattr(self, "_update_action_buttons"):
            self._update_action_buttons()
        if ident:
            user = ident.get("user") or {}
            name = (wc.display_name_from_identity(ident)
                    or wc.username_from_identity(ident) or "User")
            role_key = str(user.get("role") or "readonly")
            role = wc.ROLE_LABELS.get(role_key, role_key)
            signed_in = bool(getattr(self.workflow_client, "signed_in", False))
            suffix = "" if signed_in else " · last-known identity"
            self.workflow_badge.setText(f"Workflow: {name} ({role}){suffix}")
        else:
            self.workflow_badge.setText("")
        self._refresh_source_choices()

    def _open_workflow_ui(self) -> None:
        win = self.workflow_window
        if win is not None:
            try:
                if win.isVisible():
                    win.raise_()
                    win.activateWindow()
                    win.refresh_all()
                    return
            except Exception:
                pass
        self.workflow_window = open_workflow_window(
            self, client=self.workflow_client, on_identity=self._on_workflow_identity,
            app_name="Spoilage Tracker")

    def _on_workflow_identity(self, identity) -> None:
        self.workflow_identity = identity
        self._apply_workflow_permissions()
        self.refresh_list()

    # ── logging / stats ──────────────────────────────────────────────
    def _log(self, msg: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
        self.log_edit.appendPlainText(line)

    def _toast(self, msg: str, kind: str = "info", ms: int = 2600):
        """Non-blocking toast for instant feedback (log keeps audit detail)."""
        try:
            return notify(self, msg, kind=kind, ms=ms)
        except Exception:  # noqa: BLE001
            return None

    def _clear_log(self) -> None:
        self.log_edit.clear()

    def update_stats(self) -> None:
        s = self.store.stats(today=date.today(), days_ahead=sd.REPORT_DAYS)
        self.stats_label.setText(
            f"{s['entries']} entries · {s['units']} units · "
            f"{s['expiring']} expiring in next {sd.REPORT_DAYS + 1} days · "
            f"{s['expired']} expired")

    # ── reference databases / filtering / table ──────────────────────
    def _refresh_source_choices(self) -> None:
        labels = sorted(self.catalog.labels, key=str.casefold)
        ident = getattr(self, "workflow_identity", None)
        if ident:
            allowed = [lbl for lbl in labels
                       if wc.access_for_label(ident, lbl) != "none"]
            if ident.get("aisles_restricted") or (ident.get("user") or {}).get("role") == "readonly":
                labels = allowed + [lbl for lbl in labels
                                    if lbl not in allowed and not ident.get("aisles_restricted")]
            elif allowed:
                labels = allowed
        values = ["All databases"] + labels
        current = self.source_combo.currentText() or "All databases"
        self.source_combo.blockSignals(True)
        self.source_combo.clear()
        self.source_combo.addItems(values)
        if current in values:
            self.source_combo.setCurrentText(current)
        else:
            self.source_combo.setCurrentIndex(0)
        self.source_combo.blockSignals(False)

    def _on_source_changed(self, _text: str) -> None:
        if getattr(self, "_window_state", None) is not None:
            self._window_state.set_value("source", self.source_combo.currentText())
        self.refresh_list()

    def _on_search_changed(self, _text: str = "") -> None:
        if getattr(self, "_window_state", None) is not None:
            self._window_state.set_value("search", self.search_edit.text())
        self.refresh_list()

    def _active_quick_filters(self) -> set[str]:
        return {key for key, chip in getattr(self, "filter_chips", {}).items()
                if chip.isChecked()}

    def _set_thrown_count(self, count: int) -> None:
        label = f"Thrown away ({max(0, int(count))})"
        chip = getattr(self, "filter_chips", {}).get("thrown")
        if chip is not None and chip.text() != label:
            chip.setText(label)
        action = getattr(self, "show_thrown_action", None)
        if action is not None:
            action.setText(f"Show thrown away ({max(0, int(count))})")

    def _sync_thrown_controls(self) -> None:
        chip = getattr(self, "filter_chips", {}).get("thrown")
        action = getattr(self, "show_thrown_action", None)
        if chip is None or action is None:
            return
        if action.isChecked() != chip.isChecked():
            action.blockSignals(True)
            action.setChecked(chip.isChecked())
            action.blockSignals(False)

    def _toggle_show_thrown(self) -> None:
        chip = getattr(self, "filter_chips", {}).get("thrown")
        action = getattr(self, "show_thrown_action", None)
        if chip is None or action is None:
            return
        chip.blockSignals(True)
        chip.setChecked(action.isChecked())
        chip.blockSignals(False)
        self._on_quick_filter_toggled()

    def _on_quick_filter_toggled(self) -> None:
        if getattr(self, "_window_state", None) is not None:
            self._window_state.set_value(
                "quick_filters", ",".join(sorted(self._active_quick_filters())))
        self._sync_thrown_controls()
        self.refresh_list()

    def _clear_quick_filters(self) -> None:
        for chip in getattr(self, "filter_chips", {}).values():
            chip.blockSignals(True)
            chip.setChecked(False)
            chip.blockSignals(False)
        self._sync_thrown_controls()
        if getattr(self, "_window_state", None) is not None:
            self._window_state.set_value("quick_filters", "")
        self._dashboard_day_filter = None
        self._dashboard_red_flag_only = False
        self.refresh_list()

    def _context_menu_actions(self):
        has_group = self.current_group is not None
        return [
            ("Details…", self._show_details_selected,
             bool(has_group and self.details_btn.isEnabled())),
            ("Edit entry…", self._edit_selected,
             bool(has_group and self.edit_btn.isEnabled())),
            ("Thrown away…", self._throw_away_selected,
             bool(has_group and self.throw_btn.isEnabled())),
            ("Delete entry…", self._delete_selected,
             bool(has_group and self.delete_btn.isEnabled())),
            ("Export selected as CSV…", lambda: self._export_selected("csv"),
             bool(has_group and self._workflow_perm("canExport", True))),
            ("Export selected as JSON…", lambda: self._export_selected("json"),
             bool(has_group and self._workflow_perm("canExport", True))),
        ]

    def _confirm_prompt(self, title: str, text: str) -> bool:
        """Overridable confirmation hook; honors the confirm-before-delete pref."""
        if not self.preferences.get("confirm_before_delete"):
            return True
        res = QMessageBox.question(
            self, title, text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return res == QMessageBox.StandardButton.Yes

    def confirm_send_email(self, recipients_summary: str) -> bool:
        answer = QMessageBox.question(
            self, "Send spoilage report email",
            "Send the coming-week spoilage report email now?\n\n"
            f"{recipients_summary}\n\nThis sends immediately.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _show_shortcuts_help(self):
        dlg = TextReportDialog(self, "Keyboard shortcuts",
                               shortcut_help_text(), width=620, height=360)
        dlg.setModal(False)
        dlg.show()
        self._shortcuts_dialog = dlg
        return dlg

    def _diagnostics_text(self) -> str:
        lines = [
            "Spoilage Tracker — local health & diagnostics",
            "==============================================",
            f"Store: {self.store.path}",
            f"Reference folder: {self.catalog.reference_dir}",
            f"Reference products: {self.catalog.product_count} in "
            f"{len(self.catalog.labels)} database(s) [{', '.join(self.catalog.labels) or 'none'}]",
            f"Reference warnings: {len(self.catalog.errors)}",
            f"Displayed rows: {len(getattr(self, 'display_rows', []))}",
            f"Source filter: {self.source_combo.currentText() if hasattr(self, 'source_combo') else ''}",
            f"Search: {self.search_edit.text() if hasattr(self, 'search_edit') else ''!r}",
            f"Sort: {self._sort_col} {'desc' if self._sort_desc else 'asc'}",
        ]
        try:
            counts = self.store.stats(today=date.today(), days_ahead=sd.REPORT_DAYS)
            lines.append(
                f"Store totals: {counts.get('entries')} entries · {counts.get('units')} units · "
                f"{counts.get('expiring')} expiring · {counts.get('expired')} expired")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"Store totals unavailable: {exc}")
        ident = getattr(self, "workflow_identity", None)
        if ident:
            user = ident.get("user") or {}
            lines.append(
                f"Workflow: {ident.get('name') or user.get('name') or 'signed in'} · "
                f"role {ident.get('role') or user.get('role') or 'unknown'}")
        else:
            lines.append("Workflow: not signed in (offline defaults)")
        lines.extend([
            f"Parity mirror enabled: {self.parity_enabled}",
            f"Mail config: {self.mail_config_path}",
            f"Sync config: {self.sync_config_path}",
            f"Workflow session: {self.workflow_session_path}",
            f"Background tick: {self._auto_timer_enabled}",
            f"Email busy: {self._email_busy} · Sync busy: {self._sync_busy}",
            f"Last email attempt: {self._last_email_attempt or 'never'}",
            f"Last sync attempt: {self._last_sync_attempt or 'never'}",
            f"Tracker files: {TRACKER_DIR}",
        ])
        return "\n".join(lines)

    def _show_diagnostics(self):
        dlg = DiagnosticsDialog(
            self, "Health & diagnostics — Spoilage Tracker", self._diagnostics_text)
        dlg.setModal(False)
        dlg.show()
        self._diagnostics_dialog = dlg
        return dlg

    def _install_shortcuts(self) -> None:
        install_search_shortcuts(
            self, getattr(self, "search_edit", None),
            refresh=lambda: self.refresh_list(prefer_id=self._selected_id()),
        )
        add_shortcut(self, "F2", self._edit_selected, "edit")
        add_shortcut(self, "Delete", self._delete_selected, "delete")
        add_shortcut(self, "Ctrl+Z", self._show_undo_history, "undo")
        add_shortcut(self, "Ctrl+E", lambda: self._export("csv"), "export",
                     allow_in_text=True)
        add_shortcut(self, "Ctrl+,", self._open_settings, "settings",
                     allow_in_text=True)

    # ── preferences dialog + application ─────────────────────────────
    def _open_settings(self):
        try:
            aisles = sorted(self.catalog.labels, key=str.casefold)
        except Exception:
            aisles = []
        dlg = SettingsDialog(
            self, self.preferences, aisles=aisles,
            app_name="Spoilage Tracker", show_sync=True, show_email=True,
            on_save=self._apply_preferences)
        self._settings_dialog = dlg
        dlg.show()
        return dlg

    def _apply_preferences(self, data=None) -> None:
        self._apply_table_font()
        if hasattr(self, "table"):
            self.table.viewport().update()
        if hasattr(self, "dashboard"):
            self.dashboard.update()
        if hasattr(self, "_window_state") and self._window_state is not None:
            try:
                self._window_state.settings = self.preferences.settings
            except Exception:
                pass
        self._log("Settings saved.")
        self._toast("Settings saved", "success")

    def _apply_table_font(self) -> None:
        if hasattr(self, "table"):
            apply_table_font(self.table)

    def _filtered_rows(self, sorted_for_display: bool = True,
                       apply_dashboard_filters: bool = True) -> list[dict]:
        source = self.source_combo.currentText() if hasattr(self, "source_combo") else ""
        source_filter = None if source in ("", "All databases") else source
        rows = sd.build_entries(self.store, self.catalog, today=date.today(),
                                source_db=source_filter)
        ident = getattr(self, "workflow_identity", None)
        if ident and ident.get("aisles_restricted") and source_filter is None:
            allowed_set = {lbl for lbl in self.catalog.labels
                           if wc.access_for_label(ident, lbl) != "none"}
            rows = [r for r in rows
                    if not r.get("source_db") or r.get("source_db") in allowed_set]
        query = self.search_edit.text() if hasattr(self, "search_edit") else ""
        rows = sd.filter_entries(rows, query)
        rows = sd.group_entries(rows)
        self._set_thrown_count(sum(1 for r in rows if sd.is_thrown_away_group(r)))
        active = self._active_quick_filters()
        if "thrown" in active:
            rows = [r for r in rows if sd.is_thrown_away_group(r)]
        else:
            rows = [r for r in rows if not sd.is_thrown_away_group(r)]
        if active:
            if "expiring" in active:
                rows = [r for r in rows
                        if r.get("level") in ("expired", "today", "tomorrow", "two_days")]
            if "expired" in active:
                rows = [r for r in rows if r.get("level") == "expired"]
            if "backstock" in active:
                rows = [r for r in rows
                        if int(r.get("backstock_remaining") or 0) > 0
                        and int(r.get("shelf_remaining") or 0) == 0]
            if "shelf" in active:
                rows = [r for r in rows
                        if int(r.get("shelf_remaining") or 0) > 0
                        and int(r.get("backstock_remaining") or 0) == 0]
        base_rows = rows
        if apply_dashboard_filters:
            if self._dashboard_red_flag_only:
                flagged = {str(f.get("upc") or "")
                           for f in sd.red_flag_items(base_rows, today=date.today())}
                rows = [r for r in base_rows if str(r.get("upc") or "") in flagged]
            else:
                rows = list(base_rows)
            if self._dashboard_day_filter:
                rows = [r for r in rows
                        if str(r.get("expiration_date") or "") == self._dashboard_day_filter]
        if sorted_for_display:
            rows = sort_rows(rows, self._sort_col, self._sort_desc)
        return rows

    # ── expiration dashboard cards ────────────────────────────────────
    def _dashboard_data(self) -> dict:
        base_rows = self._filtered_rows(sorted_for_display=False,
                                        apply_dashboard_filters=False)
        today = date.today()
        flags = sd.red_flag_items(base_rows, today=today)
        return build_dashboard_data(
            base_rows, store=self.store, today=today, red_flags=flags,
            day_filter=self._dashboard_day_filter,
            red_flag_active=self._dashboard_red_flag_only)

    def _refresh_dashboard(self) -> dict:
        data = self._dashboard_data()
        if hasattr(self, "dashboard"):
            self.dashboard.set_data(data)
            if hasattr(self, "dashboard_filter_label"):
                parts = []
                if self._dashboard_day_filter:
                    parts.append(f"Date filter: {self._dashboard_day_filter}")
                if self._dashboard_red_flag_only:
                    parts.append("Red flags only")
                if parts:
                    parts.append("(click card again to clear)")
                self.dashboard_filter_label.setText("  ".join(parts))
        return data

    def _on_dashboard_day_clicked(self, iso: str) -> None:
        iso = str(iso or "")
        if not iso:
            return
        keep_key = self.current_group.get("key") if self.current_group else None
        self._dashboard_day_filter = None if self._dashboard_day_filter == iso else iso
        self.refresh_list(prefer_key=keep_key)

    def _on_dashboard_red_flag_clicked(self) -> None:
        keep_key = self.current_group.get("key") if self.current_group else None
        self._dashboard_red_flag_only = not self._dashboard_red_flag_only
        self.refresh_list(prefer_key=keep_key)

    def selected_groups(self) -> list[dict]:
        """All currently selected grouped rows (ExtendedSelection ranges/Ctrl)."""
        if not hasattr(self, "table"):
            return []
        sel = self.table.selectionModel()
        if sel is None:
            return []
        rows = sorted({idx.row() for idx in sel.selectedRows()})
        groups: list[dict] = []
        for row_idx in rows:
            group = self.table_model.group_at(row_idx)
            if group is not None:
                groups.append(group)
        return groups

    def _key_for_prefer(self, rows, prefer_id):
        if prefer_id is None:
            return None
        if isinstance(prefer_id, str) and any(r.get("key") == prefer_id for r in rows):
            return prefer_id
        try:
            wanted = int(prefer_id)
        except (TypeError, ValueError):
            return None
        for row in rows:
            if wanted in (row.get("ids") or []) or wanted == row.get("id"):
                return row.get("key")
        return None

    def _selected_id(self):
        group = self.current_group
        if group is None:
            return None
        try:
            return int(group.get("id") or 0)
        except (TypeError, ValueError):
            return None

    def refresh_list(self, prefer_id=None, prefer_key=None) -> None:
        self._update_trash_button()
        keep_key = prefer_key
        if keep_key is None and prefer_id is None and self.current_group is not None:
            keep_key = self.current_group.get("key")
        rows = self._filtered_rows()
        self.display_rows = rows
        self.table_model.set_rows(rows)
        self._refresh_dashboard()
        if hasattr(self, "match_label"):
            query = self.search_edit.text() if hasattr(self, "search_edit") else ""
            if query.strip():
                self.match_label.setText(f"{len(rows)} match(es)")
            else:
                self.match_label.setText(f"{len(rows)} group(s)")
        header = self.table.horizontalHeader()
        header.setSortIndicator(
            COL_INDEX[self._sort_col],
            Qt.SortOrder.DescendingOrder if self._sort_desc else Qt.SortOrder.AscendingOrder,
        )
        if rows and not self._columns_sized:
            self._autosize_columns()

        select_key = self._key_for_prefer(rows, prefer_id) if prefer_id is not None else keep_key
        selected_group = None
        if select_key is not None:
            for i, r in enumerate(rows):
                if r.get("key") == select_key:
                    selected_group = r
                    self.table.selectRow(i)
                    self.table.scrollTo(self.table_model.index(i, 0),
                                        QAbstractItemView.ScrollHint.PositionAtCenter)
                    break
        if selected_group is None:
            self.table.clearSelection()
        self.current_group = selected_group
        self._update_action_buttons()

        flags = sd.red_flag_items(rows, today=date.today())
        if flags:
            top = flags[0]
            more = f" (+{len(flags) - 1} more)" if len(flags) > 1 else ""
            self.red_flag_label.setText(
                f"🚩 RED FLAG: {top['title'] or top['upc']} — "
                f"{top['units']} units expiring in 3–4 days{more}")
        else:
            self.red_flag_label.setText("")
        short_items = sd.short_date_items(rows, today=date.today())
        if short_items:
            top = short_items[0]
            more = f" (+{len(short_items) - 1} more)" if len(short_items) > 1 else ""
            days = sorted(top.get("days") or [])
            when = ""
            if days:
                if days[0] < 0:
                    when = f"expired {abs(days[0])} day(s) ago"
                elif days[0] == 0:
                    when = "expires today"
                else:
                    when = f"expires in {days[0]} day(s)"
            self.short_date_label.setText(
                f"🚩 SHORT-DATED DELIVERY: {top['title'] or top['upc']} — "
                f"{top['units']} units{(' · ' + when) if when else ''}{more} — CONTACT VENDOR FOR CREDIT")
            self.short_date_label.setVisible(True)
        else:
            self.short_date_label.setText("")
            self.short_date_label.setVisible(False)
        self.update_stats()

    def _autosize_columns(self) -> None:
        """Fit columns to content once (keeps dates/UPCs readable), Title stretches."""
        header = self.table.horizontalHeader()
        header.setResizeContentsPrecision(250)
        self.table.resizeColumnsToContents()
        caps = {
            "status": 112, "expires": 98, "upc": 118, "title": 280,
            "brand": 190, "category": 150,
            "stock": 92, "shelfback": 112, "note": 200, "source": 100, "logged": 100,
        }
        for i, (key, _label, base_width) in enumerate(COLUMNS):
            width = max(self.table.columnWidth(i) + 6, base_width)
            width = min(width, caps.get(key, width))
            self.table.setColumnWidth(i, width)
        # every heading stays Interactive (consistent resize behavior); the
        # ColumnController persists widths/order/visibility.
        self._columns_sized = True

    def _on_header_click(self, column: int) -> None:
        if column < 0 or column >= len(COLUMNS):
            return
        key = COLUMNS[column][0]
        if key == self._sort_col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = key
            self._sort_desc = False
        if getattr(self, "_window_state", None) is not None:
            self._window_state.set_value("sort_col", self._sort_col)
            self._window_state.set_value("sort_desc", bool(self._sort_desc))
        self.refresh_list(prefer_key=self.current_group.get("key") if self.current_group else None)

    def _on_selection_changed(self, *_args) -> None:
        idx = self.table.currentIndex() if hasattr(self, "table") else None
        groups = self.selected_groups() if hasattr(self, "table") else []
        if idx is not None and idx.isValid():
            self.current_group = self.table_model.group_at(idx.row())
        elif len(groups) == 1:
            self.current_group = groups[0]
        else:
            self.current_group = None
        self._update_action_buttons()

    def _update_action_buttons(self) -> None:
        groups = self.selected_groups() if hasattr(self, "table") else []
        if self.current_group is None and len(groups) == 1:
            self.current_group = groups[0]
        has_current = self.current_group is not None
        has_any = has_current or bool(groups)
        edit_ok = self._workflow_control_allowed("canWriteSpoilage")
        delete_ok = self._workflow_control_allowed("canDeleteSpoilage")
        audit_ok = self._workflow_control_allowed("canAuditStock")
        self.edit_btn.setEnabled(has_current and edit_ok)
        self.details_btn.setEnabled(has_current)
        self.delete_btn.setEnabled(has_any and delete_ok)
        self.throw_btn.setEnabled(has_any and edit_ok)
        self.audit_btn.setEnabled(has_current and audit_ok)
        export_ok = bool(groups) and self._workflow_perm("canExport", True)
        for attr in ("export_selected_csv_action", "export_selected_json_action"):
            act = getattr(self, attr, None)
            if act is not None:
                act.setEnabled(export_ok)

    # ── scanning ─────────────────────────────────────────────────────
    def _already_handled(self, code: str) -> bool:
        last_code, last_t = self._last_scan
        return code == last_code and (time.monotonic() - last_t) < 0.5

    def _handle_code(self, code: str) -> None:
        self._last_scan = (code, time.monotonic())
        self.process_scan(code)

    def _manual_add(self) -> None:
        code = sd.normalize_code(self.scan_edit.text())
        if not code:
            return
        self.scan_edit.clear()
        if not self._already_handled(code):
            self._handle_code(code)

    def process_scan(self, code: str) -> None:
        if not self._workflow_write_ok("scan entries"):
            return
        code = sd.normalize_code(code)
        if not code:
            return
        if not code.isdigit():
            self._log(f"Ignored non-numeric input: {code!r}")
            self._toast(f"Invalid UPC/EAN: {code}", "error")
            return
        if not sd.is_valid_gtin(code):
            self._log(f"{code}: warning — GTIN check digit failed "
                      f"(possible mis-scan); matching against reference anyway")
            self._toast(f"Invalid GTIN check digit: {code}", "warning")
        try:
            self.catalog.reload()
            self._refresh_source_choices()
        except Exception as exc:
            self._log(f"Reference reload skipped: {exc}")
        product = self.catalog.lookup(code)
        if not product:
            self._log(f"{code}: not found in reference databases "
                      f"({self.catalog.reference_dir.name}) — no expiration logged")
            QApplication.beep()
            self._show_unknown_product_dialog(code)
            return
        self._log(f"{code}  {product.get('title') or '(no title)'}  "
                  f"[{product.get('source', '')}] — "
                  + ("inventory check" if self.scan_mode == "inventory"
                     else "enter date + stock"))
        if self.scan_mode == "inventory":
            self._open_inventory_check_dialog(product)
        else:
            self._open_entry_dialog(product)

    def _show_unknown_product_dialog(self, code: str) -> None:
        can_create = self._workflow_perm("canCreateProducts", True)
        self._toast(f"Not found in reference databases: {code}", "error")
        box = QMessageBox(self)
        box.setWindowTitle("Product not in the database")
        box.setText(inventory_link.UNKNOWN_PRODUCT_MESSAGE)
        info = f"UPC/EAN: {code}"
        if not can_create:
            info += "\n\nYour account does not have permission to create new products — ask an admin."
        box.setInformativeText(info)
        open_btn = box.addButton("Open Barcode Inventory", QMessageBox.ButtonRole.AcceptRole)
        cancel_btn = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        if not can_create:
            open_btn.setEnabled(False)
        box.setDefaultButton(open_btn if can_create else cancel_btn)

        def on_clicked(clicked):
            if can_create and clicked is open_btn:
                self._open_inventory_add_product(code)

        box.buttonClicked.connect(on_clicked)
        self._unknown_product_box = box
        box.open()

    def _open_inventory_add_product(self, code: str) -> None:
        ok, msg = inventory_link.launch_inventory_add(code)
        self._log(msg)
        self._toast(msg if ok else f"Could not open Barcode Inventory: {msg}",
                    "info" if ok else "error")

    def _on_mode_change(self, text: str) -> None:
        if text.startswith("Inventory"):
            self.scan_mode = "inventory"
            self.scan_hint.setText("Inventory check: shelf/backstock → total → date lots")
            self._log("Mode: Inventory check — scan UPC, choose shelf/backstock, "
                      "enter total units, then add date + unit lots.")
        else:
            self.scan_mode = "delivery"
            self.scan_hint.setText("Delivery: date + shelf / backstock (adds to stock)")
            self._log("Mode: Delivery check-in — scan UPC, enter expiration date "
                      "+ shelf stock + backstock; stock is added automatically.")

    # ── service operations (shared by dialogs + tests) ───────────────
    def _product_for_row(self, row: dict) -> dict:
        product = self.catalog.lookup(row["upc"])
        if product:
            return product
        return {"upc": row["upc"], "title": "", "brand": "", "category": "",
                "size": "", "source": row.get("source_db") or ""}

    def save_entry(self, product: dict, entry: dict | None, date_iso: str,
                   qty: int, location: str):
        try:
            if entry is None:
                rec = self.store.add_entry(
                    product["upc"], date_iso, qty, product.get("source", ""),
                    location=location)
            else:
                rec = self.store.update_entry(
                    entry["id"], date_iso, qty, location=location)
                if rec is None:
                    return False, "This entry no longer exists."
        except ValueError as exc:
            return False, str(exc)
        return True, rec

    def save_delivery_entry(self, product: dict, date_iso: str,
                            shelf: int, backstock: int):
        try:
            recs = self.store.add_delivery_entry(
                product["upc"], date_iso, shelf, backstock,
                product.get("source", ""))
        except ValueError as exc:
            return False, str(exc)
        if not recs:
            return False, "No delivery lots were saved."
        first = recs[0]
        summary = {
            "entries": recs, "id": first["id"], "upc": first["upc"],
            "source_db": first.get("source_db", ""),
            "expiration_date": first["expiration_date"],
            "quantity": int(shelf) + int(backstock),
            "shelf_quantity": int(shelf), "backstock_quantity": int(backstock),
            "location": f"shelf {int(shelf)} · backstock {int(backstock)}",
        }
        return True, summary

    def apply_throwaway(self, entry_id: int, units: int):
        try:
            rec = self.store.update_entry(entry_id, thrown_away=units)
        except ValueError as exc:
            return False, str(exc)
        if rec is None:
            return False, "This entry no longer exists."
        return True, rec

    def apply_stock_audit(self, upc: str, exp: str, shelf: int, back: int,
                          source_label: str):
        try:
            rows = self.store.audit_stock(upc, exp, shelf, back,
                                          source_db=source_label)
        except ValueError as exc:
            return False, str(exc)
        parity = self._sync_inventory_stock(upc, source_label, log=False)
        return True, {"rows": rows, "shelf": shelf, "backstock": back,
                      "inventory": parity or {}}

    def complete_inventory_check(self, product: dict, location: str, lots,
                                 parity_box: dict):
        if not self._workflow_write_ok("inventory check"):
            return False, "Your account only has read access."
        if not self._workflow_perm("canResetStock", True):
            return False, "Your account does not have permission to reset or override stock counts."
        upc = product["upc"]
        try:
            rows = self.store.replace_count_lots(
                upc, location, lots, product.get("source", ""))
        except ValueError as exc:
            return False, str(exc)
        res = self._sync_inventory_stock(upc, product.get("source", ""), log=False)
        parity_box.clear()
        parity_box.update(res or {})
        return True, rows

    def save_note(self, upc: str, exp: str, note: str):
        try:
            rows = self.store.set_entry_note(upc, exp, note)
        except ValueError as exc:
            return False, str(exc)
        if not rows:
            return False, "This entry no longer exists."
        return True, sd.normalize_note(note)

    def _sync_inventory_stock(self, upc: str, source_label: str = "",
                              log: bool = False) -> dict:
        if not self.parity_enabled:
            res = {"updated": False, "skipped": True}
        else:
            try:
                stock = self.store.stock_by_location(upc)
                res = ip.sync_catalog_stock(
                    self.catalog, upc, source_label or "", stock,
                    actor="Spoilage Tracker")
            except Exception as exc:
                res = {"updated": False, "error": str(exc)}
        if log and res.get("updated"):
            where = res.get("source_db") or ""
            self._log(
                "Barcode Inventory stock synced"
                + (f" [{where}]" if where else "")
                + f": Shelf {res.get('shelf_stock', 0)} · "
                f"Backstock {res.get('back_stock', 0)} · "
                f"Total {res.get('quantity_on_hand', 0)}")
        elif log and res.get("error"):
            self._log(f"Barcode Inventory stock sync warning: {res['error']}")
        return res

    def _sync_changed_inventory_stocks(self, upcs, log: bool = False) -> None:
        seen = []
        for upc in upcs or []:
            code = str(upc or "").strip()
            if code and code not in seen:
                seen.append(code)
        for code in seen:
            product = self.catalog.lookup(code) or {}
            self._sync_inventory_stock(code, product.get("source") or "", log=log)

    # ── entry dialog (delivery / edit) ───────────────────────────────
    def _create_short_date_task(self, product: dict, saved: dict) -> dict | None:
        info = {
            "upc": product.get("upc") or saved.get("upc") or "",
            "title": product.get("title") or product.get("upc") or "",
            "expiration_date": saved.get("expiration_date") or "",
            "quantity": int(saved.get("quantity") or 0),
            "shelf": int(saved.get("shelf_quantity") or 0),
            "backstock": int(saved.get("backstock_quantity") or 0),
            "source_db": product.get("source") or saved.get("source_db") or "",
            "note": "",
        }
        try:
            task = ss.create_short_date_task_cloud(info, config=self._load_sync_config())
            if task:
                self._log(f"Urgent short-dated task created: {task.get('title', sd.SHORT_DATE_TASK_TITLE)}"
                          + (f" [aisle {task.get('db_slug')}]" if task.get("db_slug") else ""))
            return task
        except Exception as exc:
            # Fallback for a signed-in desktop workflow session.
            try:
                if getattr(self.workflow_client, "signed_in", False):
                    users = self.workflow_client.directory() or []
                    admins = [u for u in users
                              if str((u or {}).get("role") or "").lower() == "admin"]
                    payload = ss.build_short_date_task_payload(info, admins)
                    resp = self.workflow_client.create_task(payload)
                    task = resp.get("task") if isinstance(resp, dict) else None
                    if task:
                        return task
            except Exception:
                pass
            self._log(f"Short-dated task warning: {exc}")
            return None

    def _open_entry_dialog(self, product: dict, entry: dict | None = None):
        stock = self.store.stock_by_location(product["upc"])

        if entry is None:
            def on_save(date_iso: str, shelf: int, backstock: int):
                return self.save_delivery_entry(product, date_iso, shelf, backstock)
        else:
            def on_save(date_iso: str, qty: int, location: str):
                return self.save_entry(product, entry, date_iso, qty, location)

        self.modal_open = True
        try:
            dlg = ExpiryDialog(self, product, on_save, entry=entry, stock=stock)
            code = dlg.exec()
        finally:
            self.modal_open = False
            self._buf, self._times = [], []
        saved = dlg.result
        if code == QDialog.DialogCode.Accepted and saved:
            sync_upc = saved.get("upc") or product.get("upc") or ""
            sync_source = product.get("source") or saved.get("source_db") or ""
            if entry is None:
                if "shelf_quantity" in saved:
                    split_bits = []
                    if int(saved.get("shelf_quantity") or 0):
                        split_bits.append(f"Shelf {int(saved['shelf_quantity'])}")
                    if int(saved.get("backstock_quantity") or 0):
                        split_bits.append(f"Backstock {int(saved['backstock_quantity'])}")
                    detail = " · ".join(split_bits) or f"stock {saved.get('quantity', 0)}"
                    self._log(
                        f"Logged: {product.get('title') or product['upc']} — "
                        f"expires {saved['expiration_date']} · {detail} "
                        f"[{saved.get('source_db', '')}]")
                else:
                    self._log(
                        f"Logged: {product.get('title') or product['upc']} — "
                        f"expires {saved['expiration_date']} · stock {saved['quantity']} · "
                        f"{saved.get('location', 'backstock')} "
                        f"[{saved.get('source_db', '')}]")
                self._log(
                    f"Current stock for {product.get('title') or product['upc']}: "
                    f"{self.store.current_stock(product['upc'])} units")
                qty = int(saved.get('quantity') or 0)
                if "shelf_quantity" in saved:
                    shelf_n = int(saved.get("shelf_quantity") or 0)
                    back_n = int(saved.get("backstock_quantity") or 0)
                    self._toast(
                        f"Saved {qty} {'unit' if qty == 1 else 'units'} "
                        f"(Shelf {shelf_n} · Backstock {back_n})", "success")
                else:
                    self._toast(f"Saved {qty} {'unit' if qty == 1 else 'units'}", "success")
            else:
                self._log(
                    f"Updated entry #{entry['id']}: "
                    f"{product.get('upc', saved['upc'])} — "
                    f"expires {saved['expiration_date']} · stock {saved['quantity']} · "
                    f"{saved.get('location', 'backstock')}")
                self._toast("Entry updated", "success")
            self._sync_inventory_stock(sync_upc, sync_source, log=True)
            if entry is None and (
                any(int(e.get("short_dated") or 0) for e in (saved.get("entries") or []))
                or sd.is_short_dated(saved.get("expiration_date") or "")
            ):
                self._create_short_date_task(product, saved)
            self.refresh_list(prefer_id=saved["id"])
            self._maybe_sync_auto()
        else:
            self._log("Expiration entry cancelled — nothing logged.")
        self.scan_edit.setFocus()

    # ── edit / throw away / details / delete / audit ─────────────────
    def _edit_selected(self, event=None):
        if not self._workflow_write_ok("edit entries"):
            return
        group = self.current_group
        if group is None:
            self._log("Select an expiration entry first (or double-click a row).")
            return
        lots = group.get("lots") or []
        if len(lots) > 1:
            self._log("This merged entry has multiple shelf/backstock lots — "
                      "opening Details… to choose a lot.")
            self._show_details_group(group)
            return
        entry_id = int(group.get("id") or 0)
        row = self.store.get_entry(entry_id)
        if not row:
            self._log(f"Entry #{entry_id} no longer exists.")
            self.refresh_list()
            return
        self._open_entry_dialog(self._product_for_row(row), entry=row)

    def _throw_away_row(self, row: dict) -> None:
        entry_id = int(row["id"])
        product = self._product_for_row(row)

        def on_save(units: int):
            return self.apply_throwaway(entry_id, units)

        self.modal_open = True
        try:
            dlg = ThrowawayDialog(self, product, row, on_save)
            code = dlg.exec()
        finally:
            self.modal_open = False
            self._buf, self._times = [], []
        saved = dlg.result
        if code == QDialog.DialogCode.Accepted and saved is not None:
            title = product.get("title") or row["upc"]
            thrown = int(saved.get("thrown_away") or 0)
            if thrown > 0:
                self._log(
                    f"Marked thrown away: entry #{entry_id} {title} — "
                    f"{thrown} of {int(saved.get('quantity') or 0)} unit(s) "
                    f"thrown away ({max(0, int(saved.get('quantity') or 0) - thrown)} remaining)")
                self._toast(f"Marked {thrown} thrown away", "success")
            else:
                self._log(f"Cleared thrown-away mark for entry #{entry_id} {title}.")
                self._toast("Cleared thrown-away mark", "info")
            self._sync_inventory_stock(
                saved.get("upc") or row.get("upc") or "",
                product.get("source") or saved.get("source_db") or row.get("source_db") or "",
                log=True)
            self.refresh_list(prefer_id=entry_id)
            self._maybe_sync_auto()
        else:
            self._log("Thrown away cancelled — nothing changed.")
        self.scan_edit.setFocus()

    def _throw_away_selected(self):
        if not self._workflow_write_ok("throw away units"):
            return
        if not self._workflow_perm("canRemoveStock", True):
            self._log("Workflow: throw away units blocked — your account does not "
                      "have permission to remove stock.")
            return
        groups = self.selected_groups()
        if not groups and self.current_group is not None:
            groups = [self.current_group]
        if not groups:
            self._log("Select an expiration entry first, then mark it thrown away.")
            return
        if len(groups) > 1:
            self._throw_away_groups(groups)
            return
        group = groups[0] if groups else self.current_group
        if group is None:
            self._log("Select an expiration entry first, then mark it thrown away.")
            return
        lots = group.get("lots") or []
        if len(lots) > 1:
            self._log("This merged entry has multiple shelf/backstock lots — "
                      "open Details… and choose the lot to mark thrown away.")
            self._show_details_group(group)
            return
        entry_id = int(group.get("id") or 0)
        row = self.store.get_entry(entry_id)
        if not row:
            self._log(f"Entry #{entry_id} no longer exists.")
            self.refresh_list()
            return
        self._throw_away_row(row)

    def _throw_away_groups(self, groups: list[dict]) -> int:
        """Bulk 'Throw away selected': mark every remaining unit thrown away."""
        preview = []
        for group in groups[:6]:
            title = group.get("title") or group.get("upc") or ""
            units = int(group.get("remaining_quantity") or 0)
            preview.append(
                f"{title} — {units} unit(s) · expires {group.get('expiration_date')}")
        if len(groups) > 6:
            preview.append("…")
        prompt = (
            f"Mark all remaining units in {len(groups)} selected entry(ies) as "
            f"thrown away?\n\n" + "\n".join(preview) + "\n\n"
            "Barcode Inventory stock will be updated to match.")
        if not self._confirm_prompt("Throw away selected entries", prompt):
            self._log("Thrown away cancelled — nothing changed.")
            return 0
        changed = 0
        upcs: list[str] = []
        for group in groups:
            lots = group.get("lots") or []
            for lot in lots:
                entry_id = int(lot.get("id") or 0)
                row = self.store.get_entry(entry_id) if entry_id else None
                if not row:
                    continue
                qty = int(row.get("quantity") or 0)
                thrown_now = int(row.get("thrown_away") or 0)
                if qty <= thrown_now:
                    continue
                try:
                    rec = self.store.update_entry(entry_id, thrown_away=qty)
                except ValueError:
                    continue
                if rec is None:
                    continue
                changed += 1
                upc = str(row.get("upc") or "")
                if upc and upc not in upcs:
                    upcs.append(upc)
        if changed:
            self._log(
                f"Marked remaining units thrown away for {len(groups)} selected "
                f"entry(ies) ({changed} lot(s)).")
            self._toast(f"Marked {changed} lot(s) thrown away", "success")
            self._sync_changed_inventory_stocks(upcs, log=True)
            self._maybe_sync_auto()
        else:
            self._log("Selected entries already have all units marked thrown away.")
        self.refresh_list()
        return changed

    def _show_details_selected(self):
        group = self.current_group
        if group is None:
            self._log("Select an expiration entry first to see its details.")
            return
        self._show_details_group(group)

    def _show_details_group(self, group: dict) -> None:
        key = str(group.get("key") or "")
        upc = str(group.get("upc") or "")
        exp = str(group.get("expiration_date") or "")
        product = self.catalog.lookup(upc) or {
            "upc": upc, "title": group.get("title") or "",
            "brand": group.get("brand") or "", "category": group.get("category") or "",
            "size": group.get("size") or "", "source": group.get("source_db") or "",
        }
        title = product.get("title") or upc
        ident = getattr(self, "workflow_identity", None)
        can_write = bool(not ident or self._workflow_perm("canWriteSpoilage", True))
        can_delete = bool(not ident or self._workflow_perm("canDeleteSpoilage", True))

        def on_save_note(note: str):
            ok, payload = self.save_note(upc, exp, note)
            if ok:
                self._log(f"Note saved: {title} — expires {exp} · UPC {upc}")
                self._maybe_sync_auto()
            return ok, payload

        self.modal_open = True
        try:
            dlg = EntryDetailsDialog(self, group, product=product,
                                     on_save_note=on_save_note,
                                     can_write=can_write, can_delete=can_delete)
            dlg.exec()
        finally:
            self.modal_open = False
            self._buf, self._times = [], []
        action = dlg.action
        note_dirty = dlg.note_dirty
        if action:
            kind, lot_id = action
            row = self.store.get_entry(int(lot_id))
            if not row:
                self._log(f"Entry #{lot_id} no longer exists.")
                self.refresh_list()
            elif kind == "edit":
                if self._workflow_write_ok("edit entries"):
                    self._open_entry_dialog(self._product_for_row(row), entry=row)
            elif kind == "throw":
                if self._workflow_write_ok("throw away units"):
                    self._throw_away_row(row)
            elif kind == "delete":
                if (self._workflow_write_ok("delete entries")
                        and self._workflow_perm("canDeleteSpoilage", True)):
                    if self._delete_single_row(row):
                        self.refresh_list(prefer_id=key)
        elif note_dirty:
            self.refresh_list(prefer_id=key)
        self.scan_edit.setFocus()

    def _delete_single_row(self, row: dict) -> bool:
        entry_id = int(row["id"])
        prod = self.catalog.lookup(row["upc"]) or {}
        title = prod.get("title") or "(unknown product)"
        if not self._confirm_prompt(
                "Delete expiration entry",
                f"Delete this entry?\n\n{title}\n"
                f"Expires {row['expiration_date']} · stock {row['quantity']} · "
                f"{row.get('location') or 'backstock'}\nUPC {row['upc']}"):
            return False
        if self.store.delete_entry(entry_id):
            self._log(f"Deleted entry #{entry_id}: {title} — "
                      f"expires {row['expiration_date']} · stock {row['quantity']}")
            self._toast("Deleted entry", "success")
            self._sync_inventory_stock(
                row.get("upc") or "", prod.get("source") or row.get("source_db") or "",
                log=True)
            self._maybe_sync_auto()
            return True
        self.refresh_list()
        return False

    def _delete_selected(self):
        if (not self._workflow_write_ok("delete entries")
                or not self._workflow_perm("canDeleteSpoilage", True)):
            return
        groups = self.selected_groups()
        if not groups and self.current_group is not None:
            groups = [self.current_group]
        if not groups:
            self._log("Select an expiration entry to delete.")
            return
        if len(groups) > 1:
            self._delete_groups(groups)
            return
        group = groups[0]
        lots = group.get("lots") or []
        if len(lots) == 1:
            row = self.store.get_entry(int(group.get("id") or 0))
            if not row:
                self.refresh_list()
                return
            self._delete_single_row(row)
            return
        title = group.get("title") or "(unknown product)"
        shelf = int(group.get("shelf_remaining") or 0)
        back = int(group.get("backstock_remaining") or 0)
        if not self._confirm_prompt(
                "Delete expiration entry",
                f"Delete this entry?\n\n{title}\n"
                f"Expires {group.get('expiration_date')} · stock {shelf + back} "
                f"(Shelf {shelf} · Backstock {back})\n{len(lots)} lot(s)\nUPC {group.get('upc')}"):
            return
        deleted = 0
        for lot in lots:
            if self.store.delete_entry(int(lot.get("id") or 0)):
                deleted += 1
        if deleted:
            self._log(f"Deleted entry: {title} — expires {group.get('expiration_date')} · "
                      f"{deleted} lot(s) removed (Shelf {shelf} · Backstock {back})")
            self._toast(f"Deleted {deleted} lot(s)", "success")
            prod = self.catalog.lookup(group.get("upc")) or {}
            self._sync_inventory_stock(
                group.get("upc") or "",
                prod.get("source") or group.get("source_db") or "", log=True)
            self._maybe_sync_auto()
        self.refresh_list()

    def _delete_groups(self, groups: list[dict]) -> int:
        """Bulk 'Delete selected': remove every lot in the selected groups."""
        preview = []
        for group in groups[:6]:
            title = group.get("title") or group.get("upc") or ""
            preview.append(
                f"{title} — {int(group.get('remaining_quantity') or 0)} unit(s) · "
                f"expires {group.get('expiration_date')}")
        if len(groups) > 6:
            preview.append("…")
        prompt = (f"Delete {len(groups)} selected entry(ies)?\n\n"
                  + "\n".join(preview) + "\n\n"
                  "Barcode Inventory stock will be updated to match.")
        if not self._confirm_prompt("Delete selected entries", prompt):
            return 0
        deleted = 0
        upcs: list[str] = []
        for group in groups:
            for lot in group.get("lots") or []:
                entry_id = int(lot.get("id") or 0)
                if entry_id and self.store.delete_entry(entry_id):
                    deleted += 1
                    upc = str(group.get("upc") or "")
                    if upc and upc not in upcs:
                        upcs.append(upc)
        if deleted:
            self._log(f"Deleted {deleted} selected entry lot(s) "
                      f"from {len(groups)} entry(ies).")
            self._toast(f"Deleted {deleted} lot(s)", "success")
            self._sync_changed_inventory_stocks(upcs, log=True)
            self._maybe_sync_auto()
        self.refresh_list()
        return deleted

    def _audit_stock_selected(self):
        if not self._workflow_write_ok("audit stock"):
            return
        if not self._workflow_perm("canAuditStock", True):
            self._log("Workflow: only admin accounts can use Audit stock.")
            return
        if not self._workflow_perm("canResetStock", True):
            self._log("Workflow: audit stock blocked — your account does not have "
                      "permission to reset or override stock counts.")
            return
        group = self.current_group
        if group is None:
            self._log("Select an expiration entry first, then use Audit stock.")
            return
        upc = str(group.get("upc") or "")
        exp = str(group.get("expiration_date") or "")
        product = self.catalog.lookup(upc) or {
            "upc": upc, "title": group.get("title") or "",
            "brand": group.get("brand") or "", "category": group.get("category") or "",
            "size": group.get("size") or "", "source": group.get("source_db") or "",
        }
        source_label = product.get("source") or group.get("source_db") or ""

        def on_save(shelf: int, back: int):
            return self.apply_stock_audit(upc, exp, shelf, back, source_label)

        self.modal_open = True
        try:
            dlg = StockAuditDialog(self, product, group, on_save)
            code = dlg.exec()
        finally:
            self.modal_open = False
            self._buf, self._times = [], []
        saved = dlg.result
        if code == QDialog.DialogCode.Accepted and saved is not None:
            title = product.get("title") or upc
            shelf = int(saved.get("shelf") or 0)
            back = int(saved.get("backstock") or 0)
            self._log(
                f"Stock audit saved: {title} — expires {exp} · "
                f"Shelf {shelf} · Backstock {back} · Total {shelf + back} unit(s)")
            self._toast(f"Stock audit saved: total {shelf + back} unit(s)", "success")
            inv = saved.get("inventory") or {}
            if inv.get("updated"):
                self._log(
                    f"Barcode Inventory stock updated to match: "
                    f"Shelf {inv.get('shelf_stock', 0)} · "
                    f"Backstock {inv.get('back_stock', 0)} · "
                    f"Total {inv.get('quantity_on_hand', 0)}")
            elif inv.get("error"):
                self._log(f"Barcode Inventory stock update warning: {inv['error']}")
            self.refresh_list(prefer_id=group.get("key"))
            self._maybe_sync_auto()
        else:
            self._log("Stock audit cancelled — nothing changed.")
        self.scan_edit.setFocus()

    # ── inventory check wizard + audit-override deep link ────────────
    def open_inventory_check_deeplink(self, upc: str, shelf=None,
                                      backstock=None, total=None) -> None:
        # Deep links arrive from Barcode Inventory audit overrides; match Tk
        # and let the inventory-check flow run even with a last-known/read-only
        # workflow identity.
        code = sd.normalize_code(str(upc or "")) or str(upc or "").strip()
        self.catalog.reload()
        product = self.catalog.lookup(code)
        if not product:
            self._log(f"{code}: inventory check link — not found in reference databases")
            QApplication.beep()
            return
        prefill = None
        if shelf is not None or backstock is not None or total is not None:
            try:
                sh = max(0, int(shelf or 0))
                bk = max(0, int(backstock or 0))
                tt = max(0, int(total if total is not None else sh + bk))
                prefill = {"shelf": sh, "backstock": bk, "total": tt}
            except (TypeError, ValueError):
                prefill = None
        if self.scan_mode != "inventory":
            self.scan_mode = "inventory"
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentText("Inventory check")
            self.mode_combo.blockSignals(False)
            self.scan_hint.setText("Inventory check: shelf/backstock → total → date lots")
        self._log(f"{code}  {product.get('title') or '(no title)'}  "
                  f"[{product.get('source', '')}] — inventory check link")
        self._open_inventory_check_dialog(product, prefill=prefill)

    def _open_inventory_check_dialog(self, product: dict, prefill=None):
        upc = product["upc"]
        stock = self.store.stock_by_location(upc)
        parity: dict = {}

        def on_complete(location: str, lots: list[dict]):
            return self.complete_inventory_check(product, location, lots, parity)

        self.modal_open = True
        try:
            dlg = InventoryCheckDialog(self, product, on_complete,
                                       stock=stock, prefill=prefill)
            code = dlg.exec()
        finally:
            self.modal_open = False
            self._buf, self._times = [], []
        saved = dlg.result
        if code == QDialog.DialogCode.Accepted and saved is not None:
            loc = dlg.location
            rows = self.store.list_entries()
            mine = [r for r in rows if r["upc"] == upc
                    and (r.get("location") or "backstock") == loc]
            units = sum(int(r.get("quantity") or 0) for r in mine)
            self._log(
                f"Inventory check ({loc}): "
                f"{product.get('title') or upc} — stock {units} unit(s) "
                f"across {len(mine)} lot(s) [{product.get('source', '')}]")
            self._toast(f"Inventory check saved: {units} unit(s) ({loc})", "success")
            if parity.get("updated"):
                self._log(
                    f"Barcode Inventory stock updated to match: "
                    f"Shelf {parity.get('shelf_stock', 0)} · "
                    f"Backstock {parity.get('back_stock', 0)} · "
                    f"Total {parity.get('quantity_on_hand', 0)}")
            elif parity.get("error"):
                self._log(f"Barcode Inventory stock update warning: {parity['error']}")
            self.refresh_list()
            self._maybe_sync_auto()
        else:
            self._log("Inventory check cancelled — nothing changed.")
        self.scan_edit.setFocus()

    # ── Trash can (deleted entries kept 14 days) ─────────────────────
    def _update_trash_button(self) -> None:
        btn = getattr(self, "trash_btn", None)
        if btn is None:
            return
        try:
            count = int(self.store.trash_count())
        except Exception:
            count = 0
        label = "Trash can…" if count <= 0 else f"Trash can ({count})…"
        if btn.text() != label:
            btn.setText(label)

    def _show_trash_dialog(self) -> None:
        if not self._workflow_perm("canDeleteSpoilage", True):
            self._log("Workflow: admin or manager permission is required to open the Trash can.")
            return
        self.modal_open = True
        restored_any = False
        try:
            dlg = TrashDialog(
                self, self.store, self.catalog,
                on_restored=self._after_trash_restored,
                can_restore=self._workflow_perm("canDeleteSpoilage", True))
            dlg.exec()
            if dlg.last_message:
                self._log(dlg.last_message)
                restored_any = dlg.last_message.startswith("Restored ")
        finally:
            self.modal_open = False
            self._buf, self._times = [], []
        self._update_trash_button()
        self.refresh_list()
        if restored_any:
            self._maybe_sync_auto()
        self.scan_edit.setFocus()

    def _after_trash_restored(self, entries: list[dict]) -> None:
        upcs: set[str] = set()
        for entry in entries or []:
            upc = str(entry.get("upc") or "")
            if upc:
                upcs.add(upc)
            product = self.catalog.lookup(upc) or {}
            title = product.get("title") or entry.get("title") or upc or "(unknown product)"
            self._log(
                f"Restored from Trash: {title} · UPC {upc} · expires {entry.get('expiration_date')} · "
                f"stock {entry.get('quantity')} unit(s)")
        if upcs:
            self._sync_changed_inventory_stocks(sorted(upcs), log=False)
        self.refresh_list()

    # ── undo history ─────────────────────────────────────────────────
    def _show_undo_history(self) -> None:
        if not self._workflow_write_ok("undo changes"):
            return
        self.modal_open = True
        try:
            dlg = UndoHistoryDialog(self, self.store, on_undone=self._after_undo_history)
            dlg.exec()
        finally:
            self.modal_open = False
            self._buf, self._times = [], []
        self.scan_edit.setFocus()

    def _after_undo_history(self, ok: bool, message: str) -> None:
        self._log(message)
        if ok:
            upcs = sorted({str(r.get("upc") or "") for r in self.store.list_entries()
                           if r.get("upc")})
            self._sync_changed_inventory_stocks(upcs, log=False)
            self.refresh_list()
            self._maybe_sync_auto()

    # ── report / export / reload ─────────────────────────────────────
    def _show_report(self) -> None:
        today = date.today()
        entries = sd.expiring_entries(self.store, self.catalog, today=today,
                                      days_ahead=sd.REPORT_DAYS)
        text = sd.daily_report_text(entries, today=today, days_ahead=sd.REPORT_DAYS)
        subtitle = (f"{len(entries)} item(s) expiring in the coming week "
                    f"({sd.REPORT_DAYS + 1} days) — {today.isoformat()}")
        self.modal_open = True
        try:
            dlg = ReportDialog(self, text, subtitle)
            dlg.exec()
        finally:
            self.modal_open = False
            self._buf, self._times = [], []
        self.scan_edit.setFocus()

    def write_export(self, path: str, fmt: str) -> tuple[bool, str]:
        rows = self._filtered_rows(sorted_for_display=False)
        if not rows:
            return False, "Nothing to export — no expiration entries match."
        rows = sorted(rows, key=lambda r: (r["expiration_date"], r["id"]))
        ok, message, _count = self._write_export_file(path, fmt, rows)
        return ok, message

    def _write_export_file(self, path: str, fmt: str, rows: list[dict]):
        out_rows = sd.export_rows(rows)
        try:
            if fmt == "json":
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(out_rows, fh, indent=2, ensure_ascii=False)
            else:
                with open(path, "w", newline="", encoding="utf-8") as fh:
                    writer = csv.DictWriter(fh, fieldnames=list(sd.EXPORT_FIELDS))
                    writer.writeheader()
                    writer.writerows({k: sd.csv_safe(v) for k, v in row.items()}
                                     for row in out_rows)
        except OSError as exc:
            return False, f"Export failed: {exc}", 0
        return True, f"Exported {len(rows)} entries to {path}", len(rows)

    def _export(self, fmt: str) -> None:
        rows = self._filtered_rows(sorted_for_display=False)
        if not rows:
            self._log("Nothing to export — no expiration entries match.")
            return
        default = f"spoilage-{date.today():%Y%m%d}.{fmt}"
        path, _ = QFileDialog.getSaveFileName(
            self, f"Export spoilage entries as {fmt.upper()}",
            str(Path.home() / default), f"{fmt.upper()} (*.{fmt})")
        if not path:
            return
        ok, message = self.write_export(path, fmt)
        self._log(message)

    def _selected_export_rows(self) -> list[dict]:
        groups = self.selected_groups()
        if not groups and self.current_group is not None:
            groups = [self.current_group]
        rows: list[dict] = []
        for group in groups:
            for lot in group.get("lots") or []:
                rows.append(lot)
        rows.sort(key=lambda r: (
            str(r.get("expiration_date") or ""), int(r.get("id") or 0)))
        return rows

    def export_selected_to(self, path: str, fmt: str) -> tuple[bool, str]:
        if not self._workflow_perm("canExport", True):
            message = "Workflow: export is not allowed for this account."
            self._log(message)
            return False, message
        rows = self._selected_export_rows()
        if not rows:
            message = "Nothing to export — select at least one entry."
            self._log(message)
            return False, message
        ok, message, count = self._write_export_file(path, fmt, rows)
        if ok:
            message = f"Exported {count} selected entries to {path}"
            self._toast(f"Exported {count} selected entries", "success")
        self._log(message)
        return ok, message

    def _export_selected(self, fmt: str) -> None:
        if not self._workflow_perm("canExport", True):
            self._log("Workflow: export is not allowed for this account.")
            return
        rows = self._selected_export_rows()
        if not rows:
            self._log("Nothing to export — select at least one entry.")
            return
        default = f"spoilage-selected-{date.today():%Y%m%d}.{fmt}"
        path, _ = QFileDialog.getSaveFileName(
            self, f"Export selected spoilage entries as {fmt.upper()}",
            str(Path.home() / default), f"{fmt.upper()} (*.{fmt})")
        if not path:
            return
        self.export_selected_to(path, fmt)

    def _reload_reference(self) -> None:
        self.catalog.reload()
        self._refresh_source_choices()
        self.refresh_list(prefer_id=self._selected_id())
        labels = ", ".join(self.catalog.labels) or "none"
        self._log(f"Reference reloaded: {self.catalog.product_count} products "
                  f"from {len(self.catalog.labels)} database(s) [{labels}] — "
                  f"{self.catalog.reference_dir}")
        for err in self.catalog.errors:
            self._log(f"Reference warning: {err}")

    # ── report email + sync workers ──────────────────────────────────
    def _sync_summary(self, trigger: str, cloud_res: dict | None) -> str:
        if not cloud_res:
            return ""
        applied = cloud_res.get("applied") or {}
        bits = []
        for key in ("created", "updated", "deleted", "conflicts"):
            n = int(applied.get(key) or 0)
            if n:
                bits.append(f"conflict(s) {n}" if key == "conflicts"
                            else f"{key} {n}")
        for key, label in (("inserted_local", "pulled new"),
                           ("updated_local", "pulled changes"),
                           ("removed_local", "removed cloud-deleted")):
            n = int(cloud_res.get(key) or 0)
            if n:
                bits.append(f"{label} {n}")
        if bits:
            return (f"Cloud sync ({trigger}): " + ", ".join(bits) +
                    f" — {cloud_res.get('cloud_entries', 0)} cloud entries")
        return f"Cloud sync ({trigger}): up to date ({cloud_res.get('cloud_entries', 0)} entries)"

    def _edit_recipients(self) -> None:
        if not self._workflow_perm("canManageRecipients", True):
            return
        try:
            cfg = self._load_mail_config()
            current = list(cfg.to_addrs)
            send_time = cfg.daily_time
            frequency = getattr(cfg, "frequency", sm.DEFAULT_FREQUENCY)
        except Exception:
            current, send_time, frequency = [], sm.DEFAULT_DAILY_TIME, sm.DEFAULT_FREQUENCY

        cloud_cfg = None
        cloud_on = False
        try:
            cloud_cfg = self._load_sync_config()
            cloud_on = bool(ss.cloud_configured(cloud_cfg))
        except Exception:
            cloud_on = False
        if cloud_on:
            try:
                info = self._fetch_report_settings_cloud(config=cloud_cfg, timeout=10)
                if isinstance(info, dict):
                    effective = (info.get("effective") or info.get("recipients")
                                 or info.get("fallback") or [])
                    if effective:
                        current = list(effective)
                    sch = info.get("schedule") or {}
                    if sch.get("send_time"):
                        send_time = str(sch["send_time"])
                    if sch.get("frequency"):
                        frequency = str(sch["frequency"])
            except Exception as exc:
                self._log(f"Could not load cloud report schedule (using local config): {exc}")

        def on_save(raw: str, new_time: str, new_frequency: str):
            try:
                emails = sm.save_mail_settings(
                    raw, daily_time=new_time, frequency=new_frequency,
                    daily_auto=True, path=str(self.mail_config_path))
            except (OSError, ValueError) as exc:
                return False, f"Could not save recipients: {exc}"
            if cloud_on:
                try:
                    res = self._save_report_settings_cloud(
                        emails, new_time, new_frequency,
                        config=cloud_cfg, timeout=10)
                    if isinstance(res, dict) and res.get("schedule"):
                        sch = res["schedule"]
                        self._log(
                            "Cloud report schedule saved: "
                            f"{sm.frequency_label(sch.get('frequency'))} at "
                            f"{sch.get('send_time')} — {len(emails)} recipient(s)")
                    else:
                        self._log(
                            "Cloud report schedule saved: "
                            f"{sm.frequency_label(new_frequency)} at "
                            f"{new_time} — {len(emails)} recipient(s)")
                except Exception as exc:
                    return False, (
                        "Saved locally, but cloud schedule update failed: "
                        f"{exc}")
            self._log(
                "Report recipients saved: "
                + (", ".join(emails) if emails else "(none)")
                + f" · {sm.frequency_label(new_frequency)} at {new_time}")
            return True, {"emails": emails, "send_time": new_time,
                          "frequency": new_frequency}

        self.modal_open = True
        try:
            dlg = RecipientsDialog(self, current, on_save,
                                   daily_time=send_time, frequency=frequency)
            dlg.exec()
        finally:
            self.modal_open = False
            self._buf, self._times = [], []
        self.scan_edit.setFocus()

    def _log_config_state(self) -> None:
        try:
            mcfg = self._load_mail_config()
            if mcfg.configured:
                freq = sm.frequency_label(getattr(mcfg, "frequency", "daily"))
                self._log(
                    f"Daily email: on — {freq} at {mcfg.daily_time} → "
                    f"{', '.join(mcfg.to_addrs)} "
                    "(cloud scheduler when connected, else local auto-check + button)")
            else:
                self._log("Daily email: off — create spoilage-mail.json "
                          "(see spoilage-mail.example.json)")
        except Exception as exc:
            self._log(f"Daily email config error: {exc}")
        try:
            scfg = self._load_sync_config()
            cloud_on = bool(ss.cloud_configured(scfg))
            github_on = bool(scfg.configured and scfg.enabled and not scfg.problems())
            if cloud_on:
                web_url, _token, _actor, _device = ss.resolve_cloud(scfg)
                target = f"D1 {web_url}"
                if github_on:
                    target += f" + backup {scfg.repo}"
                self._log(f"Cloud sync: on → {target} "
                          "(auto-push/pull when online and before exit)")
            elif github_on:
                self._log(f"Cloud sync: on → backup {scfg.repo} "
                          "(auto-upload when online and before exit)")
            else:
                self._log("Cloud sync: off — create spoilage-sync.json "
                          "(see spoilage-sync.example.json)")
        except Exception as exc:
            self._log(f"Cloud sync config error: {exc}")

    def _schedule_background_tick(self) -> None:
        if self._shutting_down or not self._auto_timer_enabled:
            return
        if self._tick_timer is None:
            self._tick_timer = QTimer(self)
            self._tick_timer.setSingleShot(True)
            self._tick_timer.timeout.connect(self._background_tick)
        self._tick_timer.start(15000)

    def _background_tick(self) -> None:
        if self._shutting_down:
            return
        self._check_scheduled_email()
        self._maybe_sync_auto()
        self._schedule_background_tick()

    # -- email ---------------------------------------------------------
    def _start_email_worker(self, trigger: str = "manual") -> None:
        try:
            cfg = self._load_mail_config()
        except Exception as exc:
            self._log(f"Email failed ({trigger}): {exc}")
            return
        problems = cfg.problems()
        if problems:
            self._log("Email not configured: " + "; ".join(problems)
                      + f" — edit Email recipients or create {self.mail_config_path}")
            return
        if self._email_busy:
            if trigger == "manual":
                self._log("Email is already being sent…")
            return
        self._email_busy = True
        self._last_email_attempt = time.monotonic()
        today = date.today()
        entries = sd.expiring_entries(self.store, self.catalog, today=today,
                                      days_ahead=sd.REPORT_DAYS)

        def work():
            out = {"messages": [], "error": None}
            send_cfg = cfg
            cloud_cfg = None
            cloud_on = False
            try:
                cloud_cfg = self._load_sync_config()
                cloud_on = bool(ss.cloud_configured(cloud_cfg))
            except Exception:
                cloud_on = False
            if cloud_on:
                try:
                    info = self._fetch_report_settings_cloud(config=cloud_cfg, timeout=10)
                    if isinstance(info, dict):
                        effective = info.get("effective") or info.get("recipients") or []
                        if effective:
                            send_cfg = replace(cfg, to_addrs=list(effective))
                except Exception as exc:
                    out["messages"].append(
                        "Cloud recipient list unavailable, using local mail config: "
                        f"{exc}")
            try:
                res = self._email_send(send_cfg, entries, today=today,
                                       days_ahead=sd.REPORT_DAYS)
                now_local = datetime.now()
                try:
                    self.store.set_meta("last_daily_email_date", today.isoformat())
                    self.store.set_meta(
                        "last_daily_email_at",
                        now_local.isoformat(timespec="seconds"))
                except Exception:
                    pass
                if cloud_on:
                    try:
                        self._mark_report_sent_cloud(config=cloud_cfg, timeout=8)
                    except Exception:
                        pass
                subject = (res or {}).get("subject", "")
                sent_to = (res or {}).get("sent_to", "")
                out["messages"].append(
                    f"Email sent ({trigger}): {subject} → {sent_to}")
            except Exception as exc:
                out["error"] = f"Email failed ({trigger}): {exc}"
            return out

        def done(res):
            self._email_busy = False
            res = res or {}
            for msg in res.get("messages") or []:
                self._log(msg)
            if res.get("error"):
                self._log(res["error"])
                self._toast("Email failed", "error")
            elif res.get("messages"):
                self._toast("Report email sent", "success")

        def failed(message: str):
            self._email_busy = False
            self._log(f"Email failed ({trigger}): {message}")
            self._toast(f"Email failed: {message}", "error")

        start_worker(self, work, on_done=done, on_error=failed)

    def _send_email_now(self) -> None:
        if not self._workflow_perm("canSendReportEmail", True):
            return
        if self._email_busy:
            self._log("Email is already being sent…")
            return
        try:
            cfg = self._load_mail_config()
        except Exception as exc:  # noqa: BLE001 - shown/logged in GUI
            self._log(f"Email failed (manual): {exc}")
            return
        problems = cfg.problems()
        if problems:
            self._log("Email not configured: " + "; ".join(problems)
                      + f" — edit Email recipients or create {self.mail_config_path}")
            return
        recipients = ", ".join(getattr(cfg, "to_addrs", []) or []) or (
            "cloud recipient list when connected")
        summary = f"Recipients: {recipients}\nReport source: {self.store.path}"
        if not self.confirm_send_email(summary):
            self._log("Manual email send cancelled.")
            return
        self._start_email_worker(trigger="manual")

    def _check_scheduled_email(self) -> None:
        if not self.preferences.get("scheduled_email"):
            return
        if self._email_busy:
            return
        try:
            cloud_cfg = self._load_sync_config()
            if ss.cloud_configured(cloud_cfg):
                # The Worker cron scheduler owns daily emails when cloud sync
                # is connected, so the desktop app never sends duplicates.
                return
        except Exception:
            pass
        try:
            cfg = self._load_mail_config()
        except Exception:
            return
        if not cfg.configured or not getattr(cfg, "daily_auto", True):
            return
        now = datetime.now()
        last = (self.store.get_meta("last_daily_email_at", "") or
                self.store.get_meta("last_daily_email_date", "") or "")
        try:
            due = sm.schedule_due(
                now, cfg.daily_time,
                getattr(cfg, "frequency", sm.DEFAULT_FREQUENCY), last)
        except ValueError:
            return
        if due:
            # Back off scheduled retries after a failure (manual send is
            # unaffected): don't hammer the server every tick.
            if time.monotonic() - self._last_email_attempt < 300.0:
                return
            freq = sm.frequency_label(getattr(cfg, "frequency", "daily"))
            self._log(f"Scheduled email due ({freq} at {cfg.daily_time}) — "
                      "sending report…")
            self._start_email_worker(trigger="scheduled")

    # -- cloud sync (D1 push/pull + GitHub backup) -----------------------
    def _maybe_sync_auto(self) -> None:
        if not self.preferences.get("auto_sync"):
            return
        if self._sync_busy or self._shutting_down:
            return
        try:
            cfg = self._load_sync_config()
        except Exception:
            return
        try:
            cloud_on = bool(ss.cloud_configured(cfg))
            github_on = bool(cfg.configured and cfg.enabled and not cfg.problems())
        except Exception:
            return
        if not cloud_on and not github_on:
            return
        dirty = self.store.get_meta("dirty", "0") == "1"
        now = time.monotonic()
        if dirty:
            if now - self._last_sync_attempt < 5.0:
                return
            self._start_sync_worker(trigger="auto", cfg=cfg)
            return
        if cloud_on:
            # Periodic pull keeps the desktop table in parity with web/D1
            # even when this device made no local changes.
            if now - self._last_cloud_pull_attempt < 15.0:
                return
            self._last_cloud_pull_attempt = now
            self._start_sync_worker(trigger="pull", cfg=cfg)

    def _backup_sync_message(self, trigger: str, github_res: dict) -> str:
        msg = (f"Backup sync ({trigger}): uploaded "
               f"{len(github_res.get('files', []))} files to "
               f"{github_res.get('repo', '')}")
        if "report_count" in github_res:
            msg += f" ({github_res.get('report_count')} expiring items)"
        msg += f" at {github_res.get('uploaded_at', '')}"
        return msg

    def _start_sync_worker(self, trigger: str = "manual", cfg=None) -> None:
        if cfg is None:
            try:
                cfg = self._load_sync_config()
            except Exception as exc:
                if trigger == "manual":
                    self._log(f"Cloud sync not configured: {exc}")
                return
        try:
            cloud_on = bool(ss.cloud_configured(cfg))
            github_problems = cfg.problems()
            github_on = bool(getattr(cfg, "configured", False)
                             and getattr(cfg, "enabled", False)
                             and not github_problems)
        except Exception as exc:
            if trigger == "manual":
                self._log(f"Cloud sync not configured: {exc}")
            return
        if not cloud_on and not github_on:
            if trigger == "manual":
                self._log("Cloud sync not configured: "
                          + ("; ".join(github_problems) if github_problems
                             else "disabled in the sync config"))
            return
        if self._sync_busy:
            if trigger == "manual":
                self._log("Cloud sync is already in progress…")
            return
        self._sync_busy = True
        self._last_sync_attempt = time.monotonic()
        if cloud_on:
            self._last_cloud_pull_attempt = self._last_sync_attempt
        store = self.store
        catalog = self.catalog
        rev_before = str(store.get_meta("revision", "0") or "0")
        was_dirty = store.get_meta("dirty", "0") == "1"

        def work():
            out = {"cloud": None, "cloud_err": None, "github": None,
                   "github_err": None, "changed_upcs": [],
                   "cloud_changed": False, "was_dirty": was_dirty}
            cloud_res = None
            github_res = None
            cloud_err = None
            github_err = None
            if cloud_on:
                try:
                    cloud_res = self._cloud_sync_fn(config=cfg, store=store,
                                                    catalog=catalog)
                except Exception as exc:
                    cloud_err = str(exc)
            cloud_changed = bool(
                cloud_res and (cloud_res.get("changed_local") or
                               any((cloud_res.get("applied") or {}).get(k)
                                   for k in ("created", "updated", "deleted")) or
                               cloud_res.get("deleted_sent")))
            if cloud_res and cloud_res.get("changed_local"):
                changed_upcs = cloud_res.get("changed_upcs") or []
                if changed_upcs:
                    out["changed_upcs"] = changed_upcs
            should_backup = github_on and (
                trigger == "manual" or was_dirty or cloud_changed)
            if should_backup:
                try:
                    github_res = self._github_sync_fn(
                        config=cfg, store=store, catalog=catalog)
                except Exception as exc:
                    github_err = str(exc)
            if cloud_on and not github_on and not cloud_err:
                # No GitHub backup configured: clear dirty once cloud push
                # succeeded and no local write happened during the request.
                if str(store.get_meta("revision", "0") or "0") == rev_before:
                    store.set_meta("dirty", "0")
            out.update({
                "cloud": cloud_res, "cloud_err": cloud_err,
                "github": github_res, "github_err": github_err,
                "cloud_changed": cloud_changed,
            })
            return out

        def done(res):
            self._sync_busy = False
            res = res or {}
            cloud_res = res.get("cloud")
            github_res = res.get("github")
            cloud_err = res.get("cloud_err")
            github_err = res.get("github_err")
            cloud_changed = bool(res.get("cloud_changed"))
            if res.get("was_dirty"):
                was_dirty_flag = True
            else:
                was_dirty_flag = False
            if res.get("changed_upcs"):
                self._sync_changed_inventory_stocks(res["changed_upcs"], log=False)
            if cloud_err:
                should_log = (not self._sync_fail_logged or trigger == "manual")
                if should_log:
                    self._sync_fail_logged = True
                    msg = f"Cloud sync ({trigger}) unavailable: {cloud_err}"
                    if trigger in ("auto", "pull"):
                        msg += " — will retry automatically when online."
                    self._log(msg)
                if github_res is not None:
                    self._log(self._backup_sync_message(trigger, github_res))
                if github_err and (not self._sync_fail_logged or trigger == "manual"):
                    self._sync_fail_logged = True
                    self._log(f"Backup sync ({trigger}) unavailable: {github_err}")
            elif github_err:
                should_log = (not self._sync_fail_logged or trigger == "manual")
                if cloud_res is not None:
                    msg = self._sync_summary(trigger, cloud_res)
                    if trigger == "manual" or cloud_changed or was_dirty_flag:
                        self._log(msg)
                    if cloud_res.get("changed_local"):
                        self.refresh_list()
                if should_log:
                    self._sync_fail_logged = True
                    self._log(
                        f"Backup sync ({trigger}) unavailable: {github_err} "
                        "— D1 sync still succeeded; will retry automatically.")
            else:
                self._sync_fail_logged = False
                if cloud_res is not None:
                    msg = self._sync_summary(trigger, cloud_res)
                    quiet = (trigger == "pull" and not cloud_changed
                             and not cloud_res.get("conflicts")
                             and not cloud_res.get("errors"))
                    if trigger == "manual" or not quiet:
                        self._log(msg)
                        if trigger == "manual":
                            self._toast("Synced", "success")
                    conflicts = cloud_res.get("conflicts") or []
                    if conflicts:
                        fields = sorted({
                            str(c.get("label") or c.get("field"))
                            for c in conflicts})
                        self._log(
                            "Cloud sync kept cloud value(s) for conflicting "
                            "field(s): " + ", ".join(fields))
                    if cloud_res.get("changed_local"):
                        self.refresh_list()
                if github_res is not None:
                    self._log(self._backup_sync_message(trigger, github_res))

        def failed(message: str):
            self._sync_busy = False
            self._log(f"Cloud sync ({trigger}) unavailable: {message}")
            if trigger == "manual":
                self._toast("Sync failed", "error")

        start_worker(self, work, on_done=done, on_error=failed)

    def _sync_now(self) -> None:
        if not self._workflow_perm("canSyncWrite", True):
            return
        self._start_sync_worker(trigger="manual")

    def shutdown(self) -> None:
        """Stop timers and attempt a final cloud sync before exiting."""
        if self._shutting_down:
            return
        self._shutting_down = True
        if self._tick_timer is not None:
            try:
                self._tick_timer.stop()
            except Exception:
                pass
        try:
            cfg = self._load_sync_config()
            cloud_on = bool(ss.cloud_configured(cfg))
            github_on = bool(cfg.configured and cfg.enabled and not cfg.problems())
            dirty = self.store.get_meta("dirty", "0") == "1"
            cloud_needs = cloud_on and (
                dirty or bool(self.store.list_sync_deleted())
                or any(not int(r.get("cloud_rev") or 0)
                       for r in self.store.list_entries()))
            if cloud_needs or (github_on and dirty):
                self._log("Shutting down — final cloud sync…")
                done = threading.Event()
                result: dict = {}

                def work():
                    try:
                        if cloud_on:
                            result["cloud"] = self._cloud_sync_fn(
                                config=cfg, store=self.store,
                                catalog=self.catalog)
                        if github_on and (dirty or cloud_needs):
                            result["github"] = self._github_sync_fn(
                                config=cfg, store=self.store,
                                catalog=self.catalog)
                    except Exception as exc:
                        result["err"] = str(exc)
                    finally:
                        done.set()

                threading.Thread(target=work, daemon=True,
                                 name="spoilage-sync-exit").start()
                done.wait(timeout=8.0)
        except Exception:
            pass
        try:
            self.store.close()
        except Exception:
            pass

    def closeEvent(self, event):
        try:
            app = QApplication.instance()
            app.removeEventFilter(self.key_filter)
        except Exception:
            pass
        try:
            self.shutdown()
        except Exception:
            pass
        super().closeEvent(event)


# ── CLI entry point ──────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Spoilage Tracker (PySide6)")
    parser.add_argument("--store", default=None,
                        help="spoilage SQLite path (default: spoilage.db next to the scripts)")
    parser.add_argument("--reference-dir", default=None,
                        help="barcode-inventory databases dir (default: sibling "
                             "barcode-inventory/databases)")
    parser.add_argument("--no-parity", action="store_true",
                        help="disable writing stock parity to the reference DBs")
    parser.add_argument("--inventory-check", default=None, metavar="UPC",
                        help="deep-link: open the inventory check dialog for this UPC")
    parser.add_argument("--shelf", type=int, default=None)
    parser.add_argument("--backstock", type=int, default=None)
    parser.add_argument("--total", type=int, default=None)
    parser.add_argument("--shot", default=None, metavar="PATH",
                        help="render, save a screenshot of the window to PATH, then exit")
    parser.add_argument("--mail-config", default=None, metavar="PATH",
                        help="local spoilage-mail.json path "
                             "(default: spoilage-mail.json next to the scripts)")
    parser.add_argument("--sync-config", default=None, metavar="PATH",
                        help="local spoilage-sync.json path "
                             "(default: spoilage-sync.json next to the scripts)")
    parser.add_argument("--workflow-session", default=None, metavar="PATH",
                        help="workflow session cache path "
                             "(default: workflow-session.json next to the scripts)")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    store_path = args.store or None
    ref_dir = args.reference_dir or None

    app = QApplication(sys.argv if argv is None else [sys.argv[0]])
    apply_theme(app)

    deeplink = None
    if args.inventory_check:
        deeplink = {
            "upc": args.inventory_check,
            "shelf": args.shelf,
            "backstock": args.backstock,
            "total": args.total,
        }
    window = SpoilageMainWindow(
        store_path=store_path, reference_dir=ref_dir,
        parity=not args.no_parity, deeplink=deeplink,
        mail_config_path=args.mail_config, sync_config_path=args.sync_config,
        workflow_session_path=args.workflow_session,
    )
    window.show()
    if args.shot:
        def _shot():
            ok = window.grab().save(args.shot)
            print(f"SHOT {args.shot} {ok}", flush=True)
            app.quit()
        QTimer.singleShot(900, _shot)
    if args.shot:
        QTimer.singleShot(180_000, app.quit)  # safety exit for screenshot runs only
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
