#!/usr/bin/env python3
"""CoPOS Clone — clean-room, CoPOS-styled desktop simulator for testing.

A blue-screen text-mode Tkinter front end over ``CoPOSSim`` (copos_sim_db.py),
styled after the real CoPOS terminal screens (deep royal-blue background,
white monospaced text, cyan active input fields, ``[4.1]`` / ``>>> Title <<<``
headers, numeric command prompt and the light ``You Can:`` choice bar at the
bottom).

Two data sources, switchable from the top SOURCE bar or with ``switch_source``:

  ``copos``  the simulator's own CoPOS database (read/write) — import large
             store CoPOS exports here, ring sales, edit items.
  ``app``    a READ-ONLY CoPOS-style view over the user's barcode-inventory
             SQLite databases (``../barcode-inventory/databases`` or
             ``--app-db``): see the app catalog in the same CoPOS screens
             ("conversely") without writing to the app databases.

Menu paths mirror the documented CoPOS menu numbering (1 Register, 3 Reports,
4 Database, 6 Inventory, 8 Pricing/Margin, 9 System, 10 Other, 11 Help).
Receivables (2), Special Orders (5) and Membership (7) are outside the
clean-room clone's scope and open an explanatory page.

Not affiliated with CoPOS — a test double implementing the published screens
and file formats for exercising the copos-bridge translation layer.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import os
import sys
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from copos_sim_db import CoPOSSim, parse_number, today_iso
from copos_sources import AppCatalogSource, SourceUnavailable, default_app_db_dir
import copos_reference as copos_ref
import copos_reconcile as copos_recon

# Authentic CoPOS terminal palette (deep blue screen, white text, cyan fields)
BG = "#0000A8"
FG = "#FFFFFF"
FG_DIM = "#B4CCFF"
MUTED = "#8FB4FF"
INPUT_BG = "#00AAAA"
INPUT_FG = "#000000"
BAR_BG = "#C0C0C0"
BAR_FG = "#000000"
SELECT_BG = "#AA0000"
SELECT_FG = "#FFFFFF"
WARN = "#FFFF66"
RED = "#FF5555"
GREEN = "#66FF99"
MAX_TABLE_ROWS = 3000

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


def _pick_family(root, candidates):
    available = set(tkfont.families(root))
    for c in candidates:
        if c in available:
            return c
    return "TkFixedFont"


def _row_val(row, key, default=""):
    """Read a key from either a sqlite3.Row or a plain dict."""
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key] if key in row.keys() else default
    except Exception:  # noqa: BLE001
        return default


def _money(v) -> str:
    if v is None or v == "":
        return ""
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return str(v)


def _num(v) -> str:
    if v is None or v == "":
        return ""
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return str(v)


class SimApp(tk.Tk):
    def __init__(self, db_path=None, demo=False, today=None, app_db_dir=None, source="copos"):
        super().__init__()
        self.db_path = db_path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "copos-sim.db")
        self.sim_db = CoPOSSim(self.db_path)
        if demo or self.sim_db.item_count() == 0:
            self.sim_db.seed_dirty_demo(today=today)
        self.app_db_dir = os.path.abspath(app_db_dir or default_app_db_dir())
        self.app_source: AppCatalogSource | None = None
        self.source_mode = "copos"
        self.db = self.sim_db
        self.title("CoPOS 4.4 (Clean-Room Clone) — TEST DOUBLE")
        self.geometry("1180x760")
        self.minsize(980, 640)
        self.configure(bg=BG)
        self.mono = _pick_family(self, ["DejaVu Sans Mono", "Liberation Mono", "Menlo", "Courier New"])
        self._style_ttk()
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
        self._sort_states = {
            "items": {"col": None, "desc": False},
            "categories": {"col": None, "desc": False},
            "inventory": {"col": None, "desc": False},
            "locations": {"col": None, "desc": False},
        }
        self._build_shell()
        self.show_main_menu()
        if source == "app":
            self.switch_source("app")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind_all("<Escape>", self._on_escape)
        self.bind_all("<F10>", lambda _e: self.show_help())
        self.bind_all("<Control-Alt-F2>", lambda _e: self.show_controller())

    # ------------------------------------------------------------------ theme/widgets
    def _style_ttk(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", background=BG, fieldbackground=BG, foreground=FG,
                        bordercolor=BG, font=(self.mono, 10), rowheight=22, borderwidth=0)
        style.map("Treeview", background=[("selected", INPUT_BG)],
                  foreground=[("selected", INPUT_FG)])
        style.configure("Treeview.Heading", background=BAR_BG, foreground=BAR_FG,
                        font=(self.mono, 10, "bold"), relief="flat")
        style.map("Treeview.Heading", background=[("active", "#D8D8D8")])
        style.configure("Vertical.TScrollbar", background=BAR_BG, troughcolor=BG,
                        arrowcolor=BAR_FG, bordercolor=BG)
        style.configure("Horizontal.TScrollbar", background=BAR_BG, troughcolor=BG,
                        arrowcolor=BAR_FG, bordercolor=BG)

    def _label(self, parent, text, fg=FG, size=11, bold=False, **kw):
        return tk.Label(parent, text=text, bg=kw.pop("bg", BG), fg=fg,
                        font=(self.mono, size, "bold" if bold else "normal"), **kw)

    def _entry(self, parent, var, width=18, **kw):
        font = kw.pop("font", (self.mono, 11))
        ent = tk.Entry(parent, textvariable=var, bg=INPUT_BG, fg=INPUT_FG,
                       insertbackground=INPUT_FG, relief="flat", highlightthickness=1,
                       highlightbackground=FG, highlightcolor=FG, font=font,
                       width=width, **kw)
        return ent

    def _bind_enter(self, widget, callback):
        """Bind main Enter and numeric-keypad Enter (X11 keysym KP_Enter)."""
        widget.bind("<Return>", callback)
        widget.bind("<KP_Enter>", callback)
        return widget

    def _button(self, parent, text, cmd, selected=False, state="normal", anchor="center", size=10):
        b = tk.Button(parent, text=text, command=cmd,
                      bg=SELECT_BG if selected else BAR_BG,
                      fg=SELECT_FG if selected else BAR_FG,
                      activebackground=SELECT_BG, activeforeground=SELECT_FG,
                      disabledforeground="#666666", relief="flat", bd=0,
                      highlightthickness=0, font=(self.mono, size, "bold"), padx=9, pady=4,
                      cursor="hand2", state=state, anchor=anchor)
        return b

    def _build_shell(self):
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=12, pady=(8, 0))
        head.columnconfigure(1, weight=1)
        self.header_left = tk.Label(head, text="", bg=BG, fg=FG, font=(self.mono, 11),
                                    anchor="w", justify="left")
        self.header_left.grid(row=0, column=0, sticky="nw")
        self.header_center = tk.Label(head, text="", bg=BG, fg=FG, font=(self.mono, 13, "bold"),
                                      anchor="center", justify="center")
        self.header_center.grid(row=0, column=1, sticky="n")
        self.header_right = tk.Label(head, text="", bg=BG, fg=FG, font=(self.mono, 11),
                                     anchor="e", justify="right")
        self.header_right.grid(row=0, column=2, sticky="ne")

        rule = tk.Label(self, text="-" * 128, bg=BG, fg=FG_DIM, font=(self.mono, 9), anchor="w")
        rule.pack(fill="x", padx=12)

        srcbar = tk.Frame(self, bg=BG)
        srcbar.pack(fill="x", padx=12, pady=(2, 2))
        tk.Label(srcbar, text="SOURCE:", bg=BG, fg=FG_DIM, font=(self.mono, 10, "bold")).pack(side="left")
        self.src_btn_copos = self._button(srcbar, "CoPOS database", lambda: self.switch_source("copos"), size=9)
        self.src_btn_copos.pack(side="left", padx=(8, 4))
        self.src_btn_app = self._button(srcbar, "App database (READ-ONLY)", lambda: self.switch_source("app"), size=9)
        self.src_btn_app.pack(side="left", padx=(0, 8))
        self.source_info = tk.Label(srcbar, text="", bg=BG, fg=FG_DIM, font=(self.mono, 10), anchor="w")
        self.source_info.pack(side="left", fill="x", expand=True)
        self.store_label = self.source_info

        self.content = tk.Frame(self, bg=BG)
        self.content.pack(fill="both", expand=True, padx=14, pady=(4, 4))

        status_wrap = tk.Frame(self, bg=BG)
        status_wrap.pack(fill="x", side="top")
        self.status_var = tk.StringVar(value="Select an option.")
        tk.Label(status_wrap, textvariable=self.status_var, bg=BG, fg=FG, anchor="w",
                 font=(self.mono, 10), wraplength=1150, justify="left").pack(
            side="left", fill="x", expand=True, padx=14, pady=(0, 3))

        # Pack the choice bar last so it sits at the bottom.
        self.choice_bar = tk.Frame(self, bg=BAR_BG)
        self.choice_bar.pack(fill="x", side="bottom")
        self.choice_bar.pack_forget()
        self.choice_bar.pack(fill="x", side="bottom")

    def _set_bar(self, buttons, selected=None):
        for w in self.choice_bar.winfo_children():
            w.destroy()
        tk.Label(self.choice_bar, text="You Can:", bg=BAR_BG, fg=BAR_FG,
                 font=(self.mono, 10, "bold")).pack(side="left", padx=(10, 4), pady=5)
        for i, item in enumerate(buttons):
            if len(item) == 3:
                text, cmd, opts = item
            else:
                text, cmd = item
                opts = {}
            is_sel = opts.get("selected", selected == text or (selected is None and i == 0 and opts.get("highlight", False)))
            self._button(self.choice_bar, f"[{text}]", cmd, selected=is_sel,
                         state=opts.get("state", "normal"), size=9).pack(side="left", padx=3, pady=4)
        tk.Frame(self.choice_bar, bg=BAR_BG).pack(side="left", fill="x", expand=True)

    def _clear(self):
        for w in self.content.winfo_children():
            w.destroy()

    def _set_header(self, code: str, title: str, right: str | None = None):
        now = _dt.datetime.now()
        self.header_left.configure(text=f"[{code}]")
        self.header_center.configure(text=f">>> {title} <<<")
        self.header_right.configure(
            text=right if right is not None else f"{now.strftime('%b %d, %Y')}\n{now.strftime('%I:%M %p').lstrip('0')}")

    def _set_main_header(self):
        now = _dt.datetime.now()
        self.header_left.configure(text=f"v4.4   {now.strftime('%I:%M %p').lstrip('0')}\n[Rel: 06/09/26]")
        self.header_center.configure(text="<<<< CoPOS - Main Menu >>>>\n[F10] for Help\n855-772-6767")
        self.header_right.configure(
            text=f"Station: 104\nJob =>:      5\n{now.strftime('%a %m/%d/%y')}")

    def _title(self, text: str):
        tk.Label(self.content, text=text, bg=BG, fg=FG, font=(self.mono, 12, "bold"), anchor="w").pack(
            fill="x", pady=(0, 6))

    def _note(self, text: str, fg=FG_DIM, wraplength=1120):
        tk.Label(self.content, text=text, bg=BG, fg=fg, font=(self.mono, 10),
                 justify="left", anchor="w", wraplength=wraplength).pack(fill="x", pady=(0, 6))

    def _dashed(self, label="ITEMS"):
        tk.Label(self.content, text=f"{'-' * 28}[I T E M S]{'-' * 44}", bg=BG, fg=FG_DIM,
                 font=(self.mono, 9), anchor="w").pack(fill="x", pady=(2, 0))

    def set_status(self, msg: str):
        self.status_var.set(msg)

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
        for btn, mode in ((self.src_btn_copos, "copos"), (self.src_btn_app, "app")):
            btn.configure(bg=SELECT_BG if active == mode else BAR_BG,
                          fg=SELECT_FG if active == mode else BAR_FG)
        if active == "app":
            self.source_info.configure(text=self._app_info())
        else:
            self.source_info.configure(
                text=f"CoPOS database: {os.path.basename(self.db_path)}  ·  "
                     f"items: {self.sim_db.item_count()}  ·  categories: {self.sim_db.category_count()}  ·  "
                     f"build 4.4 (clean-room)")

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
            "register": lambda: self.show_register(),
            "items": lambda: self.show_items(),
            "item_editor": lambda: self.show_item_editor(self._item_editor_code),
            "merge_items": self.show_merge_items,
            "categories": lambda: self.show_categories(),
            "category_editor": lambda: self.show_category_editor(self._category_editor_code),
            "locations": lambda: self.show_locations(),
            "inventory": lambda: self.show_inventory(),
            "pricing": lambda: self.show_pricing(),
            "price_editor": lambda: self.show_price_editor(self._price_code),
            "import": lambda: self.show_import(),
            "export": lambda: self.show_export(),
            "reports": lambda: self.show_reports(self._report_kind if hasattr(self, "_report_kind") else "recap"),
            "constants": lambda: self.show_constants(),
            "calculator": lambda: self.show_calculator(),
            "replace_text": lambda: self.show_replace_text(),
            "help": lambda: self.show_help(),
            "reference": lambda: self.show_reference(getattr(self, "_reference_code", "11.12")),
            "controller": lambda: self.show_controller(),
        }
        renderer = map_.get(screen, self.show_main_menu)
        renderer()

    def _on_close(self):
        try:
            if self.app_source is not None:
                self.app_source.close()
        finally:
            try:
                self.sim_db.close()
            finally:
                try:
                    self.destroy()
                except tk.TclError:
                    pass

    # ------------------------------------------------------------------ menus
    def _render_options(self, code: str, title: str, options, dispatch: dict, note: str | None = None,
                        status: str = "Select the desired Option By Number:", prompt: bool = True):
        self._clear()
        if code == "" and title == "Main Menu":
            self._set_main_header()
        else:
            self._set_header(code, title)
        if note:
            self._note(note)
        for key, label, action in options:
            lbl = tk.Label(self.content, text=label, bg=BG, fg=FG, font=(self.mono, 12, "bold"),
                           anchor="w", cursor="hand2", padx=18)
            lbl.pack(fill="x", pady=1)
            lbl.bind("<Button-1>", lambda _e, a=action: a())
        self._menu_dispatch = dispatch
        if prompt:
            tk.Label(self.content, text="", bg=BG).pack(pady=4)
            prow = tk.Frame(self.content, bg=BG)
            prow.pack(fill="x", pady=(4, 0))
            tk.Label(prow, text="Select the desired Option By Number:", bg=BG, fg=FG,
                     font=(self.mono, 11)).pack(side="left")
            self.menu_command_var = tk.StringVar()
            ent = self._entry(prow, self.menu_command_var, width=24)
            ent.pack(side="left", padx=8)
            self._bind_enter(ent, lambda _e: self._submit_menu_option())
            self.menu_entry = ent
            ent.focus_set()
        self.set_status(status)
        self.refresh_store_label()

    def _submit_menu_option(self):
        cmd = self.menu_command_var.get()
        ok = self.execute_menu_command(cmd)
        if ok and hasattr(self, "menu_command_var"):
            self.menu_command_var.set("")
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

    def _on_escape(self, _event=None):
        self.go_back()
        return "break"

    def show_main_menu(self):
        self.screen = "main_menu"
        dispatch = {
            "0": self.show_register, "1": self.show_register, "1.1": self.show_register,
            "2": lambda: self.show_scope("2) Receivables (IOUs)",
                                         "Receivables / IOUs (menu 2) are not modeled by this clean-room clone.\n"
                                         "CoPOS tracks member IOUs, payouts and statements here."),
            "3": self.show_reports, "3.1": lambda: self.show_reports("recap"),
            "3.2": lambda: self.show_reports("dept"), "3.4": lambda: self.show_reports("movement"),
            "3.7": lambda: self.show_reports("returns"),
            "4": self.show_database_menu, "4.1": self.show_items, "4.2": self.show_categories,
            "4.6": self.show_locations,
            "5": lambda: self.show_scope("5) Special Orders",
                                         "Special Orders (menu 5) are not modeled by this clean-room clone."),
            "6": self.show_inventory_menu, "6.1": self.show_inventory,
            "6.1.1": self.show_inventory, "6.1.2": self.show_inventory,
            "6.1.3": self.show_inventory, "6.5": lambda: self.show_reports("valuation"),
            "6.8": self.show_export, "6.9": self.show_replace_text,
            "7": lambda: self.show_scope("7) Membership",
                                         "Membership (menu 7: sales/equity/patronage reports) is not modeled by "
                                         "this clean-room clone."),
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
        self._render_options("", "Main Menu", options, dispatch,
                             status="CoPOS clean-room simulator ready. Type a menu path (4.1, 6.1.2, 10.6.1…) and press Enter.")

    def show_database_menu(self):
        self.screen = "database_menu"
        dispatch = {
            "4.1": self.show_items, "4.2": self.show_categories, "4.6": self.show_locations,
            "4": self.show_main_menu, "0": self.show_main_menu, "back": self.show_main_menu,
        }
        options = [
            ("4.1", "*4.1) ITEM  — add / edit / query / merge / delete", self.show_items),
            ("4.2", "*4.2) ITEM CATEGORY  — add / edit / merge / delete", self.show_categories),
            ("4.6", "*4.6) IN-STORE LOCATION  — locations file", self.show_locations),
            ("4.7", " 4.7) Units of Sale (EA / LBS / …)",
             lambda: self.show_scope("4.7) Units of Sale",
                                     "CoPOS units of sale used by this simulator: EA (each), LBS (pounds), OZ.\n"
                                     "Random-weight categories default to LBS; other items default to EA.")),
            ("4.11", " 4.11) EMPLOYEES — EMPS####.TXT reference", lambda: self.show_reference("4.11")),
        ]
        self._render_options("4", "Database", options, dispatch,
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
            ("6.5", " 6.5) INVENTORY VALUATION / STATUS", lambda: self.show_reports("valuation")),
            ("6.8", " 6.8) EXPORT ITEMS (ITEMS001.TXT)", self.show_export),
            ("6.9", " 6.9) REPLACE TEXT IN ITEMS", self.show_replace_text),
            ("6.21", " 6.21) EXPORT ITEMS (ITEMS###.TXT)", lambda: self.show_reference("6.21")),
            ("6.26", " 6.26) IMPORT INGREDIENTS", lambda: self.show_reference("6.26")),
            ("6.10", " 6.10) INACTIVATE ITEMS",
             lambda: self.show_scope("6.10) Inactivate Items",
                                     "Set an item's Active field to N in 4.1 Item Edit.\n"
                                     "Inactive items are hidden from register lookups and item queries.")),
        ]
        self._render_options("6", "Inventory / Item", options, dispatch,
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
        self._render_options("8", "Pricing / Margin", options, dispatch,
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
        self._render_options("9", "System Maintenance", options, dispatch,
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
        self._render_options("10", "Other / Custom / Controller", options, dispatch,
                             note="CoSAT, timekeeping, hotlists, lending library, EBT, security and other modules\n"
                                  "are not modeled by this clean-room clone.")

    def _reference_text(self, code: str):
        if code == ".v":
            return "Version", "Version / License", copos_ref.version_text()
        if code == "on":
            return "ON", "Signed-on / Station Status", copos_ref.signed_on_text(
                self.sim_db.get_meta("store_name", "CoPOS Sim Store"))
        title, body = copos_ref.REFERENCE_SCREENS.get(code, (code, "No reference page."))
        return code, title, body

    def show_reference(self, code: str, back=None):
        self.screen = "reference"
        self._reference_code = code
        self._reference_back = back or self.show_main_menu
        self._clear()
        head, title, body = self._reference_text(code)
        self._set_header(head, title)
        widget = tk.Text(self.content, bg=BG, fg=FG, relief="flat", highlightthickness=0,
                         font=(self.mono, 10), wrap="word", padx=4, pady=2)
        widget.insert("1.0", body)
        widget.configure(state="disabled")
        widget.pack(fill="both", expand=True)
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
        self._render_options("13", "Controller (server console)", options, dispatch, note=body)
        self._set_bar([("STATUS", dispatch["13.1"]), ("BACKUP", self.backup_clicked),
                       ("BACK", self.show_main_menu), ("MAIN MENU", self.show_main_menu)])
        self.set_status("Controller (server Option 13 / Ctrl+Alt+F2) — clean-room simulation; no live server touched.")
        self.refresh_store_label()

    def show_scope(self, title: str, text: str, back=None):
        self.screen = "help"
        self._scope_back = back or self.show_main_menu
        self._clear()
        head = title.split(")")[0].strip()
        self._set_header(head, title.split(")", 1)[-1].strip() if ")" in title else title)
        self._note(text)
        self._set_bar([("BACK", back or self.show_main_menu), ("MAIN MENU", self.show_main_menu)])
        self.set_status(f"{title} — informational page (not part of the clean-room scope).")

    # ------------------------------------------------------------------ 1 Register
    def show_register(self):
        self.screen = "register"
        self._clear()
        self._cart = []
        self._last_receipt = ""
        self._set_header("1.1", "Record a Sale")
        if self.is_readonly():
            tk.Label(self.content, text="*** APP DATABASE MODE (READ-ONLY): sales entry is disabled. "
                                       "Switch to CoPOS database in the SOURCE bar to ring sales. ***",
                     bg=BG, fg=WARN, font=(self.mono, 11, "bold"), anchor="w").pack(fill="x", pady=(0, 6))

        # Member / date / cashier line
        top = tk.Frame(self.content, bg=BG)
        top.pack(fill="x", pady=(0, 4))
        self.member_var = tk.StringVar()
        self.cashier_var = tk.StringVar(value="BR")
        tk.Label(top, text="Member:", bg=BG, fg=FG, font=(self.mono, 11)).pack(side="left")
        self.member_entry = self._entry(top, self.member_var, width=18)
        self.member_entry.pack(side="left", padx=(4, 16))
        tk.Label(top, text="Cashier:", bg=BG, fg=FG, font=(self.mono, 11)).pack(side="left")
        self._entry(top, self.cashier_var, width=5).pack(side="left", padx=(4, 16))
        now = _dt.datetime.now()
        sale_d = self._sale_date or today_iso()
        tk.Label(top, text=f"Date : {now.strftime('%a %m/%d/%y')}   Time : {now.strftime('%I:%M %p').lstrip('0')}   "
                           f"Sale date: {sale_d}",
                 bg=BG, fg=FG_DIM, font=(self.mono, 10)).pack(side="left")

        # Scan fields
        scan = tk.Frame(self.content, bg=BG)
        scan.pack(fill="x", pady=(0, 4))
        self.code_var = tk.StringVar()
        self.qty_var = tk.StringVar(value="1")
        tk.Label(scan, text="Item (scan / PLU / alt / +word):", bg=BG, fg=FG,
                 font=(self.mono, 11)).pack(side="left")
        self.code_entry = self._entry(scan, self.code_var, width=26)
        self.code_entry.pack(side="left", padx=(4, 12))
        self._bind_enter(self.code_entry, lambda _e: self.ring_item())
        tk.Label(scan, text="Qty:", bg=BG, fg=FG, font=(self.mono, 11)).pack(side="left")
        self.qty_entry = self._entry(scan, self.qty_var, width=8)
        self.qty_entry.pack(side="left", padx=(4, 12))
        self._bind_enter(self.qty_entry, lambda _e: self.ring_item())

        totals = tk.Frame(self.content, bg=BG)
        totals.pack(fill="x", pady=(2, 2))
        self.gross_label = tk.Label(totals, text="Gross: $0.00", bg=BG, fg=FG, font=(self.mono, 10))
        self.discount_label = tk.Label(totals, text="Discounts: $0.00", bg=BG, fg=FG, font=(self.mono, 10))
        self.tax_label = tk.Label(totals, text="Tax: $0.00", bg=BG, fg=FG, font=(self.mono, 10))
        self.total_label = tk.Label(totals, text="Total Sale: $0.00", bg=BG, fg=WARN, font=(self.mono, 12, "bold"))
        self.gross_label.pack(side="left", padx=(0, 22))
        self.discount_label.pack(side="left", padx=(0, 22))
        self.tax_label.pack(side="left", padx=(0, 22))
        self.total_label.pack(side="left")

        self._dashed("ITEMS")
        tk.Label(self.content, text="Line  Item Description                 Tax?      Price     Qty   Extension",
                 bg=BG, fg=FG_DIM, font=(self.mono, 9), anchor="w").pack(fill="x")
        self.sale_list = tk.Listbox(self.content, bg=BG, fg=FG, relief="flat",
                                    font=(self.mono, 10), selectbackground=INPUT_BG,
                                    selectforeground=INPUT_FG, activestyle="none",
                                    highlightthickness=0, height=10)
        self.sale_list.pack(fill="both", expand=True, pady=(2, 4))
        self.receipt_label = tk.Label(self.content, text="", bg=BG, fg=GREEN, font=(self.mono, 9),
                                      justify="left", anchor="w", wraplength=1100)
        self.receipt_label.pack(fill="x", pady=(0, 4))

        if self.is_readonly():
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
        if not self.is_readonly():
            self.set_status("1.1 Record a Sale. Scan an item code and press Enter (F5 records the sale).")
        self._update_totals()
        self.refresh_store_label()

    def _line_preview(self, item, qty: float, price_override=None):
        if hasattr(self.db, "active_sale_price"):
            price, used_sale = self.db.active_sale_price(item, self._sale_date or today_iso())
        else:
            price, used_sale = _row_val(item, "unit_srp"), False
        if price_override is not None:
            price, used_sale = price_override, False
        if price is None or price <= 0:
            raise ValueError(f"item {_row_val(item, 'code')} has no sellable price")
        ext = round(price * qty, 2)
        return price, ext, used_sale

    def ring_item(self, code: str | None = None, qty: str | None = None):
        if not self._writable("ringing sales"):
            return None
        code = (code if code is not None else self.code_var.get()).strip()
        qty_s = (qty if qty is not None else self.qty_var.get()).strip() or "1"
        if not code:
            self.set_status("Scan or type an item code first.")
            return None
        qty = parse_number(qty_s)
        if qty is None or qty <= 0:
            self.set_status(f"Invalid quantity: {qty_s}")
            return None
        item = self.db.find_item(code)
        if item is None:
            self.set_status(f"*** UNKNOWN OR INACTIVE ITEM: {code} ***")
            return None
        try:
            price, ext, used_sale = self._line_preview(item, qty)
        except (ValueError, KeyError) as exc:
            self.set_status(f"*** {exc} ***")
            return None
        self._cart.append({"code": _row_val(item, "code"), "qty": qty})
        self._update_totals()
        desc = _row_val(item, "description")
        self.set_status(f"RANG: {desc}  ({_row_val(item, 'code')})")
        self.code_var.set("")
        try:
            self.qty_var.set("1")
            self.code_entry.focus_set()
        except tk.TclError:
            pass
        return {"code": _row_val(item, "code"), "description": desc, "qty": qty,
                "price": price, "extension": ext}

    def clear_sale(self):
        self._cart = []
        if hasattr(self, "sale_list") and self.sale_list.winfo_exists():
            self.sale_list.delete(0, "end")
        self._update_totals()
        self.set_status("Sale cleared.")

    def _update_totals(self):
        if not hasattr(self, "gross_label") or not self.gross_label.winfo_exists():
            return
        if not self._cart:
            self.gross_label.configure(text="Gross: $0.00")
            self.discount_label.configure(text="Discounts: $0.00")
            self.tax_label.configure(text="Tax: $0.00")
            self.total_label.configure(text="Total Sale: $0.00")
            self.sale_list.delete(0, "end")
            return
        self.sale_list.delete(0, "end")
        gross = disc = tax = total = 0.0
        member = self.member_var.get().strip()
        mrate = float(self.db.get_meta("member_discount_rate", "10.0") or 0) / 100.0
        trate = float(self.db.get_meta("tax_rate", "7.0") or 0) / 100.0
        for i, entry in enumerate(self._cart, 1):
            item = self.db.find_item(entry["code"])
            price, ext, used_sale = self._line_preview(item, entry["qty"])
            d = round(ext * mrate, 2) if (member and mrate > 0 and
                                         (_row_val(item, "discountable") or "").upper() == "Y") else 0.0
            t = round((ext - d) * trate, 2) if (str(_row_val(item, "taxable") or "").strip().upper().startswith("Y")) else 0.0
            gross += ext
            disc += d
            tax += t
            total += ext - d + t
            desc = _row_val(item, "description")
            tax_s = "Y" if str(_row_val(item, "taxable") or "").strip().upper().startswith("Y") else "N"
            self.sale_list.insert(
                "end",
                f"{i:>4}  {desc[:32]:<32}  {tax_s}  {price:>7.2f} {entry['qty']:>5g} {ext:>9.2f}"
                + ("  SALE" if used_sale else ""))
        self.gross_label.configure(text=f"Gross: ${gross:,.2f}")
        self.discount_label.configure(text=f"Discounts: ${disc:,.2f}")
        self.tax_label.configure(text=f"Tax: ${tax:,.2f}")
        self.total_label.configure(text=f"Total Sale: ${total:,.2f}")

    def tender_sale(self, tender: str = "cash"):
        if not self._writable("tendering sales"):
            return None
        if not self._cart:
            self.set_status("No items rung — scan an item before tendering.")
            return None
        try:
            res = self.db.register_sale(
                self._cart, cashier=self.cashier_var.get().strip() or "BR",
                member_no=self.member_var.get().strip(), tender=tender,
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
        self.sale_list.delete(0, "end")
        self._update_totals()
        if hasattr(self, "receipt_label") and self.receipt_label.winfo_exists():
            self.receipt_label.configure(text=receipt)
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
                self._cart, cashier=self.cashier_var.get().strip() or "BR",
                return_date=self._sale_date or None, method=4)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** RETURN FAILED: {exc} ***")
            return None
        receipt = (f"*** RETURN #{res['return_no']} COMPLETE ***  {res['return_date']}  "
                   f"gross=${res['gross_return']:.2f}  tax=${res['sales_tax']:.2f}  "
                   f"net=${res['net_return']:.2f}  items={res['items_count']}")
        self._last_receipt = receipt
        self._cart = []
        self.sale_list.delete(0, "end")
        self._update_totals()
        self.receipt_label.configure(text=receipt)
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

    def price_check(self):
        code = self.code_var.get().strip() if hasattr(self, "code_var") else ""
        if not code:
            self.set_status("1.10 Price Check: enter an item code first.")
            return None
        item = self.db.find_item(code)
        if item is None:
            self.set_status(f"1.10 Price Check: item {code} not found or inactive.")
            return None
        price, _ext, used_sale = self._line_preview(item, 1.0)
        desc = _row_val(item, "description")
        cat = _row_val(item, "category_code")
        srp = _row_val(item, "unit_srp")
        msg = (f"1.10 PRICE CHECK  {desc} ({_row_val(item, 'code')})  "
               f"SRP=${float(srp or 0):.2f}  effective=${price:.2f}"
               + ("  (SALE)" if used_sale else "") + f"  cat={cat or '-'}")
        self.set_status(msg)
        if hasattr(self, "receipt_label") and self.receipt_label.winfo_exists():
            self.receipt_label.configure(text=msg)
        return {"item": item, "price": price, "sale": used_sale, "text": msg}

    # ------------------------------------------------------------------ 4.1 items
    def _make_tree(self, parent, cols, spec, sort_handler=None):
        frame = tk.Frame(parent, bg=BG)
        frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(frame, columns=cols, show="headings")
        labels = {}
        for col, label, width in spec:
            labels[col] = label
            if sort_handler is not None:
                tree.heading(col, text=label, command=lambda c=col: sort_handler(c))
            else:
                tree.heading(col, text=label)
            tree.column(col, width=width, anchor="w", stretch=(col == "description"))
        tree._sort_labels = labels  # base heading text for ▲/▼ indicators
        y = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        x = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=y.set, xscrollcommand=x.set)
        y.pack(side="right", fill="y")
        x.pack(side="bottom", fill="x")
        tree.pack(side="left", fill="both", expand=True)
        tree.tag_configure("inactive", foreground=FG_DIM)
        tree.tag_configure("negative", foreground=RED)
        return tree

    # -- clickable heading sorting -----------------------------------------
    @staticmethod
    def _sort_cell_value(value, numeric: bool):
        if numeric:
            s = str(value).strip().replace(",", "").replace("$", "").replace("%", "")
            try:
                return (0, float(s))
            except ValueError:
                return (1, str(value).casefold())
        return (0, str(value).casefold())

    def _sort_rows(self, rows, key_map, state):
        """Sort all rows for a table; blank cells always go last."""
        col = state.get("col")
        if not col or col not in key_map:
            return list(rows)
        getter, numeric = key_map[col]
        nonblank = []
        blanks = []
        for r in rows:
            try:
                v = getter(r)
            except Exception:  # noqa: BLE001 - tolerate odd dirty rows
                v = None
            if v is None or (isinstance(v, str) and not v.strip()):
                blanks.append(r)
            else:
                nonblank.append((self._sort_cell_value(v, numeric), r))
        nonblank.sort(key=lambda pair: pair[0], reverse=bool(state.get("desc")))
        return [r for _, r in nonblank] + blanks

    def _toggle_sort(self, table_key: str, col: str) -> dict:
        st = self._sort_states.setdefault(table_key, {"col": None, "desc": False})
        if st.get("col") == col:
            st["desc"] = not st.get("desc", False)
        else:
            st["col"] = col
            st["desc"] = False
        return st

    def _update_sort_headings(self, tree, col: str | None, desc: bool):
        labels = getattr(tree, "_sort_labels", {})
        for c, label in labels.items():
            arrow = ""
            if c == col:
                arrow = " ▼" if desc else " ▲"
            tree.heading(c, text=f"{label}{arrow}")

    def _sort_items_by_heading(self, col: str):
        self._toggle_sort("items", col)
        self.refresh_items()
        return self._sort_states["items"]

    def _sort_categories_by_heading(self, col: str):
        self._toggle_sort("categories", col)
        self.refresh_categories()
        return self._sort_states["categories"]

    def _sort_inventory_by_heading(self, col: str):
        self._toggle_sort("inventory", col)
        self.refresh_inventory()
        return self._sort_states["inventory"]

    def _sort_locations_by_heading(self, col: str):
        self._toggle_sort("locations", col)
        self.refresh_locations()
        return self._sort_states["locations"]

    def show_items(self):
        self.screen = "items"
        self._clear()
        self._set_header("4.1", "Item Database (with Query)")
        if self.is_readonly():
            self._note("APP DATABASE (READ-ONLY) — showing barcode-inventory products as CoPOS items "
                       "(derived category codes, SRP = srp else legacy price). Editing is disabled.",
                       fg=WARN)
        top = tk.Frame(self.content, bg=BG)
        top.pack(fill="x", pady=(0, 4))
        tk.Label(top, text="Query / Find:", bg=BG, fg=FG, font=(self.mono, 10)).pack(side="left")
        self.search_var = tk.StringVar()
        entry = self._entry(top, self.search_var, width=34)
        entry.pack(side="left", padx=6)
        self._bind_enter(entry, lambda _e: self.refresh_items())
        self._button(top, "[Search (F6)]", self.refresh_items, size=9).pack(side="left", padx=3)
        self.items_count_label = tk.Label(top, text="", bg=BG, fg=FG_DIM, font=(self.mono, 10))
        self.items_count_label.pack(side="right")

        wrap = tk.Frame(self.content, bg=BG)
        wrap.pack(fill="both", expand=True)
        cols = ("code", "description", "dept", "category", "brand", "cost", "srp", "qoh", "active", "item_int", "src")
        self.items_tree = self._make_tree(wrap, cols, [
            ("code", "Item Code", 115), ("description", "Description", 250), ("dept", "Dept", 45),
            ("category", "Category", 75), ("brand", "Brand", 75), ("cost", "Cost", 62),
            ("srp", "SRP", 62), ("qoh", "QOH", 55), ("active", "Act", 40), ("item_int", "Int#", 50),
            ("src", "Source DB", 100),
        ], sort_handler=self._sort_items_by_heading)
        self.items_tree.bind("<Double-1>", lambda _e: self._edit_selected_item())
        self.refresh_items()
        if self.is_readonly():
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
        if self.is_readonly():
            self.set_status("4.1 Item Database (APP DATABASE READ-ONLY): view/search only — switch to "
                            "CoPOS database mode to add, edit, delete or merge items.")
        else:
            self.set_status("4.1 Item Database. Add/Edit/Delete/Merge; double-click a row to edit (search F6).")
        self.refresh_store_label()

    def refresh_items(self, search: str | None = None):
        if search is not None:
            self.search_var.set(search)
        rows = self.db.list_items(self.search_var.get() if hasattr(self, "search_var") else "")
        item_sort_map = {
            "code": (lambda r: _row_val(r, "code"), False),
            "description": (lambda r: _row_val(r, "description"), False),
            "dept": (lambda r: _row_val(r, "department"), True),
            "category": (lambda r: _row_val(r, "category_code"), False),
            "brand": (lambda r: _row_val(r, "brand_display") or _row_val(r, "brand_code"), False),
            "cost": (lambda r: _row_val(r, "unit_cost"), True),
            "srp": (lambda r: _row_val(r, "unit_srp"), True),
            "qoh": (lambda r: _row_val(r, "qty_on_hand"), True),
            "active": (lambda r: _row_val(r, "active", "Y"), False),
            "item_int": (lambda r: _row_val(r, "item_int"), True),
            "src": (lambda r: _row_val(r, "source_db") or "CoPOS", False),
        }
        state = self._sort_states["items"]
        rows = self._sort_rows(rows, item_sort_map, state)
        if not hasattr(self, "items_tree") or not self.items_tree.winfo_exists():
            return rows
        self._update_sort_headings(self.items_tree, state.get("col"), state.get("desc", False))
        self.items_tree.delete(*self.items_tree.get_children())
        shown = rows[:MAX_TABLE_ROWS]
        for r in shown:
            tags = []
            if (_row_val(r, "active", "Y") or "Y") == "N":
                tags.append("inactive")
            if (_row_val(r, "qty_on_hand", 0) or 0) < 0:
                tags.append("negative")
            brand = _row_val(r, "brand_display") or _row_val(r, "brand_code")
            src = _row_val(r, "source_db") or "CoPOS"
            self.items_tree.insert("", "end", tags=tags, values=(
                _row_val(r, "code"), _row_val(r, "description"), _row_val(r, "department"),
                _row_val(r, "category_code"), brand, _money(_row_val(r, "unit_cost")),
                _money(_row_val(r, "unit_srp")), _num(_row_val(r, "qty_on_hand")),
                _row_val(r, "active", "Y"), _row_val(r, "item_int") or "", src))
        total = self.db.item_count()
        suffix = f" (showing first {len(shown)})" if len(rows) > len(shown) else ""
        self.items_count_label.configure(text=f"{len(rows)} item(s) found{suffix} / {total} total")
        return rows

    def _selected_item_code(self):
        if not hasattr(self, "items_tree") or not self.items_tree.winfo_exists():
            return None
        sel = self.items_tree.selection()
        if not sel:
            return None
        vals = self.items_tree.item(sel[0], "values")
        return vals[0] if vals else None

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
        code = self._selected_item_code()
        if not code:
            self.set_status("Select an item row first, then choose [Delete].")
            return
        self.delete_item_code(code, confirm=True)

    def delete_item_code(self, code: str, confirm: bool = True):
        if not self._writable("deleting items"):
            return False
        if confirm:
            try:
                ok = messagebox.askyesno("Delete item", f"Delete item {code}?", parent=self)
            except tk.TclError:
                ok = False
            if not ok:
                return False
        try:
            self.db.delete_item(code)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** DELETE FAILED: {exc} ***")
            return False
        self.set_status(f"Deleted item {code}.")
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
        self._note("Enter an Item Code (scan a UPC or type .PLU for the next available PLU). "
                   "CoPOS naming: type, variety, size — e.g. Apple Cortland Local. "
                   "Save writes every field shown (blank clears the field). "
                   + ("APP DATABASE MODE: read-only — Save is disabled." if self.is_readonly() else ""),
                   fg=WARN if self.is_readonly() else FG_DIM)
        form = tk.Frame(self.content, bg=BG)
        form.pack(fill="both", expand=True)
        self.item_vars: dict[str, tk.StringVar] = {}
        half = (len(ITEM_FORM_FIELDS) + 1) // 2
        for col_group, fields in enumerate((ITEM_FORM_FIELDS[:half], ITEM_FORM_FIELDS[half:])):
            f = tk.Frame(form, bg=BG)
            f.grid(row=0, column=col_group, sticky="nw", padx=(0, 26))
            for row, (key, label) in enumerate(fields):
                var = tk.StringVar()
                if item is not None:
                    v = _row_val(item, key)
                    if key in ("sale_starts", "sale_ends", "date_added") and v:
                        from copos_sim_db import us_date
                        v = us_date(v)
                    elif key in NUMERIC_FORM_FIELDS and v not in (None, ""):
                        v = _money(v) if key in ("unit_cost", "unit_srp", "sale_price") else _num(v)
                    elif key in ("qty_on_hand", "reorder_level") and v in (None, ""):
                        v = ""
                    var.set("" if v is None else str(v))
                else:
                    defaults = {"department": "1", "item_units": "EA", "food_item": "Y",
                                "random_weight": "N", "taxable": "N", "discountable": "Y",
                                "ebt_eligible": "Y", "active": "Y", "qty_on_hand": "0"}
                    if key == "code":
                        defaults[key] = ""
                    var.set(defaults.get(key, ""))
                self.item_vars[key] = var
                tk.Label(f, text=f"{label:<27}:", bg=BG, fg=FG, font=(self.mono, 10),
                         anchor="w").grid(row=row, column=0, sticky="w", pady=1)
                ent = self._entry(f, var, width=20, font=(self.mono, 10))
                ent.grid(row=row, column=1, sticky="w", padx=(3, 0), pady=1)
                if key == "code" and row == 0:
                    self.item_code_entry = ent
                    ent.focus_set()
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

    def _save_item_continue(self):
        res = self.save_item_form(continue_new=True)
        return res

    def save_item_form(self, continue_new: bool = False):
        if not self._writable("saving items"):
            return None
        data = {k: v.get().strip() for k, v in self.item_vars.items()}
        for k in NUMERIC_FORM_FIELDS:
            if k in data and data[k] == "":
                data[k] = ""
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
        self._note("Merge one item INTO another. Sales history and counts move to the target item; "
                   "the source item is deleted. Both items must exist. (Cannot delete an item with sales "
                   "history — merge or inactivate it instead.)")
        form = tk.Frame(self.content, bg=BG)
        form.pack(fill="x", pady=(0, 8))
        self.merge_source_var = tk.StringVar(value=source_code or "")
        self.merge_target_var = tk.StringVar(value=target_code or "")
        for i, (label, var) in enumerate((("MERGE item code", self.merge_source_var),
                                          ("INTO item code", self.merge_target_var))):
            tk.Label(form, text=f"{label:<16}:", bg=BG, fg=FG, font=(self.mono, 11)).grid(
                row=i, column=0, sticky="w", pady=2)
            self._entry(form, var, width=20).grid(row=i, column=1, sticky="w", padx=6, pady=2)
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
        src = self.merge_source_var.get().strip()
        tgt = self.merge_target_var.get().strip()
        try:
            res = self.db.merge_items(src, tgt)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** MERGE FAILED: {exc} ***")
            return None
        self.set_status(f"Merged {res['source']} into {res['target']} "
                        f"({res['sales_lines_moved']} sales line(s) moved).")
        self.show_items()
        self.refresh_store_label()
        self.set_status(f"Merged {res['source']} into {res['target']} ({res['sales_lines_moved']} sales line(s) moved).")
        return res

    # ------------------------------------------------------------------ 4.2 categories
    def show_categories(self):
        self.screen = "categories"
        self._clear()
        self._set_header("4.2", "Item Category Database (with Query)")
        if self.is_readonly():
            self._note("APP DATABASE (READ-ONLY) — category codes are derived from distinct barcode-inventory "
                       "categories (deterministic <=8 char codes). Editing is disabled.", fg=WARN)
        wrap = tk.Frame(self.content, bg=BG)
        wrap.pack(fill="both", expand=True)
        cols = ("code", "description", "food", "rw", "margin", "int")
        self.cats_tree = self._make_tree(wrap, cols, [
            ("code", "Category Code", 120), ("description", "Description", 360),
            ("food", "Food Items", 90), ("rw", "R/Wt Items", 100), ("margin", "Margin", 80),
            ("int", "Int#", 60),
        ], sort_handler=self._sort_categories_by_heading)
        self.cats_tree.bind("<Double-1>", lambda _e: self._edit_selected_category())
        self.refresh_categories()
        if self.is_readonly():
            mut = {"state": "disabled"}
            bar = [("Add", self.show_category_editor, mut), ("Edit", self._edit_selected_category, mut),
                   ("Delete", self._delete_selected_category, mut), ("Merge", self.show_merge_categories, mut),
                   ("Refresh", self.refresh_categories), ("Back", self.show_database_menu),
                   ("Main Menu", self.show_main_menu)]
        else:
            bar = [("Add", self.show_category_editor, {"selected": True}),
                   ("Edit", self._edit_selected_category),
                   ("Delete", self._delete_selected_category),
                   ("Merge", self.show_merge_categories),
                   ("Refresh", self.refresh_categories),
                   ("Back", self.show_database_menu),
                   ("Main Menu", self.show_main_menu)]
        self._set_bar(bar)
        self.set_status("4.2 Item Category Database. Categories help organize items within departments; "
                        "an item belongs to one category at a time.")
        self.refresh_store_label()

    def refresh_categories(self):
        rows = self.db.list_categories()
        cat_sort_map = {
            "code": (lambda r: _row_val(r, "code"), False),
            "description": (lambda r: _row_val(r, "description"), False),
            "food": (lambda r: _row_val(r, "food_item"), False),
            "rw": (lambda r: _row_val(r, "random_weight"), False),
            "margin": (lambda r: _row_val(r, "margin"), True),
            "int": (lambda r: _row_val(r, "category_int"), True),
        }
        state = self._sort_states["categories"]
        rows = self._sort_rows(rows, cat_sort_map, state)
        if hasattr(self, "cats_tree") and self.cats_tree.winfo_exists():
            self._update_sort_headings(self.cats_tree, state.get("col"), state.get("desc", False))
            self.cats_tree.delete(*self.cats_tree.get_children())
            for r in rows:
                self.cats_tree.insert("", "end", values=(
                    _row_val(r, "code"), _row_val(r, "description"),
                    _row_val(r, "food_item"), _row_val(r, "random_weight"),
                    _num(_row_val(r, "margin")), _row_val(r, "category_int")))
        return rows

    def _selected_category_code(self):
        if not hasattr(self, "cats_tree") or not self.cats_tree.winfo_exists():
            return None
        sel = self.cats_tree.selection()
        if not sel:
            return None
        vals = self.cats_tree.item(sel[0], "values")
        return vals[0] if vals else None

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
        if confirm:
            try:
                ok = messagebox.askyesno("Delete category", f"Delete category {code}?", parent=self)
            except tk.TclError:
                ok = False
            if not ok:
                return False
        try:
            self.db.delete_category(code)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** CATEGORY DELETE FAILED: {exc} ***")
            return False
        self.set_status(f"Deleted category {code}.")
        self.refresh_categories()
        return True

    def show_category_editor(self, code: str | None = None):
        self.screen = "category_editor"
        self._clear()
        self._set_header("4.2", "Item Category Add / Edit")
        editing = code is not None
        cat = None
        if editing:
            for r in self.db.list_categories():
                if _row_val(r, "code") == code:
                    cat = r
                    break
            if cat is None:
                self.set_status(f"*** Category not found: {code} ***")
                self.show_categories()
                return
        self._category_editor_code = code if editing else None
        if self.is_readonly():
            self._note("APP DATABASE MODE (READ-ONLY): category editing is disabled.", fg=WARN)
        form = tk.Frame(self.content, bg=BG)
        form.pack(fill="x", pady=(4, 8))
        self.category_vars: dict[str, tk.StringVar] = {}
        fields = [
            ("code", "1) Category Code", (code or "") if cat is not None else ""),
            ("description", "2) Description", _row_val(cat, "description") if cat is not None else ""),
            ("food_item", "3) Food Items? Y/N", _row_val(cat, "food_item", "Y") if cat is not None else "Y"),
            ("random_weight", "4) R/Wt Items? Y/N", _row_val(cat, "random_weight", "N") if cat is not None else "N"),
            ("margin", "5) Category Default Margin", _num(_row_val(cat, "margin")) if cat is not None else "33"),
        ]
        for i, (key, label, val) in enumerate(fields, 1):
            var = tk.StringVar(value=str(val if val is not None else ""))
            self.category_vars[key] = var
            tk.Label(form, text=f"{label:<30}:", bg=BG, fg=FG, font=(self.mono, 11)).grid(
                row=i, column=0, sticky="w", pady=3)
            self._entry(form, var, width=34).grid(row=i, column=1, sticky="w", padx=(4, 0), pady=3)
        self._note("Code max 8 characters; description max 30 characters. "
                   "SPINS Category, EBT Status and Tax Status (fields 6-8 on real CoPOS) are not modeled here.",
                   fg=MUTED)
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
        data = {k: v.get().strip() for k, v in self.category_vars.items()}
        try:
            res = self.db.save_category(data, original_code=self._category_editor_code)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** CATEGORY SAVE FAILED: {exc} ***")
            return None
        self.set_status(f"Category {res['action']}: {res['code']} — {data.get('description', '')}")
        self.show_categories()
        self.refresh_store_label()
        self.set_status(f"Category {res['action']}: {res['code']} — {data.get('description', '')}")
        return res

    def show_merge_categories(self, source_code: str | None = None, target_code: str | None = None):
        self.screen = "merge_categories"
        self._clear()
        self._set_header("4.2", "Merge Item Categories")
        self._note("Merge one category INTO another. Items in the MERGE category transfer to the INTO category; "
                   "the MERGE category is deleted.")
        form = tk.Frame(self.content, bg=BG)
        form.pack(fill="x", pady=(0, 8))
        self.cat_merge_source_var = tk.StringVar(value=source_code or "")
        self.cat_merge_target_var = tk.StringVar(value=target_code or "")
        for i, (label, var) in enumerate((("MERGE category", self.cat_merge_source_var),
                                          ("INTO category", self.cat_merge_target_var))):
            tk.Label(form, text=f"{label:<16}:", bg=BG, fg=FG, font=(self.mono, 11)).grid(
                row=i, column=0, sticky="w", pady=2)
            self._entry(form, var, width=20).grid(row=i, column=1, sticky="w", padx=6, pady=2)
        self._set_bar([("Merge", self.merge_category_form), ("Cancel", self.show_categories),
                       ("Main Menu", self.show_main_menu)])
        self.set_status("4.2 Merge Item Categories.")
        self.refresh_store_label()

    def merge_category_form(self):
        if not self._writable("merging categories"):
            return None
        try:
            res = self.db.merge_categories(self.cat_merge_source_var.get().strip(),
                                           self.cat_merge_target_var.get().strip())
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** CATEGORY MERGE FAILED: {exc} ***")
            return None
        self.show_categories()
        self.set_status(f"Merged category {res['source']} into {res['target']} ({res['items_moved']} items moved).")
        return res

    # ------------------------------------------------------------------ 4.6 locations
    def show_locations(self):
        self.screen = "locations"
        self._clear()
        self._set_header("4.6", "In-Store Location File")
        if self.is_readonly():
            self._note("APP DATABASE (READ-ONLY) — barcode-inventory databases have no locations table.", fg=WARN)
        top = tk.Frame(self.content, bg=BG)
        top.pack(fill="x", pady=(0, 6))
        self.loc_code_var = tk.StringVar()
        self.loc_desc_var = tk.StringVar()
        self.loc_feet_var = tk.StringVar()
        for label, var, width in (("Code:", self.loc_code_var, 8), ("Description:", self.loc_desc_var, 26),
                                  ("Linear feet:", self.loc_feet_var, 8)):
            tk.Label(top, text=label, bg=BG, fg=FG, font=(self.mono, 10)).pack(side="left", padx=(0, 3))
            self._entry(top, var, width=width).pack(side="left", padx=(0, 10))
        state = "disabled" if self.is_readonly() else "normal"
        b = self._button(top, "[Save Location]", self.save_location_form, size=9, state=state)
        b.pack(side="left")
        wrap = tk.Frame(self.content, bg=BG)
        wrap.pack(fill="both", expand=True)
        cols = ("code", "description", "feet")
        self.locations_tree = self._make_tree(wrap, cols, [
            ("code", "Location Code", 150), ("description", "Description", 460), ("feet", "Linear Feet", 120),
        ], sort_handler=self._sort_locations_by_heading)
        self.refresh_locations()
        if self.is_readonly():
            self._set_bar([("Delete Selected", self._delete_selected_location, {"state": "disabled"}),
                           ("Refresh", self.refresh_locations), ("Back", self.show_inventory_menu),
                           ("Main Menu", self.show_main_menu)])
        else:
            self._set_bar([("Save Location", self.save_location_form, {"selected": True}),
                           ("Delete Selected", self._delete_selected_location),
                           ("Refresh", self.refresh_locations), ("Back", self.show_inventory_menu),
                           ("Main Menu", self.show_main_menu)])
        self.set_status("4.6 In-Store Location File. Location codes can be imported via 10.6.1 (Location file).")
        self.refresh_store_label()

    def refresh_locations(self):
        rows = self.db.list_locations() if hasattr(self.db, "list_locations") else []
        loc_sort_map = {
            "code": (lambda r: _row_val(r, "location_code"), False),
            "description": (lambda r: _row_val(r, "description"), False),
            "feet": (lambda r: _row_val(r, "linear_feet"), True),
        }
        state = self._sort_states["locations"]
        rows = self._sort_rows(rows, loc_sort_map, state)
        if hasattr(self, "locations_tree") and self.locations_tree.winfo_exists():
            self._update_sort_headings(self.locations_tree, state.get("col"), state.get("desc", False))
            self.locations_tree.delete(*self.locations_tree.get_children())
            for r in rows:
                self.locations_tree.insert("", "end", values=(
                    _row_val(r, "location_code"), _row_val(r, "description"), _num(_row_val(r, "linear_feet"))))
        return rows

    def save_location_form(self):
        if not self._writable("saving locations"):
            return None
        try:
            res = self.db.save_location(self.loc_code_var.get().strip(),
                                        self.loc_desc_var.get().strip(),
                                        self.loc_feet_var.get().strip())
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** LOCATION SAVE FAILED: {exc} ***")
            return None
        self.loc_code_var.set(""); self.loc_desc_var.set(""); self.loc_feet_var.set("")
        self.refresh_locations()
        self.set_status(f"Saved location {res['code']}.")
        return res

    def _delete_selected_location(self):
        if not self._writable("deleting locations"):
            return None
        sel = self.locations_tree.selection()
        if not sel:
            self.set_status("Select a location row first.")
            return None
        code = self.locations_tree.item(sel[0], "values")[0]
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
        cs = self.db.counts_summary()
        self.count_month_var = tk.StringVar(value=today_iso()[:7])
        self.count_code_var = tk.StringVar()
        self.count_qty_var = tk.StringVar()
        tk.Label(self.content,
                 text=f"Domain: Periodic counts (6.1.1 many / 6.1.2 single)   Items: {self.db.item_count()}   "
                      f"Count snapshot rows: {cs['rows']} (units {cs['units']:g})",
                 bg=BG, fg=FG_DIM, font=(self.mono, 10), anchor="w").pack(fill="x", pady=(0, 4))
        if self.is_readonly():
            self._note("APP DATABASE (READ-ONLY) — showing app quantities on hand; count entry is disabled. "
                       "Count export (6.1.3) is available read-only.", fg=WARN)
        # 6.1.2 single-count entry
        entry_row = tk.Frame(self.content, bg=BG)
        entry_row.pack(fill="x", pady=(0, 4))
        tk.Label(entry_row, text="1) Item Code:", bg=BG, fg=FG, font=(self.mono, 10)).pack(side="left")
        self.count_code_entry = self._entry(entry_row, self.count_code_var, width=18)
        self.count_code_entry.pack(side="left", padx=(3, 10))
        self._bind_enter(self.count_code_entry, lambda _e: self.save_count_entry())
        tk.Label(entry_row, text="Month:", bg=BG, fg=FG, font=(self.mono, 10)).pack(side="left")
        self._entry(entry_row, self.count_month_var, width=8).pack(side="left", padx=(3, 10))
        tk.Label(entry_row, text="2) Qty Counted:", bg=BG, fg=FG, font=(self.mono, 10)).pack(side="left")
        self.count_qty_entry = self._entry(entry_row, self.count_qty_var, width=10)
        self.count_qty_entry.pack(side="left", padx=(3, 10))
        self._bind_enter(self.count_qty_entry, lambda _e: self.save_count_entry())
        self._button(entry_row, "[Save Count]", self.save_count_entry, size=9,
                     state="disabled" if self.is_readonly() else "normal").pack(side="left")
        self.count_info_label = tk.Label(entry_row, text="", bg=BG, fg=WARN, font=(self.mono, 10))
        self.count_info_label.pack(side="left", padx=10)

        wrap = tk.Frame(self.content, bg=BG)
        wrap.pack(fill="both", expand=True)
        cols = ("code", "description", "qty", "reorder", "location", "dept", "category")
        self.inv_tree = self._make_tree(wrap, cols, [
            ("code", "Item Code", 120), ("description", "Description", 280),
            ("qty", "QOH", 65), ("reorder", "Re-Order", 75), ("location", "Location", 95),
            ("dept", "Dept", 50), ("category", "Category", 90),
        ], sort_handler=self._sort_inventory_by_heading)
        self.refresh_inventory()
        if self.is_readonly():
            bar = [("Enter Count", self.save_count_entry, {"state": "disabled"}),
                   ("Export Count", self._export_counts_clicked),
                   ("Refresh", self.refresh_inventory),
                   ("Back", self.show_inventory_menu), ("Main Menu", self.show_main_menu)]
        else:
            bar = [("Enter Count", self.save_count_entry, {"selected": True}),
                   ("Export Count", self._export_counts_clicked),
                   ("Refresh", self.refresh_inventory),
                   ("Back", self.show_inventory_menu), ("Main Menu", self.show_main_menu)]
        self._set_bar(bar)
        self.set_status("6.1.2 Enter single counts: scan/enter item code and counted qty (saved per item). "
                        "6.1.3 exports INYYYYMM.TXT.")
        self.refresh_store_label()

    def refresh_inventory(self):
        rows = self.db.list_items()
        inv_sort_map = {
            "code": (lambda r: _row_val(r, "code"), False),
            "description": (lambda r: _row_val(r, "description"), False),
            "qty": (lambda r: _row_val(r, "qty_on_hand"), True),
            "reorder": (lambda r: _row_val(r, "reorder_level"), True),
            "location": (lambda r: _row_val(r, "location"), False),
            "dept": (lambda r: _row_val(r, "department"), True),
            "category": (lambda r: _row_val(r, "category_code"), False),
        }
        state = self._sort_states["inventory"]
        rows = self._sort_rows(rows, inv_sort_map, state)
        if hasattr(self, "inv_tree") and self.inv_tree.winfo_exists():
            self._update_sort_headings(self.inv_tree, state.get("col"), state.get("desc", False))
            self.inv_tree.delete(*self.inv_tree.get_children())
            for r in rows[:MAX_TABLE_ROWS]:
                tags = []
                if (_row_val(r, "qty_on_hand", 0) or 0) <= 0:
                    tags.append("negative")
                self.inv_tree.insert("", "end", tags=tags, values=(
                    _row_val(r, "code"), _row_val(r, "description"),
                    _num(_row_val(r, "qty_on_hand")), _num(_row_val(r, "reorder_level")),
                    _row_val(r, "location"), _row_val(r, "department"), _row_val(r, "category_code")))
        return rows

    def save_count_entry(self):
        if not self._writable("entering counts"):
            return None
        code = self.count_code_var.get().strip()
        qty = self.count_qty_var.get().strip()
        if not code or not qty:
            self.set_status("6.1.2 Enter Item Code and Qty Counted first.")
            return None
        try:
            res = self.db.record_count(code, qty, month=self.count_month_var.get().strip() or None)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** COUNT FAILED: {exc} ***")
            return None
        self.count_info_label.configure(
            text=f"Counted {res['code']} — {res['description'][:26]} -> Qty {res['qty']:g} ({res['month']})")
        self.set_status(f"Count saved: {res['description']} ({res['code']}) qty={res['qty']:g} "
                        f"month={res['month']} (QOH set to counted quantity; snapshot stored).")
        self.count_code_var.set("")
        self.count_qty_var.set("")
        self.refresh_inventory()
        self.refresh_store_label()
        if hasattr(self, "count_code_entry"):
            try:
                self.count_code_entry.focus_set()
            except tk.TclError:
                pass
        return res

    # ------------------------------------------------------------------ 8.9 pricing files
    def show_pricing(self):
        self.screen = "pricing"
        self._clear()
        self._set_header("8.9", "Process Price / Sale Files")
        tk.Label(self.content,
                 text="8.9.8  Process CoPOS Sales Files      (SA######.TXT)\n"
                      "8.9.9  Process Price Change Files     (IPTMP###.TXT)\n\n"
                      "Both file types update matching items in the simulator database.",
                 bg=BG, fg=FG_DIM, font=(self.mono, 11), justify="left", anchor="w").pack(
            fill="x", pady=(0, 10))
        if self.is_readonly():
            self._note("APP DATABASE (READ-ONLY) — processing pricing/sale files is disabled.", fg=WARN)
        row = tk.Frame(self.content, bg=BG)
        row.pack(fill="x")
        state = "disabled" if self.is_readonly() else "normal"
        self._button(row, "8.9.9 Import Price File (IPTMP###.TXT)…",
                     lambda: self._import_clicked("pricing"), size=10, state=state).pack(side="left")
        self._button(row, "8.9.8 Import Sale File (SA######.TXT)…",
                     lambda: self._import_clicked("sale_file"), size=10, state=state).pack(side="left", padx=8)
        self.pricing_log = tk.Text(self.content, height=10, bg=BG, fg=FG,
                                   relief="flat", highlightthickness=0, font=(self.mono, 9),
                                   state="disabled", wrap="word", padx=6, pady=4)
        self.pricing_log.pack(fill="both", expand=True, pady=(10, 0))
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
        if self.is_readonly():
            self._note("APP DATABASE (READ-ONLY) — viewing app prices; pricing cannot be saved.", fg=WARN)
        self.price_code_var = tk.StringVar(value=code or (self._price_code or ""))
        self.price_cost_var = tk.StringVar()
        self.price_margin_var = tk.StringVar()
        self.price_srp_var = tk.StringVar()
        self.price_sale_var = tk.StringVar()
        self.price_sale_starts_var = tk.StringVar()
        self.price_sale_ends_var = tk.StringVar()
        self.price_desc_var = tk.StringVar(value="(load an item code)")

        top = tk.Frame(self.content, bg=BG)
        top.pack(fill="x", pady=(0, 4))
        tk.Label(top, text="Item Code:", bg=BG, fg=FG, font=(self.mono, 11)).pack(side="left")
        ent = self._entry(top, self.price_code_var, width=20)
        ent.pack(side="left", padx=4)
        self._bind_enter(ent, lambda _e: self.load_price_item())
        self._button(top, "[Load]", self.load_price_item, size=9).pack(side="left", padx=4)
        tk.Label(top, textvariable=self.price_desc_var, bg=BG, fg=WARN, font=(self.mono, 11)).pack(
            side="left", padx=10)

        form = tk.Frame(self.content, bg=BG)
        form.pack(fill="x", pady=(4, 6))
        fields = [
            ("Unit Cost", self.price_cost_var, 12),
            ("Margin %", self.price_margin_var, 8),
            ("Unit SRP / Price", self.price_srp_var, 10),
            ("Sale Price", self.price_sale_var, 10),
            ("Sale Starts (MM/DD/YYYY)", self.price_sale_starts_var, 12),
            ("Sale Ends (MM/DD/YYYY)", self.price_sale_ends_var, 12),
        ]
        for i, (label, var, width) in enumerate(fields):
            tk.Label(form, text=f"{label:<24}:", bg=BG, fg=FG, font=(self.mono, 10)).grid(
                row=i, column=0, sticky="w", pady=2)
            self._entry(form, var, width=width, font=(self.mono, 10)).grid(
                row=i, column=1, sticky="w", padx=(4, 0), pady=2)
        calc = tk.Frame(self.content, bg=BG)
        calc.pack(fill="x", pady=(0, 6))
        self._button(calc, "[Calc SRP from Cost+Margin]", self.calc_srp_from_margin, size=9).pack(side="left")
        self._button(calc, "[Calc Margin from Cost+SRP]", self.calc_margin_from_price, size=9).pack(
            side="left", padx=6)
        self.price_note = tk.Label(self.content,
                                   text="CoPOS calculates price by margin: SRP = cost / (1 - margin). "
                                        "Enter cost & margin and Calc SRP, or cost & SRP and Calc Margin. "
                                        "Sale price/date window feeds 8.2 and the register sale price window.",
                                   bg=BG, fg=FG_DIM, font=(self.mono, 9), justify="left", anchor="w",
                                   wraplength=1100)
        self.price_note.pack(fill="x", pady=(2, 4))
        state = "disabled" if self.is_readonly() else "normal"
        self._set_bar([("Save Pricing", self.save_price_form, {"state": state, "selected": not self.is_readonly()}),
                       ("Load Item", self.load_price_item),
                       ("Back", self.show_pricing_menu), ("Main Menu", self.show_main_menu)])
        if code:
            self.load_price_item(code)
        self.set_status("8.1/8.2 Enter Item Pricing. Load an item, edit cost/margin/SRP or sale price, then Save.")
        self.refresh_store_label()

    def load_price_item(self, code: str | None = None):
        code = (code or self.price_code_var.get()).strip()
        if not code:
            self.set_status("8.1 Enter an item code first.")
            return None
        item = self.db.find_item(code, include_inactive=True)
        if item is None:
            self.set_status(f"*** Item not found: {code} ***")
            return None
        self._price_code = _row_val(item, "code")
        self.price_code_var.set(self._price_code)
        self.price_desc_var.set(f"{_row_val(item, 'description')}  ({self._price_code})")
        self.price_cost_var.set(_money(_row_val(item, "unit_cost")))
        self.price_margin_var.set(_num(_row_val(item, "margin")))
        self.price_srp_var.set(_money(_row_val(item, "unit_srp")))
        self.price_sale_var.set(_money(_row_val(item, "sale_price")))
        from copos_sim_db import us_date
        self.price_sale_starts_var.set(us_date(_row_val(item, "sale_starts") or ""))
        self.price_sale_ends_var.set(us_date(_row_val(item, "sale_ends") or ""))
        self.set_status(f"Loaded pricing for {self._price_code}: {_row_val(item, 'description')}")
        return item

    def calc_srp_from_margin(self):
        cost = parse_number(self.price_cost_var.get())
        margin = parse_number(self.price_margin_var.get())
        try:
            srp = CoPOSSim.price_from_margin(cost, margin)
        except ValueError as exc:
            self.set_status(f"*** {exc} ***")
            return None
        if srp is None:
            self.set_status("*** Enter Unit Cost and Margin % to calculate SRP. ***")
            return None
        self.price_srp_var.set(f"{srp:.2f}")
        self.set_status(f"Calculated SRP ${srp:.2f} from cost ${cost:.2f} at {margin:g}% margin.")
        return srp

    def calc_margin_from_price(self):
        cost = parse_number(self.price_cost_var.get())
        srp = parse_number(self.price_srp_var.get())
        if cost is None or srp in (None, 0):
            self.set_status("*** Enter Unit Cost and Unit SRP to calculate margin. ***")
            return None
        margin = CoPOSSim.margin_from_price(cost, srp)
        self.price_margin_var.set(f"{margin:g}")
        self.set_status(f"Calculated margin {margin:g}% from cost ${cost:.2f} and SRP ${srp:.2f}.")
        return margin

    def save_price_form(self):
        if not self._writable("saving pricing"):
            return None
        code = (self._price_code or self.price_code_var.get()).strip()
        if not code:
            self.set_status("8.1 Load an item before saving pricing.")
            return None
        updates = {
            "unit_cost": self.price_cost_var.get().strip(),
            "margin": self.price_margin_var.get().strip(),
            "unit_srp": self.price_srp_var.get().strip(),
            "sale_price": self.price_sale_var.get().strip(),
            "sale_starts": self.price_sale_starts_var.get().strip(),
            "sale_ends": self.price_sale_ends_var.get().strip(),
        }
        try:
            item = self.db.update_item_fields(code, updates)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"*** PRICING SAVE FAILED: {exc} ***")
            return None
        self.set_status(f"Pricing saved for {code}: cost={_money(_row_val(item, 'unit_cost')) or '-'} "
                        f"margin={_num(_row_val(item, 'margin')) or '-'} "
                        f"SRP={_money(_row_val(item, 'unit_srp')) or '-'} "
                        f"sale={_money(_row_val(item, 'sale_price')) or '-'}")
        return item

    # ------------------------------------------------------------------ 6.9 replace text
    def show_replace_text(self):
        self.screen = "replace_text"
        self._clear()
        self._set_header("6.9", "Replace Text in Items")
        self._note("6.9 Replace text in item descriptions, pack size or receipt description. "
                   "Search is case-insensitive; replacement text keeps your case. "
                   "(Real CoPOS menu path: 6.22.)")
        if self.is_readonly():
            self._note("APP DATABASE (READ-ONLY) — replace text is disabled.", fg=WARN)
        self.replace_search_var = tk.StringVar()
        self.replace_with_var = tk.StringVar()
        self.replace_field_vars = {f: tk.BooleanVar(value=True)
                                   for f in ("description", "pack_size", "receipt_desc")}
        form = tk.Frame(self.content, bg=BG)
        form.pack(fill="x", pady=(4, 6))
        for i, (label, var, width) in enumerate((("Search For", self.replace_search_var, 28),
                                                 ("Replace With", self.replace_with_var, 28))):
            tk.Label(form, text=f"{label:<14}:", bg=BG, fg=FG, font=(self.mono, 11)).grid(
                row=i, column=0, sticky="w", pady=3)
            self._entry(form, var, width=width).grid(row=i, column=1, sticky="w", padx=(4, 0), pady=3)
        checks = tk.Frame(form, bg=BG)
        checks.grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))
        for key, label in (("description", "Description"), ("pack_size", "Pack Size"),
                           ("receipt_desc", "Receipt Description")):
            tk.Checkbutton(checks, text=label, variable=self.replace_field_vars[key], bg=BG, fg=FG,
                           activebackground=BG, activeforeground=FG, selectcolor=INPUT_BG,
                           highlightthickness=0, font=(self.mono, 10)).pack(side="left", padx=(0, 12))
        state = "disabled" if self.is_readonly() else "normal"
        self._set_bar([("Replace", self.replace_text_form, {"state": state}),
                       ("Back", self.show_inventory_menu), ("Main Menu", self.show_main_menu)])
        self.set_status("6.9 Replace Text in Items.")
        self.refresh_store_label()

    def replace_text_form(self):
        if not self._writable("replacing item text"):
            return None
        search = self.replace_search_var.get().strip()
        fields = tuple(k for k, v in self.replace_field_vars.items() if v.get())
        try:
            res = self.db.replace_item_text(search, self.replace_with_var.get(), fields=fields)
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
        tk.Label(self.content,
                 text="Import CoPOS generic exports / templates or a CoPOS 4.1 Item Database .xlsx spreadsheet. "
                      "Your file is auto-detected; template imports update non-blank cells, while an XLSX export is "
                      "a full snapshot (blank cells applied, Excel dates converted, dirty tax/flag codes preserved). "
                      "Large files import inside one transaction.",
                 bg=BG, fg=FG_DIM, font=(self.mono, 10), justify="left", anchor="w", wraplength=1080).pack(
            fill="x", pady=(0, 8))
        if self.is_readonly():
            self._note("APP DATABASE (READ-ONLY) — importing is disabled. Switch to CoPOS database mode.", fg=WARN)
        row = tk.Frame(self.content, bg=BG)
        row.pack(fill="x")
        row.columnconfigure(0, weight=1)
        row.columnconfigure(1, weight=1)
        choices = [
            ("Item DB Export (XLSX)…", "xlsx"),
            ("Categories (ITMCAT.TXT)…", "categories"),
            ("Items (ITEMS###.TXT)…", "items"),
            ("Counts (INYYYYMM.TXT)…", "counts"),
            ("In-Store Locations file…", "location"),
            ("Auto-detect any file…", None),
        ]
        state = "disabled" if self.is_readonly() else "normal"
        for i, (text, kind) in enumerate(choices):
            self._button(row, text, lambda k=kind: self._import_clicked(k), size=9,
                         state=state, anchor="w").grid(
                row=i // 2, column=i % 2, sticky="we", padx=(0, 6), pady=2)
        self.import_log = tk.Text(self.content, height=12, bg=BG, fg=FG, relief="flat",
                                  highlightthickness=0, font=(self.mono, 9), state="disabled",
                                  wrap="word", padx=6, pady=4)
        self.import_log.pack(fill="both", expand=True, pady=(10, 0))
        self._set_bar([("Import File", lambda: self._import_clicked(None), {"state": state}),
                       ("Back", self.show_other_menu), ("Main Menu", self.show_main_menu)])
        self.set_status("10.6.1 File Import ready.")
        self.refresh_store_label()

    def _log_to(self, widget, text: str):
        if widget is None or not widget.winfo_exists():
            return
        widget.configure(state="normal")
        widget.insert("end", text.rstrip() + "\n")
        widget.see("end")
        widget.configure(state="disabled")

    def _import_clicked(self, kind: str | None):
        if not self._writable("importing files"):
            return None
        initial = {"categories": "ITMCAT.TXT", "items": "ITEMS001.TXT",
                   "counts": f"IN{_dt.date.today().strftime('%Y%m')}.TXT",
                   "pricing": "IPTMP001.TXT", "sale_file": "SA000001.TXT",
                   "xlsx": ""}.get(kind or "", "")
        path = filedialog.askopenfilename(
            title="Choose a CoPOS file to import",
            filetypes=[("CoPOS exports (XLSX, TXT, TSV)", "*.XLSX *.xlsx *.xlsm *.TXT *.txt *.tsv"),
                       ("Excel workbook", "*.XLSX *.xlsx *.xlsm"),
                       ("CoPOS text files", "*.TXT *.txt *.tsv"),
                       ("All files", "*")],
            initialfile=initial or None)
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
                w = getattr(self, wname, None)
                if w is not None and w.winfo_exists():
                    self._log_to(w, msg)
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
            w = getattr(self, wname, None)
            if w is not None and w.winfo_exists():
                self._log_to(w, text)
        self.refresh_store_label()
        return res

    # ------------------------------------------------------------------ 10.6.2 export
    def show_export(self):
        self.screen = "export"
        self._clear()
        self._set_header("10.6.2", "File Export")
        src_txt = ("SOURCE: APP DATABASE (READ-ONLY) — exports reflect the app catalog view. "
                   "Transaction Log (TLOG) needs sales, so it is unavailable in this mode."
                   if self.is_readonly() else
                   "Write CoPOS-compatible files (generic exports are importable by CoPOS).")
        tk.Label(self.content, text=src_txt, bg=BG, fg=WARN if self.is_readonly() else FG_DIM,
                 font=(self.mono, 10), anchor="w", justify="left", wraplength=1080).pack(fill="x", pady=(0, 8))
        grid = tk.Frame(self.content, bg=BG)
        grid.pack(fill="x")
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
            self._button(grid, text, lambda k=kind: self._export_clicked(k), anchor="w", size=9).grid(
                row=i // 2, column=i % 2, sticky="we", padx=4, pady=4)
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)
        self.export_log = tk.Text(self.content, height=12, bg=BG, fg=FG, relief="flat",
                                  highlightthickness=0, font=(self.mono, 9), state="disabled",
                                  wrap="word", padx=6, pady=4)
        self.export_log.pack(fill="both", expand=True, pady=(10, 0))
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
            w = getattr(self, "export_log", None)
            if w is not None and w.winfo_exists():
                self._log_to(w, msg)
            return {"kind": kind, "error": str(exc)}
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        self._last_export_path = path
        msg = f"=== EXPORTED {kind}: {path} ({len(text)} chars)"
        self.set_status(msg)
        w = getattr(self, "export_log", None)
        if w is not None and w.winfo_exists():
            self._log_to(w, msg)
        return {"kind": kind, "path": os.path.abspath(path), "chars": len(text)}

    def _export_clicked(self, kind: str):
        initial = self.default_export_name(kind)
        path = filedialog.asksaveasfilename(title="Save CoPOS export", initialfile=initial,
                                            defaultextension=".TXT",
                                            filetypes=[("CoPOS text files", "*.TXT *.txt"),
                                                       ("All files", "*")])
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

    # ------------------------------------------------------------------ 3 reports
    def show_reports(self, report: str = "recap", date_from: str | None = None,
                     date_to: str | None = None):
        self.screen = "reports"
        self._report_kind = report
        self._clear()
        titles = {"recap": "Sales Recap", "dept": "Sales by Department",
                  "movement": "Monthly Sales (Movement)", "returns": "Returned Items",
                  "top": "Best Selling Items", "valuation": "Inventory Valuation / Status",
                  "missing-cost": "Items Missing Cost", "on-sale": "Items On Sale",
                  "daily": "Daily Sales Movement By Item (3.21)",
                  "reconcile": "App <-> CoPOS Catalog Audit (clean-room)"}
        self._set_header("3", "Reports / Labels / Graphs")
        if self.is_readonly():
            self._note("APP DATABASE (READ-ONLY) — catalog reports (valuation/missing cost) work; "
                       "sales reports show a no-sales note. Switch to CoPOS database for sales history.", fg=WARN)
        barrow = tk.Frame(self.content, bg=BG)
        barrow.pack(fill="x", pady=(0, 3))
        kinds = [("recap", "3.1 Recap"), ("dept", "3.2 by Dept"), ("movement", "3.4 Movement"),
                 ("returns", "3.7 Returns"), ("top", "3.12 Top Items"), ("daily", "3.21 Daily Movement"),
                 ("valuation", "6.5 Valuation"), ("missing-cost", "8.10.7 Missing Cost"),
                 ("on-sale", "8.10.2 On Sale"), ("reconcile", "10.10 App Audit")]
        for k, label in kinds:
            self._button(barrow, f"[{label}]", lambda kk=k: self.show_reports(kk),
                         selected=(k == report), size=9).pack(side="left", padx=2)
        daterow = tk.Frame(self.content, bg=BG)
        daterow.pack(fill="x", pady=(2, 4))
        self.report_from_var = tk.StringVar(value=date_from or "")
        self.report_to_var = tk.StringVar(value=date_to or "")
        tk.Label(daterow, text="From:", bg=BG, fg=FG, font=(self.mono, 10)).pack(side="left")
        self._entry(daterow, self.report_from_var, width=11, font=(self.mono, 10)).pack(side="left", padx=4)
        tk.Label(daterow, text="Thru:", bg=BG, fg=FG, font=(self.mono, 10)).pack(side="left")
        self._entry(daterow, self.report_to_var, width=11, font=(self.mono, 10)).pack(side="left", padx=4)
        self._button(daterow, "[Generate]", lambda: self.generate_report(self._report_kind), size=9).pack(
            side="left", padx=6)
        tk.Label(daterow, text=f"Report: {titles.get(report, report)} (blank dates = latest sale date)",
                 bg=BG, fg=FG_DIM, font=(self.mono, 10)).pack(side="left", padx=10)
        self.report_text = tk.Text(self.content, bg=BG, fg=FG, relief="flat", highlightthickness=0,
                                   font=(self.mono, 10), wrap="none", padx=4, pady=4)
        self.report_text.pack(fill="both", expand=True)
        self._set_bar([("Generate", lambda: self.generate_report(self._report_kind), {"selected": True}),
                       ("Back", self.show_main_menu), ("Main Menu", self.show_main_menu)])
        self._report_kind = report
        self.generate_report(report, date_from or None, date_to or None)
        self.set_status(f"Reports ready — {titles.get(report, report)}. Use the buttons to switch reports; "
                        "dates optional (YYYY-MM-DD or MM/DD/YYYY).")
        self.refresh_store_label()

    def generate_report(self, kind: str, date_from: str | None = None, date_to: str | None = None) -> str:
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
        if hasattr(self, "report_text") and self.report_text.winfo_exists():
            self.report_text.configure(state="normal")
            self.report_text.delete("1.0", "end")
            self.report_text.insert("1.0", text)
            self.report_text.configure(state="disabled")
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
        if self.is_readonly():
            self._note("APP DATABASE (READ-ONLY) — constants cannot be changed in this mode.", fg=WARN)
        self._note("Store name, sales tax rate %, and member discount rate %. Additional CoPOS constants "
                   "(store address, security, membership, receipt options, system constants) are not modeled.")
        form = tk.Frame(self.content, bg=BG)
        form.pack(fill="x", pady=(4, 8))
        self.const_vars = {
            "store_name": tk.StringVar(value=self.db.get_meta("store_name", "CoPOS Sim Store")),
            "tax_rate": tk.StringVar(value=self.db.get_meta("tax_rate", "7.0")),
            "member_discount_rate": tk.StringVar(value=self.db.get_meta("member_discount_rate", "10.0")),
        }
        for i, (label, key) in enumerate((("Store Name", "store_name"),
                                          ("Sales Tax Rate %", "tax_rate"),
                                          ("Member Discount Rate %", "member_discount_rate"))):
            tk.Label(form, text=f"{label:<24}:", bg=BG, fg=FG, font=(self.mono, 11)).grid(
                row=i, column=0, sticky="w", pady=3)
            self._entry(form, self.const_vars[key], width=34).grid(row=i, column=1, sticky="w", padx=6, pady=3)
        state = "disabled" if self.is_readonly() else "normal"
        self._set_bar([("Save Constants", self.save_constants_form, {"state": state,
                                                                    "selected": not self.is_readonly()}),
                       ("Back", self.show_system_menu), ("Main Menu", self.show_main_menu)])
        self.set_status("9.1.1 Edit Constants.")
        self.refresh_store_label()

    def save_constants_form(self):
        if not self._writable("saving constants"):
            return None
        name = self.const_vars["store_name"].get().strip() or "CoPOS Sim Store"
        try:
            tax = float(self.const_vars["tax_rate"].get().strip() or 0)
            disc = float(self.const_vars["member_discount_rate"].get().strip() or 0)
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
        path = filedialog.asksaveasfilename(title="Backup CoPOS simulator database",
                                            defaultextension=".db",
                                            initialfile=os.path.basename(self.default_export_name("items")).replace(".TXT", "") + "-backup.db",
                                            filetypes=[("SQLite database", "*.db"), ("All files", "*")])
        if not path:
            return None
        return self.backup_database(path)

    def show_disk_usage(self):
        size = os.path.getsize(self.db_path) if os.path.isfile(self.db_path) else 0
        self.show_scope("9.8.3) Database — Disk Usage",
                        f"Simulator database: {self.db_path}\n"
                        f"Size: {size:,} bytes ({size / 1024:.1f} KiB)\n"
                        f"Items: {self.sim_db.item_count()}  Categories: {self.sim_db.category_count()}\n"
                        f"Sales transactions: {self.sim_db.sales_summary()['sales_count']}\n"
                        f"App databases path: {self.app_db_dir}", back=self.show_system_menu)

    def show_item_count_info(self):
        self.show_scope("9.10.6) Hidden Options — Item Count",
                        f"Item count: {self.sim_db.item_count()} items\n"
                        f"Category count: {self.sim_db.category_count()} categories\n"
                        f"Active items: {len([r for r in self.sim_db.list_items() if (r['active'] or 'Y') != 'N'])}",
                        back=self.show_system_menu)

    # ------------------------------------------------------------------ 10.8.1 calculator
    def show_calculator(self):
        self.screen = "calculator"
        self._clear()
        self._set_header("10.8.1", "Margin / Markup Calculator")
        form = tk.Frame(self.content, bg=BG)
        form.pack(fill="x", pady=(4, 8))
        self.calc_cost_var = tk.StringVar()
        self.calc_price_var = tk.StringVar()
        self.calc_result_var = tk.StringVar(value="Enter cost and price, then Calculate.")
        for i, (label, var) in enumerate((("Unit Cost", self.calc_cost_var),
                                          ("Selling Price (SRP)", self.calc_price_var))):
            tk.Label(form, text=f"{label:<20}:", bg=BG, fg=FG, font=(self.mono, 11)).grid(
                row=i, column=0, sticky="w", pady=3)
            self._entry(form, var, width=14).grid(row=i, column=1, sticky="w", padx=6, pady=3)
            ent = form.grid_slaves(row=i, column=1)[0]
            self._bind_enter(ent, lambda _e: self.calculate_margin())
        tk.Label(self.content, textvariable=self.calc_result_var, bg=BG, fg=WARN,
                 font=(self.mono, 12, "bold"), anchor="w", justify="left").pack(fill="x", pady=6)
        self._note("CoPOS prices by MARGIN: SRP = cost / (1 - margin). Markup = (price - cost) / cost. "
                   "Example: $1.00 cost at 40% margin -> $1.00 / 0.60 = $1.67; 40% markup -> $1.40.")
        self._set_bar([("Calculate", self.calculate_margin, {"selected": True}),
                       ("Back", self.show_other_menu), ("Main Menu", self.show_main_menu)])
        self.set_status("10.8.1 Margin / Markup Calculator.")
        self.refresh_store_label()

    def calculate_margin(self):
        cost = parse_number(self.calc_cost_var.get())
        price = parse_number(self.calc_price_var.get())
        if cost is None or price is None or cost <= 0 or price <= 0:
            self.calc_result_var.set("Enter a valid positive cost and selling price.")
            return None
        margin = (price - cost) / price * 100.0
        markup = (price - cost) / cost * 100.0
        text = f"Margin: {margin:.2f}%     Markup: {markup:.2f}%     Gross profit: ${price - cost:.2f}"
        self.calc_result_var.set(text)
        self.set_status(f"10.8.1 {text}")
        return {"margin": round(margin, 2), "markup": round(markup, 2), "profit": round(price - cost, 2)}

    # ------------------------------------------------------------------ 10.9 departments
    def show_departments(self):
        rows = self.sim_db.conn.execute(
            "SELECT department, COUNT(*) AS n FROM items GROUP BY department ORDER BY department").fetchall()
        lines = ["Department list (this simulator's items):", ""]
        for r in rows:
            lines.append(f"  {r['department'] or '(blank)':<4}  {r['n']} item(s)")
        lines += ["", "CoPOS supports 17 departments; this clean-room clone defaults items to department 1 "
                      "because barcode-inventory databases have no department column."]
        self.show_scope("10.9) Department List", "\n".join(lines), back=self.show_other_menu)

    # ------------------------------------------------------------------ 11 help
    def show_help(self):
        self.screen = "help"
        self._scope_back = None
        self._clear()
        self._set_header("11", "Help and Resources")
        text = (
            "CoPOS clean-room simulator — blue-screen clone of the CoPOS terminal\n"
            "========================================================================\n"
            "Not affiliated with CoPOS. Implemented from CoPOS's public templates, manual and\n"
            "knowledge-base screenshots; no CoPOS code or binaries are included.\n\n"
            "TWO DATA SOURCES (SOURCE bar at the top):\n"
            "  CoPOS database : simulator SQLite DB (read/write) — import store CoPOS exports\n"
            "                   here (10.6.1), ring sales (1.1), edit items/prices/counts.\n"
            "  App database   : READ-ONLY CoPOS-style view of your barcode-inventory databases\n"
            "                   (../barcode-inventory/databases, --app-db or $BARCODE_DB_DIR).\n"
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
        widget = tk.Text(self.content, bg=BG, fg=FG, relief="flat", highlightthickness=0,
                         font=(self.mono, 10), wrap="word", padx=4, pady=2)
        widget.insert("1.0", text)
        widget.configure(state="disabled")
        widget.pack(fill="both", expand=True)
        self._set_bar([("Back", self.show_main_menu), ("Main Menu", self.show_main_menu)])
        commands = ["", "GLOBAL KEY COMMANDS (same on local Qt/Tk + web simulator):"]
        commands += [f"  {k:<28} {v}" for k, v in copos_ref.GLOBAL_COMMANDS]
        widget.configure(state="normal")
        widget.insert("end", "\n" + "\n".join(commands))
        widget.configure(state="disabled")
        self.set_status("11 Help and Resources — F10 shows help; .v version; .O export filenames; 13 Controller.")
        self.refresh_store_label()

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


def _requested_legacy_tk(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ.get("GROCERY_UI", "").strip().lower()
    legacy = env in ("tk", "tkinter") or "--legacy-tk" in argv
    if "--legacy-tk" in argv:
        argv = [arg for arg in argv if arg != "--legacy-tk"]
    return legacy, argv


def main_tk(argv=None):
    p = argparse.ArgumentParser(description="CoPOS Clone desktop simulator (clean-room test double)")
    p.add_argument("--db", help="simulator SQLite database file (default ./copos-sim.db)")
    p.add_argument("--demo", action="store_true", help="(re)seed dirty demo data on start")
    p.add_argument("--today", help="override demo date YYYY-MM-DD")
    p.add_argument("--app-db", help="barcode-inventory databases folder for App database mode")
    p.add_argument("--source", choices=["copos", "app"], default="copos",
                   help="start in CoPOS database mode (default) or App database (read-only) mode")
    args = p.parse_args(argv)
    app = SimApp(db_path=args.db, demo=args.demo, today=args.today,
                 app_db_dir=args.app_db, source=args.source)
    app.mainloop()
    return 0


def main(argv=None):
    """Launch the PySide6 UI by default; Tk stays via --legacy-tk/GROCERY_UI=tk."""
    legacy, argv = _requested_legacy_tk(argv)
    if not legacy:
        try:
            from copos_sim_qt.app import main as qt_main
        except ImportError as exc:
            print(f"PySide6 UI unavailable ({exc}); falling back to the legacy Tk UI.",
                  file=sys.stderr)
        else:
            return int(qt_main(argv) or 0)
    return main_tk(argv)


if __name__ == "__main__":
    raise SystemExit(main())
