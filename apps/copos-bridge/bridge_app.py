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
        self.amend_tab = ttk.Frame(self.notebook)
        self.notebook.add(self.export_tab, text="  Export → CoPOS  ")
        self.notebook.add(self.import_tab, text="  Import ← CoPOS  ")
        self.notebook.add(self.daily_close_tab, text="  Daily Close  ")
        self.notebook.add(self.sell_by_tab, text="  Sell-By Risk  ")
        self.notebook.add(self.amend_tab, text="  Amend CoPOS DB  ")
        self._build_export_tab()
        self._build_import_tab()
        self._build_daily_close_tab()
        self._build_sell_by_tab()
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
            var = tk.BooleanVar(value=True)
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
                 "Unit SRP → Price · Unit Cost → Cost · Inventory QOH → Qty. "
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
                    store=store)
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
