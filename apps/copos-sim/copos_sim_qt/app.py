#!/usr/bin/env python3
"""CoPOS Clone — PySide6 port of the clean-room CoPOS terminal simulator.

A blue-screen text-mode Qt front end over the upstream ``CoPOSSim`` data layer
(``copos-sim/copos_sim_db.py`` + ``copos_sources.py``), styled after the real
CoPOS terminal screens (deep royal-blue background, white monospaced text, cyan
active input fields, ``[4.1]`` / ``>>> Title <<<`` headers, numeric command
prompt and the light ``You Can:`` choice bar at the bottom).

Two data sources, switchable from the top SOURCE bar or ``switch_source()``:

  ``copos``  the simulator's own CoPOS database (read/write) — import CoPOS
             exports, ring sales, edit items.
  ``app``    a READ-ONLY CoPOS-style view over the user's barcode-inventory
             SQLite databases (``--app-db`` or the sibling repo's
             ``databases`` folder): see the app catalog in the CoPOS screens
             without writing to the app databases.

Menu paths mirror the documented CoPOS menu numbering (1 Register, 3 Reports,
4 Database, 6 Inventory, 8 Pricing/Margin, 9 System, 10 Other, 11 Help).
Receivables (2), Special Orders (5) and Membership (7) open an explanatory
page.  Every read/write goes through the unchanged upstream data modules so DB
parity with the Tk simulator holds.
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
for _p in (str(HERE), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from suiteqt.dialogs import DiagnosticsDialog, TextReportDialog
from suiteqt.prefs import WindowState, ui_settings
from suiteqt.shortcuts import add_shortcut, install_search_shortcuts, shortcut_help_text
from copos_bridge import default_app_db_dir, simdb, sources
import copos_reference as copos_ref
import copos_reconcile as copos_recon
from copos_models import (
    CATEGORY_SORT_KEYS,
    INVENTORY_SORT_KEYS,
    ITEM_SORT_KEYS,
    LOCATION_SORT_KEYS,
    MAX_TABLE_ROWS,
    category_columns,
    fmt_money,
    fmt_num,
    inventory_columns,
    item_columns,
    location_columns,
    row_val,
    sort_rows_for,
    toggle_sort,
)
from copos_style import (
    BAR_FG,
    FG,
    FG_DIM,
    GREEN,
    MUTED,
    WARN,
    apply_copos_theme,
    bar_button,
    entry,
    label,
    menu_button,
    mono_font,
    set_selected,
    text_view,
)
from suiteqt.models import (
    ListTableModel,
    autosize_columns,
    configure_table_view,
    set_sort_indicator,
)
from suiteqt.tableview import install_table_copy, notify
from suiteqt.widgets import StatusPillDelegate

CoPOSSim = simdb.CoPOSSim
parse_number = simdb.parse_number
today_iso = simdb.today_iso
us_date = simdb.us_date
AppCatalogSource = sources.AppCatalogSource
SourceUnavailable = sources.SourceUnavailable

DEFAULT_DB_PATH = REPO / "copos-sim.db"

# Same 4.1.1 item form fields as the Tk simulator (25 fields, two columns).
ITEM_FORM_FIELDS = [
    ("code", "Item Code"),
    ("description", "Description"),
    ("brand_code", "Brand"),
    ("vendor_code", "Vendor"),
    ("category_code", "Category"),
    ("department", "Department"),
    ("item_units", "Units of Sale (EA/LBS)"),
    ("pack_size", "Pack Size"),
    ("random_weight", "Random Weight? Y/N"),
    ("food_item", "Food Item? Y/N"),
    ("taxable", "Taxable? Y/N"),
    ("discountable", "Discountable? Y/N"),
    ("ebt_eligible", "EBT Eligible? Y/N"),
    ("active", "Active? Y/N"),
    ("qty_on_hand", "Qty On Hand"),
    ("reorder_level", "Re-Order Level"),
    ("location", "Location"),
    ("unit_cost", "Unit Cost"),
    ("margin", "Margin %"),
    ("unit_srp", "Unit SRP / Item Price"),
    ("sale_price", "Sale Price"),
    ("sale_starts", "Sale Starts"),
    ("sale_ends", "Sale Ends"),
    ("alt_code", "Alt / Scan Code"),
    ("receipt_desc", "Receipt Description"),
]
NUMERIC_FORM_FIELDS = {
    "qty_on_hand", "reorder_level", "unit_cost", "margin", "unit_srp", "sale_price",
}

HELP_TEXT = (
    "CoPOS clean-room simulator — blue-screen clone of the CoPOS terminal\n"
    "========================================================================\n"
    "Not affiliated with CoPOS. Implemented from CoPOS's public templates, manual and\n"
    "knowledge-base screenshots; no CoPOS code or binaries are included.\n\n"
    "TWO DATA SOURCES (SOURCE bar at the top):\n"
    "  CoPOS database : simulator SQLite DB (read/write) — import store CoPOS exports\n"
    "                   here (10.6.1), ring sales (1.1), edit items/prices/counts.\n"
    "  App database   : READ-ONLY CoPOS-style view of your barcode-inventory databases\n"
    "                   (sibling barcode-inventory/databases, --app-db or $BARCODE_DB_DIR).\n"
    "                   Switch to see your app catalog in the same CoPOS screens.\n\n"
    "MENU MAP (type a number at the prompt or click a menu line):\n"
    "  1 / 1.1 Register (1.2 Void last, 1.3 Return, 1.10 Price Check)\n"
    "  3       Reports/Labels/Graphs (3.1 recap, 3.2 dept, 3.4 movement, 3.7 returns, top, valuation)\n"
    "  4       Database (4.1 items, 4.2 categories, 4.6 locations)\n"
    "  6       Inventory/Item (6.1.1/6.1.2 counts, 6.1.3 export, 6.5 valuation, 6.8 export, 6.9 replace text)\n"
    "  8       Pricing/Margin (8.1 prices, 8.2 sale prices, 8.9 price/sale files, 8.10 inquiries)\n"
    "  9       System Maintenance (9.1 constants, 9.8.1 backup, 9.8.3 disk, 9.10.6 item count)\n"
    "  10      Other (10.6.1 import, 10.6.2 export, 10.8.1 margin calculator, 10.9 departments)\n"
    "  11      Help and Resources\n"
    "  12      LOG OUT (closes the simulator window)\n\n"
    "NOT MODELED (outside clean-room scope): 2 Receivables/IOU, 5 Special Orders,\n"
    "7 Membership, CoSAT/10.5, timekeeping, lending library, EBT, security, labels/tags.\n\n"
    "EXPORT/IMPORT FILES: ITEMS###.TXT (74 cols), ITMCAT.TXT, IPTMP###.TXT, SA######.TXT,\n"
    "INYYYYMM.TXT, location file, movement report, TLOG txMMDDYY.TXT.\n"
    "Companion repo: copos-bridge (reciprocal translation between barcode-inventory and CoPOS)."
)

REPORT_TITLES = {
    "recap": "Sales Recap", "dept": "Sales by Department",
    "movement": "Monthly Sales (Movement)", "returns": "Returned Items",
    "top": "Best Selling Items", "valuation": "Inventory Valuation / Status",
    "missing-cost": "Items Missing Cost", "on-sale": "Items On Sale",
    "daily": "Daily Sales Movement By Item (3.21)",
    "reconcile": "App <-> CoPOS Catalog Audit (clean-room)",
}


class CoposMainWindow(QMainWindow):
    """CoPOS simulator main window — PySide6 implementation."""

    def __init__(self, db_path=None, demo=False, today=None, app_db_dir=None,
                 source="copos", seed_empty=True, confirm_fn=None, parent=None):
        super().__init__(parent)
        self._prefs = ui_settings()
        self.db_path = os.path.abspath(str(db_path or DEFAULT_DB_PATH))
        self.sim_db = CoPOSSim(self.db_path)
        if demo or (seed_empty and self.sim_db.item_count() == 0):
            self.sim_db.seed_dirty_demo(today=today)
        self.today = today
        self.app_db_dir = os.path.abspath(app_db_dir or default_app_db_dir())
        self.app_source: AppCatalogSource | None = None
        self.source_mode = "copos"
        self.db = self.sim_db
        self.confirm_fn = confirm_fn or self._ask_confirm

        self.setWindowTitle("CoPOS 4.4 (Clean-Room Clone) — TEST DOUBLE")
        self.resize(1180, 760)
        self.setMinimumSize(980, 640)

        self.screen = "main_menu"
        self._cart: list[dict] = []
        self._sale_date = today
        self._last_receipt = ""
        self._last_export_path = None
        self._last_import_result = None
        self._item_editor_code: str | None = None
        self._category_editor_code: str | None = None
        self._price_code: str | None = None
        self._menu_dispatch: dict = {}
        self._current_report = ""
        self._scope_back = None
        self._report_kind = "recap"
        self._sort_states = {
            "items": {"col": None, "desc": False},
            "categories": {"col": None, "desc": False},
            "inventory": {"col": None, "desc": False},
            "locations": {"col": None, "desc": False},
        }
        self.status_text = "Select an option."
        self.choice_buttons: list[tuple[str, QPushButton]] = []
        self.menu_option_buttons: list[tuple[str, QPushButton]] = []
        self._build_shell()
        self._window_state = WindowState(self, "copos_sim", settings=self._prefs)
        self._install_sim_shortcuts()
        self.show_main_menu()
        if source == "app":
            self.switch_source("app")

    def _focus_item_search(self) -> None:
        if self.screen != "items" or not hasattr(self, "search_edit"):
            return
        try:
            self.search_edit.setFocus()
            self.search_edit.selectAll()
        except RuntimeError:
            pass

    def _refresh_item_shortcut(self) -> None:
        if self.screen != "items" or not hasattr(self, "search_edit"):
            return
        try:
            self.search_edit.text()
        except RuntimeError:
            return
        self.refresh_items()

    def _install_sim_shortcuts(self) -> None:
        self._sim_shortcuts = []
        self._sim_shortcuts.append(add_shortcut(
            self, "Ctrl+F", self._focus_item_search, "search", allow_in_text=True))
        self._sim_shortcuts.append(add_shortcut(
            self, "F5", self._refresh_item_shortcut, "refresh", allow_in_text=True))
        self._sim_shortcuts.append(add_shortcut(
            self, "F10", self.show_help, "help", allow_in_text=True))
        self._sim_shortcuts.append(add_shortcut(
            self, "Ctrl+Alt+F2", self.show_controller, "controller", allow_in_text=True))

    # ------------------------------------------------------------------ shell
    def _ask_confirm(self, title: str, text: str) -> bool:
        answer = QMessageBox.question(
            self, title, text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _build_shell(self):
        root = QWidget()
        root.setObjectName("coposRoot")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(12, 8, 12, 0)
        outer.setSpacing(2)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.header_left = label("", FG, 11)
        self.header_left.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.header_center = label("", FG, 13, True)
        self.header_center.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.header_right = label("", FG, 11)
        self.header_right.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        head.addWidget(self.header_left)
        head.addWidget(self.header_center, 1)
        head.addWidget(self.header_right)
        outer.addLayout(head)

        outer.addWidget(label("-" * 128, FG_DIM, 9))

        srcbar = QHBoxLayout()
        srcbar.setSpacing(6)
        srcbar.addWidget(label("SOURCE:", FG_DIM, 10, True))
        self.src_btn_copos = bar_button("CoPOS database", lambda: self.switch_source("copos"))
        self.src_btn_app = bar_button("App database (READ-ONLY)", lambda: self.switch_source("app"))
        srcbar.addWidget(self.src_btn_copos)
        srcbar.addWidget(self.src_btn_app)
        self.source_info = label("", FG_DIM, 10)
        srcbar.addWidget(self.source_info, 1)
        self.store_label = self.source_info
        outer.addLayout(srcbar)

        self.content = QFrame()
        self.content.setObjectName("coposContent")
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(2, 4, 2, 4)
        self.content_layout.setSpacing(4)
        outer.addWidget(self.content, 1)

        self.status_label = label("Select an option.", FG, 10, wrap=True)
        outer.addWidget(self.status_label)

        self.choice_bar = QFrame()
        self.choice_bar.setObjectName("choiceBar")
        self.choice_layout = QHBoxLayout(self.choice_bar)
        self.choice_layout.setContentsMargins(10, 4, 8, 4)
        self.choice_layout.setSpacing(4)
        outer.addWidget(self.choice_bar)

    # ------------------------------------------------------------------ theme/widgets
    def _clear(self):
        while self.content_layout.count():
            self._dispose_layout_item(self.content_layout.takeAt(0))

    def _dispose_layout_item(self, item):
        """Remove a content item and every widget nested inside its layouts."""
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
            return
        layout = item.layout()
        if layout is not None:
            while layout.count():
                self._dispose_layout_item(layout.takeAt(0))
            layout.deleteLater()

    def _bar_action(self, text, cmd):
        """Wrap a retained bar command when its screen widgets are gone.

        The Tk simulator keeps the previous screen's ``You Can:`` bar on main
        menus; its callbacks bind ``StringVar``s that outlive the widgets.  In
        Qt the widgets are destroyed with the screen, so a retained button must
        not raise ``RuntimeError`` for a deleted C++ object.
        """
        def run():
            try:
                return cmd()
            except RuntimeError as exc:
                if "deleted" in str(exc).lower():
                    self.set_status(
                        f"[{text}] belongs to a previous screen — open that screen to use it.")
                    return None
                raise
        return run

    def _set_bar(self, buttons, selected=None):
        while self.choice_layout.count():
            item = self.choice_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.choice_buttons = []
        self.choice_layout.addWidget(label("You Can:", BAR_FG, 10, True))
        for i, spec in enumerate(buttons):
            if len(spec) == 3:
                text, cmd, opts = spec
            else:
                text, cmd = spec
                opts = {}
            is_sel = opts.get(
                "selected",
                selected == text or (selected is None and i == 0 and opts.get("highlight", False)),
            )
            btn = bar_button(f"[{text}]", self._bar_action(text, cmd), selected=is_sel,
                             enabled=opts.get("state", "normal") != "disabled")
            self.choice_layout.addWidget(btn)
            self.choice_buttons.append((text, btn))
        self.choice_layout.addStretch(1)

    def _set_header(self, code: str, title: str, right: str | None = None):
        now = _dt.datetime.now()
        self.header_left.setText(f"[{code}]")
        self.header_center.setText(f">>> {title} <<<")
        self.header_right.setText(
            right if right is not None
            else f"{now.strftime('%b %d, %Y')}\n{now.strftime('%I:%M %p').lstrip('0')}"
        )

    def _set_main_header(self):
        now = _dt.datetime.now()
        self.header_left.setText(f"v4.4   {now.strftime('%I:%M %p').lstrip('0')}\n[Rel: 06/09/26]")
        self.header_center.setText("<<<< CoPOS - Main Menu >>>>\n[F10] for Help\n855-772-6767")
        self.header_right.setText(f"Station: 104\nJob =>:      5\n{now.strftime('%a %m/%d/%y')}")

    def _dashed(self, name: str = "ITEMS"):
        self.content_layout.addWidget(label(f"{'-' * 28}[I T E M S]{'-' * 44}", FG_DIM, 9))

    def set_status(self, msg: str):
        self.status_text = msg
        self.status_label.setText(msg)
        # Non-blocking toast for important outcomes/errors; full text stays in
        # the terminal status line/log as usual.
        low = str(msg or "").lower()
        kind = None
        if msg.startswith("***") or " failed" in low or "invalid " in low:
            kind = "error"
        elif any(msg.startswith(prefix) for prefix in (
                "Item saved:", "Item updated:", "Item added:", "Deleted ",
                "Saved ", "Count saved", "Pricing saved", "Constants saved",
                "Merged ", "Replaced ", "Database backed up", "Merged category",
                "Seeded dirty demo data", "Location saved", "Category saved")):
            kind = "success"
        if kind:
            try:
                notify(self, msg, kind=kind, ms=3200)
            except Exception:  # noqa: BLE001
                pass

    def _log_to(self, wname: str, text: str):
        """Append to the current screen's log view (upstream ``_log_to``)."""
        screen_for = {"import_log": "import", "pricing_log": "pricing", "export_log": "export"}
        if self.screen != screen_for.get(wname):
            return
        widget = getattr(self, wname, None)
        if widget is None:
            return
        try:
            widget.appendPlainText(text.rstrip())
        except RuntimeError:
            pass

    def _autosize(self, view: QTableView, columns, stretch_key="description", cap=460):
        try:
            # Keep every heading Interactive so resizing behaves consistently.
            caps = {stretch_key: cap} if stretch_key else None
            autosize_columns(view, columns, caps=caps, stretch_key=None)
        except Exception:  # noqa: BLE001 - layout cosmetics only
            pass

    def _make_table(self, columns, row_key: str, single: bool = True,
                    extra_actions=None):
        model = ListTableModel(columns, [], row_key=row_key)
        view = QTableView()
        configure_table_view(view, model, select_rows=True, single=single)
        view.setFont(mono_font(10))
        view.verticalHeader().setDefaultSectionSize(22)
        for idx, col in enumerate(columns):
            if col.key in ("active", "status"):
                view.setItemDelegateForColumn(
                    idx, StatusPillDelegate(width_hint=max(74, col.width),
                                            parent=view))
        install_table_copy(view, cell_label="item code" if "code" in
                           [c.key for c in columns] else "cell",
                           extra_actions=extra_actions,
                           select_on_context_menu=bool(extra_actions))
        return view, model

    # ------------------------------------------------------------------ sources
    def is_readonly(self) -> bool:
        return bool(getattr(self.db, "read_only", False))

    def _writable(self, action: str = "this action") -> bool:
        if self.is_readonly():
            self.set_status(f"*** APP DATABASE MODE IS READ-ONLY — {action} disabled. "
                            "Switch to CoPOS database (SOURCE bar) for writes. ***")
            return False
        return True

    def _app_info(self) -> str:
        if self.app_source is None:
            return f"App DB path: {self.app_db_dir} (not loaded)"
        dbs = len([d for d in self.app_source.databases if not d.get("error")])
        try:
            rel = os.path.relpath(self.app_db_dir, os.getcwd())
        except ValueError:
            rel = self.app_db_dir
        disp = rel if len(rel) <= 58 else "…" + rel[-57:]
        return (f"APP DATABASE (READ-ONLY): {dbs} database(s), {self.app_source.item_count()} items, "
                f"{self.app_source.category_count()} categories — {disp}")

    def refresh_store_label(self):
        active = self.source_mode
        set_selected(self.src_btn_copos, active == "copos")
        set_selected(self.src_btn_app, active == "app")
        if active == "app":
            self.source_info.setText(self._app_info())
        else:
            self.source_info.setText(
                f"CoPOS database: {os.path.basename(self.db_path)}  ·  "
                f"items: {self.sim_db.item_count()}  ·  categories: {self.sim_db.category_count()}  ·  "
                "build 4.4 (clean-room)")

    def switch_source(self, mode: str, rerender: bool = True):
        if mode not in ("copos", "app"):
            return False
        if mode == "app":
            try:
                if self.app_source is None:
                    self.app_source = AppCatalogSource(self.app_db_dir)
                else:
                    self.app_source.reload()
            except (FileNotFoundError, OSError, ValueError) as exc:
                self.set_status(f"*** APP DATABASE UNAVAILABLE: {exc} ***")
                return False
            self.db = self.app_source
        else:
            self.db = self.sim_db
        self.source_mode = mode
        self._cart = []
        self.refresh_store_label()
        if rerender:
            self._rerender_current()
        if mode == "app":
            self.set_status("SOURCE: APP DATABASE (READ-ONLY) — showing your barcode-inventory catalog in "
                            "CoPOS screens. Sales/edits/imports are disabled; switch to CoPOS database for writes.")
        else:
            self.set_status("SOURCE: CoPOS database — read/write simulator database (imports, sales, edits).")
        return True

    def _rerender_current(self):
        screen = self.screen
        map_ = {
            "main_menu": self.show_main_menu,
            "database_menu": self.show_database_menu,
            "inventory_menu": self.show_inventory_menu,
            "pricing_menu": self.show_pricing_menu,
            "system_menu": self.show_system_menu,
            "other_menu": self.show_other_menu,
            "register": self.show_register,
            "items": self.show_items,
            "item_editor": lambda: self.show_item_editor(self._item_editor_code),
            "merge_items": self.show_merge_items,
            "categories": self.show_categories,
            "category_editor": lambda: self.show_category_editor(self._category_editor_code),
            "merge_categories": self.show_merge_categories,
            "locations": self.show_locations,
            "inventory": self.show_inventory,
            "pricing": self.show_pricing,
            "price_editor": lambda: self.show_price_editor(self._price_code),
            "import": self.show_import,
            "export": self.show_export,
            "reports": lambda: self.show_reports(getattr(self, "_report_kind", "recap")),
            "constants": self.show_constants,
            "calculator": self.show_calculator,
            "replace_text": self.show_replace_text,
            "help": self.show_help,
            "reference": lambda: self.show_reference(getattr(self, "_reference_code", "11.12")),
            "controller": self.show_controller,
        }
        renderer = map_.get(screen, self.show_main_menu)
        renderer()

    def _shutdown_sources(self):
        try:
            if self.app_source is not None:
                self.app_source.close()
        finally:
            try:
                self.sim_db.close()
            except Exception:  # noqa: BLE001 - already closed
                pass

    def closeEvent(self, event):  # noqa: N802 - Qt API
        self._shutdown_sources()
        super().closeEvent(event)

    def _on_close(self):
        self._shutdown_sources()
        self.close()

    # ------------------------------------------------------------------ menus
    def _render_options(self, code: str, title: str, options, dispatch: dict,
                        note: str | None = None,
                        status: str = "Select the desired Option By Number:",
                        prompt: bool = True):
        self._clear()
        if code == "" and title == "Main Menu":
            self._set_main_header()
        else:
            self._set_header(code, title)
        if note:
            self.content_layout.addWidget(label(note, FG_DIM, 10, wrap=True))
        self.menu_option_buttons = []
        for key, text, action in options:
            btn = menu_button(text, action)
            self.content_layout.addWidget(btn)
            self.menu_option_buttons.append((key, btn))
        self._menu_dispatch = dict(dispatch)
        if prompt:
            self.content_layout.addSpacing(4)
            prow = QHBoxLayout()
            prow.addWidget(label("Select the desired Option By Number:", FG, 11))
            self.menu_command_edit = entry(24)
            self.menu_command_edit.returnPressed.connect(self._submit_menu_option)
            prow.addWidget(self.menu_command_edit)
            prow.addStretch(1)
            self.content_layout.addLayout(prow)
            self.menu_command_edit.setFocus()
        self.content_layout.addStretch(1)
        # Tk's _render_options leaves the previous screen's You Can: bar in
        # place (only the screens that call _set_bar replace it), so do not
        # clear the choice bar here.
        self.set_status(status)
        self.refresh_store_label()

    def _submit_menu_option(self):
        edit = getattr(self, "menu_command_edit", None)
        if edit is None:
            return False
        cmd = edit.text()
        ok = self.execute_menu_command(cmd)
        if ok:
            try:
                edit.clear()
            except RuntimeError:
                pass
        return ok

    def execute_menu_command(self, cmd: str) -> bool:
        c = (cmd or "").strip().lower().replace(")", "")
        if not c:
            return False
        if c == ".v":
            self.show_reference(".v"); return True
        if c in (".q", "logout", "exit", "quit"):
            self._on_close(); return True
        if c in (".o", "o"):
            self.show_reference("11.10"); return True
        if c == "on":
            self.show_reference("on"); return True
        if c in ("controller", "13"):
            self.show_controller(); return True
        if c in copos_ref.REFERENCE_SCREENS:
            self.show_reference(c, back=(self.show_controller if self.screen == "controller" else self.show_main_menu))
            return True
        fn = self._menu_dispatch.get(c)
        if fn is not None:
            fn()
            return True
        # accept full CoPOS paths from any menu
        alias = {
            "0": "1", "1": "1.1", "4": "4", "6": "6", "8": "8", "9": "9", "10": "10",
        }.get(c)
        if alias and alias in self._menu_dispatch:
            self._menu_dispatch[alias]()
            return True
        if c == "10.10":
            self.show_reports("reconcile"); return True
        if c == "3.21":
            self.show_reports("daily"); return True
        if c == "10.20":
            self.show_controller(); return True
        self.set_status(f"*** Invalid option: {cmd} — try 4.1, 4.2, 6.1.2, 8.1, 10.6.1, 11 ***")
        return False

    # ------------------------------------------------------------------ back navigation (Esc)
    def _parent_action(self):
        screen = self.screen
        if screen == "help":
            return self._scope_back or self.show_main_menu
        if screen == "reference":
            return getattr(self, "_reference_back", self.show_main_menu)
        if screen == "controller":
            return self.show_main_menu
        mapping = {
            "main_menu": None,
            "database_menu": self.show_main_menu,
            "inventory_menu": self.show_main_menu,
            "pricing_menu": self.show_main_menu,
            "system_menu": self.show_main_menu,
            "other_menu": self.show_main_menu,
            "register": self.show_main_menu,
            "items": self.show_database_menu,
            "item_editor": self.show_items,
            "merge_items": self.show_items,
            "categories": self.show_database_menu,
            "category_editor": self.show_categories,
            "merge_categories": self.show_categories,
            "locations": self.show_inventory_menu,
            "inventory": self.show_inventory_menu,
            "pricing": self.show_pricing_menu,
            "price_editor": self.show_pricing_menu,
            "replace_text": self.show_inventory_menu,
            "import": self.show_other_menu,
            "export": self.show_other_menu,
            "reports": self.show_main_menu,
            "constants": self.show_system_menu,
            "calculator": self.show_other_menu,
        }
        return mapping.get(screen)

    def go_back(self) -> bool:
        """Esc / back: return to the parent menu for the current screen."""
        if self.screen == "main_menu":
            self.set_status("At Main Menu — type an option or click a menu line (Esc does nothing here).")
            return False
        action = self._parent_action()
        if action is None:
            return False
        action()
        return True

    def keyPressEvent(self, event):  # noqa: N802 - Qt API
        if event.key() == Qt.Key.Key_Escape:
            self.go_back()
            event.accept()
            return
        super().keyPressEvent(event)

    def show_main_menu(self):
        self.screen = "main_menu"
        dispatch = {
            "0": self.show_register, "1": self.show_register, "1.1": self.show_register,
            "2": lambda: self.show_scope(
                "2) Receivables (IOUs)",
                "Receivables / IOUs (menu 2) are not modeled by this clean-room clone.\n"
                "CoPOS tracks member IOUs, payouts and statements here."),
            "3": self.show_reports, "3.1": lambda: self.show_reports("recap"),
            "3.2": lambda: self.show_reports("dept"), "3.4": lambda: self.show_reports("movement"),
            "3.7": lambda: self.show_reports("returns"),
            "4": self.show_database_menu, "4.1": self.show_items, "4.2": self.show_categories,
            "4.6": self.show_locations,
            "5": lambda: self.show_scope(
                "5) Special Orders",
                "Special Orders (menu 5) are not modeled by this clean-room clone."),
            "6": self.show_inventory_menu, "6.1": self.show_inventory,
            "6.1.1": self.show_inventory, "6.1.2": self.show_inventory,
            "6.1.3": self.show_inventory, "6.5": lambda: self.show_reports("valuation"),
            "6.8": self.show_export, "6.9": self.show_replace_text,
            "7": lambda: self.show_scope(
                "7) Membership",
                "Membership (menu 7: sales/equity/patronage reports) is not modeled by this clean-room clone."),
            "8": self.show_pricing_menu, "8.1": self.show_price_editor,
            "8.2": self.show_price_editor, "8.9": self.show_pricing,
            "8.10.1": self.show_price_editor,
            "8.10.7": lambda: self.show_reports("missing-cost"),
            "8.10.2": lambda: self.show_reports("on-sale"),
            "9": self.show_system_menu, "9.1": self.show_constants,
            "9.1.1": self.show_constants,
            "9.8": self.show_system_menu, "9.8.1": self.show_system_menu,
            "10": self.show_other_menu, "10.6": self.show_import, "10.6.1": self.show_import,
            "10.6.2": self.show_export, "10.7": self.show_export,
            "10.8.1": self.show_calculator, "10.9": self.show_departments,
            "11": self.show_help, "12": self._on_close, "logout": self._on_close,
            "exit": self._on_close, "quit": self._on_close,
        }
        options = [
            ("1", "*1) Register", self.show_register),
            ("2", "*2) Receivables (IOUs)", dispatch["2"]),
            ("3", "*3) Reports/Labels/Graphs", self.show_reports),
            ("4", "*4) Database", self.show_database_menu),
            ("5", "*5) Special Orders", dispatch["5"]),
            ("6", "*6) Inventory/Item", self.show_inventory_menu),
            ("7", "*7) Membership", dispatch["7"]),
            ("8", "*8) Pricing/Margin", self.show_pricing_menu),
            ("9", "*9) System Maintenance", self.show_system_menu),
            ("10", "*10) Other/Custom/Controller", self.show_other_menu),
            ("11", "*11) Help and Resources", self.show_help),
            ("13", " 13) Controller (server console)", self.show_controller),
            ("12", " 12) LOG OUT", self._on_close),
        ]
        self._render_options(
            "", "Main Menu", options, dispatch,
            status="CoPOS clean-room simulator ready. Type a menu path (4.1, 6.1.2, 10.6.1…) and press Enter.")

    def show_database_menu(self):
        self.screen = "database_menu"
        dispatch = {
            "4.1": self.show_items, "4.2": self.show_categories, "4.6": self.show_locations,
            "4.11": lambda: self.show_reference("4.11"),
            "4": self.show_main_menu, "0": self.show_main_menu, "back": self.show_main_menu,
        }
        options = [
            ("4.1", "*4.1) ITEM  — add / edit / query / merge / delete", self.show_items),
            ("4.2", "*4.2) ITEM CATEGORY  — add / edit / merge / delete", self.show_categories),
            ("4.6", "*4.6) IN-STORE LOCATION  — locations file", self.show_locations),
            ("4.7", " 4.7) Units of Sale (EA / LBS / …)",
             lambda: self.show_scope(
                 "4.7) Units of Sale",
                 "CoPOS units of sale used by this simulator: EA (each), LBS (pounds), OZ.\n"
                 "Random-weight categories default to LBS; other items default to EA.")),
            ("4.11", " 4.11) EMPLOYEES — EMPS####.TXT reference", lambda: self.show_reference("4.11")),
        ]
        self._render_options(
            "4", "Database", options, dispatch,
            note="Items, categories and in-store locations are editable. Members (4.4), SPINS (4.3),\n"
                 "brands/vendors (4.8/4.9) and other database tables are not modeled by this clean-room clone.")

    def show_inventory_menu(self):
        self.screen = "inventory_menu"
        dispatch = {
            "6.1": self.show_inventory, "6.1.1": self.show_inventory, "6.1.2": self.show_inventory,
            "6.1.3": self.show_inventory, "6.2": self.show_locations, "6.2.1": self.show_locations,
            "6.5": lambda: self.show_reports("valuation"), "6.8": self.show_export,
            "6.9": self.show_replace_text, "6": self.show_main_menu, "0": self.show_main_menu,
        }
        options = [
            ("6.1.1", "*6.1.1) PERIODIC — ENTER MANY COUNTS", self.show_inventory),
            ("6.1.2", "*6.1.2) PERIODIC — ENTER SINGLE COUNTS", self.show_inventory),
            ("6.1.3", "*6.1.3) PERIODIC — EXPORT COUNT (INYYYYMM.TXT)", self.show_inventory),
            ("6.2.1", " 6.2.1) LOCATION — ASSIGN LOCATIONS", self.show_locations),
            ("6.5", " 6.5) INVENTORY VALUATION / STATUS",
             lambda: self.show_reports("valuation")),
            ("6.8", " 6.8) EXPORT ITEMS (ITEMS001.TXT)", self.show_export),
            ("6.9", " 6.9) REPLACE TEXT IN ITEMS", self.show_replace_text),
            ("6.21", " 6.21) EXPORT ITEMS (ITEMS###.TXT)", lambda: self.show_reference("6.21")),
            ("6.26", " 6.26) IMPORT INGREDIENTS", lambda: self.show_reference("6.26")),
            ("6.10", " 6.10) INACTIVATE ITEMS",
             lambda: self.show_scope(
                 "6.10) Inactivate Items",
                 "Set an item's Active field to N in 4.1 Item Edit.\n"
                 "Inactive items are hidden from register lookups and item queries.")),
        ]
        self._render_options(
            "6", "Inventory / Item", options, dispatch,
            note="Periodic counts update the item's quantity on hand and store an INYYYYMM snapshot.")

    def show_pricing_menu(self):
        self.screen = "pricing_menu"
        dispatch = {
            "8.1": self.show_price_editor, "8.2": self.show_price_editor,
            "8.9": self.show_pricing, "8.10.1": self.show_price_editor,
            "8.10.7": lambda: self.show_reports("missing-cost"),
            "8.10.2": lambda: self.show_reports("on-sale"),
            "8": self.show_main_menu, "0": self.show_main_menu,
        }
        options = [
            ("8.1", "*8.1) ITEM PRICES — cost / margin / SRP", self.show_price_editor),
            ("8.2", "*8.2) SALE PRICES — sale price and date window", self.show_price_editor),
            ("8.9", "*8.9) PROCESS FILES — price change / sale files", self.show_pricing),
            ("8.10.1", " 8.10.1) INQUIRIES — ITEM PRICES", self.show_price_editor),
            ("8.10.2", " 8.10.2) INQUIRIES — ITEMS ON SALE", dispatch["8.10.2"]),
            ("8.10.7", " 8.10.7) INQUIRIES — ITEMS MISSING COST", dispatch["8.10.7"]),
            ("8.8.1", " 8.8.1) CAP / TPR SALE PRICE FILE", lambda: self.show_reference("8.8.1")),
            ("8.8.2", " 8.8.2) TPR / TEMPORARY PRICE REDUCTION", lambda: self.show_reference("8.8.2")),
            ("8.9.8", " 8.9.8) PROCESS SALE FILES (SA######.TXT)", lambda: self.show_reference("8.9.8")),
            ("8.9.9", " 8.9.9) PROCESS PRICE FILES (IPTMP###.TXT)", lambda: self.show_reference("8.9.9")),
        ]
        self._render_options(
            "8", "Pricing / Margin", options, dispatch,
            note="CoPOS calculates price using MARGIN (cost / (1 - margin)), not markup.\n"
                 "8.9.8 processes sale files (SA######.TXT); 8.9.9 processes price files (IPTMP###.TXT).")

    def show_system_menu(self):
        self.screen = "system_menu"
        dispatch = {
            "9.1": self.show_constants, "9.1.1": self.show_constants,
            "9.8.1": self.backup_clicked, "9.8.3": self.show_disk_usage,
            "9.10.6": self.show_item_count_info, "9": self.show_main_menu,
            "0": self.show_main_menu,
        }
        options = [
            ("9.1", "*9.1) CONFIGURATION — EDIT CONSTANTS", self.show_constants),
            ("9.8.1", "*9.8.1) DATABASE — BACKUP / RESTORE (backup)", self.backup_clicked),
            ("9.8.3", " 9.8.3) DATABASE — DISK USAGE", self.show_disk_usage),
            ("9.10.6", " 9.10.6) HIDDEN OPTIONS — ITEM COUNT", self.show_item_count_info),
            ("9.4", " 9.4) SERVER DEVICES — 15 stations max", lambda: self.show_reference("9.4")),
            ("9.5", " 9.5) COPOS STATIONS — 100-114", lambda: self.show_reference("9.5")),
            ("9.8", " 9.8) FILE TRANSFER PATHS — C: POS / D: USB", lambda: self.show_reference("9.8")),
            ("9.15", " 9.15) DAILY EXPORT TABLE (USB)", lambda: self.show_reference("9.15")),
            ("9.16", " 9.16) EMAIL EXPORT TABLES (PDF/XLS)", lambda: self.show_reference("9.16")),
            ("9.20", " 9.20) SYSTEM PATH MAP", lambda: self.show_reference("9.20")),
            ("9.22", " 9.22) EXPORT MEMBERS / PAYMENTS (MPMTS)", lambda: self.show_reference("9.22")),
            ("9.24", " 9.24) CUSTOM EXPORTS / IMPORTS", lambda: self.show_reference("9.24")),
        ]
        self._render_options(
            "9", "System Maintenance", options, dispatch,
            note="Backup copies the simulator database with SQLite's consistent backup API.\n"
                 "Other system/security/timekeeping options are not modeled by this clean-room clone.")

    def show_other_menu(self):
        self.screen = "other_menu"
        dispatch = {
            "10.6.1": self.show_import, "10.6": self.show_import,
            "10.6.2": self.show_export, "10.7": self.show_export,
            "10.8.1": self.show_calculator, "10.9": self.show_departments,
            "10": self.show_main_menu, "0": self.show_main_menu,
        }
        options = [
            ("10.6.1", "*10.6.1) FILE IMPORT — CoPOS exports / templates", self.show_import),
            ("10.6.2", "*10.6.2) FILE EXPORT — CoPOS-compatible files", self.show_export),
            ("10.8.1", "*10.8.1) CALCULATORS — MARGIN / MARKUP", self.show_calculator),
            ("10.9", "*10.9) DEPARTMENT LIST", self.show_departments),
            ("10.10", " 10.10) APP <-> CoPOS CATALOG AUDIT (clean-room)", lambda: self.show_reports("reconcile")),
            ("10.5", " 10.5) CoSAT — laptop inventory/remote register", lambda: self.show_reference("10.5")),
            ("10.14", " 10.14) REMOTE REGISTER / WEIGH STATION", lambda: self.show_reference("10.14")),
            ("10.17", " 10.17) RENAME SALES / PRICING FILES", lambda: self.show_reference("10.17")),
            ("10.20", " 10.20) VIEW CONTROLLER STATUS", lambda: self.show_reference("10.20")),
            ("10.28", " 10.28) VIEW CONTROLLER CHANNEL STATUS", lambda: self.show_reference("10.28")),
            ("10.30", " 10.30) VIEW LIST OF FILES ON USB", lambda: self.show_reference("10.30")),
            ("10.31", " 10.31) CoPOS COMPANION", lambda: self.show_reference("10.31")),
        ]
        self._render_options(
            "10", "Other / Custom / Controller", options, dispatch,
            note="CoSAT, timekeeping, hotlists, lending library, EBT, security and other modules\n"
                 "are not modeled by this clean-room clone.")

    def _reference_text(self, code: str):
        if code == ".v":
            return "Version", "Version / License", copos_ref.version_text()
        if code == "on":
            return "ON", "Signed-on / Station Status", copos_ref.signed_on_text(
                self.sim_db.get_meta("store_name", "CoPOS Sim Store"))
        return code, copos_ref.REFERENCE_SCREENS.get(code, (code, "No reference page."))[0], \
            copos_ref.REFERENCE_SCREENS.get(code, (code, "No reference page."))[1]

    def show_reference(self, code: str, back=None):
        self.screen = "reference"
        self._reference_code = code
        self._reference_back = back or self.show_main_menu
        self._clear()
        head, title, body = self._reference_text(code)
        self._set_header(head, title)
        view = text_view(wrap=True, size=10)
        view.setPlainText(body)
        self.content_layout.addWidget(view, 1)
        self._set_bar([("BACK", self._reference_back), ("MAIN MENU", self.show_main_menu)])
        self.set_status(f"{title} — CoPOS 4.4 public reference / clean-room simulator.")
        self.refresh_store_label()

    def show_controller(self):
        self.screen = "controller"
        self._clear()
        self._set_header("13", "Controller (server console)")
        body = copos_ref.controller_status_text(
            self.sim_db.get_meta("store_name", "CoPOS Sim Store"),
            self.sim_db.item_count(), self.sim_db.category_count())
        self.content_layout.addWidget(label(body, FG_DIM, 10, wrap=True))
        dispatch = {
            "13.1": lambda: self.show_reference("13.1", back=self.show_controller),
            "13.2": self.backup_clicked,
            "13.3": lambda: self.show_reference("13.3", back=self.show_controller),
            "13.4": lambda: self.show_reference("13.4", back=self.show_controller),
            "13.5": lambda: self.show_reference("13.5", back=self.show_controller),
            "13.6": lambda: self.show_reference("13.6", back=self.show_controller),
            "13": self.show_main_menu, "0": self.show_main_menu,
        }
        options = [
            ("13.1", " 13.1) STATUS — server/CoPOS/controller/backup", dispatch["13.1"]),
            ("13.2", " 13.2) BACKUP — backup / restore screen", self.backup_clicked),
            ("13.3", " 13.3) CLOUD — CoPOS Cloud (vendor support/backups)", dispatch["13.3"]),
            ("13.4", " 13.4) UPGRADE — CoPOS/Controller/Kernel", dispatch["13.4"]),
            ("13.5", " 13.5) POWER — quit/restart/reboot", dispatch["13.5"]),
            ("13.6", " 13.6) MORE — network/time/devices/terminal speed", dispatch["13.6"]),
        ]
        for key, text, action in options:
            self.content_layout.addWidget(menu_button(text, action))
        prow = QHBoxLayout()
        prow.addWidget(label("Controller Option By Number:", FG, 11))
        self.menu_command_edit = entry(24)
        self.menu_command_edit.returnPressed.connect(self._submit_menu_option)
        prow.addWidget(self.menu_command_edit)
        prow.addStretch(1)
        self.content_layout.addLayout(prow)
        self.menu_command_edit.setFocus()
        self._menu_dispatch = dispatch
        self.content_layout.addStretch(1)
        self._set_bar([("STATUS", dispatch["13.1"]), ("BACKUP", self.backup_clicked),
                       ("BACK", self.show_main_menu), ("MAIN MENU", self.show_main_menu)])
        self.set_status("Controller (server Option 13 / Ctrl+Alt+F2) — clean-room simulation; no live server touched.")
        self.refresh_store_label()

    def show_scope(self, title: str, text: str, back=None):
        self.screen = "help"
        self._scope_back = back or self.show_main_menu
        self._clear()
        head = title.split(")")[0].strip()
        right = title.split(")", 1)[-1].strip() if ")" in title else title
        self._set_header(head, right)
        self.content_layout.addWidget(label(text, FG_DIM, 10, wrap=True))
        self.content_layout.addStretch(1)
        self._set_bar([("BACK", back or self.show_main_menu), ("MAIN MENU", self.show_main_menu)])
        self.set_status(f"{title} — informational page (not part of the clean-room scope).")

    # ------------------------------------------------------------------ 1 Register
    def show_register(self):
        self.screen = "register"
        self._clear()
        self._cart = []
        self._last_receipt = ""
        self._set_header("1.1", "Record a Sale")
        readonly = self.is_readonly()
        if readonly:
            self.content_layout.addWidget(label(
                "*** APP DATABASE MODE (READ-ONLY): sales entry is disabled. "
                "Switch to CoPOS database in the SOURCE bar to ring sales. ***",
                WARN, 11, True, wrap=True))

        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label("Member:", FG, 11))
        self.member_edit = entry(18)
        top.addWidget(self.member_edit)
        top.addSpacing(10)
        top.addWidget(label("Cashier:", FG, 11))
        self.cashier_edit = entry(5, "BR")
        top.addWidget(self.cashier_edit)
        top.addSpacing(10)
        now = _dt.datetime.now()
        sale_d = self._sale_date or today_iso()
        top.addWidget(label(
            f"Date : {now.strftime('%a %m/%d/%y')}   Time : {now.strftime('%I:%M %p').lstrip('0')}   "
            f"Sale date: {sale_d}", FG_DIM, 10), 1)
        self.content_layout.addLayout(top)

        scan = QHBoxLayout()
        scan.setSpacing(6)
        scan.addWidget(label("Item (scan / PLU / alt / +word):", FG, 11))
        self.code_edit = entry(26)
        self.code_edit.returnPressed.connect(self.ring_item)
        scan.addWidget(self.code_edit)
        scan.addWidget(label("Qty:", FG, 11))
        self.qty_edit = entry(8, "1")
        self.qty_edit.returnPressed.connect(self.ring_item)
        scan.addWidget(self.qty_edit)
        scan.addWidget(label("Price Override:", FG, 11))
        self.price_edit = entry(10)
        self.price_edit.returnPressed.connect(self.ring_item)
        scan.addWidget(self.price_edit)
        scan.addStretch(1)
        self.content_layout.addLayout(scan)

        totals = QHBoxLayout()
        totals.setSpacing(22)
        self.gross_label = label("Gross: $0.00", FG, 10)
        self.discount_label = label("Discounts: $0.00", FG, 10)
        self.tax_label = label("Tax: $0.00", FG, 10)
        self.total_label = label("Total Sale: $0.00", WARN, 12, True)
        for widget in (self.gross_label, self.discount_label, self.tax_label, self.total_label):
            totals.addWidget(widget)
        totals.addStretch(1)
        self.content_layout.addLayout(totals)

        self._dashed("ITEMS")
        self.content_layout.addWidget(label(
            "Line  Item Description                 Tax?      Price     Qty   Extension", FG_DIM, 9))
        self.sale_list = QListWidget()
        self.sale_list.setFont(mono_font(10))
        self.sale_list.setMinimumHeight(140)
        self.content_layout.addWidget(self.sale_list, 1)
        self.receipt_label = label("", GREEN, 9, wrap=True)
        self.content_layout.addWidget(self.receipt_label)

        if readonly:
            mut = {"state": "disabled"}
            bar = [
                ("Ring Item", self.ring_item, mut),
                ("Tender Cash", lambda: self.tender_sale("cash"), mut),
                ("Tender Card", lambda: self.tender_sale("card"), mut),
                ("Return Sale", self.tender_return, mut),
                ("Price Check", self.price_check),
                ("Void Last", self.void_last, mut),
                ("Clear Sale", self.clear_sale, mut),
                ("BACK", self.show_main_menu),
            ]
        else:
            bar = [
                ("Ring Item", self.ring_item, {"selected": True}),
                ("Tender Cash", lambda: self.tender_sale("cash")),
                ("Tender Card", lambda: self.tender_sale("card")),
                ("Return Sale", self.tender_return),
                ("Price Check", self.price_check),
                ("Void Last", self.void_last),
                ("Clear Sale", self.clear_sale),
                ("BACK", self.show_main_menu),
            ]
        self._set_bar(bar)
        if not readonly:
            self.set_status("1.1 Record a Sale. Scan an item code and press Enter (F5 records the sale).")
        self._update_totals()
        self.refresh_store_label()

    def _line_preview(self, item, qty: float, price_override=None):
        if item is None:
            return 0.0, 0.0, False
        if hasattr(self.db, "active_sale_price"):
            price, used_sale = self.db.active_sale_price(item, self._sale_date or today_iso())
        else:
            price, used_sale = row_val(item, "unit_srp"), False
        if price_override is not None:
            price, used_sale = price_override, False
        try:
            price_f = float(parse_number(price) if isinstance(price, str) else price)
        except (TypeError, ValueError):
            price_f = 0.0
        if price_f <= 0:
            raise ValueError(f"item {row_val(item, 'code')} has no sellable price")
        ext = round(price_f * qty, 2)
        return price_f, ext, used_sale

    def ring_item(self, code: str | None = None, qty: str | None = None,
                  price: str | None = None):
        if not self._writable("ringing sales"):
            return None
        code = (code if code is not None else self.code_edit.text()).strip()
        qty_s = (qty if qty is not None else self.qty_edit.text()).strip() or "1"
        price_s = (price if price is not None else self.price_edit.text()).strip()
        if not code:
            self.set_status("Scan or type an item code first.")
            return None
        qty_val = parse_number(qty_s)
        if qty_val is None or qty_val <= 0:
            self.set_status(f"Invalid quantity: {qty_s}")
            return None
        override = None
        if price_s:
            override = parse_number(price_s)
            if override is None:
                self.set_status(f"Invalid price override: {price_s}")
                return None
        item = self.db.find_item(code)
        if item is None:
            self.set_status(f"*** UNKNOWN OR INACTIVE ITEM: {code} ***")
            return None
        try:
            unit_price, ext, used_sale = self._line_preview(item, qty_val, override)
        except (ValueError, KeyError) as exc:
            self.set_status(f"*** {exc} ***")
            return None
        cart_entry = {"code": row_val(item, "code"), "qty": qty_val}
        if override is not None:
            cart_entry["price"] = unit_price
        self._cart.append(cart_entry)
        self._update_totals()
        desc = row_val(item, "description")
        self.set_status(f"RANG: {desc}  ({row_val(item, 'code')})")
        self.code_edit.setText("")
        self.qty_edit.setText("1")
        self.price_edit.setText("")
        self.code_edit.setFocus()
        return {"code": row_val(item, "code"), "description": desc, "qty": qty_val,
                "price": unit_price, "extension": ext}

    def clear_sale(self):
        self._cart = []
        if self.screen == "register":
            self.sale_list.clear()
        self._update_totals()
        self.set_status("Sale cleared.")

    def _update_totals(self):
        if self.screen != "register":
            return
        if not self._cart:
            self.gross_label.setText("Gross: $0.00")
            self.discount_label.setText("Discounts: $0.00")
            self.tax_label.setText("Tax: $0.00")
            self.total_label.setText("Total Sale: $0.00")
            self.sale_list.clear()
            return
        self.sale_list.clear()
        gross = disc = tax = total = 0.0
        member = self.member_edit.text().strip()
        mrate = float(self.db.get_meta("member_discount_rate", "10.0") or 0) / 100.0
        trate = float(self.db.get_meta("tax_rate", "7.0") or 0) / 100.0
        for i, cart_entry in enumerate(self._cart, 1):
            item = self.db.find_item(cart_entry["code"])
            if item is None:
                desc = f"(item {cart_entry['code']} removed)"
                price = ext = 0.0
                used_sale = False
                discount = 0.0
                taxable = False
                line_tax = 0.0
            else:
                price, ext, used_sale = self._line_preview(
                    item, cart_entry["qty"], cart_entry.get("price"))
                discount = round(ext * mrate, 2) if (
                    member and mrate > 0
                    and (row_val(item, "discountable") or "").upper() == "Y") else 0.0
                taxable = str(row_val(item, "taxable") or "").strip().upper().startswith("Y")
                line_tax = round((ext - discount) * trate, 2) if taxable else 0.0
                desc = row_val(item, "description")
            gross += ext
            disc += discount
            tax += line_tax
            total += ext - discount + line_tax
            tax_s = "Y" if taxable else "N"
            line = (f"{i:>4}  {desc[:32]:<32}  {tax_s}  {price:>7.2f} {cart_entry['qty']:>5g} "
                    f"{ext:>9.2f}" + ("  SALE" if used_sale else ""))
            self.sale_list.addItem(line)
        self.gross_label.setText(f"Gross: ${gross:,.2f}")
        self.discount_label.setText(f"Discounts: ${disc:,.2f}")
        self.tax_label.setText(f"Tax: ${tax:,.2f}")
        self.total_label.setText(f"Total Sale: ${total:,.2f}")

    def _cart_lines(self) -> list[dict]:
        lines = []
        for cart_entry in self._cart:
            line = {"code": cart_entry["code"], "qty": cart_entry["qty"]}
            if "price" in cart_entry:
                line["price"] = cart_entry["price"]
            lines.append(line)
        return lines

    def tender_sale(self, tender: str = "cash"):
        if not self._writable("tendering sales"):
            return None
        if not self._cart:
            self.set_status("No items rung — scan an item before tendering.")
            return None
        try:
            res = self.db.register_sale(
                self._cart_lines(), cashier=self.cashier_edit.text().strip() or "BR",
                member_no=self.member_edit.text().strip(), tender=tender,
                sale_date=self._sale_date or None)
        except Exception as exc:  # noqa: BLE001 - shown in the terminal UI
            self.set_status(f"*** SALE FAILED: {exc} ***")
            return None
        receipt = (f"*** SALE #{res['sale_no']} COMPLETE ***  {res['sale_date']}  "
                   f"{res['cashier']}  {tender.upper()}  items={res['items_count']}  "
                   f"gross=${res['gross_sale']:.2f}  discount=${res['total_discount']:.2f}  "
                   f"tax=${res['sales_tax']:.2f}  TOTAL=${res['total_sale']:.2f}")
        self._last_receipt = receipt
        self._cart = []
        self.sale_list.clear()
        self._update_totals()
        self.receipt_label.setText(receipt)
        self.set_status(receipt)
        self.refresh_store_label()
        return res

    def tender_return(self):
        """1.3 Enter a Return: refund the current cart at current inventory prices."""
        if not self._writable("entering returns"):
            return None
        if not self._cart:
            self.set_status("No items rung — ring items then choose [Return Sale].")
            return None
        try:
            res = self.db.register_return(
                self._cart_lines(), cashier=self.cashier_edit.text().strip() or "BR",
                return_date=self._sale_date or None, method=4)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** RETURN FAILED: {exc} ***")
            return None
        receipt = (f"*** RETURN #{res['return_no']} COMPLETE ***  {res['return_date']}  "
                   f"gross=${res['gross_return']:.2f}  tax=${res['sales_tax']:.2f}  "
                   f"net=${res['net_return']:.2f}  items={res['items_count']}")
        self._last_receipt = receipt
        self._cart = []
        self.sale_list.clear()
        self._update_totals()
        self.receipt_label.setText(receipt)
        self.set_status(receipt)
        self.refresh_store_label()
        return res

    def void_last(self):
        if not self._writable("voiding sales"):
            return None
        try:
            res = self.sim_db.void_sale(sale_date=self._sale_date or today_iso())
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** VOID FAILED: {exc} ***")
            return None
        self.set_status(f"Sale #{res['txn_no']} on {res['sale_date']} flagged void (1.2).")
        return res

    def price_check(self, code: str | None = None):
        code = (code if code is not None
                else (self.code_edit.text() if self.screen == "register" else "")).strip()
        if not code:
            self.set_status("1.10 Price Check: enter an item code first.")
            return None
        item = self.db.find_item(code)
        if item is None:
            self.set_status(f"1.10 Price Check: item {code} not found or inactive.")
            return None
        try:
            price, _ext, used_sale = self._line_preview(item, 1.0)
        except (ValueError, KeyError) as exc:
            self.set_status(f"*** {exc} ***")
            return None
        desc = row_val(item, "description")
        cat = row_val(item, "category_code")
        srp = row_val(item, "unit_srp")
        msg = (f"1.10 PRICE CHECK  {desc} ({row_val(item, 'code')})  "
               f"SRP=${float(srp or 0):.2f}  effective=${price:.2f}"
               + ("  (SALE)" if used_sale else "") + f"  cat={cat or '-'}")
        self.set_status(msg)
        if self.screen == "register":
            self.receipt_label.setText(msg)
        return {"item": item, "price": price, "sale": used_sale, "text": msg}

    # ------------------------------------------------------------------ 4.1 items
    def _on_items_header_clicked(self, index: int):
        cols = getattr(self, "_items_columns", None)
        if cols and 0 <= index < len(cols):
            self._sort_items_by_heading(cols[index].key)

    def _sort_items_by_heading(self, col: str):
        toggle_sort(self._sort_states, "items", col)
        self.refresh_items()
        return self._sort_states["items"]

    def _sort_categories_by_heading(self, col: str):
        toggle_sort(self._sort_states, "categories", col)
        self.refresh_categories()
        return self._sort_states["categories"]

    def _sort_inventory_by_heading(self, col: str):
        toggle_sort(self._sort_states, "inventory", col)
        self.refresh_inventory()
        return self._sort_states["inventory"]

    def _sort_locations_by_heading(self, col: str):
        toggle_sort(self._sort_states, "locations", col)
        self.refresh_locations()
        return self._sort_states["locations"]

    def show_items(self):
        self.screen = "items"
        self._clear()
        self._set_header("4.1", "Item Database (with Query)")
        readonly = self.is_readonly()
        if readonly:
            self.content_layout.addWidget(label(
                "APP DATABASE (READ-ONLY) — showing barcode-inventory products as CoPOS items "
                "(derived category codes, SRP = srp else legacy price). Editing is disabled.",
                WARN, 10, wrap=True))
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label("Query / Find:", FG, 10))
        self.search_edit = entry(34)
        self.search_edit.setToolTip("Ctrl+F focus search · Esc clear · F5 refresh")
        self.search_edit.returnPressed.connect(lambda: self.refresh_items())
        install_search_shortcuts(self, self.search_edit, add_keys=False)
        top.addWidget(self.search_edit)
        top.addWidget(bar_button("[Search (F6)]", lambda: self.refresh_items()))
        top.addStretch(1)
        self.items_count_label = label("", FG_DIM, 10)
        top.addWidget(self.items_count_label)
        self.content_layout.addLayout(top)

        self._items_columns = item_columns()
        self.items_table, self.items_model = self._make_table(
            self._items_columns, "code", single=False,
            extra_actions=self._items_context_actions)
        self.items_table.doubleClicked.connect(lambda _idx: self._edit_selected_item())
        self.items_table.horizontalHeader().sectionClicked.connect(self._on_items_header_clicked)
        self.content_layout.addWidget(self.items_table, 1)
        self.refresh_items()
        self._autosize(self.items_table, self._items_columns)
        if readonly:
            mut = {"state": "disabled"}
            bar = [("Add", self.show_item_editor, mut),
                   ("Edit", self._edit_selected_item, mut),
                   ("Delete", self._delete_selected_item, mut),
                   ("Merge", self.show_merge_items, mut),
                   ("Back", self.show_database_menu),
                   ("Main Menu", self.show_main_menu)]
        else:
            bar = [("Add", self.show_item_editor, {"selected": True}),
                   ("Edit", self._edit_selected_item),
                   ("Delete", self._delete_selected_item),
                   ("Merge", self.show_merge_items),
                   ("Back", self.show_database_menu),
                   ("Main Menu", self.show_main_menu)]
        self._set_bar(bar)
        if readonly:
            self.set_status("4.1 Item Database (APP DATABASE READ-ONLY): view/search only — switch to "
                            "CoPOS database mode to add, edit, delete or merge items.")
        else:
            self.set_status("4.1 Item Database. Add/Edit/Delete/Merge; double-click a row to edit (search F6).")
        self.refresh_store_label()

    def refresh_items(self, search: str | None = None):
        if search is not None and self.screen == "items":
            self.search_edit.setText(search)
        text = self.search_edit.text() if self.screen == "items" else ""
        rows = self.db.list_items(text)
        state = self._sort_states["items"]
        rows = sort_rows_for(rows, ITEM_SORT_KEYS, state)
        if self.screen != "items":
            return rows
        self.items_model.set_rows([dict(r) for r in rows[:MAX_TABLE_ROWS]])
        set_sort_indicator(self.items_table, self._items_columns, state.get("col"), bool(state.get("desc")))
        total = self.db.item_count()
        shown = rows[:MAX_TABLE_ROWS]
        suffix = f" (showing first {len(shown)})" if len(rows) > len(shown) else ""
        self.items_count_label.setText(f"{len(rows)} item(s) found{suffix} / {total} total")
        return rows

    def _selected_item_codes(self):
        if self.screen != "items":
            return []
        sel = self.items_table.selectionModel().selectedRows()
        rows = sorted({idx.row() for idx in sel})
        if not rows and self.items_table.currentIndex().row() >= 0:
            rows = [self.items_table.currentIndex().row()]
        codes = []
        for row in rows:
            record = self.items_model.row_at(row)
            code = row_val(record, "code") if record else None
            if code and code not in codes:
                codes.append(code)
        return codes

    def _selected_item_code(self):
        if self.screen != "items":
            return None
        sel = self.items_table.selectionModel().selectedRows()
        row = sel[0].row() if sel else self.items_table.currentIndex().row()
        if row < 0:
            return None
        record = self.items_model.row_at(row)
        return row_val(record, "code") if record else None

    def _items_context_actions(self):
        codes = self._selected_item_codes()
        writable = bool(codes) and not self.is_readonly()
        return [
            ("Delete selected", self._delete_selected_item, writable),
            ("Export selected as CSV…", self._export_selected_items_ui,
             bool(codes)),
        ]

    def _edit_selected_item(self):
        if not self._writable("editing items"):
            return
        code = self._selected_item_code()
        if not code:
            self.set_status("Select an item row first, then choose [Edit].")
            return
        self.show_item_editor(code)

    def _delete_selected_item(self):
        if not self._writable("deleting items"):
            return
        codes = self._selected_item_codes()
        if not codes:
            self.set_status("Select an item row first, then choose [Delete].")
            return
        if len(codes) > 1:
            if not self.confirm_fn(
                    "Delete items",
                    f"Delete {len(codes)} selected items?\n\n"
                    + ", ".join(codes[:8]) + (" …" if len(codes) > 8 else "")):
                return
            deleted = 0
            for code in codes:
                if self.delete_item_code(code, confirm=False):
                    deleted += 1
            if deleted:
                self.set_status(f"Deleted {deleted} selected item(s).")
            return
        self.delete_item_code(codes[0], confirm=True)

    def export_selected_items_to(self, path: str) -> int:
        """Write the currently selected item rows to a CSV file."""
        codes = self._selected_item_codes()
        rows = [row for row in self.items_model.rows
                if row_val(row, "code") in codes] if self.items_model else []
        if not rows:
            self.set_status("Select at least one item row to export.")
            return 0
        fieldnames = []
        for row in rows:
            for key in row.keys():
                if key not in fieldnames:
                    fieldnames.append(key)
        try:
            with open(path, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=fieldnames,
                                        extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
        except OSError as exc:
            self.set_status(f"*** EXPORT FAILED: {exc} ***")
            return 0
        self.set_status(f"Exported {len(rows)} selected item(s) to {path}")
        try:
            notify(self, f"Exported {len(rows)} selected items", kind="success")
        except Exception:
            pass
        return len(rows)

    def _export_selected_items_ui(self) -> None:
        codes = self._selected_item_codes()
        if not codes:
            self.set_status("Select at least one item row to export.")
            return
        path, _filter = QFileDialog.getSaveFileName(
            self, "Export selected CoPOS items as CSV",
            str(Path.home() / "copos-selected-items.csv"),
            "CSV file (*.csv)")
        if not path:
            return
        self.export_selected_items_to(path)

    def delete_item_code(self, code: str, confirm: bool = True):
        if not self._writable("deleting items"):
            return False
        if confirm and not self.confirm_fn("Delete item", f"Delete item {code}?"):
            return False
        try:
            self.db.delete_item(code)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** DELETE FAILED: {exc} ***")
            return False
        self.set_status(f"Deleted item {code}.")
        if self.screen == "items":
            self.refresh_items()
        return True

    def show_item_editor(self, code: str | None = None):
        self.screen = "item_editor"
        self._clear()
        self._set_header("4.1.1", "Item Add / Edit")
        editing = code is not None
        item = self.db.get_item(code) if editing else None
        if editing and item is None:
            self.set_status(f"*** Item not found: {code} ***")
            self.show_items()
            return
        self._item_editor_code = code if editing else None
        self.content_layout.addWidget(label(
            "Enter an Item Code (scan a UPC or type .PLU for the next available PLU). "
            "CoPOS naming: type, variety, size — e.g. Apple Cortland Local. "
            "Save writes every field shown (blank clears the field). "
            + ("APP DATABASE MODE: read-only — Save is disabled." if self.is_readonly() else ""),
            WARN if self.is_readonly() else FG_DIM, 10, wrap=True))

        form = QWidget()
        grid = QGridLayout(form)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)
        self.item_edits: dict[str, object] = {}
        half = (len(ITEM_FORM_FIELDS) + 1) // 2
        for col_group, fields in enumerate((ITEM_FORM_FIELDS[:half], ITEM_FORM_FIELDS[half:])):
            for row_idx, (key, field_label) in enumerate(fields):
                grid.addWidget(label(f"{field_label:<27}:", FG, 10), row_idx, col_group * 2)
                edit = entry(20, size=10)
                if item is not None:
                    value = row_val(item, key)
                    if key in ("sale_starts", "sale_ends", "date_added") and value:
                        value = us_date(value)
                    elif key in NUMERIC_FORM_FIELDS and value not in (None, ""):
                        value = fmt_money(value) if key in ("unit_cost", "unit_srp", "sale_price") else fmt_num(value)
                    edit.setText("" if value is None else str(value))
                else:
                    defaults = {"department": "1", "item_units": "EA", "food_item": "Y",
                                "random_weight": "N", "taxable": "N", "discountable": "Y",
                                "ebt_eligible": "Y", "active": "Y", "qty_on_hand": "0"}
                    if key == "code":
                        defaults[key] = ""
                    edit.setText(defaults.get(key, ""))
                self.item_edits[key] = edit
                grid.addWidget(edit, row_idx, col_group * 2 + 1)
                if key == "code" and row_idx == 0:
                    self.item_code_entry = edit
        self.content_layout.addWidget(form)
        self.content_layout.addStretch(1)
        if self.is_readonly():
            bar = [("Save", self.save_item_form, {"state": "disabled"}),
                   ("Save & Continue", self._save_item_continue, {"state": "disabled"}),
                   ("Cancel", self.show_items), ("Back", self.show_items),
                   ("Main Menu", self.show_main_menu)]
        else:
            bar = [("Save", self.save_item_form, {"selected": True}),
                   ("Save & Continue", self._save_item_continue),
                   ("Cancel", self.show_items), ("Back", self.show_items),
                   ("Main Menu", self.show_main_menu)]
        self._set_bar(bar)
        self.set_status("4.1.1 Item Add/Edit. Tip: type .PLU in Item Code for the next available PLU number.")
        self.refresh_store_label()
        self.item_code_entry.setFocus()

    def _save_item_continue(self):
        return self.save_item_form(continue_new=True)

    def save_item_form(self, continue_new: bool = False):
        if not self._writable("saving items"):
            return None
        data = {key: edit.text().strip() for key, edit in self.item_edits.items()}
        try:
            res = self.db.save_item(data, original_code=self._item_editor_code)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** ITEM SAVE FAILED: {exc} ***")
            return None
        action = res.get("action", "saved")
        code = res.get("code")
        self.set_status(f"Item {action}: {code} — {data.get('description', '')[:40]}")
        if continue_new:
            self._item_editor_code = None
            self.show_item_editor(None)
            self.set_status(f"Item {action}: {code}. Enter the next item (or Cancel).")
            return res
        self.show_items()
        self.refresh_store_label()
        self.set_status(f"Item {action}: {code} — {data.get('description', '')[:40]}")
        return res

    def show_merge_items(self, source_code: str | None = None, target_code: str | None = None):
        self.screen = "merge_items"
        self._clear()
        self._set_header("4.1.1", "Merge Items")
        self.content_layout.addWidget(label(
            "Merge one item INTO another. Sales history and counts move to the target item; "
            "the source item is deleted. Both items must exist. (Cannot delete an item with sales "
            "history — merge or inactivate it instead.)", FG_DIM, 10, wrap=True))
        form = QWidget()
        grid = QGridLayout(form)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        self.merge_source_edit = entry(20, source_code or "")
        self.merge_target_edit = entry(20, target_code or "")
        for i, (text, edit) in enumerate((("MERGE item code", self.merge_source_edit),
                                          ("INTO item code", self.merge_target_edit))):
            grid.addWidget(label(f"{text:<16}:", FG, 11), i, 0)
            grid.addWidget(edit, i, 1)
        self.content_layout.addWidget(form)
        self.content_layout.addStretch(1)
        if self.is_readonly():
            self._set_bar([("Merge", self.merge_item_form, {"state": "disabled"}),
                           ("Cancel", self.show_items), ("Main Menu", self.show_main_menu)])
        else:
            self._set_bar([("Merge", self.merge_item_form, {"selected": True}),
                           ("Cancel", self.show_items), ("Main Menu", self.show_main_menu)])
        self.set_status("4.1.1 Merge Items: enter the source code and target code, then Merge.")
        self.refresh_store_label()

    def merge_item_form(self):
        if not self._writable("merging items"):
            return None
        src = self.merge_source_edit.text().strip()
        tgt = self.merge_target_edit.text().strip()
        try:
            res = self.db.merge_items(src, tgt)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** MERGE FAILED: {exc} ***")
            return None
        msg = (f"Merged {res['source']} into {res['target']} "
               f"({res['sales_lines_moved']} sales line(s) moved).")
        self.set_status(msg)
        self.show_items()
        self.refresh_store_label()
        self.set_status(msg)
        return res

    # ------------------------------------------------------------------ 4.2 categories
    def show_categories(self):
        self.screen = "categories"
        self._clear()
        self._set_header("4.2", "Item Category Database (with Query)")
        readonly = self.is_readonly()
        if readonly:
            self.content_layout.addWidget(label(
                "APP DATABASE (READ-ONLY) — category codes are derived from distinct barcode-inventory "
                "categories (deterministic <=8 char codes). Editing is disabled.", WARN, 10, wrap=True))
        self._categories_columns = category_columns()
        self.cats_table, self.cats_model = self._make_table(self._categories_columns, "code")
        self.cats_table.doubleClicked.connect(lambda _idx: self._edit_selected_category())
        self.cats_table.horizontalHeader().sectionClicked.connect(
            lambda idx: self._sort_categories_by_heading(self._categories_columns[idx].key))
        self.content_layout.addWidget(self.cats_table, 1)
        self.refresh_categories()
        self._autosize(self.cats_table, self._categories_columns, cap=520)
        if readonly:
            mut = {"state": "disabled"}
            bar = [("Add", self.show_category_editor, mut), ("Edit", self._edit_selected_category, mut),
                   ("Delete", self._delete_selected_category, mut),
                   ("Merge", self.show_merge_categories, mut),
                   ("Refresh", lambda: self.refresh_categories()), ("Back", self.show_database_menu),
                   ("Main Menu", self.show_main_menu)]
        else:
            bar = [("Add", self.show_category_editor, {"selected": True}),
                   ("Edit", self._edit_selected_category),
                   ("Delete", self._delete_selected_category),
                   ("Merge", self.show_merge_categories),
                   ("Refresh", lambda: self.refresh_categories()),
                   ("Back", self.show_database_menu),
                   ("Main Menu", self.show_main_menu)]
        self._set_bar(bar)
        self.set_status("4.2 Item Category Database. Categories help organize items within departments; "
                        "an item belongs to one category at a time.")
        self.refresh_store_label()

    def refresh_categories(self):
        rows = self.db.list_categories()
        state = self._sort_states["categories"]
        rows = sort_rows_for(rows, CATEGORY_SORT_KEYS, state)
        if self.screen == "categories":
            self.cats_model.set_rows([dict(r) for r in rows])
            set_sort_indicator(self.cats_table, self._categories_columns, state.get("col"),
                               bool(state.get("desc")))
        return rows

    def _selected_category_code(self):
        if self.screen != "categories":
            return None
        sel = self.cats_table.selectionModel().selectedRows()
        row = sel[0].row() if sel else self.cats_table.currentIndex().row()
        if row < 0:
            return None
        record = self.cats_model.row_at(row)
        return row_val(record, "code") if record else None

    def _edit_selected_category(self):
        if not self._writable("editing categories"):
            return
        code = self._selected_category_code()
        if not code:
            self.set_status("Select a category row first, then choose [Edit].")
            return
        self.show_category_editor(code)

    def _delete_selected_category(self):
        if not self._writable("deleting categories"):
            return
        code = self._selected_category_code()
        if not code:
            self.set_status("Select a category row first, then choose [Delete].")
            return
        self.delete_category_code(code, confirm=True)

    def delete_category_code(self, code: str, confirm: bool = True):
        if not self._writable("deleting categories"):
            return False
        if confirm and not self.confirm_fn("Delete category", f"Delete category {code}?"):
            return False
        try:
            self.db.delete_category(code)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** CATEGORY DELETE FAILED: {exc} ***")
            return False
        self.set_status(f"Deleted category {code}.")
        if self.screen == "categories":
            self.refresh_categories()
        return True

    def show_category_editor(self, code: str | None = None):
        self.screen = "category_editor"
        self._clear()
        self._set_header("4.2", "Item Category Add / Edit")
        editing = code is not None
        cat = None
        if editing:
            for record in self.db.list_categories():
                if row_val(record, "code") == code:
                    cat = record
                    break
            if cat is None:
                self.set_status(f"*** Category not found: {code} ***")
                self.show_categories()
                return
        self._category_editor_code = code if editing else None
        if self.is_readonly():
            self.content_layout.addWidget(label(
                "APP DATABASE MODE (READ-ONLY): category editing is disabled.", WARN, 10, wrap=True))
        form = QWidget()
        grid = QGridLayout(form)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        fields = [
            ("code", "1) Category Code", (code or "") if cat is not None else ""),
            ("description", "2) Description", row_val(cat, "description") if cat is not None else ""),
            ("food_item", "3) Food Items? Y/N", row_val(cat, "food_item", "Y") if cat is not None else "Y"),
            ("random_weight", "4) R/Wt Items? Y/N", row_val(cat, "random_weight", "N") if cat is not None else "N"),
            ("margin", "5) Category Default Margin", fmt_num(row_val(cat, "margin")) if cat is not None else "33"),
        ]
        self.category_edits: dict[str, object] = {}
        for i, (key, field_label, value) in enumerate(fields):
            edit = entry(34, "" if value is None else str(value))
            self.category_edits[key] = edit
            grid.addWidget(label(f"{field_label:<30}:", FG, 11), i, 0)
            grid.addWidget(edit, i, 1)
        self.content_layout.addWidget(form)
        self.content_layout.addWidget(label(
            "Code max 8 characters; description max 30 characters. "
            "SPINS Category, EBT Status and Tax Status (fields 6-8 on real CoPOS) are not modeled here.",
            MUTED, 10, wrap=True))
        self.content_layout.addStretch(1)
        if self.is_readonly():
            self._set_bar([("Save", self.save_category_form, {"state": "disabled"}),
                           ("Cancel", self.show_categories), ("Main Menu", self.show_main_menu)])
        else:
            self._set_bar([("Save", self.save_category_form, {"selected": True}),
                           ("Cancel", self.show_categories), ("Main Menu", self.show_main_menu)])
        self.set_status("4.2 Item Category Add/Edit.")
        self.refresh_store_label()

    def save_category_form(self):
        if not self._writable("saving categories"):
            return None
        data = {key: edit.text().strip() for key, edit in self.category_edits.items()}
        try:
            res = self.db.save_category(data, original_code=self._category_editor_code)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** CATEGORY SAVE FAILED: {exc} ***")
            return None
        msg = f"Category {res['action']}: {res['code']} — {data.get('description', '')}"
        self.set_status(msg)
        self.show_categories()
        self.refresh_store_label()
        self.set_status(msg)
        return res

    def show_merge_categories(self, source_code: str | None = None, target_code: str | None = None):
        self.screen = "merge_categories"
        self._clear()
        self._set_header("4.2", "Merge Item Categories")
        self.content_layout.addWidget(label(
            "Merge one category INTO another. Items in the MERGE category transfer to the INTO category; "
            "the MERGE category is deleted.", FG_DIM, 10, wrap=True))
        form = QWidget()
        grid = QGridLayout(form)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        self.cat_merge_source_edit = entry(20, source_code or "")
        self.cat_merge_target_edit = entry(20, target_code or "")
        for i, (text, edit) in enumerate((("MERGE category", self.cat_merge_source_edit),
                                          ("INTO category", self.cat_merge_target_edit))):
            grid.addWidget(label(f"{text:<16}:", FG, 11), i, 0)
            grid.addWidget(edit, i, 1)
        self.content_layout.addWidget(form)
        self.content_layout.addStretch(1)
        self._set_bar([("Merge", self.merge_category_form), ("Cancel", self.show_categories),
                       ("Main Menu", self.show_main_menu)])
        self.set_status("4.2 Merge Item Categories.")
        self.refresh_store_label()

    def merge_category_form(self):
        if not self._writable("merging categories"):
            return None
        try:
            res = self.db.merge_categories(self.cat_merge_source_edit.text().strip(),
                                           self.cat_merge_target_edit.text().strip())
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** CATEGORY MERGE FAILED: {exc} ***")
            return None
        self.show_categories()
        self.set_status(f"Merged category {res['source']} into {res['target']} "
                        f"({res['items_moved']} items moved).")
        return res

    # ------------------------------------------------------------------ 4.6 locations
    def show_locations(self):
        self.screen = "locations"
        self._clear()
        self._set_header("4.6", "In-Store Location File")
        readonly = self.is_readonly()
        if readonly:
            self.content_layout.addWidget(label(
                "APP DATABASE (READ-ONLY) — barcode-inventory databases have no locations table.",
                WARN, 10, wrap=True))
        top = QHBoxLayout()
        top.setSpacing(6)
        self.loc_code_edit = entry(8)
        self.loc_desc_edit = entry(26)
        self.loc_feet_edit = entry(8)
        for text, edit in (("Code:", self.loc_code_edit), ("Description:", self.loc_desc_edit),
                           ("Linear feet:", self.loc_feet_edit)):
            top.addWidget(label(text, FG, 10))
            top.addWidget(edit)
        top.addWidget(bar_button("[Save Location]", lambda: self.save_location_form(),
                                 enabled=not readonly))
        top.addStretch(1)
        self.content_layout.addLayout(top)

        self._locations_columns = location_columns()
        self.locations_table, self.locations_model = self._make_table(self._locations_columns, "location_code")
        self.locations_table.horizontalHeader().sectionClicked.connect(
            lambda idx: self._sort_locations_by_heading(self._locations_columns[idx].key))
        self.content_layout.addWidget(self.locations_table, 1)
        self.refresh_locations()
        self._autosize(self.locations_table, self._locations_columns, cap=560)
        if readonly:
            self._set_bar([("Delete Selected", self._delete_selected_location, {"state": "disabled"}),
                           ("Refresh", lambda: self.refresh_locations()),
                           ("Back", self.show_inventory_menu), ("Main Menu", self.show_main_menu)])
        else:
            self._set_bar([("Save Location", self.save_location_form, {"selected": True}),
                           ("Delete Selected", self._delete_selected_location),
                           ("Refresh", lambda: self.refresh_locations()),
                           ("Back", self.show_inventory_menu), ("Main Menu", self.show_main_menu)])
        self.set_status("4.6 In-Store Location File. Location codes can be imported via 10.6.1 (Location file).")
        self.refresh_store_label()

    def refresh_locations(self):
        rows = self.db.list_locations() if hasattr(self.db, "list_locations") else []
        state = self._sort_states["locations"]
        rows = sort_rows_for(rows, LOCATION_SORT_KEYS, state)
        if self.screen == "locations":
            self.locations_model.set_rows([dict(r) for r in rows])
            set_sort_indicator(self.locations_table, self._locations_columns, state.get("col"),
                               bool(state.get("desc")))
        return rows

    def _selected_location_code(self):
        if self.screen != "locations":
            return None
        sel = self.locations_table.selectionModel().selectedRows()
        row = sel[0].row() if sel else self.locations_table.currentIndex().row()
        if row < 0:
            return None
        record = self.locations_model.row_at(row)
        return row_val(record, "location_code") if record else None

    def save_location_form(self):
        if not self._writable("saving locations"):
            return None
        try:
            res = self.db.save_location(self.loc_code_edit.text().strip(),
                                        self.loc_desc_edit.text().strip(),
                                        self.loc_feet_edit.text().strip())
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** LOCATION SAVE FAILED: {exc} ***")
            return None
        self.loc_code_edit.setText("")
        self.loc_desc_edit.setText("")
        self.loc_feet_edit.setText("")
        self.refresh_locations()
        self.set_status(f"Saved location {res['code']}.")
        return res

    def _delete_selected_location(self):
        if not self._writable("deleting locations"):
            return None
        code = self._selected_location_code()
        if not code:
            self.set_status("Select a location row first.")
            return None
        try:
            self.db.delete_location(code)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** LOCATION DELETE FAILED: {exc} ***")
            return None
        self.refresh_locations()
        self.set_status(f"Deleted location {code}.")
        return True

    # ------------------------------------------------------------------ 6.1 inventory
    def show_inventory(self):
        self.screen = "inventory"
        self._clear()
        self._set_header("6.1.2", "Periodic Inventory Figures")
        readonly = self.is_readonly()
        cs = self.db.counts_summary()
        self.count_month_edit = entry(8, today_iso()[:7])
        self.count_code_edit = entry(18)
        self.count_qty_edit = entry(10)
        self.inv_summary_label = label(
            f"Domain: Periodic counts (6.1.1 many / 6.1.2 single)   Items: {self.db.item_count()}   "
            f"Count snapshot rows: {cs['rows']} (units {cs['units']:g})", FG_DIM, 10)
        self.content_layout.addWidget(self.inv_summary_label)
        if readonly:
            self.content_layout.addWidget(label(
                "APP DATABASE (READ-ONLY) — showing app quantities on hand; count entry is disabled. "
                "Count export (6.1.3) is available read-only.", WARN, 10, wrap=True))
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(label("1) Item Code:", FG, 10))
        self.count_code_edit.returnPressed.connect(lambda: self.save_count_entry())
        row.addWidget(self.count_code_edit)
        row.addWidget(label("Month:", FG, 10))
        row.addWidget(self.count_month_edit)
        row.addWidget(label("2) Qty Counted:", FG, 10))
        self.count_qty_edit.returnPressed.connect(lambda: self.save_count_entry())
        row.addWidget(self.count_qty_edit)
        row.addWidget(bar_button("[Save Count]", lambda: self.save_count_entry(), enabled=not readonly))
        self.count_info_label = label("", WARN, 10)
        row.addWidget(self.count_info_label)
        row.addStretch(1)
        self.content_layout.addLayout(row)

        self._inventory_columns = inventory_columns()
        self.inv_table, self.inv_model = self._make_table(self._inventory_columns, "code")
        self.inv_table.horizontalHeader().sectionClicked.connect(
            lambda idx: self._sort_inventory_by_heading(self._inventory_columns[idx].key))
        self.content_layout.addWidget(self.inv_table, 1)
        self.refresh_inventory()
        self._autosize(self.inv_table, self._inventory_columns, cap=440)
        if readonly:
            bar = [("Enter Count", self.save_count_entry, {"state": "disabled"}),
                   ("Export Count", lambda: self._export_counts_clicked()),
                   ("Refresh", lambda: self.refresh_inventory()),
                   ("Back", self.show_inventory_menu), ("Main Menu", self.show_main_menu)]
        else:
            bar = [("Enter Count", self.save_count_entry, {"selected": True}),
                   ("Export Count", lambda: self._export_counts_clicked()),
                   ("Refresh", lambda: self.refresh_inventory()),
                   ("Back", self.show_inventory_menu), ("Main Menu", self.show_main_menu)]
        self._set_bar(bar)
        self.set_status("6.1.2 Enter single counts: scan/enter item code and counted qty (saved per item). "
                        "6.1.3 exports INYYYYMM.TXT.")
        self.refresh_store_label()

    def refresh_inventory(self):
        rows = self.db.list_items()
        state = self._sort_states["inventory"]
        rows = sort_rows_for(rows, INVENTORY_SORT_KEYS, state)
        if self.screen == "inventory":
            self.inv_model.set_rows([dict(r) for r in rows[:MAX_TABLE_ROWS]])
            set_sort_indicator(self.inv_table, self._inventory_columns, state.get("col"),
                               bool(state.get("desc")))
        return rows

    def save_count_entry(self):
        if not self._writable("entering counts"):
            return None
        code = self.count_code_edit.text().strip()
        qty = self.count_qty_edit.text().strip()
        if not code or not qty:
            self.set_status("6.1.2 Enter Item Code and Qty Counted first.")
            return None
        try:
            res = self.db.record_count(code, qty, month=self.count_month_edit.text().strip() or None)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** COUNT FAILED: {exc} ***")
            return None
        self.count_info_label.setText(
            f"Counted {res['code']} — {res['description'][:26]} -> Qty {res['qty']:g} ({res['month']})")
        self.set_status(f"Count saved: {res['description']} ({res['code']}) qty={res['qty']:g} "
                        f"month={res['month']} (QOH set to counted quantity; snapshot stored).")
        self.count_code_edit.setText("")
        self.count_qty_edit.setText("")
        self.refresh_inventory()
        self.refresh_store_label()
        self.count_code_edit.setFocus()
        return res

    # ------------------------------------------------------------------ 8.9 pricing files
    def show_pricing(self):
        self.screen = "pricing"
        self._clear()
        self._set_header("8.9", "Process Price / Sale Files")
        readonly = self.is_readonly()
        self.content_layout.addWidget(label(
            "8.9.8  Process CoPOS Sales Files      (SA######.TXT)\n"
            "8.9.9  Process Price Change Files     (IPTMP###.TXT)\n\n"
            "Both file types update matching items in the simulator database.",
            FG_DIM, 11, wrap=True))
        if readonly:
            self.content_layout.addWidget(label(
                "APP DATABASE (READ-ONLY) — processing pricing/sale files is disabled.",
                WARN, 10, wrap=True))
        row = QHBoxLayout()
        row.addWidget(bar_button("8.9.9 Import Price File (IPTMP###.TXT)…",
                                 lambda: self._import_clicked("pricing"), enabled=not readonly))
        row.addWidget(bar_button("8.9.8 Import Sale File (SA######.TXT)…",
                                 lambda: self._import_clicked("sale_file"), enabled=not readonly))
        row.addStretch(1)
        self.content_layout.addLayout(row)
        self.pricing_log = text_view(wrap=True, size=9)
        self.content_layout.addWidget(self.pricing_log, 1)
        state = "disabled" if readonly else "normal"
        self._set_bar([("Price File", lambda: self._import_clicked("pricing"), {"state": state}),
                       ("Sale File", lambda: self._import_clicked("sale_file"), {"state": state}),
                       ("Back", self.show_pricing_menu), ("Main Menu", self.show_main_menu)])
        self.set_status("8.9 Process pricing / sale files ready.")
        self.refresh_store_label()

    # ------------------------------------------------------------------ 8.1 price editor
    def show_price_editor(self, code: str | None = None):
        self.screen = "price_editor"
        self._clear()
        self._set_header("8.1", "Enter Item Pricing")
        readonly = self.is_readonly()
        if readonly:
            self.content_layout.addWidget(label(
                "APP DATABASE (READ-ONLY) — viewing app prices; pricing cannot be saved.",
                WARN, 10, wrap=True))
        self.price_code_edit = entry(20, code or (self._price_code or ""))
        self.price_code_edit.returnPressed.connect(lambda: self.load_price_item())
        self.price_desc_label = label("(load an item code)", WARN, 11)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label("Item Code:", FG, 11))
        top.addWidget(self.price_code_edit)
        top.addWidget(bar_button("[Load]", lambda: self.load_price_item()))
        top.addWidget(self.price_desc_label)
        top.addStretch(1)
        self.content_layout.addLayout(top)

        self.price_cost_edit = entry(12)
        self.price_margin_edit = entry(8)
        self.price_srp_edit = entry(10)
        self.price_sale_edit = entry(10)
        self.price_starts_edit = entry(12)
        self.price_ends_edit = entry(12)
        form = QWidget()
        grid = QGridLayout(form)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)
        fields = [
            ("Unit Cost", self.price_cost_edit),
            ("Margin %", self.price_margin_edit),
            ("Unit SRP / Price", self.price_srp_edit),
            ("Sale Price", self.price_sale_edit),
            ("Sale Starts (MM/DD/YYYY)", self.price_starts_edit),
            ("Sale Ends (MM/DD/YYYY)", self.price_ends_edit),
        ]
        for i, (text, edit) in enumerate(fields):
            grid.addWidget(label(f"{text:<24}:", FG, 10), i, 0)
            grid.addWidget(edit, i, 1)
        self.content_layout.addWidget(form)

        calc = QHBoxLayout()
        calc.addWidget(bar_button("[Calc SRP from Cost+Margin]", lambda: self.calc_srp_from_margin()))
        calc.addWidget(bar_button("[Calc Margin from Cost+SRP]", lambda: self.calc_margin_from_price()))
        calc.addStretch(1)
        self.content_layout.addLayout(calc)
        self.content_layout.addWidget(label(
            "CoPOS calculates price by margin: SRP = cost / (1 - margin). "
            "Enter cost & margin and Calc SRP, or cost & SRP and Calc Margin. "
            "Sale price/date window feeds 8.2 and the register sale price window.",
            FG_DIM, 9, wrap=True))
        self.content_layout.addStretch(1)
        self._set_bar([("Save Pricing", self.save_price_form,
                        {"state": "disabled" if readonly else "normal",
                         "selected": not readonly}),
                       ("Load Item", lambda: self.load_price_item()),
                       ("Back", self.show_pricing_menu), ("Main Menu", self.show_main_menu)])
        if code:
            self.load_price_item(code)
        self.set_status("8.1/8.2 Enter Item Pricing. Load an item, edit cost/margin/SRP or sale price, then Save.")
        self.refresh_store_label()

    def load_price_item(self, code: str | None = None):
        code = (code or self.price_code_edit.text()).strip()
        if not code:
            self.set_status("8.1 Enter an item code first.")
            return None
        item = self.db.find_item(code, include_inactive=True)
        if item is None:
            self.set_status(f"*** Item not found: {code} ***")
            return None
        self._price_code = row_val(item, "code")
        self.price_code_edit.setText(self._price_code)
        desc = row_val(item, "description")
        self.price_desc_label.setText(f"{desc}  ({self._price_code})")
        self.price_cost_edit.setText(fmt_money(row_val(item, "unit_cost")))
        self.price_margin_edit.setText(fmt_num(row_val(item, "margin")))
        self.price_srp_edit.setText(fmt_money(row_val(item, "unit_srp")))
        self.price_sale_edit.setText(fmt_money(row_val(item, "sale_price")))
        self.price_starts_edit.setText(us_date(row_val(item, "sale_starts") or ""))
        self.price_ends_edit.setText(us_date(row_val(item, "sale_ends") or ""))
        self.set_status(f"Loaded pricing for {self._price_code}: {desc}")
        return item

    def calc_srp_from_margin(self):
        cost = parse_number(self.price_cost_edit.text())
        margin = parse_number(self.price_margin_edit.text())
        try:
            srp = CoPOSSim.price_from_margin(cost, margin)
        except ValueError as exc:
            self.set_status(f"*** {exc} ***")
            return None
        if srp is None:
            self.set_status("*** Enter Unit Cost and Margin % to calculate SRP. ***")
            return None
        self.price_srp_edit.setText(f"{srp:.2f}")
        self.set_status(f"Calculated SRP ${srp:.2f} from cost ${cost:.2f} at {margin:g}% margin.")
        return srp

    def calc_margin_from_price(self):
        cost = parse_number(self.price_cost_edit.text())
        srp = parse_number(self.price_srp_edit.text())
        if cost is None or srp in (None, 0):
            self.set_status("*** Enter Unit Cost and Unit SRP to calculate margin. ***")
            return None
        margin = CoPOSSim.margin_from_price(cost, srp)
        self.price_margin_edit.setText(f"{margin:g}")
        self.set_status(f"Calculated margin {margin:g}% from cost ${cost:.2f} and SRP ${srp:.2f}.")
        return margin

    def save_price_form(self):
        if not self._writable("saving pricing"):
            return None
        code = (self._price_code or self.price_code_edit.text()).strip()
        if not code:
            self.set_status("8.1 Load an item before saving pricing.")
            return None
        updates = {
            "unit_cost": self.price_cost_edit.text().strip(),
            "margin": self.price_margin_edit.text().strip(),
            "unit_srp": self.price_srp_edit.text().strip(),
            "sale_price": self.price_sale_edit.text().strip(),
            "sale_starts": self.price_starts_edit.text().strip(),
            "sale_ends": self.price_ends_edit.text().strip(),
        }
        try:
            item = self.db.update_item_fields(code, updates)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** PRICING SAVE FAILED: {exc} ***")
            return None
        self.set_status(f"Pricing saved for {code}: cost={fmt_money(row_val(item, 'unit_cost')) or '-'} "
                        f"margin={fmt_num(row_val(item, 'margin')) or '-'} "
                        f"SRP={fmt_money(row_val(item, 'unit_srp')) or '-'} "
                        f"sale={fmt_money(row_val(item, 'sale_price')) or '-'}")
        return item

    # ------------------------------------------------------------------ 6.9 replace text
    def show_replace_text(self):
        self.screen = "replace_text"
        self._clear()
        self._set_header("6.9", "Replace Text in Items")
        self.content_layout.addWidget(label(
            "6.9 Replace text in item descriptions, pack size or receipt description. "
            "Search is case-insensitive; replacement text keeps your case. "
            "(Real CoPOS menu path: 6.22.)", FG_DIM, 10, wrap=True))
        if self.is_readonly():
            self.content_layout.addWidget(label(
                "APP DATABASE (READ-ONLY) — replace text is disabled.", WARN, 10, wrap=True))
        self.replace_search_edit = entry(28)
        self.replace_with_edit = entry(28)
        form = QWidget()
        grid = QGridLayout(form)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        for i, (text, edit) in enumerate((("Search For", self.replace_search_edit),
                                          ("Replace With", self.replace_with_edit))):
            grid.addWidget(label(f"{text:<14}:", FG, 11), i, 0)
            grid.addWidget(edit, i, 1)
        self.content_layout.addWidget(form)
        checks_row = QHBoxLayout()
        self.replace_field_checks: dict[str, QCheckBox] = {}
        for key, text in (("description", "Description"), ("pack_size", "Pack Size"),
                          ("receipt_desc", "Receipt Description")):
            box = QCheckBox(text)
            box.setChecked(True)
            box.setFont(mono_font(10))
            self.replace_field_checks[key] = box
            checks_row.addWidget(box)
        checks_row.addStretch(1)
        self.content_layout.addLayout(checks_row)
        self.content_layout.addStretch(1)
        state = "disabled" if self.is_readonly() else "normal"
        self._set_bar([("Replace", self.replace_text_form, {"state": state}),
                       ("Back", self.show_inventory_menu), ("Main Menu", self.show_main_menu)])
        self.set_status("6.9 Replace Text in Items.")
        self.refresh_store_label()

    def replace_text_form(self):
        if not self._writable("replacing item text"):
            return None
        search = self.replace_search_edit.text().strip()
        fields = tuple(key for key, box in self.replace_field_checks.items() if box.isChecked())
        try:
            res = self.db.replace_item_text(search, self.replace_with_edit.text(), fields=fields)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** REPLACE FAILED: {exc} ***")
            return None
        self.set_status(f"Replaced {search!r} with {res['replace']!r} in {res['changed']} item(s) "
                        f"(fields: {', '.join(res['fields'])}).")
        return res

    # ------------------------------------------------------------------ 10.6.1 import
    def show_import(self):
        self.screen = "import"
        self._clear()
        self._set_header("10.6.1", "File Import")
        readonly = self.is_readonly()
        self.content_layout.addWidget(label(
            "Import CoPOS generic exports / templates or a CoPOS 4.1 Item Database .xlsx spreadsheet. "
            "Your file is auto-detected; template imports update non-blank cells, while an XLSX export is "
            "a full snapshot (blank cells applied, Excel dates converted, dirty tax/flag codes preserved). "
            "Large files import inside one transaction.", FG_DIM, 10, wrap=True))
        if readonly:
            self.content_layout.addWidget(label(
                "APP DATABASE (READ-ONLY) — importing is disabled. Switch to CoPOS database mode.",
                WARN, 10, wrap=True))
        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(3)
        choices = [
            ("Item DB Export (XLSX)…", "xlsx"),
            ("Categories (ITMCAT.TXT)…", "categories"),
            ("Items (ITEMS###.TXT)…", "items"),
            ("Counts (INYYYYMM.TXT)…", "counts"),
            ("In-Store Locations file…", "location"),
            ("Auto-detect any file…", None),
        ]
        for i, (text, kind) in enumerate(choices):
            btn = bar_button(text, lambda k=kind: self._import_clicked(k), enabled=not readonly)
            grid.addWidget(btn, i // 2, i % 2)
        self.content_layout.addLayout(grid)
        self.import_log = text_view(wrap=True, size=9)
        self.content_layout.addWidget(self.import_log, 1)
        state = "disabled" if readonly else "normal"
        self._set_bar([("Import File", lambda: self._import_clicked(None), {"state": state}),
                       ("Back", self.show_other_menu), ("Main Menu", self.show_main_menu)])
        self.set_status("10.6.1 File Import ready.")
        self.refresh_store_label()

    def _import_clicked(self, kind: str | None):
        if not self._writable("importing files"):
            return None
        initial = {"categories": "ITMCAT.TXT", "items": "ITEMS001.TXT",
                   "counts": f"IN{_dt.date.today().strftime('%Y%m')}.TXT",
                   "pricing": "IPTMP001.TXT", "sale_file": "SA000001.TXT",
                   "xlsx": ""}.get(kind or "", "")
        path, _filter = QFileDialog.getOpenFileName(
            self, "Choose a CoPOS file to import", initial,
            "CoPOS exports (XLSX, TXT, TSV) (*.XLSX *.xlsx *.xlsm *.TXT *.txt *.tsv);;"
            "Excel workbook (*.XLSX *.xlsx *.xlsm);;CoPOS text files (*.TXT *.txt *.tsv);;All files (*)")
        if not path:
            return None
        try:
            res = self.do_import_file(path, kind=kind)
        except Exception as exc:  # noqa: BLE001 - shown in the terminal UI
            self.set_status(f"*** IMPORT FAILED: {exc} ***")
            return None
        return res

    def do_import_file(self, path: str, kind: str | None = None):
        """Import one file by detected or forced kind (no dialogs; testable)."""
        if not self._writable("importing files"):
            return {"kind": kind or "?", "error": "App database mode is read-only"}
        res = self.db.import_file(path)
        if res.get("error"):
            msg = f"*** {res['error']} ***"
            self.set_status(msg)
            for wname in ("import_log", "pricing_log"):
                self._log_to(wname, msg)
            return res
        detail = ", ".join(f"{k}={v}" for k, v in res.items()
                           if k not in ("kind", "errors") and not isinstance(v, (list, dict)))
        lines = [f"=== IMPORTED {os.path.basename(path)} as {res.get('kind')}: {detail}"]
        for err in res.get("errors", [])[:20]:
            lines.append(f"  note: {err}")
        if res.get("unknown"):
            lines.append(f"  unknown codes: {', '.join(str(x) for x in res['unknown'][:10])}")
        text = "\n".join(lines)
        self._last_import_result = res
        self.set_status(f"{res.get('kind', 'file')} import: {detail}")
        for wname in ("import_log", "pricing_log"):
            self._log_to(wname, text)
        self.refresh_store_label()
        return res

    # ------------------------------------------------------------------ 10.6.2 export
    def show_export(self):
        self.screen = "export"
        self._clear()
        self._set_header("10.6.2", "File Export")
        readonly = self.is_readonly()
        src_txt = ("SOURCE: APP DATABASE (READ-ONLY) — exports reflect the app catalog view. "
                   "Transaction Log (TLOG) needs sales, so it is unavailable in this mode."
                   if readonly else
                   "Write CoPOS-compatible files (generic exports are importable by CoPOS).")
        self.content_layout.addWidget(label(src_txt, WARN if readonly else FG_DIM, 10, wrap=True))
        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)
        opts = [
            ("6.8 Item Export (ITEMS001.TXT)…", "items"),
            ("4.2 Item Categories (ITMCAT.TXT)…", "categories"),
            ("8.1 Pricing File (IPTMP001.TXT)…", "pricing"),
            ("6.21 Item Movement Report…", "movement"),
            ("6.1.3 Inventory Count (INYYYYMM.TXT)…", "counts"),
            ("3.21 Daily Sales Movement (DAILYMOVEMENT.TXT)…", "daily"),
            ("Transaction Log (txMMDDYY.TXT)…", "tlog"),
        ]
        for i, (text, kind) in enumerate(opts):
            grid.addWidget(bar_button(text, lambda k=kind: self._export_clicked(k)),
                           i // 2, i % 2)
        self.content_layout.addLayout(grid)
        self.export_log = text_view(wrap=True, size=9)
        self.content_layout.addWidget(self.export_log, 1)
        self._set_bar([("Export File", lambda: self._export_clicked("items")),
                       ("Back", self.show_other_menu), ("Main Menu", self.show_main_menu)])
        self.set_status("10.6.2 File Export ready. All files are tab-delimited with headers.")
        self.refresh_store_label()

    def default_export_name(self, kind: str, month: str | None = None, date: str | None = None) -> str:
        if kind == "items":
            return "ITEMS001.TXT"
        if kind == "categories":
            return "ITMCAT.TXT"
        if kind == "pricing":
            return "IPTMP001.TXT"
        if kind == "movement":
            return "MOVEMENT.TXT"
        if kind == "counts":
            m = (month or today_iso()[:7]).replace("-", "")
            return f"IN{m}.TXT"
        if kind == "daily":
            return "DAILYMOVEMENT.TXT"
        if kind == "tlog":
            d = date or self.db.latest_sale_date()
            yy, mm, dd = d.split("-")
            return f"tx{mm}{dd}{yy[2:4]}.txt"
        return "EXPORT.TXT"

    def export_text(self, kind: str, month: str | None = None, date: str | None = None) -> str:
        if kind == "items":
            return self.db.export_items_text()
        if kind == "categories":
            return self.db.export_categories_text()
        if kind == "pricing":
            return self.db.export_pricing_text()
        if kind == "movement":
            return self.db.export_movement_text()
        if kind == "daily":
            if self.is_readonly():
                raise ValueError("Daily Sales Movement export requires CoPOS database mode.")
            return self.db.export_daily_movement_text(date, date) if date else self.db.export_daily_movement_text()
        if kind == "counts":
            return self.db.export_counts_text(month)
        if kind == "tlog":
            return self.db.export_tlog_text(date)
        raise ValueError(f"unknown export kind: {kind}")

    def do_export(self, kind: str, path: str | None = None, month: str | None = None,
                  date: str | None = None) -> dict:
        """Write one export file and return info (no dialogs; testable)."""
        if path is None:
            path = os.path.join(os.path.dirname(os.path.abspath(self.db_path)),
                                self.default_export_name(kind, month, date))
        try:
            text = self.export_text(kind, month=month, date=date)
        except (SourceUnavailable, ValueError, KeyError) as exc:
            msg = f"*** EXPORT FAILED: {exc} ***"
            self.set_status(msg)
            self._log_to("export_log", msg)
            return {"kind": kind, "error": str(exc)}
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        self._last_export_path = path
        msg = f"=== EXPORTED {kind}: {path} ({len(text)} chars)"
        self.set_status(msg)
        self._log_to("export_log", msg)
        return {"kind": kind, "path": os.path.abspath(path), "chars": len(text)}

    def _export_clicked(self, kind: str):
        initial = self.default_export_name(kind)
        path, _filter = QFileDialog.getSaveFileName(
            self, "Save CoPOS export", initial,
            "CoPOS text files (*.TXT *.txt);;All files (*)", "CoPOS text files (*.TXT *.txt)")
        if not path:
            return None
        try:
            res = self.do_export(kind, path)
        except Exception as exc:  # noqa: BLE001 - shown in the terminal UI
            self.set_status(f"*** EXPORT FAILED: {exc} ***")
            return None
        return res

    def _export_counts_clicked(self):
        res = self._export_clicked("counts")
        if res is not None and "error" not in res:
            self.show_inventory()
        return res

    # ------------------------------------------------------------------ 3 reports
    def show_reports(self, report: str = "recap", date_from: str | None = None,
                     date_to: str | None = None):
        self.screen = "reports"
        self._report_kind = report
        self._clear()
        self._set_header("3", "Reports / Labels / Graphs")
        if self.is_readonly():
            self.content_layout.addWidget(label(
                "APP DATABASE (READ-ONLY) — catalog reports (valuation/missing cost) work; "
                "sales reports show a no-sales note. Switch to CoPOS database for sales history.",
                WARN, 10, wrap=True))
        barrow = QHBoxLayout()
        barrow.setSpacing(4)
        kinds = [("recap", "3.1 Recap"), ("dept", "3.2 by Dept"), ("movement", "3.4 Movement"),
                 ("returns", "3.7 Returns"), ("top", "3.12 Top Items"), ("daily", "3.21 Daily Movement"),
                 ("valuation", "6.5 Valuation"), ("missing-cost", "8.10.7 Missing Cost"),
                 ("on-sale", "8.10.2 On Sale"), ("reconcile", "10.10 App Audit")]
        for key, text in kinds:
            barrow.addWidget(bar_button(f"[{text}]", lambda kk=key: self.show_reports(kk),
                                        selected=(key == report)))
        barrow.addStretch(1)
        self.content_layout.addLayout(barrow)

        daterow = QHBoxLayout()
        daterow.setSpacing(6)
        self.report_from_edit = entry(11, date_from or "")
        self.report_to_edit = entry(11, date_to or "")
        daterow.addWidget(label("From:", FG, 10))
        daterow.addWidget(self.report_from_edit)
        daterow.addWidget(label("Thru:", FG, 10))
        daterow.addWidget(self.report_to_edit)
        daterow.addWidget(bar_button("[Generate]", lambda: self.generate_report(self._report_kind)))
        daterow.addWidget(label(
            f"Report: {REPORT_TITLES.get(report, report)} (blank dates = latest sale date)",
            FG_DIM, 10))
        daterow.addStretch(1)
        self.content_layout.addLayout(daterow)

        self.report_text = text_view(wrap=False, size=10)
        self.content_layout.addWidget(self.report_text, 1)
        # Upstream Tk's Generate buttons ignore the From/Thru entries (they
        # only pass the report kind; the entries seed the initial render).
        self._set_bar([("Generate", lambda: self.generate_report(self._report_kind),
                        {"selected": True}),
                       ("Back", self.show_main_menu), ("Main Menu", self.show_main_menu)])
        self._report_kind = report
        self.generate_report(report, date_from or None, date_to or None)
        self.set_status(f"Reports ready — {REPORT_TITLES.get(report, report)}. Use the buttons to switch reports; "
                        "dates optional (YYYY-MM-DD or MM/DD/YYYY).")
        self.refresh_store_label()

    def generate_report(self, kind: str, date_from: str | None = None,
                        date_to: str | None = None) -> str:
        self._report_kind = kind
        kwargs = {"date_from": date_from, "date_to": date_to}
        if kind == "recap":
            text = self.db.sales_recap_text(**kwargs)
        elif kind == "dept":
            text = self.db.department_sales_text(**kwargs)
        elif kind == "movement":
            text = self.db.export_movement_text(today=date_to or None)
        elif kind == "daily":
            if self.is_readonly():
                text = self.db._no_sales_text("Daily Sales (Movement) By Item")
            else:
                text = self.db.export_daily_movement_text(date_from or None, date_to or None)
        elif kind == "reconcile":
            text = self.reconcile_report_text()
        elif kind == "returns":
            text = self.db.returns_report_text(**kwargs)
        elif kind == "top":
            text = self.db.top_items_report_text(limit=15, **kwargs)
        elif kind == "valuation":
            text = self.db.inventory_valuation_text()
        elif kind == "missing-cost":
            text = self.db.items_missing_cost_text()
        elif kind == "on-sale":
            text = self.db.items_on_sale_text(date_from or None)
        else:
            text = f"Unknown report: {kind}\n"
        self._current_report = text
        if self.screen == "reports":
            self.report_text.setPlainText(text)
        return text

    def reconcile_report_text(self) -> str:
        try:
            if self.app_source is None:
                self.app_source = AppCatalogSource(self.app_db_dir)
            else:
                self.app_source.reload()
        except (FileNotFoundError, OSError, ValueError) as exc:
            return f"APP <-> CoPOS AUDIT unavailable: {exc}\n"
        app_items = list(self.app_source.list_items())
        copos_items = [dict(r) for r in self.sim_db.list_items()]
        return copos_recon.reconcile_text(copos_recon.reconcile_catalogs(app_items, copos_items))

    # ------------------------------------------------------------------ 9.1 constants / backup
    def show_constants(self):
        self.screen = "constants"
        self._clear()
        self._set_header("9.1.1", "Edit Constants")
        readonly = self.is_readonly()
        if readonly:
            self.content_layout.addWidget(label(
                "APP DATABASE (READ-ONLY) — constants cannot be changed in this mode.",
                WARN, 10, wrap=True))
        self.content_layout.addWidget(label(
            "Store name, sales tax rate %, and member discount rate %. Additional CoPOS constants "
            "(store address, security, membership, receipt options, system constants) are not modeled.",
            FG_DIM, 10, wrap=True))
        form = QWidget()
        grid = QGridLayout(form)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        self.const_edits = {
            "store_name": entry(34, self.db.get_meta("store_name", "CoPOS Sim Store")),
            "tax_rate": entry(34, self.db.get_meta("tax_rate", "7.0")),
            "member_discount_rate": entry(34, self.db.get_meta("member_discount_rate", "10.0")),
        }
        for i, (text, key) in enumerate((("Store Name", "store_name"),
                                         ("Sales Tax Rate %", "tax_rate"),
                                         ("Member Discount Rate %", "member_discount_rate"))):
            grid.addWidget(label(f"{text:<24}:", FG, 11), i, 0)
            grid.addWidget(self.const_edits[key], i, 1)
        self.content_layout.addWidget(form)
        self.content_layout.addStretch(1)
        state = "disabled" if readonly else "normal"
        self._set_bar([("Save Constants", self.save_constants_form,
                        {"state": state, "selected": not readonly}),
                       ("Back", self.show_system_menu), ("Main Menu", self.show_main_menu)])
        self.set_status("9.1.1 Edit Constants.")
        self.refresh_store_label()

    def save_constants_form(self):
        if not self._writable("saving constants"):
            return None
        name = self.const_edits["store_name"].text().strip() or "CoPOS Sim Store"
        try:
            tax = float(self.const_edits["tax_rate"].text().strip() or 0)
            disc = float(self.const_edits["member_discount_rate"].text().strip() or 0)
        except ValueError:
            self.set_status("*** Tax rate and member discount rate must be numbers. ***")
            return None
        if tax < 0 or disc < 0:
            self.set_status("*** Rates cannot be negative. ***")
            return None
        self.sim_db.set_meta("store_name", name)
        self.sim_db.set_meta("tax_rate", str(tax))
        self.sim_db.set_meta("member_discount_rate", str(disc))
        self.set_status(f"Constants saved: store={name!r} tax={tax:g}% member discount={disc:g}%.")
        self.refresh_store_label()
        return {"store_name": name, "tax_rate": tax, "member_discount_rate": disc}

    def backup_database(self, path: str | None = None) -> str | None:
        if not self._writable("backing up the database"):
            return None
        if path is None:
            stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            path = os.path.join(os.path.dirname(os.path.abspath(self.db_path)),
                                f"copos-sim-backup-{stamp}.db")
        try:
            out = self.sim_db.backup_database(path)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** BACKUP FAILED: {exc} ***")
            return None
        self.set_status(f"Database backed up to {out}.")
        return out

    def backup_clicked(self):
        if not self._writable("backing up the database"):
            return None
        path, _filter = QFileDialog.getSaveFileName(
            self, "Backup CoPOS simulator database",
            os.path.basename(self.default_export_name("items")).replace(".TXT", "") + "-backup.db",
            "SQLite database (*.db);;All files (*)")
        if not path:
            return None
        return self.backup_database(path)

    def show_disk_usage(self):
        size = os.path.getsize(self.db_path) if os.path.isfile(self.db_path) else 0
        self.show_scope(
            "9.8.3) Database — Disk Usage",
            f"Simulator database: {self.db_path}\n"
            f"Size: {size:,} bytes ({size / 1024:.1f} KiB)\n"
            f"Items: {self.sim_db.item_count()}  Categories: {self.sim_db.category_count()}\n"
            f"Sales transactions: {self.sim_db.sales_summary()['sales_count']}\n"
            f"App databases path: {self.app_db_dir}",
            back=self.show_system_menu)

    def show_item_count_info(self):
        self.show_scope(
            "9.10.6) Hidden Options — Item Count",
            f"Item count: {self.sim_db.item_count()} items\n"
            f"Category count: {self.sim_db.category_count()} categories\n"
            f"Active items: {len([r for r in self.sim_db.list_items() if (r['active'] or 'Y') != 'N'])}",
            back=self.show_system_menu)

    # ------------------------------------------------------------------ 10.8.1 calculator
    def show_calculator(self):
        self.screen = "calculator"
        self._clear()
        self._set_header("10.8.1", "Margin / Markup Calculator")
        form = QWidget()
        grid = QGridLayout(form)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        self.calc_cost_edit = entry(14)
        self.calc_price_edit = entry(14)
        self.calc_cost_edit.returnPressed.connect(lambda: self.calculate_margin())
        self.calc_price_edit.returnPressed.connect(lambda: self.calculate_margin())
        for i, (text, edit) in enumerate((("Unit Cost", self.calc_cost_edit),
                                          ("Selling Price (SRP)", self.calc_price_edit))):
            grid.addWidget(label(f"{text:<20}:", FG, 11), i, 0)
            grid.addWidget(edit, i, 1)
        self.content_layout.addWidget(form)
        self.calc_result_label = label("Enter cost and price, then Calculate.", WARN, 12, True)
        self.content_layout.addWidget(self.calc_result_label)
        self.content_layout.addWidget(label(
            "CoPOS prices by MARGIN: SRP = cost / (1 - margin). Markup = (price - cost) / cost. "
            "Example: $1.00 cost at 40% margin -> $1.00 / 0.60 = $1.67; 40% markup -> $1.40.",
            FG_DIM, 10, wrap=True))
        self.content_layout.addStretch(1)
        self._set_bar([("Calculate", self.calculate_margin, {"selected": True}),
                       ("Back", self.show_other_menu), ("Main Menu", self.show_main_menu)])
        self.set_status("10.8.1 Margin / Markup Calculator.")
        self.refresh_store_label()

    def calculate_margin(self):
        cost = parse_number(self.calc_cost_edit.text())
        price = parse_number(self.calc_price_edit.text())
        if cost is None or price is None or cost <= 0 or price <= 0:
            self.calc_result_label.setText("Enter a valid positive cost and selling price.")
            return None
        margin = (price - cost) / price * 100.0
        markup = (price - cost) / cost * 100.0
        text = f"Margin: {margin:.2f}%     Markup: {markup:.2f}%     Gross profit: ${price - cost:.2f}"
        self.calc_result_label.setText(text)
        self.set_status(f"10.8.1 {text}")
        return {"margin": round(margin, 2), "markup": round(markup, 2), "profit": round(price - cost, 2)}

    # ------------------------------------------------------------------ 10.9 departments
    def show_departments(self):
        rows = self.sim_db.conn.execute(
            "SELECT department, COUNT(*) AS n FROM items GROUP BY department ORDER BY department").fetchall()
        lines = ["Department list (this simulator's items):", ""]
        for record in rows:
            lines.append(f"  {record['department'] or '(blank)':<4}  {record['n']} item(s)")
        lines += ["", "CoPOS supports 17 departments; this clean-room clone defaults items to department 1 "
                      "because barcode-inventory databases have no department column."]
        self.show_scope("10.9) Department List", "\n".join(lines), back=self.show_other_menu)

    # ------------------------------------------------------------------ 11 help
    def show_help(self):
        self.screen = "help"
        self._scope_back = None
        self._clear()
        self._set_header("11", "Help and Resources")
        self.content_layout.addWidget(text_view(HELP_TEXT, wrap=True, size=10), 1)
        extra_row = QHBoxLayout()
        extra_row.setSpacing(6)
        extra_row.addWidget(bar_button("[Health & diagnostics]",
                                       self.show_diagnostics))
        extra_row.addWidget(bar_button("[Keyboard shortcuts]",
                                       self._show_shortcuts_help))
        extra_row.addStretch(1)
        self.content_layout.addLayout(extra_row)
        self._set_bar([("Back", self.show_main_menu), ("Main Menu", self.show_main_menu)])
        extra_lines = ["", "GLOBAL KEY COMMANDS (same on local Qt/Tk + web simulator):"]
        extra_lines += [f"  {k:<28} {v}" for k, v in copos_ref.GLOBAL_COMMANDS]
        self.content_layout.addWidget(label("\n".join(extra_lines), FG_DIM, 10, wrap=True))
        self.set_status("11 Help and Resources — F10 shows help; .v version; .O export filenames; 13 Controller.")
        self.refresh_store_label()

    def _show_shortcuts_help(self):
        extra = [("F6", "Search item database"), ("Esc", "Back / clear search")]
        dlg = TextReportDialog(self, "Keyboard shortcuts",
                               shortcut_help_text(extra), width=640, height=400)
        dlg.setModal(False)
        dlg.show()
        self._shortcuts_dialog = dlg
        return dlg

    def _diagnostics_text(self) -> str:
        try:
            items = self.db.item_count()
        except Exception:
            items = "unavailable"
        return "\n".join([
            "CoPOS Simulator — local health & diagnostics",
            "=============================================",
            f"Source mode: {self.source_mode}",
            f"Read only: {self.is_readonly()}",
            f"Database: {self.db_path}",
            f"App database dir: {self.app_db_dir}",
            f"Items: {items}",
            f"Current screen: {self.screen}",
            f"Today override: {self.today or 'system date'}",
            f"Status: {self.status_text}",
        ])

    def show_diagnostics(self):
        dlg = DiagnosticsDialog(
            self, "Health & diagnostics — CoPOS Sim", self._diagnostics_text)
        dlg.setModal(False)
        dlg.show()
        self._diagnostics_dialog = dlg
        return dlg

    # ------------------------------------------------------------------ misc
    def seed_demo(self, today: str | None = None):
        if self.source_mode != "copos":
            self.set_status("*** Switch to CoPOS database mode to seed demo data. ***")
            return None
        seed = self.sim_db.seed_dirty_demo(today=today)
        self.refresh_store_label()
        self.set_status(f"Seeded dirty demo data: {seed.get('items')} items, {seed.get('categories')} categories")
        if self.screen == "main_menu":
            self.show_main_menu()
        return seed

    def counts_text(self, month: str | None = None) -> str:
        return self.db.export_counts_text(month)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="CoPOS Clone desktop simulator (PySide6 clean-room test double)")
    parser.add_argument(
        "--db", help="simulator SQLite database file (default ./copos-sim.db)")
    parser.add_argument("--demo", action="store_true", help="(re)seed dirty demo data on start")
    parser.add_argument("--today", help="override demo / sale date YYYY-MM-DD")
    parser.add_argument(
        "--app-db", help="barcode-inventory databases folder for App database (read-only) mode "
                         "(default: sibling barcode-inventory/databases)")
    parser.add_argument("--source", choices=["copos", "app"], default="copos",
                        help="start in CoPOS database mode (default) or App database (read-only) mode")
    return parser


def parse_args(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.today:
        normalized = simdb.parse_date_iso(args.today)
        if not normalized:
            parser.error("--today must be a date in YYYY-MM-DD format")
        args.today = normalized
    return args


def create_app(argv=None) -> int:
    args = parse_args(argv)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    apply_copos_theme(app)
    window = CoposMainWindow(db_path=args.db, demo=args.demo, today=args.today,
                             app_db_dir=args.app_db, source=args.source)
    window.show()
    return app.exec()


def main(argv=None) -> int:
    return create_app(argv)


if __name__ == "__main__":
    sys.exit(main())
