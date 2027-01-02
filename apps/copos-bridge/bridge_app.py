#!/usr/bin/env python3
"""CoPOS Bridge desktop app - data-table conversion GUI.

Three tabs:
  * Export -> CoPOS: preview products/categories converted from the local
    barcode-inventory SQLite databases, edit the category mapping, and write
    ITMCAT.TXT / ITEMS###.TXT / IPTMP###.TXT files.
  * Import <- CoPOS: add CoPOS files (items, categories, pricing, sale file,
    movement, counts, TLOG), preview matched/new/conflicts, and apply the merge
    to local databases (backed up first).
  * Amend CoPOS DB: permanently update a local CoPOS SQLite database's items
    from a CoPOS export file (items/XLSX, IPTMP pricing, movement, sale file)
    with a preview, explicit confirmation, and automatic BackupLedger snapshot.

CLI counterpart: copos_bridge_cli.py
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date, timedelta
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backups as bk
import copos_amend as amend
import copos_formats as fmt
import daily_movement as dm
import daily_close as dc
import sell_by as sbr
import count_reconcile as cr
import price_sync as ps
import mapping_registry as mr
import dq_inbox as dq
import ops_ledger as ol
import scenario_lab as sl
import replenishment as rp
import analytics as an
import translator as tr
from store import BridgeStore

BG = "#F6F7F8"
PANEL = "#FFFFFF"
INK = "#111827"
MUTED = "#5B6775"
ACCENT = "#0F766E"
BORDER = "#DCE2E8"
WARN = "#B45309"


def _pick_family(root, candidates):
    available = set(tkfont.families(root))
    for c in candidates:
        if c in available:
            return c
    return "TkDefaultFont"


class BridgeApp(tk.Tk):
    def __init__(self, barcode_dir=None, mapping_path=None, store_path=None,
                 catalog_cache=False, copos_db=None):
        super().__init__()
        self.title("CoPOS Bridge — Data Table Converter")
        self.geometry("1200x780")
        self.minsize(980, 640)
        self.configure(bg=BG)
        self.ui_font = _pick_family(self, ["Adwaita Sans", "Inter", "Segoe UI", "Noto Sans", "DejaVu Sans", "Arial"])
        self.mono_font = _pick_family(self, ["Ubuntu Sans Mono", "JetBrains Mono", "DejaVu Sans Mono", "Courier New"])
        self.barcode_dir = barcode_dir or tr.default_barcode_dir()
        self.mapping_path = mapping_path or tr.default_mapping_path()
        self.store_path = store_path or tr.default_store_path()
        self.copos_db = copos_db or dc.default_copos_db_path()
        self.mapping = tr.MappingConfig(self.mapping_path)
        self.daily_close_preview = None
        self.sell_by_result = None
        self.catalog = None
        self.built = None
        self.plan = None
        self.import_files: list[str] = []
        self.amend_plan: dict | None = None
        self._amend_sig = None
        self.db_scope_vars: dict[str, tk.BooleanVar] = {}
        self._scope_updating = False
        self.last_export_manifest: dict | None = None
        self.counts_comparison: dict | None = None
        self.daily_preview: dict | None = None
        self._export_built = None
        self._setup_style()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(50, self._initial_load)

    # ------------------------------------------------------------------ style
    def _setup_style(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", background=BG, foreground=INK, font=(self.ui_font, 11))
        style.configure("Panel.TLabel", background=PANEL, foreground=INK, font=(self.ui_font, 11))
        style.configure("Muted.TLabel", background=BG, foreground=MUTED, font=(self.ui_font, 10))
        style.configure("Heading.TLabel", background=BG, foreground=INK, font=(self.ui_font, 15, "bold"))
        style.configure("Sub.TLabel", background=BG, foreground=MUTED, font=(self.ui_font, 10))
        style.configure("TButton", font=(self.ui_font, 11), padding=(10, 5), background="#ffffff",
                        bordercolor=BORDER, focusthickness=0)
        style.map("TButton", background=[("active", "#EEF0F2")])
        style.configure("Accent.TButton", font=(self.ui_font, 11), padding=(12, 6),
                        background=ACCENT, foreground="#ffffff", bordercolor=ACCENT)
        style.map("Accent.TButton", background=[("active", "#0D5F59"), ("disabled", "#8FB8B3")])
        style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 8, 0, 0))
        style.configure("TNotebook.Tab", font=(self.ui_font, 11), padding=(16, 8), background="#EEF0F2",
                        foreground=INK)
        style.map("TNotebook.Tab", background=[("selected", PANEL)], foreground=[("selected", INK)])
        style.configure("Treeview", font=(self.ui_font, 10), rowheight=25, background=PANEL,
                        fieldbackground=PANEL, bordercolor=BORDER)
        style.configure("Treeview.Heading", font=(self.ui_font, 10, "bold"), background="#EEF0F2",
                        foreground=INK, relief="flat")
        style.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", "#FFFFFF")])
        style.configure("TCheckbutton", background=PANEL, font=(self.ui_font, 10))
        style.configure("TCombobox", font=(self.ui_font, 10))

    # ------------------------------------------------------------------ layout
    def _build_ui(self):
        header = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        header.pack(fill="x")
        tk.Label(header, text="CoPOS Bridge", bg=PANEL, fg=INK,
                 font=(self.ui_font, 20, "bold")).pack(side="left", padx=18, pady=(12, 2))
        tk.Label(header, text="Barcode-inventory ⇄ CoPOS data conversion", bg=PANEL, fg=MUTED,
                 font=(self.ui_font, 11)).pack(side="left", padx=10, pady=(18, 4), anchor="s")
        self.header_status = tk.Label(header, text="", bg=PANEL, fg=MUTED, font=(self.ui_font, 10))
        self.header_status.pack(side="right", padx=14)
        self.backups_btn = ttk.Button(header, text="Backups…", command=self.show_backups_dialog)
        self.backups_btn.pack(side="right", padx=(0, 4))

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=14, pady=(10, 0))
        self.notebook = ttk.Notebook(body)
        self.notebook.pack(fill="both", expand=True)
        self.export_tab = ttk.Frame(self.notebook)
        self.import_tab = ttk.Frame(self.notebook)
        self.daily_close_tab = ttk.Frame(self.notebook)
        self.sell_by_tab = ttk.Frame(self.notebook)
        self.count_tab = ttk.Frame(self.notebook)
        self.price_tab = ttk.Frame(self.notebook)
        self.work_inbox_tab = ttk.Frame(self.notebook)
        self.ops_ledger_tab = ttk.Frame(self.notebook)
        self.scenario_lab_tab = ttk.Frame(self.notebook)
        self.replenish_tab = ttk.Frame(self.notebook)
        self.analytics_tab = ttk.Frame(self.notebook)
        self.registry_tab = ttk.Frame(self.notebook)
        self.amend_tab = ttk.Frame(self.notebook)
        self.notebook.add(self.export_tab, text="  Export → CoPOS  ")
        self.notebook.add(self.import_tab, text="  Import ← CoPOS  ")
        self.notebook.add(self.daily_close_tab, text="  Daily Close  ")
        self.notebook.add(self.sell_by_tab, text="  Sell-By Risk  ")
        self.notebook.add(self.count_tab, text="  Counts  ")
        self.notebook.add(self.price_tab, text="  Price Sync  ")
        self.notebook.add(self.work_inbox_tab, text="  Work Inbox  ")
        self.notebook.add(self.ops_ledger_tab, text="  Ops Ledger  ")
        self.notebook.add(self.scenario_lab_tab, text="  Scenario Lab  ")
        self.notebook.add(self.replenish_tab, text="  Replenish  ")
        self.notebook.add(self.analytics_tab, text="  Analytics  ")
        self.notebook.add(self.registry_tab, text="  Registry  ")
        self.notebook.add(self.amend_tab, text="  Amend CoPOS DB  ")
        self._build_export_tab()
        self._build_import_tab()
        self._build_daily_close_tab()
        self._build_sell_by_tab()
        self._build_count_reconcile_tab()
        self._build_price_sync_tab()
        self._build_work_inbox_tab()
        self._build_ops_ledger_tab()
        self._build_scenario_lab_tab()
        self._build_replenish_tab()
        self._build_analytics_tab()
        self._build_registry_tab()
        self._build_amend_tab()

        log_frame = tk.Frame(self, bg=BG)
        log_frame.pack(fill="x", padx=14, pady=(6, 12))
        tk.Label(log_frame, text="Activity log", bg=BG, fg=MUTED, font=(self.ui_font, 9)).pack(anchor="w")
        text_wrap = tk.Frame(log_frame, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        text_wrap.pack(fill="both", expand=True)
        self.log_text = tk.Text(text_wrap, height=6, bg=PANEL, fg=INK, relief="flat",
                                font=(self.mono_font, 9), wrap="word", state="disabled",
                                padx=8, pady=6)
        log_scroll = ttk.Scrollbar(text_wrap, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        log_scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

    def show_backups_dialog(self, base_dir=None):
        existing = getattr(self, "backups_dialog", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.destroy()
            except tk.TclError:
                pass
        base = (base_dir if base_dir is not None else
                (self.barcode_var.get().strip() if hasattr(self, "barcode_var") else self.barcode_dir))
        dialog = BackupsDialog(self, base or self.barcode_dir)
        self.backups_dialog = dialog
        return dialog

    def _build_export_tab(self):
        root = self.export_tab
        top = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        top.pack(fill="x", pady=(8, 6))
        tk.Label(top, text="Database / source", bg=PANEL, fg=MUTED,
                 font=(self.ui_font, 10)).grid(row=0, column=0, sticky="w", padx=10, pady=(8, 2))
        self.barcode_var = tk.StringVar(value=self.barcode_dir)
        ttk.Entry(top, textvariable=self.barcode_var, width=44, font=(self.ui_font, 10)).grid(
            row=1, column=0, sticky="we", padx=10, pady=(0, 6))
        ttk.Button(top, text="DB file…", command=self._browse_database_file).grid(
            row=1, column=1, padx=2, pady=(0, 6))
        ttk.Button(top, text="Folder…", command=self._browse_barcode_dir).grid(
            row=1, column=2, padx=2, pady=(0, 6))
        ttk.Button(top, text="Sim DB", command=self._use_sim_db).grid(
            row=1, column=3, padx=2, pady=(0, 6))
        ttk.Button(top, text="Reload", command=self.reload_export_preview).grid(
            row=1, column=4, padx=(2, 10), pady=(0, 6))
        tk.Label(top, text="Mapping file", bg=PANEL, fg=MUTED,
                 font=(self.ui_font, 10)).grid(row=0, column=5, sticky="w", padx=10, pady=(8, 2))
        self.mapping_var = tk.StringVar(value=self.mapping_path)
        ttk.Entry(top, textvariable=self.mapping_var, width=24, font=(self.ui_font, 10)).grid(
            row=1, column=5, sticky="we", padx=10, pady=(0, 6))
        ttk.Button(top, text="Browse…", command=self._browse_mapping_file).grid(
            row=1, column=6, padx=(2, 10), pady=(0, 6))
        top.columnconfigure(0, weight=3)
        top.columnconfigure(5, weight=1)

        export_scope_panel = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        export_scope_panel.pack(fill="x", pady=(0, 6))
        tk.Label(export_scope_panel, text="Databases included in export:", bg=PANEL, fg=MUTED,
                 font=(self.ui_font, 10)).pack(side="left", padx=(10, 8), pady=6)
        self.export_db_scope_frame = tk.Frame(export_scope_panel, bg=PANEL)
        self.export_db_scope_frame.pack(side="left", fill="x", expand=True, pady=4)

        self.export_summary = tk.Label(root, text="Loading local databases…", bg=BG, fg=INK,
                                       font=(self.ui_font, 11), anchor="w", justify="left",
                                       wraplength=1140)
        self.export_summary.pack(fill="x", padx=2, pady=(2, 3))

        # Category mapping frame
        cat_panel = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cat_panel.pack(fill="both", expand=True, pady=(0, 6))
        cat_head = tk.Frame(cat_panel, bg=PANEL)
        cat_head.pack(fill="x", padx=8, pady=(6, 2))
        tk.Label(cat_head, text="Category mapping  (local category → CoPOS code / department)",
                 bg=PANEL, fg=INK, font=(self.ui_font, 11, "bold")).pack(side="left")
        ttk.Button(cat_head, text="Edit selected mapping…",
                   command=self._edit_selected_mapping).pack(side="right")
        ttk.Button(cat_head, text="Auto-map new", command=self._automap_categories).pack(side="right", padx=6)
        ttk.Button(cat_head, text="Reset auto codes", command=self._reset_auto_mapping).pack(side="right", padx=6)
        cat_list = tk.Frame(cat_panel, bg=PANEL)
        cat_list.pack(fill="both", expand=True, padx=8, pady=(0, 6))
        self.map_tree = ttk.Treeview(cat_list, columns=("category", "code", "department", "description", "rw"),
                                     show="headings", height=6)
        for col, label, width, stretch in [
            ("category", "Local category", 230, True),
            ("code", "CoPOS code (max 8)", 135, False),
            ("department", "Dept #", 60, False),
            ("description", "CoPOS description", 260, True),
            ("rw", "Random Wt", 85, False),
        ]:
            self.map_tree.heading(col, text=label)
            self.map_tree.column(col, width=width, stretch=stretch, anchor="w")
        map_scroll = ttk.Scrollbar(cat_list, orient="vertical", command=self.map_tree.yview)
        self.map_tree.configure(yscrollcommand=map_scroll.set)
        map_scroll.pack(side="right", fill="y")
        self.map_tree.pack(side="left", fill="both", expand=True)
        self.map_tree.bind("<Double-1>", lambda e: self._edit_selected_mapping())

        # Converted preview
        prev_panel = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        prev_panel.pack(fill="both", expand=True, pady=(0, 6))
        prev_head = tk.Frame(prev_panel, bg=PANEL)
        prev_head.pack(fill="x", padx=8, pady=(6, 2))
        tk.Label(prev_head, text="Converted item preview  (CoPOS ITEMS###.TXT columns)",
                 bg=PANEL, fg=INK, font=(self.ui_font, 11, "bold")).pack(side="left")
        self.export_status = tk.Label(prev_head, text="", bg=PANEL, fg=MUTED,
                                      font=(self.ui_font, 10))
        self.export_status.pack(side="right")
        prev_wrap = tk.Frame(prev_panel, bg=PANEL)
        prev_wrap.pack(fill="both", expand=True, padx=8, pady=(0, 6))
        cols = ("code", "description", "department", "category_code", "brand_code",
                "unit_cost", "unit_srp", "qty_on_hand", "item_units")
        self.prev_tree = ttk.Treeview(prev_wrap, columns=cols, show="headings", height=8)
        for col, label, width in [
            ("code", "UPC / PLU", 120), ("description", "Description", 260),
            ("department", "Dept", 50), ("category_code", "Cat", 60),
            ("brand_code", "Brand", 70), ("unit_cost", "Cost", 65),
            ("unit_srp", "SRP", 65), ("qty_on_hand", "QOH", 55),
            ("item_units", "Units", 50),
        ]:
            self.prev_tree.heading(col, text=label)
            self.prev_tree.column(col, width=width, stretch=(col == "description"), anchor="w")
        prev_y = ttk.Scrollbar(prev_wrap, orient="vertical", command=self.prev_tree.yview)
        prev_x = ttk.Scrollbar(prev_wrap, orient="horizontal", command=self.prev_tree.xview)
        self.prev_tree.configure(yscrollcommand=prev_y.set, xscrollcommand=prev_x.set)
        prev_y.pack(side="right", fill="y")
        prev_x.pack(side="bottom", fill="x")
        self.prev_tree.pack(side="left", fill="both", expand=True)

        actions = tk.Frame(root, bg=BG)
        actions.pack(fill="x", pady=(0, 6))
        ttk.Button(actions, text="Preview conversion", command=self.reload_export_preview).pack(side="left")
        ttk.Button(actions, text="Generate CoPOS files…", style="Accent.TButton",
                   command=self._generate_clicked).pack(side="left", padx=8)
        self.zip_btn = ttk.Button(actions, text="Save ZIP…", command=self._save_zip_clicked, state="disabled")
        self.zip_btn.pack(side="left", padx=4)
        self.out_var = tk.StringVar(value=os.path.join(os.path.dirname(os.path.abspath(__file__)), "copos-out"))
        self.out_entry = ttk.Entry(actions, textvariable=self.out_var, width=32, font=(self.ui_font, 10))
        self.out_entry.pack(side="right")
        tk.Label(actions, text="Output folder", bg=BG, fg=MUTED, font=(self.ui_font, 10)).pack(side="right", padx=6)

    def _build_import_tab(self):
        root = self.import_tab
        source_panel = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        source_panel.pack(fill="x", pady=(8, 6))
        tk.Label(source_panel, text="Database / source (aisle databases folder or .db file):", bg=PANEL, fg=MUTED,
                 font=(self.ui_font, 10)).grid(row=0, column=0, sticky="w", padx=10, pady=(6, 2))
        ttk.Entry(source_panel, textvariable=self.barcode_var, width=48, font=(self.ui_font, 10)).grid(
            row=1, column=0, sticky="we", padx=10, pady=(0, 6))
        ttk.Button(source_panel, text="Folder…", command=self._browse_barcode_dir).grid(row=1, column=1, padx=2, pady=(0, 6))
        ttk.Button(source_panel, text="DB file…", command=self._browse_database_file).grid(row=1, column=2, padx=2, pady=(0, 6))
        ttk.Button(source_panel, text="Barcode DBs", command=self._use_barcode_folder).grid(row=1, column=3, padx=2, pady=(0, 6))
        ttk.Button(source_panel, text="Reload", command=self.reload_export_preview).grid(row=1, column=4, padx=(2, 10), pady=(0, 6))
        tk.Label(source_panel, text="Choose the barcode-inventory databases folder to select aisle databases below; choose copos-sim.db only when targeting the simulator store.",
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).grid(row=2, column=0, columnspan=5, sticky="w", padx=10, pady=(0, 6))
        source_panel.columnconfigure(0, weight=1)
        files_panel = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        files_panel.pack(fill="x", pady=(8, 6))
        head = tk.Frame(files_panel, bg=PANEL)
        head.pack(fill="x", padx=8, pady=(6, 2))
        tk.Label(head, text="CoPOS files to import  (items, categories, pricing, sale files, movement, counts, TLOG)",
                 bg=PANEL, fg=INK, font=(self.ui_font, 11, "bold")).pack(side="left")
        btns = tk.Frame(head, bg=PANEL)
        btns.pack(side="right")
        ttk.Button(btns, text="Add files…", command=self._add_files_clicked).pack(side="left")
        ttk.Button(btns, text="Remove selected", command=self._remove_selected_file).pack(side="left", padx=6)
        ttk.Button(btns, text="Clear", command=self.clear_import_files).pack(side="left")
        self.file_list = tk.Listbox(files_panel, height=4, bg="#FAFBFC", fg=INK, relief="flat",
                                    font=(self.mono_font, 10), activestyle="none", selectmode="extended")
        self.file_list.pack(fill="x", padx=8, pady=(0, 8))

        import_scope_panel = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        import_scope_panel.pack(fill="x", pady=(0, 6))
        tk.Label(import_scope_panel, text="Databases to match/update (import scope):", bg=PANEL, fg=MUTED,
                 font=(self.ui_font, 10)).pack(side="left", padx=(10, 8), pady=6)
        self.import_db_scope_frame = tk.Frame(import_scope_panel, bg=PANEL)
        self.import_db_scope_frame.pack(side="left", fill="x", expand=True, pady=4)

        opts = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        opts.pack(fill="x", pady=(0, 6))
        row = tk.Frame(opts, bg=PANEL)
        row.pack(fill="x", padx=8, pady=8)
        tk.Label(row, text="Target database for new items:", bg=PANEL, fg=INK,
                 font=(self.ui_font, 10)).pack(side="left")
        self.target_var = tk.StringVar(value=self.mapping.data.get("target_label", "copos-import"))
        self.target_combo = ttk.Combobox(row, textvariable=self.target_var, width=26,
                                         font=(self.ui_font, 10), state="readonly")
        self.target_combo.pack(side="left", padx=6)
        self.overwrite_var = tk.BooleanVar(value=False)
        self.overwrite_qty_var = tk.BooleanVar(value=False)
        self.apply_new_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="Overwrite existing fields", variable=self.overwrite_var).pack(side="left", padx=(12, 4))
        ttk.Checkbutton(row, text="Overwrite quantities", variable=self.overwrite_qty_var).pack(side="left", padx=(4, 4))
        ttk.Checkbutton(row, text="Create new items", variable=self.apply_new_var).pack(side="left", padx=(4, 12))
        self.movement_default_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(row, text="Movement UPCs → Default",
                        variable=self.movement_default_var).pack(side="left", padx=(0, 12))
        ttk.Button(row, text="Preview import", command=self.preview_import).pack(side="right")
        ttk.Button(row, text="Apply import", style="Accent.TButton",
                   command=self._apply_clicked).pack(side="right", padx=6)

        fields_row = tk.Frame(opts, bg=PANEL)
        fields_row.pack(fill="x", padx=8, pady=(0, 4))
        tk.Label(fields_row, text="Import only these fields:", bg=PANEL, fg=INK,
                 font=(self.ui_font, 10)).pack(side="left")
        self.field_vars: dict[str, tk.BooleanVar] = {}
        self.field_checks: dict[str, ttk.Checkbutton] = {}
        field_grid = tk.Frame(fields_row, bg=PANEL)
        field_grid.pack(side="left")
        for idx, key in enumerate(tr.ALL_IMPORT_FIELDS):
            spec = tr.FIELD_SPECS[key]
            # CoPOS has no working inventory: its QOH is reference only; Barcode Inventory owns counts.
            var = tk.BooleanVar(value=(key != "qty_on_hand"))
            cb = ttk.Checkbutton(field_grid, text=spec.get("gui_label", spec["label"]), variable=var)
            cb.grid(row=idx // 4, column=idx % 4, sticky="w", padx=(8, 4), pady=0)
            self.field_vars[key] = var
            self.field_checks[key] = cb
        btns = tk.Frame(fields_row, bg=PANEL)
        btns.pack(side="right")
        ttk.Button(btns, text="Vendors only",
                   command=self._select_vendors_only).pack(side="left", padx=2)
        ttk.Button(btns, text="Costs only",
                   command=self._select_costs_only).pack(side="left", padx=2)
        ttk.Button(btns, text="Prices only",
                   command=self._select_prices_only).pack(side="left", padx=2)
        ttk.Button(btns, text="All fields",
                   command=self._select_all_fields).pack(side="left", padx=2)
        self.fields_hint = tk.Label(
            opts,
            text="CoPOS headings → fields:  Description → Title · Brand Code → Brand · "
                 "Vendor Code → Vendor · Item Category Code → Category · Pack Size → Size · "
                 "Unit SRP → Price · Unit Cost → Cost · Inventory QOH → Qty (reference only; CoPOS has no working inventory — Barcode Inventory owns real counts, so Qty is off by default). "
                 "Untick anything you don't want written; tick 'Overwrite existing fields' to amend differing vendor/cost/price values. "
                 "Create new items is off by default; if you turn it on, Apply asks you to confirm the number of new items.",
            bg=PANEL, fg=MUTED, font=(self.ui_font, 9), anchor="w", justify="left", wraplength=1120)
        self.fields_hint.pack(fill="x", padx=8, pady=(0, 8))

        counts_row = tk.Frame(opts, bg=PANEL)
        counts_row.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(counts_row, text="Compare counts",
                   command=self.compare_counts_preview).pack(side="left")
        ttk.Button(counts_row, text="Apply counts", style="Accent.TButton",
                   command=self.apply_counts_import).pack(side="left", padx=6)
        self.counts_status = tk.Label(counts_row, text="Counts: add INYYYYMM.TXT then Compare counts.",
                                      bg=PANEL, fg=MUTED, font=(self.ui_font, 9), anchor="w", justify="left")
        self.counts_status.pack(side="left", padx=8)

        self.daily_row = tk.Frame(opts, bg=PANEL)
        self.daily_row.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(self.daily_row, text="Preview daily movement",
                   command=self.preview_daily_movement).pack(side="left")
        self.daily_apply_btn = ttk.Button(self.daily_row, text="Apply daily movement",
                                          style="Accent.TButton",
                                          command=self._apply_daily_clicked,
                                          state="disabled")
        self.daily_apply_btn.pack(side="left", padx=6)
        self.daily_add_default_var = tk.BooleanVar(value=True)
        self.daily_add_default_cb = ttk.Checkbutton(
            self.daily_row, text="Add new UPCs to Default",
            variable=self.daily_add_default_var,
            command=lambda: self._invalidate_daily_preview("Add new UPCs to Default changed"))
        self.daily_add_default_cb.pack(side="left", padx=(0, 6))
        self.daily_status = tk.Label(
            self.daily_row,
            text="Daily movement: add a CoPOS Option 3.21 report then Preview daily movement.",
            bg=PANEL, fg=MUTED, font=(self.ui_font, 9), anchor="w", justify="left")
        self.daily_status.pack(side="left", padx=8)

        prev_panel = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        prev_panel.pack(fill="both", expand=True, pady=(0, 6))
        prev_top = tk.Frame(prev_panel, bg=PANEL)
        prev_top.pack(fill="x", padx=8, pady=(6, 2))
        tk.Label(prev_top, text="Import preview  (matched / new / conflicts)",
                 bg=PANEL, fg=INK, font=(self.ui_font, 11, "bold")).pack(side="left")
        self.import_status = tk.Label(prev_top, text="No files selected", bg=PANEL, fg=MUTED,
                                      font=(self.ui_font, 10))
        self.import_status.pack(side="right")
        table_wrap = tk.Frame(prev_panel, bg=PANEL)
        self.import_table_wrap = table_wrap
        table_wrap.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        cols = ("status", "code", "description", "our_title", "their_title",
                "our_vendor", "their_vendor", "our_price", "their_price",
                "our_cost", "their_cost", "our_cat", "their_cat", "action")
        self.import_tree = ttk.Treeview(table_wrap, columns=cols, show="headings", height=12)
        for col, label, width in [
            ("status", "Status", 85), ("code", "UPC / PLU", 125), ("description", "CoPOS description", 205),
            ("our_title", "Our title", 200), ("their_title", "CoPOS title", 195),
            ("our_vendor", "Our vendor", 105), ("their_vendor", "CoPOS vendor", 105),
            ("our_price", "Ours $", 60), ("their_price", "CoPOS $", 65),
            ("our_cost", "Ours cost $", 75), ("their_cost", "CoPOS cost $", 80),
            ("our_cat", "Our category", 115), ("their_cat", "CoPOS category", 120),
            ("action", "Planned action", 240),
        ]:
            self.import_tree.heading(col, text=label)
            self.import_tree.column(col, width=width, stretch=(col in ("description", "action")), anchor="w")
        # Movement preview top 10 — shown above the import plan when a movement
        # report is loaded; hidden otherwise.
        self.movement_top_frame = tk.Frame(prev_panel, bg=PANEL)
        self.movement_top_label = tk.Label(
            self.movement_top_frame,
            text="Movement preview — top 10 products",
            bg=PANEL, fg=INK, font=(self.ui_font, 11, "bold"), anchor="w")
        self.movement_top_label.pack(fill="x", padx=8, pady=(4, 2))
        mt_wrap = tk.Frame(self.movement_top_frame, bg=PANEL)
        mt_wrap.pack(fill="x", padx=8, pady=(0, 6))
        mt_cols = ("rank", "code", "description", "units", "secondary", "tertiary",
                   "amount", "status", "db", "stock")
        mt_labels = (
            ("rank", "#", 35), ("code", "UPC / Item", 125),
            ("description", "Description", 230), ("units", "Units / 6-mo", 95),
            ("secondary", "On sale / 3-mo", 100), ("tertiary", "Spoiled / 30-d", 100),
            ("amount", "Sales $ / SRP", 95), ("status", "Match", 90),
            ("db", "Local DB", 110), ("stock", "Stock after", 80),
        )
        self.movement_top_tree = ttk.Treeview(mt_wrap, columns=mt_cols, show="headings", height=10)
        for col, label, width in mt_labels:
            self.movement_top_tree.heading(col, text=label)
            self.movement_top_tree.column(col, width=width,
                                          stretch=(col == "description"), anchor="w")
        self.movement_top_tree.pack(fill="x")
        iy = ttk.Scrollbar(table_wrap, orient="vertical", command=self.import_tree.yview)
        ix = ttk.Scrollbar(table_wrap, orient="horizontal", command=self.import_tree.xview)
        self.import_tree.configure(yscrollcommand=iy.set, xscrollcommand=ix.set)
        iy.pack(side="right", fill="y")
        ix.pack(side="bottom", fill="x")
        self.import_tree.pack(side="left", fill="both", expand=True)
        for status, color in (("new", "#15803D"), ("matched", "#0F766E"), ("conflict", WARN)):
            self.import_tree.tag_configure(status, foreground=color)

        self.import_log_status = tk.Label(root, text="", bg=BG, fg=MUTED,
                                          font=(self.ui_font, 10), anchor="w")
        self.import_log_status.pack(fill="x", padx=2)

    # ------------------------------------------------------------------ daily close / sell-by risk
    def _build_daily_close_tab(self):
        root = self.daily_close_tab
        cfg = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cfg.pack(fill="x", pady=(8, 6))
        tk.Label(cfg, text="Daily Close — pull CoPOS simulator sales into inventory + Spoilage Tracker (same idempotent daily movement pipeline, backed up first).",
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left").grid(
            row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(6, 2))
        self.dc_copos_var = tk.StringVar(value=getattr(self, "copos_db", "") or dc.default_copos_db_path())
        self.dc_spoilage_var = tk.StringVar(value=self._spoilage_db_path())
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        self.dc_from_var = tk.StringVar(value=yesterday)
        self.dc_to_var = tk.StringVar(value=yesterday)
        rows = [
            ("CoPOS simulator SQLite DB:", self.dc_copos_var, self._browse_dc_copos_db),
            ("Spoilage Tracker DB:", self.dc_spoilage_var, self._browse_dc_spoilage_db),
        ]
        for i, (lab, var, cmd) in enumerate(rows, start=1):
            tk.Label(cfg, text=lab, bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).grid(
                row=i, column=0, sticky="w", padx=10, pady=2)
            ttk.Entry(cfg, textvariable=var, width=68, font=(self.ui_font, 9)).grid(
                row=i, column=1, sticky="we", padx=4, pady=2)
            ttk.Button(cfg, text="DB file…", command=cmd).grid(row=i, column=2, padx=4, pady=2)
        date_row = tk.Frame(cfg, bg=PANEL)
        date_row.grid(row=3, column=0, columnspan=3, sticky="w", padx=10, pady=(2, 4))
        tk.Label(date_row, text="From:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        ttk.Entry(date_row, textvariable=self.dc_from_var, width=12, font=(self.ui_font, 9)).pack(side="left", padx=(4, 12))
        tk.Label(date_row, text="Thru:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        ttk.Entry(date_row, textvariable=self.dc_to_var, width=12, font=(self.ui_font, 9)).pack(side="left", padx=(4, 12))
        action_row = tk.Frame(cfg, bg=PANEL)
        action_row.grid(row=4, column=0, columnspan=3, sticky="w", padx=10, pady=(0, 6))
        ttk.Button(action_row, text="Preview daily close", command=self.preview_daily_close).pack(side="left")
        self.dc_apply_btn = ttk.Button(action_row, text="Apply daily close", style="Accent.TButton",
                                       command=self._apply_daily_close_clicked, state="disabled")
        self.dc_apply_btn.pack(side="left", padx=6)
        self.dc_add_default_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(action_row, text="Add new UPCs to Default", variable=self.dc_add_default_var,
                        command=self._invalidate_daily_close_preview).pack(side="left", padx=(0, 8))
        tk.Label(action_row, text="Uses databases checked in Export/Import scope.", bg=PANEL, fg=MUTED,
                 font=(self.ui_font, 9)).pack(side="left", padx=8)
        cfg.columnconfigure(1, weight=1)
        self.dc_status = tk.Label(root, text="Daily Close: choose a date range then Preview daily close.",
                                  bg=BG, fg=MUTED, font=(self.ui_font, 9), anchor="w", justify="left",
                                  wraplength=1120)
        self.dc_status.pack(fill="x", padx=14, pady=(0, 4))
        self.dc_reconcile_label = tk.Label(root, text="", bg=BG, fg=INK, font=(self.ui_font, 9),
                                           anchor="w", justify="left", wraplength=1120)
        self.dc_reconcile_label.pack(fill="x", padx=14, pady=(0, 4))
        entries_wrap = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        entries_wrap.pack(fill="both", expand=True, padx=14, pady=(0, 4))
        tk.Label(entries_wrap, text="Movement preview — entries", bg=PANEL, fg=INK,
                 font=(self.ui_font, 10, "bold")).pack(anchor="w", padx=8, pady=(4, 2))
        cols = ("code", "status", "db", "upc", "title", "current", "target", "sold", "spoiled", "default_new")
        self.dc_entries_tree = ttk.Treeview(entries_wrap, columns=cols, show="headings", height=8)
        for c, (heading, width) in zip(cols, [
                ("Code", 110), ("Status", 80), ("DB", 120), ("Local UPC", 120), ("Title", 230),
                ("Current", 70), ("Target", 70), ("Sold", 60), ("Spoiled", 60), ("Default new", 80)]):
            self.dc_entries_tree.heading(c, text=heading)
            self.dc_entries_tree.column(c, width=width, anchor="w")
        self.dc_entries_tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=(0, 6))
        yb = ttk.Scrollbar(entries_wrap, orient="vertical", command=self.dc_entries_tree.yview)
        self.dc_entries_tree.configure(yscrollcommand=yb.set)
        yb.pack(side="right", fill="y", pady=(0, 6))
        rec_wrap = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        rec_wrap.pack(fill="both", expand=False, padx=14, pady=(0, 8))
        tk.Label(rec_wrap, text="Qty Spoiled reconciliation (CoPOS vs Spoilage Tracker manual throw-aways)",
                 bg=PANEL, fg=INK, font=(self.ui_font, 10, "bold")).pack(anchor="w", padx=8, pady=(4, 2))
        rcols = ("code", "description", "copos", "st", "diff", "status")
        self.dc_reconcile_tree = ttk.Treeview(rec_wrap, columns=rcols, show="headings", height=5)
        for c, (heading, width) in zip(rcols, [
                ("Code", 110), ("Description", 260), ("CoPOS Qty Spoiled", 120),
                ("ST manual thrown away", 140), ("Diff", 70), ("Status", 140)]):
            self.dc_reconcile_tree.heading(c, text=heading)
            self.dc_reconcile_tree.column(c, width=width, anchor="w")
        self.dc_reconcile_tree.pack(fill="x", padx=8, pady=(0, 6))
        for var in (self.dc_copos_var, self.dc_spoilage_var, self.dc_from_var, self.dc_to_var):
            var.trace_add("write", lambda *_: self._invalidate_daily_close_preview())

    def _build_sell_by_tab(self):
        root = self.sell_by_tab
        cfg = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cfg.pack(fill="x", pady=(8, 6))
        tk.Label(cfg, text="Sell-By Risk & Replenishment — CoPOS velocity + Barcode Inventory stock + Spoilage Tracker lots (read-only).",
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left").grid(
            row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(6, 2))
        self.sb_copos_var = tk.StringVar(value=getattr(self, "copos_db", "") or dc.default_copos_db_path())
        self.sb_spoilage_var = tk.StringVar(value=self._spoilage_db_path())
        self.sb_days_var = tk.StringVar(value="14")
        self.sb_limit_var = tk.StringVar(value="200")
        rows = [
            ("CoPOS simulator SQLite DB:", self.sb_copos_var, self._browse_sb_copos_db),
            ("Spoilage Tracker DB:", self.sb_spoilage_var, self._browse_sb_spoilage_db),
        ]
        for i, (lab, var, cmd) in enumerate(rows, start=1):
            tk.Label(cfg, text=lab, bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).grid(
                row=i, column=0, sticky="w", padx=10, pady=2)
            ttk.Entry(cfg, textvariable=var, width=68, font=(self.ui_font, 9)).grid(
                row=i, column=1, sticky="we", padx=4, pady=2)
            ttk.Button(cfg, text="DB file…", command=cmd).grid(row=i, column=2, padx=4, pady=2)
        opts = tk.Frame(cfg, bg=PANEL)
        opts.grid(row=3, column=0, columnspan=3, sticky="w", padx=10, pady=(2, 6))
        tk.Label(opts, text="Expiry risk window (days):", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        ttk.Entry(opts, textvariable=self.sb_days_var, width=6, font=(self.ui_font, 9)).pack(side="left", padx=(4, 12))
        tk.Label(opts, text="Max rows:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        ttk.Entry(opts, textvariable=self.sb_limit_var, width=7, font=(self.ui_font, 9)).pack(side="left", padx=(4, 12))
        ttk.Button(opts, text="Refresh risk list", style="Accent.TButton",
                   command=self.refresh_sell_by_risk).pack(side="left", padx=4)
        cfg.columnconfigure(1, weight=1)
        self.sb_status = tk.Label(root, text="Sell-By Risk: click Refresh risk list.",
                                  bg=BG, fg=MUTED, font=(self.ui_font, 9), anchor="w", justify="left",
                                  wraplength=1120)
        self.sb_status.pack(fill="x", padx=14, pady=(0, 4))
        wrap = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        wrap.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        cols = ("risk", "action", "upc", "description", "db", "on_hand", "shelf_back",
                "lots", "expiry", "days_left", "rate", "supply", "at_risk", "value")
        self.sb_tree = ttk.Treeview(wrap, columns=cols, show="headings", height=16)
        for c, (heading, width) in zip(cols, [
                ("Risk", 80), ("Action", 230), ("Code/UPC", 120), ("Description", 230),
                ("Aisle", 110), ("On hand", 65), ("Shelf/Back", 85), ("Lots remaining", 95),
                ("Earliest expiry", 95), ("Days left", 70), ("Sales/day (basis)", 120),
                ("Days supply", 80), ("At-risk units", 80), ("Value", 70)]):
            self.sb_tree.heading(c, text=heading)
            self.sb_tree.column(c, width=width, anchor="w")
        self.sb_tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=6)
        yb = ttk.Scrollbar(wrap, orient="vertical", command=self.sb_tree.yview)
        self.sb_tree.configure(yscrollcommand=yb.set)
        yb.pack(side="right", fill="y", pady=6)

    def _browse_dc_copos_db(self):
        path = filedialog.askopenfilename(title="Choose CoPOS simulator SQLite database",
                                          filetypes=[("SQLite databases", "*.db *.sqlite *.sqlite3"), ("All files", "*")])
        if path:
            self.dc_copos_var.set(path)

    def _browse_dc_spoilage_db(self):
        path = filedialog.askopenfilename(title="Choose Spoilage Tracker SQLite database",
                                          filetypes=[("SQLite databases", "*.db *.sqlite *.sqlite3"), ("All files", "*")])
        if path:
            self.dc_spoilage_var.set(path)

    def _browse_sb_copos_db(self):
        path = filedialog.askopenfilename(title="Choose CoPOS simulator SQLite database",
                                          filetypes=[("SQLite databases", "*.db *.sqlite *.sqlite3"), ("All files", "*")])
        if path:
            self.sb_copos_var.set(path)

    def _browse_sb_spoilage_db(self):
        path = filedialog.askopenfilename(title="Choose Spoilage Tracker SQLite database",
                                          filetypes=[("SQLite databases", "*.db *.sqlite *.sqlite3"), ("All files", "*")])
        if path:
            self.sb_spoilage_var.set(path)

    def _invalidate_daily_close_preview(self, *_args):
        self.daily_close_preview = None
        if hasattr(self, "dc_apply_btn"):
            self.dc_apply_btn.configure(state="disabled")
        if hasattr(self, "dc_status"):
            self.dc_status.configure(text="Daily Close: inputs changed — Preview daily close again.")

    def _dc_catalog_scope(self):
        self.barcode_dir = self.barcode_var.get().strip() or self.barcode_dir
        catalog = tr.load_local_catalog(self.barcode_dir)
        self.catalog = catalog
        self._rebuild_db_scope()
        scope = self.selected_database_slugs()
        if scope == []:
            raise ValueError("Select at least one database in the Export/Import scope bar.")
        return catalog, scope

    def preview_daily_close(self):
        store = BridgeStore(self.store_path)
        try:
            try:
                catalog, scope = self._dc_catalog_scope()
            except Exception as exc:  # noqa: BLE001
                self.log(f"ERROR loading local databases: {exc}")
                self.dc_status.configure(text=str(exc))
                self.dc_apply_btn.configure(state="disabled")
                return {"error": str(exc)}
            try:
                preview = dc.build_daily_close_preview(
                    store, catalog, self.dc_copos_var.get().strip(),
                    period_start=self.dc_from_var.get().strip() or None,
                    period_end=self.dc_to_var.get().strip() or None,
                    db_slugs=scope, spoilage_path=self.dc_spoilage_var.get().strip(),
                    add_new_default=bool(self.dc_add_default_var.get()),
                    catalog_all=catalog)
            except Exception as exc:  # noqa: BLE001
                self.log(f"ERROR previewing daily close: {exc}")
                self.dc_status.configure(text=str(exc))
                self.dc_apply_btn.configure(state="disabled")
                return {"error": str(exc)}
            self.daily_close_preview = preview
            t = preview["totals"]
            rec = preview.get("spoilage_reconciliation") or {}
            rs = rec.get("summary") or {}
            msg = (
                f"Daily close [{preview.get('source', 'copos-db')}] "
                f"{preview['period_start']} → {preview['period_end']}: "
                f"rows {t['rows']}, matched {t['matched']}, not found {t['not_found']}, "
                f"{t['updates']} row(s) to change, {t['unchanged']} already applied · "
                f"sales −{t['stock_sales_units']}, spoilage −{t['stock_spoiled_units']}, "
                f"{len(preview.get('markers') or [])} spoilage marker(s), "
                f"Qty Spoiled reconcile review {rs.get('needs_review', 0)}")
            self.log(msg)
            self.dc_status.configure(text=msg)
            self.dc_reconcile_label.configure(
                text=dc.reconciliation_text(rec).strip() if rec else "Qty Spoiled reconciliation unavailable.")
            self.dc_entries_tree.delete(*self.dc_entries_tree.get_children())
            for e in (preview.get("entries") or [])[:300]:
                loc = e.get("local") or {}
                self.dc_entries_tree.insert("", "end", values=(
                    e.get("code", ""), e.get("status", ""),
                    loc.get("db", "") if loc else ("Default (new)" if e.get("default_new") else ""),
                    loc.get("upc", "") if loc else "",
                    e.get("title") or e.get("description") or "",
                    e.get("current_qty", ""), e.get("target_qty", ""),
                    e.get("sold_units", ""), e.get("spoiled_units", ""),
                    "yes" if e.get("default_new") else ""))
            self.dc_reconcile_tree.delete(*self.dc_reconcile_tree.get_children())
            for r in (rec.get("rows") or [])[:300]:
                self.dc_reconcile_tree.insert("", "end", values=(
                    r.get("code", ""), r.get("description", ""),
                    r.get("copos_units", r.get("copos_spoiled", 0)),
                    r.get("spoilage_tracker_spoiled", 0),
                    f"{r.get('difference', 0):+d}", r.get("status", "")))
            self.dc_apply_btn.configure(state="normal" if (
                t["updates"] or preview.get("markers") or preview.get("default_new_items")) else "disabled")
            return preview
        finally:
            store.close()

    def apply_daily_close_import(self, confirm: bool = True):
        preview = self.daily_close_preview or self.preview_daily_close()
        if not preview or preview.get("error"):
            return preview or {"error": "no daily close preview"}
        t = preview["totals"]
        rec = (preview.get("spoilage_reconciliation") or {}).get("summary") or {}
        if confirm and not messagebox.askyesno(
            "Confirm daily close",
            f"Apply daily close {preview['period_start']} → {preview['period_end']}?\n\n"
            f"Subtract {t['stock_sales_units']} sold units and {t['stock_spoiled_units']} "
            f"spoiled units from {t['updates']} inventory row(s).\n"
            f"Add {t.get('default_new', 0)} unmatched UPC(s) to the Default database.\n"
            f"Record {len(preview.get('markers') or [])} item(s) with Qty Spoiled in Spoilage Tracker.\n\n"
            f"Qty Spoiled reconciliation items needing review: {rec.get('needs_review', 0)}.\n\n"
            "A backup of touched databases is saved first; re-applying the same period is idempotent."):
            self.log("Daily close apply cancelled.")
            return {"error": "cancelled"}
        store = BridgeStore(self.store_path)
        try:
            res = dc.apply_daily_close(
                preview, store, self.barcode_dir,
                spoilage_path=self.dc_spoilage_var.get().strip() or None,
                actor="CoPOS Bridge Daily Close")
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR applying daily close: {exc}")
            self.dc_status.configure(text=str(exc))
            return {"error": str(exc)}
        finally:
            store.close()
        msg = (f"Applied daily close: {res['updated']} inventory row(s) updated, "
               f"{res.get('default_added', 0)} new item(s) added to Default, "
               f"{res['spoilage_reconciled']} spoilage lot set(s) reconciled, "
               f"{res['spoilage_markers']} marker change(s), {res.get('negative', 0)} negative row(s)")
        self.log(msg)
        self.dc_status.configure(text=msg)
        self.daily_close_preview = None
        self.dc_apply_btn.configure(state="disabled")
        self.reload_export_preview()
        return res

    def _apply_daily_close_clicked(self):
        try:
            res = self.apply_daily_close_import(confirm=True)
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR applying daily close: {exc}")
            messagebox.showerror("Daily close failed", str(exc))
            return
        if res and "error" not in res:
            messagebox.showinfo(
                "Daily close applied",
                f"Inventory rows updated: {res['updated']}\n"
                f"Spoilage lots reconciled: {res['spoilage_reconciled']}\n"
                f"Spoilage markers changed: {res['spoilage_markers']}\n"
                f"Backup: {res['backup_dir']}")

    def refresh_sell_by_risk(self):
        self.barcode_dir = self.barcode_var.get().strip() or self.barcode_dir
        store = BridgeStore(self.store_path)
        try:
            try:
                catalog = tr.load_local_catalog(self.barcode_dir)
                self.catalog = catalog
            except Exception as exc:  # noqa: BLE001
                self.log(f"ERROR loading local databases: {exc}")
                self.sb_status.configure(text=str(exc))
                return {"error": str(exc)}
            try:
                days = int(str(self.sb_days_var.get()).strip() or "14")
                limit = int(str(self.sb_limit_var.get()).strip() or "200")
            except ValueError:
                self.sb_status.configure(text="Days and max rows must be numbers.")
                return {"error": "days and max rows must be numbers"}
            try:
                result = sbr.build_sell_by_risk(
                    catalog, self.sb_copos_var.get().strip(), self.sb_spoilage_var.get().strip(),
                    today=None, window_days=max(1, min(90, days)), limit=max(1, min(500, limit)),
                    store=store, mapping=getattr(self, "mapping", None))
            except Exception as exc:  # noqa: BLE001
                self.log(f"ERROR building sell-by risk: {exc}")
                self.sb_status.configure(text=str(exc))
                return {"error": str(exc)}
            self.sell_by_result = result
            s = result["summary"]
            msg = (f"Sell-by risk as of {s['today']} · window {s['window_days']}d · "
                   f"evaluated {s['items_evaluated']} item(s): critical {s['risk_counts']['critical']}, "
                   f"high {s['risk_counts']['high']}, medium {s['risk_counts']['medium']}, "
                   f"reorder {s['reorder_items']}, at-risk units {s['at_risk_units']}, "
                   f"value at risk ${s['stock_value_at_risk']:.2f}")
            self.log(msg)
            self.sb_status.configure(text=msg)
            self.sb_tree.delete(*self.sb_tree.get_children())
            for r in result.get("rows") or []:
                self.sb_tree.insert("", "end", values=(
                    r.get("risk", ""), r.get("action", ""), r.get("upc", ""),
                    r.get("description", ""), r.get("db", ""), r.get("on_hand", 0),
                    f"{r.get('shelf_stock', 0)}/{r.get('back_stock', 0)}",
                    r.get("spoilage_remaining", 0), r.get("earliest_expiry", "") or "—",
                    "EXPIRED" if r.get("expired") else (r.get("days_left") if r.get("days_left") is not None else "—"),
                    f"{r.get('daily_rate', 0):g}/d ({r.get('sales_basis', '')})",
                    "—" if r.get("days_of_supply") is None else f"{r['days_of_supply']:.1f}",
                    r.get("risk_units", 0), f"${float(r.get('stock_value', 0) or 0):.2f}"))
            return result
        finally:
            store.close()

    # ------------------------------------------------------------------ count reconciliation / price sync
    def _build_count_reconcile_tab(self):
        root = self.count_tab
        cfg = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cfg.pack(fill="x", pady=(8, 6))
        tk.Label(cfg, text="Count Reconciliation — Barcode Inventory is the real-world count source of truth; CoPOS has no working inventory (only sales/spoilage movement), so CoPOS count snapshots are reference checks. Variance rows require a reason before applying; apply aligns tracked Spoilage lots (date-preserving) and saves a backup.",
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left").grid(
            row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(6, 2))
        self.ct_copos_var = tk.StringVar(value=getattr(self, "copos_db", "") or dc.default_copos_db_path())
        self.ct_spoilage_var = tk.StringVar(value=self._spoilage_db_path())
        self.ct_month_var = tk.StringVar(value=date.today().strftime("%Y%m"))
        for i, (lab, var, cmd) in enumerate([
                ("CoPOS simulator SQLite DB:", self.ct_copos_var, self._browse_ct_copos_db),
                ("Spoilage Tracker DB:", self.ct_spoilage_var, self._browse_ct_spoilage_db)], start=1):
            tk.Label(cfg, text=lab, bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).grid(
                row=i, column=0, sticky="w", padx=10, pady=2)
            ttk.Entry(cfg, textvariable=var, width=68, font=(self.ui_font, 9)).grid(
                row=i, column=1, sticky="we", padx=4, pady=2)
            ttk.Button(cfg, text="DB file…", command=cmd).grid(row=i, column=2, padx=4, pady=2)
        opts = tk.Frame(cfg, bg=PANEL)
        opts.grid(row=3, column=0, columnspan=3, sticky="w", padx=10, pady=(2, 2))
        tk.Label(opts, text="Month:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        ttk.Entry(opts, textvariable=self.ct_month_var, width=9, font=(self.ui_font, 9)).pack(side="left", padx=(4, 10))
        ttk.Button(opts, text="Load CoPOS counts", command=self.load_counts_from_db).pack(side="left", padx=2)
        ttk.Button(opts, text="Import INYYYYMM file…", command=self._import_counts_file_dialog).pack(side="left", padx=2)
        ttk.Button(opts, text="Reconcile staged", command=self.reconcile_counts_tab).pack(side="left", padx=2)
        self.ct_apply_btn = ttk.Button(opts, text="Apply reconciled counts", style="Accent.TButton",
                                       command=self._apply_counts_reconcile_clicked, state="disabled")
        self.ct_apply_btn.pack(side="left", padx=2)
        ttk.Button(opts, text="Export INYYYYMM.TXT…", command=self._export_counts_dialog).pack(side="left", padx=2)
        reason_row = tk.Frame(cfg, bg=PANEL)
        reason_row.grid(row=4, column=0, columnspan=3, sticky="w", padx=10, pady=(0, 6))
        tk.Label(reason_row, text="Variance reason:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        self.ct_reason_var = tk.StringVar(value="")
        self.ct_reason_combo = ttk.Combobox(reason_row, textvariable=self.ct_reason_var, state="readonly",
                                            width=30, font=(self.ui_font, 9),
                                            values=["" ] + [r["label"] for r in cr.VARIANCE_REASONS])
        self.ct_reason_combo.pack(side="left", padx=(4, 8))
        ttk.Button(reason_row, text="Set for selected row", command=self._set_reason_selected).pack(side="left", padx=2)
        ttk.Button(reason_row, text="Set for all variances", command=self._set_reason_all).pack(side="left", padx=2)
        tk.Label(reason_row, text="Uses databases checked in Export/Import scope.", bg=PANEL, fg=MUTED,
                 font=(self.ui_font, 9)).pack(side="left", padx=10)
        cfg.columnconfigure(1, weight=1)
        self.ct_status = tk.Label(root, text="Counts: load CoPOS simulator counts or import an INYYYYMM.TXT file.",
                                  bg=BG, fg=MUTED, font=(self.ui_font, 9), anchor="w", justify="left",
                                  wraplength=1120)
        self.ct_status.pack(fill="x", padx=14, pady=(0, 4))
        wrap = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        wrap.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        cols = ("code", "description", "db", "local", "shelf_back", "st", "counted", "variance", "st_delta", "reason", "status")
        self.ct_tree = ttk.Treeview(wrap, columns=cols, show="headings", height=16)
        for c, (heading, width) in zip(cols, [
                ("Code", 110), ("Description", 210), ("DB", 100), ("Local qty", 70),
                ("Shelf/Back", 85), ("ST lot shelf/back", 105), ("Counted", 70),
                ("Variance", 70), ("Spoilage Δ", 80), ("Reason", 170), ("Status", 90)]):
            self.ct_tree.heading(c, text=heading)
            self.ct_tree.column(c, width=width, anchor="w")
        self.ct_tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=6)
        yb = ttk.Scrollbar(wrap, orient="vertical", command=self.ct_tree.yview)
        self.ct_tree.configure(yscrollcommand=yb.set); yb.pack(side="right", fill="y", pady=6)
        self.count_reconciliation = None
        self.ct_reasons = {}
        self.ct_code_by_row = {}
        self.ct_row_by_code = {}

    def _build_price_sync_tab(self):
        root = self.price_tab
        cfg = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cfg.pack(fill="x", pady=(8, 6))
        tk.Label(cfg, text="Price Sync / Drift Audit — compares Barcode Inventory SRP/Cost with CoPOS simulator items and sale windows. Pull updates local inventory (backed up); export writes IPTMP001.TXT.",
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left").grid(
            row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(6, 2))
        self.pr_copos_var = tk.StringVar(value=getattr(self, "copos_db", "") or dc.default_copos_db_path())
        tk.Label(cfg, text="CoPOS simulator SQLite DB:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).grid(
            row=1, column=0, sticky="w", padx=10, pady=2)
        ttk.Entry(cfg, textvariable=self.pr_copos_var, width=68, font=(self.ui_font, 9)).grid(
            row=1, column=1, sticky="we", padx=4, pady=2)
        ttk.Button(cfg, text="DB file…", command=self._browse_pr_copos_db).grid(row=1, column=2, padx=4, pady=2)
        row = tk.Frame(cfg, bg=PANEL)
        row.grid(row=2, column=0, columnspan=3, sticky="w", padx=10, pady=(2, 6))
        ttk.Button(row, text="Refresh price audit", style="Accent.TButton",
                   command=self.refresh_price_sync).pack(side="left", padx=2)
        self.pr_pull_btn = ttk.Button(row, text="Pull CoPOS → inventory", style="Accent.TButton",
                                      command=self._pull_prices_clicked, state="disabled")
        self.pr_pull_btn.pack(side="left", padx=2)
        self.pr_export_btn = ttk.Button(row, text="Export IPTMP001.TXT…", command=self._export_price_dialog, state="disabled")
        self.pr_export_btn.pack(side="left", padx=2)
        cfg.columnconfigure(1, weight=1)
        self.pr_status = tk.Label(root, text="Price Sync: click Refresh price audit.",
                                  bg=BG, fg=MUTED, font=(self.ui_font, 9), anchor="w", justify="left",
                                  wraplength=1120)
        self.pr_status.pack(fill="x", padx=14, pady=(0, 4))
        wrap = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        wrap.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        cols = ("upc", "description", "db", "local_srp", "copos_srp", "d_srp", "local_cost",
                "copos_cost", "d_cost", "issues", "sale", "action")
        self.pr_tree = ttk.Treeview(wrap, columns=cols, show="headings", height=16)
        for c, (heading, width) in zip(cols, [
                ("Code/UPC", 120), ("Description", 220), ("DB", 90), ("Local SRP", 70),
                ("CoPOS SRP", 70), ("Δ SRP", 60), ("Local Cost", 70), ("CoPOS Cost", 70),
                ("Δ Cost", 60), ("Issues", 160), ("Sale window", 140), ("Action", 250)]):
            self.pr_tree.heading(c, text=heading)
            self.pr_tree.column(c, width=width, anchor="w")
        self.pr_tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=6)
        yb = ttk.Scrollbar(wrap, orient="vertical", command=self.pr_tree.yview)
        self.pr_tree.configure(yscrollcommand=yb.set); yb.pack(side="right", fill="y", pady=6)
        self.price_sync_result = None

    def _browse_ct_copos_db(self):
        path = filedialog.askopenfilename(title="Choose CoPOS simulator SQLite database",
                                          filetypes=[("SQLite databases", "*.db *.sqlite *.sqlite3"), ("All files", "*")])
        if path: self.ct_copos_var.set(path)

    def _browse_ct_spoilage_db(self):
        path = filedialog.askopenfilename(title="Choose Spoilage Tracker SQLite database",
                                          filetypes=[("SQLite databases", "*.db *.sqlite *.sqlite3"), ("All files", "*")])
        if path: self.ct_spoilage_var.set(path)

    def _browse_pr_copos_db(self):
        path = filedialog.askopenfilename(title="Choose CoPOS simulator SQLite database",
                                          filetypes=[("SQLite databases", "*.db *.sqlite *.sqlite3"), ("All files", "*")])
        if path: self.pr_copos_var.set(path)

    def _ct_catalog_scope(self):
        self.barcode_dir = self.barcode_var.get().strip() or self.barcode_dir
        catalog = tr.load_local_catalog(self.barcode_dir)
        self.catalog = catalog
        self._rebuild_db_scope()
        scope = self.selected_database_slugs()
        if scope == []:
            raise ValueError("Select at least one database in the Export/Import scope bar.")
        return catalog, scope

    def _ct_render_reconciliation(self, rec, source_label):
        self.count_reconciliation = rec
        self.ct_reasons = {}
        s = rec.get("summary") or {}
        msg = (f"Count reconciliation [{source_label}] {rec.get('count_month', '')}: matched {s.get('matched', 0)}, "
               f"not found {s.get('not_found', 0)}, variance {s.get('variance_rows', 0)} "
               f"(short {s.get('variance_short', 0)}, over {s.get('variance_over', 0)}), "
               f"Spoilage parity mismatch {s.get('spoilage_mismatches', 0)}, missing reasons {s.get('missing_reason', 0)}")
        self.log(msg)
        self.ct_status.configure(text=msg)
        entries = sorted(rec.get("entries") or [], key=lambda e: (
            0 if e.get("status") == "variance" else (1 if e.get("status") == "unknown" else 2),
            str(e.get("code") or "")))[:400]
        self.ct_tree.delete(*self.ct_tree.get_children())
        self.ct_code_by_row = {}; self.ct_row_by_code = {}
        for e in entries:
            loc = e.get("local") or {}
            code = str(e.get("code") or "")
            variance = (f"{float(e.get('variance')):+g}" if e.get("status") == "variance" else "—")
            st = (f"{e.get('spoilage_shelf', 0)}/{e.get('spoilage_back', 0)}"
                  if e.get("spoilage_tracked") else "—")
            st_delta = (f"{float(e.get('spoilage_delta')):+g}"
                        if e.get("spoilage_tracked") and e.get("spoilage_delta") is not None else "—")
            iid = self.ct_tree.insert("", "end", values=(
                code, e.get("description") or e.get("title") or "",
                loc.get("db") or e.get("source_db") or "—",
                e.get("current_qty") if e.get("matched") else "—",
                (f"{e.get('current_shelf', '—')}/{e.get('current_back', '—')}" if e.get("matched") else "—"),
                st, e.get("counted_qty", ""), variance, st_delta,
                (e.get("reason_label") or "—") if e.get("reason") else "—", e.get("status", "")))
            self.ct_code_by_row[iid] = code
            self.ct_row_by_code[code] = iid
        self._ct_update_apply_state()

    def _ct_reason_code_from_combo(self):
        label = self.ct_reason_var.get()
        for r in cr.VARIANCE_REASONS:
            if r["label"] == label:
                return r["code"]
        return ""

    def _ct_set_reason(self, code, reason_code):
        rec = self.count_reconciliation
        if not rec:
            return
        self.ct_reasons[str(code)] = reason_code
        iid = self.ct_row_by_code.get(str(code))
        if iid and self.ct_tree.exists(iid):
            vals = list(self.ct_tree.item(iid, "values"))
            vals[9] = cr.REASON_LABELS.get(reason_code, reason_code)
            self.ct_tree.item(iid, values=vals)
        self._ct_update_apply_state()

    def set_count_reason(self, code, reason):
        self._ct_set_reason(code, reason)

    def _set_reason_selected(self):
        code = self._ct_reason_code_from_combo()
        sel = self.ct_tree.selection()
        if not code or not sel:
            self.ct_status.configure(text="Pick a variance reason and select a variance row first.")
            return
        for iid in sel:
            item_code = self.ct_code_by_row.get(iid)
            if item_code:
                self._ct_set_reason(item_code, code)

    def _set_reason_all(self):
        code = self._ct_reason_code_from_combo()
        rec = self.count_reconciliation
        if not code or not rec:
            self.ct_status.configure(text="Pick a variance reason first.")
            return
        for e in rec.get("entries") or []:
            if e.get("status") == "variance" and abs(float(e.get("variance") or 0)) > 0:
                self._ct_set_reason(str(e.get("code") or ""), code)

    def _ct_update_apply_state(self):
        rec = self.count_reconciliation
        if not rec:
            self.ct_apply_btn.configure(state="disabled"); return
        variance = [e for e in rec.get("entries") or []
                    if e.get("status") == "variance" and abs(float(e.get("variance") or 0)) > 0]
        missing = [e for e in variance if not self.ct_reasons.get(str(e.get("code") or ""))]
        self.ct_apply_btn.configure(state="normal" if variance and not missing else "disabled")
        if variance and missing:
            self.ct_status.configure(text=f"Count reconciliation · {len(missing)} variance reason(s) required")
        elif variance:
            self.ct_status.configure(text="Count reconciliation · ready to apply")

    def reconcile_counts_tab(self, month=None):
        store = BridgeStore(self.store_path)
        try:
            try:
                catalog, scope = self._ct_catalog_scope()
            except Exception as exc:  # noqa: BLE001
                self.log(f"ERROR loading local databases: {exc}")
                self.ct_status.configure(text=str(exc))
                return {"error": str(exc)}
            try:
                rec = cr.reconcile_counts(
                    store, catalog, spoilage_path=self.ct_spoilage_var.get().strip() or None,
                    count_month=month if month is not None else (self.ct_month_var.get().strip() or None),
                    db_slugs=scope, mapping=getattr(self, "mapping", None))
            except Exception as exc:  # noqa: BLE001
                self.log(f"ERROR reconciling counts: {exc}")
                self.ct_status.configure(text=str(exc))
                return {"error": str(exc)}
            self._ct_render_reconciliation(rec, "staged/simulator counts")
            return rec
        finally:
            store.close()

    def load_counts_from_db(self, month=None):
        store = BridgeStore(self.store_path)
        try:
            try:
                staged = cr.stage_counts_from_copos_db(
                    store, self.ct_copos_var.get().strip(),
                    month=month if month is not None else (self.ct_month_var.get().strip() or None))
            except Exception as exc:  # noqa: BLE001
                self.log(f"ERROR loading CoPOS counts: {exc}")
                self.ct_status.configure(text=str(exc))
                return {"error": str(exc)}
            self.ct_month_var.set(staged["count_month"])
            self.log(f"CoPOS simulator counts {staged['count_month']}: {staged['parsed']} row(s)")
        finally:
            store.close()
        return self.reconcile_counts_tab(month=staged["count_month"])

    def import_counts_file(self, path, month=None):
        store = BridgeStore(self.store_path)
        try:
            res = tr.import_counts_file(path, store)
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR importing count file: {exc}")
            self.ct_status.configure(text=str(exc))
            return {"error": str(exc)}
        finally:
            store.close()
        m = month or res.get("count_month") or self.ct_month_var.get().strip() or None
        if m: self.ct_month_var.set(str(m))
        self.log(f"Imported {os.path.basename(path)}: {res.get('parsed', 0)} count row(s), month {m}")
        return self.reconcile_counts_tab(month=m)

    def _import_counts_file_dialog(self):
        path = filedialog.askopenfilename(title="Choose CoPOS count file (INYYYYMM.TXT)",
                                          filetypes=[("CoPOS count files", "IN*.txt *.txt"), ("All files", "*")])
        if path:
            return self.import_counts_file(path)
        return None

    def apply_counts_reconciliation(self, confirm=True):
        rec = self.count_reconciliation or self.reconcile_counts_tab()
        if not rec or rec.get("error"):
            return rec or {"error": "no count reconciliation"}
        variance = [e for e in rec.get("entries") or []
                    if e.get("status") == "variance" and abs(float(e.get("variance") or 0)) > 0]
        missing = [e for e in variance if not self.ct_reasons.get(str(e.get("code") or ""))]
        if missing:
            msg = f"Variance reason required before applying: {len(missing)} row(s)"
            self.log(f"ERROR: {msg}"); self.ct_status.configure(text=msg)
            return {"error": msg}
        for e in rec.get("entries") or []:
            code = str(e.get("code") or "")
            if code in self.ct_reasons:
                e["reason"] = self.ct_reasons[code]
                e["reason_label"] = cr.REASON_LABELS.get(e["reason"], e["reason"])
        if not variance:
            self.ct_status.configure(text="No variance rows to apply — counted quantities match inventory.")
            return {"error": "no variance rows"}
        if confirm and not messagebox.askyesno(
            "Confirm count reconciliation",
            f"Apply reconciled counts {rec.get('count_month', '')}?\n\n"
            f"{len(variance)} variance row(s) will update inventory quantity/shelf/back and align tracked Spoilage lots (date-preserving). Reasons are logged; a backup is saved first."):
            self.log("Count reconciliation apply cancelled.")
            return {"error": "cancelled"}
        store = BridgeStore(self.store_path)
        try:
            try:
                res = cr.apply_count_reconciliation(
                    rec, self.barcode_dir, spoilage_path=self.ct_spoilage_var.get().strip() or None,
                    store=store, actor="CoPOS Bridge Count Reconciliation",
                    mapping=getattr(self, "mapping", None))
            except Exception as exc:  # noqa: BLE001
                self.log(f"ERROR applying counts: {exc}")
                self.ct_status.configure(text=str(exc))
                return {"error": str(exc)}
        finally:
            store.close()
        msg = (f"Applied counts: {res['updated']} inventory row(s) updated, "
               f"{res['spoilage_reconciled']} spoilage lot set(s) reconciled; "
               f"backup {os.path.basename(res.get('backup_dir') or '')}")
        self.log(msg); self.ct_status.configure(text=msg)
        self.reload_export_preview()
        self.reconcile_counts_tab(self.ct_month_var.get().strip() or None)
        return res

    def _apply_counts_reconcile_clicked(self):
        try:
            res = self.apply_counts_reconciliation(confirm=True)
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR applying counts: {exc}"); messagebox.showerror("Count reconciliation failed", str(exc)); return
        if res and "error" not in res:
            messagebox.showinfo("Counts applied",
                                f"Inventory rows updated: {res['updated']}\n"
                                f"Spoilage lots reconciled: {res['spoilage_reconciled']}\n"
                                f"Backup: {res['backup_dir']}")

    def export_count_file(self, path, month=None):
        try:
            catalog = tr.load_local_catalog(self.barcode_dir)
            scope = self.selected_database_slugs()
            built = cr.build_count_export(catalog, db_slugs=scope,
                                          month=month or self.ct_month_var.get().strip() or None)
            out = path if str(path).lower().endswith(".txt") else os.path.join(str(path), built["filename"])
            os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
            with open(out, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(built["text"])
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR exporting counts: {exc}"); self.ct_status.configure(text=str(exc)); return {"error": str(exc)}
        msg = f"Wrote {out}: {built['summary']['rows']} item(s), {built['summary']['units']} unit(s), month {built['month']}"
        self.log(msg); self.ct_status.configure(text=msg)
        return {"file": os.path.abspath(out), **built["summary"], "month": built["month"]}

    def _export_counts_dialog(self):
        default = os.path.join(os.getcwd(), f"IN{self.ct_month_var.get().strip() or date.today().strftime('%Y%m')}.TXT")
        path = filedialog.asksaveasfilename(title="Export CoPOS count file (INYYYYMM.TXT)", initialfile=os.path.basename(default),
                                            defaultextension=".TXT", filetypes=[("CoPOS count files", "IN*.TXT"), ("All files", "*")])
        if path:
            return self.export_count_file(path)

    def refresh_price_sync(self):
        try:
            catalog = tr.load_local_catalog(self.barcode_dir)
            result = ps.build_price_sync(catalog, self.pr_copos_var.get().strip(),
                                         mapping=getattr(self, "mapping", None))
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR price sync: {exc}"); self.pr_status.configure(text=str(exc)); return {"error": str(exc)}
        self.price_sync_result = result
        s = result["summary"]
        msg = (f"Price sync as of {s['today']}: matched {s['matched']}/{s['local_items']}, clean {s['clean']}, "
               f"mismatches {s['mismatch_rows']} (SRP {s['srp_mismatch']}, cost {s['cost_mismatch']}, "
               f"missing {s['missing_price_rows']}), sale expired {s['sale_expired_rows']}, active {s['sale_active_rows']}, "
               f"local-only {s['local_only']}, CoPOS-only {s['copos_only']}")
        self.log(msg); self.pr_status.configure(text=msg)
        self.pr_tree.delete(*self.pr_tree.get_children())
        rows = result.get("rows") or []
        for r in rows:
            def money(v): return "—" if v is None else f"${float(v):.2f}"
            def delta(v): return "—" if v is None else f"{float(v):+.2f}"
            sale = r.get("sale") or {}
            sale_txt = (f"{money(sale.get('sale_price'))} {sale.get('sale_starts', '')}→{sale.get('sale_ends', '')}"
                        f"{' (expired)' if sale.get('sale_expired') else ''}"
                        if sale.get("sale_price") else "—")
            self.pr_tree.insert("", "end", values=(
                r.get("upc", ""), r.get("description", ""), r.get("local_db", "") or "—",
                money(r.get("srp_local")), money(r.get("srp_copos")), delta(r.get("srp_delta")),
                money(r.get("cost_local")), money(r.get("cost_copos")), delta(r.get("cost_delta")),
                ", ".join(r.get("issues") or []) or (r.get("sale_issue") or ""),
                sale_txt, r.get("action", "")))
        self.pr_pull_btn.configure(state="normal" if any(r.get("can_pull_copos") and r.get("drift") for r in rows) else "disabled")
        self.pr_export_btn.configure(state="normal" if any(r.get("can_push_local") and r.get("drift") for r in rows) else "disabled")
        return result

    def pull_prices(self, confirm=True, fields=("srp", "cost")):
        result = self.price_sync_result or self.refresh_price_sync()
        if not result or result.get("error"):
            return result or {"error": "no price audit"}
        if confirm and not messagebox.askyesno(
            "Confirm price pull from CoPOS",
            f"Update local Barcode Inventory SRP/Cost from CoPOS for difference rows ({', '.join(fields)})?\n\n"
            "A backup of touched databases is saved first; only rows with differences are updated."):
            self.log("Price pull cancelled."); return {"error": "cancelled"}
        store = BridgeStore(self.store_path)
        try:
            res = ps.apply_price_sync_to_inventory(
                result, self.barcode_dir, direction="copos_to_inventory",
                fields=fields, store=store, actor="CoPOS Bridge Price Sync",
                mapping=getattr(self, "mapping", None))
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR pulling prices: {exc}"); self.pr_status.configure(text=str(exc)); return {"error": str(exc)}
        finally:
            store.close()
        msg = f"Applied price sync: {res['updated']} inventory row(s) updated ({', '.join(res['fields'])}), backup {os.path.basename(res.get('backup_dir') or '')}"
        self.log(msg); self.pr_status.configure(text=msg)
        self.reload_export_preview()
        self.refresh_price_sync()
        return res

    def _pull_prices_clicked(self):
        try:
            res = self.pull_prices(confirm=True)
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR pulling prices: {exc}"); messagebox.showerror("Price sync failed", str(exc)); return
        if res and "error" not in res:
            messagebox.showinfo("Price sync applied",
                                f"Inventory rows updated: {res['updated']}\nFields: {', '.join(res['fields'])}\n"
                                f"Backup: {res.get('backup_dir') or '—'}")

    def export_price_file(self, path=None, direction="local_to_copos"):
        result = self.price_sync_result or self.refresh_price_sync()
        if not result or result.get("error"):
            return result or {"error": "no price audit"}
        try:
            built = ps.price_push_text(result, direction=direction)
            out = path or os.path.join(os.getcwd(), built["filename"])
            if os.path.isdir(out) or not str(out).lower().endswith(".txt"):
                out = os.path.join(str(out), built["filename"])
            os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
            with open(out, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(built["text"])
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR exporting pricing file: {exc}"); self.pr_status.configure(text=str(exc)); return {"error": str(exc)}
        msg = f"Wrote {out}: {built['summary']['rows']} pricing row(s) ({direction})"
        self.log(msg); self.pr_status.configure(text=msg)
        return {"file": os.path.abspath(out), **built["summary"]}

    def _export_price_dialog(self):
        result = self.price_sync_result or self.refresh_price_sync()
        if not result or result.get("error"):
            return None
        path = filedialog.asksaveasfilename(title="Export CoPOS pricing file (IPTMP###.TXT)", initialfile="IPTMP001.TXT",
                                            defaultextension=".TXT",
                                            filetypes=[("CoPOS pricing files", "IPTMP*.TXT"), ("All files", "*")])
        if path:
            return self.export_price_file(path)

    # ------------------------------------------------------------------ data-quality work inbox
    def _build_work_inbox_tab(self):
        root = self.work_inbox_tab
        cfg = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cfg.pack(fill="x", pady=(8, 6))
        tk.Label(cfg, text="Data-Quality Work Inbox — findings from the 10.10 App ↔ CoPOS catalog audit, Barcode Inventory metadata/duplicates/negative stock, Spoilage Tracker parity/expired lots, Sell-By Risk, expired CoPOS sale windows and shared mapping-registry gaps. Local preview/export here; push findings as idempotent tasks into the shared workflow inbox from the web CoPOS Bridge Work Inbox tab. Barcode Inventory owns real-world counts; CoPOS has no working inventory.",
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left").grid(
            row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(6, 2))
        paths = tk.Frame(cfg, bg=PANEL); paths.grid(row=1, column=0, columnspan=4, sticky="ew", padx=10, pady=2)
        tk.Label(paths, text="CoPOS SQLite:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        self.wi_copos_var = tk.StringVar(value=str(getattr(self, "copos_db", "") or dc.default_copos_db_path()))
        ttk.Entry(paths, textvariable=self.wi_copos_var).pack(side="left", fill="x", expand=True, padx=(4, 10))
        tk.Label(paths, text="Spoilage DB:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        self.wi_spoilage_var = tk.StringVar(value=str(dm.default_spoilage_store_path()))
        ttk.Entry(paths, textvariable=self.wi_spoilage_var).pack(side="left", fill="x", expand=True, padx=(4, 0))
        btns = tk.Frame(cfg, bg=PANEL); btns.grid(row=2, column=0, columnspan=4, sticky="w", padx=10, pady=(2, 4))
        ttk.Button(btns, text="Refresh findings", command=self._refresh_work_inbox_clicked).pack(side="left", padx=2)
        ttk.Button(btns, text="Export JSON…", command=self._export_work_inbox_json_dialog).pack(side="left", padx=2)
        ttk.Button(btns, text="Export CSV…", command=self._export_work_inbox_csv_dialog).pack(side="left", padx=2)
        self.wi_status = tk.Label(btns, text="Work Inbox: not refreshed yet.", bg=PANEL, fg=MUTED, font=(self.ui_font, 9))
        self.wi_status.pack(side="left", padx=10)
        self.wi_summary = tk.Label(cfg, text="", bg=PANEL, fg=INK, font=(self.ui_font, 9), wraplength=1120, justify="left")
        self.wi_summary.grid(row=3, column=0, columnspan=4, sticky="w", padx=10, pady=(0, 4))

        card = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        card.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        cols = ("severity", "kind", "title", "detail", "suggestion", "aisle", "code", "task_type", "source")
        self.wi_tree = ttk.Treeview(card, columns=cols, show="headings", height=16)
        for c, w, txt in (("severity", 70, "Severity"), ("kind", 150, "Kind"), ("title", 240, "Title"),
                          ("detail", 420, "Detail"), ("suggestion", 260, "Suggestion"), ("aisle", 90, "Aisle"),
                          ("code", 120, "Code"), ("task_type", 90, "Task type"), ("source", 170, "Source")):
            self.wi_tree.heading(c, text=txt); self.wi_tree.column(c, width=w, anchor="w")
        ysb = ttk.Scrollbar(card, orient="vertical", command=self.wi_tree.yview)
        self.wi_tree.configure(yscrollcommand=ysb.set)
        self.wi_tree.pack(side="left", fill="both", expand=True)
        ysb.pack(side="right", fill="y")
        self.wi_result = None

    def refresh_work_inbox(self, catalog=None, copos_db=None, spoilage_path=None, mapping=None, today=None):
        catalog = catalog if catalog is not None else tr.load_local_catalog(self.barcode_dir)
        copos_db = copos_db or self.wi_copos_var.get().strip() or getattr(self, "copos_db", "")
        spoilage_path = spoilage_path if spoilage_path is not None else self.wi_spoilage_var.get().strip()
        mapping = mapping if mapping is not None else getattr(self, "mapping", None)
        self.wi_result = dq.build_from_sources(
            catalog, copos_db, spoilage_path or None, today=today, limit=500, mapping=mapping)
        self.render_work_inbox()
        self.wi_status.configure(text=f"Local preview only — {len(self.wi_result.get('findings') or [])} finding(s); push tasks in the web Work Inbox.")
        self.log(f"Work Inbox findings refreshed: {self.wi_result.get('summary', {}).get('total', 0)} finding(s)")
        return self.wi_result

    def render_work_inbox(self):
        result = self.wi_result or {"findings": [], "summary": {}}
        s = result.get("summary") or {}
        sev = s.get("by_severity") or {}
        self.wi_summary.configure(
            text=f"{s.get('total', 0)} finding(s)" + (f" (truncated from {s.get('total_before_limit')})" if s.get("truncated") else "") +
            f" · urgent {sev.get('urgent', 0)} · high {sev.get('high', 0)} · medium {sev.get('medium', 0)} · low {sev.get('low', 0)}"
            f" · generated {result.get('generated_at', '')}")
        self.wi_tree.delete(*self.wi_tree.get_children())
        for f in result.get("findings") or []:
            self.wi_tree.insert("", "end", values=(
                f.get("severity"), f.get("kind"), f.get("title"), f.get("detail"), f.get("suggestion"),
                f.get("db_slug"), f.get("upc") or f.get("item_code"), f.get("task_type"),
                f"{f.get('source_system', '')} / {f.get('source_ref', '')}"))
        return result.get("findings") or []

    def _refresh_work_inbox_clicked(self):
        try:
            self.refresh_work_inbox()
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR refreshing Work Inbox: {exc}")
            self.wi_status.configure(text=str(exc))

    def export_work_inbox_json(self, path=None):
        if self.wi_result is None:
            self.refresh_work_inbox()
        out = path or os.path.join(os.getcwd(), "data-quality-work-inbox.json")
        info = dq.export_findings_json(self.wi_result, out)
        self.wi_status.configure(text=f"Wrote work inbox JSON {info['file']} ({info['findings']} finding(s))")
        self.log(self.wi_status.cget("text"))
        return info

    def _export_work_inbox_json_dialog(self):
        path = filedialog.asksaveasfilename(title="Export work inbox JSON", initialfile="data-quality-work-inbox.json",
                                            defaultextension=".json", filetypes=[("JSON files", "*.json"), ("All files", "*")])
        if path:
            return self.export_work_inbox_json(path)

    def export_work_inbox_csv(self, path=None):
        if self.wi_result is None:
            self.refresh_work_inbox()
        out = path or os.path.join(os.getcwd(), "data-quality-work-inbox.csv")
        info = dq.export_findings_csv(self.wi_result, out)
        self.wi_status.configure(text=f"Wrote work inbox CSV {info['file']} ({info['findings']} finding(s))")
        self.log(self.wi_status.cget("text"))
        return info

    def _export_work_inbox_csv_dialog(self):
        path = filedialog.asksaveasfilename(title="Export work inbox CSV", initialfile="data-quality-work-inbox.csv",
                                            defaultextension=".csv", filetypes=[("CSV files", "*.csv"), ("All files", "*")])
        if path:
            return self.export_work_inbox_csv(path)

    # ------------------------------------------------------------------ unified ops ledger (local preview)
    def _build_ops_ledger_tab(self):
        root = self.ops_ledger_tab
        cfg = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cfg.pack(fill="x", pady=(8, 6))
        tk.Label(cfg, text="Unified Operations Ledger — one chronological, idempotent audit trail across the suite. The full cross-system ledger (inventory/spoilage/bridge/CoPOS/price/movement/workflow/inbox/registry) is in the web CoPOS Bridge → Ops Ledger tab via /api/ops-ledger (sync existing logs, filters, CSV/JSON export, /api/ops-ledger/record). This desktop tab previews the local bridge staging audit_log (export/import apply, daily movement, counts reconciliation, price sync, amend) with filters and JSON/CSV export. Barcode Inventory owns real-world counts; CoPOS has no working inventory.",
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left").grid(
            row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(6, 2))
        row = tk.Frame(cfg, bg=PANEL); row.grid(row=1, column=0, columnspan=4, sticky="w", padx=10, pady=(2, 4))
        tk.Label(row, text="Category", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 4))
        self.ol_category_var = tk.StringVar(value="all")
        cat_combo = ttk.Combobox(row, textvariable=self.ol_category_var, width=12, state="readonly",
                                 values=["all", "bridge", "pricing", "counts", "movement", "copos", "other"])
        cat_combo.pack(side="left", padx=(0, 8))
        cat_combo.bind("<<ComboboxSelected>>", lambda _e: self._ops_filter_changed())
        tk.Label(row, text="Search", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 4))
        self.ol_search_var = tk.StringVar(value="")
        search = ttk.Entry(row, textvariable=self.ol_search_var, width=24); search.pack(side="left", padx=(0, 8))
        search.bind("<Return>", lambda _e: self._ops_filter_changed())
        ttk.Button(row, text="Refresh", command=lambda: self._refresh_ops_ledger()).pack(side="left", padx=2)
        ttk.Button(row, text="Export JSON…", command=self._export_ops_ledger_json_dialog).pack(side="left", padx=2)
        ttk.Button(row, text="Export CSV…", command=self._export_ops_ledger_csv_dialog).pack(side="left", padx=2)
        self.ol_status = tk.Label(row, text="Ops Ledger: not refreshed yet.", bg=PANEL, fg=MUTED, font=(self.ui_font, 9))
        self.ol_status.pack(side="left", padx=10)
        self.ol_summary = tk.Label(cfg, text="", bg=PANEL, fg=INK, font=(self.ui_font, 9), wraplength=1120, justify="left")
        self.ol_summary.grid(row=2, column=0, columnspan=4, sticky="w", padx=10, pady=(0, 4))

        card = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        card.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        cols = ("when", "category", "action", "target", "detail", "source_ref")
        self.ol_tree = ttk.Treeview(card, columns=cols, show="headings", height=16)
        for c, w, txt in (("when", 150, "When"), ("category", 90, "Category"), ("action", 170, "Action"),
                          ("target", 180, "Target / entity"), ("detail", 520, "Detail"), ("source_ref", 170, "Source ref")):
            self.ol_tree.heading(c, text=txt); self.ol_tree.column(c, width=w, anchor="w")
        ysb = ttk.Scrollbar(card, orient="vertical", command=self.ol_tree.yview)
        self.ol_tree.configure(yscrollcommand=ysb.set)
        self.ol_tree.pack(side="left", fill="both", expand=True)
        ysb.pack(side="right", fill="y")
        self.ol_result = None

    def refresh_ops_ledger(self, store_path=None, category=None, search=None):
        store = BridgeStore(store_path or self.store_path)
        try:
            result = ol.build_local_ledger(
                store, limit=500,
                category=category if category is not None else self.ol_category_var.get(),
                search=search if search is not None else self.ol_search_var.get())
        finally:
            store.close()
        self.ol_result = result
        self.render_ops_ledger()
        self.ol_status.configure(text="Local desktop preview — full cross-system ledger is in the web Ops Ledger tab.")
        self.log(f"Ops Ledger refreshed: {result['summary']['total']} local event(s)")
        return result

    def _refresh_ops_ledger(self):
        try:
            self.refresh_ops_ledger()
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR refreshing Ops Ledger: {exc}")
            self.ol_status.configure(text=str(exc))

    def _ops_filter_changed(self):
        if self.ol_result is not None:
            self._refresh_ops_ledger()

    def render_ops_ledger(self):
        result = self.ol_result or {"entries": [], "summary": {}}
        s = result.get("summary") or {}
        self.ol_summary.configure(
            text=f"{s.get('total', 0)} event(s) · categories: " +
            (", ".join(f"{k}={v}" for k, v in (s.get("by_category") or {}).items()) or "none") +
            f" · earliest {s.get('earliest', '') or '—'} · latest {s.get('latest', '') or '—'}")
        self.ol_tree.delete(*self.ol_tree.get_children())
        for e in result.get("entries") or []:
            self.ol_tree.insert("", "end", values=(e.get("occurred_at"), e.get("category"), e.get("action"),
                                                   e.get("entity_key"), e.get("detail"), e.get("source_ref")))
        return result.get("entries") or []

    def export_ops_ledger_json(self, path=None):
        if self.ol_result is None:
            self.refresh_ops_ledger()
        out = path or os.path.join(os.getcwd(), "ops-ledger-desktop.json")
        info = ol.export_ledger_json(self.ol_result, out)
        self.ol_status.configure(text=f"Wrote ops ledger JSON {info['file']} ({info['entries']} event(s))")
        self.log(self.ol_status.cget("text"))
        return info

    def _export_ops_ledger_json_dialog(self):
        path = filedialog.asksaveasfilename(title="Export ops ledger JSON", initialfile="ops-ledger-desktop.json",
                                            defaultextension=".json", filetypes=[("JSON files", "*.json"), ("All files", "*")])
        if path:
            return self.export_ops_ledger_json(path)

    def export_ops_ledger_csv(self, path=None):
        if self.ol_result is None:
            self.refresh_ops_ledger()
        out = path or os.path.join(os.getcwd(), "ops-ledger-desktop.csv")
        info = ol.export_ledger_csv(self.ol_result, out)
        self.ol_status.configure(text=f"Wrote ops ledger CSV {info['file']} ({info['entries']} event(s))")
        self.log(self.ol_status.cget("text"))
        return info

    def _export_ops_ledger_csv_dialog(self):
        path = filedialog.asksaveasfilename(title="Export ops ledger CSV", initialfile="ops-ledger-desktop.csv",
                                            defaultextension=".csv", filetypes=[("CSV files", "*.csv"), ("All files", "*")])
        if path:
            return self.export_ops_ledger_csv(path)

    # ------------------------------------------------------------------ scenario lab (read-only local preview)
    def _build_scenario_lab_tab(self):
        root = self.scenario_lab_tab
        cfg = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cfg.pack(fill="x", pady=(8, 6))
        tk.Label(cfg, text="Scenario Lab — read-only what-if projections combining Barcode Inventory stock, Spoilage Tracker lots/expiries, CoPOS sales velocity/prices and shared PLU aliases. Preview/export NEVER changes inventory quantities, Spoilage lots, CoPOS items, prices, movement or batches. This desktop tab previews/exports locally; saved shared scenarios and team compare live in the web CoPOS Bridge → Scenario Lab tab (migration 0028). CoPOS has no working inventory — it supplies sales velocity/prices only.",
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left").grid(
            row=0, column=0, columnspan=6, sticky="w", padx=10, pady=(6, 2))
        paths = tk.Frame(cfg, bg=PANEL); paths.grid(row=1, column=0, columnspan=6, sticky="ew", padx=10, pady=2)
        tk.Label(paths, text="CoPOS SQLite:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        self.sc_copos_var = tk.StringVar(value=str(getattr(self, "copos_db", "") or dc.default_copos_db_path()))
        ttk.Entry(paths, textvariable=self.sc_copos_var).pack(side="left", fill="x", expand=True, padx=(4, 8))
        tk.Label(paths, text="Spoilage DB:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        self.sc_spoilage_var = tk.StringVar(value=str(dm.default_spoilage_store_path()))
        ttk.Entry(paths, textvariable=self.sc_spoilage_var).pack(side="left", fill="x", expand=True, padx=(4, 0))
        row = tk.Frame(cfg, bg=PANEL); row.grid(row=2, column=0, columnspan=6, sticky="w", padx=10, pady=(2, 2))
        def addf(label, default, width=6):
            tk.Label(row, text=label, bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 2))
            var = tk.StringVar(value=str(default)); ttk.Entry(row, textvariable=var, width=width).pack(side="left", padx=(0, 6))
            return var
        self.sc_horizon_var = addf("Horizon d", 14)
        self.sc_demand_var = addf("Demand %", 0)
        self.sc_price_var = addf("SRP %", 0)
        self.sc_cost_var = addf("Cost %", 0)
        self.sc_shrink_var = addf("Shrink %", 0)
        tk.Label(row, text="Category", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 2))
        self.sc_category_var = tk.StringVar(value=""); ttk.Entry(row, textvariable=self.sc_category_var, width=12).pack(side="left", padx=(0, 6))
        tk.Label(row, text="Aisles", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 2))
        self.sc_aisles_var = tk.StringVar(value=""); ttk.Entry(row, textvariable=self.sc_aisles_var, width=14).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="▶ Preview scenario", command=self._preview_scenario_clicked).pack(side="left", padx=2)
        ttk.Button(row, text="Export JSON…", command=self._export_scenario_json_dialog).pack(side="left", padx=2)
        ttk.Button(row, text="Export CSV…", command=self._export_scenario_csv_dialog).pack(side="left", padx=2)
        self.sc_status = tk.Label(row, text="Scenario Lab: set levers and click Preview.", bg=PANEL, fg=MUTED, font=(self.ui_font, 9))
        self.sc_status.pack(side="left", padx=8)
        self.sc_meta = tk.Label(cfg, text="", bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left")
        self.sc_meta.grid(row=3, column=0, columnspan=6, sticky="w", padx=10, pady=(2, 2))
        self.sc_summary = tk.Label(cfg, text="", bg=PANEL, fg=INK, font=(self.ui_font, 9), wraplength=1120, justify="left")
        self.sc_summary.grid(row=4, column=0, columnspan=6, sticky="w", padx=10, pady=(0, 4))

        cmp = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cmp.pack(fill="x", padx=14, pady=(0, 4))
        self.sc_compare_tree = ttk.Treeview(cmp, columns=("metric", "base", "scen", "delta", "pct"), show="headings", height=6)
        for c, w, txt in (("metric", 150, "Metric"), ("base", 150, "Baseline"), ("scen", 150, "Scenario"),
                          ("delta", 130, "Δ"), ("pct", 90, "Δ %")):
            self.sc_compare_tree.heading(c, text=txt); self.sc_compare_tree.column(c, width=w, anchor="w")
        self.sc_compare_tree.pack(fill="x", padx=6, pady=4)

        hi = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        hi.pack(fill="x", padx=14, pady=(0, 4))
        self.sc_highlights = tk.Label(hi, text="", bg=PANEL, fg=INK, font=(self.ui_font, 9),
                                     wraplength=1120, justify="left", anchor="w")
        self.sc_highlights.pack(fill="x", padx=8, pady=4)

        card = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        card.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        cols = ("item", "upc", "aisle", "category", "on_hand", "rate", "units", "revenue", "gross",
                "spoilage", "stockout", "reorder", "ending", "srp", "expiry")
        self.sc_tree = ttk.Treeview(card, columns=cols, show="headings", height=12)
        for c, w, txt in (("item", 210, "Item"), ("upc", 110, "UPC"), ("aisle", 80, "Aisle"),
                          ("category", 100, "Category"), ("on_hand", 65, "On hand"), ("rate", 60, "Rate/d"),
                          ("units", 90, "Units B→S"), ("revenue", 150, "Revenue B→S"), ("gross", 150, "Gross B→S"),
                          ("spoilage", 80, "Spoilage B→S"), ("stockout", 70, "Stockout"), ("reorder", 70, "Reorder"),
                          ("ending", 65, "Ending"), ("srp", 110, "SRP B→S"), ("expiry", 90, "Expiry")):
            self.sc_tree.heading(c, text=txt); self.sc_tree.column(c, width=w, anchor="w")
        xs = ttk.Scrollbar(card, orient="horizontal", command=self.sc_tree.xview)
        ysb = ttk.Scrollbar(card, orient="vertical", command=self.sc_tree.yview)
        self.sc_tree.configure(xscrollcommand=xs.set, yscrollcommand=ysb.set)
        self.sc_tree.pack(side="left", fill="both", expand=True)
        ysb.pack(side="right", fill="y"); xs.pack(side="bottom", fill="x")
        self.sc_projection = None

    def scenario_params_from_fields(self):
        def f(var, default=0.0):
            txt = (var.get() or "").strip()
            try:
                return float(txt) if txt else default
            except ValueError:
                return default
        aisles = [x.strip().lower() for x in (self.sc_aisles_var.get() or "").split(",") if x.strip()]
        return sl.normalize_params({
            "horizon_days": f(self.sc_horizon_var, 14), "demand_change_pct": f(self.sc_demand_var, 0),
            "price_change_pct": f(self.sc_price_var, 0), "cost_change_pct": f(self.sc_cost_var, 0),
            "shrink_change_pct": f(self.sc_shrink_var, 0),
            "category": (self.sc_category_var.get() or "").strip(), "db_slugs": aisles,
        })

    def preview_scenario(self, catalog=None, copos_db=None, spoilage_path=None, mapping=None,
                         params=None, today=None, limit=120):
        catalog = catalog if catalog is not None else tr.load_local_catalog(self.barcode_dir)
        copos_db = copos_db or self.sc_copos_var.get().strip() or getattr(self, "copos_db", "")
        spoilage_path = spoilage_path if spoilage_path is not None else self.sc_spoilage_var.get().strip()
        mapping = mapping if mapping is not None else getattr(self, "mapping", None)
        p = sl.normalize_params(params if params is not None else self.scenario_params_from_fields())
        self.sc_projection = sl.build_from_sources(
            catalog, copos_db, spoilage_path or None, params=p, today=today, limit=limit, mapping=mapping)
        self.render_scenario()
        self.log(f"Scenario Lab preview: {self.sc_projection['params_text']} — Δ gross ${self.sc_projection['delta']['gross_profit']:+.2f} (read-only)")
        return self.sc_projection

    def _preview_scenario_clicked(self):
        try:
            self.preview_scenario()
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR Scenario Lab preview: {exc}")
            self.sc_status.configure(text=str(exc))

    def render_scenario(self):
        p = self.sc_projection or {}
        b = p.get("baseline") or {}; s = p.get("scenario") or {}; d = p.get("delta") or {}
        self.sc_meta.configure(text=f"{p.get('params_text', '')} · {p.get('assumptions', '')}")
        self.sc_summary.configure(
            text=f"Baseline: rev ${b.get('revenue', 0):,.2f} · gross ${b.get('gross_profit', 0):,.2f} ({b.get('margin_pct', 0)}%) · "
                 f"spoilage {b.get('spoilage_units', 0)} u · stockout {b.get('stockout_units', 0)} u   →   "
                 f"Scenario: rev ${s.get('revenue', 0):,.2f} · gross ${s.get('gross_profit', 0):,.2f} ({s.get('margin_pct', 0)}%) · "
                 f"spoilage {s.get('spoilage_units', 0)} u · stockout {s.get('stockout_units', 0)} u · reorder {s.get('reorder_units', 0)} u   "
                 f"| Δ gross ${d.get('gross_profit', 0):+,.2f} · Δ rev ${d.get('revenue', 0):+,.2f} · Δ spoilage {d.get('spoilage_units', 0):+g} u "
                 f"({p.get('rows_total', 0)} item(s))")
        self.sc_status.configure(text="Read-only local preview; saved shared scenarios live in the web Scenario Lab tab.")
        metrics = [("Units", "units", ""), ("Revenue", "revenue", "$"), ("COGS", "cogs", "$"),
                   ("Gross profit", "gross_profit", "$"), ("Margin %", "margin_pct", "ppt"),
                   ("Spoilage units", "spoilage_units", "u"), ("Spoilage cost value", "spoilage_cost_value", "$"),
                   ("Stockout units", "stockout_units", "u"), ("Ending stock", "ending_stock", "u"),
                   ("Reorder units", "reorder_units", "u")]
        self.sc_compare_tree.delete(*self.sc_compare_tree.get_children())
        for label_, key, unit in metrics:
            bv, sv, dv = b.get(key, 0) or 0, s.get(key, 0) or 0, d.get(key, 0) or 0
            fmt = (lambda v: f"${float(v):.2f}") if unit == "$" else ((lambda v: f"{float(v):.1f}%") if unit == "ppt" else (lambda v: f"{float(v):g}"))
            pct = d.get(f"{key}_pct")
            self.sc_compare_tree.insert("", "end", values=(label_, fmt(bv), fmt(sv), f"{float(dv):+g}",
                                                           "—" if pct is None else f"{float(pct):+g}%"))
        h = p.get("highlights") or {}
        lines = []
        for title, key, metric in (
            ("Profit up", "profit_up", lambda r: f"ΔGP ${r['delta_gross_profit']:+.2f}"),
            ("Profit down", "profit_down", lambda r: f"ΔGP ${r['delta_gross_profit']:+.2f}"),
            ("Spoilage risk", "spoilage_risks", lambda r: f"{r['scenario_spoilage']} u / ${r['scenario_spoilage'] * r['scenario_cost']:.2f}"),
            ("Stockout risk", "stockout_risks", lambda r: f"{r['stockout_units']} u short"),
            ("Reorder", "reorder", lambda r: f"order {r['reorder_qty']} u"),
        ):
            for r in (h.get(key) or [])[:5]:
                lines.append(f"{title}: {r['description'][:55]} · {r.get('db_slug') or '—'} · {metric(r)}")
        self.sc_highlights.configure(text="\n".join(lines) if lines else "No highlighted action candidates for this scenario.")
        self.sc_tree.delete(*self.sc_tree.get_children())
        for r in p.get("rows") or []:
            self.sc_tree.insert("", "end", values=(
                r.get("description", ""), r.get("upc", ""), r.get("db_slug", ""), r.get("category", ""),
                r.get("on_hand"), r.get("daily_rate"), f"{r.get('baseline_units')} → {r.get('scenario_units')}",
                f"${r.get('baseline_revenue', 0):.2f} → ${r.get('scenario_revenue', 0):.2f}",
                f"${r.get('baseline_gross_profit', 0):.2f} → ${r.get('scenario_gross_profit', 0):.2f}",
                f"{r.get('baseline_spoilage')} → {r.get('scenario_spoilage')}",
                r.get("stockout_units"), r.get("reorder_qty"), r.get("ending_stock"),
                f"${r.get('srp', 0):.2f} → ${r.get('scenario_srp', 0):.2f}", r.get("earliest_expiry", "")))
        return p

    def export_scenario_json(self, path=None):
        if self.sc_projection is None:
            self.preview_scenario()
        out = path or os.path.join(os.getcwd(), "scenario-lab-projection.json")
        info = sl.export_projection_json(self.sc_projection, out)
        self.sc_status.configure(text=f"Wrote scenario projection JSON {info['file']} ({info['rows']} row(s))")
        self.log(self.sc_status.cget("text"))
        return info

    def _export_scenario_json_dialog(self):
        path = filedialog.asksaveasfilename(title="Export scenario projection JSON", initialfile="scenario-lab-projection.json",
                                            defaultextension=".json", filetypes=[("JSON files", "*.json"), ("All files", "*")])
        if path:
            return self.export_scenario_json(path)

    def export_scenario_csv(self, path=None):
        if self.sc_projection is None:
            self.preview_scenario()
        out = path or os.path.join(os.getcwd(), "scenario-lab-rows.csv")
        info = sl.export_rows_csv(self.sc_projection, out)
        self.sc_status.configure(text=f"Wrote scenario rows CSV {info['file']} ({info['rows']} row(s))")
        self.log(self.sc_status.cget("text"))
        return info

    def _export_scenario_csv_dialog(self):
        path = filedialog.asksaveasfilename(title="Export scenario rows CSV", initialfile="scenario-lab-rows.csv",
                                            defaultextension=".csv", filetypes=[("CSV files", "*.csv"), ("All files", "*")])
        if path:
            return self.export_scenario_csv(path)

    # ------------------------------------------------------------------ replenishment & par suggestions
    def _build_replenish_tab(self):
        root = self.replenish_tab
        cfg = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cfg.pack(fill="x", pady=(8, 6))
        tk.Label(cfg, text="Replenishment & Par Suggestions — read-only recommendations combining Barcode Inventory stock, Spoilage Tracker lots/expiries, and CoPOS sales/movement velocity and prices (via copos bridge/simulator) plus shared PLU aliases. Without velocity it uses explicit inventory-only fallback thresholds (par 6u / floor 2u, low confidence). Suggestions NEVER change stock, orders, prices, CoPOS data or batches; review/export per vendor. Negative stock is flagged count-first. CoPOS has no working inventory; Barcode Inventory owns real-world counts. Shared multi-user replenishment UI lives in web CoPOS Bridge → Replenish tab.",
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left").grid(
            row=0, column=0, columnspan=8, sticky="w", padx=10, pady=(6, 2))
        paths = tk.Frame(cfg, bg=PANEL); paths.grid(row=1, column=0, columnspan=8, sticky="ew", padx=10, pady=2)
        tk.Label(paths, text="CoPOS SQLite:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        self.rp_copos_var = tk.StringVar(value=str(getattr(self, "copos_db", "") or dc.default_copos_db_path()))
        ttk.Entry(paths, textvariable=self.rp_copos_var).pack(side="left", fill="x", expand=True, padx=(4, 8))
        tk.Label(paths, text="Spoilage DB:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        self.rp_spoilage_var = tk.StringVar(value=str(dm.default_spoilage_store_path()))
        ttk.Entry(paths, textvariable=self.rp_spoilage_var).pack(side="left", fill="x", expand=True, padx=(4, 0))
        row = tk.Frame(cfg, bg=PANEL); row.grid(row=2, column=0, columnspan=8, sticky="w", padx=10, pady=(2, 2))
        def addf(label, default, width=5):
            tk.Label(row, text=label, bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 2))
            var = tk.StringVar(value=str(default)); ttk.Entry(row, textvariable=var, width=width).pack(side="left", padx=(0, 5))
            return var
        self.rp_lead_var = addf("Lead d", 3)
        self.rp_safety_var = addf("Safety d", 3)
        self.rp_par_var = addf("Par days", 10)
        self.rp_fb_par_var = addf("FB par", 6)
        self.rp_fb_floor_var = addf("FB floor", 2)
        tk.Label(row, text="Category", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 2))
        self.rp_category_var = tk.StringVar(value=""); ttk.Entry(row, textvariable=self.rp_category_var, width=10).pack(side="left", padx=(0, 5))
        tk.Label(row, text="Vendor", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 2))
        self.rp_vendor_var = tk.StringVar(value=""); ttk.Entry(row, textvariable=self.rp_vendor_var, width=11).pack(side="left", padx=(0, 5))
        tk.Label(row, text="Aisles", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 2))
        self.rp_aisles_var = tk.StringVar(value=""); ttk.Entry(row, textvariable=self.rp_aisles_var, width=11).pack(side="left", padx=(0, 5))
        ttk.Button(row, text="↻ Suggest replenishment", command=self._preview_replenish_clicked).pack(side="left", padx=2)
        ttk.Button(row, text="Export JSON…", command=self._export_replenish_json_dialog).pack(side="left", padx=2)
        ttk.Button(row, text="Export CSV…", command=self._export_replenish_csv_dialog).pack(side="left", padx=2)
        self.rp_status = tk.Label(cfg, text="Replenish: set parameters and click Suggest.", bg=PANEL, fg=MUTED, font=(self.ui_font, 9))
        self.rp_status.grid(row=3, column=0, columnspan=8, sticky="w", padx=10, pady=(0, 2))
        self.rp_summary = tk.Label(cfg, text="", bg=PANEL, fg=INK, font=(self.ui_font, 9), wraplength=1120, justify="left")
        self.rp_summary.grid(row=4, column=0, columnspan=8, sticky="w", padx=10, pady=(0, 2))
        self.rp_meta = tk.Label(cfg, text="", bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left")
        self.rp_meta.grid(row=5, column=0, columnspan=8, sticky="w", padx=10, pady=(0, 4))

        vend = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        vend.pack(fill="x", padx=14, pady=(0, 4))
        self.rp_vendor_tree = ttk.Treeview(vend, columns=("vendor", "lines", "units", "cost", "items"), show="headings", height=4)
        for c, w, txt in (("vendor", 260, "Vendor"), ("lines", 90, "Order lines"), ("units", 90, "Order units"),
                          ("cost", 110, "Est cost"), ("items", 80, "Items")):
            self.rp_vendor_tree.heading(c, text=txt); self.rp_vendor_tree.column(c, width=w, anchor="w")
        self.rp_vendor_tree.pack(fill="x", padx=6, pady=4)

        card = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        card.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        cols = ("status", "priority", "item", "upc", "vendor", "aisle", "category", "on_hand", "usable",
                "spoil", "expiry", "rate", "source", "conf", "rop", "par", "proj", "order", "cost", "action", "reasons")
        self.rp_tree = ttk.Treeview(card, columns=cols, show="headings", height=14)
        headers = (("status", 85, "Status"), ("priority", 65, "Priority"), ("item", 200, "Item"),
                   ("upc", 105, "UPC"), ("vendor", 100, "Vendor"), ("aisle", 75, "Aisle"),
                   ("category", 90, "Category"), ("on_hand", 55, "On hand"), ("usable", 55, "Usable"),
                   ("spoil", 90, "Spoilage risk"), ("expiry", 85, "Expiry"), ("rate", 60, "Rate/d"),
                   ("source", 150, "Velocity source"), ("conf", 55, "Conf"), ("rop", 50, "ROP"),
                   ("par", 55, "Par"), ("proj", 65, "Proj deliv"), ("order", 65, "Order"),
                   ("cost", 80, "Est cost"), ("action", 240, "Action"), ("reasons", 170, "Reasons"))
        for c, w, txt in headers:
            self.rp_tree.heading(c, text=txt); self.rp_tree.column(c, width=w, anchor="w")
        xs = ttk.Scrollbar(card, orient="horizontal", command=self.rp_tree.xview)
        ysb = ttk.Scrollbar(card, orient="vertical", command=self.rp_tree.yview)
        self.rp_tree.configure(xscrollcommand=xs.set, yscrollcommand=ysb.set)
        self.rp_tree.pack(side="left", fill="both", expand=True)
        ysb.pack(side="right", fill="y"); xs.pack(side="bottom", fill="x")
        self.rp_result = None

    def replenish_params_from_fields(self):
        def f(var, default=0.0):
            txt = (var.get() or "").strip()
            try:
                return float(txt) if txt else default
            except ValueError:
                return default
        aisles = [x.strip().lower() for x in (self.rp_aisles_var.get() or "").split(",") if x.strip()]
        return rp.normalize_params({
            "lead_days": f(self.rp_lead_var, 3), "safety_days": f(self.rp_safety_var, 3),
            "par_days": f(self.rp_par_var, 10), "fallback_par_units": f(self.rp_fb_par_var, 6),
            "fallback_reorder_floor": f(self.rp_fb_floor_var, 2),
            "category": (self.rp_category_var.get() or "").strip(),
            "vendor": (self.rp_vendor_var.get() or "").strip(), "db_slugs": aisles,
        })

    def preview_replenishment(self, catalog=None, copos_db=None, spoilage_path=None, mapping=None,
                              params=None, today=None, limit=300, store=None):
        catalog = catalog if catalog is not None else tr.load_local_catalog(self.barcode_dir)
        copos_db = copos_db or self.rp_copos_var.get().strip() or getattr(self, "copos_db", "")
        spoilage_path = spoilage_path if spoilage_path is not None else self.rp_spoilage_var.get().strip()
        mapping = mapping if mapping is not None else getattr(self, "mapping", None)
        p = rp.normalize_params(params if params is not None else self.replenish_params_from_fields())
        opened = None
        if store is None:
            try:
                if os.path.isfile(self.store_path):
                    opened = BridgeStore(self.store_path)
                    store = opened
            except Exception:
                store = None
        try:
            self.rp_result = rp.build_from_sources(
                catalog, copos_db, spoilage_path or None, params=p, today=today,
                limit=limit, mapping=mapping, store=store)
        finally:
            if opened is not None:
                opened.close()
        self.render_replenishment()
        s = self.rp_result["summary"]
        self.log(f"Replenishment suggestions: {self.rp_result['params_text']} — {s['order_lines']} order line(s), "
                 f"{s['order_units']} unit(s), ${s['estimated_order_cost']:.2f} est (read-only)")
        return self.rp_result

    def _preview_replenish_clicked(self):
        try:
            self.preview_replenishment()
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR replenishment: {exc}")
            self.rp_status.configure(text=str(exc))

    def render_replenishment(self):
        res = self.rp_result or {}
        s = res.get("summary") or {}; st = s.get("by_status") or {}
        self.rp_status.configure(text="Read-only suggestions — no live data changed; shared web Replenish tab matches this logic.")
        self.rp_summary.configure(
            text=f"Order lines {s.get('order_lines', 0)} · order units {s.get('order_units', 0)} · "
                 f"est cost ${float(s.get('estimated_order_cost', 0)):,.2f} · vendors to order {s.get('vendors_with_orders', 0)} · "
                 f"urgent {s.get('by_priority', {}).get('urgent', 0)} / high {s.get('by_priority', {}).get('high', 0)} · "
                 f"order now {st.get('order_now', 0)} · count first {st.get('count_first', 0)} · watch {st.get('watch', 0)} · "
                 f"no-order/overstock {(st.get('no_order', 0) + st.get('overstock', 0))} · "
                 f"inventory-only fallback {(s.get('by_velocity_source') or {}).get('inventory_only_fallback', 0)} · "
                 f"items {s.get('items_in_scope', 0)}")
        self.rp_meta.configure(text=f"Model {res.get('model_version', 'par-v1')} · {res.get('params_text', '')} · {res.get('assumptions', '')}")
        self.rp_vendor_tree.delete(*self.rp_vendor_tree.get_children())
        for v in res.get("vendors") or []:
            if v.get("order_lines"):
                self.rp_vendor_tree.insert("", "end", values=(v["name"], v["order_lines"], v["suggested_order"],
                                                             f"${float(v['estimated_cost']):.2f}", v["items"]))
        self.rp_tree.delete(*self.rp_tree.get_children())
        for r in res.get("rows") or []:
            self.rp_tree.insert("", "end", values=(
                r.get("status"), r.get("priority"), r.get("description"), r.get("upc"), r.get("vendor"),
                r.get("db_slug"), r.get("category"), r.get("on_hand"), r.get("usable_stock"),
                r.get("spoilage_risk"), r.get("earliest_expiry") or "", r.get("daily_rate"),
                r.get("velocity_source"), r.get("confidence"), r.get("reorder_point"), r.get("par_suggestion"),
                r.get("projected_stock_at_delivery"), r.get("suggested_order"),
                f"${float(r.get('estimated_order_cost', 0)):.2f}", r.get("action"),
                ", ".join(r.get("reasons") or [])))
        return res.get("rows") or []

    def export_replenish_json(self, path=None):
        if self.rp_result is None:
            self.preview_replenishment()
        out = path or os.path.join(os.getcwd(), "replenishment-suggestions.json")
        info = rp.export_replenishment_json(self.rp_result, out)
        self.rp_status.configure(text=f"Wrote replenishment JSON {info['file']} ({info['rows']} row(s))")
        self.log(self.rp_status.cget("text"))
        return info

    def _export_replenish_json_dialog(self):
        path = filedialog.asksaveasfilename(title="Export replenishment JSON", initialfile="replenishment-suggestions.json",
                                            defaultextension=".json", filetypes=[("JSON files", "*.json"), ("All files", "*")])
        if path:
            return self.export_replenish_json(path)

    def export_replenish_csv(self, path=None):
        if self.rp_result is None:
            self.preview_replenishment()
        out = path or os.path.join(os.getcwd(), "replenishment-suggestions.csv")
        info = rp.export_replenishment_csv(self.rp_result, out)
        self.rp_status.configure(text=f"Wrote replenishment CSV {info['file']} ({info['rows']} row(s))")
        self.log(self.rp_status.cget("text"))
        return info

    def _export_replenish_csv_dialog(self):
        path = filedialog.asksaveasfilename(title="Export replenishment CSV", initialfile="replenishment-suggestions.csv",
                                            defaultextension=".csv", filetypes=[("CSV files", "*.csv"), ("All files", "*")])
        if path:
            return self.export_replenish_csv(path)

    # ------------------------------------------------------------------ analytics dashboard (read-only local preview)
    def _build_analytics_tab(self):
        root = self.analytics_tab
        cfg = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cfg.pack(fill="x", pady=(8, 6))
        tk.Label(cfg, text="Analytics Dashboard — read-only analytics-v1 mirror combining Barcode Inventory on-hand snapshot, Spoilage Tracker shelf/back lots and staged CoPOS daily movement rows (current vs previous period), with category/aisle/vendor breakdowns, top sellers, spoilage/expiring lots, insights and optional health signals (price sync, data-quality inbox, replenishment). Analytics NEVER writes inventory, spoilage, CoPOS, price batches, workflow or ledger data; no schema/migration. Barcode Inventory owns real-world counts; CoPOS has no working inventory. This desktop tab previews/exports locally; shared multi-user Analytics UI lives in web CoPOS Bridge → Analytics tab.",
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left").grid(
            row=0, column=0, columnspan=8, sticky="w", padx=10, pady=(6, 2))
        paths = tk.Frame(cfg, bg=PANEL); paths.grid(row=1, column=0, columnspan=8, sticky="ew", padx=10, pady=2)
        tk.Label(paths, text="CoPOS SQLite:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        self.an_copos_var = tk.StringVar(value=str(getattr(self, "copos_db", "") or dc.default_copos_db_path()))
        ttk.Entry(paths, textvariable=self.an_copos_var).pack(side="left", fill="x", expand=True, padx=(4, 8))
        tk.Label(paths, text="Spoilage DB:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        self.an_spoilage_var = tk.StringVar(value=str(dm.default_spoilage_store_path()))
        ttk.Entry(paths, textvariable=self.an_spoilage_var).pack(side="left", fill="x", expand=True, padx=(4, 8))
        tk.Label(paths, text="Store DB:", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left")
        self.an_store_var = tk.StringVar(value=str(getattr(self, "store_path", "")))
        ttk.Entry(paths, textvariable=self.an_store_var).pack(side="left", fill="x", expand=True, padx=(4, 0))
        row = tk.Frame(cfg, bg=PANEL); row.grid(row=2, column=0, columnspan=8, sticky="w", padx=10, pady=(2, 2))
        def addf(label, default, width=5):
            tk.Label(row, text=label, bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 2))
            var = tk.StringVar(value=str(default)); ttk.Entry(row, textvariable=var, width=width).pack(side="left", padx=(0, 5))
            return var
        self.an_days_var = addf("Days", 30)
        tk.Label(row, text="Category", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 2))
        self.an_category_var = tk.StringVar(value=""); ttk.Entry(row, textvariable=self.an_category_var, width=10).pack(side="left", padx=(0, 5))
        tk.Label(row, text="Vendor", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 2))
        self.an_vendor_var = tk.StringVar(value=""); ttk.Entry(row, textvariable=self.an_vendor_var, width=11).pack(side="left", padx=(0, 5))
        tk.Label(row, text="Aisles", bg=PANEL, fg=MUTED, font=(self.ui_font, 9)).pack(side="left", padx=(0, 2))
        self.an_aisles_var = tk.StringVar(value=""); ttk.Entry(row, textvariable=self.an_aisles_var, width=12).pack(side="left", padx=(0, 5))
        ttk.Button(row, text="↻ Refresh Analytics", command=self._preview_analytics_clicked).pack(side="left", padx=2)
        ttk.Button(row, text="Export JSON…", command=self._export_analytics_json_dialog).pack(side="left", padx=2)
        ttk.Button(row, text="Export Daily CSV…", command=self._export_analytics_daily_csv_dialog).pack(side="left", padx=2)
        ttk.Button(row, text="Export Top CSV…", command=self._export_analytics_top_csv_dialog).pack(side="left", padx=2)
        self.an_status = tk.Label(cfg, text="Analytics: set parameters and click Refresh.", bg=PANEL, fg=MUTED, font=(self.ui_font, 9))
        self.an_status.grid(row=3, column=0, columnspan=8, sticky="w", padx=10, pady=(0, 2))
        self.an_summary = tk.Label(cfg, text="", bg=PANEL, fg=INK, font=(self.ui_font, 9), wraplength=1120, justify="left")
        self.an_summary.grid(row=4, column=0, columnspan=8, sticky="w", padx=10, pady=(0, 2))
        self.an_meta = tk.Label(cfg, text="", bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left")
        self.an_meta.grid(row=5, column=0, columnspan=8, sticky="w", padx=10, pady=(0, 4))

        cmp = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cmp.pack(fill="x", padx=14, pady=(0, 4))
        self.an_compare_tree = ttk.Treeview(cmp, columns=("metric", "cur", "prev", "delta", "pct"), show="headings", height=6)
        for c, w, txt in (("metric", 150, "Metric"), ("cur", 150, "Current"), ("prev", 150, "Previous"),
                          ("delta", 120, "Δ"), ("pct", 90, "Δ %")):
            self.an_compare_tree.heading(c, text=txt); self.an_compare_tree.column(c, width=w, anchor="w")
        self.an_compare_tree.pack(fill="x", padx=6, pady=4)

        bd = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        bd.pack(fill="x", padx=14, pady=(0, 4))
        bcols = ("group", "name", "slug", "items", "units", "revenue", "gross", "margin", "spoiled", "on_hand", "stock_cost")
        self.an_breakdown_tree = ttk.Treeview(bd, columns=bcols, show="headings", height=6)
        for c, w, txt in (("group", 70, "Group"), ("name", 160, "Name"), ("slug", 85, "Slug"),
                          ("items", 50, "Items"), ("units", 65, "Units"), ("revenue", 90, "Revenue"),
                          ("gross", 90, "Gross"), ("margin", 65, "Margin %"), ("spoiled", 65, "Spoiled"),
                          ("on_hand", 65, "On hand"), ("stock_cost", 90, "Stock cost")):
            self.an_breakdown_tree.heading(c, text=txt); self.an_breakdown_tree.column(c, width=w, anchor="w")
        self.an_breakdown_tree.pack(fill="x", padx=6, pady=4)

        card = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        card.pack(fill="both", expand=True, padx=14, pady=(0, 4))
        tcols = ("upc", "item", "category", "aisle", "vendor", "units", "revenue", "cogs", "gross",
                 "margin", "spoiled", "on_hand", "srp", "cost")
        self.an_top_tree = ttk.Treeview(card, columns=tcols, show="headings", height=7)
        for c, w, txt in (("upc", 105, "UPC"), ("item", 190, "Item"), ("category", 90, "Category"),
                          ("aisle", 75, "Aisle"), ("vendor", 95, "Vendor"), ("units", 55, "Units"),
                          ("revenue", 80, "Revenue"), ("cogs", 80, "COGS"), ("gross", 80, "Gross"),
                          ("margin", 60, "Margin %"), ("spoiled", 60, "Spoiled"), ("on_hand", 55, "On hand"),
                          ("srp", 55, "SRP"), ("cost", 55, "Cost")):
            self.an_top_tree.heading(c, text=txt); self.an_top_tree.column(c, width=w, anchor="w")
        xs = ttk.Scrollbar(card, orient="horizontal", command=self.an_top_tree.xview)
        ysb = ttk.Scrollbar(card, orient="vertical", command=self.an_top_tree.yview)
        self.an_top_tree.configure(xscrollcommand=xs.set, yscrollcommand=ysb.set)
        self.an_top_tree.pack(side="left", fill="both", expand=True)
        ysb.pack(side="right", fill="y"); xs.pack(side="bottom", fill="x")

        spoil = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        spoil.pack(fill="x", padx=14, pady=(0, 4))
        s_left = tk.Frame(spoil, bg=PANEL); s_left.pack(side="left", fill="both", expand=True)
        self.an_spoilage_tree = ttk.Treeview(s_left, columns=("upc", "item", "category", "aisle", "qty", "value"),
                                            show="headings", height=4)
        for c, w, txt in (("upc", 100, "UPC"), ("item", 160, "Spoiled item"), ("category", 85, "Category"),
                          ("aisle", 70, "Aisle"), ("qty", 60, "Qty spoiled"), ("value", 85, "Est value")):
            self.an_spoilage_tree.heading(c, text=txt); self.an_spoilage_tree.column(c, width=w, anchor="w")
        self.an_spoilage_tree.pack(fill="x", padx=4, pady=3)
        s_right = tk.Frame(spoil, bg=PANEL); s_right.pack(side="left", fill="both", expand=True)
        self.an_expiring_tree = ttk.Treeview(s_right, columns=("upc", "item", "category", "aisle", "expiry",
                                                               "days", "remaining", "location", "value"),
                                            show="headings", height=4)
        for c, w, txt in (("upc", 100, "UPC"), ("item", 135, "Expiring item"), ("category", 80, "Category"),
                          ("aisle", 60, "Aisle"), ("expiry", 80, "Expiry"), ("days", 50, "Days"),
                          ("remaining", 60, "Remaining"), ("location", 70, "Location"), ("value", 75, "Est value")):
            self.an_expiring_tree.heading(c, text=txt); self.an_expiring_tree.column(c, width=w, anchor="w")
        self.an_expiring_tree.pack(fill="x", padx=4, pady=3)

        ins = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        ins.pack(fill="x", padx=14, pady=(0, 8))
        self.an_insights = tk.Label(ins, text="", bg=PANEL, fg=INK, font=(self.ui_font, 9),
                                   wraplength=1120, justify="left", anchor="w")
        self.an_insights.pack(fill="x", padx=8, pady=4)
        self.an_result = None

    def analytics_params_from_fields(self):
        txt = (self.an_days_var.get() or "").strip()
        try:
            days = int(float(txt)) if txt else 30
        except ValueError:
            days = 30
        aisles = [x.strip().lower() for x in (self.an_aisles_var.get() or "").split(",") if x.strip()]
        return an.normalize_params({
            "days": days,
            "category": (self.an_category_var.get() or "").strip(),
            "vendor": (self.an_vendor_var.get() or "").strip(),
            "db_slugs": aisles,
        })

    def preview_analytics(self, catalog=None, copos_db=None, spoilage_path=None, store_path=None,
                          mapping=None, params=None, today=None, limit=200):
        catalog = catalog if catalog is not None else tr.load_local_catalog(self.barcode_dir)
        copos_db = copos_db or self.an_copos_var.get().strip() or getattr(self, "copos_db", "")
        spoilage_path = spoilage_path if spoilage_path is not None else self.an_spoilage_var.get().strip()
        if store_path is None:
            store_path = self.an_store_var.get().strip() or getattr(self, "store_path", "")
        mapping = mapping if mapping is not None else getattr(self, "mapping", None)
        p = an.normalize_params(params if params is not None else self.analytics_params_from_fields())
        opened = None
        store = None
        if store_path and os.path.isfile(str(store_path)):
            try:
                opened = BridgeStore(str(store_path))
                store = opened
            except Exception:
                store = None
        try:
            self.an_result = an.build_from_sources(
                catalog, copos_db, spoilage_path or None, store=store, params=p,
                today=today, limit=limit, mapping=mapping, health=True)
        finally:
            if opened is not None:
                opened.close()
        self.render_analytics()
        c = self.an_result["summary"]["current"]
        self.log(f"Analytics preview: {self.an_result['params_text']} — units {c['units_sold']}, "
                 f"revenue ${c['revenue']:.2f} (read-only)")
        return self.an_result

    def _preview_analytics_clicked(self):
        try:
            self.preview_analytics()
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR analytics preview: {exc}")
            self.an_status.configure(text=str(exc))

    def render_analytics(self):
        res = self.an_result or {}
        summary = res.get("summary") or {}
        cur = summary.get("current") or {}
        prev = summary.get("previous") or {}
        delta = summary.get("delta") or {}
        delta_pct = summary.get("delta_pct") or {}
        inv = summary.get("inventory") or {}
        period = res.get("period") or {}
        self.an_status.configure(text="Read-only local preview — no live data changed; shared web Analytics tab matches this model.")
        self.an_summary.configure(
            text=f"Units {cur.get('units_sold', 0)} · revenue ${float(cur.get('revenue', 0)):,.2f} · "
                 f"COGS ${float(cur.get('cogs', 0)):,.2f} · gross ${float(cur.get('gross_profit', 0)):,.2f} "
                 f"({cur.get('margin_pct', 0)}%) · shrink {cur.get('shrink_rate_pct', 0)}% "
                 f"({cur.get('qty_spoiled', 0)} u) · items {cur.get('items_sold', 0)} · "
                 f"days with sales {cur.get('days_with_sales', 0)} · "
                 f"inventory on-hand {inv.get('on_hand_units', 0)} "
                 f"(cost ${float(inv.get('stock_value_cost', 0)):,.2f} / SRP ${float(inv.get('stock_value_srp', 0)):,.2f}) · "
                 f"out-of-stock {inv.get('out_of_stock_items', 0)} · negative {inv.get('negative_stock_items', 0)} · "
                 f"expiring 14d {inv.get('expiring_units_14d', 0)} · expired {inv.get('expired_units', 0)} · "
                 f"at-risk ${float(inv.get('spoilage_at_risk_value', 0)):,.2f}")
        self.an_meta.configure(
            text=f"Model {res.get('model_version', 'analytics-v1')} · {res.get('today', '')} · "
                 f"{period.get('from', '')}..{period.get('to', '')} ({period.get('days', 0)} days) · "
                 f"previous {period.get('previous_from', '')}..{period.get('previous_to', '')} · "
                 f"{res.get('params_text', '')} · {res.get('assumptions', '')}")

        def money(v):
            return f"${float(v or 0):,.2f}"

        self.an_compare_tree.delete(*self.an_compare_tree.get_children())
        metrics = [
            ("Units sold", "units_sold", "u"),
            ("Revenue", "revenue", "$"),
            ("COGS", "cogs", "$"),
            ("Gross profit", "gross_profit", "$"),
            ("Margin %", "margin_pct", "ppt"),
            ("Qty spoiled", "qty_spoiled", "u"),
            ("Shrink rate %", "shrink_rate_pct", "ppt"),
            ("Items sold", "items_sold", ""),
            ("Days with sales", "days_with_sales", ""),
            ("Avg daily units", "avg_daily_units", "u"),
            ("Avg daily revenue", "avg_daily_revenue", "$"),
        ]
        for label_, key, unit in metrics:
            cv = cur.get(key, 0) or 0
            pv = prev.get(key, 0) or 0
            dv = delta.get(key, 0) or 0
            if unit == "$":
                cv_s, pv_s, dv_s = money(cv), money(pv), f"{float(dv):+,.2f}"
            elif unit == "ppt":
                cv_s, pv_s, dv_s = f"{float(cv):g}%", f"{float(pv):g}%", f"{float(dv):+g}ppt"
            else:
                cv_s, pv_s, dv_s = f"{float(cv):g}", f"{float(pv):g}", f"{float(dv):+g}"
            pct = delta_pct.get(key)
            self.an_compare_tree.insert("", "end", values=(
                label_, cv_s, pv_s, dv_s, "—" if pct is None else f"{float(pct):+g}%"))

        self.an_breakdown_tree.delete(*self.an_breakdown_tree.get_children())
        for group, rows, with_slug in (
            ("Category", res.get("by_category") or [], False),
            ("Aisle", res.get("by_aisle") or [], True),
            ("Vendor", res.get("by_vendor") or [], False),
        ):
            for r in rows:
                self.an_breakdown_tree.insert("", "end", values=(
                    group, r.get("name"), r.get("slug") if with_slug else "",
                    r.get("items"), r.get("units_sold"), money(r.get("revenue")),
                    money(r.get("gross_profit")), r.get("margin_pct"), r.get("qty_spoiled"),
                    r.get("on_hand_units"), money(r.get("stock_value_cost"))))

        self.an_top_tree.delete(*self.an_top_tree.get_children())
        for r in res.get("top_sellers") or []:
            self.an_top_tree.insert("", "end", values=(
                r.get("upc"), r.get("description"), r.get("category"), r.get("db_slug"),
                r.get("vendor"), r.get("units_sold"), money(r.get("revenue")),
                money(r.get("cogs")), money(r.get("gross_profit")), r.get("margin_pct"),
                r.get("qty_spoiled"), r.get("on_hand"),
                "" if r.get("srp") is None else money(r.get("srp")),
                "" if r.get("cost") is None else money(r.get("cost"))))

        spoil = res.get("spoilage") or {}
        self.an_spoilage_tree.delete(*self.an_spoilage_tree.get_children())
        for r in spoil.get("top_items") or []:
            self.an_spoilage_tree.insert("", "end", values=(
                r.get("upc"), r.get("description"), r.get("category"), r.get("db_slug"),
                r.get("qty_spoiled"), money(r.get("estimated_value"))))
        self.an_expiring_tree.delete(*self.an_expiring_tree.get_children())
        for r in spoil.get("expiring") or []:
            self.an_expiring_tree.insert("", "end", values=(
                r.get("upc"), r.get("description"), r.get("category"), r.get("db_slug"),
                r.get("expiration_date"), r.get("days_left"), r.get("remaining"),
                r.get("location"), money(r.get("estimated_value"))))
        ins = res.get("insights") or []
        if ins:
            self.an_insights.configure(text="\n".join(
                f"[{str(i.get('severity', '')).upper()}] {i.get('code', '')} — "
                f"{i.get('title', '')}: {i.get('detail', '')}" for i in ins))
        else:
            self.an_insights.configure(text="No analytics insights for this period.")
        return res

    def export_analytics_json(self, path=None):
        if self.an_result is None:
            self.preview_analytics()
        out = path or os.path.join(os.getcwd(), "analytics.json")
        info = an.export_analytics_json(self.an_result, out)
        self.an_status.configure(text=f"Wrote analytics JSON {info['file']} ({info['rows']} row(s))")
        self.log(self.an_status.cget("text"))
        return info

    def _export_analytics_json_dialog(self):
        path = filedialog.asksaveasfilename(title="Export analytics JSON", initialfile="analytics.json",
                                            defaultextension=".json", filetypes=[("JSON files", "*.json"), ("All files", "*")])
        if path:
            return self.export_analytics_json(path)

    def export_analytics_daily_csv(self, path=None):
        if self.an_result is None:
            self.preview_analytics()
        out = path or os.path.join(os.getcwd(), "analytics-daily.csv")
        info = an.export_daily_csv(self.an_result, out)
        self.an_status.configure(text=f"Wrote analytics daily CSV {info['file']} ({info['rows']} row(s))")
        self.log(self.an_status.cget("text"))
        return info

    def _export_analytics_daily_csv_dialog(self):
        path = filedialog.asksaveasfilename(title="Export analytics daily trend CSV",
                                            initialfile="analytics-daily.csv",
                                            defaultextension=".csv",
                                            filetypes=[("CSV files", "*.csv"), ("All files", "*")])
        if path:
            return self.export_analytics_daily_csv(path)

    def export_analytics_top_csv(self, path=None):
        if self.an_result is None:
            self.preview_analytics()
        out = path or os.path.join(os.getcwd(), "analytics-top.csv")
        info = an.export_top_csv(self.an_result, out)
        self.an_status.configure(text=f"Wrote analytics top sellers CSV {info['file']} ({info['rows']} row(s))")
        self.log(self.an_status.cget("text"))
        return info

    def _export_analytics_top_csv_dialog(self):
        path = filedialog.asksaveasfilename(title="Export analytics top sellers CSV",
                                            initialfile="analytics-top.csv",
                                            defaultextension=".csv",
                                            filetypes=[("CSV files", "*.csv"), ("All files", "*")])
        if path:
            return self.export_analytics_top_csv(path)

    # ------------------------------------------------------------------ shared mapping registry
    def _build_registry_tab(self):
        root = self.registry_tab
        cfg = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        cfg.pack(fill="x", pady=(8, 6))
        tk.Label(cfg, text="Shared Mapping Registry — category mapping, aisle/location map, PLU alias registry and field provenance. Same schema as web cloud registry; use Import/Export JSON to move it. Barcode Inventory owns real-world counts; CoPOS has no working inventory.",
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 9), wraplength=1120, justify="left").grid(
            row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(6, 2))
        btns = tk.Frame(cfg, bg=PANEL)
        btns.grid(row=1, column=0, columnspan=4, sticky="w", padx=10, pady=(0, 4))
        ttk.Button(btns, text="Refresh", command=self.render_registry).pack(side="left", padx=2)
        ttk.Button(btns, text="Import registry JSON…", command=self._import_registry_dialog).pack(side="left", padx=2)
        ttk.Button(btns, text="Export registry JSON…", command=self._export_registry_dialog).pack(side="left", padx=2)
        self.reg_status = tk.Label(btns, text="Registry: ready.", bg=PANEL, fg=MUTED, font=(self.ui_font, 9))
        self.reg_status.pack(side="left", padx=10)

        # location section
        sect = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        sect.pack(fill="both", expand=True, padx=14, pady=(0, 4))
        tk.Label(sect, text="Aisle / location map", bg=PANEL, fg=INK, font=(self.ui_font, 10, "bold")).pack(anchor="w", padx=8, pady=(4, 2))
        row = tk.Frame(sect, bg=PANEL); row.pack(fill="x", padx=8, pady=2)
        self.reg_loc_slug = ttk.Entry(row, width=18); self.reg_loc_slug.pack(side="left", padx=2)
        self.reg_loc_label = ttk.Entry(row, width=16); self.reg_loc_label.pack(side="left", padx=2)
        self.reg_loc_dept = ttk.Entry(row, width=8); self.reg_loc_dept.pack(side="left", padx=2)
        self.reg_loc_location = ttk.Entry(row, width=14); self.reg_loc_location.pack(side="left", padx=2)
        self.reg_loc_note = ttk.Entry(row, width=24); self.reg_loc_note.pack(side="left", padx=2)
        ttk.Button(row, text="Add / save", command=self._add_registry_location).pack(side="left", padx=2)
        ttk.Button(row, text="Remove selected", command=self._remove_registry_location).pack(side="left", padx=2)
        self.reg_loc_tree = ttk.Treeview(sect, columns=("slug", "label", "dept", "loc", "note", "active"), show="headings", height=4)
        for c, w, txt in (("slug", 130, "DB slug"), ("label", 140, "Label"), ("dept", 70, "CoPOS dept"),
                          ("loc", 110, "CoPOS location"), ("note", 220, "Note"), ("active", 55, "Active")):
            self.reg_loc_tree.heading(c, text=txt); self.reg_loc_tree.column(c, width=w, anchor="w")
        self.reg_loc_tree.pack(fill="x", padx=8, pady=(2, 6))

        # alias section
        sect = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        sect.pack(fill="both", expand=True, padx=14, pady=(0, 4))
        tk.Label(sect, text="PLU / alias registry", bg=PANEL, fg=INK, font=(self.ui_font, 10, "bold")).pack(anchor="w", padx=8, pady=(4, 2))
        row = tk.Frame(sect, bg=PANEL); row.pack(fill="x", padx=8, pady=2)
        self.reg_alias_canon = ttk.Entry(row, width=24); self.reg_alias_canon.pack(side="left", padx=2)
        self.reg_alias_code = ttk.Entry(row, width=14); self.reg_alias_code.pack(side="left", padx=2)
        self.reg_alias_kind_var = tk.StringVar(value="plu")
        ttk.Combobox(row, textvariable=self.reg_alias_kind_var, values=["plu", "alt_code", "upc", "gtin", "vendor"], width=10, state="readonly").pack(side="left", padx=2)
        self.reg_alias_label = ttk.Entry(row, width=16); self.reg_alias_label.pack(side="left", padx=2)
        self.reg_alias_note = ttk.Entry(row, width=24); self.reg_alias_note.pack(side="left", padx=2)
        ttk.Button(row, text="Add / save", command=self._add_registry_alias).pack(side="left", padx=2)
        ttk.Button(row, text="Remove selected", command=self._remove_registry_alias).pack(side="left", padx=2)
        self.reg_alias_tree = ttk.Treeview(sect, columns=("canon", "alias", "kind", "label", "note", "active"), show="headings", height=4)
        for c, w, txt in (("canon", 160, "Canonical key"), ("alias", 110, "Alias code"), ("kind", 80, "Kind"),
                          ("label", 160, "Label"), ("note", 220, "Note"), ("active", 55, "Active")):
            self.reg_alias_tree.heading(c, text=txt); self.reg_alias_tree.column(c, width=w, anchor="w")
        self.reg_alias_tree.pack(fill="x", padx=8, pady=(2, 6))

        # provenance section
        sect = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        sect.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        tk.Label(sect, text="Field provenance", bg=PANEL, fg=INK, font=(self.ui_font, 10, "bold")).pack(anchor="w", padx=8, pady=(4, 2))
        row = tk.Frame(sect, bg=PANEL); row.pack(fill="x", padx=8, pady=2)
        self.reg_prov_type_var = tk.StringVar(value="product")
        ttk.Combobox(row, textvariable=self.reg_prov_type_var, values=["product", "category", "location", "other"], width=10, state="readonly").pack(side="left", padx=2)
        self.reg_prov_key = ttk.Entry(row, width=20); self.reg_prov_key.pack(side="left", padx=2)
        self.reg_prov_field = ttk.Entry(row, width=12); self.reg_prov_field.pack(side="left", padx=2)
        self.reg_prov_value = ttk.Entry(row, width=12); self.reg_prov_value.pack(side="left", padx=2)
        self.reg_prov_source = ttk.Entry(row, width=16); self.reg_prov_source.pack(side="left", padx=2)
        self.reg_prov_ref = ttk.Entry(row, width=18); self.reg_prov_ref.pack(side="left", padx=2)
        ttk.Button(row, text="Add provenance", command=self._add_registry_provenance).pack(side="left", padx=2)
        ttk.Button(row, text="Remove selected", command=self._remove_registry_provenance).pack(side="left", padx=2)
        self.reg_prov_tree = ttk.Treeview(sect, columns=("updated", "entity", "key", "field", "value", "source", "ref", "conf", "by"), show="headings", height=7)
        for c, w, txt in (("updated", 130, "Updated"), ("entity", 70, "Entity"), ("key", 130, "Key"),
                          ("field", 90, "Field"), ("value", 110, "Value"), ("source", 140, "Source"),
                          ("ref", 120, "Ref"), ("conf", 50, "Conf"), ("by", 100, "By")):
            self.reg_prov_tree.heading(c, text=txt); self.reg_prov_tree.column(c, width=w, anchor="w")
        self.reg_prov_tree.pack(fill="both", expand=True, padx=8, pady=(2, 6))

    def render_registry(self):
        snap = mr.registry_snapshot(self.mapping)
        d = snap.get("defaults", {})
        summary = (f"Registry {self.mapping.path} · Categories {len(snap['categories'])} · "
                   f"Locations {len(snap['locations'])} · PLU aliases {len(snap['plu_aliases'])} · "
                   f"Provenance {len(snap['field_provenance'])} · default dept {d.get('default_department')} / "
                   f"vendor {d.get('default_vendor')} / margin {d.get('default_margin')}")
        self.reg_status.configure(text=summary)
        self.reg_loc_tree.delete(*self.reg_loc_tree.get_children())
        for slug in sorted(snap["locations"]):
            x = snap["locations"][slug]
            self.reg_loc_tree.insert("", "end", values=(x["db_slug"], x["db_label"], x["copos_department"],
                                                        x["copos_location"], x["note"], "Y" if x["active"] else "N"))
        self.reg_alias_tree.delete(*self.reg_alias_tree.get_children())
        for a in sorted(snap["plu_aliases"], key=lambda x: (x["canonical_key"], x["alias_code"])):
            self.reg_alias_tree.insert("", "end", values=(a["canonical_key"], a["alias_code"], a["alias_kind"],
                                                           a["label"], a["note"], "Y" if a["active"] else "N"))
        self.reg_prov_tree.delete(*self.reg_prov_tree.get_children())
        for p in snap["field_provenance"]:
            self.reg_prov_tree.insert("", "end", values=(p["updated_at"], p["entity_type"], p["entity_key"],
                                                         p["field_name"], p["value"], p["source_system"],
                                                         p["source_ref"], f"{p['confidence']:.2f}", p["updated_by"]))
        return snap

    def add_registry_location(self, slug=None, label="", copos_department="1", copos_location="", note="", active=True):
        return mr.set_location(self.mapping, slug or self.reg_loc_slug.get().strip(),
                               {"db_label": label or self.reg_loc_label.get(), "copos_department": copos_department or self.reg_loc_dept.get() or "1",
                                "copos_location": copos_location or self.reg_loc_location.get(), "note": note or self.reg_loc_note.get()},
                               active=active, save=True)

    def remove_registry_location(self, slug):
        return mr.set_location(self.mapping, slug, active=False, save=True)

    def _add_registry_location(self):
        try:
            x = self.add_registry_location()
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR adding location: {exc}"); self.reg_status.configure(text=str(exc)); return
        self.log(f"Saved location mapping {x['db_slug']}"); self.render_registry()
        self.reload_export_preview()

    def _remove_registry_location(self):
        sel = self.reg_loc_tree.selection()
        if not sel: return
        slug = self.reg_loc_tree.item(sel[0], "values")[0]
        self.remove_registry_location(slug); self.log(f"Removed location mapping {slug}")
        self.render_registry(); self.reload_export_preview()

    def add_registry_alias(self, canonical=None, alias=None, alias_kind=None, label="", note="", active=True):
        return mr.add_alias(self.mapping, canonical or self.reg_alias_canon.get().strip(),
                            alias or self.reg_alias_code.get().strip(),
                            alias_kind=alias_kind or self.reg_alias_kind_var.get(),
                            label=label or self.reg_alias_label.get(), note=note or self.reg_alias_note.get(),
                            active=active, save=True)

    def remove_registry_alias(self, canonical, alias):
        return mr.remove_alias(self.mapping, canonical, alias, save=True)

    def _add_registry_alias(self):
        try:
            e = self.add_registry_alias()
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR adding alias: {exc}"); self.reg_status.configure(text=str(exc)); return
        self.log(f"Saved alias {e['canonical_key']} ↔ {e['alias_code']}"); self.render_registry()

    def _remove_registry_alias(self):
        sel = self.reg_alias_tree.selection()
        if not sel: return
        vals = self.reg_alias_tree.item(sel[0], "values")
        self.remove_registry_alias(vals[0], vals[1]); self.log(f"Removed alias {vals[0]} ↔ {vals[1]}")
        self.render_registry()

    def add_registry_provenance(self, entity_type=None, entity_key=None, field=None, value="", source=None, source_ref="", confidence=1.0, actor="Registry"):
        return mr.record_provenance(
            self.mapping, entity_type or self.reg_prov_type_var.get(),
            entity_key or self.reg_prov_key.get().strip(), field or self.reg_prov_field.get().strip(),
            value or self.reg_prov_value.get(), source or self.reg_prov_source.get().strip(),
            source_ref or self.reg_prov_ref.get(), confidence, actor=actor, save=True)

    def _add_registry_provenance(self):
        try:
            e = self.add_registry_provenance()
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR adding provenance: {exc}"); self.reg_status.configure(text=str(exc)); return
        self.log(f"Saved provenance {e['entity_key']}.{e['field_name']}"); self.render_registry()

    def _remove_registry_provenance(self):
        sel = self.reg_prov_tree.selection()
        if not sel: return
        vals = self.reg_prov_tree.item(sel[0], "values")
        key = (vals[1], vals[2], vals[3], vals[5], vals[6])
        data = mr.ensure_registry(self.mapping)
        out, removed = [], 0
        for cur in data.get("field_provenance") or []:
            e = mr.normalize_provenance(cur)
            if (e["entity_type"], e["entity_key"], e["field_name"], e["source_system"], e["source_ref"]) == key:
                removed += 1; continue
            out.append(e)
        data["field_provenance"] = out; self.mapping.save()
        self.log(f"Removed {removed} provenance record(s)"); self.render_registry()

    def export_registry_json(self, path=None):
        snap = mr.registry_snapshot(self.mapping)
        out = path or os.path.join(os.getcwd(), "mapping-registry.json")
        if os.path.isdir(out) or not str(out).lower().endswith(".json"):
            out = os.path.join(str(out), "mapping-registry.json")
        os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(snap, fh, indent=2); fh.write("\n")
        msg = f"Wrote registry JSON {out} ({len(snap['categories'])} categories, {len(snap['locations'])} locations, {len(snap['plu_aliases'])} aliases, {len(snap['field_provenance'])} provenance)"
        self.log(msg); self.reg_status.configure(text=msg)
        return {"file": os.path.abspath(out), "categories": len(snap["categories"]),
                "locations": len(snap["locations"]), "plu_aliases": len(snap["plu_aliases"]),
                "field_provenance": len(snap["field_provenance"])}

    def _export_registry_dialog(self):
        path = filedialog.asksaveasfilename(title="Export mapping registry JSON", initialfile="mapping-registry.json",
                                            defaultextension=".json", filetypes=[("JSON files", "*.json"), ("All files", "*")])
        if path: return self.export_registry_json(path)

    def import_registry_json(self, path, mode="merge"):
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        counts = mr.import_registry(self.mapping, data, mode=mode, save=True)
        msg = f"Imported registry {path}: " + ", ".join(f"{k}={v}" for k, v in counts.items())
        self.log(msg); self.reg_status.configure(text=msg)
        self.render_registry(); self.reload_export_preview()
        return counts

    def _import_registry_dialog(self):
        path = filedialog.askopenfilename(title="Import mapping registry JSON",
                                          filetypes=[("JSON files", "*.json"), ("All files", "*")])
        if path:
            try: return self.import_registry_json(path)
            except Exception as exc:  # noqa: BLE001
                self.log(f"ERROR importing registry: {exc}"); self.reg_status.configure(text=str(exc))

    # ------------------------------------------------------------------ amend tab
    def _build_amend_tab(self):
        root = self.amend_tab
        warn = tk.Frame(root, bg="#fff4e5", highlightthickness=1, highlightbackground="#e0a13a")
        warn.pack(fill="x", pady=(8, 6))
        self.amend_warning_label = tk.Label(
            warn,
            text=("⚠  PERMANENT CoPOS DATABASE UPDATE — this tab writes directly to the "
                  "selected CoPOS database (items / prices / movement figures). "
                  "Nothing is written until you Preview and Confirm Apply. "
                  "An automatic backup snapshot is saved before every apply; restore it "
                  "from 'Amend backups…' (or Backups…) if needed."),
            bg="#fff4e5", fg="#7a4500", font=(self.ui_font, 10, "bold"),
            anchor="w", justify="left", wraplength=1120)
        self.amend_warning_label.pack(fill="x", padx=10, pady=8)

        target_panel = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        target_panel.pack(fill="x", pady=(0, 6))
        tk.Label(target_panel, text="1. Target CoPOS database (local SQLite items DB — backup is saved beside this file):",
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 10)).grid(row=0, column=0, sticky="w", padx=10, pady=(6, 2))
        self.amend_db_var = tk.StringVar(value=tr.default_sim_db_path())
        ttk.Entry(target_panel, textvariable=self.amend_db_var, width=56,
                  font=(self.ui_font, 10)).grid(row=1, column=0, sticky="we", padx=10, pady=(0, 6))
        ttk.Button(target_panel, text="DB file…", command=self._choose_amend_target).grid(row=1, column=1, padx=2, pady=(0, 6))
        ttk.Button(target_panel, text="Sim DB", command=self._use_sim_db_amend).grid(row=1, column=2, padx=2, pady=(0, 6))
        ttk.Button(target_panel, text="Backups…", command=self.show_amend_backups).grid(row=1, column=3, padx=(2, 10), pady=(0, 6))
        target_panel.columnconfigure(0, weight=1)

        file_panel = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        file_panel.pack(fill="x", pady=(0, 6))
        tk.Label(file_panel,
                 text=("2. CoPOS export file to apply — supports CoPOS 4.1 item .xlsx, ITEMS###.TXT item template, "
                       "IPTMP###.TXT pricing, movement report, SA######.TXT sale file (one file per preview/apply):"),
                 bg=PANEL, fg=INK, font=(self.ui_font, 10)).pack(anchor="w", padx=10, pady=(6, 2))
        frow = tk.Frame(file_panel, bg=PANEL)
        frow.pack(fill="x", padx=10, pady=(0, 6))
        self.amend_file_var = tk.StringVar(value="")
        ttk.Entry(frow, textvariable=self.amend_file_var, width=64,
                  font=(self.mono_font, 9)).pack(side="left", fill="x", expand=True)
        ttk.Button(frow, text="Choose file…", command=self._choose_amend_file).pack(side="left", padx=(6, 0))
        self.amend_file_info = tk.Label(file_panel, text="No file selected",
                                        bg=PANEL, fg=MUTED, font=(self.ui_font, 9), anchor="w")
        self.amend_file_info.pack(fill="x", padx=10, pady=(0, 6))

        opts = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        opts.pack(fill="x", pady=(0, 6))
        g_row = tk.Frame(opts, bg=PANEL)
        g_row.pack(fill="x", padx=8, pady=(8, 4))
        tk.Label(g_row, text="3. Amend only selected field groups:", bg=PANEL, fg=INK,
                 font=(self.ui_font, 10)).pack(side="left")
        self.amend_group_vars: dict[str, tk.BooleanVar] = {}
        for key, label in [("product", "Product details"), ("pricing", "Pricing & sale prices"),
                           ("movement", "Movement figures"), ("stock", "Stock quantities (QOH/reorder)")]:
            var = tk.BooleanVar(value=(key != "stock"))
            ttk.Checkbutton(g_row, text=label, variable=var,
                            command=self._clear_amend_plan).pack(side="left", padx=(12, 4))
            self.amend_group_vars[key] = var
        self.amend_allow_new_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(g_row, text="Allow creating new items (off by default)",
                        variable=self.amend_allow_new_var,
                        command=self._clear_amend_plan).pack(side="left", padx=(16, 4))
        tk.Label(opts,
                 text=("Only non-empty values present in the file are applied — blanks never wipe existing CoPOS values. "
                       "Pricing files update costs/SRP/case pricing; movement reports update sales_6mo / last-sold / date-added; "
                       "stock quantities are off by default to protect counts. "
                       "A backup snapshot is created before any write; Restore is available from Backups…"),
                 bg=PANEL, fg=MUTED, font=(self.ui_font, 9), anchor="w", justify="left",
                 wraplength=1120).pack(fill="x", padx=10, pady=(0, 4))
        ack_row = tk.Frame(opts, bg=PANEL)
        ack_row.pack(fill="x", padx=8, pady=(0, 8))
        self.amend_ack_var = tk.BooleanVar(value=False)
        self.amend_ack_cb = ttk.Checkbutton(
            ack_row,
            text=("I understand this permanently updates the CoPOS database and an automatic backup is saved first "
                  "(tick after reviewing the preview to enable Apply)"),
            variable=self.amend_ack_var, command=self._update_amend_apply_state)
        self.amend_ack_cb.pack(side="left")
        ttk.Button(ack_row, text="Preview amendment", command=self.preview_amend).pack(side="right")
        self.amend_apply_btn = ttk.Button(ack_row, text="Apply amendment to CoPOS DB",
                                          style="Accent.TButton", command=self.apply_amend_clicked,
                                          state="disabled")
        self.amend_apply_btn.pack(side="right", padx=6)

        prev_panel = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        prev_panel.pack(fill="both", expand=True, pady=(0, 6))
        head = tk.Frame(prev_panel, bg=PANEL)
        head.pack(fill="x", padx=8, pady=(6, 2))
        tk.Label(head, text="CoPOS amendment preview  (permanent update plan)",
                 bg=PANEL, fg=INK, font=(self.ui_font, 11, "bold")).pack(side="left")
        self.amend_status = tk.Label(head, text="Choose a CoPOS export file, then Preview amendment.",
                                     bg=PANEL, fg=MUTED, font=(self.ui_font, 10))
        self.amend_status.pack(side="right")
        table_wrap = tk.Frame(prev_panel, bg=PANEL)
        table_wrap.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        cols = ("status", "code", "target", "description", "changes")
        self.amend_tree = ttk.Treeview(table_wrap, columns=cols, show="headings", height=10)
        for col, label, width in [("status", "Status", 95), ("code", "Source code", 125),
                                  ("target", "CoPOS code", 125), ("description", "CoPOS description", 300),
                                  ("changes", "Changes (old → new)", 520)]:
            self.amend_tree.heading(col, text=label)
            self.amend_tree.column(col, width=width, stretch=(col in ("description", "changes")), anchor="w")
        ay = ttk.Scrollbar(table_wrap, orient="vertical", command=self.amend_tree.yview)
        ax = ttk.Scrollbar(table_wrap, orient="horizontal", command=self.amend_tree.xview)
        self.amend_tree.configure(yscrollcommand=ay.set, xscrollcommand=ax.set)
        ay.pack(side="right", fill="y")
        ax.pack(side="bottom", fill="x")
        self.amend_tree.pack(side="left", fill="both", expand=True)
        for status, color in (("update", "#0F766E"), ("new", "#15803D"),
                              ("unknown", WARN), ("unchanged", MUTED)):
            self.amend_tree.tag_configure(status, foreground=color)

    def _choose_amend_target(self):
        cur = self.amend_db_var.get().strip()
        init = os.path.dirname(cur) if cur else os.getcwd()
        f = filedialog.askopenfilename(
            initialdir=init or os.getcwd(), title="Choose a CoPOS SQLite database to amend",
            filetypes=[("SQLite databases", "*.db *.sqlite *.sqlite3"), ("All files", "*")])
        if f:
            self.amend_db_var.set(f)
            self._clear_amend_plan()

    def _use_sim_db_amend(self):
        sim = tr.default_sim_db_path()
        if not os.path.isfile(sim):
            self.log(f"Simulator database not found: {sim}")
            return
        self.amend_db_var.set(sim)
        self._clear_amend_plan()

    def show_amend_backups(self):
        self.show_backups_dialog(base_dir=self.amend_db_var.get().strip() or self.barcode_dir)

    def _choose_amend_file(self):
        cur = self.amend_file_var.get().strip()
        init = os.path.dirname(cur) if cur else os.getcwd()
        f = filedialog.askopenfilename(
            initialdir=init or os.getcwd(), title="Choose a CoPOS export file to apply",
            filetypes=[("CoPOS files", "*.TXT *.txt *.TSV *.tsv *.xlsx *.xlsm"),
                       ("All files", "*")])
        if not f:
            return
        self.amend_file_var.set(f)
        self._clear_amend_plan()
        try:
            parsed = amend.parse_amend_file(f)
            self.amend_file_info.configure(
                text=f"{os.path.basename(f)} · detected: {parsed['label']} · {len(parsed['rows'])} row(s)")
            self.log(f"Amend source: {os.path.basename(f)} ({parsed['label']}, {len(parsed['rows'])} rows)")
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.amend_file_info.configure(text=f"{os.path.basename(f)} · {exc}")
            self.log(f"ERROR reading amend file: {exc}")

    def _amend_selected_groups(self) -> list[str]:
        return [g for g in amend.AMEND_GROUPS if self.amend_group_vars[g].get()]

    def _amend_signature(self):
        return (self.amend_file_var.get().strip(), self.amend_db_var.get().strip(),
                tuple(self._amend_selected_groups()), bool(self.amend_allow_new_var.get()))

    def _clear_amend_plan(self, *_):
        self.amend_plan = None
        self._amend_sig = None
        if hasattr(self, "amend_tree"):
            self.amend_tree.delete(*self.amend_tree.get_children())
        if hasattr(self, "amend_ack_var"):
            self.amend_ack_var.set(False)
        if hasattr(self, "amend_status"):
            self.amend_status.configure(text="Preview reset — click Preview amendment.")
        self._update_amend_apply_state()

    def _update_amend_apply_state(self, *_):
        if not hasattr(self, "amend_apply_btn"):
            return
        enabled = bool(self.amend_plan) and bool(self.amend_ack_var.get())
        try:
            self.amend_apply_btn.configure(state="normal" if enabled else "disabled")
        except tk.TclError:
            pass

    def _render_amend_plan(self, plan: dict):
        tree = self.amend_tree
        tree.delete(*tree.get_children())
        entries = plan.get("entries") or []
        shown = entries[:600]
        for e in shown:
            changes = "; ".join(
                f"{c['field']}: {c['old'] if c['old'] not in (None, '') else '∅'} → {c['new']}"
                for c in e.get("changes") or [])
            if e.get("warning") and not changes:
                changes = e["warning"]
            tree.insert("", "end", tags=(e["status"],), values=(
                e["status"], e["source_code"], e.get("target_code") or "", e.get("description") or "", changes))
        c = plan["counts"]
        self.amend_status.configure(
            text=f"{plan.get('kind', '')} · {c['source_rows']} rows · {c['update']} update · "
                 f"{c['unchanged']} unchanged · {c['new']} new · {c['unknown']} unknown")
        meta = (f"{plan.get('label', '')}: {c['source_rows']} row(s), {c['update']} update(s), "
                f"{c['unchanged']} unchanged, {c['new']} new, {c['unknown']} unknown, "
                f"{c['errors']} error(s).")
        if len(entries) > len(shown):
            meta += f" Showing first {len(shown)} of {len(entries)} entries; Apply processes all."
        self.log(meta)
        for w in plan.get("warnings") or []:
            self.log(f"  WARN: {w}")

    def preview_amend(self):
        path = self.amend_file_var.get().strip()
        db_path = self.amend_db_var.get().strip()
        if not path:
            self.amend_status.configure(text="Choose a CoPOS export file first.")
            return None
        if not db_path:
            self.amend_status.configure(text="Choose a target CoPOS database first.")
            return None
        try:
            parsed = amend.parse_amend_file(path)
            groups = self._amend_selected_groups()
            if not groups:
                raise ValueError("Select at least one amend field group.")
            target_rows = amend.load_copos_target_items(db_path)
            plan = amend.build_amend_plan(parsed, target_rows, groups=groups,
                                          allow_new=bool(self.amend_allow_new_var.get()))
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.amend_status.configure(text=str(exc))
            self.log(f"ERROR previewing CoPOS amendment: {exc}")
            messagebox.showerror("Amend preview failed", str(exc))
            return None
        self.amend_plan = plan
        self._amend_sig = self._amend_signature()
        self.amend_ack_var.set(False)
        self.amend_file_info.configure(
            text=f"{os.path.basename(path)} · detected: {parsed['label']} · {len(parsed['rows'])} row(s)")
        self._render_amend_plan(plan)
        self._update_amend_apply_state()
        return plan

    def apply_amend_clicked(self):
        if not self.amend_ack_var.get():
            messagebox.showwarning(
                "Confirm acknowledgement",
                "Tick the acknowledgement checkbox after reviewing the preview before applying.")
            return {"error": "acknowledgement required"}
        if not self.amend_plan or self._amend_sig != self._amend_signature():
            plan = self.preview_amend()
            if not plan:
                return {"error": "no amendment plan"}
        plan = self.amend_plan
        target = self.amend_db_var.get().strip()
        c = plan.get("counts") or {}
        updates = int(c.get("update", 0) or 0)
        new_count = int(c.get("new", 0) or 0) if plan.get("allow_new") else 0
        if not updates and not new_count:
            messagebox.showinfo("Amend CoPOS DB", "There are no changes to apply (nothing would be written).")
            self.log("Amend: no changes to apply — CoPOS database untouched.")
            return {"updated": 0, "added": 0, "unchanged": c.get("unchanged", 0)}
        msg = (f"PERMANENTLY amend CoPOS database?\n\n"
               f"Target: {target}\n"
               f"Source file: {os.path.basename(plan.get('source_file') or '')}\n"
               f"Updates: {updates} existing item(s) ({c.get('changed_fields', 0)} field change(s))\n"
               f"New items: {new_count}\n"
               f"Skipped/unknown: {c.get('unknown', 0)}\n\n"
               "This writes directly to the CoPOS database. An automatic backup snapshot will be "
               "saved before any row is written; you can restore it from Amend backups… / Backups….\n\n"
               "Continue?")
        if not messagebox.askyesno("Confirm CoPOS database amendment", msg):
            self.log("Amend cancelled — no changes written.")
            return {"error": "cancelled"}
        try:
            store = BridgeStore(self.store_path)
            try:
                res = amend.apply_copos_amend(plan, target, store=store)
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.log(f"ERROR applying CoPOS amendment: {exc}")
            messagebox.showerror("Amend failed", str(exc))
            return {"error": str(exc)}
        self.log(f"Amended CoPOS database {os.path.basename(target)}: {res['updated']} updated, "
                 f"{res['added']} added, {res['unchanged']} unchanged.")
        if res.get("backup_dir"):
            self.log(f"  Backup saved to {res['backup_dir']}")
            self.log("  Restore via Amend backups… / Backups… if needed.")
        self.amend_status.configure(
            text=f"Applied: {res['updated']} updated · {res['added']} added · {res['unchanged']} unchanged "
                 f"· backup {os.path.basename(res.get('backup_dir') or '')}")
        self._clear_amend_plan()
        self.amend_status.configure(
            text=f"Applied: {res['updated']} updated · {res['added']} added — backup saved "
                 f"{os.path.basename(res.get('backup_dir') or '')} (restore from Backups…)")
        self.log(f"  Selected fields: {', '.join(plan.get('selected_fields') or [])}")
        messagebox.showinfo(
            "CoPOS database amended",
            f"Updated {res['updated']} item(s), added {res['added']} new item(s), "
            f"{res['unchanged']} unchanged.\n\n"
            f"Automatic backup saved to:\n{res.get('backup_dir') or '(none)'}\n\n"
            "Use Amend backups… / Backups… to restore if needed.")
        try:
            self.reload_export_preview()
        except Exception:
            pass
        return res

    # ------------------------------------------------------------------ utils
    def log(self, message: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", message.rstrip() + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _initial_load(self):
        self.header_status.configure(text=f"store: {os.path.basename(self.store_path)}")
        self.reload_export_preview()

    def _on_close(self):
        try:
            self.destroy()
        except tk.TclError:
            pass

    def _browse_barcode_dir(self):
        cur = self.barcode_var.get().strip()
        init = cur if os.path.isdir(cur) else os.path.dirname(cur) if cur else os.getcwd()
        d = filedialog.askdirectory(initialdir=init or os.getcwd(),
                                    title="Choose barcode-inventory databases folder")
        if d:
            self.barcode_var.set(d)
            self.reload_export_preview()

    def _browse_database_file(self):
        cur = self.barcode_var.get().strip()
        init = os.path.dirname(cur) if cur else os.getcwd()
        f = filedialog.askopenfilename(
            initialdir=init or os.getcwd(),
            title="Choose a CoPOS sim or barcode-inventory SQLite database",
            filetypes=[("SQLite databases", "*.db *.sqlite *.sqlite3"), ("All files", "*")])
        if f:
            self.barcode_var.set(f)
            self.reload_export_preview()

    def _use_sim_db(self):
        sim = tr.default_sim_db_path()
        if not os.path.isfile(sim):
            self.log(f"Simulator database not found: {sim}")
            return
        self.barcode_var.set(sim)
        self.reload_export_preview()

    def _use_barcode_folder(self):
        here = os.path.dirname(os.path.abspath(__file__))
        folder = os.path.join(os.path.dirname(here), "barcode-inventory", "databases")
        if not os.path.isdir(folder):
            self.log(f"Barcode-inventory databases folder not found: {folder}")
            return
        self.barcode_var.set(folder)
        self.reload_export_preview()

    def _rebuild_db_scope(self):
        if self._scope_updating:
            return
        self._scope_updating = True
        try:
            dbs = list(self.catalog.get("databases", [])) if self.catalog else []
            old = {k: v.get() for k, v in self.db_scope_vars.items()}
            self.db_scope_vars = {}
            for frame in (getattr(self, "export_db_scope_frame", None),
                          getattr(self, "import_db_scope_frame", None)):
                if frame is None:
                    continue
                for child in frame.winfo_children():
                    child.destroy()
                if not dbs:
                    tk.Label(frame, text="(no databases loaded)", bg=PANEL, fg=MUTED,
                             font=(self.ui_font, 9)).pack(side="left")
                    continue
                for d in dbs:
                    slug = d.get("slug") or os.path.splitext(os.path.basename(d.get("file", "")))[0]
                    if slug not in self.db_scope_vars:
                        var = tk.BooleanVar(value=old.get(slug, True))
                        self.db_scope_vars[slug] = var
                    var = self.db_scope_vars[slug]
                    ttk.Checkbutton(frame, text=f"{d.get('label', slug)} ({d.get('count', 0)})",
                                    variable=var, command=self._on_db_scope_changed).pack(
                        side="left", padx=(0, 12))
        finally:
            self._scope_updating = False

    def _on_db_scope_changed(self):
        if self._scope_updating:
            return
        self.plan = None
        self._plan_sig = None
        self.import_tree.delete(*self.import_tree.get_children())
        self.import_status.configure(text="Scope changed — preview import again")
        self.counts_comparison = None
        self.daily_preview = None
        if hasattr(self, "counts_status"):
            self.counts_status.configure(text="Counts: scope changed — Compare counts again.")
        if hasattr(self, "daily_status"):
            self.daily_status.configure(text="Daily movement: scope changed — Preview daily movement again.")
        if hasattr(self, "daily_apply_btn"):
            self.daily_apply_btn.configure(state="disabled")
        self.reload_export_preview()

    def selected_database_slugs(self):
        """Checked database slugs; None = all, [] = none."""
        if not self.db_scope_vars:
            return None
        values = {k: v.get() for k, v in self.db_scope_vars.items()}
        if all(values.values()):
            return None
        return [k for k, v in values.items() if v]

    def _browse_mapping_file(self):
        f = filedialog.askopenfilename(title="Choose mapping JSON",
                                       filetypes=[("JSON files", "*.json"), ("All files", "*")])
        if f:
            self.mapping_var.set(f)
            self.mapping = tr.MappingConfig(f)
            self.reload_export_preview()

    # ------------------------------------------------------------------ export
    def reload_export_preview(self):
        """Re-read local databases, rebuild mapping + converted preview rows."""
        self.barcode_dir = self.barcode_var.get().strip() or self.barcode_dir
        mp = self.mapping_var.get().strip() or self.mapping_path
        if mp != self.mapping.path:
            self.mapping = tr.MappingConfig(mp)
            self.mapping_path = mp
        try:
            self.catalog = tr.load_local_catalog(self.barcode_dir)
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.export_summary.configure(text=f"Could not read databases: {exc}")
            self.log(f"ERROR loading {self.barcode_dir}: {exc}")
            return None
        self._rebuild_db_scope()
        scope = self.selected_database_slugs()
        scoped = tr.filter_catalog(self.catalog, scope)
        self._export_catalog = scoped
        self.mapping.ensure_categories(self.catalog["categories"])
        built = tr.build_export_rows(self.mapping, scoped)
        self.built = built

        # refresh mapping tree
        self.map_tree.delete(*self.map_tree.get_children())
        for name in sorted(self.mapping.data["categories"].keys()):
            e = self.mapping.data["categories"][name]
            self.map_tree.insert("", "end", iid=name,
                                 values=(name, e.get("code", ""), e.get("department", ""),
                                         e.get("description", ""), e.get("random_weight", "N")))

        # refresh preview tree (cap 400 rows for GUI responsiveness)
        self.prev_tree.delete(*self.prev_tree.get_children())
        for row in built["items"][:400]:
            self.prev_tree.insert("", "end", values=(
                row.get("code", ""), row.get("description", ""), row.get("department", ""),
                row.get("category_code", ""), row.get("brand_code", ""),
                row.get("unit_cost", ""), row.get("unit_srp", ""),
                row.get("qty_on_hand", ""), row.get("item_units", "")))

        s = built["summary"]
        self.export_summary.configure(
            text=f"{s['local_rows']} local products across {len(s['databases'])} databases → "
                 f"{s['items']} CoPOS items · {s['categories']} categories · "
                 f"{s['pricing_rows']} price rows · {s['duplicates_merged']} duplicate GTINs merged · "
                 f"{s['warnings']} warnings · {s['notes']} notes")
        self.export_status.configure(text=f"{len(built['items'])} items prepared"
                                          + (" · CoPOS database" if self.catalog.get("backend") == "copos_db" else ""))
        backend_note = "CoPOS database items" if self.catalog.get("backend") == "copos_db" else "barcode-inventory products"
        self.log(f"Loaded {s['local_rows']} {backend_note} from {self.barcode_dir} → "
                 f"{s['items']} CoPOS items ({s['duplicates_merged']} duplicates merged, "
                 f"{s['warnings']} warnings, {s['notes']} notes)")
        ordered = sorted(built["warnings"], key=lambda w: 0 if w["level"] == "warn" else 1)
        for w in ordered[:12]:
            self.log(f"  [{w['level']}] {w['code']}: {w['message']}")
        # update target dropdown choices
        if self.catalog.get("backend") == "copos_db":
            self.target_combo.configure(values=["copos-sim"], state="disabled")
            self.target_var.set("copos-sim")
        else:
            selected = self.selected_database_slugs()
            allowed = set(selected) if selected is not None else None
            scope_dbs = [d for d in self.catalog["databases"]
                         if allowed is None or (d.get("slug") or "") in allowed]
            labels = [d["label"] for d in scope_dbs]
            current = self.target_var.get().strip()
            target_default = self.mapping.data.get("target_label", "copos-import")
            if selected is None:
                if target_default not in labels:
                    labels.append(target_default)
                if "copos-import" not in labels and target_default != "copos-import":
                    labels.append("copos-import")
                if current not in labels:
                    self.target_var.set(target_default if target_default in labels else (labels[0] if labels else "copos-import"))
            else:
                if current not in labels:
                    self.target_var.set(labels[0] if labels else "copos-import")
            self.target_combo.configure(values=labels, state="normal")
        return built

    def _reset_auto_mapping(self):
        self.mapping.data["categories"] = {}
        self.mapping.save()
        self.log("Reset category mapping to deterministic auto codes.")
        self.reload_export_preview()

    def _automap_categories(self):
        self.barcode_dir = self.barcode_var.get().strip() or self.barcode_dir
        if self.catalog is None:
            self.reload_export_preview()
        added = self.mapping.ensure_categories(self.catalog["categories"] if self.catalog else [])
        self.mapping.save()
        self.log(f"Auto-mapped {len(added)} new categories; mapping saved to {self.mapping.path}")
        self.reload_export_preview()

    def _selected_mapping_category(self):
        sel = self.map_tree.selection()
        if not sel:
            return None
        return sel[0]

    def _edit_selected_mapping(self):
        cat = self._selected_mapping_category()
        if not cat:
            self.log("Select a category row in the mapping table to edit it.")
            return
        self.open_mapping_dialog(cat)

    def set_mapping_entry(self, category, *, code=None, description=None,
                          department=None, random_weight=None, margin=None) -> None:
        """Programmatic mapping update (used by the dialog and tests)."""
        entry = self.mapping.category(category)
        if code is not None:
            entry["code"] = code.strip().upper()[:8]
        if description is not None:
            entry["description"] = description[:30]
        if department is not None:
            entry["department"] = str(department).strip()
        if random_weight is not None:
            entry["random_weight"] = nz_yn(random_weight)
        if margin is not None:
            try:
                entry["margin"] = float(margin)
            except (TypeError, ValueError):
                pass
        self.mapping.save()

    def open_mapping_dialog(self, category):
        entry = self.mapping.category(category)
        top = tk.Toplevel(self)
        top.title(f"Map category — {category}")
        top.configure(bg=PANEL)
        top.transient(self)
        top.resizable(False, False)
        pad = {"padx": 12, "pady": 6}
        tk.Label(top, text=category, bg=PANEL, fg=INK,
                 font=(self.ui_font, 13, "bold")).grid(row=0, column=0, columnspan=2, sticky="w", **pad)
        fields = [
            ("CoPOS category code (max 8)", "code"),
            ("CoPOS description (max 30)", "description"),
            ("Department #", "department"),
            ("Random weight (Y/N)", "random_weight"),
            ("Default margin %", "margin"),
        ]
        vars_map = {}
        for i, (label, key) in enumerate(fields, 1):
            tk.Label(top, text=label, bg=PANEL, fg=MUTED, font=(self.ui_font, 10)).grid(
                row=i, column=0, sticky="w", **pad)
            var = tk.StringVar(value=str(entry.get(key, "")))
            vars_map[key] = var
            ttk.Entry(top, textvariable=var, width=28, font=(self.ui_font, 11)).grid(
                row=i, column=1, sticky="we", **pad)
        btns = tk.Frame(top, bg=PANEL)
        btns.grid(row=len(fields) + 1, column=0, columnspan=2, sticky="e", padx=12, pady=10)

        def save():
            self.set_mapping_entry(
                category, code=vars_map["code"].get(), description=vars_map["description"].get(),
                department=vars_map["department"].get(), random_weight=vars_map["random_weight"].get(),
                margin=vars_map["margin"].get())
            self.log(f"Updated mapping {category} → {self.mapping.category(category).get('code')}")
            top.destroy()
            self.reload_export_preview()

        ttk.Button(btns, text="Save mapping", style="Accent.TButton", command=save).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="Cancel", command=top.destroy).pack(side="left")
        self.mapping_dialog = top
        return top

    def generate_export(self, out_dir=None, prefix="001"):
        """Write ITMCAT/ITEMS/IPTMP files (no dialogs)."""
        self.barcode_dir = self.barcode_var.get().strip() or self.barcode_dir
        out_dir = out_dir or self.out_var.get().strip() or os.path.join(os.path.dirname(self.mapping.path), "copos-out")
        try:
            scope = self.selected_database_slugs()
            if scope == []:
                raise ValueError("Select at least one database to export.")
            catalog = (tr.filter_catalog(self.catalog, scope)
                       if (scope is not None and self.catalog is not None) else self.catalog)
            manifest = tr.export_files(self.barcode_dir, self.mapping.path, out_dir,
                                       catalog=catalog, mapping=self.mapping, prefix=prefix)
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.log(f"ERROR generating CoPOS files: {exc}")
            return {"error": str(exc)}
        s = manifest["summary"]
        self.out_var.set(out_dir)
        self.last_export_manifest = manifest
        if hasattr(self, "zip_btn"):
            self.zip_btn.configure(state="normal")
        files_txt = ", ".join(f"{k}={os.path.basename(p)}" for k, p in manifest["files"].items())
        self.export_status.configure(text=f"Generated {len(manifest['files'])} files")
        self.log(f"Generated CoPOS files in {out_dir}: {files_txt}")
        self.log(f"  {s['items']} items · {s['categories']} categories · "
                 f"{s['duplicates_merged']} duplicate GTINs merged · {s['warnings']} warnings · {s['notes']} notes")
        return manifest

    def _generate_clicked(self):
        out_dir = self.out_var.get().strip() or os.path.join(os.path.dirname(self.mapping.path), "copos-out")
        os.makedirs(out_dir, exist_ok=True)
        manifest = self.generate_export(out_dir)
        if "error" not in manifest:
            messagebox.showinfo("CoPOS files generated", f"Files written to:\n{out_dir}")

    def _save_zip_clicked(self):
        manifest = self.last_export_manifest
        if not manifest or not manifest.get("files"):
            messagebox.showinfo("No export yet", "Generate CoPOS files first.")
            return
        out_dir = os.path.dirname(next(iter(manifest["files"].values()))) or os.getcwd()
        target = filedialog.asksaveasfilename(
            title="Save CoPOS export ZIP",
            initialdir=out_dir, initialfile="copos-export.zip",
            defaultextension=".zip",
            filetypes=[("ZIP archive", "*.zip"), ("All files", "*")])
        if not target:
            return
        import zipfile
        try:
            with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for path in manifest["files"].values():
                    zf.write(path, arcname=os.path.basename(path))
            self.log(f"Saved ZIP {target} ({len(manifest['files'])} files)")
            messagebox.showinfo("ZIP saved", target)
        except OSError as exc:
            self.log(f"ERROR saving ZIP: {exc}")
            messagebox.showerror("ZIP failed", str(exc))

    # ------------------------------------------------------------------ import
    def _add_files_clicked(self):
        paths = filedialog.askopenfilenames(
            title="Choose CoPOS files",
            filetypes=[("CoPOS files", "*.TXT *.txt *.TSV *.tsv *.xlsx *.xlsm"),
                       ("All files", "*")])
        if paths:
            self.add_import_files(list(paths))

    def add_import_files(self, paths: list[str]) -> None:
        for p in paths:
            p = os.path.abspath(p)
            if p in self.import_files:
                continue
            if not os.path.isfile(p):
                self.log(f"Not a file: {p}")
                continue
            low = p.lower()
            kind = "items" if low.endswith((".xlsx", ".xlsm")) else fmt.detect_kind(p)
            if low.endswith(".xls"):
                self.log(f"Unsupported legacy .xls workbook (convert to .xlsx): {os.path.basename(p)}")
                continue
            self.import_files.append(p)
            self.file_list.insert("end", f"{os.path.basename(p)}  —  {kind}")
            self.log(f"Added {os.path.basename(p)} (detected: {kind})")
        self.plan = None
        self._plan_sig = None
        self.import_tree.delete(*self.import_tree.get_children())
        self.import_log_status.configure(text=f"{len(self.import_files)} file(s) selected")

    def _remove_selected_file(self):
        sel = list(self.file_list.curselection())
        for idx in reversed(sel):
            self.file_list.delete(idx)
            if idx < len(self.import_files):
                self.import_files.pop(idx)
        self.plan = None
        self._plan_sig = None
        self.import_tree.delete(*self.import_tree.get_children())
        self.import_log_status.configure(text=f"{len(self.import_files)} file(s) selected")

    def clear_import_files(self):
        self.import_files = []
        self.file_list.delete(0, "end")
        self.plan = None
        self._plan_sig = None
        self.import_tree.delete(*self.import_tree.get_children())
        self.import_status.configure(text="No files selected")
        self.import_log_status.configure(text="")

    # -- field-only import selection ---------------------------------------
    def selected_import_fields(self) -> list[str] | None:
        """Return selected canonical field keys, or None when all are ticked."""
        if not hasattr(self, "field_vars"):
            return None
        selected = sorted(k for k in tr.ALL_IMPORT_FIELDS if self.field_vars[k].get())
        if not selected:
            raise ValueError("Select at least one field to import (or click 'All fields').")
        if len(selected) == len(tr.ALL_IMPORT_FIELDS):
            return None
        return selected

    def set_import_fields(self, keys=None) -> None:
        """Programmatic field selection (used by presets and tests)."""
        if not hasattr(self, "field_vars"):
            return
        resolved = tr.resolve_field_selection(keys) if keys is not None else None
        allowed = set(tr.ALL_IMPORT_FIELDS) if resolved is None else set(resolved)
        for k, var in self.field_vars.items():
            var.set(k in allowed)

    def _select_all_fields(self):
        self.set_import_fields(None)

    def _select_vendors_only(self):
        self.set_import_fields(["vendor"])

    def _select_costs_only(self):
        self.set_import_fields(["cost"])

    def _select_prices_only(self):
        self.set_import_fields(["price"])

    def _plan_signature(self):
        try:
            fields = tuple(self.selected_import_fields() or ())
        except ValueError:
            fields = ()
        return (tuple(self.import_files), fields,
                tuple(self.selected_database_slugs() or ()),
                self.target_var.get().strip(), self.barcode_var.get().strip(),
                bool(self.movement_default_var.get()))

    def _counts_catalog_scope(self):
        cat = tr.load_local_catalog(self.barcode_dir)
        self.catalog = cat
        self._rebuild_db_scope()
        scope = self.selected_database_slugs()
        if scope == []:
            raise ValueError("Select at least one database in the import scope bar.")
        return cat, scope

    def compare_counts_preview(self, month=None):
        """Compare staged CoPOS count files with local QOH for the selected databases."""
        store = BridgeStore(self.store_path)
        try:
            try:
                cat, scope = self._counts_catalog_scope()
            except Exception as exc:  # noqa: BLE001
                self.log(f"ERROR loading local databases: {exc}")
                if hasattr(self, "counts_status"):
                    self.counts_status.configure(text=str(exc))
                return {"error": str(exc)}
            scoped = tr.filter_catalog(cat, scope) if scope is not None else cat
            comp = tr.compare_counts(store, scoped, self.mapping,
                                     count_month=month, db_slugs=scope)
            self.counts_comparison = comp
            t = comp["totals"]
            msg = (f"Counts month {comp.get('count_month') or '(none)'}: matched {t['matched']}, "
                   f"unknown {t['unknown']}, variances {t['variance_rows']} "
                   f"(local {t['local_qty']:.0f} / CoPOS {t['copos_qty']:.0f})")
            self.log(msg)
            for e in comp["entries"][:40]:
                if e["status"] == "unknown":
                    self.log(f"  {e['item_code']}: unknown CoPOS qty={e['copos_qty']:g}")
                elif e["status"] == "variance":
                    loc = e.get("local") or {}
                    self.log(f"  {e['item_code']}: {loc.get('db', '')} local={e['local_qty']:g} "
                             f"CoPOS={e['copos_qty']:g} delta={e['delta']:+g}")
            if hasattr(self, "counts_status"):
                self.counts_status.configure(text=msg)
            return comp
        finally:
            store.close()

    def apply_counts_import(self):
        """Apply the last count comparison to the selected local databases (backed up)."""
        comp = self.counts_comparison
        if comp is None:
            comp = self.compare_counts_preview()
        if not comp or comp.get("error") or not comp.get("entries"):
            return {"error": "No count comparison available (stage an INYYYYMM.TXT file first)."}
        store = BridgeStore(self.store_path)
        try:
            res = tr.apply_counts(comp, self.barcode_dir, store)
        except Exception as exc:  # noqa: BLE001
            self.log(f"ERROR applying counts: {exc}")
            return {"error": str(exc)}
        finally:
            store.close()
        msg = f"Applied counts: {res['updated']} row(s) updated; backup {os.path.basename(res['backup_dir'])}"
        self.log(msg)
        if hasattr(self, "counts_status"):
            self.counts_status.configure(text=msg)
        self.counts_comparison = None
        self.reload_export_preview()
        return res

    def _spoilage_db_path(self) -> str:
        return dm.default_spoilage_store_path()

    # -- movement top-10 preview -------------------------------------------
    def _show_movement_top(self, rows, title: str = "Movement preview — top 10 products"):
        """Render the movement top-10 breakdown above the import plan."""
        normalized = []
        for index, raw in enumerate(list(rows or [])[:10], 1):
            r = dict(raw or {})
            if "qty_sold" in r:
                r.setdefault("units", r.get("qty_sold"))
                r.setdefault("secondary", r.get("qty_sold_on_sale"))
                r.setdefault("tertiary", r.get("qty_spoiled"))
                r.setdefault("amount", r.get("total_srp"))
                r.setdefault("db", r.get("local_db"))
                r.setdefault("stock", r.get("target_qty"))
            elif "sold_6mo" in r:
                r.setdefault("units", r.get("sold_6mo"))
                r.setdefault("secondary", r.get("sold_3mo"))
                r.setdefault("tertiary", r.get("sold_30d"))
                r.setdefault("amount", r.get("srp"))
            r.setdefault("rank", index)
            normalized.append(r)
        self.movement_top_tree.delete(*self.movement_top_tree.get_children())
        if not normalized:
            self.movement_top_frame.pack_forget()
            return []
        self.movement_top_label.configure(text=title)
        for r in normalized:
            amount = r.get("amount")
            amount_txt = ""
            if amount not in (None, ""):
                try:
                    amount_txt = f"{float(amount):.2f}"
                except (TypeError, ValueError):
                    amount_txt = str(amount)
            def num(key):
                val = r.get(key)
                if val is None or val == "":
                    return ""
                try:
                    return f"{float(val):g}"
                except (TypeError, ValueError):
                    return str(val)
            self.movement_top_tree.insert("", "end", values=(
                r.get("rank", ""), r.get("code", ""), r.get("description", ""),
                num("units"), num("secondary"), num("tertiary"), amount_txt,
                r.get("status", ""), r.get("db", ""), num("stock")))
        self.movement_top_frame.pack(fill="x", before=self.import_table_wrap)
        return normalized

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

    def _invalidate_daily_preview(self, reason: str = "Scope changed"):
        self.daily_preview = None
        if hasattr(self, "daily_apply_btn"):
            self.daily_apply_btn.configure(state="disabled")
        if hasattr(self, "daily_status"):
            self.daily_status.configure(text=f"Daily movement: {reason} — Preview daily movement again.")

    def _stage_daily_movement_files(self, store):
        files = []
        for path in self.import_files:
            try:
                kind = fmt.detect_kind(path)
            except OSError:
                continue
            if kind != "daily_movement":
                continue
            res = tr.import_daily_movement_file(path, store)
            files.append(path)
            self.log(f"{os.path.basename(path)}: daily movement {res['period_start']} → "
                     f"{res['period_end']} ({res['parsed']} row(s), Qty Sold {res['qty_sold']:g}, "
                     f"Qty Spoiled {res['qty_spoiled']:g})")
        return files

    def preview_daily_movement(self):
        """Preview Qty Sold / Qty Spoiled effects on local inventory + spoilage."""
        self.barcode_dir = self.barcode_var.get().strip() or self.barcode_dir
        store = BridgeStore(self.store_path)
        try:
            self._stage_daily_movement_files(store)
            try:
                catalog, scope = self._counts_catalog_scope()
            except Exception as exc:  # noqa: BLE001 - shown in GUI
                self.log(f"ERROR loading local databases: {exc}")
                if hasattr(self, "daily_status"):
                    self.daily_status.configure(text=str(exc))
                if hasattr(self, "daily_apply_btn"):
                    self.daily_apply_btn.configure(state="disabled")
                return {"error": str(exc)}
            try:
                preview = dm.build_daily_movement_preview(
                    store, catalog, db_slugs=scope,
                    spoilage_path=self._spoilage_db_path(),
                    add_new_default=bool(self.daily_add_default_var.get()),
                    catalog_all=catalog)
            except Exception as exc:  # noqa: BLE001 - shown in GUI
                self.log(f"ERROR previewing daily movement: {exc}")
                if hasattr(self, "daily_status"):
                    self.daily_status.configure(text=str(exc))
                if hasattr(self, "daily_apply_btn"):
                    self.daily_apply_btn.configure(state="disabled")
                return {"error": str(exc)}
            self.daily_preview = preview
            t = preview["totals"]
            neg_txt = (f", {t['negative_rows']} negative row(s) ({t['negative_units']} units)"
                       if t.get("negative_rows") else "")
            default_txt = (f", {t['default_new']} new UPC(s) will be added to Default database"
                           if t.get("default_new") else "")
            msg = (f"Daily movement {preview['period_start']} → {preview['period_end']}: "
                   f"matched {t['matched']}, not found {t['not_found']}, "
                   f"{t['updates']} row(s) to change, {t['unchanged']} already applied · "
                   f"sales −{t['stock_sales_units']}, spoilage −{t['stock_spoiled_units']}"
                   f"{default_txt}{neg_txt}, {len(preview['markers'])} spoilage marker(s) · spoilage DB "
                   f"{'found' if preview['spoilage_available'] else 'MISSING'}")
            self.log(msg)
            self._show_movement_top(
                preview.get("top_products") or [],
                "Movement preview — top 10 products by Qty Sold "
                f"({preview['period_start']} → {preview['period_end']})")
            for entry in preview["entries"][:50]:
                if entry["status"] == "not_found" or not entry.get("local"):
                    continue
                loc = entry.get("local") or {}
                self.log(f"  {entry['code']}: {loc.get('db', '')} qty "
                         f"{entry['current_qty']} → {entry['target_qty']} "
                         f"(sold {entry['delta_sold_units']:+d}, "
                         f"spoiled {entry['delta_spoiled_units']:+d})"
                         f"{' [unchanged]' if entry['status'] == 'unchanged' else ''}")
            if hasattr(self, "daily_status"):
                self.daily_status.configure(text=msg)
            if hasattr(self, "daily_apply_btn"):
                self.daily_apply_btn.configure(
                    state="normal" if (t["updates"] or preview["markers"]
                                       or preview.get("default_new_items")) else "disabled")
            return preview
        finally:
            store.close()

    def apply_daily_movement_import(self, confirm: bool = True):
        """Apply the previewed daily movement report (backed up)."""
        preview = self.daily_preview or self.preview_daily_movement()
        if not preview or preview.get("error"):
            return preview or {"error": "no daily movement preview"}
        t = preview["totals"]
        if confirm and not messagebox.askyesno(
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
        ):
            self.log("Daily movement apply cancelled.")
            return {"error": "cancelled"}
        self.barcode_dir = self.barcode_var.get().strip() or self.barcode_dir
        store = BridgeStore(self.store_path)
        try:
            res = dm.apply_daily_movement(
                preview, store, self.barcode_dir,
                spoilage_path=self._spoilage_db_path(),
                source_files=list(self.import_files) or [preview.get("source_file") or ""],
                actor="CoPOS Bridge")
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.log(f"ERROR applying daily movement: {exc}")
            if hasattr(self, "daily_status"):
                self.daily_status.configure(text=str(exc))
            return {"error": str(exc)}
        finally:
            store.close()
        msg = (f"Applied daily movement: {res['updated']} inventory row(s) updated, "
               f"{res.get('default_added', 0)} new item(s) added to Default, "
               f"{res['spoilage_reconciled']} spoilage lot set(s) reconciled, "
               f"{res['spoilage_markers']} marker change(s), "
               f"{res.get('negative', 0)} negative stock row(s)")
        self.log(msg)
        if hasattr(self, "daily_status"):
            self.daily_status.configure(text=msg)
        if hasattr(self, "daily_apply_btn"):
            self.daily_apply_btn.configure(state="disabled")
        self.daily_preview = None
        self.reload_export_preview()
        return res

    def _apply_daily_clicked(self):
        try:
            res = self.apply_daily_movement_import(confirm=True)
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.log(f"ERROR applying daily movement: {exc}")
            messagebox.showerror("Daily movement import failed", str(exc))
            return
        if res and "error" not in res:
            messagebox.showinfo(
                "Daily movement applied",
                f"Inventory rows updated: {res['updated']}\n"
                f"Spoilage lots reconciled: {res['spoilage_reconciled']}\n"
                f"Spoilage markers changed: {res['spoilage_markers']}\n"
                f"Backup: {res['backup_dir']}")

    def preview_import(self):
        """Import selected files into the staging store and build the merge plan."""
        if not self.import_files:
            self.log("Add CoPOS files before previewing an import.")
            return None
        try:
            selected_fields = self.selected_import_fields()
        except ValueError as exc:
            self.log(f"ERROR: {exc}")
            self.import_log_status.configure(text=str(exc))
            return None
        self.barcode_dir = self.barcode_var.get().strip() or self.barcode_dir
        mapping_path = self.mapping_var.get().strip() or self.mapping_path
        if mapping_path != self.mapping.path:
            self.mapping = tr.MappingConfig(mapping_path)
            self.mapping_path = mapping_path
        store = BridgeStore(self.store_path)
        try:
            collected_items: list[dict] = []
            movement_rows: list[dict] = []
            movement_top: list[dict] = []
            movement_label = "Movement preview — top 10 products"
            for path in self.import_files:
                kind = fmt.detect_kind(path)
                base = os.path.basename(path)
                if kind == "items":
                    if path.lower().endswith((".xlsx", ".xlsm")):
                        items, meta = tr.parse_copos_items_xlsx_file(path)
                        self.log(f"{base}: CoPOS XLSX parsed={len(items)} sheet={meta.get('sheet', '')}")
                    else:
                        items = tr.parse_copos_items_file(path)
                    collected_items.extend(items)
                    res = store.upsert_items(items, source_file=base)
                    self.log(f"{base}: items parsed={len(items)} added={res['added']} updated={res['updated']}")
                else:
                    res = tr.import_any_file(path, kind, store)
                    if res.get("error"):
                        self.log(f"{base}: {res['error']}")
                    else:
                        bits = ", ".join(f"{k}={v}" for k, v in res.items()
                                         if k in ("parsed", "added", "updated", "rows", "headers",
                                                  "lines", "parsed_transactions", "count_month"))
                        self.log(f"{base}: {kind} imported ({bits})")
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
                                    fmt.parse_movement_text(fmt._read_text(path)))
                            except OSError:
                                pass
            if movement_top:
                self._show_movement_top(movement_top, movement_label)
            if not collected_items and store.items():
                collected_items = [_stored_row_to_item(r) for r in store.items()]
                self.log(f"No item file selected; previewing {len(collected_items)} staged CoPOS items")
            try:
                catalog = tr.load_local_catalog(self.barcode_dir)
            except Exception as exc:  # noqa: BLE001 - shown in GUI
                self.log(f"ERROR loading local databases: {exc}")
                return None
            self.catalog = catalog
            full_catalog = catalog
            self._rebuild_db_scope()
            scope = self.selected_database_slugs()
            if scope == []:
                self.log("ERROR: Select at least one database in the import scope bar.")
                self.import_status.configure(text="No databases selected")
                return None
            catalog = tr.filter_catalog(catalog, scope) if scope is not None else catalog
            self.mapping.ensure_categories(self.catalog["categories"])
            cats_by_code = {c["code"]: dict(c) for c in store.categories()}
            plan = tr.build_import_plan(collected_items, catalog, self.mapping,
                                        cats_by_code, fields=selected_fields,
                                        db_slugs=scope)
            movement_default_items = []
            if movement_rows and self.movement_default_var.get():
                movement_default_items = tr.mvd.build_new_items(
                    movement_rows, tr.mvd.catalog_existing_keys(full_catalog),
                    source="movement")
            plan["movement_default_items"] = movement_default_items
            plan["movement_default_count"] = len(movement_default_items)
            if movement_default_items:
                self.log(f"New movement UPCs → Default database: "
                         f"{len(movement_default_items)} item(s) will be added "
                         f"({', '.join(it['upc'] for it in movement_default_items[:8])}"
                         f"{'…' if len(movement_default_items) > 8 else ''})")
            self.plan = plan
            self._plan_sig = self._plan_signature()
            self._render_plan(plan)
            return plan
        finally:
            store.close()

    def _render_plan(self, plan: dict):
        self.import_tree.delete(*self.import_tree.get_children())
        for e in plan["entries"]:
            copos = e.get("copos") or {}
            local = e.get("local") or {}
            status = e["status"]
            if e.get("conflicts"):
                tag = "conflict"
                status_label = "conflict"
            elif status == "matched":
                tag = "matched"
                status_label = "matched"
            else:
                tag = "new"
                status_label = "new"
            if e.get("conflicts"):
                action = "update: overwrite option needed for " + ", ".join(
                    c["field"] for c in e["conflicts"])
                if e.get("fill"):
                    action += "; fill " + ",".join(sorted(e["fill"].keys()))
            elif status == "matched":
                action = ("fill " + ",".join(sorted(e["fill"].keys()))) if e.get("fill") else "no field changes"
            else:
                action = "create in target database"
            if e.get("duplicates_copos"):
                action += f"; +{len(e['duplicates_copos'])} CoPOS duplicate(s)"
            self.import_tree.insert("", "end", tags=(tag,), values=(
                status_label, e["item_code"], copos.get("description", ""),
                local.get("title", ""), copos.get("description", ""),
                local.get("vendor", ""), copos.get("vendor_code", ""),
                _fmt_price(local.get("price")) if local else "",
                _fmt_price(copos.get("unit_srp")),
                _fmt_price(local.get("cost")) if local else "",
                _fmt_price(copos.get("unit_cost")),
                local.get("category", ""), e.get("copos_category_display", copos.get("category_code", "")),
                action))
        c = plan["counts"]
        fields_txt = tr.field_selection_label(plan.get("selected_fields"))
        default_txt = (f" · {plan['movement_default_count']} movement new → Default"
                       if plan.get("movement_default_count") else "")
        self.import_status.configure(
            text=f"{c['matched']} matched · {c['new']} new · {c['conflicts']} conflicts · "
                 f"{c['duplicate_copos']} CoPOS duplicates{default_txt}")
        self.import_log_status.configure(
            text=f"Fields: {fields_txt} · Preview: {len(plan['entries'])} CoPOS items compared "
                 f"against {plan['local_rows']} local rows. Conflict rows list differing fields; "
                 "check 'Overwrite existing fields' to replace them.")

    def apply_import(self):
        """Apply the current previewed plan (re-previews if files or fields changed)."""
        try:
            current_fields = self.selected_import_fields()
        except ValueError as exc:
            self.log(f"ERROR: {exc}")
            self.import_log_status.configure(text=str(exc))
            return {"error": str(exc)}
        if self.plan is None or self.plan.get("selected_fields") != current_fields:
            plan = self.preview_import()
            if plan is None:
                return {"error": "no import plan"}
        target_label = self.target_var.get().strip() or "copos-import"
        sig = self._plan_signature()
        if getattr(self, "_plan_sig", None) != sig:
            plan = self.preview_import()
            if plan is None:
                return {"error": "no import plan"}
        store = BridgeStore(self.store_path)
        try:
            res = tr.apply_import_plan(
                self.plan, self.barcode_dir, target_label=target_label,
                mapping=self.mapping, overwrite=self.overwrite_var.get(),
                overwrite_qty=self.overwrite_qty_var.get(),
                apply_new=self.apply_new_var.get(), store=store,
                movement_default_items=self.plan.get("movement_default_items") or [])
        finally:
            store.close()
        self.log(f"Applied import → target {os.path.basename(res['target_db'])}: "
                 f"{res['added']} added, {res['updated']} updated, {res['skipped']} skipped, "
                 f"{res.get('default_added', 0)} movement item(s) added to Default, "
                 f"{res['conflicts']} conflicts, {res['duplicates_copos']} CoPOS duplicates")
        self.log(f"  Fields applied: {tr.field_selection_label(res.get('fields'))}")
        self.log(f"  Backup saved to {res['backup_dir']}")
        self.import_status.configure(
            text=f"Applied: {res['added']} added · {res['updated']} updated · "
                 f"{res['skipped']} skipped · +{res.get('default_added', 0)} Default")
        # local DBs changed: refresh export preview quietly and clear plan
        self.plan = None
        self.reload_export_preview()
        return res

    def _apply_clicked(self):
        if self.plan is None:
            if not self.import_files:
                messagebox.showinfo("CoPOS Bridge", "Add CoPOS files first.")
                return
            self.preview_import()
        if self.plan is None:
            return
        if self.apply_new_var.get():
            new_count = int((self.plan.get("counts") or {}).get("new", 0) or 0)
            target_label = self.target_var.get().strip() or "copos-import"
            if not messagebox.askyesno(
                "Confirm new items",
                f"Are you sure you want to write {new_count} new items?\n\n"
                f"Target database for new items: {target_label}\n"
                "Untick 'Create new items' if you only want to update existing products.",
            ):
                self.log("Import cancelled — new items confirmation declined.")
                return
        try:
            res = self.apply_import()
        except Exception as exc:  # noqa: BLE001 - shown in GUI
            self.log(f"ERROR applying import: {exc}")
            messagebox.showerror("Import failed", str(exc))
            return
        if "error" not in res:
            messagebox.showinfo(
                "Import applied",
                f"Added {res['added']}, updated {res['updated']}, skipped {res['skipped']}.\n"
                f"Movement UPCs added to Default: {res.get('default_added', 0)}\n"
                f"Backup: {res['backup_dir']}")


class BackupsDialog(tk.Toplevel):
    """List recorded CoPOS import snapshots with Restore / Delete / Prune."""

    def __init__(self, app, base_dir: str):
        super().__init__(app)
        self.app = app
        self.base_dir = base_dir
        self.title("CoPOS Import Backups")
        self.geometry("960x460")
        self.minsize(720, 340)
        self.configure(bg=BG)
        self.ledger = bk.BackupLedger(base_dir)
        self.on_restored = None
        header = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        header.pack(fill="x")
        tk.Label(header, text="Import backups & restore", bg=PANEL, fg=INK,
                 font=(app.ui_font, 15, "bold")).pack(side="left", padx=12, pady=(8, 2))
        self.status_label = tk.Label(header, text="", bg=PANEL, fg=MUTED,
                                     font=(app.ui_font, 10))
        self.status_label.pack(side="right", padx=12, pady=(12, 4))
        tk.Label(self, text=f"Ledger: {self.ledger.ledger_path}", bg=BG, fg=MUTED,
                 font=(app.ui_font, 9), anchor="w").pack(fill="x", padx=14, pady=(6, 2))
        tree_wrap = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        tree_wrap.pack(fill="both", expand=True, padx=14, pady=(2, 6))
        cols = ("id", "created", "event", "kind", "target", "files", "summary")
        self.tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", selectmode="browse")
        self._col = dict(zip(cols, cols))
        for col, label, width in [
            ("id", "Backup id", 210), ("created", "Created (UTC)", 150),
            ("event", "Event", 80), ("kind", "Kind", 110),
            ("target", "Target", 160), ("files", "Files", 180),
            ("summary", "Summary", 220),
        ]:
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, anchor="w")
        yscroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        yscroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        actions = tk.Frame(self, bg=BG)
        actions.pack(fill="x", padx=14, pady=(0, 12))
        self.restore_btn = ttk.Button(actions, text="Restore selected…", style="Accent.TButton",
                                      command=self.restore_selected)
        self.restore_btn.pack(side="left")
        self.delete_btn = ttk.Button(actions, text="Delete selected…", command=self.delete_selected)
        self.delete_btn.pack(side="left", padx=6)
        self.prune_btn = ttk.Button(actions, text="Prune old (keep 20)", command=self.prune_old)
        self.prune_btn.pack(side="left", padx=6)
        ttk.Button(actions, text="Refresh", command=self.refresh).pack(side="left", padx=6)
        ttk.Button(actions, text="Close", command=self.destroy).pack(side="right")
        self._by_iid: dict[str, dict] = {}
        self.refresh()

    def refresh(self):
        records = [r for r in self.ledger.records(include_pruned=False)
                   if r.get("event") in ("import", "pre-restore")]
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self._by_iid = {}
        for idx, rec in enumerate(records):
            iid = f"b{idx}"
            self._by_iid[iid] = rec
            files = rec.get("files") or []
            names = ", ".join(os.path.basename(f.get("original", "")) for f in files if f.get("original"))
            summary = rec.get("summary") or {}
            bits = ", ".join(f"{k}={v}" for k, v in summary.items()
                             if k not in ("target_db",) and isinstance(v, (str, int, float, bool)))
            self.tree.insert("", "end", iid=iid, values=(
                rec.get("id", ""), rec.get("created_at", ""), rec.get("event", "import"),
                rec.get("kind", ""), os.path.basename(rec.get("target", "")),
                names or "(no existing files)", bits))
        self.status_label.configure(text=f"{len(records)} backup(s) · keep 20 per target")
        return records

    def _selected_record(self) -> dict | None:
        sel = self.tree.selection()
        if not sel:
            return None
        return self._by_iid.get(sel[0])

    def restore_selected(self, confirm: bool = True):
        rec = self._selected_record()
        if not rec:
            messagebox.showinfo("CoPOS Import Backups", "Select a backup to restore first.")
            return None
        return self.restore_id(rec["id"], confirm=confirm)

    def restore_id(self, backup_id: str, confirm: bool = True):
        rec = self.ledger.get(backup_id)
        if not rec:
            messagebox.showerror("CoPOS Import Backups", f"Backup {backup_id} was not found.")
            return None
        if confirm:
            ok = messagebox.askyesno(
                "Restore CoPOS import backup",
                f"Restore {rec.get('kind')} backup {backup_id}?\n\n"
                "The current state is snapshotted first, so this restore is itself reversible.\n"
                "It is best to close barcode-inventory before restoring local SQLite files.",
            )
            if not ok:
                return None
        try:
            res = self.ledger.restore(backup_id)
        except Exception as exc:  # noqa: BLE001
            self.app.log(f"ERROR restoring backup {backup_id}: {exc}")
            messagebox.showerror("Restore failed", str(exc))
            return None
        msg = (f"Restored {len(res.get('restored', []))} file(s); removed "
               f"{len(res.get('removed', []))} import-created file(s). Safety backup: "
               f"{res.get('safety_backup_id')}")
        self.app.log(f"Restored backup {backup_id}: {msg}")
        self.status_label.configure(text=msg)
        self.refresh()
        if self.on_restored is not None:
            try:
                self.on_restored(res)
            except Exception:
                pass
        elif hasattr(self.app, "reload_export_preview"):
            try:
                self.app.reload_export_preview()
            except Exception:
                pass
        return res

    def delete_selected(self, confirm: bool = True):
        rec = self._selected_record()
        if not rec:
            messagebox.showinfo("CoPOS Import Backups", "Select a backup to delete first.")
            return None
        if rec.get("event") == "restore":
            messagebox.showinfo("CoPOS Import Backups", "Restore history rows cannot be deleted.")
            return None
        if confirm:
            ok = messagebox.askyesno(
                "Delete CoPOS import backup",
                f"Delete backup {rec['id']}?\n{rec.get('backup_dir', '')}\n\n"
                "This removes the snapshot directory; the ledger row stays as history.",
            )
            if not ok:
                return None
        try:
            res = self.ledger.delete(rec["id"])
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Delete failed", str(exc))
            return None
        self.app.log(f"Deleted CoPOS import backup {rec['id']}")
        self.refresh()
        return res

    def prune_old(self, confirm: bool = True):
        if confirm:
            ok = messagebox.askyesno(
                "Prune old backups",
                "Keep only the 20 newest backup snapshots per target and remove older ones?")
            if not ok:
                return None
        pruned = self.ledger.prune(keep=bk.KEEP_DEFAULT)
        self.app.log(f"Pruned {len(pruned)} old CoPOS backup(s)")
        self.status_label.configure(text=f"Pruned {len(pruned)} old backup(s)")
        self.refresh()
        return pruned


def nz_yn(value, default="N"):
    s = str(value or "").strip().lower()
    if s in ("y", "yes", "true", "1"):
        return "Y"
    if s in ("n", "no", "false", "0"):
        return "N"
    return default


def _fmt_price(v):
    if v is None or v == "":
        return ""
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return str(v)


def _stored_row_to_item(row) -> dict:
    d = dict(row)
    raw = d.get("raw_json") or ""
    if raw:
        try:
            d["raw"] = json.loads(raw)
        except ValueError:
            pass
    return d


def _requested_legacy_tk(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ.get("GROCERY_UI", "").strip().lower()
    legacy = env in ("tk", "tkinter") or "--legacy-tk" in argv
    if "--legacy-tk" in argv:
        argv = [arg for arg in argv if arg != "--legacy-tk"]
    return legacy, argv


def main_tk(argv=None):
    import argparse
    p = argparse.ArgumentParser(description="CoPOS Bridge desktop UI")
    p.add_argument("--barcode-dir", help="barcode-inventory databases folder")
    p.add_argument("--mapping", help="mapping JSON path")
    p.add_argument("--store", help="staging store path")
    args = p.parse_args(argv)
    app = BridgeApp(barcode_dir=args.barcode_dir, mapping_path=args.mapping, store_path=args.store)
    app.mainloop()
    return 0


def main(argv=None):
    """Launch the PySide6 UI by default; Tk stays via --legacy-tk/GROCERY_UI=tk."""
    legacy, argv = _requested_legacy_tk(argv)
    if not legacy:
        try:
            from copos_bridge_qt.app import main as qt_main
        except ImportError as exc:
            print(f"PySide6 UI unavailable ({exc}); falling back to the legacy Tk UI.",
                  file=sys.stderr)
        else:
            return int(qt_main(argv) or 0)
    return main_tk(argv)


if __name__ == "__main__":
    raise SystemExit(main())
