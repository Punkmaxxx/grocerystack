#!/usr/bin/env python3
"""Barcode Inventory Scanner (GUI) — modern-minimal Graphite + Teal design.

Built for a standard wireless barcode scanner in HID / keyboard-wedge
mode: the scanner types the UPC digits very fast and finishes with Enter.
That burst is detected by keystroke timing and treated as a scan no matter
which widget currently has focus. You can also click the entry box, type
or paste a UPC/EAN and press Enter.

Each new code is looked up online (UPCitemdb + Open Food Facts merged),
stored in SQLite, and every scan increments quantity_on_hand.

Databases are labeled (for example, one per grocery-store aisle). Pick a
label in the Database dropdown; "New database..." creates a labeled
database and switches to it, and "Edit databases..." opens a popup to
reorder, copy, rename, clear or delete labeled databases (Default is
protected from rename/delete). Each label is a file in the databases/
folder next to this script (``Canned Goods`` -> ``databases/canned-goods.db``).
"""

from __future__ import annotations

import argparse
import csv
import inspect
import io
import json
import os
import queue
import sys
import threading
import time
import urllib.request
import urllib.parse
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

import cloud_sync
import spoilage_bridge
import workflow_client
import workflow_ui
import data_quality as dq
from data_quality_ui import DataQualityDialog
import tkinter.font as tkfont

from inventory_db import (ALL_FIELDS, DEFAULT_CATEGORIES,
                          DEFAULT_DATABASE_LABEL, DatabaseRegistry,
                          CategoryRegistry, FLAG_FIELDS, INTEGER_FIELDS,
                          MAX_QUANTITY, PRICE_FIELDS, TEXT_FIELDS,
                          InventoryDB, coerce_flag_safe, csv_safe,
                          move_product_to_database,
                          display_label, gs1_verified_url, is_valid_gtin,
                          lookup_chain, normalize_code, slugify)

try:  # pillow is optional - details window still shows the image URL
    from PIL import Image, ImageTk
except Exception:
    Image = ImageTk = None


# ── modern-minimal Graphite + Teal style constants ───────────────────────────────────

class _FontCandidates(tuple):
    """Candidate font families; ``+ (size, ...)`` resolves an installed family.

    Tk accepts only one family in a font tuple.  Keeping the fallback list
    inside a tuple subclass preserves ``MAC["font"] + (11,)`` call sites while
    resolving the first installed family at widget/style creation time.
    """
    def __new__(cls, kind, candidates):
        obj = super().__new__(cls, candidates)
        obj.kind = kind
        return obj

    def __add__(self, other):
        return (font_family(self.kind),) + tuple(other)


MAC = {
    "bg": "#F6F7F8",            # window background
    "card": "#FFFFFF",          # card/panel background
    "sidebar": "#EEF0F2",       # secondary surface
    "accent": "#0F766E",        # restrained teal accent
    "accent_hover": "#0D5F59",
    "green": "#15803D",
    "red": "#B91C1C",
    "orange": "#B45309",
    "yellow": "#A16207",
    "text": "#111827",
    "secondary": "#5B6775",
    "tertiary": "#94A3B8",
    "border": "#DCE2E8",
    "separator": "#E8EDF1",
    "font": _FontCandidates("font", ("Adwaita Sans", "Inter", "Segoe UI", "Noto Sans", "DejaVu Sans", "sans-serif")),
    "mono": _FontCandidates("mono", ("Ubuntu Sans Mono", "JetBrains Mono", "DejaVu Sans Mono", "Consolas", "monospace")),
}

# ── Style setup ──────────────────────────────────────────────────────

def setup_mac_style(style: ttk.Style) -> None:
    """Configure ttk styles for the modern-minimal Graphite + Teal look."""
    style.theme_use("clam")

    # General
    style.configure(".", background=MAC["bg"], foreground=MAC["text"],
                     font=MAC["font"] + (12,))
    style.configure("TFrame", background=MAC["bg"])
    style.configure("TLabel", background=MAC["bg"], foreground=MAC["text"],
                     font=MAC["font"] + (12,))
    style.configure("Bold.TLabel", font=MAC["font"] + (12, "bold"))
    style.configure("Small.TLabel", font=MAC["font"] + (10,), foreground=MAC["secondary"])
    style.configure("Header.TLabel", font=MAC["font"] + (18, "bold"), foreground=MAC["text"],
                     background=MAC["bg"])
    style.configure("Subtitle.TLabel", font=MAC["font"] + (11,), foreground=MAC["secondary"],
                     background=MAC["bg"])

    # Buttons — modern-minimal rounded
    style.configure("TButton", font=MAC["font"] + (11,), padding=(14, 6),
                     background=MAC["card"], foreground=MAC["text"],
                     borderwidth=0, focusthickness=0)
    style.map("TButton",
              background=[("active", MAC["separator"]), ("pressed", MAC["tertiary"])],
              relief=[("pressed", "sunken")])

    style.configure("Accent.TButton", font=MAC["font"] + (11,), padding=(14, 6),
                     background=MAC["accent"], foreground="white",
                     borderwidth=0, focusthickness=0)
    style.map("Accent.TButton",
              background=[("active", MAC["accent_hover"]), ("pressed", "#0B4F4A")])

    # Entry / Combobox
    style.configure("TEntry", font=MAC["font"] + (13,), fieldbackground=MAC["card"],
                     borderwidth=1, relief="solid", padding=(8, 4))
    style.map("TEntry", fieldbackground=[("focus", "#FFFFFF")])

    style.configure("TCombobox", font=MAC["font"] + (12,), fieldbackground=MAC["card"],
                     borderwidth=1, relief="solid", padding=(6, 3),
                     arrowcolor=MAC["secondary"])
    style.map("TCombobox",
              fieldbackground=[("focus", "#FFFFFF")])

    # Treeview — table with alternating rows
    style.configure("Treeview", font=MAC["font"] + (12,), rowheight=30,
                     background=MAC["card"], fieldbackground=MAC["card"],
                     foreground=MAC["text"], borderwidth=0)
    style.configure("Treeview.Heading", font=MAC["font"] + (11,),
                     background=MAC["sidebar"], foreground=MAC["text"],
                     borderwidth=0, relief="flat", padding=(8, 6))
    style.map("Treeview",
              background=[("selected", MAC["accent"])],
              foreground=[("selected", "white")])
    style.map("Treeview.Heading",
              background=[("active", MAC["separator"])])

    # Scrollbar
    style.configure("TScrollbar", background=MAC["separator"],
                     troughcolor=MAC["bg"], borderwidth=0, arrowcolor=MAC["secondary"])
    style.map("TScrollbar", background=[("active", MAC["tertiary"])])

    # Labelframe
    style.configure("TLabelframe", background=MAC["bg"], borderwidth=0)
    style.configure("TLabelframe.Label", font=MAC["font"] + (12, "bold"),
                     background=MAC["bg"], foreground=MAC["text"])

    # Separator
    style.configure("TSeparator", background=MAC["separator"])


_FONT_FAMILY: dict[str, str] = {}


def font_family(kind: str) -> str:
    """First installed family from MAC[kind] ('font' or 'mono').

    Tk accepts only a SINGLE family in a font tuple -- passing the whole
    fallback tuple (e.g. MAC["mono"] + (13,)) raises TclError 'expected
    integer' -- so resolve one installed family once and cache it.
    """
    if kind in _FONT_FAMILY:
        return _FONT_FAMILY[kind]
    candidates = MAC["mono"] if kind == "mono" else MAC["font"]
    fallback = "Courier" if kind == "mono" else "Helvetica"
    try:
        available = set(tkfont.families())
    except Exception:
        return fallback  # no Tk root yet: don't cache
    pick = next((fam for fam in candidates if fam in available), fallback)
    _FONT_FAMILY[kind] = pick
    return pick


def is_rapid_sequence(times, max_gap: float = 0.08) -> bool:
    """True when every keystroke followed the previous within max_gap
    seconds. Scanners type in ~1-20 ms bursts; humans are much slower."""
    if len(times) < 2:
        return False
    return all(b - a <= max_gap for a, b in zip(times, times[1:]))


# ── Table sorting ────────────────────────────────────────────────────

NO_CATEGORY_LABEL = "— No category —"
ALL_DATABASES_LABEL = "All databases"

SORT_KEYS = {
    "upc": lambda r: (r.get("upc") or "").lower(),
    "title": lambda r: (r.get("title") or "").lower(),
    "brand": lambda r: (r.get("brand") or "").lower(),
    "category": lambda r: (r.get("category") or "").lower(),
    "size": lambda r: (r.get("size") or "").lower(),
    "srp": lambda r: float(r.get("srp") or 0),
    "cost": lambda r: float(r.get("cost") or 0),
    "qty": lambda r: int(r.get("quantity_on_hand") or 0),
    "status": lambda r: (r.get("lookup_status") or "").lower(),
    "database": lambda r: (r.get("_db_label") or "").lower(),
}


def fmt_price(value) -> str:
    if value is None or value == "":
        return ""
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


def sort_rows(rows, column, descending=False):
    """Return product rows sorted by a table column (case-insensitive, stable).

    Unknown columns return a shallow copy unchanged.
    """
    key = SORT_KEYS.get(column)
    if key is None:
        return list(rows)
    return sorted(rows, key=key, reverse=descending)


def needs_lookup_highlight(row: dict) -> bool:
    """True when a row should get the web-style "Not found" warning tint.

    Matches the web inventory table: highlight products whose lookup status is
    not "found", unless the product is marked as manually populated (ticking
    that box removes the Found / Not found highlight in the main table).
    """
    if coerce_flag_safe(row.get("manually_populated"), "manually_populated"):
        return False
    return (row.get("lookup_status") or "").strip().lower() != "found"


# ── Product detail popover ───────────────────────────────────────────

class DetailPopover(tk.Toplevel):
    """Editable product-details popover (opened by double-clicking a row).

    Every editable database field is shown as a text entry (or a text area
    for long text) prefilled with the current value.
    "Save changes" validates the values and writes them through the
    ``on_save(upc, fields) -> (ok, row_or_error)`` callback.
    """

    PRICE_FIELDS = ("srp", "cost")
    INTEGER_FIELDS = ("shelf_stock", "back_stock", "quantity_on_hand")
    FLAG_FIELDS = ("discontinued", "manually_populated")

    def __init__(self, parent, row: dict, on_refresh=None, on_save=None,
                 categories=None):
        super().__init__(parent)
        self.row = dict(row)
        self.on_refresh = on_refresh
        self.on_save = on_save
        self.categories = list(categories) if categories else \
            list(DEFAULT_CATEGORIES)
        self.title(f"{row['upc']} — Product Details")
        self.configure(bg=MAC["card"])
        self.resizable(True, True)
        self.minsize(660, 600)
        self.geometry("700x820")

        outer = tk.Frame(self, bg=MAC["card"], padx=20, pady=16)
        outer.pack(fill="both", expand=True)

        # Header: UPC + lookup badge + save status
        meta = tk.Frame(outer, bg=MAC["card"])
        meta.pack(fill="x", pady=(0, 8))
        tk.Label(meta, text=row["upc"], font=(font_family("mono"), 13),
                 fg=MAC["text"], bg=MAC["card"]).pack(side="left")
        self.badge_label = tk.Label(meta, text="", font=MAC["font"] + (10,),
                                    bg=MAC["card"])
        self.badge_label.pack(side="left", padx=(12, 0))
        self.discontinued_badge = tk.Label(
            meta, text="⛔ Discontinued", font=MAC["font"] + (10, "bold"),
            fg=MAC["orange"], bg=MAC["card"])
        if coerce_flag_safe(row.get("discontinued")):
            self.discontinued_badge.pack(side="left", padx=(10, 0))
        self.status_label = tk.Label(meta, text="",
                                     font=MAC["font"] + (10, "bold"),
                                     fg=MAC["green"], bg=MAC["card"])
        self.status_label.pack(side="right")

        ttk.Separator(outer, orient="horizontal").pack(fill="x", pady=(0, 10))

        # Editable form: label/entry pairs (two per row); long fields span.
        form = tk.Frame(outer, bg=MAC["card"])
        form.pack(fill="both", expand=True)
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        self.vars: dict[str, tk.StringVar] = {}
        self.text_widgets: dict[str, tk.Text] = {}

        def text_value(key):
            val = row.get(key)
            return "" if val is None else str(val)

        def price_value(key):
            val = row.get(key)
            if val is None or val == "":
                return ""
            try:
                return f"{float(val):g}"
            except (TypeError, ValueError):
                return str(val)

        def clear_status(event=None):
            self.status_label.configure(text="")

        def paste_with_selection(widget, event=None):
            """Paste replacing selected text (Tk's default inserts at cursor)."""
            try:
                clip = widget.clipboard_get()
            except tk.TclError:
                return "break"
            if isinstance(widget, tk.Text):
                try:
                    if widget.tag_ranges("sel"):
                        widget.delete("sel.first", "sel.last")
                except tk.TclError:
                    pass
                widget.insert("insert", clip)
            else:
                try:
                    if widget.selection_present():
                        widget.delete("sel.first", "sel.last")
                except tk.TclError:
                    pass
                widget.insert("insert", clip)
            clear_status()
            return "break"

        def bind_replace_paste(widget):
            for seq in ("<<Paste>>", "<Control-v>", "<Control-V>", "<Shift-Insert>"):
                try:
                    widget.bind(seq, lambda e, w=widget: paste_with_selection(w, e))
                except tk.TclError:
                    pass

        def make_entry(parent_frame, key, initial):
            var = tk.StringVar(value=initial)
            entry = tk.Entry(parent_frame, textvariable=var,
                             font=MAC["font"] + (11,),
                             bg="white", fg=MAC["text"],
                             relief="solid", borderwidth=1,
                             insertbackground=MAC["text"])
            entry.bind("<Key>", clear_status)
            bind_replace_paste(entry)
            self.vars[key] = var
            return entry

        def make_combo(parent_frame, key, initial, values):
            var = tk.StringVar(value=initial)
            combo = ttk.Combobox(parent_frame, textvariable=var,
                                 values=list(values), state="readonly",
                                 width=28, height=18,
                                 font=MAC["font"] + (11,))
            combo.bind("<Key>", clear_status)
            self.vars[key] = var
            return combo

        def make_text(parent_frame, key, initial, height, mono=False):
            widget = tk.Text(parent_frame, height=height, wrap="word",
                             font=((font_family("mono"), 10) if mono
                                   else MAC["font"] + (10,)),
                             bg="white", fg=MAC["text"],
                             relief="solid", borderwidth=1,
                             insertbackground=MAC["text"], padx=6, pady=4)
            widget.insert("1.0", initial)
            widget.bind("<Key>", clear_status)
            bind_replace_paste(widget)
            # Multiline fields keep Enter for newlines; Ctrl+Enter saves & closes.
            widget.bind("<Control-Return>",
                        lambda e: (self._save(close_after=True), "break")[1])
            widget.bind("<Control-KP_Enter>",
                        lambda e: (self._save(close_after=True), "break")[1])
            self.text_widgets[key] = widget
            return widget

        grid_row = 0

        def add_pair(left, right):
            nonlocal grid_row
            pairs = [left] + ([right] if right else [])
            for idx, (text, key) in enumerate(pairs):
                lcol, ecol = idx * 2, idx * 2 + 1
                tk.Label(form, text=text, font=MAC["font"] + (10, "bold"),
                         fg=MAC["secondary"], bg=MAC["card"], anchor="e").grid(
                    row=grid_row, column=lcol, sticky="e",
                    padx=(0, 4) if idx == 0 else (10, 4), pady=3)
                initial = (price_value(key) if key in self.PRICE_FIELDS
                           else text_value(key))
                if key == "category":
                    widget = make_combo(form, key, initial, self.categories)
                else:
                    widget = make_entry(form, key, initial)
                widget.grid(
                    row=grid_row, column=ecol, sticky="ew", pady=3,
                    padx=(0, 0) if (idx == 1 or not right) else (0, 4))
            grid_row += 1

        def add_full(text, key, widget_kind="entry", height=3, mono=False):
            nonlocal grid_row
            tk.Label(form, text=text, font=MAC["font"] + (10, "bold"),
                     fg=MAC["secondary"], bg=MAC["card"], anchor="e").grid(
                row=grid_row, column=0, sticky="e", padx=(0, 4), pady=3)
            if widget_kind == "entry":
                widget = make_entry(form, key, text_value(key))
            else:
                widget = make_text(form, key, text_value(key), height, mono)
            widget.grid(row=grid_row, column=1, columnspan=3, sticky="ew",
                        pady=3)
            grid_row += 1

        add_full("Product name", "title")
        add_pair(("Brand", "brand"), ("Vendor", "vendor"))
        add_pair(("Category", "category"), ("Size", "size"))
        add_pair(("GS1 category (GPC)", "gpc_category"),
                 ("Image URL", "image_url"))
        add_pair(("SRP", "srp"), ("Cost", "cost"))
        add_pair(("Shelf stock", "shelf_stock"), ("Back stock", "back_stock"))
        add_pair(("Quantity on hand", "quantity_on_hand"), None)
        self.discontinued_var = tk.BooleanVar(
            value=bool(coerce_flag_safe(row.get("discontinued"))))
        self.discontinued_check = tk.Checkbutton(
            form,
            text="Discontinued / no longer available (keep in database for reference)",
            variable=self.discontinued_var, command=clear_status,
            font=MAC["font"] + (11,), fg=MAC["text"], bg=MAC["card"],
            activebackground=MAC["card"], activeforeground=MAC["text"],
            selectcolor="white", anchor="w", cursor="hand2")
        self.discontinued_check.grid(
            row=grid_row, column=0, columnspan=4, sticky="w", pady=(2, 2))
        grid_row += 1
        self.manually_populated_var = tk.BooleanVar(
            value=bool(coerce_flag_safe(row.get("manually_populated"), "manually_populated")))
        self.manually_populated_check = tk.Checkbutton(
            form,
            text="Manually populated — hide the Found / Not found highlight in the main table",
            variable=self.manually_populated_var, command=clear_status,
            font=MAC["font"] + (11,), fg=MAC["text"], bg=MAC["card"],
            activebackground=MAC["card"], activeforeground=MAC["text"],
            selectcolor="white", anchor="w", cursor="hand2")
        self.manually_populated_check.grid(
            row=grid_row, column=0, columnspan=4, sticky="w", pady=(2, 2))
        grid_row += 1
        self.stock_warning_var = tk.StringVar(value="")
        self.stock_warning_label = tk.Label(
            form, textvariable=self.stock_warning_var,
            font=MAC["font"] + (10, "bold"), fg="#9A3412",
            bg="#FFEDD5", anchor="w", justify="left", wraplength=600,
            padx=8, pady=4)
        self.stock_warning_label.grid(row=grid_row, column=0, columnspan=4,
                                      sticky="ew", pady=(4, 2))
        self.stock_warning_label.grid_remove()
        grid_row += 1
        for key in ("shelf_stock", "back_stock", "quantity_on_hand"):
            if key in self.vars:
                self.vars[key].trace_add(
                    "write", lambda *_a: self._update_stock_warning())
        self._update_stock_warning()
        add_full("Description", "description", "text", 2)

        # Timestamps footer
        self.info_var = tk.StringVar(value="")
        tk.Label(outer, textvariable=self.info_var, font=MAC["font"] + (9,),
                 fg=MAC["secondary"], bg=MAC["card"], anchor="w",
                 justify="left", wraplength=640).pack(
            fill="x", pady=(8, 0))

        # Buttons row
        btn_row = tk.Frame(outer, bg=MAC["card"])
        btn_row.pack(fill="x", pady=(10, 0))
        self._mac_button(btn_row, "Save & close",
                         lambda: self._save(close_after=True),
                         primary=True).pack(side="left", padx=(0, 8))
        self._mac_button(btn_row, "Save changes",
                         self._save).pack(side="left", padx=(0, 8))
        image_url = urllib.parse.urlsplit(str(row.get("image_url") or "").strip())
        image_url = (image_url.geturl()
                     if image_url.scheme in ("http", "https") and image_url.netloc
                     else "")
        if image_url:
            self.image_btn = self._mac_button(
                btn_row, "Image",
                lambda u=image_url: webbrowser.open(u)
            )
            self.image_btn.pack(side="left", padx=(0, 8))
        if self.on_refresh:
            self._mac_button(btn_row, "Re-lookup",
                             lambda: self._do_refresh()).pack(
                side="left", padx=(0, 8))
        self._mac_button(
            btn_row, "GS1 lookup ↗",
            lambda: webbrowser.open(gs1_verified_url(self.row["upc"]))
        ).pack(side="left", padx=(0, 8))
        self._mac_button(btn_row, "Close", self.destroy).pack(side="right")

        # Optional thumbnail (fetched in a thread; Pillow only)
        self._img_label = None
        if image_url and Image is not None:
            self._img_label = tk.Label(outer, bg=MAC["card"])
            self._img_label.pack(pady=(8, 0))
            url = image_url

            def _show(data):
                if not self.winfo_exists():
                    return
                try:
                    img = Image.open(io.BytesIO(data))
                    img.thumbnail((180, 180))
                    photo = ImageTk.PhotoImage(img)
                    self._photo = photo
                    self._img_label.configure(image=photo, text="")
                except Exception:
                    pass

            def _fetch():
                try:
                    req = urllib.request.Request(
                        url, headers={"User-Agent": "BarcodeInventoryApp/1.0"})
                    data = urllib.request.urlopen(req, timeout=10).read()
                    self.after(0, lambda: _show(data))
                except Exception:
                    pass

            threading.Thread(target=_fetch, daemon=True).start()

        self._refresh_info()
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", self._on_enter_save)
        self.bind("<KP_Enter>", self._on_enter_save)
        self.lift()
        self.focus_set()

    # -- editing -----------------------------------------------------------
    @staticmethod
    def _short_ts(value) -> str:
        if not value:
            return "—"
        return str(value).replace("T", " ")[:19]

    def _update_stock_warning(self) -> None:
        """Warn when shelf_stock + back_stock != quantity_on_hand."""
        if not hasattr(self, "stock_warning_label"):
            return
        def parse(key):
            raw = str(self.vars.get(key).get() if key in self.vars else "").strip()
            return int(raw) if raw != "" else 0
        try:
            shelf = parse("shelf_stock")
            back = parse("back_stock")
            qty = parse("quantity_on_hand")
        except (TypeError, ValueError):
            self.stock_warning_var.set(
                "Shelf stock, back stock, and quantity on hand must be whole numbers.")
            self.stock_warning_label.grid()
            return
        if shelf + back != qty:
            self.stock_warning_var.set(
                f"⚠ Stock needs to be rechecked: shelf stock + back stock "
                f"({shelf + back}) does not match quantity on hand ({qty}). "
                f"Do a product recount.")
            self.stock_warning_label.grid()
        else:
            self.stock_warning_var.set("")
            self.stock_warning_label.grid_remove()

    def _refresh_info(self) -> None:
        r = self.row
        self.info_var.set(
            f"Added {self._short_ts(r.get('created_at'))}   ·   "
            f"Last scanned {self._short_ts(r.get('last_scanned_at'))}   ·   "
            f"Updated {self._short_ts(r.get('updated_at'))}")
        if coerce_flag_safe(r.get("manually_populated"), "manually_populated"):
            self.badge_label.configure(text="✎ Manually populated",
                                       fg=MAC["secondary"])
        elif r.get("lookup_status") == "found":
            self.badge_label.configure(text="✓ Identified online",
                                       fg=MAC["green"])
        else:
            self.badge_label.configure(text="? Not found online",
                                       fg=MAC["orange"])
        if coerce_flag_safe(r.get("discontinued")):
            if not self.discontinued_badge.winfo_manager():
                self.discontinued_badge.pack(side="left", padx=(10, 0))
        else:
            self.discontinued_badge.pack_forget()

    def _collect_fields(self) -> tuple[dict | None, str]:
        """Read the form widgets into a fields dict: (fields, error)."""
        fields: dict = {key: var.get() for key, var in self.vars.items()}
        for key, widget in self.text_widgets.items():
            fields[key] = widget.get("1.0", "end-1c")
        for key in self.PRICE_FIELDS:
            raw = fields.get(key, "").strip()
            if raw == "":
                fields[key] = None
            else:
                try:
                    val = float(raw.replace(",", "."))
                except ValueError:
                    return None, (f"{'SRP' if key == 'srp' else 'Cost'} "
                                  "must be a number (or left blank).")
                if val < 0:
                    return None, (f"{'SRP' if key == 'srp' else 'Cost'} "
                                  "cannot be negative.")
                fields[key] = val
        labels = {"quantity_on_hand": "Quantity on hand",
                  "shelf_stock": "Shelf stock", "back_stock": "Back stock"}
        for key in ("shelf_stock", "back_stock", "quantity_on_hand"):
            raw = str(fields.get(key, "")).strip()
            if raw == "" and key == "quantity_on_hand":
                return None, f"{labels[key]} must be a whole number."
            try:
                n = int(raw) if raw != "" else 0
            except (ValueError, OverflowError):
                return None, f"{labels[key]} must be a whole number."
            if n < -MAX_QUANTITY:
                return None, f"{labels[key]} is too small."
            if n > MAX_QUANTITY:
                return None, f"{labels[key]} is too large."
            fields[key] = n
        fields["discontinued"] = 1 if self.discontinued_var.get() else 0
        fields["manually_populated"] = 1 if self.manually_populated_var.get() else 0
        return fields, ""

    @classmethod
    def _values_differ(cls, key: str, first, second) -> bool:
        if key in cls.FLAG_FIELDS:
            return bool(coerce_flag_safe(first, key)) != bool(coerce_flag_safe(second, key))
        if key in cls.PRICE_FIELDS:
            def norm(v):
                if v is None or str(v).strip() == "":
                    return None
                try:
                    return round(float(v), 6)
                except (TypeError, ValueError):
                    return str(v)
            x, y = norm(first), norm(second)
            if x is None or y is None:
                return x != y
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                return abs(x - y) >= 1e-9
            return x != y
        if key == "quantity_on_hand" or key in cls.INTEGER_FIELDS:
            def inorm(v):
                if v is None or str(v).strip() == "":
                    return 0
                try:
                    return int(float(v))
                except (TypeError, ValueError):
                    return str(v).strip()
            return inorm(first) != inorm(second)
        return str(first if first is not None else "").strip() != \
            str(second if second is not None else "").strip()

    def _call_on_save(self, fields: dict, base_fields: dict):
        """Call on_save with base_fields when the callback supports it."""
        try:
            params = inspect.signature(self.on_save).parameters
        except (TypeError, ValueError):
            params = {}
        supports = "base_fields" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if supports:
            return self.on_save(self.row["upc"], fields, base_fields=base_fields)
        return self.on_save(self.row["upc"], fields)

    def _on_enter_save(self, event=None):
        """Enter / numpad Enter in single-line fields saves and closes the editor."""
        try:
            widget = self.focus_get()
        except tk.TclError:
            widget = None
        if isinstance(widget, tk.Text):
            return None  # Enter inserts a newline in multiline fields
        if isinstance(widget, (tk.Button, ttk.Button)):
            return None  # let button activation handle itself
        self._save(close_after=True)
        return "break"

    def _save(self, close_after: bool = False) -> None:
        """Validate the form and persist it through the on_save callback.

        ``Save changes`` keeps this window open (status shows Saved ✓);
        ``Save & close`` closes it only after a successful save.
        """
        fields, error = self._collect_fields()
        if error:
            messagebox.showwarning("Edit product", error, parent=self)
            return
        if self.on_save is None:
            return
        changed = {}
        base_fields = {}
        for key, value in fields.items():
            old = self.row.get(key)
            if self._values_differ(key, value, old):
                changed[key] = value
                base_fields[key] = old
        if not changed:
            if close_after:
                self.destroy()
            else:
                self.status_label.configure(text="No changes to save.")
            return
        ok, result = self._call_on_save(changed, base_fields)
        if not ok:
            messagebox.showerror("Edit product", str(result), parent=self)
            return
        self.row.update(result)
        self._refresh_info()
        self.status_label.configure(text="Saved ✓", fg=MAC["green"])
        if close_after:
            self.destroy()

    def _do_refresh(self):
        if self.on_refresh:
            self.on_refresh(self.row["upc"])
            self.destroy()

    @staticmethod
    def _mac_button(parent, text, command, primary=False):
        """Create a modern-minimal button (primary = filled accent button)."""
        if primary:
            btn = tk.Button(parent, text=text, command=command,
                            font=MAC["font"] + (11,),
                            bg=MAC["accent"], fg="white",
                            activebackground=MAC["accent_hover"],
                            activeforeground="white",
                            relief="flat", borderwidth=0,
                            padx=14, pady=4, cursor="hand2")
            btn.bind("<Enter>", lambda e: btn.configure(bg=MAC["accent_hover"]))
            btn.bind("<Leave>", lambda e: btn.configure(bg=MAC["accent"]))
            return btn
        btn = tk.Button(parent, text=text, command=command,
                        font=MAC["font"] + (11,),
                        bg=MAC["card"], fg=MAC["accent"],
                        activebackground=MAC["separator"],
                        activeforeground=MAC["accent"],
                        relief="flat", borderwidth=0,
                        padx=12, pady=4, cursor="hand2")
        btn.bind("<Enter>", lambda e: btn.configure(bg=MAC["separator"]))
        btn.bind("<Leave>", lambda e: btn.configure(bg=MAC["card"]))
        return btn


# ── Edit databases dialog ────────────────────────────────────────────

class EditDatabasesDialog(tk.Toplevel):
    """Popup for managing labeled databases: reorder, rename, delete.

    Creating a database stays on the main toolbar ("+ New database"); this
    dialog handles everything else. The list order here is the order shown
    in the Database dropdown and is persisted via DatabaseRegistry.set_order().
    The Default database can be reordered but not renamed or deleted.
    """

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.title("Edit databases")
        self.configure(bg=MAC["card"])
        self.geometry("480x460")
        self.minsize(440, 420)
        self.resizable(False, False)
        self.transient(parent)

        tk.Label(self, text="Edit databases", font=MAC["font"] + (16, "bold"),
                 fg=MAC["text"], bg=MAC["card"]).pack(anchor="w", padx=20,
                                                     pady=(18, 2))
        tk.Label(self,
                 text="Reorder with the arrows, copy a database, or select one "
                      "to rename, clear, or delete it. This order is the "
                      "Database dropdown order.",
                 font=MAC["font"] + (11,), fg=MAC["secondary"], bg=MAC["card"],
                 justify="left", wraplength=430).pack(anchor="w", padx=20,
                                                      pady=(0, 10))

        list_frame = tk.Frame(self, bg=MAC["card"])
        list_frame.pack(fill="both", expand=True, padx=20)
        self.listbox = tk.Listbox(
            list_frame, font=MAC["font"] + (12,), bg=MAC["card"], fg=MAC["text"],
            selectbackground=MAC["accent"], selectforeground="white",
            relief="solid", borderwidth=1, highlightthickness=0,
            activestyle="none", exportselection=False)
        self.listbox.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(list_frame, orient="vertical",
                               command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listbox.bind("<<ListboxSelect>>", lambda e: self._update_info())
        self.listbox.bind("<Double-1>", lambda e: self._rename_ui())

        self.info_var = tk.StringVar(value="")
        tk.Label(self, textvariable=self.info_var, font=MAC["font"] + (10,),
                 fg=MAC["secondary"], bg=MAC["card"], anchor="w").pack(
            fill="x", padx=20, pady=(6, 0))

        btns = tk.Frame(self, bg=MAC["card"])
        btns.pack(fill="x", padx=20, pady=(10, 16))
        row1 = tk.Frame(btns, bg=MAC["card"])
        row1.pack(fill="x")
        self._btn(row1, "↑ Move up", self._move_up, MAC["text"]).pack(
            side="left", padx=(0, 4))
        self._btn(row1, "↓ Move down", self._move_down, MAC["text"]).pack(
            side="left", padx=(0, 4))
        self._btn(row1, "Rename…", self._rename_ui, MAC["text"]).pack(
            side="left", padx=(0, 4))
        self._btn(row1, "Copy database", self._copy_ui, MAC["text"]).pack(
            side="left", padx=(0, 4))
        self._btn(row1, "Done", self.destroy, MAC["accent"]).pack(side="right")
        row2 = tk.Frame(btns, bg=MAC["card"])
        row2.pack(fill="x", pady=(6, 0))
        self._btn(row2, "Clear entries", self._clear_ui, MAC["orange"]).pack(
            side="left", padx=(0, 4))
        self._btn(row2, "Delete…", self._delete_ui, MAC["red"]).pack(side="left")

        self._reload()
        self.bind("<Escape>", lambda e: self.destroy())
        self.update_idletasks()
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.listbox.focus_set()

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def _btn(parent, text, command, fg):
        btn = tk.Button(parent, text=text, command=command,
                        font=MAC["font"] + (11,), bg=MAC["card"], fg=fg,
                        activebackground=MAC["separator"], activeforeground=fg,
                        relief="flat", borderwidth=0,
                        padx=9, pady=3, cursor="hand2")
        btn.bind("<Enter>", lambda e, b=btn: b.configure(bg=MAC["separator"]))
        btn.bind("<Leave>", lambda e, b=btn: b.configure(bg=MAC["card"]))
        return btn

    def _selected_label(self) -> str | None:
        sel = self.listbox.curselection()
        return self.listbox.get(sel[0]) if sel else None

    def _reload(self, select: str | None = None) -> None:
        labels = self.app.registry.list_labels()
        self.listbox.delete(0, "end")
        for lbl in labels:
            self.listbox.insert("end", lbl)
        if labels:
            target = 0
            if select:
                for i, lbl in enumerate(labels):
                    if slugify(lbl) == slugify(select):
                        target = i
                        break
            self.listbox.selection_set(target)
            self.listbox.see(target)
        self._update_info()

    def _update_info(self) -> None:
        label = self._selected_label()
        if not label:
            self.info_var.set("")
            return
        s = self.app.database_stats(label)
        current = ("  ·  current"
                   if slugify(label) == slugify(self.app.label) else "")
        self.info_var.set(
            f"{s['products']} products  ·  {s['units']} units on hand{current}")

    # -- reorder ---------------------------------------------------------
    def _move(self, delta: int) -> None:
        sel = self.listbox.curselection()
        if not sel:
            return
        i = sel[0]
        labels = list(self.app.registry.list_labels())
        j = i + delta
        if j < 0 or j >= len(labels):
            return
        labels[i], labels[j] = labels[j], labels[i]
        self.app.registry.set_order(labels)
        self._reload(select=labels[j])
        self.app._refresh_db_choices()
        self.app._log(f"Database order: {', '.join(labels)}")

    def _move_up(self) -> None:
        self._move(-1)

    def _move_down(self) -> None:
        self._move(1)

    # -- copy ------------------------------------------------------------
    def _copy_ui(self) -> None:
        label = self._selected_label()
        if not label:
            return
        target = self.app.registry.copy_target(label)
        ok, message = self.app.copy_database(label)
        self._reload(select=target if ok else label)
        if not ok:
            messagebox.showerror("Copy database", message, parent=self)

    # -- clear entries ---------------------------------------------------
    def _clear_ui(self) -> None:
        label = self._selected_label()
        if not label:
            return
        s = self.app.database_stats(label)
        if s["products"] == 0:
            messagebox.showinfo(
                "Clear entries",
                f"Database '{label}' has no entries to clear.",
                parent=self)
            return
        confirmed = messagebox.askyesno(
            "Clear entries",
            f"Clear all entries from database '{label}'?\n\n"
            f"{s['products']} products and {s['units']} units on hand will be "
            f"removed. The database itself is kept.\n\n"
            "This cannot be undone.",
            icon="warning", default="no", parent=self)
        if not confirmed:
            self.app._log(f"Clear entries in '{label}' cancelled.")
            return
        ok, removed = self.app.clear_database(label)
        self._reload(select=label)
        if not ok:
            messagebox.showerror("Clear entries",
                                 f"Could not clear '{label}'.",
                                 parent=self)

    # -- rename ----------------------------------------------------------
    def _rename_ui(self) -> None:
        old = self._selected_label()
        if not old:
            return
        if slugify(old) == DEFAULT_DATABASE_LABEL:
            messagebox.showwarning(
                "Rename database",
                "The Default database is protected and cannot be renamed.",
                parent=self)
            return
        new = self._ask_label("Rename database", f"New label for '{old}':", old)
        if not new or slugify(new) == slugify(old):
            return
        ok, message = self.app.rename_database(old, new)
        self._reload(select=new if ok else old)
        if not ok:
            messagebox.showerror("Rename database", message, parent=self)

    def _ask_label(self, title: str, prompt: str, initial: str = "") -> str | None:
        """Small modal prompt returning the entered label, or None."""
        dialog = tk.Toplevel(self)
        dialog.title(title)
        dialog.configure(bg=MAC["card"])
        dialog.geometry("380x165")
        dialog.resizable(False, False)
        dialog.transient(self)

        tk.Label(dialog, text=prompt, font=MAC["font"] + (12,),
                 fg=MAC["text"], bg=MAC["card"], anchor="w").pack(
            fill="x", padx=20, pady=(18, 6))
        entry_box = tk.Entry(dialog, font=MAC["font"] + (13,),
                             relief="solid", borderwidth=1)
        entry_box.pack(fill="x", padx=20, pady=4)
        entry_box.insert(0, initial)
        entry_box.select_range(0, "end")

        result = {"label": None}

        def ok():
            text = entry_box.get().strip()
            if not text:
                messagebox.showwarning(title, "Enter a label first.",
                                       parent=dialog)
                return
            result["label"] = text
            dialog.destroy()

        btn_row = tk.Frame(dialog, bg=MAC["card"])
        btn_row.pack(fill="x", padx=20, pady=(12, 0))
        save_btn = tk.Button(btn_row, text="Save", command=ok,
                             font=MAC["font"] + (11,), bg=MAC["accent"],
                             fg="white", relief="flat", borderwidth=0,
                             padx=12, pady=4, cursor="hand2")
        save_btn.pack(side="right")
        save_btn.bind("<Enter>", lambda e: save_btn.configure(bg=MAC["accent_hover"]))
        save_btn.bind("<Leave>", lambda e: save_btn.configure(bg=MAC["accent"]))
        cancel_btn = tk.Button(btn_row, text="Cancel", command=dialog.destroy,
                               font=MAC["font"] + (11,), bg=MAC["card"],
                               fg=MAC["secondary"], relief="flat", borderwidth=0,
                               padx=12, pady=4, cursor="hand2")
        cancel_btn.pack(side="right", padx=(0, 6))
        cancel_btn.bind("<Enter>", lambda e: cancel_btn.configure(bg=MAC["separator"]))
        cancel_btn.bind("<Leave>", lambda e: cancel_btn.configure(bg=MAC["card"]))

        entry_box.bind("<Return>", lambda e: ok())
        dialog.bind("<Escape>", lambda e: dialog.destroy())
        dialog.update_idletasks()
        try:
            dialog.grab_set()
        except tk.TclError:
            pass
        entry_box.focus_set()
        dialog.wait_window()
        try:
            self.grab_set()  # nested dialog destroyed: restore modal grab
        except tk.TclError:
            pass
        return result["label"]

    # -- delete ----------------------------------------------------------
    def _delete_ui(self) -> None:
        label = self._selected_label()
        if not label:
            return
        if slugify(label) == DEFAULT_DATABASE_LABEL:
            messagebox.showwarning(
                "Delete database",
                "The Default database is protected and cannot be deleted.",
                parent=self)
            return
        s = self.app.database_stats(label)
        confirmed = messagebox.askyesno(
            "Delete database",
            f"Delete database '{label}'?\n\n"
            f"{s['products']} products and {s['units']} units on hand will be "
            f"permanently removed.\n\n"
            f"File: {self.app.registry.path_for(label)}\n\n"
            "This cannot be undone.",
            icon="warning", default="no", parent=self)
        if not confirmed:
            self.app._log(f"Delete database '{label}' cancelled.")
            return
        ok, message = self.app.delete_database(label)
        self._reload(select=None)
        if not ok:
            messagebox.showerror("Delete database", message, parent=self)


# ── Audit inventory popup ───────────────────────────────────────────

class InventoryAuditDialog(tk.Toplevel):
    """Override stock count dialog for Audit inventory mode.

    Step 1: type the newly counted overall stock and press Enter / Review
    override.  Step 2: explicitly confirm the override after reviewing the
    current → new Barcode Inventory split and the Spoilage Tracker dated stock
    total for this UPC.  When the new total conflicts with the dated spoilage
    total (or could not be checked), step 3 asks for a Spoilage check with a
    direct button that opens the desktop Spoilage Tracker Inventory check
    prefilled for this UPC.  Nothing is saved until Confirm override; Cancel,
    Escape, window close and turning the mode off discard the count.  A
    scanner burst while the entry field is focused queues the next UPC to open
    after confirmation/save (no silent auto-save timer).
    """

    def __init__(self, app, code: str, row: dict, spoilage: dict | None = None):
        super().__init__(app.root)
        self.app = app
        self.code = code
        self.row = dict(row)
        self.spoilage = (spoilage if isinstance(spoilage, dict)
                         else app._spoilage_stock_for(code))
        self._closed = False
        self._focus_id = None
        self._scanner_active = False
        self._scanner_digits: list[str] = []
        self._last_digit_t: float | None = None
        self._run_digits: list[str] = []
        self._run_start_value = str(self.row.get("quantity_on_hand") or 0)
        self._value: int | None = None
        self._reason = "enter"
        self._next_code: str | None = None
        self._saving = False
        self.stage = "entry"

        fam = font_family("font")
        mono = font_family("mono")
        self.title("Audit inventory — Override stock count")
        self.configure(bg=MAC["card"])
        self.transient(app.root)
        self.resizable(False, False)

        outer = tk.Frame(self, bg=MAC["card"], padx=20, pady=16)
        outer.pack(fill="both", expand=True)

        tk.Label(outer, text="AUDIT INVENTORY · OVERRIDE STOCK COUNT",
                 font=(fam, 11, "bold"), fg=MAC["green"], bg=MAC["card"],
                 anchor="w").pack(fill="x")
        title = self.row.get("title") or "(unknown product)"
        tk.Label(outer, text=title, font=(fam, 14, "bold"),
                 fg=MAC["text"], bg=MAC["card"], anchor="w",
                 wraplength=470, justify="left").pack(fill="x", pady=(4, 0))
        meta_parts = [self.code]
        for key in ("brand", "size", "category"):
            val = self.row.get(key)
            if val:
                meta_parts.append(str(val))
        tk.Label(outer, text=" · ".join(meta_parts), font=(fam, 11,),
                 fg=MAC["secondary"], bg=MAC["card"], anchor="w",
                 wraplength=470, justify="left").pack(fill="x", pady=(2, 8))

        old_qty = int(self.row.get("quantity_on_hand") or 0)
        old_shelf = int(self.row.get("shelf_stock") or 0)
        old_back = int(self.row.get("back_stock") or 0)
        self.current_var = tk.StringVar(
            value=(f"Barcode Inventory stock: {old_qty} units total "
                   f"(Shelf {old_shelf} · Backstock {old_back})"))
        tk.Label(outer, textvariable=self.current_var, font=(fam, 10,),
                 fg=MAC["text"], bg=MAC["card"], anchor="w",
                 wraplength=470, justify="left").pack(fill="x")
        self.spoilage_var = tk.StringVar(value=self._spoilage_text())
        tk.Label(outer, textvariable=self.spoilage_var, font=(fam, 10,),
                 fg=MAC["secondary"], bg=MAC["card"], anchor="w",
                 wraplength=470, justify="left").pack(fill="x", pady=(2, 0))
        tk.Frame(outer, bg=MAC["separator"], height=1).pack(
            fill="x", pady=(10, 10))

        self.body = tk.Frame(outer, bg=MAC["card"])
        self.body.pack(fill="both", expand=True)

        # ── Stage 1: entry
        self.entry_frame = tk.Frame(self.body, bg=MAC["card"])
        tk.Label(self.entry_frame, text="New overall units on hand",
                 font=(fam, 12, "bold"), fg=MAC["text"],
                 bg=MAC["card"], anchor="w").pack(fill="x")
        qty_row = tk.Frame(self.entry_frame, bg=MAC["card"])
        qty_row.pack(fill="x", pady=(4, 0))
        self.qty_var = tk.StringVar(value=str(old_qty))
        self.qty_entry = tk.Entry(
            qty_row, textvariable=self.qty_var, font=(fam, 18,),
            width=10, justify="center", relief="solid", borderwidth=1,
            highlightthickness=0)
        self.qty_entry.pack(side="left")
        tk.Label(self.entry_frame,
                 text=("Enter reviews the override · nothing saves until "
                       "Confirm override · Cancel/Escape discard · scanning "
                       "next UPC queues it after confirmation"),
                 font=(fam, 10,), fg=MAC["secondary"], bg=MAC["card"],
                 anchor="w", wraplength=470, justify="left").pack(
            fill="x", pady=(8, 0))
        self.error_var = tk.StringVar(value="")
        tk.Label(self.entry_frame, textvariable=self.error_var,
                 font=(fam, 10,), fg=MAC["orange"], bg=MAC["card"],
                 anchor="w", justify="left", wraplength=470).pack(
            fill="x", pady=(4, 0))
        entry_btns = tk.Frame(self.entry_frame, bg=MAC["card"])
        entry_btns.pack(fill="x", pady=(10, 0))
        self.save_btn = self._button(entry_btns, "Review override (Enter)",
                                     lambda: self._review("enter"),
                                     primary=True)
        self.save_btn.pack(side="right", padx=(8, 0))
        self._button(entry_btns, "Cancel", self._cancel_dialog).pack(side="right")

        # ── Stage 2: confirm override
        self.confirm_frame = tk.Frame(self.body, bg=MAC["card"])
        tk.Label(self.confirm_frame, text="Confirm override stock count",
                 font=(fam, 13, "bold"), fg=MAC["text"],
                 bg=MAC["card"], anchor="w").pack(fill="x")
        self.confirm_summary_var = tk.StringVar(value="")
        tk.Label(self.confirm_frame, textvariable=self.confirm_summary_var,
                 font=(mono, 10), fg=MAC["text"], bg=MAC["bg"],
                 anchor="w", justify="left", padx=10, pady=8,
                 wraplength=460).pack(fill="x", anchor="w", pady=(6, 6))
        self.confirm_warning_var = tk.StringVar(value="")
        self.confirm_warning_label = tk.Label(
            self.confirm_frame, textvariable=self.confirm_warning_var,
            font=(fam, 10,), fg=MAC["orange"], bg=MAC["bg"], anchor="w",
            justify="left", wraplength=460, padx=8, pady=6)
        self.confirm_error_var = tk.StringVar(value="")
        tk.Label(self.confirm_frame, textvariable=self.confirm_error_var,
                 font=(fam, 10,), fg=MAC["red"], bg=MAC["card"],
                 anchor="w", justify="left", wraplength=460).pack(
            fill="x", pady=(4, 0))
        confirm_btns = tk.Frame(self.confirm_frame, bg=MAC["card"])
        confirm_btns.pack(fill="x", pady=(10, 0))
        self.confirm_btn = self._button(
            confirm_btns, "Confirm override", self._confirm_override,
            primary=True)
        self.confirm_btn.pack(side="right", padx=(8, 0))
        self._button(confirm_btns, "Cancel", self._cancel_dialog).pack(side="right")
        self._button(confirm_btns, "Back", self._back_to_entry).pack(
            side="right", padx=(0, 6))

        # ── Stage 3: spoilage check needed
        self.spoilage_frame = tk.Frame(self.body, bg=MAC["card"])
        tk.Label(self.spoilage_frame, text="Spoilage check needed",
                 font=(fam, 13, "bold"), fg=MAC["orange"],
                 bg=MAC["card"], anchor="w").pack(fill="x")
        self.spoilage_prompt_var = tk.StringVar(value="")
        tk.Label(self.spoilage_frame, textvariable=self.spoilage_prompt_var,
                 font=(fam, 10,), fg=MAC["text"], bg=MAC["bg"],
                 anchor="w", justify="left", padx=10, pady=8,
                 wraplength=460).pack(fill="x", anchor="w", pady=(6, 6))
        self.spoilage_error_var = tk.StringVar(value="")
        tk.Label(self.spoilage_frame, textvariable=self.spoilage_error_var,
                 font=(fam, 10,), fg=MAC["red"], bg=MAC["card"],
                 anchor="w", justify="left", wraplength=460).pack(
            fill="x", pady=(2, 0))
        spoilage_btns = tk.Frame(self.spoilage_frame, bg=MAC["card"])
        spoilage_btns.pack(fill="x", pady=(10, 0))
        self.open_spoilage_btn = self._button(
            spoilage_btns, "Open Spoilage Tracker check ↗",
            self._open_spoilage_check, primary=True)
        self.open_spoilage_btn.pack(side="right", padx=(8, 0))
        self._button(spoilage_btns, "Close",
                     self._close_spoilage_prompt).pack(side="right")

        self.qty_entry.bind("<KeyPress>", self._on_entry_key)
        self.qty_entry.bind("<Return>", self._on_return)
        self.qty_entry.bind("<KP_Enter>", self._on_return)
        self.confirm_btn.bind("<Return>", self._on_return)
        self.confirm_btn.bind("<KP_Enter>", self._on_return)
        self.open_spoilage_btn.bind("<Return>", self._on_return)
        self.open_spoilage_btn.bind("<KP_Enter>", self._on_return)
        self.bind("<Escape>", lambda e: self._cancel_dialog())
        self.protocol("WM_DELETE_WINDOW", self._cancel_dialog)
        self.bind("<Return>", self._on_return)
        self.bind("<KP_Enter>", self._on_return)

        self._show_stage("entry")
        self.update_idletasks()
        try:
            x = app.root.winfo_rootx() + max(
                0, (app.root.winfo_width() - self.winfo_reqwidth()) // 2)
            y = app.root.winfo_rooty() + max(
                0, (app.root.winfo_height() - self.winfo_reqheight()) // 3)
            self.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass
        try:
            self.grab_set()
        except tk.TclError:
            pass

    def _button(self, parent, text, command, primary=False):
        return tk.Button(
            parent, text=text, command=command, font=MAC["font"] + (11,),
            bg=MAC["green"] if primary else MAC["card"],
            fg="white" if primary else MAC["text"],
            relief="flat", borderwidth=0, padx=14, pady=5,
            highlightbackground=MAC["border"], cursor="hand2")

    def _spoilage_ok(self) -> bool:
        return bool(isinstance(self.spoilage, dict) and self.spoilage.get("ok"))

    def _spoilage_text(self) -> str:
        sp = self.spoilage
        if not isinstance(sp, dict):
            return "Spoilage Tracker dated stock: unavailable."
        if not sp.get("ok"):
            return ("Spoilage Tracker dated stock unavailable"
                    + (f" ({sp.get('error')})" if sp.get("error") else "") + ".")
        return (f"Spoilage Tracker dated stock: {int(sp.get('total') or 0)} units total "
                f"(Shelf {int(sp.get('shelf') or 0)} · Backstock {int(sp.get('backstock') or 0)})")

    def _planned_split(self, value: int) -> dict:
        old_back = max(0, int(self.row.get("back_stock") or 0))
        old_shelf = max(0, int(self.row.get("shelf_stock") or 0))
        old_qty = int(self.row.get("quantity_on_hand") or 0)
        if int(value) < 0:
            back, shelf = 0, int(value)
        else:
            back = max(0, min(old_back, int(value)))
            shelf = max(0, int(value) - back)
        return {"prev_qty": old_qty, "prev_shelf": old_shelf,
                "prev_back": old_back, "shelf": shelf, "back": back,
                "total": int(value)}

    def _conflict(self, value: int) -> bool:
        if not self._spoilage_ok():
            return True
        return int(self.spoilage.get("total") or 0) != value

    def _confirm_summary_text(self) -> str:
        value = int(self._value or 0)
        split = self._planned_split(value)
        return (
            f"Product: {self.row.get('title') or '(unknown product)'}\n"
            f"UPC/EAN: {self.code}\n"
            f"Barcode Inventory stock: {split['prev_qty']} → {value} units total\n"
            f"Shelf {split['prev_shelf']} → {split['shelf']} · "
            f"Backstock {split['prev_back']} → {split['back']}\n"
            f"{self._spoilage_text()}"
        )

    def _confirm_warning_text(self) -> str:
        value = int(self._value or 0)
        sp = self.spoilage if isinstance(self.spoilage, dict) else {}
        if not sp.get("ok"):
            return ("Spoilage Tracker dated stock could not be checked"
                    + (f" ({sp.get('error')})" if sp.get("error") else "")
                    + ". Confirming still saves the Barcode Inventory override; "
                      "if Spoilage Tracker cannot be updated automatically, a "
                      "Spoilage check is offered to verify expiration dates.")
        dated = int(sp.get("total") or 0)
        if dated != value:
            diff = value - dated
            return (f"Count conflict: the new total ({value} units) differs "
                    f"from Spoilage Tracker dated stock by "
                    f"{'+' if diff > 0 else ''}{diff} units (Spoilage total "
                    f"{dated}). Confirming will update Spoilage Tracker stock "
                    "to the new total and preserve existing expiration dates "
                    "(earliest lots are reduced first when decreasing).")
        return ""

    def _spoilage_prompt_text(self) -> str:
        value = int(self._value or 0)
        split = self._planned_split(value)
        sp = self.spoilage if isinstance(self.spoilage, dict) else {}
        if sp.get("ok"):
            dated = (f" Spoilage Tracker currently has "
                     f"{int(sp.get('total') or 0)} dated units "
                     f"(Shelf {int(sp.get('shelf') or 0)} · "
                     f"Backstock {int(sp.get('backstock') or 0)}).")
        else:
            dated = (" Spoilage Tracker dated stock could not be checked"
                     + (f" ({sp.get('error')})" if sp.get("error") else "") + ".")
        return (
            f"Barcode Inventory stock for {self.row.get('title') or self.code} "
            f"was overridden to {value} units (Shelf {split['shelf']} · "
            f"Backstock {split['back']}).{dated} Spoilage Tracker could not "
            "be synced automatically. Run a Spoilage check for this item to "
            "verify expiration dates for the new total."
        )

    def _show_stage(self, stage: str) -> None:
        self.stage = stage
        for frame in (self.entry_frame, self.confirm_frame, self.spoilage_frame):
            frame.pack_forget()
        if stage == "entry":
            self.entry_frame.pack(fill="both", expand=True)
            self.after(20, self._focus_entry)
        elif stage == "confirm":
            self.confirm_summary_var.set(self._confirm_summary_text())
            warn = self._confirm_warning_text()
            self.confirm_warning_var.set(warn)
            if warn:
                self.confirm_warning_label.pack(fill="x", pady=(0, 6))
            else:
                self.confirm_warning_label.pack_forget()
            self.confirm_error_var.set("")
            self.confirm_frame.pack(fill="both", expand=True)
            self.after(20, self._focus_button, self.confirm_btn)
        else:
            self.spoilage_prompt_var.set(self._spoilage_prompt_text())
            self.spoilage_error_var.set("")
            self.spoilage_frame.pack(fill="both", expand=True)
            self.after(20, self._focus_button, self.open_spoilage_btn)

    def _focus_entry(self) -> None:
        if self._closed:
            return
        try:
            self.qty_entry.focus_set()
            self.qty_entry.selection_range(0, "end")
            self.qty_entry.icursor("end")
        except tk.TclError:
            pass

    def _focus_button(self, btn) -> None:
        if self._closed:
            return
        try:
            btn.focus_set()
        except tk.TclError:
            pass

    def _reset_run(self) -> None:
        self._last_digit_t = None
        self._run_digits = []

    def _on_entry_key(self, event):
        ch = event.char or ""
        if not (len(ch) == 1 and ch.isdigit()):
            self._reset_run()
            return None
        now = time.monotonic()
        if self._scanner_active:
            self._scanner_digits.append(ch)
            self._last_digit_t = now
            return "break"
        if self._last_digit_t is not None and now - self._last_digit_t <= 0.08:
            self._run_digits.append(ch)
            if len(self._run_digits) >= 8:
                self.qty_var.set(self._run_start_value)
                self._scanner_active = True
                self._scanner_digits = list(self._run_digits)
                self._last_digit_t = now
                try:
                    self.app._buf, self.app._times = [], []
                except Exception:
                    pass
                return "break"
            self._last_digit_t = now
            return None
        self._run_start_value = self.qty_var.get()
        self._run_digits = [ch]
        self._last_digit_t = now
        return None

    def _on_return(self, event=None):
        if self._closed:
            return "break"
        if self.stage == "entry":
            if self._scanner_active:
                next_code = "".join(self._scanner_digits)
                self._scanner_active = False
                self._scanner_digits = []
                self._reset_run()
                self._review("scan", next_code if len(next_code) >= 8 else None)
            else:
                self._review("enter")
            return "break"
        if self.stage == "confirm":
            self._confirm_override()
            return "break"
        if self.stage == "spoilage":
            self._close_spoilage_prompt()
            return "break"
        return "break"

    def _review(self, reason: str = "enter", next_code: str | None = None) -> bool:
        if self._closed or self._saving:
            return False
        raw = self.qty_var.get().strip()
        valid = bool(raw) and raw.isdigit()
        if not valid:
            if reason == "scan":
                self.app._log(f"{self.code}: audit inventory — no valid units "
                              f"entered; stock unchanged.")
                self._close_dialog(focus=True)
                if next_code:
                    self.app._handle_code(next_code)
                return False
            self.error_var.set("Enter units on hand as a whole number (0 or more).")
            return False
        value = int(raw)
        if value > 100000000:
            self.error_var.set("Units on hand is too large (max 100,000,000).")
            return False
        self.error_var.set("")
        self._value = value
        self._reason = reason
        self._next_code = next_code
        self._show_stage("confirm")
        return True

    def _back_to_entry(self) -> None:
        if self._closed or self._saving:
            return
        self._show_stage("entry")

    def _confirm_override(self, event=None):
        if self._closed or self._saving or self.stage != "confirm":
            return "break"
        if self._value is None:
            return "break"
        value = int(self._value)
        old = int(self.row.get("quantity_on_hand") or 0)
        self._saving = True
        try:
            self.app.db.set_quantity(self.code, value)
        except Exception as exc:
            self._saving = False
            self.confirm_error_var.set(f"Override failed: {exc}")
            self.app._log(f"{self.code}: audit inventory override failed: {exc}")
            return "break"
        self._saving = False
        try:
            self.row = self.app.db.get(self.code) or self.row
        except Exception:
            pass
        self.app._log(
            f"{self.code}  {self.row.get('title') or '(unknown product)'}  "
            f"audit inventory override — stock {old} → {value} (confirmed)")
        try:
            self.app.refresh_list(prefer_code=self.code)
        except Exception:
            pass
        split = self._planned_split(value)
        mirror_res = None
        mirror_fn = getattr(self.app, "_reconcile_spoilage_stock", None)
        if callable(mirror_fn):
            try:
                mirror_res = mirror_fn(
                    self.code, split["shelf"], split["back"], value, create=True)
            except Exception as exc:
                mirror_res = {"ok": False, "error": str(exc)}
        if isinstance(mirror_res, dict) and mirror_res.get("ok"):
            self.spoilage = {
                **(self.spoilage if isinstance(self.spoilage, dict) else {}),
                "ok": True, "available": True,
                "shelf": int(mirror_res.get("shelf", split["shelf"]) or 0),
                "backstock": int(mirror_res.get("backstock", split["back"]) or 0),
                "total": int(mirror_res.get("total", value) or 0),
            }
        if self._conflict(value):
            self._show_stage("spoilage")
            return "break"
        next_code = self._next_code
        self._close_dialog(focus=True)
        if next_code:
            self.app._handle_code(next_code)
        return "break"

    def _open_spoilage_check(self, event=None):
        if self._closed or self._value is None:
            return "break"
        value = int(self._value)
        split = self._planned_split(value)
        ok, msg = self.app._open_spoilage_check(
            self.code, split["shelf"], split["back"], value)
        if not ok:
            self.spoilage_error_var.set(msg)
            return "break"
        self._close_dialog(focus=True)
        return "break"

    def _close_spoilage_prompt(self, event=None):
        if self._closed:
            return "break"
        next_code = self._next_code
        self._close_dialog(focus=True)
        if next_code:
            self.app._handle_code(next_code)
        return "break"

    def _cancel_dialog(self, event=None):
        if self._closed:
            return "break"
        self._close_dialog(focus=True)
        return "break"

    def close_for_new_scan(self) -> None:
        # Explicit confirmation is required now: switching modes/databases or
        # opening another audit item never silently saves an unconfirmed count.
        self._cancel_dialog()

    def _close_dialog(self, focus: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        if self._focus_id:
            try:
                self.after_cancel(self._focus_id)
            except tk.TclError:
                pass
        if getattr(self.app, "_inventory_audit_popup", None) is self:
            self.app._inventory_audit_popup = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass
        try:
            self.app._buf, self.app._times = [], []
        except Exception:
            pass
        if focus and getattr(self.app, "inventory_audit_mode", False):
            try:
                self.app.scan_entry.focus_set()
            except Exception:
                pass


class SyncDataDialog(tk.Toplevel):
    """Ask how the local catalog copy should sync with the cloud catalog."""

    MODES = (
        ("merge", "Merge both ways (recommended)",
         "Add local new items to the cloud AND bring cloud new items into local. "
         "Existing items are never overwritten and cloud quantities are untouched."),
        ("override", "Override cloud with local (push deletes & moves)",
         "Make the cloud catalog match this computer: local products overwrite/add to "
         "cloud, cloud-only products and extra cloud databases are removed, and moved "
         "items leave their old database. Cloud backup is saved locally first."),
        ("push", "Add local new items to cloud only",
         "Upload items/databases present in your local copy but missing from the cloud. "
         "Existing cloud items and quantities are not changed."),
        ("pull", "Bring cloud new items into local only",
         "Download items/databases scanned on another device that are missing locally. "
         "Existing local items and quantities are not changed."),
        ("wipe", "Wipe local & refresh from cloud",
         "Back up local database files, then completely replace the local catalog with "
         "the cloud copy (recovery/corruption or fresh device setup). Cloud is untouched."),
    )

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self._running = False
        self._closed = False
        self._events = queue.Queue()
        self._poll_id = None
        cfg = cloud_sync.load_cloud_config()
        self.title("Sync Data")
        self.configure(bg=MAC["card"])
        self.transient(app.root)
        self.resizable(False, False)

        outer = tk.Frame(self, bg=MAC["card"], padx=22, pady=16)
        outer.pack(fill="both", expand=True)
        tk.Label(outer, text="Sync Data", font=MAC["font"] + (16, "bold"),
                 fg=MAC["text"], bg=MAC["card"], anchor="w").pack(fill="x")
        tk.Label(outer,
                 text="How do you want to sync this computer's catalog copy with the cloud catalog?",
                 font=MAC["font"] + (11,), fg=MAC["secondary"], bg=MAC["card"],
                 anchor="w").pack(fill="x", pady=(2, 10))

        self.mode_var = tk.StringVar(value="merge")
        for value, title, desc in self.MODES:
            row = tk.Frame(outer, bg=MAC["card"])
            row.pack(fill="x", pady=(0, 7))
            rb = tk.Radiobutton(
                row, text=title, variable=self.mode_var, value=value,
                font=MAC["font"] + (12, "bold"), fg=MAC["text"], bg=MAC["card"],
                activebackground=MAC["card"], selectcolor=MAC["card"],
                anchor="w", cursor="hand2")
            rb.pack(fill="x")
            tk.Label(row, text=desc, font=MAC["font"] + (10,),
                     fg=MAC["secondary"], bg=MAC["card"], anchor="w",
                     justify="left", wraplength=560).pack(fill="x", padx=(24, 0))

        conn = tk.Frame(outer, bg=MAC["card"])
        conn.pack(fill="x", pady=(8, 2))
        tk.Label(conn, text="Cloud URL:", font=MAC["font"] + (10,),
                 fg=MAC["secondary"], bg=MAC["card"]).grid(row=0, column=0, sticky="w")
        self.url_var = tk.StringVar(value=cfg.url or cloud_sync.DEFAULT_CLOUD_URL)
        tk.Entry(conn, textvariable=self.url_var, font=MAC["font"] + (11,),
                 width=42).grid(row=0, column=1, sticky="we", padx=(8, 0))
        tk.Label(conn, text="Sync token:", font=MAC["font"] + (10,),
                 fg=MAC["secondary"], bg=MAC["card"]).grid(row=1, column=0,
                                                           sticky="w", pady=(6, 0))
        self.token_var = tk.StringVar(value=cfg.token)
        tk.Entry(conn, textvariable=self.token_var, show="•",
                 font=MAC["font"] + (11,), width=42).grid(row=1, column=1,
                                                          sticky="we", padx=(8, 0), pady=(6, 0))
        tk.Label(conn,
                 text="Stored only in the git-ignored cloud-sync.json (mode 0600) for this computer.",
                 font=MAC["font"] + (9,), fg=MAC["tertiary"], bg=MAC["card"],
                 anchor="w").grid(row=2, column=1, sticky="w", padx=(8, 0), pady=(2, 0))

        self.status_var = tk.StringVar(value="Ready.")
        tk.Label(outer, textvariable=self.status_var, font=MAC["font"] + (10,),
                 fg=MAC["text"], bg=MAC["card"], anchor="w", justify="left",
                 wraplength=600).pack(fill="x", pady=(10, 0))
        self.error_var = tk.StringVar(value="")
        tk.Label(outer, textvariable=self.error_var, font=MAC["font"] + (10,),
                 fg=MAC["orange"], bg=MAC["card"], anchor="w", justify="left",
                 wraplength=600).pack(fill="x", pady=(2, 8))

        btns = tk.Frame(outer, bg=MAC["card"])
        btns.pack(fill="x")
        self.close_btn = tk.Button(
            btns, text="Close", command=self.destroy,
            font=MAC["font"] + (11,), bg=MAC["separator"], fg=MAC["text"],
            relief="flat", borderwidth=0, padx=14, pady=4, cursor="hand2")
        self.close_btn.pack(side="right", padx=(6, 0))
        self.run_btn = tk.Button(
            btns, text="Run Sync", command=self._run,
            font=MAC["font"] + (11, "bold"), bg=MAC["accent"], fg="white",
            relief="flat", borderwidth=0, padx=16, pady=4, cursor="hand2")
        self.run_btn.pack(side="right")

        self.bind("<Escape>", lambda e: self.destroy())
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.update_idletasks()
        try:
            x = app.root.winfo_rootx() + max(
                0, (app.root.winfo_width() - self.winfo_reqwidth()) // 2)
            y = app.root.winfo_rooty() + max(
                0, (app.root.winfo_height() - self.winfo_reqheight()) // 3)
            self.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass
        try:
            self.grab_set()
        except tk.TclError:
            pass

    def _set_status(self, text: str) -> None:
        try:
            self.status_var.set(text)
        except tk.TclError:
            pass

    def destroy(self) -> None:
        self._closed = True
        if self._poll_id:
            try:
                self.after_cancel(self._poll_id)
            except Exception:
                pass
            self._poll_id = None
        if getattr(self.app, "_sync_data_dialog", None) is self:
            self.app._sync_data_dialog = None
        super().destroy()

    def _poll_events(self) -> None:
        self._poll_id = None
        if self._closed:
            return
        done = False
        try:
            while True:
                ev = self._events.get_nowait()
                if not ev:
                    continue
                kind = ev[0]
                if kind == "status":
                    self._set_status(str(ev[1]))
                elif kind == "done":
                    done = True
                    self._done(ev[1], ev[2], ev[3])
        except queue.Empty:
            pass
        except tk.TclError:
            return
        if not done and not self._closed:
            try:
                self._poll_id = self.after(40, self._poll_events)
            except tk.TclError:
                pass

    def _run(self) -> None:
        if self._running:
            return
        url = self.url_var.get().strip().rstrip("/")
        token = self.token_var.get().strip()
        if not url or not token:
            self.error_var.set("Enter the cloud URL and sync token first.")
            return
        mode = self.mode_var.get()
        if mode == "wipe":
            if not messagebox.askyesno(
                    "Wipe local & refresh",
                    "Back up all local databases, then completely replace the local "
                    "catalog with the cloud copy?\n\nCloud data is not affected.",
                    parent=self):
                return
        if mode == "override":
            if not messagebox.askyesno(
                    "Override cloud with local",
                    "Make the cloud catalog match this computer?\n\n"
                    "• Local products overwrite/add to the cloud (including edits and quantities)\n"
                    "• Cloud products missing locally are deleted (moved sources, pruned items)\n"
                    "• Cloud databases missing locally are removed\n"
                    "• A backup of the current cloud catalog is saved locally first\n\n"
                    "Use this after reorganizing/moving items or pruning locally.",
                    parent=self):
                return
        try:
            cloud_sync.save_cloud_config(url, token)
        except OSError as exc:
            self.error_var.set(f"Could not save cloud sync settings: {exc}")
            return
        cfg = cloud_sync.CloudConfig(url=url, token=token)
        self.error_var.set("")
        self._running = True
        self.run_btn.configure(state="disabled")
        self.close_btn.configure(state="disabled")
        self._set_status("Starting sync…")
        if mode == "wipe":
            self.app._cloud_sync_before_wipe()
        threading.Thread(target=self._worker, args=(mode, cfg), daemon=True).start()
        self._poll_id = self.after(40, self._poll_events)

    def _worker(self, mode: str, cfg) -> None:
        progress = lambda msg: self._events.put(("status", msg))
        try:
            try:
                self.app._cloud_pause_for_manual()
            except Exception:
                pass
            if mode == "push":
                result = cloud_sync.push_local_additions(self.app.registry, cfg, progress=progress)
            elif mode == "pull":
                result = cloud_sync.pull_cloud_additions(self.app.registry, cfg, progress=progress)
            elif mode == "merge":
                result = cloud_sync.merge_catalogs(self.app.registry, cfg, progress=progress)
            elif mode == "override":
                result = cloud_sync.override_cloud_catalog(self.app.registry, cfg, progress=progress)
            else:
                result = cloud_sync.wipe_local_refresh(self.app.registry, cfg, progress=progress)
            error = None
        except Exception as exc:
            result = None
            error = str(exc)
        self._events.put(("done", mode, result, error))
        if self._closed:
            # The dialog was closed while the worker ran; make sure the
            # background adapter resumes even if _done is never delivered.
            try:
                self.app._cloud_resume_after_manual()
            except Exception:
                pass

    def _done(self, mode: str, result, error) -> None:
        self._running = False
        try:
            try:
                self.run_btn.configure(state="normal")
                self.close_btn.configure(state="normal")
            except tk.TclError:
                return
            if error:
                self.error_var.set(f"Sync failed: {error}")
                self._set_status("Sync did not complete.")
                self.app._log(f"Sync Data ({mode}) failed: {error}")
                if mode == "wipe":
                    self.app._reopen_db_after_sync()
                return
            summary = cloud_sync.summarize_result(mode, result)
            self._set_status(summary)
            self.app._log("Sync Data — " + summary)
            self.app._reopen_db_after_sync()
        finally:
            try:
                self.app._cloud_resume_after_manual()
            except Exception:
                pass


# ── Live Mode conflict dialog + mirror DB wrapper ─────────────────────

class LiveConflictDialog(tk.Toplevel):
    """Alert + two choices when a cloud item changed on another device."""

    def __init__(self, app, data: dict):
        super().__init__(app.root)
        self.app = app
        self.choice = "keep"
        self.data = data or {}
        self._closed = False
        self.title("Item changed elsewhere")
        self.configure(bg=MAC["card"])
        self.transient(app.root)
        self.resizable(False, False)
        outer = tk.Frame(self, bg=MAC["card"], padx=22, pady=16)
        outer.pack(fill="both", expand=True)
        tk.Label(outer, text="⚠ This item is being edited/added elsewhere",
                 font=MAC["font"] + (13, "bold"), fg=MAC["orange"],
                 bg=MAC["card"], anchor="w").pack(fill="x")
        msg = self.data.get("message") or "This item was changed on another device."
        tk.Label(outer, text=msg, font=MAC["font"] + (11,),
                 fg=MAC["text"], bg=MAC["card"], anchor="w",
                 wraplength=520, justify="left").pack(fill="x", pady=(6, 4))
        c = self.data.get("conflict") or {}
        prod = self.data.get("product") or self.data.get("entry") or {}
        bits = []
        if prod.get("title"):
            bits.append(str(prod.get("title")))
        if prod.get("upc") or c.get("upc"):
            bits.append(f"UPC {prod.get('upc') or c.get('upc')}")
        if prod.get("id"):
            bits.append(f"entry #{prod.get('id')}")
        if prod.get("expiration_date"):
            bits.append(f"expires {prod.get('expiration_date')} · qty {prod.get('quantity')}")
        if prod.get("quantity_on_hand") is not None:
            bits.append(f"current qty {prod.get('quantity_on_hand')}")
        if c.get("updated_by"):
            bits.append(f"last changed by {c.get('updated_by')}")
        if c.get("expected_rev") is not None and c.get("current_rev") is not None:
            bits.append(f"rev {c.get('expected_rev')} → {c.get('current_rev')}")
        tk.Label(outer, text=" · ".join(bits), font=MAC["font"] + (10,),
                 fg=MAC["secondary"], bg=MAC["card"], anchor="w",
                 wraplength=520, justify="left").pack(fill="x", pady=(0, 6))
        conflicts = self.data.get("conflicts")
        if isinstance(conflicts, list) and conflicts:
            lines = []
            for item in conflicts:
                if not isinstance(item, dict):
                    continue
                label = item.get("label") or str(item.get("field") or "").replace("_", " ")
                yours = item.get("base_value")
                theirs = item.get("current_value")
                who = item.get("updated_by") or ""
                lines.append(
                    f"• {label}: yours “{yours if yours is not None else '—'}” · "
                    f"theirs “{theirs if theirs is not None else '—'}”"
                    + (f" · {who}" if who else ""))
            if lines:
                tk.Label(outer, text="\n".join(lines), font=MAC["font"] + (10,),
                         fg=MAC["text"], bg=MAC["card"], anchor="w",
                         wraplength=520, justify="left").pack(fill="x", pady=(0, 8))
        tk.Label(outer,
                 text="Keep existing data keeps the other device's values for the "
                      "conflicting field(s) and saves your other changes. Force this "
                      "add/edit overwrites the conflicting field(s) with your change.",
                 font=MAC["font"] + (10,), fg=MAC["secondary"], bg=MAC["card"],
                 anchor="w", wraplength=520, justify="left").pack(fill="x", pady=(0, 10))
        btns = tk.Frame(outer, bg=MAC["card"])
        btns.pack(fill="x")
        keep_btn = tk.Button(btns, text="Keep existing data", command=lambda: self._pick("keep"),
                             font=MAC["font"] + (11,), bg=MAC["separator"], fg=MAC["text"],
                             relief="flat", borderwidth=0, padx=14, pady=5, cursor="hand2")
        keep_btn.pack(side="right", padx=(8, 0))
        force_btn = tk.Button(btns, text="Force this add/edit", command=lambda: self._pick("force"),
                              font=MAC["font"] + (11, "bold"), bg=MAC["orange"], fg="white",
                              relief="flat", borderwidth=0, padx=14, pady=5, cursor="hand2")
        force_btn.pack(side="right")
        self.bind("<Escape>", lambda e: self._pick("keep"))
        self.protocol("WM_DELETE_WINDOW", lambda: self._pick("keep"))
        self.update_idletasks()
        try:
            x = app.root.winfo_rootx() + max(0, (app.root.winfo_width() - self.winfo_reqwidth()) // 2)
            y = app.root.winfo_rooty() + max(0, (app.root.winfo_height() - self.winfo_reqheight()) // 3)
            self.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.after(20, keep_btn.focus_set)

    def _pick(self, choice: str) -> None:
        if self._closed:
            return
        self._closed = True
        self.choice = choice
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass


class LiveInventoryDB(InventoryDB):
    """SQLite mirror database whose mutations go through the cloud API."""

    def __init__(self, path: str, app):
        super().__init__(path)
        self.app = app

    def update_fields(self, code, fields, base_fields=None, history=True):
        return self.app._live_update_fields(code, fields, base_fields=base_fields)

    def set_quantity(self, code, quantity, history=True):
        return self.app._live_set_quantity(code, quantity)

    def delete(self, code, history=True):
        return self.app._live_delete_product(code)


class UndoHistoryDialog(tk.Toplevel):
    """Modal query window listing the last ten edits for this desktop user."""

    def __init__(self, parent, db, on_undone=None):
        super().__init__(parent)
        self.db = db
        self.on_undone = on_undone
        self._by_iid: dict[str, int] = {}
        self.title("Undo recent changes")
        self.configure(bg=MAC["bg"])
        self.transient(parent)
        self.geometry("840x380")
        self.minsize(640, 320)

        wrap = tk.Frame(self, bg=MAC["bg"])
        wrap.pack(fill="both", expand=True, padx=18, pady=16)

        tk.Label(
            wrap, text="Undo a recent database change",
            font=MAC["font"] + (17, "bold"), fg=MAC["text"], bg=MAC["bg"],
        ).pack(anchor="w")
        actor = db.history_actor()
        self.who_var = tk.StringVar(
            value=f"Showing the last 10 edits by {actor} in this database. "
                  "Select one or more changes (Ctrl/Shift-click) to undo."
        )
        tk.Label(wrap, textvariable=self.who_var, font=MAC["font"] + (11,),
                 fg=MAC["secondary"], bg=MAC["bg"]).pack(anchor="w", pady=(3, 10))

        table = tk.Frame(wrap, bg=MAC["bg"])
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(
            table, columns=("when", "change"), show="headings",
            height=6, selectmode="extended",
        )
        self.tree.heading("when", text="When", anchor="w")
        self.tree.heading("change", text="Change", anchor="w")
        self.tree.column("when", width=160, minwidth=120, stretch=False, anchor="w")
        self.tree.column("change", width=600, minwidth=260, stretch=True, anchor="w")
        yscroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        self.status_var = tk.StringVar(value="")
        self.status_label = tk.Label(
            wrap, textvariable=self.status_var, font=MAC["font"] + (11,),
            fg=MAC["secondary"], bg=MAC["bg"], justify="left", wraplength=760,
        )
        self.status_label.pack(anchor="w", pady=(8, 8))

        buttons = tk.Frame(wrap, bg=MAC["bg"])
        buttons.pack(fill="x")
        self.undo_btn = tk.Button(
            buttons, text="Undo selected change(s)", command=self._undo_selected,
            font=MAC["font"] + (11, "bold"), bg=MAC["accent"], fg="white",
            relief="flat", borderwidth=0, padx=14, pady=5, cursor="hand2",
            state="disabled",
        )
        self.undo_btn.pack(side="left")
        self.undo_btn.bind("<Enter>", lambda e: self.undo_btn.configure(
            bg=MAC["accent_hover"]) if str(self.undo_btn["state"]) != "disabled" else None)
        self.undo_btn.bind("<Leave>", lambda e: self.undo_btn.configure(bg=MAC["accent"]))
        tk.Button(
            buttons, text="Close", command=self.destroy,
            font=MAC["font"] + (11,), bg=MAC["card"], fg=MAC["text"],
            relief="flat", borderwidth=0, padx=14, pady=5, cursor="hand2",
        ).pack(side="right")

        self.bind("<Escape>", lambda _e: self.destroy())
        self.refresh()
        self._focus_job = self.after(30, self._focus_dialog)

    def destroy(self) -> None:
        try:
            self.after_cancel(self._focus_job)
        except Exception:
            pass
        super().destroy()

    def _focus_dialog(self) -> None:
        try:
            self.focus_force()
            self.tree.focus_set()
        except tk.TclError:
            pass

    def refresh(self) -> None:
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self._by_iid.clear()
        entries = self.db.recent_edits(limit=10)
        if not entries:
            self.status_var.set(
                f"No recent edits by {self.db.history_actor()} in this database."
            )
            self.status_label.configure(fg=MAC["secondary"])
            self.undo_btn.configure(state="disabled")
            return
        for entry in entries:
            iid = f"h{entry['id']}"
            when = str(entry.get("created_at") or "").replace("T", " ")[:19]
            summary = entry.get("summary") or entry.get("action") or ""
            self.tree.insert("", "end", iid=iid, values=(when, summary))
            self._by_iid[iid] = int(entry["id"])
        self.status_var.set(
            f"{len(entries)} recent edit(s). Select one or more (Ctrl/Shift-click) "
            "and press Undo selected change(s)."
        )
        self.status_label.configure(fg=MAC["secondary"])
        self.undo_btn.configure(state="disabled")

    def _on_select(self, _event=None) -> None:
        selection = self.tree.selection()
        self.undo_btn.configure(state="normal" if selection else "disabled")

    def _undo_selected(self) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        ids = [self._by_iid[iid] for iid in selection if iid in self._by_iid]
        if not ids:
            return
        self.undo_btn.configure(state="disabled")
        ok, message = self.db.undo_history_entries(ids)
        self.status_var.set(message)
        self.status_label.configure(fg=(MAC["green"] if ok else MAC["red"]))
        if self.on_undone is not None:
            try:
                self.on_undone(ok, message)
            except Exception:
                pass
        if ids:
            self.refresh()
            self.status_var.set(message)
            self.status_label.configure(fg=(MAC["green"] if ok else MAC["red"]))


# ── Main app ─────────────────────────────────────────────────────────

class ScannerApp:
    def __init__(self, root: tk.Tk, db_path=None, registry=None,
                 label=None, sync_background=None, sync_interval=None,
                 spoilage_db_path=None):
        self.root = root
        self.spoilage_db_path = spoilage_db_path
        self.registry = registry or DatabaseRegistry()
        self._local_registry = self.registry
        self.category_reg = CategoryRegistry(base_dir=self.registry.base_dir)
        self.live_mode: bool = False
        self.cloud_agent = None
        self._cloud_events: queue.Queue = queue.Queue()
        self._cloud_interval = sync_interval
        if db_path is not None:
            self.label = DatabaseRegistry.label_for_path(db_path)
        else:
            self.label = display_label(slugify(label)) if label else \
                display_label(DEFAULT_DATABASE_LABEL)
        self.workflow_client = workflow_client.WorkflowClient(
            repo_dir=Path(__file__).resolve().parent)
        self.workflow_window = None
        self._workflow_switching = False
        try:
            self.workflow_client._load_state()
            self.workflow_identity = self.workflow_client.identity
        except Exception:
            self.workflow_identity = None
        if self.workflow_identity:
            allowed_wf = self._workflow_allowed_labels(sorted(self.registry.list_labels(), key=str.casefold))
            if allowed_wf and self.label not in allowed_wf:
                self.label = allowed_wf[0]
        self._init_cloud_agent(db_path, sync_background)
        if db_path is not None:
            self.db = self.registry.open_path(db_path)
        else:
            self.db = self._open_label_db(self.label)
        self.db_path = self.db.path
        self._results: queue.Queue = queue.Queue()
        # Per-database FIFO lookup queue: each job carries its database slug
        # so switching/creating databases never cancels a pending backlog.
        # Pending markers are also persisted in each database file
        # (pending_lookups table) so an app restart resumes unfinished work.
        self._lookup_queue: queue.Queue = queue.Queue()
        self._pending_jobs: dict[str, dict[str, dict]] = {}
        self._buf: list[str] = []
        self._times: list[float] = []
        self._last_scan = (None, 0.0)
        self.audit_lost_mode: bool = False
        self.audit_product_mode: bool = False
        self.inventory_audit_mode: bool = False
        self._all_databases_mode: bool = False
        self._all_rows: list[dict] = []
        self._audit_marks: dict[str, dict[str, set[str]]] = {}
        self._inventory_audit_popup = None
        self._sync_data_dialog = None
        self._live_registry = None
        self._live_cfg = None
        self._live_q: queue.Queue = queue.Queue()
        self._live_results: queue.Queue = queue.Queue()
        self._live_paused = threading.Event()
        self._live_paused.set()
        self._live_pending = 0
        self._live_relookup_codes: set[str] = set()
        self._live_resolving = False
        self._live_refreshing = False
        self._live_refresh_id = None
        self._sort_col: str | None = None
        self._sort_desc: bool = False
        self.cloud_var = tk.StringVar(value="")
        self._build_ui()
        self._style_audit_button()
        self._style_live_button()
        self.root.bind_all("<Key>", self._on_global_key)
        self.root.after(120, self._poll_results)
        self.root.after(100, self._poll_live_results)
        threading.Thread(target=self._queue_worker, daemon=True,
                         name="lookup-queue").start()
        threading.Thread(target=self._live_worker, daemon=True,
                         name="live-mode-worker").start()
        if self.cloud_agent is not None:
            self.cloud_agent.start()
            self.root.after(250, self._poll_cloud_events)
        self._refresh_db_choices()
        self._apply_workflow_permissions()
        self.refresh_list()
        self._log(f"Ready. Database '{self.label}': {self.db_path}")
        self._log("Scan with the barcode reader, or type/paste a UPC "
                  "and press Enter.")
        self.scan_entry.focus_set()
        self._resume_pending_lookups()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = self.root
        root.title("Barcode Inventory")
        root.geometry("1060x740")
        root.minsize(800, 560)
        root.configure(bg=MAC["bg"])

        # ── Header ──
        header = tk.Frame(root, bg=MAC["bg"])
        header.pack(fill="x", padx=24, pady=(20, 0))

        tk.Label(header, text="Barcode Inventory", font=MAC["font"] + (22, "bold"),
                 fg=MAC["text"], bg=MAC["bg"]).pack(side="left")
        self.header_db_var = tk.StringVar(value=self.label)
        tk.Label(header, textvariable=self.header_db_var, font=MAC["font"] + (13,),
                 fg=MAC["secondary"], bg=MAC["bg"]).pack(side="left", padx=(14, 0))

        # Stats badge
        self.stats_var = tk.StringVar(value="0 products")
        stats_badge = tk.Label(header, textvariable=self.stats_var,
                               font=MAC["font"] + (11,), fg=MAC["secondary"],
                               bg=MAC["sidebar"], padx=10, pady=2)
        stats_badge.pack(side="right")

        # Lookup queue status (shown while scans are waiting for a lookup)
        self.queue_var = tk.StringVar(value="")
        self.queue_badge = tk.Label(header, textvariable=self.queue_var,
                                    font=MAC["font"] + (11,), fg=MAC["orange"],
                                    bg=MAC["bg"])
        self.queue_badge.pack(side="right", padx=(0, 12))

        # Background cloud sync status (shown when the adapter is active)
        self.cloud_badge = tk.Label(header, textvariable=self.cloud_var,
                                    font=MAC["font"] + (10,),
                                    fg=MAC["tertiary"], bg=MAC["bg"])
        self.cloud_badge.pack(side="right", padx=(0, 12))

        self.workflow_btn = tk.Button(header, text="Workflow…",
                                      command=self._open_workflow_ui,
                                      font=MAC["font"] + (11, "bold"),
                                      bg=MAC["card"], fg=MAC["accent"],
                                      relief="flat", borderwidth=0,
                                      padx=10, pady=2, cursor="hand2")
        self.workflow_btn.pack(side="right", padx=(0, 12))

        # ── Toolbar ──
        toolbar = tk.Frame(root, bg=MAC["bg"])
        toolbar.pack(fill="x", padx=24, pady=(14, 0))

        # Database selector
        tk.Label(toolbar, text="Database:", font=MAC["font"] + (11,),
                 fg=MAC["secondary"], bg=MAC["bg"]).pack(side="left")
        self.db_var = tk.StringVar(value=self.label)
        self.db_combo = ttk.Combobox(toolbar, textvariable=self.db_var,
                                     state="readonly", width=22)
        self.db_combo.pack(side="left", padx=(6, 4))
        self.db_combo.bind("<<ComboboxSelected>>", self._on_db_select)

        self.new_db_btn = tk.Button(toolbar, text="+ New database",
                               command=self._new_database_ui,
                               font=MAC["font"] + (11,),
                               bg=MAC["card"], fg=MAC["accent"],
                               relief="flat", borderwidth=0,
                               padx=8, pady=2, cursor="hand2")
        self.new_db_btn.pack(side="left", padx=(4, 4))
        self.new_db_btn.bind("<Enter>", lambda e: self.new_db_btn.configure(bg=MAC["separator"]))
        self.new_db_btn.bind("<Leave>", lambda e: self.new_db_btn.configure(bg=MAC["card"]))

        self.edit_db_btn = tk.Button(toolbar, text="Edit databases…",
                                command=self._edit_databases_ui,
                                font=MAC["font"] + (11,),
                                bg=MAC["card"], fg=MAC["text"],
                                relief="flat", borderwidth=0,
                                padx=8, pady=2, cursor="hand2")
        self.edit_db_btn.pack(side="left", padx=(0, 4))
        self.edit_db_btn.bind("<Enter>", lambda e: self.edit_db_btn.configure(bg=MAC["separator"]))
        self.edit_db_btn.bind("<Leave>", lambda e: self.edit_db_btn.configure(bg=MAC["card"]))

        self.sync_btn = tk.Button(toolbar, text="Sync Data", command=self._open_sync_data_ui,
                                  font=MAC["font"] + (11, "bold"),
                                  bg=MAC["card"], fg=MAC["accent"],
                                  relief="flat", borderwidth=0,
                                  padx=10, pady=2, cursor="hand2")
        self.sync_btn.pack(side="left", padx=(0, 10))
        self.sync_btn.bind("<Enter>", lambda e: self.sync_btn.configure(bg=MAC["separator"]))
        self.sync_btn.bind("<Leave>", lambda e: self.sync_btn.configure(bg=MAC["card"]))
        self.live_btn = tk.Button(toolbar, text="Live Mode", command=self._toggle_live_mode,
                                  font=MAC["font"] + (11, "bold"),
                                  bg=MAC["card"], fg=MAC["green"],
                                  relief="flat", borderwidth=0,
                                  padx=10, pady=2, cursor="hand2")
        self.live_btn.pack(side="left", padx=(0, 12))
        self.live_btn.bind("<Enter>", self._on_live_btn_enter)
        self.live_btn.bind("<Leave>", self._on_live_btn_leave)

        # Action buttons
        actions = [
            ("↻ Re-lookup", self._refresh_selected),
            ("+1 Qty", lambda: self._adjust_qty(1)),
            ("−1 Qty", lambda: self._adjust_qty(-1)),
            ("⌫ Delete", self._delete_selected),
        ]
        self.action_buttons = []
        for text, cmd in actions:
            btn = tk.Button(toolbar, text=text, command=cmd,
                            font=MAC["font"] + (11,),
                            bg=MAC["card"], fg=MAC["text"],
                            relief="flat", borderwidth=0,
                            padx=10, pady=2, cursor="hand2")
            btn.pack(side="left", padx=(0, 4))
            btn.bind("<Enter>", lambda e, b=btn: b.configure(bg=MAC["separator"]))
            btn.bind("<Leave>", lambda e, b=btn: b.configure(bg=MAC["card"]))
            self.action_buttons.append(btn)

        # Export
        self.export_btn = tk.Button(toolbar, text="Export",
                               command=self._show_export_menu,
                               font=MAC["font"] + (11,),
                               bg=MAC["card"], fg=MAC["accent"],
                               relief="flat", borderwidth=0,
                               padx=10, pady=2, cursor="hand2")
        self.export_btn.pack(side="right")
        self.export_btn.bind("<Enter>", lambda e: self.export_btn.configure(bg=MAC["separator"]))
        self.export_btn.bind("<Leave>", lambda e: self.export_btn.configure(bg=MAC["card"]))

        # Audit buttons on their own row below database selection
        self.audit_row = tk.Frame(root, bg=MAC["bg"])
        self.audit_row.pack(fill="x", padx=24, pady=(6, 0))
        tk.Label(self.audit_row, text="Audit modes:", font=MAC["font"] + (11,),
                 fg=MAC["secondary"], bg=MAC["bg"]).pack(side="left")
        self.audit_lost_btn = tk.Button(
            self.audit_row, text="Audit lost tags", command=self._toggle_audit_lost_mode,
            font=MAC["font"] + (11,), bg=MAC["card"], fg=MAC["text"],
            relief="flat", borderwidth=0, padx=10, pady=2, cursor="hand2")
        self.audit_lost_btn.pack(side="left", padx=(6, 4))
        self.audit_lost_btn.bind("<Enter>", self._on_audit_lost_btn_enter)
        self.audit_lost_btn.bind("<Leave>", self._on_audit_lost_btn_leave)
        self.audit_product_btn = tk.Button(
            self.audit_row, text="Audit product catalog", command=self._toggle_audit_product_mode,
            font=MAC["font"] + (11,), bg=MAC["card"], fg=MAC["text"],
            relief="flat", borderwidth=0, padx=10, pady=2, cursor="hand2")
        self.audit_product_btn.pack(side="left", padx=(0, 4))
        self.audit_product_btn.bind("<Enter>", self._on_audit_product_btn_enter)
        self.audit_product_btn.bind("<Leave>", self._on_audit_product_btn_leave)
        self.inventory_audit_btn = tk.Button(
            self.audit_row, text="Audit inventory", command=self._toggle_inventory_audit_mode,
            font=MAC["font"] + (11,), bg=MAC["card"], fg=MAC["text"],
            relief="flat", borderwidth=0, padx=10, pady=2, cursor="hand2")
        self.inventory_audit_btn.pack(side="left", padx=(0, 4))
        self.inventory_audit_btn.bind("<Enter>", self._on_inventory_audit_btn_enter)
        self.inventory_audit_btn.bind("<Leave>", self._on_inventory_audit_btn_leave)
        self.anomalies_btn = tk.Button(
            self.audit_row, text="Anomalies", command=self._show_audit_anomalies,
            font=MAC["font"] + (11,), bg=MAC["card"], fg=MAC["text"],
            relief="flat", borderwidth=0, padx=10, pady=2, cursor="hand2")
        self.anomalies_btn.pack(side="left", padx=(0, 4))
        self.anomalies_btn.bind("<Enter>", lambda e: self.anomalies_btn.configure(bg=MAC["separator"]))
        self.anomalies_btn.bind("<Leave>", lambda e: self.anomalies_btn.configure(bg=MAC["card"]))
        self.undo_btn = tk.Button(
            self.audit_row, text="Undo changes…", command=self._show_undo_history,
            font=MAC["font"] + (11,), bg=MAC["card"], fg=MAC["text"],
            relief="flat", borderwidth=0, padx=10, pady=2, cursor="hand2")
        self.undo_btn.pack(side="left", padx=(0, 4))
        self.undo_btn.bind("<Enter>", lambda e: self.undo_btn.configure(bg=MAC["separator"]))
        self.undo_btn.bind("<Leave>", lambda e: self.undo_btn.configure(bg=MAC["card"]))
        self.data_quality_btn = tk.Button(
            self.audit_row, text="Data quality…", command=self._show_data_quality,
            font=MAC["font"] + (11,), bg=MAC["card"], fg=MAC["text"],
            relief="flat", borderwidth=0, padx=10, pady=2, cursor="hand2")
        self.data_quality_btn.pack(side="left", padx=(0, 4))
        self.data_quality_btn.bind("<Enter>", lambda e: self.data_quality_btn.configure(bg=MAC["separator"]))
        self.data_quality_btn.bind("<Leave>", lambda e: self.data_quality_btn.configure(bg=MAC["card"]))
        self.copos_populate_btn = tk.Button(
            self.audit_row, text="Populate from CoPOS…", command=self._open_copos_populate,
            font=MAC["font"] + (11,), bg=MAC["card"], fg=MAC["text"],
            relief="flat", borderwidth=0, padx=10, pady=2, cursor="hand2")
        self.copos_populate_btn.pack(side="left", padx=(0, 4))
        self.copos_populate_btn.bind("<Enter>", lambda e: self.copos_populate_btn.configure(bg=MAC["separator"]))
        self.copos_populate_btn.bind("<Leave>", lambda e: self.copos_populate_btn.configure(bg=MAC["card"]))
        self.bulk_cat_btn = tk.Button(
            self.audit_row, text="Move to:", command=self._move_selected_database,
            font=MAC["font"] + (11,), bg=MAC["card"], fg=MAC["text"],
            relief="flat", borderwidth=0, padx=10, pady=2, cursor="hand2")
        self.bulk_cat_btn.pack(side="left", padx=(0, 4))
        self.bulk_cat_btn.bind("<Enter>", lambda e: self.bulk_cat_btn.configure(bg=MAC["separator"]))
        self.bulk_cat_btn.bind("<Leave>", lambda e: self.bulk_cat_btn.configure(bg=MAC["card"]))
        tk.Label(self.audit_row,
                 text="Green = new · orange = unscanned",
                 font=MAC["font"] + (10,), fg=MAC["tertiary"],
                 bg=MAC["bg"]).pack(side="left", padx=(8, 0))

        # ── Separator ──
        ttk.Separator(root, orient="horizontal").pack(fill="x", padx=24, pady=(10, 0))

        # ── Scan entry ──
        scan_row = tk.Frame(root, bg=MAC["bg"])
        scan_row.pack(fill="x", padx=24, pady=(10, 0))

        tk.Label(scan_row, text="Scan or enter UPC/EAN:",
                 font=MAC["font"] + (12,), fg=MAC["text"],
                 bg=MAC["bg"]).pack(side="left")
        self.scan_entry = ttk.Entry(scan_row, width=28,
                                    font=MAC["font"] + (14,))
        self.scan_entry.pack(side="left", padx=8)
        self.scan_entry.bind("<Return>", self._manual_add)

        add_btn = tk.Button(scan_row, text="Add", command=self._manual_add,
                            font=MAC["font"] + (12,),
                            bg=MAC["accent"], fg="white",
                            relief="flat", borderwidth=0,
                            padx=14, pady=4, cursor="hand2")
        add_btn.pack(side="left")
        self.scan_add_btn = add_btn
        add_btn.bind("<Enter>", lambda e: add_btn.configure(bg=MAC["accent_hover"]))
        add_btn.bind("<Leave>", lambda e: add_btn.configure(bg=MAC["accent"]))

        hint = tk.Label(scan_row,
                        text="(Scanner bursts detected anywhere in the window)",
                        font=MAC["font"] + (10,), fg=MAC["tertiary"],
                        bg=MAC["bg"])
        hint.pack(side="left", padx=(12, 0))

        # ── Search row ──
        search_row = tk.Frame(root, bg=MAC["bg"])
        search_row.pack(fill="x", padx=24, pady=(8, 0))

        tk.Label(search_row, text="Search:",
                 font=MAC["font"] + (11,), fg=MAC["secondary"],
                 bg=MAC["bg"]).pack(side="left")
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(search_row, textvariable=self.search_var,
                                      width=40, font=MAC["font"] + (12,))
        self.search_entry.pack(side="left", padx=6)
        self.search_var.trace_add("write", lambda *a: self.refresh_list())
        tk.Label(search_row,
                 text="(UPC, product, brand, category)",
                 font=MAC["font"] + (10,), fg=MAC["tertiary"],
                 bg=MAC["bg"]).pack(side="left", padx=(6, 0))
        self.add_cat_btn = tk.Button(search_row, text="＋ Add category",
                                command=self._add_category_ui,
                                font=MAC["font"] + (11,),
                                bg=MAC["card"], fg=MAC["accent"],
                                relief="flat", borderwidth=0,
                                padx=10, pady=2, cursor="hand2")
        self.add_cat_btn.pack(side="right")
        self.add_cat_btn.bind("<Enter>", lambda e: self.add_cat_btn.configure(
            bg=MAC["separator"]))
        self.add_cat_btn.bind("<Leave>", lambda e: self.add_cat_btn.configure(
            bg=MAC["card"]))
        self.manage_cat_btn = tk.Button(search_row, text="Manage categories…",
                                        command=self._manage_categories_ui,
                                        font=MAC["font"] + (11,),
                                        bg=MAC["card"], fg=MAC["text"],
                                        relief="flat", borderwidth=0,
                                        padx=10, pady=2, cursor="hand2")
        self.manage_cat_btn.pack(side="right", padx=(0, 4))
        self.manage_cat_btn.bind("<Enter>", lambda e: self.manage_cat_btn.configure(
            bg=MAC["separator"]))
        self.manage_cat_btn.bind("<Leave>", lambda e: self.manage_cat_btn.configure(
            bg=MAC["card"]))

        # ── Quick category edit row ──
        cat_row = tk.Frame(root, bg=MAC["bg"])
        cat_row.pack(fill="x", padx=24, pady=(6, 0))
        tk.Label(cat_row, text="Category for selected product:",
                 font=MAC["font"] + (11,), fg=MAC["secondary"],
                 bg=MAC["bg"]).pack(side="left")
        self.table_cat_var = tk.StringVar(value="")
        self.table_cat_combo = ttk.Combobox(cat_row, textvariable=self.table_cat_var,
                                            state="disabled", width=30,
                                            font=MAC["font"] + (11,))
        self.table_cat_combo.pack(side="left", padx=(6, 8))
        self.table_cat_combo.bind("<<ComboboxSelected>>",
                                  self._apply_category_from_table)
        tk.Label(cat_row,
                 text="(choose a row, then pick a category — saves immediately)",
                 font=MAC["font"] + (10,), fg=MAC["tertiary"],
                 bg=MAC["bg"]).pack(side="left")
        self.discontinued_var = tk.BooleanVar(value=False)
        self.discontinued_check = tk.Checkbutton(
            cat_row, text="Discontinued / no longer available",
            variable=self.discontinued_var,
            command=self._toggle_discontinued_selected,
            font=MAC["font"] + (11,), fg=MAC["text"], bg=MAC["bg"],
            activebackground=MAC["bg"], activeforeground=MAC["text"],
            selectcolor=MAC["card"], state="disabled", cursor="hand2")
        self.discontinued_check.pack(side="right")

        # ── Product table ──
        table_frame = tk.Frame(root, bg=MAC["bg"])
        table_frame.pack(fill="both", expand=True, padx=24, pady=(10, 0))

        cols = ("upc", "title", "brand", "category", "size", "srp", "cost",
                "qty", "database")
        headings = ("UPC/EAN", "Product", "Brand", "Category", "Size", "SRP",
                    "Cost", "Qty", "Database")
        widths = (112, 195, 88, 112, 58, 58, 58, 44, 100)
        self.tree = ttk.Treeview(table_frame, columns=cols,
                                 show="headings", height=14, style="Treeview",
                                 selectmode="extended")
        self._col_headings = dict(zip(cols, headings))
        for col, head, w in zip(cols, headings, widths):
            self.tree.heading(col, text=head,
                              command=lambda c=col: self._sort_by(c))
            self.tree.column(col, width=w, anchor="w")
        self.tree.column("srp", anchor="e", width=58)
        self.tree.column("cost", anchor="e", width=58)
        self.tree.column("qty", anchor="center", width=44)
        self.tree.column("database", anchor="w", width=100)

        scroll = ttk.Scrollbar(table_frame, orient="vertical",
                               command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<Button-3>", self._show_tree_context_menu)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_selection)

        # Alternating row colors + Not found highlight + audit catalog highlights
        self.tree.tag_configure("even", background=MAC["card"])
        self.tree.tag_configure("odd", background="#FAFAFA")
        self.tree.tag_configure("not-found", background="#FFF8E1",
                                foreground="#5C4A00")
        self.tree.tag_configure("audit-new", background="#DCFCE7",
                                foreground="#166534")
        self.tree.tag_configure("audit-missing", background="#FFEDD5",
                                foreground="#9A3412")

        # ── Scan log ──
        log_container = tk.Frame(root, bg=MAC["bg"])
        log_container.pack(fill="x", padx=24, pady=(10, 16))

        log_header = tk.Frame(log_container, bg=MAC["bg"])
        log_header.pack(fill="x")
        tk.Label(log_header, text="Activity Log",
                 font=MAC["font"] + (11, "bold"),
                 fg=MAC["text"], bg=MAC["bg"]).pack(side="left")
        clear_btn = tk.Button(log_header, text="Clear",
                              command=self._clear_log,
                              font=MAC["font"] + (10,),
                              bg=MAC["card"], fg=MAC["secondary"],
                              relief="flat", borderwidth=0,
                              padx=6, pady=0, cursor="hand2")
        clear_btn.pack(side="right")
        clear_btn.bind("<Enter>", lambda e: clear_btn.configure(bg=MAC["separator"]))
        clear_btn.bind("<Leave>", lambda e: clear_btn.configure(bg=MAC["card"]))

        self.log_text = tk.Text(log_container, height=7, wrap="word",
                                font=MAC["font"] + (11,),
                                bg=MAC["card"], fg=MAC["text"],
                                relief="flat", borderwidth=0,
                                padx=12, pady=8)
        self.log_text.pack(fill="both", expand=True, pady=(4, 0))

    # ------------------------------------------------------------------
    # Logging / stats / list
    # ------------------------------------------------------------------
    def _log(self, msg: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}\n"
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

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
        self.stats_var.set(
            f"{s['products']} products  ·  {s['identified']} identified  ·  "
            f"{s['units']} units on hand")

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

    def _show_audit_anomalies(self) -> None:
        if self._guard_all_databases("run audits"):
            return
        """Popup split into missing tags and new catalog items."""
        slug = self._current_slug()
        new_rows, missing_rows = self._audit_rows(slug)
        marks = self._audit_marks_for(slug)
        win = tk.Toplevel(self.root)
        win.title(f"Audit anomalies — {self.label}")
        win.configure(bg=MAC["bg"])
        win.geometry("940x700")
        header = tk.Frame(win, bg=MAC["bg"])
        header.pack(fill="x", padx=16, pady=(14, 6))
        summary = (f"{len(missing_rows)} missing tag(s)  ·  "
                   f"{len(new_rows)} new item(s)")
        tk.Label(header, text=summary, font=MAC["font"] + (12, "bold"),
                 fg=MAC["text"], bg=MAC["bg"], anchor="w").pack(side="left")
        tk.Label(win,
                 text="Missing tags = existing catalog items not scanned during "
                      "Audit lost tags (orange). New items = UPCs added during "
                      "Audit product catalog (green).",
                 font=MAC["font"] + (10,), fg=MAC["secondary"], bg=MAC["bg"],
                 anchor="w", justify="left").pack(fill="x", padx=16)
        if not marks["scanned"] and not marks["new"]:
            tk.Label(win, text="No audit scans recorded for this database yet — "
                               "turn on Audit lost tags or Audit product catalog "
                               "and scan the aisle.",
                     font=MAC["font"] + (10,), fg=MAC["secondary"],
                     bg=MAC["bg"], anchor="w").pack(fill="x", padx=16, pady=(4, 0))

        cols = ("upc", "title", "brand", "category", "size", "qty")
        heads = ("UPC/EAN", "Product", "Brand", "Category", "Size", "Qty")
        widths = (115, 260, 120, 130, 80, 50)

        def add_section(title, rows, empty_text, tag, bg, fg):
            tk.Label(win, text=f"{title} ({len(rows)})",
                     font=MAC["font"] + (11, "bold"), fg=MAC["text"],
                     bg=MAC["bg"], anchor="w").pack(fill="x", padx=16, pady=(8, 0))
            hint = empty_text if not rows else (
                "In the catalog but not scanned in this Audit lost tags run."
                if tag == "missing" else
                "Added to this catalog in this Audit product catalog run.")
            tk.Label(win, text=hint, font=MAC["font"] + (10,),
                     fg=MAC["secondary"], bg=MAC["bg"], anchor="w",
                     justify="left").pack(fill="x", padx=16)
            frame = tk.Frame(win, bg=MAC["bg"])
            frame.pack(fill="both", expand=True, padx=16, pady=(4, 0))
            tree = ttk.Treeview(frame, columns=cols, show="headings", height=7)
            for c, h, w in zip(cols, heads, widths):
                tree.heading(c, text=h)
                tree.column(c, width=w, anchor="w")
            tree.column("qty", anchor="center", width=50)
            tree.tag_configure(tag, background=bg, foreground=fg)
            scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
            tree.configure(yscrollcommand=scroll.set)
            tree.pack(side="left", fill="both", expand=True)
            scroll.pack(side="right", fill="y")
            for r in rows:
                tree.insert("", "end", tags=(tag,), values=(
                    r["upc"], r.get("title") or "(unknown)",
                    r.get("brand") or "", r.get("category") or "",
                    r.get("size") or "", r.get("quantity_on_hand") or 0))
            if not rows:
                tree.insert("", "end", values=("—", empty_text, "", "", "", ""))

        if not marks["scanned"]:
            missing_hint = "No Audit lost tags scan recorded yet."
        elif not missing_rows:
            missing_hint = "No missing tags — every existing catalog item was scanned."
        else:
            missing_hint = "In the catalog but not scanned in this Audit lost tags run."
        add_section("Missing tags", missing_rows, missing_hint, "missing",
                    "#FFEDD5", "#9A3412")
        new_hint = ("No new items — turn on Audit product catalog and scan "
                    "unknown UPCs.")
        add_section("New items", new_rows, new_hint, "new",
                    "#DCFCE7", "#166534")

        bar = tk.Frame(win, bg=MAC["bg"])
        bar.pack(fill="x", padx=16, pady=(6, 12))
        reset_btn = tk.Button(
            bar, text="Reset audit marks",
            command=lambda: self._reset_audit_marks(win),
            font=MAC["font"] + (11,), bg=MAC["card"], fg=MAC["text"],
            relief="flat", borderwidth=0, padx=12, pady=5, cursor="hand2")
        reset_btn.pack(side="left")
        reset_btn.configure(state=("normal" if marks["scanned"] or marks["new"] else "disabled"))
        close_btn = tk.Button(
            bar, text="Close", command=win.destroy,
            font=MAC["font"] + (11, "bold"), bg=MAC["accent"], fg="white",
            relief="flat", borderwidth=0, padx=14, pady=5, cursor="hand2")
        close_btn.pack(side="right")

    def _reset_audit_marks(self, popup=None) -> None:
        slug = self._current_slug()
        self._audit_marks.pop(slug, None)
        self.refresh_list(prefer_code=self._selected_code())
        self._log(f"Audit marks cleared for {self.label}.")
        if popup is not None:
            try:
                popup.destroy()
            except tk.TclError:
                pass

    def refresh_list(self, prefer_code: str | None = None) -> None:
        if self._is_all_databases():
            if not self._all_rows:
                self._all_rows = self._collect_all_database_rows()
            self._refresh_all_databases_list(prefer_code)
            return
        self._close_inline_category_editor()
        query = self.search_var.get() if hasattr(self, "search_var") else ""
        rows = self.db.search(query, limit=1000)
        if self._sort_col:
            rows = sort_rows(rows, self._sort_col, self._sort_desc)
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        marks = self._audit_marks_for(self._current_slug())
        scanned, new_set = marks["scanned"], marks["new"]
        highlights = ("lost" if getattr(self, "audit_lost_mode", False)
                      else ("product" if getattr(self, "audit_product_mode", False)
                            else False))
        for idx, r in enumerate(rows):
            tag = ("not-found" if needs_lookup_highlight(r)
                   else ("even" if idx % 2 == 0 else "odd"))
            if highlights == "product":
                if r["upc"] in new_set:
                    tag = "audit-new"
            elif highlights == "lost":
                if scanned and r["upc"] not in scanned and r["upc"] not in new_set:
                    tag = "audit-missing"
            title = r["title"] or "(unknown)"
            if coerce_flag_safe(r.get("discontinued")):
                title = "DISCONTINUED · " + title
            self.tree.insert("", "end", iid=r["upc"], tags=(tag,), values=(
                r["upc"], title, r["brand"],
                r["category"], r["size"], fmt_price(r.get("srp")),
                fmt_price(r.get("cost")), r["quantity_on_hand"],
                r.get("_db_label") or self.label))
        if prefer_code and self.tree.exists(prefer_code):
            self.tree.selection_set(prefer_code)
            self.tree.focus(prefer_code)
            self.tree.see(prefer_code)
        self.update_stats()
        if hasattr(self, "table_cat_combo"):
            self._on_tree_selection()

    # ------------------------------------------------------------------
    # Column sorting (heading click: ascending first, again: descending)
    # ------------------------------------------------------------------
    def _sort_by(self, column: str) -> None:
        if self._sort_col == column:
            self._sort_desc = not self._sort_desc   # second click flips it
        else:
            self._sort_col = column
            self._sort_desc = False                 # new column starts ascending
        self._update_heading_indicators()
        selected = self._selected_code()
        self.refresh_list(prefer_code=selected)
        if not selected:
            self.tree.yview_moveto(0)

    def _update_heading_indicators(self) -> None:
        for col, base in self._col_headings.items():
            arrow = ""
            if col == self._sort_col:
                arrow = "  ▼" if self._sort_desc else "  ▲"
            self.tree.heading(col, text=base + arrow)

    def _selected_codes(self) -> list[str]:
        """All selected rows, in their current on-screen order."""
        selected = set(self.tree.selection())
        if not selected:
            return []
        ordered = [iid for iid in self.tree.get_children() if iid in selected]
        return ordered or [iid for iid in self.tree.selection() if iid in selected]

    def _selected_code(self) -> str | None:
        codes = self._selected_codes()
        return codes[0] if codes else None

    # ------------------------------------------------------------------
    # Right-click context actions on the product table (bulk-friendly)
    # ------------------------------------------------------------------
    def _tree_context_menu_entries(self) -> list[tuple[str, object, bool]]:
        codes = self._selected_codes()
        writable = (bool(codes) and not self._is_all_databases()
                    and self._workflow_write_ok("edit products"))
        return [
            ("Mark manually populated",
             lambda: self._set_selected_manually_populated(1), writable),
            ("Clear manually populated",
             lambda: self._set_selected_manually_populated(0), writable),
        ]

    def _show_tree_context_menu(self, event):
        iid = self.tree.identify_row(event.y)
        if iid:
            if iid not in self.tree.selection():
                self.tree.selection_set(iid)
                self.tree.focus(iid)
                self._on_tree_selection()
        if not self._selected_codes():
            return "break"
        menu = tk.Menu(self.root, tearoff=0, bg=MAC["card"], fg=MAC["text"],
                       font=MAC["font"] + (11,),
                       activebackground=MAC["accent"], activeforeground="white")
        for label, callback, enabled in self._tree_context_menu_entries():
            menu.add_command(label=label, command=callback,
                             state=("normal" if enabled else "disabled"))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    # ------------------------------------------------------------------
    # Inline category picker in the main screen (selected row)
    # ------------------------------------------------------------------
    def _refresh_table_category_choices(self) -> list[str]:
        choices = [NO_CATEGORY_LABEL] + list(self.category_reg.list_categories())
        self.table_cat_combo.configure(values=choices)
        return choices

    def _close_inline_category_editor(self) -> None:
        editor = getattr(self, "_cat_editor", None)
        if editor is not None:
            self._cat_editor = None
            try:
                editor.destroy()
            except tk.TclError:
                pass
            self._cat_editor_var = None

    def _sync_discontinued_control(self) -> None:
        """Reflect the selected row(s) discontinued flag in the quick checkbox."""
        if self._is_all_databases():
            check = getattr(self, "discontinued_check", None)
            var = getattr(self, "discontinued_var", None)
            if check is not None and var is not None:
                var.set(False)
                check.configure(state="disabled")
            return
        check = getattr(self, "discontinued_check", None)
        var = getattr(self, "discontinued_var", None)
        if check is None or var is None:
            return
        codes = self._selected_codes()
        if not codes:
            var.set(False)
            check.configure(state="disabled",
                            text="Discontinued / no longer available")
            return
        rows = [self.db.get(code) for code in codes]
        flags = [bool(coerce_flag_safe(r.get("discontinued"))) for r in rows if r]
        check.configure(
            state="normal",
            text=("Discontinued / no longer available" if len(codes) == 1
                  else f"Discontinued / no longer available ({len(codes)} selected)"))
        var.set(bool(flags) and all(flags))

    def _toggle_discontinued_selected(self) -> None:
        if self._guard_all_databases("edit products"):
            return
        """Mark selected product(s) discontinued or active again; rows are kept."""
        codes = self._selected_codes()
        if not codes:
            self._log("Select at least one product row first.")
            self._sync_discontinued_control()
            return
        value = 1 if self.discontinued_var.get() else 0
        changed = 0
        for code in codes:
            row = self.db.get(code)
            if not row:
                continue
            if coerce_flag_safe(row.get("discontinued")) == value:
                continue
            try:
                self.db.update_fields(code, {"discontinued": value})
                changed += 1
            except Exception as exc:
                self._log(f"{code}: discontinued update failed: {exc}")
        if changed:
            noun = "product" if changed == 1 else "products"
            if value:
                self._log(f"Marked {changed} {noun} discontinued "
                          f"(kept in database).")
            else:
                self._log(f"Marked {changed} {noun} active again.")
        elif len(codes) == 1:
            state = "discontinued" if value else "active"
            self._log(f"{codes[0]}: already {state}.")
        self.refresh_list(prefer_code=codes[0])
        if len(codes) > 1:
            still = [code for code in codes if self.tree.exists(code)]
            if still:
                self.tree.selection_set(still)
                self.tree.focus(codes[0])
                self._on_tree_selection()

    def _set_manually_populated(self, codes: list[str], value) -> int:
        """Bulk mark/clear manually-populated products (rows kept, history kept)."""
        if self._guard_all_databases("edit products"):
            return 0
        if not self._workflow_write_ok("edit products"):
            return 0
        flag = 1 if value else 0
        changed = 0
        for code in codes:
            row = self.db.get(code)
            if not row:
                continue
            if coerce_flag_safe(row.get("manually_populated")) == flag:
                continue
            try:
                self.db.update_fields(code, {"manually_populated": flag})
                changed += 1
            except Exception as exc:
                self._log(f"{code}: manually populated update failed: {exc}")
        if changed:
            noun = "product" if changed == 1 else "products"
            if flag:
                self._log(f"Marked {changed} {noun} manually populated.")
            else:
                self._log(f"Cleared manually populated on {changed} {noun}.")
        elif len(codes) == 1:
            state = "manually populated" if flag else "not manually populated"
            self._log(f"{codes[0]}: already {state}.")
        self.refresh_list(prefer_code=codes[0])
        if len(codes) > 1:
            still = [code for code in codes if self.tree.exists(code)]
            if still:
                self.tree.selection_set(still)
                self.tree.focus(codes[0])
                self._on_tree_selection()
        return changed

    def _set_selected_manually_populated(self, value) -> int:
        codes = self._selected_codes()
        if not codes:
            self._log("Select at least one product row first.")
            return 0
        return self._set_manually_populated(codes, value)

    def _on_tree_selection(self, event=None) -> None:
        if self._is_all_databases():
            if hasattr(self, "table_cat_combo"):
                self.table_cat_var.set("")
                self.table_cat_combo.configure(state="disabled")
            if hasattr(self, "discontinued_check"):
                self.discontinued_check.configure(state="disabled")
            return
        self._sync_discontinued_control()
        code = self._selected_code()
        if not code:
            self.table_cat_var.set("")
            self.table_cat_combo.configure(state="disabled")
            return
        row = self.db.get(code)
        if not row:
            self.table_cat_var.set("")
            self.table_cat_combo.configure(state="disabled")
            return
        self._refresh_table_category_choices()
        cat = row.get("category") or ""
        self.table_cat_var.set(cat if cat else NO_CATEGORY_LABEL)
        self.table_cat_combo.configure(state="readonly")

    def _set_category_for_code(self, code: str, category: str) -> bool:
        if self._guard_all_databases("edit categories"):
            return False
        """Validate + save a category for one row (shared by picker and inline cell)."""
        if category and category not in self.category_reg.list_categories():
            self._log(f"{code}: invalid category {category!r}; not saved")
            self._on_tree_selection()
            return False
        row = self.db.get(code)
        if not row:
            return False
        if (row.get("category") or "") == category:
            return True
        try:
            self.db.update_fields(code, {"category": category})
        except ValueError as exc:
            self._log(f"{code}: category update failed: {exc}")
            self._on_tree_selection()
            return False
        shown = category or "(no category)"
        self._log(f"{code}: category set to {shown}")
        self.refresh_list(prefer_code=code)
        return True

    def _apply_category_from_table(self, event=None) -> None:
        if self._guard_all_databases("edit categories"):
            return
        codes = self._selected_codes()
        if not codes:
            self._log("Select a product row first.")
            return
        chosen = self.table_cat_var.get()
        category = "" if chosen == NO_CATEGORY_LABEL else chosen
        self._set_category_for_codes(codes, category)

    def _set_category_for_codes(self, codes: list[str], category: str) -> int:
        if self._guard_all_databases("edit categories"):
            return 0
        """Validate + save a category for one or more selected rows."""
        if category:
            match = next((c for c in self.category_reg.list_categories()
                          if c.lower() == category.lower()), None)
            if match is None:
                self._log(f"Invalid category {category!r}; not saved")
                self._on_tree_selection()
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
        elif changed:
            noun = "product" if changed == 1 else "products"
            self._log(f"Moved {changed} selected {noun} to category {shown}.")
        elif len(codes) == 1:
            self._log(f"{codes[0]}: already in category {shown}.")
        if failures:
            detail = ", ".join(f"{c} ({r})" for c, r in failures[:6])
            self._log(f"Category update failed for {len(failures)} product(s): {detail}")
        self._refresh_keep_selection(codes, prefer=codes[0] if codes else None)
        return changed

    def _set_category_for_code(self, code: str, category: str) -> bool:
        """Validate + save a category for one row (shared by picker and inline cell)."""
        return bool(self._set_category_for_codes([code], category))

    def _refresh_keep_selection(self, codes: list[str], prefer: str | None = None) -> None:
        self.refresh_list(prefer_code=prefer or (codes[0] if codes else None))
        if len(codes) > 1:
            still = [code for code in codes if self.tree.exists(code)]
            if still:
                self.tree.selection_set(still)
                self.tree.focus(still[0])
                self._on_tree_selection()
        elif codes and self.tree.exists(codes[0]):
            self.tree.selection_set(codes[0])
            self.tree.focus(codes[0])
            self._on_tree_selection()

    def _move_selected_database(self) -> None:
        if not self._workflow_write_ok("move products") or not self._workflow_perm("canEditProductMetadata"):
            return
        if self._guard_all_databases("move products"):
            return
        codes = self._selected_codes()
        if not codes:
            self._log("Select at least one product row first.")
            return
        current_slug = self._current_slug()
        labels = [lbl for lbl in sorted(self.registry.list_labels(), key=str.casefold)
                  if slugify(lbl) != current_slug]
        if not labels:
            self._log("No other aisle database exists yet — create one with Edit databases first.")
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Move to another aisle database")
        dialog.configure(bg=MAC["card"])
        dialog.geometry("540x245")
        dialog.resizable(False, False)
        dialog.transient(self.root)
        noun = "product" if len(codes) == 1 else "products"
        tk.Label(dialog,
                 text=f"Move {len(codes)} selected {noun} from '{self.label}' to another aisle database:",
                 font=MAC["font"] + (12,), fg=MAC["text"], bg=MAC["card"],
                 anchor="w", wraplength=500, justify="left").pack(fill="x", padx=20, pady=(18, 6))
        var = tk.StringVar(value=labels[0])
        combo = ttk.Combobox(dialog, textvariable=var, values=labels,
                             state="readonly", width=40,
                             font=MAC["font"] + (11,))
        combo.pack(fill="x", padx=20, pady=4)
        preview = ", ".join(codes[:6]) + (" …" if len(codes) > 6 else "")
        tk.Label(dialog, text=f"Selected: {preview}",
                 font=MAC["font"] + (10,), fg=MAC["tertiary"], bg=MAC["card"],
                 anchor="w").pack(fill="x", padx=20, pady=(4, 0))
        tk.Label(dialog,
                 text="Moves the selected products out of this database and into the chosen aisle database; "
                      "existing categories/prices/stock are preserved. A UPC already active in the destination is refused.",
                 font=MAC["font"] + (10,), fg=MAC["tertiary"], bg=MAC["card"],
                 anchor="w", wraplength=500, justify="left").pack(fill="x", padx=20, pady=(2, 0))

        def apply() -> None:
            chosen = var.get()
            dialog.destroy()
            self.move_selected_to_database(chosen, codes)

        btn_row = tk.Frame(dialog, bg=MAC["card"])
        btn_row.pack(fill="x", padx=20, pady=(14, 0))
        apply_btn = tk.Button(btn_row, text="Move selected", command=apply,
                              font=MAC["font"] + (11,), bg=MAC["accent"], fg="white",
                              relief="flat", borderwidth=0, padx=12, pady=4,
                              cursor="hand2")
        apply_btn.pack(side="right")
        apply_btn.bind("<Enter>", lambda e: apply_btn.configure(bg=MAC["accent_hover"]))
        apply_btn.bind("<Leave>", lambda e: apply_btn.configure(bg=MAC["accent"]))
        cancel_btn = tk.Button(btn_row, text="Cancel", command=dialog.destroy,
                               font=MAC["font"] + (11,), bg=MAC["card"],
                               fg=MAC["secondary"], relief="flat", borderwidth=0,
                               padx=12, pady=4, cursor="hand2")
        cancel_btn.pack(side="right", padx=(0, 6))
        cancel_btn.bind("<Enter>", lambda e: cancel_btn.configure(bg=MAC["separator"]))
        cancel_btn.bind("<Leave>", lambda e: cancel_btn.configure(bg=MAC["card"]))
        dialog.bind("<Escape>", lambda e: dialog.destroy())
        dialog.after(30, combo.focus_set)

    def move_selected_to_database(self, target_label: str, codes: list[str] | None = None) -> dict:
        """Move selected rows from the current aisle DB to another aisle DB."""
        codes = list(codes if codes is not None else self._selected_codes())
        if not codes:
            self._log("Select at least one product row first.")
            return {"moved": 0, "failed": 0, "errors": ["No products selected"]}
        current_slug = self._current_slug()
        target_slug = slugify(target_label)
        labels = sorted(self.registry.list_labels(), key=str.casefold)
        target_match = next((lbl for lbl in labels if slugify(lbl) == target_slug), None)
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
            for code in codes:
                row = self.db.get(code)
                if row is None:
                    errors.append(f"{code}: not found")
                    continue
                path = (f"/api/inventory/products/{urllib.parse.quote(code, safe='')}/move"
                        f"?db={urllib.parse.quote(current_slug, safe='')}")
                payload = {"from_db": current_slug, "to_db": target_slug,
                           "base_rev": int(row.get("rev") or 0),
                           "op_id": self._live_op_id("move")}
                try:
                    data = cloud_sync.live_request(cfg, "POST", path, payload, timeout=20)
                    prod = (data or {}).get("product")
                    if prod:
                        self._mirror_import(target_slug, prod)
                    InventoryDB.delete(self.db, code, history=False)
                    moved.append(code)
                except Exception as exc:
                    errors.append(f"{code}: {exc}")
            if moved:
                self._log(f"Moved {len(moved)} product(s) from '{self.label}' to '{target_match}' (live).")
            for err in errors[:6]:
                self._log(f"Move failed for {err}")
            self.refresh_list()
            self._on_tree_selection()
            return {"moved": len(moved), "failed": len(errors), "errors": errors}
        if self.cloud_agent is not None and not self.registry.exists(target_match):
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
                    move_product_to_database(self.db, dest_db, code)
                except Exception as exc:
                    errors.append(f"{code}: {exc}")
                    continue
                moved.append(code)
                if self.cloud_agent is not None:
                    try:
                        self.cloud_agent.enqueue_move(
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
            self._log(f"Moved {len(moved)} product(s) from '{self.label}' to '{target_match}'.")
            self.refresh_list(prefer_code=moved[0] if moved else None)
            self._on_tree_selection()
        if errors:
            for err in errors[:6]:
                self._log(f"Move failed for {err}")
            if len(errors) > 6:
                self._log(f"… {len(errors) - 6} more move failure(s).")
        return {"moved": len(moved), "failed": len(errors), "errors": errors}

    # ------------------------------------------------------------------
    # Category management (rename / delete)
    # ------------------------------------------------------------------
    # Category management (rename / delete)
    # ------------------------------------------------------------------
    def _local_category_usage_counts(self) -> tuple[dict[str, int], list[str]]:
        """Product counts per category across every local labeled DB."""
        totals: dict[str, int] = {}
        details: list[str] = []
        current_slug = self._current_slug()
        for label in sorted(self.registry.list_labels(), key=str.casefold):
            try:
                if slugify(label) == current_slug:
                    db = self.db
                    close = False
                else:
                    db = self.registry.open(label)
                    close = True
                try:
                    counts = db.category_counts()
                finally:
                    if close:
                        db.close()
            except Exception:
                continue
            total_here = sum(counts.values())
            if total_here:
                details.append(f"{label}: {total_here}")
            for cat, count in counts.items():
                key = cat.strip().lower()
                if key:
                    totals[key] = totals.get(key, 0) + int(count)
        return totals, details

    def rename_category(self, old: str, new: str) -> tuple[bool, str]:
        if self.live_mode:
            return False, ("Unavailable in Live Mode — category management stays local; "
                           "exit Live Mode or use the web app.")
        totals, _details = self._local_category_usage_counts()
        old_lower = old.strip().lower()
        orphan_used = totals.get(old_lower, 0) > 0
        reg_ok, message = self.category_reg.rename(old, new)
        if not reg_ok:
            # A category found only on imported product rows may be missing
            # from the shared registry; allow renaming it by registering the
            # new label and moving those rows.
            if orphan_used and "not found" in message.lower():
                add_ok, added = self.category_reg.add(new)
                if not add_ok:
                    return False, added
                new_label = added
            else:
                return False, message
        else:
            new_label = message
        updated = 0
        per_db: list[str] = []
        current_slug = self._current_slug()
        for label in sorted(self.registry.list_labels(), key=str.casefold):
            try:
                if slugify(label) == current_slug and not self.live_mode:
                    db = self.db
                    close = False
                else:
                    db = self.registry.open(label)
                    close = True
                try:
                    rows = db.products_in_category(old_lower)
                    changed_here = 0
                    for row in rows:
                        code = row["upc"]
                        try:
                            # Base-class call: cloud propagation is a single
                            # category-rename op queued below, not N row edits.
                            InventoryDB.update_fields(db, code, {"category": new_label})
                            changed_here += 1
                        except Exception as exc:
                            self._log(f"{code}: category rename failed: {exc}")
                    if changed_here:
                        updated += changed_here
                        per_db.append(f"{label}: {changed_here}")
                finally:
                    if close:
                        db.close()
            except Exception as exc:
                self._log(f"Category rename skipped database '{label}': {exc}")
        if self.cloud_agent is not None:
            try:
                # Always propagate: an unused custom/default category may
                # still have a cloud row that other clients should rename/remove.
                self.cloud_agent.enqueue_category_rename(old, new_label)
            except Exception as exc:
                self._log(f"Queued cloud category rename failed: {exc}")
        msg = f"Renamed category '{old}' to '{new_label}'"
        if updated:
            msg += f" ({updated} product(s) updated — " + ", ".join(per_db) + ")."
        else:
            msg += " (no products used it)."
        self._refresh_table_category_choices()
        self.refresh_list()
        self._on_tree_selection()
        self._log(msg)
        return True, msg

    def delete_category(self, name: str) -> tuple[bool, str]:
        if self.live_mode:
            return False, ("Unavailable in Live Mode — category management stays local; "
                           "exit Live Mode or use the web app.")
        totals, details = self._local_category_usage_counts()
        used = totals.get(name.strip().lower(), 0)
        if used:
            detail = ", ".join(details)
            msg = (f"Cannot delete '{name}': {used} product(s) still use it"
                   + (f" ({detail})" if detail else "")
                   + ". Change their category first in Edit product or the category cell, or delete/rename only unused categories")
            self._log(msg)
            return False, msg
        ok, removed = self.category_reg.remove(name)
        if not ok:
            return False, removed
        if self.cloud_agent is not None:
            try:
                self.cloud_agent.enqueue_category_delete(removed)
            except Exception as exc:
                self._log(f"Queued cloud category delete failed: {exc}")
        msg = f"Deleted category '{removed}'."
        self._refresh_table_category_choices()
        self.refresh_list()
        self._on_tree_selection()
        self._log(msg)
        return True, msg

    def _ask_text(self, parent, title: str, prompt: str,
                  initial: str = "") -> str | None:
        dialog = tk.Toplevel(parent)
        dialog.title(title)
        dialog.configure(bg=MAC["card"])
        dialog.geometry("440x190")
        dialog.resizable(False, False)
        dialog.transient(parent)
        tk.Label(dialog, text=prompt, font=MAC["font"] + (12,),
                 fg=MAC["text"], bg=MAC["card"], anchor="w",
                 wraplength=400, justify="left").pack(fill="x", padx=20, pady=(18, 6))
        entry = tk.Entry(dialog, font=MAC["font"] + (12,),
                         relief="solid", borderwidth=1)
        entry.insert(0, initial)
        entry.select_range(0, "end")
        entry.pack(fill="x", padx=20, pady=4)
        result: dict = {"value": None}

        def submit(event=None):
            result["value"] = entry.get()
            dialog.destroy()

        def cancel(event=None):
            result["value"] = None
            dialog.destroy()

        btns = tk.Frame(dialog, bg=MAC["card"])
        btns.pack(fill="x", padx=20, pady=(12, 0))
        ok_btn = tk.Button(btns, text="Rename", command=submit,
                           font=MAC["font"] + (11,), bg=MAC["accent"], fg="white",
                           relief="flat", borderwidth=0, padx=12, pady=4,
                           cursor="hand2")
        ok_btn.pack(side="right")
        cancel_btn = tk.Button(btns, text="Cancel", command=cancel,
                               font=MAC["font"] + (11,), bg=MAC["card"],
                               fg=MAC["secondary"], relief="flat", borderwidth=0,
                               padx=12, pady=4, cursor="hand2")
        cancel_btn.pack(side="right", padx=(0, 6))
        entry.bind("<Return>", submit)
        dialog.bind("<Escape>", cancel)
        dialog.after(30, entry.focus_set)
        dialog.wait_window()
        return result["value"]

    def _manage_categories_ui(self) -> None:
        if self._guard_all_databases("edit categories"):
            return
        if self.live_mode:
            self._log("Unavailable in Live Mode — database/category management stays local; "
                      "exit Live Mode or use the web app.")
            return
        existing = getattr(self, "_cat_manage_dialog", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.lift()
                    existing.focus_set()
                    return
            except tk.TclError:
                pass
        dialog = tk.Toplevel(self.root)
        self._cat_manage_dialog = dialog
        dialog.title("Manage categories")
        dialog.configure(bg=MAC["card"])
        dialog.geometry("600x480")
        dialog.resizable(True, True)
        dialog.transient(self.root)

        tk.Label(dialog, text="Manage categories",
                 font=MAC["font"] + (14, "bold"), fg=MAC["text"],
                 bg=MAC["card"], anchor="w").pack(fill="x", padx=18, pady=(14, 2))
        tk.Label(dialog,
                 text=("Rename moves every product in all local databases to the new name "
                       "(synced to the cloud). Delete is refused while any product still uses "
                       "the category — bulk-change those products first."),
                 font=MAC["font"] + (10,), fg=MAC["tertiary"], bg=MAC["card"],
                 anchor="w", wraplength=560, justify="left").pack(fill="x", padx=18, pady=(0, 8))

        tree_frame = tk.Frame(dialog, bg=MAC["card"])
        tree_frame.pack(fill="both", expand=True, padx=18, pady=(4, 0))
        tree = ttk.Treeview(tree_frame, columns=("category", "used"),
                            show="headings", selectmode="browse")
        tree.heading("category", text="Category")
        tree.heading("used", text="Products using it")
        tree.column("category", width=400, anchor="w")
        tree.column("used", width=130, anchor="center", stretch=False)
        yscroll = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=yscroll.set)
        tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")

        status_var = tk.StringVar(value="")
        status_label = tk.Label(dialog, textvariable=status_var,
                                font=MAC["font"] + (11,), fg=MAC["secondary"],
                                bg=MAC["card"], anchor="w", wraplength=560,
                                justify="left")
        status_label.pack(fill="x", padx=18, pady=(8, 4))

        def refresh_tree(keep: str | None = None) -> None:
            for iid in tree.get_children():
                tree.delete(iid)
            totals, _details = self._local_category_usage_counts()
            names = list(self.category_reg.list_categories())
            seen = {n.lower() for n in names}
            # Include category names present on product rows but missing from
            # the registry so they can be renamed/cleaned up too.
            current_slug = self._current_slug()
            for label in sorted(self.registry.list_labels(), key=str.casefold):
                try:
                    if slugify(label) == current_slug and not self.live_mode:
                        db = self.db
                        close = False
                    else:
                        db = self.registry.open(label)
                        close = True
                    try:
                        counts = db.category_counts()
                    finally:
                        if close:
                            db.close()
                except Exception:
                    continue
                for cat in counts:
                    if cat and cat.lower() not in seen:
                        names.append(cat)
                        seen.add(cat.lower())
            for name in sorted(names, key=str.lower):
                count = totals.get(name.strip().lower(), 0)
                tree.insert("", "end", iid=f"cat-{len(tree.get_children())}",
                            values=(name, count))
            if keep:
                for iid in tree.get_children():
                    vals = tree.item(iid, "values")
                    if vals and str(vals[0]).lower() == keep.lower():
                        tree.selection_set(iid)
                        tree.see(iid)
                        break
            else:
                children = tree.get_children()
                if children:
                    tree.selection_set(children[0])
            status_var.set(f"{len(names)} categories. Select one, then Rename or Delete.")

        def selected_name() -> str | None:
            selection = tree.selection()
            if not selection:
                return None
            vals = tree.item(selection[0], "values")
            return str(vals[0]) if vals else None

        def do_rename(event=None) -> None:
            old = selected_name()
            if not old:
                status_var.set("Select a category first.")
                status_label.configure(fg=MAC["orange"])
                return
            new = self._ask_text(dialog, "Rename category",
                                 f"Rename '{old}' to:", initial=old)
            if new is None or not new.strip() or new.strip() == old:
                return
            ok, msg = self.rename_category(old, new.strip())
            status_var.set(msg)
            status_label.configure(fg=(MAC["green"] if ok else MAC["red"]))
            refresh_tree(keep=new.strip() if ok else old)

        def do_delete(event=None) -> None:
            old = selected_name()
            if not old:
                status_var.set("Select a category first.")
                status_label.configure(fg=MAC["orange"])
                return
            if not messagebox.askyesno(
                    "Delete category",
                    f"Delete category '{old}'?\n\n"
                    "Deletion is refused while any product still uses it.",
                    parent=dialog):
                return
            ok, msg = self.delete_category(old)
            status_var.set(msg)
            status_label.configure(fg=(MAC["green"] if ok else MAC["red"]))
            refresh_tree(keep=None if not ok else None)

        btns = tk.Frame(dialog, bg=MAC["card"])
        btns.pack(fill="x", padx=18, pady=(4, 14))
        rename_btn = tk.Button(btns, text="Rename selected…", command=do_rename,
                               font=MAC["font"] + (11,), bg=MAC["accent"], fg="white",
                               relief="flat", borderwidth=0, padx=12, pady=4,
                               cursor="hand2")
        rename_btn.pack(side="left")
        del_btn = tk.Button(btns, text="Delete selected", command=do_delete,
                            font=MAC["font"] + (11,), bg=MAC["card"], fg=MAC["red"],
                            relief="flat", borderwidth=0, padx=12, pady=4,
                            cursor="hand2")
        del_btn.pack(side="left", padx=(8, 0))
        close_btn = tk.Button(btns, text="Close", command=dialog.destroy,
                              font=MAC["font"] + (11,), bg=MAC["card"],
                              fg=MAC["text"], relief="flat", borderwidth=0,
                              padx=12, pady=4, cursor="hand2")
        close_btn.pack(side="right")
        tree.bind("<Double-Button-1>", do_rename)
        dialog.bind("<Escape>", lambda e: dialog.destroy())
        refresh_tree()
        dialog.after(30, tree.focus_set)

    def _open_inline_category_editor(self, code: str) -> None:
        if self._guard_all_databases("edit categories"):
            return
        """Overlay a category dropdown on the category cell of a row."""
        self._close_inline_category_editor()
        row = self.db.get(code)
        if not row or not self.tree.exists(code):
            return
        bbox = self.tree.bbox(code, "category")
        if not bbox:
            self.tree.see(code)
            self.tree.update_idletasks()
            bbox = self.tree.bbox(code, "category")
        if not bbox:
            return
        x, y, w, h = bbox
        values = [NO_CATEGORY_LABEL] + list(self.category_reg.list_categories())
        cat = row.get("category") or ""
        var = tk.StringVar(value=cat if cat else NO_CATEGORY_LABEL)
        editor = ttk.Combobox(self.tree, textvariable=var, values=values,
                              state="readonly", font=MAC["font"] + (11,))
        editor.place(x=x, y=y, width=max(w, 220), height=max(h, 26))

        def close() -> None:
            ours = getattr(self, "_cat_editor", None) is editor
            if ours:
                self._cat_editor = None
            try:
                editor.destroy()
            except tk.TclError:
                pass
            if ours:
                self._cat_editor_var = None

        def commit(event=None) -> None:
            chosen = var.get()
            close()
            category = "" if chosen == NO_CATEGORY_LABEL else chosen
            self._set_category_for_code(code, category)

        def focus_lost(event=None) -> None:
            # The dropdown popup takes focus while open. Check shortly after
            # focus leaves and only close if the popdown is not mapped and
            # focus is no longer on the editor; otherwise the selector would
            # disappear the instant Post opens the list.
            def check() -> None:
                if getattr(self, "_cat_editor", None) is not editor:
                    return
                try:
                    popdown = str(editor.tk.call("ttk::combobox::PopdownWindow",
                                                 str(editor)))
                    mapped = str(editor.tk.call("winfo", "ismapped", popdown))
                    if mapped not in ("0", ""):
                        return
                except tk.TclError:
                    pass
                if self.root.focus_get() is editor:
                    return
                close()
            self.root.after(80, check)

        editor.bind("<<ComboboxSelected>>", commit)
        editor.bind("<Escape>", lambda e: close())
        editor.bind("<FocusOut>", focus_lost)
        # Keep the StringVar referenced on self: a local var gets garbage
        # collected after this method returns, which blanks the readonly
        # Combobox and breaks selection (the top-bar picker avoids this by
        # using self.table_cat_var).
        self._cat_editor = editor
        self._cat_editor_var = var
        self.root.after(20, lambda: editor.focus_set()
                              if getattr(self, "_cat_editor", None) is editor else None)

    def _on_tree_click(self, event):
        # Never intercept heading clicks (sorting) or column separators
        # (width resizing): those belong to the ttk.Treeview class bindings.
        try:
            region = self.tree.identify_region(event.x, event.y)
        except tk.TclError:
            region = ""
        if region != "cell":
            return None
        row = self.tree.identify_row(event.y)
        col = self.tree.identify_column(event.x)
        if self._is_all_databases():
            return None
        if row and col == "#4":
            self.tree.selection_set(row)
            self.tree.focus(row)
            self._on_tree_selection()
            self.root.after(20, lambda r=row: self._open_inline_category_editor(r)
                            if self.tree.exists(r) else None)
            return "break"
        return None

    def _on_tree_double_click(self, event):
        if self._guard_all_databases("edit products"):
            return "break"
        try:
            region = self.tree.identify_region(event.x, event.y)
        except tk.TclError:
            region = ""
        if region != "cell":
            return None
        row = self.tree.identify_row(event.y)
        if not row:
            return None
        col = self.tree.identify_column(event.x)
        if row and col == "#4":
            self.tree.selection_set(row)
            self.tree.focus(row)
            self._on_tree_selection()
            if getattr(self, "_cat_editor", None) is None:
                self._open_inline_category_editor(row)
            return "break"
        self.show_selected_details()

    # ------------------------------------------------------------------
    # Per-database lookup queue (persists across switches/new databases)
    # ------------------------------------------------------------------
    def _current_slug(self) -> str:
        return slugify(self.label)

    def _enqueue_lookup_job(self, db_slug: str, code: str) -> bool:
        jobs = self._pending_jobs.get(db_slug)
        if jobs is None:
            jobs = {}
            self._pending_jobs[db_slug] = jobs
        if code in jobs:
            return False
        job = {"db": db_slug, "code": code, "cancelled": False,
               "base_dir": str(self.registry.base_dir),
               "label": self.label if db_slug == self._current_slug() else display_label(db_slug)}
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
        label = display_label(db_slug)
        if self.registry.exists(label):
            return label
        return ""

    def _resume_pending_lookups(self) -> None:
        """Reload unfinished per-database lookup queues from the DB files."""
        resumed = 0
        labels = list(sorted(self.registry.list_labels(), key=str.casefold))
        cur_slug = self._current_slug()
        if cur_slug not in {slugify(lbl) for lbl in labels}:
            labels.append(self.label)
        for label in labels:
            db_slug = slugify(label)
            close_after = False
            if db_slug == cur_slug:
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

    # ------------------------------------------------------------------
    # Labeled-database switching
    # ------------------------------------------------------------------
    def _is_all_databases(self) -> bool:
        return bool(getattr(self, "_all_databases_mode", False))

    def _guard_all_databases(self, action: str = "edit products") -> bool:
        if not self._is_all_databases():
            return False
        self._log(f"All databases is a read-only view — choose one database to {action}.")
        return True

    def _collect_all_database_rows(self) -> list[dict]:
        """Load every active database's products into one combined read-only list."""
        rows: list[dict] = []
        labels = self._workflow_allowed_labels(sorted(self.registry.list_labels(), key=str.casefold))
        if self.label not in labels and self._workflow_access_label(self.label) != "none":
            labels.append(self.label)
        cur_slug = self._current_slug()
        for label in labels:
            close_after = False
            try:
                if slugify(label) == cur_slug and getattr(self, "db", None) is not None:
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
            slug = slugify(label)
            for raw in products:
                row = dict(raw)
                row["_db_label"] = label
                row["_db_slug"] = slug
                row["_row_key"] = f"{slug}::{row.get('upc', '')}"
                rows.append(row)
        return rows

    @staticmethod
    def _all_row_matches(row: dict, query: str) -> bool:
        q = str(query or "").strip().lower()
        if not q:
            return True
        return any(q in str(row.get(field) or "").lower() for field in (
            "upc", "title", "brand", "category", "gpc_category", "_db_label", "_db_slug",
        ))

    # ------------------------------------------------------------------
    # Multi-user workflow identity / per-aisle permissions
    # ------------------------------------------------------------------
    def _workflow_allowed_labels(self, labels):
        ident = getattr(self, "workflow_identity", None)
        if not ident:
            return list(labels)
        return [lbl for lbl in labels if workflow_client.access_for_label(ident, lbl) != "none"]

    def _workflow_access_label(self, label=None) -> str:
        ident = getattr(self, "workflow_identity", None)
        if not ident:
            return "manage"
        return workflow_client.access_for_label(ident, label or getattr(self, "label", ""))

    def _workflow_perm(self, key: str, default: bool = True) -> bool:
        ident = getattr(self, "workflow_identity", None)
        if not ident:
            return default
        perms = ident.get("permissions") or {}
        if key in perms:
            return bool(perms.get(key))
        role = str((ident.get("user") or {}).get("role") or "readonly")
        defaults = workflow_client.default_permissions(role)
        if key in defaults:
            return bool(defaults[key])
        return default

    def _workflow_write_ok(self, action: str = "", label=None) -> bool:
        access = self._workflow_access_label(label)
        if access in ("write", "manage"):
            return True
        who = workflow_client.display_name_from_identity(getattr(self, "workflow_identity", None)) or "Workflow user"
        where = label or getattr(self, "label", "")
        if access == "none":
            self._log(f"Workflow: {who} has no access to '{where}' — {action or 'this action'} blocked.")
        else:
            self._log(f"Workflow: {who} has read-only access to '{where}' — {action or 'this action'} blocked.")
        return False

    def _apply_workflow_permissions(self, switch: bool = True, update_choices: bool = True) -> None:
        if getattr(self, "_workflow_switching", False):
            return
        ident = getattr(self, "workflow_identity", None)
        labels = list(sorted(self.registry.list_labels(), key=str.casefold))
        allowed = self._workflow_allowed_labels(labels)
        if switch and allowed and self.label not in allowed and not getattr(self, "_all_databases_mode", False):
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
        all_view = getattr(self, "_all_databases_mode", False)
        state_scan = "disabled" if (all_view or read_only) else "normal"
        if hasattr(self, "scan_entry"):
            try:
                self.scan_entry.configure(state=state_scan)
                if hasattr(self, "scan_add_btn"):
                    self.scan_add_btn.configure(state=state_scan)
            except tk.TclError:
                pass
        def set_state(widget, enabled):
            if widget is None:
                return
            try:
                widget.configure(state="normal" if enabled else "disabled")
            except tk.TclError:
                pass
        set_state(getattr(self, "new_db_btn", None), self._workflow_perm("canManageDatabases", True) and not all_view)
        set_state(getattr(self, "edit_db_btn", None), self._workflow_perm("canManageDatabases", True) and not all_view)
        set_state(getattr(self, "add_cat_btn", None), self._workflow_perm("canAddCategory", True) and not all_view)
        set_state(getattr(self, "manage_cat_btn", None), self._workflow_perm("canAddCategory", True) and not all_view)
        set_state(getattr(self, "sync_btn", None), self._workflow_perm("canSyncWrite", True) and not all_view)
        set_state(getattr(self, "live_btn", None), write_ok and self._workflow_perm("canWriteInventory", True) and not all_view)
        set_state(getattr(self, "audit_lost_btn", None),
                  self._workflow_perm("canAuditCatalog", True) and not all_view)
        set_state(getattr(self, "audit_product_btn", None),
                  self._workflow_perm("canAuditCatalog", True) and not all_view)
        set_state(getattr(self, "inventory_audit_btn", None),
                  write_ok and self._workflow_perm("canAuditInventory", True)
                  and self._workflow_perm("canResetStock", True) and not all_view)
        set_state(getattr(self, "anomalies_btn", None), not all_view)
        set_state(getattr(self, "undo_btn", None), write_ok and self._workflow_perm("canWriteInventory", True) and not all_view)
        set_state(getattr(self, "data_quality_btn", None), not all_view)
        set_state(getattr(self, "copos_populate_btn", None),
                  write_ok and self._workflow_perm("canWriteInventory", True)
                  and self._workflow_perm("canImportData", True) and not all_view)
        set_state(getattr(self, "bulk_cat_btn", None),
                  write_ok and self._workflow_perm("canEditProductMetadata", True) and not all_view)
        action_perms = [
            ("canRelookup", True), ("canWriteInventory", True), ("canWriteInventory", True),
            ("canDeleteInventory", True),
        ]
        for idx, btn in enumerate(getattr(self, "action_buttons", [])):
            key, default = action_perms[idx] if idx < len(action_perms) else ("canWriteInventory", True)
            set_state(btn, write_ok and self._workflow_perm(key, default) and not all_view)
        if hasattr(self, "table_cat_combo"):
            try:
                self.table_cat_combo.configure(state="disabled" if (read_only or all_view) else "readonly")
            except tk.TclError:
                pass
        if hasattr(self, "discontinued_check"):
            try:
                self.discontinued_check.configure(state="disabled" if (read_only or all_view) else "normal")
            except tk.TclError:
                pass
        if ident:
            user = ident.get("user") or {}
            name = workflow_client.display_name_from_identity(ident) or workflow_client.username_from_identity(ident) or "User"
            role = workflow_client.ROLE_LABELS.get(str(user.get("role") or "readonly"), str(user.get("role") or ""))
            if hasattr(self, "cloud_badge"):
                self.cloud_badge.configure(text=f"Workflow: {name} ({role})" + (" · offline identity" if not self.workflow_client.signed_in else "") + " · ")

    def _open_workflow_ui(self) -> None:
        try:
            if self.workflow_window is not None and self.workflow_window.winfo_exists():
                self.workflow_window.lift()
                self.workflow_window.refresh_all()
                return
        except tk.TclError:
            pass
        self.workflow_window = workflow_ui.open_workflow_window(
            self.root, client=self.workflow_client, on_identity=self._on_workflow_identity,
            app_name="Barcode Inventory")

    def _on_workflow_identity(self, identity) -> None:
        self.workflow_identity = identity
        self._apply_workflow_permissions(switch=True)
        if getattr(self, "_all_databases_mode", False):
            self._all_rows = self._collect_all_database_rows()
            self._refresh_all_databases_list()
        else:
            self.refresh_list()
        self._update_queue_status()

    def _refresh_all_databases_list(self, prefer_code: str | None = None) -> None:
        self._close_inline_category_editor()
        query = self.search_var.get() if hasattr(self, "search_var") else ""
        rows = [r for r in self._all_rows if self._all_row_matches(r, query)]
        if self._sort_col:
            rows = sort_rows(rows, self._sort_col, self._sort_desc)
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        for idx, r in enumerate(rows):
            tag = ("not-found" if needs_lookup_highlight(r)
                   else ("even" if idx % 2 == 0 else "odd"))
            title = r.get("title") or "(unknown)"
            if coerce_flag_safe(r.get("discontinued")):
                title = "DISCONTINUED · " + title
            self.tree.insert("", "end", iid=r["_row_key"], tags=(tag,), values=(
                r["upc"], title, r.get("brand") or "",
                r.get("category") or "", r.get("size") or "",
                fmt_price(r.get("srp")), fmt_price(r.get("cost")),
                r.get("quantity_on_hand", 0),
                r.get("_db_label") or ""))
        if prefer_code and self.tree.exists(prefer_code):
            self.tree.selection_set(prefer_code)
            self.tree.focus(prefer_code)
            self.tree.see(prefer_code)
        self.update_stats()
        if hasattr(self, "table_cat_combo"):
            self._on_tree_selection()

    def _set_all_databases_controls(self, active: bool) -> None:
        state = "disabled" if active else "normal"
        for name in ("new_db_btn", "edit_db_btn", "sync_btn", "live_btn",
                     "audit_lost_btn", "audit_product_btn",
                     "inventory_audit_btn", "anomalies_btn",
                     "undo_btn", "data_quality_btn", "copos_populate_btn", "bulk_cat_btn", "add_cat_btn",
                     "manage_cat_btn"):
            btn = getattr(self, name, None)
            if btn is not None:
                try:
                    btn.configure(state=state)
                except tk.TclError:
                    pass
        for btn in getattr(self, "action_buttons", []):
            try:
                btn.configure(state=state)
            except tk.TclError:
                pass
        scan_entry = getattr(self, "scan_entry", None)
        if scan_entry is not None:
            try:
                scan_entry.configure(state=state)
            except tk.TclError:
                pass
        if active:
            if hasattr(self, "table_cat_combo"):
                self.table_cat_combo.configure(state="disabled")
            if hasattr(self, "discontinued_check"):
                self.discontinued_check.configure(state="disabled")
        else:
            self._on_tree_selection()

    def _show_all_databases(self) -> None:
        if self.live_mode:
            self._log("Exit Live Mode to view all databases — Live Mode edits one database at a time.")
            self.db_var.set(self.label)
            return
        self._close_inline_category_editor()
        self._all_databases_mode = True
        self._all_rows = self._collect_all_database_rows()
        self.db_var.set(ALL_DATABASES_LABEL)
        self.header_db_var.set(ALL_DATABASES_LABEL)
        self._update_window_title()
        self._set_all_databases_controls(True)
        self.search_var.set("")
        self.refresh_list()
        self._update_queue_status()
        self._log("Showing all databases (view only) — select a specific database to scan or edit.")

    def _refresh_db_choices(self) -> None:
        all_labels = list(sorted(self.registry.list_labels(), key=str.casefold))
        labels = self._workflow_allowed_labels(all_labels)
        if not labels and self._workflow_access_label(self.label) != "none":
            labels = [self.label]
        self.db_combo.configure(values=[ALL_DATABASES_LABEL] + labels)

    def _update_window_title(self) -> None:
        if self._is_all_databases():
            self.root.title(f"Barcode Inventory — {ALL_DATABASES_LABEL} (view only)")
            return
        suffix = "  ·  LIVE MODE" if self.live_mode else ""
        if self.audit_lost_mode:
            suffix += "  ·  AUDIT LOST TAGS"
        elif self.audit_product_mode:
            suffix += "  ·  AUDIT PRODUCT CATALOG"
        elif self.inventory_audit_mode:
            suffix += "  ·  AUDIT INVENTORY"
        self.root.title(f"Barcode Inventory — {self.label}{suffix}")

    def _style_live_button(self) -> None:
        if not hasattr(self, "live_btn"):
            return
        if self.live_mode:
            self.live_btn.configure(text="Live Mode: ON", bg=MAC["green"], fg="white")
        else:
            self.live_btn.configure(text="Live Mode", bg=MAC["card"], fg=MAC["green"])

    def _on_live_btn_enter(self, event=None) -> None:
        if hasattr(self, "live_btn"):
            self.live_btn.configure(bg="#2FB350" if self.live_mode else MAC["separator"])

    def _on_live_btn_leave(self, event=None) -> None:
        if hasattr(self, "live_btn"):
            self.live_btn.configure(bg=MAC["green"] if self.live_mode else MAC["card"])

    def _style_audit_button(self) -> None:
        if hasattr(self, "audit_lost_btn"):
            if self.audit_lost_mode:
                self.audit_lost_btn.configure(text="Audit lost tags: ON",
                                              bg=MAC["accent"], fg="white")
            else:
                self.audit_lost_btn.configure(text="Audit lost tags",
                                              bg=MAC["card"], fg=MAC["text"])
        if hasattr(self, "audit_product_btn"):
            if self.audit_product_mode:
                self.audit_product_btn.configure(
                    text="Audit product catalog: ON",
                    bg=MAC["accent"], fg="white")
            else:
                self.audit_product_btn.configure(
                    text="Audit product catalog",
                    bg=MAC["card"], fg=MAC["text"])
        if hasattr(self, "inventory_audit_btn"):
            if self.inventory_audit_mode:
                self.inventory_audit_btn.configure(text="Audit inventory: ON",
                                                   bg=MAC["green"], fg="white")
            else:
                self.inventory_audit_btn.configure(text="Audit inventory",
                                                   bg=MAC["card"], fg=MAC["text"])

    def _on_audit_lost_btn_enter(self, event=None) -> None:
        if hasattr(self, "audit_lost_btn"):
            self.audit_lost_btn.configure(
                bg=MAC["accent_hover"] if self.audit_lost_mode else MAC["separator"])

    def _on_audit_lost_btn_leave(self, event=None) -> None:
        if hasattr(self, "audit_lost_btn"):
            self.audit_lost_btn.configure(
                bg=MAC["accent"] if self.audit_lost_mode else MAC["card"])

    def _on_audit_product_btn_enter(self, event=None) -> None:
        if hasattr(self, "audit_product_btn"):
            self.audit_product_btn.configure(
                bg=MAC["accent_hover"] if self.audit_product_mode else MAC["separator"])

    def _on_audit_product_btn_leave(self, event=None) -> None:
        if hasattr(self, "audit_product_btn"):
            self.audit_product_btn.configure(
                bg=MAC["accent"] if self.audit_product_mode else MAC["card"])

    def _on_inventory_audit_btn_enter(self, event=None) -> None:
        if hasattr(self, "inventory_audit_btn"):
            self.inventory_audit_btn.configure(
                bg="#2FB350" if self.inventory_audit_mode else MAC["separator"])

    def _on_inventory_audit_btn_leave(self, event=None) -> None:
        if hasattr(self, "inventory_audit_btn"):
            self.inventory_audit_btn.configure(
                bg=MAC["green"] if self.inventory_audit_mode else MAC["card"])

    def _clear_audit_modes(self, *, keep_lost=False, keep_product=False,
                           keep_inventory=False) -> None:
        self.audit_lost_mode = bool(keep_lost)
        self.audit_product_mode = bool(keep_product)
        self.inventory_audit_mode = bool(keep_inventory)
        popup = getattr(self, "_inventory_audit_popup", None)
        if popup is not None and not self.inventory_audit_mode:
            popup.close_for_new_scan()
        self._style_audit_button()
        self._update_window_title()
        self.refresh_list(prefer_code=self._selected_code())

    def _toggle_audit_lost_mode(self) -> None:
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
        try:
            self.scan_entry.focus_set()
        except Exception:
            pass

    def _toggle_audit_product_mode(self) -> None:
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
                      "UPCs are added and queued for lookup. Green = new catalog item.")
        else:
            self._log("Audit product catalog mode OFF — normal scanning "
                      "(existing quantities increment).")
        try:
            self.scan_entry.focus_set()
        except Exception:
            pass

    def _toggle_inventory_audit_mode(self) -> None:
        if self._guard_all_databases("run audits"):
            return
        """Toggle Audit inventory mode: popup units-on-hand per scanned item."""
        if not self._workflow_write_ok("run audit inventory"):
            return
        if not self._workflow_perm("canAuditInventory", True) or not self._workflow_perm("canResetStock", True):
            self._log("Workflow: run audit inventory blocked — your account does not "
                      "have permission to audit/reset inventory stock.")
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
        try:
            self.scan_entry.focus_set()
        except Exception:
            pass

    def _spoilage_stock_for(self, code: str) -> dict:
        """Read the local Spoilage Tracker dated stock for audit comparison."""
        try:
            path = self.spoilage_db_path
            if path:
                return spoilage_bridge.spoilage_stock_for(code, path)
            return spoilage_bridge.spoilage_stock_for(code)
        except Exception as exc:
            return {"ok": False, "available": False, "error": str(exc),
                    "upc": str(code or ""), "shelf": 0, "backstock": 0,
                    "total": 0, "lots": 0}

    def _reconcile_spoilage_stock(self, code: str, shelf=None, backstock=None,
                                  total=None, create: bool = False,
                                  source_db: str | None = None) -> dict:
        """Mirror a Barcode Inventory stock change into local Spoilage lots."""
        path = getattr(self, "spoilage_db_path", None)
        out = {"ok": False, "changed": False, "skipped": True,
               "error": "spoilage database not configured"}
        if not path:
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
                store_path=path, create=bool(create))
        except Exception as exc:
            return {"ok": False, "changed": False, "skipped": False,
                    "error": str(exc)}
        if res.get("ok") and res.get("changed"):
            self._log(
                f"{code}: Spoilage Tracker stock synced — Shelf "
                f"{res.get('shelf', 0)} · Backstock {res.get('backstock', 0)} "
                f"· Total {res.get('total', total)} units")
        return res

    def _mirror_spoilage_after_stock_change(self, code: str) -> dict:
        return self._reconcile_spoilage_stock(code, create=False)

    def _reconcile_spoilage_after_stock_changes(self, codes: list[str]) -> dict:
        path = getattr(self, "spoilage_db_path", None)
        out = {"ok": False, "changed": False, "skipped": True,
               "error": "spoilage database not configured"}
        if not path or not codes:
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
                rows, source_db=self.label, store_path=path, create=False)
        except Exception as exc:
            return {"ok": False, "changed": False, "skipped": False,
                    "error": str(exc)}
        if res.get("ok") and res.get("changed"):
            self._log(
                f"Spoilage Tracker stock synced for tracked products — "
                f"{int(res.get('updated') or 0) + int(res.get('created') or 0)} "
                f"lot change(s)")
        return res

    def _open_spoilage_check(self, code: str, shelf: int, backstock: int,
                             total: int) -> tuple[bool, str]:
        """Launch the sibling desktop Spoilage Tracker in Inventory check."""
        try:
            ok, msg = spoilage_bridge.launch_spoilage_check(
                code, shelf, backstock, total)
        except Exception as exc:
            ok, msg = False, str(exc)
        if ok:
            self._log(
                f"{code}: opened Spoilage Tracker inventory check "
                f"(Shelf {shelf} · Backstock {backstock} · Total {total})")
        else:
            self._log(f"{code}: could not open Spoilage Tracker check: {msg}")
        return ok, msg

    def _open_inventory_audit_popup(self, code: str, existing: dict) -> None:
        popup = getattr(self, "_inventory_audit_popup", None)
        if popup is not None:
            popup.close_for_new_scan()
            existing = self.db.get(code) or existing
        try:
            spoilage = self._spoilage_stock_for(code)
            self._inventory_audit_popup = InventoryAuditDialog(
                self, code, existing, spoilage=spoilage)
        except Exception as exc:
            self._inventory_audit_popup = None
            self._log(f"{code}: could not open audit inventory popup: {exc}")

    def _open_sync_data_ui(self) -> None:
        if self._guard_all_databases("sync data"):
            return
        if self.live_mode:
            self._log("Sync Data is unavailable in Live Mode — Live Mode already mirrors the cloud database; exit Live Mode to use manual Sync Data.")
            return
        existing = getattr(self, "_sync_data_dialog", None)
        if existing is not None:
            try:
                existing.lift()
                existing.focus_set()
                return
            except tk.TclError:
                self._sync_data_dialog = None
        self._sync_data_dialog = SyncDataDialog(self)

    def _cloud_sync_before_wipe(self) -> None:
        for slug in list(self._pending_jobs):
            self._cancel_pending_database(slug)
        self._pending_jobs.clear()
        try:
            self.db.close()
        except Exception:
            pass

    def _reopen_db_after_sync(self, preferred: str | None = None) -> None:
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
                if slugify(lbl) == slugify(desired):
                    label = lbl
                    break
        if label is None:
            label = "Default" if "Default" in labels else (labels[0] if labels else "Default")
        self.label = label
        self.db = self._open_label_db(label)
        self.db_path = self.db.path
        self.db_var.set(self.label)
        self.header_db_var.set(self.label)
        self._refresh_db_choices()
        self._update_window_title()
        self.search_var.set("")
        self.refresh_list()
        self._update_queue_status()
        try:
            self.scan_entry.focus_set()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Background cloud sync (local mode auto-pull + outbox adapter)
    # ------------------------------------------------------------------
    def _init_cloud_agent(self, db_path, sync_background) -> None:
        """Create the background agent when cloud sync is configured.

        Auto-enabled only for the default ``databases/`` registry (so tests,
        temp registries and ``--db`` single-file mode stay offline unless the
        caller opts in with ``sync_background=True``).
        """
        if db_path is not None and sync_background is None:
            return
        try:
            cfg = cloud_sync.load_cloud_config()
        except Exception:
            return
        enabled = sync_background
        if enabled is None:
            default_base = (Path(__file__).resolve().parent / "databases").resolve()
            try:
                is_default = Path(self.registry.base_dir).resolve() == default_base
            except Exception:
                is_default = False
            enabled = bool(cfg.configured and is_default)
        if not enabled or not cfg.configured:
            return
        try:
            from cloud_agent import CloudAgent
            self.cloud_agent = CloudAgent(
                self.registry, cfg,
                pull_interval=self._cloud_interval,
                emit=self._cloud_events.put,
            )
        except Exception:
            self.cloud_agent = None

    def _poll_cloud_events(self) -> None:
        try:
            while True:
                ev = self._cloud_events.get_nowait()
                self._handle_cloud_event(ev)
        except queue.Empty:
            pass
        try:
            self.root.after(200, self._poll_cloud_events)
        except tk.TclError:
            pass

    def _handle_cloud_event(self, ev) -> None:
        if not isinstance(ev, dict):
            return
        kind = ev.get("type")
        if kind == "log":
            self._log(str(ev.get("text") or ""))
            return
        if kind == "status":
            if hasattr(self, "cloud_var"):
                self.cloud_var.set(str(ev.get("text") or ""))
            return
        if kind == "refresh":
            try:
                self._refresh_db_choices()
                self._refresh_table_category_choices()
                current = self._current_slug()
                slugs = ev.get("slugs") or []
                if ev.get("all") or not slugs or current in slugs:
                    self.refresh_list(prefer_code=self._selected_code())
                else:
                    self.update_stats()
            except tk.TclError:
                pass

    def _cloud_pause_for_manual(self) -> None:
        """Called from a worker thread before manual Sync Data runs."""
        if self.cloud_agent is not None:
            self.cloud_agent.pause(wait=True)

    def _cloud_resume_after_manual(self) -> None:
        if self.cloud_agent is not None:
            self.cloud_agent.resume(reload=True)

    def _stop_cloud_agent(self) -> None:
        agent = getattr(self, "cloud_agent", None)
        if agent is not None:
            try:
                agent.stop(timeout=1.5)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Live Mode (desktop as a cloud-database client)
    # ------------------------------------------------------------------
    def _open_label_db(self, label: str):
        if self.live_mode:
            path = self.registry.path_for(label)
            return LiveInventoryDB(str(path), self)
        agent = getattr(self, "cloud_agent", None)
        if agent is not None:
            from cloud_agent import SyncedInventoryDB
            slug = slugify(label)
            path = cloud_sync.local_db_path(self.registry, slug)
            return SyncedInventoryDB(str(path), agent, slug, label,
                                     audit_getter=lambda: self.audit_product_mode)
        return self.registry.open(label)

    def _live_op_id(self, prefix: str = "desk") -> str:
        return f"{prefix}_{time.time_ns()}_{int(time.monotonic() * 1000) % 100000}"

    def _schedule_live_refresh(self, delay_ms: int = 30000) -> None:
        if not self.live_mode:
            return
        if self._live_refresh_id:
            try:
                self.root.after_cancel(self._live_refresh_id)
            except Exception:
                pass
            self._live_refresh_id = None
        try:
            self._live_refresh_id = self.root.after(max(500, int(delay_ms)), self._start_live_refresh)
        except Exception:
            self._live_refresh_id = None

    def _start_live_refresh(self) -> None:
        self._live_refresh_id = None
        if not self.live_mode or self._live_refreshing:
            if self.live_mode and not self._live_refreshing:
                self._schedule_live_refresh(30000)
            return
        try:
            modal_open = (self.root.grab_current() is not None or
                          self._inventory_audit_popup is not None or
                          self._sync_data_dialog is not None or
                          self._live_resolving)
        except Exception:
            modal_open = True
        if modal_open:
            self._schedule_live_refresh(5000)
            return
        self._live_refreshing = True
        reg = self._live_registry
        cfg = self._live_cfg

        def work():
            try:
                res = cloud_sync.live_refresh_mirror(reg, cfg)
                err = None
            except Exception as exc:
                res = None
                err = str(exc)
            self._live_results.put(("refresh", res, err))

        threading.Thread(target=work, daemon=True, name="live-refresh").start()

    def _live_worker(self) -> None:
        while True:
            item = self._live_q.get()
            if item is None:
                return
            self._live_paused.wait()
            if item.get("cancelled"):
                continue
            cfg = item.get("cfg") or self._live_cfg
            if cfg is None:
                kind = "relookup" if item.get("action") == "relookup" else "scan"
                self._live_results.put((kind, item, None,
                                        cloud_sync.CloudSyncError("Cloud settings missing.")))
                continue
            if item.get("action") == "relookup":
                payload = {"db": item["db"], "upc": item["code"], "op_id": item["op_id"]}
                data = None
                err = None
                for attempt in range(3):
                    try:
                        data = cloud_sync.live_request(cfg, "POST", "/api/inventory/relookup",
                                                       payload, timeout=30)
                        err = None
                        break
                    except cloud_sync.CloudSyncError as exc:
                        err = exc
                        if exc.status or attempt == 2:
                            break
                        time.sleep(1.0 + attempt)
                self._live_results.put(("relookup", item, data, err))
                continue
            payload = {
                "db": item["db"], "upc": item["code"], "quantity_delta": 1,
                "audit": bool(item.get("audit")),
                "op_id": item["op_id"],
            }
            if item.get("new_upc") or item.get("force"):
                payload["base_rev"] = int(item.get("base_rev") or 0)
            if item.get("force"):
                payload["force"] = True
            data = None
            err = None
            for attempt in range(3):
                try:
                    data = cloud_sync.live_request(cfg, "POST", "/api/inventory/scan",
                                                   payload, timeout=20)
                    err = None
                    break
                except cloud_sync.CloudConflictError as exc:
                    err = exc
                    break
                except cloud_sync.CloudSyncError as exc:
                    err = exc
                    if exc.status or attempt == 2:
                        break
                    time.sleep(1.0 + attempt)
            self._live_results.put(("scan", item, data, err))

    def _live_show_conflict(self, data: dict) -> str:
        dlg = LiveConflictDialog(self, data)
        try:
            self.root.wait_window(dlg)
        except tk.TclError:
            return "keep"
        return dlg.choice

    def _mirror_import(self, db_slug: str, rec: dict) -> None:
        if not rec or not rec.get("upc"):
            return
        if self.live_mode and slugify(self.label) == db_slug:
            try:
                InventoryDB.import_product(self.db, rec, overwrite=True)
            except Exception:
                pass
        else:
            try:
                path = self._live_registry.base_dir / f"{db_slug}.db"
                db = InventoryDB(str(path))
                try:
                    db.import_product(rec, overwrite=True)
                finally:
                    db.close()
            except Exception:
                pass

    def _live_update_fields(self, code: str, fields: dict, base_fields=None):
        cfg = self._live_cfg
        slug = self._current_slug()
        row = self.db.get(code) or {}
        payload_fields = dict(fields)
        baseline = dict(base_fields) if isinstance(base_fields, dict) else {
            key: row.get(key) for key in payload_fields}
        base_rev = int(row.get("rev") or 0)
        path = (f"/api/inventory/products/{urllib.parse.quote(code, safe='')}"
                f"?db={urllib.parse.quote(slug, safe='')}")
        force = False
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
                data = cloud_sync.live_request(cfg, "PATCH", path, payload, timeout=20)
            except cloud_sync.CloudConflictError as exc:
                data = exc.data or {}
                self._live_resolving = True
                choice = self._live_show_conflict(data)
                self._live_resolving = False
                conflicts = data.get("conflicts") if isinstance(
                    data.get("conflicts"), list) else []
                first = conflicts[0] if conflicts and isinstance(
                    conflicts[0], dict) else {}
                c = data.get("conflict") or {}
                who = first.get("updated_by") or c.get("updated_by") or \
                    "another device"
                labels = ", ".join(
                    str(item.get("label") or str(item.get("field") or "").replace("_", " "))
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
                    safe = {
                        key: value for key, value in payload_fields.items()
                        if key not in conflict_fields
                    }
                    cloud_prod = data.get("product") or {}
                    if safe:
                        safe_payload = dict(safe)
                        safe_payload["op_id"] = self._live_op_id("edit")
                        safe_payload["base_rev"] = int(c.get("current_rev") or 0)
                        prod = cloud_prod
                        try:
                            retry = cloud_sync.live_request(
                                cfg, "PATCH", path, safe_payload, timeout=20)
                            prod = retry.get("product") or prod
                        except cloud_sync.CloudSyncError as err2:
                            self._log(
                                f"Live Mode: {code} — kept existing {labels} "
                                f"(changed by {who}); other fields not saved: {err2}")
                            if prod:
                                self._mirror_import(slug, prod)
                            return self.db.get(code) or prod
                        if prod:
                            self._mirror_import(slug, prod)
                        self._log(
                            f"Live Mode: {code} — kept existing {labels} "
                            f"(changed by {who}); saved other fields")
                        return self.db.get(code) or prod
                    if cloud_prod:
                        self._mirror_import(slug, cloud_prod)
                    self._log(
                        f"Live Mode: kept existing {labels} for {code} "
                        f"(changed by {who})")
                    return self.db.get(code) or cloud_prod
                prod = data.get("product") or {}
                if prod:
                    self._mirror_import(slug, prod)
                self._log(f"Live Mode: kept existing data for {code} (changed by {who})")
                return self.db.get(code) or prod
            except cloud_sync.CloudSyncError as exc:
                self._log(f"Live Mode edit failed for {code}: {exc}")
                return row
            prod = data.get("product") or {}
            if prod:
                self._mirror_import(slug, prod)
            notices = data.get("notices") if isinstance(
                data.get("notices"), list) else []
            extra = ""
            if notices:
                extra = " · also changed elsewhere: " + ", ".join(
                    f"{n.get('label') or n.get('field')}"
                    + (f" by {n.get('updated_by')}" if n.get("updated_by") else "")
                    for n in notices if isinstance(n, dict))
            self._log(f"{code}: live edit saved" +
                      (f" (by {prod.get('updated_by')})" if prod.get("updated_by") else "") +
                      (" [forced]" if force else "") + extra)
            return prod
        return row

    def _live_set_quantity(self, code: str, quantity: int):
        return self._live_update_fields(code, {"quantity_on_hand": int(quantity)})

    def _live_delete_product(self, code: str):
        cfg = self._live_cfg
        slug = self._current_slug()
        row = self.db.get(code) or {}
        base_rev = int(row.get("rev") or 0)
        path = (f"/api/inventory/products/{urllib.parse.quote(code, safe='')}"
                f"?db={urllib.parse.quote(slug, safe='')}")
        for attempt in range(2):
            payload = {"db": slug, "op_id": self._live_op_id("del"),
                       "base_rev": base_rev}
            if attempt == 1:
                payload["force"] = True
            try:
                cloud_sync.live_request(cfg, "DELETE", path, payload, timeout=20)
            except cloud_sync.CloudConflictError as exc:
                self._live_resolving = True
                choice = self._live_show_conflict(exc.data)
                self._live_resolving = False
                if choice == "force":
                    base_rev = int((exc.data.get("conflict") or {}).get("current_rev") or 0)
                    continue
                prod = (exc.data or {}).get("product") or {}
                if prod:
                    self._mirror_import(slug, prod)
                self._log(f"Live Mode: delete cancelled for {code} — kept existing data")
                return False
            except cloud_sync.CloudSyncError as exc:
                self._log(f"Live Mode delete failed for {code}: {exc}")
                return False
            try:
                InventoryDB.delete(self.db, code)
            except Exception:
                pass
            self._log(f"{code}: deleted live (cloud)" + (" [forced]" if attempt == 1 else ""))
            return True
        return False

    def _live_relookup(self, code: str) -> None:
        slug = self._current_slug()
        try:
            data = cloud_sync.live_request(self._live_cfg, "POST", "/api/inventory/relookup", {
                "db": slug, "upc": code, "op_id": self._live_op_id("relookup"),
            }, timeout=30)
        except cloud_sync.CloudSyncError as exc:
            self._log(f"{code}: live re-lookup failed: {exc}")
            return
        prod = data.get("product") or {}
        if prod:
            self._mirror_import(slug, prod)
        self.refresh_list(prefer_code=code)
        check = data.get("lookup") or {}
        if check.get("found"):
            self._log(f"{code}: live re-lookup found via {check.get('source') or 'online'}")
        else:
            self._log(f"{code}: live re-lookup found no new match")

    def _live_process_scan(self, code: str) -> None:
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
            else:
                self._log(f"{code}: not in {self.label} — audit lost tags "
                          f"skipped (known catalog only; use Audit product "
                          f"catalog to add new items)")
            return
        if self.audit_product_mode and existing is not None:
            self._log(f"{code}: already in {self.label} — audit product "
                      f"catalog ignored (qty unchanged: {existing['quantity_on_hand']})")
            return
        item = {
            "code": code, "db": self._current_slug(),
            "audit": bool(self.audit_product_mode),
            "audit_mode": "product" if self.audit_product_mode else "",
            "base_rev": int(existing.get("rev") or 0) if existing else 0,
            "new_upc": existing is None and not self.audit_product_mode,
            "op_id": self._live_op_id("scan"), "cfg": self._live_cfg,
            "label": self.label,
        }
        self._live_pending += 1
        self._live_q.put(item)
        self._update_queue_status()

    def _poll_live_results(self) -> None:
        try:
            if self._live_resolving:
                self.root.after(150, self._poll_live_results)
                return
            try:
                while True:
                    ev = self._live_results.get_nowait()
                    self._handle_live_event(ev)
            except queue.Empty:
                pass
            self.root.after(100, self._poll_live_results)
        except tk.TclError:
            return

    def _handle_live_event(self, ev) -> None:
        kind = ev[0]
        if kind == "refresh":
            res, err = ev[1], ev[2]
            self._live_refreshing = False
            if not self.live_mode:
                return
            if err:
                self._log(f"Live refresh failed: {err}")
                self._schedule_live_refresh(15000)
                return
            self._refresh_db_choices()
            labels = list(sorted(self.registry.list_labels(), key=str.casefold))
            if self.label not in labels:
                old_slug = slugify(self.label)
                pick = next((l for l in labels if slugify(l) == old_slug), None) or                     ("Default" if "Default" in labels else (labels[0] if labels else "Default"))
                self._reopen_db_after_sync(preferred=pick)
            else:
                self.category_reg = CategoryRegistry(base_dir=self.registry.base_dir)
                self._refresh_table_category_choices()
                self.refresh_list()
            self._update_queue_status()
            changed = (res or {}).get("changed", 0)
            if changed:
                self._log(f"Live refresh: {changed} cloud row(s) synced ({(res or {}).get('databases', 0)} databases)")
            self._schedule_live_refresh(30000)
            return
        if kind == "relookup":
            item, data, err = ev[1], ev[2], ev[3]
            code = item.get("code") or ""
            slug = item.get("db") or ""
            self._live_relookup_codes.discard(code)
            self._live_pending = max(0, self._live_pending - 1)
            if err:
                self._log(f"{code}: live re-lookup failed: {err}")
                self._update_queue_status()
                return
            prod = (data or {}).get("product") or {}
            if prod and slug:
                self._mirror_import(slug, prod)
            check = (data or {}).get("lookup") or {}
            if check.get("found"):
                self._log(f"{code}: live re-lookup found via {check.get('source') or 'online'}")
            else:
                self._log(f"{code}: live re-lookup found no new match")
            if self.live_mode and slug and slugify(self.label) == slug:
                self.refresh_list(prefer_code=code)
            self._update_queue_status()
            return
        if kind == "scan":
            item, data, err = ev[1], ev[2], ev[3]
            slug = item["db"]
            is_current = slugify(self.label) == slug
            if isinstance(err, cloud_sync.CloudConflictError):
                self._live_paused.clear()
                self._live_resolving = True
                choice = self._live_show_conflict(err.data)
                self._live_resolving = False
                conflict = (err.data or {}).get("conflict") or {}
                if choice == "force":
                    retry = dict(item)
                    retry["base_rev"] = int(conflict.get("current_rev") or 0)
                    retry["force"] = True
                    retry["op_id"] = self._live_op_id("scan")
                    self._live_q.put(retry)
                    self._log(f"{item['code']}: conflict — forcing live add/edit (rev {conflict.get('current_rev')})")
                else:
                    prod = (err.data or {}).get("product") or {}
                    if prod:
                        self._mirror_import(slug, prod)
                    self._live_pending = max(0, self._live_pending - 1)
                    who = conflict.get("updated_by") or "another device"
                    self._log(f"{item['code']}: conflict — kept existing/conflicting data from {who}; scan not applied")
                    if is_current:
                        self.refresh_list(prefer_code=item["code"])
                self._live_paused.set()
                self._update_queue_status()
                return
            self._live_paused.set()
            if err:
                self._live_pending = max(0, self._live_pending - 1)
                self._log(f"Live Mode scan failed for {item['code']}: {err} — not saved!")
                try:
                    self.root.bell()
                except Exception:
                    pass
                self._update_queue_status()
                return
            self._live_pending = max(0, self._live_pending - 1)
            product = data.get("product") or {}
            audit_info = data.get("audit") or {}
            audit_ignored = bool(audit_info.get("ignored"))
            is_new_audit = bool(item.get("audit") and audit_info.get("added")
                                and not audit_info.get("forced"))
            if is_new_audit:
                self._mark_audit_scan(item["code"], True, slug)
            if audit_ignored:
                if product:
                    self._mirror_import(slug, product)
                self._log(f"{item['code']}: live audit product catalog — already in {item.get('label', slug)} (ignored, qty unchanged)")
                if is_current:
                    self.refresh_list(prefer_code=item["code"])
            else:
                if product:
                    self._mirror_import(slug, product)
                    self._mirror_spoilage_after_stock_change(item["code"])
                msg = (f"{item['code']}  {product.get('title') or '(no title)'}  "
                       f"[live qty {product.get('quantity_on_hand')}]")
                if data.get("audit") and data["audit"].get("added"):
                    msg = "Live audit product catalog: new UPC added — " + msg
                if data.get("audit") and data["audit"].get("forced"):
                    msg += " (forced)"
                if data.get("lookup", {}).get("queued"):
                    msg += " · lookup queued"
                    self._schedule_live_refresh(3500)
                self._log(msg)
                if is_current:
                    self.refresh_list(prefer_code=item["code"])
            self._update_queue_status()

    def _toggle_live_mode(self) -> None:
        if self._guard_all_databases("use Live Mode"):
            return
        if not self.live_mode:
            cfg = cloud_sync.load_cloud_config()
            if not cfg.configured:
                self._log("Live Mode needs cloud settings — open Sync Data, enter the URL + token, then try again.")
                return
            try:
                export = cloud_sync.export_cloud_inventory(cfg)
            except Exception as exc:
                self._log(f"Live Mode could not reach the cloud database: {exc}")
                return
            live_reg = DatabaseRegistry(base_dir=self.registry.base_dir / "live-mirror")
            try:
                cloud_sync.live_refresh_mirror(live_reg, cfg, export)
            except Exception as exc:
                self._log(f"Live Mode mirror setup failed: {exc}")
                return
            old_slug = self._current_slug()
            self._local_registry = self.registry
            self._live_registry = live_reg
            self._live_cfg = cfg
            self.live_mode = True
            if self.cloud_agent is not None:
                self.cloud_agent.pause()
            try:
                self.db.close()
            except Exception:
                pass
            self.registry = live_reg
            self.category_reg = CategoryRegistry(base_dir=live_reg.base_dir)
            labels = list(sorted(live_reg.list_labels(), key=str.casefold))
            pick = next((l for l in labels if slugify(l) == old_slug), None) or \
                ("Default" if "Default" in labels else (labels[0] if labels else "Default"))
            self.label = pick
            self.db = self._open_label_db(pick)
            self.db_path = self.db.path
            self.db_var.set(self.label)
            self.header_db_var.set(self.label)
            self._refresh_db_choices()
            self._refresh_table_category_choices()
            self._update_window_title()
            self.refresh_list()
            self._update_queue_status()
            for btn in (self.new_db_btn, self.edit_db_btn, self.sync_btn,
                        self.add_cat_btn, self.manage_cat_btn):
                try:
                    btn.configure(state="disabled")
                except Exception:
                    pass
            self._style_live_button()
            self._schedule_live_refresh(30000)
            self._log("Live Mode ON — this desktop is now a client of the shared cloud database; "
                      "scans and edits go straight to cloud and refresh every 30s. Local databases "
                      "stay untouched; turn Live Mode off to return to them.")
            try:
                self.scan_entry.focus_set()
            except Exception:
                pass
        else:
            if self._live_pending > 0 or not self._live_q.empty() or self._live_resolving:
                self._log(f"Live Mode: {self._live_pending} live scan(s) still queued — wait for them to finish before exiting.")
                return
            if self._live_refresh_id:
                try:
                    self.root.after_cancel(self._live_refresh_id)
                except Exception:
                    pass
                self._live_refresh_id = None
            old_slug = self._current_slug()
            self.live_mode = False
            try:
                self.db.close()
            except Exception:
                pass
            self.registry = self._local_registry
            self.category_reg = CategoryRegistry(base_dir=self.registry.base_dir)
            labels = list(sorted(self.registry.list_labels(), key=str.casefold))
            pick = next((l for l in labels if slugify(l) == old_slug), None) or \
                ("Default" if "Default" in labels else (labels[0] if labels else "Default"))
            self.label = pick
            self.db = self.registry.open(pick)
            self.db_path = self.db.path
            self.db_var.set(self.label)
            self.header_db_var.set(self.label)
            self._refresh_db_choices()
            self._refresh_table_category_choices()
            self._update_window_title()
            self.refresh_list()
            self._update_queue_status()
            for btn in (self.new_db_btn, self.edit_db_btn, self.sync_btn,
                        self.add_cat_btn, self.manage_cat_btn):
                try:
                    btn.configure(state="normal")
                except Exception:
                    pass
            self._style_live_button()
            if self.cloud_agent is not None:
                self.cloud_agent.resume()
            self._log("Live Mode OFF — returned to the local SQLite databases "
                      "(manually sync with Sync Data or merge safely on app exit).")
            try:
                self.scan_entry.focus_set()
            except Exception:
                pass

    def prepare_close(self) -> None:
        """Close hooks: stop background sync, then merge additively on exit."""
        self._stop_cloud_agent()
        try:
            self.db.close()
        except Exception:
            pass
        if self.live_mode:
            return
        try:
            cfg = cloud_sync.load_cloud_config()
            default_base = (Path(__file__).resolve().parent / "databases").resolve()
            is_default = Path(self.registry.base_dir).resolve() == default_base
            if cfg.configured and is_default:
                def work():
                    try:
                        cloud_sync.merge_catalogs(self.registry, cfg)
                    except Exception:
                        pass
                t = threading.Thread(target=work, daemon=True, name="exit-cloud-merge")
                t.start()
                t.join(timeout=4.0)
        except Exception:
            pass

    def _switch_db(self, label: str) -> None:
        """Open the labeled database.

        Pending lookups are queued per database and are NOT cancelled here:
        the old database's backlog keeps finishing in the background while
        the new database gets its own queue.
        """
        new_label = display_label(slugify(label))
        leaving_all = self._is_all_databases()
        if leaving_all:
            self._all_databases_mode = False
            self._all_rows = []
        if slugify(new_label) == slugify(self.label):
            if leaving_all:
                self._set_all_databases_controls(False)
                self.db_var.set(self.label)
                self.header_db_var.set(self.label)
                self._update_window_title()
                self.search_var.set("")
                self.refresh_list()
                self._update_queue_status()
                self._log(f"Returned to database '{self.label}' (editing enabled).")
                self.scan_entry.focus_set()
                return
            self.db_var.set(self.label)
            return
        if leaving_all:
            self._set_all_databases_controls(False)
            self._all_rows = []
        old_label = self.label
        self.db.close()
        self.db = self._open_label_db(new_label)
        self.label = new_label
        self.db_path = self.db.path
        self.db_var.set(self.label)
        self.header_db_var.set(self.label)
        self._refresh_db_choices()
        self._update_window_title()
        self.search_var.set("")
        self.refresh_list()
        self._update_queue_status()
        self._log(f"Switched from '{old_label}' to '{self.label}': {self.db_path}")
        self._apply_workflow_permissions(switch=False, update_choices=False)
        self.scan_entry.focus_set()

    def _on_db_select(self, event=None) -> None:
        selected = self.db_var.get()
        if selected == ALL_DATABASES_LABEL:
            self._show_all_databases()
        else:
            if self._workflow_access_label(selected) == "none":
                self._log(f"Workflow: no access to database '{selected}'.")
                self.db_var.set(self.label)
                return
            self._switch_db(selected)

    def _add_category_ui(self) -> None:
        if self._guard_all_databases("edit categories"):
            return
        if self.live_mode:
            self._log("Unavailable in Live Mode — database/category management stays local; exit Live Mode or use the web app.")
            return
        """Small dialog from the main screen: add a new category preset."""
        dialog = tk.Toplevel(self.root)
        dialog.title("Add category")
        dialog.configure(bg=MAC["card"])
        dialog.geometry("460x210")
        dialog.resizable(False, False)
        dialog.transient(self.root)

        tk.Label(dialog,
                 text="New product category (added to the shared dropdown):",
                 font=MAC["font"] + (12,), fg=MAC["text"],
                 bg=MAC["card"], anchor="w").pack(fill="x", padx=20,
                                                  pady=(20, 6))
        entry_box = tk.Entry(dialog, font=MAC["font"] + (13,),
                             relief="solid", borderwidth=1)
        entry_box.pack(fill="x", padx=20, pady=4)

        err_var = tk.StringVar(value="")
        tk.Label(dialog, textvariable=err_var, font=MAC["font"] + (10,),
                 fg=MAC["orange"], bg=MAC["card"], anchor="w").pack(
            fill="x", padx=20, pady=(2, 0))

        added: dict = {"name": None}

        def submit():
            ok, msg = self.category_reg.add(entry_box.get())
            if not ok:
                err_var.set(msg)
                return
            added["name"] = msg
            dialog.destroy()

        btn_row = tk.Frame(dialog, bg=MAC["card"])
        btn_row.pack(fill="x", padx=20, pady=(6, 0))
        add_btn = tk.Button(btn_row, text="Add category", command=submit,
                            font=MAC["font"] + (11,),
                            bg=MAC["accent"], fg="white",
                            relief="flat", borderwidth=0,
                            padx=12, pady=4, cursor="hand2")
        add_btn.pack(side="right")
        add_btn.bind("<Enter>", lambda e: add_btn.configure(
            bg=MAC["accent_hover"]))
        add_btn.bind("<Leave>", lambda e: add_btn.configure(bg=MAC["accent"]))
        cancel_btn = tk.Button(btn_row, text="Cancel",
                               command=dialog.destroy,
                               font=MAC["font"] + (11,),
                               bg=MAC["card"], fg=MAC["secondary"],
                               relief="flat", borderwidth=0,
                               padx=12, pady=4, cursor="hand2")
        cancel_btn.pack(side="right", padx=(0, 6))
        cancel_btn.bind("<Enter>", lambda e: cancel_btn.configure(
            bg=MAC["separator"]))
        cancel_btn.bind("<Leave>", lambda e: cancel_btn.configure(
            bg=MAC["card"]))

        entry_box.bind("<Return>", lambda e: submit())
        entry_box.focus_set()
        dialog.wait_window()
        if added["name"]:
            self._log(f"Added category '{added['name']}' to the category "
                      f"dropdown")
            self._refresh_table_category_choices()
            self._on_tree_selection()

    def _new_database_ui(self) -> None:
        if self._guard_all_databases("manage databases"):
            return
        if self.live_mode:
            self._log("Unavailable in Live Mode — database/category management stays local; exit Live Mode or use the web app.")
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("New database")
        dialog.configure(bg=MAC["card"])
        dialog.geometry("400x180")
        dialog.resizable(False, False)

        tk.Label(dialog, text="New database label (e.g. an aisle):",
                 font=MAC["font"] + (12,), fg=MAC["text"],
                 bg=MAC["card"], anchor="w").pack(fill="x", padx=20, pady=(20, 6))
        entry_box = tk.Entry(dialog, font=MAC["font"] + (13,),
                             relief="solid", borderwidth=1)
        entry_box.pack(fill="x", padx=20, pady=4)

        result = {"label": None}

        def create():
            text = entry_box.get().strip()
            if not text:
                messagebox.showwarning("New database",
                                       "Enter a label first.", parent=dialog)
                return
            result["label"] = text
            dialog.destroy()

        btn_row = tk.Frame(dialog, bg=MAC["card"])
        btn_row.pack(fill="x", padx=20, pady=(14, 0))
        create_btn = tk.Button(btn_row, text="Create & switch",
                               command=create,
                               font=MAC["font"] + (11,),
                               bg=MAC["accent"], fg="white",
                               relief="flat", borderwidth=0,
                               padx=12, pady=4, cursor="hand2")
        create_btn.pack(side="right")
        create_btn.bind("<Enter>", lambda e: create_btn.configure(bg=MAC["accent_hover"]))
        create_btn.bind("<Leave>", lambda e: create_btn.configure(bg=MAC["accent"]))
        cancel_btn = tk.Button(btn_row, text="Cancel",
                               command=dialog.destroy,
                               font=MAC["font"] + (11,),
                               bg=MAC["card"], fg=MAC["secondary"],
                               relief="flat", borderwidth=0,
                               padx=12, pady=4, cursor="hand2")
        cancel_btn.pack(side="right", padx=(0, 6))
        cancel_btn.bind("<Enter>", lambda e: cancel_btn.configure(bg=MAC["separator"]))
        cancel_btn.bind("<Leave>", lambda e: cancel_btn.configure(bg=MAC["card"]))

        entry_box.bind("<Return>", lambda e: create())
        entry_box.focus_set()
        dialog.wait_window()
        if result["label"]:
            self._switch_db(result["label"])

    def _edit_databases_ui(self) -> None:
        if self._guard_all_databases("manage databases"):
            return
        if self.live_mode:
            self._log("Unavailable in Live Mode — database/category management stays local; exit Live Mode or use the web app.")
            return
        """Open the Edit databases popup (reorder / rename / delete)."""
        existing = getattr(self, "_edit_dialog", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.lift()
                    existing.focus_set()
                    return
            except tk.TclError:
                pass
        self._edit_dialog = EditDatabasesDialog(self.root, self)

    def database_stats(self, label: str) -> dict:
        """Stats for a labeled database without switching to it."""
        if slugify(label) == slugify(self.label):
            return self.db.stats()
        db = self.registry.open(label)
        try:
            return db.stats()
        finally:
            db.close()

    def delete_database(self, label: str) -> tuple[bool, str]:
        """Delete a labeled database (switching away first if it is open)."""
        db_slug = slugify(label)
        if db_slug == self._current_slug():
            self._switch_db(DEFAULT_DATABASE_LABEL)
        ok, message = self.registry.delete(label)
        if ok:
            self._cancel_pending_database(db_slug)
            self._update_queue_status()
        self._refresh_db_choices()
        self._log(message)
        return ok, message

    def rename_database(self, old_label: str, new_label: str) -> tuple[bool, str]:
        """Rename a labeled database (reopening it if it is the open one)."""
        old_slug = slugify(old_label)
        new_slug = slugify(new_label)
        was_current = old_slug == self._current_slug()
        if was_current:
            self.db.close()  # release the file before renaming it
        ok, message = self.registry.rename(old_label, new_label)
        if not ok:
            if was_current:
                self.db = self._open_label_db(old_label)
            return False, message
        self._rename_pending_database(old_slug, new_slug)
        if was_current:
            self._switch_db(new_label)
        self._refresh_db_choices()
        self._update_queue_status()
        self._log(message)
        return True, message

    def copy_database(self, label: str) -> tuple[bool, str]:
        """Clone a labeled database to the next free '<label> <n>' name."""
        ok, message = self.registry.copy(label)
        self._refresh_db_choices()
        self._log(message)
        return ok, message

    def clear_database(self, label: str) -> tuple[bool, int]:
        """Remove every product entry from a labeled database (keeps the DB)."""
        if not self.registry.exists(label):
            return False, 0
        db_slug = slugify(label)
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
        self._update_queue_status()
        self._log(f"Cleared entries in '{display_label(slugify(label))}' "
                  f"({removed} products removed).")
        return True, removed

    # ------------------------------------------------------------------
    # Scan handling
    # ------------------------------------------------------------------
    def _already_handled(self, code: str) -> bool:
        last_code, last_t = self._last_scan
        return code == last_code and (time.monotonic() - last_t) < 0.5

    def _handle_code(self, code: str) -> None:
        self._last_scan = (code, time.monotonic())
        self.process_scan(code)

    def quick_add_product_to_label(self, upc, label):
        if self._guard_all_databases("add products"):
            return False, "Choose one database first."
        if not self._workflow_perm("canCreateProducts", True) or not self._workflow_perm("canWriteInventory", True):
            return False, "Your account does not have permission to create new products."
        code = normalize_code(str(upc or ""))
        if not code or not code.isdigit():
            return False, "Invalid UPC/EAN."
        target = display_label(slugify(str(label or "")))
        allowed = self._workflow_allowed_labels(self.registry.list_labels())
        if target not in allowed:
            return False, "Choose an aisle database you can access."
        if self._workflow_access_label(target) not in ("write", "manage"):
            return False, f"You only have read access to '{target}'."
        if slugify(target) != slugify(self.label):
            self._switch_db(target)
        if slugify(target) != slugify(self.label):
            return False, f"Could not switch to '{target}'."
        if not self._workflow_write_ok("add products", target):
            return False, f"You do not have write access to '{target}'."
        existing = self.db.get(code)
        if existing is not None:
            self.refresh_list(prefer_code=code)
            return True, existing
        rec = self.db.record_scan(code, {"lookup_status": "not_found"}, [], 0)
        try:
            self._mirror_spoilage_after_stock_change(code)
        except Exception:
            pass
        self._queue_refresh(code, log=True)
        self._log(f"Quick add: added product {code} to '{self.label}' — queued for automatic lookup.")
        self.refresh_list(prefer_code=code)
        return True, self.db.get(code) or rec

    def open_quick_add_for_upc(self, upc):
        code = normalize_code(str(upc or ""))
        if not code or not code.isdigit():
            return None
        if self._guard_all_databases("add products"):
            return None
        if not self._workflow_perm("canCreateProducts", True) or not self._workflow_perm("canWriteInventory", True):
            self._log("Workflow: quick add blocked — your account does not have permission to create products.")
            return None
        labels = [lbl for lbl in sorted(self._workflow_allowed_labels(self.registry.list_labels()),
                                        key=str.casefold)
                  if self._workflow_access_label(lbl) in ("write", "manage")]
        if not labels:
            self._log("Workflow: quick add blocked — no writable aisle databases available.")
            return None
        win = tk.Toplevel(self.root)
        win.title("Add product to Barcode Inventory")
        win.transient(self.root)
        try:
            win.grab_set()
        except Exception:
            pass
        body = ttk.Frame(win, padding=18)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=f"UPC/EAN {code}", style="Title.TLabel").pack(anchor="w")
        ttk.Label(body, text=("Choose the aisle/database this item belongs in. The item is "
                              "added with quantity 0 and no product details; the online lookup "
                              "runs automatically so you can see whether it was found."),
                  wraplength=460, justify="left").pack(anchor="w", pady=(6, 10))
        ttk.Label(body, text="Database to add this item to").pack(anchor="w")
        values = ["Select database…"] + labels
        combo = ttk.Combobox(body, state="readonly", values=values, width=38)
        combo.current(0)
        combo.pack(anchor="w", pady=(2, 10))
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(8, 0))
        add_btn = tk.Button(row, text="Add product", state="disabled")
        cancel = tk.Button(row, text="Cancel", command=win.destroy)
        cancel.pack(side="right")
        add_btn.pack(side="right", padx=(0, 8))

        def on_pick(_event=None):
            add_btn.configure(state="normal" if combo.current() > 0 else "disabled")

        def on_add():
            idx = combo.current()
            if idx <= 0:
                return
            chosen = combo.get().strip()
            if not messagebox.askyesno(
                    "Confirm add product",
                    f"Add product {code} to database '{chosen}'?\n\n"
                    "It will be added with quantity 0 and no product details; the "
                    "online lookup runs automatically.", parent=win):
                return
            win.destroy()
            ok, msg = self.quick_add_product_to_label(code, chosen)
            if not ok:
                self._log(str(msg))

        combo.bind("<<ComboboxSelected>>", on_pick)
        add_btn.configure(command=on_add)
        return win

    def _manual_add(self, event=None):
        code = normalize_code(self.scan_entry.get())
        if not code:
            return "break"
        self.scan_entry.delete(0, "end")
        if not self._already_handled(code):
            self._handle_code(code)
        return "break"

    def _on_global_key(self, event):
        """Detect keyboard-wedge bursts anywhere in the window."""
        if event.widget is getattr(self, "search_entry", None):
            return
        if event.widget is getattr(self, "db_combo", None):
            return
        if event.widget is getattr(self, "table_cat_combo", None):
            return
        if event.keysym in ("Return", "KP_Enter"):
            if len(self._buf) >= 8 and is_rapid_sequence(self._times):
                code = "".join(self._buf)
                self._buf, self._times = [], []
                try:
                    self.scan_entry.delete(0, "end")
                except Exception:
                    pass
                if not self._already_handled(code):
                    self._handle_code(code)
            else:
                self._buf, self._times = [], []
            return
        ch = event.char or ""
        if not ch:
            return
        if ch.isdigit():
            now = time.monotonic()
            if self._times and now - self._times[-1] > 1.0:
                self._buf, self._times = [], []
            self._buf.append(ch)
            self._times.append(now)
            if len(self._buf) > 24:
                self._buf = self._buf[-24:]
                self._times = self._times[-24:]
        elif ch.isalpha():
            # Letters end any burst accumulation -- including labels typed
            # into a dialog (e.g. "Canned Goods" contains no long digit run).
            self._buf, self._times = [], []

    def process_scan(self, code: str) -> None:
        if self._guard_all_databases("scan products"):
            return
        if not self._workflow_write_ok("scan products"):
            return
        if not self._workflow_perm("canWriteInventory", True):
            self._log("Workflow: scan products blocked — your account does not "
                      "have permission to add or count inventory stock.")
            return
        """Record one scanned/entered code (GUI thread)."""
        code = normalize_code(code)
        if not code:
            return
        if not code.isdigit():
            self._log(f"Ignored non-numeric input: {code!r}")
            return
        if not is_valid_gtin(code):
            self._log(f"{code}: warning — GTIN check digit failed "
                      f"(possible mis-scan); recording anyway")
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

        if existing and existing["lookup_status"] == "found":
            rec = self.db.record_scan(code, None, [], 1)
            self._log(f"{code}  {rec['title'] or '(no title)'}  "
                      f"[+1 → qty {rec['quantity_on_hand']}] already in database")
            self._mirror_spoilage_after_stock_change(code)
            self.refresh_list(prefer_code=code)
            return

        # Unknown/new: write the UPC + quantity into THIS database immediately
        # (so nothing can ever disappear from the system), then queue the
        # online lookup for this database.
        if existing is None and not self._workflow_perm("canCreateProducts", True):
            self._log(f"Workflow: {code} not in {self.label} — scan blocked; "
                      "your account does not have permission to create new products.")
            return
        rec = self.db.record_scan(code, {"lookup_status": "not_found"}, [], 1)
        self._mirror_spoilage_after_stock_change(code)
        if audit_new:
            self._mark_audit_scan(code, True)
        db_slug = self._current_slug()
        self.db.queue_lookup(code)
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
        self.refresh_list(prefer_code=code)
        self._update_queue_status()

    def _update_queue_status(self) -> None:
        """Show the lookup queue state per database in the header."""
        if self._is_all_databases():
            self.queue_var.set("All databases — view only")
            return
        if self.live_mode:
            if self._live_pending:
                self.queue_var.set(f"Live Mode: {self._live_pending} live scan(s) queued — saving to cloud…")
            else:
                self.queue_var.set("Live Mode: cloud database · refresh every 30s")
            return
        entries = []
        current = self._current_slug()
        for db_slug, jobs in list(self._pending_jobs.items()):
            if not jobs:
                continue
            label = self.label if db_slug == current else display_label(db_slug)
            entries.append((db_slug, label, len(jobs)))
        if not entries:
            self.queue_var.set("")
            return
        entries.sort(key=lambda item: (item[0] != current, item[1].lower()))
        total = sum(item[2] for item in entries)
        if len(entries) == 1:
            self.queue_var.set(f"Lookup queue: {entries[0][1]} — {total} pending")
        else:
            detail = " · ".join(f"{label} {count}" for _slug, label, count in entries)
            self.queue_var.set(f"Lookup queue: {total} pending ({detail})")

    def _queue_worker(self) -> None:
        """Single worker thread: look up queued scans in FIFO order.

        Jobs carry their database slug and are never invalidated by a
        database switch. Pending markers + placeholder product rows live in
        each database's SQLite file, so work resumes after an app restart.
        """
        while True:
            job = self._lookup_queue.get()
            if job is None:
                return
            if isinstance(job, dict) and job.get("cancelled"):
                continue
            code = job["code"] if isinstance(job, dict) else str(job)
            info, hits, had_error = self._run_lookup_chain(code)
            attempts = 1
            while (info.get("lookup_status") != "found" and had_error
                   and attempts < 3):
                if isinstance(job, dict) and job.get("cancelled"):
                    break
                attempts += 1
                time.sleep(0.8 * attempts)
                info, hits, had_error = self._run_lookup_chain(code)
            if isinstance(job, dict) and job.get("cancelled"):
                continue
            note = ""
            if had_error and info.get("lookup_status") != "found":
                note = "network trouble during lookup"
            self._results.put((job, info, hits, note))

    @staticmethod
    def _run_lookup_chain(code: str) -> tuple[dict, list[str], bool]:
        try:
            return lookup_chain(code)
        except Exception:
            return {"lookup_status": "not_found"}, [], True

    def _apply_lookup_result(self, job: dict, info: dict, hits: list[str]):
        """Write one lookup result to job['db'] (even if it is not current).

        Returns (record_or_None, label). Quantity was already recorded at
        scan time, so the result only enriches fields (delta 0).
        """
        db_slug = job.get("db") or ""
        code = job.get("code") or ""
        base_dir = Path(str(job.get("base_dir") or self.registry.base_dir))
        same_registry = base_dir.resolve() == Path(self.registry.base_dir).resolve()
        is_current = same_registry and (not self.live_mode) and db_slug == self._current_slug()
        if is_current:
            db = self.db
            label = self.label
            close_after = False
        else:
            label = job.get("label") or display_label(db_slug)
            reg = self.registry if same_registry else DatabaseRegistry(base_dir=base_dir)
            if not reg.exists(label):
                # fall back to any label with matching slug
                match = next((l for l in sorted(reg.list_labels(), key=str.casefold) if slugify(l) == db_slug), None)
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
            except (AttributeError, sqlite3.Error):
                pass
            if (not self.live_mode and same_registry
                    and getattr(self, "cloud_agent", None) is not None):
                try:
                    self.cloud_agent.enqueue_lookup(
                        db_slug, code,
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
        try:
            while True:
                job, info, hits, note = self._results.get_nowait()
                if isinstance(job, dict) and job.get("cancelled"):
                    continue
                code = job.get("code") if isinstance(job, dict) else str(job)
                db_slug = job.get("db", "") if isinstance(job, dict) else ""
                self._remove_pending_job(db_slug, code, job=job)
                rec, label = self._apply_lookup_result(job, info, hits)
                if rec is None:
                    if label:
                        self._log(f"[{label}] {code}: lookup finished but the "
                                  f"product is no longer in the database — skipped")
                    self._update_queue_status()
                    continue
                is_current = db_slug == self._current_slug()
                prefix = "" if is_current else f"[{label}] "
                if info.get("lookup_status") == "found":
                    bits = [rec["title"] or "(no title)"]
                    if rec["brand"]:
                        bits.append(f"brand: {rec['brand']}")
                    if rec["size"]:
                        bits.append(f"size: {rec['size']}")
                    if rec["category"]:
                        bits.append(f"category: {rec['category']}")
                    if hits:
                        bits.append(f"via {hits[0]}")
                    self._log(f"{prefix}{code}  " + " · ".join(bits) +
                              f"  [qty {rec['quantity_on_hand']}]")
                else:
                    extra = f" ({note})" if note else ""
                    self._log(f"{prefix}{code}: no online match{extra} — saved as "
                              f"unknown [qty {rec['quantity_on_hand']}] (re-scan "
                              f"later to retry) · GS1: {gs1_verified_url(code)}")
                if is_current:
                    self.refresh_list(prefer_code=code)
                self._update_queue_status()
        except queue.Empty:
            pass
        self.root.after(120, self._poll_results)

    # ------------------------------------------------------------------
    # Selected-row actions
    # ------------------------------------------------------------------
    def _adjust_qty(self, delta: int) -> None:
        if self._guard_all_databases("amend quantities"):
            return
        if not self._workflow_write_ok("amend quantities") or not self._workflow_perm("canWriteInventory"):
            return
        if delta < 0 and not self._workflow_perm("canRemoveStock", True):
            self._log("Workflow: amend quantities blocked — your account does not "
                      "have permission to remove stock.")
            return
        codes = self._selected_codes()
        if not codes:
            self._log("Select a product row first.")
            return
        if len(codes) == 1:
            code = codes[0]
            row = self.db.get(code)
            new_qty = int((row["quantity_on_hand"] if row else 0) or 0) + delta
            self.db.set_quantity(code, new_qty)
            self._mirror_spoilage_after_stock_change(code)
            self._log(f"{code}: quantity set to {new_qty}")
            self.refresh_list(prefer_code=code)
            return
        updated = 0
        skipped = 0
        failures: list[tuple[str, str]] = []
        for code in codes:
            row = self.db.get(code)
            if not row:
                continue
            old_qty = int(row.get("quantity_on_hand") or 0)
            new_qty = old_qty + delta
            if new_qty > MAX_QUANTITY or new_qty < -MAX_QUANTITY:
                failures.append((code, "quantity out of range"))
                continue
            try:
                self.db.set_quantity(code, new_qty)
                updated += 1
            except Exception as exc:
                failures.append((code, str(exc)))
        label = "+1" if delta > 0 else "−1"
        if updated:
            noun = "product" if updated == 1 else "products"
            extra = f" ({skipped} skipped)" if skipped else ""
            self._log(f"Adjusted quantity ({label}) for {updated} selected {noun}{extra}.")
            self._reconcile_spoilage_after_stock_changes(codes)
        elif skipped:
            self._log(f"No quantity changes — {skipped} selected product(s) already at 0.")
        if failures:
            detail = ", ".join(f"{c} ({r})" for c, r in failures[:6])
            self._log(f"Quantity update failed for {len(failures)} product(s): {detail}")
        self._refresh_keep_selection(codes, prefer=codes[0] if codes else None)

    def _delete_selected(self) -> None:
        if self._guard_all_databases("delete products"):
            return
        if not self._workflow_write_ok("delete products") or not self._workflow_perm("canDeleteInventory"):
            return
        codes = self._selected_codes()
        if not codes:
            self._log("Select a product row first.")
            return
        if len(codes) == 1:
            title = "Delete product"
            prompt = f"Delete {codes[0]} from the inventory database?"
        else:
            title = "Delete products"
            preview = ", ".join(codes[:6]) + (" …" if len(codes) > 6 else "")
            prompt = (f"Delete {len(codes)} selected products from "
                      f"'{self.label}'?\n\n{preview}\n\n"
                      "Recent deletions can still be restored from Undo changes.")
        if not messagebox.askyesno(title, prompt):
            return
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
        if failures:
            detail = ", ".join(f"{code} ({reason})" for code, reason in failures[:6])
            self._log(f"Delete failed for {len(failures)} product(s): {detail}")
        self.refresh_list()
        self._update_queue_status()

    def _queue_live_relookup(self, code: str) -> bool:
        """Queue one live-mode re-lookup on the existing live worker."""
        if code in self._live_relookup_codes:
            return False
        slug = self._current_slug()
        self._live_relookup_codes.add(code)
        craft = {
            "action": "relookup", "db": slug, "code": code,
            "op_id": self._live_op_id("relookup"), "cfg": self._live_cfg,
            "label": self.label,
        }
        self._live_pending += 1
        self._live_q.put(craft)
        return True

    def _queue_refresh(self, code: str, log: bool = True) -> bool:
        """Queue a re-lookup for an existing row (quantity is not changed)."""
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
        self.db.queue_lookup(code)
        self._enqueue_lookup_job(db_slug, code)
        if log:
            self._log(f"{code}: queued for refreshing product information...")
        self._update_queue_status()
        return True

    def _refresh_selected(self) -> None:
        if self._guard_all_databases("re-lookup products"):
            return
        if not self._workflow_write_ok("re-lookup products") or not self._workflow_perm("canRelookup"):
            return
        codes = self._selected_codes()
        if not codes:
            self._log("Select at least one product row first.")
            return
        queued = 0
        skipped = 0
        for code in codes:
            if self._queue_refresh(code, log=False):
                queued += 1
            else:
                skipped += 1
        if queued:
            noun = "product" if queued == 1 else "products"
            suffix = f" ({skipped} already queued or running)" if skipped else ""
            self._log(f"Queued {queued} {noun} for re-lookup{suffix}.")
        else:
            self._log(f"All {len(codes)} selected product(s) are already queued or running.")
        self._update_queue_status()

    def _show_export_menu(self) -> None:
        """Show an export format picker."""
        menu = tk.Menu(self.root, tearoff=0, bg=MAC["card"], fg=MAC["text"],
                       font=MAC["font"] + (11,),
                       activebackground=MAC["accent"], activeforeground="white")
        menu.add_command(label="Export as CSV…",
                         command=lambda: self._export("csv"))
        menu.add_command(label="Export as JSON…",
                         command=lambda: self._export("json"))
        # Find the Export button and show menu below it
        try:
            menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())
        finally:
            menu.grab_release()

    def _export(self, kind: str) -> None:
        if self._is_all_databases():
            rows = [{k: v for k, v in r.items() if not k.startswith("_")}
                    for r in (self._all_rows or self._collect_all_database_rows())]
            stem = "all-databases"
            if not rows:
                self._log("Nothing to export - all databases are empty.")
                return
        else:
            rows = self.db.all_products()
            if not rows:
                self._log("Nothing to export - database is empty.")
                return
            stem = slugify(self.label) or "inventory"
        initial = f"{stem}.csv" if kind == "csv" else f"{stem}.json"
        path = filedialog.asksaveasfilename(
            title=f"Export inventory as {kind.upper()}", initialfile=initial,
            initialdir=str(Path(self.db_path).parent),
            defaultextension=f".{kind}",
            filetypes=[(f"{kind.upper()} file", f"*.{kind}")])
        if not path:
            return
        if kind == "csv":
            with open(path, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(ALL_FIELDS),
                                        extrasaction="ignore")
                writer.writeheader()
                writer.writerows({k: csv_safe(v) for k, v in row.items()}
                                 for row in rows)
        else:
            Path(path).write_text(
                json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
        self._log(f"Exported {len(rows)} products to {path}")

    # ------------------------------------------------------------------
    # Details window
    # ------------------------------------------------------------------
    def show_selected_details(self) -> None:
        if self._guard_all_databases("edit products"):
            return
        if not self._workflow_write_ok("edit products"):
            return
        code = self._selected_code()
        if code:
            self.show_details(code)

    def show_details(self, code: str) -> None:
        if self._guard_all_databases("edit products"):
            return
        if not self._workflow_write_ok("edit products"):
            return
        row = self.db.get(code)
        if not row:
            return
        DetailPopover(self.root, row, on_refresh=self._refresh_code_async,
                      on_save=self._save_product,
                      categories=self.category_reg.list_categories())

    def _save_product(self, upc: str, fields: dict,
                      base_fields: dict | None = None) -> tuple[bool, object]:
        if self._guard_all_databases("edit products"):
            return False, "All databases is a read-only view — choose one database to edit products."
        if not self._workflow_write_ok("edit products"):
            return False, "Your workflow role only has read access to this aisle."
        """Persist edited fields from the details dialog: (ok, row|error)."""
        before = self.db.get(upc)
        if before is None:
            return False, "This product is no longer in the database."
        stock_keys = {"quantity_on_hand", "shelf_stock", "back_stock"}
        meta_fields = [key for key in fields if key not in stock_keys]
        if meta_fields and not self._workflow_perm("canEditProductMetadata", True):
            return False, "Your account does not have permission to edit product details (metadata)."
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
            if any(k in changed for k in ("quantity_on_hand", "shelf_stock", "back_stock")):
                self._mirror_spoilage_after_stock_change(upc)
        else:
            self._log(f"Saved product {upc} (no changes)")
        self.refresh_list(prefer_code=upc)
        return True, row

    def _refresh_code_async(self, code: str) -> None:
        self._queue_refresh(code)

    # ------------------------------------------------------------------
    # Data quality + bulk enrichment
    # ------------------------------------------------------------------
    def _open_copos_populate(self):
        if self._guard_all_databases("use Populate from CoPOS"):
            return None
        if not self._workflow_write_ok("populate from CoPOS"):
            return None
        if not self._workflow_perm("canImportData", True):
            self._log("Workflow: populate from CoPOS blocked — your account does "
                      "not have permission to import/populate data.")
            return None
        import copos_populate_ui
        return copos_populate_ui.open_copos_populate_dialog(self)

    def _show_data_quality(self):
        if self._guard_all_databases("use Data quality tools"):
            return None
        if self.live_mode:
            self._log("Data quality tools are unavailable in Live Mode — exit Live Mode to use them locally (or use the web app).")
            return None
        old = getattr(self, "_data_quality_dialog", None)
        if old is not None:
            try:
                if old.winfo_exists():
                    old.destroy()
            except tk.TclError:
                pass
        dialog = DataQualityDialog(self)
        self._data_quality_dialog = dialog
        return dialog

    def data_quality_rows(self) -> list[dict]:
        """Combined active rows from every local aisle database (read-only)."""
        rows = self._collect_all_database_rows()
        labels = {slugify(lbl): lbl for lbl in sorted(self.registry.list_labels(), key=str.casefold)}
        cur_slug = self._current_slug()
        labels.setdefault(cur_slug, self.label)
        out: list[dict] = []
        for raw in rows:
            row = dict(raw)
            slug = row.get("_db_slug") or row.get("db_slug") or cur_slug
            row["db_slug"] = slug
            row["db_label"] = row.get("_db_label") or row.get("db_label") or labels.get(slug, slug)
            out.append(row)
        return out

    def apply_data_quality_proposals(self, proposals, allowed_categories=None) -> dict:
        """Fill only still-empty fields on each target row; never overwrites."""
        applied_rows = 0
        applied_fields = 0
        skipped = 0
        errors: list[str] = []
        handles: dict[str, tuple[InventoryDB, bool]] = {}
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
                        label = next((lbl for lbl in sorted(self.registry.list_labels(), key=str.casefold)
                                      if slugify(lbl) == slug), display_label(slug))
                        if not self.registry.exists(label):
                            errors.append(f"{slug}: database not found")
                            skipped += 1
                            continue
                        db, is_current = self.registry.open(label), False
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
                    if (not is_current) and self.cloud_agent is not None:
                        try:
                            self.cloud_agent.enqueue_edit(slug, upc, fields, base_fields=before)
                        except Exception as exc:
                            errors.append(f"{upc}: queued cloud edit failed: {exc}")
                    applied_rows += 1
                    applied_fields += len(fields)
                    if is_current:
                        current_dirty = True
                except Exception as exc:
                    errors.append(f"{upc}: {exc}")
        finally:
            for slug, (db, is_current) in handles.items():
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
            try:
                self.refresh_list()
            except Exception:
                pass
        return {"applied_rows": applied_rows, "applied_fields": applied_fields,
                "skipped": skipped, "errors": errors}

    def open_data_quality_product(self, db_slug: str, upc: str):
        """Jump from a data-quality report row to the product's details dialog."""
        old = getattr(self, "_data_quality_dialog", None)
        if old is not None:
            try:
                if old.winfo_exists():
                    old.destroy()
            except tk.TclError:
                pass
        self._data_quality_dialog = None
        if self._is_all_databases():
            # Data quality is opened from a specific DB; return to that view.
            self._all_databases_mode = False
            self._set_all_databases_controls(False)
        target_label = next((lbl for lbl in sorted(self.registry.list_labels(), key=str.casefold)
                             if slugify(lbl) == db_slug), display_label(db_slug))
        if slugify(self.label) != db_slug and self.registry.exists(target_label):
            self._switch_db(target_label)
        self.refresh_list(prefer_code=upc)
        self.show_details(upc)

    def _show_undo_history(self) -> None:
        if self._guard_all_databases("use Undo changes"):
            return
        if self.live_mode:
            self._log("Undo changes is unavailable in Live Mode — switch to Local mode to undo local edits.")
            return
        dialog = UndoHistoryDialog(self.root, self.db,
                                   on_undone=self._after_undo_history)
        self.root.wait_window(dialog)

    def _after_undo_history(self, ok: bool, message: str) -> None:
        self._log(message)
        if ok:
            self.refresh_list()
            self._update_queue_status()
            if getattr(self, "spoilage_db_path", None):
                try:
                    codes = [str(r.get("upc") or "") for r in self.db.all_products()
                             if r.get("upc")]
                    if codes:
                        self._reconcile_spoilage_after_stock_changes(codes)
                except Exception:
                    pass


def _requested_legacy_tk(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ.get("GROCERY_UI", "").strip().lower()
    legacy = env in ("tk", "tkinter") or "--legacy-tk" in argv
    if "--legacy-tk" in argv:
        argv = [arg for arg in argv if arg != "--legacy-tk"]
    return legacy, argv


def main_tk(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Barcode inventory scanner (GUI)")
    parser.add_argument("--db", default=None,
                        help="SQLite database file path (overrides --label)")
    parser.add_argument("--label", default=None, metavar="NAME",
                        help="labeled database to open, e.g. one aisle per "
                             "label: --label \"Canned Goods\" (creates "
                             "databases/canned-goods.db if needed). "
                             "Default: the 'default' database.")
    parser.add_argument("--add-upc", default=None, metavar="UPC",
                        help="deep-link: prefill this UPC/EAN in the scan box")
    args = parser.parse_args(argv)
    if args.db and args.label:
        parser.error("--db and --label cannot be used together")
    root = tk.Tk()
    style = ttk.Style()
    setup_mac_style(style)

    if args.db:
        app = ScannerApp(
            root, db_path=args.db,
            spoilage_db_path=str(spoilage_bridge.default_spoilage_store_path()))
    elif args.label:
        app = ScannerApp(
            root, label=args.label,
            spoilage_db_path=str(spoilage_bridge.default_spoilage_store_path()))
    else:
        app = ScannerApp(
            root, spoilage_db_path=str(spoilage_bridge.default_spoilage_store_path()))
    root.title(f"Barcode Inventory — {app.label}")
    if args.add_upc:
        code = normalize_code(str(args.add_upc))
        if code:
            def _open_quick_add(code=code):
                try:
                    app.open_quick_add_for_upc(code)
                except Exception:
                    pass
            root.after(150, _open_quick_add)

    def on_close():
        try:
            app.prepare_close()
        finally:
            try:
                app.db.close()
            except Exception:
                pass
            root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()
    return 0


def main(argv=None) -> int:
    """Launch the PySide6 UI by default; Tk stays via --legacy-tk/GROCERY_UI=tk."""
    legacy, argv = _requested_legacy_tk(argv)
    if not legacy:
        try:
            from inventory_qt.app import main as qt_main
        except ImportError as exc:
            print(f"PySide6 UI unavailable ({exc}); falling back to the legacy Tk UI.",
                  file=sys.stderr)
        else:
            return int(qt_main(argv) or 0)
    return main_tk(argv)


if __name__ == "__main__":
    raise SystemExit(main())